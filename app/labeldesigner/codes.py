"""All codes of the labels: QR and the other 2D codes (DataMatrix, Micro QR,
rMQR, Aztec, PDF417), each from a library of its own, and python-barcode's
barcodes, with their error correction, check digits and refusals."""
import functools
import math
import re

import aztec_code_generator
import barcode
import segno
from barcode.codex import Code39
from barcode.ean import EuropeanArticleNumber13
from barcode.writer import ImageWriter
from pdf417gen import encode as pdf417_encode
from pdf417gen.compaction import compact as pdf417_compact
from pdf417gen.rendering import barcode_size as pdf417_size, modules as pdf417_modules
from PIL import Image, ImageOps
from ppf.datamatrix import DataMatrix
from qrcode import QRCode, constants
from qrcode.exceptions import DataOverflowError
from rmqrcode import DataTooLongError, ErrorCorrectionLevel, FitStrategy, rMQR

# The 2D codes by their barcode_type, with their names, QR codes first
NAMES = {'QR': 'QR', 'DATAMATRIX': 'DataMatrix', 'MICROQR': 'Micro QR', 'RMQR': 'rMQR', 'AZTEC': 'Aztec', 'PDF417': 'PDF417'}
# The 2D codes that are much wider than high
WIDE = ('RMQR', 'PDF417')
# The levels of error correction of the codes that have a choice, the first
# one is used where none is given. The other codes choose it themselves.
CORRECTIONS = {'QR': ('L', 'M', 'Q', 'H'), 'MICROQR': ('L', 'M', 'Q'), 'RMQR': ('M', 'H')}
QR_LEVELS = {'L': constants.ERROR_CORRECT_L, 'M': constants.ERROR_CORRECT_M, 'Q': constants.ERROR_CORRECT_Q, 'H': constants.ERROR_CORRECT_H}
# All types of codes, the 2D codes first, as /api/barcodes lists them
TYPES = [*NAMES, *(code.upper() for code in barcode.PROVIDED_BARCODES)]
# Barcode values are rendered before the label size is known, a long value
# would create a huge image. 1000 characters are far more than a label holds.
MAX_BARCODE_LENGTH = 1000
BARCODE_TOO_LONG = f"Barcode value must not exceed {MAX_BARCODE_LENGTH} characters"
# PDF417 codes have 3 to 90 rows of up to 30 columns, 6 where they can
PDF417_ROWS = (3, 90)
PDF417_COLUMNS = 6
# Phones misread dots of 2D codes narrower than this
MIN_MODULE_MM = 0.25
# Bars of barcodes scan at close range down to 7.5 mil
MIN_BAR_MM = 0.19
# Printheads draw narrower dots and bars unevenly
MIN_DOTS = 2


def too_small(size: float, dpi: int, bar: bool = False) -> bool:
    """Whether a dot of a 2D code, with bar a bar of a barcode, size dots
    wide on a label made at dpi, is too narrow to scan."""
    # Rounded, a size of exactly the smallest is not too small
    smallest = MIN_BAR_MM if bar else MIN_MODULE_MM
    return round(size / dpi * 25.4, 3) < smallest or round(size, 3) < MIN_DOTS


def correction(code_type: str, value) -> str | None:
    """The level of error correction of a code: as given, else its first level;
    None for codes without a choice. ValueError for a level it does not have."""
    levels = CORRECTIONS.get(code_type)
    if levels is None:
        return None
    if value is None or value == '':
        return levels[0]
    if value not in levels:
        raise ValueError(_correction_problem(code_type))
    return value


def _correction_problem(code_type: str) -> str:
    levels = CORRECTIONS[code_type]
    return f"qrcode_correction must be {', '.join(levels[:-1])} or {levels[-1]} for {NAMES[code_type]} codes"


def _too_long_problem(code_type: str) -> str:
    return f"The {NAMES[code_type]} code holds too much text"


def empty_problem(code_type: str) -> str:
    return f"The {NAMES[code_type]} code is empty"


DATAMATRIX_ASCII_ONLY = "DataMatrix codes can hold only ASCII characters, no umlauts or accents"


def code_problems() -> list[str]:
    """Every message a request for a 2D code may be refused with."""
    return [*(_correction_problem(code_type) for code_type in CORRECTIONS),
            *(_too_long_problem(code_type) for code_type in NAMES),
            *(empty_problem(code_type) for code_type in NAMES),
            DATAMATRIX_ASCII_ONLY]


def matrix(code_type: str, data: str, level: str | None) -> tuple[list, int]:
    """The dots of a 2D code, rows of 1 (dark) and 0, and how many dots of
    its width a row is high. ValueError where the code cannot hold the
    data."""
    too_long = ValueError(_too_long_problem(code_type))
    if code_type == 'QR':
        qr = QRCode(version=1, error_correction=QR_LEVELS[level], border=0)
        qr.add_data(data.encode('utf-8'))
        try:
            qr.make(fit=True)
        except (DataOverflowError, ValueError):
            # Beyond the largest version it is a ValueError
            raise too_long from None
        return [[1 if dot else 0 for dot in row] for row in qr.modules], 1
    if code_type == 'DATAMATRIX':
        # The library encodes ASCII only, not the extended ASCII of the
        # standard or other characters
        if not data.isascii():
            raise ValueError(DATAMATRIX_ASCII_ONLY)
        try:
            return DataMatrix(data).matrix, 1
        except ValueError:
            raise too_long from None
    if code_type == 'MICROQR':
        try:
            code = segno.make_micro(data, error=level, boost_error=False)
        except segno.DataOverflowError:
            raise too_long from None
        return [list(row) for row in code.matrix], 1
    if code_type == 'RMQR':
        try:
            code = rMQR.fit(data, ecc=getattr(ErrorCorrectionLevel, level), fit_strategy=FitStrategy.MINIMIZE_HEIGHT)
        except DataTooLongError:
            raise too_long from None
        return code.to_list(with_quiet_zone=False), 1
    if code_type == 'AZTEC':
        # Text is read as ISO 8859-1 where the code does not say otherwise,
        # it says so for other text
        try:
            data.encode('iso8859-1')
            encoding = None
        except UnicodeEncodeError:
            encoding = 'utf-8'
        try:
            code = aztec_code_generator.AztecCode(data, encoding=encoding)
        except Exception as e:
            # Raised as a plain Exception
            if 'too big' in str(e):
                raise too_long from None
            raise
        return [list(row) for row in code.matrix], 1
    if code_type == 'PDF417':
        return _pdf417(data, too_long), 3
    raise ValueError(f"Unknown code type {code_type}")


def _pdf417(data: str, too_long: ValueError) -> list:
    # The level of error correction ISO 15438 recommends for the number of
    # code words of the data
    words = len(list(pdf417_compact(data.encode('utf-8'))))
    level = 2 if words <= 40 else 3 if words <= 160 else 4 if words <= 320 else 5
    # With the length and the error correction, in as many columns as
    # possible near the usual ones
    total = words + 2 ** (level + 1) + 1
    fitting = [columns for columns in range(1, 31) if PDF417_ROWS[0] <= math.ceil(total / columns) <= PDF417_ROWS[1]]
    if not fitting:
        raise too_long
    try:
        codes = pdf417_encode(data, columns=min(fitting, key=lambda columns: abs(columns - PDF417_COLUMNS)), security_level=level)
    except ValueError:
        # More code words than a code holds
        raise too_long from None
    width, height = pdf417_size(codes)
    rows = [[0] * width for _ in range(height)]
    for x, y in pdf417_modules(codes):
        rows[y][x] = 1
    return rows


def image(rows: list, ratio: int, box_size: int, fill_color: str) -> Image.Image:
    """The dots of a 2D code as an image, each box_size wide and ratio times as
    high, in fill_color on white. Black codes have one bit per pixel, so their
    dots stay sharp when scaled to the label."""
    width, height = len(rows[0]), len(rows)
    dots = Image.new('L', (width, height), 255)
    dots.putdata([0 if dot else 255 for row in rows for dot in row])
    dots = dots.resize((width * box_size, height * box_size * ratio), Image.Resampling.NEAREST)
    if fill_color == 'black':
        return dots.convert('1', dither=Image.Dither.NONE)
    return ImageOps.colorize(dots, black=fill_color, white='white')


class _Isbn10(EuropeanArticleNumber13):
    """ISBN-10 as books carry it, the EAN-13 978 and its first 9 digits. The
    class of python-barcode 0.16.1 cuts that EAN-13 to 10 digits."""
    name = 'ISBN-10'

    def __init__(self, isbn: str, writer=None):
        super().__init__('978' + isbn.replace('-', '')[:9], writer)


class _Issn(EuropeanArticleNumber13):
    """ISSN as magazines carry it, the EAN-13 977, its first 7 digits and 00.
    The class of python-barcode 0.16.1 cuts that EAN-13 to 8 digits."""
    name = 'ISSN'

    def __init__(self, issn: str, writer=None):
        super().__init__('977' + issn.replace('-', '')[:7] + '00', writer)


class _Code39(Code39):
    """Code 39 without its optional check character, which scanners pass on
    as part of the code unless set to check it."""

    def __init__(self, code: str, writer=None):
        super().__init__(code, writer, add_checksum=False)


_OWN_CLASSES = {'isbn10': _Isbn10, 'issn': _Issn, 'code39': _Code39}


def barcode_class(barcode_type: str):
    """The python-barcode class of a barcode type, BarcodeNotFoundError for an
    unknown one."""
    return _OWN_CLASSES.get(barcode_type.lower()) or barcode.get_barcode_class(barcode_type)


def barcode_image(kind, value: str, color: tuple = (0, 0, 0), dots: float = 1.0) -> Image.Image:
    """The image of a barcode of the python-barcode class kind, in color on
    white, dots times as large."""
    writer = ImageWriter()
    writer.dpi = max(1, round(writer.dpi * dots))
    return kind(value, writer=writer).render(writer_options={'foreground': '#%02x%02x%02x' % color})


class _Measuring(ImageWriter):
    """Draws nothing, render() only sets the width of the modules, which the
    classes of python-barcode choose."""

    def _init(self, code):
        pass

    def _paint_module(self, xpos, ypos, width, color):
        pass

    def _paint_text(self, xpos, ypos):
        pass

    def _finish(self):
        return None


@functools.lru_cache(maxsize=256)
def narrowest_bar(barcode_type: str, value: str) -> float:
    """How wide the narrowest bar of a barcode is in dots of its image."""
    code = barcode_class(barcode_type)(value, writer=_Measuring())
    # ITF takes no default for the options
    code.render({})
    # G are the modules of bars that reach down between the digits
    modules = min(len(bar) for bar in re.findall('[1G]+', code.build()[0]))
    return modules * code.writer.module_width * code.writer.dpi / 25.4


def _gtin_check_digit(digits: str) -> str:
    """Check digit of EAN, UPC, GTIN and ISBN-13: the digits weighted 3 and
    1 from the right."""
    total = sum(int(digit) * (3 if i % 2 == 0 else 1) for i, digit in enumerate(reversed(digits)))
    return str(-total % 10)


def _isbn10_check_digit(digits: str) -> str:
    check = sum(weight * int(digit) for weight, digit in enumerate(digits, start=1)) % 11
    return 'X' if check == 10 else str(check)


def _issn_check_digit(digits: str) -> str:
    check = -sum(weight * int(digit) for weight, digit in zip(range(8, 1, -1), digits)) % 11
    return 'X' if check == 10 else str(check)


def _pzn_check_digit(digits: str) -> str:
    # 10 is none, python-barcode refuses such a number
    return str(sum(weight * int(digit) for weight, digit in enumerate(digits, start=2)) % 11)


# The codes with a check digit, by type: their name, the number of digits
# without it, how it is calculated and whether hyphens may separate them.
# python-barcode ignores what follows the digits it needs, so it is checked here.
CHECK_DIGIT_CODES = {
    'ean': ('EAN-13', 12, _gtin_check_digit, False),
    'ean13': ('EAN-13', 12, _gtin_check_digit, False),
    'ean13-guard': ('EAN-13', 12, _gtin_check_digit, False),
    'ean8': ('EAN-8', 7, _gtin_check_digit, False),
    'ean8-guard': ('EAN-8', 7, _gtin_check_digit, False),
    'ean14': ('EAN-14', 13, _gtin_check_digit, False),
    'gtin': ('GTIN', 13, _gtin_check_digit, False),
    'jan': ('JAN', 12, _gtin_check_digit, False),
    'upc': ('UPC-A', 11, _gtin_check_digit, False),
    'upca': ('UPC-A', 11, _gtin_check_digit, False),
    'gs1': ('GS1', 12, _gtin_check_digit, True),
    'isbn': ('ISBN-13', 12, _gtin_check_digit, True),
    'isbn13': ('ISBN-13', 12, _gtin_check_digit, True),
    'isbn10': ('ISBN-10', 9, _isbn10_check_digit, True),
    'issn': ('ISSN', 7, _issn_check_digit, True),
    'pzn': ('PZN', 6, _pzn_check_digit, False),
}


def check_check_digit(barcode_type: str, value: str) -> None:
    """ValueError if value is no number of the type: the digits without the
    check digit, which is calculated, or with the right one."""
    if barcode_type.lower() not in CHECK_DIGIT_CODES:
        return
    name, length, check_digit, hyphens = CHECK_DIGIT_CODES[barcode_type.lower()]
    number = value.replace('-', '') if hyphens else value
    digits, given = number[:length], number[length:].upper()
    may_be_x = _may_be_x(check_digit)
    if not (len(digits) == length and _is_digits(digits)
            and (given == '' or len(given) == 1 and (_is_digits(given) or may_be_x and given == 'X'))):
        raise ValueError(_length_problem(name, length, may_be_x))
    expected = check_digit(digits)
    if given and given != expected and expected != '10':
        raise ValueError(_check_digit_problem(name, expected))


def check_digit_problems() -> list[str]:
    """Every message check_check_digit can refuse a value with."""
    problems = []
    for name, length, check_digit, _ in CHECK_DIGIT_CODES.values():
        may_be_x = _may_be_x(check_digit)
        problems.append(_length_problem(name, length, may_be_x))
        problems += [_check_digit_problem(name, digit) for digit in '0123456789X' if digit != 'X' or may_be_x]
    return list(dict.fromkeys(problems))


def _may_be_x(check_digit) -> bool:
    return check_digit in (_isbn10_check_digit, _issn_check_digit)


def _length_problem(name: str, length: int, may_be_x: bool) -> str:
    return f"{name} takes {length} digits, or {length + 1} with the check digit{', which may be an X' if may_be_x else ''}"


def _check_digit_problem(name: str, expected: str) -> str:
    # Without the value, which the designer shows next to it anyway
    return f"The check digit of {name} must be {expected}"


def _is_digits(text: str) -> bool:
    return text.isascii() and text.isdigit()
