"""Devices nearby on Bluetooth LE through the kernel's management interface,
as mdns.discover() finds devices on the network. No BlueZ service is needed,
but the right to control the adapters, e.g. in a privileged container. Only
Bluetooth LE is searched unless classic Bluetooth is asked for: printers
there are paired with the computer before they print, and set up by their
address then."""

import logging
import os
import re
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
# The advertising field of the class of device
CLASS_OF_DEVICE = 0x0d
# Searching both, the kernel searches LE for 5.12 s, then classic Bluetooth
# for as long
CLASSIC_SEARCH = 11.0
# The flag of a device found whose name the kernel asks user space to confirm,
# see Confirm Name in BlueZ's doc/mgmt-protocol.rst: one without a name is then
# asked for it after the inquiry, a page of up to 5.12 s the search waits for
CONFIRM_NAME_FLAG = 0x01
NAME_WAIT = 5.12
# The settings an adapter is searched with
POWERED, LOW_ENERGY = 1 << 0, 1 << 9

# The adapter that heard each device best at the last search that found it,
# by the device's address
heard_by: dict[str, str] = {}
# Where the kernel lists its adapters, see adapter_reaching()
ADAPTERS = '/sys/class/bluetooth'
# Seconds a device on Bluetooth LE no search heard is searched for
FIND_WAIT = 3.0
# When adapter_reaching() searched for each device no search heard, by address
_sought: dict[str, float] = {}
# One search at a time: the kernel refuses another on an adapter that searches
_searching = threading.RLock()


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
    device no search heard."""
    return heard_by.get(address.upper(), socket.BDADDR_ANY)


def adapter_reaching(address: str, looked: float = 0.0) -> str:
    """adapter_for() a device on Bluetooth LE, which is searched for first
    where no search heard it and there is more than one adapter: the kernel
    takes any one, which may be out of its reach. Not again until the label
    designer looked for printers since, at looked, e.g. while it is off."""
    address = address.upper()
    if address not in heard_by and _adapters() > 1:
        # After a search that runs, which may hear it
        with _searching:
            if address not in heard_by and _sought.get(address, float('-inf')) < looked:
                _sought[address] = time.monotonic()
                discover(FIND_WAIT)
    return adapter_for(address)


def _adapters() -> int:
    """How many adapters the kernel lists, besides their connections."""
    try:
        return sum(1 for name in os.listdir(ADAPTERS) if re.fullmatch(r'hci\d+', name))
    except OSError:
        return 0


def _device(params: bytes, classic: bool = False) -> dict:
    """A device of a Device Found event: its address, its name and the
    128-bit UUIDs of its services, as far as it advertises them. With
    classic, also whether it is on classic Bluetooth and its class of
    device, None where it tells none."""
    fields = _fields(params[14:14 + struct.unpack_from('<H', params, 12)[0]])
    name = (fields.get(0x09) or fields.get(0x08) or [b''])[0].decode('utf-8', 'replace').strip('\x00 ')
    services = [block[i:i + 16] for block in fields.get(0x06, []) + fields.get(0x07, []) for i in range(0, len(block) - 15, 16)]
    device = {'address': _address(params), 'name': name,
              'le': params[6] in (1, 2), 'services': services}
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
    with _searching:
        return _discover(timeout, classic)


def _discover(timeout: float, classic: bool) -> list[dict]:
    found, heard = {}, {}
    # The adapters searched, by index: their address and what is searched
    adapters, kinds, unasked, searching = {}, {}, None, set()
    try:
        with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI) as sock:
            sock.bind((HCI_DEV_NONE, HCI_CHANNEL_CONTROL))
            sock.send(_command(READ_INDEX_LIST, HCI_DEV_NONE))
            deadline = time.monotonic() + (max(timeout, CLASSIC_SEARCH) if classic else timeout)
            waited_for_names = False
            try:
                while (remaining := deadline - time.monotonic()) > 0:
                    if not select.select([sock], [], [], remaining)[0]:
                        break
                    data = sock.recv(1024)
                    if len(data) < 6:
                        continue
                    code, at, length = struct.unpack_from('<HHH', data)
                    params = data[6:6 + length]
                    if code in (COMMAND_COMPLETE, COMMAND_STATUS) and len(params) >= 3:
                        op, status = struct.unpack_from('<HB', params)
                        if op == READ_INDEX_LIST and code == COMMAND_COMPLETE:
                            count = struct.unpack_from('<H', params, 3)[0] if not status else 0
                            indexes = struct.unpack_from(f'<{count}H', params, 5)
                            unasked = set(indexes)
                            for index in indexes:
                                sock.send(_command(READ_INFO, index))
                        elif op == READ_INFO and unasked and at in unasked:
                            unasked.discard(at)
                            settings = struct.unpack_from('<I', params, 16)[0] if not status and len(params) >= 20 else 0
                            if settings & POWERED and settings & LOW_ENERGY:
                                adapters[at], kinds[at] = _address(params[3:9]), (LE | CLASSIC) if classic else LE
                                sock.send(_command(START_DISCOVERY, at, bytes([kinds[at]])))
                                searching.add(at)
                        elif op == START_DISCOVERY and status and at in searching and kinds[at] != LE:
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
                    elif code == DISCOVERING and at in searching and len(params) > 1 and not params[1]:
                        searching.discard(at)
                    if unasked is not None and not unasked and not searching:
                        break
            finally:
                for index in adapters:
                    sock.send(_command(STOP_DISCOVERY, index, bytes([kinds[index]])))
    except OSError as e:
        logger.debug('No Bluetooth search: %s', e)
        return []
    heard_by.update({address: adapter for address, (_, adapter) in heard.items()})
    return list(found.values())
