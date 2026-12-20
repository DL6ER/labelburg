"""Lines with right-to-left text, e.g. Arabic or Hebrew: each line goes in
the direction its first letter sets, also drawn in pieces with a fallback
font, wrapped or with letter spacing. Lines of scripts whose letters are
shaped together, e.g. Devanagari, are laid out with Raqm as well."""

import io
import json

import pytest
from PIL import Image, ImageFont, ImageOps

from app.labeldesigner import bidi, label
from app.labeldesigner.routes import create_label_from_request

from tests.helpers import EXAMPLE_FORMDATA, make_client

# Letters that all join, so that a word is one shape: "b" and a long word
SHORT, LONG = 'ب', 'سمسمسم'
# DejaVu Sans has Arabic, DejaVu Serif not: there it comes from DejaVu Sans
FONTS = ['DejaVu Sans,Book', 'DejaVu Serif,Book']
# Where Pillow has no Raqm or FriBidi, lines are drawn as before
needs_bidi = pytest.mark.skipif(not label.BIDI, reason='Pillow lays out text without Raqm and FriBidi')


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)


def line(text, font='DejaVu Serif,Book', **settings) -> dict:
    return dict({'font': font, 'text': text, 'size': '60', 'align': 'center'}, **settings)


def preview(client, *lines, **settings) -> Image.Image:
    data = dict(EXAMPLE_FORMDATA, border_thickness='0', text=json.dumps(list(lines)), **settings)
    response = client.post('/labeldesigner/api/preview?return_format=png', data=data)
    assert response.status_code == 200
    return Image.open(io.BytesIO(response.data)).convert('L')


def ink(image: Image.Image) -> Image.Image:
    return ImageOps.invert(image).point(lambda p: 255 if p > 127 else 0)


def words(image: Image.Image, gap=14) -> list[int]:
    """The widths of what is drawn from left to right, apart where at least
    gap columns are blank."""
    marks = ink(image)
    columns = [marks.crop((x, 0, x + 1, marks.height)).getbbox() is not None for x in range(marks.width)]
    spans, start, blank = [], None, 0
    for x, inked in enumerate(columns + [False] * gap):
        if inked:
            start = x if start is None else start
            blank = 0
        elif start is not None:
            blank += 1
            if blank == gap:
                spans.append(x - gap + 1 - start)
                start = None
    return spans


def test_the_image_lays_out_right_to_left_text():
    assert label.BIDI


@needs_bidi
@pytest.mark.parametrize('text, direction', [
    (f'{SHORT} {LONG}', 'rtl'), (f'Price {SHORT}', 'ltr'), ('25 שלום', 'rtl'), ('Price 25', None), ('', None)])
def test_the_first_letter_sets_the_direction(text, direction):
    assert bidi.direction(text) == direction


@needs_bidi
def test_pieces_are_put_in_the_order_they_are_drawn():
    assert bidi.visual((('Price ', 'a'), (SHORT, 'b')), 'ltr') == (('Price ', 'a', 'ltr'), (SHORT, 'b', 'rtl'))
    assert bidi.visual(((f'{SHORT} ', 'b'), ('ABC', 'a')), 'rtl') == (('ABC', 'a', 'ltr'), (f'{SHORT} ', 'b', 'rtl'))
    # A part of a right-to-left line, wrapped, keeps its direction
    assert bidi.visual((('ABC ', 'a'), (SHORT, 'b')), 'rtl') == ((SHORT, 'b', 'rtl'), (' ', 'a', 'rtl'), ('ABC', 'a', 'ltr'))
    # Numbers in it go left to right
    assert bidi.visual(((f'{SHORT} 25', 'a'),), 'rtl') == (('25', 'a', 'ltr'), (f'{SHORT} ', 'a', 'rtl'))
    # Without right-to-left text, the pieces stay as they are
    assert bidi.visual((('Price 25', 'a'),), 'ltr') == (('Price 25', 'a', 'ltr'),)


@needs_bidi
@pytest.mark.parametrize('font', FONTS)
def test_the_first_word_of_a_right_to_left_line_is_on_the_right(client, font):
    long, short = words(preview(client, line(f'{SHORT} {LONG}', font)))
    assert short < long / 2
    short, long = words(preview(client, line(f'{LONG} {SHORT}', font)))
    assert short < long / 2


@needs_bidi
@pytest.mark.parametrize('font', FONTS)
def test_a_line_is_the_same_drawn_at_once_or_in_pieces(client, font):
    # A Latin word in a right-to-left line stays on the left, after it
    rtl = words(preview(client, line(f'{LONG} {SHORT} Hi', font)))
    assert len(rtl) == 3 and rtl[1] < rtl[0] and rtl[1] < rtl[2]
    hi = words(preview(client, line('Hi', font)))[0]
    assert abs(rtl[0] - hi) <= 2


@needs_bidi
@pytest.mark.parametrize('font', FONTS)
def test_a_left_to_right_line_keeps_its_order(client, font):
    hi = words(preview(client, line('Hi', font)))[0]
    drawn = words(preview(client, line(f'Hi {SHORT}', font)))
    assert abs(drawn[0] - hi) <= 2 and drawn[1] < hi


@needs_bidi
def test_a_wrapped_right_to_left_line_keeps_its_direction(client):
    # The second part starts with a Latin word, it is still right to left
    text = ' '.join([LONG] * 8 + ['ABC', SHORT])
    data = dict(EXAMPLE_FORMDATA, label_size='62', text_wrap='1', text=json.dumps([line(text)]))
    with client.application.test_request_context():
        made = create_label_from_request(data)
        made.generate()
    parts = [entry[2] for entry in made._measure()[0]]
    assert len(parts) > 1 and parts[-1]['text'].startswith('ABC')
    assert {made._direction(part) for part in parts} == {'rtl'}


@needs_bidi
def test_a_checkbox_is_right_of_right_to_left_text(client):
    text = words(preview(client, line(LONG)), gap=5)[0]
    for align in ('left', 'center', 'right'):
        drawn = words(preview(client, line(LONG, align=align, checkbox=True)), gap=5)
        assert len(drawn) == 2 and abs(drawn[0] - text) <= 2 and drawn[1] < text / 2
    # Left to right it stays in front
    h = words(preview(client, line('H')), gap=5)[0]
    drawn = words(preview(client, line('H', align='left', checkbox=True)), gap=5)
    assert len(drawn) == 2 and abs(drawn[1] - h) <= 2


@needs_bidi
@pytest.mark.parametrize('font', FONTS)
def test_letter_spacing_keeps_the_letters_of_a_word_joined(client, font):
    plain = words(preview(client, line(LONG, font)))
    spaced = words(preview(client, line(LONG, font, letter_spacing=0.5)))
    assert spaced == plain
    # The words move apart
    assert ink(preview(client, line(f'{SHORT} {LONG}', font, letter_spacing=0.5))).getbbox() != \
        ink(preview(client, line(f'{SHORT} {LONG}', font))).getbbox()


@needs_bidi
def test_only_lines_with_right_to_left_text_are_laid_out_with_raqm(client):
    path = client.application.extensions['fonts'].get_path('DejaVu Serif,Book')
    assert label._load_font(path, 60).layout_engine == ImageFont.Layout.BASIC
    assert label._load_font(path, 60, True).layout_engine == ImageFont.Layout.RAQM


@needs_bidi
@pytest.mark.parametrize('text', ['\u05e9\u05dc\u05d5\u05dd\u2029abc', '\u05e9\u05dc\u05d5\u05dd \x1c abc', 'abc \x85 \u05e9\u05dc\u05d5\u05dd'])
@pytest.mark.parametrize('settings', [{}, {'letter_spacing': 0.2}, {'checkbox': True}, {'inverted': True}, {'underline': True}],
                         ids=['plain', 'spaced', 'checkbox', 'inverted', 'underline'])
def test_paragraph_separators_in_a_right_to_left_line_are_drawn(client, text, settings):
    # Raqm refuses to lay them out, the font of the line draws them without it
    assert ink(preview(client, line(text, 'DejaVu Sans,Book', **settings))).getbbox()


@needs_bidi
def test_a_line_of_a_shaped_script_is_laid_out_with_raqm(client, monkeypatch):
    # The vowel sign of "ki" goes in front of its consonant, over it
    shaped = ink(preview(client, line('\u0915\u093f', 'FreeSerif,Regular'))).getbbox()
    monkeypatch.setattr(label, 'BIDI', False)
    unshaped = ink(preview(client, line('\u0915\u093f', 'FreeSerif,Regular'))).getbbox()
    assert shaped[2] - shaped[0] < unshaped[2] - unshaped[0]


@needs_bidi
@pytest.mark.parametrize('word', [LONG, '\u07d2\u07de\u07cf'], ids=['arabic', 'nko'])
def test_letter_spacing_leaves_a_word_of_a_cursive_script_whole(client, word):
    assert words(preview(client, line(word, letter_spacing=0.5))) == words(preview(client, line(word)))


def test_letter_spacing_goes_between_what_cursive_scripts_do_not_join():
    # Digits and punctuation are no letters, a ZWNJ stays in its word
    assert label._spaced('\u0633\u0639\u0631\u060c \u0662\u0665') == ['\u0633\u0639\u0631', '\u060c', ' ', '\u0662', '\u0665']
    assert label._spaced('\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645') == ['\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645']
    # Other scripts are spaced, a consonant after a virama stays with its
    # conjunct, e.g. in Devanagari
    assert label._spaced('\u0928\u092e\u0938\u094d\u0924\u0947') == ['\u0928', '\u092e', '\u0938\u094d\u0924\u0947']
    assert label._spaced('\u0e2a\u0e27\u0e31\u0e2a') == ['\u0e2a', '\u0e27\u0e31', '\u0e2a']


@needs_bidi
def test_a_right_to_left_line_is_drawn_with_the_default_font_where_its_font_fails(client, monkeypatch):
    def failing(*args):
        raise OSError('broken')
    monkeypatch.setattr(label, '_load_font', failing)
    monkeypatch.setattr(label, '_load_measured_font', failing)
    assert ink(preview(client, line(f'{SHORT} {LONG}'))).getbbox()
