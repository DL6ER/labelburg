"""LABELBURG_PASSWORD: with it set, every page and the API ask for it.
Browsers sign in once and keep a cookie for a year, other programs send it
with each request as a bearer token or by HTTP Basic, any user name. Open
are the sign-in page, the static files (its style sheet, the icons and the
manifest, which browsers load without cookies), the webhook, which has
WEBHOOK_PASSWORD, and the MCP endpoint, which checks on its own."""
import base64
import binascii
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
from collections import OrderedDict
from urllib.parse import quote, urlparse, urlsplit

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.wrappers import Response

from app import labels_folder
from app.hosts import from_another_site

try:
    import fcntl
except ImportError:
    # Windows: one process
    fcntl = None

bp = Blueprint('password', __name__, template_folder='templates')

# A sign-in lasts a year
MAX_AGE = 365 * 24 * 3600
# After as many wrong passwords from a client address, it is refused for
# LOCKOUT seconds, which slows down guessing without holding a thread
TRIES = 5
LOCKOUT = 60
# Client addresses counted at most, the one wrong the longest ago goes first
MAX_COUNTED = 1000
# The key without SECRET_KEY, in the folder of the labels: saved labels
# never start with a dot
KEY_FILE = '.secret_key'
# A shorter key there is made anew
MIN_KEY = 32
# Marks the requests the MCP tools send to the API: a client cannot put an
# object into the environ
INTERNAL = object()
OPEN = frozenset({'static', 'password.signin', 'password.signout', 'labeldesigner.webhook_print'})
REFUSED = 'Wrong or missing password'
# Bytes of a password sent at most, a longer one is wrong, unless the one
# set is longer
MAX_SENT = 1024
# Rounds of the key derivations of the sign-in, the preview links and what a
# password sent is compared by
DIGEST_ROUNDS = 10_000
TOO_MANY = 'Too many tries. Try again in a minute.'
_now = time.monotonic


class _Worked:
    """What is worked out once of the key and the password: the name of the
    cookie, what a sign-in keeps and the key of the addresses."""

    def __init__(self, key: bytes, word: str):
        self.word = word
        # Instances on several ports of one host get cookies of their own
        self.cookie = 'labelburg_' + hmac.new(key, b'cookie', hashlib.sha256).hexdigest()[:8]
        self.signin = _digest(key, b'signin', word).hex()
        self.links = _digest(key, b'links', word)
        self.signer = URLSafeTimedSerializer(key, salt='labelburg-signin')


class _State:
    """Of an app: its key, what is worked out of it, and of each client
    address the number of wrong passwords and the time of the last."""

    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.worked = None
        self.counting = threading.Lock()
        # Of each secret by its name: itself, what it is compared by and the
        # most bytes sent
        self.secrets: dict[str, tuple[str, bytes, int]] = {}
        # By the secret and the client address
        self.wrong: OrderedDict[tuple[str, str], tuple[int, float]] = OrderedDict()


def _state(app) -> _State:
    state = app.extensions.get('password')
    return state if state is not None else app.extensions.setdefault('password', _State())


def configured(app, key: str) -> str:
    """A secret of the configuration, empty without one. Spaces around it,
    e.g. left in a compose file, are no part of it."""
    value = app.config.get(key)
    return str(value).strip() if value else ''


def password(app) -> str:
    """LABELBURG_PASSWORD, empty without one."""
    return configured(app, 'LABELBURG_PASSWORD')


def mcp_token(app) -> str:
    """MCP_TOKEN, empty without one."""
    return configured(app, 'MCP_TOKEN')


def secret_key(app) -> bytes:
    """SECRET_KEY, else a key made once and kept in the folder of the labels,
    so that a sign-in outlives a restart."""
    state = _state(app)
    if state.key is None:
        with state.lock:
            if state.key is None:
                state.key = _key(app)
    return state.key


def _worked(app, word: str) -> _Worked:
    state = _state(app)
    worked = state.worked
    if worked is None or worked.word != word:
        key = secret_key(app)
        # Made by one request, the others take it
        with state.lock:
            worked = state.worked
            if worked is None or worked.word != word:
                worked = state.worked = _Worked(key, word)
    return worked


def _key(app) -> bytes:
    if app.secret_key:
        return app.secret_key if isinstance(app.secret_key, bytes) else str(app.secret_key).encode()
    path = os.path.join(labels_folder(app), KEY_FILE)
    try:
        if _valid(key := _kept(path)):
            return key
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Made by one process at a time, the others take it
        with _locked(f'{path}.lock'):
            if _valid(key := _kept(path)):
                return key
            if key is not None:
                app.logger.warning('%s holds no key, a new one is made', path)
            # Written beside it and moved into place, never read half-written
            key, written = secrets.token_hex(32).encode(), f'{path}.{secrets.token_hex(4)}'
            try:
                with os.fdopen(os.open(written, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as fh:
                    fh.write(key)
                os.replace(written, path)
            finally:
                with contextlib.suppress(OSError):
                    os.remove(written)
            return key
    except OSError as e:
        app.logger.warning('%s cannot be kept (%s), sign-ins end with a restart', path, e.strerror)
        return secrets.token_hex(32).encode()


def _valid(key: bytes | None) -> bool:
    return key is not None and len(key) >= MIN_KEY


def _kept(path: str) -> bytes | None:
    """The key kept at path, None where there is none."""
    try:
        with open(path, 'rb') as fh:
            return fh.read().strip()
    except FileNotFoundError:
        return None


@contextlib.contextmanager
def _locked(path: str):
    """The lock file at path held, where the file system can lock it."""
    with open(path, 'a') as fh:
        if fcntl is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _bytes(word: str) -> bytes:
    # As a client sends it, also where the environment holds bytes that are no UTF-8
    return word.encode('utf-8', 'surrogateescape')


def _digest(key: bytes, purpose: bytes, word: str) -> bytes:
    # A key derivation, made once for each key and password
    return hashlib.pbkdf2_hmac('sha256', _bytes(word), key + b'\0' + purpose, DIGEST_ROUNDS)


def link_key(app) -> bytes | None:
    """The key of addresses answered without the password, e.g. the previews
    of the MCP tools, which chats load as images. None without
    LABELBURG_PASSWORD, another password makes the addresses before
    invalid."""
    word = password(app)
    return _worked(app, word).links if word else None


def _signed_in(worked: _Worked) -> bool:
    """Whether the request has the cookie of a sign-in with this password."""
    cookie = request.cookies.get(worked.cookie)
    if not cookie:
        return False
    try:
        kept = worked.signer.loads(cookie, max_age=MAX_AGE)
    except BadSignature:
        return False
    return isinstance(kept, str) and hmac.compare_digest(kept, worked.signin)


def _wire(value: str) -> bytes:
    """A header value as it was sent: WSGI hands it over decoded as Latin-1."""
    try:
        return value.encode('latin-1')
    except UnicodeEncodeError:
        return value.encode('utf-8')


def sent(header: str, basic: bool = True, bare: bool = False) -> bytes | None:
    """The password an Authorization header sends as a bearer token, or with
    basic by HTTP Basic with any user name, with bare also as the whole
    header, as the webhook takes it. None where it sends none."""
    scheme, _, value = header.strip().partition(' ')
    scheme, value = scheme.lower(), value.strip()
    if scheme == 'bearer' and value:
        return _wire(value)
    if basic and scheme == 'basic' and value:
        try:
            return base64.b64decode(_wire(value), validate=True).partition(b':')[2]
        except binascii.Error:
            return b''
    if bare and header.strip():
        return _wire(header.strip())
    return None


def _comparable(key: bytes, value: bytes) -> bytes:
    # Of the same length whatever was sent, so that a comparison tells
    # nothing of the length, keyed with the key of this server
    return hashlib.pbkdf2_hmac('sha256', value, key, DIGEST_ROUNDS)


def _within(key: bytes, value: bytes, longest: int) -> bytes | None:
    """What value is compared by, None for one longer than longest, which is
    wrong without comparing it."""
    return _comparable(key, value) if len(value) <= longest else None


def _secret(state: _State, key: bytes, of: str, secret: str) -> tuple[bytes, int]:
    """What the secret named of is compared by and the most bytes a value
    sent for it may have, worked out once for each secret."""
    kept = state.secrets.get(of)
    if kept is None or kept[0] != secret:
        raw = _bytes(secret)
        kept = state.secrets[of] = (secret, _comparable(key, raw), max(MAX_SENT, len(raw)))
    return kept[1], kept[2]


def _matches(given: bytes | None, secret: bytes) -> bool:
    return given is not None and hmac.compare_digest(given, secret)


def same(given: bytes, secret: str, of: str) -> bool:
    """Whether given is secret, the one named of, compared as the password
    is but not counted."""
    state, key = _state(current_app), secret_key(current_app)
    secret, longest = _secret(state, key, of, secret)
    return _matches(_within(key, given, longest), secret)


def _client(address: str | None) -> str:
    """The client address wrong passwords are counted by, of IPv4 in IPv6
    its IPv4 address."""
    try:
        ip = ipaddress.ip_address(address or '')
    except ValueError:
        return address or ''
    return str(ip.ipv4_mapped or ip) if ip.version == 6 else str(ip)


def _refused(state: _State, address: tuple[str, str]) -> bool:
    count, last = state.wrong.get(address, (0, 0.0))
    return count >= TRIES and _now() - last < LOCKOUT


def attempt(app, address: str | None, given: bytes, secret: str, of: str = 'password') -> bool | None:
    """Whether given is secret, the one named of. None where the client
    address is refused for too many wrong ones of it, also with this one;
    the right one starts anew. Each secret is counted on its own."""
    state, address = _state(app), (of, _client(address))
    # A refused client is refused before anything is derived of what it sent
    with state.counting:
        if _refused(state, address):
            return None
    key = secret_key(app)
    secret, longest = _secret(state, key, of, secret)
    given = _within(key, given, longest)
    # Checked, compared and counted at once: guesses sent in parallel are
    # counted before any of them is answered
    with state.counting:
        count, last = state.wrong.get(address, (0, 0.0))
        now = _now()
        if now - last >= LOCKOUT:
            count = 0
        if count >= TRIES:
            return None
        state.wrong.pop(address, None)
        if _matches(given, secret):
            return True
        state.wrong[address] = (count + 1, now)
        while len(state.wrong) > MAX_COUNTED:
            state.wrong.popitem(last=False)
        return None if count + 1 >= TRIES else False


def refusal(status: int, message: str) -> Response:
    """A refused request, as the API answers: 401 asks for the password,
    not by HTTP Basic, which browsers would ask for in a window of their
    own; 429 tells when to try again."""
    headers = {401: {'WWW-Authenticate': 'Bearer'}, 429: {'Retry-After': str(LOCKOUT)}}.get(status, {})
    return Response(json.dumps({'success': False, 'message': message}), status, headers, mimetype='application/json')


def local_target(target: str | None) -> str | None:
    """target where it is a path on this server, e.g. /labeldesigner/#settings,
    else None: the sign-in leads nowhere else."""
    if not target or not target.startswith('/') or target.startswith('//'):
        return None
    # Browsers read a backslash as a slash and drop tabs and line breaks
    if '\\' in target or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in target):
        return None
    parts = urlsplit(target)
    return None if parts.scheme or parts.netloc else target


def _browsing() -> bool:
    """Whether a browser opens a page, rather than a page or a program asks
    for data."""
    mode = request.headers.get('Sec-Fetch-Mode')
    if mode:
        return mode == 'navigate'
    return request.method in ('GET', 'HEAD') and 'text/html' in request.headers.get('Accept', '')


def _here() -> str:
    """The address of the request as the browser has it, without host."""
    query = request.query_string.decode('latin-1')
    return quote(request.script_root + request.path) + (f'?{query}' if query else '')


def check():
    """Before each request: with LABELBURG_PASSWORD set, those without it are
    sent to the sign-in page, or refused with 401 where they ask for data."""
    word = password(current_app)
    if not word or request.endpoint in OPEN or request.environ.get('labelburg.internal') is INTERNAL:
        return None
    if _signed_in(_worked(current_app, word)):
        return None
    given = sent(request.headers.get('Authorization', ''))
    if given is not None:
        right = attempt(current_app, request.remote_addr, given, word)
        if right:
            return None
        if right is None:
            return refusal(429, TOO_MANY)
    if _browsing():
        return redirect(url_for('password.signin', next=_here() if request.method in ('GET', 'HEAD') else None), 303)
    return refusal(401, REFUSED)


def _cookie(worked: _Worked) -> dict:
    """The cookie of the sign-in: below the path of this instance, over
    https as the browser asked, behind a proxy as PROXY_COUNT trusts it."""
    return {'key': worked.cookie, 'path': request.script_root or '/',
            'secure': request.is_secure, 'httponly': True, 'samesite': 'Lax'}


def _back(target: str) -> Response:
    """Back to target where it names no other host, else to the label designer."""
    target = target.replace('\\', '')
    if target and not urlparse(target).netloc:
        return redirect(target, 303)
    return redirect(url_for('labeldesigner.index'), 303)


@bp.route('/signin', methods=['GET', 'POST'])
def signin():
    word = password(current_app)
    if not word:
        abort(404)
    worked = _worked(current_app, word)
    target = local_target(request.values.get('next'))
    if request.method == 'GET':
        if _signed_in(worked):
            return _back(target or '')
        return render_template('signin.html', target=target or '', told=None)
    right = attempt(current_app, request.remote_addr, request.form.get('password', '').encode('utf-8'), word)
    if right:
        response = _back(target or '')
        response.set_cookie(value=worked.signer.dumps(worked.signin), max_age=MAX_AGE, **_cookie(worked))
        return response
    if right is None:
        return render_template('signin.html', target=target or '', told=TOO_MANY), 429, {'Retry-After': str(LOCKOUT)}
    return render_template('signin.html', target=target or '', told='Wrong password'), 401, {'WWW-Authenticate': 'Bearer'}


@bp.route('/signout', methods=['POST'])
def signout():
    word = password(current_app)
    if not word:
        abort(404)
    # Another website must not sign a visitor out
    if from_another_site():
        return refusal(403, 'Cross-origin request rejected')
    response = redirect(url_for('.signin'), 303)
    response.delete_cookie(**_cookie(_worked(current_app, word)))
    return response


def install(app):
    app.register_blueprint(bp)
    app.before_request(check)
