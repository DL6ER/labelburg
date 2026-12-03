"""The Nelko P21 on classic Bluetooth against a fake P21 on socket pairs:
its status, roll and battery, one connection kept for all of it, its job,
and the search finding it by its name."""
import errno
import re
import socket
import time
import types

import pytest

from app.labeldesigner import tape
from app.labeldesigner.drivers import devices, nelko, progress, transports
from app.labeldesigner.drivers.nelko import protocol
from app.labeldesigner.drivers.tspl import protocol as tspl
from tests.helpers import closed, closing_soon, make_client, outcome
from tests.printing.test_rfcomm_printers import DEVICE, MAC, STATUS, TEXT, OnBluetooth, Sockets

MODEL = 'Nelko/P21'
LABEL = {'label_size': 'nelko14x40', 'print_type': 'text', 'text': TEXT, 'print_count': '2'}
# The tag of a roll of 14 x 40 mm white labels with gaps, as a P21 told it
TAG = bytes.fromhex('000c011203000301121215280f0eed03')


class FakeP21:
    """What a P21 answers its requests with; a status byte, its tag and its
    battery level as two BCD digits. After each PRINT it tells for
    printing_for status requests that it prints, as the real one after one
    more request that tells the state before; a label sent meanwhile stalls
    it."""

    def __init__(self, status=0, tag=TAG, battery=b'\x75'):
        self.status, self.tag, self.battery = status, tag, battery
        self.asked, self.printing_for, self.starting, self.printing, self.stalled = 0, 0, 0, 0, False

    def heard(self, data: bytes) -> bytes:
        if data == protocol.STATUS:
            self.asked += 1
            if self.starting:
                self.starting -= 1
                return bytes([self.status])
            state = self.status | (tspl.PRINTING if self.printing else 0)
            self.printing = max(self.printing - 1, 0)
            return bytes([state])
        for word in re.findall(rb'SIZE|PRINT ', data):
            if word == b'SIZE':
                self.stalled |= self.starting + self.printing > 0
            elif self.printing_for:
                self.starting, self.printing = 1, self.printing_for
        return {protocol.ROLL: self.tag, protocol.BATTERY: b'BATTERY ' + self.battery + b'\x00\r\n'}.get(data, b'')


@pytest.fixture(autouse=True)
def afresh(monkeypatch):
    monkeypatch.setattr(devices, 'status_cache', {})
    monkeypatch.setattr(devices, '_unanswered', {})
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.3)
    monkeypatch.setattr(protocol, 'POLL', 0.01)
    monkeypatch.setattr(protocol, 'START_WAIT', 0.1)
    monkeypatch.setattr(progress, '_factors', {})
    yield
    for link in transports._kept.values():
        link.close()


@pytest.fixture
def p21(monkeypatch):
    fake = OnBluetooth(FakeP21())
    monkeypatch.setattr(transports, 'socket', Sockets(fake))
    return fake


def received(fake, ending: bytes) -> bytes:
    """What the kept connection received, once it holds ending."""
    deadline = time.monotonic() + 5
    while not (fake.received and ending in bytes(fake.received[-1])) and time.monotonic() < deadline:
        time.sleep(0.01)
    return bytes(fake.received[-1])


def test_p21_tells_its_roll_and_battery(p21):
    state = nelko.DRIVER.status(DEVICE, MODEL)
    assert (state['errors'], state['status_type'], state['path']) == ([], 'Reply to status request', DEVICE)
    assert (state['media_width'], state['media_length'], state['media_type']) == (14, 40, 'Die-cut labels')
    assert (state['battery'], state['battery_low']) == (75, False)
    # Over classic Bluetooth on channel 1
    assert set(p21.made) == {(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)}
    assert p21.addresses == [(MAC, 1)]


def test_p21_with_little_charge_left(p21):
    p21.printer.battery = b'\x15'
    assert (nelko.DRIVER.status(DEVICE, MODEL)['battery'], nelko.DRIVER.status(DEVICE, MODEL)['battery_low']) == (15, True)


@pytest.mark.parametrize('tag', [TAG[:-1] + b'\x00', bytes(16)])
def test_p21_roll_without_a_tag_that_holds_together_tells_no_size(p21, tag):
    p21.printer.tag = tag
    state = nelko.DRIVER.status(DEVICE, MODEL)
    assert (state['errors'], state['media_width'], state['media_length']) == ([], None, 0)


def test_p21_errors_as_tspl_tells_them(p21):
    p21.printer.status = 0x01
    state = nelko.DRIVER.status(DEVICE, MODEL)
    assert (state['errors'], state['status_type']) == (['The printhead is open'], 'Error occurred')


def test_p21_keeps_one_connection_for_status_and_jobs(tmp_path, p21):
    # It beeps when a connection opens and when it closes
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    nelko.DRIVER.ask_again(DEVICE)
    assert client.get(STATUS).get_json()['printers'][0]['media_width'] == 14
    response = client.post('/labeldesigner/api/print', data=LABEL)
    assert outcome(client, response) == ('printed', '')
    received(p21, b'PRINT 2\r\n')
    assert p21.addresses == [(MAC, 1)] and p21.closed == 0


def test_p21_copies_are_one_label_printed_that_many_times(tmp_path, p21):
    p21.printer.printing_for = 3
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    response = client.post('/labeldesigner/api/print', data=dict(LABEL, print_count='3'))
    assert outcome(client, response) == ('printed', '')
    job = received(p21, b'PRINT 3\r\n')
    assert job.count(b'SIZE') == 1 and job.count(b'BITMAP') == 1 and b'PRINT 1,1' not in job
    assert not p21.printer.stalled


def different_labels():
    """Two labels, one white and one black."""
    return [(tspl.label([bytes([dots]) * 12] * 284, 12, (14, 40), 5, 'gap'), 35.5) for dots in (0, 0xff)]


def test_p21_different_labels_are_sent_once_it_printed_the_one_before(p21):
    p21.printer.printing_for = 3
    queue = types.SimpleNamespace(device_specifier=DEVICE)
    assert nelko.DRIVER.send(queue, different_labels()) == ''
    job = received(p21, b'PRINT 1,1\r\n')
    assert job.count(b'SIZE') == 2 and job.count(b'PRINT 1,1\r\n') == 2
    assert not p21.printer.stalled


def test_p21_job_ends_once_its_last_label_is_printed(p21):
    p21.printer.printing_for = 3
    queue = types.SimpleNamespace(device_specifier=DEVICE)
    for _ in range(2):
        assert nelko.DRIVER.send(queue, different_labels()[:1]) == ''
        assert (p21.printer.starting, p21.printer.printing) == (0, 0)
    assert received(p21, b'PRINT 1,1\r\n').count(b'SIZE') == 2
    assert not p21.printer.stalled


def test_p21_that_runs_out_of_labels_is_sent_no_further_label(p21):
    queue = types.SimpleNamespace(device_specifier=DEVICE)
    heard = p21.printer.heard

    def ran_out(data):
        if b'PRINT ' in data:
            p21.printer.status = 0x04
        return heard(data)
    p21.printer.heard = ran_out
    assert nelko.DRIVER.send(queue, different_labels()) == 'No labels are in the printer'
    assert received(p21, b'PRINT 1,1\r\n').count(b'SIZE') == 1


def test_p21_that_keeps_printing_is_sent_no_further_label(p21, monkeypatch):
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.2)
    p21.printer.printing_for = 1000
    queue = types.SimpleNamespace(device_specifier=DEVICE)
    assert nelko.DRIVER.send(queue, different_labels()) == nelko.NO_ANSWER
    assert received(p21, b'PRINT 1,1\r\n').count(b'SIZE') == 1
    assert not p21.printer.stalled


def test_p21_job_is_tspl_on_its_label(tmp_path, p21):
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    response = client.post('/labeldesigner/api/print', data=dict(LABEL, print_count='1'))
    assert outcome(client, response) == ('printed', '')
    job = received(p21, b'PRINT 1,1\r\n')
    label = job[job.index(b'\r\nSIZE'):job.index(b'\r\nPRINT 1,1\r\n') + len(b'\r\nPRINT 1,1\r\n')]
    # 14 x 40 mm with gaps of 5 mm, printed on 96 x 284 dots
    assert label.startswith(b'\r\nSIZE 14 mm,40 mm\r\nGAP 5 mm,0 mm\r\nDIRECTION 0,0\r\n')
    head = b'BITMAP 0,0,12,284,0,'
    assert head in label
    assert len(label) == label.index(head) + len(head) + 12 * 284 + len(b'\r\nPRINT 1,1\r\n')


def test_p21_answers_its_status_before_any_label_byte(tmp_path, p21, monkeypatch):
    events = []
    status, sendall = protocol.status, transports.RfcommLink.sendall

    def answered(link):
        events.append(('answered', status(link)))
        return events[-1][1]

    def sent(self, data):
        if b'SIZE' in data:
            events.append(('label', len(data)))
        sendall(self, data)
    monkeypatch.setattr(protocol, 'status', answered)
    monkeypatch.setattr(transports.RfcommLink, 'sendall', sent)
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    response = client.post('/labeldesigner/api/print', data=dict(LABEL, print_count='1'))
    assert outcome(client, response) == ('printed', '')
    first = [name for name, _ in events].index('label')
    assert events[first - 1] == ('answered', 0)


def test_p21_that_does_not_answer_its_status_is_sent_no_label(tmp_path, p21):
    p21.printer.heard = lambda data: b''
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    response = client.post('/labeldesigner/api/print', data=LABEL)
    assert outcome(client, response)[0] == 'failed'
    assert not any(b'SIZE' in bytes(r) for r in p21.received)


def test_p21_with_an_error_is_sent_no_job(tmp_path, p21):
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    p21.printer.status = 0x04
    response = client.post('/labeldesigner/api/print', data=LABEL)
    assert outcome(client, response) == ('failed', 'No labels are in the printer')
    assert b'SIZE' not in received(p21, protocol.STATUS)


def test_p21_is_connected_again_once_it_dropped_the_connection(p21):
    nelko.DRIVER.status(DEVICE, MODEL)
    # Switched itself off and on again
    next(iter(transports._kept.values())).s.theirs.shutdown(socket.SHUT_RDWR)
    nelko.DRIVER.ask_again(DEVICE)
    assert nelko.DRIVER.status(DEVICE, MODEL)['errors'] == []
    assert p21.addresses == [(MAC, 1), (MAC, 1)]


def test_p21_job_after_the_connection_dropped_is_printed_over_a_new_one(tmp_path, p21):
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    client.get(STATUS)
    next(iter(transports._kept.values())).s.theirs.shutdown(socket.SHUT_RDWR)
    response = client.post('/labeldesigner/api/print', data=dict(LABEL, print_count='1'))
    assert outcome(client, response) == ('printed', '')
    assert received(p21, b'PRINT 1,1\r\n').count(b'PRINT 1,1\r\n') == 1
    assert p21.addresses == [(MAC, 1), (MAC, 1)]


def dropping_before_the_answer(monkeypatch):
    """The kept connection drops once as the job reads, as where the P21 was
    switched off and on and the kernel tells so only then."""
    recv, drops = transports.RfcommLink.recv, [True]

    def dropped(self, size):
        if drops:
            drops.pop()
            self.broken = True
            raise ConnectionResetError(errno.ECONNRESET, 'Connection reset by peer')
        return recv(self, size)
    monkeypatch.setattr(transports.RfcommLink, 'recv', dropped)


def test_p21_job_whose_connection_dropped_before_the_answer_is_printed_once(tmp_path, p21, monkeypatch):
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    dropping_before_the_answer(monkeypatch)
    response = client.post('/labeldesigner/api/print', data=dict(LABEL, print_count='1'))
    assert outcome(client, response) == ('printed', '')
    assert received(p21, b'PRINT 1,1\r\n').count(b'PRINT 1,1\r\n') == 1
    assert len(p21.addresses) == 2


def test_p21_job_that_dropped_midway_over_a_new_connection_is_not_sent_again(tmp_path, p21, monkeypatch):
    sendall, labels = transports.RfcommLink.sendall, []

    def dropping(self, data):
        if b'SIZE' in data:
            labels.append(data)
            self.broken = True
            raise ConnectionResetError(errno.ECONNRESET, 'Connection reset by peer')
        sendall(self, data)
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    dropping_before_the_answer(monkeypatch)
    monkeypatch.setattr(transports.RfcommLink, 'sendall', dropping)
    response = client.post('/labeldesigner/api/print', data=LABEL)
    state, message = outcome(client, response)
    assert state == 'failed' and message.startswith(devices.NOT_SENT)
    assert len(labels) == 1


def test_p21_that_is_off_is_not_paged_again(tmp_path, p21):
    p21.error = errno.EHOSTDOWN
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    for _ in range(3):
        assert client.get(STATUS).get_json()['printers'][0]['errors'] == ['The printer cannot be reached']
    assert len(p21.addresses) == 1


def test_p21_that_does_not_answer(p21):
    p21.printer.heard = lambda data: b''
    with pytest.raises(protocol.NoAnswer):
        nelko.DRIVER.status(DEVICE, MODEL)


def test_p21_keeps_its_connection_and_is_followed_unless_it_saves_energy(monkeypatch):
    assert nelko.DRIVER.keeps_connection(DEVICE, MODEL) and nelko.DRIVER.followed(DEVICE, MODEL)
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    assert not nelko.DRIVER.followed(DEVICE, MODEL)


def test_only_the_label_designer_following_the_p21_asks_it(tmp_path, p21):
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    client.get(STATUS)
    # The refresh of a label designer tells its last answer
    for _ in range(3):
        assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    assert p21.printer.asked == 1
    client.get(f'{STATUS}?printer={DEVICE}')
    assert p21.printer.asked == 2


def test_p21_connection_closes_once_unused(p21, monkeypatch):
    # So that the app of its maker can connect
    monkeypatch.setattr(transports, 'KEEP_UNUSED', 0.1)
    nelko.DRIVER.status(DEVICE, MODEL)
    assert p21.closed == 0
    deadline = time.monotonic() + 5
    while p21.closed == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert p21.closed == 1 and transports._kept == {}


def test_p21_that_saves_energy_is_connected_for_each_use(p21, monkeypatch):
    closing_soon(monkeypatch)
    monkeypatch.setattr(devices, 'saving_energy', frozenset({devices.lock_key(DEVICE)}))
    nelko.DRIVER.status(DEVICE, MODEL)
    assert closed(p21, 1)
    nelko.DRIVER.ask_again(DEVICE)
    nelko.DRIVER.status(DEVICE, MODEL)
    assert closed(p21, 2) and p21.addresses == [(MAC, 1), (MAC, 1)]


@pytest.mark.parametrize('name, found', [('P21', True), ('P21_1234', True), ('P210', False), ('B1-123', False)])
def test_p21_is_found_on_bluetooth_le_by_its_name(name, found):
    device = {'address': MAC, 'name': name, 'le': True}
    assert nelko.DRIVER.found_on_bluetooth(device) == ((DEVICE, MODEL) if found else None)


def test_p21_job_that_dropped_midway_is_not_sent_again(tmp_path, p21, monkeypatch):
    sendall = transports.RfcommLink.sendall
    labels = []

    def dropping(self, data):
        if b'SIZE' in data:
            labels.append(data)
            self.broken = True
            raise ConnectionResetError(errno.ECONNRESET, 'Connection reset by peer')
        sendall(self, data)
    monkeypatch.setattr(transports.RfcommLink, 'sendall', dropping)
    client = make_client(tmp_path, model=MODEL, printer=DEVICE)
    assert client.get(STATUS).get_json()['printers'][0]['errors'] == []
    response = client.post('/labeldesigner/api/print', data=LABEL)
    state, message = outcome(client, response)
    # It may have printed a part
    assert state == 'failed' and message.startswith(devices.NOT_SENT)
    # Dropped after the status answer: tried once, over no new connection
    assert len(labels) == 1 and len(p21.addresses) == 1


def test_p21_roll_is_the_label_size_in_the_printer(p21):
    state = nelko.DRIVER.status(DEVICE, MODEL)
    t = tape.in_printer(state, MODEL, '', '62')
    assert (t.id, t.assumed) == ('nelko14x40', False)
