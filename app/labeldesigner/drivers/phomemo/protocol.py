"""The protocols of Phomemo's label printers, a dialect of ESC/POS: a header,
the label as one raster image (GS v 0) of rows of dots packed MSB first, 1
printed, and a footer, each family its own. Status queries 1f 11 <what> are
answered 1a <what> <value>.

Every byte is as the sources below send it, cited by their short names and
the file and line:

[PT] vivier/phomemo-tools, GPL-3.0, at 3020f43
[LB] Ladeburger/phomemo-tools, its fork, GPL-3.0, at cf99432
[PD] polskafan/phomemo_d30, MIT, at 1f90dbb
[TP] yaddran/thermal-print, GPL-3.0, at 73dd564
[PY] transcriptionstream/phomymo, no license file (README MIT, package.json ISC), at 1f58d3f
[OD] odensc/phomemo-d30-web-bluetooth, Apache-2.0, at 179a0da
[KN] Knightro63/phomemo, MIT, at 1c015d7"""

import errno
import fcntl
import logging
import socket
import struct
import termios
import time

from .. import transports

logger = logging.getLogger(__name__)

DOTS_PER_MM = 8

# Bluetooth LE: written to ff02 of service ff00, answered on ff03 ([PY]
# constants.js:113-115, [OD] index.js:250-254, [TP] Q30/config.js:18-22)
WRITE = struct.pack('<H', 0xff02)
NOTIFY = struct.pack('<H', 0xff03)
# Written in pieces of 128 bytes, 20 ms apart ([PY] constants.js:124-125)
LE_PIECE = 128
LE_PAUSE = 0.02
# Classic Bluetooth ([PT] cups/backend/phomemo.py:144-145)
CHANNEL = 1

# Seconds the battery is waited for once the paper and cover were told: on
# classic Bluetooth the answers may come apart
BATTERY_WAIT = 0.1
# Seconds sending a label may take, the printer takes it as fast as it
# prints, e.g. a 4 x 6 in label of 124 KB on an M421; also how long a serial
# port may hold the rest of a job without sending any of it, see _drain()
WRITE_WAIT = 30
# Seconds between the looks at what a serial port still holds of a job
DRAIN_PAUSE = 0.1
# Seconds the answers to status queries are waited for, twice the 500 ms
# [PY] waits for one (ble.js:394)
ANSWER_WAIT = 1.0
# A job is over once the printer was quiet this long, or told that it
# printed: closed earlier, the print stops ([PT] cups/backend/phomemo.py:174-198)
DONE_WAIT = 8.0
# Seconds a label is waited for at most, also where the printer keeps
# telling other things, e.g. its battery
PRINT_WAIT = 60.0

# The raster image: GS v 0, normal size, bytes per row and rows, 16 bit
# little endian ([PT] README.md:434-447, rastertopm110.py:85-96)
RASTER = b'\x1d\x76\x30\x00'

# M110, M120, M220, M421: speed 5 and density 10 as [PT] sends them, the media
# type, the label in one raster image, the footer ([PT] rastertopm110.py:64-100 and 117-121,
# README.md:482-508; one image on the M220: [PT] issue 13)
M110_HEADER = bytes.fromhex('1b4e0d05' '1b4e040a')
MEDIA = b'\x1f\x11'
# Labels with gaps, continuous paper ([PT] cups/drv/phomemo-m110.drv:71-72)
GAPS, CONTINUOUS = 0x0a, 0x0b
M110_FOOTER = bytes.fromhex('1ff00500' '1ff00300')

# D30, D35: sent before the image as by the app ([PD] print_text.py:71-72,
# [PT] rastertopd30.py:64-75, also on a D35: [PT] pull request 34)
D30_START = bytes.fromhex('1f112400' '1b40')
# Q30: ESC @ and the image ([TP] Q30/ble.js:213-235)
Q30_START = b'\x1b\x40'

# M02, M02 Pro, T02: ESC @, centered, 1f 11 02 04; images of at most 255 rows
# each; fed twice by 2 lines, then its battery, timer, firmware and serial
# number asked as by the app ([PT] README.md:424-460, tools/phomemo-filter.py:13-34)
M02_HEADER = bytes.fromhex('1b40' '1b6101' '1f110204')
M02_ROWS = 255
M02_FOOTER = bytes.fromhex('1b6402' '1b6402' '1f1108' '1f110e' '1f1107' '1f1109')

# Status queries and their answers ([TP] Q30/ble.js:86-140 and 177-187,
# [PY] ble.js:14-24 and 507-601)
ASK_BATTERY = b'\x1f\x11\x08'
ASK_PAPER = b'\x1f\x11\x11'
ASK_COVER = b'\x1f\x11\x12'
ANSWER = 0x1a
BATTERY, COVER, PAPER, RESULT, PRINTED = 0x04, 0x05, 0x06, 0x0b, 0x0f
NO_PAPER, COVER_OPEN, PRINT_FAILED, DONE = 0x88, 0x98, 0xb8, 0x0c
# Instead of a percentage while the battery runs low
LOW_BATTERY = {0xa4: 0, 0xa3: 3, 0xa2: 5, 0xa1: 10}
# Percent at which the label designer tells it runs low, as of a Nelko P21
LOW_PERCENT = 20
# The answers of three bytes, and the firmware of five, which are passed
# over whole; the others are left out where they may be longer ([PT]
# README.md:468-475)
SHORT = (0x03, BATTERY, COVER, PAPER, 0x09, RESULT, 0x0c, PRINTED, 0x17)
FIRMWARE, FIRMWARE_LENGTH = 0x07, 5

NO_LABELS = 'The printer has no labels'
OPEN = 'The cover of the printer is open'
FAILED = 'The printer reports a print error'


class PhomemoError(Exception):
    pass


class NoAnswer(PhomemoError, TimeoutError):
    pass


class NotPhomemo(PhomemoError):
    """A device on Bluetooth LE without the characteristics of a Phomemo printer."""


class Stalled(OSError):
    """The printer took no more of what was sent in time: of a job within
    WRITE_WAIT, of a status query on USB or a serial port within
    ANSWER_WAIT."""


class Busy(Exception):
    """The printer took no status query in time."""


class Closed(ConnectionResetError):
    """The printer closed the connection while a label was waited for, or
    its serial port hung up."""


def raster(rows: list[bytes]) -> bytes:
    """Rows of the same width as one raster image."""
    return RASTER + struct.pack('<HH', len(rows[0]), len(rows)) + b''.join(rows)


def m110_job(rows: list[bytes], media: int) -> bytes:
    return M110_HEADER + MEDIA + bytes([media]) + raster(rows) + M110_FOOTER


def d30_job(rows: list[bytes]) -> bytes:
    return D30_START + raster(rows)


def q30_job(rows: list[bytes]) -> bytes:
    return Q30_START + raster(rows)


def m02_job(rows: list[bytes]) -> bytes:
    blocks = (raster(rows[i:i + M02_ROWS]) for i in range(0, len(rows), M02_ROWS))
    return M02_HEADER + b''.join(blocks) + M02_FOOTER


def replies(data: bytes) -> tuple[list[tuple[int, int]], bytes]:
    """The answers of three bytes in what the printer sent, as (what, value),
    and the start of one not complete yet."""
    found, i = [], 0
    while (i := data.find(ANSWER, i)) >= 0:
        if len(data) - i < 3:
            return found, data[i:]
        if data[i + 1] == FIRMWARE:
            if len(data) - i < FIRMWARE_LENGTH:
                return found, data[i:]
            i += FIRMWARE_LENGTH
        elif data[i + 1] in SHORT:
            found.append((data[i + 1], data[i + 2]))
            i += 3
        else:
            i += 1
    return found, b''


def problem(what: int, value: int) -> str:
    """What keeps the printer from printing by one of its answers, or an
    empty string."""
    if what == PAPER and value == NO_PAPER:
        return NO_LABELS
    if what == COVER and value == COVER_OPEN:
        return OPEN
    if what == RESULT and value == PRINT_FAILED:
        return FAILED
    return ''


def errors(told: dict) -> list[str]:
    """What keeps the printer from printing, by its answers to state()."""
    return [message for what in (PAPER, COVER) if what in told and (message := problem(what, told[what]))]


def battery(value: int) -> tuple[int, bool] | None:
    """The battery in percent and whether it runs low, by its answer, None
    for a value that is none of them."""
    if value in LOW_BATTERY:
        return LOW_BATTERY[value], True
    return (value, value <= LOW_PERCENT) if value <= 100 else None


class Connection:
    """A printer on Bluetooth LE or classic Bluetooth, its connection kept,
    see transports.KEEP_UNUSED, on USB or on a serial port, written to and
    read from alike."""

    def __init__(self, device: str, le: bool = False):
        self.device, self.kept, self.received = device, device.startswith('bt://'), b''
        self.le = self.kept and le
        if self.le:
            self.s = transports.kept_le(device, WRITE, NOTIFY, error=PhomemoError, no_answer=NoAnswer, missing=NotPhomemo)
        elif self.kept:
            self.s = transports.kept_rfcomm(device, CHANNEL)
        elif device.startswith('serial://'):
            self.s = transports.SerialLink(device)
        else:
            self.s = transports.usb_link(device)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.kept:
            transports.release(self.device, self.s)
            return
        # However the job or status ended, closing would wait for what is left
        try:
            self.flush()
        finally:
            self.s.close()

    @property
    def answered(self) -> bool:
        """Whether the printer answered on its kept connection since it was
        handed out, see transports.Job."""
        return getattr(self.s, 'answered', False)

    def send(self, data: bytes):
        """Send a job, also the state queries before it, within WRITE_WAIT.
        Where the printer takes no more, the kept connection is broken: its
        rest would be taken for the next job."""
        self._send(data, WRITE_WAIT, False)

    def ask(self, query: bytes):
        """Send a status query within ANSWER_WAIT. Busy where the printer
        takes it not in time, on any link."""
        self._send(query, ANSWER_WAIT, True)

    def _send(self, data: bytes, wait: float, query: bool):
        self.s.settimeout(wait)
        try:
            if not self.kept:
                # A link on USB or a serial port takes it with the write
                if query:
                    self.s.sendall(data, wait, request=True)
                else:
                    self.s.sendall(data, wait)
                return
            if not self.le:
                self.s.sendall(data)
                return
            for i in range(0, len(data), LE_PIECE):
                self.s.sendall(data[i:i + LE_PIECE])
                time.sleep(LE_PAUSE)
        except OSError as e:
            # A tty takes no write once it hung up, e.g. the printer unplugged
            if e.errno == errno.EIO and getattr(self.s, 'fd', None) is not None:
                raise Closed(errno.ECONNRESET, 'the serial port hung up') from e
            # On a kept connection the socket's own timeout only, as
            # transports._drops() tells it; else also that of a transfer on USB
            if self.kept and (type(e) is not socket.timeout or e.errno is not None):
                raise
            if not isinstance(e, TimeoutError):
                raise
            # A kept connection may have taken a part, the next job's header would come after it
            if self.kept:
                self.s.broken = True
            if query:
                raise Busy('the printer took no status query') from e
            raise Stalled(errno.ETIMEDOUT, 'the printer took no more of the job') from e

    def flush(self):
        """Drop what a serial port did not send yet: closing it would wait up
        to 30 s for the rest to drain, then drop it all the same."""
        if (fd := getattr(self.s, 'fd', None)) is None:
            return
        try:
            termios.tcflush(fd, termios.TCOFLUSH)
        except termios.error as e:
            # Hung up (EIO), nothing is sent from it then either
            if e.args[0] != errno.EIO:
                logger.warning('The queue of %s was not flushed: %s', self.device, e.args[-1])

    def answers(self, wait: float) -> list[tuple[int, int]] | None:
        """The answers that came within wait seconds, as soon as some did,
        None once the printer closed the connection."""
        deadline = time.monotonic() + wait
        while True:
            self.s.settimeout(max(deadline - time.monotonic(), 0.01))
            try:
                data = self.s.recv(256)
            except socket.timeout:
                return []
            if not data:
                return None
            found, self.received = replies(self.received + data)
            if found or time.monotonic() >= deadline:
                return found


def _held(link) -> int:
    """Bytes a serial port holds that it did not send yet, as its tty tells
    them (TIOCOUTQ), see transports.SerialLink.fd; none on other links, a
    socket of Bluetooth answers it with its free space to send. Closed
    where the port hung up (EIO), any other error as it is."""
    fd = getattr(link, 'fd', None)
    if fd is None:
        return 0
    try:
        return struct.unpack('i', fcntl.ioctl(fd, termios.TIOCOUTQ, bytes(4)))[0]
    except OSError as e:
        # E.g. the printer switched off or unplugged
        if e.errno == errno.EIO:
            raise Closed(errno.ECONNRESET, 'the serial port hung up') from e
        raise


def connect(device: str, le: bool = False) -> Connection:
    return Connection(device, le)


def state(c: Connection, job: bool = False) -> dict:
    """What the printer tells of its paper, cover and battery, by what it
    answered, empty where it answers nothing. Waited for until it told of
    its paper and cover, at most ANSWER_WAIT, its battery is taken where it
    comes within BATTERY_WAIT after them. Answers left from before are read
    first. The queries of a job are written as the job, after one before.
    Of a status, NoAnswer where a serial port still holds the queries and
    nothing was told, Closed where it hung up meanwhile."""
    while c.answers(0.01):
        pass
    told, deadline = {}, time.monotonic() + ANSWER_WAIT
    for query in (ASK_PAPER, ASK_COVER, ASK_BATTERY):
        (c.send if job else c.ask)(query)
    while len(told) < 3 and (left := deadline - time.monotonic()) > 0:
        found = c.answers(left)
        if found is None:
            # A serial port hung up: the printer is gone, not ready
            if not job and getattr(c.s, 'fd', None) is not None:
                raise Closed(errno.ECONNRESET, 'the serial port hung up')
            break
        told.update((what, value) for what, value in found if what in (PAPER, COVER, BATTERY))
        if {PAPER, COVER} <= told.keys():
            deadline = min(deadline, time.monotonic() + BATTERY_WAIT)
    # A serial port queues them at once: still queued, the printer read not all of them
    if not job and not told and _held(c.s):
        raise NoAnswer('the printer took not all status queries and answered none')
    return told


def _wait(c: Connection, wait: float, bound: float | None = None) -> tuple[str, bool | None]:
    """Until the printer tells that it printed a label: ('', True), or an
    error: (it, False), or it is quiet for wait seconds: ('', False), or
    bound seconds, PRINT_WAIT if None, passed while it told other things:
    ('', None). Closed where the connection closed meanwhile."""
    deadline = time.monotonic() + (PRINT_WAIT if bound is None else bound)
    while (left := deadline - time.monotonic()) > 0:
        found = c.answers(min(wait, left))
        if found is None:
            raise Closed(errno.ECONNRESET, 'the printer closed the connection')
        if not found:
            return '', False
        error, done = _answer(found)
        if error or done:
            return error, done
    return '', None


def _answer(found: list[tuple[int, int]], done: bool = True) -> tuple[str, bool]:
    """The first of the answers that tells an error that keeps the printer
    from printing: (it, False), or, with done, that it printed a label:
    ('', True); ('', False) where none does."""
    for what, value in found:
        if message := problem(what, value):
            return message, False
        if done and what == PRINTED and value == DONE:
            return '', True
    return '', False


def _drain(c: Connection) -> str:
    """Until a serial port sent all of the job, see _held(): empty, or the
    error the printer tells meanwhile, e.g. that its cover is open, and
    Stalled where it sent none of the rest for WRITE_WAIT. It ends where
    the port hung up: nothing is left to send then."""
    try:
        left, deadline = _held(c.s), time.monotonic() + WRITE_WAIT
        while left:
            found = c.answers(DRAIN_PAUSE)
            if found is None:
                raise Closed(errno.ECONNRESET, 'the serial port hung up')
            # A printed label told meanwhile may be a late answer of the one before
            if error := _answer(found, done=False)[0]:
                return error
            now = _held(c.s)
            # A long label sent as slowly as it prints is not cut
            if now < left:
                deadline = time.monotonic() + WRITE_WAIT
            elif time.monotonic() >= deadline:
                raise Stalled(errno.ETIMEDOUT, 'the printer took none of the rest of the job')
            left = now
    except Closed:
        pass
    return ''


def print_labels(c: Connection, jobs: list[bytes], printed, seconds: list[float] | None = None) -> str:
    """Print the jobs one after the other, each once the printer told that
    it printed the one before. A printer that tells it of none gets them one
    after the other and is waited for at the end; one that told other
    things until PRINT_WAIT gets each after that once it printed the one
    before by its print time in seconds, the last one is waited for as
    the first, so that the connection stays while it may still print. An
    empty string when all were printed, else the error the printer
    reports. printed(n) is called with the labels printed. A connection
    that closes once the last label was written counts as printed, before
    that the rest fails with Closed. On a serial port the job is over once
    the port sent all of it, see _drain()."""
    return _labels(c, jobs, printed, seconds) or _drain(c)


def _labels(c: Connection, jobs: list[bytes], printed, seconds: list[float] | None) -> str:
    """The jobs printed, see print_labels(), a serial port not drained."""
    tells, quiet, paced = True, False, False
    for i, job in enumerate(jobs):
        c.send(job)
        pace = seconds[i] if seconds else DONE_WAIT
        try:
            if paced and i + 1 < len(jobs):
                error, told = _wait(c, pace, pace)
            else:
                error, told = _wait(c, DONE_WAIT if tells or paced else 0.01)
        except Closed:
            printed(i + 1)
            if i + 1 < len(jobs):
                raise
            return ''
        if error:
            return error
        # Waited for until it was quiet after this label
        if told is None:
            paced = True
        elif not paced:
            quiet, tells = tells and not told, told
        printed(i + 1)
    if tells or quiet or paced:
        return ''
    try:
        error, _ = _wait(c, DONE_WAIT)
    except Closed:
        return ''
    return error
