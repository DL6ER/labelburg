"""DYMO's LabelManager tape printers (protocol.py): the LabelManager PnP, 280,
420P and PC II, on USB, as labelle (https://github.com/labelle-org/labelle,
commit 5e8f1e5d, Apache-2.0) prints on them, and the tape side of the
LabelWriter 450 Duo. D1 tape of 6 to 24 mm, on as many pins of the head as
the tape takes, the label sent as an image, row by row, then fed past the
cutter, which is worked by hand, on the Duo by the printer. A PnP and a Duo
tell whether a cassette is in, not which.

The pins each tape takes are those labelle's issues measured on each model
(https://github.com/labelle-org/labelle/issues/51, 62 and 69), on the PnP
those thermal-label's d1-core (https://github.com/thermal-label/d1-core,
commit 16126795, MIT) prints on, on the Duo those of DYMO's CUPS driver
(https://github.com/matthiasbock/dymo-cups-drivers, commit eb2ad031, GPL-2.0:
ppd/lw450dt.ppd and src/lm/). The models whose head or tapes no source
measured are left out: the LabelManager PC, the Wireless PnP, the 500TS, the
LabelPoint 350 and the MobileLabeler."""

import logging
import time

from PIL import Image

from ...enums import LabelOrientation
from .. import bitmap, devices, progress, usbip
from ..base import Driver, network_status
from ..dymo import Dymo, _answer_key, _plain, printing, waited
from ..labels import FormFactor, Label
from . import protocol

logger = logging.getLogger(__name__)

MODELS = ('DYMO/LabelManager-PnP', 'DYMO/LabelManager-280', 'DYMO/LabelManager-420P', 'DYMO/LabelManager-PC-II',
          'DYMO/LabelWriter-450-Duo-Tape')
PNP, LM280, LM420P, PC2, DUO = MODELS
MODEL_NAMES = {PNP: 'LabelManager PnP', LM280: 'LabelManager 280', LM420P: 'LabelManager 420P', PC2: 'LabelManager PC II',
               DUO: 'LabelWriter 450 Duo Tape'}
# 180 dpi (labelle, constants.py), heads of 64 pins (margin-calibration-howto.md, issue #69) and 128 (issues
# #62, #51; PC II 18.1 mm high in DYMO's "DYMO Label Software User Guide" 7.7, p. 44; the Duo also 180 dpi, the
# reference in protocol.py, p. 7)
DPI = 180
HEAD_DOTS = {PNP: 64, LM280: 64, LM420P: 128, PC2: 128, DUO: 128}
# mm/s after DYMO's product sheets of the PnP, the 280 and the 420P and the
# user guide of DYMO Label 7.7 for the PC II. DYMO names none for the Duo,
# estimated as the slowest of them.
SPEED = {PNP: 12, LM280: 15, LM420P: 12, PC2: 10, DUO: 10}
# The tape between head and cutter in mm (labelle, dymo_labeler.py), on the
# Duo measured on a label (issue #472): the 61 rows DYMO's CUPS driver feeds
# (SetMinLeader()) are more than it takes to pass the cutter. Each label is
# followed by twice that: the cut leaves as much blank after it as the
# next one has before it (margins.py, MarginsRenderEngine).
HEAD_TO_CUTTER_MM = {PNP: 8.1, LM280: 8.1, LM420P: 8.1, PC2: 8.1, DUO: 7.5}
FEED = {model: round(2 * mm * DPI / 25.4) for model, mm in HEAD_TO_CUTTER_MM.items()}
MEDIA_TYPE = 'Tape'


def _tape(identifier: str, width: int, models: tuple, first: int, last: int) -> Label:
    """D1 tape of width mm that the models print on the pins first to last
    of their head, counted from the one the first bit of a row goes to as
    labelle counts them. offset_r is the pins before the first."""
    return Label(identifier, (width, 0), FormFactor.ENDLESS, (HEAD_DOTS[models[0]], 0), (last - first + 1, 0), first - 1,
                 models=models)


# 12 mm first, the tape a printer is assumed to have. The PnP and the 280
# take 6 to 12 mm, the 420P also 19 mm (DYMO's product sheets), the PC II up
# to 24 mm (DYMO Label 7.7), its 6 and 19 mm tapes were not measured. The Duo
# takes all of them (the reference, p. 23).
LABELS = (
    # 64, 48 and 32 dots of 12, 9 and 6 mm tape centered (thermal-label, media.json5 and protocol.ts, on a
    # PnP); all 64 on 12 mm tape (labelle, margin-calibration-howto.md, issue #69)
    _tape('d1-12', 12, (PNP,), 1, 64),
    # The 280 prints fewer: pins 4 to 61, 8 to 57 and 18 to 47 of 12, 9 and
    # 6 mm tape set on the printer (issue #69, 9 mm read 2025-02-10 and 12)
    _tape('d1-12-280', 12, (LM280,), 4, 61),
    # Pins 28 to 105 and 32 to 106 of 12 mm tape, 1 and 3 to 128 of 19 mm in
    # the two readings of issue #62: the pins both print
    _tape('d1-12-420p', 12, (LM420P,), 32, 105),
    # 23 pins below and above 12 mm tape, 27 below and 37 above 9 mm tape,
    # all 128 on 24 mm (issue #51)
    _tape('d1-12-pc2', 12, (PC2,), 24, 105),
    # The areas of lw450dt.ppd, 36, 50, 64, 100 and 128 dots of 6, 9, 12, 19 and 24 mm tape, their bytes in the
    # middle of the head (GetShiftValue()): its offsets for 12 and 19 mm are for the name of another model
    _tape('d1-12-duo', 12, (DUO,), 33, 96),
    _tape('d1-6', 6, (PNP,), 17, 48),
    _tape('d1-6-280', 6, (LM280,), 18, 47),
    _tape('d1-6-420p', 6, (LM420P,), 44, 86),
    _tape('d1-6-duo', 6, (DUO,), 45, 80),
    _tape('d1-9', 9, (PNP,), 9, 56),
    _tape('d1-9-280', 9, (LM280,), 8, 57),
    _tape('d1-9-420p', 9, (LM420P,), 35, 98),
    _tape('d1-9-pc2', 9, (PC2,), 28, 91),
    _tape('d1-9-duo', 9, (DUO,), 37, 86),
    _tape('d1-19-420p', 19, (LM420P,), 3, 128),
    _tape('d1-19-duo', 19, (DUO,), 13, 112),
    _tape('d1-24-pc2', 24, (PC2,), 1, 128),
    _tape('d1-24-duo', 24, (DUO,), 1, 128),
)
BY_ID = {label.identifier: label for label in LABELS}
NAMES = {label.identifier: f'{label.tape_size[0]} mm tape (DYMO D1)' for label in LABELS}

# The models by the model the device ID names, MFG:DYMO, as LPrint lists
# them in lprint-dymo.h, compared in any case and spacing
NAMED = {'labelmanager pnp': PNP, 'labelmanager pc ii': PC2, 'labelwriter 450 duo tape': DUO}
# Without one by DYMO's product IDs, each as labelle lists it switched to
# printing and before (constants.py, SUPPORTED_PRODUCTS); not the Duo, whose
# label side shares 0023
VENDOR_ID = 0x0922
PRODUCT_IDS = {0x1001: PNP, 0x1002: PNP, 0x1005: LM280, 0x1006: LM280, 0x1003: LM420P, 0x1004: LM420P, 0x001c: PC2}
# The models known to set the bit of a cassette in (thermal-label, status.ts,
# on a PnP; the reference, p. 25, on a Duo): the others are not refused by it
TELLS_CASSETTE = (PNP, DUO)
# The models with an automatic cutter
CUTS = (DUO,)
# The bytes a Duo answers ESC A with (the reference, p. 25): all are read, so
# that none is taken for the next answer
ANSWER_BYTES = {DUO: 8}


def label_rows(label, label_size: str) -> tuple[Image.Image, list[bytes], int]:
    """A label as the printer prints it: its rows across the pins of the
    tape, the first one comes out first, packed after the pins the dot tab
    skips, and the dot tab in bytes."""
    size = BY_ID[label_size]
    img = label.generate()
    # Standard labels come out top first, rotated ones with the end of
    # their text, as on QL printers
    if label.label_orientation == LabelOrientation.ROTATED:
        img = img.rotate(90, expand=True)
    img = bitmap.black_and_white(img, label)
    dot_tab, skipped = divmod(size.offset_r, 8)
    canvas = Image.new('1', ((skipped + img.width + 7) // 8 * 8, img.height), 1)
    canvas.paste(img, (skipped, 0))
    rows, _ = bitmap.packed_rows(canvas)
    return img, rows, dot_tab


def _problems(c, key: str, model: str, job: bool = False, pause=time.sleep) -> list[str] | None:
    """What the printer of the key, see _answer_key(), tells is wrong, None
    if it never answered: it is printed on, as LPrint prints without asking.
    NoAnswer if it answered before, see protocol.status() for a job."""
    cassette = model in TELLS_CASSETTE
    try:
        status = protocol.status(c, key, job, fine=lambda status: not protocol.errors(status, cassette), pause=pause,
                                 size=ANSWER_BYTES.get(model, 1))
        return protocol.errors(status, cassette)
    except protocol.NoAnswer:
        if protocol.never_answered(key):
            return None
        raise


class LabelManager(Driver):
    vendor = 'DYMO'
    models = MODELS
    labels = LABELS
    label_names = NAMES
    names = {model: f'DYMO {name}' for model, name in MODEL_NAMES.items()}
    # usblp's device or the printer through PyUSB, as for a LabelWriter
    device_patterns = Dymo.device_patterns
    refusals = protocol.TEXTS
    reports_tape = False
    takes_usbip = False
    usb_hid_ids = frozenset((VENDOR_ID, product) for product in PRODUCT_IDS)

    def model_of(self, device, device_id=None):
        if not isinstance(device, str) or usbip.is_address(device):
            return None
        device_id = devices.usb_device_id(device) if device_id is None else device_id
        fields = devices.device_id_fields(device_id)
        if device_id and _plain(fields.get('MFG', '')) != 'dymo':
            return None
        if model := self.model_in(device_id):
            return model
        # One its device ID does not name by its product ID, never a LabelWriter
        if _plain(fields.get('MDL', '')).startswith('labelwriter'):
            return None
        ids = devices.usb_ids(device)
        return PRODUCT_IDS.get(ids[1]) if ids and ids[0] == VENDOR_ID else None

    def model_in(self, device_id):
        # E.g. MFG:DYMO;MDL:LabelMANAGER PNP ;, a LabelManager takes its
        # tape commands only, its model tells them as a command set would
        fields = devices.device_id_fields(device_id)
        return NAMED.get(_plain(fields.get('MDL', ''))) if _plain(fields.get('MFG', '')) == 'dymo' else None

    def fits(self, label, model):
        return label in LABELS and model in label.models

    def label_for(self, label_size, model):
        # The tape of the same width, e.g. d1-12-280 for d1-12 on a 280
        paper = BY_ID[label_size].tape_size if label_size in BY_ID else None
        return next((label.identifier for label in LABELS if label.tape_size == paper and model in label.models), label_size)

    def dpi(self, high_res):
        return DPI

    resolution_problem = Dymo.resolution_problem

    def device_refused(self, device, model):
        return protocol.LABEL_SIDE_TEXT if model == DUO and device.startswith('usb://') else ''

    def capabilities(self, model):
        # Cut by hand but on the Duo, the top of a label leaves it first,
        # after the tape left between head and cutter, with as much fed
        # after it, see FEED
        return dict(super().capabilities(model), qualities=['quality'], cutter=model in CUTS, manual_cutter=model not in CUTS,
                    leaves_turned=True, lead_mm=HEAD_TO_CUTTER_MM[model], trail_mm=HEAD_TO_CUTTER_MM[model],
                    model_shown=MODEL_NAMES[model])

    def feed_kind(self, model, label_size):
        return 'cut_paper' if model in CUTS else ''

    def feed_job(self, queue):
        # Only the cut: each label of a job was fed past the cutter already
        return [([], 0, 0, True)] if queue.model in CUTS else None

    def status(self, device, model, unconfirmed=False):
        state = dict(network_status(device, model), media_type=MEDIA_TYPE, phase_type='Waiting to receive')
        if refused := self.device_refused(device, model):
            return dict(state, errors=[refused], status_type='Error occurred')
        with devices.device_lock(device, timeout=progress.status_wait(device), query=True) as acquired:
            if not acquired:
                return devices.busy_state(device, state)
            key = _answer_key(device)

            def ask():
                with protocol.connect(device) as c:
                    return _problems(c, key, model)
            try:
                errors = protocol.polled(key, ask)
            except protocol.UsbDrive:
                errors = [protocol.USB_DRIVE_TEXT]
            except protocol.Printing:
                return devices.busy_state(device, state)
        if errors is None:
            return state
        state['errors'] = errors
        state['status_type'] = devices.status_type(errors)
        devices.status_cache[devices.lock_key(device)] = state
        return dict(state)

    def print_speed(self, model, fast, red):
        # The tape fed after each label
        return SPEED[model], 2 * HEAD_TO_CUTTER_MM[model] / SPEED[model]

    def label_lengths(self, job):
        return [len(rows) * 25.4 / DPI for rows, *_ in job]

    def render(self, queue, entries, keep=None):
        job = []
        for i, entry in enumerate(entries):
            img, rows, dot_tab = label_rows(entry['label'], queue.label_size)
            if keep:
                keep(img, f'labelmanager_{i}')
            job.append((rows, dot_tab, FEED[queue.model], entry['cut'] and queue.model in CUTS))
        return job

    def send(self, queue, job) -> str:
        device = queue.device_specifier
        if refused := self.device_refused(device, queue.model):
            return refused
        key = _answer_key(device)
        # Its time left is told once it starts
        progress.paused(device, None)
        try:
            with protocol.connect(device) as c:
                problems = _problems(c, key, queue.model, job=True, pause=waited(device))
                if problems:
                    return problems[0]
                # Its time counts from here, past the wait for the job before
                progress.resumed(device)
                # Before each job (LPrint, rstartjob), also where no status
                # request ended a row a job broken off left unfinished
                c.write(protocol.SYNC)
                # One that never answered is not waited for, nor one that
                # stops answering within the job: it printed what came before.
                # Its request left outstanding is the only one, no ESC A ends the job.
                paced = problems is not None
                sent = c.sent
                try:
                    for piece in protocol.pieces([protocol.label(*label) for label in job]):
                        c.write(piece)
                        if not paced:
                            continue
                        try:
                            status = protocol.printed(c, key, ANSWER_BYTES.get(queue.model, 1))
                        except protocol.NoAnswer:
                            paced = False
                            continue
                        # It printed what it got so far
                        sent = c.sent
                        if found := protocol.errors(status, queue.model in TELLS_CASSETTE):
                            return found[0]
                finally:
                    # Not paced to its end or broken off, it prints what it got after its last answer
                    if c.sent > sent:
                        printing(device, key)
        except protocol.UsbDrive:
            return protocol.USB_DRIVE_TEXT
        # Also a printer or HID interface without endpoints
        except (OSError, ValueError) as e:
            logger.warning('Printing on %s failed: %s', device, e)
            return devices.not_sent(e)
        return ''


DRIVER = LabelManager()
