"""The stage of the label designer at /labeldesigner/: how the label
leaves the printer, its length as cut, the large preview, the tape line, the
blanks to fill in, renaming a label, the steps to undo, and printing on
another printer than the one chosen."""
import json
from urllib.parse import urlencode
from urllib.request import urlopen

import pytest

from tests.browser.helpers import PASTED, with_tape
from tests.browser.test_editor import changed_preview, editor, sent, type_label, wait_for_preview  # noqa: F401
from tests.browser.test_settings import designer, open_settings, printers_are  # noqa: F401


def status_is(page, printer):
    """Answer the status queries with printer as given, and load the page again."""
    printer = {'errors': [], 'path': 'simulation', 'media_width': None, 'media_length': 0, 'settings': {}, **printer}
    page.route('**/api/printer_status*', lambda route: route.fulfill(json={**printer, 'printers': [printer], 'selected': printer['path']}))
    page.reload()
    page.wait_for_selector('#field .ln')
    wait_for_preview(page)


RECT = "sel => { const r = document.querySelector(sel).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }"


def rect(page, sel):
    return page.evaluate(RECT, sel)


def rects(page, *sels):
    """The boxes of sels at once, once the stage stands still."""
    wait_for_preview(page)
    return page.evaluate('sels => sels.map(sel => { const r = document.querySelector(sel).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })', list(sels))


def overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def demo_model(page, server, model, **settings):
    """The demo printer prints as model, the page loaded again."""
    for name, value in {'demo_model': model, **settings}.items():
        with urlopen(f'{server}/labeldesigner/api/settings', urlencode({'printer': 'simulation', name: value}).encode()) as r:
            assert json.load(r)['success']
    page.goto(server + '/labeldesigner/')
    page.wait_for_selector('#field .ln')
    wait_for_preview(page)


def printed_mm(page, dpi, side):
    """The length of the print of the preview along the tape."""
    width, height = page.evaluate("() => { const i = document.querySelector('#labelImg'); return [i.naturalWidth, i.naturalHeight]; }")
    return round((width if side else height) / dpi * 25.4)


@pytest.mark.parametrize('model, label_size, blank', [
    ('DYMO/LabelManager-PnP', 'd1-12', 8.1), ('DYMO/LabelManager-PC-II', 'd1-12-pc2', 8.1), ('DYMO/LabelWriter-450-Duo-Tape', 'd1-12-duo', 8.6)])
@pytest.mark.parametrize('leaves_first', ['top', 'bottom'])
@pytest.mark.parametrize('side', [True, False])
def test_a_tape_label_is_shown_with_the_blank_tape_at_both_ends(designer, server, model, label_size, blank, leaves_first, side):  # noqa: F811
    demo_model(designer, server, model, label_size=label_size, leaves_first=leaves_first)
    type_label(designer, 'Garden tools')
    if designer.evaluate("() => document.querySelector('#center').classList.contains('side')") != side:
        designer.click('#advBtn')
        changed_preview(designer, lambda: designer.click(f'#adv [data-dir="{"along" if side else "across"}"]'))
        # The panel moves the stage, which stands still once it is closed
        designer.click('#advBtn')
        wait_for_preview(designer)
    assert designer.evaluate("() => document.querySelector('#center').classList.contains('side')") == side
    assert [designer.get_attribute(end, 'title') for end in ('#lead', '#trail')] == [f'Blank paper, {blank} mm'] * 2
    # The length as cut has both, without the rounding errors of a sum
    assert designer.inner_text('#dimL b') == f'{round(printed_mm(designer, 180, side) + 2 * blank, 1):g} mm'
    lead, paper, trail, length, printer = rects(designer, '#lead', '#paper', '#trail', '#dimL', '#vslot' if side else '#slot')
    start, end = (0, 2) if side else (1, 3)
    # The end that leaves first is away from the printer, the other one in it
    order = sorted((lead, paper, trail, printer), key=lambda r: r[start])
    assert order in ([printer, trail, paper, lead], [lead, paper, trail, printer])
    assert trail[end] - trail[start] == pytest.approx(lead[end] - lead[start], abs=1)
    # The bar of the length spans all three
    assert (length[start], length[end]) == (pytest.approx(min(lead[start], trail[start]), abs=1.5),
                                            pytest.approx(max(lead[end], trail[end]), abs=1.5))


def test_a_receipt_is_cut_right_after_its_print(designer, server):  # noqa: F811
    demo_model(designer, server, 'Epson/ESC-POS', label_size='escpos80')
    type_label(designer, 'Milk')
    assert designer.is_visible('#lead') and designer.is_hidden('#trail')
    # Nor has a printer that feeds none
    demo_model(designer, server, 'QL-800', label_size='62')
    type_label(designer, 'Milk')
    assert designer.is_hidden('#lead') and designer.is_hidden('#trail')


def test_how_the_label_leaves_the_printer(editor):  # noqa: F811
    type_label(editor, 'Shelf 3', 'spices')
    # The printer with its name below the label, which comes out of it
    paper, printer = rects(editor, '#paper', '#slot')
    assert printer[1] < paper[3] < printer[3]
    # The demo printer with the model it prints as
    assert (editor.inner_text('#printerChip b'), editor.inner_text('#slot .model')) == ('Demo printer', 'Demo Brother QL-800')
    assert editor.is_visible('#cutmark')
    # Nothing else on the stage: how copies are cut is in Advanced
    assert editor.locator('#cuts, #tapecap, #flow').count() == 0
    bar, width = rects(editor, '#ltb', '#dimW')
    assert bar[3] <= width[1]
    editor.click('#advBtn')
    assert 'Cut after each label' in editor.inner_text('#cutShow')
    assert editor.locator('#cutShow .cut-strip .lab').count() == 3
    # The length as cut: the one set for the label
    editor.click('#adv [data-len="fixed"]')
    changed_preview(editor, lambda: (editor.fill('#adv [data-length]', '50'), editor.press('#adv [data-length]', 'Enter')))
    assert editor.inner_text('#dimL b') == '50 mm'
    # Cut after the last label: the labels between are not cut
    editor.click('#adv [data-cutchange]')
    editor.select_option('#adv [data-cut]', 'last')
    editor.wait_for_function("() => document.querySelector('#cutShow').innerText.includes('Cut after the last label')")
    assert editor.locator('#cutShow .cm.none').count() == 2


def test_a_printer_cutting_after_each_label_offers_no_other_cut(editor):  # noqa: F811
    # The automatic cutter of a PT-D610BT cuts each label, also where it is set to cut after the last
    status_is(editor, with_tape({'model': 'PT-D610BT', 'media_width': 12, 'media_type': 'Laminated tape', 'settings': {'cut': 'last'}}, 'pt12'))
    type_label(editor, 'Shelf 3')
    editor.click('#advBtn')
    assert editor.inner_text('#adv .cutrow') == 'After each label'
    assert 'Cut after each label' in editor.inner_text('#cutShow')
    assert editor.locator('#cutShow .cm.full').count() == 3
    assert editor.locator('#adv [data-cut], #adv [data-cutchange]').count() == 0


def test_the_bottom_leaving_first_and_the_large_preview(editor):  # noqa: F811
    status_is(editor, with_tape({'model': 'QL-800', 'name': 'Office', 'settings': {'leaves_first': 'bottom'}}))
    type_label(editor, 'Shelf 3')
    assert 'from-top' in editor.get_attribute('#center', 'class').split()
    # The printer above the label, the toolbar above the printer
    paper, printer = rects(editor, '#paper', '#slot')
    assert printer[1] < paper[1] < printer[3]
    bar, width = rects(editor, '#ltb', '#dimW')
    assert bar[3] <= printer[1]
    # The width of the tape below the label, clear of the cut there
    assert width[1] >= paper[3]
    width = editor.evaluate("() => document.querySelector('#labelImg').getBoundingClientRect().width")
    editor.click('#zoom')
    editor.wait_for_function('w => document.querySelector("#labelImg").getBoundingClientRect().width > w', arg=width)
    assert editor.get_attribute('#zoom', 'aria-pressed') == 'true'
    # Kept for the next visit
    editor.reload()
    editor.wait_for_selector('#field .ln')
    wait_for_preview(editor)
    assert editor.get_attribute('#zoom', 'aria-pressed') == 'true'
    editor.click('#zoom')


@pytest.mark.parametrize('job, told, bad', [
    ({'labels': 1, 'label': 1, 'stage': 'The cover is open', 'waiting': True}, 'The cover is open', True),
    ({'labels': 1, 'label': 1, 'seconds_left': 3}, 'A few seconds left', False),
])
def test_a_job_waiting_for_the_printer_shows_red(editor, job, told, bad):  # noqa: F811
    # E.g. for the cover to be closed, the printer prints the label then
    status_is(editor, with_tape({'model': 'QL-1100', 'name': 'Office', 'status_type': 'Printing', 'job': job}))
    editor.wait_for_function('told => document.querySelector("#slot").title === told', arg=told)
    assert ('bad' in editor.get_attribute('#slot .led', 'class').split()) == bad
    assert ('bad' in editor.get_attribute('#printerChip .d', 'class').split()) == bad


def test_a_tape_the_printer_does_not_tell_is_noted_with_the_fits(editor):  # noqa: F811
    status_is(editor, with_tape({'model': 'QL-1100', 'name': 'Office'}))
    type_label(editor, 'Shelf 3')
    assert 'Office does not say which tape it has' in editor.inner_text('#tapeNote')
    assert editor.inner_text('#tapeChange') == 'Set the tape'
    editor.click('#tapeChange')
    editor.wait_for_selector('#setPart[data-part="printers"]')
    editor.click('#tabs [data-tab="edit"]')
    editor.wait_for_selector('#field .ln')
    # A printer that measures its labels names them
    status_is(editor, {'model': 'Zebra/ZPL', 'name': 'Zebra', 'tape': {
        'id': 'zpl102x152', 'known': False, 'assumed': True, 'manual': False, 'fits': [], 'moves': [], 'place': {},
        'candidates': ['zpl102x152', 'zpl100x150'], 'unknown': '102 x 152 mm', 'red_unknown': False}})
    editor.wait_for_selector('#tapeChange')
    assert 'Zebra measures labels 102 x 152 mm' in editor.inner_text('#tapeNote')
    assert editor.inner_text('#tapeChange') == 'Choose which ones'


def test_the_tape_in_the_printer_is_told_in_its_list(editor):  # noqa: F811
    status_is(editor, with_tape({'model': 'VC-500W', 'name': 'Color', 'media_width': 25, 'tape_remaining_mm': 2200, 'tape_length_mm': 5000}))
    type_label(editor, 'Jam')
    # Reported, the stage says nothing about the tape
    assert editor.locator('#tapeNote').is_hidden()
    editor.click('#printerChip')
    row = editor.inner_text('.pp [data-p="0"]')
    assert '25 mm color tape in the printer' in row and '2.2 m of 5.0 m left' in row


def test_the_picked_part_is_marked_off_the_print(editor):  # noqa: F811
    type_label(editor, 'Shelf 3', 'spices')
    editor.click('#picks .pk[data-i="1"]')
    # Dashes the browser draws and moves, no ring around the part, also
    # where it is focused from the keyboard
    style = editor.eval_on_selector('#picks .pk.on', '''b => { b.focus(); const s = getComputedStyle(b), r = getComputedStyle(b.querySelector('svg.ants rect'));
        return [s.outlineStyle, s.boxShadow, getComputedStyle(b.querySelector('svg.ants')).display, r.animationName, r.strokeDasharray, b.getAttribute('aria-pressed')]; }''')
    assert style == ['none', 'none', 'block', 'ants', '6px, 4px', 'true']
    assert editor.eval_on_selector('#picks .pk[data-i="0"] svg.ants', 'e => getComputedStyle(e).display') == 'none'
    # A few dots off the part, never on it
    k = editor.evaluate("() => document.querySelector('#labelImg').getBoundingClientRect().width / labelEditor.editorUI.last.w")
    box = editor.evaluate('() => labelEditor.editorUI.last.parts.find(p => p.part === "line" && p.index === 1).box')
    pick, paper = rect(editor, '#picks .pk.on svg.ants'), rect(editor, '#paper')
    assert pick[0] <= paper[0] + box[0] * k - 3 and pick[2] >= paper[0] + box[2] * k + 3
    assert pick[1] < paper[1] + box[1] * k and pick[3] > paper[1] + box[3] * k
    # Esc lets it go, as a click on the empty stage does
    editor.keyboard.press('Escape')
    assert editor.locator('#picks .pk.on').count() == 0 and editor.locator('#ltb').is_hidden()
    editor.click('#picks .pk[data-i="0"]')
    editor.wait_for_selector('#picks .pk.on[data-i="0"]')
    editor.click('#stage', position={'x': 40, 'y': 400})
    assert editor.locator('#picks .pk.on').count() == 0
    # Picked by the caret, with the keyboard: still no ring
    editor.click('#field')
    editor.keyboard.press('ArrowUp')
    editor.wait_for_selector('#picks .pk.on')
    assert editor.eval_on_selector('#picks .pk.on', 'b => { b.focus(); return [b.matches(":focus-visible"), getComputedStyle(b).outlineStyle]; }') == [True, 'none']
    # The dashes stand still for those who ask for less motion
    editor.emulate_media(reduced_motion='reduce')
    editor.click('#picks .pk[data-i="0"]')
    assert editor.eval_on_selector('#picks .pk.on svg.ants rect', 'r => getComputedStyle(r).animationName') == 'none'


INK_ROWS = '''() => { const img = document.querySelector('#labelImg'), c = document.createElement('canvas');
    c.width = img.naturalWidth; c.height = img.naturalHeight;
    const g = c.getContext('2d');
    g.drawImage(img, 0, 0);
    const d = g.getImageData(0, 0, c.width, c.height).data, rows = [];
    for (let y = 0; y < c.height; y++) { let ink = false; for (let x = 0; x < c.width && !ink; x++) ink = d[(y * c.width + x) * 4] < 128; rows.push(ink); }
    return rows; }'''


def ink_bands(page):
    """From where to where down the preview something is printed, in its dots."""
    bands, start = [], None
    for y, ink in enumerate(page.evaluate(INK_ROWS) + [False]):
        if ink and start is None:
            start = y
        elif not ink and start is not None:
            bands.append((start, y))
            start = None
    return bands


def test_the_picked_line_is_outlined_around_its_letters(editor):  # noqa: F811
    # Large and bold over a second line, as in the maintainer's ABC over DEF
    type_label(editor, 'ABC', 'DEF')
    editor.click('#picks .pk[data-i="0"]')
    if 'Bold' not in editor.evaluate('() => labelEditor.S.edit.design.text[0].font'):
        editor.click('#ltb [data-bold]')
        editor.wait_for_function('() => labelEditor.S.edit.design.text[0].font.includes("Bold")')
    editor.fill('#ltb [data-sizein]', '70')
    editor.press('#ltb [data-sizein]', 'Enter')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].size === "70"')
    editor.wait_for_selector('#picks .pk.on[data-i="0"]')
    paper, outline = rects(editor, '#paper', '#picks .pk.on svg.ants')
    k = editor.evaluate("() => document.querySelector('#labelImg').getBoundingClientRect().width / labelEditor.editorUI.last.w")
    box = editor.evaluate('() => labelEditor.editorUI.last.parts.find(p => p.part === "line" && p.index === 0).box')
    (abc_top, abc_bottom), (def_top, _) = ink_bands(editor)
    # The same few pixels around the letters on each side, off the next line
    gaps = [paper[0] + box[0] * k - outline[0], paper[1] + abc_top * k - outline[1],
            outline[2] - paper[0] - box[2] * k, outline[3] - paper[1] - abc_bottom * k]
    assert all(2 <= gap <= 6 for gap in gaps), gaps
    assert outline[3] < paper[1] + def_top * k - 2
    # A click on the top of DEF picks DEF, on the bottom of ABC picks ABC
    x = paper[0] + (box[0] + box[2]) / 2 * k
    editor.mouse.click(x, paper[1] + def_top * k + 1)
    editor.wait_for_selector('#picks .pk.on[data-i="1"]')
    editor.mouse.click(x, paper[1] + abc_bottom * k - 1)
    editor.wait_for_selector('#picks .pk.on[data-i="0"]')
    # Between them, each takes up to half the way, none reaches the other
    buttons = editor.evaluate('''() => [...document.querySelectorAll('#picks .pk')].map(b => { const r = b.getBoundingClientRect(); return [r.top, r.bottom]; })''')
    assert buttons[0][1] <= buttons[1][0] and buttons[0][1] < paper[1] + def_top * k and buttons[1][0] > paper[1] + abc_bottom * k


def test_a_click_on_lines_closer_than_their_letters_picks_the_line_clicked(editor):  # noqa: F811
    # At the least line spacing the boxes of ABC and DEF overlap
    type_label(editor, 'ABC', 'DEF')
    editor.click('#picks .pk[data-i="0"]')
    editor.click('#ltb [data-more]')
    for _ in range(10):
        if editor.evaluate('() => labelEditor.S.edit.design.text[0].line_spacing') == '50':
            break
        editor.click('.line-menu [data-sp="-1"]')
    editor.keyboard.press('Escape')
    editor.click('#stage', position={'x': 40, 'y': 400})
    editor.wait_for_selector('#ltb', state='hidden')
    wait_for_preview(editor)
    boxes = editor.evaluate('() => labelEditor.editorUI.last.parts.filter(p => p.part === "line").map(p => p.box)')
    assert boxes[0][3] > boxes[1][1]
    # Just above the top of DEF the click is on ABC
    paper = rect(editor, '#paper')
    k = editor.evaluate("() => document.querySelector('#labelImg').getBoundingClientRect().width / labelEditor.editorUI.last.w")
    editor.mouse.click(paper[0] + (boxes[0][0] + boxes[0][2]) / 2 * k, paper[1] + boxes[1][1] * k - 2)
    editor.wait_for_selector('#picks .pk.on[data-i="0"]')


@pytest.mark.parametrize('scheme', ['light', 'dark'])
def test_the_field_is_marked_in_its_card_when_typing(editor, scheme):  # noqa: F811
    # Its card, rounded, in the color of what is picked, no square ring of its own
    editor.emulate_media(color_scheme=scheme)
    editor.click('#field')
    looks = '''() => { const f = document.querySelector('#field'), c = getComputedStyle(document.querySelector('.composer'));
        const probe = document.createElement('i');
        document.body.append(probe);
        const color = name => { probe.style.color = `var(${name})`; return getComputedStyle(probe).color; };
        const select = color('--select'), soft = color('--select-soft');
        probe.remove();
        return { focused: document.activeElement === f, ring: getComputedStyle(f).outlineStyle, border: c.borderTopColor, select, soft, radius: c.borderTopLeftRadius, shadow: c.boxShadow }; }'''
    on = editor.evaluate(looks)
    assert on['focused'] and on['ring'] == 'none'
    assert on['border'] == on['select'] and on['radius'] == '16px' and on['shadow'].startswith(f"{on['soft']} 0px 0px 0px 3px")
    editor.click('#stage', position={'x': 40, 'y': 400})
    off = editor.evaluate(looks)
    assert not off['focused'] and off['border'] != off['select']


def test_a_square_label_leaves_the_printer_the_way_its_text_runs(editor):  # noqa: F811
    status_is(editor, with_tape({'model': 'QL-800', 'name': 'Office', 'settings': {'label_size': '23x23'}}))
    type_label(editor, 'Shelf 3')
    assert 'side' not in editor.get_attribute('#center', 'class').split()
    editor.click('#advBtn')
    changed_preview(editor, lambda: editor.click('#adv [data-dir="along"]'))
    editor.wait_for_function("() => document.querySelector('#center').classList.contains('side')")


@pytest.mark.parametrize('model, settings, along, width_mm', [
    pytest.param('QL-800', {}, False, '62 mm', id='62 mm across'),
    pytest.param('QL-800', {}, True, '62 mm', id='62 mm along'),
    pytest.param('QL-1100', {'label_size': '104'}, False, '104 mm', id='104 mm across'),
    pytest.param('VC-500W', {'label_size': 'vc25'}, True, '25 mm', id='25 mm color along'),
    pytest.param('VC-500W', {'label_size': 'vc9'}, False, '9 mm', id='9 mm color across'),
])
def test_the_dimensions_span_the_label(editor, model, settings, along, width_mm):  # noqa: F811
    status_is(editor, with_tape({'model': model, 'name': 'Test', 'settings': settings}))
    type_label(editor, 'Shelf 3')
    if along:
        editor.click('#advBtn')
        changed_preview(editor, lambda: editor.click('#adv [data-dir="along"]'))
        editor.click('#adv [data-close-adv]')
        wait_for_preview(editor)
    sels = ['#paper', '#dimW i', '#dimL i', '#cutmark', '#cutmark .ic', '#dimW b', '#dimL b', '#dimW', '#dimL', '#vslot' if along else '#slot']
    r = dict(zip(sels, rects(editor, *sels)))
    paper = r['#paper']
    assert editor.inner_text('#dimW b') == width_mm
    # Across the tape its width runs across the screen, along it up and down;
    # each bar exactly as long as what it measures
    across, upDown = (r['#dimL i'], r['#dimW i']) if along else (r['#dimW i'], r['#dimL i'])
    assert abs(across[0] - paper[0]) <= 1 and abs(across[2] - paper[2]) <= 1
    assert abs(upDown[1] - paper[1]) <= 1 and abs(upDown[3] - paper[3]) <= 1
    # The values beside their bars, nothing written at the cut, the
    # scissors off the label
    for sel in ('#dimW b', '#dimL b'):
        assert not overlap(r[sel], r['#cutmark']), sel
        assert not overlap(r[sel], paper), sel
    assert editor.inner_text('#cutmark') == ''
    assert not overlap(r['#cutmark .ic'], paper)
    # The printer covers neither the label nor the bars
    printer = r[sels[-1]]
    for sel in ('#dimW', '#dimL'):
        assert not overlap(r[sel], printer), sel


def test_the_blanks_to_fill_in(editor):  # noqa: F811
    type_label(editor, 'Box [What] [Count]')
    editor.wait_for_selector('#fill [data-blank="What"]')
    assert editor.inner_text('#fillN') == '2 to fill in'
    request = changed_preview(editor, lambda: editor.fill('#fill [data-blank="What"]', 'Peas'))
    assert json.loads(request['blanks'])['What'] == 'Peas'
    assert editor.inner_text('#fillN') == '1 to fill in'
    # Enter prints, with the values filled in
    with editor.expect_response('**/api/print') as answer:
        editor.press('#fill [data-blank="What"]', 'Enter')
    assert json.loads(sent(answer.value.request)['blanks'])['What'] == 'Peas'
    # A saved label offers the values printed with it before
    editor.click('#save')
    editor.fill('#saveName', 'Freezer box')
    editor.press('#saveName', 'Enter')
    editor.wait_for_function('() => labelEditor.S.edit.origin && labelEditor.S.edit.origin.kind === "saved"')
    with editor.expect_response('**/api/print'):
        editor.press('#fill [data-blank="What"]', 'Enter')
    editor.wait_for_function("() => labelEditor.S.history.every(h => h.state !== 'printing')")
    editor.reload()
    editor.wait_for_selector('#fill .reuse [data-reuse="What"]')
    assert editor.inner_text('#fill .reuse') == 'Peas'


def test_rename_a_saved_label_and_replace_one_with_its_tags(editor):  # noqa: F811
    type_label(editor, 'Spices')
    editor.click('#save')
    editor.fill('#saveName', 'Spice shelf')
    editor.fill('#saveTags', 'Kitchen')
    editor.press('#saveName', 'Enter')
    editor.wait_for_function('() => labelEditor.S.edit.origin && labelEditor.S.edit.origin.kind === "saved"')
    name = editor.evaluate('() => labelEditor.S.edit.origin.id')
    assert editor.input_value('#title') == 'Spice shelf'
    # Renamed, it is saved again under its file name with the new title
    editor.fill('#title', 'Spice rack')
    with editor.expect_request('**/api/repository/save') as request:
        editor.click('#save')
    body = request.value.post_data_json
    assert (body['name'], body['title'], body['replace']) == (name, 'Spice rack', True)
    editor.wait_for_function('() => labelEditor.S.saved.some(s => s.title === "Spice rack")')
    # Another label of that name replaces it and keeps its tags
    editor.click('#newLabel')
    type_label(editor, 'Herbs')
    editor.click('#save')
    editor.fill('#saveName', 'Spice rack')
    editor.fill('#saveTags', 'Pantry')
    editor.press('#saveName', 'Enter')
    editor.wait_for_selector('#saveGo:text-is("Replace it")')
    assert editor.input_value('#saveTags') == 'Kitchen, Pantry'
    with editor.expect_request('**/api/repository/save') as request:
        editor.click('#saveGo')
    assert request.value.post_data_json['tags'] == ['Kitchen', 'Pantry']


def test_the_steps_to_undo_are_counted(editor):  # noqa: F811
    assert editor.locator('#undo .n').is_hidden()
    type_label(editor, 'Shelf 3')
    editor.click('#ltb [data-underline]')
    editor.click('#ltb [data-bold]')
    editor.wait_for_function("() => +document.querySelector('#undo .n').textContent >= 2")
    count = int(editor.inner_text('#undo .n'))
    editor.click('#undo')
    editor.wait_for_function('n => +document.querySelector("#undo .n").textContent === n - 1', arg=count)


def test_the_test_label_prints_on_its_printer(designer, server):  # noqa: F811
    printers_are(designer, server, {'path': 'simulation', 'model': 'QL-1100', 'name': 'Kitchen'}, {'path': 'simulation', 'model': 'QL-800', 'name': 'Office'})
    type_label(designer, 'Pantry')
    open_settings(designer)
    with designer.expect_request('**/api/print') as request:
        designer.click('[data-card="1"] [data-test]')
    assert sent(request.value)['model'] == 'QL-800'
    # The printer chosen stays chosen
    assert designer.evaluate('() => labelEditor.S.printer.name') == 'Kitchen'
    designer.wait_for_function("() => labelEditor.S.history.every(h => h.state !== 'printing')")
    assert designer.evaluate('() => labelEditor.S.history[0].printerName') == 'Office'


def test_printers_on_one_path_have_their_own_previews(designer, server):  # noqa: F811
    printers_are(designer, server, {'path': 'simulation', 'model': 'QL-1100', 'name': 'Kitchen'}, {'path': 'simulation', 'model': 'QL-800', 'name': 'Office'})
    type_label(designer, 'Pantry')
    designer.click('#printerChip')
    with designer.expect_request(lambda r: r.url.endswith('/api/preview') and r.method == 'POST') as request:
        designer.locator('.pp [data-p="1"]').click()
    assert sent(request.value)['model'] == 'QL-800'


COLOR = {'path': 'simulation', 'model': 'VC-500W', 'name': 'Color', 'media_width': 25, 'tape_remaining_mm': 2200, 'tape_length_mm': 5000}
OFFICE = {'path': 'simulation', 'model': 'QL-800', 'name': 'Office', 'media_width': 62, 'media_length': 0}


def switch_to(page, i):
    page.click('#printerChip')
    page.locator(f'.pp [data-p="{i}"]').click()
    page.wait_for_function('i => labelEditor.S.printer === labelEditor.S.printers[i]', arg=i)
    page.keyboard.press('Escape')
    page.wait_for_selector('.pp', state='detached')
    wait_for_preview(page)


def saved_size(page, save):
    """The tape the label is saved for when save is clicked."""
    with page.expect_request('**/api/repository/save') as request:
        page.click(save)
    return request.value.post_data_json['label_size']


def test_a_new_label_goes_on_the_tape_of_the_printer_switched_to(designer, server):  # noqa: F811
    # Typed on the color tape, it has no tape of its own
    printers_are(designer, server, COLOR, OFFICE)
    type_label(designer, 'Jam', 'June')
    assert designer.evaluate('() => labelEditor.S.edit.design.label_size') == 'vc25'
    switch_to(designer, 1)
    assert designer.evaluate('() => [labelEditor.S.edit.design.label_size, labelEditor.S.edit.made]') == ['62', None]
    assert designer.locator('#made').is_hidden()
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    assert sent(request.value)['label_size'] == '62'
    designer.wait_for_function("() => labelEditor.S.history.every(h => h.state !== 'printing')")
    designer.click('#save')
    designer.fill('#saveName', 'Jam on paper')
    assert saved_size(designer, '#saveGo') == '62'


def test_a_template_for_another_tape_is_made_for_it_until_changed(designer, server):  # noqa: F811
    printers_are(designer, server, OFFICE)
    designer.keyboard.press('Control+k')
    designer.keyboard.type('Labelburg sticker')
    designer.click('#palRes .res:has-text("Labelburg sticker")')
    designer.wait_for_function('() => labelEditor.S.edit.title === "Labelburg sticker"')
    wait_for_preview(designer)
    assert designer.inner_text('#made').startswith('Made for 50 mm color tape, shown as it prints on the 62 mm')
    assert designer.evaluate('() => labelEditor.S.edit.design.label_size') == '62'
    # Changed on the tape in the printer, it is saved for that tape
    designer.click('#field .ln >> nth=0')
    designer.keyboard.press('End')
    designer.keyboard.type('!')
    designer.wait_for_selector('#made', state='hidden')
    designer.click('#save')
    designer.fill('#saveName', 'Sticker on paper')
    assert saved_size(designer, '#saveGo') == '62'
    # Undone, it stays the label on this tape
    designer.wait_for_selector('.dialog', state='detached')
    designer.click('#undo')
    wait_for_preview(designer)
    assert designer.locator('#made').is_hidden()


def test_a_saved_label_unchanged_is_saved_for_its_own_tape(designer, server):  # noqa: F811
    printers_are(designer, server, COLOR, OFFICE)
    type_label(designer, 'Plum jam')
    designer.click('#save')
    designer.fill('#saveName', 'Plum jam on color')
    assert saved_size(designer, '#saveGo') == 'vc25'
    designer.wait_for_selector('.dialog', state='detached')
    switch_to(designer, 1)
    assert designer.inner_text('#made').startswith('Made for 25 mm')
    assert saved_size(designer, '#save') == 'vc25'


SMALL, WIDE = ({'path': 'simulation', 'model': model, 'name': model, 'media_width': 12, 'media_length': 0} for model in ('PT-P750W', 'PT-P900W'))
DESIGN = '() => { const d = Object.assign({}, labelEditor.S.edit.design); delete d.image; delete d.more_images; return JSON.stringify(d); }'


def drawn_on(page, change):
    """What the next preview is asked for: the size made for and the one drawn on."""
    fields = changed_preview(page, change)
    return fields['label_size'], fields.get('on_size')


def test_a_label_on_the_same_tape_of_another_resolution_stays_as_it_was_made(designer, server):  # noqa: F811
    printers_are(designer, server, SMALL, WIDE)
    type_label(designer, 'Jam')
    designer.click('#advBtn')
    designer.click('#adv [data-frame="rounded"]')
    designer.click('#adv [data-custom]')
    shown = "() => [...document.querySelectorAll('#adv [data-margin]')].map(i => i.value)"
    before, margins = designer.evaluate(DESIGN), designer.evaluate(shown)
    size = json.loads(before)['text'][0]['size']
    for _ in range(3):
        for i, onto in ((1, 'pt12-360'), (0, 'pt12')):
            switch_to(designer, i)
            # Nothing of it changes, neither its numbers nor the mm shown, and no note says so
            assert (designer.evaluate(DESIGN), designer.evaluate(shown)) == (before, margins)
            assert designer.locator('#adv .frame4').count() == 0 and designer.locator('#made').is_hidden()
            assert designer.evaluate('() => labelEditor.S.edit.made') is None
            assert designer.evaluate("() => document.querySelector('#labelImg').dataset.labelSize") == onto
            assert designer.inner_text('#dimW') .strip() == '12 mm'
    switch_to(designer, 1)
    with designer.expect_request('**/api/print') as request:
        designer.click('#print')
    fields = sent(request.value)
    assert (fields['label_size'], fields['on_size'], json.loads(fields['text'])[0]['size']) == ('pt12', 'pt12-360', size)
    designer.wait_for_function("() => labelEditor.S.history.every(h => h.state !== 'printing')")
    # Saved as it was made, never with the tape it is drawn on
    designer.click('#save')
    designer.fill('#saveName', 'Jam on narrow tape')
    with designer.expect_request('**/api/repository/save') as request:
        designer.click('#saveGo')
    saved = request.value.post_data_json
    assert saved['label_size'] == 'pt12' and 'on_size' not in saved


def test_a_label_opened_for_the_same_tape_of_another_resolution_is_no_label_for_another(designer, server):  # noqa: F811
    printers_are(designer, server, SMALL, WIDE)
    type_label(designer, 'Tea shelf')
    designer.click('#save')
    designer.fill('#saveName', 'Tea shelf')
    assert saved_size(designer, '#saveGo') == 'pt12'
    designer.wait_for_selector('.dialog', state='detached')
    switch_to(designer, 1)
    told = """async () => { const core = await import('/static/designer/core.js');
        return [core.fitsTape('pt12'), core.placed('pt12'), core.toldSizes([{ title: 'a', size: 'pt12' }])({ title: 'a', size: 'pt12' })]; }"""
    assert designer.evaluate(told) == [True, False, '']
    designer.keyboard.press('Control+k')
    designer.wait_for_selector('.palette #palQ:focus')
    designer.keyboard.type('Tea shelf')
    # Opened once loaded, as another label with its own steps
    before = designer.evaluate('() => labelEditor.S.edit.histId')
    designer.click('#palRes .res:has-text("Tea shelf")')
    designer.wait_for_function('h => labelEditor.S.edit.histId !== h', arg=before)
    wait_for_preview(designer)
    assert designer.locator('#made').is_hidden() and 'made for' not in designer.inner_text('body').lower()
    # Edited there, it is saved for the tape it was made for, with nothing converted
    designer.click('#field .ln >> nth=0')
    designer.keyboard.press('End')
    designer.keyboard.type('!')
    assert saved_size(designer, '#save') == 'pt12'


def test_what_is_added_to_a_label_made_for_another_resolution_has_its_dots(designer, server):  # noqa: F811
    printers_are(designer, server, WIDE, SMALL)
    type_label(designer, 'Jam')
    switch_to(designer, 1)
    assert drawn_on(designer, lambda: designer.click('#addCode')) == ('pt12-360', 'pt12')
    # A new code has the dots of any new one
    assert json.loads(designer.evaluate(DESIGN))['qrcode_size'] == '14'
    # A picture added to it, and another in its place, change neither the code nor each other
    before = json.loads(designer.evaluate(DESIGN))
    for picture in (PASTED, PASTED.replace('= 50', '= 60')):
        changed_preview(designer, lambda: designer.evaluate(picture))
        asked = designer.evaluate("async () => (await import('/static/designer/core.js')).onTape(labelEditor.S.edit.design)")
        assert [asked[key] for key in ('label_size', 'on_size', 'image_scaling_factor', 'qrcode_size')] == ['pt12-360', 'pt12', '100', '14']
    after = json.loads(designer.evaluate(DESIGN))
    assert {key for key in after if after[key] != before.get(key)} <= {'print_type', 'image_colors', 'image_mode', 'text', 'orientation'}
    switch_to(designer, 0)
    assert json.loads(designer.evaluate(DESIGN)) == after


def test_an_empty_label_starts_anew_for_the_tape(designer, server):  # noqa: F811
    printers_are(designer, server, SMALL, WIDE)
    size = json.loads(designer.evaluate(DESIGN))['text'][0]['size']
    switch_to(designer, 1)
    design = json.loads(designer.evaluate(DESIGN))
    assert (design['label_size'], design['text'][0]['size']) == ('pt12-360', size)
    assert designer.evaluate("async () => (await import('/static/designer/core.js')).marginPreset(labelEditor.S.edit.design)") == 'normal'
    # With something set on it, it keeps what was set, for the tape it was set on
    designer.evaluate("() => { labelEditor.S.edit.design.text[0].size = '31'; }")
    switch_to(designer, 0)
    design = json.loads(designer.evaluate(DESIGN))
    assert (design['label_size'], design['text'][0]['size']) == ('pt12-360', '31')


@pytest.mark.parametrize('frame, custom', [((1, 5, 3, 5), True), ((5, 20, 14, 24), False), ((10, 40, 28, 48), True), ((6, 20, 14, 24), True)])
def test_a_frame_set_by_hand_shows_its_details(designer, frame, custom):  # noqa: F811
    type_label(designer, 'Jam')
    designer.evaluate("""([line, x, y, round]) => { Object.assign(labelEditor.S.edit.design,
        { border_thickness: String(line), border_distance_x: String(x), border_distance_y: String(y), border_roundness: String(round) }); }""", list(frame))
    designer.click('#advBtn')
    designer.wait_for_selector('#adv [data-frame]')
    assert (designer.locator('#adv .frame4').count() > 0) is custom


def test_a_label_for_other_paper_is_placed_from_how_it_was_made(designer, server):  # noqa: F811
    # Not from how it was placed on the tape before, of another resolution
    printers_are(designer, server, OFFICE, WIDE, SMALL)
    type_label(designer, 'Pantry')
    designer.click('#save')
    designer.fill('#saveName', 'Pantry')
    assert saved_size(designer, '#saveGo') == '62'
    designer.wait_for_selector('.dialog', state='detached')
    switch_to(designer, 2)
    straight = designer.evaluate(DESIGN)
    assert json.loads(straight)['label_size'] == 'pt12' and designer.inner_text('#made').startswith('Made for 62 mm')
    switch_to(designer, 1)
    assert json.loads(designer.evaluate(DESIGN))['label_size'] == 'pt12-360'
    switch_to(designer, 2)
    assert designer.evaluate(DESIGN) == straight
    assert saved_size(designer, '#save') == '62'


def test_length_and_cut_follow_the_tape_a_label_is_drawn_on(designer, server):  # noqa: F811
    # On 50 mm paper of a QL a length can be set and labels are left uncut, on the VC-500W neither
    printers_are(designer, server, {**OFFICE, 'media_width': 50}, {**COLOR, 'media_width': 50})
    type_label(designer, 'Jam')
    designer.evaluate("() => { Object.assign(labelEditor.S.edit.design, { label_length: '80', cut: 'none', half_cut: '0', chain: '0' }); }")
    designer.click('#advBtn')
    told = """async () => { const core = await import('/static/designer/core.js'), d = labelEditor.S.edit.design;
        return [d.label_size, core.drawnSize(d), core.hasLength(d), core.cutOf(d).cut]; }"""
    assert designer.evaluate(told) == ['50', '50', True, 'none']
    switch_to(designer, 1)
    # The Advanced card draws without a length to set
    assert designer.evaluate(told) == ['50', 'vc50', False, 'last'] and designer.locator('#adv [data-length]').count() == 0
    assert 'As long as the content' in designer.inner_text('#adv')
    switch_to(designer, 0)
    assert designer.evaluate(told) == ['50', '50', True, 'none'] and designer.input_value('#adv [data-length]') == '80'


def test_mm_of_a_label_made_for_another_resolution_come_out_in_high_quality(designer, server):  # noqa: F811
    # Made for 203 dpi, which has no high quality, drawn at 600 dpi
    printers_are(designer, server, {**OFFICE, 'media_width': 50, 'settings': {'quality': 'high'}})
    type_label(designer, 'Jam')
    dots = designer.evaluate("""async () => { const core = await import('/static/designer/core.js');
        labelEditor.S.printer.settings = { quality: 'high' };
        const d = Object.assign({}, labelEditor.S.edit.design, { label_size: 'phomemo50' });
        return [core.drawnSize(d), core.mmToDots(4, core.dotsDpi(d))]; }""")
    # As the server draws them, 300/203 times as many
    assert dots[0] == '50' and round(dots[1] * 300 / 203) == pytest.approx(4 * 600 / 25.4, abs=1)


def test_a_label_for_the_tube_of_the_other_print_head_is_measured_at_normal_resolution(designer, server):  # noqa: F811
    tube = {'media_type': 'Heat-Shrink Tube (HS 2:1)', 'settings': {'quality': 'high'}}
    printers_are(designer, server, {**SMALL, **tube}, {**WIDE, **tube})
    type_label(designer, 'Pump')
    switch_to(designer, 1)
    told = """async () => { const core = await import('/static/designer/core.js'), d = labelEditor.S.edit.design;
        const asked = core.formFor(core.onTape(d));
        return [d.label_size, core.drawnSize(d), core.dotsDpi(d), asked.get('on_size'), asked.get('high_res')]; }"""
    assert designer.evaluate(told) == ['hs11.7', 'hs11.7-360', 180, 'hs11.7-360', '0']


def test_the_printer_chip_tells_tube_from_tape(designer, server):  # noqa: F811
    printers_are(designer, server, {'path': 'simulation', 'model': 'PT-P750W', 'name': 'Cables', 'media_width': 12, 'media_length': 0, 'media_type': 'Heat-Shrink Tube (HS 2:1)'})
    assert '11.7 mm tube' in designer.inner_text('#printerChip')


@pytest.mark.parametrize('printer', [True, False])
def test_a_label_on_tube_is_measured_at_normal_resolution_whatever_tape_is_assumed(designer, server, printer):  # noqa: F811
    # The printer does not tell its tape, 18 mm is assumed; print quality is high
    printers_are(designer, server, {'path': 'simulation', 'model': 'PT-P900W', 'name': 'Cables', 'media_width': None, 'settings': {'quality': 'high'}})
    type_label(designer, 'Pump')
    assert designer.evaluate('() => labelEditor.S.tape') == '18'
    # mm to dots and the request, of the label rather than of the tape
    measured = """async withPrinter => {
        const core = await import('/static/designer/core.js'), S = labelEditor.S;
        if (!withPrinter) S.printer = null;
        S.printers.forEach(p => { p.settings = { quality: 'high' }; });
        return ['hs11.7-360', 'pt12-360'].map(size => {
            const design = Object.assign({}, S.edit.design, { label_size: size });
            return [core.dpiOf(size), core.formFor(design).get('high_res')];
        });
    }"""
    tube, tape = designer.evaluate(measured, printer)
    assert tube == [360, '0']
    if printer:
        assert tape == [720, '1']
