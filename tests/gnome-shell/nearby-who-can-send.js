// SPDX-License-Identifier: GPL-2.0-or-later
// Quick Options › Nearby as luma-nearby-hand's tests/who_can_send.py uses a
// switch: the page's own model (src/luma-shell-presentation/nearbyModel.js) on the session bus,
// against the real service. A command a line on stdin (show, reach X, ask
// on|off, quit), what the page says after it as a line of JSON on stdout.
// Before that: lumaNearby.js, if given, has no words or calls of its own for this.
// Run: python3 who_can_send.py -- gjs -m nearby-who-can-send.js \
//   js/ui/lumaPresentation/nearbyModel.js [js/ui/lumaNearby.js] [phone]
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import {exit} from 'system';

globalThis._ = text => text;
String.prototype.format = imports.format.format;

const phone = ARGV.includes('phone');
const [modelPath, pagePath] = ARGV.filter(arg => arg !== 'phone');
const Model = await import(`file://${GLib.canonicalize_filename(modelPath, null)}`);
const source = pagePath && new TextDecoder().decode(GLib.file_get_contents(pagePath)[1]);
for (const [pattern, why] of [
    [/Model\.page\(this\.state/, 'the page says what the model says'],
    [/Model\.stateOf\(this\._proxy\)/, 'its state is the service’s'],
    [/Model\.chooseReach\(this\.state, reach\)/, 'a row sets what the model says'],
    [/Model\.chooseAsk\(this\.state, on\)/, 'and so does the switch'],
]) {
    if (source && !pattern.test(source))
        throw new Error(`FAIL: ${why}`);
}
if (source && /'SetReach'|'SetAskFirst'|ShowCode|'org\.projectluma\.Nearby1/.test(source))
    throw new Error('FAIL: lumaNearby.js goes past the model');

const Proxy = Gio.DBusProxy.makeProxyWrapper(Model.HandIface);
const proxy = new Proxy(Gio.DBus.session, Model.BUS_NAME, Model.OBJECT_PATH);
const page = () => Model.page(Model.stateOf(proxy), {phone, now: Date.now() / 1000});
const input = new Gio.DataInputStream({base_stream: new GioUnix.InputStream({fd: 0})});
const loop = new GLib.MainLoop(null, false);

function show() {
    const p = page();
    print(JSON.stringify({
        reach: p.rows.find(row => row.current)?.reach, ask: p.ask.on, ask_fixed: p.ask.fixed,
        texts: [p.heading, ...p.rows.flatMap(row => [row.title, row.line]), ...p.notes, p.ask.title, p.ask.line],
    }));
}

function next() {
    input.read_line_async(GLib.PRIORITY_DEFAULT, null, (_s, result) => {
        const [bytes] = input.read_line_finish(result);
        const [command, value] = (bytes ? new TextDecoder().decode(bytes) : 'quit').split(' ');
        if (command === 'quit') {
            loop.quit();
            return;
        }
        const state = Model.stateOf(proxy);
        const call = command === 'reach' ? Model.chooseReach(state, value)
            : command === 'ask' ? Model.chooseAsk(state, value === 'on') : null;
        if (call)
            proxy[`${call[0]}Sync`](call[1]);
        show();
        next();
    });
}
next();
loop.run();
exit(0);
