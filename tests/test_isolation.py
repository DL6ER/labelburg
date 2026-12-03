"""The isolation the tests and tools/flow_gif.py share, see tests/isolation.py."""
import os

from app.labeldesigner import printer, printer_settings
from app.labeldesigner.drivers import backends, devices
from tests.isolation import isolate


def test_a_server_writes_only_into_its_folder_and_looks_for_no_printer(tmp_path):
    patched = {}
    isolate(lambda target, name, value: patched.__setitem__((target, name), value), str(tmp_path))
    paths = [patched[(devices, 'LOCK_DIR')], patched[(printer, 'SIMULATED_LABELS_DIR')], patched[(devices, 'USB_DEVICE_ID')],
             patched[(devices, 'USB_DESCRIPTOR')], patched[(backends, 'USBIP_HOST')]]
    assert all(os.path.commonpath([str(tmp_path), path]) == str(tmp_path) for path in paths)
    assert patched[(printer, 'ARP_TABLE')] == os.devnull
    assert (patched[(printer, 'NETWORK_DISCOVERY')], patched[(printer, 'BLUETOOTH_DISCOVERY')]) == (False, False)
    assert patched[(devices, 'found_usb_printers')]() == ([], [])
    assert patched[(printer_settings, 'FILE')] == '.printers-of-the-tests.json'
