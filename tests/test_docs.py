"""What the README and the guides tell users to do is where they look."""
import datetime
import functools
import glob
import importlib.util
import os
import re

import pytest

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


def test_the_blank_at_both_ends_of_a_duo_tape_label_is_the_one_it_feeds():
    from app.labeldesigner.drivers.labelmanager import DUO, HEAD_TO_CUTTER_MM
    with open(os.path.join(ROOT, 'docs', 'setup.md'), encoding='utf-8') as fh:
        duo = [line for line in fh if line.startswith('A DYMO LabelWriter 450 Duo ')]
    assert re.findall(r'leaves ([\d.]+) mm blank at both ends', ''.join(duo)) == [f'{HEAD_TO_CUTTER_MM[DUO]:g}']


def _slug(heading: str) -> str:
    """The anchor GitHub gives a heading."""
    return re.sub(r'[^\w -]', '', heading.strip().lower()).replace(' ', '-')


@functools.cache
def _anchors(path: str) -> frozenset[str]:
    """The anchors of the headings of a Markdown file: not in code blocks,
    copies of a heading numbered -1, -2 and so on."""
    anchors, copies, fence = [], {}, None
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            line = line.rstrip('\r\n')
            mark = re.match(r' {0,3}(`{3,}|~{3,})', line)
            if fence:
                if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence) and not line.strip(fence[0] + ' \t'):
                    fence = None
                continue
            if mark:
                fence = mark.group(1)
                continue
            heading = re.match(r' {0,3}#{1,6}(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$', line)
            if heading:
                anchor = _slug(heading.group(1) or '')
                anchors.append(f'{anchor}-{copies[anchor]}' if copies.get(anchor) else anchor)
                copies[anchor] = copies.get(anchor, 0) + 1
    return frozenset(anchors)


def _text_files() -> list[str]:
    files = [os.path.join(ROOT, name) for name in ('README.md', 'docker-compose.yml', 'config.py')] + glob.glob(os.path.join(ROOT, 'docs', '*.md'))
    for folder in ('app', 'tools', 'website', '.github'):
        files += [path for path in glob.glob(os.path.join(ROOT, folder, '**', '*'), recursive=True)
                  if path.endswith(('.py', '.js', '.json', '.html', '.yml', '.md')) and os.path.isfile(path)
                  and f'{os.sep}vendor{os.sep}' not in path]
    return files


def test_every_pointer_to_a_section_of_the_guides_finds_it():
    # The README is the overview, the details are on the pages in docs/
    found = []
    for path in _text_files():
        with open(path, encoding='utf-8') as fh:
            text = fh.read()
        where = os.path.relpath(path, ROOT)
        found += [(where, 'in the README') for _ in re.findall(r'in the README\b', text)]
        # Links with an anchor, relative to the file or the repository
        for target, anchor in re.findall(r'(?:github\.com/DL6ER/labelburg/blob/master/|[(\'"])((?:\.\./)?[\w./-]*\.md)#([\w-]+)', text):
            page = next((p for p in (os.path.join(os.path.dirname(path), target), os.path.join(ROOT, target)) if os.path.isfile(p)), None)
            if page is None or anchor not in _anchors(page):
                found.append((where, f'{target}#{anchor}'))
        # Sections named in words, e.g. 'see "Image tags" in docs/setup.md'
        for name, target in re.findall(r'"([^"\n]+)" in (docs/[\w-]+\.md)', text):
            page = os.path.join(ROOT, target)
            if not os.path.isfile(page) or _slug(name) not in _anchors(page):
                found.append((where, f'{name} in {target}'))
    assert found == []


def _glob_matches(pattern: str, path: str) -> bool:
    """Whether a path filter of GitHub Actions matches path: * within a
    folder, ** across folders."""
    regex = ''.join('.*' if part == '**' else '[^/]*' if part == '*' else re.escape(part)
                    for part in re.split(r'(\*\*|\*)', pattern))
    return re.fullmatch(regex, path) is not None


def test_the_website_is_built_for_a_pull_request_that_changes_a_file_the_readme_links():
    # The build stops at a link to a file that is gone, see website/build.py
    with open(os.path.join(ROOT, 'README.md'), encoding='utf-8') as fh:
        targets = {target.split('#')[0].removeprefix('./') for target in re.findall(r'\]\(([^)]+)\)', fh.read())
                   if not target.startswith(('http://', 'https://', '#', 'mailto:'))}
    with open(os.path.join(ROOT, '.github', 'workflows', 'pages.yml'), encoding='utf-8') as fh:
        paths = [path.strip() for path in re.search(r'pull_request:\s*paths: \[([^\]]*)\]', fh.read()).group(1).split(',')]
    assert [target for target in sorted(targets) if not any(_glob_matches(path, target) for path in paths)] == []


def test_the_website_shows_its_cards_instead_of_the_readme_line_that_says_the_same():
    spec = importlib.util.spec_from_file_location('website_build', os.path.join(ROOT, 'website', 'build.py'))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    with open(os.path.join(ROOT, 'README.md'), encoding='utf-8') as fh:
        readme = fh.read()
    with open(os.path.join(ROOT, 'website', 'template.html'), encoding='utf-8') as fh:
        template = fh.read()
    free = 'Free and open source, forever'
    assert f'{build.NOT_ON_SITE}\n{free}' in readme
    site = build.for_site(readme)
    assert free not in site and build.NOT_ON_SITE not in site
    assert 'Try it without a printer' in site and '\n## Get started' in site
    assert 'class="points"' in template and '100% free' in template


def test_anchors_are_those_github_gives(tmp_path):
    page = tmp_path / 'page.md'
    page.write_text('# Setup\n\n## Host names\n\n```bash\n# Not a heading\n```\n\n## Host names\n\n## Host names ##\n\n'
                    '### `PRINTER_MODEL`\n\n#hashtag\n\n~~~~\n```\n# Still code\n~~~\n## Still code\n~~~~\n\n## After\n', encoding='utf-8')
    assert _anchors(str(page)) == {'setup', 'host-names', 'host-names-1', 'host-names-2', 'printer_model', 'after'}


def test_path_filters_match_as_on_github():
    assert _glob_matches('docs/**', 'docs/sub/page.md') and _glob_matches('docs/*', 'docs/page.md')
    assert not _glob_matches('docs/*', 'docs/sub/page.md') and not _glob_matches('README.md', 'docs/README.md')


def test_the_readme_and_the_guides_link_only_files_that_exist():
    # The website build, which checks the README, is not required for a merge
    missing = []
    for path in [os.path.join(ROOT, 'README.md')] + glob.glob(os.path.join(ROOT, 'docs', '*.md')):
        with open(path, encoding='utf-8') as fh:
            for target in re.findall(r'\]\(([^)\s]+)\)', fh.read()):
                if target.startswith(('http://', 'https://', 'mailto:', '#')):
                    continue
                if not os.path.exists(os.path.join(os.path.dirname(path), target.split('#')[0])):
                    missing.append((os.path.relpath(path, ROOT), target))
    assert missing == []


def test_a_paragraph_marked_is_left_off_the_website_however_the_mark_is_spaced():
    spec = importlib.util.spec_from_file_location('website_build', os.path.join(ROOT, 'website', 'build.py'))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    for mark in ('<!-- not on the website -->', ' <!--  not on the website --> '):
        for end in ('\n', '\r\n'):
            readme = end.join(['Intro.', '', mark, 'Left out.', 'Still left out.', '', 'Shown.', ''])
            assert 'Left out' not in build.for_site(readme) and 'Shown.' in build.for_site(readme)
    with pytest.raises(ValueError):
        build.for_site('Intro.\n\n<!-- not on the website -->\n\nShown.\n')
