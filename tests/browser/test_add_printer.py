"""Adding a printer the search does not find in the Settings of the label
designer: asked what it is first, then listed by its name and printed on,
and removed again. Where it may be is up to ADD_PRINTERS of the server."""
import json
import os
import re

import pytest

from app.labeldesigner import adding, printer_settings
from app.labeldesigner.drivers import usbip
from tests.browser.test_editor import sent, type_label
from tests.browser.test_settings import back_to_the_editor, designer, open_settings  # noqa: F401
from tests.printing.test_adding import no_usbip_here, print_port, silent  # noqa: F401
from tests.printing.test_other_printer import FakePrinter, printer_attributes
from tests.printing.test_usbip import FakeQL
from tests.printing.usbip_host import FakeHost, SharedDevice


@pytest.fixture
def shared():
    host = FakeHost(SharedDevice())
    host.ql = FakeQL(host.devices[0])
    yield host
    host.close()


def kept(app) -> dict:
    with open(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE), encoding='utf-8') as fh:
        return json.load(fh)


def test_a_shared_printer_is_added_printed_on_and_removed(designer, app, shared, monkeypatch):  # noqa: F811
    # Its address alone is asked over USB/IP first
    monkeypatch.setattr(usbip, 'PORT', shared.port)
    address = 'usbip://127.0.0.1'
    open_settings(designer)
    designer.wait_for_selector('#setAdd:not([hidden]) #addAddress')
    shown = designer.inner_text('#setAdd')
    assert adding.ALLOWS['local'] in shown and '://' not in shown and 'ADD_PRINTERS' not in shown
    assert designer.get_attribute('#addAddress', 'placeholder') == 'e.g. 192.168.1.50'
    designer.click('#addAddress')
    designer.keyboard.type('127.0.0.1')
    designer.keyboard.press('Enter')
    designer.wait_for_selector('.set-found')
    found = designer.inner_text('.set-found')
    assert 'Brother QL-1100' in found and 'in the printer' in found and address in found
    # Only asked, nothing kept yet
    assert not os.path.exists(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    assert designer.evaluate('() => document.activeElement.id') == 'addName'
    designer.keyboard.type('Garage')
    designer.click('#addSave')
    designer.wait_for_selector('#toast:has-text("Added Garage")')
    card = designer.locator('[data-card]', has_text='Garage')
    card.wait_for()
    assert card.locator('[data-remove]').count() == 1
    assert designer.locator('[data-card]', has_text='Simulator').locator('[data-remove]').count() == 0
    assert designer.input_value('#addAddress') == '' and designer.locator('.set-found').count() == 0
    assert kept(app)['added'] == [{'address': address, 'model': 'QL-1100', 'name': 'Garage'}]

    back_to_the_editor(designer)
    designer.click('#printerChip')
    designer.locator('.pp [data-p]', has_text='Garage').click()
    designer.wait_for_selector('#printerChip b:text-is("Garage")')
    designer.keyboard.press('Escape')
    designer.locator('#layer').wait_for(state='hidden')
    type_label(designer, 'Shed')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    assert (sent(request.value)['printer'], sent(request.value)['model']) == (address, 'QL-1100')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')
    # The job ends with "print with feed", status requests of the label
    # designer following the printer may come after it
    assert re.fullmatch(rb'.*\x1a(\x1biS)*', shared.ql.received, re.S)

    open_settings(designer)
    designer.locator('[data-card]', has_text='Garage').locator('[data-remove]').click()
    designer.wait_for_selector('#toast:has-text("Removed Garage")')
    designer.locator('[data-card]', has_text='Garage').wait_for(state='detached')
    assert kept(app)['added'] == []
    # Printed on the printer left
    assert designer.evaluate('() => labelEditor.S.printer.path') == 'simulation'


def test_a_printer_that_does_not_tell_what_it_is_is_added_as_the_one_chosen(designer, app, silent, no_usbip_here):  # noqa: F811
    open_settings(designer)
    designer.wait_for_selector('#setAdd:not([hidden]) #addAddress')
    designer.fill('#addAddress', '127.0.0.1')
    designer.click('#addAsk')
    designer.wait_for_selector('#addModel')
    shown = designer.inner_text('#setAdd')
    assert 'Which printer is it?' in shown and 'It does not say which printer it is.' in shown
    assert adding.NO_PRINTER not in shown and adding.ALLOWS['local'] not in shown and '/' not in shown
    assert designer.evaluate('() => document.activeElement.id') == 'addModel'
    # Grouped by maker, as for the demo printer
    groups = designer.eval_on_selector_all('#addModel optgroup', 'gs => gs.map(g => g.label)')
    assert groups == ['Epson', 'Niimbot', 'TSC', 'Zebra']
    # By their plain names, not one for each resolution
    offered = designer.eval_on_selector_all('#addModel optgroup option', 'os => os.map(o => o.value)')
    assert sorted(offered) == ['Epson/ESC-POS', 'Niimbot/K3_W', 'TSC/TSPL', 'Zebra/ZPL']
    assert designer.locator('#addModel optgroup[label="TSC"] option').all_inner_texts() == ['TSPL']

    # Added once one is chosen
    designer.click('#addSave')
    designer.wait_for_selector('#setAdd .set-bad')
    assert designer.inner_text('#setAdd .set-bad') == 'Choose the printer first.'
    designer.select_option('#addModel', 'TSC/TSPL')
    designer.wait_for_selector('#setAdd .set-bad', state='detached')
    assert designer.get_attribute('#addName', 'placeholder') == 'TSC TSPL'
    designer.fill('#addName', 'Shipping')
    designer.click('#addSave')
    designer.wait_for_selector('#toast:has-text("Added Shipping")')
    designer.locator('[data-card]', has_text='Shipping').wait_for()
    assert kept(app)['added'] == [{'address': 'tcp://127.0.0.1', 'model': 'TSC/TSPL', 'name': 'Shipping'}]
    assert designer.locator('#addModel').count() == 0 and designer.input_value('#addAddress') == ''
    # Nothing was sent to it
    assert silent.received == b''

    # Removed and put back by Undo, as the model chosen
    designer.locator('[data-card]', has_text='Shipping').locator('[data-remove]').click()
    designer.wait_for_selector('#toast:has-text("Removed Shipping")')
    designer.locator('[data-card]', has_text='Shipping').wait_for(state='detached')
    designer.click('#toast .tbtn:text-is("Undo")')
    designer.locator('[data-card]', has_text='Shipping').wait_for()
    assert kept(app)['added'] == [{'address': 'tcp://127.0.0.1', 'model': 'TSC/TSPL', 'name': 'Shipping'}]


def test_another_address_leaves_the_printers_to_choose_from(designer, silent, no_usbip_here):  # noqa: F811
    open_settings(designer)
    designer.wait_for_selector('#setAdd:not([hidden]) #addAddress')
    designer.fill('#addAddress', '127.0.0.1')
    designer.click('#addAsk')
    designer.wait_for_selector('#addModel')
    designer.fill('#addAddress', '127.0.0.2')
    designer.wait_for_selector('#addModel', state='detached')
    assert adding.ALLOWS['local'] in designer.inner_text('#setAdd')
    designer.fill('#addAddress', '127.0.0.1')
    designer.press('#addAddress', 'Enter')
    designer.wait_for_selector('#addModel')
    designer.click('#addCancel')
    designer.wait_for_selector('#addModel', state='detached')
    assert designer.input_value('#addAddress') == ''


def test_addresses_the_server_does_not_allow_are_refused_plainly(designer):  # noqa: F811
    open_settings(designer)
    designer.wait_for_selector('#setAdd:not([hidden]) #addAddress')
    designer.fill('#addAddress', 'usbip://8.8.8.8')
    designer.click('#addAsk')
    designer.wait_for_selector('#setAdd .set-bad')
    assert designer.inner_text('#setAdd .set-bad') == adding.ONLY_LOCAL
    assert designer.locator('#addSave').count() == 0
    # Typing again clears it
    designer.press('#addAddress', 'Backspace')
    designer.wait_for_selector('#setAdd .set-bad', state='detached')
    assert designer.evaluate('() => document.activeElement.id') == 'addAddress'


def test_added_printers_are_not_used_while_adding_is_off(designer, app, shared):  # noqa: F811
    with open(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE), 'w', encoding='utf-8') as fh:
        json.dump({'printers': {}, 'added': [{'address': shared.address(), 'model': 'QL-1100', 'name': 'Garage'}]}, fh)
    app.config['ADD_PRINTERS'] = 'off'
    try:
        open_settings(designer)
        designer.wait_for_selector('#setAdd:not([hidden]) .set-unused')
        assert adding.ALLOWS['off'] in designer.inner_text('#setAdd')
        assert 'Garage' in designer.inner_text('.set-unused') and 'not used' in designer.inner_text('.set-unused')
        assert designer.locator('#addAddress').count() == 0
        assert designer.locator('[data-card]', has_text='Garage').count() == 0
        designer.click('.set-unused [data-remove]')
        designer.wait_for_selector('#toast:has-text("Removed Garage")')
        designer.wait_for_selector('.set-unused', state='detached')
        assert kept(app)['added'] == []
        assert shared.connections == []
    finally:
        app.config['ADD_PRINTERS'] = 'local'


@pytest.fixture
def on_ipp():
    printer = FakePrinter()
    yield printer
    printer.close()


def test_a_printer_on_ipp_is_added_as_other_printer(designer, app, on_ipp):  # noqa: F811
    designer.set_viewport_size({'width': 1600, 'height': 924})
    open_settings(designer)
    designer.wait_for_selector('#setAdd:not([hidden]) #addAddress')
    designer.fill('#addAddress', on_ipp.address)
    designer.keyboard.press('Enter')
    designer.wait_for_selector('.set-found')
    assert designer.inner_text('.set-found b') == 'Other printer (Zebra ZD421)'
    assert on_ipp.address in designer.inner_text('.set-found')
    designer.keyboard.type('Shipping')
    designer.click('#addSave')
    designer.wait_for_selector('#toast:has-text("Added Shipping")')
    card = designer.locator('[data-card]', has_text='Shipping')
    card.wait_for()
    # Its roll as it tells it, the cutting as it is set up
    assert 'read from the printer' in card.inner_text()
    assert 'As set on the printer' in card.inner_text()
    assert 'Set on the printer itself.' not in card.inner_text()
    assert kept(app)['added'] == [{'address': on_ipp.address, 'model': 'Other/IPP-203', 'name': 'Shipping'}]

    back_to_the_editor(designer)
    designer.click('#printerChip')
    designer.locator('.pp [data-p]', has_text='Shipping').click()
    designer.wait_for_selector('#printerChip b:text-is("Shipping")')
    designer.keyboard.press('Escape')
    designer.locator('#layer').wait_for(state='hidden')
    type_label(designer, 'Parcel')
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    assert (sent(request.value)['printer'], sent(request.value)['label_size']) == (on_ipp.address, 'ipp203-102x152')
    designer.wait_for_selector('#toast:has-text("Printed 1 label")')
    assert len(on_ipp.jobs()) == 1


def test_an_other_printer_that_does_not_tell_its_roll(designer, app, on_ipp):  # noqa: F811
    on_ipp.printer = [printer_attributes(loaded=None)]
    with open(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE), 'w', encoding='utf-8') as fh:
        json.dump({'printers': {}, 'added': [{'address': on_ipp.address, 'model': 'Other/IPP-203', 'name': 'Shipping'}]}, fh)
    designer.set_viewport_size({'width': 1600, 'height': 924})
    designer.reload()
    open_settings(designer)
    card = designer.locator('[data-card]', has_text='Shipping')
    card.wait_for()
    assert 'This printer does not report its tape' in card.inner_text()
    assert 'read from the printer' not in card.inner_text()
