"""Brother raster printers on the network: jobs go to port 9100, which
answers nothing, the status comes over SNMP or IPP."""

import http.client
import logging
import socket
import time
from typing import NamedTuple
from urllib.parse import urlsplit

from ... import ipp, snmp
from .. import devices, reach
from ..base import network_status
from . import usb
from .models import MODELS, SHOWN_AS, named
from .status import FEED_ERROR, NO_LABELS, StatusError, parse_status, plain_errors

logger = logging.getLogger(__name__)

# MAC address prefix of the Wi-Fi module of a Brother QL-810W. Brother
# buys these modules, the prefix belongs to their maker and also turns up in
# other devices, so a printer found by it is checked over IPP where possible.
MAC_ADDRESS_PREFIXES = (
    "ac:f2:3c",  # Brother QL-810W
)

# How long a job on a network printer may take besides printing its labels at
# the slowest printers, and how often its state is asked over IPP meanwhile
NETWORK_JOB_TIMEOUT = 120
NETWORK_JOB_POLL = 0.5

# Network printers answer status requests over IPP, if at all
IPP_PORT = 631

# Brother printers answer SNMP requests like those of Brother's apps: with
# the status they send back over USB for "ESC i S", which tells the cause
# of an error and the loaded roll, and whether they print (Host Resources
# MIB). Over IPP a QL-810W tells neither the cause of some errors (only
# "other", e.g. for labels that cannot be fed) nor endless rolls or a
# missing roll (no media for both), so IPP is asked only when a printer
# does not answer over SNMP. The phase in the status is not reliable over
# the network, a QL-810W reports waiting while it prints.
SNMP_PORT = 161
SNMP_STATUS_OID = '1.3.6.1.4.1.2435.3.3.9.1.6.1.0'
# hrPrinterStatus (RFC 2790): 1 other (an error, or briefly at the end of
# every job), 2 unknown, 3 idle, 4 printing, 5 warmup
SNMP_PRINTER_STATUS_OID = '1.3.6.1.2.1.25.3.5.1.1.1'
SNMP_READY = (2, 3)
SNMP_PRINTING = 4
# An idle QL-810W answered only after several seconds
SNMP_TIMEOUT = 3.0
# A printer without SNMP is asked again after this many seconds
SNMP_RETRY = 60
_snmp_unavailable = {}
# The model each printer told last, by lock key: kept while it does not answer
_told_models: dict[str, str] = {}
# By the same key, the hardware address of the device that answered last
_answered_by: dict[str, str] = {}


def _forget(key: str):
    _told_models.pop(key, None)
    _answered_by.pop(key, None)
    if key.startswith('tcp://'):
        _snmp_unavailable.pop(urlsplit(key).hostname, None)


devices.forgetting.append(_forget)


def send(data: bytes, device_specifier: str):
    """Send a job to port 9100 of a network printer, which answers nothing."""
    address = urlsplit(device_specifier)
    with reach.create_connection((address.hostname, address.port or 9100), timeout=10) as connection:
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        connection.sendall(data)
        connection.shutdown(socket.SHUT_RDWR)


def network_printer(device_specifier: str, model: str) -> dict:
    """Status of a network printer that tells nothing about itself."""
    return network_status(device_specifier, model, model in MODELS and MODELS[model].two_color)


def printer_problem(device_specifier: str, model: str) -> str:
    """Why a network printer cannot take a job, as far as it tells over IPP,
    or an empty string. A printer that does not answer is left to the
    sending, which fails with a clearer message."""
    try:
        status = query_network_status(device_specifier, model)
    except OSError:
        return ''
    if status['errors']:
        return 'The printer reports: ' + ', '.join(status['errors'])
    return ''


def setting_problem(device_specifier: str, model: str) -> str:
    """Why a network printer is not told a setting now, see
    BrotherRaster.switch_off(): another model answers, or it prints or is
    stopped for a moment at the end of a job, as the reset before the
    setting would cancel a label. Empty for none."""
    status = query_network_status(device_specifier, model)
    if status.get('model') not in (None, 'Unknown', model):
        return devices.OTHER_MODEL
    if status['status_type'] == devices.BUSY_STATUS_TYPE:
        return devices.JOB_BUSY
    return devices.BRIEFLY_BUSY if status['status_type'] == devices.STOPPED_STATUS_TYPE else ''


def job_result(device_specifier: str, model: str, page_lengths: list) -> str:
    """After a job was sent to a network printer: the error it reports over
    IPP, or an empty string once it is idle again. Printers without IPP
    tell nothing. page_lengths: the length of each page in mm."""
    deadline = time.monotonic() + NETWORK_JOB_TIMEOUT + sum(page_lengths) / usb.SLOWEST_PRINT_SPEED
    while True:
        time.sleep(NETWORK_JOB_POLL)
        try:
            status = query_network_status(device_specifier, model)
        except OSError:
            return 'The printer did not answer after receiving the label, check whether it was printed'
        logger.debug('State of %s after the job: %s %s', device_specifier, status['status_type'], status['errors'])
        if status['errors']:
            return 'The printer reports: ' + ', '.join(status['errors'])
        if status['status_type'] not in (devices.BUSY_STATUS_TYPE, devices.STOPPED_STATUS_TYPE):
            return ''
        if time.monotonic() > deadline:
            return 'The printer did not report that it finished the label, check whether it was printed'


class _Query(NamedTuple):
    """A status query of a network printer: its device, host and lock key,
    the hardware address the ARP table had for it and when it began."""
    device: str
    host: str
    key: str
    mac: str | None
    started: float


class _AnotherDevice(Exception):
    """Another device answered at the address of a printer."""


def _hardware_address(host: str) -> str | None:
    """The hardware address of host, None where the ARP table has none or several."""
    found = devices.hardware_addresses().get(host, set())
    return next(iter(found)) if len(found) == 1 else None


def _kept(q: _Query, status: dict, told: str | None) -> dict:
    """The status of the query q, kept for when the printer does not answer,
    with the model it told where it named one and the device that answered."""
    if devices.forgotten_since(q.key, q.started):
        return dict(status)
    # First asked, the ARP table may have it only now
    mac = q.mac or _hardware_address(q.host)
    if mac and _answered_by.get(q.key, mac) != mac:
        raise _AnotherDevice()
    if told:
        devices.keep(q.key, q.started, _told_models, told)
    if mac:
        devices.keep(q.key, q.started, _answered_by, mac)
    devices.keep(q.key, q.started, devices.status_cache, status)
    return dict(status)


def _snmp_network_status(q: _Query, default_model: str) -> dict | None:
    """Status of a Brother printer over SNMP: model, loaded labels, why it
    cannot print and whether it prints. None if it does not answer."""
    failed = _snmp_unavailable.get(q.host)
    if failed is not None and time.monotonic() - failed < SNMP_RETRY:
        return None
    try:
        data, printer_status = snmp.get_values(q.host, [SNMP_STATUS_OID, SNMP_PRINTER_STATUS_OID],
                                               port=SNMP_PORT, timeout=SNMP_TIMEOUT)
        if not isinstance(data, bytes) or not isinstance(printer_status, int):
            raise snmp.SNMPError(f'No status: {data!r}, {printer_status!r}')
        state = parse_status(data)
    except (OSError, snmp.SNMPError, StatusError) as e:
        logger.debug('No status over SNMP from %s: %s', q.host, e)
        devices.keep(q.key, q.started, _snmp_unavailable, time.monotonic(), at=q.host)
        return None
    _snmp_unavailable.pop(q.host, None)
    model = state.get('model') if state.get('model') in MODELS else None
    status = network_printer(q.device, model or default_model)
    errors = plain_errors(state['errors'])
    if state['media_width']:
        status['media_width'] = state['media_width']
        status['media_length'] = state['media_length']
        status['media_type'] = state['media_type']
        status['red_roll'] = state['red_roll']
        status['colors'] = state['colors']
    elif not errors:
        errors = [NO_LABELS]
    status['errors'] = errors
    devices.set_state(status, printer_status == SNMP_PRINTING, printer_status not in SNMP_READY)
    return _kept(q, status, model)


def label_printer_model(name: str, configured: str | None = None) -> str | None:
    """The model of a name like "Brother QL-810W", None for other devices,
    e.g. office printers. A TD-2300D model named without its resolution is
    the configured model of either resolution, else the one of 203 dpi."""
    model, told = named(name)
    return configured if model and not told and SHOWN_AS.get(configured) == model else model


def query_network_status(device_specifier: str, default_model: str = 'Unknown',
                         label_printers_only: bool = False) -> dict | None:
    """Status of a network printer: model, loaded labels, why it cannot
    print and whether it prints, over SNMP like Brother's apps ask for it,
    else over IPP. Printers that answer neither only take jobs on port 9100
    and tell nothing about themselves. With label_printers_only, None for
    a device whose IPP model is no label printer. Raises OSError if the
    printer does not answer at all."""
    host = urlsplit(device_specifier).hostname
    key, mac = devices.lock_key(device_specifier), _hardware_address(host)
    if mac and _answered_by.get(key, mac) != mac:
        # Another device took the address: nothing the printer told is kept for it
        devices.forget(device_specifier)
    q = _Query(device_specifier, host, key, mac, time.monotonic())
    # A model the printer told before, also of either resolution where its IPP name tells none
    told = _told_models.get(key)
    try:
        status = _snmp_network_status(q, told or default_model)
        return _ipp_network_status(q, told, default_model, label_printers_only) if status is None else status
    except _AnotherDevice:
        # Known as another device once it answered, it is asked afresh
        devices.forget(device_specifier)
        return query_network_status(device_specifier, default_model, label_printers_only)


def _ipp_network_status(q: _Query, told: str | None, default_model: str, label_printers_only: bool) -> dict | None:
    """Status of a network printer over IPP, see query_network_status. told:
    the model it told before."""
    # Not confirmed as the printer configured, e.g. found by its MAC address, a name of no
    # resolution is the TD-2300D model of 203 dpi, see label_printer_model()
    alike = told or (None if label_printers_only else default_model)
    try:
        attributes = ipp.get_printer_attributes(q.host, IPP_PORT)
    except (ConnectionRefusedError, ipp.IPPError, http.client.HTTPException) as e:
        logger.debug('No IPP status from %s: %s', q.device, e)
        return network_printer(q.device, told or default_model)
    name = str(attributes.get('printer-make-and-model') or '')
    model = label_printer_model(name, alike)
    # Only a name that tells the model, not one of either resolution
    named_model = model if model and named(name)[1] else None
    if model is None:
        if label_printers_only:
            logger.debug('%s is no label printer: %s', q.device, attributes.get('printer-make-and-model'))
            return None
        model = told or default_model
    elif told and model != told:
        # A printer of another model took the address, its name is read without the model told
        _told_models.pop(q.key, None)
        model = label_printer_model(name, None if label_printers_only else default_model)
    status = network_printer(q.device, model)
    status['media_width'], status['media_length'], status['media_type'] = ipp.loaded_media(attributes.get('media-col-ready'))
    status['errors'] = ipp.state_errors(attributes)
    state = attributes.get('printer-state')
    devices.set_state(status, state == ipp.PROCESSING, state == ipp.STOPPED)
    return _kept(q, status, named_model)


def announced(service: dict) -> tuple[str, str] | None:
    """(tcp://<address>[:<port>], model) of a Brother label printer that
    announces itself, None for other devices."""
    txt = service['txt']
    # The name that tells the resolution of a TD-2300D model, if one does
    names = [named(txt.get('usb_mdl') or ''), named(txt.get('ty') or '')]
    model = next((model for model, told in names if model and told), None) or names[0][0] or names[1][0]
    if model is None:
        return None
    # IPP announces its own port, jobs go to the raw port
    port = service['port'] if service['service'].startswith('_pdl-datastream.') else None
    return f"tcp://{service['address']}" + (f':{port}' if port and port != 9100 else ''), model
