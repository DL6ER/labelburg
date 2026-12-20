"""The scan station of the label designer at #scan/<name>: a saved label
chosen once, each code a scanner types into it printed with the code in
its blanks."""
import base64
import contextlib
import json
import os
from urllib.parse import parse_qs

import pytest

from app.labeldesigner import printer_settings
from tests.browser.helpers import pause, png

IMAGE = base64.b64encode(png(40, 20)).decode()
# ms of the page after the last key, by which a scan has ended: END_WAIT and
# PAUSE are 200
END = 250
BOX = 'Box.json'


class Station:
    """The page with the station open; the requests to /api/scan recorded
    and answered as the test says."""

    def __init__(self, page):
        self.page = page
        self.requests = []
        self.answer = None
        self.held = []
        self.hold = False
        # On the clock of the page, standing until the test lets time pass
        self.paused = False
        page.route('**/api/scan', self.handle)

    def handle(self, route):
        fields = {k: v[-1] for k, v in parse_qs(route.request.post_data or '', keep_blank_values=True).items()}
        self.requests.append(fields)
        if self.hold:
            self.held.append((route, fields))
            return
        self.fulfill(route, fields)

    def fulfill(self, route, fields):
        if self.answer and self.answer[1] is None:
            route.fulfill(status=self.answer[0], content_type='text/html', body='<html><body>Sign in</body></html>')
            return
        if self.answer:
            status, body = self.answer
        else:
            status, body = 200, {'success': True, 'printed': fields.get('preview_only') != '1', 'label': 'Box',
                                 'filled': {'code': fields.get('code')}, 'image': IMAGE}
        route.fulfill(status=status, content_type='application/json', body=json.dumps(body))

    def codes(self):
        return [r['code'] for r in self.requests]

    def wait_for(self, count, timeout=3000):
        for _ in range(timeout // 20):
            if len(self.requests) >= count:
                return
            self.page.wait_for_timeout(20)
        raise AssertionError(f'{len(self.requests)} scans sent, waited for {count}')

    def pause(self):
        """The clock of the page, installed before it opened, stands from now
        until the test lets time pass."""
        pause(self.page)
        self.paused = True

    def resume(self):
        """The clock of the page runs again, e.g. for a page loaded anew."""
        self.page.clock.resume()
        self.paused = False

    def wait(self, ms):
        """ms pass, also on the clock of the page where it stands."""
        if self.paused:
            self.page.clock.run_for(ms)
        self.page.wait_for_timeout(ms)

    def none_for(self, ms):
        self.wait(ms)
        return len(self.requests)

    def so_far(self):
        """The scans sent by now, the clock of the page as it is: those on
        their way get 50 ms of real time."""
        self.page.wait_for_timeout(50)
        return len(self.requests)

    def scan(self, text, end='Enter', wait=True):
        """text put into the field in one go as a scanner types it, a line
        break as Enter, then the key end: the gaps between the keys do not
        grow with the load of the machine. On the clock of the page the time of
        its end passes, unless not to wait."""
        self.page.evaluate("""([text, end]) => {
            const field = document.querySelector('#scanField');
            const press = key => field.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
            for (const ch of text) {
                if (ch === '\\n') press('Enter');
                else {
                    field.value += ch;
                    field.dispatchEvent(new InputEvent('input', { inputType: 'insertText', data: ch, bubbles: true }));
                }
            }
            if (end) press(end);
        }""", [text, end])
        if self.paused and wait:
            self.page.clock.run_for(END)

    def scanner(self, text, end='Enter'):
        """text typed on the keyboard as a scanner types it, a key every 10 ms,
        where the focus is, then the key end; on the clock of the page."""
        assert self.paused
        for key in text:
            self.page.clock.run_for(10)
            self.page.keyboard.type(key)
        if end:
            self.page.clock.run_for(10)
            self.page.keyboard.press(end)
        self.page.clock.run_for(END)

    def keys(self, text, end='Enter', delay=120):
        """text typed by hand on the keyboard, where the focus is: slower than
        FAST (50 ms) between keys, so that only end ends it."""
        self.page.keyboard.type(text, delay=delay)
        if end:
            self.page.keyboard.press(end)


def save_box(page, server):
    answer = page.request.post(server + '/labeldesigner/api/repository/save', headers={'Content-Type': 'application/json'},
                               data=json.dumps({'name': BOX, 'title': 'Box', 'label_size': '62', 'replace': True, 'print_type': 'qrcode_text',
                                                'code_text': '{{blank:code}}', 'text': [{'text': 'Box', 'size': '40', 'font': 'DejaVu Sans,Book', 'align': 'center'}]}))
    assert answer.ok


def open_station(browser, server, app, viewport, hash_=f'#scan/{BOX}', clock=False, script=None, **options):
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(app.config['LABEL_REPOSITORY_DIR'], printer_settings.FILE))
    context = browser.new_context(viewport=viewport, locale='en-US', **options)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    save_box(page, server)
    station = Station(page)
    if script:
        page.add_init_script(script)
    # Before the page, which reads the time of its own performance
    if clock:
        page.clock.install()
    page.goto(server + '/labeldesigner/' + hash_)
    return context, page, station, errors


def opened(browser, server, app, clock=False, script=None):
    context, page, station, errors = open_station(browser, server, app, {'width': 1600, 'height': 900}, clock=clock, script=script)
    page.wait_for_selector('#scanField:focus')
    if clock:
        station.pause()
    yield station
    context.close()
    assert errors == []


@pytest.fixture
def station(browser, server, app):
    yield from opened(browser, server, app)


@pytest.fixture
def paused(browser, server, app):
    """The station with the clock of the page standing until the test lets
    time pass: the keys of a scan come at once, however busy the machine is."""
    yield from opened(browser, server, app, clock=True)


def card(page):
    return page.inner_text('#scanResult')


def test_fast_scan_ending_on_enter_prints_once(paused):
    station = paused
    page = station.page
    page.wait_for_selector('.scan-label:has-text("Blanks of the label: code")')
    station.scanner('A-17')
    station.wait_for(1)
    page.wait_for_selector('#scanResult:has-text("Printed: Box")')
    assert 'Filled: code' in card(page)
    assert station.none_for(300) == 1
    assert station.codes() == ['A-17']
    assert station.requests[0]['name'] == BOX
    assert 'preview_only' not in station.requests[0]
    assert station.requests[0]['printer']
    assert 'A-17' in card(page)
    assert page.locator('#scanResult img').count() == 1
    assert page.input_value('#scanField') == ''


def test_fast_scan_without_enter_ends_after_a_pause(paused):
    paused.scan('A-17', end=None, wait=False)
    paused.page.clock.run_for(150)
    assert paused.so_far() == 0
    paused.page.clock.run_for(100)
    paused.wait_for(1)
    assert paused.none_for(300) == 1
    assert paused.codes() == ['A-17']


def test_tab_ends_a_scan(paused):
    station = paused
    station.scanner('B-42', end='Tab')
    station.wait_for(1)
    assert station.none_for(300) == 1
    assert station.codes() == ['B-42']
    assert station.page.evaluate('() => document.activeElement.id') == 'scanField'


def queued(station, state, message=''):
    """The next scan is queued as job-1, which the queue tells as state['state']."""
    station.answer = (200, {'success': True, 'printed': True, 'label': 'Box', 'filled': {'code': 'A-17'}, 'queued': True,
                            'job': 'job-1', 'state': 'waiting', 'start': 's1'})
    station.page.route('**/api/queue/job-1', lambda route: route.fulfill(
        status=200, content_type='application/json', body=json.dumps({'id': 'job-1', 'state': state['state'], 'message': message, 'start': 's1'})))


def test_a_queued_scan_says_printing_until_its_job_has_printed(station):
    page = station.page
    state = {'state': 'waiting'}
    queued(station, state)
    station.scan('A-17')
    page.wait_for_selector('#scanResult:has-text("Printing: Box")')
    assert 'Printed' not in card(page)
    state['state'] = 'printed'
    page.wait_for_selector('#scanResult:has-text("Printed: Box")', timeout=6000)
    assert station.requests[0]['source'] == 'designer'


def test_a_queued_scan_that_did_not_print_says_why(station):
    queued(station, {'state': 'failed'}, 'The printer is out of labels')
    station.scan('A-17')
    station.page.wait_for_selector('#scanResult:has-text("Not printed: The printer is out of labels")', timeout=6000)


def test_a_scan_that_did_not_print_after_a_later_one_says_so_as_well(station):
    page = station.page
    state = {'state': 'waiting'}
    queued(station, state, 'The printer is out of labels')
    station.scan('A-17')
    page.wait_for_selector('#scanResult:has-text("Printing: Box")')
    station.answer = (200, {'success': True, 'printed': True, 'label': 'Box', 'filled': {'code': 'B-42'}, 'image': IMAGE})
    station.scan('B-42')
    page.wait_for_selector('#scanResult:has-text("B-42")')
    state['state'] = 'failed'
    page.wait_for_selector('#toast:has-text("A-17: Not printed: The printer is out of labels")', timeout=6000)
    assert 'B-42' in card(page) and 'Not printed' not in card(page)


def test_card_names_the_blanks_the_server_filled(station):
    page = station.page
    station.answer = (200, {'success': True, 'printed': True, 'label': 'Box', 'filled': {'Name': 'Erika', '<b>Room</b>': 'x'}, 'image': IMAGE})
    station.scan('A-17')
    page.wait_for_selector('#scanResult:has-text("Printed: Box")')
    assert 'Filled: Name, <b>Room</b>' in card(page)
    assert page.locator('#scanResult b').count() == 0


def test_hand_typing_waits_for_enter(station):
    page = station.page
    station.keys('A-17', end=None, delay=120)
    assert station.none_for(600) == 0
    assert page.input_value('#scanField') == 'A-17'
    page.keyboard.press('Enter')
    station.wait_for(1)
    assert station.none_for(300) == 1
    assert station.codes() == ['A-17']


def test_enter_inside_a_fast_scan_is_a_line_break(station):
    station.scan('BEGIN:VCARD\nFN:Erika Muster\nEND:VCARD\n', end=None)
    station.wait_for(1)
    assert station.none_for(400) == 1
    assert station.codes() == ['BEGIN:VCARD\nFN:Erika Muster\nEND:VCARD']


def test_keys_typed_fast_after_a_paste_wait_for_enter(paused):
    page = paused.page
    page.evaluate("""() => {
        const field = document.querySelector('#scanField');
        field.value = 'Pasted';
        field.dispatchEvent(new InputEvent('input', { inputType: 'insertFromPaste', bubbles: true }));
    }""")
    for key in 'xy':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(600)
    assert paused.none_for(50) == 0
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Pastedxy']


def test_a_scanner_that_stops_briefly_around_shift_is_fast(paused):
    # A scanner set to German leaves up to 36 ms between some characters
    page = paused.page
    for key in 'https://x.org':
        page.clock.run_for(36)
        page.keyboard.type(key)
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['https://x.org']


def test_keys_further_apart_are_typed_by_hand(paused):
    page = paused.page
    for key in 'A-17':
        page.clock.run_for(60)
        page.keyboard.press(key)
    page.clock.run_for(600)
    assert paused.none_for(50) == 0


def alt_code(page, key, digits):
    page.keyboard.down('Alt')
    for digit in digits:
        page.keyboard.press(key + digit)
    page.keyboard.up('Alt')


def key_event(page, type_, key, code, alt=False, repeat=False):
    """A key event made on the field, e.g. as a layout or a lost event gives
    it; whether it was not taken."""
    return page.evaluate("""([type, key, code, altKey, repeat]) => document.querySelector('#scanField').dispatchEvent(
        new KeyboardEvent(type, { key, code, altKey, repeat, bubbles: true, cancelable: true }))""", [type_, key, code, alt, repeat])


def test_a_character_typed_as_alt_and_its_code_is_read(paused):
    # A scanner set to US English types the umlauts as Alt 0252 and Alt 0223
    page = paused.page
    page.evaluate("""() => {
        window.prevented = [];
        addEventListener('keydown', e => { if (e.altKey && /^Digit|^Numpad/.test(e.code)) window.prevented.push(e.defaultPrevented); });
    }""")
    page.keyboard.type('Gr')
    alt_code(page, 'Digit', '0252')
    alt_code(page, 'Digit', '0223')
    page.keyboard.type('e 5')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Grüße 5']
    assert page.evaluate('window.prevented') == [True] * 8


def test_alt_codes_of_the_bytes_of_a_character_in_utf8_are_read(paused):
    # Another scanner types ü as Alt 0195 and Alt 0188, its two bytes in UTF-8
    page = paused.page
    page.keyboard.type('Gr')
    for code in ('0195', '0188', '0195', '0159'):
        alt_code(page, 'Digit', code)
    page.keyboard.type('e 5')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Grüße 5']


@pytest.mark.parametrize('codes, echoes, code', [
    (['0252', '0223'], ['ü', 'ß'], 'Grüße 5'),
    # The bytes of UTF-8 come back as characters of Windows
    (['0195', '0188', '0195', '0159'], ['Ã', '¼', 'Ã', 'Ÿ'], 'Grüße 5'),
    (['129', '225'], ['ü', 'ß'], 'Grüße 5'),
])
def test_the_character_windows_types_after_an_alt_code_is_not_taken_twice(paused, codes, echoes, code):
    page = paused.page
    page.keyboard.type('Gr')
    for digits, echo in zip(codes, echoes):
        alt_code(page, 'Numpad', digits)
        page.keyboard.insert_text(echo)
    page.keyboard.type('e 5')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == [code]


def test_the_same_character_typed_after_another_key_is_kept(paused):
    page = paused.page
    alt_code(page, 'Numpad', '0252')
    page.keyboard.type('x')
    page.keyboard.insert_text('ü')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['üxü']


def test_a_byte_that_does_not_go_on_with_a_character_starts_anew(paused):
    page = paused.page
    for code in ('0195', '0195', '0188'):
        alt_code(page, 'Digit', code)
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Ãü']


def test_alt_codes_that_are_no_utf8_are_windows_characters(paused):
    page = paused.page
    alt_code(page, 'Digit', '0195')
    page.keyboard.type('x')
    alt_code(page, 'Digit', '0195')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['ÃxÃ']


def test_an_alt_code_last_in_a_scan_without_enter_is_kept(paused):
    page = paused.page
    page.keyboard.type('Gru')
    alt_code(page, 'Digit', '0223')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Gruß']


def scanner_keys(page, text, digits, up=True):
    """text, then Alt and digits, a key every 30 ms: the character of the
    Alt code comes 180 ms after the last one of text."""
    for key in text:
        page.clock.run_for(30)
        page.keyboard.press(key)
    page.clock.run_for(30)
    page.keyboard.down('Alt')
    for digit in digits:
        page.clock.run_for(30)
        page.keyboard.press('Digit' + digit)
    page.clock.run_for(30)
    if up:
        page.keyboard.up('Alt')


@pytest.mark.parametrize('digits, code', [('0252', 'Gruü'), ('0223', 'Gruß')])
def test_the_keys_of_an_alt_code_are_keys_of_a_fast_scan(paused, digits, code):
    page = paused.page
    scanner_keys(page, 'Gru', digits)
    page.clock.run_for(150)
    assert paused.so_far() == 0
    page.clock.run_for(100)
    paused.wait_for(1)
    assert paused.codes() == [code]


def test_a_scan_of_three_characters_ending_on_a_byte_held_is_fast(paused):
    page = paused.page
    scanner_keys(page, 'Ab', '0223')
    page.clock.run_for(150)
    assert paused.so_far() == 0
    page.clock.run_for(100)
    paused.wait_for(1)
    assert paused.codes() == ['Abß']


def test_alt_pressed_alone_before_a_scan_is_no_key_of_it(paused):
    # e.g. of Alt Tab, back to the station
    page = paused.page
    page.keyboard.press('Alt')
    page.clock.run_for(500)
    for key in 'A-17':
        page.clock.run_for(30)
        page.keyboard.press(key)
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['A-17']


def test_a_scan_does_not_end_while_alt_of_a_code_is_held(paused):
    page = paused.page
    scanner_keys(page, 'Gru', '0223', up=False)
    page.clock.run_for(300)
    assert paused.none_for(50) == 0
    page.keyboard.up('Alt')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Gruß']


def test_an_alt_up_that_does_not_come_holds_the_scan_two_seconds_at_most(paused):
    page = paused.page
    scanner_keys(page, 'Gru', '0223', up=False)
    page.clock.run_for(1800)
    assert paused.so_far() == 0
    page.clock.run_for(400)
    paused.wait_for(1)
    assert paused.codes() == ['Gru']


def test_a_scan_does_not_end_between_alt_down_and_its_digits(paused):
    page = paused.page
    for key in 'Gru':
        page.clock.run_for(30)
        page.keyboard.press(key)
    page.clock.run_for(30)
    page.keyboard.down('Alt')
    page.clock.run_for(300)
    for digit in '0223':
        page.keyboard.press('Digit' + digit)
    page.keyboard.up('Alt')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Gruß']


def test_a_lost_alt_up_with_a_byte_held_keeps_the_scan_and_leaves_its_code(paused):
    page = paused.page
    scanner_keys(page, 'Gru', '0195')
    scanner_keys(page, '', '0159', up=False)
    page.clock.run_for(2500)
    paused.wait_for(1)
    # Alt up comes late: the code it ends is left, the next scan is its own
    page.keyboard.up('Alt')
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(250)
    paused.wait_for(2)
    assert paused.codes() == ['GruÃ', 'A-17']


def test_the_digits_of_an_alt_code_let_go_elsewhere_are_left(paused):
    page = paused.page
    page.keyboard.down('Alt')
    page.keyboard.press('Digit0')
    page.keyboard.press('Digit2')
    # Alt up elsewhere, e.g. of Alt Tab
    page.focus('#scanShow')
    page.keyboard.up('Alt')
    page.focus('#scanField')
    alt_code(page, 'Digit', '0252')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['ü']


def test_a_scan_held_while_alt_is_down_ends_once_alt_is_up(paused):
    # Typed by hand, Enter, then Alt pressed, e.g. for Alt Tab
    page = paused.page
    for key in 'A-17':
        page.clock.run_for(60)
        page.keyboard.press(key)
    page.keyboard.press('Enter')
    page.clock.run_for(100)
    page.keyboard.down('Alt')
    page.clock.run_for(200)
    assert paused.none_for(50) == 0
    page.keyboard.up('Alt')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['A-17']


def test_an_end_that_waited_for_alt_up_and_was_given_up_does_not_come_back(paused):
    # Emptied and typed into by hand meanwhile, then Alt up
    page = paused.page
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(10)
    page.keyboard.down('Alt')
    page.clock.run_for(250)
    page.evaluate("""() => {
        const field = document.querySelector('#scanField');
        field.value = '';
        field.dispatchEvent(new InputEvent('input', { inputType: 'deleteContentBackward', bubbles: true }));
    }""")
    slow_key(page, 'xy')
    page.keyboard.up('Alt')
    page.clock.run_for(600)
    assert paused.none_for(50) == 0
    assert page.input_value('#scanField') == 'xy'


def test_a_scan_whose_end_waited_for_alt_up_leaves_out_what_was_there_before(paused):
    page = paused.page
    page.keyboard.press('x')
    page.clock.run_for(3000)
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    # Alt down later than a scanner's keys, its code makes the run slow
    page.clock.run_for(60)
    page.keyboard.down('Alt')
    page.clock.run_for(200)
    for digit in '0252':
        page.keyboard.press('Digit' + digit)
    page.keyboard.up('Alt')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['A-17ü']


def slow_key(page, ch):
    page.evaluate("""ch => {
        const field = document.querySelector('#scanField');
        field.value += ch;
        field.dispatchEvent(new InputEvent('input', { inputType: 'insertText', data: ch, bubbles: true }));
    }""", ch)


def test_an_end_that_waits_for_an_alt_up_that_does_not_come_comes_after_two_seconds(paused):
    page = paused.page
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(10)
    page.keyboard.down('Alt')
    page.clock.run_for(250)
    # Changed slowly while it waits, its Alt up lost
    slow_key(page, 'x')
    page.clock.run_for(1900)
    paused.wait_for(1)
    assert paused.codes() == ['A-17x']


def test_a_new_run_gives_up_an_end_that_waited_for_alt_up(paused):
    page = paused.page
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(100)
    page.keyboard.down('Alt')
    page.clock.run_for(150)
    # A key more than 2 s after the scan starts a run of its own
    page.clock.run_for(1810)
    slow_key(page, 'x')
    page.keyboard.up('Alt')
    page.clock.run_for(600)
    assert paused.none_for(50) == 0
    assert page.input_value('#scanField') == 'A-17x'


@pytest.fixture
def mac(browser, server, app):
    """The station on a Mac, its clock standing as with paused."""
    yield from opened(browser, server, app, clock=True, script="Object.defineProperty(navigator, 'platform', { get: () => 'MacIntel' })")


def test_option_and_a_digit_on_a_mac_types_its_character(mac):
    # Option 5 on a German Mac types [
    assert key_event(mac.page, 'keydown', '[', 'Digit5', alt=True) is True


def test_an_alt_code_on_the_keypad_of_a_mac_is_read(mac):
    page = mac.page
    alt_code(page, 'Numpad', '0252')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    mac.wait_for(1)
    assert mac.codes() == ['\u00fc']


def test_an_alt_code_late_after_a_scan_keeps_the_scan(paused):
    # Alt down right after the scan, its code 2 s later
    page = paused.page
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(100)
    page.keyboard.down('Alt')
    page.clock.run_for(1940)
    for digit in '0252':
        page.keyboard.press('Digit' + digit)
    page.keyboard.up('Alt')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['A-17\u00fc']


def test_bytes_that_start_anew_keep_a_scan_fast(paused):
    page = paused.page
    scanner_keys(page, 'Ab', '0195')
    scanner_keys(page, '', '0195')
    scanner_keys(page, '', '0188')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Ab\u00c3\u00fc']


def test_digits_of_a_code_after_its_time_limit_are_left(paused):
    page = paused.page
    for key in 'Gru':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.keyboard.down('Alt')
    page.keyboard.press('Digit0')
    page.keyboard.press('Digit1')
    page.clock.run_for(2100)
    paused.wait_for(1)
    page.keyboard.press('Digit5')
    page.keyboard.press('Digit9')
    page.keyboard.up('Alt')
    page.clock.run_for(600)
    assert paused.none_for(50) == 1
    assert page.input_value('#scanField') == ''


def test_a_byte_held_by_hand_long_before_is_no_character_of_a_scan(paused):
    page = paused.page
    slow_key(page, 'x')
    alt_code(page, 'Digit', '0195')
    page.clock.run_for(3000)
    page.keyboard.press('A')
    page.clock.run_for(10)
    page.keyboard.press('B')
    page.clock.run_for(600)
    assert paused.none_for(50) == 0
    assert page.input_value('#scanField') == 'xAB'


def test_an_alt_code_on_the_digits_of_a_french_layout_is_read(paused):
    # The digit row of AZERTY types &, e, ( and so on without Shift
    page = paused.page
    key_event(page, 'keydown', 'Alt', 'AltLeft', alt=True)
    for key, code in [('\u00e0', 'Digit0'), ('\u00e9', 'Digit2'), ('(', 'Digit5'), ('\u00e9', 'Digit2')]:
        key_event(page, 'keydown', key, code, alt=True)
    key_event(page, 'keyup', 'Alt', 'AltLeft')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['\u00fc']


def test_a_slow_change_while_alt_is_down_keeps_the_end_that_waits(paused):
    # e.g. Option and a key on a Mac
    page = paused.page
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(10)
    page.keyboard.down('Alt')
    page.clock.run_for(250)
    slow_key(page, 'x')
    page.keyboard.up('Alt')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['A-17x']


def test_the_character_windows_types_after_a_scan_has_ended_is_not_a_scan(paused):
    page = paused.page
    scanner_keys(page, 'Gru', '0223')
    page.clock.run_for(250)
    paused.wait_for(1)
    # Late on a busy machine
    page.keyboard.insert_text('ß')
    page.clock.run_for(600)
    assert paused.none_for(50) == 1
    assert page.input_value('#scanField') == ''


def test_alt_held_down_holds_a_scan_from_its_first_press(paused):
    # Its key repeats while held
    page = paused.page
    for key in 'Gru':
        page.clock.run_for(30)
        page.keyboard.press(key)
    page.keyboard.down('Alt')
    for _ in range(4):
        page.clock.run_for(500)
        key_event(page, 'keydown', 'Alt', 'AltLeft', alt=True, repeat=True)
    page.clock.run_for(100)
    paused.wait_for(1)
    assert paused.codes() == ['Gru']


def test_alt_and_digits_that_type_nothing_are_no_key_of_a_scan(paused):
    # e.g. Alt 1 as a shortcut, a second before the scan
    page = paused.page
    alt_code(page, 'Digit', '1')
    page.clock.run_for(1000)
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['A-17']


def test_an_alt_down_long_before_a_code_does_not_cut_it(paused):
    # Alt down seen here long before, its Alt up elsewhere; the digits and
    # Alt up of the code come without an Alt down of their own
    page = paused.page
    key_event(page, 'keydown', 'Alt', 'AltLeft', alt=True)
    page.clock.run_for(3000)
    for key in 'Gru':
        page.clock.run_for(30)
        page.keyboard.press(key)
    for digit in '0223':
        key_event(page, 'keydown', digit, 'Digit' + digit, alt=True)
    key_event(page, 'keyup', 'Alt', 'AltLeft')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Gruß']


def test_alt_and_a_digit_that_type_nothing_long_after_a_key_are_no_key_of_a_scan(paused):
    page = paused.page
    page.keyboard.press('x')
    page.clock.run_for(3000)
    alt_code(page, 'Digit', '1')
    page.clock.run_for(1000)
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['A-17']


def test_a_slow_code_that_types_nothing_leaves_a_scan_fast(paused):
    # e.g. GS of GS1 codes as Alt 0029, its keys slower than the scan
    page = paused.page
    for key in 'ABC':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(10)
    page.keyboard.down('Alt')
    for digit in '0029':
        page.clock.run_for(60)
        page.keyboard.press('Digit' + digit)
    page.keyboard.up('Alt')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['ABC']


def test_the_character_windows_types_after_a_code_left_at_its_time_limit_is_taken(paused):
    page = paused.page
    for key in 'Gru':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.keyboard.down('Alt')
    page.keyboard.press('Digit0')
    page.keyboard.press('Digit1')
    page.clock.run_for(2100)
    paused.wait_for(1)
    page.keyboard.press('Digit5')
    page.keyboard.press('Digit9')
    page.keyboard.up('Alt')
    # Windows types the character of 0159 once more
    page.keyboard.insert_text('\u0178')
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(250)
    paused.wait_for(2)
    assert paused.codes() == ['Gru', 'A-17']


def test_a_code_that_types_nothing_takes_back_the_end_its_keys_set(paused):
    # Fast only with the keys of the code, text left in the field before
    page = paused.page
    page.keyboard.press('x')
    page.clock.run_for(3000)
    page.keyboard.insert_text('ABC')
    alt_code(page, 'Digit', '0000')
    page.clock.run_for(600)
    assert paused.none_for(50) == 0
    assert page.input_value('#scanField') == 'xABC'


def test_a_byte_held_before_the_field_is_emptied_is_left(paused):
    page = paused.page
    alt_code(page, 'Digit', '0195')
    page.evaluate("""() => {
        const field = document.querySelector('#scanField');
        field.value = '';
        field.dispatchEvent(new InputEvent('input', { inputType: 'deleteContentBackward', bubbles: true }));
    }""")
    for key in 'A-17':
        page.clock.run_for(10)
        page.keyboard.press(key)
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['A-17']


def test_a_key_typed_long_before_a_scan_ending_on_an_alt_code_is_left_out(paused):
    page = paused.page
    page.keyboard.press('x')
    page.clock.run_for(3000)
    scanner_keys(page, 'Gru', '0223')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['Gruß']


def test_alt_codes_without_a_leading_zero_are_the_old_dos_characters(paused):
    page = paused.page
    alt_code(page, 'Numpad', '129')
    alt_code(page, 'Numpad', '0128')
    alt_code(page, 'Numpad', '65')
    page.keyboard.press('Enter')
    page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.codes() == ['ü€A']


def test_lines_a_scanner_sends_after_a_short_stop_belong_to_the_code(paused):
    # e.g. a Bluetooth scanner that sends a contact in bursts
    paused.scan('BEGIN:VCARD\nFN:Erika Muster\n', end=None, wait=False)
    paused.page.clock.run_for(120)
    paused.scan('END:VCARD\n', end=None, wait=False)
    paused.page.clock.run_for(250)
    paused.wait_for(1)
    assert paused.none_for(400) == 1
    assert paused.codes() == ['BEGIN:VCARD\nFN:Erika Muster\nEND:VCARD']


def test_scans_while_printing_wait_their_turn(station):
    page = station.page
    station.hold = True
    station.scan('A')
    station.wait_for(1)
    page.wait_for_selector('#scanResult:has-text("Printing...")')
    station.scan('B')
    page.wait_for_selector('#scanResult:has-text("Printing, the next scans wait their turn")')
    # The first one answers after a second, the second is sent only then
    assert station.none_for(1000) == 1
    station.hold = False
    route, fields = station.held.pop()
    station.fulfill(route, fields)
    station.wait_for(2)
    assert station.codes() == ['A', 'B']
    page.wait_for_selector('#scanResult:has-text("Printed: Box")')
    page.wait_for_function("() => document.querySelector('#scanResult .scan-code').textContent === 'B'")


def test_scan_after_a_click_elsewhere_is_caught(paused):
    station = paused
    page = station.page
    page.click('#scanShow')
    page.click('#scanShow')
    assert not page.is_checked('#scanShow')
    page.mouse.click(1500, 850)
    station.scanner('C-3')
    station.wait_for(1)
    assert station.none_for(300) == 1
    assert station.codes() == ['C-3']
    assert 'preview_only' not in station.requests[0]


def test_typing_outside_the_station_never_prints(station):
    page = station.page
    page.evaluate("() => { location.hash = 'edit'; }")
    page.wait_for_selector('#field')
    assert page.locator('#scanField').count() == 0
    page.click('#field')
    page.keyboard.type('A-17', delay=5)
    page.keyboard.press('Enter')
    page.keyboard.insert_text('Pasted text\nwith two lines')
    page.evaluate("() => { dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange')); }")
    assert station.none_for(600) == 0
    assert page.evaluate("() => document.activeElement.id") == 'field'


def test_show_only_sends_preview_only(paused):
    station = paused
    page = station.page
    page.click('#scanShow')
    assert page.is_checked('#scanShow')
    station.scanner('A-17')
    station.wait_for(1)
    assert station.requests[0]['preview_only'] == '1'
    page.wait_for_selector('#scanResult:has-text("Shown, not printed")')
    assert page.locator('#scanResult img').count() == 1
    # Off again after the page is loaded again
    station.resume()
    page.reload()
    page.wait_for_selector('#scanField:focus')
    station.pause()
    assert not page.is_checked('#scanShow')


def test_the_label_is_shown_as_printed_on_its_tape(station):
    # The server tells the tape it placed the label on, e.g., one whose colors the VC-500W saturates
    page = station.page
    station.answer = (200, {'success': True, 'printed': False, 'label': 'Box', 'filled': {'code': 'A-17'}, 'image': IMAGE, 'label_size': 'vc9'})
    station.scan('A-17')
    page.wait_for_selector('#scanResult img')
    assert page.eval_on_selector('#scanResult img', 'img => getComputedStyle(img).filter').startswith('url("#printed-')
    station.answer = None
    station.scan('B-2')
    page.wait_for_function("() => document.querySelector('#scanResult .scan-code').textContent === 'B-2' && document.querySelector('#scanResult img')")
    assert page.eval_on_selector('#scanResult img', 'img => getComputedStyle(img).filter') == 'none'


def test_refusal_is_shown_without_an_image(paused):
    station = paused
    page = station.page
    message = 'The label has several blanks and none named code.'
    hint = 'In the editor, rename the blank "Room" of "Box" to code.'
    station.answer = (400, {'success': False, 'message': message, 'hint': '<b>' + hint + '</b>'})
    station.scanner('A-17')
    page.wait_for_selector('#scanResult .warn')
    assert message in card(page)
    assert page.inner_text('#scanResult .scan-hint') == '<b>' + hint + '</b>'
    assert page.locator('#scanResult img').count() == 0


def test_label_no_longer_saved(station):
    page = station.page
    station.answer = (404, {'success': False, 'message': 'Not found'})
    station.scan('<b>A-17</b>')
    page.wait_for_selector('#scanResult:has-text("Box is no longer saved, choose another label")')
    assert page.locator('#scanResult img, #scanResult .scan-code b').count() == 0
    assert '<b>A-17</b>' in card(page)


def test_long_codes_are_shortened(station):
    page = station.page
    page.keyboard.insert_text('x' * 300)
    page.keyboard.press('Enter')
    station.wait_for(1)
    assert len(station.codes()[0]) == 300
    page.wait_for_selector('#scanResult:has-text("Printed: Box")')
    assert page.inner_text('#scanResult .scan-code') == 'x' * 200 + '...'


def test_station_remembers_its_label(paused, server):
    station = paused
    page = station.page
    station.resume()
    page.goto(server + '/labeldesigner/#scan')
    page.reload()
    page.wait_for_selector('#scanField:focus')
    station.pause()
    assert page.inner_text('#scanTitle') == 'Box'
    station.scanner('A-17')
    station.wait_for(1)
    assert station.requests[0]['name'] == BOX


def test_change_picks_another_label(paused):
    station = paused
    page = station.page
    station.resume()
    page.click('#scanChange')
    page.click('.scan-pick [data-name="TODO-List.json"]')
    page.wait_for_function("() => location.hash === '#scan/TODO-List.json'")
    page.wait_for_selector('#scanTitle:text-is("TODO List")')
    page.wait_for_selector('#scanField:focus')
    station.pause()
    station.scanner('A-17')
    station.wait_for(1)
    assert station.none_for(300) == 1
    assert station.requests[0]['name'] == 'TODO-List.json'


def test_a_station_opened_again_sends_each_scan_once(paused):
    station = paused
    page = station.page
    station.resume()
    page.evaluate("() => { location.hash = 'edit'; }")
    page.wait_for_selector('#field')
    page.evaluate(f"() => {{ location.hash = 'scan/{BOX}'; }}")
    page.wait_for_selector('#scanField:focus')
    page.click('#scanChange')
    page.click(f'.scan-pick [data-name="{BOX}"]')
    page.wait_for_selector('.scan-pick', state='detached')
    page.wait_for_selector('#scanField:focus')
    station.pause()
    station.scanner('A-17')
    station.wait_for(1)
    assert station.none_for(300) == 1
    assert station.codes() == ['A-17']


def test_a_label_opened_from_the_search_leaves_the_station(paused):
    station = paused
    page = station.page
    page.keyboard.press('Control+k')
    page.wait_for_selector('.palette #palQ:focus')
    page.keyboard.type('Box')
    page.wait_for_selector('.res:has-text("Box")')
    page.keyboard.press('Enter')
    page.wait_for_selector('#print', state='visible')
    assert page.evaluate('() => document.body.dataset.view') == 'edit'
    assert page.evaluate('() => labelEditor.S.edit.title') == 'Box'
    assert page.locator('#scanField').count() == 0
    station.scanner('A-17', end=None)
    assert station.none_for(500) == 0


def test_a_stray_character_does_not_slow_a_later_scan(station):
    page = station.page
    page.keyboard.type('x')
    page.wait_for_timeout(2300)
    station.scan('A-17', end=None, wait=False)
    station.wait_for(1)
    page.keyboard.type('y')
    page.wait_for_timeout(2300)
    station.scan('B-42\n', end=None)
    station.wait_for(2)
    assert station.none_for(300) == 2
    assert station.codes() == ['A-17', 'B-42']


def test_an_answer_that_is_no_json_is_a_failure(station):
    page = station.page
    station.answer = (200, None)
    station.scan('A-17')
    page.wait_for_selector('#scanResult .warn')
    assert 'Shown, not printed' not in card(page)
    assert 'Printed' not in card(page)
    assert page.locator('#scanResult img').count() == 0


def test_the_code_in_the_card_can_be_selected(paused):
    station = paused
    page = station.page
    station.scan('A-17')
    page.wait_for_selector('#scanResult:has-text("Printed: Box")')
    code = page.locator('#scanResult .scan-code').bounding_box()
    page.mouse.move(code['x'] + 1, code['y'] + code['height'] / 2)
    page.mouse.down()
    page.mouse.move(code['x'] + code['width'] - 1, code['y'] + code['height'] / 2, steps=5)
    page.mouse.up()
    station.wait(100)
    assert page.evaluate('() => getSelection().toString()') == 'A-17'
    # Clicked away, the next scan is caught again
    page.mouse.click(1500, 850)
    page.wait_for_selector('#scanField:focus')
    station.scanner('B-42')
    station.wait_for(2)
    assert station.codes() == ['A-17', 'B-42']


def test_a_scan_with_the_code_in_the_card_selected_is_caught(paused):
    station = paused
    page = station.page
    station.scan('A-17')
    page.wait_for_selector('#scanResult:has-text("Printed: Box")')
    code = page.locator('#scanResult .scan-code').bounding_box()
    page.mouse.move(code['x'] + 1, code['y'] + code['height'] / 2)
    page.mouse.down()
    page.mouse.move(code['x'] + code['width'] - 1, code['y'] + code['height'] / 2, steps=5)
    page.mouse.up()
    page.wait_for_function("() => getSelection().toString() === 'A-17'")
    station.wait(100)
    assert page.evaluate('() => getSelection().toString()') == 'A-17'
    assert page.evaluate('() => document.activeElement.id') != 'scanField'
    station.scanner('B-42')
    station.wait_for(2)
    assert station.none_for(300) == 2
    assert station.codes() == ['A-17', 'B-42']
    assert page.evaluate('() => getSelection().toString()') == ''


def test_space_presses_a_button_of_the_station(paused):
    station = paused
    page = station.page
    page.focus('#scanChange')
    page.keyboard.press(' ')
    page.wait_for_selector('.scan-pick')
    page.keyboard.press('Escape')
    page.wait_for_selector('#scanField:focus')
    page.focus('#printerChip')
    page.keyboard.press(' ')
    page.wait_for_selector('.pp')
    page.keyboard.press('Escape')
    page.wait_for_selector('#scanField:focus')
    assert page.input_value('#scanField') == ''
    # A scan typed with a button focused lands in the field whole
    page.focus('#scanChange')
    station.scanner('A-17')
    station.wait_for(1)
    assert station.none_for(300) == 1
    assert station.codes() == ['A-17']


def test_a_scan_with_the_switch_focused_is_caught(paused):
    station = paused
    page = station.page
    page.keyboard.press('Tab')
    assert page.evaluate('() => document.activeElement.id') == 'scanShow'
    station.scanner('A-17')
    station.wait_for(1)
    assert station.none_for(300) == 1
    assert station.codes() == ['A-17']
    assert not page.is_checked('#scanShow')
    assert 'preview_only' not in station.requests[0]


def test_space_presses_the_switch_of_the_station(station):
    page = station.page
    page.keyboard.press('Tab')
    assert page.evaluate('() => document.activeElement.id') == 'scanShow'
    page.keyboard.press(' ')
    assert page.is_checked('#scanShow')
    assert page.input_value('#scanField') == ''
    assert station.none_for(300) == 0


def test_a_pointer_released_outside_the_window_does_not_hold_the_focus(station):
    page = station.page
    blurred = """() => new Promise(done => {
        document.querySelector('#scanField').blur();
        setTimeout(() => done(document.activeElement.id), 50);
    })"""
    # Pressed, the focus stays where the press puts it
    page.evaluate("() => document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, buttons: 1 }))")
    assert page.evaluate(blurred) != 'scanField'
    # Released outside the window: the next move without a button down ends the press
    page.evaluate("() => document.body.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, buttons: 0 }))")
    page.evaluate("() => document.querySelector('#scanField').focus()")
    assert page.evaluate(blurred) == 'scanField'


def test_tab_in_the_empty_field_moves_on(station):
    page = station.page
    page.keyboard.press('Tab')
    assert page.evaluate('() => document.activeElement.id') == 'scanShow'
    assert station.none_for(200) == 0


def test_without_a_label_the_picker_opens(browser, server, app):
    context, page, station, errors = open_station(browser, server, app, {'width': 1600, 'height': 900}, '#scan')
    page.click(f'.scan-pick [data-name="{BOX}"]')
    page.wait_for_selector('#scanTitle:text-is("Box")')
    page.wait_for_selector('#scanField:focus')
    context.close()
    assert errors == []


def test_reached_from_the_saved_label_and_the_search(station, server):
    page = station.page
    page.goto(server + '/labeldesigner/#edit')
    page.wait_for_selector('#field .ln')
    page.click('#tabs [data-tab="templates"]')
    page.click('.tpl-nav [data-cat="saved"]')
    page.click('.thumb:has-text("Box")')
    # In "Use from anywhere", not one more button next to it
    assert page.locator('.tpl-acts #tplScan').count() == 0
    page.click('#tplLinks')
    page.click('#tplLinksBox #tplScan')
    page.wait_for_function(f"() => location.hash === '#scan/{BOX}'")
    page.wait_for_selector('#scanField:focus')
    assert page.locator('.tpl').count() == 0
    assert page.locator('#tabs a.on').evaluate_all('tabs => tabs.map(t => t.dataset.tab)') == ['edit']
    page.evaluate("() => { location.hash = 'edit'; }")
    page.wait_for_selector('#field')
    page.keyboard.press('Control+k')
    page.wait_for_selector('.palette #palQ:focus')
    page.keyboard.type('>scan')
    page.wait_for_selector('.res.cmd:has-text("Scan to print")')
    page.keyboard.press('Enter')
    page.wait_for_selector('#scanField:focus')
    assert page.inner_text('#scanTitle') == 'Box'


def test_station_fits_a_phone(browser, server, app):
    context, page, station, errors = open_station(browser, server, app, {'width': 390, 'height': 844})
    page.wait_for_selector('#scanField:focus')
    station.scan('A-17')
    page.wait_for_selector('#scanResult:has-text("Printed: Box")')
    assert page.evaluate('() => document.documentElement.scrollWidth') <= 390
    assert page.locator('#scanField').is_visible()
    page.locator('#scanResult').scroll_into_view_if_needed()
    assert page.locator('#scanResult').is_visible()
    assert not page.locator('#mainActs').is_visible()
    context.close()
    assert errors == []


def test_a_phone_keeps_its_keyboard_closed_until_the_field_is_tapped(browser, server, app):
    context, page, station, errors = open_station(browser, server, app, {'width': 390, 'height': 844}, clock=True, is_mobile=True, has_touch=True)
    page.wait_for_selector('#scanField:focus')
    station.pause()
    assert page.evaluate("() => matchMedia('(pointer: coarse)').matches")
    # A scanner types without the keyboard of the screen
    assert page.get_attribute('#scanField', 'inputmode') == 'none'
    station.scan('A-17')
    station.wait_for(1)
    # Tapped, the field takes typing by hand until the scan ends
    page.tap('#scanField')
    assert page.get_attribute('#scanField', 'inputmode') == 'text'
    station.scanner('B-42')
    station.wait_for(2)
    page.wait_for_function("() => document.querySelector('#scanField').getAttribute('inputmode') === 'none'")
    assert station.codes() == ['A-17', 'B-42']
    context.close()
    assert errors == []
