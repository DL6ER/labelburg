"""The label designer tools/flow_gif.py records the GIF of the README with."""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# In a process of its own, without the isolation of the tests around it
CHECK = """
import importlib.util, json, os, sys
from app.labeldesigner import printer
spec = importlib.util.spec_from_file_location('flow_gif', os.path.join('tools', 'flow_gif.py'))
flow_gif = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flow_gif)
app = flow_gif.make_app(sys.argv[1])
answer = app.test_client().get('/labeldesigner/api/printer_status', headers={'Host': 'localhost'})
print(json.dumps({'status': answer.status_code, 'printers': [p['path'] for p in answer.get_json()['printers']],
                  'simulated': printer.SIMULATED_LABELS_DIR, 'orientation': app.config['LABEL_DEFAULT_ORIENTATION']}))
"""


def test_the_readme_gif_is_recorded_on_the_demo_printer_with_the_defaults(tmp_path):
    env = {**os.environ, 'PRINTERS': 'QL-700=usb://0x04f9:0x2042', 'TRUSTED_HOSTS': 'labels.example.com',
           'LABEL_DEFAULT_ORIENTATION': 'rotated', 'PYTHONPATH': ROOT}
    told = json.loads(subprocess.run([sys.executable, '-c', CHECK, str(tmp_path)], cwd=ROOT, env=env, check=True,
                                     capture_output=True, text=True, timeout=60).stdout.splitlines()[-1])
    assert (told['status'], told['printers'], told['orientation']) == (200, ['simulation'], 'standard')
    assert os.path.commonpath([str(tmp_path), told['simulated']]) == str(tmp_path)
