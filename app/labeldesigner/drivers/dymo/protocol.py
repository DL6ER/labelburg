"""The raster commands of DYMO's LabelWriter 450 series, as in DYMO's
"LabelWriter 450 Series Printers Technical Reference Manual" (Rev. 10/09,
here "the reference") and its "LabelWriter SE450 Technical Reference"
(7/26/2010): each row of dots after SYN, the label length and the bytes of
a row before each label, a short form feed between labels and a form feed
after the last, and the status byte the printer answers ESC A with. The
same as https://thermal-label.github.io/labelwriter/protocol/lw-raster and
the DYMO parts of CUPS filter/rastertolabel.c (OpenPrinting, commit
24451a18) and of LPrint's lprint-dymo.c (commit 54f1c462) send."""

import os
import select
import time
from typing import NamedTuple

from .. import backends

ESC = b'\x1b'
# Reset all settings to their defaults (the reference, p. 17)
RESET = ESC + b'@'
# 300 x 300 dpi text speed mode and normal print density, both the default
# (p. 18 f.)
TEXT_SPEED = ESC + b'h'
NORMAL_DENSITY = ESC + b'e'
# A row of dots follows (p. 18)
SYN = b'\x16'
# Feed the next label into print position, the label printed stays partly
# inside; feed the last one to the tear bar (p. 16)
SHORT_FORM_FEED = ESC + b'G'
FORM_FEED = ESC + b'E'
# The roll of a Twin Turbo: ASCII 1 the left one, 2 the right one (p. 16)
SELECT_ROLL = ESC + b'q'
ROLLS = {'left': b'1', 'right': b'2'}
# Get the status byte (p. 17)
STATUS = ESC + b'A'

# How long the printer may take to answer ESC A, in s
ANSWER_WAIT = 2
# How long a status request left unanswered counts as outstanding: queries
# meanwhile send none, they only read whether its answer came
ASK_AGAIN = 20
# How long a read for an answer that came already takes at most, past the
# empty packets usblp tells
CAME_WAIT = 0.1
# How many times as long as estimated a printer may print a job before it
# answers what came after
SLOWER = 2
# A job goes to a printer on PyUSB in pieces: PyUSB gives up on a single
# write after 15 s
WRITE_CHUNK = 16384

# Bits of the status byte (p. 17): no labels, which also sets the error bit,
# labels jammed, and an error, e.g. a jam or a sequence it did not take. The
# SE450 tells no jam, the bit is reserved there (SE450 reference, GS S).
NO_LABELS = 0x20
JAM = 0x40
ERROR = 0x80
NO_LABELS_TEXT = 'No labels are in the printer'
JAM_TEXT = 'The labels are jammed, open the printer and pull them out'
ERROR_TEXT = 'The printer reports an error, switch it off and on'
TEXTS = (NO_LABELS_TEXT, JAM_TEXT, ERROR_TEXT)


class NoAnswer(TimeoutError):
    """The printer did not answer ESC A."""


def sync(head_bytes: int) -> bytes:
    """ESC characters one more than a row of the printhead takes, so that a
    printer waiting for the rest of a row, e.g. of a job broken off, takes
    the commands after them as commands again (the reference, p. 9; 57 on
    the SE450, SE450 reference, SYN)."""
    return ESC * (head_bytes + 1)


def request(head_bytes: int, roll: str | None = None) -> bytes:
    """ESC A after sync(), so that a printer left in the middle of a row
    takes it as a command (SE450 reference, SYN), after the roll of a Twin
    Turbo where roll is given: it tells the status of the roll selected."""
    return sync(head_bytes) + (SELECT_ROLL + ROLLS[roll] if roll else b'') + STATUS


def label(rows: list[bytes], width: int) -> bytes:
    """One label of rows of packed dots, width bytes each, MSB left, 1
    printed: the bytes of each row (ESC D, p. 15), the label length in rows,
    big-endian (ESC L, p. 16), and each row after SYN."""
    length = len(rows)
    return (ESC + b'D' + bytes([width]) + ESC + b'L' + bytes([length >> 8, length & 0xff])
            + b''.join(SYN + row for row in rows))


def job(labels: list[tuple[list[bytes], int]], head_bytes: int, short_feed: bool = True, roll: str | None = None) -> bytes:
    """The labels, (rows, bytes per row) each, as one job: a reset, the
    roll of a Twin Turbo where roll is given, and a short form feed between
    the labels where the printer takes it, else a form feed, as after the
    last one."""
    head = sync(head_bytes) + RESET + (SELECT_ROLL + ROLLS[roll] if roll else b'') + TEXT_SPEED + NORMAL_DENSITY
    feeds = [SHORT_FORM_FEED if short_feed else FORM_FEED] * (len(labels) - 1) + [FORM_FEED]
    return head + b''.join(label(rows, width) + feed for (rows, width), feed in zip(labels, feeds))


def errors(status: int, jam: bool = True) -> list[str]:
    """What the status byte tells is wrong, the error bit alone only where no
    other bit tells why. jam: whether the printer tells jams."""
    found = [text for bit, text in ((NO_LABELS, NO_LABELS_TEXT), (JAM, JAM_TEXT)) if status & bit and (jam or bit != JAM)]
    return found or ([ERROR_TEXT] if status & ERROR else [])


class Connection:
    """The printer through the printer interface of the kernel (usblp)."""

    # The bytes it took
    sent = 0
    # The bytes of its last answer that did not come yet, see whole()
    due = 0
    # An answer may come after the request it answers, see asked()
    late_answers = True

    def __init__(self, device: str):
        self.dev = os.open(device.removeprefix('file://'), os.O_RDWR)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        os.close(self.dev)

    def write(self, data: bytes):
        while data:
            taken = os.write(self.dev, data)
            self.sent, data = self.sent + taken, data[taken:]

    def read(self, wait: float) -> bytes:
        """What the printer sent within wait s, empty if nothing."""
        return os.read(self.dev, 64) if select.select([self.dev], [], [], wait)[0] else b''


class UsbConnection(Connection):
    """The printer through PyUSB, usb://<vendor>:<product>[/<serial>]."""

    def __init__(self, device: str):
        self.printer = backends.open_printer(device)

    def __exit__(self, *args):
        self.printer.dispose()

    def write(self, data: bytes):
        for start in range(0, len(data), WRITE_CHUNK):
            chunk = data[start:start + WRITE_CHUNK]
            try:
                self.printer.write(chunk)
            except TimeoutError:
                # PyUSB tells not how much of it went out, it may have taken some
                self.sent += 1
                raise
            self.sent += len(chunk)

    def read(self, wait: float) -> bytes:
        return self.printer.read(64)


def connect(device: str) -> Connection:
    return UsbConnection(device) if device.startswith('usb://') else Connection(device)


class Sent(NamedTuple):
    """A job a printer prints from its buffer: when it was sent, until when
    it prints it as estimated and by when at the latest, see printing()."""
    at: float
    until: float
    latest: float


# When each printer was asked the request it left unanswered, by the key
# status() is given
_asked: dict[str, float] = {}
# By the same key, the job each prints from its buffer
_printing: dict[str, Sent] = {}
# By the same key: True for a printer that answered once, False for one that
# was asked and never answered
_answered: dict[str, bool] = {}
# By the same key, the bytes a printer answers that answers fewer than expected, see whole()
_short: dict[str, int] = {}


def answer(c: Connection, deadline: float, size: int = 1, due: int = 0) -> bytes:
    """What the printer answered by the deadline, empty if nothing. size: the
    bytes it answers, each part after the first waited for ANSWER_WAIT s.
    due: the bytes still to come before them, read with them."""
    # usblp also tells empty USB packets, read until an answer comes
    reply = b''
    while (left := deadline - time.monotonic()) > 0:
        if part := c.read(left):
            reply += part
            if len(reply) >= due + size:
                break
            if len(reply) > due:
                deadline = time.monotonic() + ANSWER_WAIT
    return reply


def whole(c: Connection, key: str, deadline: float, size: int) -> bytes:
    """answer() of a printer that answers size bytes, from its first one on:
    those of the answer before that did not come in time are counted as
    c.due and left out. Empty where the bytes that came do not tell which
    are which. One that answers as many bytes too few twice is taken as one
    that answers so many, see _short, until it answers more."""
    if size == 1:
        return answer(c, deadline)
    if key in _short:
        reply = answer(c, deadline, _short[key])
        if len(reply) > _short[key]:
            del _short[key]
        return reply
    due = c.due
    reply = answer(c, deadline, size, due)
    c.due = max(due + size - len(reply), 0) if reply else due
    if due and len(reply) == size - due:
        _short[key] = len(reply)
        c.due = 0
        return reply
    return reply[due:] if not due or len(reply) >= due + size else b''


def _drop(c: Connection, key: str, size: int):
    """Drops what came before a request, no longer due then. A printer that
    left some answers more bytes than _short tells."""
    def read():
        came = c.read(0)
        if came and size > 1:
            c.due = max(c.due - len(came), 0)
            _short.pop(key, None)
        return came
    backends.discard(read)


def left_unanswered(key: str, sent: float):
    """Notes the status request sent to the printer of the key at sent as
    outstanding, see asked()."""
    _asked[key] = sent
    _answered.setdefault(key, False)


def printing(key: str, started: float, seconds: float):
    """The printer of the key prints the job it was just sent, which started
    at started, for seconds in all as estimated, SLOWER times as long at most."""
    _printing[key] = Sent(time.monotonic(), started + seconds, started + SLOWER * seconds)


def still_printing(key: str) -> bool:
    """Whether the printer of the key may still print the job it was sent
    last, see printing()."""
    return key in _printing and time.monotonic() < _printing[key].until


def printed_by(key: str) -> float:
    """When the printer of the key printed the job it was sent last at the latest."""
    return _printing[key].latest if key in _printing else 0.0


def outstanding(key: str) -> bool:
    """Whether a status request to the printer of the key is outstanding,
    see asked(): for ASK_AGAIN s, and while its answer may wait behind the
    job it was sent last, see printed_by()."""
    return key in _asked and time.monotonic() < max(_asked[key] + ASK_AGAIN, printed_by(key))


class Printing(Exception):
    """The printer may still print the job it was sent last, see polled()."""


def polled(key: str, ask):
    """ask(), a poll of the printer of the key. Printing while it may still
    print the job it was sent last: it is not asked while that is estimated
    to print, nor taken as not answering before it printed it at the latest."""
    if still_printing(key):
        raise Printing()
    try:
        return ask()
    except NoAnswer:
        if time.monotonic() < printed_by(key):
            raise Printing() from None
        raise


def asked(c: Connection, key: str, request: bytes, at: int, job: bool = False, fresh: bool = False,
          wait: float | None = None, drop: bool = True, fine=None, pause=time.sleep, size: int = 1) -> int:
    """The status byte at that index of the printer's answer to the
    request, NoAnswer if it did not answer within wait s, ANSWER_WAIT if
    not given. key, the printer's lock key: while a request it left
    unanswered is outstanding, none is sent. A job of one that answered
    waits for its answer, pauses until the job before is printed, see
    printing(), and asks afresh where only an answer from before that job
    came and fine(status). drop: whether what came before is dropped first,
    once per job on each way. size: the bytes of an answer, see whole()."""
    wait = ANSWER_WAIT if wait is None else wait
    if not fresh and outstanding(key):
        sent = _asked[key]
        # A read while the printer prints may stop its head, see labelmanager.protocol.printed()
        if job:
            _pause(key, pause)
        late = whole(c, key, time.monotonic() + CAME_WAIT, size)
        if not late and job and not never_answered(key):
            late = whole(c, key, max(time.monotonic() + wait, printed_by(key)), size)
        if not late:
            raise NoAnswer('no answer to ESC A')
        _taken(c, key, late, sent, job, size)
        if not job or key not in _printing or not (fine and fine(late[at])):
            return late[at]
    if job:
        _pause(key, pause)
    if drop:
        _drop(c, key, size)
    sent = time.monotonic()
    c.write(request)
    reply = whole(c, key, max(sent + wait, printed_by(key) if job else 0.0), size)
    if not reply:
        left_unanswered(key, sent)
        raise NoAnswer('no answer to ESC A')
    return _taken(c, key, reply, sent, False, size)[at]


def _pause(key: str, pause):
    """pause() while the printer of the key may still print the job it was
    sent last, for as long as that is estimated to print."""
    if time.monotonic() < printed_by(key):
        pause(max(_printing[key].until - time.monotonic(), 0.0))


def taken(key: str, printed: bool = False):
    """The printer of the key answered: none of its requests is outstanding.
    printed: whether it also printed the job it was sent last."""
    _asked.pop(key, None)
    _answered[key] = True
    if printed:
        _printing.pop(key, None)


def _taken(c: Connection, key: str, reply: bytes, sent: float, drop: bool, size: int = 1) -> bytes:
    """An answer of the printer to the request sent at sent, which it gives
    once it printed what came before. drop: whether what came after it is
    dropped."""
    taken(key)
    if key in _printing and sent >= _printing[key].at:
        del _printing[key]
    if drop:
        _drop(c, key, size)
    return reply


def status(c: Connection, key: str, head_bytes: int, roll: str | None = None, job: bool = False, **then) -> int:
    """The status byte of the printer, of the roll given of a Twin Turbo,
    see request(), the last of its answer, NoAnswer if it did not answer,
    see asked() for then."""
    return asked(c, key, request(head_bytes, roll), -1, job, **then)


def never_answered(key: str) -> bool:
    """Whether the printer of the key was asked and never answered."""
    return _answered.get(key) is False
