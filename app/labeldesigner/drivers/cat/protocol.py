"""The protocol of the small thermal printers on Bluetooth LE called cat
printers, e.g. the GB01 or the MX06: a label as Cat-Printer prints an image
(https://github.com/NaitLee/Cat-Printer, GPL-3.0, its printer_lib/commander.py
CC0-1.0, cited as commander.py and printer.py), the state the printer
answers as kitty-printer (https://github.com/NaitLee/kitty-printer,
common/cat-protocol.ts, CC0-1.0) and TiMini-Print
(https://github.com/Dejniel/TiMini-Print, Apache-2.0) read it. Packets are
51 78 <command> <0, 1 in answers> <length, 2 bytes LE> <data> <CRC-8> ff."""

import struct
import time

from .. import transports

# 384 dots across the printhead (Cat-Printer printer_lib/models.py:15), on
# 4.8 cm, 203.2 dpi (kitty-printer common/constants.ts:11)
HEAD = 384
DPI = 203
# Written to AE01, answered as notifications of AE02 (printer.py:295-296,
# kitty-printer common/constants.ts:7-8), as the attribute protocol writes
# 16-bit UUIDs
WRITE = struct.pack('<H', 0xae01)
NOTIFY = struct.pack('<H', 0xae02)

# As Cat-Printer prints an image: speed 32 (printer.py:291), energy 0x4000
# (printer.py:708, server.py:82 and 205), speed 8 and 128 dots of paper after
# it (printer.py:466-471)
SPEED = 32
ENERGY = 0x4000
FINISH_SPEED = 8
FEED = 128

# Written in pieces of 200 bytes, 0.02 s apart; while the printer asks to
# pause, writing waits and looks again every 0.2 s (printer.py:293 and 420-428)
PIECE = 200
PIECE_PAUSE = 0.02
PAUSED_POLL = 0.2
# Seconds the printer may take to answer, and to ask to go on after a pause
ANSWER_WAIT = 3
RESUME_WAIT = 30
# Seconds a write may take
WRITE_WAIT = 10

# The flow control the printer notifies: 51 78 ae 01 01 00 10 70 ff pauses,
# the same with 00 goes on (commander.py:75-76, TiMini-Print
# timiniprint/printing/runtime/tiny.py:26-31)
FLOW = 0xae
# The bits of the state the printer notifies (kitty-printer common/cat-protocol.ts:89-96,
# 122, 154-156, TiMini-Print timiniprint/protocol/families/v5g.py:36-41): 10 pauses
# as flow control does, a low battery is only told, as by kitty-printer
NO_PAPER, COVER_OPEN, OVERHEATED, LOW_POWER, PAUSED = 0x01, 0x02, 0x04, 0x08, 0x10
ERRORS = {
    NO_PAPER: 'The printer has no paper',
    COVER_OPEN: 'The cover of the printer is open',
    OVERHEATED: 'The printer is too hot, let it cool down',
}


class CatError(Exception):
    pass


class NoAnswer(CatError, TimeoutError):
    pass


class NotCat(CatError):
    """A printer without the characteristics of cat printers."""


def _crc8_of(byte: int) -> int:
    for _ in range(8):
        byte = ((byte << 1) ^ 0x07) & 0xff if byte & 0x80 else byte << 1
    return byte


# CRC-8 with the polynomial 0x07, the table of commander.py:10-40
_CRC8 = bytes(_crc8_of(i) for i in range(256))


def crc8(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc = _CRC8[crc ^ byte]
    return crc


def packet(command: int, data: bytes, answer: int = 0) -> bytes:
    """commander.py:78-86, the length in 2 bytes as TiMini-Print
    timiniprint/protocol/packet.py:91-100 writes it."""
    return bytes([0x51, 0x78, command, answer]) + struct.pack('<H', len(data)) + data + bytes([crc8(data), 0xff])


# commander.py:88-127 and 133-154
STATE = packet(0xa3, b'\x00')
# The start of a GB03, which takes the newer form (models.py:52-53)
START_NEW = b'\x12' + STATE
# Cat-Printer names it setting 200 dpi, TiMini-Print darkness 2 of 5
# (timiniprint/protocol/_prefixed_commands.py:7-10)
DPI_200 = packet(0xa4, bytes([50]))
APPLY_ENERGY = packet(0xbe, b'\x01')
UPDATE = packet(0xa9, b'\x00')
LATTICE_START = packet(0xa6, bytes.fromhex('aa551738445f5f5f44382c'))
LATTICE_END = packet(0xa6, bytes.fromhex('aa55170000000000000017'))
# The most data a packet the printer notifies holds: one notification
NOTIFIED_MOST = transports.ATT_MTU - 3 - 8
# Each byte of a row with its bits reversed: the first dot is the lowest bit
_REVERSED = bytes(int(f'{i:08b}'[::-1], 2) for i in range(256))


def speed(value: int) -> bytes:
    return packet(0xbd, bytes([value]))


def energy(value: int) -> bytes:
    return packet(0xaf, struct.pack('<H', value))


def feed(dots: int) -> bytes:
    return packet(0xa1, struct.pack('<H', dots))


def row(dots: bytes) -> bytes:
    """A row of packed dots, MSB first, 1 printed, as the printer takes it."""
    return packet(0xa2, dots.translate(_REVERSED))


def label_packets(rows: list[bytes], new_start: bool = False, feed_rows: bool = False) -> list[bytes]:
    """A label as Cat-Printer prints an image (printer.py:448-487): rows of
    HEAD // 8 bytes. new_start: a GB03. feed_rows: the paper after it as
    empty rows, as for the MX05 to MX10 (models.py:57-58)."""
    after = [row(bytes(HEAD // 8))] * FEED if feed_rows else [feed(FEED)]
    return [STATE, START_NEW if new_start else STATE, DPI_200, speed(SPEED), energy(ENERGY), APPLY_ENERGY, UPDATE,
            LATTICE_START, *(row(dots) for dots in rows), LATTICE_END, speed(FINISH_SPEED), *after, STATE]


def parse(received: bytes) -> tuple[list[tuple[int, bytes]], bytes]:
    """The complete packets in what was received, as (command, data), and
    the rest. One whose checksum or end does not fit is skipped, as by
    TiMini-Print timiniprint/protocol/packet.py:19-81, and so is one longer
    than NOTIFIED_MOST."""
    found = []
    while True:
        i = received.find(b'\x51\x78')
        if i < 0:
            return found, received[-1:] if received[-1:] == b'\x51' else b''
        received = received[i:]
        if len(received) < 6:
            return found, received
        n = struct.unpack_from('<H', received, 4)[0]
        if n > NOTIFIED_MOST:
            received = received[1:]
            continue
        if len(received) < n + 8:
            return found, received
        data = received[6:6 + n]
        if received[n + 7] != 0xff or received[n + 6] != crc8(data):
            received = received[1:]
            continue
        found.append((received[2], bytes(data)))
        received = received[n + 8:]


def errors(state: int) -> list[str]:
    return [message for bit, message in ERRORS.items() if state & bit]


def battery_low(state: int) -> bool:
    return bool(state & LOW_POWER)


class Notified:
    """What a printer notified on a link: the start of a packet, whether it
    asks to pause by flow control or by its state, the state queries it
    answered and its last state."""

    def __init__(self):
        self.answers, self.state = 0, 0
        self.reopened()

    def reopened(self):
        """The link was opened again, e.g. as the printer was switched off
        and on: it neither pauses nor sent a part of a packet there."""
        self.received, self.flow_paused, self.state_paused = b'', False, False

    @property
    def paused(self) -> bool:
        return self.flow_paused or self.state_paused


class Connection:
    """The kept connection to a printer over Bluetooth LE, see
    transports.kept_le(), and what it notified, kept with it: a pause the
    printer asked for after a job holds for the next one."""

    def __init__(self, device: str):
        self.device = device
        # Sold under many names, some with a random address
        self.s = transports.kept_le(device, WRITE, NOTIFY, error=CatError, no_answer=NoAnswer, missing=NotCat,
                                    random_too=True)
        # Not the timeout left from connecting
        self.s.settimeout(WRITE_WAIT)
        self.n = self.s.kept.setdefault('cat', Notified())

    def __enter__(self):
        return self

    def __exit__(self, *args):
        transports.release(self.device, self.s)

    def _read(self, wait: float) -> str:
        """Read what the printer notifies within wait seconds, at least
        once: its flow control and its state. The first error its state
        tells, else an empty string."""
        deadline = time.monotonic() + wait
        while True:
            error = self._take(self._receive(deadline - time.monotonic()))
            if error or time.monotonic() >= deadline:
                return error

    def _drain(self):
        """Read what the printer notified meanwhile, e.g. the answer to a
        state query that came too late, so that it is not taken for the
        answer to the next one."""
        deadline = time.monotonic() + ANSWER_WAIT
        while time.monotonic() < deadline and (data := self._receive(0)) is not None:
            self._take(data)

    def _receive(self, wait: float) -> bytes | None:
        """A notification within wait seconds, None if none came."""
        # Never 0, a socket without a timeout would not wait at all
        self.s.settimeout(max(wait, 0.001))
        try:
            data = self.s.recv(256)
        except TimeoutError as e:
            # The kernel's tells that the link dropped
            if e.errno is not None:
                raise
            return None
        finally:
            self.s.settimeout(WRITE_WAIT)
        if data == b'':
            raise NoAnswer('the printer closed the connection')
        return data

    def _take(self, data: bytes | None) -> str:
        """Take what the printer notified, see _read()."""
        error, n = '', self.n
        found, n.received = parse(n.received + (data or b''))
        for command, content in found:
            if command == FLOW and content in (b'\x10', b'\x00'):
                # Going on ends a pause its state told meanwhile too
                n.flow_paused = content == b'\x10'
                n.state_paused = n.state_paused and n.flow_paused
            elif command == STATE[2] and content:
                n.answers, n.state, n.state_paused = n.answers + 1, content[0], bool(content[0] & PAUSED)
                error = error or next(iter(errors(n.state)), '')
        return error

    def _resumed(self, flow_only: bool = False) -> str:
        """Wait until the printer does not ask to pause, by flow control
        only with flow_only, at most RESUME_WAIT s. The first error its state
        tells meanwhile, else an empty string."""
        deadline = time.monotonic() + RESUME_WAIT
        while self.n.flow_paused or self.n.state_paused and not flow_only:
            if time.monotonic() >= deadline:
                # Given up: the next link starts without the pause
                self.s.broken = True
                raise NoAnswer('the printer did not go on')
            if error := self._read(PAUSED_POLL):
                return error
        return ''

    def _send(self, data: bytes) -> str:
        """Write data once the printer does not ask to pause, see _resumed().
        The first error its state tells meanwhile, else an empty string;
        data is then not written."""
        if error := self._resumed():
            return error
        self.s.sendall(data)
        return ''

    def ask_state(self, job: bool = False) -> int:
        """The state the printer answers, see errors(), which also tells
        whether it pauses. A job asks it once the printer no longer pauses by
        flow control, as it writes print data; a status query at most
        ANSWER_WAIT s later, then anyway, as a printer may drop what it is
        sent meanwhile."""
        self._drain()
        if job:
            if self._resumed(flow_only=True):
                return self.n.state
        else:
            deadline = time.monotonic() + ANSWER_WAIT
            while self.n.flow_paused and time.monotonic() < deadline:
                self._read(min(deadline - time.monotonic(), PAUSED_POLL))
        asked = self.n.answers
        self.s.sendall(STATE)
        deadline = time.monotonic() + ANSWER_WAIT
        while self.n.answers == asked:
            if time.monotonic() >= deadline:
                raise NoAnswer('no answer to the state query')
            self._read(min(deadline - time.monotonic(), PAUSED_POLL))
        return self.n.state

    def write(self, data: bytes) -> str:
        """Write data in pieces, each once the printer lets it, PIECE_PAUSE
        after each PIECE bytes. The first error its state tells meanwhile,
        else an empty string; the rest is then not written."""
        size = min(PIECE, self.s.mtu - 3)
        for i in range(0, len(data), size):
            piece = data[i:i + size]
            # As many bytes a second as Cat-Printer writes, whatever the MTU
            if error := self._send(piece) or self._read(PIECE_PAUSE * len(piece) / PIECE):
                return error
        return ''

    def print_label(self, packets: list[bytes]) -> str:
        """Print a label of label_packets(): the printer is asked its state
        first, then sent the rest, and its last state is waited for, at most
        ANSWER_WAIT s, as the printer goes on printing what it was sent. The
        error its state tells, else an empty string."""
        error = next(iter(errors(self.ask_state(job=True))), '')
        if error:
            return error
        asked = self.n.answers + sum(p in (STATE, START_NEW) for p in packets[1:])
        error = self.write(b''.join(packets[1:]))
        deadline = time.monotonic() + ANSWER_WAIT
        while not error and self.n.answers < asked and time.monotonic() < deadline:
            error = self._read(min(deadline - time.monotonic(), PAUSED_POLL))
        return error
