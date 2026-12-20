"""Draws a sample of every range of characters a font file has at three sizes
as labels do, in a process of its own with limits: an uploaded font is untrusted."""
import sys

from PIL import Image, ImageDraw, ImageFont, features

import fonts

try:
    import resource
except ImportError:
    # Windows: the time limit of the caller only
    resource = None

MEMORY = 1024 * 1024 * 1024
SECONDS = 60
# Characters drawn at most at each size, spread over the ranges of the font:
# fewer large, which take longest
SIZES = ((8, 2000), (40, 2000), (200, 300))
# Labels draw lines with right-to-left text with Raqm, the others without
LAYOUTS = (ImageFont.Layout.BASIC, ImageFont.Layout.RAQM) if features.check('raqm') else (ImageFont.Layout.BASIC,)


def limit(which: int, value: int):
    """Lower the soft limit which to value, never above the hard limit; one that
    cannot be set is told and left."""
    try:
        soft, hard = resource.getrlimit(which)
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)
        resource.setrlimit(which, (value, hard))
    except (ValueError, OSError) as e:
        print(f'Limit {which} not set: {e}', file=sys.stderr)


def characters(path: str, most: int) -> str:
    """A sample of at most most characters the font at path has glyphs for, but
    control characters, surrogates and the paragraph separator, which Raqm
    refuses to lay out."""
    ranges = fonts._glyph_ranges(path)
    every = [code for first, last in zip(*ranges) for code in range(first, last + 1)
             if code >= 0x20 and not 0x7f <= code <= 0x9f and not 0xd800 <= code <= 0xdfff and code != 0x2029] if ranges else []
    step = max(1, len(every) // most)
    return ''.join(chr(code) for code in every[::step][:most]) or 'Ag 0123'


def main(path: str):
    if resource is not None:
        limit(resource.RLIMIT_AS, MEMORY)
        limit(resource.RLIMIT_CPU, SECONDS)
    for (size, most), layout in ((size, layout) for size in SIZES for layout in LAYOUTS):
        font, text = ImageFont.truetype(path, size, layout_engine=layout), characters(path, most)
        for i in range(0, len(text), 40):
            piece = text[i:i + 40]
            left, top, right, bottom = font.getbbox(piece)
            image = Image.new('L', (max(right - min(left, 0), 1) + 2, max(bottom - min(top, 0), 1) + 2), 255)
            ImageDraw.Draw(image).text((-min(left, 0), -min(top, 0)), piece, font=font, fill=0)


if __name__ == '__main__':
    main(sys.argv[1])
