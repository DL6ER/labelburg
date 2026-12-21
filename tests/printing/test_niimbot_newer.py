"""The newer Niimbot models: the B3S_P, B4, M3, K3 and K3W, their rolls,
their print tasks and the K3W on the network, which prints there as
https://github.com/DingdangDa/niimbot-k3w-tcp (niimbot_k3w.py,
docs/protocol.md) does."""
import struct
import time
from types import SimpleNamespace

import pytest

from app.labeldesigner import refusals, unknown
from app.labeldesigner.drivers import devices, niimbot
from app.labeldesigner.drivers.niimbot import models, protocol
from tests.printing.test_niimbot_sequences import B21S_BEAT, CONNECT, TAKEN, VERSION_4, Printer, connection, p

DEVICE = 'bt://00:00:5E:00:53:21'
NETWORK = 'tcp://192.0.2.7'


@pytest.fixture(autouse=True)
def answered(monkeypatch):
    monkeypatch.setattr(devices, '_unanswered', {})
    monkeypatch.setattr(devices, 'status_cache', {})
    monkeypatch.setattr(niimbot, '_no_serial', set())
    monkeypatch.setattr(niimbot, '_owed', {})
    monkeypatch.setattr(niimbot, '_told_models', {})
    monkeypatch.setattr(niimbot, '_told_ids', {})
    monkeypatch.setattr(niimbot, '_to_ask', set())
    monkeypatch.setattr(protocol, 'STATUS_POLL', 0.001)
    monkeypatch.setattr(protocol, 'PACKET_GAP', 0)


def printing(monkeypatch, model, answers, device=DEVICE, label_size='niimbot40x30'):
    """A printer of the model that answers so, and how the driver sends it
    rows: what it tells and the packets it sent."""
    known = models.BY_NAME[f'Niimbot/{model}']
    # Its lid closed, also where it tells it the other way round
    beat = bytearray(B21S_BEAT[4:-3])
    beat[9] = int(known.ids[0] in models.INVERTED_LID)
    printer = Printer({0x40: p(0x48, known.ids[0].to_bytes(2)), 0xdc: p(0xdd, beat), **TAKEN, **answers})
    monkeypatch.setattr(protocol, 'connect', lambda device, le=False: connection(printer))

    def send(rows):
        queue = SimpleNamespace(device_specifier=device, model=known.name, label_size=label_size)
        return niimbot.DRIVER.send(queue, [rows]), printer.sent
    return send


def status(pages, busy):
    """The 8 bytes a K3W answers 0xa3 with: pages printed, two progresses,
    three unknown, busy."""
    return p(0xb3, struct.pack('>H5BB', pages, 100, 100, 0, 0, 0, int(busy)))


# 60 mm across, a row of 2 dots and 2 black ones
ROWS = [bytes([1] + [0] * 478 + [1])] + [b'\x01' * 480] * 2


@pytest.mark.parametrize('model, widest, too_wide', [
    ('Niimbot/K3', (80, 50), (100, 50)), ('Niimbot/K3_W', (80, 50), (100, 50)), ('Niimbot/B4', (100, 150), None),
    ('Niimbot/B3S_P', (70, 50), (80, 50)), ('Niimbot/M3', (70, 50), (80, 50))])
def test_wider_models_take_the_rolls_as_wide_as_their_printhead(model, widest, too_wide):
    # Niimbot's pages: printed 80 mm wide on a K3, 104 on a B4, 72 on a B3S and an M3
    sizes = {label.tape_size for label in niimbot.LABELS if model in label.models}
    assert widest in sizes and too_wide not in sizes and {(40, 30), (50, 30)} <= sizes


def test_b1_takes_no_wider_rolls():
    assert not {label.tape_size for label in niimbot.LABELS if 'Niimbot/B1' in label.models} & set(niimbot.WIDE_SIZES)


@pytest.mark.parametrize('model', ['B4', 'B3S_P'])
def test_b4_and_b3s_p_get_the_packets_of_niimbluelibs_b1_task(monkeypatch, model):
    message, sent = printing(monkeypatch, model, {})(ROWS)
    assert message == ''
    # B1PrintTask: start of 7 bytes, page start, size of 6 bytes
    assert [packet for packet in sent if packet[2] in (0x01, 0x03, 0x13)] == [
        p(0x01, [0, 1, 0, 0, 0, 0, 0]), p(0x03, [1]), p(0x13, [0, 3, 1, 0xe0, 0, 1])]


def test_a_third_of_more_than_255_dots_is_counted_by_its_low_byte():
    # A B4's thirds hold 272 dots: niimbluelib sends 272 as 16
    assert protocol.counts(b'\xff' * 102, 832) == bytes([16, 16, 16])
    assert protocol.counts(b'\xff' * 30, 640) == bytes([208, 32, 0])


def test_m3_gets_each_row_on_its_own(monkeypatch):
    # Its firmware burns the row before on through a run of equal or empty
    # rows (niimbluelib issue 39): each row as bitmap, also the empty ones
    # and those of up to 6 dots
    rows = [b'\x01' * 592] * 2 + [bytes(592)] * 2 + [bytes([1] + [0] * 591)]
    message, sent = printing(monkeypatch, 'M3', {}, label_size='niimbot50x30-m3')(rows)
    assert message == ''
    sent = [packet for packet in sent if packet[2] in (0x83, 0x84, 0x85)]
    assert [packet[2] for packet in sent] == [0x85] * 5
    assert [(struct.unpack('>H', packet[4:6])[0], packet[9]) for packet in sent] == [(y, 1) for y in range(5)]
    assert not any(sent[2][10:-3])


def test_k3_of_protocol_version_4_gets_the_packets_of_niimbluelibs_d110m_v4_task(monkeypatch):
    message, sent = printing(monkeypatch, 'K3', {0xc1: p(0xc2, [3]), 0xa5: VERSION_4})(ROWS)
    assert message == ''
    assert sent[1:3] == [CONNECT, p(0xa5, [1])]
    # At speed 1, its rows of up to 6 dots by their places
    assert p(0x01, [0, 1, 0, 0, 0, 0, 0, 1, 0]) in sent and 0x83 in [packet[2] for packet in sent if packet[0] == 0x55]


def test_k3_before_protocol_version_4_is_not_printed_on(monkeypatch):
    message, sent = printing(monkeypatch, 'K3', {0xc1: p(0xc2, [1])})(ROWS)
    assert message == 'This printer is a Niimbot K3, Labelburg cannot print on it yet' and message in refusals.MESSAGES


def test_k3w_on_the_network_prints_as_niimbot_k3w_tcp(monkeypatch):
    # Busy with a label before, then idle; the page printed, still fed out
    answers = {0xa3: [status(0, True), status(0, False), status(0, False), status(0, True), status(1, True),
                      status(1, True), status(1, False)]}
    message, sent = printing(monkeypatch, 'K3_W', answers, NETWORK, 'niimbot60x40')(ROWS)
    assert message == ''
    assert sent == [
        # Not asked for its model, known by the one configured
        p(0xdc, [1]), p(0x1a, [1]),
        # Waited for while busy, docs/protocol.md "Print one label"
        p(0xa3, [1]), p(0xa3, [1]),
        p(0x23, [1]), p(0x21, [3]),
        # At speed 0
        p(0x01, [0, 1, 0, 0, 0, 0, 0, 0, 0]),
        p(0xa3, [1]),
        p(0x13, [0, 3, 1, 0xe0, 0, 1, 0, 0, 0, 0, 0, 0, 0]),
        # No row by the places of its dots: counted in thirds of 26 bytes
        p(0x85, [0, 0, 1, 0, 1, 1, 0x80] + [0] * 58 + [1]),
        p(0x85, [0, 1, 208, 208, 64, 2] + [0xff] * 60),
        p(0xe3, [1]),
        # Printed, then fed out; no heartbeat after the end
        p(0xa3, [1]), p(0xa3, [1]), p(0xa3, [1]), p(0xa3, [1]),
        p(0xf3, [1])]


def test_k3w_row_80_mm_wide_is_counted_as_a_whole():
    # 80 bytes are more than three thirds of 26: all 640 dots little-endian,
    # as niimbot_k3w.py row_packets() and niimbluelib's countPixelsForBitmapPacket()
    assert protocol.image_packets([b'\x01' * 640], 640, indexed=False) == [p(0x85, [0, 0, 0, 0x80, 0x02, 1] + [0xff] * 80)]


def test_k3w_label_80_mm_wide_prints_on_the_network(monkeypatch):
    answers = {0xa3: [status(0, False), status(0, False), status(1, False)]}
    message, sent = printing(monkeypatch, 'K3_W', answers, NETWORK, 'niimbot80x50')([b'\x01' * 640] * 2)
    assert message == '' and p(0x85, [0, 0, 0, 0x80, 0x02, 2] + [0xff] * 80) in sent


def network(monkeypatch, *printers):
    """K3Ws on the network, one for each connection, and how the driver
    prints labels on them: what it tells and the connections made."""
    made = []

    def connect(device, le=False):
        made.append(device)
        return connection(printers[min(len(made), len(printers)) - 1])
    monkeypatch.setattr(protocol, 'connect', connect)

    def send(labels):
        queue = SimpleNamespace(device_specifier=NETWORK, model='Niimbot/K3_W', label_size='niimbot60x40')
        return niimbot.DRIVER.send(queue, labels), made
    return send


def k3w(answers):
    beat = bytearray(B21S_BEAT[4:-3])
    beat[9] = 0
    return Printer({0xdc: p(0xdd, beat), **TAKEN, **answers})


def test_k3w_prints_each_label_on_a_connection_of_its_own(monkeypatch):
    # The second once its own label before fed out
    first = k3w({0xa3: [status(0, False), status(0, False), status(1, False)]})
    second = k3w({0xa3: [status(0, True), status(0, True), status(0, False), status(0, False), status(1, False)]})
    message, made = network(monkeypatch, first, second)([ROWS, ROWS])
    assert (message, made) == ('', [NETWORK, NETWORK])
    # Its heartbeat and roll asked once
    assert [packet[2] for packet in first.sent][:2] == [0xdc, 0x1a] and not {0xdc, 0x1a} & {packet[2] for packet in second.sent}
    assert second.sent[:4] == [p(0xa3, [1])] * 3 + [p(0x23, [1])] and second.sent[-1] == p(0xf3, [1])


def test_k3w_whose_connection_drops_while_its_printed_label_feeds_out_prints_the_next(monkeypatch):
    class Dropping(Printer):
        def sendall(self, data):
            # After the answer that it printed the page
            if data[2] == 0xa3 and self.sent.count(p(0xa3, [1])) >= 3:
                raise ConnectionResetError(104, 'Connection reset by peer')
            super().sendall(data)
    beat = bytearray(B21S_BEAT[4:-3])
    beat[9] = 0
    first = Dropping({0xdc: p(0xdd, beat), **TAKEN, 0xa3: [status(0, False), status(0, False), status(1, True)]})
    second = k3w({0xa3: [status(0, False), status(0, False), status(1, False)]})
    message, made = network(monkeypatch, first, second)([ROWS, ROWS])
    assert (message, len(made)) == ('', 2) and second.sent[-1] == p(0xf3, [1])


def test_k3w_still_feeding_out_its_own_label_too_long_is_not_told_as_another_job(monkeypatch):
    monkeypatch.setattr(protocol, 'BUSY_WAIT', 0.01)
    first = k3w({0xa3: [status(0, False), status(0, False), status(1, False)]})
    second = k3w({0xa3: status(1, True)})
    message, _ = network(monkeypatch, first, second)([ROWS, ROWS])
    assert message == 'The printer did not tell that it printed the label'
    assert not {0x23, 0xf3} & {packet[2] for packet in second.sent}


def test_k3w_busy_too_long_before_a_job_is_told_as_busy(monkeypatch):
    # Nor ended: the job it is busy with is another app's
    monkeypatch.setattr(protocol, 'BUSY_WAIT', 0.01)
    message, sent = printing(monkeypatch, 'K3_W', {0xa3: status(0, True)}, NETWORK, 'niimbot60x40')(ROWS)
    assert message == devices.JOB_BUSY and message in refusals.MESSAGES
    assert not {0x23, 0x21, 0x01, 0xf3} & {packet[2] for packet in sent}


def test_k3w_job_counts_its_time_once_the_printer_printed_a_label_of_another_app(monkeypatch):
    told = []
    for name in ('paused', 'resumed', 'counting'):
        monkeypatch.setattr(niimbot.progress, name, lambda device, *_, name=name: told.append((name, len(printer.sent))))
    monkeypatch.setattr(niimbot.progress, 'printed', lambda device, count: told.append(('printed', count)))
    printer = k3w({0xa3: [status(0, True), status(0, True), status(0, False), status(0, False), status(1, False)]})
    message, _ = network(monkeypatch, printer)([ROWS, ROWS])
    # Heartbeat, roll and three polls till it is idle, then each label printed
    assert (message, told) == ('', [('paused', 0), ('resumed', 5), ('counting', 5), ('printed', 1), ('printed', 2)])


def test_k3w_with_its_cover_open_is_not_printed_on_the_network(monkeypatch):
    printer = k3w({})
    printer.answers[0xdc] = [p(0xdd, bytes(B21S_BEAT[4:13]) + b'\x01' + bytes(B21S_BEAT[14:-3]))]
    message, _ = network(monkeypatch, printer)([ROWS])
    assert message == 'The cover of the printer is open' and not {0xa3, 0x23} & {packet[2] for packet in printer.sent}


def test_k3w_that_never_tells_the_page_printed_did_not_print_it(monkeypatch):
    monkeypatch.setattr(protocol, 'PRINT_WAIT', 0.01)
    started = time.monotonic()
    message, sent = printing(monkeypatch, 'K3_W', {0xa3: status(0, False)}, NETWORK, 'niimbot60x40')(ROWS)
    assert message == 'The printer did not tell that it printed the label' and sent[-1] == p(0xf3, [1])
    # Waited for as long as PRINT_WAIT is
    assert time.monotonic() - started < 5


@pytest.mark.parametrize('code, told', [(1, 'The cover of the printer is open'), (2, 'The printer has no labels')])
def test_k3w_that_answers_an_error_while_printing_tells_it(monkeypatch, code, told):
    # docs/protocol.md: 0xdb in place of an answer, also of a print status;
    # told at once, not asked again
    answers = {0xa3: [status(0, False), status(0, False), p(0xdb, [code]), status(1, False)]}
    message, sent = printing(monkeypatch, 'K3_W', answers, NETWORK, 'niimbot60x40')(ROWS)
    assert message == told and message in refusals.MESSAGES
    # Asked once, then ended
    assert sent[-2:] == [p(0xa3, [1]), p(0xf3, [1])]


def test_k3w_that_refuses_its_density_at_first_takes_it_asked_again(monkeypatch):
    # As a printer does a moment after a label
    answers = {0xa3: [status(0, False), status(0, False), status(1, False)], 0x21: [p(0x31, [0]), p(0x31, [1])]}
    message, sent = printing(monkeypatch, 'K3_W', answers, NETWORK, 'niimbot60x40')(ROWS)
    assert message == '' and [packet for packet in sent if packet[2] == 0x21] == [p(0x21, [3])] * 2


@pytest.mark.parametrize('started, told', [(p(0x02, [0]), 'The printer refused the label, the log of the server names the reason'),
                                           (None, 'The printer does not answer')])
def test_k3w_that_refuses_the_start_of_a_job_is_not_printed_on(monkeypatch, started, told):
    # And ended, also where it may have started it
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.05)
    answers = {0xa3: status(0, False), 0x01: started}
    message, sent = printing(monkeypatch, 'K3_W', answers, NETWORK, 'niimbot60x40')(ROWS)
    assert message == told
    assert not {0x13, 0x85, 0xe3} & {packet[2] for packet in sent} and sent[-1] == p(0xf3, [1])


@pytest.mark.parametrize('ended', [p(0xf4, [1]), None])
def test_k3w_that_does_not_answer_while_its_printed_label_feeds_out_printed_it(monkeypatch, ended):
    # Nor where its end goes unanswered
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.05)
    answers = {0xa3: [status(0, False), status(0, False), status(1, True), None], 0xf3: ended}
    message, sent = printing(monkeypatch, 'K3_W', answers, NETWORK, 'niimbot60x40')(ROWS)
    assert message == '' and sent[-1] == p(0xf3, [1])


def test_k3w_still_feeding_out_after_its_label_is_ended_all_the_same(monkeypatch):
    monkeypatch.setattr(protocol, 'FEED_WAIT', 0.01)
    answers = {0xa3: [status(0, False), status(0, False), status(1, True)]}
    message, sent = printing(monkeypatch, 'K3_W', answers, NETWORK, 'niimbot60x40')(ROWS)
    assert message == '' and sent[-1] == p(0xf3, [1])


def test_k3w_on_the_network_that_does_not_answer_is_told_so_at_once(monkeypatch):
    # Not as it was last: no answer owed comes on the next connection
    monkeypatch.setattr(niimbot, 'OWED_WAIT', 0.01)
    monkeypatch.setattr(protocol, 'ANSWER_WAIT', 0.05)
    printer = k3w({})
    monkeypatch.setattr(protocol, 'connect', lambda device, le=False: connection(printer))
    assert niimbot.DRIVER.status(NETWORK, 'Niimbot/K3_W')['status_type'] == 'Reply to status request'
    printer.answers[0xdc] = [None]
    with pytest.raises(protocol.NoAnswer):
        niimbot.DRIVER._status(NETWORK, 'Niimbot/K3_W')
    assert niimbot._owed == {}


@pytest.mark.parametrize('lid, errors', [(0, []), (1, ['The cover of the printer is open'])])
def test_k3w_on_the_network_tells_its_cover_and_roll_as_on_bluetooth(monkeypatch, lid, errors):
    # docs/protocol.md "Read-only queries": it answers both there
    printer = k3w({})
    printer.answers[0xdc] = [p(0xdd, bytes(B21S_BEAT[4:13]) + bytes([lid]) + bytes(B21S_BEAT[14:-3]))]
    monkeypatch.setattr(protocol, 'connect', lambda device, le=False: connection(printer))
    state = niimbot.DRIVER.status(NETWORK, 'Niimbot/K3_W')
    assert printer.sent == [p(0xdc, [1]), p(0x1a, [1])] and state['errors'] == errors


@pytest.mark.parametrize('device', [NETWORK, 'tcp://192.0.2.7:9100', 'tcp://printer.local', 'tcp://[2001:db8::7]:9100'])
def test_k3w_is_reached_on_port_9100(monkeypatch, device):
    connected = []
    monkeypatch.setattr(protocol.reach, 'create_connection', lambda address, timeout: connected.append(address) or Printer({}))
    assert any(pattern.fullmatch(device) for pattern in niimbot.DRIVER.device_patterns)
    protocol.Connection(device).s.close()
    assert connected == [devices.tcp_address(device, 9100)] and connected[0][1] == 9100


@pytest.mark.parametrize('model, over', [('B1', 'Bluetooth or USB'), ('K3', 'Bluetooth')])
def test_model_the_network_does_not_reach_is_not_asked_there(monkeypatch, model, over):
    printer = Printer({})
    monkeypatch.setattr(protocol, 'connect', lambda device, le=False: connection(printer))
    refused = f'The Niimbot {model} cannot be reached on the network, connect it on {over}'
    queue = SimpleNamespace(device_specifier=NETWORK, model=f'Niimbot/{model}', label_size='niimbot40x30')
    assert niimbot.DRIVER.send(queue, [ROWS]) == refused and refused in refusals.MESSAGES
    assert niimbot.DRIVER.status(NETWORK, f'Niimbot/{model}')['errors'] == [refused]
    # Kept as its state
    assert devices.status_cache[devices.lock_key(NETWORK)]['errors'] == [refused]
    assert printer.sent == []


@pytest.mark.parametrize('name, services, model', [
    ('M3-G123', [protocol.NIIMBOT_SERVICE], 'Niimbot/M3'), ('M3-Speaker', [], None),
    ('K3-Remote', [], None), ('B4-G123', [protocol.NIIMBOT_SERVICE], 'Niimbot/B4'),
    # Other names count by themselves, also the B1's and the N1's
    ('B3S_P-G123', [], 'Niimbot/B3S_P'), ('B1-G123', [], 'Niimbot/B1'), ('N1-G123', [], 'Niimbot/N1')])
def test_two_character_models_on_bluetooth_le_count_only_with_niimbots_service(name, services, model):
    found = niimbot.DRIVER.found_on_bluetooth({'address': '00:00:5E:00:53:21', 'name': name, 'le': True, 'services': services})
    assert found == ((DEVICE, model) if model else None)


@pytest.mark.parametrize('name', ['K3W-ABCD1234', 'K3_W-ABCD1234', 'B3S_P-ABCD1234', 'M3-ABCD1234'])
def test_newer_models_are_no_unknown_printers(name):
    # Also where the driver did not claim them, e.g. heard on classic Bluetooth
    assert unknown.on_bluetooth({'address': '00:00:5E:00:53:21', 'name': name, 'services': [protocol.NIIMBOT_SERVICE]}) is None


@pytest.mark.parametrize('model, taken', [('Niimbot/K3_W', True), ('Niimbot/B1', False), ('Niimbot/K3', False)])
def test_printers_takes_a_niimbot_on_the_network_only_where_the_network_reaches_it(model, taken):
    from app import _printer_list
    if taken:
        assert _printer_list(f'Shelf:{model}={NETWORK}') == [(model, NETWORK, 'Shelf')]
    else:
        with pytest.raises(ValueError):
            _printer_list(f'{model}={NETWORK}')
    # Elsewhere as before
    assert _printer_list(f'{model}={DEVICE}') == [(model, DEVICE)]


@pytest.mark.parametrize('model, refused', [('Niimbot/K3_W', ''), ('Niimbot/B1', 'The Niimbot B1 cannot be reached on the network, connect it on Bluetooth or USB')])
def test_settings_add_a_niimbot_on_the_network_only_where_the_network_reaches_it(monkeypatch, model, refused):
    from app.labeldesigner import adding
    from app.labeldesigner.drivers.brother import network as brother_network
    monkeypatch.setattr(brother_network, 'query_network_status', lambda device, model, label_printers_only=False: {'model': 'Unknown'})
    monkeypatch.setattr(adding, '_ipp_identity', lambda host: ({}, False))
    monkeypatch.setattr(adding, '_described', lambda host: (model, ''))
    monkeypatch.setattr(adding, '_state', lambda address, model: {})
    if refused:
        with pytest.raises(ValueError, match=refused):
            adding.identify('tcp://127.0.0.1', 'local')
        assert refused in refusals.MESSAGES
    else:
        found = adding.identify('tcp://127.0.0.1', 'local')
        assert (found['address'], found['model']) == ('tcp://127.0.0.1', model)


@pytest.mark.parametrize('name, services, told', [
    # A name of two characters without Niimbot's service is no printer, as it was not before
    ('B4-G123', [], None),
    # Names without their underscores, as niimbluelib names the models
    ('K3ITD-ABCD1234', [], 'Niimbot K3_ITD'), ('K3_ITD-ABCD1234', [], 'Niimbot K3_ITD'),
    ('B21PRO-ABCD1234', [protocol.NIIMBOT_SERVICE], None)])
def test_unknown_niimbot_names_are_looked_up_without_underscores(name, services, told):
    found = unknown.on_bluetooth({'address': '00:00:5E:00:53:21', 'name': name, 'services': services, 'le': True})
    assert (found and found['name']) == told


def test_k3w_on_the_network_counts_its_labels_off_the_labels_left(monkeypatch):
    # Its roll is read before the first label, see test_niimbot.py
    tag = bytes.fromhex('881d7e4fd9970000') + b'\x0810262260' + b'\x10PZ1G221322004205' + struct.pack('>HHBH', 276, 247, 1, 230)
    printer = k3w({0x1a: p(0x1b, tag), 0xa3: [status(0, False), status(0, False), status(1, False)]})
    message, _ = network(monkeypatch, printer)([ROWS])
    state = devices.status_cache[devices.lock_key(NETWORK)]
    assert message == '' and (state['labels_left'], state['roll_low']) == (23, True)
