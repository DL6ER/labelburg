"""tools/flow_gif.py records the GIF of the README on the demo printer and
leaves nothing in the working tree."""
import os
import subprocess
import sys

from PIL import Image, ImageSequence

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_the_readme_gif_is_recorded_on_the_demo_printer_only(tmp_path):
    out = tmp_path / 'flow.gif'
    simulated = os.path.join(ROOT, 'simulated_labels')
    before = sorted(os.listdir(simulated)) if os.path.isdir(simulated) else None
    # A process of its own, as Playwright's sync API runs once per thread. The
    # printer in PRINTERS is not printed on, else the recording waits in vain
    # for "Printed 1 label" and fails.
    subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'flow_gif.py'), str(out)], cwd=tmp_path, check=True,
                   timeout=180, env={**os.environ, 'PRINTERS': 'QL-700=usb://0x04f9:0x2042'})
    with Image.open(out) as gif:
        durations = [frame.info.get('duration', 0) for frame in ImageSequence.Iterator(gif)]
    assert len(durations) > 10 and sum(durations) > 5000
    assert (sorted(os.listdir(simulated)) if os.path.isdir(simulated) else None) == before
