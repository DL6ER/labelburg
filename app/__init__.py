#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
This is a web service to print labels on Brother QL label printers.
"""

import os
import re
import sys
import logging
import argparse
import threading

from flask import Flask, current_app, has_request_context, request
from werkzeug.middleware.proxy_fix import ProxyFix

from . import fonts
from .build_info import get_build_info
from .hosts import host_list
from config import Config


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise ValueError(value)
    return number


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise ValueError(value)
    return number


def _port(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise ValueError(value)
    return number


# The name of a printer in PRINTERS: letters and digits, also spaces, dots,
# hyphens and underscores between them
PRINTER_NAME = re.compile(r'[^\W_](?:[\w .-]{0,38}[^\W_])?')


def _printer_list(value: str) -> list[tuple[str, ...]]:
    """Parse "[NAME:]MODEL=DEVICE,..." into (model, device) pairs, or
    (model, device, name) for a printer with a name."""
    printers, names = [], set()
    for entry in value.split(','):
        if not entry.strip():
            continue
        left, sep, device = (part.strip() for part in entry.partition('='))
        name, colon, model = (part.strip() for part in left.rpartition(':'))
        if not sep or not device:
            raise ValueError(entry)
        model = _model(model)
        if _device_refused(device, model):
            raise ValueError(entry)
        if not colon:
            printers.append((model, device))
            continue
        # Requests choose a printer by its name or its device, "simulation"
        # is the simulator
        key = name.casefold()
        if not PRINTER_NAME.fullmatch(name) or key in names or key == 'simulation':
            raise ValueError(entry)
        names.add(key)
        printers.append((model, device, name))
    return printers


def _device_refused(device: str, model: str) -> str:
    from .labeldesigner.drivers import for_model
    return for_model(model).device_refused(device, model)


def _canonical(model: str) -> str:
    from .labeldesigner.drivers import canonical
    return canonical(model)


def _model(value: str) -> str:
    from .labeldesigner.drivers import MODELS
    model = _canonical(value)
    if model not in MODELS:
        raise ValueError(value)
    return model


def _bool(value: str) -> bool:
    word = value.strip().lower()
    if word in ('1', 'true', 'yes', 'on'):
        return True
    if word in ('0', 'false', 'no', 'off'):
        return False
    raise ValueError(value)


def _add_printers(value: str) -> str:
    mode = value.strip().lower()
    if mode not in ('local', 'any', 'off'):
        raise ValueError(value)
    return mode


def _log_level(value: str) -> str:
    level = value.strip().upper()
    if level not in logging.getLevelNamesMapping():
        raise ValueError(level)
    return level


# Settings that can be overridden by environment variables of the same name,
# with the function converting the value. They take precedence over the
# config files, command-line arguments (see parse_args) take precedence over
# them.
ENV_OVERRIDES = {
    'SERVER_PORT': _port,
    'PRINTER_MODEL': _model,
    'PRINTER_PRINTER': str,
    'PRINTERS': _printer_list,
    'ADD_PRINTERS': _add_printers,
    'LABEL_DEFAULT_SIZE': str,
    'LABEL_DEFAULT_ORIENTATION': str,
    'LOG_LEVEL': _log_level,
    'HOSTS': host_list,
    'TRUSTED_HOSTS': host_list,
    'LABEL_TEMPLATE_ENV_VARS': str,
    'PRINT_MAX_COUNT': _positive_int,
    'MCP_ENABLED': _bool,
    'MCP_MAX_COUNT': _positive_int,
    'MCP_HOSTS': host_list,
    'MCP_TOKEN': str,
    'MAX_CONTENT_LENGTH': _positive_int,
    'WEBHOOK_PASSWORD': str,
    'LABELBURG_PASSWORD': str,
    'PROXY_COUNT': _non_negative_int,
    'FONT_FOLDER': str,
    'SYSTEM_FONTS': _bool,
    'PAPERLESS_URL': str,
    'PAPERLESS_TOKEN': str,
}


def create_app(config_class=Config) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_class)
    app.config.from_pyfile('application.py', silent=True)
    for key, convert in ENV_OVERRIDES.items():
        # Empty variables (e.g. PRINTER_PRINTER= in a compose file) keep the default
        value = os.environ.get(key)
        if value:
            try:
                app.config[key] = convert(value)
            except ValueError:
                raise ValueError(f'Invalid value for the environment variable {key}: {value!r}') from None

    app.logger.setLevel(app.config.get('LOG_LEVEL', 'INFO'))

    # Also as set in instance/application.py, an unknown value adds nothing
    mode = app.config.get('ADD_PRINTERS')
    if isinstance(mode, str) and mode.strip().lower() in ('local', 'any', 'off'):
        app.config['ADD_PRINTERS'] = mode.strip().lower()
    else:
        app.logger.warning('ADD_PRINTERS is local, any or off, not %r: adding printers is off', mode)
        app.config['ADD_PRINTERS'] = 'off'

    # Looked at before they are read: one added meanwhile is read again
    app.extensions['own_fonts'] = _own_fonts(app)
    folders = app.config.get('FONT_FOLDER') or []
    own = own_fonts_folder(app)
    app.extensions['server_fonts'] = fonts.scan(fonts.search_paths(folders, app.config.get('SYSTEM_FONTS', True)),
                                                [own, os.path.join(os.path.dirname(own), fonts.OWN_REMOVED)])
    app.extensions['fonts'] = init_fonts(app)
    if not app.extensions['fonts'].fonts_available():
        app.logger.error("No fonts found on your system. Please install some.")
        sys.exit(2)

    build = app.extensions['build'] = get_build_info()

    @app.context_processor
    def inject_build_info():
        return {'build': build}

    from app.main import bp as main_bp
    app.register_blueprint(main_bp)

    from app.labeldesigner import bp as labeldesigner_bp
    app.register_blueprint(labeldesigner_bp, url_prefix='/labeldesigner')

    from app.errors import bp as errors_bp
    app.register_blueprint(errors_bp)

    # With LABELBURG_PASSWORD set, the sign-in page and the check of each
    # request
    from app import password
    password.install(app)

    # The MCP endpoint /mcp, with the mcp package installed. Behind the
    # proxy fix, which gives it the host names the clients asked for.
    from app.labeldesigner import mcp_tools
    mcp_tools.install(app)

    # Only the host names of the home network and HOSTS, for every request
    # including /mcp; behind the proxy fix as well
    from app import hosts
    hosts.install(app)

    # Behind reverse proxies, take the client address, scheme, host and path
    # prefix (e.g. /labels for https://example.com/labels/) from the
    # X-Forwarded-* headers they set. Only then, others could fake them.
    proxies = app.config['PROXY_COUNT']
    if proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies,
                                x_host=proxies, x_prefix=proxies)

    return app


def init_fonts(app: Flask):
    """The fonts of the server as scanned at the start and those added in the Settings."""
    return fonts.Fonts(app.logger,
                       app.config.get('LABEL_DEFAULT_FONT_FAMILY'),
                       app.config.get('LABEL_DEFAULT_FONT_STYLE'),
                       own_path=own_fonts_folder(app),
                       scanned=app.extensions['server_fonts'])


def own_fonts_folder(app: Flask) -> str:
    """The folder of the fonts added in the Settings, see labeldesigner/own_fonts.py."""
    return os.path.join(labels_folder(app), fonts.OWN_FOLDER)


def _own_fonts(app: Flask) -> tuple:
    """The files of the fonts added in the Settings, named by their content,
    which change as fonts are added or removed, also by other processes."""
    try:
        return tuple(sorted(os.listdir(own_fonts_folder(app))))
    except OSError:
        return ()


# One thread of a process reads the fonts again at a time
_READING_FONTS = threading.Lock()


def get_fonts(fresh: bool = False) -> fonts.Fonts:
    """The fonts, read again where fonts were added or removed in the Settings,
    looked at once a request unless fresh."""
    app = current_app._get_current_object()
    if has_request_context():
        if not fresh and request.environ.get('labelburg.fonts_looked_at'):
            return app.extensions['fonts']
        request.environ['labelburg.fonts_looked_at'] = True
    if _own_fonts(app) != app.extensions['own_fonts']:
        with _READING_FONTS:
            now = _own_fonts(app)
            if now != app.extensions['own_fonts']:
                read = init_fonts(app)
                if read.fonts_available():
                    app.extensions['fonts'] = read
                app.extensions['own_fonts'] = now
    return app.extensions['fonts']


def labels_folder(app: Flask) -> str:
    """The folder of the labels, which also keeps what the server keeps of
    its own, e.g. the printer settings."""
    return app.config.get('LABEL_REPOSITORY_DIR') or os.path.join(app.root_path, 'labels')


def parse_args(app, argv=None):
    """Apply command-line arguments to the app config. Only called by run.py,
    WSGI servers like gunicorn pass their own arguments."""
    from .labeldesigner.drivers import MODELS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--default-label-size', default=app.config['LABEL_DEFAULT_SIZE'],
                        help='Label size inserted in your printer. Defaults to 62.')
    parser.add_argument('--default-orientation', default=app.config['LABEL_DEFAULT_ORIENTATION'], choices=('standard', 'rotated'),
                        help='Label orientation, defaults to "standard". To turn your text by 90°, state "rotated".')
    parser.add_argument('--model', default=app.config['PRINTER_MODEL'], choices=MODELS, type=_canonical,
                        help='The model of your printer (default: QL-500)')
    parser.add_argument('printer', nargs='?', default=app.config['PRINTER_PRINTER'],
                        help='String descriptor for the printer to use (like tcp://192.168.0.23:9100 or file:///dev/usb/lp0), may be left out to use auto-detection.')
    args = parser.parse_args(argv)

    if args.printer:
        app.config['PRINTER_PRINTER'] = args.printer
    if args.model:
        app.config['PRINTER_MODEL'] = args.model
    if args.default_label_size:
        app.config['LABEL_DEFAULT_SIZE'] = args.default_label_size
    if args.default_orientation:
        app.config['LABEL_DEFAULT_ORIENTATION'] = args.default_orientation
