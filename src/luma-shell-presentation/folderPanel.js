// SPDX-License-Identifier: GPL-2.0-or-later
// A folder opened from the Dock: a small Filer. One panel, as a row (Stack) or
// as rows (Grid) of the same tile; folders in it open in place.
//
// The files are a LumaFiles.Folder. Only the tiles that can be seen exist, a
// few more each way, and they are used again as the folder scrolls: a folder
// of thousands costs what a folder of thirty does. A change on disk moves or
// updates the tiles it names and nothing else.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import LumaFiles from 'gi://LumaFiles?version=1';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as BoxPointer from 'resource:///org/gnome/shell/ui/boxpointer.js';
import * as FileDrag from 'resource:///org/gnome/shell/ui/lumaFileDrag.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import * as SurfaceMaterials from 'resource:///org/gnome/shell/ui/lumaSurfaceMaterials.js';
import * as Actions from './fileActions.js';
import {FileArt, FileTile, TILE, nameLines, scaleFactor, tileHeight} from './fileFaces.js';
import {GridPlaces, RowPlaces, movedIndex} from './fileFacesModel.js';

const WIDTH = 716, LARGE_WIDTH = 988, LARGE_HEIGHT = 744;
const PADDING = 14, HEADER = 53, RADIUS = 24;
const ROW_HEIGHT = 165, GRID_HEIGHT = 477;
const SCROLLBAR = 11;            // of the padding, for the bar
const EDGE = 16;                 // the closest it comes to the sides of a screen
const FADE_END = 44, FADE_BOTTOM = 28;
const POOL = 24;                 // tiles kept for the next scroll
const FILL_USEC = 5000;          // of a frame, for new tiles
const MEASURE = 300;             // names measured in one go
const MEASURE_FIRST = 40;        // of them before the panel is there
const TYPING_MSEC = 1000;
const SLOW_MSEC = 600;           // a folder that takes longer says so
const GLIDE_MSEC = 325;
const SPRING_MSEC = 700;         // a drag resting on a folder opens it

const animated = duration => St.Settings.get().enable_animations ? duration : 0;
const clamp = (value, low, high) => Math.max(low, Math.min(value, Math.max(low, high)));

// ── The files of a folder, as far as they can be seen ───────────────────────

class FileView {
    constructor(panel) {
        this._panel = panel;
        this.folder = null;
        this._tiles = new Map();         // index -> FileTile
        this._pool = [];
        this._lines = [];
        this._places = null;
        this._signals = [];
        this._dark = true;
        this.scroll = new St.ScrollView({style_class: 'lumaui-folder-scroll', overlay_scrollbars: true,
            enable_mouse_scrolling: true, x_expand: true, reactive: true});
        this._body = new St.Viewport({layout_manager: new Clutter.FixedLayout(), accessible_role: Atk.Role.LIST});
        // The whole length, so that the scrollbar is right with few tiles.
        this._extent = new St.Widget();
        this._body.add_child(this._extent);
        this.scroll.child = this._body;
        for (const adjustment of [this.scroll.hadjustment, this.scroll.vadjustment]) {
            adjustment.connect('notify::value', () => this._scrolled());
            adjustment.connect('notify::page-size', () => this._scrolled());
        }
        this._followFinger();
        this.scroll.connect('destroy', () => {
            this._gone = true;
            if (this._later)
                this._unlater();
        });
    }

    // A finger moves the files and lets them glide on; a mouse has a wheel.
    _followFinger() {
        const pan = new Clutter.PanGesture({min_n_points: 1, max_n_points: 1});
        pan.set_begin_threshold(10);
        let from = 0;
        const along = point => this.grid ? point.get_y() : point.get_x() * (this.rtl ? -1 : 1);
        pan.connect('may-recognize', () => pan.get_point_event(0)?.get_event_sequence() && !FileDrag.holding() &&
            !this._panel.editing && this.adjustment.upper > this.adjustment.page_size);
        pan.connect('recognize', () => {
            from = this.adjustment.value;
        });
        pan.connect('pan-update', () => this.scrollTo(from - along(pan.get_accumulated_delta()), false));
        pan.connect('end', () => {
            const speed = -along(pan.get_velocity());      // pixels in a millisecond
            if (Math.abs(speed) < .1 || !animated(1))
                return;
            const {adjustment} = this;
            adjustment.ease(clamp(adjustment.value + speed * GLIDE_MSEC, 0, adjustment.upper - adjustment.page_size),
                {duration: GLIDE_MSEC * 3, mode: Clutter.AnimationMode.EASE_OUT_EXPO});
        });
        this.scroll.add_action_full('luma-folder-touch-pan', Clutter.EventPhase.CAPTURE, pan);
        // A finger on files that glide stops them, and does nothing else.
        this.scroll.connect('captured-event', (_scroll, event) => {
            if (event.type() !== Clutter.EventType.TOUCH_BEGIN)
                return Clutter.EVENT_PROPAGATE;
            this.stopped = Boolean(this.adjustment.get_transition('value'));
            this.adjustment.remove_transition('value');
            return Clutter.EVENT_PROPAGATE;
        });
    }

    get adjustment() {
        return this.grid ? this.scroll.vadjustment : this.scroll.hadjustment;
    }

    get rtl() {
        return this._panel.get_text_direction() === Clutter.TextDirection.RTL;
    }

    // Which part of the length is on screen. Right to left, a row begins at its
    // right end, and so does its adjustment.
    get _span() {
        const {value, page_size: page} = this.adjustment;
        return [value, page || this._page];
    }

    _length() {
        return Math.max(this._places?.extent ?? 0, this.grid ? 0 : this._page);
    }

    show(folder, {grid, value = null, dark}) {
        this.setFolder(null);
        this.grid = grid;
        this._dark = dark;
        this.folder = folder;
        this._signals = [
            folder.connect('items-changed', (_f, at, removed, added) => this._changed(at, removed, added)),
        ];
        const s = scaleFactor();
        this._body.accessible_name = folder.get_shown_name();
        this.scroll.hscrollbar_policy = grid ? St.PolicyType.NEVER : St.PolicyType.EXTERNAL;
        this.scroll.vscrollbar_policy = grid ? St.PolicyType.AUTOMATIC : St.PolicyType.NEVER;
        this.scroll.update_fade_effect(grid
            ? new Clutter.Margin({bottom: FADE_BOTTOM * s})
            : new Clutter.Margin({left: FADE_END * s, right: FADE_END * s}));
        this._lines = [];
        this._measured = 0;
        this._measure();
        this._start = value;
    }

    setFolder(folder) {
        if (this._measureId)
            GLib.source_remove(this._measureId);
        this._measureId = 0;
        this._signals.forEach(id => this.folder.disconnect(id));
        this._signals = [];
        this._tiles.forEach(tile => this._release(tile));
        this._tiles.clear();
        this._places = null;
        this.folder = folder;
    }

    // Stage pixels of what is inside the panel's padding.
    resize(width, height) {
        this._width = width;
        this._height = height;
        this._page = this.grid ? height : width;
        // The bar stands beside the files, in the panel's padding.
        this.scroll.set_size(width + (this.grid ? SCROLLBAR * scaleFactor() : 0), height);
        this._arrange();
        const {adjustment} = this;
        this._resizing = true;
        const [value, length] = [this._start, this._length()];
        // What the viewport would find out at its next allocation.
        if (adjustment.page_size !== this._page || adjustment.upper !== Math.max(length, this._page)) {
            adjustment.set({lower: 0, upper: Math.max(length, this._page), page_size: this._page,
                step_increment: TILE * scaleFactor() / 2, page_increment: this._page * .9});
        }
        if (value !== undefined) {
            this._start = undefined;
            adjustment.value = value ?? 0;
        }
        this._realign();
        this._resizing = false;
        this.fill();
    }

    // Right to left, files stand where they do from the end of the length, and
    // the viewport asks for that only when the value is another one.
    _realign() {
        if (!this.grid && this.rtl)
            this.adjustment.notify('value');
    }

    naturalHeight() {
        this._width && this._arrange();
        return this._places?.extent ?? 0;
    }

    prepare(width) {
        this._width = width;
        this._arrange();
    }

    _arrange() {
        const s = scaleFactor(), count = this.folder?.get_n_items() ?? 0;
        this._places = this.grid
            ? new GridPlaces({width: this._width, count, lines: this._lines, tile: TILE * s, scale: s,
                gap: LumaFiles.TILE_COLUMN_GAP * s, rowGap: LumaFiles.TILE_ROW_GAP * s, height: tileHeight})
            : new RowPlaces({count, tile: TILE * s, height: ROW_HEIGHT * s});
        const length = this._length();
        this._extent.set_size(this.grid ? 1 : length, this.grid ? length : 1);
    }

    // How tall a row is follows from its names. The first ones at once, the
    // rest of a large folder a few in every frame.
    _measure() {
        const {folder} = this;
        for (const name of folder.dup_names(this._measured, this._measured ? MEASURE : MEASURE_FIRST))
            this._lines.push(nameLines(name));
        this._measured = this._lines.length;
        if (this._measureId || this._measured >= folder.get_n_items())
            return;
        this._measureId = GLib.timeout_add(GLib.PRIORITY_DEFAULT_IDLE, 4, () => {
            this._measureId = 0;
            if (this.folder)
                this._measure();
            if (this.folder && !this._measureId && this.grid && this._places && this._start === undefined)
                this._rearrange(index => index);
            return GLib.SOURCE_REMOVE;
        });
    }

    _box(index) {
        const box = this._places.box(index);
        if (this.rtl)
            box.x = (this.grid ? this._width + SCROLLBAR * scaleFactor() : this._length()) - box.x - box.width;
        return box;
    }

    _scrolled() {
        if (this._places && !this._resizing)
            this.fill();
        this._panel.syncArrows();
    }

    // Tiles for what can be seen: those in sight first, and no more in one
    // frame than it has room for.
    fill() {
        if (!this._places || !this.folder)
            return;
        const [from, page] = this._span;
        const [first, end] = this._places.range(from, from + page);
        for (const [index, tile] of this._tiles) {
            if ((index < first || index >= end) && !tile.has_key_focus()) {
                this._tiles.delete(index);
                this._release(tile);
            }
        }
        const began = GLib.get_monotonic_time();
        const middle = (first + end) / 2, wanted = [];
        for (let index = first; index < end; index++) {
            if (!this._tiles.has(index))
                wanted.push(index);
        }
        wanted.sort((a, b) => Math.abs(a - middle) - Math.abs(b - middle));
        for (const index of wanted) {
            this._add(index);
            if (GLib.get_monotonic_time() - began > FILL_USEC) {
                this._fillLater();
                return;
            }
        }
    }

    _fillLater() {
        this._later ??= global.compositor.get_laters().add(1 /* before redraw */, () => {
            this._later = null;
            this.fill();
            return GLib.SOURCE_REMOVE;
        });
        global.stage.queue_redraw();
    }

    _unlater() {
        global.compositor.get_laters().remove(this._later);
        this._later = null;
    }

    _make() {
        const tile = new FileTile();
        tile.view = this;
        this._panel.hookTile(tile);
        this._body.add_child(tile);
        return tile;
    }

    // The first tiles, made while the pointer is on its way.
    warm(ready) {
        if (this._warmed)
            return;
        this._warmed = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            nameLines('Luma');
            if (this.folder || this._gone)
                return GLib.SOURCE_REMOVE;
            if (this._pool.length >= 8) {
                ready();
                return GLib.SOURCE_REMOVE;
            }
            const tile = this._make();
            tile.hide();
            this._pool.push(tile);
            return GLib.SOURCE_CONTINUE;
        });
    }

    _add(index) {
        const tile = this._pool.pop() ?? this._make();
        tile.art.dark = this._dark;
        tile.opacity = 255;
        tile.setItem(this.folder.get_item(index));
        this._tiles.set(index, tile);
        tile.index = index;
        this._placeTile(tile, false);
        this._panel.syncTile(tile);
        tile.show();
        return tile;
    }

    _placeTile(tile, moving) {
        const {x, y, width, height} = this._box(tile.index);
        tile.height = height;
        if (tile.width !== width)
            tile.place(width);
        tile.remove_transition('x');
        tile.remove_transition('y');
        if (moving && tile.mapped && (tile.x !== x || tile.y !== y) && animated(1))
            tile.ease({x, y, duration: 200, mode: Clutter.AnimationMode.EASE_OUT_CUBIC});
        else
            tile.set_position(x, y);
    }

    _release(tile) {
        if (tile.has_key_focus())
            this._panel.grab_key_focus();
        tile.remove_all_transitions();
        tile.fake_release();
        if (this._pool.length < POOL) {
            tile.hide();
            tile.setItem(null);
            this._pool.push(tile);
        } else {
            tile.destroy();
        }
    }

    // The list says which files came, went or moved; what stays keeps its tile,
    // and what is on screen stays where it is.
    _changed(at, removed, added) {
        const all = removed > 0 && removed === added && at === 0 && added === this.folder.get_n_items();
        if (at >= this._measured || added > MEASURE) {
            this._lines.length = this._measured = Math.min(at, this._measured);
            this._measure();
        } else {
            const known = this._lines.splice(at, removed, ...this.folder.dup_names(at, added).map(nameLines)).length;
            this._measured += added - known;
        }
        if (!this._places || this._start !== undefined)
            return;
        this._rearrange(index => movedIndex(index, at, removed, added), all);
    }

    // Tiles whose files stand elsewhere now go there; unless the order is
    // another one, the first that stays keeps its place on screen.
    _rearrange(moved, all = false) {
        const {adjustment} = this;
        const [from] = this._span;
        const old = this._places;
        const top = from > 0 && !all ? old.range(from, from)[0] : -1;
        const anchor = top < 0 ? -1 : [...this._tiles.keys()].filter(index => index >= top)
            .sort((a, b) => a - b).find(index => moved(index) >= 0) ?? -1;
        const before = anchor < 0 ? 0 : (this.grid ? old.box(anchor).y : old.box(anchor).x) - from;
        this._arrange();
        const tiles = [...this._tiles.values()];
        this._tiles.clear();
        for (const tile of tiles) {
            let index = moved(tile.index);
            if (index < 0)
                index = this.folder.find(tile.item.get_uri());
            if (index < 0) {
                this._release(tile);
                continue;
            }
            tile.index = index;
            this._tiles.set(index, tile);
        }
        const length = this._length();
        this._resizing = true;
        adjustment.upper = Math.max(length, this._page);
        this._realign();
        this._resizing = false;
        if (anchor >= 0) {
            const box = this._places.box(moved(anchor));
            const start = clamp((this.grid ? box.y : box.x) - before, 0, length - this._page);
            if (start !== adjustment.value)
                adjustment.value = start;
        }
        const shown = new Set(this._tiles.values());
        this._tiles.forEach(tile => this._placeTile(tile, true));
        this.fill();
        if (animated(1) && tiles.length) {
            for (const tile of this._tiles.values()) {
                if (!shown.has(tile)) {
                    tile.opacity = 0;
                    tile.ease({opacity: 255, duration: 200, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
                }
            }
        }
    }

    tiles() {
        return [...this._tiles.values()];
    }

    // Makes it so that the file can be seen, and gives its tile.
    reveal(index, smooth = true) {
        const box = this._places.box(index), [from, page] = this._span;
        const start = this.grid ? box.y : box.x, size = this.grid ? box.height : box.width;
        const room = this.grid ? FADE_BOTTOM * scaleFactor() : FADE_END * scaleFactor();
        const length = this._length();
        let to = from;
        if (start < from + (this.grid ? 0 : room))
            to = start - (this.grid ? 0 : room);
        else if (start + size > from + page - room)
            to = start + size - page + room;
        to = clamp(to, 0, length - page);
        if (to !== from)
            this.scrollTo(to, smooth);
        return this._tiles.get(index) ?? this._add(index);
    }

    scrollTo(value, smooth = true) {
        const {adjustment} = this;
        adjustment.remove_transition('value');
        value = clamp(value, 0, adjustment.upper - adjustment.page_size);
        if (smooth && animated(1))
            adjustment.ease(value, {duration: 180, mode: Clutter.AnimationMode.EASE_OUT_CUBIC});
        else
            adjustment.value = value;
    }

    step(index, key) {
        if (this.rtl)
            key = {left: 'right', right: 'left'}[key] ?? key;
        return this._places.step(index, key, this._page);
    }

    setDark(dark) {
        this._dark = dark;
        this._tiles.forEach(tile => tile.setDark(dark));
    }

    dragOverFolder(item) {
        this._panel.springOver(item);
    }

    destroyTiles() {
        this.setFolder(null);
        this._pool.splice(0).forEach(tile => tile.destroy());
    }
}

// ── The panel ───────────────────────────────────────────────────────────────

export const FolderPanel = GObject.registerClass({GTypeName: 'LumaUIFolderPanel'},
class FolderPanel extends St.Widget {
    _init(controller) {
        super._init({name: 'lumaDockFolderPanel', style_class: 'lumaui-folder-panel', reactive: true, visible: false,
            can_focus: true, layout_manager: new Clutter.FixedLayout(), accessible_role: Atk.Role.PANEL});
        this._controller = controller;
        this._levels = [];
        this._selected = new Set();
        this._signals = [];
        this._delegate = {getFileDropDirectory: () => this._folder?.get_file() ?? null};

        this._shadow = new St.Widget({style_class: 'luma-dockf-shadow'});
        Shell.util_set_hidden_from_pick(this._shadow, true);
        this.add_child(this._shadow);
        this._notch = new St.Widget({style_class: 'lumaui-folder-notch', rotation_angle_z: 45});
        this._notch.set_pivot_point(.5, .5);
        this.add_child(this._notch);
        this.surface = new St.BoxLayout({style_class: 'lumaui-folder-surface',
            orientation: Clutter.Orientation.VERTICAL});
        this.add_child(this.surface);
        this._shadow.add_constraint(new Clutter.BindConstraint({source: this.surface,
            coordinate: Clutter.BindCoordinate.ALL}));
        this._material = SurfaceMaterials.bindSurface(this.surface, {cornerRadii: RADIUS,
            classActors: [this, this._shadow], onTreatmentChanged: () => this._syncDark()});
        this._material.setFloatingRecipe({radius: 28, saturation: 1.5, light: true});
        this._buildHeader();
        this._view = new FileView(this);
        this._stage = new St.Widget({layout_manager: new Clutter.FixedLayout()});
        this._stage.add_child(this._view.scroll);
        this.surface.add_child(this._stage);
        this._buildEmpty();
        this._arrows = [-1, 1].map(direction => {
            const arrow = new St.Button({style_class: 'lumaui-folder-arrow', visible: false,
                accessible_name: direction < 0 ? _('Earlier files') : _('More files'),
                child: new St.Icon({icon_size: 16})});
            arrow.connect('clicked', () => this._view.scrollTo(this._view.adjustment.value +
                direction * Math.max(1, Math.floor(this._view.adjustment.page_size / (TILE * scaleFactor())) - 1) * TILE * scaleFactor()));
            this.add_child(arrow);
            return arrow;
        });
        this._breakout = new St.Label({style_class: 'luma-dockf-breakout', text: _('Let go to break out of the dock'), visible: false});
        Shell.util_set_hidden_from_pick(this._breakout, true);
        this.add_child(this._breakout);
        this._quickLook = null;

        global.focus_manager.add_group(this);
        this.connect('key-press-event', (_a, event) => this._onKey(event));
        this.connect('button-press-event', () => {
            // Beside the files: nothing is selected.
            this._endRename(true);
            if (!this._pressed)
                this._select([]);
            this._pressed = false;
            return Clutter.EVENT_PROPAGATE;
        });
        this.header.connect('button-press-event', (actor, event) => controller.onHeaderPress(actor, event));
        this.header.connect('touch-event', (actor, event) => event.type() === Clutter.EventType.TOUCH_BEGIN
            ? controller.onHeaderPress(actor, event) : Clutter.EVENT_PROPAGATE);
        this.connect('destroy', () => this._forget());
    }

    _buildHeader() {
        const glyph = (name, size = 16) => new St.Icon({icon_name: name, icon_size: size});
        const middle = {y_align: Clutter.ActorAlign.CENTER};
        this.header = new St.BoxLayout({style_class: 'lumaui-folder-head', reactive: true});
        this.surface.add_child(this.header);
        this.surface.add_child(new St.Widget({style_class: 'lumaui-folder-line', x_expand: true}));
        const tool = (icon, name, activate) => {
            const button = new St.Button({style_class: 'lumaui-folder-tool', can_focus: true, child: glyph(icon),
                accessible_name: name, ...middle});
            button.connect('clicked', (_button, pressed) => {
                activate();
                // A pointer leaves no ring behind; the keys go on in the files.
                if (pressed && this._level)
                    this.grab_key_focus();
            });
            this.header.add_child(button);
            return button;
        };
        this._back = tool(this.get_text_direction() === Clutter.TextDirection.RTL
            ? 'lumaui-chevron-right-symbolic' : 'lumaui-chevron-left-symbolic', _('Back'), () => this.back());
        const copy = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, x_expand: true, ...middle});
        this._name = new St.Label({style_class: 'lumaui-folder-name'});
        this._name.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        const facts = new St.BoxLayout();
        this._meta = new St.Label({style_class: 'lumaui-folder-meta'});
        this._meta.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        this._news = new St.Label({style_class: 'lumaui-folder-news'});
        facts.add_child(this._meta);
        facts.add_child(this._news);
        copy.add_child(this._name);
        copy.add_child(facts);
        this.header.add_child(copy);

        const label = new St.BoxLayout({style_class: 'lumaui-folder-sort-label', ...middle});
        this._sortLabel = new St.Label(middle);
        label.add_child(this._sortLabel);
        label.add_child(glyph('lumaui-chevrons-up-down-symbolic', 13));
        this._sortButton = new St.Button({style_class: 'lumaui-folder-sort', can_focus: true, child: label,
            accessible_name: _('Order files'), ...middle});
        this._sortButton.connect('clicked', () => this._openSortMenu());
        this.header.add_child(this._sortButton);

        this._views = new Map();
        for (const [view, icon, name] of [['stack', 'lumaui-gallery-horizontal-symbolic', _('Stack')],
            ['grid', 'lumaui-layout-grid-symbolic', _('Grid')]]) {
            const button = tool(icon, name, () => this.setGrid(view === 'grid'));
            button.accessible_role = Atk.Role.RADIO_BUTTON;
            this._views.set(view, button);
        }
        this._redock = tool('lumaui-arrow-down-to-line-symbolic', _('Put back in the dock'), () => this._controller.redock());
        const open = new St.BoxLayout({style_class: 'lumaui-folder-open-label', ...middle});
        const filer = Shell.AppSystem.get_default().lookup_app('org.gnome.Nautilus.desktop');
        open.add_child(filer?.create_icon_texture(20) ?? glyph('folder', 20));
        open.add_child(new St.Label({text: _('Open'), ...middle}));
        this._open = new St.Button({style_class: 'lumaui-folder-open', can_focus: true, child: open,
            accessible_name: _('Open in Filer'), ...middle});
        this._open.connect('clicked', () => this._openInFiler());
        this.header.add_child(this._open);
        this._close = tool('lumaui-x-symbolic', _('Close'), () => this._controller.close());
    }

    _buildEmpty() {
        const center = {x_align: Clutter.ActorAlign.CENTER};
        this._empty = new St.BoxLayout({style_class: 'lumaui-folder-empty', orientation: Clutter.Orientation.VERTICAL,
            visible: false, ...center, y_align: Clutter.ActorAlign.CENTER});
        this._emptyTitle = new St.Label({style_class: 'lumaui-folder-empty-title', ...center});
        this._emptyText = new St.Label({style_class: 'lumaui-folder-empty-text', ...center});
        this._empty.add_child(new St.Icon({icon_name: 'lumaui-folder-symbolic', icon_size: 28,
            style_class: 'lumaui-folder-empty-icon', ...center}));
        this._empty.add_child(this._emptyTitle);
        this._empty.add_child(this._emptyText);
        this._emptyBin = new St.Bin({child: this._empty});
        this._stage.add_child(this._emptyBin);
    }

    // ── The folder that is shown ────────────────────────────────────────────

    // The Dock's own folder: its list, which is always current, so it opens at
    // once. `since` is when the person last looked, in seconds.
    openRoot(model, {grid, since, focus}) {
        this._forget();
        this._root = model;
        this._since = since;
        this._grid = grid;
        this._level = {folder: model.folder};
        this._showLevel();
        if (focus)
            this.grab_key_focus();
    }

    // The pointer is on its way: the first opening of a session is rehearsed out
    // of sight, so that it costs a frame what every later one does.
    warm(model, grid) {
        this._view.warm(() => {
            if (this._level || !model.folder)
                return;
            this.openRoot(model, {grid, since: 0, focus: false});
            this._forget();
        });
    }

    get _folder() {
        return this._level?.folder ?? null;
    }

    _showLevel({arriving = 0} = {}) {
        const {folder, value = null} = this._level;
        this._endRename(false);
        this._signals.forEach(([object, id]) => object.disconnect(id));
        this._view.show(folder, {grid: this._grid, value, dark: this._dark});
        this._signals = [
            [folder, folder.connect('changed', () => this._folderChanged())],
            [folder, folder.connect('items-changed', (_f, at, removed, added) => this._itemsChanged(at, removed, added))],
        ];
        this.relayout();
        this._sync();
        this._slow = false;
        this._slowId ??= GLib.timeout_add(GLib.PRIORITY_DEFAULT_IDLE, SLOW_MSEC, () => {
            this._slowId = null;
            this._slow = true;
            this._sync();
            return GLib.SOURCE_REMOVE;
        });
        if (arriving && animated(1)) {
            const scroll = this._view.scroll;
            scroll.remove_all_transitions();
            scroll.set({opacity: 0, translation_x: arriving * 20 * scaleFactor()});
            scroll.ease({opacity: 255, translation_x: 0, duration: 200, mode: Clutter.AnimationMode.EASE_OUT_CUBIC});
        }
    }

    _forget() {
        this._endRename(false);
        this._cancelSpring();
        if (this._slowId)
            GLib.source_remove(this._slowId);
        this._slowId = null;
        this._signals.forEach(([object, id]) => object.disconnect(id));
        this._signals = [];
        this.closeMenus();
        this._view?.setFolder(null);
        for (const {folder} of [...this._levels, ...this._level ? [this._level] : []]) {
            if (folder !== this._root?.folder)
                folder.stop();
        }
        this._levels = [];
        this._level = this._root = null;
        this._selected.clear();
        this._cursor = this._anchor = this._expected = null;
        this._height = null;
        this._quickLook?.destroy();
        this._quickLook = null;
    }

    closed() {
        this._forget();
    }

    closeMenus() {
        this._itemMenu?.close(BoxPointer.PopupAnimation.NONE);
        this._sortMenu?.close(BoxPointer.PopupAnimation.NONE);
    }

    // Folders open where they are, and back finds everything as it was left.
    enter(item) {
        const folder = LumaFiles.Folder.new(item.get_file());
        this._keepPlace();
        this._levels.push(this._level);
        this._level = {folder};
        this._selected = new Set();
        this._cursor = this._anchor = null;
        // Its order is known before its files are read.
        Actions.readOrder(item.get_file(), sort => {
            if (this._level?.folder !== folder)
                return;
            folder.set_sort(sort);
            folder.start();
            this._sync();
        });
        this._showLevel({arriving: this._view.rtl ? -1 : 1});
        this.grab_key_focus();
    }

    _keepPlace() {
        const level = this._level;
        level.value = this._view.adjustment.value;
        level.selected = this._selected;
        level.cursor = this._cursor;
        level.anchor = this._anchor;
    }

    back() {
        if (!this._levels.length)
            return;
        const left = this._level.folder;
        this._level = this._levels.pop();
        left.stop();
        this._selected = this._level.selected;
        this._anchor = this._level.anchor;
        // The keyboard goes on from the folder that was left.
        this._cursor = left.get_file().get_uri();
        this._showLevel({arriving: this._view.rtl ? 1 : -1});
        const at = this._folder.find(this._cursor);
        if (at >= 0)
            this._view.reveal(at, false).grab_key_focus();
        this._syncTiles();
    }

    _folderChanged() {
        if (this._folder.is_missing() && this._levels.length) {
            this.back();
            return;
        }
        this._sync();
    }

    _itemsChanged(at, removed, added) {
        const {_folder: folder} = this;
        // A menu for files that are gone is over.
        if (removed && this._itemMenu && !this._itemMenu.uris.some(uri => folder.find(uri) >= 0))
            this._itemMenu.close();
        if (removed && this._selected.size) {
            for (const uri of this._selected) {
                if (folder.find(uri) < 0)
                    this._selected.delete(uri);
            }
        }
        // The file that was given a new name is back under it.
        const expected = this._expected ? folder.find(this._expected) : -1;
        if (expected >= 0) {
            this._expected = null;
            this._goTo(expected);
        }
        // A file that went away leaves the keyboard at the next one.
        if (this._cursor && folder.find(this._cursor) < 0) {
            const count = folder.get_n_items(), next = Math.min(this._cursorAt ?? 0, count - 1);
            this._cursor = count ? folder.get_item(next).get_uri() : null;
            if (this._keyboard && this._cursor)
                this._view.reveal(next, false).grab_key_focus();
        }
        if (this._cursor)
            this._cursorAt = folder.find(this._cursor);
        if (this._renaming && folder.find(this._renaming.uri) < 0)
            this._endRename(false);
        if (added !== removed)
            this.relayout();
        this._syncTiles();
        this._sync();
    }

    // ── What the header says ────────────────────────────────────────────────

    _sync() {
        const folder = this._folder;
        if (!folder)
            return;
        const count = folder.get_n_items(), loaded = folder.get_loaded(), problem = folder.get_problem();
        const items = ngettext('%d item', '%d items', count).format(count);
        this.accessible_name = this._name.text = this._levels.length ? folder.get_shown_name() : this._root.name;
        let news = 0;
        if (this._selected.size) {
            const size = folder.get_size_of([...this._selected]);
            this._meta.text = _('%d of %d selected').format(this._selected.size, count) +
                (size ? ` · ${LumaFiles.format_size(size)}` : '');
        } else if (!loaded && (this._slow || !this._levels.length)) {
            this._meta.text = _('Reading folder…');
        } else if (this._levels.length) {
            this._meta.text = [this._root.name, ...this._levels.slice(1).map(level => level.folder.get_shown_name())]
                .join(this._view.rtl ? ' ‹ ' : ' › ');
        } else {
            this._meta.text = count ? `${items} · ${LumaFiles.format_size(folder.get_size())}` : items;
            news = this._since ? Math.max(0, folder.count_new(this._since * GLib.USEC_PER_SEC)) : 0;
        }
        this._news.visible = news > 0;
        if (news)
            this._news.text = ` · ${ngettext('%d new', '%d new', news).format(news)}`;
        this._back.visible = this._levels.length > 0;
        this._sortLabel.text = LumaFiles.sort_label(folder.get_sort());
        for (const [view, button] of this._views) {
            const on = (view === 'grid') === this._grid;
            button.checked = on;
            if (on)
                button.add_accessible_state(Atk.StateType.CHECKED);
            else
                button.remove_accessible_state(Atk.StateType.CHECKED);
        }
        this._empty.visible = loaded && !count;
        if (this._empty.visible) {
            const missing = folder.is_missing();
            this._emptyTitle.text = missing ? _('This folder isn’t there')
                : problem ? _('This folder can’t be read') : _('No files yet');
            this._emptyText.text = missing ? _('It was moved or deleted, or its drive isn’t connected.')
                : problem ?? _('Files added to this folder will appear here.');
        }
        this.syncArrows();
    }

    _syncDark() {
        this._dark = !SurfaceMaterials.LIGHT_FAMILY.has(SurfaceMaterials.effectiveTreatment());
        this._view?.setDark(this._dark);
    }

    setGrid(grid) {
        if (grid === this._grid)
            return;
        const at = this._cursor ? this._folder.find(this._cursor) : -1;
        this._grid = grid;
        this._height = null;
        this._level.value = null;
        this._levels.forEach(level => (level.value = null));
        this._controller.rememberView(this._root, grid ? 'grid' : 'stack');
        this._showLevel();
        this._controller.panelResized();
        if (at >= 0)
            this._view.reveal(at, false);
        this._syncTiles();
    }

    _openSortMenu() {
        this._sortMenu?.destroy();
        const menu = this._sortMenu = new PopupMenu.PopupMenu(this._sortButton, .5, St.Side.TOP);
        menu.actor.add_style_class_name('lumaui-file-menu');
        for (const sort of [LumaFiles.Sort.NAME, LumaFiles.Sort.NAME_REVERSED, LumaFiles.Sort.MODIFIED,
            LumaFiles.Sort.MODIFIED_FIRST, LumaFiles.Sort.SIZE, LumaFiles.Sort.TYPE]) {
            const entry = menu.addAction(LumaFiles.sort_label(sort), () => this._setSort(sort));
            entry.setOrnament(sort === this._folder.get_sort() ? PopupMenu.Ornament.CHECK : PopupMenu.Ornament.NONE);
        }
        this._popup(menu);
    }

    _setSort(sort) {
        this._folder.set_sort(sort);
        Actions.writeOrder(this._folder.get_file(), sort);
        this._view.scrollTo(0, false);
        this._sync();
    }

    // ── Where things are ────────────────────────────────────────────────────

    setDetached(detached) {
        this._detached = detached;
        this._redock.visible = this._close.visible = detached;
        this._notch.visible = !detached;
        if (detached)
            this.add_style_class_name('luma-dockf-detached');
        else
            this.remove_style_class_name('luma-dockf-detached');
        this.header.set_cursor_type(detached ? Clutter.CursorType.GRAB : Clutter.CursorType.DEFAULT);
        this._height = null;
        this.relayout();
    }

    setLifting(lifting) {
        this._breakout.visible = lifting;
        if (lifting)
            this._breakout.set_position(Math.round((this.surface.width - this._breakout.width) / 2), this.surface.height + 8 * scaleFactor());
    }

    setMonitor(monitor) {
        this._monitor = monitor;
    }

    // As wide in both views; as tall as the files, up to three rows. While it
    // is open it doesn't become smaller under the pointer.
    relayout() {
        if (!this._level)
            return;
        const s = scaleFactor(), monitor = this._monitor ?? Main.layoutManager.primaryMonitor;
        const width = Math.min((this._detached ? LARGE_WIDTH : WIDTH) * s, monitor.width - 2 * EDGE * s);
        const inner = width - 2 * PADDING * s, chrome = (HEADER + 2 * PADDING) * s;
        const room = monitor.height - 120 * s - chrome;
        let height = ROW_HEIGHT * s;
        this._view.prepare(inner);
        if (this._grid && this._detached)
            height = Math.min(LARGE_HEIGHT * s - chrome, room);
        else if (this._grid)
            height = clamp(this._folder.get_loaded() ? this._view.naturalHeight() : 0, tileHeight(2) * s, Math.min(GRID_HEIGHT * s, room));
        height = Math.max(height, this._height ?? 0);
        const grew = this._height !== null && height !== this._height;
        this._height = height;
        this.surface.set_size(width, height + chrome);
        this.set_size(width, height + chrome);
        this._stage.set_size(inner + SCROLLBAR * s, height);
        this._emptyBin.set_size(inner, height);
        this._view.resize(inner, height);
        this.syncArrows();
        if (grew)
            this._controller.panelResized();
    }

    // Beside the panel's own edge, wherever the Dock is.
    pointAt(edge, x, y) {
        const s = scaleFactor(), size = 14 * s, {width, height} = this.surface;
        const inset = 28 * s;
        this._notch.set_size(size, size);
        this._notch.set_position(
            Math.round((edge === 'left' ? 0 : edge === 'right' ? width : clamp(x, inset, width - inset)) - size / 2),
            Math.round((edge === 'top' ? 0 : edge === 'bottom' ? height : clamp(y, inset, height - inset)) - size / 2));
    }

    syncArrows() {
        if (!this._level || !this._arrows)
            return;
        const s = scaleFactor(), {value, upper, page_size: page} = this._view.adjustment;
        const show = [!this._grid && value > 1, !this._grid && value < upper - page - 1];
        this._arrows.forEach((arrow, i) => {
            arrow.visible = show[i];
            arrow.set_size(30 * s, 44 * s);
            const right = Boolean(i) !== this._view.rtl;
            arrow.child.icon_name = right ? 'lumaui-chevron-right-symbolic' : 'lumaui-chevron-left-symbolic';
            arrow.set_position(right ? this.surface.width - 22 * s : -8 * s, 98 * s);
        });
    }

    // ── Selecting ───────────────────────────────────────────────────────────

    syncTile(tile) {
        const uri = tile.item.get_uri();
        for (const [state, on] of [['selected', this._selected.has(uri)], ['cursor', this._keyboard && this._cursor === uri]]) {
            if (on)
                tile.add_style_pseudo_class(state);
            else
                tile.remove_style_pseudo_class(state);
        }
        if (this._selected.has(uri))
            tile.add_accessible_state(Atk.StateType.SELECTED);
        else
            tile.remove_accessible_state(Atk.StateType.SELECTED);
    }

    _syncTiles() {
        this._view.tiles().forEach(tile => this.syncTile(tile));
    }

    _select(uris, {cursor = null, anchor = cursor} = {}) {
        if (!uris.length && !this._selected.size && cursor === this._cursor)
            return;
        this._selected = new Set(uris);
        if (cursor)
            this._cursor = cursor;
        this._anchor = anchor;
        this._cursorAt = this._cursor && this._folder ? this._folder.find(this._cursor) : null;
        this._syncTiles();
        this._sync();
    }

    _selectTo(index, {add = false} = {}) {
        const folder = this._folder, uri = folder.get_item(index).get_uri();
        const anchor = this._anchor ? folder.find(this._anchor) : -1;
        const from = anchor < 0 ? index : Math.min(anchor, index);
        const uris = folder.dup_uris(from, (anchor < 0 ? index : Math.max(anchor, index)) - from + 1);
        this._select(add ? [...this._selected, ...uris] : uris, {cursor: uri, anchor: anchor < 0 ? uri : this._anchor});
    }

    // In the order they stand.
    _selection() {
        const folder = this._folder;
        return [...this._selected].map(uri => folder.find(uri)).filter(at => at >= 0)
            .sort((a, b) => a - b).map(at => folder.get_item(at));
    }

    // What an action is for: the selection, or the file it was asked at.
    _at(item) {
        return item && !this._selected.has(item.get_uri()) ? [item] : this._selection();
    }

    // ── Pointer and touch ───────────────────────────────────────────────────

    hookTile(tile) {
        tile.connect('clicked', (_tile, button) => {
            if (button <= 1 && !this._view.stopped)
                this._clicked(tile);
            this._view.stopped = false;
        });
        tile.connect('button-press-event', (_a, event) => {
            this._endRename(true);
            this._keyboard = false;
            if (event.get_button() !== Clutter.BUTTON_SECONDARY) {
                // On to the button and to the drag it may become.
                this._pressed = true;
                this._syncTiles();
                return Clutter.EVENT_PROPAGATE;
            }
            this._openItemMenu(tile.item, ...event.get_coords());
            return Clutter.EVENT_STOP;
        });
        // Before the button's own: there Space and Return are a click.
        tile.connect('key-press-event', (_a, event) => this._onKey(event));
        tile.connect('key-focus-in', () => {
            this._cursor = tile.item?.get_uri() ?? null;
            this._cursorAt = tile.index;
            this._syncTiles();
        });
        FileDrag.attach(tile, {
            files: () => this._at(tile.item).map(item => item.get_file()),
            kinds: () => this._at(tile.item).map(item => item.is_folder() ? 'inode/directory' : item.get_content_type()),
            preview: () => this._at(tile.item).slice(0, 3).map(item => {
                const art = new FileArt({dark: this._dark});
                art.setItem(item);
                return art;
            }),
            began: () => this._controller.fileDragBegan(),
            moved: (x, y) => this._controller.fileDragMoved(x, y),
            ended: result => this._controller.fileDragEnded(result),
            // A finger that rests asks what can be done with the file.
            held: () => this._openItemMenu(tile.item, ...middleOf(tile)),
        });
    }

    _clicked(tile) {
        const {item, index} = tile, uri = item.get_uri();
        const [, , modifiers] = global.get_pointer();
        if (modifiers & Clutter.ModifierType.SHIFT_MASK) {
            this._selectTo(index, {add: Boolean(modifiers & Clutter.ModifierType.CONTROL_MASK)});
        } else if (modifiers & Clutter.ModifierType.CONTROL_MASK) {
            const selected = new Set(this._selected);
            if (!selected.delete(uri))
                selected.add(uri);
            this._select([...selected], {cursor: uri});
        } else {
            this.activate([item]);
        }
    }

    // A drag that rests on a folder opens it.
    springOver(item) {
        this._cancelSpring();
        if (!item)
            return;
        this._springId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SPRING_MSEC, () => {
            this._springId = 0;
            this.enter(item);
            return GLib.SOURCE_REMOVE;
        });
    }

    _cancelSpring() {
        if (this._springId)
            GLib.source_remove(this._springId);
        this._springId = 0;
    }

    // ── Keys ────────────────────────────────────────────────────────────────

    get editing() {
        return Boolean(this._renaming);
    }

    _onKey(event) {
        if (!this._level || this._renaming)
            return Clutter.EVENT_PROPAGATE;
        const key = event.get_key_symbol(), modifiers = event.get_state();
        const control = Boolean(modifiers & Clutter.ModifierType.CONTROL_MASK);
        const shift = Boolean(modifiers & Clutter.ModifierType.SHIFT_MASK);
        const alt = Boolean(modifiers & Clutter.ModifierType.MOD1_MASK);
        const focus = global.stage.get_key_focus();
        // The header's buttons are theirs; an arrow down from there goes to the files.
        const inHeader = focus && this.header.contains(focus);
        const count = this._folder.get_n_items();
        const step = {
            [Clutter.KEY_Left]: 'left', [Clutter.KEY_Right]: 'right', [Clutter.KEY_Up]: 'up', [Clutter.KEY_Down]: 'down',
            [Clutter.KEY_KP_Left]: 'left', [Clutter.KEY_KP_Right]: 'right', [Clutter.KEY_KP_Up]: 'up', [Clutter.KEY_KP_Down]: 'down',
            [Clutter.KEY_Page_Up]: 'pageup', [Clutter.KEY_Page_Down]: 'pagedown', [Clutter.KEY_Home]: 'home', [Clutter.KEY_End]: 'end',
        }[key];
        if (key === Clutter.KEY_Tab || key === Clutter.KEY_ISO_Left_Tab) {
            this._tab(key === Clutter.KEY_ISO_Left_Tab || shift ? -1 : 1);
            return Clutter.EVENT_STOP;
        }
        if ((alt && ['left', 'up'].includes(step)) || (key === Clutter.KEY_BackSpace && !this._typed)) {
            this.back();
            return Clutter.EVENT_STOP;
        }
        if (step && !(inHeader && step !== 'down')) {
            if (count)
                this._step(step, {shift, control});
            return Clutter.EVENT_STOP;
        }
        if (inHeader)
            return Clutter.EVENT_PROPAGATE;
        const items = this._selected.size ? this._selection()
            : this._keyboard && this._cursor ? [this._folder.get_item(this._folder.find(this._cursor))].filter(Boolean) : [];
        const uris = items.map(item => item.get_uri());
        // A key that is held down moves; it opens or removes one time.
        if (event.get_flags() & Clutter.EventFlags.REPEATED &&
            [Clutter.KEY_Return, Clutter.KEY_KP_Enter, Clutter.KEY_Delete, Clutter.KEY_KP_Delete, Clutter.KEY_space].includes(key))
            return Clutter.EVENT_STOP;
        if (control) {
            const letter = Clutter.keyval_to_lower?.(key) ?? key;
            const act = {
                [Clutter.KEY_a]: () => this._select(this._folder.dup_uris(0, count), {cursor: this._cursor}),
                [Clutter.KEY_c]: () => uris.length && Actions.toClipboard(uris, false),
                [Clutter.KEY_x]: () => uris.length && Actions.toClipboard(uris, true),
                [Clutter.KEY_v]: () => Actions.paste(this._folder.get_file().get_uri()),
                [Clutter.KEY_z]: () => shift ? Actions.redo() : Actions.undo(),
                [Clutter.KEY_space]: () => this._toggleCursor(),
            }[letter >= Clutter.KEY_A && letter <= Clutter.KEY_Z ? letter + 32 : letter];
            act?.();
            return act ? Clutter.EVENT_STOP : Clutter.EVENT_PROPAGATE;
        }
        switch (key) {
        case Clutter.KEY_Return:
        case Clutter.KEY_KP_Enter:
        case Clutter.KEY_ISO_Enter:
            if (alt)
                uris.length && Actions.properties(uris);
            else if (items.length)
                this.activate(items);
            return Clutter.EVENT_STOP;
        case Clutter.KEY_F2:
            if (items.length === 1)
                this._rename(items[0]);
            return Clutter.EVENT_STOP;
        case Clutter.KEY_Delete:
        case Clutter.KEY_KP_Delete:
            if (uris.length)
                Actions.trash(uris);
            return Clutter.EVENT_STOP;
        case Clutter.KEY_Menu:
            this._menuAtCursor(items);
            return Clutter.EVENT_STOP;
        case Clutter.KEY_F10:
            if (!shift)
                return Clutter.EVENT_PROPAGATE;
            this._menuAtCursor(items);
            return Clutter.EVENT_STOP;
        case Clutter.KEY_space:
            if (this._typed)
                break;
            if (items.length)
                this._look(items[0]);
            return Clutter.EVENT_STOP;
        }
        const typed = event.get_key_unicode();
        if (alt || !typed || GLib.unichar_iscntrl(typed))
            return Clutter.EVENT_PROPAGATE;
        this._type(typed);
        return Clutter.EVENT_STOP;
    }

    // Around the header's buttons and the files, which are one stop.
    _tab(way) {
        const stops = this.header.get_children().filter(child => child.visible && child.can_focus);
        const at = stops.indexOf(global.stage.get_key_focus());
        const next = ((at < 0 ? stops.length : at) + way + stops.length + 1) % (stops.length + 1);
        if (next < stops.length) {
            stops[next].grab_key_focus();
            return;
        }
        const index = this._cursor ? Math.max(0, this._folder.find(this._cursor)) : 0;
        this._keyboard = true;
        if (this._folder.get_n_items())
            this._goTo(index, false, true);
        else
            this.grab_key_focus();
    }

    // The first arrow goes to a file; from there they go on, as in Filer.
    _step(step, {shift, control}) {
        const folder = this._folder, count = folder.get_n_items();
        const at = this._cursor ? folder.find(this._cursor) : -1;
        const index = step === 'home' ? 0 : step === 'end' ? count - 1
            : at < 0 || !this._keyboard && !this._selected.size ? Math.max(0, at) : this._view.step(at, step);
        this._keyboard = true;
        this._goTo(index, shift, control);
    }

    _goTo(index, shift = false, control = false) {
        const uri = this._folder.get_item(index).get_uri();
        if (shift)
            this._selectTo(index);
        else if (!control)
            this._select([uri], {cursor: uri});
        this._cursor = uri;
        this._cursorAt = index;
        this._view.reveal(index).grab_key_focus();
        this._syncTiles();
    }

    _toggleCursor() {
        if (!this._cursor)
            return;
        const selected = new Set(this._selected);
        if (!selected.delete(this._cursor))
            selected.add(this._cursor);
        this._select([...selected], {cursor: this._cursor});
    }

    // Typing goes to the file whose name begins like that.
    _type(letter) {
        const again = this._typed === letter;
        this._typed = again ? letter : (this._typed ?? '') + letter;
        if (this._typedId)
            GLib.source_remove(this._typedId);
        this._typedId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, TYPING_MSEC, () => {
            this._typed = null;
            this._typedId = 0;
            return GLib.SOURCE_REMOVE;
        });
        const at = this._cursor ? this._folder.find(this._cursor) : -1;
        const index = this._folder.find_name(this._typed, Math.max(0, this._typed.length === 1 ? at + 1 : at));
        if (index < 0)
            return;
        this._keyboard = true;
        this._goTo(index);
    }

    _menuAtCursor(items) {
        const tile = items.length && this._view.reveal(this._folder.find(items[0].get_uri()), false);
        if (tile)
            this._openItemMenu(tile.item, ...middleOf(tile));
    }

    // ── What can be done ────────────────────────────────────────────────────

    activate(items) {
        if (items.length === 1 && items[0].is_folder()) {
            this.enter(items[0]);
            return;
        }
        const uris = items.map(item => item.get_uri());
        this._controller.leave();
        Actions.open(uris);
    }

    // In Filer: the same folder, with the same files selected.
    _openInFiler() {
        const uris = this._selection().map(item => item.get_uri());
        const folder = this._folder.get_file().get_uri();
        this._controller.leave();
        if (uris.length)
            Actions.show(uris);
        else
            Actions.showFolder(folder);
    }

    _look(item, toggle = true) {
        const step = direction => {
            const at = this._folder && this._cursor ? this._folder.find(this._cursor) : -1;
            const way = {2: 'up', 3: 'down', 4: 'left', 5: 'right'}[direction];
            if (at < 0 || !way)
                return null;
            const next = this._view.step(at, way);
            if (next === at)
                return null;
            const uri = this._folder.get_item(next).get_uri();
            this._select([uri], {cursor: uri});
            this._view.reveal(next);
            return uri;
        };
        this._quickLook ??= new Actions.QuickLook({step, shown: window => this._placeBeside(window), gone: () => {
            // The keys come back to the file.
            const at = this._folder && this._cursor ? this._folder.find(this._cursor) : -1;
            if (at >= 0 && !global.display.focus_window)
                this._view.reveal(at).grab_key_focus();
        }});
        this._cursor = item.get_uri();
        this._quickLook.show(this._cursor, toggle);
    }

    // A preview stands in the larger part of the screen the panel leaves free.
    _placeBeside(window) {
        const area = Main.layoutManager.getWorkAreaForMonitor(window.get_monitor());
        const {width, height} = window.get_frame_rect();
        const [x, y] = this.get_transformed_position();
        const free = [
            {x: area.x, y: area.y, width: x - area.x, height: area.height},
            {x: x + this.width, y: area.y, width: area.x + area.width - x - this.width, height: area.height},
            {x: area.x, y: area.y, width: area.width, height: y - area.y},
        ].map(room => ({...room, seen: Math.min(room.width, width) * Math.min(room.height, height)}))
            .reduce((best, room) => room.seen > best.seen ? room : best);
        window.move_frame(true,
            Math.round(clamp(free.x + (free.width - width) / 2, area.x, area.x + area.width - width)),
            Math.round(clamp(free.y + (free.height - height) / 2, area.y, area.y + area.height - height)));
    }

    _openItemMenu(item, x, y) {
        const uri = item.get_uri();
        if (!this._selected.has(uri))
            this._select([uri], {cursor: uri});
        // The keys go on from here when the menu is gone.
        this._view.reveal(this._folder.find(uri), false).grab_key_focus();
        Actions.wake();
        const items = this._selection(), uris = items.map(i => i.get_uri());
        const here = this._folder.get_file();
        const act = {
            'open': () => this.activate(items),
            'quick-look': () => this._look(item, false),
            'cut': () => Actions.toClipboard(uris, true),
            'copy': () => Actions.toClipboard(uris, false),
            'move-to': () => this._moveOrCopy(uris, here, true),
            'copy-to': () => this._moveOrCopy(uris, here, false),
            'rename': () => this._rename(item),
            'trash': () => Actions.trash(uris),
            'show': () => this._leaving(() => Actions.show(uris)),
            'properties': () => this._leaving(() => Actions.properties(uris)),
        };
        Main.layoutManager.setDummyCursorGeometry(x, y, 0, 0);
        this._itemMenu?.destroy();
        const menu = this._itemMenu = new PopupMenu.PopupMenu(Main.layoutManager.dummyCursor, 0, St.Side.TOP);
        menu.actor.add_style_class_name('lumaui-file-menu');
        menu.uris = uris;
        LumaFiles.menu(items.length, Actions.available(items)).deepUnpack().forEach((group, i) => {
            if (i)
                menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
            for (const [id, label, key] of group) {
                if (id === 'open-with') {
                    const others = new PopupMenu.PopupSubMenuMenuItem(label);
                    for (const app of Actions.applicationsFor(items)) {
                        const entry = new PopupMenu.PopupImageMenuItem(app.get_display_name(), app.get_icon());
                        entry.connect('activate', () => this._leaving(() => Actions.openWith(app, uris)));
                        others.menu.addMenuItem(entry);
                    }
                    menu.addMenuItem(others);
                    continue;
                }
                const entry = menu.addAction(label, act[id]);
                if (key) {
                    entry.label.x_expand = true;
                    entry.add_child(new St.Label({style_class: 'lumaui-file-menu-key', text: shownKey(key),
                        y_align: Clutter.ActorAlign.CENTER}));
                }
            }
        });
        this._popup(menu);
    }

    _leaving(action) {
        this._controller.leave();
        action();
    }

    _moveOrCopy(uris, here, moving) {
        Actions.moveOrCopyTo(uris, {moving, from: here.get_path() ?? ''});
    }

    _popup(menu) {
        Main.uiGroup.add_child(menu.actor);
        menu.actor.hide();
        this._menus ??= new PopupMenu.PopupMenuManager(this, {actionMode: Shell.ActionMode.NORMAL});
        this._menus.addMenu(menu);
        menu.connect('open-state-changed', (_menu, open) => {
            if (open)
                return;
            GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {
                menu.destroy();
                return GLib.SOURCE_REMOVE;
            });
        });
        menu.connect('destroy', () => {
            if (this._itemMenu === menu)
                this._itemMenu = null;
            if (this._sortMenu === menu)
                this._sortMenu = null;
        });
        menu.open(BoxPointer.PopupAnimation.FULL);
        menu.actor.navigate_focus(null, St.DirectionType.TAB_FORWARD, false);
    }

    // Whether a press belongs to the panel, though it isn't on it.
    owns(actor) {
        return this.contains(actor) || [this._itemMenu, this._sortMenu].some(menu => menu?.actor.contains(actor));
    }

    // ── A new name, where the old one is ────────────────────────────────────

    _rename(item) {
        const index = this._folder.find(item.get_uri());
        if (index < 0)
            return;
        this._endRename(false);
        Actions.wake();
        const tile = this._view.reveal(index, false), s = scaleFactor();
        const name = item.get_name();
        const entry = new St.Entry({style_class: 'lumaui-file-rename', text: name, width: 120 * s,
            accessible_name: _('Name')});
        entry.set_position(Math.round((tile.width - 120 * s) / 2), 104 * s);
        tile.child.add_child(entry);
        tile.setEditing(true);
        const editing = this._renaming = {entry, tile, name, uri: item.get_uri()};
        entry.clutter_text.connect('activate', () => this._endRename(true));
        entry.clutter_text.connect('key-press-event', (_text, event) => {
            if (event.get_key_symbol() !== Clutter.KEY_Escape)
                return Clutter.EVENT_PROPAGATE;
            this._endRename(false);
            return Clutter.EVENT_STOP;
        });
        entry.clutter_text.connect('key-focus-out', () => {
            if (this._renaming === editing)
                this._endRename(true);
        });
        entry.grab_key_focus();
        // The ending stays unless it is chosen too.
        const dot = item.is_folder() ? -1 : name.replace(/\.(tar\.\w+|\w+)$/, '').length;
        entry.clutter_text.set_selection(0, dot > 0 && dot < name.length ? dot : -1);
    }

    _endRename(keep) {
        const editing = this._renaming;
        if (!editing)
            return;
        this._renaming = null;
        const {entry, tile, name, uri} = editing, wanted = entry.get_text().trim();
        tile.setEditing(false);
        const focused = entry.contains(global.stage.get_key_focus());
        entry.destroy();
        if (focused)
            tile.grab_key_focus();
        if (!keep || !wanted || wanted === name)
            return;
        // The file has another address then: what is selected follows it.
        const renamed = this._folder.get_file().get_child(wanted).get_uri();
        this._expected = renamed;
        Actions.rename(uri, wanted);
    }
});

const middleOf = tile => {
    const [x, y] = tile.get_transformed_position(), [w, h] = tile.get_transformed_size();
    return [Math.round(x + w / 2), Math.round(y + h / 2)];
};

function shownKey(key) {
    return key.replace('<Control>', `${_('Ctrl')} `).replace('<Alt>', `${_('Alt')} `).replace('<Shift>', `${_('Shift')} `)
        .replace(/^space$/, _('Space')).replace(/(\S+)$/, word => word.length === 1 ? word.toUpperCase() : word);
}
