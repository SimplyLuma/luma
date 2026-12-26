// SPDX-License-Identifier: GPL-2.0-or-later
// The Shell's mixer (Gvc) with a private sound server that is away for longer
// than one retry (five seconds): not there yet at the start, then lost while in
// use. Run by run.sh; never touches a real sound server.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gvc from 'gi://Gvc';
import System from 'system';

const RUNTIME = GLib.getenv('XDG_RUNTIME_DIR');
const AWAY = 7; // seconds: past the first retry, before the second
const loop = new GLib.MainLoop(null, false);
let server = null;

function wait(seconds) {
    return new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, seconds * 1000, () => {
        resolve();
        return GLib.SOURCE_REMOVE;
    }));
}

function startServer() {
    server = Gio.Subprocess.new(['pulseaudio', '-n', '--daemonize=no', '--use-pid-file=no',
        '--exit-idle-time=-1', `--log-target=file:${RUNTIME}/audio.log`,
        '-L', `module-native-protocol-unix socket=${RUNTIME}/pulse.sock auth-anonymous=1`,
        '-L', 'module-null-sink sink_name=test_output'], Gio.SubprocessFlags.NONE);
}

function stopServer() {
    server.force_exit();
    server.wait(null);
    server = null;
    GLib.unlink(`${RUNTIME}/pulse.sock`);
}

async function ready(control, what) {
    for (let i = 0; i < 80; i++) {
        if (control.get_state() === Gvc.MixerControlState.READY && control.get_default_sink()) {
            print(`ok - ${what}`);
            return;
        }
        await wait(0.1);
    }
    throw new Error(`${what}: no sound server after 8 seconds, state ${control.get_state()}`);
}

async function main() {
    const control = new Gvc.MixerControl({name: 'sound-server-away'});
    control.open();
    await wait(AWAY);
    startServer();
    await ready(control, 'a server that starts late is found');

    for (const round of [1, 2]) {
        stopServer();
        await wait(1);
        if (control.get_state() === Gvc.MixerControlState.READY)
            throw new Error('the mixer did not notice that the server is gone');
        await wait(AWAY - 1);
        startServer();
        await ready(control, `a lost server is found again (${round})`);
    }
    control.close();
}

let status = 0;
main().catch(error => {
    printerr(`not ok - ${error.message}`);
    status = 1;
}).finally(() => {
    if (server)
        stopServer();
    loop.quit();
});
loop.run();
System.exit(status);
