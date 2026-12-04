// SPDX-License-Identifier: Apache-2.0
// Quick Options: the Experience picker is footer text, never a round control
// of the surface's grid. quickSettings.js addItem adopts every late
// QuickToggle/QuickMenuToggle (adoptToggle); presentation.js adds the picker
// through addItem for its detail page and then calls setModePicker. This runs
// OptionsSurface's adoptToggle/setModePicker on stand-in actors.
// Run: gjs -m options-mode-picker.js (node options-mode-picker.js works too).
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
        fail(`${message ?? 'equal'}: ${actual?.constructor?.name ?? actual} !== ${expected}`),
};

class Actor {
    constructor(params = {}) {
        this.children = [];
        this.classes = new Set((params.style_class ?? '').split(' ').filter(Boolean));
        this.visible = params.visible ?? true;
        this.x_expand = params.x_expand ?? false;
        this.x_align = 0;
        this.orientation = 0;
        this.layout_manager = {};
        this.handlers = [];
        this.destroyed = false;
    }
    get_parent() { return this.parent ?? null; }
    get_children() { return [...this.children]; }
    get_n_children() { return this.children.length; }
    add_child(child) { child.get_parent()?.remove_child(child); child.parent = this; this.children.push(child); }
    insert_child_at_index(child, index) { this.add_child(child); this.children.splice(this.children.indexOf(child), 1); this.children.splice(index, 0, child); }
    insert_child_below(child, sibling) { this.insert_child_at_index(child, Math.max(0, this.children.indexOf(sibling))); }
    remove_child(child) { this.children = this.children.filter(c => c !== child); child.parent = null; this._childRemoved?.(child); }
    destroy_all_children() { for (const child of this.get_children()) { this.remove_child(child); child.destroy(); } }
    destroy() { this.get_parent()?.remove_child(this); this.destroyed = true; }
    add_style_class_name(name) { this.classes.add(name); }
    remove_style_class_name(name) { this.classes.delete(name); }
    has_style_class_name(name) { return this.classes.has(name); }
    remove_effect_by_name() {}
    show() { this.visible = true; }
    hide() { this.visible = false; }
    set_style(style) { this.style = style; }
    connectObject(...args) { this.handlers.push(args.at(-1)); }
    disconnectObject(owner) { this.handlers = this.handlers.filter(h => h !== owner); }
}
class Bin extends Actor {
    set_child(child) { if (this.child) this.remove_child(this.child); this.child = child ?? null; if (child) this.add_child(child); this._watch?.(); }
    get_child() { return this.child ?? null; }
    _childRemoved(child) { if (this.child === child) this.child = null; }
}
const ActorAlign = {FILL: 0, START: 1, CENTER: 2};
const Orientation = {HORIZONTAL: 0, VERTICAL: 1};
const stubs = {
    Clutter: {ActorAlign, Orientation, OffscreenRedirect: {}},
    St: {Bin, BoxLayout: Actor, Widget: Actor, Button: Actor},
    Pango: {EllipsizeMode: {NONE: 0, END: 3}},
    GObject: {}, QuickToggle: Actor, _: s => s, shellMaterial: {},
};
const source = read('optionsSurface.js')
    .replace(/^import .*$/gm, '')
    .replace('export class OptionsSurface', 'class OptionsSurface');
const OptionsSurface = new Function(...Object.keys(stubs), `${source}\nreturn OptionsSurface;`)(...Object.values(stubs));

function toggle(title) {
    const item = new Actor({style_class: 'quick-toggle-has-menu'});
    item.title = title;
    const contents = new Actor();
    contents._box = new Actor({x_expand: true});
    contents._icon = new Actor();
    const copy = new Actor({x_expand: true});
    contents._title = new Actor();
    contents._title.clutter_text = {ellipsize: 3, line_wrap: false};
    copy.add_child(contents._title);
    contents._box.add_child(contents._icon);
    contents._box.add_child(copy);
    contents.setPill = () => {};
    item._contents = contents;
    item._menuButton = new Actor();
    return item;
}
function surface() {
    const self = Object.create(OptionsSurface.prototype);
    self.menu = {box: new Actor(), _studioUtilities: new Actor()};
    self._footer = new Bin();
    self._footer.set_child(new Actor());
    self._utilityRows = [new Actor(), new Actor(), new Actor()];
    for (const row of self._utilityRows) self.menu._studioUtilities.add_child(row);
    self._utilityParking = new Actor({visible: false});
    self.menu._studioUtilities.add_child(self._utilityParking);
    self._utilitySlots = ['Do Not Disturb', 'Dark Style'].map(title => {
        const slot = new Bin({x_expand: true});
        slot.set_child(toggle(title));
        return slot;
    });
    self._packUtilities();
    return self;
}
const gridItems = self => self._utilitySlots.map(slot => slot.get_child());
const isRow = item => item._contents._box.orientation === Orientation.HORIZONTAL &&
    item._contents._title.clutter_text.line_wrap === false &&
    !item.has_style_class_name('lumaui-round-toggle');
const inFooter = (self, item) => item.get_parent() === self._footer.get_child();

// The presentation marks the picker before addItem: it is never adopted.
{
    const self = surface();
    const picker = toggle('Desktop');
    picker._lumaFooterControl = true;
    self.adoptToggle(picker);
    assert.equal(picker._lumaSurfaceSlot, undefined, 'a footer control gets no grid slot');
    assert.equal(self._utilitySlots.length, 2, 'the grid keeps its own slots');
    self.setModePicker(picker);
    assert.ok(inFooter(self, picker), 'the picker sits in the footer');
    assert.ok(isRow(picker), 'the picker keeps its row of icon and title');
    assert.ok(picker.has_style_class_name('lumaui-footer-mode'), 'footer styling');
}

// An item already adopted (an older caller): setModePicker returns its slot.
{
    const self = surface();
    const picker = toggle('Desktop');
    self.adoptToggle(picker);
    assert.ok(picker.has_style_class_name('lumaui-round-toggle'), 'an unmarked late toggle is adopted');
    assert.equal(self._utilitySlots.length, 3);
    self.setModePicker(picker);
    assert.ok(inFooter(self, picker), 'the picker moves to the footer');
    assert.ok(isRow(picker), 'the round-control look is undone');
    assert.equal(picker._lumaSurfaceSlot, undefined, 'the slot link is dropped');
    assert.equal(self._utilitySlots.length, 2, 'the adopted slot leaves the grid');
    assert.ok(self._utilitySlots.every(slot => slot.get_child()), 'no empty slot remains');
    assert.ok(!gridItems(self).includes(picker), 'the picker is not in the grid');
    // A later addItem of the same picker (provider restart) is ignored.
    self.adoptToggle(picker);
    assert.ok(inFooter(self, picker) && self._utilitySlots.length === 2, 'the picker is not re-adopted');
}

// Other late toggles (Nearby, Hop's Devices) still become round controls.
{
    const self = surface();
    const nearby = toggle('Nearby');
    self.adoptToggle(nearby);
    assert.ok(nearby.has_style_class_name('lumaui-round-toggle') && gridItems(self).includes(nearby),
        'a late switch is a round control in the grid');
}

// presentation.js marks the picker before it reaches addItem.
{
    const presentation = read('presentation.js');
    const mark = presentation.indexOf('this._options._lumaFooterControl = true');
    const add = presentation.indexOf('menu.addItem(this._options');
    assert.ok(mark >= 0 && add > mark, 'the picker is marked as a footer control before addItem');
}
console.log('PASS Experience picker stays footer text; adopted slot released; late switches still round');
