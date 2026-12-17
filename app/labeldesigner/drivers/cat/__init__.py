"""Cat printers, small thermal printers on Bluetooth LE sold under many names
(protocol.py), on endless paper, which is torn off. They tell their model by
their Bluetooth name; each is a model of its own, as they differ in how they
start a print and feed the paper."""

import logging
import re

from PIL import Image

from .. import bitmap, devices, diecut, progress
from ..base import Driver, network_status, shown
from ..labels import FormFactor, Label
from . import protocol

logger = logging.getLogger(__name__)

# Those of Cat-Printer (printer_lib/models.py:48) that TiMini-Print prints on with
# these packets over Bluetooth LE (printer_models.json, protocols tiny and v5g)
NAMES = ('GB01', 'GB02', 'GB03', 'GT01', 'MX05', 'MX06', 'MX08', 'MX09', 'MX10', 'MX11', 'PD01', 'YT01')
MODELS = tuple(f'Cat/{name}' for name in NAMES)
# models.py:52-58
NEW_START = {'Cat/GB03'}
FEED_ROWS = {'Cat/MX05', 'Cat/MX06', 'Cat/MX08', 'Cat/MX09', 'Cat/MX10'}
# GB and GT by the start of their name as both take it, but not those TiMini-Print
# reaches over classic Bluetooth; the others by their whole name as TiMini-Print
BLUETOOTH_NAMES = {re.compile('GB01.*', re.DOTALL): 'Cat/GB01', re.compile('GB02(?!SH).*', re.DOTALL): 'Cat/GB02',
                   re.compile('GB03(?!PH|SH|SL|PL).*', re.DOTALL): 'Cat/GB03', re.compile('GT01.*', re.DOTALL): 'Cat/GT01',
                   **{re.compile(name): f'Cat/{name}' for name in NAMES[4:]}}
# Those that advertise manufacturer data of 5 or 7 bytes ending in 59 speak
# another protocol (TiMini-Print printer_models.json, v5x and ibleem_v5x)
OTHER_PROTOCOL = set(NAMES[4:])

DOTS_PER_MM = 8
# No figures of the makers: mm/s as fast as Cat-Printer writes rows, and the
# paper fed after each label at that speed. The jobs correct it.
SPEED = protocol.PIECE / protocol.PIECE_PAUSE / len(protocol.row(bytes(protocol.HEAD // 8))) / DOTS_PER_MM
BESIDES = protocol.FEED / DOTS_PER_MM / SPEED
# No source names the width of the paper, only the 48 mm the printhead prints
# (protocol.HEAD); the paper is named by that
LABELS = (Label('cat48', (48, 0), FormFactor.ENDLESS, (protocol.HEAD, 0), (protocol.HEAD, 0), 0),)
LABEL_NAMES = {'cat48': 'Cat printer paper, printed 48 mm wide'}
NOT_ACROSS = 'The label is not as wide as the printhead of the printer'
# Of a printer on Bluetooth LE without the characteristics of cat printers
NOT_CAT = 'This printer is not a cat printer Labelburg can print on'
devices.refused_reasons.append(NOT_CAT)


def label_rows(label) -> tuple[Image.Image, list[bytes]]:
    """A label as the printer prints it: rows of packed dots across the
    printhead, the first one comes out first."""
    img = bitmap.black_and_white(diecut.oriented(label.generate(), protocol.HEAD, top_first=True), label)
    if img.width != protocol.HEAD:
        raise ValueError(NOT_ACROSS)
    rows, _ = bitmap.packed_rows(img)
    return img, rows


def _other_protocol(device: dict) -> bool:
    return device.get('name') in OTHER_PROTOCOL and any(
        len(data) in (5, 7) and data[-1:] == b'\x59' for data in device.get('manufacturer', []))


class CatPrinter(Driver):
    vendor = 'Cat printer'
    models = MODELS
    labels = LABELS
    label_names = LABEL_NAMES
    # E.g. Cat printer GB01
    names = {model: f'Cat printer {model[4:]}' for model in MODELS}
    # bt://<MAC>, over Bluetooth LE without pairing
    device_patterns = (re.compile(r'bt://([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}'),)
    errors = (OSError, protocol.CatError)
    # Each label asks the state first, see protocol.Connection.print_label()
    answers_first = True
    refusals = (NOT_ACROSS, NOT_CAT)
    reports_tape = False
    bluetooth_names = BLUETOOTH_NAMES

    def keeps_connection(self, device, model):
        return device.startswith('bt://')

    def fits(self, label, model):
        return label in LABELS

    def dpi(self, high_res):
        return protocol.DPI

    def resolution_problem(self, model, high_res):
        return f'The {shown(model)} cannot print at 600 dpi, turn off 600 dpi printing' if high_res else ''

    def capabilities(self, model):
        # The paper is torn off, the top of the label leaves it first
        return dict(super().capabilities(model), qualities=['quality'], cutter=False, leaves_turned=True)

    def found_on_bluetooth(self, device):
        return None if _other_protocol(device) else super().found_on_bluetooth(device)

    def followed_status(self, device, model):
        return self.status(device, model, fresh=True)

    def status(self, device, model, unconfirmed=False, fresh=False):
        return self.noted_status(device, lambda: self.bluetooth_status(device, lambda: self._status(device, model), fresh, True), fresh)

    def _status(self, device, model):
        state = network_status(device, model)
        state.update({'media_type': 'Thermal paper', 'phase_type': 'Waiting to receive'})
        with devices.device_lock(device, timeout=progress.status_wait(device), query=True) as acquired:
            if not acquired:
                return devices.busy_state(device, state)
            try:
                with protocol.Connection(device) as c:
                    told = c.ask_state()
            except protocol.CatError as e:
                if not isinstance(e, protocol.NotCat):
                    raise
                logger.info('%s is no cat printer: %s', device, e)
                # Noted, asked again as one that did not answer
                raise devices.Refused(NOT_CAT) from e
        state['errors'] = protocol.errors(told)
        state['battery_low'] = protocol.battery_low(told)
        state['status_type'] = devices.status_type(state['errors'])
        devices.status_cache[devices.lock_key(device)] = state
        return state

    def print_speed(self, model, fast, red):
        return SPEED, BESIDES

    def label_lengths(self, job):
        return [len(rows) / DOTS_PER_MM for rows in job]

    def render(self, queue, entries, keep=None):
        job = []
        for i, entry in enumerate(entries):
            img, rows = label_rows(entry['label'])
            if keep:
                keep(img, f'cat_{i}')
            job.append(rows)
        return job

    def send(self, queue, job) -> str:
        device, model = queue.device_specifier, queue.model
        # Asked again at the next status query, which then tells how it is
        self.ask_again(device)
        try:
            with protocol.Connection(device) as c:
                progress.counting(device)
                for i, rows in enumerate(job):
                    error = c.print_label(protocol.label_packets(rows, model in NEW_START, model in FEED_ROWS))
                    if error:
                        logger.warning('Printing on %s failed: %s', device, error)
                        # Told by the printer, which answered
                        devices.note_answer(device)
                        return error
                    progress.printed(device, i + 1)
            devices.note_answer(device)
        except protocol.NotCat as e:
            logger.warning('Printing on %s failed: %s', device, e)
            # Connected, it speaks something else
            devices.note_answer(device, devices.Refused(NOT_CAT))
            return NOT_CAT
        except protocol.CatError as e:
            logger.warning('Printing on %s failed: %s', device, e)
            devices.note_answer(device, e)
            return 'The printer does not answer'
        except OSError as e:
            logger.warning('Printing on %s failed: %s', device, e)
            devices.note_answer(device, e)
            return devices.not_sent(e)
        return ''


DRIVER = CatPrinter()
