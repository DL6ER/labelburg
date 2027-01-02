"""Brother raster printers on USB: jobs and their status messages, and
status queries."""

import contextlib
import logging
import threading
import time

from .. import backends, devices, progress
from ..backends import open_printer
from .commands import SettingFrame, setting_frame
from .status import HEADER, KEEPS_JOB, LENGTH, SAY_WHAT_TO_DO, StatusError, parse_status, plain_errors, reported

logger = logging.getLogger(__name__)

# How long a USB printer may stay silent after a job was sent and between
# its status messages: as long as a page of the job takes to print at the
# slowest printers, about 10 mm/s, at least STATUS_WAIT seconds.
STATUS_WAIT = 10
SLOWEST_PRINT_SPEED = 10
# How long a job waits for an error to be fixed after which the printer
# prints it, e.g. the cover to be closed
KEPT_WAIT = 600
# A job is written in pieces: pyusb gives up on a single write after 15 s,
# a long label that the printer prints while it receives it takes longer
WRITE_CHUNK = 16384
# Reads of what came before at most: enough for a QL-1100 answering every
# poll it held an error through, a bound for a printer that keeps sending
DRAIN_READS = 100
# How long a reply owed to an earlier status request is waited for: the
# printer has it already, it may be a round trip to a USB/IP host away
REPLY_WAIT = 0.5
# How long a job that is not confirmed waits for the reply to the status
# request it holds, as get_status() waits for one
JOB_REPLY_WAIT = 2.0
# Status requests counted at most, also through an error held for hours: a
# reply that does not come ends the wait for the others at once
MOST_UNANSWERED = 1000
# How long a query reads owed replies at most: it holds the device
# meanwhile, the others are read next time
OWED_WAIT = 5
# How long a status request left unanswered counts as outstanding: queries
# meanwhile write nothing and only read whether its answer came
ASK_AGAIN = 20
# How long the answer to a setting asked for is waited for, and what the
# printer still says before: Brother's tool waits half a second, it may be a
# round trip to a USB/IP host away
SETTING_WAIT = 1.0
# How long telling a setting and asking it back take at most, the status lock
# held meanwhile, but ending raster mode, see _ending()
SETTING_TIME = 3.0

# The status requests each printer has not answered yet, by devices.lock_key()
_unanswered: dict[str, int] = {}
# When each printer was asked the requests that are outstanding, by
# devices.lock_key()
_asked: dict[str, float] = {}
# The printers whose outstanding request was answered only by the retry
# after it, e.g. a QL-560: that answer is their status meanwhile
_retry_answered: set[str] = set()
# When each printer last did not answer a setting asked for in time, by
# devices.lock_key(): for ASK_AGAIN s its answer may still come
_setting_unanswered: dict[str, float] = {}
# After an error a printer holds, e.g. a QL-1100, which answers no status
# request until it is cleared
CLEAR_AT_PRINTER = 'Clear the error at the printer'


def send_job(data: bytes, device_specifier: str, page_lengths: list, confirmed: bool = True, page_ends: list = ()) -> dict:
    """Send a print job to a USB printer and read its status messages until
    it reports every page printed and that it is ready for the next job, an
    error, or until it stays silent for longer than a page takes to print.
    A long label is printed while it is received, a job of several labels
    sends messages for each of them.

    page_lengths: the length of each page in mm. Without confirmed, the job
    counts as printed unless the reply to its status request tells an error.
    page_ends: where each page ends in the data, for a printer that is sent
    the next page only once it waits to receive it. Returns, as
    print_failure() reads it: did_print, ready_for_next_job, the last
    printer_state, and the pages of the job and how many the printer
    confirmed."""
    info = {'did_print': False, 'ready_for_next_job': False, 'printer_state': None,
            'pages': len(page_lengths), 'confirmed': 0}
    key = devices.lock_key(device_specifier)
    owed = unanswered = _unanswered.get(key, 0)
    pages = [data[start:end] for start, end in zip([0, *page_ends], page_ends)] or [data]
    printer = get_printer(device_specifier)
    if confirmed:
        progress.counting(device_specifier)
    try:
        # Not waited for, a reply owed that came is read
        unanswered = _drain(printer, unanswered, key=key)
        received = _write_reading(printer, pages.pop(0))
        if not confirmed:
            reply, unanswered = _job_reply(printer, received, unanswered)
            info['printer_state'] = reply
            if reply and reply['errors']:
                devices.status_cache[key] = reply
            else:
                info.update(did_print=True, ready_for_next_job=True, confirmed=len(page_lengths))
            return info
        # A page may take as long as the longest one, the whole job as long
        # as all its pages
        page_wait = STATUS_WAIT + max(page_lengths, default=0) / SLOWEST_PRINT_SPEED
        job_wait = sum(STATUS_WAIT + length / SLOWEST_PRINT_SPEED for length in page_lengths)
        give_up = time.monotonic() + job_wait
        deadline = min(time.monotonic() + page_wait, give_up)
        printing = held = False
        while time.monotonic() < deadline:
            states, received = _status_messages(received + (printer.read(32) or b''))
            if not states:
                time.sleep(0.02)
                continue
            for state in states:
                if state['setting'] is not None:
                    # A late answer to a setting asked for, see _setting_unanswered
                    _setting_unanswered.pop(key, None)
                    continue
                if unanswered:
                    if state['status_code'] == 0x00:
                        # Owed replies come before the job's messages, the
                        # job has not begun meanwhile
                        unanswered -= 1
                        give_up = time.monotonic() + job_wait
                        continue
                    if not state['errors']:
                        # The job's messages began, the others will not come.
                        # A printer holding an error answers them once cleared.
                        unanswered = 0
                info['printer_state'] = state
                if state['errors']:
                    # The status the printer holds, see query_status()
                    devices.status_cache[devices.lock_key(device_specifier)] = state
                    if not _keeps_job(state):
                        return info
                    if not held:
                        held = True
                        give_up = time.monotonic() + KEPT_WAIT + job_wait
                        progress.waiting(device_specifier, ', '.join(plain_errors(state['errors'])))
                    continue
                if held:
                    held = False
                    progress.waiting(device_specifier, None)
                if state['status_type'] == 'Printing completed':
                    info['confirmed'] += 1
                    printing = False
                elif state['phase_type'] == 'Printing state':
                    printing = True
                elif printing:
                    # The QL-800 and QL-1100 report only the last page of a job
                    # completed, the others end with them waiting to receive again
                    info['confirmed'] += 1
                    printing = False
                if state['status_type'] == 'Phase change':
                    # "Printing" before each page, "waiting to receive" after it
                    info['ready_for_next_job'] = state['phase_type'] == 'Waiting to receive'
            if pages and info['ready_for_next_job']:
                info['ready_for_next_job'] = False
                received += _write_reading(printer, pages.pop(0))
            deadline = give_up if held else min(time.monotonic() + page_wait, give_up)
            progress.printed(device_specifier, info['confirmed'])
            info['did_print'] = info['confirmed'] >= info['pages']
            if info['did_print'] and info['ready_for_next_job']:
                return info
        return info
    finally:
        _unanswered[key] = unanswered
        if unanswered < owed or info['did_print'] and _resting(key):
            # Answered, or the replies will not come; or it took a job, so
            # it takes requests again
            _asked.pop(key, None)
        if info['did_print'] and info['printer_state']:
            # In place of e.g. an error told before the job, which is gone
            devices.status_cache[key] = info['printer_state']
        _release(printer)


def _job_reply(printer, received: bytes, unanswered: int) -> tuple[dict | None, int]:
    """The reply to the status request in a job, or an error the printer
    tells unasked, None if neither comes within JOB_REPLY_WAIT. The replies
    of the unanswered requests before come first, they are counted off."""
    until = time.monotonic() + JOB_REPLY_WAIT
    while True:
        states, received = _status_messages(received)
        for state in states:
            if state['status_code'] == 0x00 and unanswered:
                unanswered -= 1
            elif state['status_code'] == 0x00 or state['errors']:
                return state, unanswered
        if time.monotonic() >= until:
            return None, unanswered
        time.sleep(0.02)
        received += printer.read(32) or b''


def _write_reading(printer, data: bytes) -> bytes:
    """Write a job in pieces and return what the printer said meanwhile. A
    QL-700 takes a job only as fast as it prints it and keeps just two status
    messages that are not read, so they are read while the job is written."""
    received, failed = [], []
    written = threading.Event()

    def read():
        try:
            while not written.is_set():
                data = printer.read(32)
                if data:
                    received.append(data)
                else:
                    written.wait(0.005)
        except Exception as e:
            failed.append(e)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        for start in range(0, len(data), WRITE_CHUNK):
            printer.write(data[start:start + WRITE_CHUNK])
    finally:
        written.set()
        reader.join()
    if failed:
        raise failed[0]
    return b''.join(received)


class Unsure(OSError):
    """A setting the printer may hold or not, e.g. one whose end, ESC ~ S,
    it did not take."""


def send_setting(command: bytes, query: bytes, expected: int, device_specifier: str, model: str) -> int | None:
    """Write a setting a printer of the model keeps, outside a job, once its
    status tells it is idle without errors: a label it still prints would
    take it as part of its job. Then ask it what it holds with query, the
    value expected once written, None where it does not answer or cannot be
    asked once it took it. Each as Brother's software sends it to the model,
    see commands.setting_frame(), within SETTING_TIME once its status is
    read. Raises Unsure where it may hold it or not. Its status replies
    read, it owes none; its status is kept as by query_status()."""
    key = devices.lock_key(device_specifier)
    with _opened(device_specifier, key) as printer:
        if printer is None:
            raise TimeoutError('The printer took no status request a moment ago')
        state = get_status(printer, key=key)
        devices.status_cache[key] = state
        if state['model'] != model:
            raise devices.Refused(devices.OTHER_MODEL)
        # It may not take it meanwhile, e.g. with its cover open
        if state['errors']:
            raise devices.Refused(reported(state['errors']))
        if state['phase_type'] != 'Waiting to receive':
            raise devices.Refused(devices.JOB_BUSY)
        deadline = time.monotonic() + SETTING_TIME
        try:
            frame = setting_frame(model)
            _told(printer, command, frame, deadline)
            try:
                return _asked_back(printer, query, expected, key, frame, deadline)
            except Unsure:
                raise
            except OSError as e:
                # It holds it as told, as one that does not answer
                logger.warning('Not asking %s for the setting it took: %s', device_specifier, e)
                return None
        finally:
            if backends.given_up(printer):
                # Its host resets it, it is not asked again for a while
                _not_taken(printer, key, 0, None)


def _told(printer, command: bytes, frame: SettingFrame, deadline: float):
    """Write a setting in its frame. Where the frame ends with ESC ~ S, one
    that fails is not kept: the printer is told to leave raster mode. Raises
    Unsure where the last write, which keeps the setting, was not taken."""
    last = frame.set_end or command
    try:
        printer.write(frame.start, _left(deadline))
        if last is not command:
            printer.write(command, _left(deadline))
    except BaseException:
        _leave(printer, frame)
        raise
    try:
        printer.write(last, _ending(deadline))
    except OSError as e:
        _leave(printer, frame)
        raise Unsure(e.errno, f'The setting may be kept: {e}') from e


def _asked_back(printer, query: bytes, expected: int, key: str, frame: SettingFrame, deadline: float) -> int | None:
    """What the printer answers query with in its frame, None where it does
    not within SETTING_WAIT. What it still says is read first, see
    SettingFrame.settled; where it did not answer the last time, that answer
    may come after the ask, then this one follows. Raises Unsure where one
    answer alone then is not the value expected, and where it tells an error
    instead of an answer."""
    since = _setting_unanswered.get(key)
    late = since is not None and time.monotonic() - since < ASK_AGAIN
    answers, errors, asked = [], [], False
    try:
        printer.write(frame.start, _left(deadline))
        for state in _messages(printer, min(time.monotonic() + SETTING_WAIT, deadline), quiet=frame.settled):
            errors += _told_errors(state)
            if _heard(state, key) is not None:
                late = False
        printer.write(query, _left(deadline))
        asked = True
        for state in _messages(printer, min(time.monotonic() + SETTING_WAIT, deadline)):
            errors += _told_errors(state)
            answer = _heard(state, key)
            if answer is not None:
                answers.append(answer)
                if len(answers) == 1 + late:
                    break
    except BaseException:
        if asked:
            # Its answer may still come
            _setting_unanswered[key] = time.monotonic()
        _leave(printer, frame)
        raise
    held = answers[-1] if answers else None
    # One answer alone is not waited for again: the other came meanwhile or not at all
    if answers:
        _setting_unanswered.pop(key, None)
    else:
        _setting_unanswered[key] = time.monotonic()
    try:
        _end_asking(printer, frame, _ending(deadline))
    except OSError as e:
        # The answer read stands
        logger.warning('Could not end asking the printer for a setting: %s', e)
    if late and len(answers) == 1 and held != expected:
        raise Unsure(f'It answered {held}, maybe to the ask before')
    if held is None and errors:
        # e.g. with its cover opened meanwhile
        raise Unsure(f'It tells {", ".join(errors)} instead of an answer')
    return held


def _told_errors(state: dict) -> list:
    """The errors a printer tells in a message, not in a reply owed to a
    status request before."""
    return [] if state['status_code'] == 0x00 else state['errors']


def _leave(printer, frame: SettingFrame):
    """Leave raster mode without keeping anything, tried once: a printer left
    in it waits for a job and tells a transmission error."""
    with contextlib.suppress(OSError):
        _end_asking(printer, frame, REPLY_WAIT)


def _end_asking(printer, frame: SettingFrame, timeout: float):
    """End raster mode, which a QL-700 is left in, see
    commands.DRIVER_UTILITY."""
    if frame.asked_end:
        printer.write(frame.asked_end, timeout)


def _left(deadline: float) -> float:
    """How long a write may take of the time until deadline, see
    SETTING_TIME."""
    return max(0.0, min(JOB_REPLY_WAIT, deadline - time.monotonic()))


def _ending(deadline: float) -> float:
    """How long a write that ends raster mode may take: REPLY_WAIT at least,
    also past deadline."""
    return max(REPLY_WAIT, _left(deadline))


def _messages(printer, until: float, quiet: float | None = None):
    """The status messages the printer sends until the time until, with
    quiet only until it was silent that many seconds, see
    _status_messages()."""
    received, heard = b'', time.monotonic()
    while (now := time.monotonic()) < until and (quiet is None or now - heard < quiet):
        data = printer.read(LENGTH)
        if not data:
            time.sleep(0.02)
            continue
        heard = time.monotonic()
        states, received = _status_messages(received + data)
        yield from states


def _heard(state: dict, key: str) -> int | None:
    """The value of a setting the printer reports, else None: a reply to a
    status request is counted off as read, as by send_job(), an error kept,
    see _keep_error()."""
    if state['setting'] is not None:
        return state['setting']
    if state['status_code'] == 0x00:
        _unanswered[key] = max(0, _unanswered.get(key, 0) - 1)
        # It takes requests again
        _asked.pop(key, None)
    elif state['status_code'] == 0x02:
        devices.status_cache[key] = state
    return None


def _drain(printer, unanswered: int = 0, key: str | None = None) -> int:
    """Read what the printer still has to say, e.g. the status messages of an
    earlier job or late replies to status requests, so that they are not
    taken for those of this one. Returns how many of the replies to the
    unanswered requests were not read."""
    for _ in range(DRAIN_READS):
        data = printer.read(32)
        if not data:
            break
        if _is_reply(data):
            unanswered -= 1
        else:
            _keep_error(data, key)
    return max(0, unanswered)


def _read_ahead(printer, owed: int, until: float, key: str | None = None) -> tuple[bytes, int, bool]:
    """Read the replies owed to earlier status requests, each waited for up
    to REPLY_WAIT, until one does not come or the time until is reached.
    Returns the last reply read, how many were not read, and whether the
    time ran out while they were still coming."""
    last = b''
    while owed:
        if time.monotonic() >= until:
            return last, owed, True
        reply = _read_reply(printer, REPLY_WAIT, key)
        if not _is_reply(reply):
            break
        last, owed = reply, owed - 1
    return last, owed, False


def _arrived(printer, owed: int, until: float, key: str | None = None) -> tuple[bytes, int, bool]:
    """The replies owed that came, the first read without waiting for it:
    the last one read, how many are still owed and whether they were still
    coming when the time until ran out, see _read_ahead()."""
    first = _read_reply(printer, 0, key)
    if not _is_reply(first):
        return b'', owed, False
    last, owed, more = _read_ahead(printer, owed - 1, until, key)
    return last or first, owed if more else 0, more


def _is_reply(message: bytes) -> bool:
    """Whether a message is the reply to a status request (status type 00h),
    not one the printer sends unasked, e.g. a phase change."""
    return len(message) == LENGTH and message.startswith(HEADER) and message[18] == 0x00


def _keep_error(message: bytes, key: str | None):
    """Keep an error the printer tells unasked (status type 02h), e.g. while
    it is idle: a QL-1100 then answers no status request, see _held_error().
    A setting it tells (F0h) answers one asked before, see
    _setting_unanswered."""
    if key is None or len(message) != LENGTH or not message.startswith(HEADER):
        return
    if message[18] == 0xF0:
        _setting_unanswered.pop(key, None)
    if message[18] != 0x02:
        return
    try:
        devices.status_cache[key] = parse_status(message)
    except StatusError:
        logger.warning('Could not read a status message of the printer: %s', message.hex())


def _status_messages(received: bytes) -> tuple[list, bytes]:
    """The status messages in what was read from the printer, and the rest,
    which may be the beginning of the next one. Anything before a message is
    skipped."""
    states = []
    while True:
        start = received.find(HEADER)
        if start < 0:
            # The end may be the beginning of a header
            return states, received[-(len(HEADER) - 1):]
        received = received[start:]
        if len(received) < 32:
            return states, received
        try:
            states.append(parse_status(received[:LENGTH]))
        except Exception:
            logger.warning('Could not read a status message of the printer: %s', received[:32].hex())
        received = received[32:]


def print_failure(info: dict) -> str:
    """Why a print job was not confirmed, from the status read back from the
    printer while printing."""
    state = info.get('printer_state') or {}
    if state.get('errors'):
        told = 'The printer reports: ' + ', '.join(plain_errors(state['errors']))
        if _keeps_job(state):
            told += '. ' + ', '.join(dict.fromkeys(KEEPS_JOB[error] for error in state['errors']))
        return told
    if 0 < info.get('confirmed', 0) < info.get('pages', 0):
        return f"The printer confirmed {info['confirmed']} of {info['pages']} labels, check whether the others were printed"
    if info.get('did_print'):
        return 'The label was printed, but the printer did not report that it is ready for the next one'
    if state:
        return f"The printer did not confirm that the label was printed (last status: {state.get('status_type')}, {state.get('phase_type')})"
    return 'The printer did not answer after receiving the label, check whether it was printed'


def _keeps_job(state: dict) -> bool:
    """Whether the printer keeps the job through the errors of the state
    and prints it once they are fixed, see KEEPS_JOB."""
    return bool(state['errors']) and all(error in KEEPS_JOB for error in state['errors'])


def get_printer(device_specifier: str):
    """A connection to the printer, see backends.open_printer()."""
    return open_printer(device_specifier)


def _read_reply(printer, timeout: float, key: str | None = None) -> bytes:
    """The next reply to a status request, or what came until the timeout.
    Messages the printer sends unasked, e.g. phase changes, are skipped, an
    error among them is kept, see _keep_error()."""
    data = b''
    deadline = time.monotonic() + timeout
    # Read once at least, also without a timeout
    while True:
        data += printer.read(32 - len(data)) or b''
        if len(data) == 32 and data.startswith(HEADER) and not _is_reply(data):
            _keep_error(data, key)
            data = b''
        elif len(data) == 32:
            return data
        elif time.monotonic() < deadline:
            time.sleep(0.02)
        if time.monotonic() >= deadline:
            return data


def _read_status(printer, timeout: float, key: str | None = None) -> bytes | None:
    """Ask for the status, the 32-byte answer or what came until the timeout,
    None where the printer took no request within it. Printers such as the
    QL-1100 need about 100 ms to answer and return empty reads until then."""
    try:
        # "ESC i S" Status information request
        printer.write(b"\x1b\x69\x53", timeout)
    except TimeoutError:
        return None
    return _read_reply(printer, timeout, key)


def get_status(printer, timeout: float = 2.0, key: str | None = None):
    """Request and parse the printer status. With key, the printer's lock key,
    the requests it leaves unanswered are counted and count as outstanding
    for ASK_AGAIN seconds, in which no other is sent: a QL-1100 holding an
    error answers them all once the error is cleared, the latest reply read
    is the answer."""
    until = time.monotonic() + OWED_WAIT
    owed = _unanswered.get(key, 0)
    asked = _outstanding(key)
    if owed:
        last, owed, more = _arrived(printer, owed, until, key)
        if last and (more or asked):
            # The answer, the others still coming are read next time
            _unanswered[key] = owed
            _asked.pop(key, None)
            return parse_status(last)
        if asked:
            raise TimeoutError('The status request sent before is not answered yet')
    owed = _drain(printer, owed, key=key)
    sent = time.monotonic()
    data = _read_status(printer, timeout, key)
    if data is None:
        _not_taken(printer, key, owed, None)
        raise TimeoutError(f"No status request taken within {timeout} s")
    unanswered = int(len(data) < 32)
    if unanswered:
        # The QL-560 answers only the first request after power-on. Invalidate
        # and initialize only then, at most once in ASK_AGAIN s: "ESC @" also
        # cancels printing. The QL-560 sends no reply to the first request,
        # it is not waited for here.
        unanswered = _drain(printer, unanswered, key=key)
        try:
            printer.write(b"\x00" * 200 + b"\x1b\x40", timeout)
        except TimeoutError:
            data = None
        else:
            data = _read_status(printer, timeout, key)
        if data is None:
            # The request before stays owed, unless the link was given up
            _not_taken(printer, key, owed + unanswered, sent)
            raise TimeoutError(f"No complete status response within {timeout} s")
    if len(data) == 32:
        # It may be an owed reply, e.g. of an error cleared meanwhile: the last
        # of those following is the answer, ones that do not come are
        # forgotten. A request of which only the retry was answered, e.g. by
        # a QL-560, stays outstanding.
        last, ahead, more = _read_ahead(printer, owed + unanswered, until, key)
        data = last or data
        owed, unanswered = (ahead, 0) if more else (0, min(unanswered, ahead))
    else:
        # A printer holding an error answers them all once it is cleared
        unanswered += 1
    if key is not None:
        _unanswered[key] = min(MOST_UNANSWERED, owed + unanswered)
        _asked.pop(key, None)
        _retry_answered.discard(key)
        if unanswered:
            _asked[key] = sent
            if len(data) == 32:
                _retry_answered.add(key)
    if len(data) < 32:
        raise TimeoutError(f"No complete status response within {timeout} s")
    return parse_status(data)


def _not_taken(printer, key: str | None, owed: int, sent: float | None):
    """Note a status request the printer took not, after one it took at sent
    if not None, which stays owed. Over USB/IP the link was given up, and
    its host resets the printer: it owes none then, and it is not asked
    again for ASK_AGAIN s, as each try would reset it again."""
    if key is None:
        return
    _retry_answered.discard(key)
    if backends.given_up(printer):
        _unanswered[key] = 0
        _asked[key] = time.monotonic()
        return
    _unanswered[key] = min(MOST_UNANSWERED, owed)
    if sent is not None:
        _asked[key] = sent


def _resting(key: str) -> bool:
    """Whether the printer took no status request a moment ago over a link
    that was given up, see _not_taken()."""
    return not _unanswered.get(key) and _outstanding(key)


def _release(printer):
    """Close the printer handle right away, also when the status query failed
    and a traceback still references the printer."""
    printer.dispose()


def _held_error(key: str) -> dict | None:
    """The error a printer stopped a job with or told unasked, which it
    holds: a QL-1100 answers no status request until the error is cleared at
    the printer."""
    known = devices.status_cache.get(key, {})
    if not known.get('errors'):
        return None
    plain = plain_errors(known['errors'])
    hint = [] if SAY_WHAT_TO_DO.issuperset(plain) else [CLEAR_AT_PRINTER]
    # Also an error told along with a phase change, e.g. printing
    return dict(known, status_type='Error occurred', errors=['. '.join([', '.join(plain), *hint])])


def _shown(state: dict) -> dict:
    """A copy of a status with its errors in plain words, see plain_errors()."""
    return dict(state, errors=plain_errors(state.get('errors', [])))


def _outstanding(key: str | None) -> bool:
    """Whether a status request of the printer is outstanding, see ASK_AGAIN."""
    return key in _asked and time.monotonic() - _asked[key] < ASK_AGAIN


def _switched_off(key: str):
    """A printer that cannot be reached, e.g. switched off, holds no request
    once it is back: it is asked at once then."""
    _asked.pop(key, None)


@contextlib.contextmanager
def _opened(device_specifier: str, key: str):
    """The printer opened, None while it rests, as over USB/IP opening it
    would import it again; released before the lock is given up. One that
    cannot be reached is asked at once once it is back, see _switched_off()."""
    try:
        printer = None if _resting(key) else get_printer(device_specifier)
    except OSError:
        _switched_off(key)
        raise
    try:
        yield printer
    except (TimeoutError, devices.Refused, Unsure):
        raise
    except OSError:
        _switched_off(key)
        raise
    finally:
        if printer is not None:
            _release(printer)


def query_status(device_specifier: str, default_model: str = 'Unknown') -> dict:
    """Query the printer status without waiting for a running print job. While
    a job holds the device, the last known status is returned instead."""
    key = devices.lock_key(device_specifier)
    with devices.device_lock(device_specifier, timeout=progress.status_wait(device_specifier), query=True) as acquired:
        if acquired:
            with _opened(device_specifier, key) as printer:
                try:
                    if printer is None:
                        raise TimeoutError('The printer took no status request a moment ago')
                    state = get_status(printer, key=key)
                except TimeoutError:
                    held = _held_error(key)
                    if held is not None:
                        return held
                    if key in _retry_answered and _outstanding(key) and key in devices.status_cache:
                        return _shown(devices.status_cache[key])
                    raise
            devices.status_cache[key] = state
            return _shown(state)
    logger.debug('Printer %s is busy, returning last known status', device_specifier)
    # Model and media from the last query, but the state of a running job:
    # errors or the idle state from before the job no longer apply
    return devices.busy_state(device_specifier, {'model': default_model, 'media_width': None, 'media_length': 0})
