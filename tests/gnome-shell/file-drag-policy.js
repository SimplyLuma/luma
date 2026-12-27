// SPDX-License-Identifier: GPL-2.0-or-later
// Files dragged out of the Shell (lumaFileDrag.js, Mutter's MetaDataDrag):
// the rules in lumaFileDragModel.js, and the wiring that makes every file in
// a dock folder's surface draggable as if from Filer.
// Run: gjs -m file-drag-policy.js js/ui/lumaFileDragModel.js js/ui/lumaFileDrag.js \
//        js/ui/lumaDockFolders.js js/ui/lumaPresentation/launcherFolders.js js/ui/xdndHandler.js
const args = globalThis.ARGV;
const GLib = (await import('gi://GLib')).default;
const read = path => new TextDecoder().decode(GLib.file_get_contents(path)[1]);
const absolute = path => GLib.path_is_absolute(path) ? path
    : GLib.build_filenamev([GLib.get_current_dir(), path]);

let failures = 0;
function check(value, message) {
    if (value) {
        print(`ok - ${message}`);
    } else {
        print(`FAIL - ${message}`);
        failures++;
    }
}

const Model = await import(`file://${absolute(args[0])}`);
const drag = read(args[1]);
const folders = read(args[2]);
const panel = read(args[3]) + read(args[3].replace('launcherFolders.js', 'folderPanel.js'));
const xdnd = read(args[4]);

// The data: what Filer offers, in Filer's order.
check(JSON.stringify(Model.MIME_TYPES) === JSON.stringify([
    'text/plain;charset=utf-8', 'text/uri-list',
    'application/vnd.portal.filetransfer', 'application/vnd.portal.files']),
'a file drag offers what Filer offers, in its order');
check(Model.uriList(['file:///a%20b', 'file:///c']) === 'file:///a%20b\r\nfile:///c\r\n',
    'the URI list is one URI per line, CRLF');
check(Model.plainText(['/a b', '/c']) === '/a b\n/c', 'the text form is paths, one per line');
check(Model.portalKey('k1') === 'k1\0', 'the portal key ends with its NUL, as GTK writes it');
const offered = [...drag.matchAll(/drag\.(?:set_content|offer)\(Model\.(MIME_\w+)/g)].map(m => m[1]).slice(0, 4);
check(JSON.stringify(offered) === JSON.stringify(['MIME_TEXT', 'MIME_URI_LIST', 'MIME_PORTAL', 'MIME_PORTAL_OLD']),
    'the drag offers the types in that order');

// The actions: Filer's modifiers; a plain drop copies.
check(Model.actionForModifiers(0) === Model.Action.COPY, 'no modifier copies');
check(Model.actionForModifiers(1 << 0) === Model.Action.MOVE, 'Shift moves');
check(Model.actionForModifiers(1 << 2) === Model.Action.COPY, 'Control copies');
check(/set_actions\(Action\.COPY \| Action\.MOVE, Action\.COPY\)/.test(drag),
    'clients may copy or move, and get copy with no modifier held');

// The gesture: a click is never a drag.
check(!Model.travelled(5, 5, 8) && Model.travelled(6, 6, 8),
    'a press becomes a drag only past the threshold');
check(Model.DRAG_THRESHOLD === 8 && Model.LONG_PRESS_MS >= 300,
    'pointer threshold is GTK\'s; touch waits for a long press');
check(/actor\.fake_release\?\.\(\)/.test(drag),
    'a press that became a drag is no longer a click');
check(JSON.stringify(Model.hotspot(15, 30, 10, 10, 20, 40)) === '[0.25,0.5]' &&
    JSON.stringify(Model.hotspot(0, 0, 10, 10, 0, 0)) === '[0.5,0.5]',
'the drag image keeps the spot the pointer took hold of');

// The selection.
const items = ['a', 'b', 'c', 'd'].map(uri => ({uri}));
check(Model.dragSet(items[1], items, new Set(['a', 'c'])).length === 1,
    'an item outside the selection drags alone');
check(Model.dragSet(items[2], items, new Set(['c', 'a'])).map(i => i.uri).join() === 'a,c',
    'an item in the selection drags the selection, in the order shown');
check(Model.rangeBetween(items, 'd', items[1]).join() === 'b,c,d',
    'Shift selects from the anchor to the item');

// The image never hides what is under it.
check(/Shell\.util_set_hidden_from_pick\(this\.actor, true\)/.test(drag),
    'the drag image is hidden from pick');

// Every file in a dock folder's surface can be dragged.
check(/FileDrag\.attach\(tile, \{/.test(panel) && /moved: \(x, y\) => this\._controller\.fileDragMoved/.test(panel),
    'every file in the panel can be dragged');
check(/x >= left && y >= top && x < left \+ width/.test(folders) &&
    /Shell\.util_set_hidden_from_pick\(this\._surface, true\)/.test(folders) &&
    /Shell\.util_set_hidden_from_pick\(this\._surface, false\)/.test(folders),
'the panel steps aside once the drag has left it, and comes back');
check(/getFileDropDirectory\(\)\s*\{\s*return this\.model\.isApplications \? null/.test(folders),
    'no file is stored in the Applications folder');
check(/takesApplicationFiles\(\)\s*\{\s*return this\.model\.isApplications;/.test(folders) &&
    /this\._button\._delegate = \{takesApplicationFiles: \(\) => true\}/.test(panel),
'the Applications folder and the desktop\'s All apps button take application files');
check(/'org\.gnome\.Nautilus\.FileOperations2'/.test(xdnd) && /'MoveURIs' : 'CopyURIs'/.test(xdnd),
    'files dropped on a folder are copied or moved by Filer\'s own file operations');

// Applications: the drop target in xdndHandler.js itself, on stand-ins.
const types = ['apk', 'apks', 'xapk', 'apkx', 'apkm', 'exe', 'msi', 'rpm', 'deb', 'appimage',
    'flatpak', 'flatpakref', 'flatpakrepo', 'snap'];
check(types.every(type => Model.areApplicationFiles([`/a.${type}`, `/A.${type.toUpperCase()}`])),
    'every type Valet installs is an application file, in either case');
check(!Model.areApplicationFiles([]) && !Model.areApplicationFiles([null]) &&
    !Model.areApplicationFiles(['/a.deb', '/photo.png']) && !Model.areApplicationFiles(['/deb', '/a.tar.gz']),
'a drag with anything else in it is not');

const asked = [], opened = [], refused = [];
let fileType = 1;
const actorWith = (delegate, parent = null) => ({
    _delegate: delegate, lit: false, connect: () => 1, disconnect() {},
    get_parent: () => parent, get_stage: () => true, contains: () => false,
    add_style_pseudo_class() { this.lit = true; }, remove_style_pseudo_class() { this.lit = false; },
});
const dock = actorWith({getFolderDropTarget: () => ({pin: uris => opened.push(uris)})});
const button = actorWith({takesApplicationFiles: () => true}, dock);
const file = uri => ({
    get_path: () => uri.slice('file://'.length), get_parent: () => null, uri, equal: other => other.uri === uri,
    query_info_async: async () => ({get_file_type: () => fileType}),
});
const stand = {
    Clutter: {PickMode: {REACTIVE: 0}, ModifierType: {SHIFT_MASK: 1}}, Shell: {}, DND: {},
    Signals: {EventEmitter: class {emit() {}}}, _: text => text,
    Main: {notifyError: (...args) => refused.push(args)},
    GLib: {PRIORITY_DEFAULT: 0, SOURCE_REMOVE: false, uuid_string_random: () => 'token',
        timeout_add_seconds: () => 1, source_remove() {},
        Variant: class {constructor(type, value) { this.value = value; }}},
    Gio: {File: {new_for_uri: file}, FileType: {REGULAR: 1}, FileQueryInfoFlags: {NOFOLLOW_SYMLINKS: 1},
        DBusCallFlags: {NONE: 0}, DBus: {session: {call: async (...args) => asked.push([args[3], args[4].value[0]])}}},
    global: {get_pointer: () => [0, 0, 0], stage: {get_actor_at_pos: () => button}},
    areApplicationFiles: Model.areApplicationFiles,
};
const Handler = new Function(...Object.keys(stand), `${xdnd.replace(/^import .*;\n/gm, '')
    .replace('export class XdndHandler', 'class XdndHandler')}\nreturn XdndHandler;`)(...Object.values(stand));
const settled = () => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));
async function drop(files, type = 1) {
    asked.length = opened.length = refused.length = 0;
    fileType = type;
    const handler = Object.create(Handler.prototype);
    Object.assign(handler, {_fileDrag: null, _applicationDrag: null});
    const token = handler.beginFileDrag(':1', files.map(([name, mime]) => [`file:///home/${name}`, mime]));
    handler._updateFileDropTarget(button);
    await settled();
    const lit = button.lit, action = handler._fileDropAction(handler._fileDrag, handler._fileDrag.target, 2);
    handler._fileDrag.externalEnded = true;
    handler.endFileDrag(':1', token, true, 2);
    await settled();
    return JSON.stringify({lit, action, asked, opened: opened.length, refused: refused.length});
}
const deb = ['a.deb', 'application/vnd.debian.binary-package'], photo = ['photo.png', 'image/png'];
const nothing = JSON.stringify({lit: false, action: 0, asked: [], opened: 0, refused: 0});
check(await drop([deb]) === JSON.stringify({lit: true, action: 1,
    asked: [['RequestInstallFiles', ['file:///home/a.deb']]], opened: 0, refused: 0}),
'an application file lights Applications up as a copy, and Valet is asked');
check(JSON.parse(await drop([deb, ['b.RPM', 'application/x-rpm']])).asked[0][1].length === 2,
    'several files go to Valet in one request');
check(await drop([photo]) === nothing && await drop([deb, photo]) === nothing,
    'a photo, alone or among application files, does nothing and says nothing');
check(await drop([deb], 3) === nothing, 'a link with an application file\'s name does nothing');
check(JSON.parse(await drop([['x.deb', 'inode/directory']], 2)).asked.length === 0,
    'a folder is never installed');

// Files and folders together go into a folder and nowhere else.
{
    const handler = Object.create(Handler.prototype);
    Object.assign(handler, {_fileDrag: null, _applicationDrag: null});
    let hovered = false;
    const into = path => actorWith({getFileDropDirectory: () => file(`file://${path}`),
        fileDragHover: over => (hovered = over)});
    handler.beginFileDrag(':1', [['file:///home/photo.png', 'image/png'], ['file:///home/trip', 'inode/directory']]);
    handler._updateFileDropTarget(button);
    check(handler._fileDrag.target === null, 'files and folders together are never installed or pinned');
    handler._updateFileDropTarget(into('/home/other'));
    check(handler._fileDropAction(handler._fileDrag, handler._fileDrag.target, 1) === 1 && hovered,
        'they go into a folder, which is told that they rest on it');
    handler._updateFileDropTarget(into('/home/trip'));
    check(handler._fileDrag.target.inert, 'a folder does not go into itself');
    handler._clearFileDrag();
    check(!hovered, 'the end of the drag is the end of the rest');
}

if (failures)
    throw new Error(`file drag policy: ${failures} failed`);
print('file drag policy: ok');
