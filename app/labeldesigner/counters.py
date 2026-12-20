"""Counters of a saved label that go on from its last print,
{{counter:<start>[:<step>]:continue}}, their next values kept in COUNTERS_FILE
beside the labels; a job takes its numbers before it prints, as {{asn}} does."""

import contextlib
import json
import logging
import os

from .label import CODE_PRINT_TYPES, COUNTER_TEMPLATE, MAX_COUNTER_START_LENGTH, check_counter, counter_key, counter_value

COUNTERS_FILE = '.counters.json'
NOT_LIKE_START = 'The next number of a counter is written like its start, e.g., 17 for 001'
NO_SUCH_COUNTER = 'Name the counter by its start and step, e.g., 001:1'
NOT_IN_LABEL = 'Save the label with this counter first'
KEPT_WRONG = 'The next number kept for a counter is none of its numbers, set it in the counter settings'
TOO_LONG = f'A counter that goes on gets {MAX_COUNTER_START_LENGTH} digits or letters at most, set its next number in the counter settings'
BUSY = 'The saved label is being changed, try again'
UNREADABLE = 'The counter numbers cannot be read, check the folder of the labels'
# The next values of a label removed, kept for its Undo
REMOVED = 'removed:'
GONE = 'The saved label no longer has this counter, print it with the same numbers'


def _counters(data: dict | None) -> list[tuple[str, str, bool]]:
    """The start and step of each counter of the text of a label and of the
    code it draws, as written, and whether it goes on."""
    data = data or {}
    text = data.get('text', '')
    if not isinstance(text, str):
        text = json.dumps(text)
    code = str(data.get('code_text') or '') if data.get('print_type', 'text') in CODE_PRINT_TYPES else ''
    return [(match.group(1) or '1', match.group(2) or '1', bool(match.group(3))) for value in (text, code)
            for match in COUNTER_TEMPLATE.finditer(value)]


def keys(data: dict | None) -> list[str]:
    """The continuing counters of data, each once, without one that is none,
    which its label refuses as it is drawn, see check()."""
    found = []
    for start, step, goes_on in _counters(data):
        if goes_on:
            with contextlib.suppress(ValueError):
                found.append(counter_key(start, check_counter(start, step)))
    return list(dict.fromkeys(found))


def check(data: dict | None):
    """ValueError for a counter of data that is none."""
    for start, step, _ in _counters(data):
        check_counter(start, step)


def read(folder: str) -> dict:
    """The next values kept for the saved labels in folder, by file name;
    ValueError(UNREADABLE) for a file that cannot be read, never written over."""
    try:
        with open(os.path.join(folder, COUNTERS_FILE), encoding='utf-8') as fh:
            found = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logging.getLogger(__name__).warning('%s in %s cannot be read: %s', COUNTERS_FILE, folder, e)
        raise ValueError(UNREADABLE) from None
    if not isinstance(found, dict) or not all(isinstance(kept, dict) for kept in found.values()):
        logging.getLogger(__name__).warning('%s in %s holds no next values', COUNTERS_FILE, folder)
        raise ValueError(UNREADABLE)
    return found


def checked_key(key) -> str:
    """key as it names a counter, ValueError for another."""
    start, _, step = key.partition(':') if isinstance(key, str) else ('', '', '')
    if not (start.isascii() and start.isalnum() and step.isdecimal()):
        raise ValueError(NO_SUCH_COUNTER)
    return counter_key(start, check_counter(start, step))


def _kind(value: str) -> str:
    return 'digits' if value.isdigit() else 'upper' if value.isupper() else 'lower'


def next_value(key: str, value) -> str:
    """value as the next one of the counter key, ValueError where it is no
    start of it: digits for one of digits, at least as many as it has, e.g.,
    017 for 17 and 001, letters of its case for letters."""
    start, step = key.rsplit(':', 1)
    value = str(value).strip()
    check_counter(value, step)
    if _kind(value) != _kind(start):
        raise ValueError(NOT_LIKE_START)
    return value.zfill(len(start)) if value.isdigit() else value


def starts(kept: dict, wanted: list[str]) -> dict:
    """Where the counters wanted start: at the next value kept, else at their
    start; ValueError for a value kept that is none."""
    found = {}
    for key in wanted:
        if key in kept:
            if len(str(kept[key])) > MAX_COUNTER_START_LENGTH:
                raise ValueError(TOO_LONG)
            try:
                found[key] = next_value(key, kept[key])
            except ValueError:
                raise ValueError(KEPT_WRONG) from None
        else:
            found[key] = key.rsplit(':', 1)[0]
    return found


def advanced(started: dict, count: int) -> dict:
    """The next values of counters that started at started, after count labels."""
    return {key: counter_value(start, int(key.rsplit(':', 1)[1]), count) for key, start in started.items()}
