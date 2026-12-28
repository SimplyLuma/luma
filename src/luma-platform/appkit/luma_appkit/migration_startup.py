# SPDX-License-Identifier: Apache-2.0
"""Start an app in its sandbox, after the host prepared its native data once.

The application never sees or chooses a host filesystem path. Other Linux
hosts can run a fresh sandbox without a Luma migration owner. Luma baselines
require the owner; installing an app cannot silently reset native data.

The host answers once per installed version of the app, unless it says that it
has something to do at each start (Settled). The answer is noted in
the app's own profile, bound to the app, its commit and this computer; later
starts read the note and ask nobody. The note gives nothing: all it can do is
keep the app from having its own older data imported, so an app that writes it
itself only harms itself. What the host hands out is still decided by the
host, which looks at the signature and never at the note. A new version, a
removed or restored profile and another computer ask again.

The app then runs in this interpreter. Starting a second one would load
Python, GObject introspection and the kit twice.
"""
from . import read_ahead

if __name__ == '__main__':
    read_ahead.start()  # before the toolkit's bindings, the first thing that reads much

import os
from pathlib import Path
import re
import sys
from gi.repository import Gio, GLib

BUS = 'org.projectluma.AppData1'
PATH = '/org/projectluma/AppData1'
REVIEW_ERROR = BUS + '.ReviewRequired'


NOTE = 'luma/native-data-ready'
INFO = Path('/.flatpak-info')
MACHINE = Path('/etc/machine-id')


class ReviewNeeded(RuntimeError):
    """Both copies hold data; Depot's review screen lets the person choose."""
    def __init__(self, message, app_id):
        super().__init__(message)
        self.app_id = app_id

    @property
    def link(self):
        return 'luma-depot://app-data/' + self.app_id

def _identity(path=None):
    """(section, key) -> value of the sandbox's own description, which Flatpak
    writes and the app cannot change."""
    values, section = {}, ''
    for line in (path or INFO).read_text().splitlines():
        if line.startswith('[') and line.endswith(']'):
            section = line[1:-1]
        elif '=' in line:
            key, value = line.split('=', 1)
            values.setdefault((section, key.strip()), value.strip())
    return values


def _note(identity):
    """Where the host's answer is kept and what it must say, or None."""
    state = os.environ.get('XDG_STATE_HOME', '')
    commit = identity.get(('Instance', 'app-commit'), '')
    try:
        machine = MACHINE.read_text().strip()
    except OSError:
        return None
    if not state.startswith('/') or not commit or not machine:
        return None
    from hashlib import sha256
    text = '\0'.join((identity.get(('Application', 'name'), ''), commit, machine))
    return Path(state) / NOTE, sha256(text.encode()).hexdigest() + '\n'


def _noted(note):
    try:
        return note is not None and note[0].read_text() == note[1]
    except (OSError, ValueError):
        return False


def _keep(note):
    """No flush: without the note the next start asks the host again."""
    if note is None:
        return
    path, text = note
    temporary = path.with_name(path.name + f'.{os.getpid()}')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(text)
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass


def _settled(connection):
    """Whether the host has nothing to do at the next start of this version.
    A host that cannot say so (an earlier Luma) is asked at every start."""
    try:
        return connection.call_sync(BUS, PATH, BUS, 'Settled', None,
            GLib.VariantType.new('(b)'), Gio.DBusCallFlags.NONE, 2000, None).unpack()[0] is True
    except GLib.Error:
        return False


def prepare():
    identity = _identity() if INFO.exists() else {}
    app_id = identity.get(('Application', 'name'), '')
    if not app_id:
        raise RuntimeError('Native-data preparation requires a real application sandbox.')
    note = _note(identity)
    if _noted(note):
        return
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    try:
        result = connection.call_sync(BUS, PATH, BUS, 'Prepare', None,
            GLib.VariantType.new('(s)'), Gio.DBusCallFlags.NONE, 120000, None).unpack()[0]
        if result != 'ready': raise RuntimeError('The host did not confirm application data preparation.')
        if note is not None and _settled(connection): _keep(note)
    except GLib.Error as error:
        if Gio.DBusError.is_remote_error(error) and Gio.DBusError.get_remote_error(error) == REVIEW_ERROR:
            raise ReviewNeeded('You have data in this app and in its older version. '
                               'Both are kept until you choose in Depot.', app_id) from error
        missing = Gio.DBusError.is_remote_error(error) and Gio.DBusError.get_remote_error(error) in {
            'org.freedesktop.DBus.Error.ServiceUnknown', 'org.freedesktop.DBus.Error.NameHasNoOwner'}
        host = Path('/run/host/os-release')
        on_luma = host.exists() and any(line in {'ID=luma', 'ID="luma"'} for line in host.read_text().splitlines())
        if missing and not on_luma and os.environ.get('LUMA_NATIVE_DATA_MIGRATION') != 'required':
            return
        try:
            connection.call_sync(BUS, PATH, BUS, 'Cancel', None,
                GLib.VariantType.new('()'), Gio.DBusCallFlags.NONE, 5000, None)
        except GLib.Error:
            pass
        raise RuntimeError('Your existing data is preserved. Close the native app and try again, or review migration in Depot.') from error

def repair_application_id(info_path=INFO):
    """Use the sandbox's own identity; a repair view needs no extra bus name."""
    import configparser
    if not info_path.exists():
        return 'org.projectluma.DataMigrationReview'
    info = configparser.ConfigParser(interpolation=None, strict=True)
    info.read_string(info_path.read_text())
    app_id = info.get('Application', 'name', fallback='')
    if not Gio.Application.id_is_valid(app_id):
        raise RuntimeError('The sandbox application identity is invalid.')
    return app_id


def repair_application():
    import gi
    gi.require_version('Adw', '1')
    from gi.repository import Adw
    return Adw.Application(application_id=repair_application_id(),
        flags=Gio.ApplicationFlags.NON_UNIQUE)


def open_review(application, link):
    """Hand the review to Depot through the URI portal, then leave."""
    from gi.repository import Gtk
    window = application.get_active_window()
    Gtk.UriLauncher.new(link).launch(window, None, lambda *_: application.quit(), None)


def review_window(application, message, link=None):
    """Build the real repair screen without replacing the shared frame."""
    from luma_appkit import AppWindow, CommandRegistry, EmptyState, install_appkit
    install_appkit()
    window = AppWindow(application=application,
        app_id=application.get_application_id(),
        title='Keep your application data', icon_name='dialog-warning-symbolic',
        commands=CommandRegistry(()), minimum_width=360, default_width=560,
        default_height=380)
    primary = (('Review in Depot', lambda *_: open_review(application, link)) if link else
               ('Close', lambda *_: application.quit()))
    state = EmptyState('Your data is safe', message, 'dialog-warning-symbolic', primary=primary)
    window.set_body(state)
    return window, state


def show_failure(message, link=None):
    import gi
    gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
    application = repair_application()
    def activate(app):
        window, _state = review_window(app, message, link)
        window.present()
    application.connect('activate', activate)
    application.run([])

PYTHON_SCRIPT = re.compile(rb'#!/usr/bin/python3 -sP\n')
PYTHON_MODULE = re.compile(rb'#!/bin/sh\nexec python3 -m ([A-Za-z_][A-Za-z0-9_.]*) "\$@"\n')


def run(command):
    """Become the app: in this interpreter when its command is Python with the
    same options, otherwise as a new program."""
    import shutil
    program = shutil.which(command[0])
    if program is None:
        os.execvp(command[0], command)  # raises what the person would see
    with open(program, 'rb') as stream:
        head = stream.read(256)
    module = PYTHON_MODULE.fullmatch(head)
    if not module and not PYTHON_SCRIPT.match(head):
        os.execv(program, command)
    # Its name in the process list, as a new program would have it.
    name = 'python3' if module else os.path.basename(program)
    try:
        with open('/proc/self/comm', 'wb', buffering=0) as stream:
            stream.write(name.encode()[:15])
    except OSError:
        pass
    # This module has been __main__ until here.
    sys.modules['luma_appkit.migration_startup'] = sys.modules['__main__']
    if module:
        import runpy
        sys.argv = [program, *command[1:]]
        runpy.run_module(module[1].decode(), run_name='__main__', alter_sys=True)
        return
    # -sP: neither the current folder (first, from -m) nor the person's own
    # Python packages are searched.
    import site
    sys.path[:] = [entry for entry in sys.path[1:] if entry != site.getusersitepackages()]
    sys.argv = [program, *command[1:]]
    from types import ModuleType
    main = ModuleType('__main__')
    main.__file__ = program
    sys.modules['__main__'] = main
    with open(program, 'rb') as stream:
        code = compile(stream.read(), program, 'exec')
    exec(code, main.__dict__)


if __name__ == '__main__':
    try:
        prepare()
    except RuntimeError as error:
        if os.environ.get('LUMA_APP_PREPARE') == '1':
            # Preparing ahead of a launch (a TV keeps its apps loaded): there is
            # no one to show the repair screen to. Leave quietly; the next
            # prepare tries again, and opening the app shows the screen.
            print(f'Not prepared: {error}', file=sys.stderr)
            raise SystemExit(75)
        show_failure(str(error), getattr(error, 'link', None))
        raise SystemExit(1)
    command = sys.argv[1:]
    if not command: raise SystemExit('A sandbox application command is required.')
    run(command)
