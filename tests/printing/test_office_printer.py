"""Office printers, "Office printer": sheets of labels printed as pages on a
fake IPP printer, where a print starts on a sheet and where it goes on,
lines to cut plain paper along, the offset of a printer and its test sheet,
and how a printer typed by its address becomes one."""
import base64
import errno
import io
import json
import random
import re
import struct
import threading
import time
import tracemalloc

import pytest
from PIL import Image

from app.labeldesigner import adding, ipp, print_queue, print_store, printer, printer_settings, refusals, routes, sheets, tape
from app.labeldesigner.drivers import ipp as other
from app.labeldesigner.drivers.brother import network
from app.labeldesigner.drivers.ipp import calibration, documents
from app.labeldesigner.label_names import SIZES
from tests.helpers import make_client, outcome, printing
from tests.printing.test_adding import connections, fake_printer, identity  # noqa: F401
from tests.printing.test_ipp import attribute, keywords, response
from tests.printing.test_other_printer import FakePrinter, pages, printer_attributes, values

API = '/labeldesigner/api'
BLACK = json.dumps([{'font': 'DejaVu Sans,Book', 'text': '{{counter}}', 'size': '40', 'inverted': True}])
OFFICE = 'Other/Office'


def integers(name: str, *numbers: int) -> bytes:
    return values(ipp.TAG_INTEGER, name, [struct.pack('>i', n) for n in numbers])


def office_attributes(resolutions=(300, 600), media=('iso_a4_210x297mm', 'na_letter_8.5x11in'), margins=(0, 423),
                      columns=('media-size', 'media-top-margin', 'media-bottom-margin', 'media-left-margin', 'media-right-margin'),
                      types=('sgray_8',), formats=('application/pdf', 'image/pwg-raster', 'image/urf')) -> bytes:
    """What an office laser printer answers: A4 and US Letter paper, its
    margins, media-col, 300 and 600 dpi."""
    told = printer_attributes(formats=formats, types=types, resolutions=resolutions, default=resolutions[-1], loaded=None,
                              name=b'HP LaserJet Pro M404dn', kinds=('document',), ready=media)[:-1]
    told += keywords('media-supported', *media) if media else b''
    told += keywords('media-col-supported', *columns) if columns else b''
    for side in ('top', 'bottom', 'left', 'right'):
        told += integers(f'media-{side}-margin-supported', *margins) if margins else b''
    return told + keywords('sides-supported', 'one-sided', 'two-sided-long-edge') + b'\x03'


@pytest.fixture
def laser(monkeypatch):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes())
    yield fake
    fake.close()


def client_of(tmp_path, fake: FakePrinter):
    return make_client(tmp_path, empty_repo=True, model=OFFICE, printer=fake.address)


def print_sheet(client, label_size='sheet-l7160', **data):
    response = client.post(f'{API}/print', data={'label_size': label_size, 'text': BLACK, **data})
    assert response.status_code == 200, response.get_json()
    return response


def printed(client, fake, label_size='sheet-l7160', **data) -> tuple[dict, list]:
    """The Print-Job of a print and its pages, header and rows."""
    assert outcome(client, print_sheet(client, label_size, **data)) == ('printed', '')
    [(job, document)] = fake.jobs()
    return job, pages(document)


def header(page) -> dict:
    head = page[0]
    number = lambda at: struct.unpack('>I', head[at:at + 4])[0]  # noqa: E731
    return {'dpi': number(276), 'points': (number(352), number(356)), 'dots': (number(372), number(376)),
            'pages': number(452), 'name': head[1732:1796].rstrip(b'\0').decode()}


def image(page) -> Image.Image:
    head, rows = page
    width = struct.unpack('>I', head[372:376])[0]
    return Image.frombytes('L', (width, len(rows)), b''.join(rows))


def inked(page: Image.Image, label: str = 'sheet-l7160') -> list[bool]:
    """Which labels of the page are printed on, in their order."""
    size = sheets.piece(SIZES[label]).dots_printable
    return [page.crop((x + 10, y + 10, x + size[0] - 10, y + size[1] - 10)).getextrema()[0] < 128
            for x, y in sheets.spots(SIZES[label], False)]


# --- The page ---------------------------------------------------------------------


def test_a4_sheet_is_a_page_of_a4(tmp_path, laser):
    job, [page] = printed(client_of(tmp_path, laser), laser, print_count=2)
    assert header(page) == {'dpi': 300, 'points': (595, 842), 'dots': (2480, 3508), 'pages': 1, 'name': 'iso_a4_210x297mm'}
    assert job['media-col'] == {'media-size': {'x-dimension': 21000, 'y-dimension': 29700}, 'media-bottom-margin': 423,
                                'media-left-margin': 423, 'media-right-margin': 423, 'media-top-margin': 423}
    assert (job['sides'], job['print-scaling'], job['document-format']) == ('one-sided', 'none', 'image/pwg-raster')
    assert 'media' not in job and 'media-type' not in str(job)
    assert inked(image(page)) == [True, True] + [False] * 19


def test_us_letter_sheet_is_a_page_of_us_letter(tmp_path, laser):
    job, [page] = printed(client_of(tmp_path, laser), laser, 'sheet-5160')
    assert header(page) == {'dpi': 300, 'points': (612, 792), 'dots': (2550, 3300), 'pages': 1, 'name': 'na_letter_8.5x11in'}
    assert job['media-col']['media-size'] == {'x-dimension': 21590, 'y-dimension': 27940}


def test_sheets_are_pages_of_one_document(tmp_path, laser):
    _, found = printed(client_of(tmp_path, laser), laser, print_count=50)
    assert [header(page)['pages'] for page in found] == [3, 3, 3]
    assert [sum(inked(image(page))) for page in found] == [21, 21, 8]


def test_labels_lie_where_the_catalog_puts_them(tmp_path, laser):
    client = client_of(tmp_path, laser)
    _, [page] = printed(client, laser, 'sheet-l7163')
    label = Image.open(io.BytesIO(client.post(f'{API}/preview', data={'label_size': 'sheet-l7163', 'text': BLACK, 'high_res': '0'}).data))
    # The label of 99.06 x 38.1 mm, 4.67 mm from the left and 15.15 from the top, within a dot
    x, y = 4.67 * 300 / 25.4, 15.15 * 300 / 25.4
    found = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
             if image(page).crop((round(x) + dx, round(y) + dy, round(x) + dx + label.width, round(y) + dy + label.height)).tobytes()
             == label.convert('L').tobytes()]
    assert label.size == (1170, 450) and found


def test_a_page_is_moved_by_the_offset_of_the_printer(tmp_path, laser):
    client = client_of(tmp_path, laser)
    first = image(printed(client, laser, 'sheet-l7163')[1][0]).point(lambda v: 255 if v < 128 else 0).getbbox()
    laser.requests.clear()
    assert client.post(f'{API}/calibration', data={'across': '1', 'along': '-0.5'}).status_code == 200
    moved = image(printed(client, laser, 'sheet-l7163')[1][0]).point(lambda v: 255 if v < 128 else 0).getbbox()
    # 1 mm is 12 dots at 300 dpi
    assert (moved[0] - first[0], moved[1] - first[1]) == (12, -6)


# Without margins only where the printer takes none: an inkjet prints such a
# page borderless, enlarged beyond the edges
@pytest.mark.parametrize('margins, told', [((0, 423), 423), ((0,), 0), ((423, 635), 423), ((), None)])
def test_margins_as_the_printer_takes_them(tmp_path, monkeypatch, margins, told):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes(margins=margins))
    try:
        job, _ = printed(client_of(tmp_path, fake), fake)
    finally:
        fake.close()
    assert job['media-col'].get('media-top-margin') == told
    assert ('media-left-margin' in job['media-col']) == (told is not None)


def test_page_by_its_name_without_media_col(tmp_path, monkeypatch):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes(columns=()))
    try:
        job, _ = printed(client_of(tmp_path, fake), fake)
    finally:
        fake.close()
    assert job['media'] == 'iso_a4_210x297mm' and 'media-col' not in job


def test_printer_of_600_dpi_only_gets_the_page_dot_by_dot(tmp_path, monkeypatch):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes(resolutions=(600,)))
    try:
        _, [page] = printed(client_of(tmp_path, fake), fake, 'sheet-l7163')
    finally:
        fake.close()
    assert header(page)['dpi'] == 600 and header(page)['dots'] == (4960, 7016) and header(page)['points'] == (595, 842)
    shown = image(page)
    half = shown.resize((2480, 3508), Image.Resampling.NEAREST)
    assert half.resize((4960, 7016), Image.Resampling.NEAREST).tobytes() == shown.tobytes()


def test_printer_of_other_resolutions_only_gets_the_page_scaled(tmp_path, monkeypatch):
    # e.g. an inkjet of 360 and 720 dpi
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    told = office_attributes(resolutions=(360, 720), formats=('image/pwg-raster',))
    assert other.office(ipp.decode_response(told)) == OFFICE
    fake = FakePrinter(told)
    try:
        _, [page] = printed(client_of(tmp_path, fake), fake)
    finally:
        fake.close()
    assert header(page)['dpi'] == 360 and header(page)['dots'] == (2976, 4210) and header(page)['points'] == (595, 842)
    assert inked(image(page).resize((2480, 3508)))[:2] == [True, False]


def test_the_pages_of_a_job_are_not_held_at_once(monkeypatch):
    # A page of A4 in gray takes about 9 MB: a job of many is made into the
    # request page by page
    monkeypatch.setattr(documents, 'SPOOLED', 4096, raising=False)
    noise = lambda i: Image.frombytes('L', (200, 150), random.Random(i).randbytes(30000))  # noqa: E731
    tracemalloc.start()
    try:
        [document] = documents.documents(documents.Format(documents.PWG_RASTER, 300, documents.SGRAY_8), other.Pages(120, noise), (21000, 29700))
        held = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert held < ipp.length(document) / 4


def test_printer_of_pdf_only_gets_a_pdf_of_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes(formats=('application/pdf',)))
    try:
        assert outcome(client_of(tmp_path, fake), print_sheet(client_of(tmp_path, fake))) == ('printed', '')
        [(job, document)] = fake.jobs()
    finally:
        fake.close()
    assert job['document-format'] == 'application/pdf' and document.startswith(b'%PDF')
    # A4 at 72 points to the inch
    assert re.search(rb'/MediaBox \[ ?0 0 595\.2 841\.92 ?\]', document)


def test_a4_is_not_sent_to_a_printer_of_letter_only(tmp_path, monkeypatch):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes(media=('na_letter_8.5x11in',)))
    try:
        client = client_of(tmp_path, fake)
        assert outcome(client, print_sheet(client)) == ('failed', 'The printer takes no A4 paper')
        assert not fake.jobs()
    finally:
        fake.close()
    assert refusals.message(ValueError('The printer takes no US Letter paper'), '') == 'The printer takes no US Letter paper'


def test_one_side_of_the_paper_even_where_both_are_the_default(tmp_path, laser):
    job, _ = printed(client_of(tmp_path, laser), laser)
    assert job['sides'] == 'one-sided'


def test_a_page_takes_its_length_at_the_speed_of_an_office_printer():
    assert other.DRIVER.print_speed(OFFICE, False, False) == (other.OFFICE_SPEED, other.OFFICE_BESIDES)
    job = other.Job(SIZES['sheet-l7160'], [Image.new('L', (2480, 3508), 255)] * 2)
    assert other.DRIVER.label_lengths(job) == [pytest.approx(297, abs=0.1)] * 2


# --- Where a print starts on a sheet ------------------------------------------------


def test_a_print_starts_at_the_label_asked_for(tmp_path, laser):
    _, found = printed(client_of(tmp_path, laser), laser, print_count=5, sheet_start=20)
    assert [inked(image(page)) for page in found] == [[False] * 19 + [True, True], [True] * 3 + [False] * 18]


def test_counters_go_on_from_sheet_to_sheet(tmp_path, laser):
    _, found = printed(client_of(tmp_path, laser), laser, print_count=4, sheet_start=20)
    shown = [image(page) for page in found]
    cells = [page.crop((x, y, x + 750, y + 450)).tobytes() for page, spots in zip(shown, ([19, 20], [0, 1]))
             for x, y in [sheets.spots(SIZES['sheet-l7160'], False)[i] for i in spots]]
    assert len(set(cells)) == 4


@pytest.mark.parametrize('start', ['0', '22', 'abc', '2.5'])
def test_start_off_the_sheet_is_refused(tmp_path, laser, start):
    response = client_of(tmp_path, laser).post(f'{API}/print', data={'label_size': 'sheet-l7160', 'text': BLACK, 'sheet_start': start})
    assert (response.status_code, response.get_json()['message']) == (400, 'sheet_start must be 1 to 21 or next')


def test_start_messages_are_listed():
    for per in {sheets.per_sheet(size) for size in other.SHEETS}:
        message = f'sheet_start must be 1 to {per} or next'
        assert refusals.message(ValueError(message), '') == message


def test_where_a_sheet_goes_on_is_kept_for_the_printer_and_sheet(tmp_path, laser):
    client = client_of(tmp_path, laser)
    printed(client, laser, print_count=5, sheet_start=20)
    settings = client.get(f'{API}/settings').get_json()
    assert settings['continue_at'] == {'sheet-l7160': 4}
    laser.requests.clear()
    _, [page] = printed(client, laser, print_count=2, sheet_start='next')
    assert inked(image(page)) == [False] * 3 + [True, True] + [False] * 16
    assert client.get(f'{API}/settings').get_json()['continue_at'] == {'sheet-l7160': 6}
    # Without a start a print takes a new sheet, one that ends a sheet leaves none partly used
    laser.requests.clear()
    printed(client, laser, print_count=21)
    assert 'continue_at' not in client.get(f'{API}/settings').get_json()


def test_next_without_a_sheet_partly_used_starts_a_new_one(tmp_path, laser):
    _, [page] = printed(client_of(tmp_path, laser), laser, print_count=1, sheet_start='next')
    assert inked(image(page))[0]


def test_a_print_that_fails_keeps_where_the_sheet_goes_on(tmp_path, laser):
    client = client_of(tmp_path, laser)
    printed(client, laser, print_count=3)
    laser.refusal = 0x0400
    assert outcome(client, print_sheet(client, print_count=5, sheet_start='next'))[0] == 'failed'
    assert client.get(f'{API}/settings').get_json()['continue_at'] == {'sheet-l7160': 4}


def test_where_a_sheet_goes_on_is_kept_until_it_can_be_saved(tmp_path, laser, monkeypatch):
    # e.g. while the settings cannot be written: the next print takes no label
    # used before
    client = client_of(tmp_path, laser)
    write, failing = routes._write_atomically, [True]

    def written(path, data):
        if failing[0] and path.endswith(printer_settings.FILE):
            raise OSError(errno.ENOSPC, 'No space left on device')
        write(path, data)
    monkeypatch.setattr(routes, '_write_atomically', written)
    printed(client, laser, print_count=2)
    failing[0] = False
    laser.requests.clear()
    _, [page] = printed(client, laser, print_count=2, sheet_start='next')
    assert inked(image(page)) == [False] * 2 + [True, True] + [False] * 17
    assert client.get(f'{API}/settings').get_json()['continue_at'] == {'sheet-l7160': 5}


def failing_sheets(monkeypatch) -> list:
    """Where sheets go on cannot be written while failing[0] is true."""
    write, failing = routes._write_atomically, [True]

    def written(path, data):
        if failing[0] and b'continue_at' in data:
            raise OSError(errno.ENOSPC, 'No space left on device')
        write(path, data)
    monkeypatch.setattr(routes, '_write_atomically', written)
    return failing


def kept_on_disk(tmp_path) -> dict:
    return json.loads((tmp_path / 'label_repo' / printer_settings.FILE).read_text(encoding='utf-8'))


def test_where_a_sheet_goes_on_not_saved_is_saved_at_the_next_status(tmp_path, laser, monkeypatch):
    client = client_of(tmp_path, laser)
    failing = failing_sheets(monkeypatch)
    printed(client, laser, print_count=2)
    failing[0] = False
    client.get(f'{API}/printer_status')
    assert kept_on_disk(tmp_path)['printers'][laser.address]['continue_at'] == {'sheet-l7160': 3}
    assert routes._GOES_ON_AT == {}


def test_where_a_sheet_goes_on_not_saved_is_saved_with_the_next_job(tmp_path, laser, monkeypatch):
    client = client_of(tmp_path, laser)
    failing = failing_sheets(monkeypatch)
    printed(client, laser, print_count=2)
    failing[0] = False
    laser.requests.clear()
    printed(client, laser, 'sheet-l7163', print_count=1, sheet_start=1)
    assert kept_on_disk(tmp_path)['printers'][laser.address]['continue_at'] == {'sheet-l7160': 3, 'sheet-l7163': 2}
    assert routes._GOES_ON_AT == {}


def test_where_a_sheet_goes_on_not_saved_goes_with_its_printer(tmp_path, laser, monkeypatch):
    client = make_client(tmp_path, empty_repo=True)
    failing_sheets(monkeypatch)
    assert client.post(f'{API}/printers/add', json={'address': laser.address}).get_json()['printer']['model'] == OFFICE
    assert outcome(client, print_sheet(client, printer=laser.address, print_count=2)) == ('printed', '')
    assert client.post(f'{API}/printers/remove', json={'printer': laser.address}).status_code == 200
    client.post(f'{API}/printers/add', json={'address': laser.address})
    [state] = [state for state in client.get(f'{API}/printer_status').get_json()['printers'] if state['path'] == laser.address]
    assert 'continue_at' not in state['settings']


def test_a_job_that_starts_where_asked_reads_no_settings_for_it(tmp_path, laser, monkeypatch):
    # Only one that goes on where the sheet does
    client = client_of(tmp_path, laser)
    reads, read = [], routes._settings_read
    monkeypatch.setattr(routes, '_settings_read', lambda *a: reads.append(printing()) or read(*a))
    printed(client, laser, print_count=2, sheet_start=1)
    assert not any(reads)
    laser.requests.clear()
    printed(client, laser, print_count=2, sheet_start='next')
    assert any(reads)


class Owned:
    """A lock that tells which thread holds it."""

    def __init__(self):
        self.lock, self.owner = threading.Lock(), None

    def __enter__(self):
        self.lock.acquire()
        self.owner = threading.get_ident()

    def __exit__(self, *raised):
        self.owner = None
        self.lock.release()


def test_the_settings_are_read_outside_the_lock_of_the_sheets(tmp_path, laser, monkeypatch):
    # A status and a print would wait for the file meanwhile
    lock, held, kept = Owned(), [], routes._kept_settings
    monkeypatch.setattr(routes, '_GOING_ON', lock)
    monkeypatch.setattr(routes, '_kept_settings', lambda *a, **k: held.append(lock.owner == threading.get_ident()) or kept(*a, **k))
    client = client_of(tmp_path, laser)
    printed(client, laser, print_count=2)
    laser.requests.clear()
    printed(client, laser, print_count=2, sheet_start='next')
    client.get(f'{API}/printer_status')
    assert held and not any(held)


def looked_up(monkeypatch) -> list:
    """Each printer looked up by a request."""
    found = []
    for name in ('_resolved_printer', '_printer', '_known_printers'):
        real = getattr(routes, name)
        monkeypatch.setattr(routes, name, lambda *a, real=real, name=name, **k: found.append(name) or real(*a, **k))
    return found


@pytest.mark.parametrize('label_size', ['sheet-l7160', 'sheet-a4'])
def test_a_sheet_preview_asks_for_its_printer_only_where_it_needs_it(tmp_path, laser, monkeypatch, label_size):
    # For the lines to cut along set for it on the whole sheet, or where its
    # sheet goes on; a sheet of one label has none
    client = client_of(tmp_path, laser)
    found = looked_up(monkeypatch)
    data = {'label_size': label_size, 'high_res': '0', 'text': BLACK}
    # As the label designer asks: the label alone
    for more in ({'sheet_start': '1'}, {'whole_sheet': '0'}, {'whole_sheet': '1', 'cut_lines': '1'}):
        assert client.post(f'{API}/preview', data={**data, **more}).status_code == 200
    assert found == []
    assert client.post(f'{API}/preview', data={**data, 'whole_sheet': '1'}).status_code == 200
    assert bool(found) == (label_size == 'sheet-l7160')


def test_one_whole_sheet_is_more_than_print_max_count(tmp_path, laser):
    client = client_of(tmp_path, laser)
    client.application.config['PRINT_MAX_COUNT'] = 100
    _, [page] = printed(client, laser, 'sheet-l4731rev', print_count=189, text=json.dumps([]))
    assert header(page)['pages'] == 1
    too_many = client.post(f'{API}/print', data={'label_size': 'sheet-l4731rev', 'text': BLACK, 'print_count': 190})
    assert too_many.get_json()['message'] == 'print_count must not exceed 189'


# --- Plain paper ------------------------------------------------------------------


def test_plain_paper_gets_lines_to_cut_along(tmp_path, laser):
    client = client_of(tmp_path, laser)
    assert client.post(f'{API}/settings', data={'cut_lines': '1'}).status_code == 200
    _, [page] = printed(client, laser, 'sheet-3474', print_count=1, text=json.dumps([]))
    shown = image(page)
    # Around the second label, 70 mm from the left, nothing printed on it
    x = round(70 * 300 / 25.4)
    assert shown.getpixel((x, 200)) == sheets.CUT_GRAY and shown.getpixel((x + 5, 200)) == 255
    laser.requests.clear()
    _, [page] = printed(client, laser, 'sheet-3474', print_count=1, text=json.dumps([]), cut_lines=0)
    assert image(page).getextrema() == (255, 255)


def test_cut_lines_of_black_dots_only_are_dotted(tmp_path, monkeypatch):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes(types=('black_1',)))
    try:
        _, [page] = printed(client_of(tmp_path, fake), fake, 'sheet-3474', text=json.dumps([]), cut_lines=1)
    finally:
        fake.close()
    head, rows = page
    x = round(70 * 300 / 25.4)
    column = [rows[y][x // 8] >> (7 - x % 8) & 1 for y in range(100, 300)]
    assert 0 < sum(column) < len(column)


def test_simulator_keeps_each_page(tmp_path, monkeypatch):
    shots = []
    monkeypatch.setattr(printer._Simulator, '__call__', lambda self, image, name: shots.append((name, image)))
    client = make_client(tmp_path, empty_repo=True)
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'demo_model': OFFICE}).status_code == 200
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'label_size': 'sheet-l7160'}).status_code == 200
    response = client.post(f'{API}/print', data={'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160',
                                                 'text': BLACK, 'print_count': 22, 'cut_lines': 1})
    assert outcome(client, response) == ('printed', '')
    assert [(name, shot.size, shot.mode) for name, shot in shots] == [('sheet_0', (2480, 3508), 'L'), ('sheet_1', (2480, 3508), 'L')]
    assert shots[1][1].histogram()[sheets.CUT_GRAY]


# --- Calibration ------------------------------------------------------------------


def test_office_printer_is_calibrated_with_a_test_sheet(tmp_path, laser):
    client = client_of(tmp_path, laser)
    assert client.get(f'{API}/calibration', query_string={'label_size': 'sheet-l7160'}).get_json() == {
        'across': 0.0, 'along': 0.0, 'roll': None, 'kind': 'sheet'}
    # Read where the cuts cross the scales: the labels are moved by that
    answer = client.post(f'{API}/calibration', data={'read_across': '-1', 'read_along': '0.5'}).get_json()
    assert answer['calibration'] == {'across': -1.0, 'along': 0.5, 'roll': None}
    answer = client.post(f'{API}/calibration', data={'read_across': '-0.5', 'read_along': '0'}).get_json()
    assert answer['calibration']['across'] == -1.5


@pytest.mark.parametrize('reading', ['3.5', '0.1', 'x'])
def test_readings_off_the_scale_are_refused(tmp_path, laser, reading):
    answer = client_of(tmp_path, laser).post(f'{API}/calibration', data={'read_across': reading})
    assert (answer.status_code, answer.get_json()['message']) == (400, printer_settings.CALIBRATION_MESSAGE)


def test_test_sheet_has_its_zero_ticks_on_the_cuts():
    label = SIZES['sheet-l7160']
    page = calibration.test_sheet(label)
    dots = 300 / 25.4
    across, row, column, down = calibration.cuts(label)
    assert (across, down) == (7.23 + 63.5, 15.15 + 38.1)
    # The thick zero tick of each scale, on the cut
    x, y = round(across * dots), round(row * dots)
    assert page.crop((x - 1, y - 20, x + 2, y)).getextrema()[1] == 0
    x, y = round(column * dots), round(down * dots)
    assert page.crop((x, y - 1, x + 20, y + 2)).getextrema()[0] == 0


def test_a_sheet_of_one_column_is_read_at_its_edges():
    assert calibration.cuts(SIZES['sheet-l7168'])[0] == 5.2 and calibration.cuts(SIZES['sheet-l7168'])[3] == 4.97 + 143.53


def test_test_sheet_is_printed_on_the_sheet_moved_as_set(tmp_path, laser):
    client = client_of(tmp_path, laser)
    response = client.post(f'{API}/calibration/print', data={'label_size': 'sheet-l7160', 'across': '1'})
    assert outcome(client, response) == ('printed', '')
    [(job, document)] = laser.jobs()
    [page] = pages(document)
    shown = image(page)
    expected = calibration.test_sheet(SIZES['sheet-l7160'])
    assert shown.point(lambda v: 255 if v < 128 else 0).getbbox()[0] == expected.point(lambda v: 255 if v < 128 else 0).getbbox()[0] + 12


@pytest.mark.parametrize('label_size, kind', [('sheet-l7160', 'sheet'), ('sheet-a4', ''), ('sheet-l7167', ''), ('sheet-5165', '')])
def test_a_sheet_of_one_label_is_not_calibrated(tmp_path, laser, label_size, kind):
    # It has no cut between labels for the scales of a test sheet to cross
    client = client_of(tmp_path, laser)
    # The answer of the setting tells it as the status does
    answer = client.post(f'{API}/settings', data={'label_size': label_size})
    assert (answer.status_code, answer.get_json()['calibration_kind']) == (200, kind)
    [state] = [state for state in client.get(f'{API}/printer_status').get_json()['printers'] if state['path'] == laser.address]
    assert state['calibration_kind'] == kind
    # Asked for, it tells why, for the label designer to show
    told = client.get(f'{API}/calibration', query_string={'label_size': label_size}).get_json()
    assert (told['kind'], told.get('message')) == (kind, None if kind else printer_settings.NO_LABEL_CALIBRATION)
    if not kind:
        answer = client.post(f'{API}/calibration/print', data={'label_size': label_size})
        assert (answer.status_code, answer.get_json()['message']) == (400, printer_settings.NO_LABEL_CALIBRATION)
        assert not laser.jobs()


@pytest.mark.parametrize('label_size', ['sheet-5160', 'sheet-l7163'])
def test_example_of_the_test_sheet_is_of_the_sheet_in_the_printer(tmp_path, laser, label_size):
    client = client_of(tmp_path, laser)
    assert client.post(f'{API}/settings', data={'label_size': label_size}).status_code == 200
    shown = client.get(f'{API}/calibration/example.png', query_string={'kind': 'sheet'}).data
    assert shown == calibration.example(SIZES[label_size]) != calibration.example(SIZES['sheet-l7160'])
    asked = client.get(f'{API}/calibration/example.png', query_string={'kind': 'sheet', 'label_size': 'sheet-l7160'}).data
    assert asked == calibration.example(SIZES['sheet-l7160'])


def test_example_of_a_sheet_of_one_column_is_white_past_the_page():
    # Its scale across crosses the left edge of the labels, 5.2 mm in
    shown = Image.open(io.BytesIO(calibration.example(SIZES['sheet-l7168']))).convert('L')
    assert shown.crop((0, 0, 4, shown.height)).getextrema()[0] > 128


def test_example_of_the_test_sheet_is_of_the_sheet_it_prints_on(tmp_path, laser, monkeypatch):
    # Where the request names none, as the test sheet printed
    client = client_of(tmp_path, laser)
    assert client.post(f'{API}/settings', data={'label_size': 'sheet-5160'}).status_code == 200
    jobs, job = [], other.Ipp.calibration_job
    monkeypatch.setattr(other.Ipp, 'calibration_job', lambda self, queue: jobs.append(queue.label_size) or job(self, queue))
    assert outcome(client, client.post(f'{API}/calibration/print', data={})) == ('printed', '')
    shown = client.get(f'{API}/calibration/example.png', query_string={'kind': 'sheet'}).data
    assert jobs and shown == calibration.example(SIZES[jobs[0]])


def test_example_for_a_printer_of_no_sheets_reads_no_settings(tmp_path, monkeypatch):
    client = make_client(tmp_path, empty_repo=True)
    reads, read = [], routes._settings_of
    monkeypatch.setattr(routes, '_settings_of', lambda *a: reads.append(a) or read(*a))
    answer = client.get(f'{API}/calibration/example.png', query_string={'printer': 'simulation', 'model': 'Niimbot/B1', 'kind': 'narrow'})
    assert answer.status_code == 200 and reads == []


def test_example_of_the_test_sheet(tmp_path, laser):
    client = client_of(tmp_path, laser)
    response = client.get(f'{API}/calibration/example.png', query_string={'kind': 'sheet'})
    assert response.status_code == 200 and Image.open(io.BytesIO(response.data)).size[0] > 300
    refused = client.get(f'{API}/calibration/example.png', query_string={'kind': 'narrow'})
    assert refused.get_json()['message'] == calibration.KIND_MESSAGE


# --- Adding -----------------------------------------------------------------------


def test_office_printer_by_its_host_is_an_office_printer(fake_printer):  # noqa: F811
    fake_printer['body'] = office_attributes()[:-1] + attribute(0x41, 'printer-device-id', b'MFG:HP;MDL:LaserJet;') + b'\x03'
    found = adding.identify('tcp://127.0.0.1', 'local')
    assert (found['model'], found['address']) == (OFFICE, f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print')
    assert found['state']['paper_margin'] == 4.23


def test_office_printer_given_on_ipp_is_an_office_printer(fake_printer):  # noqa: F811
    fake_printer['body'] = office_attributes()
    assert adding.identify(f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print', 'local')['model'] == OFFICE


def test_printer_of_labels_stays_another_printer(fake_printer):  # noqa: F811
    # Labels told besides A4, e.g. a queue of CUPS for a label printer
    fake_printer['body'] = printer_attributes(kinds=('label',), ready=('iso_a4_210x297mm',))
    assert adding.identify('tcp://127.0.0.1', 'local')['model'] == 'Other/IPP-203'


def member(name: str, tag: int, value: bytes) -> bytes:
    """A member of a collection of IPP."""
    return attribute(ipp.TAG_MEMBER_NAME, '', name.encode()) + attribute(tag, '', value)


def collection(name: str, *members: bytes) -> bytes:
    """A collection of IPP of the members, named where it is an attribute."""
    return attribute(ipp.TAG_BEGIN_COLLECTION, name, b'') + b''.join(members) + attribute(ipp.TAG_END_COLLECTION, '', b'')


def paper_by_size(x: int, y: int, *more: bytes) -> bytes:
    """media-col-ready as the Brother MFC-L3760CDW tells the paper in its
    tray: by its size and margins, without a name, and no media-ready, with
    the more members."""
    size = member('x-dimension', ipp.TAG_INTEGER, struct.pack('>i', x)) + member('y-dimension', ipp.TAG_INTEGER, struct.pack('>i', y))
    margins = b''.join(member(f'media-{side}-margin', ipp.TAG_INTEGER, struct.pack('>i', 432)) for side in ('bottom', 'left', 'right', 'top'))
    return collection('media-col-ready', attribute(ipp.TAG_MEMBER_NAME, '', b'media-size') + collection('', size),
                      margins, member('media-source', ipp.TAG_KEYWORD, b'main'), *more)


@pytest.mark.parametrize('x, y, model', [(21000, 29700, OFFICE), (29700, 21000, OFFICE), (21590, 27940, OFFICE), (21540, 27990, OFFICE),
                                         (6200, 10000, 'Other/IPP')])
def test_office_printer_that_tells_its_paper_by_size_alone(fake_printer, x, y, model):  # noqa: F811
    # A4 or US Letter either way round, and not a label of the same answer
    fake_printer['body'] = office_attributes(media=())[:-1] + paper_by_size(x, y) + b'\x03'
    assert adding.identify(f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print', 'local')['model'] == model


def mfc_l3760cdw(paper_type: str = '') -> bytes:
    """What a Brother MFC-L3760CDW answers when it is added: label among its
    kinds, as it takes sheets of labels, A4 loaded, named in media-ready and
    told by its size alone in media-col-ready, of the paper type set for its
    tray where one is."""
    feed = collection('', member('media-source-feed-direction', ipp.TAG_KEYWORD, b'short-edge-first'),
                      member('media-source-feed-orientation', ipp.TAG_ENUM, struct.pack('>i', 3)))
    paper = paper_by_size(21000, 29700, member('media-auto-dimension', ipp.TAG_BOOLEAN, b'\x00'),
                          attribute(ipp.TAG_MEMBER_NAME, '', b'media-source-properties') + feed,
                          member('media-type', ipp.TAG_KEYWORD, paper_type.encode()) if paper_type else b'')
    told = printer_attributes(formats=('application/octet-stream', 'image/urf', 'image/jpeg', 'image/pwg-raster', 'application/pdf'),
                              types=('sgray_8', 'srgb_8'), resolutions=(600,), default=600, loaded=None, name=b'Brother MFC-L3760CDW series',
                              kinds=('document', 'envelope', 'label', 'postcard'), ready=('iso_a4_210x297mm',))[:-1]
    return told + paper + keywords('media-supported', 'iso_a4_210x297mm', 'na_letter_8.5x11in', 'na_legal_8.5x14in', 'iso_a5_148x210mm',
                                   'iso_a6_105x148mm', 'na_index-4x6_4x6in') + b'\x03'


@pytest.mark.parametrize('paper_type', ['', 'labels'])
@pytest.mark.parametrize('on_ipp', [True, False])
def test_office_printer_that_also_takes_labels_is_an_office_printer(fake_printer, on_ipp, paper_type):  # noqa: F811
    # Given on IPP, or by its address alone; a sheet of labels in its tray is
    # no roll of labels
    fake_printer['body'] = mfc_l3760cdw(paper_type)
    address = f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print' if on_ipp else 'tcp://127.0.0.1'
    found = adding.identify(address, 'local')
    assert found['model'] == OFFICE and found['state']['media_width'] is None


@pytest.mark.parametrize('on_ipp', [True, False])
def test_label_printer_that_also_prints_documents_stays_a_label_printer(fake_printer, on_ipp):  # noqa: F811
    # Its labels told by their size alone, A4 among its paper
    fake_printer['body'] = printer_attributes(loaded=None, kinds=('document', 'label'))[:-1] + paper_by_size(6200, 10000) \
        + keywords('media-supported', 'iso_a4_210x297mm', 'custom_62x100mm_62x100mm') + b'\x03'
    address = f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print' if on_ipp else 'tcp://127.0.0.1'
    found = adding.identify(address, 'local')
    assert found['model'] == other.LABEL_MODELS[1] and found['state']['media_width'] is None


def test_label_printer_of_labels_of_a4_stays_a_label_printer(fake_printer):  # noqa: F811
    fake_printer['body'] = printer_attributes(loaded=None, kinds=('label',), resolutions=(300, 600), default=600, ready=('iso_a4_210x297mm',))
    assert adding.identify(f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print', 'local')['model'] == other.LABEL_MODELS[0]


@pytest.mark.parametrize('on_ipp', [True, False])
def test_office_printer_that_tells_its_tray_without_paper_goes_by_the_paper_it_takes(fake_printer, on_ipp):  # noqa: F811
    tray = collection('media-col-ready', member('media-source', ipp.TAG_KEYWORD, b'main'), member('media-type', ipp.TAG_KEYWORD, b'stationery'))
    fake_printer['body'] = office_attributes(media=())[:-1] + tray + keywords('media-supported', 'iso_a4_210x297mm') + b'\x03'
    address = f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print' if on_ipp else 'tcp://127.0.0.1'
    assert adding.identify(address, 'local')['model'] == OFFICE


def test_queue_of_cups_of_a_label_printer_stays_another_printer(fake_printer):  # noqa: F811
    # CUPS lists A4 among the paper of a label printer, its labels are loaded
    fake_printer['body'] = printer_attributes(loaded=None, resolutions=(300,), default=300, ready=('custom_62x100mm_62x100mm',))[:-1] \
        + keywords('media-supported', 'iso_a4_210x297mm', 'custom_62x100mm_62x100mm') + b'\x03'
    assert adding.identify(f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print', 'local')['model'] == 'Other/IPP'


@pytest.mark.parametrize('cups', [attribute(ipp.TAG_URI, 'printer-uri-supported', b'ipp://localhost:631/printers/Zebra'),
                                  attribute(ipp.TAG_ENUM, 'printer-type', struct.pack('>i', 0x801046))], ids=['uri', 'type'])
def test_queue_of_cups_of_a_label_printer_that_tells_nothing_loaded_stays_another_printer(fake_printer, monkeypatch, cups):  # noqa: F811
    # A4 among the paper it takes alone makes no office printer
    fake_printer['body'] = printer_attributes(loaded=None, resolutions=(300,), default=300)[:-1] + cups \
        + keywords('media-supported', 'iso_a4_210x297mm', 'custom_62x100mm_62x100mm') + b'\x03'
    asked, ask = [], other.ask
    monkeypatch.setattr(other, 'ask', lambda device, attributes: asked.extend(attributes) or ask(device, attributes))
    assert adding.identify(f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print', 'local')['model'] == 'Other/IPP'
    assert {'printer-uri-supported', 'printer-type'} <= set(asked)


def test_office_printer_that_tells_no_kind_and_nothing_loaded_goes_by_the_paper_it_takes(fake_printer):  # noqa: F811
    # printer-kind is told by printers of IPP 2.0 on only
    fake_printer['body'] = printer_attributes(formats=('application/pdf', 'image/pwg-raster'), types=('sgray_8',), resolutions=(300, 600), default=600,
                                              loaded=None, name=b'HP LaserJet 1320')[:-1] \
        + attribute(ipp.TAG_URI, 'printer-uri-supported', b'ipp://127.0.0.1/ipp/print') + keywords('media-supported', 'iso_a4_210x297mm') + b'\x03'
    assert adding.identify(f'ipp://127.0.0.1:{network.IPP_PORT}/ipp/print', 'local')['model'] == OFFICE


def test_paper_the_printer_leaves_blank_is_told_where_labels_lie_in_it(tmp_path, monkeypatch):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes(margins=(508,)))
    try:
        client = client_of(tmp_path, fake)
        for size, edge in (('sheet-3474', 5), ('sheet-l7160', None)):
            assert client.post(f'{API}/settings', data={'label_size': size}).status_code == 200
            [state] = [state for state in client.get(f'{API}/printer_status').get_json()['printers'] if state['path'] == fake.address]
            assert (state['paper_margin'], state.get('blank_edge')) == (5.08, edge)
    finally:
        fake.close()


def test_margins_of_the_printer_in_mm():
    assert other.margin({'media-top-margin-supported': [423, 0], 'media-left-margin-supported': 300}) == 4.23
    assert other.margin({'media-top-margin-supported': 0, 'media-left-margin-supported': [0, 300]}) == 3
    assert other.margin({}) is None


def test_where_sheets_go_on_edited_by_hand_takes_only_labels():
    data = {'printers': {'simulation': {'continue_at': {'sheet-l7160': 5, 'sheet-5160': 'x', 'sheet-3474': 1, 'sheet-4226': True}}}}
    assert printer_settings.of_printer(data, 'simulation')['continue_at'] == {'sheet-l7160': 5}
    assert 'continue_at' not in printer_settings.of_printer({'printers': {'simulation': {'continue_at': []}}}, 'simulation')
    kept = printer_settings.continued(data, 'simulation', 'sheet-l7160', 1)
    assert 'simulation' not in kept['printers']


def demo_office(tmp_path, monkeypatch, shots, gate=None):
    """The demo printer as an office printer with L7160 sheets, its pages
    kept in shots, each once gate is set."""
    def shot(self, image, name):
        if gate is not None:
            gate.wait(10)
        shots.append(image.copy())
    monkeypatch.setattr(printer._Simulator, '__call__', shot)
    client = make_client(tmp_path, empty_repo=True)
    for setting in ({'demo_model': OFFICE}, {'label_size': 'sheet-l7160'}):
        assert client.post(f'{API}/settings', data={'printer': 'simulation', **setting}).status_code == 200
    return client


def on_demo(client, **data) -> str:
    """The job of a print on the demo printer."""
    response = client.post(f'{API}/print', data={'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160', 'text': BLACK, **data})
    assert response.status_code == 200, response.get_json()
    return response.get_json()['job']


def labels_of(page: Image.Image, label: str = 'sheet-l7160') -> list[int]:
    return [i + 1 for i, printed in enumerate(inked(page, label)) if printed]


def test_demo_printer_starts_a_sheet_and_goes_on(tmp_path, monkeypatch):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)
    on_demo(client, print_count=5, sheet_start=20)
    assert [labels_of(page) for page in shots] == [[20, 21], [1, 2, 3]]
    assert client.get(f'{API}/settings', query_string={'printer': 'simulation'}).get_json()['continue_at'] == {'sheet-l7160': 4}


def test_a_sheet_is_never_turned(tmp_path, monkeypatch):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)
    on_demo(client, print_count=2, sheet_start=20, leaves_first='bottom')
    assert [labels_of(page) for page in shots] == [[20, 21]]


def test_an_office_printer_has_no_end_that_leaves_first(tmp_path, monkeypatch):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)
    refused = client.post(f'{API}/settings', data={'printer': 'simulation', 'leaves_first': 'bottom'})
    assert (refused.status_code, refused.get_json()['message']) == (400, printer_settings.NO_ENDS)
    # Set for a label printer before, it is gone once the demo printer is an office printer
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'demo_model': 'QL-810W'}).status_code == 200
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'leaves_first': 'bottom'}).status_code == 200
    answer = client.post(f'{API}/settings', data={'printer': 'simulation', 'demo_model': OFFICE}).get_json()
    assert 'leaves_first' not in answer['settings']
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'label_size': 'sheet-l7160'}).status_code == 200
    on_demo(client, print_count=2, sheet_start=20)
    assert [labels_of(page) for page in shots] == [[20, 21]]


def test_collated_files_fill_the_sheets_in_order(tmp_path, monkeypatch):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)

    def png():
        out = io.BytesIO()
        Image.new('L', (300, 120), 0).save(out, 'PNG')
        out.seek(0)
        return out
    response = client.post(f'{API}/print', data={'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160', 'print_type': 'image',
                                                 'print_count': 2, 'collate': 1, 'sheet_start': 20,
                                                 'image': [(png(), 'a.png'), (png(), 'b.png')]}, content_type='multipart/form-data')
    assert response.status_code == 200, response.get_json()
    assert [labels_of(page) for page in shots] == [[20, 21], [1, 2]]


def ended(client, job) -> str:
    for _ in range(400):
        state = client.get(f'{API}/queue/{job}').get_json()['state']
        if state not in ('waiting', 'printing'):
            return state
        time.sleep(0.05)
    return state


def going_on(client) -> dict | None:
    [demo] = [p for p in client.get(f'{API}/printer_status').get_json()['printers'] if p['path'] == 'simulation']
    return demo['settings'].get('continue_at')


def test_next_goes_on_after_the_jobs_before_it(tmp_path, monkeypatch, queued):
    shots, gate = [], threading.Event()
    client = demo_office(tmp_path, monkeypatch, shots, gate)
    first = on_demo(client, print_count=3, sheet_start=1)
    second = on_demo(client, print_count=2, sheet_start='next')
    # The status counts the jobs in the queue, where they are printed
    assert going_on(client) == {'sheet-l7160': 6}
    gate.set()
    assert (ended(client, first), ended(client, second)) == ('printed', 'printed')
    assert [labels_of(page) for page in shots] == [[1, 2, 3], [4, 5]]
    assert going_on(client) == {'sheet-l7160': 6}


def test_a_job_removed_from_the_queue_takes_no_labels(tmp_path, monkeypatch, queued):
    shots, gate = [], threading.Event()
    client = demo_office(tmp_path, monkeypatch, shots, gate)
    first = on_demo(client, print_count=3, sheet_start=1)
    second = on_demo(client, print_count=2, sheet_start='next')
    third = on_demo(client, print_count=1, sheet_start='next')
    assert client.post(f'{API}/queue/{second}/remove').status_code == 200
    assert going_on(client) == {'sheet-l7160': 5}
    gate.set()
    assert (ended(client, first), ended(client, third)) == ('printed', 'printed')
    assert [labels_of(page) for page in shots] == [[1, 2, 3], [4]]
    assert client.get(f'{API}/settings', query_string={'printer': 'simulation'}).get_json()['continue_at'] == {'sheet-l7160': 5}


def test_a_job_that_fails_leaves_the_sheet_where_it_was(tmp_path, monkeypatch, queued):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)
    assert ended(client, on_demo(client, print_count=2)) == 'printed'
    monkeypatch.setattr(printer.PrinterQueue, 'process_queue', lambda self: 'The printer is offline')
    assert ended(client, on_demo(client, print_count=4, sheet_start='next')) == 'failed'
    assert going_on(client) == {'sheet-l7160': 3}


def test_the_answer_of_a_job_tells_where_its_sheet_goes_on(tmp_path, monkeypatch, queued):
    # As the status tells it, after the jobs before it
    shots, gate = [], threading.Event()
    client = demo_office(tmp_path, monkeypatch, shots, gate)
    sheet = {'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160', 'text': BLACK}
    first = client.post(f'{API}/print', data={**sheet, 'print_count': 3, 'sheet_start': 1}).get_json()
    assert first['continue_at'] == going_on(client) == {'sheet-l7160': 4}
    second = client.post(f'{API}/print', data={**sheet, 'print_count': 2, 'sheet_start': 'next'}).get_json()
    assert second['continue_at'] == going_on(client) == {'sheet-l7160': 6}
    gate.set()
    assert (ended(client, first['job']), ended(client, second['job'])) == ('printed', 'printed')
    # Used up, the next print takes a new sheet
    last = client.post(f'{API}/print', data={**sheet, 'print_count': 16, 'sheet_start': 'next'}).get_json()
    assert (last['continue_at'], going_on(client)) == ({'sheet-l7160': 1}, None)
    assert ended(client, last['job']) == 'printed'


def test_the_answer_of_a_job_that_failed_tells_where_the_sheet_still_goes_on(tmp_path, monkeypatch):
    # Ended before it is answered, as the status tells it
    client = demo_office(tmp_path, monkeypatch, [])
    assert outcome(client, client.post(f'{API}/print', data={'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160', 'text': BLACK,
                                                             'print_count': 2})) == ('printed', '')
    monkeypatch.setattr(printer.PrinterQueue, 'process_queue', lambda self: 'The printer is offline')
    for start in (1, 'next'):
        response = client.post(f'{API}/print', data={'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160', 'text': BLACK,
                                                     'print_count': 4, 'sheet_start': start})
        assert outcome(client, response)[0] == 'failed'
        assert response.get_json()['continue_at'] == going_on(client) == {'sheet-l7160': 3}


def test_the_answer_of_a_job_reads_the_settings_no_more_often(tmp_path, monkeypatch, queued):
    # Where its sheet goes on is known as it is queued, or read once by a job that goes on
    gate = threading.Event()
    client = demo_office(tmp_path, monkeypatch, [], gate)
    inside, reads = threading.local(), []
    read, kept = routes._settings_read, routes._kept_settings

    def reading(*a):
        inside.on = True
        try:
            return read(*a)
        finally:
            inside.on = False
    monkeypatch.setattr(routes, '_settings_read', reading)
    monkeypatch.setattr(routes, '_kept_settings', lambda *a, **k: reads.append(getattr(inside, 'on', False) and not printing()) or kept(*a, **k))
    sheet = {'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160', 'text': BLACK}
    for start, read_by_the_request in ((1, 0), ('next', 1)):
        reads.clear()
        gate.clear()
        job = client.post(f'{API}/print', data={**sheet, 'sheet_start': start}).get_json()['job']
        assert sum(reads) == read_by_the_request
        gate.set()
        assert ended(client, job) == 'printed'


def test_the_answer_of_a_job_on_a_label_printer_tells_no_sheet(tmp_path):
    client = make_client(tmp_path, empty_repo=True)
    answer = client.post(f'{API}/print', data={'printer': 'simulation', 'label_size': '62', 'text': BLACK}).get_json()
    assert answer['success'] and 'continue_at' not in answer


def one_page_pdf() -> bytes:
    out = io.BytesIO()
    Image.new('L', (300, 120), 0).save(out, 'PDF', resolution=300)
    return out.getvalue()


def test_a_whole_sheet_of_pdf_pages_and_files_is_more_than_print_max_count(tmp_path, monkeypatch):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)
    client.application.config['PRINT_MAX_COUNT'] = 100
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'label_size': 'sheet-l4731rev'}).status_code == 200
    asn = {'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l4731rev', 'print_type': 'image'}
    response = client.post(f'{API}/print', data={**asn, 'print_count': 189, 'image': (io.BytesIO(one_page_pdf()), 'a.pdf')},
                           content_type='multipart/form-data')
    assert response.status_code == 200, response.get_json()
    # Two files, 189 labels of them
    files = [(io.BytesIO(one_page_pdf()), 'a.pdf'), (io.BytesIO(one_page_pdf()), 'b.pdf')]
    response = client.post(f'{API}/print', data={**asn, 'print_count': 94, 'image': files}, content_type='multipart/form-data')
    assert response.status_code == 200, response.get_json()
    too_many = client.post(f'{API}/print', data={**asn, 'print_count': 95, 'image': [(io.BytesIO(one_page_pdf()), 'a.pdf'),
                                                                                    (io.BytesIO(one_page_pdf()), 'b.pdf')]},
                           content_type='multipart/form-data')
    assert too_many.get_json()['message'] == 'A print job must not have more than 189 labels'
    assert [len(labels_of(page, 'sheet-l4731rev')) for page in shots] == [189, 188]


def test_a_whole_sheet_of_webhook_images(tmp_path, monkeypatch):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)
    client.application.config.update(PRINT_MAX_COUNT=100, WEBHOOK_PASSWORD='secret')
    black = io.BytesIO()
    Image.new('L', (100, 40), 0).save(black, 'PNG')
    image = base64.b64encode(black.getvalue()).decode()
    asn = {'password': 'secret', 'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l4731rev'}
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'label_size': 'sheet-l4731rev'}).status_code == 200
    answer = client.post(f'{API}/webhook/print', json={**asn, 'images': [image] * 189})
    assert answer.status_code == 200, answer.get_json()
    refused = client.post(f'{API}/webhook/print', json={**asn, 'images': [image] * 190})
    assert refused.get_json()['message'] == 'Too many images, at most 189 per request'
    # Placed on the sheet in the printer, of 21 labels
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'label_size': 'sheet-l7160'}).status_code == 200
    refused = client.post(f'{API}/webhook/print', json={**asn, 'images': [image] * 101})
    assert refused.get_json()['message'] == 'Too many images, at most 100 per request'
    assert [len(labels_of(page, 'sheet-l4731rev')) for page in shots] == [189]


@pytest.mark.parametrize('resolutions', [(300, 600), (600,)])
def test_pages_are_made_one_at_a_time_as_they_are_sent(tmp_path, monkeypatch, resolutions):
    # An A4 page in gray takes about 9 MB, 35 MB at 600 dpi
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    steps = []
    generate, header = sheets.Sheet.generate, documents.page_header

    def made(self):
        if printing():
            steps.append('made')
        return generate(self)

    def sent(*args, **kwargs):
        steps.append('sent')
        return header(*args, **kwargs)
    monkeypatch.setattr(sheets.Sheet, 'generate', made)
    monkeypatch.setattr(documents, 'page_header', sent)
    fake = FakePrinter(office_attributes(resolutions=resolutions))
    try:
        _, found = printed(client_of(tmp_path, fake), fake, print_count=63, text=json.dumps([]))
    finally:
        fake.close()
    assert len(found) == 3 and steps == ['made', 'sent'] * 3


def test_sheets_the_printer_took_before_a_failure_are_used_up(tmp_path, monkeypatch):
    # A printer of PDF only takes a sheet at a time, the second one is refused
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    fake = FakePrinter(office_attributes(formats=('application/pdf',)))
    answer = fake.answer
    fake.answer = lambda operation: response(status=0x0400) if operation == ipp.PRINT_JOB and len(fake.jobs()) == 3 else answer(operation)
    try:
        client = client_of(tmp_path, fake)
        assert outcome(client, print_sheet(client, print_count=19)) == ('printed', '')
        assert outcome(client, print_sheet(client, print_count=5, sheet_start='next'))[0] == 'failed'
        # Labels 20 and 21 were printed, the next print takes a new sheet
        assert 'continue_at' not in client.get(f'{API}/settings').get_json()
        assert outcome(client, print_sheet(client, print_count=2, sheet_start='next')) == ('printed', '')
        assert client.get(f'{API}/settings').get_json()['continue_at'] == {'sheet-l7160': 3}
    finally:
        fake.close()


def test_the_queue_shows_a_job_where_it_will_print(tmp_path, monkeypatch, queued):
    shots, gate = [], threading.Event()
    client = demo_office(tmp_path, monkeypatch, shots, gate)
    first = on_demo(client, print_count=3, sheet_start=1)
    answer = client.post(f'{API}/print', data={'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160', 'text': BLACK,
                                               'print_count': 2, 'sheet_start': 'next', 'return_format': 'png'}).get_json()
    assert labels_of(Image.open(io.BytesIO(base64.b64decode(answer['image'])))) == [4, 5]
    gate.set()
    assert (ended(client, first), ended(client, answer['job'])) == ('printed', 'printed')


def test_a_job_is_counted_once_while_it_ends(tmp_path, monkeypatch, queued):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)
    assert ended(client, on_demo(client, print_count=9)) == 'printed'
    noted, real = threading.Event(), routes._note_continue

    def slowly(*args):
        real(*args)
        noted.set()
        time.sleep(0.3)
    monkeypatch.setattr(routes, '_note_continue', slowly)
    job = on_demo(client, print_count=3, sheet_start='next')
    assert noted.wait(10)
    # Kept at 13 once printed, never 13 and the job's three labels again
    assert going_on(client) == {'sheet-l7160': 13}
    assert ended(client, job) == 'printed'


# --- Kept on disk ---------------------------------------------------------------------

@pytest.fixture
def kept(monkeypatch, queued):
    """The queue and the labels printed kept in the folder of the labels."""
    monkeypatch.setattr(print_store, 'ENABLED', True)
    monkeypatch.setattr(print_store, 'FOLDER', None)
    monkeypatch.setattr(print_queue, 'STOP_WAIT', 0.1)
    yield
    print_store.close()


def test_jobs_on_a_sheet_waiting_at_a_restart_go_on_where_the_sheet_does(tmp_path, monkeypatch, kept):
    shots, gate = [], threading.Event()
    gate.set()
    client = demo_office(tmp_path, monkeypatch, shots, gate)
    assert ended(client, on_demo(client, print_count=3, sheet_start=1)) == 'printed'
    print_queue.stop()
    jobs = [on_demo(client, print_count=2, sheet_start='next'), on_demo(client, print_count=1, sheet_start='next')]
    # The server stops and starts again, its jobs in the queue on disk
    gate.clear()
    print_queue.reset()
    print_store.close()
    routes._SHEET_JOBS.clear()
    client = make_client(tmp_path, empty_repo=True)
    assert going_on(client) == {'sheet-l7160': 7}
    gate.set()
    assert [ended(client, job) for job in jobs] == ['printed', 'printed']
    assert [labels_of(page) for page in shots] == [[1, 2, 3], [4, 5], [6]]
    assert going_on(client) == {'sheet-l7160': 7}


@pytest.mark.parametrize('source', ['request', 'webhook'])
def test_a_label_printed_again_goes_on_on_the_sheet(tmp_path, monkeypatch, kept, source):
    shots = []
    client = demo_office(tmp_path, monkeypatch, shots)
    if source == 'webhook':
        client.application.config['WEBHOOK_PASSWORD'] = 'secret'
        black = io.BytesIO()
        Image.new('L', (100, 40), 0).save(black, 'PNG')
        answer = client.post(f'{API}/webhook/print', json={'password': 'secret', 'printer': 'simulation', 'model': OFFICE, 'label_size': 'sheet-l7160',
                                                           'images': [base64.b64encode(black.getvalue()).decode()] * 2})
        job = answer.get_json()['job']
    else:
        job = on_demo(client, print_count=2, sheet_start=1)
    assert ended(client, job) == 'printed'
    again = client.post(f'{API}/history/{job}/print', data={'printer': 'simulation', 'sheet_start': 'next'})
    assert again.status_code == 200, again.get_json()
    assert ended(client, again.get_json()['job']) == 'printed'
    assert [labels_of(page) for page in shots] == [[1, 2], [3, 4]]
    assert going_on(client) == {'sheet-l7160': 5}


# --- Asked often --------------------------------------------------------------------

def test_the_tape_of_an_office_printer_is_told_at_once(monkeypatch):
    # With every status of the printer: each label size compared once with
    # the sheet, not with every sheet again
    state = {'path': 'ipp://127.0.0.1/ipp/print', 'model': OFFICE}
    told = tape.describe(tape.in_printer(state, OFFICE, '', '62'))
    asked, same = [], sheets.same_size
    monkeypatch.setattr(sheets, 'same_size', lambda *args: asked.append(args) or same(*args))
    assert tape.describe(tape.in_printer(state, OFFICE, '', '62')) == told
    assert len(asked) <= len(SIZES)


def test_a_printer_of_no_sheets_is_not_asked_where_they_go_on(tmp_path, monkeypatch):
    asked, going_on = [], routes._going_on
    monkeypatch.setattr(routes, '_going_on', lambda *args, **kwargs: asked.append(args) or going_on(*args, **kwargs))
    client = make_client(tmp_path, empty_repo=True)
    assert client.get(f'{API}/printer_status').status_code == 200
    assert asked == []


def test_the_status_tells_where_a_sheet_goes_on_while_that_is_kept(tmp_path, monkeypatch, queued):
    # A status does not wait for the file of the settings
    client = demo_office(tmp_path, monkeypatch, [])
    writing, release, real = threading.Event(), threading.Event(), routes._write_atomically

    def slowly(path, data):
        if path.endswith(printer_settings.FILE) and b'continue_at' in data:
            writing.set()
            release.wait(10)
        return real(path, data)
    monkeypatch.setattr(routes, '_write_atomically', slowly)
    job = on_demo(client, print_count=3, sheet_start=1)
    assert writing.wait(10)
    told = []
    asking = threading.Thread(target=lambda: told.append(going_on(client)))
    asking.start()
    asking.join(5)
    release.set()
    assert told == [{'sheet-l7160': 4}]
    assert ended(client, job) == 'printed'
    assert going_on(client) == {'sheet-l7160': 4}


def test_a_job_on_a_sheet_counts_once_it_is_queued(tmp_path, monkeypatch, queued):
    shots, gate = [], threading.Event()
    client = demo_office(tmp_path, monkeypatch, shots, gate)
    seen, add = [], print_queue.add

    def added(*args, **kwargs):
        # Another job added meanwhile forgets the jobs that ended
        with routes._adding_sheet('another', None):
            pass
        job = add(*args, **kwargs)
        seen.append(routes._going_on('simulation'))
        return job
    monkeypatch.setattr(print_queue, 'add', added)
    job = on_demo(client, print_count=3, sheet_start=1)
    gate.set()
    assert ended(client, job) == 'printed'
    assert seen == [{'sheet-l7160': 4}]


def test_a_preview_of_the_sheet_has_the_lines_set_for_the_printer(tmp_path, monkeypatch):
    client = demo_office(tmp_path, monkeypatch, [])
    assert client.post(f'{API}/settings', data={'printer': 'simulation', 'cut_lines': '1'}).status_code == 200
    asked = {'printer': 'simulation', 'label_size': 'sheet-l7160', 'high_res': '0', 'whole_sheet': '1', 'text': BLACK}
    shown = [client.post(f'{API}/preview', data={**asked, **lines}).data for lines in ({}, {'cut_lines': ''}, {'cut_lines': '1'}, {'cut_lines': '0'})]
    assert shown[0] == shown[1] == shown[2] != shown[3]


def test_a_preview_of_a_sheet_of_one_label_has_no_lines_to_cut_along(tmp_path, monkeypatch):
    # As it is printed, see Ipp._sheets()
    client = demo_office(tmp_path, monkeypatch, [])
    asked = {'printer': 'simulation', 'label_size': 'sheet-a4', 'high_res': '0', 'whole_sheet': '1', 'text': BLACK}
    shown = [client.post(f'{API}/preview', data={**asked, 'cut_lines': lines}).data for lines in ('1', '0')]
    assert shown[0] == shown[1]


@pytest.mark.parametrize('kind', [documents.PDF, documents.PNG])
def test_pages_of_pdf_or_png_are_made_one_at_a_time_as_they_are_sent(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(other, 'JOB_POLL', 0.01)
    steps = []
    generate, job = sheets.Sheet.generate, ipp.print_job

    def made(self):
        if printing():
            steps.append('made')
        return generate(self)

    def sent(*args, **kwargs):
        steps.append('sent')
        return job(*args, **kwargs)
    monkeypatch.setattr(sheets.Sheet, 'generate', made)
    monkeypatch.setattr(ipp, 'print_job', sent)
    fake = FakePrinter(office_attributes(formats=(kind,)))
    try:
        client = client_of(tmp_path, fake)
        assert outcome(client, print_sheet(client, print_count=63, text=json.dumps([]))) == ('printed', '')
    finally:
        fake.close()
    assert steps == ['made', 'sent'] * 3
