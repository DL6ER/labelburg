"""Templates of the label designer at /labeldesigner/: the text typed into
the templates, fill in and print, use from anywhere, tags, removing a saved
label; and the editor's New, Undo, Redo, also after a visit, and Save."""
import io
import json
import os
import random
import time
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

import pytest
from PIL import Image

from tests.browser.helpers import clear_printed, pause, png
from tests.helpers import printed_days_ago
from tests.browser.test_demo_printer import MODEL, designer  # noqa: F401
from tests.browser.test_editor import changed_preview, editor, sent, type_label, wait_for_preview  # noqa: F401
from tests.browser.test_settings import back_to_the_editor, open_settings
from tests.browser.test_server import CORE
from tests.browser.test_stage import status_is
from tests.browser.test_styles import printer_is


def save_new(page, name, *lines):
    type_label(page, *lines)
    page.click('#save')
    page.fill('#saveName', name)
    page.click('#saveGo')
    page.wait_for_function('n => labelEditor.S.saved.some(s => s.title === n)', arg=name)
    page.wait_for_selector('.dialog', state='detached')


def thumb(title):
    """The thumbnail of the label of exactly that title."""
    return f'.thumb:has(b:text-is("{title}"))'


def wait_loaded(page, title):
    """Waits for the label of that title to be shown in the Templates, loaded."""
    page.wait_for_selector(f'#tplDetail:has(h3:text-is("{title}")) #tplPrint')


def pick_saved(page, title, loaded=True):
    """The saved label chosen in the Templates, by default once it is loaded."""
    page.click('.tpl-nav [data-cat="saved"]')
    page.click(thumb(title))
    if loaded:
        wait_loaded(page, title)


def blank_is(page, blank, value):
    """Waits for the field of the blank to show value, also while it is not drawn yet."""
    page.wait_for_function("([b, v]) => document.querySelector(`#tplFields :is(input, select)[data-blank=\"${CSS.escape(b)}\"]`)?.value === v", arg=[blank, value])


def open_saved(page, title):
    page.click('#tabs [data-tab="templates"]')
    pick_saved(page, title)


def shown_width(page, group):
    """The width of the Templates showing the group, once the thumbnails in
    sight are drawn."""
    page.click(f'.tpl-nav [data-cat="{group}"]')
    page.wait_for_selector(f'.tpl-nav [data-cat="{group}"].on')
    page.wait_for_function("""() => { const g = document.querySelector('.tpl-grid').getBoundingClientRect();
        return [...document.querySelectorAll('.tpl-grid .thumb img')].filter(i => i.getBoundingClientRect().top < g.bottom)
            .every(i => i.complete && i.naturalWidth > 0); }""")
    return page.evaluate("() => document.querySelector('.dialog.tpl').getBoundingClientRect().width")


def test_the_templates_keep_their_width_for_every_group_and_tape(designer):  # noqa: F811
    # As wide as set, whatever the size of the thumbnails shown
    widths = set()
    for model, size in (('QL-800', '62'), ('Niimbot/B1', 'niimbot50x30')):
        if model != 'QL-800':
            open_settings(designer)
            designer.select_option(MODEL, model)
            designer.wait_for_function('m => labelEditor.S.printers[0].model === m', arg=model)
            designer.select_option('[data-card="0"] select[data-k="label_size"]', size)
            back_to_the_editor(designer)
        designer.wait_for_function('t => labelEditor.S.tape === t', arg=size)
        designer.click('#tabs [data-tab="templates"]')
        widths |= {shown_width(designer, group) for group in ('all', 'workshop', 'kitchen', 'office', 'saved')}
        designer.click('.dialog [data-close]')
    assert widths == {1060}


def test_templates_replace_the_wizard(editor):  # noqa: F811
    assert editor.locator('#tabs [data-tab="wizard"], a[href*="#wizard"]').count() == 0
    editor.keyboard.press('Control+k')
    editor.wait_for_selector('.palette #palQ:focus')
    editor.keyboard.type('>new')
    editor.wait_for_selector('.res.cmd')
    assert editor.locator('.res.cmd b').first.inner_text() == 'New label'
    editor.fill('#palQ', '>wizard')
    editor.wait_for_selector('#palRes p.muted:has-text("Nothing found")')
    assert editor.locator('.res.cmd').count() == 0


def test_fill_in_and_print_without_leaving_the_gallery(editor):  # noqa: F811
    save_new(editor, 'Gallery jar', 'Jar [What]')
    open_saved(editor, 'Gallery jar')
    assert editor.inner_text('#tplPrint') == 'Fill in and print'
    editor.fill('#tplFields [data-blank="What"]', 'Peas')
    with editor.expect_request('**/api/print') as request:
        editor.press('#tplFields [data-blank="What"]', 'Enter')
    fields = sent(request.value)
    assert json.loads(fields['blanks'])['What'] == 'Peas'
    # Its message offers no picture, none is kept
    assert 'picture' not in fields
    # Still in the gallery, the blank empty for the next one
    blank_is(editor, 'What', '')
    assert editor.locator('.tpl').is_visible()
    # Opened in the editor from there
    editor.click('#tplOpen')
    editor.wait_for_selector('.tpl', state='detached')
    assert editor.evaluate('() => labelEditor.S.edit.title') == 'Gallery jar'


def test_the_text_typed_goes_into_the_templates(editor):  # noqa: F811
    editor.click('#tabs [data-tab="templates"]')
    editor.fill('#tplText', 'Chili')
    editor.wait_for_selector('.tpl-nav [data-cat="typed"].on')
    editor.wait_for_selector('.thumb:has-text("Big and simple")')
    editor.wait_for_function("() => document.querySelector('.tpl-grid .thumb img').src.startsWith('blob:')")
    editor.click('.thumb:has-text("Big and simple")')
    with editor.expect_request('**/api/print') as request:
        editor.click('#tplPrint')
    assert json.loads(sent(request.value)['text'])[0]['text'] == 'Chili'


def test_ctrl_enter_in_the_text_prints_the_first_look(editor):  # noqa: F811
    editor.click('#tabs [data-tab="templates"]')
    editor.fill('#tplText', 'Tomato soup')
    editor.wait_for_selector('.thumb:has-text("Big and simple")')
    with editor.expect_request('**/api/print') as request:
        editor.press('#tplText', 'Control+Enter')
    text = json.loads(sent(request.value)['text'])
    assert [(line['text'], line['size']) for line in text] == [('Tomato soup', '84')]
    assert 'picture' not in sent(request.value)
    editor.wait_for_selector('#toast:has-text("Printed 1 label")')
    assert editor.locator('#toast button').count() == 0
    # The text stays for another look, the gallery open
    assert editor.input_value('#tplText') == 'Tomato soup'
    # A blank is asked for first
    editor.fill('#tplText', 'Box [Number]')
    editor.wait_for_selector('.thumb:has-text("Big and simple")')
    editor.press('#tplText', 'Control+Enter')
    editor.wait_for_selector('#tplFields input[data-blank="Number"]:focus', timeout=5000)
    assert editor.evaluate('() => labelEditor.S.history.length') == 1


def open_paused(page):
    """Templates open, with the labels saved and printed it reads as it opens,
    and the clock of the page standing: the templates are drawn for the text
    typed only once the test lets time pass."""
    with page.expect_response('**/api/repository/list') as saved, page.expect_response('**/api/history?*') as printed:
        page.click('#tabs [data-tab="templates"]')
    saved.value.finished()
    printed.value.finished()
    page.clock.install()
    pause(page)


def test_templates_closed_before_the_text_goes_into_the_label_shown(editor):  # noqa: F811
    errors = []
    editor.on('pageerror', lambda error: errors.append(str(error)))
    name = f'Gallery spices {time.time_ns()}'
    save_new(editor, name, 'Spices')
    open_paused(editor)
    pick_saved(editor, name)
    assert editor.inner_text('#tplPrint') == 'Print'
    editor.fill('#tplText', 'Box [Number]')
    editor.keyboard.press('Escape')
    editor.wait_for_selector('.tpl', state='detached')
    editor.clock.run_for(300)
    editor.wait_for_timeout(200)
    assert errors == []
    assert editor.locator('#tplDetail, #tplFields').count() == 0


def test_templates_closed_while_a_label_loads(editor):  # noqa: F811
    errors = []
    editor.on('pageerror', lambda error: errors.append(str(error)))
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What]')
    file = editor.evaluate('() => labelEditor.S.edit.origin.id')
    held = []
    editor.route('**/api/repository/load?*', lambda route: held.append(route))
    editor.click('#tabs [data-tab="templates"]')
    pick_saved(editor, name, loaded=False)
    editor.wait_for_selector('#tplDetail:has-text("Loading...")')
    # Asked of the server, not taken from what was loaded before
    assert any(parse_qs(urlparse(route.request.url).query)['name'] == [file] for route in held)
    editor.keyboard.press('Escape')
    editor.wait_for_selector('.tpl', state='detached')
    for route in held:
        route.continue_()
    editor.wait_for_timeout(300)
    assert errors == []
    assert editor.locator('#tplDetail, #tplFields').count() == 0


def test_a_blank_the_text_brings_in_keeps_what_was_set_in_it(editor):  # noqa: F811
    name = f'Gallery spices {time.time_ns()}'
    save_new(editor, name, 'Spices')
    open_paused(editor)
    pick_saved(editor, name)
    assert editor.inner_text('#tplPrint') == 'Print'
    editor.fill('#tplText', 'Box [Number]')
    editor.clock.run_for(300)
    editor.fill('#tplFields input[data-blank="Number"]', '7')
    editor.fill('#tplText', 'Box [Number] large')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplNav [data-cat="typed"]')
    assert editor.input_value('#tplFields input[data-blank="Number"]') == '7'


def test_a_look_stays_as_it_is_while_the_text_is_cleared(editor):  # noqa: F811
    open_paused(editor)
    editor.fill('#tplText', 'Box [Number]')
    editor.press('#tplText', 'Control+Enter')
    editor.fill('#tplFields input[data-blank="Number"]', '7')
    editor.fill('#tplCopies', '3')
    editor.fill('#tplText', '')
    editor.clock.run_for(300)
    assert editor.input_value('#tplFields input[data-blank="Number"]') == '7'
    assert editor.input_value('#tplCopies') == '3'
    editor.fill('#tplText', 'Jar [Number]')
    editor.clock.run_for(300)
    with editor.expect_request('**/api/print') as request:
        editor.click('#tplPrint')
    fields = sent(request.value)
    assert [line['text'] for line in json.loads(fields['text'])] == ['Jar {{blank:Number}}']
    assert json.loads(fields['blanks']) == {'Number': '7'} and fields['print_count'] == '3'


def filled_from_the_address(page, what):
    """A saved label 'Jar [What]' opened by #fill with What, the clock of the
    page standing once it shows."""
    name = f'Gallery jar {time.time_ns()}'
    save_new(page, name, 'Jar [What]')
    file = page.evaluate('() => labelEditor.S.edit.origin.id')
    page.evaluate('([f, w]) => { location.hash = `#fill/${encodeURIComponent(f)}?What=${encodeURIComponent(w)}`; }', [file, what])
    blank_is(page, 'What', what)
    page.clock.install()
    pause(page)


def test_blanks_given_by_the_address_stay_as_the_text_changes(editor):  # noqa: F811
    filled_from_the_address(editor, 'Chili')
    editor.fill('#tplText', 'Pepper')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplNav [data-cat="typed"]')
    assert editor.input_value('#tplFields input[data-blank="What"]') == 'Chili'


def test_a_blank_emptied_after_printing_does_not_get_its_value_back(editor):  # noqa: F811
    filled_from_the_address(editor, 'Chili')
    editor.click('#tplPrint')
    blank_is(editor, 'What', '')
    editor.fill('#tplText', 'Pepper')
    editor.clock.run_for(300)
    blank_is(editor, 'What', 'Pepper')
    editor.fill('#tplText', '')
    editor.clock.run_for(300)
    blank_is(editor, 'What', '')


def test_ctrl_enter_right_after_typing_keeps_the_blank_asked_for(editor):  # noqa: F811
    open_paused(editor)
    editor.fill('#tplText', 'Box [Number]')
    editor.press('#tplText', 'Control+Enter')
    editor.wait_for_selector('#tplFields input[data-blank="Number"]:focus')
    editor.eval_on_selector('#tplFields input[data-blank="Number"]', 'e => { e.dataset.kept = "1"; }')
    # The templates are drawn for the text, the blank is not drawn again
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplNav [data-cat="typed"]')
    assert editor.evaluate('() => document.activeElement.dataset.kept') == '1'
    assert editor.evaluate('() => labelEditor.S.history.length') == 0


def test_a_label_chosen_right_after_typing_keeps_its_blank_as_filled(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What]')
    open_paused(editor)
    editor.click('.tpl-nav [data-cat="saved"]')
    editor.wait_for_selector(thumb(name))
    editor.fill('#tplText', 'Chili')
    editor.click(thumb(name))
    wait_loaded(editor, name)
    assert editor.input_value('#tplFields input[data-blank="What"]') == 'Chili'
    editor.fill('#tplFields input[data-blank="What"]', 'Chili, hot')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplNav [data-cat="typed"]')
    assert editor.input_value('#tplFields input[data-blank="What"]') == 'Chili, hot'
    assert editor.evaluate('() => document.activeElement.dataset.blank') == 'What'


def test_a_blank_filled_in_right_after_typing_keeps_what_was_typed_into_it(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What]')
    open_paused(editor)
    pick_saved(editor, name)
    # Chosen before the typing, filled in before the templates are drawn for it
    editor.fill('#tplText', 'Chili')
    editor.fill('#tplFields input[data-blank="What"]', 'hot')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplNav [data-cat="typed"]')
    assert editor.input_value('#tplFields input[data-blank="What"]') == 'hot'
    assert editor.evaluate('() => document.activeElement.dataset.blank') == 'What'


def test_a_label_is_drawn_again_for_the_text_while_a_button_of_it_has_the_focus(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What]')
    open_paused(editor)
    pick_saved(editor, name)
    editor.click('#tplDetail [data-cp="1"]')
    editor.fill('#tplText', 'Jar')
    editor.focus('#tplDetail [data-cp="1"]')
    editor.clock.run_for(300)
    blank_is(editor, 'What', 'Jar')
    # Still marked in the templates drawn for the text, which has its name
    editor.wait_for_selector(f'{thumb(name)}.sel')


def test_blanks_filled_from_the_text_follow_it_and_are_not_kept(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What] [Where]')
    open_paused(editor)
    pick_saved(editor, name)
    editor.fill('#tplText', 'Chili\nhot')
    editor.clock.run_for(300)
    blank_is(editor, 'Where', 'hot')
    editor.fill('#tplText', 'Chili')
    editor.clock.run_for(300)
    blank_is(editor, 'Where', '')
    assert editor.input_value('#tplFields input[data-blank="What"]') == 'Chili'


def test_blanks_set_by_hand_stay_as_the_text_changes(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What] [Where]')
    open_paused(editor)
    pick_saved(editor, name)
    editor.fill('#tplFields input[data-blank="Where"]', 'Shelf 3')
    editor.fill('#tplText', 'Chili\nhot')
    editor.clock.run_for(300)
    blank_is(editor, 'What', 'Chili')
    assert editor.input_value('#tplFields input[data-blank="Where"]') == 'Shelf 3'


def test_the_text_typed_passes_over_a_blank_set_by_hand(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What] [Where]')
    open_paused(editor)
    pick_saved(editor, name)
    editor.fill('#tplFields input[data-blank="What"]', 'Chili')
    editor.fill('#tplText', 'Shelf 3')
    editor.clock.run_for(300)
    blank_is(editor, 'Where', 'Shelf 3')
    assert editor.input_value('#tplFields input[data-blank="What"]') == 'Chili'


def test_text_typed_while_a_label_loads_fills_its_blanks(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What] [Where]')
    # The label loads only once the test lets it, whenever it is asked for
    editor.evaluate("""() => {
        const fetched = window.fetch.bind(window);
        const gate = new Promise(open => { window.openLoad = open; });
        window.fetch = (url, opts) => String(url).includes('/repository/load') ? gate.then(() => fetched(url, opts)) : fetched(url, opts);
    }""")
    open_paused(editor)
    pick_saved(editor, name, loaded=False)
    editor.wait_for_selector('#tplDetail:has-text("Loading...")')
    editor.fill('#tplText', 'Chili\nhot')
    editor.clock.run_for(300)
    assert editor.locator('#tplDetail:has-text("Loading...")').count() == 1
    asked = []
    editor.on('request', lambda request: asked.append(request) if '/api/preview' in request.url else None)
    editor.evaluate('() => openLoad()')
    wait_loaded(editor, name)
    assert editor.input_value('#tplFields input[data-blank="What"]') == 'Chili'
    assert editor.input_value('#tplFields input[data-blank="Where"]') == 'hot'
    # Its own preview shows the text: a picture drawn with these blanks,
    # which thumbnails of other labels may ask for as well
    editor.wait_for_function("() => document.querySelector('#tplShot')?.src")
    shown = bytes(editor.evaluate("async () => [...new Uint8Array(await (await fetch(document.querySelector('#tplShot').src)).arrayBuffer())]"))
    typed = [r for r in asked if parse_qs(r.post_data or '').get('blanks') == ['{"What":"Chili","Where":"hot"}']]
    assert shown in [urlopen(Request(r.url, data=r.post_data_buffer, headers={'Content-Type': r.headers['content-type']}), timeout=30).read() for r in typed]


def test_a_blank_emptied_after_printing_follows_the_text_again(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What]')
    open_paused(editor)
    pick_saved(editor, name)
    editor.fill('#tplText', 'Chili')
    editor.clock.run_for(300)
    blank_is(editor, 'What', 'Chili')
    editor.click('#tplPrint')
    # Emptied for the next one
    blank_is(editor, 'What', '')
    editor.fill('#tplText', 'Pepper')
    editor.clock.run_for(300)
    blank_is(editor, 'What', 'Pepper')


def test_the_copies_being_typed_stay_while_the_text_is_typed(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What]')
    open_paused(editor)
    pick_saved(editor, name)
    editor.fill('#tplText', 'Jar')
    editor.fill('#tplCopies', '3')
    editor.clock.run_for(300)
    # The label follows the text all the same
    blank_is(editor, 'What', 'Jar')
    assert editor.input_value('#tplCopies') == '3'
    assert editor.evaluate('() => document.activeElement.id') == 'tplCopies'


def test_copies_set_with_their_buttons_stay_while_the_text_is_typed(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What]')
    open_paused(editor)
    pick_saved(editor, name)
    editor.click('#tplDetail [data-cp="1"]')
    editor.click('#tplDetail [data-cp="1"]')
    editor.fill('#tplText', 'Jar')
    editor.clock.run_for(300)
    blank_is(editor, 'What', 'Jar')
    assert editor.input_value('#tplCopies') == '3'


def test_a_look_chosen_from_the_templates_of_the_text_before_shows_the_text_now(editor):  # noqa: F811
    open_paused(editor)
    editor.fill('#tplText', 'Box')
    editor.clock.run_for(300)
    editor.wait_for_selector('.thumb:has-text("Big and simple")')
    # Chosen before the templates are drawn for the text typed since
    editor.fill('#tplText', 'Box 2')
    editor.click('.thumb:has-text("Big and simple")')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplPrint')
    with editor.expect_request('**/api/print') as request:
        editor.click('#tplPrint')
    assert json.loads(sent(request.value)['text'])[0]['text'] == 'Box 2'


def test_a_blank_typed_into_a_label_without_blanks_gets_its_field(editor):  # noqa: F811
    name = f'Gallery spices {time.time_ns()}'
    save_new(editor, name, 'Spices')
    open_paused(editor)
    pick_saved(editor, name)
    assert editor.inner_text('#tplPrint') == 'Print'
    editor.fill('#tplText', 'Box [Number]')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplFields input[data-blank="Number"]')
    assert editor.inner_text('#tplPrint') == 'Fill in and print'
    editor.fill('#tplText', 'Box')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplFields', state='hidden')
    assert editor.inner_text('#tplPrint') == 'Print'


def test_a_look_chosen_before_its_text_was_drawn_shows_the_text_also_while_filled_in(editor):  # noqa: F811
    open_paused(editor)
    editor.fill('#tplText', 'Box [Number]')
    editor.clock.run_for(300)
    editor.wait_for_selector('.thumb:has-text("Big and simple")')
    editor.fill('#tplText', 'Box [Number] 2')
    editor.click('.thumb:has-text("Big and simple")')
    editor.fill('#tplFields input[data-blank="Number"]', '7')
    editor.clock.run_for(300)
    with editor.expect_request('**/api/print') as request:
        editor.click('#tplPrint')
    assert [line['text'] for line in json.loads(sent(request.value)['text'])] == ['Box {{blank:Number}} 2']


def test_a_look_drawn_again_sends_only_its_own_blanks(editor):  # noqa: F811
    open_paused(editor)
    editor.fill('#tplText', 'Box [Number]')
    editor.press('#tplText', 'Control+Enter')
    editor.fill('#tplFields input[data-blank="Number"]', '7')
    editor.fill('#tplText', 'Jar [Size]')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplFields input[data-blank="Size"]')
    editor.fill('#tplFields input[data-blank="Size"]', 'L')
    with editor.expect_request('**/api/print') as request:
        editor.click('#tplPrint')
    assert json.loads(sent(request.value)['blanks']) == {'Size': 'L'}


def test_a_label_opened_again_starts_from_its_defaults(editor):  # noqa: F811
    name = f'Gallery jar {time.time_ns()}'
    save_new(editor, name, 'Jar [What]')
    open_saved(editor, name)
    editor.fill('#tplFields input[data-blank="What"]', 'Chili')
    editor.click('#tplDetail [data-unsel]')
    editor.click(thumb(name))
    wait_loaded(editor, name)
    assert editor.input_value('#tplFields input[data-blank="What"]') == ''


def test_a_look_drawn_again_is_the_one_of_the_text_typed_now(editor):  # noqa: F811
    open_paused(editor)
    editor.fill('#tplText', 'Box [Number]')
    editor.press('#tplText', 'Control+Enter')
    editor.fill('#tplFields input[data-blank="Number"]', '7')
    editor.fill('#tplText', 'Jar [Number]')
    editor.clock.run_for(300)
    editor.wait_for_selector('#tplFields input[data-blank="Number"]')
    assert editor.input_value('#tplFields input[data-blank="Number"]') == '7'
    with editor.expect_request('**/api/print') as request:
        editor.click('#tplPrint')
    assert json.loads(sent(request.value)['text'])[0]['text'] == 'Jar {{blank:Number}}'


def test_tags_and_removing_a_saved_label_with_undo(editor):  # noqa: F811
    save_new(editor, 'Gallery spices', 'Spices')
    open_saved(editor, 'Gallery spices')
    editor.click('#tplTags')
    editor.fill('#tplTagsIn', 'Kitchen')
    editor.click('#tplTagsForm [type="submit"]')
    editor.wait_for_selector('.tpl-nav [data-cat="tag:Kitchen"]')
    editor.click(thumb('Gallery spices'))
    editor.click('#tplRemove')
    editor.wait_for_function('() => !labelEditor.S.saved.some(s => s.title === "Gallery spices")')
    editor.click('#toast .tbtn:text-is("Undo")')
    editor.wait_for_function('() => labelEditor.S.saved.some(s => s.title === "Gallery spices" && s.tags.includes("Kitchen"))')


def test_use_from_anywhere_and_the_links_to_the_gallery(editor, server):  # noqa: F811
    save_new(editor, 'Gallery box', 'Box [What]')
    name = editor.evaluate('() => labelEditor.S.edit.origin.id')
    open_saved(editor, 'Gallery box')
    editor.click('#tplLinks')
    link = editor.input_value('#tplLink')
    assert link.endswith(f'/labeldesigner/#fill/{name}?What=Chili')
    editor.wait_for_function("() => document.querySelector('#tplSticker').src.startsWith('blob:')")
    # Named, its first line says nothing of it
    with editor.expect_request('**/api/print') as request:
        editor.click('#tplPrintSticker')
    assert sent(request.value)['title'] == 'Gallery box sticker'
    editor.wait_for_selector('#toast:has-text("Printed the sticker")')
    # The link opens the label in the gallery, its blank filled in
    editor.goto(f'{server}/labeldesigner/#fill/{name}?What=Beans')
    editor.wait_for_selector('#tplFields [data-blank="What"]')
    assert editor.input_value('#tplFields [data-blank="What"]') == 'Beans'
    editor.goto(f'{server}/labeldesigner/#templates/all')
    editor.wait_for_selector('.tpl-nav [data-cat="all"].on')
    editor.keyboard.press('Escape')
    editor.wait_for_function("() => location.hash === '#edit'")


def test_new_asks_before_a_label_with_changes_goes(editor):  # noqa: F811
    type_label(editor, 'Shelf 3')
    editor.click('#newLabel')
    editor.wait_for_selector('.dialog:has-text("Start a new label?")')
    editor.click('.dialog [data-close]')
    assert editor.evaluate('() => labelEditor.S.edit.design.text[0].text') == 'Shelf 3'
    # Saved first, then the new label starts
    editor.click('#newLabel')
    editor.click('#newSave')
    editor.fill('#saveName', 'Gallery shelf')
    editor.click('#saveGo')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === "" && labelEditor.S.saved.some(s => s.title === "Gallery shelf")')
    # Discarded
    type_label(editor, 'Shelf 4')
    editor.click('#newLabel')
    editor.click('#newDiscard')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === ""')
    # A saved label without changes goes without a question
    open_saved(editor, 'Gallery shelf')
    editor.click('#tplOpen')
    editor.wait_for_function('() => labelEditor.S.edit.title === "Gallery shelf"')
    wait_for_preview(editor)
    editor.click('#newLabel')
    editor.wait_for_function('() => labelEditor.S.edit.title === "New label"')
    assert editor.locator('.dialog').count() == 0


def test_undo_and_redo_are_in_the_field_bar_and_save_has_its_icon(editor):  # noqa: F811
    assert editor.locator('.top #undo, .top #redo').count() == 0
    assert editor.locator('.cbar #undo').count() == 1 and editor.locator('.cbar #redo').count() == 1
    type_label(editor, 'Shelf 3')
    editor.wait_for_function("() => document.querySelector('#undo .n') && !document.querySelector('#undo .n').hidden")
    editor.click('#undo')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === ""')
    editor.click('#redo')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === "Shelf 3"')
    assert editor.get_attribute('#save use', 'href') == '#i-save'
    assert editor.locator('use[href="#i-bookmark"]').count() == 0


def search_and_open(page, title):
    page.keyboard.press('Control+k')
    page.wait_for_selector('.palette #palQ:focus')
    page.keyboard.type(title)
    page.click(f'#palRes .res:has-text("{title}")')


def open_another(page, way, title):
    """Opens the label title, a saved one, the way given."""
    if way == 'search':
        search_and_open(page, title)
    elif way == 'templates':
        open_saved(page, title)
        page.click('#tplOpen')
    elif way == 'printed':
        page.click('#tabs [data-tab="settings"]')
        page.click('.set-nav [data-part="printed"]')
        # Listed by its first line as printed
        page.click('#setHist .set-hrow:has-text("Other label") >> nth=0 >> [data-open]')
    else:
        page.click('#tabs [data-tab="settings"]')
        page.click('.set-nav [data-part="connections"]')
        page.click('[data-tpl] >> nth=0')


@pytest.mark.parametrize('way', ['search', 'templates', 'printed', 'connections'])
def test_opening_another_label_asks_before_a_label_with_changes_goes(editor, way):  # noqa: F811
    title = f'Gallery other {way}'
    save_new(editor, title, 'Other label')
    if way == 'printed':
        with editor.expect_request('**/api/print'):
            editor.click('#print')
        editor.wait_for_function("() => labelEditor.S.history.every(h => h.state !== 'printing')")
    editor.click('#newLabel')
    type_label(editor, 'My unsaved work')
    open_another(editor, way, title)
    editor.wait_for_selector('.dialog[role="alertdialog"]:has-text("has changes that are not saved")')
    editor.click('.dialog [data-close]')
    assert editor.evaluate('() => [labelEditor.S.edit.title, labelEditor.S.edit.design.text[0].text]') == ['New label', 'My unsaved work']
    open_another(editor, way, title)
    editor.click('#newDiscard')
    editor.wait_for_function('() => labelEditor.S.edit.title !== "New label"')
    editor.wait_for_selector('#field .ln')
    assert editor.evaluate('() => labelEditor.S.edit.design.text[0].text') != 'My unsaved work'


def test_opening_another_label_saves_the_changes_first_when_asked(editor):  # noqa: F811
    save_new(editor, 'Gallery first', 'First label')
    editor.click('#newLabel')
    type_label(editor, 'Second label')
    search_and_open(editor, 'Gallery first')
    editor.click('#newSave')
    editor.fill('#saveName', 'Gallery second')
    editor.click('#saveGo')
    editor.wait_for_function('() => labelEditor.S.edit.title === "Gallery first" && labelEditor.S.saved.some(s => s.title === "Gallery second")')
    # Unchanged, the next one opens without a question
    search_and_open(editor, 'Gallery second')
    editor.wait_for_function('() => labelEditor.S.edit.title === "Gallery second"')
    assert editor.locator('.dialog').count() == 0


def saved_elsewhere(page, server, app, text, replace, later):
    """Saves "Gallery fresh" as another browser does, later than before."""
    page.request.post(server + '/labeldesigner/api/repository/save', headers={'Content-Type': 'application/json'},
                      data=json.dumps({'name': 'Gallery_fresh.json', 'title': 'Gallery fresh', 'label_size': '62', 'replace': replace,
                                       'text': [{'text': text, 'size': '40', 'font': 'DejaVu Sans,Book', 'align': 'center'}]}))
    # The server tells changes by the second they were saved in
    when = time.time() + later
    os.utime(os.path.join(app.config['LABEL_REPOSITORY_DIR'], 'Gallery_fresh.json'), (when, when))


def server_text(page, server):
    text = page.request.get(server + '/labeldesigner/api/repository/load?name=Gallery_fresh.json').json()['text']
    return (json.loads(text) if isinstance(text, str) else text)[0]['text']


def test_a_saved_label_opens_as_saved_last_and_is_not_replaced_unasked(editor, server, app):  # noqa: F811
    saved_elsewhere(editor, server, app, 'Version one', False, 0)
    search_and_open(editor, 'Gallery fresh')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === "Version one"')
    # Saved again in another browser: opened as it is now, from the search
    # and from Templates
    saved_elsewhere(editor, server, app, 'Version two', True, 100)
    editor.click('#newLabel')
    search_and_open(editor, 'Gallery fresh')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === "Version two"')
    saved_elsewhere(editor, server, app, 'Version three', True, 200)
    editor.click('#newLabel')
    open_saved(editor, 'Gallery fresh')
    editor.click('#tplOpen')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === "Version three"')
    # Changed here while another browser saved it again: saving asks
    editor.click('#field .ln >> nth=0')
    editor.keyboard.press('End')
    editor.keyboard.type(' here')
    saved_elsewhere(editor, server, app, 'Version four', True, 300)
    editor.click('#save')
    editor.wait_for_selector('.dialog:has-text("Replace the newer version?")')
    editor.click('.dialog [data-close]')
    assert server_text(editor, server) == 'Version four'
    editor.click('#save')
    editor.click('#saveOver')
    editor.wait_for_selector('#toast:has-text("Saved \\"Gallery fresh\\"")')
    assert server_text(editor, server) == 'Version three here'
    # Saved here last, it is saved again without a question
    editor.keyboard.type('!')
    with editor.expect_request('**/api/repository/save'):
        editor.click('#save')
    assert editor.locator('.dialog').count() == 0


def test_a_server_that_cannot_be_reached_is_said_so(editor):  # noqa: F811
    unreachable = 'The label designer could not be reached'
    save_new(editor, 'Gallery offline', 'Offline')
    editor.click('#newLabel')
    type_label(editor, 'Not saved')
    editor.route('**/api/repository/save', lambda route: route.abort())
    editor.click('#save')
    editor.fill('#saveName', 'Gallery not saved')
    editor.click('#saveGo')
    editor.wait_for_selector(f'#saveErr:has-text("{unreachable}")')
    editor.keyboard.press('Escape')
    editor.route('**/api/repository/load*', lambda route: route.abort())
    search_and_open(editor, 'Gallery offline')
    editor.wait_for_selector(f'#toast:has-text("{unreachable}")')
    editor.unroute('**/api/repository/load*')
    open_saved(editor, 'Gallery offline')
    editor.route('**/api/repository/tags', lambda route: route.abort())
    editor.click('#tplTags')
    editor.click('#tplTagsForm [type="submit"]')
    editor.wait_for_selector(f'#toast:has-text("{unreachable}")')
    editor.route('**/api/repository/delete', lambda route: route.abort())
    editor.click('#tplRemove')
    editor.wait_for_selector(f'#toast:has-text("{unreachable}")')
    # Removed, its Undo is not reached
    editor.unroute('**/api/repository/delete')
    editor.click('#tplRemove')
    editor.wait_for_selector('#toast:has-text("Removed")')
    editor.click('#toast .tbtn:text-is("Undo")')
    editor.wait_for_selector(f'#toast:has-text("{unreachable}")')


def undo_count(page):
    """The steps the Undo button counts, 0 where it shows none."""
    return page.evaluate("() => { const n = document.querySelector('#undo .n'); return n && !n.hidden ? +n.textContent : 0; }")


def reload(page):
    page.reload()
    page.wait_for_selector('#field .ln')
    wait_for_preview(page)


def test_the_steps_to_undo_are_kept_for_the_next_visit(editor):  # noqa: F811
    type_label(editor, 'Shelf 3')
    editor.click('#ltb [data-underline]')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].underline === true')
    editor.click('#ltb [data-align]')
    editor.wait_for_function("() => +document.querySelector('#undo .n').textContent === 3")
    reload(editor)
    assert undo_count(editor) == 3
    for _ in range(3):
        editor.click('#undo')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === ""')
    assert editor.is_disabled('#undo')
    for _ in range(3):
        editor.click('#redo')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].text === "Shelf 3" && labelEditor.S.edit.design.text[0].underline === true')
    assert editor.is_disabled('#redo')
    # Undone steps can be redone after a visit too
    editor.click('#undo')
    reload(editor)
    assert editor.is_enabled('#redo') and undo_count(editor) == 2
    # Another label has its own steps, those of the one before go with it
    editor.click('#newLabel')
    editor.click('#newDiscard')
    assert undo_count(editor) == 0
    reload(editor)
    assert undo_count(editor) == 0 and editor.is_disabled('#redo')


def test_same_images_keep_their_names_for_the_next_visit_and_undo(editor):  # noqa: F811
    same = png(160, 90)
    changed_preview(editor, lambda: editor.set_input_files('#imageFile', files=[
        {'name': 'one.png', 'mimeType': 'image/png', 'buffer': same},
        {'name': 'copy.png', 'mimeType': 'image/png', 'buffer': same}]))
    names = '() => [labelEditor.S.edit.design.image.name, ...labelEditor.S.edit.design.more_images.map(f => f.name)]'
    reload(editor)
    assert editor.evaluate(names) == ['one.png', 'copy.png']
    editor.click('#picks .pk[data-part="image"]')
    editor.click('#ltb [data-turn]')
    editor.wait_for_function("() => labelEditor.S.edit.design.image_rotation === '90'")
    editor.click('#undo')
    editor.wait_for_function("() => labelEditor.S.edit.design.image_rotation === '0'")
    assert editor.evaluate(names) == ['one.png', 'copy.png']
    # The same images each time, not copies to be keyed again
    editor.evaluate('() => { window.kept = [labelEditor.S.edit.design.image, ...labelEditor.S.edit.design.more_images]; }')
    editor.click('#redo')
    editor.wait_for_function("() => labelEditor.S.edit.design.image_rotation === '90'")
    editor.click('#undo')
    editor.wait_for_function("() => labelEditor.S.edit.design.image_rotation === '0'")
    assert editor.evaluate('() => [labelEditor.S.edit.design.image, ...labelEditor.S.edit.design.more_images].map((im, i) => im === window.kept[i])') == [True, True]


def test_the_steps_of_a_label_with_an_image_keep_the_image_once(editor):  # noqa: F811
    type_label(editor, 'Jar')
    changed_preview(editor, lambda: editor.set_input_files('#imageFile', files=[{'name': 'jar.png', 'mimeType': 'image/png', 'buffer': png(160, 90)}]))
    editor.click('#picks .pk[data-i="0"]')
    editor.click('#ltb [data-underline]')
    editor.wait_for_function("() => +document.querySelector('#undo .n').textContent === 3")
    reload(editor)
    assert undo_count(editor) == 3
    data = editor.evaluate('() => labelEditor.S.edit.design.image.data')
    # Kept once, by the draft, not with each step
    assert editor.evaluate('data => Object.keys(localStorage).reduce((n, k) => n + localStorage.getItem(k).split(data).length - 1, 0)', data) == 1
    editor.click('#undo')
    editor.click('#undo')
    editor.wait_for_function('() => !labelEditor.S.edit.design.image')
    # Gone from the draft, its steps keep it
    reload(editor)
    editor.click('#redo')
    editor.wait_for_function('data => labelEditor.S.edit.design.image && labelEditor.S.edit.design.image.data === data', arg=data)


def test_the_last_steps_are_kept_up_to_a_size(editor):  # noqa: F811
    type_label(editor, 'Shelf 3')
    for _ in range(55):
        editor.click('#ltb [data-align]')
    editor.wait_for_function("() => +document.querySelector('#undo .n').textContent === 56")
    reload(editor)
    assert undo_count(editor) == 50
    # Large steps: fewer of them, the newest
    editor.evaluate("() => { labelEditor.S.edit.design.text[0].text = 'x'.repeat(40000); }")
    for _ in range(12):
        editor.click('#ltb [data-align]')
    editor.wait_for_function("() => +document.querySelector('#undo .n').textContent === 63")
    reload(editor)
    assert 0 < undo_count(editor) < 12
    editor.click('#undo')
    assert editor.evaluate('() => labelEditor.S.edit.design.text[0].text.length') == 40000


def test_steps_the_browser_has_no_room_for_stay_until_the_page_is_left(editor):  # noqa: F811
    editor.evaluate("""() => {
        const original = Storage.prototype.setItem;
        Storage.prototype.setItem = function (key, value) {
            if (key.includes('history')) throw new DOMException('The quota has been exceeded.', 'QuotaExceededError');
            return original.call(this, key, value);
        };
    }""")
    type_label(editor, 'Shelf 3')
    editor.click('#ltb [data-underline]')
    editor.wait_for_function("() => +document.querySelector('#undo .n').textContent === 2")
    editor.click('#undo')
    editor.wait_for_function('() => !labelEditor.S.edit.design.text[0].underline')
    assert editor.locator('#toast:visible').count() == 0
    reload(editor)
    assert editor.evaluate('() => labelEditor.S.edit.design.text[0].text') == 'Shelf 3'
    assert undo_count(editor) == 0


def print_jar(page, what, copies=1):
    """Prints "Jar [What]" with What filled in, copies of it."""
    type_label(page, 'Jar [What]')
    page.fill('#fill [data-blank="What"]', what)
    for _ in range(copies - 1):
        page.click('.printbtn [data-step="1"]')
    with page.expect_request('**/api/print'):
        page.press('#fill [data-blank="What"]', 'Enter')
    page.wait_for_function("() => labelEditor.S.history.every(h => h.state !== 'printing')")


def test_labels_printed_here_are_a_group_of_templates(editor, server):  # noqa: F811
    clear_printed(server)
    print_jar(editor, 'Peas', copies=2)
    editor.click('#newLabel')
    editor.click('#newDiscard')
    editor.click('#tabs [data-tab="templates"]')
    editor.wait_for_selector('.tpl-nav [data-cat="printed"]:has-text("Printed")')
    editor.click('.tpl-nav [data-cat="printed"]')
    editor.click('.tpl-grid .thumb:has-text("Peas")')
    # With its values and copies, printed again as it was
    editor.wait_for_selector('#tplPrint:has-text("Print again")')
    assert editor.input_value('#tplFields [data-blank="What"]') == 'Peas'
    assert editor.input_value('#tplCopies') == '2'
    with editor.expect_request('**/api/history/*/print') as request:
        editor.click('#tplPrint')
    fields = sent(request.value)
    assert json.loads(fields['blanks'])['What'] == 'Peas' and fields['print_count'] == '2'
    editor.wait_for_selector('#toast:has-text("Printed 2 labels: Jar Peas")')
    # And opened in the editor with them
    editor.click('#tplOpen')
    editor.wait_for_selector('.tpl', state='detached')
    assert editor.evaluate('() => [labelEditor.S.edit.design.text[0].text, labelEditor.S.edit.values.What]') == ['Jar {{blank:What}}', 'Peas']
    editor.goto(editor.url.split('#')[0] + '#templates/printed')
    editor.wait_for_selector('.tpl-nav [data-cat="printed"].on')


def test_values_typed_for_a_label_printed_before_leave_it_as_printed(editor, server):  # noqa: F811
    clear_printed(server)
    print_jar(editor, 'Peas', copies=2)
    editor.click('#newLabel')
    editor.click('#newDiscard')
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="printed"]')
    editor.click('.tpl-grid .thumb:has-text("Peas")')
    editor.fill('#tplFields [data-blank="What"]', 'Soup')
    editor.keyboard.press('Escape')
    editor.wait_for_selector('.tpl', state='detached')
    assert editor.evaluate('() => labelEditor.S.history[0].values') == {'What': 'Peas'}
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="printed"]')
    editor.click('.tpl-grid .thumb:has-text("Peas")')
    editor.wait_for_selector('#tplFields [data-blank="What"]')
    assert editor.input_value('#tplFields [data-blank="What"]') == 'Peas'


def test_a_label_printed_with_the_day_asks_in_the_templates_unless_its_date_is_set(editor, server):  # noqa: F811
    clear_printed(server)
    editor.evaluate("""async () => {
        const core = await import('/static/designer/core.js'), ed = await import('/static/designer/editor.js');
        const design = Object.assign(core.baseDesign('62'), { text: [core.L('Opened {{blank:Day}}', 40)], fields: { Day: { type: 'date' } } });
        ed.openEditor({ title: 'Opened', design, values: {}, origin: null });
    }""")
    wait_for_preview(editor)
    with editor.expect_request('**/api/print'):
        editor.click('#print')
    editor.wait_for_selector('#toast:has-text("Printed 1 label")')
    # Printed on another day, its date comes out otherwise today
    printed_days_ago(editor.evaluate('() => labelEditor.S.history[0].job'), 1)
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="printed"]')
    editor.wait_for_function("() => location.hash === '#templates/printed'")
    editor.click('.tpl-grid .thumb >> nth=0')
    editor.wait_for_selector('#tplFields [data-blank="Day"]')
    # Asked in the panel, the Templates stay
    editor.click('#tplPrint')
    editor.wait_for_selector('#tplAsk:not([hidden])')
    # Under the button it answers, the main answer first, side by side where they fit, else each a line of its own
    assert editor.locator('#tplAsk button').all_inner_texts() == ['Same date', "Today's date", 'Cancel']
    assert 'Print again' not in editor.inner_text('#tplAsk')
    box, same, today = (editor.locator(selector).bounding_box() for selector in ('#tplAsk', '#againSame', '#againNext'))
    assert same['y'] == today['y'] or same['width'] == today['width'] > box['width'] - 40
    editor.click('#againNot')
    editor.wait_for_selector('#tplAsk[hidden]', state='attached')
    editor.click('#tplPrint')
    editor.wait_for_selector('#tplAsk:not([hidden])')
    with editor.expect_request('**/api/history/*/print') as request:
        editor.click('#tplAsk button:text-is("Same date")')
    assert sent(request.value)['as_before'] == '1'
    editor.wait_for_selector('#toast:has-text("Printed 1 label")')
    assert editor.locator('.tpl').count() == 1 and editor.evaluate('() => location.hash') == '#templates/printed'
    # A date set by hand is printed as set, nothing to ask
    editor.fill('#tplFields [data-blank="Day"]', '2026-11-03')
    with editor.expect_request('**/api/history/*/print') as request:
        editor.click('#tplPrint')
    assert json.loads(sent(request.value)['blanks']) == {'Day': '2026-11-03'}
    assert editor.locator('#tplAsk:not([hidden])').count() == 0


def test_a_picture_of_another_program_printed_again_takes_copies(editor, server):  # noqa: F811
    clear_printed(server)
    with urlopen(server + '/labeldesigner/api/homebox', png(200, 100)) as r:
        assert json.load(r)['success']
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="printed"]')
    editor.click('.tpl-grid .thumb >> nth=0')
    editor.wait_for_selector('#tplCopies')
    assert editor.locator('#tplFields, #tplOpen').count() == 0
    editor.click('.tpl-print [data-cp="1"]')
    with editor.expect_request('**/api/history/*/print') as request:
        editor.click('#tplPrint')
    assert sent(request.value)['print_count'] == '2'
    editor.wait_for_selector('#toast:has-text("Printed 2 labels")')


def test_a_label_printed_before_is_printed_again_from_the_search(editor):  # noqa: F811
    type_label(editor, 'Jar [What] [Where]')
    editor.fill('#fill [data-blank="What"]', 'Beans')
    # Saved labels come first in the search, those of other tests must not
    # match it
    editor.fill('#fill [data-blank="Where"]', 'Larder')
    for _ in range(2):
        editor.click('.printbtn [data-step="1"]')
    with editor.expect_request('**/api/print'):
        editor.press('#fill [data-blank="Where"]', 'Enter')
    editor.wait_for_function("() => labelEditor.S.history.every(h => h.state !== 'printing')")
    editor.click('#newLabel')
    editor.click('#newDiscard')
    editor.keyboard.press('Control+k')
    editor.wait_for_selector('.palette #palQ:focus')
    # Found by a value printed besides the one it is named by
    editor.keyboard.type('larder')
    row = editor.locator('#palRes .res.on:has-text("Beans")')
    assert 'Larder' in row.inner_text() and '3 x' in row.inner_text()
    assert 'Enter print again' in editor.inner_text('.pal-foot')
    with editor.expect_request('**/api/print') as request:
        editor.keyboard.press('Enter')
    fields = sent(request.value)
    assert json.loads(fields['blanks']) == {'What': 'Beans', 'Where': 'Larder'} and fields['print_count'] == '3'
    editor.wait_for_selector('#toast:has-text("Printed 3 labels: Jar Beans Larder")')
    # The editor keeps the label it had
    assert editor.evaluate('() => labelEditor.S.edit.design.text[0].text') == ''
    # Enter opens what is not printed before
    editor.keyboard.press('Control+k')
    editor.keyboard.type('todo')
    editor.wait_for_selector('#palRes .res:has-text("TODO List")')
    assert 'Enter open' in editor.inner_text('.pal-foot') and 'print again' not in editor.inner_text('.pal-foot')


def held(page, key, times=5):
    """A key held down: the browser repeats it until it is let go."""
    for _ in range(times):
        page.keyboard.down(key)
    page.keyboard.up(key)


def prints(page) -> list:
    """The print requests the page sends from now on."""
    sent_now = []
    page.on('request', lambda r: sent_now.append(r) if r.url.endswith('/api/print') else None)
    return sent_now


@pytest.mark.parametrize('where', ['fill in', 'ctrl enter', 'templates', 'typed text'])
def test_enter_held_down_prints_once(editor, where):  # noqa: F811
    type_label(editor, 'Jar [What]')
    editor.fill('#fill [data-blank="What"]', 'Peas')
    if where == 'templates':
        editor.click('#save')
        editor.fill('#saveName', f'Gallery held {where}')
        editor.click('#saveGo')
        editor.wait_for_selector('.dialog', state='detached')
        open_saved(editor, f'Gallery held {where}')
        editor.fill('#tplFields [data-blank="What"]', 'Beans')
        editor.focus('#tplFields [data-blank="What"]')
    elif where == 'typed text':
        editor.click('#tabs [data-tab="templates"]')
        editor.fill('#tplText', 'Chili')
        editor.wait_for_selector('.thumb:has-text("Big and simple")')
        editor.focus('#tplText')
    elif where == 'fill in':
        editor.focus('#fill [data-blank="What"]')
    else:
        editor.click('#field')
    sent_now = prints(editor)
    if where in ('ctrl enter', 'typed text'):
        editor.keyboard.down('Control')
        held(editor, 'Enter')
        editor.keyboard.up('Control')
    else:
        held(editor, 'Enter')
    editor.wait_for_function("() => labelEditor.S.history.length && labelEditor.S.history.every(h => h.state !== 'printing')")
    editor.wait_for_timeout(300)
    assert len(sent_now) == 1


# The browser's storage as full as a small quota makes it, all keys together
SMALL_QUOTA = """(limit => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
        let used = 0;
        for (let i = 0; i < this.length; i++) { const k = this.key(i); if (k !== key) used += k.length + this.getItem(k).length; }
        if (used + key.length + String(value).length > limit) throw new DOMException('The quota has been exceeded.', 'QuotaExceededError');
        return original.call(this, key, value);
    };
})(560000)"""


def noise(size, seed) -> bytes:
    """A PNG that does not compress: about size * size bytes."""
    generator = random.Random(seed)
    out = io.BytesIO()
    Image.frombytes('L', (size, size), bytes(generator.getrandbits(8) for _ in range(size * size))).save(out, 'PNG')
    return out.getvalue()


def with_image(page, data, name):
    page.set_input_files('#imageFile', files=[{'name': name, 'mimeType': 'image/png', 'buffer': data}])
    page.wait_for_function('n => labelEditor.S.edit.design.image && labelEditor.S.edit.design.image.name === n', arg=name)
    wait_for_preview(page)
    # Kept for the next visit after a pause
    page.wait_for_timeout(600)


def small_quota(page):
    page.add_init_script(SMALL_QUOTA)
    reload(page)


def test_the_steps_make_room_for_the_image_of_the_label(editor):  # noqa: F811
    small_quota(editor)
    type_label(editor, 'Photo')
    for i, name in enumerate(('a.png', 'b.png', 'c.png')):
        with_image(editor, noise(300, i), name)
    # Too large besides the images of the steps, alone it fits
    with_image(editor, noise(500, 9), 'd.png')
    editor.click('#field .ln >> nth=0')
    editor.keyboard.press('End')
    editor.keyboard.type(' now')
    editor.wait_for_timeout(900)
    steps = undo_count(editor)
    reload(editor)
    assert editor.evaluate('() => labelEditor.S.edit.design.image && labelEditor.S.edit.design.image.name') == 'd.png'
    # No step without a change: each undo changes the label
    assert 0 < undo_count(editor) <= steps
    shown = editor.evaluate('() => JSON.stringify(labelEditor.S.edit.design)')
    editor.click('#undo')
    editor.wait_for_function('s => JSON.stringify(labelEditor.S.edit.design) !== s', arg=shown)


def test_the_steps_make_room_for_the_labels_printed(editor):  # noqa: F811
    small_quota(editor)
    type_label(editor, 'Photo')
    for i, name in enumerate(('a.png', 'b.png', 'c.png')):
        with_image(editor, noise(300, i), name)
    for _ in range(2):
        with editor.expect_request('**/api/print'):
            editor.click('#print')
        editor.wait_for_function("() => labelEditor.S.history.every(h => h.state !== 'printing')")
    # Both printed labels can be printed again with their image
    assert editor.evaluate('() => labelEditor.S.history.map(h => !!h.design.image && !h.noImage)') == [True, True]
    reload(editor)
    assert editor.evaluate('() => labelEditor.S.history.map(h => !!h.design.image && !h.noImage)') == [True, True]
    assert editor.evaluate('() => labelEditor.S.edit.design.image && labelEditor.S.edit.design.image.name') == 'c.png'


def test_images_another_tab_kept_are_kept_again(editor):  # noqa: F811
    other = editor.context.new_page()
    other.goto(editor.url.split('#')[0])
    other.wait_for_selector('#field .ln')
    wait_for_preview(other)
    type_label(editor, 'Jar')
    with_image(editor, png(120, 60), 'a.png')
    with_image(other, png(100, 50), 'b.png')
    # The draft is the one changed last, with its own image
    editor.click('#field .ln >> nth=0')
    editor.keyboard.press('End')
    editor.keyboard.type(' now')
    editor.wait_for_timeout(900)
    other.close()
    reload(editor)
    assert editor.evaluate('() => labelEditor.S.edit.design.image && labelEditor.S.edit.design.image.name') == 'a.png'


@pytest.mark.parametrize('way', ['search', 'printed'])
def test_a_page_started_in_the_settings_asks_before_another_label_replaces_the_draft(editor, way):  # noqa: F811
    if way == 'printed':
        print_jar(editor, 'Peas')
        editor.click('#field .ln >> nth=0')
    else:
        type_label(editor, 'My unsaved draft')
    editor.click('#ltb [data-underline]')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].underline === true")
    editor.wait_for_timeout(600)
    steps = undo_count(editor)
    editor.evaluate("() => { location.hash = 'settings/printed'; }")
    editor.wait_for_selector('#setPart[data-part="printed"]')
    editor.reload()
    editor.wait_for_selector('#setPart[data-part="printed"]')
    if way == 'search':
        editor.keyboard.press('Control+k')
        editor.wait_for_selector('.palette #palQ:focus')
        editor.keyboard.type('todo')
        editor.wait_for_selector('#palRes .res:has-text("TODO List")')
        editor.keyboard.press('Enter')
    else:
        editor.click('#setHist [data-open] >> nth=0')
    editor.wait_for_selector('.dialog[role="alertdialog"]:has-text("has changes that are not saved")')
    editor.click('.dialog [data-close]')
    editor.click('#tabs [data-tab="edit"]')
    editor.wait_for_selector('#field .ln')
    wait_for_preview(editor)
    assert editor.evaluate('() => labelEditor.S.edit.design.text[0].underline') is True
    assert undo_count(editor) == steps


def cards(page) -> list:
    """The templates shown, each with its title and what is under it."""
    page.wait_for_selector('.tpl-grid .thumb')
    return [tuple(card) for card in page.eval_on_selector_all('.tpl-grid .thumb', 'els => els.map(e => [e.querySelector("b").innerText, e.querySelector("small").innerText])')]


def palette(page, text) -> list:
    """The results of the search for text, each with its title and what is under it."""
    page.keyboard.press('Control+k')
    page.keyboard.type(text)
    page.wait_for_selector('#palRes .res')
    return [tuple(row) for row in page.eval_on_selector_all('#palRes .res', 'els => els.map(e => [e.querySelector("b").innerText, e.querySelector("small").innerText])')]


def test_templates_of_several_sizes_tell_their_size(editor):  # noqa: F811
    # A printer that tells no tape: cards of one title are told apart by
    # their size, a template of one size keeps its group
    status_is(editor, {'model': 'QL-810W'})
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="kitchen"]')
    shown = cards(editor)
    titles = [title for title, _ in shown]
    assert dict(shown)['Jar lid'] == 'Kitchen and freezer'
    repeated = [under for title, under in shown if titles.count(title) > 1]
    # Their sizes as they are: no tape told, none is made for another one
    assert repeated and all(' mm' in under and not under.startswith('Made for') for under in repeated)
    assert len(set(shown)) == len(shown)
    # Where the groups are mixed, the group and the size
    editor.click('.tpl-nav [data-cat="all"]')
    addresses = [under for title, under in cards(editor) if title == 'Address']
    assert len(addresses) > 1 and len(set(addresses)) == len(addresses)
    assert all(under.startswith('Address and shipping, ') for under in addresses)
    # As the search tells them, also of one title and size in two groups
    editor.keyboard.press('Escape')
    found = [under for title, under in palette(editor, 'Out of order') if title == 'Out of order']
    assert {'Door signs, 62 mm endless', 'Office and cables, 62 mm endless'} <= set(found) and len(set(found)) == len(found)


def test_templates_that_fit_the_tape_in_two_sizes_tell_them(editor):  # noqa: F811
    # A black and red roll takes the templates of 62 mm tape and of red tape:
    # those tell their size as it is, the others what they were made for
    printer_is(editor, 'QL-800', '62red')
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="hazards"]')
    shown = cards(editor)
    assert len({title for title, _ in shown}) < len(shown) and len(set(shown)) == len(shown)
    health = [under for title, under in shown if title == 'Health hazard']
    fitting = [under for under in health if not under.startswith('Made for ')]
    assert '62 mm endless' in fitting and len(fitting) == 2 and 'Made for 29 mm endless' in health


def test_labels_saved_and_printed_in_several_sizes_tell_them(editor, server):  # noqa: F811
    clear_printed(server)
    print_jar(editor, 'Peas')
    saved = {'Jar_62.json': '62', 'Jar_29.json': '29'}
    try:
        for name, size in saved.items():
            editor.request.post(server + '/labeldesigner/api/repository/save', headers={'Content-Type': 'application/json'},
                                data=json.dumps({'name': name, 'title': 'Jar', 'label_size': size, 'orientation': 'standard', 'tags': ['pantry'],
                                                 'print_type': 'text', 'text': [{'text': 'Jar', 'size': '40', 'font': 'DejaVu Sans,Book'}]}))

        # The label printed, and once more on 29 mm tape where it did not print
        def history(route):
            told = route.fetch().json()
            told['entries'].append(dict(told['entries'][0], id='failed', state='failed', message='The printer could not be reached', label_size='29'))
            route.fulfill(json=told)
        editor.route('**/api/history*', history)
        # The tape told by the printer
        printer_is(editor, 'QL-810W', '62')
        assert editor.evaluate(f'async () => {{ const core = await ({CORE})(); return [core.placed(undefined), core.placed("29")]; }}') == [False, True]
        editor.click('#tabs [data-tab="templates"]')
        editor.click('.tpl-nav [data-cat="saved"]')
        jars = sorted(under for title, under in cards(editor) if title == 'Jar')
        assert [under.split(', saved ')[0] for under in jars] == ['62 mm endless, pantry', 'Made for 29 mm endless, pantry']
        # A label printed tells what it was printed as, one not printed only why
        editor.click('.tpl-nav [data-cat="printed"]')
        peas = sorted(under for title, under in cards(editor) if title == 'Jar Peas')
        assert peas[0].startswith('62 mm endless, 1 x') and peas[1] == 'Not printed: The printer could not be reached'
        assert not any('undefined' in under or 'made for' in under.lower() for under in peas)
    finally:
        editor.unroute('**/api/history*')
        for name in saved:
            editor.request.post(server + '/labeldesigner/api/repository/delete', form={'name': name})


def test_sizes_of_one_name_tell_nothing_apart(editor):  # noqa: F811
    # Sizes of other printers named alike are one size; a third one is told
    told = editor.evaluate(f"""async () => {{
        const core = await ({CORE})();
        const tags = [{{ title: 'Tag', size: 'tspl50x25' }}, {{ title: 'Tag', size: 'zpl50x25' }}], told = core.toldSizes(tags);
        const more = core.toldSizes([...tags, {{ title: 'Tag', size: '62' }}]);
        return [tags.map(told), tags.map(more)];
    }}""")
    assert told[0] == ['', ''] and told[1][0] == told[1][1] != ''


def test_all_templates_tell_the_sizes_of_those_not_shown(editor):  # noqa: F811
    # All shows the first 240: a title tells its size also where its other
    # sizes come later
    status_is(editor, {'model': 'QL-810W'})
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="all"]')
    several = set(editor.evaluate("""() => {
        const sizes = {};
        for (const d of labelEditor.S.demoList.filter(d => d.language === 'en')) (sizes[d.title] = sizes[d.title] || new Set()).add(d.label_size_id);
        return Object.keys(sizes).filter(t => sizes[t].size > 1);
    }"""))
    shown = cards(editor)
    assert len(shown) == 240
    assert all(' mm' in under for title, under in shown if title in several)
