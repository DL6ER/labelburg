"""The demo printer of the label designer: any model the drivers know,
chosen in the Settings, with the tapes of that model."""
import contextlib
import os

import pytest

from app.labeldesigner import drivers, printer_settings, tape
from app.labeldesigner.drivers import MODELS
from tests.browser.test_editor import sent, type_label, wait_for_preview
from tests.browser.test_settings import back_to_the_editor, open_settings, setting

MODEL = '[data-card="0"] select[data-k="demo_model"]'


@pytest.fixture
def designer(browser, server, app):
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    context = browser.new_context(viewport={'width': 1326, 'height': 924}, locale='en-US')
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(server + '/labeldesigner/')
    page.wait_for_selector('#field .ln')
    wait_for_preview(page)
    yield page
    context.close()
    # The model chosen here does not reach other tests
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    assert errors == []


def test_the_demo_printer_is_named_so(designer):
    assert designer.inner_text('#printerChip b') == 'Demo printer'
    # The printer drawn below the label names its model
    assert designer.text_content('#slot .model') == designer.text_content('#vslot .model') == 'Demo Brother QL-800'
    open_settings(designer)
    card = designer.inner_text('[data-card="0"]')
    assert 'Demo printer' in card and 'Brother QL-800, Ready, prints nothing' in card
    assert 'simulat' not in card.lower()


def test_the_demo_printer_names_its_roll_without_a_warning(designer):
    # Any roll of its model, none is missing
    assert designer.is_hidden('#tapeNote')
    designer.click('#printerChip')
    assert designer.inner_text('.pp [data-p="0"] small') == 'Brother QL-800, Ready, prints nothing, 62 mm endless'
    designer.keyboard.press('Escape')
    open_settings(designer)
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'VC-500W')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'VC-500W'")
    back_to_the_editor(designer)
    assert designer.is_hidden('#tapeNote')
    designer.click('#printerChip')
    assert designer.inner_text('.pp [data-p="0"] small') == 'Brother VC-500W, Ready, prints nothing, 9 mm color tape'


def test_a_pt_p900_offers_its_tapes_from_narrow_to_wide(designer):
    open_settings(designer)
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'PT-P900W')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'PT-P900W'")
    offered = designer.eval_on_selector_all('[data-card="0"] select[data-k="label_size"] option', 'os => os.map(o => o.textContent)')
    assert offered[1:] == [f'{mm} mm (TZe tape)' for mm in ('3.5', '6', '9', '12', '18', '24', '36')] + \
        [f'{mm} mm (HSe tube)' for mm in ('5.2', '5.8', '8.8', '9.0', '11.2', '11.7', '17.7', '21.0', '23.6', '31.0')]


def test_the_demo_printer_offers_every_model(designer):
    open_settings(designer)
    assert designer.input_value(MODEL) == 'QL-800'
    assert designer.eval_on_selector_all(f'{MODEL} optgroup', 'gs => gs.map(g => g.label)') == [
        'Brother', 'Cat printer', 'DYMO', 'Epson', 'Nelko', 'Niimbot', 'Other', 'Phomemo', 'PUQU', 'Supvan', 'TSC', 'Zebra']
    # Once each name: not the models shown as another one, nor "Other printer"
    shown_as = {model for driver in drivers.DRIVERS for model in driver.shown_as}
    assert shown_as == {'Epson/ESC-POS-180', 'TSC/TSPL-300', 'Zebra/ZPL-300', 'DYMO/LabelWriter-SE450',
                        'Other/IPP', 'Other/IPP-203', 'TD-2310D-300', 'TD-2320D-300', 'TD-2320DSA-300',
                        'TD-2350D-300', 'TD-2350DSA-300'}
    assert sorted(designer.eval_on_selector_all(f'{MODEL} option', 'os => os.map(o => o.value)')) == sorted(set(MODELS) - shown_as)
    for vendor, models in (('Epson', ['ESC-POS']), ('TSC', ['TSPL']), ('Zebra', ['ZPL']),
                           ('DYMO', ['LabelManager 280', 'LabelManager 420P', 'LabelManager PC II', 'LabelManager PnP',
                                     'LabelWriter 4XL', 'LabelWriter 5XL', 'LabelWriter 450', 'LabelWriter 450 Duo Tape', 'LabelWriter 450 Twin Turbo',
                                     'LabelWriter 550', 'LabelWriter 550 Turbo', 'LabelWriter Wireless'])):
        assert designer.eval_on_selector_all(f'{MODEL} optgroup[label="{vendor}"] option', 'os => os.map(o => o.textContent)') == models
    brother = designer.eval_on_selector_all(f'{MODEL} optgroup[label="Brother"] option', 'os => os.map(o => o.textContent)')
    assert brother[:15] == ['PT-D410', 'PT-D460BT', 'PT-D610BT', 'PT-E310BT', 'PT-E550W', 'PT-E560BT', 'PT-P700', 'PT-P710BT',
                            'PT-P750W', 'PT-P900', 'PT-P900W', 'PT-P910BT', 'PT-P950NW', 'QL-500', 'QL-550']
    assert brother[brother.index('QL-1115NWB'):] == [
        'QL-1115NWB', 'TD-2020', 'TD-2120N', 'TD-2125N', 'TD-2125NWB', 'TD-2130N', 'TD-2135N', 'TD-2135NWB', 'TD-2310D',
        'TD-2320D', 'TD-2320DSA', 'TD-2350D', 'TD-2350DSA', 'TD-4210D', 'TD-4215D', 'TD-4410D', 'TD-4415D', 'TD-4420DN',
        'TD-4425DN', 'TD-4455DNWB', 'TD-4520DN', 'TD-4525DN', 'TD-4550DNWB', 'TD-4555DNWB', 'VC-500W']
    # Shown without the maker, the group names it
    assert designer.eval_on_selector_all(f'{MODEL} optgroup[label="Niimbot"] option', 'os => os.map(o => o.textContent)') == [
        'B1', 'B1 Pro', 'B3S', 'B3S_P', 'B4', 'B18', 'B21', 'B21 C2B', 'B21 L2B', 'B21 Pro', 'B21S', 'B21S C2B', 'D11',
        'D11-H', 'D11S', 'D101', 'D110', 'D110_M', 'H1S', 'K3', 'K3W', 'M2-H', 'M3', 'N1']
    # An office printer, to try sheets of labels
    assert designer.eval_on_selector_all(f'{MODEL} optgroup[label="Other"] option', 'os => os.map(o => o.textContent)') == ['Office printer']
    assert designer.eval_on_selector_all(f'{MODEL} optgroup[label="Cat printer"] option', 'os => os.map(o => o.textContent)') == [
        'GB01', 'GB02', 'GB03', 'GT01', 'MX05', 'MX06', 'MX08', 'MX09', 'MX10', 'MX11', 'PD01', 'YT01']


def test_a_cat_printer_brings_its_paper_and_prints_as_it(designer):
    open_settings(designer)
    with designer.expect_response('**/api/settings') as answer:
        designer.select_option(MODEL, 'Cat/GB01')
    assert answer.value.ok
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'Cat/GB01' && labelEditor.S.tape === 'cat48'")
    assert 'Cat printer GB01' in designer.inner_text('[data-card="0"]')
    offered = designer.eval_on_selector_all('[data-card="0"] select[data-k="label_size"] option', 'os => os.map(o => [o.value, o.textContent])')
    assert offered[1:] == [['cat48', '48 mm endless']] and [value for value, _ in offered] == [''] + tape.takes('Cat/GB01')
    # Torn off, there is no cutter to set
    assert 'Torn off' in designer.inner_text('[data-card="0"]')
    back_to_the_editor(designer)
    assert designer.text_content('#slot .model') == 'Demo Cat printer GB01'
    type_label(designer, 'Shelf 3')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    fields = sent(request.value)
    assert (fields['printer'], fields['model'], fields['label_size']) == ('simulation', 'Cat/GB01', 'cat48')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')


def test_another_model_comes_with_its_calibration_at_once(designer):
    # As the server tells them, before the printers are asked again, e.g. behind a look for printers
    open_settings(designer)
    held = []
    designer.route('**/api/printer_status*', lambda route: held.append(route))
    card = designer.locator('[data-card="0"]')
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'Niimbot/B1')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'Niimbot/B1'", timeout=5000)
    assert designer.evaluate('() => labelEditor.S.printers[0].calibration_kind') in ('narrow', 'wide', 'round')
    card.locator('[data-cal-open]').wait_for()
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'QL-800')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'QL-800' && !('calibration_kind' in labelEditor.S.printers[0])", timeout=5000)
    assert card.locator('[data-cal-open]').count() == 0
    for route in held:
        with contextlib.suppress(Exception):
            route.abort()


def test_the_model_chosen_brings_its_tapes_and_prints_as_it(designer):
    open_settings(designer)
    with designer.expect_response('**/api/settings') as answer:
        designer.select_option(MODEL, 'VC-500W')
    assert answer.value.ok
    assert sent(answer.value.request) == {'printer': 'simulation', 'model': 'QL-800', 'demo_model': 'VC-500W'}
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'VC-500W' && labelEditor.S.tape === 'vc9'")
    assert designer.input_value(MODEL) == 'VC-500W'
    assert 'Brother VC-500W' in designer.inner_text('[data-card="0"]')
    offered = designer.eval_on_selector_all('[data-card="0"] select[data-k="label_size"] option', 'os => os.map(o => o.value)')
    assert offered == [''] + tape.takes('VC-500W')
    assert designer.input_value('[data-card="0"] select[data-k="label_size"]') == 'vc9'
    assert 'Any roll this model takes.' in designer.inner_text('[data-card="0"]')
    back_to_the_editor(designer)
    assert designer.text_content('#slot .model') == 'Demo Brother VC-500W'
    type_label(designer, 'Shelf 3')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    fields = sent(request.value)
    assert (fields['printer'], fields['model'], fields['label_size']) == ('simulation', 'VC-500W', 'vc9')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')
    # Kept on the server, another visit shows it
    designer.reload()
    open_settings(designer)
    assert designer.input_value(MODEL) == 'VC-500W'


def test_a_dymo_labelwriter_offers_its_address_labels(designer):
    open_settings(designer)
    with designer.expect_response('**/api/settings') as answer:
        designer.select_option(MODEL, 'DYMO/LabelWriter-450')
    assert answer.value.ok
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'DYMO/LabelWriter-450' && labelEditor.S.tape === 'dymo28x89'")
    sizes = '[data-card="0"] select[data-k="label_size"]'
    offered = designer.eval_on_selector_all(f'{sizes} option', 'os => os.map(o => o.value)')
    assert offered == [''] + tape.takes('DYMO/LabelWriter-450') and 'dymo102x152' not in offered
    assert designer.eval_on_selector(f'{sizes} option[value="dymo28x89"]', 'o => o.textContent') == '28 x 89 mm'
    assert designer.input_value(sizes) == 'dymo28x89'
    card = designer.inner_text('[data-card="0"]')
    assert 'DYMO LabelWriter 450' in card and 'Torn off' in card
    back_to_the_editor(designer)
    assert designer.text_content('#slot .model') == 'Demo DYMO LabelWriter 450'
    type_label(designer, 'Jane Doe')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    fields = sent(request.value)
    assert (fields['printer'], fields['model'], fields['label_size']) == ('simulation', 'DYMO/LabelWriter-450', 'dymo28x89')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')


def test_a_brother_td_printer_offers_its_rd_rolls(designer):
    open_settings(designer)
    with designer.expect_response('**/api/settings') as answer:
        designer.select_option(MODEL, 'TD-4420DN')
    assert answer.value.ok
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'TD-4420DN' && labelEditor.S.tape.startsWith('td4-')")
    sizes = '[data-card="0"] select[data-k="label_size"]'
    offered = designer.eval_on_selector_all(f'{sizes} option', 'os => os.map(o => o.value)')
    assert offered == [''] + tape.takes('TD-4420DN') and '62' not in offered
    assert designer.eval_on_selector(f'{sizes} option[value="td4-102x152"]', 'o => o.textContent') == '102 x 152 mm'
    assert designer.eval_on_selector(f'{sizes} option[value="td4-102"]', 'o => o.textContent') == '102 mm endless'
    with designer.expect_response('**/api/settings'):
        designer.select_option(sizes, 'td4-102x152')
    designer.wait_for_function("() => labelEditor.S.tape === 'td4-102x152'")
    card = designer.inner_text('[data-card="0"]')
    # Its cutter is an option, without it the labels are torn off
    assert 'Brother TD-4420DN' in card and 'Not attached' in card and 'Torn off' in card
    cutter = '[data-card="0"] [data-k="cutter"]'
    assert designer.eval_on_selector_all(cutter, 'bs => bs.map(b => b.textContent)') == ['Not attached', 'Attached']
    with designer.expect_response('**/api/settings') as answer:
        designer.click(f'{cutter}[data-v="1"]')
    assert answer.value.ok and sent(answer.value.request)['cutter'] == '1'
    designer.wait_for_selector('[data-card="0"] [data-k="cut"][data-v="each"]')
    assert 'Torn off' not in designer.inner_text('[data-card="0"]')
    back_to_the_editor(designer)
    assert designer.text_content('#slot .model') == 'Demo Brother TD-4420DN'
    type_label(designer, 'Parcel 7')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    fields = sent(request.value)
    assert (fields['printer'], fields['model'], fields['label_size'], fields['cut']) == ('simulation', 'TD-4420DN', 'td4-102x152', 'each')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')


def test_a_cutter_set_attached_cuts_at_once(designer):
    # Before the printers are asked again, the status told it has none
    open_settings(designer)
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'TD-4420DN')
    designer.wait_for_function("() => (labelEditor.S.printers[0].caps || {}).cutter === false")
    held = []
    designer.route('**/api/printer_status*', lambda route: held.append(route))
    with designer.expect_response('**/api/settings'):
        designer.click('[data-card="0"] [data-k="cutter"][data-v="1"]')
    designer.wait_for_selector('[data-card="0"] [data-k="cut"][data-v="each"]', timeout=5000)
    for route in held:
        with contextlib.suppress(Exception):
            route.abort()


def test_a_label_the_cutter_cuts_is_shown_as_long_as_it_prints(designer):
    # 20 mm at least, 160 lines at 203 dpi, with the cutter attached
    open_settings(designer)
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'TD-2350D')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'TD-2350D' && labelEditor.S.tape.startsWith('td23-')")
    back_to_the_editor(designer)
    type_label(designer, 'A')
    assert designer.eval_on_selector('#labelImg', 'img => img.naturalHeight') < 160
    open_settings(designer)
    with designer.expect_response('**/api/settings'):
        designer.click('[data-card="0"] [data-k="cutter"][data-v="1"]')
    back_to_the_editor(designer)
    designer.wait_for_function("() => document.querySelector('#labelImg').naturalHeight === 160")


def test_a_strip_cut_after_the_last_label_is_shown_as_its_first_label_prints(designer):
    # A label alone is lengthened to 20 mm, of two the first one is not
    open_settings(designer)
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'TD-2350D')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'TD-2350D' && labelEditor.S.tape.startsWith('td23-')")
    with designer.expect_response('**/api/settings'):
        designer.click('[data-card="0"] [data-k="cutter"][data-v="1"]')
    with designer.expect_response('**/api/settings'):
        designer.click('[data-card="0"] [data-k="cut"][data-v="last"]')
    back_to_the_editor(designer)
    type_label(designer, 'A')
    designer.wait_for_function("() => document.querySelector('#labelImg').naturalHeight === 160")
    designer.fill('#copies', '2')
    designer.dispatch_event('#copies', 'input')
    designer.wait_for_function("() => document.querySelector('#labelImg').naturalHeight < 160")


def test_only_a_brother_td_printer_whose_cutter_is_an_option_offers_it(designer):
    open_settings(designer)
    assert 'Cutter' not in designer.inner_text('[data-card="0"]')
    for model, offered in (('TD-2120N', False), ('TD-2350D', True)):
        with designer.expect_response('**/api/settings'):
            designer.select_option(MODEL, model)
        designer.wait_for_function(f"() => labelEditor.S.printers[0].model === '{model}'")
        card = designer.inner_text('[data-card="0"]')
        assert ('Not attached' in card) == offered and 'Torn off' in card


def test_a_dymo_labelmanager_offers_its_tapes(designer):
    open_settings(designer)
    with designer.expect_response('**/api/settings') as answer:
        designer.select_option(MODEL, 'DYMO/LabelManager-280')
    assert answer.value.ok
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'DYMO/LabelManager-280' && labelEditor.S.tape === 'd1-12-280'")
    sizes = '[data-card="0"] select[data-k="label_size"]'
    offered = designer.eval_on_selector_all(f'{sizes} option', 'os => os.map(o => o.value)')
    assert offered == ['', 'd1-12-280', 'd1-6-280', 'd1-9-280'] == [''] + tape.takes('DYMO/LabelManager-280')
    assert designer.eval_on_selector_all(f'{sizes} option', 'os => os.map(o => o.textContent)')[1:] == ['12 mm endless', '6 mm endless', '9 mm endless']
    card = designer.inner_text('[data-card="0"]')
    assert 'DYMO LabelManager 280' in card and 'Cut by hand' in card
    back_to_the_editor(designer)
    assert designer.text_content('#slot .model') == 'Demo DYMO LabelManager 280'
    type_label(designer, 'Fuse box')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    fields = sent(request.value)
    assert (fields['printer'], fields['model'], fields['label_size']) == ('simulation', 'DYMO/LabelManager-280', 'd1-12-280')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')


def test_a_model_listed_as_another_one_is_named_while_chosen(designer):
    base = designer.url.split('/labeldesigner')[0]
    for model, name, card in (('DYMO/LabelWriter-SE450', 'LabelWriter SE450', 'DYMO LabelWriter SE450'),
                              ('Zebra/ZPL-300', 'ZPL-300', 'Zebra ZPL')):
        assert designer.request.post(f'{base}/labeldesigner/api/settings', form={'printer': 'simulation', 'demo_model': model}).ok
        designer.reload()
        open_settings(designer)
        assert designer.input_value(MODEL) == model
        assert designer.eval_on_selector(f'{MODEL} option[value="{model}"]', 'o => o.textContent') == name
        assert f'{card}, Ready' in designer.inner_text('[data-card="0"]')


def test_a_twin_turbo_prints_on_the_roll_chosen(designer):
    choice = '[data-card="0"] button[data-k="side"]'
    open_settings(designer)
    # A printer of one roll offers none
    assert designer.query_selector(choice) is None
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'DYMO/LabelWriter-450-Twin-Turbo')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'DYMO/LabelWriter-450-Twin-Turbo'")
    designer.wait_for_selector(choice)
    assert designer.eval_on_selector_all(choice, 'bs => bs.map(b => b.textContent)') == ['Left roll', 'Right roll']
    # The left one until another is chosen
    assert designer.inner_text(f'{choice}.on') == 'Left roll'
    # The choice says it, no hint
    assert designer.locator('[data-card="0"] button[data-k="side"]').first.locator('xpath=../..').locator('small').count() == 0
    assert setting(designer, f'{choice}[data-v="right"]') == {
        'printer': 'simulation', 'model': 'DYMO/LabelWriter-450-Twin-Turbo', 'side': 'right'}
    assert designer.inner_text(f'{choice}.on') == 'Right roll'
    # Kept on the server, another visit shows it
    designer.reload()
    open_settings(designer)
    assert designer.inner_text(f'{choice}.on') == 'Right roll'
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'DYMO/LabelWriter-4XL')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'DYMO/LabelWriter-4XL'")
    assert designer.query_selector(choice) is None


@pytest.mark.parametrize('model, tapes, cut, lever', [
    ('PT-D610BT', ['pt6', 'pt9', 'pt12', 'pt18', 'pt24'], 'After each label', False),
    ('PT-E310BT', ['pt6', 'pt9', 'pt12', 'pt18'], 'Cut by hand', True)])
def test_the_demo_printer_offers_the_pt_d460bt_family_with_its_tapes(designer, model, tapes, cut, lever):
    open_settings(designer)
    with designer.expect_response('**/api/settings') as answer:
        designer.select_option(MODEL, model)
    assert answer.value.ok
    designer.wait_for_function(f"() => labelEditor.S.printers[0].model === '{model}' && labelEditor.S.tape === 'pt6'")
    offered = designer.eval_on_selector_all('[data-card="0"] select[data-k="label_size"] option', 'os => os.map(o => o.value)')
    assert offered == [''] + tapes
    card = designer.inner_text('[data-card="0"]')
    # Cut by its automatic cutter or by hand, the hint about the lever only where the printer has one
    assert f'Brother {model}' in card and cut in card and ('lever' in card) == lever
    assert ('Cut by hand' in card, 'After the last' in card) == (lever, False)
    assert 'This printer prints in one quality only.' in card
    back_to_the_editor(designer)
    assert designer.text_content('#slot .model') == f'Demo Brother {model}'


def test_the_demo_printer_offers_phomemo_models_with_their_labels(designer):
    open_settings(designer)
    phomemo = designer.eval_on_selector_all(f'{MODEL} optgroup[label="Phomemo"] option', 'os => os.map(o => o.textContent)')
    assert phomemo == ['D30', 'D35', 'M02', 'M02 Pro', 'M110', 'M120', 'M220', 'M421', 'Q30', 'T02']
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'Phomemo/D30')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'Phomemo/D30'")
    offered = designer.eval_on_selector_all('[data-card="0"] select[data-k="label_size"] option', 'os => os.map(o => o.value)')
    assert offered == [''] + tape.takes('Phomemo/D30')
    assert 'Phomemo D30' in designer.inner_text('[data-card="0"]')
    back_to_the_editor(designer)
    assert designer.text_content('#slot .model') == 'Demo Phomemo D30'
    type_label(designer, 'Spices')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    fields = sent(request.value)
    assert (fields['model'], fields['label_size']) == ('Phomemo/D30', designer.evaluate('() => labelEditor.S.tape'))
    assert fields['label_size'].startswith('phomemo-')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')


def test_a_model_the_server_refuses_is_taken_back(designer):
    open_settings(designer)
    designer.route('**/api/settings', lambda route: route.fulfill(status=400, json={'success': False, 'message': 'Not now'}))
    designer.select_option(MODEL, 'QL-1100')
    designer.wait_for_selector('#toast:has-text("Not now")')
    assert designer.input_value(MODEL) == 'QL-800'
    assert designer.evaluate('() => labelEditor.S.printers[0].model') == 'QL-800'


def test_a_zpl_printer_is_told_how_it_finds_its_labels(designer):
    choice = '[data-card="0"] button[data-k="sensing"]'
    open_settings(designer)
    # A QL printer finds them by itself
    assert designer.query_selector(choice) is None
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'Zebra/ZPL')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'Zebra/ZPL'")
    designer.wait_for_selector(choice)
    assert designer.eval_on_selector_all(choice, 'bs => bs.map(b => b.textContent)') == [
        'Labels with gaps', 'Black marks on the back', 'Continuous roll']
    # None is chosen while none is set, the printer goes on as last told
    assert designer.query_selector(f'{choice}.on') is None
    assert 'Choose what is on the roll.' in designer.inner_text('[data-card="0"]')
    assert setting(designer, f'{choice}[data-v="gap"]') == {'printer': 'simulation', 'model': 'Zebra/ZPL', 'sensing': 'gap'}
    assert designer.inner_text(f'{choice}.on') == 'Labels with gaps'
    assert 'How the printer finds where each label starts.' in designer.inner_text('[data-card="0"]')
    assert setting(designer, f'{choice}[data-v="mark"]') == {'printer': 'simulation', 'model': 'Zebra/ZPL', 'sensing': 'mark'}
    assert designer.inner_text(f'{choice}.on') == 'Black marks on the back'
    setting(designer, f'{choice}[data-v="endless"]')
    assert 'Each label is as long as the tape chosen above.' in designer.inner_text('[data-card="0"]')
    # Kept on the server, another visit shows it
    designer.reload()
    open_settings(designer)
    assert designer.inner_text(f'{choice}.on') == 'Continuous roll'


def test_the_roll_of_a_zpl_printer_is_named_as_set(designer):
    open_settings(designer)
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'Zebra/ZPL')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'Zebra/ZPL'")
    size = designer.evaluate("() => labelEditor.S.printers[0].tape.id")
    # Not named while not set
    assert designer.get_attribute('#printerChip', 'title').endswith(' mm')
    setting(designer, '[data-card="0"] button[data-k="sensing"][data-v="gap"]')
    designer.wait_for_function("() => document.querySelector('#printerChip').title.endsWith(' mm, labels with gaps')")
    setting(designer, '[data-card="0"] button[data-k="sensing"][data-v="endless"]')
    designer.wait_for_function("() => labelEditor.S.printers[0].tape.roll === 'Continuous roll'")
    back_to_the_editor(designer)
    # The label size stays, the roll is named
    assert designer.evaluate("() => labelEditor.S.printers[0].tape.id") == size
    assert designer.get_attribute('#printerChip', 'title').endswith(' mm, continuous roll')
    designer.click('#printerChip')
    shown = designer.inner_text('.pp [data-p="0"] small')
    assert shown.startswith('Zebra ZPL, Ready, prints nothing, ') and shown.endswith(' mm, continuous roll')
    designer.keyboard.press('Escape')
    open_settings(designer)
    setting(designer, '[data-card="0"] button[data-k="sensing"][data-v="mark"]')
    designer.wait_for_function("() => labelEditor.S.printers[0].tape.roll === 'Black marks on the back'")
    back_to_the_editor(designer)
    designer.click('#printerChip')
    assert designer.inner_text('.pp [data-p="0"] small').endswith(' mm, black marks on the back')


def test_a_tspl_printer_offers_4x6_labels_and_the_roll(designer):
    designer.set_viewport_size({'width': 1600, 'height': 924})
    open_settings(designer)
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'TSC/TSPL')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'TSC/TSPL'")
    assert 'TSC TSPL' in designer.inner_text('[data-card="0"]')
    sizes = '[data-card="0"] select[data-k="label_size"]'
    offered = designer.eval_on_selector_all(f'{sizes} option', 'os => os.map(o => o.value)')
    assert offered == [''] + tape.takes('TSC/TSPL') and 'tspl102x152' in offered
    # 4 x 6 in, among the die-cut labels
    assert designer.eval_on_selector(f'{sizes} option[value="tspl102x152"]', 'o => [o.parentNode.label, o.textContent]') == [
        'Die-cut', '102 x 152 mm']
    choice = '[data-card="0"] button[data-k="sensing"]'
    assert designer.eval_on_selector_all(choice, 'bs => bs.map(b => b.textContent)') == [
        'Labels with gaps', 'Black marks on the back', 'Continuous roll']
    # None is chosen while none is set
    assert designer.query_selector(f'{choice}.on') is None
    with designer.expect_response('**/api/settings'):
        designer.select_option(sizes, 'tspl102x152')
    assert setting(designer, f'{choice}[data-v="mark"]') == {'printer': 'simulation', 'model': 'TSC/TSPL', 'sensing': 'mark'}
    designer.wait_for_function("() => labelEditor.S.printers[0].tape.roll === 'Black marks on the back'")
    back_to_the_editor(designer)
    assert designer.text_content('#slot .model') == 'Demo TSC TSPL'
    type_label(designer, 'Parcel 7')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    fields = sent(request.value)
    assert (fields['printer'], fields['model'], fields['label_size']) == ('simulation', 'TSC/TSPL', 'tspl102x152')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')


def test_a_ql_800_is_told_when_to_switch_off_in_its_settings(designer):
    # The demo printer keeps it, a printer is told it as it is chosen
    open_settings(designer)
    switch_off = '[data-card="0"] select[data-k="switch_off"]'
    assert designer.eval_on_selector_all(f'{switch_off} option', 'os => os.map(o => o.textContent)') == [
        'As set on the printer', 'Never', 'After 10 min', 'After 20 min', 'After 30 min', 'After 40 min', 'After 50 min', 'After 60 min']
    assert designer.input_value(switch_off) == ''
    assert 'How long it stays on when not in use.' in designer.inner_text('[data-card="0"]')
    with designer.expect_response('**/api/settings') as answer:
        designer.select_option(switch_off, '30')
    assert answer.value.ok and answer.value.json()['settings']['switch_off'] == '30'
    designer.wait_for_selector('[data-card="0"] :text("Then only its button turns it on again.")')
    with designer.expect_response('**/api/settings'):
        designer.select_option(switch_off, 'never')
    designer.wait_for_selector('[data-card="0"] :text("It stays on until switched off.")')
    # A QL-810W has the same choices, but may ignore never
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'QL-810W')
    designer.wait_for_selector('[data-card="0"] :text("It may ignore Never")')
    assert 'It stays on until switched off.' not in designer.inner_text('[data-card="0"]')
    assert designer.eval_on_selector_all(f'{switch_off} option', 'os => os.map(o => o.textContent)') == [
        'As set on the printer', 'Never', 'After 10 min', 'After 20 min', 'After 30 min', 'After 40 min', 'After 50 min', 'After 60 min']
    assert designer.input_value(switch_off) == 'never'
    # Not on a model that is not told it
    with designer.expect_response('**/api/settings'):
        designer.select_option(MODEL, 'QL-1100')
    designer.wait_for_function("() => labelEditor.S.printers[0].model === 'QL-1100'")
    assert designer.locator(switch_off).count() == 0 and 'Switch off' not in designer.inner_text('[data-card="0"]')


@pytest.mark.parametrize('model, hint, never', [
    ('QL-810W', "Not while on Wi-Fi, sometimes not on USB either. It may ignore Never, even from Brother's software.",
     "It may ignore Never, even from Brother's software."),
    ('QL-820NWB', 'Not while on Wi-Fi, a network cable or Bluetooth, sometimes not on USB either.', 'It stays on until switched off.'),
    ('QL-800', None, 'It stays on until switched off.'), ('QL-700', None, 'It stays on until switched off.')])
def test_a_printer_that_may_stay_on_says_so_below_switch_off(designer, model, hint, never):
    open_settings(designer)
    if model != designer.input_value(MODEL):
        with designer.expect_response('**/api/settings'):
            designer.select_option(MODEL, model)
    switch_off = '[data-card="0"] select[data-k="switch_off"]'
    shown = f'{switch_off} + small'
    designer.wait_for_function('model => labelEditor.S.printers[0].model === model', arg=model)
    assert designer.inner_text(shown) == (hint or 'How long it stays on when not in use.')
    # Also with a time set
    with designer.expect_response('**/api/settings'):
        designer.select_option(switch_off, '10')
    designer.wait_for_function("() => labelEditor.S.printers[0].settings.switch_off === '10'")
    assert designer.inner_text(shown) == (hint or 'Then only its button turns it on again.')
    # Also with never
    with designer.expect_response('**/api/settings'):
        designer.select_option(switch_off, 'never')
    designer.wait_for_function("() => labelEditor.S.printers[0].settings.switch_off === 'never'")
    assert designer.inner_text(shown) == never
