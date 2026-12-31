// SPDX-License-Identifier: Apache-2.0
// Quick Options: a mode that can't be entered says so, and why. This runs
// presentation.js's _call/_refresh/_choose on a stand-in state service.
// Run: gjs -m mode-choice.js (node mode-choice.js works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const files = gjs ? (await import('gi://GLib')).default : await import('node:fs');
const read = () => {
    const path = '../../../src/luma-shell-presentation/presentation.js';
    if (!gjs) return files.readFileSync(new URL(path, import.meta.url), 'utf8');
    const here = files.path_get_dirname(files.filename_from_uri(import.meta.url)[0]);
    return new TextDecoder().decode(files.file_get_contents(files.build_filenamev([here, path]))[1]);
};
const source = read();
const method = name => {
    const start = source.search(new RegExp(`^    ${name}\\(`, 'm'));
    if (start < 0) throw new Error(`presentation.js has no ${name}`);
    return source.slice(start, source.indexOf('\n    }\n', start) + 7);
};

class DBusFault extends Error {}
let told = [];
const stubs = {
    Gio: {DBusCallFlags: {NONE: 0}, DBusError: {get_remote_error: error => /^GDBus\.Error:([^ ]+): /.exec(error.message)?.[1] ?? null}},
    GLib: {Error: DBusFault, Variant: class { constructor(_type, value) { this.value = value; } }},
    Main: {notifyError: (title, body) => told.push([title, body])},
    _: text => text,
    console: {warn() {}},
};
const Part = new Function(...Object.keys(stubs),
    `return class {${['_call', '_refresh', '_choose'].map(method).join('\n')}};`)(...Object.values(stubs));
String.prototype.format ??= function (...args) { return this.replace(/%s/g, () => args.shift()); };

function shell({faults = {}, running = true, proxy = true, state = {posture: {selected: 'automatic'}}} = {}) {
    const part = new Part();
    const calls = [];
    part._modeButtons = new Map([['tablet', {label: {text: 'Tablet'}}], ['tv', {label: {text: 'TV'}}]]);
    part._state = state;
    part._snapshot = snapshot => { part.shown = snapshot; };
    part._reportInput = () => {};
    if (proxy) {
        part._proxy = {
            g_name_owner: running ? ':1.5' : null,
            call(name, parameters, _flags, _timeout, _cancellable, done) {
                calls.push(parameters ? `${name} ${parameters.value[0]}` : name);
                done(this, name);
            },
            call_finish(name) {
                if (faults[name]) throw new DBusFault(faults[name]);
                return {deep_unpack: () => ['{"ok":true}']};
            },
        };
    }
    told = [];
    return {part, calls};
}
const equal = (actual, expected, what) => {
    if (JSON.stringify(actual) !== JSON.stringify(expected))
        throw new Error(`${what}: ${JSON.stringify(actual)}, not ${JSON.stringify(expected)}`);
    console.log(`PASS ${what}`);
};

let {part, calls} = shell();
part._choose('tablet');
equal(calls, ['SetPresentation tablet', 'GetSnapshot'], 'a mode is asked for and read back');
equal([part.shown, told], [{ok: true}, []], 'the Shell enters it and nothing is said');

({part, calls} = shell({state: {posture: {selected: 'tv'}}}));
part._choose('tablet');
equal(calls, ['SetPresentation tablet', 'SetPosture automatic', 'GetSnapshot'], 'another mode leaves TV');

for (const [name, mode] of [['SetPresentation', 'tablet'], ['SetPosture', 'tv'], ['GetSnapshot', 'tablet']]) {
    ({part, calls} = shell({faults: {[name]: 'GDBus.Error:org.project_luma.ShellState1.InvalidState: posture must be automatic or tv'}}));
    part._choose(mode);
    equal(told, [[`Unable to switch to ${mode === 'tv' ? 'TV' : 'Tablet'}`, 'Luma didn’t accept this choice. Restart and try again.']], `a fault in ${name} is told in plain words`);
}

({part, calls} = shell({faults: {SetPresentation: 'GDBus.Error:org.freedesktop.DBus.Error.AccessDenied: SetPresentation is only for the shell and Settings'}}));
part._choose('tablet');
equal(told, [['Unable to switch to Tablet', 'Only Luma’s own desktop and Settings can change this.']], 'a refusal is told in plain words');

for (const fault of ['GDBus.Error:org.freedesktop.DBus.Error.NameHasNoOwner: Could not activate remote peer', 'Timeout was reached']) {
    ({part, calls} = shell({faults: {SetPresentation: fault}}));
    part._choose('tablet');
    equal(told, [['Unable to switch to Tablet', 'Luma didn’t answer. Try again in a moment.']], `${fault.split(' ').at(-1)}: told in plain words`);
}

({part, calls} = shell({running: false}));
part._choose('tablet');
equal(calls, ['SetPresentation tablet', 'GetSnapshot'], 'a service that is not running is started by the choice');
({part, calls} = shell({running: false}));
part._refresh();
equal(calls, [], 'nothing asks by itself while the service is away');

({part, calls} = shell({proxy: false}));
part._choose('tablet');
equal(told, [['Unable to switch to Tablet', 'Luma didn’t answer. Try again in a moment.']], 'no service at all is told too');
