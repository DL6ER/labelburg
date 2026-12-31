"""Printers another device shares over USB/IP, against a fake host that
answers like Linux's usbip-host."""

import errno
import functools
import json
import re
import socket
import threading
import time

import pytest

from app.labeldesigner import drivers, printer, printer_settings, routes
from app.labeldesigner.drivers import BROTHER, backends, devices, usbip
from app.labeldesigner.drivers.brother import usb
from app.labeldesigner.drivers.escpos import protocol as escpos
from app.labeldesigner.drivers.vc500w import DRIVER as VC500W
from app.labeldesigner.drivers.vc500w import protocol as vc500w
from tests.helpers import close_shared, make_client, outcome, within
from tests.printing.test_vc500w import FakeVC500W
from tests.printing.test_usb_jobs import COMPLETED, PHASE_CHANGE, PRINTING, REPLY, WAITING, status
from tests.printing.usbip_host import QL1100_ID, VC500W_ID, FakeHost, SharedDevice, TricklingHost, config_descriptor

TEXT = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'Shared', 'size': '40'}])


class FakeQL:
    """The printer behind a shared device: answers a status request, and a
    job, which ends with "print with feed", with the messages of a page."""

    def __init__(self, device):
        self.received = b''
        self._printer = device.printer
        threading.Thread(target=self._answer, daemon=True).start()

    def _answer(self):
        while True:
            try:
                data = self._printer.recv(65536)
                if not data:
                    return
                self.received += data
                if data.endswith(b'\x1biS'):
                    self._reply()
                elif data.endswith(b'\x1a'):
                    self._printer.sendall(status(PHASE_CHANGE, PRINTING) + status(COMPLETED) + status(PHASE_CHANGE, WAITING))
            except OSError:
                return

    def _reply(self):
        self._printer.sendall(status(REPLY))


class HoldingQL(FakeQL):
    """A FakeQL holding an error, as a QL-1100 does: it answers no status
    request until the error is cleared, then every one it was asked. With
    cleared_at, the error is cleared while that request waits."""

    def __init__(self, device, width):
        self.width, self.held, self.holding, self.cleared_at = width, 0, True, None
        self._lock = threading.Lock()
        super().__init__(device)

    def _reply(self):
        with self._lock:
            replies = 1
            if self.holding:
                self.held += 1
                if self.held != self.cleared_at:
                    return
                self.holding, replies = False, self.held
            self._printer.sendall(status(REPLY, width=self.width) * replies)

    def clear(self):
        with self._lock:
            self.holding = False
            self._printer.sendall(status(REPLY, width=self.width) * self.held)


class FakeTM:
    """An Epson receipt printer behind a shared device: answers the status
    requests with the bytes in 'replies' and its model name as a TM-T20II
    does, keeps the job."""

    def __init__(self, device):
        self.received = b''
        self.replies = {escpos.OFFLINE: bytes([0x12]), escpos.PAPER: bytes([0x12]), escpos.MODEL_NAME: b'\x5fTM-T20II\x00'}
        self._printer = device.printer
        threading.Thread(target=self._answer, daemon=True).start()

    def _answer(self):
        while True:
            try:
                data = self._printer.recv(65536)
                if not data:
                    return
                if data in self.replies:
                    self._printer.sendall(self.replies[data])
                else:
                    self.received += data
            except OSError:
                return

    def wait_for(self, end: bytes):
        deadline = time.monotonic() + 5
        while not self.received.endswith(end) and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.received


@pytest.fixture
def host():
    shared = FakeHost(SharedDevice())
    yield shared
    shared.close()


def test_status_of_a_shared_printer(host):
    ql = FakeQL(host.devices[0])
    state = usb.query_status(host.address())
    assert (state['model'], state['media_width'], state['errors']) == ('QL-800', 62, [])
    assert ql.received == b'\x1biS'
    # Asked again on the same connection: the host resets a printer it lets go
    usb.query_status(host.address())
    assert (host.devices[0].imports, host.devices[0].resets) == (1, 0)


def test_job_on_a_shared_printer(host):
    ql = FakeQL(host.devices[0])
    job = b'\x00' * 40000 + b'job\x1a'
    info = usb.send_job(job, host.address(), [30])
    assert info['did_print'] and info['ready_for_next_job']
    assert ql.received == job


def test_printer_found_among_the_shared_devices():
    keyboard, printer_ = SharedDevice('1-1', interfaces=((3, 1),)), SharedDevice('1-2')
    host = FakeHost(keyboard, printer_)
    try:
        FakeQL(printer_)
        usb.query_status(host.address())
        assert (keyboard.imports, printer_.imports) == (0, 1)
    finally:
        host.close()


def test_shared_devices_with_their_classes():
    host = FakeHost(SharedDevice('1-1'), SharedDevice('1-2', interfaces=((3, 1),), device_class=0xEF))
    try:
        assert [(device['busid'], device['device_class'], device['interface_classes'])
                for device in usbip.shared_devices('127.0.0.1', host.port)] == [('1-1', 0, [7]), ('1-2', 0xEF, [3])]
    finally:
        host.close()


def test_printer_named_by_its_bus_id():
    first, second = SharedDevice('1-1'), SharedDevice('1-2')
    host = FakeHost(first, second)
    try:
        FakeQL(second)
        usb.query_status(host.address('1-2'))
        assert (first.imports, second.imports) == (0, 1)
    finally:
        host.close()


@pytest.mark.parametrize('interfaces', [
    # The VC-500W and others also offer IPP over USB on a printer interface
    ((7, 4), (7, 2)),
    # The bidirectional interface tells the status
    ((7, 1), (7, 2)),
])
def test_bidirectional_printer_interface_is_taken(interfaces):
    device = SharedDevice(interfaces=interfaces)
    host = FakeHost(device)
    try:
        FakeQL(device)
        assert usb.query_status(host.address())['errors'] == []
        assert (0xA1, 0, 0, 1 << 8) in device.requests
    finally:
        host.close()


def test_printer_not_configured_by_the_host_is_configured():
    device = SharedDevice(configuration=0)
    host = FakeHost(device)
    try:
        FakeQL(device)
        usb.query_status(host.address())
        assert (0x00, 9, 1, 0) in device.requests
    finally:
        host.close()


def test_printer_linux_has_not_configured_is_found():
    # Linux lists a shared device without interfaces until a client
    # configures it
    keyboard, printer_ = SharedDevice('1-1', interfaces=((3, 1),)), SharedDevice('3-2', configuration=0)
    host = FakeHost(keyboard, printer_)
    try:
        FakeQL(printer_)
        assert usb.query_status(host.address())['errors'] == []
        assert (keyboard.imports, printer_.imports) == (0, 1)
    finally:
        host.close()


# The configuration of a QL-810W, and the one it sends in its standby: three
# endpoints without their attributes, the bytes after moved up
QL810W = bytes.fromhex('09025e00020100c001' '090400000207010200' '07058102400000' '07050202400000'
                       '090400010207010400' '07050102400000' '07058202400000' '0904010001ff010000' '07058303080010'
                       '090401010207010400' '07050302400000' '07058402400000')
QL810W_STANDBY = bytes.fromhex('09025e00020100c001' '090400000207010200' '07058102400000' '07050240000000'
                               '090400010207010400' '07050140000000' '07058202400000' '0904010001ff010000'
                               '07058303080010' '090401010207010400' '07050302400000' '07058440000000')
QL810W_ID = 'MFG:Brother;CMD:PT-CBP;MDL:QL-810W;CLS:PRINTER;CID:Brother LabelPrinter TypeD;'


def test_printer_in_its_standby_is_reached():
    device = SharedDevice(product=0x209C, device_id=QL810W_ID)
    device.descriptor = QL810W_STANDBY
    host = FakeHost(device)
    try:
        ql = FakeQL(device)
        assert usb.query_status(host.address())['errors'] == []
        assert ql.received == b'\x1biS'
        assert BROTHER.model_of(host.address()) == 'QL-810W'
        # Interface 0 as it is, not its IPP alternate setting
        assert (0xA1, 0, 0, 0) in device.requests
        assert not [request for request in device.requests if request[:2] == (0x01, 11)]
    finally:
        host.close()


def test_configuration_of_alternate_settings():
    # An alternate setting given first is one of interface 0
    assert config_descriptor((7, 2, [], 1), (7, 4, []), (7, 2, [], 1))[4:] == bytes.fromhex(
        '0201' '00c000' '090400010007010200' '090401000007010400' '090401010007010200')


def test_printer_interface_in_its_standby_on_an_alternate_setting():
    device = SharedDevice()
    device.descriptor = config_descriptor((7, 4, [(0x03, 0x02, 64), (0x83, 0x02, 64)]),
                                          (7, 2, [(0x02, 0x40, 0), (0x81, 0x02, 64)], 1))
    host = FakeHost(device)
    try:
        FakeQL(device)
        assert usb.query_status(host.address())['errors'] == []
        assert (0x01, 11, 1, 0) in device.requests
    finally:
        host.close()


@pytest.mark.parametrize('descriptor, expected', [
    (QL810W, (0, 0, 2, 1)),
    # The last bulk endpoint of a side
    (config_descriptor((7, 2, [(0x02, 0x02, 64), (0x04, 0x02, 64), (0x81, 0x02, 64)])), (0, 0, 4, 1)),
    # A last endpoint cut short after its attributes
    (config_descriptor((7, 2, [(0x02, 0x02, 64), (0x81, 0x02, 64)]))[:-3], (0, 0, 2, 1)),
    # Endpoints listed as control are left alone where an interface lists a bulk one out
    (config_descriptor((7, 2, [(0x02, 0x02, 64), (0x81, 0x40, 0)])), (0, 0, 2, None)),
    (config_descriptor((7, 1, [(0x02, 0x02, 64)]), (7, 2, [(0x04, 0x40, 0), (0x83, 0x02, 64)])), (0, 0, 2, None)),
], ids=['awake', 'two-bulk-out', 'cut-after-attributes', 'in-listed-as-control', 'bulk-out-first'])
def test_printer_interface_as_listed(descriptor, expected):
    assert usbip._printer_interface(descriptor) == expected


@pytest.mark.parametrize('descriptor, expected', [
    (QL810W_STANDBY, (0, 0, 2, 1)),
    # The same with a packet size of 512 bytes
    (config_descriptor((7, 2, [(0x81, 0x02, 512), (0x02, 0x00, 0x0002)])), (0, 0, 2, 1)),
    # A bulk endpoint before one listed as control, the first of those before others
    (config_descriptor((7, 2, [(0x02, 0x40, 0), (0x83, 0x40, 0), (0x81, 0x02, 64)])), (0, 0, 2, 1)),
    (config_descriptor((7, 2, [(0x02, 0x40, 0), (0x81, 0x40, 0), (0x83, 0x08, 0)])), (0, 0, 2, 1)),
    # The bidirectional one before others
    (config_descriptor((7, 1, [(0x04, 0x40, 0)]), (7, 2, [(0x02, 0x40, 0), (0x81, 0x02, 64)])), (1, 0, 2, 1)),
], ids=['standby', 'standby-512', 'bulk-over-control', 'first-control', 'protocol-first'])
def test_printer_interface_listed_as_control(descriptor, expected):
    assert usbip._printer_interface(descriptor) == expected


@pytest.mark.parametrize('descriptor', [QL810W[:-5], QL810W[:-18]], ids=['in-endpoint', 'in-interface'])
def test_printer_interface_of_a_configuration_cut_short(descriptor):
    assert usbip._printer_interface(descriptor) == (0, 0, 2, 1)


@pytest.mark.parametrize('descriptor', [
    # Broken endpoints of another class
    config_descriptor((3, 1, [(0x02, 0x40, 0), (0x81, 0x02, 64)])),
    # An interrupt endpoint is no bulk one
    config_descriptor((7, 2, [(0x02, 0x03, 8), (0x81, 0x02, 64)])),
    # A broken endpoint in, none out
    config_descriptor((7, 2, [(0x81, 0x40, 0)])),
    # Endpoint 0 is no data endpoint
    config_descriptor((7, 2, [(0x00, 0x40, 0), (0x81, 0x02, 64)])),
], ids=['other-class', 'interrupt', 'nothing-out', 'endpoint-0'])
def test_configuration_without_a_printer_interface(descriptor):
    with pytest.raises(OSError) as raised:
        usbip._printer_interface(descriptor)
    assert raised.value.errno == errno.ENODEV


def test_device_id_names_the_model():
    vc, ql = SharedDevice('1-1', device_id=VC500W_ID), SharedDevice('1-2')
    host = FakeHost(vc, ql)
    try:
        assert devices.usb_device_id(host.address('1-1')) == VC500W_ID
        assert VC500W.model_of(host.address('1-1')) == 'VC-500W'
        assert devices.usb_device_id(host.address('1-2')) == QL1100_ID
        assert VC500W.model_of(host.address('1-2')) is None
        assert (BROTHER.model_of(host.address('1-1')), BROTHER.model_of(host.address('1-2'))) == (None, 'QL-1100')
    finally:
        host.close()


def test_printer_that_cannot_be_reached_has_no_device_id():
    with socket.create_server(('127.0.0.1', 0)) as closed:
        port = closed.getsockname()[1]
    assert devices.usb_device_id(f'usbip://127.0.0.1:{port}') == ''


def test_printer_that_cannot_be_reached_is_tried_once_for_its_model(tmp_path, monkeypatch):
    attempts = []

    def unreachable(host, port, timeout, deadline=None):
        attempts.append(host)
        raise OSError(errno.EHOSTUNREACH, 'No route to host')
    monkeypatch.setattr(usbip, '_connect', unreachable)
    client = make_client(tmp_path, empty_repo=True)
    client.application.config.update(PRINTER_PRINTER='usbip://192.0.2.1', PRINTER_MODEL='QL-800')
    data = {'text': json.dumps([{'font': 'DejaVu Sans,Book', 'size': '40', 'text': 'Shelf'}]), 'label_size': '62'}
    assert client.post('/labeldesigner/api/preview', data=data).status_code == 200
    assert len(attempts) == 1
    # Printing tries it once more
    usbip._unreachable.clear()
    attempts.clear()
    assert outcome(client, client.post('/labeldesigner/api/print', data=data))[0] == 'failed'
    assert len(attempts) == 2
    # The model is asked again after a while
    usbip._unreachable[usbip.key('usbip://192.0.2.1')] -= usbip.UNREACHABLE_FOR
    attempts.clear()
    assert usbip.device_id('usbip://192.0.2.1') == '' and len(attempts) == 1


def test_printer_imported_meanwhile_is_asked_for_its_model():
    host = FakeHost(SharedDevice('1-2'))
    try:
        usbip._unreachable[usbip.key(host.address('1-2'))] = time.monotonic() + 60
        assert usbip.device_id(host.address('1-2')) == ''
        usbip.connect(host.address('1-2'))
        assert usbip.device_id(host.address('1-2')) == QL1100_ID
    finally:
        host.close()


def test_printer_switched_off_and_on_again(host):
    device = host.devices[0]
    FakeQL(device)
    usb.query_status(host.address())
    device.unplug()
    with pytest.raises(OSError) as error:
        usb.query_status(host.address())
    assert devices.unanswered_reason(error.value) == 'The printer is switched off or not connected'
    device.plug_in()
    FakeQL(device)
    assert usb.query_status(host.address())['errors'] == []
    assert device.imports == 2


def test_printer_used_by_another_client(host):
    FakeQL(host.devices[0])
    usb.query_status(host.address())
    with pytest.raises(OSError) as error:
        usbip.SharedPrinter(host.address('1-1'))
    assert devices.unanswered_reason(error.value) == 'The printer is in use by another program'


@pytest.mark.parametrize('shared, address', [((SharedDevice('1-1', interfaces=((3, 1),)),), ''), ((SharedDevice(),), '9-9')])
def test_no_printer_shared(shared, address):
    host = FakeHost(*shared)
    try:
        with pytest.raises(OSError) as error:
            usb.query_status(host.address(address))
        assert devices.unanswered_reason(error.value) == 'The printer is switched off or not connected'
    finally:
        host.close()


def test_printer_that_takes_no_data(host, monkeypatch):
    # The status request is written within the time of a status
    monkeypatch.setattr(usb, 'get_status', functools.partial(usb.get_status, timeout=0.2))
    monkeypatch.setattr(usb, 'ASK_AGAIN', 0.5)
    FakeQL(host.devices[0])
    usb.query_status(host.address())
    host.silent = True
    with pytest.raises(OSError) as error:
        usb.query_status(host.address())
    assert devices.unanswered_reason(error.value) == 'The printer does not answer'
    # The connection is given up and the host resets the printer: not imported again at once
    host.silent = False
    with pytest.raises(TimeoutError):
        usb.query_status(host.address())
    assert host.devices[0].imports == 1
    # The host lets the printer go only once it noticed the closed connection
    deadline = time.monotonic() + 5
    while host.devices[0].used and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(usb.ASK_AGAIN)
    assert usb.query_status(host.address())['errors'] == []
    assert host.devices[0].imports == 2


@pytest.mark.parametrize('busid', ['', '1-1'])
def test_printer_is_imported_again_right_after_its_connection_failed(host, busid):
    # The host tells it used, and lists it no longer, until it noticed the closed connection
    host.release_after = 0.3
    FakeQL(host.devices[0])
    usb.query_status(host.address(busid))
    usbip.connect(host.address(busid))._fail(OSError(errno.EIO, 'Writing to the printer failed (-71)'))
    assert usb.query_status(host.address(busid))['errors'] == []
    assert host.devices[0].imports == 2 and not usbip.unreachable(host.address(busid))


def test_printer_another_client_took_is_not_waited_for(host):
    FakeQL(host.devices[0])
    given_up = usbip.connect(host.address('1-1'))
    given_up.close()
    deadline = time.monotonic() + 5
    while host.devices[0].used and time.monotonic() < deadline:
        time.sleep(0.01)
    other = usbip.SharedPrinter(host.address('1-1'))
    try:
        given_up.given_up -= usbip.RELEASE_WAIT
        started = time.monotonic()
        with pytest.raises(OSError) as error:
            usbip.connect(host.address('1-1'))
        assert error.value.errno == errno.EBUSY and time.monotonic() - started < 1
    finally:
        other.close()


def test_printer_let_go_is_imported_again_right_after(host):
    host.release_after = 0.3
    FakeQL(host.devices[0])
    usbip.connect(host.address())
    usbip.disconnect(host.address())
    assert usb.query_status(host.address())['errors'] == []
    assert host.devices[0].imports == 2 and not usbip.unreachable(host.address())


def test_printer_shared_at_another_bus_id_right_after_its_connection_failed(host):
    # E.g., plugged in again at another port of the host
    FakeQL(host.devices[0])
    usbip.connect(host.address())._fail(OSError(errno.ENODEV, 'Writing to the printer failed, the printer is gone (-19)'))
    deadline = time.monotonic() + 5
    while host.devices[0].used and time.monotonic() < deadline:
        time.sleep(0.01)
    host.devices[0].busid = '1-2'
    assert usb.query_status(host.address())['errors'] == []
    assert host.devices[0].imports == 2


def test_printer_plugged_in_again_at_another_bus_id_is_told_from_another_printer(host):
    host.devices.append(SharedDevice(busid='1-2', product=0x2100, device_id=VC500W_ID))
    FakeQL(host.devices[0])
    usbip.connect(host.address())._fail(OSError(errno.ENODEV, 'Writing to the printer failed, the printer is gone (-19)'))
    deadline = time.monotonic() + 5
    while host.devices[0].used and time.monotonic() < deadline:
        time.sleep(0.01)
    # Listed after the other printer once it is plugged in again
    ql = host.devices.pop(0)
    ql.busid = '1-3'
    host.devices.append(ql)
    assert usbip.connect(host.address()).busid == '1-3'


def test_printer_plugged_out_is_not_taken_for_another_one_of_other_ids(host, monkeypatch):
    # E.g., a VC-500W, then a QL-1100 listed once the first is gone. Not
    # plugged in again while it is waited for.
    monkeypatch.setattr(usbip, 'RELEASE_WAIT', 0.5)
    host.devices.insert(0, SharedDevice(busid='1-1', product=0x2100, device_id=VC500W_ID))
    host.devices[1].busid = '1-2'
    FakeQL(host.devices[1])
    usbip.connect(host.address())._fail(OSError(errno.ENODEV, 'Writing to the printer failed, the printer is gone (-19)'))
    deadline = time.monotonic() + 5
    while host.devices[0].used and time.monotonic() < deadline:
        time.sleep(0.01)
    host.devices[0].unplug()
    with pytest.raises(usbip.NotShared):
        usbip.connect(host.address())
    assert host.devices[1].imports == 0


def test_printer_without_a_bus_id_is_the_one_let_go_by_its_bus_id(host, monkeypatch):
    # E.g., the Settings asking the host what it shares right after
    host.devices.append(SharedDevice(busid='1-2'))
    host.release_after = 0.3
    FakeQL(host.devices[0])
    FakeQL(host.devices[1])
    usbip.connect(host.address('1-1'))
    usbip.disconnect(host.address('1-1'))

    def listed_again(*args):
        raise AssertionError('Listed once more')
    # Taken from the list it waited for
    monkeypatch.setattr(usbip, '_printer_busid', listed_again)
    assert usbip.connect(host.address()).busid == '1-1'


def test_printer_imported_again_by_its_bus_id_is_not_waited_for_without_it(host):
    host.devices.append(SharedDevice(busid='1-2'))
    host.release_after = 0.3
    FakeQL(host.devices[0])
    FakeQL(host.devices[1])
    usbip.connect(host.address('1-1'))
    usbip.disconnect(host.address('1-1'))
    # E.g., by its status poll
    usbip.connect(host.address('1-1'))
    started = time.monotonic()
    assert usbip.connect(host.address()).busid == '1-2'
    assert time.monotonic() - started < 1


def test_printer_plugged_in_again_a_moment_later_at_another_bus_id_is_imported(host):
    FakeQL(host.devices[0])
    usbip.connect(host.address())._fail(OSError(errno.ENODEV, 'Writing to the printer failed, the printer is gone (-19)'))
    deadline = time.monotonic() + 5
    while host.devices[0].used and time.monotonic() < deadline:
        time.sleep(0.01)
    device = host.devices[0]
    device.unplug()

    def plug_in():
        time.sleep(0.3)
        device.busid = '1-3'
        device.plug_in()
    threading.Thread(target=plug_in, daemon=True).start()
    assert usbip.connect(host.address()).busid == '1-3'


def test_printer_another_client_took_right_after_is_asked_a_few_times(host, monkeypatch):
    monkeypatch.setattr(usbip, 'RELEASE_WAIT', 1)
    FakeQL(host.devices[0])
    given_up = usbip.connect(host.address('1-1'))
    given_up.close()
    deadline = time.monotonic() + 5
    while host.devices[0].used and time.monotonic() < deadline:
        time.sleep(0.01)
    other = usbip.SharedPrinter(host.address('1-1'))
    try:
        given_up.given_up = time.monotonic()
        seen = len(host.connections)
        with pytest.raises(OSError) as error:
            usbip.connect(host.address('1-1'))
        assert error.value.errno == errno.EBUSY and len(host.connections) - seen <= 6
    finally:
        other.close()


def test_status_request_the_printer_does_not_take_in_time_keeps_the_connection(host):
    # One transfer the host keeps: the printer may take it whole later
    FakeQL(host.devices[0])
    printer_ = usbip.connect(host.address())
    host.silent = True
    for _ in range(2):
        with pytest.raises(TimeoutError):
            printer_.write(b'\x1f\x11\x11', 0.2, request=True)
        assert usbip.connected(host.address())
    # Data written after it waits for it, and gives the connection up as before
    with pytest.raises(TimeoutError):
        printer_.write(b'job', 0.2)
    assert not usbip.connected(host.address())


@pytest.mark.parametrize('data, asking, status', [(b'\0' * (usbip.WRITE_SIZE + 1), False, -71),
                                                  (b'\0' * (usbip.WRITE_SIZE + 1), False, -32),
                                                  (b'\x1biS', True, -71)])
def test_failed_transfer_of_a_write_gives_up_the_connection(data, asking, status):
    # The printer may hold what came before: the host resets it as the connection closes
    failed = []
    printer_ = object.__new__(usbip.SharedPrinter)
    printer_._write_lock, printer_._left, printer_._out = threading.Lock(), None, 2
    answers = {1: (status, b'')} if asking else {1: (0, b''), 2: (status, b'')}
    seqnums = iter(list(answers))
    printer_._wait = lambda seqnum, timeout: answers.pop(seqnum, None)
    printer_._submit = lambda endpoint, direction, length, data: next(seqnums)
    printer_._fail = failed.append
    with pytest.raises(OSError) as error:
        printer_.write(data, 0.2, asking)
    assert error.value.errno == errno.EIO and len(failed) == 1 and not answers


def _left_over(late: int, failed: list):
    """A shared printer whose request 7 timed out, answered late with status
    late; the next write is transfer 8, failed tells the connections given
    up."""
    printer_ = object.__new__(usbip.SharedPrinter)
    printer_._write_lock, printer_._left, printer_._out = threading.Lock(), 7, 2
    answers = {7: (late, b''), 8: (0, b'')}
    printer_._wait = lambda seqnum, timeout: answers.pop(seqnum, None)
    printer_._submit = lambda endpoint, direction, length, data: 8
    printer_._fail = failed.append
    return printer_, answers


def test_late_error_of_a_request_given_up_gives_up_the_connection():
    # The printer may hold a part of it: the host resets it as the connection closes
    failed = []
    printer_, answers = _left_over(-71, failed)
    with pytest.raises(OSError):
        printer_.write(b'job', 0.2)
    assert printer_._left is None and len(failed) == 1 and 8 in answers


def test_late_answer_of_a_request_telling_the_printer_gone_fails_the_next_write():
    failed = []
    printer_, answers = _left_over(-19, failed)
    with pytest.raises(OSError):
        printer_.write(b'job', 0.2)
    assert printer_._left is None and len(failed) == 1 and 8 in answers


def test_job_after_a_late_error_of_a_request_goes_out_on_a_new_connection(host):
    ql = FakeQL(host.devices[0])
    printer_ = usbip.connect(host.address())
    host.silent = True
    with pytest.raises(TimeoutError):
        printer_.write(b'\x1f\x11\x11', 0.2, request=True)
    host.silent = False
    host.answer_held(-71)
    job = b'job\x1a'
    info = usb.send_job(job, host.address(), [30])
    assert info['did_print'] and ql.received == job
    assert usbip.connect(host.address()) is not printer_ and host.devices[0].imports == 2


def test_late_error_of_a_request_given_up_has_the_next_connect_import_anew(host):
    FakeQL(host.devices[0])
    printer_ = usbip.connect(host.address())
    host.silent = True
    with pytest.raises(TimeoutError):
        printer_.write(b'\x1f\x11\x11', 0.2, request=True)
    host.silent = False
    host.answer_held(-71)
    deadline = time.monotonic() + 2
    while usbip.connected(host.address()) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert usbip.connect(host.address()) is not printer_ and host.devices[0].imports == 2


def test_read_error_of_a_working_connection_is_raised_during_the_first_write(monkeypatch):
    raised = []

    class Working:
        broken = False

        def read(self, length, timeout):
            raise OSError(errno.EIO, 'Reading from the printer failed (-71)')

        def write(self, data, timeout, request):
            # A job is read while it is written
            try:
                printer_.read(32)
            except OSError as e:
                raised.append(e)
    monkeypatch.setattr(usbip, 'connect', lambda address: Working())
    printer_ = backends.UsbipPrinter('usbip://127.0.0.1')
    printer_.write(b'job', 1)
    assert len(raised) == 1


def test_read_of_a_connection_given_up_fails_no_job_a_new_one_took(monkeypatch):
    reading, written = threading.Event(), threading.Event()

    class GivenUp:
        broken = True

        def read(self, length, timeout):
            reading.set()
            written.wait(2)
            raise OSError(errno.EIO, 'Writing to the printer failed (-71)')

        def write(self, data, timeout, request):
            raise usbip.Unsent(errno.EIO, 'Writing to the printer failed (-71)')

        def close(self):
            pass

    class New:
        broken = False

        def write(self, data, timeout, request):
            pass

        def read(self, length, timeout):
            return b''
    connections = iter((GivenUp(), New()))
    monkeypatch.setattr(usbip, 'connect', lambda address, deadline=None: next(connections))
    printer_ = backends.UsbipPrinter('usbip://127.0.0.1')
    read = []
    reader = threading.Thread(target=lambda: read.append(printer_.read(32)), daemon=True)
    reader.start()
    reading.wait(2)
    printer_.write(b'job', 1)
    written.set()
    reader.join(2)
    assert read == [b'']


def test_late_error_of_a_request_fails_a_job_that_sent_a_part_on_its_connection(host):
    # The printer took the part on the connection the host resets
    FakeQL(host.devices[0])
    job = backends.open_printer(host.address())
    job.write(b'start', 1)
    host.silent = True
    with pytest.raises(TimeoutError):
        job.dev.write(b'\x1f\x11\x11', 0.2, request=True)
    host.silent = False
    host.answer_held(-71)
    with pytest.raises(OSError):
        job.write(b'end', 1)
    assert host.devices[0].imports == 1


def test_job_after_a_late_error_of_a_request_is_sent_within_its_timeout(host):
    # The host lets the printer go only after a while, more than the job may take
    host.release_after = 2
    FakeQL(host.devices[0])
    job = backends.open_printer(host.address())
    host.silent = True
    with pytest.raises(TimeoutError):
        job.dev.write(b'\x1biS', 0.2, request=True)
    host.silent = False
    host.answer_held(-71)
    started = time.monotonic()
    with pytest.raises(OSError):
        job.write(b'job', 0.5)
    assert time.monotonic() - started < 1.5
    # Its time ran out, the printer was not found unreachable
    assert not usbip.unreachable(host.address())


def test_job_sent_anew_waits_for_another_import_only_within_its_timeout(host):
    FakeQL(host.devices[0])
    job = backends.open_printer(host.address())
    host.silent = True
    with pytest.raises(TimeoutError):
        job.dev.write(b'\x1biS', 0.2, request=True)
    host.silent = False
    host.answer_held(-71)
    # E.g., device_id() importing it, which takes up to its handshake
    lock, held, done = usbip._lock(usbip.key(host.address())), threading.Event(), threading.Event()

    def hold():
        with lock:
            held.set()
            done.wait(5)
    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    held.wait(1)
    started = time.monotonic()
    try:
        with pytest.raises(OSError):
            job.write(b'job', 0.5)
        assert time.monotonic() - started < 1.5
    finally:
        done.set()
        holder.join(5)


def test_printer_whose_import_fails_right_after_is_not_taken_for_another_one(host):
    # The host closes the connection instead of telling the printer used
    host.devices.append(SharedDevice(busid='1-2'))
    host.release_after, host.closes_used = 0.5, True
    FakeQL(host.devices[0])
    FakeQL(host.devices[1])
    usbip.connect(host.address())._fail(OSError(errno.EIO, 'Writing to the printer failed (-71)'))
    with pytest.raises(OSError):
        usbip.connect(host.address())
    assert host.devices[1].imports == 0


def test_printer_let_go_is_tried_again_after_a_failed_import(host, monkeypatch):
    host.release_after = 0.5
    FakeQL(host.devices[0])
    usbip.connect(host.address())
    usbip.disconnect(host.address())
    real, calls = usbip.SharedPrinter, []

    def reset_once(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise OSError(errno.ECONNRESET, 'Connection reset by peer')
        return real(*args, **kwargs)
    monkeypatch.setattr(usbip, 'SharedPrinter', reset_once)
    with pytest.raises(OSError):
        usbip.connect(host.address())
    # Let go a moment ago still: the host is waited for
    assert usbip.connect(host.address()).busid == '1-1'


def test_printer_let_go_by_another_spelling_is_imported_again_right_after(host):
    host.release_after = 0.3
    FakeQL(host.devices[0])
    usbip.connect(host.address())
    usbip.disconnect(host.address())
    assert usb.query_status(host.address('1-1'))['errors'] == []


def test_printer_shared_without_a_bus_id_is_not_taken_for_another_one_let_go(host):
    host.devices.append(SharedDevice(busid='1-2'))
    host.release_after = 0.5
    FakeQL(host.devices[0])
    FakeQL(host.devices[1])
    usbip.connect(host.address('1-2'))
    usbip.disconnect(host.address('1-2'))
    # The printer the host shares first, not the one let go
    assert usbip.connect(host.address()).busid == '1-1'


def test_read_of_a_connection_given_up_waits_for_the_first_write(monkeypatch):
    reads, writing = [], threading.Event()

    class Gone:
        broken = True

        def read(self, length, timeout):
            writing.wait(1)
            reads.append(length)
            raise OSError(errno.ENODEV, 'Reading from the printer failed, the printer is gone (-19)')

        def write(self, data, timeout, request):
            # A while before it raises, the job is read meanwhile
            writing.set()
            time.sleep(0.3)
            raise OSError(errno.ENODEV, 'The printer is gone')
    monkeypatch.setattr(usbip, 'connect', lambda address, deadline=None: Gone())
    with pytest.raises(OSError):
        usb._write_reading(backends.UsbipPrinter('usbip://127.0.0.1'), b'job')
    assert len(reads) == 1


def test_connection_tells_whether_it_is_broken_while_a_transfer_holds_it(host):
    FakeQL(host.devices[0])
    printer_ = usbip.connect(host.address())
    told = []
    with printer_._lock:
        checking = threading.Thread(target=lambda: told.append(printer_.broken), daemon=True)
        checking.start()
        checking.join(0.5)
        assert told == [False]


def _left_failed_late(host):
    """The printer of the host on a connection whose request left over was
    answered with an error after the write gave up waiting for it."""
    printer_ = usbip.connect(host.address())
    host.silent = True
    with pytest.raises(TimeoutError):
        printer_.write(b'\x1biS', 0.2, request=True)
    host.silent = False
    host.answer_held(-71)
    deadline = time.monotonic() + 2
    while not printer_.broken and time.monotonic() < deadline:
        time.sleep(0.01)
    return printer_


def test_connection_whose_request_failed_late_is_told_broken_until_it_is_given_up(host):
    FakeQL(host.devices[0])
    printer_ = _left_failed_late(host)
    told, written = [], printer_._written

    def checked(answer, request):
        told.append(printer_.broken)
        written(answer, request)
    printer_._written = checked
    with pytest.raises(usbip.Unsent):
        printer_.write(b'job', 1)
    assert told == [True]


def test_job_sent_anew_with_no_time_left_is_not_sent(host, monkeypatch):
    ql = FakeQL(host.devices[0])
    job = backends.open_printer(host.address())
    _left_failed_late(host)
    connect = usbip.connect

    def late(address, deadline=None):
        # Imported again right before the time of the write ends
        time.sleep(max(0.0, deadline - time.monotonic() - 0.05))
        return connect(address)
    monkeypatch.setattr(usbip, 'connect', late)
    with pytest.raises(OSError) as error:
        job.write(b'job', 0.5)
    assert not isinstance(error.value, TimeoutError) and ql.received == b''
    assert devices.unanswered_reason(error.value) == 'The printer does not answer'


def test_job_whose_printer_is_not_imported_again_in_time_is_told_not_sent(host, monkeypatch):
    # Not a printer that took nothing of it, which a driver tells as stalled or busy
    FakeQL(host.devices[0])
    job = backends.open_printer(host.address())
    _left_failed_late(host)

    def timed_out(address, deadline=None):
        raise TimeoutError(errno.ETIMEDOUT, 'The host took too long to answer')
    monkeypatch.setattr(usbip, 'connect', timed_out)
    with pytest.raises(OSError) as error:
        job.write(b'job', 0.5)
    assert not isinstance(error.value, TimeoutError)
    # Not one taken for switched off, which is not asked again for a while
    assert devices.unanswered_reason(error.value) == 'The printer does not answer'


def test_status_request_sent_anew_late_still_goes_out(host, monkeypatch):
    # It stays submitted where it is not taken in time, no part of a job is left
    ql = FakeQL(host.devices[0])
    query = backends.open_printer(host.address())
    _left_failed_late(host)
    connect = usbip.connect

    def late(address, deadline=None):
        time.sleep(max(0.0, deadline - time.monotonic() - 0.3))
        return connect(address)
    monkeypatch.setattr(usbip, 'connect', late)
    query.write(b'\x1biS', 1, request=True)
    deadline = time.monotonic() + 2
    while ql.received != b'\x1biS' and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ql.received == b'\x1biS'


def test_printers_are_closed_while_a_query_is_collected(host, monkeypatch):
    # Python collects a query in a reference cycle at any time, also right after its printer was closed
    query, close = backends.open_printer(host.address()), usbip.SharedPrinter.close

    def closed(printer_):
        close(printer_)
        query.dispose()
    monkeypatch.setattr(usbip.SharedPrinter, 'close', closed)
    close_shared(usbip._printers)
    assert usbip._printers == {} and query.dev.broken


def test_printers_are_closed_while_another_thread_lets_the_last_one_go():
    class Emptied(dict):
        def __len__(self):
            # As it was before the other thread took it out
            return 1
    close_shared(Emptied())


def test_connection_that_failed_is_let_go_once_released(host):
    FakeQL(host.devices[0])
    printer_ = usbip.connect(host.address())
    printer_._fail(OSError(errno.EIO, 'Writing to the printer failed (-71)'))
    usbip.release(printer_)
    assert usbip.key(host.address()) not in usbip._printers


def test_printer_taken_out_while_it_is_let_go(host, monkeypatch):
    # Python may collect a query of the printer in between, which lets it go too
    class Collecting(dict):
        def get(self, name, default=None):
            found = super().get(name, default)
            self.clear()
            return found
    printer_ = usbip.connect(host.address())
    name = usbip.key(host.address())
    monkeypatch.setattr(usbip, '_printers', Collecting({name: printer_}))
    usbip._let_go(name, printer_)
    assert name in usbip._released and printer_.broken


def test_answer_between_queries_is_kept(host):
    # One read stays submitted: what the printer sends meanwhile is not lost
    shared = usbip.connect(host.address())
    assert shared.read(32, 0.05) == b''
    host.devices[0].printer.sendall(b'unasked')
    assert shared.read(3, 1) == b'una'
    assert shared.read(32, 1) == b'sked'


@pytest.mark.parametrize('latency, read_latency, reply_size, after_import', [
    pytest.param(0, 0, None, False, id='fast'),
    # A slow link, a read ending with each reply as a printer's transfer does
    pytest.param(0.02, 0, 32, False, id='20 ms'),
    pytest.param(0.06, 0, 32, False, id='60 ms'),
    # Only reads slow, e.g. a host slow on its USB side
    pytest.param(0, 0.02, 32, False, id='reads 20 ms'),
    pytest.param(0, 0.06, 32, False, id='reads 60 ms'),
    # A link that slows down after the import, e.g. Wi-Fi saving power
    pytest.param(0.06, 0, 32, True, id='60 ms after the import'),
])
def test_status_query_reads_the_reply_to_its_own_request(host, monkeypatch, latency, read_latency, reply_size,
                                                         after_import):
    if not after_import:
        host.latency, host.read_latency = latency, read_latency
    host.reply_size = reply_size
    monkeypatch.setattr(usb, 'get_status', functools.partial(usb.get_status, timeout=0.1 + 5 * (latency + read_latency)))
    ql = HoldingQL(host.devices[0], width=62)
    with pytest.raises(TimeoutError):
        usb.query_status(host.address())
    host.latency, host.read_latency = latency, read_latency
    # Cleared at the printer, it answers the request and its retry, which
    # reach the server before the label designer asks again: that poll
    # takes them without asking
    ql.clear()
    shared = usbip.connect(host.address())
    deadline = time.monotonic() + 5
    while not shared._answers and time.monotonic() < deadline:
        time.sleep(0.01)
    asked = len(ql.received)
    assert usb.query_status(host.address())['errors'] == [] and len(ql.received) == asked
    # Then the roll is swapped, and swapped again
    for width in (29, 12, 38):
        ql.width = width
        assert usb.query_status(host.address())['media_width'] == width


# The wait for a status shortened from 2 s, with room for a busy machine that
# answers later than the host delays
HELD_WAIT = 0.5


@pytest.fixture
def lost_at_once(monkeypatch):
    """Each query asks again, as one does once the request before counts as
    lost."""
    monkeypatch.setattr(usb, 'ASK_AGAIN', 0)


@pytest.mark.parametrize('cleared_at', [5, 6], ids=['request', 'retry'])
def test_error_cleared_while_a_poll_waits(host, monkeypatch, lost_at_once, cleared_at):
    # Held through two requests and their retries, cleared while the third
    # request or its retry waits: the reply that comes first is the oldest
    host.latency, host.reply_size = 0.06, 32
    monkeypatch.setattr(usb, 'get_status', functools.partial(usb.get_status, timeout=HELD_WAIT))
    ql = HoldingQL(host.devices[0], width=62)
    for _ in range(2):
        with pytest.raises(TimeoutError):
            usb.query_status(host.address())
    ql.cleared_at = cleared_at
    usb.query_status(host.address())
    for width in (29, 12, 38, 17):
        ql.width = width
        assert usb.query_status(host.address())['media_width'] == width


def test_replies_held_over_several_polls_are_waited_for(host, monkeypatch, lost_at_once):
    host.latency, host.reply_size = 0.06, 32
    monkeypatch.setattr(usb, 'get_status', functools.partial(usb.get_status, timeout=HELD_WAIT))
    ql = HoldingQL(host.devices[0], width=62)
    for _ in range(3):
        with pytest.raises(TimeoutError):
            usb.query_status(host.address())
    assert ql.held == 6
    ql.clear()
    ql.width = 29
    assert usb.query_status(host.address())['media_width'] == 29


def test_two_pollers_share_the_one_request(host, monkeypatch):
    # E.g. two tabs of the label designer, each asking every 2 s
    monkeypatch.setattr(usb, 'get_status', functools.partial(usb.get_status, timeout=0.1))
    ql = HoldingQL(host.devices[0], width=62)
    outcomes = []

    def poll():
        for _ in range(5):
            try:
                outcomes.append(usb.query_status(host.address()))
            except TimeoutError as e:
                outcomes.append(e)
    pollers = [threading.Thread(target=poll) for _ in range(2)]
    for poller in pollers:
        poller.start()
    for poller in pollers:
        poller.join(10)
    assert len(outcomes) == 10 and all(isinstance(outcome, TimeoutError) for outcome in outcomes)
    # The request and its retry
    assert ql.held == 2


def test_poll_while_a_request_is_outstanding_returns_at_once(host, monkeypatch):
    monkeypatch.setattr(usb, 'get_status', functools.partial(usb.get_status, timeout=0.5))
    ql = HoldingQL(host.devices[0], width=62)
    with pytest.raises(TimeoutError):
        usb.query_status(host.address())
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        usb.query_status(host.address())
    assert time.monotonic() - start < 0.5 and ql.held == 2


def test_printer_switched_off_with_a_request_outstanding(host, monkeypatch):
    # Switched on again, it holds no request: it is asked at once
    monkeypatch.setattr(usb, 'get_status', functools.partial(usb.get_status, timeout=0.1))
    device = host.devices[0]
    HoldingQL(device, width=62)
    with pytest.raises(TimeoutError):
        usb.query_status(host.address())
    device.unplug()
    with pytest.raises(OSError) as error:
        usb.query_status(host.address())
    assert devices.unanswered_reason(error.value) == 'The printer is switched off or not connected'
    device.plug_in()
    FakeQL(device)
    assert usb.query_status(host.address())['errors'] == []


def test_answer_longer_than_asked_ends_the_connection(host):
    shared = usbip.connect(host.address())
    host.extra = bytes(usbip.READ_SIZE)
    host.devices[0].printer.sendall(b'status')
    with pytest.raises(OSError):
        shared.read(32, 1)
    assert shared.broken


@pytest.mark.skipif(not hasattr(socket, 'TCP_USER_TIMEOUT'), reason='Linux only')
def test_host_that_acknowledges_nothing_is_given_up(host):
    shared = usbip.connect(host.address())
    assert shared._socket.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT) == usbip.USER_TIMEOUT * 1000


class Answers:
    """A connection that receives the bytes or raises the errors given."""

    def __init__(self, *answers):
        self.answers = list(answers)

    def recv(self, size):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_quiet_host_is_waited_for():
    assert usbip._receive(Answers(TimeoutError('timed out'), b'data'), 4, lambda: False) == b'data'


def test_connection_the_kernel_gave_up_ends():
    with pytest.raises(TimeoutError) as error:
        usbip._receive(Answers(TimeoutError(errno.ETIMEDOUT, 'Connection timed out'), b'data'), 4, lambda: False)
    assert error.value.errno == errno.ETIMEDOUT


@pytest.mark.parametrize('one, other, same', [
    ('USBIP://Printer-Pi', 'usbip://printer-pi:3240', True),
    ('usbip://printer-pi/1-1', 'usbip://printer-pi:3240/1-1', True),
    ('usbip://printer-pi/1-1', 'usbip://printer-pi/1-2', False),
    ('usbip://[2001:DB8::1]', 'usbip://[2001:db8::1]:3240', True),
    ('usbip://printer-pi', 'tcp://printer-pi', False),
])
def test_one_lock_for_each_shared_printer(one, other, same):
    assert (devices.lock_key(one) == devices.lock_key(other)) is same


def test_shared_printer_in_the_label_designer(host, tmp_path):
    ql = FakeQL(host.devices[0])
    client = make_client(tmp_path)
    client.application.config.update(PRINTER_PRINTER=host.address(), PRINTER_MODEL='QL-800')
    shown = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert (shown['path'], shown['media_width'], shown['errors']) == (host.address(), 62, [])
    response = client.post('/labeldesigner/api/print', data={'label_size': '62', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '')
    assert ql.received.endswith(b'\x1a') and len(ql.received) > 1000


def test_shared_brother_printer_is_the_model_its_device_id_names(host, tmp_path):
    # Not the model PRINTER_MODEL names, also for requests that name none
    ql = FakeQL(host.devices[0])
    client = make_client(tmp_path)
    client.application.config.update(PRINTER_PRINTER=host.address(), PRINTER_MODEL='QL-800')
    with client.application.test_request_context():
        assert routes._printer(None, None) == (host.address(), 'QL-1100')
        assert routes._printer(None, 'QL-800') == (host.address(), 'QL-800')
    # Only the QL-1100 series takes it
    response = client.post('/labeldesigner/api/print', data={'label_size': '103', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '')
    assert ql.received.endswith(b'\x1a')


def test_shared_printer_switched_off_is_the_model_its_device_id_named(host, tmp_path):
    device = host.devices[0]
    FakeQL(device)
    client = make_client(tmp_path)
    client.application.config.update(PRINTER_PRINTER=host.address(), PRINTER_MODEL='QL-800')
    data = {'label_size': '103', 'print_type': 'text', 'text': TEXT}
    assert outcome(client, client.post('/labeldesigner/api/print', data=data)) == ('printed', '')
    device.unplug()
    # Seen switched off, e.g. by the label designer, the host let it go
    shown = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert shown['errors'] == ['The printer is switched off or not connected']
    off, told = outcome(client, client.post('/labeldesigner/api/print', data=data))
    assert off == 'failed' and told.endswith('The printer is switched off or not connected')
    # Switched on again right away, the job is made for it
    device.plug_in()
    with client.application.test_request_context():
        assert routes._printer(None, None) == (host.address(), 'QL-1100')
    ql = FakeQL(device)
    assert outcome(client, client.post('/labeldesigner/api/print', data=data)) == ('printed', '')
    assert ql.received.endswith(b'\x1a')


def test_shared_printer_switched_off_keeps_its_settings_key(tmp_path):
    device = SharedDevice(device_id=QL1100_ID + 'SN:A1Z123456;')
    host = FakeHost(device)
    try:
        FakeQL(device)
        usb.query_status(host.address())
        device.unplug()
        with pytest.raises(OSError):
            usb.query_status(host.address())
        assert printer_settings.key(host.address()) == 'usb:QL-1100/A1Z123456'
    finally:
        host.close()


def test_shared_vc500w_is_known_by_its_device_id(tmp_path, monkeypatch):
    for name, value in (('POLL_INTERVAL', 0.01), ('DATA_DELAY', 0.05), ('FILL_WAIT', 0.05), ('START_TIMEOUT', 0.05)):
        monkeypatch.setattr(vc500w, name, value)
    vc = FakeVC500W(usbip=True)
    try:
        client = make_client(tmp_path)
        client.application.config.update(PRINTER_PRINTER=vc.target, PRINTER_MODEL='QL-800')

        def ql_commands(*args):
            raise AssertionError('A VC-500W must not get the commands of a QL printer')
        monkeypatch.setattr(usb, 'query_status', ql_commands)
        monkeypatch.setattr(usb, 'send_job', ql_commands)
        shown = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
        assert (shown['model'], shown['media_width']) == ('VC-500W', 25)
        response = client.post('/labeldesigner/api/print', data={'label_size': 'vc25', 'print_type': 'text', 'text': TEXT})
        assert outcome(client, response) == ('printed', '')
        assert len(vc.images) == 1
    finally:
        vc.close()


def test_shared_receipt_printer(tmp_path):
    device = SharedDevice(product=0x0E15, device_id='MFG:EPSON;CMD:ESC/POS;MDL:TM-T20II;CLS:PRINTER;')
    host = FakeHost(device)
    try:
        tm = FakeTM(device)
        client = make_client(tmp_path)
        client.application.config.update(PRINTER_PRINTER=host.address(), PRINTER_MODEL='Epson/ESC-POS')
        tm.replies[escpos.PAPER] = bytes([0x12 | 0x60])
        shown = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
        assert (shown['model'], shown['errors']) == ('Epson/ESC-POS', ['The printer has no paper'])
        tm.replies[escpos.PAPER] = bytes([0x12])
        response = client.post('/labeldesigner/api/print', data={'label_size': 'escpos58', 'print_type': 'text', 'text': TEXT})
        assert outcome(client, response) == ('printed', '')
        assert tm.wait_for(escpos.CUT).startswith(escpos.INIT + escpos.CENTER + b'\x1dv0')
        assert (device.imports, device.resets) == (1, 0)
    finally:
        host.close()


def test_shared_printer_that_cannot_be_reached(tmp_path):
    with socket.create_server(('127.0.0.1', 0)) as closed:
        address = f'usbip://127.0.0.1:{closed.getsockname()[1]}'
    client = make_client(tmp_path)
    client.application.config.update(PRINTER_PRINTER=address, PRINTER_MODEL='QL-800')
    shown = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert (shown['path'], shown['errors']) == (address, ['The printer refuses the connection'])


def test_requests_name_only_configured_shared_printers(tmp_path):
    # The server connects only to hosts the configuration names
    client = make_client(tmp_path)
    response = client.post('/labeldesigner/api/print', data={
        'printer': 'usbip://192.0.2.1', 'label_size': '62', 'print_type': 'text', 'text': TEXT})
    assert 'Unsupported printer' in response.get_json()['message']


@pytest.mark.parametrize('stage', ['devlist', 'import'])
def test_host_that_trickles_is_given_up(monkeypatch, stage):
    # Its device list and the import have one deadline together
    monkeypatch.setattr(usbip, 'HANDSHAKE_TIMEOUT', 1)
    host = TricklingHost(stage)
    try:
        started = time.monotonic()
        with pytest.raises(OSError):
            within(5, lambda: usbip.connect(host.address()))
        assert time.monotonic() - started < 2
        assert not usbip.connected(host.address())
    finally:
        host.close()


def test_devices_a_host_lists_are_few():
    host = FakeHost(*(SharedDevice(busid=f'1-{i}') for i in range(1, 41)))
    try:
        assert [d['busid'] for d in usbip.shared_devices('127.0.0.1', host.port)] == [f'1-{i}' for i in range(1, usbip.MAX_DEVICES + 1)]
    finally:
        host.close()


def test_device_id_is_not_waited_for_while_the_printer_is_imported(host):
    FakeQL(host.devices[0])
    told = usbip.connect(host.address()).device_id
    usbip.disconnect(host.address())
    taken, done = threading.Event(), threading.Event()

    def importing():
        with usbip._lock(usbip.key(host.address())):
            taken.set()
            done.wait(10)
    threading.Thread(target=importing, daemon=True).start()
    taken.wait()
    try:
        assert within(2, lambda: usbip.device_id(host.address())) == told
        assert within(2, lambda: devices.usb_device_id(host.address(), connect=False)) == told
        # Let go later, once the import is done
        within(2, lambda: usbip.disconnect(host.address()))
    finally:
        done.set()


def test_known_device_id_imports_nothing(host):
    assert devices.usb_device_id(host.address(), connect=False) == ''
    assert host.devices[0].imports == 0
    usbip.connect(host.address())
    assert devices.usb_device_id(host.address(), connect=False) == QL1100_ID


def test_model_waits_for_the_first_import_of_the_printer():
    # No device ID told yet: the model is not taken from the configuration
    # while another thread imports the printer over a slow link
    device = SharedDevice(product=0x0E15, device_id='MFG:EPSON;CMD:ESC/POS;MDL:TM-T20II;CLS:PRINTER;')
    host = FakeHost(device)
    taken = threading.Event()

    def first_import():
        with usbip._lock(usbip.key(host.address())):
            taken.set()
            time.sleep(3)
            usbip.connect(host.address())
    threading.Thread(target=first_import, daemon=True).start()
    taken.wait()
    try:
        assert within(8, lambda: drivers.resolve(host.address(), 'QL-800'))[1] == 'Epson/ESC-POS'
    finally:
        host.close()


def test_model_waits_for_one_import_at_most(monkeypatch):
    # Another thread holds the printer, e.g. in an import that fails slowly
    monkeypatch.setattr(usbip, 'HANDSHAKE_TIMEOUT', 1)
    monkeypatch.setattr(usbip, 'CONNECT_TIMEOUT', 0.25)
    address = 'usbip://127.0.0.1:3299'
    taken, done = threading.Event(), threading.Event()

    def importing():
        with usbip._lock(usbip.key(address)):
            taken.set()
            done.wait(20)
    threading.Thread(target=importing, daemon=True).start()
    taken.wait()
    try:
        started = time.monotonic()
        assert within(10, lambda: drivers.resolve(address, 'QL-800'))[1] == 'QL-800'
        assert time.monotonic() - started < 2.5
    finally:
        done.set()


def test_a_failed_import_is_not_tried_again_at_once(monkeypatch):
    with socket.create_server(('127.0.0.1', 0)) as closed:
        address = f'usbip://127.0.0.1:{closed.getsockname()[1]}'
    with pytest.raises(OSError):
        usbip.connect(address)
    tried = []

    def refused(*args, **kwargs):
        tried.append(args)
        raise ConnectionRefusedError(errno.ECONNREFUSED, 'Connection refused')
    monkeypatch.setattr(usbip, '_connect', refused)
    assert usbip.device_id(address) == ''
    assert tried == []


TM_T20II = 'MFG:EPSON;CMD:ESC/POS;MDL:TM-T20II;CLS:PRINTER;'


@pytest.fixture
def unknown_epson(tmp_path):
    """An Epson receipt printer shared over USB/IP that never told its device
    ID: its first import failed a moment ago, e.g. in a status query. The
    label designer has the default model."""
    device = SharedDevice(product=0x0E15, device_id=TM_T20II)
    host = FakeHost(device)
    tm = FakeTM(device)
    usbip._unreachable[usbip.key(host.address())] = time.monotonic() + 60
    client = make_client(tmp_path, empty_repo=True)
    client.application.config.update(PRINTER_PRINTER=host.address(), PRINTER_MODEL='QL-800')
    yield client, tm
    host.close()


def test_a_job_made_for_another_model_is_not_sent(unknown_epson):
    client, tm = unknown_epson
    answer = client.post('/labeldesigner/api/print', data={'label_size': '62', 'print_type': 'text', 'text': TEXT})
    assert (answer.status_code, outcome(client, answer)) == (200, ('failed', printer.WRONG_MODEL))
    assert tm.received == b''
    # Imported meanwhile, it is the model its device ID names
    with client.application.test_request_context():
        assert routes._printer(None, None)[1] == 'Epson/ESC-POS'


@pytest.mark.parametrize('path, values', [('feed', {}), ('calibration/print', {'model': 'Niimbot/B1', 'label_size': 'niimbot40x30'})])
def test_a_job_of_its_own_made_for_another_model_is_not_sent(unknown_epson, path, values):
    client, tm = unknown_epson
    answer = client.post(f'/labeldesigner/api/{path}', data=values)
    assert (answer.status_code, outcome(client, answer)) == (200, ('failed', printer.WRONG_MODEL))
    assert tm.received == b''


def test_a_printer_that_never_told_its_model_is_asked_in_its_own_commands(unknown_epson):
    client, tm = unknown_epson
    shown = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert shown['model'] == 'Epson/ESC-POS'
    assert tm.received == b''


def test_shared_zpl_printer(tmp_path):
    # A Datamax in its ZPL emulation shared by a Raspberry Pi: asked with ~HS
    # and sent the label over USB/IP as on USB
    from app.labeldesigner.drivers.zpl import protocol as zpl
    from tests.printing.test_zpl import DATAMAX_HS
    device = SharedDevice(product=0x106E, device_id='MFG:Zebra Technologies;CMD:ZPL;MDL:GK420t;CLS:PRINTER;')
    host = FakeHost(device)
    try:
        received = []

        def answer():
            while data := device.printer.recv(65536):
                if data == zpl.HOST_STATUS:
                    device.printer.sendall(DATAMAX_HS)
                else:
                    received.append(data)
        threading.Thread(target=answer, daemon=True).start()
        client = make_client(tmp_path)
        client.application.config.update(PRINTER_PRINTER=host.address(), PRINTER_MODEL='Zebra/ZPL')
        shown = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
        assert (shown['model'], shown['errors']) == ('Zebra/ZPL', [])
        response = client.post('/labeldesigner/api/print', data={'label_size': 'zpl50x30', 'print_type': 'text', 'text': TEXT})
        assert outcome(client, response) == ('printed', '')
        deadline = time.monotonic() + 5
        while b'^XZ' not in b''.join(received) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert b''.join(received).startswith(b'^XA')
    finally:
        host.close()


class FakeQL810W(FakeQL):
    """A FakeQL whose status names a QL-810W, which tells how long it stays
    on unused as it was told last."""

    held = 2

    def _answer(self):
        # Each request answered once, as it is in all received: writes may come merged or split
        statuses = asks = 0
        while True:
            try:
                data = self._printer.recv(65536)
                if not data:
                    return
                self.received += data
                for told in re.finditer(rb'\x1biUA\x00\x00(.)', self.received, re.S):
                    self.held = told[1][0]
                while statuses < self.received.count(b'\x1biS'):
                    statuses += 1
                    self._printer.sendall(self._status(REPLY))
                while asks < self.received.count(b'\x1biUA\x01\x00'):
                    asks += 1
                    self._printer.sendall(self._status(0xF0, self.held))
            except OSError:
                return

    @staticmethod
    def _status(kind, held=0):
        message = bytearray(status(kind))
        message[4], message[30] = 0x39, held
        return bytes(message)


def test_switch_off_is_told_to_a_shared_printer():
    # e.g. a QL-810W with its Wi-Fi off on a USB/IP host: its status first, then the setting, asked back
    shared = FakeHost(SharedDevice(product=0x209C, device_id='MFG:Brother;CMD:PT-CBP;MDL:QL-810W;CLS:PRINTER;'))
    sent = (b'\x1biS\x1b@\x1bia\x01\x1biUA\x00\x00\x01\x1biUA\x02\x00\x00\x1b~S\x1bia\xff'
            b'\x1b@\x1bia\x01\x1biUA\x01\x00\x1bia\xff')
    try:
        ql = FakeQL810W(shared.devices[0])
        assert printer.switch_off(shared.address(), 'QL-810W', '10') == ''
        deadline = time.monotonic() + 2
        while ql.received != sent and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (ql.received, ql.held) == (sent, 1)
    finally:
        shared.close()
