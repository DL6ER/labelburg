"""Brother QL, P-touch and TD printers, which speak Brother's raster protocol
(commands.py, raster.py), on USB (usb.py, ../backends.py) and on the network
(network.py). Based on brother_ql by Philipp Klaus and its fork
brother_ql-inventree by Matthias Mair, both GPLv3."""

import errno
import logging
import re

from .. import devices, diecut, progress, usbip
from ..base import SWITCH_OFF, SWITCH_OFF_NOT_TAKEN, SWITCH_OFF_UNSURE, Driver, Told, on_usb
from ..labels import ENDLESS_FORMS, Color, FormFactor
from . import labels as tables, labels_td, names, network, raster, usb
from .commands import switch_off_commands
from .models import (AUTO_CUTTERS, HALF_CUTTERS, MIN_PRINT_LENGTH, MIN_PTOUCH_PRINT_LENGTH, MODELS, PTOUCH_BESIDES, QL_BESIDES,
                     QUALITY_SLOWER, RED_SPEED, SHOWN_AS, SWITCH_OFF_MODELS, TD_PRINTERS, TUBE_LENGTH, TUBE_TOO_LONG, TWO_TIMERS, UNNAMED_ON_BLUETOOTH,
                     length_problem, longest_label, named, resolution_problem, tube_lines)
from .status import TUBES, reported_texts

logger = logging.getLogger(__name__)


# Brother's USB vendor ID, the models known by their product ID on USB
USB_VENDOR = 0x04F9
USB_PRODUCTS = {spec.usb_product: model for model, spec in MODELS.items() if spec.usb_product}


def _without_bluetooth(device: str, model: str):
    """Refuse a printer on bt:// of a model without Bluetooth, without
    contacting it, as a device file that is not there."""
    if device.startswith('bt://') and not getattr(MODELS.get(model), 'bluetooth', False):
        raise FileNotFoundError(errno.ENOENT, 'No such file or directory', device)


def _told_switch_off(device: str, model: str) -> bool:
    """Whether a printer is told when to switch off: of SWITCH_OFF_MODELS on
    USB, also shared over USB/IP; on a network or Bluetooth it stays on all
    the same."""
    return model in SWITCH_OFF_MODELS and on_usb(device)


def _switch_off(model: str) -> list[str]:
    """How long a printer of the model is told to stay on unused, of
    SWITCH_OFF: not never where it has two timers, see TWO_TIMERS."""
    if model not in SWITCH_OFF_MODELS:
        return []
    return [choice for choice in SWITCH_OFF if choice != 'never' or model not in TWO_TIMERS]


def _named(state: dict, model: str) -> dict:
    """The status with the model asked for where it names none and Brother
    documents no model code of that model, e.g., the PT-P710BT."""
    if state.get('model') == 'Unknown' and model in MODELS and MODELS[model].model_code > 0xFF:
        state['model'] = model
    return state


class BrotherRaster(Driver):
    vendor = 'Brother'
    models = tuple(MODELS)
    labels = tables.LABELS
    label_names = {**names.LABEL_NAMES, **labels_td.NAMES}
    hidden_labels = tables.HIDDEN_LABELS
    # The 300 dpi TD-2300D models have the names of the 203 dpi ones
    shown_as = SHOWN_AS
    # Each page asks the status first, see raster.convert()
    answers_first = True
    device_patterns = (
        re.compile(r'(file://)?/dev/usb/lp\d+'),
        re.compile(r'usb://0x[0-9a-fA-F]{4}:0x[0-9a-fA-F]{4}(/[A-Za-z0-9_-]+)?'),
        *devices.TCP_PATTERNS,
    )
    mac_address_prefixes = network.MAC_ADDRESS_PREFIXES
    # On classic Bluetooth by the model and digits, e.g. PT-P710BT1234, as Brother's guides name them
    bluetooth_names = {re.escape(model) + r'\d*': model for model, spec in MODELS.items()
                       if spec.bluetooth and model not in UNNAMED_ON_BLUETOOTH}
    bluetooth_kind = 'classic'
    refusals = (*(length_problem(model) for model in MODELS), TUBE_TOO_LONG, *reported_texts())

    def model_of(self, device, device_id=None):
        if not isinstance(device, str):
            return None
        # On USB the product ID of a model known by it
        ids = devices.usb_ids(device)
        if ids and ids[0] == USB_VENDOR and ids[1] in USB_PRODUCTS:
            return USB_PRODUCTS[ids[1]]
        # Over USB/IP the device ID read at the import names the model, on USB
        # that of a model whose status names it by no documented model code,
        # and that of a TD printer, whose device ID names no PT-CBP that
        # Brother's status request would be sent for, see unknown.asks_brother()
        told = self.model_in(devices.usb_device_id(device) if device_id is None else device_id)
        if usbip.is_address(device) or (told and (MODELS[told].model_code > 0xFF or told in TD_PRINTERS)):
            return told
        return None

    def model_in(self, device_id):
        return named(devices.device_id_fields(device_id).get('MDL', ''))[0]

    def told(self, device_id):
        # The name of a TD-2300D model may be that of either resolution
        model, resolution = named(devices.device_id_fields(device_id).get('MDL', ''))
        return Told(model, resolution=resolution) if model else None

    def fits(self, label, model):
        return tables.label_fits(label, model)

    def loads(self, label, state):
        return tables.loaded(label, state['media_width'], TUBES.get(state.get('media_type')), state.get('model'))

    def tells_no_kind(self, state):
        # What IPP calls every endless tape, see ipp.loaded_media()
        return state.get('media_type') == 'Continuous length tape'

    def colors(self, model):
        return 'red' if model in MODELS and MODELS[model].two_color else 'black'

    def palette(self, label):
        return 'red' if label.color == Color.BLACK_RED_WHITE else 'black'

    def dpi(self, high_res):
        return 600 if high_res else 300

    def label_dpi(self, label):
        # The dpi of the printers taking the label: 180 for the small P-touch
        # print head, 360 for the PT-P900 series, 300 for QL printers
        dpi = next((spec.dpi for model, spec in MODELS.items() if tables.label_fits(label, model)), 300)
        return dpi, dpi * 2

    def length_rules(self, label):
        if label.form_factor not in ENDLESS_FORMS:
            return None
        shortest = MIN_PTOUCH_PRINT_LENGTH if label.identifier in tables.PTOUCH_LABELS else MIN_PRINT_LENGTH
        shortest = labels_td.SHORTEST.get(label.identifier, shortest)
        # The longest of the printers taking the tape, each refuses more than it prints
        longest = TUBE_LENGTH if label.shrinks_to else max(longest_label(model) for model in MODELS if tables.label_fits(label, model))
        # The printer feeds the margin before and after the print
        return label.feed_margin / self.label_dpi(label)[0] * 25.4, shortest, longest

    def length_problem(self, model, dots, high_res, device='', label_size=''):
        # As raster.py counts the lines, at 600 dpi a label has twice as many
        lines = dots // (2 if high_res else 1)
        if lines > MODELS[model].max_length_dots:
            return length_problem(model)
        label = tables.BY_ID.get(label_size)
        if lines > tube_lines(model) and (label and label.shrinks_to or raster.on_tube(device)):
            return TUBE_TOO_LONG
        return ''

    def shortest_cut(self, model, label_size, cutter):
        label = tables.BY_ID.get(label_size)
        if model not in MODELS or label is None:
            return 0
        return raster.cut_lines(raster.Raster(model, cutter=cutter), label, True) / MODELS[model].dpi * 25.4

    def label_for(self, label_size, model):
        # A label of the same paper prints on the printer's own roll of it: on
        # a TD printer a label of another driver or a DK label, on a QL
        # printer that of an RD roll, on a P-touch printer the same tape
        if model in labels_td.MODELS:
            return diecut.label_for(label_size, labels_td.LABELS, model, labels_td.DK_PAPERS)
        if label_size in labels_td.BY_ID:
            return diecut.label_for(label_size, tables.LABELS, model, labels_td.DK_PAPERS)
        if label_size in tables.PTOUCH_LABELS:
            return tables.same_tape(label_size, model)
        return label_size

    def capabilities(self, model):
        ptouch = model.startswith('PT-')
        td = model in labels_td.MODELS
        # The QL-500 takes no cut commands, its labels are cut with a lever,
        # those of the TD-2000 series are torn off
        cutting = MODELS[model].cutting
        each = model in AUTO_CUTTERS
        if td:
            qualities = ['fast', 'quality'] if MODELS[model].quality_flag else ['quality']
        else:
            # The PT-D460BT family is told no print quality
            qualities = ['quality'] if MODELS[model].d460bt_family else ['fast', 'quality', 'high']
        return dict(super().capabilities(model), qualities=qualities,
                    high_res=not resolution_problem(model, True), cutter=cutting or each,
                    manual_cutter=not (cutting or each) and not td, cuts_each=each, half_cut=model in HALF_CUTTERS,
                    chain=ptouch and cutting, feed_waste=ptouch, cutter_option=MODELS[model].optional_cutter,
                    switch_off=_switch_off(model),
                    stays_on_while=SWITCH_OFF_MODELS.get(model, ''),
                    # The top of a label leaves a QL, P-touch or TD printer first
                    leaves_turned=True, **({'model_shown': SHOWN_AS[model]} if model in SHOWN_AS else {}))

    def resolution_problem(self, model, high_res):
        return resolution_problem(model, high_res)

    def switch_off(self, device, model, minutes):
        choice = str(minutes) if minutes else 'never'
        if not _told_switch_off(device, model) or choice not in _switch_off(model):
            raise ValueError(f'{device} is not told to switch off: {choice}')
        value = minutes // 10 if minutes else 0
        # Its status names the model; asked back, where it answers it holds what it was told
        try:
            held = usb.send_setting(*switch_off_commands(model, value), value, device, model)
        except usb.Unsure as e:
            logger.warning('%s may hold when to switch off or not: %s', device, e)
            raise devices.Refused(SWITCH_OFF_UNSURE) from e
        if held not in (None, value):
            raise devices.Refused(SWITCH_OFF_NOT_TAKEN)

    def device_capabilities(self, device, model):
        # Not on a network or Bluetooth, see _told_switch_off(); the demo printer as one on USB
        return {'switch_off': []} if model in SWITCH_OFF_MODELS and not (on_usb(device) or devices.is_demo(device)) else {}

    def keeps_connection(self, device, model):
        # On Bluetooth over transports.kept_rfcomm(), see RfcommPrinter
        return device.startswith('bt://') and getattr(MODELS.get(model), 'bluetooth', False)

    def feed_kind(self, model, label_size):
        # The QL-500 takes no cut commands
        if not MODELS[model].cutting:
            return ''
        label = tables.BY_ID.get(label_size)
        return 'cut_label' if label and label.form_factor in (FormFactor.DIE_CUT, FormFactor.ROUND_DIE_CUT) else 'cut'

    def feed_job(self, queue):
        return raster.feed(queue) if self.feed_kind(queue.model, queue.label_size) else None

    def followed_status(self, device, model):
        return self.status(device, model, fresh=True)

    def status(self, device, model, unconfirmed=False, fresh=False):
        if device.startswith('tcp://'):
            return network.query_network_status(device, model, label_printers_only=unconfirmed)
        if device.startswith('bt://'):
            _without_bluetooth(device, model)
            # One switched off is not paged at every status query, it takes the radio
            return _named(self.noted_status(device, lambda: self.bluetooth_status(device, lambda: usb.query_status(device, model), fresh), fresh), model)
        return _named(usb.query_status(device, model), model)

    def announced(self, service):
        return network.announced(service)

    def network_device(self, address):
        return f'tcp://{address}'

    def print_speed(self, model, fast, red):
        spec = MODELS[model]
        # A printer without the flag of print quality prints alike either way
        slower = 1 if fast or not spec.quality_flag else QUALITY_SLOWER
        speed = RED_SPEED if red and spec.two_color else spec.speed
        return speed / slower, (PTOUCH_BESIDES if model.startswith('PT-') else QL_BESIDES) * slower

    def label_lengths(self, job):
        return job.page_lengths

    def render(self, queue, entries, keep=None):
        return raster.render(queue, entries, keep)

    def send(self, queue, job) -> str:
        """Send the raster data, the status messages of a USB printer and the
        IPP status of a network printer tell whether it was printed."""
        device = queue.device_specifier
        try:
            _without_bluetooth(device, queue.model)
            # On Bluetooth asked at the next status query
            self.ask_again(device)
            network_printer = device.startswith('tcp://')
            if network_printer:
                # Not sent to a printer that cannot take it, e.g. with an
                # open cover, the job would be lost
                problem = network.printer_problem(device, queue.model)
                if problem:
                    logger.warning('Not printing on %s: %s', device, problem)
                    return problem
            logger.info("Sending %d bytes to printer at %s", len(job.data), device)
            if network_printer:
                network.send(job.data, device)
                logger.info('Sent %d bytes to printer %s', len(job.data), device)
                # Port 9100 gives no answer, IPP tells how the job ended
                message = network.job_result(device, queue.model, job.page_lengths)
                if message:
                    logger.warning('Printing failed: %s', message)
                    return message
                return ""
            # No source says that the PT-D460BT family reports a label printed: sent is printed
            confirmed = not getattr(MODELS.get(queue.model), 'd460bt_family', False)
            info = usb.send_job(job.data, device, job.page_lengths, confirmed)
            if not confirmed and info.get('did_print'):
                # Held while it prints, the ESC @ of a job or status query would cancel the label
                progress.held(device)
            # Asked again at the next status query, see noted_status()
            devices.note_answer(device)
            logger.info('Sent %d bytes to printer %s', len(job.data), device)
            logger.info('Printer response: %s', str(info))
            if info.get('did_print') and info.get('ready_for_next_job'):
                logger.info('Label printed successfully and printer is ready for next job')
                return ""
            message = usb.print_failure(info)
            logger.warning('Printing failed: %s', message)
            return message
        except Exception as e:
            logger.exception("Exception during sending to printer: %s", e)
            return devices.not_sent(e)


DRIVER = BrotherRaster()
