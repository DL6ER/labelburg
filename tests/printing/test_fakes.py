"""The fake printers and hosts on the network end with their test."""

import socket
import threading
import time

import pytest

from tests.helpers import Answering, threads_left
from tests.printing.test_adding import PrintPort
from tests.printing.test_dymo_550 import FakeNetworkLw5
from tests.printing.test_reach import Listener
from tests.printing.test_tspl import FakeNetworkTspl
from tests.printing.test_vc500w import FakeVC500W
from tests.printing.usbip_host import FakeHost, SharedDevice, TricklingHost


@pytest.mark.parametrize('fake', [
    pytest.param(lambda: Answering(lambda connection: None), id='Answering'),
    pytest.param(lambda: FakeHost(SharedDevice()), id='FakeHost'),
    FakeNetworkLw5, FakeNetworkTspl, FakeVC500W, Listener, PrintPort, TricklingHost,
])
def test_closed_while_a_client_is_connected(fake):
    # E.g. a job still queued, or a status query given up and not closed yet
    before = set(threading.enumerate())
    served = fake()
    with socket.create_connection(('127.0.0.1', served.port)):
        # Until it was accepted
        time.sleep(0.1)
        served.close()
        assert threads_left(before, 0.5) == []
