from .enums import LabelContent, LabelOrientation, LabelType
from . import bidi, codes, icons
from .cable_flag import flag_box, flag_size, flag_strip
from app.fonts import EMOJI_FONT_PATH, font_info, has_glyphs
from .dates import LANGUAGES as DATE_LANGUAGES, format_date
import os
import uuid
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageChops, ImageOps, features
import logging
from barcode.errors import BarcodeError
import calendar
import collections
import datetime
import functools
import json
import math
import re
import random
import string
import struct
import threading
import copy
import unicodedata
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

# Constants
WARNING_TEXT_LENGTH = 500
MAX_TEXT_LENGTH = 10_000
MAX_TOTAL_TEXT_LENGTH = 100_000
DEFAULT_RANDOM_LENGTH = 64
MAX_RANDOM_LENGTH = 10_000
MAX_IMAGE_SCALING_FACTOR = 500.0
# The dots of a 2D code of a label that leaves them out
DEFAULT_CODE_DOTS = 10
# Upper limit for the label and every image created on the way, enough for a
# 62 mm wide label of about 2 m length at 600 dpi
MAX_LABEL_PIXELS = 64_000_000
# Text filled into the label grows to at most this font size, e.g. a short
# word along endless tape
MAX_FILL_SIZE = 2000
# Text filled into endless tape makes the label at most this many times as
# long as the tape is wide, about a meter on 62 mm tape at any resolution,
# e.g. many lines across the tape
MAX_FILLED_RATIO = 16
# Fitted, the short side of a wide 2D code fills the tape, along wide tape it
# makes a label of up to a meter. Longer than this, in mm, it is said so.
LONG_CODE_LABEL = 200
# Where an image or code can be next to the text, or behind it: the text in
# the picture
IMAGE_POSITIONS = ('above', 'below', 'left', 'right', 'behind')
# The distance of the text in a picture from its edges, of its shorter side
PICTURE_INSET = 0.06
# The outline and the glow around the letters of a line, of its size
OUTLINE_WIDTH = 0.06
GLOW_RADIUS = 0.12
# The room inside the box around a line and the cells of a table, across and
# up and down, and between a line and the rule under it, of the size of the
# line. Their lines are as thick as an underline.
BOX_ROOM_X = 0.25
BOX_ROOM_Y = 0.08
RULE_GAP = 0.2
# Stands for each | written between the cells of a row of a table, a
# noncharacter no text has, so that the values of blanks keep theirs
CELL = '\ufdd0'
# The parts of a label that can be placed in any order, side by side as the
# text reads (row) or one below the other (column)
PARTS = ('image', 'code', 'text')
PARTS_DIRECTIONS = ('row', 'column')
PARTS_ORDER_REFUSED = 'parts_order must name image, code or text, separated by commas'
PARTS_TWICE_REFUSED = 'parts_order must name each part once'
PARTS_DIRECTION_REFUSED = 'parts_direction must be row or column'
# The contents of labels with an image, by its colors
IMAGE_CONTENTS = (LabelContent.IMAGE_BW, LabelContent.IMAGE_GRAYSCALE, LabelContent.IMAGE_RED_BLACK, LabelContent.IMAGE_COLORED)
# Where the content is on a label that has room to spare above and below it
VERTICAL_ALIGNMENTS = ('top', 'center', 'bottom')
# The date format of a blank, e.g. %d.%m.%Y. A long one would make a long
# date of every blank.
MAX_DATE_FORMAT_LENGTH = 100
# A blank with a fixed list of choices has at most this many, each at most
# this long
MAX_BLANK_CHOICES = 50
MAX_BLANK_CHOICE_LENGTH = 200
# The characters of random texts, each line but the last is as high as they
# are in its font
PRINTABLE = string.ascii_letters + string.digits + string.punctuation
# A line of text is drawn from the top of its start, middle or end
TEXT_ANCHORS = {'left': 'lt', 'center': 'mt', 'right': 'rt'}
# The zero width joiner, variation selectors and tags of emoji sequences.
# A font laid out with Raqm shapes the sequences and hides them. Without it
# they are left out: some fonts draw them, e.g. Liberation Sans a bar, and a
# font without them its missing glyph.
RAQM = features.check('raqm')
INVISIBLE = frozenset(map(chr, (0x200D, *range(0xFE00, 0xFE10), *range(0xE0020, 0xE0080), *range(0xE0100, 0xE01F0))))
# Lines with right-to-left text or of SHAPED scripts are laid out with
# Raqm, the others without: it would move the letters of all text a little,
# e.g. with its kerning
BIDI = RAQM and bidi.available()
# Scripts whose letters are shaped together, e.g. joined like Arabic or
# combined like Devanagari
SHAPED = ((0x0600, 0x08FF), (0x0900, 0x0DFF), (0x0E00, 0x0FFF), (0x1000, 0x109F), (0x1700, 0x18AF), (0x1900, 0x1AAF),
          (0x1B00, 0x1C4F), (0xA800, 0xABFF), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF), (0x10D00, 0x10D3F), (0x11000, 0x11FFF),
          (0x1E900, 0x1E95F))
# The cursive scripts, whose letters join: Arabic, Syriac, N'Ko, Mandaic,
# Mongolian, Phags-pa, Hanifi Rohingya and Adlam. As CSS does it, letter
# spacing leaves their words whole.
CURSIVE = ((0x0600, 0x07BF), (0x07C0, 0x07FF), (0x0840, 0x085F), (0x0860, 0x08FF), (0x1800, 0x18AF), (0xA840, 0xA87F),
           (0xFB50, 0xFDFF), (0xFE70, 0xFEFF), (0x10D00, 0x10D3F), (0x1E900, 0x1E95F))
# The zero width non-joiner, which stays in a word, e.g. in Persian
ZWNJ = '\u200c'
# Paragraph separators, which Raqm refuses to lay out
PARAGRAPH_SEPARATORS = re.compile('[\n\r\x1c-\x1e\x85\u2029]')

# Room added between the characters of a line, in parts of its size
MIN_LETTER_SPACING, MAX_LETTER_SPACING = -0.2, 1.0
LETTER_SPACING_REFUSED = f'letter_spacing must be a number from {MIN_LETTER_SPACING:g} to {MAX_LETTER_SPACING:g}'

# Pillow refuses to open images with more than twice this number of pixels,
# so uploaded images above MAX_LABEL_PIXELS are rejected right when decoding
Image.MAX_IMAGE_PIXELS = MAX_LABEL_PIXELS // 2
# Environment variables that were not allowed in a template, logged only once.
# Bounded, the names come from the requests.
_REFUSED_ENV_VARS: set = set()
_MAX_REFUSED_ENV_VARS = 100
# A blank, filled in when the label is printed, as the label designer stores it
BLANK_TEMPLATE = re.compile(r"\{\{blank:([^}]+)\}\}")
# {{datetime:<format>}}, {{datetime+5d:<format>}} moved from now, see shift_date
DATETIME_TEMPLATE = re.compile(r"\{\{datetime([+-]\d{1,6}(?:min|[hdwmy]))?:([^}]+)\}\}")


class TextTooLong(ValueError):
    """Text longer than a label may have, or a date format that would make
    it so: a request too large."""


# The luma ImageEnhance.Color blends a color with, as Image.convert('L')
LUMA = (0.299, 0.587, 0.114)


def saturate(img: Image.Image, factor: float) -> Image.Image:
    """img with its colors factor times as saturated, ImageEnhance.Color."""
    return ImageEnhance.Color(img).enhance(factor)


def printed_matrix(factor: float) -> tuple[float, ...]:
    """saturate() by factor as the values of an SVG feColorMatrix, for the
    label designer to show labels as printed."""
    rows = [[LUMA[column] * (1 - factor) + (factor if row == column else 0) for column in range(3)] + [0, 0] for row in range(3)]
    return tuple(round(value, 6) for row in rows for value in row) + (0, 0, 0, 1, 0)


def on_white(img: Image.Image) -> Image.Image:
    """img as it is printed: its transparent parts white like the label,
    without transparency."""
    if 'A' not in img.getbands() and 'transparency' not in img.info:
        return img
    rgba = img.convert('RGBA')
    return Image.alpha_composite(Image.new('RGBA', rgba.size, 'white'), rgba).convert('RGB')


def check_image_position(value) -> str | None:
    """The side of the text an image or code is on, None where none is
    given (left out or empty), ValueError for another."""
    value = value or None
    if value is not None and value not in IMAGE_POSITIONS:
        raise ValueError("image_position must be above, below, left, right or behind")
    return value


def check_parts_order(value) -> tuple[str, ...] | None:
    """The parts in the order given, e.g. "image,code,text", None where none
    is given (left out or empty), ValueError for an unknown part or one
    named twice."""
    if value is None or value == '':
        return None
    names = [name.strip() for name in str(value).split(',')]
    if not all(name in PARTS for name in names):
        raise ValueError(PARTS_ORDER_REFUSED)
    if len(set(names)) < len(names):
        raise ValueError(PARTS_TWICE_REFUSED)
    return tuple(names)


def check_parts_direction(value) -> str | None:
    """row or column, None where none is given (left out or empty),
    ValueError for another."""
    value = value or None
    if value is not None and value not in PARTS_DIRECTIONS:
        raise ValueError(PARTS_DIRECTION_REFUSED)
    return value


def check_vertical_align(value) -> str:
    """Where the content is placed between the top and bottom margins: top,
    center or bottom. Left out or empty: in the middle."""
    if value is None or value == '':
        return 'center'
    if value not in VERTICAL_ALIGNMENTS:
        raise ValueError("vertical_align must be top, center or bottom")
    return value


def check_letter_spacing(value) -> float:
    """The room added between the characters of a line in parts of its
    size, e.g. 0.1. Left out or empty: none."""
    if value is None or value == '':
        return 0.0
    try:
        spacing = float(value) if isinstance(value, (int, float, str)) and not isinstance(value, bool) else math.nan
    except ValueError:
        spacing = math.nan
    # Not a number is outside as well
    if not MIN_LETTER_SPACING <= spacing <= MAX_LETTER_SPACING:
        raise ValueError(LETTER_SPACING_REFUSED)
    return spacing


# Bounded, the texts come from the requests
@functools.lru_cache(maxsize=256)
def _line_direction(text: str) -> str | None:
    """'rtl' or 'ltr' for text laid out with Raqm, see _direction()."""
    return bidi.direction(text) or ('ltr' if any(_within(char, SHAPED) for char in text) else None)


def _marked_cells(text: str) -> str:
    """text with each | outside its templates as CELL."""
    pieces = re.split(r'(\{\{.*?\}\})', text)
    return ''.join(piece if k % 2 else piece.replace('|', CELL) for k, piece in enumerate(pieces))


def _raqm(font) -> bool:
    return getattr(font, 'layout_engine', None) == ImageFont.Layout.RAQM


def _within(char: str, ranges) -> bool:
    return any(first <= ord(char) <= last for first, last in ranges)


def _cursive(char: str) -> bool:
    """Whether char is a letter or mark of a CURSIVE script, or a ZWNJ."""
    return char == ZWNJ or _within(char, CURSIVE) and unicodedata.category(char)[0] in 'LM'


def _spaced(text: str) -> list[str]:
    """text in the pieces letter spacing puts room between: its graphemes,
    a consonant after a virama with the one before it and the letters of a
    word in a CURSIVE script together, which would lose their shapes."""
    pieces: list[str] = []
    for piece in _graphemes(text):
        if pieces and (unicodedata.combining(pieces[-1][-1]) == 9 or _cursive(piece[0]) and _cursive(pieces[-1][-1])):
            pieces[-1] += piece
        else:
            pieces.append(piece)
    return pieces


def _graphemes(text: str) -> list[str]:
    """text in the characters a reader sees, each with what belongs to it:
    the marks on a letter, the parts of an emoji joined to it or its skin
    tone, and the two letters of a flag."""
    def flag(char):
        return '\U0001F1E6' <= char <= '\U0001F1FF'
    pieces: list[str] = []
    for char in text:
        last = pieces[-1] if pieces else ''
        if last and (unicodedata.category(char).startswith('M') or char == '\u200d' or last.endswith('\u200d')
                     or '\U0001F3FB' <= char <= '\U0001F3FF' or (flag(char) and len(last) == 1 and flag(last))):
            pieces[-1] += char
        else:
            pieces.append(char)
    return pieces


def check_image_size(width: int, height: int) -> None:
    """Refuse to create images that would exhaust the memory."""
    if width * height > MAX_LABEL_PIXELS:
        raise ValueError(f"Label is too large ({int(width)} x {int(height)} pixels)")


def long_code_warning(length: int) -> str:
    """What the label designer says of a fitted wide 2D code that makes the
    label length mm long."""
    return f"This code makes the label {length} mm long. A QR code, or a fixed size for this code, gives a shorter label."


# What the label designer says of a code with dots or bars too narrow to
# scan, see codes.too_small(). Less text makes larger dots only where the
# code is fitted, a barcode next to an image is sized with it.
SMALL_CODE = 'This code may be too small to scan. Make it larger or shorten its text.'
SMALL_SIZED_CODE = 'This code may be too small to scan. Make it larger.'
SMALL_BARCODE_NEXT_TO_IMAGE = 'This code may be too small to scan. Use a QR code next to an image.'


# The codes of {{datetime:<format>}} the label designer explains. Their
# examples come from what fills in the labels, for a day that tells day and
# month apart; those of names also in each language of dates.
DATETIME_CODES = (
    ('%d', 'Day of the month'),
    ('%-d', 'Day of the month, no leading zero'),
    ('%a', 'Weekday, short'),
    ('%A', 'Weekday'),
    ('%u', 'Weekday as a number, Monday is 1'),
    ('%j', 'Day of the year'),
    ('%m', 'Month'),
    ('%-m', 'Month, no leading zero'),
    ('%b', 'Month name, short'),
    ('%B', 'Month name'),
    ('%y', 'Year, two digits'),
    ('%Y', 'Year'),
    ('%V', 'Calendar week, starting on Monday'),
    ('%H', 'Hour, 24-hour clock'),
    ('%I', 'Hour, 12-hour clock'),
    ('%p', 'AM or PM'),
    ('%M', 'Minute'),
    ('%S', 'Second'),
    ('%x', 'Date'),
    ('%X', 'Time'),
    ('%%', 'A % sign'),
)
DATETIME_EXAMPLE = datetime.datetime(2026, 3, 7, 14, 5, 9)
NAME_CODES = ('%a', '%A', '%b', '%B')


def datetime_codes() -> dict:
    """The codes with what they stand for and their example, the examples of
    the codes of names in each language of dates, and the time of the
    examples."""
    when = DATETIME_EXAMPLE
    return {'example': f'{when:%A}, {when.day} {when:%B %Y, %H:%M:%S}',
            'codes': [[code, meaning, when.strftime(code)] for code, meaning in DATETIME_CODES],
            'languages': {language: {code: format_date(when, code, language) for code in NAME_CODES} for language in DATE_LANGUAGES}}


# {{asn}}, an archive serial number of Paperless-ngx (paperless.py), or
# {{asn:5}} with as many digits, e.g., 00042
ASN_TEMPLATE = re.compile(r'\{\{asn(?::(\d{1,2}))?\}\}')


def asn_text(start: int, index: int, digits: str | None) -> str:
    """The ASN of the label index (0 is the first) of a job starting at start."""
    return str(start + index).zfill(int(digits or 0))


# The start of a counter is at most this long, its step at most this large
MAX_COUNTER_START_LENGTH = 12
MAX_COUNTER_STEP = 1000000
# {{counter[:<start>[:<step>]][:continue]}}: with continue, a counter of a
# saved label goes on from its last print, see counters.py
COUNTER_TEMPLATE = re.compile(r"\{\{counter(?::(?!continue\}\})([0-9A-Za-z]+)(?::(-?[0-9]+))?)?(:continue)?\}\}")
# The print types that draw a code
CODE_PRINT_TYPES = ('qrcode', 'qrcode_text', 'image_qrcode_text')


def counter_key(start: str | None, step) -> str:
    """The name of a continuing counter, "<start>:<step>", its step as a number."""
    return f'{start or 1}:{int(step or 1)}'


def counter_value(start: str, step: int, index: int) -> str:
    """The counter on copy index (0 is the first): start, written as the values
    should look, plus step per copy. Digits keep their count (001, 002, ...),
    letters count A ... Z, AA, AB, ... in their case."""
    if start.isdigit():
        return str(int(start) + step * index).zfill(len(start))
    if not (start.isascii() and start.isalpha()):
        raise ValueError(f"A counter starts at a number or at letters, e.g., 001 or A, not {_begun(start)}")
    # Letters as a number: A is 1, Z 26, AA 27
    number = 0
    for letter in start.upper():
        number = number * 26 + ord(letter) - ord('A') + 1
    number += step * index
    letters = ''
    while number > 0:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord('A') + rest) + letters
    return letters if start.isupper() else letters.lower()


def check_counter(start: str, step: str) -> int:
    """The step of a counter that starts at start, ValueError for a start
    that is neither digits nor letters of one case, or one too long, and a
    step that is no whole number from 1 to MAX_COUNTER_STEP."""
    if not re.fullmatch(r"[0-9]+|[A-Z]+|[a-z]+", start):
        raise ValueError(f"A counter starts at a number or at letters, e.g., 001 or A, not {_begun(start)}")
    if len(start) > MAX_COUNTER_START_LENGTH:
        raise ValueError(f"A counter starts at {MAX_COUNTER_START_LENGTH} digits or letters at most")
    # Without its leading zeros, as int() takes no thousands of digits
    digits = step.lstrip('0') if step.isascii() and step.isdigit() else ''
    if not digits or len(digits) > len(str(MAX_COUNTER_STEP)) or int(digits) > MAX_COUNTER_STEP:
        raise ValueError(f"The step of a counter is a whole number from 1 to {MAX_COUNTER_STEP}, not {_begun(step)}")
    return int(digits)


def _begun(value: str) -> str:
    """The start of a long value a refusal names, as the log keeps it."""
    return value if len(value) <= 20 else value[:20] + '...'


# A date moved from today, e.g., +5d (days), -1w (weeks), +6m (months) or +1y
# (years), at most a hundred years. A date and time also by hours or minutes,
# e.g., +2h or +30min: a date blank has no time.
DATE_OFFSET = re.compile(r"([+-])(\d{1,6})([dwmy])", re.ASCII)
TIME_OFFSET = re.compile(r"([+-])(\d{1,6})(min|[hdwmy])", re.ASCII)
MAX_DATE_OFFSET = {'min': 999999, 'h': 876600, 'd': 36525, 'w': 5218, 'm': 1200, 'y': 100}


def shift_date(when, offset: str):
    """when, a date or a date and time, moved by offset, e.g., +5d. Months and
    years are calendar months: the day stays, or becomes the last day of a
    shorter month (January 31 + 1m is the last day of February)."""
    match = (TIME_OFFSET if isinstance(when, datetime.datetime) else DATE_OFFSET).fullmatch(offset)
    if match is None:
        raise ValueError(f"A date offset is a sign, a number and d, w, m or y, e.g., +5d, not {offset}")
    sign, amount, unit = match.groups()
    if int(amount) > MAX_DATE_OFFSET[unit]:
        raise ValueError(f"A date offset is at most a hundred years, not {offset}")
    amount = int(amount) if sign == '+' else -int(amount)
    if unit in ('h', 'min'):
        return when + datetime.timedelta(hours=amount) if unit == 'h' else when + datetime.timedelta(minutes=amount)
    if unit in 'dw':
        return when + datetime.timedelta(days=amount * 7 if unit == 'w' else amount)
    year, month = divmod(when.year * 12 + when.month - 1 + (amount * 12 if unit == 'y' else amount), 12)
    return when.replace(year=year, month=month + 1, day=min(when.day, calendar.monthrange(year, month + 1)[1]))


def check_blank_choices(name: str, field: dict) -> None:
    """ValueError unless a choice blank has 1 to MAX_BLANK_CHOICES different
    choices, texts or numbers (as written) of at most MAX_BLANK_CHOICE_LENGTH
    characters, and its default, if any, among them."""
    choices = field.get('choices')
    if (not isinstance(choices, list) or not 1 <= len(choices) <= MAX_BLANK_CHOICES
            or not all(isinstance(choice, (str, int, float)) and not isinstance(choice, bool)
                       and str(choice).strip() and len(str(choice)) <= MAX_BLANK_CHOICE_LENGTH for choice in choices)):
        raise ValueError(f"The blank {name} needs 1 to {MAX_BLANK_CHOICES} choices, "
                         f"each a text of at most {MAX_BLANK_CHOICE_LENGTH} characters")
    if len(set(map(str, choices))) < len(choices):
        raise ValueError(f"The blank {name} has a choice twice")
    if field.get('default') not in (None, '') and str(field['default']) not in map(str, choices):
        raise ValueError(f"The default of the blank {name} is none of its choices")


def check_blank_choice(name: str, field: dict, value: str) -> None:
    """ValueError if field is a choice blank and value none of its choices."""
    if field.get('type') == 'choice' and value not in map(str, field.get('choices') or []):
        raise ValueError(f'"{value}" is none of the choices of the blank {name}')


def iso_date(value: str) -> datetime.date | None:
    """value as a date if it is one like 2026-11-03."""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value, re.ASCII):
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            pass
    return None


# Colors of text, codes and borders: black and red for QL printers, any
# color as #rrggbb for the VC-500W
COLORS = {'black': (0, 0, 0), 'red': (255, 0, 0)}


def parse_color(value) -> Tuple[int, int, int]:
    if isinstance(value, str) and value in COLORS:
        return COLORS[value]
    if isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value):
        return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
    raise ValueError(f'Unknown color: {value}')


class SimpleLabel:
    """
    Represents a label with text, image, barcode, and QR code support.
    Handles rendering, template processing, and layout.
    """
    def __init__(
        self,
        width: int = 0,
        height: int = 0,
        label_content: LabelContent = LabelContent.TEXT_ONLY,
        label_orientation: LabelOrientation = LabelOrientation.STANDARD,
        label_type: LabelType = LabelType.ENDLESS_LABEL,
        barcode_type: str = "QR",
        label_margin: Tuple[int, int, int, int] = (0, 0, 0, 0),
        fore_color: Tuple[int, int, int] = (0, 0, 0),
        text: Optional[List[Dict[str, Any]]] = None,
        qr_size: int = DEFAULT_CODE_DOTS,
        qr_correction: str = 'L',
        image_fit: bool = False,
        image_crop: bool = False,
        image_scaling_factor: float = 100.0,
        image_rotation: int = 0,
        image: Optional[Union[Image.Image, None]] = None,
        border_thickness: int = 0,
        border_roundness: int = 0,
        border_distance: Tuple[int, int] = (0, 0),
        border_color: Tuple[int, int, int] = (0, 0, 0),
        timestamp: int = 0,
        counter: int = 0,
        total: int = 1,
        asn: int | None = None,
        counter_starts: dict | None = None,
        red_support: bool = False,
        code_text: str = '',
        template_env_vars: frozenset = frozenset(),
        warnings: list[str] | None = None,
        shrink_text: bool = False,
        fill_text: bool = False,
        text_wrap: bool = False,
        image_text_gap: int | None = None,
        image_position: str | None = None,
        parts_order: str | None = None,
        parts_direction: str | None = None,
        blanks: dict[str, str] | None = None,
        blank_fields: dict | None = None,
        mark_blanks: bool = False,
        layouts: dict | None = None,
        with_code: bool = False,
        flag_wrap: int = 0,
        flag_dpi: int = 300,
        dpi: int = 300,
        fixed_length: bool = False,
        vertical_align: str = 'center',
        mirror: bool = False,
        image_size: tuple | None = None,
        image_dots: float = 1.0,
        barcode_dots: float = 1.0,
        date_format: str = '%Y-%m-%d',
        fallback_fonts: tuple[str, ...] = (),
        date_language: str = '',
        image_saturation: float = 1.0,
        table: bool = False,
    ):
        """Initialize a SimpleLabel object. warnings are problems found
        before, e.g. a font that is not installed. blanks are the values
        for the blanks ({{blank:<name>}}) by name, blank_fields their
        settings as saved with the label, e.g. {"Box": {"type": "number",
        "default": "1"}} or {"Frozen on": {"type": "date", "format":
        "%d.%m.%Y"}}. With mark_blanks the text shows blanks without a value
        as their name and a question mark, as the label designer previews
        them. with_code puts a code next to the image of an image label, on
        the other side of the text; parts_order and parts_direction place
        image, code and text in any order (see _arrangement()). With
        fixed_length an endless label has the size given, it does not grow
        with its content. vertical_align places the content at the top, in
        the center or at the bottom of a label that does not grow with it in
        height. dpi tells the length of the label in mm, which warnings
        name. date_format writes the dates of blanks without a format of
        their own, date_language names months and weekdays in its language
        (see dates.py), English if empty. fallback_fonts draw what the font
        of a line has no glyph for, the first that has it. image_saturation
        is that of the image as placed on the label, e.g., 0.5 for half as
        saturated. With table, lines with | between their cells are the rows
        of tables, see _tabled()."""
        # Input validation
        if width < 0 or height < 0:
            raise ValueError("Width and height must be non-negative.")
        if border_thickness < 0:
            raise ValueError("Border thickness must be non-negative.")
        if qr_size < 1:
            raise ValueError("QR size must be positive.")
        if image_scaling_factor <= 0:
            raise ValueError("Image scaling factor must be > 0.")
        if image_scaling_factor > MAX_IMAGE_SCALING_FACTOR:
            raise ValueError(f"Image scaling factor must not exceed {MAX_IMAGE_SCALING_FACTOR:g}.")
        if image_rotation < 0 or image_rotation > 360:
            raise ValueError("Image rotation must be between 0 and 360 inclusive.")
        self._width = width
        self._height = height
        self.label_content = label_content
        self.label_orientation = label_orientation
        self.label_type = label_type
        self.barcode_type = barcode_type
        self._label_margin = label_margin
        self._fore_color = fore_color
        self.text = None
        self.input_text = text
        self._qr_size = qr_size
        self.qr_correction = qr_correction
        self._image = image
        self._image_saturation = image_saturation
        self._image_fit = image_fit
        self._image_crop = image_crop
        self._image_scaling_factor = image_scaling_factor
        self._image_rotation = image_rotation
        # Problems found before and by generate(), e.g. text that does not fit
        self._given_warnings = list(warnings or [])
        self.warnings = list(self._given_warnings)
        self._border_thickness = border_thickness
        self._border_roundness = border_roundness
        self._border_distance = border_distance
        self._border_color = border_color
        self._counter = counter
        # The number of labels of the print job, which {{total}} shows
        self._total = total
        # The archive serial number of the first label of the job, see paperless.py
        self._asn = asn
        # Where the continuing counters of a saved label start, by
        # "<start>:<step>", see counters.py
        self._counters = counter_starts or {}
        self._timestamp = timestamp
        self._red_support = red_support
        self._code_text = code_text
        # The code with its templates replaced, set when the label is generated
        self.code_text = code_text
        self._template_env_vars = template_env_vars
        # Text that does not fit is drawn smaller by this factor instead of
        # being cut off
        self._shrink_text = shrink_text
        # Text made as large as fits, the lines keep the ratio of their sizes
        self._fill_text = fill_text
        # A cable flag with a wrap of this many dots at flag_dpi, 0 for none
        self._flag_wrap = flag_wrap
        self._flag_dpi = flag_dpi
        self._dpi = dpi
        # Lines wider than the room for the text wrap at spaces into lines
        # with their settings. How wide the lines may be, None where they do
        # not wrap, is set before the text is laid out, see _wrap_room().
        self._text_wrap = text_wrap
        self._wrap_width: int | None = None
        # The text measured at each set of line sizes, see _measure(), shared
        # by the copies of a print job where given
        self._shared_layouts = layouts
        # An endless label of a given length is laid out like a die-cut one
        self._fixed_length = fixed_length
        # See lengthen()
        self._min_length = 0
        self._layouts: dict = {}
        self._picture_box = None
        self._text_key = ''
        self._text_scale = 1.0
        # The orientation was chosen to fit an image best, not by the
        # request, see turn_to_fit()
        self.auto_orientation = False
        # Distance between an image or code and the text in dots. None
        # chooses it from the size of the text.
        if image_text_gap is not None and image_text_gap < 0:
            raise ValueError("The distance between image and text must be non-negative.")
        self._image_text_gap = image_text_gap
        # Where an image or code is next to the text, see _image_side()
        self._image_position = check_image_position(image_position)
        self._parts_order = check_parts_order(parts_order)
        self._parts_direction = check_parts_direction(parts_direction)
        self._vertical_align = check_vertical_align(vertical_align)
        # How much the image or code was enlarged or shrunk to fit the label
        self._image_scale = 1.0
        # The code of an image label with a code as well: its scale, and its
        # size once it is placed
        self._with_code = with_code
        self._code_scale = 1.0
        self._code_size: tuple[int, int] | None = None
        # How wide the narrowest dot or bar of the code is, in dots as made
        self._code_dot = 0.0
        # The distance used, known once the label is generated
        self.image_text_gap = 0
        # Known once the label is generated as well: where the image or code
        # is next to the text, for labels with both
        self.image_side: str | None = None
        # Its parts in their order and direction, where it has two or more
        self.parts_order: list[str] = []
        self.parts_direction: str | None = None
        # And where its lines, code and image are on it, see _parts()
        self.parts: list[dict] = []
        # The colors asked for that its tape prints otherwise, as printed
        self.printed_as: dict[str, str] = {}
        self._line_boxes: dict[int, tuple] = {}
        self._blanks = blanks or {}
        self._blank_fields = blank_fields or {}
        self._date_format = date_format
        self._date_language = date_language
        self._mark_blanks = mark_blanks
        self._shown_code = code_text
        # The value of each blank, made once for the label
        self._blank_cache: dict[str, str] = {}
        # Printed mirror-inverted, to be read through clear tape stuck behind
        # glass
        self._mirror = mirror
        # Of the picture a smaller copy in image was made of, which it is
        # fitted as, so that the label comes out as it did with the picture
        self._image_size = tuple(image_size) if image_size else None
        # Where they are not fitted, how many dots of the label a dot of the
        # image and one of a 1D code are
        self._image_dots, self._barcode_dots = image_dots, barcode_dots
        self._barcode_scale = 1.0
        self._barcode_drawn = barcode_dots != 1 and not image_fit and barcode_type not in codes.NAMES
        self._fallback_fonts = tuple(fallback_fonts)
        # The pieces of lines measured, see _measured_piece()
        self._pieces: dict[tuple, tuple] = {}
        self._table = table
        # From where to where across the text has its room once laid out,
        # which the rule under a line spans
        self._text_room: tuple | None = None
        # The lines given that are rows of a table, once laid out
        self.table_rows: list[int] = []

    @property
    def label_content(self):
        return self._label_content

    @label_content.setter
    def label_content(self, value):
        self._label_content = value

    def want_text(self, img: Optional[Image.Image]) -> bool:
        """Whether text is drawn: without an image or code always, else the
        lines as drawn, with the marks of a preview for blanks left empty.
        has_lines() looks at them as written, for the layout, has_text() once
        they are filled in, without marks."""
        # If we are not drawing an image, we need to draw text or the label will
        # vanish
        return img is None or self._with_words(self.text)

    @property
    def auto_image_text_gap(self) -> int:
        """The distance between an image or code and the text when none is
        given: two fifths of the largest text as printed, also when it is
        shrunk to fit, for a 2D code at least two of its modules as printed,
        so that it stays readable."""
        sizes = [self._line_size(line) for line in self.text if self._has_words(line)]
        gap = round(0.4 * max(sizes)) if sizes else 0
        if self.barcode_type in codes.NAMES and (self._label_content == LabelContent.TEXT_QRCODE or self._with_code):
            scale = self._code_scale if self._with_code else self._image_scale
            gap = max(gap, round(2 * self._qr_size * scale))
        return gap

    @property
    def image(self) -> Optional[Image.Image]:
        """The image of the label as it was given, e.g. an uploaded photo."""
        return self._image

    @property
    def in_color(self) -> bool:
        """Whether red or color is chosen for a part of the label: its text,
        code or frame, or its image in red and black or in color."""
        black = (0, 0, 0)
        return (self._fore_color != black or (self._border_color != black and self._border_thickness > 0)
                or any(parse_color(line.get('color') or 'black') != black for line in self.text)
                or self._label_content in (LabelContent.IMAGE_RED_BLACK, LabelContent.IMAGE_COLORED))

    @property
    def text(self):
        return self._text

    @text.setter
    def text(self, value):
        self._text = value

    @property
    def label_orientation(self):
        return self._label_orientation

    @label_orientation.setter
    def label_orientation(self, value):
        self._label_orientation = value

    @property
    def label_type(self):
        return self._label_type

    @label_type.setter
    def label_type(self, value):
        self._label_type = value

    def process_templates(self) -> None:
        """Process and replace templates in the text lines and the code. A
        line with line breaks, e.g. from the value of a blank, becomes as many
        lines with its settings."""
        self.text = []
        total_length = 0
        for index, line in enumerate(copy.deepcopy(self.input_text)):
            # Only the templates and wrapping set them, not the request, and
            # laying out the text, see _joined()
            for key in ('unmarked', 'todo_continued', 'direction', 'row', 'cells', 'box_above', 'box_below', 'box_before', 'box_after', 'rule_y'):
                line.pop(key, None)
            # Which line given it is, also once wrapped or broken into
            # several, see _place_lines()
            line['line_index'] = index
            text_val = line.get('text', '')
            if len(text_val) > WARNING_TEXT_LENGTH:
                logger.warning(
                    f"Text line is very long (> {WARNING_TEXT_LENGTH} characters), "
                    "this may lead to long processing times.")
            if self._table and isinstance(text_val, str):
                text_val = _marked_cells(text_val)
            text_val = self._expand_templates(text_val, line, marks=self._mark_blanks)

            # The limits apply to the text after expanding the templates
            total_length += len(text_val)
            if len(text_val) > MAX_TEXT_LENGTH or total_length > MAX_TOTAL_TEXT_LENGTH:
                raise TextTooLong("Text is too long")
            line['text'] = text_val
            self.text.extend(map(self._row_of, self._split_line(line)))
        # The code with the same counter and date as the text, so that e.g.
        # each copy has its own number in the code as well. Icons are drawn
        # with their font, a code keeps their name. Only labels that draw a
        # code: the label designer keeps the code when the layout changes to
        # text, its templates must neither refuse nor log anything then.
        if self._draws_code():
            code = {}
            self._shown_code = self._expand_templates(self._code_text, code, with_icons=False, marks=self._mark_blanks)
            self.code_text = code.get('unmarked', self._shown_code)
        else:
            self.code_text = self._shown_code = ''

    def _expand_templates(self, text_val: str, line: dict, with_icons: bool = True, marks: bool = False) -> str:
        """Return text_val with its templates replaced. A random text that
        shifts sets 'shift' in line. With marks, blanks without a value show
        their name and a question mark, line['unmarked'] is the text without
        them."""
        random_length = 0

        # Replace {{blank:<name>}} with the value of the blank, before the
        # other templates. The values are inserted as given: the other
        # templates are only replaced in the text around the blanks, so that
        # a value cannot insert e.g. an environment variable. split() puts
        # the names of the blanks at the odd positions.
        parts = BLANK_TEMPLATE.split(text_val)
        names = parts[1::2]
        # Checked while the values are put together, a short line with many
        # blanks could become a huge text
        values, length = [], 0
        for name in names:
            values.append(self._blank_value(name))
            length += len(values[-1])
            if length > MAX_TEXT_LENGTH:
                raise TextTooLong("Text is too long")
        pieces = parts[0::2]

        def substitute(pattern, replacement):
            pieces[:] = [re.sub(pattern, replacement, piece) for piece in pieces]

        # Replace {{counter[:<start>[:<step>]]}} with the counter of the copy:
        # it starts at <start> and adds <step> per copy, both 1 by default
        # (see counter_value); one that continues where the job says
        def counter_replacer(match):
            start = match.group(1) or '1'
            step = check_counter(start, match.group(2) or '1')
            if match.group(3):
                start = self._counters.get(counter_key(start, step), start)
            return counter_value(start, step, self._counter)
        substitute(COUNTER_TEMPLATE, counter_replacer)
        # Replace {{total}} with the number of labels the counter counts
        substitute(r"\{\{total\}\}", lambda match: str(self._total))

        # Replace {{asn[:<digits>]}} with the archive serial number of the copy
        if self._asn is not None:
            substitute(ASN_TEMPLATE, lambda match: asn_text(self._asn, self._counter, match.group(1)))

        # Replace {{datetime:<format>}} with current datetime formatted as
        # <format>, {{datetime+5d:<format>}} with the one 5 days later,
        # {{datetime+2h:<format>}} 2 hours later (see shift_date)
        def datetime_replacer(match):
            when = self._now()
            return format_date(shift_date(when, match.group(1)) if match.group(1) else when, match.group(2), self._date_language)
        substitute(DATETIME_TEMPLATE, datetime_replacer)

        # Replace {{uuid}} with a new UUID, the same one in the whole text
        if any("{{uuid}}" in piece for piece in pieces):
            ui = uuid.UUID(int=random.getrandbits(128))
            pieces[:] = [piece.replace("{{uuid}}", str(ui)) for piece in pieces]

        # Replace {{short-uuid}} with a shortened UUID
        if any("{{short-uuid}}" in piece for piece in pieces):
            ui = uuid.UUID(int=random.getrandbits(128))
            pieces[:] = [piece.replace("{{short-uuid}}", str(ui)[:8]) for piece in pieces]

        # Replace {{mdi:<name>}} with the Material Design Icon of the name,
        # e.g. {{mdi:lightbulb}}, {{fastener:<name>}} and
        # {{electronic:<name>}} with the symbol, e.g. {{fastener:head-torx}}.
        # Unknown names stay as they are, so that a typo shows on the label.
        if with_icons:
            substitute(r"\{\{(mdi|fastener|electronic):([a-z0-9-]+)\}\}",
                       lambda match: icons.icon(match.group(2), match.group(1)) or match.group(0))

        # Replace {{env:<var>}} with the value of the environment variable
        # var. Only explicitly allowed variables are inserted, others could
        # leak secrets into the preview.
        def env_replacer(match):
            var_name = match.group(1)
            if var_name not in self._template_env_vars:
                # Previews are rendered on every change, log only once
                if var_name not in _REFUSED_ENV_VARS and len(_REFUSED_ENV_VARS) < _MAX_REFUSED_ENV_VARS:
                    _REFUSED_ENV_VARS.add(var_name)
                    # repr() so that a name cannot add lines to the log
                    logger.warning(f"Environment variable {var_name!r} is not listed in LABEL_TEMPLATE_ENV_VARS, inserting nothing")
                return ""
            return os.getenv(var_name, "")
        substitute(r"\{\{env:([^}]+)\}\}", env_replacer)

        # Replace {{random[:<len>][:shift]}} with random string of optional
        # length <len> and shifting instruction. ":s" is accepted as
        # shorthand for ":shift"
        def random_replacer(match):
            nonlocal random_length
            length = int(match.group(1)) if match.group(1) else DEFAULT_RANDOM_LENGTH
            if length > MAX_RANDOM_LENGTH:
                raise ValueError(f"Random text length must not exceed {MAX_RANDOM_LENGTH}")
            # Many short templates must not add up to a huge line either
            random_length += length
            if random_length > MAX_TEXT_LENGTH:
                raise TextTooLong("Text is too long")
            if match.group(2):
                line['shift'] = True
            return ''.join(random.choices(PRINTABLE, k=length))
        substitute(r"\{\{random(?:\:(\d+))?(?:\:(s(hift)?))?\}\}", random_replacer)
        text = ''.join(piece + value for piece, value in zip(pieces, values + ['']))
        if not marks:
            return text
        # The same pieces, e.g. with the same random text: a code that takes
        # the text gets it as printed
        line['unmarked'] = text
        # A name with a line break makes no more lines than the values
        shown = [value if value != '' else re.sub(r'[\r\n]', ' ', name) + '?' for name, value in zip(names, values)]
        return ''.join(piece + value for piece, value in zip(pieces, shown + ['']))

    @staticmethod
    def _split_line(line: dict) -> list:
        """The lines a line shows, one for each of its line breaks, all with
        its settings. A line break failed the label, Pillow cannot place
        several lines by the top of the letters, and a carriage return was
        drawn as a box."""
        def lines(text):
            return text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
        texts = lines(line['text'])
        if 'unmarked' not in line:
            return [dict(line, text=text) for text in texts]
        # The marks of the blanks in a preview have no line breaks
        return [dict(line, text=text, unmarked=unmarked) for text, unmarked in zip(texts, lines(line['unmarked']))]

    def _now(self) -> datetime.datetime:
        """The time the label is made for: its timestamp, or else now."""
        return datetime.datetime.fromtimestamp(self._timestamp) if self._timestamp > 0 else datetime.datetime.now()

    def _row_of(self, line: dict) -> dict:
        """line, where it is written as a row of a table (see
        _marked_cells()), with the texts between its bars in "row" and its
        text as written."""
        if not self._table or CELL not in line['text']:
            return line
        row = dict(line, row=line['text'].split(CELL), text=line['text'].replace(CELL, '|'))
        if 'unmarked' in row:
            row['unmarked'] = row['unmarked'].replace(CELL, '|')
        return row

    def _shown_marks(self, lines: list) -> str:
        """What a preview shows in a code that would be empty when printed:
        the blanks still to fill in, of the code or else of the text."""
        return self._shown_code or "\n".join(line.get('text', '') for line in lines)

    @staticmethod
    def _printed_text(line: dict) -> str:
        """The text of a line as printed: a preview may show marks for its
        blanks."""
        return line.get('unmarked', line.get('text', ''))

    def dates_shown(self) -> list[str]:
        """The dates and times the label shows, made for its time: of
        {{datetime}} and of its date blanks, e.g. to tell whether it shows
        others on another day."""
        shown = []
        for text in [line.get('text', '') for line in self.input_text or [] if isinstance(line, dict)] + [self._code_text or '']:
            for match in DATETIME_TEMPLATE.finditer(str(text)):
                when = self._now()
                shown.append(format_date(shift_date(when, match.group(1)) if match.group(1) else when, match.group(2), self._date_language))
            shown += [self._fill_blank(name) for name in BLANK_TEMPLATE.findall(str(text))
                      if (self._blank_fields.get(name) or {}).get('type') == 'date']
        return shown

    def has_text(self) -> bool:
        """Whether the label has text. A line of blanks left empty has none."""
        return any(self._has_content(line.get('text', '')) for line in self.input_text or [])

    def _has_content(self, text) -> bool:
        """Whether text shows anything once its blanks are filled in, blanks
        left empty show nothing. Looked at piece by piece, the values of many
        blanks are not put together."""
        parts = BLANK_TEMPLATE.split(str(text))
        return any(piece.strip() for piece in parts[0::2]) or any(self._blank_value(name).strip() for name in parts[1::2])

    def turn_to_fit(self, width: int, height: int, orientation: LabelOrientation) -> None:
        """Take the size and orientation in which its image comes out
        largest. It has no lines of text then."""
        self._width, self._height = width, height
        self.label_orientation = orientation
        self.auto_orientation = True

    def _code_given(self) -> bool:
        """Whether the label has a code of its own, else the code takes the
        text. A given code stays the code, even if its templates fill in
        nothing. Blanks left empty are not given: a code made of them, also
        with spaces between them, takes the text, as one left empty does."""
        return self._has_content(self._code_text)

    def _blank_value(self, name: str) -> str:
        """The value of the blank name: as given, else its default saved with
        the label, else today's date for a date and nothing for others. A
        date like 2026-11-03, or one moved from today like +5d (see
        shift_date), is written in the format of the blank, e.g., %d.%m.%Y,
        else as it is."""
        if name not in self._blank_cache:
            self._blank_cache[name] = self._fill_blank(name)
        return self._blank_cache[name]

    def _given_or_default(self, name: str) -> tuple[dict, bool, str]:
        """The settings of the blank name, whether it is given and its value
        as given, also left empty on purpose, else its default."""
        field = self._blank_fields.get(name)
        field = field if isinstance(field, dict) else {}
        given = name in self._blanks
        value = str(self._blanks[name]) if given else '' if field.get('default') is None else str(field['default'])
        return field, given, value

    def _fill_blank(self, name: str) -> str:
        field, given, value = self._given_or_default(name)
        # One of a fixed list: the default, else the first one
        if field.get('type') == 'choice':
            choices = [str(choice) for choice in field.get('choices') or []]
            if value == '' and not given:
                return choices[0] if choices else ''
            check_blank_choice(name, field, value)
            return value
        # Without a type a blank is text, the label designer saves the type
        if field.get('type') != 'date':
            return value
        if value == '' and given:
            return ''
        date = self.blank_date(name)
        if date is None:
            return value
        date_format = str(field.get('format') or self._date_format)
        if len(date_format) > MAX_DATE_FORMAT_LENGTH:
            raise TextTooLong("The date format of a blank is too long")
        try:
            return format_date(date, date_format, self._date_language)
        except ValueError:
            return date.isoformat()

    def blank_date(self, name: str) -> datetime.date | None:
        """The date the date blank name shows: its value, else its default,
        else the date of the label, also moved from it, e.g. +5d. None for
        one left empty, not a date or no date blank."""
        field, given, value = self._given_or_default(name)
        if field.get('type') != 'date' or (value == '' and given):
            return None
        # Without a value the same date as the other templates
        if value == '':
            return self._now().date()
        if DATE_OFFSET.fullmatch(value.strip()):
            return shift_date(self._now().date(), value.strip())
        return iso_date(value)

    def blank_start(self, name: str) -> str:
        """The value the blank name is filled with, of a date blank its day
        as 2026-11-03 instead of in its format, else its value as given."""
        field, _, value = self._given_or_default(name)
        if field.get('type') == 'date':
            date = self.blank_date(name)
            return date.isoformat() if date is not None else value
        return self._fill_blank(name)

    # Turned by 180 degrees for printing, set by the queue
    turned = False

    def generate(self):
        """The image of the label, kept as generated where keep_generated is
        set, and upright as shown: of the first label of a print job, which
        the print routes return and the queue shows."""
        image = self._generate()
        if getattr(self, 'keep_generated', False):
            self.generated = image
            self.shown = image.rotate(180) if self.turned else image
        return image

    def _generate(self):
        img = self._generate_label()
        if self._flag_wrap:
            # Both halves from one render, so random texts and counters match
            along = self._label_orientation == LabelOrientation.ROTATED
            half = img.size
            img = flag_strip(img, self._flag_wrap, self._flag_dpi, along)
            # Its parts are on both labels
            self.parts += [dict(part, box=flag_box(part['box'], half, self._flag_wrap, along)) for part in self.parts]
        # The whole flag, as printing lengthens it: its wrap stays in its middle
        if self._min_length and self._label_type == LabelType.ENDLESS_LABEL:
            img = self._lengthened(img)
        return img.rotate(180) if self.turned else img

    def lengthen(self, dots: int):
        """Makes an endless label at least dots long along the tape, its
        content in the middle, e.g. as the cutter of a TD printer cuts it
        off, see printer.cut_shortest()."""
        self._min_length = dots

    def _lengthened(self, img: Image.Image) -> Image.Image:
        """img at least min_length long along the tape, it and its parts in
        the middle."""
        along = 0 if self._label_orientation == LabelOrientation.ROTATED else 1
        missing = self._min_length - img.size[along]
        if missing <= 0:
            return img
        size, offset = list(img.size), [0, 0]
        size[along], offset[along] = self._min_length, missing // 2
        lengthened = Image.new(img.mode, tuple(size), 'white')
        lengthened.paste(img, tuple(offset))
        dx, dy = offset
        self.parts = [dict(part, box=[part['box'][0] + dx, part['box'][1] + dy, part['box'][2] + dx, part['box'][3] + dy])
                      for part in self.parts]
        return lengthened

    def _generate_label(self, drawn: bool = True):
        """The label drawn. Not drawn, it is laid out and refused as drawing
        it refuses it, see check()."""
        # Process possible templates in the text and the code
        self.process_templates()
        # A preview shows a code of the blanks still to fill in, printed it
        # would be empty
        self._code_of_marks = False

        # Generate codes or load images if requested. An image label with a
        # code has both.
        if self._with_code and self._image is None:
            raise ValueError("The label has no image")
        code = None
        if self._draws_code():
            code = self._generate_2d() if self.barcode_type in codes.NAMES else self._generate_barcode()
        if self._label_content in (LabelContent.QRCODE_ONLY, LabelContent.TEXT_QRCODE):
            img, code = code, None
        elif self._label_content in IMAGE_CONTENTS:
            img = self._image
        else:
            img = None

        # Initialize dimensions
        width, height = self._width, self._height

        # The text in the picture: the image as large as alone on the label
        behind = self._in_picture() and img is not None and self.has_lines()
        # The parts of a side of the label that the image or code may take
        # when fitted, next to the text and a code on the other side of it
        parts = 1 if behind else 1 + self.has_lines() + (code is not None)
        # Without text the image and the code share that side and keep their
        # distance in it, automatic as at the size of the code fitted alone
        between = 0
        if code is not None and self._image_fit and not self.has_lines():
            self._code_scale = self._sized(code, width, height, parts, own_look=False)[1]
            between = self.auto_image_text_gap if self._image_text_gap is None else self._image_text_gap
        if img is not None:
            img, self._image_scale = self._sized_image(img, width, height, parts, between)
        # The code next to an image keeps its size where it is not fitted:
        # the crop, rotation and scale are those of the image
        if code is not None:
            code, self._code_scale = self._sized(code, width, height, parts, own_look=False, between=between)
        self._code_size = code.size if code is not None else None

        with_text = self.want_text(img)
        if with_text:
            self._text_scale = 1.0
            self._layouts = self._shared_layouts if self._shared_layouts is not None else {}
            # The text is part of the key: copies differ e.g. by a counter
            self._text_key = json.dumps(self.text, sort_keys=True, default=str)
        if behind:
            layout = self._lay_out_in_picture(img, with_text)
        else:
            layout = self._lay_out_beside(img, code, with_text, width, height)
        (width, height), bboxes, textsize, text_offset, image_offset, code_offset, no_room, crowded = layout
        self.table_rows = sorted({entry[2]['line_index'] for entry in bboxes if 'cells' in entry[2]})
        what = self._main_part()
        grows_wide, grows_high = self._grows()

        # Ensure height and width are at least 1 to avoid generating valishing
        # preview images for empty inputs. PIL cannot store images with 0
        # width/height dimensions
        width = max(int(width), 1)
        height = max(int(height), 1)

        # Content beyond the label is cut off, which is easy to miss in the
        # preview
        self.warnings = list(self._given_warnings)
        if self._code_of_marks:
            self.warnings.append('The code is empty until its blanks are filled in.')
        # What is placed next to the text, by name
        items = [(name, item, offset) for name, item, offset in ((what, img, image_offset), ('code', code, code_offset)) if item is not None]
        boxes = [(name, (x, y, x + item.width, y + item.height)) for name, item, (x, y) in items]
        if bboxes:
            x, y = text_offset
            text_box = (x + textsize[0], y + textsize[1], x + textsize[2], y + textsize[3])
            if no_room:
                self.warnings.append(no_room)
            elif text_box[0] < 0 or text_box[1] < 0 or text_box[2] > width or text_box[3] > height:
                self.warnings.append('The text does not fit on the label, part of it is cut off.')
            elif crowded:
                self.warnings.append(crowded)
        for name, box in boxes:
            if box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height:
                self.warnings.append(f'The {name} does not fit on the label, part of it is cut off.')
        if len(boxes) == 2 and self._overlaps(boxes[0][1], boxes[1][1]):
            self.warnings.append('The code does not fit next to the image, it overlaps it.')
        if self._image_fit and self.barcode_type in codes.WIDE and self._draws_code() and (grows_wide or grows_high):
            length = round((width if grows_wide else height) / self._dpi * 25.4)
            if length > LONG_CODE_LABEL:
                self.warnings.append(long_code_warning(length))
        # A code alone or with text is the image of the label, scaled as one
        scale = self._code_scale if self._with_code else self._image_scale
        bar = self.barcode_type not in codes.NAMES
        if self._draws_code() and not self._code_of_marks and codes.too_small(self._code_dot * scale, self._dpi, bar):
            if bar and self._with_code:
                self.warnings.append(SMALL_BARCODE_NEXT_TO_IMAGE)
            else:
                self.warnings.append(SMALL_CODE if self._image_fit else SMALL_SIZED_CODE)

        logger.debug(f"Image resolution: {width} x {height} px")
        check_image_size(width, height)
        # A cable flag is the label twice and the part around the cable
        if self._flag_wrap:
            check_image_size(*flag_size((width, height), self._flag_wrap, self._label_orientation == LabelOrientation.ROTATED))
        # Calculate border rectangle (inside the image, respecting thickness)
        rect = [self._border_distance[0],
                self._border_distance[1],
                width - self._border_distance[0] - 1,
                height - self._border_distance[1] - 1]
        # Validity checks on rect:
        # - x1 >= x0
        # - y1 >= y0
        if self._border_thickness > 0 and (rect[2] < rect[0] or rect[3] < rect[1]):
            raise ValueError("Invalid border rectangle")
        if not drawn:
            return None
        imgResult = Image.new('RGB', (width, height), 'white')

        if img is not None:
            imgResult.paste(img, image_offset)
        if code is not None:
            imgResult.paste(code, code_offset)

        self._line_boxes = {}
        if with_text:
            if self._picture_box:
                # Under all the text, so that no glow covers a line above it
                self._draw_text(imgResult, bboxes, text_offset, halos=True)
            self._draw_text(imgResult, bboxes, text_offset)

        # Draw border if thickness > 0
        if self._border_thickness > 0:
            draw = ImageDraw.Draw(imgResult)
            # Draw (rounded) rectangle
            draw.rounded_rectangle(rect, radius=self._border_roundness, outline=self._border_color, width=self._border_thickness)
        # Left and right swapped as the text reads, the preview shows it so
        if self._mirror:
            imgResult = ImageOps.mirror(imgResult)
        self.parts = self._parts([(name, self._printed_box(item, offset)) for name, item, offset in items], imgResult.size)
        return imgResult

    def _lay_out_in_picture(self, img, with_text: bool) -> tuple:
        """The text in the picture img, see _picture_layout(): the size of the
        label, the lines and the box of the text, where the text, the image
        and the code start, and what does not fit, the text at any size or
        as it is."""
        bboxes, textsize = self._text_in_picture(*img.size) if with_text else ([], (0, 0, 0, 0))
        inset = self.image_text_gap = self._inset(*img.size)
        room = img.width - 2 * inset, img.height - 2 * inset
        fits = self._fits_room(textsize, *room)
        no_room = bool(bboxes) and (self._shrink_text or self._fill_text) and self.has_text() and not fits
        size, image_offset, text_offset = self._picture_layout(img.size, textsize)
        self.parts_order, self.parts_direction, self.image_side = [], None, 'behind'
        # Outlines and glows stand out in the picture only, within it
        self._picture_box = (*image_offset, image_offset[0] + img.width, image_offset[1] + img.height)
        self._text_room = image_offset[0] + inset, image_offset[0] + img.width - inset
        return (size, bboxes, textsize, text_offset, image_offset, (0, 0),
                'The text does not fit in the picture at any size.' if no_room else None,
                'The text does not fit in the picture.' if bboxes and not fits else None)

    def _lay_out_beside(self, img, code, with_text: bool, width, height) -> tuple:
        """The image or code and the text one after the other on a label of
        width and height, see _arrangement(): the size of the label, the
        lines and the box of the text, where the text, the image and the code
        start, and what does not fit, see _lay_out_in_picture()."""
        margin_left, margin_right, margin_top, margin_bottom = self._label_margin
        img_width, img_height = img.size if img is not None else (0, 0)
        self._picture_box = None
        if with_text:
            self._wrap_width = self._wrap_room(width, height, img_width, img_height, self._gap(img_width, img_height))
            bboxes, textsize = self._measure()
            if self._shrink_text or self._fill_text:
                bboxes, textsize = self._shrink_text_next_to_image(bboxes, textsize, width, height, img_width, img_height)
        else:
            bboxes = []
            textsize = (0, 0, 0, 0)

        # Distance between image or code and text, only where the label has
        # both, and between an image and a code without text
        gap = self._gap(img_width, img_height) if bboxes or code is not None else 0
        self.image_text_gap = gap
        text_room = self._text_space(width, height, img_width, img_height, gap)
        # Text made as small as it gets that still does not fit has no room,
        # e.g. below a code that takes the whole height of a die-cut label
        no_room = (bool(bboxes) and (self._shrink_text or self._fill_text) and self.has_text()
                   and not self._fits_room(textsize, *text_room))

        # The parts one after the other in their order (see _arrangement()):
        # those before the text from the start margin on, those after it
        # from the end margin back, the text in the middle of the room left.
        # An endless label grows along the tape to hold them. Without text
        # the room left is after the first part.
        paired = img is not None and (self.has_lines() or code is not None)
        what = self._main_part()
        order, direction = self._arrangement(paired)
        items = {what: img, 'code': code} if code is not None else {what: img}
        laid_out = self.has_lines() or img is None
        placed = [name for name in order if (laid_out if name == 'text' else items.get(name) is not None)]
        self.parts_order, self.parts_direction = (list(placed), direction) if paired else ([], None)
        self.image_side = self._side_of(placed, what, direction) if paired else None
        if not laid_out:
            placed.insert(1, 'text')
        beside = direction == 'row'
        grows_wide, grows_high = self._grows()
        text_height = textsize[3] - textsize[1]
        # Where a letter reaches left of where the lines start, e.g. a "j",
        # the text takes room for it: a label that grows in width makes it
        text_width = self._text_width(textsize)
        bearing = -min(textsize[0], 0)
        sizes = {name: item.size for name, item in items.items() if item is not None}
        sizes['text'] = (text_width, text_height)
        axis = 0 if beside else 1
        # The text keeps a distance only where it draws lines
        shown = [name for name in placed if name != 'text' or bboxes]
        extent = sum(sizes[name][axis] for name in shown) + gap * max(len(shown) - 1, 0)
        before, after = placed[:placed.index('text')], placed[placed.index('text') + 1:]
        lead = sum(sizes[name][axis] + gap for name in before)
        if grows_high:
            height = (max(sizes[name][1] for name in placed) if beside else extent) + margin_top + margin_bottom
        if grows_wide:
            width = (extent if beside else max(sizes[name][0] for name in placed)) + margin_left + margin_right

        offsets = {}
        if beside:
            # From its top, e.g., of an icon reaching above the first line.
            # All share their middle, at the top or bottom the highest of
            # them is at the margin.
            block = max(sizes[name][1] for name in placed)
            shift = self._vertical_start(height, block) - self._middle(height, block, margin_top, margin_bottom)

            def across(name):
                return self._middle(height, sizes[name][1], margin_top, margin_bottom) + shift
            at = margin_left
            for name in before:
                offsets[name] = at, across(name)
                at += sizes[name][0] + gap
            end = width - margin_right
            for name in reversed(after):
                end -= sizes[name][0]
                offsets[name] = end, across(name)
                end -= gap
            # In the middle of the room left, at its start if the text is wider
            room = end - margin_left - lead
            horizontal_offset_text = margin_left + lead + max((room - text_width)//2, 0) + bearing
            self._text_room = margin_left + lead, end
            vertical_offset_text = self._middle(height, textsize[3] - textsize[1], margin_top, margin_bottom) - textsize[1] + shift
        else:
            start = margin_top if grows_high else self._vertical_start(height, extent)

            def across(name):
                return self._middle(width, sizes[name][0], margin_left, margin_right)
            # Across, in the middle between the margins
            horizontal_offset_text = max(self._middle(width, text_width, margin_left, margin_right), 0) + bearing
            self._text_room = margin_left, width - margin_right
            vertical_offset_text = start + lead - textsize[1]
            # In the middle the parts before the text are at the top margin,
            # those after it at the bottom one; at the top or bottom all of
            # them are at their distance
            at = margin_top if self._placed() == 'center' else start
            for name in before:
                offsets[name] = across(name), at
                at += sizes[name][1] + gap
            if self._placed() == 'center':
                end = height - margin_bottom
                for name in reversed(after):
                    end -= sizes[name][1]
                    offsets[name] = across(name), end
                    end -= gap
            else:
                below = start + lead + text_height + (gap if bboxes else 0)
                for name in after:
                    offsets[name] = across(name), below
                    below += sizes[name][1] + gap

        text_offset = horizontal_offset_text, vertical_offset_text
        image_offset, code_offset = offsets.get(what, (0, 0)), offsets.get('code', (0, 0))
        crowded = None
        if bboxes:
            x, y = text_offset
            text_box = (x + textsize[0], y + textsize[1], x + textsize[2], y + textsize[3])
            beside_text = ((what, img, image_offset), ('code', code, code_offset))
            overlapped = next((name for name, item, (ix, iy) in beside_text
                               if item is not None and self._overlaps(text_box, (ix, iy, ix + item.width, iy + item.height))), None)
            crowded = f'The text does not fit next to the {overlapped}, it overlaps it.' if overlapped else None
        return ((width, height), bboxes, textsize, text_offset, image_offset, code_offset,
                'The text does not fit on the label at any size.' if no_room else None, crowded)

    def _parts(self, boxes: list, size: tuple) -> list[dict]:
        """Where the lines and the image or code (boxes, by name) are on the
        label of size, for the label designer to pick one with a click on
        the preview: boxes [x0, y0, x1, y1] in its dots, within it."""
        width, height = size
        parts = [({'part': 'line', 'index': index}, box) for index, box in self._line_boxes.items()]
        placed = []
        for part, (x0, y0, x1, y1) in parts + [({'part': name}, box) for name, box in boxes]:
            x0, x1 = (min(max(x, 0), width) for x in (math.floor(x0), math.ceil(x1)))
            y0, y1 = (min(max(y, 0), height) for y in (math.floor(y0), math.ceil(y1)))
            if self._mirror:
                x0, x1 = width - x1, width - x0
            placed.append(dict(part, box=[x0, y0, x1, y1]))
        return placed

    @staticmethod
    def _printed_box(item: Image.Image, xy: tuple) -> tuple:
        """Where item placed at xy prints, without the white around it, e.g.
        the room kept beside the bars of a code; all of it where it is white."""
        ink = item.convert('L').point(lambda v: 255 if v < 255 else 0).getbbox() or (0, 0, item.width, item.height)
        return xy[0] + ink[0], xy[1] + ink[1], xy[0] + ink[2], xy[1] + ink[3]

    def _sized(self, img: Image.Image, width: int, height: int, parts: int, own_look: bool = True, between: int = 0) -> tuple[Image.Image, float]:
        """img as it is placed on the label and how much it was enlarged or
        shrunk: with own_look cropped, rotated and scaled as set, fitted to
        the label where image_fit is set. Next to text, along a side of the
        label that does not grow with the text, it takes one of parts of it,
        of what is left once between dots are kept between the parts."""
        margin_left, margin_right, margin_top, margin_bottom = self._label_margin
        if own_look and self._image_crop:
            img = self._crop_image_to_content(img)

        # First rotate the image if requested
        if own_look and self._image_rotation != 0 and self._image_rotation != 360:
            # expand=True enlarges the canvas to fit the rotated image
            angle = math.radians(self._image_rotation)
            cos, sin = abs(math.cos(angle)), abs(math.sin(angle))
            check_image_size(img.width * cos + img.height * sin, img.width * sin + img.height * cos)
            img = img.rotate(-self._image_rotation, expand=True, fillcolor="white")

        # Rotation with expand=True adds white corners, except by quarter turns
        if own_look and self._image_crop and self._image_rotation % 90:
            img = self._crop_image_to_content(img)
        # Transparent once it is cropped to its content, white from here
        img = on_white(img)

        # Resize image to fit if image_fit is True
        if self._image_fit:
            # Calculate the maximum allowed dimensions
            max_width = max(width - margin_left - margin_right, 1)
            max_height = max(height - margin_top - margin_bottom, 1)
            grows_wide, grows_high = self._grows()
            # Next to text, along a side of the label that does not grow
            # with the text, the image takes its part of it, the text the
            # rest: half of it, a third with a code as well
            if parts > 1:
                if self._arrangement()[1] == 'row':
                    if not grows_wide:
                        max_width = max((max_width - between) // parts, 1)
                elif not grows_high:
                    max_height = max((max_height - between) // parts, 1)

            # Get image dimensions
            img_width, img_height = self._image_size if own_look and self._image_size else img.size

            # Print the original image size
            logger.debug(f"Maximal allowed dimensions: {max_width}x{max_height} mm")
            logger.debug(f"Original image size: {img_width}x{img_height} px")

            # Resize the image to fit within the maximum dimensions. A
            # label that grows with its content, endless tape, has only
            # the size across the tape to fit into.
            if grows_high:
                scale = max_width / img_width
            elif grows_wide:
                scale = max_height / img_height
            else:
                scale = min(max_width / img_width, max_height / img_height)
            logger.debug(f"Scaling image by factor: {scale}")
        else:
            # Use image_scaling_factor if provided
            scale = self._image_scaling_factor / 100.0 if own_look else 1.0
            if own_look and self._label_content in IMAGE_CONTENTS:
                scale *= self._image_dots
            elif self._barcode_drawn:
                scale = self._barcode_scale
            logger.debug(f"Manual image scaling factor: {scale}")
        width_of, height_of = self._image_size if self._image_fit and own_look and self._image_size else img.size
        new_size = (max(1, int(width_of * scale)), max(1, int(height_of * scale)))
        logger.debug(f"Resized image size: {new_size} px")
        check_image_size(*new_size)
        return img.resize(new_size, Image.Resampling.LANCZOS), scale

    def _sized_image(self, img: Image.Image, width: int, height: int, parts: int, between: int = 0) -> tuple[Image.Image, float]:
        """_sized() of the image, or of a code in its place, with the
        image_saturation of an image, made once for the copies of a print
        job: the layouts they share keep the last image sized, a job of many
        pages one of them."""
        def made():
            sized, scale = self._sized(img, width, height, parts, between=between)
            if self._image_saturation != 1 and self._label_content in IMAGE_CONTENTS:
                sized = saturate(sized.convert('RGB'), self._image_saturation)
            return sized, scale
        if self._shared_layouts is None:
            return made()
        key = (id(img), width, height, parts, between, self._label_margin, self._image_crop, self._image_rotation,
               self._image_fit, self._image_scaling_factor, self._image_dots, self._grows(), self._arrangement()[1], self._image_saturation)
        kept = self._shared_layouts.get('image')
        if kept is None or kept[0] != key:
            # img is kept along, so that no other image gets its id
            kept = self._shared_layouts['image'] = (key, img, made())
        return kept[2]

    @staticmethod
    def _crop_image_to_content(img: Image.Image) -> Image.Image:
        """Trim uniform border/background from an image.

        The background color is inferred from the top-left pixel to support
        white as well as non-white backgrounds.
        """
        if img.width <= 1 or img.height <= 1:
            return img

        if 'A' in img.getbands():
            alpha_bbox = img.getchannel('A').getbbox()
            if alpha_bbox is not None:
                return img.crop(alpha_bbox)

        background_color = img.getpixel((0, 0))
        background = Image.new(img.mode, img.size, background_color)
        diff = ImageChops.difference(img, background)
        bbox = diff.getbbox()
        if bbox is None:
            return img
        return img.crop(bbox)

    def check(self) -> None:
        """Raise what drawing the label raises, e.g. for a value that is none
        of the choices of its blank, a wrong check digit or a label too
        large, without drawing it: it is laid out as drawn, its code made
        once, for the drawing as well."""
        self._generate_label(drawn=False)

    def _generate_barcode(self):
        # An unknown type is refused before the value is looked at
        barcode_class = codes.barcode_class(self.barcode_type)
        if self._code_given():
            value = self.code_text
        else:
            # Take value from the first line of text, as printed
            value = self._printed_text(self.text[0]) if self.text else ''
            if not value.strip() and self._mark_blanks:
                value = self._shown_marks(self.text[:1])
                self._code_of_marks = True
        if not value:
            raise ValueError("The barcode is empty")
        if len(value) > codes.MAX_BARCODE_LENGTH:
            raise ValueError(codes.BARCODE_TOO_LONG)
        # The marks of blanks are said to be no code below
        if not self._code_of_marks:
            codes.check_check_digit(self.barcode_type, value)
        try:
            image, bar = _barcode_image(barcode_class, self.barcode_type, value, self._fore_color), codes.narrowest_bar(self.barcode_type, value)
            self._code_dot = bar
            if self._barcode_drawn:
                dots = self._barcode_dots * (1 if self._label_content in IMAGE_CONTENTS else self._image_scaling_factor / 100.0)
                check_image_size(image.width * dots, image.height * dots)
                self._barcode_scale = dots
                # Drawn as large as it prints rather than enlarged, its bars stay
                # even; with bars narrower than a dot it is too small anyway
                if bar * dots >= 1:
                    image = _barcode_image(barcode_class, self.barcode_type, value, self._fore_color, dots)
                    self._barcode_scale, self._code_dot = 1.0, bar * dots
            return image
        except BarcodeError:
            # The marks of blanks are no digits, e.g. of an EAN
            if self._code_of_marks:
                raise ValueError("The code is empty until its blanks are filled in.") from None
            raise

    def _generate_2d(self):
        """A QR code or another 2D code, of the text of all lines where the
        code has none of its own."""
        if self._code_given():
            text = self.code_text
        else:
            # Combine texts from all lines for QR code, as printed
            text = "\n".join(self._printed_text(line) for line in self.text)
            if not text.strip() and self._mark_blanks:
                text = self._shown_marks(self.text)
                self._code_of_marks = True
        if not text.strip():
            raise ValueError(codes.empty_problem(self.barcode_type))
        # Black and red by name, a color as RGB gives another image mode
        names = {color: name for name, color in COLORS.items()}
        self._code_dot = self._qr_size
        return _code_image(self.barcode_type, text, codes.correction(self.barcode_type, self.qr_correction), self._qr_size, names.get(self._fore_color, self._fore_color))

    def _draw_text(self, img, bboxes, text_offset=(0, 0), halos=False):
        """
        Returns a list of bounding boxes for each line, so each line can use a different font.
        With halos, only the outlines and glows of the lines are drawn.
        """
        do_draw = img is not None
        if not do_draw:
            img = Image.new('L', (20, 20), 'white')
        draw = ImageDraw.Draw(img)
        y = 0
        # Drawn, where the lines measured start and end across
        left = min((entry[0][0] for entry in bboxes), default=0)
        right = max((entry[0][2] for entry in bboxes), default=0)

        # Empty lines at the end leave the text as high as without them: the
        # last line that shows something is measured like the final line
        # where only an empty final line follows, which takes no room and no
        # spacing before it. Empty lines before the final one stay blank
        # lines, a line before them is measured like any other.
        # The lines as laid out, also those that long lines wrapped into. Drawn,
        # each comes with its box.
        lines = [entry[2] for entry in bboxes] if do_draw else self._joined(draw, self._wrapped(draw, [self._as_drawn(line) for line in self.text]))
        last = len(lines) - 1
        last_shown = max((i for i, line in enumerate(lines) if self._shows_something(line)), default=last)
        spaced = last if lines and self._shows_something(lines[-1]) else last - 1
        # Drawn, each line with the box of what it draws, see _place_lines()
        placed = []
        # The boxes around lines, each drawn with the last part of its line
        boxes, frames = self._frames(bboxes, text_offset, left, right) if do_draw else ({}, {})

        # Iterate over lines of text
        for i, line in enumerate(lines):
            # Calculate spacing
            spacing = int(self._line_size(line)*((int(line['line_spacing']) - 100) / 100)) if 'line_spacing' in line else 0
            # Boxes and tables keep their distance to the lines around them
            if spacing < 0 and (self._ends_apart(line) or (i < last and self._starts_apart(lines[i + 1]))):
                spacing = 0

            align = line.get('align', 'center')
            # A list or dict cannot be looked up, it is no alignment either
            anchor = TEXT_ANCHORS.get(align) if isinstance(align, str) else None
            if anchor is None:
                raise ValueError(f"Unsupported alignment: {align}")

            if 'cells' in line:
                if not do_draw:
                    bbox, text_y = self._row_room(line, y)
                    bboxes.append((bbox, text_y, line))
                    y += bbox[3] - bbox[1] + (spacing if line['cells']['last'] and i < spaced else 0)
                else:
                    region = self._line_region(img, bboxes, i, text_offset, left, right)
                    shown = self._draw_row(img, draw, bboxes[i], text_offset, left, right, region, halos)
                    if shown:
                        placed.append(shown)
                continue

            # Get font
            direction = self._direction(line)
            # Right to left, the checkbox is right of the text
            rtl = direction == 'rtl'
            font = self._get_font(line['path'], self._line_size(line), measuring=not do_draw, raqm=direction is not None)
            letter_spacing = self._letter_spacing(line)

            color = parse_color(line.get('color') or 'black')
            # Rules and boxes keep it on white on black lines
            line_color = color

            # Draw checkbox if needed. The lines a to-do line wrapped into
            # start where its text starts, without a box.
            checkbox = line.get('checkbox', False)
            indented = checkbox or line.get('todo_continued', False)
            boxed = self._boxed(line)

            INVERT_LINE = 'inverted' in line and line['inverted']
            # From where to where it is drawn across, its boxes and its text
            extents = []
            if do_draw:
                # The rule under the line and the box around it
                bars = ([self._rule_bar(line, bboxes[i][0], text_offset, left, right)] if self._ruled(line) else []) + frames.get(i, [])
                # What the line draws is what changes around its room
                region = self._line_region(img, bboxes, i, text_offset, left, right, bars)
                before = None if halos else img.crop(region)
            if do_draw and INVERT_LINE and not halos:
                # Draw a filled rectangle
                min_bbox_x, max_bbox_x = self._span(align, bboxes[i][0], left, right, text_offset[0])
                max_bbox_x -= 1
                # As high as the line was measured, see below
                y_min = bboxes[i][0][1] + text_offset[1]
                y_max = self._bottom(line, bboxes[i][0]) + text_offset[1]
                # Boxed, its box is filled once, around all its parts
                if boxed:
                    min_bbox_x, y_min, max_bbox_x, y_max = boxes[i][0], boxes[i][1], boxes[i][2] - 1, boxes[i][3] - 1
                if not line.get('box_above'):
                    draw.rectangle((min_bbox_x, y_min, max_bbox_x, y_max), fill=color)
                extents.append((min_bbox_x, max_bbox_x + 1))
                # Overwrite font color with white on colored background
                color = (255, 255, 255)

            # Either calculate bbox or actually draw
            if not do_draw:
                # Get bbox of the text. A checkbox is drawn in front of the
                # text, its room counts to the line, so that the label is
                # large enough for it (labels along the tape are only as long
                # as their text).
                checkbox_space = self._checkbox_space(line) if indented else 0
                bbox = self._draw_line(draw, (0 if rtl else checkbox_space, y), line['text'], font, "lt", align=align, measuring=not do_draw,
                                       letter_spacing=letter_spacing, direction=direction)
                if indented:
                    bbox = (bbox[0], bbox[1], bbox[2] + checkbox_space, bbox[3]) if rtl else (0, bbox[1], bbox[2], bbox[3])

                # Ensure consistent line heights for each line except the last
                # one (where it is not needed)
                IS_LAST_LINE = i == last or (i == last_shown and last_shown >= last - 1)
                # Where the top of the letters is drawn
                text_y = y
                # Boxed, the box is as high as white on black is
                if INVERT_LINE or boxed:
                    # White on black: the box reaches from the ascender of
                    # the font to its descender, the same for all lines of a
                    # size, and holds what reaches further, e.g. an icon. It
                    # held only the letters of ASCII and was drawn higher
                    # than them, those reaching below the line like a "g"
                    # were white on white. The letters are drawn from their
                    # top, so they move down by the room above them.
                    ascent, descent = font.getmetrics()
                    baseline = self._baseline(draw, line['text'], font)
                    top = min(bbox[1] - y, baseline - ascent)
                    bottom = max(bbox[3] - y, baseline + descent)
                    text_y = y - top
                    bbox = (bbox[0], y, bbox[2], y + bottom - top)
                elif not IS_LAST_LINE or self._ruled(line):
                    # As wide as its text, as high as PRINTABLE in its font
                    top, bottom = _printable_extent(font)
                    bbox = (bbox[0], y + top, bbox[2], y + bottom)
                # The box is drawn from the top of the line, its lower edge
                # included, also where the text is lower or there is none
                if checkbox:
                    bbox = (bbox[0], bbox[1], bbox[2], max(bbox[3], text_y + 8 * self._line_size(line) // 10 + 1))
                underline = self._underline(draw, line, font, text_y)
                if underline:
                    bbox = (bbox[0], bbox[1], bbox[2], max(bbox[3], underline[1]))
                if boxed:
                    # The parts a line wrapped into share its box, which
                    # keeps a distance to the lines around it
                    room_x, room_y = self._box_room(line)
                    above, below = (0 if line.get(key) else room_y for key in ('box_above', 'box_below'))
                    before, after = line.get('box_before', 0), line.get('box_after', 0)
                    text_y += before + above
                    bbox = (bbox[0], bbox[1], bbox[2] + 2 * room_x, bbox[3] + before + above + below + after)
                if self._ruled(line):
                    # Below the last line, the rule ends the text
                    gap = self._rule_gap(line)
                    line = dict(line, rule_y=bbox[3] - bbox[1] + gap)
                    bbox = (bbox[0], bbox[1], bbox[2], bbox[3] + gap + self._stroke(line) + (0 if IS_LAST_LINE else gap))
                bboxes.append((bbox, text_y, line))
                y += bbox[3] - bbox[1] + (spacing if i < spaced else 0)
            else:
                bbox = bboxes[i][0]
                y = bboxes[i][1] + text_offset[1]
                # Left aligned text
                if align == "left":
                    # Where the lines start, letters reaching left of it,
                    # e.g. a "j", are in the room made for them
                    x = text_offset[0]
                # Center aligned text
                elif align == "center":
                    # In the middle with a letter reaching left, e.g. a "j",
                    # as its white on black box: the font puts the middle of
                    # its width there
                    x = (right - left) // 2 + left + text_offset[0] - bbox[0] // 2
                # Right aligned text
                elif align == "right":
                    x = right + text_offset[0]

                # Draw checkbox if needed, in the room left for it in front of
                # the text
                if indented:
                    if align == "left" and not rtl:
                        x += self._checkbox_space(line)
                    elif align == "center":
                        x += self._checkbox_space(line) / (-2 if rtl else 2)
                    elif align == "right" and rtl:
                        x -= self._checkbox_space(line)
                if boxed:
                    x += {'left': 1, 'center': 0, 'right': -1}[align] * self._box_room(line)[0]
                if halos:
                    if not INVERT_LINE and (line.get('outline') or line.get('glow')):
                        # The to-do box, the underline, the rule and the box
                        # stand out with the letters
                        bars = ([self._checkbox_at(draw, line, font, (x, y), anchor, align, letter_spacing, direction)] if checkbox else []) + bars
                        underline = self._underline(draw, line, font, y)

                        def letters(mask, dx, dy, stroke):
                            pen = ImageDraw.Draw(mask)
                            box = self._draw_line(pen, (x - dx, y - dy), line['text'], font, anchor, fill=255, align=align, spacing=spacing,
                                                  letter_spacing=letter_spacing, direction=direction, stroke=stroke)
                            self._bars_on(pen, bars + ([self._under_bar(box, underline, dx)] if underline else []), 255, dx, dy, stroke)
                        self._halo(img, line, color, region, letters)
                    continue
                if checkbox:
                    checkbox_box_dimensions = 8 * self._line_size(line) // 10
                    box_dimensions = self._checkbox_at(draw, line, font, (x, y), anchor, align, letter_spacing, direction)
                    draw.rounded_rectangle(box_dimensions, radius=5, outline=color, width=max(1, checkbox_box_dimensions//10), fill=(255,255,255))
                    extents.append((box_dimensions[0], box_dimensions[2] + 1))

                drawn = self._draw_line(draw, (x, y), line['text'], font, anchor, fill=color, align=align, spacing=spacing,
                                        letter_spacing=letter_spacing, direction=direction)
                extents.append((drawn[0], drawn[2]))
                underline = self._underline(draw, line, font, y)
                if underline:
                    self._bars_on(draw, [self._under_bar(drawn, underline)], color)
                self._bars_on(draw, bars, line_color)
                extents += [(bar[0], bar[2] + 1) for bar in bars]

                # Shift text around if requested
                if "shift" in line:
                    def get_shift_amount():
                        return 0.03 * random.randint(5, 10) * self._line_size(line)
                    for x_shift in [-get_shift_amount(), get_shift_amount()]:
                        for y_shift in [-get_shift_amount(), get_shift_amount()]:
                            new_random_text = ''.join(random.choices(PRINTABLE, k=len(line['text'])))
                            self._draw_line(draw, (x + x_shift, y + y_shift), new_random_text, font, anchor, fill=color, align=align,
                                            spacing=spacing, letter_spacing=letter_spacing)

                room = bboxes[i][0]
                shown = self._drawn_part(line, before, img, region, (min(start for start, _ in extents), room[1] + text_offset[1],
                                                                    max(end for _, end in extents), room[3] + text_offset[1]))
                # Its box also where it drew black on black, white on black
                if boxed:
                    shown = shown[0], tuple(f(a, b) for f, a, b in zip((min, min, max, max), shown[1], boxes[i])), True
                placed.append(shown)

        if do_draw:
            self._place_lines(placed)
        # Return total bbox
        # each in form (x0, y0, x1, y1)
        return bboxes

    def _place_lines(self, placed: list) -> None:
        """Keep where the lines drawn (placed, each with its box and whether
        it drew anything) are, by their index in the lines given: the lines a
        line wrapped or broke into share one box. A line that drew nothing
        keeps its room, as wide as the text, so that a click on it picks it."""
        shown = [box for line, box, inked in placed if inked]
        for line, box, inked in placed:
            if shown and not inked:
                box = (min(b[0] for b in shown), box[1], max(b[2] for b in shown), box[3])
            known = self._line_boxes.get(line['line_index'], box)
            self._line_boxes[line['line_index']] = (min(known[0], box[0]), min(known[1], box[1]), max(known[2], box[2]), max(known[3], box[3]))

    def _checkbox_at(self, draw, line, font, xy, anchor, align, letter_spacing, direction) -> tuple:
        """The box of the to-do box of line, before its text drawn at xy:
        left of it, right of right-to-left text."""
        size = 8 * self._line_size(line) // 10
        shift = 1.2 * size
        rtl = direction == 'rtl'
        bbox = self._draw_line(draw, (xy[0] + shift if rtl else xy[0] - shift, xy[1]), line['text'], font, anchor, align=align,
                               letter_spacing=letter_spacing, direction=direction)
        start = bbox[2] - size if rtl else bbox[0]
        return start, xy[1], start + size, xy[1] + size

    def _line_region(self, img, bboxes, i, text_offset, left, right, bars=()) -> tuple:
        """Where line i of the text placed at text_offset draws on img: its
        room and the width of the text, from left to right, a size around
        them for letters reaching out and shifted text, and its bars, e.g.
        the rule under it."""
        size = self._line_size(bboxes[i][2])
        room = bboxes[i][0]
        x0 = min([text_offset[0] + left - size] + [bar[0] for bar in bars])
        x1 = max([text_offset[0] + right + size] + [bar[2] + 1 for bar in bars])
        y0, y1 = room[1] + text_offset[1] - size, room[3] + text_offset[1] + size
        y0, y1 = min([y0] + [bar[1] for bar in bars]), max([y1] + [bar[3] + 1 for bar in bars])
        x0, y0 = min(max(0, math.floor(x0)), img.width), min(max(0, math.floor(y0)), img.height)
        return x0, y0, max(x0, min(img.width, math.ceil(x1))), max(y0, min(img.height, math.ceil(y1)))

    def _wrapped(self, draw, lines) -> list:
        """The lines as laid out: where long lines wrap, each line wider than
        the room for the text becomes several lines with its settings. The
        rows of a table do not wrap."""
        if self._wrap_width is None:
            return lines
        return [piece for line in lines for piece in ([line] if self._table_row(line) else self._wrap_line(draw, line))]

    def _table_row(self, line) -> bool:
        """Whether a line is a row of a table, one written with | between
        its cells, see _tabled()."""
        return self._table and 'row' in line

    def _joined(self, draw, lines) -> list:
        """The lines as laid out with what they share with the lines next to
        them: the rows of tables laid out, see _tabled(), one box around the
        parts a boxed line wrapped or broke into, the rule under the last.
        A box keeps a distance to the lines it follows and is followed by,
        a rule under it takes that room. A box, a table or a rule right after
        another keeps the distance of the first."""
        shown = [i for i, line in enumerate(lines) if self._shows_something(line)]
        lines = self._tabled(draw, lines, shown)
        joined = []
        for i, line in enumerate(lines):
            def same(j):
                return 0 <= j < len(lines) and lines[j].get('line_index') == line.get('line_index')
            more = {}
            last = not same(i + 1)
            if self._boxed(line):
                more = {'box_above': same(i - 1) and self._boxed(lines[i - 1]), 'box_below': same(i + 1) and self._boxed(lines[i + 1])}
                if not more['box_above'] and shown and shown[0] < i:
                    more['box_before'] = self._rule_gap(line)
                if not more['box_below'] and not (last and self._ruled(line)) and shown and shown[-1] > i:
                    more['box_after'] = self._rule_gap(line)
            if line.get('rule') and not last:
                more['rule'] = False
            line = dict(line, **more) if more else line
            if joined and self._gap_after(joined[-1]):
                if line.get('box_before'):
                    line = dict(line, box_before=0)
                elif 'cells' in line and line['cells']['above']:
                    line = dict(line, cells=dict(line['cells'], above=0))
            joined.append(line)
        return joined

    def _gap_after(self, line) -> bool:
        """Whether a line keeps a distance to the next one: a rule under it,
        the end of a box or of a table followed by more lines."""
        return self._ruled(line) or bool(line.get('box_after')) or ('cells' in line and line['cells']['below'] > 0)

    def _tabled(self, draw, lines, shown: list[int]) -> list:
        """The lines with the rows of their tables laid out: where the text
        has tables, lines with | between their cells one after the other
        are the rows of a table, see _table_rows(). shown are the lines that
        show something, by index."""
        if not self._table:
            return lines
        tabled, rows = [], []
        for i, line in enumerate(lines + [None]):
            if line is not None and self._table_row(line):
                rows.append(line)
                continue
            if rows:
                start = i - len(rows)
                tabled += self._table_rows(draw, rows, follows=bool(shown) and shown[0] < start, followed=bool(shown) and shown[-1] >= i)
                rows = []
            if line is not None:
                tabled.append(line)
        return tabled

    @staticmethod
    def _cells(row: list[str]) -> list[str]:
        """The cells of a row of a table, the texts between its bars (see
        _row_of()), without the spaces around them. A | at the start and at
        the end only opens and closes the row."""
        cells = [cell.strip() for cell in row]
        cells = cells[1:] if len(cells) > 1 and not cells[0] else cells
        return cells[:-1] if len(cells) > 1 and not cells[-1] else cells

    def _table_rows(self, draw, rows, follows: bool, followed: bool) -> list:
        """The rows of a table, each with its layout in "cells": its texts,
        where each is across the row and how wide it is, where the lines
        between and around the cells are, and how high the row is around
        its baseline. The columns are as wide as their widest cell, the
        lines as thick as the largest row asks for. Right to left, as the
        first row reads, the first cell is on the right. The table keeps a
        distance to the lines it follows and is followed by."""
        texts = [self._cells(row['row']) for row in rows]
        count = max(len(cells) for cells in texts)
        texts = [cells + [''] * (count - len(cells)) for cells in texts]
        stroke = max(self._stroke(row) for row in rows)
        room = max(round(self._line_size(row) * BOX_ROOM_X) for row in rows)
        widths = [0] * count
        heights = []
        for row, cells in zip(rows, texts):
            size = self._line_size(row)
            ascent, descent = self._get_font(row['path'], size, measuring=True).getmetrics()
            top, bottom = -ascent, descent
            for k, cell in enumerate(cells):
                if not cell:
                    continue
                direction = _line_direction(cell) if BIDI else None
                font = self._get_font(row['path'], size, measuring=True, raqm=direction is not None)
                box = self._draw_line(draw, (0, 0), cell, font, 'lt', measuring=True, letter_spacing=self._letter_spacing(row), direction=direction)
                widths[k] = max(widths[k], box[2] - min(box[0], 0))
                baseline = self._baseline(draw, cell, font)
                underline = self._underline(draw, dict(row, text=cell), font, 0)
                top = min(top, box[1] - baseline)
                bottom = max(bottom, box[3] - baseline, underline[1] - baseline if underline else bottom)
            heights.append((top, bottom))
        lines, areas, at = [], [], 0
        for width in widths:
            lines.append(at)
            areas.append((at + stroke + room, width))
            at += stroke + 2 * room + width
        lines.append(at)
        width = at + stroke
        if BIDI and _line_direction(str(rows[0]['text'])) == 'rtl':
            areas = [(width - start - wide, wide) for start, wide in areas]
            lines = [width - stroke - at for at in lines]
        place = rows[0].get('align', 'center')
        gap = max(self._rule_gap(row) for row in rows)
        last = len(rows) - 1
        return [dict(row, cells={'texts': cells, 'areas': areas, 'lines': lines, 'width': width, 'stroke': stroke,
                                 'room': max(1, round(self._line_size(row) * BOX_ROOM_Y)), 'top': top, 'bottom': bottom,
                                 'first': k == 0, 'last': k == last, 'place': place,
                                 'above': gap if k == 0 and follows else 0, 'below': gap if k == last and followed else 0})
                for k, (row, cells, (top, bottom)) in enumerate(zip(rows, texts, heights))]

    @staticmethod
    def _row_room(row: dict, y) -> tuple:
        """The room of a row of a table at y, and where its baseline is: the
        line above it, room, its text, room, and below the last row its line,
        with the distance of the table to the lines around it."""
        cells = row['cells']
        stroke, room = cells['stroke'], cells['room']
        height = cells['above'] + stroke + 2 * room + cells['bottom'] - cells['top'] + (stroke if cells['last'] else 0) + cells['below']
        return (0, y, cells['width'], y + height), y + cells['above'] + stroke + room - cells['top']

    def _draw_row(self, img, draw, entry, text_offset, left, right, region, halos) -> tuple | None:
        """Draws a row of a table, entry as measured, in region: its cells
        aligned as the row is, the lines around them in its color. The table
        is placed as its first row is. With halos only the outline and the
        glow of the row are drawn. The row with the box of what it drew, see
        _place_lines()."""
        box, baseline, line = entry
        cells = line['cells']
        x = self._span(cells['place'], box, left, right, text_offset[0])[0]
        top, bottom = box[1] + text_offset[1] + cells['above'], box[3] + text_offset[1] - cells['below']
        stroke, width = cells['stroke'], cells['width']
        bars = [(x + at, top, x + at + stroke - 1, bottom - 1) for at in cells['lines']]
        bars += [(x, top, x + width - 1, top + stroke - 1)] + ([(x, bottom - stroke, x + width - 1, bottom - 1)] if cells['last'] else [])
        color = parse_color(line.get('color') or 'black')
        align = line.get('align', 'center')
        anchor = TEXT_ANCHORS[align]
        texts = []
        for text, (start, wide) in zip(cells['texts'], cells['areas']):
            if text:
                direction = _line_direction(text) if BIDI else None
                font = self._get_font(line['path'], self._line_size(line), raqm=direction is not None)
                at = x + start + {'left': 0, 'center': wide / 2, 'right': wide}[align]
                texts.append((dict(line, text=text), font, (at, baseline + text_offset[1] - self._baseline(draw, text, font)), direction))

        def write(pen, dx, dy, fill, lines_fill, stroke=0):
            # The cells with their underlines, and the lines of the table
            for cell, font, (at, y), direction in texts:
                drawn = self._draw_line(pen, (at - dx, y - dy), cell['text'], font, anchor, fill=fill, letter_spacing=self._letter_spacing(line),
                                        direction=direction, stroke=stroke)
                underline = self._underline(pen, cell, font, y)
                if underline:
                    self._bars_on(pen, [self._under_bar(drawn, underline, dx)], fill, dx, dy, stroke)
            self._bars_on(pen, bars, lines_fill, dx, dy, stroke)

        if halos:
            if not line.get('inverted') and (line.get('outline') or line.get('glow')):
                self._halo(img, line, color, region, lambda mask, dx, dy, stroke: write(ImageDraw.Draw(mask), dx, dy, 255, 255, stroke))
            return None
        before = img.crop(region)
        if line.get('inverted'):
            draw.rectangle((x, top, x + width - 1, bottom - 1), fill=color)
        write(draw, 0, 0, (255, 255, 255) if line.get('inverted') else color, color)
        return self._drawn_part(line, before, img, region, (x, top, x + width, bottom))

    @staticmethod
    def _drawn_part(line, before, img, region, room) -> tuple:
        """line with the box of what it drew in region of img, before as it
        was, and whether it drew anything: else its room, see _place_lines().
        Faint edges of letters are left out, as they look on the preview."""
        ink = ImageChops.difference(before, img.crop(region)).point(lambda v: 255 if v > 127 else 0).getbbox()
        if ink:
            return line, (region[0] + ink[0], region[1] + ink[1], region[0] + ink[2], region[1] + ink[3]), True
        return line, room, False

    @staticmethod
    def _bars_on(pen, bars, fill, dx=0, dy=0, stroke=0) -> None:
        """Draws bars (x0, y0, x1, y1, both ends drawn) of a picture into
        what pen draws on, which starts at dx, dy, stroke bolder all around."""
        for x0, y0, x1, y1 in bars:
            pen.rectangle((x0 - dx - stroke, y0 - dy - stroke, x1 - dx + stroke, y1 - dy + stroke), fill=fill)

    @staticmethod
    def _under_bar(drawn, underline, dx=0) -> tuple:
        """The bar of the underline (see _underline()) of text drawn at drawn,
        which starts at dx."""
        return drawn[0] + dx, underline[0], drawn[2] - 1 + dx, underline[1] - 1

    @staticmethod
    def _span(align, box, left, right, x) -> tuple:
        """From where to where across a line of box is drawn at x, aligned
        as align with the other lines of the text, which reach from left to
        right: its white on black, its box or a row of a table."""
        wide = box[2] - box[0]
        if align == 'left':
            return x + left, x + box[2] + 1
        if align == 'center':
            middle = x + (left + right) // 2
            return middle - wide // 2, middle + wide // 2 + 1
        return x + right - wide, x + right + 1

    def _frames(self, bboxes, text_offset, left, right) -> tuple[dict, dict]:
        """The boxes around the boxed lines of the text placed at
        text_offset, around all the parts a line wrapped into: the box of
        each part, and the bars of each box by the index of its last part."""
        boxes, frames, parts = {}, {}, []
        for i, (box, _, line) in enumerate(bboxes):
            if not self._boxed(line):
                continue
            x0, x1 = self._span(line.get('align', 'center'), box, left, right, text_offset[0])
            frame = (x0, box[1] + text_offset[1] + line.get('box_before', 0), x1, self._bottom(line, box) + text_offset[1])
            parts = parts + [(i, frame)] if parts and line.get('box_above') else [(i, frame)]
            if line.get('box_below'):
                continue
            x0, y0, x1, y1 = min(f[0] for _, f in parts), parts[0][1][1], max(f[2] for _, f in parts), frame[3]
            boxes.update((k, (x0, y0, x1, y1)) for k, _ in parts)
            stroke = self._stroke(line)
            frames[i] = [(x0, y0, x1 - 1, y0 + stroke - 1), (x0, y1 - stroke, x1 - 1, y1 - 1),
                         (x0, y0, x0 + stroke - 1, y1 - 1), (x1 - stroke, y0, x1 - 1, y1 - 1)]
        return boxes, frames

    def _rule_bar(self, line, box, text_offset, left, right) -> tuple:
        """The bar of the rule under a line of box: across the room for the
        text, also where the text is wider."""
        x0, x1 = text_offset[0] + left, text_offset[0] + right
        if self._text_room:
            x0, x1 = min(x0, self._text_room[0]), max(x1, self._text_room[1])
        y = box[1] + text_offset[1] + line['rule_y']
        return x0, y, x1 - 1, y + self._stroke(line) - 1

    def _rule_gap(self, line) -> int:
        """The room between a line and the rule under it, and below the rule."""
        return max(1, round(self._line_size(line) * RULE_GAP))

    def _bottom(self, line, box) -> int:
        """Where a line of box ends: above the rule under it and the
        distance of its box to the next line."""
        if 'rule_y' in line:
            return box[1] + line['rule_y'] - self._rule_gap(line)
        return box[3] - line.get('box_after', 0)

    def _stroke(self, line) -> int:
        """How thick the rule under a line, its box and the lines of its
        table are: as its underline."""
        return max(1, round(self._line_size(line) / 16))

    def _box_room(self, line) -> tuple[int, int]:
        """The room between the box around a line and its text, across and
        up and down, the line of the box included."""
        size, stroke = self._line_size(line), self._stroke(line)
        return stroke + round(size * BOX_ROOM_X), stroke + round(size * BOX_ROOM_Y)

    def _boxed(self, line) -> bool:
        """Whether a line has a box around it: one that draws something of
        its own (see _draws()), no row of a table."""
        return bool(line.get('box')) and 'cells' not in line and self._draws(line)

    def _starts_apart(self, line) -> bool:
        """Whether a line starts a box or a table, which keep a distance to
        the line before them."""
        return line['cells']['first'] if 'cells' in line else self._boxed(line) and not line.get('box_above')

    def _ends_apart(self, line) -> bool:
        """Whether a line ends a box or a table, which keep a distance to
        the line after them."""
        return line['cells']['last'] if 'cells' in line else self._boxed(line) and not line.get('box_below')

    @staticmethod
    def _ruled(line) -> bool:
        """Whether a line has a rule under it, no row of a table."""
        return bool(line.get('rule')) and 'cells' not in line

    def _wrap_line(self, draw, line) -> list:
        """line split at spaces into lines that fit the width the lines may take.
        A longer word is broken where the text keeps its size; shrunk or
        filled, the text is made smaller until it fits."""
        text = str(line.get('text', ''))
        direction = self._direction(line)
        font = self._get_font(line['path'], self._line_size(line), measuring=True, raqm=direction is not None)
        # A to-do box takes room in front of the text, a box around it
        # takes room on both sides
        room = self._wrap_width - (self._checkbox_space(line) if line.get('checkbox') else 0) - (2 * self._box_room(line)[0] if self._boxed(line) else 0)

        def fits(piece):
            box = self._draw_line(draw, (0, 0), piece, font, "lt", measuring=True, letter_spacing=self._letter_spacing(line), direction=direction)
            return box[2] - min(box[0], 0) <= room

        if room < 1 or fits(text):
            return [line]
        # Each word with the spaces in front of it, the spaces at the end
        # stay with the last line
        words = re.findall(r'\s*\S+', text)
        tail = text[len(''.join(words)):]
        pieces, current = [], ''
        for word in words:
            if not current.strip() or fits(current + word):
                current += word
            else:
                pieces.append(current)
                current = word.lstrip()
        pieces.append(current + tail)
        if not (self._shrink_text or self._fill_text):
            pieces = [part for piece in pieces for part in self._broken(piece, fits)]
        # The printed text belongs to the line as written, for a code that
        # takes it
        first = {key: value for key, value in line.items() if key != 'unmarked'}
        # Each part keeps the direction of the line as written
        if direction:
            first['direction'] = direction
        rest = dict(first, checkbox=False, todo_continued=bool(line.get('checkbox')))
        return [dict(first if i == 0 else rest, text=piece) for i, piece in enumerate(pieces)]

    @staticmethod
    def _broken(piece: str, fits) -> list:
        """piece in parts that fit, each the longest start of what is left, at
        least one character. Characters drawn as one, e.g. an emoji and its
        skin tone, stay together, see _clusters()."""
        parts = []
        clusters = _clusters(piece)
        while len(clusters) > 1 and not fits(''.join(clusters)):
            low, high = 1, len(clusters) - 1
            while low < high:
                middle = (low + high + 1) // 2
                if fits(''.join(clusters[:middle])):
                    low = middle
                else:
                    high = middle - 1
            parts.append(''.join(clusters[:low]))
            clusters = clusters[low:]
        return parts + [''.join(clusters)]

    def _draw_line(self, draw, xy, text, font, anchor, fill=None, measuring=False, letter_spacing=0.0, direction=None, stroke=0, **kwargs):
        """The bounding box of a line of text at xy, also drawn in fill if
        given. Icons ({{mdi:<name>}}) and symbols are drawn with their fonts,
        characters the font has no glyph for, e.g. emoji, with the first
        fallback font that has them, all on the same baseline. With
        letter_spacing, in dots, each character is drawn on its own with that
        much room between them; letters kerned in a word lose that. A line
        laid out with Raqm has its direction, see _direction(). stroke draws
        the letters that many dots bolder, for an outline."""
        runs = self._runs(text, font)
        if len(runs) == 1 and runs[0][1] is None:
            text = runs[0][0]
        spaced = letter_spacing and len(text) > 1
        if not spaced and len(runs) == 1 and runs[0][1] is None:
            direction = direction if _raqm(font) else None
            if fill is not None:
                draw.text(xy, text, fill, font=font, anchor=anchor, direction=direction, stroke_width=stroke, **kwargs)
            return draw.textbbox(xy, text, font=font, anchor=anchor, align=kwargs.get('align', 'left'), direction=direction)
        pieces = tuple((piece, path) for run, path in runs for piece in _spaced(run)) if spaced else runs
        # From left to right as drawn, each piece in its own direction
        pieces = bidi.visual(pieces, direction) if direction else [(piece, path, None) for piece, path in pieces]
        runs = []
        for piece, path, way in pieces:
            run_font = self._run_font(path, font, measuring) if path else font
            runs.append((piece, run_font, way if _raqm(run_font) else None))
        measured = [self._measured_piece(run, run_font, way) for run, run_font, way in runs]
        width = sum(length for length, _ in measured) + letter_spacing * (len(runs) - 1)
        # Anchors are "lt", "mt" or "rt": left, middle or right, top of the text font
        x = xy[0] - {'l': 0, 'm': width / 2, 'r': width}[anchor[0]]
        # The runs share the baseline below the top of the letters, with
        # icons or characters of other fonts of an "H"
        baseline = xy[1] + self._baseline(draw, text, font)
        boxes = []
        for (run, run_font, way), (length, box) in zip(runs, measured):
            if fill is not None:
                draw.text((x, baseline), run, fill, font=run_font, anchor='ls', direction=way, stroke_width=stroke)
            boxes.append((box[0] + x, box[1] + baseline, box[2] + x, box[3] + baseline))
            x += length + letter_spacing
        return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))

    def _halo(self, img, line, color, region, letters) -> None:
        """The outline and the glow of a line around its letters in region,
        within the picture, so that it stands out on it: white around dark
        text, black around light text. letters(mask, x, y, stroke) draws them
        into a mask that starts at x, y."""
        size = self._line_size(line)
        outline = max(1, round(OUTLINE_WIDTH * size)) if line.get('outline') else 0
        glow = max(2, round(GLOW_RADIUS * size)) if line.get('glow') else 0
        picture = self._picture_box
        x0, y0 = max(region[0], picture[0]), max(region[1], picture[1])
        width, height = min(region[2], picture[2]) - x0, min(region[3], picture[3]) - y0
        if width < 1 or height < 1:
            return
        mask = Image.new('L', (width, height), 0)
        letters(mask, x0, y0, outline)
        if glow:
            # Strong close to the letters, fading out
            soft = Image.new('L', mask.size, 0)
            letters(soft, x0, y0, outline + glow // 2)
            mask = ImageChops.lighter(mask, soft.filter(ImageFilter.GaussianBlur(glow)).point(lambda v: min(255, 2 * v)))
        # Rounded to the three digits of the weights
        light = round(sum(w * c for w, c in zip(LUMA, color)), 3) >= 128
        img.paste((0, 0, 0) if light else (255, 255, 255), (x0, y0, x0 + width, y0 + height), mask)

    def _measured_piece(self, piece: str, font, direction=None) -> tuple:
        """The advance of piece in font and its box drawn on the baseline at
        0, kept for the label: a line with letter spacing is measured by its
        characters, many times while it is wrapped and fitted."""
        key = (piece, font, direction)
        if key not in self._pieces:
            self._pieces[key] = font.getlength(piece, direction=direction), font.getbbox(piece, anchor='ls', direction=direction)
        return self._pieces[key]

    def _baseline(self, draw, text, font) -> int:
        """How far below xy _draw_line puts the baseline of text: Pillow's
        top anchor is the top of the letters, with icons or characters of
        other fonts that of an "H"."""
        runs = self._runs(text, font)
        text = runs[0][0] if len(runs) == 1 and runs[0][1] is None else 'H'
        return -draw.textbbox((0, 0), text, font=font, anchor='ls')[1]

    def _runs(self, text, font) -> tuple:
        """text in runs of the characters each font draws, with the path of
        their font, None for font, see _font_runs()."""
        path = getattr(font, 'path', None)
        if not isinstance(path, str):
            return ((text, None),)
        raqm = _raqm(font)
        runs = tuple((run, None if font_path == path else font_path) for run, font_path in _font_runs(text, path, self._fallback_fonts, raqm))
        if raqm and PARAGRAPH_SEPARATORS.search(text):
            # Raqm refuses to lay them out, the font draws them without it, see _run_font()
            runs = tuple((piece, path if font_path is None and PARAGRAPH_SEPARATORS.match(piece) else font_path)
                         for run, font_path in runs for piece in re.split(f'({PARAGRAPH_SEPARATORS.pattern}+)', run) if piece)
        return runs

    def _run_font(self, path, font, measuring) -> ImageFont.FreeTypeFont:
        """The font of a run of a line in font: the icon and symbol fonts
        like the fonts of lines, also laid out as font is, fallback fonts
        with the weight of font."""
        if path == font.path:
            return self._get_font(path, font.size, measuring=measuring)
        if path not in self._fallback_fonts:
            return self._get_font(path, font.size, measuring=measuring, raqm=_raqm(font))
        return self._get_font(path, font.size, measuring=measuring, weight=_weight(font.path) if path == EMOJI_FONT_PATH else 400)

    def _underline(self, draw, line, font, y) -> tuple | None:
        """From where to where an underlined line's bar is drawn below its
        text at y, None where it has none or no words. It scales with the
        size of the line like the underline of a font does."""
        if not line.get('underline') or not self._has_words(line):
            return None
        # Characters that take no room, e.g. a zero-width space, leave no
        # width for a bar
        box = self._draw_line(draw, (0, 0), line['text'], font, 'lt', measuring=True, direction=self._direction(line))
        if box[2] <= box[0]:
            return None
        size = self._line_size(line)
        top = y + self._baseline(draw, line['text'], font) + max(1, round(size * .1))
        return top, top + self._stroke(line)

    def _line_size(self, line) -> int:
        """Font size of a line, made smaller when the text is shrunk to fit."""
        return max(1, int(int(line['size']) * self._text_scale))

    def _direction(self, line) -> str | None:
        """'rtl' or 'ltr', the direction of a line laid out with Raqm: with
        right-to-left text, e.g. Arabic, as its first letter sets it, also
        for the parts it wrapped into, or of a SHAPED script. None for the
        other lines, which are drawn without Raqm."""
        if not BIDI:
            return None
        return line.get('direction') or _line_direction(str(line.get('text', '')))

    def _letter_spacing(self, line) -> float:
        """The room added between the characters of a line in dots, in
        proportion to its size as drawn."""
        return float(line.get('letter_spacing') or 0) * self._line_size(line)

    @staticmethod
    def _as_drawn(line: dict) -> dict:
        """line with its text as drawn: in capitals where caps is set, e.g.
        "ß" as "SS", the cells of a row too. The line given keeps the text,
        for a code that takes it."""
        if not line.get('caps'):
            return line
        return dict(line, text=line['text'].upper(), **({'row': [cell.upper() for cell in line['row']]} if 'row' in line else {}))

    @staticmethod
    def _has_words(line) -> bool:
        """Whether a line has text other than spaces: as written in the
        lines of the request, as printed in the lines filled in."""
        return bool(str(line.get('text', '')).strip())

    @classmethod
    def _draws(cls, line) -> bool:
        """Whether a line draws text, a to-do box or white on black."""
        return cls._has_words(line) or bool(line.get('checkbox')) or bool(line.get('inverted'))

    @classmethod
    def _shows_something(cls, line) -> bool:
        """Whether a line puts anything on the label: what it draws (see
        _draws()) or a rule under it."""
        return cls._draws(line) or cls._ruled(line)

    def _checkbox_space(self, line) -> int:
        """Room for the checkbox in front of a line: the box and a gap."""
        return math.ceil(1.2 * (8 * self._line_size(line) // 10))

    def _gap(self, img_width, img_height) -> int:
        """The distance between an image or code and the text, where both
        are on the label: as given, or else the automatic one."""
        if not (img_width or img_height):
            return 0
        if self._image_text_gap is None:
            return self.auto_image_text_gap
        return self._image_text_gap

    def _vertical_start(self, height: int, extent: int) -> int:
        """Where content of extent dots begins on a label of height dots: in the
        middle between the top and bottom margins or at one of them, in the
        middle on a label that grows with its content."""
        margin_top, margin_bottom = self._label_margin[2:]
        if self._placed() == 'top':
            return margin_top
        if self._placed() == 'bottom':
            return height - margin_bottom - extent
        return self._middle(height, extent, margin_top, margin_bottom)

    @staticmethod
    def _middle(size: int, extent: int, start: int, end: int) -> int:
        """Where extent dots begin in the middle of size dots between the
        margins start and end: an odd dot left over goes to the end, so that
        what fills the room stays within both."""
        return start + (size - start - end - extent) // 2

    def _placed(self) -> str:
        """Where the content is placed: as given, in the middle on a label
        growing in height."""
        return 'center' if self._grows()[1] else self._vertical_align

    def _image_side(self, with_text: bool = True) -> str:
        """Where the image or code is next to the text: as given, else
        above it on labels across the tape and left of it along the tape.
        Without text it is where it is without a choice."""
        # Behind the text only where it is in the picture
        if self._image_position and with_text and self._image_position != 'behind':
            return self._image_position
        # An image with a code is left of the text, the code right of it
        if self._with_code:
            return 'left'
        return 'above' if self._label_orientation == LabelOrientation.STANDARD else 'left'

    def _in_picture(self) -> bool:
        """Whether the text is in the picture, behind it: on image labels
        without a code, on others image_position behind is left out."""
        return self._image_position == 'behind' and self._label_content in IMAGE_CONTENTS and not self._with_code

    def _inset(self, img_width: int, img_height: int) -> int:
        """The distance of the text in the picture from its edges, a part of
        its shorter side: image_text_gap is the distance beside it."""
        return round(PICTURE_INSET * min(img_width, img_height))

    def _text_in_picture(self, img_width: int, img_height: int):
        """The lines laid out in the picture within its inset, shrunk to fit
        or as large as fit there as set."""
        inset = self._inset(img_width, img_height)
        room = max(img_width - 2 * inset, 1), max(img_height - 2 * inset, 1)
        self._wrap_width = room[0] if self._text_wrap else None
        if self._fill_text:
            return self._fill_room(*room)
        bboxes, textsize = self._measure()
        if self._shrink_text:
            return self._shrink_text_to_fit(bboxes, textsize, *room)
        return bboxes, textsize

    def _picture_layout(self, img_size: tuple, textsize: tuple) -> tuple:
        """The size of a label with the text in its picture of img_size,
        and where the picture and the text start: the picture in the middle
        between the margins, the text across it in the middle, at the top,
        middle or bottom of the picture as vertical_align places it, also on
        endless tape."""
        margin_left, margin_right, margin_top, margin_bottom = self._label_margin
        img_width, img_height = img_size
        width, height = self._width, self._height
        grows_wide, grows_high = self._grows()
        if grows_wide:
            width = img_width + margin_left + margin_right
        if grows_high:
            height = img_height + margin_top + margin_bottom
        x, y = self._middle(width, img_width, margin_left, margin_right), self._middle(height, img_height, margin_top, margin_bottom)
        inset = self._inset(img_width, img_height)
        text_width, text_height = self._text_width(textsize), textsize[3] - textsize[1]
        left = x + inset + max((img_width - 2 * inset - text_width) // 2, 0) - min(textsize[0], 0)
        top = {'top': y + inset, 'bottom': y + img_height - inset - text_height}.get(self._vertical_align, self._middle(img_height, text_height, 0, 0) + y)
        return (width, height), (x, y), (left, top - textsize[1])

    def _main_part(self) -> str:
        """The name of the image or code the label is made of: the code of a
        label of a code, else the image."""
        return 'code' if self._label_content in (LabelContent.QRCODE_ONLY, LabelContent.TEXT_QRCODE) else 'image'

    def _arrangement(self, paired: bool = True) -> tuple[list[str], str]:
        """The parts of the label by name in their order and whether they are
        side by side as the text reads (row) or one below the other (column):
        as given in parts_order and parts_direction, each else as at
        image_position, the image or code on its side of the text and a code
        next to an image on the other one. Parts left out of the order follow
        it, parts the label does not have are in it too. Without a part next
        to it (paired) the image or code is where it is without a choice."""
        side = self._image_side(with_text=paired)
        main = self._main_part()
        order = [main, 'text'] + (['code'] if main == 'image' else [])
        if side in ('right', 'below'):
            order.reverse()
        direction = 'row' if side in ('left', 'right') else 'column'
        if paired:
            order = list(dict.fromkeys((*(self._parts_order or ()), *order)))
            direction = self._parts_direction or direction
        return order, direction

    @staticmethod
    def _side_of(placed: list[str], main: str, direction: str) -> str:
        """Where the image or code main is next to the text, or next to the
        code where the label has no text: left, right, above or below."""
        first = placed.index(main) < placed.index('text' if 'text' in placed else 'code')
        if direction == 'row':
            return 'left' if first else 'right'
        return 'above' if first else 'below'

    def _draws_code(self) -> bool:
        """Whether the label has a code: alone, with text, or next to an
        image as well."""
        return self._label_content in (LabelContent.QRCODE_ONLY, LabelContent.TEXT_QRCODE) or self._with_code

    def has_lines(self) -> bool:
        """Whether the label is laid out with text: a line that is not empty
        as written, also one of blanks left empty. The image or code is where
        it is with text, whatever the blanks are filled with, so that a preview
        that shows blanks left empty looks like the label printed."""
        return self._with_words(self.input_text)

    def _with_words(self, lines) -> bool:
        """Whether lines have text other than spaces to lay out or draw, never
        on a label of a code only."""
        return self._label_content != LabelContent.QRCODE_ONLY and any(self._has_words(line) for line in lines or [])

    @staticmethod
    def _overlaps(a, b) -> bool:
        """Whether the boxes a and b (x0, y0, x1, y1) overlap."""
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    def _grows(self) -> tuple[bool, bool]:
        """Whether the label grows with its content in width and in height:
        endless labels do along the tape, unless they have a fixed length."""
        endless = self._label_type == LabelType.ENDLESS_LABEL and not self._fixed_length
        return endless and self._label_orientation == LabelOrientation.ROTATED, endless and self._label_orientation == LabelOrientation.STANDARD

    def _wrap_room(self, width, height, img_width, img_height, gap) -> int | None:
        """How wide lines may be: the room for the text beside, above or below
        an image or code at the distance gap. None where they do not wrap,
        along endless tape and where lines are filled on endless tape."""
        if not self._text_wrap:
            return None
        if self._fill_text and any(self._grows()):
            return None
        max_width = self._text_space(width, height, img_width, img_height, gap)[0]
        return max_width if max_width is not None and max_width > 0 else None

    def _text_space(self, width, height, img_width, img_height, gap, largest=False):
        """Width and height the text may take within the margins, beside,
        above or below an image or code at the distance gap, and a code on
        the other side of an image label with both. None where an endless
        label grows with the text, with largest as far as a label may be
        large."""
        margin_left, margin_right, margin_top, margin_bottom = self._label_margin
        grows_wide, grows_high = self._grows()
        if largest and grows_wide:
            width, grows_wide = min(MAX_LABEL_PIXELS // max(height, 1), MAX_FILLED_RATIO * height), False
        if largest and grows_high:
            height, grows_high = min(MAX_LABEL_PIXELS // max(width, 1), MAX_FILLED_RATIO * width), False
        beside = self._arrangement()[1] == 'row'
        # A code next to an image takes its room as well
        code_width, code_height = (self._code_size[0] + gap, self._code_size[1] + gap) if self._code_size else (0, 0)
        max_width = None if grows_wide else width - margin_left - margin_right - (img_width + gap + code_width if beside else 0)
        max_height = None if grows_high else height - margin_top - margin_bottom - (0 if beside else img_height + gap + code_height)
        return max_width, max_height

    def _shrink_text_next_to_image(self, bboxes, textsize, width, height, img_width, img_height):
        """Shrink the text of full size (bboxes, textsize) until it fits
        beside or below an image or code, or on the label without one. With
        fill_text make it as large as fits there instead.

        The automatic distance follows the text as printed, while the room
        left for the text depends on the distance. Text fitted at a distance
        fits on the label if its own distance is not larger, and the smaller
        the distance it is fitted at, the larger it comes out. So the
        smallest distance that the text fitted at it keeps to is searched.
        Each fit narrows the range from both sides: the text fitted at a
        distance it keeps to has a distance not below the one searched, one
        it does not keep to is below it, and the one searched is not above
        the distance of the text fitted at it. The lowest is tried first, it
        is often close, then the range is halved."""
        full_size = (bboxes, textsize)
        fits = {}
        # Filled in, the size of the largest line at each distance tried
        sizes = {}

        def fit(gap):
            if gap not in fits:
                # Beside an image or code, the room for the lines depends on
                # the distance
                self._wrap_width = self._wrap_room(width, height, img_width, img_height, gap)
                if self._fill_text:
                    # A larger distance leaves less room: the size filled in
                    # at one fits at this one too, the size at a smaller one
                    # is the most it can get
                    fitted = self._fill_room(*self._text_space(width, height, img_width, img_height, gap, largest=True),
                                             at_least=max((size for g, size in sizes.items() if g > gap), default=1),
                                             at_most=min((size for g, size in sizes.items() if g < gap), default=MAX_FILL_SIZE))
                    sizes[gap] = self._filled_size
                else:
                    self._text_scale = 1.0
                    fitted = self._shrink_text_to_fit(*full_size, *self._text_space(width, height, img_width, img_height, gap))
                fits[gap] = (self._text_scale, fitted, self._wrap_width)
            self._text_scale, _, self._wrap_width = fits[gap]
            return fits[gap]

        # Fitted at the distance of the largest text, the text keeps to it:
        # the full-size text, or filled in at no distance. Its own distance
        # is the smallest that can be kept to.
        if self._fill_text and self._image_text_gap is None:
            fit(0)
        else:
            self._text_scale = 1.0
        high = self._gap(img_width, img_height)
        best, best_gap = fit(high), high
        low = self._gap(img_width, img_height)
        # Where the room for the text does not depend on the distance, e.g.
        # below a code on endless tape, the text is the same at any distance
        if self._text_space(width, height, img_width, img_height, low, largest=self._fill_text) == self._text_space(width, height, img_width, img_height, high, largest=self._fill_text):
            low = high
        middle = low
        while low < high:
            candidate = fit(middle)
            own = self._gap(img_width, img_height)
            if own <= middle:
                high, best, best_gap = middle, candidate, middle
                low = max(low, own)
            else:
                low, high = middle + 1, min(high, own)
            middle = (low + high) // 2
        if best_gap != high:
            candidate = fit(high)
            # Rounded font sizes may not follow the reasoning exactly: only a
            # distance the text keeps to is used
            if self._gap(img_width, img_height) <= high:
                best = candidate
        self._text_scale, (bboxes, textsize), self._wrap_width = best
        return bboxes, textsize

    def _fill_room(self, max_width, max_height, at_least=1, at_most=MAX_FILL_SIZE):
        """Make the text as large as fits into max_width x max_height, all
        lines by the same factor: the size of the largest line is searched,
        between at_least, known to fit, and at_most where known. None where
        an endless label grows with the text."""
        largest = max((int(line['size']) for line in self.text), default=0)
        self._filled_size = largest

        def layout(size):
            # A half more, so that the largest line gets exactly this size
            self._text_scale = (size + 0.5) / largest
            return self._text_scale, self._measure()

        def fits(size):
            return self._fits_room(layout(size)[1][1], max_width, max_height)

        # Lines that all came out empty, e.g. of blanks left empty, have
        # nothing to fill the label with: their height alone would grow
        if largest < 1 or not any(self._has_words(line) for line in self.text):
            self._text_scale = 1.0
            return self._measure()
        low = max(1, at_least)
        if at_most < MAX_FILL_SIZE:
            high = max(low, at_most)
        else:
            # Text grows about as its size: the size as set tells where to look
            textsize = layout(largest)[1][1]
            factors = [room / extent for room, extent in ((max_width, self._text_width(textsize)), (max_height, textsize[3])) if room is not None and extent > 0]
            high = min(MAX_FILL_SIZE, max(low + 1, int(largest * min(factors, default=1.0) * 1.2) + 2))
            while high < MAX_FILL_SIZE and fits(high):
                low, high = high, min(MAX_FILL_SIZE, high * 2)
        if fits(high):
            low = high
        while low < high:
            middle = (low + high + 1) // 2
            if fits(middle):
                low = middle
            else:
                high = middle - 1
        self._filled_size = low
        self._text_scale, fitted = layout(low)
        return fitted

    @staticmethod
    def _text_width(textsize) -> int:
        """The width text of textsize takes: up to its right edge, from where
        a letter reaches left of where the lines start, e.g. a "j"."""
        return textsize[2] - min(textsize[0], 0)

    @classmethod
    def _fits_room(cls, textsize, max_width, max_height) -> bool:
        """Whether text of textsize fits into max_width x max_height, None
        where an endless label grows with the text."""
        return (max_width is None or cls._text_width(textsize) <= max_width) and (max_height is None or textsize[3] <= max_height)

    def _shrink_text_to_fit(self, bboxes, textsize, max_width, max_height):
        """Make all lines smaller by the same factor until the text fits into
        max_width x max_height. Font sizes are whole numbers and text does not
        scale exactly, so it may take a few steps. Lines that wrap are wrapped
        anew at each size and do not shrink in proportion: the largest size
        that fits is searched instead."""
        if self._wrap_width is not None:
            bboxes, textsize = self._measure()
            if self._fits_room(textsize, max_width, max_height):
                return bboxes, textsize
            largest = max((int(line['size']) for line in self.text), default=0)
            return self._fill_room(max_width, max_height, at_most=max(largest - 1, 1))
        for _ in range(10):
            factor = 1.0
            if max_width is not None and self._text_width(textsize) > max_width:
                factor = min(factor, max(max_width, 1) / self._text_width(textsize))
            if max_height is not None and textsize[3] > max_height:
                factor = min(factor, max(max_height, 1) / textsize[3])
            if factor >= 1.0 or all(self._line_size(line) == 1 for line in self.text):
                break
            # At least a few percent per step, otherwise rounding can stall it
            self._text_scale *= min(factor, 0.98)
            bboxes, textsize = self._measure()
        return bboxes, textsize

    def _measure(self):
        """The lines laid out at the current scale and the box around them,
        measured once per set of line sizes and wrap width: next to an image
        the text is fitted at several distances, which often repeat them."""
        key = (tuple(self._line_size(line) for line in self.text), self._text_key, self._wrap_width)
        if key not in self._layouts:
            bboxes = self._draw_text(None, [])
            self._layouts[key] = (bboxes, self._compute_bbox(bboxes))
        return self._layouts[key]

    def _compute_bbox(self, bboxes):
        # Edge case: No text
        if not bboxes:
            return (0, 0, 0, 0)
        # Iterate over right margins of multiple text lines and find the maximum
        # width needed to fit all lines of text. The left edge is that of the
        # line reaching furthest left, e.g. with a "j" in front, as the lines
        # are drawn from it.
        max_width = max(bbox[0][2] for bbox in bboxes)
        return (min(bbox[0][0] for bbox in bboxes), bboxes[0][0][1], max_width, bboxes[-1][0][3])

    def _get_font(self, font_path: str, size: int, measuring: bool = False, weight: int | None = None,
                  raqm: bool = False) -> ImageFont.FreeTypeFont:
        """Get a font object, using cache for performance. Sizes measured to
        fit the text have a cache of their own. With a weight a fallback
        font, see _open_fallback_font(). With raqm laid out with Raqm, see
        _direction()."""
        try:
            if weight is not None:
                return (_load_measured_fallback_font if measuring else _load_fallback_font)(font_path, int(size), weight)
            return (_load_measured_font if measuring else _load_font)(font_path, int(size), raqm)
        except Exception as e:
            logger.error(f"Failed to load font '{font_path}' with size {size}: {e}")
            return ImageFont.load_default()


class _ImageCache:
    """The images used last, up to a number of pixels in all. Callers get
    the images kept and must not change them, they make new ones from them,
    e.g. with resize()."""

    def __init__(self, max_pixels: int):
        self._max_pixels = max_pixels
        self._images: "collections.OrderedDict[tuple, Image.Image]" = collections.OrderedDict()
        self._pixels = 0
        self._lock = threading.Lock()

    def get(self, key: tuple, make) -> Image.Image:
        with self._lock:
            image = self._images.get(key)
            if image is not None:
                self._images.move_to_end(key)
                return image
        image = make()
        # One larger than all that is kept is not kept
        if image.width * image.height > self._max_pixels:
            return image
        with self._lock:
            if key not in self._images:
                self._images[key] = image
                self._pixels += image.width * image.height
            while self._pixels > self._max_pixels:
                _, dropped = self._images.popitem(last=False)
                self._pixels -= dropped.width * dropped.height
        return image


# While a label is edited it is previewed with every change, its code mostly
# stays the same. About ten codes of a usual size.
_CODES = _ImageCache(8_000_000)


def _code_image(code_type: str, data: str, level: str | None, box_size: int, fill_color) -> Image.Image:
    """A QR code or another 2D code, each of its dots box_size wide."""
    def make():
        rows, ratio = codes.matrix(code_type, data, level)
        check_image_size(len(rows[0]) * box_size, len(rows) * box_size * ratio)
        return codes.image(rows, ratio, box_size, fill_color)
    return _CODES.get(('2d', code_type, data, level, box_size, fill_color), make)


def _barcode_image(barcode_class, barcode_type: str, value: str, color: Tuple[int, int, int] = (0, 0, 0), dots: float = 1.0) -> Image.Image:
    return _CODES.get(('barcode', barcode_type, value, color, dots), lambda: codes.barcode_image(barcode_class, value, color, dots))


# Bounded, requests can ask for any number of sizes
@functools.lru_cache(maxsize=256)
def _load_font(font_path: str, size: int, raqm: bool = False) -> ImageFont.FreeTypeFont:
    return _open_font(font_path, size, raqm)


def _open_font(font_path: str, size: int, raqm: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(font_path, size, layout_engine=ImageFont.Layout.RAQM if raqm else ImageFont.Layout.BASIC)


# The sizes tried while text is fitted to the label, so that they do not
# push out those of the labels drawn
_load_measured_font = functools.lru_cache(maxsize=128)(_open_font)


def _open_fallback_font(font_path: str, size: int, weight: int) -> ImageFont.FreeTypeFont:
    """A fallback font, shaped with Raqm where Pillow has it, which draws
    emoji sequences and flags as one glyph. The emoji font takes weight,
    that of the line, within the weights it has."""
    font = ImageFont.truetype(font_path, size)
    if font_path == EMOJI_FONT_PATH and weight != 400:
        axis = font.get_variation_axes()[0]
        font.set_variation_by_axes([min(max(weight, axis['minimum']), axis['maximum'])])
    return font


_load_fallback_font = functools.lru_cache(maxsize=64)(_open_fallback_font)
_load_measured_fallback_font = functools.lru_cache(maxsize=64)(_open_fallback_font)


@functools.lru_cache(maxsize=256)
def _weight(font_path: str) -> int:
    """The weight of a font as its OS/2 table tells it, else 400."""
    try:
        face = font_info(font_path)[2]
    except (OSError, ValueError, struct.error):
        face = None
    return face['weight'] if face else 400


def _clusters(text: str) -> list[str]:
    """text in the characters drawn as one: a character with the combining
    marks, variation selectors, skin tones and tags after it, characters
    joined by a zero width joiner and pairs of regional indicators (flags)."""
    clusters: list[str] = []
    joined = False
    for char in text:
        code = ord(char)
        # The second regional indicator of a pair
        flag = 0x1F1E6 <= code <= 0x1F1FF and bool(clusters) and len(clusters[-1]) == 1 and 0x1F1E6 <= ord(clusters[-1]) <= 0x1F1FF
        if clusters and (joined or flag or code == 0x200D or 0x1F3FB <= code <= 0x1F3FF or 0xE0020 <= code <= 0xE007F
                         or unicodedata.category(char) in ('Mn', 'Mc', 'Me')):
            clusters[-1] += char
        else:
            clusters.append(char)
        joined = code == 0x200D
    return clusters


# Bounded, the texts come from the requests. While text is fitted to the
# label, the same lines are measured many times.
@functools.lru_cache(maxsize=256)
def _font_runs(text: str, path: str, fallbacks: tuple[str, ...], raqm: bool = False) -> tuple:
    """text in runs of the characters each font draws, each with the path of
    its font: icons and symbols with theirs, characters the font at path has
    no glyph for with the first of fallbacks that has them all, the rest
    with the font at path. raqm tells whether the font at path, and the
    icon fonts with it, are laid out with Raqm, the fallback fonts are
    where Pillow has it."""
    if not icons.has_icon(text) and has_glyphs(path, text) and (raqm or INVISIBLE.isdisjoint(text)):
        return ((text, path),)
    runs = []
    for cluster in _clusters(text):
        visible = ''.join(char for char in cluster if char not in INVISIBLE)
        candidates = (path,) if PARAGRAPH_SEPARATORS.search(cluster) else (path, *fallbacks)
        font = icons.font_of(cluster[0]) or next((font for font in candidates if has_glyphs(font, visible)), path)
        shaped = raqm if font == path or font not in fallbacks else RAQM
        cluster = ''.join(char for char in cluster if char not in INVISIBLE or shaped and has_glyphs(font, char))
        if runs and runs[-1][1] == font:
            runs[-1] = (runs[-1][0] + cluster, font)
        elif cluster:
            runs.append((cluster, font))
    return tuple(runs) or (('', path),)


# By font object, as many as there are fonts measured
@functools.lru_cache(maxsize=128)
def _printable_extent(font) -> tuple[int, int]:
    """Top and bottom of PRINTABLE in font, drawn from the top of its
    letters at 0."""
    box = ImageDraw.Draw(Image.new('L', (1, 1))).textbbox((0, 0), PRINTABLE, font, anchor='lt')
    return box[1], box[3]
