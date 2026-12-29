// SPDX-License-Identifier: GPL-2.0-or-later
// The wallpaper is loaded at the size the monitors need (patches/mutter 0076,
// patches/gnome-shell 0489), in a headless Shell. Writes $SIZE_OUT/size.txt,
// one "ok" or "FAILED" line per check, and "done" last. run.sh starts it.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GdkPixbuf from 'gi://GdkPixbuf?version=2.0';
import GDesktopEnums from 'gi://GDesktopEnums';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const OUT = GLib.getenv('SIZE_OUT');
const HERE = GLib.getenv('SIZE_HARNESS');
const Style = GDesktopEnums.BackgroundStyle;
const wait = ms => new Promise(r => GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, ms, r));
const lines = [];

function check(ok, text) {
    lines.push(`${ok ? 'ok' : 'FAILED'} ${text}`);
    GLib.file_set_contents(`${OUT}/size.txt`, `${lines.join('\n')}\n`);
}

async function until(what, ms = 20000) {
    for (const end = GLib.get_monotonic_time() + ms * 1000; GLib.get_monotonic_time() < end;) {
        if (what())
            return true;
        await wait(20);
    }
    return false;
}

function picture(name, width, height, rgba) {
    const pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, true, 8, width, height);
    pixbuf.fill(rgba);
    const path = `${OUT}/${name}`;
    pixbuf.savev(path, name.split('.').pop() === 'jpg' ? 'jpeg' : 'png', [], []);
    return path;
}

const settings = new Gio.Settings({schema_id: 'org.gnome.desktop.background'});
function setWallpaper(path, style = 'zoom') {
    settings.delay();
    const uri = Gio.File.new_for_path(path).get_uri();
    settings.set_string('picture-uri', uri);
    settings.set_string('picture-uri-dark', uri);
    settings.set_string('picture-options', style);
    settings.apply();
}

const background = () => Main.layoutManager._bgManagers[0].backgroundActor.content.background;

// The size at which the desktop's own background holds a file
async function sizeOf(path, style) {
    const image = background().load_image(Gio.File.new_for_path(path), style);
    await until(() => image.is_loaded());
    const texture = image.get_texture();
    return texture ? `${texture.get_width()}x${texture.get_height()}` : 'none';
}

async function color(x, y) {
    const [picked] = await new Shell.Screenshot().pick_color(x, y);
    return [picked.red, picked.green, picked.blue].join(',');
}

function addMonitor(size) {
    const child = Gio.Subprocess.new(['python3', `${HERE}/../monitor-hotplug/vmon.py`, size],
        Gio.SubprocessFlags.NONE);
    return () => child.send_signal(15);
}

export function init() {}

export async function run() {
    try {
        await steps();
    } catch (error) {
        check(false, `the probe: ${error} ${error.stack}`);
    }
    check(true, 'done');
}

async function steps() {
    check(true, 'the session is up');
    await wait(2500);
    Main.overview.hide();
    settings.set_string('primary-color', '#0000ff');

    const red = picture('red.png', 6016, 3384, 0xff0000ff);
    const tall = picture('tall.png', 3000, 6000, 0x00ff00ff);
    const small = picture('small.png', 800, 600, 0xff0000ff);
    const glass = picture('glass.png', 6000, 3000, 0xff000080);

    for (const [file, style, expected, text] of [
        [red, Style.ZOOM, '1920x1080', 'zoom'],
        [red, Style.STRETCHED, '1920x1080', 'stretched'],
        [red, Style.SCALED, '1920x1080', 'scaled'],
        [red, Style.SPANNED, '1920x1080', 'spanned'],
        [red, Style.CENTERED, '1920x1080', 'centered, cut out of the middle'],
        [red, Style.WALLPAPER, '1920x1080', 'tiled, cut out of the middle'],
        [tall, Style.ZOOM, '1920x1080', 'a tall picture, zoom'],
        [tall, Style.SCALED, '540x1080', 'a tall picture, scaled'],
        [small, Style.ZOOM, '800x600', 'a small picture is not enlarged'],
        [small, Style.WALLPAPER, '800x600', 'a small picture, tiled'],
        [glass, Style.ZOOM, '1920x1080', 'a transparent picture'],
    ]) {
        const size = await sizeOf(file, style);
        check(size === expected, `${text}: ${size}, expected ${expected}`);
    }

    // What an extension loads by itself is the background's picture too
    setWallpaper(red);
    await until(() => background().isLoaded);
    const theirs = Meta.BackgroundImageCache.get_default().load(Gio.File.new_for_path(red));
    check(theirs.is_loaded() && theirs.get_texture().get_width() === 1920, 'the cache gives what is loaded');

    const svg = `${OUT}/small.svg`;
    GLib.file_set_contents(svg, '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="36">' +
        '<rect width="64" height="36" fill="#f00"/><rect width="32" height="36" fill="#0f0"/></svg>');
    const svgSize = await sizeOf(svg, Style.ZOOM);
    check(svgSize === '1920x1080', `an SVG of 64x36 is drawn at the monitor's size: ${svgSize}`);
    setWallpaper(svg);
    await wait(2500);
    const edge = [await color(957, 540), await color(962, 540)].join(' ');
    check(edge === '0,255,0 255,0,0', `and is sharp: ${edge}`);

    // A tile of 64 pixels, half red, half green, is drawn as large as it is
    const tile = `${OUT}/tile.svg`;
    GLib.file_set_contents(tile, '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">' +
        '<rect width="64" height="64" fill="#f00"/><rect width="32" height="64" fill="#0f0"/></svg>');
    setWallpaper(tile, 'wallpaper');
    await wait(2500);
    const tiles = [];
    for (const x of [930, 958, 962, 990, 994])
        tiles.push(await color(x, 540));
    check(tiles.join(' ') === '0,255,0 0,255,0 255,0,0 255,0,0 0,255,0', `tiles at their own size: ${tiles.join(' ')}`);

    const broken = `${OUT}/broken.png`;
    GLib.file_set_contents(broken, 'this is not a picture');
    check(await sizeOf(broken, Style.ZOOM) === 'none', 'a broken file is no picture');
    setWallpaper(broken);
    await wait(2500);
    check(await color(960, 540) === '0,0,255', 'and shows the color');

    for (const path of (GLib.getenv('SIZE_FILES') ?? '').split(' ').filter(p => p)) {
        const size = await sizeOf(path, Style.ZOOM);
        const [width, height] = size.split('x').map(Number);
        check(size !== 'none' && width <= 1920 && height <= 1080, `${GLib.path_get_basename(path)}: ${size}`);
    }

    setWallpaper(glass);
    await wait(2500);
    const through = (await color(960, 540)).split(',').map(Number);
    check(Math.abs(through[0] - 128) < 3 && Math.abs(through[2] - 127) < 3,
        `the color shows through a transparent picture: ${through}`);

    // Another monitor: the picture stays until the larger one is there
    setWallpaper(red);
    await wait(2500);
    const held = new WeakRef(background());
    const seen = new Set();
    let watching = true, looks = 0;
    const watch = (async () => {
        while (watching) {
            seen.add(await color(960, 300));
            looks++;
            await wait(5);
        }
    })();
    await wait(300);
    const remove = addMonitor('3840x2160');
    check(await until(() => Main.layoutManager.monitors.length === 2), 'a 4K monitor');
    await wait(3000);
    check(held.deref() === background(), 'the background is kept');
    const large = await sizeOf(red, Style.ZOOM);
    check(large === '3840x2160', `the picture for both monitors: ${large}`);
    const second = Main.layoutManager.monitors[1];
    const there = await color(second.x + second.width / 2, second.y + 300);
    check(there === '255,0,0', `the new monitor shows it: ${there}`);
    // A slideshow asks for its next picture while the monitor goes: the
    // background hasn't counted the monitors again yet.
    let next = null;
    const asks = Main.layoutManager.connect('monitors-changed',
        () => (next ??= background().load_image(Gio.File.new_for_path(tall), Style.ZOOM)));
    remove();
    check(await until(() => Main.layoutManager.monitors.length === 1), 'the 4K monitor goes');
    Main.layoutManager.disconnect(asks);
    await until(() => next?.is_loaded());
    const slide = next?.get_texture();
    check(slide?.get_width() === 1920 && slide.get_height() === 1080,
        `the next slide is for the monitor that is left: ${slide?.get_width()}x${slide?.get_height()}`);
    const [, log] = GLib.file_get_contents(`${OUT}/shell.log`);
    check(!new TextDecoder().decode(log).includes('meta_display_get_monitor_'), 'and no monitor that is gone was asked for');
    await wait(3000);
    const back = await sizeOf(red, Style.ZOOM);
    check(back === '1920x1080', `the picture for the monitor that is left: ${back}`);
    watching = false;
    await watch;
    check(seen.size === 1 && seen.has('255,0,0') && looks > 100,
        `never another color on the first monitor, ${looks} looks: ${[...seen].join(' ')}`);

    // Changing the file while it is shown
    picture('red.png', 6016, 3384, 0x00ff00ff);
    await wait(3500);
    check(await color(960, 540) === '0,255,0', 'a file that changes is read again');
}
