// SPDX-License-Identifier: GPL-2.0-or-later
// LumaUI presentation of the native Quick Options controls. No device models,
// settings proxies, audio mixers or notification stores are created here.
import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Pango from 'gi://Pango';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {QuickToggle} from 'resource:///org/gnome/shell/ui/quickSettings.js';
import {gettext as _} from 'gettext';
import {statusGlyph} from './layout.js';
import {shellMaterial} from './materialTokens.js';

function move(actor, parent) {
    actor.get_parent()?.remove_child(actor);
    parent.add_child(actor);
}

// Four tiles to a row, fewer where larger text needs the room.
const columnsFor = text => text < 1.4 ? 4 : text < 1.9 ? 3 : 2;
const PANEL_WIDTH = 338;
const PANEL_MARGIN = 28;
// How long a service may take to do what a switch asked for.
const ANSWER_SECONDS = 8;

// A name takes the width of its tile and two lines at most: a word too long
// for one is broken, what still doesn't fit ends in an ellipsis.
function tileName(label) {
    label.clutter_text.line_wrap = true;
    label.clutter_text.line_wrap_mode = Pango.WrapMode.WORD_CHAR;
    label.clutter_text.line_alignment = Pango.Alignment.CENTER;
    label.clutter_text.ellipsize = Pango.EllipsizeMode.END;
}

// A group with nothing to show takes no room, and no gap either.
function followChildren(box) {
    const sync = () => { box.visible = box.get_children().some(child => child.visible); };
    const watch = child => child.connectObject('notify::visible', sync, box);
    box.get_children().forEach(watch);
    box.connect('child-added', (_box, child) => { watch(child); sync(); });
    box.connect('child-removed', (_box, child) => { child.disconnectObject(box); sync(); });
    sync();
}

// A switch whose service doesn't do what it was asked says so under its name.
function watchAnswer(item) {
    const label = item?._contents?._subtitle;
    if (!label) return;
    let timer = 0;
    const settle = () => {
        if (timer) GLib.source_remove(timer);
        timer = 0;
        label.text = item.subtitle ?? '';
        label.visible = Boolean(item.subtitle);
    };
    item.connect('clicked', () => {
        const before = item.checked;
        settle();
        timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, ANSWER_SECONDS, () => {
            timer = 0;
            if (item.checked === before) {
                label.text = _('Not responding');
                label.show();
            }
            return GLib.SOURCE_REMOVE;
        });
    });
    item.connectObject('notify::checked', settle, 'notify::subtitle', settle, 'destroy', () => {
        if (timer) GLib.source_remove(timer);
        timer = 0;
    }, label);
}

// Scrolled, the tiles keep their full height: a scroll view hands its child the
// least it asks for, which for a name of two lines is one.
const TilesPage = GObject.registerClass(class LumaTilesPage extends St.BoxLayout {
    vfunc_get_preferred_height(forWidth) {
        const [, natural] = super.vfunc_get_preferred_height(forWidth);
        return [natural, natural];
    }
});

function roundControl(item) {
    if (!item) return;
    item.add_style_class_name('lumaui-round-toggle');
    item.remove_effect_by_name('luma-control-clip');
    item.x_expand = true;
    const button = item._contents ?? item;
    if (!button._box || !button._icon) return;
    button.setPill(true);
    button._box.orientation = Clutter.Orientation.VERTICAL;
    button._box.x_align = Clutter.ActorAlign.CENTER;
    button._icon.x_align = Clutter.ActorAlign.CENTER;
    button._title.x_align = Clutter.ActorAlign.CENTER;
    button._title.get_parent().x_align = Clutter.ActorAlign.CENTER;
    button._title.get_parent().x_expand = false;
    tileName(button._title);
    // A tile must show something to press.
    button._icon.fallback_icon_name = 'lumaui-blocks-symbolic';
    if (!button._icon.gicon && !button._icon.icon_name)
        button._icon.icon_name = 'lumaui-blocks-symbolic';
    if (item._menuButton) {
        item._menuButton.hide();
        addDisclosure(item);
    }
}

// A round control hides the native chevron key, a menu toggle's only way into
// its menu (Tiling's layouts, Power Mode's profiles): a click on the disc
// switches. Such a control gets its name and a chevron under the disc as one
// button that opens the menu, as the chevron key did; the disc keeps
// switching. The button stands in for the name while the menu is enabled.
function addDisclosure(item) {
    const button = item._contents;
    if (!item.menu || !item._box || !button?._title || item._lumaDisclosure) return;
    const label = new St.Label({style_class: 'quick-toggle-title', y_align: Clutter.ActorAlign.CENTER});
    tileName(label);
    label.x_align = Clutter.ActorAlign.CENTER;
    const disclosure = new St.Button({style_class: 'lumaui-round-disclosure', child: label,
        can_focus: true, x_expand: true, x_align: Clutter.ActorAlign.FILL});
    disclosure.connect('clicked', () => {
        if (item.menu.isOpen) item.menu.close();
        else item.menu.open();
    });
    const copy = button._title.get_parent();
    const sync = () => {
        // The chevron is part of the text: it follows the last word on either
        // line and points the other way where text runs right to left.
        label.text = item.title ? `${item.title}\u00a0\u203a` : '';
        disclosure.accessible_name = item.menuButtonAccessibleName || item.title || '';
        disclosure.visible = item.menuEnabled !== false;
        copy.visible = !disclosure.visible;
    };
    item.connectObject('notify::title', sync, 'notify::menu-enabled', sync,
        'notify::menu-button-accessible-name', sync, disclosure);
    item._box.orientation = Clutter.Orientation.VERTICAL;
    item._box.add_child(disclosure);
    item._lumaDisclosure = disclosure;
    sync();
}

function removeDisclosure(item) {
    const disclosure = item._lumaDisclosure;
    if (!disclosure) return;
    delete item._lumaDisclosure;
    item.disconnectObject(disclosure);
    disclosure.destroy();
    item._box.orientation = Clutter.Orientation.HORIZONTAL;
    item._contents._title.get_parent().show();
}

// The inverse of roundControl: the native QuickToggle row of icon and title.
function rowControl(item) {
    item.remove_style_class_name('lumaui-round-toggle');
    removeDisclosure(item);
    const button = item._contents ?? item;
    if (!button._box || !button._icon) return;
    button._box.orientation = Clutter.Orientation.HORIZONTAL;
    button._box.x_align = Clutter.ActorAlign.FILL;
    button._icon.x_align = Clutter.ActorAlign.FILL;
    button._title.x_align = Clutter.ActorAlign.START;
    button._title.get_parent().x_align = Clutter.ActorAlign.START;
    button._title.get_parent().x_expand = true;
    button._title.clutter_text.ellipsize = Pango.EllipsizeMode.END;
    button._title.clutter_text.line_wrap = false;
}

export class OptionsSurface {
    constructor(menu, indicators) {
        this.menu = menu;
        this.indicators = indicators;
        this._footer = indicators._system.quickSettingsItems[0];
        menu.box.add_style_class_name('lumaui-shell-options');
        // A background blur must sample the stage, not an empty intermediate
        // framebuffer belonging to the popup's parent.
        menu._boxPointer.set_offscreen_redirect(Clutter.OffscreenRedirect.AUTOMATIC);
        menu._dimEffect.enabled = false;
        menu._materialBinding.setCornerRadii(26);
        // The kit's pop material; ShellBlurEffect's radius is CSS blur()'s length.
        const pop = {radius: shellMaterial.pop.blur_px, saturation: shellMaterial.pop.saturate_scale};
        menu._materialBinding.setTranslucentRecipe(pop);
        menu._materialBinding.setFloatingRecipe(pop);
        menu._grid.hide();
        move(menu._lumaHeader, menu._mainPage);
        menu._mainPage.set_child_at_index(menu._lumaHeader, 0);
        menu._lumaHeader.show();
        menu._lumaHeader.get_first_child().orientation = Clutter.Orientation.HORIZONTAL;
        const system = indicators._system.quickSettingsItems[0];
        const power = new St.Button({can_focus: true, accessible_name: _('Power settings')});
        menu._lumaBattery.get_parent()?.remove_child(menu._lumaBattery);
        power.set_child(menu._lumaBattery);
        menu._lumaHeader.add_child(power);
        power.connect('clicked', () => system.menu.open());
        const levels = [indicators._volumeOutput.quickSettingsItems[0], indicators._brightness.quickSettingsItems[0]];
        for (const item of levels) this._fillLevel(item);
        const utilities = menu._studioUtilities;
        this._scrollTiles(utilities);
        for (const group of [levels[0].get_parent(), indicators._bluetooth?.quickSettingsItems[0]?.get_parent()].filter(Boolean))
            followChildren(group);
        const oldRows = utilities.get_children();
        const row = () => {
            const result = new St.BoxLayout({style_class: 'lumaui-toggle-row', x_expand: true});
            result.layout_manager.homogeneous = true;
            utilities.add_child(result);
            return result;
        };
        const first = row();
        this._utilitySlots = [];
        const core = [indicators._doNotDisturb, indicators._nightLight, indicators._powerProfiles, indicators._darkMode]
            .map(indicator => indicator.quickSettingsItems[0]);
        core[2].iconName = 'lumaui-leaf-symbolic';
        for (const item of core) {
            const slot = new St.Bin({x_expand: true});first.add_child(slot);this._utilitySlots.push(slot);
            item.get_parent()?.remove_child(item);slot.set_child(item);roundControl(item);
        }
        const second = row();
        // Providers retain their native slots; visible controls pack from the left.
        // A fifth slot, for Mobile Data on phones; packing fills rows of four.
        this._secondarySlots = Array.from({length: 5}, () => {
            const slot = new St.Bin({x_expand: true});second.add_child(slot);return slot;
        });
        this._utilitySlots.push(...this._secondarySlots);
        this._utilityRows = [first, second, row()];
        this._utilityParking = new St.BoxLayout({visible: false});
        utilities.add_child(this._utilityParking);
        for (const [item, index] of [[indicators._rfkill.quickSettingsItems[0], 0],
            [indicators._cast.quickSettingsItems[0], 2],
            [indicators._mobileMode?.quickSettingsItems[0], 4]]) this._put(item, index);
        indicators._cast.quickSettingsItems[0].title = _('Cast Screen');
        const hotspotSource = indicators._network?._wirelessToggle?._hotspot;
        if (hotspotSource) {
            // This is a view of NetworkManager's existing switch, including its
            // existing authorization path, not an independent hotspot controller.
            const hotspot = new QuickToggle({title: _('Hotspot'),
                iconName: 'lumaui-radio-tower-symbolic', toggle_mode: true});
            const binding = hotspotSource.bind_property('state', hotspot, 'checked', GObject.BindingFlags.SYNC_CREATE);
            hotspot.connect('clicked', () => hotspotSource.toggle());
            hotspot.connect('destroy', () => binding.unbind());
            this._put(hotspot, 3);
        }
        // Torch: a device LED control in the free secondary slot; the
        // toggle hides itself where the device has no torch LED. It owns a
        // menu, so the surface hands that menu over the way the grid does.
        const torch = indicators._torch?.quickSettingsItems[0];
        this._adoptStudioSheet(torch);
        this._put(torch, 1);
        for (const oldRow of oldRows) {
            for (const item of oldRow.get_children()) {
                if (item.constructor.name === 'TilingToggle') this.adoptTiling(item);
                else if (item.menu?._studioTitle === _('Experience')) this.setModePicker(item);
                else move(item, utilities);
            }
            if (!oldRow.get_children().length) oldRow.destroy();
        }
        for (const item of [indicators._network?._wirelessToggle, indicators._bluetooth?.quickSettingsItems[0]]) {
            // The card's own rounded background is sufficient: its children
            // are transparent. A legacy offscreen mask clips the lower rim.
            item?.remove_effect_by_name('luma-control-clip');
            item?._contents?._icon.add_style_class_name('lumaui-connection-light');
            if (item) item._contents._icon.y_align = Clutter.ActorAlign.CENTER;
            // The same glyphs as in the Dock.
            const glyph = () => {
                const name = statusGlyph(item.icon_name);
                if (name) item._contents._icon.icon_name = name;
            };
            if (item && item === indicators._network?._wirelessToggle) {
                item.connectObject('notify::icon-name', glyph, item._contents);
                glyph();
            }
            watchAnswer(item);
        }
        system._identitySlot.hide();
        system._actions.x_align = Clutter.ActorAlign.END;
        system._actions.x_expand = true;
        const updateLevels = () => {
            const light = menu.box.has_style_class_name('luma-surface-light') ||
                menu.box.has_style_class_name('luma-surface-glass');
            for (const item of levels) {
                if (light) item.slider.add_style_class_name('lumaui-light-level');
                else item.slider.remove_style_class_name('lumaui-light-level');
                item.slider.queue_repaint();
            }
        };
        menu.box.connect('style-changed', updateLevels);
        updateLevels();
        for (const slot of this._utilitySlots) {
            slot.connectObject('notify::child', () => this._watchUtility(slot), menu.box);
            this._watchUtility(slot);
        }
    }

    _watchUtility(slot) {
        slot._visibleSource?.disconnectObject(slot);
        slot._visibleSource = slot.get_child();
        slot._visibleSource?.connectObject('notify::visible', () => this._packUtilities(),
            'destroy', () => { slot._visibleSource = null; }, slot);
        this._packUtilities();
    }

    _packUtilities() {
        if (!this._utilityRows || this._packingUtilities) return;
        this._packingUtilities = true;
        const visible = this._utilitySlots.filter(slot => slot.get_child()?.visible);
        const columns = columnsFor(this._text ?? 1);
        for (const slot of this._utilitySlots) slot.get_parent()?.remove_child(slot);
        for (const row of this._utilityRows) row.destroy_all_children();
        while (this._utilityRows.length * columns < visible.length)
            this._addRow();
        // Slots sit at the top of their row: the discs line up when a name
        // runs to two lines.
        for (const [index, slot] of visible.entries()) {
            slot.y_align = Clutter.ActorAlign.START;
            this._utilityRows[Math.floor(index / columns)].add_child(slot);
        }
        for (const slot of this._utilitySlots.filter(slot => !visible.includes(slot))) this._utilityParking.add_child(slot);
        for (const [index, row] of this._utilityRows.entries()) {
            row.visible = visible.length > index * columns;
            while (row.visible && row.get_n_children() < columns)
                row.add_child(new St.Widget({x_expand: true}));
        }
        this._tiles.visible = visible.length > 0;
        this._packingUtilities = false;
        this._fit();
    }

    _addRow() {
        const row = new St.BoxLayout({style_class: 'lumaui-toggle-row', x_expand: true});
        row.layout_manager.homogeneous = true;
        this.menu._studioUtilities.insert_child_below(row, this._utilityParking);
        this._utilityRows.push(row);
    }

    // The tiles scroll where they'd push the panel past the screen.
    _scrollTiles(utilities) {
        const {menu} = this;
        const parent = utilities.get_parent();
        const index = parent.get_children().indexOf(utilities);
        parent.remove_child(utilities);
        const page = new TilesPage({orientation: Clutter.Orientation.VERTICAL, x_expand: true});
        page.add_child(utilities);
        utilities.x_expand = true;
        const view = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, x_expand: true});
        view.add_child(page);
        this._tiles = new St.ScrollView({style_class: 'lumaui-tiles', child: view, x_expand: true,
            overlay_scrollbars: true, hscrollbar_policy: St.PolicyType.NEVER,
            vscrollbar_policy: St.PolicyType.AUTOMATIC});
        parent.insert_child_at_index(this._tiles, index);
        menu.connect('open-state-changed', (_menu, open) => { if (open) this._fit(); });
        const text = menu._lumaClockSettings;
        const follow = () => {
            this._text = Math.max(1, text.get_double('text-scaling-factor'));
            this._packUtilities();
            this._fit();
        };
        text.connectObject('changed::text-scaling-factor', follow, menu);
        Main.layoutManager.connectObject('monitors-changed', () => {
            // Another screen, or another size: the Dock moves, so does the place to open from.
            menu.close();
            this._fit();
        }, menu.actor);
        global.display.connectObject('workareas-changed', () => this._fit(), menu.actor);
        this._text = Math.max(1, text.get_double('text-scaling-factor'));
    }

    _fit() {
        const {menu} = this;
        const compact = menu.box.has_style_class_name('lumaui-compact-options');
        const monitor = Main.layoutManager.findMonitorForActor(menu.sourceActor) ?? Main.layoutManager.primaryMonitor;
        if (!monitor || !this._tiles || !menu.box.get_stage())
            return;
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        const area = Main.layoutManager.getWorkAreaForMonitor(monitor.index);
        if (compact) {
            this._tiles.set_style(null);
            return;
        }
        if (this._text > 1) menu.box.add_style_class_name('lumaui-larger-text');
        else menu.box.remove_style_class_name('lumaui-larger-text');
        menu._lumaDate.visible = this._text < 1.4;
        // The panel widens with larger text; touch and phone sheets set their own.
        if (!menu.box.has_style_class_name('lumaui-touch-options'))
            menu.box.set_style(this._text > 1 ? `width: ${Math.min(Math.round(PANEL_WIDTH * Math.min(this._text, 1.5)), Math.floor(area.width / scale) - 40)}px;` : null);
        this._tiles.set_style(null);
        const main = menu._mainPage;
        const [, natural] = main.get_preferred_height(-1);
        const [, tiles] = this._tiles.get_preferred_height(-1);
        const room = area.height - PANEL_MARGIN * scale - (menu.box.get_theme_node().get_vertical_padding()) - (natural - tiles);
        if (tiles > room)
            this._tiles.set_style(`max-height: ${Math.max(80, Math.floor(room / scale))}px;`);
    }

    _fillLevel(item) {
        item._filled = true;
        item._levelHeader.hide();
        const track = new St.Widget({style_class: 'lumaui-level-track',
            layout_manager: new Clutter.BinLayout(), x_expand: true, y_align: Clutter.ActorAlign.CENTER});
        const bin = item.slider.get_parent();
        move(bin, track);
        bin.y_align = Clutter.ActorAlign.FILL;
        bin.y_expand = true;
        item.slider.y_expand = true;
        item.slider.add_style_class_name('lumaui-filled-slider');
        const foreground = new St.BoxLayout({style_class: 'lumaui-level-foreground',
            reactive: false, x_expand: true, y_expand: true});
        track.add_child(foreground);
        move(item._iconButton, foreground);
        item._iconButton.reactive = false;
        item._iconButton.can_focus = false;
        foreground.add_child(new St.Widget({x_expand: true}));
        move(item._valueLabel, foreground);
        item._valueLabel.y_align = Clutter.ActorAlign.CENTER;
        item.child.insert_child_at_index(track, 0);
        item.add_style_class_name('lumaui-filled-level');
    }

    _put(item, index) {
        if (!item) return;
        item.get_parent()?.remove_child(item);
        this._secondarySlots[index].set_child(item);
        roundControl(item);
    }

    // An item the surface places itself still owns a native menu. The
    // surface, not the item's menu manager, shows a page: the sheet has to
    // move into the surface's page stack and announce its opens, exactly as
    // QuickSettingsMenu.addItem() does for a grid item. Otherwise the
    // disclosure opens a sheet nothing parents and the click goes nowhere.
    _adoptStudioSheet(item) {
        if (!item?.menu) return;
        const menu = this.menu;
        item._menuManager?.removeMenu(item.menu);
        item.menu._studioPage = true;
        item.menu.box.add_style_class_name('luma-options-detail');
        item.menu._materialBinding?.setEnabled(false);
        const sheet = item.menu.actor;
        sheet.clear_constraints();
        menu._pages.add_child(sheet);
        sheet.hide();
        item.menu._titleRow?.hide();
        item.menu.connect('open-state-changed', (_m, open) => menu._showStudioPage(item, open));
        item.connect('destroy', () => {
            if (menu._activeMenu === item.menu) menu._activeMenu = null;
        });
    }

    // A toggle from outside the core set (Nearby, Hop's Devices): a round
    // control in a slot of its own, packed with the rest from the left.
    // Footer controls (the Experience picker) are never adopted.
    adoptToggle(item) {
        if (!item || item._lumaSurfaceSlot || item._lumaFooterControl || item === this._modePicker) return;
        item.get_parent()?.remove_child(item);
        const slot = new St.Bin({x_expand: true});
        item._lumaSurfaceSlot = slot;
        slot.set_child(item);
        roundControl(item);
        this._utilitySlots.push(slot);
        this._utilityParking.add_child(slot);
        slot.connectObject('notify::child', () => this._watchUtility(slot), this.menu.box);
        this._watchUtility(slot);
    }

    adoptTiling(item) {
        const wrapper = item._lumaStudioRow;
        const wrapped = !!(wrapper && item.get_parent() === wrapper);
        if (wrapped)
            wrapper.get_parent()?.remove_child(wrapper);
        if (this._secondarySlots[1].get_child()?.visible) {
            // The free secondary slot holds a visible Torch: Tiling packs
            // with the other adopted controls instead of displacing it.
            // Without a torch LED the hidden toggle gives the slot back.
            const slot = new St.Bin({x_expand: true});
            item._lumaSurfaceSlot = slot;
            slot.set_child(wrapped ? wrapper : item);
            this._utilitySlots.push(slot);
            this._utilityParking.add_child(slot);
            slot.connectObject('notify::child', () => this._watchUtility(slot), this.menu.box);
            this._watchUtility(slot);
        } else if (wrapped) {
            this._secondarySlots[1].set_child(wrapper);
        } else {
            this._put(item, 1);
        }
        roundControl(item);
        item.iconName = 'lumaui-columns-2-symbolic';
        item.menu._studioTitle = _('Window layouts');
        // The page's header switch turns tiling on and off, as on Wi-Fi's page.
        item.menu._studioRadio = item;
        // The native item owns its menu and tears itself down. A fixed shared
        // slot survives removal; no wrapper destroys the child recursively.
    }

    // Return an adopted item's grid slot: the slot is dropped from the grid
    // and the item loses its round-control look.
    _releaseSlot(item) {
        const slot = item._lumaSurfaceSlot;
        if (!slot) return;
        delete item._lumaSurfaceSlot;
        this._utilitySlots = this._utilitySlots.filter(other => other !== slot);
        slot.disconnectObject(this.menu.box);
        slot._visibleSource?.disconnectObject(slot);
        slot._visibleSource = null;
        if (item.get_parent() === slot) slot.remove_child(item);
        slot.destroy();
        rowControl(item);
        this._packUtilities();
    }

    setModePicker(item) {
        this._modePicker = item;
        item._lumaFooterControl = true;
        this._releaseSlot(item);
        item.get_parent()?.remove_child(item);
        this._footer.child.insert_child_at_index(item, 0);
        item.x_expand = false;
        item._contents.x_expand = false;
        item.x_align = Clutter.ActorAlign.START;
        item.add_style_class_name('lumaui-mode-picker');
        item.add_style_class_name('lumaui-footer-mode');
        item._menuButton.show();
        const copy = item._contents._title.get_parent();
        copy.orientation = Clutter.Orientation.HORIZONTAL;
        copy.set_style('spacing: 8px;');
    }
}
