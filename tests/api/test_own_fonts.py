"""Fonts of one's own, added in the Settings: checked as untrusted files,
kept in the folder of the labels, listed with the fonts of the server at once
and removed again."""
import io
import json
import os

import pytest
from PIL import ImageFont

from app.labeldesigner import own_fonts, routes
from tests.helpers import make_client

API = '/labeldesigner/api'
STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'app', 'static')
EMOJI = os.path.join(STATIC, 'emoji', 'NotoEmoji.ttf')
SYMBOLS = os.path.join(STATIC, 'symbols', 'symbols.ttf')
MDI = os.path.join(STATIC, 'mdi', 'materialdesignicons-webfont.ttf')


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path, empty_repo=True)


def font_file(path: str, name: str | None = None):
    with open(path, 'rb') as fh:
        return io.BytesIO(fh.read()), name or os.path.basename(path)


def add(client, path=SYMBOLS, name=None):
    return client.post(f'{API}/fonts/own', data={'font': font_file(path, name)}, content_type='multipart/form-data')


def families(client) -> set:
    with client.application.app_context():
        from app import get_fonts
        return {family['name'] for family in get_fonts().families()}


def folder(client) -> str:
    from app import own_fonts_folder
    return own_fonts_folder(client.application)


def test_a_font_added_is_kept_with_the_labels_and_there_at_once(client):
    assert 'Labelburg Symbols' not in families(client)
    response = add(client)
    assert response.status_code == 200, response.get_json()
    told = response.get_json()
    assert told['font']['family'] == 'Labelburg Symbols' and told['font']['style'] == 'Regular'
    assert 'Labelburg Symbols' in {family['name'] for family in told['font_families']}
    assert os.listdir(folder(client)) == [told['font']['id']]
    assert client.get(f'{API}/fonts/own').get_json() == {'success': True, 'fonts': [{**told['font'], 'hidden': False}]}
    assert 'Labelburg Symbols' in families(client)


def test_a_label_prints_with_a_font_added(client):
    font = add(client, EMOJI).get_json()['font']
    text = json.dumps([{'text': 'Box', 'size': '40', 'font': f"{font['family']},{font['style']}"}])
    response = client.post(f'{API}/preview', data={'label_size': '62', 'text': text})
    assert response.status_code == 200, response.get_json()


def test_a_font_removed_is_gone_at_once(client):
    font = add(client).get_json()['font']
    response = client.post(f'{API}/fonts/own/remove', json={'id': font['id']})
    assert response.status_code == 200
    assert 'Labelburg Symbols' not in {family['name'] for family in response.get_json()['font_families']}
    assert os.listdir(folder(client)) == [] and client.get(f'{API}/fonts/own').get_json()['fonts'] == []
    assert client.post(f'{API}/fonts/own/remove', json={'id': font['id']}).status_code == 404


@pytest.mark.parametrize('font', ['../labels.json', 'x.ttf', '0123456789abcdef.exe', None])
def test_only_a_font_added_is_removed(client, font):
    response = client.post(f'{API}/fonts/own/remove', json={'id': font})
    assert (response.status_code, response.get_json()['message']) == (404, own_fonts.NO_SUCH_FONT)


def test_a_font_there_already_is_refused(client):
    assert add(client).status_code == 200
    response = add(client, SYMBOLS, 'again.ttf')
    assert (response.status_code, response.get_json()['message']) == (409, own_fonts.THERE_ALREADY)
    # Also one of the server
    with client.application.app_context():
        from app import get_fonts
        family, style = next(iter(get_fonts().named))
        path = get_fonts().named[(family, style)]
    response = add(client, path)
    assert (response.status_code, response.get_json()['message']) == (409, own_fonts.THERE_ALREADY)


@pytest.mark.parametrize('content, name', [
    (b'not a font at all', 'font.ttf'),
    (b'\x00\x01\x00\x00' + b'\x00' * 200, 'broken.ttf'),
    (None, 'symbols.txt'),
    (b'', 'empty.otf'),
])
def test_a_file_that_is_no_font_is_refused(client, content, name):
    if content is None:
        with open(SYMBOLS, 'rb') as fh:
            content = fh.read()
    response = client.post(f'{API}/fonts/own', data={'font': (io.BytesIO(content), name)}, content_type='multipart/form-data')
    assert (response.status_code, response.get_json()['message']) == (400, own_fonts.NOT_A_FONT)
    assert not os.path.isdir(folder(client)) or os.listdir(folder(client)) == []
    # Nothing staged is left
    assert [n for n in os.listdir(client.application.config['LABEL_REPOSITORY_DIR']) if n.endswith('.tmp')] == []


def test_a_request_without_a_file_is_refused(client):
    response = client.post(f'{API}/fonts/own', data={}, content_type='multipart/form-data')
    assert (response.status_code, response.get_json()['message']) == (400, own_fonts.NOT_A_FONT)


def test_a_font_too_large_is_refused(client, monkeypatch):
    monkeypatch.setattr(own_fonts, 'MAX_BYTES', 1000)
    response = add(client)
    assert (response.status_code, response.get_json()['message']) == (413, own_fonts.TOO_LARGE)


def test_a_font_pillow_cannot_draw_is_refused(client, monkeypatch):
    # The names can be read, drawing with it fails in its own process
    monkeypatch.setattr(own_fonts, 'CHECK', os.path.join(os.path.dirname(__file__), 'no_such_check.py'))
    response = add(client)
    assert (response.status_code, response.get_json()['message']) == (400, own_fonts.NOT_A_FONT)


def test_a_check_that_takes_too_long_refuses_the_font(client, monkeypatch, tmp_path):
    slow = tmp_path / 'slow.py'
    slow.write_text('import time\ntime.sleep(5)\n')
    monkeypatch.setattr(own_fonts, 'CHECK', str(slow))
    monkeypatch.setattr(own_fonts, 'CHECK_TIMEOUT', 0.5)
    response = add(client)
    assert (response.status_code, response.get_json()['message']) == (400, own_fonts.NOT_A_FONT)


@pytest.mark.parametrize('more', [0, 2])
def test_the_check_limits_its_memory(tmp_path, more):
    import subprocess
    import sys
    # The check of a font, then more memory than it may take
    script = tmp_path / 'check.py'
    script.write_text(f"import sys\nsys.path.insert(0, {os.path.dirname(own_fonts.CHECK)!r})\nimport font_check\n"
                      f"font_check.main({SYMBOLS!r})\nb = bytearray({more} * font_check.MEMORY)\n")
    assert (subprocess.run([sys.executable, str(script)], capture_output=True).returncode == 0) == (more == 0)


def test_another_process_of_the_server_sees_a_font_added(client, tmp_path):
    # As a worker that added nothing: the folder of the fonts changed
    os.makedirs(folder(client), exist_ok=True)
    with open(SYMBOLS, 'rb') as fh, open(os.path.join(folder(client), '0123456789abcdef.ttf'), 'wb') as out:
        out.write(fh.read())
    assert 'Labelburg Symbols' in families(client)


def test_a_font_added_is_no_part_of_another_family(tmp_path, monkeypatch):
    import logging
    from app import fonts
    system, own = tmp_path / 'system', tmp_path / 'own'
    system.mkdir()
    own.mkdir()
    names = {'mono.ttf': ('Noto Sans Mono', 'Regular', None), 'noto.ttf': ('Noto', 'Regular', None)}
    for name, folder in (('mono.ttf', system), ('noto.ttf', own)):
        with open(SYMBOLS, 'rb') as fh, open(folder / name, 'wb') as out:
            out.write(fh.read())
    monkeypatch.setattr(fonts, 'font_info', lambda path: names[os.path.basename(path)])
    found = fonts.Fonts(logging.getLogger(), 'Noto Sans Mono', 'Regular', [str(system)], False, str(own))
    assert set(found.fonts) == {'Noto Sans Mono', 'Noto'}
    # As the fonts of the server, a family of the other
    merged = fonts.Fonts(logging.getLogger(), 'Noto Sans Mono', 'Regular', [str(system), str(own)], False)
    assert set(merged.fonts) == {'Noto'}


def test_a_font_with_a_comma_in_its_name_is_refused(client, monkeypatch):
    monkeypatch.setattr(own_fonts, 'font_info', lambda path: ('Foo, Inc', 'Regular', None))
    response = add(client)
    assert (response.status_code, response.get_json()['message']) == (400, own_fonts.COMMA)


def test_a_font_that_cannot_be_kept_is_told_plainly(client, monkeypatch):
    from app.labeldesigner import routes

    def read_only(*args):
        raise PermissionError('Read-only file system')
    monkeypatch.setattr(routes.os, 'replace', read_only)
    response = add(client)
    assert (response.status_code, response.get_json()['message']) == (500, own_fonts.NOT_KEPT)


def test_the_fonts_removed_last_come_back_with_undo(client, monkeypatch):
    monkeypatch.setattr(own_fonts, 'KEPT_REMOVED', 2)
    fonts = [add(client, path).get_json()['font'] for path in (SYMBOLS, EMOJI, MDI)]
    for font in fonts:
        assert client.post(f'{API}/fonts/own/remove', json={'id': font['id']}).status_code == 200
    # The two removed last are kept aside, each with its Undo
    assert client.post(f'{API}/fonts/own/restore', json={'id': fonts[0]['id']}).status_code == 404
    for font in fonts[1:]:
        response = client.post(f'{API}/fonts/own/restore', json={'id': font['id']})
        assert response.status_code == 200
        assert font['family'] in {family['name'] for family in response.get_json()['font_families']}
    assert client.get(f'{API}/fonts/own').get_json()['fonts'] == [{**f, 'hidden': False} for f in sorted(fonts[1:], key=lambda f: f['family'].casefold())]
    assert client.post(f'{API}/fonts/own/restore', json={'id': fonts[1]['id']}).status_code == 404


def test_undo_of_a_font_there_again_is_refused(client):
    font = add(client).get_json()['font']
    assert client.post(f'{API}/fonts/own/remove', json={'id': font['id']}).status_code == 200
    # The same family and style added again meanwhile, from another file
    with open(SYMBOLS, 'rb') as fh:
        again = fh.read() + b'\0'
    response = client.post(f'{API}/fonts/own', data={'font': (io.BytesIO(again), 'symbols.ttf')}, content_type='multipart/form-data')
    assert response.status_code == 200
    response = client.post(f'{API}/fonts/own/restore', json={'id': font['id']})
    assert (response.status_code, response.get_json()['message']) == (409, own_fonts.THERE_ALREADY)


def test_a_font_kept_meanwhile_by_another_process_is_there_already(client):
    # Not read yet by this process
    os.makedirs(folder(client), exist_ok=True)
    with open(SYMBOLS, 'rb') as fh, open(os.path.join(folder(client), '0123456789abcdef.ttf'), 'wb') as out:
        out.write(fh.read())
    response = add(client)
    assert (response.status_code, response.get_json()['message']) == (409, own_fonts.THERE_ALREADY)


def test_fonts_of_ones_own_are_kept_up_to_a_number(client, monkeypatch):
    monkeypatch.setattr(own_fonts, 'MAX_FONTS', 1)
    assert add(client).status_code == 200
    response = add(client, EMOJI)
    assert (response.status_code, response.get_json()['message']) == (409, own_fonts.TOO_MANY)


def test_the_sample_of_a_font_added_is_asked_for_again(client, monkeypatch):
    from app import fonts
    with client.application.app_context():
        from app import get_fonts
        system = get_fonts().get_default_font()[0]
        text_font = get_fonts().get_path(','.join(get_fonts().get_default_font()))
    # A font of the server under another name, which draws its name
    read = fonts.font_info

    def named(path):
        return ('Own Text', 'Regular', None) if os.path.basename(os.path.dirname(path)) == fonts.OWN_FOLDER or path.endswith('.tmp') else read(path)
    monkeypatch.setattr(fonts, 'font_info', named)
    monkeypatch.setattr(own_fonts, 'font_info', named)
    assert add(client, text_font, 'own.ttf').status_code == 200
    own = client.get(f'{API}/fonts/sample', query_string={'family': 'Own Text'})
    server = client.get(f'{API}/fonts/sample', query_string={'family': system})
    assert own.status_code == server.status_code == 200
    assert 'no-cache' in own.headers['Cache-Control'] and 'max-age=86400' in server.headers['Cache-Control']


def test_undo_is_kept_for_the_fonts_removed_last_not_added_last(client, monkeypatch):
    monkeypatch.setattr(own_fonts, 'KEPT_REMOVED', 2)
    first, second, third = (add(client, path).get_json()['font'] for path in (SYMBOLS, EMOJI, MDI))
    # Removed in another order than they were added
    for font in (second, third, first):
        assert client.post(f'{API}/fonts/own/remove', json={'id': font['id']}).status_code == 200
    assert client.post(f'{API}/fonts/own/restore', json={'id': second['id']}).status_code == 404
    for font in (first, third):
        assert client.post(f'{API}/fonts/own/restore', json={'id': font['id']}).status_code == 200


def test_undo_keeps_to_the_number_of_fonts(client, monkeypatch):
    font = add(client).get_json()['font']
    assert client.post(f'{API}/fonts/own/remove', json={'id': font['id']}).status_code == 200
    assert add(client, EMOJI).status_code == 200
    monkeypatch.setattr(own_fonts, 'MAX_FONTS', 1)
    response = client.post(f'{API}/fonts/own/restore', json={'id': font['id']})
    assert (response.status_code, response.get_json()['message']) == (409, own_fonts.TOO_MANY)


def test_only_the_fonts_added_are_read_again_and_looked_at_once_a_request(client, monkeypatch):
    import app as application
    from app import fonts
    scanned, looked = [], []
    scan, look = fonts.scan, application._own_fonts
    monkeypatch.setattr(fonts, 'scan', lambda paths: scanned.append(paths) or scan(paths))
    monkeypatch.setattr(application, '_own_fonts', lambda app: looked.append(1) or look(app))
    assert add(client).status_code == 200
    assert scanned and all(paths == [folder(client)] for paths in scanned)
    with client.application.test_request_context():
        looked.clear()
        for _ in range(5):
            application.get_fonts()
        assert looked == [1]


def test_a_font_of_the_server_wins_over_one_added_by_the_same_name(client):
    font = add(client, EMOJI).get_json()['font']
    from app import fonts
    # The server brings it as well, e.g. with an update of the image
    copy = os.path.join(client.application.config['LABEL_REPOSITORY_DIR'], 'server.ttf')
    with open(EMOJI, 'rb') as fh, open(copy, 'wb') as out:
        out.write(fh.read())
    client.application.extensions['server_fonts'] = client.application.extensions['server_fonts'] + fonts.scan([os.path.dirname(copy)])[:0] + [
        ('Noto Emoji', 'Regular', copy, fonts.font_info(copy)[2])]
    client.application.extensions['own_fonts'] = ()
    with client.application.test_request_context():
        from app import get_fonts
        assert get_fonts().named[('Noto Emoji', 'Regular')] == copy == get_fonts().get_path('Noto Emoji,Regular')
    told = client.get(f'{API}/fonts/own').get_json()['fonts']
    assert told == [{**font, 'hidden': True}]


def test_a_font_has_a_size_limit_of_its_own_told_plainly(client, monkeypatch):
    # Whatever MAX_CONTENT_LENGTH takes
    client.application.config['MAX_CONTENT_LENGTH'] = 1000
    assert add(client).status_code == 200
    # Larger than a font and its form may be
    monkeypatch.setattr(own_fonts, 'MAX_BYTES', 1000)
    assert os.path.getsize(EMOJI) > 1000 + 64 * 1024
    response = add(client, EMOJI)
    assert (response.status_code, response.get_json()['message']) == (413, own_fonts.TOO_LARGE)


def test_the_check_draws_a_sample_of_every_range_at_several_sizes(tmp_path):
    import subprocess
    import sys
    sys.path.insert(0, os.path.dirname(own_fonts.CHECK))
    import font_check
    sample = font_check.characters(SYMBOLS, 2000)
    assert len(sample) > 7 and 'Ag 0123' != sample
    # A font that fails at one of the sizes only is refused
    script = tmp_path / 'check.py'
    script.write_text(f"import sys\nsys.path.insert(0, {os.path.dirname(own_fonts.CHECK)!r})\nimport font_check\n"
                      "from PIL import ImageFont\ntruetype = ImageFont.truetype\n"
                      "def failing(path, size, **kwargs):\n    if size == 200:\n        raise OSError('broken')\n    return truetype(path, size, **kwargs)\n"
                      f"ImageFont.truetype = failing\nfont_check.main({SYMBOLS!r})\n")
    checked = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert checked.returncode != 0 and 'broken' in checked.stderr


def test_the_check_draws_as_lines_with_and_without_raqm(tmp_path):
    import subprocess
    import sys
    sys.path.insert(0, os.path.dirname(own_fonts.CHECK))
    import font_check
    if ImageFont.Layout.RAQM not in font_check.LAYOUTS:
        pytest.skip('Pillow lays out text without Raqm')
    # A font that fails laid out with Raqm only is refused
    script = tmp_path / 'check.py'
    script.write_text(f"import sys\nsys.path.insert(0, {os.path.dirname(own_fonts.CHECK)!r})\nimport font_check\n"
                      "from PIL import ImageFont\ntruetype = ImageFont.truetype\n"
                      "def failing(path, size, layout_engine=None):\n    if layout_engine == ImageFont.Layout.RAQM:\n"
                      "        raise OSError('broken')\n    return truetype(path, size, layout_engine=layout_engine)\n"
                      f"ImageFont.truetype = failing\nfont_check.main({SYMBOLS!r})\n")
    checked = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert checked.returncode != 0 and 'broken' in checked.stderr


def test_a_font_with_a_paragraph_separator_passes_the_check():
    import subprocess
    import sys
    # Noto Sans has a glyph for it, which Raqm refuses to lay out
    checked = subprocess.run([sys.executable, own_fonts.CHECK, '/usr/share/fonts/noto/NotoSans-Regular.ttf'], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stderr


def test_the_limits_of_the_check_stay_below_those_of_the_system(tmp_path):
    import subprocess
    import sys
    script = tmp_path / 'check.py'
    script.write_text(f"import resource, sys\nsys.path.insert(0, {os.path.dirname(own_fonts.CHECK)!r})\nimport font_check\n"
                      "resource.setrlimit(resource.RLIMIT_CPU, (5, 5))\n"
                      f"font_check.main({SYMBOLS!r})\nassert resource.getrlimit(resource.RLIMIT_CPU) == (5, 5)\n")
    drawn = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert drawn.returncode == 0, drawn.stderr


def test_why_a_check_failed_is_in_the_log(client, monkeypatch, caplog):
    monkeypatch.setattr(own_fonts, 'CHECK', os.path.join(os.path.dirname(__file__), 'no_such_check.py'))
    assert add(client).status_code == 400
    assert any('The check of a font ended with 2' in record.getMessage() for record in caplog.records)


def fake_fonts(tmp_path, monkeypatch, server: dict, own: dict):
    """Fonts of the server and added ones with the names given by file name."""
    import logging
    from app import fonts
    folders = {}
    for where, names in (('server', server), ('own', own)):
        folder = tmp_path / where
        folder.mkdir()
        folders[where] = str(folder)
        for name in names:
            with open(SYMBOLS, 'rb') as fh, open(folder / name, 'wb') as out:
                out.write(fh.read())
    names = {**server, **own}
    monkeypatch.setattr(fonts, 'font_info', lambda path: (*names[os.path.basename(path)], None))
    return fonts.Fonts(logging.getLogger(), 'Foo', 'Regular', [folders['server']], False, folders['own']), folders


def test_an_own_font_a_family_of_the_server_takes_the_place_of_is_hidden(tmp_path, monkeypatch):
    found, folders = fake_fonts(tmp_path, monkeypatch, {'foo.ttf': ('Foo', 'Regular'), 'light.ttf': ('Foo Light', 'Regular')},
                                {'own.ttf': ('Foo', 'Light')})
    assert found.fonts['Foo']['Light'] == os.path.join(folders['server'], 'light.ttf')
    assert found.hidden == {os.path.join(folders['own'], 'own.ttf')}


def test_an_own_font_is_no_fallback(tmp_path, monkeypatch):
    found, folders = fake_fonts(tmp_path, monkeypatch, {'foo.ttf': ('Foo', 'Regular')}, {'math.ttf': ('Noto Sans Math', 'Regular')})
    assert os.path.join(folders['own'], 'math.ttf') not in found.fallbacks()


def test_a_style_a_family_of_the_server_takes_is_there_already(client, monkeypatch, tmp_path):
    found, _ = fake_fonts(tmp_path, monkeypatch, {'foo.ttf': ('Foo', 'Regular'), 'light.ttf': ('Foo Light', 'Regular')}, {})
    monkeypatch.setattr(routes, 'get_fonts', lambda fresh=False: found)
    with client.application.test_request_context():
        assert routes._font_there('Foo', 'Light') and not routes._font_there('Foo', 'Heavy')


def test_the_fonts_kept_with_the_labels_are_no_fonts_of_the_server(tmp_path):
    from app import fonts
    labels = tmp_path / 'labels'
    for folder in (fonts.OWN_FOLDER, fonts.OWN_FOLDER + '-removed'):
        (labels / folder).mkdir(parents=True)
        with open(SYMBOLS, 'rb') as fh, open(labels / folder / '0123456789abcdef.ttf', 'wb') as out:
            out.write(fh.read())
    assert fonts.scan([str(tmp_path)], [str(labels / fonts.OWN_FOLDER), str(labels / fonts.OWN_REMOVED)]) == []
    # A folder of fonts of the same name elsewhere is one of the server
    assert len(fonts.scan([str(tmp_path)], [str(tmp_path / 'other' / fonts.OWN_FOLDER)])) == 2


def test_fonts_changed_by_another_process_are_read_before_the_labels_are_locked(client, monkeypatch):
    import app as application
    os.makedirs(folder(client), exist_ok=True)
    with open(SYMBOLS, 'rb') as fh, open(os.path.join(folder(client), '0123456789abcdef.ttf'), 'wb') as out:
        out.write(fh.read())
    locked, read = [], application.init_fonts
    monkeypatch.setattr(application, 'init_fonts', lambda app: locked.append(routes._SAVING.locked()) or read(app))
    assert add(client, EMOJI).status_code == 200
    assert locked and not any(locked)


def test_families_added_both_are_one_family_as_those_of_the_server(tmp_path, monkeypatch):
    found, folders = fake_fonts(tmp_path, monkeypatch, {'foo.ttf': ('Foo', 'Regular')},
                                {'roboto.ttf': ('Roboto', 'Regular'), 'light.ttf': ('Roboto Light', 'Regular')})
    assert found.fonts['Roboto'] == {'Regular': os.path.join(folders['own'], 'roboto.ttf'), 'Light': os.path.join(folders['own'], 'light.ttf')}
    assert 'Roboto Light' not in found.fonts


def test_the_folder_of_the_fonts_added_is_never_one_of_the_server(client):
    from app import fonts
    os.makedirs(folder(client), exist_ok=True)
    with open(SYMBOLS, 'rb') as fh, open(os.path.join(folder(client), '0123456789abcdef.ttf'), 'wb') as out:
        out.write(fh.read())
    # E.g. the labels in the home folder, their fonts in ~/.fonts
    assert fonts.scan([folder(client)], [folder(client)]) == []


def test_a_font_removed_stays_removed_where_those_kept_aside_cannot_all_go(client, monkeypatch):
    monkeypatch.setattr(own_fonts, 'KEPT_REMOVED', 1)
    first, second = add(client).get_json()['font'], add(client, EMOJI).get_json()['font']
    removed = own_fonts.removed_of(client.application.config['LABEL_REPOSITORY_DIR'])
    os.makedirs(os.path.join(removed, 'a folder'))
    for font in (first, second):
        assert client.post(f'{API}/fonts/own/remove', json={'id': font['id']}).status_code == 200
    assert sorted(os.listdir(removed)) == ['a folder', second['id']]


@pytest.mark.parametrize('path, message', [('remove', own_fonts.NOT_REMOVED), ('restore', own_fonts.NOT_RESTORED)])
def test_a_font_that_cannot_be_moved_is_told_plainly(client, monkeypatch, path, message):
    font = add(client).get_json()['font']
    if path == 'restore':
        assert client.post(f'{API}/fonts/own/remove', json={'id': font['id']}).status_code == 200

    def read_only(*args):
        raise PermissionError('Read-only file system')
    monkeypatch.setattr(routes.os, 'replace', read_only)
    response = client.post(f'{API}/fonts/own/{path}', json={'id': font['id']})
    assert (response.status_code, response.get_json()['message']) == (500, message)


def test_a_limit_that_cannot_be_set_leaves_the_font_good(tmp_path):
    import subprocess
    import sys
    script = tmp_path / 'check.py'
    script.write_text(f"import resource, sys\nsys.path.insert(0, {os.path.dirname(own_fonts.CHECK)!r})\nimport font_check\n"
                      "def refused(*args):\n    raise ValueError('not allowed here')\n"
                      f"font_check.resource.setrlimit = refused\nfont_check.main({SYMBOLS!r})\n")
    drawn = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert drawn.returncode == 0 and 'not set: not allowed here' in drawn.stderr


def test_a_check_that_takes_too_long_says_so_in_the_log(client, monkeypatch, tmp_path, caplog):
    slow = tmp_path / 'slow.py'
    slow.write_text('import time\ntime.sleep(5)\n')
    monkeypatch.setattr(own_fonts, 'CHECK', str(slow))
    monkeypatch.setattr(own_fonts, 'CHECK_TIMEOUT', 0.5)
    assert add(client).status_code == 400
    assert any('took too long' in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize('path', ['remove', 'restore'])
@pytest.mark.parametrize('font', ['0123456789abcdef.ttf', '../../etc/passwd', '0123456789ABCDEF.ttf'])
def test_a_font_the_folder_does_not_list_is_refused_before_a_path_is_made_of_it(client, monkeypatch, path, font):
    add(client)
    made, join = [], os.path.join
    monkeypatch.setattr(routes.os.path, 'join', lambda *parts: made.append(parts) or join(*parts))
    response = client.post(f'{API}/fonts/own/{path}', json={'id': font})
    assert (response.status_code, response.get_json()['message']) == (404, own_fonts.NO_SUCH_FONT)
    assert not any(font in parts for parts in made)


def test_a_font_is_kept_by_its_content_not_by_the_name_it_was_sent_with(client):
    font = add(client, SYMBOLS, 'Odd Name.OTF').get_json()['font']
    assert font['id'].endswith('.ttf') and os.listdir(folder(client)) == [font['id']]
