// SPDX-License-Identifier: GPL-2.0-or-later
// While the session is locked, everything stands under the lock screen unless
// it is allowed over it, and stands where it was afterwards (lumaShield.js).
// The sources say who is allowed, and that a Dock folder closes at once.
// Run: gjs -m locked-screen.js js/ui   (node works too)
const gjs = typeof globalThis.ARGV !== 'undefined';
const ui = (gjs ? globalThis.ARGV : process.argv.slice(2))[0];
const GLib = gjs ? (await import('gi://GLib')).default : null;
const fs = gjs ? null : await import('node:fs');
const path = gjs ? GLib.canonicalize_filename(ui, null) : fs.realpathSync(ui);
const read = name => gjs ? new TextDecoder().decode(GLib.file_get_contents(`${path}/${name}`)[1])
    : fs.readFileSync(`${path}/${name}`, 'utf8');
const {ShieldOrder, allowOverShield} = await import(`file://${path}/lumaShield.js`);

function equal(actual, expected, message) {
    if (`${actual}` !== `${expected}`)
        throw new Error(`FAIL: ${message}\n  is  ${actual}\n  not ${expected}`);
}

class Emitter {
    constructor() { this.handlers = {}; }
    connect(name, handler) { (this.handlers[name] ??= []).push(handler); }
    emit(name) { this.handlers[name]?.forEach(handler => handler()); }
}
class Group extends Emitter {
    constructor(...names) { super(); this.list = names.map(name => ({name})); }
    get(name) { return this.list.find(child => child.name === name); }
    get_children() { return [...this.list]; }
    add(name, more = {}) { const child = {name, ...more}; this.list.push(child); this.emit('child-added'); return child; }
    _take(child) { this.list.splice(this.list.indexOf(child), 1); }
    set_child_below_sibling(child, other) { this._take(child); this.list.splice(this.list.indexOf(other), 0, child); }
    set_child_above_sibling(child, other) {
        this._take(child);
        this.list.splice(other ? this.list.indexOf(other) + 1 : this.list.length, 0, child);
    }
    over(name) { return this.list.slice(this.list.findIndex(child => child.name === name) + 1).map(child => child.name).join(' '); }
    toString() { return this.list.map(child => child.name).join(' '); }
}

const group = new Group('windows', 'shield', 'shelf', 'panel', 'note', 'topWindows', 'keyboard', 'folder', 'drawer', 'osd');
for (const name of ['panel', 'topWindows', 'keyboard', 'osd'])
    allowOverShield(group.get(name));
const session = new Emitter();
session.isLocked = false;
let waiting = [];
const frame = () => waiting.splice(0).forEach(callback => callback());
new ShieldOrder({group, shield: group.get('shield'), windows: group.get('topWindows'), sessionMode: session,
    later: callback => waiting.push(callback)});
const before = `${group}`;

session.isLocked = true;
session.emit('updated');
equal(group.over('shield'), 'panel topWindows keyboard osd', 'only what is allowed is over the lock screen, at once');
equal(group, 'windows shelf note folder drawer shield panel topWindows keyboard osd', 'the rest keeps its order under it');
session.emit('updated');
frame();
session.isLocked = false;
session.emit('updated');
equal(group, before, 'everything stands where it was after unlocking');

session.isLocked = true;
session.emit('updated');
group.add('nearby');
const chrome = group.add('card');
group.set_child_below_sibling(chrome, group.get('topWindows'));
allowOverShield(group.add('curtain'));
group.add('menu', {_delegate: {_getTopMenu() {}}});
group._take(group.get('drawer'));
frame();
equal(group.over('shield'), 'panel topWindows keyboard osd curtain menu', 'what appears while it is locked is no exception');
session.isLocked = false;
session.emit('updated');
equal(group, 'windows shield shelf panel note card topWindows keyboard folder osd nearby curtain menu',
    'what came in the meantime is over the rest, chrome under the windows');
frame();
equal(group.over('shield').split(' ').length, 11, 'a late frame changes nothing after unlocking');

// A dialog that was open is out of sight until it is unlocked, one that was allowed or
// opened on the lock screen is not; a menu that was open closes.
{
    const dialog = (name, visible = true) => ({name, visible, connect() {},
        hide() { this.visible = false; }, show() { this.visible = true; }});
    const search = dialog('search'), call = allowOverShield(dialog('call')), asleep = dialog('asleep', false);
    const dialogs = new Group();
    const closed = {...dialog('closed'), state: 0};
    dialogs.list.push(search, call, asleep, closed);
    const all = new Group('windows', 'shield', 'topWindows');
    const menu = all.add('menu', {_delegate: {_getTopMenu() {}, isOpen: true, close() { this.isOpen = false; }}});
    const stuck = {...dialog('stuck'), _delegate: {_getTopMenu() {}, isOpen: true, close() { throw new Error('stuck'); }}};
    all.list.splice(3, 0, stuck);
    globalThis.logError ??= () => {};
    const mode = new Emitter();
    new ShieldOrder({group: all, shield: all.get('shield'), windows: all.get('topWindows'), dialogs,
        sessionMode: mode, later: callback => callback()});
    mode.isLocked = true;
    mode.emit('updated');
    dialogs.list.push(dialog('power'));
    const seen = () => dialogs.list.filter(child => child.visible).map(child => child.name).join(' ');
    equal(seen(), 'call power', 'what was open before the lock is out of sight');
    equal(menu._delegate.isOpen, false, 'a menu closes when the session locks');
    equal(stuck.visible, false, 'one that fails to close is out of sight, and the next one closes all the same');
    closed.state = 1;
    mode.isLocked = false;
    mode.emit('updated');
    equal(seen(), 'search call power', 'and is there again afterwards, unless it was closed in the meantime');
}

// Who is allowed: a list that is read as a whole.
const allows = {
    'layout.js': ['this.panelBox', 'this.modalDialogGroup', 'this.keyboardBox', 'global.top_window_group',
        'this.dummyCursor', 'feedbackGroup', 'this.screenTransition',
        'this.screenshotUIGroup'],
    'ctrlAltTab.js': ['this'], 'status/keyboard.js': ['this'], 'ripples.js': ['ripple'],
    'lightbox.js': ['this'], 'osdWindow.js': ['this'], 'messageTray.js': ['this'],
    'keyboard.js': ['this._boxPointer', 'this._previewLayer', 'layer'],
    'ibusCandidatePopup.js': ['this._dummyCursor', 'this'],
    'lumaPresentation/incomingCall.js': ['this._actor'],
    'lumaPresentation/presentation.js': ['this._status', 'this._gestureBar'],
    'pointerA11yTimeout.js': ['this._pieTimer'], 'prairieLogin.js': ['this._progressOverlay'],
};
for (const [name, actors] of Object.entries(allows)) {
    const found = [...read(name).matchAll(/allowOverShield\(([\w.]+)\)/g)].map(match => match[1]);
    equal(found.sort(), actors.sort(), `${name} allows exactly these over the lock screen`);
}
const folders = read('lumaDockFolders.js');
equal(/sessionMode\.connectObject\('updated'/.test(folders), true, 'a Dock folder hears that the session locks');
// A handler that returns true ends the signal for everybody after it.
equal(/'updated', \(\) => this\._syncLockState\(\)/.test(read('lumaNotificationBeacon.js')), false,
    'the notification lip leaves the signal to the others');
// A session that gdm starts again by itself after a crash comes back locked.
const shield = read('screenShield.js');
equal(/set_runtime_state\(LOCKED_STATE_STR,\s*locked \? GLib\.Variant\.new\('b', true\) : null\)/.test(shield), true,
    'the lock leaves a mark for the next Shell');
equal(/async lockIfWasLocked\(\)[^]*service !== 'gdm-autologin'[^]*this\.lock\(false\)/.test(shield), true,
    'and the next Shell locks again after an automatic sign-in');
globalThis[gjs ? 'print' : 'console'][gjs ? 'call' : 'log'](...gjs ? [null, 'locked screen: ok'] : ['locked screen: ok']);
