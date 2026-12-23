"""Labels Kept prints through its label webhook: it posts the data of a
thing, container or place as JSON, which fills the blanks of a saved label
of the same names, e.g. [name], [short_code] or [location.name]."""

NOT_JSON = "Send the label as JSON, as Kept's label webhook does"
COPIES_REFUSED = 'copies must be a whole number of at least 1'
TOO_MANY_COPIES = 'Kept asks for more copies than one job takes: at most PRINT_MAX_COUNT, or a whole sheet of labels'
# Where it is: the location first, then the places and containers above it
PATH_SEPARATOR = ' / '


def joined(name: str, values: list) -> str | None:
    """A list Kept sends as the text of a blank, e.g. path or own_codes,
    None where it has no text or number."""
    parts = [str(value) for value in values if isinstance(value, (str, int, float)) and not isinstance(value, bool)]
    return (PATH_SEPARATOR if name == 'path' else ', ').join(parts) or None


def copies(value, number: bool) -> int:
    """How many Kept asks for, value as written in the JSON, number where
    it is a number there, not a text such as "2". 1 where it names none."""
    if value is None:
        return 1
    count = float(value) if number else None
    if count is None or not count.is_integer() or count < 1:
        raise ValueError(COPIES_REFUSED)
    return int(count)
