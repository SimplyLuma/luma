// lumaSession's callerIdentity holds the caller by the broker's pidfd: a
// live caller is identified; a caller that exits mid-check, or whose pid is
// taken by another process (pid reuse), is refused. Writes CALLER_OUT.
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import {callerIdentity} from 'resource:///org/gnome/shell/ui/lumaSession.js';

const out = GLib.getenv('CALLER_OUT');
const lines = [];
const sleep = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { r(); return GLib.SOURCE_REMOVE; }));
const HELPER = 'import gi\nfrom gi.repository import Gio\nimport time\n' +
    'bus = Gio.bus_get_sync(Gio.BusType.SESSION)\nprint(bus.get_unique_name(), flush=True)\ntime.sleep(120)\n';

async function caller() {
    const proc = Gio.Subprocess.new(['python3', '-c', HELPER], Gio.SubprocessFlags.STDOUT_PIPE);
    const stdout = new Gio.DataInputStream({base_stream: proc.get_stdout_pipe()});
    const [line] = await new Promise((resolve, reject) => stdout.read_line_async(GLib.PRIORITY_DEFAULT, null,
        (s, res) => { try { resolve(s.read_line_finish_utf8(res)); } catch (e) { reject(e); } }));
    return {proc, name: line.trim(), pid: Number(proc.get_identifier())};
}

async function gone(proc) {
    proc.force_exit();
    await new Promise(r => proc.wait_async(null, () => r()));
}

// Start a process that takes pid (ns_last_pid; root in the container's pid namespace).
// The write and the fork share one shell so nothing else takes the pid
// between them; the shell prints the pid its child (the impostor) got.
async function impostor(pid) {
    const proc = Gio.Subprocess.new(['sh', '-c',
        `echo ${pid - 1} > /proc/sys/kernel/ns_last_pid || exit 3; sleep 60 & echo $!; wait`],
        Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE);
    const stdout = new Gio.DataInputStream({base_stream: proc.get_stdout_pipe()});
    const [line] = await new Promise((resolve, reject) => stdout.read_line_async(GLib.PRIORITY_DEFAULT, null,
        (st, res) => { try { resolve(st.read_line_finish_utf8(res)); } catch (e) { reject(e); } }));
    return {proc, pid: Number(line ?? 0), why: line ? 'another process took it' : 'ns_last_pid not writable'};
}

async function check(tag, fn) {
    try {
        lines.push(`${tag}: ${await fn()}`);
    } catch (e) {
        lines.push(`${tag}: FAIL ${e.message}`);
    }
}

async function main() {
    await check('live', async () => {
        const c = await caller();
        const id = await callerIdentity(c.name);
        await gone(c.proc);
        return id.pid === c.pid && id.pidfd && !id.sandboxed ? 'PASS' : `FAIL ${JSON.stringify(id)} pid ${c.pid}`;
    });
    await check('exited mid-check', async () => {
        const c = await caller();
        try {
            const id = await callerIdentity(c.name, {between: () => gone(c.proc)});
            return `FAIL identified ${JSON.stringify(id)}`;
        } catch (e) {
            return /process gone/.test(e.message) ? 'PASS' : `FAIL ${e.message}`;
        }
    });
    await check('pid reused mid-check', async () => {
        const c = await caller();
        let taken = null;
        try {
            const id = await callerIdentity(c.name, {between: async pid => {
                await gone(c.proc);
                taken = await impostor(pid);
            }});
            return `FAIL identified ${JSON.stringify(id)} (impostor ${taken?.pid})`;
        } catch (e) {
            const reused = taken?.pid === c.pid ? 'pid reused' : `pid not reused (${taken?.why}; got ${taken?.pid})`;
            taken?.proc?.force_exit();
            if (taken?.pid) GLib.spawn_command_line_sync(`kill ${taken.pid}`);
            return /process gone/.test(e.message) ? `PASS, ${reused}` : `FAIL ${e.message}`;
        }
    });
    GLib.file_set_contents(out, `${lines.join('\n')}\n`);
    global.context.terminate();
}

export function init() { GLib.timeout_add(GLib.PRIORITY_DEFAULT, 4000, () => { main(); return GLib.SOURCE_REMOVE; }); }
export async function run() { await new Promise(() => {}); }
