"""Print a list: one label for each line, its cells filling the blanks of
the label in order, or its text, a count at its end printing it that many
times; printed, previewed, on sheets of labels and printed again."""
import io
import json
import os

import pytest
from PIL import Image

from app.labeldesigner import label, print_list, print_queue, print_store, printer, sheets
from app.labeldesigner.label import SimpleLabel
from app.labeldesigner.label_names import SIZES
from tests.helpers import EXAMPLE_FORMDATA, _upload, make_client, outcome, printing

API = '/labeldesigner/api'
OFFICE = {'printer': 'simulation', 'model': 'Other/Office'}


def lines(*texts):
    return json.dumps([{'font': 'DejaVu Sans,Book', 'text': text, 'size': '40'} for text in texts])


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    yield make_client(tmp_path, empty_repo=True)
    print_store.close()


@pytest.fixture
def drawn(monkeypatch):
    """The lines and the code of each label drawn, and whether the queue
    printed it rather than a preview or the check of a job drew it."""
    labels = []
    original = SimpleLabel.process_templates

    def keep(self):
        original(self)
        labels.append((printing(), [line['text'] for line in self.text] + ([self.code_text] if self.code_text else [])))
    monkeypatch.setattr(SimpleLabel, 'process_templates', keep)
    return labels


def printed(drawn) -> list:
    return [texts for queued, texts in drawn if queued]


def print_the_list(client, listed, **values):
    """The answer to a print of the list, printed."""
    response = client.post(f'{API}/print', data={**EXAMPLE_FORMDATA, 'printer': 'simulation', 'text': lines('{{blank:Name}}'),
                                                 'list': listed, **values})
    assert response.status_code == 200, response.get_json()
    assert outcome(client, response) == ('printed', '')
    return response.get_json()


def refused(client, path='print', **values) -> str:
    response = client.post(f'{API}/{path}', data={**EXAMPLE_FORMDATA, 'printer': 'simulation', 'text': lines('{{blank:Name}}'), **values})
    assert response.status_code == 400
    return response.get_json()['message']


@pytest.mark.parametrize('text, parsed', [
    ('Basil', [(['Basil'], 1)]),
    ('Basil x 20', [(['Basil'], 20)]),
    ('Basil x20\nThyme X 3', [(['Basil'], 20), (['Thyme'], 3)]),
    ('Sweet basil x 2', [(['Sweet basil'], 2)]),
    # Only a count at the end, after a space and a word without digits
    ('Box 2x3', [(['Box 2x3'], 1)]),
    ('x 3', [(['x 3'], 1)]),
    ('Basil x 03', [(['Basil'], 3)]),
    # Sizes, not counts of labels: part of the line
    ('Box 2 x 3', [(['Box 2 x 3'], 1)]),
    ('M3 x 10', [(['M3 x 10'], 1)]),
    ('2 x 4', [(['2 x 4'], 1)]),
    ('Photo 10 x 15', [(['Photo 10 x 15'], 1)]),
    ('Screw\tM3 x 10', [(['Screw', 'M3 x 10'], 1)]),
    # A count only in its cell after a word, not a cell of a count alone
    ('M3\tx 10', [(['M3', 'x 10'], 1)]),
    ('Car\tX5', [(['Car', 'X5'], 1)]),
    ('Car\t\tX5', [(['Car', '', 'X5'], 1)]),
    ('x20', [(['x20'], 1)]),
    ('Basil x 0', [(['Basil x 0'], 1)]),
    ('Basil x -2', [(['Basil x -2'], 1)]),
    ('Basil x 2.5', [(['Basil x 2.5'], 1)]),
    # Empty lines are left out, cells are split at tabs and trimmed
    ('\nBasil \r\n  \n\t\n Thyme\r\n', [(['Basil'], 1), (['Thyme'], 1)]),
    ('Basil\tOcimum basilicum x 2', [(['Basil', 'Ocimum basilicum'], 2)]),
    ('Basil\tx 2', [(['Basil', 'x 2'], 1)]),
    # Empty cells at the end are none, an empty one between stays
    ('\tOcimum\t\t', [(['', 'Ocimum'], 1)]),
    ('Basil\t\tMay x 2', [(['Basil', '', 'May'], 2)]),
    # Cells as a spreadsheet quotes them
    ('"5"" pot"\tlarge x 2\n"Line 1\nLine 2"\tsmall', [(['5" pot', 'large'], 2), (['Line 1\nLine 2', 'small'], 1)]),
    ('""\t""\nBasil', [(['Basil'], 1)]),
    # One column of a spreadsheet, without tabs
    ('"5"" pot"\n"Line 1\nLine 2"\nBasil x 2', [(['5" pot'], 1), (['Line 1\nLine 2'], 1), (['Basil'], 2)]),
    # Typed, or not as a spreadsheet quotes them, the quotes stay
    ('12" ruler\nTape', [(['12" ruler'], 1), (['Tape'], 1)]),
    ('"Best" tomatoes x 2', [(['"Best" tomatoes'], 2)]),
    ('"Best" tomatoes\tred', [(['"Best" tomatoes', 'red'], 1)]),
    ('"Basil\tsweet\nThyme', [(['"Basil', 'sweet'], 1), (['Thyme'], 1)]),
    ('Basil\t"sweet', [(['Basil', '"sweet'], 1)]),
    # The lines of a JSON body
    (['Basil x 2', 'Thyme\tThymus'], [(['Basil'], 2), (['Thyme', 'Thymus'], 1)]),
    ([], []),
    ('', []),
])
def test_lines_and_their_counts(text, parsed):
    assert print_list.parse(text, 100) == parsed


def test_a_count_in_other_digits_counts_too():
    # Typed with an IME, e.g. full-width or Arabic-Indic digits
    assert print_list.parse('Basil x \uff13\nThyme x\u0663', 100) == [(['Basil'], 3), (['Thyme'], 3)]
    assert print_list.parse('a' + ' ' * 200_000 + 'x 2', 100) == [(['a'], 2)]


@pytest.mark.parametrize('text', ['Basil x 101', 'Basil x 60\nThyme x 41', '\n'.join(['Basil'] * 101), 'Basil x 99999999999999999999'])
def test_more_labels_than_a_job_takes_are_refused(text):
    with pytest.raises(ValueError) as refusal:
        print_list.parse(text, 100)
    assert str(refusal.value) == 'A list prints at most 100 labels. Split it.'


@pytest.mark.parametrize('value', [None, 7, 2.5, True, {'Name': 'Basil'}, ['Basil', 7], ['Basil', None]])
def test_a_list_of_no_text_is_refused(value):
    with pytest.raises(print_list.Refused) as refusal:
        print_list.parse(value, 100)
    assert str(refusal.value) == 'list must be a text or a list of texts'


def test_as_many_labels_as_a_job_takes():
    assert print_list.parse('Basil x 60\nThyme x 40', 100) == [(['Basil'], 60), (['Thyme'], 40)]


def test_each_line_fills_the_blanks(client, drawn):
    answer = print_the_list(client, 'Basil x 2\n\nThyme\n', text=lines('Plant: {{blank:Name}}', 'Garden'))
    assert printed(drawn) == [['Plant: Basil', 'Garden'], ['Plant: Basil', 'Garden'], ['Plant: Thyme', 'Garden']]
    # Named by its first label, counted with all
    assert (answer['labels'], answer['title']) == (3, 'Plant: Basil')


def test_cells_fill_the_blanks_in_order(client, drawn):
    text = lines('{{blank:Name}} {{blank:Latin}}', 'Sown {{blank:Sown}}')
    print_the_list(client, 'Basil\tOcimum\tMay\tleft out\nThyme\tThymus\nMint', text=text,
               blanks=json.dumps({'Sown': 'April', 'Latin': '?'}))
    # Blanks beyond the cells keep the values given, cells beyond the blanks are left out
    assert printed(drawn) == [['Basil Ocimum', 'Sown May'], ['Thyme Thymus', 'Sown April'], ['Mint ?', 'Sown April']]


def test_an_empty_cell_is_not_given(client, drawn):
    text = lines('[{{blank:Name}}] {{blank:Latin}} {{blank:Pot}}')
    fields = json.dumps({'Pot': {'type': 'choice', 'choices': ['small', 'large'], 'default': 'large'}})
    # The value filled in, else the default, also of a choice from a spreadsheet's empty cells
    print_the_list(client, '\tOcimum\t\nThyme\t\tsmall\t', text=text, fields=fields, blanks=json.dumps({'Name': 'Basil'}))
    assert printed(drawn) == [['[Basil] Ocimum large'], ['[Thyme]  small']]


def test_an_empty_cell_leaves_a_line_of_text(client, drawn):
    print_the_list(client, '\tOcimum', text=lines('Plant', 'Latin'))
    assert printed(drawn) == [['Plant', 'Ocimum']]


def test_a_cell_with_a_line_break_is_one_label(client, drawn):
    print_the_list(client, '"Basil\nsweet"\tnorth bed x 2', text=lines('{{blank:Name}}', '{{blank:Bed}}'))
    assert printed(drawn) == [['Basil', 'sweet', 'north bed']] * 2


def test_a_label_without_blanks_takes_the_line_as_its_text(client, drawn):
    print_the_list(client, 'Basil\nMint x 2', text=lines('Plant', 'Garden 2026'))
    assert printed(drawn) == [['Basil', 'Garden 2026'], ['Mint', 'Garden 2026'], ['Mint', 'Garden 2026']]


def test_a_cell_is_inserted_as_it_is(client, drawn):
    # Its templates are none, also where the label has no blanks
    answer = print_the_list(client, '{{counter}} of {{total}}\nASN {{asn}}', text=lines('Plant', 'Box {{counter}}'))
    assert printed(drawn) == [['{{counter}} of {{total}}', 'Box 1'], ['ASN {{asn}}', 'Box 2']]
    assert answer['title'] == '{{counter}} of {{total}}'


def test_cells_fill_the_lines_of_a_label_without_blanks(client, drawn):
    print_the_list(client, 'Basil\tOcimum\nMint\tMentha\tSpearmint\tleft out', text=lines('Plant', 'Latin', 'Garden 2026'))
    assert printed(drawn) == [['Basil', 'Ocimum', 'Garden 2026'], ['Mint', 'Mentha', 'Spearmint']]


def test_each_line_keeps_the_settings_of_the_line_it_fills(client, monkeypatch):
    sizes = []
    original = SimpleLabel.process_templates

    def keep(self):
        original(self)
        if printing():
            sizes.append([(line['text'], line['size']) for line in self.text])
    monkeypatch.setattr(SimpleLabel, 'process_templates', keep)
    text = json.dumps([{'font': 'DejaVu Sans,Bold', 'text': 'Plant', 'size': '60'}, {'font': 'DejaVu Sans,Book', 'text': 'x', 'size': '30'}])
    print_the_list(client, 'Basil\tOcimum', text=text)
    assert sizes == [[('Basil', '60'), ('Ocimum', '30')]]


def test_a_code_that_takes_the_text_takes_the_line(client, monkeypatch):
    codes, made = [], label._barcode_image

    def keep(barcode_class, barcode_type, value, *args):
        if printing():
            codes.append(value)
        return made(barcode_class, barcode_type, value, *args)
    monkeypatch.setattr(label, '_barcode_image', keep)
    print_the_list(client, 'Basil\nThyme', text=lines('Plant'), print_type='qrcode_text', barcode_type='code128', code_text='')
    assert codes == ['Basil', 'Thyme']


def test_blanks_of_the_code_are_filled_after_those_of_the_text(client, drawn):
    print_the_list(client, 'Basil\tB-1\nThyme\tT-2', text=lines('{{blank:Name}}'), print_type='qrcode_text', code_text='SKU {{blank:SKU}}')
    assert printed(drawn) == [['Basil', 'SKU B-1'], ['Thyme', 'SKU T-2']]


def test_a_code_not_drawn_takes_none_of_the_cells(client, drawn):
    # A text label keeps the code of another layout, its blanks are not shown
    print_the_list(client, 'Basil', text=lines('Plant'), print_type='text', code_text='{{blank:SKU}}')
    assert printed(drawn) == [['Basil']]


def test_a_line_refused_refuses_the_whole_list(client, drawn):
    fields = json.dumps({'Pot': {'type': 'choice', 'choices': ['small', 'large']}})
    assert refused(client, text=lines('{{blank:Pot}}'), fields=fields, list='small x 2\nlarge\nhuge') == 'A value is none of the choices of its blank'
    assert refused(client, text=lines('Item'), print_type='qrcode_text', barcode_type='ean13', code_text='{{blank:EAN}}',
                   list='4006381333931\n4006381333932') == 'The check digit of EAN-13 must be 1'
    assert refused(client, text=lines('Item'), print_type='qrcode_text', barcode_type='code39', code_text='{{blank:Part}}',
                   list='AB-1\nab!c') == 'The barcode has characters its type does not allow'
    assert refused(client, text=lines('Item'), print_type='qrcode_text', barcode_type='MICROQR', code_text='{{blank:Code}}',
                   list='A1\n' + 'A' * 40) == 'The Micro QR code holds too much text'
    assert printed(drawn) == []


def test_a_line_too_large_refuses_the_whole_list(client, drawn):
    # Along the tape the label grows with its text, the long cell beyond what a label may be
    assert refused(client, orientation='rotated', list='Basil\n' + 'B' * 9000 + '\nThyme') == 'Label is too large'
    assert printed(drawn) == []


def test_a_line_too_small_for_the_frame_refuses_the_whole_list(client, drawn):
    # Along the tape the label is as long as its text, the frame keeps its distance from the ends
    assert refused(client, orientation='rotated', border_thickness='2', border_distance_x='300',
                   list='Basil basil basil basil basil\nB') == 'Invalid border rectangle'
    assert printed(drawn) == []


def test_each_line_is_checked_without_being_drawn(client, monkeypatch):
    drawn, checked = [], []
    generate, check = SimpleLabel.generate, SimpleLabel.check
    monkeypatch.setattr(SimpleLabel, 'generate', lambda self: drawn.append(printing()) or generate(self))
    monkeypatch.setattr(SimpleLabel, 'check', lambda self: checked.append(printing()) or check(self))
    print_the_list(client, 'A1\nB2 x 2\nC3', text=lines('{{blank:Code}}'), print_type='qrcode_text', code_text='')
    # The request draws the first label, the other lines are only checked, the queue draws them
    assert (drawn.count(False), checked) == (1, [False, False]) and drawn.count(True) >= 3


def test_a_label_without_text_or_blanks_takes_no_list(client):
    assert refused(client, text='[]', list='Basil') == print_list.NO_PLACE


def test_an_empty_list_prints_as_without_one(client, drawn):
    answer = print_the_list(client, ' \n\t\n', text=lines('Plant {{blank:Name}}'), blanks=json.dumps({'Name': 'Sage'}), print_count='2')
    assert answer['labels'] == 2 and printed(drawn) == [['Plant Sage'], ['Plant Sage']]


def test_copies_print_each_line_as_often(client, drawn):
    answer = print_the_list(client, 'Basil\nThyme x 2', print_count='2')
    assert answer['labels'] == 6
    assert printed(drawn) == [['Basil']] * 2 + [['Thyme']] * 4


def test_the_counter_counts_every_label_of_the_list(client, drawn):
    print_the_list(client, 'Basil x 2\nThyme', text=lines('{{blank:Name}} {{counter}} of {{total}}'))
    assert printed(drawn) == [['Basil 1 of 3'], ['Basil 2 of 3'], ['Thyme 3 of 3']]


@pytest.mark.parametrize('collate, names', [('1', ['Basil', 'Basil', 'Thyme', 'Thyme']), ('0', ['Basil', 'Thyme', 'Basil', 'Thyme'])])
def test_each_line_prints_every_file(client, drawn, collate, names):
    black = Image.new('L', (300, 200), 'black')
    files = [(io.BytesIO(_upload(black, name).stream.read()), name, 'image/png') for name in ('a.png', 'b.png')]
    answer = print_the_list(client, 'Basil\nThyme', print_type='image', image=files, collate=collate)
    assert answer['labels'] == 4 and printed(drawn) == [[name] for name in names]


@pytest.mark.parametrize('values', [{'list': '\n'.join(f'Plant {n}' for n in range(101))}, {'list': 'Basil x 60\nThyme', 'print_count': '2'}])
def test_a_list_of_more_labels_than_a_job_takes_is_refused(client, drawn, values):
    assert refused(client, **values) == 'A list prints at most 100 labels. Split it.'
    assert printed(drawn) == []


def test_the_limit_is_the_one_configured(client):
    client.application.config['PRINT_MAX_COUNT'] = 3
    told = 'A list prints at most 3 labels. Split it.'
    assert refused(client, list='Basil x 4') == told
    assert refused(client, path='preview', list='Basil\nThyme', print_count='2') == told


@pytest.mark.parametrize('values, told', [
    ({'list': 'Basil x 200'}, 'A list prints at most 100 labels. Split it.'),
    ({'list': 'Basil', 'text': '[]'}, 'Add text or a blank to the label to print a list'),
])
def test_a_refused_list_is_told_apart_from_the_label(client, values, told):
    response = client.post(f'{API}/preview', data={**EXAMPLE_FORMDATA, 'text': lines('{{blank:Name}}'), **values})
    assert response.status_code == 400 and response.get_json() == {'success': False, 'message': told, 'of': 'list'}
    label = client.post(f'{API}/preview', data={**EXAMPLE_FORMDATA, 'text': lines('{{blank:Name}}'), 'list': 'Basil', 'border_distance_x': '9999',
                                                'border_thickness': '1'})
    assert label.status_code == 400 and 'of' not in label.get_json()


def test_the_preview_shows_the_first_line(client, drawn):
    response = client.post(f'{API}/preview', data={**EXAMPLE_FORMDATA, 'text': lines('Plant {{blank:Name}}'), 'list': '\nBasil x 2\nThyme',
                                                   'print_count': '2'})
    assert response.status_code == 200
    assert [texts for _, texts in drawn] == [['Plant Basil']]


@pytest.mark.parametrize('listed, filled', [
    ('Basil\tOcimum\nThyme', ['Name']),
    ('Basil\tOcimum\nThyme\tThymus\tMay', ['Name', 'Latin']),
    ('\tOcimum\nThyme\tThymus', ['Latin']),
    ('Basil x 2', ['Name']),
])
def test_the_preview_tells_the_blanks_every_line_fills(client, listed, filled):
    text = lines('{{blank:Name}} {{blank:Latin}}', 'Sown {{blank:Sown}}')
    response = client.post(f'{API}/preview', data={**EXAMPLE_FORMDATA, 'text': text, 'list': listed})
    assert json.loads(response.headers['X-List-Filled']) == filled


def test_the_preview_tells_no_blanks_without_them_or_a_list(client):
    without_blanks = client.post(f'{API}/preview', data={**EXAMPLE_FORMDATA, 'text': lines('Plant'), 'list': 'Basil'})
    without_list = client.post(f'{API}/preview', data={**EXAMPLE_FORMDATA, 'text': lines('{{blank:Name}}')})
    assert 'X-List-Filled' not in without_blanks.headers and 'X-List-Filled' not in without_list.headers


def test_the_preview_counts_the_labels_of_the_list(client, drawn):
    client.post(f'{API}/preview', data={**EXAMPLE_FORMDATA, 'text': lines('{{blank:Name}} {{counter}}/{{total}}'), 'list': 'Basil x 3\nThyme'})
    assert [texts for _, texts in drawn] == [['Basil 1/4']]


@pytest.fixture
def office(client):
    for setting in ({'demo_model': 'Other/Office'}, {'label_size': 'sheet-l7160'}):
        assert client.post(f'{API}/settings', data={'printer': 'simulation', **setting}).status_code == 200
    return client


@pytest.fixture
def pages(monkeypatch):
    """The pages the demo printer got."""
    kept = []
    monkeypatch.setattr(printer._Simulator, '__call__', lambda self, image, name: kept.append(image))
    return kept


def inked(page: Image.Image) -> list[bool]:
    return [page.convert('L').crop((x + 10, y + 10, x + 740, y + 440)).getextrema()[0] < 128
            for x, y in sheets.spots(SIZES['sheet-l7160'], False)]


def test_a_list_fills_the_labels_of_a_sheet_in_order(office, drawn, pages):
    text = json.dumps([{'font': 'DejaVu Sans,Book', 'text': '{{blank:Name}}', 'size': '40', 'inverted': True}])
    response = office.post(f'{API}/print', data={'label_size': 'sheet-l7160', 'text': text, **OFFICE, 'sheet_start': 20, 'list': 'Basil\nThyme x 2'})
    assert outcome(office, response) == ('printed', '')
    assert printed(drawn) == [['Basil'], ['Thyme'], ['Thyme']]
    assert [inked(page) for page in pages] == [[False] * 19 + [True, True], [True] + [False] * 20]
    assert office.get(f'{API}/settings', query_string={'printer': 'simulation'}).get_json()['continue_at'] == {'sheet-l7160': 2}


def test_the_preview_of_a_sheet_tells_the_labels_of_the_list(office, drawn):
    data = {'label_size': 'sheet-l7160', 'text': lines('{{blank:Name}}'), **OFFICE, 'sheet_start': 20, 'list': 'Basil\nThyme x 2'}
    response = office.post(f'{API}/preview', data=data)
    state = json.loads(response.headers['X-Label-Sheet'])
    assert {key: state[key] for key in ('start', 'filled', 'sheets')} == {'start': 20, 'filled': 1, 'sheets': 2}
    # The whole sheet shows each label with its line
    drawn.clear()
    assert office.post(f'{API}/preview', data={**data, 'whole_sheet': 1}).status_code == 200
    assert [texts for _, texts in drawn] == [['Basil'], ['Thyme']]


@pytest.mark.parametrize('collate, names', [('1', ['Basil', 'Basil', 'Thyme', 'Thyme']), ('0', ['Basil', 'Thyme', 'Basil', 'Thyme'])])
def test_the_whole_sheet_shows_the_lines_as_they_print(office, drawn, collate, names):
    # Of several files as sets or grouped, as the print orders them
    data = {'label_size': 'sheet-l7160', 'text': lines('{{blank:Name}}'), **OFFICE, 'list': 'Basil\nThyme', 'labels_per_copy': 2,
            'collate': collate, 'whole_sheet': 1}
    assert office.post(f'{API}/preview', data=data).status_code == 200
    assert [texts for _, texts in drawn] == [[name] for name in names]


def test_the_history_tells_the_labels_and_prints_the_list_again(client, drawn):
    answer = print_the_list(client, 'Basil\nThyme x 2', text=lines('{{blank:Name}} {{counter}}/{{total}}'))
    entry = next(told for told in client.get(f'{API}/history').get_json()['entries'] if told['id'] == answer['job'])
    assert (entry['labels'], entry['copies']) == (3, 1)
    drawn.clear()
    again = client.post(f'{API}/history/{answer["job"]}/print', data={'printer': 'simulation'})
    assert outcome(client, again) == ('printed', '')
    assert printed(drawn) == [['Basil 1/3'], ['Thyme 2/3'], ['Thyme 3/3']]
    drawn.clear()
    twice = client.post(f'{API}/history/{answer["job"]}/print', data={'printer': 'simulation', 'print_count': '2'})
    assert outcome(client, twice) == ('printed', '') and twice.get_json()['labels'] == 6
    assert printed(drawn) == [[f'Basil {n}/6'] for n in (1, 2)] + [[f'Thyme {n}/6'] for n in (3, 4, 5, 6)]


@pytest.mark.parametrize('path, name', [('repository/print', 'Plant'), ('demos/print', None)])
def test_a_saved_or_demo_label_prints_a_list(client, drawn, path, name):
    if name:
        saved = client.post(f'{API}/repository/save', json={'name': name, 'label_size': '62', 'text': json.loads(lines('Plant {{blank:Name}}'))})
        assert saved.status_code == 200, saved.get_json()
    else:
        name = next(label['id'] for category in client.get(f'{API}/demos/list').get_json()['categories'] for label in category['labels']
                    if label['label_size_id'] == '62')
    key = 'name' if path.startswith('repository') else 'id'
    # In a JSON body also as its lines
    response = client.post(f'{API}/{path}', json={key: name, 'printer': 'simulation', 'list': ['Basil x 2', 'Thyme'], 'print_count': 1})
    assert outcome(client, response) == ('printed', ''), response.get_json()
    assert response.get_json()['labels'] == 3
    form = client.post(f'{API}/{path}', data={key: name, 'printer': 'simulation', 'list': 'Sage'})
    assert outcome(client, form) == ('printed', '') and form.get_json()['labels'] == 1
    refusal = client.post(f'{API}/{path}', data={key: name, 'printer': 'simulation', 'list': 'Sage x 200'})
    assert (refusal.status_code, refusal.get_json()['message']) == (400, 'A list prints at most 100 labels. Split it.')
    for value in (None, 7, ['Sage', 7]):
        refusal = client.post(f'{API}/{path}', json={key: name, 'printer': 'simulation', 'list': value})
        assert (refusal.status_code, refusal.get_json()['message']) == (400, 'list must be a text or a list of texts')


def test_a_saved_label_fills_its_blanks_from_the_list(client, drawn):
    saved = client.post(f'{API}/repository/save', json={'name': 'Plant', 'label_size': '62', 'text': json.loads(lines('Plant {{blank:Name}}'))})
    assert saved.status_code == 200
    response = client.post(f'{API}/repository/print', data={'name': 'Plant', 'printer': 'simulation', 'list': 'Basil\nThyme'})
    assert outcome(client, response) == ('printed', '')
    assert printed(drawn) == [['Plant Basil'], ['Plant Thyme']]


def test_a_list_job_left_in_the_queue_prints_its_lines_after_a_restart(tmp_path, monkeypatch, queued, drawn):
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    monkeypatch.setattr(print_queue, 'STOP_WAIT', 0.1)
    client = make_client(tmp_path, empty_repo=True)
    print_queue.stop()
    response = client.post(f'{API}/print', data={**EXAMPLE_FORMDATA, 'printer': 'simulation', 'text': lines('{{blank:Name}}'), 'list': 'Basil\nThyme'})
    job = response.get_json()['job']
    queue = os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], print_store.QUEUE)
    with open(os.path.join(queue, f'{job}.json')) as kept:
        assert json.load(kept)['list'] == {'lines': [[['Basil'], 1], [['Thyme'], 1]], 'rows': [0, 1]}
    print_queue.reset()
    print_store.close()
    make_client(tmp_path, empty_repo=True)
    assert print_queue.get(job).done.wait(10)
    assert printed(drawn) == [['Basil'], ['Thyme']]
    print_store.close()
