"""A server of the tests or of tools/flow_gif.py keeps to itself: it finds
and asks no printer of the machine it runs on and writes only into folder."""
import os

from app.labeldesigner import bluetooth, printer, printer_settings
from app.labeldesigner.drivers import backends, devices


def isolate(patch, folder: str):
    """Patch with patch(object, name, value), e.g. monkeypatch.setattr."""
    # Keep lock files and simulated labels of the tests out of the system temp
    # directory and the working tree
    patch(devices, 'LOCK_DIR', folder)
    patch(printer, 'SIMULATED_LABELS_DIR', os.path.join(folder, 'simulated_labels'))
    # Network printers of the machine running the tests are neither detected
    # nor discovered.
    # Tests of USB detection fake the devices they need.
    patch(devices, 'ARP_TABLE', os.devnull)
    patch(devices, 'ROUTE_TABLE', os.devnull)
    # Nor its printers on /dev/usb
    patch(printer, 'USB_PRINTER_DEVICES', [])
    # Nor are the device IDs of its USB printers read
    patch(devices, 'USB_DEVICE_ID', os.path.join(folder, 'no-usb-device-id-{name}'))
    patch(devices, 'USB_DESCRIPTOR', os.path.join(folder, 'no-usb-descriptor-{name}-{field}'))
    # Nor its printers and other devices on PyUSB, nor those it shares over USB/IP
    patch(devices, 'usb_listing', lambda: backends.NO_DEVICES)
    patch(devices, 'found_usb_printers', lambda listed: ([], []))
    patch(devices, 'found_usb_devices', lambda listed, vendors: [])
    patch(backends, 'USBIP_HOST', os.path.join(folder, 'no-usbip-host'))
    patch(printer, 'NETWORK_DISCOVERY', False)
    patch(printer, 'BLUETOOTH_DISCOVERY', False)
    # Nor are its Bluetooth adapters counted: one, no printer is searched for
    patch(bluetooth, '_adapters', lambda looked=0.0: 1)
    # Nor those of classic Bluetooth or LE: the kernel picks one
    patch(bluetooth, 'classic_adapters', lambda looked=0.0: [])
    patch(bluetooth, 'le_adapters', lambda looked=0.0: [])
    # Nor the printer settings of a server run from here, e.g. with
    # docker-compose.yml, which keeps them in labels/
    patch(printer_settings, 'FILE', '.printers-of-the-tests.json')
