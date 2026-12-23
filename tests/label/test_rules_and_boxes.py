"""A line under a line and a box around it: as thick as an underline of the
line, in its color. The line spans the room of the text, the box holds the
text with room around it, also of the lines a long line wraps into."""

import io
import json

import pytest
from PIL import Image, ImageChops

from tests.helpers import make_client

PREVIEW = '/labeldesigner/api/preview'
MARGINS = {'margin_top': '12', 'margin_bottom': '12', 'margin_left': '20', 'margin_right': '20'}


@pytest.fixture
def client(tmp_path):
    yield make_client(tmp_path)


def line(text='HHHH', size=60, **more):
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
    """The box of what is not white, in box if given."""
    part = img.crop(box) if box else img
    found = ImageChops.invert(part.convert('L')).point(lambda v: 255 if v > 40 else 0).getbbox()
    if found and box:
        found = (found[0] + box[0], found[1] + box[1], found[2] + box[0], found[3] + box[1])
    return found


def bars(img: Image.Image, x0: int, x1: int, color=(0, 0, 0)) -> list:
    """The rows, from top to bottom, that are color all the way from x0 to x1."""
    return [y for y in range(img.height) if all(img.getpixel((x, y)) == color for x in range(x0, x1))]


def runs(values: list) -> list:
    """values in runs of whole numbers one after the other, as (first, last)."""
    found = []
    for value in values:
        if found and value == found[-1][1] + 1:
            found[-1] = (found[-1][0], value)
        else:
            found.append((value, value))
    return found


@pytest.mark.parametrize('key', ['rule', 'box'])
def test_lines_without_them_stay_as_they_were(client, key):
    lines = [line(), line('Second', 40)]
    plain = preview(client, lines)
    unset = preview(client, [dict(item, **{key: False}) for item in lines])
    assert image(plain).tobytes() == image(unset).tobytes()


@pytest.mark.parametrize('orientation', ['standard', 'rotated'])
def test_the_rule_spans_the_room_of_the_text_under_the_line(client, orientation):
    response = preview(client, [line('Kitchen', 70, rule=True), line('Spices', 40)], orientation=orientation)
    img = image(response)
    first, second = (part['box'] for part in parts(response))
    # Across the label between its margins, along the tape as wide as the
    # text, which the label grows to
    found = runs(bars(img, 20, img.width - 20))
    assert len(found) == 1
    top, bottom = found[0]
    assert all(img.getpixel((x, y)) == (255, 255, 255) for x in (19, img.width - 20) for y in range(top, bottom + 1))
    # At a distance from the letters above and below it
    assert ink(img, (0, 0, img.width, top))[3] < top - 5 and bottom + 5 < ink(img, (0, bottom + 1, img.width, img.height))[1]
    # The line holds it, the next one is below it
    assert first[1] <= top and bottom < first[3] <= second[1]


def test_the_rule_is_as_long_as_a_wider_text(client):
    response = preview(client, [line('A' * 40, 60, rule=True)], text_fit='none')
    img = image(response)
    letters = ink(img, (0, 0, img.width, img.height))
    assert letters[0] <= 0 and letters[2] >= img.width
    assert 'cut off' in response.headers.get('X-Label-Warning', '')


def test_the_rule_grows_with_the_size(client):
    thickness = {}
    for size in (30, 60, 120):
        img = image(preview(client, [line(size=size, rule=True), line('Second', 30)]))
        (top, bottom), = runs(bars(img, 20, img.width - 20))
        thickness[size] = bottom - top + 1
    assert 1 <= thickness[30] < thickness[60] < thickness[120]


def test_a_rule_under_an_empty_line_parts_the_lines_around_it(client):
    response = preview(client, [line('Above'), line('', 40, rule=True), line('Below')])
    img = image(response)
    (top, bottom), = runs(bars(img, 20, img.width - 20))
    boxes = [part['box'] for part in parts(response)]
    assert boxes[0][3] <= top and bottom < boxes[2][1]


def test_a_rule_under_the_last_line_ends_the_text(client):
    response = preview(client, [line('Above'), line('Below', rule=True)], label_size='62x29')
    img = image(response)
    (top, bottom), = runs(bars(img, 20, img.width - 20))
    assert ink(img)[3] == bottom + 1
    assert not response.headers.get('X-Label-Warning')


@pytest.mark.parametrize('label_size, color, rgb', [
    pytest.param('62red', 'red', (255, 0, 0), id='red'),
    pytest.param('vc25', '#0000ff', (0, 0, 255), id='color tape'),
])
def test_rule_and_box_have_the_color_of_the_line(client, label_size, color, rgb):
    img = image(preview(client, [line(size=40, color=color, rule=True), line('Second', 30)], label_size=label_size))
    assert len(runs(bars(img, 20, img.width - 20, rgb))) == 1
    img = image(preview(client, [line(size=40, color=color, box=True)], label_size=label_size))
    frame = ink(img)
    assert img.getpixel((frame[0], frame[1])) == rgb and img.getpixel((frame[2] - 1, frame[3] - 1)) == rgb


@pytest.mark.parametrize('style', ['inverted', 'box'])
def test_the_rule_is_below_white_on_black_and_the_box(client, style):
    img = image(preview(client, [line(rule=True, **{style: True}), line('Second', 40)]))
    (top, _), = runs(bars(img, 20, img.width - 20))
    middle = img.width // 2
    # Black on the line, white between it and its rule
    assert img.getpixel((middle, top - 1)) == (255, 255, 255)
    assert ink(img, (0, 0, img.width, top))[3] < top - 5


def test_the_rule_comes_once_under_a_line_that_wraps(client):
    text = 'A rather long line that wraps into several lines'
    response = preview(client, [line(text, 60, rule=True), line('Next', 40)], text_wrap='1', text_fit='none')
    img = image(response)
    (top, bottom), = runs(bars(img, 20, img.width - 20))
    first, second = (part['box'] for part in parts(response))
    # Under all the lines it wrapped into, above the next one
    assert ink(img, (0, 0, img.width, top))[3] < top and first[3] <= second[1]
    assert ink(img, (0, top - 30, img.width, top)) is not None
    assert first[1] < top - 120


@pytest.mark.parametrize('align', ['left', 'center', 'right'])
def test_the_box_holds_the_text_with_room_around_it(client, align):
    plain = preview(client, [line('Kitchen', 70, align=align), line('Spices', 40, align=align)])
    boxed = preview(client, [line('Kitchen', 70, align=align, box=True), line('Spices', 40, align=align)])
    img = image(boxed)
    room = parts(boxed)[0]['box']
    frame = ink(img, room)
    letters = ink(img, (frame[0] + 8, frame[1] + 8, frame[2] - 8, frame[3] - 8))
    # The frame is closed, around the letters at a distance
    for x in range(frame[0], frame[2]):
        assert img.getpixel((x, frame[1])) == (0, 0, 0) and img.getpixel((x, frame[3] - 1)) == (0, 0, 0)
    for y in range(frame[1], frame[3]):
        assert img.getpixel((frame[0], y)) == (0, 0, 0) and img.getpixel((frame[2] - 1, y)) == (0, 0, 0)
    assert letters[0] - frame[0] >= 70 * .25 and frame[2] - letters[2] >= 70 * .25
    assert letters[1] - frame[1] > 4 and frame[3] - letters[3] > 4
    # Within the margins, aligned as the line, the next line below it
    assert 20 <= frame[0] and frame[2] <= img.width - 20
    if align == 'left':
        assert frame[0] <= ink(image(plain))[0] + 3
    if align == 'right':
        assert frame[2] >= ink(image(plain))[2] - 3
    assert frame[3] <= parts(boxed)[1]['box'][1]


def test_one_box_around_a_line_that_wraps(client):
    text = 'A rather long line that wraps into several lines'
    response = preview(client, [line(text, 60, box=True), line('Next', 40)], text_wrap='1', text_fit='none')
    img = image(response)
    frame = ink(img, parts(response)[0]['box'])
    # Closed around all its lines: no line across it inside
    assert len(runs(bars(img, frame[0], frame[2]))) == 2
    assert frame[3] - frame[1] > 2 * 60


def test_a_line_break_shares_the_box_and_the_rule(client):
    response = preview(client, [line('{{blank:Name}}', 50, box=True, rule=True)], blanks=json.dumps({'Name': 'Anna\nBen'}))
    img = image(response)
    (rule, _), = runs(bars(img, 20, img.width - 20))
    # One box around both lines, the rule under it
    frame = ink(img, (0, 0, img.width, rule))
    assert len([run for run in runs(bars(img, frame[0], frame[2])) if run[1] < rule]) == 2
    assert frame[3] - frame[1] > 2 * 50 and frame[3] < rule - 5


def test_a_white_on_black_box_is_filled(client):
    img = image(preview(client, [line('Kitchen', 70, inverted=True, box=True)]))
    plain = image(preview(client, [line('Kitchen', 70, inverted=True)]))
    frame, bar = ink(img), ink(plain)
    assert frame[2] - frame[0] > bar[2] - bar[0] and frame[3] - frame[1] > bar[3] - bar[1]
    assert img.getpixel((frame[0] + 3, frame[1] + 3)) == (0, 0, 0)


def test_a_to_do_box_is_inside_the_box(client):
    plain = image(preview(client, [line('Milk', 50, align='left', checkbox=True)]))
    img = image(preview(client, [line('Milk', 50, align='left', checkbox=True, box=True)]))
    frame = ink(img)
    inside = ink(img, (frame[0] + 6, frame[1] + 6, frame[2] - 6, frame[3] - 6))
    todo = ink(plain)
    assert inside[2] - inside[0] == todo[2] - todo[0]


def test_an_empty_line_has_no_box(client):
    plain = preview(client, [line('Above'), line('', 40), line('Below')])
    boxed = preview(client, [line('Above'), line('', 40, box=True), line('Below')])
    assert image(plain).tobytes() == image(boxed).tobytes()


@pytest.mark.parametrize('fit', ['shrink', 'fill'])
def test_rule_and_box_fit_on_the_label(client, fit):
    response = preview(client, [line('Kitchen', 200, box=True), line('Spices', 120, rule=True)], label_size='62x29', text_fit=fit)
    assert not response.headers.get('X-Label-Warning')
    img = image(response)
    frame = ink(img)
    assert frame[0] >= 20 and frame[2] <= img.width - 20 and frame[1] >= 12 and frame[3] <= img.height - 12


def test_rule_and_box_stand_out_in_a_picture(client):
    picture = Image.new('RGB', (600, 400), (40, 40, 40))
    data = io.BytesIO()
    picture.save(data, 'PNG')

    def shown(**more):
        response = client.post(PREVIEW, data={
            'print_type': 'image', 'label_size': '62', 'image_position': 'behind', 'image_mode': 'grayscale', **MARGINS,
            'text': json.dumps([line('Kitchen', 60, outline=True, **more), line('Spices', 40, outline=True)]),
            'image': (io.BytesIO(data.getvalue()), 'dark.png')}, content_type='multipart/form-data')
        assert response.status_code == 200, response.data
        return image(response)
    plain, ruled, boxed = shown(), shown(rule=True), shown(box=True)
    for img in (ruled, boxed):
        changed = ImageChops.difference(plain, img).convert('L').point(lambda v: 255 if v > 100 else 0)
        # Black lines with a white outline on the dark picture
        light = img.convert('L').point(lambda v: 255 if v > 200 else 0)
        assert ImageChops.multiply(changed, light).getbbox()


def test_a_box_around_a_line_that_wraps_stays_in_the_room(client):
    response = preview(client, [line('H' * 40, 60, box=True)], text_wrap='1', text_fit='none')
    img = image(response)
    frame = ink(img)
    assert frame[0] >= 20 and frame[2] <= img.width - 20
    assert not response.headers.get('X-Label-Warning')


@pytest.mark.parametrize('spacing', ['100', '150'])
def test_a_white_on_black_box_around_a_line_that_wraps_is_filled_all_over(client, spacing):
    text = 'The quick brown fox jumps over the lazy dog'
    img = image(preview(client, [line(text, 60, box=True, inverted=True, line_spacing=spacing)], text_wrap='1', text_fit='none'))
    x0, y0, x1, y1 = ink(img)
    # Black just inside its edges, from its top to its bottom
    for x in (x0 + 6, x1 - 7):
        assert all(img.getpixel((x, y)) == (0, 0, 0) for y in range(y0, y1))
    assert y1 - y0 > 2 * 60


def test_boxes_one_after_the_other_keep_a_distance(client):
    response = preview(client, [line('Kitchen', box=True), line('Kitchen', box=True)])
    img = image(response)
    first, second = (ink(img, (0, part['box'][1], img.width, part['box'][3])) for part in parts(response))
    assert first[3] + 5 < second[1]
    # Also from the lines before and after them
    response = preview(client, [line('Above', 40), line('Kitchen', box=True), line('Below', 40)])
    img = image(response)
    above, boxed, below = (ink(img, (0, part['box'][1], img.width, part['box'][3])) for part in parts(response))
    assert above[3] + 5 < boxed[1] and boxed[3] + 5 < below[1]


def test_boxes_keep_their_distance_with_less_line_spacing(client):
    response = preview(client, [line('One', box=True, line_spacing='50'), line('Two', box=True)])
    first, second = (part['box'] for part in parts(response))
    assert first[3] + 5 < second[1]


def test_a_white_on_black_box_is_picked_all_over(client):
    text = 'The quick brown fox jumps over the lazy dog'
    response = preview(client, [line(text, 60, box=True, inverted=True)], text_wrap='1', text_fit='none')
    assert parts(response)[0]['box'] == list(ink(image(response)))
