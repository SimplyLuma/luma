// SPDX-License-Identifier: Apache-2.0
// Automation script for run.sh: drives lumaClipboard.js inside a headless Shell.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import St from 'gi://St';

const out = GLib.getenv('CLIP_OUT');
const results = [];
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));
const check = (name, ok, detail = '') => results.push({name, ok: !!ok, detail: String(detail)});
const SYNC = ['org.projectluma.ConnectSync1', '/org/projectluma/ConnectSync1', 'org.projectluma.ConnectSync1'];
const nowMs = () => Math.floor(GLib.get_real_time() / 1000);
const b64 = text => GLib.base64_encode(new TextEncoder().encode(text));

function calls() {
    try {
        const text = new TextDecoder().decode(GLib.file_get_contents(`${out}/calls.jsonl`)[1]);
        return text.split('\n').filter(Boolean).map(l => JSON.parse(l));
    } catch {
        return [];
    }
}

async function waitFor(predicate, ms = 5000) {
    const start = GLib.get_monotonic_time();
    while ((GLib.get_monotonic_time() - start) / 1000 < ms) {
        const value = predicate();
        if (value)
            return [value, Math.round((GLib.get_monotonic_time() - start) / 1000)];
        await sleep(20);
    }
    return [null, ms];
}

// What an app pasting gets: the clipboard read through Mutter's selection, in a format.
function paste(mimetype) {
    return new Promise(resolve => {
        const stream = Gio.MemoryOutputStream.new_resizable();
        global.display.get_selection().transfer_async(Meta.SelectionType.SELECTION_CLIPBOARD, mimetype, -1, stream, null,
            (selection, result) => {
                try {
                    selection.transfer_finish(result);
                    stream.close(null);
                    resolve(stream.steal_as_bytes().toArray());
                } catch {
                    resolve(null);
                }
            });
    });
}

function offer(id, copied, items) {
    return Gio.DBus.session.call(...SYNC, 'TestOffer',
        new GLib.Variant('(s)', [JSON.stringify({id, copied, items})]), null, Gio.DBusCallFlags.NONE, 5000, null);
}

function clipText() {
    return new Promise(resolve => St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_c, text) => resolve(text)));
}

async function main() {
    const fake = Gio.Subprocess.new(['python3', GLib.getenv('CLIP_FAKE'), out], Gio.SubprocessFlags.NONE);
    await sleep(1500);
    let clip;
    try {
        const {LumaClipboard} = await import(`file://${GLib.getenv('CLIP_MODULE')}`);
        clip = new LumaClipboard();
        await sleep(500);

        // 1. A copy made in the Shell is shared, as UTF-8 text.
        const shellText = `shell-copy-${GLib.uuid_string_random()}`;
        St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, shellText);
        let [found, ms] = await waitFor(() => calls().find(c => c.call === 'publish' &&
            c.items['text/plain;charset=utf-8'] === b64(shellText)));
        check('shell copy shared', found, `${ms} ms`);
        results.push({name: 'shell copy -> PublishClipboard', ok: true, detail: `${ms} ms`});

        // 2. A copy made by an app (a selection source other than the Shell's St.Clipboard) is shared.
        const appText = `app-copy-${GLib.uuid_string_random()}`;
        global.display.get_selection().set_owner(Meta.SelectionType.SELECTION_CLIPBOARD,
            Meta.SelectionSourceMemory.new('text/plain;charset=utf-8', new GLib.Bytes(new TextEncoder().encode(appText))));
        [found, ms] = await waitFor(() => calls().find(c => c.call === 'publish' &&
            c.items['text/plain;charset=utf-8'] === b64(appText)));
        check('app copy shared', found, `${ms} ms`);

        // 3. Secrets stay: a password-manager hint means CopiedHere, never PublishClipboard.
        const before = calls().filter(c => c.call === 'publish').length;
        // KeePassXC marks its copies with a password-manager hint format.
        const secret = Meta.SelectionSourceMemory.new('x-kde-passwordManagerHint',
            new GLib.Bytes(new TextEncoder().encode('hunter2-secret')));
        global.display.get_selection().set_owner(Meta.SelectionType.SELECTION_CLIPBOARD, secret);
        [found] = await waitFor(() => calls().find(c => c.call === 'copied_here'));
        await sleep(300);
        check('secret kept on the device', found && calls().filter(c => c.call === 'publish').length === before,
            JSON.stringify(calls().slice(-2)));
        check('secret never in a call', !JSON.stringify(calls()).includes(b64('hunter2-secret')));

        // 4. A newer copy from another device lands on the clipboard; apps paste it.
        const remoteText = `from-surface-${GLib.uuid_string_random()}`;
        const html = `<b>${remoteText}</b>`;
        const sent = nowMs() + 1000;
        await offer('surface:1', sent, {'text/plain;charset=utf-8': b64(remoteText), 'text/html': b64(html)});
        let pasted = null;
        for (let i = 0; i < 100 && pasted !== remoteText; i++) {
            pasted = await clipText();
            if (pasted !== remoteText)
                await sleep(20);
        }
        check('remote copy on the clipboard (Shell reads it)', pasted === remoteText, pasted);
        const wl = await paste('text/plain;charset=utf-8');
        check('remote copy pasted as text/plain;charset=utf-8', wl && new TextDecoder().decode(wl) === remoteText,
            wl && new TextDecoder().decode(wl));
        const sharedAgain = calls().some(c => c.call === 'publish' && c.items['text/plain;charset=utf-8'] === b64(remoteText));
        check('a remote copy is not shared back', !sharedAgain);

        // 5. An older remote copy than the last copy made here doesn't win.
        const local = `local-again-${GLib.uuid_string_random()}`;
        St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, local);
        await waitFor(() => calls().find(c => c.call === 'publish' && c.items['text/plain;charset=utf-8'] === b64(local)));
        await offer('surface:2', nowMs() - 5000, {'text/plain;charset=utf-8': b64('stale-remote')});
        await sleep(500);
        check('older remote copy ignored', (await clipText()) === local, await clipText());

        // 6. An image from another device pastes as image/png.
        const png = GLib.base64_decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==');
        await offer('surface:3', nowMs() + 2000, {'image/png': GLib.base64_encode(png)});
        await sleep(500);
        const wlPng = await paste('image/png');
        check('remote image pasted', wlPng && GLib.base64_encode(wlPng) === GLib.base64_encode(png), wlPng?.length);
        clip.destroy();
    } catch (error) {
        check('scenario completed', false, `${error}\n${error.stack}`);
    }
    fake.force_exit();
    GLib.file_set_contents(`${out}/result.json`, JSON.stringify({results}, null, 1));
    global.context.terminate();
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 3000, () => {
        main();
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await new Promise(() => {});
}
