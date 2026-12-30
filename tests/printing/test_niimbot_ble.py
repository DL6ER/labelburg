"""The Niimbot B1 on Bluetooth LE: the attribute protocol on L2CAP channel 4,
Niimbot's packets written to one characteristic and answered as its
notifications, against a fake B1 in place of the kernel's socket."""
import errno
import logging
import os
import socket
import struct
import threading
import time

import pytest

from app.labeldesigner import bluetooth, printer
from app.labeldesigner.drivers import base, devices, niimbot, transports
from app.labeldesigner.drivers.niimbot import protocol
from tests.helpers import closed, closing_soon, connecting_meanwhile, make_client, outcome, within
from tests.printing.test_niimbot import B1_CLOSED, B1_REPLIES, REPLIES, TEXT, FakePrinter

MAC = '00:00:5E:00:53:01'
DEVICE = f'bt://{MAC}'
STATUS = '/labeldesigner/api/printer_status'
# The characteristic Niimbot's packets go through, as the attribute protocol
# writes a 128-bit UUID
NIIMBOT = bytes.fromhex('bef8d6c99c214c9eb632bd58c1009f9f')[::-1]


def uuid16(value):
    return struct.pack('<H', value)


# Always ready to be written
TOLD = open(os.devnull, 'wb')
# Hung up, as the socket of a connection the kernel tells dropped
HUNG_UP, _ = os.pipe()
os.close(_)


class LePrinter:
    """A B1 as a raw ATT socket reaches it: it asks for the MTU first, as
    the real one did, lists its characteristics, and answers what is written
    to the Niimbot characteristic with notifications once they are on."""

    def __init__(self, printer, value=0x0019, mtu=240):
        self.printer, self.value, self.mtu = printer, value, mtu
        # Declarations as the real one lists them: 16-bit UUIDs first
        self.declarations = [(0x0002, 0x20, 0x0003, uuid16(0x2a05)), (0x0006, 0x02, 0x0007, uuid16(0x2a00)),
                             (0x0008, 0x02, 0x0009, uuid16(0x2a01)),
                             (0x000d, 0x12, 0x000e, bytes(range(16))),
                             (value - 1, 0x1e, value, NIIMBOT)]
        self.made, self.addresses, self.sent = [], [], []
        # dropped: sends fail, nothing comes; hung_up: the kernel tells so;
        # rebooted: what is sent goes nowhere until a read finds the link
        # timed out, see test_niimbot.Rebooted
        self.fail, self.closed, self.dropped, self.hung_up, self.tries = None, 0, False, False, 0
        self.rebooted = False
        # Errors of the next connects, one each; adapters bound to in turn,
        # those out of the printer's reach
        self.failures, self.bounds, self.unreached = [], [], set()

    def __call__(self, family, kind, proto):
        # In place of socket.socket
        self.made.append((family, kind, proto))
        return self

    def bind(self, address):
        self.bound = address
        self.bounds.append(address[0])

    def connect(self, address):
        self.tries += 1
        if self.failures:
            code = self.failures.pop(0)
            raise OSError(code, os.strerror(code))
        if self.fail == 'timeout' or self.bound[0] in self.unreached:
            raise socket.timeout('timed out')
        if self.fail:
            raise OSError(self.fail, 'Host is down')
        self.addresses.append(address)
        self.dropped = self.hung_up = self.rebooted = False
        self.incoming = [bytes([0x02]) + struct.pack('<H', self.mtu)]
        self.notifying, self.stream = False, b''

    def connect_ex(self, address):
        # As a printer asked again is connected, see transports.connect()
        try:
            self.connect(address)
            self.told = 0
        except OSError as e:
            self.told = e.errno or errno.ETIMEDOUT
        return errno.EINPROGRESS

    def getsockopt(self, level, option):
        return self.told

    def fileno(self):
        # Told at once
        return HUNG_UP if self.hung_up else TOLD.fileno()

    def settimeout(self, timeout):
        pass

    def gettimeout(self):
        return transports.CONNECT_WAIT

    def setblocking(self, flag):
        pass

    def close(self):
        self.closed += 1

    def send(self, pdu):
        if self.dropped:
            raise OSError(errno.ENOTCONN, 'Transport endpoint is not connected')
        if self.rebooted:
            return len(pdu)
        assert len(pdu) <= self.mtu
        self.sent.append(pdu)
        op = pdu[0]
        if op == 0x02:
            self.incoming.append(bytes([0x03]) + struct.pack('<H', self.mtu))
        elif op == 0x08:
            start, end, kind = struct.unpack_from('<HHH', pdu, 1)
            found = [d for d in self.declarations if start <= d[0] <= end] if kind == 0x2803 else []
            if not found:
                self.incoming.append(bytes([0x01, 0x08]) + struct.pack('<H', start) + b'\x0a')
            else:
                # Entries of one length per answer
                size = len(found[0][3])
                entries = [struct.pack('<HBH', h, p, v) + u for h, p, v, u in found if len(u) == size]
                n = len(entries[0])
                entries = entries[:(self.mtu - 2) // n]
                self.incoming.append(bytes([0x09, n]) + b''.join(entries))
        elif op == 0x04:
            start, end = struct.unpack_from('<HH', pdu, 1)
            if start <= self.value + 1 <= end:
                self.incoming.append(bytes([0x05, 0x01]) + struct.pack('<H', self.value + 1) + uuid16(0x2902))
            else:
                self.incoming.append(bytes([0x01, 0x04]) + struct.pack('<H', start) + b'\x0a')
        elif op == 0x12:
            handle, on = struct.unpack_from('<HH', pdu, 1)
            assert handle == self.value + 1
            self.notifying = on == 1
            self.incoming.append(bytes([0x13]))
        elif op == 0x52:
            handle = struct.unpack_from('<H', pdu, 1)[0]
            assert handle == self.value
            self.stream += pdu[3:]
            found, self.stream = protocol.parse(self.stream)
            for command, data in found:
                self.printer._take(protocol.packet(command, data))
            answer, self.printer.pending = self.printer.pending, b''
            while self.notifying and answer:
                piece, answer = answer[:self.mtu - 3], answer[self.mtu - 3:]
                self.incoming.append(bytes([0x1b]) + struct.pack('<H', self.value) + piece)
        return len(pdu)

    def recv(self, size):
        if self.rebooted:
            self.dropped = True
            raise TimeoutError(errno.ETIMEDOUT, 'Connection timed out')
        if self.dropped:
            return b''
        if not self.incoming:
            raise socket.timeout('timed out')
        return self.incoming.pop(0)


@pytest.fixture(autouse=True)
def answered(monkeypatch):
    monkeypatch.setattr(transports, '_kept', {})
    monkeypatch.setattr(devices, '_unanswered', {})
    monkeypatch.setattr(devices, 'status_cache', {})
    monkeypatch.setattr(niimbot, '_no_serial', set())
    monkeypatch.setattr(niimbot, '_owed', {})
    monkeypatch.setattr(niimbot, '_told_models', {})
    monkeypatch.setattr(niimbot, '_told_ids', {})
    monkeypatch.setattr(niimbot, '_to_ask', set())
    monkeypatch.setattr(devices, 'looked', 0.0)
    monkeypatch.setattr(protocol, 'PAGE_POLL', 0.01)


@pytest.fixture
def le(monkeypatch):
    peer = LePrinter(FakePrinter())
    monkeypatch.setattr(protocol.socket, 'socket', peer)
    return peer


@pytest.fixture
def b1(tmp_path, monkeypatch):
    # Its settings are kept in a folder of its own
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['PRINTER_PRINTER'] = DEVICE
    client.application.config['PRINTER_MODEL'] = 'Niimbot/B1'
    for command, reply in B1_REPLIES.items():
        monkeypatch.setitem(REPLIES, command, reply)
    return client


def test_b1_on_bluetooth_answers_over_bluetooth_le(b1, le):
    printer_ = b1.get(STATUS).get_json()['printers'][0]
    assert (printer_['errors'], printer_['roll'], printer_['battery']) == ([], 'PZ1G221322004205', 100)
    assert le.made == [(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)]
    assert le.addresses == [(MAC, 0, 4, socket.BDADDR_LE_PUBLIC)]
    # Asked without a beep, the label designer follows it closely
    assert printer_['follow'] is True


@pytest.mark.parametrize('heard_by, adapter', [({}, socket.BDADDR_ANY), ({MAC: '00:00:5E:00:53:F0'}, '00:00:5E:00:53:F0')])
def test_b1_is_reached_through_the_adapter_that_heard_it(b1, le, monkeypatch, heard_by, adapter):
    # Any adapter where no search heard it, e.g. set up by its address
    monkeypatch.setattr(bluetooth, 'heard_by', heard_by)
    b1.get(STATUS)
    assert le.bound == (adapter, 0, 4, socket.BDADDR_LE_PUBLIC)


@pytest.mark.parametrize('adapters', [1, 2])
def test_b1_no_search_heard_is_searched_for_where_there_is_more_than_one_adapter(b1, le, monkeypatch, adapters):
    # Linux takes any adapter, e.g. one on USB/IP out of the B1's reach
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: adapters)
    searches = []

    def searched(timeout, classic):
        searches.append(classic)
        bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
        return [], True
    monkeypatch.setattr(bluetooth, '_discover', searched)
    b1.get(STATUS)
    adapter = '00:00:5E:00:53:F1' if adapters > 1 else socket.BDADDR_ANY
    assert (searches, le.bound) == ([False] * (adapters - 1), (adapter, 0, 4, socket.BDADDR_LE_PUBLIC))


def test_b1_no_search_heard_is_searched_for_once_until_the_label_designer_looks_again(le, monkeypatch):
    # e.g. one that is off, asked again every 10 s while it is followed
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)
    searches = []
    monkeypatch.setattr(bluetooth, '_discover', lambda timeout, classic: (searches.append(timeout), ([], True))[1])
    le.fail = errno.EHOSTDOWN
    for looks in (False, False, True):
        if looks:
            devices.look_again()
        with pytest.raises(OSError):
            transports.kept_le(DEVICE, NIIMBOT, error=protocol.NiimbotError, no_answer=protocol.NoAnswer)
    assert (le.tries, len(searches)) == (3, 2)


def kept_b1():
    transports.release(DEVICE, transports.kept_le(DEVICE, NIIMBOT, error=protocol.NiimbotError, no_answer=protocol.NoAnswer))


def test_b1_is_connected_once_a_search_of_classic_bluetooth_ended_that_began_as_it_was_searched_for(le, monkeypatch):
    # e.g. the label designer's, which waited for that search
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)

    def searched(timeout, classic):
        bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
        devices.classic_search.set()
        return [], True
    monkeypatch.setattr(bluetooth, '_discover', searched)
    kept = threading.Thread(target=kept_b1, daemon=True)
    try:
        kept.start()
        time.sleep(0.5)
        assert le.tries == 0
    finally:
        devices.classic_search.clear()
    kept.join(5)
    assert le.tries == 1


def test_b1_waits_for_a_search_of_classic_bluetooth_until_the_end_it_told(le, monkeypatch):
    # First as long as one that waits for another search, see search_seconds()
    monkeypatch.setattr(bluetooth, 'ADAPTERS_WAIT', 0.1)
    monkeypatch.setattr(bluetooth, 'CLASSIC_SEARCH', 0.2)
    monkeypatch.setattr(bluetooth, 'NAME_WAIT', 0.2)
    monkeypatch.setattr(transports, 'SEARCH_ENDS', 0.1)
    devices.classic_search.set()
    kept = threading.Thread(target=kept_b1, daemon=True)
    try:
        kept.start()
        time.sleep(0.4)
        monkeypatch.setattr(bluetooth, 'classic_ends', time.monotonic() + 1.2)
        time.sleep(1.0)
        assert le.tries == 0
    finally:
        devices.classic_search.clear()
    kept.join(5)
    assert le.tries == 1


def test_b1_kept_connected_is_asked_without_waiting_for_a_search(le, monkeypatch):
    # Its connection is taken again, none is set up
    transports.release(DEVICE, transports.kept_le(DEVICE, NIIMBOT, error=protocol.NiimbotError, no_answer=protocol.NoAnswer))
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)
    monkeypatch.setattr(bluetooth, '_discover', lambda timeout, classic: pytest.fail('searched'))
    devices.classic_search.set()
    try:
        within(1, lambda: transports.ready_le(DEVICE))
    finally:
        devices.classic_search.clear()


def test_b1_is_connected_without_waiting_for_a_search_that_runs(le, monkeypatch):
    # The printer is locked meanwhile, which a print would wait for
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)
    with bluetooth._searching:
        within(1, kept_b1)
    assert le.bound[0] == socket.BDADDR_ANY


def test_b1_is_not_searched_for_while_classic_bluetooth_is_searched(le, monkeypatch):
    # That search searches Bluetooth LE too
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)
    monkeypatch.setattr(bluetooth, '_discover', lambda timeout, classic: pytest.fail('searched'))
    devices.classic_search.set()
    threading.Timer(0.3, devices.classic_search.clear).start()
    within(2, lambda: transports.ready_le(DEVICE))


def kept_or_told():
    try:
        kept_b1()
    except OSError as e:
        return e.errno
    return 0


@pytest.mark.parametrize('fail', ['timeout', errno.EHOSTDOWN, errno.ECONNREFUSED])
def test_b1_not_reached_is_reached_again_through_the_adapter_that_heard_it(le, monkeypatch, fail):
    # e.g. switched off and on again, also next to an adapter out of its reach
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F0', '00:00:5E:00:53:F1'])
    monkeypatch.setattr(bluetooth, '_discover', lambda timeout, classic: pytest.fail('searched'))
    bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
    le.fail = fail
    told = [kept_or_told() for _ in range(2)]
    le.fail = None
    assert (told, kept_or_told()) == ([errno.ECONNREFUSED if fail == errno.ECONNREFUSED else errno.EHOSTDOWN] * 2, 0)
    assert le.bounds == ['00:00:5E:00:53:F1'] * 3


@pytest.mark.parametrize('gone', [errno.EHOSTUNREACH, errno.ENODEV, errno.EADDRNOTAVAIL])
def test_b1_whose_adapter_is_gone_is_reached_through_another_at_once(le, monkeypatch, gone):
    # e.g. a dongle on USB/IP removed since: the adapters are read again, the
    # others on tried in turn, the one that reached it kept
    adapters = [['00:00:5E:00:53:F1', '00:00:5E:00:53:F0', '00:00:5E:00:53:F2']]
    forgotten = []
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: adapters[-1])
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: forgotten.append(True) or adapters.append(adapters[0][1:]))
    bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
    le.failures, le.unreached = [gone], {'00:00:5E:00:53:F0'}
    assert (kept_or_told(), forgotten, bluetooth.heard_by[MAC]) == (0, [True], '00:00:5E:00:53:F2')
    assert le.bounds == ['00:00:5E:00:53:F1', '00:00:5E:00:53:F0', '00:00:5E:00:53:F2']


def test_b1_whose_adapter_is_gone_is_reached_through_one_a_search_heard_meanwhile(le, monkeypatch):
    # That one first, and it is kept
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F0', '00:00:5E:00:53:F3'])
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: None)
    bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
    bind = le.bind

    def gone_as_heard_elsewhere(address):
        bind(address)
        if address[0] == '00:00:5E:00:53:F1':
            bluetooth.heard_by[MAC] = '00:00:5E:00:53:F3'
            raise OSError(errno.ENODEV, 'No such device')
    monkeypatch.setattr(le, 'bind', gone_as_heard_elsewhere)
    assert kept_or_told() == 0
    assert (le.bounds, bluetooth.heard_by[MAC]) == (['00:00:5E:00:53:F1', '00:00:5E:00:53:F3'], '00:00:5E:00:53:F3')


def test_b1_reached_keeps_the_adapter_a_search_heard_it_best_through_meanwhile(le, monkeypatch):
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F0', '00:00:5E:00:53:F1'])
    connect = le.connect

    def heard_meanwhile(address):
        bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
        return connect(address)
    monkeypatch.setattr(le, 'connect', heard_meanwhile)
    assert kept_or_told() == 0
    assert (le.bounds, bluetooth.heard_by[MAC]) == (['00:00:5E:00:53:F0'], '00:00:5E:00:53:F1')


def test_b1_no_adapter_reached_reads_the_adapters_again(le, monkeypatch):
    # e.g. a dongle next to it switched on since they were read
    forgotten = []
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F0'])
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: forgotten.append(True))
    le.fail = 'timeout'
    assert (kept_or_told(), forgotten) == (errno.EHOSTDOWN, [True])
    # Not each time it is asked meanwhile, again after ADAPTERS_KEPT or once reached
    assert (kept_or_told(), forgotten) == (errno.EHOSTDOWN, [True])
    monkeypatch.setitem(transports._read_again, MAC, time.monotonic() - 1)
    assert (kept_or_told(), forgotten) == (errno.EHOSTDOWN, [True] * 2)
    le.fail = None
    assert kept_or_told() == 0 and MAC not in transports._read_again
    transports._kept.clear()
    bluetooth.heard_by.pop(MAC)
    le.fail = 'timeout'
    assert (kept_or_told(), forgotten) == (errno.EHOSTDOWN, [True] * 3)
    # Not where its adapter is kept, e.g. it is switched off
    forgotten.clear()
    transports._read_again.clear()
    bluetooth.heard_by[MAC] = '00:00:5E:00:53:F0'
    assert (kept_or_told(), forgotten) == (errno.EHOSTDOWN, [])


def test_b1_giving_way_tries_no_other_adapter(le, monkeypatch):
    # Another use of Bluetooth goes first, see devices.giving_way()
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F0', '00:00:5E:00:53:F1'])

    def giving_way(s, address, classic=False):
        raise devices.GaveWay('gave way')
    monkeypatch.setattr(transports, 'connect', giving_way)
    with pytest.raises(devices.GaveWay):
        kept_b1()
    assert le.bounds == ['00:00:5E:00:53:F0']


@pytest.mark.parametrize('error, missed', [(errno.EHOSTUNREACH, False), ('timeout', True)])
def test_b1_whose_kind_of_address_is_guessed_counts_a_miss_only_where_it_was_tried(le, monkeypatch, error, missed):
    # An adapter that is gone tried no address: no other kind is guessed next
    noted = []
    monkeypatch.setattr(bluetooth, 'missed', lambda address, random: noted.append(random))
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: None)
    # No other adapter to try
    monkeypatch.setattr(transports, '_le_order', lambda heard, tried: [])
    bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
    if error == 'timeout':
        le.fail = 'timeout'
    else:
        le.failures = [error]
    with pytest.raises(OSError):
        transports.kept_le(DEVICE, NIIMBOT, error=protocol.NiimbotError, no_answer=protocol.NoAnswer, random_too=True)
    assert noted == ([False] if missed else [])


def test_b1_whose_kind_a_search_told_meanwhile_counts_the_kind_it_tried(le, monkeypatch):
    # The miss is of the kind of address tried, not the one told since
    noted = []
    monkeypatch.setattr(bluetooth, 'missed', lambda address, random: noted.append(random))
    connect = le.connect

    def told_meanwhile(address):
        bluetooth.note_random(MAC, True)
        return connect(address)
    monkeypatch.setattr(le, 'connect', told_meanwhile)
    le.fail = 'timeout'
    with pytest.raises(OSError):
        transports.kept_le(DEVICE, NIIMBOT, error=protocol.NiimbotError, no_answer=protocol.NoAnswer, random_too=True)
    assert noted == [False]


def test_b1_no_search_heard_is_reached_through_each_adapter_in_turn(le, monkeypatch):
    # The kernel takes one, e.g. on USB/IP out of the B1's reach; the one
    # that reached it is kept
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F0', '00:00:5E:00:53:F1'])
    monkeypatch.setattr(bluetooth, '_discover', lambda timeout, classic: ([], True))
    le.unreached = {'00:00:5E:00:53:F0'}
    assert kept_or_told() == 0
    assert (le.bounds, bluetooth.heard_by[MAC]) == (['00:00:5E:00:53:F0', '00:00:5E:00:53:F1'], '00:00:5E:00:53:F1')


@pytest.mark.parametrize('second, told', [(None, errno.EHOSTDOWN), (errno.ECONNREFUSED, errno.ECONNREFUSED),
                                          (errno.EADDRNOTAVAIL, errno.EHOSTDOWN)])
def test_b1_no_adapter_reached_tells_what_reached_it_best(le, monkeypatch, second, told):
    # Switched off, it answers none; one that refused it was reached
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F0', '00:00:5E:00:53:F1'])
    le.failures = [errno.ETIMEDOUT, second or errno.ETIMEDOUT]
    assert (kept_or_told(), MAC in bluetooth.heard_by, le.closed) == (told, False, 2)


def test_b1_connection_that_failed_otherwise_is_closed(le, monkeypatch):
    monkeypatch.setattr(bluetooth, 'random_address', lambda address: (_ for _ in ()).throw(ValueError('broken')))
    with pytest.raises(ValueError):
        transports.kept_le(DEVICE, NIIMBOT, error=protocol.NiimbotError, no_answer=protocol.NoAnswer)
    assert le.closed == 1


def test_b1_is_printed_on_while_its_status_query_searches_for_it(b1, le, monkeypatch):
    # The query searches before it locks the printer, the print does not
    # wait for the lock longer than DEVICE_LOCK_TIMEOUT
    monkeypatch.setattr(devices, 'DEVICE_LOCK_TIMEOUT', 0.5)
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.2)
    monkeypatch.setattr(bluetooth, '_adapters', lambda looked=0.0: 2)

    def searched(timeout, classic):
        time.sleep(1.0)
        bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
        return [], True
    monkeypatch.setattr(bluetooth, '_discover', searched)
    printing, response = b1.application.test_client(), []
    asked = threading.Thread(target=lambda: b1.get(STATUS), daemon=True)
    asked.start()
    time.sleep(0.2)
    response.append(printing.post('/labeldesigner/api/print', data={
        'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT}))
    asked.join(10)
    assert outcome(b1, response[0]) == ('printed', '')


@pytest.mark.parametrize('failures, answered', [([errno.ENOSYS], True), ([errno.ENOSYS] * 2, False)])
def test_b1_is_connected_once_more_where_the_adapter_could_not_set_up_the_connection(b1, le, failures, answered):
    # Linux tells ENOSYS, e.g. as a search on the adapter ends
    le.failures = failures
    errors = b1.get(STATUS).get_json()['printers'][0]['errors']
    assert (le.tries, not errors) == (2, answered)


def test_b1_is_connected_for_a_print_once_a_search_of_classic_bluetooth_ended(b1, le):
    # Linux holds an LE connection meanwhile and may fail it as the search ends
    devices.classic_search.set()
    response = []
    thread = threading.Thread(target=lambda: response.append(b1.post('/labeldesigner/api/print', data={
        'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT})), daemon=True)
    try:
        thread.start()
        time.sleep(0.3)
        assert le.tries == 0
    finally:
        devices.classic_search.clear()
    thread.join(10)
    assert le.tries == 1 and outcome(b1, response[0]) == ('printed', '')


def test_b1_is_printed_on_while_its_status_query_waits_for_a_search_of_classic_bluetooth(b1, le, monkeypatch):
    # The query waits before it locks the printer, the print does not wait
    # for the lock longer than DEVICE_LOCK_TIMEOUT
    monkeypatch.setattr(devices, 'DEVICE_LOCK_TIMEOUT', 0.5)
    monkeypatch.setattr(devices, 'STATUS_LOCK_TIMEOUT', 0.2)
    devices.classic_search.set()
    printing, response = b1.application.test_client(), []
    asked = threading.Thread(target=lambda: b1.get(STATUS), daemon=True)
    printed = threading.Thread(target=lambda: response.append(printing.post('/labeldesigner/api/print', data={
        'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT})), daemon=True)
    try:
        asked.start()
        time.sleep(0.2)
        printed.start()
        time.sleep(1.0)
        assert le.tries == 0
    finally:
        devices.classic_search.clear()
    printed.join(10)
    asked.join(10)
    assert outcome(b1, response[0]) == ('printed', '')


def test_b1_on_bluetooth_le_tells_it_needs_python_3_14(b1, le, monkeypatch):
    # Before Python 3.14 an L2CAP address has no address type
    monkeypatch.delattr(protocol.socket, 'BDADDR_LE_PUBLIC')
    needs = 'Printers on Bluetooth LE need Python 3.14 or newer'
    assert b1.get(STATUS).get_json()['printers'][0]['errors'] == [needs]
    response = b1.post('/labeldesigner/api/print', data={
        'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(b1, response) == ('failed', f'Could not send the label to the printer: {needs}')
    assert le.made == []


def test_the_printers_mtu_request_is_answered(b1, le):
    b1.get(STATUS)
    assert any(pdu[0] == 0x03 for pdu in le.sent)


class Unpaired(LePrinter):
    """A printer that answers the search for its characteristics with an
    error of the attribute protocol: 0x05 (insufficient authentication) or
    0x0f (insufficient encryption), as one does that wants to be paired,
    until its link is encrypted where it is paired. The security asked for,
    as (level, option, value) of setsockopt()."""

    def __init__(self, code, paired=False, refused=None):
        super().__init__(FakePrinter())
        self.code, self.paired, self.security, self.secured = code, paired, [], False
        # The errno the kernel refuses more security with, e.g. EINVAL
        self.refused = refused

    def setsockopt(self, level, option, value):
        self.security.append((level, option, value))
        if self.refused:
            raise OSError(self.refused, os.strerror(self.refused))
        self.secured = self.paired

    def send(self, pdu):
        if pdu[0] != 0x08 or self.secured:
            return super().send(pdu)
        self.sent.append(pdu)
        self.incoming.append(bytes([0x01, 0x08]) + pdu[1:3] + bytes([self.code]))
        return len(pdu)


# Medium security of the kernel, encrypted: SOL_BLUETOOTH, BT_SECURITY,
# struct bt_security
ENCRYPTED = (274, 4, bytes([2, 0]))


@pytest.mark.parametrize('code', [0x05, 0x0c, 0x0f])
def test_b1_that_wants_to_be_paired_is_told_so(b1, monkeypatch, code):
    # Insufficient authentication, key size or encryption: asked once more
    # on an encrypted link first
    peer = Unpaired(code)
    monkeypatch.setattr(protocol.socket, 'socket', peer)
    assert b1.get(STATUS).get_json()['printers'][0]['errors'] == ['Pair the printer with this computer first']
    assert peer.security == [ENCRYPTED]


def test_b1_whose_link_is_as_secure_as_the_kernel_makes_it_is_told_to_be_paired(b1, monkeypatch):
    # The kernel refuses more security, e.g. with EINVAL: not a socket error
    peer = Unpaired(0x05, paired=True, refused=errno.EINVAL)
    monkeypatch.setattr(protocol.socket, 'socket', peer)
    assert b1.get(STATUS).get_json()['printers'][0]['errors'] == ['Pair the printer with this computer first']
    assert peer.security == [ENCRYPTED]


def test_b1_refusing_its_authorization_is_not_told_to_be_paired(b1, monkeypatch):
    # Pairing does not end insufficient authorization (0x08)
    peer = Unpaired(0x08, paired=True)
    monkeypatch.setattr(protocol.socket, 'socket', peer)
    assert b1.get(STATUS).get_json()['printers'][0]['errors'] != ['Pair the printer with this computer first']
    assert peer.security == []


@pytest.mark.parametrize('code', [0x05, 0x0f])
def test_b1_paired_since_is_reached_on_an_encrypted_link(b1, monkeypatch, code):
    # The kernel encrypts it with the keys of the pairing once asked to
    peer = Unpaired(code, paired=True)
    monkeypatch.setattr(protocol.socket, 'socket', peer)
    assert b1.get(STATUS).get_json()['printers'][0]['errors'] == []
    assert peer.security == [ENCRYPTED]


class Missing(Exception):
    pass


class Other(Exception):
    pass


def test_device_without_the_characteristic_raises_what_the_driver_names_for_it(le):
    le.declarations.pop()
    with pytest.raises(Missing):
        transports.kept_le(DEVICE, NIIMBOT, error=Other, no_answer=Other, missing=Missing)


def test_the_niimbot_characteristic_is_found_where_the_printer_has_it(b1, monkeypatch):
    peer = LePrinter(FakePrinter(), value=0x0031)
    monkeypatch.setattr(protocol.socket, 'socket', peer)
    assert b1.get(STATUS).get_json()['printers'][0]['errors'] == []


@pytest.mark.parametrize('mtu', [23, 240])
def test_a_label_is_written_in_pieces_the_mtu_takes(b1, monkeypatch, mtu):
    peer = LePrinter(FakePrinter(), mtu=mtu)
    monkeypatch.setattr(protocol.socket, 'socket', peer)
    response = b1.post('/labeldesigner/api/print', data={
        'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(b1, response) == ('printed', '')
    # Each write fits the MTU, the fake checks, and the page was printed
    assert 0xf3 in peer.printer.commands


def heartbeats(peer):
    return sum(pdu[0] == 0x52 and protocol.parse(pdu[3:])[0][:1] == [(0xdc, b'\x01')] for pdu in peer.sent)


def test_b1_on_bluetooth_keeps_its_connection_for_the_designer_following_it(b1, le):
    # It beeps when a connection opens and closes, not at what goes over it:
    # the label designer showing it asks it on its own every 2 s
    followed = STATUS + '?printer=' + DEVICE
    b1.get(followed)
    b1.get(followed)
    assert len(le.addresses) == 1 and heartbeats(le) == 2
    response = b1.post('/labeldesigner/api/print', data={
        'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(b1, response) == ('printed', '') and len(le.addresses) == 1


def test_status_of_all_printers_tells_the_last_state_of_a_b1_on_bluetooth(b1, le, monkeypatch):
    # A label designer left open in the background asks every 20 s; that
    # keeps the B1 neither connected nor beeping
    monkeypatch.setattr(transports, 'KEEP_UNUSED', 0.05)
    b1.get(STATUS)
    deadline = time.monotonic() + 2
    while not le.closed and time.monotonic() < deadline:
        b1.get(STATUS)
        time.sleep(0.01)
    assert le.closed == 1 and len(le.addresses) == 1 and heartbeats(le) == 1


def test_kept_connection_is_closed_unused(b1, le, monkeypatch):
    # Then the phone app can connect to the printer
    monkeypatch.setattr(transports, 'KEEP_UNUSED', 0.05)
    b1.get(STATUS)
    deadline = time.monotonic() + 2
    while not le.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert le.closed == 1
    # The label designer following it connects again
    monkeypatch.setattr(transports, 'REOPEN_WAIT', 0)
    b1.get(STATUS + '?printer=' + DEVICE)
    assert len(le.addresses) == 2


def test_dropped_connection_is_opened_again(b1, le):
    b1.get(STATUS)
    le.dropped = True
    # The query that finds it dropped tells so, the next one connects again
    b1.get(STATUS + '?look=1')
    printer_ = b1.get(STATUS + '?look=1').get_json()['printers'][0]
    assert printer_['errors'] == [] and len(le.addresses) == 2


def test_dropped_connection_the_kernel_tells_so_of_is_opened_again_at_once(b1, le):
    followed = STATUS + '?printer=' + DEVICE
    b1.get(followed)
    le.dropped = le.hung_up = True
    assert b1.get(followed).get_json()['printers'][0]['errors'] == [] and len(le.addresses) == 2


def test_label_on_a_connection_that_dropped_unnoticed_is_printed(b1, le):
    # A B1 switched off and on again meanwhile; its first send finds it so,
    # nothing went out yet
    b1.get(STATUS + '?printer=' + DEVICE)
    le.dropped = True
    response = b1.post('/labeldesigner/api/print', data={
        'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(b1, response) == ('printed', '') and len(le.addresses) == 2


def test_label_on_a_connection_that_timed_out_unnoticed_is_printed_once(b1, le):
    # Switched off and on again, the kernel tells so only once the job was
    # sent: nothing of it reached the printer, which had not answered
    b1.get(STATUS + '?printer=' + DEVICE)
    le.rebooted = True
    response = b1.post('/labeldesigner/api/print', data={
        'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(b1, response) == ('printed', '') and len(le.addresses) == 2
    assert le.printer.commands.count(0xe3) == 1


@pytest.mark.parametrize('op', ['recv', 'send'])
@pytest.mark.parametrize('error, broken', [
    (TimeoutError(errno.ETIMEDOUT, 'Connection timed out'), True), (socket.timeout('timed out'), False)])
def test_kept_connection_the_kernel_timed_out_is_broken(b1, le, monkeypatch, op, error, broken):
    # The link supervision timed out, unlike a socket that waited in vain
    b1.get(STATUS + '?printer=' + DEVICE)

    def fail(data):
        raise error
    monkeypatch.setattr(le, op, fail)
    with protocol.connect(DEVICE, le=True) as c:
        with pytest.raises(TimeoutError):
            if op == 'recv':
                c.s.recv(64)
            else:
                c.send(protocol.packet(0xdc, b'\x01'))
        assert c.s.broken == broken


@pytest.mark.parametrize('answered', [False, True])
def test_job_tells_a_kept_connection_that_dropped_before_the_printer_answered(b1, le, answered):
    b1.get(STATUS + '?printer=' + DEVICE)
    with transports.sending() as job, protocol.connect(DEVICE, le=True) as c:
        # The first send went out, its answer read or not
        if answered:
            protocol.heartbeat(c)
        else:
            c.send(protocol.packet(0xdc, b'\x01'))
        le.dropped = True
        with pytest.raises(OSError):
            c.send(protocol.packet(0xdc, b'\x01'))
    assert job.dropped() != answered


def test_job_on_a_connection_that_dropped_unnoticed_is_written_once_whole(monkeypatch):
    peer = LePrinter(FakePrinter(), mtu=23)
    monkeypatch.setattr(protocol.socket, 'socket', peer)

    def kept():
        return transports.kept_le(DEVICE, NIIMBOT, error=protocol.NiimbotError, no_answer=protocol.NoAnswer)
    transports.release(DEVICE, kept())
    peer.dropped = True
    job = protocol.packet(0xdc, b'\x01') * 6
    sent = len(peer.sent)
    with transports.sending():
        kept().sendall(job)
    written = [pdu[3:] for pdu in peer.sent[sent:] if pdu[0] == 0x52]
    assert b''.join(written) == job and len(written) > 1 and len(peer.addresses) == 2


def test_a_status_error_without_plain_words_is_logged_as_a_warning(b1, le, caplog):
    # The label designer names the log for it, which keeps only warnings
    le.fail = errno.EPROTO
    with caplog.at_level(logging.WARNING, logger=devices.logger.name):
        errors = b1.get(STATUS + '?printer=' + DEVICE).get_json()['printers'][0]['errors']
    assert errors == ['The printer does not answer the status query, the log of the server names the reason']
    logged = [r.getMessage() for r in caplog.records if r.getMessage().startswith('Status query')]
    assert len(logged) == 1 and logged[0].startswith(f'Status query of {DEVICE} failed: [Errno {errno.EPROTO}]')


def test_d110_m_stays_on_classic_bluetooth(tmp_path, le):
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = DEVICE
    client.application.config['PRINTER_MODEL'] = 'Niimbot/D110_M'
    le.fail = errno.EHOSTDOWN
    client.get(STATUS)
    assert le.made == [(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)]


def test_b1_on_bluetooth_switched_off_is_told_as_a_d110_m(tmp_path, le):
    said = {}
    for model in ('Niimbot/D110_M', 'Niimbot/B1'):
        client = make_client(tmp_path / model.replace('/', '-'))
        client.application.config['PRINTER_PRINTER'] = DEVICE
        client.application.config['PRINTER_MODEL'] = model
        le.fail = errno.EHOSTDOWN
        devices._unanswered.clear()
        said[model] = client.get(STATUS).get_json()['printers'][0]['errors']
    assert said['Niimbot/B1'] == said['Niimbot/D110_M'] != []


def test_a_b1_that_saves_energy_is_connected_only_while_it_is_asked(b1, le, monkeypatch):
    closing_soon(monkeypatch)
    answer = b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'})
    assert answer.get_json()['settings']['save_energy'] == '1'
    printer_ = b1.get(STATUS).get_json()['printers'][0]
    # Closed soon after it was asked, not followed every 2 s: each
    # connection beeps
    assert closed(le, 1) and len(le.addresses) == 1
    assert (printer_['can_save_energy'], printer_['follow']) == (True, False)
    response = b1.post('/labeldesigner/api/print', data={'label_size': 'niimbot50x30', 'print_type': 'text', 'text': TEXT})
    assert outcome(b1, response) == ('printed', '')
    assert closed(le, 2) and len(le.addresses) == 2 and transports._kept == {}


def test_a_b1_kept_unused_is_let_go_soon_once_it_saves_energy(b1, le, monkeypatch):
    # Switched on while its connection is kept for KEEP_UNUSED, the printer
    # not asked again
    closing_soon(monkeypatch)
    b1.get(STATUS)
    assert (len(le.addresses), le.closed) == (1, 0)
    b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'})
    assert closed(le, 1) and len(le.addresses) == 1 and transports._kept == {}


def test_a_b1_that_saves_energy_no_more_keeps_its_connection_again(b1, le, monkeypatch):
    closing_soon(monkeypatch)
    b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'})
    b1.get(STATUS)
    assert closed(le, 1)
    b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '0'})
    printer_ = b1.get(STATUS + '?printer=' + DEVICE).get_json()['printers'][0]
    assert printer_['follow'] is True
    b1.get(STATUS + '?printer=' + DEVICE)
    assert (len(le.addresses), le.closed) == (2, 1)


def test_a_b1_that_saves_energy_tells_its_last_state_between_prints(b1, le, monkeypatch):
    # As one on classic Bluetooth: asked again when the label designer
    # looks for printers
    closing_soon(monkeypatch)
    b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'})
    b1.get(STATUS)
    b1.get(STATUS)
    b1.get(STATUS + '?printer=' + DEVICE)
    assert closed(le, 1) and len(le.addresses) == 1
    b1.get(STATUS + '?look=1')
    assert len(le.addresses) == 2


@pytest.mark.parametrize('look', ['auto', 'load'])
def test_a_b1_that_saves_energy_is_left_alone_by_a_look_no_one_asked_for(b1, le, monkeypatch, look):
    # As the label designer or its list of printers opens: it beeps at each
    # connection
    closing_soon(monkeypatch)
    b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'})
    b1.get(STATUS)
    assert closed(le, 1)
    b1.get(STATUS + '?look=' + look)
    assert devices.retried and len(le.addresses) == 1
    b1.get(STATUS + '?look=1')
    assert len(le.addresses) == 2


def test_a_b1_that_saves_energy_is_asked_again_as_the_label_designer_loads_where_its_answer_is_old(b1, le, monkeypatch):
    # Over LOADED_AGE: its roll may be another, or it may be off
    closing_soon(monkeypatch)
    b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'})
    b1.get(STATUS)
    assert closed(le, 1)
    key = devices.lock_key(DEVICE)
    asked, state = base._last_answers[key]
    monkeypatch.setitem(base._last_answers, key, (asked - devices.LOADED_AGE - 1, state))
    b1.get(STATUS + '?look=load')
    assert len(le.addresses) == 2


def test_a_b1_that_saves_energy_and_fails_as_the_label_designer_loads_is_left_alone_by_the_polls(b1, le, monkeypatch):
    # e.g. busy with the phone app: told so until the next look, load or print
    closing_soon(monkeypatch)
    b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'})
    b1.get(STATUS)
    assert closed(le, 1)
    key = devices.lock_key(DEVICE)
    asked, state = base._last_answers[key]
    monkeypatch.setitem(base._last_answers, key, (asked - 2 * 3600, state))
    le.fail = errno.ECONNREFUSED
    assert b1.get(STATUS + '?look=load').get_json()['printers'][0]['errors']
    tries = le.tries
    for _ in range(2):
        assert b1.get(STATUS).get_json()['printers'][0]['errors']
    assert le.tries == tries


def test_a_b1_forgotten_is_asked_anew(b1, le):
    # As one removed from the settings, see devices.forget()
    b1.get(STATUS)
    key = devices.lock_key(DEVICE)
    # As one that told its model ID
    niimbot._told_models[key], niimbot._told_ids[key] = (None, 0.0), 1
    assert key in base._last_answers
    devices.forget(DEVICE)
    assert not ({key} & (base._last_answers.keys() | niimbot._told_models.keys() | niimbot._told_ids.keys()))


@pytest.mark.parametrize('look, asked', [('auto', 1), ('load', 2)])
def test_a_b1_that_answered_is_asked_again_as_the_label_designer_loads(b1, le, monkeypatch, look, asked):
    # Not as its list of printers opens, which asks only those that did not
    # answer; one that saves energy, see the tests before
    closing_soon(monkeypatch)
    monkeypatch.setattr(transports, 'KEEP_UNUSED', 0.05)
    b1.get(STATUS)
    assert closed(le, 1)
    b1.get(STATUS)
    assert len(le.addresses) == 1
    b1.get(STATUS + '?look=' + look)
    assert len(le.addresses) == asked


def test_b1_that_did_not_answer_is_asked_again_as_the_list_of_printers_opens(b1, le):
    # Switched on meanwhile; Bluetooth is not searched for it
    le.fail = errno.EHOSTDOWN
    b1.get(STATUS)
    le.fail = None
    b1.get(STATUS)
    assert le.tries == 1
    printer_ = b1.get(STATUS + '?look=auto').get_json()['printers'][0]
    assert (le.tries, printer_['errors'], devices.looked) == (2, [], 0.0)


def test_a_b1_that_saves_energy_and_did_not_answer_since_is_asked_again_by_a_look_no_one_asked_for(b1, le, monkeypatch):
    # Its last answer is from before, e.g. it stopped answering as it was
    # followed and was set to save energy then
    closing_soon(monkeypatch)
    b1.post('/labeldesigner/api/settings', data={'printer': DEVICE, 'save_energy': '1'})
    assert b1.get(STATUS).get_json()['printers'][0]['errors'] == []
    assert closed(le, 1)
    le.fail = errno.EHOSTDOWN
    devices.note_answer(DEVICE, OSError(errno.EHOSTDOWN, 'Host is down'))
    errors = b1.get(STATUS + '?look=auto').get_json()['printers'][0]['errors']
    assert le.tries == 2 and errors == [devices.unanswered_reason(OSError(errno.EHOSTDOWN, 'Host is down'))]


@pytest.mark.parametrize('model, device, follow', [
    ('Niimbot/B1', DEVICE, True), ('Niimbot/D110_M', DEVICE, True), ('Niimbot/B1', 'usbip://192.0.2.7/1-4.1.3', True),
    ('QL-800', 'file:///dev/usb/lp0', True), ('QL-800', 'usb://0x04f9:0x209b', True), ('QL-800', '/dev/usb/lp1', True),
    ('QL-800', 'tcp://192.0.2.9', False), ('QL-800', DEVICE, False), ('PUQU/Q00', 'bt://00:00:5E:00:53:02/2', True),
    ('QL-800', 'simulation', False)])
def test_printers_that_are_asked_without_cost_are_followed(model, device, follow):
    # A status query of one on Bluetooth that beeps or on the network costs,
    # one on USB or kept on Bluetooth does not
    from app.labeldesigner import drivers
    assert drivers.for_model(model).followed(device, model) is follow


def test_b1_on_bluetooth_le_with_a_status_question_unanswered_is_not_asked_again(b1, le, monkeypatch):
    # The kept connection holds the late answer, the next poll reads it
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.05)
    followed = STATUS + '?printer=' + DEVICE
    assert b1.get(followed).get_json()['printers'][0]['errors'] == []
    take, missed = le.printer._take, []

    def once(data):
        if data[2] == 0xdc and not missed:
            return missed.append(data)
        take(data)
    monkeypatch.setattr(le.printer, '_take', once)
    for _ in range(2):
        assert b1.get(followed).get_json()['printers'][0]['errors'] == []
    assert missed and heartbeats(le) == 2
    le.incoming.append(bytes([0x1b]) + struct.pack('<H', le.value) + protocol.packet(0xdd, B1_CLOSED))
    assert b1.get(followed).get_json()['printers'][0]['errors'] == []
    assert heartbeats(le) == 2 and len(le.addresses) == 1


def test_b1_out_of_reach_on_bluetooth_le_is_left_alone_until_looked_for(b1, le):
    # Switched off or out of reach it does not advertise, the connection times
    # out as one of classic Bluetooth fails at once, both are left alone so
    le.fail = 'timeout'
    errors = b1.get(STATUS).get_json()['printers'][0]['errors']
    b1.get(STATUS)
    assert le.tries == 1 and errors == [devices.unanswered_reason(OSError(errno.EHOSTDOWN, 'Host is down'))]
    b1.get(STATUS + '?look=1')
    assert le.tries == 2


def test_b1_on_bluetooth_le_switched_on_again_is_found_by_the_label_designer_following_it(b1, le, monkeypatch):
    le.fail = errno.EHOSTDOWN
    followed = STATUS + '?printer=' + DEVICE
    unreached = [devices.unanswered_reason(OSError(errno.EHOSTDOWN, 'Host is down'))]
    assert b1.get(followed).get_json()['printers'][0]['errors'] == unreached
    le.fail = None
    for _ in range(2):
        assert b1.get(followed).get_json()['printers'][0]['errors'] == unreached
    assert le.tries == 1
    # Asked again a while later
    monkeypatch.setattr(devices, 'ASK_AGAIN', 0)
    assert b1.get(followed).get_json()['printers'][0]['errors'] == [] and le.tries == 2
    assert b1.get(STATUS).get_json()['printers'][0]['errors'] == []


def test_b1_on_bluetooth_le_whose_connection_dropped_is_connected_again_giving_way(b1, le):
    followed = STATUS + '?printer=' + DEVICE
    b1.get(followed)
    le.dropped = True
    dropped = b1.get(followed).get_json()['printers'][0]['errors']
    assert dropped == ['The printer cannot be reached']
    with connecting_meanwhile():
        assert b1.get(followed).get_json()['printers'][0]['errors'] == dropped and le.tries == 1


def test_b1_on_bluetooth_le_asked_first_after_a_look_for_printers_gives_way(b1, le):
    le.fail = errno.EHOSTDOWN
    followed = STATUS + '?printer=' + DEVICE
    b1.get(followed)
    le.fail = None
    devices.look_again()
    with connecting_meanwhile():
        told = b1.get(followed).get_json()['printers'][0]
    assert (told['status_type'], told['errors'], le.tries) == (devices.ASKING_STATUS_TYPE, [], 1)
    assert b1.get(followed).get_json()['printers'][0]['errors'] == [] and le.tries == 2


@pytest.mark.parametrize('model, device, offered', [
    ('Niimbot/B1', DEVICE, True), ('Niimbot/B1', '/dev/usb/lp0', False), ('Niimbot/D110_M', DEVICE, True),
    ('QL-800', 'tcp://192.0.2.9', False), ('QL-800', DEVICE, False), ('PUQU/Q00', 'bt://00:00:5E:00:53:02/2', True)])
def test_only_printers_whose_connection_is_kept_save_energy(model, device, offered):
    from app.labeldesigner import drivers
    assert drivers.for_model(model).keeps_connection(device, model) is offered


def test_b1_whose_adapter_is_gone_but_still_listed_is_tried_once(le, monkeypatch):
    # e.g. a dongle on USB/IP the kernel still lists a moment
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F1'])
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: None)
    bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
    bind = le.bind
    monkeypatch.setattr(le, 'bind', lambda address: (bind(address), (_ for _ in ()).throw(OSError(errno.ENODEV, 'No such device'))))
    assert within(2, kept_or_told) == errno.EHOSTUNREACH
    assert le.bounds == ['00:00:5E:00:53:F1']


def test_b1_no_search_heard_is_tried_through_the_adapters_on_once_one_is_gone(le, monkeypatch):
    # They are read again, e.g. one switched on since is tried too
    adapters = [['00:00:5E:00:53:F0', '00:00:5E:00:53:F1']]
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: adapters[-1])
    monkeypatch.setattr(bluetooth, 'forget_adapters', lambda: adapters.append(['00:00:5E:00:53:F1', '00:00:5E:00:53:F2']))
    le.failures, le.unreached = [errno.ENODEV], {'00:00:5E:00:53:F1'}
    assert kept_or_told() == 0
    assert (le.bounds, bluetooth.heard_by[MAC]) == (['00:00:5E:00:53:F0', '00:00:5E:00:53:F1', '00:00:5E:00:53:F2'],
                                                    '00:00:5E:00:53:F2')


def test_b1_no_adapter_known_is_reached_first_through_one_a_search_heard_since(le, monkeypatch):
    # A search that ended right after none was found for it, see LeLink._connected_once()
    monkeypatch.setattr(bluetooth, 'le_adapters', lambda looked=0.0: ['00:00:5E:00:53:F0', '00:00:5E:00:53:F1'])

    def chosen_then_heard(address, looked=0.0, wait=bluetooth.SEARCH_WAIT):
        bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
        return socket.BDADDR_ANY
    monkeypatch.setattr(bluetooth, 'adapter_reaching', chosen_then_heard)
    assert kept_or_told() == 0
    assert (le.bounds, bluetooth.heard_by[MAC]) == (['00:00:5E:00:53:F1'], '00:00:5E:00:53:F1')


def test_b1_forgotten_reads_the_adapters_again_at_its_first_miss(le, monkeypatch):
    # e.g. removed from the settings and added again
    monkeypatch.setitem(transports._read_again, MAC, time.monotonic() + 60)
    devices.forget(DEVICE)
    assert MAC not in transports._read_again


def test_b1_reached_keeps_what_a_search_heard_right_after_its_adapter_was_chosen(le, monkeypatch):
    # The adapter chosen is taken from the same read as the choice, see LeLink._connected_once()
    def chosen_then_heard(address, looked=0.0, wait=bluetooth.SEARCH_WAIT):
        bluetooth.heard_by[MAC] = '00:00:5E:00:53:F1'
        return '00:00:5E:00:53:F0'
    monkeypatch.setattr(bluetooth, 'adapter_reaching', chosen_then_heard)
    assert kept_or_told() == 0
    assert (le.bounds, bluetooth.heard_by[MAC]) == (['00:00:5E:00:53:F0'], '00:00:5E:00:53:F1')
