"""The label designer tools/flow_gif.py records the GIF of the README with."""
import importlib.util
import os

from app.labeldesigner import printer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_readme_gif_is_recorded_on_the_demo_printer_only(tmp_path, monkeypatch):
    monkeypatch.setenv('PRINTERS', 'QL-700=usb://0x04f9:0x2042')
    spec = importlib.util.spec_from_file_location('flow_gif', os.path.join(ROOT, 'tools', 'flow_gif.py'))
    flow_gif = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(flow_gif)
    app = flow_gif.make_app(str(tmp_path), monkeypatch.setattr)
    printers = app.test_client().get('/labeldesigner/api/printer_status').get_json()['printers']
    assert [p['path'] for p in printers] == ['simulation']
    assert os.path.commonpath([str(tmp_path), printer.SIMULATED_LABELS_DIR]) == str(tmp_path)
