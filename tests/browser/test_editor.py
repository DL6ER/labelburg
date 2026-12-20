"""The label designer at /labeldesigner/: typing a label and printing
it, the toolbar of a line picked on the label, the Advanced card and
opening a saved label."""
import contextlib
import json
import os
from urllib.parse import parse_qs

import pytest

from app.labeldesigner import printer_settings


def wait_for_preview(page):
    """Wait until the stage shows the newest preview and stands still."""
    page.wait_for_function("() => { const b = document.querySelector('#labelbox'); return b && !b.classList.contains('busy') && b.dataset.laid === '1'; }")


def sent(request) -> dict:
    """The fields of a preview request, each with its last value."""
    return {k: v[-1] for k, v in parse_qs(request.post_data or '', keep_blank_values=True).items()}


@pytest.fixture
def editor(browser, server, app):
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


def type_label(page, *lines):
    page.click('#field')
    for i, line in enumerate(lines):
        if i:
            page.keyboard.press('Enter')
        page.keyboard.type(line)
    page.wait_for_function('n => labelEditor.S.edit.design.text.length === n', arg=len(lines))
    wait_for_preview(page)


def changed_preview(page, action):
    """The preview request an action leads to."""
    with page.expect_request(lambda r: r.url.endswith('/api/preview') and r.method == 'POST') as request:
        action()
    wait_for_preview(page)
    return sent(request.value)


def test_type_a_label_and_print_it(editor):
    assert editor.is_disabled('#print')
    type_label(editor, 'Shelf 3', 'spices and herbs')
    assert 'Everything fits' in editor.inner_text('#fits')
    with editor.expect_response('**/api/print') as answer:
        editor.click('#print')
    assert answer.value.ok
    lines = json.loads(sent(answer.value.request)['text'])
    assert [line['text'] for line in lines] == ['Shelf 3', 'spices and herbs']
    # Enter at the end of a line starts a smaller, regular one
    assert int(lines[1]['size']) < int(lines[0]['size'])
    assert 'Bold' in lines[0]['font'] and 'Bold' not in lines[1]['font']
    editor.wait_for_function("() => labelEditor.S.history.length === 1 && labelEditor.S.history[0].state === 'printed'")
    editor.wait_for_selector('#toast:has-text("Printed 1 label")')


def test_each_line_goes_in_the_direction_of_its_text(editor):
    # An Arabic line right to left, the English one after it left to right
    type_label(editor, 'مرحبا', 'Shelf 3')
    directions = editor.eval_on_selector_all('#field .ln', 'lines => lines.map(l => getComputedStyle(l).direction)')
    assert directions == ['rtl', 'ltr']


def test_a_chip_leaves_the_direction_to_the_text_after_it(editor):
    editor.click('#field')
    editor.keyboard.type('[')
    editor.wait_for_selector('.pop-menu')
    editor.keyboard.type('dat')
    editor.keyboard.press('ArrowDown')
    editor.keyboard.press('Enter')
    editor.wait_for_selector('#field .chip.date')
    editor.keyboard.type(' مرحبا')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text.endsWith('ا')")
    assert editor.eval_on_selector('#field .ln', 'l => getComputedStyle(l).direction') == 'rtl'


def test_the_bracket_tip_shows_in_the_card_while_typing(editor):
    # The empty field asks only for the text, an empty line is no typing
    assert editor.evaluate("() => getComputedStyle(document.querySelector('#field .ln'), '::before').content") == '"Type the label text"'
    assert editor.get_attribute('#field', 'aria-describedby') == 'fieldTip'
    assert editor.is_hidden('#fieldTip')
    card = editor.locator('.composer').bounding_box()
    # No row of its own, the card is the field and its buttons
    field, bar = editor.locator('#field').bounding_box(), editor.locator('.cbar').bounding_box()
    assert card['height'] == pytest.approx(field['height'] + bar['height'] + 2, abs=1)
    editor.click('#field')
    editor.keyboard.press('Enter')
    editor.wait_for_function('() => labelEditor.S.edit.design.text.length === 2')
    assert editor.is_hidden('#fieldTip')
    editor.keyboard.press('Backspace')
    type_label(editor, 'Basil')
    assert editor.is_visible('#fieldTip') and editor.inner_text('#fieldTip') == '[ for blanks and dates'
    # It takes the free space between Code and Undo, nothing moves
    tip, bar, code, undo = (editor.locator(s).bounding_box() for s in ('#fieldTip', '.cbar', '#addCode', '#undo'))
    assert bar['y'] <= tip['y'] and tip['y'] + tip['height'] <= bar['y'] + bar['height']
    assert code['x'] + code['width'] <= tip['x'] and tip['x'] + tip['width'] <= undo['x']
    assert editor.locator('.composer').bounding_box()['height'] == card['height']
    # A click on it or the free space around it keeps the field and the caret where it is
    editor.keyboard.press('Home')
    editor.click('#fieldTip')
    editor.click('.tipbox', position={'x': 2, 'y': 2})
    assert editor.evaluate('() => document.activeElement.id') == 'field' and editor.is_visible('#fieldTip')
    editor.keyboard.type('Sweet ')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Sweet Basil'")
    # A new line is typing too
    editor.keyboard.press('End')
    editor.keyboard.press('Enter')
    editor.keyboard.type('Fresh')
    editor.wait_for_function("() => labelEditor.S.edit.design.text.length === 2 && labelEditor.S.edit.design.text[1].text === 'Fresh'")
    assert editor.is_visible('#fieldTip')
    # Out of the field it goes; back in, moving the caret is no typing, a new line is
    editor.click('#title')
    assert editor.is_hidden('#fieldTip')
    # Without it, a click on the free space takes the focus away as anywhere else
    editor.click('.tipbox', position={'x': 2, 'y': 2})
    assert editor.evaluate('() => document.activeElement === document.body')
    editor.click('#field')
    editor.keyboard.press('Control+End')
    editor.keyboard.press('ArrowUp')
    editor.keyboard.press('Control+End')
    assert editor.is_hidden('#fieldTip')
    editor.keyboard.press('Enter')
    assert editor.is_visible('#fieldTip')
    editor.keyboard.press('Backspace')
    editor.wait_for_function('() => labelEditor.S.edit.design.text.length === 2')
    # Back in the field without it, a click on the free space takes the focus away too
    editor.click('#title')
    editor.click('#field')
    assert editor.is_hidden('#fieldTip')
    editor.click('.tipbox', position={'x': 2, 'y': 2})
    assert editor.evaluate('() => document.activeElement === document.body')
    # Pasting counts as typing
    editor.click('#field')
    editor.keyboard.press('Control+End')
    editor.evaluate("""() => { const data = new DataTransfer(); data.setData('text/plain', ' leaves');
        document.querySelector('#field').dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true })); }""")
    editor.wait_for_function("() => labelEditor.S.edit.design.text[1].text === 'Fresh leaves'")
    assert editor.is_visible('#fieldTip')
    # Undo back to nothing hides it
    for _ in range(40):
        before = editor.evaluate('() => JSON.stringify(labelEditor.S.edit.design.text)')
        if editor.evaluate('() => labelEditor.S.edit.design.text.every(l => !l.text)'):
            break
        editor.keyboard.press('Control+z')
        editor.wait_for_function('b => JSON.stringify(labelEditor.S.edit.design.text) !== b', arg=before)
    assert editor.evaluate('() => labelEditor.S.edit.design.text.every(l => !l.text)')
    assert editor.is_hidden('#fieldTip')
    type_label(editor, 'Jam')
    assert editor.is_visible('#fieldTip')
    # The bracket menu it tells of takes its place, and Escape brings it back
    editor.keyboard.type(' [')
    editor.wait_for_selector('.pop-menu')
    assert editor.is_hidden('#fieldTip')
    editor.keyboard.press('Escape')
    editor.wait_for_selector('.pop-menu', state='detached')
    assert editor.is_visible('#fieldTip')
    # Neither does it show beside a picker the menu opened
    editor.keyboard.type('[sym')
    editor.wait_for_selector('.pop-menu')
    # Below the blank of that name the menu offers the symbols
    editor.keyboard.press('ArrowDown')
    editor.keyboard.press('Enter')
    editor.wait_for_selector('.chip-pop')
    assert editor.is_hidden('#fieldTip')
    editor.keyboard.press('Escape')
    editor.wait_for_selector('.chip-pop', state='detached')
    editor.click('#field')
    editor.keyboard.press('Control+End')
    # A date makes it needless
    editor.keyboard.press('Backspace')
    editor.keyboard.type(' [today]')
    editor.wait_for_selector('#field .chip.date')
    editor.keyboard.type(' x')
    assert editor.is_hidden('#fieldTip')
    # Through a line break chip the field is left as well
    editor.keyboard.press('Control+a')
    editor.keyboard.press('Delete')
    editor.keyboard.type('Ham')
    editor.keyboard.press('Shift+Enter')
    editor.keyboard.type('Eggs')
    editor.wait_for_selector('#field .chip.break')
    assert editor.is_visible('#fieldTip')
    editor.focus('#field .chip.break')
    editor.focus('#addImage')
    assert editor.is_hidden('#fieldTip')


ROW = """() => { const bar = document.querySelector('.cbar'), cs = getComputedStyle(bar), tip = document.querySelector('#fieldTip');
    const tallest = Math.max(...[...bar.querySelectorAll('button')].filter(b => b.offsetParent).map(b => b.getBoundingClientRect().height));
    const text = document.createRange();
    text.selectNodeContents(tip);
    return { inner: bar.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom), tallest, inside: bar.scrollWidth <= bar.clientWidth,
        shown: getComputedStyle(tip).display !== 'none', lines: new Set([...text.getClientRects()].map(r => Math.round(r.top))).size, wide: tip.scrollWidth <= tip.clientWidth }; }"""


@pytest.mark.parametrize('width, advanced, size, shown', [(360, False, None, True), (390, False, None, True), (940, True, None, True), (360, False, 18, False)])
def test_the_bracket_tip_never_makes_the_row_of_buttons_taller(editor, width, advanced, size, shown):
    editor.set_viewport_size({'width': width, 'height': 780})
    editor.wait_for_function('w => innerWidth === w', arg=width)
    if size:
        editor.add_style_tag(content=f'.tipbox {{ font-size: {size}px; }}')
    type_label(editor, 'Basil')
    if advanced:
        editor.click('#advBtn')
        editor.wait_for_function("() => getComputedStyle(document.querySelector('#center')).marginRight === '360px'")
        editor.click('#field')
        editor.keyboard.press('End')
        editor.keyboard.type('s')
        editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Basils'")
    assert editor.evaluate("() => document.querySelector('#fieldTip').classList.contains('on')")
    # The row is as tall as its buttons and holds them all, the tip shows where two lines of it fit
    row = editor.evaluate(ROW)
    assert row['inner'] == pytest.approx(row['tallest'], abs=0.5) and row['inside']
    assert row['shown'] == shown
    if shown:
        assert 1 <= row['lines'] <= 2 and row['wide']
        tip, code, undo = (editor.locator(s).bounding_box() for s in ('#fieldTip', '#addCode', '#undo'))
        assert code['x'] + code['width'] <= tip['x'] and tip['x'] + tip['width'] <= undo['x']
    else:
        # Left out, it does not keep the field on a click beside the buttons
        editor.click('.tipbox', position={'x': 2, 'y': 2})
        assert editor.evaluate('() => document.activeElement === document.body')


def test_a_click_beside_the_buttons_closes_the_bracket_menu(editor):
    type_label(editor, 'Jam ')
    editor.keyboard.type('[')
    editor.wait_for_selector('.pop-menu')
    # At its far end, the menu lies over the rest
    box = editor.locator('.tipbox').bounding_box()
    editor.click('.tipbox', position={'x': box['width'] - 4, 'y': 2})
    editor.wait_for_selector('.pop-menu', state='detached')


def test_a_date_and_a_blank_from_the_bracket_menu(editor):
    type_label(editor, 'Filled ')
    editor.keyboard.type('[')
    editor.wait_for_selector('.pop-menu')
    assert editor.inner_text('.pop-menu').split('\n')[0] == 'Blank'
    editor.keyboard.type('dat')
    editor.keyboard.press('ArrowDown')
    editor.keyboard.press('Enter')
    editor.wait_for_selector('#field .chip.date')
    editor.click('#field .chip.date')
    editor.wait_for_selector('.chip-pop')
    editor.click('.chip-pop [data-step="1"]')
    assert editor.inner_text('#field .chip.date') == 'today + 1 day'
    editor.click('#field')
    editor.keyboard.press('End')
    request = changed_preview(editor, lambda: editor.keyboard.type(' by [Name]'))
    assert json.loads(request['text'])[0]['text'].startswith('Filled {{datetime+1d:')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text.endsWith('by {{blank:Name}}')")
    assert editor.inner_text('#field .chip.blank') == 'Name'


def test_the_number_of_labels_from_the_bracket_menu(editor):
    type_label(editor, 'Box ')
    editor.keyboard.type('[')
    editor.click('.pop-menu button:has-text("Counter")')
    editor.wait_for_selector('#field .chip.counter')
    editor.keyboard.type(' of [')
    assert 'Total\nthe 6 in 1 of 6' in editor.inner_text('.pop-menu')
    editor.click('.pop-menu button:has-text("Total")')
    editor.wait_for_selector('#field .chip.total')
    assert editor.inner_text('#field .chip.total') == 'total'
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter}} of {{total}}'")
    wait_for_preview(editor)
    # The preview is drawn again for the copies chosen, the server counts them
    request = changed_preview(editor, lambda: (editor.fill('#copies', '6'), editor.dispatch_event('#copies', 'input')))
    assert request['print_count'] == '6' and json.loads(request['text'])[0]['text'] == 'Box {{counter}} of {{total}}'
    with editor.expect_response('**/api/print') as answer:
        editor.click('#print')
    assert answer.value.ok and sent(answer.value.request)['print_count'] == '6'
    # Its options tell what it is, and remove it
    editor.click('#field .chip.total')
    editor.wait_for_selector('.chip-pop')
    assert editor.text_content('.chip-pop h4') == 'Total' and editor.inner_text('.chip-pop p') == 'How many labels print, set with the copies.'
    editor.click('.chip-pop [data-remove]')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter}} of '")


def test_printed_labels_show_the_number_of_labels_printed(editor):
    type_label(editor, 'Box [counter] of ')
    editor.keyboard.type('[')
    editor.click('.pop-menu button:has-text("Total")')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter}} of {{total}}'")
    editor.fill('#copies', '6')
    editor.dispatch_event('#copies', 'input')
    wait_for_preview(editor)
    editor.click('#print')
    editor.wait_for_function("() => labelEditor.S.history.length === 1 && labelEditor.S.history[0].state === 'printed'")
    # As many as the server counted, Box 1 of 6, the copies apart: they
    # would fill a page roll
    assert editor.evaluate('() => labelEditor.S.history[0].labels') == 6
    # Listed with them, the picture as it was printed
    editor.click('#tabs [data-tab="settings"]')
    editor.click('.set-nav [data-part="printed"]')
    row = editor.locator('#setHist .set-hrow >> nth=0')
    assert row.locator('small').inner_text().startswith('6 x, ')
    assert '/api/history/' in row.locator('img').get_attribute('src')


def test_a_line_picked_on_the_label_changes_its_size_and_is_inverted(editor):
    type_label(editor, 'Shelf 3', 'spices')
    editor.wait_for_selector('#picks .pk[data-i="1"]')
    editor.click('#picks .pk[data-i="1"]')
    editor.wait_for_selector('#field .ln.on[data-i="1"]')
    size = int(editor.input_value('#ltb [data-sizein]'))
    lines = json.loads(changed_preview(editor, lambda: editor.click('#ltb [data-size="1"]'))['text'])
    assert int(lines[1]['size']) == size + 1
    assert int(lines[0]['size']) != size + 1
    assert editor.input_value('#ltb [data-sizein]') == str(size + 1)
    editor.click('#ltb [data-more]')
    lines = json.loads(changed_preview(editor, lambda: editor.click('.line-menu [data-act="invert"]'))['text'])
    assert lines[1]['inverted'] is True and lines[0]['inverted'] is False
    # Undone, the line is black on white again, the preview of before is
    # shown again without asking the server
    shown = editor.get_attribute('#labelImg', 'src')
    editor.click('#stage', position={'x': 40, 'y': 400})
    editor.click('#undo')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[1].inverted === false')
    editor.wait_for_function('src => document.querySelector("#labelImg").src !== src', arg=shown)
    assert int(editor.evaluate('() => labelEditor.S.edit.design.text[1].size')) == size + 1


# Previews wait in window.waiting until let go, the oldest first
HOLD_ALL = """() => {
    const original = window.fetch;
    window.waiting = [];
    window.fetch = (url, options) => String(url).endsWith('/api/preview')
        ? new Promise(resolve => waiting.push(() => resolve(original(url, options)))) : original(url, options);
}"""


def test_the_label_stays_busy_until_the_preview_of_the_last_change(editor):
    type_label(editor, 'Shelf')
    editor.evaluate(HOLD_ALL)
    editor.keyboard.type('3')
    editor.wait_for_function('() => waiting.length === 1')
    # Typed while the preview of "Shelf3" is on its way
    editor.keyboard.type('4')
    editor.evaluate('() => waiting.shift()()')
    editor.wait_for_function('() => waiting.length === 1')
    assert editor.evaluate("() => document.querySelector('#labelbox').classList.contains('busy')")
    assert editor.get_attribute('#labelbox', 'data-laid') is None
    shown = editor.get_attribute('#labelImg', 'src')
    editor.evaluate('() => waiting.shift()()')
    wait_for_preview(editor)
    assert editor.get_attribute('#labelImg', 'src') != shown


def test_advanced_changes_reach_the_preview(editor):
    type_label(editor, 'A rather long line of text for the label')
    editor.click('#advBtn')
    editor.wait_for_selector('#adv [data-auto]')
    request = changed_preview(editor, lambda: editor.click('#adv [data-long="wrap"]'))
    assert (request['text_wrap'], request['text_fit']) == ('1', 'shrink')
    assert changed_preview(editor, lambda: editor.click('#adv [data-auto]'))['text_fit'] == 'fill'
    # Filled lines are as wide as the endless tape, they do not wrap
    assert editor.is_disabled('#adv [data-long="wrap"]')
    request = changed_preview(editor, lambda: editor.click('#adv [data-long="shrink"]'))
    assert (request['text_wrap'], request['text_fit']) == ('0', 'fill')
    request = changed_preview(editor, lambda: editor.click('#adv [data-margins="large"]'))
    assert int(request['margin_left']) > 35
    # Each frame is named in words
    assert [editor.inner_text(f'#adv [data-frame="{frame}"]') for frame in ('none', 'square', 'rounded')] == ['None', 'Square', 'Rounded']
    request = changed_preview(editor, lambda: editor.click('#adv [data-frame="rounded"]'))
    assert int(request['border_thickness']) > 0 and int(request['border_roundness']) > 0
    request = changed_preview(editor, lambda: editor.click('#adv [data-dir="along"]'))
    assert request['orientation'] == 'rotated'
    assert changed_preview(editor, lambda: editor.click('#adv [data-mirror]'))['mirror'] == '1'


def test_open_a_saved_label(editor):
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="saved"]')
    # Its thumbnail was its preview, the editor shows it without asking again
    editor.click('.thumb:has-text("TODO List")')
    editor.click('#tplOpen')
    # The field shows it as soon as it is loaded
    editor.wait_for_function('() => labelEditor.S.edit.title === "TODO List"')
    assert editor.inner_text('#field').split('\n') == ['Print shipping label', 'Put items inside', 'Confirm shipping']
    wait_for_preview(editor)
    shown = editor.evaluate('() => labelEditor.S.edit.design')
    assert [line['text'] for line in shown['text']] == ['Print shipping label', 'Put items inside', 'Confirm shipping']
    assert editor.inner_text('#field').split('\n') == ['Print shipping label', 'Put items inside', 'Confirm shipping']
    # Saved before the text size had a mode: sizes as set, nothing shrinks
    assert shown['text_fit'] == 'none'
    assert editor.get_attribute('#labelImg', 'src').startswith('blob:')
    editor.click('#advBtn')
    assert [b.get_attribute('data-long') for b in editor.locator('#adv [data-long].on').all()] == ['keep']
    assert 'TODO List' in editor.get_attribute('#save', 'title')


def test_a_choice_set_in_the_options_of_its_blank_shows_in_fill_in(editor):
    type_label(editor, 'Size [Size]')
    editor.click('#field .chip.blank')
    editor.click('.chip-pop [data-kind="choice"]')
    editor.fill('#cpChoices', 'S\nM\nL')
    editor.locator('#cpChoices').blur()
    editor.wait_for_selector('.chip-pop select[data-value] option:text-is("L")', state='attached')
    assert editor.input_value('#fill select[data-blank="Size"]') == 'S'
    changed_preview(editor, lambda: editor.select_option('.chip-pop select[data-value]', 'L'))
    assert editor.input_value('#fill select[data-blank="Size"]') == 'L'


def test_the_details_shown_in_advanced_belong_to_the_label(editor):
    type_label(editor, 'Shelf 3')
    editor.click('#advBtn')
    editor.click('#adv [data-len="fixed"]')
    editor.click('#adv [data-custom]')
    editor.click('#adv [data-fcustom]')
    editor.wait_for_selector('#adv [data-fcustom].on')
    assert editor.locator('#adv [data-len="fixed"].on, #adv [data-custom].on').count() == 2
    editor.click('#newLabel')
    editor.click('#newDiscard')
    type_label(editor, 'Other')
    assert editor.locator('#adv [data-len="auto"].on').count() == 1 and editor.locator('#adv [data-length]').count() == 0
    assert editor.locator('#adv [data-custom].on, #adv [data-margin]').count() == 0
    changed_preview(editor, lambda: editor.click('#adv [data-frame="square"]'))
    assert editor.locator('#adv [data-fcustom].on').count() == 0



# Text a browser puts into the field outside its lines, e.g. Firefox after
# the field was drawn anew, with the caret after it
STRAY = """([where, text]) => {
    const field = document.querySelector('#field'), lines = field.querySelectorAll('.ln');
    const node = document.createTextNode(text);
    if (where === 'before') field.insertBefore(node, lines[0]); else field.appendChild(node);
    const range = document.createRange();
    range.setStart(node, text.length);
    range.collapse(true);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
    field.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
}"""


@pytest.mark.parametrize('where, typed, text, expected', [('before', 'rig', ['Orig'], ['Oarig']), ('after', 'Origi', ['Origin'], ['Origina'])])
def test_text_outside_the_lines_goes_into_the_next_one(editor, where, typed, text, expected):  # noqa: F811
    type_label(editor, typed)
    editor.evaluate(STRAY, [where, 'O' if where == 'before' else 'n'])
    assert editor.evaluate('() => labelEditor.S.edit.design.text.map(l => l.text)') == text
    # The caret stays after it, typing goes on in the line
    editor.keyboard.type('a')
    editor.wait_for_function('t => JSON.stringify(labelEditor.S.edit.design.text.map(l => l.text)) === t', arg=json.dumps(expected))
