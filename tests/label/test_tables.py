"""Tables: with table, lines with | between their cells are the rows of a
table, its columns as wide as their widest cell, with lines between the cells
and around them. Without it | is a character like any other."""

import io
import json

import pytest
from PIL import Image, ImageChops

from app.labeldesigner import label
from tests.helpers import make_client

PREVIEW = '/labeldesigner/api/preview'
MARGINS = {'margin_top': '12', 'margin_bottom': '12', 'margin_left': '20', 'margin_right': '20'}


@pytest.fixture
def client(tmp_path):
    yield make_client(tmp_path)


def line(text, size=40, **more):
    return dict({'font': 'DejaVu Sans,Book', 'text': text, 'size': str(size), 'align': 'center'}, **more)


def preview(client, lines, **settings):
    data = {'print_type': 'text', 'label_size': '62', 'orientation': 'standard', **MARGINS, 'text': json.dumps(lines)}
    data.update(settings)
    response = client.post(PREVIEW, data=data)
    assert response.status_code == 200, response.data
    return response


def image(response) -> Image.Image:
    return Image.open(io.BytesIO(response.data)).convert('RGB')


def parts(response) -> list:
    return json.loads(response.headers['X-Label-Parts'])


def ink(img: Image.Image, box=None) -> tuple:
    part = img.crop(box) if box else img
    found = ImageChops.invert(part.convert('L')).point(lambda v: 255 if v > 40 else 0).getbbox()
    if found and box:
        found = (found[0] + box[0], found[1] + box[1], found[2] + box[0], found[3] + box[1])
    return found


def runs(values: list) -> list:
    found = []
    for value in values:
        if found and value == found[-1][1] + 1:
            found[-1] = (found[-1][0], value)
        else:
            found.append((value, value))
    return found


def grid(img: Image.Image, color=(0, 0, 0)) -> tuple:
    """The lines of the table on img: the columns and the rows that are
    color from the top to the bottom and from the left to the right of the
    table, as runs."""
    x0, y0, x1, y1 = ink(img)
    columns = [x for x in range(x0, x1) if all(img.getpixel((x, y)) == color for y in range(y0, y1))]
    rows = [y for y in range(y0, y1) if all(img.getpixel((x, y)) == color for x in range(x0, x1))]
    return runs(columns), runs(rows)


TABLE = [line('Name | Price'), line('Apples | 1.20'), line('Pears | 0.99')]


@pytest.mark.parametrize('value', ['1', 'true'])
def test_table_is_a_flag(client, value):
    assert image(preview(client, TABLE, table=value)).tobytes() == image(preview(client, TABLE, table='1')).tobytes()
    response = client.post(PREVIEW, data={'print_type': 'text', 'label_size': '62', 'text': json.dumps(TABLE), 'table': 'many'})
    assert response.status_code == 400 and response.get_json()['message'] == 'table must be 0 or 1'


def test_saved_labels_keep_their_table_rules_and_boxes(tmp_path):
    client = make_client(tmp_path, empty_repo=True)
    lines = [line('Kitchen', rule=True, box=True)] + TABLE
    saved = client.post('/labeldesigner/api/repository/save', json={'name': 'Prices.json', 'label_size': '62', 'text': lines, 'table': '1', **MARGINS})
    assert saved.status_code == 200, saved.data
    loaded = client.get('/labeldesigner/api/repository/load', query_string={'name': 'Prices.json'}).get_json()
    assert loaded['table'] == '1' and json.loads(loaded['text'])[0]['rule'] is True and json.loads(loaded['text'])[0]['box'] is True
    stored = client.post('/labeldesigner/api/repository/preview', json={'name': 'Prices.json'})
    assert stored.status_code == 200
    assert image(stored).tobytes() == image(preview(client, lines, table='1')).tobytes()


def test_without_table_a_bar_is_a_character(client):
    plain = preview(client, TABLE)
    off = preview(client, TABLE, table='0')
    assert image(plain).tobytes() == image(off).tobytes()
    assert grid(image(plain)) == ([], [])


@pytest.mark.parametrize('orientation', ['standard', 'rotated'])
def test_lines_between_the_cells_and_around_them(client, orientation):
    response = preview(client, TABLE, table='1', orientation=orientation)
    img = image(response)
    columns, rows = grid(img)
    # Left, between the two columns and right, above, between and below the rows
    assert len(columns) == 3 and len(rows) == 4
    x0, y0, x1, y1 = ink(img)
    assert columns[0][0] == x0 and columns[-1][1] == x1 - 1 and rows[0][0] == y0 and rows[-1][1] == y1 - 1
    # Each row is a line of its own
    assert len(parts(response)) == 3
    for part, (top, _), (below, _) in zip(parts(response), rows, rows[1:]):
        assert part['box'][1] <= top + 1 and below <= part['box'][3]


def test_the_columns_are_as_wide_as_their_widest_cell(client):
    narrow = grid(image(preview(client, [line('A | B'), line('C | D')], table='1')))[0]
    wide = grid(image(preview(client, [line('A | B'), line('CCCCCC | D')], table='1')))[0]
    # The first column is wider, the second as wide as before
    assert wide[1][0] - wide[0][0] > narrow[1][0] - narrow[0][0] + 100
    assert wide[2][0] - wide[1][0] == narrow[2][0] - narrow[1][0]


def test_cells_are_aligned_as_their_row(client):
    lines = [line('Name | CCCCCC'), line('Apples | 1', align='left'), line('Pears | 2', align='right')]
    img = image(preview(client, lines, table='1'))
    columns, rows = grid(img)
    cell = columns[1][1] + 1, columns[2][0]

    def letters(row):
        found = ink(img, (cell[0], rows[row][1] + 1, cell[1], rows[row + 1][0]))
        return found[0] - cell[0], cell[1] - found[2]
    left, right = letters(1), letters(2)
    assert left[0] < left[1] and right[0] > right[1]


def test_bars_at_the_start_and_the_end_only_open_and_close_the_row(client):
    plain = preview(client, [line('a | bb'), line('1 | 2')], table='1')
    closed = preview(client, [line('| a | bb |'), line('|1|2|')], table='1')
    assert image(plain).tobytes() == image(closed).tobytes()


def test_rows_with_fewer_cells_get_empty_ones(client):
    img = image(preview(client, [line('a | b | c'), line('1 | 2')], table='1'))
    columns, rows = grid(img)
    assert len(columns) == 4 and len(rows) == 3


def test_lines_without_a_bar_end_the_table(client):
    response = preview(client, [line('Prices', 60), line('a | b'), line('1 | 2'), line('Total 3'), line('x | y')], table='1')
    img = image(response)
    boxes = [part['box'] for part in parts(response)]
    first = grid(img.crop((0, boxes[1][1], img.width, boxes[2][3])))
    second = grid(img.crop((0, boxes[4][1], img.width, boxes[4][3])))
    assert len(first[1]) == 3 and len(second[1]) == 2
    # The table keeps a distance to the lines before and after it
    assert ink(img, (0, 0, img.width, boxes[1][1]))[3] < ink(img, (0, boxes[1][1], img.width, boxes[1][3]))[1] - 5
    assert ink(img, (0, boxes[2][1], img.width, boxes[2][3]))[3] < ink(img, (0, boxes[3][1], img.width, boxes[3][3]))[1] - 5


@pytest.mark.parametrize('align', ['left', 'right'])
def test_the_table_is_placed_as_its_first_row(client, align):
    # Aligned with the other lines, as lines are
    response = preview(client, [line('A line wider than the table', align=align), line('Name | Price', align=align), line('Apples | 1.20')],
                       table='1')
    img = image(response)
    wide, table = (ink(img, (0, part['box'][1], img.width, part['box'][3])) for part in parts(response)[:2])
    if align == 'left':
        assert abs(table[0] - wide[0]) <= 3
    else:
        assert abs(table[2] - wide[2]) <= 3


def test_a_white_on_black_row_is_a_heading(client):
    response = preview(client, [line('Name | Price', inverted=True), line('Apples | 1.20')], table='1')
    img = image(response)
    x0, _, x1, _ = ink(img)
    # Filled up to the next row, its letters white
    heading = img.crop((x0, parts(response)[0]['box'][1], x1, parts(response)[1]['box'][1])).convert('L')
    shades = list(heading.get_flattened_data())
    assert sum(1 for v in shades if v < 128) > 0.7 * len(shades)
    assert any(v > 200 for v in shades)


def test_the_lines_grow_with_the_size(client):
    thickness = {}
    for size in (30, 60, 120):
        columns, _ = grid(image(preview(client, [line('a | b', size), line('c | d', size)], table='1', label_size='62x100')))
        thickness[size] = columns[0][1] - columns[0][0] + 1
    assert 1 <= thickness[30] < thickness[60] < thickness[120]


@pytest.mark.parametrize('label_size, color, rgb', [
    pytest.param('62red', 'red', (255, 0, 0), id='red'),
    pytest.param('vc25', '#0000ff', (0, 0, 255), id='color tape'),
])
def test_the_lines_have_the_color_of_their_row(client, label_size, color, rgb):
    img = image(preview(client, [line('a | b', 30, color=color), line('c | d', 30, color=color)], table='1', label_size=label_size))
    columns, rows = grid(img, rgb)
    assert len(columns) == 3 and len(rows) == 3


def test_rows_do_not_wrap_the_table_shrinks(client):
    wide = ' | '.join(['Something'] * 6)
    response = preview(client, [line(wide, 60), line(wide, 60)], table='1', text_wrap='1', text_fit='shrink')
    img = image(response)
    columns, rows = grid(img)
    assert len(columns) == 7 and len(rows) == 3
    assert not response.headers.get('X-Label-Warning')


def test_rule_box_and_to_do_box_are_not_for_rows(client):
    plain = preview(client, TABLE, table='1')
    more = preview(client, [dict(item, rule=True, box=True, checkbox=True) for item in TABLE], table='1')
    assert image(plain).tobytes() == image(more).tobytes()


def test_underlined_rows_underline_their_cells(client):
    plain = image(preview(client, TABLE, table='1'))
    underlined = image(preview(client, [dict(TABLE[0], underline=True)] + TABLE[1:], table='1'))
    assert plain.size == underlined.size
    changed = ImageChops.difference(plain, underlined).getbbox()
    assert changed and changed[3] < grid(plain)[1][1][0]


def test_an_empty_row_and_empty_cells(client):
    response = preview(client, [line('|'), line('a | | c')], table='1')
    columns, rows = grid(image(response))
    assert len(columns) == 4 and len(rows) == 3


@pytest.mark.skipif(not label.BIDI, reason='needs right-to-left layout')
def test_right_to_left_the_first_cell_is_on_the_right(client):
    img = image(preview(client, [line('שם | 1234567890'), line('א | 1')], table='1'))
    columns, rows = grid(img)
    first = ink(img, (columns[0][1] + 1, rows[0][1] + 1, columns[1][0], rows[1][0]))
    second = ink(img, (columns[1][1] + 1, rows[0][1] + 1, columns[2][0], rows[1][0]))
    # The numbers in the left column, which is wider
    assert columns[1][0] - columns[0][0] > columns[2][0] - columns[1][0]
    assert first[2] - first[0] > second[2] - second[0]


def test_a_table_stands_out_in_a_picture(client):
    picture = Image.new('RGB', (600, 400), (40, 40, 40))
    data = io.BytesIO()
    picture.save(data, 'PNG')

    def shown(table):
        response = client.post(PREVIEW, data={
            'print_type': 'image', 'label_size': '62', 'image_position': 'behind', 'image_mode': 'grayscale', **MARGINS, 'table': table,
            'text': json.dumps([line('a | b', outline=True), line('c | d', outline=True)]),
            'image': (io.BytesIO(data.getvalue()), 'dark.png')}, content_type='multipart/form-data')
        assert response.status_code == 200, response.data
        return image(response).convert('L')
    plain, table = shown('0'), shown('1')
    changed = ImageChops.difference(plain, table).point(lambda v: 255 if v > 100 else 0)
    assert ImageChops.multiply(changed, table.point(lambda v: 255 if v > 200 else 0)).getbbox()


def test_the_rows_are_told(client):
    assert client.post(PREVIEW, data={'text': json.dumps(TABLE)}).headers.get('X-Label-Table-Rows') is None
    response = preview(client, [line('Prices')] + TABLE + [line('Total')], table='1')
    assert response.headers['X-Label-Table-Rows'] == '1,2,3'


def test_a_bar_in_the_value_of_a_blank_is_a_character(client):
    blanks = json.dumps({'Product': 'Nuts | Bolts'})
    # The line is no row, nor does the value add a cell to one
    plain = preview(client, [line('{{blank:Product}}')], blanks=blanks)
    assert image(preview(client, [line('{{blank:Product}}')], table='1', blanks=blanks)).tobytes() == image(plain).tobytes()
    response = preview(client, [line('Item | {{blank:Product}}'), line('Screws | 3')], table='1', blanks=blanks)
    columns, rows = grid(image(response))
    assert len(columns) == 3 and len(rows) == 3
    assert response.headers['X-Label-Table-Rows'] == '0,1'


def test_a_code_of_the_text_keeps_its_bars(client):
    def code(table):
        response = preview(client, [line('a | b')], print_type='qrcode_text', code_text='', table=table)
        box = next(part['box'] for part in parts(response) if part['part'] == 'code')
        return image(response).crop(box).tobytes()
    assert code('1') == code('0')


def test_an_empty_last_line_leaves_the_table_as_it_was(client):
    plain = preview(client, TABLE, table='1')
    assert image(preview(client, TABLE + [line('')], table='1')).tobytes() == image(plain).tobytes()


def test_a_rule_kept_by_an_empty_row_changes_nothing(client):
    lines = [line('a | b'), line('|'), line('Below')]
    plain = preview(client, lines, table='1')
    assert image(preview(client, [lines[0], dict(lines[1], rule=True), lines[2]], table='1')).tobytes() == image(plain).tobytes()


def test_a_table_keeps_its_distance_with_less_line_spacing(client):
    response = preview(client, [line('Prices', 60, line_spacing='50'), line('a | b'), line('c | d')], table='1')
    title, row = (part['box'] for part in parts(response)[:2])
    assert title[3] + 5 < row[1]


def test_one_distance_between_a_rule_and_a_table(client):
    img = image(preview(client, [line('Prices', 60, rule=True), line('a | b'), line('c | d')], table='1'))
    x0, _, x1, _ = ink(img)
    rule = runs([y for y in range(img.height) if all(img.getpixel((x, y)) == (0, 0, 0) for x in range(20, img.width - 20))])[0]
    table = grid(img.crop((0, rule[1] + 1, img.width, img.height)))[1][0][0] + rule[1] + 1
    # The distance of the rule, round(60 * RULE_GAP), not that of the table on top
    assert table - rule[1] - 1 == round(60 * label.RULE_GAP)


def test_rows_in_capitals(client):
    upper = preview(client, [line('NAME | PRICE')], table='1')
    caps = preview(client, [line('Name | Price', caps=True)], table='1')
    assert image(caps).tobytes() == image(upper).tobytes()
