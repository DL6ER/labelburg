"""A counter that goes on from the last print of a saved label: switched on
in the counter's own settings, its next number shown and set there."""
import json
import os
from urllib.request import Request, urlopen

from tests.browser.test_editor import editor, sent, type_label, wait_for_preview  # noqa: F401
from tests.browser.helpers import clear_printed
from tests.browser.test_gallery import open_saved, save_new


def kept(app, name: str) -> dict:
    """The next values kept for the saved label name, see counters.py."""
    with open(os.path.join(app.config['LABEL_REPOSITORY_DIR'], '.counters.json'), encoding='utf-8') as fh:
        return json.load(fh).get(name, {})


def open_counter(page):
    page.click('#field .chip.counter')
    page.wait_for_selector('.chip-pop #cpGoOn')


def test_a_counter_of_a_saved_label_goes_on_from_print_to_print(editor, app):  # noqa: F811
    save_new(editor, 'Counted shelf', 'Box [counter:001:1:continue]')
    assert editor.inner_text('#field .chip.counter') == 'counter 001, goes on'
    for copies in ('2', '1'):
        editor.fill('#copies', copies)
        editor.dispatch_event('#copies', 'input')
        # Once printed, the label shown goes on with the next number
        with editor.expect_request(lambda r: r.url.endswith('/api/preview') and sent(r).get('saved') == 'Counted_shelf.json'):
            with editor.expect_request('**/api/print') as request:
                editor.click('#print')
            assert sent(request.value)['saved'] == 'Counted_shelf.json'
            editor.wait_for_selector('#toast:has-text("Printed")', timeout=15000)
        editor.evaluate("() => document.querySelector('#toast').hidden = true")
    assert kept(app, 'Counted_shelf.json') == {'001:1': '004'}


def test_the_next_number_is_shown_and_set_in_the_counter_settings(editor, app):  # noqa: F811
    save_new(editor, 'Counted jar', 'Box [counter:001:1:continue]')
    open_counter(editor)
    assert editor.is_checked('#cpGoOn') and editor.is_visible('#cpNext')
    assert editor.get_attribute('#cpNext', 'placeholder') == '001'
    assert editor.inner_text('#cpHint') == 'Each print goes on where the last one ended.'
    with editor.expect_response('**/api/repository/counter') as answer:
        editor.fill('#cpNext', '050')
        editor.dispatch_event('#cpNext', 'change')
    assert answer.value.ok
    assert kept(app, 'Counted_jar.json') == {'001:1': '050'}
    # Shown as kept the next time
    editor.keyboard.press('Escape')
    open_counter(editor)
    editor.wait_for_function("() => document.querySelector('#cpNext').value === '050'")


def test_a_next_number_unlike_the_start_is_refused_plainly(editor):  # noqa: F811
    save_new(editor, 'Counted crate', 'Box [counter:001:1:continue]')
    open_counter(editor)
    editor.fill('#cpNext', 'A')
    editor.dispatch_event('#cpNext', 'change')
    editor.wait_for_selector('#toast:has-text("The next number of a counter is written like its start")')


def test_switched_on_for_a_label_not_saved_it_says_when_it_goes_on(editor):  # noqa: F811
    type_label(editor, 'Box [counter:5]')
    open_counter(editor)
    assert not editor.is_checked('#cpGoOn')
    assert editor.is_hidden('#cpNext')
    editor.check('#cpGoOn')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter:5:1:continue}}'")
    assert editor.is_hidden('#cpNext')
    assert editor.inner_text('#cpHint') == 'Goes on from print to print once the label is saved.'
    # A print of a label not saved names none
    editor.keyboard.press('Escape')
    with editor.expect_request('**/api/print') as request:
        editor.click('#print')
    assert 'saved' not in sent(request.value)


def test_templates_show_and_print_the_next_number_of_a_saved_label(editor, app):  # noqa: F811
    save_new(editor, 'Counted cup', 'Cup [counter:1:continue]')
    is_its_preview = lambda r: r.url.endswith('/api/preview') and sent(r).get('saved') == 'Counted_cup.json'  # noqa: E731
    with editor.expect_request(is_its_preview):
        open_saved(editor, 'Counted cup')
    # Drawn again once printed, with the next number
    with editor.expect_request(is_its_preview):
        with editor.expect_request('**/api/print') as request:
            editor.click('#tplPrint')
        assert sent(request.value)['saved'] == 'Counted_cup.json'
    assert kept(app, 'Counted_cup.json') == {'1:1': '2'}


def test_the_short_form_typed_between_brackets_counts_by_one(editor):  # noqa: F811
    type_label(editor, 'Box [counter:001:continue]')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter:001:1:continue}}'")
    assert editor.inner_text('#field .chip.counter') == 'counter 001, goes on'


def test_continue_alone_between_brackets_goes_on_from_one(editor):  # noqa: F811
    type_label(editor, 'Jar [counter:continue]')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Jar {{counter:1:1:continue}}'")


def test_switched_off_it_counts_each_print_from_its_start_again(editor):  # noqa: F811
    type_label(editor, 'Box [counter:5:1:continue]')
    open_counter(editor)
    editor.uncheck('#cpGoOn')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter:5}}'")
    assert editor.inner_text('#cpHint').startswith('Each copy gets the next number.')


def test_a_step_that_is_none_is_kept_as_typed_for_the_server_to_refuse(editor):  # noqa: F811
    type_label(editor, 'Box [counter:5]')
    open_counter(editor)
    editor.fill('#cpStep', '-2')
    editor.dispatch_event('#cpStep', 'input')
    editor.check('#cpGoOn')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter:5:-2:continue}}'")


def test_a_step_is_written_as_typed_without_its_leading_zeros(editor):  # noqa: F811
    type_label(editor, 'Box [counter:5]')
    open_counter(editor)
    for typed, step in (('0002', '2'), ('000' + '9' * 22, '9' * 22)):
        editor.fill('#cpStep', typed)
        editor.dispatch_event('#cpStep', 'input')
        editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter:5:%s}}'" % step)
        editor.check('#cpGoOn')
        editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter:5:%s:continue}}'" % step)
        editor.uncheck('#cpGoOn')


def test_a_label_printed_before_shows_the_numbers_it_printed_in_templates(editor, server):  # noqa: F811
    clear_printed(server)
    save_new(editor, 'Counted lid', 'Lid [counter:1:continue]')
    for _ in range(2):
        with editor.expect_response('**/api/print'):
            editor.click('#print')
        editor.wait_for_selector('#toast:has-text("Printed")', timeout=15000)
        editor.evaluate("() => document.querySelector('#toast').hidden = true")
    editor.click('#tabs [data-tab="templates"]')
    editor.click('.tpl-nav [data-cat="printed"]')
    with editor.expect_request(lambda r: r.url.endswith('/api/preview') and 'counters' in sent(r)) as request:
        editor.click('.tpl-grid .thumb >> nth=0')
    assert json.loads(sent(request.value)['counters']) == {'1:1': '2'}


def test_a_label_saved_in_place_of_another_by_name_starts_its_counters_over(editor):  # noqa: F811
    save_new(editor, 'Counted bin', 'Bin [counter:1:continue]')
    # Saved again as it was opened: they go on
    with editor.expect_request('**/api/repository/save') as request:
        editor.click('#save')
    assert 'new_counters' not in request.value.post_data_json
    editor.click('#newLabel')
    type_label(editor, 'Tray [counter:1:continue]')
    editor.click('#save')
    editor.fill('#saveName', 'Counted bin')
    editor.press('#saveName', 'Enter')
    editor.wait_for_selector('#saveGo:text-is("Replace it")')
    with editor.expect_request('**/api/repository/save') as request:
        editor.click('#saveGo')
    assert request.value.post_data_json['new_counters'] is True


def test_the_preview_of_a_label_going_on_is_asked_again_after_a_print_from_anywhere(editor, server):  # noqa: F811
    save_new(editor, 'Counted box', 'Box [counter:1:continue]')
    wait_for_preview(editor)
    shown = """async () => {
        const core = await import('/static/designer/core.js'), design = labelEditor.S.edit.design;
        return (await core.preview(design, { values: 1 }, 1, 0, 0, false, '', 'Counted_box.json')).url;
    }"""
    first, again = editor.evaluate(shown), editor.evaluate(shown)
    assert first == again
    # Printed by another program
    request = Request(f'{server}/labeldesigner/api/repository/print', json.dumps({'name': 'Counted box', 'printer': 'simulation'}).encode(),
                      {'Content-Type': 'application/json'})
    with urlopen(request) as r:
        assert json.load(r)['success']
    assert editor.evaluate(shown) != first


def test_undo_of_a_removed_label_takes_its_numbers_back(editor):  # noqa: F811
    save_new(editor, 'Counted pot', 'Pot [counter:1:continue]')
    open_saved(editor, 'Counted pot')
    editor.click('#tplRemove')
    with editor.expect_request('**/api/repository/save') as request:
        editor.click('#toast button:text-is("Undo")')
    assert request.value.post_data_json['restore_counters'] is True


def test_a_step_that_is_no_whole_number_counts_by_one_also_going_on(editor):  # noqa: F811
    type_label(editor, 'Box [counter:5]')
    open_counter(editor)
    editor.fill('#cpStep', '1.5')
    editor.dispatch_event('#cpStep', 'input')
    editor.check('#cpGoOn')
    editor.wait_for_function("() => labelEditor.S.edit.design.text[0].text === 'Box {{counter:5:1:continue}}'")
