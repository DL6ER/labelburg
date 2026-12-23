"""The page of the print link of a saved label on a phone: its preview, its
blanks and the Print button."""
import base64
import json
from urllib.parse import parse_qs

import pytest

from tests.browser.helpers import clear_printed

LABEL = {
    'name': 'Link freezer', 'label_size': '62', 'print_type': 'text',
    'text': [{'font': 'DejaVu Sans,Book', 'size': '60', 'text': '{{blank:What}} {{counter:1:1:continue}}'},
             {'font': 'DejaVu Sans,Book', 'size': '40', 'text': 'Box {{blank:Box}}, {{blank:Count}} kg'}],
    'fields': {'What': {'type': 'text'}, 'Box': {'type': 'choice', 'choices': ['A', 'B']}, 'Count': {'type': 'number', 'default': '1'}},
}


@pytest.fixture
def phone(browser, server, request):
    """The page of the print link of LABEL on a phone, in the color scheme
    of the test parameter."""
    saved = browser.new_context().request.post(server + '/labeldesigner/api/repository/save', data=json.dumps(LABEL),
                                               headers={'Content-Type': 'application/json', 'Origin': server})
    assert saved.ok
    context = browser.new_context(viewport={'width': 360, 'height': 740}, locale='en-US', is_mobile=True, has_touch=True,
                                  color_scheme=getattr(request, 'param', 'light'))
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(server + '/labeldesigner/print/Link_freezer.json')
    page.wait_for_selector('#linkShot:not([hidden])')
    yield page
    context.close()
    assert errors == []


def _shot(page) -> str:
    return page.get_attribute('#linkShot', 'src')


@pytest.mark.parametrize('phone', ['light', 'dark'], indirect=True)
def test_fits_a_phone(phone):
    assert phone.evaluate('() => document.documentElement.scrollWidth') <= 360
    assert phone.inner_text('h1') == 'Link freezer'
    assert phone.locator('#linkPrint').is_visible()
    assert phone.inner_text('.link-card > small') == 'On Demo printer'


def test_opening_never_prints_and_print_prints_the_blanks_changed(phone, server):
    clear_printed(server)
    phone.reload()
    phone.wait_for_selector('#linkShot:not([hidden])')
    assert printed(phone) == 0
    before = _shot(phone)
    phone.fill('[data-blank="What"]', 'Peas')
    phone.wait_for_function('s => document.querySelector("#linkShot").src !== s', arg=before)
    with phone.expect_request('**/api/repository/print') as request:
        phone.tap('#linkPrint')
    sent = parse_qs(request.value.post_data)
    assert json.loads(sent['blanks'][0]) == {'What': 'Peas'}
    assert sent['name'] == ['Link_freezer.json'] and sent['printer'] == ['simulation']
    phone.wait_for_selector('#linkResult:text-is("Printed")')
    assert phone.is_enabled('#linkPrint') and printed(phone) == 1


def printed(page) -> int:
    """The labels printed, as the printed labels list them."""
    return page.evaluate("() => fetch('../api/history').then(r => r.json()).then(h => h.entries.length)")


def test_a_refusal_is_told_in_plain_words(phone):
    phone.route('**/api/repository/print', lambda route: route.fulfill(
        status=503, content_type='application/json', body=json.dumps({'success': False, 'message': 'The printer is busy, try again'})))
    phone.tap('#linkPrint')
    phone.wait_for_selector('#linkResult.bad:text-is("The printer is busy, try again")')


KITCHEN = {'selected': 'tcp://192.0.2.10', 'printers': [{'path': 'tcp://192.0.2.10', 'model': 'QL-810W', 'name': 'Kitchen'},
                                                       {'path': 'simulation', 'model': 'QL-800', 'name': 'Demo printer'}]}


def _answer(page, pattern, body, status=200):
    page.route(pattern, lambda route: route.fulfill(status=status, content_type='application/json', body=json.dumps(body)))


def _printed_on(page) -> dict:
    with page.expect_request('**/api/repository/print') as request:
        page.tap('#linkPrint')
    return parse_qs(request.value.post_data)


def test_a_printer_found_after_the_demo_printer_prints(phone):
    _answer(phone, '**/api/printer_status', KITCHEN)
    _answer(phone, '**/api/repository/print', {'success': True, 'state': 'printed'})
    sent = _printed_on(phone)
    assert sent['printer'] == ['tcp://192.0.2.10'] and sent['source'] == ['designer']
    assert phone.inner_text('#linkPrinter') == 'On Kitchen'


def test_the_printer_shown_stays(phone):
    _answer(phone, '**/api/printer_status', KITCHEN)
    _answer(phone, '**/api/repository/print', {'success': True, 'state': 'printed'})
    phone.reload()
    phone.wait_for_selector('#linkPrinter:text-is("On Kitchen")')
    # Another printer answers first now, the page prints where it said
    _answer(phone, '**/api/printer_status', dict(KITCHEN, selected='simulation'))
    assert _printed_on(phone)['printer'] == ['tcp://192.0.2.10']


def test_the_printer_picked_in_the_label_designer(phone):
    _answer(phone, '**/api/printer_status', KITCHEN)
    _answer(phone, '**/api/repository/print', {'success': True, 'state': 'printed'})
    phone.evaluate("() => localStorage.setItem('designer_printer', JSON.stringify('simulation'))")
    phone.reload()
    phone.wait_for_selector('#linkPrinter:text-is("On Demo printer")')
    assert _printed_on(phone)['printer'] == ['simulation']


def test_a_number_blank_keeps_what_is_typed(phone):
    phone.route('**/api/repository/print', lambda route: route.fulfill(content_type='application/json', body=json.dumps({'success': True, 'state': 'printed'})))
    phone.fill('[data-blank="Count"]', '1,5')
    with phone.expect_request('**/api/repository/print') as request:
        phone.tap('#linkPrint')
    assert json.loads(parse_qs(request.value.post_data)['blanks'][0]) == {'Count': '1,5'}


def test_a_refused_preview_hides_the_picture(phone):
    phone.route('**/api/repository/preview*', lambda route: route.fulfill(
        status=400, content_type='application/json', body=json.dumps({'message': 'The text is too long for the label'})))
    phone.fill('[data-blank="What"]', 'Peas')
    phone.wait_for_selector('#linkShotNote:text-is("The text is too long for the label")')
    assert phone.locator('#linkShot').is_hidden()


@pytest.mark.parametrize('answer, told', [({'status': 401, 'body': {'message': 'Wrong or missing password'}}, 'Wrong or missing password'),
                                          ({'status': 200, 'body': {'state': 'waiting'}}, 'Waiting in the queue'),
                                          ({'status': 200, 'body': {'state': 'printing'}}, 'Still printing')])
def test_following_the_job_ends(phone, answer, told):
    phone.clock.install()
    phone.route('**/api/repository/print', lambda route: route.fulfill(content_type='application/json', body=json.dumps({'success': True, 'job': 'j1', 'state': 'waiting'})))
    phone.route('**/api/queue/j1', lambda route: route.fulfill(status=answer['status'], content_type='application/json', body=json.dumps(answer['body'])))
    phone.tap('#linkPrint')
    phone.wait_for_selector('#linkResult:text-is("Printing...")')
    for _ in range(130):
        if phone.inner_text('#linkResult') != 'Printing...':
            break
        phone.clock.run_for(1600)
        phone.wait_for_timeout(30)
    assert phone.inner_text('#linkResult') == told
    assert phone.is_enabled('#linkPrint')


def _remember(page, picked, shown=None):
    """The printer picked in the label designer of this browser, and the one it showed."""
    page.evaluate("([picked, shown]) => { localStorage.setItem('designer_printer', JSON.stringify(picked));"
                  " if (shown) localStorage.setItem('designer_next_printer', JSON.stringify(shown)); }", [picked, shown])


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGP4DwABAQEAG6Ls5wAAAABJRU5ErkJggg==')
GARAGE = {'path': 'tcp://192.0.2.99', 'name': 'Garage', 'model': 'QL-810W'}


def _no_printer_reached(page):
    """Previews answered here: the server must not reach the printers these tests name."""
    page.route('**/api/repository/preview*', lambda route: route.fulfill(content_type='image/png', body=PNG))


def test_the_preview_does_not_wait_for_the_printer(phone):
    _remember(phone, GARAGE['path'], GARAGE)
    _no_printer_reached(phone)
    held = []
    phone.route('**/api/printer_status?printer=*', lambda route: held.append(route))
    with phone.expect_request('**/api/repository/preview*') as request:
        phone.reload()
    assert 'printer=tcp%3A%2F%2F192.0.2.99' in request.value.url
    phone.wait_for_selector('#linkShot:not([hidden])')
    assert phone.inner_text('#linkPrinter') == 'On Garage'
    assert held and 'printer=tcp%3A%2F%2F192.0.2.99' in held[0].request.url
    held[0].fulfill(content_type='application/json', body=json.dumps({'printers': [GARAGE]}))


def test_a_printer_that_cannot_be_reached_is_told(phone):
    _remember(phone, GARAGE['path'], GARAGE)
    _no_printer_reached(phone)
    _answer(phone, '**/api/printer_status?printer=*', {'message': 'No such printer'}, status=404)
    phone.reload()
    phone.wait_for_selector('#linkPrinter.bad:text-is("On Garage, cannot be reached")')


def test_of_two_demo_printers_the_one_picked(phone):
    shop = {'path': 'simulation', 'model': 'QL-800', 'name': 'Shop demo'}
    _remember(phone, 'simulation', shop)
    _answer(phone, '**/api/printer_status', {'selected': 'simulation', 'printers': [{'path': 'simulation', 'model': 'QL-800', 'name': 'Demo printer'}, shop]})
    phone.reload()
    phone.wait_for_selector('#linkPrinter:text-is("On Shop demo")')
    _answer(phone, '**/api/repository/print', {'success': True, 'state': 'printed'})
    phone.tap('#linkPrint')
    phone.wait_for_selector('#linkResult:text-is("Printed")')
    assert phone.inner_text('#linkPrinter') == 'On Shop demo'


def test_a_stopped_line_is_told_with_a_hint(phone):
    _answer(phone, '**/api/repository/print', {'success': True, 'job': 'j2', 'state': 'waiting', 'start': 1})
    _answer(phone, '**/api/queue/j2', {'state': 'waiting'})
    _answer(phone, '**/api/queue?printer=*', {'printing': None, 'waiting': [{'id': 'j2'}], 'held': 'The printer is out of labels.'})
    phone.tap('#linkPrint')
    phone.wait_for_selector('#linkResult.bad:text-is("Not printed: The printer is out of labels. 1 waiting.")')
    assert phone.inner_text('#linkHint') == 'Continue it in the label designer.'
    assert phone.is_enabled('#linkPrint')


def test_a_value_none_of_the_choices_is_refused(phone, server):
    phone.goto(server + '/labeldesigner/print/Link_freezer.json?Box=C')
    assert phone.eval_on_selector('[data-blank="Box"]', 's => [s.value, s.selectedOptions[0].textContent]') == ['C', 'Choose']
    phone.wait_for_selector('#linkShotNote:text-is("A value is none of the choices of its blank")')
    phone.tap('#linkPrint')
    phone.wait_for_selector('#linkResult.bad:text-is("A value is none of the choices of its blank")')


def test_a_page_kept_by_the_browser_is_loaded_again(phone):
    with phone.expect_navigation():
        phone.evaluate("() => dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
    phone.wait_for_selector('#linkShot:not([hidden])')
