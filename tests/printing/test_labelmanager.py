"""DYMO's LabelManager tape printers: the bytes of a job as DYMO's technical
reference, labelle, LPrint and thermal-label send them, the pins each tape
takes, the status byte, how the printers are recognized apart from the
LabelWriters, and printing through usblp and PyUSB, also on HID."""
import errno
import json
import logging
import os
import sys
import threading
import time
import tty
import types
from types import SimpleNamespace

import pytest
from PIL import Image

from app.labeldesigner import drivers, tape
from app.labeldesigner.drivers import backends, devices, dymo, labelmanager, progress
from app.labeldesigner.drivers.dymo import protocol as dymo_protocol
from app.labeldesigner.drivers.labelmanager import protocol
from app.labeldesigner.enums import LabelOrientation
from tests.helpers import make_client, outcome
from tests.printing.test_dymo import _usblp

ESC = b'\x1b'
TEXT = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'OK', 'size': '40'}])
PNP, LM280, LM420P, PC2, DUO = labelmanager.MODELS
# A cassette in, no error (the reference, p. 25; thermal-label, protocol.md)
READY = 0x40
# 23 NUL before a job (LPrint, lprint-dymo.c, rstartjob)
SYNC = bytes(23)
ASK = ESC + b'A'
# The real ones, which the conftest replaces in each test
FOUND_USB_PRINTERS, USB_LISTING = devices.found_usb_printers, devices.usb_listing


@pytest.fixture(autouse=True)
def asked_afresh(monkeypatch):
    monkeypatch.setattr(dymo_protocol, '_asked', {})
    monkeypatch.setattr(dymo_protocol, '_answered', {})
    monkeypatch.setattr(dymo_protocol, '_printing', {})
    monkeypatch.setattr(dymo_protocol, '_short', {})
    monkeypatch.setattr(dymo_protocol, 'ANSWER_WAIT', 0.2)
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.2)
    monkeypatch.setattr(devices, 'status_cache', {})
    monkeypatch.setattr(devices, '_usb_device_ids', {})


class _Label:
    """A label as the label designer draws it, across the tape as wide as
    the pins of its tape, rotated ones lying along it, black in the boxes."""
    label_content = None

    def __init__(self, size, black=(), orientation=LabelOrientation.STANDARD):
        self.size, self.black, self.label_orientation = size, black, orientation

    def generate(self):
        img = Image.new('1', self.size, 1)
        for box in self.black:
            img.paste(0, box)
        return img


def _black(across, rows):
    return _Label((across, rows), [(0, 0, across, rows)])


class D1:
    """Reads what a LabelManager gets as the reference describes it: after
    SYN as many bytes as ESC D set are a row, a bare SYN at ESC D 0 feeds
    one, ESC B, C and D take a byte, ESC A is answered with status, None for
    no answer, from the request of each number of after on as it gives,
    then rest, further parts of the answer; bytes outside a row and a
    command are no command. Each ESC C starts a label: [tape type, dot tab,
    bytes per row, rows, rows fed]. cuts: the labels so far at each ESC E."""

    def __init__(self, status=READY):
        self.status, self.after, self.width, self.labels = status, {}, 0, []
        self.asked, self.replies, self.pending, self.rest, self.cuts = 0, [], b'', (), []

    def feed(self, data: bytes):
        self.pending += data
        data, at = self.pending, 0
        while at < len(data):
            if data[at] == 0x16:
                if len(data) - at - 1 < self.width:
                    break
                if self.width:
                    self.labels[-1][3].append(data[at + 1:at + 1 + self.width])
                else:
                    self.labels[-1][4] += 1
                at += 1 + self.width
            elif data[at] == 0x1b:
                command = data[at + 1:at + 2]
                if command == b'A':
                    self.asked += 1
                    self.status = self.after.get(self.asked, self.status)
                    if self.status is not None:
                        self.replies += [bytes([self.status]), *self.rest]
                    at += 2
                    continue
                if command == b'E':
                    self.cuts.append(len(self.labels))
                    at += 2
                    continue
                if len(data) - at < 3:
                    break
                assert command in (b'B', b'C', b'D'), command
                value = data[at + 2]
                if command == b'C':
                    self.labels.append([value, None, None, [], 0])
                elif command == b'B':
                    self.labels[-1][1] = value
                else:
                    self.width = value
                    if value:
                        self.labels[-1][2] = value
                at += 3
            else:
                at += 1
        self.pending = data[at:]


class _Printer(D1):
    """A printer as D1 reads it that keeps each write."""

    def __init__(self, status=READY):
        super().__init__(status)
        self.written, self.due = [], 0

    def __enter__(self):
        # As a new connection, see dymo.protocol.Connection
        self.due = 0
        return self

    def __exit__(self, *args):
        pass

    def write(self, data):
        self.written.append(data)
        self.feed(data)

    @property
    def sent(self):
        return sum(map(len, self.written))

    def read(self, wait):
        return self.replies.pop(0) if self.replies else b''


@pytest.fixture
def printer(monkeypatch):
    fake = _Printer()
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    return fake


def _send(model, label_size, labels, device='/dev/usb/lp0', cuts=None):
    queue = SimpleNamespace(device_specifier=device, model=model, label_size=label_size)
    return labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': label, 'cut': cut} for label, cut in zip(labels, cuts or [True] * len(labels))]))


def test_a_12_mm_label_on_a_pnp_as_the_sources_send_it(printer):
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert b''.join(printer.written) == (
        SYNC + ASK + SYNC
        # Tape type 0, dot tab 0, 8 bytes a row (the reference, p. 23 f.;
        # thermal-label, buildPrinterStream()), each row after SYN
        + b'\x1bC\x00' + b'\x1bB\x00' + b'\x1bD\x08' + (b'\x16' + b'\xff' * 8) * 10
        # 2 x 8.1 mm fed past the cutter at 180 dpi, bare SYN at ESC D 0
        # (labelle, margins.py; the reference, p. 23), 64 rows between
        # two answers at most (labelle, synwait=64)
        + b'\x1bD\x00' + b'\x16' * 54 + ASK + b'\x16' * 61 + ASK)
    assert labelmanager.FEED[PNP] == 115


@pytest.mark.parametrize('model, label_size, across, dot_tab, row', [
    # Centered on a head of 64 (thermal-label, media.json5 and protocol.ts)
    (PNP, 'd1-9', 48, 1, b'\xff' * 6),
    (PNP, 'd1-6', 32, 2, b'\xff' * 4),
    # Pins 4 to 61, 8 to 57 and 18 to 47 on a 280 (labelle issue #69)
    (LM280, 'd1-12-280', 58, 0, b'\x1f' + b'\xff' * 6 + b'\xf8'),
    (LM280, 'd1-9-280', 50, 0, b'\x01' + b'\xff' * 6 + b'\x80'),
    (LM280, 'd1-6-280', 30, 2, b'\x7f\xff\xff\xfe'),
    # Pins 32 to 105, 35 to 98, 44 to 86 and 3 to 128 on a 420P (issue #62)
    (LM420P, 'd1-12-420p', 74, 3, b'\x01' + b'\xff' * 9 + b'\x80'),
    (LM420P, 'd1-9-420p', 64, 4, b'\x3f' + b'\xff' * 7 + b'\xc0'),
    (LM420P, 'd1-6-420p', 43, 5, b'\x1f' + b'\xff' * 4 + b'\xfc'),
    (LM420P, 'd1-19-420p', 126, 0, b'\x3f' + b'\xff' * 15),
    # Pins 24 to 105, 28 to 91 and 1 to 128 on a PC II (issue #51)
    (PC2, 'd1-12-pc2', 82, 2, b'\x01' + b'\xff' * 10 + b'\x80'),
    (PC2, 'd1-9-pc2', 64, 3, b'\x1f' + b'\xff' * 7 + b'\xe0'),
    (PC2, 'd1-24-pc2', 128, 0, b'\xff' * 16),
    # As DYMO's CUPS driver centers the areas of lw450dt.ppd on a Duo: pins
    # 45 to 80, 37 to 86, 33 to 96, 13 to 112 and 1 to 128
    (DUO, 'd1-6-duo', 36, 5, b'\x0f' + b'\xff' * 4),
    (DUO, 'd1-9-duo', 50, 4, b'\x0f' + b'\xff' * 5 + b'\xfc'),
    (DUO, 'd1-12-duo', 64, 4, b'\xff' * 8),
    (DUO, 'd1-19-duo', 100, 1, b'\x0f' + b'\xff' * 12),
    (DUO, 'd1-24-duo', 128, 0, b'\xff' * 16)])
def test_each_tape_is_printed_on_its_pins(printer, model, label_size, across, dot_tab, row):
    assert labelmanager.BY_ID[label_size].dots_printable == (across, 0)
    assert _send(model, label_size, [_black(across, 3)]) == ''
    assert printer.labels == [[0, dot_tab, len(row), [row] * 3, labelmanager.FEED[model]]]
    # No more than the head has (the reference, p. 23)
    assert dot_tab + len(row) <= labelmanager.HEAD_DOTS[model] // 8


def test_a_duo_cuts_its_labels_after_feeding_twice_the_tape_to_the_cutter(printer):
    assert _send(DUO, 'd1-12-duo', [_black(64, 2)]) == ''
    assert b''.join(printer.written) == (
        SYNC + ASK + SYNC + b'\x1bC\x00' + b'\x1bB\x04' + b'\x1bD\x08' + (b'\x16' + b'\xff' * 8) * 2
        # 53 rows from the head to the cutter (a label measured in issue #472),
        # as many again blank, then the cut (the reference, p. 25)
        + b'\x1bD\x00' + b'\x16' * 62 + ASK + b'\x16' * 44 + b'\x1bE' + ASK)
    assert labelmanager.FEED[DUO] == 106


@pytest.mark.parametrize('cuts', [(True, True, True), (False, False, True), (False, False, False)])
def test_a_duo_cuts_where_the_job_says(printer, cuts):
    assert _send(DUO, 'd1-12-duo', [_black(64, 3)] * 3, cuts=cuts) == ''
    assert printer.cuts == [i + 1 for i, cut in enumerate(cuts) if cut]
    # Each fed past the cutter, a strip can be cut between its labels by hand
    assert [label[4] for label in printer.labels] == [106] * 3


@pytest.mark.parametrize('model, label_size, across', [
    (PNP, 'd1-12', 64), (LM280, 'd1-12-280', 58), (LM420P, 'd1-12-420p', 74), (PC2, 'd1-12-pc2', 82)])
def test_a_printer_cut_by_hand_is_not_told_to_cut(printer, model, label_size, across):
    assert _send(model, label_size, [_black(across, 3)]) == ''
    assert printer.cuts == [] and len(printer.labels) == 1


def test_a_duo_feeds_and_cuts_alone(printer):
    queue = SimpleNamespace(device_specifier='/dev/usb/lp0', model=DUO, label_size='d1-12-duo')
    assert labelmanager.DRIVER.feed_kind(DUO, 'd1-12-duo') == 'cut_paper'
    job = labelmanager.DRIVER.feed_job(queue)
    assert labelmanager.DRIVER.label_lengths(job) == [0]
    assert labelmanager.DRIVER.send(queue, job) == ''
    # Each label of a job was fed past the cutter already, more would leave
    # its end longer
    assert printer.labels == [[0, 0, None, [], 0]] and printer.cuts == [1]
    # The others have no cutter to feed to
    assert labelmanager.DRIVER.feed_kind(PC2, 'd1-12-pc2') == ''
    assert labelmanager.DRIVER.feed_job(SimpleNamespace(model=PC2, label_size='d1-12-pc2')) is None


# The 8 bytes a Duo answers ESC A with (the reference, p. 25) in one part or
# several, an empty packet of usblp between them; its bytes 1 to 7 would tell
# a jammed cutter, taken for the next answer
@pytest.mark.parametrize('rest', [(b'\x10' * 7,), (b'\x10' * 3, b'\x10' * 4), (b'', b'\x10' * 7), tuple([b'\x10'] * 7)])
def test_the_whole_answer_of_a_duo_is_read(printer, rest):
    printer.rest = rest
    assert labelmanager.DRIVER.status('/dev/usb/lp0', DUO)['errors'] == []
    assert printer.replies == []
    assert _send(DUO, 'd1-12-duo', [_black(64, 216)]) == ''
    assert len(printer.labels[0][3]) == 216 and printer.replies == []


def test_the_rest_of_an_answer_that_comes_too_late_is_not_taken_for_the_next(printer, monkeypatch):
    # The bytes after the first one come once the next piece is written
    kept, writing = [], printer.write

    def write(data):
        printer.replies += kept
        kept.clear()
        writing(data)
        if data.endswith(ASK):
            kept.append(b'\x10' * 7)
    monkeypatch.setattr(printer, 'write', write)
    assert _send(DUO, 'd1-12-duo', [_black(64, 216)]) == ''
    # Dropped before the next request, which is answered: asked after each piece
    assert len(printer.labels[0][3]) == 216 and printer.cuts == [1] and printer.asked == 1 + 6


class _Split(_Printer):
    """Answers ESC A with a byte at once and 7 more, which would tell a
    jammed cutter, only after delay s, before any later answer."""

    def __init__(self, delay):
        super().__init__()
        self.rest, self.delay, self.ready = (b'\x10' * 7,), delay, []

    def feed(self, data):
        before = len(self.replies)
        super().feed(data)
        self.ready += [time.monotonic() + self.delay * (len(reply) > 1) for reply in self.replies[before:]]

    def read(self, wait):
        end = time.monotonic() + wait
        while self.replies and self.ready[0] > time.monotonic() and time.monotonic() < end:
            time.sleep(0.005)
        if self.replies and self.ready[0] <= time.monotonic():
            self.ready.pop(0)
            return self.replies.pop(0)
        return b''


def test_a_split_late_answer_of_a_duo_is_not_taken_for_the_next(monkeypatch):
    # Its rest comes after the next request would be sent, past CAME_WAIT
    fake = _Split(0.25)
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    monkeypatch.setattr(dymo_protocol, 'ANSWER_WAIT', 1)
    assert _send(DUO, 'd1-12-duo', [_black(64, 100)]) == ''
    assert len(fake.labels[0][3]) == 100 and fake.cuts == [1] and fake.replies == []
    assert labelmanager.DRIVER.status('/dev/usb/lp0', DUO)['errors'] == []


REST, WHOLE = b'\x10' * 7, bytes([READY]) + b'\x10' * 7


class _Parts(_Printer):
    """Answers the ESC A of each number in parts with its parts, (seconds
    after it, bytes) each, the others at once and whole."""

    def __init__(self, parts):
        super().__init__()
        self.parts, self.coming = parts, []

    def feed(self, data):
        asked = self.asked
        super().feed(data)
        self.replies.clear()
        for n in range(asked + 1, self.asked + 1):
            self.coming += [(time.monotonic() + after, part) for after, part in self.parts.get(n, [(0, WHOLE)])]

    def read(self, wait):
        end = time.monotonic() + wait
        while self.coming and time.monotonic() < min(self.coming[0][0], end):
            time.sleep(0.005)
        return self.coming.pop(0)[1] if self.coming and self.coming[0][0] <= time.monotonic() else b''


# The first piece, the request after that of the job, is answered with one
# byte: its other 7, which would tell a jammed cutter, come only after the
# next request, before the answer to that, or never
@pytest.mark.parametrize('second, told', [
    ([(0, REST), (0.3, WHOLE)], True), ([(0, REST), (0.1, WHOLE[:1]), (0.15, WHOLE[1:])], True), ([(0, REST + WHOLE)], True),
    ([(0, REST[:3]), (0.1, REST[3:] + WHOLE[:1]), (0.15, WHOLE[1:])], True), ([(0, WHOLE)], False), ([(0, REST)], False)],
    ids=['answer later', 'answer split', 'one read', 'rest split', 'rest lost', 'answer lost'])
def test_the_rest_of_the_answer_before_is_never_taken_for_the_status(monkeypatch, second, told):
    fake = _Parts({2: [(0, WHOLE[:1])], 3: second})
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.6)
    assert _send(DUO, 'd1-12-duo', [_black(64, 216)]) == ''
    assert len(fake.labels[0][3]) == 216 and fake.cuts == [1]
    # Where nothing tells which bytes are the answer, the rest is sent without asking
    assert fake.asked == (1 + 6 if told else 3)


def test_the_rest_dropped_before_a_request_is_not_waited_for_after_it(monkeypatch):
    # It comes 0.1 s after its wait, while the next piece is written
    fake = _Parts({2: [(0, WHOLE[:1]), (0.3, REST)]})
    writing = fake.write
    monkeypatch.setattr(fake, 'write', lambda data: (time.sleep(0.2 if fake.asked == 2 and data != ASK else 0), writing(data)))
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    assert _send(DUO, 'd1-12-duo', [_black(64, 216)]) == ''
    assert fake.asked == 1 + 6 and fake.cuts == [1]


def test_a_whole_answer_ends_that_a_printer_answers_fewer_bytes(printer):
    dymo_protocol._short['lp0'] = 4
    printer.replies.append(WHOLE)
    assert dymo_protocol.whole(printer, 'lp0', time.monotonic() + 1, 8) == WHOLE
    assert dymo_protocol._short == {}


def test_a_real_error_after_the_rest_of_the_answer_before_is_told(monkeypatch):
    fake = _Parts({2: [(0, WHOLE[:1])], 3: [(0, bytes([READY] * 7)), (0.3, b'\x44' + bytes(7))]})
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.6)
    assert _send(DUO, 'd1-12-duo', [_black(64, 216)]) == protocol.ERROR_TEXT


def test_a_late_answer_of_a_duo_is_read_whole(printer):
    assert labelmanager.DRIVER.status('/dev/usb/lp0', DUO)['errors'] == []
    printer.status = None
    with pytest.raises(protocol.NoAnswer):
        labelmanager.DRIVER.status('/dev/usb/lp0', DUO)
    printer.replies += [bytes([READY]), b'\x10' * 7]
    assert labelmanager.DRIVER.status('/dev/usb/lp0', DUO)['errors'] == []
    assert printer.replies == [] and printer.asked == 2


@pytest.mark.parametrize('length', [1, 2, 4, 7])
def test_a_duo_that_answers_fewer_bytes_is_not_waited_for_long(printer, monkeypatch, length):
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 1)
    monkeypatch.setattr(dymo_protocol, 'ANSWER_WAIT', 1)
    printer.rest = (b'\x10' * (length - 1),) if length > 1 else ()
    started = time.monotonic()
    # For the first two answers, then it is known: each piece is answered
    assert _send(DUO, 'd1-12-duo', [_black(64, 216)]) == ''
    assert printer.asked == 1 + 6 and time.monotonic() - started < 3
    # No request counts as left unanswered, the next poll and job are answered at once
    assert dymo_protocol._asked == {}
    started = time.monotonic()
    assert labelmanager.DRIVER.status('/dev/usb/lp0', DUO)['errors'] == []
    assert _send(DUO, 'd1-12-duo', [_black(64, 216)]) == ''
    assert printer.asked == 2 * (1 + 6) + 1 and time.monotonic() - started < 1
    # An error it tells is told, and a whole answer is read as one again
    printer.status = 0x44
    assert labelmanager.DRIVER.status('/dev/usb/lp0', DUO)['errors'] == [protocol.ERROR_TEXT]
    printer.status, printer.rest = READY, (b'\x10' * 7,)
    assert labelmanager.DRIVER.status('/dev/usb/lp0', DUO)['errors'] == []
    assert _send(DUO, 'd1-12-duo', [_black(64, 216)]) == '' and printer.replies == []


@pytest.mark.parametrize('status, problem', [
    # Without a cassette also DYMO's CUPS driver does not print on it (CheckStatus())
    (0x00, protocol.NO_TAPE_TEXT), (0x50, protocol.CUTTER_TEXT), (0x44, protocol.ERROR_TEXT)])
def test_a_duo_tells_what_is_wrong(printer, status, problem):
    printer.status = status
    assert labelmanager.DRIVER.status('/dev/usb/lp0', DUO)['errors'] == [problem]
    assert _send(DUO, 'd1-12-duo', [_black(64, 10)]) == problem
    assert printer.labels == []


def test_the_tape_side_of_a_duo_is_not_printed_on_through_pyusb(printer):
    # usb://0x0922:0x0023 opens its label side
    device = 'usb://0x0922:0x0023'
    assert protocol.LABEL_SIDE_TEXT == "Add the Duo's tape side by its /dev/usb/lp address"
    assert labelmanager.DRIVER.device_refused(device, DUO) == protocol.LABEL_SIDE_TEXT
    assert labelmanager.DRIVER.device_refused('/dev/usb/lp1', DUO) == ''
    assert labelmanager.DRIVER.device_refused('usb://0x0922:0x1002', PNP) == ''
    state = labelmanager.DRIVER.status(device, DUO)
    assert (state['errors'], state['status_type']) == ([protocol.LABEL_SIDE_TEXT], 'Error occurred')
    assert _send(DUO, 'd1-12-duo', [_black(64, 10)], device=device) == protocol.LABEL_SIDE_TEXT
    assert printer.written == []


def test_standard_labels_come_out_top_first_rotated_ones_with_their_end(printer):
    # The top across the tape, its first pins first
    standard = _Label((64, 20), [(0, 0, 64, 2), (0, 0, 8, 20)])
    # Lying along the tape: its end comes out first, its top on the first pins
    rotated = _Label((30, 64), [(26, 0, 30, 64), (0, 0, 30, 8)], LabelOrientation.ROTATED)
    assert _send(PNP, 'd1-12', [standard, rotated]) == ''
    first, second = (label[3] for label in printer.labels)
    assert first[:2] == [b'\xff' * 8] * 2 and set(first[2:]) == {b'\xff' + bytes(7)}
    assert second[:4] == [b'\xff' * 8] * 4 and set(second[4:]) == {b'\xff' + bytes(7)}
    assert (len(first), len(second)) == (20, 30)


@pytest.mark.parametrize('status, errors', [
    # As thermal-label read them on a PnP (protocol.md, status.ts)
    (0x40, []), (0x00, [protocol.NO_TAPE_TEXT]), (0x50, [protocol.CUTTER_TEXT]), (0x44, [protocol.ERROR_TEXT]),
    # The general error only where no other bit tells why; bits 7, 5, 3, 1
    # and 0 are left alone (the reference, p. 25)
    (0x54, [protocol.CUTTER_TEXT]), (0x04, [protocol.NO_TAPE_TEXT]), (0x10, [protocol.NO_TAPE_TEXT, protocol.CUTTER_TEXT]),
    (0xeb, [])])
def test_status_byte(status, errors):
    assert protocol.errors(status) == errors


@pytest.mark.parametrize('status, errors', [
    (0x00, []), (0x40, []), (0x10, [protocol.CUTTER_TEXT]), (0x04, [protocol.ERROR_TEXT]), (0x54, [protocol.CUTTER_TEXT])])
def test_status_byte_of_a_printer_whose_cassette_bit_is_not_known(status, errors):
    assert protocol.errors(status, cassette=False) == errors


@pytest.mark.parametrize('model, label_size, across', [(LM280, 'd1-12-280', 58), (LM420P, 'd1-12-420p', 74), (PC2, 'd1-12-pc2', 82)])
def test_a_printer_not_known_to_set_the_cassette_bit_is_not_refused_for_it(printer, model, label_size, across):
    # Known of a PnP and a Duo only: the others are not told
    # there is no cassette by a bit nobody saw them set
    printer.status = 0x00
    assert labelmanager.DRIVER.status('/dev/usb/lp0', model)['errors'] == []
    assert _send(model, label_size, [_black(across, 3)]) == ''
    assert [len(label[3]) for label in printer.labels] == [3]
    # Their other bits count
    printer.status = 0x10
    assert labelmanager.DRIVER.status('/dev/usb/lp0', model)['errors'] == [protocol.CUTTER_TEXT]


def test_a_label_is_not_sent_without_a_cassette(printer):
    printer.status = 0x00
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == protocol.NO_TAPE_TEXT
    assert printer.written == [SYNC + ASK]


def test_a_job_stops_at_an_error_the_printer_tells_while_printing(printer):
    # Its second answer, after the first 64 rows
    printer.after = {2: 0x44}
    assert _send(PNP, 'd1-12', [_black(64, 100)]) == protocol.ERROR_TEXT
    assert printer.asked == 2 and len(printer.labels[0][3]) == 64


def test_a_printer_that_never_answered_is_printed_on_without_waiting(printer):
    printer.status = None
    started = time.monotonic()
    assert _send(PNP, 'd1-12', [_black(64, 10), _black(64, 10)]) == ''
    # The status request only, outstanding: no second one ends the job
    assert printer.asked == 1 and printer.written[:2] == [SYNC + ASK, SYNC]
    assert len(printer.written) == 2 + 4 and time.monotonic() - started < 1
    assert [len(label[3]) for label in printer.labels] == [10, 10]


def test_a_job_goes_on_without_waiting_where_the_printer_stops_answering_within_it(printer):
    # Its second answer, after the first 64 rows, does not come: the rest is
    # sent as to one that never answered, not broken off half printed
    printer.after = {2: None}
    assert _send(PNP, 'd1-12', [_black(64, 100), _black(64, 30)]) == ''
    assert [len(label[3]) for label in printer.labels] == [100, 30]
    # The request it left unanswered is the only one outstanding, polls only read its answer
    assert printer.asked == 2 and printer.written[-1] != ASK
    assert labelmanager._answer_key('/dev/usb/lp0') in dymo_protocol._asked


def test_a_printer_that_answered_late_is_printed_on_where_it_stops_answering(printer):
    printer.status = None
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    # The answer to the job's request came late, the next poll takes it
    printer.status = READY
    printer.replies.append(bytes([READY]))
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    # It answers the next job's request, then nothing within the job
    printer.after = {printer.asked + 2: None}
    assert _send(PNP, 'd1-12', [_black(64, 100)]) == ''
    assert [len(label[3]) for label in printer.labels] == [10, 100]


def test_a_printer_that_never_answered_keeps_one_request_outstanding(printer, monkeypatch):
    # Answering, it would answer each, and a piece would take one of them
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 2)
    printer.status = None
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    asked, started = printer.asked, time.monotonic()
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert printer.asked == asked and time.monotonic() - started < 1
    assert [len(label[3]) for label in printer.labels] == [10, 10]


def _unanswered_poll(printer):
    """A printer that answered before leaves the request of a poll unanswered."""
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    printer.status = None
    with pytest.raises(protocol.NoAnswer):
        labelmanager.DRIVER.status('/dev/usb/lp0', PNP)


def test_a_print_right_after_an_unanswered_poll_is_refused_without_a_second_request(printer):
    _unanswered_poll(printer)
    printer.status = READY
    # Never printed without a status, but on a printer that never answered
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == 'Could not send the label to the printer: The printer does not answer'
    assert printer.labels == [] and printer.asked == 2


def test_a_job_not_waited_for_tells_how_long_the_printer_prints_it(printer, monkeypatch):
    # As progress estimates it; paced, it was printed once its last piece was
    monkeypatch.setattr(progress, 'estimate', lambda device: (time.monotonic(), 7))
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert dymo_protocol._printing == {}
    printer.after = {printer.asked + 2: None}
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert dymo_protocol._printing[labelmanager._answer_key('/dev/usb/lp0')].until - time.monotonic() == pytest.approx(7, abs=1)


@pytest.mark.parametrize('at, taken, busy', [(3, 0, False), (5, 0.5, True), (7, 0, False)])
def test_a_job_broken_off_in_its_write_leaves_the_printer_printing_what_it_got(printer, monkeypatch, at, taken, busy):
    # After the request and SYNC, each piece and its request: a poll right
    # after reads nothing while it prints what it got after its last answer
    monkeypatch.setattr(progress, '_jobs', {})
    monkeypatch.setattr(progress, '_factors', {})
    device = '/dev/usb/lp0'
    queue = SimpleNamespace(device_specifier=device, model=PNP, label_size='d1-12')
    job = labelmanager.DRIVER.render(queue, [{'label': _black(64, 400), 'cut': True}])
    writing = printer.write

    def broken(data):
        if len(printer.written) + 1 == at:
            writing(data[:int(len(data) * taken)])
            monkeypatch.setattr(printer, 'write', writing)
            raise OSError(5, 'Input/output error')
        writing(data)
    monkeypatch.setattr(printer, 'write', broken)
    progress.start(device, labelmanager.DRIVER.label_lengths(job), labelmanager.DRIVER.print_speed(PNP, False, False))
    assert labelmanager.DRIVER.send(queue, job) != ''
    progress.finish(device, False)
    asked = printer.asked
    state = labelmanager.DRIVER.status(device, PNP)
    assert (state['status_type'] == devices.BUSY_STATUS_TYPE, printer.asked) == (busy, asked + (not busy))


def test_an_answer_tells_that_the_printer_printed_the_job_before(printer):
    dymo_protocol.printing('lp0', time.monotonic(), 5)
    assert protocol.status(printer, 'lp0') == READY
    assert dymo_protocol._printing == {}


def test_a_job_does_not_wait_for_a_printer_that_never_answered(printer, monkeypatch):
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 3)
    printer.status = None
    # Its poll leaves a request outstanding
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    assert dymo_protocol.outstanding(labelmanager._answer_key('/dev/usb/lp0'))
    started = time.monotonic()
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert time.monotonic() - started < 1


def test_late_answers_from_before_are_not_taken_for_ones_within_a_job(printer):
    _unanswered_poll(printer)
    # The answers to the poll and to another request left before come late:
    # the first is taken, the other dropped, not read as a piece printed
    printer.replies += [bytes([READY]), bytes([0x50])]
    printer.status = READY
    assert _send(PNP, 'd1-12', [_black(64, 100)]) == ''
    assert [len(label[3]) for label in printer.labels] == [100]


def test_a_job_decides_once_whether_a_request_is_outstanding(printer, monkeypatch):
    _unanswered_poll(printer)

    # 20 s after the poll, as the job looks: outstanding at first, no longer
    # once asked again
    class Clock:
        now = dymo_protocol._asked[labelmanager._answer_key('/dev/usb/lp0')] + dymo_protocol.ASK_AGAIN - 0.05

        def monotonic(self):
            self.now += 0.1
            return self.now - 0.1
    monkeypatch.setattr(dymo_protocol, 'time', Clock())
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == 'Could not send the label to the printer: The printer does not answer'
    assert printer.labels == []


def test_a_print_right_after_an_unanswered_poll_takes_its_late_answer(printer):
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    printer.status = None
    with pytest.raises(protocol.NoAnswer):
        labelmanager.DRIVER.status('/dev/usb/lp0', PNP)
    printer.replies.append(b'\x00')
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == protocol.NO_TAPE_TEXT
    assert printer.labels == []


class _SlowPrinter(_Printer):
    """Answers ESC A only delay s after it, as a LabelManager does once it
    printed what came before."""

    def __init__(self, delay):
        super().__init__()
        self.delay, self.ready = delay, []

    def feed(self, data):
        before = len(self.replies)
        super().feed(data)
        self.ready += [time.monotonic() + self.delay] * (len(self.replies) - before)

    def read(self, wait):
        if self.replies and time.monotonic() >= self.ready[0]:
            self.ready.pop(0)
            return self.replies.pop(0)
        return b''


@pytest.fixture
def slow(monkeypatch):
    """A printer that answered at once before, now only after ANSWER_WAIT
    but within PRINT_WAIT."""
    fake = _SlowPrinter(0)
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 1)
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    fake.delay = 0.5
    return fake


def test_a_job_waits_for_its_own_answer_as_long_as_for_a_piece_printed(slow):
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert [len(label[3]) for label in slow.labels] == [10] and slow.asked == 1 + 1 + 2


def test_a_job_waits_for_an_outstanding_answer_as_long_as_for_a_piece_printed(slow):
    with pytest.raises(protocol.NoAnswer):
        labelmanager.DRIVER.status('/dev/usb/lp0', PNP)
    # The poll's answer is taken, no request of its own whose answer the
    # first piece would take for its own
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert [len(label[3]) for label in slow.labels] == [10] and slow.asked == 2 + 2 and slow.replies == []


class _Behind(_SlowPrinter):
    """Answers the ESC A of each number in late only after that many s, the
    others at once, in order: the answers after a late one wait for it."""

    def __init__(self, late):
        super().__init__(0)
        self.late = late

    def feed(self, data):
        before, asked = len(self.replies), self.asked
        D1.feed(self, data)
        self.ready += [time.monotonic() + self.late.get(asked + 1 + n, 0) for n in range(len(self.replies) - before)]


def test_a_job_after_one_left_unpaced_is_paced_on_its_own_answers(monkeypatch):
    # The first piece is answered once printed, after PRINT_WAIT: the job goes
    # on unpaced, the next takes that answer from within it, asks afresh,
    # then each piece its own
    fake = _Behind({3: 0.5})
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.3)
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert fake.asked == 3
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert fake.asked == 3 + 1 + 2 and fake.replies == []


def test_a_job_does_not_wait_long_for_a_printer_that_stopped_answering(printer, monkeypatch):
    # Its poll's request is not answered within PRINT_WAIT either: refused,
    # with no request of its own to wait for
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 1)
    _unanswered_poll(printer)
    started = time.monotonic()
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == 'Could not send the label to the printer: The printer does not answer'
    assert time.monotonic() - started < protocol.PRINT_WAIT + 0.5 and printer.asked == 2


def test_a_job_reads_an_outstanding_answer_past_an_empty_packet(printer):
    # usblp tells one before it
    _unanswered_poll(printer)
    printer.status = READY
    printer.replies += [b'', bytes([READY])]
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert printer.asked == 2 + 2


def _left_printing(printer, monkeypatch, late=READY, seconds=0.5):
    """A job of 400 rows the printer stops answering in at its first piece,
    estimated to print for seconds more, whose late answer came where given."""
    monkeypatch.setattr(progress, 'estimate', lambda device: (time.monotonic(), seconds))
    printer.after = {2: None}
    assert _send(PNP, 'd1-12', [_black(64, 400)]) == ''
    if late is not None:
        printer.replies.append(bytes([late]))


def test_a_poll_of_an_answer_from_within_the_job_before_tells_it_printing(printer, monkeypatch):
    _left_printing(printer, monkeypatch, seconds=30)
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['status_type'] == devices.BUSY_STATUS_TYPE


def test_a_job_after_one_not_waited_for_prints_once_that_is_printed(printer, monkeypatch):
    # Queued, it is not refused: it asks afresh once the job before is
    # printed as estimated, as the late answer is from within that job
    _left_printing(printer, monkeypatch)
    printer.status = READY
    started = time.monotonic()
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert time.monotonic() - started >= 0.4 and [len(label[3]) for label in printer.labels] == [400, 10]


def test_a_late_answer_that_tells_an_error_is_told(printer, monkeypatch):
    # Once the job before is printed
    _left_printing(printer, monkeypatch, late=0x00)
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == protocol.NO_TAPE_TEXT
    assert len(printer.labels) == 1


def test_a_job_reads_nothing_from_a_printer_that_never_answered_while_the_job_before_prints(printer, monkeypatch):
    key = labelmanager._answer_key('/dev/usb/lp0')
    dymo_protocol._answered[key] = False
    dymo_protocol.printing(key, time.monotonic(), 0.5)
    printer.status = None
    read, started = [], time.monotonic()
    reading = printer.read
    monkeypatch.setattr(printer, 'read', lambda wait: read.append(time.monotonic() - started) or reading(wait))
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert min(read) >= 0.4


def test_a_job_reads_nothing_while_the_job_before_prints(printer, monkeypatch):
    # A read may stop the head, see protocol.printed()
    _left_printing(printer, monkeypatch)
    printer.status = READY
    read, started = [], time.monotonic()
    reading = printer.read
    monkeypatch.setattr(printer, 'read', lambda wait: read.append(time.monotonic() - started) or reading(wait))
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert min(read) >= 0.4


def test_a_request_not_answered_once_the_job_before_is_printed_is_not_answered(printer, monkeypatch):
    _left_printing(printer, monkeypatch, late=None)
    started = time.monotonic()
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == 'Could not send the label to the printer: The printer does not answer'
    assert time.monotonic() - started >= 0.4 and len(printer.labels) == 1


def test_a_printer_that_never_answered_is_not_asked_again_where_its_answer_came(printer):
    # Behind an empty packet, as usblp tells them
    printer.status = None
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    asked = printer.asked
    printer.status = READY
    printer.replies += [b'', bytes([READY])]
    # That answer is from before the job before: asked afresh, then each piece
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert printer.asked == asked + 1 + 2


def test_a_poll_while_the_job_before_prints_tells_it_printing_without_asking(printer):
    # Its request would wait behind the job before
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    dymo_protocol.printing(labelmanager._answer_key('/dev/usb/lp0'), time.monotonic(), 5)
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['status_type'] == devices.BUSY_STATUS_TYPE
    assert printer.asked == 1


def test_a_printer_slower_than_estimated_is_waited_for(monkeypatch):
    # It answers what came after the job before only once it printed that
    fake = _Behind({})
    monkeypatch.setattr(protocol, 'connect', lambda device: fake)
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    dymo_protocol.printing(labelmanager._answer_key('/dev/usb/lp0'), time.monotonic(), 0.3)
    fake.late = {2: 0.25}
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert [len(label[3]) for label in fake.labels] == [10]


def test_a_job_tells_that_it_waits_for_the_job_before(printer, monkeypatch):
    # Neither its time left nor how fast the printer prints count the wait
    told = []
    monkeypatch.setattr(progress, 'paused', lambda device, reason: told.append(reason))
    monkeypatch.setattr(progress, 'resumed', lambda device: told.append('started'))
    dymo_protocol.printing(labelmanager._answer_key('/dev/usb/lp0'), time.monotonic(), 0.1)
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == ''
    assert told == [None, dymo.PRINTING_BEFORE, 'started']


def test_a_request_waits_behind_the_job_before_as_long_as_that_may_print():
    # Also past ASK_AGAIN: asked again, the answers to both would be taken for one
    dymo_protocol._answered['lp0'] = True
    dymo_protocol.printing('lp0', time.monotonic(), 30)
    dymo_protocol.left_unanswered('lp0', time.monotonic() - dymo_protocol.ASK_AGAIN - 1)
    assert dymo_protocol.outstanding('lp0')


def test_a_poll_unanswered_before_the_job_before_is_printed_at_the_latest_tells_it_printing(printer):
    # Printers rarely reach the speed of their product sheet
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == []
    dymo_protocol.printing(labelmanager._answer_key('/dev/usb/lp0'), time.monotonic(), 1)
    time.sleep(1.05)
    printer.status = None
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['status_type'] == devices.BUSY_STATUS_TYPE
    assert printer.asked == 2


def test_a_printer_that_stopped_answering_is_not_printed_on(printer):
    key = '/dev/usb/lp0'
    assert protocol.status(printer, key) == READY
    printer.status = None
    assert _send(PNP, 'd1-12', [_black(64, 10)]) == 'Could not send the label to the printer: The printer does not answer'
    assert printer.labels == []


def test_one_status_request_is_outstanding_at_most(printer):
    printer.status = None
    for _ in range(4):
        with pytest.raises(protocol.NoAnswer):
            protocol.status(printer, 'lp0')
    assert printer.asked == 1
    # Its answer came late, it is taken
    printer.replies.append(b'\x00')
    assert protocol.status(printer, 'lp0') == 0x00 and printer.asked == 1


def test_the_status_request_left_unanswered_is_kept_as_for_the_labelwriters(printer):
    # One rule for both, see dymo.protocol.asked()
    printer.status = None
    with pytest.raises(dymo_protocol.NoAnswer):
        protocol.status(printer, 'lp0')
    assert dymo_protocol.never_answered('lp0') and 'lp0' in dymo_protocol._asked


def test_what_both_dymo_drivers_share_is_the_labelwriters():
    # The key above all, under which dymo.protocol.asked() keeps the state of
    # each printer for both
    assert labelmanager._answer_key is dymo._answer_key and labelmanager._plain is dymo._plain
    assert labelmanager.LabelManager.device_patterns is dymo.Dymo.device_patterns
    assert labelmanager.LabelManager.resolution_problem is dymo.Dymo.resolution_problem
    assert not hasattr(protocol, 'UsbConnection')


def test_an_answer_from_before_a_job_is_not_taken_for_one_within_it(printer):
    # E.g. the late answer to a request before, dropped by the job's own
    printer.replies.append(bytes([0x50]))
    assert _send(PNP, 'd1-12', [_black(64, 100)]) == ''
    assert [len(label[3]) for label in printer.labels] == [100]


def test_a_job_drops_answers_from_before_once(printer, monkeypatch):
    empty, read = [], printer.read

    def counted(wait):
        got = read(wait)
        if not got:
            empty.append(wait)
        return got
    monkeypatch.setattr(printer, 'read', counted)
    assert _send(PNP, 'd1-12', [_black(64, 200)]) == ''
    # Before its status request only: on PyUSB an empty read waits for its
    # timeout, the head would stop between the pieces
    assert len(printer.labels[0][3]) == 200 and printer.asked == 1 + 5
    assert len(empty) == 1


def test_a_job_works_out_the_key_of_its_printer_once(printer, monkeypatch):
    looked = []
    known = devices.known_device_id
    monkeypatch.setattr(devices, 'known_device_id', lambda device: looked.append(device) or known(device))
    assert _send(PNP, 'd1-12', [_black(64, 100)]) == ''
    assert looked == ['/dev/usb/lp0']


def test_a_status_query_reaches_a_printer_left_in_the_middle_of_a_row(printer):
    # A job broken off after 3 of the 8 bytes of a row
    printer.feed(protocol.TAPE_TYPE + protocol.BYTES_PER_LINE + bytes([8]) + protocol.SYN + b'\xff' * 3)
    printer.status = 0x00
    assert labelmanager.DRIVER.status('/dev/usb/lp0', PNP)['errors'] == [protocol.NO_TAPE_TEXT]
    assert printer.asked == 1


def test_status_of_a_printer(printer):
    state = labelmanager.DRIVER.status('/dev/usb/lp0', PNP)
    assert (state['errors'], state['status_type'], state['media_type'], state['model']) == (
        [], 'Reply to status request', 'Tape', PNP)
    printer.status = 0x00
    state = labelmanager.DRIVER.status('/dev/usb/lp0', PNP)
    assert (state['errors'], state['status_type']) == ([protocol.NO_TAPE_TEXT], 'Error occurred')
    assert printer.written == [SYNC + ASK] * 2


# As LPrint lists them in lprint-dymo.h, in other spellings, and devices of
# DYMO it does not print on or of other makers
@pytest.mark.parametrize('device_id, model', [
    ('MFG:DYMO;MDL:LabelMANAGER PNP ;', PNP),
    ('MFG:DYMO;MDL:LabelMANAGER PC II ;', PC2),
    ('MANUFACTURER:dymo;MODEL: LabelManager  PnP;CLASS:PRINTER;', PNP),
    ('MFG:DYMO;MDL:LabelMANAGER PC ;', None),
    ('MFG:DYMO;MDL:LabelMANAGER 400 ;', None),
    ('MFG:DYMO;MDL:LabelPOINT 350 ;', None),
    # The two sides of a Duo, each a printer of its own
    ('MFG:DYMO;MDL:LabelWriter 450 DUO Tape;', DUO),
    ('MFG:DYMO;MDL:LabelWriter 450 DUO Label;', None),
    ('MFG:DYMO;MDL:LabelWriter 450;', None),
    ('MFG:ACME;MDL:LabelManager PnP;', None),
    ('MDL:LabelManager PnP;', None)])
def test_known_by_its_device_id(device_id, model):
    assert labelmanager.DRIVER.model_in(device_id) == model
    # A LabelWriter is no LabelManager and the other way round
    assert dymo.DRIVER.model_in(device_id) is None or model is None
    if model:
        assert drivers.told_model(device_id) == model


# labelle's constants.py: switched to printing and before
@pytest.mark.parametrize('device, model', [
    ('usb://0x0922:0x1001', PNP), ('usb://0x0922:0x1002/12345', PNP),
    ('usb://0x0922:0x1005', LM280), ('usb://0x0922:0x1006', LM280),
    ('usb://0x0922:0x1003', LM420P), ('usb://0x0922:0x1004', LM420P),
    ('usb://0x0922:0x001C', PC2),
    # The LabelManager PC, the Wireless PnP, LabelWriters and others
    ('usb://0x0922:0x0011', None), ('usb://0x0922:0x1008', None), ('usb://0x0922:0x0020', None),
    ('usb://0x0922:0x0023', None), ('usb://0x04f9:0x1002', None), ('usbip://192.0.2.5', None), ('simulation', None)])
def test_a_printer_that_tells_no_device_id_is_known_by_its_usb_ids(monkeypatch, device, model):
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: '')
    assert labelmanager.DRIVER.model_of(device) == model
    if model:
        assert dymo.DRIVER.model_of(device) is None
        # Its tape commands only, also where another model is configured
        assert drivers.resolve(device, 'DYMO/LabelWriter-450') == (labelmanager.DRIVER, model)


@pytest.mark.parametrize('device_id, model', [
    # A LabelManager its device ID does not name, by its product ID
    ('MFG:DYMO;MDL:LabelManager 280;', LM280), ('MFG:DYMO;CMD:;', LM280),
    ('MFG:DYMO;MDL:LabelWriter 450;', None), ('MFG:ACME;MDL:Tape 280;', None)])
def test_a_device_id_counts_before_the_usb_ids(device_id, model):
    assert labelmanager.DRIVER.model_of('usb://0x0922:0x1006', device_id) == model


def test_usblp_tells_the_usb_ids(tmp_path, monkeypatch):
    _usblp(tmp_path, monkeypatch, '0922', '1004')
    assert labelmanager.DRIVER.model_of('file:///dev/usb/lp0') == LM420P
    assert drivers.resolve('file:///dev/usb/lp0', 'Unknown') == (labelmanager.DRIVER, LM420P)
    assert dymo.DRIVER.model_of('file:///dev/usb/lp0') is None


def test_usblp_tells_the_sides_of_a_duo_apart(tmp_path, monkeypatch):
    _usblp(tmp_path, monkeypatch, '0922', '0023')
    device_id = tmp_path / 'usbmisc' / 'lp0' / 'device' / 'ieee1284_id'
    device_id.write_text('MFG:DYMO;CMD: ;MDL:LabelWriter 450 DUO Tape;CLS:PRINTER;')
    # Also where another model is configured, e.g. a PC II
    for configured in ('Unknown', 'DYMO/LabelManager-PC-II', 'DYMO/LabelWriter-450'):
        assert drivers.resolve('file:///dev/usb/lp0', configured) == (labelmanager.DRIVER, DUO)
    device_id.write_text('MFG:DYMO;CMD: ;MDL:LabelWriter 450 DUO Label;CLS:PRINTER;')
    assert drivers.resolve('file:///dev/usb/lp0', DUO) == (dymo.DRIVER, 'DYMO/LabelWriter-450')
    # Its product ID alone does not tell the side
    device_id.unlink()
    assert labelmanager.DRIVER.model_of('file:///dev/usb/lp0') is None


@pytest.mark.parametrize('model, sizes', [
    (PNP, ['d1-12', 'd1-6', 'd1-9']), (LM280, ['d1-12-280', 'd1-6-280', 'd1-9-280']),
    (LM420P, ['d1-12-420p', 'd1-6-420p', 'd1-9-420p', 'd1-19-420p']), (PC2, ['d1-12-pc2', 'd1-9-pc2', 'd1-24-pc2']),
    (DUO, ['d1-12-duo', 'd1-6-duo', 'd1-9-duo', 'd1-19-duo', 'd1-24-duo'])])
def test_tapes_of_the_printers(model, sizes):
    from app.labeldesigner.label_names import label_dpi, label_name
    assert tape.takes(model) == sizes
    # 12 mm assumed where none is set
    assert tape.assumed_size(model, '62') == sizes[0]
    assert {label_name(tape.SIZES[size]) for size in sizes} <= {f'{w} mm tape (DYMO D1)' for w in (6, 9, 12, 19, 24)}
    assert all(label_dpi(size, False) == 180 for size in sizes)


@pytest.mark.parametrize('saved, model, printed', [
    ('d1-12', LM280, 'd1-12-280'), ('d1-12-280', PNP, 'd1-12'), ('d1-12-pc2', LM420P, 'd1-12-420p'),
    ('d1-9', PC2, 'd1-9-pc2'), ('d1-9-420p', LM280, 'd1-9-280'), ('d1-9-280', PNP, 'd1-9'), ('d1-6-420p', LM280, 'd1-6-280'),
    ('d1-24-pc2', DUO, 'd1-24-duo'), ('d1-19-duo', LM420P, 'd1-19-420p'),
    # Tapes the model does not take, and other paper, stay as saved
    ('d1-24-pc2', PNP, 'd1-24-pc2'), ('d1-6', PC2, 'd1-6'), ('pt12', PNP, 'pt12'), ('12', LM420P, '12')])
def test_a_label_prints_on_the_same_tape_of_another_model(saved, model, printed):
    assert labelmanager.DRIVER.label_for(saved, model) == printed
    assert tape.same_paper(saved, model) == printed


def test_a_printer_of_no_known_model_takes_each_tape_once():
    assert [size for size in tape.takes(None) if size.startswith('d1-')] == ['d1-12', 'd1-6', 'd1-9', 'd1-19-420p', 'd1-24-pc2']


def test_capabilities():
    caps = labelmanager.DRIVER.capabilities(LM280)
    # Cut by hand after the tape between head and cutter
    assert (caps['cutter'], caps['manual_cutter'], caps['leaves_turned'], caps['lead_mm']) == (False, True, True, 8.1)
    assert (caps['qualities'], caps['high_res'], caps['vendor'], caps['model_shown']) == (['quality'], False, 'DYMO', 'LabelManager 280')
    # mm/s as DYMO names them, and the tape fed after a label
    assert labelmanager.DRIVER.print_speed(LM280, False, False) == (15, pytest.approx(16.2 / 15))
    assert [labelmanager.DRIVER.print_speed(model, True, False)[0] for model in labelmanager.MODELS] == [12, 15, 12, 10, 10]


@pytest.mark.parametrize('model', labelmanager.MODELS)
def test_a_label_is_cut_with_as_much_blank_tape_after_it_as_before_it(model):
    caps = labelmanager.DRIVER.capabilities(model)
    assert caps['trail_mm'] == caps['lead_mm'] > 0
    # Both are fed after the label, the one before it is that of the label before
    assert caps['lead_mm'] + caps['trail_mm'] == pytest.approx(labelmanager.FEED[model] * 25.4 / labelmanager.DPI, abs=0.1)


def test_capabilities_of_a_duo():
    caps = labelmanager.DRIVER.capabilities(DUO)
    # Its automatic cutter is 53 rows of 180 dpi after its head
    assert (caps['cutter'], caps['manual_cutter'], caps['cuts_each'], caps['leaves_turned'], caps['lead_mm']) == (True, False, False, True, 7.5)
    assert (caps['qualities'], caps['model_shown']) == (['quality'], 'LabelWriter 450 Duo Tape')


@pytest.mark.parametrize('model, name', [(PNP, 'LabelManager PnP'), (LM280, 'LabelManager 280'),
                                         (LM420P, 'LabelManager 420P'), (PC2, 'LabelManager PC II'),
                                         (DUO, 'LabelWriter 450 Duo Tape')])
def test_models_are_named_plainly(model, name):
    from app.labeldesigner.drivers.base import shown
    assert shown(model) == f'DYMO {name}'


def test_refusals_name_the_printer_plainly(tmp_path, printer):
    from app.labeldesigner import refusals
    client = make_client(tmp_path, model=PNP, printer='file:///dev/usb/lp_dymo')
    job = {'print_type': 'text', 'text': TEXT}
    r = client.post('/labeldesigner/api/print', data={**job, 'label_size': 'd1-19-420p'})
    message = 'The label size 19 mm tape (DYMO D1) cannot be printed on a DYMO LabelManager PnP'
    assert (r.status_code, r.get_json()['message']) == (400, message)
    r = client.post('/labeldesigner/api/print', data={**job, 'label_size': 'd1-12', 'high_res': '1'})
    assert r.get_json()['message'] == 'The DYMO LabelManager PnP printer cannot print at 600 dpi, turn off 600 dpi printing'
    assert message in refusals.MESSAGES and r.get_json()['message'] in refusals.MESSAGES
    assert set(protocol.TEXTS) <= set(refusals.MESSAGES)
    assert printer.written == []


class FakeLabelManager(D1):
    """A LabelManager as D1 reads it on a pseudo terminal, as usblp's
    device, which keeps what it gets."""

    def __init__(self, status=READY):
        super().__init__(status)
        self.data = b''
        self.master, self.slave = os.openpty()
        tty.setraw(self.slave)
        self.path = os.ttyname(self.slave)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                return
            self.data += data
            self.feed(data)
            while self.replies:
                os.write(self.master, self.replies.pop(0))

    def close(self):
        os.close(self.slave)
        os.close(self.master)


@pytest.fixture
def labelmanager_on_usblp():
    fake = FakeLabelManager()
    yield fake
    fake.close()


def test_two_copies_printed_through_usblp(tmp_path, labelmanager_on_usblp):
    fake = labelmanager_on_usblp
    client = make_client(tmp_path, model=LM420P, printer=f'file://{fake.path}')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'd1-12-420p', 'print_type': 'text', 'text': TEXT,
                                                             'print_count': '2'})
    assert outcome(client, response) == ('printed', '')
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not fake.data.endswith(ASK):
        time.sleep(0.05)
    assert fake.data.startswith(SYNC + ASK)
    assert [(tape_type, dot_tab, width, fed) for tape_type, dot_tab, width, _, fed in fake.labels] == [(0, 3, 11, 115)] * 2
    rows = len(fake.labels[0][3])
    # Asked before the job, then after each 64 rows at most
    assert rows and fake.asked == 1 + -(-(rows + 115) * 2 // 64)


@pytest.mark.parametrize('cut, cuts', [('each', [1, 2]), ('last', [2]), ('none', [])])
def test_a_duo_cuts_as_asked_through_usblp(tmp_path, labelmanager_on_usblp, cut, cuts):
    fake = labelmanager_on_usblp
    fake.rest = (b'\x10' * 7,)
    client = make_client(tmp_path, model=DUO, printer=f'file://{fake.path}')
    response = client.post('/labeldesigner/api/print', data={'label_size': 'd1-19-duo', 'print_type': 'text', 'text': TEXT,
                                                             'print_count': '2', 'cut': cut})
    assert outcome(client, response) == ('printed', '')
    assert fake.cuts == cuts
    assert [(dot_tab, width, fed) for _, dot_tab, width, _, fed in fake.labels] == [(1, 13, 106)] * 2


class Endpoint:
    """An endpoint of the interface number of device, which a transfer
    claims as PyUSB does."""

    def __init__(self, address, printer, device, number):
        self.bEndpointAddress, self.printer, self.device, self.number = address, printer, device, number
        # Whether the printer answers in reports of a full packet, as HID does
        self.wMaxPacketSize, self.reports = 64, False

    def write(self, data, timeout):
        self.device.claim(self.number)
        self.printer.write(data)

    def read(self, length, timeout):
        self.device.claim(self.number)
        if not self.printer.replies:
            raise USBTimeoutError('Operation timed out')
        reply, size = self.printer.replies.pop(0), self.wMaxPacketSize & 0x7ff
        if self.reports:
            reply = reply.ljust(size, b'\0')
        # A full packet does not end a transfer asked for more: libusb waits
        # for the next one, PyUSB times out and drops it
        if len(reply) == size < length:
            raise USBTimeoutError('Operation timed out')
        return reply


class Interface:
    def __init__(self, kind, number, printer, device):
        self.bInterfaceClass, self.bInterfaceNumber, self.bAlternateSetting = kind, number, 0
        # Bulk on the printer interface, interrupt on HID, both 64 bytes
        self.endpoints = [Endpoint(0x85 if kind == 7 else 0x81, printer, device, number),
                          Endpoint(0x05 if kind == 7 else 0x01, printer, device, number)]


class Device:
    """A LabelManager on USB with interfaces of the classes given, 7 a
    printer, 8 a USB drive, 3 HID, each held by a driver of the kernel."""

    def __init__(self, product, classes, serial='01234'):
        self.idVendor, self.idProduct, self.bDeviceClass, self.iSerialNumber, self.serial = 0x0922, product, 0, 3, serial
        self.printer = _Printer()
        self.interfaces = [Interface(kind, number, self.printer, self) for number, kind in enumerate(classes)]
        self.bound, self.calls = set(range(len(classes))), []
        # How often a driver of the kernel takes an interface again before it
        # is claimed, as usbhid binds in its own time
        self.claimed, self.rebinds = set(), 0
        # How often a driver lets go of an interface just as it is detached
        self.lets_go = 0

    def claim(self, number):
        if number in self.claimed:
            return
        if self.rebinds:
            self.rebinds -= 1
            self.bound.add(number)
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
        if self.lets_go:
            # It let go between the question and the detach
            self.lets_go -= 1
            self.bound.discard(number)
            raise USBError(errno.ENOENT, 'Entity not found')
        self.bound.discard(number)

    def attach_kernel_driver(self, number):
        self.calls.append(('attach', number))
        self.bound.add(number)


class USBError(OSError):
    pass


class USBTimeoutError(USBError):
    pass


@pytest.fixture
def pyusb(monkeypatch):
    """A fake PyUSB with the devices of its list."""
    found = []
    libusb = object()

    def find(find_all, backend, custom_match=None, idVendor=None):
        assert backend is libusb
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


@pytest.mark.parametrize('classes, used', [
    # Switched to printing: its printer interface; else HID, as labelle
    # prints on it, never the USB drive's interface
    ([7, 8, 3], 0), ([8, 3], 1), ([3], 0)])
def test_printed_on_its_printer_or_hid_interface(pyusb, classes, used):
    device = Device(0x1002 if 7 in classes else 0x1001, classes)
    pyusb.append(device)
    queue = SimpleNamespace(device_specifier='usb://0x0922:0x%04x/01234' % device.idProduct, model=PNP, label_size='d1-12')
    assert labelmanager.DRIVER.status(queue.device_specifier, PNP)['errors'] == []
    assert labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': _black(64, 10), 'cut': True}])) == ''
    assert [len(label[3]) for label in device.printer.labels] == [10]
    # Its driver given back after each
    assert device.calls == [('detach', used), 'dispose', ('attach', used)] * 2
    assert device.bound == set(range(len(classes)))


def test_a_printer_whose_kernel_takes_its_interface_again_is_printed_on(pyusb):
    device = Device(0x1001, [8, 3])
    # usbhid binds again in its own time once the configuration is set
    device.rebinds = 1
    pyusb.append(device)
    queue = SimpleNamespace(device_specifier='usb://0x0922:0x1001/01234', model=PNP, label_size='d1-12')
    assert labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': _black(64, 10), 'cut': True}])) == ''
    assert [len(label[3]) for label in device.printer.labels] == [10]
    # Given back once
    assert device.calls.count(('attach', 1)) == 1 and device.bound == {0, 1}


def test_a_printer_on_hid_is_read_one_packet_at_a_time(pyusb):
    device = Device(0x1001, [8, 3])
    # Reports of 8 bytes, as long as the packets of its endpoint
    for endpoint in device.interfaces[1].endpoints:
        endpoint.wMaxPacketSize, endpoint.reports = 8, True
    pyusb.append(device)
    device.printer.status = 0x00
    assert labelmanager.DRIVER.status('usb://0x0922:0x1001/01234', PNP).get('errors') == [protocol.NO_TAPE_TEXT]


def test_a_printer_on_hid_is_read_packets_of_their_size_without_the_extra_transactions(pyusb):
    device = Device(0x1001, [8, 3])
    # 64 bytes, bits 11 and 12 count extra transactions of a high-speed endpoint
    for endpoint in device.interfaces[1].endpoints:
        endpoint.wMaxPacketSize, endpoint.reports = 0x0840, True
    pyusb.append(device)
    device.printer.status = 0x00
    assert labelmanager.DRIVER.status('usb://0x0922:0x1001/01234', PNP).get('errors') == [protocol.NO_TAPE_TEXT]


def test_a_printer_on_hid_gives_no_more_than_asked_for(pyusb):
    device = Device(0x1001, [8, 3])
    for endpoint in device.interfaces[1].endpoints:
        endpoint.wMaxPacketSize, endpoint.reports = 8, True
    pyusb.append(device)
    printer = backends.UsbHidPrinter('usb://0x0922:0x1001/01234')
    device.printer.replies.append(bytes([READY]))
    assert printer.read(1) == bytes([READY])
    printer.dispose()


class _Clock:
    """backends' time: sleep() moves it on, nothing waits."""

    def __init__(self):
        self.now, self.paused = 1000.0, []

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.paused.append(seconds)
        self.now += seconds


@pytest.mark.parametrize('rebinds', [2, 10])
def test_a_printer_whose_kernel_takes_its_interface_again_for_a_while_is_printed_on(pyusb, monkeypatch, rebinds):
    clock = _Clock()
    monkeypatch.setattr(backends, 'time', clock)
    device = Device(0x1001, [8, 3])
    # A slow bind, e.g. on a Raspberry Pi or behind a hub
    device.rebinds = rebinds
    pyusb.append(device)
    queue = SimpleNamespace(device_specifier='usb://0x0922:0x1001/01234', model=PNP, label_size='d1-12')
    assert labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': _black(64, 10), 'cut': True}])) == ''
    assert [len(label[3]) for label in device.printer.labels] == [10]
    assert clock.paused.count(backends.CLAIM_PAUSE) == rebinds


def test_a_printer_whose_kernel_keeps_its_interface_is_given_up_after_a_second(pyusb, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(backends, 'time', clock)
    device = Device(0x1001, [8, 3])
    device.rebinds = 1000
    pyusb.append(device)
    queue = SimpleNamespace(device_specifier='usb://0x0922:0x1001/01234', model=PNP, label_size='d1-12')
    assert labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': _black(64, 10), 'cut': True}])) == \
        'Could not send the label to the printer: The printer is in use by another program'
    waited = sum(pause for pause in clock.paused if pause == backends.CLAIM_PAUSE)
    assert backends.CLAIM_WAIT <= waited <= backends.CLAIM_WAIT + 2 * backends.CLAIM_PAUSE


def test_a_printer_whose_kernel_lets_go_just_as_it_is_detached_is_printed_on(pyusb):
    device = Device(0x1001, [8, 3])
    device.lets_go = 1
    pyusb.append(device)
    queue = SimpleNamespace(device_specifier='usb://0x0922:0x1001/01234', model=PNP, label_size='d1-12')
    assert labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': _black(64, 10), 'cut': True}])) == ''
    assert [len(label[3]) for label in device.printer.labels] == [10]
    # Given back: a driver that let go of it to bind again is not left without
    assert device.calls.count(('attach', 1)) == 1 and device.bound == {0, 1}


def test_a_printer_on_hid_keeps_the_rest_of_a_packet_for_the_next_read(pyusb):
    device = Device(0x1001, [8, 3])
    for endpoint in device.interfaces[1].endpoints:
        endpoint.wMaxPacketSize, endpoint.reports = 8, True
    pyusb.append(device)
    printer = backends.UsbHidPrinter('usb://0x0922:0x1001/01234')
    device.printer.replies.append(bytes([READY, 0x11]))
    assert (printer.read(1), printer.read(1), printer.read(6)) == (bytes([READY]), b'\x11', bytes(6))
    printer.dispose()


def test_a_printer_that_shows_a_usb_drive_only_is_refused(pyusb, tmp_path):
    device = Device(0x1005, [8])
    pyusb.append(device)
    address = 'usb://0x0922:0x1005'
    state = labelmanager.DRIVER.status(address, LM280)
    assert (state['errors'], state['status_type']) == ([protocol.USB_DRIVE_TEXT], 'Error occurred')
    queue = SimpleNamespace(device_specifier=address, model=LM280, label_size='d1-12-280')
    assert labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': _black(58, 10), 'cut': True}])) == \
        protocol.USB_DRIVE_TEXT
    # Its USB drive is left alone
    assert [call for call in device.calls if call != 'dispose'] == [] and device.bound == {0}


def test_a_printer_whose_interface_has_no_endpoints_is_not_taken_for_a_usb_drive(pyusb):
    device = Device(0x1001, [8, 3])
    # Its HID interface without the one it is written to
    device.interfaces[1].endpoints = device.interfaces[1].endpoints[:1]
    pyusb.append(device)
    address = 'usb://0x0922:0x1001/01234'
    with pytest.raises(ValueError):
        labelmanager.DRIVER.status(address, PNP)
    queue = SimpleNamespace(device_specifier=address, model=PNP, label_size='d1-12')
    assert labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': _black(64, 10), 'cut': True}])) == \
        devices.NOT_SENT_LOGGED
    assert device.printer.written == []
    # Its interface given back to the kernel each time
    assert device.calls == [('detach', 1), 'dispose', ('attach', 1)] * 2


def test_a_printer_that_shows_a_usb_drive_only_is_told_in_plain_words_to_switch_it():
    # It promises no steps the setup guide does not give, and names no file
    # of the repository, which a Docker install does not have
    assert protocol.USB_DRIVE_TEXT == 'The printer shows up as a USB drive only, switch it to printing first'
    with open(os.path.join(os.path.dirname(__file__), '..', '..', 'docs', 'setup.md'), encoding='utf-8') as fh:
        assert any('USB drive only' in paragraph and 'usb_modeswitch' in paragraph for paragraph in fh.read().split('\n\n'))


def test_found_on_usb_also_on_hid(pyusb, tmp_path, monkeypatch):
    from app.labeldesigner import printer as printer_module
    # Not switched to printing, switched with usblp holding it, and one
    # showing a USB drive only
    hid, held, drive = Device(0x1001, [8, 3], serial='A1'), Device(0x1004, [7, 8, 3], serial='B2'), Device(0x1005, [8], serial='C3')
    pyusb.extend([hid, held, drive])
    assert backends.found_printers(backends.listing()) == ([('usb://0x0922:0x1001/A1', ''), ('usb://0x0922:0x1005/C3', '')], [], {})
    # Only those of a driver that lists them, see Driver.usb_hid_ids
    listed = labelmanager.DRIVER.usb_hid_ids
    monkeypatch.setattr(labelmanager.DRIVER, 'usb_hid_ids', frozenset())
    assert backends.found_printers(backends.listing()) == ([], [], {})
    monkeypatch.setattr(labelmanager.DRIVER, 'usb_hid_ids', listed)
    monkeypatch.setattr(devices, 'found_usb_printers', FOUND_USB_PRINTERS)
    monkeypatch.setattr(devices, 'usb_listing', USB_LISTING)
    monkeypatch.setattr(printer_module, 'USB_PRINTER_DEVICES', [])
    monkeypatch.setattr(printer_module, '_last_scan_ts', 0)
    monkeypatch.setattr(printer_module, '_cached_printers', [])
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = '?'
    found = client.get('/labeldesigner/api/printer_status').get_json()['printers']
    assert [(p['path'], p['model'], p['errors']) for p in found] == [
        ('usb://0x0922:0x1001/A1', PNP, []), ('usb://0x0922:0x1005/C3', LM280, [protocol.USB_DRIVE_TEXT]), ('simulation', 'QL-800', [])]
    assert found[0]['tape']['id'] == 'd1-12' and found[0]['tape']['assumed']
    # Its driver not taken away, only let go of as each one listed
    assert [call for call in held.calls if call != 'dispose'] == []


def test_a_labelmanager_on_hid_is_not_told_as_a_printer_no_driver_prints_on(pyusb):
    # A PnP not switched to printing is printed on, a LabelManager 400 is not
    pyusb.extend([Device(0x1001, [8, 3], serial='A1'), Device(0x0013, [3], serial='D4')])
    assert backends.found_devices(backends.listing(), {labelmanager.VENDOR_ID}) == [(0x0922, 0x0013)]


def test_the_search_goes_through_the_usb_devices_once(pyusb, monkeypatch):
    pyusb.extend([Device(0x1001, [8, 3], serial='A1'), Device(0x1002, [7, 8, 3], serial='B2')])
    usb, looked = sys.modules['usb'], []
    find = usb.core.find
    monkeypatch.setattr(usb.core, 'find', lambda **kwargs: looked.append(kwargs) or find(**kwargs))
    # The one switched to printing is held by usblp
    assert backends.found_printers(backends.listing()) == ([('usb://0x0922:0x1001/A1', '')], [], {})
    assert len(looked) == 1


def test_a_printer_on_hid_is_looked_for_its_device_id_once(pyusb, monkeypatch):
    pyusb.append(Device(0x1001, [8, 3], serial='A1'))
    usb, looked = sys.modules['usb'], []
    find = usb.core.find
    monkeypatch.setattr(usb.core, 'find', lambda **kwargs: looked.append(kwargs) or find(**kwargs))
    # It has none to tell without a printer interface, as each driver that
    # asks for its model learns
    assert [devices.usb_device_id('usb://0x0922:0x1001/A1') for _ in range(3)] == [''] * 3
    assert len(looked) == 1


@pytest.mark.parametrize('vendor, product', [
    # A security key, a DYMO scale: HID devices, no LabelManagers
    (0x1050, 0x0407), (0x0922, 0x8003)])
def test_a_request_naming_another_hid_device_is_refused_untouched(pyusb, tmp_path, vendor, product):
    other = Device(product, [3])
    other.idVendor = vendor
    pyusb.append(other)
    address = 'usb://0x%04x:0x%04x' % (vendor, product)
    client = make_client(tmp_path)
    r = client.post('/labeldesigner/api/print', data={'printer': address, 'model': PNP, 'label_size': 'd1-12', 'print_type': 'text',
                                                      'text': TEXT})
    assert outcome(client, r) == ('failed', 'Could not send the label to the printer: The printer is switched off or not connected')
    with pytest.raises(FileNotFoundError):
        labelmanager.DRIVER.status(address, PNP)
    # Neither its driver taken away nor anything written
    assert other.calls == [] and other.printer.written == []


def test_a_printer_of_another_maker_is_reached_on_its_printer_interface_only(pyusb):
    other = Device(0x2042, [7, 3])
    other.idVendor = 0x04f9
    pyusb.append(other)
    with protocol.connect('usb://0x04f9:0x2042') as c:
        # As any printer on PyUSB
        assert isinstance(c.printer, backends.UsbPrinter)
    assert other.calls == [('detach', 0), 'dispose', ('attach', 0)]
    hid = Device(0x2042, [3])
    hid.idVendor = 0x04f9
    pyusb[:] = [hid]
    with pytest.raises(FileNotFoundError):
        protocol.connect('usb://0x04f9:0x2042')
    assert hid.calls == []


def test_a_job_is_printed_also_where_the_kernel_does_not_take_its_interface_back(pyusb, caplog):
    caplog.set_level(logging.DEBUG, logger=backends.__name__)
    device = Device(0x1001, [8, 3])

    def attach(number):
        raise USBError('No such device (it may have been disconnected)')
    device.attach_kernel_driver = attach
    pyusb.append(device)
    address = 'usb://0x0922:0x1001/01234'
    assert labelmanager.DRIVER.status(address, PNP)['errors'] == []
    queue = SimpleNamespace(device_specifier=address, model=PNP, label_size='d1-12')
    assert labelmanager.DRIVER.send(queue, labelmanager.DRIVER.render(queue, [{'label': _black(64, 10), 'cut': True}])) == ''
    assert [len(label[3]) for label in device.printer.labels] == [10]
    assert 'not given back' in caplog.text
