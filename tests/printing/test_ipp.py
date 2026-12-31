"""Status of network printers over IPP, with answers recorded from a
QL-810W and a fake printer for the network part."""
import datetime
import http.client
import io
import os
import socket
import ssl
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import count

import pytest

from app import create_app
from app.labeldesigner import ipp, printer
from app.labeldesigner.drivers import devices, reach
from app.labeldesigner.drivers.brother import network
from app.labeldesigner.drivers.brother import usb
from tests.helpers import Answering, make_client, outcome, route_table, within
from tests.printing.test_reach import names  # noqa: F401

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'fixtures', 'ipp')


def fixture(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), 'rb') as f:
        return f.read()


def attribute(tag: int, name: str, value: bytes) -> bytes:
    return struct.pack('>BH', tag, len(name)) + name.encode() + struct.pack('>H', len(value)) + value


def response(*attributes: bytes, status: int = 0) -> bytes:
    """An IPP answer with the given printer attributes."""
    return struct.pack('>BBHI', 2, 0, status, 1) + b'\x04' + b''.join(attributes) + b'\x03'


def keywords(name: str, *values: str) -> bytes:
    return b''.join(attribute(ipp.TAG_KEYWORD, name if i == 0 else '', value.encode()) for i, value in enumerate(values))


def state(value: int) -> bytes:
    return attribute(ipp.TAG_ENUM, 'printer-state', struct.pack('>i', value))


def media(x: int, y: int | None, media_type: str) -> bytes:
    """media-col-ready with the size in hundredths of a millimeter."""
    def member(name, tag, value):
        return attribute(ipp.TAG_MEMBER_NAME, '', name.encode()) + attribute(tag, '', value)
    size = member('x-dimension', ipp.TAG_INTEGER, struct.pack('>i', x))
    if y is not None:
        size += member('y-dimension', ipp.TAG_INTEGER, struct.pack('>i', y))
    return (attribute(ipp.TAG_BEGIN_COLLECTION, 'media-col-ready', b'')
            + member('media-type', ipp.TAG_KEYWORD, media_type.encode())
            + attribute(ipp.TAG_MEMBER_NAME, '', b'media-size') + attribute(ipp.TAG_BEGIN_COLLECTION, '', b'')
            + size + attribute(ipp.TAG_END_COLLECTION, '', b'')
            + attribute(ipp.TAG_END_COLLECTION, '', b''))


def test_ready_ql_810w_is_decoded():
    attributes = ipp.decode_response(fixture('ql810w-ready-62x29.bin'))
    assert attributes['printer-make-and-model'] == 'Brother QL-810W'
    assert attributes['printer-state'] == ipp.IDLE
    assert attributes['printer-state-reasons'] == 'none'
    loaded = attributes['media-col-ready']
    assert loaded['media-type'] == 'labels'
    assert loaded['media-size'] == {'x-dimension': 2900, 'y-dimension': 6200}
    assert loaded['media-source-properties']['media-source-feed-direction'] == 'long-edge-first'
    # Several values become a list
    assert 'om_brother-label-62x100mm_62x100mm' in attributes['media-supported']
    # The 62 mm wide DK-11209, as the USB status reports it
    assert ipp.loaded_media(loaded) == (62, 29, 'Die-cut labels')
    assert ipp.state_errors(attributes) == []


def test_address_labels_are_fed_short_edge_first():
    # DK-11201: the 29 mm side runs across the print head
    attributes = ipp.decode_response(fixture('ql810w-ready-29x90.bin'))
    loaded = attributes['media-col-ready']
    assert loaded['media-source-properties']['media-source-feed-direction'] == 'short-edge-first'
    assert ipp.loaded_media(loaded) == (29, 90, 'Die-cut labels')


def test_stopped_ql_810w_reports_an_error():
    # After a job for endless labels on a die-cut roll
    attributes = ipp.decode_response(fixture('ql810w-stopped-other-error.bin'))
    assert attributes['printer-state'] == ipp.STOPPED
    assert ipp.state_errors(attributes) == ['See the lights or display of the printer']


def test_open_cover_of_a_ql_810w():
    # The QL-810W gives no reason more specific than "other"
    attributes = ipp.decode_response(fixture('ql810w-cover-open.bin'))
    assert attributes['printer-state'] == ipp.STOPPED
    assert ipp.state_errors(attributes) == ['See the lights or display of the printer']
    # The labels are still named
    assert ipp.loaded_media(attributes['media-col-ready']) == (62, 29, 'Die-cut labels')


def test_endless_roll_in_a_ql_810w_is_not_reported():
    # media-ready is empty and media-col-ready missing, the label designer
    # must not offer a label instead
    attributes = ipp.decode_response(fixture('ql810w-ready-endless.bin'))
    assert attributes['media-ready'] == ''
    assert 'media-col-ready' not in attributes
    assert ipp.loaded_media(attributes.get('media-col-ready')) == (None, 0, None)
    assert ipp.state_errors(attributes) == []


def test_request_asks_for_the_status_attributes():
    request = ipp.encode_request('ipp://192.0.2.1:631/ipp/print')
    assert request[:4] == b'\x02\x00\x00\x0b'
    attributes = ipp.decode_response(request)
    assert attributes['printer-uri'] == 'ipp://192.0.2.1:631/ipp/print'
    assert attributes['requested-attributes'] == list(ipp.STATUS_ATTRIBUTES)


# A Print-Job request as RFC 8010 encodes it, request-id 7. Each attribute is
# its value-tag, name-length, name, value-length and value (3.1.4), further
# values of one attribute have no name (3.1.5).
PRINT_JOB_REQUEST = (
    # version-number 2.0, operation-id Print-Job, request-id (3.1.1, 3.1.2, RFC 8011 4.2.1)
    b'\x02\x00' b'\x00\x02' b'\x00\x00\x00\x07'
    # operation-attributes-tag (3.5.1), charset, naturalLanguage and uri
    # first (RFC 8011 4.1.4, 4.1.5), then nameWithoutLanguage and
    # mimeMediaType (3.5.2, RFC 8011 4.2.1.1)
    b'\x01'
    b'\x47\x00\x12attributes-charset\x00\x05utf-8'
    b'\x48\x00\x1battributes-natural-language\x00\x02en'
    b'\x45\x00\x0bprinter-uri\x00\x1dipp://192.0.2.1:631/ipp/print'
    b'\x42\x00\x14requesting-user-name\x00\x09labelburg'
    b'\x42\x00\x08job-name\x00\x09Labelburg'
    b'\x49\x00\x0fdocument-format\x00\x10image/pwg-raster'
    # job-attributes-tag; media-col a collection (3.1.6): begCollection
    # without a value, each member a memberAttrName with its name as the
    # value and its value without a name, endCollection without name and
    # value. media-size in hundredths of a millimeter, 4 x 6 in, and no
    # margins (PWG 5100.7).
    b'\x02'
    b'\x34\x00\x09media-col\x00\x00'
    b'\x4a\x00\x00\x00\x0amedia-size' b'\x34\x00\x00\x00\x00'
    b'\x4a\x00\x00\x00\x0bx-dimension' b'\x21\x00\x00\x00\x04\x00\x00\x27\xb0'
    b'\x4a\x00\x00\x00\x0by-dimension' b'\x21\x00\x00\x00\x04\x00\x00\x3b\x88'
    b'\x37\x00\x00\x00\x00'
    b'\x4a\x00\x00\x00\x13media-bottom-margin' b'\x21\x00\x00\x00\x04\x00\x00\x00\x00'
    b'\x4a\x00\x00\x00\x11media-left-margin' b'\x21\x00\x00\x00\x04\x00\x00\x00\x00'
    b'\x4a\x00\x00\x00\x12media-right-margin' b'\x21\x00\x00\x00\x04\x00\x00\x00\x00'
    b'\x4a\x00\x00\x00\x10media-top-margin' b'\x21\x00\x00\x00\x04\x00\x00\x00\x00'
    b'\x37\x00\x00\x00\x00'
    # print-scaling, a keyword (PWG 5100.16)
    b'\x44\x00\x0dprint-scaling\x00\x04none'
    # end-of-attributes-tag, the document follows
    b'\x03'
)

GET_JOB_ATTRIBUTES_REQUEST = (
    # operation-id Get-Job-Attributes, request-id 8 (RFC 8011 4.3.4)
    b'\x02\x00' b'\x00\x09' b'\x00\x00\x00\x08'
    b'\x01'
    b'\x47\x00\x12attributes-charset\x00\x05utf-8'
    b'\x48\x00\x1battributes-natural-language\x00\x02en'
    b'\x45\x00\x0bprinter-uri\x00\x1dipp://192.0.2.1:631/ipp/print'
    # The job by printer-uri and job-id (RFC 8011 4.3.4.1), an integer
    b'\x21\x00\x06job-id\x00\x04\x00\x00\x00\x2a'
    b'\x42\x00\x14requesting-user-name\x00\x09labelburg'
    # Two keywords, the second without a name (3.1.5)
    b'\x44\x00\x14requested-attributes\x00\x09job-state'
    b'\x44\x00\x00\x00\x11job-state-reasons'
    b'\x03'
)


def test_print_job_request_as_rfc_8010_encodes_it(monkeypatch):
    monkeypatch.setattr(ipp, '_request_ids', count(7))
    assert ipp.encode_print_job('ipp://192.0.2.1:631/ipp/print', 'image/pwg-raster', (10160, 15240)) == PRINT_JOB_REQUEST


def test_get_job_attributes_request_as_rfc_8010_encodes_it(monkeypatch):
    monkeypatch.setattr(ipp, '_request_ids', count(8))
    assert ipp.encode_get_job_attributes('ipp://192.0.2.1:631/ipp/print', 42) == GET_JOB_ATTRIBUTES_REQUEST


def test_print_job_request_decodes_as_sent():
    attributes = ipp.decode_response(PRINT_JOB_REQUEST)
    assert attributes['media-col'] == {'media-size': {'x-dimension': 10160, 'y-dimension': 15240}, 'media-bottom-margin': 0,
                                       'media-left-margin': 0, 'media-right-margin': 0, 'media-top-margin': 0}
    assert (attributes['document-format'], attributes['print-scaling']) == ('image/pwg-raster', 'none')


def test_resolutions_are_decoded():
    # 300 dpi across and along, units 3 dots per inch (RFC 8010 3.9)
    answer = response(attribute(ipp.TAG_RESOLUTION, 'printer-resolution-default', struct.pack('>iib', 300, 300, 3)))
    assert ipp.decode_response(answer)['printer-resolution-default'] == (300, 300, ipp.DOTS_PER_INCH)


def test_a_refused_request_tells_its_status():
    with pytest.raises(ipp.IPPError) as refused:
        ipp.decode_response(response(status=0x040A))
    assert refused.value.status == 0x040A


@pytest.mark.parametrize('device, printer', [
    ('ipp://printer.local/ipp/print', ipp.Printer(False, 'printer.local', 631, '/ipp/print')),
    ('IPP://Printer.local', ipp.Printer(False, 'printer.local', 631, '/ipp/print')),
    ('ipps://192.0.2.5:8631/ipp/print/zebra', ipp.Printer(True, '192.0.2.5', 8631, '/ipp/print/zebra')),
    ('ipp://[fd00::5]/printers/dymo', ipp.Printer(False, 'fd00::5', 631, '/printers/dymo')),
    ('cups://Dymo_LabelWriter_450', ipp.Printer(False, 'localhost', 631, '/printers/Dymo_LabelWriter_450')),
    # A port given is taken as it is
    ('ipp://printer.local:0/ipp/print', ipp.Printer(False, 'printer.local', 0, '/ipp/print')),
])
def test_printers_on_ipp_by_their_address(device, printer):
    assert ipp.is_address(device)
    assert ipp.printer_at(device) == printer


def test_printer_uris():
    assert ipp.Printer(True, 'fd00::5', 631, '/ipp/print').uri == 'ipps://[fd00::5]:631/ipp/print'
    assert ipp.printer_at('cups://dymo').uri == 'ipp://localhost:631/printers/dymo'


@pytest.mark.parametrize('device', ['tcp://192.0.2.1', 'ipp:///ipp/print', 'ipp://printer:99999/ipp/print', None])
def test_no_printers_on_ipp(device):
    with pytest.raises(ipp.NotOnIpp, match=f'^{ipp.NOT_ON_IPP}$'):
        ipp.printer_at(device)


@pytest.mark.parametrize('device', [
    # Another server at an allowed host, e.g. the API of Docker
    'ipp://127.0.0.1:2375/containers/labelburg/kill', 'ipp://printer.local/', 'ipp://printer.local/admin',
    'ipp://printer.local/ipp/../containers/labelburg', 'ipp://printer.local/printers/./x', 'ipp://printer.local/ipp%2f..',
    'ipp://printer.local/ipp/print?x=1', 'ipp://printer.local/ipp/print#x', 'cups://..',
    'ipp://ricoh.local/printer', 'ipp://printer.local/ipp/print/', 'ipp://printer.local/printers/x/.printer',
])
def test_printers_on_ipp_are_asked_at_their_paths_only(device):
    with pytest.raises(ipp.NotOnIpp):
        ipp.printer_at(device)


@pytest.mark.parametrize('device', ['ipp://printer.local/ipp', 'ipp://printer.local/ipp/print/Zebra_ZD421', 'ipps://printer.local/classes/Labels',
                                    'cups://Zebra.ZD421'])
def test_paths_of_printers_on_ipp(device):
    assert ipp.printer_at(device).path.startswith(('/ipp', '/printers/', '/classes/'))


@pytest.mark.parametrize('device', ['ipp://printer.local:9100/ipp/print', 'ipps://printer.local:515', 'ipp://printer.local:6101/printers/x'])
def test_raw_ports_are_never_asked_over_ipp(device):
    # A request there would be printed as text
    with pytest.raises(ipp.RawPort):
        ipp.printer_at(device)


class Recording:
    """An IPP server on localhost that keeps each request with its path and
    content type and answers with self.answer, over TLS with context."""

    def __init__(self, context: ssl.SSLContext | None = None):
        self.requests, self.answer = [], response()
        kept = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                kept.requests.append((self.path, self.headers['Content-Type'],
                                      self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(200)
                self.send_header('Content-Type', 'application/ipp')
                self.end_headers()
                self.wfile.write(kept.answer)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        if context:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def recording():
    server = Recording()
    yield server
    server.close()


def job(job_id: int, job_state: int) -> bytes:
    """An answer naming a job and its state."""
    return struct.pack('>BBHI', 2, 0, 0, 1) + b'\x02' + attribute(ipp.TAG_INTEGER, 'job-id', struct.pack('>i', job_id)) + \
        attribute(ipp.TAG_ENUM, 'job-state', struct.pack('>i', job_state)) + b'\x03'


def test_a_document_is_printed_after_its_request(recording, monkeypatch):
    recording.answer = job(42, ipp.PENDING)
    printer = ipp.Printer(False, '127.0.0.1', recording.port, '/ipp/print/zebra')
    monkeypatch.setattr(ipp, '_request_ids', count(7))
    request = ipp.encode_print_job(printer.uri, 'image/png', (10160, 15240))
    monkeypatch.setattr(ipp, '_request_ids', count(7))
    answer = ipp.print_job(printer, 'image/png', (10160, 15240), b'PNG data', 5)
    assert (answer['job-id'], answer['job-state']) == (42, ipp.PENDING)
    (path, kind, body), = recording.requests
    assert (path, kind, body) == ('/ipp/print/zebra', 'application/ipp', request + b'PNG data')
    assert ipp.decode_response(body)['printer-uri'] == f'ipp://127.0.0.1:{printer.port}/ipp/print/zebra'


def test_the_state_of_a_job_is_asked(recording):
    recording.answer = job(42, ipp.COMPLETED)
    printer = ipp.Printer(False, '127.0.0.1', recording.port, '/ipp/print')
    assert ipp.get_job_attributes(printer, 42)['job-state'] == ipp.COMPLETED
    asked = ipp.decode_response(recording.requests[0][2])
    assert (asked['job-id'], asked['requested-attributes']) == (42, ['job-state', 'job-state-reasons'])


def _self_signed(tmp_path):
    """A certificate and key as a printer makes them for itself."""
    pytest.importorskip('cryptography')
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'printer.local')])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
                   .sign(key, hashes.SHA256()))
    path = tmp_path / 'printer.pem'
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                     + certificate.public_bytes(serialization.Encoding.PEM))
    return str(path)


def test_ipps_takes_the_certificate_of_the_printer(tmp_path):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(_self_signed(tmp_path))
    printer = Recording(context)
    try:
        printer.answer = response(attribute(0x41, 'printer-make-and-model', b'Zebra ZD421'))
        attributes = ipp.get_printer_attributes('127.0.0.1', printer.port, tls=True)
        assert attributes['printer-make-and-model'] == 'Zebra ZD421'
        assert ipp.decode_response(printer.requests[0][2])['printer-uri'] == f'ipps://127.0.0.1:{printer.port}/ipp/print'
    finally:
        printer.close()


@pytest.mark.parametrize('reasons, expected', [
    (['none'], []),
    (['cover-open-error'], ['The cover is open']),
    (['media-empty-error', 'media-needed'], ['There are no labels in the printer']),
    # Warnings and reports do not stop the printer
    (['media-low-warning', 'other-report'], []),
    (['toner-gone-error'], ['The printer reports "toner-gone"']),
])
def test_reasons_that_stop_the_printer(reasons, expected):
    attributes = ipp.decode_response(response(state(ipp.STOPPED if expected else ipp.IDLE), keywords('printer-state-reasons', *reasons)))
    assert ipp.state_errors(attributes) == expected


def test_stopped_printer_without_reason():
    # A QL-810W at the end of every job, no error
    attributes = ipp.decode_response(response(state(ipp.STOPPED), keywords('printer-state-reasons', 'none')))
    assert ipp.state_errors(attributes) == []


@pytest.mark.parametrize('x, y, media_type, expected', [
    (6200, None, 'continuous', (62, 0, 'Continuous length tape')),
    (2900, 0, 'roll', (29, 0, 'Continuous length tape')),
    (6200, 10000, 'labels', (62, 100, 'Die-cut labels')),
])
def test_loaded_media(x, y, media_type, expected):
    attributes = ipp.decode_response(response(media(x, y, media_type)))
    assert ipp.loaded_media(attributes['media-col-ready']) == expected


def test_error_status_is_refused():
    with pytest.raises(ipp.IPPError, match='0x0400'):
        ipp.decode_response(response(status=0x0400))


@pytest.mark.parametrize('body, message', [
    # The length of the value cut off after the name
    (bytes([ipp.TAG_KEYWORD]) + struct.pack('>H', 4) + b'abcd' + b'\x00', 'cut off'),
    (attribute(ipp.TAG_MEMBER_NAME, '', b'x'), 'outside a collection'),
    (attribute(ipp.TAG_END_COLLECTION, '', b''), 'outside a collection'),
], ids=['value cut off', 'member name', 'end of a collection'])
def test_broken_answer_is_refused(body, message):
    with pytest.raises(ipp.IPPError, match=message):
        ipp.decode_response(struct.pack('>BBHI', 2, 0, 0, 1) + b'\x04' + body)


@pytest.fixture
def fake_printer(monkeypatch):
    """An IPP server on localhost that answers with what the test sets:
    'body', or the answers in 'bodies' one after the other, the last one
    again and again."""
    answer = {'body': b'', 'bodies': [], 'status': 200, 'requests': 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            answer['requests'] += 1
            body = answer['bodies'].pop(0) if len(answer['bodies']) > 1 else (answer['bodies'] or [answer['body']])[0]
            self.send_response(answer['status'])
            self.send_header('Content-Type', 'application/ipp')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(network, 'IPP_PORT', server.server_port)
    monkeypatch.setattr(devices, 'status_cache', {})
    # No SNMP, unless a test brings an agent
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as unused:
        unused.bind(('127.0.0.1', 0))
        monkeypatch.setattr(network, 'SNMP_PORT', unused.getsockname()[1])
    monkeypatch.setattr(network, '_snmp_unavailable', {})
    yield answer
    server.shutdown()
    server.server_close()


def test_a_document_of_a_file_is_read_in_large_blocks(fake_printer):
    # e.g. 90 MB of PWG raster on a Raspberry Pi
    class Counted(io.BytesIO):
        reads = 0

        def read(self, size=-1):
            Counted.reads += 1
            return super().read(size)
    fake_printer['body'] = response(attribute(ipp.TAG_INTEGER, 'job-id', struct.pack('>i', 42)))
    printer_ = ipp.Printer(False, '127.0.0.1', network.IPP_PORT, ipp.DEFAULT_PATH)
    ipp.print_job(printer_, 'image/pwg-raster', (21000, 29700), Counted(bytes(3 << 20)), 5.0)
    assert Counted.reads <= 5


def test_network_printer_status(fake_printer):
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    app = create_app()
    app.config['PRINTER_PRINTER'] = 'tcp://127.0.0.1'
    status = app.test_client().get('/labeldesigner/api/printer_status').get_json()
    assert status['printers'][0]['path'] == 'tcp://127.0.0.1'
    for key, value in {'model': 'QL-810W', 'media_width': 62, 'media_length': 29, 'media_type': 'Die-cut labels',
                       'errors': [], 'red_support': True}.items():
        assert status[key] == value
        assert status['printers'][0][key] == value


def test_network_printer_without_ipp(monkeypatch):
    # Printers that only take jobs on port 9100 refuse the connection
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        port = unused.getsockname()[1]
    monkeypatch.setattr(network, 'IPP_PORT', port)
    status = network.query_network_status('tcp://127.0.0.1', 'QL-720NW')
    assert status['model'] == 'QL-720NW' and status['errors'] == [] and status['media_width'] is None


def test_network_printer_that_does_not_answer_keeps_its_last_status(fake_printer, monkeypatch):
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    network.query_network_status('tcp://127.0.0.1', 'QL-800')

    def no_answer(*args, **kwargs):
        raise TimeoutError('timed out')
    monkeypatch.setattr(ipp, 'get_printer_attributes', no_answer)
    app = create_app()
    app.config['PRINTER_PRINTER'] = 'tcp://127.0.0.1'
    status = app.test_client().get('/labeldesigner/api/printer_status').get_json()
    assert status['errors'] == ['The printer does not answer']
    assert (status['model'], status['media_width'], status['media_length']) == ('QL-810W', 62, 29)


READY = response(attribute(0x41, 'printer-make-and-model', b'Brother QL-800'), state(ipp.IDLE), keywords('printer-state-reasons', 'none'))
PRINTING = response(attribute(0x41, 'printer-make-and-model', b'Brother QL-800'), state(ipp.PROCESSING), keywords('printer-state-reasons', 'none'))
# What a QL-810W reported for a label it printed: printing for 3 s, briefly
# stopped without a reason, then idle
STOPPED = response(attribute(0x41, 'printer-make-and-model', b'Brother QL-800'), state(ipp.STOPPED), keywords('printer-state-reasons', 'none'))
COVER_OPEN = response(attribute(0x41, 'printer-make-and-model', b'Brother QL-800'), state(ipp.STOPPED), keywords('printer-state-reasons', 'cover-open-error'))


@pytest.fixture
def network_job(fake_printer, monkeypatch, tmp_path):
    """Print on a network printer at 127.0.0.1: the IPP answers come from
    the fake printer, what is sent to port 9100 is collected. With the
    client that prints."""
    from tests.helpers import EXAMPLE_FORMDATA, make_client
    sent = []
    monkeypatch.setattr(network, 'send', lambda data, device: sent.append(device))
    monkeypatch.setattr(network, 'NETWORK_JOB_POLL', 0.01)
    client = make_client(tmp_path)

    def print_label():
        return client.post('/labeldesigner/api/print', data=dict(EXAMPLE_FORMDATA, printer='tcp://127.0.0.1'))
    return fake_printer, sent, print_label, client


def test_job_waits_until_the_network_printer_finished(network_job):
    answer, sent, print_label, client = network_job
    answer['bodies'] = [READY, PRINTING, PRINTING, STOPPED, READY]
    response = print_label()
    assert outcome(client, response) == ('printed', '')
    assert sent == ['tcp://127.0.0.1']
    # Checked before, then asked until it was idle again
    assert answer['requests'] == 5


@pytest.mark.parametrize('speed, success', [(1, True), (1e6, False)])
def test_network_job_waits_as_long_as_its_labels_take(network_job, monkeypatch, speed, success):
    # Besides the time any job may take, as long as the labels take at the
    # slowest printers
    answer, sent, print_label, client = network_job
    monkeypatch.setattr(network, 'NETWORK_JOB_TIMEOUT', 0)
    monkeypatch.setattr(usb, 'SLOWEST_PRINT_SPEED', speed)
    answer['bodies'] = [READY, PRINTING, PRINTING, PRINTING, READY]
    response = print_label()
    if success:
        assert outcome(client, response) == ('printed', '')
    else:
        assert outcome(client, response) == (
            'failed', 'The printer did not report that it finished the label, check whether it was printed')


def test_network_printer_error_after_the_job_is_reported(network_job):
    answer, sent, print_label, client = network_job
    answer['bodies'] = [READY, PRINTING, fixture('ql810w-stopped-other-error.bin')]
    response = print_label()
    assert (response.status_code, outcome(client, response)) == (200, ('failed', 'The printer reports: See the lights or display of the printer'))


def test_job_is_not_sent_to_a_network_printer_with_an_error(network_job):
    answer, sent, print_label, client = network_job
    answer['bodies'] = [COVER_OPEN]
    response = print_label()
    assert (response.status_code, outcome(client, response)) == (200, ('failed', 'The printer reports: The cover is open'))
    assert sent == []


def test_network_printer_without_ipp_prints_as_before(network_job, monkeypatch):
    answer, sent, print_label, client = network_job
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        monkeypatch.setattr(network, 'IPP_PORT', unused.getsockname()[1])
    assert outcome(client, print_label()) == ('printed', '')
    assert sent == ['tcp://127.0.0.1']


def _announced(address, service, port, model):
    return {'name': f'Brother {model}.{service}', 'service': service, 'address': address, 'port': port,
            'txt': {'ty': f'Brother {model}', 'usb_mdl': model}}


def test_announced_label_printers_are_detected(fake_printer, monkeypatch):
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    monkeypatch.setattr(printer, 'NETWORK_DISCOVERY', True)
    monkeypatch.setattr(printer, '_discovered', None)
    # Right after the start of a container the monotonic clock is small
    monkeypatch.setattr(usb.time, 'monotonic', lambda: 5.0)
    monkeypatch.setattr(printer, '_last_scan_ts', 0)
    monkeypatch.setattr(printer.mdns, 'discover', lambda: [
        _announced('127.0.0.1', '_pdl-datastream._tcp.local', 9100, 'QL-810W'),
        _announced('127.0.0.1', '_ipp._tcp.local', 631, 'QL-810W'),
        # Office printers are not offered
        _announced('192.0.2.7', '_pdl-datastream._tcp.local', 9100, 'MFC-L3760CDW series'),
    ])
    app = create_app()
    app.config['PRINTER_PRINTER'] = '?'
    status = app.test_client().get('/labeldesigner/api/printer_status').get_json()
    assert [(p['path'], p['model']) for p in status['printers']] == [('tcp://127.0.0.1', 'QL-810W'), ('simulation', 'QL-800')]
    assert status['printers'][0]['media_width'] == 62


def test_a_request_without_a_model_takes_the_one_the_search_found(fake_printer, monkeypatch, tmp_path):
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    monkeypatch.setattr(printer, 'NETWORK_DISCOVERY', True)
    monkeypatch.setattr(printer, '_discovered', None)
    monkeypatch.setattr(printer.mdns, 'discover', lambda: [_announced('127.0.0.1', '_ipp._tcp.local', 631, 'QL-810W')])
    client = make_client(tmp_path, empty_repo=True, model='QL-700', printer='?')
    assert client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]['path'] == 'tcp://127.0.0.1'
    # Red and black tape: the QL-810W takes it, the QL-700 configured does not
    answer = client.post('/labeldesigner/api/settings', data={'printer': 'tcp://127.0.0.1', 'label_size': '62red'})
    assert (answer.status_code, answer.get_json().get('settings')) == (200, {'label_size': '62red'})


def test_arp_candidate_that_is_no_label_printer_is_dropped(fake_printer, monkeypatch, tmp_path):
    # The MAC prefix belongs to a Wi-Fi module, also used in other devices
    arp = tmp_path / 'arp'
    arp.write_text('IP address       HW type     Flags       HW address            Mask     Device\n'
                   '127.0.0.1        0x1         0x2         ac:f2:3c:00:00:01     *        eth0\n')
    monkeypatch.setattr(devices, 'ARP_TABLE', str(arp))
    monkeypatch.setattr(printer, '_last_scan_ts', 0)
    fake_printer['body'] = response(attribute(0x41, 'printer-make-and-model', b'Brother MFC-L3760CDW series'), state(ipp.IDLE))
    app = create_app()
    app.config['PRINTER_PRINTER'] = '?'
    status = app.test_client().get('/labeldesigner/api/printer_status').get_json()
    assert [p['path'] for p in status['printers']] == ['simulation']
    # A label printer with that prefix is kept
    monkeypatch.setattr(printer, '_last_scan_ts', 0)
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    status = app.test_client().get('/labeldesigner/api/printer_status').get_json()
    assert [p['path'] for p in status['printers']] == ['tcp://127.0.0.1', 'simulation']


def test_arp_entry_of_an_address_routed_through_a_gateway_is_no_candidate(fake_printer, monkeypatch, tmp_path):
    # Left of an address the printer had before, which the kernel never asks again
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    arp = tmp_path / 'arp'
    arp.write_text('IP address       HW type     Flags       HW address            Mask     Device\n'
                   '127.0.0.2        0x1         0x2         ac:f2:3c:00:00:01     *        lo\n'
                   '127.0.0.1        0x1         0x2         ac:f2:3c:00:00:01     *        lo\n')
    monkeypatch.setattr(devices, 'ARP_TABLE', str(arp))
    monkeypatch.setattr(devices, 'ROUTE_TABLE', route_table(tmp_path, ('lo', '0.0.0.0', '127.0.0.9', '0.0.0.0', 0),
                                                            ('lo', '127.0.0.1', '0.0.0.0', '255.255.255.255', 0)))
    monkeypatch.setattr(printer, '_last_scan_ts', 0)
    app = create_app()
    app.config['PRINTER_PRINTER'] = '?'
    status = app.test_client().get('/labeldesigner/api/printer_status').get_json()
    assert [p['path'] for p in status['printers']] == ['tcp://127.0.0.1', 'simulation']


def endless_chunks(pause):
    def send(connection):
        connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/ipp\r\nTransfer-Encoding: chunked\r\n\r\n')
        while True:
            connection.sendall(b'4000\r\n' + bytes(0x4000) + b'\r\n')
            time.sleep(pause)
    return send


def trickling_headers(connection):
    connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/ipp\r\nX-Slow: ')
    while True:
        connection.sendall(b'a')
        time.sleep(0.05)


def too_long(connection):
    connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/ipp\r\nContent-Length: 1000000000\r\n\r\n')
    while True:
        connection.sendall(bytes(4096))
        time.sleep(0.05)


@pytest.mark.parametrize('send', [endless_chunks(0), endless_chunks(0.05), trickling_headers, too_long])
def test_answers_without_end_are_given_up(send):
    printer = Answering(send)
    try:
        started = time.monotonic()
        with pytest.raises((ipp.IPPError, OSError)):
            within(5, lambda: ipp.get_printer_attributes('127.0.0.1', printer.port, timeout=0.5))
        assert time.monotonic() - started < 2
    finally:
        printer.close()


def collection_end(name: str = '') -> bytes:
    return attribute(ipp.TAG_END_COLLECTION, name, b'')


@pytest.mark.parametrize('body', [
    # A member name outside a collection, the end of one never begun
    response(attribute(ipp.TAG_MEMBER_NAME, '', b'x-dimension')),
    response(collection_end('media-col-ready')),
    # Cut off within a value
    response(attribute(ipp.TAG_KEYWORD, 'printer-state-reasons', b'none'))[:-3],
])
def test_malformed_answers_are_refused(body):
    with pytest.raises(ipp.IPPError):
        ipp.decode_response(body)


@pytest.mark.parametrize('attributes, width', [
    ({'media-col-ready': {'media-size': 'x'}}, None),
    ({'media-col-ready': {'media-size': {'x-dimension': 6200, 'y-dimension': 2900}, 'media-source-properties': 5,
                          'media-type': ['labels']}}, 62),
    ({'media-col-ready': [5]}, None),
    ({'printer-state-reasons': [5, None, {'a': 1}]}, None),
    ({'printer-state-reasons': 5}, None),
    ({'printer-make-and-model': 5, 'printer-state': 'idle'}, None),
])
def test_answers_of_strange_types_are_taken_as_telling_nothing(fake_printer, monkeypatch, attributes, width):
    fake_printer['body'] = b'ok'
    monkeypatch.setattr(ipp, 'decode_response', lambda data: attributes)
    status = network.query_network_status('tcp://127.0.0.1', 'QL-800')
    assert (status['model'], status['errors'], status['media_width']) == ('QL-800', [], width)
    assert network.printer_problem('tcp://127.0.0.1', 'QL-800') == ''


def slowly(names, seconds):
    names['slow.test'] = lambda: time.sleep(seconds) or ['127.0.0.1']


def test_a_printer_whose_name_resolves_slowly_is_asked(fake_printer, names):  # noqa: F811
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    slowly(names, 1.2)
    assert ipp.get_printer_attributes('slow.test', network.IPP_PORT, timeout=0.5)['printer-make-and-model'] == 'Brother QL-810W'


def test_an_answer_that_trickles_after_a_slow_name_is_given_up(names):  # noqa: F811
    printer = Answering(trickling_headers)
    slowly(names, 1.2)
    try:
        started = time.monotonic()
        with pytest.raises((ipp.IPPError, OSError)):
            within(8, lambda: ipp.get_printer_attributes('slow.test', printer.port, timeout=0.5))
        assert time.monotonic() - started < 3
    finally:
        printer.close()


def test_an_added_printer_whose_name_resolves_slowly_is_asked(fake_printer, names, monkeypatch):  # noqa: F811
    fake_printer['body'] = fixture('ql810w-ready-62x29.bin')
    slowly(names, 1.2)
    monkeypatch.setattr(reach, '_watched', {'slow.test': 'local'})
    assert ipp.get_printer_attributes('slow.test', network.IPP_PORT, timeout=0.5)['printer-make-and-model'] == 'Brother QL-810W'


@pytest.mark.parametrize('send', [lambda connection: None, too_long])
def test_a_request_taken_without_an_answer_is_told_apart(send):
    # Closed after the request, or no answer within the time given
    printer = Answering(send)
    target = ipp.Printer(False, '127.0.0.1', printer.port, '/ipp/print')
    try:
        with pytest.raises(ipp.Unanswered):
            within(5, lambda: ipp.print_job(target, 'image/png', (5000, 3000), b'PNG data', 0.5))
        # Without the time a job may take, as before
        with pytest.raises((OSError, http.client.HTTPException, ipp.IPPError)) as told:
            within(5, lambda: ipp.get_printer_attributes('127.0.0.1', printer.port, timeout=0.5))
        assert not isinstance(told.value, ipp.Unanswered)
    finally:
        printer.close()


def test_a_job_cut_off_while_it_is_sent_is_told_apart():
    # A printer that takes the connection and reads nothing
    server = socket.create_server(('127.0.0.1', 0))
    server.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    taken = []
    threading.Thread(target=lambda: taken.append(server.accept()[0]), daemon=True).start()
    target = ipp.Printer(False, '127.0.0.1', server.getsockname()[1], '/ipp/print')
    try:
        with pytest.raises(ipp.Unanswered):
            within(10, lambda: ipp.print_job(target, 'image/png', (5000, 3000), bytes(32 * 1024 * 1024), 0.5))
    finally:
        for connection in taken:
            connection.close()
        server.close()
