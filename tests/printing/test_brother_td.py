"""Brother's TD-2 and TD-4 printers, after the raster command references of
the TD-2000 series (TD2000), the TD-2300D series (TD2300) and the TD-4D
series (TD4000), see drivers/brother/models.py."""

from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from app.labeldesigner import drivers, tape
from app.labeldesigner.drivers import backends, devices
from app.labeldesigner.drivers.base import Told, shown
from app.labeldesigner.drivers.brother import DRIVER, labels_td, network, usb
from app.labeldesigner.drivers.brother.commands import Raster
from app.labeldesigner.drivers.brother.raster import convert
from app.labeldesigner.label_names import label_printers, length_limits
from tests.helpers import EXAMPLE_FORMDATA, make_client, outcome, route_table, without_status
from app.labeldesigner import ipp
from tests.printing.test_ipp import attribute, response, state
from tests.printing.test_snmp import agent, fake_printer, query  # noqa: F401
from tests.printing.test_usb_jobs import COMPLETED, ERROR, PHASE_CHANGE, PRINTING, REPLY, WAITING, Clock, FakePrinter, send  # noqa: F401

ESC_I = b'\x1b\x69'
CONTINUOUS, DIE_CUT = 0x4A, 0x4B


def td_status(model_code, width, media_type=CONTINUOUS, length=0, kind=REPLY, phase=WAITING, errors=(0, 0)):
    """A status of a TD printer, as the references lay it out: series code
    35h, the media in mm, media sensor value 3Fh, mode 01h."""
    packet = bytearray(32)
    packet[0:6] = b'\x80\x20\x42\x35' + bytes([model_code]) + b'\x30'
    packet[8], packet[9] = errors
    packet[10], packet[11], packet[14], packet[15], packet[17] = width, media_type, 0x3F, 0x01, length
    packet[18], packet[19] = kind, phase
    return bytes(packet)


def job(model, label_size, image, cutter=False, **options):
    raster = Raster(model, cutter=cutter)
    convert(raster, [image], label_size, **options)
    return bytes(raster.data)


def test_continuous_roll_of_the_td_2000_series_as_in_its_reference():
    # TD2000 2.1: 200 bytes of invalidate, ESC @, ESC i a 01h, the print
    # information of its example of 58 mm at 300 dpi (C6h 0Ah 3Ah 00h, 266
    # lines), its 3 mm of margins (23h 00h) and no compression. 2.3.5: 12 pins
    # right and left of 648, 84 bytes a row (g 00h 54h).
    row = b'\x00\x0f' + b'\xff' * 80 + b'\xf0\x00'
    assert job('TD-2130N', 'td2-300-58', Image.new('1', (648, 266), 0)) == (
        b'\x00' * 200 + b'\x1b\x40' + ESC_I + b'\x61\x01'
        + ESC_I + b'\x7a\xc6\x0a\x3a\x00\x0a\x01\x00\x00\x00\x00'
        + ESC_I + b'\x64\x23\x00' + b'\x4d\x00'
        + (b'\x67\x00\x54' + row) * 266 + b'\x1a')


def test_td_2000_series_prints_fast_without_cut_commands():
    # No ESC i M, A or K in its command list (TD2000 3.), the quality flag
    # 40h only for quality; 203 dpi: 24 dots of margins, 56 bytes a row
    data = job('TD-2120N', 'td2-58', Image.new('1', (440, 100), 1), hq=False, cut=True)
    assert data.startswith(b'\x00' * 200 + b'\x1b\x40' + ESC_I + b'\x61\x01' + ESC_I + b'\x7a\x86\x0a\x3a\x00\x64\x00')
    assert ESC_I + b'\x64\x18\x00\x4d\x00\x67\x00\x38' in data
    assert all(ESC_I + command not in data for command in (b'\x4d', b'\x41', b'\x4b', b'\x53', b'\x21'))
    assert data.endswith(b'\x1a')


def test_die_cut_label_of_the_td_2300d_series_as_in_its_reference():
    # TD2300 4.1: 661 bytes of invalidate, ESC @, ESC i a 01h, ESC i ! 00h
    # for the status while printing, the print information of its example of
    # 51 x 26 mm (8Eh 0Bh 33h 1Ah, 230 lines at 300 dpi), auto cut (ESC i M
    # 40h), each label (ESC i A 01h), at the end (ESC i K 08h) with the cutter
    # attached, no margins on die-cut labels (4.3.3), and ESC i a FFh after
    # the job. 4.3.5: 67 pins left of 563, 66 right, 87 bytes a row: the
    # first column of the label is the pin next to the left margin.
    image = Image.new('1', (563, 230), 1)
    ImageDraw.Draw(image).line((0, 0, 0, 229), fill=0)
    row = b'\x00' * 78 + b'\x08' + b'\x00' * 8
    assert job('TD-2310D-300', 'td23-300-51x26', image, cutter=True) == (
        b'\x00' * 661 + b'\x1b\x40' + ESC_I + b'\x61\x01' + ESC_I + b'\x21\x00'
        + ESC_I + b'\x7a\x8e\x0b\x33\x1a\xe6\x00\x00\x00\x00\x00'
        + ESC_I + b'\x4d\x40' + ESC_I + b'\x41\x01' + ESC_I + b'\x4b\x08' + ESC_I + b'\x64\x00\x00' + b'\x4d\x00'
        + (b'\x67\x00\x57' + row) * 230 + b'\x1a' + ESC_I + b'\x61\xff')


@pytest.mark.parametrize('model, invalidate', [('TD-4420DN', 350), ('TD-4425DN', 661)])
def test_continuous_roll_of_the_td_4d_series_without_its_cutter(model, invalidate):
    # TD4000 NULL: 350 or 661 bytes of invalidate by the model; 4.1: 3 mm of
    # margins at 203 dpi (18h 00h); 4.3.5: 22 pins right and left of 788 on
    # 102 mm, 104 bytes a row; no cut commands without the cutter attached
    row = b'\x00\x00\x03' + b'\xff' * 98 + b'\xc0\x00\x00'
    assert job(model, 'td4-102', Image.new('1', (788, 100), 0), cut=True) == (
        b'\x00' * invalidate + b'\x1b\x40' + ESC_I + b'\x61\x01' + ESC_I + b'\x21\x00'
        + ESC_I + b'\x7a\x86\x0a\x66\x00\x64\x00\x00\x00\x00\x00'
        + ESC_I + b'\x64\x18\x00' + b'\x4d\x00'
        + (b'\x67\x00\x68' + row) * 100 + b'\x1a' + ESC_I + b'\x61\xff')


@pytest.mark.parametrize('cut, commands', [
    # ESC i M 40h, ESC i A 01h and ESC i K 08h (TD4000 4.1, ESC i K), or not
    # cut at the end
    (True, ESC_I + b'\x4d\x40' + ESC_I + b'\x41\x01' + ESC_I + b'\x4b\x08'), (False, ESC_I + b'\x4b\x00')])
def test_cut_with_the_cutter_attached(cut, commands):
    data = job('TD-4520DN', 'td4-300-102x152', Image.new('1', (1164, 1728), 1), cutter=True, cut=cut)
    information = data.index(ESC_I + b'\x7a')
    assert data[information + 13:information + 13 + len(commands) + 5] == commands + ESC_I + b'\x64\x00\x00'


@pytest.mark.parametrize('model, label_size, lines, cutter, printed', [
    # The cutter cuts no shorter than 20 mm: 160 lines at 203 dpi, 236 at 300
    # dpi (TD2300 and TD4000 4.3.4)
    ('TD-4420DN', 'td4-58', 100, True, 160), ('TD-2350D-300', 'td23-300-58', 76, True, 236),
    ('TD-4420DN', 'td4-58', 160, True, 160), ('TD-4420DN', 'td4-58', 100, False, 100),
    ('TD-2120N', 'td2-58', 96, True, 96)])
def test_shortest_label_the_cutter_cuts(model, label_size, lines, cutter, printed):
    label = labels_td.BY_ID[label_size]
    image = Image.new('1', (label.dots_printable[0], lines), 0)
    data = job(model, label_size, image, cutter=cutter)
    rows = data.count(b'\x67\x00' + bytes([Raster(model).spec.number_bytes_per_row]))
    assert rows == printed
    # The print in the middle of the label
    blank = (printed - lines) // 2
    information = data.index(ESC_I + b'\x7a')
    assert data[information + 7:information + 9] == printed.to_bytes(2, 'little')
    first = data.index(b'\x67\x00')
    width = Raster(model).spec.number_bytes_per_row + 3
    assert data[first + blank * width + 3:first + (blank + 1) * width] != bytes(width - 3)
    assert blank == 0 or data[first + 3:first + width] == bytes(width - 3)


@pytest.mark.parametrize('model, label_size, margins, row_bytes', [
    # TD4000 and TD2300 4.1: 3 mm are 24h 00h at 300 dpi, 18h 00h at 203 dpi
    ('TD-4520DN', 'td4-300-102', b'\x24\x00', 160), ('TD-2350D-300', 'td23-300-58', b'\x24\x00', 87),
    ('TD-2350D', 'td23-58', b'\x18\x00', 59), ('TD-2135NWB', 'td2-300-57', b'\x23\x00', 84)])
def test_margins_and_rows_of_a_continuous_roll(model, label_size, margins, row_bytes):
    label = labels_td.BY_ID[label_size]
    data = job(model, label_size, Image.new('1', (label.dots_printable[0], 150), 1))
    assert ESC_I + b'\x64' + margins + b'\x4d\x00\x67\x00' + bytes([row_bytes]) in data


@pytest.mark.parametrize('label_size, pins', [
    # TD2000 2.3.5, TD2300 and TD4000 4.3.5: pins right of, in and left of the print area
    ('td2-51x26', (33, 382, 33)), ('td2-60x60', (0, 448, 0)), ('td2-300-30x30', (177, 318, 177)),
    ('td23-300-57', (29, 637, 30)), ('td4-76x26', (123, 585, 124)), ('td4-90', (68, 695, 69)),
    ('td4-300-58', (315, 649, 316)), ('td4-300-102x152', (58, 1164, 58))])
def test_print_area_on_the_print_head(label_size, pins):
    label = labels_td.BY_ID[label_size]
    head = Raster(label.models[0]).pixel_width
    assert (label.offset_r, label.dots_printable[0], head - label.offset_r - label.dots_printable[0]) == pins


@pytest.mark.parametrize('model, label_size, lines, flags', [
    # TD2000 2.3.2, TD2300 and TD4000 4.3.2: print area lengths of die-cut
    # labels; the TD-2000 series with the quality flag
    ('TD-2120N', 'td2-51x26', 157, 0xCE), ('TD-2310D', 'td23-51x26', 156, 0x8E), ('TD-4410D', 'td4-102x152', 1170, 0x8E),
    ('TD-4555DNWB', 'td4-300-102x152', 1728, 0x8E), ('TD-2135N', 'td2-300-40x60', 638, 0xCE)])
def test_die_cut_labels_are_printed_in_their_print_area(model, label_size, lines, flags):
    label = labels_td.BY_ID[label_size]
    assert label.dots_printable[1] == lines
    data = job(model, label_size, Image.new('1', label.dots_printable, 1))
    information = data.index(ESC_I + b'\x7a')
    assert data[information + 3:information + 9] == bytes([flags, 0x0B, *label.tape_size]) + lines.to_bytes(2, 'little')


def test_a_label_drawn_lying_is_turned():
    assert job('TD-4420DN', 'td4-102x152', Image.new('1', (1170, 788), 1)) == job(
        'TD-4420DN', 'td4-102x152', Image.new('1', (788, 1170), 1))


@pytest.mark.parametrize('model_code, model', [
    # TD2000 4. (status, p. 22), TD2300 5.2.1, TD4000 5.2.1
    (0x33, 'TD-2020'), (0x35, 'TD-2120N'), (0x36, 'TD-2130N'), (0x48, 'TD-2135NWB'),
    (0x54, 'TD-2310D'), (0x55, 'TD-2310D-300'), (0x5A, 'TD-2320DSA'), (0x67, 'TD-2350DSA-300'),
    (0x37, 'TD-4410D'), (0x41, 'TD-4520DN'), (0x42, 'TD-4550DNWB'), (0x43, 'TD-4210D'), (0x6A, 'TD-4215D'),
    (0x70, 'TD-4555DNWB'),
    # Left out: linerless models, the TD-2030A and the TD-4510D
    (0x58, 'Unknown'), (0x71, 'Unknown'), (0x44, 'Unknown'), (0x39, 'Unknown')])
def test_model_of_the_status(model_code, model):
    assert usb.parse_status(td_status(model_code, 102))['model'] == model


@pytest.mark.parametrize('model_code, width, media_type, length, model, size', [
    (0x38, 102, DIE_CUT, 152, 'TD-4420DN', 'td4-102x152'), (0x41, 102, CONTINUOUS, 0, 'TD-4520DN', 'td4-300-102'),
    (0x35, 51, DIE_CUT, 26, 'TD-2120N', 'td2-51x26'), (0x36, 40, DIE_CUT, 60, 'TD-2130N', 'td2-300-40x60'),
    (0x57, 57, CONTINUOUS, 0, 'TD-2320D-300', 'td23-300-57'), (0x6F, 76, DIE_CUT, 26, 'TD-4455DNWB', 'td4-76x26')])
def test_roll_of_the_status(model_code, width, media_type, length, model, size):
    # Media types 4Ah and 4Bh: TD2000 4. (4), TD2300 5.2.6, TD4000 5.2.5
    state = usb.parse_status(td_status(model_code, width, media_type, length))
    assert (state['model'], state['media_category'], state['errors']) == (model, 'RD', [])
    found = tape.in_printer(state, model, '', '62')
    assert (found.id, found.known) == (size, True)


@pytest.mark.parametrize('errors, expected', [
    # TD2300 5.2.3 and 5.2.4, TD4000 5.2.2 and 5.2.3
    ((0x02, 0), ['End of media (die-cut size only)']), ((0x04, 0), ['Tape cutter jam']),
    ((0, 0x10), ['Cover opened while printing (Except QL-500)']),
    ((0, 0x40), ['Media cannot be fed (also when the media end is detected)'])])
def test_errors_of_the_status(errors, expected):
    assert usb.parse_status(td_status(0x38, 102, errors=errors))['errors'] == expected


def test_status_over_snmp(agent):
    # The model and roll of its status, as of the other Brother network printers
    state = query(agent, td_status(0x42, 102, DIE_CUT, 50), model='QL-800')
    assert (state['model'], state['media_width'], state['media_length'], state['media_type']) == (
        'TD-4550DNWB', 102, 50, 'Die-cut labels')
    assert query(agent, td_status(0x38, 102, errors=(0, 0x10)))['errors'] == ['The cover is open']
    assert query(agent, td_status(0x38, 102, errors=(0x02, 0)))['errors'] == ['The labels are used up']


def test_announced_on_the_network():
    service = {'service': '_pdl-datastream._tcp.local', 'address': '192.0.2.5', 'port': 9100,
               'txt': {'ty': 'Brother TD-4420DN', 'usb_mdl': 'TD-4420DN'}}
    assert DRIVER.announced(service) == ('tcp://192.0.2.5', 'TD-4420DN')
    assert network.label_printer_model('Brother TD-2135NWB') == 'TD-2135NWB'


@pytest.mark.parametrize('name, configured, model', [
    # As Brother names the TD-2300D models of each resolution (TD2300_GUIDE,
    # LabelCLT; TD2300 4.2.1 and 5.2.1)
    ('Brother TD-2350D (300 dpi)', None, 'TD-2350D-300'), ('Brother TD-2310D (300 DPI)', 'TD-2310D', 'TD-2310D-300'),
    ('Brother TD-2350D (203 dpi)', 'TD-2350D-300', 'TD-2350D'),
    # Named without it, a configured model of the other resolution wins
    ('Brother TD-2350D', 'TD-2350D-300', 'TD-2350D-300'), ('Brother TD-2350D', None, 'TD-2350D'),
    ('Brother TD-2350D', 'QL-800', 'TD-2350D'), ('Brother TD-2320D', 'TD-2350D-300', 'TD-2320D'),
    # Other printers as before
    ('Brother QL-810W', 'QL-800', 'QL-810W'), ('Brother TD-4520DN', 'TD-4420DN', 'TD-4520DN'),
    ('Brother MFC-L3760CDW series', 'TD-2350D-300', None)])
def test_model_of_a_name_on_the_network(name, configured, model):
    assert network.label_printer_model(name, configured) == model


@pytest.mark.parametrize('name, configured, model', [
    ('Brother TD-2350D (300 dpi)', 'QL-800', 'TD-2350D-300'), ('Brother TD-2350D', 'TD-2350D-300', 'TD-2350D-300'),
    ('Brother TD-2350D', 'TD-2350D', 'TD-2350D')])
def test_printer_of_300_dpi_on_ipp_only(fake_printer, name, configured, model):
    fake_printer['body'] = response(attribute(0x41, 'printer-make-and-model', name.encode()), state(ipp.IDLE))
    assert network.query_network_status('tcp://127.0.0.1', configured)['model'] == model


def test_printer_of_300_dpi_over_snmp(agent):
    # The model code tells the resolution, whatever is configured
    assert query(agent, td_status(0x55, 58), model='TD-2310D')['model'] == 'TD-2310D-300'
    assert query(agent, td_status(0x54, 58), model='TD-2310D-300')['model'] == 'TD-2310D'


@pytest.mark.parametrize('txt, model', [
    ({'ty': 'Brother TD-2350D (300 dpi)', 'usb_mdl': 'TD-2350D'}, 'TD-2350D-300'),
    ({'ty': 'Brother TD-2350D', 'usb_mdl': 'TD-2350D'}, 'TD-2350D')])
def test_announced_printer_of_300_dpi(txt, model):
    service = {'service': '_pdl-datastream._tcp.local', 'address': '192.0.2.5', 'port': 9100, 'txt': txt}
    assert DRIVER.announced(service) == ('tcp://192.0.2.5', model)


@pytest.mark.parametrize('name, configured', [('Brother TD-2350D', 'TD-2350D-300'), ('Brother TD-2350D (300 dpi)', 'QL-800')])
def test_label_of_a_printer_of_300_dpi_on_ipp_only_is_made_for_it(fake_printer, monkeypatch, tmp_path, name, configured):
    # Not as for 203 dpi, two thirds as large
    fake_printer['body'] = response(attribute(0x41, 'printer-make-and-model', name.encode()), state(ipp.IDLE))
    sent = []
    monkeypatch.setattr(network, 'send', lambda data, device: sent.append(data))
    monkeypatch.setattr(network, 'NETWORK_JOB_POLL', 0.01)
    client = make_client(tmp_path, model=configured, printer='tcp://127.0.0.1')
    model = client.get('/labeldesigner/api/printer_status').get_json()['model']
    assert model == 'TD-2350D-300'
    # As the label designer prints, with the model of the status
    r = client.post('/labeldesigner/api/print', data=dict(EXAMPLE_FORMDATA, label_size='td23-300-58', model=model))
    assert outcome(client, r) == ('printed', '')
    assert ESC_I + b'\x64\x24\x00\x4d\x00\x67\x00\x57' in sent[0]


@pytest.mark.parametrize('product, model', [
    # TD2000, Appendix A
    (0x2055, 'TD-2020'), (0x2057, 'TD-2120N'), (0x2058, 'TD-2130N'), (0x20F6, None), (0x20F7, 'TD-2125N'),
    (0x20F8, 'TD-2125NWB'), (0x20F9, 'TD-2135N'), (0x20FA, 'TD-2135NWB'),
    # A QL-800 tells its model in its status
    (0x209B, None)])
@pytest.mark.parametrize('device', ['file:///dev/usb/lp0', 'usb://0x04f9:0x2057'])
def test_td_2000_series_known_by_its_product_id(monkeypatch, device, product, model):
    monkeypatch.setattr(devices, 'usb_ids', lambda device: (0x04F9, product))
    monkeypatch.setattr(devices, 'usb_device_id', lambda device: '')
    assert DRIVER.model_of(device) == model
    assert drivers.resolve(device, 'QL-800') == (drivers.BROTHER, model or 'QL-800')


def test_product_ids_of_other_makers_are_none(monkeypatch):
    monkeypatch.setattr(devices, 'usb_ids', lambda device: (0x0922, 0x2057))
    assert DRIVER.model_of('file:///dev/usb/lp0') is None
    assert DRIVER.model_of('tcp://192.0.2.5') is None and DRIVER.model_of(None) is None


def test_name_of_a_td_2300d_model_is_that_of_either_resolution(monkeypatch):
    assert DRIVER.told('MFG:Brother;MDL:TD-2310D;') == Told('TD-2310D', resolution=False)
    assert DRIVER.told('MFG:Brother;MDL:TD-2310D (300 dpi);') == Told('TD-2310D-300')
    assert DRIVER.told('MFG:Brother;MDL:TD-4420DN;') == Told('TD-4420DN')
    # Shared over USB/IP, a 300 dpi one keeps the model configured
    monkeypatch.setattr(devices, 'usb_device_id', lambda device, connect=True: 'MFG:Brother;MDL:TD-2310D;')
    assert drivers.resolve('usbip://192.0.2.1', 'TD-2310D-300') == (drivers.BROTHER, 'TD-2310D-300')
    assert drivers.resolve('usbip://192.0.2.1', 'QL-800') == (drivers.BROTHER, 'TD-2310D')


def test_td_2300d_models_of_300_dpi_are_shown_as_those_of_203_dpi():
    assert (shown('TD-2310D-300'), shown('TD-2350DSA-300'), shown('TD-4420DN')) == ('TD-2310D', 'TD-2350DSA', 'TD-4420DN')
    assert DRIVER.capabilities('TD-2310D-300')['model_shown'] == 'TD-2310D'
    assert DRIVER.resolution_problem('TD-2310D-300', True) == 'The TD-2310D cannot print at 600 dpi, turn off 600 dpi printing'


def test_capabilities():
    caps = {model: DRIVER.capabilities(model) for model in labels_td.MODELS}
    # The TD-2000 series takes no cut commands, its labels are torn off
    assert {model for model, c in caps.items() if not c['cutter']} == {
        'TD-2020', 'TD-2120N', 'TD-2125N', 'TD-2125NWB', 'TD-2130N', 'TD-2135N', 'TD-2135NWB'}
    assert not any(c['manual_cutter'] or c['high_res'] or c['sensing'] or c['half_cut'] for c in caps.values())
    # Only the TD-2000 series takes a quality flag
    assert caps['TD-2120N']['qualities'] == ['fast', 'quality'] and caps['TD-4420DN']['qualities'] == ['quality']
    assert caps['TD-4420DN']['leaves_turned'] and caps['TD-4420DN']['colors'] == 'black'
    # The cutter of the others is an option (TD2300 and TD4000 4.3.4)
    assert {model for model, c in caps.items() if c['cutter_option']} == {model for model, c in caps.items() if c['cutter']}
    assert not DRIVER.capabilities('QL-800')['cutter_option']


def test_td_printers_take_only_their_rolls():
    assert tape.takes('TD-4420DN') == ['td4-58', 'td4-76', 'td4-90', 'td4-102', 'td4-51x26', 'td4-76x26', 'td4-102x50',
                                       'td4-102x152']
    assert tape.takes('TD-2350D-300') == ['td23-300-57', 'td23-300-58', 'td23-300-51x26']
    assert len(tape.takes('TD-2120N')) == 9 and all(size.startswith('td2-') for size in tape.takes('TD-2125NWB'))
    assert '62' not in tape.takes('TD-4520DN') and not any(size.startswith('td') for size in tape.takes('QL-1100'))
    assert label_printers(labels_td.BY_ID['td4-300-102x152']) == ['TD-4520DN', 'TD-4525DN', 'TD-4550DNWB', 'TD-4555DNWB']


@pytest.mark.parametrize('model, speed', [
    # mm/s as Brother's user's guides give them, see models.py
    ('TD-2120N', 152.4), ('TD-2135NWB', 152.4), ('TD-2350D-300', 152.4), ('TD-4210D', 127), ('TD-4420DN', 203.2),
    ('TD-4425DN', 203), ('TD-4550DNWB', 152.4)])
def test_print_speed(model, speed):
    assert DRIVER.print_speed(model, True, False)[0] == speed


def test_quality_is_slower_only_where_the_printer_takes_it():
    from app.labeldesigner.drivers.brother.models import QL_BESIDES, QUALITY_SLOWER
    # Only the TD-2000 series takes the flag of print quality
    assert DRIVER.print_speed('TD-4420DN', False, False) == DRIVER.print_speed('TD-4420DN', True, False) == (203.2, QL_BESIDES)
    assert DRIVER.print_speed('TD-2120N', False, False) == (152.4 / QUALITY_SLOWER, QL_BESIDES * QUALITY_SLOWER)


@pytest.mark.parametrize('label_size, name', [
    # With Brother's codes where its pages name them
    ('td4-102x152', '102 x 152 mm die-cut (RD-S02E1)'), ('td4-300-102x50', '102 x 50 mm die-cut (RD-S03E1)'),
    ('td4-76x26', '76 x 26 mm die-cut (RD-S04E1)'), ('td23-51x26', '51 x 26 mm die-cut (RD-S05E1)'),
    ('td4-102', '102 mm endless (RD-S01E2)'), ('td2-300-58', '58 mm endless (RD-S07E5)'),
    ('td4-90', '90 mm endless (RD)'), ('td2-30x30', '30 x 30 mm die-cut (RD)')])
def test_names_of_the_rolls(label_size, name):
    assert DRIVER.label_names[label_size] == name


@pytest.mark.parametrize('label_size, limits', [
    # Margins of 3 mm, the shortest print of 12 mm (TD2000 2.3.4, TD4000
    # 4.3.4) or 6.4 mm (TD2300 4.3.4), the longest of 1000 or 3000 mm
    ('td2-58', (18.1, 1000, 3.0)), ('td2-300-57', (18, 1000, 3.0)), ('td23-58', (12.5, 3000, 3.0)),
    ('td4-300-102', (18.1, 3000, 3.0))])
def test_lengths_of_a_continuous_roll(label_size, limits):
    shortest, longest, margin = length_limits(labels_td.BY_ID[label_size])
    assert (shortest, longest, round(margin, 1)) == limits


def test_label_too_long_is_refused():
    from app.labeldesigner import refusals
    assert DRIVER.length_problem('TD-2120N', 7993, False) == 'Labels on the TD-2120N can be at most 1000 mm long'
    assert DRIVER.length_problem('TD-4420DN', 23977, False) == ''
    assert DRIVER.length_problem('TD-2310D-300', 35434, False) == 'Labels on the TD-2310D can be at most 3000 mm long'
    assert 'Labels on the TD-2120N can be at most 1000 mm long' in refusals.MESSAGES
    assert 'The TD-4420DN cannot print at 600 dpi, turn off 600 dpi printing' in refusals.MESSAGES
    assert 'The label size 90 mm endless (RD) cannot be printed on a QL-1100' in refusals.MESSAGES


@pytest.mark.parametrize('saved, model, printed', [
    # A 4 x 6 in label of any driver, also Brother's DK-11241, and the 102 mm DK-22243
    ('zpl102x152', 'TD-4420DN', 'td4-102x152'), ('tspl300-102x152', 'TD-4520DN', 'td4-300-102x152'),
    ('dymo102x152', 'TD-4425DN', 'td4-102x152'), ('102x152', 'TD-4550DNWB', 'td4-300-102x152'),
    ('102', 'TD-4410D', 'td4-102'),
    # The same roll of another TD series or resolution
    ('td2-51x26', 'TD-4420DN', 'td4-51x26'), ('td4-300-51x26', 'TD-2310D', 'td23-51x26'),
    ('td23-58', 'TD-2130N', 'td2-300-58'), ('td2-300-40x60', 'TD-2125N', 'td2-40x60'),
    # No TD roll of that paper
    ('62', 'TD-4420DN', '62'), ('zpl102x51', 'TD-4420DN', 'zpl102x51'), ('td2-60x60', 'TD-4420DN', 'td2-60x60')])
def test_label_for_the_same_paper(saved, model, printed):
    assert DRIVER.label_for(saved, model) == printed
    assert tape.same_paper(saved, model) == printed


def test_a_td_label_prints_on_the_same_paper_of_other_drivers():
    assert drivers.for_model('Zebra/ZPL').label_for('td4-102x152', 'Zebra/ZPL') == 'zpl102x152'
    assert drivers.for_model('DYMO/LabelWriter-4XL').label_for('td4-300-102x152', 'DYMO/LabelWriter-4XL') == 'dymo102x152'


@pytest.mark.parametrize('saved, model, printed', [
    # The DK rolls of the same paper on the wide QL printers
    ('td4-102x152', 'QL-1100', '102x152'), ('td4-300-102x152', 'QL-1050', '102x152'), ('td4-102', 'QL-1115NWB', '102'),
    # Other QL printers and rolls keep the label size
    ('td4-102x152', 'QL-800', 'td4-102x152'), ('td4-102', 'QL-700', 'td4-102'), ('td4-76', 'QL-1100', 'td4-76'),
    ('td4-102x152', 'QL-9999', 'td4-102x152')])
def test_rd_roll_on_a_ql_printer(saved, model, printed):
    assert DRIVER.label_for(saved, model) == printed


def page(model_code=0x38, printing_seconds=0.0):
    """The messages of a page of a TD printer with the status notification
    on: printing, completed, waiting to receive (TD4000 8.1)."""
    return [(0, td_status(model_code, 102, kind=PHASE_CHANGE, phase=PRINTING)),
            (printing_seconds, td_status(model_code, 102, kind=COMPLETED)),
            (0, td_status(model_code, 102, kind=PHASE_CHANGE, phase=WAITING))]


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(usb, 'time', clock)
    return clock


def test_job_confirmed_by_the_status_messages(clock, monkeypatch):
    info = send(monkeypatch, FakePrinter(clock, page(printing_seconds=2) * 2), [152, 152])
    assert (info['did_print'], info['ready_for_next_job'], info['confirmed']) == (True, True, 2)


def test_error_while_printing(clock, monkeypatch):
    fake = FakePrinter(clock, [page()[0], (1, td_status(0x38, 102, kind=ERROR, errors=(0, 0x10)))])
    info = send(monkeypatch, fake, [152])
    assert not info['did_print']
    assert usb.print_failure(info) == ('The printer reports: The cover is open. '
                                       'The label prints once the cover is closed, do not print it again')


def test_labels_printed_through_the_api(clock, monkeypatch, tmp_path):
    jobs = []

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, [])
            jobs.append(self)

        def write(self, data, timeout=None, request=False):
            super().write(data)
            if self.written.endswith(b'\x1a' + ESC_I + b'\x61\xff'):
                self.messages = page() * self.written.count(ESC_I + b'\x7a')
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    without_status(monkeypatch)
    client = make_client(tmp_path, model='TD-4420DN', printer='file:///dev/usb/lp0')
    data = dict(EXAMPLE_FORMDATA, label_size='td4-102x152', print_count='2')
    assert outcome(client, client.post('/labeldesigner/api/print', data=data)) == ('printed', '')
    written = jobs[-1].written
    # Each label a job of its own, as on the QL printers
    assert written.count(b'\x00' * 350 + b'\x1b\x40' + ESC_I + b'\x61\x01' + ESC_I + b'\x21\x00') == 2
    assert written.count(ESC_I + b'\x7a\x8e\x0b\x66\x98\x92\x04\x00\x00\x00\x00') == 2
    assert written.count(b'\x1a' + ESC_I + b'\x61\xff') == 2 and written.endswith(b'\x1a' + ESC_I + b'\x61\xff')


class _Answering:
    """A TD printer on USB that answers ESC i S with its status."""

    def __init__(self, status):
        self.status, self.unread = status, b''

    def write(self, data, timeout=None, request=False):
        if data.endswith(ESC_I + b'\x53'):
            self.unread += self.status

    def read(self, length=32):
        data, self.unread = self.unread[:length], self.unread[length:]
        return data

    def dispose(self):
        pass


@pytest.mark.parametrize('device_id', ['MFG:Brother;CMD:XPP;MDL:TD-2350D (300 dpi);', 'MFG:Brother;MDL:TD-2350D;'])
def test_found_on_usb_by_the_model_its_device_id_names(tmp_path, monkeypatch, device_id):
    # Also where it names no raster commands and its model with the resolution
    from app.labeldesigner import printer as printer_module
    device = 'usb://0x04f9:0x2111/000A1B2C3D4E'
    monkeypatch.setattr(devices, 'usb_device_id', lambda spec, connect=True: device_id if spec == device else '')
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: ([(device, device_id)], []))
    monkeypatch.setattr(printer_module, 'USB_PRINTER_DEVICES', [])
    monkeypatch.setattr(usb, 'get_printer', lambda spec: _Answering(td_status(0x63, 58)))
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = '?'
    found = client.get('/labeldesigner/api/printer_status').get_json()['printers']
    assert [(p['path'], p['model']) for p in found][0] == (device, 'TD-2350D-300')
    assert found[0]['tape']['id'] == 'td23-300-58'


def test_cutter_is_a_setting_of_printers_whose_cutter_is_an_option():
    from app.labeldesigner import printer_settings, refusals
    assert printer_settings.checked({'cutter': '1'}, 'TD-4420DN') == {'cutter': '1'}
    assert printer_settings.checked({'cutter': '0'}, 'TD-2350D-300') == {'cutter': '0'}
    for model in ('TD-2120N', 'QL-800', 'Zebra/ZPL'):
        with pytest.raises(ValueError, match=printer_settings.NO_CUTTER_OPTION):
            printer_settings.checked({'cutter': '1'}, model)
    with pytest.raises(ValueError, match='^settings are'):
        printer_settings.checked({'cutter': 'yes'}, 'TD-4420DN')
    assert printer_settings.NO_CUTTER_OPTION in refusals.MESSAGES
    data = {'printers': {printer_settings.key('tcp://192.0.2.5'): {'cutter': '1', 'cut': 'last'}}}
    assert printer_settings.of_printer(data, 'tcp://192.0.2.5', 'TD-4420DN') == {'cutter': '1', 'cut': 'last'}
    assert printer_settings.of_printer(data, 'tcp://192.0.2.5', 'QL-800') == {'cut': 'last'}
    # It goes to the job, not to the label
    assert printer_settings.for_printing({'cutter': '1', 'cut': 'last'}, 'TD-4420DN', {}) == {'cut': 'last'}


@pytest.mark.parametrize('attached', [None, '1'])
def test_cuts_only_with_the_cutter_attached(clock, monkeypatch, tmp_path, attached):
    jobs = []

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, [])
            jobs.append(self)

        def write(self, data, timeout=None, request=False):
            super().write(data)
            if self.written.endswith(b'\x1a' + ESC_I + b'\x61\xff'):
                self.messages = page()
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    without_status(monkeypatch)
    client = make_client(tmp_path, empty_repo=True, model='TD-4420DN', printer='file:///dev/usb/lp0')
    if attached:
        r = client.post('/labeldesigner/api/settings', data={'printer': 'file:///dev/usb/lp0', 'model': 'TD-4420DN', 'cutter': attached})
        assert r.status_code == 200, r.get_json()
    data = dict(EXAMPLE_FORMDATA, label_size='td4-102x152', cut='each')
    assert outcome(client, client.post('/labeldesigner/api/print', data=data)) == ('printed', '')
    assert (ESC_I + b'\x4d\x40' + ESC_I + b'\x41\x01' + ESC_I + b'\x4b\x08' in jobs[-1].written) == bool(attached)
    assert (ESC_I + b'\x4b' in jobs[-1].written) == bool(attached)


@pytest.mark.parametrize('attached', [False, True])
def test_feed_cuts_only_with_the_cutter_attached(attached):
    from app.labeldesigner.drivers.brother import raster
    queue = SimpleNamespace(model='TD-4420DN', label_size='td4-102', cutter=attached)
    assert (ESC_I + b'\x4d\x40' in raster.feed(queue).data) == attached


@pytest.mark.parametrize('attached, label_size, feed', [
    (None, 'td4-102', 'paper'), ('1', 'td4-102', 'cut'), (None, 'td4-102x152', 'label'), ('1', 'td4-102x152', 'cut_label')])
def test_fed_and_cut_only_with_the_cutter_attached(clock, monkeypatch, tmp_path, attached, label_size, feed):
    jobs = []

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, [])
            jobs.append(self)

        def write(self, data, timeout=None, request=False):
            super().write(data)
            if self.written.endswith(b'\x1a' + ESC_I + b'\x61\xff'):
                self.messages = page()
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    without_status(monkeypatch)
    client = make_client(tmp_path, empty_repo=True, model='TD-4410D', printer='file:///dev/usb/lp0')
    changes = {'label_size': label_size, **({'cutter': attached} if attached else {})}
    r = client.post('/labeldesigner/api/settings', data={'printer': 'file:///dev/usb/lp0', 'model': 'TD-4410D', **changes})
    assert r.status_code == 200, r.get_json()
    # The status tells API users what the printer does without its cutter, as the label designer shows it
    shown = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert (shown['feed'], shown.get('caps', {}).get('cutter', True)) == (feed, bool(attached))
    answer = client.post('/labeldesigner/api/feed', data={'printer': 'file:///dev/usb/lp0', 'model': 'TD-4410D'})
    assert outcome(client, answer) == ('printed', '')
    assert (ESC_I + b'\x4d\x40' in jobs[-1].written) == bool(attached)


@pytest.mark.parametrize('device_id, model, problem', [
    # A device ID that names no resolution is of either
    ('MFG:Brother;CMD:XPP;MDL:TD-2350D;', 'TD-2350D-300', ''), ('MFG:Brother;CMD:XPP;MDL:TD-2350D;', 'TD-2350D', ''),
    # One that names it, or another model
    ('MFG:Brother;CMD:XPP;MDL:TD-2350D (300 dpi);', 'TD-2350D-300', ''),
    ('MFG:Brother;CMD:XPP;MDL:TD-2350D (300 dpi);', 'TD-2350D', 'wrong'),
    ('MFG:Brother;CMD:XPP;MDL:TD-4420DN;', 'TD-2350D-300', 'wrong')])
def test_job_for_a_printer_shared_over_usbip_of_either_resolution(monkeypatch, device_id, model, problem):
    from app.labeldesigner import printer
    from app.labeldesigner.drivers import usbip
    monkeypatch.setattr(usbip, 'connect', lambda address: SimpleNamespace(device_id=device_id))
    queue = printer.PrinterQueue(model, 'usbip://192.0.2.7/1-1', 'td23-300-58' if model.endswith('-300') else 'td23-58', resolved=True)
    assert queue._model_problem() == (printer.WRONG_MODEL if problem else '')


@pytest.mark.parametrize('make_and_model, device_id, model', [
    # The name or the device ID that tells the resolution
    ('Brother TD-2350D (300 dpi)', 'MFG:Brother;CMD:XPP;MDL:TD-2350D;', 'TD-2350D-300'),
    ('Brother TD-2350D (300 dpi)', '', 'TD-2350D-300'),
    ('Brother TD-2350D', 'MFG:Brother;CMD:XPP;MDL:TD-2350D (300 dpi);', 'TD-2350D-300'),
    ('Brother TD-2350D', 'MFG:Brother;CMD:XPP;MDL:TD-2350D;', 'TD-2350D'), ('Brother QL-810W', '', 'QL-810W')])
def test_printer_of_300_dpi_added_by_what_it_tells_over_ipp(fake_printer, monkeypatch, make_and_model, device_id, model):
    # Its status names no model, e.g. over SNMP
    from app.labeldesigner import adding
    from tests.printing.test_adding import identity
    monkeypatch.setattr(network, 'query_network_status', lambda device, model='Unknown', **kwargs: {'model': 'Unknown'})
    fake_printer['body'] = identity(make_and_model, device_id)
    assert adding.identify('tcp://127.0.0.1', 'local')['model'] == model


@pytest.mark.parametrize('cut, printed', [(True, 160), (False, 100)])
def test_only_a_label_the_cutter_cuts_is_lengthened(cut, printed):
    # Not cut, it is the length it was made, as the preview shows it
    label = labels_td.BY_ID['td4-58']
    data = job('TD-4420DN', 'td4-58', Image.new('1', (label.dots_printable[0], 100), 0), cutter=True, cut=cut)
    assert data.count(b'\x67\x00' + bytes([Raster('TD-4420DN').spec.number_bytes_per_row])) == printed


def test_a_dk_label_and_an_rd_roll_are_the_same_paper_on_brother_printers_only():
    # Other drivers keep Brother's die-cut labels as saved, see test_dymo.py,
    # and QL printers those of other drivers
    assert drivers.for_model('Zebra/ZPL').label_for('102x152', 'Zebra/ZPL') == '102x152'
    assert drivers.for_model('DYMO/LabelWriter-4XL').label_for('102', 'DYMO/LabelWriter-4XL') == '102'
    assert DRIVER.label_for('zpl102x152', 'QL-1100') == 'zpl102x152'
    assert (DRIVER.label_for('102x152', 'TD-4420DN'), DRIVER.label_for('td4-102x152', 'QL-1100')) == ('td4-102x152', '102x152')


def test_settings_of_a_printer_ask_its_capabilities_once(monkeypatch):
    from app.labeldesigner import printer_settings
    asked = []
    capabilities = DRIVER.capabilities
    monkeypatch.setattr(DRIVER, 'capabilities', lambda model: asked.append(model) or capabilities(model))
    data = {'printers': {printer_settings.key('tcp://192.0.2.5'): {'cutter': '1', 'side': 'left', 'sensing': 'gap'}}}
    assert printer_settings.of_printer(data, 'tcp://192.0.2.5', 'TD-4420DN') == {'cutter': '1'}
    assert asked == ['TD-4420DN']


def test_lengths_of_labels_the_cutter_lengthens():
    # As long as they come out: 160 lines at 203 dpi, how long sending them may take
    from app.labeldesigner.drivers.brother import raster
    from app.labeldesigner.label import LabelContent, LabelOrientation, LabelType
    queue = SimpleNamespace(model='TD-4420DN', device_specifier='/dev/usb/lp0', label_size='td4-58', cut='each', half_cut=True,
                            chain=False, cutter=True)
    assert raster.feed(queue).page_lengths == [pytest.approx(160 / 203 * 25.4)]
    # A small picture, made as wide as the roll
    label = SimpleNamespace(label_type=LabelType.ENDLESS_LABEL, label_orientation=LabelOrientation.STANDARD,
                            label_content=LabelContent.IMAGE_BW, generate=lambda: Image.new('1', (100, 30), 1))
    job = raster.render(queue, [{'label': label, 'high_res': False, 'fast': True, 'cut': True}])
    assert job.page_lengths == [pytest.approx(160 / 203 * 25.4)]


@pytest.mark.parametrize('cut, rows, lengths', [
    # Each label is a piece of its own
    ('each', [160, 160], [160, 160]),
    # Both labels are one piece of 88 lines, the last one gets what it lacks
    ('last', [44, 116], [44, 116]),
    # Nothing is cut
    ('none', [44, 44], [44, 44])])
def test_pieces_the_cutter_cuts_are_at_least_20_mm_long(cut, rows, lengths):
    # 160 lines at 203 dpi, the print in the middle of the label lengthened
    from app.labeldesigner.drivers.brother import raster
    from app.labeldesigner.label import LabelContent, LabelOrientation, LabelType
    queue = SimpleNamespace(model='TD-4420DN', device_specifier='/dev/usb/lp0', label_size='td4-58', cut=cut, half_cut=True,
                            chain=False, cutter=True)
    # A small picture, made as wide as the roll: 44 lines
    label = SimpleNamespace(label_type=LabelType.ENDLESS_LABEL, label_orientation=LabelOrientation.STANDARD,
                            label_content=LabelContent.IMAGE_BW, generate=lambda: Image.new('1', (100, 10), 1))
    cuts = {'each': [True, True], 'last': [False, True], 'none': [False, False]}[cut]
    job = raster.render(queue, [{'label': label, 'high_res': False, 'fast': True, 'cut': each} for each in cuts])
    row = b'\x67\x00' + bytes([Raster('TD-4420DN').spec.number_bytes_per_row])
    assert [page.count(row) for page in job.data.split(ESC_I + b'\x7a')[1:]] == rows
    # How long sending them may take
    assert job.page_lengths == [pytest.approx(lines / 203 * 25.4) for lines in lengths]


@pytest.mark.parametrize('attached, cut, copies, shown, rows', [
    (None, 'each', '2', 39, [39, 39]),
    ('1', 'each', '2', 160, [160, 160]),
    # The strip of all labels is cut: a label alone is lengthened, of two
    # the last one by what the strip lacks, the first one shown stays
    ('1', 'last', '1', 160, [160]), ('1', 'last', '2', 39, [39, 121]),
    ('1', 'none', '2', 39, [39, 39])])
def test_a_label_the_cutter_cuts_is_made_as_long_as_it_prints(clock, monkeypatch, tmp_path, attached, cut, copies, shown, rows):
    # The label designer shows it so, the print in its middle
    import base64
    import io
    import json
    jobs = []

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, [])
            jobs.append(self)

        def write(self, data, timeout=None, request=False):
            super().write(data)
            if self.written.endswith(b'\x1a' + ESC_I + b'\x61\xff'):
                self.messages = page() * self.written.count(ESC_I + b'\x7a')
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    without_status(monkeypatch)
    client = make_client(tmp_path, empty_repo=True, model='TD-2350D', printer='file:///dev/usb/lp0')
    if attached:
        r = client.post('/labeldesigner/api/settings', data={'printer': 'file:///dev/usb/lp0', 'model': 'TD-2350D', 'cutter': attached})
        assert r.status_code == 200, r.get_json()
    data = dict(EXAMPLE_FORMDATA, label_size='td23-58', text=json.dumps([{'text': 'A', 'size': '20'}]), high_res='0',
                printer='file:///dev/usb/lp0', model='TD-2350D', cut=cut, print_count=copies)
    preview = client.post('/labeldesigner/api/preview', data=data)
    assert preview.status_code == 200, preview.get_json()
    answer = client.post('/labeldesigner/api/print?return_format=png', data=data).get_json()
    assert answer['state'] == 'printed', answer
    with Image.open(io.BytesIO(preview.data)) as previewed, Image.open(io.BytesIO(base64.b64decode(answer['image']))) as first:
        assert (previewed.size[1], first.size[1]) == (shown, shown)
    row = b'\x67\x00' + bytes([Raster('TD-2350D').spec.number_bytes_per_row])
    assert [page.count(row) for page in jobs[-1].written.split(ESC_I + b'\x7a')[1:]] == rows


def test_printers_found_on_the_network_keep_the_model_they_announce(monkeypatch, tmp_path):
    # PRINTER_MODEL is that of PRINTER_PRINTER alone: TD-2350D printers that
    # announce no resolution, answering neither over SNMP nor over IPP, are
    # those of 203 dpi, not printed at 1.5 times the size
    from app.labeldesigner import printer
    service = {'service': '_pdl-datastream._tcp.local', 'port': 9100, 'txt': {'ty': 'Brother TD-2350D', 'usb_mdl': 'TD-2350D'}}
    monkeypatch.setattr(printer, 'NETWORK_DISCOVERY', True)
    monkeypatch.setattr(printer, '_discovered', None)
    monkeypatch.setattr(printer.mdns, 'discover', lambda: [dict(service, addresses=[address], address=address)
                                                           for address in ('192.168.1.94', '192.168.1.95')])
    monkeypatch.setattr(printer, 'USB_PRINTER_DEVICES', [])
    monkeypatch.setattr(devices, 'ARP_TABLE', str(tmp_path / 'arp'))
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: ([], []))
    monkeypatch.setattr(network, 'query_network_status', lambda device, model='Unknown', label_printers_only=False:
                        network.network_printer(device, model))
    client = make_client(tmp_path, model='TD-2350D-300')
    client.application.config['PRINTER_PRINTER'] = '?'
    found = client.get('/labeldesigner/api/printer_status').get_json()['printers']
    assert sorted((p['path'], p['model']) for p in found if p['path'].startswith('tcp://')) == [
        ('tcp://192.168.1.94', 'TD-2350D'), ('tcp://192.168.1.95', 'TD-2350D')]


def test_feed_reads_the_printer_settings_once(clock, monkeypatch, tmp_path):
    from app.labeldesigner import printer_settings

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, [])

        def write(self, data, timeout=None, request=False):
            super().write(data)
            if self.written.endswith(b'\x1a' + ESC_I + b'\x61\xff'):
                self.messages = page()
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    without_status(monkeypatch)
    client = make_client(tmp_path, empty_repo=True, model='TD-4410D', printer='file:///dev/usb/lp0')
    r = client.post('/labeldesigner/api/settings', data={'printer': 'file:///dev/usb/lp0', 'model': 'TD-4410D', 'cutter': '1'})
    assert r.status_code == 200, r.get_json()
    read = []
    of_printer = printer_settings.of_printer
    monkeypatch.setattr(printer_settings, 'of_printer', lambda *args, **kwargs: read.append(args[1]) or of_printer(*args, **kwargs))
    answer = client.post('/labeldesigner/api/feed', data={'printer': 'file:///dev/usb/lp0', 'model': 'TD-4410D'})
    assert outcome(client, answer) == ('printed', '')
    assert read == ['file:///dev/usb/lp0']


def test_status_tells_what_a_printer_told_of_itself_once(monkeypatch, tmp_path):
    from app.labeldesigner import routes
    without_status(monkeypatch)
    client = make_client(tmp_path, empty_repo=True, model='TD-4410D', printer='file:///dev/usb/lp0')
    asked = []
    own_caps = routes._own_caps
    monkeypatch.setattr(routes, '_own_caps', lambda device, *args: asked.append(device) or own_caps(device, *args))
    printers = client.get('/labeldesigner/api/printer_status').get_json()['printers']
    assert printers[0]['caps'] == {'cutter': False} and printers[0]['feed'] == 'paper'
    assert sorted(asked) == sorted(p['path'] for p in printers)


def test_job_length_is_along_the_tape():
    # A label 100 lines long on 102 mm tape takes 12.5 mm, not as much as the tape is wide
    from app.labeldesigner.drivers.brother import raster
    from app.labeldesigner.label import LabelContent, LabelOrientation, LabelType
    queue = SimpleNamespace(model='TD-4420DN', device_specifier='/dev/usb/lp0', label_size='td4-102', cut='none', half_cut=True,
                            chain=False, cutter=False)
    label = SimpleNamespace(label_type=LabelType.ENDLESS_LABEL, label_orientation=LabelOrientation.STANDARD,
                            label_content=LabelContent.IMAGE_BW, generate=lambda: Image.new('1', (788, 100), 1))
    job = raster.render(queue, [{'label': label, 'high_res': False, 'fast': True, 'cut': False}])
    assert job.page_lengths == [pytest.approx(100 / 203 * 25.4)]


def _cutting_td(tmp_path, monkeypatch, **settings):
    """A TD-2350D on USB with its cutter attached, its status not asked."""
    without_status(monkeypatch)
    client = make_client(tmp_path, empty_repo=True, model='TD-2350D', printer='file:///dev/usb/lp0')
    r = client.post('/labeldesigner/api/settings', data={'printer': 'file:///dev/usb/lp0', 'model': 'TD-2350D', 'cutter': '1', **settings})
    assert r.status_code == 200, r.get_json()
    return client


SHORT = dict(EXAMPLE_FORMDATA, label_size='td23-58', high_res='0', text='[{"text": "A", "size": "20"}]')


def _previewed(client, **values) -> int:
    """The lines of the preview of a short label along the tape, 39 as made."""
    import io
    r = client.post('/labeldesigner/api/preview', data=dict(SHORT, **values))
    assert r.status_code == 200, r.get_json()
    with Image.open(io.BytesIO(r.data)) as shown:
        return shown.size[1]


def test_preview_knows_the_cutter_without_asking_the_printer(monkeypatch, tmp_path):
    from app.labeldesigner import printer_settings
    client = _cutting_td(tmp_path, monkeypatch)
    read = []

    def device_id(device, connect=True):
        read.append(device)
        return ''
    monkeypatch.setattr(devices, 'usb_device_id', device_id)
    monkeypatch.setattr(printer_settings, 'usb_device_id', device_id)
    assert _previewed(client, printer='file:///dev/usb/lp0', model='TD-2350D') == 160
    assert read == []
    # One no longer there is previewed as made
    assert _previewed(client, printer='Gone', model='TD-2350D') == 39


@pytest.mark.parametrize('values', [{'printer': 'file:///dev/usb/lp0'}, {}])
def test_preview_without_a_model_is_of_the_model_printing_takes(monkeypatch, tmp_path, values):
    assert _previewed(_cutting_td(tmp_path, monkeypatch), **values) == 160


def test_preview_is_cut_as_printing_cuts(monkeypatch, tmp_path):
    client = _cutting_td(tmp_path, monkeypatch)
    # cut_once: after the last of two labels, the first one shown stays
    assert _previewed(client, model='TD-2350D', cut_once='1', print_count='2') == 39
    r = client.post('/labeldesigner/api/preview', data=dict(SHORT, model='TD-2350D', cut='sometimes'))
    assert (r.status_code, r.get_json()['message']) == (400, 'cut must be each, last or none')


def test_preview_lengthened_at_the_resolution_of_its_label_size(monkeypatch, tmp_path):
    # 20 mm of a label made for DK 62 at 300 dpi, on a TD-2350D of 203 dpi
    assert _previewed(_cutting_td(tmp_path, monkeypatch), model='TD-2350D', label_size='62') == 236


def test_saved_label_and_picture_alone_are_shown_as_the_cutter_cuts_them(monkeypatch, tmp_path):
    import io
    import json
    import os
    from app.labeldesigner import printer, routes
    client = _cutting_td(tmp_path, monkeypatch)
    with open(os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], 'short.json'), 'w') as f:
        json.dump(SHORT, f)
    r = client.get('/labeldesigner/api/repository/preview', query_string={'name': 'short.json', 'printer': 'file:///dev/usb/lp0',
                                                                          'model': 'TD-2350D'})
    assert r.status_code == 200, r.get_json()
    with Image.open(io.BytesIO(r.data)) as shown:
        assert shown.size[1] == 160
    # A picture alone, e.g. of Homebox or the webhook, as the queue shows it
    queue = printer.PrinterQueue('TD-2350D', 'file:///dev/usb/lp0', 'td23-58', resolved=True)
    queue.cutter = True
    label = routes._image_label(Image.new('1', (100, 10), 0), 'td23-58', routes.LabelOrientation.STANDARD, 'black_and_white')
    queue.add_label_to_queue(label)
    assert queue.check().image.size[1] == 160


def test_a_cable_flag_is_shown_as_long_as_the_cutter_cuts_it(clock, monkeypatch, tmp_path):
    # The whole flag is lengthened, its wrap stays in its middle, both halves alike
    jobs = []

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, [])
            jobs.append(self)

        def write(self, data, timeout=None, request=False):
            super().write(data)
            if self.written.endswith(b'\x1a' + ESC_I + b'\x61\xff'):
                self.messages = page()
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    client = _cutting_td(tmp_path, monkeypatch)
    flag = {'cable_flag': '1', 'cable_diameter': '1', 'model': 'TD-2350D', 'printer': 'file:///dev/usb/lp0'}
    assert _previewed(client, **flag) == 160
    answer = client.post('/labeldesigner/api/print', data=dict(SHORT, cut='each', **flag))
    assert outcome(client, answer) == ('printed', '')
    assert jobs[-1].written.count(b'\x67\x00' + bytes([Raster('TD-2350D').spec.number_bytes_per_row])) == 160


@pytest.mark.parametrize('cut, listed, lines', [('each', 'A\nB', [160, 160]), ('last', 'A', [160]), ('last', 'A\nB', [39, 121]),
                                                ('none', 'A\nB', [39, 39])])
def test_a_list_is_shown_and_printed_as_the_cutter_cuts_it(clock, monkeypatch, tmp_path, cut, listed, lines):
    # One label of each line, the first one shown, as the labels of copies
    import base64
    import io
    jobs = []

    class Backend(FakePrinter):
        def __init__(self, device_specifier):
            super().__init__(clock, [])
            jobs.append(self)

        def write(self, data, timeout=None, request=False):
            super().write(data)
            if self.written.endswith(b'\x1a' + ESC_I + b'\x61\xff'):
                self.messages = page() * self.written.count(ESC_I + b'\x7a')
    monkeypatch.setattr(backends, 'KernelPrinter', Backend)
    client = _cutting_td(tmp_path, monkeypatch)
    values = {'model': 'TD-2350D', 'printer': 'file:///dev/usb/lp0', 'cut': cut, 'list': listed}
    assert _previewed(client, **values) == lines[0]
    answer = client.post('/labeldesigner/api/print?return_format=png', data=dict(SHORT, **values)).get_json()
    assert answer['state'] == 'printed', answer
    with Image.open(io.BytesIO(base64.b64decode(answer['image']))) as first:
        assert first.size[1] == lines[0]
    row = b'\x67\x00' + bytes([Raster('TD-2350D').spec.number_bytes_per_row])
    assert [page.count(row) for page in jobs[-1].written.split(ESC_I + b'\x7a')[1:]] == lines


def _found_on_the_network(monkeypatch, tmp_path, rounds, told=None):
    """A client whose search finds the TD-2350D printers that announce no
    resolution at the addresses of each of rounds, one round per status, as
    printers that answer neither over SNMP nor over IPP, but those of told,
    whose status names that model."""
    from app.labeldesigner import printer
    service = {'service': '_pdl-datastream._tcp.local', 'port': 9100, 'txt': {'ty': 'Brother TD-2350D', 'usb_mdl': 'TD-2350D'}}
    found = iter(rounds)
    monkeypatch.setattr(printer, 'NETWORK_DISCOVERY', True)
    monkeypatch.setattr(printer, 'DISCOVERY_INTERVAL', 0)
    monkeypatch.setattr(printer, 'FOUND_KEPT', 3600)
    monkeypatch.setattr(printer, '_discovered', None)
    monkeypatch.setattr(printer.mdns, 'discover', lambda: [dict(service, addresses=[address], address=address) for address in next(found)])
    monkeypatch.setattr(printer, 'USB_PRINTER_DEVICES', [])
    monkeypatch.setattr(devices, 'ARP_TABLE', str(tmp_path / 'arp'))
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: ([], []))
    monkeypatch.setattr(network, 'query_network_status', lambda device, model='Unknown', label_printers_only=False:
                        network.network_printer(device, (told or {}).get(device, model)))
    # PRINTER_MODEL is that of PRINTER_PRINTER alone
    client = make_client(tmp_path, model='TD-2350D-300')
    client.application.config['PRINTER_PRINTER'] = '?'
    return client


def _listed(client, monkeypatch) -> dict:
    from app.labeldesigner import printer
    # The search runs again with each status
    monkeypatch.setattr(printer, '_last_scan_ts', 0)
    printers = client.get('/labeldesigner/api/printer_status').get_json()['printers']
    return {p['path']: p['model'] for p in printers if p['path'].startswith('tcp://')}


def test_printers_found_that_name_no_resolution_keep_their_model(monkeypatch, tmp_path):
    # Also while one of them misses rounds of the search, as a busy one does
    a, b = '192.168.1.94', '192.168.1.95'
    client = _found_on_the_network(monkeypatch, tmp_path, [[a, b], [a], [a, b], [a], [b]])
    for _ in range(5):
        assert _listed(client, monkeypatch) == {f'tcp://{a}': 'TD-2350D', f'tcp://{b}': 'TD-2350D'}


def test_printer_found_whose_status_tells_300_dpi_prints_at_300_dpi(monkeypatch, tmp_path):
    # Over SNMP its raster status, or over IPP its name, names the model
    sent = []
    monkeypatch.setattr(network, 'send', lambda data, device: sent.append(data))
    monkeypatch.setattr(network, 'NETWORK_JOB_POLL', 0.01)
    client = _found_on_the_network(monkeypatch, tmp_path, [['192.168.1.94']] * 3, told={'tcp://192.168.1.94': 'TD-2350D-300'})
    assert _listed(client, monkeypatch) == {'tcp://192.168.1.94': 'TD-2350D-300'}
    r = client.post('/labeldesigner/api/print', data=dict(SHORT, label_size='td23-300-58', printer='tcp://192.168.1.94'))
    assert outcome(client, r) == ('printed', '')
    # 3 mm fed before the print and 87 bytes a line at 300 dpi
    assert ESC_I + b'\x64\x24\x00\x4d\x00\x67\x00\x57' in sent[0]


def test_printer_keeps_the_model_it_told_while_it_does_not_answer(monkeypatch):
    # The 300 dpi model told over SNMP, then SNMP times out, is skipped for a
    # while, and IPP refuses: not the model of 203 dpi it was found as
    from app.labeldesigner import snmp
    answers = iter([(td_status(0x63, 58), 3)])

    def get_values(host, oids, port, timeout):
        answer = next(answers, None)
        if answer is None:
            raise TimeoutError('timed out')
        return answer

    def refused(*args, **kwargs):
        raise ConnectionRefusedError(111, 'Connection refused')
    monkeypatch.setattr(snmp, 'get_values', get_values)
    monkeypatch.setattr(ipp, 'get_printer_attributes', refused)
    monkeypatch.setattr(network, '_snmp_unavailable', {})
    for _ in range(3):
        assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'


def test_printer_found_by_its_mac_address_naming_no_resolution_is_the_203_dpi_model(fake_printer, monkeypatch, tmp_path):
    # As one announced: its base model, the status decides, not PRINTER_MODEL
    from app.labeldesigner import printer
    arp = tmp_path / 'arp'
    arp.write_text('IP address       HW type     Flags       HW address            Mask     Device\n'
                   f'127.0.0.1        0x1         0x2         {network.MAC_ADDRESS_PREFIXES[0]}:00:00:01     *        eth0\n')
    monkeypatch.setattr(devices, 'ARP_TABLE', str(arp))
    monkeypatch.setattr(printer, 'NETWORK_DISCOVERY', False)
    monkeypatch.setattr(printer, 'USB_PRINTER_DEVICES', [])
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: ([], []))
    fake_printer['body'] = response(attribute(0x41, 'printer-make-and-model', b'Brother TD-2350D'), state(ipp.IDLE))
    client = make_client(tmp_path, model='TD-2350D-300')
    client.application.config['PRINTER_PRINTER'] = '?'
    printers = client.get('/labeldesigner/api/printer_status').get_json()['printers']
    assert [(p['path'], p['model']) for p in printers if p['path'].startswith('tcp://')] == [('tcp://127.0.0.1', 'TD-2350D')]


def test_printer_found_by_its_mac_address_that_answers_nothing_is_the_configured_model(monkeypatch, tmp_path):
    # Answering nothing, e.g. a QL-810W switched off, it is the model configured
    from app.labeldesigner import printer, snmp

    def refused(*args, **kwargs):
        raise ConnectionRefusedError(111, 'Connection refused')

    def timed_out(*args, **kwargs):
        raise TimeoutError('timed out')
    arp = tmp_path / 'arp'
    arp.write_text('IP address       HW type     Flags       HW address            Mask     Device\n'
                   f'192.168.1.94     0x1         0x2         {network.MAC_ADDRESS_PREFIXES[0]}:00:00:01     *        eth0\n')
    monkeypatch.setattr(devices, 'ARP_TABLE', str(arp))
    monkeypatch.setattr(printer, 'NETWORK_DISCOVERY', False)
    monkeypatch.setattr(printer, 'USB_PRINTER_DEVICES', [])
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: ([], []))
    monkeypatch.setattr(snmp, 'get_values', timed_out)
    monkeypatch.setattr(ipp, 'get_printer_attributes', refused)
    monkeypatch.setattr(network, '_snmp_unavailable', {})
    client = make_client(tmp_path, model='QL-810W')
    client.application.config['PRINTER_PRINTER'] = '?'
    printers = client.get('/labeldesigner/api/printer_status').get_json()['printers']
    assert [(p['path'], p['model']) for p in printers if p['path'].startswith('tcp://')] == [('tcp://192.168.1.94', 'QL-810W')]


def test_a_name_of_no_resolution_is_not_kept_as_told(fake_printer, monkeypatch):
    # "Brother TD-2350D" over IPP names either: the model configured later is taken, not the one guessed before
    fake_printer['body'] = response(attribute(0x41, 'printer-make-and-model', b'Brother TD-2350D'), state(ipp.IDLE))
    assert network.query_network_status('tcp://127.0.0.1', 'TD-2350D')['model'] == 'TD-2350D'
    assert network.query_network_status('tcp://127.0.0.1', 'TD-2350D-300')['model'] == 'TD-2350D-300'


def test_a_printer_forgotten_is_asked_afresh_for_its_model(monkeypatch):
    # E.g. one removed from the settings, another may take its address
    from app.labeldesigner import snmp
    answers = iter([(td_status(0x63, 58), 3)])

    def get_values(host, oids, port, timeout):
        answer = next(answers, None)
        if answer is None:
            raise TimeoutError('timed out')
        return answer

    def refused(*args, **kwargs):
        raise ConnectionRefusedError(111, 'Connection refused')
    monkeypatch.setattr(snmp, 'get_values', get_values)
    monkeypatch.setattr(ipp, 'get_printer_attributes', refused)
    monkeypatch.setattr(network, '_snmp_unavailable', {})
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    devices.forget('tcp://192.0.2.5')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D'


def _asked(monkeypatch, *answers, during=lambda: None):
    """SNMP gives each of answers in turn, raising an exception given, then
    times out; IPP refuses. during() runs while SNMP is asked."""
    from app.labeldesigner import snmp
    told = iter(answers)

    def get_values(host, oids, port, timeout):
        during()
        answer = next(told, TimeoutError('timed out'))
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(snmp, 'get_values', get_values)
    monkeypatch.setattr(ipp, 'get_printer_attributes', _refused)
    monkeypatch.setattr(network, '_snmp_unavailable', {})
    monkeypatch.setattr(network, 'SNMP_RETRY', 0)


def _refused(*args, **kwargs):
    raise ConnectionRefusedError(111, 'Connection refused')


def _named(monkeypatch, name):
    monkeypatch.setattr(ipp, 'get_printer_attributes', lambda *args, **kwargs: {
        'printer-make-and-model': name, 'printer-state': ipp.IDLE})


def _at(monkeypatch, tmp_path, *macs):
    """The ARP table has 192.0.2.5 at each of macs, of one interface each."""
    arp = tmp_path / 'arp'
    monkeypatch.setattr(devices, 'ARP_TABLE', str(arp))
    arp.write_text('IP address HW type Flags HW address Mask Device\n'
                   + ''.join(f'192.0.2.5 0x1 0x2 {mac} * eth{i}\n' for i, mac in enumerate(macs)))


KEY = 'tcp://192.0.2.5:9100'


def test_a_name_of_another_model_of_no_resolution_drops_the_model_told(monkeypatch):
    # Another printer took the address and names its model over IPP only
    _asked(monkeypatch, (td_status(0x63, 58), 3))
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2320D')['model'] == 'TD-2350D-300'
    _named(monkeypatch, 'Brother TD-2320D')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2320D')['model'] == 'TD-2320D'
    _asked(monkeypatch)
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2320D')['model'] == 'TD-2320D'


def test_a_name_naming_no_model_keeps_the_model_told(monkeypatch):
    # E.g. the printer names itself with a suffix
    _asked(monkeypatch, (td_status(0x63, 58), 3))
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    _named(monkeypatch, 'Brother TD-2350D series')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    assert network._told_models[KEY] == 'TD-2350D-300'


def test_a_status_of_no_known_model_keeps_the_model_told(monkeypatch):
    _asked(monkeypatch, (td_status(0x63, 58), 3), (td_status(0x01, 58), 3))
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'


def test_a_status_told_while_the_printer_is_forgotten_is_not_kept(monkeypatch, tmp_path):
    # Removed from the settings while its status query waits for SNMP
    _at(monkeypatch, tmp_path, '00:80:77:00:00:01')
    _asked(monkeypatch, (td_status(0x63, 58), 3), during=lambda: devices.forget('tcp://192.0.2.5'))
    network.query_network_status('tcp://192.0.2.5', 'TD-2350D')
    assert KEY not in network._told_models and KEY not in network._answered_by and KEY not in devices.status_cache
    _asked(monkeypatch)
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D'


def test_a_name_told_while_the_printer_is_forgotten_is_not_kept(monkeypatch):
    _asked(monkeypatch)

    def attributes(*args, **kwargs):
        devices.forget('tcp://192.0.2.5')
        return {'printer-make-and-model': 'Brother TD-2350D (300 dpi)', 'printer-state': ipp.IDLE}
    monkeypatch.setattr(ipp, 'get_printer_attributes', attributes)
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    assert KEY not in network._told_models and KEY not in devices.status_cache


def test_a_printer_forgotten_is_asked_over_snmp_again_at_once(monkeypatch):
    # The printer without SNMP left, one with SNMP took its address
    _asked(monkeypatch, TimeoutError('timed out'), (td_status(0x63, 58), 3))
    monkeypatch.setattr(network, 'SNMP_RETRY', 60)
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D'
    devices.forget('tcp://192.0.2.5')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'


def test_snmp_failing_while_the_printer_is_forgotten_is_not_kept(monkeypatch):
    _asked(monkeypatch, TimeoutError('timed out'), during=lambda: devices.forget('tcp://192.0.2.5'))
    network.query_network_status('tcp://192.0.2.5', 'TD-2350D')
    assert network._snmp_unavailable == {}


def test_another_device_at_the_address_drops_the_model_told(monkeypatch, tmp_path):
    # E.g. a printer found on the network left and DHCP gave its address to another
    _at(monkeypatch, tmp_path, '00:80:77:00:00:01')
    _asked(monkeypatch, (td_status(0x63, 58), 3))
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    # Not in the ARP table, or on two interfaces, it is still the printer that told its model
    _at(monkeypatch, tmp_path)
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    _at(monkeypatch, tmp_path, '00:80:77:00:00:02', '00:80:77:00:00:03')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    _at(monkeypatch, tmp_path, '00:80:77:00:00:02')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D'


def test_another_device_at_the_address_is_asked_afresh(monkeypatch, tmp_path):
    # The printer without SNMP left, one with SNMP got its address: nothing
    # the first told, not even that SNMP failed, is kept for it
    _at(monkeypatch, tmp_path, '00:80:77:00:00:01')
    _asked(monkeypatch, TimeoutError('timed out'), (td_status(0x57, 58), 3))
    monkeypatch.setattr(network, 'SNMP_RETRY', 60)
    _named(monkeypatch, 'Brother TD-2350D (300 dpi)')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    _at(monkeypatch, tmp_path, '00:80:77:00:00:02')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2320D')['model'] == 'TD-2320D-300'
    # What it told is kept for it
    monkeypatch.setattr(ipp, 'get_printer_attributes', _refused)
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2320D')['model'] == 'TD-2320D-300'


def test_another_device_at_the_address_is_not_given_the_status_kept(monkeypatch, tmp_path):
    # Also of a printer that told no model it is known by
    _at(monkeypatch, tmp_path, '00:80:77:00:00:01')
    _asked(monkeypatch, (td_status(0x01, 58), 3))
    network.query_network_status('tcp://192.0.2.5', 'TD-2350D')
    assert KEY in devices.status_cache
    _at(monkeypatch, tmp_path, '00:80:77:00:00:02')
    network.query_network_status('tcp://192.0.2.5', 'TD-2350D')
    assert KEY not in devices.status_cache


def test_a_printer_first_asked_is_known_by_the_device_that_answered(monkeypatch):
    # The ARP table has its address only once it was asked
    tables = iter([{}, {'192.0.2.5': {'00:80:77:00:00:01'}}])
    monkeypatch.setattr(devices, 'hardware_addresses', lambda: next(tables, {'192.0.2.5': {'00:80:77:00:00:02'}}))
    _asked(monkeypatch, (td_status(0x63, 58), 3))
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D'


def test_a_status_query_reads_the_arp_table_once(monkeypatch):
    read = []
    monkeypatch.setattr(devices, 'hardware_addresses', lambda: read.append(1) or {'192.0.2.5': {'00:80:77:00:00:01'}})
    _asked(monkeypatch, (td_status(0x63, 58), 3))
    network.query_network_status('tcp://192.0.2.5', 'TD-2350D')
    network.query_network_status('tcp://192.0.2.5', 'TD-2350D')
    assert len(read) == 2


def test_a_printer_on_two_interfaces_is_found_by_its_mac_address(monkeypatch, tmp_path):
    arp = tmp_path / 'arp'
    monkeypatch.setattr(devices, 'ARP_TABLE', str(arp))
    arp.write_text('IP address HW type Flags HW address Mask Device\n'
                   f'192.0.2.5 0x1 0x2 {network.MAC_ADDRESS_PREFIXES[0]}:00:00:01 * eth0\n'
                   '192.0.2.5 0x1 0x2 02:00:00:00:00:01 * wg0\n'
                   '192.0.2.6 0x1 0x0 00:00:00:00:00:00 * eth0\n')
    # Of an entry not complete the kernel knows no address
    assert devices.hardware_addresses() == {'192.0.2.5': {f'{network.MAC_ADDRESS_PREFIXES[0]}:00:00:01', '02:00:00:00:00:01'}}


def test_an_address_the_kernel_sends_through_a_gateway_is_not_on_the_local_network(monkeypatch, tmp_path):
    # E.g. the one of the local link a printer had before DHCP, which stays in the ARP table
    arp = tmp_path / 'arp'
    monkeypatch.setattr(devices, 'ARP_TABLE', str(arp))
    rows = [('169.254.7.7', 'eth0'), ('192.168.1.94', 'eth0'), ('192.168.1.95', 'wlan0'), ('192.168.1.200', 'eth0'),
            ('192.168.1.201', 'eth0'), ('10.1.2.3', 'eth0'), ('172.16.0.5', 'wg0')]
    arp.write_text('IP address HW type Flags HW address Mask Device\n'
                   + ''.join(f'{address} 0x1 0x2 00:80:77:00:00:{i:02x} * {device}\n' for i, (address, device) in enumerate(rows)))
    # The most specific route of the lowest metric counts, on the interface of the entry
    monkeypatch.setattr(devices, 'ROUTE_TABLE', route_table(
        tmp_path, ('eth0', '0.0.0.0', '192.168.1.1', '0.0.0.0', 100), ('wlan0', '192.168.1.0', '0.0.0.0', '255.255.255.0', 600),
        ('eth0', '192.168.1.0', '0.0.0.0', '255.255.255.0', 100), ('eth0', '192.168.1.192', '192.168.1.1', '255.255.255.192', 100),
        ('eth0', '192.168.1.201', '0.0.0.0', '255.255.255.255', 100), ('eth0', '10.0.0.0', '0.0.0.0', '255.0.0.0', 600),
        ('eth0', '10.0.0.0', '192.168.1.1', '255.0.0.0', 100)))
    assert sorted(devices.hardware_addresses()) == ['172.16.0.5', '192.168.1.201', '192.168.1.94', '192.168.1.95']
    # Where no route of the main table leads, another table may, and without a routing table all stay
    monkeypatch.setattr(devices, 'ROUTE_TABLE', route_table(tmp_path, ('eth0', '192.168.2.0', '0.0.0.0', '255.255.255.0', 100)))
    assert len(devices.hardware_addresses()) == len(rows)
    monkeypatch.setattr(devices, 'ROUTE_TABLE', str(tmp_path / 'none'))
    assert len(devices.hardware_addresses()) == len(rows)


def test_a_printer_forgotten_is_not_known_by_a_device(monkeypatch, tmp_path):
    _at(monkeypatch, tmp_path, '00:80:77:00:00:01')
    _asked(monkeypatch, (td_status(0x63, 58), 3))
    network.query_network_status('tcp://192.0.2.5', 'TD-2350D')
    assert network._answered_by == {KEY: '00:80:77:00:00:01'}
    devices.forget('tcp://192.0.2.5')
    assert network._answered_by == {}


def test_a_name_of_another_model_is_read_as_of_the_model_configured(monkeypatch):
    # Of either resolution, the TD-2320D named is the one of 300 dpi configured, not the 203 dpi model
    _asked(monkeypatch, (td_status(0x63, 58), 3))
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2320D-300')['model'] == 'TD-2350D-300'
    _named(monkeypatch, 'Brother TD-2320D')
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2320D-300')['model'] == 'TD-2320D-300'


def test_another_device_known_only_once_it_answered_gets_nothing_the_printer_told(monkeypatch):
    # Its address was not complete in the ARP table as the query began
    tables = iter([{'192.0.2.5': {'00:80:77:00:00:01'}}, {}, {'192.0.2.5': {'00:80:77:00:00:02'}}])
    monkeypatch.setattr(devices, 'hardware_addresses', lambda: next(tables, {'192.0.2.5': {'00:80:77:00:00:02'}}))
    _asked(monkeypatch, (td_status(0x63, 58), 3), (td_status(0x01, 58), 3), (td_status(0x01, 58), 3))
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D'
    assert network._answered_by == {KEY: '00:80:77:00:00:02'}


def test_a_row_of_the_arp_table_not_read_leaves_the_others(monkeypatch, tmp_path):
    arp = tmp_path / 'arp'
    monkeypatch.setattr(devices, 'ARP_TABLE', str(arp))
    arp.write_text('IP address HW type Flags HW address Mask Device\n'
                   '192.0.2.6 0x1 zz 00:80:77:00:00:09 * eth0\n'
                   '192.0.2.5 0x1 0x2 00:80:77:00:00:01 * eth0\n')
    assert devices.hardware_addresses() == {'192.0.2.5': {'00:80:77:00:00:01'}}


def test_a_status_of_the_device_before_does_not_overwrite_what_the_other_told(monkeypatch, tmp_path):
    # Its query began before another query found the other device at the address
    _at(monkeypatch, tmp_path, '00:80:77:00:00:01')
    _asked(monkeypatch, (td_status(0x63, 58), 3))
    assert network.query_network_status('tcp://192.0.2.5', 'TD-2350D')['model'] == 'TD-2350D-300'
    other = []

    def meanwhile():
        if not other:
            other.append(True)
            _at(monkeypatch, tmp_path, '00:80:77:00:00:02')
            assert network.query_network_status('tcp://192.0.2.5', 'TD-2320D')['model'] == 'TD-2320D-300'
    _asked(monkeypatch, (td_status(0x57, 58), 3), (td_status(0x63, 58), 3), during=meanwhile)
    network.query_network_status('tcp://192.0.2.5', 'TD-2350D')
    assert network._told_models == {KEY: 'TD-2320D-300'} and network._answered_by == {KEY: '00:80:77:00:00:02'}
