# SPDX-License-Identifier: Apache-2.0
"""What a person sees when an application of this system is not there (yet).

``luma-app-launch`` comes here when the signed application a command belongs to
is not installed. In the first minutes of a new computer it is on its way: then
a window says so and opens it when it is ready. Otherwise the repair window
says what is wrong, with the one action that fixes it.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

from .native_app_roles import APPS, RoleProblem, _resolve_installed, app_name, describe, show_repair

EXPORTS = Path('/var/lib/flatpak/exports/bin')
FLATPAK = '/usr/bin/flatpak'
BROWSER = 'com.rhyme.viola'


def installed(app_id):
    return os.access(EXPORTS / app_id, os.X_OK)


def being_set_up():
    """The first set of applications is being installed: (ready, total), or None."""
    from .app_baseline_progress import INSTALLING, read
    status = read()
    if status is None or status['state'] != INSTALLING:
        return None
    return int(status.get('apps_ready') or 0), int(status.get('apps_total') or 0)


def setup_text(name, progress):
    """(title, sentence) while the application is on its way."""
    ready, total = progress
    count = f' {ready} of {total} apps are ready.' if total else ''
    return f'{name} is being set up', f'It opens here as soon as it is ready.{count}'


def command(app_id, arguments):
    """The signed application with a person's files, as luma-app-launch starts it."""
    words = [FLATPAK, 'run', '--system', '--file-forwarding', app_id]
    for argument in arguments:
        if argument.startswith('file://'):
            words += ['@@u', argument, '@@']
        elif not argument.startswith('-') and os.path.exists(argument):
            words += ['@@', argument, '@@']
        else:
            words.append(argument)
    return words


def problem(app_id):
    """None when the application can be started after all, else what is wrong with it."""
    try:
        _resolve_installed(app_id)
    except RoleProblem as error:
        return error.code
    except Exception as error:  # noqa: BLE001 - whatever it is, the person is told
        print(f'{app_id}: {describe(error)[1]}', file=sys.stderr)
        return 'unknown'
    return None


def show_setup(app_id, application, exists=installed, progress=being_set_up):
    """Follow the set-up in one window; ``outcome`` is 'ready', 'stopped' or 'closed'."""
    from gi.repository import GLib
    from luma_appkit import AppWindow, CommandRegistry, EmptyState, install_appkit
    install_appkit()
    name = app_name(app_id)
    window = AppWindow(application=application, app_id=application.get_application_id(),
        title=setup_text(name, (0, 0))[0], icon_name='dialog-information-symbolic',
        commands=CommandRegistry(()), minimum_width=360, default_width=560, default_height=380)
    result = {'outcome': 'closed', 'shown': None}
    def show(now):
        if now == result['shown']: return
        result['shown'] = now
        title, sentence = setup_text(name, now)
        window.set_body(EmptyState(title, sentence, 'dialog-information-symbolic',
                                   primary=('Close', lambda *_: application.quit())))
    def follow():
        now = progress()
        if exists(app_id): result['outcome'] = 'ready'
        elif now is None: result['outcome'] = 'stopped'
        else:
            show(now)
            return GLib.SOURCE_CONTINUE
        application.quit()
        return GLib.SOURCE_REMOVE
    show(progress() or (0, 0))
    timer = GLib.timeout_add_seconds(1, follow)
    window.connect('destroy', lambda *_: timer and result['outcome'] == 'closed' and GLib.source_remove(timer))
    window.present()
    return result


def run_setup(app_id):
    """The set-up window in an application of its own, until something happens."""
    import gi
    gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
    from luma_appkit.migration_startup import repair_application
    application, result = repair_application(), {}
    application.connect('activate', lambda app: result.update(window=show_setup(app_id, app)))
    application.run([])
    return result.get('window', {'outcome': 'closed'})['outcome']


def other_browser(app_id, arguments):
    """Open a link in another browser of this person's when Viola is removed."""
    links = [word for word in arguments if word.split(':', 1)[0].lower() in ('http', 'https', 'file')]
    if app_id != BROWSER or not links or len(links) != len(arguments):
        return False
    from gi.repository import Gio, GLib
    for app in Gio.AppInfo.get_all_for_type('x-scheme-handler/https'):
        if app.should_show() and Path(app.get_executable() or '').name != 'viola-browser':
            try:
                return app.launch_uris(links, None)
            except GLib.Error as error:
                print(f'{app.get_id()}: {error.message}', file=sys.stderr)
    return False


def open_app(app_id, arguments):
    """A person started it: open it, or say why not. Never silent."""
    if not installed(app_id) and being_set_up() is not None and run_setup(app_id) == 'closed':
        return 0
    if not installed(app_id) and other_browser(app_id, arguments):
        return 0
    code = None if installed(app_id) else problem(app_id)
    if code is None:
        words = command(app_id, arguments)
        os.execv(words[0], words)
    show_repair(app_id, code)
    return 1


def serve(app_id, arguments, timeout=10000):
    """Something asked for its D-Bus name. Only a request to open it gets a window:
    a search or a background call must not bring one up."""
    import gi
    gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
    from gi.repository import Adw, Gio
    asked = []
    application = Adw.Application(application_id=app_id,
        flags=Gio.ApplicationFlags.IS_SERVICE | Gio.ApplicationFlags.HANDLES_OPEN)
    application.set_inactivity_timeout(timeout)
    def wanted(files=()):
        asked[:] = [[file.get_uri() for file in files]]
        application.quit()
    application.connect('activate', lambda _app: wanted())
    application.connect('open', lambda _app, files, *_: wanted(files))
    application.run([app_id, '--gapplication-service'])
    # The name is free again: the application itself can take it.
    return open_app(app_id, asked[0]) if asked else 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 2 or args[0] not in ('--open', '--service') or args[1] not in APPS:
        print('Unsupported application.', file=sys.stderr)
        return 2
    app_id, arguments = args[1], args[2:]
    if args[0] == '--service':
        return serve(app_id, arguments)
    return open_app(app_id, arguments)


if __name__ == '__main__':
    raise SystemExit(main())
