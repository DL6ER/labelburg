"""With LABELBURG_PASSWORD set: signing in, designing and printing on the demo printer,
signing out, and a sign-in that ends while the page is open."""
import contextlib
import os

import pytest

from app.labeldesigner import printer_settings
from tests.browser.test_editor import type_label, wait_for_preview
from tests.browser.test_settings import designer, open_settings  # noqa: F401


@pytest.fixture
def page(browser, server, app, monkeypatch):
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    monkeypatch.setitem(app.config, 'LABELBURG_PASSWORD', 'shared secret')
    context = browser.new_context(viewport={'width': 1326, 'height': 924}, locale='en-US')
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    yield page
    context.close()
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    assert errors == []


def sign_in(page, word):
    page.fill('#password', word)
    page.click('#signin button[type=submit]')


def test_sign_in_print_and_sign_out(page, server):
    page.goto(server + '/labeldesigner/#edit')
    page.wait_for_url('**/signin?next=**')
    assert page.inner_text('h1') == 'Sign in'
    assert page.is_hidden('text=Wrong password')
    # Where to return to, the part of the page included, kept after a wrong try
    assert page.input_value('#next') == '/labeldesigner/#edit'
    sign_in(page, 'wrong')
    page.wait_for_selector('text=Wrong password')
    assert page.input_value('#next') == '/labeldesigner/#edit'
    sign_in(page, 'shared secret')
    page.wait_for_selector('#field .ln')
    # Back where it was, the part of the page included
    assert page.url == server + '/labeldesigner/#edit'
    wait_for_preview(page)
    type_label(page, 'Shelf 3')
    with page.expect_response('**/api/print') as answer:
        page.click('#print')
    assert answer.value.ok
    page.wait_for_selector('#toast:has-text("Printed 1 label")')
    open_settings(page, 'about')
    assert 'This browser asks for it again.' in page.inner_text('#setPart')
    page.click('#setSignOut')
    page.wait_for_url(server + '/signin')
    page.goto(server + '/labeldesigner/')
    page.wait_for_url('**/signin?next=**')


def test_signed_out_while_open_the_page_goes_to_the_sign_in_page(page, server, app, monkeypatch):
    page.goto(server + '/signin')
    sign_in(page, 'shared secret')
    page.wait_for_selector('#field .ln')
    wait_for_preview(page)
    open_settings(page, 'labels')
    # A new password ends every sign-in
    monkeypatch.setitem(app.config, 'LABELBURG_PASSWORD', 'new secret')
    page.click('.set-nav [data-part="printed"]')
    page.wait_for_url('**/signin?next=**')
    assert page.inner_text('h1') == 'Sign in'
    sign_in(page, 'new secret')
    # Back in the Settings, where the next request went to the sign-in page
    page.wait_for_selector('#setPart')
    assert page.url.startswith(server + '/labeldesigner/#settings/')


def test_connections_name_the_password(page, server):
    page.goto(server + '/signin')
    sign_in(page, 'shared secret')
    page.wait_for_selector('#field .ln')
    open_settings(page, 'connections')
    mcp = page.locator('.set-conn >> nth=0')
    assert 'They need the password of this server.' in mcp.inner_text()
    assert 'Authorization: Bearer <password>' in mcp.locator('code').all_inner_texts()
    host = server.removeprefix('http://')
    codes = page.locator('#setPart code').all_inner_texts()
    assert f'http://labelburg:<password>@{host}/labeldesigner/api/homebox' in codes
    assert f'http://labelburg:<password>@{host}/labeldesigner/api/fridge-assistant' in codes
    # Kept sends it in a header, its address has none
    kept = page.locator('.set-conn', has_text='Kept prints')
    assert kept.locator('code').all_inner_texts() == [f'{server}/labeldesigner/api/kept/Kept', 'Authorization', 'Bearer <password>']
    assert any(code.startswith('wget -q -O - --auth-no-challenge ') for code in codes)
    assert any(code.startswith('curl -X POST -H "Authorization: Bearer <password>" ') for code in codes)
    assert 'shared secret' not in page.content()


def test_without_a_password_there_is_no_sign_out(designer):  # noqa: F811
    open_settings(designer, 'about')
    assert designer.locator('#setSignOut').count() == 0
    assert 'Password' not in designer.inner_text('#setPart')


@pytest.mark.parametrize('width', [1326, 390])
def test_the_sign_in_is_a_card_in_the_middle_and_the_page_itself_on_a_phone(browser, server, app, monkeypatch, width):
    monkeypatch.setitem(app.config, 'LABELBURG_PASSWORD', 'shared secret')
    context = browser.new_context(viewport={'width': width, 'height': 800}, locale='en-US')
    page = context.new_page()
    page.goto(server + '/signin')
    card = page.locator('.signin-card')
    box = card.bounding_box()
    if width > 700:
        assert abs(box['x'] + box['width'] / 2 - width / 2) < 2 and box['width'] <= 360
        assert abs(box['y'] + box['height'] / 2 - (56 + 800) / 2) < 2
        assert card.evaluate('e => getComputedStyle(e).borderTopStyle') == 'solid'
    else:
        assert (box['x'], box['y'], box['width']) == (16, 56 + 48, width - 32)
        assert card.evaluate('e => getComputedStyle(e).borderTopStyle') == 'none'
    # The name in the top bar, also on the phone
    assert page.is_visible('.top .brand > span:last-child')
    context.close()
