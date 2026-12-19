"""Supvan's printers: each family's job over each of its connections against a fake printer that answers as the
sources' emulators do (khromov scripts/t15-emulator.ts, test-t5080.ts:286-338), their status, links and search."""
import errno
import json
import lzma
import os
import socket
import struct
import sys
import time
import types
from types import SimpleNamespace

import pytest
from PIL import Image

from app.labeldesigner import tape
from app.labeldesigner.drivers import backends, devices, diecut, progress, supvan, transports
from app.labeldesigner.drivers.supvan import jobs, link, protocol
from app.labeldesigner.enums import LabelOrientation
from tests.helpers import closed, closing_soon, make_client, outcome, within
from tests.printing.test_supvan_protocol import buffers_of

MAC = '00:00:5E:00:53:31'
DEVICE = f'bt://{MAC}'
CLASSIC = f'{DEVICE}/1'
USB = 'usb://0x1820:0x2073/A1'
STATUS = '/labeldesigner/api/printer_status'
TEXT = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'OK', 'size': '40'}])
T50, T80, E10, E11, E12 = supvan.MODELS
FAMILY = supvan.FAMILIES
# A roll with black marks as RETURN_MAT tells it, and what a printer answers a data frame with on Bluetooth
BLACK_MARK, DATA_ACK = 12, 0xbb
# Always ready to be read, for transports._hung_up()
TOLD = open(os.devnull, 'wb')
# Names as they advertise them ([K] devices.ts:146-196, test-e12.ts:66)
NAMES = {T50: 'T0117A2410211517', T80: 'T0173A2410211517', E10: 'T0126E2507010001', E11: 'T0182A2507162197',
         E12: 'T0195A260420I470'}


def roll(uuid='1DDFCCDA141080', code='9A959DD2E5975D8B', catalog=25004, kind=1, across=12, along=40, gap=3,
         remaining=0) -> bytes:
    """What RETURN_MAT tells of a roll from its UID on ([H] status.rs:192-254)."""
    return bytes.fromhex(uuid) + bytes.fromhex(code) + struct.pack('<HBBBBI', catalog, kind, across, along, gap, remaining)


def recorded(record: bytes) -> bytes:
    """What RETURN_MAT tells of a roll from its UID on once the printer took a record."""
    return record[:7] + bytes(8) + record[24:29] + record[30:31] + record[32:36]


# A T50 roll of 40 x 30 mm die-cut labels with its tag, one without a tag
T50_ROLL = roll(uuid='04A1B2C3D4E580', catalog=5300, across=40, along=30)
BLANK_ROLL = roll(uuid='00' * 7, code='00' * 8, catalog=0, kind=0, across=0, along=0, gap=0)


def frame(command: int, payload: bytes = bytes(12)) -> bytes:
    """An answer on Bluetooth: 7e 5a, its length less 4, 10 03 55, the
    command, the sum of what follows and the payload from [10] on (SPEC 2.2)."""
    return protocol.MAGIC + struct.pack('<H', 6 + len(payload)) + b'\x10\x03\x55' + bytes([command]) + \
        struct.pack('<H', sum(payload) & 0xffff) + payload


class Printer:
    """A Supvan printer as the sources' emulators answer it: its status by its flags, printing from START_PRINT until
    a buffer ends the job or it is stopped, each stream checked as it comes; quirks by its attributes."""

    def __init__(self, family, roll_=roll(), name='', usb=False):
        self.family, self.roll, self.name, self.usb, self.le = family, roll_, name, usb, False
        self.flags, self.printing, self.full_polls, self.full, self.count = set(), False, 0, 0, 0
        self.commands, self.commits, self.records, self.wrong = [], [], [], []
        # Commands it does not take, those it takes without an answer, and whether it starts printing
        self.silent, self.mute, self.starts, self.acks = set(), set(), True, True
        self.lose_first, self.losing, self.held, self.withheld = False, False, False, b''
        self.pending, self.transfer, self.bulk, self.frames = b'', None, None, []
        self.dpi, self.connections, self.closed = 800, 0, 0
        # Whether CHECK_DEVICE finds it printing, e.g. a job it resumes
        self.check_prints = False
        # On USB the length and serial number its answer to RETURN_MAT tells; on Bluetooth
        # the commands it answers too short to read
        self.length, self.serial, self.short = 0x40, b'T0117A2410211517', set()
        # On USB how often it answers the reports of a record or a stream, the answers to RETURN_MAT before it
        # tells a record, the record coming and the roll it started on
        self.bulk_acks, self.record_delay, self.taking, self.started_on = 1, 0, None, None
        # On Bluetooth the commands it answers only with the next data frame, and those answers
        self.slow, self.delayed = set(), b''
        # Polls after START_PRINT it tells that it prints, None for all; whether a buffer that ends the job ends its
        # printing; whether its kept connection dropped before the next job
        self.drops, self.ends, self.dropped = None, True, False
        # Whether it prints at each poll after the job ended, None for not at all;
        # it counts its labels once they are through
        self.after_end, self.script, self.deferred = None, None, 0
        self.buffer = protocol.T50M_BUFFER if usb == 't50m' else protocol.E_BUFFER if family in (protocol.E10, protocol.E11) \
            else protocol.BUFFER

    def connected(self, le: bool):
        self.connections += 1
        self.le, self.losing, self.pending = le, self.lose_first, b''

    def registers(self) -> bytes:
        if self.script is not None:
            self.printing = self.script.pop(0) if self.script else False
            if not self.script and not self.printing:
                self.count, self.deferred, self.script = self.count + self.deferred, 0, None
        if self.printing and self.drops is not None:
            self.drops -= 1
            self.printing = self.drops >= 0
        flags = set(self.flags) | ({'printing'} if self.printing else set())
        if self.full:
            flags.add('buffer_full')
            self.full -= 1
        found = bytearray(4)
        for flag in flags:
            at, bit = protocol.BITS[flag]
            found[at] |= bit
        return bytes(found) + struct.pack('<H', self.count)

    def heard(self, data: bytes) -> bytes:
        """The answers to what came on Bluetooth."""
        found, self.pending = protocol.bt_replies(self.pending + data)
        answers = b''
        for got in found:
            self.frames.append(got)
            if got[5] == 0x02:
                answers, self.delayed = answers + self.delayed + self._data(got), b''
                continue
            if sum(got[10:16]) != int.from_bytes(got[8:10], 'little'):
                self.wrong.append(('checksum', got.hex()))
            command, a, b = got[7], *struct.unpack('<HH', got[12:16])
            if command in self.slow:
                self.delayed += self._command(command, a, b)
            else:
                answers += self._command(command, a, b)
        if self.held:
            self.withheld += answers
            return b''
        return answers

    def release(self) -> bytes:
        self.held, answers, self.withheld = False, self.withheld, b''
        return answers

    def _data(self, got: bytes) -> bytes:
        if self.transfer is None or got[6:8] != b'\xaa\xbb' or sum(got[10:]) & 0xffff != int.from_bytes(got[8:10], 'little'):
            self.wrong.append(('data frame', got[:12].hex()))
            return b''
        count, payloads = self.transfer
        if (got[10], got[11]) != (len(payloads), count):
            self.wrong.append(('frame index', got[10], got[11]))
        payloads.append(got[12:])
        # The T50 and T80 answer none on Bluetooth LE ([K] README.md:53-55)
        if not self.acks or self.le and self.family in (protocol.T50, protocol.T80):
            return b''
        return frame(DATA_ACK)

    def report(self, data: bytes) -> list[bytes]:
        """The answers on USB to a report of 64 bytes."""
        if len(data) != protocol.REPORT:
            self.wrong.append(('report', len(data)))
        if self.bulk is not None:
            what, length, got = self.bulk
            got += data
            self.bulk = (what, length, got)
            if len(got) < length:
                return []
            self.bulk = None
            if what == 'record':
                self._take_record(got[:length])
            else:
                self.transfer = (length, got)
            return [bytes([8]).ljust(protocol.REPORT, b'\x00')] * self.bulk_acks
        if data[:2] != b'\xc0\x40':
            self.wrong.append(('command', data[:10].hex()))
        value, command = struct.unpack('>HB', data[2:5])
        extra = struct.unpack('>H', data[8:10])[0]
        answer = self._command(command, value, extra)
        return [answer] if answer else []

    def _command(self, command: int, a: int, b: int) -> bytes:
        self.commands.append((command, a, b))
        if self.losing:
            self.losing = False
            return b''
        if command in self.silent:
            return b''
        if command == protocol.CHECK_DEVICE and self.check_prints:
            self.printing, self.check_prints = True, False
        if command == protocol.START_PRINT:
            self.printing, self.started_on = self.starts, self.roll
        elif command == protocol.STOP_PRINT:
            self.printing = False
        elif command == protocol.NEXT_ZIPPEDBULK:
            if self.usb:
                self.bulk = ('stream', a, b'')
            else:
                self.transfer = (b, [])
        elif command == protocol.SET_RFID_DATA:
            self.bulk = ('record', a, b'')
        elif command == protocol.BUF_FULL:
            self._commit(a, b)
        return b'' if command in self.mute else self._answer(command)

    def _answer(self, command: int) -> bytes:
        if self.usb:
            if command == protocol.INQUIRY_STA:
                return (bytes([8]) + self.registers()).ljust(protocol.REPORT, b'\x00')
            if command == protocol.RETURN_MAT:
                answer = (bytes([self.length]) + self.roll).ljust(40, b'\x00') + self.serial.ljust(24, b'\x00')
                self._took()
                return answer
            return bytes([8]).ljust(protocol.REPORT, b'\x00')
        if command in self.short:
            return frame(command, b'')
        if command == protocol.INQUIRY_STA:
            return frame(command, bytes(4) + self.registers() + bytes(2) + b'\x20\x01' + struct.pack('<H', 4083))
        payload = {protocol.RETURN_MAT: bytes(12) + self.roll + bytes(13), protocol.RD_DEV_NAME: bytes(12) + self.name.encode(),
                   protocol.READ_DPI: bytes(12) + struct.pack('<H', self.dpi)}.get(command, bytes(12))
        return frame(command, payload)

    def _take_record(self, record: bytes):
        self.records.append(record)
        # Told after record_delay answers to RETURN_MAT
        self.taking = [recorded(record), self.record_delay]
        self._took()

    def _took(self):
        if self.taking is not None:
            if self.taking[1]:
                self.taking[1] -= 1
            else:
                self.roll, self.taking = self.taking[0], None
                # It reads the roll by it then
                self.flags.discard('label_rw_error')

    def _commit(self, a: int, speed: int):
        if self.transfer is None:
            self.wrong.append(('commit', a))
            return
        count, payloads = self.transfer
        self.transfer = None
        if self.usb:
            stream = payloads[:count]
        else:
            if len(payloads) != count:
                self.wrong.append(('frames', len(payloads), count))
            stream = b''.join(payloads)
            # The T50, T80 and E12 are told its length, the E10 and E11 decode as far as its header says
            if self.family in (protocol.T50, protocol.T80, protocol.E12):
                stream = stream[:a]
        try:
            raw = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(stream)
        except lzma.LZMAError as e:
            self.wrong.append(('stream', str(e)))
            return
        if len(raw) != int.from_bytes(stream[5:13], 'little') or len(raw) % self.buffer:
            self.wrong.append(('decoded', len(raw)))
        buffers = [raw[i:i + self.buffer] for i in range(0, len(raw), self.buffer)]
        for buffer in buffers:
            columns, bpc = struct.unpack_from('<HB', buffer, 4)
            if struct.unpack_from('<H', buffer)[0] != protocol.checksum(buffer, columns, bpc):
                self.wrong.append(('buffer checksum', buffer[:14].hex()))
            if buffer[2] & protocol.PAGE_END:
                if self.after_end is None:
                    self.count += 1
                else:
                    self.deferred += 1
                if self.family == protocol.E12:
                    # It tells it after every label (SPEC 4.3)
                    self.flags.add('ribbon_end')
            if buffer[2] & protocol.JOB_END and self.ends:
                self.printing = False
                if self.after_end is not None:
                    self.script = list(self.after_end)
        self.commits.append((a, speed, stream, buffers))
        self.full = self.full_polls

    def sent(self, *commands) -> list:
        """The commands it got, those given only."""
        return [c for c in self.commands if not commands or c[0] in commands]


class Link:
    """A kept connection on Bluetooth in place of transports.LeLink and RfcommLink, each write kept and answered."""

    def __init__(self, printer, device, le):
        self.printer, self.device, self.le = printer, device, le
        self.broken, self.busy, self.used, self.timer, self.again, self.answered = False, False, 0.0, None, False, False
        self.kept, self.s, self.timeout, self.closed, self.writes, self.pending = {}, TOLD, None, False, [], b''
        printer.connected(le)

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data):
        if self.again:
            self.again = False
            if self.printer.dropped:
                # As transports._first_send() connects anew in place where the connection dropped
                self.printer.dropped = False
                self.s = SimpleNamespace(fileno=TOLD.fileno)
                self.printer.connected(self.le)
        self.writes.append(bytes(data))
        self.pending += self.printer.heard(bytes(data))

    def recv(self, size):
        self.pending += self.printer.release() if not self.printer.held and self.printer.withheld else b''
        if not self.pending:
            # As long as the socket waits
            time.sleep(self.timeout or 0)
            raise socket.timeout('timed out')
        data, self.pending = self.pending[:size], self.pending[size:]
        self.answered = True
        return data

    def discard(self):
        # Also an answer held back, which came in the meantime
        self.pending, self.printer.withheld = b'', b''

    def close(self):
        self.closed = True
        self.printer.closed += 1


@pytest.fixture
def on_bluetooth(monkeypatch):
    """Install a fake printer behind the kept connections on Bluetooth, its connections in printer.links;
    characteristics: those it has on Bluetooth LE, else any."""
    def install(printer, characteristics=None):
        printer.links = []

        class Le(Link):
            def __init__(self, device, characteristic, notify=None, **options):
                # The first pair it has of those given, on one connection
                pairs = [pair for pair in ((characteristic, notify), *options.get('others', ()))
                         if characteristics is None or pair[0] in characteristics]
                if not pairs:
                    raise options['missing']('no such characteristic')
                super().__init__(printer, device, True)
                (self.characteristic, self.notify), self.options = pairs[0], options
                self.write_requests = options.get('write_requests', False)
                printer.links.append(self)

        class Rfcomm(Link):
            def __init__(self, device, channel):
                super().__init__(printer, device, False)
                self.channel = channel
                printer.links.append(self)
        monkeypatch.setattr(transports, 'LeLink', Le)
        monkeypatch.setattr(transports, 'RfcommLink', Rfcomm)
        return printer
    return install


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """Without the pauses of the vendor's apps, each printer asked afresh."""
    for name in ('USB_IDLE_PAUSE', 'BUFFER_PAUSE', 'PAGE_PAUSE', 'USB_DONE_PAUSE', 'POLL_PAUSE',
                 'COMMIT_PAUSE', 'E10_COMMIT_PAUSE', 'STOP_PAUSE', 'USB_STOP_PAUSE', 'RECORD_PAUSE'):
        monkeypatch.setattr(jobs, name, 0)
    # The polls an E11 waits after a job are reckoned by it
    monkeypatch.setattr(jobs, 'E11_DONE_PAUSE', 0.001)
    monkeypatch.setattr(jobs, 'E10_POLLS', {False: (20, 0), True: (30, 0)})
    for name in ('PIECE_PAUSE', 'SLOW_PAUSE', 'USB_PAUSE', 'HANDSHAKE_PAUSE'):
        monkeypatch.setattr(link, name, 0)
    for name in ('ANSWER_WAIT', 'LE_ANSWER_WAIT', 'USB_ANSWER_WAIT', 'HANDSHAKE_WAIT', 'ACK_WAIT'):
        monkeypatch.setattr(link, name, 0.05)
    monkeypatch.setattr(link, 'USB_STREAM_WAIT', 0.5)
    monkeypatch.setattr(supvan, '_owed', {})
    monkeypatch.setattr(supvan, '_names', {})
    monkeypatch.setattr(supvan, '_rolls', {})
    monkeypatch.setattr(supvan, '_answered', {})
    monkeypatch.setattr(supvan, '_unnamed', {})
    monkeypatch.setattr(link, '_characteristics', {})
    monkeypatch.setattr(progress, '_factors', {})
    # No adapter is looked for on Bluetooth LE
    monkeypatch.setattr(transports, 'ready_le', lambda device: None)
    yield
    for kept in list(transports._kept.values()):
        if kept.timer is not None:
            kept.timer.cancel()


class _Label:
    """A label as the label designer draws it, black in the boxes."""
    label_content = None
    label_orientation = LabelOrientation.STANDARD

    def __init__(self, size, black=()):
        self.size, self.black = size, black

    def generate(self):
        img = Image.new('1', self.size, 1)
        for box in self.black:
            img.paste(0, box)
        return img


def queue(device, model, label_size):
    return SimpleNamespace(device_specifier=device, model=model, label_size=label_size)


def send(device, model, label_size, labels):
    q = queue(device, model, label_size)
    return supvan.DRIVER.send(q, supvan.DRIVER.render(q, [{'label': label, 'cut': True} for label in labels]))


# T50 and T80 ---------------------------------------------------------------

def t50_expected(img, usb, last=True, kind=protocol.DIE_CUT, head=384):
    """The streams and speed the protocol makes of an upright label of a
    T50, density 4 as the vendor's apps print by default."""
    data, bpc = protocol.columns(protocol.t50_raster(img, head))
    return protocol.t50_streams(data, bpc, 4, kind, last, usb)


def test_t50_on_bluetooth_le_prints_as_katasymbol_for_android(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.T50, T50_ROLL))
    label = _Label((320, 240), [(0, 0, 40, 240)])
    assert send(DEVICE, T50, 'supvan40x30', [label]) == ''
    assert printer.wrong == []
    (streams, speed), = [t50_expected(label.generate(), usb=False)]
    # Checked, started with 0, the stream announced in frames of 512 bytes and committed by its length and speed
    commands = printer.sent(protocol.CHECK_DEVICE, protocol.START_PRINT, protocol.NEXT_ZIPPEDBULK, protocol.BUF_FULL)
    assert commands == [(protocol.CHECK_DEVICE, 0, 0), (protocol.START_PRINT, 0, 0),
                        (protocol.NEXT_ZIPPEDBULK, 512, len(protocol.data_frames(streams[0]))),
                        (protocol.BUF_FULL, len(streams[0]), speed)]
    assert [stream for _, _, stream, _ in printer.commits] == streams
    # Data frames with zeros after the stream, written in pieces of 128 bytes with requests
    sent = [got for got in printer.frames if got[5] == 0x02]
    assert sent == protocol.data_frames(streams[0])
    le = printer.links[0]
    assert {len(write) for write in le.writes if write[:2] != protocol.MAGIC or write[5] != 0x01} == {128}
    assert le.characteristic == link.E0FF[0] and le.notify == link.E0FF[1] and le.options['write_requests']


class USBError(OSError):
    pass


class USBTimeoutError(USBError):
    pass


class Endpoint:
    """An interrupt endpoint of 64 bytes of the HID interface, which a
    transfer claims as PyUSB does."""

    def __init__(self, address, device):
        # Polled every 10 ms
        self.bEndpointAddress, self.device, self.wMaxPacketSize, self.bInterval = address, device, 64, 10

    def write(self, data, timeout):
        self.device.claim(0)
        command = data[4] if data[:2] == b'\xc0\x40' and self.device.printer.bulk is None else None
        answers = self.device.printer.report(bytes(data))
        # Sent first, or later: those behind wait for it
        self.device.replies += self.device.before.get(command, [])
        at = time.monotonic() + self.device.late.get(command, 0)
        self.device.replies += [(at, answer) for answer in answers] if command in self.device.late else answers
        return len(data)

    def read(self, length, timeout):
        self.device.claim(0)
        replies = self.device.replies
        if replies and isinstance(replies[0], tuple):
            # A late one comes within the timeout or not
            time.sleep(max(0.0, min(replies[0][0] - time.monotonic(), timeout / 1000)))
        if not replies or isinstance(replies[0], tuple) and replies[0][0] > time.monotonic():
            raise USBTimeoutError('Operation timed out')
        reply = replies.pop(0)
        return reply[1] if isinstance(reply, tuple) else reply


class Interface:
    def __init__(self, device):
        self.bInterfaceClass, self.bInterfaceNumber, self.bAlternateSetting = 3, 0, 0
        self.endpoints = [Endpoint(0x81, device), Endpoint(0x01, device)]


class Device:
    """A T50 or T80 on USB: one HID interface, held by usbhid, and the
    printer behind it."""

    def __init__(self, printer, product=0x2073, serial='A1'):
        self.idVendor, self.idProduct, self.bDeviceClass, self.iSerialNumber, self.serial = 0x1820, product, 0, 3, serial
        self.printer, self.replies, self.interfaces = printer, [], [Interface(self)]
        self.bound, self.claimed, self.calls = {0}, set(), []
        # By command: seconds its answer comes late, reports sent before it
        self.late, self.before = {}, {}

    def claim(self, number):
        if number in self.bound:
            raise USBError(errno.EBUSY, 'Resource busy')
        self.claimed.add(number)

    def __iter__(self):
        return iter([self])

    def get_active_configuration(self):
        return self

    def set_configuration(self):
        pass

    def is_kernel_driver_active(self, number):
        return number in self.bound

    def detach_kernel_driver(self, number):
        self.calls.append(('detach', number))
        self.bound.discard(number)

    def attach_kernel_driver(self, number):
        self.calls.append(('attach', number))
        self.bound.add(number)


@pytest.fixture
def pyusb(monkeypatch):
    """A fake PyUSB with the devices of its list."""
    found = []
    libusb = object()

    def find(find_all, backend, custom_match=None, idVendor=None):
        return [device for device in found if idVendor in (None, device.idVendor) and (custom_match is None or custom_match(device))]

    def find_descriptor(parent, bInterfaceClass=None, custom_match=None):
        if bInterfaceClass is not None:
            return next((i for i in parent.interfaces if i.bInterfaceClass == bInterfaceClass), None)
        return next((e for e in parent.endpoints if custom_match(e)), None)
    usb = types.ModuleType('usb')
    usb.core = types.SimpleNamespace(find=find, USBError=USBError, USBTimeoutError=USBTimeoutError, NoBackendError=USBError)
    usb.util = types.SimpleNamespace(
        find_descriptor=find_descriptor, endpoint_direction=lambda address: address & 0x80, ENDPOINT_IN=0x80, ENDPOINT_OUT=0x00,
        dispose_resources=lambda device: device.calls.append('dispose') or device.claimed.clear(),
        get_string=lambda device, index: device.serial, claim_interface=lambda device, number: device.claim(number))
    monkeypatch.setitem(sys.modules, 'usb', usb)
    monkeypatch.setitem(sys.modules, 'usb.core', usb.core)
    monkeypatch.setitem(sys.modules, 'usb.util', usb.util)
    monkeypatch.setattr(backends, '_libusb', lambda: libusb)
    return found


@pytest.fixture
def on_usb(pyusb):
    def install(printer, product=0x2073):
        device = Device(printer, product)
        pyusb.append(device)
        return device
    return install


def test_t50_on_usb_prints_as_katasymbol_editor(on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    device = on_usb(printer)
    label = _Label((320, 240), [(0, 0, 40, 240)])
    assert send(USB, T50, 'supvan40x30', [label]) == ''
    assert printer.wrong == []
    streams, speed = t50_expected(label.generate(), usb=True)
    # Its roll read, checked, started with 1, each stream announced by its length and committed with its speed
    assert printer.sent(protocol.RETURN_MAT, protocol.CHECK_DEVICE, protocol.START_PRINT, protocol.NEXT_ZIPPEDBULK,
                        protocol.BUF_FULL) == [
        (protocol.RETURN_MAT, 0, 0), (protocol.CHECK_DEVICE, 0, 0), (protocol.START_PRINT, 1, 0),
        *[step for stream in streams for step in ((protocol.NEXT_ZIPPEDBULK, len(stream), 0),
                                                  (protocol.BUF_FULL, len(stream), speed))]]
    assert [stream for _, _, stream, _ in printer.commits] == streams and speed == 60
    # No record for a roll with its tag
    assert printer.records == [] and printer.sent(protocol.SET_RFID_DATA) == []
    # Its HID interface taken from usbhid and given back
    assert device.calls == [('detach', 0), 'dispose', ('attach', 0)] and device.bound == {0}


@pytest.mark.parametrize('product, model, name', [(0x2073, T50, 'Supvan T50M Pro'), (0x2075, T80, 'Supvan T80M'),
                                                  (0x207f, T50, 'Supvan T50M Pro'), (0x2079, T80, 'Supvan A80 Pro')])
def test_t50_and_t80_on_usb_are_known_by_their_product_id(on_usb, product, model, name):
    address = f'usb://0x1820:0x{product:04x}/A1'
    assert supvan.DRIVER.model_of(address) == model and supvan.DRIVER.device_name(address) == name
    on_usb(Printer(FAMILY[model], T50_ROLL, usb=True), product)
    state = supvan.DRIVER.status(address, model)
    assert (state['errors'], state['device_name'], state['media_width'], state['media_length']) == ([], name, 40, 30)
    # Reached on their HID interface, which they show alone
    assert (0x1820, product) in supvan.DRIVER.usb_hid_ids



def test_t50_and_t80_on_usb_are_found_on_their_hid_interface(pyusb, on_usb):
    on_usb(Printer(protocol.T50, usb=True), 0x2073)
    assert backends.found_printers(backends.listing()) == ([('usb://0x1820:0x2073/A1', '')], [], {})
    assert supvan.DRIVER.model_of('usb://0x1820:0x2073/A1') == T50
    # Not a printer of another vendor, nor of a product left out, e.g. a T50 Plus+ of 300 dpi
    assert supvan.DRIVER.model_of('usb://0x1820:0x207c') is None
    assert supvan.DRIVER.model_of('usb://0x0922:0x2073') is None


def test_t50m_takes_buffers_of_40000_bytes_at_speed_20(on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb='t50m')
    on_usb(printer, protocol.T50M)
    label = _Label((320, 240), [(0, 0, 320, 240)])
    assert send('usb://0x1820:0x2070/A1', T50, 'supvan40x30', [label]) == ''
    assert printer.wrong == []
    ((_, speed, _, buffers),) = printer.commits
    assert speed == 20 and [len(buffer) for buffer in buffers] == [protocol.T50M_BUFFER]


def test_t50_on_usb_waits_while_its_buffer_is_full(on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    printer.full_polls = 3
    on_usb(printer)
    labels = [_Label((320, 240), [(0, 0, 20, 240)]), _Label((320, 240), [(0, 0, 10, 240)])]
    assert send(USB, T50, 'supvan40x30', labels) == ''
    # Asked while the page before fills the buffer, its first stream sent once it has room
    commits = [i for i, command in enumerate(printer.commands) if command[0] == protocol.BUF_FULL]
    between = printer.commands[commits[0]:commits[1]]
    assert len(commits) == 2 and sum(command[0] == protocol.INQUIRY_STA for command in between) == 4
    # Only the last page ends the job
    assert [bool(buffers[-1][2] & protocol.JOB_END) for _, _, _, buffers in printer.commits] == [False, True]


@pytest.mark.parametrize('model, address, le', [(T50, DEVICE, True), (T50, CLASSIC, False), (T80, CLASSIC, False)])
def test_t50_and_t80_on_bluetooth_take_the_frames_of_the_android_app(on_bluetooth, model, address, le):
    printer = on_bluetooth(Printer(FAMILY[model], T50_ROLL))
    head = protocol.HEADS[FAMILY[model]]
    label = _Label((320, 240), [(0, 0, 40, 240)])
    assert send(address, model, 'supvan40x30', [label]) == ''
    assert printer.wrong == []
    streams, speed = t50_expected(label.generate(), usb=False, head=head)
    assert [(a, b, stream) for a, b, stream, _ in printer.commits] == [(len(stream), speed, stream) for stream in streams]
    # Over Bluetooth LE or on channel 1 of classic Bluetooth, where the address names it
    assert printer.links[0].le is le and (le or printer.links[0].channel == 1)


def test_t80_turns_the_labels_of_its_cable_and_index_rolls(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.T80, roll(uuid='04A1B2C3D4E580', catalog=5414, across=73, along=25)))
    label = _Label((576, 200), [(0, 0, 40, 200)])
    assert send(DEVICE, T80, 'supvan73x25', [label]) == ''
    data, bpc = protocol.columns(protocol.t50_raster(label.generate(), 576, turned=True))
    (_, _, _, buffers), = printer.commits
    assert buffers == buffers_of(protocol.t50_streams(data, bpc, 4, 1, True, False)[0], protocol.BUFFER)
    assert data != protocol.columns(protocol.t50_raster(label.generate(), 576))[0]


def test_t50_on_bluetooth_le_waits_for_no_answer_to_its_data_frames(on_bluetooth, monkeypatch):
    # Classic Bluetooth carries on without one after 2 s, Bluetooth LE waits not at all
    monkeypatch.setattr(link, 'ACK_WAIT', 0.5)
    printer = on_bluetooth(Printer(protocol.T50, T50_ROLL))
    label = _Label((320, 240), [(0, 0, 320, 240)])
    started = time.monotonic()
    assert send(DEVICE, T50, 'supvan40x30', [label]) == ''
    assert time.monotonic() - started < 0.5
    printer.acks = False
    started = time.monotonic()
    assert send(CLASSIC, T50, 'supvan40x30', [label]) == '' and printer.wrong == []
    frames = sum(len(protocol.data_frames(stream)) for _, _, stream, _ in printer.commits[1:])
    assert time.monotonic() - started >= frames * 0.5


# E10, E11 and E12 ----------------------------------------------------------

E_ROLL = roll()


def lying(size, black=()):
    """A label of the E10, E11 or E12 as the label designer draws it, lying."""
    across, along = supvan.BY_ID[size].dots_printable
    return _Label((along or 160, across), black)


@pytest.mark.parametrize('address', [DEVICE, CLASSIC])
def test_e10_prints_as_suprint_and_the_ios_app(on_bluetooth, address):
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL, name='E10pro'))
    label = lying('supvan12x40', [(0, 0, 8, 88)])
    assert send(address, E10, 'supvan12x40', [label]) == ''
    assert printer.wrong == []
    # Drawn as the label designer shows it, its left end first, on the middle 88 dots
    data, _ = protocol.columns(protocol.e_raster(label.generate()))
    streams, counts, back = protocol.e10_job([data], 4, True, 3, protocol.CUT_LAST, address == DEVICE)
    # Die-cut with gaps of 3 mm, as the roll tells: (6.5 - 3) mm pulled back
    assert [buffers for _, _, _, buffers in printer.commits] == [buffers_of([s], protocol.E_BUFFER) for s in streams]
    assert back == 28
    # No CHECK_DEVICE; its density by its head rate, its blank start pulled back, each stream committed with 0
    assert printer.sent(protocol.CHECK_DEVICE, protocol.SET_HEADRATE, protocol.START_PRINT, protocol.PAPER_BACK,
                        protocol.BUF_FULL) == [(protocol.SET_HEADRATE, 110, 0), (protocol.START_PRINT, 0, 0),
                                               (protocol.PAPER_BACK, back, 0), (protocol.BUF_FULL, 0, 0)]
    # Its data frames with what the frame before had at their end, as SUPRINT sends them
    assert [got for got in printer.frames if got[5] == 0x02] == protocol.data_frames(streams[0], stale=True)


def test_e10_on_bluetooth_le_sends_no_frame_marker_in_a_write(on_bluetooth):
    # The iOS app adds a dot where a write would start with what looks like a frame
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL))
    label = lying('supvan12x40', [(0, 0, 320, 88)])
    assert send(DEVICE, E10, 'supvan12x40', [label]) == ''
    data, _ = protocol.columns(protocol.e_raster(label.generate()))
    streams = protocol.e10_job([data], 4, True, 3, ble=True)[0]
    assert [buffers for _, _, _, buffers in printer.commits] == [buffers_of([s], protocol.E_BUFFER) for s in streams]


def paced(monkeypatch, printer):
    """What the link writes and the pauses between, in one list, the
    pauses as ('pause', seconds)."""
    log = []
    monkeypatch.setattr(link, 'PIECE_PAUSE', 0.001)
    monkeypatch.setattr(link, 'SLOW_PAUSE', 0.002)
    monkeypatch.setattr(link, 'time', SimpleNamespace(sleep=lambda seconds: log.append(('pause', seconds)),
                                                     monotonic=time.monotonic))
    heard = printer.heard

    def logged(data):
        log.append(len(data))
        return heard(data)
    printer.heard = logged
    return log


def frame_writes(log):
    """The writes and pauses of the first data frame, from its first piece
    to the last pause before the next write of a command."""
    start = log.index(next(entry for entry in log if entry in (128, 512)))
    end = next(i for i in range(start, len(log)) if log[i] == 16)
    return log[start:end]


@pytest.mark.parametrize('model, address, name, writes', [
    # Four pieces of 128 bytes 10 ms apart on Bluetooth LE (the iOS app, supvan-e12, Katasymbol)
    (E10, DEVICE, '', [128, ('pause', 0.001)] * 4),
    (E12, DEVICE, '', [128, ('pause', 0.001)] * 4),
    (T50, DEVICE, '', [128, ('pause', 0.001)] * 4),
    # 50 ms more before each but the first on an E11, and on classic Bluetooth an E10 with an E in its name
    (E11, DEVICE, '', [128, ('pause', 0.001)] + [('pause', 0.002), 128, ('pause', 0.001)] * 3),
    (E10, CLASSIC, 'E10pro', [128, ('pause', 0.001)] + [('pause', 0.002), 128, ('pause', 0.001)] * 3),
    # Another E10 there takes it whole (SUPRINT)
    (E10, CLASSIC, 'T0179G2507010001', [512, ('pause', 0.001)])])
def test_data_frames_are_written_as_each_app_writes_them(on_bluetooth, monkeypatch, model, address, name, writes):
    printer = on_bluetooth(Printer(FAMILY[model], T50_ROLL if model == T50 else E_ROLL, name=name))
    log = paced(monkeypatch, printer)
    size = 'supvan40x30' if model == T50 else 'supvan12x40' + {E11: '-e11', E12: '-e12'}.get(model, '')
    label = _Label((320, 240), [(0, 0, 40, 240)]) if model == T50 else lying(size, [(0, 0, 8, 88)])
    assert send(address, model, size, [label]) == ''
    assert frame_writes(log) == writes


def test_e10_that_does_not_answer_a_data_frame_is_given_up(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL))
    printer.acks = False
    assert send(DEVICE, E10, 'supvan12x40', [lying('supvan12x40', [(0, 0, 8, 88)])]) == supvan.NO_ANSWER
    # Stopped where it prints, nothing committed
    assert printer.commits == [] and printer.sent(protocol.STOP_PRINT) == [(protocol.STOP_PRINT, 0, 0)]


def test_e11_prints_as_g15print(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E11, E_ROLL))
    printer.dpi = 750
    label = lying('supvan12x40-e11', [(0, 0, 8, 88)])
    assert send(DEVICE, E11, 'supvan12x40-e11', [label]) == ''
    assert printer.wrong == []
    # Its roll read again, its print position set, its dots a mm asked first
    assert printer.sent(protocol.STRD_MAT, protocol.BLT_CONTROL, protocol.SET_H_SHIFT, protocol.SET_V_SHIFT, protocol.CHECK_DEVICE,
                        protocol.READ_DPI, protocol.START_PRINT, protocol.BUF_FULL) == [
        (protocol.STRD_MAT, 0, 0), (protocol.BLT_CONTROL, 0, 0), (protocol.SET_H_SHIFT, 0, 0), (protocol.SET_V_SHIFT, 0, 0),
        (protocol.CHECK_DEVICE, 0, 0), (protocol.READ_DPI, 0, 0), (protocol.START_PRINT, 0, 0), (protocol.BUF_FULL, 0, 0)]
    # Its blank ends by its dots a mm, not sent
    data, _ = protocol.columns(protocol.e_raster(label.generate()))
    margins = protocol.e11_margins(40, len(data) // 12, False, 7.5)
    streams = protocol.e11_label(data, 4, True, margins)
    assert [buffers for _, _, _, buffers in printer.commits] == [buffers_of([s], protocol.E_BUFFER) for s in streams]
    assert margins == (6, 6) and len(data) // 12 == 288


def test_e11_is_reached_on_fee7_first(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E11, E_ROLL), characteristics={link.FEE7[0]})
    assert supvan.DRIVER.status(DEVICE, E11)['errors'] == []
    assert printer.links[0].characteristic == link.FEE7[0] and printer.links[0].notify is None
    assert not printer.links[0].options['write_requests']


def test_a_printer_without_the_first_characteristics_is_reached_on_the_next(on_bluetooth):
    # e.g. an E11 on e0ff, its service is unknown
    printer = on_bluetooth(Printer(protocol.E11, E_ROLL), characteristics={link.E0FF[0]})
    assert supvan.DRIVER.status(DEVICE, E11)['errors'] == []
    assert [le.characteristic for le in printer.links] == [link.E0FF[0]]
    # Those that reached it are kept
    assert link._characteristics[devices.lock_key(DEVICE)] == link.E0FF


def test_a_device_without_them_is_no_supvan_printer(on_bluetooth):
    on_bluetooth(Printer(protocol.E12), characteristics=set())
    with pytest.raises(devices.Refused):
        supvan.DRIVER.status(DEVICE, E12)
    assert send(DEVICE, E12, 'supvan12x40-e12', [lying('supvan12x40-e12')]) == supvan.NOT_SUPVAN


def test_e12_prints_each_label_as_a_job_of_its_own(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    labels = [lying('supvan12x40-e12', [(0, 0, 8, 96)]), lying('supvan12x40-e12', [(200, 0, 304, 96)])]
    assert send(DEVICE, E12, 'supvan12x40-e12', labels) == ''
    assert printer.wrong == []
    # Checked and started for each label, its ribbon end told after the first not taken for an error
    assert printer.sent(protocol.CHECK_DEVICE, protocol.START_PRINT) == [(protocol.CHECK_DEVICE, 0, 0), (protocol.START_PRINT, 0, 0)] * 2
    assert 'ribbon_end' in printer.flags
    for label, (a, speed, stream, buffers) in zip(labels, printer.commits):
        # Its blank ends fed, not sent, turned onto the head
        whole = Image.new('1', (320, 96), 1)
        whole.paste(label.generate(), (8, 0))
        streams, expected_speed = protocol.e12_streams(protocol.columns(protocol.e12_raster(whole))[0], 4)
        assert ([stream], (a, speed)) == (streams, (len(stream), expected_speed))


def test_e12_that_does_not_answer_a_data_frame_is_printed_on(on_bluetooth, monkeypatch):
    monkeypatch.setattr(link, 'ACK_WAIT', 0.2)
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    printer.acks = False
    started = time.monotonic()
    assert send(DEVICE, E12, 'supvan12x40-e12', [lying('supvan12x40-e12', [(0, 0, 8, 96)])]) == ''
    # Each frame waited for as supvan-e12 does
    assert len(printer.commits) == 1 and time.monotonic() - started >= 0.2


@pytest.mark.parametrize('model, size', [(E10, 'supvan12x40'), (E11, 'supvan12x40-e11'), (E12, 'supvan12x40-e12')])
def test_an_unknown_tape_is_printed_on_by_the_e_series(on_bluetooth, model, size):
    printer = on_bluetooth(Printer(FAMILY[model], roll(uuid='00' * 7, code='00' * 8)))
    printer.flags.add('label_mode_error')
    assert supvan.DRIVER.status(DEVICE, model)['errors'] == []
    assert send(DEVICE, model, size, [lying(size, [(0, 0, 8, 88)])]) == '' and len(printer.commits) == 1


def test_an_unknown_roll_stops_a_t50_on_bluetooth_not_on_usb(on_bluetooth, on_usb):
    printer = on_bluetooth(Printer(protocol.T50, T50_ROLL))
    printer.flags.add('label_mode_error')
    label = _Label((320, 240), [(0, 0, 40, 240)])
    assert send(DEVICE, T50, 'supvan40x30', [label]) == supvan.NOT_RECOGNIZED and printer.commits == []
    usb = Printer(protocol.T50, T50_ROLL, usb=True)
    usb.flags.add('label_mode_error')
    on_usb(usb)
    assert send(USB, T50, 'supvan40x30', [label]) == '' and len(usb.commits) == 1


@pytest.mark.parametrize('flags, model, text', [
    ({'cover_open'}, E10, 'The cover of the printer is open'),
    ({'label_not_installed', 'label_rw_error'}, E10, supvan.NO_LABELS),
    ({'label_end'}, E12, supvan.NO_LABELS),
    ({'ribbon_rw_error'}, E10, 'The roll is not seated right, put it in again'),
    ({'low_battery'}, E11, 'The battery of the printer is low'),
    ({'head_temp_high'}, E12, 'The printhead is too hot'),
    ({'ribbon_end'}, T50, 'The roll is almost used up'),
    ({'label_rw_error'}, T50, supvan.NOT_RECOGNIZED)])
def test_what_stops_a_job_is_told_plainly(on_bluetooth, flags, model, text):
    printer = on_bluetooth(Printer(FAMILY[model], T50_ROLL if model == T50 else E_ROLL))
    printer.flags |= flags
    state = supvan.DRIVER.status(DEVICE, model)
    assert (state['errors'][0], state['status_type']) == (text, 'Error occurred')
    size = 'supvan40x30' if model == T50 else 'supvan12x40' + {E11: '-e11', E12: '-e12'}.get(model, '')
    label = _Label((320, 240)) if model == T50 else lying(size)
    assert send(DEVICE, model, size, [label]) == text and printer.commits == []
    assert text in supvan.DRIVER.refusals


def test_a_low_battery_is_told_without_an_error_where_it_prints(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL))
    printer.flags.add('low_battery')
    state = supvan.DRIVER.status(DEVICE, E10)
    assert (state['errors'], state['battery_low']) == ([], True)


def test_a_printer_that_prints_is_told_as_printing(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    printer.printing = True
    state = supvan.DRIVER.status(DEVICE, E12)
    assert (state['errors'], state['status_type'], state['phase_type']) == ([], 'Printing', 'Printing state')
    # Its roll is not asked meanwhile
    assert printer.sent(protocol.RETURN_MAT) == []
    assert send(DEVICE, E12, 'supvan12x40-e12', [lying('supvan12x40-e12')]) == supvan.BUSY


@pytest.mark.parametrize('model, rolled, width, length, kind', [
    (E10, roll(), 12, 40, 'Die-cut labels'),
    # Continuous tape tells a length it has none of
    (E12, roll(catalog=25001, kind=0, across=15, along=50, gap=0), 15, 0, 'Continuous roll'),
    (T50, roll(uuid='04A1B2C3D4E580', catalog=5306, across=52, along=52), 52, 52, 'Round die-cut labels'),
    # A roll without its tag tells none
    (T50, BLANK_ROLL, None, 0, 'Die-cut labels')])
def test_the_roll_in_the_printer_is_told(on_bluetooth, model, rolled, width, length, kind):
    on_bluetooth(Printer(FAMILY[model], rolled))
    state = supvan.DRIVER.status(DEVICE, model)
    assert (state['media_width'], state['media_length'], state['media_type']) == (width, length, kind)


def test_the_label_designer_picks_the_labels_of_the_roll(on_bluetooth, tmp_path):
    on_bluetooth(Printer(protocol.E12, roll(catalog=25005, across=15, along=30)))
    client = make_client(tmp_path, model=E12, printer=DEVICE)
    found = client.get(STATUS).get_json()['printers'][0]
    assert (found['tape']['id'], found['tape']['assumed']) == ('supvan15x30-e12', False)


# The roll without a tag ----------------------------------------------------

def test_t50_on_usb_gets_the_record_of_the_label_size_for_a_roll_without_a_tag(on_usb):
    printer = Printer(protocol.T50, BLANK_ROLL, usb=True)
    # It cannot read the tag of the roll then (heeen docs/PROTOCOL.md:201-207)
    printer.flags.add('label_rw_error')
    on_usb(printer)
    # Not told as an error on USB, where it gets the record when printing
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == ''
    # The record of the vendor's desktop editor for 40 x 30 mm die-cut labels with gaps of 3 mm
    assert printer.records == [protocol.rfid_record(kind=protocol.DIE_CUT, across=40, along=30, gap=3)]
    assert printer.sent(protocol.SET_RFID_DATA) == [(protocol.SET_RFID_DATA, 80, 0)]
    # Given once it is idle, before the job starts
    assert printer.commands.index((protocol.CHECK_DEVICE, 0, 0)) < printer.commands.index((protocol.SET_RFID_DATA, 80, 0)) \
        < printer.commands.index((protocol.START_PRINT, 1, 0))
    assert len(printer.commits) == 1 and printer.wrong == []


def test_a_roll_with_its_tag_is_never_written_over(on_usb):
    printer = Printer(protocol.T50, roll(uuid='04A1B2C3D4E580', catalog=5300, across=50, along=30), usb=True)
    on_usb(printer)
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240))]) == ''
    assert printer.records == [] and printer.sent(protocol.SET_RFID_DATA) == []


@pytest.mark.parametrize('given, size, again', [
    # Its own record of another label size is given anew, of the same one not
    (protocol.rfid_record(across=50, along=30), 'supvan40x30', True),
    (protocol.rfid_record(across=40, along=30), 'supvan40x30', False),
    # Of continuous paper, of no length
    (protocol.rfid_record(across=40, along=30), 'supvan50', True)])
def test_a_record_given_before_is_given_anew_for_another_label_size(on_usb, given, size, again):
    printer = Printer(protocol.T50, usb=True)
    printer._take_record(given)
    printer.records.clear()
    on_usb(printer)
    label = supvan.BY_ID[size]
    assert send(USB, T50, size, [_Label((label.dots_printable[0], label.dots_printable[1] or 80))]) == ''
    kind = protocol.CONTINUOUS if label.form_factor == supvan.FormFactor.ENDLESS else protocol.DIE_CUT
    expected = protocol.rfid_record(kind=kind, across=label.tape_size[0], along=label.tape_size[1], gap=round(label.gap))
    assert printer.records == ([expected] if again else [])


def test_a_roll_without_a_tag_is_refused_on_bluetooth_without_a_record(on_bluetooth):
    # How a T50 takes one there is not known
    printer = on_bluetooth(Printer(protocol.T50, BLANK_ROLL))
    printer.flags.add('label_rw_error')
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == [supvan.NOT_RECOGNIZED]
    assert send(DEVICE, T50, 'supvan40x30', [_Label((320, 240))]) == supvan.NOT_RECOGNIZED
    assert printer.sent(protocol.SET_RFID_DATA) == [] and printer.commits == []


def test_the_record_is_waited_for_until_the_printer_tells_it(on_usb, monkeypatch):
    printer = Printer(protocol.T50, BLANK_ROLL, usb=True)
    on_usb(printer)
    # It tells a half-written UID for a moment (heeen printer.rs:196-242)
    take = printer._take_record

    def slowly(record):
        take(record)
        printer.roll, later = bytes.fromhex('00001000000000') + printer.roll[7:], printer.roll
        printer.later = later
    printer._take_record = slowly
    answer = printer._answer

    def told(command):
        if command == protocol.RETURN_MAT and getattr(printer, 'later', None) and printer.records:
            printer.asked_later = getattr(printer, 'asked_later', 0) + 1
            if printer.asked_later == 2:
                printer.roll = printer.later
        return answer(command)
    printer._answer = told
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240))]) == ''
    commands = [command for command, _, _ in printer.commands]
    assert commands[commands.index(protocol.SET_RFID_DATA) + 1:commands.index(protocol.START_PRINT)] == \
        [protocol.RETURN_MAT] * 2 + [protocol.INQUIRY_STA]


# Status ---------------------------------------------------------------------

def test_one_status_request_is_outstanding_at_most(on_bluetooth, monkeypatch):
    monkeypatch.setattr(supvan, 'STATUS_LOST', 0.5)
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    assert supvan.DRIVER.status(DEVICE, E12, fresh=True)['errors'] == []
    asked = len(printer.sent(protocol.INQUIRY_STA))
    # Its answer late: the last state is told, the polls meanwhile only read
    printer.held = True
    printer.flags.add('cover_open')
    for _ in range(3):
        assert supvan.DRIVER.status(DEVICE, E12, fresh=True)['errors'] == []
    assert len(printer.sent(protocol.INQUIRY_STA)) == asked + 1
    # It came: taken, the roll asked after it
    printer.held = False
    assert supvan.DRIVER.status(DEVICE, E12, fresh=True)['errors'] == ['The cover of the printer is open']
    assert len(printer.sent(protocol.INQUIRY_STA)) == asked + 1
    # Asked again, then lost after STATUS_LOST: it does not answer, the poll then asks anew
    printer.held = True
    with pytest.raises(OSError):
        for _ in range(20):
            supvan.DRIVER.status(DEVICE, E12, fresh=True)
            time.sleep(0.05)
    assert len(printer.sent(protocol.INQUIRY_STA)) == asked + 3


def test_a_printer_that_saves_energy_is_not_waited_for(on_bluetooth, monkeypatch):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    assert supvan.DRIVER.status(DEVICE, E12)['errors'] == []
    supvan.DRIVER.ask_again(DEVICE)
    printer.held = True
    with pytest.raises(OSError):
        supvan.DRIVER.status(DEVICE, E12)


@pytest.mark.parametrize('model, address', [(T50, CLASSIC), (E10, CLASSIC), (E12, DEVICE)])
def test_the_first_command_lost_on_a_new_connection_is_asked_again(on_bluetooth, model, address):
    printer = on_bluetooth(Printer(FAMILY[model], T50_ROLL if model == T50 else E_ROLL))
    printer.lose_first = True
    assert supvan.DRIVER.status(address, model)['errors'] == []
    supvan.DRIVER.ask_again(address)
    # Not on the connection kept
    assert supvan.DRIVER.status(address, model)['errors'] == [] and printer.connections == 1
    transports._kept.clear()
    size = 'supvan40x30' if model == T50 else 'supvan12x40' + ('-e12' if model == E12 else '')
    label = _Label((320, 240), [(0, 0, 40, 240)]) if model == T50 else lying(size, [(0, 0, 8, 88)])
    assert send(address, model, size, [label]) == '' and len(printer.commits) == 1


def test_a_printer_that_does_not_answer_is_told_so(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    printer.silent = {protocol.INQUIRY_STA}
    with pytest.raises(OSError):
        supvan.DRIVER.status(DEVICE, E12)
    assert send(DEVICE, E12, 'supvan12x40-e12', [lying('supvan12x40-e12')]) == supvan.NO_ANSWER


# The connection kept ------------------------------------------------------------

def test_one_connection_is_kept_for_status_and_jobs(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    assert supvan.DRIVER.followed(DEVICE, E12) and supvan.DRIVER.keeps_connection(DEVICE, E12)
    assert supvan.DRIVER.followed_status(DEVICE, E12)['errors'] == []
    assert send(DEVICE, E12, 'supvan12x40-e12', [lying('supvan12x40-e12', [(0, 0, 8, 96)])]) == ''
    assert supvan.DRIVER.followed_status(DEVICE, E12)['errors'] == []
    assert printer.connections == 1 and printer.closed == 0 and len(transports._kept) == 1
    # Closed once unused for KEEP_UNUSED seconds
    assert transports._kept[devices.lock_key(DEVICE)].timer.interval <= transports.KEEP_UNUSED


def test_a_followed_printer_is_asked_its_status_itself(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    supvan.DRIVER.status(DEVICE, E12)
    asked = len(printer.sent(protocol.INQUIRY_STA))
    # Others are told its last answer
    supvan.DRIVER.status(DEVICE, E12)
    assert len(printer.sent(protocol.INQUIRY_STA)) == asked
    supvan.DRIVER.followed_status(DEVICE, E12)
    assert len(printer.sent(protocol.INQUIRY_STA)) == asked + 1


def test_a_printer_that_saves_energy_is_let_go_soon(on_bluetooth, monkeypatch):
    closing_soon(monkeypatch)
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL))
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    assert not supvan.DRIVER.followed(DEVICE, E10)
    assert supvan.DRIVER.status(DEVICE, E10)['errors'] == []
    assert closed(printer, 1)
    assert send(DEVICE, E10, 'supvan12x40', [lying('supvan12x40', [(0, 0, 8, 88)])]) == ''
    assert closed(printer, 2) and printer.connections == 2


def test_a_followed_printer_that_is_off_is_asked_again_every_10_s(on_bluetooth, monkeypatch):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    tries = []

    class Off:
        def __init__(self, *args, **kwargs):
            tries.append(args)
            raise OSError(errno.EHOSTDOWN, 'Host is down')
    monkeypatch.setattr(transports, 'LeLink', Off)
    for _ in range(3):
        with pytest.raises(OSError):
            supvan.DRIVER.followed_status(DEVICE, E12)
    assert len(tries) == 1
    monkeypatch.setattr(devices, 'ASK_AGAIN', 0)
    with pytest.raises(OSError):
        supvan.DRIVER.followed_status(DEVICE, E12)
    assert len(tries) == 2 and printer.connections == 0


# Found on Bluetooth -------------------------------------------------------

@pytest.mark.parametrize('name, model, shown', [
    ('T0117A2410211517', T50, 'Supvan T50M Pro'), ('T0148B2507018663', T50, 'Supvan T50M Pro'),
    ('T0046A2410211517', T50, 'Supvan T50 Pro'), ('t0193a0000000001', T80, 'Supvan T80 Max'),
    ('T0179G2507010001', E10, 'Supvan E10'), ('T0236A0000000001', E10, 'Supvan T10'),
    ('T0182A2507162197', E11, 'Supvan E11'), ('T0195A260420I470', E12, 'Supvan E12')])
def test_printers_are_found_on_bluetooth_le_by_their_names(name, model, shown):
    assert supvan.DRIVER.found_on_bluetooth({'address': MAC, 'name': name, 'le': True, 'services': []}) == (DEVICE, model)
    assert supvan.DRIVER.model_of(DEVICE) == model and supvan.DRIVER.device_name(DEVICE) == shown


@pytest.mark.parametrize('name, found', [('T0117A2410211517', (CLASSIC, T50)), ('T0126E2507010001', (CLASSIC, E10)),
                                         ('T0195A260420I470', None)])
def test_printers_found_on_classic_bluetooth_only_are_reached_there(name, found):
    # Where it has it, the E11 and E12 do not
    device = {'address': MAC, 'name': name, 'le': False, 'classic': True, 'services': []}
    assert supvan.DRIVER.found_on_bluetooth(device) == found


@pytest.mark.parametrize('name', ['T0999A0000000001', 'E12', 'G15', 'T10', 'P21', 'T0', ''])
def test_other_names_are_no_supvan_printers(name):
    assert supvan.DRIVER.found_on_bluetooth({'address': MAC, 'name': name, 'le': True, 'services': []}) is None
    assert supvan.DRIVER.model_of(DEVICE) is None


@pytest.mark.parametrize('name, model', [('T0053A0000000001', 'E16'), ('T0047A0000000001', 'T16'), ('T0069A0000000001', 'A16')])
def test_printers_of_another_protocol_are_refused(on_bluetooth, name, model):
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL))
    assert supvan.DRIVER.found_on_bluetooth({'address': MAC, 'name': name, 'le': True, 'services': []}) == (DEVICE, E10)
    text = f'This printer is a Supvan {model}, Labelburg cannot print on it'
    state = supvan.DRIVER.status(DEVICE, E10)
    assert (state['errors'], state['device_name']) == ([text], f'Supvan {model}')
    assert send(DEVICE, E10, 'supvan12x40', [lying('supvan12x40')]) == text
    # Nothing sent to it
    assert printer.commands == [] and text in supvan.DRIVER.refusals


def test_a_printer_set_up_by_its_address_tells_its_name(on_bluetooth):
    # A search never heard it: it answers RD_DEV_NAME, once
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL, name='E16'))
    text = 'This printer is a Supvan E16, Labelburg cannot print on it'
    assert supvan.DRIVER.status(DEVICE, E10)['errors'] == [text]
    assert send(DEVICE, E10, 'supvan12x40', [lying('supvan12x40')]) == text
    assert printer.sent(protocol.RD_DEV_NAME) == [(protocol.RD_DEV_NAME, 0, 0)] and printer.commits == []


def test_a_printer_of_another_family_is_told_to_be_chosen_as_that(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL, name='G15'))
    text = 'This printer is a Supvan E12, choose that model for it'
    assert supvan.DRIVER.status(DEVICE, E10)['errors'] == [text]
    assert send(DEVICE, E10, 'supvan12x40', [lying('supvan12x40')]) == text and printer.commits == []
    # Its name answered names the family, shown by the model of it
    assert supvan.DRIVER.model_of(DEVICE) == E12 and supvan.DRIVER.device_name(DEVICE) == 'Supvan E12'


# Jobs refused or stopped ------------------------------------------------------

@pytest.mark.parametrize('model, address, prepare, text', [
    (T50, DEVICE, lambda printer: printer.flags.add('device_busy'), supvan.BUSY),
    (T50, DEVICE, lambda printer: setattr(printer, 'printing', True), supvan.BUSY),
    (T50, USB, lambda printer: setattr(printer, 'printing', True), supvan.BUSY),
    (E11, DEVICE, lambda printer: printer.flags.add('device_busy'), supvan.BUSY),
    (E10, DEVICE, lambda printer: printer.flags.add('device_busy'), supvan.BUSY),
    (E10, CLASSIC, lambda printer: printer.flags.add('device_busy'), supvan.BUSY),
    (E10, DEVICE, lambda printer: setattr(printer, 'printing', True), supvan.BUSY),
    (T50, DEVICE, lambda printer: setattr(printer, 'starts', False), supvan.NOT_STARTED),
    (E10, DEVICE, lambda printer: setattr(printer, 'starts', False), supvan.NOT_STARTED),
    (E12, DEVICE, lambda printer: setattr(printer, 'starts', False), supvan.NOT_STARTED),
    # Stopped on the printer while the job is sent
    (T50, DEVICE, lambda printer: setattr(printer, 'drops', 1), supvan.STOPPED),
    (E10, CLASSIC, lambda printer: setattr(printer, 'drops', 1), supvan.STOPPED),
    (E11, DEVICE, lambda printer: setattr(printer, 'drops', 1), supvan.STOPPED)])
def test_a_job_the_printer_does_not_take_is_told_plainly(on_bluetooth, on_usb, model, address, prepare, text):
    printer = Printer(FAMILY[model], T50_ROLL if model == T50 else E_ROLL, usb=address == USB)
    if address == USB:
        on_usb(printer)
    else:
        on_bluetooth(printer)
    prepare(printer)
    size = 'supvan40x30' if model == T50 else 'supvan12x40' + {E11: '-e11', E12: '-e12'}.get(model, '')
    label = _Label((320, 240), [(0, 0, 40, 240)]) if model == T50 else lying(size, [(0, 0, 8, 88)])
    assert send(address, model, size, [label]) == text and printer.commits == []
    assert text in supvan.DRIVER.refusals


def test_a_label_too_dense_for_the_printer_is_refused(on_bluetooth, monkeypatch):
    on_bluetooth(Printer(protocol.T50, T50_ROLL))

    def dense(*args, **kwargs):
        raise protocol.TooDense('a buffer takes 5000 bytes compressed')
    monkeypatch.setattr(jobs, 't50_pages', dense)
    assert send(DEVICE, T50, 'supvan40x30', [_Label((320, 240))]) == supvan.TOO_DENSE


@pytest.mark.parametrize('model, address', [(T50, DEVICE), (T50, USB), (E10, DEVICE), (E11, DEVICE), (E12, DEVICE)])
def test_the_labels_printed_are_told_as_the_printer_counts_them(on_bluetooth, on_usb, monkeypatch, model, address):
    told, steps = [], []
    monkeypatch.setattr(progress, 'printed', lambda device, n: told.append(n) or steps.append('printed'))
    for step in ('paused', 'resumed', 'counting'):
        monkeypatch.setattr(progress, step, lambda device, *args, step=step: steps.append(step))
    printer = Printer(FAMILY[model], T50_ROLL if model == T50 else E_ROLL, usb=address == USB)
    if address == USB:
        on_usb(printer)
    else:
        on_bluetooth(printer)
    # It counts on from before the job
    printer.count = 7
    size = 'supvan40x30' if model == T50 else 'supvan12x40' + {E11: '-e11', E12: '-e12'}.get(model, '')
    label = _Label((320, 240), [(0, 0, 40, 240)]) if model == T50 else lying(size, [(0, 0, 8, 88)])
    assert send(address, model, size, [label, label]) == ''
    assert told and told[-1] == 2 and told == sorted(told)
    # Its time counted from its start, not from the wait for the printer before
    assert steps[:3] == ['paused', 'resumed', 'counting'] and steps.count('resumed') == 1


# Shared connections ------------------------------------------------------------

def test_reports_sent_unread_are_dropped_before_each_request(on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    device = on_usb(printer)
    # A late answer of a status with its cover open
    late = printer._answer(protocol.INQUIRY_STA)
    printer.flags.add('cover_open')
    late, printer.flags = printer._answer(protocol.INQUIRY_STA), set()
    device.replies.append(late)
    assert supvan.DRIVER.status(USB, T50)['errors'] == []


def test_a_hid_link_writes_reports_of_its_size_and_reads_one_at_a_time(pyusb):
    printer = Printer(protocol.T50, usb=True)
    device = Device(printer)
    pyusb.append(device)
    reports = []
    # Answered once, after both reports
    printer.report = lambda data: reports.append(data) or ([b'\x08' + bytes(7), b'\x09' + bytes(63)] if len(reports) == 2 else [])
    hid = transports.HidLink(USB, 64)
    try:
        hid.request(bytes(range(100)))
        assert reports == [bytes(range(64)), bytes(range(64, 100)) + bytes(28)]
        # Each answer a report, none left: b''
        assert (hid.answer(0.05), hid.answer(0.05)) == (b'\x08' + bytes(7), b'\x09' + bytes(63))
        assert hid.answer(0.05) == b''
    finally:
        hid.close()
    assert device.calls == [('detach', 0), 'dispose', ('attach', 0)]


def uuid16(value):
    return struct.pack('<H', value)


class AttPrinter:
    """A T50 as a raw ATT socket reaches it: ffe9 written with requests, its answers notified on ffe1, one before
    the response to the request that asked it, as a printer may."""

    WRITE, NOTIFY = 0x0010, 0x0012

    def __init__(self, printer, early=b''):
        # early: notified before it answers the request that turns its notifications on;
        # silent: it answers no write; closing: it closes the connection at the next write
        self.printer, self.incoming, self.sent, self.closed, self.early = printer, [], [], 0, early
        self.silent, self.closing, self.gone = False, False, False
        # late: the next write's response comes after it was waited for (late_by seconds where given), before the next
        # one's, an error where late_error; skip: writes it takes no notice of; refuse: those it refuses
        self.late, self.later, self.waited, self.late_error, self.skip, self.refuse = False, [], False, False, 0, 0
        self.late_by, self.due = None, None
        # Characteristics declared after its own, and how many a discovery answer holds
        self.extra, self.page = 0, 8

    def __call__(self, family, kind, proto):
        return self

    def bind(self, address):
        pass

    def connect(self, address):
        self.incoming, self.gone = [bytes([0x02]) + struct.pack('<H', 247)], False
        self.printer.connected(True)

    def settimeout(self, timeout):
        self.timeout = timeout

    def gettimeout(self):
        return transports.CONNECT_WAIT

    def setsockopt(self, *args):
        pass

    def fileno(self):
        return TOLD.fileno()

    def close(self):
        self.closed += 1

    def send(self, pdu):
        if self.gone:
            raise OSError(errno.ENOTCONN, 'Transport endpoint is not connected')
        self.sent.append(pdu)
        op = pdu[0]
        if op == 0x12 and self.later and (self.waited or self.due is not None):
            self.incoming, self.later, self.due = self.incoming + self.later, [], None
        if op == 0x02:
            self.incoming.append(bytes([0x03]) + struct.pack('<H', 247))
        elif op == 0x08:
            start = struct.unpack_from('<H', pdu, 1)[0]
            declared = [(self.WRITE - 1, 0x0c, self.WRITE, uuid16(0xffe9)),
                        (self.NOTIFY - 1, 0x10, self.NOTIFY, uuid16(0xffe1)),
                        *((0x20 + 2 * i, 0x02, 0x21 + 2 * i, uuid16(0xaa00 + i)) for i in range(self.extra))]
            found = [(h, p, v, u) for h, p, v, u in declared if h >= start][:self.page]
            if not found:
                self.incoming.append(bytes([0x01, 0x08]) + struct.pack('<H', start) + b'\x0a')
            else:
                self.incoming.append(bytes([0x09, 7]) + b''.join(struct.pack('<HBH', *entry[:3]) + entry[3] for entry in found))
        elif op == 0x04:
            start, end = struct.unpack_from('<HH', pdu, 1)
            if start <= self.NOTIFY + 1 <= end:
                self.incoming.append(bytes([0x05, 0x01]) + struct.pack('<H', self.NOTIFY + 1) + uuid16(0x2902))
            else:
                self.incoming.append(bytes([0x01, 0x04]) + struct.pack('<H', start) + b'\x0a')
        elif op == 0x12 and struct.unpack_from('<H', pdu, 1)[0] == self.NOTIFY + 1:
            if self.early:
                self.incoming.append(bytes([0x1b]) + struct.pack('<H', self.NOTIFY) + self.early)
            self.incoming.append(bytes([0x13]))
        elif op == 0x12 and self.closing:
            # Closed: the kernel tells it by an empty read
            self.closing, self.gone = False, True
            self.incoming.append(b'')
        elif op == 0x12 and self.silent:
            pass
        elif op == 0x12 and pdu[1:3] == struct.pack('<H', self.WRITE) and self.skip:
            self.skip -= 1
        elif op == 0x12 and pdu[1:3] == struct.pack('<H', self.WRITE) and self.refuse:
            # Attribute not found
            self.refuse -= 1
            self.incoming.append(bytes([0x01, 0x12]) + pdu[1:3] + b'\x0a')
        elif op == 0x12 and self.late and self.late_error:
            self.late, self.later, self.waited = False, [bytes([0x01, 0x12]) + pdu[1:3] + b'\x0e'], False
        elif op in (0x12, 0x52):
            answer = self.printer.heard(pdu[3:])
            answers = [bytes([0x1b]) + struct.pack('<H', self.NOTIFY) + answer] if answer else []
            answers += [bytes([0x13])] if op == 0x12 else []
            if op == 0x12 and self.late:
                self.late, self.later, self.waited = False, answers, False
                self.due = None if self.late_by is None else time.monotonic() + self.late_by
            else:
                self.incoming += answers
        return len(pdu)

    def recv(self, size):
        if not self.incoming and self.later and self.due is not None:
            time.sleep(max(0.0, min(self.due - time.monotonic(), getattr(self, 'timeout', None) or 0)))
            if time.monotonic() < self.due:
                raise socket.timeout('timed out')
            self.incoming, self.later, self.due = self.later, [], None
        if not self.incoming and self.later and self.waited:
            self.incoming, self.later = self.later, []
        if not self.incoming:
            self.waited = bool(self.later)
            # As long as the socket waits, a second at most
            time.sleep(min(getattr(self, 'timeout', None) or 0, 1.0))
            raise socket.timeout('timed out')
        return self.incoming.pop(0)


def test_t50_on_bluetooth_le_is_written_with_requests_its_answers_kept_meanwhile(monkeypatch):
    printer = Printer(protocol.T50, T50_ROLL)
    peer = AttPrinter(printer)
    monkeypatch.setattr(transports.socket, 'socket', peer)
    state = supvan.DRIVER.status(DEVICE, T50)
    assert (state['errors'], state['media_width']) == ([], 40)
    assert {pdu[0] for pdu in peer.sent if len(pdu) > 3 and pdu[1:3] == struct.pack('<H', AttPrinter.WRITE)} == {0x12}
    assert send(DEVICE, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == ''
    assert len(printer.commits) == 1 and printer.wrong == []


# Labels, the label designer and the API ---------------------------------------------

def test_each_family_takes_the_labels_of_its_rolls():
    takes = {model: {label.identifier for label in supvan.LABELS if model in label.models} for model in supvan.MODELS}
    # The T50 up to 52 mm, cropped to its head of 48 mm, the T80 all
    assert {'supvan40x30', 'supvan50x30', 'supvan50', 'supvan52x52'} <= takes[T50] and 'supvan75x40' not in takes[T50]
    assert {'supvan40x30', 'supvan50x30-t80', 'supvan75x40'} <= takes[T80] and 'supvan50x30' not in takes[T80]
    assert supvan.BY_ID['supvan50x30'].dots_printable == (384, 240) and supvan.BY_ID['supvan50x30-t80'].dots_printable == (400, 240)
    # The tapes of the E series on the middle 88 dots, on an E12 96, without the ends an E11 or E12 feeds blank
    assert supvan.BY_ID['supvan12x40'].dots_printable == (88, 320)
    assert supvan.BY_ID['supvan12x40-e11'].dots_printable == (88, 288)
    assert supvan.BY_ID['supvan12x40-e12'].dots_printable == (96, 304)
    assert takes[E10] == {'supvan12x22', 'supvan12x30', 'supvan12x40', 'supvan-cable109', 'supvan14x30', 'supvan14x50',
                          'supvan15x30', 'supvan15x50', 'supvan15'}
    assert supvan.NAMES['supvan15'] == '15 mm endless (Supvan)' and supvan.NAMES['supvan52x52'] == '50 mm round die-cut (Supvan)'
    assert supvan.NAMES['supvan-cable109'] == '12.5 x 109 mm cable labels (Supvan)'
    # The same paper of another model
    assert supvan.DRIVER.label_for('supvan50x30', T80) == 'supvan50x30-t80'
    assert supvan.DRIVER.label_for('supvan12x40', E12) == 'supvan12x40-e12'
    assert supvan.DRIVER.label_for('supvan12x40-e11', E10) == 'supvan12x40'


@pytest.mark.parametrize('model, top_first', [(T50, True), (T80, True), (E10, False), (E11, False), (E12, True)])
def test_the_label_designer_knows_which_end_leaves_the_printer_first(model, top_first):
    capabilities = supvan.DRIVER.capabilities(model)
    assert (capabilities['leaves_turned'], capabilities['cutter'], capabilities['vendor']) == (top_first, False, 'Supvan')


def test_every_refusal_is_a_fixed_message():
    from app.labeldesigner import refusals
    assert set(supvan.DRIVER.refusals) <= set(refusals.MESSAGES)
    assert f'{devices.NOT_SENT}: {supvan.NOT_SUPVAN}' in devices.not_sent_messages()


def test_the_demo_printer_keeps_each_label_as_it_prints(tmp_path):
    q = queue('simulation', E12, 'supvan12x40-e12')
    kept = []
    label = lying('supvan12x40-e12', [(0, 0, 8, 96)])
    supvan.DRIVER.render(q, [{'label': label, 'cut': True}] * 2, lambda img, name: kept.append((img.size, name)))
    assert kept == [((96, 304), 'supvan_0'), ((96, 304), 'supvan_1')]


def test_t50_on_usb_prints_through_the_api(tmp_path, on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    on_usb(printer)
    client = make_client(tmp_path, model=T50, printer=USB)
    found = client.get(STATUS).get_json()['printers'][0]
    assert (found['model'], found['device_name'], found['errors'], found['tape']['id']) == (T50, 'Supvan T50M Pro', [], 'supvan40x30')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'supvan40x30', 'print_type': 'text', 'text': TEXT,
                                                             'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    assert printer.wrong == [] and printer.count == 2
    # One job, the last of its pages ends it
    assert printer.sent(protocol.START_PRINT) == [(protocol.START_PRINT, 1, 0)]


def test_e12_on_bluetooth_le_prints_through_the_api(tmp_path, on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    supvan.DRIVER.found_on_bluetooth({'address': MAC, 'name': NAMES[E12], 'le': True, 'services': []})
    # Its name tells the model, whatever was set up
    client = make_client(tmp_path, model=E10, printer=DEVICE)
    found = client.get(STATUS).get_json()['printers'][0]
    assert (found['model'], found['device_name'], found['tape']['id']) == (E12, 'Supvan E12', 'supvan12x40-e12')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'supvan12x40-e12', 'print_type': 'text',
                                                             'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    assert printer.wrong == [] and printer.count == 2 and printer.connections == 1


# Found in review -------------------------------------------------------------

def test_cable_labels_are_known_by_their_catalog_id(on_bluetooth):
    # The roll tells 12 mm of the 12.5 mm cable labels
    on_bluetooth(Printer(protocol.E10, roll(catalog=25077, across=12, along=109)))
    state = supvan.DRIVER.status(DEVICE, E10)
    assert (state['media_width'], state['media_length']) == (12.5, 109)
    assert tape.loaded(state, E10) == ['supvan-cable109']


def test_a_print_left_unanswered_is_noted_as_one(on_bluetooth, monkeypatch):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    printer.silent = {protocol.CHECK_DEVICE}
    assert send(DEVICE, E12, 'supvan12x40-e12', [lying('supvan12x40-e12')]) == supvan.NO_ANSWER
    # A printer that saves energy is then not asked again at once, as after a status query
    assert isinstance(devices.unanswered_before(DEVICE), link.NoAnswer)


def test_a_label_too_dense_is_noted_as_answered(on_bluetooth, monkeypatch):
    on_bluetooth(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setitem(devices._unanswered, devices.lock_key(DEVICE), (OSError(errno.EHOSTDOWN, 'Host is down'), 0.0))

    def dense(*args, **kwargs):
        raise protocol.TooDense('a buffer takes 5000 bytes compressed')
    monkeypatch.setattr(jobs, 't50_pages', dense)
    assert send(DEVICE, T50, 'supvan40x30', [_Label((320, 240))]) == supvan.TOO_DENSE
    assert devices.unanswered_before(DEVICE) is None


def test_on_usb_a_status_left_unanswered_is_asked_anew(on_usb, monkeypatch):
    # Each query opens it anew: no answer owed comes there, a report that does is no answer to it
    monkeypatch.setattr(supvan, 'STATUS_LOST', 0.4)
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    device = on_usb(printer)
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    printer.silent = {protocol.INQUIRY_STA}
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    printer.silent = set()
    printer.flags.add('cover_open')
    stale = printer._answer(protocol.INQUIRY_STA)
    printer.flags.clear()
    device.replies.append(stale)
    asked = len(printer.sent(protocol.INQUIRY_STA))
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    assert len(printer.sent(protocol.INQUIRY_STA)) == asked + 1
    # Lost as long after the first question as on Bluetooth, asked anew meanwhile
    printer.silent = {protocol.INQUIRY_STA}
    with pytest.raises(OSError):
        for _ in range(20):
            supvan.DRIVER.status(USB, T50)
            time.sleep(0.05)


def test_on_usb_a_late_answer_is_not_taken_for_the_next(on_usb, monkeypatch):
    monkeypatch.setattr(link, 'USB_ANSWER_WAIT', 0.1)
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    printer.ends = False
    device = on_usb(printer)
    # The answer to BUF_FULL comes after it was waited for, before the next one
    device.late[protocol.BUF_FULL] = 0.2
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == supvan.NO_ANSWER
    # The job is stopped by the status it asks then, which tells it prints
    assert printer.sent(protocol.STOP_PRINT) == [(protocol.STOP_PRINT, 0, 0)]


def test_on_usb_a_shorter_report_is_not_taken_for_the_roll(on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    device = on_usb(printer)
    # e.g. a late answer of 8 bytes right before the answer to RETURN_MAT
    device.before[protocol.RETURN_MAT] = [b'\x08' + bytes(7)]
    state = supvan.DRIVER.status(USB, T50)
    assert (state['media_width'], state['media_length']) == (40, 30)


@pytest.mark.parametrize('address', [USB, DEVICE])
def test_t50_that_does_not_end_the_job_is_told_so(on_usb, on_bluetooth, monkeypatch, address):
    monkeypatch.setattr(jobs, 'USB_DONE_POLLS', 3)
    monkeypatch.setattr(jobs, 'DONE_POLLS', 3)
    printer = Printer(protocol.T50, T50_ROLL, usb=address == USB)
    printer.ends = False
    if address == USB:
        on_usb(printer)
    else:
        on_bluetooth(printer)
    assert send(address, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == supvan.NOT_PRINTED
    assert printer.sent(protocol.STOP_PRINT) == [(protocol.STOP_PRINT, 0, 0)]


def test_a_name_left_unanswered_is_asked_again_once_printers_are_looked_for(on_bluetooth, monkeypatch):
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL, name='E16'))
    printer.silent = {protocol.RD_DEV_NAME}
    assert supvan.DRIVER.status(DEVICE, E10)['errors'] == []
    supvan.DRIVER.ask_again(DEVICE)
    assert supvan.DRIVER.status(DEVICE, E10)['errors'] == []
    assert len(printer.sent(protocol.RD_DEV_NAME)) == 1
    printer.silent = set()
    monkeypatch.setattr(devices, 'looked', time.monotonic())
    supvan.DRIVER.ask_again(DEVICE)
    assert supvan.DRIVER.status(DEVICE, E10)['errors'] == ['This printer is a Supvan E16, Labelburg cannot print on it']
    assert len(printer.sent(protocol.RD_DEV_NAME)) == 2



# Found in the second review ----------------------------------------------------

@pytest.mark.parametrize('model, address', [(T50, DEVICE), (T50, USB), (E10, CLASSIC)])
def test_a_buffer_that_stays_full_gives_the_job_up(on_usb, on_bluetooth, monkeypatch, model, address):
    # e.g. a jam: it prints on and never takes more
    monkeypatch.setattr(jobs, 'BUFFER_POLLS', 3)
    printer = Printer(FAMILY[model], T50_ROLL if model == T50 else E_ROLL, usb=address == USB)
    if address == USB:
        on_usb(printer)
        # Full after the first page
        printer.full_polls = 10 ** 6
    else:
        on_bluetooth(printer)
        printer.full = 10 ** 6
    size = 'supvan40x30' if model == T50 else 'supvan12x40'
    label = _Label((320, 240), [(0, 0, 40, 240)]) if model == T50 else lying(size, [(0, 0, 8, 88)])
    assert within(5, lambda: send(address, model, size, [label, label])) == supvan.BUSY
    assert printer.sent(protocol.STOP_PRINT) == [(protocol.STOP_PRINT, 0, 0)]


def test_a_command_left_unanswered_on_classic_bluetooth_is_not_sent_again(on_bluetooth):
    # Its late answer would commit the stream twice
    printer = on_bluetooth(Printer(protocol.T50, T50_ROLL))
    printer.silent = {protocol.BUF_FULL}
    assert send(CLASSIC, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == supvan.NO_ANSWER
    assert len(printer.sent(protocol.BUF_FULL)) == 1 and printer.wrong == []


def test_on_usb_a_late_roll_is_dropped_by_the_next_query(on_usb, monkeypatch):
    monkeypatch.setattr(link, 'USB_ANSWER_WAIT', 0.1)
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    device = on_usb(printer)
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    device.late[protocol.RETURN_MAT] = 0.2
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    device.late.clear()
    # A new connection: the roll comes late, before the answer to the status
    state = supvan.DRIVER.status(USB, T50)
    assert (state['errors'], state['media_width']) == ([], 40)


def test_a_connection_made_anew_in_place_as_a_job_begins_is_asked_until_it_answers(on_bluetooth):
    # Black marks on its roll: the job takes them from the roll it is asked first
    printer = on_bluetooth(Printer(protocol.T50, roll(uuid='04A1B2C3D4E580', catalog=5300, kind=12, across=40, along=30)))
    printer.lose_first = True
    assert supvan.DRIVER.status(CLASSIC, T50)['errors'] == []
    printer.dropped = True
    label = _Label((320, 240), [(0, 0, 40, 240)])
    with transports.sending():
        assert send(CLASSIC, T50, 'supvan40x30', [label]) == ''
    assert printer.connections == 2
    streams, _ = t50_expected(label.generate(), usb=False, kind=12)
    assert [stream for _, _, stream, _ in printer.commits] == streams


def test_e11_that_prints_on_after_the_job_is_left_to_print(on_bluetooth, monkeypatch):
    # As G15Print: not stopped where it prints still
    monkeypatch.setattr(jobs, 'E11_DONE_POLLS', 2)
    monkeypatch.setitem(supvan.SPEED, protocol.E11, 10 ** 4)
    printer = on_bluetooth(Printer(protocol.E11, E_ROLL))
    printer.ends = False
    assert send(DEVICE, E11, 'supvan12x40-e11', [lying('supvan12x40-e11', [(0, 0, 8, 88)])]) == ''
    assert printer.sent(protocol.STOP_PRINT) == []


@pytest.mark.parametrize('write_requests', [False, True])
def test_notifications_during_other_attribute_requests_are_dropped(monkeypatch, write_requests):
    # As on Bluetooth LE for every driver; kept only while a write request waits
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL), early=b'stale')
    monkeypatch.setattr(transports.socket, 'socket', peer)
    le = transports.kept_le(DEVICE, uuid16(0xffe9), uuid16(0xffe1), error=link.SupvanError, no_answer=link.NoAnswer,
                            write_requests=write_requests)
    try:
        le.settimeout(0.05)
        with pytest.raises(socket.timeout):
            le.recv(64)
    finally:
        transports.release(DEVICE, le)
        le.timer.cancel()


def test_reports_unread_are_dropped_within_a_poll_of_the_endpoint(on_usb, monkeypatch):
    on_usb(Printer(protocol.T50, T50_ROLL, usb=True))
    waits, read = [], Endpoint.read
    monkeypatch.setattr(Endpoint, 'read', lambda self, length, timeout: waits.append(timeout) or read(self, length, timeout))
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    # A poll of its endpoint and 2 ms: the first read of each request drops what came
    assert waits[0] == 12


def test_the_record_goes_in_reports_of_64_bytes(on_usb, monkeypatch):
    printer = Printer(protocol.T50, BLANK_ROLL, usb=True)
    on_usb(printer)
    written, write = [], Endpoint.write
    monkeypatch.setattr(Endpoint, 'write', lambda self, data, timeout: written.append(bytes(data)) or write(self, data, timeout))
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240))]) == ''
    record = protocol.rfid_record()
    command = bytes.fromhex('C0 40 00 50 5D 00 08 00').ljust(64, b'\x00')
    at = written.index(command)
    assert written[at:at + 3] == [command, record[:64], record[64:] + bytes(48)]



# Found in the third review -----------------------------------------------------

def test_a_status_answered_is_told_where_its_roll_is_not(on_bluetooth, monkeypatch):
    # Each query asks afresh, an answer owed counts as lost at once
    monkeypatch.setattr(supvan, 'STATUS_LOST', 0)
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    printer.silent = {protocol.RETURN_MAT}
    # Also the first time it is asked
    state = supvan.DRIVER.followed_status(DEVICE, E12)
    assert (state['errors'], state['media_width']) == ([], None)
    printer.silent = set()
    assert supvan.DRIVER.followed_status(DEVICE, E12)['media_width'] == 12
    printer.silent = {protocol.RETURN_MAT}
    printer.flags.add('cover_open')
    state = supvan.DRIVER.followed_status(DEVICE, E12)
    # The roll it told before stays
    assert (state['errors'], state['media_width']) == (['The cover of the printer is open'], 12)


def test_t80_gets_the_record_of_its_wider_rolls(on_usb):
    printer = Printer(protocol.T80, BLANK_ROLL, usb=True)
    on_usb(printer, 0x2075)
    address = 'usb://0x1820:0x2075/A1'
    assert send(address, T80, 'supvan75x40', [_Label((576, 320))]) == ''
    record = protocol.rfid_record(across=75, along=40, family=protocol.T80)
    assert printer.records == [record] and record[27] == 75
    # It has it then: not given again
    assert send(address, T80, 'supvan75x40', [_Label((576, 320))]) == ''
    assert printer.records == [record]


def test_t50_on_bluetooth_le_that_answers_no_write_does_not_answer(monkeypatch):
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports.socket, 'socket', peer)
    monkeypatch.setattr(transports, 'LATE_RESPONSE_WAIT', 0.3)
    peer.silent = True
    started = time.monotonic()
    assert send(DEVICE, T50, 'supvan40x30', [_Label((320, 240))]) == supvan.NO_ANSWER
    # One write waited for and its response as long as a write may take, then given up
    assert time.monotonic() - started < 2 * transports.LATE_RESPONSE_WAIT + 0.2


def test_t50_on_bluetooth_le_that_closed_its_kept_connection_is_connected_again_for_a_job(monkeypatch):
    printer = Printer(protocol.T50, T50_ROLL)
    peer = AttPrinter(printer)
    monkeypatch.setattr(transports.socket, 'socket', peer)
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == []
    peer.closing = True
    with transports.sending():
        assert send(DEVICE, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == ''
    assert printer.connections == 2 and len(printer.commits) == 1


@pytest.mark.parametrize('flag', ['device_busy', 'printing'])
def test_the_record_is_given_once_the_printer_is_idle(on_usb, monkeypatch, flag):
    monkeypatch.setattr(jobs, 'USB_IDLE_POLLS', 2)
    printer = Printer(protocol.T50, BLANK_ROLL, usb=True)
    on_usb(printer)
    printer.flags.add(flag)
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240))]) == supvan.BUSY
    assert printer.records == [] and printer.sent(protocol.SET_RFID_DATA) == []


@pytest.mark.parametrize('model, address, copies', [(T50, DEVICE, 3), (T50, USB, 3), (E10, DEVICE, 4), (E11, DEVICE, 3),
                                                    (E12, DEVICE, 3)])
def test_copies_are_made_once(on_bluetooth, on_usb, monkeypatch, model, address, copies):
    made, compress = [], protocol.compress
    monkeypatch.setattr(protocol, 'compress', lambda data: made.append(bytes(data)) or compress(data))
    printer = Printer(FAMILY[model], T50_ROLL if model == T50 else E_ROLL, usb=address == USB)
    if address == USB:
        on_usb(printer)
    else:
        on_bluetooth(printer)
    size = 'supvan40x30' if model == T50 else 'supvan12x40' + {E11: '-e11', E12: '-e12'}.get(model, '')
    label = _Label((320, 240), [(0, 0, 40, 240)]) if model == T50 else lying(size, [(0, 0, 8, 88)])
    assert send(address, model, size, [label] * (copies - 1)) == ''
    fewer = len(made)
    made.clear()
    assert send(address, model, size, [label] * copies) == ''
    assert printer.count == 2 * copies - 1 and printer.wrong == []
    # One more copy like those before the last is made no more
    assert len(made) == fewer


def test_die_cut_tape_is_told_either_way(on_bluetooth):
    assert protocol.DIE_CUT_TYPES == (1, 129)
    # 129 too: pulled back to the start of a die-cut label, (6.5 - 3) mm
    printer = on_bluetooth(Printer(protocol.E10, roll(kind=129)))
    assert send(DEVICE, E10, 'supvan12x40', [lying('supvan12x40', [(0, 0, 8, 88)])]) == ''
    assert printer.sent(protocol.PAPER_BACK) == [(protocol.PAPER_BACK, 28, 0)]


def test_unread_answers_on_classic_bluetooth_are_dropped_as_the_link_drops_them(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL))
    log = []
    heard = printer.heard
    printer.heard = lambda data: log.append(data[7] if data[5] == 0x01 else 'data') or heard(data)
    assert supvan.DRIVER.status(CLASSIC, E10)['errors'] == []
    link_ = printer.links[0]
    discard = link_.discard
    link_.discard = lambda: log.append('discard') or discard()
    supvan.DRIVER.ask_again(CLASSIC)
    log.clear()
    assert supvan.DRIVER.status(CLASSIC, E10)['errors'] == []
    # Before each command, as RfcommLink.discard() drops it
    commands = [i for i, entry in enumerate(log) if isinstance(entry, int)]
    assert commands and all(log[i - 1] == 'discard' for i in commands)



# Found in the fourth review ----------------------------------------------------

def test_a_t50_on_usb_without_a_roll_tells_it_and_gets_no_record(on_usb):
    printer = Printer(protocol.T50, BLANK_ROLL, usb=True)
    printer.flags |= {'label_rw_error', 'label_not_installed'}
    on_usb(printer)
    # Not taken for a roll without a tag
    assert supvan.DRIVER.status(USB, T50)['errors'] == [supvan.NO_LABELS, supvan.NOT_RECOGNIZED]
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240))]) == supvan.NO_LABELS
    assert printer.records == [] and printer.commits == []


def test_on_bluetooth_the_status_is_asked_while_the_roll_is_owed(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    assert supvan.DRIVER.followed_status(DEVICE, E12)['errors'] == []
    printer.silent = {protocol.RETURN_MAT}
    assert supvan.DRIVER.followed_status(DEVICE, E12)['errors'] == []
    asked = len(printer.sent(protocol.INQUIRY_STA))
    printer.flags.add('cover_open')
    state = supvan.DRIVER.followed_status(DEVICE, E12)
    assert (state['errors'], state['media_width']) == (['The cover of the printer is open'], 12)
    assert len(printer.sent(protocol.INQUIRY_STA)) == asked + 1


@pytest.mark.parametrize('rolled, again', [
    # A record of the vendor's editor of another size, of a catalog roll
    (roll(uuid='53000000000000', code='00' * 8, catalog=5300, across=50, along=30), True),
    # Of the size chosen with another gap: given anew too
    (roll(uuid='53000000000000', code='00' * 8, catalog=5300, across=40, along=30, gap=8), True),
    # The one given for the size chosen: left as it is
    (recorded(protocol.rfid_record(across=40, along=30)), False)])
def test_a_record_of_another_size_is_given_anew_whoever_gave_it(on_usb, rolled, again):
    printer = Printer(protocol.T50, rolled, usb=True)
    on_usb(printer)
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240))]) == ''
    assert printer.records == ([protocol.rfid_record(across=40, along=30)] if again else [])


def test_t50_on_usb_is_done_once_it_printed_after_the_last_stream(on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    # It starts a moment later, prints and counts the label then
    printer.after_end = [False, False, True, True]
    on_usb(printer)
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == ''
    assert printer.script is None and printer.count == 1


def test_t50_on_usb_that_never_prints_the_job_is_told_so(on_usb, monkeypatch):
    monkeypatch.setattr(jobs, 'USB_DONE_POLLS', 3)
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    printer.after_end = [False] * 10
    on_usb(printer)
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == supvan.NOT_PRINTED


def test_the_answer_to_an_announcement_not_needed_is_not_waited_for(on_bluetooth, monkeypatch):
    monkeypatch.setattr(link, 'LE_ANSWER_WAIT', 1.0)
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    printer.mute = {protocol.NEXT_ZIPPEDBULK}
    label = lying('supvan12x40-e12', [(0, 0, 8, 96)])
    started = time.monotonic()
    assert send(DEVICE, E12, 'supvan12x40-e12', [label, label]) == ''
    assert time.monotonic() - started < 0.5 and len(printer.commits) == 2


@pytest.mark.parametrize('name, model, shown', [
    ('T0117A2410211517', T50, 'Supvan T50M Pro'), ('T0053A0000000001', E10, 'Supvan E16'),
    # As the printer answers RD_DEV_NAME
    ('E10pro', E10, 'Supvan E10'), ('G15', E12, 'Supvan E12'), ('E16', E10, 'Supvan E16')])
def test_a_name_tells_the_same_model_everywhere(monkeypatch, name, model, shown):
    monkeypatch.setitem(supvan._names, devices.lock_key(DEVICE), name)
    assert (supvan.DRIVER.model_of(DEVICE), supvan.DRIVER.device_name(DEVICE)) == (model, shown)
    if name.startswith('T0'):
        assert supvan.DRIVER.found_on_bluetooth({'address': MAC, 'name': name, 'le': True, 'services': []}) == (DEVICE, model)



# Found in the fifth review -----------------------------------------------------

def test_a_roll_without_a_tag_gets_the_kind_of_the_catalog_roll(on_usb):
    # 30 x 37 mm labels come on rolls with black marks only
    printer = Printer(protocol.T50, BLANK_ROLL, usb=True)
    on_usb(printer)
    assert send(USB, T50, 'supvan30x37', [_Label((240, 296), [(0, 0, 40, 296)])]) == ''
    assert printer.records == [protocol.rfid_record(kind=BLACK_MARK, across=30, along=37)]
    # Their material in the page register as well, masked to a byte as the vendor's editor does
    (_, _, _, buffers), = printer.commits
    assert {buffer[3] for buffer in buffers} == {(BLACK_MARK << 6 | 4 << 2) & 0xff}


def test_a_kept_connection_on_bluetooth_le_is_written_as_the_family_asks(monkeypatch):
    # Asked as an E10, then as the T50 it is, within the time its connection is kept: connected anew
    monkeypatch.setattr(transports, 'REOPEN_WAIT', 0)
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports.socket, 'socket', peer)

    def written():
        ops = {pdu[0] for pdu in peer.sent if len(pdu) > 3 and pdu[1:3] == struct.pack('<H', AttPrinter.WRITE)}
        peer.sent.clear()
        return ops
    assert supvan.DRIVER.status(DEVICE, E10)['errors'] == []
    assert written() == {0x52}
    supvan.DRIVER.ask_again(DEVICE)
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == []
    assert written() == {0x12} and peer.printer.connections == 2


def test_a_late_response_to_a_write_request_is_not_taken_for_the_next(monkeypatch):
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports.socket, 'socket', peer)
    le = transports.kept_le(DEVICE, uuid16(0xffe9), uuid16(0xffe1), error=link.SupvanError, no_answer=link.NoAnswer,
                            write_requests=True)
    try:
        le.settimeout(0.05)
        peer.late = True
        with pytest.raises(link.NoAnswer):
            le.sendall(protocol.bt_command(protocol.INQUIRY_STA))
        le.sendall(protocol.bt_command(protocol.RETURN_MAT))
        # Its own response taken: nothing left over
        assert peer.incoming == []
    finally:
        transports.release(DEVICE, le)
        le.timer.cancel()


def test_on_usb_a_report_without_a_serial_number_is_no_roll(on_usb):
    # A late status of 64 bytes: its zeros would read as a roll without a tag
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    device = on_usb(printer)
    device.before[protocol.RETURN_MAT] = [(b'\x08' + bytes(7)).ljust(64, b'\x00')]
    assert supvan.DRIVER.status(USB, T50)['media_width'] == 40
    assert send(USB, T50, 'supvan50x30', [_Label((384, 240))]) == ''
    assert printer.records == []


@pytest.mark.parametrize('where, error, text', [
    ('e12_labels', protocol.TooShort('the label is shorter than its blank ends'), supvan.TOO_SHORT),
    ('data_frames', protocol.TooLong('a stream of 200000 bytes takes more than 255 frames'), supvan.TOO_LONG)])
def test_a_label_the_printer_cannot_take_is_refused_plainly(on_bluetooth, monkeypatch, where, error, text):
    on_bluetooth(Printer(protocol.E12, E_ROLL))
    monkeypatch.setitem(devices._unanswered, devices.lock_key(DEVICE), (OSError(errno.EHOSTDOWN, 'Host is down'), 0.0))

    def refused(*args, **kwargs):
        raise error
    monkeypatch.setattr(jobs if where == 'e12_labels' else protocol, where, refused)
    assert send(DEVICE, E12, 'supvan12x40-e12', [lying('supvan12x40-e12')]) == text
    assert text in supvan.DRIVER.refusals and devices.unanswered_before(DEVICE) is None


def test_e11_stops_a_job_it_finds_once_checked(on_bluetooth):
    # G15Print refuses one it prints, then stops one it prints once checked (SPEC 5.6, e11.ts:348-361)
    printer = on_bluetooth(Printer(protocol.E11, E_ROLL))
    printer.check_prints = True
    assert send(DEVICE, E11, 'supvan12x40-e11', [lying('supvan12x40-e11', [(0, 0, 8, 88)])]) == ''
    commands = [command for command, _, _ in printer.commands]
    assert commands.index(protocol.STOP_PRINT) < commands.index(protocol.START_PRINT)


def test_on_usb_any_roll_without_a_tag_of_its_own_is_not_told_as_unknown(on_usb):
    # A record given before: the job gives it the record of the label size chosen
    printer = Printer(protocol.T50, usb=True)
    printer._take_record(protocol.rfid_record(across=50, along=30))
    printer.flags.add('label_rw_error')
    on_usb(printer)
    assert supvan.DRIVER.status(USB, T50)['errors'] == []



# Found in the sixth review -----------------------------------------------------

def test_on_classic_bluetooth_a_status_left_unanswered_is_asked_anew(on_bluetooth):
    # Its connection handed out again drops what came meanwhile, see transports.kept_rfcomm()
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL))
    assert supvan.DRIVER.followed_status(CLASSIC, E10)['errors'] == []
    printer.held = True
    assert supvan.DRIVER.followed_status(CLASSIC, E10)['errors'] == []
    printer.held = False
    printer.flags.add('cover_open')
    asked = len(printer.sent(protocol.INQUIRY_STA))
    assert supvan.DRIVER.followed_status(CLASSIC, E10)['errors'] == ['The cover of the printer is open']
    assert len(printer.sent(protocol.INQUIRY_STA)) == asked + 1


def test_a_question_whose_write_is_answered_late_is_sent_again(monkeypatch):
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports.socket, 'socket', peer)
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == []
    asked = len(peer.printer.sent(protocol.INQUIRY_STA))
    # Also a status query, which asks once: sent again once its late response came
    peer.late = True
    peer.printer.flags.add('cover_open')
    supvan.DRIVER.ask_again(DEVICE)
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == ['The cover of the printer is open']
    assert len(peer.printer.sent(protocol.INQUIRY_STA)) == asked + 2
    # Not taken at all: told as not answering at once, nothing owed, asked anew on a new connection
    peer.skip = 1
    supvan.DRIVER.ask_again(DEVICE)
    with pytest.raises(OSError):
        supvan.DRIVER.status(DEVICE, T50)
    supvan.DRIVER.ask_again(DEVICE)
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == ['The cover of the printer is open']
    assert peer.printer.connections == 2
    # Another command is not sent again, nor told as not taken: it may have reached the printer
    peer.printer.flags.clear()
    with link.connect(DEVICE, protocol.T50, le=True) as c:
        peer.skip = 1
        with pytest.raises(link.NoAnswer) as e:
            c.ask(protocol.CHECK_DEVICE)
        assert not isinstance(e.value, link.NotSent)
    assert peer.printer.sent(protocol.CHECK_DEVICE) == []


def test_on_usb_a_roll_with_a_record_of_its_size_prints_though_its_tag_is_not_read(on_usb):
    printer = Printer(protocol.T50, usb=True)
    printer._take_record(protocol.rfid_record(across=40, along=30))
    printer.records.clear()
    printer.flags.add('label_rw_error')
    on_usb(printer)
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == ''
    assert printer.records == [] and len(printer.commits) == 1


def _late(peer, monkeypatch, error=False):
    """A kept link on Bluetooth LE with write requests, its first left
    unanswered in time."""
    monkeypatch.setattr(transports, 'LATE_RESPONSE_WAIT', 0.5)
    le = transports.kept_le(DEVICE, uuid16(0xffe9), uuid16(0xffe1), error=link.SupvanError, no_answer=link.NoAnswer,
                            write_requests=True)
    le.settimeout(0.05)
    peer.late, peer.late_error = True, error
    with pytest.raises(link.NoAnswer):
        le.sendall(protocol.bt_command(protocol.INQUIRY_STA))
    return le


def test_a_late_response_read_already_is_not_waited_for_again(monkeypatch):
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports.socket, 'socket', peer)
    le = _late(peer, monkeypatch)
    try:
        # Read with what came unread before the next command, see link.Link._drop_unread()
        assert le.recv(64)
        with pytest.raises(socket.timeout):
            le.recv(64)
        started = time.monotonic()
        le.sendall(protocol.bt_command(protocol.RETURN_MAT))
        assert time.monotonic() - started < 0.5 and peer.incoming == []
    finally:
        transports.release(DEVICE, le)
        le.timer.cancel()


def test_a_late_error_ends_the_wait_for_a_late_response(monkeypatch):
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports.socket, 'socket', peer)
    le = _late(peer, monkeypatch, error=True)
    try:
        started = time.monotonic()
        le.sendall(protocol.bt_command(protocol.RETURN_MAT))
        assert time.monotonic() - started < 0.5 and peer.incoming == []
    finally:
        transports.release(DEVICE, le)
        le.timer.cancel()


def test_a_link_connected_anew_owes_no_response(monkeypatch):
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports.socket, 'socket', peer)
    le = _late(peer, monkeypatch)
    try:
        assert le.owed
        le.s.close()
        le._open()
        assert not le.owed
    finally:
        transports.release(DEVICE, le)
        le.timer.cancel()


def test_on_usb_a_late_roll_after_a_report_passed_over_is_not_taken_for_the_status(on_usb, monkeypatch):
    monkeypatch.setattr(link, 'USB_ANSWER_WAIT', 0.1)
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    device = on_usb(printer)
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    # A report that is no roll came, the roll only after it was waited for
    device.before[protocol.RETURN_MAT] = [(b'\x08' + bytes(7)).ljust(64, b'\x00')]
    device.late[protocol.RETURN_MAT] = 0.2
    assert supvan.DRIVER.status(USB, T50)['errors'] == []
    device.before.clear()
    device.late.clear()
    printer.flags.add('cover_open')
    state = supvan.DRIVER.status(USB, T50)
    assert (state['errors'], state['media_width']) == (['The cover of the printer is open'], 40)


# Found in the seventh review ---------------------------------------------------

@pytest.mark.parametrize('address, model, text', [
    # Of 300 dpi, left out
    ('usb://0x1820:0x207b', T80, supvan.NOT_KNOWN),
    ('usb://0x04f9:0x2073', T50, supvan.NOT_SUPVAN),
    # An E10 only charges on USB
    ('usb://0x1820:0x2073/A1', E10, supvan.other_model(T50)),
    ('usb://0x1820:0x2075', T50, supvan.other_model(T80))])
def test_a_printer_on_usb_is_refused_by_its_product_id(on_usb, address, model, text):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    on_usb(printer, devices.usb_ids(address)[1])
    assert supvan.DRIVER.status(address, model)['errors'] == [text]
    size = 'supvan12x40' if model == E10 else 'supvan40x30'
    label = lying(size, [(0, 0, 8, 88)]) if model == E10 else _Label((320, 240), [(0, 0, 40, 240)])
    assert send(address, model, size, [label]) == text
    assert printer.commands == []
    assert text in supvan.DRIVER.refusals


@pytest.mark.parametrize('found, answered, writes', [
    ('T0179G2507010001', 'E10pro', [128, ('pause', 0.001)] + [('pause', 0.002), 128, ('pause', 0.001)] * 3),
    ('T0071E2311020003', 'T10', [512, ('pause', 0.001)])])
def test_e10_on_classic_bluetooth_is_paced_by_the_name_it_answers(on_bluetooth, monkeypatch, found, answered, writes):
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL, name=answered))
    assert supvan.DRIVER.found_on_bluetooth({'name': found, 'address': MAC, 'classic': True}) == (CLASSIC, E10)
    log = paced(monkeypatch, printer)
    assert send(CLASSIC, E10, 'supvan12x40', [lying('supvan12x40', [(0, 0, 8, 88)])]) == ''
    assert frame_writes(log) == writes
    # Asked once
    assert send(CLASSIC, E10, 'supvan12x40', [lying('supvan12x40', [(0, 0, 8, 88)])]) == ''
    assert len(printer.sent(protocol.RD_DEV_NAME)) == 1


def test_a_command_connected_anew_in_place_for_is_sent_once(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.T50, T50_ROLL))
    printer.lose_first = True
    assert supvan.DRIVER.status(CLASSIC, T50)['errors'] == []
    printer.dropped = True
    with transports.sending(), link.connect(CLASSIC, protocol.T50) as c:
        c.ask(protocol.CHECK_DEVICE)
    # The status asked first takes the new connection
    assert printer.connections == 2 and printer.sent(protocol.CHECK_DEVICE) == [(protocol.CHECK_DEVICE, 0, 0)]


@pytest.mark.parametrize('first, then', [(DEVICE, CLASSIC), (CLASSIC, DEVICE)])
def test_a_printer_kept_on_one_kind_of_bluetooth_is_connected_anew_on_the_other(on_bluetooth, monkeypatch, first, then):
    monkeypatch.setattr(transports, 'REOPEN_WAIT', 0)
    printer = on_bluetooth(Printer(protocol.T50, T50_ROLL))
    assert supvan.DRIVER.status(first, T50)['errors'] == []
    supvan.DRIVER.ask_again(first)
    assert supvan.DRIVER.status(then, T50)['errors'] == []
    kinds = ['Le', 'Rfcomm'] if first == DEVICE else ['Rfcomm', 'Le']
    assert [type(kept).__name__ for kept in printer.links] == kinds
    assert printer.links[0].closed and not printer.links[1].closed


# Found in the eighth review ----------------------------------------------------

def test_e10_on_classic_bluetooth_asks_its_name_at_each_job_until_it_answers(on_bluetooth, monkeypatch):
    printer = on_bluetooth(Printer(protocol.E10, E_ROLL, name='E10pro'))
    printer.silent = {protocol.RD_DEV_NAME}
    # Left unanswered at a status query, and at the first job: its frames whole
    assert supvan.DRIVER.status(CLASSIC, E10)['errors'] == []
    log = paced(monkeypatch, printer)
    label = lying('supvan12x40', [(0, 0, 8, 88)])
    assert send(CLASSIC, E10, 'supvan12x40', [label]) == ''
    assert len(printer.sent(protocol.RD_DEV_NAME)) == 2 and frame_writes(log) == [512, ('pause', 0.001)]
    printer.silent = set()
    log.clear()
    assert send(CLASSIC, E10, 'supvan12x40', [label]) == ''
    assert len(printer.sent(protocol.RD_DEV_NAME)) == 3
    assert frame_writes(log) == [128, ('pause', 0.001)] + [('pause', 0.002), 128, ('pause', 0.001)] * 3


@pytest.mark.parametrize('length, roll_, flags, told', [
    # Its length tells it, also of a roll without a tag
    (0x40, BLANK_ROLL, {'label_rw_error'}, ([], None)),
    # Else its size
    (0x3f, T50_ROLL, set(), ([], 40))])
def test_on_usb_a_roll_without_a_serial_number_is_read(on_usb, length, roll_, flags, told):
    printer = Printer(protocol.T50, roll_, usb=True)
    printer.length, printer.serial, printer.flags = length, b'', flags
    on_usb(printer)
    state = supvan.DRIVER.status(USB, T50)
    assert (state['errors'], state.get('media_width')) == told


def test_a_write_request_the_printer_refuses_is_not_taken_for_written(monkeypatch):
    printer = Printer(protocol.T50, T50_ROLL)
    peer = AttPrinter(printer)
    monkeypatch.setattr(transports.socket, 'socket', peer)
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == []
    peer.refuse = 1
    assert send(DEVICE, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == supvan.NO_ANSWER
    assert printer.commits == []


def test_a_status_too_short_to_read_is_not_owed(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E12, E_ROLL))
    assert supvan.DRIVER.status(DEVICE, E12)['errors'] == []
    printer.short = {protocol.INQUIRY_STA}
    supvan.DRIVER.ask_again(DEVICE)
    with pytest.raises(OSError):
        supvan.DRIVER.status(DEVICE, E12)
    assert supvan._owed == {}
    printer.short = set()
    printer.flags.add('cover_open')
    supvan.DRIVER.ask_again(DEVICE)
    assert supvan.DRIVER.status(DEVICE, E12)['errors'] == ['The cover of the printer is open']


def test_another_drivers_die_cut_labels_are_printed_on_the_same_paper(monkeypatch):
    assert [supvan.DRIVER.label_for('tspl50x30', model) for model in (T50, T80)] == ['supvan50x30', 'supvan50x30-t80']
    assert supvan.DRIVER.label_for('supvan50x30', T80) == 'supvan50x30-t80'
    # Round labels are none of a die-cut size
    monkeypatch.setitem(diecut._PAPERS, 'other52x52', (52, 52))
    assert supvan.DRIVER.label_for('other52x52', T50) == 'other52x52'
    assert supvan.DRIVER.label_for('supvan52x52', T80) == 'supvan52x52-t80'


# Found in the release review ---------------------------------------------------

def test_e11_that_prints_already_is_refused_as_g15print_refuses_it(on_bluetooth):
    # Stopped only where it prints once checked, see test_e11_stops_a_job_it_finds_once_checked
    printer = on_bluetooth(Printer(protocol.E11, E_ROLL))
    printer.printing = True
    assert send(DEVICE, E11, 'supvan12x40-e11', [lying('supvan12x40-e11', [(0, 0, 8, 88)])]) == supvan.BUSY
    assert printer.sent(protocol.CHECK_DEVICE, protocol.STOP_PRINT, protocol.START_PRINT) == []


def test_on_usb_a_label_longer_than_a_record_is_refused_on_a_roll_without_a_tag(on_usb):
    printer = Printer(protocol.T50, BLANK_ROLL, usb=True)
    printer.flags.add('label_rw_error')
    on_usb(printer)
    size = supvan.BY_ID['supvan30x170']
    assert send(USB, T50, size.identifier, [_Label(size.dots_printable, [(0, 0, 40, 240)])]) == supvan.TOO_LONG_FOR_ROLL
    assert printer.records == [] and printer.sent(protocol.START_PRINT) == []
    assert supvan.TOO_LONG_FOR_ROLL in supvan.DRIVER.refusals


def test_a_kept_link_of_the_other_kind_is_closed_as_one_unused(on_bluetooth, monkeypatch):
    on_bluetooth(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports, '_closed', {})
    waits = []
    monkeypatch.setattr(transports, '_pause', waits.append)
    le = transports.kept_le(DEVICE, link.E0FF[0], error=link.SupvanError, no_answer=link.NoAnswer)
    transports.release(DEVICE, le)
    transports.release(CLASSIC, transports.kept_rfcomm(CLASSIC, link.CHANNEL))
    # Opened once the kernel closed the other, see transports.REOPEN_WAIT
    assert le.closed and len(waits) == 1 and 0 < waits[0] <= transports.REOPEN_WAIT

    def gave_way(seconds):
        raise devices.GaveWay(errno.ECANCELED, 'gave way to another use of Bluetooth')
    monkeypatch.setattr(transports, '_pause', gave_way)
    with pytest.raises(devices.GaveWay):
        transports.kept_le(DEVICE, link.E0FF[0], error=link.SupvanError, no_answer=link.NoAnswer)


def test_the_characteristics_of_a_printer_are_looked_for_on_one_connection(monkeypatch):
    # An E11 is tried on fee7 first, this one has e0ff
    printer = Printer(protocol.E11, E_ROLL)
    monkeypatch.setattr(transports.socket, 'socket', AttPrinter(printer))
    assert supvan.DRIVER.status(DEVICE, E11)['errors'] == []
    assert printer.connections == 1 and link._characteristics[devices.lock_key(DEVICE)] == link.E0FF


def test_a_response_later_than_its_wait_is_not_taken_for_the_next(monkeypatch):
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    monkeypatch.setattr(transports.socket, 'socket', peer)
    monkeypatch.setattr(transports, 'LATE_RESPONSE_WAIT', 0.05)
    le = transports.kept_le(DEVICE, uuid16(0xffe9), uuid16(0xffe1), error=link.SupvanError, no_answer=link.NoAnswer,
                            write_requests=True)
    try:
        le.settimeout(0.3)
        peer.late, peer.late_by = True, 0.5
        with pytest.raises(link.NoAnswer):
            le.sendall(protocol.bt_command(protocol.INQUIRY_STA))
        le.sendall(protocol.bt_command(protocol.RETURN_MAT))
        # Each write took its own response
        assert peer.incoming == [] and not le.owed
    finally:
        transports.release(DEVICE, le)
        le.timer.cancel()


def test_an_idle_printer_is_polled_at_once(monkeypatch):
    slept = []
    monkeypatch.setattr(jobs, 'time', SimpleNamespace(sleep=slept.append, monotonic=time.monotonic))
    assert jobs._idle(SimpleNamespace(status=lambda: {'flags': set()}), 3, 0.5) == {'flags': set()}
    assert slept == []


def test_on_usb_unread_reports_are_dropped_only_where_some_may_have_come(on_usb, monkeypatch):
    on_usb(Printer(protocol.T50, T50_ROLL, usb=True))
    drops, discard = [], transports.HidLink.discard
    monkeypatch.setattr(transports.HidLink, 'discard', lambda self: drops.append(self.late) or discard(self))
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == ''
    # Once opened and after the reports of its stream
    assert drops == [False, False]


# Found in the last review ------------------------------------------------------

def test_on_usb_a_second_answer_to_a_stream_is_not_taken_for_the_next(on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    printer.bulk_acks = 2
    device = on_usb(printer)
    label = _Label((320, 240), [(0, 0, 40, 240)])
    assert send(USB, T50, 'supvan40x30', [label, label]) == ''
    # Each answer taken by its own command, none left over
    assert len(printer.commits) == 2 and device.replies == []


# Found in the last release review ----------------------------------------------

def test_on_usb_a_record_is_waited_for_until_the_roll_tells_all_it_sets(on_usb):
    # Every record of Labelburg has the same UID: one of 40 x 30 mm in the printer, 50 x 80 mm chosen
    printer = Printer(protocol.T50, usb=True)
    printer._take_record(protocol.rfid_record(across=40, along=30))
    printer.records.clear()
    printer.record_delay = 2
    on_usb(printer)
    size = supvan.BY_ID['supvan50x80']
    assert send(USB, T50, size.identifier, [_Label(size.dots_printable, [(0, 0, 40, 240)])]) == ''
    assert len(printer.records) == 1 and protocol.material(printer.started_on)['along'] == 80


@pytest.mark.parametrize('kind, gap', [(protocol.DIE_CUT, 8), (BLACK_MARK, 3)])
def test_on_usb_a_record_of_the_size_with_another_gap_or_kind_is_written_over(on_usb, kind, gap):
    # e.g. as the vendor's editor gives one
    printer = Printer(protocol.T50, usb=True)
    printer._take_record(protocol.rfid_record(kind=kind, across=40, along=30, gap=gap))
    printer.records.clear()
    on_usb(printer)
    assert send(USB, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == ''
    assert printer.records == [protocol.rfid_record(kind=protocol.DIE_CUT, across=40, along=30, gap=3)]


def test_e11_is_waited_for_as_long_as_its_job_may_print(on_bluetooth):
    # Printing on for more than G15Print's 16 polls, then counting the label
    printer = on_bluetooth(Printer(protocol.E11, E_ROLL))
    printer.after_end = [True] * 30
    assert send(DEVICE, E11, 'supvan12x40-e11', [lying('supvan12x40-e11', [(0, 0, 8, 88)])]) == ''
    assert printer.sent(protocol.STOP_PRINT) == [] and printer.count == 1


def test_e11_that_stops_without_having_printed_is_told_so(on_bluetooth):
    printer = on_bluetooth(Printer(protocol.E11, E_ROLL))
    printer.after_end = [False] * 10
    assert send(DEVICE, E11, 'supvan12x40-e11', [lying('supvan12x40-e11', [(0, 0, 8, 88)])]) == supvan.NOT_PRINTED
    assert printer.sent(protocol.STOP_PRINT) == []


def test_on_usb_a_late_roll_is_not_taken_for_the_status(on_usb):
    printer = Printer(protocol.T50, T50_ROLL, usb=True)
    device = on_usb(printer)
    printer.flags.add('cover_open')
    # e.g. the answer to RETURN_MAT of a query before, right before that to INQUIRY_STA
    device.before[protocol.INQUIRY_STA] = [printer._answer(protocol.RETURN_MAT)]
    assert supvan.DRIVER.status(USB, T50)['errors'] == ['The cover of the printer is open']


def test_an_le_link_kept_for_another_driver_is_opened_anew(on_bluetooth, monkeypatch):
    # e.g. one of Phomemo's at the same address
    monkeypatch.setattr(transports, 'REOPEN_WAIT', 0)
    printer = on_bluetooth(Printer(protocol.T50, T50_ROLL))
    other = transports.kept_le(DEVICE, uuid16(0xff02), uuid16(0xff03), error=link.SupvanError, no_answer=link.NoAnswer)
    transports.release(DEVICE, other)
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == []
    assert other.closed and printer.links[1].characteristic == link.E0FF[0] and not printer.links[1].closed


def test_the_characteristics_are_looked_for_until_those_wanted_are_found(monkeypatch):
    peer = AttPrinter(Printer(protocol.T50, T50_ROLL))
    peer.extra, peer.page = 10, 2
    monkeypatch.setattr(transports.socket, 'socket', peer)
    assert supvan.DRIVER.status(DEVICE, T50)['errors'] == []
    # Up to the declaration after the last one wanted, for its end
    assert len([pdu for pdu in peer.sent if pdu[0] == 0x08]) == 2


def test_a_late_answer_to_an_announcement_is_not_taken_for_that_to_a_frame(on_bluetooth, monkeypatch):
    # On classic Bluetooth a frame waits for its answer, not for that to NEXT_ZIPPEDBULK coming with it
    monkeypatch.setattr(link, 'ACK_WAIT', 0.3)
    printer = on_bluetooth(Printer(protocol.T50, T50_ROLL))
    printer.acks, printer.slow = False, {protocol.NEXT_ZIPPEDBULK}
    started = time.monotonic()
    assert send(CLASSIC, T50, 'supvan40x30', [_Label((320, 240), [(0, 0, 40, 240)])]) == ''
    assert time.monotonic() - started >= len(protocol.data_frames(printer.commits[0][2])) * 0.3
