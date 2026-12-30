"""The connections to printers on USB, through the printer interface of
the kernel (/dev/usb/lp<N>, Linux only), PyUSB
(usb://<vendor>:<product>[/<serial>], also on macOS, on Windows untested) or
USB/IP (usbip://<host>), after the backends of brother_ql by Philipp Klaus,
and on classic Bluetooth (bt://<MAC>, see transports.RfcommPrinter)."""

import ctypes.util
import errno
import fcntl
import glob
import logging
import os
import re
import select
import socket
import struct
import sys
import threading
import time
from typing import NamedTuple

from . import usbip

logger = logging.getLogger(__name__)

# The devices Linux shares over USB/IP, by their bus IDs
USBIP_HOST = '/sys/bus/usb/drivers/usbip-host'
# The USB devices and their interfaces as Linux lists them, and its device files
USB_DEVICES = '/sys/bus/usb/devices'
DEV = '/dev'
# Reads of what came before a status request at most, one per late answer
# over USB/IP: a printer that keeps sending must not hold the query and lock
DISCARD_READS = 100
# How long an interface a driver of the kernel may take again is tried to
# be claimed, and the pause between the tries, in s, see UsbHidPrinter: a
# slow bind, e.g. on a Raspberry Pi or behind a hub, takes a while
CLAIM_WAIT = 1
CLAIM_PAUSE = 0.05
# Seconds after which a printer whose interface was busy is asked for its
# device ID once more
DEVICE_ID_AGAIN = 0.1


class NoLibusb(OSError):
    """PyUSB finds no libusb to reach usb:// printers through."""


class NotPaired(OSError):
    """A printer on classic Bluetooth that refused the connection, or one on
    Bluetooth LE that refused its attributes: it is not paired with this
    computer, or no longer."""


class NoInterface(ValueError):
    """A device on USB without the interface a printer is reached through."""


def discard(read):
    """Drop what the printer sent before a status request, read() returning
    nothing when there is nothing left."""
    for _ in range(DISCARD_READS):
        if not read():
            return


class Printer:
    """A connection to a printer: write, within timeout seconds where given
    and the printer can, read up to length bytes, b'' when there is nothing
    to read, and dispose."""

    def write(self, data: bytes, timeout: float | None = None, request: bool = False):
        """request: a short request, e.g. for the status, that the printer
        may still take whole after the timeout, see usbip.SharedPrinter."""
        logger.debug('Writing %d bytes.', len(data))
        if timeout is None:
            self._write(data)
        elif request:
            self._write(data, timeout, request=True)
        else:
            self._write(data, timeout)

    def read(self, length: int = 32) -> bytes:
        data = self._read(length)
        if data:
            logger.debug('Read %d bytes.', len(data))
        return data

    def dispose(self):
        # Once, also when let go after it: a file opened since may have the
        # number of the closed one
        if getattr(self, '_disposed', False):
            return
        self._disposed = True
        try:
            self._dispose()
        except Exception:
            pass

    def __del__(self):
        self.dispose()


class KernelPrinter(Printer):
    """A printer through the printer interface of the kernel (usblp)."""

    # A read waits this long for an answer before it tries once more
    read_timeout = 0.01

    def __init__(self, device_specifier: str):
        self.dev = os.open(device_specifier.removeprefix('file://'), os.O_RDWR)

    def _write(self, data: bytes, timeout: float | None = None, request: bool = False):
        if timeout is None:
            os.write(self.dev, data)
            return
        # Written as far as the kernel takes it within timeout
        deadline = time.monotonic() + timeout
        flags = fcntl.fcntl(self.dev, fcntl.F_GETFL)
        fcntl.fcntl(self.dev, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        try:
            view = memoryview(data)
            while view:
                if not select.select([], [self.dev], [], max(0.0, deadline - time.monotonic()))[1]:
                    raise socket.timeout('not sent')
                try:
                    view = view[os.write(self.dev, view):]
                except BlockingIOError:
                    pass
        finally:
            fcntl.fcntl(self.dev, fcntl.F_SETFL, flags)

    def _read(self, length: int) -> bytes:
        start = time.time()
        while time.time() - start < self.read_timeout:
            ready, _, _ = select.select([self.dev], [], [], 0)
            if self.dev in ready:
                data = os.read(self.dev, length)
                if data:
                    return data
            time.sleep(0.001)
        return os.read(self.dev, length)

    def _dispose(self):
        os.close(self.dev)


class UsbPrinter(Printer):
    """A printer through PyUSB, as usb://<vendor>:<product>[/<serial>]: the
    serial number tells printers of the same model apart."""

    # In ms
    read_timeout = 10.
    write_timeout = 15000.
    answer_timeout = 100.
    # The interface it prints through
    interface_class, interface_name = 7, 'printer'

    # Whether it also takes a device without that interface that a driver
    # lists in Driver.usb_hid_ids
    takes_hid = False

    def __init__(self, device_specifier: str):
        import usb.core
        import usb.util
        self._usb = usb
        self.dev = _find(usb, device_specifier, self.interface_class, self.takes_hid)
        # The interfaces it took from drivers of the kernel, given back at dispose
        self.detached = []
        try:
            self._configure()
            interface = self._interface(self.dev.get_active_configuration())
            if interface is None:
                raise NoInterface(f'The device has no {self.interface_name} interface')
            direction = usb.util.endpoint_direction
            self.read_dev = usb.util.find_descriptor(
                interface, custom_match=lambda e: direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN)
            self.write_dev = usb.util.find_descriptor(
                interface, custom_match=lambda e: direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT)
            if self.read_dev is None or self.write_dev is None:
                raise ValueError(f'The {self.interface_name} interface has no endpoints to read and write')
        except Exception:
            # The interfaces taken given back
            self.dispose()
            raise

    def _configure(self):
        """Takes the interfaces of _held() from the drivers of the kernel and
        sets the configuration, which they would refuse."""
        self._detach(self._held())
        self.dev.set_configuration()

    def _detach(self, numbers: list[int]):
        for number in numbers:
            try:
                if self.dev.is_kernel_driver_active(number):
                    try:
                        self.dev.detach_kernel_driver(number)
                    except self._usb.core.USBError as e:
                        # The driver let go meanwhile, maybe to bind again:
                        # given back as the others, else it stays unbound
                        if e.errno != errno.ENOENT:
                            raise
                    if number not in self.detached:
                        self.detached.append(number)
            except NotImplementedError:
                pass

    def _held(self) -> list[int]:
        """The interfaces it takes from the drivers of the kernel."""
        return [0]

    def _interface(self, config):
        """The interface it prints through, None if the device has none."""
        return self._usb.util.find_descriptor(config, bInterfaceClass=self.interface_class)

    def _write(self, data: bytes, timeout: float | None = None, request: bool = False):
        # At least 1 ms: PyUSB waits without end for 0
        try:
            self.write_dev.write(data, int(self.write_timeout) if timeout is None else max(1, int(timeout * 1000)))
        except self._usb.core.USBTimeoutError as e:
            # A timeout as on the other connections, which the drivers take as one
            raise socket.timeout('not sent') from e

    def _read(self, length: int) -> bytes:
        data = self._read_once(length)
        if data:
            return data
        time.sleep(self.read_timeout / 1000.)
        return self._read_once(length)

    def _read_once(self, length: int, timeout: float | None = None) -> bytes:
        # A printer with nothing to tell may let the read time out instead
        # of answering it empty; timeout in ms, answer_timeout if None
        try:
            return bytes(self.read_dev.read(length, int(self.answer_timeout if timeout is None else timeout)))
        except self._usb.core.USBTimeoutError:
            return b''

    def _dispose(self):
        self._usb.util.dispose_resources(self.dev)
        self.write_dev = self.read_dev = None
        for number in self.detached:
            try:
                self.dev.attach_kernel_driver(number)
            except self._usb.core.USBError:
                # Taken back already with another one, e.g. by cdc_acm
                logger.debug('Interface %d was not given back to the kernel', number, exc_info=True)
        del self.dev


class UsbSerialPrinter(UsbPrinter):
    """A printer that is a serial port on USB (CDC ACM) through PyUSB, as
    usb://<vendor>:<product>[/<serial>]: its data interface, set to 115200
    baud 8N1 with DTR and RTS on as transports.SerialLink sets the port. For
    the models a driver lists in usb_serial_ids only."""

    interface_class, interface_name = 0x0A, 'serial'
    # Of the communications interface: SET_LINE_CODING, SET_CONTROL_LINE_STATE
    LINE_CODING = struct.pack('<IBBB', 115200, 0, 0, 8)
    DTR_RTS = 0x03

    def __init__(self, device_specifier: str):
        super().__init__(device_specifier)
        usb = self._usb
        control = usb.util.find_descriptor(self.dev.get_active_configuration(), bInterfaceClass=0x02)
        if control is None:
            return
        try:
            self.dev.ctrl_transfer(0x21, 0x20, 0, control.bInterfaceNumber, self.LINE_CODING, 1000)
            self.dev.ctrl_transfer(0x21, 0x22, self.DTR_RTS, control.bInterfaceNumber, None, 1000)
        except usb.core.USBError:
            # Taken as it is by a port that does not know these requests
            logger.debug('The serial port of %s was not set up', device_specifier, exc_info=True)

    def _held(self) -> list[int]:
        # cdc_acm holds the communications and the data interface
        try:
            config = self.dev.get_active_configuration()
        except self._usb.core.USBError:
            # Not configured, no driver holds it
            return []
        found = (self._usb.util.find_descriptor(config, bInterfaceClass=kind) for kind in (0x02, self.interface_class))
        return sorted({interface.bInterfaceNumber for interface in found if interface is not None})


class UsbHidPrinter(UsbPrinter):
    """A printer through PyUSB that a driver lists in Driver.usb_hid_ids: its
    printer interface, else its HID interface, which takes the same bytes,
    as labelle opens a DYMO LabelManager (usb_device.py, _setup()). Only that
    interface is taken from the kernel, a USB drive it also shows is left
    alone, so a configuration is set only where none is."""

    interface_name = 'printer or HID'
    takes_hid = True

    def __init__(self, device_specifier: str):
        # Of a packet read, what was not asked for yet
        self._rest = b''
        super().__init__(device_specifier)
        try:
            self._claim()
        except Exception:
            self.dispose()
            raise

    def _claim(self):
        """Claims the interface, taken from the kernel's driver right before:
        usbhid and usb-storage bind in their own time after a configuration
        is set, so again a while later where one took it back."""
        number = self._interface(self.dev.get_active_configuration()).bInterfaceNumber
        deadline = time.monotonic() + CLAIM_WAIT
        while True:
            self._detach([number])
            try:
                self._usb.util.claim_interface(self.dev, number)
                return
            except self._usb.core.USBError as e:
                if e.errno != errno.EBUSY or time.monotonic() >= deadline:
                    raise
            time.sleep(CLAIM_PAUSE)

    def _configure(self):
        try:
            config = self.dev.get_active_configuration()
        except self._usb.core.USBError:
            self.dev.set_configuration()
            config = self.dev.get_active_configuration()
        if (interface := self._interface(config)) is not None:
            self._detach([interface.bInterfaceNumber])

    def _interface(self, config):
        found = super()._interface(config)
        return self._usb.util.find_descriptor(config, bInterfaceClass=3) if found is None else found

    def _read_once(self, length: int, timeout: float | None = None) -> bytes:
        # A packet of the full size does not end a transfer asked for more,
        # libusb would wait for the next: one packet, a HID report, at a
        # time, the rest kept for the next read. Bits 11 and 12 count extra
        # transactions on high speed.
        if not self._rest:
            self._rest = super()._read_once(self.read_dev.wMaxPacketSize & 0x7ff, timeout)
        data, self._rest = self._rest[:length], self._rest[length:]
        return data

    def report(self, timeout: float) -> bytes:
        """The next input report within timeout seconds, 1 ms at least: what is left of the packet read last, else
        one packet; b'' if none came."""
        return self._read_once(len(self._rest) or self.read_dev.wMaxPacketSize & 0x7ff, max(1, timeout * 1000))


class UsbipPrinter(Printer):
    """A printer another device shares over USB/IP, as
    usbip://<host>[:<port>][/<bus ID>]. The connection stays open after
    dispose, see usbip.connect()."""

    # In seconds
    read_timeout = 0.01
    write_timeout = 15.

    def __init__(self, device_specifier: str):
        self.device_specifier = device_specifier
        self.dev = usbip.connect(device_specifier)
        # Whether the first write runs, and set once it ended, see _read()
        self._first_running = False
        self._first_ended = threading.Event()

    def _write(self, data: bytes, timeout: float | None = None, request: bool = False):
        timeout = self.write_timeout if timeout is None else timeout
        deadline = time.monotonic() + timeout
        first = self._first_running = not self._first_ended.is_set()
        try:
            self.dev.write(data, deadline - time.monotonic(), request)
        except usbip.Unsent:
            # Given up for a request before: nothing of this went out yet,
            # so all of it goes out on a new connection, in the same time
            if not first:
                raise
            try:
                self.dev = usbip.connect(self.device_specifier, deadline)
            except TimeoutError as e:
                # Not a printer that took nothing of it, which drivers tell as
                # stalled or busy: Unsent is no TimeoutError
                raise usbip.Unsent(errno.ETIMEDOUT, 'The printer was not reached again in time') from e
            # Data that ends right after its first piece would leave a part of
            # it in the printer; a request stays submitted, see SharedPrinter.write()
            if not request and deadline - time.monotonic() < timeout / 2:
                raise usbip.Unsent(errno.ETIMEDOUT, 'The printer was reached again too late to send it')
            self.dev.write(data, deadline - time.monotonic(), request)
        finally:
            self._first_running = False
            self._first_ended.set()

    def _read(self, length: int) -> bytes:
        dev = self.dev
        try:
            return dev.read(length, self.read_timeout)
        except OSError:
            # Given up while the first write runs: it raises the error, or
            # goes on with a new connection, read from then
            if dev.broken and self._first_running:
                self._first_ended.wait()
            if dev is not self.dev:
                return b''
            raise

    def _dispose(self):
        usbip.release(self.dev)


def _has_interface(usb, device, interface_class: int) -> bool:
    if device.bDeviceClass == interface_class:
        return True
    return any(usb.util.find_descriptor(config, bInterfaceClass=interface_class) is not None for config in device)


def _usb_devices(usb, match, vendor: int | None = None):
    """The devices match() takes, of a maker or all."""
    maker = {} if vendor is None else {'idVendor': vendor}
    try:
        return usb.core.find(find_all=True, custom_match=match, backend=_libusb(), **maker)
    except usb.core.NoBackendError as e:
        raise NoLibusb(str(e)) from e


class Listing(NamedTuple):
    """The USB devices PyUSB finds, each with whether it has a printer and a
    serial interface, and the bus IDs Linux shares over USB/IP."""
    devices: list
    shared: frozenset


NO_DEVICES = Listing([], frozenset())


def listing() -> Listing:
    """The USB devices for the searches of one detection, listed once."""
    try:
        import usb.core
        import usb.util
    except ImportError:
        logger.debug('No PyUSB', exc_info=True)
        return NO_DEVICES
    try:
        found = list(usb.core.find(find_all=True, backend=_libusb()))
    except NoLibusb:
        # The printer list tells it
        raise
    except usb.core.NoBackendError as e:
        raise NoLibusb(str(e)) from e
    except Exception:
        logger.debug('No USB devices through PyUSB', exc_info=True)
        return NO_DEVICES
    devices = []
    for device in found:
        try:
            devices.append((device, _has_interface(usb, device, 7), _has_interface(usb, device, 0x0A)))
        except Exception:
            # Only this one is left out, e.g. its descriptors not readable
            logger.debug('USB device %04x:%04x not read', device.idVendor, device.idProduct, exc_info=True)
    return Listing(devices, frozenset(_shared_bus_ids()))


def _ids(device_specifier: str) -> tuple[int, int]:
    """Vendor and product ID of usb://<vendor>:<product>[/<serial>]."""
    vendor, _, product = device_specifier.removeprefix('usb://').partition('/')[0].partition(':')
    return int(vendor, 16), int(product, 16)


def _find(usb, device_specifier: str, interface_class: int = 7, takes_hid: bool = False):
    """The device usb://<vendor>:<product>[/<serial>] opens through an
    interface of the class, see _takes()."""
    shared = _shared_bus_ids()
    found = _usb_devices(usb, lambda device: _takes(usb, device, device_specifier, interface_class, takes_hid, shared,
                                                    lambda each: _serial_number(usb, each)), _ids(device_specifier)[0])
    if (printer := next(iter(found), None)) is None:
        raise FileNotFoundError(errno.ENODEV, 'Device not found', device_specifier)
    return printer


def _takes(usb, device, device_specifier: str, interface_class: int, takes_hid: bool, shared, serial_of) -> bool:
    """Whether usb://... opens the device through an interface of the class,
    with takes_hid also one a driver lists in Driver.usb_hid_ids: one of its
    IDs and of the serial number it names, if any. Not one Linux shares over
    USB/IP, which is left to the computers using it; its serial number is
    not read either."""
    ids = _ids(device_specifier)
    serial = device_specifier.removeprefix('usb://').partition('/')[2]
    if (device.idVendor, device.idProduct) != ids:
        return False
    if not (_has_interface(usb, device, interface_class) or takes_hid and hid_listed(ids)):
        return False
    if shared and _bus_id(device) in shared:
        return False
    try:
        return not serial or _same_serial(serial_of(device), serial)
    except NotImplementedError:
        # On Windows a device without the WinUSB driver
        return False


def _device_id(usb, device) -> str | None:
    """The IEEE 1284 device ID of a printer, e.g. MFG:EPSON;CMD:ESC/POS;
    MDL:TM-T20II;..., asked with GET_DEVICE_ID of the printer class, for
    which PyUSB claims the interface. Empty when it tells none, None when it
    could not be asked, e.g. busy."""
    try:
        interface = usb.util.find_descriptor(device.get_active_configuration(), bInterfaceClass=7)
        request = 0xA1, 0, 0, interface.bInterfaceNumber << 8 | interface.bAlternateSetting, 1024, 1000
        try:
            answer = bytes(device.ctrl_transfer(*request))
        except usb.core.USBError as e:
            if e.errno != errno.EBUSY:
                raise
            # Held for a moment, e.g. between two jobs
            time.sleep(DEVICE_ID_AGAIN)
            answer = bytes(device.ctrl_transfer(*request))
    except usb.core.USBError as e:
        # Only a stall answers: it does not take the request. Any other error may pass.
        return '' if e.errno == errno.EPIPE else None
    except (AttributeError, NotImplementedError, ValueError):
        # E.g. no printer interface to ask
        return ''
    # Its length first, big-endian, the two bytes included
    return answer[2:int.from_bytes(answer[:2], 'big')].decode('ascii', 'replace')


def device_id(device_specifier: str) -> str | None:
    """The IEEE 1284 device ID of the printer usb://..., empty when it tells
    none or is not there, None when it could not be asked, see _device_id().
    Asking claims its interface, so a printer that usblp holds tells it only
    as /dev/usb/lp<N>."""
    try:
        import usb.core
        import usb.util
        return _device_id(usb, _find(usb, device_specifier))
    except Exception:
        # Also no PyUSB backend, e.g. no libusb
        logger.debug('No device ID of %s', device_specifier, exc_info=True)
        return ''


def _shared_bus_ids() -> set[str]:
    """The bus IDs of the USB devices Linux shares over USB/IP, e.g. 3-2."""
    try:
        return {name for name in os.listdir(USBIP_HOST) if re.fullmatch(r'\d+-[\d.]+', name)}
    except OSError:
        return set()


def _bus_id(device) -> str:
    """The bus ID of a device as Linux names it, e.g. 3-2 or 1-4.1."""
    try:
        return f"{device.bus}-{'.'.join(str(port) for port in device.port_numbers)}"
    except (AttributeError, TypeError, NotImplementedError):
        return ''


def found_printers(listed: Listing) -> tuple[list[tuple[str, str | None]], list[str], dict[str, str]]:
    """usb://<vendor>:<product>[/<serial>] and the IEEE 1284 device ID of the
    printers PyUSB finds that no driver of the kernel holds: on Linux usblp
    holds them as /dev/usb/lp<N>, on macOS none does. Serial ports a driver
    prints on are taken from the kernel's driver, see Driver.usb_serial_ids.
    Then the bus IDs of those Linux shares over USB/IP, which are left to
    the computers using them that way. Devices without a printer interface,
    which usblp cannot hold, only where Driver.usb_hid_ids lists them. Last
    the addresses several devices answer to, e.g. of the same IDs without a
    serial number, by the bus ID of the first, which they open: only that
    one is found."""
    if not listed.devices:
        return [], [], {}
    import usb.core
    import usb.util
    printers = [device for device, printer, _ in listed.devices if printer]
    ports = [device for device, printer, serial in listed.devices
             if serial and _serial_listed((device.idVendor, device.idProduct), printer)]
    others = [device for device, printer, serial in listed.devices
              if not printer and hid_listed((device.idVendor, device.idProduct))]
    found, shared, several, taken = [], [], {}, set()
    # Each read once in a search, also for the other devices of an address
    serials = {}

    def serial_of(device):
        if id(device) not in serials:
            serials[id(device)] = device, _serial_number(usb, device)
        return serials[id(device)][1]
    port_ids = {(device.idVendor, device.idProduct) for device in ports}
    candidates = [(printer, False) for printer in printers if (printer.idVendor, printer.idProduct) not in port_ids]
    # Neither a serial port nor a printer on HID is held by usblp, nor asked for a device ID
    for printer, is_port in candidates + [(device, True) for device in ports + others]:
        # usbip-host holds the device, not its interfaces
        if listed.shared and (bus_id := _bus_id(printer)) in listed.shared:
            shared.append(bus_id)
            continue
        try:
            if (spec := _address(usb, printer, is_port, serial_of)) is None:
                continue
            opened = _opened(usb, listed, spec, serial_of)
            if len(opened) > 1:
                several[spec] = _bus_id(opened[0])
            # Once for each device an address opens, and not one a driver of
            # the kernel holds, e.g. as /dev/usb/lp<N>
            if not opened or id(opened[0]) in taken or opened[0] is not printer and not _free(usb, opened[0]):
                continue
            taken.add(id(opened[0]))
            found.append((spec, '' if is_port else _device_id(usb, opened[0])))
        finally:
            # Not kept open while the printers are asked
            usb.util.dispose_resources(printer)
    for device, _ in serials.values():
        usb.util.dispose_resources(device)
    return found, shared, several


def _address(usb, printer, is_port: bool, serial_of) -> str | None:
    """usb://... of a printer of the listing, None for one PyUSB cannot print on."""
    try:
        if not is_port and printer.is_kernel_driver_active(0):
            return None
    except NotImplementedError:
        pass
    except usb.core.USBError:
        # PyUSB may not open it, e.g. without permission, so it cannot print on it either
        return None
    try:
        serial = serial_of(printer)
    except NotImplementedError:
        # On Windows a printer without the WinUSB driver
        return None
    spec = f'usb://0x{printer.idVendor:04x}:0x{printer.idProduct:04x}'
    if serial and re.fullmatch(r'[A-Za-z0-9_-]+', serial):
        spec += f'/{serial}'
    return spec


def _free(usb, device) -> bool:
    """Whether no driver of the kernel holds the printer interface of the
    device, see _address()."""
    try:
        return not device.is_kernel_driver_active(0)
    except NotImplementedError:
        return True
    except usb.core.USBError:
        return False


def _opened(usb, listed: Listing, device_specifier: str, serial_of) -> list:
    """The devices of the listing usb://... opens, in the order of the
    listing, by the first connection of open_printer() that takes any."""
    for printer_class in _usb_classes(_ids(device_specifier)):
        taken = [device for device, _, _ in listed.devices
                 if _takes(usb, device, device_specifier, printer_class.interface_class, printer_class.takes_hid, listed.shared,
                           serial_of)]
        if taken:
            return taken
    return []


def found_devices(listed: Listing, vendors) -> list[tuple[int, int]]:
    """Vendor and product ID of the devices of the makers without a printer
    interface, e.g. a printer that is a serial port no driver reaches, read
    from what the system keeps: nothing is sent to them."""
    return [(device.idVendor, device.idProduct) for device, printer, _ in listed.devices
            if device.idVendor in vendors and not printer and not _serial_listed((device.idVendor, device.idProduct), False)
            and not hid_listed((device.idVendor, device.idProduct))
            and not (listed.shared and _bus_id(device) in listed.shared)]


def _libusb():
    """PyUSB's libusb backend, None without libusb. On Alpine Linux, ctypes
    does not find libusb by its name, so on Linux its file name is the
    fallback; elsewhere PyUSB looks in more places by itself."""
    import usb.backend.libusb1
    if sys.platform != 'linux':
        return usb.backend.libusb1.get_backend()
    return usb.backend.libusb1.get_backend(
        find_library=lambda name: ctypes.util.find_library(name) or 'libusb-1.0.so.0')


def _same_serial(told: str | None, given: str) -> bool:
    """Whether a printer that tells its serial number is the one given. A
    QL-700 tells 000L9Z378866, its sticker says L9Z378866: leading zeros do
    not count."""
    return told is not None and told.lstrip('0') == given.lstrip('0')


def _serial_number(usb, device) -> str | None:
    """The serial number of a device, which USB tells as the index of a
    string, or None when it cannot be read."""
    try:
        return usb.util.get_string(device, device.iSerialNumber)
    except (ValueError, usb.core.USBError):
        return None


def _serial_listed(ids: tuple[int, int], printer_interface: bool) -> bool:
    """Whether a driver reaches the device of (vendor, product) through its
    serial interface, see Driver.usb_serial_ids: one it lists, or one of a
    vendor it lists without a product that has no printer interface."""
    from . import DRIVERS
    return any(ids in driver.usb_serial_ids or (not printer_interface and (ids[0], None) in driver.usb_serial_ids)
               for driver in DRIVERS)


def hid_listed(ids: tuple[int, int]) -> bool:
    """Whether a driver reaches the device of (vendor, product) also through
    its HID interface, see Driver.usb_hid_ids."""
    from . import DRIVERS
    return any(ids in driver.usb_hid_ids for driver in DRIVERS)


def _serial_device(usb, device_specifier: str):
    """The device of usb://... that a driver reaches through its serial
    interface, see Driver.usb_serial_ids, None for another one."""
    try:
        ids = _ids(device_specifier)
        device = _find(usb, device_specifier, 0x0A)
    except (ValueError, FileNotFoundError):
        return None
    return device if _serial_listed(ids, _has_interface(usb, device, 7)) else None


def is_serial_port(device_specifier: str) -> bool:
    """Whether a driver reaches the printer usb://... through its serial
    interface, see Driver.usb_serial_ids."""
    try:
        import usb.core
        import usb.util
        return _serial_device(usb, device_specifier) is not None
    except Exception:
        # Also no PyUSB backend, e.g. no libusb
        logger.debug('Not looked for %s', device_specifier, exc_info=True)
        return False


def serial_tty(device_specifier: str) -> str | None:
    """The device file of the kernel's serial port of a printer usb://...
    that a driver reaches through its serial interface, e.g. /dev/ttyACM0,
    None where there is none, e.g. in a container without it."""
    try:
        import usb.core
        import usb.util
        device = _serial_device(usb, device_specifier)
    except Exception:
        logger.debug('Not looked for %s', device_specifier, exc_info=True)
        return None
    bus_id = _bus_id(device) if device is not None else ''
    if not bus_id:
        return None
    for path in sorted(glob.glob(os.path.join(USB_DEVICES, glob.escape(bus_id) + ':*', 'tty', '*'))):
        node = os.path.join(DEV, os.path.basename(path))
        if os.path.exists(node):
            return node
    return None


def _usb_classes(ids: tuple[int, int]) -> list[type]:
    """The connections open_printer() tries for a printer of the IDs on
    usb://, in turn: its serial interface for the models of
    Driver.usb_serial_ids, its printer or HID interface for those of
    Driver.usb_hid_ids, else its printer interface, then its serial
    interface where a driver lists the maker."""
    if _serial_listed(ids, printer_interface=True):
        return [UsbSerialPrinter]
    if hid_listed(ids):
        return [UsbHidPrinter]
    return [UsbPrinter, UsbSerialPrinter] if _serial_listed(ids, printer_interface=False) else [UsbPrinter]


def given_up(printer: Printer) -> bool:
    """Whether the connection was given up, e.g. one over USB/IP whose host
    then resets the printer, so it lost what it was asked."""
    return isinstance(printer, UsbipPrinter) and printer.dev.broken


def open_printer(device_specifier: str) -> Printer:
    """A connection to the printer on USB, usb://... through PyUSB, its
    serial interface for the models of Driver.usb_serial_ids, its printer or
    HID interface for those of Driver.usb_hid_ids, usbip://...
    shared by another device, bt://... on classic Bluetooth, any other
    device through the printer interface of the kernel."""
    if device_specifier.startswith(('usb://', '0x')):
        try:
            *first, last = _usb_classes(_ids(device_specifier))
        except ValueError:
            first, last = [], UsbPrinter
        for printer_class in first:
            try:
                return printer_class(device_specifier)
            except FileNotFoundError:
                pass
        return last(device_specifier)
    if usbip.is_address(device_specifier):
        return UsbipPrinter(device_specifier)
    if device_specifier.startswith('bt://'):
        from .transports import RfcommPrinter
        return RfcommPrinter(device_specifier)
    return KernelPrinter(device_specifier)
