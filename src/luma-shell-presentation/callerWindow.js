// SPDX-License-Identifier: Apache-2.0
// Which application a D-Bus caller is, and whether the focused window is its
// own. The Shell's app-facing TV services (Remote: ShowQuickPanel,
// ClaimGamepads; Keyboard: SetActionLabel) act for the focused application
// only, so they answer it and nobody else.
//
// A Flatpak reaches the bus through xdg-dbus-proxy: the bus reports the
// proxy's process, which is not the window's. Both carry the application's
// ID: the proxy runs in the application's sandbox with its /.flatpak-info,
// and Mutter names the window by the same file (get_sandboxed_app_id). Luma's
// own application sandboxes are named by the installer's AppPermissions1
// Identify (luma_installer.app_identity, the rules of Mutter 0046). A host
// program is matched by its process, or by the app scope the Shell started it
// in. Anything in another filesystem namespace without a name is refused.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';

Gio._promisify(Gio.DBusConnection.prototype, 'call');

function read(path) {
    try {
        return new TextDecoder().decode(GLib.file_get_contents(path)[1]);
    } catch {
        return null;
    }
}

function link(path) {
    try {
        return GLib.file_read_link(path);
    } catch {
        return null;
    }
}

export function normalize(id) {
    return (id ?? '').replace(/\.desktop$/, '').toLowerCase();
}

// The application a host process's app scope names (app-gnome-ID-PID.scope).
export function scopeApp(cgroup) {
    const match = (cgroup ?? '').match(/app-(?:gnome|flatpak|luma)-(.+?)-[0-9]+\.scope/);
    return match
        ? match[1].replace(/\\x([0-9a-f]{2})/gi, (_m, hex) => String.fromCharCode(parseInt(hex, 16)))
        : '';
}

function flatpakApp(path) {
    const info = new GLib.KeyFile();
    try {
        info.load_from_file(path, GLib.KeyFileFlags.NONE);
        return info.get_string('Application', 'name');
    } catch {
        return '';
    }
}

async function identify(bus, pid) {
    try {
        const reply = await bus.call('org.projectluma.AppPermissions1', '/org/projectluma/AppPermissions',
            'org.projectluma.AppPermissions1', 'Identify', new GLib.Variant('(u)', [pid]),
            new GLib.VariantType('(ss)'), Gio.DBusCallFlags.NONE, 3000, null);
        const [app, kind] = reply.deepUnpack();
        return kind === 'host' ? '' : app;
    } catch {
        return '';
    }
}

// {pid, sandboxed, appId} for the connection that sent a call.
export async function callerIdentity(sender, bus = Gio.DBus.session) {
    const [pid] = (await bus.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
        'GetConnectionUnixProcessID', new GLib.Variant('(s)', [sender]), new GLib.VariantType('(u)'),
        Gio.DBusCallFlags.NONE, -1, null)).deepUnpack();
    const own = link('/proc/self/ns/mnt');
    const theirs = link(`/proc/${pid}/ns/mnt`);
    const flatpak = flatpakApp(`/proc/${pid}/root/.flatpak-info`);
    // Unreadable counts as sandboxed.
    const sandboxed = Boolean(flatpak) || !own || !theirs || own !== theirs;
    let appId = flatpak;
    if (!appId && sandboxed)
        appId = await identify(bus, pid);
    if (!appId && !sandboxed)
        appId = scopeApp(read(`/proc/${pid}/cgroup`));
    return {pid, sandboxed, appId};
}

// The rule, without the Shell: does a caller own a window with this process
// and these application IDs?
export function ownsIds(caller, windowPid, windowIds) {
    if (!caller)
        return false;
    if (!caller.sandboxed && caller.pid > 0 && caller.pid === windowPid)
        return true;
    const id = normalize(caller.appId);
    return id !== '' && windowIds.map(normalize).includes(id);
}

export function windowIds(window) {
    const app = Shell.WindowTracker.get_default().get_window_app(window);
    return [window.get_sandboxed_app_id?.(), app?.get_id?.()].filter(Boolean);
}

export function ownsWindow(caller, window) {
    return Boolean(window) && ownsIds(caller, window.get_pid(), windowIds(window));
}
