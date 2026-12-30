"""Label sizes in the label designer: their names and which printer models
print them. Each driver (drivers/) has the label sizes of its printers."""

import math

from flask import current_app

from .drivers.labels import Label
from .label import printed_matrix

from . import drivers, sheets
from .drivers import LABELS, MODELS
from .drivers.base import shown

# The label sizes by their id
SIZES = {label.identifier: label for label in LABELS}


def label_of(label_size) -> Label | None:
    """The label size of the id, None for an unknown one, also for an id that
    is no text, e.g. a list in a label edited by hand."""
    return SIZES.get(label_size) if isinstance(label_size, str) else None


def label_name(label: Label) -> str:
    """Name of a label size, made of its size where its driver does not name
    it."""
    driver = drivers.for_label(label.identifier)
    return driver.label_names.get(label.identifier, label.name) if driver else label.name


def label_fits(label: Label, model: str) -> bool:
    """Whether a printer model can print a label size: one of the label
    sizes of its driver that the driver lets it print."""
    driver = drivers.for_model(model)
    return drivers.for_label(label.identifier) is driver and driver.fits(label, model)


def label_palette(label: Label) -> str:
    """The colors a label can show: 'color' on the tapes of the VC-500W,
    'red' (black and red) on black/red/white labels, 'black' on all others."""
    return drivers.for_label(label.identifier).palette(label)


def label_saturation(label: Label) -> float:
    """How much more saturated the colors of a label print than it is made:
    more on the tapes of the VC-500W, which saturates them for its paper, 1
    on all others."""
    return drivers.for_label(label.identifier).saturation(label)


def saturates(label_size) -> bool:
    """Whether printing saturates labels of label_size, e.g., on the tapes of
    the VC-500W."""
    label = label_of(label_size)
    return label is not None and label_saturation(label) != 1


# How the colors of the label sizes print where printing changes them, as
# the values of an SVG feColorMatrix, for the status and the label designer
PRINTED_COLORS = {label.identifier: printed_matrix(factor) for label in LABELS if (factor := label_saturation(label)) != 1}


def prints_dense(label_size) -> bool:
    """Whether a label size is made at high resolution at all, not
    heat-shrink tube: that is for laminated tape (PT-P900 reference, p. 33)."""
    label = label_of(label_size)
    return label is None or label.shrinks_to is None


def label_dpi(label_size: str, high_res: bool) -> int:
    """The resolution labels of a size are made with."""
    driver = drivers.for_label(label_size) or drivers.BROTHER
    label = label_of(label_size)
    if label is None:
        return driver.dpi(high_res)
    return driver.label_dpi(label)[1 if high_res else 0]


def label_printers(label: Label) -> list:
    """Printer models the label designer offers a label size for."""
    if label.identifier in drivers.for_label(label.identifier).hidden_labels:
        return []
    return [model for model in MODELS if label_fits(label, model)]


def label_size_problem(label_size: str, model: str) -> str:
    """Why the printer model cannot print the label size, or an empty string
    if it can. Unknown models are left to the Brother driver."""
    label = label_of(label_size)
    if label is None:
        return f'Unknown label size: {label_size}'
    if model in MODELS and not label_fits(label, model):
        name = shown(model)
        return f"The label size {label_name(label)} cannot be printed on {'an' if name[:1] in tuple('AEIOU') else 'a'} {name}"
    return ''


def label_size_problems() -> list[str]:
    """Every problem of a known label size on a known printer model."""
    return [problem for label in LABELS for model in MODELS
            if (problem := label_size_problem(label.identifier, model))]


def check_label_size(label_size: str, model: str):
    """Raise ValueError if the printer model cannot print the label size."""
    problem = label_size_problem(label_size, model)
    if problem:
        raise ValueError(problem)


def cut_problems() -> list[str]:
    """Every problem of a way of cutting on a known printer model."""
    return [problem for model in MODELS for cut in ('each', 'last', 'none')
            if (problem := drivers.for_model(model).cut_problem(cut, model))]


def check_cut(cut: str, model: str):
    """Raise ValueError if the printer model cannot cut labels this way."""
    problem = drivers.for_model(model).cut_problem(cut, model)
    if problem:
        raise ValueError(problem)


def length_limits(label: Label) -> tuple[float, float, float] | None:
    """The shortest and the longest an endless label of the size is as cut,
    the shortest rounded up to a tenth, and the paper fed before and after
    its print, each, in mm. None where its labels have no length to set:
    die-cut labels and tapes of printers whose labels grow with their
    content."""
    driver = drivers.for_label(label.identifier)
    rules = driver.length_rules(label) if driver else None
    if rules is None:
        return None
    margin, shortest, longest = rules
    return math.ceil((shortest + 2 * margin) * 10) / 10, longest, margin


def label_length_problem(label: Label, length: float) -> str:
    """Why an endless label of the size cannot be length mm long as cut, or
    an empty string if it can."""
    shortest, longest, _ = length_limits(label)
    if length < shortest:
        return f"label_length must be at least {shortest:g} mm on this tape"
    if length > longest:
        return f"label_length must not be longer than {longest:g} mm on this tape"
    return ''


def label_length_problems() -> list[str]:
    """Every message a length of an endless label is refused with."""
    return list(dict.fromkeys(problem for label in LABELS if length_limits(label)
                              for length in (0, math.inf) if (problem := label_length_problem(label, length))))


# The margin presets of the label designer, as parts of the normal margins
MARGIN_PRESETS = {'none': 0, 'tight': .5, 'normal': 1, 'large': 2}
MARGIN_SIDES = ('top', 'bottom', 'left', 'right')


def margin_presets(label: Label, margins: tuple) -> dict[str, tuple]:
    """The margins (top, bottom, left, right) of each preset on a label of
    the size: margins are those of 62 mm wide labels, others get them in
    proportion to their width, of a page of several labels to one of them."""
    scale = sheets.piece(label).dots_printable[0] / SIZES['62'].dots_printable[0]
    return {name: tuple(math.floor(margin * part * scale + .5) for margin in margins) for name, part in MARGIN_PRESETS.items()}


def configured_margins(label: Label) -> dict[str, tuple]:
    """The margin presets on a label of the size, of the margins configured
    for 62 mm wide labels."""
    return margin_presets(label, tuple(current_app.config[f'LABEL_DEFAULT_MARGIN_{side.upper()}'] for side in MARGIN_SIDES))
