// SPDX-License-Identifier: Apache-2.0
// ADR-058 app drawer rules: menu normalising (org.gtk.Menus and DBusMenu),
// search, the drawer's lines, the chip's pull zone and the handheld settings
// save/restore. Run: node tests/gnome-shell/app-menus/model.js
import assert from 'node:assert/strict';
import {appFormat, cleanLabel, closesDrawer, dbusmenuAccel, drawerSubtitle, drawerWidth,
    enterHandheldOverrides, fromDbusmenu, fromGtkMenu, gtkAccel, leaveHandheldOverrides, MENUBAR_OVERRIDE, NO_OVERRIDE,
    noMenuLine, nodeAt, pickSource, searchMenus, trimSeparators} from '../../../src/luma-shell-presentation/appMenuModel.js';
import {statusPullZone} from '../../../src/luma-shell-presentation/layout.js';

let count = 0;
const ok = (name, fn) => { fn(); count++; console.log(`PASS ${name}`); };

ok('labels: mnemonics stripped, one line', () => {
    assert.equal(cleanLabel('_Edit'), 'Edit');
    assert.equal(cleanLabel('Save __As'), 'Save _As');
    assert.equal(cleanLabel('  Two\nlines\t here '), 'Two lines here');
    assert.equal(cleanLabel(null), '');
});

ok('accelerators as the app gives them', () => {
    assert.equal(gtkAccel('<Primary>z'), 'Ctrl+Z');
    assert.equal(gtkAccel('<Primary><Shift>z'), 'Shift+Ctrl+Z');
    assert.equal(gtkAccel('<Control><Alt>v'), 'Ctrl+Alt+V');
    assert.equal(gtkAccel('<Primary>comma'), 'Ctrl+,');
    assert.equal(gtkAccel('F11'), 'F11');
    assert.equal(gtkAccel('Delete'), 'Delete');
    assert.equal(gtkAccel(''), '');
    assert.equal(dbusmenuAccel([['Control', 'z']]), 'Ctrl+Z');
    assert.equal(dbusmenuAccel([['Control', 'Shift', 'Z']]), 'Shift+Ctrl+Z');
    assert.equal(dbusmenuAccel([['Control', 'Alt', 'v'], ['Control', 'x']]), 'Ctrl+Alt+V');
    assert.equal(dbusmenuAccel([]), '');
});

const actions = {
    'win.undo': {enabled: true}, 'win.redo': {enabled: false}, 'app.quit': {enabled: true},
    'win.snap': {enabled: true, state: true}, 'win.zoom': {enabled: true, state: 'fit'},
};
const info = name => actions[name] ?? null;
const gtk = [
    {label: '_File', submenu: [
        {section: [{label: '_New', action: 'app.new', accel: '<Primary>n', hiddenWhen: 'action-missing'}]},
        {section: [{label: '_Quit', action: 'app.quit', accel: '<Primary>q'}]},
    ]},
    {label: '_Edit', submenu: [
        {section: [{label: '_Undo', action: 'win.undo', accel: '<Primary>z'},
            {label: '_Redo', action: 'win.redo', accel: '<Primary><Shift>z'}]},
        {section: []},
        {section: [{label: 'Snap to grid', action: 'win.snap'},
            {label: 'Fit', action: 'win.zoom', target: 'fit'}, {label: 'Fill', action: 'win.zoom', target: 'fill'},
            {label: 'Transform', submenu: [{label: 'Rotate', action: 'win.undo'}]}]},
    ]},
    {label: 'Hidden', submenu: [{label: 'x', action: 'win.redo', hiddenWhen: 'action-disabled'}]},
];

ok('GTK menus: sections, toggles, radios, disabled, hidden-when', () => {
    const tree = fromGtkMenu(gtk, info);
    assert.deepEqual(tree.map(n => n.label), ['File', 'Edit', 'Hidden']);
    assert.deepEqual(tree[0].children.map(n => n.label), ['Quit'], 'missing action hidden; empty section dropped');
    const edit = tree[1].children;
    assert.deepEqual(edit.map(n => n.separator ? '-' : n.label), ['Undo', 'Redo', '-', 'Snap to grid', 'Fit', 'Fill', 'Transform']);
    assert.equal(edit[0].accel, 'Ctrl+Z');
    assert.equal(edit[1].enabled, false);
    assert.deepEqual([edit[3].toggle, edit[3].on], ['check', true]);
    assert.deepEqual([edit[4].toggle, edit[4].on, edit[5].on], ['radio', true, false]);
    assert.deepEqual(edit[4].ref, {action: 'win.zoom', target: 'fit'});
    assert.equal(tree[2].enabled, false, 'a submenu with nothing left is disabled');
    assert.equal(closesDrawer(edit[3]), false, 'toggles flip in place');
    assert.equal(closesDrawer(edit[0]), true);
});

ok('DBusMenu layout: submenus, separators, toggles, invisible items, shortcuts', () => {
    const layout = [0, {}, [
        [1, {label: '&File'.replace('&', '_'), 'children-display': 'submenu'}, [
            [2, {label: '_Open…', shortcut: [['Control', 'o']]}, []],
            [3, {type: 'separator'}, []],
            [4, {label: 'Recent', visible: false}, []],
            [5, {type: 'separator'}, []],
        ]],
        [6, {label: 'View', 'children-display': 'submenu'}, [
            [7, {label: 'Grid', 'toggle-type': 'checkmark', 'toggle-state': 1}, []],
            [8, {label: 'Small', 'toggle-type': 'radio', 'toggle-state': 0, enabled: false}, []],
        ]],
    ]];
    const tree = fromDbusmenu(layout);
    assert.deepEqual(tree.map(n => n.label), ['File', 'View']);
    assert.deepEqual(tree[0].children.map(n => n.label), ['Open…'], 'trailing separators and invisible items go');
    assert.equal(tree[0].children[0].accel, 'Ctrl+O');
    assert.deepEqual(tree[0].children[0].ref, {id: 2});
    assert.deepEqual([tree[1].children[0].toggle, tree[1].children[0].on], ['check', true]);
    assert.deepEqual([tree[1].children[1].toggle, tree[1].children[1].enabled], ['radio', false]);
    assert.deepEqual(fromDbusmenu(null), []);
});

ok('search covers every level and shows the path', () => {
    const tree = fromGtkMenu(gtk, info);
    const hits = searchMenus(tree, 'rot');
    assert.equal(hits.length, 1);
    assert.equal(hits[0].node.label, 'Rotate');
    assert.equal(hits[0].path, 'Edit › Transform');
    assert.deepEqual(searchMenus(tree, 'f').map(h => h.node.label), ['Fit', 'Fill']);
    assert.deepEqual(searchMenus(tree, '  '), []);
    assert.equal(nodeAt(tree, ['Edit', 'Transform']).children[0].label, 'Rotate');
    assert.equal(nodeAt(tree, ['Edit', 'Gone']), null);
});

ok('separators are never first, last or doubled', () => {
    const s = {separator: true}, a = {label: 'a'};
    assert.deepEqual(trimSeparators([s, a, s, s, a, s]), [a, s, a]);
});

ok('drawer lines and widths', () => {
    assert.equal(noMenuLine('Bookshelf', 'right'), 'Bookshelf keeps its menu in its own window, at the top right.');
    assert.equal(noMenuLine('Bookshelf', 'left'), 'Bookshelf keeps its menu in its own window, at the top left.');
    assert.equal(noMenuLine('Bookshelf'), 'Bookshelf keeps its menu in its own window.');
    assert.equal(drawerSubtitle('Flatpak', true), 'Flatpak · its menus, from the app');
    assert.equal(drawerSubtitle('Flatpak', false), 'Flatpak');
    assert.equal(drawerSubtitle(null, true), 'Its menus, from the app');
    assert.equal(appFormat({'X-Flatpak': 'org.example.App'}), 'Flatpak');
    assert.equal(appFormat({}), null);
    assert.equal(drawerWidth('mobile', 390), 320);
    assert.equal(drawerWidth('mobile', 360), 308);
    assert.equal(drawerWidth('tablet', 1280), 360);
});

ok('menu source preference: GTK menubar, app menu, then DBusMenu', () => {
    assert.deepEqual(pickSource({gtkName: ':1.4', menubar: '/m', appMenu: '/a'}), {kind: 'gtk', name: ':1.4', path: '/m'});
    assert.deepEqual(pickSource({gtkName: ':1.4', appMenu: '/a'}), {kind: 'gtk', name: ':1.4', path: '/a'});
    assert.deepEqual(pickSource({gtkName: ':1.4', dbusName: ':1.9', dbusPath: '/MenuBar/1'}),
        {kind: 'dbusmenu', name: ':1.9', path: '/MenuBar/1'});
    assert.equal(pickSource({dbusName: ':1.9', dbusPath: '/'}), null);
    assert.equal(pickSource({}), null);
});

ok('the chip zone comes first; the rest of the top edge stays Now', () => {
    for (const scale of [1, 2]) {
        const status = {x: 0, y: 0, width: 1280 * scale, height: 44 * scale};
        const app = {x: 80 * scale, y: 7 * scale, width: 110 * scale, height: 30 * scale};
        const right = {x: 1180 * scale, y: 0, width: 100 * scale, height: 44 * scale};
        const clock = {x: 24 * scale, y: 0, width: 44 * scale, height: 44 * scale};
        const pick = x => statusPullZone(x * scale, 40 * scale, {status, clock, right, app, scale});
        assert.equal(pick(73), 'app', '8 px before the chip');
        assert.equal(pick(198), 'app', '8 px after the chip');
        assert.equal(pick(199), null);
        assert.equal(pick(40), 'options', 'the clock keeps its pull');
        assert.equal(pick(1200), 'options');
        assert.equal(statusPullZone(100 * scale, 50 * scale, {status, right, app, scale}), null, 'below the bar');
        assert.equal(statusPullZone(100 * scale, 10 * scale, {status, right, app: {...app, width: 0}, scale}), null,
            'a hidden chip has no zone');
    }
});

ok('X11 menubar override: save once, apply, restore (crash-safe)', () => {
    const other = {'Gtk/Other': 2};
    const enter = enterHandheldOverrides(null, other);
    assert.deepEqual(enter, {saved: NO_OVERRIDE, overrides: {'Gtk/Other': 2, [MENUBAR_OVERRIDE]: 1}});
    // A second entry (a crash, then a start in Tablet) keeps the first save.
    const again = enterHandheldOverrides(enter.saved, enter.overrides);
    assert.equal(again.saved, NO_OVERRIDE);
    assert.deepEqual(leaveHandheldOverrides(again.saved, again.overrides), other);
    // An override the person had is put back.
    const had = enterHandheldOverrides(null, {[MENUBAR_OVERRIDE]: 0});
    assert.equal(had.saved, 0);
    assert.deepEqual(leaveHandheldOverrides(had.saved, had.overrides), {[MENUBAR_OVERRIDE]: 0});
    assert.equal(leaveHandheldOverrides(null, other), null, 'not owned: Desktop changes nothing');
});

console.log(`PASS app-menu model (${count} groups)`);
