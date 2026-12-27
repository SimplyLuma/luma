// SPDX-License-Identifier: GPL-2.0-or-later
// gjs -m app-updates.js appUpdatesModel.js
import Gio from 'gi://Gio';
import System from 'system';

const model = await import(Gio.File.new_for_commandline_arg(ARGV[0]).get_uri());

function equal(got, want, what) {
    if (JSON.stringify(got) !== JSON.stringify(want)) {
        printerr(`${what}: ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`);
        System.exit(1);
    }
}

for (const [state, look, waiting] of [['available', 'mark', true], ['held', 'mark', true],
    ['failed', 'mark', true], ['queued', 'ring', false], ['updating', 'ring', false], ['', '', false]]) {
    const row = model.parseRow({state});
    equal([model.look(row), model.isWaiting(row)], [look, waiting], state || 'no update');
}
// What a newer service may say, or a broken one, shows nothing.
for (const bad of [undefined, {}, {state: 'paused'}, {state: 3, progress: 'x', removable: 'yes', message: 7}])
    equal(model.parseRow(bad), model.NOTHING, 'unknown row');
equal(model.parseRow({state: 'updating', progress: 7}).progress, 1, 'progress over 1');
equal(model.parseRow({state: 'updating', progress: -1}).progress, 0, 'progress under 0');
equal(model.parseRow({removable: true}).removable, true, 'removable');
// Filer's sizes (nautilus-update-mark.c).
equal([16, 48, 64, 96, 256].map(model.markSize), [11, 15, 20, 24, 24], 'disc');
equal([24, 64, 96].map(side => Math.round(model.ringWidth(side) * 100)), [200, 267, 400], 'ring');
