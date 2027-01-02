"""Sending a job to a USB printer: long labels, several labels, errors and
printers that do not answer. The clock is a fake one, a job of minutes
takes no time."""

import json
import threading

import pytest
from PIL import Image

from app.labeldesigner.drivers import backends, devices, progress
from app.labeldesigner.drivers.brother import usb
from app.labeldesigner.drivers.brother.commands import Raster
from app.labeldesigner.drivers.brother.raster import convert
from tests.helpers import EXAMPLE_FORMDATA, make_client, outcome, without_status

REPLY, COMPLETED, PHASE_CHANGE, ERROR = 0x00, 0x01, 0x06, 0x02
PRINTING, WAITING = 0x01, 0x00
TEXT = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'Shelf', 'size': '40'}])


def status(kind, phase=WAITING, error=0, width=62):
    """A status message of a QL-800 with endless labels, 62 mm by default."""
    packet = bytearray(32)
    packet[0:5] = b'\x80\x20\x42\x34\x38'
    packet[9], packet[10], packet[11], packet[18], packet[19] = error, width, 0x0A, kind, phase
    return bytes(packet)


def page(printing_seconds=0.0):
    """The messages of a page: printing, then after printing_seconds
    completed and waiting to receive."""
    return [(0, status(PHASE_CHANGE, PRINTING)), (printing_seconds, status(COMPLETED)), (0, status(PHASE_CHANGE, WAITING))]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    time = monotonic


class FakePrinter:
    """Answers a job with messages, each after the given seconds of silence
    once the job was written. writing_seconds: how long the write takes,
    e.g. a label printed while it is received."""

    def __init__(self, clock, messages, writing_seconds=0.0, left_over=b''):
        self.clock, self.messages, self.writing_seconds = clock, list(messages), writing_seconds
        self.unread = left_over
        self.written = b''
        self.due = None
        self.released = False

    def write(self, data):
        self.written += data
        self.clock.sleep(self.writing_seconds)
        self.due = self.clock.now

    def read(self, length=32):
        if not self.unread and self.due is not None and self.messages and self.clock.now >= self.due + self.messages[0][0]:
            delay, message = self.messages.pop(0)
            self.due += delay
            self.unread = message
        data, self.unread = self.unread[:length], self.unread[length:]
        return data

    def dispose(self):
        self.released = True


class QL700(FakePrinter):
    """Takes a job only as fast as it prints it, one label with each write.
    Each label begins with two messages, and of those not read meanwhile it
    keeps two, the others are lost. The last label is printed once the job
    is written, and reported completed."""

    def __init__(self, clock, labels):
        super().__init__(clock, [(0, status(REPLY)), (0, status(PHASE_CHANGE, PRINTING)),
                                 (0.5, status(COMPLETED)), (0, status(PHASE_CHANGE, WAITING))])
        self.labels, self.pending, self.lock = labels, [], threading.Lock()

    def write(self, data):
        if len(self.written) + len(data) >= self.labels:
            super().write(data)
            return
        self.written += data
        with self.lock:
            self.pending = (self.pending + [status(REPLY), status(PHASE_CHANGE, PRINTING)])[:2]
        # Printing the label takes a while, messages read meanwhile are not lost
        for _ in range(100):
            with self.lock:
                if not self.pending:
                    break
            threading.Event().wait(0.005)

    def read(self, length=32):
        with self.lock:
            if self.pending:
                return self.pending.pop(0)
        return super().read(length)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(usb, 'time', clock)
    return clock


def send(monkeypatch, fake, page_lengths, data=b'job'):
    monkeypatch.setattr(usb, 'get_printer', lambda device: fake)
    info = usb.send_job(data, 'file:///dev/usb/lp0', page_lengths)
    assert fake.released
    return info


def test_a_printed_job_ends_the_rest_after_a_status_request_not_taken(clock, monkeypatch):
    # Over a link given up, see usb._not_taken(): the printer takes requests again
    monkeypatch.setitem(usb._unanswered, '/dev/usb/lp0', 0)
    monkeypatch.setitem(usb._asked, '/dev/usb/lp0', clock.now)
    assert usb._resting('/dev/usb/lp0')
    assert send(monkeypatch, FakePrinter(clock, page()), [100])['did_print']
    assert not usb._resting('/dev/usb/lp0')


def test_label_printed_while_it_is_received_for_a_minute(clock, monkeypatch):
    # The printer prints while it receives the label, the write took longer
    # than the 10 s brother_ql waited: it was not confirmed
    fake = FakePrinter(clock, page(), writing_seconds=60)
    info = send(monkeypatch, fake, [9000])
    assert (info['did_print'], info['ready_for_next_job']) == (True, True)


def test_long_label_printed_after_it_was_received(clock, monkeypatch):
    # A printer that prints after receiving: a 2 m label takes 50 s at
    # 40 mm/s, silent meanwhile
    fake = FakePrinter(clock, page(printing_seconds=50))
    start = clock.now
    info = send(monkeypatch, fake, [2000])
    assert (info['did_print'], info['ready_for_next_job']) == (True, True)
    assert clock.now - start == pytest.approx(50, abs=0.1)


class PageByPage(FakePrinter):
    """Prints a page once it was written, and hangs without telling why
    where it gets the next one before it waits to receive it, as a
    PT-P710BT. fails_at: the label it does not print."""

    def __init__(self, clock, fails_at=None):
        super().__init__(clock, [])
        self.pages, self.fails_at = [], fails_at

    def write(self, data):
        busy = bool(self.messages or self.unread)
        super().write(data)
        self.pages.append(data)
        hangs = busy or len(self.pages) == self.fails_at
        self.messages = [(0, status(PHASE_CHANGE, PRINTING)), (1, status(ERROR, PRINTING))] if hangs else page(1)


def labels_of(model, labels):
    raster = Raster(model)
    convert(raster, [Image.new('1', (50, 162), 1)] * labels, 'pt9', rotate=0, compress=True)
    return raster


def send_pages(monkeypatch, fake, raster):
    monkeypatch.setattr(usb, 'get_printer', lambda device: fake)
    return usb.send_job(bytes(raster.data), 'usb://0x04f9:0x20af', raster.page_lengths, page_ends=raster.page_ends)


def test_pt_p710bt_gets_the_next_page_once_it_waits_for_it(clock, monkeypatch):
    fake, raster = PageByPage(clock), labels_of('PT-P710BT', 7)
    info = send_pages(monkeypatch, fake, raster)
    assert (info['did_print'], info['ready_for_next_job'], info['confirmed']) == (True, True, 7)
    assert b''.join(fake.pages) == raster.data and [sent[-1] for sent in fake.pages] == [0x0C] * 6 + [0x1A]
    # No status request while it prints
    assert [sent.count(b'\x1biS') for sent in fake.pages] == [1] + [0] * 6


def test_no_further_page_is_sent_to_a_printer_that_hangs(clock, monkeypatch):
    fake = PageByPage(clock, fails_at=3)
    info = send_pages(monkeypatch, fake, labels_of('PT-P710BT', 5))
    assert len(fake.pages) == 3 and not info['did_print']
    assert usb.print_failure(info) == 'The printer confirmed 2 of 5 labels, check whether the others were printed'


@pytest.mark.parametrize('model', ['PT-E550W', 'PT-P700', 'PT-P750W'])
def test_other_printers_get_the_job_at_once(clock, monkeypatch, model):
    raster = labels_of(model, 3)
    assert raster.page_ends == [] and raster.data.count(b'\x1biS') == 3
    fake = FakePrinter(clock, page() * 3)
    writes = []
    monkeypatch.setattr(fake, 'write', lambda data, write=fake.write: (writes.append(data), write(data)))
    assert send_pages(monkeypatch, fake, raster)['did_print'] and writes == [raster.data]


def test_silence_is_given_up_after_the_time_a_page_takes(clock, monkeypatch):
    # A 5 cm label printing for a minute: the printer hangs
    fake = FakePrinter(clock, page(printing_seconds=60))
    start = clock.now
    info = send(monkeypatch, fake, [50])
    assert not info['did_print']
    assert clock.now - start == pytest.approx(usb.STATUS_WAIT + 50 / usb.SLOWEST_PRINT_SPEED, abs=0.1)
    assert usb.print_failure(info) == 'The printer did not confirm that the label was printed (last status: Phase change, Printing state)'


def test_printer_that_does_not_answer(clock, monkeypatch):
    fake = FakePrinter(clock, [])
    start = clock.now
    info = send(monkeypatch, fake, [100])
    assert clock.now - start == pytest.approx(usb.STATUS_WAIT + 100 / usb.SLOWEST_PRINT_SPEED, abs=0.1)
    assert usb.print_failure(info) == 'The printer did not answer after receiving the label, check whether it was printed'


def test_error_while_printing(clock, monkeypatch):
    # Error information 2, bit 0: "Replace media error"
    fake = FakePrinter(clock, [(0, status(PHASE_CHANGE, PRINTING)), (5, status(ERROR, error=0x01)), (0, status(COMPLETED))])
    info = send(monkeypatch, fake, [100])
    assert not info['did_print']
    assert usb.print_failure(info) == 'The printer reports: The loaded labels do not fit the job'


def cover_opened(closed_after):
    """The messages of a QL-1100 that got a job with the cover open, as
    recorded: the error, printing with it, and the label once the cover is
    closed after closed_after seconds."""
    return [(0, status(ERROR, error=0x10)), (0, status(PHASE_CHANGE, PRINTING, error=0x10)),
            (closed_after, status(COMPLETED)), (0, status(PHASE_CHANGE, WAITING))]


def test_job_waits_while_the_cover_is_open(clock, monkeypatch):
    # The printer keeps the job and prints it once the cover is closed
    monkeypatch.setattr(devices, 'status_cache', {})
    monkeypatch.setattr(progress, '_jobs', {})
    progress.start('file:///dev/usb/lp0', [50], (50, 1))
    fake = FakePrinter(clock, cover_opened(closed_after=300))
    seen, read = [], fake.read

    def reading(length=32):
        seen.append(progress.state('file:///dev/usb/lp0'))
        return read(length)
    fake.read = reading
    start = clock.now
    info = send(monkeypatch, fake, [50])
    assert (info['did_print'], info['ready_for_next_job']) == (True, True)
    assert clock.now - start == pytest.approx(300, abs=0.1)
    assert {'labels': 1, 'label': 1, 'stage': 'The cover is open', 'waiting': True} in seen
    assert devices.status_cache['/dev/usb/lp0']['errors'] == []


def test_cover_left_open_is_given_up(clock, monkeypatch):
    monkeypatch.setattr(devices, 'status_cache', {})
    fake = FakePrinter(clock, cover_opened(closed_after=3600))
    start = clock.now
    info = send(monkeypatch, fake, [50])
    assert not info['did_print']
    assert clock.now - start == pytest.approx(usb.KEPT_WAIT + usb.STATUS_WAIT + 50 / usb.SLOWEST_PRINT_SPEED, abs=0.1)
    assert usb.print_failure(info) == ('The printer reports: The cover is open. '
                                       'The label prints once the cover is closed, do not print it again')
    # Held until the cover is closed, also as told while printing
    assert usb._held_error('/dev/usb/lp0')['errors'] == ['The cover is open']


def test_every_label_of_a_job_is_confirmed(clock, monkeypatch):
    # brother_ql stopped at the first label, the messages of the others were
    # left for the next job
    fake = FakePrinter(clock, page(20) + page(20) + page(20))
    info = send(monkeypatch, fake, [500, 500, 500])
    assert (info['did_print'], info['ready_for_next_job'], info['confirmed']) == (True, True, 3)
    assert fake.messages == [] and fake.unread == b''


# Read from a QL-800: one label of 80 mm, and two of 30 mm in one job, of
# which only the last one is reported completed, as by a QL-1100
QL800_ONE_LABEL = [(0, '802042343830000000003e0a0000150000000000000000000001000000000000'),
                   (0, '802042343830000000003e0a0000150000000601000000000001000000000000'),
                   (1.32, '802042343830000000003e0a0000150000000101000000000001000000000000'),
                   (0, '802042343830000000003e0a0000150000000600000000000001000000000000')]
QL800_TWO_LABELS = [(0, '802042343830000000003e0a0000150000000000000000000001000000000000'),
                    (0, '802042343830000000003e0a0000150000000601000000000001000000000000'),
                    (0.85, '802042343830000000003e0a0000150000000000000000000001000000000000'),
                    (0, '802042343830000000003e0a0000150000000601000000000001000000000000'),
                    (1.96, '802042343830000000003e0a0000150000000101000000000001000000000000'),
                    (0, '802042343830000000003e0a0000150000000600000000000001000000000000')]
QL1100_TWO_LABELS = [(0, '80204234433000000000680a0000270000000000000000000000000000000000'),
                     (0, '80204234433000000000680a0000270000000601000000000000000000000000'),
                     (2.54, '80204234433000000000680a0000270000000000000000000000000000000000'),
                     (0, '80204234433000000000680a0000270000000601000000000000000000000000'),
                     (3.09, '80204234433000000000680a0000270000000101000000000000000000000000'),
                     (0, '80204234433000000000680a0000270000000600000000000000000000000000')]


@pytest.mark.parametrize('messages, page_lengths', [(QL800_ONE_LABEL, [80]), (QL800_TWO_LABELS, [30, 30]),
                                                   (QL1100_TWO_LABELS, [30, 30])])
def test_every_label_of_a_job_is_confirmed_as_reported(clock, monkeypatch, messages, page_lengths):
    fake = FakePrinter(clock, [(delay, bytes.fromhex(message)) for delay, message in messages])
    start = clock.now
    info = send(monkeypatch, fake, page_lengths)
    assert (info['did_print'], info['ready_for_next_job'], info['confirmed']) == (True, True, len(page_lengths))
    assert clock.now - start == pytest.approx(sum(delay for delay, _ in messages), abs=0.1)


def test_a_late_answer_to_a_setting_is_none_of_the_job(clock, monkeypatch):
    # e.g. when to switch off, asked before and not answered in time: no label confirmed by it
    late = bytearray(status(0xF0))
    late[30] = 3
    messages = [(delay, bytes.fromhex(message)) for delay, message in QL800_ONE_LABEL]
    fake = FakePrinter(clock, messages[:2] + [(0, bytes(late))] + messages[2:])
    monkeypatch.setitem(usb._setting_unanswered, devices.lock_key('file:///dev/usb/lp0'), clock.now)
    info = send(monkeypatch, fake, [80])
    assert (info['did_print'], info['confirmed'], info['printer_state']['status_type']) == (True, 1, 'Phase change')
    assert devices.lock_key('file:///dev/usb/lp0') not in usb._setting_unanswered


def test_labels_reported_while_the_job_is_written(clock, monkeypatch):
    # A QL-700 confirmed 2 of 12 labels, the messages of the others came while
    # the job was written and were never read
    monkeypatch.setattr(usb, 'WRITE_CHUNK', 1)
    fake = QL700(clock, 12)
    info = send(monkeypatch, fake, [50] * 12, data=bytes(12))
    assert (info['did_print'], info['ready_for_next_job'], info['confirmed']) == (True, True, 12)


def test_labels_of_a_job_that_were_not_confirmed(clock, monkeypatch):
    fake = FakePrinter(clock, page() + page())
    info = send(monkeypatch, fake, [50, 50, 50])
    assert not info['did_print']
    assert usb.print_failure(info) == 'The printer confirmed 2 of 3 labels, check whether the others were printed'


def test_messages_left_from_before_do_not_confirm_a_job(clock, monkeypatch):
    fake = FakePrinter(clock, [], left_over=status(COMPLETED) + status(PHASE_CHANGE, WAITING))
    info = send(monkeypatch, fake, [50])
    assert not info['did_print']
    assert usb.print_failure(info) == 'The printer did not answer after receiving the label, check whether it was printed'


def test_replies_owed_are_not_taken_for_those_of_a_job(clock, monkeypatch):
    # A QL-1100 answers the status requests it held an error through once it
    # is cleared, each a round trip away, and they still tell the error
    monkeypatch.setitem(usb._unanswered, '/dev/usb/lp0', 2)
    fake = FakePrinter(clock, page())
    owed = [b'', status(REPLY, error=0x01)] * 2
    read = fake.read
    fake.read = lambda length=32: owed.pop(0) if owed else read(length)
    info = send(monkeypatch, fake, [50])
    assert (info['did_print'], info['printer_state']['errors']) == (True, [])
    assert usb._unanswered['/dev/usb/lp0'] == 0


def test_a_printer_silent_during_a_job_still_owes_the_replies(clock, monkeypatch):
    # Holding an error, it answers them once the error is cleared
    monkeypatch.setitem(usb._unanswered, '/dev/usb/lp0', 2)
    send(monkeypatch, FakePrinter(clock, []), [50])
    assert usb._unanswered['/dev/usb/lp0'] == 2


def test_a_job_behind_many_owed_replies(clock, monkeypatch):
    # Printed right after an error held for hours was cleared: the replies
    # owed come before the job's messages, each a round trip away
    monkeypatch.setitem(usb._unanswered, '/dev/usb/lp0', 3000)
    fake = FakePrinter(clock, page())
    owed = [b'', status(REPLY)] * 3000
    read = fake.read
    fake.read = lambda length=32: owed.pop(0) if owed else read(length)
    info = send(monkeypatch, fake, [50])
    assert (info['did_print'], info['ready_for_next_job']) == (True, True)
    assert owed == [] and usb._unanswered['/dev/usb/lp0'] == 0


@pytest.mark.parametrize('stopped', [False, True], ids=['all came', 'stopped coming'])
def test_owed_replies_end_with_the_job_s_first_message(clock, monkeypatch, stopped):
    # Replies owed come no more once the job's messages began, and the job's
    # own replies, one before each of its pages, count for the job
    monkeypatch.setitem(usb._unanswered, '/dev/usb/lp0', 2)
    messages = [(delay, bytes.fromhex(message)) for delay, message in QL800_TWO_LABELS]
    fake = FakePrinter(clock, messages if stopped else [(0, status(REPLY))] * 2 + messages)
    info = send(monkeypatch, fake, [30, 30])
    assert (info['did_print'], info['confirmed']) == (True, 2)
    assert usb._unanswered['/dev/usb/lp0'] == 0


@pytest.fixture
def outstanding(clock, monkeypatch):
    """A status request and its retry sent a moment ago, not answered yet."""
    monkeypatch.setitem(usb._unanswered, '/dev/usb/lp0', 2)
    monkeypatch.setitem(usb._asked, '/dev/usb/lp0', clock.now - 5)


def test_a_job_does_not_wait_for_an_outstanding_request(clock, monkeypatch, outstanding):
    fake = FakePrinter(clock, page())
    start = clock.now
    info = send(monkeypatch, fake, [50])
    assert info['did_print'] and clock.now - start < 0.1
    # Its messages began, the replies will not come
    assert usb._unanswered['/dev/usb/lp0'] == 0 and '/dev/usb/lp0' not in usb._asked


def test_late_reply_during_a_job_answers_the_outstanding_request(clock, monkeypatch, outstanding):
    fake = FakePrinter(clock, [(0.3, status(REPLY))] + page())
    info = send(monkeypatch, fake, [50])
    assert info['did_print'] and '/dev/usb/lp0' not in usb._asked


def test_error_told_to_a_job_leaves_the_request_outstanding(clock, monkeypatch, outstanding):
    # A QL-1100 holding an error tells it to the job, and answers the
    # requests it holds once the error is cleared
    fake = FakePrinter(clock, [(0, status(ERROR, error=0x01))])
    info = send(monkeypatch, fake, [50])
    assert info['printer_state']['errors'] and not info['did_print']
    assert usb._unanswered['/dev/usb/lp0'] == 2 and '/dev/usb/lp0' in usb._asked


def test_job_while_a_request_is_outstanding_is_made_for_the_last_tape(clock, monkeypatch, outstanding, tmp_path):
    # Neither the query of the tape nor the job waits, the job is made for
    # the 29 mm tape the printer told last
    printers = []

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, page())
            printers.append(self)
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    monkeypatch.setitem(devices.status_cache, '/dev/usb/lp0', usb.parse_status(status(REPLY, width=29)))
    client = make_client(tmp_path)
    client.application.config.update(PRINTER_PRINTER='file:///dev/usb/lp0', PRINTER_MODEL='QL-800')
    start = clock.now
    data = {key: value for key, value in EXAMPLE_FORMDATA.items() if key != 'label_size'}
    assert outcome(client, client.post('/labeldesigner/api/print', data=dict(data, text=TEXT))) == ('printed', '')
    assert clock.now - start < 0.1
    query, job = printers
    assert query.written == b''
    media = job.written.index(b'\x1biz')
    assert job.written[media + 5] == 29


def test_a_job_printed_replaces_an_error_told_before(clock, monkeypatch):
    # Told unasked before the job, "Replace media error" is gone once a job
    # printed: a status query that times out does not tell it again
    monkeypatch.setattr(devices, 'status_cache', {})
    fake = FakePrinter(clock, page(), left_over=status(ERROR, error=0x01))
    info = send(monkeypatch, fake, [50])
    assert info['did_print']
    assert usb._held_error('/dev/usb/lp0') is None
    assert devices.status_cache['/dev/usb/lp0']['errors'] == []


def test_messages_read_in_pieces_and_with_noise(clock, monkeypatch):
    messages = b''.join(message for _, message in page())
    fake = FakePrinter(clock, [(0, b'\x00\x01' + messages[:20]), (0, messages[20:50]), (0, messages[50:])])
    info = send(monkeypatch, fake, [50])
    assert (info['did_print'], info['ready_for_next_job']) == (True, True)


def test_job_is_written_in_pieces(clock, monkeypatch):
    # pyusb gives up on a single write after 15 s
    writes = []
    fake = FakePrinter(clock, page())
    real_write = fake.write
    fake.write = lambda data: writes.append(len(data)) or real_write(data)
    data = bytes(range(256)) * 200
    send(monkeypatch, fake, [50], data=data)
    assert max(writes) <= usb.WRITE_CHUNK and fake.written == data


def test_long_labels_printed_through_the_api(clock, monkeypatch, tmp_path):
    # The job is printed while it is received, which takes 30 s
    jobs = []

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, [], writing_seconds=0)
            jobs.append(self)

        def write(self, data):
            super().write(data)
            if self.written.endswith(b'\x1a'):
                # The end of the job: it took as long as printing it
                clock.sleep(30)
                self.due = clock.now
                self.messages = page() * self.written.count(b'\x1biz')
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    without_status(monkeypatch)
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = 'file:///dev/usb/lp0'
    response = client.post('/labeldesigner/api/print', data=dict(EXAMPLE_FORMDATA, print_count='7'))
    assert outcome(client, response) == ('printed', '')
    assert [job.written.count(b'\x1biz') for job in jobs] == [7]
