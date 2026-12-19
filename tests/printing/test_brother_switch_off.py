"""When a Brother QL-700 or a printer of the QL-800 family switches itself off
unused: a setting of the printer, told to it as it is chosen, ESC i U A 00 n
with n in 10 minutes as Brother's tool sends it (brother_ql issue 50)."""
import contextlib
import errno
from types import SimpleNamespace

import pytest

from app.labeldesigner import printer, printer_settings, refusals
from app.labeldesigner.drivers import backends, devices, transports, usbip
from app.labeldesigner.drivers.brother import DRIVER, network, usb
from tests.helpers import make_client, without_status
from tests.printing.test_usb_jobs import PRINTING, REPLY, WAITING, status

USB = 'file:///dev/usb/lp0'
NETWORK = 'tcp://192.0.2.5'
LOGGED = f'{printer.NOT_SWITCHED}, the log of the server names the reason'


def told(n, invalidate=400, raster=b'\x1bia\x01'):
    """As Brother's tool sends it: invalidated, initialized, in raster mode
    where the model has other modes, then ESC i U A 00 n."""
    return b'\x00' * invalidate + b'\x1b@' + raster + b'\x1biUA\x00' + bytes([n])


class Sent(list):
    """What the printer was sent, and the phase its status tells on USB."""
    phase = WAITING


@pytest.fixture
def written(monkeypatch):
    """What the printer was sent, on USB and on the network, its status
    requests on USB answered."""
    sent = Sent()

    class Backend:
        def __init__(self, device_specifier):
            self.device, self.replies = device_specifier, []

        def write(self, data, timeout=None, request=False):
            if data == b'\x1b\x69\x53':
                self.replies.append(status(REPLY, phase=sent.phase))
            else:
                sent.append((self.device, data))

        def read(self, length=32):
            return self.replies.pop(0) if self.replies else b''

        def dispose(self):
            sent.append((self.device, 'closed'))
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setattr(network, 'send', lambda data, device: sent.append((device, data)))
    monkeypatch.setattr(network, 'query_network_status', lambda device, model: {'status_type': 'Reply to status request', 'errors': []})
    # One that tells no model is told, see test_switch_off_goes_to_no_printer_on_usb_that_tells_another_model
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: '')
    without_status(monkeypatch)
    return sent


def settings(client, device, model, **changes):
    return client.post('/labeldesigner/api/settings', data={'printer': device, 'model': model, **changes})


def test_switch_off_is_a_setting_of_the_ql_700_and_the_ql_800_family():
    for model in ('QL-700', 'QL-800', 'QL-810W', 'QL-820NWB'):
        assert DRIVER.capabilities(model)['switch_off']
        assert printer_settings.checked({'switch_off': 'never'}, model) == {'switch_off': 'never'}
    for model in ('QL-570', 'QL-1100', 'PT-P750W', 'TD-4420DN', 'Zebra/ZPL', 'Niimbot/B1'):
        with pytest.raises(ValueError, match=printer_settings.NO_SWITCH_OFF):
            printer_settings.checked({'switch_off': '10'}, model)
    for value in ('0', '5', '70', 'off'):
        with pytest.raises(ValueError, match='^settings are'):
            printer_settings.checked({'switch_off': value}, 'QL-800')
    assert printer_settings.NO_SWITCH_OFF in refusals.MESSAGES and LOGGED in refusals.MESSAGES


def test_switch_off_is_kept_for_the_models_that_take_it_and_not_printed_with():
    data = {'printers': {printer_settings.key(NETWORK): {'switch_off': '30', 'cut': 'last'}}}
    assert printer_settings.of_printer(data, NETWORK, 'QL-810W') == {'switch_off': '30', 'cut': 'last'}
    assert printer_settings.of_printer(data, NETWORK, 'QL-1100') == {'cut': 'last'}
    assert printer_settings.for_printing({'switch_off': '30', 'cut': 'last'}, 'QL-810W', {}) == {'cut': 'last'}
    # Another model chosen for the demo printer
    fitted = printer_settings.fitted(data, NETWORK, 'QL-1100', '62')
    assert 'switch_off' not in fitted['printers'][printer_settings.key(NETWORK)]


@pytest.mark.parametrize('value, n', [('never', 0), ('10', 1), ('30', 3), ('60', 6)])
def test_switch_off_is_told_to_a_printer_on_usb_as_it_is_chosen(tmp_path, written, value, n):
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off=value)
    assert r.status_code == 200 and r.get_json()['settings']['switch_off'] == value
    assert written == [(USB, told(n)), (USB, 'closed')]


def test_switch_off_is_told_to_a_printer_on_the_network(tmp_path, written):
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=NETWORK)
    assert settings(client, NETWORK, 'QL-810W', switch_off='20').status_code == 200
    assert written == [(NETWORK, told(2))]
    assert client.get('/labeldesigner/api/settings', query_string={'printer': NETWORK}).get_json()['switch_off'] == '20'


@pytest.mark.parametrize('error, told', [(OSError(errno.EHOSTUNREACH, 'No route to host'), f'{printer.NOT_SWITCHED}: The printer cannot be reached'),
                                         (OSError(errno.EIO, 'Input/output error'), LOGGED)])
def test_switch_off_a_printer_does_not_take_is_not_kept(tmp_path, monkeypatch, written, error, told):
    # Kept as it was before
    def unreachable(data, device):
        raise error
    monkeypatch.setattr(network, 'send', unreachable)
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=NETWORK)
    r = settings(client, NETWORK, 'QL-810W', switch_off='20')
    assert (r.status_code, r.get_json()['message']) == (502, told)
    assert 'switch_off' not in client.get('/labeldesigner/api/settings', query_string={'printer': NETWORK}).get_json()


def test_switch_off_waits_for_no_job_of_a_busy_printer(tmp_path, monkeypatch, written):
    monkeypatch.setattr(devices, 'device_lock', lambda device, **_: contextlib.nullcontext(False))
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=NETWORK)
    r = settings(client, NETWORK, 'QL-810W', switch_off='20')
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


def test_ql_700_has_no_other_mode_to_leave(tmp_path, written):
    client = make_client(tmp_path, empty_repo=True, model='QL-700', printer=USB)
    assert settings(client, USB, 'QL-700', switch_off='never').status_code == 200
    assert written[0] == (USB, told(0, invalidate=200, raster=b''))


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
    assert written == [(USB, told(1)), (USB, 'closed'), 'kept'] and {'query': True} in locks and not any(k.get('job') for k in locks)


def test_switch_off_told_but_not_kept_says_so(tmp_path, monkeypatch, written):
    from app.labeldesigner import routes

    def full(path, data):
        raise OSError(errno.ENOSPC, 'No space left on device')
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    monkeypatch.setattr(routes, '_write_atomically', full)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message']) == (500, printer.SWITCHED_NOT_KEPT) and written[0] == (USB, told(1))
    assert printer.SWITCHED_NOT_KEPT in refusals.MESSAGES


def test_switch_off_goes_to_no_printer_on_usb_that_still_prints(tmp_path, written):
    # Its ESC @ would cancel the label, e.g., of a job given up meanwhile
    written.phase = PRINTING
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=USB)
    r = settings(client, USB, 'QL-800', switch_off='10')
    assert (r.status_code, r.get_json()['message'], written) == (503, devices.JOB_BUSY, [(USB, 'closed')])


@pytest.mark.parametrize('state, status, told', [
    # Its ESC @ would cancel the label it prints, or the end of a job
    ({'status_type': devices.BUSY_STATUS_TYPE, 'errors': []}, 503, devices.JOB_BUSY),
    ({'status_type': devices.STOPPED_STATUS_TYPE, 'errors': []}, 503, devices.BRIEFLY_BUSY),
    # Another printer at its address
    ({'status_type': 'Reply to status request', 'errors': [], 'model': 'QL-1110NWB'}, 502, devices.OTHER_MODEL)])
def test_switch_off_goes_to_an_idle_network_printer_of_its_model_only(tmp_path, monkeypatch, written, state, status, told):
    monkeypatch.setattr(network, 'query_network_status', lambda device, model: state)
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=NETWORK)
    r = settings(client, NETWORK, 'QL-810W', switch_off='20')
    assert (r.status_code, r.get_json()['message'], written) == (status, told, [])
    assert told in refusals.MESSAGES


def test_switch_off_goes_to_a_network_printer_without_its_roll(tmp_path, monkeypatch, written):
    # Or with its cover open: neither keeps it from taking the setting
    monkeypatch.setattr(network, 'query_network_status', lambda device, model: {'status_type': 'Error occurred', 'errors': ['No media'],
                                                                                 'media_width': 0})
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=NETWORK)
    assert settings(client, NETWORK, 'QL-810W', switch_off='20').status_code == 200 and written == [(NETWORK, told(2))]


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
    with pytest.raises(OSError):
        DRIVER.switch_off(USB, 'QL-800', 30)
    assert usb._unanswered[key] == 2


def test_switch_off_goes_to_no_printer_shared_over_usbip_that_is_another_model(tmp_path, monkeypatch, written):
    # Its device ID names the model it is checked against
    shared, ql1100 = 'usbip://192.0.2.7/1-1', 'MFG:Brother;CMD:PT-CBP;MDL:QL-1100;CLS:PRINTER;'
    monkeypatch.setattr(usbip, 'connect', lambda device: SimpleNamespace(device_id=ql1100))
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: ql1100)
    client = make_client(tmp_path, empty_repo=True, model='QL-800', printer=shared)
    r = settings(client, shared, 'QL-800', switch_off='20')
    assert (r.status_code, r.get_json()['message'], written) == (400, printer_settings.NO_SWITCH_OFF, [])


@pytest.mark.parametrize('device', [USB, 'usbip://192.0.2.7/1-1'])
def test_switch_off_goes_to_no_printer_on_usb_that_tells_another_model(monkeypatch, written, device):
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: 'MFG:Brother;CMD:PT-CBP;MDL:QL-1100;CLS:PRINTER;')
    assert printer.switch_off(device, 'QL-800', '20') == devices.OTHER_MODEL and written == []
    assert devices.OTHER_MODEL in refusals.MESSAGES


def test_switch_off_a_printer_does_not_take_keeps_the_other_settings(tmp_path, monkeypatch, written):
    monkeypatch.setattr(network, 'send', lambda data, device: (_ for _ in ()).throw(OSError(errno.EHOSTUNREACH, 'No route to host')))
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=NETWORK)
    r = settings(client, NETWORK, 'QL-810W', switch_off='20', cut='last')
    # Told in the answer as kept
    assert r.status_code == 502 and r.get_json()['settings']['cut'] == 'last' and 'switch_off' not in r.get_json()['settings']
    kept = client.get('/labeldesigner/api/settings', query_string={'printer': NETWORK}).get_json()
    assert kept['cut'] == 'last' and 'switch_off' not in kept


def test_every_text_of_the_switch_off_is_a_fixed_message():
    assert set(printer.switch_off_messages()) <= set(refusals.MESSAGES)
    assert {printer.BUSY, devices.JOB_BUSY, devices.BRIEFLY_BUSY, LOGGED} <= set(refusals.MESSAGES)


def test_switch_off_on_usb_reads_what_the_printer_still_says_and_owes_no_reply(monkeypatch):
    # Its ESC @ drops the replies to status requests still owed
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
    monkeypatch.setitem(usb._unanswered, key, 2)
    monkeypatch.setitem(usb._asked, key, 1.0)
    DRIVER.switch_off(USB, 'QL-800', 30)
    assert (usb._unanswered[key], key in usb._asked) == (0, False)


def test_switch_off_a_printer_does_not_take_keeps_the_one_before(tmp_path, monkeypatch, written):
    client = make_client(tmp_path, empty_repo=True, model='QL-810W', printer=NETWORK)
    assert settings(client, NETWORK, 'QL-810W', switch_off='10').status_code == 200
    monkeypatch.setattr(network, 'send', lambda data, device: (_ for _ in ()).throw(OSError(errno.EHOSTUNREACH, 'No route to host')))
    assert settings(client, NETWORK, 'QL-810W', switch_off='20').status_code == 502
    assert client.get('/labeldesigner/api/settings', query_string={'printer': NETWORK}).get_json()['switch_off'] == '10'


def test_switch_off_choices_are_those_the_api_describes():
    import json
    from app.labeldesigner.drivers.base import SWITCH_OFF
    spec = json.load(open('app/labeldesigner/openapi.json'))
    assert spec['components']['schemas']['PrinterSettings']['properties']['switch_off']['enum'] == list(SWITCH_OFF)
    assert DRIVER.capabilities('QL-800')['switch_off'] == list(SWITCH_OFF) and DRIVER.capabilities('QL-1100')['switch_off'] == []
