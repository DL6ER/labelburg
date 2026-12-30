"""Lines with right-to-left text, e.g. Arabic or Hebrew, in the order they
are drawn. The levels come from FriBidi, the library Raqm lays out text
with, so that a line drawn in pieces, e.g. with a fallback font, is in the
same order as one drawn at once."""

import ctypes
import functools
import unicodedata

# The classes of characters that make a line right to left in part
RTL_CLASSES = frozenset(('R', 'AL', 'AN', 'RLE', 'RLO', 'RLI'))
# FriBidi's paragraph directions: from the first strong character, or given
_AUTO, _LTR, _RTL = 0x40, 0x110, 0x111


def _library():
    for name in ('libfribidi.so.0', 'libfribidi.0.dylib', 'libfribidi-0.dll', 'fribidi-0.dll'):
        try:
            library = ctypes.CDLL(name)
            # Before FriBidi 1.0 there are no bracket types
            library.fribidi_get_bracket_types
        except (OSError, AttributeError):
            continue
        library.fribidi_get_bidi_types.argtypes = (ctypes.POINTER(ctypes.c_uint32), ctypes.c_int, ctypes.POINTER(ctypes.c_uint32))
        library.fribidi_get_bidi_types.restype = None
        library.fribidi_get_bracket_types.argtypes = (ctypes.POINTER(ctypes.c_uint32), ctypes.c_int, ctypes.POINTER(ctypes.c_uint32),
                                                      ctypes.POINTER(ctypes.c_uint32))
        library.fribidi_get_bracket_types.restype = None
        library.fribidi_get_par_embedding_levels_ex.argtypes = (ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32), ctypes.c_int,
                                                                ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_int8))
        library.fribidi_get_par_embedding_levels_ex.restype = ctypes.c_int8
        return library
    return None


_FRIBIDI = _library()


def available() -> bool:
    return _FRIBIDI is not None


def has_rtl(text: str) -> bool:
    return any(unicodedata.bidirectional(char) in RTL_CLASSES for char in text)


@functools.lru_cache(maxsize=256)
def direction(text: str) -> str | None:
    """'rtl' or 'ltr', the direction of a line with right-to-left text as
    its first letter sets it, None for a line without."""
    if not available() or not has_rtl(text):
        return None
    return 'rtl' if _levels(text, None)[0] & 1 else 'ltr'


# Bounded, the texts come from the requests. While text is fitted to the
# label, the same lines are measured many times.
@functools.lru_cache(maxsize=256)
def _levels(text: str, base: str | None) -> tuple[int, tuple[int, ...]]:
    """The direction of the line text as a level, 0 or 1, and the level of
    each of its characters, odd right to left. Marks and joiners take that
    of the character before them, so that what is drawn as one stays in
    one piece."""
    size = len(text)
    chars = (ctypes.c_uint32 * size)(*map(ord, text))
    types = (ctypes.c_uint32 * size)()
    brackets = (ctypes.c_uint32 * size)()
    levels = (ctypes.c_int8 * size)()
    paragraph = ctypes.c_uint32({None: _AUTO, 'ltr': _LTR, 'rtl': _RTL}[base])
    _FRIBIDI.fribidi_get_bidi_types(chars, size, types)
    _FRIBIDI.fribidi_get_bracket_types(chars, size, types, brackets)
    if not _FRIBIDI.fribidi_get_par_embedding_levels_ex(types, brackets, size, ctypes.byref(paragraph), levels):
        return 0, (0,) * size
    result = list(levels)
    for i in range(1, size):
        if unicodedata.bidirectional(text[i]) in ('NSM', 'BN'):
            result[i] = result[i - 1]
    return paragraph.value & 1, tuple(result)


@functools.lru_cache(maxsize=256)
def visual(pieces: tuple, base: str) -> tuple:
    """pieces of a line in the direction base, each its text and a value,
    e.g. its font, from left to right as drawn: split where the direction
    changes, each with its own, 'rtl' or 'ltr'."""
    text = ''.join(piece for piece, _ in pieces)
    if not available() or not has_rtl(text):
        return tuple((piece, value, base) for piece, value in pieces)
    _, levels = _levels(text, base)
    split = []
    at = 0
    for piece, value in pieces:
        start = 0
        for end in range(1, len(piece) + 1):
            if end == len(piece) or levels[at + end] != levels[at + start]:
                split.append((piece[start:end], value, levels[at + start]))
                start = end
        at += len(piece)
    # From the highest level to the lowest odd one, each sequence at that
    # level or above is reversed (rule L2 of the algorithm)
    odd = [level for _, _, level in split if level & 1]
    for level in range(max((level for _, _, level in split), default=0), min(odd, default=1) - 1, -1):
        i = 0
        while i < len(split):
            if split[i][2] < level:
                i += 1
                continue
            end = i
            while end < len(split) and split[end][2] >= level:
                end += 1
            split[i:end] = split[i:end][::-1]
            i = end
    return tuple((piece, value, 'rtl' if level & 1 else 'ltr') for piece, value, level in split)
