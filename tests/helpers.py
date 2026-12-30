"""Helpers shared by the tests of the API: a client of the app, an example
label and the comparison with reference images."""

import contextlib
import io
import itertools
import json
import os
import socket
import struct
import threading
import time
from typing import Union

from PIL import Image
from flask.testing import FlaskClient
from werkzeug.datastructures import FileStorage

from app import create_app
from config import Config
from app.labeldesigner import print_queue, printer
from app.labeldesigner.drivers import devices, transports
from app.labeldesigner.label import saturate
from app.labeldesigner.drivers.vc500w import image as vc_image
from app.labeldesigner.routes import restore_print_queue


UPDATE_IMAGES = False


EXAMPLE_FORMDATA = {
    'print_type': 'text',
    'label_size': 62,
    'orientation': 'standard',
    'print_count': '1',
    'cut_once': '0',
    # Margins and border the reference images were created with
    'margin_top': '12',
    'margin_bottom': '12',
    'margin_left': '20',
    'margin_right': '20',
    'border_thickness': '1',
}


def pixels(data: bytes) -> tuple:
    with Image.open(io.BytesIO(data)) as image:
        return image.size, image.convert('RGB').tobytes()


def verify_image(response_data: bytes, expected_image_path: str):
    # Compare generated preview with the image in file (if it exists). The
    # pixels count, not how the PNG stores them.
    if not UPDATE_IMAGES and os.path.isfile('tests/images/' + expected_image_path):
        with open('tests/images/' + expected_image_path, 'rb') as f:
            expected_data = f.read()
        if pixels(response_data) != pixels(expected_data):
            # Save image for debugging purposes
            failed_image_path = 'tests/' + 'FAILED_' + expected_image_path
            with open(failed_image_path, 'wb') as f:
                f.write(response_data)
            raise AssertionError("Generated image does not match expected image")
        return

    # Write image into file (missing reference image or UPDATE_IMAGES)
    with open('tests/images/' + expected_image_path, 'wb') as f:
        f.write(response_data)


def make_client(tmp_path, empty_repo: bool = False, model: Union[str, None] = None,
                printer: Union[str, None] = None) -> FlaskClient:
    config = Config
    if empty_repo:
        # point repository to temporary folder, already as the app starts:
        # it opens the print queue kept there
        repo_dir = tmp_path / 'label_repo'
        os.makedirs(repo_dir, exist_ok=True)
        config = type('EmptyRepo', (Config,), {'LABEL_REPOSITORY_DIR': str(repo_dir)})
    app = create_app(config)
    # As the server starts, the jobs left in its queue print
    restore_print_queue(app)
    # Bind app context
    app.app_context().push()
    app.config['TESTING'] = True
    app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16 MB
    if model:
        app.config['PRINTER_MODEL'] = model
    if printer:
        app.config['PRINTER_PRINTER'] = printer
    return app.test_client()


TEXT = json.dumps([{'font': 'DejaVu Sans,Book', 'text': 'Test', 'size': '40', 'align': 'center'}])


def route_table(folder, *routes):
    """A file of the IPv4 routes as /proc/net/route tells them, each one as
    (interface, destination, gateway, mask, metric), up, through the gateway
    unless it is 0.0.0.0, to a host where the mask is 255.255.255.255."""
    def hexed(address):
        return format(struct.unpack('=I', socket.inet_aton(address))[0], '08X')

    def flags(gateway, mask):
        return 0x1 | (0x2 if gateway != '0.0.0.0' else 0) | (0x4 if mask == '255.255.255.255' else 0)
    table = os.path.join(folder, 'route')
    with open(table, 'w') as file:
        file.write('Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n' + ''.join(
            f'{interface}\t{hexed(destination)}\t{hexed(gateway)}\t{flags(gateway, mask):04X}\t0\t0\t{metric}\t{hexed(mask)}\t0\t0\t0\n'
            for interface, destination, gateway, mask, metric in routes))
    return table


def photo_like(size=(300, 200)) -> Image.Image:
    """Like a photo: many shades of colors up to its edges."""
    return Image.merge('RGB', (Image.linear_gradient('L').resize(size), Image.radial_gradient('L').resize(size),
                               Image.effect_noise(size, 64)))


def _on_paper(color: tuple) -> tuple:
    """A color as the VC-500W prints it, saturated for its paper."""
    return saturate(Image.new('RGB', (1, 1), color), vc_image.SATURATION).getpixel((0, 0))


def sent_colors(colors) -> list:
    """Colors as the VC-500W driver sends them, corrected for its paper."""
    given = bytes(itertools.chain.from_iterable(colors))
    sent = Image.frombytes('RGB', (len(given) // 3, 1), given).filter(vc_image.CORRECTION).tobytes()
    return [tuple(sent[i:i + 3]) for i in range(0, len(sent), 3)]


def as_sent(color: tuple) -> tuple:
    """A color as the VC-500W driver sends it."""
    return sent_colors([color])[0]


def near_sent(pixel: tuple, color: tuple, within: int = 2) -> bool:
    """Whether pixel is color as the VC-500W driver sends it, each value
    within that much of it before the correction."""
    near = itertools.product(*(range(max(value - within, 0), min(value + within, 255) + 1) for value in color))
    return tuple(pixel) in set(sent_colors(near))


def _upload(image: Image.Image, filename: str) -> FileStorage:
    buffer = io.BytesIO()
    if filename.endswith('.pdf'):
        image.save(buffer, 'PDF', resolution=150)
    else:
        image.save(buffer, 'PNG')
    buffer.seek(0)
    return FileStorage(stream=buffer, filename=filename)


def _red_square() -> Image.Image:
    image = Image.new('RGB', (300, 150), 'white')
    image.paste(Image.new('RGB', (200, 100), (255, 0, 0)), (50, 25))
    return image


def _image_and_text_boxes(png: bytes):
    """The boxes of a mid-gray image and of the black text on a label. The
    edges of the text have a few pixels of the same gray, they are left
    out."""
    from PIL import ImageFilter
    image = Image.open(io.BytesIO(png)).convert('L')
    gray = image.point(lambda v: 255 if v == 128 else 0).filter(ImageFilter.MinFilter(5)).getbbox()
    return (gray[0] - 2, gray[1] - 2, gray[2] + 2, gray[3] + 2), image.point(lambda v: 255 if v < 100 else 0).getbbox()


def _pdf(*sizes) -> bytes:
    """A PDF with a black page of each size, so the pages can be told apart
    by their aspect ratio."""
    pages = [Image.new('L', size, 'black') for size in sizes]
    pdf = io.BytesIO()
    pages[0].save(pdf, format='PDF', save_all=True, append_images=pages[1:], resolution=100)
    return pdf.getvalue()


def outcome(client: FlaskClient, response) -> tuple[str, str]:
    """The state of the print job a print request added and the message of
    a job that was not printed."""
    job = client.get(f"/labeldesigner/api/queue/{response.get_json()['job']}").get_json()
    return job['state'], job['message']


def printing() -> bool:
    """Whether this thread prints the jobs of the queue, rather than a request
    drawing the first label of its job to check it."""
    return threading.current_thread().name.startswith(print_queue.WORKER_PREFIX)


def sent_raster(monkeypatch) -> list:
    """The raster data of every job printed on a Brother printer, also on the
    simulator."""
    from app.labeldesigner.drivers.brother import BrotherRaster
    sent = []
    render = BrotherRaster.render

    def capture(self, queue, entries, keep=None):
        job = render(self, queue, entries, keep)
        if printing():
            sent.append(job.data)
        return job
    monkeypatch.setattr(BrotherRaster, 'render', capture)
    return sent


def without_status(monkeypatch):
    """Prints do not ask the printer for its tape, which a fake printer
    counting its traffic would see."""
    monkeypatch.setattr('app.labeldesigner.routes.device_state', lambda device, model: {})


def closing_soon(monkeypatch):
    """Kept connections to printers that save energy close soon after their
    use, and the next one is opened at once, see transports.KEEP_SAVING."""
    monkeypatch.setattr(transports, 'KEEP_SAVING', 0.05)
    monkeypatch.setattr(transports, 'REOPEN_WAIT', 0)


def closed(peer, count: int) -> bool:
    """Whether count connections of peer were closed within 2 s."""
    deadline = time.monotonic() + 2
    while peer.closed < count and time.monotonic() < deadline:
        time.sleep(0.01)
    return peer.closed == count


def within(seconds: float, action):
    """What action() returns or raises, failing the test where it takes
    longer than seconds instead of waiting for it."""
    result = {}

    def run():
        try:
            result['value'] = action()
        except BaseException as e:
            result['error'] = e
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f'Still running after {seconds} s'
    if 'error' in result:
        raise result['error']
    return result.get('value')


class Answering:
    """A server on localhost that answers each connection with send(connection)
    once it has read the request, until it is closed."""

    def __init__(self, send):
        self.send, self.closed = send, threading.Event()
        self.server = socket.create_server(('127.0.0.1', 0))
        self.port = self.server.getsockname()[1]
        self.connections = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            self.connections.append(connection)
            threading.Thread(target=self._answer, args=(connection,), daemon=True).start()

    def _answer(self, connection):
        with connection:
            try:
                connection.settimeout(2)
                connection.recv(65536)
                self.send(connection)
            except OSError:
                pass

    def close(self):
        self.closed.set()
        stop_serving(self.server, *self.connections)


def printed_days_ago(job_id: str, days: float):
    """The label printed of a job kept as printed days ago, e.g. to tell
    whether it shows another date today."""
    from app.labeldesigner import print_store
    path = os.path.join(print_store.history_folder(), print_store.HISTORY_FILE)
    with print_store._history_locked():
        with open(path, encoding='utf-8') as fh:
            entries = [json.loads(line) for line in fh]
        for entry in entries:
            if entry['id'] == job_id:
                entry['started_at'] = entry.get('started_at', entry['ended_at']) - days * 86400
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(''.join(json.dumps(entry) + '\n' for entry in entries))


@contextlib.contextmanager
def connecting_meanwhile(seconds=2):
    """Another connection set up meanwhile, e.g. of a print, for at most
    seconds."""
    taken, done = threading.Event(), threading.Event()

    def connecting():
        with devices.bluetooth_turn:
            taken.set()
            done.wait(seconds)
    thread = threading.Thread(target=connecting, daemon=True)
    thread.start()
    taken.wait(2)
    try:
        yield
    finally:
        done.set()
        thread.join(2)


class Arriving:
    """A lock, e.g. printer._detecting, that tells each thread coming to it
    by came before it takes it."""

    def __init__(self):
        self.lock, self.came = threading.Lock(), threading.Semaphore(0)

    def __enter__(self):
        self.came.release()
        return self.lock.__enter__()

    def __exit__(self, *exc):
        return self.lock.__exit__(*exc)


def close_shared(printers: dict):
    """Close the printers shared over USB/IP. A job or query collected
    meanwhile takes its broken printer out of printers, see usbip.release(),
    as does another thread, also the last one."""
    while True:
        try:
            _, shared = printers.popitem()
        except KeyError:
            return
        shared.close()


def stop_serving(server: socket.socket, *others: socket.socket):
    """Close a server, waking the thread in its accept() or recvfrom(), which
    closing alone does not. The other sockets are shut down only, the
    threads that read them close them."""
    for each in (server, *others):
        try:
            each.shutdown(socket.SHUT_RDWR)
        except OSError:
            # Closed or shut down before, or UDP, which is woken all the same
            pass
    server.close()


def threads_of_tests(before: set) -> list:
    """The threads started since before that run code of the tests or an HTTP
    server of theirs, not one answering a request nor those of the label
    designer, e.g. its pools."""
    def of_tests(target) -> bool:
        return ((getattr(target, '__module__', None) or '').startswith('tests.')
                or getattr(target, '__name__', '') == 'serve_forever')
    return [thread for thread in threading.enumerate()
            if thread not in before and of_tests(getattr(thread, '_target', None))]


def threads_left(before: set, timeout: float = 5) -> list:
    """Those of threads_of_tests() that do not end within timeout seconds."""
    deadline = time.monotonic() + timeout
    while (left := threads_of_tests(before)) and time.monotonic() < deadline:
        time.sleep(0.005)
    return left


def search_ended(timeout: float = 5, started: bool = False):
    """Waits for a search on Bluetooth a test left running, see
    printer._bluetooth_thread; with started, one that must have started and
    ended."""
    search = printer._bluetooth_thread
    assert search is not None or not started, 'No search on Bluetooth started'
    if search is not None:
        search.join(timeout)
        assert not (started and search.is_alive()), 'The search on Bluetooth did not end'
