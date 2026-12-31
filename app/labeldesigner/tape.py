"""The tape in a printer and where labels made for another tape go on it."""

import functools
import json
import math
from dataclasses import dataclass, field

from PIL import Image, ImageColor

from . import drivers, sheets
from .drivers.labels import ENDLESS_FORMS, FormFactor
from .label import DEFAULT_CODE_DOTS
from .label_names import (LABELS, MARGIN_SIDES, PRINTED_COLORS, SIZES, configured_margins, label_dpi, label_name, label_printers,
                          label_size_problem)

TAKEN_BY = {label.identifier: label_printers(label) for label in LABELS}
# The models some label size names
_LISTED = set().union(*TAKEN_BY.values())


@dataclass(frozen=True)
class Tape:
    id: str
    assumed: bool
    manual: bool = False
    # What the printer reports where no label size matches, e.g. '40 mm',
    # or the length it measured where it tells no width, e.g. '50 mm long'
    unknown: str = ''
    red_unknown: bool = False
    # The label sizes of the length it measured where it tells no width
    candidates: tuple = ()
    # The model of the printer, for its size of the same paper, see
    # same_paper(). Left out of equality: the tape, not the printer, is compared.
    model: str | None = field(default=None, compare=False)
    # Of a printer told how it finds the labels, the roll as set for it, see
    # diecut.ROLLS, empty while nothing is
    roll: str = field(default='', compare=False)

    @property
    def known(self) -> bool:
        return not self.assumed and self.id in SIZES


def _takes(size_id: str, model) -> bool:
    """Whether a printer takes a label size, any size that has printers if
    no label lists its model, but sheets of labels for office printers."""
    known = bool(model) and model in _LISTED
    return model in TAKEN_BY[size_id] if known else bool(TAKEN_BY[size_id]) and not sheets.is_paper(SIZES[size_id])


def _shown_as_another(size_id: str) -> bool:
    """Whether only models shown as another one take a label size, e.g.
    escpos80-180, the same paper as escpos80."""
    return all(drivers.for_model(m).shown_as.get(m, m) != m for m in TAKEN_BY[size_id])


def takes(model) -> list[str]:
    """The label sizes a printer takes, for the label designer. A printer of
    no known model takes each paper once, by the first size of its name, not
    again as the size of a model shown as another one."""
    known = bool(model) and model in _LISTED
    taken = [s for s in SIZES if _takes(s, model) and (known or not _shown_as_another(s))]
    if known:
        return taken
    # e.g. the Niimbot labels of each printhead, an RD roll of each TD series or
    # the D1 tapes of each LabelManager, the same paper
    first = {}
    for size in taken:
        first.setdefault((drivers.for_label(size), label_name(SIZES[size])), size)
    return list(first.values())


def same_paper(size_id: str | None, model) -> str | None:
    """The label size a printer of the model prints a label made for size_id
    on: the same paper of another model is the same tape, e.g. escpos80-180
    for escpos80 on a 180 dpi ESC/POS printer, see Driver.label_for()."""
    if not model or not isinstance(size_id, str) or size_id not in SIZES:
        return size_id
    return drivers.for_model(model).label_for(size_id, model)


def _red(state: dict) -> bool | None:
    """Whether the roll is a black and red one, None where the printer does
    not tell."""
    # The color of the text on TZe tape is no black and red roll
    if state.get('red_roll') is True or 'red' in (state.get('media_type') or '').lower():
        return True
    # Only the QL-800 series tells whether a roll is black and red
    return None if state.get('red_roll') is None else False


def _reported(state: dict) -> list[str]:
    """The label sizes of the tape a status tells: both 62 and 62red where
    the printer does not tell whether its roll is black and red, every
    width of the length where it tells no width, e.g. a ZPL printer that
    measured its labels."""
    width, length = state.get('media_width'), state.get('media_length') or 0
    if not width and not length:
        return []
    red = _red(state)
    found = [s for s, label in SIZES.items()
             if _takes(s, state.get('model')) and label.tape_size[1] == length
             and (not width or drivers.for_label(s).loads(label, state)) and red in (None, label.color == 1)]
    # Round and square labels of the same size, e.g. of a B1, by what the
    # printer tells
    round_ = 'round' in (state.get('media_type') or '').lower()
    return sorted(found, key=lambda s: (SIZES[s].form_factor == FormFactor.ROUND_DIE_CUT) != round_)


def detect(state: dict, manual: str, default_size: str) -> Tape:
    """The tape in a printer from its status, else the one set by hand. Of a
    printer that measures only the length of its labels, the one set by hand
    of that length, else the only label size of it."""
    model = state.get('model')
    found = None
    unknown = ''
    red_unknown = False
    candidates = ()
    width, length = state.get('media_width'), state.get('media_length') or 0
    if width:
        red = _red(state)
        reported = _reported(state)
        # Tube set by hand of the width a printer tells without its kind, e.g. over IPP
        if manual in SIZES and SIZES[manual].shrinks_to and drivers.for_model(model).tells_no_kind(state) \
                and any(SIZES[s].told_width == SIZES[manual].told_width for s in reported):
            return Tape(manual, assumed=False, manual=True, model=model)
        # Black where the printer does not tell whether its roll has red
        found = next((s for s in reported if red or SIZES[s].color != 1), None)
        red_unknown = bool(found) and red is None
        if not found:
            unknown = f'{width} x {length} mm' if length else f'{width} mm'
    elif length:
        candidates = tuple(_reported(state))
        if manual in candidates:
            return Tape(manual, assumed=False, manual=True, candidates=candidates, model=model)
        if len(candidates) == 1 and not manual:
            found = candidates[0]
        else:
            # One set by hand of another length is for other labels
            unknown, manual = f'{length} mm long', ''
    if found:
        return Tape(found, assumed=False, red_unknown=red_unknown, candidates=candidates, model=model)
    if manual in SIZES:
        return Tape(manual, assumed=False, manual=True, model=model)
    return Tape(assumed_size(model, default_size), assumed=True, unknown=unknown, candidates=candidates, model=model)


def assumed_size(model, default_size: str) -> str:
    """The label size a printer of the model that does not tell its tape is
    assumed to have: the default size as the printer's size of its paper,
    or the first one the printer takes."""
    default_size = same_paper(default_size, model)
    if default_size in SIZES and _takes(default_size, model):
        return default_size
    return next((s for s in SIZES if _takes(s, model)), default_size)


def hand_set(manual: str, model: str) -> str:
    """The tape set by hand if the model prints on it, its size of the same
    paper where it was set for another model, see same_paper(), else none,
    e.g. one set for another printer at the same address. The settings file
    may be edited by hand, anything but text counts as none."""
    manual = same_paper(manual, model)
    if isinstance(manual, str) and manual in SIZES and not label_size_problem(manual, model):
        return manual
    return ''


def _told(state: dict, model: str) -> dict:
    """The status as it tells the tape of a printer of the model. Named for
    the model, the status may be of another printer at the address or tell
    no model, so a tape the model cannot print counts as none, as does any
    tape where the driver does not tell it."""
    return {**state, 'model': model} if drivers.for_model(model).reports_tape else {'model': model}


def in_printer(state: dict, model: str, manual: str, default_size: str) -> Tape:
    """The tape a printer of the model prints on: the one of its status,
    else the one set by hand, else unknown, see _told()."""
    return detect(_told(state, model), hand_set(manual, model), default_size)


def loaded(state: dict, model: str) -> list[str]:
    """The label sizes a printer of the model may have loaded as its status
    tells, see _told() and _reported(). Empty if it tells none."""
    return _reported(_told(state, model))


def _die_cut(size_id: str) -> bool:
    return size_id in SIZES and SIZES[size_id].form_factor not in ENDLESS_FORMS


def _long_along_tape(size_id: str) -> bool:
    # Of a page of several labels, the label designed
    return size_id in SIZES and sheets.piece(SIZES[size_id]).tape_size[1] > sheets.piece(SIZES[size_id]).tape_size[0]


def _runs_along(design: dict) -> bool:
    # Anything but rotated is standard, as the label is rendered
    return (design.get('orientation') != 'rotated') == _long_along_tape(design['label_size'])


def _set_wide(design: dict, wide: bool) -> dict:
    design['orientation'] = 'standard' if wide == _die_cut(design['label_size']) else 'rotated'
    return design


def _set_runs_along(design: dict, along: bool) -> dict:
    design['orientation'] = 'standard' if along == _long_along_tape(design['label_size']) else 'rotated'
    return design


def set_size(design: dict, size_id: str) -> dict:
    """Another label size: die-cut labels start wide, on endless tape the
    text keeps its direction."""
    along = _runs_along(design)
    design['label_size'] = size_id
    if _die_cut(size_id):
        design['cable_flag'] = '0'
        return _set_wide(design, True)
    return _set_runs_along(design, along)


def fits(size_id: str, tape: Tape) -> bool:
    """Whether a label of this size is on the tape as it is: of the same
    size, a black one also on a black and red roll, one for black and red
    where the printer cannot tell whether its roll has red, also one for the
    same paper of another model. On a sheet of labels, or for one, a label
    of the size of one of its labels."""
    if size_id == tape.id:
        return True
    a, b = SIZES.get(size_id), SIZES.get(tape.id)
    if a and b and (sheets.is_paper(a) or sheets.is_paper(b)):
        return a.form_factor == b.form_factor and sheets.same_size(a, b)
    return bool(a and b and a.form_factor == b.form_factor
                and tuple(a.tape_size) == tuple(b.tape_size) and (a.color != 1 or tape.red_unknown))


def _onto_sheet(size_id: str, tape: Tape) -> bool:
    """Whether a label goes on the sheet assumed for an office printer that
    is not told its sheets: one made for anything but a sheet, of no size of
    its sheets."""
    return (not tape.known and sheets.is_paper(SIZES.get(tape.id)) and not sheets.is_paper(SIZES[size_id])
            and same_paper(size_id, tape.model) == size_id)


def moves(size_id: str, tape: Tape) -> bool:
    """Whether a label of this size is put on the tape, where it is not known,
    on the printer's size of the same paper, see same_paper(), on an office
    printer else on its sheet, see _onto_sheet(). One of the size of the
    tape only takes its name, one for black and red keeps it where the
    printer prints it and cannot tell whether its roll has red."""
    if size_id not in SIZES:
        return False
    if not tape.known:
        return same_paper(size_id, tape.model) != size_id or _onto_sheet(size_id, tape)
    return size_id != tape.id and not (tape.red_unknown and fits(size_id, tape) and not label_size_problem(size_id, tape.model))


def placed(size_id: str, tape: Tape) -> bool:
    return tape.known and not fits(size_id, tape)


def one_paper(made, onto) -> bool:
    """Whether a label made for a label size is drawn on another one as large
    as it was made: the same paper of a printer of another resolution. At the
    same resolution it takes the name of the size, see on_tape()."""
    return isinstance(made, str) and isinstance(onto, str) and made in SIZES and onto in SIZES and _one_paper(made, onto)


@functools.lru_cache(maxsize=None)
def _one_paper(made: str, onto: str) -> bool:
    if label_dpi(made, False) == label_dpi(onto, False):
        return False
    a, b = SIZES[made], SIZES[onto]
    # Of a page of several labels, the one designed is as large
    if a.form_factor == b.form_factor and (sheets.same_size(a, b) if sheets.is_paper(a) or sheets.is_paper(b) else
                                           tuple(a.tape_size) == tuple(b.tape_size) and a.pieces[:2] == b.pieces[:2]):
        return True
    return any(same_paper(made, model) == onto for model in TAKEN_BY[onto]) or any(same_paper(onto, model) == made for model in TAKEN_BY[made])


def _margins(design: dict) -> tuple | None:
    """The margins of a label, None where they are not all given as numbers."""
    try:
        return tuple(int(design[f'margin_{side}']) for side in MARGIN_SIDES)
    except (KeyError, TypeError, ValueError):
        return None


def _with_preset(was: dict, placed: dict) -> dict:
    """The label placed on another label size, the margins of a preset
    those of the preset on it, other margins as they are."""
    margins = _margins(was)
    before, after = SIZES.get(was['label_size']), SIZES.get(placed['label_size'])
    if margins is None or before is None or after is None or before is after:
        return placed
    preset = next((name for name, values in configured_margins(before).items() if values == margins), None)
    if preset:
        placed.update((f'margin_{side}', str(margin)) for side, margin in zip(MARGIN_SIDES, configured_margins(after)[preset]))
    return placed


# What a label gives in dots of the label size it is made for, besides the
# size of each line
IN_DOTS = (*(f'margin_{side}' for side in MARGIN_SIDES), 'qrcode_size', 'border_thickness', 'border_roundness', 'border_distance_x',
           'border_distance_y', 'image_text_gap')


def _times(value, ratio: float):
    """A whole number of dots ratio times as many, whole and at least 1; 0
    and what is no such number as it is, refused where it is read."""
    try:
        number = int(value)
        return value if isinstance(value, bool) or number <= 0 else str(max(1, math.floor(number * ratio + .5)))
    except (TypeError, ValueError, OverflowError):
        return value


def in_dots_of(design: dict, onto: str) -> tuple[dict, float]:
    """A label as it is drawn on the label size onto, one_paper() with the one
    it was made for: what it gives in dots in those of onto, and how many of
    them one of its own is. The only place that converts dots, for the
    drawing alone: a label is kept as it was made. Its images and 1D codes
    take the ratio where they are drawn, see SimpleLabel."""
    made = design.get('label_size')
    if not one_paper(made, onto):
        return design, 1.0
    ratio = label_dpi(onto, False) / label_dpi(made, False)
    drawn = {key: _times(value, ratio) if key in IN_DOTS else value for key, value in design.items() if key != 'on_size'}
    drawn['label_size'] = onto
    drawn = _with_preset(design, drawn)
    drawn.setdefault('qrcode_size', _times(DEFAULT_CODE_DOTS, ratio))
    try:
        lines = json.loads(design.get('text') or '[]')
    except (TypeError, ValueError):
        return drawn, ratio
    if isinstance(lines, list):
        drawn['text'] = json.dumps([dict(line, size=_times(line['size'], ratio)) if isinstance(line, dict) and str(line.get('size')).isdigit() else line
                                    for line in lines])
    return drawn, ratio


def on_tape(design: dict, tape: Tape) -> dict:
    """The label placed on the tape, a shallow copy so that images stay
    shared. On the same paper of a printer of another resolution it stays as
    it was made and on_size names the size it is drawn on, see
    in_dots_of()."""
    design = {key: value for key, value in design.items() if key != 'on_size'} if 'on_size' in design else design
    if not moves(design['label_size'], tape):
        return design
    copy = dict(design)
    if _onto_sheet(design['label_size'], tape):
        return set_size(copy, tape.id)
    onto = same_paper(design['label_size'], tape.model) if not tape.known else tape.id
    if tape.known and not fits(design['label_size'], tape):
        copy = set_size(copy, onto)
    elif one_paper(design['label_size'], onto):
        copy['on_size'] = onto
        return copy
    else:
        copy['label_size'] = onto
    return _with_preset(design, copy)


def describe(tape: Tape) -> dict:
    """The tape for the printer status, with where each label size goes."""
    moving = [s for s in SIZES if moves(s, tape)]
    place = {}
    for size_id in moving:
        for orientation in ('standard', 'rotated'):
            # The flag stays None unless placing sets it
            result = on_tape({'label_size': size_id, 'orientation': orientation, 'cable_flag': None}, tape)
            entry = {'label_size': result['label_size'], 'orientation': result['orientation']}
            if result['cable_flag'] is not None:
                entry['cable_flag'] = result['cable_flag']
            if 'on_size' in result:
                entry['on_size'] = result['on_size']
            place[f'{size_id}|{orientation}'] = entry
    return {
        'id': tape.id, 'known': tape.known, 'assumed': tape.assumed, 'manual': tape.manual,
        'unknown': tape.unknown, 'red_unknown': tape.red_unknown, 'candidates': list(tape.candidates), 'roll': tape.roll,
        'fits': [s for s in SIZES if fits(s, tape)], 'moves': moving, 'place': place,
        'printed_colors': PRINTED_COLORS.get(tape.id),
    }


RED = (255, 0, 0)


def in_colors(im: Image.Image, tape_color: str, ink_color: str) -> Image.Image:
    """A preview im shown on tape of tape_color printed in ink_color, both
    #rrggbb, the tape also #rrggbbaa: white is the tape, black the ink, red
    stays red, the shades between them in between. Clear tape is see-through."""
    *tape, opaque = ImageColor.getcolor(tape_color, 'RGBA')
    ink = ImageColor.getrgb(ink_color)[:3]
    im = im.convert('RGB')
    # Of a pixel (r, g, b) of white, black and red, g is the white, r - g the
    # red and 255 - r the black: each channel shown is linear in r and g,
    # premultiplied by the alpha of the tape
    matrix = []
    for c in range(3):
        matrix += [(RED[c] - ink[c]) / 255, (tape[c] * opaque / 255 - RED[c]) / 255, 0, ink[c]]
    shown = im.convert('RGB', tuple(matrix))
    if opaque == 255:
        return shown
    alpha = im.getchannel('G').point(lambda g: round(255 - g * (255 - opaque) / 255))
    return Image.merge('RGBa', (*shown.split(), alpha)).convert('RGBA')
