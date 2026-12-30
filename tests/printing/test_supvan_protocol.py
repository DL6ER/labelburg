"""Supvan's printers: the bytes of their commands, answers and print buffers as [H] and [K] send them, khromov's
golden buffers, and the LZMA streams of compress.py as Python's lzma module decodes them."""
import hashlib
import lzma
import random
import re
import struct

import pytest
from PIL import Image

from app.labeldesigner.drivers.supvan import compress as encoder, protocol
from app.labeldesigner.drivers.supvan.compress import DICTIONARY, PROPERTIES, compress

# A real E12's answers to INQUIRY_STA, idle, and to RETURN_MAT with a roll of
# 12 x 40 mm die-cut labels (khromov scripts/test-e12.ts:68-69)
E12_STATUS = bytes.fromhex('7e5a16001003551123010000000000000000000000002001f30f')
E12_MATERIAL = bytes.fromhex('7e5a380010035530780a0000000000000000000000001ddfccda1410809a959dd2e5975d8bac61010c'
                             '280300000000460552031a040d10010c000003')


def _hex(text: str) -> bytes:
    """Hex bytes, (z N) for N zero bytes."""
    return bytes.fromhex(re.sub(r'\(z (\d+)\)', lambda m: '00' * int(m.group(1)), text))


# Streams of literals only of a label of each family, made by another encoder than compress.py: they must decode
# to the buffers made here
T50_STREAM = _hex('5D 00 20 00 00 00 30 00 00 00 00 00 00 00 70 00 3C 42 F3 8A 7C 56 7F CC A7 34 70 D8 BF B4 7F 77'
                  'ED B8 1C AC 1E 9C 82 49 3D EB 03 49 12 5C E9 3F 8D D1 46 F4 38 AC B2 54 FE 24 5D DE 40 66 EF 03'
                  '9E E3 FB 26 B0 E0 ED EE 44 8E 9E 48 B7 (z 111) 5A 5A 3D 03 C7 5B B3 F5 0B F5 05 D2 C8 (z 98)'
                  '03 DB 56 F5 26 9A EE 79 FF C9 FC A4 7F CD 54 (z 102)')
E10_STREAM = _hex('5D 00 20 00 00 A0 0F 00 00 00 00 00 00 00 16 00 3F DE 31 38 A2 CE 04 B5 51 4E 03 D0 8C 1F 16 15'
                  'EA DF E3 A8 42 F0 93 92 30 2D F3 F6 EA 21 76 54 73 5B 09 84 D3 29 6D 92 7A 7F FF CE CC B6 A1 11'
                  '6F 41 1C D2 6A 0F 39 99 0F 27 0E 6C 68 8D 22 93 80 (z 120)')
E11_STREAM = _hex('5D 00 20 00 00 A0 0F 00 00 00 00 00 00 00 2E 80 3D C5 19 B4 D4 FE A5 16 FD 20 3D F0 D6 DF 57 D5'
                  '8C 19 CC 86 BC 7D F4 FF A4 B0 8C 90 CE 1A D5 C0 6D 0C 48 64 C4 70 E9 4A 29 A9 B2 B3 F9 00 45 E6'
                  'A5 BB FA 3F 13 4A 0C FC E4 E0 63 C6 ED A3 A2 2A C5 (z 122)')
E12_STREAM = _hex('5D 00 20 00 00 00 10 00 00 00 00 00 00 00 57 00 3D B6 F1 EF C0 19 84 13 BE 2B A9 E0 1B 3E F6 (z 116)'
                  '08 E2 B8 F2 6D 22 13 E5 93 9A 44 A4 58 AB 12 62 5F 44 C1 4A 5A 58 43 4F 1E A6 71 68 73 7E C7 1F F6'
                  '(z 12)')

# Digests of all buffers of a page of khromov's designs (scripts/fixtures/t5080-golden.json): (w, h, seed, 1 dot
# in sparse), turned, density, head
T50_GOLDEN = (
    ((320, 240, 1, 16), False, 4, 384, (240, 40, 3),
     'bd2f2d397ee84e2f475572383a9eb2462c371e3a90c7194f546e8b506a40b66b',
     '09ed02500d2865381117bb795f7516525cb3f16665a6bd8dcb0036f18671a19e'),
    ((384, 832, 2, 16), False, 4, 384, (832, 48, 10),
     'be575b4d2cb6618c5900ee20ab16d04e234469191dcdc2e2dfd7b09813edfa92',
     '035d69369f09fbc160726dabf27b2a6a98f9928ba2344b46570f57048a6806d5'),
    ((384, 840, 3, 16), False, 6, 384, (840, 48, 10),
     '2eb18440fb19112d1d911ce20f34f6507eb464e0394c434e19bc77f556831b19',
     'c10d14faac095f721c6f07be7cc2210e027eb131660e396d30f3b3efcc933e71'),
    ((400, 1600, 4, 2), False, 7, 384, (1600, 48, 20),
     '39ea09840a52a5baccae5fe2b5ecf206568e49ebb2b4ed8daee3f7bc7be81343',
     'e4e24bc770896fc71b13bc64a3201382b36b5234768a0aa6ffa0163030a31e12'),
    ((576, 480, 6, 8), False, 5, 576, (480, 72, 9),
     '531f365e969cb2b5d8e3a1e6810a73b864083eae049363a971491dc99432d5a6',
     '928425195abdf5fffef40b2daf51c168e17d4aed3d44b591325ca0bbdec7db22'))
# Digests of each buffer of khromov's E12 designs as supvan-e12, tried on an
# E12, makes them (scripts/fixtures/e12-python.json): mm long, rows, seed, density
E12_GOLDEN = (
    ((40, 96, 1, 4), ('bd0ac16cdd1dfa0a70e8e0d1f0b1e9b140e66dfe9f3a2571373a44aa8bf8584f',)),
    ((100, 96, 2, 7), ('e633a59c8aa7320e605af2def2e08dc9631077f96f95ce8b8e0cf9775e37af47',
                       'fd8233c377a83456c4a3717630307e0d084b1f755ee661f87c6375cfa5b5e388',
                       'cd98a95cae11298de8f0e858f35a79fa4b169dc5aea30137f7b35cf0e31cf4a0')),
    ((30, 72, 3, 4), ('bd7adcf21f71f0bd8a58f59ba1a618f630157cee68bda6c1f9047c99e723070c',)),
    ((30, 120, 4, 4), ('05203be1cd2b7a1b546af7d9f614a35106f63c644072ccc2c78204ee70e765bd',)))


def image(width: int, height: int, ink) -> Image.Image:
    """A label of black and white, ink(x, y) black."""
    return Image.frombytes('L', (width, height),
                           bytes(0 if ink(x, y) else 255 for y in range(height) for x in range(width))).convert('1')


def _lcg(s: int) -> int:
    # JavaScript's (s * 1103515245 + 12345) >>> 0, in doubles as there
    return int(float(s) * 1103515245.0 + 12345.0) % 2 ** 32


def _noise(width: int, height: int, seed: int, dot) -> Image.Image:
    """khromov's designs: a frame, a diagonal, a block at the top left and
    noise where dot(s, x, y) of the next LCG value s."""
    s, rows = seed, []
    for y in range(height):
        row = bytearray(width)
        for x in range(width):
            s = _lcg(s)
            row[x] = 0 if dot(s, x, y) or x - 20 == y or (x < 40 and y < 20) else 255
        rows.append(bytes(row))
    return Image.frombytes('L', (width, height), b''.join(rows)).convert('1')


def t50_design(width: int, height: int, seed: int, sparse: int) -> Image.Image:
    """khromov scripts/test-t5080.ts:46-58."""
    return _noise(width, height, seed, lambda s, x, y: x in (0, width - 11) or y in (0, height - 4)
                  or (s >> 24) < 256 / sparse)


def e12_design(length_mm: int, rows: int, seed: int) -> Image.Image:
    """khromov scripts/test-e12.ts:28-41."""
    width = length_mm * 8
    return _noise(width, rows, seed, lambda s, x, y: x in (10, width - 11) or y in (3, rows - 4) or not s >> 28)


def _random(seed: int, n: int, pick=None) -> bytes:
    rng = random.Random(seed)
    return bytes(pick(rng) if pick else rng.getrandbits(8) for _ in range(n))


def reply(command: int, data: bytes) -> bytes:
    """An answer of a printer on Bluetooth, data from [10] on, the checksum their sum."""
    return protocol.MAGIC + struct.pack('<H', len(data) + 6) + bytes([0x10, 0x03, 0x55, command]) \
        + struct.pack('<H', sum(data) & 0xffff) + data


def unpacked(stream: bytes) -> bytes:
    decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    data = decompressor.decompress(stream)
    assert decompressor.eof
    return data


def buffers_of(streams: list[bytes], size: int) -> list[bytes]:
    """The buffers of size bytes the streams hold, as a printer decodes them."""
    data = b''.join(unpacked(stream) for stream in streams)
    return [data[i:i + size] for i in range(0, len(data), size)]


def built(monkeypatch, name: str) -> list[list[bytes]]:
    """The buffers each call of protocol.<name>() made, the last of them those a stream function sent."""
    made, build = [], getattr(protocol, name)
    monkeypatch.setattr(protocol, name, lambda *args: made.append(build(*args)) or made[-1])
    return made


def columns_of(buffers: list[bytes]) -> bytes:
    """The columns the buffers hold, by their headers."""
    return b''.join(b[14:14 + int.from_bytes(b[4:6], 'little') * b[6]] for b in buffers)


# The commands of the print flows on Bluetooth ([H] cmd.rs:180-225, [K] families/t5080-bt.ts:34-42)
@pytest.mark.parametrize('command, a, b, sent', [
    (protocol.CHECK_DEVICE, 0, 0, '7E 5A 0C 00 10 01 AA 12 01 00 00 01 00 00 00 00'),
    (protocol.INQUIRY_STA, 0, 0, '7E 5A 0C 00 10 01 AA 11 01 00 00 01 00 00 00 00'),
    (protocol.START_PRINT, 0, 0, '7E 5A 0C 00 10 01 AA 13 01 00 00 01 00 00 00 00'),
    (protocol.STOP_PRINT, 0, 0, '7E 5A 0C 00 10 01 AA 14 01 00 00 01 00 00 00 00'),
    (protocol.RD_DEV_NAME, 0, 0, '7E 5A 0C 00 10 01 AA 16 01 00 00 01 00 00 00 00'),
    (protocol.STRD_MAT, 0, 0, '7E 5A 0C 00 10 01 AA 18 01 00 00 01 00 00 00 00'),
    (protocol.READ_DPI, 0, 0, '7E 5A 0C 00 10 01 AA 22 01 00 00 01 00 00 00 00'),
    (protocol.RETURN_MAT, 0, 0, '7E 5A 0C 00 10 01 AA 30 01 00 00 01 00 00 00 00'),
    (protocol.BLT_CONTROL, 0, 0, '7E 5A 0C 00 10 01 AA 37 01 00 00 01 00 00 00 00'),
    (protocol.SET_H_SHIFT, 4, 0, '7E 5A 0C 00 10 01 AA 38 05 00 00 01 04 00 00 00'),
    (protocol.SET_H_SHIFT, 0, 0, '7E 5A 0C 00 10 01 AA 38 01 00 00 01 00 00 00 00'),
    (protocol.SET_V_SHIFT, -4, 0, '7E 5A 0C 00 10 01 AA 39 FC 01 00 01 FC FF 00 00'),
    (protocol.NEXT_ZIPPEDBULK, 512, 1, '7E 5A 0C 00 10 01 AA 5C 04 00 00 01 00 02 01 00'),
    (protocol.NEXT_ZIPPEDBULK, 512, 3, '7E 5A 0C 00 10 01 AA 5C 06 00 00 01 00 02 03 00'),
    (protocol.BUF_FULL, 0, 0, '7E 5A 0C 00 10 01 AA 10 01 00 00 01 00 00 00 00'),
    # The worked checksum: 00 + 01 + d2 + 04 + 3c + 00 = 0x113
    (protocol.BUF_FULL, 1234, 60, '7E 5A 0C 00 10 01 AA 10 13 01 00 01 D2 04 3C 00'),
    (protocol.BUF_FULL, 416, 51, '7E 5A 0C 00 10 01 AA 10 D5 00 00 01 A0 01 33 00'),
    (protocol.BUF_FULL, 192, 60, '7E 5A 0C 00 10 01 AA 10 FD 00 00 01 C0 00 3C 00'),
    (protocol.SET_HEADRATE, 110, 0, '7E 5A 0C 00 10 01 AA C9 6F 00 00 01 6E 00 00 00'),
    (protocol.PAPER_BACK, 48, 0, '7E 5A 0C 00 10 01 AA BA 31 00 00 01 30 00 00 00'),
    (protocol.SET_RFID_DATA, 80, 0, '7E 5A 0C 00 10 01 AA 5D 51 00 00 01 50 00 00 00')])
def test_bluetooth_commands(command, a, b, sent):
    assert protocol.bt_command(command, a, b) == bytes.fromhex(sent)


# The commands on USB, each in a report of 64 bytes ([H] usb_transport.rs:47-60, [K] channel.ts:106-126)
@pytest.mark.parametrize('command, value, extra, sent', [
    (protocol.CHECK_DEVICE, 0, None, 'C0 40 00 00 12 00 08 00'),
    (protocol.INQUIRY_STA, 0, None, 'C0 40 00 00 11 00 08 00'),
    (protocol.START_PRINT, 1, None, 'C0 40 00 01 13 00 08 00'),
    (protocol.STOP_PRINT, 0, None, 'C0 40 00 00 14 00 08 00'),
    (protocol.RETURN_MAT, 0, None, 'C0 40 00 00 30 00 08 00'),
    (protocol.NEXT_ZIPPEDBULK, 1234, None, 'C0 40 04 D2 5C 00 08 00'),
    (protocol.NEXT_ZIPPEDBULK, 416, None, 'C0 40 01 A0 5C 00 08 00'),
    (protocol.BUF_FULL, 1234, 60, 'C0 40 04 D2 10 00 08 00 00 3C'),
    (protocol.BUF_FULL, 1234, 20, 'C0 40 04 D2 10 00 08 00 00 14'),
    (protocol.BUF_FULL, 416, 60, 'C0 40 01 A0 10 00 08 00 00 3C'),
    (protocol.SET_RFID_DATA, 80, None, 'C0 40 00 50 5D 00 08 00')])
def test_usb_commands(command, value, extra, sent):
    report = protocol.usb_command(command, value, extra)
    assert len(report) == 64
    # PyUSB writes the report as it is: no report ID 00 first
    assert report == bytes.fromhex(sent).ljust(64, b'\x00')


def test_real_answer_checksums():
    # The rule of the checksum of an answer holds on both captures, see reply()
    assert reply(protocol.INQUIRY_STA, E12_STATUS[10:]) == E12_STATUS
    assert reply(protocol.RETURN_MAT, E12_MATERIAL[10:]) == E12_MATERIAL


def test_replies_whole():
    assert protocol.bt_replies(E12_STATUS) == ([E12_STATUS], b'')
    assert protocol.bt_replies(b'') == ([], b'')


@pytest.mark.parametrize('cut', range(1, len(E12_STATUS)))
def test_replies_split(cut):
    # Notifications in two pieces, the second with the start of the next answer
    found, rest = protocol.bt_replies(E12_STATUS[:cut])
    assert found == []
    assert rest == E12_STATUS[:cut]
    found, rest = protocol.bt_replies(rest + E12_STATUS[cut:] + E12_MATERIAL[:5])
    assert found == [E12_STATUS]
    assert rest == E12_MATERIAL[:5]


def test_replies_byte_by_byte():
    received, found = b'', []
    for byte in E12_STATUS + E12_MATERIAL:
        frames, received = protocol.bt_replies(received + bytes([byte]))
        found += frames
    assert found == [E12_STATUS, E12_MATERIAL]
    assert received == b''


def test_replies_resync():
    # Bytes before 7e 5a, implausible lengths, a 7e at the end that waits for its 5a
    noise = b'\x00\x55\x7e\x00' + protocol.MAGIC + b'\xff\x7f' + protocol.MAGIC + b'\x02\x00\x10'
    found, rest = protocol.bt_replies(noise + E12_STATUS + E12_MATERIAL + b'\x7e')
    assert found == [E12_STATUS, E12_MATERIAL]
    assert rest == b'\x7e'
    assert protocol.bt_replies(b'\x01\x02\x03') == ([], b'')


# The bits of the status ([H] status.rs:169-190): the register byte from [14] on Bluetooth,
# from [1] on USB, and the mask
@pytest.mark.parametrize('at, mask, name', [
    (0, 0x01, 'buffer_full'), (0, 0x02, 'label_rw_error'), (0, 0x04, 'label_end'), (0, 0x08, 'label_mode_error'),
    (0, 0x10, 'ribbon_rw_error'), (0, 0x20, 'ribbon_end'), (0, 0x40, 'low_battery'), (1, 0x04, 'device_busy'),
    (1, 0x08, 'head_temp_high'), (2, 0x08, 'cover_open'), (2, 0x10, 'insert_usb'), (2, 0x40, 'printing'),
    (3, 0x01, 'label_not_installed'), (3, 0x80, 'charging')])
def test_status_bits(at, mask, name):
    block = bytearray(6)
    block[at] = mask
    frame = bytearray(E12_STATUS)
    frame[14:20] = block
    assert protocol.bt_status(bytes(frame))['flags'] == {name}
    report = bytes([0x08]) + bytes(block) + bytes(57)
    assert protocol.usb_status(report)['flags'] == {name}


def test_status_unnamed_bits():
    # MSTA high 0x01 has no name: no flag, the register as it is
    found = protocol.usb_status(bytes([0x08, 0x00, 0x01, 0x40, 0x00, 0x07, 0x01]) + bytes(57))
    assert found == {'flags': {'printing'}, 'registers': bytes([0x00, 0x01, 0x40, 0x00]), 'printed': 263}


def test_status_of_a_real_e12():
    assert protocol.bt_status(E12_STATUS) == {'flags': set(), 'registers': bytes(4), 'printed': 0, 'battery': 4083}
    # Shorter, without the battery, or without the status
    assert 'battery' not in protocol.bt_status(E12_STATUS[:22])
    with pytest.raises(ValueError):
        protocol.bt_status(E12_STATUS[:19])


# The status khromov's tests give the E10 and E11 from the vendor's apps on an emulator (scripts/fixtures/
# t15-golden.json, e11-golden.json), and the decisions taken for the E10, E11 and E12
@pytest.mark.parametrize('family, registers, stops, told', [
    (protocol.E10, [0x08, 0, 0x08, 0], ['cover_open'], ['label_mode_error']),
    (protocol.E10, [0x10, 0, 0, 0], ['ribbon_rw_error'], []),
    (protocol.E10, [0, 0, 0, 0x01], ['label_not_installed'], []),
    (protocol.E10, [0x04, 0, 0x10, 0], ['label_end'], []),
    # Only told: SUPRINT's job does not check it
    (protocol.E10, [0x40, 0, 0, 0], [], ['low_battery']),
    (protocol.E10, [0x20, 0x08, 0, 0], [], []),
    (protocol.E11, [0, 0, 0x08, 0], ['cover_open'], []),
    (protocol.E11, [0, 0, 0, 0x01], ['label_not_installed'], []),
    (protocol.E11, [0x02, 0, 0, 0], ['label_rw_error'], []),
    (protocol.E11, [0x04, 0, 0x10, 0], ['label_end'], []),
    (protocol.E11, [0x08, 0, 0, 0], [], ['label_mode_error']),
    (protocol.E11, [0x30, 0x08, 0, 0], [], []),
    (protocol.E11, [0x40, 0, 0, 0], ['low_battery'], []),
    # The E12 tells a ribbon end after every label; a roll it does not know only told
    (protocol.E12, [0x20, 0, 0x40, 0], [], []),
    (protocol.E12, [0x08, 0, 0, 0], [], ['label_mode_error']),
    (protocol.E12, [0x7e, 0x08, 0x08, 0x01], ['cover_open', 'label_not_installed', 'ribbon_rw_error',
                                              'label_rw_error', 'label_end', 'head_temp_high'],
     ['label_mode_error', 'low_battery'])])
def test_problems_of_the_e_series(family, registers, stops, told):
    assert protocol.problems(protocol.flags(bytes(registers)), family) == (stops, told)


def test_problems_of_the_t50():
    every = protocol.flags(bytes([0x7f, 0x0c, 0x58, 0x81]))
    # KatasymbolEditor on USB in the order of its chain, Katasymbol for Android on Bluetooth
    assert protocol.problems(every, protocol.T50, usb=True) == (
        ['cover_open', 'label_not_installed', 'ribbon_rw_error', 'label_rw_error', 'label_end', 'head_temp_high'],
        ['label_mode_error', 'low_battery', 'ribbon_end'])
    assert protocol.problems(every, protocol.T80) == (
        ['head_temp_high', 'cover_open', 'ribbon_rw_error', 'ribbon_end', 'label_rw_error', 'label_mode_error',
         'label_end'], [])
    unknown = protocol.flags(bytes([0x08, 0, 0, 0]))
    assert protocol.problems(unknown, protocol.T50, usb=True) == ([], ['label_mode_error'])
    assert protocol.problems(unknown, protocol.T50) == (['label_mode_error'], [])
    # No roll stops it on USB; on Bluetooth the app does not look at FSTA high, neither at the busy and printing bits
    assert protocol.problems(protocol.flags(bytes([0x01, 0x04, 0x40, 0x01])), protocol.T50) == ([], [])
    assert protocol.problems(protocol.flags(bytes([0, 0, 0, 0x01])), protocol.T50, usb=True) == (['label_not_installed'], [])


def test_material_of_a_real_e12():
    assert protocol.bt_material(E12_MATERIAL) == {
        'uuid': '1DDFCCDA141080', 'code': '9A959DD2E5975D8B', 'catalog': 25004, 'type': 1, 'across': 12, 'along': 40,
        'gap': 3, 'remaining': 0}
    assert protocol.bt_material(E12_MATERIAL[:46]) is None


def _payload(catalog: int, kind: int, across: int, along: int, gap: int,
             code: bytes = bytes.fromhex('123456789abcdef0')) -> bytes:
    """khromov's material() of scripts/test-t15.ts:91-101, from [10] on."""
    data = bytearray(48)
    data[12:19] = bytes.fromhex('049a3b12c45e80')
    data[19:27] = code
    data[27:33] = struct.pack('<HBBBB', catalog, kind, across, along, gap)
    data[33:37] = bytes([0x10, 0x27, 0, 0])
    data[41:47] = bytes([25, 9, 28, 10, 30, 0])
    return bytes(data)


@pytest.mark.parametrize('data, expected', [
    (_payload(25001, 1, 12, 40, 3), {'catalog': 25001, 'type': 1, 'across': 12, 'along': 40, 'gap': 3}),
    # Continuous tape that tells a gap of 9: 3
    (_payload(15001, 0, 16, 0, 9), {'catalog': 15001, 'type': 0, 'across': 16, 'along': 0, 'gap': 3}),
    (_payload(21930, 129, 12, 30, 2, bytes(8)), {'catalog': 21930, 'type': 129, 'across': 12, 'along': 30, 'gap': 2,
                                                 'code': '0000000000000000'})])
def test_material_of_the_e_series(data, expected):
    found = protocol.bt_material(reply(protocol.RETURN_MAT, data))
    assert found == {'uuid': '049A3B12C45E80', 'code': '123456789ABCDEF0', 'remaining': 10000, **expected}


def test_material_on_usb():
    report = bytearray(64)
    report[0] = 0x40
    report[1:26] = bytes(7) + bytes(8) + struct.pack('<HBBBBI', 5414, 1, 73, 25, 3, 480)
    report[40:56] = b'T0117A2501010001'
    assert protocol.usb_material(bytes(report)) == {
        'uuid': '00000000000000', 'code': '0000000000000000', 'catalog': 5414, 'type': 1, 'across': 73, 'along': 25,
        'gap': 3, 'remaining': 480, 'serial': 'T0117A2501010001'}
    report[50:56] = bytes(6)
    assert protocol.usb_material(bytes(report))['serial'] == 'T0117A2501'
    assert protocol.usb_material(bytes(20)) is None


def test_device_name():
    # The name as long as the length less 18, NUL-padded
    assert protocol.device_name(reply(protocol.RD_DEV_NAME, bytes(12) + b'G15\x00\x00\x00')) == 'G15'
    assert protocol.device_name(reply(protocol.RD_DEV_NAME, bytes(12) + b'E10pro' + bytes(34))) == 'E10pro'
    frame = reply(protocol.RD_DEV_NAME, bytes(12) + b'E10proXYZ')
    assert protocol.device_name(frame[:2] + struct.pack('<H', 18 + 6) + frame[4:]) == 'E10pro'
    assert protocol.device_name(reply(protocol.RD_DEV_NAME, bytes(12))) == ''


@pytest.mark.parametrize('value, dpmm', [(790, 7.9), (700, 7.0), (800, 8.0), (699, 8), (801, 8), (0, 8)])
def test_dots_per_mm(value, dpmm):
    assert protocol.dots_per_mm(reply(protocol.READ_DPI, bytes(12) + struct.pack('<H', value))) == dpmm


def test_dots_per_mm_without_a_value():
    assert protocol.dots_per_mm(reply(protocol.READ_DPI, bytes(12))) == 8


def test_rfid_record():
    # The vendor's record of a roll it does not know ([H] rfid.rs:103-121, docs/PROTOCOL.md:217-239)
    assert protocol.rfid_record() == bytes.fromhex(
        '30 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00'
        '00 00 00 00 00 00 00 00 30 75 01 28 1E 01 03 00'
        'E0 01 00 00 A4 06 B0 04 00 00 00 00 00 00 00 00'
        '00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00'
        '00 00 00 00 00 02 00 00 00 00 00 00 00 00 00 00')


def test_rfid_record_of_other_rolls():
    record = protocol.rfid_record(catalog=5414, kind=12, across=75, along=110, gap=8, remaining=70000,
                                  heat=(2500, 2000), brand=0, tail=2, thresholds=(300, 900), sensor=1, curve=3)
    assert len(record) == 80
    # Digits 5414 as nibbles, then zero
    assert record[:7] == bytes.fromhex('54140000000000')
    assert record[7:24] == bytes(17)
    assert record[24:40] == struct.pack('<HBBBBBBIHH', 5414, 12, 50, 110, 0, 8, 2, 70000, 2500, 2000)
    assert record[40:64] == bytes(24)
    assert record[64:70] == struct.pack('<HHBB', 300, 900, 1, 3)
    assert record[70:] == bytes(10)


def test_data_frames():
    # The stream of the T50 example in one frame, the rest zero
    frames = protocol.data_frames(T50_STREAM)
    assert frames == [bytes.fromhex('7E 5A FC 01 10 02 AA BB 66 31 00 01') + T50_STREAM + bytes(84)]
    # C: checksum 0x1f13
    assert protocol.data_frames(E10_STREAM)[0][:12] == bytes.fromhex('7E 5A FC 01 10 02 AA BB 13 1F 00 01')
    assert protocol.data_frames(b'') == []


def test_data_frames_of_a_long_stream():
    stream = _random(1, 1234)
    frames = protocol.data_frames(stream)
    assert [len(f) for f in frames] == [512] * 3
    assert [f[10:12] for f in frames] == [b'\x00\x03', b'\x01\x03', b'\x02\x03']
    assert b''.join(f[12:] for f in frames) == stream + bytes(266)
    assert all(int.from_bytes(f[8:10], 'little') == sum(f[10:]) & 0xffff for f in frames)
    # SUPRINT's: the rest of the last as the one before had it, in its checksum
    stale = protocol.data_frames(stream, stale=True)
    assert stale[:2] == frames[:2]
    assert stale[2][12:] == stream[1000:] + stream[734:1000]
    assert int.from_bytes(stale[2][8:10], 'little') == sum(stale[2][10:]) & 0xffff
    # The count is one byte
    assert len(protocol.data_frames(bytes(255 * 500))) == 255
    with pytest.raises(ValueError):
        protocol.data_frames(bytes(255 * 500 + 1))


def test_columns():
    # Dot r in bit r % 8 of byte r // 8, black burnt, column 0 first
    img = image(3, 12, lambda x, y: (x, y) in ((0, 0), (0, 9), (1, 7), (2, 11), (2, 3)))
    assert protocol.columns(img) == (bytes([0x01, 0x02, 0x80, 0x00, 0x08, 0x08]), 2)
    # The padding of PIL's rows white, an image of gray thresholded
    black = Image.new('L', (2, 13), 0)
    assert protocol.columns(black) == (bytes([0xff, 0x1f, 0xff, 0x1f]), 2)
    assert protocol.columns(Image.new('L', (1, 8), 200)) == (b'\x00', 1)


def test_checksum_examples():
    # An E12 buffer of 304 columns, the black column at 3583 in a stride
    buffer = bytearray(4096)
    buffer[2:14] = bytes.fromhex('0E 50 30 01 0C 00 08 00 08 00 04 00')
    buffer[3574:3586] = b'\xff' * 12
    assert protocol.checksum(buffer, 304, 12) == 0x01ae
    # Bytes past the columns do not count, one in a stride of the header does
    buffer[3839] = 0xff
    assert protocol.checksum(buffer, 304, 12) == 0x01ae
    assert protocol.checksum(buffer, 320, 12) == 0x01ae + 0xff
    buffer[255] = 0x10
    assert protocol.checksum(buffer, 304, 12) == 0x01ae + 0x10


def test_t50_example():
    # 40 x 30 mm die-cut, density 4, rows 0 to 7 black, the job's only page
    raster = protocol.t50_raster(image(320, 240, lambda x, y: y < 8), 384)
    data, bpc = protocol.columns(raster)
    assert (len(data) // bpc, bpc) == (240, 40)
    buffers = protocol.t50_buffers(data, bpc, 4, protocol.DIE_CUT, True)
    assert [b[:14] for b in buffers] == [bytes.fromhex('E0 01 02 50 65 00 28 00 01 00 01 00 00 00'),
                                         bytes.fromhex('DF 00 00 50 65 00 28 00 01 00 01 00 00 00'),
                                         bytes.fromhex('AC 00 0C 50 26 00 28 00 01 00 01 00 00 00')]
    assert buffers[0][14:334] == b'\xff' * 320
    assert buffers[0][334:] == bytes(4096 - 334)
    assert buffers[1][14:] == buffers[2][14:] == bytes(4082)
    assert unpacked(T50_STREAM) == b''.join(buffers)
    for usb, speed in ((True, 60), (False, 51)):
        streams, told = protocol.t50_streams(data, bpc, 4, protocol.DIE_CUT, True, usb)
        assert buffers_of(streams, protocol.BUFFER) == buffers
        assert told == speed
        assert len(streams) == 1
        assert unpacked(streams[0]) == b''.join(buffers)


def test_t50m_limit(monkeypatch):
    # A stream of a buffer of the T50M may take 40000 bytes
    buffers = protocol.t50_buffers(bytes(48 * 100), 48, 4, protocol.DIE_CUT, True, protocol.T50M_BUFFER)
    monkeypatch.setattr(protocol, 'compress', lambda data: bytes(40000))
    assert protocol.usb_blocks(buffers) == ([bytes(40000)], 20)
    monkeypatch.setattr(protocol, 'compress', lambda data: bytes(40001))
    with pytest.raises(protocol.TooDense):
        protocol.usb_blocks(buffers)


def test_t50m_buffers():
    # 840 columns of 48 bytes, density 6, die-cut, in buffers of 40000 bytes ([K] scripts/test-t5080.ts:241-264)
    data = bytes(range(48)) * 840
    buffers = protocol.t50_buffers(data, 48, 6, protocol.DIE_CUT, True, protocol.T50M_BUFFER)
    assert [len(b) for b in buffers] == [40000, 40000]
    assert buffers[0][2:14] == bytes.fromhex('02 58 40 03 30 00 01 00 01 00 00 00')
    assert buffers[1][2:14] == bytes.fromhex('0c 58 08 00 30 00 01 00 01 00 00 00')
    assert columns_of(buffers) == data
    streams, speed = protocol.usb_blocks(buffers)
    assert speed == 20
    assert [unpacked(s) for s in streams] == buffers


@pytest.mark.parametrize('kind, density, register', [(1, 4, 0x50), (0, 7, 0x1c), (12, 9, 0x24), (13, 15, 0x7c),
                                                     (14, 1, 0x84)])
def test_t50_register(kind, density, register):
    # The material type shifted by 6 and masked to a byte as KatasymbolEditor does it
    assert protocol.t50_buffers(bytes(48), 48, density, kind, False)[0][2:4] == bytes([0x06, register])


@pytest.mark.parametrize('design, turned, density, head, sizes, digest, job_end', T50_GOLDEN,
                         ids=('40x30', '48x104', '48x105', 'dense', 't80'))
def test_t50_golden(design, turned, density, head, sizes, digest, job_end):
    raster = protocol.t50_raster(t50_design(*design), head, turned)
    data, bpc = protocol.columns(raster)
    for last, expected in ((False, digest), (True, job_end)):
        buffers = protocol.t50_buffers(data, bpc, density, protocol.DIE_CUT, last)
        assert (len(data) // bpc, bpc, len(buffers)) == sizes
        assert hashlib.sha256(b''.join(buffers)).hexdigest() == expected


def test_t50_golden_streams():
    raster = protocol.t50_raster(t50_design(384, 832, 2, 16), 384)
    data, bpc = protocol.columns(raster)
    for usb in (True, False):
        streams, speed = protocol.t50_streams(data, bpc, 4, protocol.DIE_CUT, True, usb)
        assert all(len(s) <= 4096 for s in streams)
        assert buffers_of(streams, protocol.BUFFER) == protocol.t50_buffers(data, bpc, 4, protocol.DIE_CUT, True)
        if usb:
            # Their own streams take more than 4000 bytes together: each its own
            assert (len(streams), speed) == (10, 20)
        else:
            assert speed == 6 * (len(unpacked(streams[0])) // 4096) + 3


def _dot(width, height, x, y):
    return image(width, height, lambda i, j: (i, j) == (x, y))


def _where(raster: Image.Image) -> list[tuple[int, int]]:
    """The dots burnt, (dot across the printhead, column)."""
    data, bpc = protocol.columns(raster)
    return [(r, c) for c in range(len(data) // bpc) for r in range(bpc * 8) if data[c * bpc + r // 8] >> r % 8 & 1]


def test_t50_raster_orientation():
    # Across: the design's right edge on dot 0, its top row sent first
    assert _where(protocol.t50_raster(_dot(320, 240, 5, 7), 384)) == [(314, 7)]
    assert _where(protocol.t50_raster(_dot(320, 240, 5, 7), 384, turned=True)) == [(5, 232)]
    # 400 dots on a head of 384: the middle ones
    raster = protocol.t50_raster(_dot(400, 10, 391, 0), 384)
    assert raster.size == (10, 384)
    assert _where(raster) == [(0, 0)]
    assert _where(protocol.t50_raster(_dot(400, 10, 8, 0), 384)) == [(383, 0)]
    assert _where(protocol.t50_raster(_dot(400, 10, 7, 0), 384)) == []


def test_e12_golden():
    for (length, rows, seed, density), digests in E12_GOLDEN:
        data, bpc = protocol.columns(protocol.e12_raster(e12_design(length, rows, seed)))
        assert bpc == 12
        buffers = protocol.e12_buffers(data, density)
        assert tuple(hashlib.sha256(b).hexdigest() for b in buffers) == digests


def test_e12_example():
    # 40 mm die-cut, density 4, design columns 8 to 15 black
    raster = protocol.e12_raster(image(320, 96, lambda x, y: 8 <= x < 16))
    data, bpc = protocol.columns(raster)
    streams, speed = protocol.e12_streams(data, 4)
    buffers = buffers_of(streams, protocol.BUFFER)
    assert len(buffers) == 1
    assert buffers[0][:14] == bytes.fromhex('AE 01 0E 50 30 01 0C 00 08 00 08 00 04 00')
    # Turned: the last printable columns, printed last
    assert [c for c in range(304) if any(buffers[0][14 + c * 12:26 + c * 12])] == list(range(296, 304))
    assert unpacked(E12_STREAM) == buffers[0]
    assert len(streams) == 1
    assert speed == next((s for over, s in protocol.SPEEDS if len(streams[0]) > over), 60)


def test_e12_raster():
    # Turned: dot 95 - y, column W - 1 - x
    assert _where(protocol.e12_raster(_dot(240, 96, 3, 10))) == [(85, 236)]
    # 72 rows centered, 120 rows cropped to their middle 96
    assert _where(protocol.e12_raster(_dot(240, 72, 3, 0))) == [(83, 236)]
    assert _where(protocol.e12_raster(_dot(240, 120, 3, 12))) == [(95, 236)]
    assert _where(protocol.e12_raster(_dot(240, 120, 3, 11))) == []


def test_e12_buffers():
    data = bytes(range(12)) * 700
    buffers = protocol.e12_buffers(data, 20, protocol.CONTINUOUS)
    # 8 columns at each end not sent, 339 a buffer, density at most 15
    assert [b[2:13] for b in buffers] == [bytes([0x02, 0x3c, 0x53, 0x01, 12, 0, 8, 0, 8, 0, 15]),
                                          bytes([0x00, 0x3c, 0x53, 0x01, 12, 0, 8, 0, 8, 0, 15]),
                                          bytes([0x0c, 0x3c, 0x06, 0x00, 12, 0, 8, 0, 8, 0, 15])]
    assert columns_of(buffers) == data[96:-96]
    with pytest.raises(ValueError):
        protocol.e12_buffers(bytes(16 * 12), 4)


def test_e10_example():
    # 30 mm continuous, density 4, columns 0 to 7 black
    raster = protocol.e_raster(image(240, 88, lambda x, y: x < 8))
    data, bpc = protocol.columns(raster)
    assert bpc == 12
    assert data[:12] == bytes.fromhex('F0 FF FF FF FF FF FF FF FF FF FF 0F')
    streams, counts, back = protocol.e10_job([data], 4)
    buffers = buffers_of(streams, protocol.E_BUFFER)
    assert buffers[0][:14] == bytes.fromhex('2C 01 1E 10 F0 00 0C 00 01 00 01 00 00 00')
    assert (counts, back) == ([1], 48)
    assert unpacked(E10_STREAM) == buffers[0]
    assert protocol.head_rate(4) == 110
    assert [protocol.head_rate(d) for d in range(1, 8)] == [80, 90, 100, 110, 120, 130, 140]


@pytest.mark.parametrize('ink, die_cut, gap, start, back', [
    # One column before the first with a dot is the first sent, the rest is pulled back to the cutter
    (30, False, 3, 29, 19),
    (1, False, 3, 0, 48),
    (47, False, 3, 46, 2),
    (48, False, 3, 47, 0),
    (100, False, 3, 47, 0),
    # Die-cut: (6.5 - gap) * 8 columns
    (10, True, 3, 9, 19),
    (10, True, 2, 9, 27),
    (10, True, 8, 0, 0)])
def test_e10_blank_start(ink, die_cut, gap, start, back):
    data = bytes(12 * ink) + b'\xff' * 12 + bytes(12 * 99)
    streams, _, pulled = protocol.e10_job([data, data], 4, die_cut, gap)
    buffers = buffers_of(streams, protocol.E_BUFFER)
    assert pulled == back
    assert buffers[0][12] == start
    assert columns_of(buffers[:1]) == data[start * 12:]
    # Only the first label of a job
    assert buffers[1][12] == 0
    assert columns_of(buffers[1:]) == data


def test_e10_job():
    first = b'\xff' * 12 + bytes(range(256)) * 18 + bytes(12 * 2)
    second = b'\xff' * 12 * 3
    streams, counts, _ = protocol.e10_job([first, second, second], 7, cut=protocol.CUT_LAST)
    buffers = buffers_of(streams, protocol.E_BUFFER)
    assert counts == [2, 1, 1]
    assert [b[2] for b in buffers] == [0x02, 0x04, 0x06, 0x1e]
    assert {b[3] for b in buffers} == {0x1c | 0x10}
    assert [int.from_bytes(b[4:6], 'little') for b in buffers] == [332, 55, 3, 3]
    assert columns_of(buffers) == first + second + second
    # One buffer for the job: past the columns those of the one before stay
    assert buffers[1][14 + 55 * 12:] == buffers[0][14 + 55 * 12:]
    assert buffers[2][14 + 36:] == buffers[1][14 + 36:]
    made = buffers_of(protocol.e10_job([first, second, second], 7, cut=protocol.CUT_EACH)[0], protocol.E_BUFFER)
    assert [b[2] & 0x70 for b in made] == [0x20] * 4


def test_e10_frame_markers(monkeypatch):
    # Over BLE, as the iOS app: a stream with aa bb where a write starts gets a dot more there, once
    made = []

    def marked(data):
        made.append(bytes(data))
        stream = bytearray(600)
        if len(made) == 1:
            stream[0xfa:0xfc] = b'\xaa\x07'
            stream[0x17a:0x17c] = b'\xaa\xc7'
            stream[0x7a:0x7c] = b'\xaa\x01'
        return bytes(stream)

    monkeypatch.setattr(protocol, 'compress', marked)
    data = bytes(12 * 40)
    streams, _, _ = protocol.e10_job([data], 4, ble=True)
    assert len(made) == 2
    assert [i for i in range(4000) if made[0][i] != made[1][i]] == [0xfa, 0x17a]
    assert streams[0] == bytes(600)
    made.clear()
    protocol.e10_job([data], 4)
    assert len(made) == 1


def test_e11_example():
    # 30 mm die-cut, density 4, 2 mm at each end not drawn
    raster = protocol.e_raster(image(208, 88, lambda x, y: x < 8))
    data, bpc = protocol.columns(raster)
    assert len(data) // bpc == 208
    margins = protocol.e11_margins(30, 208, False)
    assert margins == (16, 16)
    buffers = buffers_of(protocol.e11_label(data, 4, True, margins), protocol.E_BUFFER)
    assert buffers[0][:14] == bytes.fromhex('5D 01 0E 53 D0 00 0C 00 10 00 10 00 00 00')
    assert buffers[0][14:110] == bytes.fromhex('F0 FF FF FF FF FF FF FF FF FF FF 0F') * 8
    assert unpacked(E11_STREAM) == buffers[0]


@pytest.mark.parametrize('length, columns, continuous, dpmm, margins', [
    (30, 208, True, 8, (16, 16)),
    (30, 208, True, 7.9, (15, 15)),
    (50, 300, False, 8, (50, 50)),
    (30, 203, False, 8, (18, 19)),
    (30, 236, False, 8, (4, 4)),
    (30, 208, False, 7.9, (14, 15))])
def test_e11_margins(length, columns, continuous, dpmm, margins):
    assert protocol.e11_margins(length, columns, continuous, dpmm) == margins


def test_e11_label():
    data = bytes(range(240)) * 18
    buffers = buffers_of(protocol.e11_label(data, 7, False, (4, 5)), protocol.E_BUFFER)
    assert [b[2:6] for b in buffers] == [bytes([0x02, 0x5f]) + struct.pack('<H', 332),
                                         bytes([0x04, 0x5f]) + struct.pack('<H', 28)]
    assert buffers[0][8:12] == buffers[1][8:12] == bytes([4, 0, 5, 0])
    assert columns_of(buffers) == data
    # Past the columns of the last buffer those of the one before stay, of the label only
    assert buffers[1][14 + 28 * 12:] == buffers[0][14 + 28 * 12:]
    assert buffers_of(protocol.e11_label(data[:36], 7, True, (4, 4)), protocol.E_BUFFER)[0][50:] == bytes(3950)


def test_e_raster():
    # The middle 88 rows centered on 96 dots, neither turned nor mirrored
    assert _where(protocol.e_raster(_dot(100, 88, 3, 0))) == [(4, 3)]
    assert _where(protocol.e_raster(_dot(100, 96, 3, 4))) == [(4, 3)]
    assert _where(protocol.e_raster(_dot(100, 96, 3, 3))) == []
    assert _where(protocol.e_raster(_dot(100, 72, 3, 0))) == [(12, 3)]


def _sized(sizes):
    """A compress() whose stream of buffers is as long as sizes(their first bytes)."""
    return lambda data: bytes(sizes(bytes(data[i] for i in range(0, len(data), 4096))))


def _buffers(*marks):
    return [bytes([mark]) + bytes(4095) for mark in marks]


def test_usb_blocks(monkeypatch):
    # 20 bytes for each the first byte of a buffer tells, together 100 less
    monkeypatch.setattr(protocol, 'compress', _sized(lambda marks: sum(marks) * 20 - 100 * (len(marks) > 1)))
    assert protocol.usb_blocks(_buffers(50, 50, 50)) == ([bytes(2900)], 60)
    assert protocol.usb_blocks(_buffers(65, 65, 70)) == ([bytes(3900)], 60)
    # Their own streams take more than 4000 bytes: each its own, though they fit together
    assert protocol.usb_blocks(_buffers(67, 68, 67)) == ([bytes(1340), bytes(1360), bytes(1340)], 20)
    assert protocol.usb_blocks(_buffers(200)) == ([bytes(4000)], 60)
    monkeypatch.setattr(protocol, 'compress', _sized(lambda marks: sum(marks) * 20 + 200 * (len(marks) > 1)))
    # Together more than 4096
    assert protocol.usb_blocks(_buffers(65, 65, 65)) == ([bytes(1300)] * 3, 20)
    with pytest.raises(protocol.TooDense):
        protocol.usb_blocks(_buffers(50, 205))


def test_bt_blocks(monkeypatch):
    # Each buffer 300 bytes, together their sum
    monkeypatch.setattr(protocol, 'compress', _sized(lambda marks: sum(marks) * 100))
    streams, speed = protocol.bt_blocks(_buffers(*[3] * 10))
    assert ([len(s) for s in streams], speed) == ([2400, 600], 51)
    streams, speed = protocol.bt_blocks(_buffers(*[3] * 5))
    assert ([len(s) for s in streams], speed) == ([1500], 51)
    streams, speed = protocol.bt_blocks(_buffers(10, 10, 10, 10, 10, 10, 10))
    assert ([len(s) for s in streams], speed) == ([4000, 3000], 27)
    # Alike buffers take hardly more together than one: as many as fit, 8 at most
    monkeypatch.setattr(protocol, 'compress', _sized(lambda marks: max(marks) * 100 + 50 * len(marks)))
    streams, speed = protocol.bt_blocks(_buffers(*[30] * 9))
    assert ([len(s) for s in streams], speed) == ([3400, 3050], 51)
    streams, speed = protocol.bt_blocks(_buffers(*[39] * 9))
    assert ([len(s) for s in streams], speed) == ([4050] * 3, 21)
    # Together more than alone: dropped one after the other
    monkeypatch.setattr(protocol, 'compress', _sized(lambda marks: sum(marks) * 100 + 1000 * (len(marks) > 1)))
    streams, speed = protocol.bt_blocks(_buffers(*[12] * 3))
    assert ([len(s) for s in streams], speed) == ([3400, 1200], 15)
    with pytest.raises(protocol.TooDense):
        protocol.bt_blocks(_buffers(10, 50))


def test_e12_blocks(monkeypatch):
    monkeypatch.setattr(protocol, 'compress', _sized(lambda marks: sum(marks) * 100))
    # Up to 4 buffers a stream, speed by its bytes a buffer
    assert protocol.e12_blocks(_buffers(6, 6, 6)) == ([bytes(1800)], 55)
    assert protocol.e12_blocks(_buffers(5)) == ([bytes(500)], 60)
    assert protocol.e12_blocks(_buffers(16)) == ([bytes(1600)], 40)
    assert protocol.e12_blocks(_buffers(20, 1)) == ([bytes(2100)], 45)
    assert protocol.e12_blocks(_buffers(31)) == ([bytes(3100)], 10)
    assert protocol.e12_blocks(_buffers(28)) == ([bytes(2800)], 20)
    assert protocol.e12_blocks(_buffers(29)) == ([bytes(2900)], 15)
    assert protocol.e12_blocks(_buffers(5, 5, 5, 5, 5)) == ([bytes(2000), bytes(500)], 20)
    assert protocol.e12_blocks(_buffers(20, 20, 5)) == ([bytes(4000), bytes(500)], 20)


def test_dense_pages(monkeypatch):
    # A buffer whose stream takes more than 4096 bytes: half as many columns a buffer, and again
    monkeypatch.setattr(protocol, 'compress', lambda data: bytes(2 * sum(1 for b in data if b) + 13))
    data = b'\xff' * 48 * 200
    made = built(monkeypatch, 't50_buffers')
    streams, speed = protocol.t50_streams(data, 48, 4, protocol.DIE_CUT, True, True)
    buffers = made[-1]
    assert [int.from_bytes(b[4:6], 'little') for b in buffers] == [42] * 4 + [32]
    assert [b[2] for b in buffers] == [0x02, 0, 0, 0, 0x0c]
    assert columns_of(buffers) == data
    assert all(len(s) <= 4096 for s in streams)
    assert speed == 20
    made = built(monkeypatch, 'e12_buffers')
    protocol.e12_streams(b'\xff' * 12 * 400, 4)
    assert [int.from_bytes(b[4:6], 'little') for b in made[-1]] == [85, 85, 85, 85, 44]
    monkeypatch.setattr(protocol, 'compress', lambda data: bytes(5000))
    with pytest.raises(protocol.TooDense):
        protocol.t50_streams(bytes(48 * 3), 48, 4, protocol.DIE_CUT, True, False)


def test_dense_pages_compressed():
    # Noise, which no buffer of the vendor's layout holds in 4096 bytes compressed
    data = _random(7, 48 * 300)
    assert len(compress(protocol.t50_buffers(data, 48, 4, 1, True)[0])) > 4096
    for usb in (True, False):
        streams, _ = protocol.t50_streams(data, 48, 4, protocol.DIE_CUT, True, usb)
        assert all(len(s) <= 4096 for s in streams)
        buffers = buffers_of(streams, protocol.BUFFER)
        assert columns_of(buffers) == data
        assert [b[2] for b in buffers] == [0x02] + [0] * (len(buffers) - 2) + [0x0c]
    data = _random(10, 12 * 360)
    streams, speed = protocol.e12_streams(data, 4)
    assert all(len(s) <= 4096 for s in streams)
    assert columns_of(buffers_of(streams, protocol.BUFFER)) == data[96:-96]
    assert speed == 20


def test_compress_header():
    stream = compress(bytes(range(256)) * 20)
    assert stream[0] == PROPERTIES == 0x5d
    assert struct.unpack('<IQ', stream[1:13]) == (DICTIONARY, 5120) == (8192, 5120)
    # The first byte of the range coder is always 0
    assert stream[13] == 0


def test_compress_literals():
    # Three literals as the LZMA SDK codes them
    assert compress(b'ABC') == bytes.fromhex('5D 00 20 00 00 03 00 00 00 00 00 00 00 00 20 90 84 71 7F 4E A0')


def _dither(width: int, height: int) -> bytes:
    gray = Image.linear_gradient('L').resize((width, height))
    return protocol.columns(gray.convert('1'))[0]


@pytest.mark.parametrize('data', [
    b'', b'\x00', bytes(4096), bytes(4000), b'\xff' * 4096, b'\xff' * 4096 * 3,
    _random(1, 4096), _random(2, 4096 * 8), _random(3, 4096, lambda rng: rng.getrandbits(8) & rng.getrandbits(8)),
    _random(4, 40000, lambda rng: rng.choice((0, 0, 0, 0, 1, 0x80, 0xff))),
    _dither(384, 400), _dither(96, 1000),
    (bytes(range(48)) + bytes(48)) * 100, bytes(12) * 300 + b'\x01' + bytes(12) * 300], ids=lambda data: str(len(data)))
def test_compress_round_trip(data):
    stream = compress(data)
    assert unpacked(stream) == data
    # A data frame pads the stream with zeros
    decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    assert decompressor.decompress(stream + bytes(300)) == data
    assert decompressor.unused_data == bytes(300)


def test_compress_label_buffers():
    # A page of each family, several buffers in one stream
    raster = protocol.t50_raster(t50_design(384, 840, 3, 16), 384)
    data, bpc = protocol.columns(raster)
    buffers = protocol.t50_buffers(data, bpc, 6, 1, True)
    for n in (1, 3, 8):
        whole = b''.join(buffers[:n])
        stream = compress(whole)
        assert unpacked(stream) == whole
        assert len(stream) < len(whole) / 3


def test_compress_ratio():
    # A sparse label within a few percent of liblzma's optimum, a greedy matcher takes some 13 % more
    raster = protocol.t50_raster(t50_design(320, 240, 1, 16), 384)
    buffers = protocol.t50_buffers(*protocol.columns(raster), 4, 1, True)
    best = [lzma.compress(b, format=lzma.FORMAT_ALONE, filters=[
        {'id': lzma.FILTER_LZMA1, 'preset': 9, 'dict_size': DICTIONARY, 'lc': 3, 'lp': 0, 'pb': 2}]) for b in buffers]
    assert sum(len(compress(b)) for b in buffers) < 1.06 * sum(map(len, best))


def test_compress_without_end_marker():
    data = _random(6, 5000, lambda rng: rng.getrandbits(8) & 0x11)
    stream = compress(data)
    # Of an unknown size the decoder takes data up to an end marker: there is none
    unknown = stream[:5] + b'\xff' * 8 + stream[13:]
    with pytest.raises(lzma.LZMAError, match='end-of-stream marker'):
        lzma.decompress(unknown, format=lzma.FORMAT_ALONE)
    # Python's own stream of an unknown size ends with one
    marked = lzma.compress(data, format=lzma.FORMAT_ALONE)
    assert marked[5:13] == b'\xff' * 8
    assert lzma.decompress(marked, format=lzma.FORMAT_ALONE) == data


def test_compress_matches():
    # White, repeated columns: matches, a stream of literals only takes 156 bytes
    assert len(compress(bytes(4096))) < 50
    assert len(compress((bytes(range(48)) + bytes(48)) * 80)) < 200
    # Dense data grows a little
    assert len(compress(_random(8, 4096))) > 4096


def test_compress_dictionary():
    # 8192 bytes back is the farthest a match reaches
    noise = _random(9, 8193)
    near = compress(noise[:8192] + noise[:600])
    far = compress(noise + noise[:600])
    assert len(far) - len(near) > 500
    assert unpacked(near) == noise[:8192] + noise[:600]
    assert unpacked(far) == noise + noise[:600]


@pytest.mark.parametrize('name, family, model', [
    ('T0117A2410211517', protocol.T50, 'T50M Pro'),
    ('t0148b2507018663', protocol.T50, 'T50M Pro'),
    ('T0112A2501010001', protocol.T50, 'T50M Pro'),
    ('T0046A2501010001', protocol.T50, 'T50 Pro'),
    ('T0021B2501010001', protocol.T50, 'T50M Plus'),
    ('T0021A2501010001', protocol.T50, 'T50M'),
    ('T0111A2501010001', protocol.T80, 'T80M'),
    ('T0193A2501010001', protocol.T80, 'T80 Max'),
    ('T0179G2501010001', protocol.E10, 'E10'),
    ('T0131F251217E291', protocol.E10, 'E10'),
    ('T0006A2501010001', protocol.E10, 'T11'),
    ('T0236A2501010001', protocol.E10, 'T10'),
    ('T0182A2507162197', protocol.E11, 'E11'),
    ('T0226A2501010001', protocol.E11, 'E11'),
    ('T0195A2501010001', protocol.E12, 'E12'),
    ('T0231A2501010001', protocol.E12, 'E12'),
    # Answers to RD_DEV_NAME on classic Bluetooth
    ('E10pro', protocol.E10, 'E10pro'),
    ('t10', protocol.E10, 't10'),
    ('T1', protocol.E10, 'T1'),
    ('E11', protocol.E11, 'E11'),
    ('G15', protocol.E12, 'G15'),
    ('E12', protocol.E12, 'E12')])
def test_bluetooth_model(name, family, model):
    assert protocol.bluetooth_model(name) == (family, model)
    assert protocol.refused(name) is None


@pytest.mark.parametrize('name', ['T0053A2501010001', 'Q30', 'G15A', 'T15', 'T0099', 'D110'])
def test_bluetooth_model_unknown(name):
    assert protocol.bluetooth_model(name) is None


@pytest.mark.parametrize('name, model', [('T0053A2501010001', 'E16'), ('t0123b2501010001', 'E16'),
                                         ('T0047A2501010001', 'T16'), ('T0069A2501010001', 'A16'), ('E16', 'E16'),
                                         ('a16pro', 'A16')])
def test_refused(name, model):
    assert protocol.refused(name) == model


def test_bluetooth_names_unique():
    prefixes = [prefix for _, _, listed in protocol.BLUETOOTH_NAMES for prefix in listed]
    prefixes += [prefix for _, listed in protocol.REFUSED for prefix in listed]
    assert len(prefixes) == len(set(prefixes))
    # None the start of another, which would take it
    assert not [(a, b) for a in prefixes for b in prefixes if a != b and b.startswith(a)]


def test_usb_models():
    assert protocol.VENDOR == 0x1820
    assert protocol.USB_MODELS[protocol.T50M] == (protocol.T50, 'T50M')
    assert protocol.USB_MODELS[0x2076] == (protocol.T50, 'T50M Pro')
    assert protocol.USB_MODELS[0x207f] == (protocol.T50, 'T50M Pro')
    assert {pid for pid, (family, _) in protocol.USB_MODELS.items() if family == protocol.T80} == {
        0x2075, 0x2078, 0x2079, 0x207a, 0x207e}
    # 300 dpi, left out
    assert 0x207b not in protocol.USB_MODELS and 0x207c not in protocol.USB_MODELS
    assert protocol.HEADS[protocol.T80] == 576


def test_catalogs():
    ids = [i for listed in protocol.E_LABELS.values() for i in listed]
    assert len(ids) == len(set(ids)) == 58
    assert next(size for size, listed in protocol.E_LABELS.items() if 25004 in listed) == (12, 40, 3)
    assert next(size for size, listed in protocol.E_LABELS.items() if 25001 in listed) == (15, 0, 0)
    assert all(gap == 3 for (_, along, gap) in protocol.E_LABELS if along)
    kinds = {kind for listed in protocol.T50_ROLLS.values() for kind, _ in listed}
    # Black marks of three kinds besides
    assert kinds == {protocol.CONTINUOUS, protocol.DIE_CUT, 12, 13, 14}
    assert [size for size, listed in protocol.T50_ROLLS.items() if (protocol.CONTINUOUS, 0) in listed] == [(50, 0)]
    assert set(protocol.ROUND) <= set(protocol.T50_ROLLS)
    assert 5414 in protocol.TURNED and 5349 in protocol.TURNED and 5361 not in protocol.TURNED


def test_each_position_is_looked_for_a_match_once(monkeypatch):
    # The match after one the lazy check looked at is taken from it
    looked = []
    longest = encoder._Chains.longest
    monkeypatch.setattr(encoder._Chains, 'longest', lambda self, pos: looked.append(pos) or longest(self, pos))
    data, bpc = protocol.columns(protocol.t50_raster(t50_design(320, 240, 1, 16), 384))
    stream = compress(b''.join(protocol.t50_buffers(data, bpc, 4, 1, True)))
    assert looked and len(looked) == len(set(looked))
    assert lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(stream) == b''.join(protocol.t50_buffers(data, bpc, 4, 1, True))


def test_buffers_joined_are_compressed_once(monkeypatch):
    # A chunk that shrank tries the next larger one again: it is not compressed anew
    made = []

    def fake(data):
        made.append(data)
        return bytes(100 if len(data) <= protocol.BUFFER else 5000)
    monkeypatch.setattr(protocol, 'compress', fake)
    buffers = [bytes([i]) * protocol.BUFFER for i in range(3)]
    assert [n for _, n in protocol._chunks(buffers, 8)] == [1, 1, 1]
    assert len(made) == len(set(made))



def _marking(marked):
    """A compress() whose stream has AA BB 6 bytes into the first frame's second write for a buffer over 100 columns."""
    def fake(data):
        hit = data[0x7a] in marked and int.from_bytes(data[4:6], 'little') > 100
        return bytes(0x7a) + (b'\xaa\xbb' if hit else bytes(2)) + bytes(8)
    return fake


@pytest.mark.parametrize('dots, marked', [(0x00, (0x00, 0x01)), (0xff, (0xff,))])
def test_a_frame_marker_is_kept_out_of_a_write_by_one_dot(monkeypatch, dots, marked):
    packed, fake = [], _marking(marked)
    monkeypatch.setattr(protocol, 'compress', lambda data: packed.append(bytes(data)) or fake(data))
    # Column 9 holds byte 0x7a of the buffer; ink at column 0, nothing is skipped
    long = bytearray(b'\xff' * 12 + bytes(12 * 199))
    long[9 * 12] = dots
    streams, _, _ = protocol.e10_job([bytes(long), b'\xff' * 36], 4, ble=True)
    # The last packed of each label's buffer is the one sent
    buffers = packed[-2:]
    # Another dot tried where the first did not do it, one dot off in all
    assert streams[0][0x7a:0x7c] == bytes(2) and bin(buffers[0][0x7a] ^ dots).count('1') == 1
    # The buffer the next label leaves its stale tail of is not changed
    assert buffers[1][0x7a] == dots


def test_buffers_that_fit_together_are_compressed_together_only(monkeypatch):
    made, compress = [], protocol.compress
    monkeypatch.setattr(protocol, 'compress', lambda data: made.append(len(data)) or compress(data))
    data, bpc = protocol.columns(protocol.t50_raster(t50_design(320, 240, 1, 16), 384))
    buffers = protocol.t50_buffers(data, bpc, 4, 1, True)
    streams, speed = protocol.bt_blocks(buffers)
    assert (len(buffers), len(streams), speed) == (3, 1, 51) and made == [3 * protocol.BUFFER]


def test_a_roll_without_a_tag_stops_no_job_by_the_tag_it_cannot_read():
    assert protocol.problems({'label_rw_error'}, protocol.T50, True)[0] == ['label_rw_error']
    assert protocol.problems({'label_rw_error'}, protocol.T50, True, tagless=True)[0] == []
    # Unless none is in it
    assert 'label_rw_error' in protocol.problems({'label_rw_error', 'label_not_installed'}, protocol.T50, True, True)[0]


def test_a_black_mark_roll_is_told_in_the_page_register_as_katasymbol_editor_tells_it():
    # Its type 12 masked to a byte there: material 0 ([K] t5080.ts:84-92, 152)
    buffers = protocol.t50_buffers(bytes(48 * 10), 48, 4, 12, True)
    assert buffers[0][3] == (12 << 6 | 4 << 2) & 0xff == 0x10
