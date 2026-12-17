"""Save picture: on the demo printer the message that a label printed offers
the picture of what it printed, saved as a file only on a press."""
import json
from urllib.parse import urlencode
from urllib.request import urlopen

import pytest

from app.labeldesigner import printer
from tests.browser.test_demo_printer import designer  # noqa: F401
from tests.browser.test_editor import editor, sent, type_label  # noqa: F401
from tests.browser.test_print_queue import answer_print, answer_queue, choose, job, printer as a_printer
from tests.browser.test_printed import page, print_over_the_api  # noqa: F401
from tests.browser.test_settings import open_settings


def print_label(page, *lines):
    type_label(page, *lines)
    page.click('#print')
    page.wait_for_selector('#toast:has-text("Printed 1 label")', timeout=15000)


def actions(page) -> list[str]:
    return page.locator('#toast button').all_inner_texts()


def test_a_label_printed_on_the_demo_printer_is_saved_as_a_picture(designer):  # noqa: F811
    print_label(designer, 'Shelf')
    assert actions(designer) == ['Print again', 'Save picture']
    with designer.expect_download() as download:
        designer.click('#toast button:text-is("Save picture")')
    assert download.value.suggested_filename == 'Shelf.png'
    # Read in the page: the browser may run on another machine than the test
    kind, width = designer.evaluate("""url => fetch(url).then(r => r.blob())
        .then(async b => [b.type, (await createImageBitmap(b)).width])""", download.value.url)
    # In full, as printed on a 62 mm roll
    assert (kind, width) == ('image/png', 696)
    assert designer.is_hidden('#toast')


@pytest.mark.parametrize('title', ['Shelf; kitchen', 'Gewürze ä ß'])
def test_the_picture_is_saved_under_its_title_as_written(designer, title):  # noqa: F811
    print_label(designer, title)
    with designer.expect_download() as download:
        designer.click('#toast button:text-is("Save picture")')
    assert download.value.suggested_filename == f'{title}.png'


def test_no_picture_where_printed_labels_are_not_kept(designer, server):  # noqa: F811
    with urlopen(f'{server}/labeldesigner/api/settings/labels', urlencode({'history': '0'}).encode()) as r:
        assert json.load(r)['success']
    try:
        print_label(designer, 'Shelf')
        assert actions(designer) == ['Print again']
    finally:
        with urlopen(f'{server}/labeldesigner/api/settings/labels', urlencode({'history': '1'}).encode()):
            pass


def test_print_again_beside_it_prints_again(designer):  # noqa: F811
    print_label(designer, 'Shelf')
    with designer.expect_request('**/api/print'):
        designer.click('#toast button:text-is("Print again")')
    designer.wait_for_selector('#toast:has-text("Printed 1 label: Shelf")')
    assert actions(designer) == ['Print again', 'Save picture']


def test_a_picture_no_longer_kept_says_so(designer):  # noqa: F811
    print_label(designer, 'Shelf')
    printer._demo_pictures.clear()
    designer.click('#toast button:text-is("Save picture")')
    designer.wait_for_selector(f'#toast:has-text("{printer.PICTURE_GONE}")')
    assert actions(designer) == []


def test_a_label_printed_on_another_printer_offers_no_picture(editor):  # noqa: F811
    type_label(editor, 'Shelf')
    choose(editor, a_printer())
    answer_print(editor)
    answer_queue(editor, [job('printed')])
    with editor.expect_request('**/api/print') as request:
        editor.click('#print')
    # Nor does it ask for one
    assert 'picture' not in sent(request.value)
    editor.wait_for_selector('#toast:has-text("Printed 1 label: Shelf")', timeout=15000)
    assert actions(editor) == ['Print again']


def test_no_picture_is_offered_once_printed_labels_are_not_kept(designer):  # noqa: F811
    print_label(designer, 'Shelf')
    offered = designer.evaluate("""async () => {
        const core = await import('/static/designer/core.js');
        const entry = core.S.history[0], before = core.printedActions(entry, () => { }).map(a => a.label);
        core.S.settings.history = '0';
        return [before, core.printedActions(entry, () => { }).map(a => a.label)];
    }""")
    assert offered == [['Print again', 'Save picture'], ['Print again']]


def test_a_label_printed_again_from_the_printed_labels_is_saved_as_well(page, server):  # noqa: F811
    print_over_the_api(server, 'Flour')
    open_settings(page, 'printed')
    page.wait_for_selector('#setHist .set-hrow')
    page.click('#setHist .set-hrow >> nth=0 >> [data-again]')
    page.wait_for_selector('#toast:has-text("Printed 1 label: Flour")', timeout=15000)
    assert actions(page) == ['Print again', 'Save picture']
    with page.expect_download() as download:
        page.click('#toast button:text-is("Save picture")')
    assert download.value.suggested_filename == 'Flour.png'


def test_both_actions_fit_on_the_narrowest_phone(browser, server):
    context = browser.new_context(viewport={'width': 360, 'height': 740}, locale='en-US', is_mobile=True, has_touch=True)
    page = context.new_page()
    page.goto(server + '/labeldesigner/')
    page.wait_for_selector('#field .ln')
    print_label(page, 'Spicejarwithaverylongnameandnospaceatall')
    for name in ('Print again', 'Save picture'):
        box = page.locator(f'#toast button:text-is("{name}")').bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= 360 and box['height'] < 30, (name, box)
    context.close()
