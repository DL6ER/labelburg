"""The messages of refused requests, as they are sent to the browser.

A refused request is answered with one of the fixed messages below, never
with the text of the error: that could show paths, values of the request or
other details of the server. The error itself, with all details, goes to
the log of the server.
"""
import json
import re

from flask import current_app, has_app_context

from barcode.errors import BarcodeError, BarcodeNotFoundError, IllegalCharacterError, NumberOfDigitsError, WrongCountryCodeError
from pdf2image.exceptions import PDFInfoNotInstalledError, PDFPageCountError, PDFPopplerTimeoutError, PDFSyntaxError
from PIL import Image

from . import adding, ipp, print_list, scan, sheets
from .kept import COPIES_REFUSED as KEPT_COPIES, NOT_JSON as KEPT_NOT_JSON, TOO_MANY_COPIES as KEPT_TOO_MANY
from .cable_flag import CABLE_DIAMETER_REFUSED, CABLE_FLAG_REFUSED
from .codes import BARCODE_TOO_LONG, TYPES as BARCODE_TYPES, check_digit_problems, code_problems
from .label import (LETTER_SPACING_REFUSED, MAX_BLANK_CHOICE_LENGTH, MAX_BLANK_CHOICES, MAX_COUNTER_START_LENGTH, MAX_COUNTER_STEP, MAX_IMAGE_SCALING_FACTOR,
                    MAX_RANDOM_LENGTH, PARTS_DIRECTION_REFUSED, PARTS_ORDER_REFUSED, PARTS_TWICE_REFUSED, TextTooLong)
from .label_names import LABELS, cut_problems, label_length_problems, label_size_problems
from .drivers import DRIVERS, MODELS, devices, resolution_problem
from .counters import BUSY as COUNTER_BUSY, GONE as COUNTER_GONE, UNREADABLE as COUNTERS_UNREADABLE, KEPT_WRONG, NO_SUCH_COUNTER, NOT_IN_LABEL, NOT_LIKE_START, TOO_LONG as COUNTER_TOO_LONG
from .own_fonts import (COMMA as FONT_COMMA, NO_SUCH_FONT, NOT_A_FONT, NOT_KEPT as FONT_NOT_KEPT, NOT_REMOVED as FONT_NOT_REMOVED,
                        NOT_RESTORED as FONT_NOT_RESTORED, THERE_ALREADY as FONT_THERE_ALREADY, TOO_LARGE as FONT_TOO_LARGE,
                        TOO_MANY as TOO_MANY_FONTS)
from .paperless import BUSY as ASN_BUSY, REFUSED as PAPERLESS_REFUSED, UNREACHABLE as PAPERLESS_UNREACHABLE
from .print_queue import FAILED as NOT_PRINTED, NO_PREVIEW, NO_SUCH_JOB, NOT_WAITING, PRINTER_REQUIRED, PRINTING_ALREADY, REMOVED
from .print_store import LIMIT_REFUSED, NO_IMAGE, NO_SUCH_ENTRY, NOT_CLEARED, NOT_KEPT, NOT_MADE_HERE, PRINTING_AT_RESTART
from .printer import BRIEFLY_BUSY, BUSY as PRINTER_BUSY, NO_FEED, PICTURE_GONE, PICTURE_NOT_MADE, WRONG_MODEL, switch_off_messages
from .printer_settings import (CALIBRATION_MESSAGE, LABEL_SETTINGS_MESSAGE, NO_CALIBRATION, NO_CUTTER_OPTION, NO_LABEL_CALIBRATION,
                               NO_ENDS, NO_NEVER, NO_SENSING, NO_SIDES, NO_SWITCH_OFF, OFFSET_LIMIT, READINGS_DISAGREE, SETTINGS_MESSAGE,
                               TOO_MANY_ADDED, TOO_MANY_PRINTERS)

SETTINGS_NOT_SAVED = 'The printer settings could not be saved, the log of the server names the reason'
# A picture of the webhook or Homebox printed again on a printer that has not its label
OTHER_LABEL = 'It was made for a label this printer does not take'
# Printed again with the numbers of Paperless it had: more labels, or copies
# grouped otherwise, would give numbers to labels that did not have them
SAME_NUMBERS = 'Print all its labels again, or choose the next number.'
LABEL_SETTINGS_NOT_SAVED = 'The label settings could not be saved, the log of the server names the reason'

IMAGE_MODE_REFUSED = 'image_mode must be grayscale, black_and_white, red_and_black or colored'
# A detected printer whose status names no model this server knows
UNKNOWN_MODEL = 'The printer does not report a model this server knows. Name its model in PRINTERS, e.g. QL-700=file:///dev/usb/lp0'
BLANKS_MESSAGE = 'blanks must be a JSON object with a text or number for each blank, e.g. {"Room": "Garage"}'
TAGS_MESSAGE = 'tags must be a list of texts or one text with commas between them'
TAGS_LIMIT = 'Give a label at most 20 tags of at most 40 characters each.'
TAGS_MISSING = 'Tags must be given, an empty list removes them all'
FIELDS_MESSAGE = ('fields must be a JSON object with the settings of each blank: a type of text, number, date or choice, '
                  'a format as text, a default as text or number and choices as a list, e.g., {"Frozen on": {"type": "date"}}')

# Errors whose text is sent as it is
MESSAGES = (
    'Unsupported file type',
    KEPT_NOT_JSON,
    KEPT_COPIES,
    KEPT_TOO_MANY,
    PAPERLESS_UNREACHABLE,
    PAPERLESS_REFUSED,
    ASN_BUSY,
    COUNTER_BUSY,
    NO_SUCH_COUNTER,
    NOT_LIKE_START,
    NOT_IN_LABEL,
    KEPT_WRONG,
    COUNTER_TOO_LONG,
    COUNTER_GONE,
    COUNTERS_UNREADABLE,
    NOT_A_FONT,
    FONT_TOO_LARGE,
    FONT_THERE_ALREADY,
    NO_SUCH_FONT,
    FONT_COMMA,
    FONT_NOT_KEPT,
    FONT_NOT_REMOVED,
    FONT_NOT_RESTORED,
    TOO_MANY_FONTS,
    'Cannot read the page size of the PDF',
    'Unknown label_size',
    'Font size is required',
    'Font size must be at least 1',
    LETTER_SPACING_REFUSED,
    'Text is too long',
    'The date format of a blank is too long',
    'shrink_text must be 0 or 1',
    'text_fit must be none, shrink or fill',
    'cut must be each, last or none',
    'leaves_first must be top or bottom',
    'text_wrap must be 0 or 1',
    'mirror must be 0 or 1',
    'table must be 0 or 1',
    'image_colors must be natural, vivid or auto',
    'tape_colors must be 0 or 1',
    'image_text_gap must be a whole number of dots or empty',
    'image_text_gap must not be negative',
    CABLE_FLAG_REFUSED,
    CABLE_DIAMETER_REFUSED,
    BLANKS_MESSAGE,
    TAGS_MESSAGE,
    TAGS_LIMIT,
    TAGS_MISSING,
    FIELDS_MESSAGE,
    SETTINGS_MESSAGE,
    NO_SENSING,
    NO_SIDES,
    NO_CUTTER_OPTION,
    NO_SWITCH_OFF,
    NO_NEVER,
    NO_ENDS,
    TOO_MANY_PRINTERS,
    LABEL_SETTINGS_MESSAGE,
    TOO_MANY_ADDED,
    *adding.MESSAGES,
    *scan.MESSAGES,
    CALIBRATION_MESSAGE,
    READINGS_DISAGREE,
    NO_CALIBRATION,
    NO_LABEL_CALIBRATION,
    OFFSET_LIMIT,
    'image_position must be above, below, left, right or behind',
    PARTS_ORDER_REFUSED,
    PARTS_TWICE_REFUSED,
    PARTS_DIRECTION_REFUSED,
    'label_length must be a length in millimeters or empty',
    *label_length_problems(),
    'vertical_align must be top, center or bottom',
    'Width and height must be non-negative.',
    'Border thickness must be non-negative.',
    'QR size must be positive.',
    'Image scaling factor must be > 0.',
    f'Image scaling factor must not exceed {MAX_IMAGE_SCALING_FACTOR:g}.',
    'Image rotation must be between 0 and 360 inclusive.',
    'The distance between image and text must be non-negative.',
    f'Random text length must not exceed {MAX_RANDOM_LENGTH}',
    f'A counter starts at {MAX_COUNTER_START_LENGTH} digits or letters at most',
    'Invalid border rectangle',
    'The barcode is empty',
    BARCODE_TOO_LONG,
    'The code is empty until its blanks are filled in.',
    'The label has no image',
    IMAGE_MODE_REFUSED,
    UNKNOWN_MODEL,
    *devices.not_sent_messages(),
    *devices.refused_reasons,
    devices.OTHER_PRINTER_ONLY,
    ipp.NOT_ON_IPP,
    PRINTER_BUSY,
    BRIEFLY_BUSY,
    WRONG_MODEL,
    NO_FEED,
    *switch_off_messages(),
    REMOVED,
    PRINTING_ALREADY,
    NOT_WAITING,
    NO_SUCH_JOB,
    NO_PREVIEW,
    PRINTER_REQUIRED,
    NOT_PRINTED,
    NO_SUCH_ENTRY,
    PICTURE_GONE,
    PICTURE_NOT_MADE,
    NO_IMAGE,
    NOT_MADE_HERE,
    NOT_KEPT,
    NOT_CLEARED,
    PRINTING_AT_RESTART,
    LIMIT_REFUSED,
    OTHER_LABEL,
    SAME_NUMBERS,
    'print_count must be greater than 0',
    print_list.NO_PLACE,
    print_list.NOT_TEXT,
    *sorted({sheets.start_problem(sheets.per_sheet(label)) for label in LABELS if sheets.is_paper(label)}),
    *check_digit_problems(),
    *code_problems(),
    *(problem for model in MODELS if (problem := resolution_problem(model, True))),
    *label_size_problems(),
    *cut_problems(),
    *(message for driver in DRIVERS for message in driver.refusals),
)

# Errors whose text names details, by their text. They may span lines, a
# request may have a line break e.g. at the end of a value.
PATTERNS = (
    (re.compile(r'(?s)Label is too large \(.*\)'), 'Label is too large'),
    (re.compile(r'(?s)Unsupported alignment: .*'), 'Unsupported alignment'),
    (re.compile(r'(?s).* is not a whole number'), 'A setting is not a whole number'),
    (re.compile(r'(?s)Unsupported printer: .*'), 'Unsupported printer'),
    (re.compile(r'(?s)Unknown printer model: .*'), 'Unknown printer model'),
    (re.compile(r'(?s)Invalid file name: .*'), 'Invalid file name'),
    (re.compile(r'(?s)Font must be given as "<family>,<style>": .*'), 'Font must be given as "<family>,<style>"'),
    (re.compile(r'(?s)Unknown font (family|style): .*'), 'Unknown font'),
    (re.compile(r'(?s)Unknown label size: .*'), 'Unknown label size'),
    (re.compile(r'(?s)Unknown color: .*'), 'Unknown color'),
    (re.compile(r'(?s)The label size .* cannot be printed on an? .*'), 'The label size cannot be printed on this printer'),
    (re.compile(r'(?s)".*" is not a page selection, give pages like 1-3, 5 or all'),
     'Not a page selection, give pages like 1-3, 5 or all'),
    (re.compile(r'(?s)The PDF has .*, there is no page .*'), 'The PDF has no such page'),
    (re.compile(r'(?s)A date offset is a sign, a number and d, w, m or y, e\.g\., \+5d, not .*'),
     'A date offset is a sign, a number and d, w, m or y, e.g., +5d'),
    (re.compile(r'(?s)A date offset is at most a hundred years, not .*'), 'A date offset is at most a hundred years'),
    (re.compile(r'(?s)A counter starts at a number or at letters, e\.g\., 001 or A, not .*'),
     'A counter starts at a number or at letters, e.g., 001 or A'),
    (re.compile(r'(?s)The step of a counter is a whole number from 1 to \d+, not .*'),
     f'The step of a counter is a whole number from 1 to {MAX_COUNTER_STEP}'),
    (re.compile(r'(?s)The blank .* needs 1 to \d+ choices, each a text of at most \d+ characters'),
     f'A choice blank needs 1 to {MAX_BLANK_CHOICES} choices, each a text of at most {MAX_BLANK_CHOICE_LENGTH} characters'),
    (re.compile(r'(?s)The blank .* has a choice twice'), 'A choice blank has a choice twice'),
    (re.compile(r'(?s)The default of the blank .* is none of its choices'), 'The default of a choice blank is none of its choices'),
    (re.compile(r'(?s)".*" is none of the choices of the blank .*'), 'A value is none of the choices of its blank'),
)


# Errors by their kind, the first that applies
KINDS = (
    (TextTooLong, 'Text is too long'),
    (NumberOfDigitsError, 'The barcode has the wrong number of digits for its type'),
    (IllegalCharacterError, 'The barcode has characters its type does not allow'),
    (WrongCountryCodeError, 'The barcode has a country code its type does not allow'),
    (BarcodeNotFoundError, f'Unknown barcode type, it is one of {", ".join(BARCODE_TYPES)}'),
    (BarcodeError, 'The barcode cannot be made of this value'),
    (json.JSONDecodeError, 'The text lines are no valid JSON'),
    (Image.DecompressionBombError, 'The image is too large'),
    ((PDFInfoNotInstalledError, PDFPageCountError, PDFPopplerTimeoutError, PDFSyntaxError), 'The PDF cannot be read'),
    (OSError, 'The image cannot be read'),
)

INVALID_INPUT = 'The settings of the label are invalid, the log of the server names the reason'
# For any other error
PREVIEW_FAILED = 'The preview could not be created'
PRINT_FAILED = 'The label could not be printed, the log of the server names the reason'


def is_invalid_input(error: Exception) -> bool:
    """Whether error is raised for invalid input like a missing font size or
    an unknown font. KeyError and IndexError, though LookupErrors, come from
    errors in the code."""
    return isinstance(error, (ValueError, LookupError)) and not isinstance(error, (KeyError, IndexError))


def _limits() -> tuple:
    """The fixed messages of the limits the server is configured with, and
    the patterns of the errors that tell them."""
    if not has_app_context():
        return (), ()
    max_count = current_app.config['PRINT_MAX_COUNT']
    # At least a whole sheet of labels
    counts = sorted({max_count} | {sheets.per_sheet(label) for label in LABELS if sheets.is_paper(label) and sheets.per_sheet(label) > max_count})
    return (tuple(f'print_count must not exceed {count}' for count in counts) + tuple(print_list.too_many(count) for count in counts),
            tuple((re.compile(rf'(?s)A print job must not have more than {count} labels, .*'), f'A print job must not have more than {count} labels')
                  for count in counts))


def message(error: Exception, fallback: str) -> str:
    """The message for a request refused with error: one of the fixed ones,
    invalid input that has none INVALID_INPUT, any other error fallback."""
    text = str(error)
    limits, limit_patterns = _limits()
    # Answered with the entry of the list, not with the text of the error:
    # CodeQL takes that for details of the error sent to the client
    for known in MESSAGES + limits:
        if text == known:
            return known
    for pattern, known in PATTERNS + limit_patterns:
        if pattern.fullmatch(text):
            return known
    for kind, known in KINDS:
        if isinstance(error, kind):
            return known
    if is_invalid_input(error):
        return INVALID_INPUT
    return fallback
