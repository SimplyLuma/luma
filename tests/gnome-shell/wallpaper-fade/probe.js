// SPDX-License-Identifier: GPL-2.0-or-later
// The desktop wallpaper crossfade (ui/background.js BackgroundManager) in a
// headless Shell. Sets FADE_FROM, lets it settle, sets FADE_TO, and records
// the old wallpaper actor's opacity at every painted frame until it is gone.
// Times are ms after BackgroundManager's 'changed' (the swap). Writes
// $ORACLE_OUT/fade.json:
//   firstFrame  how long the first frame after the swap took to paint
//   start       when the fade's clock started (fitted from the samples)
//   end         when the old wallpaper was destroyed
//   spread      max - min of the start each mid-fade sample implies, if the
//               curve is EASE_OUT_QUAD over FADE_ANIMATION_TIME (0 = exact)
//   seen        samples drawn while the fade ran (old wallpaper 1..253)
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';
import * as Background from 'resource:///org/gnome/shell/ui/background.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const OUT = GLib.getenv('ORACLE_OUT') ?? '/oracle/out';
const now = () => GLib.get_monotonic_time() / 1000;
const wait = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    r();
    return GLib.SOURCE_REMOVE;
}));

function setWallpaper(path) {
    const settings = new Gio.Settings({schema_id: 'org.gnome.desktop.background'});
    settings.delay();
    const uri = Gio.File.new_for_path(path).get_uri();
    settings.set_string('picture-uri', uri);
    settings.set_string('picture-uri-dark', uri);
    settings.apply();
}

export function init() {}

export async function run() {
    await wait(3000);
    // Stock GNOME starts in the overview, which hides the desktop's
    // wallpaper; an unmapped actor's ease finishes at once.
    Main.overview.hide();
    await wait(1000);
    setWallpaper(GLib.getenv('FADE_FROM'));
    await wait(4000);
    const manager = Main.layoutManager._bgManagers[0];
    let previous = manager.backgroundActor, old = null, alive = false, t0 = 0, end = null;
    const samples = [], frames = [];
    manager.connect('changed', () => {
        t0 = now();
        old = previous;
        alive = true;
        old.connect('destroy', () => {
            alive = false;
            end = now() - t0;
        });
    });
    const paintId = global.stage.connect('after-paint', () => {
        if (!t0)
            return;
        const t = now() - t0;
        frames.push(t);
        if (alive)
            samples.push([t, old.opacity]);
    });
    const state = {animations: St.Settings.get().enable_animations,
        mapped: manager.backgroundActor.mapped,
        screenTransition: Main.layoutManager.screenTransition.visible};
    setWallpaper(GLib.getenv('FADE_TO'));
    await wait(4000);
    global.stage.disconnect(paintId);

    const duration = Background.FADE_ANIMATION_TIME;
    const from = samples.some(([, o]) => o === 254) ? 254 : 255;
    const fading = samples.filter(([, o]) => o > 0 && o < 254);
    // EASE_OUT_QUAD: opacity = from * (1 - p), p = 1 - (1 - e / duration)^2.
    // Opacity is whole numbers and the curve flattens near the end, so the
    // fit uses the middle of the fade.
    const starts = fading.filter(([, o]) => o >= 25 && o <= 230)
        .map(([t, o]) => t - duration * (1 - Math.sqrt(o / from)));
    starts.sort((a, b) => a - b);
    const result = {
        from: GLib.getenv('FADE_FROM'), to: GLib.getenv('FADE_TO'), duration,
        firstFrame: frames[0] ?? null,
        start: starts.length ? starts[starts.length >> 1] : null,
        end,
        spread: starts.length ? starts[starts.length - 1] - starts[0] : null,
        seen: fading.length,
        ...state,
        samples,
    };
    GLib.file_set_contents(`${OUT}/fade.json`, JSON.stringify(result, null, 1));
    console.log(`[fade-probe] ${JSON.stringify({...result, samples: undefined})}`);
}
