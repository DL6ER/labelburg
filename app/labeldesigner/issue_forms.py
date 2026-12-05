"""The forms for issues on GitHub that the Settings open with what Labelburg
tells filled in, and the version as they tell it."""

from urllib.parse import quote, urlencode

FORM = 'https://github.com/DL6ER/labelburg/issues/new'


def version(build: dict) -> str:
    """The version as the Settings show it under About."""
    parts = [build.get('release'), f"commit {build['commit'][:7]}" if build.get('commit') else '',
             f"built {build['date']}" if build.get('date') else '']
    return ', '.join(part for part in parts if part) or 'A development version'


def form_url(template: str, values: dict) -> str:
    """The form of the template on GitHub with the values filled in."""
    return f'{FORM}?{urlencode({"template": template, **values}, safe="", quote_via=quote)}'
