import errno
import ipaddress
import os
import socket
import threading

import pytest

from app.labeldesigner import bluetooth, print_queue, print_store, printer
from app.labeldesigner.drivers import base, devices, transports, usbip
from app.labeldesigner.drivers.brother import network as brother_network, usb
from app.labeldesigner.drivers import escpos as escpos_driver
from app.labeldesigner.drivers.escpos import protocol as escpos
from app.labeldesigner.drivers.phomemo import protocol as phomemo

from tests.helpers import close_shared, search_ended, threads_left
from tests.isolation import isolate


LABELS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'labels')


@pytest.fixture(scope='session', autouse=True)
def no_print_store():
    """Print jobs and printed labels are kept on disk only where a test opens
    the store, never in the labels of the working tree."""
    kept = [os.path.join(LABELS, name) for name in (print_store.QUEUE, print_store.HISTORY)]
    before = [os.path.exists(path) for path in kept]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(print_store, 'ENABLED', False)
        yield
    assert [os.path.exists(path) for path in kept] == before, 'A test kept print jobs in the labels of the working tree'


@pytest.fixture(autouse=True)
def no_thread_left():
    """The fakes of a test end with it: a thread still serving one would hold
    its port and could reach into the next test."""
    before = set(threading.enumerate())
    yield
    assert threads_left(before) == [], 'A thread outlived the test'


@pytest.fixture(autouse=True)
def print_store_elsewhere(tmp_path, monkeypatch):
    # Also where a test switches it on without a folder of its own
    monkeypatch.setattr(print_store, 'FOLDER', str(tmp_path / 'print-store'))


@pytest.fixture(autouse=True)
def only_this_host(monkeypatch):
    """The tests connect to this host only: a connection elsewhere, e.g. to
    an address a check should have refused, fails and fails the test. The
    addresses tried are yielded."""
    tried = []
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex

    def elsewhere(sock, address):
        # Nor to printers on Bluetooth, the tests fake them
        if sock.family == getattr(socket, 'AF_BLUETOOTH', None):
            return True
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return False
        try:
            return not ipaddress.ip_address(str(address[0]).split('%')[0]).is_loopback
        except ValueError:
            return True

    def checked(real):
        def to(sock, address):
            if elsewhere(sock, address):
                tried.append(tuple(address[:2]))
                raise OSError(errno.ENETUNREACH, f'The tests reach no other host than this one, not {address[0]}')
            return real(sock, address)
        return to
    monkeypatch.setattr(socket.socket, 'connect', checked(connect))
    monkeypatch.setattr(socket.socket, 'connect_ex', checked(connect_ex))
    yield tried
    assert tried == [], f'A test tried to connect to {tried}'


@pytest.fixture(autouse=True)
def printer_output(tmp_path, monkeypatch):
    isolate(monkeypatch.setattr, str(tmp_path))
    # Status requests the printers of other tests left unanswered are dropped
    monkeypatch.setattr(usb, '_unanswered', {})
    monkeypatch.setattr(usb, '_asked', {})
    monkeypatch.setattr(usb, '_retry_answered', set())
    monkeypatch.setattr(usb, '_setting_unanswered', {})
    monkeypatch.setattr(escpos, '_asked', {})


@pytest.fixture(autouse=True)
def no_known_printers(monkeypatch, no_thread_left):
    # What one test found stays out of the next
    monkeypatch.setattr(printer, '_bluetooth_thread', None)
    monkeypatch.setattr(printer, '_cached_printers', [])
    monkeypatch.setattr(printer, '_found', {})
    monkeypatch.setattr(printer, '_cached_hints', [])
    monkeypatch.setattr(printer, '_cached_unknown', [])
    monkeypatch.setattr(devices, '_usb_device_ids', {})
    monkeypatch.setattr(devices, '_usb_firsts', {})
    monkeypatch.setattr(printer, '_bluetooth_unknown', {})
    monkeypatch.setattr(printer, '_last_scan_ts', 0)
    monkeypatch.setattr(printer, '_scan_began', 0.0)
    monkeypatch.setattr(printer, '_bluetooth_searches', 0)
    monkeypatch.setattr(printer, '_searches_listed', 0)
    monkeypatch.setattr(printer, '_last_states', {})
    monkeypatch.setattr(printer, '_last_told', None)
    monkeypatch.setattr(printer, '_status_queries', {})
    monkeypatch.setattr(devices, 'status_cache', {})
    monkeypatch.setattr(brother_network, '_told_models', {})
    monkeypatch.setattr(brother_network, '_snmp_unavailable', {})
    monkeypatch.setattr(brother_network, '_answered_by', {})
    monkeypatch.setattr(devices, 'saving_energy', frozenset())
    monkeypatch.setattr(base, '_last_answers', {})
    monkeypatch.setattr(transports, '_kept', {})
    monkeypatch.setattr(transports, '_paged_through', {})
    monkeypatch.setattr(transports, '_read_again', {})
    monkeypatch.setattr(transports, '_closed', {})
    monkeypatch.setattr(devices, '_unreached', {})
    monkeypatch.setattr(devices, 'classic_search', threading.Event())
    monkeypatch.setattr(escpos_driver, '_told', {})
    monkeypatch.setattr(devices, '_unanswered', {})
    monkeypatch.setattr(devices, '_looked_for', {})
    monkeypatch.setattr(devices, 'looked', 0.0)
    monkeypatch.setattr(devices, 'asked_to_look', 0.0)
    monkeypatch.setattr(devices, 'loaded', 0.0)
    monkeypatch.setattr(devices, 'retried', 0.0)
    monkeypatch.setattr(devices, '_forgotten', {})
    monkeypatch.setattr(bluetooth, 'heard_by', {})
    monkeypatch.setattr(bluetooth, '_sought', {})
    monkeypatch.setattr(bluetooth, '_random', {})
    monkeypatch.setattr(bluetooth, '_guessed', set())
    monkeypatch.setattr(bluetooth, '_random_next', {})
    monkeypatch.setattr(bluetooth, '_refused', {})
    monkeypatch.setattr(bluetooth, '_read', None)
    monkeypatch.setattr(bluetooth, '_told_unreadable', False)
    yield
    # The links to its Bluetooth printers are closed, before no_thread_left looks
    for link in list(transports._kept.values()):
        link.close()
    # A search on Bluetooth the test started ended with it, before monkeypatch forgets it
    search = printer._bluetooth_thread
    search_ended()
    assert search is None or not search.is_alive(), 'A search on Bluetooth outlived the test'


@pytest.fixture(autouse=True)
def shared_printers(monkeypatch, no_known_printers):
    # Printers shared over USB/IP stay imported, each test begins without any
    printers = {}
    monkeypatch.setattr(usbip, '_printers', printers)
    monkeypatch.setattr(usbip, '_unreachable', {})
    monkeypatch.setattr(usbip, '_device_ids', {})
    monkeypatch.setattr(usbip, '_released', {})
    yield
    close_shared(printers)


@pytest.fixture(autouse=True)
def jobs_end_before_the_answer(request, monkeypatch, only_this_host, shared_printers):
    """A print request is answered once its job ended, so that a test reads
    what was printed right after it. Tests of the queue itself use queued.
    After the fixtures it names, so that a job still running ends before
    they close its printer and look for what the test left."""
    print_queue.reset()
    if 'queued' not in request.fixturenames:
        add = print_queue.add

        def ended(*args, **kwargs):
            job = add(*args, **kwargs)
            job.done.wait(60)
            return job
        monkeypatch.setattr(print_queue, 'add', ended)
    yield
    print_queue.reset()


@pytest.fixture
def queued():
    """Print requests are answered once their job is in the queue."""
