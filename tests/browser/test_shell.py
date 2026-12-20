"""Around the label designer at /labeldesigner/: commands in the search,
the Templates dialog, warnings of the printers, the saved toast, links to
the internet, content shared with the installed app and the phone layout."""
import contextlib
import json
import os
import time

import pytest

from app.labeldesigner import printer_settings
from app.labeldesigner.drivers import devices
from tests.browser.helpers import opened, png, polled, with_tape
from tests.browser.test_editor import sent, type_label, wait_for_preview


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
    assert errors == []


def command(page, text):
    page.keyboard.press('Control+k')
    page.wait_for_selector('#palQ')
    page.keyboard.type('>' + text)
    page.wait_for_selector('.res.cmd')
    page.keyboard.press('Enter')


def test_commands_in_the_search(designer):
    designer.keyboard.press('Control+k')
    designer.keyboard.type('>')
    assert designer.locator('.res.cmd b').all_inner_texts() == [
        'New label', 'Templates', 'Go to the editor', 'Printer and settings', 'Printed labels', 'Scan to print',
        'Dark mode', 'Light mode', 'Follow the system for dark mode']
    designer.keyboard.type('mode')
    assert designer.locator('.res.cmd').count() == 3
    designer.keyboard.press('ArrowDown')
    designer.keyboard.press('Enter')
    assert designer.evaluate("() => [document.documentElement.dataset.theme, localStorage.getItem('designer_theme')]") == ['light', 'light']
    command(designer, 'follow')
    assert designer.evaluate("() => [document.documentElement.dataset.theme, localStorage.getItem('designer_theme')]") == [None, None]
    command(designer, 'printed')
    designer.wait_for_selector('#setPart[data-part="printed"]')
    # New label opens the editor again, with Undo for the label before
    command(designer, 'new label')
    designer.wait_for_selector('#field .ln')
    type_label(designer, 'Shelf 3')
    command(designer, 'new label')
    designer.click('#newDiscard')
    designer.wait_for_selector('#toast:has-text("Started a new label")')
    designer.wait_for_function("() => labelEditor.S.edit.design.text.map(l => l.text).join('') === ''")
    command(designer, 'templates')
    designer.wait_for_selector('.tpl-nav')


def tab_on(page, tab):
    page.wait_for_function("t => [...document.querySelectorAll('#tabs a.on')].map(a => a.dataset.tab).join() === t", arg=tab)


def test_templates_is_a_tab_before_the_editor(designer):
    assert designer.locator('#tabs a').all_inner_texts() == ['Templates', 'Editor', 'Settings']
    # New stays on the stage
    assert designer.is_hidden('#templates') and designer.is_visible('#newLabel')
    steps = designer.evaluate('() => history.length')
    designer.click('#tabs [data-tab="templates"]')
    designer.wait_for_selector('.tpl-nav')
    tab_on(designer, 'templates')
    # Opened in place, as the button did
    assert designer.evaluate('() => [location.hash, history.length]') == ['', steps]
    designer.keyboard.press('Escape')
    designer.wait_for_selector('.tpl-nav', state='detached')
    tab_on(designer, 'edit')
    # Opened from the search the tab is on too
    command(designer, 'templates')
    designer.wait_for_selector('.tpl-nav')
    tab_on(designer, 'templates')
    designer.click('.tpl [data-close]')
    tab_on(designer, 'edit')
    # A group named in the address goes with the dialog, also when another
    # dialog takes its place, and the tab opens it again
    type_label(designer, 'My unsaved work')
    designer.click('#tabs [data-tab="templates"]')
    designer.click('.tpl-nav [data-cat="all"]')
    assert designer.evaluate('() => location.hash') == '#templates/all'
    designer.click('.tpl-grid .thumb >> nth=0')
    designer.click('#tplOpen')
    designer.wait_for_selector('.dialog[role="alertdialog"]:has-text("has changes that are not saved")')
    tab_on(designer, 'edit')
    assert designer.evaluate('() => location.hash') == '#edit'
    designer.click('.dialog [data-close]')
    designer.click('#tabs [data-tab="templates"]')
    designer.wait_for_selector('.tpl-nav')
    designer.click('.tpl-nav [data-cat="all"]')
    designer.click('.tpl-grid .thumb >> nth=0')
    designer.click('#tplOpen')
    designer.click('#newDiscard')
    designer.wait_for_function("() => labelEditor.S.edit.design.text[0].text !== 'My unsaved work'")
    assert designer.evaluate('() => location.hash') == '#edit'
    # From the settings, closed it is the editor
    designer.click('#tabs [data-tab="settings"]')
    designer.wait_for_selector('#setPart')
    designer.click('#tabs [data-tab="templates"]')
    designer.wait_for_selector('.tpl-nav')
    tab_on(designer, 'templates')
    designer.keyboard.press('Escape')
    designer.wait_for_selector('#field .ln')
    tab_on(designer, 'edit')
    assert designer.evaluate('() => [location.hash, document.body.dataset.view]') == ['#edit', 'edit']
    # The three tabs leave the top bar room for Print where they are shown
    designer.set_viewport_size({'width': 700, 'height': 700})
    assert designer.evaluate("() => { const t = document.querySelector('.top'); return [document.documentElement.scrollWidth, t.scrollWidth]; }") == [700, 700]
    designer.wait_for_function("() => document.querySelector('#printMore').getBoundingClientRect().right <= 700")


def test_templates_in_other_languages_all_and_made_for_the_tape(designer):
    designer.click('#tabs [data-tab="templates"]')
    designer.click('.tpl-nav [data-cat="all"]')
    fits = 'd => d.label_size_id === labelEditor.S.tape || labelEditor.S.tapeFits.includes(d.label_size_id)'
    english = designer.evaluate("() => labelEditor.S.demoList.filter(d => d.language === 'en').map(d => d.title)")
    first = designer.evaluate(f"() => labelEditor.S.demoList.filter(d => d.language === 'en').filter({fits})[0].title")
    fitting = designer.evaluate(f"() => labelEditor.S.demoList.filter(d => d.language === 'en').filter({fits}).length")
    assert 0 < fitting < len(english)
    # Made for the tape in the printer: those labels first, and counted
    assert designer.get_attribute('#tplFits', 'aria-pressed') == 'true'
    assert designer.inner_text('.tpl-nav [data-cat="all"] small') == str(fitting)
    assert designer.locator('.tpl-grid .thumb').count() == min(240, len(english))
    assert designer.inner_text('.tpl-grid .thumb >> nth=0 >> b') == first
    designer.click('#tplFits')
    assert designer.get_attribute('#tplFits', 'aria-pressed') == 'false'
    assert designer.inner_text('.tpl-nav [data-cat="all"] small') == str(len(english))
    assert designer.inner_text('.tpl-grid .thumb >> nth=0 >> b') == english[0]
    designer.select_option('#tplLang', 'de')
    german = designer.evaluate("() => labelEditor.S.demoList.filter(d => d.language === 'de').map(d => d.title)")
    assert designer.inner_text('.tpl-grid .thumb >> nth=0 >> b') == german[0]
    assert designer.evaluate("() => JSON.parse(localStorage.getItem('designer_lang'))") == 'de'
    # The search finds the templates of that language too
    designer.keyboard.press('Escape')
    designer.keyboard.press('Control+k')
    designer.keyboard.type(german[0])
    designer.wait_for_selector('.res')
    assert german[0] in designer.inner_text('#palRes')
    designer.keyboard.press('Escape')
    # Saved labels tell when they were saved
    designer.click('#tabs [data-tab="templates"]')
    designer.click('.tpl-nav [data-cat="saved"]')
    assert ', saved ' in designer.inner_text('.tpl-grid .thumb >> nth=0 >> small')


def printers_tell(page, *printers):
    def answer(route):
        told = [with_tape({'errors': [], 'media_width': None, 'media_length': 0, 'settings': {}, **p}) for p in printers]
        route.fulfill(json={**told[0], 'printers': told, 'selected': told[0]['path']})
    page.route('**/api/printer_status*', answer)
    page.reload()
    page.wait_for_selector('#field .ln')
    wait_for_preview(page)


def test_the_printers_tell_weak_wifi_low_battery_and_one_that_is_gone(designer):
    printers_tell(designer, {'path': 'tcp://192.0.2.20', 'model': 'QL-820NWB', 'name': 'Garage', 'weak_connection': True, 'battery_low': True,
                             'hint': devices.WEAK_WIFI},
                  {'path': 'simulation', 'model': 'QL-800', 'name': 'Office'})
    designer.click('#printerChip')
    row = designer.locator('.pp [data-p="0"]')
    # One hint at most, the first that applies
    assert 'The Wi-Fi connection seems weak' in row.inner_text()
    assert 'The battery is low' not in row.inner_text()
    assert 'Wi-Fi' not in designer.inner_text('.pp [data-p="1"]')
    designer.click('.pp [data-p="1"]')
    designer.wait_for_selector('#printerChip b:text-is("Office")')
    # The chosen printer is left out of the answer: it stays chosen, as not
    # answering, only a choice switches printers
    printers_tell(designer, {'path': 'tcp://192.0.2.20', 'model': 'QL-820NWB', 'name': 'Garage'})
    assert designer.inner_text('#printerChip b') == 'Office'
    assert 'bad' in designer.get_attribute('#printerChip .d', 'class').split()
    assert designer.locator('#toast:has-text("labels print on")').count() == 0


def test_the_printers_tell_their_battery_in_percent(designer):
    printers_tell(designer, {'path': 'simulation', 'model': 'QL-800', 'name': 'Office', 'battery': 75},
                  {'path': 'simulation', 'model': 'QL-1100', 'name': 'Kitchen', 'battery': None})
    designer.click('#printerChip')
    assert 'Battery 75%' in designer.inner_text('.pp [data-p="0"]')
    assert 'Battery' not in designer.inner_text('.pp [data-p="1"]')
    designer.click('#toSettings')
    designer.wait_for_selector('#setPrinters [data-card="1"]')
    assert 'Battery 75%' in designer.inner_text('[data-card="0"] .set-card-h')
    assert 'Battery' not in designer.inner_text('[data-card="1"] .set-card-h')


def test_a_niimbot_tells_the_labels_left_and_a_roll_almost_empty(designer):
    printers_tell(designer, {'path': 'bt://00:00:5E:00:53:21', 'model': 'Niimbot/B1', 'name': 'Shelf', 'labels_left': 23,
                             'labels_on_roll': 230, 'roll_low': True, 'hint': devices.ROLL_LOW, 'roll_left': '23 of 230 labels left'},
                  {'path': 'simulation', 'model': 'Niimbot/D110_M', 'name': 'Desk', 'labels_left': 73, 'labels_on_roll': 160,
                   'roll_low': False, 'hint': '', 'roll_left': '73 of 160 labels left'})
    designer.click('#printerChip')
    row = designer.inner_text('.pp [data-p="0"]')
    assert '23 of 230 labels left' in row and 'The roll is almost empty, have a new one ready.' in row
    row = designer.inner_text('.pp [data-p="1"]')
    assert '73 of 160 labels left' in row and 'almost empty' not in row
    # Nothing of it on the main screen
    assert 'labels left' not in designer.inner_text('header') and 'almost empty' not in designer.inner_text('#field')
    designer.click('#toSettings')
    designer.wait_for_selector('#setPrinters [data-card="1"]')
    card = designer.inner_text('[data-card="0"] .set-card-h')
    assert '23 of 230 labels left' in card and 'The roll is almost empty, have a new one ready.' in card
    card = designer.inner_text('[data-card="1"] .set-card-h')
    assert '73 of 160 labels left' in card and 'almost empty' not in card


@pytest.mark.parametrize('weak, hint', [(True, devices.WEAK_WIFI), (False, devices.ROLL_LOW)])
def test_a_niimbot_left_out_of_the_answer_tells_nothing_it_told_before(designer, weak, hint):
    # It stays chosen as not answering, what it told of its roll and battery
    # is old, a weak Wi-Fi is told still as the server tells it
    printers_tell(designer, {'path': 'bt://00:00:5E:00:53:21', 'model': 'Niimbot/B1', 'name': 'Shelf', 'labels_left': 23,
                             'labels_on_roll': 230, 'roll_low': True, 'battery': 25, 'battery_low': True, 'weak_connection': weak,
                             'hint': hint, 'roll_left': '23 of 230 labels left'},
                  {'path': 'simulation', 'model': 'QL-800', 'name': 'Office'})
    designer.click('#printerChip')
    designer.click('.pp [data-p="0"]')
    designer.wait_for_selector('#printerChip b:text-is("Shelf")')

    def answer(route):
        told = [with_tape({'errors': [], 'media_width': None, 'media_length': 0, 'settings': {}, 'path': 'simulation', 'model': 'QL-800',
                           'name': 'Office'})]
        route.fulfill(json={**told[0], 'printers': told, 'selected': told[0]['path']})
    designer.unroute('**/api/printer_status*')
    designer.route('**/api/printer_status*', answer)
    with designer.expect_response('**/api/printer_status*'):
        designer.evaluate('() => labelEditor.poll()')
    designer.wait_for_function("() => labelEditor.S.printers.some(p => p.missing)")
    if not designer.locator('.pp').is_visible():
        designer.click('#printerChip')
    row = designer.inner_text('.pp [data-p="1"]')
    assert 'Shelf' in row and 'labels left' not in row and 'Battery' not in row
    assert (devices.WEAK_WIFI in row, devices.ROLL_LOW in row) == (weak, False)


def test_a_printer_shows_the_one_hint_the_server_tells(designer):
    printers_tell(designer, {'path': 'bt://00:00:5E:00:53:21', 'model': 'Niimbot/B1', 'name': 'Shelf', 'labels_left': 0,
                             'labels_on_roll': 230, 'roll_low': True, 'battery_low': True, 'hint': devices.ROLL_EMPTY})
    designer.click('#printerChip')
    row = designer.locator('.pp [data-p="0"]')
    # Not "0 of 230 labels left" besides
    assert devices.ROLL_EMPTY in row.inner_text() and 'labels left' not in row.inner_text()
    assert row.locator('small.warn').count() == 1


def test_printers_are_asked_again_while_bluetooth_is_searched(designer):
    # A printer found on Bluetooth shows without waiting for the next 20 s
    searching, asked = [True], []

    def answer(route):
        asked.append(route.request.url)
        route.fulfill(json={**route.fetch().json(), 'searching': searching.pop(0) if searching else False})
    designer.route('**/api/printer_status*', answer)
    designer.evaluate('() => labelEditor.poll()')
    for _ in range(50):
        if len(asked) == 2:
            break
        designer.wait_for_timeout(100)
    assert len(asked) == 2
    # Not again once the search has ended
    designer.wait_for_timeout(3500)
    assert len(asked) == 2


def test_opening_the_printers_looks_for_them(designer):
    # One that did not answer and was switched on meanwhile shows without
    # "Look for printers"; the server asks unless anyone looked within a minute
    looks = []
    designer.on('request', lambda request: 'look=' in request.url and looks.append(request.url.split('look=')[1]))
    for _ in range(2):
        opened(designer)
        # The button stays as it is meanwhile
        assert designer.is_enabled('.pp #look') and designer.inner_text('.pp #look') == 'Look for printers'
        designer.keyboard.press('Escape')
    assert looks == ['auto', 'auto']


def test_looking_for_printers_says_so_until_it_is_done(designer):
    held, release, asked = [], [], []
    designer.on('request', lambda request: '/api/printer_status' in request.url and asked.append(request.url))
    designer.route('**/api/printer_status?look=1', lambda route: held.append(route))
    opened(designer)
    designer.click('.pp #look')
    designer.wait_for_function('() => document.querySelector(".pp #look").innerText === "Looking..."')
    assert not designer.is_enabled('.pp #look')
    # Also opened again, and the poll waits for it
    designer.keyboard.press('Escape')
    designer.click('#printerChip')
    assert designer.inner_text('.pp #look') == 'Looking...' and not designer.is_enabled('.pp #look')
    before = len(asked)
    designer.evaluate('() => { labelEditor.poll(); }')
    designer.wait_for_timeout(300)
    assert len(asked) == before
    for _ in range(100):
        if held:
            break
        designer.wait_for_timeout(50)
    held[0].continue_()
    designer.wait_for_function('() => document.querySelector(".pp #look").innerText === "Look for printers"')
    assert designer.is_enabled('.pp #look')
    # Then the poll asks
    for _ in range(50):
        if len(asked) > before:
            break
        designer.wait_for_timeout(100)
    assert len(asked) > before


@pytest.mark.parametrize('row', [0, 1])
def test_the_printers_drawn_again_keep_the_focus(designer, row):
    # Also on one of two printers of the same path, e.g. two demo printers
    def twice(route):
        response = route.fetch()
        told = response.json()
        told['printers'] = [told['printers'][0], {**told['printers'][0], 'name': 'Second'}, *told['printers'][1:]]
        route.fulfill(response=response, json=told)
    designer.route('**/api/printer_status', twice)
    designer.route('**/api/printer_status?look=*', twice)
    opened(designer)
    designer.focus(f'.pp [data-p="{row}"]')
    polled(designer)
    assert designer.evaluate('() => document.activeElement.dataset.p') == str(row)


@pytest.mark.parametrize('moved', [False, True])
def test_looking_for_printers_leaves_the_focus_where_it_went_meanwhile(designer, moved):
    held = []
    designer.route('**/api/printer_status?look=1', lambda route: held.append(route))
    opened(designer)
    designer.focus('.pp #look')
    designer.keyboard.press('Enter')
    designer.wait_for_function('() => document.querySelector(".pp #look").innerText === "Looking..."')
    if moved:
        designer.focus('.pp [data-p="0"]')
    for _ in range(100):
        if held:
            break
        designer.wait_for_timeout(50)
    held[0].continue_()
    designer.wait_for_function('() => document.querySelector(".pp #look").innerText === "Look for printers"')
    assert designer.evaluate('() => document.activeElement.id || document.activeElement.dataset.p') == ('0' if moved else 'look')


def test_refreshes_asked_for_while_one_runs_are_one(designer):
    # Each asks every printer, a slow server would get them all at once later
    opened(designer)
    designer.keyboard.press('Escape')
    held, asked = [], []
    designer.route('**/api/printer_status', lambda route: held.append(route))
    designer.route('**/api/printer_status?look=*', lambda route: held.append(route))
    designer.on('request', lambda request: '/api/printer_status' in request.url and 'printer=' not in request.url and asked.append(request.url))
    designer.evaluate('() => { Object.defineProperty(document, "hidden", { value: false, configurable: true }); labelEditor.poll(); }')
    for _ in range(100):
        if held:
            break
        designer.wait_for_timeout(50)
    designer.evaluate('() => { labelEditor.poll(); labelEditor.poll(); }')
    designer.click('#printerChip')
    designer.wait_for_timeout(300)
    assert len(asked) == 1
    held.pop(0).continue_()
    for _ in range(100):
        if held:
            break
        designer.wait_for_timeout(50)
    held.pop(0).continue_()
    designer.wait_for_timeout(500)
    # The one waiting looks as the list opened
    assert len(asked) == 2 and asked[1].endswith('?look=auto')


def answered_at_last(routes):
    """Routes held until the end, answered so that none is left at the end."""
    for route in routes:
        with contextlib.suppress(Exception):
            route.abort()


def test_a_status_answer_that_never_comes_holds_no_later_look(designer):
    # e.g. on a phone that lost its Wi-Fi
    opened(designer)
    designer.evaluate('() => { labelEditor.waits.list = 500; }')
    hung = []
    designer.route('**/api/printer_status', lambda route: hung.append(route))
    designer.evaluate('() => { Object.defineProperty(document, "hidden", { value: false, configurable: true }); labelEditor.poll(); }')
    for _ in range(100):
        if hung:
            break
        designer.wait_for_timeout(50)
    designer.click('.pp #look')
    designer.wait_for_function('() => document.querySelector(".pp #look").innerText === "Look for printers"', timeout=5000)
    answered_at_last(hung)


def test_a_look_that_takes_long_is_waited_for(designer):
    # e.g. the server asks printers that are off one after another
    opened(designer)

    def slow(route):
        response = route.fetch()
        told = response.json()
        told['printers'][0]['name'] = 'Answered late'
        time.sleep(1)
        route.fulfill(response=response, json=told)
    designer.route('**/api/printer_status?look=1', slow)
    designer.click('.pp #look')
    designer.wait_for_function('() => labelEditor.S.printers.some(p => p.name === "Answered late")', timeout=10000)


def test_an_answer_of_the_printer_followed_that_never_comes_holds_no_later_one(designer):
    # e.g. on a phone that lost its Wi-Fi: it is followed again
    opened(designer)
    designer.evaluate('() => { labelEditor.waits.follow = 500; }')
    asked = []

    def first_held(route):
        asked.append(route)
        if len(asked) > 1:
            route.continue_()
    designer.route('**/api/printer_status?printer=*', first_held)
    designer.evaluate('() => { labelEditor.S.printer.follow = true; document.hasFocus = () => true; Object.defineProperty(document, "hidden", { value: false, configurable: true }); labelEditor.follow(); }')
    for _ in range(100):
        if len(asked) > 1:
            break
        designer.wait_for_timeout(50)
    answered_at_last(asked[:1])
    assert len(asked) > 1


def test_printers_that_cannot_be_shown_are_told_as_an_error_not_to_who_asked(browser, server):
    # The tests that watch for errors see it, the look goes on
    context = browser.new_context(viewport={'width': 1326, 'height': 924}, locale='en-US')
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(server + '/labeldesigner/')
    page.wait_for_function('() => window.labelEditor && labelEditor.S.printers.length > 0')
    page.evaluate('() => { window.rejected = 0; addEventListener("unhandledrejection", () => window.rejected++); }')
    opened(page)
    page.evaluate('() => document.getElementById("printerChip").remove()')
    page.click('.pp #look')
    page.wait_for_function('() => document.querySelector(".pp #look").innerText === "Look for printers"')
    page.wait_for_timeout(300)
    rejected = page.evaluate('() => window.rejected')
    context.close()
    assert rejected == 0 and any('innerHTML' in error for error in errors)


def test_the_label_designer_loaded_looks_for_printers(browser, server):
    # Loaded again within a minute it does not look again, the server decides
    context = browser.new_context(viewport={'width': 1326, 'height': 924}, locale='en-US')
    page = context.new_page()
    looks = []
    page.on('request', lambda request: 'look=' in request.url and looks.append(request.url.split('look=')[1]))
    page.goto(server + '/labeldesigner/')
    page.wait_for_selector('#field .ln')
    page.wait_for_function('() => window.labelEditor && labelEditor.S.printers.length > 0')
    context.close()
    assert looks == ['load']


@pytest.mark.parametrize('ask', ['poll', 'follow'])
@pytest.mark.parametrize('hidden', [True, False])
def test_printers_are_asked_only_from_a_tab_that_is_shown(designer, hidden, ask):
    # A tab left in the background keeps no printer busy, e.g. a B1 its
    # Bluetooth connection or on USB; shown again it asks at once
    asked = []
    designer.on('request', lambda request: '/api/printer_status' in request.url and asked.append(request.url))
    designer.evaluate(f"""() => {{ labelEditor.S.printer.follow = true;
        Object.defineProperty(document, 'hidden', {{ value: {str(hidden).lower()}, configurable: true }}); return labelEditor.{ask}(); }}""")
    designer.wait_for_timeout(300)
    assert bool(asked) is not hidden


@pytest.mark.parametrize('ask, asks', [('poll', True), ('follow', False)])
def test_only_the_printer_followed_waits_for_the_tab_to_be_in_focus(designer, ask, asks):
    # A window behind another one still shows all printers every 20 s, but
    # keeps no connection to a printer on Bluetooth open
    asked = []
    designer.on('request', lambda request: '/api/printer_status' in request.url and asked.append(request.url))
    designer.evaluate(f"""() => {{ labelEditor.S.printer.follow = true;
        document.hasFocus = () => false; return labelEditor.{ask}(); }}""")
    designer.wait_for_timeout(300)
    assert bool(asked) is asks


@pytest.mark.parametrize('back', ["window.dispatchEvent(new Event('focus'))",
                                  "document.dispatchEvent(new Event('visibilitychange', { bubbles: true }))"])
def test_the_printer_followed_is_asked_at_once_in_focus_again(designer, back):
    asked = []
    designer.on('request', lambda request: '/api/printer_status?printer=' in request.url and asked.append(request.url))
    designer.evaluate('() => { labelEditor.S.printer.follow = true; document.hasFocus = () => false; }')
    # Not every 2 s meanwhile
    designer.wait_for_timeout(2500)
    assert asked == []
    designer.evaluate(f'() => {{ delete document.hasFocus; {back}; }}')
    designer.wait_for_timeout(150)
    assert asked


def test_an_unchanged_status_of_the_printer_followed_leaves_the_printers_as_they_are(designer):
    # Drawn anew every 2 s, the list would lose what is focused or hovered
    opened(designer)
    told = designer.evaluate('() => { labelEditor.S.printer.follow = true; return JSON.parse(JSON.stringify(labelEditor.S.printer)); }')
    asked = []
    designer.route('**/api/printer_status?printer=*', lambda route: (asked.append(route.request.url), route.fulfill(json={'printers': [told]})))
    designer.eval_on_selector('.pp .plist', 'list => { list.dataset.kept = "1"; }')
    for _ in range(3):
        designer.evaluate('() => labelEditor.follow()')
    assert asked
    assert designer.eval_on_selector('.pp .plist', 'list => list.dataset.kept') == '1'


@pytest.mark.parametrize('follow', [True, False])
def test_only_a_printer_the_server_says_to_follow_is_asked_on_its_own(designer, follow):
    # Asking one on the network or on Bluetooth that often costs, it is
    # asked with the others every 20 s
    asked = []
    designer.route('**/api/printer_status?printer=*', lambda route: (asked.append(route.request.url), route.fulfill(status=404, body='{}')))
    designer.evaluate(f"""() => {{ const S = labelEditor.S;
        S.printer = Object.assign({{}}, S.printer, {{ path: 'file:///dev/usb/lp9', follow: {str(follow).lower()} }});
        S.printers = [S.printer]; return labelEditor.follow(); }}""")
    assert bool(asked) is follow


def test_the_saved_toast_opens_the_label_in_templates(designer, server):
    type_label(designer, 'Pantry shelf')
    designer.click('#save')
    designer.fill('#saveName', 'Pantry toast')
    designer.click('#saveGo')
    designer.wait_for_selector('#toast .tbtn:text-is("Show in Templates")')
    designer.click('#newLabel')
    type_label(designer, 'Filled by ')
    designer.keyboard.type('[Name]')
    designer.wait_for_function("() => labelEditor.S.edit.design.text[0].text.endsWith('{{blank:Name}}')")
    wait_for_preview(designer)
    designer.click('#save')
    designer.fill('#saveName', 'Filled toast')
    designer.click('#saveGo')
    designer.click('#toast .tbtn:text-is("Fill in and print")')
    designer.wait_for_url(lambda url: url.endswith('/labeldesigner/#fill/Filled_toast.json'))
    designer.wait_for_selector('#tplDetail:has-text("Filled toast")')


def test_links_to_the_internet_ask_first(designer):
    designer.goto(designer.url.split('#')[0] + '#settings/about')
    designer.wait_for_selector('#setPart[data-part="about"]')
    designer.evaluate('() => { window.open = (...args) => { window.opened = args; return null; }; }')
    link = designer.locator('#setPart a[href="https://github.com/DL6ER/labelburg"]')
    link.click()
    designer.wait_for_selector('.dialog.ask h2:text-is("Open github.com?")')
    designer.click('.dialog.ask [data-close]')
    assert designer.locator('#layer').is_hidden()
    assert designer.evaluate('() => window.opened') is None
    link.click()
    designer.click('#leaveGo')
    assert designer.evaluate('() => window.opened') == ['https://github.com/DL6ER/labelburg', '_blank', 'noopener']
    assert designer.evaluate('() => location.hash') == '#settings/about'


def share(page, server, **fields):
    """Share with the installed app as a phone's share menu does, and open
    the label designer where the server sends it."""
    answer = page.request.post(server + '/labeldesigner/share', multipart=fields, max_redirects=0)
    assert answer.status == 303 and answer.headers['location'].startswith('/labeldesigner/?shared=')
    page.goto(server + answer.headers['location'])
    page.wait_for_selector('#field .ln')
    wait_for_preview(page)


def test_shared_text_link_and_file_become_a_label(designer, server):
    type_label(designer, 'Kept label')
    share(designer, server, text='Shelf 3\n\nspices and herbs')
    assert designer.evaluate('() => labelEditor.S.edit.design.text.map(l => l.text)') == ['Shelf 3', 'spices and herbs']
    assert designer.evaluate('() => [location.search, location.hash]') == ['', '#edit']
    designer.click('#toast .tbtn:text-is("Undo")')
    designer.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Kept label'")
    share(designer, server, url='https://example.com/a')
    assert designer.evaluate('() => [labelEditor.S.edit.design.print_type, labelEditor.S.edit.design.code_text]') == ['qrcode_text', 'https://example.com/a']
    share(designer, server, file={'name': 'shelf.png', 'mimeType': 'image/png', 'buffer': png()})
    assert designer.evaluate('() => [labelEditor.S.edit.design.print_type, labelEditor.S.edit.design.image.name, labelEditor.S.edit.title]') == ['image', 'shelf.png', 'shelf']
    # Shared once: loading the page again keeps the label, the token is gone
    designer.reload()
    designer.wait_for_selector('#field .ln')
    assert designer.evaluate('() => labelEditor.S.edit.design.print_type') == 'image'


def test_installs_as_an_app(designer, server):
    for name in ('mobile-web-app-capable', 'apple-mobile-web-app-capable'):
        assert designer.get_attribute(f'meta[name="{name}"]', 'content') == 'yes'
    assert designer.get_attribute('meta[name="apple-mobile-web-app-title"]', 'content') == 'Labels'
    icon = designer.get_attribute('link[rel="icon"][sizes="192x192"]', 'href')
    assert designer.request.get(server + icon).ok
    assert designer.request.get(server + designer.get_attribute('link[rel="manifest"]', 'href')).ok


@pytest.mark.parametrize('theme', ['dark', None], ids=['set', 'of the system'])
def test_the_copies_of_print_are_light_in_dark_mode(designer, theme):
    # Chosen dark or dark as the system is, the page looks the same
    designer.emulate_media(color_scheme='dark')
    designer.evaluate('theme => { if (theme) document.documentElement.dataset.theme = theme; else delete document.documentElement.dataset.theme; }', theme)
    assert designer.eval_on_selector('.printbtn .cnt', 'e => getComputedStyle(e).backgroundColor') == 'rgb(201, 205, 210)'


def test_escape_closes_menus_and_advanced(designer):
    type_label(designer, 'Shelf 3')
    designer.click('#ltb [data-more]')
    designer.wait_for_selector('.line-menu')
    designer.keyboard.press('Escape')
    designer.wait_for_selector('.line-menu', state='detached')
    assert designer.get_attribute('#ltb [data-more]', 'aria-expanded') == 'false'
    designer.click('#advBtn')
    designer.wait_for_selector('#adv:not([hidden])')
    designer.keyboard.press('Escape')
    designer.wait_for_selector('#adv', state='hidden')


@pytest.fixture
def phone(browser, server, app):
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    context = browser.new_context(viewport={'width': 390, 'height': 844}, locale='en-US', is_mobile=True, has_touch=True)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(server + '/labeldesigner/')
    page.wait_for_selector('#field .ln')
    wait_for_preview(page)
    yield page
    context.close()
    assert errors == []


def box(page, selector):
    return page.locator(selector).bounding_box()


def test_the_phone_layout(phone):
    assert phone.evaluate('() => document.documentElement.scrollWidth') == 390
    # Advanced, copies and Print at the thumb, the tabs give way to a gear
    bar = box(phone, '#mainActs')
    assert bar['y'] + bar['height'] == 844 and bar['width'] == 390
    for button in ('#footAdv', '#save', '#print'):
        assert phone.locator(button).is_visible() and box(phone, button)['height'] >= 40
    assert phone.locator('#tabs').is_hidden() and phone.locator('#advBtn').is_hidden()
    # Templates beside New, without the tabs
    assert phone.locator('#templates').is_visible() and phone.locator('#newLabel').is_visible()
    phone.tap('#field')
    phone.keyboard.type('Shelf 3')
    phone.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Shelf 3'")
    wait_for_preview(phone)
    # The toolbar of the line is a sheet above the bar
    tools = box(phone, '#ltb')
    assert abs(tools['y'] + tools['height'] - bar['y']) <= 1 and tools['width'] == 390
    phone.tap('#ltb [data-more]')
    menu = box(phone, '.line-menu')
    assert menu['y'] + menu['height'] == 844 and menu['width'] == 390
    phone.keyboard.press('Escape')
    # Advanced is a sheet over the page, a tap beside it closes it
    phone.tap('#footAdv')
    phone.wait_for_selector('#adv:not([hidden])')
    assert phone.locator('#scrim').is_visible()
    adv = box(phone, '#adv')
    assert adv['y'] + adv['height'] == 844 and adv['width'] == 390
    with phone.expect_request(lambda r: r.url.endswith('/api/preview')) as request:
        phone.tap('#adv [data-frame="square"]')
    assert int(sent(request.value)['border_thickness']) > 0
    wait_for_preview(phone)
    phone.tap('#scrim', position={'x': 195, 'y': 60})
    phone.wait_for_selector('#adv', state='hidden')
    assert phone.locator('#scrim').is_hidden()
    # The printers are a sheet too
    phone.tap('#printerChip')
    sheet = box(phone, '.pp')
    assert sheet['y'] + sheet['height'] == 844
    phone.keyboard.press('Escape')
    phone.fill('#copies', '2')
    with phone.expect_response('**/api/print') as answer:
        phone.tap('#print')
    assert answer.value.ok
    assert json.loads(sent(answer.value.request)['text'])[0]['text'] == 'Shelf 3'
    assert sent(answer.value.request)['print_count'] == '2'
    phone.wait_for_selector('#toast:has-text("Printed 2 labels")')
    toast = box(phone, '#toast')
    assert toast['y'] + toast['height'] <= tools['y']
    # The gear opens the settings and leads back
    phone.tap('#gear')
    phone.wait_for_selector('#setPart[data-part="printers"]')
    assert phone.locator('#mainActs').is_hidden()
    assert phone.evaluate('() => document.documentElement.scrollWidth') == 390
    phone.tap('#gear')
    phone.wait_for_selector('#field .ln')
    assert phone.evaluate('() => document.documentElement.scrollWidth') == 390


def test_what_the_designers_before_kept_in_the_browser_goes(designer):
    # Their drafts may hold images of a few MB that nothing reads any more.
    # The oldest kept its settings per printer and its images in IndexedDB.
    old = ['designer_edit', 'designer_edit_images', 'labeldesigner_settings_v1', 'labeldesigner_settings_v1@usb://0x04f9:0x209b',
           'labeldesigner_settings_history_v1', 'labeldesigner_settings_history_v1@tcp://printer.local', 'labeldesigner_printer_v1',
           'labeldesigner_demo_language_v1', 'themeMode']
    designer.evaluate("() => { localStorage.setItem('designer_history', '[]'); localStorage.setItem('designer_lang', '\"en\"'); }")
    type_label(designer, 'Shelf 3')
    designer.evaluate('() => dispatchEvent(new Event("pagehide"))')
    kept = designer.evaluate('() => Object.keys(localStorage).sort()')
    assert {'designer_history', 'designer_lang', 'designer_next_edit'} <= set(kept)
    designer.evaluate('keys => keys.forEach(k => localStorage.setItem(k, JSON.stringify("x".repeat(10))))', old)
    designer.evaluate('''() => new Promise(done => {
        const open = indexedDB.open('brother_ql_images', 1);
        open.onupgradeneeded = () => open.result.createObjectStore('images');
        open.onsuccess = () => { open.result.close(); done(); };
    })''')
    designer.reload()
    designer.wait_for_selector('#field .ln')
    assert designer.evaluate('() => Object.keys(localStorage).sort()') == kept
    designer.wait_for_function("async () => !(await indexedDB.databases()).some(d => d.name === 'brother_ql_images')")


@pytest.fixture
def loading(browser, server, app):
    """A page of its own, the label designer not opened yet, e.g. to fail a
    part of it while it loads. The documents it loaded are in page.loads,
    the errors on them in page.errors."""
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    context = browser.new_context(viewport={'width': 1326, 'height': 924}, locale='en-US')
    page = context.new_page()
    page.errors, page.loads = [], []
    page.on('pageerror', lambda error: page.errors.append(str(error)))
    page.on('load', lambda loaded_page: page.loads.append(loaded_page.url))
    try:
        yield page
    finally:
        context.close()
    assert page.errors == []


def failing(page, pattern, times=None, body=None):
    """The requests for pattern fail, the first times of them where given,
    e.g. as the network changed meanwhile, which Chrome tells as
    net::ERR_NETWORK_CHANGED, or are answered with body. The requests made
    are returned."""
    asked = []

    def fail(route):
        asked.append(route.request.url)
        if times is not None and len(asked) > times:
            route.continue_()
        elif body is None:
            route.abort('internetdisconnected')
        else:
            route.fulfill(body=body, content_type='text/javascript')
    page.route(pattern, fail)
    return asked


def loads(page, times):
    """Waits until the page loaded times."""
    deadline = time.monotonic() + 10
    while len(page.loads) < times and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert len(page.loads) == times


@pytest.mark.parametrize('part', ['designer/queue.js', 'designer/main.css', 'designer/settings.css'])
def test_the_designer_loads_once_more_where_a_part_of_it_did_not_load(loading, server, part):
    asked = failing(loading, f'**/static/{part}*', times=1)
    loading.goto(server + '/labeldesigner/')
    loads(loading, 2)
    loading.wait_for_selector('#field .ln')
    assert len(asked) == 2
    # Once each time it did not load: it loaded whole meanwhile
    loading.unroute(f'**/static/{part}*')
    asked = failing(loading, f'**/static/{part}*', times=1)
    loading.goto(server + '/labeldesigner/')
    loads(loading, 4)
    loading.wait_for_selector('#field .ln')
    assert len(asked) == 2


def test_the_designer_loads_once_more_where_its_script_does_not_fit(loading, server):
    # e.g. an older part the browser kept, which lacks what main.js takes
    failing(loading, '**/static/designer/queue.js', times=1, body='export const nothing = 0;')
    loading.goto(server + '/labeldesigner/')
    loads(loading, 2)
    loading.wait_for_selector('#field .ln')
    assert len(loading.errors) == 1 and 'queue.js' in loading.errors[0]
    loading.errors.clear()


def test_the_designer_without_its_styles_is_loaded_once_more_only(loading, server):
    # It works without them, so says nothing; it is not loaded again and again
    failing(loading, '**/static/designer/main.css*')
    loading.goto(server + '/labeldesigner/')
    loads(loading, 2)
    loading.wait_for_selector('#field .ln')
    loading.wait_for_timeout(1500)
    assert len(loading.loads) == 2 and 'did not load' not in loading.inner_text('body')


def test_the_designer_loads_once_more_once_the_network_is_back(loading, server):
    loading.add_init_script("Object.defineProperty(navigator, 'onLine', { get: () => !!window.online })")
    failing(loading, '**/static/designer/queue.js', times=1)
    loading.goto(server + '/labeldesigner/')
    loads(loading, 1)
    # Said so meanwhile, not loaded a second later as where it is online
    loading.wait_for_selector('text=The label designer did not load.')
    loading.wait_for_timeout(1500)
    assert len(loading.loads) == 1
    loading.evaluate("() => { window.online = true; dispatchEvent(new Event('online')); }")
    loads(loading, 2)
    loading.wait_for_selector('#field .ln')


def test_the_designer_says_it_did_not_load_after_it_was_loaded_once_more(loading, server):
    failing(loading, '**/static/designer/queue.js')
    loading.goto(server + '/labeldesigner/')
    loads(loading, 2)
    loading.wait_for_selector('text=The label designer did not load.')
    # Nothing else, whose buttons would do nothing
    assert loading.query_selector('header') is None and loading.query_selector('#field .ln') is None
    # Reload tries as the first time: once more on its own
    loading.click('button:has-text("Reload")')
    loads(loading, 4)
    loading.wait_for_selector('text=The label designer did not load.')
