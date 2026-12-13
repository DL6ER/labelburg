"""A label as the raw RGB image the VC-500W prints."""

from PIL import Image

from ...label import LabelOrientation, saturate
from . import protocol
from .tapes import LABELS

# ZINK paper prints colors duller than a screen shows them. Of 1, 1.5 and 2
# times the saturation, 2 printed red best, darker colors gain the most.
# Natural colors invert it up to rounding, see _saturation_for() in routes.py.
SATURATION = 2.0

# The paper puts weight on blue, grays and skin print bluish. Blue to these
# powers by its value balances it, a gray ramp printed neutral.
BLUE_POWERS = ((0, 1.3), (85, 1.3), (128, 1.625), (170, 1.8), (255, 1.8))


def _blue(value: int) -> int:
    """value of blue as sent for the paper."""
    (low, p_low), (high, p_high) = next(pair for pair in zip(BLUE_POWERS, BLUE_POWERS[1:]) if value <= pair[1][0])
    power = p_low + (p_high - p_low) * (value - low) / (high - low)
    return round(255 * (value / 255) ** power)


BLUE = [_blue(value) for value in range(256)]
_LESS_BLUE = list(range(256)) * 2 + BLUE

# The printer places an image this many dots off the middle of the tape,
# toward its first pixel, on 9 mm tape in the middle, and its cuts take off
# this many millimeters of both ends of a long label, of a short one none
# (docs/vc500w.md)
OFFSET = 3
OFFSETS = {'vc9': 0}
CUT_MM = 0.8


def _repeat_rows(img: Image.Image, before: int, after: int) -> Image.Image:
    """img with its first row repeated before times above it and its last
    row after times below it."""
    out = Image.new(img.mode, (img.width, img.height + before + after))
    if before:
        out.paste(img.crop((0, 0, img.width, 1)).resize((img.width, before), Image.Resampling.NEAREST), (0, 0))
    if after:
        last = img.crop((0, img.height - 1, img.width, img.height))
        out.paste(last.resize((img.width, after), Image.Resampling.NEAREST), (0, before + img.height))
    out.paste(img, (0, before))
    return out


def _color_rows(img: Image.Image, before: int, after: int) -> Image.Image:
    """img with before rows above it and after below it, each in the color
    most of its first or last row has."""
    def most(row: int):
        return max(img.crop((0, row, img.width, row + 1)).getcolors(img.width))[1]
    out = Image.new(img.mode, (img.width, img.height + before + after), most(0))
    out.paste(most(img.height - 1), (0, before + img.height, img.width, out.height))
    out.paste(img, (0, before))
    return out


def label_image(label, label_size: str, mode: str, saturation: float) -> Image.Image:
    """A label as the image the VC-500W prints: each row is a line along the
    tape at the lines per inch of the mode, the first row comes out first,
    so standard labels come out top first, rotated ones with the end of
    their text, as on QL printers. The label is as wide as the tape, its
    edges are repeated beyond those of the tape, so a color at one reaches
    it. Beyond both ends it goes on in the color most of each end has, a
    background without the letters on it, as a cut may leave some of it on
    the label. Colors are saturation times as saturated for the paper, with
    less blue."""
    img = label.generate().convert('RGB')
    if label.label_orientation == LabelOrientation.STANDARD:
        img = img.rotate(-90, expand=True)
    # Now along the tape: its right end comes out first, its top becomes
    # the first pixels of the rows
    tape = next(tape for tape in LABELS if tape.identifier == label_size)
    lpi = protocol.MODES[mode][2]
    img = img.resize((round(img.width * lpi / protocol.DPI), img.height), Image.Resampling.LANCZOS)
    extra = max(tape.dots_total[0] - img.height, 0)
    top = min(extra // 2 + OFFSETS.get(label_size, OFFSET), extra)
    img = _repeat_rows(img, top, extra - top).transpose(Image.Transpose.TRANSPOSE)
    ends = round(CUT_MM / 25.4 * lpi)
    img = _color_rows(img, ends, ends).transpose(Image.Transpose.TRANSPOSE)
    img = saturate(img, saturation).point(_LESS_BLUE)
    return img.transpose(Image.Transpose.ROTATE_90)
