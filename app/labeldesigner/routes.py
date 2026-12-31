import io
import os
import re
import math
import uuid
import time
import base64
import secrets
import threading
import contextlib
import datetime
import functools
import concurrent.futures
import dataclasses
from collections import OrderedDict
from io import BytesIO
from typing import BinaryIO, NamedTuple
from . import adding, bp, codes, counters, demos, icons, ipp, own_fonts, paperless, print_list, print_queue, print_store, printer_settings, problem_report, refusals, scan, sheets, tape, unknown
from .refusals import IMAGE_MODE_REFUSED, UNKNOWN_MODEL
from app import get_fonts, labels_folder, own_fonts_folder
from app.hosts import from_another_site
from app.password import configured, mcp_token, password, same, sent as password_sent
from app.fonts import FontNotFound, font_info, sample as font_sample
from config import Default
from PIL import Image
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from . import drivers
from . import kept as kept_labels
from .drivers import DEVICE_PATTERNS, devices, diecut, progress, reach, resolution_problem, transports, usbip
from .drivers.devices import flock_within, look_again
from .printer import (BRIEFLY_BUSY, BUSY, DEMO_NAME, NO_FEED, NOT_SWITCHED_LOGGED, PICTURE_GONE, PICTURE_NOT_MADE, SWITCHED_NOT_KEPT, Drawn, PrinterQueue, clear_demo_pictures, configured_printers, cut_shortest, demo_picture, device_state,
                      demo_epoch, found_devices, found_model, get_ptr_status, is_simulation, last_ptr_status, status_of_printer,
                      switch_off as tell_switch_off, unknown_printers)
from .drivers.labels import ENDLESS_FORMS, FormFactor
from .cable_flag import CABLE_FLAG_REFUSED, cable_diameter, wrap_dots
from .dates import LANGUAGES as DATE_LANGUAGES
from .label import BLANK_TEMPLATE, CODE_PRINT_TYPES, DEFAULT_CODE_DOTS, IMAGE_CONTENTS, MAX_TEXT_LENGTH, SimpleLabel, LabelContent, LabelOrientation, LabelType, TextTooLong, check_blank_choice, check_blank_choices, check_image_position, check_image_size, check_letter_spacing, check_parts_direction, check_parts_order, check_vertical_align, datetime_codes, parse_color, shift_date, DATE_OFFSET, iso_date
from .label_names import (LABELS, MODELS, PRINTED_COLORS, check_cut, label_dpi, label_length_problem, label_name, label_of, label_palette, prints_dense,
                          label_saturation, label_size_problem, length_limits, saturates,
                          MARGIN_SIDES, configured_margins)
from .printer_settings import CUTS
from flask import current_app, g, has_request_context, json, jsonify, redirect, render_template, request, make_response, send_file, url_for
from werkzeug.security import safe_join
from werkzeug.utils import secure_filename
from app.utils import (
    convert_image_to_bw, convert_image_to_grayscale, convert_image_to_red_and_black, fill_first_line_fields,
    pdffile_to_image, imgfile_to_image, image_to_png_bytes, pdf_page_count, selected_pdf_pages, PageSelectionError,
    Look, stronger_contrast
)

# The label size of a request or a saved label that names none, the same for
# the label and the printer
DEFAULT_LABEL_SIZE = '62'

# Image types the repository stores next to the label JSON files
REPO_IMAGE_EXTENSIONS = {
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'image/jpg': '.jpg',
    'image/gif': '.gif',
    'application/pdf': '.pdf'
}
REPO_IMAGE_MIME_TYPES = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.pdf': 'application/pdf'
}


@bp.errorhandler(ValueError)
def handle_value_error(e):
    _log_refused_request('Request', e)
    # A fixed message, the details are in the log
    return jsonify({"error": refusals.message(e, refusals.INVALID_INPUT)}), 400


@bp.before_request
def reject_cross_origin_requests():
    """Refuse state-changing requests that another website sends through the
    browser of a visitor (cross-site request forgery), as the sign-out does,
    see hosts.from_another_site()."""
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return None
    # Android sends what is shared with the installed app from its own share
    # menu, possibly with "Origin: null". It is only kept for the page.
    if request.endpoint == 'labeldesigner.share':
        return None
    if not from_another_site():
        return None
    current_app.logger.warning(f"Rejected cross-origin {request.method} {request.path}: Origin {request.headers.get('Origin')!r}, "
                               f"Sec-Fetch-Site {request.headers.get('Sec-Fetch-Site')!r}")
    return _fail('Cross-origin request rejected', 403)


def open_image(file: FileStorage | BinaryIO, filename: str, dpi: int) -> Image.Image:
    """Open an uploaded or stored image, of a PDF the first page."""
    # Without a page selection the page count is not needed
    if _is_pdf(file, filename):
        return pdffile_to_image(file, dpi, 1)
    return open_images(file, filename, dpi, first_only=True)[0][0]


def _is_pdf(file: FileStorage | BinaryIO, filename: str) -> bool:
    """PDFs are recognized by extension or content."""
    stream = file.stream if isinstance(file, FileStorage) else file
    stream.seek(0)
    return os.path.splitext(filename or '')[1].lower() == '.pdf' or stream.read(5) == b'%PDF-'


def open_images(file: FileStorage | BinaryIO, filename: str, dpi: int, pdf_pages: str = '',
                first_only: bool = False, copies: int = 1, page_count: int | None = None,
                max_count: int | None = None) -> tuple[list[Image.Image], int | None]:
    """Open an uploaded or stored image. PDFs are rendered with the given
    resolution, one image for each page pdf_pages selects (only the first of
    them with first_only), at most max_count labels of copies of them,
    PRINT_MAX_COUNT where it is left out. The second value is the page
    count of a PDF, None for other files; page_count where it was read
    before. Files without extension are left to Pillow to identify."""
    ext = os.path.splitext(filename or '')[1].lower()
    if page_count is not None or _is_pdf(file, filename):
        if page_count is None:
            page_count = pdf_page_count(file)
        pages = selected_pdf_pages(pdf_pages, page_count)
        if first_only:
            pages = pages[:1]
        elif len(pages) * copies > (max_count := max_count or current_app.config['PRINT_MAX_COUNT']):
            # Checked before any page is rendered
            raise PageSelectionError(f"A print job must not have more than {max_count} labels, "
                                     f"{len(pages)} pages and {copies} copies would be {len(pages) * copies}")
        return [pdffile_to_image(file, dpi, page) for page in pages], page_count
    if ext and ext not in {ex for ex, f in Image.registered_extensions().items() if f in Image.OPEN}:
        raise ValueError("Unsupported file type")
    return [imgfile_to_image(file)], None


# What is shared with the installed app from the share menu of a phone
# (share_target in the manifest), kept until the label designer fetches it.
# The page fetches it right away, the limits only matter if it never does.
SHARE_MAX_AGE = 600
SHARE_MAX_ITEMS = 5
_shared: OrderedDict[str, tuple[float, dict]] = OrderedDict()
_shared_lock = threading.Lock()
_URL = re.compile(r'https?://\S+')


@bp.route('/share', methods=['POST'])
def share():
    """Receive a file, link or text from the share menu and open the label
    designer with it: a file becomes the image, a link a QR code, a text the
    label text."""
    item = {}
    file = request.files.get('file')
    if file and file.filename:
        data = file.read()
        if data:
            item = {'name': file.filename, 'type': file.mimetype or 'application/octet-stream',
                    'data': base64.b64encode(data).decode('ascii')}
    if not item:
        # Android puts a shared link into the text, often after a title
        text = request.form.get('text', '').strip()
        url = request.form.get('url', '').strip() or (text if _URL.fullmatch(text) else '')
        if url:
            item = {'url': url}
        elif text:
            item = {'text': text[:MAX_TEXT_LENGTH]}
    if not item:
        return redirect(url_for('.index'), code=303)
    token = secrets.token_urlsafe(16)
    now = time.monotonic()
    with _shared_lock:
        for key in [key for key, (stored, _) in _shared.items() if now - stored > SHARE_MAX_AGE]:
            del _shared[key]
        _shared[token] = (now, item)
        while len(_shared) > SHARE_MAX_ITEMS:
            _shared.popitem(last=False)
    return redirect(url_for('.index', shared=token), code=303)


@bp.route('/share', methods=['GET'])
def shared():
    """Hand what was shared to the label designer, once."""
    token = request.args.get('token', '')
    with _shared_lock:
        stored = _shared.pop(token, None)
    if stored is None or time.monotonic() - stored[0] > SHARE_MAX_AGE:
        return make_response(jsonify({'message': 'The shared content is no longer available, share it again.'}), 404)
    return jsonify(stored[1])


def _asset_version() -> int:
    """Changes when a script or a style sheet of the label designer changes,
    so browsers load the new files and cache them otherwise."""
    static = os.path.join(current_app.root_path, 'static', 'designer')
    return int(max(os.path.getmtime(os.path.join(static, name)) for name in os.listdir(static) if name.endswith(('.js', '.css'))))


@bp.route('/')
def index():
    """The label designer: the editor, the templates, the printed labels and
    the settings. It uses the API below."""
    return render_template('designer.html', config=_designer_config(), version=_asset_version())


def _designer_config() -> dict:
    """What the pages of the label designer are given: label sizes, fonts,
    the defaults of new labels and what each printer model offers."""
    fonts = get_fonts()
    # Of a roll with several labels to a page, the page is shown and one of
    # its labels (piece) designed
    label_sizes = [
        {'id': label.identifier, 'name': label_name(label), 'form': label.form_factor.name.lower(),
         'tape': list(label.tape_size), 'dots': list(label.dots_printable), 'red': label.color == 1,
         'pieces': list(label.pieces), 'piece': list(sheets.piece(label).tape_size),
         'palette': label_palette(label), 'printed_colors': PRINTED_COLORS.get(label.identifier), 'models': tape.TAKEN_BY[label.identifier],
         'dpi': list(drivers.for_label(label.identifier).label_dpi(label)),
         # The shortest and longest endless label as cut, None without a length to set
         'length': list(limits[:2]) if (limits := length_limits(label)) else None,
         'margins': {name: list(margins) for name, margins in configured_margins(label).items()},
         **({'sheet': sheet} if (sheet := _sheet_shown(label)) else {})}
        for label in LABELS
    ]
    return {
        'base': url_for('.index').rstrip('/'),
        # Instances below one host, e.g. served below different paths
        # behind a reverse proxy, keep what they store in the browser
        # apart. The one at the root keeps the names it always had.
        'storage_prefix': f'{request.script_root}/' if request.script_root else '',
        # Whether the MCP endpoint asks for MCP_TOKEN, never the token itself
        'mcp_token': bool(mcp_token(current_app)),
        # Whether LABELBURG_PASSWORD is set, never the password itself, and
        # where a request refused without it signs in again
        'password': bool(password(current_app)),
        'signin': url_for('password.signin'),
        'signout': url_for('password.signout'),
        # The font menu: families, the weight, width and slant of each style
        'font_families': fonts.families(),
        'default_font': ','.join(fonts.get_default_font()),
        'label_sizes': label_sizes,
        'default_label_size': current_app.config['LABEL_DEFAULT_SIZE'],
        # The sizes taken without a known printer
        'takes': tape.takes(None),
        # New labels start with them
        'defaults': {
            'orientation': current_app.config['LABEL_DEFAULT_ORIENTATION'],
            'font_size': current_app.config['LABEL_DEFAULT_FONT_SIZE'],
            'line_spacing': current_app.config['LABEL_DEFAULT_LINE_SPACING'],
            'qrcode_size': current_app.config['LABEL_DEFAULT_QR_SIZE'],
            'image_mode': current_app.config['IMAGE_DEFAULT_MODE'],
            'image_bw_threshold': current_app.config['IMAGE_DEFAULT_BW_THRESHOLD'],
        },
        # What the label designer offers for each printer model
        'models': {model: drivers.for_model(model).capabilities(model) for model in MODELS},
        # The kinds of codes, as /api/barcodes lists them
        'codes': _code_kinds(),
        'datetime_codes': datetime_codes(),
        # Kept on the server for every browser, see /api/settings/labels
        'label_settings': _label_settings(),
        'date_formats': list(printer_settings.DATE_FORMATS),
        # How a printer told so finds its labels, by the words of its roll
        'rolls': [[sensing, roll] for sensing, roll in diecut.ROLLS.items()],
        # Each named in itself, English is the empty one
        'date_languages': [['', 'English'], *map(list, DATE_LANGUAGES.items())],
    }


def _sheet_shown(label) -> dict | None:
    """Of a sheet of labels for office printers, what the label designer
    shows of it: its page, its labels in mm as filled, the radius of their
    corners, the page it is listed under, and its names in a line and in the
    printer chip. None for other label sizes."""
    if not sheets.is_paper(label):
        return None
    layout = drivers.ipp.catalog.of(label.identifier)
    size, boxes = sheets.boxes(label, False)
    return {'size': list(size), 'labels': [[round(v, 2) for v in box] for box in boxes], 'corner': label.grid.corner,
            'page': drivers.ipp.catalog.PAGE_NAMES[layout.page], 'short': drivers.ipp.catalog.short(layout), 'chip': layout.products[0]}


# --- Label repository utilities and API -------------------------------------------------
def _get_repo_dir():
    repo = _repo_dir_name()
    os.makedirs(repo, exist_ok=True)
    return repo


def _repo_dir_name() -> str:
    # default to a folder inside the app root
    return labels_folder(current_app)


def _remove_repo_images(repo: str, base: str, keep: str | None = None):
    """Remove the image files stored for the label named base, except keep."""
    for ext in set(REPO_IMAGE_EXTENSIONS.values()):
        if base + '_image' + ext == keep:
            continue
        path = os.path.join(repo, base + '_image' + ext)
        if os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                current_app.logger.exception(f'Failed to remove associated image {path}')


def _repo_path(repo: str, name: str) -> str:
    """Path of a file in the label repository. The callers sanitize the
    names, this makes sure that no path leaves the repository anyway."""
    path = safe_join(repo, name)
    if path is None:
        raise ValueError(f'Invalid file name: {name}')
    return path


def _stage_file(directory: str, content: bytes) -> str:
    """Write content to a new hidden file with a unique name in directory, so
    that concurrent saves do not write into the same temporary file."""
    tmp_path = os.path.join(directory, f'.{uuid.uuid4().hex}.tmp')
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(content)
    except BaseException:
        os.remove(tmp_path)
        raise
    return tmp_path


try:
    import fcntl
except ImportError:
    # Windows: one process
    fcntl = None


# Labels are put in place one after the other, so that a new one is not
# saved under a name that another request has just taken
_SAVING = threading.Lock()
# One change of when a printer switches off at a time, told and kept alike,
# by its lock key, see _one_switch_off()
_switching: dict[str, threading.Lock] = {}
# Seconds to wait for another request putting labels in place, e.g. one held
# up on a slow network share
SAVE_LOCK_TIMEOUT = 10


# The status of a print the printer did not do, e.g. it reports an error,
# does not answer or is busy with another job: the same request may succeed
# later. A request that is refused, e.g. for an unknown label size, gets 400.
PRINTER_FAILED = 503


class LabelsBusy(Exception):
    """Labels were put in place by another request for longer than
    SAVE_LOCK_TIMEOUT."""


def _fail(message: str, status: int):
    """The answer to a request that was refused or failed."""
    return make_response(jsonify({'success': False, 'message': message}), status)


def _busy():
    return _fail('Another label is being saved, try again', 503)


# Told once where the folder of the labels cannot be locked
_told_unlockable = False


def _lock_folder(folder: str, deadline: float, shared: bool = False) -> int | None:
    """The folder of the labels opened and locked, shared with other readers
    if shared, waiting until deadline, else LabelsBusy. None where it cannot
    be locked, e.g. on some network shares."""
    global _told_unlockable
    if fcntl is None:
        return None
    fd = None
    try:
        fd = os.open(folder, os.O_RDONLY)
        locked = flock_within(fd, max(deadline - time.monotonic(), 0), shared)
    except OSError as e:
        if fd is not None:
            os.close(fd)
        if not _told_unlockable:
            _told_unlockable = True
            current_app.logger.warning(f'Cannot lock the folder of the labels, saving waits for saves of this process only: {e}')
        return None
    if not locked:
        os.close(fd)
        raise LabelsBusy()
    return fd


@contextlib.contextmanager
def _saving(folder: str):
    """One label put in place at a time: in threads by a lock, in processes
    of the server, e.g. workers of gunicorn, by locking the folder of the
    labels, where it can be locked. Raises LabelsBusy where others take
    longer than SAVE_LOCK_TIMEOUT in all."""
    deadline = time.monotonic() + SAVE_LOCK_TIMEOUT
    if not _SAVING.acquire(timeout=SAVE_LOCK_TIMEOUT):
        raise LabelsBusy()
    try:
        fd = _lock_folder(folder, deadline)
        try:
            yield
        finally:
            if fd is not None:
                os.close(fd)
    finally:
        _SAVING.release()


@contextlib.contextmanager
def _reading(folder: str):
    """A label and its image read as they were saved together: not while
    one is put in place, alongside other readers. Raises LabelsBusy where a
    save takes longer than SAVE_LOCK_TIMEOUT."""
    fd = _lock_folder(folder, time.monotonic() + SAVE_LOCK_TIMEOUT, shared=True)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)


def _write_atomically(path: str, content: bytes):
    """Write a file so that it either has the old or the new content, also
    when writing fails part way through (e.g. disk full). The caller holds
    _saving()."""
    tmp_path = _stage_file(os.path.dirname(path), content)
    try:
        os.replace(tmp_path, path)
    except BaseException:
        os.remove(tmp_path)
        raise


def _write_new(path: str, content: bytes):
    """Write a file that does not exist yet, FileExistsError if it does, also
    when another request writes it at the same time. The written content is
    given the name in one step, so the file is never seen empty or half
    written: as a hard link, which also another process cannot take at the
    same time, else, e.g. on some network shares, after looking that there
    is none while no other save of this server puts one in place: the
    caller holds _saving()."""
    tmp_path = _stage_file(os.path.dirname(path), content)
    try:
        try:
            os.link(tmp_path, path)
        except FileExistsError:
            raise
        except OSError:
            if os.path.lexists(path):
                raise FileExistsError(path) from None
            os.replace(tmp_path, path)
            return
    except BaseException:
        os.remove(tmp_path)
        raise
    # The label is saved, a hidden copy left over does not change that
    try:
        os.remove(tmp_path)
    except OSError as e:
        current_app.logger.warning(f'Staged file {tmp_path} not removed: {e}')


class _Written(str):
    """A number of a JSON body as it is written, e.g. 2.50."""


def _as_numbers(value):
    """value of a JSON body read with _Written, its numbers as numbers."""
    if isinstance(value, _Written):
        return json.loads(value)
    if isinstance(value, dict):
        return {key: _as_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_as_numbers(item) for item in value]
    return value


def _defaults_written(fields):
    """The settings of blanks of a JSON body, their defaults and choices as
    they are written, all other numbers as numbers."""
    if not isinstance(fields, dict):
        return _as_numbers(fields)
    return {name: {key: value if key in ('default', 'choices') else _as_numbers(value) for key, value in field.items()} if isinstance(field, dict) else _as_numbers(field)
            for name, field in fields.items()}


def _json_body() -> dict:
    """The JSON body of the request as object, else empty. Read once. The
    values of blanks, their defaults and choices keep their numbers as they
    are written, e.g. 2.50, all other numbers are numbers."""
    body = request.environ.get('labeldesigner.json_body')
    if body is None:
        data = None
        # Files are uploaded as a form, read once by it, never as JSON
        if request.mimetype != 'multipart/form-data':
            try:
                data = json.loads(request.get_data(cache=True), parse_int=_Written, parse_float=_Written)
                # As written, for the fields that fill blanks, e.g. 2.50
                request.environ['labeldesigner.json_written'] = data
                if isinstance(data, dict):
                    data = {key: value if key == 'blanks' else _defaults_written(value) if key == 'fields' else _as_numbers(value)
                            for key, value in data.items()}
                request.environ['labeldesigner.json_object'] = isinstance(data, dict)
            except (ValueError, RecursionError):
                # Also a number of more digits than Python takes, or nested
                # deeper than it reads
                data = None
        body = request.environ['labeldesigner.json_body'] = data if isinstance(data, dict) else {}
    return body


@bp.route('/api/repository/list', methods=['GET'])
def repo_list():
    repo = _get_repo_dir()
    files = []
    for name in sorted(os.listdir(repo)):
        if name.startswith('.') or not name.lower().endswith('.json'):
            continue
        path = os.path.join(repo, name)
        # Read label metadata, a single broken file must not break the list
        try:
            stat = os.stat(path)
            with open(path, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            current_app.logger.warning(f'Skipping unreadable repository file {name}: {e}')
            continue
        if not isinstance(data, dict):
            current_app.logger.warning(f'Skipping repository file {name}: not a label')
            continue
        entry = {'name': name, 'mtime': int(stat.st_mtime), 'size': stat.st_size}
        # Tags written by hand may be anything, those that are no list of
        # texts are left out
        try:
            entry['tags'] = _tags(data.get('tags', []))
        except ValueError:
            entry['tags'] = []
        # The name the label was saved under, the file name lacks e.g. umlauts
        if isinstance(data.get('title'), str) and data['title'].strip():
            entry['title'] = data['title'].strip()
        # Parse label size (support both snake_case and legacy camelCase)
        label_size = stored_label_size(data.get('label_size') or data.get('labelSize'))
        entry['label_size_id'] = label_size
        entry['label_size'] = _label_size_name(label_size)
        files.append(entry)
    return {'files': files}


# Tags of a saved label: words or a few words each, a handful per label,
# as refusals.TAGS_LIMIT says
MAX_TAGS = 20
MAX_TAG_LENGTH = 40


def _tags(value) -> list[str]:
    """The tags of a saved label, from a list or from text with commas
    between them: trimmed, without empty ones, each once whatever its case,
    in the order given. Their case is compared as the label designer does
    (lower(), toLowerCase())."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
        raise ValueError(refusals.TAGS_MESSAGE)
    # The label designer cannot show a tag with a comma
    value = (part for text in value for part in text.split(','))
    tags, seen = [], set()
    for tag in (' '.join(tag.split()) for tag in value):
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
            if len(tags) > MAX_TAGS:
                break
    if len(tags) > MAX_TAGS or any(len(tag) > MAX_TAG_LENGTH for tag in tags):
        raise ValueError(refusals.TAGS_LIMIT)
    return tags


def _stored_tags(path: str) -> dict:
    """{'tags': [...]} of the label saved at path, empty for none."""
    try:
        tags = _tags((_stored_label(path) or {}).get('tags'))
    except ValueError:
        tags = []
    return {'tags': tags} if tags else {}


def _stored_label(path: str) -> dict | None:
    """The label saved at path as written, None where there is none."""
    try:
        with open(path, encoding='utf-8') as fh:
            stored = json.load(fh)
    except (OSError, ValueError):
        return None
    return stored if isinstance(stored, dict) else None


def _saved_label_of(repo: str, name: str) -> tuple[str, dict] | None:
    """The file name and the label saved under name, None where none is."""
    try:
        path = _saved_path(repo, name)
    except (FileNotFoundError, ValueError):
        return None
    stored = _stored_label(path)
    return (os.path.basename(path), stored) if stored is not None else None


def _write_counters(repo: str, every: dict):
    """Keep the next values of the continuing counters of the saved labels,
    see counters.py. The caller holds _saving()."""
    kept = {name: values for name, values in every.items() if values}
    _write_atomically(os.path.join(repo, counters.COUNTERS_FILE), json.dumps(kept, ensure_ascii=False, indent=2).encode('utf-8'))


def _used(every: dict, filename: str, stored: dict | None) -> dict:
    """The next values kept for the label saved in filename of the counters
    the label stored has."""
    used = counters.keys(stored)
    return {key: value for key, value in every.get(filename, {}).items() if key in used}


def _kept_for(repo: str, filename: str, data: dict | None, removed: bool = False, restored: bool = False):
    """Keep the next values of the label in filename for the counters data has,
    none for none: put aside for Undo where it was removed, taken back where it
    is restored; the caller holds _saving() and saved or removed the label."""
    try:
        every = counters.read(repo)
        before, aside = json.dumps(every, sort_keys=True), counters.REMOVED + filename
        if removed:
            every[aside] = every.pop(filename, {})
        else:
            if restored and aside in every:
                every[filename] = every[aside]
            every.pop(aside, None)
            every[filename] = _used(every, filename, data)
        every = {name: values for name, values in every.items() if values}
        if json.dumps(every, sort_keys=True) != before:
            _write_counters(repo, every)
    except (OSError, ValueError) as e:
        current_app.logger.warning('The counters of %s could not be kept: %s', filename, e)


def _changing_counters(name: str, change):
    """change(kept, used) on the next values of the label saved under name and
    the counters it has, written back where changed: what change returns, None
    without it."""
    repo = _get_repo_dir()
    try:
        with _saving(repo):
            saved = _saved_label_of(repo, name)
            if saved is None:
                return None
            (filename, stored), every = saved, counters.read(repo)
            kept = _used(every, filename, stored)
            before = dict(kept)
            result = change(kept, counters.keys(stored))
            if kept != before:
                every[filename] = kept
                _write_counters(repo, every)
            return result
    except LabelsBusy:
        raise ValueError(counters.BUSY) from None


def _counter_starts(name: str | None, data: dict, stored: dict | None = None) -> dict | None:
    """Where the continuing counters of data start in a print of the saved
    label name now, or of stored as read with its name; None without them."""
    wanted = counters.keys(data)
    name = stored.get('name') if stored is not None else name
    if not name or not wanted:
        return None
    repo = _get_repo_dir()
    try:
        with _reading(repo):
            saved = (name, stored) if stored is not None else _saved_label_of(repo, name)
            every = counters.read(repo) if saved else {}
    except LabelsBusy:
        raise ValueError(counters.BUSY) from None
    if saved is None:
        return None
    filename, stored = saved
    used = counters.keys(stored)
    return counters.starts(every.get(filename, {}), [key for key in wanted if key in used]) or None


def _printed_counters(given, data: dict) -> dict | None:
    """The starts of the continuing counters of data as given (JSON), e.g., of a
    label printed before, those it has; ValueError for one that is none."""
    if not given:
        return None
    given = json.loads(given) if isinstance(given, str) else given
    if not isinstance(given, dict):
        raise ValueError(counters.NO_SUCH_COUNTER)
    used = counters.keys(data)
    return {key: counters.next_value(key, value) for key, value in given.items() if key in used} or None


class _Taken:
    """The numbers a job of count labels takes of the continuing counters of
    the saved label name, given back where it is not queued."""

    def __init__(self, name: str | None, count: int):
        self.name, self.count, self.started = name, count, None

    def take(self, data: dict, needed=()) -> dict | None:
        """The starts for data, ValueError(counters.GONE) where the saved label
        no longer has a counter needed."""
        # One that is none takes no numbers of the others
        counters.check(data)
        wanted = counters.keys(data)
        if self.name and wanted:
            def take(kept, used):
                if any(key not in used for key in needed):
                    raise ValueError(counters.GONE)
                started = counters.starts(kept, [key for key in wanted if key in used])
                kept.update(counters.advanced(started, self.count))
                return started or None
            self.started = _changing_counters(self.name, take)
        if needed and not self.started:
            raise ValueError(counters.GONE)
        return self.started

    def give_back(self):
        """For each counter no other job went on from since."""
        started, self.started = self.started, None
        if not started:
            return
        after = counters.advanced(started, self.count)

        def give_back(kept, used):
            kept.update({key: start for key, start in started.items() if key in used and kept.get(key) == after[key]})
        try:
            _changing_counters(self.name, give_back)
        except (ValueError, OSError):
            current_app.logger.warning('The counters of %s could not be given back', self.name)


def stored_label_size(value):
    """A label size as the labels name it. JSON clients may send a whole
    number, e.g. 62 for "62", labels saved like that before are read the same."""
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value


def _label_size_name(label_size: str | None) -> str | None:
    """The readable name of a label size, e.g. "62 mm endless (DK-22205 / DK-2205)"."""
    if not label_size:
        return None
    label = label_of(label_size)
    return label_name(label) if label is not None else str(label_size)


@bp.route('/api/repository/save', methods=['POST'])
def repo_save():
    # Expect JSON payload, values of blanks and their defaults as they are
    # written, e.g. 2.50
    data = dict(_json_body())
    if not request.environ.get('labeldesigner.json_object'):
        return _fail('No JSON payload provided', 400)
    # The name as for printing, previewing and removing: of the address,
    # else of the body
    name = _requested_name()
    if not name:
        return _fail('No name provided', 400)
    # Checked as when the label is printed, which would refuse them. Blanks
    # and their settings sent as JSON text are saved as objects.
    try:
        for key, parse in (('blanks', _blank_values), ('fields', _blank_fields)):
            if key in data:
                value = parse(data[key])
                if value:
                    data[key] = value
                else:
                    del data[key]
        # A value saved for a choice blank is one of its choices
        for blank, value in data.get('blanks', {}).items():
            check_blank_choice(blank, data.get('fields', {}).get(blank, {}), value)
        # A label saved again without tags keeps those it had
        tags_given = 'tags' in data
        if tags_given:
            data['tags'] = _tags(data['tags'])
            if not data['tags']:
                del data['tags']
        _image_text_gap(data.get('image_text_gap'))
        _text_fit(data)
        counters.check({**data, 'text': data.get('fontSettingsPerLine', data.get('text', []))})
        cut = _cutting(data.get)[0]
        _flag(data, 'text_wrap')
        _flag(data, 'mirror')
        _flag(data, 'table')
        check_image_position(data.get('image_position'))
        check_parts_order(data.get('parts_order'))
        check_parts_direction(data.get('parts_direction'))
        check_vertical_align(data.get('vertical_align'))
        check_image_mode(data.get('image_mode'))
        if 'image_colors' in data:
            data['image_colors'] = check_image_colors(data['image_colors'])
        # Kept as it was made, whatever tape it is drawn on
        data.pop('on_size', None)
        if 'label_size' in data:
            data['label_size'] = stored_label_size(data['label_size'])
            if label_of(data['label_size']) is None:
                raise ValueError('Unknown label_size')
            for model in tape.TAKEN_BY[data['label_size']]:
                check_cut(cut, model)
        # Without one it prints on the loaded tape, unknown here, or on
        # LABEL_DEFAULT_SIZE; checked as on 62 where that names no label size
        default = current_app.config['LABEL_DEFAULT_SIZE']
        size = tape.SIZES.get(data.get('label_size', default)) or tape.SIZES[DEFAULT_LABEL_SIZE]
        _printed_length(_label_length(data.get('label_length')), size, _cable_flag(data, size.form_factor))
        check_code_correction(check_code_type(data.get('barcode_type')), data.get('qrcode_correction'))
    except ValueError as e:
        return _refused('Saving the label', e, refusals.INVALID_INPUT)
    filename = _label_file_name(name)
    if not filename:
        return _fail('Invalid name', 400)
    # The name kept with it is the one it is saved under
    data['name'] = filename
    repo = _get_repo_dir()
    # A label saved under the name is replaced, unless replace is false
    # Read like the other flags, e.g., true, false, 1 or 0, in the address
    # before the body
    # Set for each printer and given with each print, never saved
    data.pop('leaves_first', None)
    # Kept by the server as the label prints, see counters.py; a label of
    # another one saved under its name starts them over
    data.pop('counters', None)
    flags = {}
    for flag, default in (('replace', 1), ('new_counters', 0), ('restore_counters', 0)):
        data.pop(flag, None)
        try:
            flags[flag] = _whole_or(_requested(flag), default)
        except (TypeError, ValueError):
            flags[flag] = None
        if flags[flag] not in (0, 1):
            return _fail(f'{flag} must be true or false', 400)
    replace, new_counters, restore_counters = (flags[flag] == 1 for flag in ('replace', 'new_counters', 'restore_counters'))

    # Accept JSON image payloads that include raw base64 image data in
    # fields `image_data` (base64 string), `image_mime` and optional
    # `image_name` so clients can submit images using pure JSON payloads.
    # Decode before touching the stored files, so a broken payload does not
    # destroy the existing image.
    image_bytes = None
    img_b64 = data.get('image_data')
    if isinstance(img_b64, str) and len(img_b64) > 0:
        try:
            image_bytes = base64.b64decode(img_b64)
        except ValueError:
            return _fail('Invalid image data', 400)

    try:
        # Extract text properties. The label designer sends them as JSON string
        # in fontSettingsPerLine, API clients may send text as list or string.
        text = data.get('fontSettingsPerLine', data.get('text', []))
        if isinstance(text, str):
            text = json.loads(text)
        data['text'] = text

        # The image file is always named after the label, a name chosen by
        # the client could overwrite or refer to images of other labels
        base = os.path.splitext(filename)[0]
        own_images = {base + '_image' + ext for ext in REPO_IMAGE_EXTENSIONS.values()}
        image_name = None
        if image_bytes is not None:
            ext = REPO_IMAGE_EXTENSIONS.get(data.get('image_mime', 'image/png'), '.png')
            image_name = base + '_image' + ext
            data['image'] = image_name
        elif not isinstance(data.get('image'), str) or data['image'] not in own_images:
            data.pop('image', None)

        # Remove raw image data from JSON before saving, redundant information
        # about zeroth line font settings and marks of blanks, which are for
        # previews only
        for key in ('image_data', 'font_size', 'font_inverted', 'font', 'font_align', 'font_checkbox', 'font_color',
                    'line_spacing', 'fontSettingsPerLine', 'mark_blanks'):
            data.pop(key, None)

        # Finally, save the JSON file. The new image is written beforehand but
        # only put in place once the label was saved, and images stored with
        # another file type before are removed after that.
        staged_image = _stage_file(repo, image_bytes) if image_bytes is not None else None
        try:
            # The label, its image and removing images of before, while no
            # other save or removal of a label is under way
            with _saving(repo):
                if replace and not tags_given:
                    data.update(_stored_tags(_repo_path(repo, filename)))
                write = _write_atomically if replace else _write_new
                write(_repo_path(repo, filename), json.dumps(data, ensure_ascii=False, indent=2, default=str).encode('utf-8'))
                if staged_image is not None:
                    os.replace(staged_image, _repo_path(repo, image_name))
                    staged_image = None
                # Images of before the label no longer shows go, e.g. one
                # removed in the label designer
                _remove_repo_images(repo, base, keep=data.get('image'))
                _kept_for(repo, filename, data if replace and not new_counters else None, restored=restore_counters)
        finally:
            if staged_image is not None:
                os.remove(staged_image)
    except FileExistsError:
        return _fail('A label is saved under this name already', 409)
    except LabelsBusy:
        return _busy()
    except Exception as e:
        current_app.logger.exception(e)
        return _fail('Failed to save file', 500)
    return {'success': True, 'name': filename}


@bp.route('/api/repository/counter', methods=['GET', 'POST'])
def repo_counter():
    """The next values of the continuing counters of a saved label (GET), or
    set one (POST), see counters.py: counter names it by "<start>:<step>",
    next is the value."""
    name = _requested_name()
    if not name:
        return _fail('No name provided', 400)
    if request.method == 'GET':
        repo = _get_repo_dir()
        try:
            with _reading(repo):
                saved = _saved_label_of(repo, name)
                every = counters.read(repo)
        except LabelsBusy:
            return _busy()
        except ValueError as e:
            return _refused('Reading the counters', e, refusals.INVALID_INPUT)
        if saved is None:
            return _fail('Not found', 404)
        return {'success': True, 'counters': _used(every, *saved)}
    try:
        key = counters.checked_key(_requested('counter'))
        given = _requested('next')
        value = counters.next_value(key, '' if given is None else given)
    except ValueError as e:
        return _refused('Setting the counter', e, refusals.INVALID_INPUT)

    def set_next(kept, used):
        if key not in used:
            return False
        kept[key] = value
        return dict(kept)
    try:
        changed = _changing_counters(name, set_next)
    except ValueError as e:
        if str(e) == counters.BUSY:
            return _busy()
        return _refused('Setting the counter', e, refusals.INVALID_INPUT)
    if changed is None:
        return _fail('Not found', 404)
    if changed is False:
        return _fail(counters.NOT_IN_LABEL, 400)
    return {'success': True, 'counters': changed}


@bp.route('/api/repository/tags', methods=['POST'])
def repo_tags():
    """Change the tags of a saved label, the rest stays as saved."""
    filename = secure_filename(_requested_name() or '')
    if not filename:
        return _fail('No name specified', 400)
    try:
        if 'tags' not in _json_body() and 'tags' not in _address_or_form():
            raise ValueError(refusals.TAGS_MISSING)
        tags = _tags(_requested('tags'))
    except ValueError as e:
        return _refused('Changing the tags', e, refusals.INVALID_INPUT)
    repo = _get_repo_dir()
    path = _repo_path(repo, filename)
    try:
        with _saving(repo):
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
            data.pop('tags', None)
            if tags:
                data['tags'] = tags
            _write_atomically(path, json.dumps(data, ensure_ascii=False, indent=2, default=str).encode('utf-8'))
    except FileNotFoundError:
        return _fail('Not found', 404)
    except LabelsBusy:
        return _busy()
    return jsonify({'success': True, 'tags': tags})


@bp.route('/api/repository/load', methods=['GET'])
def repo_load():
    name = _requested_name()
    if not name:
        return _fail('No name specified', 400)
    repo = _get_repo_dir()
    try:
        # Not while one is put in place, its image may not be there yet
        with _reading(repo):
            return _label_for_designer(_read_saved(repo, name), repo)
    except FileNotFoundError:
        return _fail('Not found', 404)
    except LabelsBusy:
        return _busy()
    except Exception as e:
        current_app.logger.exception(e)
        return _fail('Failed to load file', 500)


def _label_file_name(name: str) -> str:
    """The file a label saved under name is saved in, e.g. Frozen_on.json for
    Frozen on, empty for a name that leaves none, e.g. '..'."""
    filename = secure_filename(name)
    if filename and not filename.lower().endswith('.json'):
        filename += '.json'
    return filename


def _saved_path(repo: str, name: str) -> str:
    """The file of the saved label name in repo: the one of that name, .json
    may be left out, else the first label with name as its title, which the
    file name may lack, e.g. "&". FileNotFoundError where none is."""
    filename = _label_file_name(name)
    if filename and os.path.isfile(path := os.path.join(repo, filename)):
        return path
    for entry in sorted(os.listdir(repo)):
        if entry.startswith('.') or not entry.lower().endswith('.json'):
            continue
        try:
            with open(path := os.path.join(repo, entry), encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        title = data.get('title') if isinstance(data, dict) else None
        if isinstance(title, str) and title.strip() and title.strip() == name.strip():
            return path
    raise FileNotFoundError(name)


def _label_for_designer(data: dict, image_dir: str) -> dict:
    """A stored label as the label designer loads it: the text as JSON, the
    settings of the first line, and the image from image_dir as base64 in
    image_data, so that the page can put it into its image upload. An
    image that is there but cannot be read raises OSError: without it, the
    label saved again would lose it."""
    text = _saved_lines(data)
    if data.get('print_type') == 'qrcode':
        text = _code_with_text(data, text)
    data['text'] = json.dumps(text)
    data = fill_first_line_fields(text, data)
    if 'label_size' in data:
        data['label_size'] = stored_label_size(data['label_size'])
    # As the label designer offers them, '' left to the server
    if 'image_colors' in data:
        colors = image_colors_of(data['image_colors'], strict=False)
        data['image_colors'] = '' if colors == 'auto' else colors
    # Flags and the text size read as when the label is printed, e.g. "true"
    # as 1, a text size from shrink_text of labels of before. One that is
    # refused stays as it is, the preview tells why.
    for key, default in (('image_fit', 1), ('image_crop', 0), ('image_contrast', 0), ('text_wrap', 0), ('mirror', 0), ('table', 0)):
        try:
            data[key] = '1' if _whole_or(data.get(key), default) > 0 else '0'
        except (TypeError, ValueError):
            pass
    if _given(data.get('text_fit'), None) is None:
        try:
            data['text_fit'] = _text_fit(data)
        except ValueError:
            pass
    # The kind of code as the label designer offers it, e.g., ean13 as EAN13
    if 'barcode_type' in data:
        data['barcode_type'] = check_code_type(data['barcode_type'])
    image_ref = data.get('image')
    if isinstance(image_ref, str) and len(image_ref) > 0:
        image_path = os.path.join(image_dir, secure_filename(image_ref))
        if os.path.exists(image_path):
            with open(image_path, 'rb') as imgfh:
                b = imgfh.read()
            # Guess mime from extension
            ext = os.path.splitext(image_path)[1].lower()
            data['image_name'] = image_ref
            data['image_mime'] = REPO_IMAGE_MIME_TYPES.get(ext, 'application/octet-stream')
            data['image_data'] = base64.b64encode(b).decode('ascii')
    return data


def _code_with_text(data: dict, text) -> list:
    """A label of a code alone as a code with its text left empty, which
    prints the same. Its lines were not printed, a code without content of
    its own took them: a 2D code all of them, a barcode the first."""
    data['print_type'] = 'qrcode_text'
    lines = [line for line in text if isinstance(line, dict)] if isinstance(text, list) else []
    if not str(data.get('code_text') or '').strip():
        code = '\n'.join(str(line.get('text', '')) for line in lines).replace('\r\n', '\n').replace('\r', '\n')
        data['code_text'] = code if check_code_type(data.get('barcode_type')) in codes.NAMES else code.split('\n')[0]
    return [dict(lines[0], text='')] if lines else []


@bp.route('/api/repository/delete', methods=['POST'])
def repo_delete():
    name = _requested_name()
    if not name:
        return _fail('No name specified', 400)
    repo = _get_repo_dir()
    try:
        # Only the exact file: a title may name several labels
        filename = secure_filename(name)
        if not filename:
            raise FileNotFoundError(name)
        path = os.path.join(repo, filename)
        with _saving(repo):
            os.remove(path)
            # Also remove the image file stored alongside the JSON
            _remove_repo_images(repo, os.path.splitext(os.path.basename(path))[0])
            _kept_for(repo, os.path.basename(path), None, removed=True)
        return {'success': True}
    except FileNotFoundError:
        return _fail('Not found', 404)
    except LabelsBusy:
        return _busy()
    except Exception as e:
        current_app.logger.exception(e)
        return _fail('Failed to delete file', 500)


def _requested(key: str):
    """A parameter of the request: of the form or query, else of a JSON
    body, so that a parameter of the address can change one of a body that
    stays the same."""
    # The body is read first: parsed as a form, e.g. JSON sent as a form by
    # curl, it is gone. Read as JSON it is no form: e.g. "&name=" in one of
    # its texts must not be taken for a parameter, only the address goes
    # before it.
    body = _json_body()
    for value in (_address_or_form().get(key), body.get(key)):
        if value is not None and value != '':
            return value
    return None


def _json_written():
    """The JSON body of the request as it is written, its numbers as
    _Written, None where it is no JSON. Also where _json_body() could not
    take its numbers, e.g. one of more digits than Python reads."""
    _json_body()
    return request.environ.get('labeldesigner.json_written')


def _address_or_form():
    """The parameters of the address and of a form, those of the address
    only where the body is JSON."""
    _json_body()
    return request.args if request.environ.get('labeldesigner.json_object') else request.values


def _requested_name(key: str = 'name') -> str | None:
    """The name of a stored label in the request, or its id (key). None for
    one that is no text, e.g. a list or a number."""
    name = _requested(key)
    return name if isinstance(name, str) else None


def _option(key: str, stored: dict, default):
    """An option for printing a stored label: of the request, also false or
    0, else as stored with it, else default."""
    value = _requested(key)
    return value if value is not None else stored.get(key) or default


def _cutting(requested, stored: dict | None = None) -> tuple[str, bool, bool]:
    """How the labels of a job are cut: cut after each label, after the last
    one or not at all, the old cut_once as after the last one. half_cut and
    chain only matter on P-touch printers: a half cut between labels that
    are not cut, and the last label left in the printer, cut off by the next
    job. requested(key) is an option of the request, None where it is left
    out. A request that names cut or cut_once is cut its own way, else as
    stored with the label, else after each label."""
    stored = stored or {}
    names_cut = lambda get: _given(get('cut'), None) is not None or _given(get('cut_once'), None) is not None
    get = requested if names_cut(requested) or not names_cut(stored.get) else stored.get
    option = lambda key, default: _given(get(key), default)
    cut = option('cut', None) or ('last' if _whole(option('cut_once', 0)) == 1 else 'each')
    if cut not in CUTS:
        raise ValueError('cut must be each, last or none')
    # A P-touch printer cuts after the last label unless chain printing, also
    # with auto cut off: not cutting is chain printing
    return cut, _whole(option('half_cut', 1)) != 0, _whole(option('chain', 0)) != 0 or cut == 'none'


def _queue_labels(printer, data: dict, images: list, order: list, high_res: bool, fast: bool, starts: list,
                  printed_for: float | None = None, dates: dict | None = None, total: int | None = None,
                  sizes: list | None = None, listed: dict | None = None, colors: list | None = None, counter_starts: dict | None = None) -> list:
    """Adds the labels of order to the queue, each with its image by its
    index in images, None without, the printer cuts them as printer.cut
    says. They are added once for each archive serial number in starts, the
    one the first label of order takes. printed_for is the time their dates
    show, e.g. of a label printed again as it was, else they show now, and
    dates the label settings they are written with, see _dates_set(). total
    is the number {{total}} shows, of order where it is not given. sizes are
    those of the pictures smaller copies in images were made of, see
    _kept_copy(). listed is a list printed, see _kept_list(). colors are those
    of each image, see _label_colors(). counter_starts are where continuing
    counters start, see counters.py. Returns the labels added."""
    if printed_for is not None:
        data = dict(data, timestamp=int(printed_for))
    # The copies share the text measured, alike where nothing changes
    layouts, filled, added = {}, {}, []
    for asn in starts:
        for i, index in enumerate(order):
            made = data
            if listed:
                row = listed['rows'][i]
                if row not in filled:
                    filled[row] = _list_filled(data, listed['lines'][row][0])
                made = filled[row]
            # {{total}}: the counter counts each copy of each file and PDF page, as sets or grouped, over all lines of a list
            label = create_label_from_request(made, {}, i, None if index is None else images[index], layouts=layouts, asn=asn,
                                              counter_starts=counter_starts, total=total or len(order), dates=dates,
                                              image_size=sizes[index] if sizes and index is not None else None,
                                              colors=colors[index] if colors and index is not None and index < len(colors) else None)
            printer.add_label_to_queue(label, high_res=high_res, fast=fast)
            added.append(label)
    return added


def _list_blanks(data: dict) -> list[str]:
    """The blanks a list fills, in order: those of the text, then those of a
    code the label draws."""
    return _blank_names(data if data.get('print_type', 'text') in CODE_PRINT_TYPES else dict(data, code_text=''))


def _list_filled(data: dict, cells: list[str]) -> dict:
    """data as a line of a list prints it: its cells fill the blanks in
    order, see _list_blanks(), of a label without blanks its lines of text,
    each with its settings. An empty cell is not given, the blank or line
    stays as it is, as do those beyond the cells. A cell is inserted as it
    is, also into a line of text: its templates are none, as those of the
    value of a blank."""
    names = _list_blanks(data)
    if names:
        return dict(data, blanks={**_blank_values(data.get('blanks')), **{name: cell for name, cell in zip(names, cells) if cell}})
    text = data.get('text') or '[]'
    lines = json.loads(text if isinstance(text, str) else json.dumps(text))
    shown = [line for line in lines if isinstance(line, dict)] if isinstance(lines, list) else []
    if not shown:
        raise print_list.Refused(print_list.NO_PLACE)
    # The value of a blank of its own for each cell, a text without a default
    blanks, fields = _blank_values(data.get('blanks')), _blank_fields(data.get('fields'))
    for number, (line, cell) in enumerate(zip(shown, cells), 1):
        if cell:
            name = f'list:{number}'
            line['text'], blanks[name], fields[name] = f'{{{{blank:{name}}}}}', cell, {'type': 'text'}
    return dict(data, text=json.dumps(lines), blanks=blanks, fields=fields)


def _list_reaches(data: dict, lines: list) -> list[str]:
    """The blanks every line of a list fills, see _list_filled()."""
    names = _list_blanks(data)
    return [name for i, name in enumerate(names) if all(i < len(cells) and cells[i] for cells, _ in lines)]


def _list_labels(lines: list, copies: int, images: list, collate: bool) -> tuple[list, list]:
    """The labels of a list, see print_list.parse(): their images as order
    of _queue_labels() has them and the line each takes. A line prints its
    count times copies labels in a row, each of every file or page of
    images, as sets or grouped as collate says."""
    taken = [row for row, (_, count) in enumerate(lines) for _ in range(count * copies)]
    files = list(range(len(images))) or [None]
    labels = [(file, row) for row in taken for file in files] if collate else [(file, row) for file in files for row in taken]
    return [file for file, _ in labels], [row for _, row in labels]


def _check_lines(labels: list, rows: list):
    """Check the first label of each line of a list but the first one, which
    printer.check() draws, without drawing it: a line refused, e.g. with a
    code that is no EAN, refuses the job before any of its labels prints."""
    first = {}
    for label, row in zip(labels, rows):
        first.setdefault(row, label)
    for label in list(first.values())[1:]:
        label.check()


def _kept_list(lines: list, rows: list) -> dict:
    """A list printed as its job keeps it: the cells and count of each line
    and the line each label takes."""
    return {'lines': [[cells, count] for cells, count in lines], 'rows': rows}


# The preview of a job in the queue, at most this many pixels on its long side
PREVIEW_SIZE = 240
MAX_TITLE_LENGTH = 200
# The title in the file name of a picture saved, at most this many characters
MAX_PICTURE_NAME = 80
# Codes that hold more than a name, e.g., a password or a contact: they name
# no job, a Wi-Fi code by its network alone
HELD_CODES = re.compile(r'[\s\ufeff]*(?:BEGIN:V|MECARD:|OTPAUTH:|WIFI:)', re.IGNORECASE)
# Such a code after other text, e.g. of a blank, at the start of a word
HELD_WITHIN = re.compile(r'(?<![^\s\ufeff])\ufeff*(?:BEGIN:V|MECARD:|OTPAUTH:|WIFI:)', re.IGNORECASE)
WIFI_FIELD = re.compile(r'([A-Za-z]+):((?:\\.|[^\\;])*);')
# Where a job comes from as a request may tell it, the routes name the others
TOLD_SOURCES = ('designer', 'mcp')
# The kinds of jobs that print labels, not a calibration or a feed
LABEL_JOBS = ('request', 'image')


def _queued(printer: PrinterQueue, *, run, title: str, source: str, labels: int, recipe: dict, images: list = (),
            drawn: Drawn | None = None, return_format=None, extra: dict | None = None, job_id: str | None = None, staged=None,
            picture: bool = False, not_queued=None):
    """Add the job run() prints to the line of the printer and answer that it
    waits there. drawn is its first label as printer.check() drew it: the
    queue shows it, return_format png returns it as base64 (image) as made,
    the printer may change its colors (PRINTED_COLORS). recipe and images
    make it again, see _rebuilt(): it is
    kept on disk before it is accepted, its images written by staged where
    print_store.stage() started them for job_id. not_queued() is called for
    a job that was not queued."""
    try:
        preview = image = None
        if drawn is not None:
            gray = not drawn.label.in_color
            small = drawn.shown.copy()
            small.thumbnail((PREVIEW_SIZE, PREVIEW_SIZE))
            preview = image_to_png_bytes(small, gray=gray)
            if return_format == 'png':
                image = base64.b64encode(image_to_png_bytes(drawn.image, gray=gray)).decode()
        job_id = job_id or uuid.uuid4().hex
        _picture_for(printer, job_id, title, recipe['kind'], picture)
        record = {'v': print_store.VERSION, 'id': job_id, 'queued_at': time.time(), 'source': source, 'title': title,
                  'labels': labels, 'state': 'waiting', 'printer': _printer_record(printer),
                  'printer_name': _printer_name(printer.device_specifier, printer.model), 'images': len(images), **recipe,
                  **({'picture': True} if printer.picture else {}),
                  **({'sheet': dict(run.sheet)} if getattr(run, 'sheet', None) else {})}
        on_disk = print_store.queued(record, images, preview, staged)
    except BaseException:
        if not_queued is not None:
            not_queued()
        raise
    try:
        with _adding_sheet(record['id'], getattr(run, 'sheet', None)):
            job = print_queue.add(printer.device_specifier, _as_in_this_request(run), title=title, labels=labels, source=source,
                                  preview=preview, label_size=printer.label_size, size=print_queue.image_bytes(printer.images()),
                                  explain=_as_in_this_request(lambda e: refusals.message(e, refusals.PRINT_FAILED)),
                                  job_id=record['id'], **_store_hooks(record, images, preview, on_disk))
    except BaseException as e:
        # Not queued, it must not print after a restart
        print_store.ended(record, 'removed', '', keep=False)
        if not_queued is not None:
            not_queued()
        if isinstance(e, print_queue.Full):
            return _line_full(printer, str(e))
        raise
    result = {'success': True, 'queued': True, 'job': job.id, 'state': job.told()['state'], 'start': print_queue.START, 'labels': labels, 'title': title,
              'label_size': printer.label_size, **({'picture': True} if printer.picture else {}), **(extra or {})}
    # Where its sheet goes on after it, as the status tells it: the label
    # designer asks where its next print starts without waiting for one
    if getattr(run, 'sheet', None):
        result['continue_at'] = {run.sheet['label_size']: _goes_on_after(printer.device_specifier, run.sheet, printer.goes_on)}
    if image is not None:
        result['image'] = image
    return jsonify(result)


def _picture_for(printer: PrinterQueue, job_id: str, title: str, kind: str, asked: bool):
    """Keep the picture of what a job of labels prints on the demo printer
    where asked and printed labels are kept."""
    # Read first: pictures cleared after it are not kept
    epoch = demo_epoch()
    if asked and kind in LABEL_JOBS and is_simulation(printer.device_specifier) and _keeping():
        printer.picture = (job_id, title, epoch)


def _asked_picture() -> bool:
    """Whether the request asks to keep the picture of what it prints, picture=1."""
    return _requested('picture') in ('1', 1)


def _printer_record(printer: PrinterQueue) -> dict:
    """Where and how a job prints, as kept with it."""
    return {'device': printer.device_specifier, 'model': printer.model, 'label_size': printer.label_size, 'cut': printer.cut,
            'half_cut': printer.half_cut, 'chain': printer.chain, 'leaves_first': printer.leaves_first,
            **({'start': printer.start, 'cut_lines': printer.cut_lines, 'goes_on': printer.goes_on}
               if sheets.is_paper(label_of(printer.label_size)) else {})}


def _printer_name(device: str, model: str) -> str:
    """A printer as the label designer names it: by the name it is given,
    else the demo printer, else its model."""
    if is_simulation(device):
        return DEMO_NAME
    return next((name for _, listed, name in _known_printers()[0] if listed == device and name), model.split('/')[-1])


def _keeping() -> bool:
    """Whether printed labels are kept, see the label setting history."""
    return _label_settings().get('history') != '0'


def _store_hooks(record: dict, images: list, preview: bytes | None, on_disk: bool, app=None) -> dict:
    """The hooks that keep the job of record on disk as it starts and ends,
    see print_store. images and preview go into the history of a job that
    is not on disk."""
    if not print_store.is_open():
        return {}
    app = app or current_app._get_current_object()
    images, preview = (None, None) if on_disk else (list(images), preview)

    def on_end(job):
        keep = False
        try:
            with app.app_context():
                keep = _keeping()
        finally:
            # Also where the setting cannot be read: the job ended
            print_store.ended(record, job.state, job.message, keep, images, preview)
    return {'on_start': lambda job: print_store.started(record), 'on_end': on_end}


def restore_print_queue(app):
    """Open the print queue kept on disk, see print_store, and queue the jobs
    left in it once more, once the configuration is final: the server does as
    it starts to serve. The one that printed as the server stopped may not
    have printed, it is not printed again."""
    with app.app_context():
        # Made by the store, which tells where it cannot be made
        left = print_store.start(_repo_dir_name(), lambda records: _restore(app, records))
    _restore(app, left)


def _restore(app, left: list[dict]):
    if not left:
        return
    with app.app_context():
        keep = _keeping()
    for record in left:
        try:
            if record['state'] == 'printing':
                print_store.ended(record, 'unknown', print_store.PRINTING_AT_RESTART, keep)
                continue
            job_id = record['id']
            with _adding_sheet(job_id, dict(record['sheet'], ended=False) if record.get('sheet') else None):
                print_queue.restore(record['printer']['device'], _in_app(app, lambda record=record: _print_restored(record)), job_id=job_id,
                                    title=record.get('title') or 'Label', labels=record.get('labels') or 1, source=record.get('source') or 'api',
                                    preview=print_store.queued_preview(job_id), label_size=record['printer']['label_size'],
                                    explain=_in_app(app, lambda e: refusals.message(e, refusals.PRINT_FAILED)),
                                    **_store_hooks(record, (), None, True, app))
        except Exception:
            app.logger.exception('Print job %s was not restored', record.get('id'))


def _in_app(app, call):
    """call within the app, outside a request: connections to printers are
    checked as _check_named() says for the job."""
    def called(*args):
        with app.app_context(), reach.checking(None):
            return call(*args)
    return called


def _print_restored(record: dict) -> str:
    """Print a job restored at the start, checked as a request naming its
    printer is today, e.g. by ADD_PRINTERS."""
    kept = record['printer']
    printers, configured, _ = _known_printers()
    if kept['device'] not in (configured, 'simulation', '?', *(device for _, device, _ in printers)) and kept['device'] not in found_devices():
        # Not searched for since the start, the search may find it again
        get_ptr_status(current_app.config, _added_printers())
    printer = _rebuilt(record, *_printer(kept['device'], kept['model']))
    _picture_for(printer, record['id'], record.get('title') or 'Label', record['kind'], bool(record.get('picture')))
    run = _noting_sheet(printer, record.get('labels') or 1, _SHEET_JOBS.get(record['id']))
    return {'calibration': printer.print_calibration, 'feed': printer.feed}.get(record['kind'], run)()


def _rebuilt(record: dict, device: str, model: str) -> PrinterQueue:
    """The job of a record kept by _queued(), its images read from the queue
    on disk, as it was made: the same labels with the same archive serial
    numbers, dates of the time it prints."""
    kept = record['printer']
    printer = _queue(model, device, kept['label_size'])
    printer.cut, printer.half_cut, printer.chain, printer.leaves_first = kept['cut'], kept['half_cut'], kept['chain'], kept['leaves_first']
    printer.start, printer.cut_lines, printer.goes_on = kept.get('start', 1), kept.get('cut_lines', False), kept.get('goes_on', False)
    images = [_read_image(print_store.queued_image(record['id'], number)) for number in range(record.get('images', 0))]
    if record['kind'] == 'calibration':
        printer.offset = tuple(record['offset'])
    elif record['kind'] == 'image':
        colors = _kept_colors(record, images, kept['label_size'])
        # The shapes of one set, as many sets as copies
        for shape in _copies(record['shapes'], record.get('copies') or 1, True):
            saturation = _saturation_for(kept['label_size'], colors[shape['image']])
            printer.add_label_to_queue(_image_label_of(shape, images[shape['image']], saturation), high_res=record['high_res'], fast=record['fast'])
    elif record['kind'] == 'request':
        _queue_labels(printer, record['data'], images, record['order'], record['high_res'], record['fast'], [record['asn']],
                      record.get('printed_for'), record.get('dates'), record.get('total'), record.get('sizes'), record.get('list'),
                      _kept_colors(record, images, kept['label_size']), record.get('counters'))
    return printer


def _read_image(path: str) -> Image.Image:
    with Image.open(path) as image:
        image.load()
        return image


def _line_full(printer: PrinterQueue, why: str):
    """The answer to a job print_queue.add() refuses, why as it tells it."""
    current_app.logger.warning('Not queued for %s, %s', printer.device_specifier, why)
    return _fail(BUSY, PRINTER_FAILED)


def _as_in_this_request(call):
    """call as made in this request: with its app, and its connections checked
    as those of the request, see _check_named(). The request itself is not
    kept, a job may wait long after it."""
    app, mode = current_app._get_current_object(), reach.checking_mode()

    def called(*args):
        with app.app_context(), reach.checking(mode):
            return call(*args)
    return called


def _job_title(data: dict, drawn: Drawn | None = None, fallback: str = 'Label', upload: str | None = None) -> str:
    """The title of a print job in the queue: the one of the request, else
    the first line of the first label as printer.check() drew it, its icons
    left out, else its code as printed, else the name of the file of its
    picture (upload), else the name it is saved under, else fallback."""
    texts = [str(item.get('text', '')) for item in (drawn.label.text or [] if drawn else []) if isinstance(item, dict)]
    code = str(getattr(drawn.label, 'code_text', '') or '') if drawn else ''
    # Nor do the lines such a code holds, also one that took the lines
    whole = code or '\n'.join(texts)
    start = HELD_WITHIN.search(whole)
    held = set(whole[start.start():].splitlines()) if start else set()
    lines = [line for text in texts for line in _naming(text).splitlines() if line not in held]
    # Icons are drawn with fonts of their own, a title shows them as boxes
    lines = [''.join(char for char in line if not icons.is_icon(char)) for line in lines]
    name = data.get('name')
    for title in (_requested('title'), *lines, *_naming(code).splitlines()[:1], os.path.splitext(os.path.basename(upload or ''))[0],
                  data.get('title'), name.removesuffix('.json') if isinstance(name, str) else None):
        if isinstance(title, str) and (title := ' '.join(title.split())):
            return title[:MAX_TITLE_LENGTH]
    return fallback


def _naming(text: str) -> str:
    """text as it may name a job: of a Wi-Fi code its network, of another
    of HELD_CODES nothing, of a text with one after it the text before it."""
    if not HELD_CODES.match(text):
        held = HELD_WITHIN.search(text)
        return text[:held.start()] if held else text
    text = re.sub(r'^[\s\ufeff]+', '', text)
    if text[:5].upper() != 'WIFI:':
        return ''
    fields = {key.upper(): value for key, value in WIFI_FIELD.findall(text[5:])}
    return re.sub(r'\\(.)', r'\1', fields.get('S', ''))


def _job_source(default: str) -> str:
    """Where a print job comes from: as the request tells it for the label
    designer and MCP, else default, that of the route."""
    source = _requested('source')
    return source if source in TOLD_SOURCES else default


def _next_asn(data: dict) -> int | None:
    """The archive serial number a preview shows, None without {{asn}}."""
    return paperless.next_asn(current_app.config, _get_repo_dir()) if paperless.uses_asn(data) else None


def _given(value, default):
    """value, else default where it is left out or empty."""
    return default if value is None or value == '' else value


def _leaves_first(value) -> str | None:
    """Which end of the labels leaves the printer first, None where it is
    left out or empty: as the driver prints them."""
    value = _given(value, None)
    if value not in (None, 'top', 'bottom'):
        raise ValueError('leaves_first must be top or bottom')
    return value


def _whole_or(value, default) -> int:
    """value as a whole number like _whole(), default where it is left out
    or empty."""
    return _whole(_given(value, default))


IMAGE_MODES = ('grayscale', 'black_and_white', 'red_and_black', 'colored')


def check_image_mode(value, default: str = 'grayscale') -> str:
    """The image mode of a request, default where it is left out or empty.
    bw, as the webhook was described, is black_and_white. Another one raises
    ValueError, it was printed in black and white."""
    mode = _given(value, default)
    if mode == 'bw':
        mode = 'black_and_white'
    if mode not in IMAGE_MODES:
        raise ValueError(IMAGE_MODE_REFUSED)
    return mode


IMAGE_COLORS = ('natural', 'vivid', 'auto')


def image_colors_of(value, strict: bool) -> str:
    """The colors of an image as value names them, in any case and with
    spaces around, auto where it is left out or empty, see
    _resolved_colors(). Others strict refuses, else they are auto too, e.g.,
    mistyped in a saved label."""
    colors = str(_given(value, '')).strip().lower() or 'auto'
    if colors not in IMAGE_COLORS:
        if strict:
            raise ValueError('image_colors must be natural, vivid or auto')
        return 'auto'
    return colors


def check_image_colors(value) -> str:
    """The colors of the image of a request, see image_colors_of()."""
    return image_colors_of(value, strict=True)


def check_code_type(value) -> str:
    """The barcode_type of a request, QR where it is left out or empty, as
    /api/barcodes names it, also when given in lowercase, e.g., ean13."""
    value = _given(value, 'QR')
    if isinstance(value, str) and value.upper() in codes.TYPES:
        return value.upper()
    return value


def check_code_correction(code_type: str, value) -> str:
    """The error correction of a request for a code of code_type, also in
    lowercase. Where none is given the first level the code has, L for codes
    without a choice. A level the code does not have raises ValueError."""
    if isinstance(value, str):
        value = value.strip().upper()
    return codes.correction(code_type, value) or 'L'


def _whole(value) -> int:
    """value as a whole number: of a JSON number also 2.0, of text as it is
    written, e.g. 2, true and false as 1 and 0, also as text."""
    if isinstance(value, (bool, int)):
        return int(value)
    if isinstance(value, str) and value.strip().lower() in ('true', 'false'):
        return int(value.strip().lower() == 'true')
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{value} is not a whole number")
        return int(value)
    return int(str(value).strip())


def _load_repo_json(name: str) -> tuple[dict, bytes | None]:
    """A saved label and the content of the image saved with it, None
    without one. Read while no label is put in place: one saved meanwhile
    may not have its image in place yet."""
    repo = _get_repo_dir()
    with _reading(repo):
        data = _read_saved(repo, name)
        image, image_bytes = data.get('image'), None
        if isinstance(image, str) and image and os.path.exists(image_path := os.path.join(repo, secure_filename(image))):
            with open(image_path, 'rb') as fh:
                image_bytes = fh.read()
    data['text'] = json.dumps(_saved_lines(data))
    return data, image_bytes


def _read_saved(repo: str, name: str) -> dict:
    """The saved label name as its file has it, written as labels are now:
    its label size by its id, the colors of its image as the label designer
    shows them, also where they are written by hand."""
    path = _saved_path(repo, name)
    with open(path, 'r', encoding='utf-8') as fh:
        data = json.load(fh)
    # Named by its file, also one copied or written by hand
    data['name'] = os.path.basename(path)
    if 'label_size' in data:
        data['label_size'] = stored_label_size(data['label_size'])
    if 'image_colors' in data:
        data['image_colors'] = image_colors_of(data['image_colors'], strict=False)
    return data


def _saved_lines(data: dict) -> list:
    """The lines of a saved label, none for text that is no list, e.g. null,
    which saving takes."""
    text = data.get('text')
    return text if isinstance(text, list) else []


def _saved_response(respond, failure: str, name: str | None = None):
    """respond(data, image_bytes) for the saved label name, else the one the
    request names, and the content of its image, else why there is none:
    failure where it cannot be read."""
    name = name or _requested_name()
    if not name:
        return _fail('No name specified', 400)
    try:
        data, image_bytes = _load_repo_json(name)
    except FileNotFoundError:
        return _fail('Not found', 404)
    except LabelsBusy:
        return _busy()
    except Exception as e:
        current_app.logger.exception(e)
        return _fail(failure, 500)
    return respond(data, image_bytes)


@bp.route('/api/repository/preview', methods=['GET', 'POST'])
def repo_preview():
    return _saved_response(lambda data, image_bytes: _preview_response(data, _get_repo_dir(), image_bytes, on_tape=True),
                           'Failed to preview file')


def _with_blanks(data: dict, blanks: dict[str, str] | None) -> dict[str, str]:
    """The values for the blanks of a stored label: blanks over those stored
    with it, else as _requested_blanks() has them."""
    return _requested_blanks(data) if blanks is None else {**_blank_values(data.get('blanks')), **blanks}


def _preview_label(data: dict, image_dir: str, image_bytes: bytes | None, mark_blanks: bool, on_tape: bool,
                   blanks: dict[str, str] | None = None) -> tuple[SimpleLabel, Image.Image, int | None]:
    """The label of a stored label whose image is in image_dir, or in
    image_bytes where it was read with the label, its preview and the page
    count of its PDF. With blanks, they fill the blanks instead of the
    request."""
    data['blanks'] = _with_blanks(data, blanks)
    if on_tape:
        data, _ = _stored_as_printed(data, *_resolved_printer(_requested('printer'), _requested('model')))
    contrast, colors = _image_look(data)
    images, page_count = load_label_images(data, {}, first_only=True, image_dir=image_dir, image_bytes=image_bytes, contrast=contrast)
    # As many labels as printed with the copies of the request
    total = _count(_option('print_count', data, 1)) * _labels_per_copy(data, page_count)
    label = create_label_from_request(data, {}, image=images[0], mark_blanks=mark_blanks, asn=_next_asn(data), total=total,
                                      counter_starts=_counter_starts(None, data, stored=data),
                                      colors=_resolved_colors(colors, _drawn_size(data),
                                                              images[0] if _shows_image(data) else None))
    # Cut as printing the stored label cuts it
    _cut_as_printed(label, _requested('printer'), _requested('model'), data, total, lambda settings, model: _cutting(_requested, data)[0])
    return label, label.generate(), page_count


def _preview_response(data: dict, image_dir: str, image_bytes: bytes | None = None, mark_blanks: bool = False,
                      on_tape: bool = False):
    """The preview of a stored label whose image is in image_dir, or of
    image_bytes where it was read with the label, as PNG or base64
    (return_format). With mark_blanks, blanks without a value show their
    name. With on_tape, it is made as _print_stored_label() prints it."""
    try:
        label, im, page_count = _preview_label(data, image_dir, image_bytes, mark_blanks, on_tape)
    except Exception as e:
        return _preview_refused(e)

    response = _preview_of(label, im, _requested('return_format') or 'png')
    # Of a PDF each selected page prints as a label of its own
    if page_count and _shows_image(data):
        response.headers.set('X-PDF-Selected-Pages', str(len(selected_pdf_pages(str(data.get('pdf_pages') or ''), page_count))))
    return response


@bp.route('/api/repository/print', methods=['POST'])
def repo_print():
    # Print a saved repository template by name. The server will load the JSON
    # and perform the same printing logic as the /api/print endpoint.
    return _saved_response(lambda data, image_bytes: _print_stored_label(data, _get_repo_dir(), image_bytes, named=True, with_list=True),
                           'Failed to load file')


@bp.route('/print/<name>', methods=['GET'])
def print_link(name):
    """The print link of a saved label: a page that prints it with one tap,
    never on opening, its blanks filled from the query."""
    repo = _get_repo_dir()
    try:
        with _reading(repo):
            data = _read_saved(repo, name)
        fields = _link_fields(data, request.args)
    except FileNotFoundError:
        return render_template('error.html', title='Label not found', message='It may have been removed or renamed.'), 404
    except LabelsBusy:
        return render_template('error.html', title='Try again', message='Another label is being saved.'), 503
    except Exception as e:
        current_app.logger.exception(e)
        return render_template('error.html', title='Label cannot be opened', message='Open it in the label designer to see why.'), 500
    page = make_response(render_template('print_link.html', title=_title_of(data, data['name']), name=data['name'], fields=fields,
                                         version=_asset_version()))
    # Its blanks start as of today, also the page opened again tomorrow
    page.headers['Cache-Control'] = 'no-store'
    return page


def _link_fields(data: dict, given) -> list[dict]:
    """The blanks of a saved label as the print link shows them: start is the
    value printing fills in, value the one shown, of given where it names it."""
    try:
        settings = _blank_fields(data.get('fields'))
    except ValueError:
        settings = {}
    try:
        stored = _blank_values(data.get('blanks'))
    except ValueError:
        stored = {}
    names = _blank_names(data)
    as_saved = SimpleLabel(blanks=stored, blank_fields=settings)
    with_given = SimpleLabel(blanks={**stored, **{name: given[name] for name in names if name in given}}, blank_fields=settings)

    def start_of(label: SimpleLabel, name: str) -> str | None:
        # None where printing refuses it, e.g., none of the choices
        try:
            return label.blank_start(name).replace('\r\n', '\n').replace('\r', '\n')
        except ValueError:
            return None

    fields = []
    for name in names:
        field = settings.get(name) or {}
        kind = field.get('type') if field.get('type') in BLANK_TYPES else 'text'
        start = start_of(as_saved, name)
        start = stored.get(name, '') if start is None else start
        value = start_of(with_given, name)
        # Refused as given, it is shown so: a choice unchosen, Print refuses it
        value = (given[name] if name in given else start) if value is None else value
        # A date field shows days only, other values of a date blank are text
        if kind == 'date' and any(v and iso_date(v) is None for v in (start, value)):
            kind = 'text'
        choices = [str(choice) for choice in field.get('choices') or []] if kind == 'choice' else []
        fields.append({'name': name, 'type': kind, 'start': start, 'value': value, 'lines': '\n' in start or '\n' in value,
                       'choices': choices, 'unchosen': kind == 'choice' and value not in choices})
    return fields


@bp.route('/api/scan', methods=['POST'])
def scan_print():
    # Print a saved label with the blanks filled from a scanned code, or only
    # preview it with preview_only.
    code = _requested('code')

    def respond(data, image_bytes):
        try:
            preview_only = _whole_or(_requested('preview_only'), 0) != 0
            filled = scan.fill_blanks(_blank_names(data), _blank_fields(data.get('fields')), scan.code_text(code))
        except ValueError as e:
            _log_refused_request('Scan', e)
            message = refusals.message(e, refusals.INVALID_INPUT)
            hint = scan.advice(message, _title_of(data, _requested_name()), _blank_names(data))
            return make_response(jsonify({'success': False, 'message': message, **({'hint': hint} if hint else {})}), 400)
        result = {'success': True, 'printed': not preview_only, 'label': _requested_name(), 'filled': filled}
        if preview_only:
            try:
                label, im, _ = _preview_label(data, _get_repo_dir(), image_bytes, False, True, filled)
            except Exception as e:
                return _preview_refused(e)
            return {**result, 'label_size': label.label_size, 'image': base64.b64encode(image_to_png_bytes(im, gray=not label.in_color)).decode()}
        printed = _print_stored_label(data, _get_repo_dir(), image_bytes, filled, 'png', named=True)
        # The answer of the queue, which tells the job to follow
        if getattr(printed, 'status_code', None) == 200 and (answer := printed.get_json(silent=True)) and answer.get('success'):
            return {**answer, **result}
        return printed
    return _saved_response(respond, 'Failed to load file')


def _title_of(data: dict, name: str) -> str:
    """The name a stored label was saved under, else its file name as the
    label designer lists it, e.g., Frozen on for Frozen_on.json."""
    title = data.get('title')
    return title.strip() if isinstance(title, str) and title.strip() else re.sub(r'[-_]', ' ', re.sub(r'\.json$', '', name, flags=re.I))


def _stored_as_printed(data: dict, device: str, model: str) -> tuple[dict, dict]:
    """A stored label as it prints, placed on the tape loaded in the printer,
    and the values printer_settings.for_printing() gives for it."""
    # What the label leaves out as set in the printer settings, the
    # quality and which end leaves first unless the request names them:
    # the label designer saves high_res 0 with each label
    requested = {key: _requested(key) for key in ('high_res', 'fast_printing', 'leaves_first')}
    # A quality the request names leaves out the label's own, e.g. one
    # saved by the previous label designer
    if requested['high_res'] is not None or requested['fast_printing'] is not None:
        data = {key: value for key, value in data.items() if key not in ('high_res', 'fast_printing')}
    settings = _settings_of(device)
    loaded = _loaded_tape(device, model, settings)
    kept = printer_settings.for_printing(settings, model, {
        **{key: value for key, value in _sized(data, loaded).items() if key not in requested}, **requested})
    data = {**data, **{key: value for key, value in kept.items() if value is not None}}
    return tape.on_tape(data, loaded), kept


def _print_stored_label(data: dict, image_dir: str, image_bytes: bytes | None = None, blanks: dict[str, str] | None = None,
                        return_format=None, named: bool = False, with_list: bool = False, source: str = 'api',
                        copies: int | None = None, too_many: str = '', check_only: bool = False):
    """Print a stored label whose image is in image_dir, or image_bytes where
    it was read with the label, like /api/print, of a saved one (named) kept
    with the name it is saved under. With blanks, they fill the blanks
    instead of the request. with_list prints the list of the request, see
    print_list. copies, where given, are printed instead of print_count, more
    than a job takes on the label it is placed on refused with too_many.
    check_only, see _print_job()."""
    try:
        data['blanks'] = _with_blanks(data, blanks)
        printer, data, high_res, fast = _stored_job(data)
        count = _whole(_option('print_count', data, 1)) if copies is None else copies
        print_count = _check_print_count(count, _drawn_size(data), too_many)
        # Saved with the label, the request overrides it, else as set for labels
        collate = _requested('collate')
        collate = _whole_or(collate if collate is not None else data.get('collate'), _label_settings()['collate'] or 1) != 0
        listed = print_list.parse(_requested_list(), _max_count(_drawn_size(data))) if with_list else None
    except Exception as e:
        return _refused('Print job', e, refusals.PRINT_FAILED)
    return _print_job(printer, data, {}, print_count, collate, high_res, fast, return_format or _requested('return_format'),
                      named=data.get('name') if named else None, listed=listed, source=source, check_only=check_only,
                      image_dir=image_dir, image_bytes=image_bytes)


def _requested_list():
    """The list of a request, see print_list.parse(): of the form or query,
    else of a JSON body as it is there, e.g. null; empty without one."""
    value = _requested('list')
    return _json_body().get('list', '') if value is None else value


def _stored_job(data: dict) -> tuple[PrinterQueue, dict, bool, bool]:
    """The print queue of the printer of the request for a stored label, the
    label as it prints there, see _stored_as_printed(), and whether it prints
    at 600 dpi and fast."""
    device, model = _resolved_printer(_requested('printer'), _requested('model'))
    data, kept = _stored_as_printed(data, device, model)
    printer = _queue(model, device, _drawn_size(data))
    _on_sheet(printer, lambda key: _given(_requested(key), kept.get(key)), _settings_of(device))
    printer.cut, printer.half_cut, printer.chain = _cutting(_requested, data)
    check_cut(printer.cut, printer.model)
    high_res = _whole(_option('high_res', data, 0)) != 0 and prints_dense(_drawn_size(data))
    fast = _whole(_option('fast_printing', data, 0)) != 0
    # Of the request, else as set for the printer, never of the label
    printer.leaves_first = _leaves_first(kept.get('leaves_first'))
    # The label and its image have to be generated with the resolution
    # it is printed with
    data['high_res'] = high_res
    return printer, data, high_res, fast


def _print_job(printer: PrinterQueue, data: dict, files, print_count: int, collate: bool, high_res: bool, fast: bool,
               return_format, named: str | None = None, listed: list | None = None, picture: bool = False,
               counted: str | None = None, source: str = 'api', check_only: bool = False, **stored):
    """Queue print_count copies of the label, of each of its images, see
    _copies(), to be printed. stored tells where the image of a stored label
    is, see load_label_images(). named is the saved label printed, kept with
    the job, counted the one whose continuing counters it takes, else named.
    listed are the lines of a list, see print_list.parse(), each printed as
    _list_labels() says. check_only makes the job as it would print, takes
    no counters or archive serial numbers, keeps nothing and queues nothing."""
    # Refused before archive serial numbers are taken for it
    if full := print_queue.full(printer.device_specifier):
        return _line_full(printer, full)
    job_id, staged, kept_list = uuid.uuid4().hex, None, None
    counted = counted or named
    taken = None
    try:
        # Decode the image once, all labels of the job share it. Of a PDF
        # each selected page is a label of its own.
        copies = print_count * sum(count for _, count in listed) if listed else print_count
        contrast, colors = _image_look(data)
        images, _ = load_label_images(data, files, copies=copies, contrast=contrast, **stored)
        if full := print_queue.full(printer.device_specifier, print_queue.image_bytes(images)):
            return _line_full(printer, full)
        images = [image for image in images if image is not None]
        # Decided once for each image the label shows, kept with the job
        colors = [_resolved_colors(colors, printer.label_size, image if _shows_image(data) else None) for image in images]
        if listed:
            order, rows = _list_labels(listed, print_count, images, collate)
            if len(order) > (most := _max_count(printer.label_size)):
                raise print_list.Refused(print_list.too_many(most))
            kept_list = _kept_list(listed, rows)
        else:
            order = _copies(list(range(len(images))) or [None], print_count, collate)
        # Written while the label is drawn, loaded or copied here: two
        # threads must not read one picture from its file at once
        kept = [] if check_only else [_kept_copy(image, data) for image in images]
        staged = None if check_only else print_store.stage(job_id, [copy for copy, _ in kept])
        # Taken before printing: labels of a job that fails may have come out.
        # A check takes nothing.
        if check_only:
            started = _counter_starts(counted, data)
        else:
            taken = _Taken(counted, len(order))
            started = taken.take(data)
        asn = paperless.next_asn(current_app.config, _get_repo_dir(), len(order), check=check_only) if paperless.uses_asn(data) else None
        labels = _queue_labels(printer, data, images, order, high_res, fast, [asn], listed=kept_list, colors=colors, counter_starts=started)
        drawn = printer.check()
        if kept_list:
            _check_lines(labels, kept_list['rows'])
    except Exception as e:
        print_store.discard(job_id, staged)
        if taken:
            taken.give_back()
        return _refused('Print job', e, refusals.PRINT_FAILED)
    uploads = files.getlist('image') if hasattr(files, 'getlist') else []
    title = _job_title(data, drawn, upload=uploads[0].filename if uploads else None)
    if check_only:
        return jsonify({'success': True, 'queued': False, 'labels': len(order), 'title': title})
    recipe = {'kind': 'request', 'data': data, 'order': order, 'asn': asn, 'high_res': high_res, 'fast': fast, 'named': named,
              **({'counters': started, 'counted': counted} if started else {}),
              'copies': print_count, 'collate': collate, 'sizes': [size for _, size in kept], 'dates': _dates_set(),
              'image_colors': colors, **({'list': kept_list} if kept_list else {})}
    return _queued(printer, run=_noting_sheet(printer, len(order)), title=title, source=_job_source(source), labels=len(order), recipe=recipe,
                   images=[copy for copy, _ in kept], drawn=drawn, return_format=return_format, job_id=job_id, staged=staged, picture=picture,
                   not_queued=taken.give_back if taken else None)


DATE_SETTINGS = ('date_format', 'date_language')


def _dates_set() -> dict:
    """The label settings dates are written with, kept with a job: printed
    again with the same date it is written as it was."""
    return {name: _label_settings()[name] for name in DATE_SETTINGS}


def _kept_copy(image: Image.Image, data: dict) -> tuple[Image.Image, list | None]:
    """The picture to keep with its job, else a smaller copy of it with the
    size of the picture: a label made of the copy is fitted as of the
    picture, so that it comes out as it did. A picture fitted to the
    label is kept as small as the label shows it, also at 600 dpi or on a
    label of a set length: its shorter side as long as the longest side of
    the label. Cropped or turned the label shows a part of it, scaled by
    hand its pixels set its size: kept as it is."""
    # Loaded here, the request draws it while it is written
    image.load()
    label_size = _drawn_size(data)
    size = label_of(label_size)
    if (size is None or _whole_or(data.get('image_fit'), 1) <= 0 or _whole_or(data.get('image_crop'), 0) > 0
            or float(data.get('image_rotation') or 0) % 360):
        return image, None
    length = _printed_length(_label_length(data.get('label_length')), size, _cable_flag(data, size.form_factor), True)
    longest = max(*_canvas(label_size, True, LabelOrientation.STANDARD), length or 0)
    if min(image.size) <= longest:
        return image, None
    scale = longest / min(image.size)
    return image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS), list(image.size)



# --- Demo labels --------------------------------------------------------------------------
@bp.route('/api/demos/list', methods=['GET'])
def demo_list():
    return {'categories': _demo_categories()}


@functools.cache
def _demo_categories() -> list[dict]:
    """The demo labels by category as /api/demos/list lists them. They ship
    with the app, read once."""
    return [{'id': category['id'], 'name': category['name'],
             'labels': [{'id': label_id, 'title': data.get('title') or label_id, 'language': data.get('language'),
                         'label_size_id': data.get('label_size'), 'label_size': _label_size_name(data.get('label_size'))}
                        for label_id, data in demos.labels(category['id'])]}
            for category in demos.categories()]


def _demo_response(label_id: str | None, respond, text_as_json: bool = True):
    """respond(label) for the demo label with the id, or why there is none.
    Only fixed messages are returned, never those of exceptions."""
    if not label_id:
        return _fail('No demo label specified', 400)
    try:
        data = demos.load(label_id)
    except FileNotFoundError:
        return _fail('Not found', 404)
    except Exception as e:
        current_app.logger.exception(e)
        return _fail('Failed to load the demo label', 500)
    if text_as_json:
        data['text'] = json.dumps(data.get('text', []))
    return respond(data)


@bp.route('/api/demos/load', methods=['GET'])
def demo_load():
    def respond(data):
        try:
            return _label_for_designer(data, demos.IMAGE_DIR)
        except OSError as e:
            current_app.logger.exception(e)
            return _fail('Failed to load the demo label', 500)
    return _demo_response(_requested_name('id'), respond, text_as_json=False)


@bp.route('/api/demos/preview', methods=['GET'])
def demo_preview():
    # As the label designer draws saved labels: a blank without a default,
    # e.g., the name Grocy sends, shows its name
    return _demo_response(_requested_name('id'), lambda data: _preview_response(data, demos.IMAGE_DIR, mark_blanks=True))


@bp.route('/api/demos/print', methods=['POST'])
def demo_print():
    return _demo_response(_requested_name('id'), lambda data: _print_stored_label(data, demos.IMAGE_DIR, with_list=True))


def _copies(images: list, count: int, collate: bool) -> list:
    """The labels of count copies of several files or pages: as sets, ABC
    ABC, collated, else grouped, AA BB CC."""
    if collate:
        return [image for _ in range(count) for image in images]
    return [image for image in images for _ in range(count)]


def _max_count(label_size=None) -> int:
    """The most labels of a job, PRINT_MAX_COUNT, but at least a whole sheet
    of labels of label_size."""
    size = label_of(label_size)
    return max(current_app.config['PRINT_MAX_COUNT'], sheets.per_sheet(size) if sheets.is_paper(size) else 0)


def _check_print_count(print_count: int, label_size=None, too_many: str = '') -> int:
    """print_count, refused where it is less than 1 or more than a job takes
    on label_size, with too_many where it is given."""
    if print_count < 1:
        raise ValueError("print_count must be greater than 0")
    max_count = _max_count(label_size)
    if print_count > max_count:
        raise ValueError(too_many or f"print_count must not exceed {max_count}")
    return print_count


def _sheet_start(value, label, settings: dict, device: str | None = None) -> int:
    """The label of a sheet of labels a job starts at: 1 where the request
    leaves it out, next where the last print on it ended, see
    printer_settings.CONTINUE_AT, of device after the jobs in its queue,
    see _going_on()."""
    per = sheets.per_sheet(label)
    value = _given(value, 1)
    if isinstance(value, str) and value.strip().lower() == 'next':
        at = _going_on(device) if device else settings.get(printer_settings.CONTINUE_AT, {})
        return min(at.get(label.identifier, 1), per)
    try:
        start = _whole(value)
    except (TypeError, ValueError):
        start = 0
    if not 1 <= start <= per:
        raise ValueError(sheets.start_problem(per))
    return start


def _sheet_options(label_size: str, get, settings: dict, device: str | None = None) -> tuple[int, bool, bool]:
    """Where a job of label_size starts on a sheet of labels, whether plain
    paper gets lines to cut along, and whether it goes on where the last
    print ended (next), see PrinterQueue.start; get(key) of the request,
    the lines as set for the printer where it leaves them out. Next on
    device is where its jobs in the queue end, see _sheet_start()."""
    label = label_of(label_size)
    if not sheets.is_paper(label):
        return 1, False, False
    start = get('sheet_start')
    goes_on = isinstance(start, str) and start.strip().lower() == 'next'
    return (_sheet_start(start, label, settings, device), _whole_or(_given(get('cut_lines'), settings.get('cut_lines')), 0) != 0, goes_on)


def _on_sheet(printer: PrinterQueue, get, settings: dict):
    """The job of printer on a sheet of labels as _sheet_options() tells."""
    printer.start, printer.cut_lines, printer.goes_on = _sheet_options(printer.label_size, get, settings, printer.device_specifier)


# The jobs on sheets of labels in the queues, by their id: the sheet, the
# label they start at, None for where the job before ends, how many labels
# they take, and whether they ended
_SHEET_JOBS: dict[str, dict] = {}
# Those of them being added to a queue, which does not know them yet
_ADDING: set[str] = set()
# Where the next print on a sheet goes on, by printer and sheet, until it is
# saved in the printer settings, see _keep_continue(); how often one was
# saved, settings read before are read again, see _under_going_on()
_GOES_ON_AT: dict[tuple[str, str], int] = {}
_saves = 0
# Held while where a sheet goes on is noted and a job on a sheet starts or
# ends, and while _going_on() reads both, so that no job counts twice
_GOING_ON = threading.Lock()


@contextlib.contextmanager
def _adding_sheet(job_id: str, sheet: dict | None):
    """Add the job of job_id to a queue, a job on a sheet known to
    _going_on() before the queue may start it. Those that ended or left the
    queue are forgotten."""
    with _GOING_ON:
        for gone in [known for known in _SHEET_JOBS if known not in _ADDING
                     and ((kept := print_queue.get(known)) is None or kept.state not in ('waiting', 'printing'))]:
            del _SHEET_JOBS[gone]
        if sheet:
            _SHEET_JOBS[job_id] = sheet
            _ADDING.add(job_id)
    try:
        yield
    except BaseException:
        with _GOING_ON:
            _SHEET_JOBS.pop(job_id, None)
        raise
    finally:
        with _GOING_ON:
            _ADDING.discard(job_id)


def _next_label(start: int, labels: int, label) -> int:
    """The label of the sheet a print goes on at after labels from start,
    on sheets of label."""
    return (start - 1 + labels) % sheets.per_sheet(label) + 1


def _noting_sheet(printer: PrinterQueue, labels: int, sheet: dict | None = None):
    """printer.process_queue(), which on a sheet of labels starts where the
    last print on it ended where asked to, worked out once the jobs before
    it printed, and notes where the next print goes on: once printed, and
    after each sheet the printer took, which it used up. sheet is the job
    as noted before a restart, see _restore()."""
    label = label_of(printer.label_size)
    if not sheets.is_paper(label) or sheets.per_sheet(label) == 1:
        return printer.process_queue
    per = sheets.per_sheet(label)
    device = printer.device_specifier

    def started(at: dict | None = None):
        if at is not None:
            printer.start = _sheet_start('next', label, {printer_settings.CONTINUE_AT: at})
        run.sheet['start'] = printer.start

    def run():
        if printer.goes_on:
            _under_going_on(device, started)
        else:
            with _GOING_ON:
                started()
        # Its sheets, the first one from its start on; each the printer took
        # before the last one is used up
        pages = 1 + -(-max(0, labels - (per - printer.start + 1)) // per)

        def sent(taken: int):
            if taken < pages:
                _note_continue(device, label.identifier, 1)
        printer.sent_pages = sent
        printed = False
        try:
            message = printer.process_queue()
            printed = not message
            return message
        finally:
            ended = lambda: run.sheet.update(ended=True)  # noqa: E731
            if printed:
                _note_continue(device, label.identifier, _next_label(printer.start, labels, label), ended)
            else:
                with _GOING_ON:
                    ended()
    run.sheet = sheet if sheet is not None else {'label_size': label.identifier, 'start': None if printer.goes_on else printer.start,
                                                 'labels': labels, 'ended': False}
    return run


def _settings_read() -> tuple[dict, int]:
    """The printer settings, see _kept_settings(), and how often where a sheet
    goes on was saved before they were read. A request reads them once while
    none is saved."""
    saves = _saves
    held = request.environ.get('labeldesigner.settings_read') if has_request_context() else None
    if held is not None and held[1] == saves:
        return held
    read = _kept_settings(), saves
    if has_request_context():
        request.environ['labeldesigner.settings_read'] = read
    return read


def _under_going_on(device: str, then, read: tuple[dict, int] | None = None):
    """then(at) under _GOING_ON, at where sheets of labels go on on device as
    the settings read keep it, see _settings_read(), read again where one
    was saved since, and as noted but not saved yet."""
    while True:
        kept, saves = read or _settings_read()
        with _GOING_ON:
            if saves == _saves:
                at = dict(printer_settings.of_printer(kept, device).get(printer_settings.CONTINUE_AT, {}))
                at.update((size, label) for (noted_on, size), label in _GOES_ON_AT.items() if noted_on == device)
                return then(at)
        read = None


def _going_on(device: str, read: tuple[dict, int] | None = None) -> dict:
    """Where the next print on each sheet of labels goes on, as kept for the
    printer, see _under_going_on(), after the jobs on sheets waiting in its
    queue and printing."""
    def with_jobs(at: dict) -> tuple[dict, list]:
        told = print_queue.line(device)
        return at, [dict(_SHEET_JOBS[job['id']]) for job in ([told['printing']] if told['printing'] else []) + told['waiting']
                    if job['id'] in _SHEET_JOBS]
    at, jobs = _under_going_on(device, with_jobs, read)
    for sheet in jobs:
        if sheet['ended']:
            continue
        start = sheet['start'] or at.get(sheet['label_size'], 1)
        at[sheet['label_size']] = _next_label(start, sheet['labels'], label_of(sheet['label_size']))
    return {size: label for size, label in at.items() if label > 1}


def _goes_on_after(device: str, sheet: dict, goes_on: bool) -> int:
    """Where the next print on the sheet of a job just queued goes on, as
    _going_on() tells it: after the labels from the start asked for while it
    waits or prints, else as _going_on() works it out, with the settings this
    request read where it went on."""
    if goes_on or sheet.get('ended'):
        return _going_on(device, _settings_read()).get(sheet['label_size'], 1)
    return _next_label(sheet['start'], sheet['labels'], label_of(sheet['label_size']))


def _note_continue(device: str, label_size: str, at: int, then=None):
    """Note where the next print on the sheet goes on, and then() with it,
    then keep it, see _keep_continue(). _going_on() tells it while it is
    written, which may wait for other settings being saved, and where it
    cannot be. The job printed whether it is kept or not."""
    with _GOING_ON:
        _GOES_ON_AT[(device, label_size)] = at
        if then:
            then()
    _keep_continue(device)


def _keep_continue(device: str, retried: bool = False):
    """Save where the sheets of device go on as noted, see
    printer_settings.continued(), and forget it then. What cannot be saved
    is tried again with the next job or status of the printer, retried not
    while other settings are saved."""
    global _saves
    with _GOING_ON:
        keys = [key for key in _GOES_ON_AT if key[0] == device]
    for key in keys:
        if retried and _SAVING.locked():
            return
        repo = _get_repo_dir()
        try:
            with _saving(repo):
                with _GOING_ON:
                    at = _GOES_ON_AT.get(key)
                if at is None:
                    continue
                data = printer_settings.continued(_kept_settings(changing=True), device, key[1], at)
                _write_atomically(os.path.join(repo, printer_settings.FILE), json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
        except (LabelsBusy, printer_settings.Broken, OSError, ValueError) as e:
            (current_app.logger.debug if retried else current_app.logger.warning)('Cannot keep where the sheet of labels goes on: %s', e)
            continue
        with _GOING_ON:
            _saves += 1
            # Unless noted again meanwhile
            if _GOES_ON_AT.get(key) == at:
                del _GOES_ON_AT[key]


def _code_kinds() -> list:
    """The kinds of codes, the 2D codes at the top, QR codes first: which
    are 2D and which levels of error correction each has."""
    return [{'type': code, 'name': codes.NAMES.get(code, code), 'two_d': code in codes.NAMES,
             'corrections': list(codes.CORRECTIONS.get(code, ()))} for code in codes.TYPES]


@bp.route('/api/barcodes', methods=['GET'])
def get_barcodes():
    return {'barcodes': codes.TYPES, 'codes': _code_kinds()}


@bp.route('/api/fonts/sample', methods=['GET'])
def font_family_sample():
    """The name of a font family drawn in its regular style, for the font
    menu of the label designer. A family that cannot draw its name, e.g. one
    of symbols, has none."""
    name = request.args.get('family', '')
    fonts = get_fonts()
    try:
        path = fonts.get_path(fonts.family_font(name))
        drawn = font_sample(path, name)
    except LookupError:
        return _fail('Not found', 404)
    if drawn is None:
        return make_response('', 204)
    response = make_response(drawn)
    response.mimetype = 'image/png'
    response.cache_control.public = True
    # One added in the Settings may be another file tomorrow; the label
    # designer asks for a family by its regular font as well
    if os.path.dirname(path) == own_fonts_folder(current_app):
        response.cache_control.no_cache = True
    else:
        response.cache_control.max_age = 86400
    response.add_etag()
    return response.make_conditional(request)


def _font_there(family: str, style: str) -> bool:
    """Whether the server has a font of family and style, also as a style of
    a family it takes into another, and one another process added just now."""
    fonts = get_fonts(fresh=True)
    return (family, style) in fonts.named or style in fonts.fonts.get(family, {})


@bp.route('/api/fonts/own', methods=['GET', 'POST'])
def fonts_own():
    """The fonts added in the Settings (GET), or add one, the file sent as
    font (POST), see own_fonts.py."""
    repo, folder = _get_repo_dir(), own_fonts_folder(current_app)
    if request.method == 'GET':
        # One the server has by the same name is not used
        fonts = get_fonts(fresh=True)
        listed = [{'id': os.path.basename(path), 'family': family, 'style': style, 'hidden': path in fonts.hidden}
                  for path, (family, style) in fonts.own.items() if own_fonts.FILE_NAME.fullmatch(os.path.basename(path))]
        return jsonify(success=True, fonts=sorted(listed, key=lambda font: (font['family'].casefold(), font['style'].casefold())))
    # A font file and the form around it, whatever MAX_CONTENT_LENGTH is
    request.max_content_length = own_fonts.MAX_BYTES + 64 * 1024
    try:
        upload = request.files.get('font')
    except RequestEntityTooLarge:
        return _fail(own_fonts.TOO_LARGE, 413)
    content = upload.read(own_fonts.MAX_BYTES + 1) if upload is not None else b''
    if len(content) > own_fonts.MAX_BYTES:
        return _fail(own_fonts.TOO_LARGE, 413)
    staged = None
    try:
        name = own_fonts.file_name(content, upload.filename if upload is not None else '')
        staged = _stage_file(repo, content)
        family, style = own_fonts.checked(staged)
        # Read again before the labels are locked, inside only where changed
        get_fonts(fresh=True)
        with _saving(repo):
            if _font_there(family, style) or os.path.exists(os.path.join(folder, name)):
                return _fail(own_fonts.THERE_ALREADY, 409)
            if len(get_fonts(fresh=True).own) >= own_fonts.MAX_FONTS:
                return _fail(own_fonts.TOO_MANY, 409)
            os.makedirs(folder, exist_ok=True)
            os.replace(staged, os.path.join(folder, name))
            staged = None
    except ValueError as e:
        return _refused('Adding a font', e, refusals.INVALID_INPUT)
    except LabelsBusy:
        return _busy()
    except OSError as e:
        current_app.logger.warning('The font could not be kept: %s', e)
        return _fail(own_fonts.NOT_KEPT, 500)
    finally:
        if staged is not None:
            with contextlib.suppress(OSError):
                os.remove(staged)
    return jsonify(success=True, font={'id': name, 'family': family, 'style': style}, font_families=get_fonts(fresh=True).families())


@bp.route('/api/fonts/own/remove', methods=['POST'])
@bp.route('/api/fonts/own/restore', methods=['POST'])
def fonts_own_remove():
    """Remove a font added in the Settings, named by its id, put aside with
    the last ones removed, or restore one of those (Undo)."""
    requested = _requested('id')
    repo = _get_repo_dir()
    folder, removed = own_fonts_folder(current_app), own_fonts.removed_of(repo)
    restoring = request.path.endswith('/restore')
    source, target = (removed, folder) if restoring else (folder, removed)
    try:
        with _saving(repo):
            # The name as the folder lists it, never the one of the request
            font = own_fonts.listed_name(source, requested)
            if font is None or not os.path.isfile(os.path.join(source, font)):
                return _fail(own_fonts.NO_SUCH_FONT, 404)
            if restoring:
                try:
                    family, style, _ = font_info(os.path.join(source, font))
                except Exception:
                    family = style = None
                if family and _font_there(family, style):
                    return _fail(own_fonts.THERE_ALREADY, 409)
                if len(get_fonts(fresh=True).own) >= own_fonts.MAX_FONTS:
                    return _fail(own_fonts.TOO_MANY, 409)
            os.makedirs(target, exist_ok=True)
            os.replace(os.path.join(source, font), os.path.join(target, font))
            if not restoring:
                _keep_removed(removed, font)
    except LabelsBusy:
        return _busy()
    except OSError as e:
        current_app.logger.warning('The font could not be %s: %s', 'put back' if restoring else 'removed', e)
        return _fail(own_fonts.NOT_RESTORED if restoring else own_fonts.NOT_REMOVED, 500)
    return jsonify(success=True, font_families=get_fonts(fresh=True).families())


def _keep_removed(removed: str, font: str):
    """Keep the fonts removed last for Undo, by when they were, font the newest;
    the others go where they can."""
    try:
        os.utime(os.path.join(removed, font))
        aside = sorted((entry for entry in os.scandir(removed) if entry.is_file()), key=lambda entry: entry.stat().st_mtime_ns, reverse=True)
    except OSError as e:
        current_app.logger.warning('The fonts removed cannot be read: %s', e)
        return
    for entry in aside[own_fonts.KEPT_REMOVED:]:
        try:
            os.remove(entry.path)
        except OSError as e:
            current_app.logger.warning('A font removed stays: %s', e)


@bp.route('/api/preview', methods=['POST'])
def preview_from_image():
    try:
        values = request.values.to_dict(flat=True)
        model, settings, device = None, {}, None
        # Made as printed: the label size and the quality the request leaves
        # out as set for its printer, the label designer sends both, and where
        # a sheet goes on
        start = values.get('sheet_start')
        if (any(values.get(key) in (None, '') for key in ('label_size', 'high_res'))
                or isinstance(start, str) and start.strip().lower() == 'next'):
            device, model = _resolved_printer(values.get('printer'), values.get('model'))
            settings = _settings_of(device)
            # Without a label size it is made for the loaded tape, as printed
            if values.get('label_size') in (None, ''):
                values = _sized(values, _loaded_tape(device, model, settings))
            values = printer_settings.for_printing(settings, model, values)
        files = request.files.to_dict(flat=True)
        # A label for each line of a list, see print_list
        listed = print_list.parse(values.pop('list', ''), _max_count(_drawn_size(values)))
        # Of a PDF the first selected page
        contrast, image_colors = _image_look(values)
        images, page_count = load_label_images(values, files, first_only=True, contrast=contrast)
        # Its image looked at once where its colors may be chosen or
        # stronger contrast suggested, see below
        look = (Look(images[0]) if images[0] is not None and _shows_image(values) and not contrast and image_colors != 'natural'
                and saturates(_drawn_size(values)) else None)
        image_colors = _resolved_colors(image_colors, _drawn_size(values), look)
        # Only its previews show the blanks still to fill in, never a label
        # printed or saved
        marks, asn = _whole_or(values.get('mark_blanks'), 0) != 0, _next_asn(values)
        started = _printed_counters(values.pop('counters', None), values) or _counter_starts(values.pop('saved', None), values)
        # As many labels as printed: the copies of the files and pages the request tells, else of those sent
        copies = _count(values.get('print_count'))
        per_copy = _count(values.get('labels_per_copy'), _labels_per_copy(values, page_count, request.files.getlist('image')))
        rows = None
        if listed:
            # Each copy prints every line of a list its count times, as printed
            files_per_copy, per_copy = per_copy, per_copy * sum(count for _, count in listed)
            if copies * per_copy > (most := _max_count(_drawn_size(values))):
                raise print_list.Refused(print_list.too_many(most))
            collate = _whole_or(values.get('collate'), _label_settings()['collate'] or 1) != 0
            _, rows = _list_labels(listed, copies, [None] * files_per_copy, collate)
        # A job printed before tells its number of labels, a page of it shows the first label only
        total = _count(values.get('total'), copies * per_copy)
        # Dates written as a label printed before wrote them, else as set
        asked = {name: values[name] for name in DATE_SETTINGS if name in values}
        dates = printer_settings.checked_label_settings(asked, ()) if asked else None
        # The labels of a list each with its line, the first one shown
        def shown(i: int) -> dict:
            return _list_filled(values, listed[rows[i]][0]) if listed else values
        label = create_label_from_request(shown(0), files, image=images[0], mark_blanks=marks, asn=asn, counter_starts=started, total=total, dates=dates,
                                          colors=image_colors)
        # Cut as printing cuts it: as set for the printer where the request names it not, of all labels of a list
        _cut_as_printed(label, values.get('printer'), values.get('model'), values, copies * per_copy,
                        lambda settings, model: _cutting(printer_settings.for_printing(settings, model, values).get if settings else values.get)[0])
        im = label.generate()
        size, state = label_of(_drawn_size(values)), None
        paper = sheets.is_paper(size)
        # The printer would refuse it, the label designer says so before; the
        # labels of a sheet lie on its page
        if not paper and (too_long := _length_problem(values, im, model, device)):
            label.warnings.append(f'{too_long}.')
        # On a roll with several labels to a page: how the copies fill the
        # last page, and the first page with them, each with its counter. Of
        # a sheet of labels the label alone, the sheet where asked for.
        if sheets.per_sheet(size) > 1 or paper:
            whole = not paper or _whole_or(values.get('whole_sheet'), 0) != 0
            # Of a whole sheet of several labels the lines to cut along as set
            # for its printer, where the request leaves them out, as printed
            lines = paper and whole and sheets.per_sheet(size) > 1
            if lines and device is None and values.get('cut_lines') in (None, ''):
                device, model = _resolved_printer(values.get('printer'), values.get('model'))
                settings = _settings_of(device)
            start, cut_lines, _ = _sheet_options(size.identifier, values.get, settings, device)
            state = sheets.fill_state(size, sheets.lying(size, im), copies, per_copy, _max_count(size.identifier), start)
            if whole:
                layouts = {}
                more = [create_label_from_request(shown(i), files, i, image=images[0], mark_blanks=marks, layouts=layouts, asn=asn, counter_starts=started,
                                                  total=total, dates=dates, colors=image_colors).generate()
                        for i in range(1, min(sheets.per_sheet(size) - (start - 1), copies * per_copy))]
                im = sheets.page_view(size, [im] + more, start - 1)
                if lines and cut_lines:
                    im = sheets.with_cut_lines(size, im)
        # The label designer shows it on the tape in the printer
        colors = _tape_colors(values) if _flag(values, 'tape_colors') else None
    except HTTPException:
        # e.g. 413 for a request larger than MAX_CONTENT_LENGTH
        raise
    except Exception as e:
        return _preview_refused(e)

    response = _preview_of(label, im, request.values.get('return_format', 'png'), colors)
    # The label designer offers to choose pages of a PDF with several
    if page_count:
        response.headers.set('X-PDF-Pages', str(page_count))
        # and shows how the selected ones print
        response.headers.set('X-PDF-Selected-Pages', str(len(selected_pdf_pages(str(values.get('pdf_pages') or ''), page_count))))
    if state:
        response.headers.set('X-Label-Sheet', json.dumps(state, separators=(',', ':')))
    # The blanks every line of a list fills, the label designer asks for the others
    if listed and _list_blanks(values):
        response.headers.set('X-List-Filled', json.dumps(_list_reaches(values, listed), separators=(',', ':')))
    # It suggests stronger contrast for a light image on the tapes of the
    # VC-500W, not for natural colors, which it would make vivid
    if look is not None and image_colors == 'vivid' and look.faint:
        response.headers.set('X-Image-Faint', '1')
    return response


def _tape_colors(values: dict) -> tuple[str, str] | None:
    """The colors of the tape and of its print a preview is shown in, as the
    last answer of its printer tells them, where the label is on that tape.
    The printer is not asked, not even for its model: the label designer
    follows it anyway."""
    printers, configured, configured_model = _known_printers()
    try:
        device = _named_device(values.get('printer') or configured, printers, configured)
    except ValueError:
        return None
    state = devices.status_cache.get(devices.lock_key(device), {})
    colors = state.get('colors') or {}
    shown = tuple((colors.get(part) or {}).get('hex') for part in ('tape', 'ink'))
    if not all(shown):
        return None
    model = drivers.canonical(values['model']) if values.get('model') else _known_model(device, printers, configured, configured_model)
    loaded = tape.in_printer(state, model, '', current_app.config['LABEL_DEFAULT_SIZE'])
    return shown if loaded.known and tape.fits(_drawn_size(values), loaded) else None


def _labels_per_copy(d: dict, page_count: int | None, uploads: list = ()) -> int:
    """The labels each copy of a label prints, as load_label_images() makes
    them: of an image label those of each of several uploads, else those of
    the one file sent or stored, of page_count pages, see _file_labels()."""
    if not _shows_image(d):
        return 1
    counts = _page_counts(uploads) if len(uploads) > 1 else [page_count]
    return sum(_file_labels(str(d.get('pdf_pages') or ''), count) for count in counts)


def _count(value, default: int = 1) -> int:
    """A count the preview only tells about, default where it is no whole
    number of at least 1."""
    try:
        count = _whole_or(value, default)
    except (TypeError, ValueError):
        return default
    return count if count >= 1 else default


def _length_problem(values: dict, im, model: str | None = None, device: str | None = None) -> str:
    """Why the printer of a request refuses the label im as too long, or an
    empty string, also where the request names no printer it knows. model
    and device are those _resolved_printer() found where the request was
    resolved."""
    if model is None:
        try:
            device, model = _printer(values.get('printer') or '', values.get('model'), quiet=True)
        except ValueError:
            return ''
    label_size = _drawn_size(values)
    high_res = _high_res(values)
    across = _get_label_dimensions(label_size, high_res)[0]
    along = im.height if im.width == across else im.width
    return drivers.for_model(model).length_problem(model, along, high_res, device or '', label_size)


def _preview_refused(error: Exception):
    """The answer to a preview that cannot be made: a fixed message, the
    details are in the log."""
    _log_refused_request('Preview', error)
    message, status = refusals.message(error, refusals.PREVIEW_FAILED), 413 if isinstance(error, TextTooLong) else 400
    # Of the list, not of the label: the label designer tells it as it is
    if isinstance(error, print_list.Refused):
        return make_response(jsonify({'success': False, 'message': message, 'of': 'list'}), status)
    return _fail(message, status)


# The X-Label-Parts header at most, in bytes: nginx takes 4 KB of headers by
# default, the others need some of them
MAX_PARTS_HEADER = 2048
MAX_COLORS_HEADER = 512


def _preview_of(label: SimpleLabel, im, return_format: str, colors: tuple[str, str] | None = None):
    """The response with the preview im of label, as PNG or base64
    (return_format), with what it tells about the label. With colors, of the
    tape and of its print, it is shown in them, see tape.in_colors()."""
    if colors:
        im = tape.in_colors(im, *colors)
    # Gray as printed on white, also white on black
    neutral = not colors or all(c.lower() in ('#ffffff', '#000000') for c in colors)
    response_data = image_to_png_bytes(im, gray=not label.in_color and neutral)
    if return_format == 'base64':
        response_data = base64.b64encode(response_data)
        content_type = 'text/plain'
    else:
        content_type = 'image/png'
    response = make_response(response_data)
    response.headers.set('Content-type', content_type)
    _label_headers(response, label)
    # For the label designer to show the tape around the label alike
    if colors:
        response.headers.set('X-Label-Tape-Colors', ','.join(colors))
    return response


def _label_headers(response, label: SimpleLabel):
    """What a preview tells about the label made, for /api/preview and the
    previews of saved and demo labels alike."""
    # Of which printed_colors tell how the printer changes its colors
    response.headers.set('X-Label-Size', label.label_size)
    # The colors its image prints in where the printer saturates it, also
    # as chosen for one left to it
    if label.image is not None and label.label_content in IMAGE_CONTENTS and saturates(label.label_size):
        response.headers.set('X-Image-Colors', label.image_colors)
    # e.g. text that does not fit on the label, shown by the label designer
    if label.warnings:
        response.headers.set('X-Label-Warning', ' '.join(label.warnings))
    # The orientation setting has no effect, the label designer says so
    if label.auto_orientation:
        response.headers.set('X-Label-Orientation', 'auto')
    # The distance between image or code and text, shown by the label
    # designer next to its setting
    if label.image_text_gap:
        response.headers.set('X-Label-Image-Text-Gap', str(label.image_text_gap))
    # Where the image or code went, shown by the label designer with its
    # setting
    if label.image_side:
        response.headers.set('X-Label-Image-Position', label.image_side)
    # The order of its parts as laid out, shown by the label designer with
    # its setting
    if label.parts_order:
        response.headers.set('X-Label-Parts-Order', ','.join(label.parts_order))
        response.headers.set('X-Label-Parts-Direction', label.parts_direction)
    # Where its lines, code and image are, for the label designer to pick one
    # with a click. Left out for many lines: proxies take a few KB of headers.
    parts = json.dumps(label.parts, separators=(',', ':'), sort_keys=False)
    if len(parts) <= MAX_PARTS_HEADER:
        response.headers.set('X-Label-Parts', parts)
    # The lines that are rows of a table, which have its lines
    if label.table_rows:
        response.headers.set('X-Label-Table-Rows', ','.join(map(str, label.table_rows)))
    # Colors the tape prints otherwise, for the label designer to say so
    colors = json.dumps(label.printed_as, separators=(',', ':'))
    if label.printed_as and len(colors) <= MAX_COLORS_HEADER:
        response.headers.set('X-Label-Colors', colors)


# Description of the API (OpenAPI), kept next to the routes it describes
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'openapi.json'), encoding='utf-8') as _spec_file:
    OPENAPI_SPEC = json.load(_spec_file)


@bp.route('/api/openapi.json', methods=['GET'])
def openapi_spec():
    return jsonify(OPENAPI_SPEC)


# The folders of labels whose printer settings the drivers were told, all
# of them once, see Driver.note_settings()
_NOTED: set[str] = set()


@bp.route('/api/printer_status', methods=['GET'])
def get_printer_status():
    # Printers on Bluetooth that did not answer are looked for only when asked,
    # as the label designer loads and as its list of printers opens
    look = request.args.get('look')
    if look in devices.LOOKS:
        look_again(look)
    added = _added_printers()
    kept = _kept_settings()
    # Also before the first status after a restart: a Twin Turbo is asked for
    # the roll chosen, also one the search finds
    repo = _get_repo_dir()
    if repo not in _NOTED:
        _NOTED.add(repo)
        for device, settings in printer_settings.by_device(kept).items():
            drivers.note_settings(device, settings)
    for device in [device for device, _ in _configured_devices()] + [device for _, device, _ in added]:
        drivers.note_settings(device, printer_settings.of_printer(kept, device))
    # One printer, e.g. on USB, which the label designer asks every 2 s
    if 'printer' in request.args:
        one = status_of_printer(current_app.config, request.args['printer'], added)
        if one is None:
            return {'message': 'No such printer'}, 404
        status = {'printers': [dict(one)]}
        told = status['printers']
    else:
        status = get_ptr_status(current_app.config, added)
        # Copies, the search keeps the states the printers told
        status['printers'] = [dict(printer) for printer in status.get('printers', [])]
        told = [status] + status['printers']
        # Label printers found that no driver prints on, with their report
        status['unknown'] = [unknown.entry(found, current_app.extensions['build']) for found in unknown_printers(current_app.config)]
    _described(told)
    return status


def _described(told: list[dict]):
    """Adds what the server keeps and knows of each printer to its status:
    its settings, the tape it prints on, its queue and job."""
    read = _settings_read()
    kept = read[0]
    demo = _demo_model(kept)
    settings_told, owns = {}, {}
    # The VC-500W prints in color, the label designer then offers colors
    for printer in told:
        path = printer.get('path') or ''
        if path == 'simulation':
            printer.update(model=demo, red_support=drivers.for_model(demo).colors(demo) == 'red')
        model = printer.get('model')
        printer['color_support'] = drivers.for_model(model).colors(model) == 'color'
        # The colors of the tape and of its print, empty where the printer does not tell them
        printer['colors'] = printer.get('colors') or {}
        # Asked by the label designer every 2 s where that costs nothing
        printer['follow'] = drivers.for_model(model).followed(path, model)
        # Its connection can be closed after each use, see the setting save_energy
        printer['can_save_energy'] = drivers.for_model(model).keeps_connection(path, model)
        # Once for each printer: the one the status tells at its top is listed too
        whose = path, model
        if whose not in settings_told:
            settings_told[whose] = _settings_told(read, path, model)
        printer['settings'] = dict(settings_told[whose])
        drivers.for_model(model).note_settings(path, printer['settings'])
        printer.update(_as_set(printer, model, printer['settings']))
        # What the printer told of itself beyond its model, e.g. no cutter
        if whose not in owns:
            owns[whose] = _own_caps(path, model, printer['settings'])
        own = owns[whose]
        if own:
            printer['caps'] = own
        # Labels are shown and printed on the tape in the printer
        printed_on = _tape_of(printer, model, printer['settings'])
        printer['tape'] = tape.describe(printed_on)
        if kind := _calibration_kind(model, printed_on.id):
            printer.update(calibration=printer_settings.calibration_of(kept, path), **kind)
        printer['takes'] = tape.takes(model)
        printer['hint'], printer['roll_left'] = devices.hint(printer), devices.roll_left(printer)
        # What /api/feed does with that tape, where the model offers it
        feed = _feed_kind(model, printed_on.id, own) if model in drivers.MODELS else ''
        if feed:
            printer['feed'] = feed
        # Labels of its sheet in the paper an office printer leaves blank
        sheet = label_of(printed_on.id)
        if printer.get('paper_margin') and sheets.is_paper(sheet) and sheets.edge(sheet) < printer['paper_margin']:
            printer['blank_edge'] = max(1, round(printer['paper_margin']))
        # The label size of that tape, for API users
        printer['label_size'], printer['label_size_assumed'] = printed_on.id, printed_on.assumed
        if path:
            printer['queue'] = print_queue.summary(path)
        # A job of this server, added to what the printer tells of it
        job = progress.state(path) if path else None
        if job:
            printer['job'] = dict(printer.get('job') or {}, **job)


def _calibration_kind(model: str, label_size: str) -> dict:
    """calibration_kind of a printer of the model that offers calibration,
    printing on label_size: empty where its labels cannot be calibrated,
    e.g. a sheet of one label."""
    if model in drivers.MODELS and drivers.for_model(model).capabilities(model)['calibration']:
        return {'calibration_kind': drivers.for_model(model).calibration_kind(model, label_size)}
    return {}


@bp.route('/api/problem_report', methods=['GET'])
def problem_report_route():
    """The details a problem report needs and the bug form on GitHub with
    them filled in. Nothing is sent from here, the user opens the form."""
    # Copies, the search keeps the states the printers told
    printers = [dict(printer) for printer in get_ptr_status(current_app.config, _added_printers()).get('printers', [])]
    configured = {current_app.config['PRINTER_PRINTER']} | {device for _, device, _ in configured_printers(current_app.config)}
    # The demo printer listed by itself only where nothing else is listed
    if 'simulation' not in configured:
        printers = [p for p in printers if not is_simulation(p.get('path'))] or printers
    _described(printers)
    details = problem_report.details(current_app.extensions['build'], printers)
    return jsonify({'details': details, 'text': problem_report.text(details), 'url': problem_report.url(details)})


def _queue(model: str, device: str, label_size: str, kept: dict | None = None, settings: dict | None = None) -> PrinterQueue:
    """A print queue for the printer, resolved before, its labels moved as
    it is calibrated, found as set for it and printed on the roll chosen.
    kept and settings: the printer settings and those of the printer as the
    request read them, see printer_settings.of_printer(), else read here."""
    queue = PrinterQueue(model=model, device_specifier=device, label_size=label_size, resolved=True)
    kept = _kept_settings() if kept is None else kept
    calibration = printer_settings.calibration_of(kept, device)
    queue.offset = (calibration['across'], calibration['along'])
    settings = printer_settings.of_printer(kept, device, model) if settings is None else settings
    queue.sensing, queue.side = settings.get('sensing'), settings.get('side')
    queue.cutter = settings.get('cutter') == '1'
    return queue


def _kept_settings(changing: bool = False) -> dict:
    """The settings of the printers kept on the server, see printer_settings.
    A file that cannot be read raises OSError when changing, one that holds
    no settings printer_settings.Broken: it is kept with the settings of the
    other printers."""
    try:
        with open(os.path.join(_get_repo_dir(), printer_settings.FILE), encoding='utf-8') as fh:
            content = fh.read()
    except FileNotFoundError:
        content = ''
    except UnicodeDecodeError:
        content = None
    except OSError as e:
        if changing:
            raise
        current_app.logger.warning('Cannot read the settings of the printers: %s', e)
        return {'printers': {}}
    if changing and (content is None or not printer_settings.readable(content)):
        raise printer_settings.Broken()
    data = printer_settings.parsed(content or '')
    _note_saving_energy(data)
    return data


def _note_saving_energy(data: dict):
    """Which printers save energy, the connections kept to them closing soon
    once they do, see transports.saving_changed()."""
    saving = printer_settings.saving_energy(data)
    if saving != devices.saving_energy:
        devices.saving_energy = saving
        transports.saving_changed()


def _broken():
    current_app.logger.warning('The settings of the printers in %s are not valid, they were left as they are', printer_settings.FILE)
    return _fail(printer_settings.BROKEN, 500)


def _settings_of(device: str) -> dict:
    """The settings of a printer, see printer_settings.of_printer(). A request
    reads them once: the key of a printer on USB reads its device ID."""
    return printer_settings.of_printer(_kept_settings(), device)


def _as_set(state: dict, model: str, settings: dict) -> dict:
    """The status of a printer with its roll as set in its settings, see
    diecut.as_set(), where it is told how it finds the labels."""
    return diecut.as_set(state, settings.get('sensing')) if printer_settings.told_how(model) else state


def _tape_of(state: dict, model: str, settings: dict) -> tape.Tape:
    """The tape a printer of the model prints on, as its status state tells
    it, else the one set by hand in its settings, see tape.in_printer(). Of
    a printer told how it finds the labels with its roll as set, none while
    nothing is."""
    found = tape.in_printer(_as_set(state, model, settings), model, settings.get('label_size', ''),
                            current_app.config['LABEL_DEFAULT_SIZE'])
    told = printer_settings.told_how(model) and settings.get('sensing') in diecut.SENSINGS
    return dataclasses.replace(found, roll=diecut.ROLLS[settings['sensing']]) if told else found


def _loaded_tape(device: str, model: str, settings: dict) -> tape.Tape:
    """The tape in the printer a label prints on, as the status tells it, else
    the one set by hand in its settings, see _tape_of(). The model is
    the one _resolved_printer() found. The device ? prints on the simulator.
    Only this printer is asked, and only where its driver tells the tape,
    its last answer where it does not answer and for a moment after, see
    devices.unreachable(). A printer asked for its model in this request is
    not asked again, see _told_model()."""
    device = 'simulation' if is_simulation(device) else device
    state = {}
    if device != 'simulation' and drivers.for_model(model).reports_tape:
        state = g.get('told_states', {}).get(device)
        if state is None and devices.unreachable(device):
            # Not asked again a moment after it could not be reached, the job tries it
            state = devices.failed_printer_state(device, TimeoutError(), model)
        elif state is None:
            try:
                state = device_state(device, model)
            except Exception as e:
                current_app.logger.warning('Printer status unavailable', exc_info=True)
                state = devices.failed_printer_state(device, e, model)
            if state.get('status_type') == devices.FAILED_STATUS_TYPE:
                # E.g. switched off: the prints of the next moment do not wait for it
                devices.note_unreached(device)
    return _tape_of(state, model, settings)


def _settings_told(read: tuple[dict, int], device: str, model: str) -> dict:
    """The settings of device as read, see _settings_read(), with where its
    sheets of labels go on once the jobs in its queue printed, see
    _going_on(), left out where its model takes no sheets."""
    settings = printer_settings.of_printer(read[0], device, model)
    on_sheets = device and model in drivers.MODELS and drivers.for_model(model).capabilities(model)['sheets']
    if on_sheets:
        _keep_continue(device, retried=True)
    if on_sheets and (going_on := _going_on(device, read)):
        settings[printer_settings.CONTINUE_AT] = going_on
    else:
        settings.pop(printer_settings.CONTINUE_AT, None)
    return settings


def _sized(data: dict, loaded: tape.Tape) -> dict:
    """data with a label size: one left out or empty is that of the loaded
    tape where it is known, else LABEL_DEFAULT_SIZE as the printer's size of
    that paper, see tape.same_paper(). The size set by hand counts only as
    the loaded tape, see tape.in_printer(), not as one
    printer_settings.for_printing() fills in."""
    if data.get('label_size') not in (None, ''):
        return data
    default = tape.same_paper(current_app.config['LABEL_DEFAULT_SIZE'], loaded.model)
    return {**data, 'label_size': loaded.id if loaded.known else default}


@bp.route('/api/settings', methods=['GET', 'POST'])
def printer_settings_route():
    """The settings of a printer, the common ones with its own. POST changes
    only the ones named, an empty value removes one, and answers all."""
    # JSON numbers and true or false as for printing, e.g. 62 or 0, other
    # values as text, refused like a wrong one
    values = {name: str(int(value)) if isinstance(value, (bool, int)) else
              value if value is None or isinstance(value, str) else str(value)
              for name, value in {**request.values.to_dict(), **_json_body()}.items()}
    try:
        requested = values.pop('printer', None), values.pop('model', None)
        if request.method == 'GET':
            device, model = _printer(*requested)
            # As the status tells them, after the jobs in the queue
            return jsonify(_settings_told(_settings_read(), device, model))
        # Checked against the model the prints use
        device, model = _resolved_printer(*requested)
        changes = printer_settings.checked(values, model, is_simulation(device),
                                           drivers.for_model(model).keeps_connection(device, model), _own_caps(device, model, {}))
        repo = _get_repo_dir()
        switch_off = changes.get('switch_off')
        with _one_switch_off(device, switch_off) as turn:
            if not turn:
                return _fail(BRIEFLY_BUSY, 503)
            if switch_off:
                # Refused untold where it could not be kept, e.g. one printer too many
                printer_settings.changed(_kept_settings(changing=True), device, changes)
            # Told first, outside the lock of the saves, which the printer may
            # hold up; it keeps it, the others are kept whatever it answers
            problem = tell_switch_off(device, model, switch_off) if switch_off else ''
            told = switch_off and not problem and not is_simulation(device)
            if problem:
                changes.pop('switch_off')
            try:
                if changes:
                    with _saving(repo):
                        # As of the settings read here, see _settings_read()
                        saves = _saves
                        data = printer_settings.changed(_kept_settings(changing=True), device, changes)
                        if printer_settings.DEMO_MODEL in changes:
                            model = _demo_model(data)
                            data = printer_settings.fitted(data, device, model, current_app.config['LABEL_DEFAULT_SIZE'])
                        _write_atomically(os.path.join(repo, printer_settings.FILE),
                                          json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
                        _note_saving_energy(data)
            except (LabelsBusy, printer_settings.Broken, OSError, ValueError) as e:
                if not told:
                    raise
                current_app.logger.warning('%s took when to switch off, but the settings were not saved: %s', device, e)
                return _fail(SWITCHED_NOT_KEPT, 500)
        if problem:
            kept = {'settings': _settings_told((data, saves), device, model)} if changes else {}
            # A text that is not listed is no invalid input
            message = refusals.message(RuntimeError(problem), NOT_SWITCHED_LOGGED)
            return make_response(jsonify({'success': False, 'message': message, **kept}), 503 if problem in (BUSY, BRIEFLY_BUSY) else 502)
    except LabelsBusy:
        return _busy()
    except printer_settings.Broken:
        return _broken()
    except OSError as e:
        current_app.logger.warning('Cannot save the settings of the printers: %s', e)
        return _fail(refusals.SETTINGS_NOT_SAVED, 500)
    except ValueError as e:
        return _refused('Saving the settings', e, refusals.INVALID_INPUT)
    # As the status tells them, after the jobs in the queue
    settings = _settings_told((data, saves), device, model)
    drivers.for_model(model).note_settings(device, settings)
    # Shown at once, from the last answer of the printer: asking it may take
    # long, the next status asks it
    last = devices.status_cache.get(devices.lock_key(device), {})
    loaded = _tape_of(last, model, settings)
    # The demo printer of another model prints as it, on the labels it takes
    shown = {'model': model, 'takes': tape.takes(model)} if printer_settings.DEMO_MODEL in changes else {}
    return jsonify({'success': True, 'settings': settings, 'tape': tape.describe(loaded), **shown, **_calibration_kind(model, loaded.id)})


@contextlib.contextmanager
def _one_switch_off(device: str, switch_off: str | None):
    """Whether it is the turn of a change of when the printer at device
    switches off, one at a time in this process, the one worker of the server
    (docker-entrypoint.sh), the printer then keeps what is kept here; any
    other change at once. Not where another takes longer than
    SAVE_LOCK_TIMEOUT."""
    if not switch_off:
        yield True
        return
    lock = _switching.setdefault(devices.lock_key(device), threading.Lock())
    turn = lock.acquire(timeout=SAVE_LOCK_TIMEOUT)
    try:
        yield turn
    finally:
        if turn:
            lock.release()


def _label_settings() -> dict:
    """The label settings kept on the server, see
    printer_settings.label_settings(), read once per request: the copies of
    a job are made alike."""
    if not has_request_context():
        return printer_settings.label_settings(_kept_settings(), get_fonts().family_names())
    if 'labeldesigner.label_settings' not in request.environ:
        request.environ['labeldesigner.label_settings'] = printer_settings.label_settings(_kept_settings(), get_fonts().family_names())
    return request.environ['labeldesigner.label_settings']


@bp.route('/api/settings/labels', methods=['GET', 'POST'])
def label_settings_route():
    """The settings of labels, the same for every browser and the API: how
    dates are written and the language of their names, the order of copies
    of several files and the font of new labels. POST changes only the ones
    named, an empty value removes one, and answers all."""
    if request.method == 'GET':
        return jsonify(_label_settings())
    # JSON numbers and true or false as for printing, e.g. 0
    values = {name: str(int(value)) if isinstance(value, (bool, int)) else
              value if value is None or isinstance(value, str) else str(value)
              for name, value in {**request.values.to_dict(), **_json_body()}.items()}
    try:
        changes = printer_settings.checked_label_settings(values, get_fonts().family_names())
        repo = _get_repo_dir()
        with _saving(repo):
            data = printer_settings.changed_label_settings(_kept_settings(changing=True), changes)
            _write_atomically(os.path.join(repo, printer_settings.FILE),
                              json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
    except LabelsBusy:
        return _busy()
    except printer_settings.Broken:
        return _broken()
    except OSError as e:
        current_app.logger.warning('Cannot save the label settings: %s', e)
        return _fail(refusals.LABEL_SETTINGS_NOT_SAVED, 500)
    except ValueError as e:
        return _refused('Saving the label settings', e, refusals.INVALID_INPUT)
    # Not kept from now on, those kept go too
    if changes.get('history') == '0':
        clear_demo_pictures(queued_too=True)
        try:
            print_store.clear()
        except OSError as e:
            current_app.logger.warning('The printed labels could not be cleared: %s', e)
            return _fail(print_store.NOT_CLEARED, 500)
    return jsonify({'success': True, 'settings': printer_settings.label_settings(data, get_fonts().family_names())})


def _add_mode() -> str:
    """ADD_PRINTERS: local, any or off, off for a value it does not know."""
    mode = current_app.config.get('ADD_PRINTERS')
    if isinstance(mode, str) and mode.strip().lower() in reach.MODES:
        return mode.strip().lower()
    current_app.logger.warning('ADD_PRINTERS is local, any or off, not %r: adding printers is off', mode)
    return 'off'


def _added(kept: dict | None = None) -> list[dict]:
    """The printers added in the Settings, see printer_settings.added(),
    without those at an address that cannot be added, e.g. edited by hand."""
    def addable(address):
        try:
            return adding.address_of(address) == address
        except ValueError:
            return False
    return [entry for entry in printer_settings.added(_kept_settings() if kept is None else kept) if addable(entry['address'])]


def _configured_devices() -> list[tuple[str, str]]:
    """(device, name) of each printer the configuration names."""
    configured = [(device, name) for _, device, name in configured_printers(current_app.config)]
    if not configured and current_app.config['PRINTER_PRINTER'] not in ('?', 'simulation'):
        configured.append((current_app.config['PRINTER_PRINTER'], ''))
    return configured


def _added_printers() -> list[tuple[str, str, str]]:
    """The printers added in the Settings as (model, device, name), none while
    ADD_PRINTERS is off. Every connection to their hosts is checked from now
    on, but to hosts the configuration names too: they are its choice."""
    mode = _add_mode()
    printers = [] if mode == 'off' else [(e['model'], e['address'], e['name']) for e in _added()]
    configured = {adding.host_of(device) for device, _ in _configured_devices()}
    reach.watch({adding.host_of(device) for _, device, _ in printers} - configured - {None}, mode)
    return printers


def _listed_as(address: str, added: list[dict]) -> str | None:
    """The name, else the address, of the configured or added printer at
    address, None if there is none."""
    key = devices.lock_key(address)
    every = _configured_devices() + [(entry['address'], entry['name']) for entry in added]
    return next((name or device for device, name in every if devices.lock_key(device) == key), None)


@bp.route('/api/printers/added', methods=['GET'])
def added_printers():
    """The printers added in the Settings, whether they are used, and what
    ADD_PRINTERS allows."""
    mode = _add_mode()
    return jsonify({'mode': mode, 'allows': adding.ALLOWS[mode],
                    'printers': [dict(entry, used=mode != 'off') for entry in _added()]})


@bp.route('/api/printers/identify', methods=['POST'])
def identify_printer():
    """What answers at an address, without keeping it: the printer, its tape
    and state, and whether it is listed already."""
    try:
        found = adding.identify({**request.values.to_dict(), **_json_body()}.get('address') or '', _add_mode())
    except adding.Untold as e:
        return _untold('Identifying a printer', e)
    except Exception as e:
        return _refused('Identifying a printer', e, adding.NOT_ASKED)
    state = found.pop('state')
    found.update(errors=state.get('errors') or [], status_type=state.get('status_type') or '',
                 tape=tape.describe(_tape_of(state, found['model'], {})), listed=_listed_as(found['address'], _added()),
                 colors=state.get('colors') or {}, device_name=state.get('device_name') or '')
    return jsonify({'success': True, 'printer': found})


@bp.route('/api/printers/add', methods=['POST'])
def add_printer():
    """Add the printer at an address, with a name, once it is known what it
    is, or as the model given where it tells nothing of itself. It is kept
    with the printer settings."""
    values = {**request.values.to_dict(), **_json_body()}

    def checked(added: list[dict], addresses: list[str], name: str) -> str:
        """The name, ValueError where another printer has it or one of the
        addresses."""
        if any(_listed_as(address, added) is not None for address in addresses):
            raise ValueError(adding.ALREADY)
        return adding.name_of(name, [n for _, n in _configured_devices()] + [e['name'] for e in added])
    try:
        if _add_mode() == 'off':
            raise ValueError(adding.OFF)
        # Before the printer is asked
        kept = _kept_settings(changing=True)
    except printer_settings.Broken:
        return _broken()
    except OSError as e:
        current_app.logger.warning('Cannot read the settings of the printers: %s', e)
        return _fail(refusals.SETTINGS_NOT_SAVED, 500)
    except ValueError as e:
        return _refused('Adding a printer', e, refusals.INVALID_INPUT)
    try:
        typed = values.get('address') or ''
        # A host alone may also be a printer it shares over USB/IP
        addresses = [address for address in (adding.shared_at(typed), adding.address_of(typed)) if address]
        name = checked(_added(kept), addresses, values.get('name'))
        imported = any(usbip.is_address(address) and usbip.connected(address) for address in addresses)
        found = adding.identify(typed, _add_mode(), keep=True, model=values.get('model') or '')
    except adding.Untold as e:
        return _untold('Adding a printer', e)
    except Exception as e:
        return _refused('Adding a printer', e, adding.NOT_ASKED)
    repo = _get_repo_dir()
    try:
        with _saving(repo):
            data = _kept_settings(changing=True)
            # Again, another request may have added it meanwhile; a VC-500W
            # given as tcp:// is kept as vc500w://
            checked(_added(data), [found['address']], name)
            data = printer_settings.with_added(data, found['address'], found['model'], name)
            _write_atomically(os.path.join(repo, printer_settings.FILE),
                              json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
    except Exception as e:
        # It was imported only to be added
        if usbip.is_address(found['address']) and not imported:
            usbip.disconnect(found['address'])
        if isinstance(e, LabelsBusy):
            return _busy()
        if isinstance(e, printer_settings.Broken):
            return _broken()
        if isinstance(e, ValueError):
            return _refused('Adding a printer', e, refusals.INVALID_INPUT)
        current_app.logger.warning('Cannot save the added printer: %s', e)
        return _fail(refusals.SETTINGS_NOT_SAVED, 500)
    return jsonify({'success': True, 'printer': {'address': found['address'], 'model': found['model'], 'name': name}})


def _untold(what: str, error: adding.Untold):
    """The refusal for a network printer that tells nothing of itself, with
    the models it can be added as unless it is listed already."""
    _log_refused_request(what, error)
    if _listed_as(error.address, _added()) is not None:
        return _fail(adding.ALREADY, 400)
    return make_response(jsonify({'success': False, 'message': adding.NO_PRINTER, 'models': list(error.models)}), 400)


@bp.route('/api/printers/remove', methods=['POST'])
def remove_printer():
    """Remove a printer added in the Settings, named by its address or its
    name. Configured printers stay."""
    wanted = str({**request.values.to_dict(), **_json_body()}.get('printer') or '').strip()
    repo = _get_repo_dir()
    try:
        with _saving(repo):
            data = _kept_settings(changing=True)
            entry = next((e for e in _added(data) if e['address'] == wanted or e['name'] and e['name'].casefold() == wanted.casefold()), None)
            if entry is None:
                raise ValueError(adding.NOT_ADDED)
            data = printer_settings.without_added(data, entry['address'])
            _write_atomically(os.path.join(repo, printer_settings.FILE),
                              json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
    except LabelsBusy:
        return _busy()
    except printer_settings.Broken:
        return _broken()
    except OSError as e:
        current_app.logger.warning('Cannot remove the added printer: %s', e)
        return _fail(refusals.SETTINGS_NOT_SAVED, 500)
    except ValueError as e:
        return _refused('Removing a printer', e, refusals.INVALID_INPUT)
    # Where its sheets go on goes with it, also where that was not saved
    with _GOING_ON:
        for key in [key for key in _GOES_ON_AT if key[0] == entry['address']]:
            del _GOES_ON_AT[key]
    # Let go, unless the configuration names it too
    if _listed_as(entry['address'], []) is None:
        devices.forget(entry['address'])
        if usbip.is_address(entry['address']):
            usbip.disconnect(entry['address'])
    return jsonify({'success': True})


def _millimeters(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(printer_settings.CALIBRATION_MESSAGE) from None


@bp.route('/api/calibration', methods=['GET', 'POST'])
def calibration_route():
    """The calibration of the print position of a printer. POST sets it from
    the numbers read left and right on a calibration label printed with
    across and along (as kept if left out), or moves it to across and along,
    or notes the roll it holds for. With save=0 it only answers what that
    gives, e.g. for the label designer before the user saves."""
    values = {**request.values.to_dict(), **_json_body()}
    try:
        device, model, driver = _calibrating(values)
        if request.method == 'GET':
            kept = _kept_settings()
            label_size = values.get('label_size') or _loaded_tape(device, model, printer_settings.of_printer(kept, device)).id
            kind = driver.calibration_kind(model, label_size)
            # Why a sheet has none, e.g. of one label, for the label designer to tell
            why = {'message': printer_settings.NO_LABEL_CALIBRATION} if not kind and driver.capabilities(model)['sheets'] else {}
            return jsonify({**printer_settings.calibration_of(kept, device), 'kind': kind, **why})
        # Numbers read on the label are given on both sides, none left empty
        if any(name in values and values[name] in (None, '') for name in ('left', 'right')):
            raise ValueError(printer_settings.CALIBRATION_MESSAGE)
        given = {name: _millimeters(values[name]) for name in ('left', 'right', 'across', 'along', 'read_across', 'read_along')
                 if values.get(name) not in (None, '')}
        roll, shift = values.get('roll') or None, None

        def worked_out(kept: dict) -> tuple[float, float, str | None]:
            nonlocal shift
            across, along = given.get('across', kept['across']), given.get('along', kept['along'])
            if 'left' in given or 'right' in given:
                if 'left' not in given or 'right' not in given:
                    raise ValueError(printer_settings.CALIBRATION_MESSAGE)
                shift = printer_settings.from_readings(given['left'], given['right'])
                across = round((across - shift) * 4) / 4
            elif 'read_across' in given or 'read_along' in given:
                # Read on a test sheet: where the cut crosses each scale
                across, along = printer_settings.from_test_sheet(across, along, given.get('read_across', 0), given.get('read_along', 0))
            elif not given and not roll:
                raise ValueError(printer_settings.CALIBRATION_MESSAGE)
            return across, along, roll or kept['roll']
        if str(values.get('save', '1')).lower() in ('0', 'false'):
            across, along, roll = worked_out(printer_settings.calibration_of(_kept_settings(), device))
            printer_settings.checked_offsets(across, along, roll)
            return jsonify({'success': True, 'calibration': {'across': across, 'along': along, 'roll': roll}, 'shift': shift})
        repo = _get_repo_dir()
        with _saving(repo):
            data = _kept_settings(changing=True)
            data = printer_settings.calibrated(data, device, *worked_out(printer_settings.calibration_of(data, device)))
            _write_atomically(os.path.join(repo, printer_settings.FILE),
                              json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
    except LabelsBusy:
        return _busy()
    except printer_settings.Broken:
        return _broken()
    except OSError as e:
        current_app.logger.warning('Cannot save the calibration of the printer: %s', e)
        return _fail(refusals.SETTINGS_NOT_SAVED, 500)
    except ValueError as e:
        return _refused('Calibrating', e, refusals.INVALID_INPUT)
    return jsonify({'success': True, 'calibration': printer_settings.calibration_of(data, device), 'shift': shift})


def _calibrating(values: dict) -> tuple[str, str, object]:
    """The device, model and driver of the printer a request names, which
    has to offer calibration."""
    device, model = _resolved_printer(values.pop('printer', None), values.pop('model', None))
    driver = drivers.for_model(model)
    if not driver.capabilities(model)['calibration']:
        raise ValueError(printer_settings.NO_CALIBRATION)
    return device, model, driver


@bp.route('/api/calibration/print', methods=['POST'])
def print_calibration():
    """Print the calibration label for the roll in the printer, moved as
    kept for it or by across and along not saved yet."""
    values = {**request.values.to_dict(), **_json_body()}
    try:
        device, model, driver = _calibrating(values)
        label_size = values.get('label_size') or _loaded_tape(device, model, _settings_of(device)).id
        if not driver.calibration_kind(model, label_size):
            raise ValueError(printer_settings.NO_LABEL_CALIBRATION)
        queue = _queue(model, device, label_size)
        offsets = {name: _millimeters(values[name]) for name in ('across', 'along') if values.get(name) not in (None, '')}
        if offsets:
            queue.offset = (offsets.get('across', queue.offset[0]), offsets.get('along', queue.offset[1]))
            printer_settings.checked_offsets(*queue.offset)
    except Exception as e:
        return _refused('Printing the calibration label', e, refusals.PRINT_FAILED)
    return _queued(queue, run=queue.print_calibration, title='Calibration label', source=_job_source('calibration'), labels=1,
                   recipe={'kind': 'calibration', 'offset': list(queue.offset)})


# The title of the job of /api/feed in the queue, as the label designer names its button
FEED_TITLES = {'cut': 'Feed and cut', 'cut_paper': 'Feed and cut', 'cut_label': 'Feed one label', 'label': 'Feed one label',
               'paper': 'Feed paper'}


# What a feed of each kind does on a printer without a cutter
UNCUT_FEEDS = {'cut': 'paper', 'cut_paper': 'paper', 'cut_label': 'label'}


def _own_caps(device: str, model: str, settings: dict) -> dict:
    """What a printer told of itself beyond its model, e.g. no cutter, see
    Driver.device_capabilities(), and no cutter where its cutter is an
    option not set attached."""
    own = dict(drivers.for_model(model).device_capabilities(device, model)) if model in drivers.MODELS else {}
    if printer_settings.cutter_option(model) and settings.get('cutter') != '1':
        own['cutter'] = False
    return own


def _feed_kind(model: str, label_size: str, own: dict) -> str:
    """What /api/feed does on the printer, see Driver.feed_kind(): one
    without a cutter only feeds, as it told (own) or is set, see
    _own_caps()."""
    kind = drivers.for_model(model).feed_kind(model, label_size)
    if own.get('cutter') is False:
        return UNCUT_FEEDS.get(kind, kind)
    return kind


@bp.route('/api/feed', methods=['POST'])
def feed_paper():
    """Feed the paper of a printer and cut it, e.g. to cut off the last label
    of a job printed without a cut, or feed one label, as the driver does
    on the roll in the printer, see Driver.feed_kind()."""
    values = {**request.values.to_dict(), **_json_body()}
    try:
        device, model = _resolved_printer(values.get('printer'), values.get('model'), ask=True)
        # Read once: the key of a printer on USB reads its device ID
        kept = _kept_settings()
        settings = printer_settings.of_printer(kept, device, model)
        label_size = values.get('label_size') or _loaded_tape(device, model, settings).id
        # Cut as set for the printer, e.g. with its cutter attached
        queue = _queue(model, device, label_size, kept, settings)
        kind = _feed_kind(model, label_size, _own_caps(device, model, settings))
        if not kind:
            raise ValueError(NO_FEED)
    except Exception as e:
        return _refused('Feeding the paper', e, refusals.PRINT_FAILED)
    return _queued(queue, run=queue.feed, title=FEED_TITLES[kind], source=_job_source('feed'), labels=1, recipe={'kind': 'feed'})


def _job_told(told: dict, printing_on: str | None = None) -> dict:
    """A job as print_queue tells it, its preview as the URL of the image
    and, for the printing one, the progress of its printer."""
    told = dict(told, preview=url_for('.queue_preview', job_id=told['id']) if told['preview'] else None)
    if printing_on is not None and told['state'] == 'printing':
        progressing = progress.state(printing_on)
        if progressing:
            told['progress'] = progressing
    return told


def _line_told(told: dict, device: str) -> dict:
    return {'printing': _job_told(told['printing'], device) if told['printing'] else None,
            'waiting': [_job_told(job) for job in told['waiting']], 'held': told['held']}


def _no_such_job():
    return make_response(jsonify({'success': False, 'message': print_queue.NO_SUCH_JOB, 'start': print_queue.START}), 404)


def _queue_device(requested: str) -> str:
    """The device of the printer a request of the queue names, by its device
    or its name as the print requests take them. Never asks a printer."""
    return _named_device(requested, *_known_printers()[:2])


@bp.route('/api/queue', methods=['GET'])
def queue_of_printers():
    """The jobs of the line of the printer, or of every line with a job or
    a hold. Never asks a printer."""
    if request.args.get('printer'):
        try:
            device = _queue_device(request.args['printer'])
        except ValueError as e:
            return _refused('Reading the print queue', e, refusals.INVALID_INPUT)
        return jsonify({**_line_told(print_queue.line(device), device), 'start': print_queue.START})
    return jsonify(printers=[{'printer': told['printer'], **_line_told(told, told['printer'])} for told in print_queue.lines()],
                   start=print_queue.START)


@bp.route('/api/queue/<job_id>', methods=['GET'])
def queue_job(job_id):
    """A job of the queue, one that ended as the printed labels keep it,
    also after a restart."""
    job = print_queue.get(job_id)
    if job is None:
        entry = print_store.entry(job_id) if _keeping() else None
        if entry is None:
            return _no_such_job()
        told_from, detail = print_queue.SOURCES.get(entry.get('source'), ('', ''))
        return jsonify({'id': entry['id'], 'title': entry.get('title') or 'Label', 'labels': entry.get('labels') or 1, 'from': told_from,
                        'from_detail': detail, 'state': entry.get('state'), 'message': entry.get('message') or '',
                        'preview': url_for('.queue_preview', job_id=job_id) if print_store.preview_path(job_id) else None,
                        'label_size': _entry_label_size(entry), 'start': print_queue.START})
    return jsonify({**_job_told(job.told()), 'start': print_queue.START})


@bp.route('/api/queue/<job_id>/preview.png', methods=['GET'])
def queue_preview(job_id):
    job = print_queue.get(job_id)
    if job is None:
        path = print_store.preview_path(job_id) if _keeping() else None
        if path is not None:
            return send_file(path, mimetype='image/png')
        return _fail(print_queue.NO_SUCH_JOB, 404)
    # Read once, it is dropped in time
    preview = job.preview
    if preview is None:
        return _fail(print_queue.NO_PREVIEW, 404)
    response = make_response(preview)
    response.headers.set('Content-type', 'image/png')
    return response


@bp.route('/api/queue/<job_id>/remove', methods=['POST'])
def queue_remove(job_id):
    """Take a job that waits out of its line."""
    refused = print_queue.remove(job_id)
    if refused is None:
        return _no_such_job()
    if refused:
        return _fail(refused, 409)
    return jsonify(success=True)


@bp.route('/api/queue/continue', methods=['POST'])
def queue_continue():
    """Print on after a job that did not print held the jobs behind it."""
    values = {**request.values.to_dict(), **_json_body()}
    if not values.get('printer'):
        return _fail(print_queue.PRINTER_REQUIRED, 400)
    try:
        device = _queue_device(values['printer'])
    except ValueError as e:
        return _refused('Continuing the print queue', e, refusals.INVALID_INPUT)
    print_queue.resume(device)
    return jsonify(success=True)


# --- Printed labels -----------------------------------------------------------------
# Of every browser and program, kept by print_store while the label setting
# history is not 0

# Parameters of a print request, not of the label it printed
PRINT_PARAMETERS = ('printer', 'model', 'print_count', 'source', 'return_format', 'timestamp', 'title')
# Set for the printer a label printed again prints on, not taken from the first print
PRINTER_PARAMETERS = ('high_res', 'fast_printing', 'leaves_first', 'cut', 'cut_once', 'half_cut', 'chain')


def _once_kept(job_id: str, read):
    """What read() finds of a label printed, read again where its job ended
    but its end hook had not kept it yet."""
    asked = time.monotonic()
    found = read()
    job = print_queue.wait_kept(job_id, print_store.LOCK_TIMEOUT) if found is None else None
    if job is not None and job.done_at is not None and job.done_at >= asked:
        found = read()
    return found


def _history_entry(job_id: str) -> tuple[dict | None, object]:
    """The entry of a label printed, else None and the answer why there is
    none."""
    if not _keeping():
        return None, _fail(print_store.NOT_KEPT, 404)
    entry = _once_kept(job_id, lambda: print_store.entry(job_id))
    if entry is None:
        return None, _fail(print_store.NO_SUCH_ENTRY, 404)
    return entry, None


def _printed_at(entry: dict) -> float:
    """When the labels of an entry were printed."""
    return entry.get('started_at') or entry['ended_at']


def _dates_of(entry: dict) -> float:
    """The time the dates on the labels of an entry show: of the labels it
    printed again as they were, else when it printed."""
    return entry.get('printed_for') or _printed_at(entry)


def _timestamp(data: dict) -> int:
    """The time a label is made for as its request gives it, 0 for now."""
    try:
        return int(data.get('timestamp') or 0)
    except (TypeError, ValueError):
        return 0


def _dated(data: dict) -> bool:
    """Whether a label shows when it is printed: {{datetime}} in its text or
    code, or a date blank without a date of its own, see _date_blanks()."""
    if _timestamp(data) > 0:
        return False
    text = data.get('text')
    return (any('{{datetime' in value for value in (text if isinstance(text, str) else json.dumps(text), str(data.get('code_text') or '')))
            or bool(_date_blanks(data)))


def _date_blanks(data: dict) -> list[str]:
    """The date blanks of a label that show the day it is printed, e.g. today
    or +5d, not a date of their own; none for a label with a time of its own."""
    try:
        blanks, fields = _blank_values(data.get('blanks')), _blank_fields(data.get('fields'))
    except ValueError:
        return []
    if _timestamp(data) > 0:
        return []
    names = []
    for name in _blank_names(data):
        field = fields.get(name) or {}
        if field.get('type') != 'date' or blanks.get(name, None) == '':
            continue
        value = blanks.get(name, '' if field.get('default') is None else str(field['default'])).strip()
        if not value or DATE_OFFSET.fullmatch(value):
            names.append(name)
    return names


def _filled_blanks(data: dict) -> dict:
    """The values the blanks of a label are filled with: given, else their
    default, else the first choice, else empty; those that follow the day
    as given."""
    blanks, fields = _blank_values(data.get('blanks')), _blank_fields(data.get('fields'))
    filled = {}
    for name in _blank_names(data):
        field = fields.get(name) or {}
        if name in blanks:
            filled[name] = blanks[name]
        elif field.get('default') is not None:
            filled[name] = str(field['default'])
        else:
            filled[name] = str((field.get('choices') or [''])[0]) if field.get('type') == 'choice' else ''
    return filled


def _other_dates_now(entry: dict) -> bool:
    """Whether a label printed shows other dates or times made now, with the
    label settings of now, than as it printed, e.g. not printed earlier
    today with a date alone."""
    data = entry.get('data') or {}
    try:
        then = create_label_from_request(dict(data, timestamp=int(_dates_of(entry))), {}, 0, None, dates=entry.get('dates'))
        return then.dates_shown() != create_label_from_request(data, {}, 0, None).dates_shown()
    except Exception:
        current_app.logger.debug('The dates of printed label %s were not made', entry.get('id'), exc_info=True)
        return True


def _entry_label_size(entry: dict) -> str:
    """The label size a job kept in the history printed on."""
    return (entry.get('printer') or {}).get('label_size') or ''


def _entry_told(entry: dict) -> dict:
    """A label printed as /api/history lists it."""
    told_from, detail = print_queue.SOURCES.get(entry.get('source'), ('', ''))
    request_kind, data = entry.get('kind') == 'request', entry.get('data') or {}
    asks = [ask for ask, asked in (('date', _dated(data) and _other_dates_now(entry)), ('asn', entry.get('asn') is not None or bool(entry.get('counters'))))
            if request_kind and asked]
    return {'id': entry['id'], 'time': datetime.datetime.fromtimestamp(_printed_at(entry), datetime.UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'title': entry.get('title') or 'Label', 'labels': entry.get('labels') or 1, 'copies': entry.get('copies') or 1,
            'date_blanks': _date_blanks(data) if request_kind else [], 'from': told_from, 'from_detail': detail,
            **({'counted': entry['counted']} if entry.get('counted') else {}),
            'printer_name': entry.get('printer_name') or '', 'state': entry.get('state'), 'message': entry.get('message') or '',
            'preview': url_for('.history_preview', job_id=entry['id']) if print_store.preview_path(entry['id']) else None,
            'label_size': _entry_label_size(entry),
            'again': entry.get('kind') in LABEL_JOBS and print_store.images_kept(entry), 'again_asks': asks, 'open': request_kind}


@bp.route('/api/history', methods=['GET'])
def history_list():
    """The labels printed, newest first: limit of them, those after the
    one before where it is given."""
    try:
        limit = _whole_or(request.args.get('limit'), 60)
    except (TypeError, ValueError):
        limit = 0
    if not 1 <= limit <= print_store.MAX_LIMIT:
        return _fail(print_store.LIMIT_REFUSED, 400)
    if not _keeping():
        return jsonify(enabled=False, entries=[])
    return jsonify(enabled=True, entries=[_entry_told(entry) for entry in print_store.entries(limit, request.args.get('before') or None)])


@bp.route('/api/history/<job_id>/preview.png', methods=['GET'])
def history_preview(job_id):
    # Read for each row of the list, the history file is not
    if not _keeping():
        return _fail(print_store.NOT_KEPT, 404)
    path = _once_kept(job_id, lambda: print_store.preview_path(job_id))
    if path is None:
        return _fail(print_store.NO_SUCH_ENTRY, 404)
    return send_file(path, mimetype='image/png')


@bp.route('/api/demo/<job_id>/picture.png', methods=['GET'])
def demo_print_picture(job_id):
    """What a job printed on the demo printer as one picture, to save: its
    labels or pages one below the other."""
    if not _keeping():
        return _fail(print_store.NOT_KEPT, 404)
    kept = demo_picture(job_id)
    if kept is None:
        return _fail(PICTURE_GONE, 404)
    title, png = kept
    if png is None:
        return _fail(PICTURE_NOT_MADE, 404)
    return send_file(io.BytesIO(png), mimetype='image/png', as_attachment=True, download_name=_picture_name(title))


def _picture_name(title: str) -> str:
    """The file name of a picture saved: its title, without what a file name cannot hold."""
    name = re.sub(r'\s+', ' ', re.sub(r'[\\/:*?"<>|\x00-\x1f]', ' ', title)).strip(' .')[:MAX_PICTURE_NAME].rstrip(' .')
    return (name or 'Label') + '.png'


@bp.route('/api/history/<job_id>/label', methods=['GET'])
def history_label(job_id):
    """A label printed as the label designer opens it, with the values of its
    blanks and its first image."""
    entry, refused = _history_entry(job_id)
    if refused:
        return refused
    if entry.get('kind') != 'request':
        return _fail(print_store.NOT_MADE_HERE, 409)
    data = {key: value for key, value in (entry.get('data') or {}).items() if key not in PRINT_PARAMETERS + ('image', 'on_size')}
    try:
        text = json.loads(data['text']) if isinstance(data.get('text'), str) else data.get('text')
    except ValueError:
        text = None
    data['text'] = text if isinstance(text, list) else []
    for key, parse in (('blanks', _blank_values), ('fields', _blank_fields)):
        try:
            value = parse(data.get(key))
        except ValueError:
            value = None
        if value:
            data[key] = value
        else:
            data.pop(key, None)
    first = (entry.get('order') or [None])[0]
    if first is not None and print_store.image_path(job_id, first):
        data['image'] = print_store.image_name(job_id, first)
    try:
        label = _label_for_designer(data, print_store.history_folder())
    except OSError as e:
        current_app.logger.exception(e)
        return _fail('Failed to load file', 500)
    label.pop('image', None)
    # The saved label it was printed from, also printed again since
    if entry.get('named'):
        label['name'] = entry['named']
    # Shown as it printed: the numbers of its continuing counters, the time of
    # its dates and the days of its date blanks that followed it
    if entry.get('counters'):
        label['printed_counters'] = entry['counters']
    printed = entry.get('data') or {}
    label['printed_for'] = _timestamp(printed) or int(_dates_of(entry))
    label['dates'] = {name: value for name, value in (entry.get('dates') or {}).items() if name in DATE_SETTINGS}
    try:
        then = create_label_from_request(dict(printed, timestamp=label['printed_for']), {}, 0, None, dates=entry.get('dates'))
        label['printed_dates'] = {name: then.blank_date(name).isoformat() for name in _date_blanks(printed) if then.blank_date(name)}
    except Exception:
        current_app.logger.debug('The dates of printed label %s were not made', job_id, exc_info=True)
        label['printed_dates'] = {}
    if 'image_name' in label:
        label['image_name'] = 'image.png'
    return jsonify(dict(label, title=entry.get('title') or 'Label'))


@bp.route('/api/history/<job_id>/print', methods=['POST'])
def history_print(job_id):
    """Print a label printed before again on the printer of the request: as
    it was, with the date it was printed and the same archive serial
    numbers, or with as_before 0 with today's date and new numbers."""
    entry, refused = _history_entry(job_id)
    if refused:
        return refused
    if entry.get('kind') not in LABEL_JOBS or not print_store.images_kept(entry):
        return _fail(print_store.NO_IMAGE, 409)
    taken = None
    try:
        as_before = _whole_or(_requested('as_before'), 1) != 0
        copies = _check_print_count(_whole_or(_requested('print_count'), entry.get('copies') or 1), entry['printer']['label_size'])
        kept = [_read_image(print_store.image_path(job_id, number)) for number in range(entry.get('images', 0))]
        if entry['kind'] == 'image':
            printer, recipe, kept = _image_job_again(entry, kept, copies)
            images, data, title = kept, {}, entry.get('title')
        else:
            images = kept
            data = {key: value for key, value in entry['data'].items() if key not in PRINTER_PARAMETERS}
            # Values of the request for its blanks, the others as printed
            given, printed_values = _blank_values(_requested('blanks')), _blank_values(data.get('blanks'))
            printed_data = dict(data)
            data['blanks'] = {**printed_values, **given}
            same_values = _filled_blanks(data) == _filled_blanks(printed_data)
            printer, data, high_res, fast = _stored_job(data)
            collate = entry.get('collate', True)
            # A list prints all its lines again
            listed = entry.get('list')
            if listed:
                order, rows = _list_labels(listed['lines'], copies, images, collate)
                listed = _kept_list(listed['lines'], rows)
            else:
                order = _copies(list(range(len(images))) or [None], copies, collate)
            if len(order) > (max_count := _max_count(printer.label_size)):
                raise ValueError(f"A print job must not have more than {max_count} labels, "
                                 f"{copies} copies would be {len(order)}")
            same_labels = order == entry['order'][:len(order)] and (not listed or listed['rows'] == entry['list']['rows'][:len(order)])
            # Each number on the label it was printed on, none that was not printed
            if as_before and (entry.get('asn') is not None or entry.get('counters')) and not same_labels:
                raise ValueError(refusals.SAME_NUMBERS)
            # Kept apart from the label: printed again, it asks again
            printed_for = _dates_of(entry) if as_before and _timestamp(data) <= 0 else None
            dates = entry.get('dates') if as_before else None
            # The first labels as they were count as they did, e.g. Box 1 of 3
            total = (entry.get('total') or len(entry['order'])) if as_before and same_values and same_labels else None
            recipe = {'kind': 'request', 'data': data, 'order': order, 'high_res': high_res, 'fast': fast, 'printed_for': printed_for,
                      'copies': copies, 'collate': collate, 'sizes': entry.get('sizes'), 'dates': dates or _dates_set(), 'total': total,
                      'named': entry.get('named'), 'image_colors': _kept_colors(entry, images, printer.label_size),
                      **({'counted': entry['counted']} if entry.get('counted') else {}),
                      **({'list': listed} if listed else {})}
            # Named as it printed before only while it prints as before, a
            # title the request told it always
            told = ' '.join(str(data.get('title') or '').split())[:MAX_TITLE_LENGTH]
            title = entry.get('title') if as_before and same_values or told == entry.get('title') else None
        # Refused before archive serial numbers are taken for it
        if full := print_queue.full(printer.device_specifier, print_queue.image_bytes(images)):
            return _line_full(printer, full)
        if recipe['kind'] == 'request':
            # The same numbers as before, else the next ones of the saved label
            if as_before:
                started = entry.get('counters')
            else:
                taken = _Taken(recipe.get('counted'), len(recipe['order']))
                started = taken.take(recipe['data'], list(entry.get('counters') or ()))
            if started:
                recipe['counters'] = started
            asn = entry.get('asn') if as_before else None
            if asn is None and paperless.uses_asn(recipe['data']):
                asn = paperless.next_asn(current_app.config, _get_repo_dir(), len(recipe['order']))
            recipe['asn'] = asn
            labels = _queue_labels(printer, recipe['data'], images, recipe['order'], recipe['high_res'], recipe['fast'], [asn], printed_for,
                                   recipe['dates'], total, recipe['sizes'], recipe.get('list'), recipe['image_colors'], started)
        drawn = printer.check()
        if recipe.get('list'):
            _check_lines(labels, recipe['list']['rows'])
    except Exception as e:
        if taken:
            taken.give_back()
        return _refused('Print job', e, refusals.PRINT_FAILED)
    # Named as before, unless the request names it, else as it printed now
    title = _job_title(data, drawn, fallback=entry.get('title') or 'Label') if _requested('title') is not None or not title else title
    return _queued(printer, run=_noting_sheet(printer, len(printer.images())), title=title, source=_job_source('api'), labels=len(printer.images()),
                   recipe=recipe, images=kept, drawn=drawn, return_format=_requested('return_format'), picture=_asked_picture(),
                   not_queued=taken.give_back if taken else None)


def _image_job_again(entry: dict, images: list, copies: int) -> tuple[PrinterQueue, dict, list]:
    """copies of the labels of images alone of entry, as sets, on the printer
    of the request, on the label size they were made for, printed and cut as
    set for that printer. With their recipe and images."""
    device, model = _resolved_printer(_requested('printer'), _requested('model'))
    # Also on the same paper of another model, the images are scaled to the label
    label_size = tape.same_paper(entry['printer']['label_size'], model)
    if label_size_problem(label_size, model):
        raise ValueError(refusals.OTHER_LABEL)
    settings = _settings_of(device)
    given = printer_settings.for_printing(settings, model, {key: _requested(key) for key in PRINTER_PARAMETERS})
    # Images stay in color on the tapes of the VC-500W, printed at its resolution
    high_res = _whole_or(given.get('high_res'), 0) != 0 and _palette(label_size) != 'color' and prints_dense(label_size)
    fast = _whole_or(given.get('fast_printing'), 0) != 0
    printer = _queue(model, device, label_size)
    _on_sheet(printer, _requested, settings)
    printer.cut, printer.half_cut, printer.chain = _cutting(given.get)
    printer.leaves_first = _leaves_first(given.get('leaves_first'))
    # Made again at the resolution printed now, as the webhook made them, in
    # the colors kept, each copy a label of its own
    colors = _kept_colors(entry, images, label_size)
    made = [_image_label(images[shape['image']], label_size, LabelOrientation[shape['orientation']],
                         IMAGE_MODE_OF[shape['content']], high_res=high_res, colors=colors[shape['image']]) for shape in entry['shapes']]
    for i in _copies(list(range(len(made))), copies, True):
        printer.add_label_to_queue(_image_label_of(made[i].shape, made[i].image, _saturation_for(label_size, made[i].image_colors)),
                                   high_res=high_res, fast=fast)
    recipe = dict(_image_recipe(made, high_res, fast), copies=copies)
    return printer, recipe, [label.image for label in made]


@bp.route('/api/history/clear', methods=['POST'])
def history_clear():
    """Remove every label printed from the list, with its images."""
    clear_demo_pictures()
    try:
        print_store.clear()
    except OSError as e:
        current_app.logger.warning('The printed labels could not be cleared: %s', e)
        return _fail(print_store.NOT_CLEARED, 500)
    return jsonify(success=True)


@bp.route('/api/calibration/example.png', methods=['GET'])
def calibration_example():
    """A calibration label printed off-center, which shows where to read it."""
    values = request.args.to_dict()
    try:
        device, model, driver = _calibrating(values)
        label_size = values.get('label_size') or ''
        # Of a sheet the one the test sheet prints on, as last told: the printer is not asked
        if not label_size and driver.capabilities(model)['sheets']:
            label_size = _tape_of(devices.status_cache.get(devices.lock_key(device), {}), model, _settings_of(device)).id
        image = driver.calibration_example(values.get('kind', ''), label_size)
    except ValueError as e:
        return _refused('The example of a calibration label', e, refusals.INVALID_INPUT)
    response = make_response(image)
    response.headers.set('Content-type', 'image/png')
    return response


@bp.route('/api/print', methods=['POST'])
def print_label():
    """
    API to print a label
    returns: JSON
    """
    try:
        device, model = _resolved_printer(request.values.get('printer'), request.values.get('model'), ask=True)
        # What the request leaves out as set in the printer settings, then
        # placed on the tape loaded in the printer
        settings = _settings_of(device)
        loaded = _loaded_tape(device, model, settings)
        values = printer_settings.for_printing(settings, model, _sized(request.values.to_dict(flat=True), loaded))
        values = tape.on_tape(values, loaded)
        printer = _queue(model, device, _drawn_size(values))
        _on_sheet(printer, values.get, settings)
        print_count = _check_print_count(_whole_or(values.get('print_count'), 1), _drawn_size(values))
        printer.cut, printer.half_cut, printer.chain = _cutting(values.get)
        check_cut(printer.cut, printer.model)
        high_res = _whole_or(values.get('high_res'), 0) != 0 and prints_dense(_drawn_size(values))
        fast = _whole_or(values.get('fast_printing'), 0) != 0
        collate = _whole_or(values.get('collate'), _label_settings()['collate'] or 1) != 0
        printer.leaves_first = _leaves_first(values.get('leaves_first'))
        # A label for each line of a list, else today's print
        listed = print_list.parse(values.pop('list', ''), _max_count(_drawn_size(values)))
        # Not kept with the label printed
        picture = _asked_picture()
        values.pop('picture', None)
        saved = values.pop('saved', None)
    except HTTPException:
        raise
    except PrinterUnreachable as e:
        return _fail(refusals.message(e, refusals.PRINT_FAILED), PRINTER_FAILED)
    except Exception as e:
        return _refused('Print job', e, refusals.PRINT_FAILED)
    # Every uploaded image, not only the first
    return _print_job(printer, values, request.files, print_count, collate, high_res, fast, request.values.get('return_format'),
                      listed=listed, picture=picture, counted=saved)


def _log_refused_request(what: str, error: Exception):
    """Log why a request was refused. Invalid input like a missing font size
    or an unknown font raises ValueError or LookupError, it is logged without
    a traceback, which would look like a crash in the log. Everything else,
    also KeyError and IndexError, is logged with its traceback."""
    if refusals.is_invalid_input(error):
        current_app.logger.warning('%s refused: %s', what, error)
        current_app.logger.debug('%s refused', what, exc_info=True)
    else:
        current_app.logger.exception(error)


def _refused(what: str, error: Exception, fallback: str, status: int = 400):
    """Log why a request was refused and answer with its fixed message, see
    refusals.message()."""
    _log_refused_request(what, error)
    return _fail(refusals.message(error, fallback), status)


class PrinterUnreachable(Exception):
    """A printer asked for its model that did not tell it, why in plain words."""


def _told_model(device: str) -> str:
    """The model a printer tells when asked, for one the label designer knows
    no model of, e.g. one that did not answer the status query."""
    driver, model = drivers.resolve(device, 'Unknown')
    # A driver is not guessed for a printer on Bluetooth: it would be sent
    # that driver's commands
    if model != 'Unknown' or device.startswith('bt://'):
        return model
    try:
        state = driver.status(device, model)
    except driver.errors as e:
        devices.log_unanswered(device, e)
        raise PrinterUnreachable(devices.not_sent(e)) from e
    told = state.get('model', 'Unknown')
    if told == 'Unknown' and state.get('status_type') == devices.BUSY_STATUS_TYPE:
        raise PrinterUnreachable(BUSY)
    if told == 'Unknown' and state.get('status_type') == devices.ASKING_STATUS_TYPE:
        raise PrinterUnreachable(BRIEFLY_BUSY)
    # The answer tells the tape as well, see _loaded_tape()
    g.told_states = {device: state}
    return told


# Where the connections a request makes are checked, see _check_named()
CHECKED = 'labelburg.checked'


def _check_named(device: str):
    """A printer on the network a request names that the server was not told
    about: refused unless ADD_PRINTERS allows its address, else every
    connection of the request is checked as for an added one."""
    mode = _add_mode()
    adding.check_named(device, mode)
    if adding.host_of(device) is not None:
        # Outside a request, for a job restored at the start, the caller
        # ends it with reach.checking()
        token = reach.check(mode)
        if has_request_context():
            request.environ.setdefault(CHECKED, []).append(token)


@bp.teardown_request
def _stop_checking(error=None):
    # The threads of the server take one request after another
    for token in reversed(request.environ.pop(CHECKED, [])):
        reach.stop(token)


def _printer(requested_device, requested_model, ask: bool = False, shown: bool = False, quiet: bool = False) -> tuple[str, str]:
    """Return the device and model selected by a request, or the configured
    ones. With PRINTERS, the model of a listed device is the configured one,
    and a request may name the printer instead of its device. With ask, a
    printer requested as model Unknown is asked for its model. With quiet,
    one requested without a model is not asked for it where _known_model()
    tells it, e.g. for a preview. A printer on the network that is neither
    configured, added nor found by the search, nor shown, one the status of
    the printers lists, is checked by ADD_PRINTERS."""
    printers, configured, model = _known_printers()
    device = _named_device(requested_device or configured, printers, configured)
    listed = [d for _, d, _ in printers]
    # By the same spelling only, another one could name any host
    if not shown and device not in (configured, *listed) and device not in found_devices():
        _check_named(device)
    if requested_model:
        model = drivers.canonical(requested_model)
    elif is_simulation(device):
        model = _demo_model(_kept_settings())
    elif quiet and (known := _known_model(device, printers, configured, model)):
        model = known
    else:
        # The model a printer tells, e.g. in its device ID, else the one it
        # is listed or was found with, else the configured one; PRINTER_MODEL
        # is that of PRINTER_PRINTER only
        listed_model = next((m for m, d, _ in printers if d == device), None) or found_model(device)
        chosen = listed_model or model
        assumed = not listed_model and (device != configured or isinstance(model, Default))
        model = drivers.resolve(device, chosen, assumed)[1]
    if ask and model == 'Unknown' and not is_simulation(device):
        model = _told_model(device)
    if model not in MODELS:
        # The driver would refuse it without a message
        raise ValueError(UNKNOWN_MODEL if model == 'Unknown' else f"Unknown printer model: {model}")
    return device, model


def _known_model(device: str, printers: list, configured: str, configured_model: str) -> str | None:
    """The model of a printer without asking it: the one PRINTERS or the
    Settings list it with, else the one its last status told, else
    PRINTER_MODEL for the configured printer, as the status of the printers
    names them. None where none of them tells one. printers, configured and
    its model as _known_printers() tells them."""
    listed = next((m for m, d, _ in printers if d == device), None)
    told = devices.status_cache.get(devices.lock_key(device), {}).get('model')
    return next((m for m in (listed, told, configured_model if device == configured else None) if m in MODELS), None)


def _known_printers() -> tuple[list, str, str]:
    """The printers of the configuration and those added in the Settings as
    (model, device, name), with the device and model configured."""
    printers = configured_printers(current_app.config)
    if printers:
        configured, model = printers[0][1], printers[0][0]
    else:
        configured, model = current_app.config['PRINTER_PRINTER'], drivers.canonical(current_app.config['PRINTER_MODEL'])
    # A name of the configuration first
    return printers + _added_printers(), configured, model


def _named_device(requested: str, printers: list, configured: str) -> str:
    """The device a request names by its device or by the name of one of
    printers, refused where it is neither listed nor taken by a driver. A
    serial port on USB of a product a driver lists, see
    Driver.usb_serial_ids, is printed on only where listed: other devices
    have its IDs too."""
    named = {n.casefold(): d for _, d, n in reversed(printers) if n}
    device = named.get(requested.casefold(), requested)
    if device in (configured, 'simulation', '?', *(d for _, d, _ in printers)):
        return device
    serial = device.startswith('usb://') and any(devices.usb_ids(device) in driver.usb_serial_ids for driver in drivers.DRIVERS)
    if serial or not any(pattern.fullmatch(device) for pattern in DEVICE_PATTERNS):
        raise ValueError(f"Unsupported printer: {device}")
    return device


def _demo_model(kept: dict) -> str:
    """The model of the demo printer: the one chosen in the Settings, else
    the one configured for it, else the configured model."""
    printers = configured_printers(current_app.config)
    configured = printers[0][0] if printers else drivers.canonical(current_app.config['PRINTER_MODEL'])
    return printer_settings.demo_model(kept) or next((m for m, d, _ in printers if d == 'simulation'), configured)


def _resolved_printer(requested_device, requested_model, ask: bool = False) -> tuple[str, str]:
    """The device and model a request prints on, see _printer(). A printer
    known by its address or device ID is that model, which may ask the
    printer, so a request resolves it once and passes it on."""
    device, model = _printer(requested_device, requested_model, ask)
    # _printer() resolves the configured model, not a requested one
    return device, (drivers.resolve(device, model)[1] if requested_model else model)


# Default for create_label_from_request(): load the image from the request
_LOAD_IMAGE = object()


def _cable_flag(d: dict, kind: FormFactor) -> float | None:
    """The diameter of the cable in mm for a cable flag, None without."""
    if _whole_or(d.get('cable_flag'), 0) <= 0:
        return None
    if _label_type(kind) != LabelType.ENDLESS_LABEL:
        raise ValueError(CABLE_FLAG_REFUSED)
    return cable_diameter(d.get('cable_diameter'))


def _flag_wrap(label_size: str, diameter: float | None, high_res: bool) -> dict:
    """The wrap of a cable flag in dots along the tape and its dpi."""
    if diameter is None:
        return {}
    dpi = label_dpi(label_size, high_res)
    return {'flag_wrap': wrap_dots(diameter, dpi), 'flag_dpi': dpi}


# What a label of an image shows, by image mode, and of a code or text, by
# print type
IMAGE_CONTENT = {'grayscale': LabelContent.IMAGE_GRAYSCALE, 'black_and_white': LabelContent.IMAGE_BW,
                 'red_and_black': LabelContent.IMAGE_RED_BLACK, 'colored': LabelContent.IMAGE_COLORED}
CODE_AND_TEXT_CONTENT = {'text': LabelContent.TEXT_ONLY, 'qrcode': LabelContent.QRCODE_ONLY,
                         'qrcode_text': LabelContent.TEXT_QRCODE}


def _label_type(kind: FormFactor) -> LabelType:
    """The label type of a form factor. P-touch tapes are endless,
    they were taken for round die-cut labels and came out 1 dot long."""
    if kind in ENDLESS_FORMS:
        return LabelType.ENDLESS_LABEL
    if kind == FormFactor.DIE_CUT:
        return LabelType.DIE_CUT_LABEL
    return LabelType.ROUND_DIE_CUT_LABEL


def _palette(label_size: str) -> str:
    label = label_of(label_size)
    return label_palette(label) if label is not None else 'black'


def _printable_color(value: str, palette: str) -> str:
    """A color the label can show: any on the tapes of the VC-500W, red for
    reddish colors on black/red/white labels, black otherwise. The designer
    offers only these, other clients may send any."""
    red, green, blue = parse_color(value or 'black')
    if palette == 'color':
        return value or 'black'
    if palette == 'red' and red - max(green, blue) > 64:
        return 'red'
    return 'black'


def _image_mode(d: dict) -> str:
    """Images stay in color on the tapes of the VC-500W."""
    mode = check_image_mode(d.get('image_mode'))
    return 'colored' if _palette(_drawn_size(d)) == 'color' else mode


def _image_contrast(d: dict) -> bool:
    """Whether the image gets stronger contrast, only on the tapes of the
    VC-500W, where light drawings print faint."""
    return _palette(_drawn_size(d)) == 'color' and _whole_or(d.get('image_contrast'), 0) != 0


def _image_colors(d: dict, contrast: bool) -> str:
    """The colors of the image of a request (see image_colors_of()), vivid
    with stronger contrast (see _image_contrast()), as the label designer
    shows them."""
    colors = check_image_colors(d.get('image_colors'))
    return 'vivid' if contrast else colors


def _saturation_for(label_size, colors: str) -> float:
    """The saturation an image in colors (see _image_colors()) is placed on a
    label with: in natural colors as much weaker as printing saturates the
    label, e.g., on the tapes of the VC-500W, so it prints in its own colors."""
    label = label_of(label_size)
    return 1 / label_saturation(label) if colors == 'natural' and label is not None else 1.0


def _image_look(d: dict) -> tuple[bool, str]:
    """Whether the image of a request gets stronger contrast, and its colors,
    see _image_colors(): worked out once for all labels of the request."""
    contrast = _image_contrast(d)
    return contrast, _image_colors(d, contrast)


def _resolved_colors(colors: str, label_size, image) -> str:
    """colors of image on a label, an image or its Look, auto as the image is
    where printing saturates the label: natural for a photo, vivid for a
    drawing, icon or text, also a light one up to its edges, which prints
    faint. Elsewhere auto stays, decided where the label prints again."""
    if colors != 'auto' or image is None or not saturates(label_size):
        return colors
    look = image if isinstance(image, Look) else Look(image)
    return 'natural' if look.photo and not look.faint else 'vivid'


def _shows_image(d: dict) -> bool:
    """Whether a label of d shows its image, not only text or a code: of any
    print type but those of CODE_AND_TEXT_CONTENT."""
    return d.get('print_type', 'text') not in CODE_AND_TEXT_CONTENT


def _label_colors(d: dict, image) -> str:
    """The colors the image of a label of d prints in, vivid without one: its
    colors are not asked for, e.g., of labels printed made again for their
    dates."""
    if image is None or not _shows_image(d):
        return 'vivid'
    return _resolved_colors(_image_look(d)[1], _drawn_size(d), image)


def _kept_colors(recipe: dict, images: list, label_size) -> list[str]:
    """The colors each image of a job printed in as its recipe keeps them,
    printed again on label_size: decided once, auto only where printing
    saturated nothing. A job kept before took them as its request named
    them, vivid without."""
    kept = recipe.get('image_colors')
    if not isinstance(kept, list):
        named = image_colors_of((recipe.get('data') or {}).get('image_colors'), strict=False)
        kept = ['natural' if named == 'natural' else 'vivid'] * len(images)
    shown = recipe.get('kind') == 'image' or _shows_image(recipe.get('data') or {})
    return [_resolved_colors(colors, label_size, image if shown else None) for colors, image in zip(kept, images)]


def create_label_from_request(d: dict = {}, files: dict = {}, counter: int = 0, image=_LOAD_IMAGE, mark_blanks: bool = False, layouts: dict | None = None,
                              asn: int | None = None, total: int = 1, dates: dict | None = None, image_size: tuple | None = None,
                              counter_starts: dict | None = None,
                              colors: str | None = None):
    label_size = _drawn_size(d)
    size = label_of(label_size)
    if size is None:
        raise LookupError("Unknown label_size")
    # From here on in the dots of the label drawn
    d, ratio = tape.in_dots_of({'label_size': DEFAULT_LABEL_SIZE, **d}, label_size)
    kind = size.form_factor
    diameter = _cable_flag(d, kind)
    barcode_type = check_code_type(d.get('barcode_type'))
    context = {
        'label_size': label_size,
        'print_type': d.get('print_type', 'text'),
        'label_orientation': d.get('orientation', 'standard'),
        'kind': kind,
        # Same defaults as the label designer uses
        **{f'margin_{side}': int(d.get(f'margin_{side}', normal)) for side, normal in zip(MARGIN_SIDES, configured_margins(size)['normal'])},
        'border_thickness': int(d.get('border_thickness', 0)),
        'border_roundness': int(d.get('border_roundness', 0)),
        'border_distanceX': int(d.get('border_distance_x', 0)),
        'border_distanceY': int(d.get('border_distance_y', 0)),
        'border_color': d.get('border_color', 'black'),
        'text': json.loads(d.get('text', '[]')),
        'barcode_type': barcode_type,
        'qrcode_size': int(d.get('qrcode_size', DEFAULT_CODE_DOTS)),
        'qrcode_correction': check_code_correction(barcode_type, d.get('qrcode_correction')),
        'image_mode': _image_mode(d),
        'image_bw_threshold': int(d.get('image_bw_threshold', 70)),
        'image_fit': _whole_or(d.get('image_fit'), 1) > 0,
        'image_crop': _whole_or(d.get('image_crop'), 0) > 0,
        'image_scaling_factor': float(d.get('image_scaling_factor', 100.0)),
        'image_rotation': int(d.get('image_rotation', 0)),
        'print_color': d.get('print_color', 'black'),
        'timestamp': int(d.get('timestamp', 0)),
        # 600 dpi is for QL printers only
        'high_res': _high_res(d),
        'code_text': d.get('code_text', '').strip(),
        'text_fit': _text_fit(d),
        # Empty: an endless label grows with its content
        'label_length': _label_length(d.get('label_length')),
        'text_wrap': _flag(d, 'text_wrap'),
        'mirror': _flag(d, 'mirror'),
        'table': _flag(d, 'table'),
        'image_text_gap': _image_text_gap(d.get('image_text_gap')),
        # Left out or empty: above the text across the tape, left of it along
        'image_position': check_image_position(d.get('image_position')),
        # Left out or empty: as at image_position
        'parts_order': check_parts_order(d.get('parts_order')),
        'parts_direction': check_parts_direction(d.get('parts_direction')),
        # Left out or empty: in the middle of a label with room to spare
        'vertical_align': check_vertical_align(d.get('vertical_align')),
        'blanks': _blank_values(d.get('blanks')),
        # The settings of the blanks, saved with a label or sent with it
        'blank_fields': _blank_fields(d.get('fields')),
        # Previews of the label designer show the blanks still to fill in
        'mark_blanks': mark_blanks,
    }

    print_type = context['print_type']
    # Labels of an image, also with text and a code
    image_label = _shows_image(d)
    label_content = IMAGE_CONTENT[context['image_mode']] if image_label else CODE_AND_TEXT_CONTENT[print_type]
    # An image with a code as well, on the other side of the text
    with_code = print_type == 'image_qrcode_text'

    label_orientation = LabelOrientation.ROTATED if context['label_orientation'] == 'rotated' else LabelOrientation.STANDARD
    label_type = _label_type(context['kind'])

    width, height = _canvas(label_size, context['high_res'], label_orientation)
    # A length given for an endless label is its size along the tape
    length = _printed_length(context['label_length'], size, diameter, context['high_res'])
    if length is not None:
        if label_orientation == LabelOrientation.STANDARD:
            height = length
        else:
            width = length

    # For each line in text, we determine and add the font path
    fonts = get_fonts()
    default_font = ','.join(fonts.get_default_font())
    # Dates as a job kept them, see _dates_set()
    settings = {**_label_settings(), **(dates or {})}
    family = settings['font_family']
    new_font = fonts.family_font(family) if family else default_font
    warnings = []
    for line in context['text']:
        if 'size' not in line or not str(line['size']).isdigit():
            raise ValueError("Font size is required")
        if int(line['size']) < 1:
            raise ValueError("Font size must be at least 1")
        if 'letter_spacing' in line:
            line['letter_spacing'] = check_letter_spacing(line['letter_spacing'])
        # Lines without a font, e.g. from the API, use the font of new labels
        if not line.get('font'):
            line['font'] = new_font
        try:
            line['path'] = fonts.get_path(line['font'])
        except FontNotFound:
            # e.g. a label saved on an installation with other fonts
            warning = f'The font {_font_name(line["font"])} is not installed, {_font_name(default_font)} is used instead.'
            if warning not in warnings:
                current_app.logger.warning(warning)
                warnings.append(warning)
            line['font'] = default_font
            line['path'] = fonts.get_path(default_font)
        if len(line.get('text', '')) > MAX_TEXT_LENGTH:
            raise TextTooLong("Text is too long")

    palette = _palette(context['label_size'])
    # The colors asked for that the tape prints otherwise, told with the preview
    printed_as = {}

    def printable(value):
        color = _printable_color(value, palette)
        if value and parse_color(value) != parse_color(color):
            printed_as[value] = color
        return color
    fore_color = parse_color(printable(context['print_color']))
    border_color = parse_color(printable(context['border_color']))
    for line in context['text']:
        line['color'] = printable(line.get('color'))

    if image is _LOAD_IMAGE:
        image = load_label_image(d, files)
    if colors is None:
        colors = _label_colors(d, image)

    margins = (context['margin_left'], context['margin_right'], context['margin_top'], context['margin_bottom'])
    label = SimpleLabel(
        width=width,
        height=height,
        label_content=label_content,
        label_orientation=label_orientation,
        label_type=label_type,
        label_margin=margins,
        fore_color=fore_color,
        text=context['text'],
        barcode_type=context['barcode_type'],
        qr_size=context['qrcode_size'],
        qr_correction=context['qrcode_correction'],
        image=image,
        image_fit=context['image_fit'],
        image_crop=context['image_crop'],
        image_scaling_factor=context['image_scaling_factor'],
        image_rotation=context['image_rotation'],
        border_thickness=context['border_thickness'],
        border_roundness=context['border_roundness'],
        border_distance=(context['border_distanceX'], context['border_distanceY']),
        border_color=border_color,
        timestamp=context['timestamp'],
        counter=counter,
        total=total,
        asn=asn,
        counter_starts=counter_starts,
        code_text=context['code_text'],
        template_env_vars=_template_env_vars(),
        warnings=warnings,
        shrink_text=context['text_fit'] == 'shrink',
        fill_text=context['text_fit'] == 'fill',
        text_wrap=context['text_wrap'],
        image_text_gap=context['image_text_gap'],
        image_position=context['image_position'],
        parts_order=','.join(context['parts_order'] or ()),
        parts_direction=context['parts_direction'],
        blanks=context['blanks'],
        blank_fields=context['blank_fields'],
        mark_blanks=context['mark_blanks'],
        layouts=layouts,
        with_code=with_code,
        fixed_length=length is not None,
        vertical_align=context['vertical_align'],
        dpi=label_dpi(label_size, context['high_res']),
        **_flag_wrap(label_size, diameter, context['high_res']),
        mirror=context['mirror'],
        image_size=image_size,
        image_dots=_page_dots(image, label_size, context['high_res']) or ratio,
        barcode_dots=ratio,
        date_format=settings['date_format'] or '%Y-%m-%d',
        fallback_fonts=fonts.fallbacks(),
        date_language=settings['date_language'],
        image_saturation=_saturation_for(label_size, colors),
        table=context['table'],
    )
    # In "standard" orientation die-cut labels are landscape, so a portrait
    # image (e.g. a shipping label on a 103 x 164 mm label) came out small and
    # sideways. With auto-fit, an image without text or code is placed in the
    # orientation that makes it largest. Without auto-fit the chosen
    # orientation is kept.
    if (label_type == LabelType.DIE_CUT_LABEL and image_label and image is not None
            and context['image_fit'] and not label.has_lines() and not with_code):
        label.turn_to_fit(*_fitting_orientation(
            image, width, height, label_orientation, margins, context['image_crop'], context['image_rotation']))
    label.printed_as = printed_as
    # Placed on the tape, e.g., by a preview of a saved label, and in the
    # colors chosen for its image
    label.label_size, label.image_colors = label_size, colors
    return label


def _text_fit(d: dict) -> str:
    """How the text is sized: none as set, shrink made smaller where it does
    not fit, fill as large as fits. Without text_fit, shrink_text tells
    shrink or none."""
    value = d.get('text_fit')
    if value is None or value == '':
        return 'shrink' if _flag(d, 'shrink_text') else 'none'
    if value not in ('none', 'shrink', 'fill'):
        raise ValueError("text_fit must be none, shrink or fill")
    return value


def _label_length(value) -> float | None:
    """The length of an endless label of a request in millimeters, as it is
    cut. None (left out, empty or null) lets the label grow with its
    content."""
    if value is None or str(value).strip() == '':
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        length = float(value)
    except (TypeError, ValueError):
        raise ValueError("label_length must be a length in millimeters or empty") from None
    if not math.isfinite(length) or length <= 0:
        raise ValueError("label_length must be a length in millimeters or empty")
    return length


def _printed_length(length: float | None, label, diameter: float | None, high_res: bool = False) -> int | None:
    """Dots along the tape of the print of an endless label of length
    millimeters as cut, the printer feeds paper before and after it. None
    where the label has no length set: die-cut labels, cable flags, which
    hold the label twice, and tapes of printers whose labels grow with their
    content."""
    limits = length_limits(label)
    if length is None or diameter is not None or limits is None:
        return None
    problem = label_length_problem(label, length)
    if problem:
        raise ValueError(problem)
    return round((length - 2 * limits[2]) / 25.4 * label_dpi(label.identifier, high_res))


def _cut_as_printed(label: SimpleLabel, requested_device, requested_model, values: dict, labels: int, cutting):
    """Lengthens a preview's label cut off alone as its printer's cutter cuts it, see printer.cut_shortest(),
    the printer known without asking it; cutting(settings, model) is the job's cut."""
    label_size = str(_drawn_size(values))
    size = label_of(label_size)
    endless = size is not None and size.form_factor == FormFactor.ENDLESS
    if not endless or requested_model and not printer_settings.cutter_option(drivers.canonical(requested_model)):
        cutting({}, None)
        return
    device, model = _previewed_printer(requested_device, requested_model)
    settings = _kept_of(device) if model is not None and printer_settings.cutter_option(model) else {}
    cut = cutting(settings, model)
    if settings.get('cutter') == '1' and (cut == 'each' or cut == 'last' and labels == 1):
        if shortest := cut_shortest(model, label_size, _high_res(values), True):
            label.lengthen(shortest)


def _previewed_printer(requested_device, requested_model) -> tuple[str | None, str | None]:
    """The device and model a preview is made for, as printing takes them,
    without asking the printer: the model the request names, else the one
    the printer is known as, see _known_model(). None for one printing
    refuses or knows only by asking it."""
    printers, configured, model = _known_printers()
    try:
        device = _named_device(requested_device or configured, printers, configured)
    except ValueError:
        return None, None
    if requested_model:
        return device, drivers.canonical(requested_model)
    if is_simulation(device):
        return device, _demo_model(_kept_settings())
    return device, _known_model(device, printers, configured, model)


def _kept_of(device: str) -> dict:
    """The settings kept for a printer, without reading its device ID, see
    printer_settings.by_device()."""
    kept = _kept_settings()
    if is_simulation(device) or device == '?':
        return printer_settings.of_printer(kept, device)
    return printer_settings.by_device(kept).get(devices.lock_key(device), {})


def _high_res(d: dict) -> bool:
    """Whether a label is made at 600 dpi: high_res 1, not on color tape nor
    on heat-shrink tube."""
    size = _drawn_size(d)
    return _whole_or(d.get('high_res'), 0) != 0 and _palette(size) != 'color' and prints_dense(size)


def _flag(d: dict, key: str) -> bool:
    """Whether the flag key of a request is set: 1, also true. Left out or
    empty it is not. text_wrap wraps lines wider than the label into
    several lines, mirror prints the label mirror-inverted, table makes
    tables of lines with | between their cells."""
    try:
        return _whole_or(d.get(key), 0) != 0
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be 0 or 1") from None


def _image_text_gap(value) -> int | None:
    """The distance between image or code and text of a request in dots, also
    a JSON number like 12.0. None (left out, empty or null) lets it follow
    the text size."""
    if value is None or str(value).strip() == '':
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        gap = _whole(value)
    except ValueError:
        raise ValueError("image_text_gap must be a whole number of dots or empty") from None
    if gap < 0:
        raise ValueError("image_text_gap must not be negative")
    return gap


def _json_object(value, valid, message: str) -> dict:
    """value as an object: as given, e.g. saved with a label, or as JSON text
    in a form or query, its numbers as they are written, e.g. 2.50. Without
    a value it is empty. One that is no object, or with a value that valid()
    refuses, raises ValueError(message)."""
    if value is None or value == '':
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value, parse_int=str, parse_float=str)
        except (ValueError, RecursionError):
            # Also nested deeper than Python reads
            value = None
    if not isinstance(value, dict) or not all(valid(v) for v in value.values()):
        raise ValueError(message)
    return value


def _blank_values(value) -> dict[str, str]:
    """The values for the blanks ({{blank:<name>}}) of a label by name: an
    object of texts or numbers."""
    values = _json_object(value, lambda v: isinstance(v, (str, int, float)) and not isinstance(v, bool),
                          refusals.BLANKS_MESSAGE)
    return {name: str(v) for name, v in values.items()}


BLANK_TYPES = ('text', 'number', 'date', 'choice')


def _blank_setting(field) -> bool:
    """Whether field is the settings of a blank: an object, its type one of
    BLANK_TYPES, its format a text, its default a text or number and its
    choices a list, each where given."""
    if not isinstance(field, dict):
        return False
    default = field.get('default')
    return (field.get('type') in (None, *BLANK_TYPES) and isinstance(field.get('format'), (str, type(None)))
            and (default is None or (isinstance(default, (str, int, float)) and not isinstance(default, bool)))
            and isinstance(field.get('choices'), (list, type(None))))


def _blank_fields(value) -> dict:
    """The settings of the blanks by name, e.g. {"Frozen on": {"type":
    "date", "format": "%d.%m.%Y"}}. A date may start at a day moved from
    today, e.g., {"Best before": {"type": "date", "default": "+5d"}}."""
    fields = _json_object(value, _blank_setting, refusals.FIELDS_MESSAGE)
    for name, field in fields.items():
        default = field.get('default')
        # A date moved from today must be one it can be moved by
        if field.get('type') == 'date' and isinstance(default, str) and default.strip()[:1] in ('+', '-'):
            shift_date(datetime.date.today(), default.strip())
        # A blank with a fixed list of choices
        if field.get('type') == 'choice':
            check_blank_choices(name, field)
    return fields


# Parameters of the requests for stored labels, never values of blanks of
# the same name
STORED_LABEL_PARAMETERS = ('name', 'id', 'printer', 'model', 'print_count', 'list', 'cut', 'cut_once', 'half_cut', 'chain',
                           'high_res', 'fast_printing', 'collate', 'leaves_first', 'mirror', 'blanks', 'return_format', 'source')


def _requested_blanks(data: dict) -> dict[str, str]:
    """The values for the blanks of a stored label: those stored with it,
    over them fields of the request named like a blank, e.g., product as
    Grocy sends it, and over these the blanks of the request, of a JSON body
    or else of the form or query."""
    requested = _blank_values(_requested('blanks'))
    fields = {}
    for name in _blank_names(data):
        if name not in requested and name.split('.')[0] not in STORED_LABEL_PARAMETERS:
            value = _request_field(name)
            if value is not None:
                fields[name] = value
    return {**_blank_values(data.get('blanks')), **fields, **requested}


def _blank_names(data: dict) -> list[str]:
    """The names of the blanks in the text and code of a stored label."""
    text = data.get('text', [])
    if isinstance(text, str):
        try:
            text = json.loads(text)
        except (ValueError, RecursionError):
            text = []
    lines = [line.get('text') for line in text if isinstance(line, dict)] if isinstance(text, list) else []
    names = []
    for value in lines + [data.get('code_text')]:
        for name in BLANK_TEMPLATE.findall(str(value or '')):
            if name not in names:
                names.append(name)
    return names


def _request_field(name: str) -> str | None:
    """The request field named like a blank, as text, from the form or query or
    else a JSON body; dots reach into objects, in a form as brackets, e.g.,
    stock_entry[best_before_date]. None where it is missing or no text or number."""
    keys = name.split('.')
    form = _address_or_form()
    for key in (name, keys[0] + ''.join(f'[{key}]' for key in keys[1:])):
        if key in form:
            return form[key]
    written = _json_written()
    return _body_field(written, name) if request.environ.get('labeldesigner.json_object') else None


def _body_field(body: dict, name: str, joined=None) -> str | None:
    """The field name of body as text; dots reach into objects. None where it
    is missing or no text or number, a list written by joined(name, values)
    where it is given."""
    if name in body:
        value = body[name]
    else:
        value = body
        for key in name.split('.'):
            value = value.get(key) if isinstance(value, dict) else None
    if joined and isinstance(value, list):
        return joined(name, value)
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    return str(value)


def _font_name(font: str) -> str:
    """A font "<family>,<style>" as the font dropdown shows it."""
    family, _, style = font.partition(',')
    return f'{family} ({style})'


def _drawn_size(d: dict) -> str:
    """The label size a label is drawn on: on_size, where it is the same
    paper as the one it was made for, see tape.on_tape(), else label_size."""
    made, onto = d.get('label_size', DEFAULT_LABEL_SIZE), d.get('on_size')
    return onto if tape.one_paper(made, onto) else made


# The resolutions the labels are made with, those of a page of a PDF
_RESOLUTIONS = frozenset(label_dpi(label.identifier, high_res) for label in LABELS for high_res in (False, True))


def _noted(image: Image.Image, opened: Image.Image, dpi: int | None) -> Image.Image:
    """image, made of the one opened, with the resolution it was drawn at as a
    page of a PDF: dpi, else the one its file tells where the page was kept
    as a picture, see print_store.png()."""
    told = dpi or opened.info.get(print_store.PAGE_DPI)
    image.info.pop(print_store.PAGE_DPI, None)
    if told:
        image.info[print_store.PAGE_DPI] = str(told)
    return image


def _page_dots(image: Image.Image | None, label_size: str, high_res: bool) -> float | None:
    """How many dots of the label a dot of a page of a PDF is, as large as in
    its file, None for a picture. Only a resolution of a label counts."""
    told = str(image.info.get(print_store.PAGE_DPI, '')) if image is not None else ''
    drawn = next((dpi for dpi in _RESOLUTIONS if str(dpi) == told), None)
    return label_dpi(label_size, high_res) / drawn if drawn else None


def load_label_image(d: dict, files: dict) -> Image.Image | None:
    """Return the uploaded image, or the image stored with a repository label,
    converted to the image mode of the request. Of a PDF the first selected
    page."""
    return load_label_images(d, files, first_only=True)[0][0]


def load_label_images(d: dict, files: dict, first_only: bool = False, copies: int = 1, image_dir: str | None = None,
                      image_bytes: bytes | None = None, contrast: bool | None = None) -> tuple[list[Image.Image | None], int | None]:
    """The images of a label like load_label_image(), of a PDF one for each
    page pdf_pages selects, e.g. "1-3, 5" or "all", each printed as a label
    of its own. The second value is the page count of a PDF, None
    otherwise. Labels without image get [None]. A stored label has its
    image in image_dir, by default the repository, or in image_bytes where
    it was read with the label. contrast is _image_contrast(d) where it is
    known."""
    image_mode = _image_mode(d)
    bw_threshold = int(d.get('image_bw_threshold', 70))
    contrast = _image_contrast(d) if contrast is None else contrast
    # PDFs are rendered at the resolution the label is printed with
    size = _drawn_size(d)
    dpi = label_dpi(size, _whole_or(d.get('high_res'), 0) != 0 and prints_dense(size))
    pdf_pages = str(d.get('pdf_pages') or '')
    # Pages only make several labels of an image label
    first_only = first_only or not _shows_image(d)

    # Several uploads are printed one after the other, each as a label of its
    # own (of a PDF the selected pages). The page count is that of the first.
    uploads = files.getlist('image') if hasattr(files, 'getlist') else [files['image']] if files.get('image') is not None else []
    if uploads:
        # The page counts of PDFs, where they are read before
        counts = [None] * len(uploads)
        if first_only:
            uploads = uploads[:1]
        elif len(uploads) > 1:
            # Checked before any file is rendered
            counts = _page_counts(uploads)
            labels = sum(_file_labels(pdf_pages, count) for count in counts)
            max_count = _max_count(_drawn_size(d))
            if labels * copies > max_count:
                raise PageSelectionError(f"A print job must not have more than {max_count} labels, {len(uploads)} files "
                                         f"with {labels} labels and {copies} copies would be {labels * copies}")
        images, page_count = [], None
        for i, (upload, count) in enumerate(zip(uploads, counts)):
            opened, count = open_images(upload, upload.filename, dpi, pdf_pages, first_only, copies, count, _max_count(_drawn_size(d)))
            images += [_noted(_convert_image(image, image_mode, bw_threshold, contrast), image, dpi if count is not None else None) for image in opened]
            if i == 0:
                page_count = count
        return images, page_count

    # If no uploaded FileStorage was provided but the data references an
    # image filename (stored in repository), attempt to load it from the
    # repository directory and convert it consistent with uploaded images.
    image_ref = d.get('image')
    if isinstance(image_ref, str) and len(image_ref) > 0:
        try:
            image_path = os.path.join(image_dir or _get_repo_dir(), secure_filename(image_ref))
            if image_bytes is not None or os.path.exists(image_path):
                with (io.BytesIO(image_bytes) if image_bytes is not None else open(image_path, 'rb')) as fh:
                    images, page_count = open_images(fh, image_path, dpi, pdf_pages, first_only, copies,
                                                     max_count=_max_count(_drawn_size(d)))
                    return [_noted(_convert_image(image, image_mode, bw_threshold, contrast), image, dpi if page_count is not None else None)
                            for image in images], page_count
        except PageSelectionError:
            raise
        except Exception:
            current_app.logger.exception('Failed to load repository image')
    return [None], None


def _page_counts(uploads: list) -> list[int | None]:
    """The page count of each upload that is a PDF, None for other files."""
    return [pdf_page_count(upload) if _is_pdf(upload, upload.filename) else None for upload in uploads]


def _file_labels(pdf_pages: str, page_count: int | None) -> int:
    """The labels a file prints: of a PDF of page_count pages each page
    pdf_pages selects, one of another file."""
    return len(selected_pdf_pages(pdf_pages, page_count)) if page_count is not None else 1


def _placed_image_size(image: Image.Image, crop: bool, rotation: int) -> tuple[float, float]:
    """Size of the image after the crop and rotation the label applies."""
    if crop:
        image = SimpleLabel._crop_image_to_content(image)
    angle = math.radians(rotation)
    cos, sin = abs(math.cos(angle)), abs(math.sin(angle))
    return image.width * cos + image.height * sin, image.width * sin + image.height * cos


def _fitting_orientation(image: Image.Image, width: int, height: int, orientation: LabelOrientation,
                         margins: tuple = (0, 0, 0, 0), crop: bool = False, rotation: int = 0) -> tuple:
    """Canvas size and orientation of a die-cut label that show the fitted
    image largest: the given ones or the ones turned by 90 degrees."""
    image_width, image_height = _placed_image_size(image, crop, rotation)
    margin_left, margin_right, margin_top, margin_bottom = margins

    def fitted_scale(canvas_width, canvas_height):
        return min(max(canvas_width - margin_left - margin_right, 1) / image_width,
                   max(canvas_height - margin_top - margin_bottom, 1) / image_height)

    if fitted_scale(height, width) > fitted_scale(width, height):
        turned = LabelOrientation.STANDARD if orientation == LabelOrientation.ROTATED else LabelOrientation.ROTATED
        return height, width, turned
    return width, height, orientation


def _template_env_vars() -> frozenset:
    """Environment variables label templates are allowed to insert."""
    allowed = current_app.config.get('LABEL_TEMPLATE_ENV_VARS', '')
    if isinstance(allowed, str):
        allowed = allowed.split(',')
    return frozenset(name.strip() for name in allowed if name.strip())


def _get_label_dimensions(label_size: str, high_res: bool = False):
    label = label_of(label_size)
    if label is None:
        raise LookupError("Unknown label_size")
    # A label is made for one label of a page, see sheets
    dimensions = sheets.piece(label).dots_printable
    if high_res:
        return (2 * dimensions[0], 2 * dimensions[1])
    return dimensions


def _canvas(label_size: str, high_res: bool, orientation: LabelOrientation) -> tuple[int, int]:
    """Width and height of the canvas of a label: its longer side across the
    canvas, rotated along it."""
    short, long = sorted(_get_label_dimensions(label_size, high_res))
    return (short, long) if orientation == LabelOrientation.ROTATED else (long, short)


def _convert_image(img: Image.Image, image_mode: str, bw_threshold: int = 70, contrast: bool = False) -> Image.Image:
    if image_mode == 'grayscale':
        return convert_image_to_grayscale(img)
    elif image_mode == 'red_and_black':
        return convert_image_to_red_and_black(img)
    elif image_mode == 'colored':
        return stronger_contrast(img) if contrast else img
    else:
        return convert_image_to_bw(img, bw_threshold)


def _image_label(img: Image.Image, label_size: str, label_orientation: LabelOrientation, image_mode: str,
                 bw_threshold: int = 70, contrast: bool = False, high_res: bool = False, colors: str = 'vivid') -> SimpleLabel:
    """A label of img alone, converted to image_mode and scaled to the
    label size, in colors (see _resolved_colors()). On die-cut labels the
    image is turned like with auto-fit in the label designer."""
    label_type = _label_type(label_of(label_size).form_factor)
    width, height = _canvas(label_size, high_res, label_orientation)
    img = _convert_image(img, image_mode, bw_threshold, contrast)
    colors = _resolved_colors(colors, label_size, img)
    if label_type == LabelType.DIE_CUT_LABEL:
        width, height, label_orientation = _fitting_orientation(img, width, height, label_orientation)
    image = _scale_image_to_label(img, width, height, label_type == LabelType.ENDLESS_LABEL,
                                  label_orientation == LabelOrientation.ROTATED)
    shape = {'width': width, 'height': height, 'content': IMAGE_CONTENT.get(image_mode, LabelContent.IMAGE_BW).name,
             'orientation': label_orientation.name, 'type': label_type.name}
    label = _image_label_of(shape, image, _saturation_for(label_size, colors))
    label.shape, label.image_colors = shape, colors
    return label


# The image mode of a label of an image alone by its content
IMAGE_MODE_OF = {content.name: mode for mode, content in IMAGE_CONTENT.items()}


def _image_label_of(shape: dict, image: Image.Image, saturation: float = 1.0) -> SimpleLabel:
    """A label of image alone, of the size and kind _image_label() gave it."""
    return SimpleLabel(width=shape['width'], height=shape['height'], label_content=LabelContent[shape['content']],
                       label_orientation=LabelOrientation[shape['orientation']], label_type=LabelType[shape['type']],
                       image=image, image_fit=True, text=[], image_saturation=saturation)


def _image_recipe(labels: list, high_res: bool, fast: bool) -> dict:
    """How the labels of images alone (see _image_label()) are made again,
    each of its image, in the colors each was printed in."""
    return {'kind': 'image', 'shapes': [dict(label.shape, image=i) for i, label in enumerate(labels)], 'high_res': high_res, 'fast': fast,
            'image_colors': [label.image_colors for label in labels]}


def _scale_image_to_label(img: Image.Image, width: int, height: int, endless: bool, rotated: bool) -> Image.Image:
    """img scaled to a canvas of width and height."""
    img_width, img_height = img.size
    if endless:
        # For endless labels, scale to fill the fixed dimension and let length vary
        if rotated:
            scale = height / img_height
        else:
            scale = width / img_width
    else:
        # For die-cut labels, fit within both dimensions
        scale = min(width / img_width, height / img_height)

    new_size = (max(1, int(img_width * scale)), max(1, int(img_height * scale)))
    check_image_size(*new_size)
    return img.resize(new_size, Image.Resampling.LANCZOS)


@bp.route('/api/webhook/print', methods=['POST'])
def webhook_print():
    """
    Webhook endpoint for external services to print images directly.

    URL: POST /labeldesigner/api/webhook/print

    Accepts multiple images via multipart form-data or JSON with base64-encoded
    images. Each image is scaled to fit the target label dimensions and printed
    as one job with a cut after each label. On die-cut labels each image is
    turned to the orientation that shows it largest.

    Authentication:
        The webhook is disabled unless the WEBHOOK_PASSWORD environment variable
        (or config key) is set. Generate a secure password with:

            python3 -c "import secrets; print(secrets.token_urlsafe(32))"

        Then export it before starting the server:

            export WEBHOOK_PASSWORD="<generated-password>"

        Authenticate requests using one of:
        - Authorization header: ``Authorization: Bearer <password>``
        - Form field: ``password=<password>``
        - JSON body field: ``"password": "<password>"``

        The password is not accepted as query parameter because URLs end up
        in access logs.

    Multipart form-data:
        - images: one or more image files (field name "images")
        - label_size: label size identifier (default: that of the tape the printer reports, else as set in the printer settings, else from config)
        - orientation: "standard" or "rotated" (default: from config)
        - image_mode: "grayscale", "black_and_white" (also "bw"), "red_and_black", "colored" (default: from config)
        - bw_threshold: black/white threshold 0-255 (default: from config)
        - high_res: 0 or 1 for 600 DPI (default: as the quality set in the printer settings, else 0)
        - fast_printing: 0 or 1, 1 prints faster and a little less sharp (default: as the quality set in the printer settings, else 0)
        - image_contrast: 0 or 1, 1 prints the images with stronger contrast on the tapes of the VC-500W (default: 0)
        - image_colors: "natural", "vivid" or "auto" in any case, checked on every tape, used on the tapes of the VC-500W: natural prints the images in their own colors, vivid brighter, also with image_contrast 1, auto photos natural and drawings vivid (default: vivid)
        - leaves_first: "top" or "bottom", the end of the labels that leaves the printer first (default: as set in the printer settings, else as the driver prints them)
        - printer: printer device specifier (default: from config)
        - model: printer model (default: from config)

    JSON payload:
        {
            "images": [
                {"data": "<base64>", "mime": "image/png"},
                ...
            ],
            "label_size": "62",
            "orientation": "standard",
            "image_mode": "grayscale",
            "bw_threshold": 70,
            "high_res": 0,
            "printer": "...",
            "model": "..."
        }
    """
    # Webhook is disabled unless WEBHOOK_PASSWORD is configured
    webhook_password = configured(current_app, 'WEBHOOK_PASSWORD')
    if not webhook_password:
        return _fail('Webhook is not enabled', 403)

    # The JSON body, read once, none for a multipart upload
    jdata = _json_body()

    # Authenticate: accept password via Authorization Bearer token, form field, or JSON field,
    # compared as LABELBURG_PASSWORD is
    given = request.form.get('password', '') or jdata.get('password', '')
    provided = (password_sent(request.headers.get('Authorization', ''), basic=False, bare=True)
                or (given.encode('utf-8') if isinstance(given, str) else b''))
    if not provided or not same(provided, webhook_password, 'WEBHOOK_PASSWORD'):
        return _fail('Unauthorized', 401)

    # Collect images from request: multipart file uploads first, otherwise
    # a JSON payload with base64 images. Checked before the printer is asked
    # for its tape.
    uploaded_files = [f for f in request.files.getlist('images') if f.filename]
    json_images = jdata.get('images') if isinstance(jdata.get('images'), list) else []
    # A whole sheet of labels may be more: without a label size as on the
    # largest sheet, checked again once the label size is known
    asked_size = _requested('label_size')
    max_count = _max_count(asked_size) if label_of(asked_size) else max(_max_count(size.identifier) for size in LABELS)
    if len(uploaded_files or json_images) > max_count:
        return _fail(f'Too many images, at most {max_count} per request', 400)
    # Plain base64 strings or objects with them as data
    encoded = [entry if isinstance(entry, str) else entry['data'] for entry in json_images
               if isinstance(entry, str) or isinstance(entry, dict) and 'data' in entry]
    if not uploaded_files and not encoded:
        return _fail('No images provided', 400)

    try:
        # Merge parameters from query/form and JSON body (query/form takes precedence)
        def _param(key, default):
            return _given(_requested(key), default)

        device, model = _resolved_printer(_param('printer', None), _param('model', None))
        settings = _settings_of(device)
        requested = {key: _requested(key) for key in ('label_size', 'high_res', 'fast_printing', 'leaves_first')}
        requested['label_size'] = stored_label_size(requested['label_size'])
        # Validate label_size, before the printer is asked for its tape
        if requested['label_size'] is not None and label_of(requested['label_size']) is None:
            current_app.logger.warning('Webhook print job refused: unknown label_size %r', requested['label_size'])
            return _fail('Unknown label_size', 400)
        loaded = _loaded_tape(device, model, settings)
        # The quality and which end leaves first the request leaves out as set in the printer settings
        given = printer_settings.for_printing(settings, model, _sized(requested, loaded))
        orientation = _param('orientation', current_app.config['LABEL_DEFAULT_ORIENTATION'])
        image_mode = _param('image_mode', current_app.config['IMAGE_DEFAULT_MODE'])
        bw_threshold = int(_param('bw_threshold', current_app.config['IMAGE_DEFAULT_BW_THRESHOLD']))
        high_res = _whole_or(given['high_res'], 0) != 0
        fast = _whole_or(given['fast_printing'], 0) != 0

        placed = tape.on_tape({'label_size': given['label_size'], 'orientation': orientation}, loaded)
        label_size, orientation = _drawn_size(placed), placed['orientation']
        contrast = _image_contrast({'label_size': label_size, 'image_contrast': _requested('image_contrast')})
        # Left out vivid: a picture sent may be a preview, in the colors chosen already
        asked = _requested('image_colors')
        colors = _image_colors({'image_colors': asked if str(asked or '').strip() else 'vivid'}, contrast)
        try:
            image_mode = check_image_mode(image_mode, current_app.config['IMAGE_DEFAULT_MODE'])
        except ValueError:
            return _fail(IMAGE_MODE_REFUSED, 400)
        try:
            leaves_first = _leaves_first(given['leaves_first'])
        except ValueError as e:
            return _fail(refusals.message(e, refusals.INVALID_INPUT), 400)
        # Images stay in color on the tapes of the VC-500W, printed at its resolution
        color = _palette(label_size) == 'color'
        if color:
            image_mode, high_res = 'colored', False
        high_res = high_res and prints_dense(label_size)
        # The message is returned without an exception, those may contain
        # details that should not reach the client
        problem = label_size_problem(label_size, model) or resolution_problem(model, high_res)
        if problem:
            return _fail(problem, 400)
        on_sheet = _sheet_options(label_size, _requested, settings, device)
        if len(uploaded_files or json_images) > (max_count := _max_count(label_size)):
            return _fail(f'Too many images, at most {max_count} per request', 400)

        label_orientation = LabelOrientation.ROTATED if orientation == 'rotated' else LabelOrientation.STANDARD

    except ValueError as e:
        return _refused('Webhook print job', e, refusals.INVALID_INPUT)
    except Exception as e:
        current_app.logger.exception(e)
        return _fail('Invalid request parameters', 400)

    def prepare(img: Image.Image) -> SimpleLabel:
        # Converted and scaled right away, so only label sized images are kept
        return _image_label(img, label_size, label_orientation, image_mode, bw_threshold, contrast, high_res, colors)

    labels = []
    dpi = label_dpi(label_size, high_res)
    try:
        for f in uploaded_files:
            labels.append(prepare(open_image(f, f.filename, dpi)))

        if not uploaded_files:
            for entry in encoded:
                labels.append(prepare(open_image(BytesIO(base64.b64decode(entry)), '', dpi)))

    except Exception as e:
        current_app.logger.exception(e)
        return _fail('Failed to read images', 400)

    # Queue each image
    try:
        printer = _queue(model, device, label_size)
        printer.leaves_first = leaves_first
        printer.start, printer.cut_lines, printer.goes_on = on_sheet
        for label in labels:
            printer.add_label_to_queue(label, high_res=high_res, fast=fast)
        drawn = printer.check()
    except Exception as e:
        current_app.logger.exception(e)
        return _fail('Failed to print labels', 400)
    title = _job_title({}, drawn, upload=uploaded_files[0].filename if uploaded_files else None)
    return _queued(printer, run=_noting_sheet(printer, len(labels)), title=title, source=_job_source('webhook'), labels=len(labels),
                   recipe=_image_recipe(labels, high_res, fast), images=[label.image for label in labels], drawn=drawn,
                   extra={'count': len(labels)})


# --- Homebox ------------------------------------------------------------------
# Homebox gets its labels from an external label service with GET and runs a
# print command for them, which sends the image back with POST. Homebox
# replaces the query of the service address, so a saved label is named in
# its path.
HOMEBOX_DEMO = 'storage/013-homebox-62.json'
HOMEBOX_NO_IMAGE = 'Send the label as an image, e.g. the file Homebox made'


def _homebox_printer() -> tuple[str, str, dict, tape.Tape]:
    """The printer labels for Homebox are made for, the first one as in the
    label designer: its device, its model as prints resolve it, its
    settings and the tape loaded in it, as its status tells it."""
    status = get_ptr_status(current_app.config, _added_printers())
    printers = status.get('printers') or [status]
    return _printer_of(next((p for p in printers if p.get('path') == status.get('selected')), printers[0]))


def _printer_of(state: dict) -> tuple[str, str, dict, tape.Tape]:
    """The device of a printer of the status, its model as prints resolve
    it, its settings and the tape loaded in it."""
    device = state.get('path')
    model = _demo_model(_kept_settings()) if is_simulation(device) else drivers.resolve(device, state.get('model'))[1]
    settings = _settings_of(device)
    return device, model, settings, _tape_of(state, model, settings)


def _as_set_for_printer(data: dict, settings: dict, model: str) -> dict:
    """A label as printed on the printer: in the quality and leaving first
    as set in its printer settings rather than as saved with the label, cut
    as set there where the label leaves it out."""
    own = {key: value for key, value in data.items() if key not in ('high_res', 'fast_printing', 'leaves_first')}
    kept = printer_settings.for_printing(settings, model, own)
    return {**{key: value for key, value in data.items() if key != 'leaves_first'}, **kept}


def _homebox_label(name: str | None, label_size: str) -> tuple[dict, str, bytes | None]:
    """The saved label name, else the demo label "Homebox" on label_size:
    wide, i.e. along endless tape and across die-cut labels. With the folder
    of its image and the image read with it."""
    if name is None:
        data = demos.load(HOMEBOX_DEMO)
        endless = _label_type(label_of(label_size).form_factor) == LabelType.ENDLESS_LABEL
        data.update(label_size=label_size, orientation='rotated' if endless else 'standard', text=json.dumps(data['text']))
        return data, demos.IMAGE_DIR, None
    data, image_bytes = _load_repo_json(name)
    return data, _get_repo_dir(), image_bytes


def _along_endless_tape(img: Image.Image, label_size: str, high_res: bool) -> LabelOrientation:
    """How an image is printed on endless tape: as made where a side is as
    wide as the tape, e.g. a label made here, else its longer side along
    the tape."""
    across = _get_label_dimensions(label_size, high_res)[0]
    if img.width == across:
        return LabelOrientation.STANDARD
    if img.height == across or img.width > img.height:
        return LabelOrientation.ROTATED
    return LabelOrientation.STANDARD


@bp.route('/api/homebox', methods=['GET', 'POST'])
@bp.route('/api/homebox/<name>', methods=['GET', 'POST'])
def homebox(name: str | None = None):
    """GET: the label for Homebox as PNG, the saved label name or the demo
    label "Homebox" on the tape in the printer, its blanks filled with the
    fields Homebox sends, e.g. TitleText and URL. POST: print the image of
    the body on the same label."""
    try:
        device, model, settings, loaded = _homebox_printer()
        data, image_dir, image_bytes = _homebox_label(name, loaded.id)
        # Made as printed, at the resolution of the quality set and on the
        # tape loaded in the printer
        data = tape.on_tape(_as_set_for_printer(_sized(data, loaded), settings, model), loaded)
    except FileNotFoundError:
        return _fail('Not found', 404)
    except LabelsBusy:
        return _busy()
    except (devices.OtherPrinterOnly, ipp.NotOnIpp) as e:
        # A printer of a model that cannot print at its address
        return _refused('Homebox label', e, refusals.INVALID_INPUT)
    except Exception as e:
        current_app.logger.exception(e)
        return _fail('Failed to load file', 500)
    if request.method == 'GET':
        return _preview_response(data, image_dir, image_bytes)

    label_size = _drawn_size(data)
    high_res = _high_res(data)
    try:
        img = open_image(BytesIO(request.get_data()), '', label_dpi(label_size, high_res))
    except Exception as e:
        _log_refused_request('Homebox label', e)
        return _fail(HOMEBOX_NO_IMAGE, 400)
    taken = _Taken(name, 1)
    try:
        # The label the GET showed, its continuing counters go on
        taken.take(data)
        on_die_cut = LabelOrientation.ROTATED if data.get('orientation') == 'rotated' else LabelOrientation.STANDARD
        printer, label, fast, drawn = _image_job(img, device, model, settings, data, 1, on_die_cut)
    except Exception as e:
        taken.give_back()
        return _refused('Print job', e, refusals.PRINT_FAILED)
    return _queued(printer, run=_noting_sheet(printer, 1), title=_job_title({'name': name}, drawn), source=_job_source('homebox'),
                   labels=1, recipe=_image_recipe([label], high_res, fast), images=[label.image], drawn=drawn, not_queued=taken.give_back)


# --- Kept ---------------------------------------------------------------------
# Kept's label webhook posts the data of a thing, container or place as JSON.
# Its name is a field of the body, so the saved label is named in the path.
@bp.route('/api/kept/<name>', methods=['POST'])
def kept_print(name: str):
    """Print the saved label name with its blanks filled from what Kept's
    label webhook sends, copies as Kept asks. A test of the webhook makes
    the job as it would print and prints nothing."""
    # Its numbers as written, e.g. a quantity of 2.50
    body = _json_written()
    if not isinstance(body, dict):
        return _refused('Kept label', ValueError(kept_labels.NOT_JSON), refusals.INVALID_INPUT)

    def respond(data, image_bytes):
        try:
            value = body.get('copies')
            copies = kept_labels.copies(value, isinstance(value, _Written))
        except ValueError as e:
            return _refused('Kept label', e, refusals.INVALID_INPUT)
        # Every field fills its blank, also those named like a parameter, e.g. name
        filled = {**_blank_values(data.get('blanks')),
                  **{blank: value for blank in _blank_names(data) if (value := _body_field(body, blank, kept_labels.joined)) is not None}}
        return _print_stored_label(data, _get_repo_dir(), image_bytes, filled, named=True, source='kept', copies=copies,
                                   too_many=kept_labels.TOO_MANY_COPIES, check_only=body.get('test') is True)
    return _saved_response(respond, 'Failed to load file', name)


def _image_job(img: Image.Image, device: str, model: str, settings: dict, data: dict, copies: int,
               on_die_cut: LabelOrientation = LabelOrientation.STANDARD, requested=_requested) -> tuple[PrinterQueue, SimpleLabel, bool, Drawn]:
    """The job of copies of a label of img alone, on the label of data, cut,
    leaving first and fast as requested(key) tells, else data: printed as it
    is shown, dithered like the labels made here. With the label, whether it
    prints fast and its first label as drawn."""
    label_size = _drawn_size(data)
    high_res = _high_res(data)
    device, model = _printer(device, model, shown=True)
    printer = _queue(model, device, label_size)
    printer.cut, printer.half_cut, printer.chain = _cutting(requested, data)
    check_cut(printer.cut, printer.model)
    printer.leaves_first = _leaves_first(requested('leaves_first') or data.get('leaves_first'))
    _on_sheet(printer, requested, settings)
    if _label_type(label_of(label_size).form_factor) == LabelType.ENDLESS_LABEL:
        orientation = _along_endless_tape(img, label_size, high_res)
    else:
        orientation = on_die_cut
    image_mode = {'color': 'colored', 'red': 'red_and_black'}.get(_palette(label_size), 'grayscale')
    fast = requested('fast_printing')
    label, fast = _image_label(img, label_size, orientation, image_mode, high_res=high_res), _whole(fast if fast is not None else data.get('fast_printing') or 0) != 0
    for _ in range(copies):
        printer.add_label_to_queue(label, high_res=high_res, fast=fast)
    return printer, label, fast, printer.check()


# --- Fridge Assistant ---------------------------------------------------------
# Fridge Assistant (a Home Assistant integration) prints through its label
# printer add-on: GET printers tells each printer with the size of its label in
# pixels, which it draws its label for, POST print sends that picture.
FRIDGE_ASSISTANT_NO_IMAGE = 'Send the label as a picture in the field file'
FRIDGE_ASSISTANT_NO_PRINTER = 'No printer of this name'
FRIDGE_ASSISTANT_FAILED = 'The printers could not be listed, the log of the server names the reason'
# Fridge Assistant's own label is 54 x 101 mm, the length of one on endless tape
FRIDGE_ASSISTANT_ASPECT = 101 / 54
# Fridge Assistant waits 8 s for the printers; asking them may take longer,
# e.g. while the label designer looks for printers
FRIDGE_ASSISTANT_WAIT = 5.0
FRIDGE_ASSISTANT_SEARCHING = 'Still looking for printers, try again in a moment'
_fridge_assistant_status_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='fridge-assistant')
# The status query running for Fridge Assistant, which the next request waits for too
_fridge_assistant_asking = None
_fridge_assistant_lock = threading.Lock()
# A printer that cannot print here, see the Homebox label, or that failed to
# tell its model or label, e.g. one on USB taken off meanwhile
CANNOT_PRINT_HERE = (devices.OtherPrinterOnly, ipp.NotOnIpp, OSError, LookupError)


class FridgeAssistantSearching(Exception):
    """No status of the printers within the time Fridge Assistant waits."""


class _FridgePrinter(NamedTuple):
    name: str
    device: str
    model: str
    settings: dict
    # The label as printed: its size, quality, cutting and which end leaves first
    data: dict
    native_px: tuple[int, int]
    dpi: int


def _fridge_assistant_listed(patient: bool = False) -> list[tuple[str, dict]]:
    """The printers of the label designer as (name, status), the one it
    starts with first. Where asking them takes longer than
    FRIDGE_ASSISTANT_WAIT, as told last, else FridgeAssistantSearching;
    patient waits for the answer. A name several printers have
    is followed by the address, one without a model is named by it."""
    global _fridge_assistant_asking
    added = _added_printers()
    with _fridge_assistant_lock:
        if _fridge_assistant_asking is None or _fridge_assistant_asking.done():
            _fridge_assistant_asking = _fridge_assistant_status_pool.submit(
                _as_in_this_request(lambda: get_ptr_status(current_app.config, added)))
        asking = _fridge_assistant_asking
    try:
        status = asking.result(timeout=None if patient else FRIDGE_ASSISTANT_WAIT)
    except concurrent.futures.TimeoutError:
        status = last_ptr_status()
        if status is None:
            raise FridgeAssistantSearching()
    listed = sorted(status.get('printers') or [status], key=lambda p: p.get('path') != status.get('selected'))
    names = [_printer_name(p.get('path'), p['model']) if p.get('model') not in (None, '', 'Unknown') else p.get('name') or p.get('path')
             for p in listed]
    return [(f"{name} ({state.get('path')})" if names.count(name) > 1 else name, state) for name, state in zip(names, listed)]


def _fridge_assistant_printer(name: str, state: dict) -> _FridgePrinter:
    """A printer with the label in it, as Fridge Assistant draws for it: on
    endless tape as long as its own label is in proportion."""
    device, model, settings, loaded = _printer_of(state)
    data = _as_set_for_printer(_sized({}, loaded), settings, model)
    label_size, high_res = _drawn_size(data), _high_res(data)
    across, along = _get_label_dimensions(label_size, high_res)
    if _label_type(label_of(label_size).form_factor) == LabelType.ENDLESS_LABEL:
        along = round(across * FRIDGE_ASSISTANT_ASPECT)
    return _FridgePrinter(name, device, model, settings, data, (across, along), label_dpi(label_size, high_res))


@bp.after_request
def _fridge_assistant_answer(response):
    """The answers to Fridge Assistant as it reads them, also a refused
    password: ok, else the reason in error."""
    if request.endpoint not in ('labeldesigner.fridge_assistant_printers', 'labeldesigner.fridge_assistant_print'):
        return response
    answer = response.get_json(silent=True)
    if not isinstance(answer, dict) or 'ok' in answer or not {'success', 'error'} & answer.keys():
        return response
    told = {key: value for key, value in answer.items() if key not in ('success', 'message', 'error')}
    reason = answer.get('message') or answer.get('error') or 'Failed'
    told = {'ok': True, **told} if answer.get('success') else {'ok': False, 'error': reason, **told}
    response.set_data(current_app.json.dumps(told))
    return response


@bp.route('/api/fridge-assistant/printers', methods=['GET'])
def fridge_assistant_printers():
    """The printers as Fridge Assistant asks its label printer add-on for
    them: each with its name, the size of its label in pixels and its
    resolution, the one the label designer starts with the default. A
    printer that cannot print here is left out."""
    told = []
    try:
        for name, state in _fridge_assistant_listed():
            try:
                printer = _fridge_assistant_printer(name, state)
            except CANNOT_PRINT_HERE as e:
                _log_refused_request('Fridge Assistant printer', e)
                continue
            # Told connected: Fridge Assistant prints only on one that is,
            # and the queue of the printer holds the label until it prints
            told.append({'name': printer.name, 'default': not told, 'connected': True, 'native_px': list(printer.native_px),
                         'dpi': printer.dpi, 'label': _drawn_size(printer.data)})
    except LabelsBusy:
        return _busy()
    except FridgeAssistantSearching:
        return _fail(FRIDGE_ASSISTANT_SEARCHING, 503)
    except Exception as e:
        current_app.logger.exception(e)
        return _fail(FRIDGE_ASSISTANT_FAILED, 500)
    return jsonify({'printers': told})


@bp.route('/api/fridge-assistant/print', methods=['POST'])
def fridge_assistant_print():
    """Print the picture Fridge Assistant sends in file, copies times, on the
    printer it names, else the one the label designer starts with. Quality,
    cutting and which end leaves first are as set for the printer."""
    upload = request.files.get('file')
    if upload is None:
        return _fail(FRIDGE_ASSISTANT_NO_IMAGE, 400)
    wanted = request.form.get('printer')
    try:
        chosen = None
        # Fridge Assistant waits 30 s for a print, the status is waited for
        for name, state in _fridge_assistant_listed(patient=True):
            if wanted and wanted not in (name, state.get('path')):
                continue
            try:
                chosen = _fridge_assistant_printer(name, state)
                break
            except CANNOT_PRINT_HERE as e:
                # The one named, else the next one, as the list tells them
                if wanted:
                    return _refused('Fridge Assistant label', e, refusals.INVALID_INPUT)
                _log_refused_request('Fridge Assistant printer', e)
        if chosen is None:
            return _fail(FRIDGE_ASSISTANT_NO_PRINTER, 404)
    except LabelsBusy:
        return _busy()
    except Exception as e:
        current_app.logger.exception(e)
        return _fail(FRIDGE_ASSISTANT_FAILED, 500)
    label_size, high_res = _drawn_size(chosen.data), _high_res(chosen.data)
    try:
        copies = _check_print_count(_whole_or(request.form.get('copies'), 1), label_size)
    except ValueError as e:
        _log_refused_request('Fridge Assistant label', e)
        return _fail(f'copies must be 1 to {_max_count(label_size)}', 400)
    try:
        img = open_image(upload, upload.filename or '', label_dpi(label_size, high_res))
    except Exception as e:
        _log_refused_request('Fridge Assistant label', e)
        return _fail(FRIDGE_ASSISTANT_NO_IMAGE, 400)
    try:
        # As set for the printer, nothing of the request but the picture and copies
        printer, label, fast, drawn = _image_job(img, chosen.device, chosen.model, chosen.settings, chosen.data, copies, requested=lambda key: None)
    except Exception as e:
        return _refused('Print job', e, refusals.PRINT_FAILED)
    return _queued(printer, run=_noting_sheet(printer, copies), title=_job_title({}, drawn, fallback='Fridge Assistant'),
                   source=_job_source('fridge_assistant'), labels=copies,
                   recipe=dict(_image_recipe([label], high_res, fast), copies=copies), images=[label.image], drawn=drawn)
