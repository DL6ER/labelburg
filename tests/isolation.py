"""A server of the tests or of tools/flow_gif.py keeps to itself: it finds
and asks no printer of the machine it runs on and writes only into folder."""
import os

from app.labeldesigner import printer, printer_settings
from app.labeldesigner.drivers import backends, devices


def isolate(setattr, folder: str):
    """Patch with setattr(object, name, value), e.g. monkeypatch.setattr."""
    # Keep lock files and simulated labels of the tests out of the system temp
    # directory and the working tree
    setattr(devices, 'LOCK_DIR', folder)
    setattr(printer, 'SIMULATED_LABELS_DIR', os.path.join(folder, 'simulated_labels'))
    # Network printers of the machine running the tests are neither detected
    # nor discovered.
    # Tests of USB detection fake the devices they need.
    setattr(printer, 'ARP_TABLE', os.devnull)
    # Nor are the device IDs of its USB printers read
    setattr(devices, 'USB_DEVICE_ID', os.path.join(folder, 'no-usb-device-id-{name}'))
    setattr(devices, 'USB_DESCRIPTOR', os.path.join(folder, 'no-usb-descriptor-{name}-{field}'))
    # Nor its printers on PyUSB, nor those it shares over USB/IP
    setattr(devices, 'found_usb_printers', lambda: ([], []))
    setattr(backends, 'USBIP_HOST', os.path.join(folder, 'no-usbip-host'))
    setattr(printer, 'NETWORK_DISCOVERY', False)
    setattr(printer, 'BLUETOOTH_DISCOVERY', False)
    # Nor the printer settings of a server run from here, e.g. with
    # docker-compose.yml, which keeps them in labels/
    setattr(printer_settings, 'FILE', '.printers-of-the-tests.json')
