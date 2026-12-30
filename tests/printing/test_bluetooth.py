"""Printers found on Bluetooth LE through the kernel's management interface,
against a fake management socket, and the automatic detection listing them."""
import errno
import logging
import socket
import struct
import threading
import time
import types

import pytest

from app.labeldesigner import bluetooth, printer, routes
from app.labeldesigner.bluetooth import _adapters as adapters_on, classic_adapters as classic_adapters_on, le_adapters as le_adapters_on
from app.labeldesigner.drivers import devices, niimbot
from tests.helpers import Arriving, make_client, search_ended

NIIMBOT = bytes.fromhex('e7810a7173ae499d8c15faa9aef0c3f2')[::-1]
B1 = '00:00:5E:00:53:01'
OTHER = '00:00:5E:00:53:02'
# Powered, with Bluetooth LE
ON = 1 << 0 | 1 << 9


def adapter(index):
    return f'00:00:5E:00:53:{0xf0 + index:02X}'


def event(code, index, params=b''):
    return struct.pack('<HHH', code, index, len(params)) + params


def found(address, kind=1, name='', services=(), raw=b'', index=0, rssi=-60):
    """A Device Found event on adapter index, the advertising data with a
    name and services, or raw as it is."""
    data = raw
    if name:
        data += bytes([len(name) + 1, 0x09]) + name.encode()
    if services:
        data += bytes([16 * len(services) + 1, 0x07]) + b''.join(services)
    params = bytes.fromhex(address.replace(':', ''))[::-1] + bytes([kind]) + struct.pack('<bIH', rssi, 0, len(data)) + data
    return event(0x0012, index, params)


class Management:
    """The kernel's management channel as a socket: the controllers given,
    their settings, a search on each that finds the devices given and then
    stops, or that goes on until stopped where endless. start_status for
    all controllers or by index."""

    def __init__(self, devices_found=(), start_status=0, controllers=(0,), settings=None, endless=False):
        self.sent, self.incoming = [], []
        self.devices_found, self.start_status, self.controllers = list(devices_found), start_status, controllers
        self.settings, self.endless = settings or {}, endless

    def __call__(self, family, kind, proto):
        assert (family, kind, proto) == (socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def bind(self, address):
        assert address == (0xffff, 3)

    def fileno(self):
        return -1

    def send(self, data):
        op, index, _ = struct.unpack_from('<HHH', data)
        self.sent.append((op, index, data[6:]))
        if op == 0x0003:
            params = struct.pack('<HBH', op, 0, len(self.controllers)) + struct.pack(f'<{len(self.controllers)}H', *self.controllers)
            self.incoming.append(event(0x0001, 0xffff, params))
        elif op == 0x0004:
            address = bytes.fromhex(adapter(index).replace(':', ''))[::-1]
            info = address + bytes([9]) + struct.pack('<HII', 2, ON, self.settings.get(index, ON)) + bytes(263)
            self.incoming.append(event(0x0001, index, struct.pack('<HB', op, 0) + info))
        elif op == 0x0023:
            status = self.start_status.get(index, 0) if isinstance(self.start_status, dict) else self.start_status
            if status:
                self.incoming.append(event(0x0002, index, struct.pack('<HB', op, status)))
                return len(data)
            self.incoming.append(event(0x0013, index, bytes([data[6], 1])))
            self.incoming.append(event(0x0001, index, struct.pack('<HB', op, 0) + data[6:7]))
            self.incoming.extend(found_ for found_ in self.devices_found if struct.unpack_from('<H', found_, 2)[0] == index)
            if not self.endless:
                self.incoming.append(event(0x0013, index, bytes([data[6], 0])))
        elif op == 0x0024 and self.endless:
            # Stopped a moment later
            self.incoming.append(event(0x0001, index, struct.pack('<HB', op, 0) + data[6:7]))
            self.incoming.append(event(0x0013, index, bytes([data[6], 0])))
        return len(data)

    def recv(self, size):
        return self.incoming.pop(0)


@pytest.fixture
def management(monkeypatch):
    def install(*args, **kwargs):
        fake = Management(*args, **kwargs)
        monkeypatch.setattr(bluetooth.socket, 'socket', fake)
        monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (r if fake.incoming else [], [], []))
        return fake
    return install


def test_devices_on_bluetooth_le_are_found_with_their_names_and_services(management):
    fake = management([found(B1, services=[NIIMBOT]), found(B1, name='B1-TEST0001'), found(OTHER, kind=2)])
    assert bluetooth.discover(1) == [{'address': B1, 'random': False, 'name': 'B1-TEST0001', 'le': True, 'services': [NIIMBOT], 'manufacturer': []},
                                     {'address': OTHER, 'random': True, 'name': '', 'le': True, 'services': [], 'manufacturer': []}]
    # Only LE, public and random addresses, and stopped again
    assert [(op, params) for op, _, params in fake.sent] == [(0x0003, b''), (0x0004, b''), (0x0023, b'\x06'), (0x0024, b'\x06')]


def test_every_adapter_is_searched_and_a_printer_reached_through_the_one_that_heard_it_best(management):
    # The kernel lists the adapter added last first, e.g. one on USB/IP
    # far from the printer
    fake = management([found(B1, name='B1-TEST0001', index=1, rssi=-90), found(B1, name='B1-TEST0001', index=0, rssi=-50),
                       found(OTHER, index=1)], controllers=(1, 0))
    assert {device['address'] for device in bluetooth.discover(1)} == {B1, OTHER}
    assert sorted(index for op, index, _ in fake.sent if op == 0x0023) == [0, 1]
    assert sorted(index for op, index, _ in fake.sent if op == 0x0024) == [0, 1]
    assert (bluetooth.adapter_for(B1), bluetooth.adapter_for(OTHER)) == (adapter(0), adapter(1))


def test_an_adapter_switched_off_or_without_bluetooth_le_is_not_searched(management):
    fake = management([found(B1, name='B1-TEST0001', index=0)], controllers=(2, 1, 0), settings={1: 1 << 9, 2: 1 << 0})
    assert [device['address'] for device in bluetooth.discover(1)] == [B1]
    assert [index for op, index, _ in fake.sent if op == 0x0023] == [0]


def test_an_adapter_refusing_the_search_leaves_the_others(management):
    management([found(B1, name='B1-TEST0001', index=0)], controllers=(1, 0), start_status={1: 0x0a})
    assert [device['address'] for device in bluetooth.discover(1)] == [B1]
    assert bluetooth.adapter_for(B1) == adapter(0)


def test_a_printer_not_heard_by_a_search_is_reached_through_any_adapter(management):
    management([found(OTHER, index=0)])
    bluetooth.discover(1)
    assert bluetooth.adapter_for(B1) == socket.BDADDR_ANY
    # An address as set up, in lower case
    assert bluetooth.adapter_for(OTHER.lower()) == adapter(0)


def test_adapters_on_with_classic_bluetooth_are_read_in_the_order_the_kernel_takes_them(management):
    # Off, Bluetooth LE only, classic Bluetooth switched off
    classic = ON | bluetooth.BR_EDR
    management(controllers=(3, 1, 0, 2, 4), settings={0: classic, 1: classic, 2: bluetooth.BR_EDR, 3: ON, 4: ON})
    assert classic_adapters_on() == [adapter(1), adapter(0)]


def test_a_device_reached_through_an_adapter_is_reached_through_it_by_any_spelling():
    bluetooth.reached('00:00:5e:00:53:01', adapter(1))
    assert bluetooth.adapter_for('00:00:5E:00:53:01') == adapter(1)


def test_adapters_on_with_bluetooth_le_are_read_in_the_order_the_kernel_takes_them(management):
    # Off, classic Bluetooth only, Bluetooth LE switched off
    management(controllers=(3, 1, 0, 2, 4), settings={0: ON, 1: ON | bluetooth.BR_EDR, 2: bluetooth.LOW_ENERGY,
                                                       3: 1 << 0 | bluetooth.BR_EDR, 4: 1 << 0})
    assert le_adapters_on() == [adapter(1), adapter(0)]


def test_adapters_on_with_classic_bluetooth_are_read_again_once_one_is_gone(management, monkeypatch):
    fake = management(settings={0: ON | bluetooth.BR_EDR})
    assert classic_adapters_on() == classic_adapters_on() == [adapter(0)]
    fake.controllers = ()
    assert classic_adapters_on() == [adapter(0)] and adapters_on() == 1
    bluetooth.forget_adapters()
    # Those on Bluetooth LE too
    assert classic_adapters_on() == [] and adapters_on() == 0
    # And after a look
    fake.controllers = (0,)
    monkeypatch.setattr(devices, 'looked', time.monotonic() + 1)
    assert classic_adapters_on(devices.looked) == [adapter(0)]


def refused(*args):
    raise PermissionError(errno.EPERM, 'Operation not permitted')


def test_adapters_that_cannot_be_read_are_told_once_while_they_stay_so(management, monkeypatch, caplog):
    # None on at first, then read again after each look, e.g. once the
    # container lost the right to
    fake = management(controllers=())
    assert classic_adapters_on() == []
    monkeypatch.setattr(bluetooth.socket, 'socket', refused)
    with caplog.at_level(logging.INFO, logger=bluetooth.__name__):
        for _ in range(3):
            assert classic_adapters_on(looked=time.monotonic() + 1) == []
        bluetooth.forget_adapters()
        assert classic_adapters_on() == []
    assert caplog.text.count('cannot be read') == 1
    # Readable again, then not
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    assert classic_adapters_on(looked=time.monotonic() + 1) == []
    monkeypatch.setattr(bluetooth.socket, 'socket', refused)
    with caplog.at_level(logging.INFO, logger=bluetooth.__name__):
        assert classic_adapters_on(looked=time.monotonic() + 1) == []
    assert caplog.text.count('cannot be read') == 2


def test_adapters_that_cannot_be_read_by_two_threads_at_once_are_told_once(monkeypatch, caplog):
    monkeypatch.setattr(bluetooth.socket, 'socket', refused)
    with caplog.at_level(logging.INFO, logger=bluetooth.__name__):
        reading = [threading.Thread(target=classic_adapters_on) for _ in range(2)]
        for thread in reading:
            thread.start()
        for thread in reading:
            thread.join(2)
    assert not any(thread.is_alive() for thread in reading) and caplog.text.count('cannot be read') == 1


class Silent(Management):
    """Opens, but tells nothing."""

    def send(self, data):
        return len(data)


def test_adapters_that_tell_nothing_meanwhile_are_still_told_once_as_unreadable(monkeypatch, caplog):
    silent = Silent()
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: ([], [], []))
    monkeypatch.setattr(bluetooth, 'ADAPTERS_WAIT', 0.01)
    with caplog.at_level(logging.INFO, logger=bluetooth.__name__):
        for socket_ in (refused, silent, refused):
            monkeypatch.setattr(bluetooth.socket, 'socket', socket_)
            assert classic_adapters_on(looked=time.monotonic() + 1) == []
    assert caplog.text.count('cannot be read') == 1


class LookedMeanwhile(Management):
    """The label designer looks for printers while the adapters are read."""

    def send(self, data):
        if struct.unpack_from('<H', data)[0] == 0x0004:
            self.looked = time.monotonic()
        return super().send(data)


def test_adapters_read_while_the_label_designer_looked_are_read_again(monkeypatch):
    fake = LookedMeanwhile(settings={0: ON | bluetooth.BR_EDR})
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (r if fake.incoming else [], [], []))
    assert classic_adapters_on() == classic_adapters_on(fake.looked) == [adapter(0)]
    assert len([op for op, _, _ in fake.sent if op == 0x0003]) == 2


class ReadLaterMeanwhile(Management):
    """Another thread reads the adapters while these are read, and is done first."""

    def send(self, data):
        if struct.unpack_from('<H', data)[0] == 0x0004:
            bluetooth._read = self.later = (time.monotonic(), time.monotonic() + 60, {})
        return super().send(data)


def test_adapters_read_are_not_kept_over_those_another_thread_began_reading_later(monkeypatch):
    fake = ReadLaterMeanwhile(settings={0: ON | bluetooth.BR_EDR})
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (r if fake.incoming else [], [], []))
    assert classic_adapters_on() == [adapter(0)] and bluetooth._read is fake.later


class ForgottenMeanwhile(Management):
    """An adapter is gone while these are read."""

    def send(self, data):
        if struct.unpack_from('<H', data)[0] == 0x0004:
            bluetooth.forget_adapters()
        return super().send(data)


def test_adapters_read_while_they_were_forgotten_are_not_kept(monkeypatch):
    fake = ForgottenMeanwhile(settings={0: ON | bluetooth.BR_EDR})
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (r if fake.incoming else [], [], []))
    # Told, but read again by the next one
    assert classic_adapters_on() == [adapter(0)] and classic_adapters_on() == [adapter(0)]
    assert len([op for op, _, _ in fake.sent if op == 0x0003]) == 2


class SlowAdapter(Management):
    """Tells what adapter 1 is too late."""

    def send(self, data):
        op, index, _ = struct.unpack_from('<HHH', data)
        if op == 0x0004 and index == 1:
            self.sent.append((op, index, data[6:]))
            return len(data)
        return super().send(data)


def test_adapters_one_of_which_did_not_tell_what_it_is_are_read_again_soon(monkeypatch):
    fake = SlowAdapter(controllers=(1, 0), settings={0: ON | bluetooth.BR_EDR, 1: ON | bluetooth.BR_EDR})
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (r if fake.incoming else [], [], []))
    monkeypatch.setattr(bluetooth, 'ADAPTERS_WAIT', 0.05)
    # Also right after a look
    looked = time.monotonic()
    assert classic_adapters_on(looked) == classic_adapters_on(looked) == [adapter(0)]
    assert len([op for op, _, _ in fake.sent if op == 0x0003]) == 1
    clock = time.monotonic() + bluetooth.PARTLY_KEPT
    monkeypatch.setattr(bluetooth.time, 'monotonic', lambda: clock)
    assert classic_adapters_on() == [adapter(0)]
    assert len([op for op, _, _ in fake.sent if op == 0x0003]) == 2


def test_adapters_on_with_classic_bluetooth_are_none_where_they_cannot_be_read(monkeypatch):
    monkeypatch.setattr(bluetooth.socket, 'socket', refused)
    assert classic_adapters_on() == []


def test_a_printer_not_heard_again_keeps_its_adapter(management):
    management([found(B1, name='B1-TEST0001', index=1)], controllers=(1,))
    bluetooth.discover(1)
    management([found(OTHER, index=0)])
    bluetooth.discover(1)
    assert bluetooth.adapter_for(B1) == adapter(1)


def test_a_malformed_advertisement_of_another_device_still_finds_the_b1(management):
    # Any device nearby may advertise anything: a field running past its
    # data, an event too short for its header
    management([found(OTHER, raw=b'\x02\x01\x06\x02'), event(0x0012, 0, b'\x01\x02\x03'), found(B1, name='B1-TEST0001')])
    assert {device['address']: device['name'] for device in bluetooth.discover(1)} == {OTHER: '', B1: 'B1-TEST0001'}


def test_devices_are_found_with_their_manufacturer_data(management):
    # With the company ID in front, as advertised
    data = bytes.fromhex('0102030459')
    management([found(B1, name='MX06', raw=bytes([len(data) + 1, 0xff]) + data), found(B1, name='MX06')])
    assert bluetooth.discover(1)[0]['manufacturer'] == [data]


@pytest.mark.parametrize('kwargs', [{'start_status': 0x14}, {'controllers': ()}])
def test_no_search_finds_nothing(management, kwargs):
    # Without the right to control the adapter, or without one
    management([found(B1, name='B1-TEST0001')], **kwargs)
    assert bluetooth.discover(1) == []


def test_no_bluetooth_finds_nothing(monkeypatch):
    def unsupported(*args):
        raise OSError(errno.EAFNOSUPPORT, 'Address family not supported by protocol')
    monkeypatch.setattr(bluetooth.socket, 'socket', unsupported)
    assert bluetooth.discover(1) == []


@pytest.mark.parametrize('device, printer_', [
    ({'address': B1, 'name': 'B1-TEST0001', 'le': True, 'services': []}, (f'bt://{B1}', 'Niimbot/B1')),
    ({'address': B1, 'name': '', 'le': True, 'services': [NIIMBOT]}, (f'bt://{B1}', 'Niimbot/B1')),
    ({'address': B1, 'name': 'D110-TEST0001', 'le': True, 'services': [NIIMBOT]}, (f'bt://{B1}', 'Niimbot/D110')),
    # Not a model Labelburg prints on
    ({'address': B1, 'name': 'A8-TEST0001', 'le': True, 'services': [NIIMBOT]}, None),
    ({'address': OTHER, 'name': 'Phone', 'le': True, 'services': []}, None),
    ({'address': OTHER, 'name': 'B1 Speaker', 'le': True, 'services': []}, None),
])
def test_a_niimbot_b1_is_known_by_its_name_or_its_service(device, printer_):
    assert niimbot.DRIVER.found_on_bluetooth(device) == printer_


@pytest.fixture
def detecting(tmp_path, monkeypatch):
    """The automatic detection with a B1 nearby on Bluetooth, which answers
    its status queries."""
    searches, release = [], threading.Event()
    release.set()

    def discover(timeout, classic=False):
        searches.append(timeout)
        release.wait(5)
        return [{'address': B1, 'name': 'B1-TEST0001', 'le': True, 'services': [NIIMBOT]}]
    monkeypatch.setattr(printer, 'BLUETOOTH_DISCOVERY', True)
    monkeypatch.setattr(printer.bluetooth, 'discover', discover)
    monkeypatch.setattr(printer, '_bluetooth', {})
    monkeypatch.setattr(printer, '_bluetooth_searched', None)
    monkeypatch.setattr(printer, '_last_scan_ts', 0)
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: ([], []))
    monkeypatch.setattr(devices, 'looked', 0.0)
    monkeypatch.setattr(niimbot.DRIVER, 'status', lambda device, model, unconfirmed=False: {
        'errors': [], 'path': device, 'model': model, 'status_type': 'Reply to status request'})
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = '?'
    return client, searches, release


def _listed(client):
    data = client.get('/labeldesigner/api/printer_status').get_json()
    return [(p['path'], p['model']) for p in data['printers'] if p['path'] != 'simulation'], data.get('searching')


def _searched(client):
    search_ended(started=True)
    printer._last_scan_ts = 0


def test_detection_lists_a_b1_found_on_bluetooth(detecting):
    client, searches, release = detecting
    release.clear()
    # Searched in the background, which the status tells
    assert _listed(client) == ([], True)
    release.set()
    _searched(client)
    assert _listed(client) == ([(f'bt://{B1}', 'Niimbot/B1')], False)
    assert searches == [printer.BLUETOOTH_SEARCH]


def test_status_query_that_waited_for_a_detection_lists_a_printer_found_on_bluetooth_meanwhile(detecting, monkeypatch):
    # Found after that detection asked the printers on Bluetooth, before the query got its turn
    client, searches, release = detecting
    release.clear()
    inside, go_on = threading.Event(), threading.Event()

    def found(listed):
        inside.set()
        go_on.wait(5)
        return [], []
    monkeypatch.setattr(devices, 'found_usb_printers', found)
    arriving = Arriving()
    monkeypatch.setattr(printer, '_detecting', arriving)
    told = {}

    def asked(name):
        told[name] = _listed(client.application.test_client())[0]
    first, second = threading.Thread(target=asked, args=('first',)), threading.Thread(target=asked, args=('second',))
    first.start()
    assert inside.wait(5)
    second.start()
    assert arriving.came.acquire(timeout=5) and arriving.came.acquire(timeout=5)
    release.set()
    search_ended(started=True)
    go_on.set()
    first.join(5)
    second.join(5)
    assert told == {'first': [], 'second': [(f'bt://{B1}', 'Niimbot/B1')]}


def _search_ending(monkeypatch, before: bool) -> list:
    """printer._bluetooth_printers() of a detection, a search on Bluetooth
    ending the first time just before or just after it takes the printers
    found; with each detection."""
    monkeypatch.setattr(printer, '_bluetooth_searched', time.monotonic())
    found, ended, detected = printer._bluetooth_printers, [], []

    def taken(*args):
        if before and not ended:
            ended.append(printer._search_bluetooth())
        printers = found(*args)
        if not ended:
            ended.append(printer._search_bluetooth())
        return printers
    monkeypatch.setattr(printer, '_bluetooth_printers', taken)
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: detected.append(1) or ([], []))
    return detected


def test_printer_found_on_bluetooth_as_a_detection_began_is_listed_by_the_next_status_query(detecting, monkeypatch):
    # The search ended after the detection took the printers found, which lists none
    client, *_ = detecting
    _search_ending(monkeypatch, before=False)
    assert _listed(client)[0] == []
    assert _listed(client)[0] == [(f'bt://{B1}', 'Niimbot/B1')]


def test_printer_found_on_bluetooth_before_a_detection_took_them_is_not_detected_again(detecting, monkeypatch):
    # That detection lists it, the next status query takes it from there
    client, *_ = detecting
    detected = _search_ending(monkeypatch, before=True)
    assert _listed(client)[0] == [(f'bt://{B1}', 'Niimbot/B1')]
    assert _listed(client)[0] == [(f'bt://{B1}', 'Niimbot/B1')]
    assert len(detected) == 1


def test_a_search_on_bluetooth_a_test_left_running_is_waited_for(monkeypatch):
    # search_ended() waits until it ended, as no_known_printers does after each test
    go_on, ended = threading.Event(), threading.Event()

    def search():
        go_on.wait(5)
        ended.set()
    thread = threading.Thread(target=search, daemon=True)
    monkeypatch.setattr(printer, '_bluetooth_thread', thread)
    thread.start()
    timer = threading.Timer(0.2, go_on.set)
    timer.start()
    try:
        search_ended()
        assert ended.is_set()
    finally:
        timer.cancel()
        go_on.set()
        thread.join(5)


def test_bluetooth_is_searched_again_only_when_looking_for_printers(detecting, monkeypatch):
    client, searches, release = detecting
    monkeypatch.setattr(printer, 'BLUETOOTH_INTERVAL', 0)
    _listed(client)
    _searched(client)
    _listed(client)
    assert len(searches) == 1
    client.get('/labeldesigner/api/printer_status?look=1')
    _searched(client)
    assert len(searches) == 2


def test_bluetooth_is_searched_at_most_every_minute(detecting):
    client, searches, release = detecting
    _listed(client)
    _searched(client)
    client.get('/labeldesigner/api/printer_status?look=1')
    assert len(searches) == 1


def test_a_b1_found_stays_listed_when_it_no_longer_advertises(detecting, monkeypatch):
    # Connected, a B1 stops advertising
    client, searches, release = detecting
    monkeypatch.setattr(printer, 'BLUETOOTH_INTERVAL', 0)
    _listed(client)
    _searched(client)
    monkeypatch.setattr(printer.bluetooth, 'discover', lambda timeout, classic=False: [])
    client.get('/labeldesigner/api/printer_status?look=1')
    _searched(client)
    assert _listed(client)[0] == [(f'bt://{B1}', 'Niimbot/B1')]


@pytest.mark.parametrize('look, searched', [('auto', 1), ('load', 2), ('1', 2)])
def test_bluetooth_is_searched_again_as_the_label_designer_loads_not_as_its_list_opens(detecting, monkeypatch, look, searched):
    client, searches, release = detecting
    monkeypatch.setattr(printer, 'BLUETOOTH_INTERVAL', 0)
    _listed(client)
    _searched(client)
    client.get(f'/labeldesigner/api/printer_status?look={look}')
    _searched(client)
    assert len(searches) == searched


def test_no_bluetooth_search_without_automatic_detection(detecting):
    client, searches, release = detecting
    client.application.config['PRINTER_PRINTER'] = 'simulation'
    client.get('/labeldesigner/api/printer_status?look=1')
    assert searches == []


def test_the_search_lists_a_b1_and_a_cat_printer_but_not_one_of_another_protocol(management, monkeypatch):
    gb01, mx06 = '00:00:5E:00:53:03', '00:00:5E:00:53:04'
    other = bytes.fromhex('0102030459')
    management([found(B1, name='B1-TEST0001', services=[NIIMBOT]), found(gb01, kind=2, name='GB01'),
                found(mx06, name='MX06', raw=bytes([len(other) + 1, 0xff]) + other)])
    monkeypatch.setattr(printer, '_bluetooth', {})
    printer._search_bluetooth()
    assert printer._bluetooth == {f'bt://{B1}': 'Niimbot/B1', f'bt://{gb01}': 'Cat/GB01'}
    # Each is connected with the address it was found with
    assert (bluetooth.random_address(B1), bluetooth.random_address(gb01)) == (False, True)


def test_the_kind_of_address_is_kept_of_the_printers_a_search_lists_only(management, monkeypatch):
    # Phones and beacons change their random addresses: they are not kept
    gb01 = '00:00:5E:00:53:03'
    management([found(B1, name='B1-TEST0001'), found(gb01, kind=2, name='GB01'), found(OTHER, kind=2)])
    monkeypatch.setattr(printer, '_bluetooth', {})
    printer._search_bluetooth()
    assert [bluetooth.random_address(address) for address in (B1, gb01.lower(), OTHER)] == [False, True, None]
    bluetooth.discover(1)
    assert bluetooth.random_address(OTHER) is None


def test_the_search_for_a_printer_no_search_heard_tells_its_kind_of_address(management, monkeypatch):
    # e.g. a cat printer named in PRINTERS, on a computer with two adapters,
    # not that of the others it hears
    monkeypatch.setattr(bluetooth, '_adapters', adapters_on)
    management([found(OTHER, kind=2, index=1), found(B1, kind=2, index=1)], controllers=(1, 0))
    assert bluetooth.adapter_reaching(OTHER) == adapter(1)
    assert (bluetooth.random_address(OTHER), bluetooth.random_address(B1)) == (True, None)


def test_a_look_as_the_list_of_printers_opens_is_one_a_minute_for_all(tmp_path, monkeypatch):
    # The label designer looks as its list of printers opens, in any tab or
    # browser: looking for a printer that is off keeps the radio busy
    monkeypatch.setattr(devices, 'looked', 0.0)
    looks, look_again = [], routes.look_again
    monkeypatch.setattr(routes, 'look_again', lambda mode: looks.append(look_again(mode)))
    client = make_client(tmp_path, empty_repo=True)
    for look in ('auto', 'auto', '1', 'auto'):
        client.get(f'/labeldesigner/api/printer_status?look={look}')
    assert looks.count(True) == 2
    monkeypatch.setattr(devices, 'retried', devices.retried - devices.LOOK_AUTO)
    client.get('/labeldesigner/api/printer_status?look=auto')
    assert looks.count(True) == 3


@pytest.mark.parametrize('before, looks', [('1', False), ('load', False), ('auto', True)])
def test_the_label_designer_loaded_looks_unless_anyone_looked_on_bluetooth_within_a_minute(before, looks):
    devices.look_again(before)
    assert devices.look_again('load') is looks


def test_a_look_as_the_list_of_printers_opens_makes_no_printer_that_connects_give_way():
    # It does not search Bluetooth, which paging would end
    with devices.giving_way(f'bt://{B1}/1'):
        devices.look_again('auto')
        assert not devices.wanted()


def test_a_look_as_the_list_of_printers_opens_does_not_wait_for_printers_to_give_way():
    with devices.giving_way(f'bt://{B1}/1'):
        began = time.monotonic()
        devices.look_again('auto')
        assert time.monotonic() - began < devices.GIVING_WAY / 2


def test_looks_as_lists_of_printers_open_at_once_are_one(monkeypatch):
    # e.g. the tabs of a browser restored together
    class Slow:
        """A lock taken a while after it is asked for"""
        lock = threading.Lock()

        def __enter__(self):
            time.sleep(0.05)
            self.lock.acquire()

        def __exit__(self, *raised):
            self.lock.release()
    monkeypatch.setattr(devices, '_waits', Slow())
    together, looks = threading.Barrier(4), []

    def opened():
        together.wait()
        looks.append(devices.look_again('auto'))
    opening = [threading.Thread(target=opened) for _ in range(4)]
    for thread in opening:
        thread.start()
    for thread in opening:
        thread.join(5)
    assert sorted(looks) == [False, False, False, True]


def test_a_printer_noted_as_a_look_moves_the_others_is_kept(monkeypatch):
    # By a status query meanwhile, see devices.note_answer()
    error, noting = OSError(errno.EHOSTDOWN, 'Host is down'), []

    class Moved(dict):
        def clear(self):
            thread = threading.Thread(target=devices.note_answer, args=(f'bt://{OTHER}/1', error))
            thread.start()
            thread.join(0.2)
            noting.append(thread)
            super().clear()
    monkeypatch.setattr(devices, '_unanswered', Moved({devices.lock_key(f'bt://{B1}/1'): (error, 0.0)}))
    devices.look_again('auto')
    noting[0].join(5)
    assert devices.unanswered_before(f'bt://{OTHER}/1') is error


def test_printers_that_did_not_answer_are_left_alone_through_a_second_look(monkeypatch):
    # Paging one would end the search of classic Bluetooth the first look
    # started, see devices.unanswered_when_looked()
    monkeypatch.setattr(devices, 'looked', 0.0)
    monkeypatch.setattr(devices, 'asked_to_look', 0.0)
    device, error = 'bt://00:00:5E:00:53:01/1', OSError(errno.EHOSTDOWN, 'Host is down')
    devices.note_answer(device, error)
    devices.look_again('auto')
    devices.look_again()
    assert devices.unanswered_when_looked(device) is error
    devices.note_answer(device)
    assert devices.unanswered_when_looked(device) is None


@pytest.fixture
def two_adapters(monkeypatch):
    """Two adapters, a search that takes a while and hears the B1 on the
    first, the timeouts it was given. Its event is set as it begins."""
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)
    searches = types.SimpleNamespace(timeouts=[], began=threading.Event())

    def searching(timeout, classic):
        searches.timeouts.append(timeout)
        searches.began.set()
        time.sleep(0.3)
        bluetooth.heard_by[B1] = adapter(0)
        return [], True
    monkeypatch.setattr(bluetooth, '_discover', searching)
    return searches


def test_printers_no_search_heard_connected_at_once_share_one_search(two_adapters):
    # e.g. two status queries at once: the kernel refuses a second search
    reached = []
    connecting = [threading.Thread(target=lambda: reached.append(bluetooth.adapter_reaching(B1))) for _ in range(2)]
    for thread in connecting:
        thread.start()
    for thread in connecting:
        thread.join(5)
    assert (two_adapters.timeouts, reached) == ([bluetooth.FIND_WAIT], [adapter(0)] * 2)


def test_printer_no_search_heard_is_reached_after_the_search_that_runs(two_adapters):
    # e.g. the label designer looks for printers meanwhile
    looking = threading.Thread(target=lambda: bluetooth.discover(5, classic=True))
    looking.start()
    assert two_adapters.began.wait(5)
    assert bluetooth.adapter_reaching(B1) == adapter(0)
    looking.join(5)
    assert two_adapters.timeouts == [5]


def test_a_search_ends_once_the_adapters_stopped_searching(management):
    # Linux fails a connection on Bluetooth LE set up before
    fake = management([found(B1, index=0)], endless=True)
    assert [device['address'] for device in bluetooth.discover(0.2)] == [B1]
    assert fake.incoming == []


@pytest.mark.parametrize('settings, on', [({}, 3), ({1: 1 << 9, 2: 1 << 0}, 1)])
def test_only_adapters_on_with_bluetooth_le_are_counted(management, settings, on):
    # The others are not searched either
    management(controllers=(2, 1, 0), settings=settings)
    assert adapters_on() == on


def test_adapters_that_cannot_be_read_are_none_and_told(monkeypatch, caplog):
    # e.g. without the right to control them, outside a privileged container
    def refused(*args):
        raise PermissionError(errno.EPERM, 'Operation not permitted')
    monkeypatch.setattr(bluetooth.socket, 'socket', refused)
    with caplog.at_level(logging.INFO, logger=bluetooth.__name__):
        assert adapters_on() == 0
    assert 'The Bluetooth adapters cannot be read: [Errno 1] Operation not permitted' in caplog.text


def test_a_search_without_an_adapter_on_ends_at_once(management, monkeypatch):
    # Not after its timeout: e.g. a classic search held devices.classic_search
    fake = management(controllers=(0,), settings={0: 0})
    waits = []
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: waits.append(t) or (r if fake.incoming else [], [], []))
    assert bluetooth.discover(5, classic=True) == []
    assert max(waits) <= bluetooth.ADAPTERS_WAIT and not [op for op, _, _ in fake.sent if op == 0x0023]


def test_a_search_that_runs_is_not_waited_for_where_told_so(two_adapters):
    # e.g. by a connection in the printer's lock
    with bluetooth._searching:
        assert bluetooth.adapter_reaching(B1, wait=0) == socket.BDADDR_ANY
    assert two_adapters.timeouts == []


def test_adapters_are_counted_again_only_after_a_while_or_a_look(management, monkeypatch, caplog):
    fake = management(controllers=(1, 0))
    assert (adapters_on(), adapters_on()) == (2, 2)
    assert len([op for op, _, _ in fake.sent if op == 0x0003]) == 1
    assert adapters_on(looked=time.monotonic() + 1) == 2
    assert len([op for op, _, _ in fake.sent if op == 0x0003]) == 2
    # Told once while kept, not at each status query
    monkeypatch.setattr(bluetooth, '_read', None)
    monkeypatch.setattr(bluetooth.socket, 'socket', lambda *args: (_ for _ in ()).throw(PermissionError(errno.EPERM, 'Operation not permitted')))
    with caplog.at_level(logging.INFO, logger=bluetooth.__name__):
        assert (adapters_on(), adapters_on()) == (0, 0)
    assert caplog.text.count('cannot be read') == 1


class ShortIndexList(Management):
    """Tells more controllers than its index list holds."""

    def send(self, data):
        if struct.unpack_from('<H', data)[0] == 0x0003:
            self.incoming.append(event(0x0001, 0xffff, struct.pack('<HBH', 0x0003, 0, 5) + struct.pack('<H', 0)))
            return len(data)
        return super().send(data)


def test_adapters_that_tell_too_little_are_none(monkeypatch):
    fake = ShortIndexList()
    monkeypatch.setattr(bluetooth.socket, 'socket', fake)
    monkeypatch.setattr(bluetooth.select, 'select', lambda r, w, x, t=None: (r if fake.incoming else [], [], []))
    assert adapters_on() == 0


def test_a_printer_whose_search_was_refused_is_searched_for_again_a_while_later(management, monkeypatch):
    # Not at each status query while another program keeps searching
    monkeypatch.setattr(bluetooth, '_adapters', adapters_on)
    monkeypatch.setattr(bluetooth, 'REFUSED_AGAIN', 0.2)
    fake = management(controllers=(1, 0), start_status=0x0a)
    for _ in range(2):
        bluetooth.adapter_reaching(B1)
    assert len([op for op, _, _ in fake.sent if op == 0x0023]) == 2
    time.sleep(0.3)
    bluetooth.adapter_reaching(B1)
    assert len([op for op, _, _ in fake.sent if op == 0x0023]) == 4


@pytest.mark.parametrize('timeout', [5, 15])
def test_a_search_of_classic_bluetooth_tells_when_it_ends_at_the_latest(monkeypatch, timeout):
    # Resolving names after CLASSIC_SEARCH, also one asked for longer
    told = []
    monkeypatch.setattr(bluetooth, '_discover', lambda timeout, classic: (told.append(bluetooth.classic_ends - time.monotonic()), ([], True))[1])
    bluetooth.discover(timeout, classic=True)
    longest = 2 * bluetooth.ADAPTERS_WAIT + max(timeout, bluetooth.CLASSIC_SEARCH) + bluetooth.NAME_WAIT
    assert longest - 0.5 < told[0] <= longest and bluetooth.classic_ends is None
