"""Label printers the search finds that no driver prints on, e.g. a DYMO
LabelWriter 400 on USB or a Niimbot B31 on Bluetooth, and their report for the
form on GitHub. A report tells the kind of printer only: the version, the
connection, the USB IDs, the fields of the device ID that name the model,
the Bluetooth name without its serial number and the services it
advertises. Never serial numbers, addresses, host names, paths or names
printers were given. Nothing is sent to a device to find out more: printers
on USB are only asked for their device ID and serial number, as by the search
for printers."""

import re
import uuid

from .adding import FIELDS
from .drivers import MODELS, devices
from .drivers.brother import USB_VENDOR as BROTHER_VENDOR, models as brother_models
from .drivers.dymo import VENDOR_ID as DYMO
from .drivers.niimbot.protocol import NIIMBOT_SERVICE
from .issue_forms import form_url, version

TEMPLATE = 'new_printer.yml'
# Makers of label printers by their USB vendor ID as usb.ids names them,
# Niimbot by its B1. Their devices without a printer interface are found
# too, e.g. a DYMO LabelManager PnP.
LABEL_MAKERS = {DYMO: 'DYMO', 0x1203: 'TSC', 0x3513: 'Niimbot', 0x0a5f: 'Zebra', 0x0b0b: "Datamax-O'Neil",
                0x0828: 'SATO', 0x0985: 'cab', 0x0d8a: 'King Jim'}
# Their products usb.ids names that have no printer interface
PRODUCTS = {(DYMO, 0x0013): 'LabelManager 400', (DYMO, 0x1001): 'LabelManager PnP',
            (0x0d8a, 0x0101): 'TEPRA PRO', (0x0d8a, 0x4001): 'KL-P1000'}
# DYMO's postal scales
NOT_PRINTERS = {DYMO: range(0x8000, 0x10000)}
# Command sets of office printers: PCL, PostScript, PDF, AirPrint, IPP
# Everywhere, Epson and Canon inkjets, Canon lasers, PJL, and lasers the
# computer draws for (Brother, Samsung, HP, Canon, GDI)
OFFICE = re.compile(r'(PCL|POSTSCRIPT|PS$|PDF|URF|PWG|ESCPL2|ESCPR|BJ|LIPS|PJL|HBP|SPL|ACL|CAPT|GDI|QPDL|XPS)',
                    re.IGNORECASE)
# Command sets of label printers: ZPL, EPL, TSPL, CPCL, DPL, ESC/POS,
# Brother's raster commands, XPP of TSPL printers like the Rollo after LPrint
LABEL_COMMANDS = re.compile(r'(ZPL|EPL|TSPL|CPCL|DPL|ESC/?POS|PT-|XPP)', re.IGNORECASE)
# Makers of label printers as device IDs name them
LABEL_MFG = re.compile(r'(DYMO|TSC|NIIMBOT|ZEBRA|DATAMAX|SATO|CAB|KING ?JIM)\b', re.IGNORECASE)
# Lines of label printers of makers of office printers, which may name
# office commands: Epson's ColorWorks, Brother's QL, PT and TD
LABEL_LINES = re.compile(r'\b(TM-C|CW-C|QL-|PT-[A-Z]?|TD-)\d', re.IGNORECASE)
# Niimbot's models by niimbluelib (MIT), those a driver prints on left out
# by on_bluetooth(). They tell <model>-<serial number> as their name; models
# of two characters count only with Niimbot's service, other devices may be
# named so.
NIIMBOT_MODELS = frozenset((
    'A1_PRO', 'A20', 'A203', 'A63', 'A8', 'A8_P', 'B1_PRO', 'B1_SE', 'B11', 'B16', 'B18', 'B18S', 'B2', 'B2_PRO',
    'B203', 'B21', 'B21_PRO', 'B21_C2B', 'B21_L2B', 'B21S', 'B21S_C2B', 'B3', 'B31', 'B32', 'B32R', 'B3S', 'B3S_A',
    'B3S_P', 'B4', 'B4_PRO', 'B50', 'B50W', 'C1', 'D101', 'D11', 'D11_H', 'D11_PRO', 'D11S', 'EP1C', 'EP2M_H', 'EP3M',
    'ET10', 'H1', 'H1S', 'JC_M90', 'K2', 'K3', 'K3_ITD', 'K3_W', 'K4', 'M2_H', 'M3', 'MP3K', 'MP3K_W', 'N1', 'P1', 'P18',
    'P1S', 'S1', 'S3', 'S6', 'S6_P', 'T2S', 'T6', 'T7', 'T8', 'T8S', 'TP2M_H', 'Z401'))
NIIMBOT_NAMES = frozenset(model for model in NIIMBOT_MODELS if len(model) > 2)
# By the name without underscores, as a printer may leave them out, e.g. K3W-<serial>
NIIMBOT_PLAIN = {model.replace('_', ''): model for model in NIIMBOT_MODELS}
NIIMBOT_NAME = re.compile(r'(?P<model>[A-Z0-9_]+)-(?=[A-Z]*[0-9])[A-Z0-9]{4,}', re.IGNORECASE)
# Brother's printers tell their model and serial number, e.g.
# PT-P300BT<serial>: P-touch printers of other models by this
PTOUCH_NAME = re.compile(r'(?P<model>PT-[A-Z][0-9]{3}BT)[A-Z0-9]*', re.IGNORECASE)
# Brother's models by their names in capitals, and a name of one, the longest first
_BROTHER = {model.upper(): model for model in brother_models.MODELS}
_BROTHER_NAME = re.compile('(?P<model>' + '|'.join(re.escape(model) for model in sorted(_BROTHER, key=len, reverse=True))
                           + ')[A-Z0-9]*', re.IGNORECASE)
# The models Labelburg prints on in capitals, e.g. NIIMBOT/B21
# Without underscores, see NIIMBOT_PLAIN
_PRINTED = frozenset(model.upper().replace('_', '') for model in MODELS)
# What a field must not tell: everything after a word that names a serial
# number, an address or an owner, MAC addresses as 12 hex digits with or
# without separators, IPv4 and IPv6 addresses, host names, paths
_NAMED = re.compile(r'\b(SN|S/N|SERIAL|MAC|IP|HOST|OWNER)(?![A-Z0-9-]).*', re.IGNORECASE | re.DOTALL)
_IPV4 = re.compile(r'\d{1,3}(\.\d{1,3}){3}')
_ADDRESS = re.compile(r'(?<![0-9A-Z])[0-9A-F]{2}([:. -]?[0-9A-F]{2}){5}(?![0-9A-Z])'
                      r'|(?<![\w:])[0-9A-F]{0,4}(:[0-9A-F]{0,4}){2,7}(?![\w:])'
                      r'|[A-Z0-9-]+(\.[A-Z0-9-]+)*\.[A-Z]{2,}\b|(?<![\w/])/\S*|\b[A-Z]:\\\S*', re.IGNORECASE)
_WORD = re.compile(r'[A-Z0-9]+', re.IGNORECASE)
# A printer on USB that tells neither its maker nor its model
ON_USB = 'Printer on USB'
# Characters of a field and services told at most
LONGEST = 120
MOST_SERVICES = 8


# A word of so many digits may be a serial number: the report on GitHub
# leaves out more of them than the Settings, see devices.device_name()
REPORTED_DIGITS = 5


def clean(text: str, digits: int = REPORTED_DIGITS) -> str:
    """A field as a report tells it: without addresses and words of digits
    digits or more, at most LONGEST characters."""
    text = _ADDRESS.sub('', _IPV4.sub('', _NAMED.sub('', str(text or ''))))
    text = _WORD.sub(lambda m: '' if sum(c.isdigit() for c in m.group()) >= digits else m.group(), text)
    return re.sub(r'\s+', ' ', text).strip(' -_:;,/')[:LONGEST].strip()


def _named(fields: dict, ids: tuple[int, int] | None, digits: int) -> str:
    """Maker and model as the printer list names printers, see
    devices.device_name(), words of digits digits or more left out."""
    vendor = LABEL_MAKERS.get(ids[0], '') if ids else ''
    maker, model = clean(fields.get('MFG', ''), digits), clean(fields.get('MDL', ''), digits)
    maker = vendor if maker.casefold() in devices.NO_MAKER else maker or vendor
    name = devices.device_name(f"MFG:{maker};MDL:{model or PRODUCTS.get(ids, '')};CMD:{fields.get('CMD', '')};", vendor)
    return name or (f'{maker} printer' if maker else ON_USB)


def _commands(fields: dict) -> list[str]:
    return [command.strip() for command in fields.get('CMD', '').split(',') if command.strip()]


def _label_line(fields: dict) -> bool:
    """Whether a device ID names a maker of label printers or a line of them."""
    return bool(LABEL_MFG.match(fields.get('MFG', '').strip()) or LABEL_LINES.search(fields.get('MDL', '')))


def office(fields: dict) -> bool:
    """Whether a device ID, by its fields, is one of an office printer: it
    names the commands of one and neither those nor the line of a label printer."""
    commands = _commands(fields)
    return (any(OFFICE.match(command) for command in commands) and not _label_line(fields)
            and not any(LABEL_COMMANDS.match(command) for command in commands))


def label_printer(fields: dict, ids: tuple[int, int] | None) -> bool:
    """Whether a printer no driver prints on, by the fields of its device ID
    and its vendor and product ID, is a label printer: one of a maker of
    label printers or that names their commands, never an office printer."""
    if office(fields):
        return False
    return bool(ids and label_maker(ids) or _label_line(fields) or any(LABEL_COMMANDS.match(command) for command in _commands(fields)))


def brother(fields: dict) -> bool:
    """Whether a device ID names Brother as the maker."""
    return fields.get('MFG', '').strip().upper().startswith('BROTHER')


def asks_brother(device_id: str, ids: tuple[int, int] | None) -> bool:
    """Whether a printer no driver claims gets Brother's status request, which
    tells its model: one of Brother's naming PT-CBP, or by Brother's vendor ID
    one that tells no device ID. A receipt printer takes it as a cut."""
    brothers_id = bool(ids) and ids[0] == BROTHER_VENDOR
    if not device_id.strip():
        return brothers_id
    fields = devices.device_id_fields(device_id)
    return (brother(fields) or brothers_id) and 'PT-CBP' in (command.upper() for command in _commands(fields))


def label_maker(ids: tuple[int, int]) -> bool:
    """Whether a USB device is one of a maker of label printers, see
    LABEL_MAKERS, and no other device of theirs."""
    vendor, product = ids
    return vendor in LABEL_MAKERS and product not in NOT_PRINTERS.get(vendor, ())


def on_usb(device_id: str, ids: tuple[int, int] | None) -> dict:
    """A printer on USB no driver prints on by its device ID, empty where it
    tells none, and its vendor and product ID, None where unknown."""
    fields = devices.device_id_fields(device_id)
    told = {name: value for name in FIELDS if (value := clean(fields.get(name, '')))}
    maker, model = told.get('MFG', ''), told.get('MDL', '')
    # A description is free text: told only where it repeats maker and model
    named = {word.upper() for word in _WORD.findall(f'{maker} {model}')}
    if not {word.upper() for word in _WORD.findall(told.get('DES', ''))} <= named:
        del told['DES']
    # Shown in the Settings by the rule of the printer list, reported by the stricter one
    return {'where': 'usb', 'name': _named(fields, ids, devices.SERIAL_DIGITS), 'reported': _named(fields, ids, REPORTED_DIGITS),
            'usb_id': f'{ids[0]:04x}:{ids[1]:04x}' if ids else '', 'device_id': told}


def left_out(found: dict) -> str:
    """The hint for a printer on USB, as on_usb() tells it, that is no label
    printer and no office printer, which is neither asked nor reported."""
    if found['name'] == ON_USB:
        return 'Found a printer on USB that Labelburg cannot print on'
    return f"Found {found['name']} on USB, Labelburg cannot print on it"


def _brother(name: str) -> tuple[str, bool] | None:
    """The model of a Brother printer a Bluetooth name tells and whether
    Labelburg prints on it, None for other names."""
    if known := _BROTHER_NAME.fullmatch(name):
        return _BROTHER[known['model'].upper()], True
    ptouch = PTOUCH_NAME.fullmatch(name)
    return (ptouch['model'].upper(), False) if ptouch else None


def on_bluetooth(device: dict) -> dict | None:
    """A label printer on Bluetooth as bluetooth.discover() found it that no
    driver prints on there, by its name, or by Niimbot's service and a name
    Niimbot gives; None for other devices."""
    name = str(device.get('name') or '').strip()
    niimbot, brother = NIIMBOT_NAME.fullmatch(name), _brother(name)
    service = NIIMBOT_SERVICE in device.get('services', [])
    plain = niimbot['model'].upper().replace('_', '') if niimbot else ''
    model = NIIMBOT_PLAIN.get(plain, plain)
    shown = ''
    # A model Labelburg prints on, also where its driver did not claim it,
    # e.g. a B21 heard on classic Bluetooth only
    if niimbot and f'NIIMBOT/{plain}' in _PRINTED:
        return None
    if niimbot and (model in NIIMBOT_NAMES or service and model in NIIMBOT_MODELS):
        maker = 'Niimbot'
    elif niimbot and service:
        maker, model = 'Niimbot', ''
    elif brother:
        maker, (model, known) = 'Brother', brother
        if known and brother_models.MODELS[model].bluetooth:
            return None
        # One Labelburg prints on over USB or the network only
        shown = ' over Bluetooth' if known else ''
    else:
        return None
    model = clean(model)
    kinds = [kind for kind, on in (('Bluetooth LE', device.get('le')), ('classic Bluetooth', device.get('classic'))) if on]
    services = [str(uuid.UUID(bytes=bytes(service[::-1]))) for service in device.get('services', [])
                if len(service) == 16][:MOST_SERVICES]
    return {'where': 'bluetooth', 'name': (f'{maker} {model}' if model else f'{maker} printer') + shown,
            'connection': ' and '.join(kinds) or 'Bluetooth', 'bluetooth_name': model, 'services': services}


def _found(found: dict) -> list[str]:
    """What was found of the printer, a line each."""
    if found['where'] == 'bluetooth':
        lines = [f"Connection: {found['connection']}"]
        if found['bluetooth_name']:
            lines.append(f"Bluetooth name: {found['bluetooth_name']}")
        if found['services']:
            lines.append(f"Services: {', '.join(found['services'])}")
        return lines
    lines = ['Connection: USB']
    if found['usb_id']:
        lines.append(f"USB ID: {found['usb_id']}")
    if found['device_id']:
        lines.append('Device ID: ' + ''.join(f'{name}:{value};' for name, value in found['device_id'].items()))
    return lines


def _reported(found: dict) -> str:
    return found.get('reported', found['name'])


def report(found: dict, build: dict) -> str:
    """The report to copy."""
    return '\n'.join([f'Version: {version(build)}', f"Printer: {_reported(found)}", *_found(found)])


def report_url(found: dict, build: dict) -> str:
    """The form for new printers on GitHub with the report filled in."""
    values = {'title': f"New printer: {_reported(found)}", 'version': version(build),
              'printer': _reported(found), 'found': '\n'.join(_found(found))}
    return form_url(TEMPLATE, values)


def entry(found: dict, build: dict) -> dict:
    """A printer found as /api/printer_status tells it in unknown."""
    return {'where': found['where'], 'name': found['name'], 'report': report(found, build),
            'report_url': report_url(found, build)}
