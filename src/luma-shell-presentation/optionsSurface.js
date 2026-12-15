// SPDX-License-Identifier: GPL-2.0-or-later
// LumaUI presentation of the native Quick Options controls. No device models,
// settings proxies, audio mixers or notification stores are created here.
import Clutter from 'gi://Clutter';
import GObject from 'gi://GObject';
import Pango from 'gi://Pango';
import St from 'gi://St';
import {QuickToggle} from 'resource:///org/gnome/shell/ui/quickSettings.js';
import {gettext as _} from 'gettext';
import {shellMaterial} from './materialTokens.js';

function move(actor, parent) {
    actor.get_parent()?.remove_child(actor);
    parent.add_child(actor);
}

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
    button._title.clutter_text.ellipsize = Pango.EllipsizeMode.NONE;
    button._title.clutter_text.line_wrap = true;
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
    label.clutter_text.ellipsize = Pango.EllipsizeMode.NONE;
    label.clutter_text.line_wrap = true;
    const row = new St.BoxLayout({style_class: 'lumaui-round-disclosure-row', x_align: Clutter.ActorAlign.CENTER});
    row.add_child(label);
    row.add_child(new St.Icon({style_class: 'lumaui-round-disclosure-icon',
        icon_name: 'lumaui-chevron-right-symbolic', y_align: Clutter.ActorAlign.CENTER}));
    const disclosure = new St.Button({style_class: 'lumaui-round-disclosure', child: row,
        can_focus: true, x_expand: true, x_align: Clutter.ActorAlign.FILL});
    disclosure.connect('clicked', () => {
        if (item.menu.isOpen) item.menu.close();
        else item.menu.open();
    });
    const copy = button._title.get_parent();
    const sync = () => {
        label.text = item.title ?? '';
        disclosure.accessible_name = item.menuButtonAccessibleName || label.text;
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
        for (const slot of this._utilitySlots) slot.get_parent()?.remove_child(slot);
        for (const row of this._utilityRows) row.destroy_all_children();
        // Slots sit at the top of their row: the discs line up when a name
        // runs to two lines.
        for (const [index, slot] of visible.entries()) {
            slot.y_align = Clutter.ActorAlign.START;
            this._utilityRows[Math.floor(index / 4)].add_child(slot);
        }
        for (const slot of this._utilitySlots.filter(slot => !visible.includes(slot))) this._utilityParking.add_child(slot);
        for (const [index, row] of this._utilityRows.entries()) {
            row.visible = visible.length > index * 4;
            while (row.visible && row.get_n_children() < 4)
                row.add_child(new St.Widget({x_expand: true}));
        }
        this._packingUtilities = false;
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
        if (this._utilitySlots.length > this._utilityRows.length * 4) {
            const row = new St.BoxLayout({style_class: 'lumaui-toggle-row', x_expand: true});
            row.layout_manager.homogeneous = true;
            this.menu._studioUtilities.insert_child_below(row, this._utilityParking);
            this._utilityRows.push(row);
        }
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
            if (this._utilitySlots.length > this._utilityRows.length * 4) {
                const row = new St.BoxLayout({style_class: 'lumaui-toggle-row', x_expand: true});
                row.layout_manager.homogeneous = true;
                this.menu._studioUtilities.insert_child_below(row, this._utilityParking);
                this._utilityRows.push(row);
            }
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
