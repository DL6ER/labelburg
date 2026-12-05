"""Print a list from the label designer: the arrow beside Print opens a box
for the list, the preview shows its first line, Print sends it and the
server prints a label for each line. Closed, Print prints as before."""
import json

from tests.browser.test_editor import editor, sent, type_label, wait_for_preview  # noqa: F401
from tests.browser.test_media import pdf


def preview_after(page, action, listed=None) -> dict:
    """The fields of the preview request an action leads to, with listed of
    the one that sends that list, e.g. typed key by key."""
    def asked(r):
        return r.url.endswith('/api/preview') and r.method == 'POST' and (listed is None or sent(r).get('list') == listed)
    with page.expect_request(asked) as request:
        action()
    wait_for_preview(page)
    return sent(request.value)


def printed(page) -> tuple[dict, dict]:
    """The fields of the print request Print sends and its answer."""
    with page.expect_response('**/api/print') as answer:
        page.click('#print')
    assert answer.value.ok
    return sent(answer.value.request), answer.value.json()


def open_list(page):
    page.click('#printMore')
    page.wait_for_selector('.print-menu')
    assert page.get_attribute('#printMore', 'aria-expanded') == 'true'
    assert page.inner_text('.print-menu') == 'Print a list'
    page.click('#printListOpen')
    page.wait_for_selector('#listBox:not([hidden]) #printList')
    assert page.locator('.print-menu').count() == 0 and page.get_attribute('#printMore', 'aria-expanded') == 'false'


def marked(page) -> list:
    """The blanks Fill in marks as still to fill in."""
    return page.eval_on_selector_all('#fill input.need', 'inputs => inputs.map(i => i.dataset.blank)')


def test_print_a_list_of_names(editor):  # noqa: F811
    type_label(editor, 'Plant [Name] [Kind]')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Plant {{blank:Name}} {{blank:Kind}}'")
    wait_for_preview(editor)
    # Hidden until it is asked for
    assert editor.locator('#listBox').is_hidden()
    open_list(editor)
    assert editor.evaluate('() => document.activeElement.id') == 'printList'
    assert editor.text_content('#listBox label') == 'One label per line'
    assert editor.inner_text('#listBox small') == 'Add x 3 for 3 labels'
    assert marked(editor) == ['Name', 'Kind']
    # The server shows the first line; the blank no line fills still waits to be filled in
    request = preview_after(editor, lambda: editor.keyboard.type('Basil x 2\nThyme'), 'Basil x 2\nThyme')
    assert request['print_count'] == '1'
    editor.wait_for_function("() => document.querySelectorAll('#fill input.need').length === 1")
    assert marked(editor) == ['Kind'] and editor.inner_text('#fillN') == '1 to fill in'
    # A list refused is told on its own, the blanks known to be filled stay so
    editor.fill('#printList', 'Basil x 500')
    editor.wait_for_selector('#labelbox.failed')
    assert editor.inner_text('#fits') == 'A list prints at most 100 labels. Split it.'
    assert marked(editor) == ['Kind'] and editor.is_disabled('#print')
    # Cells from a spreadsheet fill both
    listed = 'Basil\tsweet x 2\nThyme\tcommon'
    preview_after(editor, lambda: editor.fill('#printList', listed), listed)
    editor.wait_for_function("() => !document.querySelector('#fill input.need')")
    assert editor.is_hidden('#fillN')
    fields, answer = printed(editor)
    assert fields['list'] == listed and json.loads(fields['text'])[0]['text'] == 'Plant {{blank:Name}} {{blank:Kind}}'
    assert (answer['labels'], answer['title']) == (3, 'Plant Basil sweet')
    editor.wait_for_selector('#toast:has-text("Printed 3 labels")')
    entry = editor.evaluate('() => labelEditor.S.history[0]')
    assert (entry['list'], entry['labels'], entry['copies']) == (listed, 3, 1)
    # Printed again from its message, the whole list
    with editor.expect_request('**/api/print') as again:
        editor.click('#toast button')
    assert sent(again.value)['list'] == listed
    editor.wait_for_function("() => labelEditor.S.history.length === 2 && labelEditor.S.history[0].state === 'printed'")
    # Closed, Print prints as before; the preview without it is the one shown before
    editor.click('#listClose')
    wait_for_preview(editor)
    assert editor.locator('#listBox').is_hidden() and marked(editor) == ['Name', 'Kind']
    fields, answer = printed(editor)
    assert 'list' not in fields and answer['labels'] == 1


def test_copies_of_a_list_are_counted_by_the_server(editor):  # noqa: F811
    type_label(editor, 'Plant [Name]')
    open_list(editor)
    preview_after(editor, lambda: editor.fill('#printList', 'Basil\nThyme x 2'), 'Basil\nThyme x 2')
    request = preview_after(editor, lambda: (editor.fill('#copies', '2'), editor.dispatch_event('#copies', 'input')))
    assert request['print_count'] == '2' and request['list'] == 'Basil\nThyme x 2'
    fields, answer = printed(editor)
    assert fields['print_count'] == '2' and answer['labels'] == 6
    editor.wait_for_selector('#toast:has-text("Printed 6 labels")')
    assert editor.evaluate('() => labelEditor.S.history[0].labels') == 6


def test_the_message_counts_the_labels_of_the_pages_printed(editor):  # noqa: F811
    editor.set_input_files('#imageFile', files=[{'name': 'two.pdf', 'mimeType': 'application/pdf', 'buffer': pdf((200, 100), (100, 200))}])
    editor.wait_for_selector('#addImage:has-text("PDF added")')
    editor.click('#ltb [data-more]')
    editor.wait_for_selector('.media-menu:has-text("This PDF has 2 pages")')
    preview_after(editor, lambda: editor.click('.media-menu [data-allpages]'))
    editor.keyboard.press('Escape')
    # One copy of both pages, as the print answer tells it
    _, answer = printed(editor)
    assert answer['labels'] == 2 and editor.input_value('#copies') == '1'
    editor.wait_for_selector('#toast:has-text("Printed 2 labels")')


def test_an_empty_label_prints_the_lines_of_a_list(editor):  # noqa: F811
    assert editor.is_disabled('#print')
    open_list(editor)
    # A list without a line prints nothing more than the empty label
    editor.keyboard.type('  \n')
    assert editor.is_disabled('#print')
    preview_after(editor, lambda: editor.keyboard.type('Basil\nThyme'), '  \nBasil\nThyme')
    editor.wait_for_function("() => !document.querySelector('#print').disabled")
    fields, answer = printed(editor)
    assert answer['labels'] == 2 and answer['title'] == 'Basil'
    # Too many for one job: the preview says so and Print waits
    editor.fill('#printList', 'Basil x 500')
    editor.wait_for_selector('#labelbox.failed')
    assert editor.inner_text('#fits') == 'A list prints at most 100 labels. Split it.'
    assert editor.is_disabled('#print')


def test_print_waits_for_the_answer_to_send_again(editor):  # noqa: F811
    type_label(editor, 'Plant [Name]')
    open_list(editor)
    preview_after(editor, lambda: editor.fill('#printList', 'Basil\nThyme'), 'Basil\nThyme')
    held = []
    editor.route('**/api/print', lambda route: held.append(route))
    editor.click('#print')
    editor.wait_for_function("() => document.querySelector('#print').disabled")
    # Neither Print nor Ctrl+Enter sends it once more meanwhile
    editor.click('#print', force=True)
    editor.keyboard.press('Control+Enter')
    editor.wait_for_timeout(300)
    assert len(held) == 1
    with editor.expect_response('**/api/print') as answer:
        held[0].continue_()
    assert answer.value.json()['labels'] == 2
    editor.wait_for_function("() => !document.querySelector('#print').disabled")
    editor.wait_for_selector('#toast:has-text("Printed 2 labels")')
    assert len(held) == 1


def test_escape_and_a_click_elsewhere_close_the_menu(editor):  # noqa: F811
    editor.click('#printMore')
    editor.wait_for_selector('.print-menu')
    editor.keyboard.press('Escape')
    editor.wait_for_selector('.print-menu', state='detached')
    editor.click('#printMore')
    editor.wait_for_selector('.print-menu')
    editor.click('#stage', position={'x': 20, 'y': 300})
    editor.wait_for_selector('.print-menu', state='detached')
    assert editor.locator('#listBox').is_hidden()


def test_another_label_starts_without_the_list(editor):  # noqa: F811
    type_label(editor, 'Plant [Name]')
    open_list(editor)
    preview_after(editor, lambda: editor.keyboard.type('Basil'), 'Basil')
    editor.click('#newLabel')
    editor.wait_for_selector('.dialog #newDiscard')
    editor.click('#newDiscard')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === ''")
    assert editor.locator('#listBox').is_hidden() and editor.evaluate('() => labelEditor.S.edit.list') is None
