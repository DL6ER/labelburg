"""DYMO's LabelWriter 550 series and the LabelWriter Wireless: a job as
DYMO's "LabelWriter 550 Series Printers Technical Reference Manual" (2021)
lays it out, the status exchange after each label it waits for, the 32
bytes of status, how the printers are recognized, and printing on USB and on
the network."""
import contextlib
import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from app.labeldesigner import drivers
from app.labeldesigner.drivers import devices, dymo
from app.labeldesigner.drivers.dymo import lw5, protocol
from tests.helpers import make_client, outcome, stop_serving
from tests.printing.test_dymo import _Label
from tests.printing.test_usb_jobs import Clock

ESC = b'\x1b'
TEXT = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'OK', 'size': '40'}])
LW550, TURBO, XL5, WIRELESS = 'DYMO/LabelWriter-550', 'DYMO/LabelWriter-550-Turbo', 'DYMO/LabelWriter-5XL', 'DYMO/LabelWriter-Wireless'


@pytest.fixture(autouse=True)
def asked_afresh(monkeypatch):
    monkeypatch.setattr(protocol, '_asked', {})
    monkeypatch.setattr(protocol, '_answered', {})
    monkeypatch.setattr(protocol, '_printing', {})
    monkeypatch.setattr(devices, 'status_cache', {})
    monkeypatch.setattr(devices, '_usb_device_ids', {})


class Lw5:
    """A LabelWriter 550 as the reference describes it: what it gets read as
    its commands, the print data after ESC D as long as ESC D tells, ESC A
    answered with 32 bytes of status. After a label's ESC G it takes nothing
    but ESC A, then nothing until its answer was read, else it stalls."""
    ARGUMENTS = {b's': 4, b'C': 1, b'T': 1, b'n': 2, b'A': 1, b'o': 1, b'q': 1}

    def __init__(self, bay=8, wireless=False):
        self.bay, self.wireless, self.print_status, self.head, self.voltage, self.error = bay, wireless, 0, 0, 1, 0
        # The print status of its answers to ESC A 1 in turn, then print_status
        self.lock_answers = []
        # Bays of its answers after the labels in turn, then bay
        self.bays_after = []
        # Print status of its answers after the labels in turn, then print_status
        self.statuses_after = []
        # An answer that comes in one piece with the next one, e.g. a late one
        self.before_answer = b''
        # A late answer that comes before the next one, which comes only on a read that waits
        self.late_answer, self.delayed = b'', []
        # Whether it answers ESC A, or how many more it answers
        self.answering = True
        self.pending, self.replies, self.asked = b'', [], []
        self.jobs, self.job, self.index, self.job_id = [], None, 0, 0
        # After ESC G: whether only ESC A may come, and whether its answer is unread
        self.fed, self.unread, self.stalled = False, False, False

    def answer(self, lock: int) -> bytes:
        status = self.lock_answers.pop(0) if lock == lw5.LOCK and self.lock_answers else self.print_status
        if lock != lw5.LOCK and self.job and self.statuses_after:
            status = self.statuses_after.pop(0)
        bay = self.bays_after.pop(0) if lock != lw5.LOCK and self.job and self.bays_after else self.bay
        reply = bytearray(32)
        reply[0] = status
        reply[1:5] = self.job_id.to_bytes(4, 'little')
        reply[5:7] = self.index.to_bytes(2, 'little')
        reply[8], reply[9], reply[10] = self.head, 100, bay
        # The SKU of the roll, the Wireless reads none; it tells no labels in byte 15 (minlux/dymon)
        if self.wireless:
            reply[15] = 1 if bay in (2, 5) else 0
        else:
            reply[11:23] = b'S0722370\0\0\0\0'
        reply[23:27] = self.error.to_bytes(4, 'little')
        reply[27:29] = (0 if bay in (2, 5) else 140).to_bytes(2, 'little')
        reply[30], reply[31] = self.voltage, 0xff
        return bytes(reply)

    def feed(self, data: bytes):
        if self.unread:
            self.stalled = True
        self.pending += data
        data, at = self.pending, 0
        while at < len(data):
            if data[at] != 0x1b or at + 1 >= len(data):
                break
            command = data[at + 1:at + 2]
            if self.unread or (self.fed and command != b'A'):
                self.stalled = True
            if command == b'D':
                if len(data) - at < 12:
                    break
                bpp, lines, dots = data[at + 2], int.from_bytes(data[at + 4:at + 8], 'little'), int.from_bytes(data[at + 8:at + 12], 'little')
                assert (bpp, data[at + 3]) == (1, 2)
                size = lines * -(-dots // 8)
                if len(data) - at - 12 < size:
                    break
                self.job['labels'].append((self.index, lines, dots, data[at + 12:at + 12 + size]))
                at += 12 + size
                continue
            arguments = data[at + 2:at + 2 + self.ARGUMENTS.get(command, 0)]
            if len(arguments) < self.ARGUMENTS.get(command, 0):
                break
            at += 2 + len(arguments)
            if command == b's':
                self.job_id = int.from_bytes(arguments, 'little')
                self.job = {'id': self.job_id, 'labels': [], 'feeds': [], 'header': b''}
                self.jobs.append(self.job)
            elif command in (b'h', b'C') and self.job is not None and not self.job['labels']:
                self.job['header'] += b'\x1b' + command + arguments
            elif command == b'n':
                self.index = int.from_bytes(arguments, 'little')
            elif command in (b'G', b'E'):
                self.job['feeds'].append(command)
                self.fed = command == b'G'
            elif command == b'Q':
                if self.job is not None:
                    self.job['ended'] = True
                self.job, self.job_id, self.index = None, 0, 0
            elif command == b'A':
                self.asked.append(arguments[0])
                if self.fed:
                    self.fed, self.unread = False, True
                if self.answering and self.late_answer:
                    self.replies.append(self.late_answer)
                    self.delayed.append(self.answer(arguments[0]))
                    self.late_answer = b''
                elif self.answering:
                    self.replies.append(self.before_answer + self.answer(arguments[0]))
                    self.before_answer = b''
                    if self.answering is not True:
                        self.answering -= 1
        self.pending = data[at:]

    def read_reply(self, wait: float = 1) -> bytes:
        self.unread = False
        if self.replies:
            return self.replies.pop(0)
        return self.delayed.pop(0) if self.delayed and wait > 0 else b''


class _Printer(Lw5):
    """The printer on USB, which keeps what it gets."""

    late_answers = True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.written = []
        # A Clock the wait for an answer that does not come takes
        self.clock = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def write(self, data):
        self.written.append(data)
        self.feed(data)

    def read(self, wait):
        reply = self.read_reply(wait)
        if not reply and self.clock:
            self.clock.sleep(wait)
        return reply


@pytest.fixture
def printer(monkeypatch):
    fake = _Printer()
    monkeypatch.setattr(lw5, 'connect', lambda device: fake)
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.2)
    return fake


def _queue(model=LW550, label_size='dymo28x89', device='/dev/usb/lp0'):
    return SimpleNamespace(device_specifier=device, model=model, label_size=label_size)


def _send(queue, labels):
    job = dymo.DRIVER.render(queue, [{'label': label, 'cut': True} for label in labels])
    return job, dymo.DRIVER.send(queue, job)


def _rows(width, across, stripe_rows, rows):
    """The bytes of each row, without SYN: its first stripe_rows black, the
    stripe along the top of the label as drawn at the left of the others."""
    last = (0xff << (8 - across % 8)) & 0xff if across % 8 else 0xff
    black = b'\xff' * (width - 1) + bytes([last])
    striped = b'\xff' + bytes(width - 1)
    return black * stripe_rows + striped * (rows - stripe_rows)


def test_an_address_label_as_the_reference_lays_it_out(printer):
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == ''
    job_id = printer.jobs[0]['id']
    # The lock for printing first (ESC A 1, p. 13); the job: its ID (ESC s,
    # p. 11), text mode and the density of 100 % (pp. 11, 16); the label: its
    # index (ESC n, p. 11), 1 bit a dot aligned to dot 0, 1051 lines of 336
    # dots (ESC D, p. 12), the rows without SYN, the feed to the printhead
    # (ESC G) and the status asked; then the feed to the tear bar and the end
    # of the job (ESC E, ESC Q, p. 13)
    assert b''.join(printer.written) == (
        b'\x1bA\x01' + b'\x1bs' + job_id.to_bytes(4, 'little') + b'\x1bh' + b'\x1bC\x64'
        + b'\x1bn\x01\x00' + b'\x1bD\x01\x02' + (1051).to_bytes(4, 'little') + (336).to_bytes(4, 'little')
        + _rows(42, 331, 10, 1051) + b'\x1bG' + b'\x1bA\x00' + b'\x1bE\x1bQ')
    assert job_id and printer.jobs[0]['ended'] and not printer.stalled


def test_each_label_is_answered_before_the_next_is_sent(printer):
    job, sent = _send(_queue(label_size='dymo54x101'), [_Label(1193, 638)] * 3)
    assert sent == ''
    # ESC A 2 between the labels, ESC A 0 after the last (p. 13), each answer
    # read before the next label: the printer takes no more until then
    assert printer.asked == [1, 2, 2, 0] and not printer.stalled
    assert [(index, lines, dots) for index, lines, dots, _ in printer.jobs[0]['labels']] == [(1, 1193, 640), (2, 1193, 640), (3, 1193, 640)]
    assert printer.jobs[0]['feeds'] == [b'G', b'G', b'G', b'E']
    assert dymo.DRIVER.label_lengths(job) == [pytest.approx(101, abs=0.1)] * 3


def test_a_job_written_whole_stalls_the_printer():
    # What the fake takes for a printer that stalls: a second label before
    # the answer after the first was read
    fake = Lw5()
    label = lw5.label([b'\xff'], 1, 1)
    fake.feed(b'\x1bA\x01')
    fake.read_reply()
    fake.feed(lw5.start(7) + label + lw5.asking(lw5.BETWEEN) + lw5.label([b'\xff'], 1, 2))
    assert fake.stalled


def test_the_5xl_prints_as_wide_as_its_labels(printer):
    _, sent = _send(_queue(XL5, 'dymo102x152'), [_Label(1795, 1205)])
    assert sent == ''
    (index, lines, dots, data), = printer.jobs[0]['labels']
    assert (index, lines, dots) == (1, 1795, 1208) and data == _rows(151, 1205, 10, 1795)


@pytest.mark.parametrize('model', [LW550, TURBO, WIRELESS])
def test_the_550_and_the_wireless_take_the_labels_of_the_450(printer, model):
    printer.wireless = model == WIRELESS
    _, sent = _send(_queue(model, 'dymo28x89'), [_Label(1051, 331)])
    assert sent == '' and [label[1:3] for label in printer.jobs[0]['labels']] == [(1051, 336)]


@pytest.mark.parametrize('bay, text', [(2, protocol.NO_LABELS_TEXT), (5, protocol.NO_LABELS_TEXT), (1, lw5.OPEN_TEXT),
                                       (3, lw5.NOT_IN_TEXT), (9, protocol.JAM_TEXT), (10, lw5.NOT_GENUINE_TEXT)])
def test_a_label_is_not_sent_while_the_printer_tells_a_problem(printer, bay, text):
    printer.bay = bay
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == text
    # It was given the lock and gets it back with the end of a job (p. 13)
    assert printer.written == [b'\x1bA\x01', b'\x1bQ'] and not printer.jobs


def test_a_roll_the_printer_refuses_is_told_plainly(printer):
    printer.bay = 10
    state = dymo.DRIVER.status('/dev/usb/lp0', LW550)
    assert state['errors'] == ['The printer refuses this roll, it takes genuine DYMO labels only']
    assert lw5.NOT_GENUINE_TEXT in dymo.DRIVER.refusals


def test_a_roll_that_runs_out_with_the_last_label_printed_it(printer):
    printer.bays_after = [8, 5]
    _, sent = _send(_queue(label_size='dymo54x101'), [_Label(1193, 638)] * 2)
    assert sent == '' and printer.jobs[0]['feeds'] == [b'G', b'G', b'E'] and printer.jobs[0]['ended']


def test_a_roll_that_runs_out_during_the_last_label_did_not_print_it(printer):
    printer.bays_after, printer.statuses_after = [8, 2], [0, lw5.ERROR]
    _, sent = _send(_queue(label_size='dymo54x101'), [_Label(1193, 638)] * 2)
    assert sent == protocol.NO_LABELS_TEXT and printer.jobs[0]['feeds'] == [b'G', b'G'] and printer.written[-1] == b'\x1bQ'


def test_a_job_whose_labels_were_all_answered_is_printed(printer):
    # Nothing is waited for at the next job
    _send(_queue(), [_Label(1051, 331)])
    assert protocol._printing == {}


def test_a_problem_after_a_label_ends_the_job(printer):
    printer.bays_after = [5]
    _, sent = _send(_queue(label_size='dymo54x101'), [_Label(1193, 638)] * 3)
    assert sent == protocol.NO_LABELS_TEXT
    # The second label is not sent, the job ends without feeding to the tear bar
    assert len(printer.jobs[0]['labels']) == 1 and printer.jobs[0]['ended'] and printer.jobs[0]['feeds'] == [b'G']
    assert printer.written[-1] == b'\x1bQ'


def test_a_printer_that_woke_is_asked_again_until_it_gives_the_lock(printer, monkeypatch):
    # Just woken from standby it answers 4, before it gives the lock 5 (p. 14);
    # print data sent meanwhile is dropped (minlux/dymon)
    paused = []
    monkeypatch.setattr(lw5, 'pause', paused.append)
    printer.lock_answers = [4, 5, 0]
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == '' and printer.asked == [1, 1, 1, 0]
    assert paused == [lw5.READY_POLL] * 2 and len(printer.jobs) == 1


def _clock(monkeypatch, printer):
    clock = Clock()
    monkeypatch.setattr(lw5, 'time', SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(protocol, 'time', SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
    monkeypatch.setattr(lw5, 'pause', clock.sleep)
    printer.clock = clock
    return clock


def test_a_printer_that_gives_no_lock_is_told_busy(printer, monkeypatch):
    _clock(monkeypatch, printer)
    printer.lock_answers = [5] * 100
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == devices.BRIEFLY_BUSY == 'The printer is busy for a moment, please try again'
    # Asked every READY_POLL s for READY_WAIT s; it gave no lock, nothing else is
    # sent, not even ESC Q, which would end a job of another host
    assert printer.asked == [1] * (int(lw5.READY_WAIT / lw5.READY_POLL) + 1) and not printer.jobs
    assert all(data == b'\x1bA\x01' for data in printer.written)


def test_a_printer_still_waking_gets_its_lock_back(printer, monkeypatch):
    _clock(monkeypatch, printer)
    printer.lock_answers = [4] * 100
    _, sent = _send(_queue(), [_Label(1051, 331)])
    # It may have given the lock while it woke: ESC Q gives it back
    assert sent == devices.BRIEFLY_BUSY and printer.written[-1] == b'\x1bQ' and not printer.jobs


def test_a_printer_printing_the_job_before_is_waited_for_longer(printer, monkeypatch):
    from app.labeldesigner.drivers import progress
    clock = _clock(monkeypatch, printer)
    reasons = []
    monkeypatch.setattr(progress, 'paused', lambda device, reason: reasons.append(reason))
    # The job before prints for 6 s more as estimated, 12 s at the most
    protocol.printing(dymo._answer_key('/dev/usb/lp0'), clock.now, 6)
    printer.lock_answers = [5] * 40 + [0]
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == '' and clock.now == pytest.approx(1010)
    # Told once the wait is for the job before, not while the printer wakes
    assert reasons == [None, dymo.PRINTING_BEFORE]


def test_a_label_left_unanswered_ends_the_job(printer):
    # It answers the request for the lock only
    printer.answering = 1
    _, sent = _send(_queue(), [_Label(1051, 331)] * 2)
    # It may have printed it
    assert sent == devices.UNANSWERED_JOB == 'The printer did not answer after receiving the label, check whether it was printed'
    assert dymo._answer_key('/dev/usb/lp0') in protocol._printing
    # The lock given back, the job ended where the printer still takes it
    assert len(printer.jobs[0]['labels']) == 1 and printer.jobs[0]['ended'] and printer.written[-1] == b'\x1bQ'
    # The request counts as outstanding: a status query sends none
    count = len(printer.written)
    assert dymo.DRIVER.status('/dev/usb/lp0', LW550)['errors'] == [lw5.NO_ANSWER]
    assert len(printer.written) == count


def test_a_printer_that_may_print_a_job_it_left_unanswered_is_told_busy(printer):
    from app.labeldesigner.drivers import progress
    printer.answering = 1
    queue = _queue()
    job = dymo.DRIVER.render(queue, [{'label': _Label(1051, 331), 'cut': True}] * 2)
    progress.start(queue.device_specifier, dymo.DRIVER.label_lengths(job), dymo.DRIVER.print_speed(LW550, False, False))
    try:
        assert dymo.DRIVER.send(queue, job) == devices.UNANSWERED_JOB
    finally:
        progress.finish(queue.device_specifier, False)
    state = dymo.DRIVER.status('/dev/usb/lp0', LW550)
    assert (state['errors'], state['status_type']) == ([], devices.BUSY_STATUS_TYPE)


def test_a_job_waits_for_the_unanswered_job_before_as_long_as_it_may_print(printer, monkeypatch):
    clock = _clock(monkeypatch, printer)
    key = dymo._answer_key('/dev/usb/lp0')
    # The job before was left unanswered, it prints for 10 s more at the most
    protocol.printing(key, clock.now, 5)
    protocol.left_unanswered(key, clock.now)
    _, sent = _send(_queue(), [_Label(1051, 331)])
    # Its answer did not come by then, the lock was asked for afresh
    assert sent == '' and printer.asked == [1, 0] and clock.now >= 1010


def test_a_printer_that_tells_it_is_not_printing_has_printed_the_job_before(printer):
    key = dymo._answer_key('/dev/usb/lp0')
    protocol.printing(key, time.monotonic(), 60)
    printer.print_status = lw5.PRINTING
    dymo.DRIVER.status('/dev/usb/lp0', LW550)
    assert key in protocol._printing
    printer.print_status = 0
    dymo.DRIVER.status('/dev/usb/lp0', LW550)
    # A job after it waits for the lock READY_WAIT s only
    assert protocol.printed_by(key) == 0.0


def test_a_printer_that_woke_and_then_does_not_answer_gets_its_lock_back(printer, monkeypatch):
    _clock(monkeypatch, printer)
    printer.lock_answers = [4]
    printer.answering = 1
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == lw5.NO_ANSWER and printer.written[-1] == b'\x1bQ' and not printer.jobs


def _reply(print_status=0, bay=8, head=0, voltage=1, error=0, wireless=False):
    fake = Lw5(bay=bay, wireless=wireless)
    fake.print_status, fake.head, fake.voltage, fake.error = print_status, head, voltage, error
    return fake.answer(lw5.HEARTBEAT)


@pytest.mark.parametrize('reply, errors', [
    (_reply(), []), (_reply(bay=4), []), (_reply(bay=6), []), (_reply(bay=7), []), (_reply(bay=0), []),
    (_reply(bay=1), [lw5.OPEN_TEXT]), (_reply(bay=2), [protocol.NO_LABELS_TEXT]), (_reply(bay=3), [lw5.NOT_IN_TEXT]),
    (_reply(bay=5), [protocol.NO_LABELS_TEXT]), (_reply(bay=9), [protocol.JAM_TEXT]), (_reply(bay=10), [lw5.NOT_GENUINE_TEXT]),
    (_reply(head=1), [lw5.TOO_HOT_TEXT]), (_reply(head=2), []),
    (_reply(voltage=4), [lw5.LOW_POWER_TEXT]), (_reply(voltage=3), []),
    (_reply(bay=9, head=1), [protocol.JAM_TEXT, lw5.TOO_HOT_TEXT]),
    # An error no other byte tells why, by its error ID (p. 15)
    (_reply(print_status=2, error=0x51), [protocol.ERROR_TEXT]), (_reply(print_status=2, bay=2), [protocol.NO_LABELS_TEXT]),
    # Printing, woken, its lock given to another host: no error
    (_reply(print_status=1), []), (_reply(print_status=4), []), (_reply(print_status=5), [])])
def test_status_reply(reply, errors):
    assert lw5.errors(reply) == errors


def test_the_wireless_tells_no_labels_in_byte_15():
    reply = bytearray(_reply())
    reply[15] = 1
    assert lw5.errors(bytes(reply), wireless=True) == [protocol.NO_LABELS_TEXT]
    # A SKU character of a 550
    assert lw5.errors(bytes(reply)) == []
    assert lw5.errors(_reply(bay=2, wireless=True), wireless=True) == [protocol.NO_LABELS_TEXT]


def test_status(printer):
    state = dymo.DRIVER.status('/dev/usb/lp0', LW550)
    assert (state['errors'], state['status_type'], state['media_type']) == ([], 'Reply to status request', 'Die-cut labels')
    # A status query takes no lock (ESC A 0, p. 13)
    assert printer.written == [b'\x1bA\x00']
    printer.bay = 2
    state = dymo.DRIVER.status('/dev/usb/lp0', LW550)
    assert (state['errors'], state['status_type']) == ([protocol.NO_LABELS_TEXT], 'Error occurred')
    printer.bay, printer.print_status = 8, 1
    state = dymo.DRIVER.status('/dev/usb/lp0', LW550)
    assert (state['errors'], state['status_type'], state['phase_type']) == ([], devices.BUSY_STATUS_TYPE, 'Printing state')


def test_one_status_request_is_outstanding_at_most(printer, monkeypatch):
    clock = _clock(monkeypatch, printer)
    printer.answering = False
    assert dymo.DRIVER.status('/dev/usb/lp0', LW550)['errors'] == [lw5.NO_ANSWER]
    # Polls meanwhile send none, they read whether its answer came
    clock.sleep(5)
    assert dymo.DRIVER.status('/dev/usb/lp0', LW550)['errors'] == [lw5.NO_ANSWER]
    assert printer.asked == [0]
    printer.replies.append(printer.answer(lw5.HEARTBEAT))
    assert dymo.DRIVER.status('/dev/usb/lp0', LW550)['errors'] == [] and printer.asked == [0]
    # Answered, the next poll asks again; lost after ASK_AGAIN s, asked again too
    assert dymo.DRIVER.status('/dev/usb/lp0', LW550)['errors'] == [lw5.NO_ANSWER] and printer.asked == [0, 0]
    clock.sleep(protocol.ASK_AGAIN)
    dymo.DRIVER.status('/dev/usb/lp0', LW550)
    assert printer.asked == [0, 0, 0]


def test_a_print_after_an_unanswered_poll_asks_afresh_once_no_late_answer_came(printer):
    # E.g. a poll it dropped while it woke from standby
    printer.answering = False
    dymo.DRIVER.status('/dev/usb/lp0', LW550)
    printer.answering = True
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == '' and printer.asked == [0, 1, 0] and len(printer.jobs) == 1


def test_a_print_to_a_printer_that_answers_neither_is_told_so(printer):
    printer.answering = False
    dymo.DRIVER.status('/dev/usb/lp0', LW550)
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == lw5.NO_ANSWER and printer.asked == [0, 1] and not printer.jobs


def test_the_late_answer_to_a_poll_is_not_taken_for_the_lock(printer):
    # It comes after the print asked for the lock, before the answer to that
    printer.answering = False
    dymo.DRIVER.status('/dev/usb/lp0', LW550)
    printer.answering, printer.late_answer = True, Lw5(bay=2).answer(lw5.HEARTBEAT)
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == '' and printer.asked == [0, 1, 0] and len(printer.jobs) == 1


@pytest.mark.parametrize('lock', [False, True], ids=['status', 'job'])
def test_the_newest_of_answers_that_came_together_counts(printer, lock):
    # A late answer of no labels came with the current one in one read
    printer.before_answer = Lw5(bay=2).answer(lw5.HEARTBEAT)
    if lock:
        _, sent = _send(_queue(), [_Label(1051, 331)])
        assert sent == '' and len(printer.jobs) == 1
    else:
        assert dymo.DRIVER.status('/dev/usb/lp0', LW550)['errors'] == []


def test_a_late_answer_lets_the_print_ask_for_the_lock(printer):
    printer.answering = False
    dymo.DRIVER.status('/dev/usb/lp0', LW550)
    printer.answering = True
    printer.replies.append(printer.answer(lw5.HEARTBEAT))
    _, sent = _send(_queue(), [_Label(1051, 331)])
    assert sent == '' and printer.asked == [0, 1, 0]


class FakeNetworkLw5(Lw5):
    """The printer on the network, on its own port: its answers come in two
    parts, as TCP may give them."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.server = socket.create_server(('127.0.0.1', 0))
        self.port = self.server.getsockname()[1]
        self.received, self.taken = b'', []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            self.taken.append(conn)
            with conn, contextlib.suppress(OSError):
                while data := conn.recv(65536):
                    self.received += data
                    self.feed(data)
                    while self.replies:
                        reply = self.read_reply()
                        conn.sendall(reply[:10])
                        time.sleep(0.01)
                        conn.sendall(reply[10:])

    def close(self):
        stop_serving(self.server, *self.taken)


@pytest.fixture
def on_network(monkeypatch):
    fake = FakeNetworkLw5()
    monkeypatch.setattr(lw5, 'PORT', fake.port)
    yield fake
    fake.close()


def test_two_copies_printed_on_the_network(tmp_path, on_network):
    client = make_client(tmp_path, model=TURBO, printer='tcp://127.0.0.1')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'dymo54x101', 'print_type': 'text', 'text': TEXT, 'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    assert on_network.asked == [1, 2, 0] and not on_network.stalled
    assert [label[:3] for label in on_network.jobs[0]['labels']] == [(1, 1193, 640), (2, 1193, 640)]
    # Its end comes after the last answer was read
    deadline = time.monotonic() + 5
    while not on_network.jobs[0].get('ended') and time.monotonic() < deadline:
        time.sleep(0.02)
    assert on_network.jobs[0]['feeds'] == [b'G', b'G', b'E'] and on_network.jobs[0].get('ended')


def test_on_the_network_a_printer_is_asked_afresh_after_an_unanswered_request(on_network):
    # Its late answer went to the connection it was asked on, a new one asks again
    protocol.left_unanswered(dymo._answer_key('tcp://127.0.0.1'), time.monotonic())
    assert dymo.DRIVER.status('tcp://127.0.0.1', TURBO)['errors'] == [] and on_network.asked == [0]
    protocol.left_unanswered(dymo._answer_key('tcp://127.0.0.1'), time.monotonic())
    _, sent = _send(_queue(TURBO, 'dymo28x89', 'tcp://127.0.0.1'), [_Label(1051, 331)])
    assert sent == '' and on_network.asked == [0, 1, 0]


def test_an_answer_the_printer_closed_the_connection_after_is_taken(monkeypatch):
    class Closing:
        late_answers = False

        answers, closed = [], False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def write(self, data):
            self.answers.append(Lw5(bay=2).answer(lw5.HEARTBEAT))

        def read(self, wait):
            # It closes the connection right after its answer
            if self.answers:
                self.closed = True
                return self.answers.pop(0)
            if self.closed:
                raise ConnectionResetError(104, 'Connection reset by peer')
            return b''
    monkeypatch.setattr(lw5, 'connect', lambda device: Closing())
    assert dymo.DRIVER.status('tcp://192.0.2.5', XL5)['errors'] == [protocol.NO_LABELS_TEXT]


def test_a_job_goes_out_on_the_network_in_pieces_each_with_its_timeout(monkeypatch):
    calls = []
    fake = SimpleNamespace(settimeout=lambda wait: calls.append(('timeout', wait)), sendall=lambda data: calls.append(('sent', len(data))),
                           recv=lambda size: (_ for _ in ()).throw(socket.timeout()))
    from app.labeldesigner.drivers import transports
    monkeypatch.setattr(transports.reach, 'create_connection', lambda address, timeout: fake)
    c = lw5.connect('tcp://192.0.2.5')
    # A read before leaves a short timeout behind
    assert c.read(0.001) == b''
    c.write(bytes(40000))
    assert calls[1:] == [('timeout', transports.TCP_WRITE_WAIT), ('sent', 16384), ('sent', 16384), ('sent', 7232)]


@pytest.mark.parametrize('model', [LW550])
def test_a_printer_without_a_network_connection_is_refused_on_the_network(model, monkeypatch):
    monkeypatch.setattr(lw5, 'connect', lambda device: pytest.fail('connected'))
    monkeypatch.setattr(protocol, 'connect', lambda device: pytest.fail('connected'))
    assert dymo.DRIVER.status('tcp://192.0.2.5', model)['errors'] == [lw5.NOT_ON_NETWORK]
    label_size = 'dymo28x89'
    queue = _queue(model, label_size, 'tcp://192.0.2.5')
    assert dymo.DRIVER.send(queue, dymo.DRIVER.render(queue, [{'label': _Label(1051, 331), 'cut': True}])) == lw5.NOT_ON_NETWORK
    assert lw5.NOT_ON_NETWORK in dymo.DRIVER.refusals


def test_a_labelmanager_is_not_on_the_network():
    from app.labeldesigner.drivers import labelmanager
    assert not any(pattern.fullmatch('tcp://192.0.2.5') for pattern in labelmanager.DRIVER.device_patterns)
    assert any(pattern.fullmatch('usb://0x0922:0x1002') for pattern in labelmanager.DRIVER.device_patterns)


def test_a_printer_that_stops_answering_is_not_told_printing(printer):
    printer.print_status = 1
    assert dymo.DRIVER.status('/dev/usb/lp0', LW550)['phase_type'] == 'Printing state'
    printer.answering = False
    state = dymo.DRIVER.status('/dev/usb/lp0', LW550)
    assert (state['errors'], state['status_type'], state['phase_type']) == ([lw5.NO_ANSWER], 'Error occurred', 'Waiting to receive')


def test_a_printer_on_the_network_that_cannot_be_reached_is_asked_at_each_poll(monkeypatch):
    tries = []

    def refused(address, timeout):
        tries.append(address)
        raise ConnectionRefusedError(111, 'Connection refused')
    from app.labeldesigner.drivers import transports
    monkeypatch.setattr(transports.reach, 'create_connection', refused)
    for _ in range(2):
        with pytest.raises(ConnectionRefusedError):
            dymo.DRIVER.status('tcp://192.0.2.5', XL5)
    assert len(tries) == 2


def test_status_on_the_network(on_network):
    on_network.bay = 10
    state = dymo.DRIVER.status('tcp://127.0.0.1', XL5)
    assert state['errors'] == [lw5.NOT_GENUINE_TEXT]


@pytest.mark.parametrize('device_id, model', [
    ('MFG:DYMO;CMD: ;MDL:LabelWriter 550;CLASS:PRINTER;', LW550),
    ('MFG:DYMO;MDL:LabelWriter 550 Turbo;', TURBO),
    ('MFG:DYMO;MDL:LabelWriter 5XL;', XL5),
    ('MANUFACTURER:dymo;MODEL: labelwriter  wireless ;', WIRELESS),
    # The 450 family stays as it was
    ('MFG:DYMO;MDL:LabelWriter 450 Turbo;', 'DYMO/LabelWriter-450'),
    ('MFG:DYMO;MDL:LabelWriter 4XL;', 'DYMO/LabelWriter-4XL'),
    ('MFG:DYMO;MDL:LabelWriter 550 Twin Turbo;', None),
    ('MFG:ACME;MDL:LabelWriter 550;', None)])
def test_known_by_its_device_id(device_id, model):
    assert dymo.DRIVER.model_in(device_id) == model
    assert drivers.told_model(device_id) == model


@pytest.mark.parametrize('device, model', [
    # The reference, p. 10
    ('usb://0x0922:0x0028', LW550), ('usb://0x0922:0x0029/12345', TURBO), ('usb://0x0922:0x002A', XL5),
    # The Wireless by its device ID only, its product ID is not known for sure
    ('usb://0x0922:0x0031', None), ('tcp://192.0.2.5', None)])
def test_a_printer_that_tells_no_device_id_is_known_by_its_usb_ids(monkeypatch, device, model):
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: '')
    assert dymo.DRIVER.model_of(device) == model


@pytest.mark.parametrize('device_id, configured, model', [
    ('MFG:DYMO;MDL:LabelWriter 550;', 'DYMO/LabelWriter-450', LW550),
    ('MFG:DYMO;MDL:LabelWriter 450;', LW550, 'DYMO/LabelWriter-450'),
    ('MFG:DYMO;MDL:LabelWriter 5XL;', 'QL-800', XL5)])
def test_driver_and_model_of_a_printer(monkeypatch, device_id, configured, model):
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: device_id)
    assert drivers.resolve('file:///dev/usb/lp_dymo', configured) == (drivers.for_model(model), model)


def test_labels_of_the_printers():
    from app.labeldesigner import tape
    for model in (LW550, TURBO, WIRELESS):
        assert tape.takes(model) == tape.takes('DYMO/LabelWriter-450')
    assert tape.takes(XL5) == tape.takes('DYMO/LabelWriter-4XL') and 'dymo102x152' in tape.takes(XL5)
    assert dymo.DRIVER.label_for('zpl102x152', XL5) == 'dymo102x152'


def test_capabilities_and_speed():
    caps = dymo.DRIVER.capabilities(TURBO)
    assert (caps['cutter'], caps['leaves_turned'], caps['two_rolls'], caps['model_shown']) == (False, True, False, 'LabelWriter 550 Turbo')
    # Labels per minute of 4-line address labels, 89 mm long, as DYMO tells them
    assert [dymo.DRIVER.print_speed(model, False, False)[0] for model in (LW550, TURBO, XL5, WIRELESS)] == [
        pytest.approx(per_minute * 89 / 60) for per_minute in (62, 90, 53, 71)]
    assert dymo.DRIVER.names[XL5] == 'DYMO LabelWriter 5XL'


def test_not_added_by_its_address_on_the_network(tmp_path, monkeypatch):
    # A computer that shares a 550 Turbo tells its device ID over IPP too,
    # nothing is ever sent to its port 9100
    from app.labeldesigner import adding
    monkeypatch.setattr(adding, '_ipp_identity', lambda host: ({'printer-device-id': 'MFG:DYMO;MDL:LabelWriter 550 Turbo;',
                                                              'printer-make-and-model': 'DYMO LabelWriter 550 Turbo'}, False))
    monkeypatch.setattr(adding.network, 'query_network_status', lambda *args, **kwargs: None)
    assert not any(pattern.fullmatch('tcp://192.0.2.5') for pattern in dymo.DRIVER.device_patterns)
    with pytest.raises(ValueError, match=adding.NO_PRINTER):
        adding._on_network('tcp://192.0.2.5', '192.0.2.5')


@pytest.mark.parametrize('name, service, port, found', [
    # As the reference names them, p. 10
    ('DYMO LabelWriter 550 Turbo on DYMOLW550T123456E', '_pdl-datastream._tcp.local', 9100, ('tcp://192.0.2.5', TURBO)),
    ('DYMO LabelWriter 5XL on DYMOLW5XL123456E', '_pdl-datastream._tcp.local', 9100, ('tcp://192.0.2.5', XL5)),
    ('DYMO LabelWriter 5XL on DYMOLW5XL123456E', '_ipp._tcp.local', 631, ('tcp://192.0.2.5', XL5)),
    ('DYMO LabelWriter 450 on server', '_ipp._tcp.local', 631, None),
    # A computer that shares one: its jobs go to the computer, not to port 9100
    ('DYMO LabelWriter 5XL', '_ipp._tcp.local', 631, None), ('DYMO LabelWriter 5XL @ office-mac', '_ipp._tcp.local', 631, None),
    # Renamed by mDNS for another of the same name, or with the whole MAC address
    ('DYMO LabelWriter 550 Turbo on DYMOLW550T123456E (2)', '_pdl-datastream._tcp.local', 9100, ('tcp://192.0.2.5', TURBO)),
    ('DYMO LabelWriter 5XL on DYMOLW5XL0012AB3456CDE', '_pdl-datastream._tcp.local', 9100, ('tcp://192.0.2.5', XL5)),
    ('DYMO LabelWriter 5XL on DYMOLW5XL123456E (backup)', '_pdl-datastream._tcp.local', 9100, None),
    ('Brother QL-810W', '_pdl-datastream._tcp.local', 9100, None)])
def test_found_on_the_network(name, service, port, found):
    announced = {'name': f'{name}.{service}', 'service': service, 'address': '192.0.2.5', 'port': port, 'txt': {}}
    assert dymo.DRIVER.announced(announced) == found


def test_the_450_family_is_asked_as_before(monkeypatch):
    # Its jobs and status do not go through the 550's commands
    monkeypatch.setattr(lw5, 'connect', lambda device: pytest.fail('asked as a 550'))
    from tests.printing.test_dymo import _Printer as Lw450
    fake = Lw450()
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    assert dymo.DRIVER.status('/dev/usb/lp0', 'DYMO/LabelWriter-450')['errors'] == []
