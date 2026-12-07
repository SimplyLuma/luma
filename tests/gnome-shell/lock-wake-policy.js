// SPDX-License-Identifier: GPL-2.0-or-later
// The locked screen's wake policy (0427): only an urgent, non-system
// notification turns the display on; routine ones, the suspend countdown
// included, are listed without waking it.
// Run: gjs -m lock-wake-policy.js js/ui/unlockDialog.js
// (node lock-wake-policy.js ... works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const args = gjs ? globalThis.ARGV : process.argv.slice(2);
const GLib = gjs ? (await import('gi://GLib')).default : null;
const fs = gjs ? null : await import('node:fs');
const read = path => (gjs ? new TextDecoder().decode(GLib.file_get_contents(path)[1])
    : fs.readFileSync(path, 'utf8'));
const print = gjs ? globalThis.print : console.log;

function assert(value, message) {
    if (!value)
        throw new Error(`FAIL: ${message}`);
}

const source = read(args[0]);
const start = source.indexOf('    _mayWake(notification) {');
const end = source.indexOf('\n    }\n', start);
assert(start >= 0 && end > start, 'unlockDialog.js has _mayWake()');
const body = source.slice(source.indexOf('{', start) + 1, end);
const MessageTray = {
    Urgency: {LOW: 0, NORMAL: 1, CRITICAL: 3},
    PrivacyScope: {USER: 0, SYSTEM: 1},
};
const mayWake = new Function('MessageTray', 'notification', body);
const wakes = n => mayWake(MessageTray, n);

assert(wakes({urgency: 3, privacyScope: 0}), 'an urgent notification wakes the screen');
assert(!wakes({urgency: 1, privacyScope: 0}), 'a normal notification does not');
assert(!wakes({urgency: 0, privacyScope: 0}), 'a low notification does not');
assert(!wakes({urgency: 3, privacyScope: 1}), 'a system notification does not, urgent or not');
assert(!wakes({urgency: 1, privacyScope: 1}), 'the suspend countdown (normal, system) does not');

// The wake call is gated by it, after Do Not Disturb.
assert(/showInLockScreen && this\._bannersShown\(\) &&\s+this\._mayWake\(notification\)\)\s+this\._wakeUp\(\)/.test(source),
    'notification-added wakes only through _mayWake()');
assert(/import \* as MessageTray from '\.\/messageTray\.js';/.test(source), 'MessageTray is imported');

print('Lock wake policy: PASS');
