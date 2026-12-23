"""Labels of Fridge Assistant: it asks its label printer add-on for the
printers and the size of their labels in pixels, draws its label for it and
sends the picture to be printed."""

import io

import pytest
from PIL import Image

from app.labeldesigner import printer, routes
from tests.helpers import make_client, outcome, pixels

PRINTERS_URL = '/labeldesigner/api/fridge-assistant/printers'
PRINT_URL = '/labeldesigner/api/fridge-assistant/print'
NETWORK = 'tcp://192.0.2.10'
OTHER = 'tcp://192.0.2.11'


@pytest.fixture(autouse=True)
def found(monkeypatch):
    # The network printers these tests name are known, as if the search found them
    monkeypatch.setattr('app.labeldesigner.routes.found_devices', lambda: {NETWORK, OTHER})


def _state(model='QL-800', path=NETWORK, **status):
    return {'errors': [], 'path': path, 'model': model, 'media_width': None, 'media_length': 0, **status}


def _reports(monkeypatch, *states, selected=None):
    """The printers of the states, the label designer starts with selected,
    else the first one."""
    status = {**states[0], 'printers': list(states), 'selected': selected or states[0]['path']}
    monkeypatch.setattr(routes, 'get_ptr_status', lambda config, added=(): status)


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path, empty_repo=True)


@pytest.fixture
def labels_printed(monkeypatch):
    """The labels printed, with the label size of their job."""
    labels = []

    def add(self, label, high_res=False, fast=False):
        label.high_res = high_res
        labels.append((self.label_size, label))
    monkeypatch.setattr(printer.PrinterQueue, 'add_label_to_queue', add)
    monkeypatch.setattr(printer.PrinterQueue, 'process_queue', lambda self: '')
    return labels


def _png(size: tuple) -> io.BytesIO:
    image = io.BytesIO()
    Image.new('L', size, 'white').save(image, 'PNG')
    image.seek(0)
    return image


def _print(client, size, **form):
    return client.post(PRINT_URL, data={'file': (_png(size), 'label.png'), **form}, content_type='multipart/form-data')


def test_printers_as_fridge_assistant_reads_them(client):
    response = client.get(PRINTERS_URL)
    assert response.status_code == 200
    # The demo printer with 62 mm endless tape: as long as Fridge Assistant's
    # 54 x 101 mm label is in proportion
    assert response.get_json() == {'printers': [{'name': 'Demo printer', 'default': True, 'connected': True,
                                                 'native_px': [696, 1302], 'dpi': 300, 'label': '62'}]}


@pytest.mark.parametrize('state, size', [
    # A die-cut label as it is printed, across the tape first
    (_state(media_width=29, media_length=90), [306, 991]),
    (_state(media_width=62, media_length=0), [696, 1302]),
])
def test_printers_tell_the_label_in_the_printer(client, monkeypatch, state, size):
    _reports(monkeypatch, state)
    [told] = client.get(PRINTERS_URL).get_json()['printers']
    assert told['native_px'] == size and told['connected']


def test_printers_tell_the_one_the_label_designer_starts_with_first(client, monkeypatch):
    other = _state(path=OTHER, errors=['No answer'])
    _reports(monkeypatch, other, _state(media_width=29, media_length=90), selected=NETWORK)
    told = client.get(PRINTERS_URL).get_json()['printers']
    # Each is told connected: Fridge Assistant would pass over the default one
    # with an error, and the queue holds its label until it prints
    assert [(p['default'], p['connected'], p['native_px']) for p in told] == [(True, True, [306, 991]), (False, True, [696, 1302])]


def test_a_printer_that_cannot_print_here_is_left_out(client, monkeypatch):
    _reports(monkeypatch, _state(path='tcp://192.0.2.12'), _state(media_width=29, media_length=90))
    original = routes._printer_of

    def printer_of(state):
        if state['path'] == 'tcp://192.0.2.12':
            raise ValueError('Not a printer of this driver')
        return original(state)
    monkeypatch.setattr(routes, '_printer_of', printer_of)
    [told] = client.get(PRINTERS_URL).get_json()['printers']
    # The next one is the default, and prints without a name
    assert told['default'] and told['native_px'] == [306, 991]


def test_fridge_assistant_prints_its_picture(client, labels_printed, monkeypatch):
    _reports(monkeypatch, _state(media_width=29, media_length=90))
    response = _print(client, (306, 991), copies='2')
    assert response.status_code == 200
    answer = response.get_json()
    assert answer['ok'] is True and answer['labels'] == 2 and 'success' not in answer
    assert outcome(client, response) == ('printed', '')
    assert [label_size for label_size, _ in labels_printed] == ['29x90', '29x90']
    # Printed as drawn, dot for dot
    printed = io.BytesIO()
    labels_printed[0][1].generate().save(printed, 'PNG')
    assert pixels(printed.getvalue()) == pixels(_png((306, 991)).getvalue())


def test_fridge_assistant_prints_along_endless_tape(client, labels_printed):
    assert outcome(client, _print(client, (696, 1302))) == ('printed', '')
    [(label_size, label)] = labels_printed
    printed = io.BytesIO()
    label.generate().save(printed, 'PNG')
    assert label_size == '62' and Image.open(printed).size == (696, 1302)


def test_fridge_assistant_names_the_printer(client, labels_printed, monkeypatch):
    _reports(monkeypatch, _state(), _state(path=OTHER, media_width=29, media_length=90))
    names = [p['name'] for p in client.get(PRINTERS_URL).get_json()['printers']]
    # Two of the same model are told apart by their address
    assert names == [f'QL-800 ({NETWORK})', f'QL-800 ({OTHER})']
    assert outcome(client, _print(client, (306, 991), printer=names[1])) == ('printed', '')
    assert labels_printed[0][0] == '29x90'


@pytest.mark.parametrize('form, status, error', [
    ({}, 400, 'Send the label as a picture in the field file'),
    ({'file': (io.BytesIO(b'not a picture'), 'label.png')}, 400, 'Send the label as a picture in the field file'),
    ({'file': (_png((696, 1302)), 'label.png'), 'printer': 'zebra'}, 404, 'No printer of this name'),
    ({'file': (_png((696, 1302)), 'label.png'), 'copies': '0'}, 400, 'copies must be 1 to 100'),
    ({'file': (_png((696, 1302)), 'label.png'), 'copies': 'two'}, 400, 'copies must be 1 to 100'),
])
def test_fridge_assistant_is_told_why_it_is_refused(client, labels_printed, form, status, error):
    response = client.post(PRINT_URL, data=form, content_type='multipart/form-data')
    assert response.status_code == status
    assert response.get_json() == {'ok': False, 'error': error}
    assert labels_printed == []


def test_fridge_assistant_print_from_another_website_is_refused(client, labels_printed):
    response = client.post(PRINT_URL, data={'file': (_png((696, 1302)), 'label.png')}, content_type='multipart/form-data',
                           headers={'Origin': 'https://elsewhere.example'})
    assert response.status_code == 403
    assert labels_printed == []


def test_fridge_assistant_sends_the_password_in_the_address(client, labels_printed):
    # Its add-on address takes http://labelburg:<password>@<host>:8013/..., sent by HTTP Basic
    client.application.config['LABELBURG_PASSWORD'] = 'secret'
    wrong = client.get(PRINTERS_URL, headers={'Authorization': 'Basic bGFiZWxidXJnOndyb25n'})
    assert wrong.status_code == 401
    assert wrong.get_json() == {'ok': False, 'error': 'Wrong or missing password'}
    right = {'Authorization': 'Basic bGFiZWxidXJnOnNlY3JldA=='}
    assert client.get(PRINTERS_URL, headers=right).get_json()['printers'][0]['name'] == 'Demo printer'
    response = client.post(PRINT_URL, data={'file': (_png((696, 1302)), 'label.png')}, content_type='multipart/form-data', headers=right)
    assert response.get_json()['ok'] is True
