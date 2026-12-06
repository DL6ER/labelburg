"""A list printed as labels, one for each line, e.g. plant names pasted from
a spreadsheet. The cells of a line, split at tabs, fill the label in order,
a count at its end prints it that many times."""

import csv
import io

# More digits make more labels than any job takes
COUNT_DIGITS = 9

NO_PLACE = 'Add text or a blank to the label to print a list'
NOT_TEXT = 'list must be a text or a list of texts'


class Refused(ValueError):
    """A list refused, not the label it is printed on."""


def too_many(most: int) -> str:
    """The refusal of a list of more than most labels."""
    return f'A list prints at most {most} labels. Split it.'


def _rows(text: str) -> list[list[str]]:
    """The cells of each line, split at tabs. A spreadsheet quotes a cell
    with quotes or line breaks, e.g. "5"" pot": where a cell starts with a
    quote and all read so, they are read as it writes them. Typed, e.g.
    "Best" tomatoes, or a quote left open, a list keeps its quotes."""
    lines = [line.split('\t') for line in text.splitlines()]
    if any(cell.startswith('"') for cells in lines for cell in cells):
        try:
            return list(csv.reader(io.StringIO(text, newline=''), dialect='excel-tab', strict=True))
        except csv.Error:
            # E.g. a quote left open, or a cell longer than any line of a label
            pass
    return lines


def _count_of(cell: str) -> tuple[str, str] | None:
    """The text before a count at the end of cell and the count's digits,
    e.g. "Basil x 20", "Basil x20" or "Basil X 20", else None."""
    rest = cell.rstrip()
    end = len(rest)
    while end and rest[end - 1].isdecimal():
        end -= 1
    if end == len(rest):
        return None
    number, rest = rest[end:], rest[:end].rstrip()
    if rest[-1:] not in ('x', 'X'):
        return None
    name = rest[:-1]
    if not name[-1:].isspace() or name.isspace():
        return None
    return name.rstrip(), number


def _counted(cells: list[str], most: int) -> tuple[list[str], int]:
    """The cells of a line without its count and the count, else 1. Only a
    count in the last cell after a word without digits counts: "M3 x 10",
    "Box 2 x 3" or a cell of "x 5" alone are names, printed once."""
    counted = _count_of(cells[-1])
    digits = counted[1].lstrip('0') if counted else ''
    if not digits or any(char.isdigit() for char in counted[0].split()[-1]):
        return cells, 1
    return cells[:-1] + [counted[0]], int(digits) if len(digits) <= COUNT_DIGITS else most + 1


def parse(text, most: int) -> list[tuple[list[str], int]]:
    """The lines of a list, text or its lines as a JSON body gives them: the
    cells of each and the labels it prints. Empty lines are left out, and
    so are empty cells at the end. Refused for another value, e.g. null,
    and where they print more than most labels."""
    if isinstance(text, list) and all(isinstance(line, str) for line in text):
        text = '\n'.join(text)
    if not isinstance(text, str):
        raise Refused(NOT_TEXT)
    lines, labels = [], 0
    for row in _rows(text):
        cells = [cell.strip() for cell in row]
        while cells and not cells[-1]:
            cells.pop()
        if not cells:
            continue
        cells, count = _counted(cells, most)
        labels += count
        if labels > most:
            raise Refused(too_many(most))
        lines.append((cells, count))
    return lines
