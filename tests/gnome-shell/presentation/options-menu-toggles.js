// SPDX-License-Identifier: Apache-2.0
// Quick Options: a round control hides the native chevron key, so a menu
// toggle (Tiling, Power Mode) needs another way into its menu. roundControl
// gives it its name and a chevron under the disc as one button that opens
// the menu; the disc keeps switching. This runs OptionsSurface's round-control
// paths (_put, adoptToggle, adoptTiling, setModePicker) on stand-in actors.
// Run: gjs -m options-menu-toggles.js (node options-menu-toggles.js works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const files = gjs ? (await import('gi://GLib')).default : await import('node:fs');
const read = path => {
    if (!gjs) return files.readFileSync(new URL(`../../../src/luma-shell-presentation/${path}`, import.meta.url), 'utf8');
    const here = files.path_get_dirname(files.filename_from_uri(import.meta.url)[0]);
    const file = files.build_filenamev([here, '..', '..', '..', 'src', 'luma-shell-presentation', path]);
    return new TextDecoder().decode(files.file_get_contents(file)[1]);
};
const fail = message => { throw new Error(message); };
const assert = {
    ok: (value, message) => value || fail(message ?? 'expected a true value'),
    equal: (actual, expected, message) => actual === expected ||
        fail(`${message ?? 'equal'}: ${actual} !== ${expected}`),
};

class Actor {
    constructor(params = {}) {
        this.children = [];
        this.classes = new Set((params.style_class ?? '').split(' ').filter(Boolean));
        this.visible = params.visible ?? true;
        this.x_expand = params.x_expand ?? false;
        this.x_align = 0;
        this.orientation = params.orientation ?? 0;
        this.layout_manager = {};
        this.signals = [];
        this.destroyed = false;
        this.clutter_text = {ellipsize: 0, line_wrap: false};
        for (const [key, value] of Object.entries(params))
            if (key !== 'style_class' && key !== 'child') this[key] = value;
        if (params.child) this.set_child(params.child);
    }
    get_parent() { return this.parent ?? null; }
    get_children() { return [...this.children]; }
    get_n_children() { return this.children.length; }
    add_child(child) { child.get_parent()?.remove_child(child); child.parent = this; this.children.push(child); }
    insert_child_at_index(child, index) { this.add_child(child); this.children.splice(this.children.indexOf(child), 1); this.children.splice(index, 0, child); }
    insert_child_below(child, sibling) { this.insert_child_at_index(child, Math.max(0, this.children.indexOf(sibling))); }
    remove_child(child) { this.children = this.children.filter(c => c !== child); child.parent = null; this._childRemoved?.(child); }
    destroy_all_children() { for (const child of this.get_children()) { this.remove_child(child); child.destroy(); } }
    destroy() { this.get_parent()?.remove_child(this); this.destroyed = true; this.emit('destroy'); }
    add_style_class_name(name) { this.classes.add(name); }
    remove_style_class_name(name) { this.classes.delete(name); }
    has_style_class_name(name) { return this.classes.has(name); }
    remove_effect_by_name() {}
    show() { this.visible = true; }
    hide() { this.visible = false; }
    set_style(style) { this.style = style; }
    set_child(child) { if (this.child) this.remove_child(this.child); this.child = child ?? null; if (child) this.add_child(child); }
    get_child() { return this.child ?? null; }
    _childRemoved(child) { if (this.child === child) this.child = null; }
    connect(signal, handler) { this.signals.push({signal, handler, owner: null}); }
    connectObject(...args) {
        const owner = args.length % 2 ? args.pop() : null;
        for (let i = 0; i < args.length; i += 2) this.signals.push({signal: args[i], handler: args[i + 1], owner});
    }
    disconnectObject(owner) { this.signals = this.signals.filter(s => s.owner !== owner); }
    emit(signal, ...args) { for (const s of this.signals.filter(s => s.signal === signal)) s.handler(this, ...args); }
    set(prop, value) { this[prop] = value; this.emit(`notify::${prop.replace(/[A-Z]/g, c => `-${c.toLowerCase()}`)}`); }
}
const ActorAlign = {FILL: 0, START: 1, CENTER: 2};
const Orientation = {HORIZONTAL: 0, VERTICAL: 1};
const stubs = {
    Clutter: {ActorAlign, Orientation, OffscreenRedirect: {}},
    St: {Bin: Actor, BoxLayout: Actor, Widget: Actor, Button: Actor, Label: Actor, Icon: Actor},
    Pango: {EllipsizeMode: {NONE: 0, END: 3}},
    GObject: {}, QuickToggle: Actor, _: s => s, shellMaterial: {},
};
const source = read('optionsSurface.js')
    .replace(/^import .*$/gm, '')
    .replace('export class OptionsSurface', 'class OptionsSurface');
const OptionsSurface = new Function(...Object.keys(stubs), `${source}\nreturn OptionsSurface;`)(...Object.values(stubs));

// A QuickMenuToggle as quickSettings.js builds it: _box holds the switch
// (_contents: icon and a title column), a separator and the chevron key.
function menuToggle(title, {menuEnabled = true} = {}) {
    const item = new Actor({style_class: 'quick-toggle-has-menu'});
    item.title = title;
    item.menuEnabled = menuEnabled;
    item.checked = false;
    const contents = new Actor();
    contents._box = new Actor();
    contents._icon = new Actor();
    const copy = new Actor({x_expand: true});
    contents._title = new Actor();
    copy.add_child(contents._title);
    contents._box.add_child(contents._icon);
    contents._box.add_child(copy);
    contents.setPill = () => {};
    item._box = new Actor();
    item._box.add_child(contents);
    item._contents = contents;
    item._menuButton = new Actor();
    item._box.add_child(item._menuButton);
    item.menu = {isOpen: false, opened: 0, open() { this.isOpen = true; this.opened++; }, close() { this.isOpen = false; }};
    return item;
}
function plainToggle(title) {
    const item = menuToggle(title);
    delete item._menuButton;
    delete item.menu;
    return item;
}
function surface() {
    const self = Object.create(OptionsSurface.prototype);
    self.menu = {box: new Actor(), _studioUtilities: new Actor()};
    self._footer = new Actor();
    self._footer.set_child(new Actor());
    self._utilityRows = [new Actor(), new Actor(), new Actor()];
    for (const row of self._utilityRows) self.menu._studioUtilities.add_child(row);
    self._utilityParking = new Actor({visible: false});
    self.menu._studioUtilities.add_child(self._utilityParking);
    self._secondarySlots = Array.from({length: 5}, () => new Actor());
    self._utilitySlots = [...self._secondarySlots];
    return self;
}
const copyOf = item => item._contents._title.get_parent();
const click = actor => actor.emit('clicked', 1);

// Tiling: round, the chevron key hidden, the name-and-chevron opens the menu.
{
    const self = surface();
    const tiling = menuToggle('Tiling');
    tiling.constructor = {name: 'TilingToggle'};
    self.adoptTiling(tiling);
    assert.ok(tiling.has_style_class_name('lumaui-round-toggle'), 'Tiling is a round control');
    assert.equal(tiling._menuButton.visible, false, 'the native chevron key stays hidden');
    const disclosure = tiling._lumaDisclosure;
    assert.ok(disclosure && disclosure.get_parent() === tiling._box, 'a disclosure sits in the toggle');
    assert.ok(disclosure.visible, 'the disclosure shows while the menu is enabled');
    assert.equal(copyOf(tiling).visible, false, 'the disclosure stands in for the name');
    assert.equal(tiling._box.orientation, Orientation.VERTICAL, 'the disclosure sits under the disc');
    assert.ok(disclosure.has_style_class_name('lumaui-round-disclosure'));
    const [label, glyph] = disclosure.get_child().get_children();
    assert.equal(label.text, 'Tiling', 'the disclosure names the control');
    assert.ok(label.has_style_class_name('quick-toggle-title'), 'the name keeps the title style');
    assert.equal(glyph.icon_name, 'lumaui-chevron-right-symbolic', 'a chevron says it opens a menu');
    assert.equal(disclosure.accessible_name, 'Tiling');
    click(disclosure);
    assert.ok(tiling.menu.isOpen && tiling.menu.opened === 1, 'a click on the disclosure opens the menu');
    click(disclosure);
    assert.equal(tiling.menu.isOpen, false, 'a second click closes it');
    assert.equal(tiling.checked, false, 'opening the menu does not switch tiling');
    assert.equal(tiling.menu._studioRadio, tiling, "the page's header switch drives tiling");
    tiling.set('title', 'Tiles');
    assert.equal(label.text, 'Tiles', 'the name follows the title');
    tiling.set('menuEnabled', false);
    assert.ok(!disclosure.visible && copyOf(tiling).visible, 'no menu: the plain name again');
    tiling.set('menuEnabled', true);
    assert.ok(disclosure.visible && !copyOf(tiling).visible, 'menu back: the disclosure again');
    self.adoptTiling(tiling);
    assert.equal(tiling._box.get_children().filter(c => c.has_style_class_name('lumaui-round-disclosure')).length, 1,
        'adopting twice adds one disclosure');
}

// Every round slot: a menu toggle gets the disclosure, a plain switch none.
{
    const self = surface();
    const power = menuToggle('Power Mode');
    self._put(power, 0);
    assert.ok(power._lumaDisclosure?.visible, 'a core menu toggle (Power Mode) gets the disclosure');
    const airplane = plainToggle('Airplane Mode');
    self._put(airplane, 1);
    assert.equal(airplane._lumaDisclosure, undefined, 'a plain switch has no disclosure');
    assert.ok(copyOf(airplane).visible, 'a plain switch keeps its name');
    const cast = menuToggle('Cast Screen', {menuEnabled: false});
    self._put(cast, 2);
    assert.ok(!cast._lumaDisclosure.visible && copyOf(cast).visible, 'a menu toggle without a menu shows its name');
    const nearby = menuToggle('Nearby');
    self._utilityRows.forEach(row => row.destroy_all_children());
    self.adoptToggle(nearby);
    assert.ok(nearby._lumaDisclosure?.visible, 'a late menu toggle (Nearby) gets the disclosure');
    assert.ok(self._utilitySlots.filter(slot => slot.get_child()?.visible).every(slot =>
        slot.y_align === ActorAlign.START), 'packed slots sit at the top of their row');
}

// The Experience picker, adopted by an older caller, is footer text again:
// the disclosure goes and its own chevron key comes back.
{
    const self = surface();
    const picker = menuToggle('Desktop');
    self.adoptToggle(picker);
    assert.ok(picker._lumaDisclosure, 'adopted as a round control first');
    self.setModePicker(picker);
    assert.equal(picker._lumaDisclosure, undefined, 'the footer picker has no disclosure');
    assert.equal(picker._box.orientation, Orientation.HORIZONTAL, 'icon, name and chevron key in a row');
    assert.ok(copyOf(picker).visible && picker._menuButton.visible, 'its name and chevron key show');
    assert.equal(picker._box.get_children().filter(c => c.has_style_class_name('lumaui-round-disclosure')).length, 0);
}
console.log('PASS round menu toggles open their menus from the name and chevron; plain switches and the picker unchanged');
