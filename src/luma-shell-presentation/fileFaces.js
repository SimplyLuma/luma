// SPDX-License-Identifier: GPL-2.0-or-later
// A file as the Shell draws it. What it looks like (art, marks, caption, name,
// sizes) is LumaFiles, the library Filer uses; here are only the actors.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Cogl from 'gi://Cogl';
import GdkPixbuf from 'gi://GdkPixbuf';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import LumaFiles from 'gi://LumaFiles?version=1';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';
import {roundCorners, layOnChecker, linesOf} from './fileFacesModel.js';

export const TILE = LumaFiles.TILE_WIDTH;
const ART = LumaFiles.ART_SIZE;
const NAME_TOP = LumaFiles.TILE_PADDING_TOP + ART + LumaFiles.NAME_GAP;
const LINE = LumaFiles.NAME_LINE_HEIGHT;
export const tileHeight = lines => NAME_TOP + lines * LINE +
    LumaFiles.CAPTION_LINE_HEIGHT + LumaFiles.TILE_PADDING_BOTTOM;
const PICTURES_MAX_BYTES = 12 * 1024 * 1024;

export const scaleFactor = () => St.ThemeContext.get_for_stage(global.stage).scale_factor;
const animate = () => St.Settings.get().enable_animations;
const density = () => scaleFactor() * Math.max(1, Math.ceil(global.display.get_monitor_scale(
    global.display.get_primary_monitor()) / scaleFactor()));

// ── Pictures ────────────────────────────────────────────────────────────────
// Read and decoded in threads, rounded in their own pixels, and let go of when
// newer ones need the room. St's own cache would decode on the main loop and
// keep every picture for the whole session.
class Pictures {
    constructor() {
        this._ready = new Map();
        this._bytes = 0;
    }

    // Answers with {content, width, height}; at once when it is here.
    request(item, {radius, dark, box}, done) {
        const scale = scaleFactor(), dense = density();
        const path = item.get_picture();
        const key = [path, item.get_modified(), dense, radius, dark, box].join('|');
        const ready = this._ready.get(key);
        if (ready) {
            this._ready.delete(key);
            this._ready.set(key, ready);
            done(ready);
            return null;
        }
        const cancellable = new Gio.Cancellable();
        const [w, h] = fit(item.get_picture_size(), box);
        const alpha = item.picture_has_alpha();
        const fail = error => {
            if (!error.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                console.debug(`Luma files: ${path}: ${error.message}`);
        };
        Gio.File.new_for_path(path).read_async(GLib.PRIORITY_DEFAULT, cancellable, (file, result) => {
            let stream;
            try {
                stream = file.read_finish(result);
            } catch (error) {
                fail(error);
                return;
            }
            GdkPixbuf.Pixbuf.new_from_stream_at_scale_async(stream, w * dense, h * dense, false,
                cancellable, (_source, answer) => {
                    try {
                        const picture = this._make(GdkPixbuf.Pixbuf.new_from_stream_finish(answer),
                            {w: w * scale, h: h * scale, radius: radius * dense, cell: LumaFiles.PICTURE_CHECKER * dense,
                                checker: alpha ? dark ? [0x8b, 0xb4] : [0xd9, 0xff] : null});
                        this._keep(key, picture);
                        if (!cancellable.is_cancelled())
                            done(picture);
                    } catch (error) {
                        fail(error);
                    } finally {
                        stream.close_async(GLib.PRIORITY_LOW, null, null);
                    }
                });
        });
        return cancellable;
    }

    _make(pixbuf, {w, h, radius, cell, checker}) {
        if (!pixbuf.get_has_alpha())
            pixbuf = pixbuf.add_alpha(false, 0, 0, 0);
        const width = pixbuf.get_width(), height = pixbuf.get_height(), stride = pixbuf.get_rowstride();
        const pixels = pixbuf.read_pixel_bytes().toArray();
        if (checker)
            layOnChecker(pixels, width, height, stride, cell, checker);
        roundCorners(pixels, width, height, stride, radius);
        const content = St.ImageContent.new_with_preferred_size(w, h);
        content.set_bytes(global.stage.context.get_backend().get_cogl_context(),
            new GLib.Bytes(pixels), Cogl.PixelFormat.RGBA_8888, width, height, stride);
        return {content, width: w, height: h, bytes: stride * height};
    }

    _keep(key, picture) {
        this._bytes += picture.bytes - (this._ready.get(key)?.bytes ?? 0);
        this._ready.set(key, picture);
        for (const [old, {bytes}] of this._ready) {
            if (this._bytes <= PICTURES_MAX_BYTES || old === key)
                break;
            this._ready.delete(old);
            this._bytes -= bytes;
        }
    }

    clear() {
        this._ready.clear();
        this._bytes = 0;
    }
}
export const pictures = new Pictures();

// The whole picture in the box, never larger than it is.
function fit([w, h], [bw, bh]) {
    if (w <= 0 || h <= 0)
        return [bw, bh];
    const by = Math.min(1, bw / w, bh / h);
    return [Math.max(1, Math.round(w * by)), Math.max(1, Math.round(h * by))];
}

// ── The art ─────────────────────────────────────────────────────────────────

// A file's picture, or its kind's art. The Dock's folder tile shows the same
// one smaller (`box` for a picture, `size` for art).
export const FileArt = GObject.registerClass({GTypeName: 'LumaUIFileArt'},
class FileArt extends St.Widget {
    _init({size = ART, box = [size, size], miniature = false, dark = true} = {}) {
        super._init({layout_manager: new Clutter.FixedLayout()});
        this._box = box;
        this._miniature = miniature;
        this.dark = dark;
        this._icon = new St.Icon({icon_size: size});
        this.add_child(this._icon);
        const s = scaleFactor();
        this.set_size(box[0] * s, box[1] * s);
        this._center(this._icon, size * s, size * s);
        this.connect('destroy', () => this._release());
    }

    // In the middle; small pictures stand on the ground instead.
    _center(actor, w, h) {
        const s = scaleFactor(), [width, height] = this._box;
        actor.set_position(Math.round((width * s - w) / 2),
            Math.round((height * s - h) / (this._miniature ? 1 : 2)));
    }

    _release() {
        this._loading?.cancel();
        this._loading = this._shown = this._item = null;
    }

    setItem(item) {
        if (item === this._item)
            return;
        this._release();
        this._frame?.hide();
        this._picture?.set_content(null);
        this._icon.show();
        this._item = item;
        if (item)
            this.sync();
    }

    // The item may have changed: only what differs is touched.
    sync() {
        const item = this._item;
        const icon = item.get_icon();
        if (!this._gicon || !icon.equal(this._gicon)) {
            this._gicon = icon;
            this._icon.gicon = icon;
        }
        const state = item.get_state();
        this._icon.opacity = state === LumaFiles.State.COMPLETE ? 255 : 140;
        if (item.get_picture_state() === LumaFiles.PictureState.READY)
            this._showPicture();
        if (!this._miniature)
            this._syncMarks(state);
    }

    _showPicture() {
        const item = this._item;
        const page = item.picture_is_page();
        const radius = this._miniature ? 2 : page ? LumaFiles.PICTURE_PAGE_RADIUS : LumaFiles.PICTURE_RADIUS;
        const key = `${item.get_picture()}|${item.get_modified()}|${this.dark}`;
        if (this._shown === key)
            return;
        this._shown = key;
        this._loading?.cancel();
        this._loading = pictures.request(item, {radius, dark: this.dark, box: this._box}, picture => {
            this._loading = null;
            if (!this._frame) {
                this._frame = new St.Widget({style_class: 'lumaui-file-picture', layout_manager: new Clutter.FixedLayout()});
                if (this._miniature)
                    this._frame.add_style_class_name('miniature');
                this._picture = new Clutter.Actor();
                this._frame.add_child(this._picture);
                this.insert_child_above(this._frame, this._icon);
            }
            if (page)
                this._frame.add_style_class_name('page');
            else
                this._frame.remove_style_class_name('page');
            this._picture.set_content(picture.content);
            this._picture.set_size(picture.width, picture.height);
            this._frame.set_size(picture.width, picture.height);
            this._center(this._frame, picture.width, picture.height);
            this._frame.show();
            this._icon.hide();
            if (!this._miniature)
                this._syncMarks(this._item.get_state());
        });
    }

    _syncMarks(state) {
        const s = scaleFactor(), item = this._item;
        const pictured = this._frame?.visible ?? false;
        const mark = item.get_mark(), app = item.get_app_mark();
        const play = mark !== LumaFiles.Mark.NONE && pictured;
        if (play) {
            const size = LumaFiles.PLAY_MARK_SIZE;
            if (!this._play) {
                this._play = this._mark('lumaui-file-play', size, LumaFiles.PLAY_MARK_GLYPH);
                this._center(this._play, size * s, size * s);
            }
            this._play.child.icon_name = mark === LumaFiles.Mark.MUSIC
                ? 'lumaui-music-symbolic' : 'lumaui-play-filled-symbolic';
        }
        if (this._play)
            this._play.visible = play;
        if (app && this._appId !== app) {
            if (!this._app) {
                this._app = new St.Icon({icon_size: LumaFiles.APP_MARK_SIZE});
                this._app.set_position(LumaFiles.APP_MARK_X * s, LumaFiles.APP_MARK_Y * s);
                this.add_child(this._app);
            }
            this._app.gicon = Shell.AppSystem.get_default().lookup_app(`${app}.desktop`)?.get_icon() ??
                new Gio.ThemedIcon({name: app});
            this._appId = app;
        }
        if (this._app)
            this._app.visible = Boolean(app) && !pictured;
        const loading = state === LumaFiles.State.DOWNLOADING;
        if (loading && !this._download) {
            // The ring around the mark is its border.
            const size = LumaFiles.DOWNLOAD_MARK_SIZE + 4, end = LumaFiles.DOWNLOAD_MARK_END - 2;
            this._download = this._mark('lumaui-file-download', size, LumaFiles.DOWNLOAD_MARK_GLYPH);
            this._download.child.icon_name = 'lumaui-arrow-down-symbolic';
            this._download.set_position((this.get_text_direction() === Clutter.TextDirection.RTL
                ? end : ART - end - size) * s, (ART - LumaFiles.DOWNLOAD_MARK_BOTTOM + 2 - size) * s);
        }
        if (this._download)
            this._download.visible = loading;
    }

    _mark(styleClass, size, glyph) {
        const s = scaleFactor();
        const mark = new St.Bin({style_class: styleClass, width: size * s, height: size * s,
            child: new St.Icon({icon_size: glyph, x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER})});
        this.add_child(mark);
        return mark;
    }
});

// ── Names ───────────────────────────────────────────────────────────────────

// How many lines a name takes, for thousands at once: from the widths of its
// letters, and from Pango where letters join or the sum is too close to call.
class Names {
    constructor() {
        this._layout = global.stage.create_pango_layout(null);
        const font = Pango.FontDescription.from_string('Figtree');
        font.set_absolute_size(LumaFiles.NAME_SIZE * Pango.SCALE);
        font.set_weight(LumaFiles.NAME_WEIGHT);
        this._layout.set_font_description(font);
        this._widths = new Float32Array(0xac00 + 11172);
        // The font's line as a share of the design's, a hair under it: what
        // doesn't fit in two lines' height would be cut to one.
        const layout = this._layout.copy();
        font.set_absolute_size(LumaFiles.NAME_SIZE * scaleFactor() * Pango.SCALE);
        layout.set_font_description(font);
        layout.set_text('Ag', -1);
        this.lineHeight = (LINE * scaleFactor() - .02) / (layout.get_size()[1] / Pango.SCALE);
    }

    _measure(text) {
        this._layout.set_text(text, -1);
        return this._layout.get_size()[0] / Pango.SCALE;
    }

    lines(name) {
        return linesOf(name, TILE, this._widths, text => this._measure(text));
    }
}
let names = null, namesScale = 0;
function theNames() {
    if (namesScale !== scaleFactor()) {
        namesScale = scaleFactor();
        names = new Names();
    }
    return names;
}
export const nameLines = name => theNames().lines(name);

// ── The tile ────────────────────────────────────────────────────────────────

// One file in a folder. It is used again for another file as the folder
// scrolls, so everything it shows follows from the item.
export const FileTile = GObject.registerClass({GTypeName: 'LumaUIFileTile'},
class FileTile extends St.Button {
    _init() {
        const s = scaleFactor();
        super._init({style_class: 'lumaui-file-tile', can_focus: true, track_hover: true,
            button_mask: St.ButtonMask.ONE, accessible_role: Atk.Role.LIST_ITEM});
        this.child = new St.Widget({layout_manager: new Clutter.FixedLayout(),
            x_expand: true, y_expand: true, x_align: Clutter.ActorAlign.FILL, y_align: Clutter.ActorAlign.FILL});
        this.art = new FileArt();
        this.art.set_pivot_point(.5, 1);
        this.child.add_child(this.art);
        this._name = new St.Label({style_class: 'lumaui-file-name', width: TILE * s});
        this._name.clutter_text.set({ellipsize: Pango.EllipsizeMode.MIDDLE, line_wrap: true,
            line_wrap_mode: Pango.WrapMode.WORD_CHAR, line_alignment: Pango.Alignment.CENTER});
        this.child.add_child(this._name);
        this._caption = new St.Label({style_class: 'lumaui-file-caption', width: TILE * s,
            height: LumaFiles.CAPTION_LINE_HEIGHT * s});
        this._caption.clutter_text.set({ellipsize: Pango.EllipsizeMode.END, line_alignment: Pango.Alignment.CENTER});
        this.child.add_child(this._caption);
        this._delegate = this;
        this.item = null;
        this.lines = 1;
        this.width = TILE * s;
        this.connect('notify::pseudo-class', () => this._syncPressed());
        this.connect('destroy', () => this._release());
    }

    // Files dropped on a folder go into it, as in Filer.
    getFileDropDirectory() {
        return this.item?.is_folder() ? this.item.get_file() : null;
    }

    fileDragHover(over) {
        this.view?.dragOverFolder(over ? this.item : null);
    }

    setDark(dark) {
        this.art.dark = dark;
        if (this.item)
            this.art.sync();
    }

    _release() {
        if (!this.item)
            return;
        this.item.disconnect(this._changedId);
        this.item.forget_picture();
        this.item = null;
    }

    setItem(item) {
        if (item === this.item)
            return;
        this._release();
        this.item = item;
        this._text = this._line = null;
        if (!item) {
            this.art.setItem(null);
            return;
        }
        this._changedId = item.connect('changed', () => this.sync());
        item.request_picture(ART * density());
        if (item.is_folder())
            item.count();
        this.art.setItem(item);
        this._syncText();
    }

    sync() {
        this.art.sync();
        this._syncText();
    }

    _syncText() {
        const text = this.item.get_shown_name(), caption = this.item.dup_caption();
        if (text === this._text && caption === this._line)
            return;
        if (text !== this._text) {
            this._text = text;
            this.lines = nameLines(text);
            this._name.clutter_text.set_markup(
                `<span line_height="${theNames().lineHeight}">${GLib.markup_escape_text(text, -1)}</span>`);
        }
        if (caption !== this._line) {
            this._line = caption;
            this._caption.text = caption;
        }
        this.accessible_name = caption ? `${text}, ${caption}` : text;
        this.place(this.width);
    }

    place(width) {
        const s = scaleFactor(), x = Math.round((width - TILE * s) / 2);
        this.width = width;
        this.art.set_position(Math.round((width - ART * s) / 2), LumaFiles.TILE_PADDING_TOP * s);
        this._name.set_position(x, NAME_TOP * s);
        this._name.height = this.lines * LINE * s;
        this._caption.set_position(x, (NAME_TOP + this.lines * LINE) * s);
    }

    // Editing happens where the name is.
    setEditing(editing) {
        this._name.visible = this._caption.visible = !editing;
    }

    _syncPressed() {
        const pressed = this.has_style_pseudo_class('active');
        if (pressed === this._pressed)
            return;
        this._pressed = pressed;
        this.art.ease({scale_x: pressed ? .97 : 1, scale_y: pressed ? .97 : 1,
            duration: animate() ? 140 : 0, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
    }
});
