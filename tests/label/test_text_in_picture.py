"""The text in the picture of an image label (image_position behind)."""

import io
import json

import pytest
from PIL import Image, ImageChops, ImageFilter

from app.labeldesigner import label as layout

from tests.helpers import make_client, pixels
from tests.repository.helpers import SAVE_URL

MARGIN = 20
# The size of the picture and where it is on each label, without text
LABELS = {'endless-across': {'label_size': '62'}, 'endless-along': {'label_size': '62', 'orientation': 'rotated'},
          'die-cut': {'label_size': '62x29'}, 'fixed-length': {'label_size': '62', 'label_length': '80'}, 'vc500w': {'label_size': 'vc50'}}


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def _label(text='Merry Christmas', size='60', **values) -> dict:
    """A gray picture with a line of black text in it."""
    data = {'label_size': '62', 'orientation': 'standard', 'print_type': 'image', 'image_mode': 'grayscale', 'image_fit': '1',
            'text_fit': 'shrink', 'border_thickness': '0', 'image_position': 'behind',
            'margin_top': str(MARGIN), 'margin_bottom': str(MARGIN), 'margin_left': str(MARGIN), 'margin_right': str(MARGIN),
            'text': json.dumps([{'font': 'DejaVu Sans,Book', 'text': text, 'size': size, 'align': 'center'}] if text else [])}
    data.update(values)
    if data['print_type'] in ('image', 'image_qrcode_text'):
        data['image'] = (io.BytesIO(_png(Image.new('L', (300, 200), 128))), 'picture.png', 'image/png')
    return data


def _preview(client, data):
    response = client.post('/labeldesigner/api/preview', data=data, content_type='multipart/form-data')
    assert response.status_code == 200, response.get_data(as_text=True)
    return response


def _boxes(response) -> dict:
    boxes = {}
    for part in json.loads(response.headers['X-Label-Parts']):
        name = 'text' if part['part'] == 'line' else part['part']
        box = boxes.get(name, part['box'])
        boxes[name] = [min(box[0], part['box'][0]), min(box[1], part['box'][1]), max(box[2], part['box'][2]), max(box[3], part['box'][3])]
    return boxes


def _ink(response, box) -> tuple:
    """Where the text is drawn in box: the black of it on the gray picture."""
    image = Image.open(io.BytesIO(response.data)).convert('L').crop(box)
    x0, y0, x1, y1 = image.point(lambda v: 255 if v < 64 else 0).getbbox()
    return box[0] + x0, box[1] + y0, box[0] + x1, box[1] + y1


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)


@pytest.mark.parametrize('label', LABELS)
def test_the_picture_is_as_large_as_alone_and_the_text_in_it(client, label):
    alone = _preview(client, _label(text='', **LABELS[label]))
    response = _preview(client, _label(**LABELS[label]))
    width, height = Image.open(io.BytesIO(response.data)).size
    assert (width, height) == Image.open(io.BytesIO(alone.data)).size
    # As large as alone, in the middle between the margins
    picture, alone = _boxes(response)['image'], _boxes(alone)['image']
    assert (picture[2] - picture[0], picture[3] - picture[1]) == (alone[2] - alone[0], alone[3] - alone[1])
    assert abs((picture[0] + picture[2]) - width) <= 1 and abs((picture[1] + picture[3]) - height) <= 1
    # At its distance from the edges of the picture, 6% of its shorter side
    inset = round(0.06 * min(picture[2] - picture[0], picture[3] - picture[1]))
    x0, y0, x1, y1 = _ink(response, picture)
    assert x0 >= picture[0] + inset and y0 >= picture[1] + inset and x1 <= picture[2] - inset and y1 <= picture[3] - inset
    # Across it in the middle
    text = _boxes(response)['text']
    assert abs((text[0] + text[2]) - (picture[0] + picture[2])) <= 4
    assert response.headers.get('X-Label-Warning') is None
    assert response.headers['X-Label-Image-Position'] == 'behind' and 'X-Label-Parts-Order' not in response.headers
    assert int(response.headers['X-Label-Image-Text-Gap']) == inset


@pytest.mark.parametrize('label', LABELS)
def test_the_text_is_at_the_top_in_the_middle_or_at_the_bottom_of_the_picture(client, label):
    # Also on endless tape, where the label has no room of its own to place it in
    responses = {place: _preview(client, _label(vertical_align=place, **LABELS[label])) for place in ('top', 'center', 'bottom')}
    boxes = {place: _boxes(response) for place, response in responses.items()}
    # The picture stays where it is, in the middle
    picture = boxes['center']['image']
    inset = round(0.06 * min(picture[2] - picture[0], picture[3] - picture[1]))
    assert {place: box['image'] for place, box in boxes.items()} == dict.fromkeys(responses, picture)
    text = {place: box['text'] for place, box in boxes.items()}
    assert text['top'][1] == picture[1] + inset and text['bottom'][3] == picture[3] - inset
    assert abs((text['center'][1] + text['center'][3]) - (picture[1] + picture[3])) <= 2


@pytest.mark.parametrize('gap', ['0', '60'])
def test_the_distance_beside_the_picture_is_not_the_one_in_it(client, gap):
    # On a small sticker, where a large distance would leave no room
    data = dict(label_size='vc25', image_mode='colored', vertical_align='bottom')
    within, given = (_preview(client, _label(**data, **values)) for values in ({}, {'image_text_gap': gap}))
    assert pixels(given.data) == pixels(within.data) and given.headers.get('X-Label-Warning') is None
    assert given.headers['X-Label-Image-Text-Gap'] == within.headers['X-Label-Image-Text-Gap'] != gap


def test_long_text_shrinks_into_the_picture(client):
    long = 'Merry Christmas and a happy new year'
    response = _preview(client, _label(text=long, size='200'))
    picture = _boxes(response)['image']
    x0, y0, x1, y1 = _ink(response, picture)
    assert picture[0] < x0 and x1 < picture[2] and response.headers.get('X-Label-Warning') is None
    # Kept at its size it reaches out of the picture, which is told
    kept = _preview(client, _label(text=long, size='200', text_fit='none'))
    assert kept.headers['X-Label-Warning'] == 'The text does not fit on the label, part of it is cut off.'
    kept = _preview(client, _label(text='Hi', size='300', text_fit='none', label_size='62x29'))
    assert kept.headers['X-Label-Warning'] == 'The text does not fit in the picture.'


def test_wrapped_lines_wrap_in_the_picture(client):
    response = _preview(client, _label(text='Merry Christmas and a happy new year', size='80', text_wrap='1'))
    picture, text = (_boxes(response)[name] for name in ('image', 'text'))
    inset = round(0.06 * min(picture[2] - picture[0], picture[3] - picture[1]))
    # In several rows
    assert text[3] - text[1] > 2 * 80
    assert picture[0] + inset <= text[0] and text[2] <= picture[2] - inset
    assert response.headers.get('X-Label-Warning') is None


def test_filled_text_is_as_large_as_fits_in_the_picture(client):
    # As large as filled into a label as wide as the picture within its inset
    response = _preview(client, _label(text='Noel', size='20', text_fit='fill'))
    text, picture = _boxes(response)['text'], _boxes(response)['image']
    assert picture[2] - picture[0] == 696 - 2 * MARGIN
    inset = round(0.06 * min(picture[2] - picture[0], picture[3] - picture[1]))
    side = str(MARGIN + inset)
    alone = _boxes(_preview(client, _label(text='Noel', size='20', text_fit='fill', print_type='text', margin_left=side, margin_right=side)))['text']
    # Placed on another fraction of a dot
    assert abs((text[2] - text[0]) - (alone[2] - alone[0])) <= 1 and abs((text[3] - text[1]) - (alone[3] - alone[1])) <= 1
    assert response.headers.get('X-Label-Warning') is None


@pytest.mark.parametrize('values', [{'print_type': 'image_qrcode_text', 'code_text': 'https://example.com', 'qrcode_size': '4'},
                                    {'print_type': 'qrcode_text', 'code_text': 'https://example.com', 'qrcode_size': '4'},
                                    {'print_type': 'text'}])
def test_behind_is_left_out_on_labels_with_a_code_or_without_a_picture(client, values):
    behind, default = (pixels(_preview(client, _label(**values, image_position=position)).data) for position in ('behind', ''))
    assert behind == default


def test_parts_order_and_direction_are_left_out(client):
    responses = [_preview(client, _label(**values)) for values in ({}, {'parts_order': 'text,image', 'parts_direction': 'row'})]
    assert pixels(responses[0].data) == pixels(responses[1].data)


def test_a_saved_label_keeps_the_text_in_the_picture(tmp_path):
    client = make_client(tmp_path, empty_repo=True)
    text = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'Merry Christmas', 'size': '60'}])
    response = client.post(SAVE_URL, json={'name': 'Card.json', 'label_size': 'vc50', 'print_type': 'image', 'image_position': 'behind', 'text': text})
    assert response.status_code == 200
    loaded = client.get('/labeldesigner/api/repository/load', query_string={'name': 'Card.json'}).get_json()
    assert loaded['image_position'] == 'behind'


def _with(effects, color='black', **values) -> dict:
    """The label with its line in color and with the effects, e.g. outline."""
    data = _label(**values)
    line = dict(json.loads(data['text'])[0], color=color, **dict.fromkeys(effects, True))
    return dict(data, text=json.dumps([line]))


def _shades(response, box) -> set:
    return {v for _, v in Image.open(io.BytesIO(response.data)).convert('L').crop(box).getcolors(1 << 16)}


@pytest.mark.parametrize('effects', [('outline',), ('glow',), ('outline', 'glow')])
def test_an_outline_and_a_glow_stand_out_in_the_picture(client, effects):
    plain = _preview(client, _with(()))
    picture = _boxes(plain)['image']
    # Black text on the gray picture has white around it, white text black
    assert max(_shades(plain, picture)) <= 128
    response = _preview(client, _with(effects))
    assert max(_shades(response, picture)) == 255
    # White text on the color tape of the VC-500W
    vc500w = {'label_size': 'vc50', 'image_mode': 'colored'}
    light, plain_light = (_preview(client, _with(fx, color='#ffffff', **vc500w)) for fx in (effects, ()))
    on_tape = _boxes(plain_light)['image']
    assert min(_shades(light, on_tape)) == 0 and min(_shades(plain_light, on_tape)) >= 120
    # The text stays where it is
    assert _ink(response, picture)[1] >= _boxes(plain)['text'][1] - round(0.12 * 60) * 3 - 2
    assert response.headers.get('X-Label-Warning') is None


@pytest.mark.parametrize('values', [{'image_position': ''}, {'print_type': 'text', 'image_position': ''}])
def test_an_outline_and_a_glow_are_drawn_in_the_picture_only(client, values):
    plain, effects = (pixels(_preview(client, _with(effects, **values)).data) for effects in ((), ('outline', 'glow')))
    assert plain == effects


def test_an_inverted_line_has_no_outline_or_glow(client):
    def inverted(effects):
        data = _with(effects)
        return dict(data, text=json.dumps([dict(line, inverted=True) for line in json.loads(data['text'])]))
    assert pixels(_preview(client, inverted(('outline', 'glow'))).data) == pixels(_preview(client, inverted(())).data)


def _lines(*texts, color='black', effects=('outline', 'glow'), **values) -> dict:
    """The label with a line for each of texts, in color and with the effects."""
    data = _label(**values)
    line = json.loads(data['text'])[0]
    return dict(data, text=json.dumps([dict(line, text=text, color=color, **dict.fromkeys(effects, True)) for text in texts]))


def _line_boxes(response) -> list:
    return [part['box'] for part in json.loads(response.headers['X-Label-Parts']) if part['part'] == 'line']


def test_the_glow_of_a_line_leaves_the_letters_above_it_whole(client):
    # The descenders of the first line, close to the glow of the second
    glowing = _preview(client, _lines('gypjq', 'HHHHH'))
    reference = json.loads(_lines('gypjq', 'HHHHH')['text'])
    reference[1] = {key: value for key, value in reference[1].items() if key not in ('outline', 'glow')}
    first = _preview(client, dict(_lines('gypjq', 'HHHHH'), text=json.dumps(reference)))
    box = _line_boxes(first)[0]

    def letters(response):
        return sum(count for count, v in Image.open(io.BytesIO(response.data)).convert('L').crop(box).getcolors(1 << 16) if v < 64)
    assert letters(glowing) == letters(first) > 0


def test_lines_with_a_glow_are_picked_by_their_letters(client):
    glowing, plain = (_line_boxes(_preview(client, _lines('gypjq', 'HHHHH', effects=effects))) for effects in (('outline', 'glow'), ()))
    # Their edges stand out a dot more on the glow
    assert all(abs(g - p) <= 1 for box, other in zip(glowing, plain) for g, p in zip(box, other))
    assert glowing[0][3] <= glowing[1][1]


@pytest.mark.parametrize('values', [{'vertical_align': 'top'}, {'vertical_align': 'bottom'}, {'text': 'W', 'text_fit': 'fill'}])
def test_the_glow_stays_in_the_picture(client, values):
    # White text with black around it on the color tape, the margins white;
    # a letter as large as fits glows past the sides of the picture
    values = dict(values)
    text = values.pop('text', 'Merry Christmas')
    data = _lines(text, color='#ffffff', size='80', label_size='vc50', image_mode='colored', **values)
    response = _preview(client, data)
    picture = _boxes(response)['image']
    image = Image.open(io.BytesIO(response.data)).convert('L')
    # Black around the white text up to the edges of the picture, white outside of it
    assert min(v for _, v in image.crop(picture).getcolors(1 << 16)) == 0
    outside = image.copy()
    outside.paste(255, picture)
    assert outside.getextrema() == (255, 255)


@pytest.mark.skipif(not layout.BIDI, reason='Pillow lays out text without Raqm and FriBidi')
@pytest.mark.parametrize('spacing', ['0', '0.2'])
def test_the_outline_of_a_right_to_left_line_is_around_its_letters(client, spacing):
    # Black Hebrew letters on a blue picture, also drawn one by one: none touches the blue
    data = _lines('שלום עולם', effects=('outline',), label_size='vc50', image_mode='colored')
    data['text'] = json.dumps([dict(line, letter_spacing=spacing) for line in json.loads(data['text'])])
    data['image'] = (io.BytesIO(_png(Image.new('RGB', (300, 300), (0, 0, 255)))), 'picture.png', 'image/png')
    image = Image.open(io.BytesIO(_preview(client, data).data)).convert('RGB')
    red, _, blue = image.split()
    near = blue.point(lambda v: 255 if v < 64 else 0).filter(ImageFilter.MaxFilter(5))
    assert near.getbbox()
    assert ImageChops.multiply(near, ImageChops.subtract(blue, red).point(lambda v: 255 if v > 80 else 0)).getbbox() is None


def _bordered(response) -> bool:
    """Whether all that is white, on a light yellow picture, has black around
    it and touches none of the picture."""
    x0, y0, x1, y1 = _boxes(response)['image']
    red, _, blue = Image.open(io.BytesIO(response.data)).convert('RGB').crop((x0 + 3, y0 + 3, x1 - 3, y1 - 3)).split()
    near = blue.point(lambda v: 255 if v > 240 else 0).filter(ImageFilter.MaxFilter(5))
    return bool(near.getbbox()) and ImageChops.multiply(near, ImageChops.subtract(red, blue).point(lambda v: 255 if v > 80 else 0)).getbbox() is None


@pytest.mark.parametrize('align', ['left', 'center', 'right'])
@pytest.mark.parametrize('mark', ['checkbox', 'underline'])
def test_the_to_do_box_and_the_underline_stand_out_too(client, mark, align):
    data = _lines('Buy milk', color='#ffffff', effects=('outline',), label_size='vc50', image_mode='colored')
    data['text'] = json.dumps([dict(line, align=align, **{mark: True}) for line in json.loads(data['text'])])
    data['image'] = (io.BytesIO(_png(Image.new('RGB', (300, 300), (255, 255, 120)))), 'picture.png', 'image/png')
    assert _bordered(_preview(client, data))


@pytest.mark.skipif(not layout.BIDI, reason='Pillow lays out text without Raqm and FriBidi')
def test_the_to_do_box_of_a_right_to_left_line_stands_out(client):
    data = _lines('שלום עולם', color='#ffffff', effects=('outline',), label_size='vc50', image_mode='colored')
    data['text'] = json.dumps([dict(line, checkbox=True, underline=True) for line in json.loads(data['text'])])
    data['image'] = (io.BytesIO(_png(Image.new('RGB', (300, 300), (255, 255, 120)))), 'picture.png', 'image/png')
    assert _bordered(_preview(client, data))


def test_the_position_in_the_picture_is_documented(client):
    spec = json.load(open('app/labeldesigner/openapi.json'))
    headers = [response.get('headers', {}) for path in spec['paths'].values() for method in path.values() if isinstance(method, dict)
               for response in method.get('responses', {}).values()]
    documented = [h['X-Label-Image-Position']['schema']['enum'] for h in headers if 'X-Label-Image-Position' in h]
    told = _preview(client, _label()).headers['X-Label-Image-Position']
    assert documented and all(told in enum for enum in documented)
