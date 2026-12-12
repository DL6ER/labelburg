"""Phomemo's label printers: their jobs byte for byte as the sources send
them (the short names of protocol.py, e.g. [PT] for vivier/phomemo-tools),
their answers, how they are found and reached, and printing and status
through the label designer against a fake printer."""
import errno
import fcntl
import json
import os
import socket
import struct
import termios
import time

import pytest
from PIL import Image, ImageOps

from app.labeldesigner import refusals, tape
from app.labeldesigner.label_names import label_size_problem
from app.labeldesigner.drivers import backends, devices, phomemo, transports
from app.labeldesigner.drivers.phomemo import protocol
from app.labeldesigner.label import LabelOrientation
from tests.helpers import make_client, outcome
from tests.printing.test_usb_backends import Device, _stuck, pyusb  # noqa: F401

MAC = '00:00:5E:00:53:01'
DEVICE = f'bt://{MAC}'
TEXT = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'OK', 'size': '40'}])


class _Label:
    label_content = None
    label_orientation = LabelOrientation.STANDARD

    def __init__(self, image):
        self.image = image

    def generate(self):
        return self.image.copy()


def _marked(size):
    """A white image with black dots that tell its sides and ends apart."""
    image = Image.new('L', size, 255)
    for x, y in ((0, 0), (5, 1), (size[0] - 1, size[1] - 1), (size[0] // 2, 3)):
        image.putpixel((x, y), 0)
    return image


def _vivier(page):
    # A CUPS page as [PT] rastertopm110.py:110-113 and rastertopd30.py:90-93 make it
    return ImageOps.invert(page).convert('1')


def test_m110_job_is_that_of_the_cups_filter():
    # [PT] rastertopm110.py:64-100 and 117-121 for a page as wide as the
    # printhead, 48 bytes ([PY] printers.json:163)
    inner = _marked((304, 240))
    page = Image.new('L', (384, 240), 255)
    page.paste(inner, (40, 0))
    image = _vivier(page)
    expected = (b'\x1b\x4e\x0d' + bytes([5]) + b'\x1b\x4e\x04' + bytes([10]) + b'\x1f\x11' + bytes([10])
                + b'\x1dv0' + bytes([0]) + (48).to_bytes(2, 'little') + (240).to_bytes(2, 'little') + image.tobytes()
                + b'\x1f\xf0\x05\x00' + b'\x1f\xf0\x03\x00')
    size = phomemo._BY_ID['phomemo40x30']
    _, rows = phomemo.label_rows(_Label(inner), size, phomemo.M110)
    assert phomemo.label_job(rows, phomemo.M110, size) == expected
    # Continuous paper, media type 11 ([PT] cups/drv/phomemo-m110.drv:72)
    endless = phomemo.label_job(rows, phomemo.M110, phomemo._BY_ID['phomemo50'])
    assert endless[:11] == expected[:10] + bytes([11]) and endless[11:] == expected[11:]


def test_m110_family_places_labels_in_the_middle_of_the_printhead():
    # 1 mm blank on both sides of the label ([PT] cups/drv/phomemo-m110.drv:39); on the M220 136 dots from the
    # left, as Phomemo's Windows driver sends a 40 mm label ([LB] rastertopm220.py:20-25)
    size = phomemo._BY_ID['phomemo40x30']
    assert size.dots_printable == (304, 240)
    image = Image.new('L', (304, 240), 255)
    image.putpixel((0, 0), 0)
    for model, width, left in ((phomemo.M110, 48, 40), (phomemo.M220, 72, 136), (phomemo.M421, 40, 8)):
        _, rows = phomemo.label_rows(_Label(image), size, model)
        assert (len(rows), len(rows[0])) == (240, width)
        assert int.from_bytes(rows[0]).bit_length() == width * 8 - left


def test_m02_job_is_that_of_the_app():
    # [PT] README.md:424-460, images of at most 255 rows (line 447,
    # rastertopm02_t02.py:113-118); 48 bytes a row (line 464)
    page = _marked((384, 300))
    image = _vivier(page)
    blocks = [image.crop((0, 0, 384, 255)), image.crop((0, 255, 384, 300))]
    expected = (bytes.fromhex('1b40 1b6101 1f110204')
                + b''.join(b'\x1dv0\x00' + struct.pack('<HH', 48, block.height) + block.tobytes() for block in blocks)
                + bytes.fromhex('1b6402 1b6402 1f1108 1f110e 1f1107 1f1109'))
    size = phomemo._BY_ID['phomemo-m02']
    _, rows = phomemo.label_rows(_Label(page), size, phomemo.M02)
    assert phomemo.label_job(rows, phomemo.M02, size) == expected
    # One image up to 255 rows, as [KN] lib/phomemo.dart:140-143, 194-200 and 231-240
    _, rows = phomemo.label_rows(_Label(page.crop((0, 0, 384, 200))), size, phomemo.T02)
    header = bytes([0x1b, 0x40, 0x1b, 0x61, 1, 0x1f, 0x11, 0x02, 0x04])
    footer = bytes([0x1b, 0x64, 0x02, 0x1b, 0x64, 0x02, 0x1f, 0x11, 0x08, 0x1f, 0x11, 0x0e, 0x1f, 0x11, 0x07, 0x1f, 0x11, 0x09])
    marker = bytes([0x1d, 0x76, 0x30, 0, 48, 0, 200, 0])
    assert phomemo.label_job(rows, phomemo.T02, size) == header + marker + image.crop((0, 0, 384, 200)).tobytes() + footer


def test_m02_pro_prints_300_dpi():
    # [PT] cups/drv/phomemo-m02pro.drv:38, 48 mm of its 50 mm paper
    size = phomemo._BY_ID['phomemo-m02pro']
    assert phomemo.DRIVER.label_dpi(size) == (300, 300) and size.dots_printable == (567, 0)
    _, rows = phomemo.label_rows(_Label(Image.new('L', (567, 10), 255)), size, phomemo.M02PRO)
    assert len(rows[0]) == 71
    assert phomemo.DRIVER.label_dpi(phomemo._BY_ID['phomemo-m02']) == (203, 203)


def test_d30_job_is_that_of_the_scripts():
    # A 12 x 40 mm label drawn lying, turned as [PT] rastertopd30.py:94 turns
    # it; sent as [PD] print_text.py:72-87 sends it
    page = _marked((320, 96))
    expected = bytes.fromhex('1f1124001b401d7630000c004001') + _vivier(page).transpose(Image.ROTATE_90).tobytes()
    size = phomemo._BY_ID['phomemo-d12x40']
    img, rows = phomemo.label_rows(_Label(page), size, phomemo.D30)
    assert img.size == (96, 320)
    assert phomemo.label_job(rows, phomemo.D30, size) == phomemo.label_job(rows, phomemo.D35, size) == expected


def _yaddran(page):
    # The dots of a label drawn lying as [TP] Q30/index.js:34-69 packs them
    dots = [1 if value < 128 else 0 for value in page.tobytes()]
    data, b, c = [], 0, 0
    for x in range(page.width):
        for y in range(page.height - 1, -1, -1):
            b, c = b << 1 | dots[x + y * page.width], c + 1
            if c == 8:
                data.append(b)
                b, c = 0, 0
    return bytes(data)


def test_q30_job_is_that_of_the_web_page():
    # [TP] Q30/ble.js:213-235: ESC @, then the image 12 bytes wide
    page = _marked((400, 96))
    data = _yaddran(page)
    expected = bytes([27, 64]) + bytes([29, 118, 48, 0, 12, 0, len(data) // 12 % 256, len(data) // 12 // 256]) + data
    size = phomemo._BY_ID['phomemo-d12x50']
    _, rows = phomemo.label_rows(_Label(page), size, phomemo.Q30)
    assert phomemo.label_job(rows, phomemo.Q30, size) == expected


def test_labels_drawn_standing_are_not_turned():
    size = phomemo._BY_ID['phomemo-d12x40']
    page = _marked((96, 320))
    img, rows = phomemo.label_rows(_Label(page), size, phomemo.D30)
    assert img.size == (96, 320) and b''.join(rows) == _vivier(page).tobytes()


@pytest.mark.parametrize('data, found, rest', [
    # What an M02 told after a job ([PT] README.md:468-475): the battery, the
    # timer, the firmware and the start of its serial number, left out
    (bytes.fromhex('1a045a 1a090c 1a0701 0000 1a08 513030314530'), [(0x04, 0x5a), (0x09, 0x0c)], b''),
    (bytes.fromhex('1a0688 1a0599 1a0f0c'), [(0x06, 0x88), (0x05, 0x99), (0x0f, 0x0c)], b''),
    # One not complete yet, also after other notifications ([TP] Q30/ble.js:81-85)
    (bytes.fromhex('0101 1a06'), [], b'\x1a\x06'),
])
def test_answers(data, found, rest):
    assert protocol.replies(data) == (found, rest)


def test_what_the_answers_mean():
    # [TP] Q30/ble.js:93-107 and 118-121
    assert protocol.errors({protocol.PAPER: 0x88, protocol.COVER: 0x98}) == ['The printer has no labels', 'The cover of the printer is open']
    assert protocol.errors({protocol.PAPER: 0x89, protocol.COVER: 0x99, protocol.BATTERY: 0xa4}) == []
    assert protocol.problem(protocol.RESULT, 0xb8) == 'The printer reports a print error'
    assert [protocol.battery(value) for value in (0x5a, 0xa1, 0xa2, 0xa3, 0xa4, 0xff)] == [
        (90, False), (10, True), (5, True), (3, True), (0, True), None]


def test_status_queries():
    # [TP] Q30/ble.js:177-187, [PT] README.md:449-460
    assert (protocol.ASK_BATTERY, protocol.ASK_PAPER, protocol.ASK_COVER) == (b'\x1f\x11\x08', b'\x1f\x11\x11', b'\x1f\x11\x12')


@pytest.mark.parametrize('name, model', [
    ('Mr.in_M02', 'Phomemo/M02'), ('M02', 'Phomemo/M02'), ('M02 Pro', 'Phomemo/M02Pro'), ('M02PRO', 'Phomemo/M02Pro'),
    ('T02', 'Phomemo/T02'), ('M110', 'Phomemo/M110'), ('M120', 'Phomemo/M120'), ('M220', 'Phomemo/M220'),
    ('D30', 'Phomemo/D30'), ('D35', 'Phomemo/D35'), ('Q30', 'Phomemo/Q30'), ('Q30S', 'Phomemo/Q30'),
    # A serial number tells no model ([PT] issue 37), also one that starts
    # like a model, nor do other devices
    ('Q199E5797220037', None), ('Q306E1234567890', None), ('M02S', None), ('B1-H123', None), ('', None),
    ('D30-Speaker', None), ('D30 Smartwatch', None), ('Q30 Pro earbuds', None), ('M220 Silent', None),
    # Their roll sits right, unlike that of an M110 ([PY] printers.json:182)
    ('M110S', None), ('M110R', None),
])
def test_printers_on_bluetooth_by_their_names(name, model):
    found = phomemo.DRIVER.found_on_bluetooth({'address': MAC, 'name': name, 'le': True, 'services': []})
    assert found == ((DEVICE, model) if model else None)
    # Found on Bluetooth LE only
    assert phomemo.DRIVER.found_on_bluetooth({'address': MAC, 'name': name, 'le': False, 'classic': True, 'services': []}) is None


def test_printers_on_usb_by_their_ids(tmp_path, monkeypatch):
    # [PT] cups/backend/phomemo.py:81-84
    from app.labeldesigner import drivers
    assert drivers.resolve('usb://0x0493:0xb002', 'Unknown') == (phomemo.DRIVER, 'Phomemo/M02')
    assert drivers.resolve('usb://0x0493:0x8760/A02014090305', 'QL-800') == (phomemo.DRIVER, 'Phomemo/M110')
    # Through usblp by what the kernel tells of it
    folder = tmp_path / '3-3.7.2'
    (folder / '3-3.7.2:1.2').mkdir(parents=True)
    (folder / 'idVendor').write_text('0493\n')
    (folder / 'idProduct').write_text('b002\n')
    (tmp_path / 'lp0').symlink_to(folder / '3-3.7.2:1.2')
    monkeypatch.setattr(devices, 'USB_DESCRIPTOR', f'{tmp_path}/{{name}}/../{{field}}')
    assert drivers.resolve('file:///dev/usb/lp0', 'Unknown') == (phomemo.DRIVER, 'Phomemo/M02')
    # The IDs tell the family only: a Phomemo model configured stays
    assert drivers.resolve('usb://0x0493:0x8760', 'Phomemo/M220') == (phomemo.DRIVER, 'Phomemo/M220')
    assert drivers.resolve('file:///dev/usb/lp0', 'Phomemo/M02Pro') == (phomemo.DRIVER, 'Phomemo/M02Pro')
    # The IDs others share stay the configured model ([PT] issues 37 and 53)
    assert drivers.resolve('usb://0x0483:0x5740', 'Phomemo/M220') == (phomemo.DRIVER, 'Phomemo/M220')
    assert devices.usb_ids('file:///dev/usb/lp1') is None and devices.usb_ids('tcp://192.0.2.1') is None


def test_usb_ids_keep_a_model_of_their_family_only():
    # The models of a family print the same jobs, another model would get the wrong ones
    from app.labeldesigner import drivers
    assert drivers.resolve('usb://0x0493:0x8760', 'Phomemo/M421') == (phomemo.DRIVER, 'Phomemo/M421')
    assert drivers.resolve('usb://0x0493:0xb002', 'Phomemo/T02') == (phomemo.DRIVER, 'Phomemo/T02')
    assert drivers.resolve('usb://0x0493:0x8760', 'Phomemo/M02') == (phomemo.DRIVER, 'Phomemo/M110')
    assert drivers.resolve('usb://0x0493:0xb002', 'Phomemo/D30') == (phomemo.DRIVER, 'Phomemo/M02')


def test_serial_port_on_usb_is_reached_as_one():
    # The M02, M02 Pro and T02 that are a serial port only ([PT] issues 41, 44 and 52)
    assert all(backends._serial_listed((0x4c4a, 0x4155), interface) for interface in (False, True))
    assert not backends._serial_listed((0x0493, 0xb002), False)


@pytest.fixture
def links(monkeypatch):
    opened = []
    monkeypatch.setattr(transports, 'kept_le', lambda device, write, notify, **kw: opened.append(('le', device, write, notify)) or Fake())
    monkeypatch.setattr(transports, 'kept_rfcomm', lambda device, channel: opened.append(('rfcomm', device, channel)) or Fake())
    monkeypatch.setattr(transports, 'release', lambda device, s: opened.append(('released', device)))
    monkeypatch.setattr(transports, 'SerialLink', _opening(lambda device: opened.append(('serial', device)) or Fake()))
    monkeypatch.setattr(transports, 'UsbLink', lambda device: opened.append(('usb', device)) or Fake())
    monkeypatch.setattr(backends, 'serial_tty', lambda device: None)
    return opened


@pytest.mark.parametrize('model, device, link', [
    # ff02 written, ff03 notifies ([PY] constants.js:113-115, [OD] index.js:250-254)
    ('Phomemo/D30', DEVICE, ('le', DEVICE, b'\x02\xff', b'\x03\xff')),
    ('Phomemo/M110', DEVICE, ('le', DEVICE, b'\x02\xff', b'\x03\xff')),
    ('Phomemo/Q30', DEVICE + '/1', ('le', DEVICE + '/1', b'\x02\xff', b'\x03\xff')),
    # The M02 family too ([PY] printers.json:39-102, README.md:54-57)
    ('Phomemo/M02', DEVICE, ('le', DEVICE, b'\x02\xff', b'\x03\xff')),
    ('Phomemo/T02', DEVICE, ('le', DEVICE, b'\x02\xff', b'\x03\xff')),
    # Channel 1 ([PT] cups/backend/phomemo.py:145, [PD] README.md:22-25)
    ('Phomemo/D30', DEVICE + '/1', ('rfcomm', DEVICE + '/1', 1)),
    ('Phomemo/M02', DEVICE + '/1', ('rfcomm', DEVICE + '/1', 1)),
    ('Phomemo/M421', DEVICE, ('rfcomm', DEVICE, 1)),
])
def test_each_model_is_reached_as_the_sources_reach_it(links, model, device, link):
    # The connection kept, see transports.KEEP_UNUSED
    with protocol.connect(device, phomemo.over_le(device, model)):
        pass
    assert links == [link, ('released', device)]


@pytest.mark.parametrize('device, link', [
    ('serial:///dev/ttyACM0', ('serial', 'serial:///dev/ttyACM0')),
    ('file:///dev/usb/lp0', ('usb', 'file:///dev/usb/lp0')),
    ('usb://0x0493:0x8760', ('usb', 'usb://0x0493:0x8760')),
])
def test_printer_on_usb_or_a_serial_port_is_reached_as_it_is(links, device, link):
    with protocol.connect(device):
        pass
    assert links == [link]


def test_serial_port_on_usb_is_reached_through_the_kernels_tty(links, monkeypatch):
    # Not taken from the kernel's driver, as transports.usb_link() reaches it
    monkeypatch.setattr(backends, 'serial_tty', lambda device: '/dev/ttyACM0')
    with protocol.connect('usb://0x4c4a:0x4155'):
        pass
    assert links == [('serial', 'serial:///dev/ttyACM0')]


@pytest.mark.parametrize('name', ['M02', 'M02 Pro', 'T02', 'D30', 'M110'])
def test_printer_found_on_bluetooth_le_is_reached_there(name):
    device, model = phomemo.DRIVER.found_on_bluetooth({'address': MAC, 'name': name, 'le': True, 'services': []})
    assert phomemo.over_le(device, model)


def _opening(opened):
    """A stand-in for transports.SerialLink that opens what opened(device)
    gives, a fake that is no serial port: it holds nothing unsent."""
    class Opening:
        def __new__(cls, device):
            return opened(device)
    return Opening


class Fake:
    """A printer answering its status queries, and telling after each job of
    job_length bytes the next of its reports, if it has one. A stalling one
    takes no job within the timeout. The timeout of each part of a job is
    kept in written, that of each status query in asked."""

    def __init__(self, paper=0x89, cover=0x99, battery=0x5a, reports=(), job_length=None, stalling=False):
        self.answers = {protocol.ASK_PAPER: paper, protocol.ASK_COVER: cover, protocol.ASK_BATTERY: battery}
        self.reports, self.job_length, self.stalling = list(reports), job_length, stalling
        self.sent, self.pending, self.job, self.closed = [], b'', b'', False
        self.timeout, self.written, self.asked, self.broken, self.given = None, [], [], False, []

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data, timeout=None, request=False):
        # A timeout given with the write, as a link on USB or a serial port takes it
        self.given.append(timeout)
        self.sent.append(data)
        if data in self.answers:
            self.asked.append(self.timeout)
            value = self.answers[data]
            self.pending += b'' if value is None else bytes([0x1a, {protocol.ASK_PAPER: 6, protocol.ASK_COVER: 5, protocol.ASK_BATTERY: 4}[data], value])
            return
        self.written.append(self.timeout)
        if self.stalling:
            raise socket.timeout('timed out')
        self.job += data
        if self.job_length and len(self.job) % self.job_length == 0 and self.reports:
            self.pending += self.reports.pop(0)

    def recv(self, size):
        if not self.pending:
            raise socket.timeout('timed out')
        data, self.pending = self.pending, b''
        return data

    def close(self):
        self.closed = True

    def jobs(self):
        return [data for data in self.sent if data not in self.answers]


@pytest.fixture(autouse=True)
def answered(monkeypatch):
    # Printers that did not answer in another test are looked for again
    monkeypatch.setattr(devices, '_unanswered', {})
    monkeypatch.setattr(protocol, 'LE_PAUSE', 0)
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.05)
    monkeypatch.setattr(protocol, 'DONE_WAIT', 0.05)


@pytest.fixture
def fake(monkeypatch):
    def install(kind=None, **kw):
        printer = (kind or Fake)(**kw)
        for name in ('kept_le', 'kept_rfcomm'):
            monkeypatch.setattr(transports, name, lambda *args, **kws: printer)
        monkeypatch.setattr(transports, 'release', lambda device, s: None)
        monkeypatch.setattr(transports, 'ready_le', lambda device: None)
        return printer
    return install


def _client(tmp_path, model):
    return make_client(tmp_path, model=model, printer=DEVICE)


D30_JOB = len(protocol.D30_START) + 8 + 12 * 320
DONE = bytes.fromhex('1a0f0c')


def test_job_is_written_within_the_write_wait(fake):
    # A read leaves a timeout of 10 ms to about 1 s, a 4 x 6 in label of an M421 is about 124 KB
    printer = fake()
    with protocol.connect(DEVICE + '/1') as c:
        protocol.state(c)
        assert protocol.print_labels(c, [b'job'], lambda n: None) == ''
    assert printer.written == [protocol.WRITE_WAIT]


def test_status_queries_are_written_within_the_answer_wait(fake):
    # Three bytes each: a port that takes none holds the printer only that long
    printer = fake()
    with protocol.connect(DEVICE + '/1') as c:
        protocol.state(c)
    assert printer.asked == [protocol.ANSWER_WAIT] * 3


def test_printer_on_a_serial_port_gets_the_timeout_of_each_write_with_it(monkeypatch):
    # The port writes within the timeout given with a write, not within that of its reads
    printer = Fake()
    monkeypatch.setattr(transports, 'SerialLink', _opening(lambda device: printer))
    with protocol.connect('serial:///dev/ttyACM0') as c:
        protocol.state(c)
        protocol.print_labels(c, [b'job'], lambda n: None)
    assert printer.given == [protocol.ANSWER_WAIT] * 3 + [protocol.WRITE_WAIT]


class Draining(Fake):
    """A printer on a kept link that takes no status query in time, e.g. while a job still drains to it."""

    def sendall(self, data, timeout=None):
        if data in self.answers:
            raise socket.timeout('timed out')
        super().sendall(data, timeout)


def test_kept_link_that_takes_a_status_query_not_in_time_tells_busy_and_is_given_up(tmp_path, fake):
    # Its bytes may have gone out in part, and the next job's header would be read after them
    printer = fake(Draining)
    assert phomemo.DRIVER.status(DEVICE + '/1', 'Phomemo/M02')['status_type'] == devices.BUSY_STATUS_TYPE
    assert printer.broken


def test_job_asks_the_state_within_the_write_wait(tmp_path, fake):
    # A job right after another waits while the link takes the first one
    printer = fake()
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '')
    assert printer.asked == [protocol.WRITE_WAIT] * 3


class Unwritable(Fake):
    """A printer on USB or a serial port that takes no status query within the timeout given with it."""

    error = None

    def sendall(self, data, timeout=None, request=False):
        if data in self.answers:
            self.given.append(timeout)
            raise self.error
        super().sendall(data, timeout)


@pytest.mark.parametrize('device, error', [
    ('serial:///dev/ttyACM0', socket.timeout('not sent')),
    ('usb://0x0493:0x8760', OSError(errno.ETIMEDOUT, 'Operation timed out')),
    ('usbip://192.0.2.1/1-1', TimeoutError('The printer did not take the data in time'))])
def test_status_query_a_link_on_usb_or_a_serial_port_does_not_take_in_time_tells_busy(monkeypatch, device, error):
    printer = Unwritable()
    printer.error = error
    monkeypatch.setattr(transports, 'SerialLink', _opening(lambda device: printer))
    monkeypatch.setattr(transports, 'usb_link', lambda device: printer)
    assert phomemo.DRIVER.status(device, 'Phomemo/M110')['status_type'] == devices.BUSY_STATUS_TYPE
    assert printer.given == [protocol.ANSWER_WAIT]


@pytest.fixture
def stuck_on_usb(pyusb):  # noqa: F811
    """An M110 on usb:// through PyUSB whose transfers time out, which
    PyUSB raises as an OSError that is no TimeoutError."""
    m110 = Device(0x8760, vendor=0x0493)
    m110.endpoints[1].write = _stuck
    pyusb.append(m110)


def test_status_a_printer_on_usb_takes_not_in_time_through_pyusb_tells_busy(stuck_on_usb):
    assert phomemo.DRIVER.status('usb://0x0493:0x8760', 'Phomemo/M110')['status_type'] == devices.BUSY_STATUS_TYPE


def test_job_a_printer_on_usb_takes_no_more_of_through_pyusb_stalls(stuck_on_usb):
    with pytest.raises(protocol.Stalled), protocol.connect('usb://0x0493:0x8760') as c:
        protocol.print_labels(c, [b'job'], lambda n: None)


SERIAL = 'serial:///dev/ttyACM0'


class OnSerial(Fake, transports.SerialLink):
    """A printer on a serial port whose tty holds held bytes unsent, as
    TIOCOUTQ tells it, or as held() tells it each time where it is a
    function. A flush empties it, what it held at the close is kept. What
    it holds and its flush are those of transports.SerialLink."""

    fd, held, at_close, hung_up, device = 99, 0, None, False, SERIAL

    def outq(self) -> int:
        # A tty that hung up answers no TIOCOUTQ either
        if self.hung_up:
            raise OSError(errno.EIO, 'Input/output error')
        return self.held() if callable(self.held) else self.held

    def recv(self, size):
        return b'' if self.hung_up else super().recv(size)

    def sendall(self, data, timeout=None, request=False):
        # A tty that hung up takes no more writes, see transports.SerialLink.sendall()
        if self.hung_up:
            raise transports.HungUp()
        super().sendall(data, timeout, request)

    def close(self, drop=False):
        # As transports.SerialLink.close(), the file descriptor a fake
        if drop:
            self.flush()
        Fake.close(self)
        try:
            self.at_close = self.outq()
        except OSError:
            # Hung up, its queue is gone
            self.at_close = None


@pytest.fixture
def serial_port(monkeypatch):
    class Opened(OnSerial):
        """Each port opened is the one printer, kept to look at."""

        def __new__(cls, device):
            return printer

        def __init__(self, device):
            pass
    printer = object.__new__(Opened)
    OnSerial.__init__(printer)
    printer.flushed = []
    monkeypatch.setattr(transports, 'SerialLink', Opened)
    monkeypatch.setattr(protocol, 'DRAIN_PAUSE', 0.01)
    ioctl, tcflush = fcntl.ioctl, termios.tcflush

    def told(fd, request, arg=0, *rest):
        if fd == printer.fd and request == termios.TIOCOUTQ:
            return struct.pack('i', printer.outq())
        return ioctl(fd, request, arg, *rest)

    def flush(fd, queue):
        if fd != printer.fd:
            return tcflush(fd, queue)
        if printer.hung_up:
            raise termios.error(errno.EIO, 'Input/output error')
        printer.flushed.append(queue)
        printer.held = 0
    monkeypatch.setattr(fcntl, 'ioctl', told)
    monkeypatch.setattr(termios, 'tcflush', flush)
    return printer


def test_job_a_serial_port_takes_no_more_of_is_dropped_from_its_queue(serial_port):
    # The rest of its raster would come before the header of the next job
    serial_port.stalling = True
    with pytest.raises(protocol.Stalled), protocol.connect(SERIAL) as c:
        protocol.print_labels(c, [b'job'], lambda n: None)
    assert serial_port.flushed == [termios.TCOFLUSH]


def _left(*values):
    """What a serial port holds: the next value each time it is asked, the last for good."""
    values = list(values)
    return lambda: values.pop(0) if len(values) > 1 else values[0]


def _telling(serial_port, answer: bytes, when: int = 2):
    """What the serial port holds, 300 bytes for good, the printer telling answer as it is asked the when-th time."""
    asked = []

    def holding():
        asked.append(1)
        if len(asked) == when:
            serial_port.pending = answer
        return 300
    return holding


def test_job_on_a_serial_port_is_over_once_the_port_sent_all_of_it(serial_port):
    serial_port.held = _left(300, 120, 0)
    counted = []
    with protocol.connect(SERIAL) as c:
        assert protocol.print_labels(c, [b'job'], counted.append) == ''
        # Its close has nothing left to wait for
        assert serial_port.outq() == 0
    assert counted == [1]


def test_job_a_serial_port_sends_slowly_is_waited_for_beyond_the_write_wait(serial_port, monkeypatch):
    # As long as the queue shrinks, e.g. a long label printing slowly
    monkeypatch.setattr(protocol, 'WRITE_WAIT', 0.1)
    start = time.monotonic()
    serial_port.held = lambda: max(0, 300 - int((time.monotonic() - start) / 0.05) * 50)
    with protocol.connect(SERIAL) as c:
        assert protocol.print_labels(c, [b'job'], lambda n: None) == ''
    assert time.monotonic() - start >= 0.25


def test_job_a_serial_port_sends_no_more_of_stalls_after_the_write_wait(serial_port, monkeypatch):
    monkeypatch.setattr(protocol, 'WRITE_WAIT', 0.1)
    serial_port.held = 300
    start = time.monotonic()
    with pytest.raises(protocol.Stalled), protocol.connect(SERIAL) as c:
        protocol.print_labels(c, [b'job'], lambda n: None)
    # Dropped: closing the port would wait for it and then drop it all the same
    assert time.monotonic() - start >= 0.1 and serial_port.at_close == 0


def test_job_whose_cover_is_opened_while_its_serial_port_sends_it_fails_so(serial_port, monkeypatch):
    monkeypatch.setattr(protocol, 'WRITE_WAIT', 1)
    serial_port.held = _telling(serial_port, bytes.fromhex('1a0598'))
    with protocol.connect(SERIAL) as c:
        assert protocol.print_labels(c, [b'job'], lambda n: None) == protocol.OPEN
    assert serial_port.at_close == 0


def test_drain_tells_an_error_that_comes_after_a_printed_label_in_one_answer(serial_port, monkeypatch):
    monkeypatch.setattr(protocol, 'WRITE_WAIT', 1)
    serial_port.held = _telling(serial_port, bytes([0x1a, protocol.PRINTED, protocol.DONE, 0x1a, protocol.PAPER, protocol.NO_PAPER]))
    with protocol.connect(SERIAL) as c:
        assert protocol.print_labels(c, [b'job'], lambda n: None) == protocol.NO_LABELS


def test_drain_goes_on_while_the_port_holds_the_label_the_printer_told_printed(serial_port, monkeypatch):
    # E.g. a late answer of the label before: the port tells what is sent
    monkeypatch.setattr(protocol, 'WRITE_WAIT', 0.1)
    serial_port.held = _telling(serial_port, bytes([0x1a, protocol.PRINTED, protocol.DONE]))
    with pytest.raises(protocol.Stalled), protocol.connect(SERIAL) as c:
        protocol.print_labels(c, [b'job'], lambda n: None)


def test_drain_runs_also_after_the_printer_told_the_last_label_printed(serial_port, monkeypatch):
    monkeypatch.setattr(protocol, 'WRITE_WAIT', 0.1)
    serial_port.held, serial_port.job_length = 300, 3
    serial_port.reports = [bytes([0x1a, protocol.PRINTED, protocol.DONE])]
    with pytest.raises(protocol.Stalled), protocol.connect(SERIAL) as c:
        protocol.print_labels(c, [b'job'], lambda n: None)


@pytest.mark.parametrize('how', ['closed', 'no queue told'])
def test_drain_ends_where_the_serial_port_hangs_up(serial_port, how):
    # Nothing is left to send then, the label counts as without the drain
    asked = []

    def hanging_up():
        asked.append(1)
        if how == 'no queue told' and len(asked) > 1:
            raise OSError(errno.EIO, 'Input/output error')
        serial_port.hung_up = how == 'closed'
        return 300
    serial_port.held = hanging_up
    counted = []
    with protocol.connect(SERIAL) as c:
        assert protocol.print_labels(c, [b'job'], counted.append) == ''
    assert counted == [1]


def test_drain_of_a_serial_port_whose_queue_cannot_be_told_otherwise_fails(serial_port):
    # No hang-up: the error is told as it is
    def refused():
        raise OSError(errno.EINVAL, 'Invalid argument')
    serial_port.held = refused
    with pytest.raises(OSError) as raised, protocol.connect(SERIAL) as c:
        protocol.print_labels(c, [b'job'], lambda n: None)
    assert raised.value.errno == errno.EINVAL and not isinstance(raised.value, protocol.Closed)


def test_job_that_failed_leaves_nothing_on_its_serial_port_for_the_close_to_wait_for(serial_port):
    # E.g. out of labels after the first of two, the second still queued
    serial_port.held, serial_port.job_length = 300, 4
    serial_port.reports = [bytes([0x1a, protocol.PAPER, protocol.NO_PAPER])]
    with protocol.connect(SERIAL) as c:
        assert protocol.print_labels(c, [b'job1', b'job2'], lambda n: None) == protocol.NO_LABELS
    assert serial_port.at_close == 0


def test_job_that_ends_by_an_exception_leaves_nothing_on_its_serial_port(serial_port):
    serial_port.held = 300

    def failing(n):
        raise RuntimeError('progress not kept')
    with pytest.raises(RuntimeError), protocol.connect(SERIAL) as c:
        protocol.print_labels(c, [b'job'], failing)
    assert serial_port.at_close == 0


def test_job_refused_before_its_labels_leaves_nothing_on_its_serial_port(tmp_path, serial_port):
    # Its cover open: the queries before it stay unsent
    serial_port.answers[protocol.ASK_COVER] = protocol.COVER_OPEN
    serial_port.held = 9
    client = make_client(tmp_path, model='Phomemo/T02', printer=SERIAL)
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-m02', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('failed', protocol.OPEN)
    assert serial_port.at_close == 0


def test_status_of_a_printer_on_a_serial_port_that_takes_no_query_tells_that_it_does_not_answer(serial_port):
    serial_port.answers = dict.fromkeys(serial_port.answers)
    serial_port.held = 9
    with pytest.raises(TimeoutError) as raised:
        phomemo.DRIVER.status(SERIAL, 'Phomemo/T02')
    assert devices.unanswered(raised.value) == 'The printer does not answer'
    # Dropped, else closing the port would wait for them, the printer held all the while
    assert serial_port.at_close == 0


def test_status_of_a_printer_on_a_serial_port_that_took_the_queries_and_answers_nothing_is_empty(serial_port):
    serial_port.answers = dict.fromkeys(serial_port.answers)
    with protocol.connect(SERIAL) as c:
        assert protocol.state(c) == {}


def test_status_of_a_serial_port_that_hung_up_tells_that_the_printer_cannot_be_reached(serial_port):
    # Not as ready: the printer is gone
    serial_port.answers = dict.fromkeys(serial_port.answers)
    serial_port.hung_up = True
    with pytest.raises(OSError) as raised:
        phomemo.DRIVER.status(SERIAL, 'Phomemo/T02')
    assert devices.unanswered(raised.value) == 'The printer cannot be reached'


def test_status_of_a_serial_port_that_hangs_up_after_a_part_of_its_answers_tells_that_the_printer_cannot_be_reached(
        serial_port):
    serial_port.answers[protocol.ASK_PAPER] = serial_port.answers[protocol.ASK_COVER] = None
    recv = serial_port.recv

    def answering_once(size):
        data = recv(size)
        serial_port.hung_up = True
        return data
    serial_port.recv = answering_once
    with pytest.raises(OSError) as raised:
        phomemo.DRIVER.status(SERIAL, 'Phomemo/T02')
    assert devices.unanswered(raised.value) == 'The printer cannot be reached'


def test_status_whose_query_a_serial_port_took_not_in_time_is_busy_also_where_it_hangs_up_after(serial_port, monkeypatch):
    # A full queue first, the hang-up comes as the port is closed
    def stuck(data, timeout=None, request=False):
        serial_port.hung_up = True
        raise socket.timeout('timed out')
    monkeypatch.setattr(serial_port, 'sendall', stuck)
    with pytest.raises(protocol.Busy), protocol.connect(SERIAL) as c:
        protocol.state(c)


def test_job_a_serial_port_sends_no_more_of_is_told_as_one_the_printer_does_not_take(tmp_path, serial_port, monkeypatch):
    monkeypatch.setattr(protocol, 'WRITE_WAIT', 0.1)
    serial_port.held = 300
    client = make_client(tmp_path, model='Phomemo/T02', printer=SERIAL)
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-m02', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('failed', devices.not_sent(protocol.Stalled(errno.ETIMEDOUT, 'stalled')))


def test_drain_of_a_serial_port_waits_for_answers_between_its_looks(monkeypatch):
    # On a tty, not in a busy loop
    ours, theirs = os.openpty()
    try:
        monkeypatch.setattr(protocol, 'WRITE_WAIT', 0.3)
        monkeypatch.setattr(protocol, 'DRAIN_PAUSE', 0.05)
        ioctl, looks = fcntl.ioctl, []

        def stuck(fd, request, arg=0, *rest):
            if request == termios.TIOCOUTQ:
                looks.append(fd)
                return struct.pack('i', 300)
            return ioctl(fd, request, arg, *rest)
        monkeypatch.setattr(fcntl, 'ioctl', stuck)
        with pytest.raises(protocol.Stalled), protocol.connect(f'serial://{os.ttyname(theirs)}') as c:
            protocol.print_labels(c, [b'job'], lambda n: None)
        assert 2 <= len(looks) <= 10
    finally:
        os.close(ours)
        os.close(theirs)


@pytest.mark.parametrize('error', [errno.EIO, errno.EINVAL], ids=['hung up', 'unexpected'])
def test_job_a_serial_port_takes_no_more_of_stalls_also_where_its_queue_is_not_flushed(
        tmp_path, serial_port, monkeypatch, caplog, error):
    def failed(fd, queue):
        raise termios.error(error, os.strerror(error))
    monkeypatch.setattr(termios, 'tcflush', failed)
    serial_port.stalling = True
    with pytest.raises(protocol.Stalled), protocol.connect(SERIAL) as c:
        protocol.print_labels(c, [b'job'], lambda n: None)
    # Logged only where unexpected, a hung up port has no queue to flush
    assert ('The queue of serial:///dev/ttyACM0 was not flushed: Invalid argument' in caplog.text) == (error == errno.EINVAL)
    noted = []
    monkeypatch.setattr(devices, 'note_answer', lambda device, told=None, *args, **kw: noted.append((device, told)))
    client = make_client(tmp_path, model='Phomemo/T02', printer=SERIAL)
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-m02', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('failed', devices.not_sent(protocol.Stalled(errno.ETIMEDOUT, 'stalled')))
    assert any(device == SERIAL and isinstance(told, protocol.Stalled) for device, told in noted)


def test_job_the_printer_takes_no_more_of_breaks_the_connection(fake):
    # A link kept after a stall would leave bytes that the image of the next job takes
    printer = fake(stalling=True)
    with pytest.raises(OSError) as raised, protocol.connect(DEVICE + '/1') as c:
        protocol.print_labels(c, [b'job'], lambda n: None)
    assert printer.broken and raised.value.errno == errno.ETIMEDOUT


class Unanswering(Fake):
    """A printer on Bluetooth LE whose connection, set up again for a job, gets no answer."""

    def sendall(self, data):
        if data not in self.answers:
            raise protocol.NoAnswer('no answer on Bluetooth LE')
        super().sendall(data)


def test_job_whose_connection_gets_no_answer_is_told_so(fake):
    fake(Unanswering)
    with pytest.raises(protocol.NoAnswer), protocol.connect(DEVICE) as c:
        protocol.print_labels(c, [b'job'], lambda n: None)


class TimedOut(Fake):
    """A printer on classic Bluetooth whose link the kernel let time out."""

    def sendall(self, data):
        if data not in self.answers:
            raise TimeoutError(errno.ETIMEDOUT, 'Connection timed out')
        super().sendall(data)


def test_job_whose_link_timed_out_is_told_as_the_kernel_told_it(fake):
    # A dropped link, not a printer that took no more: the kernel tells its error
    fake(TimedOut)
    with pytest.raises(TimeoutError) as raised, protocol.connect(DEVICE + '/1') as c:
        protocol.print_labels(c, [b'job'], lambda n: None)
    assert type(raised.value) is TimeoutError and raised.value.errno == errno.ETIMEDOUT


class Closing(Fake):
    """A printer whose connection closes as it gets a job, e.g. switched off."""

    def recv(self, size):
        return super().recv(size) if not self.job else b''


def test_connection_that_closes_once_the_last_label_was_written_counts_as_printed(fake):
    fake(Closing)
    printed = []
    with protocol.connect(DEVICE + '/1') as c:
        assert protocol.state(c)
        assert protocol.print_labels(c, [b'job'], printed.append) == ''
    assert printed == [1]


def test_connection_that_closes_before_the_last_label_was_written_fails_the_rest(fake):
    printer = fake(Closing)
    printed = []
    with protocol.connect(DEVICE + '/1') as c:
        assert protocol.state(c)
        with pytest.raises(OSError):
            protocol.print_labels(c, [b'first', b'second'], printed.append)
    assert printer.jobs() == [b'first'] and printed == [1]


class Chatty(Fake):
    """A printer that tells its battery every 10 ms for 2 s, but never that
    it printed."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.until = time.monotonic() + 2

    def recv(self, size):
        if self.pending or not self.job:
            return super().recv(size)
        time.sleep(0.01)
        if time.monotonic() < self.until:
            return bytes.fromhex('1a045a')
        raise socket.timeout('timed out')


def test_printer_that_keeps_telling_other_things_is_waited_for_at_most_print_wait(fake, monkeypatch):
    # Notes of its battery are no sign of a printed label, and the job, the printer and its queue wait meanwhile
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.3)
    fake(Chatty)
    with protocol.connect(DEVICE + '/1') as c:
        started = time.monotonic()
        assert protocol.print_labels(c, [b'job'], lambda n: None) == ''
        assert time.monotonic() - started < 1


class Late(Fake):
    """A printer that tells its battery late seconds after it is asked, never
    for None."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.late, self.due = 0.0, None

    def sendall(self, data, timeout=None):
        if data != protocol.ASK_BATTERY:
            return super().sendall(data)
        self.sent.append(data)
        self.due = None if self.late is None else time.monotonic() + self.late

    def recv(self, size):
        if self.due is not None and time.monotonic() >= self.due:
            self.due, self.pending = None, self.pending + bytes.fromhex('1a045a')
        if not self.pending:
            time.sleep(0.005)
        return super().recv(size)


def _asked(printer, late=0.0, answering=True):
    """The kinds of answers protocol.state() got from printer."""
    printer.late = late
    printer.answers.update({protocol.ASK_PAPER: 0x89 if answering else None, protocol.ASK_COVER: 0x99 if answering else None})
    with protocol.connect(DEVICE + '/1') as c:
        return set(protocol.state(c))


ALL = {protocol.PAPER, protocol.COVER, protocol.BATTERY}


def test_status_waits_for_paper_and_cover_only(fake, monkeypatch):
    # A printer without a battery, or one that tells it late, is locked no longer than its other answers take
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.5)
    printer = fake(Late)
    started = time.monotonic()
    assert _asked(printer, late=None) == {protocol.PAPER, protocol.COVER}
    assert time.monotonic() - started < 0.25
    # The battery is taken where it comes along
    assert _asked(printer) == ALL


def test_status_takes_the_battery_told_right_after_paper_and_cover(fake, monkeypatch):
    # On classic Bluetooth the answers may come apart; the status tells the battery each time
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.5)
    printer = fake(Late)
    assert _asked(printer, late=0.03) == ALL


def test_status_after_a_call_without_answers_waits_as_before(fake, monkeypatch):
    # Nothing is learned from a call, so a printer that did not answer once is asked as any other
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.3)
    printer = fake(Late)
    assert _asked(printer, late=None, answering=False) == set()
    assert _asked(printer) == ALL


def test_printer_that_tells_nothing_is_waited_for_once_after_the_last_label(monkeypatch):
    waits = []
    monkeypatch.setattr(protocol, '_wait', lambda c, wait: waits.append(wait) or ('', False))

    class Silent:
        def send(self, data):
            pass

        def queued(self):
            # No serial port, nothing to drain
            return 0
    assert protocol.print_labels(Silent(), [b'1'], lambda n: None) == '' and waits == [protocol.DONE_WAIT]
    waits.clear()
    assert protocol.print_labels(Silent(), [b'1', b'2', b'3'], lambda n: None) == ''
    assert waits == [protocol.DONE_WAIT, 0.01, 0.01, protocol.DONE_WAIT]


def test_printer_waited_for_until_print_wait_is_not_taken_for_one_that_tells_nothing(fake, monkeypatch):
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.3)
    fake(Chatty)
    with protocol.connect(DEVICE + '/1') as c:
        c.send(b'job')
        assert protocol._wait(c, protocol.DONE_WAIT) == ('', None)


def test_labels_after_one_waited_for_until_print_wait_are_paced_by_their_print_time(monkeypatch):
    # The printer tells other things, never that it printed: each label after that one gets the time it prints,
    # the last one up to PRINT_WAIT, so that its connection stays while it may still print
    waits = []
    monkeypatch.setattr(protocol, '_wait', lambda c, wait, bound=None: waits.append((wait, bound)) or ('', None))

    class Busy:
        def send(self, data):
            pass

        def queued(self):
            # No serial port, nothing to drain
            return 0
    assert protocol.print_labels(Busy(), [b'1', b'2', b'3'], lambda n: None, seconds=[1.0, 2.0, 3.0]) == ''
    assert waits == [(protocol.DONE_WAIT, None), (2.0, 2.0), (protocol.DONE_WAIT, None)]


def test_printer_that_keeps_telling_other_things_gets_its_labels_at_their_pace(fake, monkeypatch):
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.3)
    fake(Chatty)
    with protocol.connect(DEVICE + '/1') as c:
        started = time.monotonic()
        assert protocol.print_labels(c, [b'1', b'2', b'3', b'4', b'5'], lambda n: None, seconds=[0.05] * 5) == ''
        assert time.monotonic() - started < 1.2


def test_job_takes_its_print_time_from_the_speed_and_lengths_the_driver_tells(tmp_path, fake, monkeypatch):
    # The same figures as the progress of the print shown to the user
    fake()
    told = []
    monkeypatch.setattr(protocol, 'print_labels', lambda c, jobs, printed, seconds=None: told.append(seconds) or '')
    monkeypatch.setattr(phomemo.Phomemo, 'print_speed', lambda self, model, fast, red: (8.0, 0))
    monkeypatch.setattr(phomemo.Phomemo, 'label_lengths', lambda self, job: [24.0] * len(job))
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '') and told == [[3.0]]


def test_job_tells_the_print_time_of_each_label(tmp_path, fake, monkeypatch):
    fake()
    told = []
    monkeypatch.setattr(protocol, 'print_labels', lambda c, jobs, printed, seconds=None: told.append(seconds) or '')
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    # 320 rows at 203 dpi, 15 mm/s
    assert told == [[pytest.approx(320 * 25.4 / 203 / 15)] * 2]


def test_labels_are_printed_one_after_the_other(tmp_path, fake):
    printer = fake(reports=[DONE, DONE], job_length=D30_JOB)
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    jobs = b''.join(printer.jobs())
    assert len(jobs) == 2 * D30_JOB and jobs.count(protocol.D30_START + b'\x1dv0\x00\x0c\x00\x40\x01') == 2
    # In pieces of 128 bytes on Bluetooth LE ([PY] constants.js:124)
    assert [len(piece) for piece in printer.jobs()].count(128) == 2 * 30 and max(map(len, printer.jobs())) == 128


def test_printer_that_tells_nothing_gets_the_labels_and_is_waited_for(tmp_path, fake):
    printer = fake(job_length=D30_JOB)
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT, 'print_count': '3'})
    assert outcome(client, response) == ('printed', '')
    assert len(b''.join(printer.jobs())) == 3 * D30_JOB


def test_printer_without_labels_is_not_sent_the_job(tmp_path, fake):
    printer = fake(paper=0x88)
    client = _client(tmp_path, 'Phomemo/M110')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo40x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('failed', 'The printer has no labels')
    assert printer.jobs() == []


def test_error_while_printing_stops_the_job(tmp_path, fake):
    job = len(protocol.M110_HEADER) + 3 + 8 + 48 * 240 + len(protocol.M110_FOOTER)
    printer = fake(reports=[bytes.fromhex('1a0598')], job_length=job)
    client = _client(tmp_path, 'Phomemo/M110')
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'phomemo40x30', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('failed', 'The cover of the printer is open')
    assert len(b''.join(printer.jobs())) == job


def test_printer_reporting_a_print_error(tmp_path, fake):
    fake(reports=[bytes.fromhex('1a0bb8')], job_length=D30_JOB)
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('failed', 'The printer reports a print error')


def test_printer_that_does_not_answer_is_printed_on(tmp_path, fake):
    # Not every model answers the status queries: it is not known to fail
    printer = fake(paper=None, cover=None, battery=None)
    client = _client(tmp_path, 'Phomemo/M02')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-m02', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '')
    job = b''.join(printer.jobs())
    assert job.startswith(protocol.M02_HEADER) and job.endswith(protocol.M02_FOOTER)


def test_printer_that_is_off(tmp_path, monkeypatch):
    def unreachable(*args, **kw):
        raise OSError(112, 'Host is down')
    monkeypatch.setattr(transports, 'kept_le', unreachable)
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response)[0] == 'failed'
    assert client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]['errors'] == ['The printer cannot be reached']


@pytest.mark.parametrize('error, message', [
    # Connected on Bluetooth LE, but without the characteristics of a Phomemo printer
    ('NotPhomemo', 'The device is not a Phomemo printer'),
    ('NoAnswer', 'The printer does not answer'),
    # Another error of the attribute protocol, e.g. 0x05 of a D30 that is not paired
    ('PhomemoError', 'The printer does not answer')])
def test_job_on_a_device_that_does_not_take_it(tmp_path, monkeypatch, error, message):
    raised = getattr(protocol, error)('as Bluetooth LE told it')

    def connecting(*args, **kw):
        raise raised
    monkeypatch.setattr(transports, 'kept_le', connecting)
    monkeypatch.setattr(transports, 'ready_le', lambda device: None)
    noted = []
    monkeypatch.setattr(devices, 'note_answer', lambda device, told=None, *args, **kw: noted.append((device, told)))
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('failed', message)
    told = next(told for device, told in noted if device == DEVICE and told is not None)
    assert message in refusals.MESSAGES and (told.reason == message if error == 'NotPhomemo' else told is raised)


def test_device_that_is_not_a_phomemo_printer_is_told_so(tmp_path, monkeypatch):
    # In the status, and asked again as a printer that did not answer
    def connecting(*args, **kw):
        raise protocol.NotPhomemo('no characteristic 0000ff02 on Bluetooth LE')
    monkeypatch.setattr(transports, 'kept_le', connecting)
    monkeypatch.setattr(transports, 'ready_le', lambda device: None)
    client = _client(tmp_path, 'Phomemo/D30')
    assert client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]['errors'] == [phomemo.NOT_PHOMEMO]
    assert isinstance(devices.unanswered_before(DEVICE), devices.Refused)
    # Also as a job that could not be sent tells it
    sent = devices.not_sent(devices.Refused(phomemo.NOT_PHOMEMO))
    assert sent == f'{devices.NOT_SENT}: {phomemo.NOT_PHOMEMO}'
    for text in (phomemo.NOT_PHOMEMO, sent):
        assert refusals.message(ValueError(text), refusals.PRINT_FAILED) == text


@pytest.mark.parametrize('code', [0x05, 0x0c, 0x0f])
def test_printer_on_bluetooth_le_that_wants_to_be_paired_is_told_so(tmp_path, monkeypatch, code):
    # It answers the search for its characteristics with an error of the attribute protocol, e.g. a D30 not
    # paired, also once its link is encrypted
    from tests.printing.test_niimbot_ble import ENCRYPTED, Unpaired
    peer = Unpaired(code)
    monkeypatch.setattr(socket, 'socket', peer)
    client = _client(tmp_path, 'Phomemo/D30')
    assert client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]['errors'] == [
        'Pair the printer with this computer first']
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('failed', 'Could not send the label to the printer: Pair the printer with this computer first')
    assert ENCRYPTED in peer.security


def _phomemo_on_le(code, paired):
    """A Phomemo printer on Bluetooth LE that wants an encrypted link, see
    test_niimbot_ble.Unpaired: written on ff02, its answers notified on
    ff03."""
    from tests.printing.test_niimbot_ble import Unpaired, uuid16
    answers = {protocol.ASK_PAPER: bytes.fromhex('1a0689'), protocol.ASK_COVER: bytes.fromhex('1a0599'),
               protocol.ASK_BATTERY: bytes.fromhex('1a045a')}

    class OnLe(Unpaired):
        def send(self, pdu):
            if pdu[0] != 0x52:
                return super().send(pdu)
            self.sent.append(pdu)
            if self.notifying and (answer := answers.get(pdu[3:])):
                self.incoming.append(bytes([0x1b]) + struct.pack('<H', self.value) + answer)
            return len(pdu)
    peer = OnLe(code, paired)
    peer.declarations = [(0x0010, 0x0c, 0x0011, uuid16(0xff02)), (peer.value - 1, 0x12, peer.value, uuid16(0xff03))]
    return peer


@pytest.mark.parametrize('code', [0x05, 0x0f])
def test_printer_on_bluetooth_le_paired_since_is_reached_on_an_encrypted_link(tmp_path, monkeypatch, code):
    # The kernel encrypts it with the keys of the pairing once asked to
    from tests.printing.test_niimbot_ble import ENCRYPTED
    peer = _phomemo_on_le(code, paired=True)
    monkeypatch.setattr(socket, 'socket', peer)
    client = _client(tmp_path, 'Phomemo/D30')
    state = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert (state['errors'], state['battery']) == ([], 90) and peer.security == [ENCRYPTED]


def test_status_through_the_label_designer(tmp_path, fake):
    fake(cover=0x98, battery=0xa2)
    client = _client(tmp_path, 'Phomemo/Q30')
    state = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert (state['model'], state['path'], state['errors']) == ('Phomemo/Q30', DEVICE, ['The cover of the printer is open'])
    assert (state['battery'], state['battery_low']) == (5, True)


@pytest.mark.parametrize('value, told', [(0x5a, (90, False)), (21, (21, False)), (20, (20, True)), (5, (5, True)),
                                         (0xa1, (10, True)), (0xff, None)])
def test_battery_runs_low_from_20_percent(value, told):
    # As on other printers; the printer itself tells 10 % and less as a1 to a4
    assert protocol.battery(value) == told


def test_300_dpi_paper_is_made_at_300_dpi_whatever_its_models(monkeypatch):
    size = phomemo._BY_ID['phomemo-m02pro']
    assert phomemo.DRIVER.label_dpi(size) == (300, 300)
    # Also once another 300 dpi model takes it
    monkeypatch.setattr(phomemo, 'DPI_300', (phomemo.M02PRO, 'Phomemo/M04'))
    assert phomemo.DRIVER.label_dpi(size) == (300, 300)
    assert phomemo.DRIVER.label_dpi(phomemo._BY_ID['phomemo-m02']) == (203, 203)


def test_firmware_answer_is_read_whole():
    # 1a 07 and three bytes ([PT] README.md:468-475), whatever they are
    assert protocol.replies(bytes.fromhex('1a07' '1a0688' '1a0f0c')) == ([(protocol.PRINTED, protocol.DONE)], b'')
    assert protocol.replies(bytes.fromhex('1a070100')) == ([], bytes.fromhex('1a070100'))
    assert protocol.replies(bytes.fromhex('1a045a' '1a07010000' '1a090c')) == ([(protocol.BATTERY, 0x5a), (0x09, 0x0c)], b'')


def test_printer_on_bluetooth_keeps_its_connection_and_is_followed():
    driver = phomemo.DRIVER
    assert driver.keeps_connection(DEVICE, 'Phomemo/D30') and driver.keeps_connection(DEVICE + '/1', 'Phomemo/M02')
    assert not driver.keeps_connection('usb://0x0493:0x8760', 'Phomemo/M110')
    assert driver.followed(DEVICE, 'Phomemo/D30')


def test_printer_on_bluetooth_tells_its_last_answer_until_followed(fake, monkeypatch):
    printer = fake()
    ready = []
    monkeypatch.setattr(transports, 'ready_le', ready.append)
    assert phomemo.DRIVER.status(DEVICE, 'Phomemo/D30')['errors'] == []
    asked = len(printer.sent)
    # Not asked again, unlike by the label designer that follows it
    phomemo.DRIVER.status(DEVICE, 'Phomemo/D30')
    assert len(printer.sent) == asked
    phomemo.DRIVER.followed_status(DEVICE, 'Phomemo/D30')
    assert len(printer.sent) == 2 * asked
    # Ready on Bluetooth LE first, see transports.ready_le()
    assert ready == [DEVICE, DEVICE]


STATUS = '/labeldesigner/api/printer_status'
CLASSIC = DEVICE + '/1'
M02_LABEL = {'label_size': 'phomemo-m02', 'print_type': 'text', 'text': TEXT}


class OnRfcomm:
    """A Phomemo printer at the far end of its RFCOMM socket, answering its
    status queries."""

    ANSWERS = {protocol.ASK_PAPER: b'\x1a\x06\x89', protocol.ASK_COVER: b'\x1a\x05\x99', protocol.ASK_BATTERY: b'\x1a\x04\x5a'}

    def heard(self, data):
        return b''.join(answer * data.count(query) for query, answer in self.ANSWERS.items())


@pytest.fixture
def on_rfcomm(monkeypatch):
    from tests.printing.test_rfcomm_printers import OnBluetooth, Sockets
    monkeypatch.setattr(transports, '_kept', {})
    fake = OnBluetooth(OnRfcomm())
    monkeypatch.setattr(transports, 'socket', Sockets(fake))
    yield fake
    for link in transports._kept.values():
        link.close()


def test_printer_on_classic_bluetooth_keeps_one_connection(tmp_path, on_rfcomm):
    client = make_client(tmp_path, model='Phomemo/M02', printer=CLASSIC)
    assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    phomemo.DRIVER.ask_again(CLASSIC)
    assert client.get(STATUS).get_json()['printers'][0]['battery'] == 90
    response = client.post('/labeldesigner/api/print', data=M02_LABEL)
    assert outcome(client, response) == ('printed', '')
    assert on_rfcomm.addresses == [(MAC, 1)] and on_rfcomm.closed == 0


def test_job_whose_kept_connection_dropped_before_the_printer_answered_is_sent_again(tmp_path, on_rfcomm, monkeypatch):
    client = make_client(tmp_path, model='Phomemo/M02', printer=CLASSIC)
    assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    # Switched off and on again, the kernel tells so only as the job reads
    recv, drops = transports.RfcommLink.recv, [True]

    def dropped(self, size):
        if drops:
            drops.pop()
            self.broken = True
            raise ConnectionResetError(errno.ECONNRESET, 'Connection reset by peer')
        return recv(self, size)
    monkeypatch.setattr(transports.RfcommLink, 'recv', dropped)
    response = client.post('/labeldesigner/api/print', data=M02_LABEL)
    assert outcome(client, response) == ('printed', '')
    assert b''.join(on_rfcomm.all_received()).count(protocol.M02_HEADER) == 1
    assert on_rfcomm.addresses == [(MAC, 1), (MAC, 1)]


def test_job_of_a_printer_that_never_answered_is_not_sent_again(tmp_path, on_rfcomm, monkeypatch):
    # It may have printed a part of it: a dropped connection is not told apart from one before the job
    on_rfcomm.printer.ANSWERS = {}
    client = make_client(tmp_path, model='Phomemo/M02', printer=CLASSIC)
    assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    dropping_halfway(monkeypatch)
    response = client.post('/labeldesigner/api/print', data=M02_LABEL)
    assert outcome(client, response)[0] == 'failed'
    assert b''.join(on_rfcomm.all_received()).count(protocol.M02_HEADER) == 1
    assert on_rfcomm.addresses == [(MAC, 1)]


def test_job_the_printer_did_not_answer_first_is_not_sent_again_though_it_answered_before(tmp_path, on_rfcomm, monkeypatch):
    # Decided by what it answered for this job
    client = make_client(tmp_path, model='Phomemo/M02', printer=CLASSIC)
    assert client.get(STATUS).get_json()['printers'][0]['battery'] == 90
    on_rfcomm.printer.ANSWERS = {}
    dropping_halfway(monkeypatch)
    response = client.post('/labeldesigner/api/print', data=M02_LABEL)
    assert outcome(client, response)[0] == 'failed'
    assert b''.join(on_rfcomm.all_received()).count(protocol.M02_HEADER) == 1
    assert on_rfcomm.addresses == [(MAC, 1)]


def dropping_halfway(monkeypatch):
    """The kept connection drops once halfway through a job."""
    sendall, drops = transports.RfcommLink.sendall, [True]

    def dropped(self, data):
        if drops and data.startswith(protocol.M02_HEADER):
            drops.pop()
            sendall(self, data[:len(data) // 2])
            self.broken = True
            raise ConnectionResetError(errno.ECONNRESET, 'Connection reset by peer')
        return sendall(self, data)
    monkeypatch.setattr(transports.RfcommLink, 'sendall', dropped)


def test_600_dpi_is_refused(tmp_path, fake):
    client = _client(tmp_path, 'Phomemo/M02Pro')
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'phomemo-m02pro', 'print_type': 'text', 'text': TEXT, 'high_res': '1'})
    message = 'The Phomemo M02 Pro cannot print at 600 dpi, turn off 600 dpi printing'
    assert response.get_json() == {'success': False, 'message': message}
    assert message in refusals.MESSAGES
    # Named alike everywhere
    assert label_size_problem('phomemo40x30', 'Phomemo/M02Pro').endswith('cannot be printed on a Phomemo M02 Pro')


def test_only_its_printers_print_its_labels(tmp_path):
    client = _client(tmp_path, 'Phomemo/D30')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo40x30', 'print_type': 'text', 'text': TEXT})
    assert response.get_json()['success'] is False


def test_serial_port_prints_only_where_configured(tmp_path, monkeypatch):
    printer = Fake()
    monkeypatch.setattr(transports, 'SerialLink', _opening(lambda device: printer))
    client = make_client(tmp_path, model='Phomemo/T02', printer='serial:///dev/ttyACM0')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-m02', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '')
    assert printer.jobs()[0].startswith(protocol.M02_HEADER)
    # A request cannot send its bytes to another one, e.g. of a 3D printer,
    # nor to Jieli's serial port on USB, which other devices have too
    for device, model in (('serial:///dev/ttyACM1', 'Phomemo/T02'), ('usb://0x4c4a:0x4155', 'Phomemo/T02'),
                          ('usb://0x4c4a:0x4155', 'QL-800')):
        response = client.post('/labeldesigner/api/print', data={
            'label_size': 'phomemo-m02', 'print_type': 'text', 'text': TEXT, 'printer': device, 'model': model})
        assert response.get_json() == {'success': False, 'message': 'Unsupported printer'}


def test_request_naming_a_listed_printer_reads_nothing_of_usb(monkeypatch):
    from app.labeldesigner import routes

    def looked_up(device):
        raise AssertionError(f'looked up {device}')
    monkeypatch.setattr(devices, 'usb_ids', looked_up)
    assert routes._named_device('file:///dev/usb/lp0', [], 'file:///dev/usb/lp0') == 'file:///dev/usb/lp0'
    assert routes._named_device('Kitchen', [('Phomemo/T02', 'usb://0x4c4a:0x4155', 'Kitchen')], '') == 'usb://0x4c4a:0x4155'
    # Nor of one usblp holds, which is no serial port
    assert routes._named_device('file:///dev/usb/lp1', [], 'file:///dev/usb/lp0') == 'file:///dev/usb/lp1'


def test_same_paper_on_another_model():
    driver = phomemo.DRIVER
    assert driver.label_for('phomemo-m02', 'Phomemo/M02Pro') == 'phomemo-m02pro'
    assert driver.label_for('phomemo-m02pro', 'Phomemo/T02') == 'phomemo-m02'
    assert driver.label_for('phomemo40x30', 'Phomemo/M421') == 'phomemo40x30'
    assert driver.label_for('62', 'Phomemo/M110') == '62'
    assert tape.same_paper('phomemo-m02', 'Phomemo/M02Pro') == 'phomemo-m02pro'


def test_each_model_has_its_labels():
    takes = {model: tape.takes(model) for model in phomemo.MODELS}
    assert takes['Phomemo/M02'] == takes['Phomemo/T02'] == ['phomemo-m02']
    assert 'phomemo70x80' in takes['Phomemo/M220'] and 'phomemo70x80' not in takes['Phomemo/M110']
    assert 'phomemo102x152' in takes['Phomemo/M421'] and 'phomemo50' not in takes['Phomemo/M421']
    # Continuous paper ([PT] README.md:292)
    assert [model for model in phomemo.MODELS if 'phomemo50' in takes[model]] == ['Phomemo/M110', 'Phomemo/M120', 'Phomemo/M220']
    assert 'phomemo-d12x70' in takes['Phomemo/Q30'] and 'phomemo-d12x70' not in takes['Phomemo/D30']
    assert all(takes[model] for model in phomemo.MODELS)


@pytest.mark.parametrize('model, size', [('Phomemo/M110', 'phomemo40x30'), ('Phomemo/M220', 'phomemo40x30'),
                                         ('Phomemo/M421', 'phomemo102x152'), ('Phomemo/D30', 'phomemo-d12x40'),
                                         ('Phomemo/Q30', 'phomemo-d12x50'), ('Phomemo/M02Pro', 'phomemo-m02pro')])
def test_each_model_is_assumed_to_have_the_labels_its_source_starts_with(model, size):
    assert tape.assumed_size(model, '62') == size


def test_what_the_label_designer_offers():
    caps = phomemo.DRIVER.capabilities('Phomemo/M02Pro')
    assert (caps['qualities'], caps['cutter'], caps['model_shown'], caps['vendor']) == (['quality'], False, 'M02 Pro', 'Phomemo')
    # The end of a label drawn lying that leaves the printer first
    assert phomemo.DRIVER.capabilities('Phomemo/D30')['leaves_turned'] and not phomemo.DRIVER.capabilities('Phomemo/Q30')['leaves_turned']


def test_demo_printer_keeps_the_label_as_printed(tmp_path):
    client = make_client(tmp_path, model='Phomemo/D30', printer='simulation')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'phomemo-d12x40', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '')
    from app.labeldesigner import printer as simulator
    kept = [entry.path for entry in os.scandir(simulator.SIMULATED_LABELS_DIR) if entry.name.endswith('_phomemo_0.png')]
    with Image.open(kept[0]) as image:
        assert len(kept) == 1 and image.size == (96, 320)
