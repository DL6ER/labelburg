"""The jobs of Supvan's printers, each family as the vendor's apps print on it, see protocol.py for the sources;
a T50 or T80 on USB with a roll without a tag first gets a record of the label size ([H] printer.rs:172-242)."""

import logging
import math
import time

from PIL import Image

from ..labels import FormFactor
from . import link, protocol

logger = logging.getLogger(__name__)

# The density every family's apps print with by default ([K] options.ts:22,
# families/t15.ts:36, e11.ts:40, e12.ts:39)
DENSITY = 4
# On USB: polls until the printer is not busy, the buffer polled before each
# stream, 10 times as long on a T50M, between pages, and until it printed
USB_IDLE_POLLS, USB_IDLE_PAUSE = 20, 0.5
BUFFER_POLLS, T50M_BUFFER_POLLS, BUFFER_PAUSE = 400, 4000, 0.02
PAGE_PAUSE = 0.05
USB_DONE_POLLS, USB_DONE_PAUSE = 240, 0.5
# On Bluetooth: polls 100 ms apart until the printer is idle and until it
# prints, 1200 until it printed; the buffer of an E12 500 times at most
POLLS, POLL_PAUSE, DONE_POLLS = 60, 0.1, 1200
E12_BUFFER_POLLS = 500
# An E10 is polled 20 times 100 ms apart on classic Bluetooth, 30 times 200
# ms apart on Bluetooth LE; an E11 16 times 500 ms apart until it printed, and twice as long as it may print
E10_POLLS = {False: (20, 0.1), True: (30, 0.2)}
E11_DONE_POLLS, E11_DONE_PAUSE = 16, 0.5
# Seconds after the data of a stream before it is committed, on an E10 longer
COMMIT_PAUSE, E10_COMMIT_PAUSE = 0.02, 0.05
# Seconds an E11 waits for STRD_MAT
STRD_WAIT = 1.0
# A job that failed is stopped, then polled until it no longer prints, on USB
# fewer times and longer apart
STOP_POLLS, STOP_PAUSE, USB_STOP_POLLS, USB_STOP_PAUSE = 50, 0.02, 20, 0.2
# Until a record given takes, RETURN_MAT is asked RECORD_POLLS times
# RECORD_PAUSE apart ([H] printer.rs:196-242)
RECORD_POLLS, RECORD_PAUSE = 10, 0.2
# The UID of a roll without a tag, as RETURN_MAT tells it
BLANK = '0' * 14


class Stopping(Exception):
    """What keeps the printer from printing a job."""


class Problem(Stopping):
    """A flag of its status that stops a job, see protocol.problems()."""

    def __init__(self, flag: str):
        super().__init__(flag)
        self.flag = flag


class Busy(Stopping):
    """It prints already or stays busy."""


class NotStarted(Stopping):
    """It did not start printing."""


class Stopped(Stopping):
    """It stopped printing, e.g. as its button was pressed."""


class NotPrinted(Stopping):
    """It did not tell that it printed the job in time."""


class TooLongForRecord(Stopping):
    """A label longer than a record tells on a roll without a tag, see record()."""


def tagged(roll: dict | None) -> bool:
    """Whether the roll has a tag of its own: its code is not zero, unlike
    that of a roll without one or of a record given, see record()."""
    return roll is not None and bool(roll['code'].strip('0'))


def record(roll: dict | None, size, family: str = protocol.T50) -> bytes | None:
    """The record to give a T50 or T80 for a roll without a tag or with a record of another size, see
    protocol.rfid_record(); None for a roll with a tag of its own, which is never written over."""
    if roll is None or tagged(roll):
        return None
    across, along, gap = (round(mm) for mm in (*size.tape_size, size.gap))
    if along > protocol.LONGEST_RECORD:
        raise TooLongForRecord()
    made = protocol.rfid_record(kind=kind_of(size), across=across, along=along, gap=gap, family=family)
    return made if roll['uuid'] == BLANK or not _takes(roll, made) else None


def _takes(roll: dict, made: bytes) -> bool:
    """Whether the roll tells all that the record sets, see protocol.recorded()."""
    want = protocol.recorded(made)
    return all(roll[name] == want[name] for name in protocol.RECORDED)


def kind_of(size) -> int:
    """The material type of a label size of the T50 or T80: die-cut where the catalog has such a roll, see T50_ROLLS."""
    kinds = [kind for kind, _ in protocol.T50_ROLLS.get(tuple(size.tape_size), ())]
    if not kinds:
        return protocol.CONTINUOUS if size.form_factor == FormFactor.ENDLESS else protocol.DIE_CUT
    return protocol.DIE_CUT if protocol.DIE_CUT in kinds else kinds[0]


def give(c: link.Link, made: bytes):
    """Give the printer the record of its roll, then ask the roll until it tells all the record sets: it takes it
    a few hundred ms later, every record of Labelburg with the same UID."""
    c.write_record(made)
    for _ in range(RECORD_POLLS):
        time.sleep(RECORD_PAUSE)
        try:
            roll = c.material()
        except link.NoAnswer:
            continue
        if roll is not None and _takes(roll, made):
            return
    logger.info('%s does not tell the record of its roll', c.device)


def lying(img: Image.Image) -> Image.Image:
    """An upright label lying, its rows along the tape, as the label designer draws it and the E series takes it."""
    return img.rotate(-90, expand=True)


def t50_pages(images: list[Image.Image], head: int, kind: int, usb: bool, size: int = protocol.BUFFER,
              turned: bool = False) -> list[tuple[list[bytes], int]]:
    """The streams and the speed of each upright label of a T50 or T80, see protocol.t50_streams()."""
    pages, made = [], {}
    for i, img in enumerate(images):
        last = i == len(images) - 1
        if (key := _key(img, last)) not in made:
            data, bpc = protocol.columns(protocol.t50_raster(img, head, turned=turned))
            made[key] = protocol.t50_streams(data, bpc, DENSITY, kind, last, usb, size)
        pages.append(made[key])
    return pages


def _key(img: Image.Image, *more) -> tuple:
    """What tells copies of a label apart from other labels in a job, which
    are made once."""
    return img.size, img.tobytes(), *more


def e12_labels(images: list[Image.Image], kind: int) -> list[tuple[list[bytes], int]]:
    """The streams and the speed of each upright label of an E12, its
    blank ends added again, see protocol.e12_streams()."""
    labels, made = [], {}
    for img in images:
        if (key := _key(img)) not in made:
            shown = lying(img)
            whole = Image.new('1', (shown.width + 2 * protocol.E12_ENDS, shown.height), 1)
            whole.paste(shown, (protocol.E12_ENDS, 0))
            data, _ = protocol.columns(protocol.e12_raster(whole))
            made[key] = protocol.e12_streams(data, DENSITY, kind)
        labels.append(made[key])
    return labels


class Told:
    """What a job tells while it prints: that the printer started it, and
    how many labels it printed so far."""

    def started(self):
        pass

    def printed(self, n: int):
        pass


class _Count:
    """The labels a job printed as the printer counts them, since the first
    status after it started, told to printed(n); the count it told last."""

    def __init__(self, printed, total: int):
        self.printed, self.total, self.first, self.last = printed, total, None, None

    def __call__(self, state: dict):
        self.last = state['printed']
        if self.first is None:
            self.first = state['printed']
        elif state['printed'] > self.first:
            self.printed(min(self.total, state['printed'] - self.first))


def _check(c: link.Link, state: dict):
    """Problem for the first flag of the status that stops a job; not the
    tag it cannot read of a roll in it without one, see link.Link.tagless."""
    stops, _ = protocol.problems(state['flags'], c.family, c.usb, c.tagless)
    if stops:
        raise Problem(stops[0])


def _quietly(c: link.Link, command: int, a: int = 0, wait: float | None = None):
    """A command whose answer the vendor's apps do not look at."""
    try:
        c.ask(command, a, wait=wait)
    except link.NoAnswer:
        logger.debug('%s did not answer 0x%02x', c.device, command)


def _stop(c: link.Link):
    """Stop a job that failed where the printer prints it, polled until it
    stops."""
    polls, pause = (USB_STOP_POLLS, USB_STOP_PAUSE) if c.usb else (STOP_POLLS, STOP_PAUSE)
    try:
        if 'printing' not in c.status()['flags']:
            return
        c.ask(protocol.STOP_PRINT)
        for _ in range(polls):
            time.sleep(pause)
            if 'printing' not in c.status()['flags']:
                return
    except (OSError, link.SupvanError) as e:
        logger.info('The job on %s was not stopped: %s', c.device, e)


def _until(c: link.Link, done, polls: int, error, count=None, pause: float | None = None, checked: bool = True,
           first: bool = True, each=None) -> dict:
    """The status once done(its flags), polled pause apart, with first also before the first poll; each status
    checked where checked, see _check(), and given to count and each(); error() after polls."""
    pause = POLL_PAUSE if pause is None else pause
    for _ in range(polls):
        if first:
            time.sleep(pause)
        state = c.status()
        if checked:
            _check(c, state)
        if count is not None:
            count(state)
        if each is not None:
            each(state)
        if done(state['flags']):
            return state
        if not first:
            time.sleep(pause)
    raise error()


def _idle(c: link.Link, polls: int, pause: float | None = None, each=None) -> dict:
    """The status once the printer is no longer busy, Busy after polls."""
    return _until(c, lambda flags: 'device_busy' not in flags, polls, Busy, pause=pause, checked=False, first=False,
                  each=each)


def _room(c: link.Link, count: _Count, first: bool = True) -> dict:
    """The status once the buffer has room; Stopped where the printer neither prints nor is busy, on a T50 or T80
    unless its battery is low ([K] t5080-bt.ts:428-436, t15.ts:321-334)."""
    going = {'printing', 'device_busy'} | ({'low_battery'} if c.family in (protocol.T50, protocol.T80) else set())

    def going_on(state: dict):
        if not state['flags'] & going:
            raise Stopped()
    return _until(c, lambda flags: 'buffer_full' not in flags, BUFFER_POLLS + 1, Busy, count, BUFFER_PAUSE, first=first,
                  each=going_on)


def _page_left(c: link.Link, count: _Count, polls: int) -> dict:
    """The status once the page before left the buffer, polled PAGE_PAUSE
    apart: Stopped where the printer no longer prints, Busy after polls."""
    def printing(state: dict):
        if 'buffer_full' in state['flags'] and 'printing' not in state['flags']:
            raise Stopped()
    return _until(c, lambda flags: 'buffer_full' not in flags, polls + 1, Busy, count, PAGE_PAUSE, first=False,
                  each=printing)


def _not_printing(state: dict):
    """Busy for a printer that prints already."""
    if 'printing' in state['flags']:
        raise Busy()


def t50_usb(c: link.Link, pages: list[tuple[list[bytes], int]], told, t50m: bool = False, made: bytes | None = None):
    """A job of a T50 or T80 on USB, each page its streams and speed; made, a record for its roll, see record()."""
    c.ask(protocol.CHECK_DEVICE)
    state = _idle(c, USB_IDLE_POLLS + 1, USB_IDLE_PAUSE)
    _not_printing(state)
    if made is not None:
        # Not into a printer without a roll: anything else that stops it first
        _check(c, state)
        give(c, made)
        state = c.status()
    _check(c, state)
    c.ask(protocol.START_PRINT, 1)
    told.started()
    count = _Count(told.printed, len(pages))
    polls = T50M_BUFFER_POLLS if t50m else BUFFER_POLLS
    try:
        for n, (streams, speed) in enumerate(pages):
            # Once the page before left the buffer its first stream goes at once
            room = n and _page_left(c, count, polls)
            for stream in streams:
                if not room:
                    _until(c, lambda flags: 'buffer_full' not in flags, polls + 1, Busy, count, BUFFER_PAUSE, first=False)
                room = None
                c.usb_stream(stream, speed)
        # Done once it printed after the last stream: it told so, or counts more labels
        begun, before = [], count.last

        def printed(state: dict):
            if 'printing' in state['flags'] or state['printed'] != before:
                begun.append(state)
        _until(c, lambda flags: begun and 'printing' not in flags, USB_DONE_POLLS, NotPrinted, count, USB_DONE_PAUSE,
               first=False, each=printed)
    except Exception:
        _stop(c)
        raise


def t50_bt(c: link.Link, pages: list[tuple[list[bytes], int]], told):
    """A job of a T50 or T80 on Bluetooth: its data frames answered on
    classic Bluetooth, not on Bluetooth LE ([K] README.md:53-55)."""
    c.ask(protocol.CHECK_DEVICE)
    state = _idle(c, POLLS + 1, each=_not_printing)
    _check(c, state)
    c.ask(protocol.START_PRINT, 0)
    told.started()
    count = _Count(told.printed, len(pages))
    try:
        _until(c, lambda flags: 'printing' in flags, POLLS + 1, NotStarted, count)
        for streams, speed in pages:
            for stream in streams:
                _room(c, count, first=False)
                c.bt_stream(stream, acks='' if c.le else 'frame')
                time.sleep(COMMIT_PAUSE)
                c.ask(protocol.BUF_FULL, len(stream), speed)
        _until(c, lambda flags: not flags & {'printing', 'device_busy'}, DONE_POLLS, NotPrinted, count)
    except Exception:
        _stop(c)
        raise


def e10(c: link.Link, images: list[Image.Image], die_cut: bool, gap: int, name: str, told):
    """A job of an E10, see protocol.e10_job(); on classic Bluetooth its data frames go whole, in pieces where the
    name it answers RD_DEV_NAME with has an E ([K] families/t15.ts:428-440)."""
    made, labels = {}, []
    for img in images:
        if (key := _key(img)) not in made:
            made[key] = protocol.columns(protocol.e_raster(lying(img)))[0]
        labels.append(made[key])
    streams, counts, back = protocol.e10_job(labels, DENSITY, die_cut, gap, protocol.CUT_LAST, c.le)
    piece, pause = ((link.PIECE, 0.0) if c.le else (link.PIECE, link.SLOW_PAUSE) if 'E' in name
                    else (protocol.FRAME, 0.0))
    polls, poll_pause = E10_POLLS[c.le]
    state = _idle(c, polls, poll_pause, each=_not_printing)
    _check(c, state)
    _quietly(c, protocol.SET_HEADRATE, protocol.head_rate(DENSITY))
    c.ask(protocol.START_PRINT, 0)
    told.started()
    count = _Count(told.printed, len(images))

    def seated(state: dict):
        if 'ribbon_rw_error' in state['flags']:
            raise Problem('ribbon_rw_error')
    try:
        _until(c, lambda flags: 'printing' in flags, polls, NotStarted, count, poll_pause, checked=False)
        _quietly(c, protocol.PAPER_BACK, back)
        n = 0
        for each in counts:
            for _ in range(each):
                _room(c, count)
                c.bt_stream(streams[n], stale=True, announced=True, piece=piece, pause=pause, acks='strict')
                n += 1
                time.sleep(E10_COMMIT_PAUSE)
                c.ask(protocol.BUF_FULL, 0)
        _until(c, lambda flags: not flags & {'printing', 'device_busy'}, DONE_POLLS, NotPrinted, count, checked=False,
               each=seated)
    except Exception:
        _stop(c)
        raise


def e11(c: link.Link, images: list[Image.Image], length_mm: float, continuous: bool, told, seconds: float):
    """A job of an E11: its roll read again, its print position set, each label laid out by its dots a mm; seconds,
    how long it may print."""
    try:
        c.material()
        c.ask(protocol.STRD_MAT, wait=STRD_WAIT)
    except link.NoAnswer:
        logger.debug('%s did not tell its roll', c.device)
    for command in (protocol.BLT_CONTROL, protocol.SET_H_SHIFT, protocol.SET_V_SHIFT):
        _quietly(c, command)
    # As G15Print: one printing already is refused, one printing once checked stopped ([K] e11.ts:348-361)
    _not_printing(c.status())
    c.ask(protocol.CHECK_DEVICE)

    def stopped(state: dict):
        if 'printing' in state['flags']:
            _quietly(c, protocol.STOP_PRINT)
    state = _idle(c, POLLS, each=stopped)
    _check(c, state)
    try:
        dpmm = protocol.dots_per_mm(c.ask(protocol.READ_DPI))
    except link.NoAnswer:
        dpmm = protocol.DOTS_PER_MM
    c.ask(protocol.START_PRINT, 0)
    told.started()
    count = _Count(told.printed, len(images))
    made = {}
    try:
        _until(c, lambda flags: 'printing' in flags, POLLS, NotStarted, count, checked=False)
        for n, img in enumerate(images):
            # Asked before each label, as G15Print asks for a change of its dots a mm
            c.status()
            last = n == len(images) - 1
            if (key := _key(img, last)) not in made:
                data, _ = protocol.columns(protocol.e_raster(lying(img)))
                margins = protocol.e11_margins(length_mm, len(data) // 12, continuous, dpmm)
                made[key] = protocol.e11_label(data, DENSITY, last, margins)
            streams = made[key]
            for stream in streams:
                _room(c, count)
                c.bt_stream(stream, stale=True, announced=True, pause=link.SLOW_PAUSE, acks='strict',
                            ack_wait=link.E11_ACK_WAIT)
                time.sleep(COMMIT_PAUSE)
                c.ask(protocol.BUF_FULL, 0)
        polls = E11_DONE_POLLS + math.ceil(2 * seconds / E11_DONE_PAUSE)
        state = _until(c, lambda flags: 'printing' not in flags, polls, NotPrinted, count, E11_DONE_PAUSE)
    except NotPrinted:
        # Still printing: left to print, as G15Print leaves it ([K] e11.ts:395-410)
        logger.info('%s still prints', c.device)
        return
    except Exception:
        _stop(c)
        raise
    if count.last == count.first:
        raise NotPrinted()


def e12(c: link.Link, labels: list[tuple[list[bytes], int]], told):
    """A job of an E12, each label a job of its own, see e12_labels(), told
    printed once it is."""
    for n, (streams, speed) in enumerate(labels):
        c.ask(protocol.CHECK_DEVICE)
        _until(c, lambda flags: not flags & {'device_busy', 'printing'}, POLLS, Busy, first=False)
        c.ask(protocol.START_PRINT, 0)
        if not n:
            told.started()
        try:
            _until(c, lambda flags: 'printing' in flags, POLLS, NotStarted, first=False)
            for stream in streams:
                _until(c, lambda flags: 'buffer_full' not in flags, E12_BUFFER_POLLS, Busy, pause=BUFFER_PAUSE,
                       first=False)
                c.bt_stream(stream, acks='frame')
                time.sleep(COMMIT_PAUSE)
                c.ask(protocol.BUF_FULL, len(stream), speed)
            _until(c, lambda flags: not flags & {'printing', 'device_busy', 'buffer_full'}, DONE_POLLS, NotPrinted,
                   first=False)
        except Exception:
            _stop(c)
            raise
        told.printed(n + 1)
