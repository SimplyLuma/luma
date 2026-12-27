// SPDX-License-Identifier: GPL-2.0-or-later
// Desktop presentation of the existing DockFolders controller; no second file/app model.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as BadgeModel from 'resource:///org/gnome/shell/ui/lumaDockBadgeModel.js';
import {DASH_TILE_SIZE} from 'resource:///org/gnome/shell/ui/shelfMetrics.js';
import {AppDrawer} from './appDrawer.js';
import {FileArt} from './fileFaces.js';

const APPS = 'applications:///';
// A folder and the launcher are dock tiles, the size every app tile is. The
// stack is drawn on a 45 px grid; art() puts its parts on the tile.
const TILE = DASH_TILE_SIZE;
const art = n => Math.round(n * TILE / 45);
const PALETTES = {
    downloads: ['#294a77', '#233553', '#6aa5e9', '#3d78b4', 'lumaui-download-symbolic'],
    documents: ['#785234', '#573a29', '#e7ae77', '#b87843', 'lumaui-file-text-symbolic'],
    pictures: ['#2b614b', '#254837', '#81c89b', '#4b9a72', 'lumaui-image-symbolic'],
};
function folderPalette(model) {
    const path = model.file?.get_path();
    if (path === GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOCUMENTS)) return PALETTES.documents;
    if (path === GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)) return PALETTES.pictures;
    return PALETTES.downloads;
}
const StackMark = GObject.registerClass({GTypeName: 'LumaUIFolderStackMark'},
class StackMark extends St.Widget {
    _init(controller, tile) {
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        super._init({width: TILE * scale, height: TILE * scale, layout_manager: new Clutter.FixedLayout()});
        this._controller = controller;
        this._tile = tile;
        this._back = new St.Widget({style_class: 'lumaui-folder-stack-back', width: TILE * scale, height: TILE * scale});
        this.add_child(this._back);
        this._files = [];
        this._pocket = new St.Widget({style_class: 'lumaui-folder-stack-pocket', width: TILE * scale, height: art(27) * scale,
            layout_manager: new Clutter.BinLayout()});
        this._pocket.set_position(0, art(18) * scale);
        this._symbol = new St.Icon({style_class: 'lumaui-folder-stack-symbol', icon_size: 14,
            x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER});
        this._pocket.add_child(this._symbol);
        this.add_child(this._pocket);
        tile.connectObject('notify::hover', () => this._animate(), 'notify::pseudo-class', () => this._animate(), this);
        this.setFolder(tile.model);
    }
    setFolder(model) {
        this.model = model;
        const [back1, back2, front1, front2, icon] = folderPalette(model);
        this._back.set_style(`background-gradient-direction: vertical; background-gradient-start: ${back1}; background-gradient-end: ${back2};`);
        this._pocket.set_style(`background-gradient-direction: vertical; background-gradient-start: ${front1}; background-gradient-end: ${front2};`);
        this._symbol.icon_name = icon;
        // The three that arrived last, each as its tile shows it.
        const files = model.newest(3);
        if (files.length !== this._items?.length || files.some((item, i) => item !== this._items[i])) {
            this._items = files;
            this._files.forEach(file => file.destroy());
            const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
            this._files = files.map((item, i) => {
                const face = new FileArt({size: 25, box: [20, 24], miniature: true});
                const index = i - (files.length - 1) / 2;
                face.set_position((TILE / 2 - 10 + index * 7) * scale, 3 * scale);
                face.set_pivot_point(.5, 1);
                face.rotation_angle_z = index * 9;
                item.connectObject('changed', () => face.sync(), face);
                item.request_picture(96 * scale);
                face.setItem(item);
                this.insert_child_below(face, this._pocket);
                return face;
            });
        } else {
            this._files.forEach(face => face.sync());
        }
        this._animate();
    }
    _animate() {
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        const open = this._controller.openFolder?.uri === this.model?.uri;
        this._files.forEach((face, i) => {
            const index = i - (this._files.length - 1) / 2;
            face.ease({translation_x: (this._tile.hover ? index * 4 : open ? index * 3 : 0) * scale,
                translation_y: (this._tile.hover ? index === 0 ? -19 : -15 : open ? -11 : 0) * scale,
                rotation_angle_z: index * (this._tile.hover ? 14 : open ? 12 : 9),
                duration: St.Settings.get().enable_animations ? 380 : 0,
                mode: Clutter.AnimationMode.EASE_OUT_BACK});
        });
    }
});
const StackTileLayout = GObject.registerClass({GTypeName: 'LumaUIFolderStackTileLayout'},
class StackTileLayout extends Clutter.LayoutManager {
    vfunc_get_preferred_width() { const n = TILE * St.ThemeContext.get_for_stage(global.stage).scale_factor; return [n, n]; }
    vfunc_get_preferred_height() { return this.vfunc_get_preferred_width(); }
    vfunc_allocate(_container, box) {
        const tile = this.tile;
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        tile._mark.allocate(new Clutter.ActorBox({x1: 0, y1: 0, x2: box.get_width(), y2: box.get_height()}));
        // The dock's badge geometry: a single digit is a circle, longer counts a pill.
        const [, textWidth] = tile._badge.child.clutter_text.get_preferred_width(-1);
        const {width: bw, height: bh} = BadgeModel.badgeBox({kind: 'pill'},
            {x: 0, y: 0, width: 0, height: 0}, textWidth, scale);
        tile._badge.allocate(new Clutter.ActorBox({x1: box.get_width() - bw + 5 * scale,
            y1: -4 * scale, x2: box.get_width() + 5 * scale, y2: bh - 4 * scale}));
        const edge = tile._controller.edge;
        const vertical = edge === 'left' || edge === 'right';
        const center = (vertical ? box.get_height() : box.get_width()) / 2;
        const side = edge === 'left' || edge === 'top' ? (TILE + 4) * scale : -7 * scale;
        tile._bar.allocate(new Clutter.ActorBox(vertical
            ? {x1: side, x2: side + 4 * scale, y1: center - 8 * scale, y2: center + 8 * scale}
            : {x1: center - 8 * scale, x2: center + 8 * scale, y1: side, y2: side + 4 * scale}));
    }
});

export class LauncherFolders {
    constructor(controller) {
        this._controller = controller;
        this._stylesheet = Gio.File.new_for_uri('resource:///org/gnome/shell/ui/lumaPresentation/launcherFolders.css');
        St.ThemeContext.get_for_stage(global.stage).get_theme().load_stylesheet(this._stylesheet);
        this._shelf = controller._shelf;
        this.enabled = true;
        this._marks = new Map();
        this._signals = [];
        this._drawer = new AppDrawer(this);
        this._button = new St.Button({style_class: 'lumaui-launcher-button', can_focus: true,
            accessible_name: _('All apps'), width: TILE, height: TILE,
            child: new St.Icon({gicon: new Gio.FileIcon({file: Gio.File.new_for_uri(
                'resource:///org/gnome/shell/ui/lumaPresentation/launcher.svg')}), icon_size: TILE})});
        this._button.connect('clicked', () => this._drawer.toggle());
        // On the desktop this button is the dock's Applications folder (xdndHandler.js).
        this._button._delegate = {takesApplicationFiles: () => true};
        // Drawn over the mark: the mark is opaque, and the dock clips what is outside the tile.
        const mark = this._button.child;
        this._button.child = new St.Widget({layout_manager: new Clutter.BinLayout()});
        this._button.child.add_child(mark);
        this._button.child.add_child(new St.Widget({style_class: 'lumaui-launcher-drop', x_expand: true, y_expand: true}));
        this._separator = new St.Widget({style_class: 'lumaui-launcher-divider',
            x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER});
        this._shelf._dockStrip.insert_child_at_index(this._button, 0);
        this._shelf._dockStrip.insert_child_at_index(this._separator, 1);
        for (const property of ['width', 'height']) this._signals.push([this._shelf._dockStrip,
            this._shelf._dockStrip.connect(`notify::${property}`, () => this._shelf._queueDockWidth())]);
        this.sync();
        this._shelf._queueDockWidth();
    }
    _scale() { return St.ThemeContext.get_for_stage(global.stage).scale_factor; }
    sync() {
        this.setEnabled((this._shelf._lumaPresentationMode ?? 'desktop') === 'desktop');
        const appModel = this._controller._models.get(APPS);
        this._drawer.setModel(appModel);
        const wasVisible = this._button.visible;
        this._button.visible = this.enabled && Boolean(appModel) && this._controller.visible;
        this._separator.visible = this._button.visible;
        // A hidden strip keeps its old allocation. Visibility can change its
        // preferred length without notifying width (e.g. return from tablet).
        if (wasVisible !== this._button.visible) this._shelf._queueDockWidth();
        for (const [uri, tile] of this._controller._tiles) {
            if (uri === APPS) { tile.visible = !this.enabled; continue; }
            if (!this.enabled) continue;
            if (!this._marks.has(tile)) {
                const original = tile._mark, layout = tile.child.layout_manager;
                tile.child.remove_child(original);
                const mark = new StackMark(this._controller, tile);
                tile._mark = mark; tile.child.insert_child_below(mark, tile._badge);
                const replacement = new StackTileLayout(); replacement.tile = tile; tile.child.layout_manager = replacement;
                const destroyId = tile.connect('destroy', () => {
                    original.destroy(); this._marks.delete(tile);
                });
                this._marks.set(tile, {original, layout, mark, destroyId, width: tile.width, height: tile.height, barOpacity: tile._bar.opacity});
            }
            tile._bar.opacity = 0;
            tile.set_size(TILE * this._scale(), TILE * this._scale());
            tile._mark.setFolder(tile.model);
        }
        this.syncOrientation();
    }
    // What is in a folder changed: its tile shows the three that arrived last.
    syncMark(tile) {
        if (this.enabled && this._marks.has(tile))
            tile._mark.setFolder(tile.model);
    }
    syncOrientation() {
        const edge = this._shelf.edgeOfIsland?.('dock') ?? this._shelf._edge;
        const vertical = edge === 'left' || edge === 'right';
        this._button.set_size(TILE * this._scale(), TILE * this._scale());
        this._separator.set_size((vertical ? 24 : 1) * this._scale(), (vertical ? 1 : 24) * this._scale());
        this._separator.set_style(vertical ? 'margin: 9px 0;' : 'margin: 0 9px;');
    }
    setEnabled(enabled) {
        if (enabled === this.enabled) return;
        this.enabled = enabled;
        if (!enabled) {
            this._drawer.close(); this._controller.close();
            this._restoreMarks();
        }
    }
    _restoreMarks() {
        for (const [tile, {original, layout, mark, destroyId, width, height, barOpacity}] of this._marks) {
            tile.disconnect(destroyId); tile.set_size(width, height); tile._bar.opacity = barOpacity;
            tile.child.remove_child(mark); mark.destroy(); tile._mark = original; tile.child.insert_child_below(original, tile._badge); tile.child.layout_manager = layout;
        }
        this._marks.clear();
    }
    setDrawerOpen(open) {
        this._button.checked = open;
        const beacon = this._shelf._beacon;
        if (open && beacon) { this._beaconOpacity = beacon.opacity; beacon.opacity = 0; }
        else if (beacon && this._beaconOpacity !== undefined) { beacon.opacity = this._beaconOpacity; delete this._beaconOpacity; }
    }
    openApplications(model) {
        if (!this.enabled || !model.isApplications) return false;
        this._drawer.setModel(model); this._drawer.toggle(); return true;
    }
    destroy() {
        this._controller.close(); this.setEnabled(false); this._drawer.destroy();
        for (const [actor, id] of this._signals) actor.disconnect(id);
        this._restoreMarks();
        this._controller._tiles.get(APPS)?.show();
        this._button.destroy(); this._separator.destroy();
        St.ThemeContext.get_for_stage(global.stage).get_theme().unload_stylesheet(this._stylesheet);
    }
}
