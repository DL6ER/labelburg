"""Fonts of one's own, added in the Settings and kept with the labels. A font
file is untrusted: our parser reads its names, Pillow draws it in a process of
its own (app/font_check.py) before it is kept."""

import hashlib
import logging
import os
import re
import subprocess
import sys

from app.fonts import OWN_REMOVED, font_info

KEPT_REMOVED = 5
MAX_FONTS = 100
EXTENSIONS = ('.ttf', '.otf')
MAX_BYTES = 25 * 1024 * 1024
CHECK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'font_check.py')
CHECK_TIMEOUT = 90
# Kept under the start of the SHA-256 of its content and its type
FILE_NAME = re.compile(r'[0-9a-f]{16}\.(?:ttf|otf)')

NOT_A_FONT = 'This file is no font Labelburg can use, choose a TTF or OTF font'
TOO_LARGE = 'This font file is too large'
THERE_ALREADY = 'This font is there already'
NO_SUCH_FONT = 'This font is not there'
COMMA = 'Labelburg cannot use a font with a comma in its name'
NOT_KEPT = 'The font could not be kept, see the log of the server'
NOT_REMOVED = 'The font could not be removed, see the log of the server'
NOT_RESTORED = 'The font could not be put back, see the log of the server'
TOO_MANY = f'Labelburg keeps {MAX_FONTS} fonts of your own at most, remove one first'


def removed_of(labels: str) -> str:
    return os.path.join(labels, OWN_REMOVED)


def checked(path: str) -> tuple[str, str]:
    """The family and style of the font file at path, ValueError(NOT_A_FONT)
    where its names cannot be read or Pillow cannot draw with it."""
    try:
        family, style, _ = font_info(path)
    except Exception:
        raise ValueError(NOT_A_FONT) from None
    if not family or not style:
        raise ValueError(NOT_A_FONT)
    # A font is named "<family>,<style>"
    if ',' in family or ',' in style:
        raise ValueError(COMMA)
    try:
        drawn = subprocess.run([sys.executable, CHECK, path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, timeout=CHECK_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        logging.getLogger(__name__).warning('The check of a font took too long, more than %s s', CHECK_TIMEOUT)
        raise ValueError(NOT_A_FONT) from None
    told = drawn.stderr.decode('utf-8', 'replace').strip().splitlines()
    if drawn.returncode != 0:
        logging.getLogger(__name__).warning('The check of a font ended with %s: %s', drawn.returncode, told[-1] if told else 'nothing told')
        raise ValueError(NOT_A_FONT)
    for line in told:
        logging.getLogger(__name__).warning('The check of a font: %s', line)
    return family, style



def file_name(content: bytes, filename: str) -> str:
    """The name a font is kept under, of its content and its kind, never of
    the name it was sent with; ValueError(NOT_A_FONT) where that names none."""
    if os.path.splitext(filename or '')[1].lower() not in EXTENSIONS:
        raise ValueError(NOT_A_FONT)
    # OpenType with PostScript outlines starts with OTTO, others are TrueType
    return hashlib.sha256(content).hexdigest()[:16] + ('.otf' if content[:4] == b'OTTO' else '.ttf')


def listed_name(folder: str, requested) -> str | None:
    """The file of the font named requested as the folder lists it, None where
    it lists none of that name: paths are made of what it lists only."""
    try:
        return next((name for name in os.listdir(folder) if name == requested and FILE_NAME.fullmatch(name)), None)
    except OSError:
        return None
