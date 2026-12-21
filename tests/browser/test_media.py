"""Codes and images in the label designer at /labeldesigner/: adding
them, their toolbars, and several files or PDF pages."""
import base64
import contextlib
import io
import json
import os

import pytest
from PIL import Image

from app.labeldesigner import printer_settings
from tests.browser.helpers import DROPPED, clear_printed, png
from tests.browser.test_editor import editor, type_label, wait_for_preview  # noqa: F401
from tests.browser.test_gallery import reload, search_and_open
from tests.browser.test_settings import open_settings
from tests.browser.test_styles import printer_is
from tests.helpers import _on_paper, photo_like

PREVIEW = '**/api/preview'


def pdf(*sizes) -> bytes:
    pages = [Image.new('L', size, 'black') for size in sizes]
    out = io.BytesIO()
    pages[0].save(out, format='PDF', save_all=True, append_images=pages[1:], resolution=100)
    return out.getvalue()


# What the page sends to the server, as it hands it to fetch(): over CDP,
# Chrome leaves out the body of some requests with files
RECORD = """() => {
    window.sentForms = [];
    const original = window.fetch;
    window.fetch = (url, options = {}) => {
        const body = options.body;
        if (body && body.entries) {
            const fields = {}, files = [];
            for (const [key, value] of body.entries()) {
                if (value instanceof Blob) files.push(value.name);
                else fields[key] = value;
            }
            sentForms.push({ path: String(url).replace(/^.*\\/api/, ''), fields, files });
        }
        return original(url, options);
    };
}"""


@pytest.fixture
def media(editor):  # noqa: F811
    editor.evaluate(RECORD)
    return editor


def sent_to(page, path, action) -> tuple[dict, list]:
    """The fields and the names of the files the first request to path
    after an action has."""
    count = page.evaluate('() => sentForms.length')
    with page.expect_request(lambda r: r.url.endswith('/api' + path) and r.method == 'POST'):
        action()
    sent = page.evaluate('([count, path]) => sentForms.slice(count).find(f => f.path === path)', [count, path])
    return sent['fields'], sent['files']


def changed(page, action) -> tuple[dict, list]:
    """The preview request an action leads to."""
    fields, files = sent_to(page, '/preview', action)
    wait_for_preview(page)
    return fields, files


def part(page, name):
    return page.evaluate('name => labelEditor.editorUI.last.parts.find(p => p.part === name).box', name)


def design(page, key):
    return page.evaluate('key => labelEditor.S.edit.design[key]', key)


def test_add_a_code_and_change_its_kind_and_order(media):
    type_label(media, 'Shelf 3', 'spices')
    request, _ = changed(media, lambda: media.click('#addCode'))
    assert (request['print_type'], request['barcode_type']) == ('qrcode_text', 'QR')
    assert media.inner_text('#addCode') == 'Code added'
    # Its content is typed right away, a blank in it as in the text
    assert media.evaluate("() => document.activeElement.hasAttribute('data-ctext')")
    media.keyboard.type('https://example.com/[Shelf]')
    media.wait_for_function("() => labelEditor.S.edit.design.code_text === 'https://example.com/{{blank:Shelf}}'")
    wait_for_preview(media)
    request, _ = changed(media, lambda: media.select_option('#ltb [data-kind]', 'DATAMATRIX'))
    assert (request['barcode_type'], request['code_text']) == ('DATAMATRIX', 'https://example.com/{{blank:Shelf}}')
    assert 'Shelf' in json.loads(request['fields'])
    assert media.inner_text('#ltb .fsel span') == 'DataMatrix'
    assert media.eval_on_selector_all('#ltb [data-opart]', 'els => els.map(e => e.dataset.opart)') == ['code', 'text']
    request, _ = changed(media, lambda: media.click('#ltb [data-odir="column"]'))
    assert (request['parts_order'], request['parts_direction']) == ('code,text', 'column')
    assert part(media, 'code')[3] <= part(media, 'line')[1]
    # A click on a line of the label picks it, one on the code the code
    media.click('#picks .pk[data-part="line"][data-i="1"]')
    media.wait_for_selector('#ltb [data-font]')
    media.click('#picks .pk[data-part="code"]')
    media.wait_for_selector('#ltb [data-kind]')
    # Error correction where the kind of code has it
    media.click('#ltb [data-more]')
    assert 'set their own error correction' in media.inner_text('.media-menu')
    changed(media, lambda: media.select_option('#ltb [data-kind]', 'QR'))
    request, _ = changed(media, lambda: media.click('.media-menu [data-level="H"]'))
    assert request['qrcode_correction'] == 'H'
    # Removed, the label is one of text again, undone it has the code
    request, _ = changed(media, lambda: media.click('.media-menu [data-cremove]'))
    assert request['print_type'] == 'text'
    assert media.inner_text('#addCode') == 'Code'
    media.click('#undo')
    media.wait_for_function("() => labelEditor.S.edit.design.print_type === 'qrcode_text'")


def test_the_kinds_of_codes_come_with_the_page(editor, server):  # noqa: F811
    # The same the API lists, without asking it
    codes = editor.request.get(server + '/labeldesigner/api/barcodes').json()['codes']
    assert editor.evaluate('() => labelEditor.S.codes') == codes


def test_a_code_fitted_to_the_label_grows_from_its_size(media):
    type_label(media, 'Box 7')
    changed(media, lambda: media.click('#addCode'))
    fitted = part(media, 'code')
    media.click('#ltb [data-csize="1"]')
    media.wait_for_function("() => labelEditor.S.edit.design.image_fit === '0'")
    wait_for_preview(media)
    box = part(media, 'code')
    # One dot larger than fitted, not the size of a dot it had before
    assert fitted[2] - fitted[0] < box[2] - box[0] < (fitted[2] - fitted[0]) * 1.2
    assert media.input_value('#ltb [data-csizein]') == design(media, 'qrcode_size')


def test_a_code_too_small_to_scan_is_said_until_it_grows(media):
    media.set_viewport_size({'width': 1600, 'height': 924})
    type_label(media, 'Box 7')
    changed(media, lambda: media.click('#addCode'))
    assert 'Everything fits' in media.inner_text('#fits')
    # Dots of 2 dots of the printer are too small
    request, _ = changed(media, lambda: (media.fill('#ltb [data-csizein]', '2'), media.press('#ltb [data-csizein]', 'Enter')))
    assert (request['image_fit'], request['qrcode_size']) == ('0', '2')
    # Of a size set, shorter text would not make it larger
    assert media.inner_text('#fits').strip() == 'This code may be too small to scan. Make it larger.'
    request, _ = changed(media, lambda: media.click('#ltb [data-csize="1"]'))
    assert request['qrcode_size'] == '3'
    assert 'Everything fits' in media.inner_text('#fits')
    assert 'too small' not in media.inner_text('#fits')


def test_add_an_image_and_change_its_colors_and_size(media):
    type_label(media, 'Shelf 3')
    with media.expect_file_chooser() as chooser:
        media.click('#addImage')
    request, files = changed(media, lambda: chooser.value.set_files(files=[{'name': 'black.png', 'mimeType': 'image/png', 'buffer': png(400, 200)}]))
    assert (request['print_type'], files) == ('image', ['black.png'])
    assert media.inner_text('#addImage') == 'Image added'
    media.wait_for_selector('#ltb [data-imode]')
    request, _ = changed(media, lambda: media.click('#ltb [data-imode="black_and_white"]'))
    assert request['image_mode'] == 'black_and_white'
    # Red and color need black and red tape, the colors of color tape are not offered
    assert media.is_disabled('#ltb [data-imode="red_and_black"]') and media.is_disabled('#ltb [data-imode="colored"]')
    assert media.locator('#ltb [data-icolors]').count() == 0
    assert pressed(media, '[data-imode]') == ['true', 'false', 'false', 'false']
    # Printed as made, shown so
    assert media.eval_on_selector('#labelImg', 'img => getComputedStyle(img).filter') == 'none'
    # Scaled, it starts as large as it was fitted
    fitted = part(media, 'image')
    media.click('#ltb [data-fit="0"]')
    media.wait_for_function("() => labelEditor.S.edit.design.image_fit === '0'")
    wait_for_preview(media)
    assert abs(part(media, 'image')[2] - fitted[2]) <= (fitted[2] - fitted[0]) * .02
    scale = int(design(media, 'image_scaling_factor'))
    request, _ = changed(media, lambda: media.click('#ltb [data-scale="1"]'))
    assert (request['image_fit'], request['image_scaling_factor']) == ('0', str(scale + 10))
    request, _ = changed(media, lambda: media.click('#ltb [data-turn]'))
    assert request['image_rotation'] == '90'
    media.click('#ltb [data-more]')
    request, _ = changed(media, lambda: media.click('.media-menu [data-crop]'))
    assert request['image_crop'] == '1'


def test_a_pdf_of_two_pages_steps_through_them(media):
    media.route('**/api/print', lambda route: route.fulfill(content_type='application/json', body='{"success": true}'))
    request, files = changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': 'two.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100), (100, 200))}]))
    assert (request['print_type'], files) == ('image', ['two.pdf'])
    assert media.inner_text('#addImage') == 'PDF added'
    # Its first page only, as before pages are chosen
    assert media.is_hidden('#ltb .unit-step')
    media.click('#ltb [data-more]')
    media.wait_for_selector('.media-menu:has-text("This PDF has 2 pages")')
    request, _ = changed(media, lambda: media.click('.media-menu [data-allpages]'))
    assert request['pdf_pages'] == 'all'
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 2")')
    first = media.eval_on_selector('#labelImg', 'img => [img.naturalWidth, img.naturalHeight]')
    request, files = changed(media, lambda: media.click('#ltb [data-unit="1"]'))
    assert (request['pdf_pages'], files) == ('2', ['two.pdf'])
    assert media.inner_text('#ltb [data-unitof]') == '2 of 2'
    assert media.eval_on_selector('#labelImg', 'img => [img.naturalWidth, img.naturalHeight]') != first
    fields, files = sent_to(media, '/print', lambda: media.click('#print'))
    assert (fields['pdf_pages'], files) == ('all', ['two.pdf'])


@pytest.mark.parametrize('way', ['paste', 'drop'])
def test_several_images_dropped_or_pasted(media, way):
    type_label(media, 'Box 7')
    media.evaluate("""async way => {
        const data = new DataTransfer();
        for (const [name, width] of [['one.png', 200], ['two.png', 100], ['three.png', 300]]) {
            const canvas = document.createElement('canvas');
            canvas.width = width;
            canvas.height = 100;
            canvas.getContext('2d').fillRect(10, 10, width - 20, 80);
            const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
            data.items.add(new File([blob], name, { type: 'image/png' }));
        }
        if (way === 'paste') document.body.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
        else document.querySelector('#stage').dispatchEvent(new DragEvent('drop', { dataTransfer: data, bubbles: true, cancelable: true }));
    }""", way)
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 3")')
    wait_for_preview(media)
    assert media.inner_text('#addImage') == '3 images'
    _, files = changed(media, lambda: media.click('#ltb [data-unit="1"]'))
    assert files == ['two.png']
    # The file shown stays shown when another one is removed
    media.click('#ltb [data-more]')
    media.click('.media-menu [data-unfile="0"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 2")')
    assert media.evaluate('() => labelEditor.S.edit.design.image.name') == 'two.png'
    assert media.inner_text('#addImage') == '2 images'


@pytest.mark.parametrize('key', ['Delete', 'Backspace'])
def test_the_delete_key_keeps_its_meaning_while_typing(media, key):
    back = key == 'Backspace'
    type_label(media, 'Box 7')
    changed(media, lambda: media.set_input_files('#imageFile', files=[{'name': 'photo.png', 'mimeType': 'image/png', 'buffer': png()}]))
    # In the text, the key takes away a letter only
    media.click('#picks .pk[data-part="line"][data-i="0"]')
    media.keyboard.press('End' if back else 'Home')
    changed(media, lambda: media.keyboard.press(key))
    assert (design(media, 'print_type'), design(media, 'text')[0]['text']) == ('image', 'Box ' if back else 'ox 7')
    # Nor while Advanced is open, the focus in it or nowhere
    media.click('#picks .pk[data-part="image"]')
    media.wait_for_selector('#ltb [data-imode]')
    media.click('#advBtn')
    media.wait_for_selector('#adv:not([hidden])')
    assert media.evaluate('() => labelEditor.editorUI.pick.part') == 'image'
    for focus in ["document.querySelector('#adv [data-close-adv]').focus()", 'document.activeElement.blur()']:
        media.evaluate(f'() => {focus}')
        media.keyboard.press(key)
        assert design(media, 'print_type') == 'image'
    media.click('#adv [data-close-adv]')
    media.wait_for_selector('#adv', state='hidden')
    # Nor while the content of a code is typed
    changed(media, lambda: media.click('#addCode'))
    media.keyboard.type('AB')
    media.wait_for_function("() => labelEditor.S.edit.design.code_text === 'AB'")
    wait_for_preview(media)
    media.keyboard.press('End' if back else 'Home')
    media.keyboard.press(key)
    media.wait_for_function('t => labelEditor.S.edit.design.code_text === t', arg='A' if back else 'B')
    wait_for_preview(media)
    assert design(media, 'print_type') == 'image_qrcode_text'


@pytest.mark.parametrize('key', ['Delete', 'Backspace'])
def test_the_delete_key_removes_the_picked_image_or_code(media, key):
    type_label(media, 'Box 7')
    changed(media, lambda: media.set_input_files('#imageFile', files=[{'name': 'photo.png', 'mimeType': 'image/png', 'buffer': png()}]))
    media.click('#picks .pk[data-part="image"]')
    media.wait_for_selector('#ltb [data-imode]')
    request, _ = changed(media, lambda: media.keyboard.press(key))
    assert (request['print_type'], design(media, 'image')) == ('text', None)
    assert media.inner_text('#addImage') == 'Image'
    media.click('#undo')
    media.wait_for_function("() => labelEditor.S.edit.design.print_type === 'image'")
    wait_for_preview(media)
    changed(media, lambda: media.click('#addCode'))
    media.click('#picks .pk[data-part="code"]')
    media.wait_for_selector('#ltb [data-kind]')
    request, _ = changed(media, lambda: media.keyboard.press(key))
    assert request['print_type'] == 'image'
    assert media.inner_text('#addCode') == 'Code'
    # A part picked that is gone already changes nothing
    media.evaluate("() => { labelEditor.editorUI.pick = { part: 'code' }; document.activeElement.blur(); }")
    media.keyboard.press(key)
    assert media.evaluate("() => [labelEditor.editorUI.pick.part, document.querySelector('#labelbox').classList.contains('busy')]") == ['code', False]


def file_names(page) -> list:
    return page.evaluate('() => [labelEditor.S.edit.design.image, ...(labelEditor.S.edit.design.more_images || [])].map(f => f.name)')


@pytest.mark.parametrize('way', ['key', 'menu'])
def test_removing_the_image_takes_only_the_one_shown(media, way):
    def remove():
        if way == 'key':
            media.keyboard.press('Delete')
            return
        media.click('#ltb [data-more]')
        media.click('.media-menu [data-iremove]')
        assert not media.query_selector('.media-menu')
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': name, 'mimeType': 'image/png', 'buffer': png(width, 100)} for name, width in [('one.png', 200), ('two.png', 100), ('three.png', 300)]]))
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 3")')
    changed(media, lambda: media.click('#ltb [data-unit="1"]'))
    media.click('#picks .pk[data-part="image"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("2 of 3")')
    remove()
    assert file_names(media) == ['one.png', 'three.png']
    # The next one is shown in its place, then the one before the last
    media.wait_for_selector('#ltb [data-unitof]:text-is("2 of 2")')
    wait_for_preview(media)
    remove()
    assert file_names(media) == ['one.png']
    wait_for_preview(media)
    media.wait_for_selector('#ltb [data-imode]')
    request, _ = changed(media, remove)
    assert (request['print_type'], design(media, 'image')) == ('text', None)


def test_the_image_shown_is_removed_while_no_preview_answers(media):
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': f'{name}.png', 'mimeType': 'image/png', 'buffer': png(width, 100)} for name, width in [('one', 200), ('two', 100), ('three', 300), ('four', 150)]]))
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 4")')
    # Removed one after the other while no preview answers
    release = holding(media, lambda: media.click('#ltb [data-unit="-1"]'))
    media.wait_for_selector('#ltb [data-unitof]:text-is("4 of 4")')
    media.click('#ltb [data-more]')
    media.click('.media-menu [data-unfile="0"]')
    media.click('.media-menu [data-unfile="0"]')
    media.click('.media-menu [data-iremove]')
    assert file_names(media) == ['three.png']
    release()
    wait_for_preview(media)


def test_undo_after_a_removal_shows_the_same_file(media):
    # Of two same files, the second one
    same = png(200, 100)
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': 'one.png', 'mimeType': 'image/png', 'buffer': same},
        {'name': 'two.png', 'mimeType': 'image/png', 'buffer': png(100, 100)},
        {'name': 'copy.png', 'mimeType': 'image/png', 'buffer': same}]))
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 3")')
    media.click('#ltb [data-unit="-1"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("3 of 3")')
    wait_for_preview(media)
    media.click('#ltb [data-more]')
    media.click('.media-menu [data-unfile="1"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("2 of 2")')
    wait_for_preview(media)
    media.click('#undo')
    media.wait_for_selector('#ltb [data-unitof]:text-is("3 of 3")')
    assert file_names(media) == ['one.png', 'two.png', 'copy.png']
    assert media.get_attribute('#ltb [data-unitof]', 'title') == 'copy.png'
    wait_for_preview(media)
    media.click('#picks .pk[data-part="image"]')
    media.keyboard.press('Delete')
    assert file_names(media) == ['one.png', 'two.png']


def fail_previews_of(page, name):
    """The previews that send the file of this name fail, e.g. the one that
    counts the pages of a PDF, the last file."""
    def answer(route):
        if f'filename="{name}"'.encode() in (route.request.post_data_buffer or b''):
            route.fulfill(status=400, json={'success': False, 'message': 'The preview could not be made'})
        else:
            route.continue_()
    page.route(PREVIEW, answer)
    return lambda: page.unroute(PREVIEW, answer)


def test_undo_keeps_the_file_shown_while_a_pdf_is_not_counted(media):
    done = fail_previews_of(media, 'x.pdf')
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': 'y.png', 'mimeType': 'image/png', 'buffer': png(200, 100)},
        {'name': 'z.png', 'mimeType': 'image/png', 'buffer': png(100, 100)},
        {'name': 'x.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100), (100, 200))}]))
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 3")')
    changed(media, lambda: media.click('#ltb [data-unit="1"]'))
    media.click('#ltb [data-more]')
    media.click('.media-menu [data-unfile="0"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 2")')
    wait_for_preview(media)
    media.click('#undo')
    media.wait_for_selector('#ltb [data-unitof]:text-is("2 of 3")')
    assert media.get_attribute('#ltb [data-unitof]', 'title') == 'z.png'
    done()


def test_undone_pdf_pages_are_followed_without_a_preview(media):
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': 'pages.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100), (100, 200), (150, 150))},
        {'name': 'y.png', 'mimeType': 'image/png', 'buffer': png(300, 100)}]))
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 2")')
    media.click('#ltb [data-more]')
    media.fill('.media-menu [data-pages]', 'all')
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 4")')
    wait_for_preview(media)
    # After a visit no preview is at hand for the step undone
    reload(media)
    media.click('#picks .pk[data-part="image"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 4")')
    media.route(PREVIEW, lambda route: route.fulfill(status=400, json={'success': False, 'message': 'The preview could not be made'}))
    media.click('#undo')
    media.wait_for_function("() => labelEditor.S.edit.design.pdf_pages === ''")
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 2")')
    media.unroute(PREVIEW)


def test_the_pages_of_several_pdfs_are_counted_at_once(media):
    held = []

    def hold(route):
        body = route.request.post_data_buffer or b''
        if b'filename="a.pdf"' in body or b'filename="b.pdf"' in body:
            held.append(route)
        else:
            route.continue_()
    media.route(PREVIEW, hold)
    media.set_input_files('#imageFile', files=[
        {'name': 'c.png', 'mimeType': 'image/png', 'buffer': png(200, 100)},
        {'name': 'a.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100))},
        {'name': 'b.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((100, 200))}])
    for _ in range(100):
        if len(held) == 2:
            break
        media.wait_for_timeout(50)
    assert len(held) == 2
    for route in held:
        route.continue_()
    media.unroute(PREVIEW, hold)
    wait_for_preview(media)


def test_more_pdf_pages_keep_the_file_shown(media):
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': 'pages.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100), (100, 200), (150, 150))},
        {'name': 'x.png', 'mimeType': 'image/png', 'buffer': png(100, 100)},
        {'name': 'y.png', 'mimeType': 'image/png', 'buffer': png(300, 100)}]))
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 3")')
    changed(media, lambda: media.click('#ltb [data-unit="-1"]'))
    media.wait_for_selector('#ltb [data-unitof]:text-is("3 of 3")')
    media.click('#ltb [data-more]')
    media.fill('.media-menu [data-pages]', 'all')
    media.wait_for_selector('#ltb [data-unitof]:text-is("5 of 5")')
    assert media.get_attribute('#ltb [data-unitof]', 'title') == 'y.png'


def test_a_count_for_files_removed_meanwhile_is_dropped(media):
    # The pages of x.pdf are counted from a preview of it alone, held back here
    held = []

    def answer(route):
        if b'filename="x.pdf"' in (route.request.post_data_buffer or b''):
            held.append(route)
        else:
            route.continue_()
    media.route(PREVIEW, answer)
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': f'{name}.png', 'mimeType': 'image/png', 'buffer': png(width, 100)} for name, width in [('a', 200), ('c', 100), ('d', 300)]]
        + [{'name': 'x.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100))}]))
    for _ in range(100):
        if held:
            break
        media.wait_for_timeout(50)
    assert held
    # Removed, back and gone again, the files left are known without a count
    media.click('#ltb [data-more]')
    media.click('.media-menu [data-unfile="3"]')
    media.click('#undo')
    media.click('#redo')
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 3")')
    changed(media, lambda: media.click('#ltb [data-unit="-1"]'))
    media.click('#ltb [data-more]')
    media.click('.media-menu [data-unfile="0"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("2 of 2")')
    with media.expect_response(lambda r: r.url.endswith('/api/preview')):
        held[0].continue_()
    media.wait_for_timeout(300)
    wait_for_preview(media)
    assert (media.inner_text('#ltb [data-unitof]'), media.get_attribute('#ltb [data-unitof]', 'title')) == ('2 of 2', 'd.png')
    media.unroute(PREVIEW, answer)


def test_a_drop_zone_of_its_own_keeps_its_drop_effect(media):
    media.click('#tabs [data-tab="settings"]')
    media.wait_for_function("() => document.body.dataset.view === 'settings'")
    assert media.evaluate("""() => {
        const zone = document.body.appendChild(document.createElement('div'));
        zone.addEventListener('dragover', e => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; });
        const data = new DataTransfer();
        data.items.add(new File(['x'], 'other.png', { type: 'image/png' }));
        // Outside a real drag the browser keeps none, this one keeps what it is told
        let effect = 'none';
        Object.defineProperty(data, 'dropEffect', { get: () => effect, set: v => { effect = v; } });
        const e = new DragEvent('dragover', { dataTransfer: data, bubbles: true, cancelable: true });
        zone.dispatchEvent(e);
        zone.remove();
        return e.dataTransfer.dropEffect;
    }""") == 'copy'


def test_a_failed_preview_keeps_the_file_shown_for_the_next_removal(media):
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': f'{name}.png', 'mimeType': 'image/png', 'buffer': png(width, 100)} for name, width in [('one', 200), ('two', 100), ('three', 300)]]))
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 3")')
    media.route(PREVIEW, lambda route: route.fulfill(status=400, json={'success': False, 'message': 'The preview could not be made'}))
    sent_to(media, '/preview', lambda: media.click('#ltb [data-unit="-1"]'))
    media.wait_for_selector('#ltb [data-unitof]:text-is("3 of 3")')
    media.click('#ltb [data-more]')
    # The preview asks for the file shown, the menu and the stepper show it
    _, files = sent_to(media, '/preview', lambda: media.click('.media-menu [data-unfile="0"]'))
    assert files == ['three.png']
    media.wait_for_selector('.media-menu li.on:has-text("three.png")')
    assert media.inner_text('#ltb [data-unitof]') == '2 of 2'
    media.click('.media-menu [data-iremove]')
    assert file_names(media) == ['two.png']
    media.unroute(PREVIEW)


def test_of_two_same_files_the_one_shown_stays_shown(media):
    same = png(200, 100)
    changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': 'one.png', 'mimeType': 'image/png', 'buffer': same},
        {'name': 'two.png', 'mimeType': 'image/png', 'buffer': png(100, 100)},
        {'name': 'copy.png', 'mimeType': 'image/png', 'buffer': same}]))
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 3")')
    media.click('#ltb [data-unit="-1"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("3 of 3")')
    wait_for_preview(media)
    media.click('#ltb [data-more]')
    media.click('.media-menu [data-unfile="1"]')
    media.wait_for_selector('#ltb [data-unitof]:text-is("2 of 2")')
    wait_for_preview(media)
    assert media.inner_text('#ltb [data-unitof]') == '2 of 2'
    media.click('.media-menu [data-iremove]')
    assert file_names(media) == ['one.png']


@pytest.mark.parametrize('over', ['templates', 'menu', 'settings'])
def test_the_delete_key_leaves_the_image_behind_a_dialog_a_menu_or_another_view(media, over):
    changed(media, lambda: media.set_input_files('#imageFile', files=[{'name': 'photo.png', 'mimeType': 'image/png', 'buffer': png()}]))
    media.click('#picks .pk[data-part="image"]')
    media.wait_for_selector('#ltb [data-imode]')
    if over == 'templates':
        media.click('#tabs [data-tab="templates"]')
        media.wait_for_selector('#layer:not([hidden]) .tpl')
    elif over == 'menu':
        media.click('#ltb [data-more]')
        media.wait_for_selector('.media-menu')
    else:
        media.click('#tabs [data-tab="settings"]')
        media.wait_for_function("() => document.body.dataset.view === 'settings'")
    media.evaluate('() => document.activeElement.blur()')
    assert media.evaluate('() => labelEditor.editorUI.pick.part') == 'image'
    media.keyboard.press('Backspace')
    media.wait_for_timeout(200)
    assert (design(media, 'print_type'), file_names(media)) == ('image', ['photo.png'])
    if over != 'menu':
        # A file dropped there is neither taken nor opened by the browser
        assert media.evaluate(DROPPED) == [True, True]
        assert file_names(media) == ['photo.png']


def test_a_light_image_offers_stronger_contrast(media):
    # The server tells so for light images on color tape
    def faint(route):
        response = route.fetch()
        route.fulfill(response=response, headers={**response.headers, 'x-image-faint': '1'})
    media.route(PREVIEW, faint)
    media.set_input_files('#imageFile', files=[{'name': 'light.png', 'mimeType': 'image/png', 'buffer': png()}])
    media.wait_for_selector('#fits:has-text("This image looks light")')
    media.unroute(PREVIEW)
    request, _ = changed(media, lambda: media.click('#fits [data-fix="contrast"]'))
    assert request['image_contrast'] == '1'
    assert 'Everything fits' in media.inner_text('#fits')


def colors_on(page) -> list:
    return page.eval_on_selector_all('#ltb [data-icolors].on', 'bs => bs.map(b => b.dataset.icolors)')


def pressed(page, buttons) -> list:
    return page.eval_on_selector_all(f'#ltb {buttons}', 'bs => bs.map(b => b.getAttribute("aria-pressed"))')


def with_photo_on_color_tape(page):
    printer_is(page, 'VC-500W', 'vc25')
    page.evaluate(RECORD)
    changed(page, lambda: page.set_input_files('#imageFile', files=[{'name': 'photo.png', 'mimeType': 'image/png', 'buffer': png()}]))
    page.wait_for_selector('#ltb [data-icolors]')


def test_an_image_on_color_tape_prints_natural_vivid_or_strong(media):
    with_photo_on_color_tape(media)
    assert media.eval_on_selector_all('#ltb [data-icolors]', 'bs => bs.map(b => [b.textContent, b.title])') == [
        ['Natural', 'Colors as in the photo'], ['Vivid', 'Brighter colors'], ['Strong', 'Stronger contrast, for light drawings']]
    assert media.get_attribute('#ltb .seg:has([data-icolors])', 'title') == 'Colors'
    assert colors_on(media) == ['vivid'] and media.locator('#ltb [data-imode], #ltb [data-contrast]').count() == 0
    assert 'Full color' not in media.inner_text('#ltb')
    assert pressed(media, '[data-icolors]') == ['false', 'true', 'false']
    for choice, colors, contrast in (('natural', 'natural', '0'), ('strong', 'vivid', '1')):
        request, _ = changed(media, lambda: media.click(f'#ltb [data-icolors="{choice}"]'))
        assert (request['image_colors'], request['image_contrast']) == (colors, contrast)
        assert colors_on(media) == [choice]
        assert pressed(media, '[data-icolors]') == [str(choice == v).lower() for v in ('natural', 'vivid', 'strong')]
    # Shown before, its preview is kept
    media.click('#ltb [data-icolors="vivid"]')
    media.wait_for_function("() => labelEditor.S.edit.design.image_colors === 'vivid' && labelEditor.S.edit.design.image_contrast === '0'")
    assert colors_on(media) == ['vivid']


def test_a_label_on_color_tape_is_shown_as_printed(media):
    # The server sends it as made, the printer saturates it, the page shows
    # it so with the colors the server tells
    with_photo_on_color_tape(media)
    assert media.eval_on_selector('#labelImg', 'img => getComputedStyle(img).filter') == 'url("#printed-0")'
    colors = [(224, 172, 140), (198, 134, 100), (70, 110, 200), (90, 150, 100), (128, 128, 128)]
    shown = media.evaluate("""colors => {
        const canvas = document.createElement('canvas');
        canvas.width = colors.length;
        canvas.height = 1;
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        ctx.filter = getComputedStyle(document.querySelector('#labelImg')).filter;
        colors.forEach(([r, g, b], i) => { ctx.fillStyle = `rgb(${r}, ${g}, ${b})`; ctx.fillRect(i, 0, 1, 1); });
        const data = ctx.getImageData(0, 0, colors.length, 1).data;
        return colors.map((_, i) => [data[4 * i], data[4 * i + 1], data[4 * i + 2]]);
    }""", colors)
    for color, seen in zip(colors, shown):
        assert max(abs(a - b) for a, b in zip(seen, _on_paper(color))) <= 2, (color, seen)


def filters(page, selector) -> list:
    page.wait_for_function('s => [...document.querySelectorAll(s)].some(img => img.complete && img.naturalWidth)', arg=selector)
    return page.eval_on_selector_all(selector, 'imgs => [...new Set(imgs.map(img => getComputedStyle(img).filter))]')


def test_every_label_shown_of_color_tape_is_shown_as_printed(media, server):
    # Wherever a picture of a label is: the editor, the templates saved,
    # printed and of the demos, the search, the labels printed and the queue
    clear_printed(server)
    with_photo_on_color_tape(media)
    printed = 'url("#printed-0")'
    assert filters(media, '#labelImg') == [printed]
    with media.expect_request('**/api/print'):
        media.click('#print')
    media.wait_for_function("() => labelEditor.S.history.length && labelEditor.S.history.every(h => h.state !== 'printing')")
    media.click('#save')
    media.fill('#saveName', 'Photo as printed')
    media.click('#saveGo')
    media.wait_for_function("() => labelEditor.S.saved.some(s => s.title === 'Photo as printed')")
    media.click('#tabs [data-tab="templates"]')
    media.click('.tpl-nav [data-cat="saved"]')
    assert filters(media, '.tpl-grid .thumb img[data-label-size="vc25"]') == [printed]
    media.click('.tpl-nav [data-cat="printed"]')
    assert filters(media, '.tpl-grid .thumb img') == [printed]
    media.click('.tpl-nav [data-cat="kids"]')
    assert printed in filters(media, '.tpl-grid .thumb img[data-label-size^="vc"]')
    media.keyboard.press('Escape')
    media.keyboard.press('Control+k')
    media.wait_for_selector('.palette #palQ:focus')
    media.keyboard.type('Unicorn')
    assert filters(media, '#palRes img[data-label-size^="vc"]') == [printed]
    media.keyboard.press('Escape')
    open_settings(media, 'printed')
    assert filters(media, '#setHist .set-thumb img') == [printed]
    # A job waiting, by its label size
    rows = media.evaluate("""async () => {
        const queue = await import('/static/designer/queue.js');
        const box = document.createElement('div');
        box.innerHTML = ['vc25', '62'].map(size => queue.jobRow({ id: size, title: 'Jam', labels: 1, from: '', preview: '/x.png', label_size: size })).join('');
        document.body.append(box);
        const shown = [...box.querySelectorAll('img')].map(img => getComputedStyle(img).filter);
        box.remove();
        return shown;
    }""")
    assert rows == [printed, 'none']


def test_a_preview_for_the_loaded_tape_is_shown_as_printed(media, server, app):
    # Without a label size the server makes it for the tape loaded and tells which
    assert media.request.post(server + '/labeldesigner/api/settings', form={'printer': 'simulation', 'demo_model': 'VC-500W'}).ok
    printer_is(media, 'VC-500W', 'vc25')
    try:
        size, shown = labeled(media)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    assert size.startswith('vc') and shown == 'url("#printed-0")'


def labeled(page) -> list:
    """The label size of a preview of no size and the filter it is shown with."""
    return page.evaluate("""async () => {
        const core = await import('/static/designer/core.js');
        const design = Object.assign(core.baseDesign('vc25'), { text: [core.L('Jam', 40)] });
        design.label_size = '';
        const p = await core.preview(design, {});
        const img = document.createElement('img');
        document.body.append(img);
        core.showPreview(img, p.url, p.labelSize);
        await img.decode();
        const filter = getComputedStyle(img).filter;
        img.remove();
        return [p.labelSize, filter];
    }""")


REBUILT = """() => {
    window.rebuilt = 0;
    new MutationObserver(() => window.rebuilt++).observe(document.querySelector('#ltb'), { childList: true });
}"""


def holding(page, action):
    """The previews an action asks for held back, a function to let them
    through."""
    held, holds = [], [True]

    def hold(route):
        if holds[0]:
            held.append(route)
        else:
            route.continue_()
    page.route(PREVIEW, hold)
    action()
    while not held:
        page.wait_for_timeout(50)

    def release():
        holds[0] = False
        for route in held:
            route.continue_()
        page.unroute(PREVIEW, hold)
    return release


def answered(page, action):
    """How often the answer to the preview an action asks for rebuilds the
    toolbar."""
    release = holding(page, action)
    page.evaluate('() => { window.rebuilt = 0; }')
    release()
    wait_for_preview(page)
    page.wait_for_timeout(200)
    return page.evaluate('() => window.rebuilt')


def test_a_preview_answer_rebuilds_the_toolbar_only_for_colors_told_anew(media):
    # On a tape that saturates nothing: a new image, a failed preview and the
    # good one after it leave the toolbar as it is
    changed(media, lambda: media.set_input_files('#imageFile', files=[{'name': 'one.png', 'mimeType': 'image/png', 'buffer': png()}]))
    media.wait_for_selector('#ltb [data-imode]')
    media.evaluate(REBUILT)
    assert answered(media, lambda: media.set_input_files('#imageFile', files=[{'name': 'two.png', 'mimeType': 'image/png', 'buffer': png(300, 100)}])) == 0
    media.route(PREVIEW, lambda route: route.fulfill(status=400, json={'success': False, 'message': 'The preview could not be made'}))
    media.click('#ltb [data-turn]')
    media.wait_for_selector('#labelbox.failed')
    media.unroute(PREVIEW)
    assert answered(media, lambda: media.click('#ltb [data-turn]')) == 0


def test_hand_written_image_colors_are_vivid(media):
    # As the toolbar shows them, the label previews and prints; left out or
    # auto, the server chooses
    assert media.evaluate("""async () => {
        const core = await import('/static/designer/core.js');
        return [undefined, null, '', 'auto', 'bright', 'Natural', 'vivid', 'natural'].map(v => core.normalize({ label_size: 'vc25', image_colors: v }).image_colors);
    }""") == [''] * 6 + ['vivid', 'natural']
    assert media.evaluate("async () => (await import('/static/designer/core.js')).baseDesign('vc25').image_colors") == ''


def test_an_image_left_to_the_server_shows_its_choice(media):
    # A photo natural, until another button is chosen
    printer_is(media, 'VC-500W', 'vc25')
    media.evaluate(RECORD)
    photo = io.BytesIO()
    photo_like().save(photo, 'PNG')
    request, _ = changed(media, lambda: media.set_input_files('#imageFile', files=[{'name': 'photo.png', 'mimeType': 'image/png', 'buffer': photo.getvalue()}]))
    assert request['image_colors'] == ''
    media.wait_for_selector('#ltb [data-icolors="natural"].on')
    assert colors_on(media) == ['natural'] and pressed(media, '[data-icolors]') == ['true', 'false', 'false']
    # The one in effect changes nothing, it stays left to the server
    sent = media.evaluate('() => sentForms.length')
    media.click('#ltb [data-icolors="natural"]')
    media.wait_for_timeout(300)
    assert media.evaluate('() => [labelEditor.S.edit.design.image_colors, sentForms.length]') == ['', sent]
    request, _ = changed(media, lambda: media.click('#ltb [data-icolors="vivid"]'))
    assert request['image_colors'] == 'vivid'
    assert colors_on(media) == ['vivid']
    # Another picture is left to the server again
    other = io.BytesIO()
    photo_like((320, 240)).save(other, 'PNG')
    request, _ = changed(media, lambda: media.set_input_files('#imageFile', files=[{'name': 'other.png', 'mimeType': 'image/png', 'buffer': other.getvalue()}]))
    assert (request['image_colors'], request['image_contrast']) == ('', '0')
    media.wait_for_selector('#ltb [data-icolors="natural"].on')
    # A drawing in its place: no button until the server tells, then vivid
    release = holding(media, lambda: media.set_input_files('#imageFile', files=[{'name': 'drawing.png', 'mimeType': 'image/png', 'buffer': png()}]))
    media.wait_for_function("() => labelEditor.S.edit.design.image.name === 'drawing.png'")
    media.wait_for_selector('#ltb [data-icolors]')
    assert colors_on(media) == [] and pressed(media, '[data-icolors]') == ['false'] * 3
    release()
    media.wait_for_selector('#ltb [data-icolors="vivid"].on')


def test_the_colors_in_effect_set_several_images_alike(media):
    # A photo and a drawing left to the server: choosing the natural of the photo sets both
    printer_is(media, 'VC-500W', 'vc25')
    media.evaluate(RECORD)
    photo = io.BytesIO()
    photo_like().save(photo, 'PNG')
    request, _ = changed(media, lambda: media.set_input_files('#imageFile', files=[
        {'name': 'photo.png', 'mimeType': 'image/png', 'buffer': photo.getvalue()},
        {'name': 'drawing.png', 'mimeType': 'image/png', 'buffer': png()}]))
    assert request['image_colors'] == ''
    media.wait_for_selector('#ltb [data-unitof]:text-is("1 of 2")')
    media.wait_for_selector('#ltb [data-icolors="natural"].on')
    request, _ = changed(media, lambda: media.click('#ltb [data-icolors="natural"]'))
    assert request['image_colors'] == 'natural'
    request, _ = changed(media, lambda: media.click('#ltb [data-unit="1"]'))
    assert request['image_colors'] == 'natural'
    media.wait_for_selector('#ltb [data-icolors="natural"].on')


@pytest.mark.parametrize('saved, shown', [({}, 'vivid'), ({'image_colors': 'natural'}, 'natural'), ({'image_contrast': True}, 'strong')])
def test_a_saved_image_shows_its_colors(media, server, saved, shown):
    # Saved without image_colors it is vivid, with stronger contrast strong
    printer_is(media, 'VC-500W', 'vc25')
    title = f'Photo in {shown} colors'
    label = {'name': f'Photo_{shown}.json', 'title': title, 'label_size': 'vc25', 'print_type': 'image', 'text': [],
             'image_data': base64.b64encode(png()).decode('ascii'), 'image_mime': 'image/png', 'image_name': 'photo.png', **saved}
    media.request.post(server + '/labeldesigner/api/repository/save', headers={'Content-Type': 'application/json'}, data=json.dumps(label))
    search_and_open(media, title)
    media.wait_for_function('t => labelEditor.S.edit.title === t', arg=title)
    wait_for_preview(media)
    media.click('#picks .pk[data-part="image"]')
    media.wait_for_selector('#ltb [data-icolors]')
    assert colors_on(media) == [shown]


def test_a_light_image_on_color_tape_gets_strong(media):
    def faint(route):
        response = route.fetch()
        route.fulfill(response=response, headers={**response.headers, 'x-image-faint': '1'})
    media.route(PREVIEW, faint)
    with_photo_on_color_tape(media)
    media.wait_for_selector('#fits:has-text("This image looks light")')
    media.unroute(PREVIEW)
    request, _ = changed(media, lambda: media.click('#fits [data-fix="contrast"]'))
    assert (request['image_colors'], request['image_contrast']) == ('vivid', '1')
    assert 'Everything fits' in media.inner_text('#fits')
    media.click('#picks .pk[data-part="image"]')
    media.wait_for_selector('#ltb [data-icolors]')
    assert colors_on(media) == ['strong']
