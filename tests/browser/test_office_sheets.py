"""Sheets of labels on an office printer in the label designer: one quiet
line under the label, the dialog "Label sheet", the question where a sheet
partly used goes on, the printer's card in the Settings. Nothing of it shows
with a label printer."""
import contextlib
import json
import os
import re
import time
from urllib.parse import parse_qs
from urllib.request import urlopen

import pytest

from app.labeldesigner import printer_settings
from tests.browser.helpers import DROPPED, PASTED, clear_printed, opened, png
from tests.browser.test_editor import type_label, wait_for_preview
from tests.browser.test_gallery import open_saved, save_new
from tests.browser.test_media import RECORD, fail_previews_of, pdf
from tests.browser.test_settings import designer, open_settings, printers_are, status_of  # noqa: F401

OFFICE = {'path': 'simulation', 'model': 'Other/Office', 'name': 'Office'}


def office(page, server, app, continue_at=None, **settings):
    """The page with an office printer of these settings kept on the server."""
    client = app.test_client()
    for name, value in settings.items():
        answer = client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'model': 'Other/Office', name: value})
        assert answer.status_code == 200, answer.get_json()
    if continue_at:
        path = os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE)
        with open(path, encoding='utf-8') as f:
            data = printer_settings.parsed(f.read())
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(printer_settings.continued(data, 'simulation', 'sheet-l7160', continue_at), f)
    printers_are(page, server, OFFICE)
    type_label(page, 'Anna')


def line(page) -> str:
    page.wait_for_selector('#sheetNote:not([hidden])')
    return ' '.join(page.inner_text('#sheetNote').split())


def sent(request) -> dict:
    return {k: v[-1] for k, v in parse_qs(request.post_data or '', keep_blank_values=True).items()}


def prints(page) -> list:
    """The print requests of the page, answered without printing: a job
    printed would keep where the sheet goes on for the next test."""
    asked = []

    def answer(route):
        asked.append(sent(route.request))
        route.fulfill(json={'success': True})
    page.route('**/api/print', answer)
    return asked


def printed(page):
    """Wait until the print of the page was answered."""
    page.wait_for_function("() => labelEditor.S.history.length && labelEditor.S.history[0].state === 'printed'")


def set_copies(page, n):
    page.fill('#copies', str(n))
    page.dispatch_event('#copies', 'input')
    wait_for_preview(page)


def until(page, condition):
    # Route handlers answer while the page waits
    for _ in range(250):
        if condition():
            return
        page.wait_for_timeout(20)
    raise AssertionError('not reached')


def held_status(page, server=None) -> list:
    """The status requests of the page from now on, held: each with the
    status of the office printer as it was asked for, given server."""
    held = []
    page.route('**/api/printer_status*', lambda route: held.append((route, status_of(server, OFFICE) if server else None)))
    return held


def given_up(held):
    """Status requests held to the end, so that none is left open."""
    for route, _ in held:
        with contextlib.suppress(Exception):
            route.abort()


def going_on(page):
    return page.evaluate('() => labelEditor.S.printer.settings.continue_at')


def poll(page):
    """Ask for the printers as every 20 s in a tab that is shown."""
    page.evaluate('() => { Object.defineProperty(document, "hidden", { value: false, configurable: true }); labelEditor.poll(); }')


def hidden(page):
    """The tab in the background: no poll asks for the printers meanwhile."""
    page.evaluate('() => { Object.defineProperty(document, "hidden", { value: true, configurable: true }); }')


def printed_before(server, app):
    """A label printed on the demo printer as an office printer, listed in the printed labels."""
    clear_printed(server)
    client = app.test_client()
    job = client.post('/labeldesigner/api/print', data={'printer': 'simulation', 'model': 'Other/Office', 'label_size': 'sheet-l7160',
                                                        'text': json.dumps([{'text': 'Jar', 'size': '40'}])}).get_json()['job']
    for _ in range(200):
        if client.get(f'/labeldesigner/api/queue/{job}').get_json()['state'] == 'printed':
            break
        time.sleep(0.05)


def test_a_label_printer_shows_nothing_of_sheets(designer):  # noqa: F811
    type_label(designer, 'Anna')
    assert designer.is_hidden('#sheetNote') and designer.locator('.sheet.office').count() == 0
    open_settings(designer)
    card = designer.inner_text('#setPrinters')
    assert 'Tape' in card and 'Sheets' not in card and 'Plain paper' not in card


def test_one_label_of_the_sheet_and_a_quiet_line(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    assert designer.eval_on_selector('#labelImg', 'img => [img.naturalWidth, img.naturalHeight]') == [750, 450]
    assert designer.eval_on_selector('#paper', 'p => p.style.borderRadius') != ''
    assert line(designer) == 'Avery L7160: label 1 of 21 Change'
    assert designer.locator('#sheetNote .sheet i').count() == 21 and designer.locator('#sheetNote .sheet i.on').count() == 1
    assert designer.is_hidden('#tapeNote') and designer.locator('#pagecuts rect').count() == 0
    set_copies(designer, 3)
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('labels 1 to 3 of 21')")
    set_copies(designer, 25)
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('Avery L7160: 2 sheets')")


def test_a_printer_without_its_sheets_asks_for_them(designer, server, app):  # noqa: F811
    office(designer, server, app)
    assert line(designer) == 'Which label sheets are in the printer? Choose'
    assert 'warn' in designer.get_attribute('#sheetNote', 'class')
    designer.click('#sheetNote [data-sheet]')
    designer.wait_for_selector('.sheet-dialog')
    assert designer.eval_on_selector('#shSel', 's => s.value') == ''
    assert designer.eval_on_selector_all('#shSel optgroup', 'gs => gs.map(g => g.label)') == ['A4', 'US Letter']
    assert designer.eval_on_selector('#shSel option', 'o => o.textContent') == 'Choose the number on the pack'
    designer.select_option('#shSel', 'sheet-5160')
    designer.wait_for_selector('.sheet-dialog .sh-start')
    designer.click('.sheet-dialog [data-shut] >> nth=-1')
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('Avery 5160: label 1 of 30')")


def test_the_dialog_chooses_where_this_print_starts(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    designer.click('#sheetNote .pill')
    designer.wait_for_selector('.sheet-dialog')
    assert 'Tap the first free label. For this print only.' in designer.inner_text('.sheet-dialog')
    with designer.expect_request(lambda r: r.url.endswith('/api/preview')) as request:
        designer.click('.sheet-dialog [data-at="6"]')
    assert sent(request.value)['sheet_start'] == '6'
    assert designer.input_value('#sheetAt') == '6'
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('label 6 of 21')")
    assert designer.locator('#sheetNote .sheet i.used').count() == 5
    # Printed from there without a question
    designer.click('.sheet-dialog [data-shut] >> nth=-1')
    asked = prints(designer)
    designer.click('#print')
    printed(designer)
    assert [ask['sheet_start'] for ask in asked] == ['6']
    assert designer.locator('#sheetLayer:not([hidden])').count() == 0


def test_the_dialog_keeps_the_label_behind_it_as_it_is(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    designer.set_input_files('#imageFile', files=[{'name': 'photo.png', 'mimeType': 'image/png', 'buffer': png()}])
    designer.wait_for_function("() => labelEditor.S.edit.design.print_type === 'image'")
    wait_for_preview(designer)
    designer.click('#picks .pk[data-part="image"]')
    designer.click('#sheetNote .pill')
    designer.wait_for_selector('.sheet-dialog')
    designer.evaluate('() => document.activeElement.blur()')
    assert designer.evaluate('() => labelEditor.editorUI.pick.part') == 'image'
    # Backspace takes nothing away, a picture pasted does not go on the label
    designer.keyboard.press('Backspace')
    designer.evaluate(PASTED)
    designer.wait_for_timeout(200)
    assert designer.evaluate('() => [labelEditor.S.edit.design.print_type, labelEditor.S.edit.design.image.name]') == ['image', 'photo.png']
    # A file dropped on it is neither taken nor opened by the browser
    assert designer.evaluate(DROPPED) == [True, True]
    assert designer.evaluate('() => labelEditor.S.edit.design.image.name') == 'photo.png'
    # Esc closes the dialog only, the image stays picked
    designer.keyboard.press('Escape')
    designer.wait_for_selector('#sheetLayer', state='hidden')
    assert designer.evaluate('() => labelEditor.editorUI.pick.part') == 'image'


def told_per_copy(page, count):
    """A preview went out telling the server this many labels each copy prints."""
    page.wait_for_function("n => sentForms.some(f => f.path === '/preview' && f.fields.labels_per_copy === String(n))", arg=count)


def test_a_pdf_counted_tells_the_labels_of_each_copy(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    designer.evaluate(RECORD)
    designer.set_input_files('#imageFile', files=[
        {'name': 'photo.png', 'mimeType': 'image/png', 'buffer': png()},
        {'name': 'doc.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100))}])
    told_per_copy(designer, 2)


def test_a_pdf_whose_count_failed_is_told_as_one_page(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    designer.evaluate(RECORD)
    done = fail_previews_of(designer, 'x.pdf')
    designer.set_input_files('#imageFile', files=[
        {'name': 'a.png', 'mimeType': 'image/png', 'buffer': png(200, 100)},
        {'name': 'b.png', 'mimeType': 'image/png', 'buffer': png(100, 100)},
        {'name': 'x.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100))}])
    told_per_copy(designer, 3)
    done()


def test_plain_paper_is_kept_for_the_printer(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    designer.click('#sheetNote .pill')
    designer.click('.sheet-dialog [data-paper="1"]')
    designer.wait_for_selector('.sheet-dialog [data-paper="1"].on')
    assert 'Thin lines show where to cut.' in designer.inner_text('.sheet-dialog')
    assert app.test_client().get('/labeldesigner/api/settings?printer=simulation').get_json()['cut_lines'] == '1'
    designer.click('.sheet-dialog [data-shut] >> nth=-1')
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('L7160 on plain paper: label 1 of 21')")


def test_labels_at_the_paper_edge_are_pointed_out(designer, server, app):  # noqa: F811
    client = app.test_client()
    assert client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'model': 'Other/Office', 'label_size': 'sheet-3474'}).status_code == 200
    printers_are(designer, server, {**OFFICE, 'blank_edge': 4})
    designer.click('#sheetNote .pill')
    designer.wait_for_selector('.sheet-dialog')
    assert 'Labels at the paper edge may print cut off.' in designer.inner_text('.sheet-dialog')
    assert ' mm ' not in designer.inner_text('.sheet-dialog .set-warn')


def test_fill_the_sheet(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    set_copies(designer, 3)
    designer.click('#sheetNote .pill')
    designer.click('.sheet-dialog [data-fill]')
    assert designer.input_value('#copies') == '21'
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('labels 1 to 21 of 21')")


def test_a_sheet_partly_used_asks_where_to_go_on(designer, server, app):  # noqa: F811
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    assert line(designer) == 'Avery L7160: label 7 of 21 Change'
    designer.click('#print')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]')
    assert designer.inner_text('.sheet-dialog .btn.primary') == 'Continue at label 7'
    assert designer.inner_text('.sheet-dialog [data-go="1"]') == 'New sheet'
    designer.click('.sheet-dialog [data-at="3"]')
    assert designer.inner_text('.sheet-dialog .btn.primary') == 'Start at label 3'
    asked = prints(designer)
    designer.click('.sheet-dialog .btn.primary')
    printed(designer)
    assert [ask['sheet_start'] for ask in asked] == ['3']


def test_a_new_sheet_and_closing_the_question(designer, server, app):  # noqa: F811
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    asked = prints(designer)
    designer.click('#print')
    designer.wait_for_selector('.sheet-dialog')
    designer.keyboard.press('Escape')
    designer.wait_for_selector('#sheetLayer', state='hidden')
    assert asked == [] and designer.evaluate('() => labelEditor.S.history.length') == 0
    designer.click('#print')
    designer.click('.sheet-dialog [data-go="1"]')
    printed(designer)
    assert [ask['sheet_start'] for ask in asked] == ['1']


def test_going_on_leaves_the_label_to_the_server(designer, server, app):  # noqa: F811
    # Worked out once the jobs queued before it printed
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    asked = prints(designer)
    designer.click('#print')
    designer.click('.sheet-dialog .btn.primary')
    printed(designer)
    assert [ask['sheet_start'] for ask in asked] == ['next']


def test_two_prints_in_a_row_go_on_on_the_sheet(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    set_copies(designer, 3)
    designer.click('#print')
    printed(designer)
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('labels 4 to 6 of 21')")
    asked = prints(designer)
    designer.click('#print')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]')
    assert designer.inner_text('.sheet-dialog .btn.primary') == 'Continue at label 4'
    designer.click('.sheet-dialog .btn.primary')
    designer.wait_for_function("() => labelEditor.S.history.length === 2 && labelEditor.S.history[0].state === 'printed'")
    assert [ask['sheet_start'] for ask in asked] == ['next']


def test_the_next_print_asks_where_to_go_on_without_waiting_for_the_status(designer, server, app):  # noqa: F811
    # The answer of the job tells it, e.g. while a look for printers takes
    # long or after one was given up
    office(designer, server, app, label_size='sheet-l7160')
    set_copies(designer, 3)
    designer.evaluate('() => { labelEditor.waits.list = 500; }')
    held = held_status(designer)
    designer.click('#print')
    printed(designer)
    designer.click('#print')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]', timeout=5000)
    assert designer.inner_text('.sheet-dialog .btn.primary') == 'Continue at label 4'
    designer.keyboard.press('Escape')
    given_up(held)


def test_a_status_asked_before_a_print_keeps_where_the_sheet_goes_on(designer, server, app):  # noqa: F811
    # e.g. the poll every 20 s, answered once the job was taken: shown with
    # where its answer said the sheet goes on
    office(designer, server, app, label_size='sheet-l7160')
    set_copies(designer, 3)
    held = held_status(designer, server)
    poll(designer)
    until(designer, lambda: held)
    designer.click('#print')
    printed(designer)
    assert going_on(designer) == {'sheet-l7160': 4}
    designer.evaluate('() => { window.listedBefore = labelEditor.S.printers; }')
    held[0][0].fulfill(json=held[0][1])
    designer.wait_for_function('() => labelEditor.S.printers !== window.listedBefore')
    assert going_on(designer) == {'sheet-l7160': 4}
    given_up(held)


def test_the_status_read_after_a_print_on_a_sheet_waits_for_the_one_running(designer, server, app):  # noqa: F811
    # One status request at a time
    office(designer, server, app, label_size='sheet-l7160')
    prints(designer)
    held = held_status(designer)
    poll(designer)
    until(designer, lambda: held)
    designer.click('#print')
    printed(designer)
    designer.wait_for_timeout(500)
    assert len(held) == 1
    held[0][0].fallback()
    until(designer, lambda: len(held) > 1)
    given_up(held[1:])


def test_prints_started_before_the_answer_of_the_last_one_ask_one_after_the_other(designer, server, app):  # noqa: F811
    # e.g. Print pressed three times in a row: each where the one before ends
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    set_copies(designer, 3)
    held = []
    designer.route('**/api/print', lambda route: route.continue_() if held else held.append(route))
    designer.click('#print')
    designer.click('.sheet-dialog .btn.primary')
    until(designer, lambda: held)
    designer.click('#print')
    designer.click('#print')
    designer.wait_for_timeout(300)
    assert designer.locator('#sheetLayer:not([hidden])').count() == 0
    held[0].continue_()
    for at in (10, 13):
        designer.wait_for_function(f"""() => {{ const b = document.querySelector('#sheetLayer:not([hidden]) .btn.primary');
            return !!b && b.innerText === 'Continue at label {at}'; }}""", timeout=5000)
        designer.click('.sheet-dialog .btn.primary')
    designer.wait_for_function("() => labelEditor.S.history.length === 3 && labelEditor.S.history.every(h => h.state === 'printed')")


def test_a_question_left_open_holds_the_prints_after_it_in_their_order(designer, server, app):  # noqa: F811
    # However long it is open: they wait for its answer only once it is sent
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    set_copies(designer, 3)
    designer.evaluate('() => { labelEditor.waits.follow = 1500; }')
    order, held = [], []

    def answer(route):
        order.append(sent(route.request)['sheet_start'])
        if held:
            route.continue_()
        else:
            held.append(route)
    designer.route('**/api/print', answer)
    designer.click('#print')
    designer.click('.sheet-dialog .btn.primary')
    until(designer, lambda: held)
    designer.click('#print')
    designer.click('#print')
    designer.wait_for_timeout(300)
    held[0].continue_()
    for at in (10, 13):
        designer.wait_for_function(f"""() => {{ const b = document.querySelector('#sheetLayer:not([hidden]) .btn.primary');
            return !!b && b.innerText === 'Continue at label {at}'; }}""", timeout=5000)
        designer.wait_for_timeout(2500)
        designer.click('.sheet-dialog .btn.primary')
    designer.wait_for_function("() => labelEditor.S.history.length === 3 && labelEditor.S.history.every(h => h.state === 'printed')")
    assert order == ['next', 'next', 'next']
    assert app.test_client().get('/labeldesigner/api/settings?printer=simulation&model=Other/Office').get_json()['continue_at'] == {'sheet-l7160': 16}


def test_the_page_behind_the_question_takes_no_focus(designer, server, app):  # noqa: F811
    # e.g. the "Label sheet" button: its dialog would take the place of the question
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    designer.evaluate('() => { labelEditor.waits.follow = 60000; }')
    designer.click('#print')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]')
    for _ in range(30):
        designer.keyboard.press('Tab')
        assert designer.evaluate("() => document.activeElement === document.body || !!document.activeElement.closest('#sheetLayer')")
    designer.keyboard.press('Escape')
    designer.click('#print')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]', timeout=3000)
    designer.keyboard.press('Escape')


def test_questions_of_prints_on_two_printers_are_asked_one_after_the_other(designer, server, app, monkeypatch):  # noqa: F811
    # e.g. of a print on another printer that waited meanwhile: asked once
    # the one shown is answered, both printed as answered
    other = {'path': 'ipp://192.0.2.10/ipp/print', 'model': 'Other/Office', 'name': 'Office 2'}
    monkeypatch.setattr('app.labeldesigner.routes.found_devices', lambda: {other['path']})
    assert app.test_client().post('/labeldesigner/api/settings', data={'printer': other['path'], 'model': 'Other/Office',
                                                                       'label_size': 'sheet-l7160'}).status_code == 200
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    printers_are(designer, server, OFFICE, other)
    designer.evaluate('() => { labelEditor.waits.follow = 60000; }')
    asked, held = [], []

    def answer(route):
        if held:
            asked.append(sent(route.request))
            route.fulfill(json={'success': True})
        else:
            held.append(route)
    designer.route('**/api/print', answer)

    def choose(row):
        designer.click('#printerChip')
        designer.click(f'.pp [data-p="{row}"]')
        designer.keyboard.press('Escape')

    def question(text):
        designer.wait_for_function(f"""() => {{ const b = document.querySelector('#sheetLayer:not([hidden]) .btn.primary');
            return !!b && b.innerText === '{text}'; }}""", timeout=5000)
    # One printing on the other printer, one waiting for its answer
    choose(1)
    designer.click('#print')
    until(designer, lambda: held)
    designer.click('#print')
    choose(0)
    designer.click('#print')
    question('Continue at label 7')
    held[0].fulfill(json={'success': True, 'continue_at': {'sheet-l7160': 4}})
    designer.wait_for_timeout(500)
    question('Continue at label 7')
    designer.click('.sheet-dialog [data-at="9"]')
    designer.click('.sheet-dialog .btn.primary')
    question('Continue at label 4')
    designer.click('.sheet-dialog [data-at="5"]')
    designer.click('.sheet-dialog .btn.primary')
    until(designer, lambda: len(asked) == 2)
    assert [(one['printer'], one['sheet_start']) for one in asked] == [('simulation', '9'), (other['path'], '5')]


def test_a_print_without_a_printer_goes_out(designer):  # noqa: F811
    # e.g. where the first status did not come: the server tells why it is not printed
    asked = prints(designer)
    type_label(designer, 'Anna')
    designer.evaluate('() => { labelEditor.S.printer = null; }')
    designer.click('#print')
    until(designer, lambda: asked)


@pytest.mark.parametrize('answer', ['refused', 'unreachable', 'none'])
def test_a_print_waits_for_the_answer_of_the_last_one_no_longer_than_it_comes(designer, server, app, answer):  # noqa: F811
    # Refused or not reached, it asks as it would have; without an answer
    # for a while it takes a new sheet, not a label the last one may take
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    designer.evaluate(f'() => {{ labelEditor.waits.follow = {500 if answer == "none" else 60000}; }}')
    held = []
    designer.route('**/api/print', lambda route: held.append(route))
    designer.click('#print')
    designer.click('.sheet-dialog .btn.primary')
    until(designer, lambda: held)
    designer.click('#print')
    if answer == 'none':
        designer.wait_for_timeout(1000)
        assert designer.locator('#sheetLayer:not([hidden])').count() == 0
        held[0].abort()
        until(designer, lambda: len(held) > 1)
        assert sent(held[1].request)['sheet_start'] == '1'
        held[1].fulfill(json={'success': True})
        return
    if answer == 'refused':
        held[0].fulfill(status=400, json={'success': False, 'message': 'The printer could not print the label'})
    else:
        held[0].abort()
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]', timeout=3000)
    assert designer.inner_text('.sheet-dialog .btn.primary') == 'Continue at label 7'
    designer.keyboard.press('Escape')


def test_a_print_waits_for_the_answer_of_the_last_one_from_when_that_was_sent(designer, server, app):  # noqa: F811
    # Not while it waited behind a print before it on the printer, e.g. three
    # in a row, the first answered late
    office(designer, server, app, label_size='sheet-l7160')
    designer.evaluate('() => { labelEditor.waits.follow = 1500; }')
    status = held_status(designer)
    held = []
    designer.route('**/api/print', lambda route: held.append(route))
    designer.click('#print')
    until(designer, lambda: held)
    designer.click('#print')
    designer.click('#print')
    # The second takes a new sheet without the answer of the first, sent after it
    designer.wait_for_function('() => labelEditor.S.history.length === 2', timeout=5000)
    designer.wait_for_timeout(2500)
    assert designer.evaluate('() => labelEditor.S.history.length') == 2
    held[0].fulfill(json={'success': True})
    until(designer, lambda: len(held) > 1)
    assert sent(held[1].request)['sheet_start'] == '1'
    held[1].fulfill(json={'success': True, 'continue_at': {'sheet-l7160': 4}})
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]', timeout=3000)
    assert designer.inner_text('.sheet-dialog .btn.primary') == 'Continue at label 4'
    designer.keyboard.press('Escape')
    given_up(status)


def test_prints_on_sheets_of_one_label_wait_for_no_answer(designer, server, app):  # noqa: F811
    # Each takes a new sheet, e.g. two in a row, the first answered late
    office(designer, server, app, label_size='sheet-a4')
    designer.evaluate('() => { labelEditor.waits.follow = 60000; }')
    held = []
    designer.route('**/api/print', lambda route: held.append(route))
    designer.click('#print')
    until(designer, lambda: held)
    designer.click('#print')
    designer.wait_for_function('() => labelEditor.S.history.length === 2', timeout=3000)
    held[0].fulfill(json={'success': True})
    until(designer, lambda: len(held) > 1)
    held[1].continue_()
    designer.wait_for_function("() => labelEditor.S.history.every(h => h.state === 'printed')")


def test_a_print_whose_question_was_closed_holds_the_next_one_no_longer(designer, server, app):  # noqa: F811
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    designer.evaluate('() => { labelEditor.waits.follow = 60000; }')
    designer.click('#print')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]')
    designer.keyboard.press('Escape')
    designer.wait_for_selector('#sheetLayer', state='hidden')
    designer.click('#print')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]', timeout=3000)
    designer.keyboard.press('Escape')


def test_a_failing_hook_of_sheets_leaves_the_job_as_the_server_took_it(browser, server, app):
    # Told as an error: the job is not failed, which would print it again
    kept = os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE)
    with contextlib.suppress(FileNotFoundError):
        os.remove(kept)
    context = browser.new_context(viewport={'width': 1326, 'height': 924}, locale='en-US')
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto(server + '/labeldesigner/')
        page.wait_for_selector('#field .ln')
        office(page, server, app, label_size='sheet-l7160')
        page.route('**/api/print', lambda route: route.fulfill(json={'success': True, 'continue_at': {'sheet-l7160': 4}}))
        # Where the sheet goes on cannot be kept on it
        page.evaluate('() => Object.freeze(labelEditor.S.printer)')
        page.click('#print')
        page.wait_for_function("() => labelEditor.S.history.length && labelEditor.S.history[0].state !== 'printing'")
        assert page.evaluate('() => labelEditor.S.history[0].state') == 'printed'
        assert errors
    finally:
        context.close()
        with contextlib.suppress(FileNotFoundError):
            os.remove(kept)


@pytest.mark.parametrize('again', [False, True])
def test_a_print_that_failed_before_it_was_sent_holds_the_next_one_no_longer(browser, server, app, again):
    # e.g. an error of the page, told as one; also a label printed again
    kept = os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE)
    with contextlib.suppress(FileNotFoundError):
        os.remove(kept)
    if again:
        printed_before(server, app)
    context = browser.new_context(viewport={'width': 1326, 'height': 924}, locale='en-US')
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto(server + '/labeldesigner/')
        page.wait_for_selector('#field .ln')
        office(page, server, app, continue_at=7, label_size='sheet-l7160')
        asked = []
        page.route('**/api/history/*/print' if again else '**/api/print', lambda route: (asked.append(route), route.fulfill(json={'success': True})))
        button = '#setHist .set-hrow >> nth=0 >> [data-again]' if again else '#print'
        if again:
            open_settings(page, 'printed')
        page.evaluate("""async () => {
            const { QUEUE } = await import('/static/designer/core.js'), follow = QUEUE.follow;
            QUEUE.follow = () => { QUEUE.follow = follow; throw new Error('Not followed'); };
        }""")
        page.click(button)
        page.click('.sheet-dialog .btn.primary')
        until(page, lambda: errors)
        page.click(button)
        page.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]', timeout=3000)
        page.click('.sheet-dialog .btn.primary')
        until(page, lambda: asked)
    finally:
        context.close()
        with contextlib.suppress(FileNotFoundError):
            os.remove(kept)


def test_the_editor_reads_the_status_once_after_a_print_on_a_sheet(designer, server, app):  # noqa: F811
    # The line under the label follows where the sheet goes on as it tells
    office(designer, server, app, label_size='sheet-l7160')
    set_copies(designer, 3)
    prints(designer)
    told = status_of(server, OFFICE)
    told['settings']['continue_at'] = {'sheet-l7160': 2}
    reads = []
    designer.route('**/api/printer_status', lambda route: (reads.append(route.request.url), route.fulfill(json=told)))
    hidden(designer)
    designer.click('#print')
    printed(designer)
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('labels 2 to 4 of 21')")
    designer.wait_for_timeout(300)
    assert len(reads) == 1


def test_a_print_tried_again_goes_on_on_the_sheet(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    asked = []

    def answer(route):
        asked.append(sent(route.request))
        route.fulfill(json={'success': True} if len(asked) > 1 else {'success': False, 'message': 'The printer could not print the label'})
    designer.route('**/api/print', answer)
    designer.click('#print')
    designer.wait_for_selector('#retry')
    designer.click('#retry')
    designer.wait_for_function("() => labelEditor.S.history.length === 2 && labelEditor.S.history[0].state === 'printed'")
    # Where the labels the printer took before it failed end, without a question
    assert [ask['sheet_start'] for ask in asked] == ['1', 'next']


def test_no_question_without_a_sheet_partly_used(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    asked = prints(designer)
    designer.click('#print')
    printed(designer)
    assert [ask['sheet_start'] for ask in asked] == ['1']
    assert designer.locator('#sheetLayer:not([hidden])').count() == 0


def test_a_whole_sheet_of_copies_is_offered(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l4731rev')
    set_copies(designer, 189)
    assert designer.input_value('#copies') == '189'
    designer.wait_for_function("() => document.querySelector('#sheetNote').innerText.includes('labels 1 to 189 of 189')")


def test_a_label_printed_again_asks_where_to_go_on(designer, server, app):  # noqa: F811
    printed_before(server, app)
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    open_settings(designer, 'printed')
    designer.route('**/api/history/*/print', lambda route: route.fulfill(json={'success': True}))
    designer.click('#setHist .set-hrow >> nth=0 >> [data-again]')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]')
    assert designer.inner_text('.sheet-dialog .btn.primary') == 'Continue at label 7'
    with designer.expect_request('**/api/history/*/print') as request:
        designer.click('.sheet-dialog .btn.primary')
    assert sent(request.value)['sheet_start'] == 'next'


def test_a_label_printed_again_reads_the_status_once_it_ended(designer, server, app):  # noqa: F811
    # As one printed in the editor: where the sheet goes on as the server keeps it
    printed_before(server, app)
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    open_settings(designer, 'printed')
    designer.route('**/api/history/*/print', lambda route: route.fulfill(json={'success': True}))
    reads = []
    designer.route('**/api/printer_status', lambda route: (reads.append(route.request.url), route.fallback()))
    hidden(designer)
    designer.click('#setHist .set-hrow >> nth=0 >> [data-again]')
    designer.click('.sheet-dialog .btn.primary')
    until(designer, lambda: reads)


def test_keys_wait_while_it_asks_where_to_go_on(designer, server, app):  # noqa: F811
    office(designer, server, app, continue_at=7, label_size='sheet-l7160')
    asked = prints(designer)
    designer.keyboard.press('Control+Enter')
    designer.wait_for_selector('.sheet-dialog[aria-label="Where to continue?"]')
    designer.click('.sheet-dialog [data-at="3"]')
    # Neither printed again nor undone behind the question
    designer.keyboard.press('Control+Enter')
    designer.keyboard.press('Control+z')
    assert designer.inner_text('.sheet-dialog .btn.primary') == 'Start at label 3'
    assert designer.evaluate("() => labelEditor.S.edit.design.text.map(l => l.text).join('|')") == 'Anna'
    designer.click('.sheet-dialog .btn.primary')
    printed(designer)
    assert [ask['sheet_start'] for ask in asked] == ['3']


def test_a_picture_printed_again_fills_a_whole_sheet(designer, server, app):  # noqa: F811
    clear_printed(server)
    with urlopen(server + '/labeldesigner/api/homebox', png(200, 100)) as r:
        assert json.load(r)['success']
    office(designer, server, app, label_size='sheet-l4731rev')
    designer.click('#tabs [data-tab="templates"]')
    designer.click('.tpl-nav [data-cat="printed"]')
    designer.click('.tpl-grid .thumb >> nth=0')
    designer.wait_for_selector('#tplCopies')
    designer.fill('#tplCopies', '188')
    for _ in range(2):
        designer.click('.tpl-print [data-cp="1"]')
        assert designer.input_value('#tplCopies') == '189'
    designer.route('**/api/history/*/print', lambda route: route.fulfill(json={'success': True}))
    with designer.expect_request('**/api/history/*/print') as request:
        designer.click('#tplPrint')
    assert sent(request.value)['print_count'] == '189'


def test_templates_tell_the_sheet_and_open_its_dialog(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    save_new(designer, 'Badge', 'Ben')
    open_saved(designer, 'Badge')
    designer.wait_for_selector('#tplSheet:not([hidden])')
    assert ' '.join(designer.inner_text('#tplSheet').split()) == 'Avery L7160: label 1 of 21 Change'
    # Above the Templates, which stay open
    designer.click('#tplSheet .pill')
    designer.wait_for_selector('.sheet-dialog')
    designer.click('.sheet-dialog [data-fill]')
    assert designer.input_value('#tplCopies') == '21'
    assert designer.is_visible('#tplDetail')


def test_the_card_of_an_office_printer_on_a_sheet_of_one_label_has_no_position(designer, server, app):  # noqa: F811
    # It cannot be calibrated there, as the server tells
    office(designer, server, app, label_size='sheet-a4')
    printers_are(designer, server, {**OFFICE, 'calibration_kind': ''})
    open_settings(designer)
    card = designer.inner_text('#setPrinters')
    assert 'Sheets' in card and 'Position' not in card and 'If labels print off their place.' not in card


@pytest.mark.parametrize('before, after, offered', [('sheet-l7160', 'sheet-a4', 0), ('sheet-a4', 'sheet-l7160', 1)])
def test_another_sheet_tells_at_once_whether_it_can_be_calibrated(designer, server, app, before, after, offered):  # noqa: F811
    # Without waiting for the status, e.g. behind a look for printers
    office(designer, server, app, label_size=before)
    open_settings(designer)
    assert designer.locator('#setPrinters [data-cal-open]').count() == 1 - offered
    held = held_status(designer)
    with designer.expect_response('**/api/settings'):
        designer.select_option('#setPrinters select[data-k="label_size"]', after)
    designer.wait_for_function(f'() => document.querySelectorAll("#setPrinters [data-cal-open]").length === {offered}', timeout=5000)
    given_up(held)


def test_an_office_printer_that_does_not_answer_offers_no_calibration(designer, server, app):  # noqa: F811
    # Kept from before, it does not tell whether its sheet can be calibrated
    office(designer, server, app, label_size='sheet-a4')
    designer.route('**/api/printer_status*', lambda route: route.fulfill(json={'printers': []}))
    designer.reload()
    designer.wait_for_selector('#field .ln')
    opened(designer)
    assert designer.evaluate('() => labelEditor.S.printer.missing') and designer.locator('.pp [data-cal-open]').count() == 0


def test_the_card_of_an_office_printer(designer, server, app):  # noqa: F811
    office(designer, server, app, label_size='sheet-l7160')
    open_settings(designer)
    card = designer.inner_text('#setPrinters')
    for shown in ('Sheets', 'The number is on the pack.', 'Paper', 'Label sheets', 'Plain paper', 'Plain paper gets thin lines to cut along.',
                  'Position', 'Calibrate printer', 'If labels print off their place.'):
        assert shown in card
    for left_out in ('Tape', 'Cutting', 'Leaves first', 'Quality', 'Print a test label'):
        assert left_out not in card
    assert designer.eval_on_selector('#setPrinters select[data-k="label_size"]', 's => s.value') == 'sheet-l7160'
    designer.click('#setPrinters [data-k="cut_lines"][data-v="1"]')
    designer.wait_for_selector('#setPrinters [data-k="cut_lines"][data-v="1"].on')
    designer.click('#setPrinters [data-cal-open]')
    designer.wait_for_selector('.cal-dialog')
    dialog = designer.inner_text('.cal-dialog')
    for shown in ('Print the test sheet on a label sheet, then read it as the picture shows.', 'Print test sheet', 'Across', 'Down'):
        assert shown in dialog
    # One hint, and a picture told without figures
    assert designer.locator('.cal-dialog p:not(#calResult)').count() == 1
    assert not re.search(r'[0-9]', designer.get_attribute('.cal-example', 'alt'))
    assert 'label_size=sheet-l7160' in designer.get_attribute('.cal-example', 'src')
    assert designer.locator('#calAcross option').count() == 14
    with designer.expect_request(lambda r: r.url.endswith('/api/calibration') and r.method == 'POST') as request:
        designer.select_option('#calAcross', '-1')
        designer.click('#calSave')
    assert {k: v for k, v in sent(request.value).items() if k.startswith('read')} == {'read_across': '-1', 'read_along': '0'}
