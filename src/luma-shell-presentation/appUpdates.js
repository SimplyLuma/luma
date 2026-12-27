// SPDX-License-Identifier: GPL-2.0-or-later
// Which apps have an update waiting, and what may be uninstalled.
//
// org.projectluma.ApplicationUpdates1 (luma_installer.application_updates) is
// the only source: this module shows its answer and never looks for updates
// itself. No service or no answer means no mark and no entry. The marks live
// in the Applications views only; the menu entries come with the app menu.
import Cairo from 'cairo';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';
import {isRunning, isWaiting, look, markSize, NOTHING, parseRow, ringWidth} from './appUpdatesModel.js';

export {isRunning, isWaiting};

const BUS = 'org.projectluma.ApplicationUpdates1';
const OBJECT = '/org/projectluma/ApplicationUpdates1';
const INSTALLER = 'org.projectluma.ApplicationInstaller2';
const INSTALLER_OBJECT = '/org/projectluma/ApplicationInstaller2';
const TIMEOUT = 5000;
// The first question waits until the session has settled, or until someone
// opens the applications or an app menu.
const FIRST_ASK_SECONDS = 20;
const SETTLE_MS = 400;
const DIMMED = 140;
const DIMMED_NAME = 160;

let _apps = new Map();
let _asked = false;
let _asking = false;
let _again = false;
let _settle = 0;
let _started = false;
const _listeners = new Set();
const _tiles = new Set();
const _wanted = new Set();

// The name a screen reader says for a tile.
export function spokenName(name, row) {
    if (isRunning(row))
        return _('%s, updating').format(name);
    return isWaiting(row) ? _('%s, update available').format(name) : name;
}

export function rowFor(app) {
    return _apps.get(app?.get_id?.() ?? '') ?? NOTHING;
}

export function connect(callback) {
    _listeners.add(callback);
    return () => _listeners.delete(callback);
}

function _start() {
    if (_started)
        return;
    _started = true;
    Gio.DBus.session.signal_subscribe(BUS, BUS, 'Changed', OBJECT, null,
        Gio.DBusSignalFlags.NONE, () => refresh());
    // The service leaves when it is idle. When it left in the middle of an
    // update, nobody else will say how that ended.
    Gio.DBus.session.watch_name(BUS, Gio.BusNameWatcherFlags.NONE, null, () => {
        if ([..._apps.values()].some(isRunning))
            refresh();
    });
    // An app came or went, or was updated by something else: its files changed.
    Gio.AppInfoMonitor.get().connect('changed', () => {
        if (!_asked || _settle)
            return;
        _settle = GLib.timeout_add(GLib.PRIORITY_LOW, SETTLE_MS, () => {
            _settle = 0;
            refresh();
            return GLib.SOURCE_REMOVE;
        });
    });
    GLib.timeout_add_seconds(GLib.PRIORITY_LOW, FIRST_ASK_SECONDS, () => {
        ensure();
        return GLib.SOURCE_REMOVE;
    });
}

// Ask once, without anyone waiting for the answer.
export function ensure() {
    _start();
    if (!_asked)
        refresh();
}

export function refresh() {
    _asked = true;
    if (_asking) {
        _again = true;
        return;
    }
    _asking = true;
    Gio.DBus.session.call(BUS, OBJECT, BUS, 'List', null, new GLib.VariantType('(a{sa{sv}})'),
        Gio.DBusCallFlags.NONE, TIMEOUT, null, (bus, result) => {
            let rows = {};
            try {
                [rows] = bus.call_finish(result).recursiveUnpack();
            } catch {
                // No service, or an older one: nothing is known, so nothing is shown.
            }
            _asking = false;
            _set(new Map(Object.entries(rows).map(([id, row]) => [id, parseRow(row)])));
            if (_again) {
                _again = false;
                refresh();
            }
        });
}

function _set(apps) {
    const before = _apps;
    _apps = apps;
    for (const id of [..._wanted]) {
        const row = apps.get(id) ?? NOTHING;
        if (isRunning(row))
            continue;
        _wanted.delete(id);
        if (row.state === 'failed')
            _tellFailure(id, row.message);
    }
    for (const tile of [..._tiles])
        _sync(tile);
    for (const callback of [..._listeners])
        callback(before);
}

function _tellFailure(id, message) {
    const name = Shell.AppSystem.get_default().lookup_app(id)?.get_name() ?? id;
    import('resource:///org/gnome/shell/ui/main.js').then(Main =>
        Main.notify(_('%s wasn’t updated').format(name), message)).catch(logError);
}

// Update now, in the background. A held update opens its review in Depot; the
// service decides that, and it never approves one by itself.
export function update(app, token = '') {
    const id = app.get_id();
    _wanted.add(id);
    Gio.DBus.session.call(BUS, OBJECT, BUS, 'Update', new GLib.Variant('(ss)', [id, token]),
        new GLib.VariantType('(s)'), Gio.DBusCallFlags.NONE, TIMEOUT, null, (bus, result) => {
            try {
                const [outcome] = bus.call_finish(result).recursiveUnpack();
                if (outcome === 'review')
                    _wanted.delete(id);
            } catch (error) {
                _wanted.delete(id);
                Gio.DBusError.strip_remote_error(error);
                _tellFailure(id, error.message);
            }
        });
}

// Valet asks, with the app's name, its icon and what happens to its data.
export function uninstall(app) {
    Gio.DBus.session.call(INSTALLER, INSTALLER_OBJECT, INSTALLER, 'RequestUninstall',
        new GLib.Variant('(s)', [app.get_id()]), null, Gio.DBusCallFlags.NONE, TIMEOUT, null,
        (bus, result) => {
            try {
                bus.call_finish(result);
            } catch (error) {
                logError(error, 'Could not ask Valet to uninstall an app');
            }
        });
}

function _drawDisc(cr, x, y, side) {
    const r = side / 2;
    // The shadow: one pixel down, two soft.
    const shadow = new Cairo.RadialGradient(x + r, y + r + 1, r - 1, x + r, y + r + 1, r + 2);
    shadow.addColorStopRGBA(0, 0, 0, 0, 0.3);
    shadow.addColorStopRGBA(1, 0, 0, 0, 0);
    cr.setSource(shadow);
    cr.arc(x + r, y + r + 1, r + 2, 0, 2 * Math.PI);
    cr.fill();
    cr.setSourceRGBA(1, 1, 1, 1);
    cr.arc(x + r, y + r, r, 0, 2 * Math.PI);
    cr.fill();
    cr.setSourceRGBA(0, 0, 0, 0.22);
    cr.setLineWidth(1);
    cr.arc(x + r, y + r, r - 0.5, 0, 2 * Math.PI);
    cr.stroke();
    // Lucide's arrow-up on its grid of 24, in 65 % of the disc.
    const unit = side * 0.65 / 24;
    const at = (px, py) => [x + side * 0.175 + px * unit, y + side * 0.175 + py * unit];
    cr.setSourceRGBA(0.113, 0.113, 0.125, 1);
    cr.setLineWidth(2.6 * unit);
    cr.setLineCap(Cairo.LineCap.ROUND);
    cr.setLineJoin(Cairo.LineJoin.ROUND);
    cr.moveTo(...at(5, 12));
    cr.lineTo(...at(12, 5));
    cr.lineTo(...at(19, 12));
    cr.moveTo(...at(12, 19));
    cr.lineTo(...at(12, 5));
    cr.stroke();
}

function _drawRing(cr, width, height, fraction) {
    const line = ringWidth(Math.min(width, height));
    const r = Math.min(width, height) / 2 - line / 2;
    cr.setLineWidth(line);
    cr.setSourceRGBA(1, 1, 1, 0.2);
    cr.arc(width / 2, height / 2, r, 0, 2 * Math.PI);
    cr.stroke();
    if (fraction <= 0)
        return;
    cr.setSourceRGBA(1, 1, 1, 1);
    cr.setLineCap(Cairo.LineCap.ROUND);
    cr.arc(width / 2, height / 2, r, -Math.PI / 2, -Math.PI / 2 + 2 * Math.PI * fraction);
    cr.stroke();
}

function _draw(tile, area) {
    const cr = area.get_context();
    const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor * (area.get_resource_scale?.() ?? 1);
    const [w, h] = area.get_surface_size().map(size => size / scale);
    cr.scale(scale, scale);
    if (tile.shown === 'ring') {
        _drawRing(cr, w, h, tile.fraction);
    } else {
        const side = markSize(Math.min(w, h));
        const start = area.get_text_direction() === Clutter.TextDirection.RTL;
        _drawDisc(cr, start ? 0 : w - side, h - side, side);
    }
    cr.$dispose();
}

function _clear(tile) {
    tile.mark?.destroy();
    tile.mark = null;
    tile.artwork.opacity = 255;
    if (tile.label) {
        tile.label.text = tile.name;
        tile.label.opacity = 255;
    }
}

function _sync(tile) {
    const row = rowFor(tile.app);
    const shown = look(row);
    tile.fraction = row.progress;
    if (shown === tile.shown) {
        if (shown === 'ring')
            tile.mark.queue_repaint();
        return;
    }
    _clear(tile);
    tile.shown = shown;
    tile.owner.accessible_name = shown ? spokenName(tile.name, row) : tile.spoken;
    if (!shown)
        return;
    if (!tile.holder) {
        tile.holder = new St.Widget({layout_manager: new Clutter.BinLayout(),
            x_align: tile.artwork.x_align, y_align: tile.artwork.y_align});
        tile.artwork.get_parent().replace_child(tile.artwork, tile.holder);
        tile.holder.add_child(tile.artwork);
    }
    tile.mark = new St.DrawingArea({reactive: false, x_expand: true, y_expand: true});
    tile.mark.connect('repaint', area => _draw(tile, area));
    tile.holder.add_child(tile.mark);
    if (shown === 'ring') {
        tile.artwork.opacity = DIMMED;
        // The word stands where the name was, so nothing moves.
        if (tile.label) {
            tile.label.text = _('Updating…');
            tile.label.opacity = DIMMED_NAME;
        }
    }
}

// An app in an Applications view: `artwork` carries the mark, `label` (its
// name) says that the update runs.
export function attachTile(owner, app, artwork, label = null) {
    ensure();
    const tile = {owner, app, artwork, label, name: label?.text || app.get_name(),
        spoken: owner.accessible_name, shown: '', fraction: 0};
    _tiles.add(tile);
    owner.connect('destroy', () => _tiles.delete(tile));
    _sync(tile);
}

// An app of the grid (Home on phones and tablets), whose artwork the grid
// makes anew at every size.
export function attachIcon(icon) {
    if (icon.icon?._iconBin)
        attachTile(icon, icon.app, icon.icon._iconBin, icon.icon.label);
}
