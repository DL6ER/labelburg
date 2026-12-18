"""Label printers the search finds that no driver prints on: found on USB
and Bluetooth without anything sent to them, told in /api/printer_status
with a report that names the kind of printer only."""
import errno
import os
import sys
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import current_app

from app.labeldesigner import printer, unknown
from app.labeldesigner.drivers import backends, devices, dymo, niimbot
from tests.helpers import make_client
from tests.printing.test_bluetooth import NIIMBOT
from tests.printing.test_printer import _status_packet
from tests.printing.test_usb_backends import FOUND_USB_PRINTERS, USB_LISTING, Device, USBError, USBTimeoutError, pyusb  # noqa: F401

BUILD = {'release': 'v8.0.0', 'commit': '42ef2db6aa', 'date': '2026-11-20 21:17 UTC'}
DYMO = 'MFG:DYMO;CMD: ;MDL:LabelWriter 400 Turbo;CLS:PRINTER;DES:DYMO LabelWriter 400 Turbo;SN:12345678901;SERN:AB1234567;'
EPL = 'MFG:Printer;MDL:Thermal Printer;CMD:EPL;'
LASER = 'MFG:Brother;CMD:PJL,PCL,PCLXL,URF;MDL:HL-L2350DW series;CLS:PRINTER;'
INKJET = 'MFG:EPSON;CMD:ESCPL2,BDC,D4,D4PX,ESCPR7,END4,GENEP;MDL:XP-2100 Series;CLS:PRINTER;'
QL700 = 'MFG:Brother;CMD:PT-CBP;MDL:QL-700;CLS:PRINTER;'
# A label printer whose commands are those of Epson's inkjets
COLORWORKS = 'MFG:EPSON;CMD:ESCPL2,BDC,D4,D4PX,ESCPR7;MDL:TM-C3500;CLS:PRINTER;'
# Lasers the computer draws for, a printer telling PJL only, with their USB IDs
HOST_BASED = [('MFG:Brother;CMD:PJL,HBP;MDL:HL-1110 series;CLS:PRINTER;', (0x04f9, 0x0054)),
              ('MFG:Samsung;CMD:SPL,FWV,PIC,BDN,EXT;MDL:ML-2160 Series;CLS:PRINTER;', (0x04e8, 0x330f)),
              ('MFG:Hewlett-Packard;MDL:HP LaserJet 1020;CMD:ACL;CLS:PRINTER;DES:HP LaserJet 1020;', (0x03f0, 0x2b17)),
              ('MFG:Canon;MDL:LBP2900;CMD:CAPT;VER:1.0;CLS:PRINTER;DES:Canon LBP2900;', (0x04a9, 0x2676)),
              ('MFG:Generic;MDL:GDI Printer;CMD:GDI;CLS:PRINTER;', (0x0483, 0x5743)),
              ('MFG:KYOCERA;MDL:FS-1020D;CMD:PJL;CLS:PRINTER;', (0x0482, 0x0491))]
MAC = '00:00:5E:00:53:01'
STATUS_REQUEST = b'\x1b\x69\x53'


def told(found):
    """Everything a printer found is told with: its report and the form."""
    entry = unknown.entry(found, BUILD)
    return entry['report'] + '\n' + entry['report_url'] + '\n' + str(parse_qs(urlsplit(entry['report_url']).query))


def test_a_usb_printer_is_reported_by_its_ids_and_the_fields_naming_its_model():
    found = unknown.on_usb(DYMO, (0x0922, 0x001a))
    assert found == {'where': 'usb', 'name': 'DYMO LabelWriter 400 Turbo', 'reported': 'DYMO LabelWriter 400 Turbo', 'usb_id': '0922:001a',
                     'device_id': {'MFG': 'DYMO', 'MDL': 'LabelWriter 400 Turbo', 'CLS': 'PRINTER', 'DES': 'DYMO LabelWriter 400 Turbo'}}
    assert unknown.report(found, BUILD) == '\n'.join([
        'Version: v8.0.0, commit 42ef2db, built 2026-11-20 21:17 UTC', 'Printer: DYMO LabelWriter 400 Turbo', 'Connection: USB',
        'USB ID: 0922:001a', 'Device ID: MFG:DYMO;MDL:LabelWriter 400 Turbo;CLS:PRINTER;DES:DYMO LabelWriter 400 Turbo;'])


def test_the_form_for_new_printers_is_filled_in():
    found = unknown.on_usb(DYMO, (0x0922, 0x001a))
    url = urlsplit(unknown.report_url(found, BUILD))
    assert (url.scheme, url.netloc, url.path) == ('https', 'github.com', '/DL6ER/labelburg/issues/new')
    assert parse_qs(url.query) == {
        'template': ['new_printer.yml'], 'title': ['New printer: DYMO LabelWriter 400 Turbo'],
        'version': ['v8.0.0, commit 42ef2db, built 2026-11-20 21:17 UTC'], 'printer': ['DYMO LabelWriter 400 Turbo'],
        'found': ['Connection: USB\nUSB ID: 0922:001a\nDevice ID: MFG:DYMO;MDL:LabelWriter 400 Turbo;CLS:PRINTER;DES:DYMO LabelWriter 400 Turbo;']}
    # Its fields are those of the form
    with open(os.path.join(os.path.dirname(__file__), '..', '..', '.github', 'ISSUE_TEMPLATE', 'new_printer.yml')) as form:
        text = form.read()
    assert all(f'id: {field}\n' in text for field in ('version', 'printer', 'found'))


def test_a_long_device_id_keeps_the_address_short():
    found = unknown.on_usb('MFG:' + 'A' * 5000 + ';MDL:' + 'B' * 5000 + ';DES:' + '\u00e4' * 5000 + ';', (0x0922, 0x001a))
    assert all(len(value) <= unknown.LONGEST for value in found['device_id'].values())
    assert len(unknown.report_url(found, BUILD)) < 8000


# Free text after a model, each with what it must not tell
FREE = [
    ('S/N D4J123456789', 'D4J123456789'), ('000L9Z378866', '000L9Z378866'), ('SN 1234-5678-9012', '5678'),
    ('SN=AB12CD34EF', 'AB12CD34EF'), ('sn:XQ-12345', 'XQ-12345'), ('Serial number XQ-1', 'XQ-1'),
    ('MAC F4F5E8AABBCC', 'F4F5E8AABBCC'), ('F4F5E8AABBCC', 'F4F5E8AABBCC'), ('on 00-00-5E-00-53-01', '00-00-5E'),
    ('at ' + MAC, '00:00:5E'), ('00005E005301', '00005E005301'), ('00 00 5E 00 53 01', '5E 00 53'),
    ('0000.5E00.5301', '5E00'), ('192.168.1.50', '192.168.1.50'), ('fe80::5efe:c000:201', '5efe'),
    ('IP ::ffff:192.168.1.5', 'ffff'), ('::ffff:192.168.1.5', '192.168'), ('labels.fritz.box', 'fritz.box'),
    ('shop-printer.local', 'shop-printer'), ('host labelprinter', 'labelprinter'), ('Owner Anna Schmidt', 'Anna'),
    ('/home/anna/labels', 'anna'), ('C:\\Users\\anna', 'anna'),
]


@pytest.mark.parametrize('text, secret', FREE)
@pytest.mark.parametrize('field', ['DES', 'MDL'])
def test_no_report_tells_a_serial_number_an_address_or_free_text(field, text, secret):
    device_id = f'MFG:TSC;MDL:TE210;DES:{text};' if field == 'DES' else f'MFG:TSC;MDL:TE210 {text};'
    found = unknown.on_usb(device_id, (0x1203, 0x0140))
    assert secret.lower() not in told(found).lower()
    assert found['name'].startswith('TSC TE210') and 'DES' not in found['device_id']


@pytest.mark.parametrize('device_id, secret', [
    # Fields not naming the model, e.g. a path or a serial number
    (DYMO, '12345678901'), (DYMO, 'AB1234567'),
    ('MFG:TSC;MDL:TE210;SN:000L9Z378866;', 'L9Z378866'),
    ('MFG:TSC;MDL:TE210;SERN:D4J12345;', 'D4J12345'),
    ('MFG:TSC;MDL:TE210;UID:/dev/usb/lp0;', '/dev/usb/lp0'),
    ('MFG:TSC;MDL:TE210;CID:Office label printer;', 'Office label printer'),
    # A description that tells more than maker and model
    ('MFG:TSC;MDL:TE210;DES:TSC TE210 of the shop;', 'shop'),
])
def test_no_report_tells_other_fields(device_id, secret):
    found = unknown.on_usb(device_id, (0x1203, 0x0140))
    assert secret.lower() not in told(found).lower()


def test_a_model_with_digits_is_named_as_the_printer_list_names_printers():
    found = unknown.on_usb('MFG:Zebra Technologies;CMD:EPL2;MDL:ZT41042;', (0x0a5f, 0x0099))
    assert found['name'] == devices.device_name('MFG:Zebra Technologies;CMD:EPL2;MDL:ZT41042;', 'Zebra') == 'Zebra ZT41042'
    # The report goes to GitHub: every word of five digits is left out there
    assert 'ZT41042' not in told(found) and 'MDL' not in found['device_id']


def test_a_serial_of_five_digits_is_shown_in_the_settings_only():
    found = unknown.on_usb('MFG:Acme;CMD:EPL;MDL:LP X12345;', (0x1234, 0x5678))
    assert unknown.entry(found, BUILD)['name'] == 'Acme LP X12345' and 'X12345' not in told(found)


def test_a_placeholder_for_the_maker_takes_the_maker_of_the_vendor_id():
    assert unknown.on_usb('MFG:Printer;CMD:EPL;', (0x0a5f, 0x0099))['name'] == 'Zebra printer'


def test_a_description_repeating_maker_and_model_is_told():
    assert unknown.on_usb('MFG:Zebra;MDL:ZD421;DES:ZEBRA zd421;', None)['device_id']['DES'] == 'ZEBRA zd421'


def test_a_usb_device_without_a_device_id_is_named_by_its_maker():
    assert unknown.on_usb('', (0x0922, 0x1001))['name'] == 'DYMO LabelManager PnP'
    assert unknown.on_usb('', (0x1203, 0x0140))['name'] == 'TSC printer'
    assert unknown.on_usb('', (0x1234, 0x5678))['name'] == 'Printer on USB'
    assert unknown.on_usb('', None) == {'where': 'usb', 'name': 'Printer on USB', 'reported': 'Printer on USB', 'usb_id': '', 'device_id': {}}
    assert unknown.report(unknown.on_usb('', None), {}) == 'Version: A development version\nPrinter: Printer on USB\nConnection: USB'


@pytest.mark.parametrize('device_id, office', [
    (LASER, True), (INKJET, True), ('MFG:Canon;CMD:BJL,BJRaster3,BSCCe,IVEC;MDL:MG3600 series;', True),
    ('MFG:HP;CMD:PJL,PML,POSTSCRIPT,PCLXL,PCL;MDL:LaserJet;', True), ('MFG:Apple;CMD:URF;', True),
    *[(device_id, True) for device_id, _ in HOST_BASED],
    (DYMO, False), (EPL, False), (QL700, False), (COLORWORKS, False), ('MFG:Brother;CMD:PCL;MDL:TD-4550DNWB;', False), ('MFG:Zebra Technologies;CMD:ZPL;MDL:GK420t;', False), ('', False),
    # A label printer that takes PJL jobs too
    ('MFG:Brother;CMD:PT-CBP,PJL;MDL:TD-4550DNWB;', False)])
def test_office_printers_are_known_by_their_commands(device_id, office):
    assert unknown.office(devices.device_id_fields(device_id)) is office


@pytest.mark.parametrize('device_id, ids, label', [
    *[(device_id, ids, False) for device_id, ids in HOST_BASED],
    # By the maker's vendor ID or name, or by the commands of label printers
    ('', (0x0922, 0x1001), True), ('MFG:DYMO;CMD: ;MDL:LabelWriter 400 Turbo;', None, True),
    ('MFG:Zebra Technologies;MDL:ZTC GK420t;', None, True), ('MFG:NIIMBOT;CMD:ESC;MDL: K9;', (0x3513, 0x0002), True),
    (EPL, None, True), ('MFG:Acme;CMD:EPL2;MDL:LP 2844;', None, True), ('MFG:Acme;CMD:ESCPOS;MDL:P58;', None, True),
    ('MFG:DatamaxONeil ;CMD:DPL;MDL:E4204B Mark III;', None, True),
    # Neither, e.g. a receipt printer of a maker without a driver here
    ('', (0x0416, 0x5011), False), ('', None, False), ('MFG:Acme;CMD:FOO;MDL:Bar;', (0x1234, 0x5678), False),
    ('', (0x0922, 0x8003), False)])
def test_label_printers_are_known_by_their_maker_or_commands(device_id, ids, label):
    assert unknown.label_printer(devices.device_id_fields(device_id), ids) is label


def test_devices_of_makers_of_label_printers():
    assert unknown.label_maker((0x0922, 0x1001)) and unknown.label_maker((0x3513, 0x0001))
    # DYMO's postal scales, a device of another maker
    assert not unknown.label_maker((0x0922, 0x8003)) and not unknown.label_maker((0x04b8, 0x0e15))


def le(name, *services):
    return {'address': MAC, 'name': name, 'le': True, 'services': list(services)}


def classic(name):
    return {'address': MAC, 'name': name, 'le': False, 'services': [], 'classic': True, 'device_class': 0x040680}


NIIMBOT_UUID = 'e7810a71-73ae-499d-8c15-faa9aef0c3f2'


@pytest.mark.parametrize('device, found', [
    (le('B31-H425040311', NIIMBOT),
     {'where': 'bluetooth', 'name': 'Niimbot B31', 'connection': 'Bluetooth LE', 'bluetooth_name': 'B31', 'services': [NIIMBOT_UUID]}),
    (le('D11_PRO-G1234567'),
     {'where': 'bluetooth', 'name': 'Niimbot D11_PRO', 'connection': 'Bluetooth LE', 'bluetooth_name': 'D11_PRO', 'services': []}),
    # A model of two characters with Niimbot's service only
    (le('K3-H1234567', NIIMBOT, bytes(range(16))),
     {'where': 'bluetooth', 'name': 'Niimbot K3', 'connection': 'Bluetooth LE', 'bluetooth_name': 'K3',
      'services': [NIIMBOT_UUID, '0f0e0d0c-0b0a-0908-0706-050403020100']}),
    # Niimbot's service and a name as Niimbot gives them, of no model known
    (le('ANNA-H1234567', NIIMBOT),
     {'where': 'bluetooth', 'name': 'Niimbot printer', 'connection': 'Bluetooth LE', 'bluetooth_name': '', 'services': [NIIMBOT_UUID]}),
    (classic('PT-P300BT6795'),
     {'where': 'bluetooth', 'name': 'Brother PT-P300BT', 'connection': 'classic Bluetooth', 'bluetooth_name': 'PT-P300BT', 'services': []}),
    # A model Labelburg prints on over USB and the network only
    (classic('QL-820NWB1234'),
     {'where': 'bluetooth', 'name': 'Brother QL-820NWB over Bluetooth', 'connection': 'classic Bluetooth',
      'bluetooth_name': 'QL-820NWB', 'services': []}),
    # Models Labelburg prints on, names of other devices with Niimbot's
    # service, e.g. one renamed, and other devices
    (le('D110-H1234567', NIIMBOT), None), (le('D110_M-H1234567', NIIMBOT), None),
    (le('KITCHEN', NIIMBOT), None), (le('ANNA', NIIMBOT), None), (le('MPT-II', NIIMBOT), None),
    (le('H1234567890', NIIMBOT), None), (le('', NIIMBOT), None), (le('B31-SHELF', NIIMBOT), None),
    (le('S1-H1234567'), None), (le('B31'), None), (le('Phone'), None), (le('ANNA-H1234567'), None),
])
def test_label_printers_on_bluetooth_by_their_name_or_service(device, found):
    assert unknown.on_bluetooth(device) == found


def test_a_brother_model_printed_on_over_bluetooth_is_left_out():
    assert unknown.on_bluetooth(classic('PT-P710BT6795')) is None
    assert unknown.on_bluetooth(classic('PT-P300BT6795'))['name'] == 'Brother PT-P300BT'


def test_a_niimbot_model_printed_on_is_left_out_also_where_its_driver_does_not_claim_it():
    # A B21 heard on classic Bluetooth only, which the Niimbot driver looks for on LE
    assert unknown.on_bluetooth(classic('B21-H425040311')) is None
    assert unknown.on_bluetooth(le('D11_H-G1234567')) is None


def test_a_niimbot_model_is_printed_on_only_by_its_whole_name():
    # D1 and M2 are no D110 or M2_H
    assert unknown.on_bluetooth(le('D1-H1234567', NIIMBOT))['name'] == 'Niimbot printer'
    assert unknown.on_bluetooth(le('M2-H1234567', NIIMBOT))['name'] == 'Niimbot printer'


@pytest.mark.parametrize('name, secret', [('B31-H425040311', 'H425040311'), ('B31-H425040311', 'H425'),
                                          ('PT-P300BT6795', '6795'), ('ANNA-H1234567', 'ANNA'),
                                          ('ANNA-H1234567', 'H1234567'), ('D11_PRO-' + MAC.replace(':', ''), '5E00')])
def test_no_bluetooth_report_tells_the_serial_number_or_the_address(name, secret):
    found = unknown.on_bluetooth(le(name, NIIMBOT))
    assert secret not in told(found)
    assert MAC not in told(found) and MAC.replace(':', '') not in told(found)


def test_a_bluetooth_report():
    found = unknown.on_bluetooth({'address': MAC, 'name': 'B31-H425040311', 'le': True, 'classic': True, 'services': [NIIMBOT]})
    assert unknown.report(found, BUILD) == '\n'.join([
        'Version: v8.0.0, commit 42ef2db, built 2026-11-20 21:17 UTC', 'Printer: Niimbot B31',
        'Connection: Bluetooth LE and classic Bluetooth', 'Bluetooth name: B31', 'Services: e7810a71-73ae-499d-8c15-faa9aef0c3f2'])


# --- Detection ---------------------------------------------------------------------


class UsbPrinter:
    """usblp's device of a printer, which answers Brother's status request
    as a QL printer. Each write is kept with its device."""
    written = []

    def __init__(self, device):
        self.device, self.answers = device, []

    def write(self, data, timeout=None, request=False):
        UsbPrinter.written.append((self.device, data))
        if data == STATUS_REQUEST:
            self.answers.append(_status_packet(0x00))

    def read(self, length=32):
        return self.answers.pop(0) if self.answers else b''

    def dispose(self):
        pass


@pytest.fixture
def usblp(tmp_path, monkeypatch):
    """Device files /dev/usb/lp<N> plugged in with the device IDs and USB IDs
    given, and the label designer with PRINTER_PRINTER '?'."""
    monkeypatch.setattr(UsbPrinter, 'written', [])
    monkeypatch.setattr(backends, 'KernelPrinter', UsbPrinter)
    monkeypatch.setattr(devices, 'USB_DEVICE_ID', str(tmp_path / 'id-{name}'))
    monkeypatch.setattr(devices, 'USB_DESCRIPTOR', str(tmp_path / '{name}-{field}'))
    paths = []
    monkeypatch.setattr(printer, 'USB_PRINTER_DEVICES', paths)
    real_exists = os.path.exists
    monkeypatch.setattr(os.path, 'exists', lambda path: path in paths or real_exists(path))
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = '?'

    def plug(name, device_id='', ids=None):
        paths.append(f'/dev/usb/{name}')
        if device_id:
            (tmp_path / f'id-{name}').write_text(device_id + '\n')
        for field, value in zip(('idVendor', 'idProduct'), ids or ()):
            (tmp_path / f'{name}-{field}').write_text(f'{value:04x}\n')
    return plug, client


def status(client, query=''):
    return client.get('/labeldesigner/api/printer_status' + query).get_json()


def test_usblp_printer_of_another_maker_is_not_sent_brothers_status_request(usblp):
    plug, client = usblp
    plug('lp0', DYMO, (0x0922, 0x001a))
    plug('lp1', QL700, (0x04f9, 0x2042))
    told = status(client)
    assert [p['path'] for p in told['printers']] == ['file:///dev/usb/lp1', 'simulation']
    assert UsbPrinter.written == [('file:///dev/usb/lp1', STATUS_REQUEST)]
    [dymo] = told['unknown']
    assert dymo == unknown.entry(unknown.on_usb(DYMO, (0x0922, 0x001a)), client.application.extensions['build'])
    assert set(dymo) == {'where', 'name', 'report', 'report_url'} and (dymo['where'], dymo['name']) == ('usb', 'DYMO LabelWriter 400 Turbo')
    assert 'USB ID: 0922:001a' in dymo['report'] and 'lp0' not in str(told['unknown'])


def test_a_label_printer_naming_office_commands_is_reported(usblp):
    plug, client = usblp
    plug('lp0', COLORWORKS, (0x04b8, 0x0e2e))
    told = status(client)
    assert [found['name'] for found in told['unknown']] == ['EPSON TM-C3500'] and UsbPrinter.written == []


def test_office_printer_on_usblp_is_neither_asked_nor_reported(usblp):
    plug, client = usblp
    plug('lp0', LASER, (0x04f9, 0x0042))
    plug('lp1', INKJET, (0x04b8, 0x1188))
    told = status(client)
    assert [p['path'] for p in told['printers']] == ['simulation'] and told['unknown'] == []
    assert UsbPrinter.written == []


def test_office_printer_on_usblp_is_not_resolved_to_a_driver(usblp, monkeypatch):
    plug, client = usblp
    resolved = []
    real = printer.drivers.resolve
    monkeypatch.setattr(printer.drivers, 'resolve', lambda device, *args, **kwargs: resolved.append(device) or real(device, *args, **kwargs))
    plug('lp0', LASER, (0x04f9, 0x0042))
    status(client)
    assert 'file:///dev/usb/lp0' not in resolved and UsbPrinter.written == []


@pytest.mark.parametrize('device_id, ids', HOST_BASED)
def test_office_printer_drawn_for_by_the_computer_is_neither_asked_nor_reported(usblp, device_id, ids):
    plug, client = usblp
    plug('lp0', device_id, ids)
    told = status(client)
    assert [p['path'] for p in told['printers']] == ['simulation'] and told['unknown'] == []
    assert UsbPrinter.written == []


def test_usblp_printer_without_a_device_id_is_asked_only_with_brothers_vendor_id(usblp):
    plug, client = usblp
    # A POS-58 clone, which takes ESC i as a cut; a Brother; one that tells
    # nothing; a DYMO; one whose device ID does not parse, its USB IDs unread
    plug('lp0', ids=(0x0416, 0x5011))
    plug('lp1', ids=(0x04f9, 0x2042))
    plug('lp2')
    plug('lp3', ids=(0x0922, 0x001a))
    plug('lp4', 'POS58 receipt printer')
    told = status(client)
    assert [p['path'] for p in told['printers']] == ['file:///dev/usb/lp1', 'simulation']
    assert UsbPrinter.written == [('file:///dev/usb/lp1', STATUS_REQUEST)]
    assert [found['name'] for found in told['unknown']] == ['DYMO printer']


def test_usblp_printer_with_brothers_vendor_id_is_asked_also_where_its_device_id_names_no_maker(usblp):
    plug, client = usblp
    plug('lp0', 'CMD:PT-CBP;MDL:QL-1234;CLS:PRINTER;', (0x04f9, 0x2099))
    status(client)
    assert UsbPrinter.written == [('file:///dev/usb/lp0', STATUS_REQUEST)]


def test_brother_printer_naming_pt_cbp_in_small_letters_is_sent_brothers_status_request(usblp):
    plug, client = usblp
    plug('lp0', 'MFG:Brother;CMD:pt-cbp;MDL:QL-9999;', (0x04f9, 0x2099))
    status(client)
    assert UsbPrinter.written == [('file:///dev/usb/lp0', STATUS_REQUEST)]


@pytest.mark.parametrize('device_id', ['MFG:Brother;MDL:QL-1234;CLS:PRINTER;', 'MFG:Brother;CMD:PT-RASTER;MDL:QL-1234;'])
def test_brother_printer_with_a_device_id_is_sent_brothers_status_request_only_for_pt_cbp(usblp, device_id):
    plug, client = usblp
    # As on PyUSB: Brother's raster commands exactly, or no device ID at all
    plug('lp0', device_id, (0x04f9, 0x2099))
    status(client)
    assert UsbPrinter.written == []


def test_brother_printer_naming_other_commands_is_not_sent_brothers_status_request(usblp):
    plug, client = usblp
    # Neither Brother's raster commands nor a model of a driver
    plug('lp0', 'MFG:Brother;CMD:BRZ;MDL:TD-2999;CLS:PRINTER;', (0x04f9, 0x20ff))
    told = status(client)
    assert [p['path'] for p in told['printers']] == ['simulation'] and UsbPrinter.written == []


def test_usblp_printer_a_driver_knows_by_its_usb_ids_is_asked(usblp, monkeypatch):
    plug, client = usblp
    monkeypatch.setattr(dymo.DRIVER, 'status', lambda device, model, unconfirmed=False: {
        'errors': [], 'path': device, 'model': model, 'status_type': 'Waiting to receive'})
    # A DYMO LabelWriter 450 that tells no device ID
    plug('lp0', ids=(0x0922, 0x0020))
    told = status(client)
    assert [p['path'] for p in told['printers']] == ['file:///dev/usb/lp0', 'simulation'] and told['unknown'] == []


def test_usblp_printer_a_driver_knows_is_resolved_once(usblp, monkeypatch):
    plug, client = usblp
    monkeypatch.setattr(dymo.DRIVER, 'status', lambda device, model, unconfirmed=False: {
        'errors': [], 'path': device, 'model': model, 'status_type': 'Waiting to receive'})
    resolved = []
    real = printer.drivers.resolve
    monkeypatch.setattr(printer.drivers, 'resolve', lambda device, *args, **kwargs: resolved.append(device) or real(device, *args, **kwargs))
    plug('lp0', ids=(0x0922, 0x0020))
    assert [p['model'] for p in status(client)['printers']] == ['DYMO/LabelWriter-450', 'QL-800']
    assert resolved.count('file:///dev/usb/lp0') == 1


def test_usblp_printer_of_no_maker_of_label_printers_is_neither_asked_nor_reported(usblp):
    plug, client = usblp
    plug('lp0', 'MFG:Acme;CMD:FOO;MDL:Bar;', (0x1234, 0x5678))
    # A POS-58 clone without a device ID
    plug('lp1', ids=(0x0416, 0x5011))
    told = status(client)
    assert [p['path'] for p in told['printers']] == ['simulation'] and told['unknown'] == []
    assert UsbPrinter.written == []
    # Told below the printers, so that it does not seem unseen
    assert told['hints'] == ['Found Acme Bar on USB, Labelburg cannot print on it',
                             'Found a printer on USB that Labelburg cannot print on']


def test_office_printers_are_not_told_as_found(usblp):
    plug, client = usblp
    plug('lp0', LASER, (0x04f9, 0x0042))
    assert status(client)['hints'] == []


def test_usblp_printer_without_its_usb_ids_is_reported(usblp):
    plug, client = usblp
    plug('lp0', EPL)
    [epl] = status(client)['unknown']
    assert epl['name'] == 'Thermal Printer' and 'USB ID' not in epl['report']
    assert UsbPrinter.written == []


def test_unknown_printers_only_where_printers_are_searched_for(usblp):
    plug, client = usblp
    plug('lp0', DYMO, (0x0922, 0x001a))
    plug('lp1', QL700, (0x04f9, 0x2042))
    assert len(status(client)['unknown']) == 1
    # One printer asked alone tells nothing more
    assert 'unknown' not in status(client, '?printer=file:///dev/usb/lp1')
    for config in ({'PRINTER_PRINTER': 'simulation'}, {'PRINTERS': [('QL-700', 'simulation')]}):
        client.application.config.update(config)
        assert status(client)['unknown'] == []


@pytest.fixture
def detected(pyusb, tmp_path, monkeypatch):  # noqa: F811
    """What the printer status tells with PRINTER_PRINTER '?', PyUSB faked."""
    monkeypatch.setattr(devices, 'usb_listing', USB_LISTING)
    monkeypatch.setattr(devices, 'found_usb_printers', FOUND_USB_PRINTERS)
    monkeypatch.setattr(devices, 'found_usb_devices', backends.found_devices)
    monkeypatch.setattr(devices, '_usb_device_ids', {})
    monkeypatch.setattr(printer, 'USB_PRINTER_DEVICES', [])
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = '?'
    return lambda: client.get('/labeldesigner/api/printer_status').get_json()


def _untouched(device):
    """Nothing was sent to a device, not even a request for its device ID."""
    device.ctrl_transfer = lambda *args: pytest.fail(f'Asked {args}')
    return device


def test_printer_on_pyusb_no_driver_prints_on_is_reported(detected, pyusb):  # noqa: F811
    epl = Device(0x0081, vendor=0x0a5f, serial='S1234567890', device_id=EPL)
    laser = Device(0x0042, serial='E78123', device_id=LASER)
    others = [Device(ids[1], vendor=ids[0], serial=f'X{i}', device_id=device_id) for i, (device_id, ids) in enumerate(HOST_BASED)]
    others.append(Device(0x5678, vendor=0x1234, serial='Y1', device_id='MFG:Acme;CMD:FOO;MDL:Bar;'))
    pyusb.extend([epl, laser, *others])
    told = detected()
    assert [p['path'] for p in told['printers']] == ['simulation']
    [found] = told['unknown']
    assert (found['name'], 'USB ID: 0a5f:0081' in found['report']) == ('Zebra Thermal Printer', True)
    assert 'S1234567890' not in str(found) and 'E78123' not in str(told['unknown'])
    assert told['hints'] == ['Found Acme Bar on USB, Labelburg cannot print on it']
    assert all(device.endpoints[1].written == [] for device in [epl, laser, *others])


def test_office_printer_on_pyusb_is_not_resolved_to_a_driver(detected, pyusb, monkeypatch):  # noqa: F811
    resolved = []
    real = printer.drivers.resolve
    monkeypatch.setattr(printer.drivers, 'resolve', lambda device, *args, **kwargs: resolved.append(device) or real(device, *args, **kwargs))
    laser = Device(0x0042, serial='E78123', device_id=LASER)
    pyusb.append(laser)
    told = detected()
    assert [p['path'] for p in told['printers']] == ['simulation'] and resolved == [] and laser.endpoints[1].written == []


def test_a_printer_on_pyusb_is_resolved_as_on_usblp_not_by_the_model_it_names(detected, pyusb, monkeypatch):  # noqa: F811
    # The model of its device ID is not one configured
    resolved = []
    real = printer.drivers.resolve
    monkeypatch.setattr(printer.drivers, 'resolve', lambda device, model, *args, **kwargs: resolved.append((device, model)) or real(device, model, *args, **kwargs))
    pyusb.append(Device(0x2042, serial='000B2', device_id=QL700))
    detected()
    assert {model for device, model in resolved if device == 'usb://0x04f9:0x2042/000B2'} == {'Unknown'}


def test_other_devices_of_makers_of_label_printers_are_reported(detected, pyusb, tmp_path, monkeypatch):  # noqa: F811
    # A DYMO LabelManager 400, a DYMO scale, a device of another maker, one
    # shared over USB/IP
    usbip_host = tmp_path / 'usbip-host'
    (usbip_host / '3-2').mkdir(parents=True)
    monkeypatch.setattr(backends, 'USBIP_HOST', str(usbip_host))
    labelmanager = Device(0x0013, vendor=0x0922, classes=(3, 8))
    scale, other, shared = Device(0x8003, vendor=0x0922, classes=(3,)), Device(0x0001, vendor=0x1234, classes=(2, 10)), \
        Device(0x0002, vendor=0x1203, classes=(2, 10))
    for device, port in zip((labelmanager, scale, other, shared), ((2,), (3,), (4,), None)):
        device.bus, device.port_numbers = (3, (2,)) if port is None else (1, port)
        _untouched(device)
    pyusb.extend([labelmanager, scale, other, shared])
    assert [(found['where'], found['name']) for found in detected()['unknown']] == [('usb', 'DYMO LabelManager 400')]
    assert all(device.calls == [] and device.endpoints[1].written == [] for device in (labelmanager, scale, other, shared))


def test_a_driver_reaching_a_device_as_a_serial_port_claims_it(detected, pyusb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(niimbot.DRIVER, 'usb_serial_ids', ((0x3513, 0x0001),))
    # Not asked as a printer, see test_usb_backends.py
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: ([], []))
    pyusb.append(_untouched(Device(0x0001, vendor=0x3513, classes=(2, 10))))
    assert detected()['unknown'] == []


def test_a_serial_port_other_devices_have_too_is_neither_asked_nor_hinted(detected, pyusb):  # noqa: F811
    # Jieli's 4c4a:4155 of a Phomemo M02 or T02, also of other devices, e.g. a 3D printer: printed on only where configured
    pyusb.append(_untouched(Device(0x4155, vendor=0x4c4a, classes=(2, 10))))
    told = detected()
    assert (told['unknown'], told['hints']) == ([], [])


def test_no_other_devices_are_looked_for_without_libusb(detected, monkeypatch):
    def no_libusb():
        raise backends.NoLibusb('No backend available')
    looked = []
    monkeypatch.setattr(devices, 'usb_listing', no_libusb)
    monkeypatch.setattr(devices, 'found_usb_devices', lambda listed, vendors: looked.append(listed) or [])
    told = detected()
    assert told['unknown'] == [] and len(told['hints']) == 1 and looked == [backends.NO_DEVICES]


def test_a_driver_reaching_the_devices_of_a_maker_as_serial_ports_claims_them(detected, pyusb, monkeypatch):  # noqa: F811
    # The Niimbot driver takes every device of Niimbot's without a printer interface
    assert (0x3513, None) in niimbot.DRIVER.usb_serial_ids
    monkeypatch.setattr(devices, 'found_usb_printers', lambda listed: ([], []))
    pyusb.append(_untouched(Device(0x0002, vendor=0x3513, classes=(2, 10))))
    assert detected()['unknown'] == []


def test_a_detection_lists_the_usb_devices_once(detected, pyusb, monkeypatch):  # noqa: F811
    listings = []
    fake = sys.modules['usb'].core
    find = fake.find
    monkeypatch.setattr(fake, 'find', lambda **kwargs: listings.append(kwargs) or find(**kwargs))
    pyusb.extend([Device(0x0081, vendor=0x0a5f, serial='S1', device_id=EPL), Device(0x0013, vendor=0x0922, classes=(3, 8))])
    assert [found['name'] for found in detected()['unknown']] == ['Zebra Thermal Printer', 'DYMO LabelManager 400']
    # For the printers, the serial ports and the other devices of makers of label printers
    assert len(listings) == 1


def _counted(device):
    """The device with the requests for its device ID counted."""
    device.asked = []
    transfer = device.ctrl_transfer
    device.ctrl_transfer = lambda *args: device.asked.append(args) or transfer(*args)
    return device


PLAIN = 'usb://0x04f9:0x2042/000B2'


def test_a_printer_without_a_device_id_is_asked_for_it_once_per_detection(detected, pyusb):  # noqa: F811
    # A Brother printer that tells none, asked for its status then
    plain = _counted(Device(0x2042, serial='000B2'))
    pyusb.append(plain)
    assert PLAIN in [p['path'] for p in printer.get_ptr_status(current_app.config)['printers']]
    assert len(plain.asked) == 1


# A chip many makers build in, its printers without a serial number
SHARED = 'usb://0x0483:0x5743'
XPRINTER = 'MFG:Xprinter;CMD:ESC/POS;MDL:XP-58;'
TSPL = 'MFG:Printer;CMD:TSPL;MDL:Thermal Printer;'


def _busy(*args):
    raise USBError(errno.EBUSY, 'Resource busy')


def test_an_address_of_two_printers_on_usb_is_the_first_with_its_own_device_id(pyusb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(devices, '_usb_device_ids', {})
    first = Device(0x5743, vendor=0x0483, serial=None, device_id=XPRINTER)
    second = Device(0x5743, vendor=0x0483, serial=None, device_id=TSPL)
    pyusb.append(second)
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, TSPL)], [])
    # Another one, listed first and busy: it takes not the device ID kept of the other
    first.ctrl_transfer = _busy
    pyusb.insert(0, first)
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, '')], [])
    # Nor does the address, which opens the first, asked once
    del first.ctrl_transfer
    _counted(first)
    assert [devices.usb_device_id(SHARED) for _ in range(3)] == [XPRINTER] * 3 and devices.known_device_id(SHARED) == XPRINTER
    assert len(first.asked) == 1
    # Unplugged, the next search leaves its device ID to none of the others
    pyusb.remove(first)
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, TSPL)], [])
    assert devices.usb_device_id(SHARED) == TSPL


def test_a_printer_whose_address_opens_another_one_on_usb_is_not_found(pyusb):  # noqa: F811
    # The first held by usblp, which prints on it as /dev/usb/lp<N>
    pyusb.extend([Device(0x5743, vendor=0x0483, serial=None, device_id=XPRINTER, bound=True),
                  Device(0x5743, vendor=0x0483, serial=None, device_id=TSPL)])
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([], [])


def test_an_address_without_a_serial_number_opens_the_first_printer_of_its_ids(pyusb):  # noqa: F811
    # A serial number that is no part of an address leaves it out
    pyusb.append(Device(0x5743, vendor=0x0483, serial='A B', device_id=TSPL))
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, TSPL)], [])
    pyusb.insert(0, Device(0x5743, vendor=0x0483, serial='ABC', device_id=XPRINTER))
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED + '/ABC', XPRINTER)], [])
    assert devices.known_device_id(SHARED) == '' and devices.usb_device_id(SHARED) == XPRINTER


def test_a_printer_on_usb_is_found_behind_another_device_of_its_ids(pyusb):  # noqa: F811
    # E.g. a USB drive of the same chip, which no address opens
    pyusb.extend([Device(0x5743, vendor=0x0483, serial=None, classes=(8,)),
                  Device(0x5743, vendor=0x0483, serial=None, device_id=XPRINTER)])
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, XPRINTER)], [])


def test_printers_on_usb_of_one_serial_number_are_the_first_with_its_own_device_id(pyusb):  # noqa: F811
    # A serial number many of a model tell alike
    pyusb.append(Device(0x5743, vendor=0x0483, serial='0123456789', device_id=TSPL))
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED + '/0123456789', TSPL)], [])
    pyusb.insert(0, Device(0x5743, vendor=0x0483, serial='0123456789', device_id=XPRINTER))
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED + '/0123456789', XPRINTER)], [])
    assert devices.usb_device_id(SHARED + '/0123456789') == XPRINTER


def test_a_printer_on_usb_of_the_serial_number_of_one_shared_over_usbip_is_found(pyusb, monkeypatch):  # noqa: F811
    # The one Linux shares is left to the computers using it: neither read nor opened
    shared, printer_ = Device(0x5743, vendor=0x0483, serial='S1', device_id=XPRINTER), Device(0x5743, vendor=0x0483, serial='S1', device_id=TSPL)
    shared.bus, shared.port_numbers = 3, (2,)
    pyusb.extend([shared, printer_])
    monkeypatch.setattr(backends, '_shared_bus_ids', lambda: {'3-2'})
    read, get_string = [], sys.modules['usb'].util.get_string
    monkeypatch.setattr(sys.modules['usb'].util, 'get_string', lambda device, index: read.append(device) or get_string(device, index))
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED + '/S1', TSPL)], ['3-2'])
    assert shared not in read
    assert backends.open_printer(SHARED + '/S1').dev is printer_


def test_a_serial_port_whose_address_opens_a_printer_of_its_ids_is_found_once(pyusb):  # noqa: F811
    # A maker a driver reaches on serial ports, whose printer interface is tried first
    printer_ = Device(0x0002, vendor=0x3513, serial=None, classes=(7,))
    pyusb.extend([printer_, Device(0x0002, vendor=0x3513, serial=None, classes=(0x0A,))])
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([('usb://0x3513:0x0002', '')], [])
    assert backends.open_printer('usb://0x3513:0x0002').dev is printer_


def test_a_device_of_the_ids_without_winusb_leaves_a_printer_on_usb_found(pyusb, monkeypatch):  # noqa: F811
    # On Windows its serial number cannot be read
    other, printer_ = Device(0x209C, serial='C1'), Device(0x209C, serial='C2')
    get_string = sys.modules['usb'].util.get_string

    def without_winusb(device, index):
        if device is other:
            raise NotImplementedError('Operation not supported or unimplemented on this platform')
        return get_string(device, index)
    monkeypatch.setattr(sys.modules['usb'].util, 'get_string', without_winusb)
    pyusb.extend([other, printer_])
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([('usb://0x04f9:0x209c/C2', '')], [])


def test_a_search_reads_the_serial_number_of_each_printer_on_usb_once(pyusb, monkeypatch):  # noqa: F811
    read, get_string = [], sys.modules['usb'].util.get_string
    monkeypatch.setattr(sys.modules['usb'].util, 'get_string', lambda device, index: read.append(device) or get_string(device, index))
    pyusb.extend([Device(0x2042, serial='000B1'), Device(0x2042, serial='000B2'), Device(0x2042, serial='000B3')])
    assert len(FOUND_USB_PRINTERS(USB_LISTING())[0]) == 3
    assert len(read) == 3


def test_a_printer_on_usb_busy_in_the_search_is_asked_once_more(pyusb, monkeypatch):  # noqa: F811
    xprinter = Device(0x5743, vendor=0x0483, serial=None, device_id=XPRINTER)

    def busy_once(*args):
        del xprinter.ctrl_transfer
        return _busy()
    xprinter.ctrl_transfer = busy_once
    pyusb.append(xprinter)
    listings, find = [], sys.modules['usb'].core.find
    monkeypatch.setattr(sys.modules['usb'].core, 'find', lambda **kwargs: listings.append(kwargs) or find(**kwargs))
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, XPRINTER)], [])
    # Of the device at hand, not looked for again
    assert len(listings) == 1


def test_an_address_of_two_printers_on_usb_keeps_the_device_id_of_the_same_first_one(pyusb):  # noqa: F811
    first = _counted(Device(0x5743, vendor=0x0483, serial=None, device_id=XPRINTER))
    second = Device(0x5743, vendor=0x0483, serial=None, device_id=TSPL)
    (first.bus, first.port_numbers), (second.bus, second.port_numbers) = (1, (1,)), (1, (2,))
    pyusb.extend([first, second])
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, XPRINTER)], [])
    # Busy the next time, e.g. printing: what it told before, without asking it again
    first.ctrl_transfer = _busy
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, XPRINTER)], [])
    del first.ctrl_transfer
    _counted(first)
    assert devices.usb_device_id(SHARED) == XPRINTER and first.asked == []


def test_an_address_of_two_printers_on_usb_whose_first_one_left_keeps_not_its_device_id(pyusb):  # noqa: F811
    first = Device(0x5743, vendor=0x0483, serial=None, device_id=XPRINTER)
    second = Device(0x5743, vendor=0x0483, serial=None, device_id=TSPL)
    (first.bus, first.port_numbers), (second.bus, second.port_numbers) = (1, (1,)), (1, (2,))
    pyusb.extend([first, second])
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, XPRINTER)], [])
    # Unplugged, and the other one busy: it takes not the device ID of the first
    pyusb.remove(first)
    second.ctrl_transfer = _busy
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, '')], [])


def test_a_printer_on_usb_that_does_not_answer_for_its_device_id_is_asked_once(pyusb):  # noqa: F811
    # Only one busy for a moment is asked again
    slow = _counted(Device(0x5743, vendor=0x0483, serial=None, device_id=XPRINTER))
    transfer = slow.ctrl_transfer

    def timed_out(*args):
        transfer(*args)
        raise USBTimeoutError(errno.ETIMEDOUT, 'Operation timed out')
    slow.ctrl_transfer = timed_out
    pyusb.append(slow)
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(SHARED, '')], [])
    assert len(slow.asked) == 1


def test_a_detection_asks_the_first_printer_of_an_address_on_usb_as_its_own_model(detected, pyusb):  # noqa: F811
    pyusb.extend([Device(0x5743, vendor=0x0483, serial=None, device_id=XPRINTER),
                  Device(0x5743, vendor=0x0483, serial=None, device_id='MFG:TSC;CMD:TSPL;MDL:TTP-244 Pro;')])
    told = [(p['path'], p['model']) for p in printer.get_ptr_status(current_app.config)['printers']]
    assert told[0] == (SHARED, 'Epson/ESC-POS')


@pytest.mark.parametrize('error', [USBError(errno.EBUSY, 'Resource busy'), USBError(errno.EACCES, 'Access denied'),
                                   USBTimeoutError(errno.ETIMEDOUT, 'Operation timed out'), USBError(errno.EIO, 'Input/Output Error'),
                                   USBError('LIBUSB_ERROR_OTHER')], ids=['busy', 'refused', 'timeout', 'io', 'other'])
def test_a_failed_read_of_the_device_id_is_told_as_none(pyusb, error):  # noqa: F811
    plain = Device(0x2042, serial='000B2', device_id=QL700)

    def failed(*args):
        raise error
    plain.ctrl_transfer = failed
    pyusb.append(plain)
    assert backends.device_id(PLAIN) is None


def test_a_printer_that_stalls_on_the_device_id_request_tells_none(pyusb):  # noqa: F811
    plain = Device(0x2042, serial='000B2', device_id=QL700)

    def stall(*args):
        raise USBError(errno.EPIPE, 'Pipe error')
    plain.ctrl_transfer = stall
    pyusb.append(plain)
    # It does not take the request: an answer
    assert backends.device_id(PLAIN) == ''


def test_a_printer_on_usb_that_is_not_there_tells_none(pyusb):  # noqa: F811
    assert backends.device_id(PLAIN) == ''


def test_a_printer_on_usb_tells_none_without_libusb(monkeypatch):
    def no_libusb():
        raise backends.NoLibusb('No backend available')
    monkeypatch.setattr(backends, '_libusb', no_libusb)
    assert backends.device_id(PLAIN) == ''


@pytest.mark.parametrize('failure', [errno.EBUSY, errno.EIO])
def test_a_known_printer_whose_device_id_read_fails_keeps_the_one_it_told(detected, pyusb, monkeypatch, failure):  # noqa: F811
    # A Brother laser told before, busy or not answering while the search asks it
    laser = Device(0x0042, serial='E78123', device_id=LASER)
    monkeypatch.setitem(devices._usb_device_ids, devices._usb_key('usb://0x04f9:0x0042/E78123'), LASER)

    def failed(*args):
        raise USBError(failure, os.strerror(failure))
    laser.ctrl_transfer = failed
    pyusb.append(laser)
    told = detected()
    assert [p['path'] for p in told['printers']] == ['simulation'] and laser.endpoints[1].written == []


def test_a_printer_that_answered_no_device_id_takes_none_another_one_told(pyusb, monkeypatch):  # noqa: F811
    # Its key told by another printer before, e.g. of the same model without a serial number
    monkeypatch.setitem(devices._usb_device_ids, devices._usb_key(PLAIN), QL700)
    plain = Device(0x2042, serial='000B2', device_id=QL700)

    def stall(*args):
        raise USBError(errno.EPIPE, 'Pipe error')
    plain.ctrl_transfer = stall
    pyusb.append(plain)
    assert FOUND_USB_PRINTERS(USB_LISTING()) == ([(PLAIN, '')], [])


def test_a_detection_reads_the_printers_linux_shares_once(detected, pyusb, monkeypatch):  # noqa: F811
    read = []
    monkeypatch.setattr(backends, '_shared_bus_ids', lambda: read.append(1) or set())
    pyusb.extend([Device(0x0081, vendor=0x0a5f, serial='S1', device_id=EPL), Device(0x0013, vendor=0x0922, classes=(3, 8))])
    assert len(detected()['unknown']) == 2 and len(read) == 1


class Unreadable(Device):
    """A device whose configurations cannot be read."""

    def __iter__(self):
        raise USBError('Pipe error')


def test_a_device_that_cannot_be_read_leaves_the_others_listed(detected, pyusb):  # noqa: F811
    pyusb.extend([Unreadable(0x0001, vendor=0x1234), Device(0x0081, vendor=0x0a5f, serial='S1', device_id=EPL)])
    assert [found['name'] for found in detected()['unknown']] == ['Zebra Thermal Printer']


def test_the_same_printer_twice_is_reported_once(detected, pyusb):  # noqa: F811
    pyusb.extend([Device(0x0081, vendor=0x0a5f, serial='S1', device_id=EPL),
                  Device(0x0081, vendor=0x0a5f, serial='S2', device_id=EPL)])
    assert len(detected()['unknown']) == 1


@pytest.fixture
def nearby(tmp_path, monkeypatch):
    """The automatic detection with devices nearby on Bluetooth."""
    devices_found = []
    monkeypatch.setattr(printer, 'BLUETOOTH_DISCOVERY', True)
    monkeypatch.setattr(printer.bluetooth, 'discover', lambda timeout, classic=False: devices_found)
    monkeypatch.setattr(printer, '_bluetooth', {})
    monkeypatch.setattr(printer, '_bluetooth_searched', None)
    monkeypatch.setattr(printer, '_bluetooth_thread', None)
    monkeypatch.setattr(printer, 'USB_PRINTER_DEVICES', [])
    monkeypatch.setattr(devices, 'looked', 0.0)
    monkeypatch.setattr(niimbot.DRIVER, 'status', lambda device, model, unconfirmed=False: {
        'errors': [], 'path': device, 'model': model, 'status_type': 'Reply to status request'})
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = '?'

    def status(query=''):
        client.get('/labeldesigner/api/printer_status' + query)
        printer._bluetooth_thread.join(5)
        # The search may end before the scan that started it
        printer._last_scan_ts = 0
        return client.get('/labeldesigner/api/printer_status').get_json()
    return devices_found, status


def test_label_printers_on_bluetooth_no_driver_prints_on_are_reported(nearby):
    devices_found, status = nearby
    devices_found += [{'address': MAC, 'name': 'B31-H425040311', 'le': True, 'services': [NIIMBOT]},
                      {'address': '00:00:5E:00:53:02', 'name': 'B1-TEST0001', 'le': True, 'services': [NIIMBOT]},
                      {'address': '00:00:5E:00:53:03', 'name': 'Phone', 'le': True, 'services': []}]
    told = status()
    assert [p['path'] for p in told['printers']] == ['bt://00:00:5E:00:53:02', 'simulation']
    [b21] = told['unknown']
    assert (b21['where'], b21['name']) == ('bluetooth', 'Niimbot B31')
    assert 'Bluetooth name: B31\n' in b21['report'] and MAC not in str(b21) and 'H425040311' not in str(b21)


def test_a_printer_on_bluetooth_is_reported_until_three_searches_missed_it(nearby, monkeypatch):
    devices_found, status = nearby
    monkeypatch.setattr(printer, 'BLUETOOTH_INTERVAL', 0)
    devices_found.append({'address': MAC, 'name': 'B31-H425040311', 'le': True, 'services': []})
    assert [found['name'] for found in status()['unknown']] == ['Niimbot B31']
    devices_found.clear()
    # A round of advertising it missed, then two
    for _ in range(printer.UNKNOWN_KEPT - 1):
        assert [found['name'] for found in status('?look=1')['unknown']] == ['Niimbot B31']
    assert status('?look=1')['unknown'] == []


def test_a_printer_on_bluetooth_a_driver_claims_is_no_longer_reported(nearby, monkeypatch):
    devices_found, status = nearby
    monkeypatch.setattr(printer, 'BLUETOOTH_INTERVAL', 0)
    devices_found.append({'address': MAC, 'name': 'B31-H425040311', 'le': True, 'services': []})
    assert [found['name'] for found in status()['unknown']] == ['Niimbot B31']
    # The same address found as a printer a driver prints on, e.g. renamed
    devices_found[0] = {'address': MAC, 'name': 'B1-TEST0001', 'le': True, 'services': [NIIMBOT]}
    told = status('?look=1')
    assert f'bt://{MAC}' in [p['path'] for p in told['printers']] and told['unknown'] == []


def test_a_printer_on_bluetooth_a_driver_claimed_before_is_not_reported_under_another_name(nearby, monkeypatch):
    devices_found, status = nearby
    monkeypatch.setattr(printer, 'BLUETOOTH_INTERVAL', 0)
    devices_found.append({'address': MAC, 'name': 'B1-TEST0001', 'le': True, 'services': [NIIMBOT]})
    assert status()['unknown'] == []
    # Heard by the next search under another name, e.g. renamed
    devices_found[0] = {'address': MAC, 'name': 'B31-H425040311', 'le': True, 'services': []}
    told = status('?look=1')
    assert f'bt://{MAC}' in [p['path'] for p in told['printers']] and told['unknown'] == []


def test_the_usb_devices_are_not_listed_without_libusb(monkeypatch):
    def no_libusb():
        raise backends.NoLibusb('No backend available')
    monkeypatch.setattr(backends, '_libusb', no_libusb)
    with pytest.raises(backends.NoLibusb):
        backends.listing()
