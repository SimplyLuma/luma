// SPDX-License-Identifier: GPL-2.0-or-later
// Pinned apps that aren't installed keep their place (0452). The Shell's own
// AppFavorites runs here with a pretend app system and a pretend setting.
// Run: gjs -m missing-favorites.js js/ui/appFavorites.js
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const [source] = globalThis.ARGV;
let failures = 0;
function same(got, wanted, message) {
    const good = JSON.stringify(got) === JSON.stringify(wanted);
    print(`${good ? 'ok' : 'FAIL'} - ${message}${good ? '' : `: ${JSON.stringify(got)}, not ${JSON.stringify(wanted)}`}`);
    failures += good ? 0 : 1;
}

class Emitter {
    handlers = [];
    connect(name, handler) {
        this.handlers.push([name, handler]);
    }

    emit(name) {
        this.handlers.filter(row => row[0] === name).forEach(row => row[1]());
    }
}

const installed = new Set();
const allowed = {shouldShowApp: () => true};
const system = Object.assign(new Emitter(), {
    lookup_app: id => installed.has(id) ? {get_id: () => id, app_info: id} : null,
});
let stored = [];
const settings = Object.assign(new Emitter(), {
    get_strv: () => [...stored],
    set_strv(key, value) {
        stored = value;
        this.emit(`changed::${key}`);
    },
});
globalThis.global = {settings};
globalThis.fakes = {
    Shell: {AppSystem: {get_default: () => system}},
    ParentalControlsManager: {getDefault: () => Object.assign(new Emitter(), allowed)},
    Signals: {EventEmitter: Emitter},
};

const text = new TextDecoder().decode(GLib.file_get_contents(source)[1])
    .replace(/^import (?:\* as )?(\w+) from .*$/gm, 'const $1 = globalThis.fakes.$1;');
const [file, stream] = Gio.File.new_tmp('missing-favorites-XXXXXX.js');
stream.get_output_stream().write_all(text, null);
stream.close(null);
const {getAppFavorites} = await import(file.get_uri());
file.delete(null);

function start(pins, present) {
    installed.clear();
    present.split('').forEach(id => installed.add(id));
    settings.set_strv('favorite-apps', pins.split(''));
    return getAppFavorites();
}
function install(id) {
    installed.add(id);
    system.emit('installed-changed');
}

let pins = start('abcd', 'ad');
same(pins._getIds(), ['a', 'd'], 'the Dock shows what is installed');
pins.addFavorite('a');
install('x');
pins.addFavorite('x');
same(stored, ['a', 'b', 'c', 'd', 'x'], 'pinning keeps the missing apps');
install('c');
same(pins._getIds(), ['a', 'c', 'd', 'x'], 'an installed app is back in its place');

pins = start('abcd', 'acd');
pins.removeFavorite('c');
same(stored, ['a', 'b', 'd'], 'unpinning takes only the unpinned app');
pins.removeFavorite('a');
same(stored, ['b', 'd'], 'a missing app stays when the app before it goes');

pins = start('abcd', 'acd');
pins.moveFavoriteToPos('d', 0);
same(stored, ['d', 'a', 'b', 'c'], 'moving keeps a missing app after the app it followed');

pins = start('abc', '');
install('x');
pins.addFavoriteAtPos('x', 0);
same(stored, ['a', 'b', 'c', 'x'], 'pinning on a computer without its apps yet keeps all of them');

if (failures)
    throw new Error(`${failures} failed`);
