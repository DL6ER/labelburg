"""Record screenshots/flow.gif for the README: a label typed and printed on
the demo printer, so that no real printer shows. Needs Playwright as the
browser tests do, also its BROWSER_CDP_URL:

    python tools/flow_gif.py [screenshots/flow.gif]

gifsicle -O3 --lossy=40 then makes the file smaller."""
import io
import os
import sys
import tempfile
import threading

from PIL import Image
from werkzeug.serving import make_server

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import create_app  # noqa: E402
from config import Config  # noqa: E402
from tests.isolation import isolate  # noqa: E402

VIEWPORT = {'width': 1100, 'height': 660}
# Width of the GIF, and how many colors it has
WIDTH = 880
COLORS = 128
LINES = ('Spices', 'Shelf 3')
CODE = 'https://labelburg.de'


def _preview(page):
    page.wait_for_function("() => { const b = document.querySelector('#labelbox'); return b && !b.classList.contains('busy') && b.dataset.laid === '1'; }")


def _record(url: str) -> list[tuple[Image.Image, int]]:
    """The frames of the flow, each with how long it shows in ms."""
    from playwright.sync_api import sync_playwright
    frames = []

    def shot(page, ms):
        frames.append((Image.open(io.BytesIO(page.screenshot())).convert('RGB'), ms))

    with sync_playwright() as playwright:
        cdp = os.environ.get('BROWSER_CDP_URL')
        browser = playwright.chromium.connect_over_cdp(cdp) if cdp else playwright.chromium.launch()
        context = browser.new_context(viewport=VIEWPORT, locale='en-US', color_scheme='light')
        page = context.new_page()
        page.goto(url + '/labeldesigner/')
        page.wait_for_selector('#field .ln')
        _preview(page)
        shot(page, 1200)
        page.click('#field')
        for i, line in enumerate(LINES):
            if i:
                page.keyboard.press('Enter')
            for letter in line:
                page.keyboard.type(letter)
                page.wait_for_timeout(60)
                shot(page, 90)
        _preview(page)
        shot(page, 1000)
        # A code next to the text, its content typed right away
        page.click('#addCode')
        page.wait_for_function("() => document.activeElement.hasAttribute('data-ctext')")
        for i, letter in enumerate(CODE):
            page.keyboard.type(letter)
            if i % 3 == 2:
                page.wait_for_timeout(60)
                shot(page, 90)
        page.wait_for_function('text => labelEditor.S.edit.design.code_text === text', arg=CODE)
        _preview(page)
        shot(page, 1800)
        page.click('#print')
        page.wait_for_selector('#toast:has-text("Printed 1 label")')
        shot(page, 2600)
        context.close()
        if not cdp:
            browser.close()
    return frames


def _save(frames, out: str):
    height = round(frames[0][0].height * WIDTH / frames[0][0].width)
    images = [image.resize((WIDTH, height), Image.LANCZOS) for image, _ in frames]
    # One palette for all frames keeps the colors from flickering
    palette = images[-1].quantize(COLORS, method=Image.Quantize.MEDIANCUT)
    images = [image.quantize(palette=palette, dither=Image.Dither.NONE) for image in images]
    images[0].save(out, save_all=True, append_images=images[1:], duration=[ms for _, ms in frames],
                   loop=0, optimize=True, disposal=1)


def make_app(folder: str, patch=setattr):
    """The label designer of the recording, isolated as the tests are, see
    tests/isolation.py, with its labels in folder."""
    app = create_app()
    # The defaults, not instance/application.py or the variables of this machine
    app.config.from_object(Config)
    # Only the demo printer
    app.config['PRINTER_PRINTER'] = 'simulation'
    app.config['PRINTERS'] = []
    app.config['PRINTER_MODEL'] = 'QL-800'
    app.config['LABEL_DEFAULT_SIZE'] = '62x29'
    app.config['LABEL_REPOSITORY_DIR'] = folder
    isolate(patch, folder)
    return app


def main(out: str):
    with tempfile.TemporaryDirectory() as folder:
        app = make_app(folder)
        server = make_server('127.0.0.1', 0, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            frames = _record(f'http://127.0.0.1:{server.server_port}')
        finally:
            server.shutdown()
    _save(frames, out)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'screenshots', 'flow.gif'))
