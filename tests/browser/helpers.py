"""Helpers shared by the browser tests."""

import io
from urllib.request import Request, urlopen

from PIL import Image

from app.labeldesigner import routes, tape


def png(width=200, height=100) -> bytes:
    out = io.BytesIO()
    Image.new('L', (width, height), 'black').save(out, format='PNG')
    return out.getvalue()


# A file of a small PNG, other.png, in a DataTransfer of the page
_OTHER = """const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 50;
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    const data = new DataTransfer();
    data.items.add(new File([blob], 'other.png', { type: 'image/png' }));"""
# other.png dragged and dropped amid the page: whether dragover and drop were taken
DROPPED = f"""async () => {{
    {_OTHER}
    const at = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
    return ['dragover', 'drop'].map(kind => {{ const e = new DragEvent(kind, {{ dataTransfer: data, bubbles: true, cancelable: true }}); at.dispatchEvent(e); return e.defaultPrevented; }});
}}"""
# other.png pasted
PASTED = f"""async () => {{
    {_OTHER}
    document.body.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: data, bubbles: true, cancelable: true }}));
}}"""


def pause(page):
    """The clock of the page, installed before, stands until the test lets
    time pass with page.clock.run_for(). A second after the time of the page,
    which runs ahead of this machine's once it was paused and runs again."""
    page.clock.pause_at(page.evaluate('() => Date.now()') / 1000 + 1)


def clear_printed(server):
    """The labels printed in other tests are no longer listed."""
    with urlopen(Request(f'{server}/labeldesigner/api/history/clear', data=b'', method='POST')) as r:
        assert r.status == 200


def with_tape(printer: dict, default: str = '62') -> dict:
    """A printer as /api/printer_status tells it, with the tape the server
    finds in it and the label sizes it takes, and where it offers
    calibration, its calibration_kind on that tape unless printer tells it."""
    model = printer.get('model')
    manual = (printer.get('settings') or {}).get('label_size', '')
    found = tape.in_printer(printer, model, manual, default)
    return {**routes._calibration_kind(model, found.id), **printer, 'tape': tape.describe(found), 'takes': tape.takes(model)}


def shown_again(page):
    """The page hidden, e.g. behind another tab, and shown again, as the
    browser tells it. Waits until it read the label settings again."""
    with page.expect_response(lambda r: r.url.endswith('/api/settings/labels') and r.request.method == 'GET'):
        page.evaluate("""() => [true, false].forEach(hidden => {
            Object.defineProperty(document, 'hidden', { value: hidden, configurable: true });
            Object.defineProperty(document, 'visibilityState', { value: hidden ? 'hidden' : 'visible', configurable: true });
            document.dispatchEvent(new Event('visibilitychange', { bubbles: true }));
        })""")


def opened(page):
    """Open the list of printers and wait until its look for printers answered
    and is drawn."""
    page.evaluate('() => { window.listedBefore = labelEditor.S.printers; }')
    with page.expect_response(lambda r: '/api/printer_status?look=' in r.url):
        page.click('#printerChip')
    page.wait_for_function('() => labelEditor.S.printers !== window.listedBefore')


def polled(page):
    """Ask for the printers as every 20 s in a tab that is shown, and wait for the answer."""
    page.evaluate('() => { window.listedBefore = labelEditor.S.printers; Object.defineProperty(document, "hidden", { value: false, configurable: true }); labelEditor.poll(); }')
    page.wait_for_function('() => labelEditor.S.printers !== window.listedBefore')
