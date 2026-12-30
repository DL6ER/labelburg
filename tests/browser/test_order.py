"""The order of image, code and text in the label designer at
/labeldesigner/: chips to drag or move with the keyboard, buttons to
swap them, and the direction."""
import json

import pytest

from tests.browser.helpers import png
from tests.browser.test_editor import editor, sent, type_label, wait_for_preview  # noqa: F401
from tests.browser.test_gallery import search_and_open
from tests.browser.test_media import RECORD, changed, part

URL = 'https://example.com'


def chips(page) -> list:
    return page.eval_on_selector_all('#ltb [data-opart]', 'els => els.map(e => e.dataset.opart)')


def direction(page) -> str:
    return page.get_attribute('#ltb [data-odir].on', 'data-odir')


def with_all_parts(page):
    """Text, an image and a code; the code picked."""
    page.evaluate(RECORD)
    type_label(page, 'DEF')
    with page.expect_file_chooser() as chooser:
        page.click('#addImage')
    changed(page, lambda: chooser.value.set_files(files=[{'name': 'black.png', 'mimeType': 'image/png', 'buffer': png(200, 200)}]))
    changed(page, lambda: page.click('#addCode'))
    page.keyboard.type(URL)
    wait_for_preview(page)
    page.wait_for_function('() => document.querySelectorAll("#ltb [data-opart]").length === 3')


def along(page, *names) -> list:
    """The parts of the preview from left to right, or from top to bottom."""
    boxes = {name: part(page, name) for name in names}
    return sorted(boxes, key=lambda name: (boxes[name][0], boxes[name][1]))


def test_drag_a_part_to_reorder(editor):  # noqa: F811
    with_all_parts(editor)
    # As the server lays it out: the image left of the text, the code right
    assert chips(editor) == ['image', 'text', 'code'] and direction(editor) == 'row'
    source = editor.locator('#ltb [data-opart="text"]').bounding_box()
    target = editor.locator('#ltb [data-opart="code"]').bounding_box()

    def drag():
        editor.mouse.move(source['x'] + source['width'] / 2, source['y'] + source['height'] / 2)
        editor.mouse.down()
        editor.mouse.move(target['x'] + target['width'] * .9, target['y'] + target['height'] / 2, steps=8)
        editor.mouse.up()
    request, _ = changed(editor, drag)
    assert (request['parts_order'], request['parts_direction'], request['image_position']) == ('image,code,text', 'row', '')
    assert chips(editor) == ['image', 'code', 'text']
    # The preview follows: the text right of the code
    assert along(editor, 'image', 'code', 'line') == ['image', 'code', 'line']
    # A step to undo
    editor.click('#undo')
    editor.wait_for_function('() => labelEditor.S.edit.design.parts_order === ""')
    wait_for_preview(editor)
    # The widest chip dragged far past the end stays within the chips, over
    # neither Row nor Column, and lands last
    chips_box = editor.locator('#ltb .ochips').bounding_box()
    source = editor.locator('#ltb [data-opart="image"]').bounding_box()
    editor.mouse.move(source['x'] + source['width'] / 2, source['y'] + source['height'] / 2)
    editor.mouse.down()
    editor.mouse.move(source['x'] + 600, source['y'] + source['height'] / 2, steps=10)
    lifted = editor.locator('#ltb .ochip.lifted').bounding_box()
    assert chips_box['x'] <= lifted['x'] and lifted['x'] + lifted['width'] <= chips_box['x'] + chips_box['width'] + 1
    editor.mouse.up()
    editor.wait_for_function('() => labelEditor.S.edit.design.parts_order === "text,code,image"')
    # And back to the start the same way
    wait_for_preview(editor)
    source = editor.locator('#ltb [data-opart="image"]').bounding_box()
    editor.mouse.move(source['x'] + source['width'] / 2, source['y'] + source['height'] / 2)
    editor.mouse.down()
    editor.mouse.move(source['x'] - 600, source['y'] + source['height'] / 2, steps=10)
    lifted = editor.locator('#ltb .ochip.lifted').bounding_box()
    assert chips_box['x'] - 1 <= lifted['x']
    editor.mouse.up()
    editor.wait_for_function('() => labelEditor.S.edit.design.parts_order === "image,text,code"')


def test_move_a_part_with_the_keyboard_and_swap_with_a_button(editor):  # noqa: F811
    with_all_parts(editor)
    editor.focus('#ltb [data-opart="image"]')
    request, _ = changed(editor, lambda: editor.keyboard.press('ArrowRight'))
    assert request['parts_order'] == 'text,image,code'
    # The part keeps the focus, it moves on
    assert editor.evaluate('() => document.activeElement.dataset.opart') == 'image'
    assert editor.get_attribute('#ltb [data-opart="image"]', 'aria-label') == 'Image, 2 of 3'
    request, _ = changed(editor, lambda: editor.keyboard.press('ArrowRight'))
    assert request['parts_order'] == 'text,code,image'
    # Not past the end
    editor.keyboard.press('ArrowRight')
    editor.wait_for_timeout(200)
    assert chips(editor) == ['text', 'code', 'image']
    # Back to an order previewed before, without asking the server again
    editor.keyboard.press('ArrowLeft')
    editor.wait_for_function('() => labelEditor.S.edit.design.parts_order === "text,image,code"')
    wait_for_preview(editor)
    # On a phone a button between two parts swaps them
    request, _ = changed(editor, lambda: editor.click('#ltb [data-oswap="0"]'))
    assert request['parts_order'] == 'image,text,code'
    assert along(editor, 'image', 'code', 'line') == ['image', 'line', 'code']


def test_switch_the_direction(editor):  # noqa: F811
    with_all_parts(editor)
    request, _ = changed(editor, lambda: editor.click('#ltb [data-odir="column"]'))
    assert (request['parts_order'], request['parts_direction']) == ('image,text,code', 'column')
    assert direction(editor) == 'column'
    image, line, code = part(editor, 'image'), part(editor, 'line'), part(editor, 'code')
    assert image[3] <= line[1] and line[3] <= code[1]
    # The image's toolbar has the same order
    editor.click('#picks .pk[data-part="image"]')
    editor.wait_for_selector('#ltb [data-imode]')
    assert chips(editor) == ['image', 'text', 'code'] and direction(editor) == 'column'


def test_the_order_is_named_on_the_phone_too(editor):  # noqa: F811
    with_all_parts(editor)
    assert editor.inner_text('#ltb .order .olabel') == 'Order'
    editor.set_viewport_size({'width': 390, 'height': 844})
    editor.wait_for_timeout(300)
    assert editor.is_visible('#ltb .order .olabel')
    # The word and the chips in one row within the screen
    word, chips_box = editor.locator('#ltb .order .olabel').bounding_box(), editor.locator('#ltb .ochips').bounding_box()
    assert abs((word['y'] + word['height'] / 2) - (chips_box['y'] + chips_box['height'] / 2)) <= 2
    assert word['x'] >= 0 and chips_box['x'] + chips_box['width'] <= 390


def test_the_order_needs_two_parts(editor):  # noqa: F811
    editor.evaluate(RECORD)
    # A code alone has no order, with text it has one
    changed(editor, lambda: editor.click('#addCode'))
    editor.wait_for_selector('#ltb [data-kind]')
    assert chips(editor) == []
    editor.click('#field')
    editor.keyboard.type('Pantry')
    wait_for_preview(editor)
    editor.click('#picks .pk[data-part="code"]')
    editor.wait_for_selector('#ltb [data-kind]')
    assert sorted(chips(editor)) == ['code', 'text']


def test_a_saved_label_keeps_its_order(editor):  # noqa: F811
    with_all_parts(editor)
    changed(editor, lambda: editor.click('#ltb [data-oswap="1"]'))
    editor.click('#save')
    editor.fill('#saveName', 'Ordered parts')
    editor.click('#saveGo')
    editor.wait_for_function('n => labelEditor.S.saved.some(s => s.title === n)', arg='Ordered parts')
    editor.wait_for_selector('.dialog', state='detached')
    editor.click('#newLabel')
    editor.wait_for_function('() => labelEditor.S.edit.title !== "Ordered parts"')
    search_and_open(editor, 'Ordered parts')
    editor.wait_for_function('() => labelEditor.S.edit.title === "Ordered parts"')
    wait_for_preview(editor)
    assert editor.evaluate('() => labelEditor.S.edit.design.parts_order') == 'image,code,text'
    editor.click('#picks .pk[data-part="code"]')
    editor.wait_for_selector('#ltb [data-opart]')
    assert chips(editor) == ['image', 'code', 'text']
    assert along(editor, 'image', 'code', 'line') == ['image', 'code', 'line']


def test_a_label_with_a_side_shows_its_order(editor, server):  # noqa: F811
    for side, order, way in (('right', ['text', 'code'], 'row'), ('below', ['text', 'code'], 'column'), ('above', ['code', 'text'], 'column')):
        title = f'Code {side}'
        editor.request.post(server + '/labeldesigner/api/repository/save', headers={'Content-Type': 'application/json'},
                            data=json.dumps({'name': f'Code_{side}.json', 'title': title, 'label_size': '62', 'orientation': 'standard',
                                             'print_type': 'qrcode_text', 'code_text': URL, 'image_position': side,
                                             'text': [{'text': 'Pantry', 'size': '40', 'font': 'DejaVu Sans,Book', 'align': 'left'}]}))
        editor.click('#newLabel')
        search_and_open(editor, title)
        editor.wait_for_function('t => labelEditor.S.edit.title === t', arg=title)
        wait_for_preview(editor)
        editor.click('#picks .pk[data-part="code"]')
        editor.wait_for_selector('#ltb [data-opart]')
        editor.wait_for_function('o => [...document.querySelectorAll("#ltb [data-opart]")].map(e => e.dataset.opart).join() === o', arg=','.join(order))
        assert direction(editor) == way
        # Shown, not changed
        assert editor.evaluate('() => labelEditor.S.edit.design.image_position') == side


def test_a_label_opened_shows_its_own_order_before_its_preview(editor, server):  # noqa: F811
    # The label before had another order and direction
    with_all_parts(editor)
    changed(editor, lambda: editor.click('#ltb [data-oswap="1"]'))
    editor.request.post(server + '/labeldesigner/api/repository/save', headers={'Content-Type': 'application/json'},
                        data=json.dumps({'name': 'Code_below.json', 'title': 'Code below', 'label_size': '62', 'orientation': 'standard',
                                         'print_type': 'qrcode_text', 'code_text': URL, 'image_position': 'below',
                                         'text': [{'text': 'Below', 'size': '40', 'font': 'DejaVu Sans,Book', 'align': 'left'}]}))
    # Its previews wait until they are let through
    held, released = [], []
    editor.route('**/api/preview', lambda route: route.continue_() if released else held.append(route))
    search_and_open(editor, 'Code below')
    editor.click('#newDiscard')
    editor.wait_for_function('() => labelEditor.S.edit.title === "Code below"')
    editor.click('#addCode')
    editor.wait_for_selector('#ltb [data-opart]')
    assert chips(editor) == ['text', 'code'] and direction(editor) == 'column'
    released.append(True)
    for route in held:
        route.continue_()
    wait_for_preview(editor)
    editor.unroute('**/api/preview')
    assert chips(editor) == ['text', 'code'] and direction(editor) == 'column'



def test_the_text_in_the_picture(editor):  # noqa: F811
    editor.evaluate(RECORD)
    type_label(editor, 'DEF')
    with editor.expect_file_chooser() as chooser:
        editor.click('#addImage')
    changed(editor, lambda: chooser.value.set_files(files=[{'name': 'black.png', 'mimeType': 'image/png', 'buffer': png(400, 400)}]))
    editor.wait_for_function('() => document.querySelectorAll("#ltb [data-opart]").length === 2')
    request, _ = changed(editor, lambda: editor.click('#ltb [data-odir="behind"]'))
    assert (request['image_position'], request['parts_order'], request['parts_direction']) == ('behind', '', '')
    # At the bottom, standing out from the picture, without a setting
    line, = json.loads(request['text'])
    assert request['vertical_align'] == 'bottom' and line['outline'] is True and line['glow'] is True
    # The order has no say in it, the place of the text has
    assert direction(editor) == 'behind' and editor.locator('#ltb .ochips').is_hidden()
    assert editor.get_attribute('#ltb [data-tpos].on', 'data-tpos') == 'bottom'
    assert editor.get_attribute('#ltb [data-standout]', 'aria-pressed') == 'true'
    image, text = part(editor, 'image'), part(editor, 'line')
    assert image[0] < text[0] and text[2] < image[2] and (image[1] + image[3]) / 2 < text[1] and text[3] < image[3]
    request, _ = changed(editor, lambda: editor.click('#ltb [data-tpos="top"]'))
    assert request['vertical_align'] == 'top'
    assert part(editor, 'line')[3] < (image[1] + image[3]) / 2

    # Dragged down to the bottom third of the picture, without picking it
    # (let go of the picture first, its toolbar is over the text at the top)
    editor.click('#stage', position={'x': 40, 'y': 400})
    editor.wait_for_selector('#ltb', state='hidden')

    def drag(to=.85, aside=0):
        box, picture = editor.locator('#picks .pk[data-i="0"]').bounding_box(), editor.locator('#picks .pk[data-part="image"]').bounding_box()
        editor.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        editor.mouse.down()
        editor.mouse.move(box['x'] + box['width'] / 2 + aside, picture['y'] + picture['height'] * to, steps=8)
        editor.mouse.up()
    # As right after In picture, its preview is shown again without asking the server
    drag()
    editor.wait_for_function('() => labelEditor.S.edit.design.vertical_align === "bottom"')
    assert editor.evaluate('() => labelEditor.editorUI.pick') is None
    # Let go of beside the label, the next part picked with the keyboard is picked
    wait_for_preview(editor)
    drag(aside=editor.locator('#picks .pk[data-part="image"]').bounding_box()['width'])
    editor.focus('#picks .pk[data-i="0"]')
    editor.keyboard.press('Enter')
    editor.wait_for_function('() => labelEditor.editorUI.pick && labelEditor.editorUI.pick.index === 0')
    editor.click('#stage', position={'x': 40, 'y': 400})
    editor.wait_for_selector('#ltb', state='hidden')
    # All lines stand out or none
    editor.click('#picks .pk[data-part="image"]', position={'x': 6, 'y': 6})
    editor.wait_for_selector('#ltb [data-standout]')
    request, _ = changed(editor, lambda: editor.click('#ltb [data-standout]'))
    assert not {'outline', 'glow'} & set(json.loads(request['text'])[0])
    # Each line on its own in its menu
    editor.click('#picks .pk[data-i="0"]')
    editor.wait_for_selector('#field .ln.on[data-i="0"]')
    editor.click('#ltb [data-more]')
    lines = json.loads(changed(editor, lambda: editor.click('.line-menu [data-act="outline"]'))[0]['text'])
    assert lines[0]['outline'] is True and 'glow' not in lines[0]
    # The menu stays open for the next; both on, the label is as previewed before
    editor.click('.line-menu [data-act="glow"]')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].glow === true && labelEditor.S.edit.design.text[0].outline === true')
    # Back beside the picture, picked next to its text: the line keeps them
    # for the picture, they are not drawn
    editor.click('#picks .pk[data-part="image"]', position={'x': 6, 'y': 6})
    editor.wait_for_selector('#ltb [data-odir="row"]')
    request, _ = changed(editor, lambda: editor.click('#ltb [data-odir="row"]'))
    assert request['image_position'] == '' and 'outline' not in json.loads(request['text'])[0]
    assert editor.evaluate('() => labelEditor.S.edit.design.text[0].glow') is True
    assert editor.locator('#ltb [data-tpos], #ltb [data-standout]').count() == 0
    # Beside it the menu has neither
    editor.click('#picks .pk[data-i="0"]')
    editor.click('#ltb [data-more]')
    assert editor.locator('.line-menu [data-act="outline"]').count() == 0


@pytest.mark.parametrize('place', ['top', 'center'])
def test_the_text_goes_back_to_its_place_beside_the_picture(editor, place):  # noqa: F811
    editor.evaluate(RECORD)
    type_label(editor, 'DEF')
    with editor.expect_file_chooser() as chooser:
        editor.click('#addImage')
    changed(editor, lambda: chooser.value.set_files(files=[{'name': 'black.png', 'mimeType': 'image/png', 'buffer': png(400, 400)}]))
    editor.wait_for_selector('#ltb [data-odir="behind"]')
    # As Position in Advanced places it on a die-cut label
    editor.evaluate('place => { labelEditor.S.edit.design.vertical_align = place; }', place)
    request, _ = changed(editor, lambda: editor.click('#ltb [data-odir="behind"]'))
    assert request['vertical_align'] == 'bottom'
    for direction in ('row', 'column'):
        request, _ = changed(editor, lambda: editor.click(f'#ltb [data-odir="{direction}"]'))
        assert request['image_position'] == '' and request['vertical_align'] == place
        if direction == 'row':
            # Shown again as before, without asking the server
            editor.click('#ltb [data-odir="behind"]')
            editor.wait_for_function('() => labelEditor.S.edit.design.vertical_align === "bottom"')


def in_the_picture(page, *lines):
    """A label of lines in a picture, the text in it, the picture picked."""
    page.evaluate(RECORD)
    type_label(page, *lines)
    with page.expect_file_chooser() as chooser:
        page.click('#addImage')
    changed(page, lambda: chooser.value.set_files(files=[{'name': 'black.png', 'mimeType': 'image/png', 'buffer': png(400, 400)}]))
    page.wait_for_selector('#ltb [data-odir="behind"]')
    changed(page, lambda: page.click('#ltb [data-odir="behind"]'))


def test_in_picture_again_leaves_the_text_as_it_is(editor):  # noqa: F811
    in_the_picture(editor, 'DEF')
    changed(editor, lambda: editor.click('#ltb [data-tpos="top"]'))
    changed(editor, lambda: editor.click('#ltb [data-standout]'))
    editor.click('#ltb [data-odir="behind"]')
    assert editor.evaluate('() => [labelEditor.S.edit.design.vertical_align, "outline" in labelEditor.S.edit.design.text[0]]') == ['top', False]
    # The last step undone is Stand out, nothing in between
    editor.click('#undo')
    editor.wait_for_function('() => labelEditor.S.edit.design.text[0].outline === true')
    assert editor.evaluate('() => labelEditor.S.edit.design.vertical_align') == 'top'
    # The distance to the text is the picture's own
    editor.click('#ltb [data-more]')
    assert editor.locator('[data-gap]').is_disabled()


def test_a_label_opened_in_the_picture_leaves_it_for_the_middle(editor):  # noqa: F811
    # Saved at the bottom of the picture, opened again: nothing to go back to
    in_the_picture(editor, 'DEF')
    editor.click('#save')
    editor.fill('#saveName', 'Picture card')
    editor.click('#saveGo')
    editor.wait_for_function('() => labelEditor.S.saved.some(s => s.title === "Picture card")')
    editor.wait_for_selector('.dialog', state='detached')
    editor.click('#newLabel')
    editor.wait_for_function('() => labelEditor.S.edit.title !== "Picture card"')
    search_and_open(editor, 'Picture card')
    editor.wait_for_function('() => labelEditor.S.edit.title === "Picture card"')
    wait_for_preview(editor)
    assert editor.evaluate('() => [labelEditor.S.edit.design.image_position, labelEditor.S.edit.design.vertical_align]') == ['behind', 'bottom']
    editor.click('#picks .pk[data-part="image"]', position={'x': 6, 'y': 6})
    editor.wait_for_selector('#ltb [data-odir="row"]')
    request, _ = changed(editor, lambda: editor.click('#ltb [data-odir="row"]'))
    assert request['image_position'] == '' and request.get('vertical_align', 'center') == 'center'


def test_lines_added_in_the_picture_stand_out_too(editor):  # noqa: F811
    in_the_picture(editor, 'DEF')
    editor.focus('#field')
    editor.keyboard.press('Control+End')
    editor.keyboard.press('Enter')
    editor.keyboard.type('GHI')
    editor.wait_for_function('() => labelEditor.S.edit.design.text.map(l => l.text).join() === "DEF,GHI"')
    assert editor.evaluate('() => labelEditor.S.edit.design.text.map(l => [l.outline, l.glow])') == [[True, True], [True, True]]
    wait_for_preview(editor)
    # The second line plain: Stand out is off, and on again for all
    editor.click('#picks .pk[data-i="1"]')
    editor.wait_for_selector('#field .ln.on[data-i="1"]')
    editor.click('#ltb [data-more]')
    editor.click('.line-menu [data-act="outline"]')
    editor.click('.line-menu [data-act="glow"]')
    editor.wait_for_function('() => !labelEditor.S.edit.design.text[1].outline && !labelEditor.S.edit.design.text[1].glow')
    editor.keyboard.press('Escape')
    wait_for_preview(editor)
    editor.click('#picks .pk[data-part="image"]', position={'x': 6, 'y': 6})
    editor.wait_for_selector('#ltb [data-standout]')
    assert editor.get_attribute('#ltb [data-standout]', 'aria-pressed') == 'false'
    # As shown before, without asking the server
    editor.click('#ltb [data-standout]')
    editor.wait_for_function('() => labelEditor.S.edit.design.text.every(l => l.outline === true && l.glow === true)')


def test_text_typed_again_in_the_picture_stands_out(editor):  # noqa: F811
    in_the_picture(editor, 'DEF', 'GHI')
    stands = '() => labelEditor.S.edit.design.text.every(l => l.outline === true && l.glow === true)'
    # All the text cleared and typed again
    editor.focus('#field')
    editor.keyboard.press('Control+a')
    editor.keyboard.press('Backspace')
    editor.wait_for_function('() => labelEditor.S.edit.design.text.map(l => l.text).join("") === ""')
    editor.keyboard.type('XYZ')
    editor.wait_for_function('() => labelEditor.S.edit.design.text.map(l => l.text).join() === "XYZ"')
    editor.wait_for_function(stands)
    # The last line removed, the line left for typing
    wait_for_preview(editor)
    editor.click('#picks .pk[data-i="0"]')
    editor.wait_for_selector('#field .ln.on[data-i="0"]')
    editor.click('#ltb [data-more]')
    editor.click('.line-menu [data-act="remove"]')
    editor.wait_for_function('() => labelEditor.S.edit.design.text.length === 1 && labelEditor.S.edit.design.text[0].text === ""')
    editor.wait_for_function(stands)
