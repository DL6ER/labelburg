"""What answers at the address of a printer to be added in the Settings,
asked without sending anything to the port it prints on before it is known
as a printer of a model this server prints on."""
import re
import socket
import threading
import time

import pytest

from app import ENV_OVERRIDES
from app.labeldesigner import adding, ipp
from app.labeldesigner.drivers import canonical, for_model, ipp as other, reach, told_model, usbip
from app.labeldesigner.drivers.brother import network
from app.labeldesigner.drivers.vc500w import protocol as vc500w
from config import Config
from tests.helpers import within
from tests.printing.test_ipp import attribute, fake_printer, fixture, response  # noqa: F401
from tests.printing.test_other_printer import FakePrinter, printer_attributes
from tests.printing.test_reach import names  # noqa: F401
from tests.printing.test_usb_backends import Device, pyusb  # noqa: F401
from tests.printing.test_usbip import FakeQL
from tests.printing.test_vc500w import FakeVC500W
from tests.printing.usbip_host import QL1100_ID, VC500W_ID, FakeHost, SharedDevice, TricklingHost

LASER = 'MFG:Brother;CMD:PJL,PCL,PCLXL,URF;MDL:MFC-L3760CDW series;CLS:PRINTER;'
TEXT = 0x41


@pytest.fixture(autouse=True)
def nothing_watched(monkeypatch):
    monkeypatch.setattr(reach, '_watched', {})


@pytest.fixture(autouse=True)
def no_usbip_here(monkeypatch):
    """A host alone is asked over USB/IP first, never at a usbipd of the
    computer running the tests."""
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        monkeypatch.setattr(usbip, 'PORT', unused.getsockname()[1])


@pytest.fixture
def host():
    shared = FakeHost(SharedDevice())
    yield shared
    shared.close()


@pytest.fixture
def connections(monkeypatch):
    """The ports the server connects to over TCP, in their order."""
    ports = []
    real = reach.create_connection

    def recorded(address, timeout, *args, **kwargs):
        ports.append(address[1])
        return real(address, timeout, *args, **kwargs)
    monkeypatch.setattr(reach, 'create_connection', recorded)
    return ports


def identity(make_and_model: str = '', device_id: str = '') -> bytes:
    """An IPP answer that names a printer."""
    return response(*([attribute(TEXT, 'printer-make-and-model', make_and_model.encode())] if make_and_model else []),
                    *([attribute(TEXT, 'printer-device-id', device_id.encode())] if device_id else []))


def received(device, wait: float = 0.3) -> bytes:
    """What reached the printer behind a shared device."""
    device.printer.settimeout(wait)
    data = b''
    try:
        while chunk := device.printer.recv(65536):
            data += chunk
    except TimeoutError:
        pass
    return data


def let_go(device, resets: int = 1) -> bool:
    deadline = time.monotonic() + 2
    while device.resets < resets and time.monotonic() < deadline:
        time.sleep(0.01)
    return device.resets == resets


@pytest.mark.parametrize('device_id, model', [
    (QL1100_ID, 'QL-1100'),
    (VC500W_ID, 'VC-500W'),
    ('MFG:EPSON;CMD:ESC/POS;MDL:TM-T20II;CLS:PRINTER;', 'Epson/ESC-POS'),
    ('MFG:EPSON;CMD:ESC/POS;MDL:TM-T88V;CLS:PRINTER;', 'Epson/ESC-POS-180'),
    ('MFG:Zebra Technologies;CMD:ZPL;MDL:GK420t;CLS:PRINTER;', 'Zebra/ZPL'),
    (LASER, None),
    ('', None),
])
def test_models_device_ids_name(device_id, model):
    assert told_model(device_id) == model


@pytest.mark.parametrize('typed, kept', [
    ('usbip://192.168.1.50', 'usbip://192.168.1.50'),
    (' USBIP://Printer-Pi/1-1.2 ', 'usbip://Printer-Pi/1-1.2'),
    ('usbip://127.0.0.1:3241', 'usbip://127.0.0.1:3241'),
    ('192.168.1.60', 'tcp://192.168.1.60'),
    ('printer.lan', 'tcp://printer.lan'),
    ('[fd00::6]', 'tcp://[fd00::6]'),
    ('TCP://192.168.1.60:9100', 'tcp://192.168.1.60:9100'),
    ('vc500w://192.168.1.70', 'vc500w://192.168.1.70'),
    ('/dev/usb/lp1', '/dev/usb/lp1'),
    ('file:///dev/usb/lp1', 'file:///dev/usb/lp1'),
    ('usb://0x04f9:0x2042/A1Z1', 'usb://0x04f9:0x2042/A1Z1'),
    ('IPP://Printer.local/ipp/print', 'ipp://Printer.local/ipp/print'),
    ('ipps://192.168.1.80:8631/ipp/print/zebra', 'ipps://192.168.1.80:8631/ipp/print/zebra'),
    ('ipp://[fd00::8]', 'ipp://[fd00::8]'),
    ('cups://DYMO_LabelWriter_450', 'cups://DYMO_LabelWriter_450'),
])
def test_addresses_as_kept(typed, kept):
    assert adding.address_of(typed) == kept


@pytest.mark.parametrize('typed, refusal', [
    ('', adding.NOT_AN_ADDRESS),
    ('simulation', adding.NOT_AN_ADDRESS),
    ('?', adding.NOT_AN_ADDRESS),
    ('http://192.168.1.60', adding.NOT_AN_ADDRESS),
    ('tcp://192.168.1.60:631', adding.NOT_AN_ADDRESS),
    ('usbip://printer pi', adding.NOT_AN_ADDRESS),
    ('/etc/passwd', adding.NOT_AN_ADDRESS),
    ('usbip://' + 'a' * 300, adding.NOT_AN_ADDRESS),
    ('bt://00:11:22:33:44:55', adding.BLUETOOTH),
    ('usbip://192.168.1.50:9100', adding.PRINT_PORT),
    ('usbip://192.168.1.50:631/1-1', adding.PRINT_PORT),
    ('usbip://192.168.1.50:515', adding.PRINT_PORT),
    ('usbip://192.168.1.50:6101', adding.PRINT_PORT),
    # IPP over HTTP to a raw port would be printed as text
    ('ipp://192.168.1.80:9100/ipp/print', adding.RAW_PORT),
    ('ipps://192.168.1.80:515', adding.RAW_PORT),
    ('ipp://192.168.1.80/ipp print', adding.NOT_AN_ADDRESS),
    ('ipp://192.168.1.80/ipp/print?x=1', adding.NOT_AN_ADDRESS),
    ('ipp://192.168.1.80:99999/ipp/print', adding.NOT_AN_ADDRESS),
    ('cups://queue/other', adding.NOT_AN_ADDRESS),
    # Only the paths of printers on IPP, not another server at the host
    ('ipp://127.0.0.1:2375/containers/labelburg/kill', adding.NOT_AN_ADDRESS),
    ('ipp://192.168.1.80/ipp/../admin', adding.NOT_AN_ADDRESS),
])
def test_addresses_refused(typed, refusal):
    with pytest.raises(ValueError) as refused:
        adding.address_of(typed)
    assert str(refused.value) == refusal


@pytest.mark.parametrize('typed, shared', [
    ('192.168.1.50', 'usbip://192.168.1.50'),
    (' Printer-Pi ', 'usbip://Printer-Pi'),
    ('[fd00::5]', 'usbip://[fd00::5]'),
    ('192.168.1.60:9100', None),
    ('tcp://192.168.1.60', None),
    ('usbip://192.168.1.50/1-1', None),
    ('vc500w://192.168.1.70', None),
    ('/dev/usb/lp1', None),
])
def test_hosts_alone_may_share_a_printer(typed, shared):
    assert adding.shared_at(typed) == shared


def test_hosts_of_addresses():
    assert adding.host_of('usbip://Printer-Pi:3241/1-1') == 'printer-pi'
    assert adding.host_of('usbip://[fd00::5]') == 'fd00::5'
    assert adding.host_of('tcp://192.168.1.60') == '192.168.1.60'
    assert adding.host_of('tcp://[fd00::6]:9100') == 'fd00::6'
    assert adding.host_of('vc500w://vc.local') == 'vc.local'
    for device in ('file:///dev/usb/lp0', '/dev/usb/lp1', 'usb://0x04f9:0x2042', 'bt://00:11:22:33:44:55', 'simulation'):
        assert adding.host_of(device) is None


def test_shared_printer_is_known_by_its_device_id(host):
    FakeQL(host.devices[0])
    found = adding.identify(host.address(), 'local')
    assert (found['address'], found['kind'], found['model']) == (host.address(), 'usbip', 'QL-1100')
    assert found['device_id'] == {'MFG': 'Brother', 'CMD': 'PT-CBP', 'MDL': 'QL-1100', 'CLS': 'PRINTER'}
    # Asked for its tape once it is known
    assert found['state']['media_width'] == 62
    # Let go again, the server keeps only the printers it uses
    assert let_go(host.devices[0])
    assert usbip.key(host.address()) not in usbip._printers


def test_shared_zpl_printer_is_known_by_its_device_id():
    from app.labeldesigner.drivers.zpl import protocol as zpl
    from tests.printing.test_zpl import DATAMAX_HS
    device = SharedDevice(product=0x106E, device_id='MFG:Zebra Technologies;CMD:ZPL;MDL:GK420t;CLS:PRINTER;')
    shared = FakeHost(device)
    try:
        def answer():
            while data := device.printer.recv(65536):
                if data == zpl.HOST_STATUS:
                    device.printer.sendall(DATAMAX_HS)
        threading.Thread(target=answer, daemon=True).start()
        found = adding.identify(shared.address(), 'local')
        assert (found['kind'], found['model'], found['state']['errors']) == ('usbip', 'Zebra/ZPL', [])
    finally:
        shared.close()


def test_shared_printer_to_be_added_is_kept(host):
    FakeQL(host.devices[0])
    adding.identify(host.address(), 'local', keep=True)
    assert usbip.key(host.address()) in usbip._printers
    assert host.devices[0].resets == 0


def test_shared_device_of_another_kind_gets_nothing():
    device = SharedDevice(device_id=LASER)
    shared = FakeHost(device)
    try:
        with pytest.raises(ValueError) as refused:
            adding.identify(shared.address(), 'local')
        assert str(refused.value) == adding.NO_PRINTER
        # Neither data nor a status request, only the requests that read its descriptor and device ID
        assert received(device) == b''
        assert {(kind, request) for kind, request, _, _ in device.requests} <= {(0x80, 6), (0xA1, 0), (0x00, 9), (0x01, 11)}
        assert let_go(device)
    finally:
        shared.close()


@pytest.mark.parametrize('shared, refusal', [
    (SharedDevice(interfaces=((8, 80),)), adding.NOT_SHARED),
    (SharedDevice(busid='1-2'), adding.NOT_SHARED),
])
def test_shared_devices_without_a_printer(shared, refusal):
    fake = FakeHost(shared)
    try:
        with pytest.raises(ValueError) as refused:
            adding.identify(fake.address('1-1') if shared.busid == '1-2' else fake.address(), 'local')
        assert str(refused.value) == refusal
    finally:
        fake.close()


def test_shared_printer_another_computer_uses(host):
    host.devices[0].used = True
    with pytest.raises(ValueError) as refused:
        adding.identify(host.address('1-1'), 'local')
    assert str(refused.value) == adding.SHARED_BUSY


def test_nothing_answers(connections):
    with socket.create_server(('127.0.0.1', 0)) as closed:
        address = f'usbip://127.0.0.1:{closed.getsockname()[1]}'
    with pytest.raises(ValueError) as refused:
        adding.identify(address, 'local')
    assert str(refused.value) == adding.NO_ANSWER
    # A printer given on USB/IP is not looked for on the network
    assert network.IPP_PORT not in connections


def test_host_alone_that_shares_a_printer(host, monkeypatch):
    FakeQL(host.devices[0])
    monkeypatch.setattr(usbip, 'PORT', host.port)
    found = adding.identify('127.0.0.1', 'local')
    assert (found['address'], found['kind'], found['model']) == ('usbip://127.0.0.1', 'usbip', 'QL-1100')
    assert let_go(host.devices[0])


@pytest.fixture
def no_network_printer(monkeypatch):
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        port = unused.getsockname()[1]
    monkeypatch.setattr(network, 'IPP_PORT', port)
    monkeypatch.setattr(network, 'SNMP_PORT', port)
    monkeypatch.setattr(network, '_snmp_unavailable', {})


def test_host_alone_that_shares_no_printer_is_told_so(monkeypatch, no_network_printer):
    shared = FakeHost(SharedDevice(interfaces=((8, 80),)))
    monkeypatch.setattr(usbip, 'PORT', shared.port)
    try:
        with pytest.raises(ValueError) as refused:
            adding.identify('127.0.0.1', 'local')
        assert str(refused.value) == adding.NOT_SHARED
    finally:
        shared.close()


def test_host_alone_that_does_not_speak_usbip_is_asked_on_the_network(fake_printer, monkeypatch):  # noqa: F811
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    with socket.create_server(('127.0.0.1', 0)) as other:
        monkeypatch.setattr(usbip, 'PORT', other.getsockname()[1])

        def answer():
            while True:
                try:
                    connection = other.accept()[0]
                except OSError:
                    return
                with connection:
                    connection.recv(1024)
                    connection.sendall(b'HTTP/1.1 400 Bad Request\r\n\r\n')
        threading.Thread(target=answer, daemon=True).start()
        found = adding.identify('127.0.0.1', 'local')
    assert (found['address'], found['model']) == ('tcp://127.0.0.1', 'QL-810W')


def test_host_alone_without_usbip_is_asked_on_the_network(fake_printer, connections):  # noqa: F811
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    found = adding.identify('127.0.0.1', 'local')
    assert (found['address'], found['kind'], found['model']) == ('tcp://127.0.0.1', 'network', 'QL-810W')
    assert connections[0] == usbip.PORT and 9100 not in connections


@pytest.mark.parametrize('resolved, mode, refusal', [
    (['127.0.0.1', '8.8.8.8'], 'local', adding.ONLY_LOCAL),
    (['127.0.0.1', '169.254.1.2'], 'local', adding.NEVER),
    (['127.0.0.1', '169.254.1.2'], 'any', adding.NEVER),
    (['127.0.0.1'], 'off', adding.OFF),
    ([], 'local', adding.UNKNOWN_NAME),
])
def test_addresses_the_mode_refuses_are_not_asked(names, host, resolved, mode, refusal):  # noqa: F811
    names['printer.test'] = resolved
    with pytest.raises(ValueError) as refused:
        adding.identify(f'usbip://printer.test:{host.port}', mode)
    assert str(refused.value) == refusal
    assert host.connections == []


def test_texts_of_adding_name_no_setting():
    # Settings are for whoever runs the server, docs/setup.md explains them. The
    # refusals of addresses a request names keep them for API and MCP readers.
    api_only = (adding.NAMED_OFF, adding.NAMED_OUTSIDE, adding.NAMED_NEVER)
    settings = {name for name in vars(Config) if name.isupper()} | set(ENV_OVERRIDES)
    texts = [text for text in (*adding.MESSAGES, *adding.ALLOWS.values(), reach.NOT_ALLOWED) if text not in api_only]
    assert not [text for text in texts if settings & set(re.findall(r'[A-Z][A-Z0-9_]+', text))]


def test_any_takes_a_name_that_resolves_outside_too(names, host):  # noqa: F811
    FakeQL(host.devices[0])
    names['printer.test'] = ['127.0.0.1', '8.8.8.8']
    assert adding.identify(f'usbip://printer.test:{host.port}', 'any')['model'] == 'QL-1100'


def test_name_that_resolves_elsewhere_while_asked_is_not_followed(names, host):  # noqa: F811
    # Checked first, then asked at the same address only, never at one the check did not see
    answers = iter([['127.0.0.1'], ['8.8.8.8']])
    names['printer.test'] = lambda: next(answers, ['8.8.8.8'])
    with pytest.raises(ValueError) as refused:
        adding.identify(f'usbip://printer.test:{host.port}', 'local')
    assert str(refused.value) == adding.ONLY_LOCAL
    assert host.connections == []


def test_network_printer_known_over_ipp(fake_printer, connections):  # noqa: F811
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    found = adding.identify('tcp://127.0.0.1', 'local')
    assert (found['address'], found['kind'], found['model']) == ('tcp://127.0.0.1', 'network', 'QL-810W')
    assert (found['state']['media_width'], found['state']['media_length']) == (62, 29)
    # Given as a network printer, not asked over USB/IP
    assert 9100 not in connections and usbip.PORT not in connections


# As an office laser printer tells itself over IPP: formats "Other printer"
# takes, but no labels
LASER_OVER_IPP = printer_attributes(
    formats=('application/octet-stream', 'application/pdf', 'application/postscript', 'application/vnd.hp-PCL',
             'image/jpeg', 'image/pwg-raster', 'image/urf'),
    types=('sgray_8',), resolutions=(600,), default=600, loaded=(21590, 27940), media_type='stationery',
    name=b'HP LaserJet Pro M404dn', kinds=('document', 'envelope'), ready=('na_letter_8.5x11in', 'iso_a4_210x297mm')
)[:-1] + attribute(TEXT, 'printer-device-id', b'MFG:HP;MDL:HP LaserJet Pro M404dn;CMD:PJL,PCL,URF;') + b'\x03'


def test_network_printer_of_another_kind_gets_nothing(fake_printer, connections):  # noqa: F811
    fake_printer['body'] = identity('HP LaserJet Pro M404dn', 'MFG:HP;MDL:HP LaserJet Pro M404dn;CMD:PJL,PCL,URF;')
    with pytest.raises(ValueError) as refused:
        adding.identify('tcp://127.0.0.1', 'local')
    assert str(refused.value) == adding.NO_PRINTER
    assert connections and set(connections) == {network.IPP_PORT}


def test_computer_with_queues_of_cups_is_told_how_to_give_one(fake_printer, connections):  # noqa: F811
    # CUPS answers that it has no printer at /ipp/print
    fake_printer['body'] = response(status=ipp.NOT_FOUND)
    with pytest.raises(ValueError) as refused:
        adding.identify('127.0.0.1', 'local')
    assert str(refused.value) == adding.QUEUES
    assert 9100 not in connections


@pytest.mark.parametrize('on_ipp', [False, True])
def test_office_printer_is_an_office_printer(fake_printer, connections, on_ipp):  # noqa: F811
    # Paper and no labels, by its host or on IPP
    fake_printer['body'] = LASER_OVER_IPP
    found = adding.identify(f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print' if on_ipp else 'tcp://127.0.0.1', 'local')
    assert (found['model'], found['state']['device_name']) == ('Other/Office', 'HP LaserJet Pro M404dn')
    assert set(connections) == {network.IPP_PORT}


@pytest.mark.parametrize('answer', [
    # By its kind, by the names of its media, by its roll
    printer_attributes(loaded=None, kinds=('label',)),
    printer_attributes(loaded=None, ready=('oe_2.25x1.25-label_2.25x1.25in',)),
    printer_attributes(media_type='continuous'),
])
def test_label_printer_known_by_what_it_tells(fake_printer, answer):  # noqa: F811
    fake_printer['body'] = answer
    assert adding.identify('tcp://127.0.0.1', 'local')['model'] == 'Other/IPP-203'


class PrintPort:
    """The print port of a network printer: it takes connections and keeps
    what arrives."""

    def __init__(self):
        self.server = socket.create_server(('127.0.0.1', 0))
        self.port = self.server.getsockname()[1]
        self.taken, self.received = 0, b''
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                self.taken += 1
                connection.settimeout(1)
                try:
                    while chunk := connection.recv(4096):
                        self.received += chunk
                except OSError:
                    pass

    def close(self):
        # Wakes the accept() waiting, it would keep the port open
        try:
            self.server.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.server.close()


@pytest.fixture
def print_port(monkeypatch):
    port = PrintPort()
    monkeypatch.setattr(adding, 'JOB_PORT', port.port)
    yield port
    port.close()


@pytest.fixture
def silent(monkeypatch, print_port):
    """Only a print port, e.g., a receipt printer without IPP: neither SNMP
    nor IPP answers."""
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        port = unused.getsockname()[1]
    monkeypatch.setattr(network, 'IPP_PORT', port)
    monkeypatch.setattr(network, 'SNMP_PORT', port)
    monkeypatch.setattr(network, '_snmp_unavailable', {})
    return print_port


def connected_only(port: PrintPort) -> bool:
    """Whether the print port was connected to, and nothing was sent."""
    for _ in range(40):
        if port.taken:
            break
        time.sleep(0.05)
    return port.taken >= 1 and port.received == b''


def test_network_printer_that_tells_nothing_gets_the_models_to_choose(silent, connections):
    with pytest.raises(adding.Untold) as refused:
        adding.identify('tcp://127.0.0.1', 'local')
    assert str(refused.value) == adding.NO_PRINTER
    assert (refused.value.address, refused.value.models) == ('tcp://127.0.0.1', adding.pickable('127.0.0.1'))
    # Its print port is connected to only, never written to
    assert connected_only(silent) and 9100 not in connections


@pytest.mark.parametrize('model', ['', 'TSC/TSPL'])
def test_a_host_whose_print_port_refuses_is_no_printer(silent, monkeypatch, model):
    # E.g., a NAS, a router or a mistyped address
    silent.close()
    with pytest.raises(ValueError) as refused:
        adding.identify('127.0.0.1', 'local', model=model)
    assert str(refused.value) == adding.NO_ANSWER


@pytest.mark.parametrize('typed, model', [
    ('tcp://127.0.0.1', 'TSC/TSPL'), ('127.0.0.1', 'Zebra/ZPL-300'), ('127.0.0.1', 'Epson/ESC-POS'), ('127.0.0.1', 'Niimbot/K3_W'),
    # As configurations named it before
    ('127.0.0.1', 'TM-T20II'),
])
def test_network_printer_that_tells_nothing_is_the_model_named(silent, connections, typed, model):
    found = adding.identify(typed, 'local', model=model)
    assert (found['address'], found['kind'], found['model'], found['state']) == ('tcp://127.0.0.1', 'network', canonical(model), {})
    assert connected_only(silent) and 9100 not in connections


# Brother printers and the VC-500W tell their model on the network
@pytest.mark.parametrize('model', ['Other/IPP', 'Other/Office', 'DYMO/LabelWriter-Wireless', 'Niimbot/B1', 'simulation', 'QL-9999',
                                   'QL-820NWB', 'VC-500W'])
def test_only_models_printed_on_at_a_network_address_are_taken(silent, model):
    with pytest.raises(ValueError) as refused:
        adding.identify('tcp://127.0.0.1', 'local', model=model)
    assert str(refused.value) == adding.NOT_PICKED and silent.received == b''


def test_models_to_name_are_those_printed_on_at_a_network_address():
    assert set(adding.pickable()) == {'Niimbot/K3_W', 'Epson/ESC-POS', 'Epson/ESC-POS-180', 'TSC/TSPL', 'TSC/TSPL-300', 'Zebra/ZPL', 'Zebra/ZPL-300'}
    for model in adding.pickable():
        assert for_model(model).chosen_on_network, model
        assert any(p.fullmatch('tcp://192.0.2.1') for p in for_model(model).device_patterns), model
        assert not for_model(model).device_refused('tcp://192.0.2.1', model), model


def test_models_to_name_are_those_that_take_the_address(monkeypatch):
    driver = type(for_model('Niimbot/K3_W'))
    monkeypatch.setattr(driver, 'device_refused', lambda self, device, model: 'Not on IPv6' if '[' in device else '')
    assert 'Niimbot/K3_W' in adding.pickable('192.168.1.50')
    assert 'Niimbot/K3_W' not in adding.pickable('[fd00::5]') and 'TSC/TSPL' in adding.pickable('[fd00::5]')
    assert adding.pickable('[fd00::5]') == adding._choosable('[fd00::5]', {}, '', '')


@pytest.mark.parametrize('make_and_model, device_id, models', [
    # By its name or the maker its device ID names, as they tell it
    ('EPSON TM-T88V', '', ('Epson/ESC-POS', 'Epson/ESC-POS-180')),
    ('ZD421', 'MFG:Zebra Technologies;MDL:ZD421;', ('Zebra/ZPL', 'Zebra/ZPL-300')),
    ('ZTC ZD421-203dpi ZPL', '', ('Zebra/ZPL', 'Zebra/ZPL-300')),
])
def test_a_printer_that_tells_only_its_maker_gets_its_models(fake_printer, print_port, connections, make_and_model, device_id, models):  # noqa: F811
    fake_printer['body'] = identity(make_and_model, device_id)
    with pytest.raises(adding.Untold) as refused:
        adding.identify('tcp://127.0.0.1', 'local')
    assert refused.value.models == models and connected_only(print_port)
    assert adding.identify('tcp://127.0.0.1', 'local', model=models[0])['model'] == models[0]
    with pytest.raises(ValueError) as refused:
        adding.identify('tcp://127.0.0.1', 'local', model='TSC/TSPL')
    assert str(refused.value) == adding.NOT_PICKED and print_port.received == b''


@pytest.mark.parametrize('make_and_model', ['Zebrafish Imager', 'Tscope 2', 'HP LaserJet Pro M404dn'])
def test_a_maker_counts_only_as_a_word_of_its_own(fake_printer, print_port, make_and_model):  # noqa: F811
    fake_printer['body'] = identity(make_and_model)
    with pytest.raises(ValueError) as refused:
        adding.identify('tcp://127.0.0.1', 'local')
    assert str(refused.value) == adding.NO_PRINTER and print_port.taken == 0


@pytest.mark.parametrize('used', [False, True])
def test_a_host_that_shares_no_printer_over_usbip_keeps_the_models(silent, monkeypatch, used):
    shared = FakeHost(SharedDevice(interfaces=((8, 80),)) if not used else SharedDevice())
    shared.devices[0].used = used
    monkeypatch.setattr(usbip, 'PORT', shared.port)
    try:
        with pytest.raises(adding.Untold):
            adding.identify('127.0.0.1', 'local')
    finally:
        shared.close()


@pytest.mark.parametrize('answer, told', [
    # A label printer on IPP, an office printer
    (printer_attributes(loaded=None, kinds=('label',)), 'Other/IPP-203'),
    (LASER_OVER_IPP, 'Other/Office'),
])
def test_a_printer_that_tells_what_it_is_keeps_it(fake_printer, answer, told):  # noqa: F811
    fake_printer['body'] = answer
    assert adding.identify('tcp://127.0.0.1', 'local', model='TSC/TSPL')['model'] == told


@pytest.mark.parametrize('typed', ['not an address', 'usb://0x04f9:0xfffe', 'usbip://127.0.0.1'])
def test_a_model_is_taken_only_for_a_network_printer(typed):
    # Refused for its address, or the model of a printer elsewhere is ignored
    with pytest.raises(ValueError) as refused:
        adding.identify(typed, 'local', model='Other/IPP')
    assert str(refused.value) != adding.NOT_PICKED


@pytest.mark.parametrize('body, refusal', [
    # One of another kind, CUPS without a printer at /ipp/print
    (identity('HP LaserJet Pro M404dn', 'MFG:HP;MDL:HP LaserJet Pro M404dn;CMD:PJL,PCL,URF;'), adding.NO_PRINTER),
    (response(status=ipp.NOT_FOUND), adding.QUEUES),
])
def test_a_device_that_tells_it_is_none_is_not_the_model_named(fake_printer, connections, body, refusal):  # noqa: F811
    fake_printer['body'] = body
    with pytest.raises(ValueError) as refused:
        adding.identify('tcp://127.0.0.1', 'local', model='TSC/TSPL')
    assert str(refused.value) == refusal and not isinstance(refused.value, adding.Untold)
    assert 9100 not in connections


@pytest.fixture
def vc(monkeypatch):
    printer = FakeVC500W()
    monkeypatch.setattr(vc500w, 'PORT', printer.port)
    yield printer
    printer.close()


@pytest.mark.parametrize('typed', ['vc500w://127.0.0.1', 'tcp://127.0.0.1', '127.0.0.1'])
def test_vc500w_known_over_ipp_then_asked_for_its_tape(fake_printer, vc, typed):  # noqa: F811
    fake_printer['body'] = identity('Brother VC-500W')
    found = adding.identify(typed, 'local')
    assert (found['address'], found['model']) == ('vc500w://127.0.0.1', 'VC-500W')
    assert found['state']['media_width'] == 25
    assert vc.status_reads


def test_vc500w_address_of_another_printer_gets_nothing(fake_printer, vc):  # noqa: F811
    # Its XML on the print port of a laser printer would be printed
    fake_printer['body'] = identity('Brother MFC-L3760CDW series', LASER)
    with pytest.raises(ValueError):
        adding.identify('vc500w://127.0.0.1', 'local')
    assert vc.commands == [] and vc.status_reads == 0


def test_network_printer_known_by_its_ipp_device_id(fake_printer, connections):  # noqa: F811
    fake_printer['body'] = identity('ZTC ZD421-203dpi ZPL', 'MFG:Zebra Technologies;CMD:ZPL;MDL:ZD421;')
    found = adding.identify('tcp://127.0.0.1', 'local')
    assert (found['address'], found['model']) == ('tcp://127.0.0.1', 'Zebra/ZPL')
    assert found['device_id']['CMD'] == 'ZPL'
    # The print port only once it is known
    assert connections.index(9100) > connections.index(network.IPP_PORT)


def test_usb_printer_known_by_its_device_id(tmp_path, monkeypatch):
    from app.labeldesigner.drivers import devices
    (tmp_path / 'id-lp7').write_text(QL1100_ID)
    monkeypatch.setattr(devices, 'USB_DEVICE_ID', str(tmp_path / 'id-{name}'))
    found = adding.identify('/dev/usb/lp7', 'local')
    assert (found['address'], found['kind'], found['model']) == ('/dev/usb/lp7', 'usb', 'QL-1100')
    with pytest.raises(ValueError) as refused:
        adding.identify('/dev/usb/lp8', 'local')
    assert str(refused.value) == adding.NO_PRINTER


def test_identity_is_asked_for_over_ipp():
    request = ipp.decode_response(ipp.encode_request('ipp://192.0.2.1:631/ipp/print', adding.ASKED_OVER_IPP))
    # Also what tells whether it is one for "Other printer"
    assert request['requested-attributes'] == [
        'printer-make-and-model', 'printer-device-id', 'printer-state', 'printer-state-reasons', 'media-col-ready',
        'document-format-supported', 'pwg-raster-document-type-supported', 'pwg-raster-document-resolution-supported',
        'printer-resolution-default', 'printer-kind', 'media-ready', 'printer-uri-supported', 'printer-type', 'media-supported']


def test_network_printer_no_driver_claims_is_an_other_printer(fake_printer, connections):  # noqa: F811
    fake_printer['body'] = printer_attributes()
    found = adding.identify('tcp://127.0.0.1:9100', 'local')
    # Printed on over IPP, where it answered, never on its raw port
    assert (found['address'], found['kind'], found['model']) == (f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print', 'network', 'Other/IPP-203')
    assert (found['state']['media_width'], found['state']['media_length'], found['state']['device_name']) == (102, 152, 'Zebra ZD421')
    assert 9100 not in connections


def test_printer_at_an_ipp_address_is_an_other_printer(connections):
    printer = FakePrinter(printer_attributes(name=b'Brother QL-810W', resolutions=(300,), default=300))
    try:
        # Asked there, even where another driver would take its raw port
        found = adding.identify(printer.address, 'local')
        assert (found['address'], found['model'], found['state']['device_name']) == (printer.address, 'Other/IPP', 'Brother QL-810W')
        assert printer.operations() == [ipp.GET_PRINTER_ATTRIBUTES] and set(connections) == {printer.port}
    finally:
        printer.close()


def test_queue_of_cups_is_asked_on_this_computer(monkeypatch, connections):
    printer = FakePrinter(printer_attributes(formats=('application/pdf', 'image/png'), default=300))
    monkeypatch.setattr(ipp, 'PORT', printer.port)
    try:
        found = adding.identify('cups://DYMO_450', 'local')
        assert (found['address'], found['model']) == ('cups://DYMO_450', 'Other/IPP')
        assert printer.paths == ['/printers/DYMO_450']
    finally:
        printer.close()


@pytest.mark.parametrize('answer, refusal', [
    (printer_attributes(formats=('image/urf', 'application/octet-stream')), other.NO_FORMAT),
    # Not found at this path
    (response(status=0x0406), adding.NO_IPP),
])
def test_printer_on_ipp_that_cannot_be_added(answer, refusal):
    printer = FakePrinter(answer)
    try:
        with pytest.raises(ValueError) as refused:
            adding.identify(printer.address, 'local')
        assert str(refused.value) == refusal
    finally:
        printer.close()


def test_nothing_answers_at_an_ipp_address():
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        address = f'ipp://127.0.0.1:{unused.getsockname()[1]}/ipp/print'
    with pytest.raises(ValueError) as refused:
        adding.identify(address, 'local')
    assert str(refused.value) == adding.NO_ANSWER


def test_ipp_addresses_the_mode_refuses_are_not_asked(names, connections):  # noqa: F811
    names['printer.test'] = ['8.8.8.8']
    with pytest.raises(ValueError) as refused:
        adding.identify('ipp://printer.test/ipp/print', 'local')
    assert str(refused.value) == adding.ONLY_LOCAL
    assert connections == []


@pytest.mark.parametrize('device_id', [LASER])
def test_shared_device_refused_for_adding_is_let_go(device_id):
    device = SharedDevice(device_id=device_id)
    shared = FakeHost(device)
    try:
        with pytest.raises(ValueError):
            adding.identify(shared.address(), 'local', keep=True)
        assert not usbip.connected(shared.address())
        assert let_go(device)
    finally:
        shared.close()


def test_shared_printer_whose_status_fails_unexpectedly_is_let_go(host, monkeypatch):
    FakeQL(host.devices[0])

    def broken(address, model):
        raise RuntimeError('a bug')
    monkeypatch.setattr(adding, '_state', broken)
    with pytest.raises(RuntimeError):
        adding.identify(host.address(), 'local', keep=True)
    assert not usbip.connected(host.address())


@pytest.mark.parametrize('stage', ['devlist', 'import'])
def test_identify_of_a_host_that_trickles_ends(monkeypatch, stage):
    monkeypatch.setattr(usbip, 'HANDSHAKE_TIMEOUT', 1)
    host = TricklingHost(stage)
    try:
        with pytest.raises(ValueError) as refused:
            within(5, lambda: adding.identify(host.address(), 'local'))
        assert str(refused.value) == adding.NO_ANSWER
    finally:
        host.close()


def test_identify_of_a_vc500w_that_never_stops_sending_ends():
    device = SharedDevice(product=0x2112, device_id=VC500W_ID, interfaces=((7, 4), (7, 2)))
    shared = FakeHost(device)

    def babble():
        try:
            while True:
                device.printer.sendall(b'x' * 4096)
        except OSError:
            pass
    threading.Thread(target=babble, daemon=True).start()
    try:
        found = within(10, lambda: adding.identify(shared.address(), 'local'))
        assert found['model'] == 'VC-500W' and found['state']['errors']
    finally:
        shared.close()


def test_a_printer_plugged_in_after_a_first_try_is_added_at_once(pyusb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(adding, '_state', lambda address, model: {})
    with pytest.raises(ValueError) as refused:
        adding.identify('usb://0x04f9:0x2042/000B2', 'local')
    assert str(refused.value) == adding.NO_PRINTER
    pyusb.append(Device(0x2042, serial='000B2', device_id='MFG:Brother;CMD:PT-CBP;MDL:QL-700;CLS:PRINTER;'))
    assert adding.identify('usb://0x04f9:0x2042/000B2', 'local')['model'] == 'QL-700'
