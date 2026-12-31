"""Printers plugged into another device that shares them over USB/IP, e.g., a
Raspberry Pi or an ESP32 next to the printer, as
usbip://<host>[:<port>][/<bus ID>]. The label designer imports the printer
itself, by the protocol Linux describes in
Documentation/usb/usbip_protocol.rst, and talks to its printer interface: no
kernel module, root or device passed to a container. Standard library only."""

import errno
import logging
import re
import socket
import struct
import threading
import time

from . import reach

logger = logging.getLogger(__name__)

PORT = 3240
VERSION = 0x0111
OP_REQ_DEVLIST, OP_REP_DEVLIST = 0x8005, 0x0005
OP_REQ_IMPORT, OP_REP_IMPORT = 0x8003, 0x0003
CMD_SUBMIT, CMD_UNLINK, RET_SUBMIT, RET_UNLINK = 1, 2, 3, 4
OUT, IN = 0, 1
# The flag Linux sets in the transfer_flags of a request that reads
URB_DIR_IN = 0x0200
# Answers to an import: the device is used by another client, or not shared
ST_NA, ST_DEV_BUSY, ST_NODEV = 0x01, 0x02, 0x04
# Status of a transfer of a device that is gone (Linux error numbers)
GONE = (-19, -108)  # ENODEV, ESHUTDOWN

# Path, bus ID, bus and device number, speed, vendor, product, release,
# class, subclass, protocol, configuration, configurations, interfaces
DEVICE = struct.Struct('>256s32sIIIHHHBBBBBB')
INTERFACE = struct.Struct('>BBBx')
OP = struct.Struct('>HHI')
# Command, sequence number, device, direction, endpoint and the 28 bytes
# that depend on the command
HEADER = struct.Struct('>IIIII28s')
# transfer_flags, length, start_frame, number_of_packets, interval, setup
SUBMIT = struct.Struct('>IiiiI8s')

PRINTER_CLASS = 7
GET_DEVICE_ID = 0
# Printer protocols in the order they are taken: bidirectional, then
# unidirectional and IEEE 1284.4. IPP over USB (4) is left to others.
PROTOCOLS = (2, 1, 3)

CONNECT_TIMEOUT = 5
CONTROL_TIMEOUT = 5
# The list of shared devices and the import of a printer together, also
# for a host that answers a byte now and then
HANDSHAKE_TIMEOUT = 10
# Devices of a list that are looked at, a host shares a few
MAX_DEVICES = 32
# How long the device ID of a printer imported before and letting a
# printer go wait for another thread importing the printer
LOCK_WAIT = 0.5
# A printer that could not be reached is asked for its device ID again after
# so many seconds, the drivers each ask for it to find the model
UNREACHABLE_FOR = 5
# How long after its connection was given up a printer is imported again
# while the host tells it used: the host lets it go once it noticed. The
# pause between the tries doubles from RELEASE_PAUSE.
RELEASE_WAIT = 3
RELEASE_PAUSE = 0.05
# A read asks for this many bytes, a multiple of the packet size of every
# USB speed. A write sends up to WRITE_SIZE bytes at a time.
READ_SIZE = 4096
WRITE_SIZE = 16384
# A connection that hears nothing is checked after KEEPALIVE seconds
KEEPALIVE = 30
# A host that acknowledges no data for USER_TIMEOUT seconds is gone, e.g.,
# switched off; a printer taking data slowly does not delay acknowledgments
USER_TIMEOUT = 5

ADDRESS = re.compile(r'usbip://(?P<host>\[[0-9a-f:.]+\]|[a-z0-9.-]+)(:(?P<port>\d{1,5}))?(/(?P<busid>[0-9.-]+))?/?', re.IGNORECASE)


class Unsent(OSError):
    """A write that sent nothing: the late error of a request before it gave
    the connection up, see SharedPrinter.write()."""


class NotShared(OSError):
    """The host shares no device at the bus ID asked for."""


def is_address(device) -> bool:
    return isinstance(device, str) and device.strip().lower().startswith('usbip://')


def parse(address: str) -> tuple[str, int, str]:
    """Host, port and bus ID of a shared printer, the bus ID empty for the
    printer the host shares."""
    match = ADDRESS.fullmatch(address.strip())
    if not match:
        raise ValueError(f'Not a USB/IP address: {address}')
    return match['host'].strip('[]').lower(), int(match['port'] or PORT), match['busid'] or ''


def key(address: str) -> str:
    """The same name for every spelling of the address."""
    host, port, busid = parse(address)
    return f"usbip://{f'[{host}]' if ':' in host else host}:{port}" + (f'/{busid}' if busid else '')


def _connect(host: str, port: int, timeout: float, deadline: float | None = None) -> socket.socket:
    connection = reach.create_connection((host, port), timeout=timeout, deadline=deadline)
    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return connection


def _receive(connection: socket.socket, size: int, until=None, deadline: float | None = None) -> bytes:
    """Exactly size bytes. Timeouts are waited out until until() is true.
    With deadline, by that time.monotonic() at the latest."""
    data = b''
    while len(data) < size:
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(errno.ETIMEDOUT, 'The host took too long to answer')
            connection.settimeout(left)
        try:
            chunk = connection.recv(size - len(data))
        except TimeoutError as e:
            # Only a timeout of the socket has no errno, ETIMEDOUT of the
            # kernel ends the connection
            if e.errno is not None or until is None or until():
                raise
            continue
        if not chunk:
            raise OSError(errno.ENODEV, 'The host closed the connection to the printer')
        data += chunk
    return data


def _text(field: bytes) -> str:
    return field.split(b'\0', 1)[0].decode('ascii', 'replace')


def _deadline(deadline: float | None) -> float:
    return time.monotonic() + HANDSHAKE_TIMEOUT if deadline is None else deadline


def shared_devices(host: str, port: int = PORT, timeout: float = CONNECT_TIMEOUT, deadline: float | None = None) -> list[dict]:
    """The devices a host shares that no client uses: their bus ID, vendor,
    product, class and the classes of their interfaces. The first
    MAX_DEVICES, by HANDSHAKE_TIMEOUT or the time.monotonic() deadline."""
    deadline = _deadline(deadline)
    with _connect(host, port, timeout, deadline) as connection:
        connection.sendall(OP.pack(VERSION, OP_REQ_DEVLIST, 0))
        _, code, status = OP.unpack(_receive(connection, OP.size, deadline=deadline))
        if code != OP_REP_DEVLIST or status:
            raise OSError(errno.EPROTO, f'{host} did not list its devices')
        count, = struct.unpack('>I', _receive(connection, 4, deadline=deadline))
        found = []
        for _ in range(min(count, MAX_DEVICES)):
            record = DEVICE.unpack(_receive(connection, DEVICE.size, deadline=deadline))
            classes = [INTERFACE.unpack(_receive(connection, INTERFACE.size, deadline=deadline))[0] for _ in range(record[13])]
            found.append({'busid': _text(record[1]), 'vendor': record[5], 'product': record[6],
                          'device_class': record[8], 'interface_classes': classes})
        return found


def _printer_busid(host: str, port: int, timeout: float, deadline: float, ids: tuple[int, int] | None = None) -> str:
    """The bus ID of the printer the host shares first, see _first_printer()."""
    return _first_printer(host, shared_devices(host, port, timeout, deadline), ids)


def _first_printer(host: str, shared: list[dict], ids: tuple[int, int] | None = None) -> str:
    """The bus ID of the first printer of the devices the host shares, with
    ids of those vendor and product ids only, NotShared where it shares none."""
    printers = [device for device in shared if PRINTER_CLASS in (device['device_class'], *device['interface_classes'])]
    if not printers:
        # Linux lists a device it has not configured without interfaces,
        # whether it is a printer shows once it is imported
        printers = [device for device in shared if not device['device_class'] and not device['interface_classes']]
    if ids is not None:
        printers = [device for device in printers if (device['vendor'], device['product']) == ids]
        if not printers:
            raise NotShared(errno.ENODEV, f'{host} shares no printer of the one it shared before')
    if not printers:
        raise OSError(errno.ENODEV, f'{host} shares no printer')
    if len(printers) > 1:
        logger.info('%s shares %d printers, using the one at %s', host, len(printers), printers[0]['busid'])
    return printers[0]['busid']


def _interfaces(descriptor: bytes, guess: bool) -> list[dict]:
    """The interfaces of a configuration descriptor with their bulk endpoints
    out and in. With guess, a side without a bulk endpoint takes the first
    endpoint of its direction listed as control, as a QL-810W in its standby
    lists them."""
    interfaces, current, at = [], None, 0
    while at + 2 <= len(descriptor):
        length, kind = descriptor[at], descriptor[at + 1]
        if length < 2:
            break
        part = descriptor[at:at + length]
        if kind == 4 and length >= 9 and len(part) >= 8:
            current = {'number': part[2], 'alt': part[3], 'class': part[5], 'protocol': part[7], 'out': None, 'in': None}
            interfaces.append(current)
        elif kind == 5 and length >= 7 and len(part) >= 4 and current is not None:
            side = 'in' if part[2] & 0x80 else 'out'
            if part[3] & 3 == 2:
                current[side] = part[2] & 0x0F
            elif guess and not part[3] & 3 and part[2] & 0x0F and current[side] is None:
                current[side] = part[2] & 0x0F
        at += length
    return interfaces


def _printer_interface(descriptor: bytes) -> tuple[int, int, int, int | None]:
    """Number and alternate setting of the printer interface of a
    configuration descriptor, and its bulk endpoints out and in (None for a
    printer that only takes data). Where no printer interface lists a bulk
    endpoint out, endpoints listed as control are taken by their direction,
    as a printer interface has bulk endpoints only."""
    for guess in (False, True):
        printers = [i for i in _interfaces(descriptor, guess)
                    if i['class'] == PRINTER_CLASS and i['protocol'] in PROTOCOLS and i['out'] is not None]
        if printers:
            chosen = min(printers, key=lambda i: PROTOCOLS.index(i['protocol']))
            return chosen['number'], chosen['alt'], chosen['out'], chosen['in']
    raise OSError(errno.ENODEV, 'The shared device is no printer')


class SharedPrinter:
    """The printer interface of an imported printer. A job is read while it
    is written, so reads and writes may come from two threads; an own thread
    takes the answers of the host."""

    def __init__(self, address: str, timeout: float = CONNECT_TIMEOUT, busid: str = '', deadline: float | None = None,
                 ids: tuple[int, int] | None = None):
        host, port, named = parse(address)
        # By the time.monotonic() deadline where it comes before HANDSHAKE_TIMEOUT
        deadline = _deadline(None) if deadline is None else min(deadline, _deadline(None))
        self.busid = busid = busid or named or _printer_busid(host, port, timeout, deadline, ids)
        # When the connection was given up, see _imported()
        self.given_up = None
        self._socket = _connect(host, port, timeout, deadline)
        self._lock = threading.Condition()
        self._send_lock, self._read_lock, self._write_lock = threading.Lock(), threading.Lock(), threading.Lock()
        # Direction and length of the transfers not answered yet, answers not taken yet
        self._pending, self._answers = {}, {}
        self._seqnum = 0
        self._reading = None
        # A request whose write timed out, still submitted, see write(), and
        # whether its answer was an error, taken by write() to give it up
        self._left = None
        self._left_failed = False
        self._unread = b''
        self._error = None
        self._closed = False
        try:
            self._import(host, busid, deadline)
            self._socket.settimeout(timeout)
            self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            for name, value in (('TCP_KEEPIDLE', KEEPALIVE), ('TCP_KEEPINTVL', 10), ('TCP_KEEPCNT', 3),
                                ('TCP_USER_TIMEOUT', USER_TIMEOUT * 1000)):
                if hasattr(socket, name):
                    self._socket.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
            threading.Thread(target=self._take_answers, name=f'usbip-{host}', daemon=True).start()
            self._set_up(deadline)
        except BaseException:
            self.close()
            raise

    def _import(self, host: str, busid: str, deadline: float):
        self._socket.sendall(OP.pack(VERSION, OP_REQ_IMPORT, 0) + busid.encode('ascii').ljust(32, b'\0')[:32])
        _, code, status = OP.unpack(_receive(self._socket, OP.size, deadline=deadline))
        if code != OP_REP_IMPORT:
            raise OSError(errno.EPROTO, f'{host} answered the import with {code:#x}')
        if status in (ST_NA, ST_DEV_BUSY):
            raise OSError(errno.EBUSY, f'The printer at {busid} of {host} is used by another client')
        if status:
            raise NotShared(errno.ENODEV, f'{host} shares no device at {busid}')
        record = DEVICE.unpack(_receive(self._socket, DEVICE.size, deadline=deadline))
        self.ids = record[5], record[6]
        self._device = record[2] << 16 | record[3]
        self._configuration = record[11]

    def _set_up(self, deadline: float):
        """Find the printer interface, set it up where the host has not, and
        read its IEEE 1284 device ID, which names the model."""
        def control(*request):
            return self._control(*request, timeout=min(CONTROL_TIMEOUT, max(0.0, deadline - time.monotonic())))
        head = control(0x80, 6, 0x0200, 0, 9)
        if len(head) < 9:
            raise OSError(errno.EPROTO, 'The printer sent no configuration')
        descriptor = control(0x80, 6, 0x0200, 0, struct.unpack_from('<H', head, 2)[0])
        number, alt, self._out, self._in = _printer_interface(descriptor)
        if not self._configuration:
            control(0x00, 9, descriptor[5], 0, 0)
        if alt:
            control(0x01, 11, alt, number, 0)
        answer = control(0xA1, GET_DEVICE_ID, 0, number << 8 | alt, 1023)
        length = int.from_bytes(answer[:2], 'big')
        self.device_id = answer[2:max(2, min(length, len(answer)))].decode('ascii', 'replace')

    @property
    def broken(self) -> bool:
        """Whether the connection failed or is closed, or the request left
        over was answered with an error, which gives it up, see write()."""
        # Without the lock the transfers hold, asked on every status poll. The
        # flag last: _wait() sets it before it takes the answer away.
        left = self._left
        answer = self._answers.get(left) if left is not None else None
        return self._error is not None or self._closed or bool(answer and answer[0]) or self._left_failed

    def _submit(self, endpoint: int, direction: int, length: int, data: bytes = b'', setup: bytes = bytes(8)) -> int:
        with self._lock:
            self._check()
            self._seqnum += 1
            seqnum = self._seqnum
            self._pending[seqnum] = (direction, length)
        command = SUBMIT.pack(URB_DIR_IN if direction == IN else 0, length, 0, 0, 0, setup)
        try:
            with self._send_lock:
                self._socket.sendall(HEADER.pack(CMD_SUBMIT, seqnum, self._device, direction, endpoint, command) + data)
        except OSError as e:
            self._fail(e)
            raise
        return seqnum

    def _check(self):
        # A new error each time, a shared one would collect the tracebacks
        # of every thread that raised it
        if self._error is not None:
            raise OSError(self._error.errno, self._error.strerror)
        if self._closed:
            raise OSError(errno.ENODEV, 'The connection to the printer is closed')

    def _wait(self, seqnum: int, timeout: float) -> tuple[int, bytes] | None:
        """Status and data of a transfer, None if it took longer than timeout."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while seqnum not in self._answers:
                self._check()
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._lock.wait(left)
            if seqnum == self._left and self._answers[seqnum][0]:
                self._left_failed = True
            return self._answers.pop(seqnum)

    def _take_answers(self):
        try:
            while True:
                command, seqnum, _, _, _, rest = HEADER.unpack(_receive(self._socket, HEADER.size, lambda: self._closed))
                status, length = struct.unpack_from('>ii', rest)
                if command not in (RET_SUBMIT, RET_UNLINK):
                    raise OSError(errno.EPROTO, f'Unknown answer {command:#x} of the host')
                with self._lock:
                    direction, asked = self._pending.get(seqnum, (None, 0))
                data = b''
                if command == RET_SUBMIT and direction == IN and length > 0:
                    if length > asked:
                        raise OSError(errno.EPROTO, f'The host sent {length} bytes for {asked}')
                    data = _receive(self._socket, length, lambda: self._closed)
                with self._lock:
                    self._pending.pop(seqnum, None)
                    self._answers[seqnum] = (status, data)
                    self._lock.notify_all()
        except OSError as e:
            self._fail(e)

    def _fail(self, error: OSError):
        if not error.errno:
            # e.g., a socket timeout
            error = OSError(errno.ETIMEDOUT if isinstance(error, TimeoutError) else errno.ENODEV,
                            str(error) or 'The connection to the printer failed')
        with self._lock:
            if self._error is None and not self._closed:
                self._error = error
                self.given_up = time.monotonic()
                logger.info('The connection to the shared printer failed: %s', error)
            self._lock.notify_all()
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _control(self, request_type: int, request: int, value: int, index: int, length: int,
                 timeout: float = CONTROL_TIMEOUT) -> bytes:
        setup = struct.pack('<BBHHH', request_type, request, value, index, length)
        answer = self._wait(self._submit(0, IN if request_type & 0x80 else OUT, length, setup=setup), timeout)
        if answer is None:
            self._fail(TimeoutError(errno.ETIMEDOUT, 'The printer did not answer a control request'))
            self._check()
        status, data = answer
        if status:
            raise OSError(errno.EIO, f'The printer refused control request {request} ({status})')
        return data

    def read(self, length: int, timeout: float) -> bytes:
        """Up to length bytes the printer sent, b'' if nothing came within
        timeout seconds. As with usblp, one read stays submitted until the
        printer answers it, also between reads: a canceled read loses its
        answer with some hosts."""
        if self._in is None:
            return b''
        with self._read_lock:
            if not self._unread:
                if self._reading is None:
                    self._reading = self._submit(self._in, IN, READ_SIZE)
                answer = self._wait(self._reading, timeout)
                if answer is None:
                    return b''
                self._reading = None
                status, self._unread = answer
                if status:
                    self._unread = b''
                    raise self._transfer_error(status, 'Reading from the printer')
            data, self._unread = self._unread[:length], self._unread[length:]
            return data

    def write(self, data: bytes, timeout: float, request: bool = False):
        """Write data, raising TimeoutError if the printer did not take it
        within timeout seconds. A request of one transfer, e.g. for the
        status, stays submitted then: the printer may take it whole later,
        the next write waits for it first."""
        deadline = time.monotonic() + timeout
        with self._write_lock:
            if self._left is not None:
                answer = self._wait(self._left, max(0.0, deadline - time.monotonic()))
                # Answered, also with an error: no later write waits for it
                if answer is not None:
                    self._left = None
                try:
                    self._written(answer, request)
                except OSError as e:
                    if answer is None:
                        raise
                    raise Unsent(e.errno, e.strerror) from e
            for start in range(0, len(data), WRITE_SIZE):
                piece = data[start:start + WRITE_SIZE]
                seqnum = self._submit(self._out, OUT, len(piece), piece)
                answer = self._wait(seqnum, max(0.0, deadline - time.monotonic()))
                if answer is None and request and len(data) <= WRITE_SIZE:
                    self._left = seqnum
                self._written(answer, request and self._left == seqnum)

    def _written(self, answer: tuple[int, bytes] | None, request: bool):
        """Raise where a transfer was not answered in time or failed."""
        if answer is None:
            if not request:
                # The host still has the data, the connection cannot be used further
                self._fail(TimeoutError(errno.ETIMEDOUT, 'The printer did not take the data in time'))
            raise TimeoutError('The printer did not take the data in time')
        if answer[0]:
            raise self._transfer_error(answer[0], 'Writing to the printer', written=True)

    def _transfer_error(self, status: int, what: str, written: bool = False) -> OSError:
        error = (OSError(errno.ENODEV, f'{what} failed, the printer is gone ({status})') if status in GONE
                 else OSError(errno.EIO, f'{what} failed ({status})'))
        if written or status in GONE:
            # The host closes the connection, the next one imports the printer
            # again. It resets the printer, which may hold a part of a write.
            self._fail(error)
        return error

    def close(self):
        with self._lock:
            self._closed = True
            if self.given_up is None:
                self.given_up = time.monotonic()
            self._lock.notify_all()
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._socket.close()


# The imported printers, by key(). A printer stays imported while the label
# designer runs: the host resets it when the connection closes (Linux's
# usbip-host does), and another client could take it meanwhile.
_printers: dict[str, SharedPrinter] = {}
# When each printer let go or given up was, its bus ID and its vendor and
# product ids, by key(), for an import right after, see _given_up()
_released: dict[str, tuple[float, str, tuple[int, int]]] = {}
_locks: dict[str, threading.RLock] = {}
_locks_lock = threading.Lock()
# Until when a printer is not asked for its device ID, by key()
_unreachable: dict[str, float] = {}
# The device ID of each printer at its last import, by key(): one that
# cannot be reached is still the model it was
_device_ids: dict[str, str] = {}


def _lock(name: str) -> threading.RLock:
    with _locks_lock:
        return _locks.setdefault(name, threading.RLock())


def connect(address: str, deadline: float | None = None) -> SharedPrinter:
    """The printer at address, imported anew if it is not yet or no longer,
    then by the time.monotonic() deadline where given, also where another
    thread imports it meanwhile."""
    name = key(address)
    lock = _lock(name)
    if not lock.acquire(timeout=-1 if deadline is None else max(0.0, deadline - time.monotonic())):
        raise TimeoutError(errno.ETIMEDOUT, 'Another import of the printer took too long')
    try:
        printer = _printers.get(name)
        if printer is None or printer.broken:
            if printer is not None:
                _let_go(name, printer)
            try:
                printer = _printers[name] = _imported(address, deadline)
            except (OSError, ValueError):
                # Its device ID is not asked for again a moment after, see
                # unreachable(): a request would wait for each import. Not by
                # one with a deadline, which may have ended it.
                if deadline is None:
                    _unreachable[name] = time.monotonic() + UNREACHABLE_FOR
                raise
            _device_ids[name] = printer.device_id
            # Imported again, no import waits for it any more, see _imported()
            for other, (_, busid, _) in list(_released.items()):
                if busid == printer.busid and parse(other)[:2] == parse(name)[:2]:
                    _released.pop(other, None)
        return printer
    finally:
        lock.release()


def _let_go(name: str, printer: SharedPrinter):
    """Close the printer and take it out of _printers, kept in _released."""
    printer.close()
    if _printers.get(name) is printer:
        # Python may let it go in between too, collecting a query of it
        _printers.pop(name, None)
    now = time.monotonic()
    for other, (given_up, _, _) in list(_released.items()):
        if given_up + RELEASE_WAIT < now:
            _released.pop(other, None)
    _released[name] = printer.given_up, printer.busid, printer.ids


def _given_up(address: str) -> list[tuple[float, str, tuple[int, int], bool]]:
    """The printers of the host at address let go or given up less than
    RELEASE_WAIT ago: when, their bus ID and ids, and whether under this
    spelling of the address. Of an address naming a bus ID the printer at
    that bus ID only."""
    host, port, busid = parse(address)
    name, now = key(address), time.monotonic()
    return [(*record, other == name) for other, record in list(_released.items())
            if parse(other)[:2] == (host, port) and now < record[0] + RELEASE_WAIT and busid in ('', record[1])]


def _imported(address: str, deadline: float | None = None) -> SharedPrinter:
    """The printer imported anew, by the time.monotonic() deadline where
    given. Until the host noticed that a printer was let go or given up, it
    tells it used and lists it no longer. Until RELEASE_WAIT after, that
    printer is imported again by its bus ID while the host tells it used.
    An address without a bus ID waits for the host to list a printer let go
    by another spelling again, so that it is the printer it shares first."""
    held = _given_up(address)
    if not held:
        return SharedPrinter(address, deadline=deadline)
    host, port, named = parse(address)
    mine = [record for record in held if named or record[3]]
    given_up, busid, ids, _ = max(mine or held)
    until = given_up + RELEASE_WAIT if deadline is None else min(given_up + RELEASE_WAIT, deadline)
    pause = RELEASE_PAUSE
    if not mine:
        while True:
            shared = shared_devices(host, port, deadline=deadline)
            if {record[1] for record in held} <= {device['busid'] for device in shared} or time.monotonic() + pause >= until:
                return SharedPrinter(address, busid=_first_printer(host, shared), deadline=deadline)
            time.sleep(pause)
            pause *= 2
    while True:
        try:
            return SharedPrinter(address, busid=busid, deadline=deadline)
        except NotShared:
            if named:
                raise
            # Shared at another bus ID meanwhile, e.g., plugged in again:
            # the same printer only, another one would get its jobs. It may
            # be listed only a moment later.
            try:
                return SharedPrinter(address, deadline=deadline, ids=ids)
            except NotShared:
                if time.monotonic() + pause >= until:
                    raise
        except OSError as e:
            if e.errno != errno.EBUSY or time.monotonic() + pause >= until:
                raise
        time.sleep(pause)
        pause *= 2


def connected(address: str) -> bool:
    """Whether the printer is imported and its connection works."""
    printer = _printers.get(key(address))
    return printer is not None and not printer.broken


def disconnect(address: str):
    """Let the printer go, e.g. one that was only asked what it is. The host
    resets it, as when the label designer stops. While another thread
    imports it, it is let go once that is done, the caller does not wait."""
    name = key(address)
    lock = _lock(name)

    def let_go():
        try:
            printer = _printers.get(name)
            if printer is not None:
                _let_go(name, printer)
        finally:
            lock.release()
    if lock.acquire(timeout=LOCK_WAIT):
        let_go()
    else:
        threading.Thread(target=lambda: lock.acquire() and let_go(), name=f'usbip-let-go-{name}', daemon=True).start()


def release(printer: SharedPrinter):
    """Close the connection if it failed and let the printer go, see
    _let_go(): the next connect() imports it again. While another thread
    imports it, that one lets it go."""
    if not printer.broken:
        return
    name = next((name for name, shared in list(_printers.items()) if shared is printer), None)
    lock = _lock(name) if name is not None else None
    if lock is None or not lock.acquire(blocking=False):
        printer.close()
        return
    try:
        _let_go(name, printer)
    finally:
        lock.release()


def unreachable(address: str) -> bool:
    """Whether the printer could not be reached a moment ago and is not
    imported meanwhile, see UNREACHABLE_FOR."""
    name = key(address)
    printer = _printers.get(name)
    return (printer is None or printer.broken) and time.monotonic() < _unreachable.get(name, 0)


def device_id(address: str) -> str:
    """The IEEE 1284 device ID of the printer, while it cannot be reached or
    another thread imports it the one it told at its last import, empty if
    it was never reached."""
    name = key(address)
    lock = _lock(name)
    # Held while it is tried, so that others wait for the answer instead of
    # trying too: a moment where it told one before, else for the import,
    # as the model would be taken from the configuration without it
    if not lock.acquire(timeout=LOCK_WAIT if name in _device_ids else HANDSHAKE_TIMEOUT + 2 * CONNECT_TIMEOUT):
        return _device_ids.get(name, '')
    try:
        if unreachable(address):
            return _device_ids.get(name, '')
        try:
            return connect(address).device_id
        except (OSError, ValueError) as e:
            logger.debug('No device ID of %s: %s', address, e)
            _unreachable[name] = time.monotonic() + UNREACHABLE_FOR
            return _device_ids.get(name, '')
    finally:
        lock.release()


def known_device_id(address: str) -> str:
    """The device ID the printer told at its last import, without asking it."""
    return _device_ids.get(key(address), '')


class Socket:
    """A shared printer with the interface of a socket, for drivers that talk
    to printers on the network and on USB alike."""

    def __init__(self, address: str, timeout: float):
        self._printer, self._timeout = connect(address), timeout

    def settimeout(self, timeout: float):
        self._timeout = timeout

    def recv(self, size: int) -> bytes:
        # A read may end with nothing, e.g., on a zero-length packet
        deadline = time.monotonic() + self._timeout
        while True:
            data = self._printer.read(size, max(0.0, deadline - time.monotonic()))
            if data:
                return data
            if time.monotonic() >= deadline:
                raise TimeoutError('The printer did not answer in time')

    def sendall(self, data: bytes):
        self._printer.write(data, self._timeout)

    def close(self):
        release(self._printer)
