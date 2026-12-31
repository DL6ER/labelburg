"""When a Brother QL-700 or a printer of the QL-800 family switches itself off
unused: a setting of the printer, told to it as it is chosen and asked back, as
Brother's Printer Setting Tool does, and for a QL-700 the utility of its driver:
ESC i U A 00 n with n in 10 minutes, of a QL-810W or QL-820NWB ESC i U A 00 00 n
for the timer of its AC adapter, followed by ESC i U A 02 00 00."""
import contextlib
import dataclasses
import errno
import time
from types import SimpleNamespace

import pytest

from app.labeldesigner import printer, printer_settings, refusals
from app.labeldesigner.drivers import backends, devices, transports, usbip
from app.labeldesigner.drivers.base import SWITCH_OFF_NOT_TAKEN, SWITCH_OFF_UNSURE
from app.labeldesigner.drivers.brother import DRIVER, commands, network, usb
from app.labeldesigner.drivers.brother.models import MODELS
from tests.helpers import make_client, within, without_status
from tests.printing.test_usb_jobs import ERROR, PHASE_CHANGE, PRINTING, REPLY, WAITING, status

USB = 'file:///dev/usb/lp0'
NETWORK = 'tcp://192.0.2.5'
BLUETOOTH = 'bt://00:00:5E:00:53:02'
LOGGED = f'{printer.NOT_SWITCHED}, the log of the server names the reason'


START, SET_END, ASKED_END = b'\x1b@\x1bia\x01', b'\x1b~S\x1bia\xff', b'\x1bia\xff'
TWO_TIMERS = ('QL-810W', 'QL-820NWB')


def told(n, model='QL-800'):
    """What a printer of the model is sent to switch off after n times 10
    minutes, 0 never, and to tell what it holds then, as Brother's Printer
    Setting Tool sends it, a QL-700 as the utility of its driver."""
    if model == 'QL-700':
        return [b'\x1bia\x01', b'\x1biUA\x00' + bytes([n]), b'\x1bia\x01', b'\x1biUA\x01']
    if model in TWO_TIMERS:
        return [START, b'\x1biUA\x00\x00' + bytes([n]) + b'\x1biUA\x02\x00\x00', SET_END, START, b'\x1biUA\x01\x00', ASKED_END]
    return [START, b'\x1biUA\x00' + bytes([n]), SET_END, START, b'\x1biUA\x01', ASKED_END]


def report(n, codes=(0x34, 0x38)):
    """A printer's answer that it holds n, of a QL-800 by default."""
    message = bytearray(status(0xF0))
    message[3:5], message[30] = codes, n
    return bytes(message)


def data(sent):
    """What was sent, but closing the printer."""
    return [data for _, data in sent if data != 'closed']


class Sent(list):
    """What the printer was sent, and the phase and errors (error
    information 2) its status tells on USB, of a model by its series and
    model code, a QL-800 by default, how long it stays on unused, and whether
    it takes what it is told and answers what it holds; the writes that fail
    and the error each fails with, or a list of them, None where it does not
    fail, one per write, what it still has to say when it is opened
    (pending), the messages it sends once told (after) and before its
    answer to an ask (late), and the error reading fails with once asked."""
    phase, error, codes, held, takes, answers = WAITING, 0, (0x34, 0x38), 2, True, True

    def __init__(self):
        super().__init__()
        self.fails, self.pending, self.after, self.late, self.read_fails = {}, [], [], [], None


@pytest.fixture
def written(monkeypatch):
    """What the printer was sent on USB, its status requests answered, and
    anything sent on the network."""
    sent = Sent()
    monkeypatch.setattr(usb, 'setting_frame', lambda model: dataclasses.replace(commands.setting_frame(model), settled=0.02))

    class Backend:
        def __init__(self, device_specifier):
            self.device, self.replies = device_specifier, list(sent.pending)

        def write(self, data, timeout=None, request=False):
            if data == b'\x1b\x69\x53':
                reply = bytearray(status(REPLY, phase=sent.phase, error=sent.error))
                reply[3:5] = sent.codes
                self.replies.append(bytes(reply))
                return
            sent.append((self.device, data))
            error = sent.fails.get(data)
            if isinstance(error, list):
                error = error.pop(0) if error else None
            if error:
                raise error
            if data == SET_END:
                self.replies += sent.after
            if data.startswith(b'\x1biUA\x00') and sent.takes:
                sent.held = data.removesuffix(b'\x1biUA\x02\x00\x00')[-1]
            elif data.startswith(b'\x1biUA\x01'):
                self.asked = True
                self.replies += sent.late + [report(sent.held, sent.codes)] * sent.answers

        def read(self, length=32):
            if sent.read_fails and getattr(self, 'asked', False):
                raise sent.read_fails
            return self.replies.pop(0) if self.replies else b''

        def dispose(self):
            sent.append((self.device, 'closed'))
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setattr(network, 'send', lambda data, device: sent.append((device, data)))
    # One that tells no model is told, see test_switch_off_goes_to_no_printer_on_usb_that_tells_another_model
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: '')
    without_status(monkeypatch)
    return sent


def settings(client, device, model, **changes):
    return client.post('/labeldesigner/api/settings', data={'printer': device, 'model': model, **changes})


def test_switch_off_is_a_setting_of_the_ql_700_and_the_ql_800_family():
    for model in ('QL-700', 'QL-800', 'QL-810W', 'QL-820NWB'):
        assert DRIVER.capabilities(model)['switch_off']
        assert printer_settings.checked({'switch_off': '10'}, model) == {'switch_off': '10'}
        # Not on a connection it is not told on, see test_switch_off_goes_to_no_printer_on_a_network_or_bluetooth
        with pytest.raises(ValueError, match=printer_settings.NO_SWITCH_OFF):
            printer_settings.checked({'switch_off': '10'}, model, own_caps={'switch_off': []})
        assert printer_settings.checked({'switch_off': 'never'}, model) == {'switch_off': 'never'}
    for model in ('QL-570', 'QL-1100', 'PT-P750W', 'TD-4420DN', 'Zebra/ZPL', 'Niimbot/B1'):
        with pytest.raises(ValueError, match=printer_settings.NO_SWITCH_OFF):
            printer_settings.checked({'switch_off': '10'}, model)
    for value in ('0', '5', '70', 'off'):
        with pytest.raises(ValueError, match='^settings are'):
            printer_settings.checked({'switch_off': value}, 'QL-800')
    assert printer_settings.NO_SWITCH_OFF in refusals.MESSAGES and LOGGED in refusals.MESSAGES


def test_switch_off_is_kept_for_the_models_that_take_it_and_not_printed_with():
    data = {'printers': {printer_settings.key(USB): {'switch_off': '30', 'cut': 'last'}}}
    assert printer_settings.of_printer(data, USB, 'QL-810W') == {'switch_off': '30', 'cut': 'last'}
    # Of any model, but none it is not told
    assert printer_settings.of_printer(data, USB) == {'switch_off': '30', 'cut': 'last'}
    assert printer_settings.of_printer({'printers': {printer_settings.key(USB): {'switch_off': '5'}}}, USB) == {}
    assert printer_settings.of_printer(data, USB, 'QL-1100') == {'cut': 'last'}
    assert printer_settings.for_printing({'switch_off': '30', 'cut': 'last'}, 'QL-810W', {}) == {'cut': 'last'}
    # Another model chosen for the demo printer
    fitted = printer_settings.fitted(data, USB, 'QL-1100', '62')
    assert 'switch_off' not in fitted['printers'][printer_settings.key(USB)]


@pytest.mark.parametrize('value, n', [('never', 0), ('10', 1), ('30', 3), ('60', 6)])
def test_switch_off_is_told_to_a_printer_on_usb_as_it_is_chosen(tmp_path, written, value, n):
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off=value)
    assert r.status_code == 200 and r.get_json()['settings']['switch_off'] == value
    assert written == [(USB, sent) for sent in told(n)] + [(USB, 'closed')]


@pytest.mark.parametrize('model, device', [('QL-810W', NETWORK), ('QL-820NWB', NETWORK), ('QL-820NWB', BLUETOOTH),
                                           # e.g. behind a print server
                                           ('QL-800', NETWORK)])
def test_switch_off_goes_to_no_printer_on_a_network_or_bluetooth(tmp_path, written, model, device):
    # Brother's User's Guide: "Auto Power Off is disabled when connecting with
    # wireless network, wired network (QL-820NWB only), or Bluetooth connection"
    client = make_client(tmp_path, empty_repo=True, model=model, printer=device)
    r = settings(client, device, model, switch_off='20')
    assert (r.status_code, r.get_json()['message'], written) == (400, printer_settings.NO_SWITCH_OFF, [])
    with pytest.raises(ValueError):
        DRIVER.switch_off(device, model, 20)
    assert written == []


@pytest.mark.parametrize('device, offered', [(USB, True), ('/dev/usb/lp0', True), ('usb://0x04f9:0x209c', True),
                                             ('usbip://192.0.2.7/1-1', True), ('simulation', True), (NETWORK, False),
                                             (BLUETOOTH, False), ('TCP://192.0.2.5', False), ('?', True)])
def test_switch_off_is_offered_for_a_printer_on_usb_only(device, offered):
    caps = {**DRIVER.capabilities('QL-820NWB'), **DRIVER.device_capabilities(device, 'QL-820NWB')}
    assert bool(caps['switch_off']) is offered
    # Not told of other models
    assert DRIVER.device_capabilities(device, 'QL-1100') == {}


@pytest.mark.parametrize('device, caps', [(NETWORK, {'switch_off': []}), (BLUETOOTH, {'switch_off': []}), (USB, {})])
def test_status_tells_the_label_designer_where_switch_off_is_offered(device, caps):
    # Its Settings card shows it as the capabilities of the printer list it
    from app.labeldesigner import routes
    assert routes._own_caps(device, 'QL-820NWB', {}) == caps


def test_switch_off_hint_names_what_keeps_a_printer_on():
    assert {model: DRIVER.capabilities(model)['stays_on_while'] for model in ('QL-700', 'QL-800', 'QL-810W', 'QL-820NWB', 'QL-1100')} == {
        'QL-700': '', 'QL-800': '', 'QL-810W': 'wifi', 'QL-820NWB': 'network', 'QL-1100': ''}


@pytest.mark.parametrize('error, told', [(OSError(errno.ENODEV, 'No such device'), f'{printer.NOT_SWITCHED}: The printer is switched off or not connected'),
                                         (OSError(errno.EIO, 'Input/output error'), LOGGED)])
def test_switch_off_a_printer_does_not_take_is_not_kept(tmp_path, monkeypatch, written, error, told):
    # Kept as it was before
    def unreachable(command, query, expected, device, model):
        raise error
    monkeypatch.setattr(usb, 'send_setting', unreachable)
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=USB)
    r = settings(client, USB, 'QL-810W', switch_off='20')
    assert (r.status_code, r.get_json()['message']) == (502, told)
    assert 'switch_off' not in client.get('/labeldesigner/api/settings', query_string={'printer': USB}).get_json()


def test_switch_off_waits_for_no_job_of_a_busy_printer(tmp_path, monkeypatch, written):
    monkeypatch.setattr(devices, 'device_lock', lambda device, **_: contextlib.nullcontext(False))
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=USB)
    r = settings(client, USB, 'QL-810W', switch_off='20')
    assert (r.status_code, r.get_json()['message'], written) == (503, printer.BUSY, [])


def test_switch_off_left_as_set_on_the_printer_tells_it_nothing(tmp_path, written):
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    settings(client, USB, 'QL-800', switch_off='10')
    written.clear()
    r = settings(client, USB, 'QL-800', switch_off='')
    assert r.status_code == 200 and 'switch_off' not in r.get_json()['settings'] and written == []


def test_switch_off_of_another_model_is_refused_untold(tmp_path, written):
    client = make_client(tmp_path, empty_repo=True, model='QL-1100', printer=USB)
    r = settings(client, USB, 'QL-1100', switch_off='10')
    assert (r.status_code, r.get_json()['message'], written) == (400, printer_settings.NO_SWITCH_OFF, [])


def test_demo_printer_keeps_switch_off_and_tells_nothing(tmp_path, written):
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer='simulation')
    r = settings(client, 'simulation', 'QL-800', switch_off='40')
    assert r.status_code == 200 and r.get_json()['settings']['switch_off'] == '40' and written == []


@pytest.mark.parametrize('model, tell, ask', [('QL-800', b'\x1b\x69\x55\x41\x00\x03', b'\x1b\x69\x55\x41\x01'),
                                              ('QL-810W', b'\x1b\x69\x55\x41\x00\x00\x03\x1b\x69\x55\x41\x02\x00\x00', b'\x1b\x69\x55\x41\x01\x00'),
                                              ('QL-820NWB', b'\x1b\x69\x55\x41\x00\x00\x03\x1b\x69\x55\x41\x02\x00\x00', b'\x1b\x69\x55\x41\x01\x00')])
def test_switch_off_is_told_and_asked_back_as_brothers_tool_does(tmp_path, written, model, tell, ask):
    # Each after ESC @ and raster mode, ended so that the printer waits for no job
    # (Printer Setting Tool 1.3.5); the QL-810W and QL-820NWB name the timer of the AC adapter
    written.codes = (MODELS[model].series_code, MODELS[model].model_code)
    client = make_client(tmp_path, empty_repo=True, model=model, printer=USB)
    assert settings(client, USB, model, switch_off='30').status_code == 200
    assert data(written) == [b'\x1b\x40\x1b\x69\x61\x01', tell, b'\x1b\x7e\x53\x1b\x69\x61\xff',
                             b'\x1b\x40\x1b\x69\x61\x01', ask, b'\x1b\x69\x61\xff']


@pytest.mark.parametrize('value, n', [('never', 0), ('30', 3)])
def test_a_ql_700_is_told_and_asked_back_as_the_utility_of_its_driver_does(tmp_path, written, value, n):
    # Raster mode before, neither ESC @, ESC ~ S nor ESC i a FF
    written.codes = (MODELS['QL-700'].series_code, MODELS['QL-700'].model_code)
    client = make_client(tmp_path, empty_repo=True, model='QL-700', printer=USB)
    assert settings(client, USB, 'QL-700', switch_off=value).status_code == 200
    assert data(written) == [b'\x1b\x69\x61\x01', b'\x1b\x69\x55\x41\x00' + bytes([n]), b'\x1b\x69\x61\x01', b'\x1b\x69\x55\x41\x01']


def test_a_ql_700_that_holds_another_did_not_take_it_and_one_that_does_not_answer_keeps_it(monkeypatch, written):
    monkeypatch.setattr(usb, 'SETTING_WAIT', 0.05)
    written.codes, written.takes = (MODELS['QL-700'].series_code, MODELS['QL-700'].model_code), False
    with pytest.raises(devices.Refused, match=SWITCH_OFF_NOT_TAKEN):
        DRIVER.switch_off(USB, 'QL-700', 10)
    written.answers = False
    DRIVER.switch_off(USB, 'QL-700', 10)
    assert data(written) == told(1, 'QL-700') * 2


def test_a_ql_700_may_hold_a_setting_whose_write_failed(written):
    # Nothing it is sent after keeps the setting, as ESC ~ S does on the others
    written.codes = (MODELS['QL-700'].series_code, MODELS['QL-700'].model_code)
    written.fails = {told(1, 'QL-700')[1]: TimeoutError('not sent')}
    with pytest.raises(devices.Refused, match=SWITCH_OFF_UNSURE):
        DRIVER.switch_off(USB, 'QL-700', 10)
    assert data(written) == told(1, 'QL-700')[:2]
    # Raster mode alone sets nothing
    written.clear()
    written.fails = {told(1, 'QL-700')[0]: TimeoutError('not sent')}
    with pytest.raises(TimeoutError):
        DRIVER.switch_off(USB, 'QL-700', 10)
    assert data(written) == told(1, 'QL-700')[:1]


@pytest.mark.parametrize('model', TWO_TIMERS)
def test_a_printer_of_two_timers_is_told_never_as_brothers_tool_does(tmp_path, written, model):
    # Auto Power Off (AC/DC) None of the Printer Setting Tool: the value 0 in the form of the minutes
    assert DRIVER.capabilities(model)['switch_off'] == ['never', '10', '20', '30', '40', '50', '60']
    written.codes = (MODELS[model].series_code, MODELS[model].model_code)
    client = make_client(tmp_path, empty_repo=True, model=model, printer=USB)
    r = settings(client, USB, model, switch_off='never')
    assert (r.status_code, r.get_json()['settings']['switch_off'], written.held) == (200, 'never', 0)
    assert data(written) == [b'\x1b\x40\x1b\x69\x61\x01', b'\x1b\x69\x55\x41\x00\x00\x00\x1b\x69\x55\x41\x02\x00\x00',
                             b'\x1b\x7e\x53\x1b\x69\x61\xff', b'\x1b\x40\x1b\x69\x61\x01', b'\x1b\x69\x55\x41\x01\x00', b'\x1b\x69\x61\xff']


@pytest.mark.parametrize('model', TWO_TIMERS)
def test_never_a_printer_of_two_timers_does_not_take_is_refused_and_not_kept(tmp_path, written, model):
    # It still holds 10 minutes
    written.codes, written.takes, written.held = (MODELS[model].series_code, MODELS[model].model_code), False, 1
    client = make_client(tmp_path, empty_repo=True, model=model, printer=USB)
    r = settings(client, USB, model, switch_off='never')
    assert (r.status_code, r.get_json()['message'], data(written)) == (502, SWITCH_OFF_NOT_TAKEN, told(0, model))
    assert 'switch_off' not in client.get('/labeldesigner/api/settings', query_string={'printer': USB}).get_json()


def test_switch_off_the_printer_does_not_take_is_refused_and_not_kept(tmp_path, written):
    # It answers what it holds, e.g. a QL-810W told never
    written.takes = False
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10', cut='last')
    assert (r.status_code, r.get_json()['message'], data(written)) == (502, SWITCH_OFF_NOT_TAKEN, told(1))
    kept = client.get('/labeldesigner/api/settings', query_string={'printer': USB}).get_json()
    assert kept['cut'] == 'last' and 'switch_off' not in kept and SWITCH_OFF_NOT_TAKEN in refusals.MESSAGES


def test_switch_off_the_printer_held_already_is_taken(tmp_path, written):
    # It answers what it was told
    written.takes = False
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='20')
    assert r.status_code == 200 and r.get_json()['settings']['switch_off'] == '20' and data(written) == told(2)


def test_switch_off_of_a_printer_that_does_not_tell_what_it_holds_is_kept_as_told(tmp_path, monkeypatch, written):
    monkeypatch.setattr(usb, 'SETTING_WAIT', 0.05)
    written.answers = False
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert r.status_code == 200 and r.get_json()['settings']['switch_off'] == '10' and data(written) == told(1)


def test_switch_off_reads_what_the_printer_still_says_before_asking(monkeypatch, written):
    # An answer it still had to give, e.g. to a setting asked before, is not taken for the one asked
    key = devices.lock_key(USB)
    status_of = usb.get_status

    def still_saying(printer, key):
        state = status_of(printer, key=key)
        usb._unanswered[key], usb._asked[key] = 2, time.monotonic()
        printer.replies += [report(5), status(REPLY), status(ERROR, error=0x10)]
        return state
    monkeypatch.setattr(usb, 'get_status', still_saying)
    DRIVER.switch_off(USB, 'QL-800', 10)
    # A reply to a status request counted off, so that it is asked again, an error kept
    assert (usb._unanswered[key], key in usb._asked, usb._resting(key)) == (1, False, False)
    assert devices.status_cache[key]['errors']


def test_switch_off_asks_once_the_printer_is_silent_for_a_while(monkeypatch):
    # What it still says may come in turns: an answer it still had to give is not taken for the one asked
    class Backend:
        def __init__(self, device_specifier):
            self.coming, self.held = [], 2

        def write(self, data, timeout=None, request=False):
            now = time.monotonic()
            if data == b'\x1b\x69\x53':
                self.coming.append((now, status(REPLY)))
            elif data.startswith(b'\x1biUA\x00'):
                self.held = data[-1]
            elif data == SET_END:
                self.coming += [(now + 0.1, status(PHASE_CHANGE)), (now + 0.25, report(5))]
            elif data == b'\x1biUA\x01':
                self.coming.append((now, report(self.held)))

        def read(self, length=32):
            return self.coming.pop(0)[1] if self.coming and self.coming[0][0] <= time.monotonic() else b''

        def dispose(self):
            pass
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    # Not waiting longer
    within(3, lambda: DRIVER.switch_off(USB, 'QL-800', 10))


def test_switch_off_waits_for_the_answer_of_the_printer(monkeypatch):
    # e.g. about 150 ms on USB, over USB/IP a round trip more
    sent = []

    class Backend:
        def __init__(self, device_specifier):
            self.replies, self.at = [], 0

        def write(self, data, timeout=None, request=False):
            sent.append(data)
            if data == b'\x1b\x69\x53':
                self.replies.append(status(REPLY))
            elif data == b'\x1biUA\x01':
                # After bytes that begin no message, the first piece ending in its header
                self.replies.append(b'\x00' * 15 + report(3))
                self.at = time.monotonic() + 0.3

        def read(self, length=32):
            if time.monotonic() < self.at or not self.replies:
                return b''
            # In pieces
            reply = self.replies[0][:min(length, 16)]
            self.replies[0] = self.replies[0][len(reply):]
            if not self.replies[0]:
                self.replies.pop(0)
            return reply

        def dispose(self):
            pass
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    with pytest.raises(devices.Refused, match=SWITCH_OFF_NOT_TAKEN):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert sent[-1] == b'\x1bia\xff'


def test_switch_off_asks_a_printer_that_keeps_talking_after_a_while(monkeypatch):
    # Not silent long enough to be asked, e.g. one that tells phase changes
    reads = []

    class Backend:
        def __init__(self, device_specifier):
            self.replies = []

        def write(self, data, timeout=None, request=False):
            if data == b'\x1b\x69\x53':
                self.replies.append(status(REPLY))
            elif data == b'\x1biUA\x01':
                self.replies.append(report(1))

        def read(self, length=32):
            reads.append(length)
            if len(reads) > 1000:
                pytest.fail('read on and on')
            time.sleep(0.005)
            return self.replies.pop(0) if self.replies else status(PHASE_CHANGE)

        def dispose(self):
            pass
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setattr(usb, 'SETTING_WAIT', 0.1)
    DRIVER.switch_off(USB, 'QL-800', 10)


def test_switch_off_not_written_whole_only_leaves_raster_mode(written):
    # ESC ~ S would keep what came of it, without ESC i a FF the printer would wait for a job
    written.fails = {told(1)[1]: TimeoutError('not sent')}
    with pytest.raises(TimeoutError):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert data(written) == [START, told(1)[1], ASKED_END]


def test_switch_off_tells_why_the_printer_took_nothing_where_it_cannot_leave_raster_mode_either(written):
    # Not what leaving it failed with
    written.fails = {told(1)[1]: TimeoutError('not sent'), ASKED_END: OSError(errno.EIO, 'Input/output error')}
    with pytest.raises(TimeoutError, match='not sent'):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert data(written) == [START, told(1)[1], ASKED_END]


def test_switch_off_the_printer_took_is_kept_where_it_cannot_be_asked(tmp_path, written):
    # It holds it as told
    written.fails = {told(1)[4]: OSError(errno.EIO, 'Input/output error')}
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['settings']['switch_off'], data(written)) == (200, '10', told(1)[:5] + [ASKED_END])


def test_switch_off_the_printer_may_hold_says_so(tmp_path, written):
    # Not told to keep it, ESC ~ S, it may hold it all the same: out of raster mode, not kept, to be told again
    written.fails = {SET_END: OSError(errno.EIO, 'Input/output error')}
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], data(written)) == (502, SWITCH_OFF_UNSURE, told(1)[:3] + [ASKED_END])
    assert 'switch_off' not in client.get('/labeldesigner/api/settings', query_string={'printer': USB}).get_json()
    assert SWITCH_OFF_UNSURE in refusals.MESSAGES


@pytest.mark.parametrize('takes, code', [(True, 200), (False, 502)])
def test_switch_off_answered_stands_where_asking_cannot_be_ended(tmp_path, written, takes, code):
    written.takes, written.fails = takes, {ASKED_END: OSError(errno.EIO, 'Input/output error')}
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, data(written)) == (code, told(1))
    assert r.status_code == 200 or r.get_json()['message'] == SWITCH_OFF_NOT_TAKEN


def test_switch_off_takes_the_answer_of_its_own_ask_after_one_that_came_late(tmp_path, monkeypatch, written):
    # The answer to the ask before, which did not come in time, comes first
    monkeypatch.setattr(usb, 'SETTING_WAIT', 0.2)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    written.answers = False
    assert settings(client, USB, 'QL-800', switch_off='10').status_code == 200
    assert devices.lock_key(USB) in usb._setting_unanswered
    # Not waiting for more once it came
    monkeypatch.setattr(usb, 'SETTING_WAIT', 2.0)
    written.answers, written.late = True, [report(1)]
    start = time.monotonic()
    r = settings(client, USB, 'QL-800', switch_off='30')
    assert (r.status_code, r.get_json()['settings']['switch_off']) == (200, '30') and time.monotonic() - start < 1.0
    assert devices.lock_key(USB) not in usb._setting_unanswered


@pytest.mark.parametrize('takes, code, message', [(True, 200, None), (False, 502, SWITCH_OFF_UNSURE)])
def test_switch_off_takes_a_lone_answer_after_an_ask_that_was_not_answered_where_it_is_the_one_told(
        tmp_path, monkeypatch, written, takes, code, message):
    # Else it may answer the ask before, its own answer still to come
    monkeypatch.setattr(usb, 'SETTING_WAIT', 0.2)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    written.answers = False
    assert settings(client, USB, 'QL-800', switch_off='10').status_code == 200
    written.answers, written.takes = True, takes
    r = settings(client, USB, 'QL-800', switch_off='30')
    assert (r.status_code, r.get_json().get('message')) == (code, message)
    # Then waited for no more: the next answer is that of its own ask
    assert devices.lock_key(USB) not in usb._setting_unanswered
    written.takes = False
    r = settings(client, USB, 'QL-800', switch_off='40')
    assert (r.status_code, r.get_json()['message']) == (502, SWITCH_OFF_NOT_TAKEN)


def test_switch_off_takes_the_answer_after_a_late_one_its_status_read(tmp_path, written):
    # Read before it is asked, with its status
    usb._setting_unanswered[devices.lock_key(USB)] = time.monotonic()
    written.pending, written.takes = [report(5)], False
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message']) == (502, SWITCH_OFF_NOT_TAKEN)


def test_switch_off_takes_no_error_of_a_reply_owed_from_before(tmp_path, written):
    # Told before it was written, it says nothing of it: as without an answer
    written.answers, written.after = False, [status(REPLY, error=0x10)]
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['settings']['switch_off']) == (200, '10')


@pytest.mark.parametrize('when', ['after', 'late'])
def test_switch_off_the_printer_tells_an_error_for_is_refused_and_not_kept(tmp_path, written, when):
    # e.g. its cover opened meanwhile, once told or asked: it may hold it or not
    written.answers = False
    setattr(written, when, [status(ERROR, error=0x10)])
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], data(written)) == (502, SWITCH_OFF_UNSURE, told(1))
    assert 'switch_off' not in client.get('/labeldesigner/api/settings', query_string={'printer': USB}).get_json()


def test_switch_off_over_a_link_given_up_lets_the_printer_rest(monkeypatch, written):
    # Its USB/IP host resets it: not opened again at once, see usb._not_taken()
    monkeypatch.setattr(backends, 'given_up', lambda printer: True)
    written.fails = {told(1)[1]: TimeoutError('not sent')}
    with pytest.raises(TimeoutError):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert usb._resting(devices.lock_key(USB))


def test_switch_off_asked_but_not_read_waits_for_that_answer_next_time(written):
    # It may still come
    written.read_fails = OSError(errno.EIO, 'Input/output error')
    DRIVER.switch_off(USB, 'QL-800', 10)
    assert devices.lock_key(USB) in usb._setting_unanswered and data(written)[-1] == ASKED_END


def test_switch_off_keeps_an_ask_unanswered_where_asking_again_fails(monkeypatch, written):
    # Its answer may still come
    key = devices.lock_key(USB)
    usb._setting_unanswered[key] = asked = time.monotonic()
    written.fails = {told(1)[4]: OSError(errno.EIO, 'Input/output error')}
    DRIVER.switch_off(USB, 'QL-800', 10)
    assert usb._setting_unanswered[key] == asked


def test_switch_off_leaves_raster_mode_where_it_is_not_begun_whole(written):
    written.fails = {START: TimeoutError('not sent')}
    with pytest.raises(TimeoutError):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert data(written) == [START, ASKED_END]


def test_switch_off_leaves_raster_mode_where_asking_is_not_begun_whole(tmp_path, written):
    # Told, kept as told
    written.fails = {START: [None, TimeoutError('not sent')]}
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    assert settings(client, USB, 'QL-800', switch_off='10').status_code == 200
    assert data(written) == told(1)[:4] + [ASKED_END]


def test_switch_off_ends_raster_mode_also_past_its_time(monkeypatch):
    timeouts = {}

    class Backend:
        def __init__(self, device_specifier):
            self.replies = []

        def write(self, data, timeout=None, request=False):
            timeouts[data] = timeout
            if data == b'\x1b\x69\x53':
                self.replies.append(status(REPLY))
            elif data == told(1)[4]:
                self.replies.append(report(1))

        def read(self, length=32):
            return self.replies.pop(0) if self.replies else b''

        def dispose(self):
            pass
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setattr(usb, 'SETTING_TIME', 0)
    DRIVER.switch_off(USB, 'QL-800', 10)
    assert (timeouts[SET_END], timeouts[ASKED_END], timeouts[told(1)[1]]) == (usb.REPLY_WAIT, usb.REPLY_WAIT, 0)


def test_switch_off_the_printer_may_hold_is_asked_its_status_as_before(monkeypatch, written):
    # It answered: a status request outstanding stays so
    key = devices.lock_key(USB)
    status_of = usb.get_status

    def outstanding(printer, key):
        state = status_of(printer, key=key)
        usb._asked[key] = time.monotonic()
        return state
    monkeypatch.setattr(usb, 'get_status', outstanding)
    written.fails = {SET_END: OSError(errno.EIO, 'Input/output error')}
    with pytest.raises(devices.Refused, match=SWITCH_OFF_UNSURE):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert key in usb._asked


@pytest.mark.parametrize('since', [0, usb.ASK_AGAIN + 1])
def test_switch_off_waits_for_no_answer_that_came_or_is_long_owed(monkeypatch, written, since):
    # Read before it is asked, or asked longer than ASK_AGAIN ago: its answer is the first
    key = devices.lock_key(USB)
    status_of = usb.get_status

    def answered_late(printer, key):
        state = status_of(printer, key=key)
        if not since:
            printer.replies.append(report(5))
        return state
    monkeypatch.setattr(usb, 'get_status', answered_late)
    monkeypatch.setattr(usb, 'SETTING_WAIT', 2.0)
    usb._setting_unanswered[key] = time.monotonic() - since
    start = time.monotonic()
    DRIVER.switch_off(USB, 'QL-800', 10)
    assert time.monotonic() - start < 1.0


def test_switch_off_holds_the_printer_for_a_while_only(monkeypatch):
    # e.g. one that keeps talking and does not answer: the status lock is held meanwhile
    class Backend:
        def __init__(self, device_specifier):
            self.replies = []

        def write(self, data, timeout=None, request=False):
            if data == b'\x1b\x69\x53':
                self.replies.append(status(REPLY))
            else:
                timeouts.append(timeout)

        def read(self, length=32):
            time.sleep(0.005)
            return self.replies.pop(0) if self.replies else status(PHASE_CHANGE)

        def dispose(self):
            pass
    timeouts = []
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setattr(usb, 'SETTING_TIME', 0.5)
    within(1.2, lambda: DRIVER.switch_off(USB, 'QL-800', 10))
    assert len(timeouts) == 6 and all(0 <= timeout <= 0.5 for timeout in timeouts)


def test_switch_off_refused_for_a_reason_not_listed_says_it_is_logged(tmp_path, monkeypatch, written):
    from app.labeldesigner import routes
    monkeypatch.setattr(routes, 'tell_switch_off', lambda device, model, value: 'A reason no list names')
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message']) == (502, LOGGED)


@pytest.mark.parametrize('minutes', [15, 70])
def test_switch_off_goes_to_no_printer_as_no_choice(written, minutes):
    with pytest.raises(ValueError):
        DRIVER.switch_off(USB, 'QL-800', minutes)
    assert written == []
    with pytest.raises(ValueError, match='^settings are'):
        printer_settings.checked({'switch_off': '60'}, 'QL-800', own_caps={'switch_off': ['10', '20']})


def test_switch_off_on_a_usb_device_without_a_printer_interface_is_a_printer_problem(tmp_path, monkeypatch, written):
    def no_interface(device_specifier):
        raise backends.NoInterface('no printer interface')
    monkeypatch.setattr(backends, 'KernelPrinter', no_interface)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message']) == (502, LOGGED)


def test_switch_off_is_told_first_then_kept_and_told_as_asked(tmp_path, monkeypatch, written):
    # Status queries meanwhile tell it as being asked, not as printing
    locks = []
    lock = devices.device_lock

    @contextlib.contextmanager
    def noting(device, **kwargs):
        locks.append(kwargs)
        with lock(device, **kwargs) as acquired:
            yield acquired
    monkeypatch.setattr(devices, 'device_lock', noting)
    from app.labeldesigner import routes
    write = routes._write_atomically
    monkeypatch.setattr(routes, '_write_atomically', lambda path, data: (written.append('kept'), write(path, data)))
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    assert settings(client, USB, 'QL-800', switch_off='10').status_code == 200
    assert written == [(USB, sent) for sent in told(1)] + [(USB, 'closed'), 'kept'] and not any(k.get('job') for k in locks)
    # Not waiting long for a job, the settings of the server wait meanwhile
    assert {'timeout': devices.STATUS_LOCK_TIMEOUT, 'query': True} in locks


def test_switch_off_told_but_not_kept_says_so(tmp_path, monkeypatch, written):
    from app.labeldesigner import routes

    def full(path, data):
        raise OSError(errno.ENOSPC, 'No space left on device')
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    monkeypatch.setattr(routes, '_write_atomically', full)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], data(written)) == (500, printer.SWITCHED_NOT_KEPT, told(1))
    assert printer.SWITCHED_NOT_KEPT in refusals.MESSAGES


def test_switch_off_goes_to_no_printer_on_usb_that_still_prints(tmp_path, written):
    # It would take the setting as part of the job, e.g., one given up meanwhile
    written.phase = PRINTING
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], written) == (503, devices.JOB_BUSY, [(USB, 'closed')])


def test_switch_off_of_a_printer_another_program_holds_tells_so(tmp_path, monkeypatch, written):
    def held(device_specifier):
        raise OSError(errno.EBUSY, 'Device or resource busy')
    monkeypatch.setattr(backends, 'KernelPrinter', held)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='20')
    assert (r.status_code, r.get_json()['message']) == (502, f'{printer.NOT_SWITCHED}: The printer is in use by another program')
    assert r.get_json()['message'] in refusals.MESSAGES


def test_switch_off_on_usb_that_fails_owes_the_replies_it_owed(monkeypatch):
    key = devices.lock_key(USB)

    class Backend:
        def __init__(self, device_specifier):
            pass

        def read(self, length=32):
            return b''

        def write(self, data, timeout=None, request=False):
            raise OSError(errno.ENODEV, 'No such device')

        def dispose(self):
            pass
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setitem(usb._unanswered, key, 2)
    monkeypatch.setitem(usb._asked, key, 1.0)
    with pytest.raises(OSError):
        DRIVER.switch_off(USB, 'QL-800', 30)
    # Asked at once once it is back, as a status query does
    assert (usb._unanswered[key], key in usb._asked) == (2, False)


def test_switch_off_of_a_printer_that_does_not_answer_keeps_its_request(monkeypatch, written):
    # Still owed, as a status query keeps it
    key = devices.lock_key(USB)
    monkeypatch.setattr(usb, 'get_status', lambda printer, key: (_ for _ in ()).throw(TimeoutError('timed out')))
    monkeypatch.setitem(usb._asked, key, 1.0)
    with pytest.raises(TimeoutError):
        DRIVER.switch_off(USB, 'QL-800', 30)
    assert key in usb._asked


def test_switch_off_goes_to_no_printer_shared_over_usbip_that_is_another_model(tmp_path, monkeypatch, written):
    # Its device ID names the model it is checked against
    shared, ql1100 = 'usbip://192.0.2.7/1-1', 'MFG:Brother;CMD:PT-CBP;MDL:QL-1100;CLS:PRINTER;'
    monkeypatch.setattr(usbip, 'connect', lambda device: SimpleNamespace(device_id=ql1100))
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: ql1100)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=shared)
    r = settings(client, shared, 'QL-800', switch_off='20')
    assert (r.status_code, r.get_json()['message'], written) == (400, printer_settings.NO_SWITCH_OFF, [])


def test_switch_off_a_printer_does_not_take_keeps_the_other_settings(tmp_path, monkeypatch, written):
    monkeypatch.setattr(usb, 'send_setting', lambda command, query, expected, device, model: (_ for _ in ()).throw(OSError(errno.ENODEV, 'No such device')))
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=USB)
    r = settings(client, USB, 'QL-810W', switch_off='20', cut='last')
    # Told in the answer as kept
    assert r.status_code == 502 and r.get_json()['settings']['cut'] == 'last' and 'switch_off' not in r.get_json()['settings']
    kept = client.get('/labeldesigner/api/settings', query_string={'printer': USB}).get_json()
    assert kept['cut'] == 'last' and 'switch_off' not in kept


def test_every_text_of_the_switch_off_is_a_fixed_message():
    assert set(printer.switch_off_messages()) <= set(refusals.MESSAGES)
    assert {printer.BUSY, devices.JOB_BUSY, devices.BRIEFLY_BUSY, LOGGED} <= set(refusals.MESSAGES)


def test_switch_off_on_usb_reads_what_the_printer_still_says_and_owes_no_reply(monkeypatch):
    # Its status asked first, the replies to status requests still owed are read
    read, key = [], devices.lock_key(USB)

    class Backend:
        def __init__(self, device_specifier):
            pass

        def read(self, length=32):
            return read.pop(0) if read else b''

        def write(self, data, timeout=None, request=False):
            if data == b'\x1b\x69\x53':
                read.append(status(REPLY))

        def dispose(self):
            pass
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setattr(usb, 'SETTING_WAIT', 0.05)
    monkeypatch.setitem(usb._unanswered, key, 2)
    monkeypatch.setitem(usb._asked, key, 1.0)
    DRIVER.switch_off(USB, 'QL-800', 30)
    assert (usb._unanswered[key], key in usb._asked) == (0, False)


def test_switch_off_a_printer_does_not_take_keeps_the_one_before(tmp_path, monkeypatch, written):
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    assert settings(client, USB, 'QL-800', switch_off='10').status_code == 200
    monkeypatch.setattr(usb, 'send_setting', lambda command, query, expected, device, model: (_ for _ in ()).throw(OSError(errno.ENODEV, 'No such device')))
    assert settings(client, USB, 'QL-800', switch_off='20').status_code == 502
    assert client.get('/labeldesigner/api/settings', query_string={'printer': USB}).get_json()['switch_off'] == '10'


def test_switch_off_choices_are_those_the_api_describes():
    import json
    from app.labeldesigner.drivers.base import SWITCH_OFF
    spec = json.load(open('app/labeldesigner/openapi.json'))
    assert spec['components']['schemas']['PrinterSettings']['properties']['switch_off']['enum'] == list(SWITCH_OFF)
    assert DRIVER.capabilities('QL-800')['switch_off'] == list(SWITCH_OFF) and DRIVER.capabilities('QL-1100')['switch_off'] == []


@pytest.mark.parametrize('error, code, message', [(ValueError(printer_settings.TOO_MANY_PRINTERS), 400, printer_settings.TOO_MANY_PRINTERS),
                                                  (printer_settings.Broken(), 500, printer_settings.BROKEN)])
def test_switch_off_the_settings_cannot_keep_is_refused_untold(tmp_path, monkeypatch, written, error, code, message):
    def refused(*args):
        raise error
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    monkeypatch.setattr(printer_settings, 'changed', refused)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], written) == (code, message, [])


@pytest.mark.parametrize('error', [ValueError(printer_settings.TOO_MANY_PRINTERS), printer_settings.Broken()])
def test_switch_off_told_but_refused_by_the_settings_meanwhile_says_so(tmp_path, monkeypatch, written, error):
    # e.g. another printer kept meanwhile: the printer took it all the same
    calls, changed = [], printer_settings.changed

    def refused_then(*args):
        calls.append(args)
        if len(calls) > 1:
            raise error
        return changed(*args)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    monkeypatch.setattr(printer_settings, 'changed', refused_then)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], data(written)) == (500, printer.SWITCHED_NOT_KEPT, told(1))


def test_switch_off_is_told_without_waiting_for_the_saves(tmp_path, monkeypatch, written):
    # Which a printer slow to answer would hold up, see routes._saving()
    from app.labeldesigner import routes
    monkeypatch.setattr(routes, 'SAVE_LOCK_TIMEOUT', 0.05)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    with routes._SAVING:
        r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], data(written)) == (500, printer.SWITCHED_NOT_KEPT, told(1))


def test_switch_off_waits_for_another_of_the_same_printer_for_a_while_only(tmp_path, monkeypatch, written):
    import threading
    from app.labeldesigner import routes
    monkeypatch.setattr(routes, 'SAVE_LOCK_TIMEOUT', 0.05)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    with routes._switching.setdefault(devices.lock_key(USB), threading.Lock()):
        r = settings(client, USB, 'QL-800', switch_off='10')
        # Not of another printer
        other = settings(client, 'file:///dev/usb/lp1', 'QL-800', switch_off='20')
    assert (r.status_code, r.get_json()['message'], other.status_code) == (503, devices.BRIEFLY_BUSY, 200)
    assert written == [('file:///dev/usb/lp1', sent) for sent in told(2)] + [('file:///dev/usb/lp1', 'closed')]


@pytest.mark.parametrize('error, reported', [(0x10, 'The printer reports: The cover is open'),
                                             (0x40, 'The printer reports: The labels cannot be fed')])
def test_switch_off_goes_to_no_printer_that_reports_an_error(tmp_path, written, error, reported):
    # It may not take it meanwhile: told its report, nothing kept
    written.error = error
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], [data for _, data in written if data != 'closed']) == (502, reported, [])
    assert 'switch_off' not in client.get('/labeldesigner/api/settings', query_string={'printer': USB}).get_json()
    assert reported in refusals.MESSAGES


@pytest.mark.parametrize('codes', [(0x34, 0x38), (0x34, 0x00)])
def test_switch_off_goes_to_no_printer_on_usb_whose_status_names_another_model(written, codes):
    # e.g. one whose device ID is not known, or of a model not known
    written.codes = codes
    with pytest.raises(devices.Refused, match=devices.OTHER_MODEL):
        DRIVER.switch_off(USB, 'QL-810W', 10)
    written.codes = (0x34, 0x39)
    DRIVER.switch_off(USB, 'QL-810W', 10)
    assert data(written) == told(1, 'QL-810W')


def test_switch_off_asks_no_device_id(monkeypatch, written):
    # Its status names the model; over USB/IP one that rests is not imported again
    asked = []
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: asked.append(connect) or '')
    DRIVER.switch_off(USB, 'QL-800', 10)
    assert asked == [] and devices.OTHER_MODEL in refusals.MESSAGES


def test_switch_off_of_a_printer_that_prints_keeps_its_request(monkeypatch, written):
    # Still owed, the next status query waits for it
    key = devices.lock_key(USB)
    monkeypatch.setattr(usb, 'get_status', lambda printer, key: {'model': 'QL-800', 'errors': [], 'phase_type': 'Printing state'})
    monkeypatch.setitem(usb._unanswered, key, 1)
    monkeypatch.setitem(usb._asked, key, 1.0)
    with pytest.raises(devices.Refused, match=devices.JOB_BUSY):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert key in usb._asked


def test_demo_printer_whose_settings_are_busy_is_told_so(tmp_path, monkeypatch, written):
    # It was told nothing, the change is tried again
    from app.labeldesigner import routes

    @contextlib.contextmanager
    def busy(folder):
        raise routes.LabelsBusy()
        yield
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer='simulation')
    monkeypatch.setattr(routes, '_saving', busy)
    r = settings(client, 'simulation', 'QL-800', switch_off='10')
    assert r.status_code == 503 and r.get_json()['message'] != printer.SWITCHED_NOT_KEPT and written == []


def test_switch_off_is_told_and_kept_one_change_at_a_time(tmp_path, monkeypatch, written):
    # Two changes at once: the printer keeps what is kept here
    from app.labeldesigner import routes
    held = []
    tell = routes.tell_switch_off
    write = routes._write_atomically
    locks = lambda: (routes._switching[devices.lock_key(USB)].locked(), routes._SAVING.locked())  # noqa: E731
    monkeypatch.setattr(routes, 'tell_switch_off', lambda *args: held.append(locks()) or tell(*args))
    monkeypatch.setattr(routes, '_write_atomically', lambda *args: held.append(locks()) or write(*args))
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    assert settings(client, USB, 'QL-800', switch_off='10').status_code == 200
    assert held == [(True, False), (True, True)] and locks() == (False, False)


@pytest.mark.parametrize('before, after, code', [('QL-1100', 'QL-800', 200), ('QL-800', 'QL-1100', 400)])
def test_demo_printer_of_another_model_takes_switch_off_as_that_model(tmp_path, written, before, after, code):
    client = make_client(tmp_path, empty_repo=True, model=before, printer='simulation')
    assert settings(client, 'simulation', before, demo_model=before).status_code == 200
    r = client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'demo_model': after, 'switch_off': '10'})
    assert r.status_code == code and written == []


def test_switch_off_leaves_a_printer_alone_that_rests(monkeypatch, written):
    # Over USB/IP opening it would import it again, see usb._resting()
    monkeypatch.setattr(usb, '_resting', lambda key: True)
    with pytest.raises(TimeoutError):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert written == []


def test_switch_off_of_a_printer_that_is_gone_asks_it_at_once_when_back(monkeypatch):
    key = devices.lock_key(USB)

    def gone(device_specifier):
        raise OSError(errno.ENODEV, 'No such device')
    monkeypatch.setattr(backends, 'KernelPrinter', gone)
    monkeypatch.setitem(usb._asked, key, 1.0)
    with pytest.raises(OSError):
        DRIVER.switch_off(USB, 'QL-800', 10)
    assert key not in usb._asked


def test_switch_off_keeps_the_status_it_read(monkeypatch, written):
    monkeypatch.setitem(devices.status_cache, devices.lock_key(USB), {'status_type': 'old'})
    DRIVER.switch_off(USB, 'QL-800', 10)
    assert devices.status_cache[devices.lock_key(USB)]['phase_type'] == 'Waiting to receive'


@pytest.mark.parametrize('device, refuse', [('simulation', False), (USB, True)])
def test_settings_not_saved_after_a_switch_off_told_to_no_printer_say_so(tmp_path, monkeypatch, written, device, refuse):
    # The demo printer is told nothing, a refusing printer took nothing
    from app.labeldesigner import refusals as texts, routes

    def full(path, data):
        raise OSError(errno.ENOSPC, 'No space left on device')
    if refuse:
        monkeypatch.setattr(usb, 'send_setting', lambda command, query, expected, device, model: (_ for _ in ()).throw(OSError(errno.ENODEV, 'No such device')))
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=device)
    monkeypatch.setattr(routes, '_write_atomically', full)
    r = settings(client, device, 'QL-800', switch_off='10', cut='last')
    assert (r.status_code, r.get_json()['message']) == (500, texts.SETTINGS_NOT_SAVED)


@pytest.mark.parametrize('job, told', [(False, devices.BRIEFLY_BUSY), (True, printer.BUSY)])
def test_switch_off_of_a_printer_held_meanwhile_tells_by_what(monkeypatch, written, job, told):
    # A status query holding it is no print job
    import threading
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.05)
    holding, done = threading.Event(), threading.Event()

    def hold():
        with devices.device_lock(USB, job=job, query=not job):
            holding.set()
            done.wait(5)
    threading.Thread(target=hold, daemon=True).start()
    holding.wait(5)
    try:
        assert printer.switch_off(USB, 'QL-800', '10') == told
    finally:
        done.set()
    assert written == [] and told in refusals.MESSAGES


def test_switch_off_is_written_in_time(monkeypatch):
    # Not waiting on a printer that stalls, see usb.JOB_REPLY_WAIT
    timeouts = []

    class Backend:
        def __init__(self, device_specifier):
            self.replies = []

        def write(self, data, timeout=None, request=False):
            timeouts.append((data, timeout))
            if data == b'\x1b\x69\x53':
                self.replies.append(status(REPLY))

        def read(self, length=32):
            return self.replies.pop(0) if self.replies else b''

        def dispose(self):
            pass
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setattr(usb, 'SETTING_WAIT', 0.05)
    DRIVER.switch_off(USB, 'QL-800', 10)
    assert [sent for sent, _ in timeouts[1:]] == told(1)
    assert all(0 < timeout <= usb.JOB_REPLY_WAIT for _, timeout in timeouts[1:])


def test_switch_off_a_printer_does_not_take_reads_the_settings_to_check_then_to_keep_the_others(tmp_path, monkeypatch, written):
    from app.labeldesigner import routes
    reads, kept = [], routes._kept_settings
    monkeypatch.setattr(routes, '_kept_settings', lambda changing=False: reads.append(changing) or kept(changing))
    monkeypatch.setattr(usb, 'send_setting', lambda command, query, expected, device, model: (_ for _ in ()).throw(OSError(errno.ENODEV, 'No such device')))
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    reads.clear()
    assert settings(client, USB, 'QL-800', switch_off='10', cut='last').status_code == 502
    # Checked before it is told, then kept
    assert reads.count(True) == 2


def test_every_report_a_printer_refuses_a_setting_with_is_a_fixed_message():
    from app.labeldesigner.drivers.brother import status as brother_status
    assert set(brother_status.reported_texts()) <= set(refusals.MESSAGES)
    assert brother_status.reported(['Cover opened while printing (Except QL-500)', 'System error']) == 'The printer reports: The cover is open'
    assert brother_status.reported(['An error not known']) == brother_status.UNKNOWN_ERROR


@pytest.mark.parametrize('device, model', [(USB, 'QL-1100'), ('simulation', 'QL-800'), ('?', 'QL-800')])
def test_switch_off_goes_to_no_other_model_nor_the_demo_printer(written, device, model):
    # e.g. a QL-1100 on USB, whatever asks it; the demo printer is told nothing
    with pytest.raises(ValueError):
        DRIVER.switch_off(device, model, 10)
    assert written == []
