"""Counters that go on from the last print of a saved label,
{{counter:<start>:<step>:continue}}: kept with the saved label, taken by a
job before it prints as {{asn}} is, by every way of printing a saved label."""
import json
import os

import pytest

from app.labeldesigner import counters, print_store, routes
from app.labeldesigner.label import check_counter
from app.labeldesigner.printer import PrinterQueue
from tests.helpers import make_client, outcome

API = '/labeldesigner/api'


def text(line: str) -> str:
    return json.dumps([{'font': 'DejaVu Sans,Book', 'text': line, 'size': '40'}])


BOX = {'label_size': '62', 'text': text('Box {{counter:001:1:continue}}')}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['PRINTER_PRINTER'] = 'simulation'
    yield client
    print_store.close()


@pytest.fixture
def printed(monkeypatch):
    """The first line of each label of each job sent to the printer."""
    jobs = []

    def process_queue(self):
        labels = [entry['label'] for entry in self._print_queue]
        for label in labels:
            label.generate()
        jobs.append([label.text[0]['text'] if label.text else '' for label in labels])
        self._print_queue.clear()
        return ''
    monkeypatch.setattr(PrinterQueue, 'process_queue', process_queue)
    return jobs


@pytest.fixture
def shown(monkeypatch):
    """The first line of each label a preview draws."""
    lines, create = [], routes.create_label_from_request

    def made(*args, **kwargs):
        label = create(*args, **kwargs)
        generate = label.generate

        def generated(*a, **k):
            image = generate(*a, **k)
            lines.append(label.text[0]['text'])
            return image
        label.generate = generated
        return label
    monkeypatch.setattr(routes, 'create_label_from_request', made)
    return lines


def save(client, name='Box', **values):
    response = client.post(f'{API}/repository/save', json={'name': name, **BOX, **values})
    assert response.status_code == 200, response.get_json()


def stored(client, name='Box.json') -> dict:
    with open(os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], name), encoding='utf-8') as fh:
        return json.load(fh)


def kept(client, name='Box.json') -> dict:
    """The next values kept for the saved label name, see counters.py."""
    return counters.read(client.application.config['LABEL_REPOSITORY_DIR']).get(name, {})


def print_saved(client, count=1, **values):
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation', 'print_count': count, **values})
    assert outcome(client, response) == ('printed', ''), response.get_json()
    return response.get_json()


def test_a_saved_label_goes_on_from_its_last_print(client, printed):
    save(client)
    print_saved(client, 3)
    print_saved(client, 2)
    assert printed == [['Box 001', 'Box 002', 'Box 003'], ['Box 004', 'Box 005']]
    assert kept(client) == {'001:1': '006'}


def test_a_counter_that_does_not_continue_starts_again(client, printed):
    save(client, text=text('Box {{counter:001:1}}'))
    print_saved(client, 2)
    print_saved(client, 1)
    assert printed == [['Box 001', 'Box 002'], ['Box 001']]
    assert kept(client) == {}


def test_each_continuing_counter_goes_on_by_its_step_and_letters(client, printed):
    save(client, text=text('{{counter:A:1:continue}}-{{counter:10:5:continue}}'))
    print_saved(client, 2)
    print_saved(client, 1)
    assert printed == [['A-10', 'B-15'], ['C-20']]


def test_a_list_takes_one_number_for_each_label(client, printed):
    save(client, text=text('{{blank:Room}} {{counter:1:1:continue}}'))
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation', 'list': 'Kitchen x 2\nCellar'})
    assert outcome(client, response) == ('printed', '')
    print_saved(client)
    assert printed == [['Kitchen 1', 'Kitchen 2', 'Cellar 3'], [' 4']]


def test_the_designer_prints_a_saved_label_with_its_counter(client, printed):
    save(client)
    print_saved(client, 2)
    # The editor prints its design, named by the saved label it shows
    for count in ('1', '2'):
        response = client.post(f'{API}/print', data={**BOX, 'printer': 'simulation', 'print_count': count, 'saved': 'Box'})
        assert outcome(client, response) == ('printed', '')
    assert printed[1:] == [['Box 003'], ['Box 004', 'Box 005']]
    # Not kept with the label printed
    assert all('saved' not in entry.get('data', {}) for entry in print_store.entries(10))


def test_an_unsaved_label_keeps_counting_from_its_start(client, printed):
    for _ in range(2):
        response = client.post(f'{API}/print', data={**BOX, 'printer': 'simulation', 'print_count': '2'})
        assert outcome(client, response) == ('printed', '')
    assert printed == [['Box 001', 'Box 002'], ['Box 001', 'Box 002']]


def test_previews_show_the_next_number_without_taking_it(client, printed, shown):
    save(client)
    print_saved(client, 2)
    shown.clear()
    assert client.get(f'{API}/repository/preview', query_string={'name': 'Box'}).status_code == 200
    assert client.post(f'{API}/preview', data={**BOX, 'saved': 'Box'}).status_code == 200
    assert client.post(f'{API}/preview', data=BOX).status_code == 200
    assert shown == ['Box 003', 'Box 003', 'Box 001']
    assert kept(client) == {'001:1': '003'}


def test_saving_the_label_again_keeps_where_it_goes_on(client, printed):
    save(client)
    print_saved(client, 2)
    # Also where the label designer sends back what it loaded
    save(client, counters={'001:1': '001'})
    print_saved(client)
    assert printed[-1] == ['Box 003']
    # Saved under another name it starts at its start
    save(client, name='Crate')
    response = client.post(f'{API}/repository/print', json={'name': 'Crate', 'printer': 'simulation'})
    assert outcome(client, response) == ('printed', '')
    assert printed[-1] == ['Box 001']


def test_the_next_number_is_set_by_hand(client, printed):
    save(client)
    response = client.post(f'{API}/repository/counter', json={'name': 'Box', 'counter': '001:1', 'next': '050'})
    assert response.get_json() == {'success': True, 'counters': {'001:1': '050'}}
    print_saved(client, 2)
    assert printed == [['Box 050', 'Box 051']]


@pytest.mark.parametrize('body, message', [
    ({'counter': '001:1', 'next': 'A'}, counters.NOT_LIKE_START),
    ({'counter': '001:1', 'next': ''}, 'A counter starts at a number or at letters, e.g., 001 or A'),
    ({'counter': 'x', 'next': '2'}, counters.NO_SUCH_COUNTER),
    ({'counter': '1:2:3', 'next': '2'}, counters.NO_SUCH_COUNTER),
    ({'counter': ':1', 'next': '2'}, counters.NO_SUCH_COUNTER),
    ({'counter': '001:', 'next': '2'}, counters.NO_SUCH_COUNTER),
    ({'counter': '\u00c4:1', 'next': '2'}, counters.NO_SUCH_COUNTER),
    ({'counter': 42, 'next': '2'}, counters.NO_SUCH_COUNTER),
    ({'counter': '001:0', 'next': '2'}, 'The step of a counter is a whole number from 1 to 1000000'),
    ({'counter': 'a:1', 'next': 'B'}, counters.NOT_LIKE_START),
])
def test_a_next_number_unlike_the_counter_is_refused(client, body, message):
    save(client)
    response = client.post(f'{API}/repository/counter', json={'name': 'Box', **body})
    assert (response.status_code, response.get_json()['message']) == (400, message)


def test_the_counter_of_a_label_not_saved_is_not_found(client):
    response = client.post(f'{API}/repository/counter', json={'name': 'Nothing', 'counter': '1:1', 'next': '2'})
    assert response.status_code == 404


def test_a_job_the_printer_failed_has_used_its_numbers(client, monkeypatch, printed):
    save(client)
    monkeypatch.setattr(PrinterQueue, 'process_queue', lambda self: 'The printer is out of labels')
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation', 'print_count': 2})
    assert outcome(client, response)[0] == 'failed'
    assert kept(client) == {'001:1': '003'}


def test_printed_again_with_the_same_numbers_or_the_next_ones(client, printed):
    save(client)
    job = print_saved(client, 2)['job']
    entry = client.get(f'{API}/history').get_json()['entries'][0]
    assert 'asn' in entry['again_asks']
    for as_before in ('1', '0'):
        response = client.post(f'{API}/history/{job}/print', data={'printer': 'simulation', 'as_before': as_before})
        assert outcome(client, response) == ('printed', ''), response.get_json()
    assert printed[1:] == [['Box 001', 'Box 002'], ['Box 003', 'Box 004']]
    assert kept(client) == {'001:1': '005'}


def test_a_scan_takes_the_next_number(client, printed):
    save(client, text=text('{{blank:Code}} {{counter:1:1:continue}}'))
    for code in ('A1', 'B2'):
        response = client.post(f'{API}/scan', data={'name': 'Box', 'code': code, 'printer': 'simulation'})
        assert outcome(client, response) == ('printed', ''), response.get_json()
    assert printed == [['A1 1'], ['B2 2']]


def test_homebox_shows_the_next_number_and_takes_it_as_it_prints(client, printed, shown, monkeypatch):
    save(client)
    state = {'errors': [], 'path': 'simulation', 'model': 'QL-800', 'media_width': 62, 'media_length': 0}
    monkeypatch.setattr(routes, 'get_ptr_status', lambda config, added=(): {**state, 'printers': [state], 'selected': 'simulation'})
    picture = client.get(f'{API}/homebox/Box')
    assert picture.status_code == 200 and shown == ['Box 001']
    response = client.post(f'{API}/homebox/Box', data=picture.data, content_type='image/png')
    assert outcome(client, response) == ('printed', ''), response.get_json()
    assert kept(client) == {'001:1': '002'}


def test_a_print_refused_before_it_prints_gives_its_numbers_back(client, printed):
    save(client, text=text('Box {{counter:001:1:continue}} ' + 'x' * 10001))
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation', 'print_count': 2})
    assert response.status_code == 400
    assert kept(client).get('001:1', '001') == '001'
    assert printed == []


def test_homebox_refused_before_it_prints_gives_its_number_back(client, monkeypatch, printed):
    save(client)
    state = {'errors': [], 'path': 'simulation', 'model': 'QL-800', 'media_width': 62, 'media_length': 0}
    monkeypatch.setattr(routes, 'get_ptr_status', lambda config, added=(): {**state, 'printers': [state], 'selected': 'simulation'})
    picture = client.get(f'{API}/homebox/Box').data

    def broken(self):
        raise ValueError('The printer cannot print it')
    monkeypatch.setattr(PrinterQueue, 'check', broken)
    assert client.post(f'{API}/homebox/Box', data=picture, content_type='image/png').status_code == 400
    assert kept(client).get('001:1', '001') == '001'


def test_numbers_given_back_only_where_no_other_job_went_on_from_them(client):
    save(client)
    with client.application.test_request_context():
        first = routes._Taken('Box', 2)
        assert first.take(BOX) == {'001:1': '001'}
        routes._Taken('Box', 2).take(BOX)
        first.give_back()
    assert kept(client) == {'001:1': '005'}
    with client.application.test_request_context():
        last = routes._Taken('Box', 1)
        last.take(BOX)
        last.give_back()
        # Once
        last.give_back()
    assert kept(client) == {'001:1': '005'}


def test_a_value_kept_that_is_none_of_its_numbers_is_refused_plainly(client, printed):
    save(client)
    with open(os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], counters.COUNTERS_FILE), 'w', encoding='utf-8') as fh:
        json.dump({'Box.json': {'001:1': 'abc'}}, fh)
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation'})
    assert (response.status_code, response.get_json()['message']) == (400, counters.KEPT_WRONG)
    assert printed == []


def test_a_counter_that_grew_too_long_to_go_on_from_is_refused_after_it(client, printed):
    save(client, text=text('{{counter:999999999998:1:continue}}'))
    print_saved(client, 2)
    assert printed == [['999999999998', '999999999999']]
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation'})
    assert (response.status_code, response.get_json()['message']) == (400, counters.TOO_LONG)
    assert kept(client) == {'999999999998:1': '1000000000000'}


def test_the_short_form_counts_by_one(client, printed):
    save(client, text=text('Box {{counter:A:continue}}'))
    print_saved(client, 2)
    print_saved(client)
    assert printed == [['Box A', 'Box B'], ['Box C']]
    assert kept(client) == {'A:1': 'D'}


def test_the_next_values_are_told_and_only_of_counters_the_label_uses(client, printed):
    save(client)
    print_saved(client, 2)
    assert client.get(f'{API}/repository/counter', query_string={'name': 'Box'}).get_json() == {'success': True, 'counters': {'001:1': '003'}}
    assert client.get(f'{API}/repository/counter', query_string={'name': 'Nothing'}).status_code == 404
    response = client.post(f'{API}/repository/counter', json={'name': 'Box', 'counter': '100:1', 'next': '200'})
    assert (response.status_code, response.get_json()['message']) == (400, counters.NOT_IN_LABEL)
    # Saved with another counter, the one it no longer uses goes
    save(client, text=text('Box {{counter:100:1:continue}}'))
    assert kept(client) == {}
    print_saved(client)
    assert kept(client) == {'100:1': '101'}


def test_a_print_leaves_the_saved_label_as_it_is(client, printed):
    save(client)
    path = os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], 'Box.json')
    before = (os.stat(path).st_mtime_ns, stored(client))
    print_saved(client, 2)
    assert client.post(f'{API}/repository/counter', json={'name': 'Box', 'counter': '001:1', 'next': '010'}).status_code == 200
    assert (os.stat(path).st_mtime_ns, stored(client)) == before and 'counters' not in before[1]


def test_a_counter_the_saved_label_does_not_have_starts_at_its_start(client, printed):
    save(client)
    changed = {**BOX, 'text': text('Box {{counter:100:1:continue}}'), 'printer': 'simulation', 'saved': 'Box'}
    for _ in range(2):
        assert outcome(client, client.post(f'{API}/print', data=changed)) == ('printed', '')
    assert printed == [['Box 100'], ['Box 100']]
    assert kept(client) == {}


@pytest.mark.parametrize('values', [{}, {'replace': False}])
def test_a_label_removed_goes_on_by_undo_a_new_one_under_its_name_starts_over(client, printed, values):
    save(client)
    print_saved(client, 2)
    assert client.post(f'{API}/repository/delete', json={'name': 'Box.json'}).status_code == 200
    # Undo of the label designer
    save(client, restore_counters=True)
    print_saved(client)
    assert printed[-1] == ['Box 003']
    assert client.post(f'{API}/repository/delete', json={'name': 'Box.json'}).status_code == 200
    # Another label under its name, also one replacing what is there
    save(client, **values)
    print_saved(client)
    assert printed[-1] == ['Box 001']
    assert 'restore_counters' not in stored(client)


def test_new_counters_is_read_as_replace_is(client, printed):
    save(client)
    print_saved(client, 2)
    response = client.post(f'{API}/repository/save?new_counters=1', json={'name': 'Box', **BOX})
    assert response.status_code == 200
    print_saved(client)
    assert printed[-1] == ['Box 001']
    response = client.post(f'{API}/repository/save', json={'name': 'Box', **BOX, 'new_counters': 'maybe'})
    assert (response.status_code, response.get_json()['message']) == (400, 'new_counters must be true or false')


def test_next_values_are_written_only_where_they_change(client, printed):
    save(client)
    path = os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], counters.COUNTERS_FILE)
    response = client.post(f'{API}/repository/counter', json={'name': 'Box', 'counter': '100:1', 'next': '200'})
    assert response.status_code == 400 and not os.path.exists(path)


def test_a_print_the_full_queue_refuses_gives_its_numbers_back(client, monkeypatch):
    save(client)

    def full(*args, **kwargs):
        raise routes.print_queue.Full('The queue is full')
    monkeypatch.setattr(routes.print_queue, 'add', full)
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation', 'print_count': 2})
    assert response.status_code == 503
    assert kept(client).get('001:1', '001') == '001'


def test_the_next_value_may_be_a_number_in_json(client):
    save(client, text=text('{{counter:0:1:continue}}'))
    response = client.post(f'{API}/repository/counter', json={'name': 'Box', 'counter': '0:1', 'next': 0})
    assert response.get_json() == {'success': True, 'counters': {'0:1': '0'}}


def test_a_step_written_with_a_leading_zero_is_the_same_counter(client, printed):
    save(client, text=text('{{counter:001:01:continue}}'))
    response = client.post(f'{API}/repository/counter', json={'name': 'Box', 'counter': '001:01', 'next': '020'})
    assert response.get_json() == {'success': True, 'counters': {'001:1': '020'}}
    print_saved(client)
    assert printed == [['020']]


def test_a_print_that_fails_as_it_is_queued_gives_its_numbers_back(client, monkeypatch):
    save(client)

    def broken(*args, **kwargs):
        raise RuntimeError('The queue broke')
    monkeypatch.setattr(routes.print_queue, 'add', broken)
    with pytest.raises(RuntimeError):
        client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation', 'print_count': 2})
    assert kept(client).get('001:1', '001') == '001'


def test_a_label_copied_by_hand_counts_by_its_own_file(client, printed):
    save(client)
    folder = client.application.config['LABEL_REPOSITORY_DIR']
    with open(os.path.join(folder, 'Box.json'), encoding='utf-8') as fh, open(os.path.join(folder, 'Copy.json'), 'w', encoding='utf-8') as out:
        out.write(fh.read())
    response = client.post(f'{API}/repository/print', json={'name': 'Copy', 'printer': 'simulation', 'print_count': 2})
    assert outcome(client, response) == ('printed', '')
    assert (kept(client), kept(client, 'Copy.json')) == ({}, {'001:1': '003'})


def test_a_code_the_label_does_not_draw_takes_no_numbers(client, printed):
    save(client, text=text('Box'), print_type='text', code_text='{{counter:001:1:continue}}')
    print_saved(client, 2)
    assert kept(client) == {}


def test_a_next_number_shorter_than_the_start_is_written_as_long(client, printed):
    save(client)
    response = client.post(f'{API}/repository/counter', json={'name': 'Box', 'counter': '001:1', 'next': '17'})
    assert response.get_json()['counters'] == {'001:1': '017'}
    print_saved(client)
    assert printed == [['Box 017']]


def test_continue_alone_goes_on_from_one(client, printed):
    save(client, text=text('Box {{counter:continue}}'))
    print_saved(client, 2)
    print_saved(client)
    assert printed == [['Box 1', 'Box 2'], ['Box 3']]
    assert kept(client) == {'1:1': '4'}


def test_a_label_saved_is_saved_also_where_its_counters_cannot_be_kept(client, printed, monkeypatch):
    save(client)
    print_saved(client)

    def broken(*args):
        raise OSError('Read-only file system')
    monkeypatch.setattr(routes, '_write_counters', broken)
    save(client, text=text('Box {{counter:100:1:continue}}'))
    assert 'counter:100' in stored(client)['text'][0]['text']


def test_a_start_of_digits_and_letters_is_refused_at_once(client, printed):
    from app.labeldesigner.label import counter_value
    with pytest.raises(ValueError):
        counter_value('1A', 1, 3)
    message = 'A counter starts at a number or at letters, e.g., 001 or A'
    response = client.post(f'{API}/repository/save', json={'name': 'Box', **BOX, 'text': text('{{counter:1A:1:continue}}')})
    assert (response.status_code, response.get_json()['message']) == (400, message)
    # Also one written by hand
    with open(os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], 'Box.json'), 'w', encoding='utf-8') as fh:
        json.dump({'name': 'Box.json', **BOX, 'text': json.loads(text('{{counter:1A:1:continue}}'))}, fh)
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation'})
    assert (response.status_code, response.get_json()['message']) == (400, message)
    assert printed == [] and kept(client) == {}


def test_next_values_that_cannot_be_read_are_never_written_over(client, printed):
    save(client)
    path = os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], counters.COUNTERS_FILE)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('{"Crate.json": {"1:1": "40"}, ')
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation'})
    assert (response.status_code, response.get_json()['message']) == (400, counters.UNREADABLE)
    assert client.post(f'{API}/preview', data={**BOX, 'saved': 'Box'}).status_code == 400
    # Saving and removing labels go on, the file stays as it is
    save(client)
    assert client.post(f'{API}/repository/delete', json={'name': 'Box.json'}).status_code == 200
    with open(path, encoding='utf-8') as fh:
        assert fh.read() == '{"Crate.json": {"1:1": "40"}, '
    assert printed == []


@pytest.mark.parametrize('lost', ['removed', 'without the counter'])
def test_the_next_numbers_of_a_counter_the_saved_label_lost_are_refused(client, printed, lost):
    save(client)
    job = print_saved(client, 2)['job']
    if lost == 'removed':
        assert client.post(f'{API}/repository/delete', json={'name': 'Box.json'}).status_code == 200
    else:
        save(client, text=text('Box'))
    response = client.post(f'{API}/history/{job}/print', data={'printer': 'simulation', 'as_before': '0'})
    assert (response.status_code, response.get_json()['message']) == (400, counters.GONE)
    # The same numbers still print
    response = client.post(f'{API}/history/{job}/print', data={'printer': 'simulation', 'as_before': '1'})
    assert outcome(client, response) == ('printed', '')
    assert printed[-1] == ['Box 001', 'Box 002']


def test_numbers_of_a_job_queued_are_kept_also_where_the_answer_fails(client, monkeypatch):
    save(client)

    def broken(self):
        raise RuntimeError('The answer broke')
    monkeypatch.setattr(routes.print_queue.Job, 'told', broken)
    with pytest.raises(RuntimeError):
        client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation', 'print_count': 2})
    assert kept(client) == {'001:1': '003'}


def test_a_label_saved_in_place_of_another_starts_its_counters_over(client, printed):
    save(client)
    print_saved(client, 2)
    # Saved again as it was opened: kept
    save(client)
    assert kept(client) == {'001:1': '003'}
    # Another label under its name
    save(client, new_counters=True)
    assert kept(client) == {} and 'new_counters' not in stored(client)
    print_saved(client)
    assert printed[-1] == ['Box 001']


def test_the_counter_route_says_where_the_next_values_cannot_be_read(client):
    save(client)
    with open(os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], counters.COUNTERS_FILE), 'w', encoding='utf-8') as fh:
        fh.write('[')
    response = client.get(f'{API}/repository/counter', query_string={'name': 'Box'})
    assert (response.status_code, response.get_json()['message']) == (400, counters.UNREADABLE)
    response = client.post(f'{API}/repository/counter', json={'name': 'Box', 'counter': '001:1', 'next': '005'})
    assert (response.status_code, response.get_json()['message']) == (400, counters.UNREADABLE)


def test_archive_serial_numbers_are_not_taken_for_a_print_its_counters_refuse(client, printed):
    save(client, text=text('ASN{{asn}} {{counter:001:1:continue}}'))
    with open(os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], counters.COUNTERS_FILE), 'w', encoding='utf-8') as fh:
        json.dump({'Box.json': {'001:1': 'abc'}}, fh)
    response = client.post(f'{API}/repository/print', json={'name': 'Box', 'printer': 'simulation'})
    assert (response.status_code, response.get_json()['message']) == (400, counters.KEPT_WRONG)
    assert not os.path.exists(os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], '.next_asn'))


def test_a_label_printed_before_shows_the_numbers_it_printed(client, printed, shown):
    save(client)
    print_saved(client, 2)
    job = print_saved(client)['job']
    entry = next(e for e in client.get(f'{API}/history').get_json()['entries'] if e['id'] == job)
    assert entry['counted'] == 'Box.json'
    label = client.get(f'{API}/history/{job}/label').get_json()
    assert label['printed_counters'] == {'001:1': '003'}
    shown.clear()
    response = client.post(f'{API}/preview', data={**BOX, 'saved': 'Box', 'counters': json.dumps(label['printed_counters'])})
    assert response.status_code == 200 and shown == ['Box 003']
    response = client.post(f'{API}/preview', data={**BOX, 'counters': json.dumps({'001:1': 'A'})})
    assert (response.status_code, response.get_json()['message']) == (400, counters.NOT_LIKE_START)


STEP = 'The step of a counter is a whole number from 1 to 1000000'


def test_a_step_is_digits_0_to_9_of_any_length():
    # Leading zeros do not count, thousands of digits are too large
    assert check_counter('001', '0' * 5000 + '2') == 2
    for step in ('9' * 5000, '\u00b2', '\u0663', '-1', '0', '000', ''):
        with pytest.raises(ValueError, match=f'^{STEP}'):
            check_counter('001', step)
    # A refusal names only the start of a long start or step
    for start, step in (('aB' * 2500, '1'), ('001', '9' * 5000)):
        with pytest.raises(ValueError) as refused:
            check_counter(start, step)
        assert len(str(refused.value)) < 100


@pytest.mark.parametrize('other', ['{{counter:1:0:continue}}', '{{counter:1:0}}'])
def test_a_label_with_a_counter_that_is_none_takes_no_numbers(client, printed, other):
    save(client)
    changed = {**BOX, 'text': text('Box {{counter:001:1:continue}} ' + other), 'printer': 'simulation', 'saved': 'Box'}
    response = client.post(f'{API}/print', data=changed)
    assert (response.status_code, response.get_json()['message']) == (400, STEP)
    assert kept(client) == {} and printed == []


def test_a_step_of_thousands_of_digits_is_refused_plainly(client):
    long = text('Box {{counter:001:' + '9' * 5000 + ':continue}}')
    response = client.post(f'{API}/repository/save', json={'name': 'Box', **BOX, 'text': long})
    assert (response.status_code, response.get_json()['message']) == (400, STEP)
    # Also of a counter that does not go on
    response = client.post(f'{API}/repository/save', json={'name': 'Box', **BOX, 'text': text('Box {{counter:1:0}}')})
    assert (response.status_code, response.get_json()['message']) == (400, STEP)
    response = client.post(f'{API}/preview', data={**BOX, 'text': long})
    assert (response.status_code, response.get_json()['message']) == (400, STEP)


def test_a_label_with_a_counter_that_is_none_tells_its_other_counters_and_is_removed(client, printed):
    # E.g., copied in by hand
    save(client)
    print_saved(client, 2)
    label = stored(client)
    label['text'] = json.loads(text('Box {{counter:001:1:continue}} {{counter:1:' + '9' * 5000 + ':continue}} {{counter:aB:continue}}'))
    with open(os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], 'Box.json'), 'w', encoding='utf-8') as fh:
        json.dump(label, fh)
    assert client.get(f'{API}/repository/counter', query_string={'name': 'Box'}).get_json() == {'success': True, 'counters': {'001:1': '003'}}
    assert client.post(f'{API}/repository/delete', json={'name': 'Box.json'}).status_code == 200


def test_a_step_of_other_digits_is_no_counter(client, printed):
    # As in the label designer
    response = client.post(f'{API}/print', data={**BOX, 'text': text('Box {{counter:1:\u0663}}'), 'printer': 'simulation'})
    assert outcome(client, response) == ('printed', '')
    assert printed == [['Box {{counter:1:\u0663}}']]
