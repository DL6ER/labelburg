"""The connection to a Supvan printer, see protocol.py: frames on Bluetooth LE or classic Bluetooth, reports on USB.
Waits and pauses are the vendor's apps' as [K] ports them (families/t5080-bt.ts, t15.ts, e11.ts, e12.ts, channel.ts)."""

import errno
import socket
import struct
import time

from .. import backends, devices, transports
from . import protocol

# RFCOMM channel of classic Bluetooth ([H] rfcomm.rs:13-16)
CHANNEL = 1
# Seconds a command is waited for on classic Bluetooth, on Bluetooth LE and
# on USB
ANSWER_WAIT, LE_ANSWER_WAIT, USB_ANSWER_WAIT = 2.0, 4.0, 5.0
# The first command after connecting is often lost: a new connection is asked its status HANDSHAKES times at
# most, HANDSHAKE_WAIT each, HANDSHAKE_PAUSE apart (t5080-bt.ts:340-357)
HANDSHAKES, HANDSHAKE_WAIT, HANDSHAKE_PAUSE = 6, 1.5, 0.3
# A data frame goes in 128-byte pieces, PIECE_PAUSE after each, on an E11 and an E10 named with an E on classic
# Bluetooth SLOW_PAUSE before each but the first too; another E10 there takes it whole
PIECE, PIECE_PAUSE, SLOW_PAUSE = 128, 0.01, 0.05
# Seconds the answer to a data frame is waited for, by an E11 longer
ACK_WAIT, E11_ACK_WAIT = 2.0, 40.0
# On USB a pause after each step of a stream, and the least wait for the
# answer to its reports, more for one of many (20 ms each)
USB_PAUSE, USB_STREAM_WAIT, USB_REPORT_WAIT = 0.1, 10.0, 0.02
# Seconds a read on Bluetooth LE for what came unread waits
UNREAD_WAIT = 0.001
# A roll's answer on USB is 64 bytes, as [0] tells, the others' 8; at ACROSS its size, at SERIAL the printer's
# serial number ([H] docs/PROTOCOL.md:111-150, 481, usb_transport.rs:102-109)
ACROSS, SERIAL = slice(19, 20), slice(40, 56)


def _uuid16(value: int) -> bytes:
    return struct.pack('<H', value)


# Characteristics written and notifying on Bluetooth LE, as the vendor's apps try
# them ([K] ble.ts:17-30), fee7 of the E12 first for it and the E11, whose is not known
E0FF = (_uuid16(0xffe9), _uuid16(0xffe1))
FEE7 = (_uuid16(0xfec1), None)
OTHERS = ((_uuid16(0xc302), _uuid16(0xc305)), (_uuid16(0xff02), _uuid16(0xff01)), (_uuid16(0x2af1), _uuid16(0x2af0)))
CHARACTERISTICS = {protocol.T50: (E0FF, FEE7, *OTHERS), protocol.T80: (E0FF, FEE7, *OTHERS),
                   protocol.E10: (E0FF, FEE7, *OTHERS), protocol.E11: (FEE7, E0FF, *OTHERS),
                   protocol.E12: (FEE7, E0FF, *OTHERS)}
# Those each printer was reached with, by device
_characteristics: dict[str, tuple[bytes, bytes | None]] = {}
# Printers on USB whose answer did not come in time: the next connection
# drops it first, see transports.HidLink
_late: set[str] = set()
devices.forgetting.append(lambda key: (_characteristics.pop(key, None), _late.discard(key)))
# The questions asked again where unanswered: a late answer to another
# command, e.g. BUF_FULL, would make the printer do it twice
QUESTIONS = (protocol.INQUIRY_STA, protocol.RETURN_MAT, protocol.RD_DEV_NAME, protocol.READ_DPI)


class SupvanError(Exception):
    """A printer on Bluetooth LE that refused a request."""


class NoAnswer(SupvanError, TimeoutError):
    """The printer did not answer in time."""


class NotSent(NoAnswer):
    """A command the printer did not take: a write request on Bluetooth LE
    left unanswered, the command may not have reached it."""


class Unreadable(NoAnswer):
    """An answer too short to tell it: it came, nothing more is owed."""


class NotSupvan(SupvanError):
    """A printer on Bluetooth LE without the characteristics of a Supvan."""


def _le(device: str, family: str) -> transports.LeLink:
    """The kept connection on Bluetooth LE through the characteristics that reached the printer, else the first it
    has; the T50 and T80 written with requests as both sources do, the others not ([K] index.ts:203-207)."""
    key = devices.lock_key(device)
    (written, notify), *others = (_characteristics[key],) if key in _characteristics else CHARACTERISTICS[family]
    requests = family in (protocol.T50, protocol.T80)
    link = transports.kept_le(device, written, notify, error=SupvanError, no_answer=NoAnswer, missing=NotSupvan,
                              write_requests=requests, others=tuple(others))
    _characteristics[key] = (link.characteristic, link.notify)
    return link


class Link:
    """A Supvan printer of a family on Bluetooth LE where le, else on classic Bluetooth, or on USB. fresh: a
    connection not used before, whose first command may be lost, see handshake()."""

    def __init__(self, device: str, family: str, le: bool = False):
        self.device, self.family = device, family
        self.usb = not device.startswith('bt://')
        self.le = le and not self.usb
        # Frames received and not taken yet, and the start of the next one
        self.frames, self.received = [], b''
        if self.usb:
            self.s = transports.HidLink(device, protocol.REPORT)
            self.s.late = devices.lock_key(device) in _late
        elif self.le:
            self.s = _le(device, family)
        else:
            self.s = transports.kept_rfcomm(device, CHANNEL)
        self.fresh = not self.usb and not self.s.used
        # A T50 or T80 on USB with a roll without a tag, see jobs.record(): the
        # tag it cannot read stops no job
        self.tagless = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.usb:
            (_late.add if self.s.late else _late.discard)(devices.lock_key(self.device))
            self.s.close()
        else:
            transports.release(self.device, self.s)

    @property
    def wait(self) -> float:
        """Seconds a command is waited for."""
        return USB_ANSWER_WAIT if self.usb else LE_ANSWER_WAIT if self.le else ANSWER_WAIT

    def tries(self, command: int) -> int:
        """How often a command is sent at most: a question twice on
        Bluetooth, see QUESTIONS, anything else once."""
        return 2 if not self.usb and command in QUESTIONS else 1

    def ask(self, command: int, a: int = 0, b: int = 0, wait: float | None = None, tries: int | None = None,
            send: bool = True) -> bytes:
        """The answer to a command, on Bluetooth the frame of it, on USB the next report; without send only read.
        NoAnswer where none came or a command was not taken, NotSent where that is a question, see QUESTIONS."""
        question = command in QUESTIONS
        if send and not question and not self.usb and self.s.again:
            # A job's first send may connect anew in place, see transports._first_send(): the status
            # takes it, the command goes once
            self.handshake()
        sends, spare, taken = tries or (self.tries(command) if send else 1), question, True
        while sends:
            try:
                if send and self._command(command, a, b):
                    # Connected anew in place as a job began, see transports._first_send()
                    self.handshake()
                    self._command(command, a, b)
            except NoAnswer:
                if not question:
                    raise
                # Its write request unanswered: nothing was sent
                taken, spare, sends = False, False, sends - (not spare)
                continue
            taken, sends = True, sends - 1
            answer = self._answer(command, self.wait if wait is None else wait)
            if answer is not None:
                return answer
        raise (NoAnswer if taken else NotSent)(f'no answer to 0x{command:02x}')

    def _command(self, command: int, a: int, b: int) -> bool:
        """Send a command, after what came unread before. Whether its kept
        connection was connected anew in place for it, which may lose it."""
        if self.usb:
            self.s.request(protocol.usb_command(command, a, b if command == protocol.BUF_FULL else None))
            return False
        self._drop_unread()
        connection = self.s.s
        self._send(protocol.bt_command(command, a, b))
        time.sleep(PIECE_PAUSE)
        return self.s.s is not connection

    def _answer(self, command: int, wait: float) -> bytes | None:
        deadline = time.monotonic() + wait
        if self.usb:
            # A roll by its length, its size or the serial number answers RETURN_MAT only; the others' 8 bytes
            # tell not which command they answer ([H] usb_transport.rs:111-115)
            while report := self.s.answer(deadline - time.monotonic()):
                serial = report[SERIAL].split(b'\x00')[0]
                roll = report[0] == protocol.REPORT or any(report[ACROSS]) or serial.isascii() and serial.isalnum()
                if roll == (command == protocol.RETURN_MAT):
                    return report
            return None
        while True:
            while self.frames:
                frame = self.frames.pop(0)
                if frame[7] == command:
                    return frame
            if not self._receive(deadline - time.monotonic()):
                return None

    def _receive(self, wait: float) -> bool:
        """Whether something came within wait seconds, the frames it
        completes kept. ConnectionResetError where the connection closed."""
        if wait <= 0:
            return False
        self.s.settimeout(wait)
        try:
            data = self.s.recv(4096)
        except socket.timeout:
            return False
        if not data:
            raise ConnectionResetError(errno.ECONNRESET, 'the printer closed the connection')
        found, self.received = protocol.bt_replies(self.received + data)
        self.frames += found
        return True

    def _drop_unread(self):
        """Drop what came unread, e.g. a late answer, as the vendor's apps clear their input before each write."""
        if not self.le:
            self.s.discard()
        else:
            backends.discard(lambda: self._receive(UNREAD_WAIT))
        self.frames, self.received = [], b''

    def _send(self, data: bytes):
        self.s.settimeout(self.wait)
        self.s.sendall(data)

    def handshake(self):
        """Ask the status until the printer answers: the first command on a new connection may be lost."""
        for i in range(HANDSHAKES):
            try:
                return self.status(wait=HANDSHAKE_WAIT, tries=1)
            except NoAnswer:
                if i + 1 == HANDSHAKES:
                    raise
                time.sleep(HANDSHAKE_PAUSE)

    def status(self, wait: float | None = None, tries: int | None = None, send: bool = True) -> dict:
        """The status the printer answers INQUIRY_STA with, see protocol.status(); Unreadable for one too short."""
        answer = self.ask(protocol.INQUIRY_STA, wait=wait, tries=tries, send=send)
        try:
            return protocol.usb_status(answer) if self.usb else protocol.bt_status(answer)
        except ValueError as e:
            raise Unreadable(f'a status of {len(answer)} bytes') from e

    def material(self, send: bool = True, wait: float | None = None) -> dict | None:
        """The roll the printer answers RETURN_MAT with, see
        protocol.material(), None for a shorter answer."""
        answer = self.ask(protocol.RETURN_MAT, wait=wait, tries=1, send=send)
        return protocol.usb_material(answer) if self.usb else protocol.bt_material(answer)

    def name(self) -> str | None:
        """The name the printer answers RD_DEV_NAME with on Bluetooth, None
        where it answers none."""
        try:
            return protocol.device_name(self.ask(protocol.RD_DEV_NAME, tries=1))
        except NoAnswer:
            return None

    def write_record(self, record: bytes):
        """Give a T50 or T80 on USB the record of its roll in place of a tag, see protocol.rfid_record()."""
        self.ask(protocol.SET_RFID_DATA, len(record))
        self.s.request(record, drop=False)
        if not self.s.answer(self.wait):
            raise NoAnswer('no answer to the record')

    def usb_stream(self, stream: bytes, speed: int):
        """A stream on USB: announced by its length, its reports answered
        once, then committed at speed."""
        self.ask(protocol.NEXT_ZIPPEDBULK, len(stream))
        time.sleep(USB_PAUSE)
        self.s.request(stream, drop=False)
        reports = -(-len(stream) // protocol.REPORT)
        if not self.s.answer(max(USB_STREAM_WAIT, reports * USB_REPORT_WAIT)):
            raise NoAnswer('no answer to a stream')
        time.sleep(USB_PAUSE)
        self.ask(protocol.BUF_FULL, len(stream), speed)
        time.sleep(USB_PAUSE)

    def bt_stream(self, stream: bytes, stale: bool = False, announced: bool = False, piece: int = PIECE,
                  pause: float = 0.0, acks: str = '', ack_wait: float | None = None):
        """A stream in data frames, announced first where announced, each in pieces, pause before each but the first;
        acks: 'strict' waits ack_wait for an answer, else NoAnswer, 'frame' carries on without, '' waits for none."""
        ack_wait = ACK_WAIT if ack_wait is None else ack_wait
        frames = protocol.data_frames(stream, stale)
        self._drop_unread()
        self._send(protocol.bt_command(protocol.NEXT_ZIPPEDBULK, protocol.FRAME, len(frames)))
        time.sleep(PIECE_PAUSE)
        # Else its answer is dropped with what comes before a frame, or passed over for its answer
        if announced and self._answer(protocol.NEXT_ZIPPEDBULK, self.wait) is None:
            raise NoAnswer('no answer to NEXT_ZIPPEDBULK')
        for frame in frames:
            self._drop_unread()
            for at in range(0, len(frame), piece):
                if at and pause:
                    time.sleep(pause)
                self._send(frame[at:at + piece])
                time.sleep(PIECE_PAUSE)
            if acks == 'strict' and not (self.frames or self.received or self._receive(ack_wait)):
                raise NoAnswer('no answer to a data frame')
            if acks == 'frame':
                deadline = time.monotonic() + ack_wait
                while not any(got[7] != protocol.NEXT_ZIPPEDBULK for got in self.frames) \
                        and self._receive(deadline - time.monotonic()):
                    pass


def connect(device: str, family: str, le: bool = False) -> Link:
    return Link(device, family, le)
