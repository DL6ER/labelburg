"""Supvan's label printers, also sold as Katasymbol: the T50 and T80 on USB and Bluetooth, the E10, E11 and E12
for tape on Bluetooth, a model each family, see protocol.py; the E16, T16 and A16 speak another protocol."""

import logging
import re
import time
from dataclasses import replace

from PIL import Image

from .. import bitmap, devices, diecut, progress
from ..base import Driver, network_status, shown
from ..labels import FormFactor, Label
from . import jobs, link, protocol

logger = logging.getLogger(__name__)

T50, T80, E10, E11, E12 = MODELS = ('Supvan/T50', 'Supvan/T80', 'Supvan/E10', 'Supvan/E11', 'Supvan/E12')
FAMILIES = dict(zip(MODELS, (protocol.T50, protocol.T80, protocol.E10, protocol.E11, protocol.E12)))
_MODEL_OF = {family: model for model, family in FAMILIES.items()}
# The families also on classic Bluetooth ([K] README.md:41-51, 63-75)
CLASSIC = (protocol.T50, protocol.T80, protocol.E10)
DPI = 203
# mm/s, a guess the jobs correct, and the seconds each label takes besides
SPEED = {protocol.T50: 30, protocol.T80: 30, protocol.E10: 20, protocol.E11: 20, protocol.E12: 20}
BESIDES = 1.0

NO_ANSWER = devices.NO_ANSWER
BUSY = devices.BRIEFLY_BUSY
NOT_STARTED = 'The printer did not start printing'
STOPPED = 'The printer stopped printing'
NOT_PRINTED = 'The printer did not tell that it printed the label'
TOO_DENSE = 'The label has too much black for the printer'
TOO_SHORT = 'The label is too short for the printer'
TOO_LONG = 'The label is too long for the printer'
NOT_RECOGNIZED = 'The printer does not recognize this roll'
NO_LABELS = 'The printer has no labels'
# Connected on Bluetooth LE, without the characteristics of a Supvan printer
NOT_SUPVAN = 'The device is not a Supvan printer'
devices.refused_reasons.append(NOT_SUPVAN)
# On USB with a product ID not in protocol.USB_MODELS
NOT_KNOWN = 'Labelburg cannot print on this Supvan printer'
TOO_LONG_FOR_ROLL = 'Labels this long need an original Supvan roll'
# What each flag that stops a job tells, see protocol.problems()
TEXTS = {'cover_open': 'The cover of the printer is open', 'label_rw_error': NOT_RECOGNIZED,
         'label_mode_error': NOT_RECOGNIZED, 'label_end': NO_LABELS, 'label_not_installed': NO_LABELS,
         'ribbon_rw_error': 'The roll is not seated right, put it in again',
         'ribbon_end': 'The roll is almost used up', 'low_battery': 'The battery of the printer is low',
         'head_temp_high': 'The printhead is too hot'}
STOPPING = {jobs.Busy: BUSY, jobs.NotStarted: NOT_STARTED, jobs.Stopped: STOPPED, jobs.NotPrinted: NOT_PRINTED,
            jobs.TooLongForRecord: TOO_LONG_FOR_ROLL}
# What a label the printer cannot take is refused with
UNFIT = {protocol.TooDense: TOO_DENSE, protocol.TooShort: TOO_SHORT, protocol.TooLong: TOO_LONG}

# One status question per printer outstanding: polls read its late answer and
# tell the last state until it is lost. By device: question, when, told unanswered
STATUS_LOST = 20
OWED_WAIT = 0.2
_owed: dict[str, tuple[str, float, bool]] = {}
# The name of each printer on Bluetooth as a search found it or it answered
# RD_DEV_NAME, empty for none, and the roll each told last, by device
_names: dict[str, str] = {}
_rolls: dict[str, dict | None] = {}
# The name each printer answered RD_DEV_NAME with, which paces an E10 on classic Bluetooth, see _print()
_answered: dict[str, str] = {}
# When a printer left RD_DEV_NAME unanswered: asked again once the label designer looks for printers
_unnamed: dict[str, float] = {}
devices.forgetting.append(lambda key: (_owed.pop(key, None), _names.pop(key, None), _rolls.pop(key, None),
                                       _unnamed.pop(key, None), _answered.pop(key, None)))
# The tapes of the E series by catalog ID: the roll tells their size in whole mm, 12 of a 12.5 mm cable label
TAPES = {catalog: (across, along) for (across, along, _), ids in protocol.E_LABELS.items() for catalog in ids}


def cannot_print(model: str) -> str:
    return f'This printer is a Supvan {model}, Labelburg cannot print on it'


def other_model(model: str) -> str:
    return f"This printer is a Supvan {model.removeprefix('Supvan/')}, choose that model for it"


def _mm(mm: float) -> str:
    return f'{mm:g}'


def _dots(mm: float) -> int:
    return diecut.dots(mm, DPI)


def _roll(across: int, along: int, kinds: tuple, model: str) -> Label:
    """A roll of a T50 or T80, see protocol.T50_ROLLS: as wide as across, of
    which the middle of the printhead prints."""
    head = protocol.HEADS[FAMILIES[model]]
    total = (_dots(across), _dots(along))
    form = (FormFactor.ROUND_DIE_CUT if (across, along) in protocol.ROUND else FormFactor.ENDLESS if not along
            else FormFactor.DIE_CUT)
    # Of rolls of several gaps that of most rolls
    gaps = [gap for kind, gap in kinds if kind != protocol.CONTINUOUS]
    gap = diecut.GAP if diecut.GAP in gaps else next(iter(gaps), 0)
    identifier = f'supvan{across}' if form == FormFactor.ENDLESS else f'supvan{across}x{along}'
    return Label(identifier, (across, along), form, total, (min(total[0], head), total[1]), 0, models=(model,), gap=gap)


def _tape(across: float, along: int, gap: int, model: str) -> Label:
    """A tape of the E series, see protocol.E_LABELS: the E10 and E11 print the middle 88 dots, the E12 96, without
    the ends an E11 or E12 feeds blank."""
    family = FAMILIES[model]
    total = (_dots(across), _dots(along))
    across_printed = protocol.HEADS[family] if family == protocol.E12 else protocol.PRINTED
    ends = {protocol.E11: 2 * protocol.E11_ENDS * protocol.DOTS_PER_MM, protocol.E12: 2 * protocol.E12_ENDS}.get(family, 0)
    printable = (min(total[0], across_printed), total[1] - ends if along else 0)
    form = FormFactor.DIE_CUT if along else FormFactor.ENDLESS
    identifier = 'supvan-cable109' if across != int(across) else f'supvan{across}x{along}' if along else f'supvan{across}'
    return Label(identifier, (across, along), form, total, printable, 0, models=(model,), gap=gap)


def _same(a: Label, b: Label) -> bool:
    """Whether two labels are the same paper of the same dots."""
    return all(getattr(a, name) == getattr(b, name) for name in ('tape_size', 'form_factor', 'dots_total', 'dots_printable'))


def _labels() -> tuple[Label, ...]:
    """The rolls of the T50, up to 52 mm wide, and of the T80, then the tapes of the E series; a model takes the
    label of one before it of the same paper and dots, else its own, e.g. supvan50x30-t80."""
    made = [(model, _roll(across, along, kinds, model)) for model in (T50, T80)
            for (across, along), kinds in protocol.T50_ROLLS.items() if model == T80 or across <= 52]
    made += [(model, _tape(across, along, gap, model)) for model in (E10, E11, E12)
             for (across, along, gap) in protocol.E_LABELS]
    labels: dict[str, Label] = {}
    for model, label in made:
        shared = next((known for known in labels.values() if _same(known, label)), None)
        if shared is not None:
            labels[shared.identifier] = replace(shared, models=shared.models + (model,))
            continue
        if label.identifier in labels:
            label = replace(label, identifier=f"{label.identifier}-{model.split('/')[1].lower()}")
        labels[label.identifier] = label
    return tuple(labels.values())


def _name(label: Label) -> str:
    across, along = label.tape_size
    if label.identifier.startswith('supvan-cable'):
        return f'{_mm(across)} x {along} mm cable labels (Supvan)'
    if label.form_factor == FormFactor.ROUND_DIE_CUT:
        # 50 mm round labels on rolls 52 mm wide, those 57 mm apart with black marks
        return '50 mm round die-cut (Supvan)' if along == across else '50 mm round die-cut, black marks (Supvan)'
    if label.form_factor == FormFactor.ENDLESS:
        return f'{across} mm endless (Supvan)'
    return f'{across} x {along} mm die-cut (Supvan)'


LABELS = _labels()
NAMES = {label.identifier: _name(label) for label in LABELS}
BY_ID = {label.identifier: label for label in LABELS}
diecut.note_papers(LABELS)
# Round labels are no die-cut ones of their size, see label_for()
ROUND_PAPERS = {label.identifier: (*label.tape_size, label.form_factor) for label in LABELS
                if label.form_factor == FormFactor.ROUND_DIE_CUT}
REFUSALS = (*dict.fromkeys(TEXTS.values()), *STOPPING.values(), *UNFIT.values(), NO_ANSWER, NOT_SUPVAN, NOT_KNOWN,
            *(cannot_print(model) for model, _ in protocol.REFUSED), *(other_model(model) for model in MODELS))


def over_le(device: str, model: str) -> bool:
    """Whether a printer on bt:// is reached over Bluetooth LE: the E11 and
    E12 always, the others unless the address names an RFCOMM channel."""
    return device.startswith('bt://') and (FAMILIES[model] not in CLASSIC or '/' not in device[len('bt://'):])


def model_named(name: str) -> tuple[str, str] | None:
    """The family and the model a name on Bluetooth tells, the family empty for another protocol, None for none;
    a name answered to RD_DEV_NAME, e.g. G15, tells the family only, a serial number the model."""
    if refused := protocol.refused(name):
        return '', refused
    known = protocol.bluetooth_model(name) if name else None
    if known is None:
        return None
    family, model = known
    return family, model if name.upper().startswith('T0') else _MODEL_OF[family].removeprefix('Supvan/')


def _named(device: str) -> tuple[str, str] | None:
    """The family and the model of a printer on Bluetooth by its name, see
    model_named()."""
    return model_named(_names.get(devices.lock_key(device), ''))


def upright(label, size: Label) -> Image.Image:
    """A label in black and white upright, its rows across the printhead, as for the other printers."""
    return bitmap.black_and_white(diecut.oriented(label.generate(), size.dots_printable[0], top_first=True), label)


class _Progress(jobs.Told):
    """The progress of a job on the printer at device, see progress.py: its
    time counts from its start on, each label it printed is told."""

    def __init__(self, device: str):
        self.device = device

    def started(self):
        progress.resumed(self.device)
        progress.counting(self.device)

    def printed(self, n: int):
        progress.printed(self.device, n)


class Supvan(Driver):
    vendor = 'Supvan'
    models = MODELS
    labels = LABELS
    label_names = NAMES
    # bt://<MAC>[/<RFCOMM channel>], the T50 and T80 on USB through PyUSB
    device_patterns = (re.compile(r'bt://([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(/\d+)?'),
                       re.compile(r'usb://0x1820:0x[0-9a-fA-F]{4}(/[A-Za-z0-9_-]+)?'))
    errors = (OSError, link.SupvanError)
    # A job asks the status first, see send()
    answers_first = True
    refusals = REFUSALS
    takes_usbip = False
    # Their HID interface, the only one they have
    usb_hid_ids = frozenset((protocol.VENDOR, product) for product in protocol.USB_MODELS)
    # The status names the printer, e.g. T50M Pro, see device_name()
    names_devices = True

    def model_of(self, device, device_id=None):
        if not isinstance(device, str):
            return None
        if device.startswith('bt://'):
            named = _named(device)
            if named is None:
                return None
            # One of another protocol is refused as the printer nearest to it, see _refusal()
            return _MODEL_OF[named[0]] if named[0] else E10
        ids = devices.usb_ids(device)
        if ids and ids[0] == protocol.VENDOR and ids[1] in protocol.USB_MODELS:
            return _MODEL_OF[protocol.USB_MODELS[ids[1]][0]]
        return None

    def device_name(self, device):
        # The model its name on Bluetooth or its product ID on USB tells
        if device.startswith('bt://'):
            named = _named(device)
            return f'Supvan {named[1]}' if named else ''
        ids = devices.usb_ids(device)
        if ids and ids[0] == protocol.VENDOR and ids[1] in protocol.USB_MODELS:
            return f'Supvan {protocol.USB_MODELS[ids[1]][1]}'
        return ''

    def fits(self, label, model):
        return label in LABELS and model in label.models

    def label_for(self, label_size, model):
        # The same paper of another model or driver, e.g. supvan50x30-t80 for supvan50x30 or tspl50x30
        return diecut.label_for(label_size, LABELS, model, ROUND_PAPERS)

    def dpi(self, high_res):
        return DPI

    def resolution_problem(self, model, high_res):
        return f'The {shown(model)} cannot print at 600 dpi, turn off 600 dpi printing' if high_res else ''

    def capabilities(self, model):
        # Torn off; the top of a label leaves a T50, T80 or E12 first, the
        # bottom an E10 or E11, see jobs.lying()
        return dict(super().capabilities(model), qualities=['quality'], cutter=False,
                    leaves_turned=FAMILIES[model] not in (protocol.E10, protocol.E11))

    def keeps_connection(self, device, model):
        return device.startswith('bt://')

    def found_on_bluetooth(self, device):
        # By the name it advertises, its serial number, e.g. T0117A2410211517: on Bluetooth LE without pairing, else
        # on classic Bluetooth where its family is there; it advertises no service ([K] ble.ts:3-8)
        name = device.get('name') or ''
        if not name.upper().startswith('T0') or (named := model_named(name)) is None:
            return None
        # One of another protocol is refused as the printer nearest to it, see _refusal()
        family = named[0] or protocol.E10
        if device.get('le'):
            address = f"bt://{device['address']}"
        elif device.get('classic') and family in CLASSIC:
            address = f"bt://{device['address']}/{link.CHANNEL}"
        else:
            return None
        _names[devices.lock_key(address)] = name
        return address, _MODEL_OF[family]

    def followed_status(self, device, model):
        return self.status(device, model, fresh=True)

    def status(self, device, model, unconfirmed=False, fresh=False):
        return self.noted_status(device, lambda: self.bluetooth_status(
            device, lambda: self._status(device, model), fresh, over_le(device, model)), fresh)

    def device_refused(self, device, model):
        # On USB by its IDs: another vendor's, one not known or of another family
        if not device.startswith('usb://'):
            return ''
        vendor, product = devices.usb_ids(device) or (0, 0)
        if vendor != protocol.VENDOR:
            return NOT_SUPVAN
        known = protocol.USB_MODELS.get(product)
        if known is None:
            return NOT_KNOWN
        return other_model(_MODEL_OF[known[0]]) if known[0] != FAMILIES[model] else ''

    def _refusal(self, device: str, model: str) -> str:
        """Why the printer is not printed on as the model: on USB see device_refused(), on Bluetooth by its name."""
        named = _named(device) if device.startswith('bt://') else None
        if named is None:
            return self.device_refused(device, model)
        if not named[0]:
            return cannot_print(named[1])
        return other_model(_MODEL_OF[named[0]]) if named[0] != FAMILIES[model] else ''

    def _status(self, device, model):
        key = devices.lock_key(device)
        if refusal := self._refusal(device, model):
            return self._refused(device, model, refusal)
        with devices.device_lock(device, timeout=progress.status_wait(device), query=True) as acquired:
            if not acquired:
                return devices.busy_state(device, network_status(device, model))
            try:
                with link.connect(device, FAMILIES[model], over_le(device, model)) as c:
                    told = self._asked(c, device, model)
                    if told is None:
                        return dict(devices.status_cache[key])
                    self._ask_name(c, key)
            except link.NotSupvan as e:
                # Noted, asked again as one that did not answer
                raise devices.Refused(NOT_SUPVAN) from e
        if refusal := self._refusal(device, model):
            return self._refused(device, model, refusal)
        return self._keep(device, model, *told, c.usb)

    def _ask_name(self, c: link.Link, key: str, paced: bool = False):
        """Ask a printer on Bluetooth no search named for its name, see _unnamed; where paced also one named or
        unanswered before, see _answered."""
        if c.usb or (key in _answered if paced else key in _names or _unnamed.get(key, -1.0) >= devices.looked):
            return
        name = c.name()
        if name is None:
            _unnamed[key] = time.monotonic()
        else:
            _answered[key] = name
            _names.setdefault(key, name)

    def _asked(self, c: link.Link, device: str, model: str) -> tuple[dict, dict | None] | None:
        """The status and the roll, asked until it answers on a fresh connection; None where a question is left
        unanswered and the last state is told, see STATUS_LOST; the roll it told last while it prints."""
        key = devices.lock_key(device)
        now = time.monotonic()
        owed = _owed.pop(key, None)
        lost = owed is not None and now - owed[1] >= STATUS_LOST
        silent = owed is not None and (owed[2] or lost)
        # Asked anew where its answer does not come: lost, or another connection, on USB each
        # query's, on classic Bluetooth dropped at its handout; lost as long after the first ask
        anew = owed is not None and (lost or c.fresh or not c.le)
        again = owed if anew and not lost else None
        if anew:
            owed = None
        steps = ['status', 'roll']
        if owed is not None:
            steps.remove(owed[0])
            steps.insert(0, owed[0])
        told = {}
        for step in steps:
            waiting = owed is not None and step == owed[0]
            asked = {'send': not waiting, 'wait': OWED_WAIT if waiting else None}
            try:
                if step == 'status':
                    told[step] = c.handshake() if c.fresh and not waiting else c.status(tries=1, **asked)
                elif 'status' in told and told['status']['flags'] & {'printing', 'device_busy'}:
                    told[step] = _rolls.get(key)
                else:
                    told[step] = c.material(**asked)
            except link.NoAnswer as e:
                # A question the printer did not take, or answered unreadably, is not owed
                owes = not isinstance(e, (link.NotSent, link.Unreadable)) and not devices.saves_energy(device)
                since = owed[1] if waiting else again[1] if again is not None and step == again[0] else now
                if step == 'roll' and ('status' in told or waiting):
                    # Its status is told: answers on Bluetooth tell their command, it is
                    # asked while the roll is owed; the roll it told last stays
                    if owes:
                        _owed[key] = (step, since, False)
                    told[step] = _rolls.get(key)
                    continue
                if not owes:
                    raise
                _owed[key] = (step, since, silent)
                if silent or key not in devices.status_cache:
                    raise
                return None
        return told['status'], told['roll']

    def _refused(self, device: str, model: str, text: str) -> dict:
        """The state of a printer that is not printed on as the model."""
        state = dict(network_status(device, model), errors=[text], status_type=devices.status_type([text]))
        if name := self.device_name(device):
            state['device_name'] = name
        devices.status_cache[devices.lock_key(device)] = state
        return dict(state)

    def _keep(self, device: str, model: str, told: dict, roll: dict | None, usb: bool) -> dict:
        """The state of the printer by its status and roll, kept for the
        status queries until it is asked again."""
        family, flags = FAMILIES[model], told['flags']
        stops, _ = protocol.problems(flags, family, usb, usb and roll is not None and not jobs.tagged(roll))
        state = network_status(device, model)
        state['errors'] = list(dict.fromkeys(TEXTS[flag] for flag in stops))
        printing = bool(flags & {'printing', 'device_busy'}) and not state['errors']
        state['status_type'] = devices.BUSY_STATUS_TYPE if printing else devices.status_type(state['errors'])
        state['phase_type'] = 'Printing state' if printing else 'Waiting to receive'
        state['battery_low'] = 'low_battery' in flags
        state['media_type'] = diecut.MEDIA_TYPE
        # The label designer then picks the labels of a roll with its tag
        if jobs.tagged(roll) and roll['across']:
            across, along = TAPES.get(roll['catalog'], (roll['across'], roll['along']))
            continuous = roll['type'] == protocol.CONTINUOUS
            state['media_width'], state['media_length'] = across, 0 if continuous else along
            if continuous:
                state['media_type'] = diecut.ROLLS['endless']
            elif (roll['across'], roll['along']) in protocol.ROUND:
                state['media_type'] = 'Round die-cut labels'
        if name := self.device_name(device):
            state['device_name'] = name
        key = devices.lock_key(device)
        _rolls[key] = roll
        devices.status_cache[key] = state
        return dict(state)

    def print_speed(self, model, fast, red):
        return SPEED[FAMILIES[model]], BESIDES

    def label_lengths(self, job):
        return [img.height / protocol.DOTS_PER_MM for img in job]

    def render(self, queue, entries, keep=None):
        size = BY_ID[queue.label_size]
        made = []
        for i, entry in enumerate(entries):
            img = upright(entry['label'], size)
            if keep:
                keep(img, f'supvan_{i}')
            made.append(img)
        return made

    def send(self, queue, job) -> str:
        """Print the labels of the job, each upright, see upright(), as the
        family of the model prints them, see jobs.py."""
        device, model = queue.device_specifier, queue.model
        key = devices.lock_key(device)
        if refusal := self._refusal(device, model):
            return refusal
        # Asked at the next status query; the job asks the printer itself
        self.ask_again(device)
        _owed.pop(key, None)
        # Its time left is told once it starts
        progress.paused(device, None)
        try:
            with link.connect(device, FAMILIES[model], over_le(device, model)) as c:
                if c.fresh:
                    c.handshake()
                # An E10 on classic Bluetooth at each job until it answers, see _print()
                self._ask_name(c, key, paced=c.family == protocol.E10 and not c.le)
                if refusal := self._refusal(device, model):
                    devices.note_answer(device)
                    return refusal
                self._print(c, job, BY_ID[queue.label_size], _Progress(device))
            devices.note_answer(device)
        except jobs.Stopping as e:
            logger.warning('Printing on %s failed: %r', device, e)
            devices.note_answer(device)
            return TEXTS[e.flag] if isinstance(e, jobs.Problem) else STOPPING[type(e)]
        except (protocol.TooDense, protocol.TooShort, protocol.TooLong) as e:
            logger.warning('Printing on %s failed: %s', device, e)
            devices.note_answer(device)
            return UNFIT[type(e)]
        except link.NotSupvan as e:
            logger.warning('Printing on %s failed: %s', device, e)
            devices.note_answer(device, devices.Refused(NOT_SUPVAN))
            return NOT_SUPVAN
        except (link.NoAnswer, link.SupvanError) as e:
            logger.warning('Printing on %s failed: %s', device, e)
            devices.note_answer(device, e)
            return NO_ANSWER
        except OSError as e:
            logger.warning('Printing on %s failed: %s', device, e)
            # Asked again at the next status query, which then tells why
            devices.note_answer(device, e)
            return devices.not_sent(e)
        return ''

    def _print(self, c: link.Link, images: list[Image.Image], size: Label, told: jobs.Told):
        """The job of the family of the printer of c, by the roll in it where
        it tells one, else by the label size."""
        family = c.family
        roll = None
        if family != protocol.E11 and (family != protocol.E10 or not c.status()['flags'] & {'device_busy'}):
            try:
                roll = c.material()
            except link.NoAnswer:
                logger.info('%s did not tell its roll', c.device)
        own = jobs.tagged(roll)
        endless = size.form_factor == FormFactor.ENDLESS
        if family in (protocol.T50, protocol.T80):
            made = jobs.record(roll, size, family) if c.usb else None
            # As the status tells it, see _keep()
            c.tagless = c.usb and roll is not None and not own
            kind = roll['type'] if own else jobs.kind_of(size)
            t50m = c.usb and (devices.usb_ids(c.device) or (0, 0))[1] == protocol.T50M
            turned = own and roll['catalog'] in protocol.TURNED
            pages = jobs.t50_pages(images, protocol.HEADS[family], kind, c.usb, protocol.T50M_BUFFER if t50m else protocol.BUFFER,
                                   turned)
            if c.usb:
                jobs.t50_usb(c, pages, told, t50m, made)
            else:
                jobs.t50_bt(c, pages, told)
        elif family == protocol.E10:
            die_cut = roll['type'] in protocol.DIE_CUT_TYPES if own else not endless
            gap = roll['gap'] if own else round(size.gap) or 3
            # Paced on classic Bluetooth by the name it answers, whatever a search found, as [K] does
            # there (families/t15.ts:362-363, index.ts:151-156)
            jobs.e10(c, images, die_cut, gap, _answered.get(devices.lock_key(c.device), ''), told)
        elif family == protocol.E11:
            jobs.e11(c, images, size.tape_size[1], endless, told, sum(self.label_lengths(images)) / SPEED[family])
        else:
            die_cut = roll['type'] in protocol.DIE_CUT_TYPES if own else not endless
            jobs.e12(c, jobs.e12_labels(images, protocol.DIE_CUT if die_cut else protocol.CONTINUOUS), told)


DRIVER = Supvan()
