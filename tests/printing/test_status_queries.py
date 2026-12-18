"""Status queries of one printer at the same time, see devices.device_lock():
one that finds the printer held by another waits for it to let go and asks
the printer then; past the time it waits, the printer is told as being asked."""
import contextlib
import fcntl
import threading
import time

import pytest

from app.labeldesigner import printer as printers
from app.labeldesigner.drivers import base, devices
from app.labeldesigner.drivers import cat, dymo, escpos, labelmanager, nelko, niimbot, phomemo, puqu, tspl, zpl
from app.labeldesigner.drivers.brother import usb
from app.labeldesigner.drivers.vc500w import status as vc500w

DEVICE = '/dev/usb/lp0'
KEY = devices.lock_key(DEVICE)
SLOT = devices._lock_slot(KEY)
LAST = {'model': 'QL-800', 'media_width': 62, 'status_type': 'Error occurred', 'errors': ['Raw error text of the printer'],
        'phase_type': 'Waiting to receive'}


class Printer:
    """A driver whose status queries hold the printer until let go, noting
    those that asked it."""
    errors = (OSError,)
    made = []

    def __init__(self, timeout=None):
        self.timeout = timeout
        self.asked = []
        self.holding = threading.Event()
        self.go = threading.Event()
        Printer.made.append(self)

    def status(self, device, model, unconfirmed=False):
        timeout = devices.STATUS_LOCK_TIMEOUT if self.timeout is None else self.timeout
        with devices.device_lock(device, timeout=timeout, query=True) as acquired:
            if not acquired:
                return devices.busy_state(device, {'model': model, 'path': device})
            self.asked.append((device, model))
            self.holding.set()
            assert self.go.wait(60)
            return {'status_type': 'Reply to status request', 'model': model, 'errors': []}


threads = []


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Nothing held or waited for from another test, every query lets go of
    its printer at the end of the test, also one that failed."""
    for name in ('_slots', 'status_cache'):
        monkeypatch.setattr(devices, name, {})
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 60)
    Printer.made.clear()
    try:
        yield
    finally:
        for printer in Printer.made:
            printer.go.set()
        for thread in threads:
            thread.join(5)
        threads.clear()


def in_thread(query):
    """query() on a thread of its own: the thread and what it returned or
    raised."""
    told = {}

    def run():
        try:
            told['returned'] = query()
        except BaseException as e:
            told['raised'] = e
    thread = threading.Thread(target=run, daemon=True)
    threads.append(thread)
    thread.start()
    return thread, told


def held(printer, model='QL-800', device=DEVICE):
    """A status query of printer holding it, on a thread of its own."""
    thread, told = in_thread(lambda: printer.status(device, model))
    assert printer.holding.wait(5)
    return thread, told


def waited(count=1, key=KEY):
    """Wait until count wait for the printer, as a connection set up giving
    way sees them, see devices.wanted()."""
    deadline = time.monotonic() + 5
    while devices._waiting.get(key, 0) < count:
        assert time.monotonic() < deadline
        time.sleep(0.001)


def waiting(printer, model='QL-800', device=DEVICE):
    """A status query of printer once it waits for the one holding it."""
    thread, told = in_thread(lambda: printer.status(device, model))
    waited()
    return thread, told


def ended(*threads):
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()


def asked(model, last=None, device=DEVICE):
    """A printer told as being asked: as one that did not answer, as it was
    last where it answered, without an error."""
    if last:
        devices.status_cache[devices.lock_key(device)] = dict(last)
    state = devices.asking_state(device, model)
    assert state['status_type'] == devices.ASKING_STATUS_TYPE and state['errors'] == []
    return state


@pytest.mark.parametrize('model', ['QL-800', 'QL-810W'])
def test_a_status_query_waits_for_another_one_holding_the_printer_and_asks_it_then(model):
    printer = Printer()
    holder, first = held(printer)
    waiter, second = waiting(printer, model=model)
    printer.go.set()
    ended(holder, waiter)
    assert (first['returned']['model'], second['returned']['model']) == ('QL-800', model)
    assert printer.asked == [(DEVICE, 'QL-800'), (DEVICE, model)] and devices._slots[SLOT].holder is None


def test_a_status_query_waits_for_a_lock_within_this_process_without_trying_again(monkeypatch):
    # Where the lock file cannot be opened: woken once it is let go
    monkeypatch.setattr(devices, '_open_lock_file', lambda slot: None)
    tries = []
    take = devices._SlotLock.take
    monkeypatch.setattr(devices._SlotLock, 'take', lambda self: tries.append(threading.get_ident()) or take(self))
    printer = Printer()
    holder, first = held(printer)
    waiter, second = waiting(printer, model='QL-810W')
    # As long as several tries would take
    time.sleep(5 * devices.LOCK_POLL)
    assert tries.count(waiter.ident) == 1
    printer.go.set()
    ended(holder, waiter)
    assert tries.count(waiter.ident) == 2


def test_a_status_query_sees_a_lock_file_freed_by_another_process(monkeypatch):
    # Also where one of this process is noted holding it, e.g. one that could not open the lock file
    devices._slots[SLOT] = devices._Slot()
    devices._slots[SLOT].holder = (-1, KEY)
    fd = devices._open_lock_file(SLOT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    printer = Printer()
    printer.go.set()
    waiter, second = waiting(printer)
    started = time.monotonic()
    devices.os.close(fd)
    ended(waiter)
    assert second['returned']['status_type'] == 'Reply to status request' and time.monotonic() - started < 2.5


@pytest.mark.parametrize('last', [LAST, None])
def test_a_printer_held_longer_by_another_status_query_is_told_as_being_asked(monkeypatch, last):
    # E.g. a QL-1100 holding an error, which takes 4.5 s to answer: as it was
    # last, e.g. its tape, but not with the raw errors it keeps
    told = asked('QL-810W', last)
    printer = Printer()
    holder, first = held(printer)
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.01)
    started = time.monotonic()
    assert printer.status(DEVICE, 'QL-810W') == told
    assert time.monotonic() - started < 2.5 and told['media_width'] == (62 if last else None)
    printer.go.set()
    ended(holder)
    assert len(printer.asked) == 1


def test_a_printer_being_asked_is_told_alike_by_the_label_designer_and_by_a_driver():
    devices.status_cache[KEY] = dict(LAST)
    printer = Printer()
    holder, first = held(printer)
    assert devices.asking_state(DEVICE, 'QL-810W') == Printer(timeout=0.01).status(DEVICE, 'QL-810W')
    printer.go.set()
    ended(holder)


def test_a_printer_a_status_query_held_where_this_one_gave_up_is_told_as_being_asked_after_it_let_go():
    # E.g. by a driver telling it after its lock, as the Brother driver on USB
    printer = Printer()
    holder, first = held(printer)
    with devices.device_lock(DEVICE, timeout=0.01, query=True) as acquired:
        assert not acquired
    printer.go.set()
    ended(holder)
    assert devices.busy_state(DEVICE, {'model': 'QL-800'})['status_type'] == devices.ASKING_STATUS_TYPE
    # Until it waits again
    with devices.device_lock(DEVICE, timeout=0.01, query=True) as acquired:
        assert acquired
        assert devices.busy_state(DEVICE, {'model': 'QL-800'})['status_type'] == devices.BUSY_STATUS_TYPE


@pytest.mark.parametrize('last, media_type', [(None, 'Die-cut labels'), (dict(LAST, media_type='Continuous length tape'), 'Continuous length tape')])
def test_a_printer_being_asked_keeps_what_its_driver_tells_without_asking_it(last, media_type):
    # Under what it told last
    if last:
        devices.status_cache[KEY] = dict(last)
    printer = Printer()
    holder, first = held(printer)
    with devices.device_lock(DEVICE, timeout=0.01, query=True) as acquired:
        assert not acquired
        state = devices.busy_state(DEVICE, {'model': 'QL-810W', 'media_type': 'Die-cut labels', 'device_name': 'Named'})
    printer.go.set()
    ended(holder)
    assert (state['status_type'], state['media_type'], state['device_name'], state['errors']) == (devices.ASKING_STATUS_TYPE, media_type, 'Named', [])


def test_a_printer_being_asked_keeps_all_it_told_last_but_its_errors_and_job():
    # E.g. the tape left
    devices.status_cache[KEY] = dict(LAST, tape_remaining_mm=1200, job={'stage': 'Printing'})
    state = devices.asking_state(DEVICE, 'QL-800')
    assert (state['tape_remaining_mm'], state['errors'], 'job' in state) == (1200, [], False)


def test_a_printer_a_job_holds_is_told_as_printing(monkeypatch):
    devices.status_cache[KEY] = dict(LAST)
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.01)
    printer = Printer()
    with devices.device_lock(DEVICE, job=True) as acquired:
        assert acquired
        state = printer.status(DEVICE, 'QL-800')
    # As it was last, as on master
    assert state == dict(LAST, status_type=devices.BUSY_STATUS_TYPE, errors=[], phase_type='Printing state')
    assert printer.asked == []


def test_a_printer_another_process_holds_is_told_as_printing(monkeypatch):
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.01)
    fd = devices._open_lock_file(SLOT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        state = Printer().status(DEVICE, 'QL-800')
    finally:
        devices.os.close(fd)
    assert state['status_type'] == devices.BUSY_STATUS_TYPE


def test_a_printer_a_lock_that_is_no_status_query_holds_is_told_as_printing(monkeypatch):
    # E.g. a driver asking the printer for its model
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.01)
    holding, go = threading.Event(), threading.Event()

    def probe():
        with devices.device_lock(DEVICE) as acquired:
            holding.set()
            assert go.wait(5)
            return acquired
    prober, probed = in_thread(probe)
    assert holding.wait(5)
    state = Printer().status(DEVICE, 'QL-800')
    go.set()
    ended(prober)
    assert state['status_type'] == devices.BUSY_STATUS_TYPE


@pytest.mark.parametrize('ask, model, device', [
    (escpos.DRIVER._status, 'Epson/ESC-POS', 'tcp://192.0.2.9'),
    (zpl.DRIVER.status, 'Zebra/ZPL', 'tcp://192.0.2.9'),
    (tspl.DRIVER._status, 'TSC/TSPL', 'tcp://192.0.2.9'),
    (dymo.DRIVER.status, 'DYMO/LabelWriter-450', 'file:///dev/usb/lp9'),
    (dymo.DRIVER.status, 'DYMO/LabelWriter-5XL', 'tcp://192.0.2.9'),
    (labelmanager.DRIVER.status, 'DYMO/LabelManager-PnP', 'tcp://192.0.2.9'),
    (puqu.DRIVER._status, 'PUQU/Q00', 'tcp://192.0.2.9'),
    (nelko.DRIVER._status, 'Nelko/P21', 'tcp://192.0.2.9'),
    (niimbot.DRIVER._status, 'Niimbot/B1', 'bt://00:00:5E:00:53:21'),
    (niimbot.DRIVER._status, 'Niimbot/K3_W', 'tcp://192.0.2.9'),
    (phomemo.DRIVER._status, 'Phomemo/M110', 'tcp://192.0.2.9'),
    (cat.DRIVER._status, 'Cat/GB01', 'tcp://192.0.2.9'),
    (usb.query_status, 'QL-800', 'tcp://192.0.2.9'),
    (lambda device, model: vc500w.query_status(device), 'VC-500W', 'tcp://192.0.2.9'),
])
def test_drivers_tell_a_printer_held_by_a_job_as_printing_and_by_a_status_query_as_being_asked(monkeypatch, ask, model, device):
    told = asked(model, dict(LAST, model=model), device)
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.01)
    with devices.device_lock(device, job=True) as acquired:
        assert acquired
        by_job = ask(device, model)
    printer = Printer()
    holder, first = held(printer, model=model, device=device)
    # Its own lock is one of a status query as well
    locks = []
    device_lock = devices.device_lock
    monkeypatch.setattr(devices, 'device_lock', lambda device, **kind: locks.append(kind) or device_lock(device, **kind))
    by_query = ask(device, model)
    monkeypatch.setattr(devices, 'device_lock', device_lock)
    printer.go.set()
    ended(holder)
    assert locks and all(kind.get('query') for kind in locks)
    assert (by_job['status_type'], by_job['errors']) == (devices.BUSY_STATUS_TYPE, [])
    assert {name: by_query.get(name) for name in ('status_type', 'errors', 'model', 'media_width')} == \
        {name: told[name] for name in ('status_type', 'errors', 'model', 'media_width')}


def test_a_status_query_that_does_not_wait_for_the_printer_does_not_wait_for_another():
    printer = Printer()
    holder, first = held(printer)
    started = time.monotonic()
    assert Printer(timeout=0).status(DEVICE, 'QL-800')['status_type'] == devices.ASKING_STATUS_TYPE
    assert time.monotonic() - started < 30
    printer.go.set()
    ended(holder)


@pytest.mark.parametrize('model', ['QL-800', 'QL-810W'])
def test_a_status_query_waiting_for_another_one_makes_it_give_way(model):
    printer = Printer()
    holder, first = held(printer)
    waiter, second = waiting(printer, model=model)
    with devices.giving_way(DEVICE):
        assert devices.wanted()
    printer.go.set()
    ended(holder, waiter)


def test_a_status_query_counts_as_waiting_for_the_printer_all_along(monkeypatch):
    counted = []
    take = devices._SlotLock.take
    monkeypatch.setattr(devices._SlotLock, 'take', lambda self: counted.append(devices._waiting.get(KEY, 0)) or take(self))
    printer = Printer()
    holder, first = held(printer)
    waiter, second = waiting(printer, model='QL-810W')
    printer.go.set()
    ended(holder, waiter)
    assert len(counted) > 2 and all(counted)


def test_a_job_waits_for_a_status_query_as_before(monkeypatch):
    monkeypatch.setattr(devices, 'DEVICE_LOCK_TIMEOUT', 0.01)
    printer = Printer()
    holder, first = held(printer)
    with devices.device_lock(DEVICE, job=True) as acquired:
        assert not acquired
    printer.go.set()
    ended(holder)


def test_a_status_query_waiting_for_another_one_goes_after_a_job():
    # Told as printing, the job prints once the printer is free
    printer = Printer()
    holder, first = held(printer)

    def job():
        with devices.device_lock(DEVICE, job=True) as acquired:
            return acquired
    printing, printed = in_thread(job)
    waited()
    assert devices._slots[SLOT].jobs == 1
    started = time.monotonic()
    state = Printer(timeout=0.5).status(DEVICE, 'QL-810W')
    assert state['status_type'] == devices.BUSY_STATUS_TYPE and time.monotonic() - started < 30
    printer.go.set()
    ended(holder, printing)
    assert printed['returned'] is True and devices._slots[SLOT].jobs == 0


def test_a_status_query_while_a_job_waits_is_told_as_printing_at_once():
    devices._slots[SLOT] = devices._Slot()
    devices._slots[SLOT].jobs = 1
    printer = Printer()
    printer.go.set()
    started = time.monotonic()
    assert printer.status(DEVICE, 'QL-800')['status_type'] == devices.BUSY_STATUS_TYPE and printer.asked == []
    assert time.monotonic() - started < 2.5


def test_a_job_takes_the_printer_before_a_status_query_waiting_for_it():
    # Which is told as printing
    printer = Printer()
    holder, first = held(printer)
    waiter, second = waiting(printer, model='QL-810W')
    done = threading.Event()

    def job():
        with devices.device_lock(DEVICE, job=True) as acquired:
            printer.asked.append('job')
            assert done.wait(5)
            return acquired
    printing, printed = in_thread(job)
    waited(2)
    ended(waiter)
    printer.go.set()
    ended(holder)
    while printer.asked[1:] != ['job']:
        assert printing.is_alive()
        printing.join(0.01)
    done.set()
    ended(printing)
    assert second['returned']['status_type'] == devices.BUSY_STATUS_TYPE
    assert printed['returned'] is True and printer.asked == [(DEVICE, 'QL-800'), 'job']


def test_only_a_job_goes_first():
    # Not e.g. a driver asking the printer for its model
    printer = Printer()
    holder, first = held(printer)

    def probe():
        with devices.device_lock(DEVICE) as acquired:
            return acquired
    other, locked = in_thread(probe)
    waited()
    assert devices._slots[SLOT].jobs == 0
    waiter, second = in_thread(lambda: printer.status(DEVICE, 'QL-810W'))
    waited(2)
    printer.go.set()
    ended(holder, waiter, other)
    assert second['returned']['model'] == 'QL-810W' and locked['returned'] is True


def test_a_job_waits_for_a_lock_within_this_process_without_trying_again_and_again(monkeypatch):
    # Where the lock file cannot be opened
    monkeypatch.setattr(devices, '_open_lock_file', lambda slot: None)
    calls = []

    class Noted:
        def __init__(self):
            self.lock = threading.Lock()

        def acquire(self, blocking=True, timeout=-1):
            calls.append((threading.get_ident(), blocking, timeout))
            return self.lock.acquire(blocking, timeout)

        def release(self):
            self.lock.release()
    devices._slots[SLOT] = devices._Slot()
    devices._slots[SLOT].lock = Noted()
    printer = Printer()
    holder, first = held(printer)

    def job():
        with devices.device_lock(DEVICE, job=True) as acquired:
            return acquired
    printing, printed = in_thread(job)
    waited()
    # As long as several tries would take
    time.sleep(5 * devices.LOCK_POLL)
    printer.go.set()
    ended(holder, printing)
    # Once before and once after it was let go
    assert printed['returned'] is True and [call for call in calls if call[0] == printing.ident] == [(printing.ident, False, -1)] * 2


def test_a_status_query_does_not_wait_for_one_of_its_own_thread():
    inner = {}

    class Asking(Printer):
        def status(self, device, model, unconfirmed=False):
            with devices.device_lock(device, query=True) as acquired:
                assert acquired
                inner['state'] = Printer(timeout=0.01).status(device, model)
            return {'status_type': 'Reply to status request'}
    started = time.monotonic()
    assert Asking().status(DEVICE, 'QL-800') == {'status_type': 'Reply to status request'}
    assert time.monotonic() - started < 30 and inner['state']['status_type'] == devices.BUSY_STATUS_TYPE
    assert devices._slots[SLOT].holder is None


def test_a_status_query_of_another_printer_within_one_is_noted_for_its_own():
    other = '/dev/usb/lp1'
    seen = {}

    class Other(Printer):
        def status(self, device, model, unconfirmed=False):
            with devices.device_lock(device, query=True) as acquired:
                assert acquired
                seen['holders'] = sorted(slot.holder[1] for slot in devices._slots.values() if slot.holder)
            return {'status_type': 'Reply to status request'}

    class Asking(Printer):
        def status(self, device, model, unconfirmed=False):
            with devices.device_lock(device, query=True) as acquired:
                assert acquired
                return Other().status(other, 'QL-700')
    assert Asking().status(DEVICE, 'QL-800') == {'status_type': 'Reply to status request'}
    assert seen['holders'] == sorted([KEY, devices.lock_key(other)])
    assert all(slot.holder is None for slot in devices._slots.values())


def test_a_status_query_holding_the_printer_is_noted_until_it_lets_it_go():
    printer = Printer()
    holder, first = held(printer)
    assert devices._slots[SLOT].holder == (holder.ident, KEY)
    printer.go.set()
    ended(holder)
    assert devices._slots[SLOT].holder is None


def test_a_lock_that_is_no_status_query_is_not_noted_holding_the_printer():
    with devices.device_lock(DEVICE) as acquired:
        assert acquired and devices._slots[SLOT].holder is None


def test_a_status_query_lets_go_of_its_lock_file_where_waiting_fails(monkeypatch):
    opened, closed = [], []
    open_lock_file, close = devices._open_lock_file, devices.os.close

    def opening(slot):
        fd = open_lock_file(slot)
        opened.append(fd)
        return fd

    def closing(fd):
        closed.append(fd)
        close(fd)
    monkeypatch.setattr(devices, '_open_lock_file', opening)
    monkeypatch.setattr(devices.os, 'close', closing)
    printer = Printer()
    holder, first = held(printer)

    class Interrupted(threading.Condition):
        def wait(self, timeout=None):
            raise KeyboardInterrupt()
    devices._slots[SLOT].guard = Interrupted()
    with pytest.raises(KeyboardInterrupt), devices.device_lock(DEVICE, timeout=60, query=True):
        pass
    printer.go.set()
    ended(holder)
    assert len(opened) == 2 and sorted(fd for fd in closed if fd in opened) == sorted(opened)


@pytest.mark.parametrize('lock_file', [True, False])
def test_a_status_query_whose_lock_fails_once_taken_lets_the_printer_go(monkeypatch, lock_file):
    if not lock_file:
        monkeypatch.setattr(devices, '_open_lock_file', lambda slot: None)

    @contextlib.contextmanager
    def interrupted(key):
        yield
        raise KeyboardInterrupt()
    waiting_for = devices._waiting_for
    monkeypatch.setattr(devices, '_waiting_for', interrupted)
    printer = Printer()
    printer.go.set()
    with pytest.raises(KeyboardInterrupt):
        printer.status(DEVICE, 'QL-800')
    monkeypatch.setattr(devices, '_waiting_for', waiting_for)
    assert devices._slots[SLOT].holder is None
    with devices.device_lock(DEVICE, timeout=0) as acquired:
        assert acquired


def test_a_status_query_holding_the_printer_with_another_that_could_not_open_its_lock_file_lets_it_go(monkeypatch):
    # Both hold it: one by its lock file, the other within this process
    printer, within = Printer(), Printer()
    holder, first = held(printer)
    opened = devices._open_lock_file
    monkeypatch.setattr(devices, '_open_lock_file', lambda slot: None)
    other, second = held(within, model='QL-810W')
    printer.go.set()
    ended(holder)
    # The other one is still noted as holding it
    assert devices._slots[SLOT].holder == (other.ident, KEY)
    within.go.set()
    ended(other)
    assert first['returned']['model'] == 'QL-800' and second['returned']['model'] == 'QL-810W' and devices._slots[SLOT].holder is None
    with devices.device_lock(DEVICE, timeout=0) as acquired:
        assert acquired
    monkeypatch.setattr(devices, '_open_lock_file', opened)
    with devices.device_lock(DEVICE, timeout=0) as acquired:
        assert acquired


def test_a_printer_sharing_a_lock_slot_with_one_another_query_asks_is_not_told_as_being_asked(monkeypatch):
    other = next(device for device in (f'tcp://printer-{i}.example' for i in range(100000))
                 if devices._lock_slot(devices.lock_key(device)) == SLOT)
    printer = Printer()
    holder, first = held(printer, device=other)
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.01)
    assert Printer().status(DEVICE, 'QL-800')['status_type'] == devices.BUSY_STATUS_TYPE
    printer.go.set()
    ended(holder)


@pytest.mark.parametrize('status_type, kept', [
    ('Reply to status request', True),
    (devices.BUSY_STATUS_TYPE, False),
    # Another query asks it
    (devices.ASKING_STATUS_TYPE, False),
])
def test_a_printer_on_bluetooth_keeps_only_what_it_answered(monkeypatch, status_type, kept):
    device = 'bt://00:00:5E:00:53:01/1'
    monkeypatch.setattr(base, '_last_answers', {})
    state = phomemo.DRIVER.bluetooth_status(device, lambda: {'status_type': status_type, 'errors': []})
    assert state['status_type'] == status_type and (devices.lock_key(device) in base._last_answers) == kept


def test_a_printer_told_as_being_asked_is_not_noted_as_answering(monkeypatch):
    # The query that asks it notes what it tells, e.g. that it is not there
    device = 'bt://00:00:5E:00:53:01/1'
    not_found = OSError(next(iter(devices.NOT_FOUND)), 'not found')

    def asked_meanwhile():
        devices.note_answer(device, not_found)
        return asked('Phomemo/M110', device=device)
    monkeypatch.setattr(devices, '_unanswered', {})
    assert phomemo.DRIVER.noted_status(device, asked_meanwhile)['status_type'] == devices.ASKING_STATUS_TYPE
    assert devices.unanswered_before(device) is not_found


def test_a_printer_told_as_being_asked_is_not_kept_as_its_last_state(monkeypatch):
    monkeypatch.setattr(printers, '_last_states', {})
    answered = {'status_type': 'Reply to status request', 'errors': []}
    assert printers._keep(DEVICE, answered) is answered
    being_asked = asked('QL-800')
    assert printers._keep(DEVICE, being_asked) is being_asked and printers._last_states[DEVICE] is answered


@pytest.mark.parametrize('last, kept', [
    (None, False),
    # Not a ready printer as being asked for a moment, nor one with an error
    ({'status_type': 'Reply to status request', 'errors': []}, True),
    ({'status_type': 'Error occurred', 'errors': ['No media']}, True),
    # One that did not answer is asked again, one that printed no longer does
    (devices.failed_printer_state(DEVICE, TimeoutError(), 'QL-800'), False),
    ({'status_type': devices.BUSY_STATUS_TYPE, 'errors': []}, False),
])
def test_a_status_query_that_told_the_printer_as_being_asked_tells_its_last_answer(monkeypatch, last, kept):
    monkeypatch.setattr(printers, '_last_states', {DEVICE: last} if last else {})
    being_asked = asked('QL-800')
    done = printers.concurrent.futures.Future()
    done.set_result(being_asked)
    assert printers._state_of(done, 'QL-800', DEVICE) == (last if kept else being_asked)


def test_a_niimbot_asked_for_its_model_reads_it_while_a_job_waits(monkeypatch):
    # Not as a status query, which it notes nothing of
    device = 'usb://0x3513:0x0002'
    slot = devices._lock_slot(devices.lock_key(device))
    devices._slots[slot] = devices._Slot()
    devices._slots[slot].jobs = 1
    locks = []
    device_lock = devices.device_lock
    monkeypatch.setattr(devices, 'device_lock', lambda device, **kind: locks.append(kind) or device_lock(device, **kind))
    monkeypatch.setattr(niimbot.backends, 'is_serial_port', lambda device: True)
    monkeypatch.setattr(niimbot, '_told_models', {})
    b1 = niimbot.models.BY_NAME['Niimbot/B1']
    monkeypatch.setattr(niimbot.protocol, 'connect', lambda device, *args, **kwargs: contextlib.nullcontext(None))
    monkeypatch.setattr(niimbot, '_told', lambda c, device, *args: b1)
    assert niimbot.DRIVER._model_told(device) == 'Niimbot/B1' and locks == [{'timeout': 0}]


def test_a_printer_being_asked_that_named_no_model_is_told_as_the_model_asked_for():
    # As failed_printer_state() tells it
    devices.status_cache[KEY] = dict(LAST, model='Unknown')
    assert devices.asking_state(DEVICE, 'QL-810W')['model'] == 'QL-810W'
