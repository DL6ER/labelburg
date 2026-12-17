"""How far a printer is with the job it prints, and how long that still
takes. The estimate comes from the print speed the maker gives for the
model, which printers rarely reach. It is corrected by how long the jobs of
the printer took before, and while printing by the labels the printer
reports printed."""

import threading
import time

from . import devices

# A job takes at most this many times as long as estimated, and at least
# its inverse, as far as later estimates are concerned. A job that waited
# for a closed cover says little about the printer.
SLOWEST = 4

# The job each printer prints, by lock key
_jobs = {}
# How long the jobs of each printer took compared to the estimate, by lock
# key and mode, e.g. printing fast
_factors = {}
_guard = threading.Lock()


class _Job:
    def __init__(self, seconds: list[float], estimated: bool, factor: float, mode):
        # The estimated seconds of each label, corrected by the factor
        self.seconds = [s * factor for s in seconds]
        self.raw = sum(seconds)
        self.estimated = estimated
        self.mode = mode
        self.started = self.printed_at = time.monotonic()
        self.printed = 0
        self.counted = False
        # Whether it ended when the printer was done, see held()
        self.measured = True
        self.stage = None
        self.percent = None
        self.waiting = False
        # Waiting before it starts, e.g. for the job before, see paused()
        self.paused = False
        self.unit = 'label'


def start(device: str, lengths: list[float], speed: tuple[float, float], mode=None, unit: str = 'label'):
    """A job starts on the printer: labels of lengths in mm along the paper,
    printed at speed, mm/s and the seconds each label takes besides, e.g. to
    feed and cut it. A speed of 0 gives no estimate. unit is page where each
    is a page of several labels."""
    mm_per_second, besides = speed
    seconds = [besides + length / mm_per_second for length in lengths] if mm_per_second > 0 else [0.0] * len(lengths)
    key = devices.lock_key(device)
    with _guard:
        _jobs[key] = _Job(seconds, mm_per_second > 0, _factors.get((key, mode), 1.0), mode)
        _jobs[key].unit = unit


def counting(device: str):
    """The printer of the job tells each label it printed, see printed()."""
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if job:
            job.counted = True


def printed(device: str, count: int):
    """The printer printed count labels of the job so far."""
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if job and count > job.printed:
            job.printed, job.printed_at = count, time.monotonic()
            job.stage = job.percent = None
            job.waiting = False


def stage(device: str, name: str, percent: int | None = None):
    """What the printer does with the label it prints, e.g. preheating."""
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if job:
            job.stage, job.percent = name, percent


def waiting(device: str, reason: str | None):
    """The printer waits for reason to be fixed, e.g. the cover to be closed,
    and prints the job then; None once it is fixed. How long the job takes
    is no longer estimated."""
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if job:
            job.stage, job.percent, job.waiting, job.estimated = reason, None, reason is not None, False


def paused(device: str, reason: str | None):
    """The job waits before it starts, for reason where given, e.g. for the
    job before to be printed, see resumed(). Unlike waiting(), its estimate
    stays, though its time left is not told."""
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if job:
            job.stage, job.paused = reason, True


def resumed(device: str):
    """The job starts now, e.g. once the printer printed the job before it
    paused for, see paused(): its time counts from now."""
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if job:
            job.stage, job.paused = None, False
            job.started = job.printed_at = time.monotonic()


def finish(device: str, success: bool):
    """The job ended. One that printed all its labels tells how fast the
    printer prints in its mode."""
    key = devices.lock_key(device)
    with _guard:
        job = _jobs.pop(key, None)
        if not (job and success and job.estimated and job.raw > 0 and job.measured):
            return
        factor = min(max((time.monotonic() - job.started) / job.raw, 1 / SLOWEST), SLOWEST)
        before = _factors.get((key, job.mode))
        _factors[(key, job.mode)] = factor if before is None else (before + factor) / 2


def held(device: str):
    """Wait as long as the job is estimated to print, for a printer that
    does not tell when it printed it. Such a job tells nothing of how fast
    the printer prints."""
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if not job:
            return
        job.measured = False
        left = _seconds_left(job) if job.estimated else 0.0
    time.sleep(max(left, 0.0))


def estimate(device: str) -> tuple[float, float]:
    """When the job started and how long the printer prints it in all, as
    estimated, for a job that counts no labels and ends before: it tells
    nothing of how fast the printer prints."""
    now = time.monotonic()
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if not job:
            return now, 0.0
        job.measured = False
        if not job.estimated:
            return now, 0.0
        # At least as long as it took so far, e.g. to take a long write
        return job.started, max(sum(job.seconds), now - job.started)


def running(device: str) -> bool:
    return devices.lock_key(device) in _jobs


def status_wait(device: str) -> float:
    """How long a status query waits for the printer: not at all while a
    job of this server holds it, the job tells how it is."""
    return 0 if running(device) else devices.STATUS_LOCK_TIMEOUT


def state(device: str) -> dict | None:
    """The job of the printer as /api/printer_status tells it, None if it
    prints none: its labels, the label it prints if it tells, what it does
    with it if it tells, and the seconds left if they can be estimated."""
    with _guard:
        job = _jobs.get(devices.lock_key(device))
        if not job:
            return None
        result = {'labels': len(job.seconds)}
        if job.counted:
            result['label'] = min(job.printed + 1, len(job.seconds))
        if job.stage:
            result['stage'] = job.stage
            if job.percent is not None:
                result['percent'] = job.percent
        if job.waiting:
            result['waiting'] = True
        if job.estimated and not job.paused:
            result['seconds_left'] = round(_seconds_left(job))
        if job.unit != 'label':
            result['unit'] = job.unit
        return result


def _seconds_left(job: _Job) -> float:
    done = job.printed
    # The labels printed tell how much slower or faster than estimated
    # the printer prints this job
    before = sum(job.seconds[:done])
    scale = (job.printed_at - job.started) / before if done and before > 0 else 1
    since = time.monotonic() - job.printed_at
    left = scale * sum(job.seconds[done:]) - since
    # The label being printed may take longer than estimated
    return max(left, scale * sum(job.seconds[done + 1:]))
