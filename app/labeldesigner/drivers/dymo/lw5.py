"""The commands of DYMO's LabelWriter 550 series, as in DYMO's "LabelWriter
550 Series Printers Technical Reference Manual" (2021, here "the
reference"): a job between ESC s and ESC Q, each label as its index, ESC D
with its size and rows, and the 32 bytes of status the printer answers ESC A
with. After a label the printer takes no more of the job until its answer to
the ESC A after it was read, as https://thermal-label.github.io/labelwriter
(protocol/lw5-raster, MIT) found. The LabelWriter Wireless takes the same, as
minlux/dymon (protocol.md, MIT) recorded DYMO's software sending it on USB
and on the network."""

import contextlib
import itertools
import socket
import time

from .. import backends, devices, transports
from . import protocol

ESC = protocol.ESC
# Start of a job with its ID, u32 little-endian (p. 11)
START = ESC + b's'
# Text mode, the default (p. 11), and the density in % of the standard duty (p. 16)
TEXT_MODE = ESC + b'h'
DENSITY = ESC + b'C' + bytes([100])
# The index of the label that follows, u16 (p. 11)
INDEX = ESC + b'n'
# Its print data, 1 bit a dot aligned to dot 0 of the head (p. 12)
DATA = ESC + b'D' + b'\x01\x02'
# The feeds of the 450 to the printhead and to the tear bar (pp. 12 f.)
SHORT_FORM_FEED, FORM_FEED = protocol.SHORT_FORM_FEED, protocol.FORM_FEED
# End of a job, which gives the lock back (p. 13)
END = ESC + b'Q'
# The status request of the 450 with whether the printer is locked for a job
# of this host: no lock, the lock for a job, between the labels of one (p. 13)
HEARTBEAT, LOCK, BETWEEN = 0, 1, 2
REPLY = 32

# Byte 0 of the status (pp. 13 f.): idle, printing, an error, woken from
# standby, and its answer before it gave the lock, e.g. while another host has it
IDLE, PRINTING, ERROR, WOKE, NOT_GRANTED = 0, 1, 2, 4, 5
# Bytes of the printhead and of the roll (pp. 14 f.)
HEAD, BAY, VOLTAGE = 8, 10, 30
HOT = 1
TOO_LOW = 4
# The Wireless reads no roll, byte 15 tells it has no labels (minlux/dymon, doc/cmd_status.md)
WIRELESS_NO_LABELS = 15

OPEN_TEXT = 'The cover is open, close it'
NOT_IN_TEXT = 'The labels are not inserted properly, insert the roll again'
# The roll's chip tells the printer it is no DYMO roll (p. 7), it prints on none other
NOT_GENUINE_TEXT = 'The printer refuses this roll, it takes genuine DYMO labels only'
TOO_HOT_TEXT = 'The printer is too hot, let it cool down'
LOW_POWER_TEXT = 'The printer gets too little power, check its power supply'
NOT_ON_NETWORK = 'This printer has no network connection, connect it on USB'
NO_ANSWER = devices.NO_ANSWER
TEXTS = (OPEN_TEXT, NOT_IN_TEXT, NOT_GENUINE_TEXT, TOO_HOT_TEXT, LOW_POWER_TEXT, NOT_ON_NETWORK)
# The texts of the main bay status (p. 14 f.); low labels are none
BAY_TEXTS = {1: OPEN_TEXT, 2: protocol.NO_LABELS_TEXT, 3: NOT_IN_TEXT, 5: protocol.NO_LABELS_TEXT,
             9: protocol.JAM_TEXT, 10: NOT_GENUINE_TEXT}

# Port of raw printing of the 550 Turbo, the 5XL and the Wireless, and how
# long connecting may take
PORT = 9100
CONNECT_WAIT = 10
# Woken from standby or before it gives the lock, the printer drops print
# data: it is asked again every READY_POLL s for READY_WAIT s (minlux/dymon)
READY_WAIT = 5
READY_POLL = 0.25

# Waits for the printer to give the lock, see locked()
pause = time.sleep
_job_ids = itertools.count(1)


class Unanswered(protocol.NoAnswer):
    """The printer did not answer a label it was sent."""


class TcpConnection(transports.TcpLink):
    """The printer on the network, on its port of raw printing."""

    def read(self, wait: float) -> bytes:
        try:
            data = self.receive(wait)
        except socket.timeout:
            return b''
        if not data:
            raise ConnectionResetError('The printer closed the connection')
        return data


def connect(device: str):
    """The printer on the network, else through usblp or PyUSB as one of the
    450 series."""
    return TcpConnection(device, PORT, CONNECT_WAIT) if device.startswith('tcp://') else protocol.connect(device)


def start(job_id: int) -> bytes:
    return START + job_id.to_bytes(4, 'little') + TEXT_MODE + DENSITY


def label(rows: list[bytes], width: int, index: int) -> bytes:
    """One label of rows of packed dots, width bytes each, MSB at dot 0, 1
    printed, the first one printed first: its index, the number of rows and
    of dots across before them (ESC D, p. 12), the feed to the printhead
    after them."""
    return (INDEX + index.to_bytes(2, 'little') + DATA + len(rows).to_bytes(4, 'little') + (width * 8).to_bytes(4, 'little')
            + b''.join(rows) + SHORT_FORM_FEED)


def asking(lock: int) -> bytes:
    return protocol.STATUS + bytes([lock])


def errors(reply: bytes, wireless: bool = False) -> list[str]:
    """What the status tells is wrong, its error alone only where no other
    byte tells why."""
    found = [BAY_TEXTS[reply[BAY]]] if reply[BAY] in BAY_TEXTS else []
    if wireless and reply[WIRELESS_NO_LABELS] and protocol.NO_LABELS_TEXT not in found:
        found.append(protocol.NO_LABELS_TEXT)
    if reply[HEAD] == HOT:
        found.append(TOO_HOT_TEXT)
    if reply[VOLTAGE] & 0x0f == TOO_LOW:
        found.append(LOW_POWER_TEXT)
    return found or ([protocol.ERROR_TEXT] if reply[0] == ERROR else [])


def reply(c, wait: float, answers: int = 1) -> bytes:
    """The newest answer of 32 bytes the printer gave within wait s, empty
    if none: a late one may come with it, or before it, where answers is 2,
    it is waited for. On the network an answer may come in parts, usblp also
    tells empty packets."""
    deadline, got = time.monotonic() + wait, b''
    while True:
        if len(got) >= answers * REPLY and not len(got) % REPLY:
            # Any more that came with them are taken too, the network may close after them
            try:
                more = c.read(0)
            except ConnectionError:
                break
            if not more:
                break
        elif (left := deadline - time.monotonic()) > 0:
            more = c.read(left)
        else:
            break
        got += more
    whole = len(got) - len(got) % REPLY
    return got[whole - REPLY:whole] if whole else b''


def asked(c, key: str, lock: int) -> bytes:
    """The printer's answer to ESC A with the lock byte, NoAnswer if it gave
    none within protocol.ANSWER_WAIT s, the request outstanding then, see
    protocol.outstanding(). While one is, a status query sends none and
    takes its answer where it came; a job waits a while for it, as on the
    450, then asks afresh. On the network that answer cannot come on a new
    connection, it is asked afresh."""
    # Answers to wait for: the late one may come before the one asked for
    answers = 1
    if protocol.outstanding(key) and c.late_answers:
        # A job waits until the one before may be printed, as on the 450
        wait = protocol.CAME_WAIT if lock == HEARTBEAT else max(protocol.ANSWER_WAIT, protocol.printed_by(key) - time.monotonic())
        if late := reply(c, wait):
            protocol.taken(key, late[0] == IDLE)
            if lock == HEARTBEAT:
                return late
        elif lock == HEARTBEAT:
            raise protocol.NoAnswer('no answer to ESC A')
        else:
            answers = 2
    backends.discard(lambda: c.read(0))
    sent = time.monotonic()
    c.write(asking(lock))
    answer = reply(c, protocol.ANSWER_WAIT, answers)
    if not answer:
        protocol.left_unanswered(key, sent)
        raise protocol.NoAnswer('no answer to ESC A')
    # One idle has printed the job before
    protocol.taken(key, answer[0] == IDLE)
    return answer


def locked(c, key: str, before=None) -> bytes:
    """The printer's status as it gave this host the lock for a job: asked
    again while it woke from standby or before it gives it, for READY_WAIT s
    and while the job it was sent last may still print, see
    protocol.printing(); before() is called once the wait is for that job."""
    answer = asked(c, key, LOCK)
    ready = time.monotonic() + READY_WAIT
    deadline = max(ready, protocol.printed_by(key))
    while answer[0] in (WOKE, NOT_GRANTED) and time.monotonic() < deadline:
        if before and time.monotonic() >= ready:
            before()
            before = None
        pause(READY_POLL)
        woke = answer[0] == WOKE
        try:
            answer = asked(c, key, LOCK)
        except protocol.NoAnswer:
            # It may have given the lock while it woke
            if woke:
                with contextlib.suppress(OSError):
                    c.write(END)
            raise
    return answer


def job(c, key: str, labels: list[tuple[list[bytes], int]], wait: float, wireless: bool = False, started=None,
        before=None) -> str:
    """Print the labels, (rows, bytes per row) each, as one job: once the
    printer gave the lock, see locked() for before, each label's answer read
    before the next one is sent, within wait s, then the last fed to the tear
    bar. An empty string, else what the printer told is wrong, see errors();
    NoAnswer if it did not give the lock, Unanswered if it left a label
    unanswered. started(): called once it gave the lock."""
    answer = locked(c, key, before)
    if answer[0] == WOKE:
        # It may have given the lock while it woke
        c.write(END)
    if answer[0] in (WOKE, NOT_GRANTED):
        return devices.BRIEFLY_BUSY
    if problems := errors(answer, wireless):
        c.write(END)
        return problems[0]
    if started:
        started()
    c.write(start(next(_job_ids)))
    for index, (rows, width) in enumerate(labels, 1):
        c.write(label(rows, width, index) + asking(HEARTBEAT if index == len(labels) else BETWEEN))
        answer = reply(c, wait)
        if not answer:
            protocol.left_unanswered(key, time.monotonic())
            # The lock back where the printer still takes it
            with contextlib.suppress(OSError):
                c.write(END)
            raise Unanswered('no answer after a label')
        problems = errors(answer, wireless)
        # The roll ran out with the last label, which it printed where it tells no error
        if problems == [protocol.NO_LABELS_TEXT] and index == len(labels) and answer[0] != ERROR:
            break
        if problems:
            c.write(END)
            return problems[0]
    c.write(FORM_FEED + END)
    return ''
