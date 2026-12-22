// SPDX-License-Identifier: Apache-2.0
// Packaged regression policy for display exclusions in shared Shell chrome.
// Run with safeAreas.js, panelProfile.js, keyboard.js, panel.js,
// prairieLogin.js, loginDialog.js, unlockDialog.js, js-resources.gresource.xml
// and presentation.js.
const gjs = typeof globalThis.ARGV !== 'undefined';
const args = gjs ? globalThis.ARGV : process.argv.slice(2);
const GLib = gjs ? (await import('gi://GLib')).default : null;
const fs = gjs ? null : await import('node:fs');
const cwd = gjs ? GLib.get_current_dir() : process.cwd();
const absolute = path => path.startsWith('/') ? path : cwd + '/' + path;
const read = path => gjs
    ? new TextDecoder().decode(GLib.file_get_contents(absolute(path))[1])
    : fs.readFileSync(absolute(path), 'utf8');

function assert(value, message) {
    if (!value)
        throw new Error('FAIL: ' + message);
}

assert(args.length === 9, 'nine source paths are required');
const M = await import('file://' + absolute(args[0]));
const helper = read(args[1]);
const keyboard = read(args[2]);
const panel = read(args[3]);
const prairie = read(args[4]);
const login = read(args[5]);
const unlock = read(args[6]);
const resources = read(args[7]);
const presentation = read(args[8]);

// The fallback has no Main dependency, so Panel, Keyboard and PrairieLogin
// cannot acquire a Main/Panel/PrairieLogin import cycle through it.
assert(!helper.includes('import * as Main') && !helper.includes("from './main.js'") &&
    !helper.includes('resource:///org/gnome/shell/ui/main.js'),
'panelProfile.js must not import Main');
assert(helper.includes("'GetCurrentState'") && helper.includes('displayProfileFromState'),
'the fallback reads the logical transform from DisplayConfig');
assert(helper.indexOf('/etc/luma/display-geometry.json') <
    helper.indexOf('/usr/share/luma/display-geometry.json'),
'the administrator profile takes precedence');

for (const [name, source] of [['keyboard', keyboard], ['panel', panel],
    ['login', login], ['unlock', unlock]]) {
    assert(source.includes('_refreshPanelProfile()'), name + ' refreshes its fallback profile');
    assert(source.includes('new Gio.Cancellable()'), name + ' owns request cancellation');
    assert(source.includes('sameDisplayMonitor'), name + ' rejects stale monitor replies');
}
assert(!keyboard.includes('function panelProfile('), 'the native-orientation-only fallback is gone');
assert(keyboard.includes('bottomCornerClearance(profile, logical)'),
    'the greeter keyboard keeps its bottom-corner clearance');
assert(panel.includes('statusInsets(profile, display, allocHeight'),
    'the standard panel uses profile-driven status insets');
assert(panel.includes('if (!profile)') &&
    panel.includes('const cutoutHalfWidth = this._handheldPosture ? 28 * scaleFactor : 0;') &&
    panel.indexOf('if (!profile)') < panel.indexOf('const safe = statusInsets'),
    'an unprofiled handheld keeps its legacy panel insets');
assert(prairie.includes('export function allocatePosterLogin') &&
    prairie.includes('card.allocate(cardBox)') && prairie.includes('setContentInsets'),
'login surfaces stay fixed while their content receives safe insets');
assert(login.includes('PrairieLogin.allocatePosterLogin') &&
    unlock.includes('PrairieLogin.allocatePosterLogin'),
'GDM login and unlock share the poster allocation');
assert(unlock.includes('this._card._prompt') && !unlock.includes('this._card.get_children()[1]'),
'unlock does not depend on card child order');
assert(resources.includes('<file>ui/lumaPresentation/panelProfile.js</file>'),
    'the fallback helper is packaged as a Shell resource');
assert(presentation.includes('Main.screenShield?._dialog?._stack?.queue_relayout()'),
    'geometry changes relayout the unlock stack as well as its dialog');

// Exercise the same pure selector used by Presentation and the fallback.
const profile = M.readDisplayGeometry(JSON.stringify({schema: 1, connector: 'DSI-1',
    nativeWidth: 1080, nativeHeight: 2400, cutouts: [
        {x: 0, y: 0, width: 253, height: 108},
        {x: 987, y: 0, width: 93, height: 93},
        {x: 0, y: 2307, width: 93, height: 93},
        {x: 987, y: 2307, width: 93, height: 93},
    ]}));
const state = transform => [null,
    [[['DSI-1'], null, {'is-builtin': {deep_unpack: () => true}}]],
    [[0, 0, 0, transform, 0, [['DSI-1']]]]];
for (let transform = 0; transform < 8; transform++)
    assert(M.displayProfileFromState([profile], state(transform),
        {x: 0, y: 0, width: 360, height: 800})?.transform === transform,
    'DisplayConfig transform ' + transform);

(globalThis.print ?? console.log)('cutout-greeter-policy: ok');
