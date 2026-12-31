"""The MCP endpoint /mcp: its tools print through the API, with a cap, and
only on the label size the call expects."""

import base64
import io
import json
import os
import re

import pytest
from PIL import Image

from app import password
from app.labeldesigner import mcp_tools, print_queue, printer, printer_settings, tape
from app.labeldesigner.label import SMALL_CODE, SMALL_SIZED_CODE
from tests.helpers import _on_paper, make_client

HEADERS = {'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-06-18'}


@pytest.fixture(autouse=True)
def found(monkeypatch):
    # The network printers these tests name are known, as if the search found them
    monkeypatch.setattr('app.labeldesigner.routes.found_devices', lambda: {'tcp://192.0.2.10'})


@pytest.fixture
def client(tmp_path):
    client = make_client(tmp_path)
    client.application.config['PRINTERS'] = [('QL-800', 'simulation', 'Kitchen')]
    return client


def call(client, method, params=None, **headers):
    response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}},
                           headers={**HEADERS, **headers})
    return response.status_code, response.get_json(silent=True)


def tool(client, tool_name, **arguments):
    status, answer = call(client, 'tools/call', {'name': tool_name, 'arguments': arguments})
    assert status == 200
    return answer['result']


def printed(tmp_path):
    folder = tmp_path / 'simulated_labels'
    return len(os.listdir(folder)) if folder.exists() else 0


def test_tools_reading_are_marked_and_printing_ones_confirmed(client):
    status, answer = call(client, 'tools/list')
    tools = {t['name']: t for t in answer['result']['tools']}
    assert set(tools) == {'list_printers', 'list_labels', 'preview_label', 'print_label', 'print_text'}
    for name in ('list_printers', 'list_labels', 'preview_label'):
        assert tools[name]['annotations']['readOnlyHint'] is True
    for name in ('print_label', 'print_text'):
        assert tools[name]['annotations']['readOnlyHint'] is False
        assert tools[name]['_meta'] == {'anthropic/requiresUserInteraction': True}


def test_print_text_with_a_code_returns_the_image(client, tmp_path):
    result = tool(client, 'print_text', printer='Kitchen', label_size='62', count=2, lines=['Wi-Fi'],
                  code='WIFI:T:WPA;S:home;P:secret;;')
    assert not result.get('isError')
    assert result['content'][0]['text'].splitlines()[0] == 'Added 2 labels to the queue of Kitchen'
    image = Image.open(io.BytesIO(base64.b64decode(result['content'][1]['data'])))
    assert image.width > 0
    assert printed(tmp_path) == 2


def test_mcp_adds_to_the_queue(client, tmp_path, monkeypatch):
    sources = []
    add = print_queue.add

    def noted(*args, **kwargs):
        sources.append(kwargs['source'])
        return add(*args, **kwargs)
    monkeypatch.setattr(print_queue, 'add', noted)
    result = tool(client, 'print_label', name='QR-Example.json', printer='Kitchen', label_size='62', count=2)
    assert result['content'][0]['text'].splitlines()[0] == 'Added 2 labels of QR-Example.json to the queue of Kitchen'
    assert Image.open(io.BytesIO(base64.b64decode(result['content'][1]['data']))).width > 0
    result = tool(client, 'print_text', printer='Kitchen', label_size='62', count=1, lines=['Jar'])
    assert result['content'][0]['text'].splitlines()[0] == 'Added 1 label to the queue of Kitchen'
    assert sources == ['mcp', 'mcp'] and printed(tmp_path) == 3
    tools = {t['name']: t for t in call(client, 'tools/list')[1]['result']['tools']}
    assert all('added to the queue of the printer' in tools[name]['description'] for name in ('print_label', 'print_text'))

    # A filling refused when it is added tells how many were added before it
    def full_after_one(*args, **kwargs):
        if len(sources) == 3:
            raise print_queue.Full()
        return noted(*args, **kwargs)
    monkeypatch.setattr(print_queue, 'add', full_after_one)
    result = tool(client, 'print_label', name='QR-Example.json', printer='Kitchen', label_size='62', count=1, fillings=[{}, {}])
    assert result['isError'] and result['content'][0]['text'].endswith(f': {printer.BUSY} (1 of 2 labels added to the queue)')


def test_at_most_mcp_max_count_labels_per_call(client, tmp_path):
    client.application.config['MCP_MAX_COUNT'] = 3
    result = tool(client, 'print_label', name='QR-Example.json', printer='Kitchen', label_size='62', count=2,
                  fillings=[{}, {}])
    assert result['isError'] and 'At most 3 labels per call' in result['content'][0]['text']
    assert printed(tmp_path) == 0


def test_print_label_once_for_each_filling(client, tmp_path):
    result = tool(client, 'print_label', name='QR-Example.json', printer='Kitchen', label_size='62', count=1,
                  fillings=[{}, {}, {}])
    assert not result.get('isError')
    assert len(result['content']) == 4
    assert printed(tmp_path) == 3


def test_refused_on_another_label_size_than_loaded(client, tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_tools, 'loaded_label_sizes', lambda printer: ['29'])
    result = tool(client, 'print_text', printer='Kitchen', label_size='62', count=1, lines=['x'])
    assert result['isError'] and 'The printer has 29 loaded, not 62' in result['content'][0]['text']
    assert printed(tmp_path) == 0


def test_an_unknown_label_size_tells_those_the_printer_takes(client, tmp_path):
    result = tool(client, 'print_text', printer='Kitchen', label_size='100x30', count=1, lines=['x'])
    text = result['content'][0]['text']
    assert result['isError'] and 'No label size 100x30 for this printer. Ask the user which of its sizes is loaded: ' in text and '29x90' in text
    assert printed(tmp_path) == 0


def test_errors_are_those_of_the_api(client):
    result = tool(client, 'preview_label', lines=['x'], label_size='62', code='abc', code_type='EAN13')
    assert result['isError'] and 'EAN-13 takes 12 digits' in result['content'][0]['text']


def test_list_labels_with_their_blanks(client, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'Jar.json').write_text('{"label_size": "62", "tags": ["Kitchen"], "text": [{"text": "{{blank:Content}}", "size": "60"},'
                                   ' {"text": "{{blank:Made}}", "size": "40"}], "fields": {"Made": {"type": "date"}}}')
    client.application.config['LABEL_REPOSITORY_DIR'] = str(repo)
    labels = tool(client, 'list_labels')['structuredContent']['result']
    assert labels == [{'name': 'Jar.json', 'title': 'Jar.json', 'label_size': '62', 'tags': ['Kitchen'],
                       'blanks': [{'name': 'Content'}, {'name': 'Made', 'type': 'date'}],
                       'text': ['{{blank:Content}}', '{{blank:Made}}'], 'code': None}]



def test_list_labels_with_the_choices_of_a_blank(client, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'Shelf.json').write_text('{"label_size": "62", "text": [{"text": "{{blank:Room}}", "size": "60"}],'
                                     ' "fields": {"Room": {"type": "choice", "choices": ["Garage", "Cellar"]}}}')
    client.application.config['LABEL_REPOSITORY_DIR'] = str(repo)
    blanks = tool(client, 'list_labels')['structuredContent']['result'][0]['blanks']
    assert blanks == [{'name': 'Room', 'type': 'choice', 'choices': ['Garage', 'Cellar']}]


def test_list_labels_with_a_field_that_is_no_object(client, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'Jar.json').write_text('{"label_size": "62", "text": [{"text": "{{blank:Made}}", "size": "60"}],'
                                   ' "fields": {"Made": "date"}}')
    client.application.config['LABEL_REPOSITORY_DIR'] = str(repo)
    assert tool(client, 'list_labels')['structuredContent']['result'][0]['blanks'] == [{'name': 'Made'}]


def test_a_saved_label_without_text_keeps_the_others_usable(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    for name, text in (('empty', None), ('good', [{'text': '{{blank:Name}}', 'size': '60'}])):
        assert client.post('/labeldesigner/api/repository/save',
                           json={'name': name, 'label_size': '62', 'text': text}).status_code == 200
    labels = tool(client, 'list_labels')['structuredContent']['result']
    assert [(label['name'], label['text'], label['blanks']) for label in labels] == [
        ('empty.json', [], []), ('good.json', ['{{blank:Name}}'], [{'name': 'Name'}])]
    assert not tool(client, 'preview_label', name='good', blanks={'Name': 'Anna'}).get('isError')


def test_the_code_types_are_those_of_the_api(client):
    _, answer = call(client, 'tools/list')
    descriptions = {t['name']: t['description'] for t in answer['result']['tools']}
    types = client.get('/labeldesigner/api/barcodes').get_json()['barcodes']
    assert descriptions['print_text'].endswith(f' Code types: {", ".join(types)}.')


@pytest.mark.parametrize('status, sizes', [
    ({'model': 'QL-800', 'media_width': 62, 'media_length': 0, 'text_color': ''}, ['62', '62red']),
    ({'model': 'QL-800', 'media_width': 62, 'media_length': 0, 'red_roll': True}, ['62red']),
    ({'model': 'QL-800', 'media_width': 62, 'media_length': 0, 'red_roll': False}, ['62']),
    ({'model': 'PT-P750W', 'media_width': 12, 'media_length': 0, 'text_color': 'Red', 'red_roll': None}, ['pt12']),
    ({'model': 'QL-800', 'media_width': 29, 'media_length': 90, 'text_color': ''}, ['29x90']),
    ({'model': 'QL-800', 'media_width': None}, []),
    ({'model': 'QL-800', 'media_width': None, 'media_length': 90}, ['29x90', '39x90']),
    # Its driver does not tell the paper, whatever the status holds
    ({'model': 'Epson/ESC-POS', 'media_width': 58, 'media_length': 0}, []),
    # A model no label size names takes every size that has printers
    ({'model': 'Unknown', 'media_width': 62, 'media_length': 0}, ['62', '62red'])])
def test_label_sizes_loaded(status, sizes):
    assert mcp_tools.loaded_label_sizes(status) == sizes


def test_other_hosts_and_origins_are_refused(client):
    assert call(client, 'tools/list', Origin='http://evil.example')[0] == 403
    assert call(client, 'tools/list', Origin='http://labels.local')[0] == 200
    response = client.post('/mcp', json={}, headers={**HEADERS, 'Host': 'evil.example'})
    assert response.status_code == 403
    assert response.text == 'This host name is not allowed. Add it to HOSTS.'


def test_names_of_hosts_are_answered(client):
    client.application.config['HOSTS'] = ['labels.example.com']
    assert call(client, 'tools/list', Host='labels.example.com', Origin='https://labels.example.com')[0] == 200


def test_printers_with_what_they_report_on_usb(tmp_path, monkeypatch):
    device = tmp_path / '1-1.3'
    device.mkdir()
    for name, value in (('idVendor', '0b0b'), ('idProduct', '106e'), ('serial', '0024624'),
                        ('manufacturer', "Datamax-O`Neil"), ('product', "Datamax-O'Neil E-Class MarkIII")):
        (device / name).write_text(value + '\n')
    monkeypatch.setattr(mcp_tools, 'USB_DEVICES', str(tmp_path))
    assert mcp_tools.usb_info('usb://0x0b0b:0x106e/24624') == {
        'maker': 'Datamax-O`Neil', 'model': "Datamax-O'Neil E-Class MarkIII", 'serial': '0024624'}
    assert mcp_tools.usb_info('usb://0x0b0b:0x106e/1') == {}
    assert mcp_tools.usb_info('tcp://printer') == {}


@pytest.mark.parametrize('wanted', ['Kitchen', 'kitchen', 'QL-800', 'simulation', 'kitch'])
def test_a_printer_by_alias_device_driver_or_part(wanted):
    printers = [{'path': 'simulation', 'name': 'Kitchen', 'model': 'QL-800'},
                {'path': 'usb://0x04f9:0x2042/L9Z378866', 'name': '', 'model': 'QL-700'}]
    assert mcp_tools.find_printer(printers, wanted) is printers[0]


def test_a_name_of_several_printers_is_refused():
    from mcp.server.mcpserver.exceptions import ToolError
    printers = [{'path': 'simulation', 'name': 'Kitchen', 'model': 'QL-800'},
                {'path': 'usb://0x04f9:0x2042/L9Z378866', 'name': '', 'model': 'QL-700'}]
    with pytest.raises(ToolError, match='names several printers'):
        mcp_tools.find_printer(printers, 'QL')
    assert mcp_tools.find_printer(printers, 'Zebra') is None


def test_print_by_alias_prints_on_its_device(client, tmp_path):
    result = tool(client, 'print_text', printer='kitchen', label_size='62', count=1, lines=['x'])
    assert result['content'][0]['text'].splitlines()[0] == 'Added 1 label to the queue of Kitchen'
    assert printed(tmp_path) == 1


@pytest.mark.parametrize('label_size, size', [('62', '62'), ('29x90', '29x90'), ('29 x 90 mm', '29x90'), ('29×90', '29x90')])
def test_label_sizes_as_written(label_size, size):
    assert mcp_tools.label_size_for('QL-800', label_size) == size


def test_label_sizes_without_the_prefix_of_their_driver(monkeypatch):
    monkeypatch.setattr(tape, 'takes', lambda model: ['zpl100x30', 'zpl50x30', 'zpl100x50'])
    assert mcp_tools.label_size_for('Zebra/ZPL', '100x30') == 'zpl100x30'
    assert mcp_tools.label_size_for('Zebra/ZPL', '100x30mm') == 'zpl100x30'
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError, match='Ask the user which of its sizes is loaded: zpl100x30'):
        mcp_tools.label_size_for('Zebra/ZPL', '30')


@pytest.mark.parametrize('model, label_size, size', [
    ('Zebra/ZPL', '100 x 30 mm', 'zpl100x30'),
    ('Zebra/ZPL-300', '100 x 30 mm', 'zpl300-100x30'),
    ('Zebra/ZPL-300', '100x30', 'zpl300-100x30'),
    ('Epson/ESC-POS', '80', 'escpos80'),
    ('Epson/ESC-POS-180', '80', 'escpos80-180'),
    ('Epson/ESC-POS-180', '58 mm', 'escpos58-180'),
    ('PT-P900W', '3.5 mm', 'pt3.5'),
    ('PT-P900W', '12 mm', 'pt12-360'),
    ('PT-P900W', '18 mm', '18'),
    ('PT-P750W', '18 mm', 'pt18'),
])
def test_label_sizes_without_the_prefix_on_each_resolution(model, label_size, size):
    assert mcp_tools.label_size_for(model, label_size) == size


def _address(result):
    return re.search(r'!\[Label\]\((\S+)\)', result['content'][0]['text']).group(1)


@pytest.mark.parametrize('prefix', ['', '/labels'])
def test_previews_also_by_their_address(client, prefix):
    # Behind a reverse proxy below /labels
    response = client.post('/mcp', headers=HEADERS, base_url=f'http://localhost{prefix}/', json={
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
        'params': {'name': 'preview_label', 'arguments': {'lines': ['x'], 'label_size': '62'}}})
    result = response.get_json()['result']
    address = _address(result)
    assert address.startswith(f'http://localhost{prefix}/mcp/preview.png?r=')
    image = client.get(address.removeprefix(f'http://localhost{prefix}'))
    assert image.mimetype == 'image/png'
    assert image.data == base64.b64decode(result['content'][1]['data'])


@pytest.mark.parametrize('colors', ['natural', 'vivid'])
def test_images_are_shown_as_printed(tmp_path, colors):
    # Only looked at, unlike the images of the API, which print as they are
    client = make_client(tmp_path, empty_repo=True)
    client.application.config['PRINTERS'] = [('VC-500W', 'simulation', 'Color')]
    assert client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'label_size': 'vc25'}).status_code == 200
    skin = (224, 172, 140)
    png = io.BytesIO()
    Image.new('RGB', (300, 200), skin).save(png, 'PNG')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Face.json', 'label_size': 'vc25', 'print_type': 'image', 'image_fit': 1, 'text': [], 'image_colors': colors,
        'image_data': base64.b64encode(png.getvalue()).decode('ascii'), 'image_mime': 'image/png'}).status_code == 200
    expected = skin if colors == 'natural' else _on_paper(skin)

    def middle(data):
        image = Image.open(io.BytesIO(data)).convert('RGB')
        return image.getpixel((image.width // 2, image.height // 2))
    shown = tool(client, 'preview_label', name='Face.json', printer='Color')
    data = base64.b64decode(shown['content'][1]['data'])
    assert max(abs(a - b) for a, b in zip(middle(data), expected)) <= 3
    assert client.get(_address(shown).removeprefix('http://localhost')).data == data
    printed_ = tool(client, 'print_label', name='Face.json', printer='Color', count=1)
    assert max(abs(a - b) for a, b in zip(middle(base64.b64decode(printed_['content'][1]['data'])), expected)) <= 3


def test_a_gray_preview_is_shown_as_it_is():
    # Of a label in black alone, its colors print as they are
    gray, color = io.BytesIO(), io.BytesIO()
    Image.linear_gradient('L').save(gray, 'PNG')
    Image.new('RGB', (40, 20), (224, 172, 140)).save(color, 'PNG')
    assert mcp_tools.as_printed(gray.getvalue(), 'vc25') == gray.getvalue()
    assert mcp_tools.as_printed(color.getvalue(), '62') == color.getvalue()
    assert Image.open(io.BytesIO(mcp_tools.as_printed(color.getvalue(), 'vc25'))).getpixel((0, 0)) == _on_paper((224, 172, 140))


def test_only_previews_by_address(client):
    import json
    spec = base64.urlsafe_b64encode(json.dumps({'path': '/print', 'data': {}}).encode()).decode()
    assert client.get(f'/mcp/preview.png?r={spec}').status_code == 400
    assert client.get('/mcp/preview.png?r=nonsense').status_code == 400
    assert client.get('/mcp/preview.png', headers={'Host': 'evil.example'}).status_code == 403


def test_label_sizes_of_any_printer_without_one(monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError
    sizes = [type('Label', (), {'identifier': i}) for i in ('62', 'zpl100x30', 'zpl50x30', 'puqu50x30')]
    monkeypatch.setattr(mcp_tools, 'LABELS', sizes)
    assert mcp_tools.label_size_for(None, '100x30') == 'zpl100x30'
    assert mcp_tools.label_size_for(None, '62') == '62'
    with pytest.raises(ToolError, match='one of zpl50x30, puqu50x30, give the printer'):
        mcp_tools.label_size_for(None, '50x30')
    with pytest.raises(ToolError, match='No label size 7x7, give the printer'):
        mcp_tools.label_size_for(None, '7x7')


def test_without_a_label_size_the_one_loaded(client, tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_tools, 'loaded_label_sizes', lambda printer: ['62', '62red'])
    result = tool(client, 'print_text', printer='Kitchen', count=1, lines=['x'])
    assert not result.get('isError') and printed(tmp_path) == 1


@pytest.mark.parametrize('loaded, told', [([], 'does not tell which label is loaded, it takes: 12: '),
                                          (['29x90', '39x90'], 'may have one of these loaded: 29x90: ')])
def test_without_a_label_size_the_user_is_asked(client, tmp_path, monkeypatch, loaded, told):
    monkeypatch.setattr(mcp_tools, 'loaded_label_sizes', lambda printer: loaded)
    result = tool(client, 'print_text', printer='Kitchen', count=1, lines=['x'])
    text = result['content'][0]['text']
    assert not result.get('isError') and f'Kitchen {told}' in text and 'Ask the user which one' in text
    assert printed(tmp_path) == 0


def test_a_saved_label_asks_whether_its_size_is_loaded(client, tmp_path, monkeypatch):
    # A printer that tells no label size, not the simulator
    monkeypatch.setattr(mcp_tools.Tools, '_printers', lambda self: [{'name': 'Kitchen', 'path': 'tcp://192.0.2.10', 'model': 'QL-800'}])
    result = tool(client, 'print_label', name='QR-Example.json', printer='Kitchen', count=1)
    assert result['content'][0]['text'].startswith('Nothing printed yet. Ask the user whether 62')
    assert printed(tmp_path) == 0


def test_a_saved_label_prints_on_the_simulator_on_its_size(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Badge.json', 'label_size': '62x29', 'text': [{'text': 'Carla', 'size': '60'}]}).status_code == 200
    result = tool(client, 'print_label', name='Badge.json', printer='Kitchen', count=1)
    assert not result.get('isError') and printed(tmp_path) == 1


def test_turned_off_with_mcp_enabled_false(tmp_path, monkeypatch):
    monkeypatch.setenv('MCP_ENABLED', 'false')
    client = make_client(tmp_path)
    assert call(client, 'tools/list')[0] == 404
    assert client.get('/mcp/preview.png').status_code == 404


def test_names_of_trusted_hosts_are_answered(client):
    client.application.config['TRUSTED_HOSTS'] = ['labels.example.com']
    response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                           headers=HEADERS, base_url='http://labels.example.com')
    assert response.status_code == 200


@pytest.mark.parametrize('spec', [{'path': '/preview', 'json': {}, 'data': {}}, {'path': '/preview', 'data': [1, 2]}])
def test_a_broken_preview_address_is_refused(client, spec):
    address = mcp_tools.preview_address('http://localhost', spec)
    assert client.get(address.removeprefix('http://localhost')).status_code == 400


def reports(monkeypatch, **state):
    """Kitchen on the network with the status it reports, the server adds
    its tape and the sizes it takes."""
    state = {'errors': [], 'name': 'Kitchen', 'path': 'tcp://192.0.2.10', 'media_width': None, 'media_length': 0, **state}
    monkeypatch.setattr('app.labeldesigner.routes.get_ptr_status', lambda config, added=(): {**state, 'printers': [dict(state)]})


def test_the_user_is_asked_with_the_names_of_the_label_sizes(client, tmp_path, monkeypatch):
    # A printer that tells no label size
    reports(monkeypatch, model='QL-800')
    text = tool(client, 'print_text', printer='Kitchen', count=1, lines=['x'])['content'][0]['text']
    assert '; 62: 62 mm endless (DK-22205 / DK-2205); ' in text and 'd24: 24 mm round (DK-11218 / DK-1218)' in text
    # Some names have a comma
    assert '54: 54 mm endless, non-adhesive (DK-N55224 / DK-N5224); ' in text
    result = tool(client, 'print_text', printer='Kitchen', label_size='62mm endless', count=1, lines=['x'])
    assert '62: 62 mm endless (DK-22205 / DK-2205)' in result['content'][0]['text']


@pytest.mark.parametrize('device, printer', [('file:///dev/usb/lp9', 'QL-800'), ('simulation', 'simulation')])
def test_the_simulator_only_where_configured(tmp_path, device, printer):
    client = make_client(tmp_path)
    client.application.config['PRINTER_PRINTER'] = device
    assert [p['device'] for p in tool(client, 'list_printers')['structuredContent']['result']] == [device]
    result = tool(client, 'print_text', printer=printer, label_size='62', count=1, lines=['x'])
    assert 'names several printers' not in result['content'][0]['text']


def test_list_labels_with_what_they_say(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Kopie-vorab.json', 'label_size': '62', 'print_type': 'qrcode_text', 'code_text': 'https://example.com',
        'text': [{'text': 'URGENT', 'size': '60'}, {'text': 'for {{blank:Name}}', 'size': '40'}]}).status_code == 200
    label = tool(client, 'list_labels')['structuredContent']['result'][0]
    assert (label['text'], label['code']) == (['URGENT', 'for {{blank:Name}}'], 'https://example.com')


def test_pages_of_a_saved_pdf_count_against_the_cap(client, tmp_path):
    from tests.helpers import _pdf
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Manual.json', 'label_size': '62', 'print_type': 'image', 'pdf_pages': 'all',
        'image_data': base64.b64encode(_pdf(*[(300, 150)] * 5)).decode(), 'image_mime': 'application/pdf'}).status_code == 200
    result = tool(client, 'print_label', name='Manual.json', printer='Kitchen', label_size='62', count=10)
    assert result['isError'] and 'At most 10 labels per call' in result['content'][0]['text']
    assert printed(tmp_path) == 0


def test_a_saved_label_by_its_name_without_json(client, tmp_path):
    result = tool(client, 'print_label', name='QR-Example', printer='Kitchen', label_size='62', count=1)
    assert not result.get('isError') and printed(tmp_path) == 1
    assert not tool(client, 'preview_label', name='QR-Example').get('isError')


def test_a_filling_names_only_blanks_of_the_label(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Badge.json', 'label_size': '62x29',
        'text': [{'text': '{{blank:Name}}', 'size': '60'}, {'text': '{{blank:Team}}', 'size': '40'}]}).status_code == 200
    result = tool(client, 'print_label', name='Badge.json', printer='Kitchen', label_size='62x29', count=1,
                  fillings=[{'name': 'Carla'}])
    assert result['isError'] and 'its blanks are: Name, Team' in result['content'][0]['text'] and printed(tmp_path) == 0
    result = tool(client, 'preview_label', name='Badge.json', blanks={'name': 'Carla'})
    assert result['isError'] and 'its blanks are: Name, Team' in result['content'][0]['text']


def test_a_saved_label_for_another_size_is_refused_in_its_preview(client, tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_tools, 'loaded_label_sizes', lambda printer: ['62x29'])
    message = 'Kitchen has 62x29 loaded, QR-Example.json is for 62. Ask the user to load 62: 62 mm endless (DK-22205 / DK-2205).'
    for tool_name, arguments in (('preview_label', {}), ('print_label', {'count': 1})):
        result = tool(client, tool_name, name='QR-Example.json', printer='Kitchen', **arguments)
        assert result['isError'] and message in result['content'][0]['text']
    assert tool(client, 'preview_label', name='QR-Example.json', label_size='62x29')['isError']
    assert printed(tmp_path) == 0


def test_a_refused_filling_prints_none_of_them(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Asset.json', 'label_size': '62', 'print_type': 'qrcode_text', 'barcode_type': 'EAN13',
        'code_text': '{{blank:Code}}', 'text': [{'text': 'Asset', 'size': '40'}]}).status_code == 200
    result = tool(client, 'print_label', name='Asset.json', printer='Kitchen', label_size='62', count=1,
                  fillings=[{'Code': '400638133393'}, {'Code': '400638133394'}, {'Code': '12'}])
    assert result['isError'] and printed(tmp_path) == 0


def test_the_logging_of_the_app_is_kept(tmp_path, monkeypatch):
    import logging
    root = logging.getLogger()
    # As under gunicorn: no handler on the root logger, level WARNING
    monkeypatch.setattr(root, 'handlers', [])
    monkeypatch.setattr(root, 'level', logging.WARNING)
    assert call(make_client(tmp_path), 'tools/list')[0] == 200
    assert (root.level, root.handlers) == (logging.WARNING, [])


def test_the_image_returned_is_the_one_printed(client, tmp_path):
    # Drawn when the job is added and again when it prints
    result = tool(client, 'print_text', printer='Kitchen', label_size='62', count=1, lines=['Jar {{counter:7}}'])
    returned = Image.open(io.BytesIO(base64.b64decode(result['content'][1]['data'])))
    folder = tmp_path / 'simulated_labels'
    label = Image.open(folder / os.listdir(folder)[0])
    assert returned.convert('L').tobytes() == label.convert('L').tobytes()


def test_labels_are_checked_with_the_number_of_labels(client, tmp_path, monkeypatch):
    # As printed, e.g. Box 1 of 3, also in the preview the assistant gets
    from app.labeldesigner.label import SimpleLabel
    drawn = set()
    process = SimpleLabel.process_templates
    monkeypatch.setattr(SimpleLabel, 'process_templates', lambda self: process(self) or drawn.update(line['text'] for line in self.text))
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Box.json', 'label_size': '62', 'text': [{'text': 'Box {{counter}} of {{total}}', 'size': '60'}]}).status_code == 200
    assert not tool(client, 'print_label', name='Box.json', printer='Kitchen', label_size='62', count=3).get('isError')
    assert not tool(client, 'print_text', printer='Kitchen', label_size='62', count=2, lines=['Jar {{counter}}/{{total}}']).get('isError')
    assert printed(tmp_path) == 5
    assert drawn == {'Box 1 of 3', 'Box 2 of 3', 'Box 3 of 3', 'Jar 1/2', 'Jar 2/2'}


def test_home_assistant_gets_the_addresses_without_the_image_data(client):
    status, answer = call(client, 'tools/call', {'name': 'preview_label', 'arguments': {'lines': ['Chili'], 'label_size': '62'}},
                          **{'User-Agent': 'HomeAssistant/2026.11.0 httpx2/1.0.0 Python/3.14'})
    content = answer['result']['content']
    assert status == 200 and [c['type'] for c in content] == ['text']
    assert '/mcp/preview.png?r=' in content[0]['text']


def test_a_date_blank_takes_only_a_date(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Freezer.json', 'label_size': '62',
        'text': [{'text': '{{blank:Content}}', 'size': '60'}, {'text': 'Eat by {{blank:Eat by}}', 'size': '40'}],
        'fields': {'Eat by': {'type': 'date', 'format': '%d.%m.%Y', 'default': '+3m'}}}).status_code == 200
    filling = {'Content': 'Chili', 'Eat by': 'in 2 months'}
    result = tool(client, 'print_label', name='Freezer.json', printer='Kitchen', label_size='62', count=1, fillings=[filling])
    assert result['isError'] and 'Eat by is a date: give e.g. 2026-11-03 or +2m' in result['content'][0]['text']
    assert tool(client, 'preview_label', name='Freezer.json', blanks=filling)['isError']
    assert printed(tmp_path) == 0
    result = tool(client, 'print_label', name='Freezer.json', printer='Kitchen', label_size='62', count=1,
                  fillings=[{'Content': 'Chili', 'Eat by': '+2m'}])
    assert not result.get('isError') and printed(tmp_path) == 1


def test_a_label_cut_off_is_told_and_not_printed(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Badge.json', 'label_size': '62x29', 'print_type': 'text', 'text_fit': 'none',
        'text': [{'text': '{{blank:Name}}', 'size': '80'}]}).status_code == 200
    name = {'Name': 'Maximilian-Alexander von Hohenzollern'}
    assert 'part of it is cut off' in tool(client, 'preview_label', name='Badge.json', blanks=name)['content'][0]['text']
    result = tool(client, 'print_label', name='Badge.json', printer='Kitchen', label_size='62x29', count=1, fillings=[name])
    assert 'part of it is cut off' in result['content'][0]['text'] and printed(tmp_path) == 0


def test_unknown_barcode_types_are_told_the_types(client, tmp_path):
    result = tool(client, 'print_text', printer='Kitchen', label_size='62', count=1, code='4006381333931', code_type='ean-13')
    assert result['isError'] and 'EAN13' in result['content'][0]['text'] and printed(tmp_path) == 0
    tools = {t['name']: t for t in call(client, 'tools/list')[1]['result']['tools']}
    assert all('EAN8' in tools[name]['description'] for name in ('print_text', 'preview_label'))


def test_print_calls_are_logged_without_what_the_label_says(client, caplog):
    with caplog.at_level('INFO', logger='app.labeldesigner.mcp_tools'):
        tool(client, 'print_text', printer='Kitchen', label_size='62', count=1, lines=['secret'])
        tool(client, 'print_label', name='QR-Example.json', printer='Kitchen', label_size='62', count=2, fillings=[{}])
    logged = [r.getMessage() for r in caplog.records if r.name == 'app.labeldesigner.mcp_tools']
    assert logged == ['MCP print_text on Kitchen, count 1', 'MCP print_label QR-Example.json on Kitchen, count 2, fillings 1']


def test_a_print_job_keeps_no_image_of_its_labels(client, monkeypatch):
    from app.labeldesigner.label import SimpleLabel
    labels = []
    generate = SimpleLabel.generate
    monkeypatch.setattr(SimpleLabel, 'generate', lambda self: labels.append(self) or generate(self))
    response = client.post('/labeldesigner/api/print?return_format=png', data={
        'label_size': '62', 'print_type': 'text', 'printer': 'Kitchen', 'print_count': '3',
        'text': '[{"text": "Jar", "size": "60"}]'})
    assert response.status_code == 200 and response.get_json()['image']
    # The first one is drawn for the answer and again when it prints
    assert len(labels) == 4 and labels[0] is labels[1]
    assert [getattr(label, 'generated', None) for label in labels] == [None] * 4


def test_a_preview_refuses_a_label_size_the_printer_has_not_loaded(client, monkeypatch):
    monkeypatch.setattr(mcp_tools, 'loaded_label_sizes', lambda printer: ['62x29'])
    for arguments in ({'name': 'QR-Example.json'}, {'lines': ['x']}):
        result = tool(client, 'preview_label', printer='Kitchen', label_size='62', **arguments)
        assert result['isError'] and 'The printer has 62x29 loaded, not 62' in result['content'][0]['text']


def test_a_font_not_installed_prints_with_the_fallback_font(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    font = 'Not Installed,Regular'
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Jar.json', 'label_size': '62', 'text': [{'text': 'Chili', 'size': '60', 'font': font}]}).status_code == 200
    result = tool(client, 'print_label', name='Jar.json', printer='Kitchen', label_size='62', count=1)
    assert not result.get('isError') and printed(tmp_path) == 1
    assert result['content'][0]['text'].startswith(
        'Added 1 label of Jar.json to the queue of Kitchen. The font Not Installed (Regular) is not installed, ')
    # Text cut off still prints nothing
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Badge.json', 'label_size': '62x29', 'text_fit': 'none',
        'text': [{'text': '{{blank:Name}}', 'size': '80', 'font': font}]}).status_code == 200
    result = tool(client, 'print_label', name='Badge.json', printer='Kitchen', label_size='62x29', count=1,
                  fillings=[{'Name': 'Maximilian-Alexander von Hohenzollern'}])
    assert result['isError'] and 'part of it is cut off' in result['content'][0]['text'] and printed(tmp_path) == 1


LINK = 'https://www.example.com/inventory/garage/shelf-3/box-17?item=cordless-drill-and-charger'


def test_a_code_that_may_be_too_small_to_scan_prints_only_when_the_user_wants_it(client, tmp_path):
    # As the label designer shows it before Print
    result = tool(client, 'preview_label', printer='Kitchen', label_size='12', code=LINK)
    assert result['content'][0]['text'].startswith(f'Preview. {SMALL_CODE}')
    result = tool(client, 'print_text', printer='Kitchen', label_size='12', count=1, code=LINK)
    assert result['isError'] and printed(tmp_path) == 0
    text = result['content'][0]['text']
    assert f'Nothing printed: {SMALL_CODE} Tell the user: a larger code' in text and 'small_code_ok' in text
    result = tool(client, 'print_text', printer='Kitchen', label_size='12', count=1, code=LINK, small_code_ok=True)
    assert not result.get('isError') and printed(tmp_path) == 1
    assert result['content'][0]['text'].splitlines()[0] == 'Added 1 label to the queue of Kitchen'
    # A saved code with dots of a size set too small
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Box.json', 'label_size': '62', 'print_type': 'qrcode_text', 'code_text': 'BOX-17', 'image_fit': '0',
        'qrcode_size': '2', 'text': [{'text': 'Box 17', 'size': '60'}]}).status_code == 200
    result = tool(client, 'print_label', name='Box.json', printer='Kitchen', label_size='62', count=1)
    assert result['isError'] and f'Nothing printed: {SMALL_SIZED_CODE} Tell the user' in result['content'][0]['text']
    assert printed(tmp_path) == 1
    result = tool(client, 'print_label', name='Box.json', printer='Kitchen', label_size='62', count=1, small_code_ok=True)
    assert not result.get('isError') and printed(tmp_path) == 2
    assert result['content'][0]['text'].splitlines()[0] == 'Added 1 label of Box.json to the queue of Kitchen'


def test_small_code_ok_prints_no_label_cut_off(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Badge.json', 'label_size': '62x29', 'print_type': 'qrcode_text', 'code_text': 'BOX-17', 'image_fit': '0',
        'qrcode_size': '2', 'text_fit': 'none', 'text': [{'text': '{{blank:Name}}', 'size': '80'}]}).status_code == 200
    name = {'Name': 'Maximilian-Alexander von Hohenzollern'}
    for small_code_ok in (False, True):
        result = tool(client, 'print_label', name='Badge.json', printer='Kitchen', label_size='62x29', count=1, fillings=[name],
                      small_code_ok=small_code_ok)
        assert result['isError'] and 'cut off' in result['content'][0]['text'] and printed(tmp_path) == 0
        assert (SMALL_SIZED_CODE in result['content'][0]['text']) != small_code_ok
    result = tool(client, 'print_text', printer='Kitchen', label_size='12', count=1, code=LINK, lines=['A' * 200], font_size=200,
                  small_code_ok=True)
    assert result['isError'] and 'small_code_ok' not in result['content'][0]['text'] and printed(tmp_path) == 0


def test_more_fillings_than_the_cap_are_refused_before_any_preview(client, monkeypatch):
    previews = []
    monkeypatch.setattr(mcp_tools.Tools, 'preview', lambda self, spec, headers=None: previews.append(spec))
    result = tool(client, 'print_label', name='QR-Example.json', printer='Kitchen', label_size='62', count=1, fillings=[{}] * 11)
    assert result['isError'] and 'At most 10 labels per call' in result['content'][0]['text'] and previews == []


def test_the_mcp_package_is_loaded_with_the_first_call_only():
    import subprocess
    import sys
    # Without the print queue of the labels of the working tree
    code = ('import sys; from app.labeldesigner import print_store; print_store.ENABLED = False; from app import create_app; '
            'create_app(); print("mcp" in sys.modules, "asyncio" in sys.modules)')
    output = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True).stdout
    assert output.split()[-2:] == ['False', 'False']


def test_list_labels_with_the_tags_the_label_designer_shows(client, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'Jar.json').write_text('{"label_size": "62", "tags": "Kitchen, Pantry, kitchen", "text": [{"text": "Jam", "size": "60"}]}')
    client.application.config['LABEL_REPOSITORY_DIR'] = str(repo)
    listed = client.get('/labeldesigner/api/repository/list').get_json()['files'][0]['tags']
    assert tool(client, 'list_labels')['structuredContent']['result'][0]['tags'] == listed == ['Kitchen', 'Pantry']


def test_without_a_label_size_the_one_kept_for_a_printer_that_tells_none(client, tmp_path):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path)
    assert client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'label_size': '62x29'}).status_code == 200
    result = tool(client, 'print_text', printer='Kitchen', count=1, lines=['x'])
    assert not result.get('isError') and printed(tmp_path) == 1
    assert Image.open(io.BytesIO(base64.b64decode(result['content'][1]['data']))).size == (696, 271)


@pytest.mark.parametrize('model, kept', [('PT-P750W', '62'), ('QL-800', 62), ('QL-800', 'nope')],
                         ids=['kept for another model', 'no text', 'no label size'])
def test_without_a_label_size_none_kept_that_the_printer_cannot_print(client, tmp_path, model, kept):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path)
    client.application.config['PRINTERS'] = [(model, 'simulation', 'Kitchen')]
    # e.g. kept for the QL-800 that was there before, or the file edited by hand
    (tmp_path / printer_settings.FILE).write_text(json.dumps({'printers': {'simulation': {'label_size': kept}}}))
    assert client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]['settings']['label_size'] == kept
    result = tool(client, 'print_text', printer='Kitchen', count=1, lines=['x'])
    text = result['content'][0]['text']
    assert not result.get('isError') and 'Kitchen does not tell which label is loaded, it takes: ' in text
    assert printed(tmp_path) == 0


def test_a_label_size_as_written_for_a_model_no_label_size_names(client, monkeypatch):
    assert mcp_tools.label_size_for('Unknown', '62 mm') == '62'
    reports(monkeypatch, model='Unknown', media_width=62)
    result = tool(client, 'preview_label', printer='Kitchen', label_size='62 mm', lines=['x'])
    assert not result.get('isError'), result['content'][0]['text']


def test_a_model_no_label_size_names_is_asked_with_every_size_that_has_printers(client, tmp_path, monkeypatch):
    reports(monkeypatch, model='Unknown')
    text = tool(client, 'print_text', printer='Kitchen', count=1, lines=['x'])['content'][0]['text']
    assert 'Kitchen does not tell which label is loaded, it takes: 12: ' in text and '; 62: 62 mm endless' in text
    assert printed(tmp_path) == 0


def test_a_tape_set_by_hand_is_the_one_loaded(client, tmp_path):
    # The simulator tells no tape, the one set by hand is printed on
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path)
    assert client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'label_size': '29'}).status_code == 200
    assert tool(client, 'list_printers')['structuredContent']['result'][0]['loaded_label_sizes'] == ['29']
    for name, more in (('preview_label', {}), ('print_text', {'count': 1})):
        result = tool(client, name, printer='Kitchen', label_size='62', lines=['Pantry shelf'], **more)
        assert result['isError'] and 'The printer has 29 loaded, not 62' in result['content'][0]['text'], name
    assert printed(tmp_path) == 0


@pytest.mark.parametrize('red_roll, loaded, picked', [(None, ['62', '62red'], '62'), (True, ['62red'], '62red'),
                                                       (False, ['62'], '62')],
                         ids=['color not told', 'black and red', 'black'])
def test_the_sizes_loaded_on_a_roll_of_62_mm(client, tmp_path, monkeypatch, red_roll, loaded, picked):
    # On a black and red roll 62 would only be printed as 62red, in black and red
    reports(monkeypatch, model='QL-800', path='simulation', media_width=62, red_roll=red_roll)
    assert tool(client, 'list_printers')['structuredContent']['result'][0]['loaded_label_sizes'] == loaded
    status = client.get('/labeldesigner/api/printer_status').get_json()['printers'][0]
    assert mcp_tools.Tools._loaded(status) == picked
    for name, more in (('preview_label', {}), ('print_text', {'count': 1})):
        result = tool(client, name, printer='Kitchen', label_size='62', lines=['x'], **more)
        text = result['content'][0]['text']
        if '62' in loaded:
            assert not result.get('isError'), text
        else:
            assert result['isError'] and 'The printer has 62red loaded, not 62' in text, name
    assert printed(tmp_path) == (1 if '62' in loaded else 0)


@pytest.mark.parametrize('set_by_hand', [False, True], ids=['reported', 'set by hand'])
def test_a_size_of_the_same_tape_and_color_is_loaded_too(client, tmp_path, monkeypatch, set_by_hand):
    # 12+17 prints as 12 on the same roll
    if set_by_hand:
        client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path)
        assert client.post('/labeldesigner/api/settings', data={'printer': 'simulation', 'label_size': '12'}).status_code == 200
    else:
        reports(monkeypatch, model='QL-800', path='simulation', media_width=12, red_roll=False)
    assert tool(client, 'list_printers')['structuredContent']['result'][0]['loaded_label_sizes'] == ['12', '12+17']
    result = tool(client, 'print_text', printer='Kitchen', label_size='12+17', count=1, lines=['x'])
    assert not result.get('isError'), result['content'][0]['text']
    assert printed(tmp_path) == 1


def test_a_printer_that_measures_only_the_length_has_the_labels_set_by_hand_of_it(client, tmp_path, monkeypatch):
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path)
    client.application.config['PRINTERS'] = [('Zebra/ZPL', 'tcp://192.0.2.10', 'Kitchen')]
    reports(monkeypatch, model='Zebra/ZPL', media_length=50)
    text = tool(client, 'print_text', printer='Kitchen', count=1, lines=['x'])['content'][0]['text']
    assert 'Kitchen may have one of these loaded: zpl100x50: ' in text and '; zpl80x50: ' in text
    settings = {'printer': 'tcp://192.0.2.10', 'model': 'Zebra/ZPL', 'label_size': 'zpl80x50'}
    assert client.post('/labeldesigner/api/settings', data=settings).status_code == 200
    assert tool(client, 'list_printers')['structuredContent']['result'][0]['loaded_label_sizes'] == ['zpl80x50']
    result = tool(client, 'print_text', printer='Kitchen', label_size='zpl100x50', count=1, lines=['x'])
    assert result['isError'] and 'The printer has zpl80x50 loaded, not zpl100x50' in result['content'][0]['text']


def test_label_for_the_paper_of_the_other_model(client, tmp_path):
    # escpos80 and escpos80-180 are the same paper: a label saved on a 203 dpi
    # receipt printer prints on a 180 dpi one, given or not
    client.application.config['PRINTERS'] = [('Epson/ESC-POS-180', 'simulation', 'Till')]
    client.application.config['LABEL_REPOSITORY_DIR'] = str(tmp_path / 'repo')
    assert client.post('/labeldesigner/api/repository/save', json={
        'name': 'Receipt.json', 'label_size': 'escpos80', 'text': [{'text': 'Total', 'size': '40'}]}).status_code == 200
    for label_size in (None, 'escpos80', 'escpos80-180'):
        given = {'label_size': label_size} if label_size else {}
        for tool_name, arguments in (('preview_label', {}), ('print_label', {'count': 1})):
            result = tool(client, tool_name, name='Receipt.json', printer='Till', **given, **arguments)
            assert not result.get('isError'), result
    result = tool(client, 'print_text', printer='Till', count=1, lines=['x'], label_size='escpos80')
    assert not result.get('isError'), result
    assert Image.open(io.BytesIO(base64.b64decode(result['content'][1]['data']))).width == 512
    assert printed(tmp_path) == 4
    # Other paper stays refused
    assert tool(client, 'print_label', name='Receipt.json', printer='Till', count=1, label_size='62')['isError']


def test_with_a_token_only_requests_that_send_it_use_the_tools(client):
    assert call(client, 'tools/list')[0] == 200
    client.application.config['MCP_TOKEN'] = 'secret-token'
    for headers in ({}, {'Authorization': 'Bearer wrong'}, {'Authorization': 'secret-token'}, {'Authorization': 'Bearer secret-token2'}):
        response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}}, headers={**HEADERS, **headers})
        assert response.status_code == 401 and response.headers['WWW-Authenticate'] == 'Bearer'
    status, answer = call(client, 'tools/list', Authorization='Bearer secret-token')
    assert status == 200 and answer['result']['tools']
    # The host is still checked first
    response = client.post('/mcp', json={}, headers={**HEADERS, 'Authorization': 'Bearer secret-token', 'Host': 'evil.example.com'})
    assert response.status_code == 403


@pytest.mark.parametrize('token', ['tökén', 'a=b', 'secret-token'])
def test_a_token_is_taken_as_the_client_sends_it(client, token):
    client.application.config['MCP_TOKEN'] = token
    # A server hands over a header as its bytes decoded as Latin-1
    assert call(client, 'tools/list', Authorization='Bearer ' + token.encode().decode('latin-1'))[0] == 200
    assert call(client, 'tools/list', Authorization='bearer  ' + token.encode().decode('latin-1'))[0] == 200
    assert call(client, 'tools/list', Authorization='Bearer ' + token[:-1])[0] == 401


def test_spaces_around_the_token_are_no_part_of_it(client):
    # As around the password, e.g. left in a compose file
    client.application.config['MCP_TOKEN'] = ' secret-token\n'
    assert call(client, 'tools/list', Authorization='Bearer secret-token')[0] == 200
    assert '"mcp_token": true' in client.get('/labeldesigner/').get_data(as_text=True)
    # Only spaces are no token
    client.application.config['MCP_TOKEN'] = '   '
    assert call(client, 'tools/list')[0] == 200
    assert '"mcp_token": false' in client.get('/labeldesigner/').get_data(as_text=True)


def test_the_previews_need_no_token(client):
    # Their address holds what they show, a chat loads them as images
    client.application.config['MCP_TOKEN'] = 'secret-token'
    assert client.get('/mcp/preview.png?r=nonsense').status_code == 400


def test_with_a_password_and_no_token_the_tools_take_the_password(client, tmp_path):
    client.application.config.update(LABELBURG_PASSWORD='secret', SECRET_KEY='test key')
    basic = 'Basic ' + base64.b64encode(b'user:secret').decode()
    for headers in ({}, {'Authorization': 'Bearer wrong'}, {'Authorization': 'secret'}, {'Authorization': basic}):
        response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}}, headers={**HEADERS, **headers})
        assert response.status_code == 401 and response.headers['WWW-Authenticate'] == 'Bearer', headers
    # Only a password sent as bearer token was a wrong one
    assert password._state(client.application).wrong['password', '127.0.0.1'][0] == 1
    assert call(client, 'tools/list', Authorization='Bearer secret')[0] == 200
    # Its calls to the API need none
    status, answer = call(client, 'tools/call', {'name': 'print_text', 'arguments': {'printer': 'Kitchen', 'count': 1, 'lines': ['x'], 'label_size': '62'}},
                          Authorization='Bearer secret')
    assert status == 200 and not answer['result'].get('isError') and printed(tmp_path) == 1


def test_with_a_token_the_password_is_not_taken(client):
    client.application.config.update(LABELBURG_PASSWORD='secret', MCP_TOKEN='secret-token', SECRET_KEY='test key')
    assert call(client, 'tools/list', Authorization='Bearer secret')[0] == 401
    assert call(client, 'tools/list', Authorization='Bearer secret-token')[0] == 200


def test_with_a_password_only_the_previews_the_tools_made_are_answered(client):
    client.application.config.update(LABELBURG_PASSWORD='secret', SECRET_KEY='test key')
    status, answer = call(client, 'tools/call', {'name': 'preview_label', 'arguments': {'lines': ['x'], 'label_size': '62'}},
                          Authorization='Bearer secret')
    address = _address(answer['result']).removeprefix('http://localhost')
    # The chat loads it without the password
    image = client.get(address)
    assert image.status_code == 200 and image.data == base64.b64decode(answer['result']['content'][1]['data'])
    unsigned = address.split('&s=')[0]
    for other in (unsigned, unsigned + '&s=' + '0' * 32, unsigned.replace('?r=', '?r=x') + address[len(unsigned):]):
        response = client.get(other)
        assert response.status_code == 401 and response.headers['WWW-Authenticate'] == 'Bearer', other
    # Another password, other addresses
    client.application.config['LABELBURG_PASSWORD'] = 'another'
    assert client.get(address).status_code == 401



@pytest.mark.parametrize('secrets', [{'LABELBURG_PASSWORD': 'secret'}, {'MCP_TOKEN': 'secret'}])
def test_five_wrong_tokens_refuse_the_address_as_for_the_password(client, secrets):
    client.application.config.update(SECRET_KEY='test key', **secrets)
    for _ in range(4):
        assert call(client, 'tools/list', Authorization='Bearer wrong')[0] == 401
    response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, headers={**HEADERS, 'Authorization': 'Bearer wrong'})
    assert response.status_code == 429 and response.headers['Retry-After'] == '60'
    assert response.get_json() == {'success': False, 'message': 'Too many tries. Try again in a minute.'}
    assert call(client, 'tools/list', Authorization='Bearer secret')[0] == 429
    # Counted with the sign-in of the label designer where it is its password
    assert client.get('/labeldesigner/api/repository/list', headers={'Authorization': 'Bearer secret'}).status_code == (
        429 if 'LABELBURG_PASSWORD' in secrets else 200)


def test_wrong_tokens_refuse_only_the_endpoint(client):
    client.application.config.update(SECRET_KEY='test key', LABELBURG_PASSWORD='password', MCP_TOKEN='token')
    # e.g. a client still sending an old token
    for _ in range(5):
        call(client, 'tools/list', Authorization='Bearer old token')
    assert call(client, 'tools/list', Authorization='Bearer token')[0] == 429
    assert client.post('/signin', data={'password': 'password'}).status_code == 303


def test_wrong_passwords_refuse_only_the_password(client):
    client.application.config.update(SECRET_KEY='test key', LABELBURG_PASSWORD='password', MCP_TOKEN='token')
    for _ in range(5):
        client.post('/signin', data={'password': 'wrong'})
    assert client.post('/signin', data={'password': 'password'}).status_code == 429
    assert call(client, 'tools/list', Authorization='Bearer token')[0] == 200


def test_lines_as_a_table_with_a_rule_and_a_box(client):
    form = mcp_tools.Tools._text_label(['Prices', 'Name | Price'], '62', 60, None, 'QR', table=True, rules=[1], boxes=[2])
    assert form['table'] == 1
    assert [(line.get('rule', False), line.get('box', False)) for line in json.loads(form['text'])] == [(True, False), (False, True)]
    plain = mcp_tools.Tools._text_label(['Prices', 'Name | Price'], '62', 60, None, 'QR')
    assert 'table' not in plain and all(set(line) == {'text', 'size'} for line in json.loads(plain['text']))

    def shown(**more):
        result = tool(client, 'preview_label', lines=['Prices', 'Name | Price', 'Apples | 1.20'], label_size='62', **more)
        assert not result.get('isError'), result
        return result['content'][1]['data']
    assert len({shown(), shown(table=True), shown(rules=[1]), shown(boxes=[1])}) == 4
    tools = {t['name']: t for t in call(client, 'tools/list')[1]['result']['tools']}
    for name in ('preview_label', 'print_text'):
        assert {'table', 'rules', 'boxes'} <= set(tools[name]['inputSchema']['properties'])


def test_table_rules_and_boxes_need_lines_given(client, tmp_path):
    result = tool(client, 'preview_label', name='QR-Example.json', table=True)
    assert result['isError'] and 'table, rules and boxes are for lines given, a saved label keeps its own' in result['content'][0]['text']
    result = tool(client, 'print_text', printer='Kitchen', label_size='62', count=1, code='x', rules=[1])
    assert result['isError'] and 'rules and boxes are for lines given, there are none' in result['content'][0]['text']
    assert printed(tmp_path) == 0


@pytest.mark.parametrize('numbers', [[0], [3], [-1, 1]])
def test_rules_and_boxes_name_lines_given(client, tmp_path, numbers):
    for key in ('rules', 'boxes'):
        result = tool(client, 'print_text', printer='Kitchen', label_size='62', count=1, lines=['Prices', 'Apples'], **{key: numbers})
        assert result['isError'] and 'rules and boxes take the numbers of lines given, 1 to 2' in result['content'][0]['text']
    assert printed(tmp_path) == 0
