// SPDX-License-Identifier: Apache-2.0
// The power button: a short press sleeps (suspend on a laptop or desktop,
// lock and screen off on a tablet or phone), holding it opens the power menu,
// power-button-action is honoured, and main.js builds the one button.
// Run: gjs -m power-button-policy.js js/ui/lumaPresentation/powerButtonModel.js \
//        js/ui/lumaPresentation/powerButton.js js/ui/main.js \
//        js/ui/lumaPresentation/presentation.js
// (node power-button-policy.js ... works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const args = gjs ? globalThis.ARGV : process.argv.slice(2);
const GLib = gjs ? (await import('gi://GLib')).default : null;
const fs = gjs ? null : await import('node:fs');
const cwd = gjs ? GLib.get_current_dir() : process.cwd();
const absolute = path => (path.startsWith('/') ? path : `${cwd}/${path}`);
const read = path => (gjs ? new TextDecoder().decode(GLib.file_get_contents(path)[1])
    : fs.readFileSync(path, 'utf8'));

function assert(value, message) {
    if (!value)
        throw new Error(`FAIL: ${message}`);
}

const M = await import(`file://${absolute(args[0])}`);
const button = read(args[1]);
const main = read(args[2]);
const presentation = read(args[3]);

// Which devices sleep like a phone.
assert(M.isPortable({deviceClass: 'handheld'}), 'a handheld');
assert(M.isPortable({chassis: 'tablet'}) && M.isPortable({chassis: 'handset'}), 'tablet and handset chassis');
assert(M.isPortable({chassis: 'convertible', presentation: 'tablet'}), 'a convertible folded into a tablet');
assert(M.isPortable({presentation: 'mobile'}), 'the phone presentation');
assert(!M.isPortable({chassis: 'laptop', presentation: 'desktop'}), 'a laptop');
assert(!M.isPortable({chassis: 'convertible'}) && !M.isPortable({chassis: 'desktop'}) &&
    !M.isPortable({chassis: 'vm'}) && !M.isPortable(), 'convertible at a desk, desktop, VM, unknown');

// power-button-action.
assert(M.shortPress('suspend') === 'sleep', "'suspend' (Sleep, the default) sleeps");
assert(M.shortPress('suspend', {locked: true}) === 'sleep', 'and does on the lock screen');
assert(M.shortPress('interactive') === 'dialog', "'interactive' keeps the power off dialog");
assert(M.shortPress('interactive', {locked: true}) === 'blank', 'which the lock screen never had: screen off there');
assert(M.shortPress('nothing') === 'none' && M.shortPress('nothing', {locked: true}) === 'none', "'nothing'");
assert(M.shortPress('hibernate') === 'hibernate', "'hibernate'");

// Suspend, or lock and screen off.
assert(M.sleepMethod({canSuspend: 'yes'}) === 'suspend', 'a laptop suspends');
assert(M.sleepMethod({portable: true, canSuspend: 'yes'}) === 'blank', 'a tablet or phone never suspends from the button');
for (const can of ['no', 'na', 'challenge'])
    assert(M.sleepMethod({canSuspend: can}) === 'blank', `CanSuspend ${can}: lock and screen off`);
assert(M.sleepMethod({canSuspend: 'yes', blocked: true}) === 'blank', 'a sleep block: lock and screen off');
assert(M.sleepBlocked([['sleep', 'Videos', 'Playing', 'block', 1000, 1]]), 'a sleep block lock');
assert(M.sleepBlocked([['shutdown:sleep:idle', 'x', 'y', 'block', 0, 1]]), 'sleep among several');
assert(!M.sleepBlocked([['sleep', 'GNOME Shell', 'lock', 'delay', 1000, 1]]), 'delay locks do not block');
assert(!M.sleepBlocked([['handle-power-key:handle-suspend-key', 'gsd', 'keys', 'block', 1000, 1]]),
    'gsd owning the keys does not block sleep');
assert(!M.sleepBlocked([]), 'no inhibitors');

// Timing.
assert(M.LONG_PRESS_MS === 1000, 'a one-second hold opens the menu');
assert(M.RESUME_QUIET_MS >= 1000, 'the press that woke a device is not a new one');

// The Shell side: press and release from one grab, the menu, logind.
assert(/grab\('XF86PowerOff',[\s\S]*?TRIGGER_RELEASE/.test(button), 'the grab reports the release');
assert(button.includes("'accelerator-deactivated'"), 'the release is handled');
assert(button.includes("'XF86WakeUp'"), 'double-tap wake stays');
assert(button.includes("'org.project_luma.PowerKeyBroker'") && button.includes('bus_watch_name'),
    'a PMIC broker that owns the key keeps the Shell out');
assert(/'CanSuspend'[\s\S]*'ListInhibitors'[\s\S]*'Suspend', new GLib.Variant\('\(b\)', \[false\]\)/.test(button),
    'suspend asks logind, honours inhibitors and never prompts');
assert(button.includes("'prepare-for-sleep'"), 'the press after resume is ignored');
assert(button.includes('actions.activatePowerOff()') && button.includes('actions.activateRestart()'),
    "power off and restart keep gnome-session's end-session dialog");
assert(/_\('Power off'\)[\s\S]*_\('Restart'\)[\s\S]*_\('Sleep'\)[\s\S]*_\('Lock'\)/.test(button), 'the menu');
assert(/power-button-action/.test(button), 'the setting is read');

// One button, built by main.js in every session mode.
assert(main.includes("import {PowerButton} from './lumaPresentation/powerButton.js'"), 'main.js imports it');
assert(/\n    try \{\n        powerButton = new PowerButton\(\);/.test(main), 'outside any session-mode branch');
assert(!main.includes('HandheldPowerButton'), 'no greeter-only button');
assert(!presentation.includes('PowerButton'), 'the Presentation builds none');

(globalThis.print ?? console.log)("power-button-policy: ok");
