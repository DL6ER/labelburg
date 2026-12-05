"""The PUQU Q00 (also the Reekon P1 Tagger): its protocol against a fake printer in
place of the Bluetooth LE connection, and printing and status through the label
designer."""
import errno
import json
import socket
import struct
import threading
import time

import pytest

from app.labeldesigner import tape
from app.labeldesigner.drivers import devices, progress, puqu, transports
from app.labeldesigner.drivers.puqu import protocol
from app.labeldesigner.label import LabelOrientation
from tests.helpers import closing_soon, make_client, outcome
from tests.printing.test_niimbot_ble import LePrinter, uuid16

DEVICE = 'bt://CD:AC:BB:0F:CB:36'
TEXT = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'OK', 'size': '60'}])


def reply(flags=0):
    # A state reply: its flags, the darkness in the top bits of the next byte
    return bytes([0x3a, flags, 0x54, 0, 60, 60, 0, 0x0a])


class FakePrinter:
    """Answers each state query with the next of its answers, the last one
    again once they are used up. After the rows of a label it tells the
    next of its reports on its own, if it has one."""

    def __init__(self, answers=(), reports=(), endless=b''):
        self.answers, self.reports, self.endless = list(answers) or [reply()], list(reports), endless
        self.sent, self.connected, self.pending = [], [], b''

    def __call__(self, device):
        self.connected.append(device)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, timeout):
        pass

    def sendall(self, data):
        self.sent.append(data)
        if data == protocol.STATE_QUERY:
            self.pending += self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        elif data[:1] != b'\x3a' and self.reports:
            self.pending += self.reports.pop(0)

    def recv(self, size):
        # A printer that keeps telling that it prints
        data, self.pending = self.pending or self.endless, b''
        return data

    def queries(self):
        return self.sent.count(protocol.STATE_QUERY)

    def headers(self):
        return [data for data in self.sent if data[:1] == b'\x3a' and data != protocol.STATE_QUERY]


@pytest.fixture(autouse=True)
def answered(monkeypatch):
    # Printers that did not answer in another test are looked for again
    monkeypatch.setattr(devices, '_unanswered', {})


@pytest.fixture
def fake(monkeypatch):
    def install(answers=(), reports=(), endless=b''):
        printer = FakePrinter(answers, reports, endless)
        monkeypatch.setattr(protocol, 'connect', printer)
        for name in ('PRINT_WAIT', 'SECONDS_PER_MM', 'LABEL_WAIT', 'ANSWER_WAIT', 'HEADER_PAUSE', 'QUIET'):
            monkeypatch.setattr(protocol, name, 0.01)
        return printer
    return install


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path, model='PUQU/Q00', printer=DEVICE)


def test_rows_are_compressed():
    # Bytes as the script printed them that this driver came from
    assert protocol.compress([[0] * 400]) == bytes([0x3c, 1, 0, 0, 50])
    row = [1] + [0] * 399
    assert protocol.compress([row, row]) == bytes([0x3c, 2, 0, 0, 49, 0x80])
    # A row with dots in its middle only
    row = [0] * 16 + [1] * 8 + [0] * 16
    assert protocol.compress([row]) == bytes([0x3c, 1, 0, 2, 2, 0xff])


def test_label_header_tells_its_size():
    data = protocol.label_data([[0] * 384] * 240)
    assert data[:8] == bytes([0x3a, 48, 240, 0, 5, 0, 0, 5])
    assert data[8:] == bytes([0x3c, 240, 0, 0, 48])


def test_state_replies_and_their_errors():
    received = b'\x00\x3a' + reply(protocol.NO_PAPER | protocol.COVER_OPEN) + reply()
    assert protocol.replies(received) == [reply(protocol.NO_PAPER | protocol.COVER_OPEN), reply()]
    assert protocol.errors(reply(protocol.NO_PAPER | protocol.COVER_OPEN)) == [
        'The printer has no labels', 'The cover of the printer is open']
    # A low battery still prints
    assert protocol.errors(reply(protocol.LOW_BATTERY)) == []


class _Label:
    label_content = None

    def __init__(self, image, orientation=LabelOrientation.STANDARD):
        self.image, self.label_orientation = image, orientation

    def generate(self):
        return self.image


def test_rows_lie_across_the_printhead():
    from PIL import Image
    image = Image.new('RGB', (320, 240), 'white')
    image.putpixel((0, 0), (0, 0, 0))
    _, rows = puqu.label_rows(_Label(image), 'puqu40x30')
    # The 40 mm label lies 1 mm from the left of the printhead
    assert (len(rows), len(rows[0])) == (240, protocol.HEAD)
    assert rows[0].index(1) == 8
    # Rotated labels are turned across the printhead
    _, rows = puqu.label_rows(_Label(Image.new('RGB', (240, 384), 'white'), LabelOrientation.ROTATED), 'puqu50x30')
    assert (len(rows), len(rows[0])) == (240, protocol.HEAD)


def test_labels_longer_than_wide_are_turned_across_the_printhead():
    # The label designer draws a 50 x 80 mm label lying, 640 x 384 dots: it
    # was sent as 384 rows of its first 384 dots, its middle off to a side
    from PIL import Image
    image = Image.new('RGB', (640, 384), 'white')
    image.putpixel((320, 192), (0, 0, 0))
    _, rows = puqu.label_rows(_Label(image), 'puqu50x80')
    assert (len(rows), len(rows[0])) == (640, protocol.HEAD)
    dots = [(y, row.index(1)) for y, row in enumerate(rows) if 1 in row]
    assert len(dots) == 1 and abs(dots[0][0] - 320) <= 1 and abs(dots[0][1] - 192) <= 1


def test_labels_are_printed_one_after_the_other(client, fake):
    # A printer that tells nothing on its own is asked once per label, after it
    printer = fake()
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    header = bytes([0x3a, 48, 240, 0])
    kinds = ['query' if data == protocol.STATE_QUERY else 'header' if data[:4] == header else 'rows' for data in printer.sent]
    assert kinds == ['header', 'rows', 'query', 'header', 'rows', 'query']
    assert printer.connected == [DEVICE]


def test_labels_are_counted_while_printing(client, fake):
    # Noted at the start of each label
    printer, seen = fake(), []
    send = printer.sendall
    printer.sendall = lambda data: (data[:4] == bytes([0x3a, 48, 240, 0]) and seen.append(progress.state(DEVICE))) or send(data)
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    assert [(state['label'], state['labels']) for state in seen] == [(1, 2), (2, 2)]
    assert all(state['seconds_left'] >= 0 for state in seen)
    assert progress.state(DEVICE) is None


def test_printer_is_asked_once_it_is_quiet(client, fake):
    # A state query while it prints is taken for an empty label, a Q00 fed
    # one for each. A Reekon P1L told that it prints every 0.2 s, then nothing.
    printing = reply(protocol.PRINTING) * 3
    printer = fake(reports=[printing, printing])
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    kinds = ['query' if data == protocol.STATE_QUERY else 'label' for data in printer.sent]
    assert kinds == ['label', 'label', 'query', 'label', 'label', 'query']


def test_printer_that_keeps_printing_is_not_asked(client, fake, monkeypatch):
    printer = fake(endless=reply(protocol.PRINTING))
    # A test thread held up between two reads must not look like a quiet printer
    monkeypatch.setattr(protocol, 'QUIET', 1)
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('failed', 'The printer did not tell that it printed the label')
    assert len(printer.headers()) == 1 and printer.queries() == 0


def test_error_while_printing_stops_the_job(client, fake):
    printer = fake(reports=[reply(protocol.NO_PAPER)])
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('failed', 'The printer has no labels')
    assert len(printer.headers()) == 1


def test_printer_that_does_not_answer_after_a_label(client, fake):
    printer = fake(answers=[b''])
    response = client.post('/labeldesigner/api/print', data={'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('failed', 'The printer does not answer')
    assert printer.queries() == 1


def test_printer_that_is_off(client, monkeypatch):
    def unreachable(device):
        raise OSError(112, 'Host is down')
    monkeypatch.setattr(protocol, 'connect', unreachable)
    response = client.post('/labeldesigner/api/print', data={'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response)[0] == 'failed'


def test_status_through_the_label_designer(client, fake):
    fake(answers=[reply(protocol.COVER_OPEN)])
    printer_ = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert (printer_['model'], printer_['path']) == ('PUQU/Q00', DEVICE)
    assert printer_['errors'] == ['The cover of the printer is open']


def test_status_waits_for_a_search_of_classic_bluetooth_before_it_locks_the_printer(client, fake):
    # Linux holds a connection on Bluetooth LE until the search ends, a job
    # waits for the lock meanwhile
    printer_ = fake()
    devices.classic_search.set()
    asked = threading.Thread(target=lambda: client.get('/labeldesigner/api/printer_status'), daemon=True)
    try:
        asked.start()
        time.sleep(0.3)
        with devices.device_lock(DEVICE, timeout=0) as acquired:
            assert acquired and printer_.connected == []
    finally:
        devices.classic_search.clear()
    asked.join(5)
    assert printer_.connected == [DEVICE]


def test_600_dpi_is_refused(client, fake):
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT, 'high_res': '1'})
    assert response.get_json() == {'success': False, 'message': 'The PUQU Q00 cannot print at 600 dpi, turn off 600 dpi printing'}


def test_only_its_printers_print_its_labels(client):
    response = client.post('/labeldesigner/api/print', data={
        'label_size': '62', 'print_type': 'text', 'text': TEXT})
    assert response.get_json()['success'] is False


def test_printer_that_is_off_is_not_looked_for_at_every_status_query(client, monkeypatch):
    # Looking for two that had switched themselves off kept the radio of a
    # Raspberry Pi 3B busy, its Wi-Fi slowed down to seconds
    calls = []

    def unreachable(device):
        calls.append(device)
        raise OSError(112, 'Host is down')
    monkeypatch.setattr(protocol, 'connect', unreachable)
    for _ in range(3):
        printer_ = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
        assert printer_['errors'] == ['The printer cannot be reached']
    assert calls == [DEVICE]
    # A print looks for it all the same, and "Look for printers"
    client.post('/labeldesigner/api/print', data={'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT})
    assert len(calls) == 2
    client.get('/labeldesigner/api/printer_status?look=1')
    assert len(calls) == 3


def test_printer_that_is_off_does_not_pile_up_tracebacks(client, monkeypatch):
    # The same error is raised at every status query, its traceback grew by
    # each of them
    import traceback

    def unreachable(device):
        raise OSError(112, 'Host is down')
    monkeypatch.setattr(protocol, 'connect', unreachable)

    def frames():
        client.get('/labeldesigner/api/printer_status')
        return len(traceback.extract_tb(devices.unanswered_before(DEVICE).__traceback__))
    frames()
    second = frames()
    assert [frames() for _ in range(3)] == [second] * 3


def test_printer_that_answers_again_is_asked_again(client, fake, monkeypatch):
    devices.note_answer(DEVICE, OSError(112, 'Host is down'))
    printer = fake()
    assert outcome(client, client.post('/labeldesigner/api/print', data={
        'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT})) == ('printed', '')
    assert client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]['errors'] == []
    assert len(printer.connected) == 2


def test_printer_that_gives_no_state_reply_does_not_answer(client, fake):
    # E.g. switched off while its link over RFCOMM is not dropped yet
    fake(answers=[b''])
    assert client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]['errors'] == ['The printer does not answer']


def test_printer_that_took_too_long_once_is_asked_again(client, monkeypatch):
    # Only a printer that was not found is left alone, a Q00 that was on
    # looked off after one status query that took too long
    calls = []

    def slow(device):
        calls.append(device)
        raise TimeoutError('timed out')
    monkeypatch.setattr(protocol, 'connect', slow)
    for _ in range(2):
        assert client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]['errors'] == ['The printer does not answer']
    assert len(calls) == 2


@pytest.mark.parametrize('name, found', [('P1L-243561(BLE)', True), ('Q00-Q233117996(BLE)', True), ('Q1-12345', False),
                                         ('AQ20-12345', False), ('B1-H123', False), ('Q100', False)])
def test_found_on_bluetooth_le_by_name(name, found):
    device = {'address': 'CD:AC:BB:0F:CB:36', 'name': name, 'le': True, 'services': []}
    assert puqu.DRIVER.found_on_bluetooth(device) == (('bt://CD:AC:BB:0F:CB:36', 'PUQU/Q00') if found else None)


def rfcomm_pair(monkeypatch):
    """The printer's end of each connection transports.rfcomm() opens."""
    printers = []

    def opened(device, channel):
        ours, theirs = socket.socketpair()
        printers.append((device, channel, theirs))
        return ours
    monkeypatch.setattr(transports, 'rfcomm', opened)
    return printers


def test_an_address_with_a_channel_keeps_its_rfcomm_link(monkeypatch):
    printers = rfcomm_pair(monkeypatch)
    for _ in range(2):
        with protocol.connect(f'{DEVICE}/2') as s:
            s.sendall(bytes(400))
    assert [(device, channel) for device, channel, _ in printers] == [(f'{DEVICE}/2', 2)]
    printers[0][2].settimeout(1)
    assert len(printers[0][2].recv(1000)) == 800


def test_an_rfcomm_link_is_closed_soon_after_its_use_where_the_printer_saves_energy(monkeypatch):
    closing_soon(monkeypatch)
    printers = rfcomm_pair(monkeypatch)
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(f'{DEVICE}/2')}))
    # e.g. a print asks the printer, then sends its job
    for _ in range(2):
        with protocol.connect(f'{DEVICE}/2') as s:
            s.sendall(bytes(400))
    assert len(printers) == 1
    # Closed: the printer reads its end to the close
    printers[0][2].settimeout(1)
    received = b''
    while data := printers[0][2].recv(1000):
        received += data
    assert len(received) == 800


@pytest.mark.parametrize('device', [DEVICE, f'{DEVICE}/2'])
def test_a_printer_on_bluetooth_keeps_its_connection_and_is_followed_unless_it_saves_energy(monkeypatch, device):
    assert puqu.DRIVER.keeps_connection(device, 'PUQU/Q00')
    assert puqu.DRIVER.followed(device, 'PUQU/Q00')
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(device)}))
    assert not puqu.DRIVER.followed(device, 'PUQU/Q00')


def test_only_the_label_designer_following_it_asks_the_printer(client, fake):
    printer = fake()
    status = '/labeldesigner/api/printer_status'
    client.get(status)
    # The 20 s refresh of a label designer tells its last answer
    for _ in range(3):
        assert client.get(status).get_json()['printers'][0]['errors'] == []
    assert printer.queries() == 1
    # The one in front following it asks it
    client.get(f'{status}?printer={DEVICE}')
    assert printer.queries() == 2


def test_a_printer_that_saves_energy_is_asked_only_when_looking_and_after_printing(tmp_path, fake):
    # Its settings in a folder of its own, not kept for other tests
    client = make_client(tmp_path, empty_repo=True, model='PUQU/Q00', printer=DEVICE)
    printer = fake()
    assert client.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'}).status_code == 200
    status = '/labeldesigner/api/printer_status'
    for query in ('', f'?printer={DEVICE}', f'?printer={DEVICE}'):
        client.get(status + query)
    assert printer.queries() == 1
    client.get(status + '?look=1')
    assert printer.queries() == 2
    response = client.post('/labeldesigner/api/print', data={'label_size': 'puqu50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '')
    asked = printer.queries()
    client.get(f'{status}?printer={DEVICE}')
    assert printer.queries() == asked + 1


def test_a_followed_printer_switched_on_again_is_found_without_looking(client, fake, monkeypatch):
    printer = fake()
    off = [True]

    def switched(device):
        if off[0]:
            raise OSError(errno.EHOSTDOWN, 'Host is down')
        return printer(device)
    monkeypatch.setattr(protocol, 'connect', switched)
    followed = f'/labeldesigner/api/printer_status?printer={DEVICE}'
    unreached = client.get(followed).get_json()['printers'][0]['errors']
    off[0] = False
    assert unreached and client.get(followed).get_json()['printers'][0]['errors'] == unreached
    assert printer.connected == []
    # Asked again a while later
    monkeypatch.setattr(devices, 'ASK_AGAIN', 0)
    assert client.get(followed).get_json()['printers'][0]['errors'] == [] and len(printer.connected) == 1


def test_a_report_told_meanwhile_is_not_taken_as_the_answer(monkeypatch):
    class Told(FakePrinter):
        # What was told is read before the answer to the query
        def __init__(self):
            super().__init__([reply()])
            self.waiting = [reply(protocol.COVER_OPEN)]

        def sendall(self, data):
            self.sent.append(data)
            if data == protocol.STATE_QUERY:
                self.waiting.append(self.answers[0])

        def recv(self, size):
            return self.waiting.pop(0) if self.waiting else b''
    printer = Told()
    monkeypatch.setattr(protocol, 'connect', printer)
    monkeypatch.setattr(protocol, 'DRAIN_WAIT', 0.05)
    assert protocol.get_state(DEVICE) == reply()


class LePuqu(LePrinter):
    """A Q00 on Bluetooth LE: written to ae01, answering with the
    notifications of ae02, both declared with 16-bit UUIDs."""

    def __init__(self):
        super().__init__(None, value=0x000f, mtu=247)
        self.declarations = [(0x0002, 0x20, 0x0003, uuid16(0x2a05)), (0x000c, 0x04, 0x000d, uuid16(0xae01)),
                             (0x000e, 0x10, 0x000f, uuid16(0xae02))]

    def send(self, pdu):
        if pdu[0] != 0x52:
            return super().send(pdu)
        self.sent.append(pdu)
        assert struct.unpack_from('<H', pdu, 1)[0] == 0x000d
        if pdu[3:] == protocol.STATE_QUERY and self.notifying:
            self.incoming.append(bytes([0x1b]) + struct.pack('<H', self.value) + reply())
        return len(pdu)


def test_connection_on_bluetooth_le(monkeypatch):
    peer = LePuqu()
    monkeypatch.setattr(transports.socket, 'socket', peer)
    monkeypatch.setattr(transports, '_kept', {})
    with protocol.connect(DEVICE) as s:
        s.sendall(bytes(400))
        s.sendall(protocol.STATE_QUERY)
        assert protocol._answer(s) == [reply()]
    # Written to ae01 in pieces of 180 bytes, the query on its own
    assert [len(pdu) - 3 for pdu in peer.sent if pdu[0] == 0x52] == [180, 180, 40, 8]
    # Given back, kept for the next use
    assert not transports._kept[devices.lock_key(DEVICE)].busy


@pytest.mark.parametrize('model', ['PUQU/Q1', 'PUQU/AQ20'])
def test_other_models_print_as_the_q00(tmp_path, fake, model):
    # The same printhead and protocol: the same labels and bytes
    printer = fake()
    client = make_client(tmp_path, model=model, printer=DEVICE)
    response = client.post('/labeldesigner/api/print', data={
        'label_size': 'puqu40x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(client, response) == ('printed', '')
    assert printer.headers()[0][:4] == bytes([0x3a, 48, 240, 0])


@pytest.mark.parametrize('model', ['PUQU/Q1', 'PUQU/AQ20'])
def test_other_models_are_offered_the_labels_of_the_q00(model):
    assert tape.takes(model) == tape.takes('PUQU/Q00')
