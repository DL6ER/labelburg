"""Devices nearby on Bluetooth LE through the kernel's management interface,
as mdns.discover() finds devices on the network. No BlueZ service is needed,
but the right to control the adapters, e.g. in a privileged container. Only
Bluetooth LE is searched unless classic Bluetooth is asked for: printers
there are paired with the computer before they print, and set up by their
address then."""

import logging
import select
import socket
import struct
import threading
import time

logger = logging.getLogger(__name__)

# The management channel, for no controller in particular
HCI_DEV_NONE = 0xffff
HCI_CHANNEL_CONTROL = 3
READ_INDEX_LIST, READ_INFO, START_DISCOVERY, STOP_DISCOVERY, CONFIRM_NAME = 0x0003, 0x0004, 0x0023, 0x0024, 0x0025
COMMAND_COMPLETE, COMMAND_STATUS, DEVICE_FOUND, DISCOVERING = 0x0001, 0x0002, 0x0012, 0x0013
# Public and random LE addresses, and classic Bluetooth (BR/EDR)
LE, CLASSIC = 0x06, 0x01
# The advertising fields of the class of device and of manufacturer data
CLASS_OF_DEVICE = 0x0d
MANUFACTURER = 0xff
# Searching both, the kernel searches LE for 5.12 s, then classic Bluetooth
# for as long
CLASSIC_SEARCH = 11.0
# The flag of a device found whose name the kernel asks user space to confirm,
# see Confirm Name in BlueZ's doc/mgmt-protocol.rst: one without a name is then
# asked for it after the inquiry, a page of up to 5.12 s the search waits for
CONFIRM_NAME_FLAG = 0x01
NAME_WAIT = 5.12
# The settings an adapter is searched with, and classic Bluetooth (BR/EDR)
POWERED, LOW_ENERGY, BR_EDR = 1 << 0, 1 << 9, 1 << 7

# The adapter that heard each device best at the last search that found it,
# or that reached it where none did, by the device's address
heard_by: dict[str, str] = {}
# Whether each printer on Bluetooth LE has a random address, by its address,
# see random_address(); not other devices, many change their random address
_random: dict[str, bool] = {}
# Those a connection guessed, and whether a printer whose kind of address no
# search told is tried with a random one next, see guess_random()
_guessed: set[str] = set()
_random_next: dict[str, bool] = {}
# Seconds a device on Bluetooth LE no search heard is searched for
FIND_WAIT = 3.0
# Seconds a connection waits at most for a search of Bluetooth LE that runs,
# e.g. the label designer's of 5 s, see adapter_reaching()
SEARCH_WAIT = 8.0
# When adapter_reaching() last searched for each device no search heard, by address
_sought: dict[str, float] = {}
# Until when a device whose search the adapters refused is not searched for again, by address
_refused: dict[str, float] = {}
# Seconds before then, e.g. while another program searches
REFUSED_AGAIN = 30.0
# One search at a time: the kernel refuses another on an adapter that searches
_searching = threading.Lock()
# When the search of classic Bluetooth that runs ends at the latest, see discover()
classic_ends: float | None = None
# Seconds the adapters are given to tell what they are and that they stopped searching
ADAPTERS_WAIT = 1.0
# When the adapters that are on were read, until when they are kept, and by
# index in the kernel's order their address and settings, see _powered()
_read: tuple[float, float, dict[int, tuple[str, int]]] | None = None
# Seconds they are kept
ADAPTERS_KEPT = 60.0
# Seconds they are kept where an adapter did not tell what it is in time
PARTLY_KEPT = 10.0
# Whether the log already tells that they cannot be read, see _keep()
_told_unreadable = False
# One thread at a time keeps or forgets them
_keeping = threading.Lock()


def _command(op: int, index: int, params: bytes = b'') -> bytes:
    return struct.pack('<HHH', op, index, len(params)) + params


def _fields(data: bytes) -> dict[int, list[bytes]]:
    """The fields of advertising data by their type. Any device nearby may
    advertise anything: a field running past the data ends the fields."""
    fields, i = {}, 0
    while i + 1 < len(data) and data[i] and i + 1 + data[i] <= len(data):
        fields.setdefault(data[i + 1], []).append(data[i + 2:i + 1 + data[i]])
        i += 1 + data[i]
    return fields


def _address(data: bytes) -> str:
    return ':'.join(f'{b:02X}' for b in data[5::-1])


def adapter_for(address: str) -> str:
    """The address of the adapter to reach a device through, any one for a
    device no search heard and no connection reached, see reached()."""
    return heard_by.get(address.upper(), socket.BDADDR_ANY)


def adapter_reaching(address: str, looked: float = 0.0, wait: float = SEARCH_WAIT) -> str:
    """adapter_for() a device on Bluetooth LE, searched for first, once until a
    look at looked, where several adapters are on and none heard or reached it,
    waiting at most wait seconds (none at 0) for a search that runs."""
    address = address.upper()
    if _to_search(address, looked) and _adapters(looked) > 1 and _searching.acquire(timeout=wait if wait > 0 else -1, blocking=wait > 0):
        try:
            if _to_search(address, looked):
                began = time.monotonic()
                found, ran = _discover(FIND_WAIT, False)
                for device in found:
                    if device['address'] == address and device['le']:
                        note_random(address, device['random'])
                if ran:
                    _sought[address] = began
                else:
                    _refused[address] = began + REFUSED_AGAIN
        finally:
            _searching.release()
    return adapter_for(address)


def _to_search(address: str, looked: float) -> bool:
    return (address not in heard_by and _sought.get(address, float('-inf')) < looked
            and time.monotonic() >= _refused.get(address, float('-inf')))


def random_address(address: str) -> bool | None:
    """Whether a printer on Bluetooth LE has a random address, as a search
    or a connection found, see note_random(), None if neither did."""
    return _random.get(address.upper())


def note_random(address: str, random: bool, guessed: bool = False):
    """Note whether a printer on Bluetooth LE has a random address, e.g. as
    a search listed it, guessed where a connection reached it so."""
    address = address.upper()
    _random[address] = random
    (_guessed.add if guessed else _guessed.discard)(address)
    _random_next.pop(address, None)


def guess_random(address: str) -> bool:
    """Whether to try a printer whose kind of address no search told with a
    random one, else with its public one: the other kind after each try that
    reached no printer, see missed()."""
    return _random_next.get(address.upper(), False)


def missed(address: str, random: bool):
    """A try at the random or public address of a printer reached none."""
    _random_next[address.upper()] = not random


def reached(address: str, adapter: str):
    """A device reached through adapter: it is reached through it from then
    on, see adapter_for(), until a search hears it best through another."""
    heard_by[address.upper()] = adapter


def forget(address: str):
    """A device whose adapter is gone, e.g. a dongle on USB/IP removed
    since, or removed itself: it is searched for again."""
    heard_by.pop(address.upper(), None)


def removed(address: str):
    """A printer removed, e.g. from the settings: forget() it, and guess its
    kind of address afresh where a connection guessed it."""
    address = address.upper()
    forget(address)
    _random_next.pop(address, None)
    if address in _guessed:
        _guessed.discard(address)
        _random.pop(address, None)


def search_seconds(timeout: float, classic: bool) -> float:
    """How long discover() searches at most, see _discover()."""
    return 2 * ADAPTERS_WAIT + (max(timeout, CLASSIC_SEARCH) + NAME_WAIT if classic else timeout)


def _adapters(looked: float = 0.0) -> int:
    """How many adapters are on with Bluetooth LE, as discover() searches them.
    Read again after ADAPTERS_KEPT seconds or a look at looked."""
    return sum(1 for _, settings in _powered(looked).values() if settings & LOW_ENERGY)


def classic_adapters(looked: float = 0.0) -> list[str]:
    """The addresses of the adapters that are on with classic Bluetooth, in
    the order the kernel takes them in, as _adapters() reads them."""
    return [address for address, settings in _powered(looked).values() if settings & BR_EDR]


def le_adapters(looked: float = 0.0) -> list[str]:
    """The addresses of the adapters that are on with Bluetooth LE, in the
    order the kernel takes them in, as _adapters() reads them."""
    return [address for address, settings in _powered(looked).values() if settings & LOW_ENERGY]


def forget_adapters():
    """An adapter is gone or none reached a printer: they are read again,
    also where a read began before, see _keep()."""
    global _read
    with _keeping:
        now = time.monotonic()
        _read = (now, now, {})


def _powered(looked: float) -> dict[int, tuple[str, int]]:
    read = _read
    if read is not None and time.monotonic() < read[1] and read[0] >= looked:
        return read[2]
    started = time.monotonic()
    try:
        with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI) as sock:
            sock.bind((HCI_DEV_NONE, HCI_CHANNEL_CONTROL))
            return _read_adapters(sock, started)
    except OSError as e:
        _keep(started, {}, None, e)
        return {}


def _read_adapters(sock, started: float | None = None) -> dict[int, tuple[str, int]]:
    """_powered_adapters(), kept, of a read that began at started, now if None."""
    started = time.monotonic() if started is None else started
    powered, complete = _powered_adapters(sock)
    _keep(started, powered, complete)
    return powered


def _keep(started: float, powered: dict[int, tuple[str, int]], complete: bool | None, error: OSError | None = None):
    """Keep the adapters of a read that began at started, see _powered_adapters(),
    unless they were forgotten or another thread began reading since."""
    global _read, _told_unreadable
    told = None
    with _keeping:
        if error is not None:
            # Told once while they stay unreadable
            told, _told_unreadable = logging.DEBUG if _told_unreadable else logging.INFO, True
        elif complete is not None:
            _told_unreadable = False
        if _read is None or _read[0] <= started:
            _read = (started, started + (ADAPTERS_KEPT if complete or error else PARTLY_KEPT), powered)
    if told is not None:
        logger.log(told, 'The Bluetooth adapters cannot be read: %s', error)


def _powered_adapters(sock) -> tuple[dict[int, tuple[str, int]], bool | None]:
    """The adapters that are on, by index in the order the kernel takes
    them in: their address and settings. Whether each told what it is, None
    where none answered."""
    sock.send(_command(READ_INDEX_LIST, HCI_DEV_NONE))
    adapters, unasked, order = {}, None, []
    deadline = time.monotonic() + ADAPTERS_WAIT
    while unasked is None or unasked:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([sock], [], [], left)[0]:
            break
        data = sock.recv(1024)
        if len(data) < 9 or struct.unpack_from('<H', data)[0] != COMMAND_COMPLETE:
            continue
        at, (op, status) = struct.unpack_from('<H', data, 2)[0], struct.unpack_from('<HB', data, 6)
        params = data[6:6 + struct.unpack_from('<H', data, 4)[0]]
        # One too short for what it tells is left out
        try:
            if op == READ_INDEX_LIST and unasked is None:
                count = struct.unpack_from('<H', params, 3)[0] if not status else 0
                order = list(struct.unpack_from(f'<{count}H', params, 5))
                unasked = set(order)
                for index in unasked:
                    sock.send(_command(READ_INFO, index))
            elif op == READ_INFO and unasked and at in unasked:
                unasked.discard(at)
                settings = struct.unpack_from('<I', params, 16)[0] if not status and len(params) >= 20 else 0
                if settings & POWERED:
                    adapters[at] = (_address(params[3:9]), settings)
        except struct.error:
            continue
    return {index: adapters[index] for index in order if index in adapters}, None if unasked is None else not unasked


def _device(params: bytes, classic: bool = False) -> dict:
    """A device of a Device Found event: its address, whether that is a
    random one, its name, the 128-bit UUIDs of its services and its
    manufacturer data, each with its company ID, as far as it advertises
    them. With classic, also whether it is on classic Bluetooth and its
    class of device, None where it tells none."""
    fields = _fields(params[14:14 + struct.unpack_from('<H', params, 12)[0]])
    name = (fields.get(0x09) or fields.get(0x08) or [b''])[0].decode('utf-8', 'replace').strip('\x00 ')
    services = [block[i:i + 16] for block in fields.get(0x06, []) + fields.get(0x07, []) for i in range(0, len(block) - 15, 16)]
    device = {'address': _address(params), 'random': params[6] == 2, 'name': name,
              'le': params[6] in (1, 2), 'services': services, 'manufacturer': fields.get(MANUFACTURER, [])}
    if classic:
        told = (fields.get(CLASS_OF_DEVICE) or [b''])[0]
        device.update(classic=params[6] == 0, device_class=int.from_bytes(told, 'little') if len(told) == 3 else None)
    return device


def discover(timeout: float = 5.0, classic: bool = False) -> list[dict]:
    """Search every adapter that is on for timeout seconds, the devices
    found by address. With classic on classic Bluetooth too, for
    CLASSIC_SEARCH seconds at least, LE alone on an adapter that refuses
    that. Errors, e.g. without an adapter or the right to search, find
    nothing. One that another search runs meanwhile waits for it."""
    global classic_ends
    with _searching:
        classic_ends = time.monotonic() + search_seconds(timeout, classic) if classic else None
        try:
            return _discover(timeout, classic)[0]
        finally:
            classic_ends = None


def _discover(timeout: float, classic: bool) -> tuple[list[dict], bool]:
    """discover(), and whether an adapter searched."""
    found, heard, ran = {}, {}, False
    # The adapters searched, by index: their address and what is searched
    adapters, kinds, searching = {}, {}, set()
    try:
        with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI) as sock:
            sock.bind((HCI_DEV_NONE, HCI_CHANNEL_CONTROL))
            adapters = {index: address for index, (address, settings) in _read_adapters(sock).items() if settings & LOW_ENERGY}
            for at in adapters:
                kinds[at] = (LE | CLASSIC) if classic else LE
                sock.send(_command(START_DISCOVERY, at, bytes([kinds[at]])))
                searching.add(at)
            deadline = time.monotonic() + (max(timeout, CLASSIC_SEARCH) if classic else timeout)
            waited_for_names = False
            try:
                while searching and (remaining := deadline - time.monotonic()) > 0:
                    if not select.select([sock], [], [], remaining)[0]:
                        break
                    data = sock.recv(1024)
                    if len(data) < 6:
                        continue
                    code, at, length = struct.unpack_from('<HHH', data)
                    params = data[6:6 + length]
                    if code in (COMMAND_COMPLETE, COMMAND_STATUS) and len(params) >= 3:
                        op, status = struct.unpack_from('<HB', params)
                        if op == START_DISCOVERY and status and at in searching and kinds[at] != LE:
                            # An adapter without classic Bluetooth
                            logger.debug('Classic Bluetooth is not searched on %s: the search was refused (%#04x)', adapters[at], status)
                            kinds[at] = LE
                            if all(kind == LE for kind in kinds.values()):
                                deadline = time.monotonic() + timeout
                            sock.send(_command(START_DISCOVERY, at, bytes([LE])))
                        elif op == START_DISCOVERY and status and at in searching:
                            logger.info('Bluetooth printers are not looked for on %s: the search was refused (%#04x)', adapters[at], status)
                            searching.discard(at)
                            del adapters[at], kinds[at]
                    # One too short for its header is left out
                    elif code == DEVICE_FOUND and at in searching and len(params) >= 14:
                        device = _device(params, classic)
                        known = found.setdefault(device['address'], device)
                        known['name'] = device['name'] or known['name']
                        known['services'] = known['services'] + [s for s in device['services'] if s not in known['services']]
                        known['manufacturer'] = known['manufacturer'] + [d for d in device['manufacturer'] if d not in known['manufacturer']]
                        known['random'] = known['random'] or device['random']
                        if classic:
                            # A device on both is found on each
                            known['le'], known['classic'] = known['le'] or device['le'], known['classic'] or device['classic']
                            if known['device_class'] is None:
                                known['device_class'] = device['device_class']
                        signal = struct.unpack_from('<b', params, 7)[0]
                        if signal > heard.get(device['address'], (-129, ''))[0]:
                            heard[device['address']] = (signal, adapters[at])
                        # Expected for each one so flagged, else one that told no name keeps none
                        if struct.unpack_from('<I', params, 8)[0] & CONFIRM_NAME_FLAG:
                            sock.send(_command(CONFIRM_NAME, at, params[:7] + bytes([bool(known['name'])])))
                            if not known['name'] and not waited_for_names:
                                waited_for_names, deadline = True, deadline + NAME_WAIT
                    elif code == DISCOVERING and at in searching and len(params) > 1:
                        if params[1]:
                            ran = True
                        else:
                            searching.discard(at)
            finally:
                for index in adapters:
                    sock.send(_command(STOP_DISCOVERY, index, bytes([kinds[index]])))
                # Linux fails a connection set up before they stopped
                stops = time.monotonic() + ADAPTERS_WAIT
                while searching and (left := stops - time.monotonic()) > 0 and select.select([sock], [], [], left)[0]:
                    data = sock.recv(1024)
                    if len(data) >= 8 and struct.unpack_from('<H', data)[0] == DISCOVERING and not data[7]:
                        searching.discard(struct.unpack_from('<H', data, 2)[0])
    except OSError as e:
        logger.debug('No Bluetooth search: %s', e)
        return [], False
    heard_by.update({address: adapter for address, (_, adapter) in heard.items()})
    return list(found.values()), ran
