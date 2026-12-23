"""Saved labels printed by Kept: its label webhook posts the data of a thing
as JSON, which fills the blanks of the same name."""

import json

import pytest

from app.labeldesigner import kept
from tests.helpers import make_client, outcome
from tests.repository.helpers import SAVE_URL

URL = '/labeldesigner/api/kept/Kept'

KEPT_LABEL = {
    'name': 'Kept', 'label_size': '62', 'print_type': 'qrcode_text', 'code_text': '{{blank:label_url}}',
    'text': [{'font': 'DejaVu Sans,Book', 'size': '60', 'text': '{{blank:name}}'},
             {'font': 'DejaVu Sans,Book', 'size': '40', 'text': '{{blank:short_code}} {{blank:path}}'},
             {'font': 'DejaVu Sans,Book', 'size': '30', 'text': '{{blank:details.brand}}|{{blank:own_codes}}|{{blank:location.name}}'}],
}

# What Kept 1.14 sends for a thing (label webhook, "label.print")
KEPT_REQUEST = {
    'event': 'label.print', 'kind': 'thing', 'id': '0190f3a2-5b7c-7d10-9e21-3c4d5e6f7a8b', 'short_code': 'K7D2QX',
    'label_url': 'https://kept.example/l/K7D2QX', 'url': 'https://kept.example/t/K7D2QX', 'own_codes': ['G-03', 'T-1'],
    'name': 'Cordless drill', 'path': ['Home', 'Garage', 'Shelf 2'],
    'location': {'id': '0190f3a2-0000-7000-8000-000000000001', 'name': 'Home'}, 'quantity': 1, 'copies': 1,
    'params': {}, 'sent_at': '2026-12-23T07:30:00Z', 'test': False,
    'details': {'type': 'Power tool', 'brand': 'ExampleBrand', 'model': 'X200', 'serial': None, 'lifecycle': 'in_use',
                'condition': 'good', 'container': False, 'tags': ['tools'], 'purchase': None},
}


@pytest.fixture
def printed(tmp_path, monkeypatch):
    """A client with KEPT_LABEL saved, and the labels it prints, their
    templates filled in."""
    from app.labeldesigner import printer
    queued = []
    monkeypatch.setattr(printer.PrinterQueue, 'add_label_to_queue', lambda self, label, cut=True, high_res=False, fast=False: queued.append(label))
    monkeypatch.setattr(printer.PrinterQueue, 'process_queue', lambda self: '')
    client = make_client(tmp_path, empty_repo=True)
    assert client.post(SAVE_URL, json=KEPT_LABEL).status_code == 200

    def post(body, url=URL, **kwargs):
        queued.clear()
        response = client.post(url, json=body, **kwargs)
        assert outcome(client, response) == ('printed', '')
        for label in queued:
            label.process_templates()
        return response, [([line['text'] for line in label.text], label.code_text) for label in queued]
    post.client, post.queued = client, queued
    return post


def test_kept_fills_the_blanks(printed):
    _, [(lines, code)] = printed(KEPT_REQUEST)
    # Kept's name of the thing is a blank here, not the saved label
    assert lines == ['Cordless drill', 'K7D2QX Home / Garage / Shelf 2', 'ExampleBrand|G-03, T-1|Home']
    assert code == 'https://kept.example/l/K7D2QX'


def test_kept_prints_its_copies(printed):
    _, labels = printed(dict(KEPT_REQUEST, copies=3))
    assert len(labels) == 3


def test_a_kept_job_tells_where_it_comes_from(printed):
    response, _ = printed(KEPT_REQUEST)
    job = printed.client.get(f"/labeldesigner/api/queue/{response.get_json()['job']}").get_json()
    assert job['from'] == 'Kept'


def test_blanks_kept_sends_nothing_for_keep_their_defaults(printed):
    label = dict(KEPT_LABEL, text=[{'font': 'DejaVu Sans,Book', 'size': '40', 'text': '{{blank:details.serial}}|{{blank:details.container}}|{{blank:details}}'}],
                 fields={'details.serial': {'default': 'none'}})
    assert printed.client.post(SAVE_URL, json=label).status_code == 200
    _, [(lines, _)] = printed(KEPT_REQUEST)
    assert lines == ['none||']


def test_a_test_of_the_webhook_prints_nothing(printed):
    response = printed.client.post(URL, json=dict(KEPT_REQUEST, test=True))
    assert response.status_code == 200
    real, _ = printed(KEPT_REQUEST)
    assert response.get_json() == {'success': True, 'queued': False, 'labels': 1, 'title': real.get_json()['title']}


def test_an_unknown_saved_label_is_not_found(printed):
    for body in (KEPT_REQUEST, dict(KEPT_REQUEST, test=True)):
        assert printed.client.post('/labeldesigner/api/kept/Nothing', json=body).status_code == 404
    assert printed.queued == []


@pytest.mark.parametrize('request_kwargs', [
    {'data': {'name': 'Cordless drill'}},
    {'data': b'[1, 2]', 'content_type': 'application/json'},
    {'data': b'not json', 'content_type': 'application/json'},
])
def test_kept_sends_json(printed, request_kwargs):
    response = printed.client.post(URL, **request_kwargs)
    assert response.status_code == 400
    assert response.get_json() == {'success': False, 'message': kept.NOT_JSON}
    assert printed.queued == []


@pytest.mark.parametrize('copies', [0, -1, '2', True, 1.5, [2], {'n': 2}])
def test_copies_are_whole_numbers(printed, copies):
    response = printed.client.post(URL, json=dict(KEPT_REQUEST, copies=copies))
    assert response.status_code == 400
    assert response.get_json() == {'success': False, 'message': kept.COPIES_REFUSED}
    assert printed.queued == []


@pytest.mark.parametrize('copies, labels', [(None, 1), (2.0, 2)])
def test_copies_left_out_or_written_as_decimal(printed, copies, labels):
    _, printed_labels = printed(dict(KEPT_REQUEST, copies=copies))
    assert len(printed_labels) == labels


def test_copies_follow_the_most_labels_of_a_job(printed):
    printed.client.application.config['PRINT_MAX_COUNT'] = 2
    for body in (dict(KEPT_REQUEST, copies=3), dict(KEPT_REQUEST, copies=3, test=True)):
        response = printed.client.post(URL, json=body)
        assert response.status_code == 400
        assert response.get_json() == {'success': False, 'message': kept.TOO_MANY_COPIES}
    assert printed.queued == []


def test_copies_follow_the_label_the_saved_one_is_placed_on(printed, monkeypatch):
    from app.labeldesigner import routes
    # Saved for 62 mm tape, placed on the die-cut labels in the printer
    assert printed.client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'label_size': '29x90'}).status_code == 200
    asked, most = [], routes._max_count
    monkeypatch.setattr(routes, '_max_count', lambda label_size=None: asked.append(label_size) or most(label_size))
    printed(dict(KEPT_REQUEST, copies=2))
    assert asked[0] == '29x90'


def test_only_copies_count(printed):
    _, labels = printed(KEPT_REQUEST, url=f'{URL}?print_count=5')
    assert len(labels) == 1
    printed.client.application.config['PRINT_MAX_COUNT'] = 2
    response = printed.client.post(f'{URL}?print_count=1', json=dict(KEPT_REQUEST, copies=3, print_count=1))
    assert response.get_json() == {'success': False, 'message': kept.TOO_MANY_COPIES}


def test_numbers_are_printed_as_written_and_empty_lists_keep_defaults(printed):
    label = dict(KEPT_LABEL, text=[{'font': 'DejaVu Sans,Book', 'size': '40', 'text': '{{blank:quantity}}|{{blank:own_codes}}'}],
                 fields={'own_codes': {'default': 'none'}})
    assert printed.client.post(SAVE_URL, json=label).status_code == 200
    response = printed.client.post(URL, data=b'{"quantity": 2.50, "own_codes": [], "copies": 1}', content_type='application/json')
    assert outcome(printed.client, response) == ('printed', '')
    printed.queued[0].process_templates()
    assert [line['text'] for line in printed.queued[0].text] == ['2.50|none']


def test_a_test_of_the_webhook_is_refused_as_the_print_on_a_full_line(printed, monkeypatch):
    from app.labeldesigner import print_queue
    monkeypatch.setattr(print_queue, 'full', lambda device, size=0: 'The line of the printer is full')
    test = printed.client.post(URL, json=dict(KEPT_REQUEST, test=True))
    real = printed.client.post(URL, json=KEPT_REQUEST)
    assert test.status_code == real.status_code == 503
    assert test.get_json() == real.get_json()
    assert printed.queued == []


def test_a_test_of_the_webhook_takes_nothing(printed):
    label = dict(KEPT_LABEL, text=[{'font': 'DejaVu Sans,Book', 'size': '40', 'text': 'Box {{counter:1:continue}}'}])
    assert printed.client.post(SAVE_URL, json=label).status_code == 200
    for _ in range(2):
        assert printed.client.post(URL, json=dict(KEPT_REQUEST, test=True)).get_json()['queued'] is False
    assert [printed(KEPT_REQUEST)[1][0][0] for _ in range(2)] == [['Box 1'], ['Box 2']]


def test_a_test_of_the_webhook_takes_no_archive_serial_numbers(printed):
    import os
    from app.labeldesigner import paperless
    label = dict(KEPT_LABEL, text=[{'font': 'DejaVu Sans,Book', 'size': '40', 'text': 'ASN {{asn}}'}])
    assert printed.client.post(SAVE_URL, json=label).status_code == 200
    state = os.path.join(printed.client.application.config['LABEL_REPOSITORY_DIR'], paperless.STATE_FILE)
    for _ in range(2):
        assert printed.client.post(URL, json=dict(KEPT_REQUEST, test=True, copies=3)).get_json()['labels'] == 3
    assert not os.path.exists(state)
    printed(dict(KEPT_REQUEST, copies=3))
    assert paperless._read(state) == 4


def test_a_test_of_the_webhook_draws_every_label(printed):
    response = printed.client.post(URL, json=dict(KEPT_REQUEST, test=True, copies=5))
    assert response.get_json()['labels'] == 5
    assert len(printed.queued) == 5


def test_copies_of_more_digits_than_python_reads_are_refused(printed):
    body = json.dumps(dict(KEPT_REQUEST, copies=0)).replace('"copies": 0', '"copies": ' + '9' * 5000)
    response = printed.client.post(URL, data=body, content_type='application/json')
    assert response.get_json() == {'success': False, 'message': kept.COPIES_REFUSED}
    assert printed.queued == []


def test_an_unknown_label_is_not_found_before_copies_are_read(printed):
    assert printed.client.post('/labeldesigner/api/kept/Nothing', json=dict(KEPT_REQUEST, copies=0)).status_code == 404


def test_kept_sends_the_password_in_its_header(printed):
    printed.client.application.config['LABELBURG_PASSWORD'] = 'secret'
    assert printed.client.post(URL, json=KEPT_REQUEST).status_code == 401
    response = printed.client.post(URL, json=KEPT_REQUEST, headers={'Authorization': 'Bearer secret'})
    assert response.status_code == 200 and response.get_json()['queued']
    assert len(printed.queued) == 1


def test_a_printer_is_named_in_the_address(printed, monkeypatch):
    from app.labeldesigner import routes
    asked, resolved = [], routes._resolved_printer
    monkeypatch.setattr(routes, '_resolved_printer', lambda device, model, ask=False: asked.append(device) or resolved(device, model, ask))
    printed(KEPT_REQUEST, url=f'{URL}?printer=simulation')
    assert asked == ['simulation']
