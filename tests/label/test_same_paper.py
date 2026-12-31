"""A label on the same paper of a printer of another resolution, e.g. made for
TZe tape in a PT-P750W (180 dpi) and printed on a PT-P900W (360 dpi): it stays
as it was made and comes out as large, see tape.in_dots_of()."""
import base64
import io
import json

import pytest
from PIL import Image

from app.labeldesigner import print_store, printer, tape
from app.labeldesigner.label_names import LABELS, label_dpi
from tests.helpers import EXAMPLE_FORMDATA, make_client

API = '/labeldesigner/api'
CODE128 = {'code_text': '1234567', 'barcode_type': 'code128'}
WIDE = tape.Tape('pt24-360', assumed=False, model='PT-P900W')


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    client = make_client(tmp_path, empty_repo=True)
    use(client, 'PT-P900W', 'pt24-360')
    yield client
    print_store.close()


def use(client, model, label_size, **settings):
    """The demo printer as model with this tape."""
    response = client.post(f'{API}/settings', data={'printer': 'simulation', 'demo_model': model, 'label_size': label_size, **settings})
    assert response.status_code == 200, response.get_json()


@pytest.fixture
def made(monkeypatch):
    """The labels added to print jobs."""
    labels, add = [], printer.PrinterQueue.add_label_to_queue
    monkeypatch.setattr(printer.PrinterQueue, 'add_label_to_queue', lambda self, label, **kw: labels.append(label) or add(self, label, **kw))
    return labels


def widths(made, part='image') -> list[int]:
    """The width in dots of a part of each label added since."""
    found = []
    for label in made:
        label.generate()
        found.append(next(p['box'][2] - p['box'][0] for p in label.parts if p['part'] == part))
    made.clear()
    return found


def file(kind='PNG', size=(40, 20)) -> tuple:
    """A picture, or a PDF as large as one at 180 dpi."""
    data = io.BytesIO()
    Image.new('RGB', size, 'black').save(data, kind, resolution=180)
    return io.BytesIO(data.getvalue()), f'image.{kind.lower()}'


def label(**values) -> dict:
    return {**EXAMPLE_FORMDATA, 'label_size': 'pt24', 'orientation': 'rotated', 'image_fit': '0', 'image_mode': 'grayscale',
            'image_scaling_factor': '100', 'printer': 'simulation', **values}


def preview(client, data) -> tuple[dict, Image.Image]:
    """The boxes of the parts of a label, by their names, and the label."""
    response = client.post(f'{API}/preview', data=data, content_type='multipart/form-data')
    assert response.status_code == 200, response.get_json()
    return ({part['part']: part['box'] for part in json.loads(response.headers['X-Label-Parts'])}, Image.open(io.BytesIO(response.data)))


def width(box) -> int:
    return box[2] - box[0]


def printed(client, path='print', **data) -> str:
    response = client.post(f'{API}/{path}', data=data, content_type='multipart/form-data')
    assert response.status_code == 200, response.get_json()
    return response.get_json()['job']


def test_what_a_label_gives_in_dots_is_drawn_as_large(client):
    lines = [{'text': 'Jam', 'size': '35', 'letter_spacing': '0.1'}, {'text': 'June', 'size': 21}]
    small = {'label_size': 'pt12', 'orientation': 'rotated', 'text': json.dumps(lines), 'qrcode_size': '2', 'margin_top': '3',
             'margin_bottom': 3, 'margin_left': '7', 'margin_right': '0', 'border_thickness': '1', 'border_roundness': '4',
             'border_distance_x': '2', 'border_distance_y': '0', 'image_text_gap': '', 'image_scaling_factor': '100', 'line_spacing': '120',
             'label_length': '50', 'on_size': 'pt12-360'}
    before = json.dumps(small)
    with client.application.app_context():
        drawn, ratio = tape.in_dots_of(small, 'pt12-360')
        assert (ratio, json.dumps(small)) == (2, before)
        assert json.loads(drawn.pop('text')) == [dict(lines[0], size='70'), dict(lines[1], size='42')]
        assert drawn == {'label_size': 'pt12-360', 'orientation': 'rotated', 'qrcode_size': '4', 'margin_top': '6', 'margin_bottom': '6',
                         'margin_left': '14', 'margin_right': '0', 'border_thickness': '2', 'border_roundness': '8', 'border_distance_x': '4',
                         'border_distance_y': '0', 'image_text_gap': '', 'image_scaling_factor': '100', 'line_spacing': '120', 'label_length': '50'}
        # Never none, and what is no number is refused where it is read
        half = {'label_size': 'pt12-360', 'qrcode_size': '3', 'border_thickness': 1, 'border_roundness': 'wide', 'image_text_gap': '1e999'}
        # So is what is no whole number, whatever tape is loaded
        odd = {'label_size': 'pt12', 'margin_top': '3.5', 'text': json.dumps([{'text': 'Jam', 'size': '12.5'}, {'text': 'Jam', 'size': '-3'}])}
        odd_drawn = tape.in_dots_of(odd, 'pt12-360')[0]
        assert odd_drawn['margin_top'] == '3.5' and json.loads(odd_drawn['text']) == json.loads(odd['text'])
        assert tape.in_dots_of(half, 'pt12')[0] == {'label_size': 'pt12', 'qrcode_size': '2', 'border_thickness': '1', 'border_roundness': 'wide',
                                                    'image_text_gap': '1e999', 'text': '[]'}
        # Left out, a code has the dots it is made with
        assert tape.in_dots_of({'label_size': 'pt12'}, 'pt12-360')[0]['qrcode_size'] == '20'
        # Not on other paper, nor on the size it is made for
        for onto in ('pt12', '62', 'pt24-360', '12', None, 5):
            assert tape.in_dots_of(small, onto) == (small, 1.0)


@pytest.mark.parametrize('made_for, onto, model, dots', [('hs11.7', 'hs11.7-360', 'PT-P900W', 132), ('hs11.7-360', 'hs11.7', 'PT-P750W', 66)])
def test_tube_of_the_other_print_head_is_drawn_as_large_at_normal_resolution(client, made, made_for, onto, model, dots):
    use(client, model, onto, quality='high')
    # On the tube drawn on, high resolution asked for or set for the printer
    data = label(label_size=made_for, image_scaling_factor='50', print_type='image')
    sizes = []
    for high_res in ('0', '1'):
        parts, image = preview(client, {**data, 'on_size': onto, 'high_res': high_res, 'image': file()})
        sizes.append((image.size, width(parts['image'])))
    assert sizes[0] == sizes[1] and dots in sizes[0][0]
    # And as it prints
    printed(client, **data, high_res='1', image=file())
    assert widths(made) == [sizes[0][1]]


@pytest.mark.parametrize('name', ['none', 'tight', 'normal', 'large'])
def test_a_preset_of_the_margins_is_the_one_of_the_size_drawn(client, name):
    with client.application.app_context():
        before, after = (tape.configured_margins(tape.SIZES[size])[name] for size in ('pt12', 'pt12-360'))
        design = {'label_size': 'pt12', **{f'margin_{side}': str(margin) for side, margin in zip(tape.MARGIN_SIDES, before)}}
        drawn = tape.in_dots_of(design, 'pt12-360')[0]
        assert [drawn[f'margin_{side}'] for side in tape.MARGIN_SIDES] == [str(margin) for margin in after]


def test_one_paper_is_one_both_ways_and_only_between_resolutions():
    assert tape.one_paper('pt12', 'pt12-360') and tape.one_paper('pt12-360', 'pt12') and tape.one_paper('zpl102x51', '102x51')
    for made, onto in (('pt12', 'pt12'), ('62', '62red'), ('pt12', 'pt9-360'), ('12', 'pt12'), ('foo', 'pt12'), ('pt12', None), (None, 'pt12'), (['pt12'], 'pt12')):
        assert not tape.one_paper(made, onto)
    # Heat-shrink tube is the one of its width and kind only, never tape
    assert tape.one_paper('hs9', 'hs9-360') and not any(tape.one_paper('hs9', onto) for onto in ('hs8.8-360', 'pt9-360'))
    # A sheet and a roll of labels as large, but no page of two smaller ones
    assert tape.one_paper('sheet-5163', 'tspl102x51') and not tape.one_paper('td2-300-30x30', 'niimbot30x15-1x2')
    sizes = [size.identifier for size in LABELS]
    assert all(tape.one_paper(onto, made) for made in sizes for onto in sizes if tape.one_paper(made, onto))
    # The ratio follows from our table alone
    ratios = {label_dpi(onto, False) / label_dpi(made, False) for made in sizes for onto in sizes if tape.one_paper(made, onto)}
    assert ratios and .5 <= min(ratios) and max(ratios) <= 2


@pytest.mark.parametrize('values, part, files', [
    ({'print_type': 'qrcode_text', 'code_text': 'https://example.com', 'qrcode_size': '2'}, 'code', None),
    ({'print_type': 'qrcode_text', 'image_scaling_factor': '60', **CODE128}, 'code', None),
    # Next to an image too, which was not there before
    ({'print_type': 'image_qrcode_text', 'label_length': '100', **CODE128}, 'code', 'PNG'),
    ({'print_type': 'image'}, 'image', 'PNG'), ({'print_type': 'image'}, 'image', 'PDF'),
    # Above what a scale may be set to
    ({'print_type': 'image', 'image_scaling_factor': '300'}, 'image', 'PNG')])
def test_codes_and_images_are_as_large(client, values, part, files):
    sizes = []
    for onto in ({}, {'on_size': 'pt24-360'}):
        boxes, _ = preview(client, {**label(**values), **onto, **({'image': file(files)} if files else {})})
        sizes.append(width(boxes[part]))
    # A barcode has a rim of whole dots
    assert sizes[1] == pytest.approx(2 * sizes[0], rel=.05)


def test_an_image_put_in_place_of_another_is_as_large_as_it(client):
    # Each is drawn by the label size alone, nothing is kept of the one before
    sizes = [width(preview(client, {**label(print_type='image', on_size='pt24-360'), 'image': file(size=(side, 20))})[0]['image']) for side in (40, 60)]
    assert sizes == [80, 120]


@pytest.mark.parametrize('made, onto, scale', [('zpl102x152', 'zpl300-102x152', '100'), ('zpl300-102x152', 'zpl102x152', '200')])
def test_a_barcode_drawn_for_another_resolution_has_sharp_bars(client, made, onto, scale):
    # 203 to 300 dpi is no whole ratio, a scale is drawn too, not enlarged
    boxes, image = preview(client, label(label_size=made, on_size=onto, print_type='qrcode', orientation='standard', image_scaling_factor=scale, **CODE128))
    left, top, right, bottom = boxes['code']
    row = (3 * top + bottom) // 4
    assert set(image.convert('L').crop((left, row, right, row + 1)).tobytes()) == {0, 255}


@pytest.mark.parametrize('kinds', [('PNG', 'PDF'), ('PDF', 'PNG')])
@pytest.mark.parametrize('quality', ['quality', 'high'])
def test_each_file_of_a_job_keeps_its_size_wherever_it_prints(client, made, kinds, quality):
    use(client, 'PT-P900W', 'pt24-360', quality=quality)
    job = printed(client, **label(print_type='image', image=[file(kind) for kind in kinds]))
    # At 720 dpi a page has twice the dots, a picture the same
    page = 160 if quality == 'high' else 80
    size = {'PNG': 80, 'PDF': page}
    assert widths(made) == [size[kind] for kind in kinds]
    # Printed again, there and on the printer it was made for
    printed(client, f'history/{job}/print', printer='simulation')
    assert widths(made) == [size[kind] for kind in kinds]
    use(client, 'PT-P750W', 'pt24', quality='')
    printed(client, f'history/{job}/print', printer='simulation')
    assert widths(made) == [40, 40]
    # Opened in the designer: as it was made, for its own tape
    opened = client.get(f'{API}/history/{job}/label').get_json()
    assert opened['label_size'] == 'pt24' and 'on_size' not in opened
    for onto, dots in (({}, 40), ({'on_size': 'pt24-360'}, 80)):
        picture = io.BytesIO(base64.b64decode(opened['image_data'])), 'image.png'
        assert width(preview(client, {**label(print_type='image', **onto), 'image': picture})[0]['image']) == dots


def test_a_page_opened_again_and_saved_keeps_its_size(client, made):
    job = printed(client, **label(print_type='image', image=[file('PDF')]))
    opened = client.get(f'{API}/history/{job}/label').get_json()
    body = {**label(print_type='image'), 'name': 'Ticket', 'on_size': 'pt24-360', 'image_data': opened['image_data'], 'image_mime': 'image/png'}
    assert client.post(f'{API}/repository/save', json=body).get_json()['success']
    saved = client.get(f'{API}/repository/load', query_string={'name': 'Ticket.json'}).get_json()
    # Kept as it was made, not with the tape it was shown on
    assert saved['label_size'] == 'pt24' and 'on_size' not in saved
    widths(made)
    assert client.post(f'{API}/repository/print', json={'name': 'Ticket.json', 'printer': 'simulation'}).status_code == 200
    assert widths(made) == [80]


def test_the_picture_of_a_page_tells_its_resolution_and_nothing_else(client):
    job = printed(client, **label(print_type='image', image=[file('PDF'), file('PNG')]))
    for number, told in ((0, {print_store.PAGE_DPI: '360'}), (1, {})):
        with Image.open(print_store.image_path(job, number)) as image:
            image.load()
            assert image.text == told and not image.getexif()


@pytest.mark.parametrize('told', ['10', '1', '0', '-360', 'nan', '99999', 'high', ''])
def test_a_resolution_no_label_has_does_not_size_a_picture(client, told):
    from PIL.PngImagePlugin import PngInfo
    text, data = PngInfo(), io.BytesIO()
    text.add_text(print_store.PAGE_DPI, told)
    Image.new('RGB', (40, 20)).save(data, 'PNG', pnginfo=text)
    data.seek(0)
    assert width(preview(client, {**label(print_type='image'), 'image': (data, 'image.png')})[0]['image']) == 40


def test_no_request_makes_a_code_larger_than_the_ratio_of_two_papers(client, monkeypatch):
    # The bitmap of a barcode is drawn before the size of the label is checked
    from app.labeldesigner import label as label_module
    drawn, make = [], label_module._barcode_image
    monkeypatch.setattr(label_module, '_barcode_image', lambda *args: drawn.append(args[4] if len(args) > 4 else 1) or make(*args))
    for values in ({'image_dpi': '10'}, {'on_size': 'zpl102x152'}, {'on_size': '10'}, {'on_size': 'pt24-360'}, {'label_size': 'pt24-360', 'on_size': 'pt24'}):
        preview(client, label(print_type='qrcode', **CODE128, **values))
    assert drawn == [1, 1, 1, 1, 2, 1, .5]
    # Nor with a scale: refused before it is drawn
    drawn.clear()
    response = client.post(f'{API}/preview', data=label(print_type='qrcode', on_size='pt24-360', barcode_type='code128', code_text='A' * 1000, image_scaling_factor='500'))
    assert drawn == [1] and response.status_code == 400


def test_a_label_goes_on_to_other_paper_as_it_was_made():
    small = {'label_size': 'pt12', 'orientation': 'rotated', 'print_type': 'image', 'text': '[]'}
    on_wide = tape.on_tape(small, tape.Tape('pt12-360', assumed=False, model='PT-P900W'))
    assert on_wide == {**small, 'on_size': 'pt12-360'}
    # What it was drawn on before counts no more
    for other in (tape.Tape('62', assumed=False, model='QL-800'), tape.Tape('pt12', assumed=False, model='PT-P750W')):
        assert tape.on_tape(on_wide, other) == tape.on_tape(small, other) and 'on_size' not in tape.on_tape(on_wide, other)


@pytest.mark.parametrize('path', ['print', 'repository/print', 'repository/preview', 'webhook/print', 'homebox/Jam', 'history'])
def test_no_part_of_the_api_refuses_a_label_made_for_the_other_resolution(client, made, path):
    data = label(text=json.dumps([{'text': 'Jam', 'size': '40'}]))
    assert client.post(f'{API}/repository/save', json={**data, 'name': 'Jam'}).get_json()['success']
    client.application.config['WEBHOOK_PASSWORD'] = 'secret'
    picture = base64.b64encode(file(size=(300, 128))[0].getvalue()).decode()
    webhook = {'password': 'secret', 'printer': 'simulation', 'label_size': 'pt24', 'images': [picture]}
    if path == 'homebox/Jam':
        response = client.get(f'{API}/{path}')
        assert 320 in Image.open(io.BytesIO(response.data)).size
    elif path == 'history':
        # A picture printed on one resolution, again on the other
        use(client, 'PT-P750W', 'pt24')
        job = client.post(f'{API}/webhook/print', json=webhook).get_json()['job']
        use(client, 'PT-P900W', 'pt24-360')
        made.clear()
        response = client.post(f'{API}/history/{job}/print', data={'printer': 'simulation'})
        assert 320 in made[0].generate().size
    elif path == 'webhook/print':
        response = client.post(f'{API}/{path}', json=webhook)
    elif path == 'print':
        response = client.post(f'{API}/{path}', data=data)
    else:
        response = client.post(f'{API}/{path}', json={'name': 'Jam.json', 'printer': 'simulation'})
    assert response.status_code == 200, response.get_json()
    if path in ('print', 'repository/print', 'webhook/print'):
        assert response.get_json()['label_size'] == 'pt24-360' and 320 in made[0].generate().size


def test_a_label_without_a_size_is_made_for_the_default_one(client, monkeypatch):
    from app.labeldesigner import routes
    # No size is the paper of "62" at another resolution yet, and a preview takes the loaded tape
    monkeypatch.setattr(routes, 'DEFAULT_LABEL_SIZE', 'pt24')
    values = label(print_type='qrcode_text', code_text='https://example.com', qrcode_size='2', on_size='pt24-360')
    unnamed = {key: value for key, value in values.items() if key != 'label_size'}
    with client.application.app_context():
        assert len({routes.create_label_from_request(data).generate().tobytes() for data in (values, unnamed)}) == 1


@pytest.mark.parametrize('scale', ['0.1', '1', '10', '30'])
@pytest.mark.parametrize('code', [{'code_text': '4006381333931', 'barcode_type': 'EAN13'}, CODE128])
def test_a_barcode_too_small_to_draw_is_told_so_as_on_its_own_paper(client, scale, code):
    values = label(label_size='zpl300-102x152', print_type='qrcode', orientation='standard', image_scaling_factor=scale, **code)
    told = []
    for onto in ({}, {'on_size': 'zpl102x152'}):
        response = client.post(f'{API}/preview', data={**values, **onto})
        assert response.status_code == 200, response.get_json()
        told.append(response.headers.get('X-Label-Warning'))
    assert told[0] and told[0] == told[1]


def test_a_barcode_is_drawn_at_one_dpi_at_least():
    from app.labeldesigner import codes
    seen = []

    class Kind:
        def __init__(self, value, writer):
            seen.append(writer.dpi)

        def render(self, writer_options):
            return None
    codes.barcode_image(Kind, '1', dots=.0001)
    assert seen == [1]
