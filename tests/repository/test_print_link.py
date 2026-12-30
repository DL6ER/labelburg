"""The print link of a saved label: a page of its own that shows the label
and prints it with one tap."""

import datetime
import json
import re

import pytest

from app.labeldesigner import routes
from tests.helpers import make_client
from tests.repository.helpers import BLANK_LABEL, SAVE_URL, TEXT

PAGE = '/labeldesigner/print/'


@pytest.fixture
def client(tmp_path):
    client = make_client(tmp_path, empty_repo=True)
    assert client.post(SAVE_URL, json=BLANK_LABEL).status_code == 200
    return client


def _field(page: str, name: str) -> str:
    """The input or select of the blank name on the page."""
    match = re.search(rf'<(input|select)[^>]*data-blank="{re.escape(name)}"[^>]*>', page)
    assert match, name
    return match.group(0)


def _attr(tag: str, key: str) -> str:
    return re.search(rf'\b{key}="([^"]*)"', tag).group(1)


def test_the_page_shows_the_label_and_never_prints(client, monkeypatch):
    printed = []
    monkeypatch.setattr(routes, '_print_stored_label', lambda *args, **kwargs: printed.append(args))
    # The page asks for the printer itself, opening it searches for none
    monkeypatch.setattr(routes, 'get_ptr_status', lambda *args, **kwargs: pytest.fail('searched for printers'))
    response = client.get(PAGE + 'Freezer.json')
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert '<h1>Freezer</h1>' in page
    assert 'id="linkPrint">Print</button>' in page
    assert 'data-name="Freezer.json"' in page and 'data-api="/labeldesigner/api"' in page
    assert printed == []
    # Opened again tomorrow from the cache of the browser, its dates would be of today
    assert response.headers['Cache-Control'] == 'no-store'


def test_named_as_the_label_designer_lists_it(client):
    label = {k: v for k, v in BLANK_LABEL.items() if k != 'title'}
    assert client.post(SAVE_URL, json=dict(label, name='Frozen_on-shelf')).status_code == 200
    assert '<h1>Frozen on shelf</h1>' in client.get(PAGE + 'Frozen_on-shelf.json').get_data(as_text=True)


def test_blanks_start_as_printing_without_them_fills_them_in(client):
    page = client.get(PAGE + 'Freezer.json').get_data(as_text=True)
    what, box, frozen = _field(page, 'What'), _field(page, 'Box'), _field(page, 'Frozen on')
    assert (_attr(what, 'type'), _attr(what, 'value'), _attr(what, 'data-start')) == ('text', '', '')
    # A number blank takes any text, e.g. 1,5, the phone offers its number keys
    assert (_attr(box, 'type'), _attr(box, 'inputmode'), _attr(box, 'value'), _attr(box, 'data-start')) == ('text', 'decimal', '1', '1')
    assert (_attr(frozen, 'type'), _attr(frozen, 'value')) == ('date', '2026-11-01')


def test_a_date_moved_from_today_and_choices(client):
    label = dict(BLANK_LABEL, name='Jar', text=[{**TEXT[0], 'text': '{{blank:Size}} {{blank:Best before}} {{blank:Made}}'}],
                 fields={'Size': {'type': 'choice', 'choices': ['S', 'M', 'L'], 'default': 'M'},
                         'Best before': {'type': 'date', 'default': '+5d'}, 'Made': {'type': 'date'}})
    assert client.post(SAVE_URL, json=label).status_code == 200
    page = client.get(PAGE + 'Jar.json', query_string={'Size': 'L', 'Made': '+1d'}).get_data(as_text=True)
    today = datetime.date.today()
    assert _attr(_field(page, 'Best before'), 'value') == (today + datetime.timedelta(days=5)).isoformat()
    made = _field(page, 'Made')
    assert (_attr(made, 'data-start'), _attr(made, 'value')) == (today.isoformat(), (today + datetime.timedelta(days=1)).isoformat())
    size = _field(page, 'Size')
    assert _attr(size, 'data-start') == 'M'
    assert '<option value="L" selected>L</option>' in page
    # A value that is none of the choices is left unchosen, Print refuses it
    page = client.get(PAGE + 'Jar.json', query_string={'Size': 'm'}).get_data(as_text=True)
    assert '<option value="m" selected disabled>Choose</option>' in page and '<option value="M">M</option>' in page


def test_choices_keep_their_spaces(client):
    label = dict(BLANK_LABEL, name='Spaced', text=[{**TEXT[0], 'text': '{{blank:Size}}'}],
                 fields={'Size': {'type': 'choice', 'choices': ['Big  box', 'A ']}})
    assert client.post(SAVE_URL, json=label).status_code == 200
    page = client.get(PAGE + 'Spaced.json').get_data(as_text=True)
    assert '<option value="Big  box" selected>' in page and '<option value="A ">' in page


def test_a_value_saved_that_printing_refuses_is_shown_as_saved(client, tmp_path):
    # Written by hand: none of the choices
    path = tmp_path / 'label_repo' / 'Hand.json'
    path.write_text(json.dumps(dict(BLANK_LABEL, name='Hand', text=[{**TEXT[0], 'text': '{{blank:Size}}'}],
                                    fields={'Size': {'type': 'choice', 'choices': ['S', 'M']}}, blanks={'Size': 'XL'})))
    page = client.get(PAGE + 'Hand.json').get_data(as_text=True)
    assert _attr(_field(page, 'Size'), 'data-start') == 'XL'
    # Unchosen, as printing refuses it; left so, it is not sent and printing refuses it
    assert '<option value="XL" selected disabled>Choose</option>' in page


def test_a_label_that_cannot_be_read_is_told_so(client, tmp_path):
    (tmp_path / 'label_repo' / 'Broken.json').write_text('[1, 2]')
    response = client.get(PAGE + 'Broken.json')
    assert response.status_code == 500
    assert 'Label cannot be opened' in response.get_data(as_text=True)


def test_a_label_saved_with_values_starts_with_them(client):
    assert client.post(SAVE_URL, json=dict(BLANK_LABEL, name='Kept', blanks={'What': 'Peas', 'Frozen on': ''})).status_code == 200
    page = client.get(PAGE + 'Kept.json').get_data(as_text=True)
    assert _attr(_field(page, 'What'), 'value') == 'Peas'
    # Left empty on purpose, it stays empty
    assert _attr(_field(page, 'Frozen on'), 'value') == ''


def test_found_by_its_title_and_text_is_escaped(client):
    label = dict(BLANK_LABEL, name='Odd', title='<b>Jam & Co</b>', text=[{**TEXT[0], 'text': '{{blank:<i>}}'}], fields={})
    assert client.post(SAVE_URL, json=label).status_code == 200
    page = client.get(PAGE + 'Odd.json').get_data(as_text=True)
    assert '<h1>&lt;b&gt;Jam &amp; Co&lt;/b&gt;</h1>' in page
    assert 'data-blank="&lt;i&gt;"' in page and '<i>' not in page


def test_an_unknown_label_is_not_found(client):
    response = client.get(PAGE + 'Gone.json')
    assert response.status_code == 404
    assert 'Label not found' in response.get_data(as_text=True)


def test_printing_from_the_page_takes_the_blanks_changed(client, monkeypatch):
    printed = []
    original = routes._print_stored_label

    def spy(data, *args, **kwargs):
        answer = original(data, *args, **kwargs)
        printed.append(data['blanks'])
        return answer
    monkeypatch.setattr(routes, '_print_stored_label', spy)
    # As the page sends it: a form with the name, the printer, the source and the blanks
    response = client.post('/labeldesigner/api/repository/print', headers={'Origin': 'http://localhost'},
                           data={'name': 'Freezer.json', 'printer': 'simulation', 'source': 'designer', 'blanks': '{"What": "Peas"}'})
    assert response.status_code == 200 and response.get_json()['success'] is True
    assert printed == [{'What': 'Peas'}]
    # Told as printed from the label designer, not by another program
    assert client.get(f"/labeldesigner/api/queue/{response.get_json()['job']}").get_json()['from'] == ''


def test_the_page_needs_the_password(tmp_path):
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['LABELBURG_PASSWORD'] = 'secret'
    response = client.get(PAGE + 'Freezer.json', headers={'Accept': 'text/html'})
    assert response.status_code == 303
    assert '/signin?next=' in response.headers['Location'] and 'print/Freezer.json' in response.headers['Location']


def test_a_value_with_line_breaks_keeps_them(client):
    label = dict(BLANK_LABEL, name='Address', text=[{**TEXT[0], 'text': '{{blank:Address}}'}], fields={}, blanks={'Address': 'Main St 1\r\n12345 Town'})
    assert client.post(SAVE_URL, json=label).status_code == 200
    page = client.get(PAGE + 'Address.json').get_data(as_text=True)
    assert re.search(r'<textarea[^>]*data-blank="Address" data-start="Main St 1\n12345 Town"[^>]*>\n\s*Main St 1\n12345 Town</textarea>', page)


def test_a_date_given_as_text_is_kept(client):
    page = client.get(PAGE + 'Freezer.json', query_string={'Frozen on': '24.12.2026'}).get_data(as_text=True)
    frozen = _field(page, 'Frozen on')
    assert (_attr(frozen, 'type'), _attr(frozen, 'value'), _attr(frozen, 'data-start')) == ('text', '24.12.2026', '2026-11-01')


def test_blanks_that_cannot_be_read_keep_the_settings_of_the_others(client, tmp_path):
    path = tmp_path / 'label_repo' / 'Odd_blanks.json'
    path.write_text(json.dumps(dict(BLANK_LABEL, name='Odd blanks', blanks={'What': [1]})))
    page = client.get(PAGE + 'Odd_blanks.json').get_data(as_text=True)
    assert _attr(_field(page, 'Frozen on'), 'type') == 'date'


def test_the_source_of_the_page_fills_no_blank(client, monkeypatch):
    label = dict(BLANK_LABEL, name='Shop', text=[{**TEXT[0], 'text': '{{blank:source}}'}], fields={'source': {'type': 'text', 'default': 'Shop'}})
    assert client.post(SAVE_URL, json=label).status_code == 200
    printed = []
    original = routes._print_stored_label

    def spy(data, *args, **kwargs):
        answer = original(data, *args, **kwargs)
        printed.append(data['blanks'])
        return answer
    monkeypatch.setattr(routes, '_print_stored_label', spy)
    response = client.post('/labeldesigner/api/repository/print', headers={'Origin': 'http://localhost'},
                           data={'name': 'Shop.json', 'printer': 'simulation', 'source': 'designer', 'blanks': '{}'})
    assert response.status_code == 200
    assert 'source' not in printed[0]
