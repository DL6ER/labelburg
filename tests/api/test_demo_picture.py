"""Save picture: what a job printed on the demo printer, kept where its
request asks for it, as one picture to save, its labels or pages one below
the other."""
import io
import json
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from app.labeldesigner import print_store, printer, routes, sheets
from app.labeldesigner.drivers import DRIVERS
from app.labeldesigner.label_names import label_of
from tests.api.test_demo_printer import demo
from tests.helpers import EXAMPLE_FORMDATA, make_client, outcome, without_status

API = '/labeldesigner/api'
DEMO = {**EXAMPLE_FORMDATA, 'printer': 'simulation', 'model': 'QL-800', 'source': 'designer', 'picture': '1'}
B1 = {'printer': 'simulation', 'model': 'Niimbot/B1', 'label_size': 'niimbot15x8-2x3', 'source': 'designer', 'picture': '1',
      'text': json.dumps([{'font': 'DejaVu Sans,Book', 'text': '{{counter}}', 'size': '30', 'align': 'center'}])}
GAP = printer.PICTURE_GAP_COLOR


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path, empty_repo=True, model='QL-800')


@pytest.fixture
def kept(tmp_path, monkeypatch):
    """A server keeping the labels printed."""
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    yield make_client(tmp_path, empty_repo=True, model='QL-800')
    print_store.close()


def answered(client, data=DEMO, **values) -> dict:
    response = client.post(f'{API}/print', data={**data, **values})
    assert outcome(client, response) == ('printed', ''), response.get_json()
    return response.get_json()


def printed(client, data=DEMO, **values) -> str:
    answer = answered(client, data, **values)
    assert answer['picture'] is True
    return answer['job']


def picture(client, job: str):
    response = client.get(f'{API}/demo/{job}/picture.png')
    assert response.status_code == 200, response.get_json()
    assert response.mimetype == 'image/png'
    return Image.open(io.BytesIO(response.data)).convert('RGB'), response


def shown(client, data=DEMO, **values) -> Image.Image:
    """The label as the label designer shows it."""
    response = client.post(f'{API}/preview', data={**data, **values})
    assert response.status_code == 200, response.get_json()
    return Image.open(io.BytesIO(response.data)).convert('RGB')


def png_of(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def opened(pngs: list) -> list:
    return [Image.open(io.BytesIO(png)) for png in pngs]


def gone(client, job: str, message=printer.PICTURE_GONE):
    response = client.get(f'{API}/demo/{job}/picture.png')
    assert response.status_code == 404
    assert response.get_json() == {'success': False, 'message': message}


def test_a_label_printed_on_the_demo_printer_is_its_picture_in_full_size(client):
    image, _ = picture(client, printed(client))
    label = shown(client)
    assert image.size == label.size
    assert image.tobytes() == label.tobytes()


def test_the_copies_are_one_below_the_other_with_a_gap(client):
    image, _ = picture(client, printed(client, print_count='3'))
    label = shown(client)
    gap = printer.PICTURE_GAP
    assert image.size == (label.width, 3 * label.height + 2 * gap)
    for i in range(3):
        top = i * (label.height + gap)
        assert image.crop((0, top, label.width, top + label.height)).tobytes() == label.tobytes()
    assert [color for _, color in image.crop((0, label.height, label.width, label.height + gap)).getcolors()] == [GAP]


def test_a_label_turned_for_the_printer_is_upright(client):
    upright, _ = picture(client, printed(client))
    turned, _ = picture(client, printed(client, leaves_first='top'))
    assert turned.tobytes() == upright.tobytes()


def test_each_page_of_a_roll_of_several_labels_is_shown_as_a_page(client):
    # Eight copies of a 15 x 8 mm label, six to a page of 2 x 3
    image, _ = picture(client, printed(client, data=B1, print_count='8'))
    page = shown(client, data=B1)
    gap = printer.PICTURE_GAP
    assert page.size == (240, 192)
    assert image.size == (240, 2 * 192 + gap)
    # The first page full, the second one with two labels
    first, second = image.crop((0, 0, 240, 192)), image.crop((0, 192 + gap, 240, 2 * 192 + gap))
    assert first.tobytes() != second.tobytes()


class Made:
    """A label that makes an image of one gray, kept as label.Label keeps it."""
    turned = False

    def __init__(self, gray: int, size: tuple[int, int]):
        self.gray, self.size = gray, size

    def generate(self):
        image = Image.new('L', self.size, self.gray)
        if getattr(self, 'keep_generated', False):
            self.generated = self.shown = image
        return image


def test_each_page_is_the_one_printed_also_where_a_label_starts_one_page_and_fills_another(monkeypatch, tmp_path):
    monkeypatch.setattr(printer, 'SIMULATED_LABELS_DIR', str(tmp_path))
    monkeypatch.setattr(printer._Simulator, '__call__', lambda self, image, name: None)
    size = label_of('niimbot15x8-2x3')
    cell = sheets.piece(size).dots_printable
    basil, thyme = Made(0, cell), Made(128, cell)
    # Pages of 6: Basil x 6, Basil x 3 with Thyme x 3, Thyme x 6, as a driver prints them
    entries = [{'label': sheets.Sheet(size, labels)} for labels in ([basil] * 6, [basil] * 3 + [thyme] * 3, [thyme] * 6)]
    picturing = printer._Picturing(entries)
    for entry in entries:
        printer._Picturing.__call__(picturing, entry['label'].generate(), 'x')
    picturing.close()
    assert [image.size for image in opened(picturing.made)] == [size.dots_printable] * 3
    assert [sorted(color for _, color in image.getcolors()) for image in opened(picturing.made)] == [[0], [0, 128], [128]]


def test_the_picture_is_saved_under_the_title(client):
    _, response = picture(client, printed(client, title='Spice: jar/1'))
    assert response.headers['Content-Disposition'].startswith('attachment;')
    assert 'filename="Spice jar 1.png"' in response.headers['Content-Disposition']


@pytest.mark.parametrize('title, name', [('Zwiebeln & Grüße', 'Zwiebeln & Grüße.png'), ('  ..  ', 'Label.png'),
                                         ('a' * 100, 'a' * 80 + '.png'), ('Line\nbreak\ttab', 'Line break tab.png'),
                                         ('Shelf; kitchen', 'Shelf; kitchen.png'), ('a' * 78 + ' .b', 'a' * 78 + '.png')])
def test_a_title_is_a_file_name(title, name):
    assert routes._picture_name(title) == name


def test_none_is_kept_where_printed_labels_are_not_kept(client):
    kept = printed(client)
    assert client.post(f'{API}/settings/labels', data={'history': '0'}).status_code == 200
    answer = answered(client)
    assert 'picture' not in answer
    gone(client, answer['job'], print_store.NOT_KEPT)
    # Those kept went as well
    assert client.post(f'{API}/settings/labels', data={'history': '1'}).status_code == 200
    gone(client, kept)


@pytest.mark.parametrize('asked', [None, '0', 'yes'])
def test_only_jobs_that_ask_for_it_keep_one(client, asked):
    data = {key: value for key, value in DEMO.items() if key != 'picture'}
    answer = answered(client, data, **({'picture': asked} if asked else {}))
    assert 'picture' not in answer
    gone(client, answer['job'])


def test_a_label_printed_again_keeps_one_also_asked_in_json(kept):
    job = printed(kept)
    response = kept.post(f'{API}/history/{job}/print', json={'printer': 'simulation', 'picture': 1})
    assert outcome(kept, response) == ('printed', ''), response.get_json()
    assert response.get_json()['picture'] is True
    picture(kept, response.get_json()['job'])
    # Not a field of the label
    assert 'picture' not in kept.get(f'{API}/history/{job}/label').get_json()


def test_clearing_the_printed_labels_clears_their_pictures(kept):
    job = printed(kept)
    assert kept.post(f'{API}/history/clear').status_code == 200
    gone(kept, job)


@pytest.mark.parametrize('path, data', [('feed', {}), ('calibration/print', {'model': 'Niimbot/B1'})])
def test_a_feed_or_calibration_keeps_none(client, path, data):
    response = client.post(f'{API}/{path}', data={'printer': 'simulation', 'picture': '1', **data})
    assert response.status_code == 200, response.get_json()
    assert 'picture' not in response.get_json()


def test_pictures_cleared_while_a_job_is_queued_are_not_kept_for_it(client, monkeypatch):
    def keeping():
        printer.clear_demo_pictures(queued_too=True)
        return True
    monkeypatch.setattr(routes, '_keeping', keeping)
    answer = answered(client)
    gone(client, answer['job'])


def test_a_saved_label_printed_by_name_keeps_none(client):
    text = json.dumps([{'font': 'DejaVu Sans,Book', 'size': '40', 'text': 'Shelf'}])
    client.post(f'{API}/repository/save', json={'name': 'Shelf', 'label_size': '62', 'text': text})
    response = client.post(f'{API}/repository/print', json={'name': 'Shelf.json', 'printer': 'simulation', 'picture': 1})
    assert outcome(client, response) == ('printed', ''), response.get_json()
    assert 'picture' not in response.get_json()
    gone(client, response.get_json()['job'])


def test_none_is_served_where_printed_labels_are_not_kept(client, monkeypatch):
    job = printed(client)
    # E.g. the settings file changed by hand
    monkeypatch.setattr(routes, '_keeping', lambda: False)
    gone(client, job, print_store.NOT_KEPT)


def test_the_pictures_kept_stay_within_their_bytes_also_the_newest(client, monkeypatch):
    first, second = printed(client), printed(client)
    # Kept as the PNGs of its labels until it is asked for
    assert all(png.startswith(b'\x89PNG') for png in printer._demo_pictures[second].pngs)
    size = printer._demo_pictures[second].size
    monkeypatch.setattr(printer, 'MAX_DEMO_PICTURE_BYTES', size + 1)
    third = printed(client)
    gone(client, first)
    gone(client, second)
    picture(client, third)
    # One larger alone keeps none, and says so
    monkeypatch.setattr(printer, 'MAX_DEMO_PICTURE_BYTES', 1)
    gone(client, printed(client), printer.PICTURE_NOT_MADE)


def test_a_job_queued_before_printed_labels_stopped_being_kept_keeps_none():
    epoch = printer.demo_epoch()
    printer.clear_demo_pictures(queued_too=True)
    printer.keep_demo_picture('a' * 32, 'Jar', epoch, [png_of(Image.new('RGB', (4, 4)))])
    assert printer.demo_picture('a' * 32) is None
    printer.keep_demo_picture('a' * 32, 'Jar', printer.demo_epoch(), [png_of(Image.new('RGB', (4, 4)))])
    assert printer.demo_picture('a' * 32)[0] == 'Jar'


def test_a_job_queued_before_the_printed_labels_were_cleared_keeps_its_picture(kept):
    epoch = printer.demo_epoch()
    assert kept.post(f'{API}/history/clear').status_code == 200
    printer.keep_demo_picture('b' * 32, 'Jar', epoch, [png_of(Image.new('RGB', (4, 4)))])
    assert printer.demo_picture('b' * 32)[0] == 'Jar'


def test_the_picture_is_made_once_and_only_when_asked_for(client, monkeypatch):
    made, stack = [], printer.stacked
    monkeypatch.setattr(printer, 'stacked', lambda images, gray=False: made.append(len(images)) or stack(images, gray))
    job = printed(client, print_count='2')
    assert made == []
    first, _ = picture(client, job)
    second, _ = picture(client, job)
    assert made == [2] and first.tobytes() == second.tobytes()


def test_a_label_without_color_is_saved_in_gray(client):
    response = client.get(f'{API}/demo/{printed(client)}/picture.png')
    assert Image.open(io.BytesIO(response.data)).mode == 'L'


def test_a_label_in_color_is_saved_in_color(client):
    data = {**DEMO, 'model': 'VC-500W', 'label_size': 'vc25', 'text': json.dumps([{'text': 'Jar', 'size': '40', 'color': '#c00000'}])}
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'demo_model': 'VC-500W'}).status_code == 200
    response = client.get(f'{API}/demo/{printed(client, data)}/picture.png')
    assert Image.open(io.BytesIO(response.data)).mode == 'RGB'


def test_a_gray_picture_is_made_in_gray():
    image = printer.stacked([Image.new('L', (4, 2), 0), Image.new('1', (2, 2), 1)], gray=True)
    assert image.mode == 'L' and image.getpixel((0, 2)) == printer.PICTURE_GAP_COLOR[0]


def test_a_picture_cleared_while_it_is_made_is_not_given(client, monkeypatch):
    job, stack = printed(client), printer.stacked

    def clearing(images, gray=False):
        printer.clear_demo_pictures()
        return stack(images, gray)
    monkeypatch.setattr(printer, 'stacked', clearing)
    assert printer.demo_picture(job) is None


def test_a_picture_asked_for_twice_at_once_is_made_once(client, monkeypatch):
    job, stack, made, started, go = printed(client), printer.stacked, [], threading.Event(), threading.Event()

    def slow(images, gray=False):
        made.append(1)
        started.set()
        go.wait(5)
        return stack(images, gray)
    monkeypatch.setattr(printer, 'stacked', slow)
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(printer.demo_picture(job))) for _ in range(2)]
    threads[0].start()
    assert started.wait(5)
    threads[1].start()
    go.set()
    for thread in threads:
        thread.join(5)
    assert made == [1] and len(answers) == 2 and answers[0] == answers[1] and answers[0][1]


def test_only_the_labels_of_the_entry_that_printed_are_let_go(monkeypatch, tmp_path):
    monkeypatch.setattr(printer, 'SIMULATED_LABELS_DIR', str(tmp_path))
    monkeypatch.setattr(printer._Simulator, '__call__', lambda self, image, name: None)
    first, second = SimpleNamespace(), SimpleNamespace()
    picturing = printer._Picturing([{'label': first}, {'label': second}])
    first.generated = first.shown = Image.new('L', (4, 2))
    second.generated = 'not touched'
    picturing(first.shown, 'x')
    assert first.generated is None and second.generated == 'not touched'


def test_what_a_transparency_key_hides_is_white():
    image = Image.new('L', (4, 2), 0)
    image.info['transparency'] = 0
    assert printer.stacked([image]).getpixel((0, 0)) == (255, 255, 255)


def test_a_label_that_cannot_be_taken_prints_all_the_same(client, monkeypatch):
    def broken(self):
        raise IndexError
    monkeypatch.setattr(printer._Picturing, '_take', broken)
    response = client.post(f'{API}/print', data=DEMO)
    assert outcome(client, response) == ('printed', '')
    gone(client, response.get_json()['job'], printer.PICTURE_NOT_MADE)


def test_more_labels_kept_than_the_job_has_drop_the_picture(monkeypatch, tmp_path):
    monkeypatch.setattr(printer, 'SIMULATED_LABELS_DIR', str(tmp_path))
    monkeypatch.setattr(printer._Simulator, '__call__', lambda self, image, name: None)
    label = SimpleNamespace()
    picturing = printer._Picturing([{'label': label}])
    label.generated = label.shown = Image.new('L', (4, 2))
    picturing(label.shown, 'x')
    picturing(label.shown, 'y')
    assert picturing.failed
    other = SimpleNamespace()
    broken = printer._Picturing([{'label': other}])
    other.generated = other.shown = object()
    broken(None, 'x')
    assert broken.failed and other.keep_generated is False


def test_a_picture_kept_again_is_the_newest(monkeypatch):
    monkeypatch.setattr(printer, 'MAX_DEMO_PICTURES', 2)
    epoch, image = printer.demo_epoch(), png_of(Image.new('L', (4, 2)))
    for job in ('c' * 32, 'd' * 32, 'c' * 32, 'e' * 32):
        printer.keep_demo_picture(job, 'Jar', epoch, [image])
    assert printer.demo_picture('d' * 32) is None
    assert printer.demo_picture('c' * 32) and printer.demo_picture('e' * 32)


def test_the_request_to_keep_a_picture_is_not_kept_with_the_label(kept):
    job = printed(kept)
    assert 'picture' not in print_store.entry(job)['data']


DRIVEN = [driver.models[0] for driver in DRIVERS] + ['Other/Office']


@pytest.mark.parametrize('model', DRIVEN)
def test_every_label_of_every_kind_of_printer_is_in_the_picture(client, model):
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'demo_model': model}).status_code == 200
    size = demo(client)['tape']['id']
    data = {**DEMO, 'model': model, 'label_size': size}
    label = shown(client, data)
    image, _ = picture(client, printed(client, data, print_count='2'))
    pages = 1 if sheets.per_sheet(label_of(size)) > 1 else 2
    # A sheet of paper as it lies, as the printed labels show it
    width, height = sorted(label.size) if sheets.is_paper(label_of(size)) else label.size
    assert image.size == (width, pages * height + (pages - 1) * printer.PICTURE_GAP)


def test_the_newest_pictures_are_kept(client, monkeypatch):
    monkeypatch.setattr(printer, 'MAX_DEMO_PICTURES', 2)
    jobs = [printed(client) for _ in range(3)]
    gone(client, jobs[0])
    for job in jobs[1:]:
        picture(client, job)


def test_a_long_job_shows_its_first_labels(client, monkeypatch):
    monkeypatch.setattr(printer, 'MAX_PICTURE_LABELS', 2)
    image, _ = picture(client, printed(client, print_count='3'))
    label = shown(client)
    assert image.size == (label.width, 2 * label.height + printer.PICTURE_GAP)


def test_a_job_of_large_labels_shows_as_many_as_fit_and_at_least_one(client, monkeypatch):
    label = shown(client)
    monkeypatch.setattr(printer, 'MAX_PICTURE_PIXELS', label.width * (2 * label.height + printer.PICTURE_GAP))
    image, _ = picture(client, printed(client, print_count='3'))
    assert image.size == (label.width, 2 * label.height + printer.PICTURE_GAP)
    monkeypatch.setattr(printer, 'MAX_PICTURE_PIXELS', 1)
    image, _ = picture(client, printed(client, print_count='3'))
    assert image.size == label.size


def test_a_job_of_labels_of_several_widths_fits_its_picture_into_the_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(printer, 'SIMULATED_LABELS_DIR', str(tmp_path))
    monkeypatch.setattr(printer._Simulator, '__call__', lambda self, image, name: None)
    wide, tall = SimpleNamespace(), SimpleNamespace()
    # Each one alone is small, together their picture is 10 wide and 23 high
    monkeypatch.setattr(printer, 'MAX_PICTURE_PIXELS', 200)
    picturing = printer._Picturing([{'label': wide}, {'label': tall}])
    for label, size in ((wide, (10, 1)), (tall, (1, 10))):
        label.generated = label.shown = Image.new('L', size)
        printer._Picturing.__call__(picturing, label.shown, 'x')
    picturing.close()
    assert [image.size for image in opened(picturing.made)] == [(10, 1)]


def test_labels_are_let_go_as_they_print_and_put_back_as_they_were(monkeypatch, tmp_path):
    monkeypatch.setattr(printer, 'SIMULATED_LABELS_DIR', str(tmp_path))
    monkeypatch.setattr(printer._Simulator, '__call__', lambda self, image, name: None)
    kept, plain = SimpleNamespace(keep_generated=True), SimpleNamespace()
    picturing = printer._Picturing([{'label': kept}, {'label': plain}])
    assert kept.keep_generated is plain.keep_generated is True
    for label in (kept, plain):
        label.generated = label.shown = Image.new('L', (4, 2))
        printer._Picturing.__call__(picturing, label.shown, 'x')
        assert label.generated is label.shown is None
    picturing.close()
    assert len(picturing.made) == 2
    assert (kept.keep_generated, plain.keep_generated) == (True, False)


def test_a_picture_that_cannot_be_made_leaves_the_job_printed_and_says_so(client, monkeypatch):
    def broken(images, gray=False):
        raise MemoryError
    monkeypatch.setattr(printer, 'stacked', broken)
    response = client.post(f'{API}/print', data=DEMO)
    assert outcome(client, response) == ('printed', '')
    gone(client, response.get_json()['job'], printer.PICTURE_NOT_MADE)


def test_an_unknown_job_has_no_picture(client):
    gone(client, 'f' * 32)


def test_a_job_on_another_printer_has_no_picture(client, monkeypatch):
    client.application.config['ADD_PRINTERS'] = 'local'
    without_status(monkeypatch)
    monkeypatch.setattr(printer.PrinterQueue, 'process_queue', lambda self: '')
    answer = answered(client, {**DEMO, 'printer': 'tcp://192.168.1.60'})
    assert 'picture' not in answer
    gone(client, answer['job'])


def test_a_job_that_did_not_print_has_no_picture(client, monkeypatch):
    monkeypatch.setattr(printer.PrinterQueue, 'process_queue', lambda self: 'The printer is out of labels')
    response = client.post(f'{API}/print', data=DEMO)
    assert outcome(client, response)[0] == 'failed'
    gone(client, response.get_json()['job'])
