// SPDX-License-Identifier: GPL-2.0-or-later
// What can be done with files in a folder on the Dock. Filer does it: its
// operations, its questions, its undo. Nothing here changes a file itself, and
// what Filer can't be asked for isn't offered.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import LumaFiles from 'gi://LumaFiles?version=1';
import Meta from 'gi://Meta';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const FILER = 'org.gnome.Nautilus';
const OPERATIONS = ['/org/gnome/Nautilus/FileOperations2', 'org.gnome.Nautilus.FileOperations2'];
const PREVIEWER = 'org.gnome.NautilusPreviewer';
const PREVIEWER_PATH = '/org/gnome/NautilusPreviewer';
const MANAGER = 'org.freedesktop.FileManager1';
const PORTAL = 'org.freedesktop.portal.Desktop';

const launchContext = () => global.create_app_launch_context(0, -1);

function call(name, path, iface, method, parameters) {
    return new Promise((resolve, reject) => {
        // Filer answers an operation when it has begun, after its questions.
        Gio.DBus.session.call(name, path, iface, method, parameters, null,
            Gio.DBusCallFlags.NONE, GLib.MAXINT32, null, (bus, result) => {
                try {
                    resolve(bus.call_finish(result));
                } catch (error) {
                    Gio.DBusError.strip_remote_error(error);
                    reject(error);
                }
            });
    });
}

const platformData = () => ({timestamp: GLib.Variant.new_uint32(global.get_current_time())});
function operation(method, types, ...values) {
    return call(FILER, ...OPERATIONS, method, new GLib.Variant(`(${types}a{sv})`, [...values, platformData()]))
        .catch(error => Main.notifyError(_('Filer could not do this'), error.message));
}

export const rename = (uri, name) => operation('RenameURI', 'ss', uri, name);
export const trash = uris => operation('TrashURIs', 'as', uris);
export const move = (uris, directory) => operation('MoveURIs', 'ass', uris, directory);
export const copy = (uris, directory) => operation('CopyURIs', 'ass', uris, directory);
export const undo = () => operation('Undo', '');
export const redo = () => operation('Redo', '');

// Filer takes a moment to start. It does so while a menu is read or a name typed.
export const wake = () => Gio.DBus.session.call('org.freedesktop.DBus', '/org/freedesktop/DBus',
    'org.freedesktop.DBus', 'StartServiceByName', new GLib.Variant('(su)', [FILER, 0]),
    null, Gio.DBusCallFlags.NONE, -1, null, null);

// ── What this computer can do ───────────────────────────────────────────────

let services = null;
Gio.DBus.session.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
    'ListActivatableNames', null, null, Gio.DBusCallFlags.NONE, -1, null, (bus, result) => {
        try {
            services = new Set(bus.call_finish(result).deepUnpack()[0]);
        } catch (error) {
            console.debug(`Luma files: ${error.message}`);
        }
    });
const has = name => services?.has(name) ?? false;

export function available(items) {
    const can = ['open', 'cut', 'copy'];
    if (has(FILER))
        can.push('rename', 'trash');
    if (has(FILER) && has(PORTAL))
        can.push('move-to', 'copy-to');
    if (has(MANAGER) || has(FILER))
        can.push('show', 'properties');
    if (has(PREVIEWER))
        can.push('quick-look');
    if (applicationsFor(items).length)
        can.push('open-with');
    return can;
}

// ── Opening ─────────────────────────────────────────────────────────────────

// Handing a file to an application opens it for a sandboxed one, and that waits
// for its file system. A network folder that is gone must answer first, so that
// nothing here waits for it.
const answers = uri => new Promise(resolve => {
    Gio.File.new_for_uri(uri).query_info_async('standard::type', Gio.FileQueryInfoFlags.NONE,
        GLib.PRIORITY_DEFAULT, null, () => resolve());
});

export async function open(uris) {
    const contexts = uris.map(() => launchContext());
    await Promise.all(uris.map(answers));
    uris.forEach((uri, i) =>
        Gio.AppInfo.launch_default_for_uri_async(uri, contexts[i], null, (_source, result) => {
            try {
                Gio.AppInfo.launch_default_for_uri_finish(result);
            } catch (error) {
                Main.notifyError(_('Could not open the file'), error.message);
            }
        }));
}

// The applications that open every one of these.
export function applicationsFor(items) {
    if (!items.length || items.some(item => item.is_folder()))
        return [];
    const [first, ...others] = new Set(items.map(item => item.get_content_type()));
    if (!first)
        return [];
    const also = others.map(type => new Set(Gio.AppInfo.get_all_for_type(type).map(app => app.get_id())));
    return Gio.AppInfo.get_all_for_type(first)
        .filter(app => app.should_show() && also.every(ids => ids.has(app.get_id()))).slice(0, 8);
}

export async function openWith(app, uris) {
    const context = launchContext();
    await Promise.all(uris.map(answers));
    app.launch_uris_async(uris, context, null, (_source, result) => {
        try {
            app.launch_uris_finish(result);
        } catch (error) {
            Main.notifyError(_('Could not open the file'), error.message);
        }
    });
}

function manager(method, uris) {
    call(MANAGER, '/org/freedesktop/FileManager1', MANAGER, method, new GLib.Variant('(ass)', [uris, '']))
        .catch(error => Main.notifyError(_('Could not show the item in Filer'), error.message));
}
export const show = uris => manager('ShowItems', uris);
export const showFolder = uri => manager('ShowFolders', [uri]);
export const properties = uris => manager('ShowItemProperties', uris);

// ── Quick Look ──────────────────────────────────────────────────────────────

export class QuickLook {
    // step(direction): an arrow key in the preview; answers with the next uri.
    // shown(window): its window is there. gone(): it was closed.
    constructor({step, shown, gone}) {
        this._windowId = global.display.connect('window-created', (_display, window) => {
            // Whose it is, a window says after it was made.
            const id = this._shown && window.connect('shown', () => {
                window.disconnect(id);
                if ([window.get_wm_class(), window.get_gtk_application_id()].includes(PREVIEWER))
                    this._follow(window, shown, gone);
            });
        });
        this._id = Gio.DBus.session.signal_subscribe(PREVIEWER, `${PREVIEWER}2`, 'SelectionEvent',
            PREVIEWER_PATH, null, Gio.DBusSignalFlags.NONE, (_bus, _sender, _path, _iface, _signal, parameters) => {
                const uri = this._shown && step(parameters.deepUnpack()[0]);
                if (uri)
                    this.show(uri, false);
            });
    }

    // For another file it may close its window and show a new one.
    _follow(window, shown, gone) {
        this._window = window;
        shown(window);
        window.activate(global.get_current_time());
        window.connectObject('unmanaged', () => {
            if (this._window !== window)
                return;
            this._window = null;
            this._goneId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 200, () => {
                this._goneId = 0;
                if (!this._window) {
                    this._shown = false;
                    gone();
                }
                return GLib.SOURCE_REMOVE;
            });
        }, this);
    }

    show(uri, toggle = true) {
        this._shown = true;
        // The token lets its window come to the front.
        const token = launchContext().get_startup_notify_id(null, []) ?? '';
        return call(PREVIEWER, PREVIEWER_PATH, `${PREVIEWER}2`, 'ShowFile',
            new GLib.Variant('(ssbs)', [uri, '', toggle, token]))
            .catch(error => Main.notifyError(_('Could not show the file'), error.message));
    }

    destroy() {
        Gio.DBus.session.signal_unsubscribe(this._id);
        global.display.disconnect(this._windowId);
        this._window?.disconnectObject(this);
        if (this._goneId)
            GLib.source_remove(this._goneId);
        this._goneId = 0;
    }
}

// ── The clipboard ───────────────────────────────────────────────────────────

const CUT_TYPE = 'x-special/gnome-copied-files';

// The Shell's clipboard carries one form of a thing. Copied files go as a list
// every application reads; cut ones as Filer's own, which says they are cut.
export function toClipboard(uris, cut) {
    const [type, text] = cut
        ? [CUT_TYPE, ['cut', ...uris].join('\n')]
        : ['text/uri-list', uris.map(uri => `${uri}\r\n`).join('')];
    global.display.get_selection().set_owner(Meta.SelectionType.SELECTION_CLIPBOARD,
        Meta.SelectionSourceMemory.new(type, new GLib.Bytes(new TextEncoder().encode(text))));
}

// What was copied or cut, here or in Filer, comes into this folder.
export function paste(directory) {
    const selection = global.display.get_selection(), clipboard = Meta.SelectionType.SELECTION_CLIPBOARD;
    const types = selection.get_mimetypes(clipboard);
    const type = [CUT_TYPE, 'text/uri-list'].find(known => types.includes(known));
    if (!type)
        return;
    const stream = Gio.MemoryOutputStream.new_resizable();
    selection.transfer_async(clipboard, type, -1, stream, null, (_source, result) => {
        try {
            selection.transfer_finish(result);
            stream.close(null);
            const lines = new TextDecoder().decode(stream.steal_as_bytes().toArray()).split(/[\r\n\0]+/);
            const cut = lines[0] === 'cut';
            const uris = lines.filter(line => /^[a-z][a-z0-9+.-]*:\/\//i.test(line));
            if (!uris.length)
                return;
            (cut ? move : copy)(uris, directory);
            // Cut files are pasted one time.
            if (cut)
                selection.set_owner(clipboard, Meta.SelectionSourceMemory.new('text/plain', new GLib.Bytes(new Uint8Array())));
        } catch (error) {
            console.debug(`Luma files: nothing to paste: ${error.message}`);
        }
    });
}

// ── Move to and Copy to ─────────────────────────────────────────────────────

// The system's own chooser asks where.
export async function moveOrCopyTo(uris, {moving, from}) {
    const token = `luma${GLib.random_int()}`;
    const sender = Gio.DBus.session.get_unique_name().slice(1).replaceAll('.', '_');
    const answer = new Promise(resolve => {
        const id = Gio.DBus.session.signal_subscribe(PORTAL, 'org.freedesktop.portal.Request', 'Response',
            `/org/freedesktop/portal/desktop/request/${sender}/${token}`, null, Gio.DBusSignalFlags.NONE,
            (_bus, _sender, _path, _iface, _signal, parameters) => {
                Gio.DBus.session.signal_unsubscribe(id);
                const [code, results] = parameters.deepUnpack();
                resolve(code === 0 ? results.uris?.deepUnpack()[0] : null);
            });
    });
    try {
        await call(PORTAL, '/org/freedesktop/portal/desktop', 'org.freedesktop.portal.FileChooser', 'OpenFile',
            new GLib.Variant('(ssa{sv})', ['', moving ? _('Select Move Destination') : _('Select Copy Destination'), {
                handle_token: GLib.Variant.new_string(token),
                directory: GLib.Variant.new_boolean(true),
                accept_label: GLib.Variant.new_string(_('_Select')),
                current_folder: GLib.Variant.new_bytestring(from),
            }]));
    } catch (error) {
        Main.notifyError(_('Filer could not do this'), error.message);
        return;
    }
    const directory = await answer;
    if (directory)
        await (moving ? move : copy)(uris, directory);
}

// ── The order of a folder ───────────────────────────────────────────────────

// Kept with the folder, where Filer keeps it: one order in both.
const BY = 'metadata::nautilus-icon-view-sort-by', REVERSED = 'metadata::nautilus-icon-view-sort-reversed';
const ORDERS = [
    [LumaFiles.Sort.MODIFIED, 'date_modified', true], [LumaFiles.Sort.MODIFIED_FIRST, 'date_modified', false],
    [LumaFiles.Sort.NAME, 'name', false], [LumaFiles.Sort.NAME_REVERSED, 'name', true],
    [LumaFiles.Sort.SIZE, 'size', true], [LumaFiles.Sort.TYPE, 'type', false],
];
export function readOrder(file, done) {
    file.query_info_async(`${BY},${REVERSED}`, Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_DEFAULT, null, (source, result) => {
        let sort = null;
        try {
            const info = source.query_info_finish(result);
            const by = info.get_attribute_string(BY), reversed = info.get_attribute_string(REVERSED) === 'true';
            sort = (ORDERS.find(order => order[1] === by && order[2] === reversed) ??
                ORDERS.find(order => order[1] === by))?.[0] ?? null;
        } catch (error) {
            console.debug(`Luma files: ${error.message}`);
        }
        done(sort ?? defaultOrder(file));
    });
}

// Filer's rule: what arrives last comes first in Downloads, names elsewhere.
export function defaultOrder(file) {
    const downloads = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD);
    return file.get_path() === downloads ? LumaFiles.Sort.MODIFIED : LumaFiles.Sort.NAME;
}

export function writeOrder(file, sort) {
    const [, by, reversed] = ORDERS.find(order => order[0] === sort);
    const info = new Gio.FileInfo();
    info.set_attribute_string(BY, by);
    info.set_attribute_string(REVERSED, `${reversed}`);
    file.set_attributes_async(info, Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_DEFAULT, null, (source, result) => {
        try {
            source.set_attributes_finish(result);
        } catch (error) {
            console.debug(`Luma files: the order of ${file.get_uri()} isn't kept: ${error.message}`);
        }
    });
}
