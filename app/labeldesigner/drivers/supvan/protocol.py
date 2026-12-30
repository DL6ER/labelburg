"""The protocol of Supvan's printers, each byte as these sources send it, cited by short name, file and line,
both MIT, see LICENSE: [H] heeen/supvan-cups at 22969ec7 (crates/supvan-proto/src), [K]
khromov/supvan-katasymbol-printer-web-ui at fd7b53e1 (src/lib/printer), followed for the T50 and T80."""

import re
import struct

from PIL import Image

from .compress import compress

# The families, each driven its own way; the E10 is SUPRINT's "T15"
T50, T80, E10, E11, E12 = 't50', 't80', 'e10', 'e11', 'e12'
DOTS_PER_MM = 8
# Dots across the printhead ([K] devices.ts:22-44, families/t15.ts:33-35;
# [H] data/models.toml:21-25 has 568 for the T80)
HEADS = {T50: 384, T80: 576, E10: 96, E11: 96, E12: 96}
# The E10 and E11 print the middle 88 of them ([K] families/t15.ts:35)
PRINTED = 88

# Commands ([H] cmd.rs, [K] families/t5080.ts:20-29). Commit a stream, with
# its length and the speed on the T50, T80 and E12, 0 on the E10 and E11
BUF_FULL = 0x10
INQUIRY_STA = 0x11
CHECK_DEVICE = 0x12
# 1 on USB, 0 on Bluetooth
START_PRINT = 0x13
STOP_PRINT = 0x14
# The name, on Bluetooth only
RD_DEV_NAME = 0x16
# Read the roll again, after RETURN_MAT ([K] families/t15.ts:403-416)
STRD_MAT = 0x18
# The E11's dots a mm, times 100 ([K] families/e11.ts:298-303)
READ_DPI = 0x22
RETURN_MAT = 0x30
# Sent to an E11 before a job, and its print position across and along the
# tape ([K] families/e11.ts:34-51)
BLT_CONTROL = 0x37
SET_H_SHIFT, SET_V_SHIFT = 0x38, 0x39
# Announces a stream: on USB its length, on Bluetooth 512 and its frames
NEXT_ZIPPEDBULK = 0x5c
# The record of a roll without a tag, see rfid_record()
SET_RFID_DATA = 0x5d
# Columns the E10 pulls its tape back, and its density ([K] families/t15.ts:45-55, 485)
PAPER_BACK = 0xba
SET_HEADRATE = 0xc9

MAGIC = b'\x7e\x5a'
# A command frame: its length less 4, the protocol 10, a request 01 aa
_REQUEST = MAGIC + b'\x0c\x00\x10\x01\xaa'
# A data frame takes 500 bytes of a stream, behind aa bb, its checksum, its
# index and the count ([H] data.rs:1-66)
FRAME, PAYLOAD = 512, 500
_DATA = MAGIC + b'\xfc\x01\x10\x02\xaa\xbb'
# Lengths of the frames a printer answers taken as such ([K] families/t5080-bt.ts:130-136)
SHORTEST, LONGEST = 8, 2048
# A report on USB. hidraw takes the report ID 00 before it, PyUSB not ([H] hidraw.rs:26-39)
REPORT = 64

# A print buffer: checksum, page register, columns, bytes a column, 0, blank columns fed before and after (1 for
# none), a byte of the family, 0; then the columns ([K] families/t5080.ts:122-173)
HEADER = 14
BUFFER = 4096
# The T50M (USB 0x2070) takes buffers of 40000 bytes, one a stream ([K] families/t5080.ts:32-41)
T50M_BUFFER = 40000
# Those of the E10 and E11, and the columns of 12 bytes they hold
E_BUFFER, E_COLUMNS = 4000, 332
# A stream of the T50, T80 and E12 fits their receive buffer ([H] compress.rs:6-8)
BLOCK = 4096
# Byte 2 of the page register: the first and the last buffer of a page or
# label, the last of the job; byte 3 holds the density ([H] buffer.rs:26-63)
PAGE_START, PAGE_END, JOB_END = 0x02, 0x04, 0x08
# The speed of the E12 by the bytes of its stream a buffer ([H] speed.rs:1-38)
SPEEDS = ((3000, 10), (2800, 15), (2500, 20), (2000, 25), (1500, 40), (1000, 45), (500, 55))
# Columns between the E10's printhead and its cutter, which the blank start
# of a job's first label may take ([K] families/t15.ts:43)
E10_LEAD = 48
# What the E10 cuts: after the job's last label (the app's default) or after each ([K] families/t15.ts:150)
CUT_LAST, CUT_EACH = 0, 2
# Where a write of 128 bytes of the first frame starts, 6 bytes on, the iOS
# app keeps out what looks like the start of a frame ([K] families/t15.ts:121-135)
_MARKERS = (0x7a, 0xfa, 0x17a)
_MARKER_COMMANDS = (b'\xbb', b'\x06', b'\xc7', b'\x07')
# A dot of each such place tried, one after the other, until none is left
MARKER_TRIES = 8
# Blank mm at each end of an E11 label, not sent ([K] families/e11.ts:61-66)
E11_ENDS = 2
# Blank columns at each end of an E12 label, not sent ([K] families/e12.ts:42-48)
E12_ENDS = 8
# Rolls of the T50 the vendor's app prints turned, by catalog ID: cable
# labels and index tabs ([K] families/t5080.ts:42-51)
TURNED = frozenset((5414, 5415, *range(5349, 5361), *range(5476, 5488)))

# The bits of the status registers MSTA (low, high) and FSTA (low, high), the
# same on USB and Bluetooth, as [H] names them ([H] status.rs:169-190)
BITS = {'buffer_full': (0, 0x01),
        # No label, or one whose tag it cannot read
        'label_rw_error': (0, 0x02),
        'label_end': (0, 0x04),
        # A roll it does not know
        'label_mode_error': (0, 0x08),
        # The roll not seated, or not at the start of a label
        'ribbon_rw_error': (0, 0x10),
        # Few labels left; the E12 tells it after every label
        'ribbon_end': (0, 0x20),
        'low_battery': (0, 0x40),
        'device_busy': (1, 0x04),
        'head_temp_high': (1, 0x08),
        'cover_open': (2, 0x08),
        # Power on USB, of an E10, E11 or E12 that charges
        'insert_usb': (2, 0x10),
        'printing': (2, 0x40),
        'label_not_installed': (3, 0x01),
        # Told by a T50 on USB ([K] families/t5080.ts:77)
        'charging': (3, 0x80)}
# Flags that stop a job and those only told, as each app checks them ([K] families/*.ts);
# the E12 tells a ribbon end after every label and only warns of an unknown roll, as G15Print
_STOPS = {'usb': (('cover_open', 'label_not_installed', 'ribbon_rw_error', 'label_rw_error', 'label_end', 'head_temp_high'),
                  ('label_mode_error', 'low_battery', 'ribbon_end')),
          'bluetooth': (('head_temp_high', 'cover_open', 'ribbon_rw_error', 'ribbon_end', 'label_rw_error',
                         'label_mode_error', 'label_end'), ()),
          E10: (('cover_open', 'label_not_installed', 'label_rw_error', 'label_end', 'ribbon_rw_error'),
                ('label_mode_error', 'low_battery')),
          E11: (('cover_open', 'label_not_installed', 'label_rw_error', 'label_end', 'low_battery'),
                ('label_mode_error',)),
          E12: (('cover_open', 'label_not_installed', 'ribbon_rw_error', 'label_rw_error', 'label_end',
                 'head_temp_high'), ('label_mode_error', 'low_battery'))}

# Material types of rolls as RETURN_MAT tells them, of PaperTypeEnum ([H] rfid.rs:184-200);
# die-cut tape of the E-series tells 1 or 129, see DIE_CUT_TYPES
CONTINUOUS, DIE_CUT = 0, 1
DIE_CUT_TYPES = (DIE_CUT, 129)
# The record of a roll for SET_RFID_DATA, and the catalog ID of none in the catalog
# ([H] rfid.rs:31-175)
RECORD = 80
NOT_IN_CATALOG = 30000
# mm across a record tells at most: 50 of the T50 ([H] rfid.rs:39-41), the
# T80's widest roll, see T50_ROLLS, untried; and along, see jobs.record()
WIDEST = {T50: 50, T80: 75}
LONGEST_RECORD = 120
# Pulse widths of the printhead at 5 and 40 C for most rolls, for index tabs, transparent and black-mark ones
# with holes, and for black-mark cards ([H] rfid.rs:43-54)
HEAT = (1700, 1200)

# A byte of 8 dots as PIL packs them, MSB first and 1 white, as the printers
# take it: LSB first, 1 burnt
_LSB_BLACK = bytes(int(f'{255 - b:08b}'[::-1], 2) for b in range(256))


class TooDense(ValueError):
    """A buffer takes more bytes compressed than a stream may hold."""


class TooShort(ValueError):
    """A label shorter than the blank ends of its family."""


class TooLong(ValueError):
    """A stream that takes more data frames than a count of one byte tells."""


def bt_command(command: int, a: int = 0, b: int = 0) -> bytes:
    """A command on Bluetooth, 16 bytes: 7e 5a 0c 00 10 01 aa, the command, the sum of the six bytes after it, 00 01,
    a and b little-endian, a negative one as two's complement ([H] cmd.rs:180-225, [K] t5080-bt.ts:34-42)."""
    tail = struct.pack('<BBHH', 0, 1, a & 0xffff, b & 0xffff)
    return _REQUEST + bytes([command]) + struct.pack('<H', sum(tail)) + tail


def bt_replies(received: bytes) -> tuple[list[bytes], bytes]:
    """The whole frames a printer sent on Bluetooth, by the length at [2..3], and the start of one to come; what
    comes before 7e 5a is dropped, as a frame of an implausible length ([K] families/t5080-bt.ts:123-145)."""
    found = []
    while (i := received.find(MAGIC)) >= 0:
        if len(received) < i + 4:
            return found, received[i:]
        total = int.from_bytes(received[i + 2:i + 4], 'little') + 4
        if not SHORTEST <= total <= LONGEST:
            received = received[i + 1:]
            continue
        if len(received) < i + total:
            return found, received[i:]
        found.append(bytes(received[i:i + total]))
        received = received[i + total:]
    # The 7e of a frame whose 5a is still to come
    return found, received[-1:] if received.endswith(MAGIC[:1]) else b''


def data_frames(stream: bytes, stale: bool = False) -> list[bytes]:
    """A stream in frames of 512 bytes: 7e 5a fc 01 10 02 aa bb, the sum of the rest, index, count and 500 bytes;
    the rest of the last zero, with stale what the one before had, as SUPRINT sends it ([K] t15.ts:232-257)."""
    count = -(-len(stream) // PAYLOAD)
    if count > 255:
        raise TooLong(f'a stream of {len(stream)} bytes takes more than 255 frames')
    frames, payload = [], bytearray(PAYLOAD)
    for i in range(count):
        if not stale:
            payload = bytearray(PAYLOAD)
        piece = stream[i * PAYLOAD:(i + 1) * PAYLOAD]
        payload[:len(piece)] = piece
        rest = bytes([i, count]) + payload
        frames.append(_DATA + struct.pack('<H', sum(rest) & 0xffff) + rest)
    return frames


def usb_command(command: int, value: int = 0, extra: int | None = None) -> bytes:
    """A command on USB in its report: c0 40, value, the command, 00 08 00 and extra where given, big-endian, the
    rest zero ([H] usb_transport.rs:47-60, [K] channel.ts:106-126)."""
    data = b'\xc0\x40' + struct.pack('>HB', value, command) + b'\x00\x08\x00'
    if extra is not None:
        data += struct.pack('>H', extra)
    return data.ljust(REPORT, b'\x00')


def flags(registers: bytes) -> set[str]:
    """The names of the bits set in the four status registers, see BITS."""
    return {name for name, (at, bit) in BITS.items() if registers[at] & bit}


def status(block: bytes) -> dict:
    """The status in the six bytes of an answer to INQUIRY_STA: its flags, the four registers, the labels printed."""
    if len(block) < 6:
        raise ValueError(f'a status of {len(block)} bytes')
    registers = bytes(block[:4])
    return {'flags': flags(registers), 'registers': registers, 'printed': int.from_bytes(block[4:6], 'little')}


def bt_status(frame: bytes) -> dict:
    """The status of an answer on Bluetooth from [14], see status(), with the battery in mV at [24..25] where that
    long ([H] status.rs:7-18, [K] families/e12.ts:171-208)."""
    found = status(frame[14:20])
    if len(frame) >= 26:
        found['battery'] = int.from_bytes(frame[24:26], 'little')
    return found


def usb_status(report: bytes) -> dict:
    """The status of an answer to INQUIRY_STA on USB, see status(), from [1]:
    [0] is not the command ([H] usb_transport.rs:97-100)."""
    return status(report[1:7])


def problems(found: set[str], family: str, usb: bool = False, tagless: bool = False) -> tuple[list[str], list[str]]:
    """Of the flags of a status, those that stop a job and those only told, in the vendor's order;
    usb: a T50 or T80 on USB, tagless: with a roll without a tag, whose tag it cannot read."""
    if family in (T50, T80):
        family = 'usb' if usb else 'bluetooth'
    stops, told = _STOPS[family]
    # A roll without a tag gets a record, see jobs.record()
    unread = tagless and 'label_not_installed' not in found
    return [flag for flag in stops if flag in found and not (unread and flag == 'label_rw_error')], \
        [flag for flag in told if flag in found]


def material(payload: bytes) -> dict | None:
    """The roll an answer to RETURN_MAT tells: UID and code of its tag in hex, catalog ID, material type, mm across
    and along, gap (3 for more than 8, [K] e12.ts:266), labels left; None if shorter ([H] status.rs:192-254)."""
    if len(payload) < 25:
        return None
    gap = payload[20]
    return {'uuid': payload[:7].hex().upper(), 'code': payload[7:15].hex().upper(),
            'catalog': int.from_bytes(payload[15:17], 'little'), 'type': payload[17],
            'across': payload[18], 'along': payload[19], 'gap': 3 if gap > 8 else gap,
            'remaining': int.from_bytes(payload[21:25], 'little')}


def bt_material(frame: bytes) -> dict | None:
    """The roll an answer to RETURN_MAT on Bluetooth tells, see material(), from [22]."""
    return material(frame[22:])


def usb_material(report: bytes) -> dict | None:
    """The roll an answer to RETURN_MAT on USB tells from [1], see material(), and the printer's serial number at
    [40..55], e.g. T0117A2410211517 ([H] usb_transport.rs:102-109)."""
    found = material(report[1:])
    if found is not None:
        found['serial'] = report[40:56].split(b'\x00')[0].decode('ascii', 'replace')
    return found


def device_name(frame: bytes) -> str:
    """The name an answer to RD_DEV_NAME tells, e.g. E10pro or G15: its length less 18 bytes from [22], up to a NUL
    ([H] status.rs:256-268)."""
    length = max(0, int.from_bytes(frame[2:4], 'little') - 18)
    return frame[22:22 + length].split(b'\x00')[0].decode('ascii', 'replace')


def dots_per_mm(frame: bytes) -> float:
    """The dots a mm of an E11 by its answer to READ_DPI, 100 times at
    [22..23]; 8 for a value outside 7 to 8 ([K] families/e11.ts:298-303)."""
    value = int.from_bytes(frame[22:24], 'little') if len(frame) >= 24 else 0
    return value / 100 if 700 <= value <= 800 else DOTS_PER_MM


def rfid_record(catalog: int = NOT_IN_CATALOG, kind: int = DIE_CUT, across: int = 40, along: int = 30, gap: int = 3,
                remaining: int = 480, heat: tuple[int, int] = HEAT, brand: int = 1, tail: int = 0,
                thresholds: tuple[int, int] = (0, 0), sensor: int = 0, curve: int = 2, family: str = T50) -> bytes:
    """The record SET_RFID_DATA gives a T50 or T80 in place of a tag, as the vendor's editor does for rolls without
    one, its defaults those of a roll the editor does not know, code, time stamp and cipher text zero as there
    ([H] rfid.rs:31-175, docs/PROTOCOL.md:217-239)."""
    record = bytearray(RECORD)
    record[:7] = bytes.fromhex(str(catalog).ljust(14, '0')[:14])
    record[24:36] = struct.pack('<HBBBBBBI', catalog, kind, min(across, WIDEST[family]), along,
                                brand, gap, tail, remaining)
    record[36:40] = struct.pack('<HH', *heat)
    record[64:70] = struct.pack('<HHBB', *thresholds, sensor, curve)
    return bytes(record)


# What RETURN_MAT tells of a roll that a record set, see recorded()
RECORDED = ('uuid', 'catalog', 'type', 'across', 'along', 'gap')


def recorded(record: bytes) -> dict:
    """The roll RETURN_MAT tells once the printer took a record, see rfid_record() and material()."""
    return material(record[:7] + bytes(8) + record[24:29] + record[30:31] + record[32:36])


def checksum(buffer: bytes, columns: int, bpc: int) -> int:
    """The checksum of a print buffer: the sum of its header after the checksum and of the last byte of each whole
    256 bytes, 16 bits ([K] families/t5080.ts:163-169)."""
    end = HEADER + columns * bpc
    return (sum(buffer[2:HEADER]) + sum(buffer[255:end:256])) & 0xffff


def _fill(buffer: bytearray, register: tuple[int, int], data: bytes, bpc: int, margins: tuple[int, int] = (1, 1),
          extra: int = 0) -> bytearray:
    """buffer with the columns of data, bpc bytes each, behind their header.
    What follows them stays."""
    columns = len(data) // bpc
    buffer[2:HEADER] = struct.pack('<BBHBxHHBx', *register, columns, bpc, *margins, extra)
    buffer[HEADER:HEADER + len(data)] = data
    buffer[:2] = struct.pack('<H', checksum(buffer, columns, bpc))
    return buffer


def _register(start: bool, end: bool, last: bool) -> int:
    """Byte 2 of the page register of a buffer: the first of a page or label,
    its last, also the last of the job."""
    return (PAGE_START if start else 0) | ((PAGE_END | (JOB_END if last else 0)) if end else 0)


def _dots(img: Image.Image) -> Image.Image:
    return img if img.mode == '1' else img.convert('1', dither=Image.Dither.NONE)


def columns(img: Image.Image) -> tuple[bytes, int]:
    """The columns of a label, its rows across the printhead, black burnt: ceil(rows / 8) bytes a column, dot r in
    bit r % 8 of byte r // 8 ([K] bitmap.ts:75-88); and the bytes a column."""
    img = _dots(img)
    bpc = (img.height + 7) // 8
    data = bytearray(img.transpose(Image.Transpose.TRANSPOSE).tobytes().translate(_LSB_BLACK))
    if img.height % 8:
        # PIL pads each row, white
        keep = (1 << img.height % 8) - 1
        data[bpc - 1::bpc] = bytes(b & keep for b in data[bpc - 1::bpc])
    return bytes(data), bpc


def _singles(buffers: list[bytes], limit: int) -> list[bytes]:
    """A stream of each buffer, TooDense where one takes more than limit bytes."""
    streams = []
    for buffer in buffers:
        streams.append(compress(buffer))
        if len(streams[-1]) > limit:
            raise TooDense(f'a buffer takes {len(streams[-1])} bytes compressed, more than {limit}')
    return streams


def _chunks(buffers: list[bytes], most: int) -> list[tuple[bytes, int]]:
    """The buffers in streams of BLOCK bytes at most, each of the next most that fit, as the vendor's apps drop one
    after the other, with their counts; TooDense where one alone takes more."""
    made = {}

    def joined(start: int, n: int) -> bytes:
        if (start, n) not in made:
            made[start, n] = compress(b''.join(buffers[start:start + n]))
            if n == 1 and len(made[start, n]) > BLOCK:
                raise TooDense(f'a buffer takes {len(made[start, n])} bytes compressed, more than {BLOCK}')
        return made[start, n]

    chunks, i = [], 0
    while i < len(buffers):
        top = min(most, len(buffers) - i)
        n, stream = top, joined(i, top)
        if len(stream) > BLOCK:
            # Guessed by their own streams, which together take a little more than one of them all
            own = [len(joined(k, 1)) for k in range(i, i + top)]
            n = max(k for k in range(1, top + 1) if sum(own[:k]) <= BLOCK)
            stream = joined(i, n)
            while n > 1 and len(stream) > BLOCK:
                n -= 1
                stream = joined(i, n)
            while n < top and len(more := joined(i, n + 1)) <= BLOCK:
                n, stream = n + 1, more
        chunks.append((stream, n))
        i += n
    return chunks


def _fitted(build, pack, most: int) -> tuple[list[bytes], int]:
    """The buffers build(most) makes of a page and what pack() makes of them, in half as many columns where a buffer
    takes more than a stream holds, untried: the vendor's apps send such a stream all the same ([K]
    families/t5080.ts:196-206), [H] refuses it (compress.rs:250-268)."""
    while True:
        try:
            return pack(build(most))
        except TooDense:
            if most == 1:
                raise
            most = (most + 1) // 2


def t50_raster(img: Image.Image, head: int, turned: bool = False) -> Image.Image:
    """A label of the T50 or T80 on head dots as KatasymbolEditor lays it out ([K] t5080.ts:105-113): its length
    across the printhead, right edge on dot 0, top row first, turned for TURNED, the middle rows of more than head."""
    img = _dots(img)
    if turned:
        img = img.transpose(Image.Transpose.ROTATE_180)
    grid = img.transpose(Image.Transpose.ROTATE_90)
    if grid.height > head:
        top = (grid.height - head) // 2
        grid = grid.crop((0, top, grid.width, top + head))
    return grid


def t50_buffers(data: bytes, bpc: int, density: int, kind: int, last: bool, size: int = BUFFER,
                most: int | None = None) -> list[bytes]:
    """A page of the T50 or T80 in print buffers of size bytes as KatasymbolEditor fills them ([K] t5080.ts:136-173):
    (size - 22) // bpc columns each, PageSt, PageEnd and PrtEnd where last; density and kind masked to a byte."""
    most = most or (size - 22) // bpc
    total = len(data) // bpc
    # As there: a black-mark type, 12 to 14, comes as 0 to 2 ([K] t5080.ts:84-92, 152)
    register = (kind << 6 | density << 2) & 0xff
    return [bytes(_fill(bytearray(size), (_register(not start, start + most >= total, last), register),
                        data[start * bpc:(start + most) * bpc], bpc))
            for start in range(0, total, most)]


def usb_blocks(buffers: list[bytes]) -> tuple[list[bytes], int]:
    """The streams of a page on USB and the speed as KatasymbolEditor sends them ([K] t5080.ts:181-207): one stream
    at 60 where the buffers fit, else one each at 20, the T50M's always (185-196, 329-331); TooDense if too big."""
    if buffers and len(buffers[0]) == T50M_BUFFER:
        return _singles(buffers, T50M_BUFFER), 20
    streams = _singles(buffers, BLOCK)
    if len(streams) > 1 and sum(map(len, streams)) <= 4000:
        whole = compress(b''.join(buffers))
        if len(whole) <= BLOCK:
            streams = [whole]
    return streams, 60 if len(streams) == 1 else 20


def bt_blocks(buffers: list[bytes]) -> tuple[list[bytes], int]:
    """The streams of a page on Bluetooth and the speed as Katasymbol for Android sends them ([K] t5080.ts:209-230):
    up to 8 buffers of 4096 bytes in a stream, speed 51 where one holds the page, else 6 a buffer in it plus 3."""
    chunks = _chunks(buffers, 8)
    first = chunks[0][1]
    return [stream for stream, _ in chunks], 51 if first == len(buffers) else 6 * first + 3


def t50_streams(data: bytes, bpc: int, density: int, kind: int, last: bool, usb: bool,
                size: int = BUFFER) -> tuple[list[bytes], int]:
    """The streams of a page of the T50 or T80 and the speed, see t50_buffers(), usb_blocks() and bt_blocks()."""
    def build(most: int) -> list[bytes]:
        return t50_buffers(data, bpc, density, kind, last, size, most)

    return _fitted(build, usb_blocks if usb else bt_blocks, (size - 22) // bpc)


def e_raster(img: Image.Image) -> Image.Image:
    """A label of the E10 or E11 on its 96 dots: the middle 88 rows of img, row 0 on dot 4, column 0 first, neither
    turned nor mirrored ([K] t15.ts:57-77, e11.ts:68-82)."""
    img = _dots(img)
    if img.height > PRINTED:
        top = (img.height - PRINTED) // 2
        img = img.crop((0, top, img.width, top + PRINTED))
    raster = Image.new('1', (img.width, HEADS[E10]), 1)
    raster.paste(img, (0, (HEADS[E10] - img.height) >> 1))
    return raster


def head_rate(density: int) -> int:
    """SET_HEADRATE for an E10's density 1 to 7, 80 to 140, as the iOS app sends it: SUPRINT's raw density for a G
    in the name printed 1 and 7 alike on a T0179G... ([K] families/t15.ts:45-55)."""
    return 70 + 10 * density


def _first_ink(data: bytes, limit: int) -> int:
    """The column before the first with a dot, or the first, limit - 1 at
    most (SUPRINT's GetNoZeroIndex, [K] families/t15.ts:155-161)."""
    i = 0
    while i < limit and not any(data[i * 12:(i + 1) * 12]):
        i += 1
    if i > 0:
        i -= 1
    return limit - 1 if i >= limit else i


def e10_job(labels: list[bytes], density: int, die_cut: bool = False, gap: int = 3, cut: int = CUT_LAST,
            ble: bool = False) -> tuple[list[bytes], list[int], int]:
    """An E10 job as SUPRINT's T15Print sends it ([K] families/t15.ts:137-230): 4000-byte buffers, one reused, a
    stream each, the blank start pulled back by PAPER_BACK; with ble no frame marker in a write, see _unmarked().
    The streams, the buffers of each label and the columns pulled back."""
    buffer = bytearray(E_BUFFER)
    streams, counts, back, made = [], [], 0, {}

    def packed(raw: bytes) -> bytes:
        # Copies of a label take the same buffers
        if raw not in made:
            made[raw] = compress(raw)
        return made[raw]

    for n, data in enumerate(labels):
        last = n == len(labels) - 1
        cuts = CUT_EACH if cut == CUT_EACH else 1 if cut == CUT_LAST and last else 0
        total, start = len(data) // 12, 0
        if not n:
            limit = int((6.5 - gap) * 8) if die_cut else E10_LEAD
            start = _first_ink(data, limit)
            back = 0 if start >= limit - 1 else limit - start
            start = max(0, min(start, total - 1))
        count = 0
        for at in range(start, total, E_COLUMNS):
            end = min(at + E_COLUMNS, total)
            register = (_register(at == start, end == total, last) | cuts << 4, (density << 2 | 0x10) & 0xff)
            _fill(buffer, register, data[at * 12:end * 12], 12, extra=start if at == start else 0)
            sent = bytes(buffer)
            stream = packed(sent)
            streams.append(_unmarked(sent, stream, packed) if ble else stream)
            count += 1
        counts.append(count)
    return streams, counts, back


def _unmarked(buffer: bytes, stream: bytes, packed) -> bytes:
    """packed(buffer), its stream, where it looks like a frame's start in a 128-byte write, packed with a dot of a
    copy of the buffer changed there, as the iOS app sends it ([K] families/t15.ts:121-135), MARKER_TRIES at most."""
    changed = bytearray(buffer)
    for bit in range(MARKER_TRIES):
        hits = [i for i in _MARKERS if stream[i:i + 1] == b'\xaa' and stream[i + 1:i + 2] in _MARKER_COMMANDS]
        if not hits:
            break
        for i in hits:
            changed[i] = buffer[i] ^ 1 << bit
        stream = packed(bytes(changed))
    return stream


def e11_margins(length_mm: float, columns: int, continuous: bool, dpmm: float = DOTS_PER_MM) -> tuple[int, int]:
    """The blank columns before and after an E11 label as G15Print reckons them ([K] families/e11.ts:84-99): 2 mm on
    continuous tape, else half what the length leaves, 4 at least; its 32-bit floats give the same here."""
    if continuous:
        margin = int(E11_ENDS * dpmm)
        return margin, margin
    span = length_mm * dpmm - columns
    before = int(span / 2)
    return max(4, before), max(4, int(span - before))


def e11_label(data: bytes, density: int, last: bool, margins: tuple[int, int]) -> list[bytes]:
    """An E11 label as G15Print sends it ([K] families/e11.ts:118-158): 4000-byte buffers, one reused, a stream each;
    FirstCut 3, density and material 1 in the register, PrtEnd where last, the margins of e11_margins()."""
    buffer = bytearray(E_BUFFER)
    total = len(data) // 12
    streams = []
    for start in range(0, total, E_COLUMNS):
        end = min(start + E_COLUMNS, total)
        register = (_register(not start, end == total, last), (3 | density << 2 | 1 << 6) & 0xff)
        _fill(buffer, register, data[start * 12:end * 12], 12, margins)
        streams.append(compress(buffer))
    return streams


def e12_raster(img: Image.Image) -> Image.Image:
    """An E12 label on its 96 dots as supvan-e12 lays it out ([K] families/e12.ts:50-72): centered, cropped or
    padded, then turned, its right end first, its bottom row on dot 0."""
    img = _dots(img)
    head = HEADS[E12]
    top = -((img.height - head) // 2) if img.height > head else (head - img.height) >> 1
    raster = Image.new('1', (img.width, head), 1)
    raster.paste(img, (0, top))
    return raster.transpose(Image.Transpose.ROTATE_180)


def e12_buffers(data: bytes, density: int, kind: int = DIE_CUT, most: int = (BUFFER - 22) // 12) -> list[bytes]:
    """An E12 label in 4096-byte buffers as supvan-e12 fills them ([K] families/e12.ts:90-131): 339 columns each, the
    first and last 8 fed blank, density in the register and [12], material 1 or kind; each label a job."""
    total = len(data) // 12 - 2 * E12_ENDS
    if total <= 0:
        raise TooShort('the label is shorter than its blank ends')
    density = max(0, min(15, density))
    register = (density << 2 | kind << 6) & 0xff
    return [bytes(_fill(bytearray(BUFFER), (_register(not start, start + most >= total, True), register),
                        data[(E12_ENDS + start) * 12:(E12_ENDS + min(start + most, total)) * 12], 12,
                        (E12_ENDS, E12_ENDS), density))
            for start in range(0, total, most)]


def e12_blocks(buffers: list[bytes]) -> tuple[list[bytes], int]:
    """The streams of an E12 label and the speed as supvan-e12 sends them ([K] families/e12.ts:145-169): up to 4
    buffers of 4096 bytes in a stream; speed 20 for more streams, else by the bytes a buffer, see SPEEDS."""
    streams = [stream for stream, _ in _chunks(buffers, 4)]
    if len(streams) > 1:
        return streams, 20
    each = len(streams[0]) // len(buffers)
    return streams, next((speed for over, speed in SPEEDS if each > over), 60)


def e12_streams(data: bytes, density: int, kind: int = DIE_CUT) -> tuple[list[bytes], int]:
    """The streams of an E12 label and the speed, see e12_buffers() and e12_blocks(); halved where too dense."""
    def build(most: int) -> list[bytes]:
        return e12_buffers(data, density, kind, most)

    return _fitted(build, e12_blocks, (BUFFER - 22) // 12)


VENDOR = 0x1820
# The T50 and T80 by USB product ID, named as KatasymbolEditor names them ([K] devices.ts:22-44);
# the T80 Pro+ (0x207b) and T50 Plus+ (0x207c) of 300 dpi left out
USB_MODELS = {0x2070: (T50, 'T50M'), 0x2071: (T50, 'T50 Max'), 0x2072: (T50, 'T50M Plus'),
              0x2073: (T50, 'T50M Pro'), 0x2074: (T50, 'T50S'), 0x2075: (T80, 'T80M'), 0x2076: (T50, 'T50M Pro'),
              0x2077: (T50, 'T50i'), 0x2078: (T80, 'T80M Pro'), 0x2079: (T80, 'A80 Pro'),
              0x207a: (T80, 'T80M Pro'), 0x207d: (T50, 'T50 Max'), 0x207e: (T80, 'T80 Max'),
              0x207f: (T50, 'T50M Pro'), 0x2170: (T50, 'T50 Max')}
# The T50M, of T50M_BUFFER
T50M = 0x2070
# Bluetooth names are serial numbers starting with these, e.g. T0117A2410211517 of a T50M Pro
# ([K] devices.ts:146-196; T50A to T50S and the T80s from [H] data/models.toml:216-329)
BLUETOOTH_NAMES = (
    (T50, 'T50M Pro', ('T0096A', 'T0117A', 'T0118A', 'T0129A', 'T0147B', 'T0148', 'T0170', 'T0178', 'T0205',
                       'T0211', 'T0212', 'T0213', 'T0221', 'T0162B', 'T0163B', 'T0112A', 'T0101A')),
    (T50, 'T50 Pro', ('T0046A', 'T0149B', 'T0159B', 'T0200', 'T0100A', 'T0145B', 'T0150B', 'T0201', 'T0151B',
                      'T0113A', 'T0152B', 'T0160B', 'T0202')),
    (T50, 'A50 Pro', ('T0097A', 'T0153B', 'T0161B', 'T0206', 'T0154B', 'T0114A', 'T0146B', 'T0155B', 'T0115A',
                      'T0156B')),
    (T50, 'T50A', ('T0013A', 'T0020A', 'T0121A')),
    (T50, 'T50M', ('T0021A', 'T0022A', 'T0104A')),
    (T50, 'T50M Plus', ('T0021B', 'T0102B', 'T0103B', 'T0116B')),
    (T50, 'T50 Plus', ('T0013B', 'T0020B')),
    (T50, 'T50 Max', ('T0192', 'T0204')),
    (T50, 'T50S', ('T0099A',)),
    (T80, 'T80S', ('T0033A', 'T0175A')),
    (T80, 'T80M', ('T0111A',)),
    (T80, 'T80M Pro', ('T0173', 'T0174')),
    (T80, 'T80 Pro', ('T0171', 'T0186')),
    (T80, 'T80 Max', ('T0193',)),
    (E10, 'E10', ('T0007', 'T0010', 'T0011', 'T0012', 'T0017', 'T0025', 'T0026', 'T0027', 'T0028', 'T0034', 'T0035',
                  'T0036', 'T0037', 'T0038', 'T0039', 'T0040', 'T0041', 'T0042', 'T0043', 'T0044', 'T0045', 'T0057',
                  'T0058', 'T0059', 'T0060', 'T0061', 'T0064', 'T0065', 'T0066', 'T0067', 'T0068', 'T0071', 'T0072',
                  'T0073', 'T0075', 'T0077', 'T0078', 'T0081', 'T0082', 'T0083', 'T0084', 'T0085', 'T0086', 'T0087',
                  'T0088', 'T0089', 'T0090', 'T0091', 'T0092', 'T0093', 'T0094', 'T0095', 'T0098', 'T0124', 'T0125',
                  'T0126', 'T0127', 'T0130', 'T0131', 'T0132', 'T0133', 'T0134', 'T0135', 'T0136', 'T0137', 'T0143',
                  'T0144', 'T0176', 'T0177', 'T0179', 'T0180', 'T0207', 'T0208', 'T0209', 'T0210', 'T0222', 'T0223')),
    (E10, 'T10', ('T0001', 'T0002', 'T0003', 'T0004', 'T0005', 'T0008', 'T0009', 'T0074', 'T0236')),
    (E10, 'T11', ('T0006',)),
    (E10, 'T12', ('T0032',)),
    (E10, 'T1', ('T0232',)),
    (E10, 'T10 Plus', ('T0070',)),
    (E10, 'T10 Pro', ('T0076', 'T0140')),
    (E10, 'A10 Plus', ('T0079',)),
    (E10, 'A10 Pro', ('T0080', 'T0141')),
    (E11, 'E11', ('T0138', 'T0139', 'T0181', 'T0182', 'T0183', 'T0184', 'T0216', 'T0217', 'T0218', 'T0219',
                  'T0224', 'T0225', 'T0226', 'T0227')),
    (E12, 'E12', ('T0187', 'T0188', 'T0189', 'T0190', 'T0194', 'T0195', 'T0196', 'T0197', 'T0228', 'T0229',
                  'T0230', 'T0231')))
_PREFIXES = sorted(((prefix, family, model) for family, model, prefixes in BLUETOOTH_NAMES for prefix in prefixes),
                   key=lambda found: -len(found[0]))
# On classic Bluetooth only the answer to RD_DEV_NAME names the model, e.g. E10pro or G15; an E11's is a guess,
# its apps never ask it ([K] devices.ts:208-241)
ANSWERED = ((E10, re.compile('E10|T10|T11|T12|A10|T1$', re.IGNORECASE)), (E11, re.compile('E11', re.IGNORECASE)),
            (E12, re.compile('E12|G15$', re.IGNORECASE)))
# Models of another protocol, SUPRINT's "printing process 16", by their
# Bluetooth names ([K] devices.ts:198-206)
REFUSED = (('E16', ('T0053', 'T0105', 'T0054', 'T0107', 'T0055', 'T0106', 'T0122', 'T0123')),
           ('T16', ('T0047', 'T0052')), ('A16', ('T0056', 'T0069')))


def bluetooth_model(name: str) -> tuple[str, str] | None:
    """The family and the model of a printer by the longest prefix of BLUETOOTH_NAMES in its name, any case, or by
    its answer to RD_DEV_NAME, see ANSWERED; None for another name, see also refused()."""
    upper = name.upper()
    for prefix, family, model in _PREFIXES:
        if upper.startswith(prefix):
            return family, model
    for family, pattern in ANSWERED:
        if pattern.match(name):
            return family, name
    return None


def refused(name: str) -> str | None:
    """The model of another protocol, see REFUSED, a Bluetooth name or an
    answer to RD_DEV_NAME names, None for another name."""
    upper = name.upper()
    for model, prefixes in REFUSED:
        if upper.startswith(prefixes) or upper.startswith(model):
            return model
    return None


# Tapes of the E10, E11 and E12 by catalog ID: mm across and along (0 continuous) and gap ([K]
# catalog/t15.json); 12.5 x 109 mm are cable labels, 74 mm and a flag of 35
E_LABELS = {(12, 22, 3): (25002, 25030, 25031, 25032, 25033, 25034, 25035),
            (12, 30, 3): (25003, 25036, 25037, 25038, 25039, 25040, 25057),
            (12, 40, 3): (25004, 25010, 25014, 25017, 25020),
            (12.5, 109, 3): (25077, 25078),
            (14, 30, 3): (25064,),
            (14, 50, 3): (25041, 25042, 25043, 25058),
            (15, 30, 3): (25005, 25011, 25015, 25018, 25021, 25023),
            (15, 50, 3): (25006, 25012, 25024, 25025, 25026, 25027, 25028, 25029),
            (15, 0, 0): (25001, 25007, 25013, 25016, 25019, 25022, 25044, 25045, 25046, 25048, 25049, 25050, 25051,
                         25052, 25053, 25054, 25055, 25056)}
# Rolls of the T50 and T80, mm across and along (0 continuous) with material type and gap of each
# kind ([K] catalog/t5080.json); the T50 takes those up to 52 mm, cropped to its head
T50_ROLLS = {
    (20, 10): ((1, 3), (1, 8)), (20, 30): ((1, 3), (1, 8)), (23, 85): ((1, 3),), (25, 15): ((1, 0),),
    (25, 30): ((1, 3), (1, 8)), (25, 38): ((1, 3), (1, 8)), (25, 66): ((1, 3), (1, 8)), (25, 78): ((1, 8),),
    (25, 83): ((1, 3),), (28, 30): ((1, 3), (12, 3)), (28, 50): ((1, 3), (12, 3)), (28, 89): ((1, 3), (1, 8)),
    (30, 15): ((1, 3), (1, 8)), (30, 20): ((1, 3), (1, 8)), (30, 25): ((1, 3), (1, 8)), (30, 30): ((1, 3), (1, 8)),
    (30, 32): ((1, 3), (1, 8)), (30, 37): ((12, 3),), (30, 45): ((1, 3), (1, 8)), (30, 95): ((1, 8),),
    (30, 170): ((1, 3),), (35, 76): ((1, 3), (1, 8)), (38, 25): ((1, 3), (1, 8)), (38, 60): ((1, 8),),
    (38, 70): ((1, 3), (1, 8)), (40, 15): ((1, 3), (1, 8)), (40, 20): ((1, 0), (1, 3), (1, 8), (12, 3)),
    (40, 25): ((1, 3),), (40, 30): ((1, 0), (1, 3), (1, 8), (12, 3)), (40, 35): ((1, 3),),
    (40, 40): ((1, 3), (1, 8)), (40, 60): ((1, 3), (1, 8), (12, 3)), (40, 65): ((1, 3),),
    (40, 80): ((1, 3), (1, 8)), (40, 95): ((1, 3), (1, 8)), (42, 90): ((1, 3), (1, 8)), (45, 20): ((1, 3),),
    (45, 30): ((1, 3), (1, 8)), (45, 60): ((1, 3), (1, 8)), (45, 65): ((1, 8),), (45, 70): ((1, 3),),
    (46, 11): ((1, 3),), (49, 25): ((13, 5),), (49, 30): ((13, 5),), (50, 0): ((0, 0),),
    (50, 20): ((1, 3), (1, 8)), (50, 25): ((1, 3), (1, 8)), (50, 30): ((1, 0), (1, 3), (1, 8), (13, 0), (13, 5)),
    (50, 35): ((1, 3),), (50, 50): ((1, 3), (1, 8)), (50, 70): ((1, 3), (1, 8)),
    (50, 80): ((1, 0), (1, 3), (1, 8), (12, 3)), (50, 85): ((1, 3),), (50, 90): ((13, 0), (13, 3)),
    (52, 52): ((1, 3), (1, 8)), (52, 57): ((12, 3),), (59, 40): ((14, 5),), (59, 90): ((13, 5),),
    (60, 40): ((1, 3), (1, 4), (14, 3)), (60, 80): ((1, 3),), (60, 90): ((1, 3), (14, 3)),
    (69, 38): ((13, 5), (14, 5)), (70, 38): ((1, 3), (13, 3), (14, 3), (14, 5)), (70, 40): ((1, 3),),
    (70, 50): ((1, 3),), (70, 80): ((1, 3),), (70, 100): ((1, 3),), (73, 25): ((1, 3), (1, 8)),
    (74, 38): ((14, 5),), (75, 20): ((1, 8),), (75, 38): ((1, 3), (14, 3)), (75, 40): ((1, 3),),
    (75, 100): ((1, 3),), (75, 110): ((1, 3),), (75, 120): ((1, 3),)}
# Round labels of 50 mm on rolls 52 mm wide
ROUND = ((52, 52), (52, 57))
