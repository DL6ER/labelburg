"""The label designer at /labeldesigner/: a line under a line and a box
around it from the "..." of the line, tables in the Advanced card. The server
draws them, the designer sends them."""

from tests.browser.test_editor import changed_preview, editor, type_label  # noqa: F401
from tests.browser.test_styles import first_line, lines


def test_line_under_it_and_box_around_it_reach_the_preview(editor):  # noqa: F811
    type_label(editor, 'Kitchen')
    editor.click('#ltb [data-more]')
    # No hint: the line spans the room of the text, which is not always the label
    assert editor.inner_text('.line-menu [data-act="rule"]') == 'Line under it'
    assert editor.inner_text('.line-menu [data-act="box"] span') == 'Box around it'
    line = lines(changed_preview(editor, lambda: editor.click('.line-menu [data-act="rule"]')))[0]
    assert line['rule'] is True and 'box' not in line
    editor.wait_for_selector('.line-menu [data-act="rule"].on')
    assert 'dot' in editor.get_attribute('#ltb [data-more]', 'class')
    line = lines(changed_preview(editor, lambda: editor.click('.line-menu [data-act="box"]')))[0]
    assert line['rule'] is True and line['box'] is True
    editor.wait_for_selector('.line-menu [data-act="box"].on')
    # Off again, the request leaves them out, as labels saved before have it
    assert 'rule' not in first_line(editor, lambda: editor.click('.line-menu [data-act="rule"]'))
    editor.wait_for_selector('.line-menu [data-act="rule"]:not(.on)')
    assert 'box' not in first_line(editor, lambda: editor.click('.line-menu [data-act="box"]'))
    assert 'dot' not in editor.get_attribute('#ltb [data-more]', 'class')


def test_a_table_from_the_advanced_card(editor):  # noqa: F811
    type_label(editor, 'Name | Price', 'Apples | 1.20')
    # A line under the first line, set before it is a row
    editor.click('#field .ln >> nth=0')
    editor.click('#ltb [data-more]')
    assert lines(changed_preview(editor, lambda: editor.click('.line-menu [data-act="rule"]')))[0]['rule'] is True
    editor.click('#ltb [data-more]')
    editor.click('#advBtn')
    editor.wait_for_selector('#adv [data-table]')
    assert editor.inner_text('#adv [data-table]') == 'Off'
    assert changed_preview(editor, lambda: editor.click('#adv [data-table]'))['table'] == '1'
    editor.wait_for_selector('#adv [data-table][aria-pressed="true"]')
    assert editor.inner_text('#adv [data-table]') == 'On'
    # The server tells the rows, which have the lines of the table: what
    # is set before can be turned off
    editor.click('#ltb [data-more]')
    assert editor.is_disabled('.line-menu [data-act="box"]')
    assert editor.get_attribute('.line-menu [data-act="box"]', 'title') == 'The table has its own lines'
    assert not editor.is_disabled('.line-menu [data-act="rule"]')
    assert 'rule' not in first_line(editor, lambda: editor.click('.line-menu [data-act="rule"]'))
    editor.wait_for_selector('.line-menu [data-act="rule"][disabled]')
    editor.click('#ltb [data-more]')
    # A line without | is no row
    editor.click('#field')
    editor.keyboard.press('Control+End')
    editor.keyboard.press('Enter')
    editor.keyboard.type('Total')
    editor.wait_for_function('() => labelEditor.S.edit.design.text.length === 3')
    editor.click('#ltb [data-more]')
    assert not editor.is_disabled('.line-menu [data-act="rule"]') and not editor.is_disabled('.line-menu [data-act="box"]')
    editor.click('#ltb [data-more]')
    assert changed_preview(editor, lambda: editor.click('#adv [data-table]'))['table'] == '0'
