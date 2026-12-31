import json
import pytest
import re

from PIL import Image

from app.labeldesigner import drivers
from app.labeldesigner.drivers.brother.commands import Raster
from app.labeldesigner.drivers.brother.labels import LABELS as BROTHER_LABELS, PTOUCH_LABELS
from app.labeldesigner.drivers.brother.models import MODELS as BROTHER_MODELS
from app.labeldesigner.drivers.brother.raster import convert
from app.labeldesigner.drivers.vc500w import NEVER_WHY
from app.labeldesigner.label_names import LABELS, SIZES, check_label_size, label_fits, label_printers, margin_presets
from tests.helpers import make_client


def _label(identifier):
    return next(label for label in LABELS if label.identifier == identifier)


def test_every_label_size_has_a_name():
    # A new label size of a driver needs a name, with its product code
    for driver in drivers.DRIVERS:
        assert {label.identifier for label in driver.labels} == set(driver.label_names)


def test_names_are_unique():
    # Among the sizes of each model, the same paper of both ESC/POS models is named alike
    for model in drivers.MODELS:
        names = [drivers.for_label(label.identifier).label_names[label.identifier]
                 for label in LABELS if label_fits(label, model)]
        assert len(set(names)) == len(names), model


def test_label_printers():
    assert label_printers(_label('103x164')) == ['QL-1100', 'QL-1110NWB']
    # DK-22246 is offered as "104" only
    assert label_printers(_label('103')) == []
    assert 'QL-1100' in label_printers(_label('104'))
    # TZe tapes only on P-touch printers with a wide enough print head
    assert label_printers(_label('pt36')) == ['PT-P900', 'PT-P900W', 'PT-P950NW', 'PT-P910BT']
    assert label_printers(_label('18')) == ['PT-P900', 'PT-P900W', 'PT-P950NW', 'PT-P910BT']
    assert 'PT-P700' in label_printers(_label('pt24'))
    assert 'PT-P900W' not in label_printers(_label('62'))
    # The black/red roll only on printers that print red
    assert label_printers(_label('62red')) == ['QL-800', 'QL-810W', 'QL-820NWB']


@pytest.mark.parametrize('identifier', ['pt12', 'pt18', 'pt24'])
def test_tapes_of_the_small_print_head_are_not_offered_to_the_pt_p900_series(identifier):
    # Made for the 128-pin print head at 180 dpi, the PT-P900 series printed
    # them half as large and in the wrong place
    wide = ['PT-D610BT', 'PT-E560BT'] if identifier == 'pt24' else ['PT-D410', 'PT-D460BT', 'PT-D610BT', 'PT-E310BT', 'PT-E560BT']
    assert label_printers(_label(identifier)) == ['PT-E550W', 'PT-P700', 'PT-P750W', 'PT-P710BT', *wide]
    with pytest.raises(ValueError, match='cannot be printed on a PT-P900W$'):
        check_label_size(identifier, 'PT-P900W')
    # Its own tapes stay
    own = [size for size in PTOUCH_LABELS if 'PT-P950NW' in label_printers(_label(size))]
    assert sorted(size for size in own if not size.startswith('hs')) == ['18', 'pt12-360', 'pt24-360', 'pt3.5', 'pt36', 'pt6-360', 'pt9-360']
    assert all(size == 'hs31' or size.endswith('-360') for size in own if size.startswith('hs'))


def test_every_offered_label_size_can_be_printed():
    for label in BROTHER_LABELS:
        for model in label_printers(label):
            image = Image.new('1', (label.dots_printable[0], label.dots_printable[1] or 100), 1)
            convert(Raster(model), [image], label.identifier, cut=True)


def test_label_designer_shows_brother_codes_and_printers(tmp_path):
    client = make_client(tmp_path)
    html = client.get('/labeldesigner/').get_data(as_text=True)
    config = json.loads(re.search(r'DESIGNER_CONFIG = (.*);</script>', html).group(1))
    sizes = {size['id']: size for size in config['label_sizes']}
    assert sizes['103x164']['name'] == '103 x 164 mm die-cut (DK-11247 / DK-1247)'
    assert sizes['103x164']['models'] == ['QL-1100', 'QL-1110NWB']
    assert sizes['103']['models'] == []
    assert sizes['pt36']['models'] == ['PT-P900', 'PT-P900W', 'PT-P950NW', 'PT-P910BT']


def test_printers_of_a_brother_label_size_share_one_dpi():
    for label in BROTHER_LABELS:
        assert len({BROTHER_MODELS[model].dpi for model in BROTHER_MODELS if label_fits(label, model)}) <= 1, label.identifier


def test_label_designer_gets_what_each_printer_offers(tmp_path):
    html = make_client(tmp_path).get('/labeldesigner/').get_data(as_text=True)
    config = json.loads(re.search(r'DESIGNER_CONFIG = (.*);</script>', html).group(1))
    sizes = {size['id']: size for size in config['label_sizes']}
    # Pages of several labels, where they are cut apart
    assert (sizes['niimbot13x35-2x1']['pieces'], sizes['62']['pieces']) == ([2, 1, 2], [1, 1, 0])
    assert (sizes['62']['dpi'], sizes['pt12']['dpi'], sizes['vc25']['dpi']) == ([300, 600], [180, 360], [320, 320])
    assert (sizes['pt36']['dpi'], sizes['18']['dpi']) == ([360, 720], [360, 720])
    models = config['models']
    assert set(models) == set(drivers.MODELS)
    assert models['QL-800'] == {'qualities': ['fast', 'quality', 'high'], 'high_res': True, 'cutter': True, 'manual_cutter': False,
                                'cuts_each': False, 'half_cut': False, 'chain': False, 'feed_waste': False, 'colors': 'red',
                                'never_cut': '', 'leaves_turned': True, 'lead_mm': 0, 'trail_mm': 0, 'vendor': 'Brother', 'calibration': False,
                                'sensing': False, 'two_rolls': False, 'shown_as': '', 'cut_on_printer': False, 'sheets': False,
                                'cutter_option': False, 'switch_off': ['never', '10', '20', '30', '40', '50', '60'],
                                'stays_on_while': ''}
    assert (models['QL-1100']['high_res'], models['PT-P700']['half_cut'], models['PT-P700']['chain']) == (False, False, True)
    assert models['PT-E550W']['half_cut'] and models['PT-E550W']['feed_waste']
    assert models['VC-500W'] == {'qualities': ['fast', 'quality'], 'high_res': False, 'cutter': True, 'manual_cutter': False,
                                 'cuts_each': False, 'half_cut': True, 'chain': False, 'feed_waste': False, 'colors': 'color',
                                 'never_cut': NEVER_WHY, 'leaves_turned': True, 'lead_mm': 0, 'trail_mm': 0, 'vendor': 'Brother', 'calibration': False,
                                 'sensing': False, 'two_rolls': False, 'shown_as': '', 'cut_on_printer': False, 'sheets': False,
                                 'cutter_option': False, 'switch_off': [], 'stays_on_while': ''}
    # The labels of the PUQU Q00 are torn off, those of the QL-500 cut with
    # its lever
    assert models['PUQU/Q00']['cutter'] is False and models['PUQU/Q00']['leaves_turned'] is True
    assert (models['PUQU/Q00']['manual_cutter'], models['QL-500']['cutter'], models['QL-500']['manual_cutter']) == (False, False, True)
    assert {model for model, caps in models.items() if not caps['cutter']} == {
        'QL-500', 'PUQU/Q00', 'PUQU/Q1', 'PUQU/AQ20', *drivers.NIIMBOT.models, 'Nelko/P21', *drivers.PHOMEMO.models, *drivers.SUPVAN.models, 'TSC/TSPL', 'TSC/TSPL-300', 'Zebra/ZPL', 'Zebra/ZPL-300',
        'DYMO/LabelWriter-450', 'DYMO/LabelWriter-450-Twin-Turbo', 'DYMO/LabelWriter-4XL', 'DYMO/LabelWriter-SE450',
        'DYMO/LabelWriter-550', 'DYMO/LabelWriter-550-Turbo', 'DYMO/LabelWriter-5XL', 'DYMO/LabelWriter-Wireless',
        'DYMO/LabelManager-PnP', 'DYMO/LabelManager-280', 'DYMO/LabelManager-420P', 'DYMO/LabelManager-PC-II',
        'Other/IPP', 'Other/IPP-203', 'Other/Office', 'PT-D410', 'PT-D460BT', 'PT-E310BT', 'TD-2020', 'TD-2120N', 'TD-2125N',
        'TD-2125NWB', 'TD-2130N', 'TD-2135N', 'TD-2135NWB', *drivers.CAT.models}
    # The PT-D460BT family is cut by hand, the PT-D610BT and the PT-E560BT
    # by their automatic cutter after each label, not told otherwise
    assert all(models[model]['manual_cutter'] for model in ('PT-D410', 'PT-D460BT', 'PT-E310BT'))
    assert {model for model, caps in models.items() if caps['cuts_each']} == {'PT-D610BT', 'PT-E560BT'}
    assert [(models[model]['manual_cutter'], models[model]['chain'], models[model]['half_cut']) for model in ('PT-D610BT', 'PT-E560BT')] == \
        [(False, False, False)] * 2
    # Printers on IPP cut as they are set up, office printers print sheets
    assert {model for model, caps in models.items() if caps['cut_on_printer']} == {'Other/IPP', 'Other/IPP-203'}
    assert {model for model, caps in models.items() if caps['sheets']} == {'Other/Office'}
    assert models['Other/Office']['model_shown'] == 'Office printer'
    assert models['Zebra/ZPL']['leaves_turned'] is True and models['TSC/TSPL']['leaves_turned'] is True
    # Told how they find their labels, the others find them by themselves
    assert {model for model, caps in models.items() if caps['sensing']} == {'TSC/TSPL', 'TSC/TSPL-300', 'Zebra/ZPL', 'Zebra/ZPL-300'}
    assert config['rolls'] == [['gap', 'Labels with gaps'], ['mark', 'Black marks on the back'], ['endless', 'Continuous roll']]
    assert models['PUQU/Q00']['vendor'] == 'PUQU'
    # Listed as the model they are shown as
    assert {model: caps['shown_as'] for model, caps in models.items() if caps['shown_as']} == {
        'Epson/ESC-POS-180': 'Epson/ESC-POS', 'TSC/TSPL-300': 'TSC/TSPL', 'Zebra/ZPL-300': 'Zebra/ZPL',
        'DYMO/LabelWriter-SE450': 'DYMO/LabelWriter-450', 'Other/IPP': 'Other/printer', 'Other/IPP-203': 'Other/printer',
        **{f'{model}-300': model for model in ('TD-2310D', 'TD-2320D', 'TD-2320DSA', 'TD-2350D', 'TD-2350DSA')}}


def test_check_label_size():
    from app.labeldesigner.label_names import check_label_size
    check_label_size('103x164', 'QL-1100')
    # "103" is not offered in the label designer, but saved labels may use it
    check_label_size('103', 'QL-1100')
    # Unknown models are left to the Brother driver
    check_label_size('62', 'QL-9999')
    with pytest.raises(ValueError, match=r'^The label size 103 x 164 mm die-cut \(DK-11247 / DK-1247\) cannot be printed on a QL-800$'):
        check_label_size('103x164', 'QL-800')
    with pytest.raises(ValueError, match='cannot be printed on a PT-P700'):
        check_label_size('pt36', 'PT-P700')
    with pytest.raises(ValueError, match='^Unknown label size: 99x99$'):
        check_label_size('99x99', 'QL-800')


@pytest.mark.parametrize('identifier, pins', [('pt6', range(48, 80)), ('pt9', range(39, 89)), ('pt12', range(29, 99))])
def test_narrow_tze_tapes_use_the_pins_of_the_raster_command_reference(identifier, pins):
    # Placed on the print head as in Brother's raster command reference
    printers = label_printers(_label(identifier))
    assert 'PT-E550W' in printers
    assert 'PT-P900W' not in printers
    image = Image.new('1', (len(pins), 40), 0)
    raster = Raster('PT-E550W')
    convert(raster, [image], identifier, cut=True, rotate=0)
    data = raster.data
    used = set()
    i = data.index(b'M\x00') + 2
    while data[i] == 0x47:
        n = int.from_bytes(data[i + 1:i + 3], 'little')
        bits = int.from_bytes(data[i + 3:i + 3 + n], 'big')
        used |= {pin for pin in range(128) if bits >> (127 - pin) & 1}
        i += 3 + n
    assert used == set(pins)


def test_vc500w_takes_only_its_tapes():
    from app.labeldesigner.label_names import label_size_problem
    assert label_printers(_label('vc25')) == ['VC-500W']
    assert 'VC-500W' not in label_printers(_label('62'))
    assert label_size_problem('vc50', 'VC-500W') == ''
    assert label_size_problem('62', 'VC-500W') == 'The label size 62 mm endless (DK-22205 / DK-2205) cannot be printed on a VC-500W'
    assert label_size_problem('vc12', 'QL-800') == 'The label size 12 mm full color tape (VC-500W) cannot be printed on a QL-800'
    # A model told with a vowel first takes "an"
    assert label_size_problem('62', 'Epson/ESC-POS') == 'The label size 62 mm endless (DK-22205 / DK-2205) cannot be printed on an Epson ESC-POS'


@pytest.mark.parametrize('label_size, model', [('vc25', 'QL-800'), ('62', 'VC-500W')])
def test_tape_of_another_printer_is_refused_with_its_name(tmp_path, label_size, model):
    from app.labeldesigner.label_names import label_size_problem
    text = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'x', 'size': '40'}])
    response = make_client(tmp_path).post('/labeldesigner/api/print', data={
        'printer': 'simulation', 'label_size': label_size, 'model': model, 'print_type': 'text', 'text': text})
    assert response.status_code == 400
    assert response.get_json()['message'] == label_size_problem(label_size, model) != ''


def test_margin_presets_are_in_proportion_to_the_width_of_the_label():
    # Given for 62 mm wide labels, 696 dots
    assert margin_presets(SIZES['62'], (24, 24, 35, 35)) == {
        'none': (0, 0, 0, 0), 'tight': (12, 12, 18, 18), 'normal': (24, 24, 35, 35), 'large': (48, 48, 70, 70)}
    # 306 dots across 29 mm tape, 117 across the 9 mm tape of the VC-500W
    assert margin_presets(SIZES['29'], (24, 24, 35, 35))['normal'] == (11, 11, 15, 15)
    assert margin_presets(SIZES['vc9'], (24, 24, 35, 35)) == {
        'none': (0, 0, 0, 0), 'tight': (2, 2, 3, 3), 'normal': (4, 4, 6, 6), 'large': (8, 8, 12, 12)}
    # Of a page of several labels, one of them
    assert margin_presets(SIZES['niimbot15x8-2x3'], (24, 24, 35, 35))['normal'] == (4, 4, 6, 6)
