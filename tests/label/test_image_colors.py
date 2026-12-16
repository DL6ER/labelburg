"""The colors of images on the tapes of the VC-500W, which prints the whole
label saturated for its paper: natural makes an image weaker by as much, so
it prints in its own colors, vivid leaves it so. Labels, previews and jobs
are kept as made, the label designer shows them as printed."""

import base64
import io
import itertools
import json
import threading
import types

import pytest
from PIL import Image, ImageChops, ImageDraw

from app.labeldesigner import print_queue, print_store, routes
from app.labeldesigner.label import printed_matrix, saturate
from app.labeldesigner.drivers.vc500w import VC500W, image as vc_image
from app.labeldesigner.label_names import LABELS, PRINTED_COLORS, label_saturation
from app.labeldesigner.routes import create_label_from_request
from app.utils import looks_faint

from tests.helpers import _on_paper, _upload, as_sent, make_client, near_sent, outcome, photo_like
from tests.repository.helpers import SAVE_URL

PREVIEW = '/labeldesigner/api/preview'
WEBHOOK = '/labeldesigner/api/webhook/print'
# Skin tones, light to dark
SKIN = [(224, 172, 140), (198, 134, 100), (141, 85, 36), (255, 219, 172), (232, 190, 172)]
REFUSED = 'image_colors must be natural, vivid or auto'


def _photo() -> Image.Image:
    """Patches of skin tones and of colors all over, 8 pixels each."""
    colors = SKIN + list(itertools.product(range(20, 256, 47), repeat=3))
    image = Image.new('RGB', (120, 120), 'white')
    for i, color in enumerate(colors):
        x, y = 8 * (i % 15), 8 * (i // 15)
        image.paste(color, (x, y, x + 8, y + 8))
    return image


def _saturated(image: Image.Image, factor: float = vc_image.SATURATION) -> Image.Image:
    return saturate(image, factor)


def _largest_difference(a: Image.Image, b: Image.Image) -> int:
    return max(high for _, high in ImageChops.difference(a.convert('RGB'), b.convert('RGB')).getextrema())


def _image(response) -> Image.Image:
    assert response.status_code == 200
    return Image.open(io.BytesIO(response.data)).convert('RGB')


def _preview(client, image=None, **form):
    data = {'label_size': 'vc25', 'high_res': '0', 'print_type': 'image' if image else 'text', 'image_fit': '1', 'text': '[]', **form}
    if image is not None:
        data['image'] = _upload(image, 'photo.png')
    return client.post(PREVIEW, data=data)


def _png(image: Image.Image) -> str:
    out = io.BytesIO()
    image.save(out, 'PNG')
    return base64.b64encode(out.getvalue()).decode('ascii')


def _matrix_applied(matrix: list, color: tuple) -> tuple:
    """A color through the values of an SVG feColorMatrix, as a browser does."""
    return tuple(min(255, max(0, round(sum(matrix[5 * row + column] * color[column] for column in range(3)) + 255 * matrix[5 * row + 4])))
                 for row in range(3))


PRINTED = printed_matrix(vc_image.SATURATION)


def test_the_tapes_of_the_vc500w_print_saturated():
    # As the driver tells, with the colors as the label designer shows them,
    # made once for each label size
    assert {label.identifier: label_saturation(label) for label in LABELS if label_saturation(label) != 1} == \
        {label.identifier: vc_image.SATURATION for label in LABELS if label.identifier.startswith('vc')}
    assert PRINTED_COLORS == {label.identifier: PRINTED for label in LABELS if label.identifier.startswith('vc')}


def test_the_matrix_shows_the_colors_as_printed():
    colors = SKIN + list(itertools.product(range(0, 256, 51), repeat=3))
    image = Image.new('RGB', (len(colors), 1))
    image.putdata(colors)
    printed = _saturated(image)
    matrix = PRINTED
    assert len(matrix) == 20
    for i, color in enumerate(colors):
        assert max(abs(a - b) for a, b in zip(_matrix_applied(matrix, color), printed.getpixel((i, 0)))) <= 1, color


def test_the_label_designer_and_the_status_get_the_printed_colors(tmp_path):
    client = make_client(tmp_path, empty_repo=True)
    with client.application.test_request_context():
        sizes = {size['id']: size['printed_colors'] for size in routes._designer_config()['label_sizes']}
    assert (sizes['vc25'], sizes['vc9'], sizes['62'], sizes['62red']) == (PRINTED, PRINTED, None, None)
    tapes = {}
    for model in ('VC-500W', 'QL-800'):
        assert client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'demo_model': model}).status_code == 200
        [printer] = [p for p in client.get('/labeldesigner/api/printer_status').get_json()['printers'] if p['path'] == 'simulation']
        tapes[model] = printer['tape']['printed_colors']
    assert tapes == {'VC-500W': list(PRINTED), 'QL-800': None}


@pytest.mark.parametrize('label_size', ['vc25', '62'])
def test_the_image_of_a_label_in_natural_colors(tmp_path, label_size):
    # Weaker on the tapes of the VC-500W alone, printed it has its own colors
    # again; the rest of the label as vivid
    client = make_client(tmp_path)
    form = {'label_size': label_size, 'print_type': 'image', 'image_mode': 'colored', 'image_fit': '1',
            'text': json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'Jam', 'size': '60', 'color': '#2563eb'}])}
    with client.application.test_request_context():
        labels = [create_label_from_request(dict(form, **colors), image=_photo())
                  for colors in ({}, {'image_colors': 'vivid'}, {'image_colors': 'natural'})]
        left_out, vivid, natural = (label.generate().convert('RGB') for label in labels)
    assert left_out.tobytes() == vivid.tobytes()
    if label_size != 'vc25':
        assert natural.tobytes() == vivid.tobytes()
        return
    [box] = [part['box'] for part in labels[2].parts if part['part'] == 'image']
    assert _largest_difference(natural.crop(box), vivid.crop(box)) > 40
    assert _largest_difference(_saturated(natural.crop(box)), vivid.crop(box)) <= 2
    natural.paste(vivid.crop(box), box[:2])
    assert natural.tobytes() == vivid.tobytes()


@pytest.mark.parametrize('color', SKIN + [(200, 60, 60), (70, 110, 200), (90, 150, 100), (128, 128, 128)])
def test_natural_colors_come_out_of_the_driver_only_corrected_for_the_paper(tmp_path, color):
    # The image as the VC-500W prints it: weaker before, saturated by the driver,
    # which then corrects it for the paper
    client = make_client(tmp_path)
    form = {'label_size': 'vc25', 'print_type': 'image', 'image_fit': '1', 'text': '[]', 'image_colors': 'natural'}
    with client.application.test_request_context():
        label = create_label_from_request(form, image=Image.new('RGB', (300, 200), color))
        printed = vc_image.label_image(label, 'vc25', 'quality', vc_image.SATURATION)
    assert near_sent(printed.getpixel((printed.width // 2, printed.height // 2)), color)


def test_the_driver_prints_with_its_own_saturation(tmp_path):
    # The one factor of a driver, which natural colors and printed_colors take as well
    class Weaker(VC500W):
        def saturation(self, label):
            return 1.5
    flat = Image.new('RGB', (300, 200), SKIN[0])
    client = make_client(tmp_path)
    with client.application.test_request_context():
        label = create_label_from_request({'label_size': 'vc25', 'print_type': 'image', 'image_fit': '1', 'text': '[]'}, image=flat)
    [(_, _, printed)] = Weaker().render(types.SimpleNamespace(label_size='vc25'), [{'label': label, 'fast': False, 'cut': True}])
    assert printed.getpixel((printed.width // 2, printed.height // 2)) == as_sent(_saturated(flat, 1.5).getpixel((0, 0)))


@pytest.mark.parametrize('label_size', ['vc99', '62', None])
def test_the_driver_takes_its_saturation_for_any_label_size(label_size):
    assert VC500W().saturation(None) == vc_image.SATURATION
    assert VC500W().render(types.SimpleNamespace(label_size=label_size), []) == []


@pytest.mark.parametrize('mode', ['RGBA', 'P', 'L', 'CMYK'])
def test_any_image_takes_natural_colors(tmp_path, mode):
    image = Image.new('RGBA', (60, 40), (0, 0, 0, 0))
    image.paste((224, 172, 140, 255), (0, 0, 30, 40))
    client = make_client(tmp_path)
    form = {'label_size': 'vc25', 'print_type': 'image', 'image_fit': '1', 'text': '[]', 'image_colors': 'natural',
            'margin_left': '0', 'margin_right': '0'}
    with client.application.test_request_context():
        made = create_label_from_request(form, image=image if mode == 'RGBA' else image.convert(mode)).generate().convert('RGB')
    if mode == 'RGBA':
        # Transparent is white, as printed
        assert made.getpixel((made.width - 1, made.height // 2)) == (255, 255, 255)
    assert made.getpixel((0, made.height // 2)) != (255, 255, 255)


@pytest.mark.parametrize('label_size', ['vc25', 'vc9', '62red'])
def test_the_preview_is_the_label_as_made(tmp_path, label_size):
    # The printer saturates it, not the preview: posted back to print, e.g.,
    # by Homebox, it is saturated once. It tells its label size, the colors
    # printed of which printed_colors tell.
    client = make_client(tmp_path)
    form = {'label_size': label_size, 'high_res': '0', 'print_type': 'text',
            'text': json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'Jam', 'size': '60', 'color': '#c00000'}])}
    response = client.post(PREVIEW, data=form)
    assert response.headers['X-Label-Size'] == label_size
    shown = _image(response)
    with client.application.test_request_context():
        assert shown.tobytes() == create_label_from_request(dict(form)).generate().convert('RGB').tobytes()


def test_the_preview_shows_the_image_as_made(tmp_path):
    client = make_client(tmp_path)
    flat = Image.new('RGB', (300, 200), SKIN[0])

    def middle(**form):
        image = _image(_preview(client, flat, **form))
        return image.getpixel((image.width // 2, image.height // 2))
    assert middle() == middle(image_colors='vivid') == SKIN[0]
    natural = middle(image_colors='natural')
    assert max(abs(a - b) for a, b in zip(natural, _saturated(flat, 1 / vc_image.SATURATION).getpixel((0, 0)))) <= 1
    assert max(abs(a - b) for a, b in zip(_on_paper(natural), SKIN[0])) <= 2
    # Other tapes ignore it
    assert _image(_preview(client, flat, label_size='62', image_mode='grayscale', image_colors='natural')).tobytes() == \
        _image(_preview(client, flat, label_size='62', image_mode='grayscale')).tobytes()


def test_a_preview_posted_to_the_webhook_prints_as_shown(tmp_path, monkeypatch):
    queued = []
    monkeypatch.setattr(routes.PrinterQueue, 'add_label_to_queue', lambda self, label, **kwargs: queued.append(label))
    monkeypatch.setattr(routes.PrinterQueue, 'process_queue', lambda self: '')
    client = make_client(tmp_path)
    client.application.config['WEBHOOK_PASSWORD'] = 'secret'
    shown = _image(_preview(client, _photo(), image_colors='natural'))
    response = client.post(WEBHOOK, json={'password': 'secret', 'printer': 'simulation', 'model': 'VC-500W', 'label_size': 'vc25',
                                          'images': [_png(shown)]})
    assert outcome(client, response) == ('printed', '')
    assert queued[0].generate().convert('RGB').tobytes() == shown.tobytes()


def test_a_code_keeps_its_colors(tmp_path):
    # Only an image is made weaker, a code drawn in its place is not
    client = make_client(tmp_path)
    form = {'print_type': 'qrcode_text', 'code_text': 'https://example.com', 'print_color': '#2563eb',
            'text': json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'Jam', 'size': '60', 'color': '#2563eb'}])}
    assert _image(_preview(client, **form, image_colors='natural')).tobytes() == _image(_preview(client, **form)).tobytes()


def _drawing() -> Image.Image:
    """A light wash on white."""
    image = Image.new('RGB', (300, 400), 'white')
    ImageDraw.Draw(image).ellipse((40, 40, 260, 360), fill=(240, 215, 190))
    return image


def test_natural_colors_get_no_stronger_contrast_offered(tmp_path):
    # Its button would make them vivid
    client = make_client(tmp_path)
    assert looks_faint(_drawing())
    assert _preview(client, _drawing()).headers.get('X-Image-Faint') == '1'
    assert _preview(client, _drawing(), image_colors='vivid').headers.get('X-Image-Faint') == '1'
    assert _preview(client, _drawing(), image_colors='natural').headers.get('X-Image-Faint') is None


@pytest.mark.parametrize('label_size, model', [('vc25', 'VC-500W'), ('62', 'QL-800')])
def test_other_image_colors_are_refused_on_every_tape(tmp_path, monkeypatch, label_size, model):
    monkeypatch.setattr(routes.PrinterQueue, 'process_queue', lambda self: '')
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['WEBHOOK_PASSWORD'] = 'secret'
    refused = {'success': False, 'message': REFUSED}
    form = {'label_size': label_size, 'high_res': '0', 'print_type': 'image', 'image_fit': '1', 'text': '[]',
            'printer': 'simulation', 'model': model}
    payload = {'password': 'secret', 'label_size': label_size, 'printer': 'simulation', 'model': model, 'images': [_png(_photo())]}
    for colors in ('bright', 'natrual', 'true'):
        for url in (PREVIEW, '/labeldesigner/api/print'):
            response = client.post(url, data=dict(form, image_colors=colors, image=_upload(_photo(), 'photo.png')))
            assert (response.status_code, response.get_json()) == (400, refused)
        response = client.post(SAVE_URL, json={**form, 'image_colors': colors, 'name': 'Photo', 'text': []})
        assert (response.status_code, response.get_json()) == (400, refused)
        response = client.post(WEBHOOK, json=dict(payload, image_colors=colors))
        assert (response.status_code, response.get_json()) == (400, refused)
    for colors in ('natural', 'vivid', '', ' ', 'Natural ', 'auto'):
        response = client.post(WEBHOOK, json=dict(payload, image_colors=colors))
        assert outcome(client, response) == ('printed', '')


def _printed(monkeypatch) -> list:
    """The images the VC-500W driver makes of the labels printed."""
    printed, label_image = [], vc_image.label_image

    def kept(label, label_size, mode, saturation):
        made = label_image(label, label_size, mode, saturation)
        if threading.current_thread().name.startswith(print_queue.WORKER_PREFIX):
            printed.append(made.tobytes())
        return made
    monkeypatch.setattr(vc_image, 'label_image', kept)
    return printed


@pytest.mark.parametrize('route', ['preview', 'print', 'webhook'])
def test_stronger_contrast_is_vivid(tmp_path, monkeypatch, route):
    # As the label designer shows it: Strong, whatever image_colors says
    printed = _printed(monkeypatch)
    client = make_client(tmp_path)
    client.application.config['WEBHOOK_PASSWORD'] = 'secret'
    form = {'label_size': 'vc25', 'high_res': '0', 'print_type': 'image', 'image_fit': '1', 'text': '[]',
            'printer': 'simulation', 'model': 'VC-500W'}

    def made(**colors):
        if route == 'preview':
            return _image(client.post(PREVIEW, data=dict(form, **colors, image=_upload(_photo(), 'photo.png')))).tobytes()
        if route == 'print':
            response = client.post('/labeldesigner/api/print', data=dict(form, **colors, image=_upload(_photo(), 'photo.png')))
        else:
            response = client.post(WEBHOOK, json={**form, **colors, 'password': 'secret', 'images': [_png(_photo())]})
        assert outcome(client, response) == ('printed', '')
        return printed[-1]
    strong = made(image_contrast='1', image_colors='vivid')
    assert made(image_contrast='1', image_colors='natural') == strong
    assert made(image_colors='natural') != made(image_colors='vivid')


@pytest.mark.parametrize('stored, loaded', [('Natural', 'natural'), ('natural ', 'natural'), (' NATURAL', 'natural'), ('natural', 'natural'),
                                            ('vivid', 'vivid'), ('bright', ''), (7, ''), (None, ''), ('', ''), (' Auto', '')])
def test_saved_labels_have_image_colors_as_the_label_designer_shows_them(tmp_path, monkeypatch, stored, loaded):
    # Written by hand: opened and printed by name alike, not refused
    monkeypatch.setattr(routes.PrinterQueue, 'process_queue', lambda self: '')
    client = make_client(tmp_path, empty_repo=True)
    repo = client.application.config['LABEL_REPOSITORY_DIR']
    _photo().save(f'{repo}/Photo.png')
    with open(f'{repo}/Photo.json', 'w', encoding='utf-8') as fh:
        json.dump({'title': 'Photo', 'label_size': 'vc25', 'print_type': 'image', 'image_fit': 1, 'text': [], 'image': 'Photo.png',
                   'image_colors': stored}, fh)
    assert client.get('/labeldesigner/api/repository/load', query_string={'name': 'Photo.json'}).get_json()['image_colors'] == loaded
    response = client.post('/labeldesigner/api/repository/print', json={'name': 'Photo.json', 'printer': 'simulation', 'model': 'VC-500W'})
    assert outcome(client, response) == ('printed', '')


@pytest.mark.parametrize('path', [PREVIEW, '/labeldesigner/api/print'])
def test_the_colors_of_a_request_are_worked_out_once(tmp_path, monkeypatch, path):
    checked, check = [], routes.check_image_colors
    monkeypatch.setattr(routes, 'check_image_colors', lambda value: checked.append(value) or check(value))
    monkeypatch.setattr(routes.PrinterQueue, 'process_queue', lambda self: '')
    client = make_client(tmp_path)
    form = {'label_size': 'vc25', 'high_res': '0', 'print_type': 'image', 'image_fit': '1', 'text': '[]', 'image_colors': 'natural',
            'printer': 'simulation', 'model': 'VC-500W', 'print_count': '3'}
    response = client.post(path, data=dict(form, image=_upload(_photo(), 'photo.png')))
    assert response.status_code == 200
    assert checked == ['natural']


@pytest.mark.parametrize('route', ['preview', 'print', 'webhook'])
def test_image_colors_in_any_case(tmp_path, monkeypatch, route):
    # As saved labels and the label designer read them, and saved so
    printed = _printed(monkeypatch)
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['WEBHOOK_PASSWORD'] = 'secret'
    form = {'label_size': 'vc25', 'high_res': '0', 'print_type': 'image', 'image_fit': '1', 'text': '[]',
            'printer': 'simulation', 'model': 'VC-500W'}

    def made(colors):
        if route == 'preview':
            return _image(client.post(PREVIEW, data=dict(form, image_colors=colors, image=_upload(_photo(), 'photo.png')))).tobytes()
        if route == 'print':
            response = client.post('/labeldesigner/api/print', data=dict(form, image_colors=colors, image=_upload(_photo(), 'photo.png')))
        else:
            response = client.post(WEBHOOK, json={**form, 'image_colors': colors, 'password': 'secret', 'images': [_png(_photo())]})
        assert outcome(client, response) == ('printed', '')
        return printed[-1]
    assert made('Natural ') == made(' NATURAL') == made('natural') != made('vivid') == made('Vivid')
    assert client.post(SAVE_URL, json={**form, 'image_colors': ' Natural', 'name': 'Photo', 'text': []}).status_code == 200
    assert client.get('/labeldesigner/api/repository/load', query_string={'name': 'Photo.json'}).get_json()['image_colors'] == 'natural'


def test_a_natural_webhook_job_left_at_a_restart_prints_as_before(tmp_path, monkeypatch):
    # Its picture is kept as given, its colors with its recipe
    printed = _printed(monkeypatch)
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    monkeypatch.setattr(print_queue, 'STOP_WAIT', 0.1)
    client = make_client(tmp_path, empty_repo=True)
    try:
        client.application.config['WEBHOOK_PASSWORD'] = 'secret'
        payload = {'password': 'secret', 'printer': 'simulation', 'model': 'VC-500W', 'label_size': 'vc25', 'image_colors': 'natural',
                   'images': [_png(_photo())]}
        assert outcome(client, client.post(WEBHOOK, json=payload)) == ('printed', '')
        print_queue.stop()
        job = client.post(WEBHOOK, json=payload).get_json()['job']
        print_queue.reset()
        print_store.close()
        make_client(tmp_path, empty_repo=True)
        assert print_queue.get(job).done.wait(10)
        assert len(printed) == 2 and printed[1] == printed[0]
    finally:
        print_store.close()
