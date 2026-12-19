"""Connections to printers that several drivers share: classic Bluetooth
(RFCOMM), Bluetooth LE, USB and serial ports, read and written like sockets
by drivers that exchange packets with the printer, and RfcommPrinter, a
printer on classic Bluetooth as backends.Printer for the drivers that send
it a stream of bytes. Connections over Bluetooth are kept between uses, see
KEEP_UNUSED."""

import contextlib
import errno
import logging
import os
import select
import socket
import struct
import threading
import time

from .. import bluetooth
from . import backends, devices, reach

logger = logging.getLogger(__name__)

# Connecting took about 4 s for a PUQU Q00, also with the printer close by
CONNECT_WAIT = 10
# Reads of what a kept connection received unread at most, a bound for a
# printer that keeps sending
DISCARD_READS = 100
# The channel of an RfcommPrinter whose address names none
RFCOMM_CHANNEL = 1
# How Linux tells a refused pairing (Authentication Failure, Pairing Not
# Allowed, PIN or Key Missing), unlike one switched off (EHOSTDOWN)
NOT_PAIRED = (errno.EACCES, getattr(errno, 'EBADE', errno.EACCES))
# How Linux tells that the adapter bound to is removed or off
ADAPTER_GONE = (errno.EHOSTUNREACH, errno.ENETDOWN, errno.ENODEV, errno.EADDRNOTAVAIL)
# How a printer on classic Bluetooth that was reached refuses or drops a connection
PRINTER_ANSWERS = (errno.ECONNREFUSED, errno.ECONNRESET)
# The adapter that last reached each printer on classic Bluetooth, by address
_paged_through: dict[str, str] = {}
# Until when the adapters are not read again for each printer on Bluetooth LE
# no adapter reached, see LeLink._connected_once()
_read_again: dict[str, float] = {}
# Seconds a connection set up giving way takes to stop, see connect()
GIVE_WAY_WITHIN = 0.05
# Seconds before a connection over classic Bluetooth is set up again where
# the adapter is setting up a link to the printer already, see rfcomm()
ALREADY_WAIT = 0.5
# Seconds a connection on Bluetooth LE waits at most for a search of classic
# Bluetooth beyond the end the search told, see after_classic_search()
SEARCH_ENDS = 1


def bt_address(device: str, channel: int) -> tuple[str, int]:
    """MAC address and RFCOMM channel of bt://<MAC>[/<channel>], channel
    where it names none."""
    mac, _, named = device[len('bt://'):].partition('/')
    return mac.upper(), int(named or channel)


def connect(s: socket.socket, address: tuple, classic: bool = False):
    """Connect s over Bluetooth in its turn, see devices.bluetooth_turn. One
    that gives way, see devices.giving_way(), is not set up while another
    is, and stops as soon as devices.wanted() says so. On Bluetooth LE
    closing s ends it, on classic Bluetooth cancel_paging()."""
    if not devices.gives_way():
        with devices.bluetooth_turn:
            try:
                s.connect(address)
            except TimeoutError:
                # Its adapter pages on otherwise, also once the next one has the turn
                if classic:
                    cancel_paging(address[0])
                raise
        return
    timeout = s.gettimeout()
    with devices.bluetooth_turn.if_free():
        s.setblocking(False)
        try:
            error = s.connect_ex(address)
            deadline = time.monotonic() + (timeout or CONNECT_WAIT)
            while error in (errno.EINPROGRESS, errno.EAGAIN):
                if devices.wanted():
                    raise devices.GaveWay(errno.ECANCELED, 'gave way to another use of Bluetooth')
                if time.monotonic() >= deadline:
                    raise TimeoutError('timed out')
                if select.select([], [s], [], GIVE_WAY_WITHIN)[1]:
                    error = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        except (devices.GaveWay, TimeoutError):
            if classic:
                cancel_paging(address[0])
            raise
        finally:
            s.settimeout(timeout)
    if error:
        raise OSError(error, os.strerror(error))


# The adapters and their connections as the kernel lists them, see
# cancel_paging()
HCIGETDEVLIST, HCIGETCONNLIST = 0x800448d2, 0x800448d4
ADAPTERS_LISTED, CONNECTIONS_LISTED = 16, 32
ACL_LINK, BT_CONNECT = 0x01, 5
CREATE_CONNECTION_CANCEL = 0x0408
# Seconds cancel_paging() waits for the adapter to stop
PAGING_ENDS = 1.0


def _bdaddr(mac: str) -> bytes:
    return bytes(int(b, 16) for b in mac.split(':'))[::-1]


def _paging(hci: socket.socket, mac: str) -> list[int]:
    """The adapters, by index, that page the device at mac on classic
    Bluetooth."""
    import fcntl
    listed = bytearray(struct.pack('<H', ADAPTERS_LISTED) + bytes(8 * ADAPTERS_LISTED))
    fcntl.ioctl(hci.fileno(), HCIGETDEVLIST, listed)
    paging = []
    for i in range(struct.unpack_from('<H', listed)[0]):
        index = struct.unpack_from('<H', listed, 2 + 8 * i)[0]
        connections = bytearray(struct.pack('<HH', index, CONNECTIONS_LISTED) + bytes(16 * CONNECTIONS_LISTED))
        try:
            fcntl.ioctl(hci.fileno(), HCIGETCONNLIST, connections)
        except OSError:
            # e.g. an adapter that is off
            continue
        for j in range(struct.unpack_from('<H', connections, 2)[0]):
            _, address, kind, _, state = struct.unpack_from('<H6sBBH', connections, 4 + 16 * j)
            if (address, kind, state) == (_bdaddr(mac), ACL_LINK, BT_CONNECT):
                paging.append(index)
    return paging


def cancel_paging(mac: str):
    """Stop paging the device at mac on classic Bluetooth, which closing the
    socket connecting to it does not: the adapter pages it until it gives
    up after about 5 s, and pages no other device and searches none
    meanwhile. Needs the right to control the adapter, as a search does."""
    try:
        with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI) as hci:
            paging = _paging(hci, mac)
            for index in paging:
                with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI) as adapter:
                    adapter.bind((index,))
                    adapter.send(struct.pack('<BHB', 0x01, CREATE_CONNECTION_CANCEL, 6) + _bdaddr(mac))
            deadline = time.monotonic() + PAGING_ENDS
            while paging and _paging(hci, mac) and time.monotonic() < deadline:
                time.sleep(0.01)
    except OSError as e:
        logger.debug('Paging %s goes on: %s', mac, e)


def rfcomm(device: str, channel: int) -> socket.socket:
    """A connection over classic Bluetooth to bt://<MAC>[/<channel>], on
    channel where it names none, through the first adapter that reaches it,
    see _paging_order(): a pairing holds for one adapter only."""
    mac, _ = address = bt_address(device, channel)
    errors = []
    for adapter in _paging_order(mac, bluetooth.classic_adapters(devices.looked)):
        try:
            s = _rfcomm_through(adapter, address)
        except devices.GaveWay:
            raise
        except OSError as e:
            errors.append(e)
            if _gone(adapter, e):
                _forget_adapter(mac, adapter)
            continue
        if adapter != socket.BDADDR_ANY:
            _paged_through[mac] = adapter
        return s
    told = _first_told(errors)
    # None reached it: e.g. one switched on again meanwhile
    if _told_rank(told) > 1:
        bluetooth.forget_adapters()
    raise told


def _paging_order(mac: str, adapters: list[str]) -> list[str]:
    """The adapters to page the printer at mac through: the one that last
    reached it, the one that heard it best, then the kernel's order."""
    if not adapters:
        return [socket.BDADDR_ANY]
    known = [adapter for adapter in (_paged_through.get(mac), bluetooth.adapter_for(mac)) if adapter in adapters]
    return list(dict.fromkeys(known + adapters))


def _le_order(heard: str, tried: set) -> list[str]:
    """The adapters to try for a printer on Bluetooth LE, none of tried: the
    one a search heard it through, then the others on, else any one."""
    on = [adapter for adapter in dict.fromkeys([heard, *bluetooth.le_adapters(devices.looked)]) if adapter != socket.BDADDR_ANY]
    return [adapter for adapter in on or [socket.BDADDR_ANY] if adapter not in tried]


def _gone(adapter: str, error: OSError) -> bool:
    """Whether a connection failed as its adapter is gone, not as the printer."""
    return error.errno in ADAPTER_GONE and adapter != socket.BDADDR_ANY


def _forget_adapter(mac: str, adapter: str):
    bluetooth.forget_adapters()
    if bluetooth.adapter_for(mac) == adapter:
        bluetooth.forget(mac)
    if _paged_through.get(mac) == adapter:
        _paged_through.pop(mac, None)


def _first_told(errors: list[OSError]) -> OSError:
    """What paging told, the most telling first, see _told_rank()."""
    error = min(errors, key=_told_rank)
    if error.errno not in ADAPTER_GONE:
        return error
    gone = OSError(errno.EHOSTUNREACH, 'No Bluetooth adapter reaches the printer')
    gone.__cause__ = error
    return gone


def _told_rank(error: OSError) -> int:
    """An adapter that reached the printer but is not paired, an answer of the
    printer, that it is switched off, anything else, e.g. a timeout, then
    gone adapters."""
    if isinstance(error, backends.NotPaired):
        return 0
    if error.errno in PRINTER_ANSWERS:
        return 1
    if error.errno == errno.EHOSTDOWN:
        return 2
    return 4 if error.errno in ADAPTER_GONE else 3


def _rfcomm_through(adapter: str, address: tuple[str, int]) -> socket.socket:
    """A connection to address through adapter, set up again for up to
    CONNECT_WAIT seconds where the adapter tells EALREADY, e.g. setting up a
    link the printer asked for itself as it was switched on."""
    deadline = time.monotonic() + CONNECT_WAIT
    while True:
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        s.settimeout(CONNECT_WAIT)
        try:
            s.bind((adapter, 0))
            connect(s, address, classic=True)
            return s
        except OSError as e:
            s.close()
            if e.errno in NOT_PAIRED:
                raise backends.NotPaired(e.errno, e.strerror) from e
            if e.errno != errno.EALREADY or time.monotonic() + ALREADY_WAIT >= deadline:
                raise
        _pause(ALREADY_WAIT)


def ready_le(device: str):
    """Ready to connect to a printer on Bluetooth LE, as a status query gets
    before it locks the printer, which a job waits for meanwhile: its adapter
    searched for and no search of classic Bluetooth running, see _connected()."""
    kept = _kept.get(devices.lock_key(device))
    if kept is not None and not kept.broken:
        return
    # A search of classic Bluetooth searches Bluetooth LE too
    if not devices.classic_search.is_set():
        bluetooth.adapter_reaching(bt_address(device, 0)[0], devices.looked)
    after_classic_search()


def after_classic_search():
    """Wait while classic Bluetooth is searched, which a connection on Bluetooth
    LE set up meanwhile may fail as it ends, at most until that search ends."""
    waits = time.monotonic()
    while devices.classic_search.is_set():
        # One that waits for another search ends at most a search later
        ends = bluetooth.classic_ends or waits + 2 * bluetooth.search_seconds(bluetooth.CLASSIC_SEARCH, True)
        if time.monotonic() >= ends + SEARCH_ENDS:
            return
        _pause(GIVE_WAY_WITHIN)


def _pause(seconds: float):
    """Wait, giving way as connect() does."""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        if devices.gives_way() and devices.wanted():
            raise devices.GaveWay(errno.ECANCELED, 'gave way to another use of Bluetooth')
        time.sleep(min(left, GIVE_WAY_WITHIN))


# A job goes out on the network in pieces, each within TCP_WRITE_WAIT s
TCP_CHUNK = 16384
TCP_WRITE_WAIT = 15


class TcpLink:
    """A printer on the network, tcp://<host>[:<port>], port if left out, an
    IPv6 address in brackets. An answer comes on the connection it was asked
    on only."""

    late_answers = False

    def __init__(self, device: str, port: int, connect_wait: float):
        self.socket = reach.create_connection(devices.tcp_address(device, port), timeout=connect_wait)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def write(self, data: bytes):
        # The timeout of a read before counts for each piece
        self.socket.settimeout(TCP_WRITE_WAIT)
        for start in range(0, len(data), TCP_CHUNK):
            self.socket.sendall(data[start:start + TCP_CHUNK])

    def receive(self, wait: float) -> bytes:
        """What the printer sent within wait s, empty once it closed the
        connection; socket.timeout if nothing came."""
        self.socket.settimeout(max(wait, 0.001))
        return self.socket.recv(256)

    def close(self):
        self.socket.close()


class RfcommPrinter(backends.Printer):
    """A printer on classic Bluetooth, bt://<MAC>[/<channel>], for the
    drivers that write a job and read its answers as on USB."""

    # In seconds
    read_timeout = 0.01
    write_timeout = 15.

    def __init__(self, device_specifier: str, channel: int = RFCOMM_CHANNEL):
        self.device = device_specifier
        self.s = kept_rfcomm(device_specifier, channel)

    def _write(self, data: bytes, timeout: float | None = None, request: bool = False):
        self.s.settimeout(self.write_timeout if timeout is None else timeout)
        self.s.sendall(data)

    def _read(self, length: int) -> bytes:
        self.s.settimeout(self.read_timeout)
        try:
            data = self.s.recv(length)
        except TimeoutError:
            return b''
        if not data:
            # Closed by the printer: nothing will come, unlike a read that timed out
            raise ConnectionResetError(errno.ECONNRESET, 'The printer closed the connection')
        return data

    def _dispose(self):
        release(self.device, self.s)


class RfcommLink:
    """A kept connection over classic Bluetooth to bt://<MAC>[/<channel>],
    on channel where it names none, read and written like a socket. Broken
    once the printer closed it or it dropped, e.g. as the printer switched
    itself off."""

    def __init__(self, device: str, channel: int):
        self.device, self.channel, self.timeout = device, channel, None
        self._open()
        # Dropped; in use; last given back, 0 before; when it is closed
        # unused; whether the next send is the first of a job, see sending();
        # whether the printer answered since it was handed out
        self.broken, self.busy, self.used, self.timer, self.again = False, False, 0.0, None, False
        self.answered = False

    def _open(self):
        self.s = rfcomm(self.device, self.channel)

    def settimeout(self, timeout: float):
        self.timeout = timeout
        self.s.settimeout(timeout)

    def sendall(self, data: bytes):
        try:
            if self.again and data:
                data = data[_first_send(self, lambda: self.s.send(data)):]
            self.s.sendall(data)
        except OSError as e:
            if _drops(e):
                self.broken = True
            raise

    def recv(self, size: int) -> bytes:
        try:
            data = self.s.recv(size)
        except OSError as e:
            if _drops(e):
                self.broken = True
            raise
        if data:
            self.answered = True
        else:
            self.broken = True
        return data

    def discard(self):
        """Drop what the printer sent that was not read, e.g. a late answer,
        so that it is not taken for the next one."""
        for _ in range(DISCARD_READS):
            if self.broken or not select.select([self.s], [], [], 0)[0]:
                return
            try:
                self.broken = not self.s.recv(4096)
            except OSError:
                self.broken = True

    def close(self):
        self.s.close()


class UsbLink:
    """A printer on USB or shared over USB/IP, read and written like a
    socket, e.g. a Niimbot B1, which takes the same packets there as on
    Bluetooth."""

    def __init__(self, device: str):
        self.printer = backends.open_printer(device)
        self.timeout = CONNECT_WAIT

    def settimeout(self, timeout: float):
        self.timeout = timeout

    def sendall(self, data: bytes, timeout: float | None = None, request: bool = False):
        """Write data within timeout seconds, the printer's own write
        timeout if None, whatever timeout its reads have; request, see
        backends.Printer.write()."""
        if timeout is None:
            self.printer.write(data)
        elif request:
            self.printer.write(data, timeout, request=True)
        else:
            self.printer.write(data, timeout)

    def recv(self, size: int) -> bytes:
        deadline = time.monotonic() + self.timeout
        while not (data := self._read(size, deadline)):
            if time.monotonic() >= deadline:
                raise socket.timeout('no answer')
        return data

    def _read(self, size: int, deadline: float) -> bytes:
        # usblp blocks a read until the printer answers: read once it has
        if isinstance(self.printer, backends.KernelPrinter):
            ready, _, _ = select.select([self.printer.dev], [], [], max(0.0, deadline - time.monotonic()))
            return os.read(self.printer.dev, size) if ready else b''
        return self.printer.read(size)

    def close(self):
        self.printer.dispose()


# Seconds a read for a report sent unread waits beyond a poll of the endpoint (bInterval ms on full speed),
# after a late answer as long as Supvan's KatasymbolEditor waits for it
HID_UNREAD_WAIT, HID_LATE_WAIT = 0.002, 0.3


class HidLink(UsbLink):
    """A printer on USB that answers requests in reports of size bytes on its HID interface, e.g. a Supvan T50,
    without a report ID, as PyUSB writes and reads them, see backends.UsbHidPrinter."""

    def __init__(self, device: str, size: int):
        super().__init__(device)
        # Whether an answer did not come in time, which may still come, and whether reports may have come
        # unread otherwise: before the first request, and after several, which may be answered more than once
        self.size, self.late, self.stale = size, False, True
        self.unread_wait = getattr(self.printer.read_dev, 'bInterval', 0) / 1000 + HID_UNREAD_WAIT

    def request(self, data: bytes, drop: bool = True):
        """Write data in reports, the last one padded with zeros; with drop after dropping what came unread, see
        late and stale."""
        if drop and (self.late or self.stale):
            self.discard()
        for i in range(0, len(data), self.size):
            self.printer.write(data[i:i + self.size].ljust(self.size, b'\x00'))
        self.stale = len(data) > self.size

    def answer(self, wait: float) -> bytes:
        """The next report the printer sends within wait seconds, b'' if none:
        late then, also where the caller passed over one that came before."""
        deadline = time.monotonic() + wait
        while not (report := self.printer.report(deadline - time.monotonic())):
            if time.monotonic() >= deadline:
                self.late = True
                return b''
        return report

    def discard(self):
        """Drop the reports sent unread, each waited a poll of the endpoint, after a late answer HID_LATE_WAIT."""
        wait, self.late = HID_LATE_WAIT if self.late else self.unread_wait, False
        if self.printer.report(wait):
            backends.discard(lambda: self.printer.report(self.unread_wait))


class HungUp(ConnectionResetError):
    """A serial port that hung up, e.g. as its printer was unplugged: told
    as a printer that closed the connection."""

    def __init__(self):
        super().__init__(errno.ECONNRESET, 'the serial port hung up')


class SerialLink:
    """A printer on a serial port, serial:///dev/ttyACM<N> as Linux names
    one on USB, read and written like a socket: raw at 115200 baud 8N1,
    with DTR and RTS on. A read ends empty once it hung up, a write raises
    HungUp."""

    # Seconds a write may take where none is given, whatever an answer may take
    write_timeout = 15.

    def __init__(self, device: str):
        import fcntl
        import termios
        import tty
        self.fd = os.open(device.removeprefix('serial://'), os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.device, self.timeout = device, CONNECT_WAIT
        try:
            mode = termios.tcgetattr(self.fd)
            tty.cfmakeraw(mode)
            mode[tty.CFLAG] &= ~(termios.CSTOPB | getattr(termios, 'CRTSCTS', 0))
            mode[tty.CFLAG] |= termios.CREAD | termios.CLOCAL
            mode[tty.ISPEED] = mode[tty.OSPEED] = termios.B115200
            termios.tcsetattr(self.fd, termios.TCSANOW, mode)
            try:
                fcntl.ioctl(self.fd, termios.TIOCMBIS, struct.pack('i', termios.TIOCM_DTR | termios.TIOCM_RTS))
            except OSError as e:
                # A port without these lines, e.g. a pseudo terminal
                if e.errno not in (errno.ENOTTY, errno.EINVAL):
                    raise
        except BaseException:
            os.close(self.fd)
            raise

    def settimeout(self, timeout: float):
        self.timeout = timeout

    def sendall(self, data: bytes, timeout: float | None = None, request: bool = False):
        # A request is written as any data: a part sent before the timeout stays in the queue of the port
        deadline = time.monotonic() + (self.write_timeout if timeout is None else timeout)
        while data:
            if not select.select([], [self.fd], [], max(0.0, deadline - time.monotonic()))[1]:
                raise socket.timeout('not sent')
            try:
                data = data[os.write(self.fd, data):]
            except BlockingIOError:
                pass
            except OSError as e:
                if e.errno == errno.EIO:
                    raise HungUp() from e
                raise

    def recv(self, size: int) -> bytes:
        deadline = time.monotonic() + self.timeout
        while select.select([self.fd], [], [], max(0.0, deadline - time.monotonic()))[0]:
            try:
                return os.read(self.fd, size)
            except BlockingIOError:
                pass
            except OSError as e:
                # Hanging up: EIO until the hang-up is through, then an end of file
                if e.errno == errno.EIO:
                    return b''
                raise
        raise socket.timeout('no answer')

    def queued(self) -> int:
        """Bytes the port holds that it did not send yet (TIOCOUTQ), HungUp
        once it hung up."""
        import fcntl
        import termios
        try:
            return struct.unpack('i', fcntl.ioctl(self.fd, termios.TIOCOUTQ, bytes(4)))[0]
        except OSError as e:
            if e.errno == errno.EIO:
                raise HungUp() from e
            raise

    def flush(self):
        """Drop what the port did not send yet (TCOFLUSH): closing it would
        wait up to 30 s (closing_wait) for the rest to drain, then drop it all
        the same. One that hung up has nothing left, another error is logged."""
        import termios
        try:
            termios.tcflush(self.fd, termios.TCOFLUSH)
        except termios.error as e:
            if e.args[0] != errno.EIO:
                logger.warning('The queue of %s was not flushed: %s', self.device, e.args[-1])

    def close(self, drop: bool = False):
        """With drop, what the port holds unsent is dropped first, see
        flush(); else the close sends it."""
        try:
            if drop:
                self.flush()
        finally:
            os.close(self.fd)


def usb_link(device: str):
    """A printer on USB or shared over USB/IP, read and written like a
    socket: through the kernel's serial port where it is one, so that it is
    not taken from the kernel's driver, else as UsbLink."""
    tty = backends.serial_tty(device) if device.startswith('usb://') else None
    return SerialLink(f'serial://{tty}') if tty else UsbLink(device)


# Bluetooth LE: the attribute protocol on its own L2CAP channel. Packets are
# written to a characteristic and answered with notifications, as
# niimbluelib talks to a Niimbot B1. No pairing is needed.
ATT_CID = 4
ATT_MTU = 247
# The errors of a printer that wants to be paired: insufficient
# authentication, encryption key size and encryption
NOT_PAIRED_ATT = (0x05, 0x0c, 0x0f)
# Asked for on its link then: medium security of the kernel, encrypted with
# the keys of a pairing (SOL_BLUETOOTH, BT_SECURITY, struct bt_security)
SOL_BLUETOOTH, BT_SECURITY, ENCRYPTED = 274, 4, bytes([2, 0])
CLIENT_CONFIGURATION = 0x2902


def _forget_printer(key: str):
    """A printer forgotten, e.g. removed from the settings: guessed afresh,
    and the adapters read again at its first miss."""
    if key.startswith('bt://'):
        mac, _ = bt_address(key, 0)
        bluetooth.removed(mac)
        _read_again.pop(mac, None)


devices.forgetting.append(_forget_printer)
# What a connection is refused with where no device answered at the address,
# also as the controller gave it up (HCI 0x16) or was refused
NO_DEVICE = (errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ECONNABORTED, errno.ECONNREFUSED)
# Seconds the response to a write request that did not come in time is waited for before the next one,
# else as long as a write may: a response tells not which it answers
LATE_RESPONSE_WAIT = 0.3


class LeLink:
    """A printer on Bluetooth LE, read and written like a socket: what is
    sent is written to the characteristic, what is received are the
    notifications of notify, the same characteristic if None. Raises error
    where the printer refuses a request, missing (error if None) where it has
    no such characteristic, no_answer where it closes the connection.
    random_too: one whose kind of address no search told is tried with its
    public and its random address in turn, once each time, a job with both,
    and connected with the one that reached it from then on, see
    bluetooth.guess_random(). write_requests: written with requests the
    printer answers, not with commands. others: further pairs of a
    characteristic and notify, the first the printer has taken."""

    def __init__(self, device: str, characteristic: bytes, notify: bytes | None = None, *, error, no_answer,
                 missing=None, random_too: bool = False, write_requests: bool = False, others: tuple = ()):
        self.mac, _ = bt_address(device, 0)
        self.random_too, self.missed, self.write_requests, self.others = random_too, False, write_requests, others
        self.device, self.characteristic, self.notify = device, characteristic, notify
        self.error, self.no_answer, self.missing, self.timeout = error, no_answer, missing or error, None
        if not hasattr(socket, 'BDADDR_LE_PUBLIC'):
            raise devices.NoBluetoothLe('Python before 3.14 opens no L2CAP connection of Bluetooth LE')
        # Dropped, e.g. by a printer switched off; in use; last used; when
        # it is closed unused; whether the next send is the first of a job,
        # see sending(); whether the printer answered since it was handed out
        self.broken, self.busy, self.used, self.timer, self.again = False, False, 0.0, None, False
        self.answered = False
        # What a driver keeps with the connection, e.g. whether the printer
        # asked to pause; one with reopened() is told so, see _open()
        self.kept = {}
        self._open()

    def _open(self):
        # Whether the response to a write request is owed, see _write(), and whether it did not come at all
        self.mtu, self.unread, self.owed, self.unresponsive = 23, b'', False, False
        # Opened again in place, see _first_send()
        for kept in self.kept.values():
            getattr(kept, 'reopened', lambda: None)()
        self.s = self._connected()
        try:
            told = self._ask(0x02, struct.pack('<H', ATT_MTU))
            self.mtu = min(ATT_MTU, struct.unpack('<H', told[:2])[0])
            pairs = ((self.characteristic, self.notify), *self.others)
            found = self._characteristics({uuid for uuid in pairs[0] if uuid is not None})
            pair = next((pair for pair in pairs if all(uuid is None or uuid in found for uuid in pair)), None)
            if pair is None:
                missed = next(uuid for uuid in pairs[0] if uuid is not None and uuid not in found)
                raise self.missing(f'no characteristic {missed[::-1].hex()} on Bluetooth LE')
            self.characteristic, self.notify = pair
            self.value, end = found[self.characteristic]
            self.notified = self.value
            if self.notify is not None and self.notify != self.characteristic:
                self.notified, end = found[self.notify]
            self._ask(0x12, struct.pack('<HH', self._configuration(self.notified, end), 1))
        except (OSError, self.error, self.no_answer, self.missing):
            self.s.close()
            raise

    def _connected(self) -> socket.socket:
        """A connection to the printer at the kind of address a search heard;
        a job tries the other kind too where a guess at it reached none, see
        random_too."""
        try:
            return self._connected_once()
        except OSError:
            if not (self.missed and getattr(_job, 'sent', None) is not None):
                raise
        return self._connected_once()

    def _connected_once(self) -> socket.socket:
        """A connection through the adapter that heard or reached the printer,
        only that one; where none did or it is gone, through each in turn. No
        search is waited for, as the printer is locked."""
        self.missed, self.kind_tried = False, (False, False)
        heard = bluetooth.adapter_reaching(self.mac, devices.looked, wait=0)
        known = heard != socket.BDADDR_ANY
        # One a search heard it through since first
        adapters = [heard] if known else _le_order(bluetooth.adapter_for(self.mac), set())
        errors, tried = [], set()
        while adapters:
            adapter = adapters.pop(0)
            tried.add(adapter)
            try:
                s = self._through(adapter)
            except devices.GaveWay:
                raise
            except OSError as e:
                errors.append((adapter, e))
                if _gone(adapter, e):
                    _forget_adapter(self.mac, adapter)
                    heard = bluetooth.adapter_for(self.mac)
                    adapters = _le_order(heard, tried)
                continue
            _read_again.pop(self.mac, None)
            # Unless a search heard it best through another one meanwhile
            if adapter != socket.BDADDR_ANY and bluetooth.adapter_for(self.mac) in (heard, adapter):
                bluetooth.reached(self.mac, adapter)
            return s
        # Through an adapter that is gone, the printer was not tried
        if any(e.errno in NO_DEVICE and not _gone(adapter, e) for adapter, e in errors):
            self._reached_none(*self.kind_tried)
        told = _first_told([e for _, e in errors])
        # None reached it: e.g. one switched on since they were read, not each time
        now = time.monotonic()
        if not known and _told_rank(told) > 1 and now >= _read_again.get(self.mac, now):
            _read_again[self.mac] = now + bluetooth.ADAPTERS_KEPT
            bluetooth.forget_adapters()
        raise told

    def _kind(self) -> tuple[bool, bool]:
        """Whether the printer's kind of address is guessed, and whether it is random."""
        random = bluetooth.random_address(self.mac)
        guessed = random is None and self.random_too
        return guessed, bluetooth.guess_random(self.mac) if guessed else bool(random)

    def _through(self, adapter: str) -> socket.socket:
        """A connection through adapter, set up once more where it could
        not, e.g. as a search on it ended: Linux tells ENOSYS."""
        for again in (False, True):
            s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
            s.settimeout(CONNECT_WAIT)
            try:
                s.bind((adapter, 0, ATT_CID, socket.BDADDR_LE_PUBLIC))
                after_classic_search()
                guessed, random = self.kind_tried = self._kind()
                connect(s, (self.mac, 0, ATT_CID, socket.BDADDR_LE_RANDOM if random else socket.BDADDR_LE_PUBLIC))
                if guessed:
                    bluetooth.note_random(self.mac, random, guessed=True)
                return s
            except TimeoutError as e:
                s.close()
                # Not advertising, e.g. switched off: as classic Bluetooth
                # tells of a printer it cannot page
                raise OSError(errno.EHOSTDOWN, 'Host is down') from e
            except OSError as e:
                s.close()
                if e.errno != errno.ENOSYS or again:
                    raise
            except BaseException:
                s.close()
                raise

    def _reached_none(self, guessed: bool, random: bool):
        # The other kind next, while none reached it yet
        if guessed:
            bluetooth.missed(self.mac, random)
            self.missed = True

    def _ask(self, op: int, data: bytes, keep: bool = False) -> bytes | None:
        """The answer to an attribute request, None if the printer has no
        such attribute. Its own request for the MTU is answered meanwhile,
        with keep its notifications kept for recv()."""
        self._send(bytes([op]) + data)
        encrypted = False
        while True:
            pdu = self._recv()
            if not pdu:
                raise self.no_answer('the printer closed the connection')
            if pdu[0] == op + 1:
                return pdu[1:]
            if pdu[0] == 0x01:
                if pdu[4:5] == b'\x0a':
                    return None
                if pdu[4] in NOT_PAIRED_ATT and not encrypted:
                    encrypted = True
                    try:
                        # Once more on an encrypted link, e.g. of a printer paired since
                        self.s.setsockopt(SOL_BLUETOOTH, BT_SECURITY, ENCRYPTED)
                    except OSError:
                        # e.g. EINVAL, as secure as the kernel makes it: told as below
                        pass
                    else:
                        self._send(bytes([op]) + data)
                        continue
                if pdu[4] in NOT_PAIRED_ATT:
                    raise backends.NotPaired(errno.EACCES, f'attribute error 0x{pdu[4]:02x} on 0x{op:02x}, not paired')
                raise self.error(f'attribute error 0x{pdu[4]:02x} on 0x{op:02x}')
            if keep and (told := self._notified(pdu)) is not None:
                self.unread += told
            self._other(pdu)

    def _notified(self, pdu: bytes) -> bytes | None:
        """What a notification or indication of the characteristic the
        printer answers on tells, None for another PDU."""
        if pdu[0] in (0x1b, 0x1d) and struct.unpack_from('<H', pdu, 1)[0] == self.notified:
            return pdu[3:]
        return None

    def _other(self, pdu: bytes):
        if pdu[0] == 0x02:
            self._send(bytes([0x03]) + struct.pack('<H', ATT_MTU))
        elif pdu[0] == 0x1d:
            self._send(b'\x1e')

    def _send(self, pdu: bytes):
        try:
            self.s.send(pdu)
        except OSError as e:
            if _drops(e):
                self.broken = True
            raise

    def _recv(self) -> bytes:
        """An attribute PDU, b'' once the connection dropped."""
        try:
            pdu = self.s.recv(ATT_MTU)
        except OSError as e:
            if _drops(e):
                self.broken = True
            raise
        if not pdu:
            self.broken = True
        return pdu

    def _characteristics(self, wanted: set[bytes]) -> dict[bytes, tuple[int, int]]:
        """The value handle and the last handle of the descriptors of the first characteristic of each UUID, read
        until those wanted and a declaration after each came."""
        declared, start = [], 1
        while start <= 0xffff:
            answer = self._ask(0x08, struct.pack('<HHH', start, 0xffff, 0x2803))
            if answer is None:
                break
            n = answer[0]
            for i in range(1, len(answer), n):
                handle, _, at = struct.unpack_from('<HBH', answer, i)
                declared.append((handle, at, answer[i + 5:i + n]))
                start = handle + 1
            if wanted <= {uuid for _, _, uuid in declared[:-1]}:
                break
        found = {}
        for i, (_, at, uuid) in enumerate(declared):
            found.setdefault(uuid, (at, declared[i + 1][0] - 1 if i + 1 < len(declared) else 0xffff))
        return found

    def _configuration(self, value: int, end: int) -> int:
        """The handle that turns the notifications of a characteristic on."""
        start = value + 1
        while start <= end:
            answer = self._ask(0x04, struct.pack('<HH', start, end))
            if answer is None:
                break
            size = 4 if answer[0] == 1 else 18
            for i in range(1, len(answer), size):
                handle = struct.unpack_from('<H', answer, i)[0]
                if size == 4 and struct.unpack_from('<H', answer, i + 2)[0] == CLIENT_CONFIGURATION:
                    return handle
                start = handle + 1
        raise self.missing('no notifications of the characteristic')

    def settimeout(self, timeout: float):
        self.timeout = timeout
        self.s.settimeout(timeout)

    def sendall(self, data: bytes):
        # In pieces the MTU takes, without an answer unless write_requests
        if self.again and data:
            _first_send(self, lambda: self._write(data[:self.mtu - 3]))
            data = data[self.mtu - 3:]
        piece = self.mtu - 3
        for i in range(0, len(data), piece):
            self._write(data[i:i + piece])

    def _write(self, piece: bytes):
        if self.write_requests:
            if self.unresponsive:
                raise self.no_answer('no response to a write request before')
            if self.owed:
                self._late_response()
            # An answer notified before the write was answered is kept
            try:
                written = self._ask(0x12, struct.pack('<H', self.value) + piece, keep=True)
            except (TimeoutError, self.no_answer) as e:
                # As a write command tells it: one that dropped by its errno, see _first_send()
                if self.broken:
                    raise OSError(errno.ENOTCONN, 'the printer closed the connection') from e
                if isinstance(e, self.no_answer):
                    raise
                self.owed = True
                raise self.no_answer('no answer to a write request') from e
            if written is None:
                raise self.error('attribute error 0x0a on 0x12')
            return
        self._send(bytes([0x52]) + struct.pack('<H', self.value) + piece)

    def _late_response(self):
        """Drop the response owed to a write request, or its error, within as long as a write may take; else the
        printer does not answer on this connection, which is closed once given back."""
        deadline = time.monotonic() + max(LATE_RESPONSE_WAIT, self.timeout or 0)
        try:
            while self.owed and (left := deadline - time.monotonic()) > 0:
                self.s.settimeout(left)
                try:
                    pdu = self._recv()
                except TimeoutError:
                    break
                if not pdu:
                    break
                if (told := self._notified(pdu)) is not None:
                    self.unread += told
                self._responded(pdu)
                self._other(pdu)
        finally:
            self.s.settimeout(self.timeout)
        if self.broken:
            raise OSError(errno.ENOTCONN, 'the printer closed the connection')
        if self.owed:
            self.unresponsive = self.broken = True
            raise self.no_answer('no response to a write request')

    def _responded(self, pdu: bytes):
        """Note that the response owed came, or its error."""
        if pdu[0] in (0x13, 0x01):
            self.owed = False

    def recv(self, size: int) -> bytes:
        while not self.unread:
            pdu = self._recv()
            if not pdu:
                return b''
            if (told := self._notified(pdu)) is not None:
                self.unread = told
            self._responded(pdu)
            self._other(pdu)
        data, self.unread = self.unread[:size], self.unread[size:]
        self.answered = True
        return data

    def close(self):
        self.s.close()


# Connections over Bluetooth are kept: a Niimbot B1 beeps when one opens and
# when it closes, not at what goes over it. Closed after KEEP_UNUSED seconds
# unused, so that the phone app can connect to the printer, and KEEP_SAVING
# seconds after each use where it saves energy, see devices.saves_energy():
# a print asks the printer first, its job then takes the same connection.
KEEP_UNUSED = 60
KEEP_SAVING = 5
# Seconds before a printer is connected again once a kept connection to it
# was closed: the kernel refuses a new one while it closes the last one, up
# to about 3 s on classic Bluetooth
REOPEN_WAIT = 4
# The connections kept, by device
_kept: dict[str, LeLink | RfcommLink] = {}
# When the label designer last closed one, by device
_closed: dict[str, float] = {}
_kept_lock = threading.Lock()
# The job this thread sends, see sending()
_job = threading.local()


class Job:
    """The kept connections handed out again for a job, and those opened for
    it, e.g. by a driver that connects again itself, see sending()."""

    def __init__(self):
        self.links: list[LeLink | RfcommLink] = []
        self.opened: list[LeLink | RfcommLink] = []
        # Whether it went out before the printer answered, see unanswered()
        self.unanswered = False

    def dropped(self) -> bool:
        """Whether one dropped before the printer answered anything on it for
        this job, e.g. as it was switched off and on again before the job and
        the kernel told so only once the job went out, nor on one opened
        since. Never for a job that went out unanswered."""
        return (not self.unanswered and any(link.broken and not link.answered for link in self.links)
                and not any(link.answered for link in self.opened))


def unanswered():
    """Tell the job sent meanwhile, see sending(), that it goes out before
    the printer answered anything for it, e.g. to one that answers no
    status request: it may print a part of it before its connection drops."""
    sent = getattr(_job, 'sent', None)
    if sent is not None:
        sent.unanswered = True


@contextlib.contextmanager
def sending():
    """While a job is sent: a kept connection handed out again that its
    first send finds dropped is opened once more, nothing went out yet, e.g.
    as the printer was switched off and on meanwhile. Yields the Job."""
    _job.sent = Job()
    try:
        yield _job.sent
    finally:
        _job.sent = None


def _drops(e: OSError) -> bool:
    """Whether e tells that a connection dropped: any error but a timeout of
    the socket, also the kernel's as the link supervision timed out."""
    return not isinstance(e, TimeoutError) or e.errno is not None


def _first_send(link: LeLink | RfcommLink, send):
    """send() as the first send of a job on link, again on the link opened
    once more where it dropped."""
    link.again = False
    try:
        return send()
    except OSError as e:
        if e.errno not in devices.DROPPED:
            raise
        logger.info('Connecting to %s again, the connection dropped: %s', link.device, e)
    link.broken = True
    link.s.close()
    link._open()
    link.broken = False
    if link.timeout is not None:
        link.s.settimeout(link.timeout)
    return send()


def _hung_up(s) -> bool:
    """Whether the kernel tells the connection s dropped, without reading
    what came on it meanwhile, e.g. a late answer."""
    poll = select.poll()
    poll.register(s, select.POLLIN)
    return any(events & select.POLLHUP for _, events in poll.poll(0))


def _kept_link(device: str, opened, fits, reused=None):
    """The kept connection to a printer, opened() if there is none, it dropped
    or it fits not, e.g. one kept for another driver, reused(link) before one
    is handed out again; one user at a time has it, see release()."""
    key = devices.lock_key(device)
    with _kept_lock:
        s = _kept.pop(key, None)
        other = s is not None and not fits(s)
        if s is not None and not s.broken:
            s.broken = other or _hung_up(s.s)
        if s is not None and not s.broken and reused is not None:
            reused(s)
        if s is not None and not s.broken:
            sent = getattr(_job, 'sent', None)
            _kept[key], s.busy, s.again = s, True, sent is not None
            # An answer counts for the whole job, also one before this handout
            if sent is None or not (s in sent.links or s in sent.opened):
                s.answered = False
                if sent is not None:
                    sent.links.append(s)
            return s
    dropped = s is not None and not other
    if s is not None:
        s.close()
    if other:
        # Closed as one unused, see REOPEN_WAIT
        _closed[key] = time.monotonic()
    try:
        if (closed := _closed.get(key)) is not None:
            _pause(closed + REOPEN_WAIT - time.monotonic())
        s = opened()
    except devices.GaveWay as e:
        if not dropped:
            raise
        # E.g. as the printer was switched off, see devices.DROPPED
        raise OSError(errno.ENOTCONN, 'the printer closed the connection') from e
    with _kept_lock:
        _kept[key], s.busy = s, True
    sent = getattr(_job, 'sent', None)
    if sent is not None:
        sent.opened.append(s)
    return s


def kept_le(device: str, characteristic: bytes, notify: bytes | None = None, *, error, no_answer,
            missing=None, random_too: bool = False, write_requests: bool = False, others: tuple = ()) -> LeLink:
    """The kept connection to a printer on Bluetooth LE, see LeLink: one kept on characteristics of others or
    written otherwise opened anew."""
    def fits(s) -> bool:
        return isinstance(s, LeLink) and s.write_requests == write_requests \
            and (s.characteristic, s.notify) in ((characteristic, notify), *others)
    return _kept_link(device, lambda: LeLink(device, characteristic, notify, error=error, no_answer=no_answer,
                                             missing=missing, random_too=random_too, write_requests=write_requests,
                                             others=others),
                      fits)


def kept_rfcomm(device: str, channel: int) -> RfcommLink:
    """The kept connection to a printer on classic Bluetooth, see
    RfcommLink, without what it received unread."""
    return _kept_link(device, lambda: RfcommLink(device, channel), lambda s: isinstance(s, RfcommLink),
                      RfcommLink.discard)


def release(device: str, s: LeLink | RfcommLink):
    """Give a kept connection back, see KEEP_UNUSED."""
    key = devices.lock_key(device)
    with _kept_lock:
        s.busy, s.used = False, time.monotonic()
        if not s.broken:
            _close_in_time(key, s)
            return
        if _kept.get(key) is s:
            del _kept[key]
    s.close()


def saving_changed():
    """Close the kept connections unused in time where their printer saves
    energy since, also without another use, see devices.saving_energy."""
    with _kept_lock:
        for key, s in _kept.items():
            if not s.busy:
                _close_in_time(key, s)


def _close_in_time(key: str, s: LeLink | RfcommLink):
    # Sooner where the printer saves energy since the timer started
    keep = _kept_unused(s.device)
    if s.timer is None or s.timer.at > s.used + keep:
        if s.timer is not None:
            s.timer.cancel()
        s.timer = _closing(key, s, max(0.0, s.used + keep - time.monotonic()))


def _kept_unused(device: str) -> float:
    return KEEP_SAVING if devices.saves_energy(device) else KEEP_UNUSED


def release_le(device: str, s: LeLink):
    release(device, s)


def _closing(key: str, s: LeLink | RfcommLink, after: float) -> threading.Timer:
    timer = threading.Timer(after, lambda: _close_unused(key, s, timer))
    timer.daemon, timer.at = True, time.monotonic() + after
    timer.start()
    return timer


def _close_unused(key: str, s: LeLink | RfcommLink, timer: threading.Timer):
    with _kept_lock:
        # One release() replaced as it fired leaves the link to the new one
        if s.timer is not timer:
            return
        s.timer = None
        if _kept.get(key) is not s:
            return
        keep, unused = _kept_unused(s.device), time.monotonic() - s.used
        if s.busy or unused < keep:
            s.timer = _closing(key, s, keep if s.busy else keep - unused)
            return
        del _kept[key]
        _closed[key] = time.monotonic()
    s.close()
