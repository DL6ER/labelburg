"""Access to printer devices, whatever protocol they speak: one job or status
query at a time per device, the last status of each and why a printer did
not answer."""

import contextlib
import errno
import hashlib
import ipaddress
import logging
import os
import re
import stat
import struct
import tempfile
import threading
import time
from typing import NamedTuple

from werkzeug.security import safe_join

from .. import ipp
from . import reach, usbip
from .backends import NoLibusb, NotPaired

try:
    import fcntl
except ImportError:  # Not available on Windows
    fcntl = None

logger = logging.getLogger(__name__)

# Base directory for the lock files serializing access to the printer devices
LOCK_DIR = tempfile.gettempdir()

# Seconds a print job waits for another job or a status query to release the
# printer before it gives up
DEVICE_LOCK_TIMEOUT = 10

# Seconds a status query waits for the printer, a bit longer than one may
# take. Still locked after that, a job prints, unless another status query of
# this server asks it, see busy_state().
STATUS_LOCK_TIMEOUT = 2.5
# Seconds between tries to lock a printer
LOCK_POLL = 0.05
BUSY_STATUS_TYPE = 'Printing'
# Why a job does not go to a printer another job holds
JOB_BUSY = 'Printer is busy with another print job, please try again'
# A printer another status query asks, see busy_state()
ASKING_STATUS_TYPE = 'Asking the printer'
# Those of a printer told without asking it
HELD_STATUS_TYPES = (BUSY_STATUS_TYPE, ASKING_STATUS_TYPE)
# A network printer that is stopped without telling why, e.g. a QL-810W
# briefly at the end of every job
STOPPED_STATUS_TYPE = 'Stopped'
# A printer that did not answer the status query, see failed_printer_state()
FAILED_STATUS_TYPE = 'Error'

# A printer on the network at the port of raw printing, by its name or IPv4
# address, or its IPv6 address in brackets, as the drivers take it
TCP_PATTERNS = (re.compile(r'tcp://[A-Za-z0-9.-]+(:9100)?'), re.compile(r'tcp://\[[0-9A-Fa-f:.]+\](:9100)?'))
# The hints a printer shows, one at most, see hint()
WEAK_WIFI = 'The Wi-Fi connection seems weak, try moving the printer closer to the Wi-Fi router.'
ROLL_EMPTY = 'The roll is empty, put in a new one.'
ROLL_LOW = 'The roll is almost empty, have a new one ready.'
BATTERY_LOW = 'The battery is low, charge the printer.'

# The last status of each printer, by lock key
status_cache = {}


class GaveWay(OSError):
    """A printer the label designer follows gave way to another use of
    Bluetooth, see giving_way()."""


# Who waits for a turn and for each printer, by lock key, see wanted()
_waiting: dict[str, int] = {}
_waits = threading.Lock()
TURN = 'bluetooth'


@contextlib.contextmanager
def _waiting_for(key: str):
    with _waits:
        _waiting[key] = _waiting.get(key, 0) + 1
    try:
        yield
    finally:
        with _waits:
            _waiting[key] -= 1


class _Turn:
    """A lock that tells whether anyone waits for it, see wanted()."""

    def __init__(self):
        self._lock = threading.Lock()

    def __enter__(self):
        with _waiting_for(TURN):
            self._lock.acquire()

    def __exit__(self, *exc):
        self._lock.release()

    @contextlib.contextmanager
    def if_free(self):
        """The turn where no other connection is set up, else GaveWay."""
        if not self._lock.acquire(blocking=False):
            raise GaveWay(errno.EBUSY, 'another connection is set up')
        try:
            yield
        finally:
            self._lock.release()


# Bluetooth connections are set up one at a time. The radio pages one device
# after another, a PUQU Q00 and a P1L that were off took 5 s each before a
# Niimbot D110_M was paged, which then gave up after its 10 s. Each now waits
# for its turn, its time to connect counts from it.
bluetooth_turn = _Turn()
# Set while the label designer searches classic Bluetooth: Linux cancels the
# inquiry before it connects to a device, see Driver.bluetooth_status()
classic_search = threading.Event()

# A printer on Bluetooth that did not answer is not looked for again by the
# status queries, only when printing on it, when asked to look for printers
# (look_again) and every ASK_AGAIN seconds by the label designer that follows
# it, see giving_way(). Looking for two PUQU Q00 that had switched themselves
# off kept the radio of a Raspberry Pi 3B busy at every status query, and its
# Wi-Fi, which shares it, slowed down to seconds. Why, and when it was last
# asked, by lock key.
_unanswered: dict[str, tuple[Exception, float]] = {}
# Those of _unanswered when the label designer looked for printers, until
# they answer: a second look during the search of the first leaves them alone
_looked_for: dict[str, tuple[Exception, float]] = {}
ASK_AGAIN = 10
# When the label designer last looked for printers, when someone asked it to,
# when it loaded, and when any look asked those that did not answer again
looked = 0.0
asked_to_look = 0.0
loaded = 0.0
retried = 0.0
# Seconds after a look in which loading the label designer or opening its list
# of printers does not look again
LOOK_AUTO = 60
# Seconds after which a printer that saves energy, which beeps at each
# connection, is asked again as the label designer loads
LOADED_AGE = 3600


class Look(NamedTuple):
    """What a look for printers does: look on Bluetooth, ask printers that save
    energy again ('all', 'old' over LOADED_AGE, ''), wait for printers to give
    way, and not within LOOK_AUTO after a look ('searched', 'any', '')."""
    searches: bool
    saving: str
    waits: bool
    after: str


# By look= of a status request: asked for, as the label designer loads, as its
# list of printers opens
LOOKS = {'1': Look(True, 'all', True, ''), 'load': Look(True, 'old', True, 'searched'), 'auto': Look(False, '', False, 'any')}
# When printers were forgotten, by lock key, and who else keeps what they
# told by lock key, see forget()
_forgotten: dict[str, float] = {}
forgetting: list = []
# The printers, by lock key, whose drivers close the connection soon after each
# print and status query instead of keeping it, as their settings say
saving_energy: frozenset = frozenset()


def saves_energy(device: str) -> bool:
    return lock_key(device) in saving_energy


def hint(state: dict) -> str:
    """The one hint of a printer by its state, the first that applies: a
    weak Wi-Fi, its roll empty, its battery low, its roll almost empty; of
    one that did not answer only a weak Wi-Fi. Empty for none."""
    if state.get('weak_connection'):
        return WEAK_WIFI
    if state.get('status_type') == FAILED_STATUS_TYPE:
        return ''
    if state.get('labels_on_roll') and state.get('labels_left') == 0:
        return ROLL_EMPTY
    if state.get('battery_low'):
        return BATTERY_LOW
    return ROLL_LOW if state.get('roll_low') else ''


def roll_left(state: dict) -> str:
    """What is left on the roll of a printer as the label designer shows it,
    e.g., 77 of 230 labels left; empty where not known, of one that did not
    answer, and of an empty roll that its hint tells."""
    left, on_roll = state.get('labels_left'), state.get('labels_on_roll')
    if not on_roll or state.get('status_type') == FAILED_STATUS_TYPE:
        return ''
    if left:
        return f'{left} of {on_roll} labels left'
    return '' if hint(state) == ROLL_EMPTY else 'No labels left'


def status_type(errors: list) -> str:
    """The status type of a printer that answered, with errors or without."""
    return 'Error occurred' if errors else 'Reply to status request'


def set_state(status: dict, printing: bool, stopped: bool):
    """The status and phase type of a network printer by its errors, whether
    it prints and whether it is stopped otherwise."""
    if status['errors']:
        status['status_type'] = 'Error occurred'
    elif printing:
        status['status_type'] = BUSY_STATUS_TYPE
    else:
        status['status_type'] = STOPPED_STATUS_TYPE if stopped else 'Reply to status request'
    status['phase_type'] = 'Printing state' if printing else 'Waiting to receive'


def busy_state(device_specifier: str, base: dict) -> dict:
    """Status of a printer a job holds: its last status, else base, in the
    state of the job, without errors from before; as being asked where this
    thread gave up waiting for it as a status query held it, see _locked()."""
    key = lock_key(device_specifier)
    if _refused_by_query(key):
        return asking_state(device_specifier, base.get('model', 'Unknown'), base)
    state = dict(status_cache.get(key, base))
    state.update({'errors': [], 'status_type': BUSY_STATUS_TYPE, 'phase_type': 'Printing state'})
    return state


def asking_state(device_specifier: str, model: str, base: dict | None = None) -> dict:
    """Status of a printer being asked: as it was last over what base tells
    without asking it, see last_known(), but without errors or a job."""
    state = {**(base or {}), **status_cache.get(lock_key(device_specifier), {})}
    state.pop('job', None)
    state.update((name, value) for name, value in last_known(device_specifier, model).items() if value is not None or name not in state)
    state.update(errors=[], status_type=ASKING_STATUS_TYPE, phase_type='Unknown')
    return state


def unanswered_before(device_specifier: str) -> Exception | None:
    """Why the printer did not answer last time, if it did not."""
    return _unanswered.get(lock_key(device_specifier), (None, 0.0))[0]


def unanswered_when_looked(device_specifier: str) -> Exception | None:
    """Why the printer did not answer before the label designer last looked
    for printers, told while classic Bluetooth is searched, which paging it
    would end."""
    return _looked_for.get(lock_key(device_specifier), (None, 0.0))[0]


def ask_again_now(device_specifier: str) -> bool:
    """Whether a printer that did not answer was last asked ASK_AGAIN
    seconds ago or longer; then it is not again for that long."""
    key = lock_key(device_specifier)
    with _waits:
        error, asked = _unanswered.get(key, (None, 0.0))
        if error is None or time.monotonic() - asked < ASK_AGAIN:
            return False
        _unanswered[key] = (error, time.monotonic())
        return True


_asking = threading.local()
# How many printers the label designer that follows them asks now, see
# look_again()
_asked_again = 0
_asked_again_done = threading.Condition()
# Seconds a look for printers waits for them to give way
GIVING_WAY = 1


@contextlib.contextmanager
def giving_way(device_specifier: str):
    """A printer asked by the label designer that follows it: a connection
    to it set up meanwhile gives way, see wanted()."""
    global _asked_again
    _asking.key, _asking.since = lock_key(device_specifier), time.monotonic()
    with _asked_again_done:
        _asked_again += 1
    try:
        yield
    finally:
        _asking.key = None
        with _asked_again_done:
            _asked_again -= 1
            _asked_again_done.notify_all()


def gives_way() -> bool:
    return getattr(_asking, 'key', None) is not None


def wanted() -> bool:
    """Whether the connection set up giving way stops: another connection
    waits for its turn, a job or query for the printer, or the label
    designer looks for printers."""
    return bool(_waiting.get(TURN) or _waiting.get(_asking.key) or looked > _asking.since)


# Errors of a printer that was not found, e.g. switched off. Only those are
# noted, and DROPPED of a followed one: a status query that took too long
# once made a Q00 that was on look off until "Look for printers".
NOT_FOUND = (errno.EHOSTDOWN, errno.EHOSTUNREACH)
# Errors of a connection that dropped, e.g. as the printer was switched off
DROPPED = (errno.ENOTCONN, errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE)


def note_answer(device_specifier: str, error: Exception | None = None, followed: bool = False,
                started: float | None = None):
    """Note that the printer answered, or that it was not found or is not
    paired, which it is not until someone pairs it. A followed one whose
    connection dropped is noted as well, to be asked again at once the first
    time, see ask_again_now(). started: when the query that failed began."""
    key = lock_key(device_specifier)
    code = getattr(error, 'errno', None)
    # Not while a look moves them, see look_again()
    with _waits:
        # Looked for or forgotten since it was asked, it is asked anew
        if error is not None and started is not None and started < max(retried, _forgotten.get(key, 0.0)):
            return
        # One that saves energy is asked again on a look and a print anyway
        if code in NOT_FOUND or isinstance(error, (NotPaired, Refused)) or (followed and code in DROPPED) \
                or error is not None and key in saving_energy:
            asked = time.monotonic()
            if code in DROPPED and key not in _unanswered:
                asked -= ASK_AGAIN
            _unanswered[key] = (error, asked)
        else:
            _unanswered.pop(key, None)
            if error is None:
                _looked_for.pop(key, None)
            elif key in _looked_for:
                # Told while classic Bluetooth is searched
                _looked_for[key] = (error, time.monotonic())


def forget(device_specifier: str):
    """Forget what a printer told, e.g. one removed from the settings."""
    key = lock_key(device_specifier)
    with _waits:
        _forgotten[key] = time.monotonic()
        for told in (_unanswered, _looked_for, _unreached, status_cache):
            told.pop(key, None)
    for forget_in in forgetting:
        forget_in(key)


def forgotten_since(key: str, started: float) -> bool:
    """Whether forget() forgot the printer of lock key key since started."""
    return started < _forgotten.get(key, 0.0)


def keep(key: str, started: float, kept: dict, value, at=None):
    """kept[at] = value, at key where None, told by the printer of lock key
    key in a query that began at started, unless forget() forgot it since."""
    with _waits:
        if not forgotten_since(key, started):
            kept[key if at is None else at] = value


def hardware_addresses() -> dict[str, set[str]]:
    """The hardware addresses of each IPv4 address on the local network that
    the ARP table has complete entries of (flag 0x2), one per interface,
    without those the kernel sends through a gateway and never asks again."""
    found = {}
    try:
        with open(ARP_TABLE) as table:
            rows = [line.split() for line in table.readlines()[1:]]
    except OSError as e:
        logger.debug('No ARP table: %s', e)
        return found
    routes = _routes()
    for row in rows:
        try:
            complete = len(row) >= 4 and int(row[2], 16) & 0x2
        except ValueError:
            continue
        if complete and not _through_gateway(row[0], row[5] if len(row) > 5 else None, routes):
            found.setdefault(row[0], set()).add(row[3].lower())
    return found


def _routes() -> list[tuple[ipaddress.IPv4Network, bool, str, int]]:
    """The IPv4 routes of the main table: network, whether through a gateway,
    interface and metric; none where there is no routing table to read."""
    try:
        with open(ROUTE_TABLE) as table:
            rows = [line.split() for line in table.readlines()[1:]]
    except OSError as e:
        logger.debug('No routing table: %s', e)
        return []
    routes = []
    for row in rows:
        try:
            # In the byte order of the host
            destination = struct.pack('=I', int(row[1], 16))
            network = ipaddress.IPv4Network((destination, int(row[7], 16).bit_count()), strict=False)
            routes.append((network, bool(int(row[3], 16) & RTF_GATEWAY), row[0], int(row[6])))
        except (IndexError, ValueError, struct.error):
            continue
    return routes


def _through_gateway(address: str, interface: str | None, routes: list) -> bool:
    """Whether the kernel sends to address through a gateway on interface, by
    the most specific route of the lowest metric of the main table."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    matching = [route for route in routes if ip in route[0]]
    if not matching:
        return False
    _, gateway, device, _ = min(matching, key=lambda route: (-route[0].prefixlen, route[3]))
    return gateway and device == interface


def look_again(mode: str = '1') -> bool:
    """Ask the printers that did not answer again at the next status query,
    and the others as LOOKS[mode] says; False where it was not made."""
    global looked, asked_to_look, loaded, retried
    if mode not in LOOKS:
        raise ValueError(f'No such look for printers: {mode!r}')
    look = LOOKS[mode]
    with _waits:
        now = time.monotonic()
        last = {'searched': looked, 'any': retried}.get(look.after, 0.0)
        if last and now - last < LOOK_AUTO:
            return False
        retried = now
        if look.searches:
            looked = now
        if look.saving == 'all':
            asked_to_look = now
        elif look.saving == 'old':
            loaded = now
        _looked_for.update(_unanswered)
        _unanswered.clear()
    # A search does not start while a printer is paged
    if look.waits:
        with _asked_again_done:
            _asked_again_done.wait_for(lambda: not _asked_again, timeout=GIVING_WAY)
    return True


def lock_key(device_specifier: str) -> str:
    """The same key for every spelling of a device that requests may use.
    A printer addressed both as usb://<vendor>:<product> and as
    /dev/usb/lp<N> cannot be recognized as the same device without asking
    it, so it should be addressed in one way only. A host without port is
    one on port 9100, also an IPv6 address in brackets. A Bluetooth printer
    is one device whatever RFCOMM channel names it, and drivers differ in the
    channel they take when none is named, so its key is its MAC address only.
    A printer shared over USB/IP is one on port 3240, one on IPP is one
    at its printer URI over IPP."""
    key = device_specifier.strip()
    if key.startswith('file://'):
        key = key[len('file://'):]
    elif usbip.is_address(key) and usbip.ADDRESS.fullmatch(key):
        key = usbip.key(key)
    elif key.lower().startswith('bt://'):
        key = 'bt://' + key.lower().split('/')[2]
    elif ipp.is_address(key):
        # ipp://, ipps:// and cups:// may name the same printer
        try:
            key = ipp.printer_at(key)._replace(tls=False).uri.lower()
        except ValueError:
            key = key.lower()
    elif '://' in key:
        key = key.lower()
        address = key.split('://', 1)[1]
        if ':' not in (address.rpartition(']')[2] if address.startswith('[') else address):
            key += ':9100'
    return key


def tcp_address(device_specifier: str, port: int) -> tuple[str, int]:
    """Host and port of tcp://<host>[:<port>], an IPv6 address in brackets,
    port where it names none."""
    rest = device_specifier[len('tcp://'):]
    if rest.startswith('['):
        host, _, named = rest[1:].partition(']')
        named = named.removeprefix(':')
    else:
        host, _, named = rest.partition(':')
    return host, int(named or port)


# The IEEE 1284 device ID of a printer on USB, which usblp read when it was
# plugged in
USB_DEVICE_ID = '/sys/class/usbmisc/{name}/device/ieee1284_id'
# Its vendor and product ID, of the USB device its interface belongs to
USB_DESCRIPTOR = '/sys/class/usbmisc/{name}/device/../{field}'
# The hardware address of each IPv4 address on the local network, see hardware_addresses()
ARP_TABLE = '/proc/net/arp'
# The IPv4 routes of the main table and their flag of a route through a gateway
ROUTE_TABLE = '/proc/net/route'
RTF_GATEWAY = 0x2


# The device IDs of printers on usb://, which do not change, asked once
_usb_device_ids: dict[str, str] = {}
# The bus ID of the first device of each address several devices answered
# to in the last search, see found_usb_printers()
_usb_firsts: dict[str, str] = {}


def _usb_key(device_specifier: str) -> str:
    """One key per printer on usb://, however it is spelled: hex digits in
    either case, the serial number with or without leading zeros."""
    vendor_product, _, serial = device_specifier.removeprefix('usb://').partition('/')
    return f"{vendor_product.lower()}/{serial.lstrip('0')}"


# Until when a printer whose status query failed is not asked for its tape
# again, by lock key, for as long as a USB/IP printer that was not reached
_unreached: dict[str, float] = {}


def note_unreached(device_specifier: str):
    """Note that the status query of a printer failed, see unreachable()."""
    _unreached[lock_key(device_specifier)] = time.monotonic() + usbip.UNREACHABLE_FOR


def unreachable(device_specifier: str) -> bool:
    """Whether a printer could not be reached a moment ago: its status query
    failed, see note_unreached(), or a USB/IP printer was not reached, see
    usbip.unreachable()."""
    if time.monotonic() < _unreached.get(lock_key(device_specifier), 0):
        return True
    return usbip.is_address(device_specifier) and usbip.unreachable(device_specifier)


def usb_device_id(device_specifier: str, connect: bool = True) -> str:
    """The IEEE 1284 device ID of a printer on USB, /dev/usb/lp<N>, usb://...
    or usbip://..., e.g. MFG:EPSON;CMD:ESC/POS;MDL:TM-T20II;..., empty for
    other printers or when it does not tell. Without connect, of a printer
    shared over USB/IP the one it told last, it is not imported for it."""
    if usbip.is_address(device_specifier):
        return usbip.device_id(device_specifier) if connect else usbip.known_device_id(device_specifier)
    if device_specifier.startswith('usb://'):
        key = _usb_key(device_specifier)
        if key not in _usb_device_ids:
            from . import backends
            told = backends.device_id(device_specifier)
            # Asked again where it did not tell, but not a printer a driver
            # reaches on HID: it has no printer interface to ask, and every
            # driver asks for its model
            if not told and (told is None or not backends.hid_listed(usb_ids(device_specifier))):
                return ''
            _usb_device_ids[key] = told
        return _usb_device_ids[key]
    name = _usblp_name(device_specifier)
    if name is None:
        return ''
    try:
        with open(USB_DEVICE_ID.format(name=name)) as file:
            return file.read()
    except OSError:
        return ''


def _usblp_name(device_specifier: str) -> str | None:
    """The name usblp gives the device, lp<N>, None for other devices."""
    path = os.path.normpath(device_specifier.removeprefix('file://'))
    return os.path.basename(path) if path.startswith('/dev/usb/lp') else None


def usb_ids(device_specifier: str) -> tuple[int, int] | None:
    """Vendor and product ID of a printer on USB, /dev/usb/lp<N> as Linux
    read them when it was plugged in, or usb://<vendor>:<product>[/<serial>];
    None for other printers or where they are unknown."""
    try:
        if device_specifier.startswith('usb://'):
            vendor, _, product = device_specifier.removeprefix('usb://').partition('/')[0].partition(':')
            return int(vendor, 16), int(product, 16)
        name = _usblp_name(device_specifier)
        if name is None:
            return None
        told = []
        for field in ('idVendor', 'idProduct'):
            with open(USB_DESCRIPTOR.format(name=name, field=field)) as file:
                told.append(int(file.read().strip(), 16))
        return told[0], told[1]
    except (OSError, ValueError):
        return None


def known_device_id(device_specifier: str) -> str:
    """The device ID usb_device_id() tells without asking the printer: the
    one usblp read, else the one a printer on usb:// or usbip:// told
    before, empty if none."""
    if usbip.is_address(device_specifier):
        return usbip.known_device_id(device_specifier)
    if device_specifier.startswith('usb://'):
        return _usb_device_ids.get(_usb_key(device_specifier), '')
    return usb_device_id(device_specifier)


def device_id_fields(device_id: str) -> dict:
    """The fields of an IEEE 1284 device ID by their short names, MFG, CMD,
    MDL, also when it spells them out (MANUFACTURER, COMMAND SET, MODEL)."""
    long_names = {'MANUFACTURER': 'MFG', 'COMMAND SET': 'CMD', 'MODEL': 'MDL'}
    fields = {}
    for field in device_id.split(';'):
        name, colon, value = field.partition(':')
        if colon:
            name = name.strip().upper()
            fields[long_names.get(name, name)] = value.strip()
    return fields


# Makers some printers name that name none
NO_MAKER = ('printer', 'generic', 'unknown')
# A resolution in the model, e.g. ZD611-300dpi or ZD611_300dpi, not digits
# of the model before it
_RESOLUTION = re.compile(r'[-_\s]*(?<![A-Za-z0-9])\d+\s*dpi(?![A-Za-z0-9])', re.IGNORECASE)
# Words of a model that tell one printer from another: a serial number after
# SN or S/N, a MAC address, also without separators, or an IPv4 address
_ONE_PRINTER = re.compile(r'S/?N[-:#]?(?=\w*\d)\w+|([0-9A-F]{2}[:-]){5}[0-9A-F]{2}|[0-9A-F]{12}|\d{1,3}(\.\d{1,3}){3}',
                          re.IGNORECASE)
# As many digits in a word make a serial number rather than a model
SERIAL_DIGITS = 6
DEVICE_NAME_LENGTH = 40


def device_name(device_id: str, vendor: str = '', serial: str = '') -> str:
    """Maker and model as a device ID names them, e.g. Xprinter XP-58IIH, the
    maker as vendor spells it where it starts so (Epson for EPSON), without
    a resolution or the command set in the model, nor what tells one printer
    from another, e.g. its serial number, that of the device ID or serial.
    Empty where it names no model or the name is longer than
    DEVICE_NAME_LENGTH."""
    fields = device_id_fields(device_id)
    plain = {name: ' '.join(''.join(c for c in fields.get(name, '') if c.isprintable()).split())
             for name in ('MFG', 'MDL', 'CMD')}
    commands = {command.strip().upper() for command in plain['CMD'].split(',')}
    serials = {told.casefold().lstrip('0') for told in (fields.get('SN'), fields.get('SERN'), serial) if told} - {''}

    def of_the_model(word: str) -> bool:
        bare = word.strip('()[],')
        return not (word.upper() in commands or bare.casefold().lstrip('0') in serials or _ONE_PRINTER.fullmatch(bare)
                    or sum(c.isdigit() for c in bare) >= SERIAL_DIGITS)
    model = ' '.join(word for word in _RESOLUTION.sub('', plain['MDL']).split() if of_the_model(word))
    maker = plain['MFG']
    if vendor and maker.casefold().startswith(vendor.casefold()):
        maker = vendor
    if maker.casefold() in NO_MAKER or model.casefold().startswith(maker.casefold()):
        maker = ''
    name = f'{maker} {model}'.strip() if model else ''
    return name if len(name) <= DEVICE_NAME_LENGTH else ''


def usb_listing():
    """The USB devices PyUSB finds, listed once for the searches of a
    detection, see backends.listing()."""
    from . import backends
    return backends.listing()


def found_usb_printers(listed) -> tuple[list[tuple[str, str]], list[str]]:
    """The printers of the listing that no driver of the kernel holds, as
    usb://... with the device ID they told, those told kept, and the bus IDs
    of those Linux shares over USB/IP. Of several devices on one address,
    e.g. of the same IDs without a serial number, the first, which it opens."""
    global _usb_firsts
    from . import backends
    printers, shared, several = backends.found_printers(listed)
    firsts = {_usb_key(spec): bus_id for spec, bus_id in several.items()}
    # Such an address keeps the device ID of its first device only while
    # that is the same one: else it may be of another device
    for key, bus_id in firsts.items():
        if not bus_id or _usb_firsts.get(key) != bus_id:
            _usb_device_ids.pop(key, None)
    # One that left an address of several devices may have been its first
    for key in _usb_firsts.keys() - firsts.keys():
        _usb_device_ids.pop(key, None)
    _usb_firsts = firsts
    for spec, told in printers:
        if told:
            _usb_device_ids[_usb_key(spec)] = told
    # Only a read that failed, e.g. busy, takes the one it told last, e.g. of
    # an office printer. One that answered none, e.g. a stall, stays without.
    return [(spec, known_device_id(spec) if told is None else told) for spec, told in printers], shared


def found_usb_devices(listed, vendors) -> list[tuple[int, int]]:
    """Vendor and product ID of the devices of the makers in the listing that
    have no printer interface, see backends.found_devices()."""
    from . import backends
    return backends.found_devices(listed, vendors)


def _private_lock_dir() -> str:
    """Directory for the lock files that only this user can access. In a
    shared directory like /tmp other users could hold the locks or leave files
    behind that this user cannot open."""
    path = os.path.join(LOCK_DIR, f'labelburg-{os.getuid()}')
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f'{path} is not a private directory')
    return os.path.normpath(path)


def _lock_slot(key: str) -> str:
    """Map a device to one of 4096 lock slots. Requests can name any number of
    devices, the slots keep the number of lock files bounded. Two devices
    sharing a slot (unlikely with a handful of printers) are serialized."""
    return hashlib.sha256(key.encode()).hexdigest()[:3]


def _open_lock_file(slot: str):
    if fcntl is None:
        return None
    try:
        path = safe_join(_private_lock_dir(), f'printer-{slot}.lock')
        if path is None:
            raise ValueError(f'Invalid lock slot: {slot}')
        return os.open(path, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        logger.warning('Cannot open lock file, locking within this process only: %s', e)
        return None


def flock_within(fd: int, timeout: float, shared: bool = False) -> bool:
    """Lock the file fd for this process, waiting at most timeout seconds,
    shared with other shared locks if shared. Whether it was locked. Raises
    OSError where the file system cannot lock it."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(LOCK_POLL)


class _Slot:
    """A lock slot of this process: its waking, the thread and printer of the
    status query holding it, the jobs waiting and its lock without a file."""

    def __init__(self):
        self.guard = threading.Condition()
        self.holder: tuple[int, str] | None = None
        # The printer each thread last gave up on while a status query held it
        self.refused: dict[int, str] = {}
        self.jobs = 0
        self.lock = threading.Lock()


_slots: dict[str, _Slot] = {}
_slots_guard = threading.Lock()


class _SlotLock:
    """The lock of a slot: its lock file, else one within this process."""

    def __init__(self, slot: str):
        with _slots_guard:
            self.slot = _slots.setdefault(slot, _Slot())
        self.fd = _open_lock_file(slot)
        self.taken = False

    def take(self) -> bool:
        """Whether it took the lock, without waiting."""
        if self.fd is not None:
            try:
                self.taken = flock_within(self.fd, 0)
                return self.taken
            except OSError as e:
                # e.g. ENOLCK on file systems without flock() support
                logger.warning('Cannot lock lock file, locking within this process only: %s', e)
                os.close(self.fd)
                self.fd = None
        self.taken = self.slot.lock.acquire(blocking=False)
        return self.taken

    def let_go(self, key: str):
        """Release it and wake those waiting, its status query no longer
        holding it."""
        with self.slot.guard:
            # Another holds it as well where one lock file could not be opened
            if self.taken and self.slot.holder == (threading.get_ident(), key):
                self.slot.holder = None
            if self.fd is not None:
                # Closing the file releases the lock
                os.close(self.fd)
            elif self.taken:
                self.slot.lock.release()
            self.slot.guard.notify_all()


def _locked(lock: _SlotLock, key: str, timeout: float, query: bool, job: bool) -> bool:
    """Whether lock was taken within timeout seconds, as a status query where
    query. Woken once it is let go within this server, it tries again where
    another process may hold it."""
    slot, me = lock.slot, threading.get_ident()
    deadline = time.monotonic() + timeout
    # Counted as waiting: a connection set up gives way to it, see wanted()
    with _waiting_for(key), slot.guard:
        slot.refused.pop(me, None)
        slot.jobs += job
        try:
            while True:
                # Told as printing at once: the job waiting goes first
                if query and slot.jobs:
                    return False
                if lock.take():
                    if query:
                        slot.holder = (me, key)
                    return True
                left = deadline - time.monotonic()
                if left <= 0:
                    thread, asked = slot.holder or (None, None)
                    if query and thread not in (None, me) and asked == key:
                        slot.refused[me] = key
                    return False
                slot.guard.wait(left if lock.fd is None else min(left, LOCK_POLL))
        finally:
            slot.jobs -= job


def _refused_by_query(key: str) -> bool:
    """Whether this thread last gave up waiting for the printer of key as
    another status query of this server held it, see _locked()."""
    with _slots_guard:
        slot = _slots.get(_lock_slot(key))
    if slot is None:
        return False
    with slot.guard:
        return slot.refused.get(threading.get_ident()) == key


@contextlib.contextmanager
def device_lock(device_specifier: str, timeout: float | None = None, job: bool = False, query: bool = False):
    """Serialize access to a printer device.

    The kernel allows only one open handle per USB printer, so a status query
    during a print job (or the other way round) fails with "Device or resource
    busy". A lock file is used so that this also works across several worker
    processes. Waits at most timeout seconds (default DEVICE_LOCK_TIMEOUT,
    0 = do not wait) and yields whether the lock was acquired. A job goes
    first, a status query waits for another one, see _locked()."""
    if timeout is None:
        timeout = DEVICE_LOCK_TIMEOUT
    key = lock_key(device_specifier)
    lock = _SlotLock(_lock_slot(key))
    try:
        yield _locked(lock, key, timeout, query, job)
    finally:
        lock.let_go(key)


# Errors of a device file or USB device without a printer behind it
NOT_THERE = (errno.ENOENT, errno.ENODEV, errno.ENXIO)

# Why a printer did not answer, in the words of those who use it. The error
# itself is logged where it is caught.
_UNANSWERED = (
    (NOT_THERE, 'The printer is switched off or not connected'),
    ((errno.EACCES, errno.EPERM), 'No permission to use the printer'),
    ((errno.EBUSY,), 'The printer is in use by another program'),
    ((errno.ETIMEDOUT,), 'The printer does not answer'),
    ((errno.ECONNREFUSED,), 'The printer refuses the connection'),
    ((errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN), 'The printer cannot be reached'),
    (DROPPED, 'The printer cannot be reached'),
)
NO_LIBUSB = 'Printers on usb:// need libusb, please install it'
NOT_PAIRED = 'Pair the printer with this computer first'
NO_LE = 'Printers on Bluetooth LE need Python 3.14 or newer'


class NoBluetoothLe(OSError):
    """Python before 3.14 has no L2CAP addresses of Bluetooth LE."""


# The reasons of Refused, which their drivers add, see not_sent_messages()
refused_reasons: list[str] = []


class Refused(OSError):
    """A printer that answered as no printer of its model does, e.g. one of
    another protocol: told by reason, one of refused_reasons, and asked
    again as one that did not answer, see note_answer()."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason
NOT_SENT = 'Could not send the label to the printer'
# A printer that takes no job for a moment, one that does not answer, and
# one that stopped answering during a job
BRIEFLY_BUSY = 'The printer is busy for a moment, please try again'
# Of a printer whose device ID or status names another model
OTHER_MODEL = 'This printer is another model'
NO_ANSWER = 'The printer does not answer'
UNANSWERED_JOB = 'The printer did not answer after receiving the label, check whether it was printed'


def is_demo(device: str | None) -> bool:
    """Whether a device is the demo printer, the simulator of the server, ?
    where no printer is configured."""
    return isinstance(device, str) and device in ('simulation', '?')


def logged(what: str) -> str:
    """what, its reason left to the log of the server."""
    return f'{what}, the log of the server names the reason'


NOT_SENT_LOGGED = logged(NOT_SENT)
OTHER_PRINTER_ONLY = 'Give this printer the model Other/IPP'


class OtherPrinterOnly(ValueError):
    """A printer on IPP configured or requested as a model of another
    driver, which would send it what it does not take."""

    def __init__(self):
        super().__init__(OTHER_PRINTER_ONLY)


def unanswered_reason(error: Exception) -> str:
    """Why a printer did not answer, one of _UNANSWERED, or an empty string.
    Never the text of the error, which may show paths and other details of
    the server."""
    if isinstance(error, TimeoutError):
        return 'The printer does not answer'
    if isinstance(error, NoLibusb):
        return NO_LIBUSB
    if isinstance(error, NotPaired):
        return NOT_PAIRED
    if isinstance(error, NoBluetoothLe):
        return NO_LE
    if isinstance(error, Refused):
        return error.reason
    if isinstance(error, reach.NotAllowed):
        return reach.NOT_ALLOWED
    if isinstance(error, OtherPrinterOnly):
        return OTHER_PRINTER_ONLY
    if isinstance(error, ipp.RawPort):
        return ipp.RAW_PORT
    if isinstance(error, ipp.NotOnIpp):
        return ipp.NOT_ON_IPP
    for numbers, text in _UNANSWERED:
        if getattr(error, 'errno', None) in numbers:
            return text
    return ''


def not_sent(error: Exception, what: str = NOT_SENT) -> str:
    """Why a label could not be sent to the printer, in plain words after
    what, e.g., of a setting."""
    reason = unanswered_reason(error)
    if reason:
        return f'{what}: {reason}'
    return logged(what)


def unanswered_reasons() -> tuple[str, ...]:
    """Every text unanswered_reason() gives."""
    return tuple(dict.fromkeys([text for _, text in _UNANSWERED] + [NO_LIBUSB, NO_LE, NOT_PAIRED, reach.NOT_ALLOWED, OTHER_PRINTER_ONLY, ipp.RAW_PORT,
                                                                   ipp.NOT_ON_IPP] + refused_reasons))


def not_sent_messages(what: str = NOT_SENT) -> tuple[str, ...]:
    """Every text not_sent() gives after what, for the fixed messages of
    refusals.py."""
    return (*(f'{what}: {reason}' for reason in unanswered_reasons()), logged(what))


def shared_over_usbip(bus_id: str) -> str:
    """The hint for a printer Linux shares over USB/IP, which is left alone."""
    return f'The printer at USB port {bus_id} is shared over USB/IP. To print on it here too, add it as usbip://localhost/{bus_id}'


def unanswered(error: Exception) -> str:
    """Why a printer did not answer the status query, e.g. 'The printer is
    switched off or not connected' for a device file that is gone."""
    return unanswered_reason(error) or 'The printer does not answer the status query, the log of the server names the reason'


def log_unanswered(device_specifier: str, error: Exception):
    """Log why the printer did not answer, as a warning where unanswered()
    and not_sent() have no plain words for it and name the log."""
    log = logger.info if unanswered_reason(error) else logger.warning
    log('Status query of %s failed: %s', device_specifier, error)


def failed_printer_state(device_specifier: str, error: Exception, model: str = 'Unknown') -> dict:
    """Status of a printer that did not answer the status query: as
    last_known() tells it, with the error; of one that refused it, see
    Refused, as of one that answered with that error."""
    return dict(last_known(device_specifier, model), errors=[unanswered(error)],
                status_type=status_type([error.reason]) if isinstance(error, Refused) else FAILED_STATUS_TYPE, phase_type='Unknown')


def last_known(device_specifier: str, model: str = 'Unknown') -> dict:
    """Model, media and name of a printer from its last answer, if there was
    one, else the name of its device ID."""
    known = status_cache.get(lock_key(device_specifier), {})
    state = {
        'path': device_specifier,
        # An answer that named no model tells less than the model given
        'model': model if known.get('model', 'Unknown') == 'Unknown' else known['model'],
        'media_width': known.get('media_width'),
        'media_length': known.get('media_length', 0),
        'media_type': known.get('media_type'),
        'red_roll': known.get('red_roll'),
        'colors': known.get('colors') or {},
    }
    name = known.get('device_name')
    if not name:
        # Of one that never answered, by the driver its device ID tells
        from . import for_model, told_model
        name = for_model(told_model(known_device_id(device_specifier)) or state['model']).device_name(device_specifier)
    if name:
        state['device_name'] = name
    return state
