"""Fonts of one's own in the Settings: added from a file, listed and in the
font menu at once, removed again."""
import os

from app.labeldesigner import own_fonts
from tests.browser.test_editor import editor  # noqa: F401
from tests.browser.test_fonts import open_menu
from tests.browser.test_settings import open_settings

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'app', 'static')


def payload(path: str, name: str | None = None) -> dict:
    with open(path, 'rb') as fh:
        return {'name': name or os.path.basename(path), 'mimeType': 'font/ttf', 'buffer': fh.read()}


def families(page) -> list:
    return page.evaluate("async () => (await import('/static/designer/core.js')).FAMILIES.map(f => f.name)")


def test_a_font_is_added_used_and_removed_in_the_settings(editor):  # noqa: F811
    open_settings(editor, 'fonts')
    editor.wait_for_selector('#setFonts .set-empty:has-text("No fonts of your own yet.")')
    assert editor.inner_text('#setPart .set-h p') == 'Your own fonts for labels, kept on the server.'
    with editor.expect_response('**/api/fonts/own') as answer:
        editor.set_input_files('#setFontFile', payload(os.path.join(STATIC, 'mdi', 'materialdesignicons-webfont.ttf')))
    assert answer.value.ok
    editor.wait_for_selector('#toast:has-text("Added Material Design Icons Regular")')
    editor.wait_for_selector('#setFonts .set-hrow:has-text("Material Design Icons")')
    assert 'Material Design Icons' in families(editor)
    # Removed again
    with editor.expect_response('**/api/fonts/own/remove'):
        editor.click('#setFonts button[data-font]')
    editor.wait_for_selector('#toast:has-text("Removed Material Design Icons Regular")')
    editor.wait_for_selector('#setFonts .set-empty')
    assert 'Material Design Icons' not in families(editor)
    # Undo brings it back
    with editor.expect_response('**/api/fonts/own/restore'):
        editor.click('#toast button:text-is("Undo")')
    editor.wait_for_selector('#setFonts .set-hrow:has-text("Material Design Icons")')
    assert 'Material Design Icons' in families(editor)
    with editor.expect_response('**/api/fonts/own/remove'):
        editor.click('#setFonts button[data-font]')
    editor.wait_for_selector('#setFonts .set-empty')


def test_a_file_that_is_no_font_is_refused_plainly(editor):  # noqa: F811
    open_settings(editor, 'fonts')
    editor.set_input_files('#setFontFile', {'name': 'notes.ttf', 'mimeType': 'font/ttf', 'buffer': b'not a font'})
    editor.wait_for_selector(f'#toast:has-text("{own_fonts.NOT_A_FONT}")')
    editor.wait_for_selector('#setFonts .set-empty')


def test_a_font_is_added_once_while_it_is_sent(editor):  # noqa: F811
    open_settings(editor, 'fonts')
    held = []
    editor.route('**/api/fonts/own', lambda route: held.append(route) if route.request.method == 'POST' else route.continue_())
    editor.set_input_files('#setFontFile', {'name': 'notes.ttf', 'mimeType': 'font/ttf', 'buffer': b'not a font'})
    editor.wait_for_function('() => document.querySelector("#setFontAdd").disabled')
    held[0].continue_()
    editor.wait_for_selector(f'#toast:has-text("{own_fonts.NOT_A_FONT}")')
    assert not editor.is_disabled('#setFontAdd')


def test_a_font_file_is_chosen_also_with_the_keyboard(editor):  # noqa: F811
    open_settings(editor, 'fonts')
    with editor.expect_file_chooser() as chooser:
        editor.press('#setFontAdd', 'Enter')
    assert chooser.value.element.get_attribute('accept') == '.ttf,.otf'


def test_fonts_are_in_the_settings_not_on_the_main_screen(editor):  # noqa: F811
    assert editor.locator('#setFontFile').count() == 0
    open_settings(editor, 'fonts')
    assert editor.inner_text('.set-nav a[data-part="fonts"]') == 'Fonts'


def test_a_sample_is_asked_for_by_the_regular_font_of_its_family(editor):  # noqa: F811
    open_menu(editor)
    editor.wait_for_selector('.font-menu .fm-o img.fs')
    src = editor.get_attribute('.font-menu .fm-o img.fs >> nth=0', 'src')
    assert '&font=' in src and '%2C' in src


def test_the_list_of_fonts_asked_for_last_is_shown(editor):  # noqa: F811
    held = []
    editor.route('**/api/fonts/own', lambda route: held.append(route) if route.request.method == 'GET' and not held else route.continue_())
    open_settings(editor, 'fonts')
    with editor.expect_response(lambda r: r.url.endswith('/api/fonts/own') and r.request.method == 'POST'):
        editor.set_input_files('#setFontFile', payload(os.path.join(STATIC, 'symbols', 'symbols.ttf')))
    editor.wait_for_selector('#setFonts .set-hrow:has-text("Labelburg Symbols")')
    # The answer to the first list, before the font was added, comes last
    held[0].fulfill(json={'success': True, 'fonts': []})
    editor.wait_for_timeout(300)
    assert editor.locator('#setFonts .set-hrow:has-text("Labelburg Symbols")').count() == 1
    with editor.expect_response('**/api/fonts/own/remove'):
        editor.click('#setFonts button[data-font]')


def test_a_family_whose_sample_failed_has_one_again_with_the_families_told_anew(editor):  # noqa: F811
    family = editor.evaluate("async () => (await import('/static/designer/core.js')).FAMILIES[0].name")
    failing = lambda route: route.fulfill(status=500)  # noqa: E731
    editor.route('**/api/fonts/sample*', failing)
    open_menu(editor)
    editor.wait_for_function('f => !document.querySelector(`.font-menu .fm-o[data-family="${f}"] img`)', arg=family)
    editor.keyboard.press('Escape')
    editor.unroute('**/api/fonts/sample*', failing)
    editor.evaluate("async () => { const core = await import('/static/designer/core.js'); core.setFamilies(core.FAMILIES.slice()); }")
    open_menu(editor)
    editor.wait_for_selector(f'.font-menu .fm-o[data-family="{family}"] img')
