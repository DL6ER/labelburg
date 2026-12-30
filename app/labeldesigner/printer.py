"""Printing and the printers: the print queue, the simulator and the
detection of printers. What depends on the protocol of a printer is in its
driver (drivers/)."""

import copy
import collections
import concurrent.futures
import contextlib
import datetime
import functools
import io
import ipaddress
import logging
import os
import threading
import time
from typing import NamedTuple
from urllib.parse import urlsplit

from flask import Config
from PIL import Image

from app.utils import image_to_png_bytes
from config import Default

from . import bluetooth, drivers, ipp, mdns, sheets, unknown
from .drivers import devices, progress, reach, transports, usbip
from .drivers.backends import NO_DEVICES, NoLibusb
from .drivers.base import SWITCH_OFF_NOT_TAKEN, SWITCH_OFF_UNSURE, network_status
from .label import on_white
from .label_names import check_label_size, label_dpi, label_of

SIMULATED_LABELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'simulated_labels')

BUSY = devices.JOB_BUSY
BRIEFLY_BUSY = devices.BRIEFLY_BUSY
WRONG_MODEL = 'The printer is another model than the label was made for, print it again'
NO_FEED = 'This printer offers no feed and cut'
# Of a printer that could not be told when to switch off, see switch_off()
NOT_SWITCHED = 'The printer could not be told when to switch off'
NOT_SWITCHED_LOGGED = devices.logged(NOT_SWITCHED)
# Of one that took it while the settings could not be saved
SWITCHED_NOT_KEPT = 'The printer took when to switch off, but the setting could not be kept'

# Number of simulated labels kept in SIMULATED_LABELS_DIR, older ones are
# deleted so that printing to the simulator cannot fill up the disk
MAX_SIMULATED_LABELS = 100
# The simulator as the label designer lists it
DEMO_NAME = 'Demo printer'
# What the newest jobs printed on the demo printer, by job: their labels or
# pages, made into one picture once it is asked for
PICTURE_GONE = 'This picture is no longer kept, print the label again'
PICTURE_NOT_MADE = 'This picture could not be made'
MAX_DEMO_PICTURES = 20
MAX_DEMO_PICTURE_BYTES = 60_000_000
MAX_PICTURE_LABELS = 100
MAX_PICTURE_PIXELS = 20_000_000
PICTURE_GAP = 12
PICTURE_GAP_COLOR = (217, 217, 217)
_demo_pictures: collections.OrderedDict[str, '_Kept'] = collections.OrderedDict()
_demo_bytes = 0
_demo_lock = threading.Lock()
# Counted up as printed labels stop being kept: a job queued before keeps none
_demo_epoch = 0

logger = logging.getLogger(__name__)

# Where printers are looked for when PRINTER_PRINTER is '?'. The tests point
# them elsewhere, so that they never find, let alone print on, a real printer.
USB_PRINTER_DEVICES = [f'/dev/usb/lp{i}' for i in range(0, 11)]
# Network printers that announce themselves (DNS-SD, as for Bonjour and
# CUPS). Asking takes a second, the answer is kept for a minute.
NETWORK_DISCOVERY = True
DISCOVERY_INTERVAL = 60
# (time.monotonic() of the last discovery, printers found), None before the
# first. The monotonic clock starts at boot, so a time of 0 would count as
# recent in a container started less than a minute ago.
_discovered = None
# A printer found before stays for FOUND_KEPT seconds after the last round
# that found it, e.g. a VC-500W busy with a label misses a round: its address
# -> (time.monotonic() it was last found, (address, model))
FOUND_KEPT = 3 * DISCOVERY_INTERVAL
_found = {}
# Printers on Bluetooth LE, e.g. a Niimbot B1. Searched for in the background
# for BLUETOOTH_SEARCH seconds, first at the first detection, then when the
# label designer looks for printers, at most every BLUETOOTH_INTERVAL
# seconds: the search takes the radio. Classic Bluetooth only when looking,
# see drivers.classic_bluetooth(). Kept while the server runs, by address
# with their model, since a printer connected stops advertising.
BLUETOOTH_DISCOVERY = True
BLUETOOTH_SEARCH = 5.0
BLUETOOTH_INTERVAL = 60
_bluetooth: dict[str, str] = {}
# Label printers the searches found there that no driver prints on, see
# unknown.py, by address with the number of the search that found one last.
# Kept for UNKNOWN_KEPT searches, as one may miss a round of advertising.
UNKNOWN_KEPT = 3
_bluetooth_unknown: dict[str, tuple[int, dict]] = {}
# time.monotonic() of the last search started, None before the first; the
# search running
_bluetooth_searched = None
_bluetooth_thread = None
_bluetooth_lock = threading.Lock()


def configured_printers(config) -> list[tuple[str, str, str]]:
    """The printers of PRINTERS as (model, device, name), the name is empty
    for a printer without one."""
    return [(drivers.canonical(entry[0]), entry[1], entry[2] if len(entry) > 2 else '') for entry in config.get('PRINTERS') or []]


def is_simulation(device_specifier) -> bool:
    return devices.is_demo(device_specifier)


def _prune_simulated_labels():
    # The names start with a timestamp, so sorting by name sorts by age
    labels = sorted((entry for entry in os.scandir(SIMULATED_LABELS_DIR) if entry.name.endswith('.png')), key=lambda entry: entry.name)
    for entry in labels[:-MAX_SIMULATED_LABELS]:
        try:
            os.remove(entry.path)
        except OSError:
            logger.debug('Failed to remove simulated label %s', entry.path, exc_info=True)


class _Simulator:
    """Keeps the labels of a job printed on the simulator as PNG files."""

    def __init__(self):
        os.makedirs(SIMULATED_LABELS_DIR, exist_ok=True)
        self._ts = datetime.datetime.now(datetime.UTC).strftime('%Y%m%d_%H%M%S_%f')

    def __call__(self, image, name: str):
        path = os.path.join(SIMULATED_LABELS_DIR, f'{self._ts}_{name}.png')
        image.save(path, format='PNG')
        logger.info('Saved simulated label to %s', path)


class _Picturing(_Simulator):
    """The simulator, which also takes each label or page of a job upright as
    the label designer shows it as it prints, kept as a quickly made PNG
    (made), and lets it go at once."""

    def __init__(self, entries: list):
        super().__init__()
        self.made, self.failed, self.gray, self._width, self._height, self._bytes = [], False, True, 0, 0, 0
        # A page (sheets.Sheet) keeps what it made in its first label. The
        # drivers keep each entry as it prints, in their order.
        self._own = [entry['label'].labels if isinstance(entry['label'], sheets.Sheet) else [entry['label']] for entry in entries]
        self._firsts = [own[0] for own in self._own]
        self._labels = list({id(label): label for label in self._firsts}.values())
        self._kept = [getattr(label, 'keep_generated', False) for label in self._labels]
        for label in self._labels:
            label.keep_generated = True

    def __call__(self, image, name: str):
        super().__call__(image, name)
        # The picture is a side job: without it the labels print all the same
        try:
            self._take()
        except Exception:
            logger.exception('The picture of a job on the demo printer could not be taken')
            self.failed = True
            self.close()

    def _take(self):
        if not self._labels:
            return
        made = self._firsts[len(self.made)]
        shown = getattr(made, 'shown', None)
        # Also what the other labels of its page made
        for label in self._own[len(self.made)]:
            label.generated = label.shown = None
        if shown is None:
            self.close()
            return
        width, height = max(self._width, shown.width), self._height + bool(self.made) * PICTURE_GAP + shown.height
        if len(self.made) >= MAX_PICTURE_LABELS or self.made and width * height > MAX_PICTURE_PIXELS:
            self.close()
            return
        out = io.BytesIO()
        shown.save(out, 'PNG', compress_level=1)
        self._bytes += out.tell()
        if self._bytes > MAX_DEMO_PICTURE_BYTES:
            raise MemoryError('The picture is larger than the pictures kept may be')
        self.made.append(out.getvalue())
        self._width, self._height = width, height
        # Known once it is made, e.g. the colors of its templates
        self.gray = self.gray and not getattr(made, 'in_color', False)

    def close(self):
        """Back as the labels were, none kept."""
        for label, keep in zip(self._labels, self._kept):
            label.keep_generated = keep
            label.generated = label.shown = None
        self._labels = []


def stacked(images: list, gray: bool = False) -> Image.Image:
    """The images one below the other, centered on the widest, a gap between
    them, in gray or in color."""
    mode = 'L' if gray else 'RGB'
    width = max(image.width for image in images)
    gap = PICTURE_GAP_COLOR[0] if gray else PICTURE_GAP_COLOR
    out = Image.new(mode, (width, sum(image.height for image in images) + PICTURE_GAP * (len(images) - 1)), gap)
    top = 0
    for image in images:
        image = on_white(image).convert(mode)
        out.paste(image, ((width - image.width) // 2, top))
        top += image.height + PICTURE_GAP
    return out


class _Kept:
    """The picture of a job: the PNGs of its labels or pages until it is asked
    for, then its PNG; neither where it could not be made."""

    def __init__(self, title: str, pngs: list | None, gray: bool):
        self.title, self.pngs, self.gray, self.png = title, pngs, gray, None
        self.size = sum(len(png) for png in pngs or ())
        # Made once, also where it is asked for twice at once
        self.making = threading.Lock()


def clear_demo_pictures(queued_too: bool = False):
    """Remove the pictures kept, with queued_too also those of the jobs
    queued now, see keep_demo_picture()."""
    global _demo_epoch, _demo_bytes
    with _demo_lock:
        _demo_pictures.clear()
        _demo_bytes = 0
        _demo_epoch += queued_too


def demo_epoch() -> int:
    with _demo_lock:
        return _demo_epoch


def keep_demo_picture(job_id: str, title: str, epoch: int, pngs: list | None, gray: bool = False):
    """Keep what a job printed on the demo printer, the PNGs of its labels or
    pages (_Picturing.made), for demo_picture(); None where they could not be
    taken. Nothing where clear_demo_pictures(queued_too=True) ran since epoch."""
    global _demo_bytes
    kept = _Kept(title, pngs, gray)
    with _demo_lock:
        if epoch != _demo_epoch:
            return
        if job_id in _demo_pictures:
            _demo_bytes -= _demo_pictures[job_id].size
        _demo_pictures[job_id] = kept
        _demo_pictures.move_to_end(job_id)
        _demo_bytes += kept.size
        # The newest one fits, see _Picturing
        while len(_demo_pictures) > 1 and (len(_demo_pictures) > MAX_DEMO_PICTURES or _demo_bytes > MAX_DEMO_PICTURE_BYTES):
            _demo_bytes -= _demo_pictures.popitem(last=False)[1].size


def demo_picture(job_id: str) -> tuple[str, bytes | None] | None:
    """The title and the PNG picture of what a job printed, made from what
    keep_demo_picture() kept the first time it is asked for, None in place
    of one that could not be made; None for an older or unknown job."""
    global _demo_bytes
    with _demo_lock:
        kept = _demo_pictures.get(job_id)
    if kept is None:
        return None
    with kept.making:
        if kept.pngs is not None:
            png = None
            try:
                png = image_to_png_bytes(stacked([Image.open(io.BytesIO(made)) for made in kept.pngs], kept.gray), gray=kept.gray)
            except Exception:
                logger.exception('The picture of job %s could not be made', job_id)
            with _demo_lock:
                if _demo_pictures.get(job_id) is kept:
                    _demo_bytes += len(png or b'') - kept.size
                kept.pngs, kept.png, kept.size = None, png, len(png or b'')
    # Not where the pictures were cleared meanwhile
    with _demo_lock:
        return (kept.title, kept.png) if _demo_pictures.get(job_id) is kept else None


class Drawn(NamedTuple):
    """The first label of a queue as PrinterQueue.check() drew it: its image
    as made for the printer, which may change its colors, e.g., the VC-500W
    saturates them, as the label designer shows it (upright, a page of
    several labels laid out as sheets.page_view() does), and the label with
    its templates filled in."""
    image: Image.Image
    shown: Image.Image
    label: object


class PrinterQueue:
    def __init__(self, model, device_specifier, label_size, resolved=False):
        # A printer known by its address or device ID is that model, a model
        # resolved before is taken as it is: resolving may ask the printer
        self.driver, model = (drivers.for_model(model), model) if resolved else drivers.resolve(device_specifier, model)
        # A clear message instead of "Wrong pixel width" from the raster commands
        check_label_size(label_size, model)
        self.model = model
        self.device_specifier = device_specifier
        self.label_size = label_size
        # Cut after each label, the last one or none (see routes._cutting),
        # on PT printers and the VC-500W half cut between labels not cut, on
        # PT printers chain printing
        self.cut = 'each'
        self.half_cut = True
        self.chain = False
        # The end of the labels that leaves the printer first, top or bottom,
        # None as the driver prints them
        self.leaves_first = None
        # mm its labels are moved right and down, as calibrated for the printer
        self.offset = (0.0, 0.0)
        # How the printer finds the start of each label, one of
        # diecut.SENSINGS, None as it is set up
        self.sensing = None
        # The roll of a printer of two, left or right, None for its first
        self.side = None
        # Whether the cutter of a model whose cutter is an option is attached
        self.cutter = False
        # On a sheet of labels, the label the first copy goes on, from 1,
        # whether it is where the last print ended once it prints, and
        # whether plain paper gets lines to cut along
        self.start = 1
        self.goes_on = False
        self.cut_lines = False
        # Called with how many pages of the job the printer took so far, where
        # it takes them one at a time, e.g. sheets of labels as PDF
        self.sent_pages = None
        # On the demo printer, the job id, title and demo_epoch() to keep the
        # picture of what it prints with, see keep_demo_picture()
        self.picture = None
        self._print_queue = []

    def add_label_to_queue(self, label, high_res: bool = False, fast: bool = False):
        problem = self.driver.resolution_problem(self.model, high_res)
        if problem:
            raise ValueError(problem)
        # Turned once for all drivers where the other end than the driver's
        # leaves first, the preview stays upright
        driver_end = 'top' if self.driver.capabilities(self.model)['leaves_turned'] else 'bottom'
        # A sheet of labels comes out as it lies, whichever end first
        label.turned = self.leaves_first not in (None, driver_end) and not sheets.is_paper(label_of(self.label_size))
        self._print_queue.append({
            'label': label,
            'high_res': high_res,
            'fast': fast
        })

    def images(self) -> list:
        """The images of the labels queued, e.g. uploaded photos, which the
        job holds until it prints. Copies share theirs."""
        return [entry['label'].image for entry in self._print_queue]

    def _model_problem(self) -> str:
        """Why the job cannot go to a printer shared over USB/IP: it cannot
        be reached, or the device ID of its import names another model than
        the job was made for, e.g. one taken from the configuration before
        it told its own."""
        if not usbip.is_address(self.device_specifier):
            return ''
        try:
            # Of another resolution where the device ID names none, see drivers.told_as()
            told = drivers.told_as(self.model, usbip.connect(self.device_specifier).device_id)
        except (OSError, ValueError) as e:
            logger.warning('Printing on %s failed: %s', self.device_specifier, e)
            return devices.not_sent(e)
        if told and told != self.model:
            logger.warning('Not sent to %s, it is a %s, not a %s', self.device_specifier, told, self.model)
            return WRONG_MODEL
        return ''

    def _pages(self, count: int) -> list[tuple[int, int]]:
        """Where the pages of count labels start in the queue and the labels
        each leaves out at its start: the first page from self.start on."""
        label = label_of(self.label_size)
        per = sheets.per_sheet(label) if label else 1
        skip = min(max(self.start, 1), per) - 1
        starts = [0] + list(range(per - skip, count, per))
        return [(i, skip if i == 0 else 0) for i in starts]

    def _grouped(self, entries: list[dict]) -> list[dict]:
        """The entries of the queue as printed: on a roll with several labels
        to a page or a sheet of labels, the labels of each page as one, see
        sheets.Sheet."""
        label = label_of(self.label_size)
        if not label or (sheets.per_sheet(label) == 1 and not sheets.is_paper(label)):
            return entries
        pages = self._pages(len(entries)) + [(len(entries), 0)]
        return [dict(entries[i], label=sheets.Sheet(label, [entry['label'] for entry in entries[i:end]], skip))
                for (i, skip), (end, _) in zip(pages, pages[1:])]

    def label_cuts(self) -> list[bool]:
        """Whether the printer cuts after each label of the queue, as
        self.cut says: after each one, the last one or none."""
        last = len(self._print_queue) - 1
        return [self.cut == 'each' or (self.cut == 'last' and i == last) for i in range(last + 1)]

    def check(self) -> Drawn | None:
        """The first label of the queue, drawn as printing draws it, which
        raises what printing would raise for it. None without labels. It is
        drawn again when it prints."""
        if not self._print_queue:
            return None
        pages = self._pages(len(self._print_queue))
        page = self._print_queue[:pages[1][0] if len(pages) > 1 else len(self._print_queue)]
        made = [entry['label'] for entry in page]
        # A page (sheets.Sheet) takes over the turn of its labels, which keep
        # it for printing
        kept = [(each.turned, getattr(each, 'keep_generated', False)) for each in made]
        made[0].keep_generated = True
        try:
            [first] = self._grouped(page)
            cut = self.cut == 'each' or self.cut == 'last' and len(page) == len(self._print_queue)
            # Drawn as long as the cutter cuts it off, alone
            if cut and (shortest := cut_shortest(self.model, self.label_size, page[0]['high_res'], self.cutter)):
                made[0].lengthen(shortest)
            self.driver.render(self, [dict(first, cut=cut)], None)
            return Drawn(made[0].generated, made[0].shown, made[0])
        finally:
            for each, (turned, keep) in zip(made, kept):
                each.turned, each.keep_generated = turned, keep
            made[0].generated = made[0].shown = None

    def process_queue(self) -> str:
        """Print the labels of the queue as one job."""
        if not self._print_queue:
            logger.warning("Print queue is empty.")
            return "Print queue is empty."

        labels = len(self._print_queue)
        self._print_queue = self._grouped(self._print_queue)
        size = label_of(self.label_size)
        unit = 'page' if size and (sheets.per_sheet(size) > 1 or sheets.is_paper(size)) else 'label'
        entries = [dict(entry, cut=cut) for entry, cut in zip(self._print_queue, self.label_cuts())]
        self._print_queue.clear()

        # Hold the device for the whole job so that neither status queries nor
        # other jobs get in between
        simulation = is_simulation(self.device_specifier)
        lock = contextlib.nullcontext(True) if simulation else devices.device_lock(self.device_specifier, job=True)
        with lock as acquired:
            if not acquired:
                logger.warning('Printer %s is busy with another job', self.device_specifier)
                return BUSY
            problem = '' if simulation else self._model_problem()
            if problem:
                return problem
            logger.info('Printing %d labels', labels)
            if simulation:
                keep = _Picturing(entries) if self.picture else _Simulator()
                try:
                    self.driver.render(self, entries, keep)
                finally:
                    if self.picture:
                        keep.close()
                _prune_simulated_labels()
                if self.picture:
                    keep_demo_picture(*self.picture, None if keep.failed else keep.made or None, keep.gray)
                return ''
            job = self.driver.render(self, entries, None)
            # Estimated for the mode the printer prints in: fast or for
            # quality, at 600 dpi, in red
            fast = all(entry['fast'] for entry in entries)
            red = 'red' in str(self.label_size)
            mode = (fast, any(entry['high_res'] for entry in entries), red)
            return self._send(job, len(entries), mode, unit)

    def _send(self, job, labels: int, mode: tuple[bool, bool, bool], unit: str = 'label') -> str:
        """Send the job of the locked printer, its progress counted."""
        fast, _, red = mode
        lengths = self.driver.label_lengths(job) or [0.0] * labels
        progress.start(self.device_specifier, lengths, self.driver.print_speed(self.model, fast, red), mode, unit)
        printed = False
        try:
            with transports.sending() as sent:
                message = self.driver.send(self, job)
            if message and self.driver.answers_first and sent.dropped():
                logger.info('Sending the job to %s again, its connection dropped before the printer answered', self.device_specifier)
                with transports.sending():
                    message = self.driver.send(self, job)
            printed = not message
            return message
        finally:
            progress.finish(self.device_specifier, printed)

    def print_calibration(self) -> str:
        """Print the calibration label of the printer, see
        Driver.calibration_job()."""
        if is_simulation(self.device_specifier):
            return ''
        return self._send_alone(self.driver.calibration_job(self))

    def feed(self) -> str:
        """Feed the paper of the printer, cut where it cuts, see
        Driver.feed_kind()."""
        job = self.driver.feed_job(self)
        if job is None:
            raise ValueError(NO_FEED)
        return '' if is_simulation(self.device_specifier) else self._send_alone(job)

    def _send_alone(self, job) -> str:
        """Send a job of its own, e.g. the calibration label, held and checked
        as process_queue() sends the labels of the queue."""
        with devices.device_lock(self.device_specifier, job=True) as acquired:
            if not acquired:
                logger.warning('Printer %s is busy with another job', self.device_specifier)
                return BUSY
            return self._model_problem() or self._send(job, 1, (False, False, False))


def switch_off(device: str, model: str, value: str) -> str:
    """Tell the printer when to switch itself off unused, value as the
    setting takes it, see Driver.switch_off(), under its lock as a status
    query takes it: empty once told, else why not. The demo printer is told
    nothing."""
    if is_simulation(device):
        return ''
    # Not long: the settings of the server wait meanwhile, and a printer that prints is not told
    with devices.device_lock(device, timeout=devices.STATUS_LOCK_TIMEOUT, query=True) as acquired:
        if not acquired:
            # Asked meanwhile, else printing
            return BRIEFLY_BUSY if devices.busy_state(device, {})['status_type'] == devices.ASKING_STATUS_TYPE else BUSY
        try:
            drivers.for_model(model).switch_off(device, model, None if value == 'never' else int(value))
        except (OSError, ValueError) as e:
            logger.warning('Not telling %s when to switch off: %s', device, e)
            return e.reason if isinstance(e, devices.Refused) else devices.not_sent(e, NOT_SWITCHED)
    return ''


def switch_off_messages() -> tuple[str, ...]:
    """Every text switch_off() gives, for the fixed messages of refusals.py,
    but the reports of a printer, which its driver lists in refusals."""
    return (*devices.not_sent_messages(NOT_SWITCHED), devices.OTHER_MODEL, SWITCH_OFF_NOT_TAKEN, SWITCH_OFF_UNSURE, SWITCHED_NOT_KEPT)


def cut_shortest(model: str, label_size: str, high_res: bool, cutter: bool) -> int:
    """Dots along the tape, at the resolution of label_size, of the shortest
    label of it a printer of the model cuts off alone, its cutter attached as
    cutter says, see Driver.shortest_cut(), 0 where it cuts any. A label cut
    with others, after the last label of a job, gets what the strip lacks
    while printing."""
    if model not in drivers.MODELS:
        return 0
    mm = drivers.for_model(model).shortest_cut(model, label_size, cutter)
    return round(mm / 25.4 * label_dpi(label_size, high_res)) if mm else 0


def _local_address(addresses: list[str]) -> str | None:
    """The first address of the local network, else one of the local link,
    of a printer without DHCP; never one of a cloud metadata service."""
    def ip(address):
        try:
            return ipaddress.ip_address(address)
        except ValueError:
            return None
    told = [(address, ip(address)) for address in addresses if ip(address)]
    local = [address for address, _ in told if reach.allowed(address, 'local')]
    on_link = [address for address, told_ip in told if told_ip.is_link_local and told_ip not in reach.METADATA]
    return (local + on_link + [None])[0]


def found_devices() -> set[str]:
    """The devices of the printers the search found last."""
    return {state.get('path') for state in _cached_printers}


def found_model(device: str) -> str | None:
    """The model of the printer the search found last at device, None for
    one it did not find or whose model it does not know."""
    model = next((state.get('model') for state in _cached_printers if state.get('path') == device), None)
    return model if model in drivers.MODELS else None


def _discovered_label_printers() -> list[tuple[str, str]]:
    """Label printers that announce themselves on the network, as (address,
    model), e.g. tcp://<address>[:<port>] or vc500w://<address>. Kept for
    DISCOVERY_INTERVAL, each one found also up to FOUND_KEPT after it was
    last found."""
    global _discovered
    if not NETWORK_DISCOVERY:
        return []
    if _discovered is not None and time.monotonic() - _discovered[0] < DISCOVERY_INTERVAL:
        return _discovered[1]
    printers = []
    for service in mdns.discover():
        # Anyone on the network may answer, the search is a local one
        address = _local_address(service.get('addresses') or [service['address']])
        if address is None:
            continue
        service = dict(service, address=address)
        found = next((found for driver in drivers.DRIVERS if (found := driver.announced(service))), None)
        if found and all(urlsplit(known).hostname != service['address'] for known, _ in printers):
            printers.append(found)
    now = time.monotonic()
    _found.update((found[0], (now, found)) for found in printers)
    for address, (seen, found) in list(_found.items()):
        if now - seen > FOUND_KEPT:
            # Another status request searching meanwhile may have dropped it
            _found.pop(address, None)
        elif all(urlsplit(known).hostname != urlsplit(address).hostname for known, _ in printers):
            printers.append(found)
    _discovered = (now, printers)
    return printers


def _search_bluetooth(classic: bool = False):
    global _bluetooth_searches, _bluetooth_unknown
    found, other = {}, {}
    try:
        nearby = bluetooth.discover(BLUETOOTH_SEARCH, classic=True) if classic else bluetooth.discover(BLUETOOTH_SEARCH)
    finally:
        devices.classic_search.clear()
    for device in nearby:
        printer = next((printer for driver in drivers.DRIVERS if (printer := driver.found_on_bluetooth(device))), None)
        if printer:
            found[printer[0]] = printer[1]
            if device['le']:
                bluetooth.note_random(device['address'], device.get('random', False))
        elif unclaimed := unknown.on_bluetooth(device):
            other[device['address']] = unclaimed
    with _bluetooth_lock:
        _bluetooth.update(found)
        # Listed at the next status query, see get_ptr_status()
        _bluetooth_searches += 1
        _bluetooth_unknown.update((address, (_bluetooth_searches, entry)) for address, entry in other.items())
        # Not one a driver claimed, also before under another name
        _bluetooth_unknown = {address: kept for address, kept in _bluetooth_unknown.items()
                              if _bluetooth_searches - kept[0] < UNKNOWN_KEPT and f'bt://{address}' not in _bluetooth}


def bluetooth_searching() -> bool:
    return _bluetooth_thread is not None and _bluetooth_thread.is_alive()


def _bluetooth_printers() -> tuple[list[tuple[str, str]], int]:
    """The printers found on Bluetooth as (address, model) and how many
    searches had ended, a search started where one is due, see
    BLUETOOTH_INTERVAL."""
    global _bluetooth_searched, _bluetooth_thread
    if not BLUETOOTH_DISCOVERY:
        return [], _bluetooth_searches
    with _bluetooth_lock:
        now = time.monotonic()
        looked = devices.looked > (_bluetooth_searched or 0.0)
        due = _bluetooth_searched is None or (looked and now - _bluetooth_searched >= BLUETOOTH_INTERVAL)
        if due and not bluetooth_searching():
            _bluetooth_searched = now
            classic = looked and drivers.classic_bluetooth()
            if classic:
                # Before the status queries of this request
                devices.classic_search.set()
            _bluetooth_thread = threading.Thread(target=_search_bluetooth, args=(classic,), daemon=True)
            _bluetooth_thread.start()
        return list(_bluetooth.items()), _bluetooth_searches


def _red_support(model: str) -> bool:
    return drivers.for_model(model).colors(model) == 'red'


_last_scan_ts = 0
# When the last detection began, on the clock of devices.retried: a look for
# printers made since is told by the next status query
_scan_began = 0.0
# How many searches on Bluetooth ended, and how many the last detection listed
_bluetooth_searches = 0
_searches_listed = 0
_detecting = threading.Lock()
_cached_printers = []
# What the search for printers could not do, e.g. look on USB without libusb
_cached_hints = []
# Label printers on USB it found that no driver prints on, see unknown.py
_cached_unknown = []


def _usblp_printers() -> tuple[dict[str, tuple], list[dict], list[str]]:
    """usblp's devices to ask, the label printers no driver prints on and hints
    for the rest. Brother's status request goes only to Brother printers of
    its raster commands: another printer may print it, a receipt printer cuts."""
    asked, other, hints = {}, [], []
    for dev in USB_PRINTER_DEVICES:
        if os.path.exists(dev):
            _sort_usb(f'file://{dev}', devices.usb_device_id(dev), asked, other, hints)
    return asked, other, hints


def _sort_usb(spec: str, device_id: str, asked: dict, other: list, hints: list):
    """Sorts a printer on usblp or PyUSB into those to ask, with their driver
    and model, Unknown where no driver knows it, the label printers no driver
    prints on and the hints for the rest. device_id: the one read already."""
    fields = devices.device_id_fields(device_id)
    ids = devices.usb_ids(spec)
    # Before a driver is looked for: an office printer gets no request of one
    if unknown.office(fields):
        logger.debug('Not asking %s, an office printer', spec)
        return
    # As any other printer the search finds: the model it names is no configured one
    driver, found = drivers.resolve(spec, 'Unknown', device_id=device_id)
    # On PyUSB only where its driver reaches it, a VC-500W only through usblp
    if spec.startswith('usb://') and not any(pattern.fullmatch(spec) for pattern in driver.device_patterns):
        return
    if found in drivers.MODELS:
        asked[spec] = driver, found
    elif any(ids in other_driver.usb_serial_ids for other_driver in drivers.DRIVERS):
        # Other devices have its IDs too, see Driver.usb_serial_ids: printed on only where configured
        logger.debug('Not asking %s, a serial port printed on only where configured', spec)
    elif unknown.asks_brother(device_id, ids):
        asked[spec] = driver, found
    elif unknown.label_printer(fields, ids):
        other.append(unknown.on_usb(device_id, ids))
    else:
        logger.debug('Not asking %s, a printer no driver here prints on', spec)
        hints.append(unknown.left_out(unknown.on_usb(device_id, ids)))


def _other_usb_devices(listed) -> list[dict]:
    """Devices of makers of label printers without a printer interface that
    no driver reaches, e.g. as a serial port."""
    return [unknown.on_usb('', ids) for ids in devices.found_usb_devices(listed, unknown.LABEL_MAKERS) if unknown.label_maker(ids)]


def unknown_printers(config: Config) -> list[dict]:
    """The label printers the search found last that no driver prints on,
    see unknown.py: on USB, then on Bluetooth, each kind once. None where
    printers are configured, which are not searched for."""
    if config.get('PRINTERS') or config['PRINTER_PRINTER'] != '?':
        return []
    with _bluetooth_lock:
        found = _cached_unknown + [found for _, found in _bluetooth_unknown.values()]
    return [each for i, each in enumerate(found) if each not in found[:i]]


# The configured printers are asked at the same time, the answer waits at most
# STATUS_QUERY_WAIT seconds for them. The .local name of a PT-E550W that was off
# took 10 s not to resolve, the label designer showed nothing meanwhile. A
# query still running is not started again; its printer is told as it was
# last, or as being asked. Its answer is told next time: a PUQU Q00 took 4 s
# and more to connect over Bluetooth, it was never told as ready otherwise.
STATUS_QUERY_WAIT = 4.0
# Seconds the label designer that follows a printer waits for its answer, as
# long as a status query may take: one paged meanwhile, e.g. switched off and
# asked again, is told as it was last until it answered
FOLLOW_WAIT = devices.STATUS_LOCK_TIMEOUT
_status_pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix='printer-status')
_status_queries = {}
_status_queries_lock = threading.Lock()
# The last answer of each printer, or why it did not answer, by device
_last_states = {}


def _told(device: str, model: str):
    """The driver and model of a printer, see drivers.resolve(). A printer
    shared over USB/IP that never told its device ID, e.g. as its import
    failed a moment ago, is imported first, so that it gets the commands of
    its own model."""
    if usbip.is_address(device) and not usbip.known_device_id(device):
        usbip.connect(device)
    return drivers.resolve(device, model)


def _query_configured(model: str, device: str) -> dict:
    driver, known = _told(device, model)
    return driver.status(device, known)


def _answered(query, model: str, device: str) -> dict:
    """The state query() gets, also when the printer does not answer. Run
    once per query, its future may be told several times."""
    try:
        return query()
    except devices.GaveWay:
        # Asked again at the next status query
        return devices.asking_state(device, model)
    except Exception as e:
        devices.log_unanswered(device, e)
        return devices.failed_printer_state(device, e, model)


def _asked(device: str, model: str, query) -> concurrent.futures.Future:
    """The status query of a device still running, else query() started
    anew. Called holding _status_queries_lock."""
    future = _status_queries.get(device)
    if future is not None and future.done():
        # It answered after the last status was told
        _keep(device, future.result())
        future = None
    if future is None:
        future = _status_pool.submit(_answered, query, model, device)
        _status_queries[device] = future
    return future


def _state_of(future, model: str, device: str) -> dict:
    """The answer of a status query that ended, else the last state of its
    printer or that it is being asked; its last answer also where the query
    told it as being asked, see devices.busy_state()."""
    last = _last_states.get(device)
    answered = last is not None and last.get('status_type') not in (devices.FAILED_STATUS_TYPE, *devices.HELD_STATUS_TYPES)
    if future.done():
        state = _keep(device, future.result())
        if state.get('status_type') != devices.ASKING_STATUS_TYPE or not answered:
            return state
    if last is not None:
        return dict(last)
    return devices.asking_state(device, model)


def _keep(device: str, state: dict) -> dict:
    """state, kept as the last one of the printer where it answered, not
    while another status query asked it."""
    if state.get('status_type') != devices.ASKING_STATUS_TYPE:
        _last_states[device] = state
    return state


def _configured_states(printers) -> list[dict]:
    """The status of each configured (model, device), in their order."""
    with _status_queries_lock:
        futures = [None if device == 'simulation' else _asked(device, model, functools.partial(_query_configured, model, device))
                   for model, device in printers]
    concurrent.futures.wait([f for f in futures if f], timeout=STATUS_QUERY_WAIT)
    return [None if future is None else _state_of(future, model, device) for (model, device), future in zip(printers, futures)]


def _added_states(added) -> list[dict]:
    """The status of each printer added in the Settings, (model, device,
    name), as of a configured one."""
    states = _configured_states([(model, device) for model, device, _ in added])
    return [dict(state, path=device, model=model, name=name, added=True, red_support=_red_support(model))
            for (model, device, name), state in zip(added, states)]


def status_of_printer(config: Config, path: str, added=()) -> dict | None:
    """The status of one printer the label designer lists, asked again, e.g.
    one on USB it follows closely; None for a printer it does not list.
    added as for get_ptr_status()."""
    if config.get('PRINTERS'):
        listed = {device: (model, name) for model, device, name in configured_printers(config)}
    elif config['PRINTER_PRINTER'] == '?':
        listed = {p['path']: (p.get('model', 'Unknown'), '') for p in _cached_printers}
    else:
        listed = {config['PRINTER_PRINTER']: (drivers.canonical(config['PRINTER_MODEL']), '')}
    listed.update({device: (model, name) for model, device, name in added})
    # The path as listed goes on to the driver and into the answer, not the one asked for
    path = next((device for device in listed if device == path), None)
    if path is None or is_simulation(path):
        return None
    model, name = listed[path]
    try:
        driver, known = drivers.resolve(path, model, assumed=isinstance(model, Default))
    except Exception as e:
        devices.log_unanswered(path, e)
        state = devices.failed_printer_state(path, e, model)
    else:
        # Asked once at a time, as by the list of printers
        with _status_queries_lock:
            future = _asked(path, model, lambda: driver.followed_status(path, known))
        concurrent.futures.wait([future], timeout=FOLLOW_WAIT)
        state = dict(_state_of(future, model, path))
    state.setdefault('path', path)
    if name:
        state['name'] = name
    if any(device == path for _, device, _ in added):
        state.update(model=model, added=True, red_support=_red_support(model))
    state.setdefault('red_support', _red_support(state.get('model', model)))
    return state


def device_state(device: str, model: str) -> dict:
    """The status of one printer by its device and its model as
    drivers.resolve() finds it, from its last answer where it does not
    answer."""
    driver = drivers.for_model(model)
    try:
        if usbip.is_address(device):
            driver, model = _told(device, model)
        state = driver.status(device, model)
    except driver.errors as e:
        devices.log_unanswered(device, e)
        state = devices.failed_printer_state(device, e, model)
    state.setdefault('path', device)
    state.setdefault('red_support', _red_support(state.get('model', model)))
    return state


# The status get_ptr_status() told last
_last_told = None


def get_ptr_status(config: Config, added=()):
    """The status of the printers: the configured or detected ones, then the
    ones added in the Settings, added as (model, device, name)."""
    global _last_told
    status = _ptr_status(config, added)
    # Kept as told: the routes add to the status they answer with
    _last_told = copy.deepcopy(status)
    return status


def last_ptr_status() -> dict | None:
    """The status get_ptr_status() told last, None before it told one."""
    return copy.deepcopy(_last_told)


def _ptr_status(config: Config, added=()):
    # Simple in-memory cache for detected printers
    global _last_scan_ts, _scan_began, _searches_listed, _cached_printers, _cached_hints, _cached_unknown

    device_specifier = config['PRINTER_PRINTER']
    default_model = drivers.canonical(config['PRINTER_MODEL'])

    SIMULATOR_PRINTER = dict(network_status('simulation', default_model, _red_support(default_model)),
                             name=DEMO_NAME, phase_type='Simulator', status_type='Simulator')
    status = dict(network_status(device_specifier, 'Unknown'), phase_type='Unknown', status_type='Unknown')
    try:
        if config.get('PRINTERS'):
            # The configured printers, no detection. Each keeps its configured
            # model, a failed query must not move it to another printer. The
            # simulator is listed only when configured, e.g. QL-700=simulation.
            printers = []
            listed = configured_printers(config)
            for (model, device, name), state in zip(listed, _configured_states([(m, d) for m, d, _ in listed])):
                if device == 'simulation':
                    # Configured several times, it is one demo printer
                    if any(p['path'] == device for p in printers):
                        continue
                    name = name or DEMO_NAME
                state = state or SIMULATOR_PRINTER.copy()
                state.update({'path': device, 'model': model, 'name': name})
                state['red_support'] = _red_support(model)
                printers.append(state)
            printers += _added_states(added)
            return {
                **status,
                **printers[0],
                'printers': printers,
                'selected': printers[0]['path'],
            }
        # If device_specifier is the default '?', try to auto-detect multiple printers
        if device_specifier == '?':
            # One detection at a time: a status query that waited for one takes its
            # printers, or detects again where a look for printers came after it began
            seen = _scan_began
            with _detecting:
                on_bluetooth, searches = _bluetooth_printers()
                now = time.time()
                # Refresh cache every 10 seconds, after a look for printers and a search on Bluetooth
                if (_scan_began == seen and now - _last_scan_ts > 10) or devices.retried > _scan_began or searches > _searches_listed:
                    began = time.monotonic()
                    logger.debug('Auto-detecting printers: scanning local USB and network')
                    found_list = []
                    # usblp's devices on Linux, then the printers PyUSB finds
                    # that usblp does not hold, e.g. all on macOS, those of a
                    # maker without a driver here told as unknown, see unknown.py
                    specs, other, hints = _usblp_printers()
                    try:
                        # Once for the printers and the other devices
                        listed = devices.usb_listing()
                    except NoLibusb as e:
                        # Told once below the printers, which are still listed
                        logger.debug('No printers through PyUSB', exc_info=True)
                        listed = NO_DEVICES
                        hints.append(devices.unanswered_reason(e))
                    found_usb, shared = devices.found_usb_printers(listed)
                    hints += [devices.shared_over_usbip(bus_id) for bus_id in shared]
                    for spec, device_id in found_usb:
                        _sort_usb(spec, device_id, specs, other, hints)
                    other += _other_usb_devices(listed)
                    # The same kind of printer twice is told once
                    hints = list(dict.fromkeys(hints))
                    for spec, resolved in specs.items():
                        try:
                            # The configured model need not be the model of this
                            # printer. If it is busy before it ever answered, its
                            # model is unknown.
                            driver, model = resolved
                            printer_state = driver.status(spec, model)
                            printer_state.setdefault('path', spec)
                            found_list.append(printer_state)
                            logger.debug('Found compatible printer at %s -> %s', spec, printer_state.get('model'))
                        except Exception as e:
                            # A device file left without a printer, e.g. in a
                            # container that copied /dev when it started
                            if getattr(e, 'errno', None) in devices.NOT_THERE:
                                logger.debug('No printer at %s: %s', spec, e)
                                continue
                            # Keep the printer in the list with the error, otherwise
                            # the label designer switches to another printer (often
                            # the simulator) without telling why
                            devices.log_unanswered(spec, e)
                            logger.debug('Status query of %s failed', spec, exc_info=True)
                            found_list.append(devices.failed_printer_state(spec, e))

                    # Network printers that announce themselves, and ones in the
                    # ARP table with a known MAC address prefix, e.g. where
                    # multicast does not reach. The latter are dropped if their
                    # IPP model is no label printer.
                    candidates = [(spec, model, False, drivers.resolve(spec, model)[0]) for spec, model in _discovered_label_printers() + on_bluetooth]
                    for ip, macs in devices.hardware_addresses().items():
                        known = any(urlsplit(spec).hostname == ip for spec, _, _, _ in candidates)
                        driver = next((driver for driver in drivers.DRIVERS if any(
                            mac.startswith(prefix) for mac in macs for prefix in driver.mac_address_prefixes)), None)
                        if not known and driver:
                            candidates.append((driver.network_device(ip), default_model, True, driver))
                    for spec, model, unconfirmed, driver in candidates:
                        try:
                            printer = driver.status(spec, model, unconfirmed)
                        except driver.errors as e:
                            devices.log_unanswered(spec, e)
                            printer = devices.failed_printer_state(spec, e, model)
                        if printer is not None:
                            # A Brother printer on Bluetooth answers as on USB, without its address
                            printer.setdefault('path', spec)
                            found_list.append(printer)
                            logger.debug('Found network printer at %s -> %s', spec, printer.get('model'))

                    _cached_printers = found_list
                    _cached_hints = hints
                    _cached_unknown = other
                    _scan_began, _searches_listed = began, searches
                    # A printer busy with a job or being asked is scanned again
                    # with the next query instead of being shown so for 10 s
                    busy = any(p.get('status_type') in devices.HELD_STATUS_TYPES for p in found_list)
                    _last_scan_ts = 0 if busy else now
            # Prepare response: include list of printers and a top-level status for the first one (compatibility)
            # Ensure simulator printer is always present
            sim = SIMULATOR_PRINTER.copy()
            # An added printer the search finds too is listed as added
            extra = _added_states(added)
            taken = {devices.lock_key(p['path']) for p in extra}
            printers = [p for p in _cached_printers if devices.lock_key(p.get('path') or '') not in taken] + extra
            # append simulator if not present
            if not any(p.get('path') == 'simulation' for p in printers):
                printers.append(sim)
            if printers:
                # The default is the first printer that answered, else the
                # first listed: never the simulator while a printer is listed
                first = next((p for p in printers if not p.get('errors') and p.get('status_type') != devices.ASKING_STATUS_TYPE
                              and p.get('path') != 'simulation'), printers[0])
                for key, value in first.items():
                    status[key] = value
                return {
                    'printers': printers,
                    'selected': status.get('path'),
                    'hints': list(_cached_hints),
                    # The label designer asks again once it has ended
                    'searching': bluetooth_searching(),
                    **status
                }
            else:
                status['status_type'] = 'Offline'
                status['errors'].append('No compatible printer detected')
                return {
                    'printers': [sim],
                    'selected': None,
                    'hints': list(_cached_hints),
                    'searching': bluetooth_searching(),
                    **status
                }
        if device_specifier == 'simulation':
            status.update(SIMULATOR_PRINTER)
            status['printers'] = [SIMULATOR_PRINTER.copy(), *_added_states(added)]
            status['selected'] = device_specifier
            return status
        # The label designer offers only the printers of the list
        try:
            model = drivers.resolve(device_specifier, default_model, isinstance(default_model, Default))[1]
        except (devices.OtherPrinterOnly, ipp.NotOnIpp) as e:
            printer = devices.failed_printer_state(device_specifier, e, default_model)
        else:
            printer = device_state(device_specifier, model)
        status.update(printer)
        status['printers'] = [printer, *_added_states(added), SIMULATOR_PRINTER.copy()]
        status['selected'] = device_specifier
        return status
    except Exception as e:
        logger.exception("Printer status error: %s", e)
        status['errors'] = ['The status of the printer could not be read, the log of the server names the reason']
        return status
