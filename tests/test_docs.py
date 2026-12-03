"""What the README and the guides tell users to do is where they look."""
import datetime
import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_no_guide_names_a_page_that_is_gone():
    # The Settings are on the label designer at /labeldesigner/ itself
    files = [os.path.join(ROOT, 'README.md'), os.path.join(ROOT, 'config.py')] + glob.glob(os.path.join(ROOT, 'docs', '*.md'))
    found = []
    for path in files:
        with open(path, encoding='utf-8') as fh:
            found += [(os.path.relpath(path, ROOT), number) for number, line in enumerate(fh, 1) if '/labeldesigner/next' in line]
    assert found == []


def test_every_guide_gives_the_printer_to_continue_a_queue():
    # The route answers 400 without it
    for path in glob.glob(os.path.join(ROOT, 'docs', '*.md')) + [os.path.join(ROOT, 'README.md')]:
        with open(path, encoding='utf-8') as fh:
            text = fh.read()
        assert text.count('/queue/continue`') == text.count('/queue/continue` with `printer`'), path


def test_the_dates_of_the_languages_are_as_labels_print_them():
    # The table of docs/languages.md, as format_date() writes the dates
    from app.labeldesigner.dates import LANGUAGES, format_date
    with open(os.path.join(ROOT, 'docs', 'languages.md'), encoding='utf-8') as fh:
        rows = [line.strip('|\n').strip().split(' | ') for line in fh if line.startswith('| ')][1:]
    when = datetime.date(2026, 3, 7)
    assert [row[0].split(' (')[0] for row in rows] == ['English', *LANGUAGES.values()]
    assert [row[1:] for row in rows] == [[format_date(when, f, language) for f in ('%A, %-d %B %Y', '%B %Y')] for language in ('', *LANGUAGES)]


def _readme_anchors() -> set[str]:
    with open(os.path.join(ROOT, 'README.md'), encoding='utf-8') as fh:
        return {re.sub(r'[^a-z0-9 -]', '', line.lstrip('#').strip().lower()).replace(' ', '-')
                for line in fh if line.startswith('#')}


def test_no_file_sends_readers_into_a_readme_section_that_is_gone():
    # The README is the overview, the details are on the pages in docs/
    files = [os.path.join(ROOT, name) for name in ('docker-compose.yml', 'config.py')] + glob.glob(os.path.join(ROOT, 'docs', '*.md'))
    files += [path for path in glob.glob(os.path.join(ROOT, 'app', '**', '*'), recursive=True)
              if path.endswith(('.py', '.js', '.json', '.html')) and os.path.isfile(path)]
    anchors, found = _readme_anchors(), []
    for path in files:
        with open(path, encoding='utf-8') as fh:
            text = fh.read()
        found += [(os.path.relpath(path, ROOT), 'in the README') for _ in re.findall(r'in the README\b', text)]
        found += [(os.path.relpath(path, ROOT), anchor) for anchor in re.findall(r'README\.md#([a-z0-9-]+)', text) if anchor not in anchors]
    assert found == []


def test_the_website_is_built_when_a_file_the_readme_links_changes():
    # The build stops at a link to a file that is gone, see website/build.py
    with open(os.path.join(ROOT, 'README.md'), encoding='utf-8') as fh:
        targets = {target.split('#')[0].removeprefix('./') for target in re.findall(r'\]\(([^)]+)\)', fh.read())
                   if not target.startswith(('http://', 'https://', '#', 'mailto:'))}
    with open(os.path.join(ROOT, '.github', 'workflows', 'pages.yml'), encoding='utf-8') as fh:
        lists = [[path.strip() for path in m.split(',')] for m in re.findall(r'paths: \[([^\]]*)\]', fh.read())]
    assert len(lists) == 2
    for paths in lists:
        assert [t for t in sorted(targets) if t not in paths and f'{t.split("/")[0]}/**' not in paths] == [], paths
