"""The connections several drivers share: a serial port against a pseudo
terminal, the serial interface of a USB printer against a fake PyUSB, a
printer on classic Bluetooth over a socket pair, Bluetooth LE against a fake
printer, and the search on classic Bluetooth."""
import contextlib
import errno
import os
import socket
import struct
import sys
import termios
import threading
import time
import types
from dataclasses import replace

import pytest
from PIL import Image

from app.labeldesigner import bluetooth, drivers, printer, printer_settings, refusals
from app.labeldesigner.bluetooth import classic_adapters
from app.labeldesigner.drivers import backends, devices, niimbot, transports
from app.labeldesigner.drivers.base import Driver
from app.labeldesigner.drivers.brother import commands as brother_commands, models as brother_models, raster as brother_raster, usb as brother_usb
from tests.helpers import EXAMPLE_FORMDATA, closed, closing_soon, connecting_meanwhile, make_client, outcome, search_ended
from tests.printing.test_bluetooth import ON, Management, event, found
from tests.printing.test_niimbot import FakePrinter, Rfcomm, RfcommSocket
from tests.printing.test_niimbot_ble import NIIMBOT, LePrinter
from tests.printing.test_printer import _status_packet
from tests.printing.test_usb_backends import Endpoint, USBError, USBTimeoutError

MAC = '00:00:5E:00:53:01'
DEVICE = f'bt://{MAC}'
STATUS = '/labeldesigner/api/printer_status'


def search_began(fake) -> bool:
    """Whether a search began on the management channel fake, so that the
    waits of a search are told apart from those for the adapters to tell
    what they are."""
    return any(op == 0x0023 for op, _, _ in fake.sent)


@pytest.fixture
def pty():
    """A pseudo terminal: the serial port's end, by its path, and the printer's end."""
    printer_end, port = os.openpty()
    yield f'serial://{os.ttyname(port)}', printer_end
    os.close(printer_end)
    os.close(port)


def test_serial_port_is_raw_at_115200_baud_8n1(pty):
    device, _ = pty
    link = transports.SerialLink(device)
    try:
        iflag, oflag, cflag, lflag, ispeed, ospeed, cc = termios.tcgetattr(link.fd)
        assert (ispeed, ospeed) == (termios.B115200, termios.B115200)
        assert cflag & termios.CSIZE == termios.CS8 and not cflag & (termios.PARENB | termios.CSTOPB | termios.CRTSCTS)
        assert cflag & termios.CLOCAL and cflag & termios.CREAD
        assert not lflag & (termios.ICANON | termios.ECHO | termios.ISIG) and not oflag & termios.OPOST
        assert not iflag & (termios.IXON | termios.IXOFF | termios.ICRNL)
    finally:
        link.close()


def test_serial_port_set_up_otherwise_before_is_set_back_to_8n1(pty):
    # e.g. by another program: two stop bits and flow control
    device, _ = pty
    fd = os.open(device.removeprefix('serial://'), os.O_RDWR | os.O_NOCTTY)
    try:
        mode = termios.tcgetattr(fd)
        mode[0] |= termios.IXOFF | termios.IXANY
        mode[2] |= termios.CSTOPB | termios.CRTSCTS
        termios.tcsetattr(fd, termios.TCSANOW, mode)
        before = termios.tcgetattr(fd)
        assert before[0] & termios.IXOFF and before[0] & termios.IXANY and before[2] & termios.CSTOPB and before[2] & termios.CRTSCTS
    finally:
        os.close(fd)
    link = transports.SerialLink(device)
    try:
        iflag, _, cflag = termios.tcgetattr(link.fd)[:3]
        assert not cflag & (termios.CSTOPB | termios.CRTSCTS) and not iflag & (termios.IXOFF | termios.IXANY)
    finally:
        link.close()


def test_serial_port_sends_and_receives_bytes_as_they_are(pty):
    device, printer_end = pty
    link = transports.SerialLink(device)
    try:
        # Line ends and control characters stay what they are
        link.sendall(b'\x55\x55\r\n\x03\x11\xaa\xaa')
        assert os.read(printer_end, 64) == b'\x55\x55\r\n\x03\x11\xaa\xaa'
        os.write(printer_end, b'\x55\x55\x03\x11\x13\r\n')
        link.settimeout(1)
        assert link.recv(64) == b'\x55\x55\x03\x11\x13\r\n'
    finally:
        link.close()


def test_serial_port_that_does_not_answer_times_out(pty):
    device, _ = pty
    link = transports.SerialLink(device)
    try:
        link.settimeout(0.05)
        started = time.monotonic()
        with pytest.raises(socket.timeout):
            link.recv(64)
        assert time.monotonic() - started < 1
    finally:
        link.close()


def test_serial_port_writes_within_the_timeout_given_with_the_write(pty, monkeypatch):
    # The printer end reads nothing, the port takes no more once its buffer is full. A status query
    # is written within its own short wait, a large label within a long one
    monkeypatch.setattr(transports.SerialLink, 'write_timeout', 0.05)
    device, _ = pty
    link = transports.SerialLink(device)
    try:
        for given, least, most in ((0.5, 0.45, 2), (None, 0.0, 0.4)):
            # The timeout of the reads is none of them
            link.settimeout(5)
            started = time.monotonic()
            with pytest.raises(socket.timeout):
                link.sendall(bytes(1 << 20), given)
            assert least <= time.monotonic() - started < most
    finally:
        link.close()


@contextlib.contextmanager
def _hung_up():
    """A serial port whose other end closed, as a pty when socat exits."""
    printer_end, port = os.openpty()
    link = transports.SerialLink(f'serial://{os.ttyname(port)}')
    os.close(printer_end)
    os.close(port)
    try:
        yield link
    finally:
        link.close()


def test_serial_port_tells_what_it_holds_unsent(pty):
    device, _ = pty
    link = transports.SerialLink(device)
    try:
        assert link.queued() == 0
    finally:
        link.close()


def test_serial_port_that_hung_up_tells_so_where_it_is_asked_or_written_to():
    with _hung_up() as link:
        with pytest.raises(transports.HungUp) as raised:
            link.queued()
        assert raised.value.errno == errno.ECONNRESET
        with pytest.raises(transports.HungUp):
            link.sendall(b'job', 0.5)


def test_serial_port_read_that_fails_as_it_hangs_up_is_its_end(pty, monkeypatch):
    # Until the hang-up is through, a read fails with EIO, after it ends empty
    device, printer_end = pty
    link = transports.SerialLink(device)
    try:
        os.write(printer_end, b'x')
        read = os.read

        def hanging_up(fd, size):
            if fd == link.fd:
                raise OSError(errno.EIO, 'Input/output error')
            return read(fd, size)
        monkeypatch.setattr(transports.os, 'read', hanging_up)
        link.settimeout(1)
        assert link.recv(64) == b''
    finally:
        link.close()


def test_serial_port_drops_what_it_holds_unsent(pty, monkeypatch, caplog):
    device, _ = pty
    link = transports.SerialLink(device)
    try:
        flushed, flush = [], termios.tcflush
        monkeypatch.setattr(termios, 'tcflush', lambda fd, queue: flushed.append(queue) or flush(fd, queue))
        link.flush()
        assert flushed == [termios.TCOFLUSH] and caplog.text == ''

        def refused(fd, queue):
            raise termios.error(errno.EINVAL, 'Invalid argument')
        monkeypatch.setattr(termios, 'tcflush', refused)
        link.flush()
        assert f'The queue of {device} was not flushed: Invalid argument' in caplog.text
    finally:
        link.close()


def test_serial_port_that_hung_up_has_nothing_to_drop(caplog):
    with _hung_up() as link:
        link.flush()
    assert caplog.text == ''


def test_printer_through_usblp_is_written_to_within_the_timeout_given(tmp_path):
    # A FIFO nobody reads in place of /dev/usb/lp0: it takes no more once its buffer is full
    path = tmp_path / 'lp0'
    os.mkfifo(path)
    printer_ = backends.KernelPrinter(str(path))
    try:
        started = time.monotonic()
        with pytest.raises(socket.timeout):
            printer_.write(bytes(1 << 20), 0.2)
        assert time.monotonic() - started < 2
    finally:
        printer_.dispose()


def test_serial_port_turns_dtr_and_rts_on(pty, monkeypatch):
    import fcntl
    asked, ioctl = [], fcntl.ioctl

    def recorded(fd, request, arg=0):
        asked.append((request, arg))
        return ioctl(fd, request, arg)
    monkeypatch.setattr(fcntl, 'ioctl', recorded)
    # A pseudo terminal has no such lines, it is used all the same
    link = transports.SerialLink(pty[0])
    link.close()
    assert asked == [(termios.TIOCMBIS, struct.pack('i', termios.TIOCM_DTR | termios.TIOCM_RTS))]


def test_serial_port_that_is_not_there():
    with pytest.raises(FileNotFoundError):
        transports.SerialLink('serial:///dev/no-such-ttyACM')


class SerialDevice:
    """A printer that is a serial port on USB: a communications interface and
    a data interface with its endpoints, numbered 0 and 1 unless numbers says
    otherwise. Drivers of the kernel hold the interfaces of bound."""

    def __init__(self, product, reads=(), vendor=0x3513, refuses_setup=False, numbers=(0, 1), bound=(0, 1)):
        self.idVendor, self.idProduct, self.bDeviceClass, self.iSerialNumber = vendor, product, 0xef, 3
        self.control = types.SimpleNamespace(bInterfaceClass=0x02, bInterfaceNumber=numbers[0], endpoints=[Endpoint(0x83)])
        self.data = types.SimpleNamespace(bInterfaceClass=0x0a, bInterfaceNumber=numbers[1],
                                          endpoints=[Endpoint(0x81, reads), Endpoint(0x02)])
        self.refuses_setup, self.calls, self.requests, self.bound = refuses_setup, [], [], set(bound)

    def __iter__(self):
        return iter([self])

    def interfaces(self):
        return [self.control, self.data]

    def is_kernel_driver_active(self, interface):
        return interface in self.bound

    def detach_kernel_driver(self, interface):
        self.bound.discard(interface)
        self.calls.append(('detach', interface))

    def attach_kernel_driver(self, interface):
        self.bound.add(interface)
        self.calls.append(('attach', interface))

    def set_configuration(self):
        self.calls.append('configure')

    def get_active_configuration(self):
        return self

    def ctrl_transfer(self, request_type, request, value, index, data, timeout):
        if self.refuses_setup:
            raise USBError('Pipe error')
        self.requests.append((request_type, request, value, index, data))


@pytest.fixture
def pyusb(monkeypatch):
    """A fake PyUSB with the devices of its list, found by the classes of
    their interfaces."""
    found_devices = []
    libusb = object()

    def find(find_all, backend, custom_match=None, idVendor=None):
        assert backend is libusb
        return [d for d in found_devices if idVendor in (None, d.idVendor) and (custom_match is None or custom_match(d))]
    usb = types.ModuleType('usb')
    usb.core = types.SimpleNamespace(find=find, USBError=USBError, USBTimeoutError=USBTimeoutError)

    def find_descriptor(parent, bInterfaceClass=None, custom_match=None):
        if bInterfaceClass is not None:
            return next((i for i in parent.interfaces() if i.bInterfaceClass == bInterfaceClass), None)
        return next((e for e in parent.endpoints if custom_match(e)), None)
    usb.util = types.SimpleNamespace(
        find_descriptor=find_descriptor, endpoint_direction=lambda address: address & 0x80,
        ENDPOINT_IN=0x80, ENDPOINT_OUT=0x00,
        dispose_resources=lambda device: device.calls.append('dispose'),
        get_string=lambda device, index: 'TEST0001')
    monkeypatch.setitem(sys.modules, 'usb', usb)
    monkeypatch.setitem(sys.modules, 'usb.core', usb.core)
    monkeypatch.setitem(sys.modules, 'usb.util', usb.util)
    monkeypatch.setattr(backends.UsbPrinter, 'read_timeout', 0.)
    monkeypatch.setattr(backends, '_libusb', lambda: libusb)
    return found_devices


def test_printer_a_driver_lists_is_reached_through_its_serial_interface(pyusb, monkeypatch):
    monkeypatch.setattr(niimbot.DRIVER, 'usb_serial_ids', ((0x3513, 0x0001),))
    device = SerialDevice(0x0001, reads=[None, b'\x55\x55'])
    pyusb.append(device)
    printer_ = backends.open_printer('usb://0x3513:0x0001')
    assert isinstance(printer_, backends.UsbSerialPrinter) and printer_.dev is device
    # Set to 115200 baud 8N1 with DTR and RTS on, as the kernel sets the port
    assert device.requests == [(0x21, 0x20, 0, 0, struct.pack('<IBBB', 115200, 0, 0, 8)), (0x21, 0x22, 0x03, 0, None)]
    printer_.write(b'job')
    assert device.data.endpoints[1].written == [(b'job', 15000)]
    # A read that times out is tried once more
    assert printer_.read() == b'\x55\x55'
    printer_.dispose()
    # The kernel's serial driver holds both interfaces
    assert device.calls == [('detach', 0), ('detach', 1), 'configure', 'dispose', ('attach', 0), ('attach', 1)]


def test_printer_on_usb_is_written_to_within_the_timeout_given_with_the_write(pyusb, monkeypatch):
    # A status query within its own short wait, a large label, e.g. one of a Phomemo M421, within a long one;
    # its own 15 s where none is given, whatever timeout its reads have
    monkeypatch.setattr(niimbot.DRIVER, 'usb_serial_ids', ((0x3513, 0x0001),))
    device = SerialDevice(0x0001)
    pyusb.append(device)
    link = transports.UsbLink('usb://0x3513:0x0001')
    try:
        link.settimeout(30)
        link.sendall(b'plain')
        link.sendall(b'label', 30)
        link.sendall(b'query', 0.5)
    finally:
        link.close()
    assert device.data.endpoints[1].written == [(b'plain', 15000), (b'label', 30000), (b'query', 500)]


def test_printer_on_usb_waits_at_least_1_ms_for_a_write(pyusb, monkeypatch):
    # PyUSB waits without end for a timeout of 0 ms
    monkeypatch.setattr(niimbot.DRIVER, 'usb_serial_ids', ((0x3513, 0x0001),))
    device = SerialDevice(0x0001)
    pyusb.append(device)
    link = transports.UsbLink('usb://0x3513:0x0001')
    try:
        link.sendall(b'query', 0.0004)
    finally:
        link.close()
    assert device.data.endpoints[1].written == [(b'query', 1)]


def test_serial_port_on_usb_next_to_other_interfaces(pyusb, monkeypatch):
    # Interface 0 of another function, e.g. a keyboard, is left to its driver
    monkeypatch.setattr(niimbot.DRIVER, 'usb_serial_ids', ((0x3513, 0x0001),))
    device = SerialDevice(0x0001, numbers=(1, 2), bound=(0, 1, 2))
    pyusb.append(device)
    printer_ = backends.open_printer('usb://0x3513:0x0001')
    assert device.requests[0][3] == 1
    printer_.dispose()
    assert device.calls == [('detach', 1), ('detach', 2), 'configure', 'dispose', ('attach', 1), ('attach', 2)]
    assert device.bound == {0, 1, 2}


def test_serial_port_on_usb_that_refuses_its_setup_is_used_as_it_is(pyusb, monkeypatch):
    monkeypatch.setattr(niimbot.DRIVER, 'usb_serial_ids', ((0x3513, 0x0001),))
    pyusb.append(SerialDevice(0x0001, reads=[b'ok'], refuses_setup=True))
    printer_ = backends.open_printer('usb://0x3513:0x0001')
    assert printer_.read() == b'ok'
    printer_.dispose()


def test_serial_port_on_usb_gives_back_the_interfaces_the_kernel_did_not_take_yet(pyusb, monkeypatch):
    # cdc_acm may take one back together with the other
    monkeypatch.setattr(niimbot.DRIVER, 'usb_serial_ids', ((0x3513, 0x0001),))
    device = SerialDevice(0x0001)
    attach = device.attach_kernel_driver

    def taken(interface):
        if interface == 0:
            raise USBError('Resource busy')
        attach(interface)
    device.attach_kernel_driver = taken
    pyusb.append(device)
    backends.open_printer('usb://0x3513:0x0001').dispose()
    assert device.calls[-1] == ('attach', 1)


class Unconfigured(SerialDevice):
    """A serial port on USB no configuration is set on yet, so no driver of
    the kernel holds it and its interfaces cannot be asked."""

    configured = False

    def is_kernel_driver_active(self, interface):
        if not self.configured:
            raise USBError('Entity not found')
        return super().is_kernel_driver_active(interface)

    def set_configuration(self):
        self.configured = True
        super().set_configuration()

    def get_active_configuration(self):
        if not self.configured:
            raise USBError('Entity not found')
        return self


def test_serial_port_on_usb_not_configured_yet_is_set_up(pyusb, monkeypatch):
    monkeypatch.setattr(niimbot.DRIVER, 'usb_serial_ids', ((0x3513, 0x0001),))
    device = Unconfigured(0x0001, reads=[b'ok'], bound=())
    pyusb.append(device)
    printer_ = backends.open_printer('usb://0x3513:0x0001')
    assert printer_.read() == b'ok'
    printer_.dispose()
    assert device.calls == ['configure', 'dispose']


def test_serial_port_on_usb_no_driver_lists_is_no_printer(pyusb):
    # As before: only devices with a printer interface are printed on
    assert not any(ids[0] == 0x1234 for driver in drivers.DRIVERS for ids in driver.usb_serial_ids)
    pyusb.append(SerialDevice(0x0001, vendor=0x1234))
    with pytest.raises(FileNotFoundError):
        backends.open_printer('usb://0x1234:0x0001')


def test_niimbot_without_a_printer_interface_is_reached_through_its_serial_interface(pyusb):
    # Any of its products: niimbluelib names none
    device = SerialDevice(0x0003, reads=[b'\x55\x55'])
    pyusb.append(device)
    printer_ = backends.open_printer('usb://0x3513:0x0003')
    assert isinstance(printer_, backends.UsbSerialPrinter) and printer_.read() == b'\x55\x55'
    printer_.dispose()


def _with_printer_interface(device):
    """The device with a printer interface in place of its serial one, as a B1."""
    device.data = types.SimpleNamespace(bInterfaceClass=7, bInterfaceNumber=0, endpoints=[Endpoint(0x81), Endpoint(0x02)])
    device.control = types.SimpleNamespace(bInterfaceClass=0xff, bInterfaceNumber=1, endpoints=[])
    return device


def test_niimbot_with_a_printer_interface_is_reached_through_it(pyusb):
    pyusb.append(_with_printer_interface(SerialDevice(0x0002)))
    printer_ = backends.open_printer('usb://0x3513:0x0002')
    assert type(printer_) is backends.UsbPrinter
    printer_.dispose()


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    """Linux's list of USB devices and its device files, empty."""
    monkeypatch.setattr(backends, 'USB_DEVICES', str(tmp_path / 'sys'))
    monkeypatch.setattr(backends, 'DEV', str(tmp_path / 'dev'))
    (tmp_path / 'dev').mkdir()
    return tmp_path


def _on_bus(device):
    """The device at bus 1, port 4, its serial port ttyACM0 to Linux."""
    device.bus, device.port_numbers = 1, [4]
    return device


def test_serial_port_on_usb_is_reached_through_the_kernels_tty(pyusb, sysfs, pty):
    # Another program on the port is not cut off from it
    port, printer_end = pty
    device = _on_bus(SerialDevice(0x0003))
    pyusb.append(device)
    (sysfs / 'sys' / '1-4:1.0' / 'tty' / 'ttyACM0').mkdir(parents=True)
    os.symlink(port.removeprefix('serial://'), sysfs / 'dev' / 'ttyACM0')
    link = transports.usb_link('usb://0x3513:0x0003')
    try:
        assert isinstance(link, transports.SerialLink)
        link.sendall(b'\x55\x55')
        assert os.read(printer_end, 16) == b'\x55\x55'
    finally:
        link.close()
    assert device.calls == [] and device.bound == {0, 1}


def test_serial_port_on_usb_without_its_tty_is_taken_from_the_kernel(pyusb, sysfs):
    # e.g. in a container given /dev/bus/usb only
    device = _on_bus(SerialDevice(0x0003))
    pyusb.append(device)
    (sysfs / 'sys' / '1-4:1.0' / 'tty' / 'ttyACM0').mkdir(parents=True)
    link = transports.usb_link('usb://0x3513:0x0003')
    assert isinstance(link, transports.UsbLink) and isinstance(link.printer, backends.UsbSerialPrinter)
    link.close()
    assert device.calls[:2] == [('detach', 0), ('detach', 1)]


def test_printer_on_its_printer_interface_has_no_tty(pyusb, sysfs):
    pyusb.append(_on_bus(_with_printer_interface(SerialDevice(0x0002))))
    assert backends.serial_tty('usb://0x3513:0x0002') is None and not backends.is_serial_port('usb://0x3513:0x0002')


def test_niimbot_that_is_a_serial_port_on_usb_is_found(pyusb, monkeypatch):
    monkeypatch.setattr(backends, '_shared_bus_ids', set)
    # The kernel's serial driver holds it, it is taken from it to print
    pyusb.extend([SerialDevice(0x0003), SerialDevice(0x0001, vendor=0x1234), _with_printer_interface(SerialDevice(0x0002, bound=()))])
    found, _, _ = backends.found_printers(backends.listing())
    assert sorted(found) == [('usb://0x3513:0x0002/TEST0001', ''), ('usb://0x3513:0x0003/TEST0001', '')]


class Peer:
    """One end of a socket pair in place of an RFCOMM socket."""

    def __init__(self, end):
        self.end, self.made, self.addresses, self.bound = end, [], [], []

    def __call__(self, family, kind, proto):
        self.made.append((family, kind, proto))
        return self

    def bind(self, address):
        self.bound.append(address)

    def connect(self, address):
        self.addresses.append(address)

    def __getattr__(self, name):
        return getattr(self.end, name)


@pytest.fixture
def rfcomm(monkeypatch):
    """The printer's end of a socket pair, and the end of the label designer
    as the socket it connects."""
    ours, theirs = socket.socketpair()
    peer = Peer(ours)
    monkeypatch.setattr(transports.socket, 'socket', peer)
    yield peer, theirs
    ours.close()
    theirs.close()


def test_printer_on_classic_bluetooth_takes_a_stream_of_bytes(rfcomm):
    peer, theirs = rfcomm
    printer_ = backends.open_printer(DEVICE)
    assert isinstance(printer_, transports.RfcommPrinter)
    assert peer.made == [(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)]
    assert peer.addresses == [(MAC, 1)]
    printer_.write(b'\x1b@job')
    assert theirs.recv(64) == b'\x1b@job'
    # Nothing to read is told at once, an answer as it came
    started = time.monotonic()
    assert printer_.read(32) == b''
    assert time.monotonic() - started < 0.5
    theirs.sendall(b'status')
    deadline = time.monotonic() + 2
    while not (answer := printer_.read(32)) and time.monotonic() < deadline:
        pass
    assert answer == b'status'
    # Given back, the connection stays open for the next one
    printer_.dispose()
    assert backends.open_printer(DEVICE).s is printer_.s and peer.addresses == [(MAC, 1)]


@pytest.fixture
def links(monkeypatch):
    """Printers on classic Bluetooth, each connection a socket pair."""
    peer = Rfcomm()
    monkeypatch.setattr(transports, 'socket', peer)
    yield peer
    for link in list(transports._kept.values()):
        link.close()
    for end in peer.ends:
        end.close()


def test_kept_rfcomm_link_is_closed_unused_only(links, monkeypatch):
    monkeypatch.setattr(transports, 'KEEP_UNUSED', 0.1)
    monkeypatch.setattr(transports, 'REOPEN_WAIT', 0)
    link = transports.kept_rfcomm(DEVICE, 1)
    transports.release(DEVICE, link)
    # Taken again before its time is up, also by another spelling
    assert transports.kept_rfcomm(f'bt://{MAC.lower()}/1', 1) is link
    time.sleep(0.2)
    with transports._kept_lock:
        assert links.closed == 0 and link.timer is not None
    transports.release(DEVICE, link)
    deadline = time.monotonic() + 2
    while not links.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert links.closed == 1 and transports._kept == {}
    assert transports.kept_rfcomm(DEVICE, 1) is not link and len(links.addresses) == 2


def test_rfcomm_link_is_closed_soon_after_its_use_where_the_printer_saves_energy(links, monkeypatch):
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    monkeypatch.setattr(transports, 'KEEP_SAVING', 0.1)
    # e.g. a print asks the printer, then sends its job
    for _ in range(2):
        backends.open_printer(DEVICE).dispose()
    assert (len(links.addresses), links.closed) == (1, 0)
    deadline = time.monotonic() + 2
    while not links.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert links.closed == 1 and transports._kept == {}


def test_kept_link_is_closed_soon_after_its_next_use_once_the_printer_saves_energy(links, monkeypatch):
    monkeypatch.setattr(transports, 'KEEP_SAVING', 0.05)
    link = transports.kept_rfcomm(DEVICE, 1)
    transports.release(DEVICE, link)
    # Switched on while the link is kept unused for KEEP_UNUSED
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    assert transports.kept_rfcomm(DEVICE, 1) is link
    transports.release(DEVICE, link)
    assert closed(links, 1) and transports._kept == {}


def test_kept_link_unused_longer_than_its_printer_now_keeps_one_is_closed_at_once(links, monkeypatch):
    # Save energy switched on after it sat unused for more than KEEP_SAVING
    monkeypatch.setattr(transports, 'KEEP_SAVING', 1)
    link = transports.kept_rfcomm(DEVICE, 1)
    transports.release(DEVICE, link)
    link.used -= 2
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    transports.saving_changed()
    deadline = time.monotonic() + 0.5
    while not links.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert links.closed == 1 and transports._kept == {}


def test_timer_replaced_by_a_sooner_one_does_not_close_the_link(links, monkeypatch):
    link = transports.kept_rfcomm(DEVICE, 1)
    transports.release(DEVICE, link)
    replaced = link.timer
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    assert transports.kept_rfcomm(DEVICE, 1) is link
    transports.release(DEVICE, link)
    # e.g. it fired as the link was released
    monkeypatch.setattr(transports, 'KEEP_SAVING', 0)
    replaced.function(*replaced.args)
    assert link.timer is not None and links.closed == 0
    link.timer.cancel()


@pytest.mark.parametrize('saving', [False, True])
def test_printer_is_connected_again_once_the_kernel_closed_its_last_connection(links, monkeypatch, saving):
    # It refuses a new one meanwhile, e.g. a print right after the one kept closed
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)} if saving else ()))
    keep = 'KEEP_SAVING' if saving else 'KEEP_UNUSED'
    monkeypatch.setattr(transports, keep, 0.05)
    monkeypatch.setattr(transports, 'REOPEN_WAIT', 0.5)
    links.closing = 0.4
    link = transports.kept_rfcomm(DEVICE, 1)
    transports.release(DEVICE, link)
    deadline = time.monotonic() + 2
    while not links.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    closed = time.monotonic()
    again = transports.kept_rfcomm(DEVICE, 1)
    assert again is not link and (len(links.addresses), links.refused) == (2, 0)
    assert time.monotonic() - closed >= 0.3


def test_rfcomm_link_the_printer_closed_is_opened_again(links):
    link = transports.kept_rfcomm(DEVICE, 1)
    links.ends[0].close()
    link.settimeout(1)
    assert link.recv(64) == b'' and link.broken
    transports.release(DEVICE, link)
    assert links.closed == 1 and transports._kept == {}
    again = transports.kept_rfcomm(DEVICE, 1)
    assert again is not link and len(links.addresses) == 2


def test_kept_rfcomm_link_the_printer_closed_meanwhile_is_opened_again(links):
    # e.g. switched off and on, found before it is handed out
    link = transports.kept_rfcomm(DEVICE, 1)
    transports.release(DEVICE, link)
    links.ends[0].close()
    again = transports.kept_rfcomm(DEVICE, 1)
    assert again is not link and (len(links.addresses), links.closed) == (2, 1)
    # Not one kept before, see RfcommLink.used
    assert again.used == 0.0 and link.used > 0


def test_what_a_kept_rfcomm_link_received_unread_is_dropped(links):
    link = transports.kept_rfcomm(DEVICE, 1)
    transports.release(DEVICE, link)
    # A late answer, e.g. to a question that timed out
    links.ends[0].sendall(b'late' * 2000)
    time.sleep(0.05)
    assert transports.kept_rfcomm(DEVICE, 1) is link and not link.broken
    links.ends[0].sendall(b'answer')
    link.settimeout(1)
    assert link.recv(64) == b'answer'


def dropped_unnoticed(link, code=errno.ENOTCONN):
    """A kept link whose sends find it dropped, as the kernel tells only then."""
    def send(data):
        raise OSError(code, os.strerror(code))
    link.s.send = link.s.sendall = send


def test_job_on_a_kept_rfcomm_link_that_dropped_unnoticed_is_sent_once_it_is_opened_again(links):
    transports.release(DEVICE, transports.kept_rfcomm(DEVICE, 1))
    link = transports._kept[devices.lock_key(DEVICE)]
    dropped_unnoticed(link)
    link.settimeout(1)
    with transports.sending():
        assert transports.kept_rfcomm(DEVICE, 1) is link
        link.sendall(b'\x1b@job')
    assert links.ends[-1].recv(64) == b'\x1b@job' and len(links.addresses) == 2
    assert link.s.gettimeout() == 1 and not link.broken


@pytest.mark.parametrize('job, first, code', [(False, True, errno.ENOTCONN), (True, False, errno.ENOTCONN), (True, True, errno.EIO)])
def test_kept_rfcomm_link_is_opened_again_only_where_the_first_send_of_a_job_finds_it_dropped(links, job, first, code):
    # A status query tells so, see devices.DROPPED; after the first send a job may have gone out in part
    transports.release(DEVICE, transports.kept_rfcomm(DEVICE, 1))
    with transports.sending() if job else contextlib.nullcontext():
        link = transports.kept_rfcomm(DEVICE, 1)
        if not first:
            link.sendall(b'\x1b@')
        dropped_unnoticed(link, code)
        with pytest.raises(OSError) as raised:
            link.sendall(b'job')
    assert raised.value.errno == code and link.broken and len(links.addresses) == 1


@pytest.mark.parametrize('op', ['recv', 'sendall'])
@pytest.mark.parametrize('error, broken', [
    (TimeoutError(errno.ETIMEDOUT, 'Connection timed out'), True), (socket.timeout('timed out'), False)])
def test_kept_rfcomm_link_the_kernel_timed_out_is_broken(links, op, error, broken):
    # The link supervision timed out, unlike a socket that waited in vain
    link = transports.kept_rfcomm(DEVICE, 1)

    def fail(data):
        raise error
    setattr(link.s, op, fail)
    with pytest.raises(TimeoutError):
        if op == 'recv':
            link.recv(64)
        else:
            link.sendall(b'job')
    assert link.broken == broken


@pytest.mark.parametrize('answered, reused, dropped', [(False, True, True), (True, True, False), (False, False, False)])
def test_job_tells_a_kept_link_handed_out_again_that_dropped_before_the_printer_answered(links, answered, reused, dropped):
    if reused:
        transports.release(DEVICE, transports.kept_rfcomm(DEVICE, 1))
    with transports.sending() as job:
        link = transports.kept_rfcomm(DEVICE, 1)
        link.sendall(b'\x1biS')
        if answered:
            links.ends[-1].sendall(b'answer')
            assert link.recv(64) == b'answer'
        dropped_unnoticed(link)
        with pytest.raises(OSError):
            link.sendall(b'job')
    assert job.dropped() == dropped


@pytest.mark.parametrize('answered', [True, False])
def test_job_tells_an_answer_on_a_connection_opened_after_the_kept_one_dropped(links, answered):
    # A driver that connects again itself after the kept link dropped
    transports.release(DEVICE, transports.kept_rfcomm(DEVICE, 1))
    with transports.sending() as job:
        link = transports.kept_rfcomm(DEVICE, 1)
        link.sendall(b'\x1biS')
        dropped_unnoticed(link)
        with pytest.raises(OSError):
            link.sendall(b'job')
        again = transports.kept_rfcomm(DEVICE, 1)
        assert again is not link and len(links.addresses) == 2
        again.sendall(b'\x1biS')
        if answered:
            links.ends[-1].sendall(b'answer')
            assert again.recv(64) == b'answer'
        dropped_unnoticed(again)
        with pytest.raises(OSError):
            again.sendall(b'job')
    # The printer may have printed what came after its answer
    assert job.dropped() is not answered


@pytest.mark.parametrize('opened', [True, False])
def test_job_keeps_an_answer_on_a_connection_handed_out_again_for_it(links, opened):
    # The printer may have printed what came after its answer, also where the
    # connection then drops on its next handout
    transports.release(DEVICE, transports.kept_rfcomm(DEVICE, 1))
    with transports.sending() as job:
        link = transports.kept_rfcomm(DEVICE, 1)
        if opened:
            # One the driver connects again itself after the kept one dropped
            link.sendall(b'\x1biS')
            dropped_unnoticed(link)
            with pytest.raises(OSError):
                link.sendall(b'job')
            link = transports.kept_rfcomm(DEVICE, 1)
        link.sendall(b'\x1biS')
        links.ends[-1].sendall(b'answer')
        assert link.recv(64) == b'answer'
        transports.release(DEVICE, link)
        assert transports.kept_rfcomm(DEVICE, 1) is link
        link.sendall(b'\x1biS')
        dropped_unnoticed(link)
        with pytest.raises(OSError):
            link.sendall(b'job')
    assert len(links.addresses) == 1 + opened and not job.dropped()


class Answering(type(drivers.BROTHER)):
    """A driver whose printers answer first, its first job sent on a kept
    connection that drops before an answer came, which tells message."""

    def __init__(self, message):
        self.message, self.sends = message, 0

    def send(self, queue, job):
        self.sends += 1
        link = transports.kept_rfcomm(DEVICE, 1)
        if self.sends == 1:
            link.sendall(b'\x1biS')
            dropped_unnoticed(link)
            with contextlib.suppress(OSError):
                link.sendall(b'job')
        transports.release(DEVICE, link)
        return self.message


@pytest.mark.parametrize('message, sends', [('The printer cannot be reached', 2), ('', 1)])
def test_job_is_sent_again_only_where_it_failed(links, message, sends):
    # One the driver tells printed is never sent a second time
    transports.release(DEVICE, transports.kept_rfcomm(DEVICE, 1))
    queue = printer.PrinterQueue('QL-820NWB', DEVICE, '62', resolved=True)
    queue.driver = Answering(message)
    assert queue._send(types.SimpleNamespace(page_lengths=[10.0]), 1, (False, False, False)) == message
    assert queue.driver.sends == sends


def test_brother_job_asks_the_status_before_it_prints():
    # So that one that dropped before an answer came is sent again
    assert drivers.BROTHER.answers_first and not drivers.PUQU.answers_first
    raster = brother_commands.Raster('QL-820NWB')
    brother_raster.convert(raster, [Image.new('1', (696, 100), 1)] * 2, '62')
    assert raster.data.index(b'\x1biS') < raster.data.index(b'\x1biz') < raster.data.index(b'\x0c')


def test_printer_on_classic_bluetooth_on_the_channel_it_names(rfcomm):
    peer, _ = rfcomm
    backends.open_printer(f'bt://{MAC.lower()}/3').dispose()
    assert peer.addresses == [(MAC, 3)]


class Off:
    """A printer on classic Bluetooth that is switched off, in place of the
    RFCOMM socket: paging it fails, with error from the kernel."""

    def __init__(self):
        self.tries, self.closed, self.error, self.bound = 0, 0, errno.EHOSTDOWN, []

    def __call__(self, *args):
        return self

    def settimeout(self, timeout):
        pass

    def bind(self, address):
        self.bound.append(address)

    def connect(self, address):
        self.tries += 1
        if isinstance(self.error, OSError):
            raise self.error
        raise OSError(self.error, os.strerror(self.error))

    def close(self):
        self.closed += 1


@pytest.fixture
def off(monkeypatch):
    printer_ = Off()
    monkeypatch.setattr(transports.socket, 'socket', printer_)
    monkeypatch.setattr(devices, '_unanswered', {})
    return printer_


def test_printer_on_classic_bluetooth_that_is_off(off):
    with pytest.raises(OSError) as raised:
        backends.open_printer(DEVICE)
    assert raised.value.errno == errno.EHOSTDOWN and off.closed == 1
    assert not isinstance(raised.value, backends.NotPaired)
    assert devices.unanswered(raised.value) == 'The printer cannot be reached'


# Adapters on classic Bluetooth: the far one, e.g. on USB/IP in another room,
# is the one the kernel lists first; one with Bluetooth LE only
FAR, NEAR, LE_ONLY = '00:00:5E:00:53:F1', '00:00:5E:00:53:F2', '00:00:5E:00:53:F3'


class ThroughAdapters:
    """A printer on classic Bluetooth in place of socket.socket: told[adapter]
    is what paging through it tells, 0 where it reaches it; listed as
    bluetooth.classic_adapters() reads them, kernel as the kernel has them."""

    def __init__(self, told):
        self.told, self.listed, self.kernel, self.paged = told, [FAR, NEAR], [FAR, NEAR], []

    def __call__(self, *args):
        return Through(self)


class Through:
    def __init__(self, fake):
        self.fake, self.adapter = fake, None

    def settimeout(self, timeout):
        pass

    def bind(self, address):
        self.adapter = address[0]

    def connect(self, address):
        adapter = (self.fake.kernel or [None])[0] if self.adapter == socket.BDADDR_ANY else self.adapter
        self.fake.paged.append(adapter)
        error = self.fake.told.get(adapter, 0) if adapter in self.fake.kernel else errno.EHOSTUNREACH
        if isinstance(error, OSError):
            raise error
        if error:
            raise OSError(error, os.strerror(error))

    def close(self):
        pass


@pytest.fixture
def through(monkeypatch):
    def install(**told):
        fake = ThroughAdapters({{'far': FAR, 'near': NEAR}[name]: error for name, error in told.items()})
        monkeypatch.setattr(transports.socket, 'socket', fake)
        # Giving way or not, see the tests of connect()
        monkeypatch.setattr(transports, 'connect', lambda s, address, classic=False: s.connect(address))
        monkeypatch.setattr(bluetooth, 'classic_adapters', lambda looked=0.0: list(fake.listed))
        monkeypatch.setattr(devices, '_unanswered', {})
        return fake
    return install


def paged_error(asked_again=False):
    """The error of connecting to the printer, None once it connected; asked
    again by the label designer that follows it, see devices.giving_way()."""
    try:
        with devices.giving_way(DEVICE) if asked_again else contextlib.nullcontext():
            transports.rfcomm(DEVICE, 1)
    except OSError as e:
        return e.errno
    return None


def test_printer_on_classic_bluetooth_no_search_heard_is_paged_through_each_adapter_until_one_reaches_it(through):
    # E.g. a Nelko P21 next to the computer, set up by its address
    fake = through(far=errno.EHOSTDOWN)
    assert paged_error() is None and fake.paged == [FAR, NEAR]
    # Then through the one that reached it
    assert paged_error() is None and fake.paged == [FAR, NEAR, NEAR]


def test_printer_on_classic_bluetooth_switched_off_is_paged_through_each_adapter_each_time(through):
    fake = through(far=errno.EHOSTDOWN, near=errno.EHOSTDOWN)
    assert [paged_error(asked_again=True), paged_error()] == [errno.EHOSTDOWN] * 2 and fake.paged == [FAR, NEAR] * 2
    # Switched on again
    fake.told[NEAR] = 0
    assert paged_error() is None and fake.paged[4:] == [FAR, NEAR]


@pytest.mark.parametrize('error', [TimeoutError('timed out'), errno.ETIMEDOUT, errno.EOPNOTSUPP, errno.ECONNRESET, errno.ECONNREFUSED])
def test_printer_on_classic_bluetooth_that_fails_otherwise_through_its_adapter_is_paged_through_another(through, monkeypatch, error):
    # E.g. at the edge of its range, or refused as not paired; the adapter is not gone
    fake = through(near=error)
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    read_again = []
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: read_again.append(True))
    assert paged_error() is None and fake.paged == [NEAR, FAR] and bluetooth.heard_by[MAC] == NEAR and read_again == []


def test_printer_on_classic_bluetooth_whose_link_its_adapter_ended_keeps_that_adapter(through, monkeypatch):
    # E.g. a failed security check: the printer was reached
    fake = through(near=errno.ECONNABORTED, far=errno.EHOSTDOWN)
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    monkeypatch.setitem(transports._paged_through, MAC, NEAR)
    assert paged_error() == errno.EHOSTDOWN and fake.paged == [NEAR, FAR]
    assert bluetooth.heard_by[MAC] == NEAR and transports._paged_through[MAC] == NEAR


def test_printer_on_classic_bluetooth_is_not_paged_through_an_adapter_switched_off_as_it_paged(adapters, monkeypatch):
    # The host ended its link: once read again, the adapter is no longer on
    fake, management = adapters
    management.controllers = (1, 2)
    fake.told[NEAR] = errno.ECONNABORTED
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    assert paged_error() == errno.EHOSTDOWN and fake.paged == [NEAR, FAR]
    management.controllers = (1,)
    assert paged_error() == errno.EHOSTDOWN and fake.paged[2:] == [FAR]


def test_printer_on_classic_bluetooth_that_timed_out_through_each_adapter_has_them_read_again(through, monkeypatch):
    fake = through(far=TimeoutError('timed out'), near=TimeoutError('timed out'))
    read_again = []
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: read_again.append(True))
    with pytest.raises(TimeoutError):
        transports.rfcomm(DEVICE, 1)
    assert fake.paged == [FAR, NEAR] and read_again == [True]


@pytest.mark.parametrize('error', [errno.EACCES, errno.ECONNREFUSED, errno.ECONNRESET])
def test_printer_on_classic_bluetooth_that_an_adapter_reached_keeps_the_adapters_read(through, monkeypatch, error):
    # Not paired, or refusing the connection
    fake = through(far=errno.EHOSTDOWN, near=error)
    read_again = []
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: read_again.append(True))
    assert paged_error() == error and fake.paged == [FAR, NEAR] and read_again == []


@pytest.mark.parametrize('listed, told', [([], errno.EHOSTUNREACH), ([FAR], errno.EHOSTDOWN)])
def test_printer_on_classic_bluetooth_no_adapter_reached_has_them_read_again_once(through, monkeypatch, listed, told):
    # E.g. none plugged in, or one switched on again meanwhile
    fake = through(far=errno.EHOSTDOWN)
    fake.listed, fake.kernel = listed, listed
    read_again = []
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: read_again.append(True))
    assert paged_error() == told and read_again == [True]
    # Not where one reached it
    fake.listed = fake.kernel = [NEAR]
    assert paged_error() is None and read_again == [True]


def test_printer_on_classic_bluetooth_is_paged_through_the_adapter_that_heard_it_first(through, monkeypatch):
    fake = through()
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    assert paged_error() is None and fake.paged == [NEAR]


def test_printer_on_classic_bluetooth_is_paged_through_the_adapter_that_last_reached_it_first(through, monkeypatch):
    fake = through()
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    assert paged_error() is None
    # Its Bluetooth LE heard best through the other one since
    bluetooth.heard_by[MAC] = FAR
    assert paged_error() is None and fake.paged == [NEAR, NEAR]


def test_printer_on_classic_bluetooth_is_not_paged_through_an_adapter_without_classic_bluetooth(through, monkeypatch):
    # One that heard it on Bluetooth LE only
    fake = through()
    monkeypatch.setitem(bluetooth.heard_by, MAC, LE_ONLY)
    assert paged_error() is None and fake.paged == [FAR]


def test_printer_on_classic_bluetooth_is_paged_through_any_adapter_where_they_cannot_be_read(through, monkeypatch):
    fake = through()
    fake.listed = []
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    assert paged_error() is None and fake.paged == [FAR]


def test_printer_on_classic_bluetooth_paired_through_another_adapter_is_paged_through_that_one(through, monkeypatch):
    # A pairing holds for one adapter only
    fake = through(near=errno.EACCES)
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    assert paged_error() is None and paged_error() is None and fake.paged == [NEAR, FAR, FAR]


def test_printer_on_classic_bluetooth_paired_through_no_adapter_is_told_so(through):
    fake = through(near=errno.EACCES, far=errno.EHOSTDOWN)
    with pytest.raises(backends.NotPaired):
        transports.rfcomm(DEVICE, 1)
    assert fake.paged == [FAR, NEAR]


class Adapters(Management):
    """The adapters FAR and NEAR, on as controllers says; those in late tell
    what they are too late."""

    def __init__(self):
        super().__init__(controllers=(1,), settings={1: ON | bluetooth.BR_EDR, 2: ON | bluetooth.BR_EDR})
        self.late = set()

    def send(self, data):
        op, index, _ = struct.unpack_from('<HHH', data)
        if op == 0x0004 and index in self.late:
            return len(data)
        return super().send(data)


@pytest.fixture
def adapters(through, monkeypatch):
    """The printer next to NEAR, the adapters as the management channel reads them."""
    fake, management = through(far=errno.EHOSTDOWN), Adapters()
    monkeypatch.setattr(bluetooth, 'classic_adapters', classic_adapters)
    monkeypatch.setattr(transports.socket, 'socket', lambda family, kind, proto: (management if proto == socket.BTPROTO_HCI else fake)(family, kind, proto))
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (r if management.incoming else [], [], []))
    monkeypatch.setattr(bluetooth, 'ADAPTERS_WAIT', 0.05)
    return fake, management


def test_printer_on_classic_bluetooth_is_paged_through_an_adapter_switched_on_since_a_connection_failed(adapters):
    fake, management = adapters
    assert paged_error() == errno.EHOSTDOWN and fake.paged == [FAR]
    management.controllers = (1, 2)
    assert paged_error() is None and fake.paged[1:] == [FAR, NEAR]


def test_printer_on_classic_bluetooth_is_paged_through_an_adapter_that_told_what_it_is_too_late_once_a_connection_failed(adapters):
    fake, management = adapters
    management.controllers, management.late = (1, 2), {2}
    assert paged_error() == errno.EHOSTDOWN and fake.paged == [FAR]
    management.late = set()
    assert paged_error() is None and fake.paged[1:] == [FAR, NEAR]


@pytest.mark.parametrize('first, told', [
    (TimeoutError('timed out'), errno.EHOSTDOWN), (errno.ETIMEDOUT, errno.EHOSTDOWN), (errno.EBUSY, errno.EHOSTDOWN),
    (errno.ENODEV, errno.EHOSTDOWN), (errno.ECONNABORTED, errno.EHOSTDOWN), (errno.ECONNREFUSED, errno.ECONNREFUSED),
    (errno.ECONNRESET, errno.ECONNRESET), (errno.EALREADY, errno.EHOSTDOWN)])
def test_printer_on_classic_bluetooth_is_told_switched_off_unless_it_answered_otherwise(through, monkeypatch, first, told):
    # EALREADY is paged again until CONNECT_WAIT
    monkeypatch.setattr(transports, 'CONNECT_WAIT', 0.05)
    monkeypatch.setattr(transports, 'ALREADY_WAIT', 0.01)
    fake = through(far=first, near=errno.EHOSTDOWN)
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: None)
    assert paged_error() == told and fake.paged[0] == FAR and fake.paged[-1] == NEAR and fake.paged.count(NEAR) == 1


@pytest.mark.parametrize('gone', [errno.EHOSTUNREACH, errno.ENETDOWN, errno.ENODEV, errno.EADDRNOTAVAIL])
def test_printer_on_classic_bluetooth_is_paged_through_another_adapter_once_its_own_is_gone(through, monkeypatch, gone):
    # E.g. unplugged, switched off or without classic Bluetooth since
    fake = through(near=gone)
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    read_again = []
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: read_again.append(True))
    assert paged_error() is None and fake.paged == [NEAR, FAR]
    assert MAC not in bluetooth.heard_by and read_again == [True] and transports._paged_through[MAC] == FAR


def test_printer_on_classic_bluetooth_whose_adapters_are_gone_cannot_be_reached(through):
    fake = through(far=errno.ENETDOWN, near=errno.EADDRNOTAVAIL)
    with pytest.raises(OSError) as raised:
        transports.rfcomm(DEVICE, 1)
    assert raised.value.errno == errno.EHOSTUNREACH and fake.paged == [FAR, NEAR]
    assert devices.unanswered(raised.value) == 'The printer cannot be reached'


def test_printer_on_classic_bluetooth_that_gave_way_is_not_paged_through_another_adapter(through, monkeypatch):
    fake = through(near=devices.GaveWay(errno.ECANCELED, 'gave way'))
    monkeypatch.setitem(bluetooth.heard_by, MAC, NEAR)
    with pytest.raises(devices.GaveWay):
        transports.rfcomm(DEVICE, 1)
    assert fake.paged == [NEAR] and bluetooth.heard_by[MAC] == NEAR


@pytest.mark.parametrize('error', [errno.EACCES, errno.EBADE])
def test_printer_on_classic_bluetooth_that_is_not_paired(off, error):
    # The kernel's errors of Authentication Failure and Pairing Not Allowed,
    # and of PIN or Key Missing
    off.error = error
    with pytest.raises(backends.NotPaired) as raised:
        backends.open_printer(DEVICE)
    assert raised.value.errno == error and off.closed == 1
    assert devices.unanswered(raised.value) == 'Pair the printer with this computer first'
    assert devices.not_sent(raised.value) in refusals.MESSAGES
    assert devices.not_sent(raised.value) == 'Could not send the label to the printer: Pair the printer with this computer first'


def test_printer_on_bluetooth_of_unknown_model_is_not_asked(tmp_path, off):
    # No driver of a printer on Bluetooth would be asked, Brother's commands
    # would go to whatever printer it is
    client = make_client(tmp_path)
    response = client.post('/labeldesigner/api/print', data=dict(EXAMPLE_FORMDATA, printer=DEVICE, model='Unknown'))
    assert (response.status_code, response.get_json()['message']) == (400, refusals.UNKNOWN_MODEL)
    assert off.tries == 0


@pytest.mark.parametrize('device', ['usbip://192.0.2.7/1-1', '/dev/usb/lp_brother'])
def test_printer_of_unknown_model_elsewhere_is_asked_for_its_model(tmp_path, monkeypatch, device):
    # On USB/IP or a port named by udev, the fallback driver may well be the
    # one of the printer: it is asked as before
    asked = []
    # Its device ID names no model, e.g. it did not answer
    monkeypatch.setattr(devices, 'usb_device_id', lambda device_: '')
    driver = drivers.resolve(device, 'Unknown')[0]

    def status(self, device_, model):
        asked.append(device_)
        raise OSError(errno.EHOSTUNREACH, 'No route to host')
    monkeypatch.setattr(type(driver), 'status', status)
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = device
    response = client.post('/labeldesigner/api/print', data=dict(EXAMPLE_FORMDATA, printer=device, model='Unknown'))
    assert response.get_json()['message'] != refusals.UNKNOWN_MODEL
    assert asked == [device]


@pytest.fixture
def brother_bluetooth(monkeypatch):
    """The QL-820NWB as a model with Bluetooth, which no row tells yet."""
    monkeypatch.setitem(brother_models.MODELS, 'QL-820NWB', replace(brother_models.MODELS['QL-820NWB'], bluetooth=True))


def test_brother_model_without_bluetooth_is_not_reached_on_bluetooth(tmp_path, off):
    # Told at once as before Bluetooth was taken, e.g. with the default model
    client = make_client(tmp_path, printer=DEVICE)
    for _ in range(2):
        assert client.get(STATUS).get_json()['printers'][0]['errors'] == ['The printer is switched off or not connected']
    response = client.post('/labeldesigner/api/print', data=dict(EXAMPLE_FORMDATA, label_size='62'))
    assert outcome(client, response) == ('failed', 'Could not send the label to the printer: The printer is switched off or not connected')
    assert off.tries == 0


def test_brother_model_with_bluetooth_is_reached_over_rfcomm(tmp_path, rfcomm, brother_bluetooth):
    peer, theirs = rfcomm
    told = bytearray(_status_packet(0x00))
    told[3], told[4] = 0x34, 0x41

    def answer():
        theirs.settimeout(5)
        if theirs.recv(64) == b'\x1b\x69\x53':
            theirs.sendall(bytes(told))
    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    state = client.get(STATUS).get_json()['printers'][0]
    thread.join(5)
    assert (state['errors'], state['model']) == ([], 'QL-820NWB') and peer.addresses == [(MAC, 1)]


def test_brother_printer_on_bluetooth_that_is_off_is_not_paged_again(tmp_path, off, brother_bluetooth):
    # Paging it takes the radio for seconds, as for the other printers on Bluetooth
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    for _ in range(2):
        assert client.get(STATUS).get_json()['printers'][0]['errors'] == ['The printer cannot be reached']
    assert off.tries == 1
    client.get(STATUS + '?look=1')
    assert off.tries == 2


def test_brother_printer_on_bluetooth_is_asked_again_once_it_printed(tmp_path, off, brother_bluetooth, monkeypatch):
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    client.get(STATUS)
    monkeypatch.setattr(brother_usb, 'send_job', lambda data, device, lengths, confirmed=True, page_ends=(): {'did_print': True, 'ready_for_next_job': True})
    response = client.post('/labeldesigner/api/print', data=dict(EXAMPLE_FORMDATA, label_size='62'))
    assert outcome(client, response) == ('printed', '')
    client.get(STATUS)
    assert off.tries == 2


def brother_answering(asked):
    """A QL-820NWB at its end of an RFCOMM connection, answering each status
    request, noted in asked."""
    told = bytearray(_status_packet(0x00))
    told[3], told[4] = 0x34, 0x41

    def serve(end):
        with end:
            while True:
                try:
                    data = end.recv(64)
                    if not data:
                        return
                    if data.endswith(b'\x1b\x69\x53'):
                        asked.append(data)
                        end.sendall(bytes(told))
                except OSError:
                    return
    return serve


@pytest.fixture
def brother_links(monkeypatch, brother_bluetooth):
    asked = []
    peer = Rfcomm(brother_answering(asked))
    peer.asked = asked
    monkeypatch.setattr(transports, 'socket', peer)
    yield peer
    for link in list(transports._kept.values()):
        link.close()


def test_brother_printer_on_bluetooth_keeps_its_connection(tmp_path, brother_links):
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    for _ in range(3):
        state = client.get(STATUS + '?printer=' + DEVICE).get_json()['printers'][0]
        assert state['errors'] == []
    assert (state['follow'], state['can_save_energy']) == (True, True)
    assert (brother_links.addresses, brother_links.closed, len(brother_links.asked)) == ([(MAC, 1)], 0, 3)


def test_brother_printer_on_bluetooth_is_asked_only_by_the_label_designer_following_it(tmp_path, brother_links):
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    client.get(STATUS)
    link = transports._kept[devices.lock_key(DEVICE)]
    used = link.used
    # The others tell its last state, the connection is not used
    for _ in range(2):
        assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    assert len(brother_links.asked) == 1 and link.used == used
    client.get(STATUS + '?printer=' + DEVICE)
    assert len(brother_links.asked) == 2 and link.used > used and len(brother_links.addresses) == 1


def test_brother_printer_on_bluetooth_is_let_go_once_the_label_designer_no_longer_follows_it(tmp_path, brother_links, monkeypatch):
    # e.g. none is in front: the status of all printers every 20 s keeps no connection open
    monkeypatch.setattr(transports, 'KEEP_UNUSED', 0.05)
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    client.get(STATUS + '?printer=' + DEVICE)
    deadline = time.monotonic() + 2
    while not brother_links.closed and time.monotonic() < deadline:
        client.get(STATUS)
        time.sleep(0.01)
    assert (brother_links.closed, len(brother_links.asked)) == (1, 1) and transports._kept == {}


def test_brother_printer_on_bluetooth_that_saves_energy_is_asked_only_when_looking_and_printing(tmp_path, brother_links, monkeypatch):
    closing_soon(monkeypatch)
    client = make_client(tmp_path, empty_repo=True, model='QL-820NWB', printer=DEVICE)
    assert client.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'}).status_code == 200
    state = client.get(STATUS).get_json()['printers'][0]
    assert (state['errors'], state['follow'], state['can_save_energy']) == ([], False, True)
    client.get(STATUS)
    client.get(STATUS + '?printer=' + DEVICE)
    # Closed soon after it was asked
    assert closed(brother_links, 1) and len(brother_links.addresses) == 1
    client.get(STATUS + '?look=1')
    assert closed(brother_links, 2) and len(brother_links.addresses) == 2
    monkeypatch.setattr(brother_usb, 'send_job', lambda data, device, lengths, confirmed=True, page_ends=(): {'did_print': True, 'ready_for_next_job': True})
    response = client.post('/labeldesigner/api/print', data=dict(EXAMPLE_FORMDATA, label_size='62'))
    assert outcome(client, response) == ('printed', '')
    assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    assert closed(brother_links, 3) and len(brother_links.addresses) == 3 and transports._kept == {}
    assert len(brother_links.asked) == 3


def test_printer_that_saves_energy_is_asked_again_while_busy_or_telling_an_error(monkeypatch):
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    answers = [{'status_type': devices.BUSY_STATUS_TYPE, 'errors': []}, {'errors': ['The cover is open']},
               {'errors': []}, {'errors': ['not asked']}]
    told = [Driver().bluetooth_status(DEVICE, lambda: answers.pop(0)) for _ in range(4)]
    assert told[1:] == [{'errors': ['The cover is open']}, {'errors': []}, {'errors': []}] and len(answers) == 1
    # Asked again once the label designer looks for printers
    devices.look_again()
    assert Driver().bluetooth_status(DEVICE, lambda: answers.pop(0)) == {'errors': ['not asked']}


@pytest.mark.parametrize('model', ['Niimbot/B1', 'Niimbot/D110_M', 'QL-820NWB'])
def test_printer_on_bluetooth_is_followed_unless_it_saves_energy(model, brother_bluetooth, monkeypatch):
    driver = drivers.for_model(model)
    assert driver.followed(DEVICE, model) is True
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    assert driver.followed(DEVICE, model) is False and driver.keeps_connection(DEVICE, model) is True


class Paging:
    """A printer on Bluetooth being paged, in place of socket.socket: it
    answers once answer() is called, told says how."""

    def __init__(self, told=0):
        self.end, self.other = socket.socketpair()
        # Not ready to be written while paging
        self.end.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while True:
                self.end.send(bytes(65536))
        self.told, self.timeout, self.paged, self.closed = told, None, 0, False

    def __call__(self, *args):
        return self

    def answer(self):
        self.other.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while self.other.recv(65536):
                pass

    def fileno(self):
        return self.end.fileno()

    def settimeout(self, timeout):
        self.timeout = timeout

    def gettimeout(self):
        return self.timeout

    def setblocking(self, flag):
        self.timeout = None if flag else 0.0

    def bind(self, address):
        pass

    def connect_ex(self, address):
        self.paged += 1
        return errno.EINPROGRESS

    def getsockopt(self, level, option):
        return self.told

    def close(self):
        self.closed = True
        self.end.close()
        self.other.close()


@pytest.fixture
def paging(monkeypatch, adapter):
    """A printer on Bluetooth being paged by its adapter, see Paging and
    Adapter."""
    paged = Paging()
    monkeypatch.setattr(transports.socket, 'socket', lambda family, kind, proto: adapter if proto == socket.BTPROTO_HCI else paged)
    yield paged
    if not paged.closed:
        paged.close()


def asked_again(query):
    """query() on a thread of its own as the label designer asks a printer
    again, see devices.giving_way(): the thread and what query() returned or
    raised, once it is paged."""
    told = {}

    def ask():
        try:
            with devices.giving_way(DEVICE):
                told['returned'] = query()
        except Exception as e:
            told['raised'] = e
    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    return thread, told


def paged(paging):
    deadline = time.monotonic() + 2
    while not paging.paged and time.monotonic() < deadline:
        time.sleep(0.01)
    return paging.paged


def test_printer_asked_again_gives_way_to_another_connection(paging):
    thread, told = asked_again(lambda: transports.rfcomm(DEVICE, 1))
    assert paged(paging)
    started = time.monotonic()
    with devices.bluetooth_turn:
        waited = time.monotonic() - started
    thread.join(2)
    # Closed, which ends the paging
    assert isinstance(told['raised'], devices.GaveWay) and paging.closed and waited < 1


def test_printer_asked_again_gives_way_to_a_job(paging):
    def query():
        with devices.device_lock(DEVICE, timeout=0) as acquired:
            assert acquired
            return transports.rfcomm(DEVICE, 1)
    thread, told = asked_again(query)
    assert paged(paging)
    started = time.monotonic()
    with devices.device_lock(DEVICE) as acquired:
        waited = time.monotonic() - started
    thread.join(2)
    assert acquired and isinstance(told['raised'], devices.GaveWay) and waited < 1


def test_printer_asked_again_gives_way_to_a_look_for_printers(paging, monkeypatch):
    monkeypatch.setattr(devices, 'looked', 0.0)
    thread, told = asked_again(lambda: transports.rfcomm(DEVICE, 1))
    assert paged(paging)
    started = time.monotonic()
    devices.look_again()
    # The search starts once its paging ended
    assert paging.closed and time.monotonic() - started < devices.GIVING_WAY
    thread.join(2)
    assert isinstance(told['raised'], devices.GaveWay)


def test_printer_asked_again_is_not_paged_while_another_connection_is_set_up(paging):
    with devices.bluetooth_turn:
        with devices.giving_way(DEVICE), pytest.raises(devices.GaveWay):
            transports.rfcomm(DEVICE, 1)
    assert (paging.paged, paging.closed) == (0, True)


def test_printer_asked_again_is_connected_once_it_answers(paging):
    thread, told = asked_again(lambda: transports.rfcomm(DEVICE, 1))
    assert paged(paging)
    paging.answer()
    thread.join(2)
    assert told == {'returned': paging} and paging.timeout == transports.CONNECT_WAIT and not paging.closed


def test_printer_asked_again_that_is_off_tells_so(paging):
    paging.told = errno.EHOSTDOWN
    paging.answer()
    with devices.giving_way(DEVICE), pytest.raises(OSError) as raised:
        transports.rfcomm(DEVICE, 1)
    assert raised.value.errno == errno.EHOSTDOWN and not isinstance(raised.value, devices.GaveWay) and paging.closed


def test_printer_asked_again_is_paged_for_as_long_as_any_other(paging, monkeypatch):
    monkeypatch.setattr(transports, 'CONNECT_WAIT', 0.1)
    with devices.giving_way(DEVICE), pytest.raises(TimeoutError):
        transports.rfcomm(DEVICE, 1)
    assert paging.closed


def test_printer_that_did_not_answer_is_asked_again_by_one_at_a_time(monkeypatch):
    gone = OSError(errno.EHOSTDOWN, 'Host is down')
    devices.note_answer(DEVICE, gone)
    assert devices.ask_again_now(DEVICE) is False
    monkeypatch.setitem(devices._unanswered, devices.lock_key(DEVICE), (gone, time.monotonic() - devices.ASK_AGAIN))
    assert [devices.ask_again_now(DEVICE) for _ in range(2)] == [True, False]
    assert devices.unanswered_before(DEVICE) is gone


def test_printer_asked_again_that_gave_way_is_told_as_before(monkeypatch):
    monkeypatch.setattr(devices, 'ASK_AGAIN', 0)
    gone = OSError(errno.EHOSTDOWN, 'Host is down')
    devices.note_answer(DEVICE, gone)
    asked = []

    def query():
        asked.append(devices.gives_way())
        raise devices.GaveWay(errno.ECANCELED, 'gave way to another use of Bluetooth')
    for fresh in (False, True):
        with pytest.raises(OSError) as raised:
            Driver().noted_status(DEVICE, query, fresh)
        assert raised.value is gone
    # Only the label designer that follows it asks it again
    assert asked == [True] and devices.unanswered_before(DEVICE) is gone


def test_followed_printer_asked_first_gives_way():
    # E.g. right after the server started or a look for printers
    asked = []

    def query():
        asked.append(devices.gives_way())
        raise devices.GaveWay(errno.EBUSY, 'another connection is set up')
    with pytest.raises(devices.GaveWay):
        Driver().noted_status(DEVICE, query, fresh=True)
    assert asked == [True] and devices.unanswered_before(DEVICE) is None


@pytest.mark.parametrize('look', ['1', 'load', 'auto'])
def test_printer_that_failed_as_it_was_looked_for_is_looked_for(monkeypatch, look):
    # Its query began before the look
    note = devices.note_answer
    monkeypatch.setattr(devices, 'note_answer', lambda *args, **kwargs: (devices.look_again(look), note(*args, **kwargs))[1])

    def query():
        raise OSError(errno.EHOSTDOWN, 'Host is down')
    with pytest.raises(OSError):
        Driver().noted_status(DEVICE, query)
    assert devices.unanswered_before(DEVICE) is None


@pytest.mark.parametrize('code', [errno.ETIMEDOUT, errno.ECONNREFUSED, errno.ECONNRESET])
def test_printer_looked_for_is_left_alone_while_classic_bluetooth_is_searched_until_it_answers(code):
    # Paging it would end that search; meanwhile it tells the error it told last
    gone, failed = OSError(errno.EHOSTDOWN, 'Host is down'), OSError(code, os.strerror(code))
    devices.note_answer(DEVICE, gone)
    devices.look_again()
    devices.note_answer(DEVICE, failed)
    assert devices.unanswered_when_looked(DEVICE) is failed
    devices.note_answer(DEVICE)
    assert devices.unanswered_when_looked(DEVICE) is None


def test_printer_forgotten_while_it_was_asked_stays_forgotten(monkeypatch):
    # e.g. removed from the settings meanwhile
    note = devices.note_answer
    monkeypatch.setattr(devices, 'note_answer', lambda *args, **kwargs: (devices.forget(DEVICE), note(*args, **kwargs))[1])

    def query():
        raise OSError(errno.EHOSTDOWN, 'Host is down')
    with pytest.raises(OSError):
        Driver().noted_status(DEVICE, query)
    assert devices.unanswered_before(DEVICE) is None


def test_printer_on_usb_whose_settings_save_energy_is_asked_every_time(monkeypatch):
    # e.g. a B1 whose settings are those of it on Bluetooth
    device = 'usb://0x3513:0x0002/A1B2C3'
    data = {'printers': {'serial:Niimbot/B1/A1B2C3': {'save_energy': '1'}},
            'seen': {devices.lock_key(device): 'serial:Niimbot/B1/A1B2C3', devices.lock_key(DEVICE): 'serial:Niimbot/B1/A1B2C3'}}
    monkeypatch.setattr(devices, 'saving_energy', printer_settings.saving_energy(data))
    assert devices.saves_energy(DEVICE)

    def query():
        raise OSError(errno.EIO, 'Input/output error')
    with pytest.raises(OSError):
        Driver().noted_status(device, query)
    assert devices.unanswered_before(device) is None


def test_a_look_of_no_known_kind_is_refused():
    with pytest.raises(ValueError):
        devices.look_again('Load')
    assert (devices.looked, devices.retried) == (0.0, 0.0)


DROPPED = OSError(errno.ENOTCONN, 'Transport endpoint is not connected')


def test_followed_printer_whose_connection_dropped_is_asked_again_at_once():
    devices.note_answer(DEVICE, DROPPED, followed=True)
    assert [devices.ask_again_now(DEVICE) for _ in range(2)] == [True, False]
    # Then every ASK_AGAIN seconds
    devices.note_answer(DEVICE, DROPPED, followed=True)
    assert devices.ask_again_now(DEVICE) is False and devices.unanswered_before(DEVICE) is DROPPED


def test_followed_printer_whose_connection_dropped_is_asked_again_giving_way():
    asked = []

    def query():
        asked.append(devices.gives_way())
        raise DROPPED
    for _ in range(2):
        with pytest.raises(OSError):
            Driver().noted_status(DEVICE, query, fresh=True)
    assert asked == [True, True]


@pytest.mark.parametrize('fresh, device, saves', [(False, DEVICE, False), (True, DEVICE, True), (True, 'tcp://192.0.2.9', False)])
def test_printer_whose_connection_dropped_is_asked_as_before_unless_followed_or_saving_energy_on_bluetooth(fresh, device, saves, monkeypatch):
    if saves:
        monkeypatch.setattr(devices, 'saving_energy', frozenset([devices.lock_key(device)]))

    def query():
        raise DROPPED
    with pytest.raises(OSError):
        Driver().noted_status(device, query, fresh)
    # One that saves energy is asked again on a look and a print anyway
    assert devices.unanswered_before(device) is (DROPPED if saves else None)


@pytest.mark.parametrize('code', devices.DROPPED)
def test_dropped_connection_is_told_as_a_printer_that_cannot_be_reached(code):
    error = OSError(code, os.strerror(code))
    told = 'Could not send the label to the printer: The printer cannot be reached'
    assert devices.unanswered(error) == 'The printer cannot be reached'
    assert devices.not_sent(error) == told and told in refusals.MESSAGES


class Adapter:
    """An adapter paging devices on classic Bluetooth, in place of its raw
    HCI socket and of fcntl.ioctl()."""

    def __init__(self, *paged, refuses=False):
        self.paged, self.refuses, self.sent = list(paged), refuses, []

    def __call__(self, *args):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def fileno(self):
        return -1

    def bind(self, address):
        pass

    def send(self, data):
        if self.refuses:
            raise PermissionError(errno.EPERM, 'Operation not permitted')
        self.sent.append(data)
        if data[:4] == b'\x01\x08\x04\x06':
            self.paged = [mac for mac in self.paged if transports._bdaddr(mac) != data[4:10]]

    def ioctl(self, fd, request, listed):
        if request == transports.HCIGETDEVLIST:
            struct.pack_into('<HH', listed, 0, 1, 0)
            return
        struct.pack_into('<H', listed, 2, len(self.paged))
        for i, mac in enumerate(self.paged):
            struct.pack_into('<H6sBBHI', listed, 4 + 16 * i, 0, transports._bdaddr(mac), 1, 1, 5, 0)


@pytest.fixture
def adapter(monkeypatch):
    import fcntl
    adapter_ = Adapter(MAC)
    monkeypatch.setattr(fcntl, 'ioctl', adapter_.ioctl)
    return adapter_


CANCEL = b'\x01\x08\x04\x06' + bytes.fromhex(MAC.replace(':', ''))[::-1]


def test_paging_a_printer_is_cancelled_at_its_adapter(adapter, monkeypatch):
    monkeypatch.setattr(transports.socket, 'socket', adapter)
    transports.cancel_paging(MAC)
    assert (adapter.sent, adapter.paged) == ([CANCEL], [])


def test_paging_another_device_goes_on(adapter, monkeypatch):
    adapter.paged = ['00:00:5E:00:53:02']
    monkeypatch.setattr(transports.socket, 'socket', adapter)
    transports.cancel_paging(MAC)
    assert (adapter.sent, adapter.paged) == ([], ['00:00:5E:00:53:02'])


def test_paging_goes_on_without_the_right_to_control_the_adapter(adapter, monkeypatch):
    adapter.refuses = True
    monkeypatch.setattr(transports.socket, 'socket', adapter)
    transports.cancel_paging(MAC)
    assert adapter.paged == [MAC]


def test_printer_on_classic_bluetooth_that_timed_out_is_paged_no_longer(adapter, monkeypatch):
    # E.g. before it is paged through another adapter
    timing_out = Off()
    timing_out.error = TimeoutError('timed out')
    monkeypatch.setattr(transports.socket, 'socket', lambda family, kind, proto: adapter if proto == socket.BTPROTO_HCI else timing_out)
    # Before the next connection has the turn
    in_turn = []
    send = adapter.send

    def sent(data):
        try:
            with devices.bluetooth_turn.if_free():
                in_turn.append(False)
        except devices.GaveWay:
            in_turn.append(True)
        return send(data)
    monkeypatch.setattr(adapter, 'send', sent)
    with pytest.raises(TimeoutError):
        transports.rfcomm(DEVICE, 1)
    assert adapter.sent == [CANCEL] and adapter.paged == [] and in_turn == [True]


def test_printer_asked_again_on_classic_bluetooth_stops_its_paging_as_it_gives_way(paging, adapter):
    thread, told = asked_again(lambda: transports.rfcomm(DEVICE, 1))
    assert paged(paging)
    with devices.bluetooth_turn:
        # Before its turn ends
        stopped = list(adapter.sent)
    thread.join(2)
    assert stopped == [CANCEL] and isinstance(told['raised'], devices.GaveWay)


class Switched(Rfcomm):
    """A QL-820NWB on classic Bluetooth switched off until on is set, in
    place of the socket module of transports.py."""

    def __init__(self):
        # paging set: paged until it is set; already: how often the adapter
        # tells that it is setting up a link to it already
        self.asked, self.on, self.paged, self.paging, self.already = [], False, 0, None, 0
        super().__init__(brother_answering(self.asked))

    def socket(self, family, kind, proto):
        return SwitchedSocket(self)


class SwitchedSocket(RfcommSocket):
    def connect(self, address):
        self.rfcomm.paged += 1
        if self.rfcomm.already:
            self.rfcomm.already -= 1
            raise OSError(errno.EALREADY, 'Operation already in progress')
        if not self.rfcomm.on:
            raise OSError(errno.EHOSTDOWN, 'Host is down')
        super().connect(address)

    def connect_ex(self, address):
        self.rfcomm.paged += 1
        self.address = address
        return errno.EINPROGRESS

    def getsockopt(self, level, option):
        if self.rfcomm.paging:
            self.rfcomm.paging.wait(2)
        if self.rfcomm.already:
            self.rfcomm.already -= 1
            return errno.EALREADY
        if not self.rfcomm.on:
            return errno.EHOSTDOWN
        super().connect(self.address)
        return 0


@pytest.fixture
def switched(monkeypatch, brother_bluetooth):
    printer_ = Switched()
    monkeypatch.setattr(transports, 'socket', printer_)
    yield printer_
    for link in list(transports._kept.values()):
        link.close()


def errors(response):
    return response.get_json()['printers'][0]['errors']


def test_brother_printer_on_bluetooth_switched_on_again_is_found_by_the_label_designer_following_it(tmp_path, switched, monkeypatch):
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    followed = STATUS + '?printer=' + DEVICE
    assert errors(client.get(followed)) == ['The printer cannot be reached']
    switched.on = True
    # Not paged at every query
    for url in (followed, STATUS, followed):
        assert errors(client.get(url)) == ['The printer cannot be reached']
    assert switched.paged == 1
    # A while later the label designer that follows it asks it again, the others do not
    monkeypatch.setattr(devices, 'ASK_AGAIN', 0)
    assert errors(client.get(STATUS)) == ['The printer cannot be reached'] and switched.paged == 1
    assert errors(client.get(followed)) == [] and switched.paged == 2
    assert errors(client.get(STATUS)) == [] and len(switched.asked) == 1


def test_brother_printer_on_bluetooth_whose_connection_dropped_is_connected_again_giving_way(tmp_path, switched):
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    followed = STATUS + '?printer=' + DEVICE
    switched.on = True
    assert errors(client.get(followed)) == [] and switched.paged == 1
    # Switched off: its end of the kept connection closes, which is found
    # as it is handed out
    switched.on = False
    switched.ends[-1].shutdown(socket.SHUT_RDWR)
    with connecting_meanwhile():
        told = [errors(client.get(followed)) for _ in range(2)]
    assert told == [['The printer cannot be reached']] * 2 and switched.paged == 1


def test_brother_printer_on_bluetooth_paged_again_is_told_as_it_was_last(tmp_path, switched, monkeypatch):
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    followed = STATUS + '?printer=' + DEVICE
    assert errors(client.get(followed)) == ['The printer cannot be reached']
    monkeypatch.setattr(devices, 'ASK_AGAIN', 0)
    monkeypatch.setattr(printer, 'FOLLOW_WAIT', 0.1)
    monkeypatch.setattr(printer, 'STATUS_QUERY_WAIT', 0.1)
    switched.on, switched.paging = True, threading.Event()
    try:
        # Not waited for, nor paged twice
        for url in (followed, STATUS, followed):
            started = time.monotonic()
            assert errors(client.get(url)) == ['The printer cannot be reached']
            assert time.monotonic() - started < 1
        assert switched.paged == 2
    finally:
        switched.paging.set()
    # Its answer is told once it came
    deadline = time.monotonic() + 2
    while errors(client.get(followed)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert errors(client.get(followed)) == [] and switched.paged == 2


@pytest.mark.parametrize('url', ['?printer=' + DEVICE, '?look=1'])
def test_brother_printer_on_bluetooth_whose_link_is_set_up_already_is_connected_again(tmp_path, switched, monkeypatch, url):
    # E.g. as the printer asked for one itself as it was switched on; giving
    # way for the label designer that follows it, else not
    monkeypatch.setattr(transports, 'ALREADY_WAIT', 0.01)
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    switched.on, switched.already = True, 2
    assert errors(client.get(STATUS + url)) == [] and switched.paged == 3


def test_printer_whose_link_is_set_up_already_is_asked_for_up_to_the_connect_wait(switched, monkeypatch):
    monkeypatch.setattr(transports, 'ALREADY_WAIT', 0.01)
    monkeypatch.setattr(transports, 'CONNECT_WAIT', 0.1)
    switched.on, switched.already = True, 1000
    with pytest.raises(OSError) as raised:
        transports.rfcomm(DEVICE, 1)
    assert raised.value.errno == errno.EALREADY and 3 < switched.paged < 20


def test_printer_whose_link_is_set_up_already_gives_way_meanwhile(switched, monkeypatch):
    monkeypatch.setattr(transports, 'ALREADY_WAIT', 5)
    switched.on, switched.already = True, 1
    done = threading.Event()

    def waiting():
        # For its turn, e.g. a print
        time.sleep(0.1)
        with devices._waiting_for(devices.TURN):
            done.wait(2)
    thread = threading.Thread(target=waiting, daemon=True)
    thread.start()
    started = time.monotonic()
    try:
        with devices.giving_way(DEVICE), pytest.raises(devices.GaveWay):
            transports.rfcomm(DEVICE, 1)
    finally:
        done.set()
        thread.join(2)
    assert time.monotonic() - started < 1 and switched.paged == 1


def asked(response):
    told = response.get_json()['printers'][0]
    return told['status_type'], told['errors']


def test_brother_printer_on_bluetooth_asked_first_gives_way(tmp_path, switched):
    # E.g. right after the server started
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    followed = STATUS + '?printer=' + DEVICE
    switched.on = True
    with connecting_meanwhile():
        assert asked(client.get(followed)) == (devices.ASKING_STATUS_TYPE, []) and switched.paged == 0
    assert errors(client.get(followed)) == [] and switched.paged == 1


def test_brother_printer_on_bluetooth_asked_first_after_a_look_for_printers_gives_way(tmp_path, switched):
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    followed = STATUS + '?printer=' + DEVICE
    assert errors(client.get(followed)) == ['The printer cannot be reached'] and switched.paged == 1
    switched.on = True
    devices.look_again()
    with connecting_meanwhile():
        assert asked(client.get(followed)) == (devices.ASKING_STATUS_TYPE, []) and switched.paged == 1
    assert errors(client.get(followed)) == [] and switched.paged == 2


def test_brother_printer_on_bluetooth_whose_connection_dropped_is_connected_again_by_a_look_for_printers(tmp_path, switched):
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    switched.on = True
    client.get(STATUS + '?printer=' + DEVICE)
    switched.ends[-1].shutdown(socket.SHUT_RDWR)
    # Not giving way
    with connecting_meanwhile(0.2):
        assert errors(client.get(STATUS + '?look=1')) == [] and switched.paged == 2


def test_brother_printer_on_bluetooth_still_off_is_told_so_when_asked_again(tmp_path, switched, monkeypatch):
    monkeypatch.setattr(devices, 'ASK_AGAIN', 0)
    client = make_client(tmp_path, model='QL-820NWB', printer=DEVICE)
    for _ in range(3):
        assert errors(client.get(STATUS + '?printer=' + DEVICE)) == ['The printer cannot be reached']
    assert switched.paged == 3 and switched.closed == 3


def test_brother_printer_on_bluetooth_that_saves_energy_is_not_asked_again(tmp_path, switched, monkeypatch):
    monkeypatch.setattr(devices, 'ASK_AGAIN', 0)
    client = make_client(tmp_path, empty_repo=True, model='QL-820NWB', printer=DEVICE)
    assert client.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'}).status_code == 200
    assert errors(client.get(STATUS)) == ['The printer cannot be reached']
    switched.on = True
    assert errors(client.get(STATUS + '?printer=' + DEVICE)) == ['The printer cannot be reached'] and switched.paged == 1
    # Asked again once the label designer looks for printers
    assert errors(client.get(STATUS + '?look=1')) == [] and switched.paged == 2


class Refused(Exception):
    pass


class Gone(Refused):
    pass


def le_link(device=DEVICE, characteristic=NIIMBOT, notify=None):
    return transports.LeLink(device, characteristic, notify, error=Refused, no_answer=Gone)


@pytest.fixture
def le(monkeypatch):
    peer = LePrinter(FakePrinter())
    monkeypatch.setattr(transports.socket, 'socket', peer)
    monkeypatch.setattr(transports, '_kept', {})
    return peer


@pytest.mark.parametrize('random, kind', [(False, socket.BDADDR_LE_PUBLIC), (True, socket.BDADDR_LE_RANDOM)])
def test_bluetooth_le_connects_with_the_address_the_search_found(le, monkeypatch, random, kind):
    monkeypatch.setitem(bluetooth._random, MAC, random)
    le_link().close()
    assert le.addresses == [(MAC, 0, 4, kind)]


def test_bluetooth_le_connects_a_printer_not_found_with_its_public_address(le, monkeypatch):
    # As a B1 always was, e.g. one named in PRINTERS
    monkeypatch.setitem(bluetooth._random, '00:00:5E:00:53:09', True)
    le_link().close()
    assert le.addresses == [(MAC, 0, 4, socket.BDADDR_LE_PUBLIC)]


@pytest.fixture
def random_only(le, monkeypatch):
    """A printer reached only at its random address."""
    connect, tried = le.connect, []

    def connected(address):
        tried.append(address[3])
        if address[3] != socket.BDADDR_LE_RANDOM:
            raise socket.timeout('timed out')
        connect(address)
    monkeypatch.setattr(le, 'connect', connected)
    return tried


def cat_link():
    return transports.LeLink(DEVICE, NIIMBOT, error=Refused, no_answer=Gone, random_too=True)


def test_bluetooth_le_tries_a_printer_no_search_heard_at_its_public_and_random_address_in_turn(le, random_only):
    # e.g. a cat printer named in PRINTERS: once reached so, it is connected so at once
    with pytest.raises(OSError):
        cat_link()
    for _ in range(2):
        cat_link().close()
    assert random_only == [socket.BDADDR_LE_PUBLIC, socket.BDADDR_LE_RANDOM, socket.BDADDR_LE_RANDOM]
    assert bluetooth.random_address(MAC) is True


@pytest.mark.parametrize('error', [socket.timeout('timed out'), OSError(errno.EHOSTDOWN, 'Host is down'),
                                   OSError(errno.EHOSTUNREACH, 'No route to host'),
                                   OSError(errno.ECONNABORTED, 'Software caused connection abort'),
                                   OSError(errno.ECONNREFUSED, 'Connection refused')])
def test_bluetooth_le_tries_a_printer_that_is_off_once_each_time(le, monkeypatch, error):
    # Not twice as long as any other, holding the turn of Bluetooth meanwhile,
    # whether the socket or the kernel tells that it reached none
    tried = []

    def off(address):
        tried.append(address[3])
        raise error
    monkeypatch.setattr(le, 'connect', off)
    for _ in range(3):
        with pytest.raises(OSError):
            cat_link()
    assert tried == [socket.BDADDR_LE_PUBLIC, socket.BDADDR_LE_RANDOM, socket.BDADDR_LE_PUBLIC]
    assert bluetooth.random_address(MAC) is None


def test_a_job_tries_a_printer_no_search_heard_at_both_kinds_of_address(le, random_only):
    # The first print on one set up by hand with a random address goes out
    with transports.sending():
        cat_link().close()
    assert random_only == [socket.BDADDR_LE_PUBLIC, socket.BDADDR_LE_RANDOM]


@pytest.fixture
def random_while_on(le, monkeypatch):
    """A printer reached only at its random address, while it is on."""
    connect, printer_ = le.connect, types.SimpleNamespace(on=True, tried=[])

    def connected(address):
        printer_.tried.append(address[3])
        if not printer_.on or address[3] != socket.BDADDR_LE_RANDOM:
            raise socket.timeout('timed out')
        connect(address)
    monkeypatch.setattr(le, 'connect', connected)
    return printer_


def test_bluetooth_le_keeps_the_kind_of_address_that_reached_a_printer_while_it_is_off(le, random_while_on):
    # e.g. switched off and on again: not tried at its public address once more
    with pytest.raises(OSError):
        cat_link()
    cat_link().close()
    random_while_on.on = False
    for _ in range(2):
        with pytest.raises(OSError):
            cat_link()
    random_while_on.on = True
    cat_link().close()
    assert random_while_on.tried == [socket.BDADDR_LE_PUBLIC] + [socket.BDADDR_LE_RANDOM] * 4


@pytest.mark.parametrize('code', [errno.EBUSY, errno.EALREADY, errno.ENOSYS])
def test_bluetooth_le_keeps_its_guess_where_a_try_failed_for_another_reason(le, monkeypatch, code):
    # Not that no printer answered at that address, e.g. a busy adapter
    tried = []

    def failed(address):
        tried.append(address[3])
        raise OSError(code, os.strerror(code))
    monkeypatch.setattr(le, 'connect', failed)
    for _ in range(2):
        with pytest.raises(OSError):
            cat_link()
    assert set(tried) == {socket.BDADDR_LE_PUBLIC}


@pytest.mark.parametrize('forget', [lambda: devices.forget(DEVICE), lambda: bluetooth.removed(MAC.lower())])
def test_a_printer_forgotten_is_guessed_afresh(le, random_only, forget):
    # e.g. removed from the settings and added again
    with pytest.raises(OSError):
        cat_link()
    cat_link().close()
    forget()
    assert bluetooth.random_address(MAC) is None
    with pytest.raises(OSError):
        cat_link()
    assert random_only == [socket.BDADDR_LE_PUBLIC, socket.BDADDR_LE_RANDOM, socket.BDADDR_LE_PUBLIC]
    # Not the kind a search heard
    bluetooth.note_random(MAC, True)
    forget()
    assert bluetooth.random_address(MAC) is True


@pytest.mark.parametrize('random_too, heard', [(False, None), (True, False)])
def test_bluetooth_le_tries_no_random_address_unless_told_and_no_search_heard_the_printer(le, random_only, monkeypatch, random_too, heard):
    if heard is not None:
        monkeypatch.setitem(bluetooth._random, MAC, heard)
    with pytest.raises(OSError) as raised:
        transports.LeLink(DEVICE, NIIMBOT, error=Refused, no_answer=Gone, random_too=random_too)
    assert raised.value.errno == errno.EHOSTDOWN and random_only == [socket.BDADDR_LE_PUBLIC]


def test_a_kept_bluetooth_le_link_keeps_what_the_driver_keeps_with_it(le):
    s = transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone)
    s.kept['paused'] = True
    transports.release(DEVICE, s)
    assert transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone).kept == {'paused': True}
    # Not a new one
    assert le_link().kept == {}


def test_what_a_driver_keeps_with_a_link_is_told_when_it_is_opened_again_in_place(le):
    # As the first send of a job finds it dropped, see transports._first_send()
    told = []
    s = transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone)
    s.kept['driver'] = types.SimpleNamespace(reopened=lambda: told.append(True))
    transports.release(DEVICE, s)
    with transports.sending():
        s = transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone)
        le.dropped = True
        s.sendall(b'\x01')
        transports.release(DEVICE, s)
    assert told == [True] and len(le.addresses) == 2


def test_bluetooth_le_raises_the_errors_of_the_driver(le, monkeypatch):
    with pytest.raises(Refused, match='no characteristic'):
        le_link(characteristic=bytes(16))
    assert le.closed == 1
    monkeypatch.setattr(le, 'recv', lambda size: b'')
    with pytest.raises(Gone):
        le_link()
    assert le.closed == 2


class SplitPrinter:
    """A printer on Bluetooth LE that takes what is written to one
    characteristic and answers it, reversed, with notifications of another."""

    WRITE, NOTIFY = bytes(range(16)), bytes(range(16, 32))

    def __init__(self):
        self.declarations = [(0x0010, 0x04, 0x0011, self.WRITE), (0x0013, 0x10, 0x0014, self.NOTIFY)]
        self.incoming, self.written, self.notifying = [], [], set()

    def __call__(self, family, kind, proto):
        return self

    def bind(self, address):
        pass

    def connect(self, address):
        pass

    def settimeout(self, timeout):
        pass

    def close(self):
        pass

    def send(self, pdu):
        op = pdu[0]
        if op == 0x02:
            self.incoming.append(bytes([0x03]) + struct.pack('<H', 100))
        elif op == 0x08:
            start = struct.unpack_from('<H', pdu, 1)[0]
            entries = [struct.pack('<HBH', h, p, v) + u for h, p, v, u in self.declarations if h >= start]
            self.incoming.append(bytes([0x09, 21]) + b''.join(entries) if entries else bytes([0x01, 0x08, 0, 0, 0x0a]))
        elif op == 0x04:
            start, end = struct.unpack_from('<HH', pdu, 1)
            told = [v + 1 for _, _, v, _ in self.declarations if start <= v + 1 <= end]
            self.incoming.append(bytes([0x05, 0x01]) + struct.pack('<HH', told[0], 0x2902) if told else bytes([0x01, 0x04, 0, 0, 0x0a]))
        elif op == 0x12:
            self.notifying.add(struct.unpack_from('<H', pdu, 1)[0] - 1)
            self.incoming.append(bytes([0x13]))
        elif op == 0x52:
            handle = struct.unpack_from('<H', pdu, 1)[0]
            self.written.append((handle, pdu[3:]))
            # Its notifications, the one of the written characteristic first
            self.incoming.append(bytes([0x1b]) + struct.pack('<H', 0x0011) + b'ignored')
            if 0x0014 in self.notifying:
                self.incoming.append(bytes([0x1b]) + struct.pack('<H', 0x0014) + pdu[3:][::-1])
        return len(pdu)

    def recv(self, size):
        if not self.incoming:
            raise socket.timeout('timed out')
        return self.incoming.pop(0)


def test_bluetooth_le_answers_on_another_characteristic(monkeypatch):
    peer = SplitPrinter()
    monkeypatch.setattr(transports.socket, 'socket', peer)
    link = le_link(characteristic=SplitPrinter.WRITE, notify=SplitPrinter.NOTIFY)
    assert peer.notifying == {0x0014}
    link.sendall(b'ping')
    assert peer.written == [(0x0011, b'ping')] and link.recv(64) == b'gnip'


def test_kept_bluetooth_le_link_is_taken_again(le):
    first = transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone)
    transports.release_le(DEVICE, first)
    # Also by another spelling of the device
    again = transports.kept_le(f'bt://{MAC.lower()}', NIIMBOT, error=Refused, no_answer=Gone)
    assert again is first and len(le.addresses) == 1
    transports.release_le(DEVICE, again)
    assert le.closed == 0
    again.timer.cancel()


def test_kept_bluetooth_le_link_is_closed_unused_only(le, monkeypatch):
    monkeypatch.setattr(transports, 'KEEP_UNUSED', 0.1)
    monkeypatch.setattr(transports, 'REOPEN_WAIT', 0)
    link = transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone)
    transports.release_le(DEVICE, link)
    # Taken again before its time is up: kept while in use, its time
    # counted again once given back
    assert transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone) is link
    time.sleep(0.2)
    with transports._kept_lock:
        assert le.closed == 0 and link.timer is not None
    transports.release_le(DEVICE, link)
    deadline = time.monotonic() + 2
    while not le.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert le.closed == 1 and transports._kept == {}
    # Opened anew next time
    assert transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone) is not link
    assert len(le.addresses) == 2


def test_dropped_bluetooth_le_link_is_closed_when_given_back(le):
    link = transports.kept_le(DEVICE, NIIMBOT, error=Refused, no_answer=Gone)
    le.dropped = True
    with pytest.raises(OSError):
        link.sendall(b'x')
    transports.release_le(DEVICE, link)
    assert le.closed == 1 and transports._kept == {} and link.timer is None


# A class of device as a printer tells it: imaging, printer
PRINTER_CLASS = 0x040680


def class_of_device(value):
    return bytes([4, 0x0d]) + value.to_bytes(3, 'little')


@pytest.fixture
def management(monkeypatch):
    def install(*args, **kwargs):
        fake = Management(*args, **kwargs)
        monkeypatch.setattr(bluetooth.socket, 'socket', fake)
        monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (r if fake.incoming else [], [], []))
        return fake
    return install


def test_classic_search_finds_devices_with_their_class(management):
    classic, le_only, both = '00:00:5E:00:53:0A', '00:00:5E:00:53:0B', '00:00:5E:00:53:0C'
    fake = management([found(classic, kind=0, name='PT-P710BT0001', raw=class_of_device(PRINTER_CLASS)),
                       found(le_only, name='B1-TEST0001'),
                       found(both, kind=0, raw=class_of_device(0x5a020c)), found(both, kind=1, name='Phone')])
    devices_found = {device['address']: device for device in bluetooth.discover(1, classic=True)}
    assert devices_found[classic] == {'address': classic, 'random': False, 'name': 'PT-P710BT0001', 'le': False, 'services': [], 'manufacturer': [],
                                      'classic': True, 'device_class': PRINTER_CLASS}
    assert devices_found[le_only] == {'address': le_only, 'random': False, 'name': 'B1-TEST0001', 'le': True, 'services': [], 'manufacturer': [],
                                      'classic': False, 'device_class': None}
    assert devices_found[both] == {'address': both, 'random': False, 'name': 'Phone', 'le': True, 'services': [], 'manufacturer': [],
                                   'classic': True, 'device_class': 0x5a020c}
    # Classic Bluetooth and LE, and stopped again
    assert [(op, params) for op, _, params in fake.sent] == [(0x0003, b''), (0x0004, b''), (0x0023, b'\x07'), (0x0024, b'\x07')]


class LeOnly(Management):
    """An adapter without classic Bluetooth, which refuses to search it."""

    def send(self, data):
        op, index, _ = struct.unpack_from('<HHH', data)
        if op == 0x0023 and data[6] != 0x06:
            self.sent.append((op, index, data[6:]))
            self.incoming.append(event(0x0002, index, struct.pack('<HB', op, 0x0c)))
            return len(data)
        return super().send(data)


def test_search_on_an_adapter_without_classic_bluetooth_still_finds_le(monkeypatch):
    fake = LeOnly([found(MAC, name='B1-TEST0001')])
    waits = []
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (search_began(fake) and waits.append(t)) or (r if fake.incoming else [], [], []))
    assert [(d['address'], d['name']) for d in bluetooth.discover(5, classic=True)] == [(MAC, 'B1-TEST0001')]
    assert [(op, params) for op, _, params in fake.sent] == [(0x0003, b''), (0x0004, b''), (0x0023, b'\x07'), (0x0023, b'\x06'), (0x0024, b'\x06')]
    # As long as a search of LE alone
    assert waits[-1] <= 5


class OneLeOnly(Management):
    """Two adapters, of which the first listed has no classic Bluetooth."""

    def send(self, data):
        op, index, _ = struct.unpack_from('<HHH', data)
        if op == 0x0023 and index == 1 and data[6] != 0x06:
            self.sent.append((op, index, data[6:]))
            self.incoming.append(event(0x0002, index, struct.pack('<HB', op, 0x0c)))
            return len(data)
        return super().send(data)


def test_classic_search_goes_on_on_the_adapter_that_has_it(monkeypatch):
    classic = '00:00:5E:00:53:0A'
    fake = OneLeOnly([found(MAC, name='B1-TEST0001', index=1), found(classic, kind=0, name='PT-P710BT0001', index=0)],
                     controllers=(1, 0))
    waits = []
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (search_began(fake) and waits.append(t)) or (r if fake.incoming else [], [], []))
    assert {d['address'] for d in bluetooth.discover(5, classic=True)} == {MAC, classic}
    started = [(index, params) for op, index, params in fake.sent if op == 0x0023]
    assert sorted(started) == [(0, b'\x07'), (1, b'\x06'), (1, b'\x07')]
    assert sorted((index, params) for op, index, params in fake.sent if op == 0x0024) == [(0, b'\x07'), (1, b'\x06')]
    # As long as the kernel searches both on the other one
    assert min(waits) > 5


@pytest.mark.parametrize('classic, longest', [(True, 11), (False, 5)])
def test_classic_search_lasts_until_the_kernel_searched_both(monkeypatch, classic, longest):
    # LE for 5.12 s, then classic Bluetooth for as long
    fake = Management([found(MAC, name='B1-TEST0001')])
    waits = []
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (search_began(fake) and waits.append(t)) or (r if fake.incoming else [], [], []))
    bluetooth.discover(5, classic=classic)
    assert longest - 1 < waits[0] <= longest


class ClassicDriver(Driver):
    models = ('Maker/BT1',)
    bluetooth_kind = 'classic'
    bluetooth_names = {r'BT1-\d+': 'Maker/BT1'}


@pytest.mark.parametrize('device, printer_', [
    ({'address': MAC, 'name': 'BT1-0001', 'le': False, 'services': [], 'classic': True, 'device_class': PRINTER_CLASS},
     (DEVICE, 'Maker/BT1')),
    # Found by its name on the way the driver reaches it only
    ({'address': MAC, 'name': 'BT1-0001', 'le': True, 'services': [], 'classic': False, 'device_class': None}, None),
    ({'address': MAC, 'name': 'BT1-0001', 'le': True, 'services': []}, None),
    ({'address': MAC, 'name': 'BT2-0001', 'le': False, 'services': [], 'classic': True, 'device_class': PRINTER_CLASS}, None),
])
def test_printers_on_classic_bluetooth_are_known_by_their_names(device, printer_):
    assert ClassicDriver().found_on_bluetooth(device) == printer_


def test_printers_on_bluetooth_le_are_known_by_their_services():
    driver = Driver()
    driver.bluetooth_services = {NIIMBOT: 'Maker/LE1'}
    assert driver.found_on_bluetooth({'address': MAC, 'name': 'LE1', 'le': True, 'services': [NIIMBOT]}) == (DEVICE, 'Maker/LE1')
    assert driver.found_on_bluetooth({'address': MAC, 'name': 'LE1', 'le': True, 'services': []}) is None


@pytest.fixture
def searches(tmp_path, monkeypatch):
    """The automatic detection with the kind of each Bluetooth search."""
    kinds = []

    def discover(timeout, classic=False):
        kinds.append(classic)
        return []
    monkeypatch.setattr(printer, 'BLUETOOTH_DISCOVERY', True)
    monkeypatch.setattr(printer, 'BLUETOOTH_INTERVAL', 0)
    monkeypatch.setattr(printer.bluetooth, 'discover', discover)
    monkeypatch.setattr(printer, '_bluetooth', {})
    monkeypatch.setattr(printer, '_bluetooth_searched', None)
    monkeypatch.setattr(devices, 'looked', 0.0)
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = '?'

    def search(look=False):
        client.get('/labeldesigner/api/printer_status' + ('?look=1' if look else ''))
        search_ended(started=True)
        return kinds[-1]
    return search, kinds


def test_classic_bluetooth_is_not_searched_while_no_driver_names_printers_there(searches, monkeypatch):
    for driver in drivers.DRIVERS:
        monkeypatch.setattr(driver, 'bluetooth_names', {})
    search, kinds = searches
    assert search() is False
    assert search(look=True) is False and kinds == [False, False]


def test_classic_bluetooth_is_searched_only_when_looking_for_printers(searches):
    # Brother names its P-touch printers on Bluetooth there
    search, kinds = searches
    # Not at the first detection, which runs without being asked for
    assert search() is False
    assert search(look=True) is True and kinds == [False, True]


class KeptLink:
    """What release_le() takes of a link it keeps."""

    def __init__(self, device):
        self.device, self.busy, self.used, self.broken, self.timer, self.closed = device, True, 0.0, False, None, 0

    def close(self):
        self.closed += 1


def test_a_kept_bluetooth_link_is_closed_soon_after_each_use_where_the_printer_saves_energy(monkeypatch):
    saving, other = 'bt://00:00:5E:00:53:01', 'bt://00:00:5E:00:53:02'
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(saving)}))
    monkeypatch.setattr(transports, 'KEEP_SAVING', 0.05)
    links = {device: KeptLink(device) for device in (saving, other)}
    for device, link in links.items():
        transports._kept[devices.lock_key(device)] = link
        transports.release_le(device, link)
    deadline = time.monotonic() + 2
    while not links[saving].closed and time.monotonic() < deadline:
        time.sleep(0.01)
    # The other one is kept until it was unused for KEEP_UNUSED seconds
    links[other].timer.cancel()
    assert (links[saving].closed, links[other].closed) == (1, 0)
    assert list(transports._kept) == [devices.lock_key(other)]
