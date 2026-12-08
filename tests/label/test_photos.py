"""Images left to the server on the tapes of the VC-500W: photos print in
natural colors, drawings, icons and text vivid, decided once for each image
and kept with the job."""

import base64
import io
import itertools
import json

import pytest
from PIL import Image, ImageDraw

import app.utils
from app.labeldesigner import print_store, routes
from app.labeldesigner.label import on_white
from app.utils import looked_at, looks_faint, looks_like_photo
from tests.helpers import _upload, make_client, outcome, photo_like

PREVIEW = '/labeldesigner/api/preview'
WEBHOOK = '/labeldesigner/api/webhook/print'
FORM = {'label_size': 'vc25', 'high_res': '0', 'print_type': 'image', 'image_fit': '1', 'text': '[]', 'printer': 'simulation', 'model': 'VC-500W'}


def _drawing() -> Image.Image:
    """A drawing on white paper: a few flat colors."""
    image = Image.new('RGB', (300, 200), 'white')
    draw = ImageDraw.Draw(image)
    draw.ellipse((40, 30, 260, 170), fill=(230, 60, 40), outline='black', width=6)
    draw.rectangle((120, 80, 180, 120), fill=(40, 120, 220))
    return image


def _shades(count: int) -> Image.Image:
    """count colors of 5 bits each, none near white, up to the edges, small
    enough to be looked at as it is."""
    colors = list(itertools.product(range(32, 224, 8), repeat=3))[:count]
    image = Image.new('RGB', (240, 200))
    image.putdata([colors[i % count] for i in range(240 * 200)])
    return image


def _white_edges(image: Image.Image, *sides: str) -> Image.Image:
    image = image.copy()
    draw, (w, h) = ImageDraw.Draw(image), image.size
    bands = {'top': (0, 0, w, 12), 'bottom': (0, h - 12, w, h), 'left': (0, 0, 12, h)}
    for side in sides:
        draw.rectangle(bands[side], fill='white')
    return image


def test_photos_are_told_from_drawings():
    assert looks_like_photo(photo_like())
    assert not looks_like_photo(_drawing())
    # More than 256 colors: of 256 a drawing, of 257 a photo
    assert not looks_like_photo(_shades(256)) and looks_like_photo(_shades(257))
    # Less than half its edges near white: white above, a photo; on three
    # sides, on paper
    assert looks_like_photo(_white_edges(photo_like(), 'top'))
    assert not looks_like_photo(_white_edges(photo_like(), 'top', 'bottom', 'left'))
    # In gray, cut out or on white paper, a drawing
    assert not looks_like_photo(photo_like().convert('L'))
    cut_out = Image.new('RGBA', (360, 260), (0, 0, 0, 0))
    cut_out.paste(photo_like(), (30, 30))
    assert not looks_like_photo(cut_out)


@pytest.mark.parametrize('size', [(300, 3), (3, 300), (1, 1), (2, 2)])
def test_thin_pictures_are_looked_at(tmp_path, size):
    # Too thin for a ring along the edges, all of it is edge
    for image in (photo_like(size), Image.new('RGB', size, 'white')):
        assert looks_like_photo(image) in (True, False)
    assert not looks_like_photo(Image.new('RGB', size, 'white'))
    client = make_client(tmp_path)
    assert _preview(client, photo_like(size)).status_code == 200


@pytest.mark.parametrize('size', [(600, 400), (400, 600), (1000, 3), (3, 1000), (257, 256), (300, 300), (100, 50)])
@pytest.mark.parametrize('mode', ['RGB', 'RGBA', 'P', 'L'])
def test_the_small_picture_is_the_thumbnail(size, mode):
    # Made without a copy of the whole picture, as Image.thumbnail() makes
    # it, but for its size rounded plainly
    image = photo_like(size).convert(mode)
    thumbnail = image.convert('RGBA') if mode == 'P' else image.copy()
    thumbnail.thumbnail((256, 256))
    small = looked_at(image)
    assert max(small.size) == min(256, max(size)) and all(abs(a - b) <= 1 for a, b in zip(small.size, thumbnail.size))
    if small.size == thumbnail.size:
        assert small.tobytes() == on_white(thumbnail).convert('RGB').tobytes()
    # Given the small picture, it is taken as it is
    assert looked_at(small) is small


def test_the_picture_looked_at_is_left_as_it_is():
    # Made small as a copy first, of any mode
    image = photo_like((600, 400))
    looks_like_photo(image), looks_faint(image)
    assert (image.size, image.mode) == ((600, 400), 'RGB')
    cut_out = Image.new('RGBA', (360, 260), (0, 0, 0, 0))
    cut_out.paste(photo_like(), (30, 30))
    assert not looks_like_photo(cut_out.convert('P')) and not looks_like_photo(cut_out.convert('LA'))
    assert looks_like_photo(photo_like().convert('P'))


def _png(image: Image.Image) -> str:
    out = io.BytesIO()
    image.save(out, 'PNG')
    return base64.b64encode(out.getvalue()).decode('ascii')


def _preview(client, image, **form):
    return client.post(PREVIEW, data=dict(FORM, **form, image=_upload(image, 'picture.png')))


@pytest.mark.parametrize('left', [{}, {'image_colors': ''}, {'image_colors': 'auto'}, {'image_colors': ' Auto'}])
def test_a_photo_left_to_the_server_prints_natural(tmp_path, left):
    client = make_client(tmp_path)
    photo, drawing = photo_like(), _drawing()
    shown = _preview(client, photo, **left)
    assert shown.headers['X-Image-Colors'] == 'natural'
    assert shown.data == _preview(client, photo, image_colors='natural').data
    shown = _preview(client, drawing, **left)
    assert shown.headers['X-Image-Colors'] == 'vivid'
    assert shown.data == _preview(client, drawing, image_colors='vivid').data


def test_a_choice_made_wins(tmp_path):
    client = make_client(tmp_path)
    photo = photo_like()
    assert _preview(client, photo, image_colors='vivid').headers['X-Image-Colors'] == 'vivid'
    assert _preview(client, _drawing(), image_colors='natural').headers['X-Image-Colors'] == 'natural'
    # Stronger contrast is vivid
    assert _preview(client, photo, image_contrast='1').headers['X-Image-Colors'] == 'vivid'
    # Told as chosen, never auto, of every tape that saturates
    for size in ('vc9', 'vc12', 'vc19', 'vc50'):
        assert _preview(client, photo, label_size=size, image_colors='auto').headers['X-Image-Colors'] == 'natural'


def _counted(monkeypatch) -> list:
    looked, look = [], app.utils.looks_like_photo
    monkeypatch.setattr(app.utils, 'looks_like_photo', lambda image: looked.append(image.size) or look(image))
    return looked


def test_other_tapes_never_look(tmp_path, monkeypatch):
    looked = _counted(monkeypatch)
    client = make_client(tmp_path)
    response = _preview(client, photo_like(), label_size='62', model='QL-800', image_mode='colored')
    assert response.status_code == 200 and 'X-Image-Colors' not in response.headers
    assert looked == []


def test_each_image_is_looked_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(routes.PrinterQueue, 'process_queue', lambda self: '')
    looked = _counted(monkeypatch)
    client = make_client(tmp_path)
    assert _preview(client, photo_like()).status_code == 200
    assert len(looked) == 1
    del looked[:]
    files = [(io.BytesIO(base64.b64decode(_png(image))), name) for image, name in ((photo_like(), 'a.png'), (_drawing(), 'b.png'))]
    response = client.post('/labeldesigner/api/print', data=dict(FORM, print_count='3', image=files), content_type='multipart/form-data')
    assert outcome(client, response) == ('printed', '')
    assert len(looked) == 2


def _sent(monkeypatch) -> list:
    """The labels the VC-500W driver makes, as made for it."""
    from app.labeldesigner.drivers.vc500w import image as vc_image
    made, label_image = [], vc_image.label_image
    monkeypatch.setattr(vc_image, 'label_image', lambda label, *args: made.append(label_image(label, *args).tobytes()) or label_image(label, *args))
    return made


@pytest.mark.parametrize('route', ['print', 'webhook'])
def test_the_choice_is_kept_with_the_job(tmp_path, monkeypatch, route):
    # Printed again from the labels printed, it is not decided again
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['WEBHOOK_PASSWORD'] = 'secret'
    sent = _sent(monkeypatch)
    try:
        if route == 'print':
            response = client.post('/labeldesigner/api/print', data=dict(FORM, image=_upload(photo_like(), 'photo.png')))
        else:
            response = client.post(WEBHOOK, json={**FORM, 'image_colors': 'auto', 'password': 'secret', 'images': [_png(photo_like())]})
        assert outcome(client, response) == ('printed', '')
        job = response.get_json()['job']
        assert print_store.entry(job)['image_colors'] == ['natural']
        printed = len(sent)
        monkeypatch.setattr(app.utils, 'looks_like_photo', lambda image: False)
        again = client.post(f'/labeldesigner/api/history/{job}/print', data={'printer': 'simulation', 'model': 'VC-500W'})
        assert outcome(client, again) == ('printed', '')
        assert print_store.entry(again.get_json()['job'])['image_colors'] == ['natural']
        # As natural, not as the photo looks to it now
        assert 0 < printed < len(sent) and len(set(sent)) == 1
    finally:
        print_store.close()


def test_a_preview_sent_to_the_webhook_prints_as_the_label(tmp_path, monkeypatch):
    # Left out there vivid: the preview of a photo in natural colors, up to
    # its edges, is not made weaker again
    sent = _sent(monkeypatch)
    client = make_client(tmp_path)
    client.application.config['WEBHOOK_PASSWORD'] = 'secret'
    photo, edges = photo_like(), {f'margin_{side}': '0' for side in ('top', 'bottom', 'left', 'right')}
    response = client.post('/labeldesigner/api/print', data=dict(FORM, **edges, image=_upload(photo, 'photo.png')))
    assert outcome(client, response) == ('printed', '')
    printed = set(sent)
    shown = Image.open(io.BytesIO(_preview(client, photo, **edges).data))
    assert looks_like_photo(shown)
    del sent[:]
    response = client.post(WEBHOOK, json={'password': 'secret', 'printer': 'simulation', 'model': 'VC-500W', 'label_size': 'vc25',
                                          'images': [_png(shown)]})
    assert outcome(client, response) == ('printed', '')
    assert len(printed) == 1 and set(sent) == printed


def test_a_photo_printed_without_saturation_is_decided_when_it_prints_again_with(tmp_path, monkeypatch):
    # On a QL printer nothing is decided, printed again on the tape of the
    # VC-500W it is
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    client = make_client(tmp_path, empty_repo=True)
    try:
        form = dict(FORM, label_size='62', model='QL-800', image_mode='colored')
        response = client.post('/labeldesigner/api/print', data=dict(form, image=_upload(photo_like(), 'photo.png')))
        assert outcome(client, response) == ('printed', '')
        job = response.get_json()['job']
        assert print_store.entry(job)['image_colors'] == ['auto']
        assert client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'demo_model': 'VC-500W', 'label_size': 'vc25'}).status_code == 200
        again = client.post(f'/labeldesigner/api/history/{job}/print', data={'printer': 'simulation'})
        assert outcome(client, again) == ('printed', '')
        kept = print_store.entry(again.get_json()['job'])
        assert (kept['printer']['label_size'], kept['image_colors']) == ('vc25', ['natural'])
    finally:
        print_store.close()


def test_a_mistyped_choice_of_a_saved_label_is_left_to_the_server(tmp_path, monkeypatch):
    # Written by hand as naturel: a photo prints natural by name
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    client = make_client(tmp_path, empty_repo=True)
    try:
        repo = client.application.config['LABEL_REPOSITORY_DIR']
        photo_like().save(f'{repo}/Face.png')
        with open(f'{repo}/Face.json', 'w', encoding='utf-8') as fh:
            json.dump({'title': 'Face', 'label_size': 'vc25', 'print_type': 'image', 'image_fit': 1, 'text': [], 'image': 'Face.png',
                       'image_colors': 'naturel'}, fh)
        assert client.get('/labeldesigner/api/repository/load', query_string={'name': 'Face.json'}).get_json()['image_colors'] == ''
        response = client.post('/labeldesigner/api/repository/print', json={'name': 'Face.json', 'printer': 'simulation', 'model': 'VC-500W'})
        assert outcome(client, response) == ('printed', '')
        assert print_store.entry(response.get_json()['job'])['image_colors'] == ['natural']
    finally:
        print_store.close()


def test_a_saved_label_without_a_choice_prints_a_photo_natural(tmp_path, monkeypatch):
    monkeypatch.setattr(routes.PrinterQueue, 'process_queue', lambda self: '')
    client = make_client(tmp_path, empty_repo=True)
    label = {'name': 'Face.json', 'label_size': 'vc25', 'print_type': 'image', 'image_fit': 1, 'text': [],
             'image_data': _png(photo_like()), 'image_mime': 'image/png'}
    assert client.post('/labeldesigner/api/repository/save', json=label).status_code == 200
    shown = client.get('/labeldesigner/api/repository/preview', query_string={'name': 'Face.json'})
    assert shown.headers['X-Image-Colors'] == 'natural'
    response = client.post('/labeldesigner/api/repository/print', json={'name': 'Face.json', 'printer': 'simulation', 'model': 'VC-500W'})
    assert outcome(client, response) == ('printed', '')


def _light_wash() -> Image.Image:
    """A watercolor scanned without margins: many light shades up to its edges."""
    return Image.merge('RGB', [Image.effect_noise((300, 200), 64).point(lambda v: 200 + v * 55 // 255) for _ in range(3)])


def _checked(monkeypatch) -> list:
    """What is worked out of the images looked at: a whole picture shrunk,
    whether it is a photo, whether it is faint."""
    looked = []
    for name, told in (('looked_at', 'shrunk'), ('looks_like_photo', 'photo'), ('looks_faint', 'faint')):
        def counted(image, real=getattr(app.utils, name), told=told):
            if told != 'shrunk' or max(image.size) > 256:
                looked.append(told)
            return real(image)
        monkeypatch.setattr(app.utils, name, counted)
    return looked


def test_a_light_wash_up_to_its_edges_is_vivid(tmp_path, monkeypatch):
    # Natural it would print fainter still, stronger contrast is offered as
    # before, of one small picture
    light = _light_wash().resize((600, 400))
    assert looks_like_photo(light) and looks_faint(light)
    looked = _checked(monkeypatch)
    client = make_client(tmp_path)
    shown = _preview(client, light)
    assert (shown.headers['X-Image-Colors'], shown.headers.get('X-Image-Faint')) == ('vivid', '1')
    assert looked == ['shrunk', 'photo', 'faint']
    del looked[:]
    shown = _preview(client, photo_like((600, 400)))
    assert (shown.headers['X-Image-Colors'], shown.headers.get('X-Image-Faint')) == ('natural', None)
    assert looked == ['shrunk', 'photo', 'faint']
    # Natural chosen, nothing to look at
    del looked[:]
    assert _preview(client, light, image_colors='natural').headers.get('X-Image-Faint') is None
    assert looked == []


def test_a_label_that_shows_no_image_is_not_looked_at(tmp_path, monkeypatch):
    # Text or a code alone, the image sent along is not drawn
    looked = _counted(monkeypatch)
    client = make_client(tmp_path)
    text = '[{"text": "Jam", "size": "40"}]'
    for print_type in ('text', 'qrcode_text'):
        shown = _preview(client, photo_like(), print_type=print_type, text=text, code_text='Jam')
        assert shown.status_code == 200 and 'X-Image-Colors' not in shown.headers
    monkeypatch.setattr(routes.PrinterQueue, 'process_queue', lambda self: '')
    response = client.post('/labeldesigner/api/print', data=dict(FORM, print_type='text', text=text, image=_upload(photo_like(), 'photo.png')))
    assert outcome(client, response) == ('printed', '')
    assert looked == []
