"""Labels Kept prints through its label webhook: it posts the data of a
thing, container or place as JSON, which fills the blanks of a saved label
of the same names, e.g. [name], [short_code] or [location.name]."""

NOT_JSON = "Send the label as JSON, as Kept's label webhook does"
COPIES_REFUSED = 'copies must be a whole number of at least 1'
TOO_MANY_COPIES = 'Kept asks for more copies than this server prints at once, see PRINT_MAX_COUNT'
# Where it is: the location first, then the places and containers above it
PATH_SEPARATOR = ' / '


def joined(name: str, values: list) -> str | None:
    """A list Kept sends as the text of a blank, e.g. path or own_codes,
    None where it has no text or number."""
    parts = [str(value) for value in values if isinstance(value, (str, int, float)) and not isinstance(value, bool)]
    return (PATH_SEPARATOR if name == 'path' else ', ').join(parts) or None


def copies(value, most: int) -> int:
    """How many Kept asks for, 1 where it names none, at most most."""
    if value is None:
        return 1
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(COPIES_REFUSED)
    if value > most:
        raise ValueError(TOO_MANY_COPIES)
    return value
