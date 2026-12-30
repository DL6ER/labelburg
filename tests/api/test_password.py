"""LABELBURG_PASSWORD: with it set, every page and the API ask for it, browsers sign
in with a cookie, programs send it as a bearer token or by HTTP Basic."""
import base64
import os
import re
import stat
import threading
import time

import pytest

from app import create_app, password
from config import Config
from tests.helpers import make_client

PAGE = {'Accept': 'text/html,application/xhtml+xml'}
URL = '/labeldesigner/api/repository/list'
WRONG = {'Authorization': 'Bearer wrong'}
RIGHT = {'Authorization': 'Bearer secret'}


@pytest.fixture
def clock(monkeypatch):
    """The time wrong passwords are counted by, moved on by hand."""
    now = [1000.0]
    monkeypatch.setattr(password, '_now', lambda: now[0])
    return now


def other(address: str) -> dict:
    return {'environ_base': {'REMOTE_ADDR': address}}


@pytest.fixture
def client(tmp_path):
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['LABELBURG_PASSWORD'] = 'secret'
    return client


def signed_in(client, word='secret', target='/labeldesigner/'):
    response = client.post('/signin', data={'password': word, 'next': target})
    assert response.status_code == 303
    return response


def cookie_of(response) -> str:
    return response.headers['Set-Cookie']


def basic(user: str, word: str) -> dict:
    return {'Authorization': 'Basic ' + base64.b64encode(f'{user}:{word}'.encode()).decode()}


def test_without_a_password_all_is_open_as_before(tmp_path):
    client = make_client(tmp_path, empty_repo=True)
    assert client.get('/labeldesigner/', headers=PAGE).status_code == 200
    response = client.get('/labeldesigner/api/repository/list')
    assert response.status_code == 200 and 'Set-Cookie' not in response.headers
    assert client.get('/signin').status_code == 404
    assert client.post('/signout').status_code == 404
    # Nothing is kept for it
    assert '.secret_key' not in os.listdir(tmp_path / 'label_repo')


def test_the_password_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv('LABELBURG_PASSWORD', 'from the environment')
    assert create_app().config['LABELBURG_PASSWORD'] == 'from the environment'
    # Empty, e.g. LABELBURG_PASSWORD= in a compose file, it is none
    monkeypatch.setenv('LABELBURG_PASSWORD', '')
    assert create_app().config['LABELBURG_PASSWORD'] == ''


def test_spaces_around_the_password_are_no_part_of_it(monkeypatch, tmp_path):
    # e.g. LABELBURG_PASSWORD=secret  in a compose file
    monkeypatch.setenv('LABELBURG_PASSWORD', ' secret \t')
    client = make_client(tmp_path, empty_repo=True)
    assert password.password(client.application) == 'secret'
    assert client.get(URL, headers=RIGHT).status_code == 200
    assert client.get(URL, headers=basic('user', 'secret')).status_code == 200
    signed_in(client)
    # Also set once the app runs
    client.application.config['LABELBURG_PASSWORD'] = ' another\n'
    assert client.get(URL, headers={'Authorization': 'Bearer another'}).status_code == 200
    # Only spaces are no password
    client.application.config['LABELBURG_PASSWORD'] = '   '
    other = client.application.test_client()
    assert other.get(URL).status_code == 200 and other.get('/signin').status_code == 404
    assert '"password": false' in other.get('/labeldesigner/').get_data(as_text=True)


@pytest.mark.parametrize('word', ['pässwort', 'a=b', 'hook'])
def test_the_webhook_password_is_compared_as_the_password(tmp_path, word):
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['WEBHOOK_PASSWORD'] = word
    url = '/labeldesigner/api/webhook/print'
    # A server hands over a header as its bytes decoded as Latin-1
    for kwargs in ({'headers': {'Authorization': 'Bearer ' + word.encode().decode('latin-1')}},
                   {'headers': {'Authorization': 'bearer  ' + word.encode().decode('latin-1')}},
                   # The whole header, without Bearer
                   {'headers': {'Authorization': word.encode().decode('latin-1')}},
                   {'data': {'password': word}}, {'json': {'password': word}}):
        response = client.post(url, **kwargs)
        assert response.status_code == 400 and response.get_json()['message'] == 'No images provided', kwargs
    # Wrong ones are never refused for a while
    for headers in [{'Authorization': 'Bearer wrong'}, {'Authorization': 'wrong'}, {'Authorization': 'Basic ' + word}] * 4:
        assert client.post(url, headers=headers).status_code == 401
    assert client.post(url, data={'password': word}).get_json()['message'] == 'No images provided'
    # Only a text is taken as the password, never another JSON value
    for value in (None, False, [], {}, 0):
        assert client.post(url, json={'password': value}).status_code == 401


def test_spaces_around_the_webhook_password_are_no_part_of_it(monkeypatch, tmp_path):
    monkeypatch.setenv('WEBHOOK_PASSWORD', ' hook\t')
    client = make_client(tmp_path, empty_repo=True)
    response = client.post('/labeldesigner/api/webhook/print', headers={'Authorization': 'Bearer hook'})
    assert response.status_code == 400 and response.get_json()['message'] == 'No images provided'
    assert client.post('/labeldesigner/api/webhook/print', data={'password': 'hook'}).get_json()['message'] == 'No images provided'
    # Only spaces turn it off
    client.application.config['WEBHOOK_PASSWORD'] = '   '
    assert client.post('/labeldesigner/api/webhook/print', headers={'Authorization': 'Bearer    '}).status_code == 403


def test_a_plain_password_variable_is_not_taken(monkeypatch, tmp_path):
    # e.g. from an env file shared with a database
    monkeypatch.setenv('PASSWORD', 'of the database')
    client = make_client(tmp_path, empty_repo=True)
    assert client.application.config['LABELBURG_PASSWORD'] == ''
    assert client.get('/labeldesigner/api/repository/list').status_code == 200


def test_pages_lead_to_the_sign_in_page_and_back(client):
    for path, back in (('/labeldesigner/', '/labeldesigner/'), ('/', '/'), ('/labeldesigner/?shared=x', '/labeldesigner/?shared%3Dx'),
                       ('/labeldesigner/nothing%20here', '/labeldesigner/nothing%2520here')):
        response = client.get(path, headers=PAGE)
        assert response.status_code == 303 and response.headers['Location'] == f'/signin?next={back}', path
    response = client.post('/signin', data={'password': 'secret', 'next': '/labeldesigner/nothing%20here'})
    assert response.headers['Location'] == '/labeldesigner/nothing%20here'
    client.post('/signout')
    # As browsers tell a page they open
    response = client.get('/labeldesigner/', headers={'Sec-Fetch-Mode': 'navigate', 'Accept': '*/*'})
    assert response.headers['Location'] == '/signin?next=/labeldesigner/'
    # What a phone shares with the installed app cannot be sent again
    response = client.post('/labeldesigner/share', data={'text': 'x'}, headers={'Sec-Fetch-Mode': 'navigate'})
    assert response.status_code == 303 and response.headers['Location'] == '/signin'
    page = client.get('/signin?next=/labeldesigner/').get_data(as_text=True)
    assert 'type="password"' in page and '>Sign in</button>' in page and 'value="/labeldesigner/"' in page
    assert 'Wrong password' not in page


def _requests(app):
    """Each route with each of its methods, a path for its variables."""
    for rule in app.url_map.iter_rules():
        if rule.endpoint in password.OPEN:
            continue
        path = re.sub(r'<(?:\w+:)?\w+>', 'x', rule.rule)
        for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
            yield method, path


def test_every_route_but_the_open_ones_asks_for_the_password(client):
    asked = list(_requests(client.application))
    # The API, also its downloads and what pages poll, and the pages
    assert ('GET', '/labeldesigner/api/history/x/preview.png') in asked and ('GET', '/labeldesigner/api/printer_status') in asked
    assert ('GET', '/labeldesigner/') in asked and ('POST', '/labeldesigner/api/print') in asked
    for method, path in asked:
        response = client.open(path, method=method)
        assert response.status_code == 401, (method, path)
        assert response.headers['WWW-Authenticate'] == 'Bearer'
        # Fridge Assistant reads the reason in error
        refused = ({'ok': False, 'error': 'Wrong or missing password'} if '/fridge-assistant/' in path
                   else {'success': False, 'message': 'Wrong or missing password'})
        assert response.get_json() == refused, (method, path)
    # Also pages a script asks for, images and what is not there
    for path, headers in (('/labeldesigner/', {}), ('/labeldesigner/api/demos/preview?id=x', {'Accept': 'image/avif,image/*'}),
                          ('/nothing-here', {}), ('/labeldesigner/', {'Sec-Fetch-Mode': 'cors', **PAGE})):
        assert client.get(path, headers=headers).status_code == 401, path


def test_open_without_the_password(client):
    # The sign-in page with its style sheet and icons, the manifest and the
    # icons of the installed app, which browsers load without cookies
    for path in ('/signin', '/static/designer/main.css', '/static/images/favicon/favicon-32x32.png', '/static/manifest.json',
                 '/static/images/app/icon-192.png', '/static/images/app/apple-touch-icon.png'):
        assert client.get(path).status_code == 200, path


def test_the_webhook_keeps_its_own_password(client):
    url = '/labeldesigner/api/webhook/print'
    assert client.post(url, headers={'Authorization': 'Bearer secret'}).status_code == 403
    client.application.config['WEBHOOK_PASSWORD'] = 'hook'
    response = client.post(url, headers={'Authorization': 'Bearer hook'})
    assert response.status_code == 400 and response.get_json()['message'] == 'No images provided'
    assert client.post(url, data={'password': 'hook'}).get_json()['message'] == 'No images provided'
    # Not the one of LABELBURG_PASSWORD
    response = client.post(url, headers={'Authorization': 'Bearer secret'})
    assert response.status_code == 401 and response.get_json()['message'] == 'Unauthorized'


def test_signing_in_keeps_a_cookie_for_a_year(client):
    response = signed_in(client, target='/labeldesigner/?shared=x#settings')
    assert response.headers['Location'] == '/labeldesigner/?shared=x#settings'
    cookie = cookie_of(response)
    assert re.fullmatch(r'labelburg_[0-9a-f]{8}=[^;]+; Expires=[^;]+; Max-Age=31536000; HttpOnly; Path=/; SameSite=Lax', cookie)
    assert 'secret' not in cookie
    assert client.get('/labeldesigner/api/repository/list').status_code == 200
    page = client.get('/labeldesigner/', headers=PAGE)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert '"password": true' in html and '"signout": "/signout"' in html and 'secret' not in html
    # Signed in, the sign-in page leads on
    assert client.get('/signin?next=/labeldesigner/%23edit').headers['Location'] == '/labeldesigner/#edit'


def test_the_cookie_is_secure_over_https(client):
    assert '; Secure' in cookie_of(client.post('/signin', data={'password': 'secret'}, base_url='https://localhost'))
    # X-Forwarded-Proto counts only behind a proxy PROXY_COUNT trusts
    response = client.post('/signin', data={'password': 'secret'}, headers={'X-Forwarded-Proto': 'https'})
    assert '; Secure' not in cookie_of(response)


def test_the_cookie_behind_a_proxy_below_a_path(monkeypatch, tmp_path):
    monkeypatch.setenv('PROXY_COUNT', '1')
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['LABELBURG_PASSWORD'] = 'secret'
    proxy = {'X-Forwarded-Proto': 'https', 'X-Forwarded-Prefix': '/labels'}
    response = client.get('/labeldesigner/', headers={**proxy, **PAGE})
    assert response.headers['Location'] == '/labels/signin?next=/labels/labeldesigner/'
    response = client.post('/signin', data={'password': 'secret', 'next': '/labels/labeldesigner/'}, headers=proxy)
    assert response.headers['Location'] == '/labels/labeldesigner/'
    cookie = cookie_of(response)
    assert '; Secure' in cookie and '; Path=/labels;' in cookie
    # As the browser sends it to https://<host>/labels/
    browser = client.application.test_client(use_cookies=False)
    assert browser.get('/labeldesigner/api/repository/list', headers={**proxy, 'Cookie': cookie.split(';')[0]}).status_code == 200
    response = client.post('/signout', headers=proxy)
    assert response.headers['Location'] == '/labels/signin' and '; Path=/labels;' in cookie_of(response)


def test_a_wrong_password_is_told(client):
    response = client.post('/signin', data={'password': 'Secret', 'next': '/labeldesigner/'})
    assert response.status_code == 401 and response.headers['WWW-Authenticate'] == 'Bearer'
    page = response.get_data(as_text=True)
    assert 'Wrong password' in page and 'value="/labeldesigner/"' in page
    assert 'Set-Cookie' not in response.headers
    assert client.post('/signin', data={}).status_code == 401
    for headers in ({'Authorization': 'Bearer secre'}, {'Authorization': 'Basic not base64!'}):
        assert client.get(URL, headers=headers).status_code == 401, headers
    # No password sent is no wrong one: after four wrong ones the right one is taken
    for headers in ({}, {'Authorization': 'Digest x'}, {}):
        assert client.get(URL, headers=headers).status_code == 401
    assert client.get(URL, headers=RIGHT).status_code == 200


def test_a_wrong_password_keeps_the_part_to_return_to(client):
    response = client.post('/signin', data={'password': 'wrong', 'next': '/labeldesigner/#settings/about'})
    assert response.status_code == 401 and 'value="/labeldesigner/#settings/about"' in response.get_data(as_text=True)


def test_five_wrong_passwords_refuse_the_address_for_a_minute(client, clock):
    began = time.monotonic()
    for _ in range(4):
        assert client.get(URL, headers=WRONG).status_code == 401
    response = client.get(URL, headers=WRONG)
    # Answered at once, no request waits
    assert time.monotonic() - began < 1
    assert response.status_code == 429 and response.headers['Retry-After'] == '60'
    assert response.get_json() == {'success': False, 'message': 'Too many tries. Try again in a minute.'}
    # Also the right one, from this address only
    assert client.get(URL, headers=RIGHT).status_code == 429
    response = client.post('/signin', data={'password': 'secret'})
    assert response.status_code == 429 and 'Set-Cookie' not in response.headers
    assert 'Too many tries. Try again in a minute.' in response.get_data(as_text=True)
    assert client.get(URL, headers=RIGHT, **other('192.0.2.7')).status_code == 200
    clock[0] += 59
    assert client.get(URL, headers=RIGHT).status_code == 429
    clock[0] += 1
    assert client.get(URL, headers=RIGHT).status_code == 200


def test_the_form_bearer_and_basic_count_alike(client, clock):
    client.post('/signin', data={'password': 'wrong'})
    client.get(URL, headers=WRONG)
    client.get(URL, headers=basic('user', 'wrong'))
    client.get(URL, headers={'Authorization': 'Basic not base64!'})
    response = client.post('/signin', data={'password': 'wrong'})
    assert response.status_code == 429 and response.headers['Retry-After'] == '60'
    page = response.get_data(as_text=True)
    assert 'Too many tries. Try again in a minute.' in page and 'Wrong password' not in page
    assert client.get(URL, headers=basic('user', 'secret')).status_code == 429


def test_the_right_password_starts_the_count_anew(client, clock):
    for _ in range(4):
        client.get(URL, headers=WRONG)
    assert client.get(URL, headers=RIGHT).status_code == 200
    for _ in range(4):
        assert client.get(URL, headers=WRONG).status_code == 401
    # So does a minute without a wrong one
    clock[0] += 60
    for _ in range(4):
        assert client.get(URL, headers=WRONG).status_code == 401
    assert client.get(URL, headers=RIGHT).status_code == 200


def test_a_browser_signed_in_at_a_refused_address_goes_on(client, clock):
    signed_in(client)
    guessing = client.application.test_client()
    for _ in range(5):
        guessing.get(URL, headers=WRONG)
    assert guessing.get(URL, headers=RIGHT).status_code == 429
    # Its cookie is no guess
    assert client.get(URL).status_code == 200


@pytest.mark.parametrize('refused, neighbor', [
    ('2a02:8100:1:2::1', '2a02:8100:1:2::2'), ('fd00::17', 'fd00::18'), ('fe80::17%eth0', 'fe80::18%eth0'),
    # 6to4 and Teredo, of clients on the internet
    ('2002:c000:205::1', '2002:c000:205::2'), ('2001:0:4136:e378::1', '2001:0:4136:e378::2')])
def test_each_ipv6_address_is_counted_on_its_own(client, clock, refused, neighbor):
    # One automation sending an old password does not refuse every device at home
    for _ in range(5):
        client.get(URL, headers=WRONG, **other(refused))
    assert client.get(URL, headers=RIGHT, **other(refused)).status_code == 429
    assert client.get(URL, headers=RIGHT, **other(neighbor)).status_code == 200


def test_ipv4_in_ipv6_is_counted_as_ipv4(client, clock):
    for _ in range(5):
        client.get(URL, headers=WRONG, **other('::ffff:192.0.2.5'))
    assert client.get(URL, headers=RIGHT, **other('192.0.2.5')).status_code == 429
    assert client.get(URL, headers=RIGHT, **other('192.0.2.6')).status_code == 200


def test_guesses_sent_at_once_are_counted_before_they_are_answered(client, monkeypatch):
    # Each compare takes a while, as if the guesses arrived together
    compare = password._matches
    monkeypatch.setattr(password, '_matches', lambda given, secret: time.sleep(0.02) or compare(given, secret))
    answers = []
    guesses = [threading.Thread(target=lambda: answers.append(password.attempt(client.application, '192.0.2.9', b'wrong', 'secret')))
               for _ in range(20)]
    for guess in guesses:
        guess.start()
    for guess in guesses:
        guess.join()
    assert answers.count(False) == 4 and answers.count(None) == 16


def test_a_long_password_sent_is_wrong_without_comparing_it(client, monkeypatch):
    compared = []
    comparable = password._comparable
    monkeypatch.setattr(password, '_comparable', lambda key, value: compared.append(len(value)) or comparable(key, value))
    assert client.post('/signin', data={'password': 'x' * 5_000_000}).status_code == 401
    assert client.get(URL, headers={'Authorization': 'Bearer ' + 'x' * 1025}).status_code == 401
    assert client.get(URL, headers={'Authorization': 'Bearer ' + 'x' * 1024}).status_code == 401
    assert max(compared) == 1024
    # Up to 1024 bytes are taken
    client.application.config['LABELBURG_PASSWORD'] = 'x' * 1024
    assert client.get(URL, headers={'Authorization': 'Bearer ' + 'x' * 1024}).status_code == 200


@pytest.mark.parametrize('length', [1025, 4000])
def test_a_password_set_longer_than_1024_bytes_is_taken(client, length):
    client.application.config['LABELBURG_PASSWORD'] = 'x' * length
    assert client.get(URL, headers={'Authorization': 'Bearer ' + 'x' * length}).status_code == 200
    assert client.get(URL, headers={'Authorization': 'Bearer ' + 'x' * (length + 1)}).status_code == 401


def test_a_token_set_longer_than_1024_bytes_is_taken(client):
    client.application.config.update(LABELBURG_PASSWORD='', MCP_TOKEN='t' * 2000)
    response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                           headers={'Accept': 'application/json, text/event-stream', 'Authorization': 'Bearer ' + 't' * 2000})
    assert response.status_code == 200


def test_the_password_set_is_worked_out_once(client):
    client.get(URL, headers=RIGHT)
    kept = password._state(client.application).secrets['password']
    for _ in range(3):
        client.get(URL, headers=WRONG)
        client.get(URL, headers=RIGHT)
    assert password._state(client.application).secrets['password'] is kept
    client.application.config['LABELBURG_PASSWORD'] = 'another'
    assert client.get(URL, headers={'Authorization': 'Bearer another'}).status_code == 200
    assert password._state(client.application).secrets['password'][0] == 'another'


def test_a_refused_client_is_refused_before_what_it_sent_is_derived(client, clock, monkeypatch):
    for _ in range(5):
        client.get(URL, headers=WRONG)
    derived = []
    comparable = password._comparable
    monkeypatch.setattr(password, '_comparable', lambda key, value: derived.append(value) or comparable(key, value))
    assert client.get(URL, headers=RIGHT).status_code == 429
    assert derived == []


def test_what_is_sent_is_measured_before_others_wait(client, monkeypatch):
    held = []
    within = password._within
    monkeypatch.setattr(password, '_within', lambda *args: held.append(password._state(client.application).counting.locked()) or within(*args))
    client.get(URL, headers=WRONG)
    client.get(URL, headers=RIGHT)
    assert held == [False, False]


def test_the_count_keeps_few_addresses(client, clock, monkeypatch):
    monkeypatch.setattr(password, 'MAX_COUNTED', 3)
    for address in ('192.0.2.1', '192.0.2.2', '192.0.2.3', '192.0.2.4'):
        for _ in range(5):
            client.get(URL, headers=WRONG, **other(address))
    counted = password._state(client.application).wrong
    assert list(counted) == [('password', '192.0.2.2'), ('password', '192.0.2.3'), ('password', '192.0.2.4')]
    assert client.get(URL, headers=RIGHT, **other('192.0.2.1')).status_code == 200


def test_the_count_behind_a_proxy_is_of_the_client_it_names(monkeypatch, tmp_path, clock):
    monkeypatch.setenv('PROXY_COUNT', '1')
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['LABELBURG_PASSWORD'] = 'secret'
    for _ in range(5):
        client.get(URL, headers={**WRONG, 'X-Forwarded-For': '198.51.100.1'})
    assert client.get(URL, headers={**RIGHT, 'X-Forwarded-For': '198.51.100.1'}).status_code == 429
    assert client.get(URL, headers={**RIGHT, 'X-Forwarded-For': '198.51.100.2'}).status_code == 200


def test_programs_send_it_as_bearer_token_or_by_basic(client):
    for headers in ({'Authorization': 'Bearer secret'}, {'Authorization': 'bearer  secret '}, basic('labelburg', 'secret'),
                    basic('', 'secret'), basic('any name', 'secret')):
        response = client.get('/labeldesigner/api/repository/list', headers=headers)
        assert response.status_code == 200 and 'Set-Cookie' not in response.headers, headers
    # Pages too, e.g. curl
    assert client.get('/labeldesigner/', headers={'Authorization': 'Bearer secret', **PAGE}).status_code == 200


@pytest.mark.parametrize('word', ['pässwort', 'a=b', 'with:colon', 'ends with ='])
def test_any_password(client, word):
    client.application.config['LABELBURG_PASSWORD'] = word
    url = '/labeldesigner/api/repository/list'
    # A server hands over a header as its bytes decoded as Latin-1
    assert client.get(url, headers={'Authorization': 'Bearer ' + word.encode().decode('latin-1')}).status_code == 200
    assert client.get(url, headers=basic('user', word)).status_code == 200
    signed_in(client, word)
    assert client.get(url).status_code == 200


@pytest.mark.parametrize('target', ['//evil.example/', 'https://evil.example/', '/\\evil.example/', '\\\\evil.example/',
                                    '/\t/evil.example/', '/\n/evil.example', 'javascript:alert(1)', 'labeldesigner/', ''])
def test_only_a_path_of_this_server_is_returned_to(client, target):
    assert password.local_target(target) is None
    assert 'value=""' in client.get('/signin', query_string={'next': target}).get_data(as_text=True)
    assert signed_in(client, target=target).headers['Location'] == '/labeldesigner/'
    assert client.get('/signin', query_string={'next': target}).headers['Location'] == '/labeldesigner/'


def test_a_new_password_signs_everyone_out(client):
    signed_in(client)
    client.application.config['LABELBURG_PASSWORD'] = 'another'
    response = client.get('/labeldesigner/api/repository/list')
    assert response.status_code == 401
    assert client.get('/labeldesigner/', headers=PAGE).status_code == 303
    # No wait, the cookie is no wrong password
    signed_in(client, 'another')
    assert client.get('/labeldesigner/api/repository/list').status_code == 200


def test_signing_out(client):
    signed_in(client)
    response = client.post('/signout')
    assert response.status_code == 303 and response.headers['Location'] == '/signin'
    assert re.match(r'labelburg_[0-9a-f]{8}=; Expires=Thu, 01 Jan 1970', cookie_of(response))
    assert client.get('/labeldesigner/api/repository/list').status_code == 401


# Another website the host check lets through, e.g. of another device at home
@pytest.mark.parametrize('headers', [{'Origin': 'http://192.168.1.50:8080'}, {'Origin': 'null'}, {'Sec-Fetch-Site': 'cross-site'},
                                     {'Sec-Fetch-Site': 'same-site', 'Origin': 'http://localhost'}])
def test_another_website_cannot_sign_out(client, headers):
    signed_in(client)
    response = client.post('/signout', headers=headers)
    assert response.status_code == 403 and 'Set-Cookie' not in response.headers
    assert response.get_json() == {'success': False, 'message': 'Cross-origin request rejected'}
    assert client.get(URL).status_code == 200
    # From the label designer itself, or from a script
    for own in ({'Origin': 'http://localhost', 'Sec-Fetch-Site': 'same-origin'}, {'Origin': 'http://localhost'}, {}):
        assert client.post('/signout', headers=own).status_code == 303
        signed_in(client)


@pytest.mark.parametrize('headers, refused', [
    ({}, False), ({'Origin': 'http://localhost'}, False), ({'Sec-Fetch-Site': 'same-origin'}, False), ({'Sec-Fetch-Site': 'none'}, False),
    ({'Origin': 'http://192.168.1.50:8080', 'X-Requested-With': 'XMLHttpRequest'}, False),
    ({'Origin': 'http://192.168.1.50:8080'}, True), ({'Origin': 'null'}, True), ({'Sec-Fetch-Site': 'cross-site'}, True),
    ({'Sec-Fetch-Site': 'same-site'}, True),
    # Sec-Fetch-Site decides where a browser sends it, e.g. behind a proxy that
    # passes on another host, else Origin with or without a trailing dot
    ({'Sec-Fetch-Site': 'same-origin', 'Origin': 'http://192.168.1.50:8080'}, False),
    ({'Sec-Fetch-Site': 'cross-site', 'Origin': 'http://localhost'}, True), ({'Origin': 'http://localhost.'}, False),
    ({'Origin': 'http://LOCALHOST'}, False), ({'Origin': 'http://localhost:8013'}, True)])
def test_the_label_designer_and_the_sign_out_refuse_other_websites_alike(client, headers, refused):
    signed_in(client)
    for path, done in (('/labeldesigner/api/history/clear', 200), ('/signout', 303)):
        assert client.post(path, headers=headers).status_code == (403 if refused else done), path


@pytest.mark.parametrize('base_url, origin, refused', [
    # e.g. a proxy that passes on the port as well
    ('https://localhost:443', 'https://localhost', False), ('http://localhost:80', 'http://localhost', False),
    ('http://localhost', 'http://localhost:80', False), ('https://localhost', 'https://localhost:443', False),
    ('http://localhost', 'https://localhost:80', True), ('http://localhost:443', 'http://localhost', True),
    ('http://localhost:8013', 'http://localhost', True),
    # A proxy that ends https and passes on its port, without PROXY_COUNT
    ('http://localhost:443', 'https://localhost', False)])
def test_default_ports_are_left_out_where_hosts_are_compared(client, base_url, origin, refused):
    for path, done in (('/labeldesigner/api/history/clear', 200), ('/signout', 303)):
        response = client.post(path, headers={**RIGHT, 'Origin': origin}, base_url=base_url)
        assert response.status_code == (403 if refused else done), path


def test_a_host_with_a_trailing_dot_is_the_same_website(client):
    for path, done in (('/labeldesigner/api/history/clear', 200), ('/signout', 303)):
        response = client.post(path, headers={**RIGHT, 'Origin': 'http://localhost'}, base_url='http://localhost.')
        assert response.status_code == done, path


def test_a_request_from_another_website_is_logged_with_why(client, caplog):
    client.post('/labeldesigner/api/history/clear', headers={**RIGHT, 'Origin': 'http://192.168.1.50:8080', 'Sec-Fetch-Site': 'cross-site'})
    assert "Rejected cross-origin POST /labeldesigner/api/history/clear: Origin 'http://192.168.1.50:8080', Sec-Fetch-Site 'cross-site'" in caplog.text


def test_a_sign_in_is_refused_once_a_year_old_or_changed(client, monkeypatch):
    cookie = client.get_cookie(re.match(r'([^=]+)=', cookie_of(signed_in(client))).group(1))
    value = cookie.value
    client.set_cookie(cookie.key, 'x' + value)
    assert client.get('/labeldesigner/api/repository/list').status_code == 401
    client.set_cookie(cookie.key, value)
    assert client.get('/labeldesigner/api/repository/list').status_code == 200
    monkeypatch.setattr(password, 'MAX_AGE', -1)
    assert client.get('/labeldesigner/api/repository/list').status_code == 401


def test_the_key_is_kept_with_the_labels(tmp_path):
    folder = tmp_path / 'labels'
    config = type('Labels', (Config,), {'LABEL_REPOSITORY_DIR': str(folder), 'LABELBURG_PASSWORD': 'secret'})
    first = create_app(config).test_client()
    response = signed_in(first)
    path = folder / password.KEY_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and len(path.read_bytes()) == 64
    # A restart keeps the sign-in
    again = create_app(config).test_client()
    name, value = re.match(r'([^=]+)=([^;]+)', cookie_of(response)).groups()
    again.set_cookie(name, value)
    assert again.get('/labeldesigner/api/repository/list').status_code == 200
    assert path.read_bytes() == (folder / password.KEY_FILE).read_bytes()


def test_secret_key_is_taken_where_set(tmp_path):
    config = type('Key', (Config,), {'LABEL_REPOSITORY_DIR': str(tmp_path), 'LABELBURG_PASSWORD': 'secret', 'SECRET_KEY': 'set by hand'})
    client = create_app(config).test_client()
    signed_in(client)
    assert client.get('/labeldesigner/api/repository/list').status_code == 200
    assert not (tmp_path / password.KEY_FILE).exists()
    # Another key ends the sign-ins
    other = create_app(type('Other', (config,), {'SECRET_KEY': 'another'})).test_client()
    name = re.match(r'([^=]+)=', cookie_of(signed_in(client))).group(1)
    other.set_cookie(name, client.get_cookie(name).value)
    assert other.get('/labeldesigner/api/repository/list').status_code == 401


def _not_written(path):
    raise PermissionError(13, 'Permission denied', path)


@pytest.mark.parametrize('refused', ['folder', 'lock'])
def test_a_folder_that_cannot_be_written_keeps_the_key_in_memory(tmp_path, caplog, monkeypatch, refused):
    if refused == 'folder' and getattr(os, 'geteuid', lambda: -1)() == 0:
        pytest.skip('root writes into a folder that refuses others')
    folder = tmp_path / 'read-only'
    folder.mkdir()
    if refused == 'lock':
        monkeypatch.setattr(password, '_locked', _not_written)
    folder.chmod(0o500 if refused == 'folder' else 0o700)
    try:
        client = create_app(type('ReadOnly', (Config,), {'LABEL_REPOSITORY_DIR': str(folder), 'LABELBURG_PASSWORD': 'secret'})).test_client()
        signed_in(client)
        assert client.get('/labeldesigner/api/repository/list').status_code == 200
    finally:
        folder.chmod(0o700)
    assert 'sign-ins end with a restart' in caplog.text and 'secret' not in caplog.text.replace('.secret_key', '')
    assert os.listdir(folder) == []


@pytest.mark.parametrize('kept', [b'', b'\n', b'too short'])
def test_an_empty_or_short_key_is_made_anew_and_kept(tmp_path, caplog, kept):
    folder = tmp_path / 'labels'
    folder.mkdir()
    (folder / password.KEY_FILE).write_bytes(kept)
    config = type('Labels', (Config,), {'LABEL_REPOSITORY_DIR': str(folder), 'LABELBURG_PASSWORD': 'secret'})
    first = create_app(config).test_client()
    name, value = re.match(r'([^=]+)=([^;]+)', cookie_of(signed_in(first))).groups()
    assert 'holds no key, a new one is made' in caplog.text
    assert len((folder / password.KEY_FILE).read_bytes()) == 64 and sorted(os.listdir(folder)) == sorted([password.KEY_FILE, password.KEY_FILE + '.lock'])
    # Kept, not only in memory: a restart keeps the sign-in
    again = create_app(config).test_client()
    again.set_cookie(name, value)
    assert again.get('/labeldesigner/api/repository/list').status_code == 200


def _labels(folder) -> type:
    return type('Labels', (Config,), {'LABEL_REPOSITORY_DIR': str(folder), 'LABELBURG_PASSWORD': 'secret'})


KEPT = sorted([password.KEY_FILE, password.KEY_FILE + '.lock'])


def test_the_key_is_moved_into_place_once_written(tmp_path, monkeypatch):
    moved = []
    replace = os.replace

    def watched(source, target):
        with open(source, 'rb') as fh:
            moved.append((os.path.dirname(source) == os.path.dirname(target), target, fh.read()))
        replace(source, target)
    monkeypatch.setattr(password.os, 'replace', watched)
    folder = tmp_path / 'labels'
    signed_in(create_app(_labels(folder)).test_client())
    path = folder / password.KEY_FILE
    assert moved == [(True, str(path), path.read_bytes())] and sorted(os.listdir(folder)) == KEPT


def test_the_key_written_is_taken_also_where_its_file_goes_at_once(tmp_path, monkeypatch):
    replace = os.replace

    def gone(source, target):
        # e.g. removed by hand right after
        replace(source, target)
        os.remove(target)
    monkeypatch.setattr(password.os, 'replace', gone)
    app = create_app(_labels(tmp_path / 'labels'))
    client = app.test_client()
    signed_in(client)
    assert client.get(URL).status_code == 200 and len(password.secret_key(app)) == 64


def test_a_key_another_process_made_while_this_one_waited_is_taken(tmp_path, monkeypatch):
    folder = tmp_path / 'labels'
    flock = password.fcntl.flock

    def waited(fh, operation):
        # The other process held the lock and made its key
        (folder / password.KEY_FILE).write_bytes(b'k' * 64)
        flock(fh, operation)
    monkeypatch.setattr(password.fcntl, 'flock', waited)
    app = create_app(_labels(folder))
    signed_in(app.test_client())
    assert password.secret_key(app) == b'k' * 64 and sorted(os.listdir(folder)) == KEPT


@pytest.mark.parametrize('kept', [None, b'too short'])
def test_processes_making_the_key_at_once_keep_one(tmp_path, kept):
    folder = tmp_path / 'labels'
    folder.mkdir()
    if kept is not None:
        (folder / password.KEY_FILE).write_bytes(kept)
    # Each app as a process of its own, each opens the lock file itself
    apps = [create_app(_labels(folder)) for _ in range(8)]
    ready = threading.Barrier(len(apps))
    keys = []

    def make(app):
        ready.wait()
        keys.append(password.secret_key(app))
    makers = [threading.Thread(target=make, args=(app,)) for app in apps]
    for maker in makers:
        maker.start()
    for maker in makers:
        maker.join()
    assert len(set(keys)) == 1 and keys[0] == (folder / password.KEY_FILE).read_bytes()


@pytest.mark.parametrize('refused', ['folder', 'lock'])
def test_a_short_key_in_a_folder_that_cannot_be_written_is_no_error(tmp_path, caplog, monkeypatch, refused):
    if refused == 'folder' and getattr(os, 'geteuid', lambda: -1)() == 0:
        pytest.skip('root writes into a folder that refuses others')
    folder = tmp_path / 'read-only'
    folder.mkdir()
    (folder / password.KEY_FILE).write_bytes(b'too short')
    if refused == 'lock':
        monkeypatch.setattr(password, '_locked', _not_written)
    folder.chmod(0o500 if refused == 'folder' else 0o700)
    try:
        client = create_app(_labels(folder)).test_client()
        signed_in(client)
        assert client.get(URL).status_code == 200
    finally:
        folder.chmod(0o700)
    assert 'sign-ins end with a restart' in caplog.text
    assert os.listdir(folder) == [password.KEY_FILE]


def test_a_kept_key_in_a_folder_that_cannot_be_written_is_taken(tmp_path, caplog):
    folder = tmp_path / 'read-only'
    folder.mkdir()
    (folder / password.KEY_FILE).write_bytes(b'k' * 64)
    folder.chmod(0o500)
    try:
        app = create_app(_labels(folder))
        signed_in(app.test_client())
    finally:
        folder.chmod(0o700)
    assert password.secret_key(app) == b'k' * 64 and caplog.text == ''


def test_a_password_of_bytes_that_are_no_utf_8(client):
    # As os.environ holds them
    client.application.config['LABELBURG_PASSWORD'] = b'caf\xe9'.decode('utf-8', 'surrogateescape')
    url = '/labeldesigner/api/repository/list'
    assert client.get(url, headers={'Authorization': 'Bearer ' + b'caf\xe9'.decode('latin-1')}).status_code == 200
    assert client.get(url, headers={'Authorization': 'Bearer cafe'}).status_code == 401


def test_the_sign_in_page_and_the_error_page_share_their_frame(client):
    signin = client.get('/signin').get_data(as_text=True)
    signed_in(client)
    error = client.get('/labeldesigner/nothing-here').get_data(as_text=True)
    assert '<title>Sign in | Label Designer</title>' in signin and '<title>Not found | Label Designer</title>' in error
    assert signin[:signin.index('<main')].replace('Sign in', '') == error[:error.index('<main')].replace('Not found', '')


def test_the_key_and_the_labels_share_their_folder(tmp_path):
    from app import labels_folder
    from app.labeldesigner import routes
    app = create_app(type('Labels', (Config,), {'LABEL_REPOSITORY_DIR': str(tmp_path)}))
    with app.app_context():
        assert labels_folder(app) == routes._repo_dir_name() == str(tmp_path)
    app.config['LABEL_REPOSITORY_DIR'] = None
    with app.app_context():
        assert labels_folder(app) == routes._repo_dir_name() == os.path.join(app.root_path, 'labels')


def test_what_the_check_needs_is_worked_out_once_per_password(client, monkeypatch):
    made = []

    class Counted(password._Worked):
        def __init__(self, key, word):
            made.append(word)
            super().__init__(key, word)
    monkeypatch.setattr(password, '_Worked', Counted)
    signed_in(client)
    for _ in range(3):
        assert client.get('/labeldesigner/api/repository/list').status_code == 200
    assert made == ['secret']
    client.application.config['LABELBURG_PASSWORD'] = 'another'
    signed_in(client, 'another')
    assert client.get('/labeldesigner/api/repository/list').status_code == 200
    assert made == ['secret', 'another']
    # One state for the app
    assert password._state(client.application) is password._state(client.application)
