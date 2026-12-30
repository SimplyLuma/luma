// SPDX-License-Identifier: GPL-2.0-or-later
// Run only in a disposable compositor with private settings and buses.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as Scripting from 'resource:///org/gnome/shell/ui/scripting.js';
const out = GLib.getenv('LUMA_POLISH_OUTPUT'), results = [], observations = [];
const pause = async (ms = 200) => await Scripting.sleep(ms);
function check(name, ok) {
    results.push({name, ok: !!ok});
    if (!ok) throw new Error(name);
}
async function until(predicate) {
    for (let i = 0; i < 100; i++) { if (predicate()) return; await pause(100); }
    throw new Error('Dock scroll condition timed out');
}
function bounds(actor) {
    const [x, y] = actor.get_transformed_position();
    const [width, height] = actor.get_transformed_size();
    return {x, y, width, height, mapped: actor.mapped};
}
const DISPLAY = ['org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig', 'org.gnome.Mutter.DisplayConfig'];
function call(...args) {
    return new Promise((resolve, reject) => Gio.DBus.session.call(...args, null, Gio.DBusCallFlags.NONE, -1, null,
        (bus, result) => { try { resolve(bus.call_finish(result)); } catch (e) { reject(e); } }));
}
// The supported scale nearest to this one, on the only monitor.
async function scaleMonitor(wanted) {
    const [serial, [[[connector], modes]]] = (await call(...DISPLAY, 'GetCurrentState', null)).recursiveUnpack();
    const mode = modes.find(m => m[6]['is-current']) ?? modes[0];
    const scale = mode[5].reduce((a, b) => Math.abs(b - wanted) < Math.abs(a - wanted) ? b : a);
    await call(...DISPLAY, 'ApplyMonitorsConfig', new GLib.Variant('(uua(iiduba(ssa{sv}))a{sv})',
        [serial, 1, [[0, 0, scale, 0, true, [[connector, mode[0], {}]]]], {}]));
}
// A player on a connection of its own; nothing sounds.
async function playMusic() {
    const bus = await new Promise((resolve, reject) => Gio.DBusConnection.new_for_address(
        GLib.getenv('DBUS_SESSION_BUS_ADDRESS'), Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
        Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, null, null,
        (_, result) => { try { resolve(Gio.DBusConnection.new_for_address_finish(result)); } catch (e) { reject(e); } }));
    const read = (name, type) => `<property name="${name}" type="${type}" access="read"/>`;
    const player = {
        Identity: 'Dock scroll player', DesktopEntry: 'org.projectluma.DockScroll0', CanRaise: false,
        PlaybackStatus: 'Playing', CanGoNext: true, CanGoPrevious: true, CanPlay: true, CanPause: true, CanControl: true,
        Metadata: {
            'mpris:trackid': new GLib.Variant('o', '/fixture/track'),
            'xesam:title': new GLib.Variant('s', 'A song'), 'xesam:artist': new GLib.Variant('as', ['A singer']),
        },
        PlayPause() {}, Next() {}, Previous() {},
    };
    const exported = [
        `<node><interface name="org.mpris.MediaPlayer2">${read('Identity', 's')}${read('DesktopEntry', 's')}${read('CanRaise', 'b')}</interface></node>`,
        `<node><interface name="org.mpris.MediaPlayer2.Player">${read('PlaybackStatus', 's')}${read('Metadata', 'a{sv}')}${
            ['CanGoNext', 'CanGoPrevious', 'CanPlay', 'CanPause', 'CanControl'].map(name => read(name, 'b')).join('')}
            <method name="PlayPause"/><method name="Next"/><method name="Previous"/></interface></node>`,
    ].map(xml => Gio.DBusExportedObject.wrapJSObject(xml, player));
    exported.forEach(object => object.export(bus, '/org/mpris/MediaPlayer2'));
    const name = Gio.bus_own_name_on_connection(bus, 'org.mpris.MediaPlayer2.dock_scroll', Gio.BusNameOwnerFlags.NONE, null, null);
    return () => {
        Gio.bus_unown_name(name);
        exported.forEach(object => object.unexport());
    };
}
async function work() {
    await until(() => Main.shelf?._dockScroll && Main.shelf._dash?._box);
    const original = global.settings.get_strv('favorite-apps'), created = [];
    let reference = null;
    const pointer = global.stage.context.get_backend().get_default_seat()
        .create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
    try {
        const ids = [];
        for (let i = 0; i < 32; i++) {
            const id = `org.projectluma.DockScroll${i}.desktop`;
            const path = `${GLib.getenv('XDG_DATA_HOME')}/applications/${id}`;
            if (GLib.file_test(path, GLib.FileTest.EXISTS)) throw new Error('Fixture app already exists');
            GLib.file_set_contents(path, `[Desktop Entry]\nType=Application\nName=Dock scroll ${i}\nExec=/usr/bin/true\nIcon=utilities-terminal\nTerminal=false\n`);
            created.push(path); ids.push(id);
        }
        const targetId = 'org.projectluma.DrawerProbe.desktop'; ids.push(targetId);
        await until(() => ids.every(id => Shell.AppSystem.get_default().lookup_app(id)));
        global.settings.set_strv('favorite-apps', ids);
        const shelf = Main.shelf, scroll = shelf._dockScroll;
        await until(() => shelf._dash._box.get_children().filter(c => c.child?._delegate?.app).length >= ids.length);
        await pause(1000);
        const target = shelf._dash._box.get_children().find(c => c.child?._delegate?.app?.get_id() === targetId);
        const sample = name => {
            const a = scroll.hadjustment;
            const value = {name, offset: a.value, upper: a.upper, page: a.page_size,
                step: a.step_increment, viewport: bounds(scroll), target: bounds(target)};
            observations.push(value); return value;
        };
        const first = sample('before');
        check('dock has a real overflow range', first.upper > first.page + 1);
        const viewport = bounds(scroll);
        pointer.notify_absolute_motion(GLib.get_monotonic_time(), viewport.x + viewport.width / 2,
            viewport.y + viewport.height / 2);
        await pause();
        const wheel = async (direction, count = 12) => {
            for (let i = 0; i < count; i++) {
                pointer.notify_discrete_scroll(GLib.get_monotonic_time(), direction, Clutter.ScrollSource.WHEEL);
                await pause(60);
            }
            await pause();
        };
        reference = new St.ScrollView({width: first.page, height: 67,
            hscrollbar_policy: St.PolicyType.EXTERNAL, vscrollbar_policy: St.PolicyType.NEVER,
            enable_mouse_scrolling: true});
        const referenceContent = new St.BoxLayout();
        referenceContent.add_child(new St.Widget({width: first.upper, height: 67, reactive: true}));
        reference.set_child(referenceContent);
        Main.uiGroup.add_child(reference); reference.set_position(20, 20);
        await pause();
        const refBounds = bounds(reference);
        pointer.notify_absolute_motion(GLib.get_monotonic_time(), refBounds.x + refBounds.width / 2,
            refBounds.y + refBounds.height / 2);
        await pause(); await wheel(Clutter.ScrollDirection.RIGHT, 1);
        const nativeStep = reference.hadjustment.value;
        observations.push({name: 'native-scrollview-reference', offset: nativeStep,
            page: reference.hadjustment.page_size, upper: reference.hadjustment.upper});
        check('native reference has the same viewport and responds to one tick', nativeStep > 0 &&
            reference.hadjustment.page_size === first.page);
        reference.destroy(); reference = null;
        pointer.notify_absolute_motion(GLib.get_monotonic_time(), viewport.x + viewport.width / 2,
            viewport.y + viewport.height / 2);
        await pause(); await wheel(Clutter.ScrollDirection.DOWN, 1);
        const oneDown = sample('one-wheel-down');
        check('ordinary wheel matches one native scroll step', Math.abs(oneDown.offset - first.offset - nativeStep) < 1);
        await wheel(Clutter.ScrollDirection.DOWN, 11);
        const down = sample('wheel-down');
        check('wheel reaches the last pinned app', down.target.x >= down.viewport.x - 1 &&
            down.target.x + down.target.width <= down.viewport.x + down.viewport.width + 1);
        await wheel(Clutter.ScrollDirection.UP);
        check('reverse wheel returns to the first apps', sample('wheel-up').offset <= first.offset + 1);
        await wheel(Clutter.ScrollDirection.RIGHT, 1);
        const right = sample('one-horizontal-tick');
        check('horizontal wheel is applied once', Math.abs(right.offset - first.offset - nativeStep) < 1);
        pointer.notify_scroll_continuous(GLib.get_monotonic_time(), 0, 1,
            Clutter.ScrollSource.FINGER, Clutter.ScrollFinishFlags.NONE);
        await pause();
        check('smooth vertical input advances the horizontal dock', sample('smooth-down').offset > right.offset);
        await wheel(Clutter.ScrollDirection.DOWN);
        const last = bounds(target);
        pointer.notify_absolute_motion(GLib.get_monotonic_time(), last.x + last.width / 2, last.y + last.height / 2);
        await pause();
        pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.PRESSED);
        await pause(50);
        pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
        const app = Shell.AppSystem.get_default().lookup_app(targetId);
        await until(() => app.get_windows().length > 0);
        check('pointer activates the formerly clipped pinned app', app.get_windows().length > 0);
        for (const window of app.get_windows()) window.delete(global.get_current_time());
        await until(() => app.get_windows().length === 0);
        check('activated fixture window closes normally', app.get_windows().length === 0);

        // Open but not pinned: at the end of the dock, in sight without scrolling.
        const items = () => shelf._dash._box.get_children().filter(c =>
            c.child?._delegate?.app && !c.animatingOut);
        const item = () => items().find(c => c.child._delegate.app.get_id() === targetId);
        const inSight = i => {
            const tile = i && bounds(i), strip = bounds(scroll);
            return !!tile && tile.width > 1 && !i.child.get_effect('luma-edge-fade') && !i.child.has_clip && tile.x >= strip.x - 1 &&
                tile.x + tile.width <= strip.x + strip.width + 1;
        };
        const over = async () => {
            const strip = bounds(scroll);
            pointer.notify_absolute_motion(GLib.get_monotonic_time(), strip.x + strip.width / 2,
                strip.y + strip.height / 2);
            await pause();
        };
        const away = async () => {
            pointer.notify_absolute_motion(GLib.get_monotonic_time(), 5, 5);
            await pause(600);
        };
        const open = async () => {
            app.activate();
            await until(() => item() && app.get_windows().length > 0);
            await pause(1000);
        };
        const close = async () => {
            for (const window of app.get_windows()) window.delete(global.get_current_time());
            await until(() => app.get_windows().length === 0);
            await pause(800);
        };
        global.settings.set_strv('favorite-apps', ids.filter(id => id !== targetId));
        await until(() => !item());
        await over();
        scroll.hadjustment.value = 0;
        await open();
        check('an open app that is not pinned is in sight, and nothing moved under the pointer',
            scroll.hadjustment.value === 0 && inSight(item()));
        await wheel(Clutter.ScrollDirection.DOWN);
        const end = items().filter(i => i !== item()).at(-1);
        check('it stays while the pinned ones scroll, the last of them beside it',
            inSight(item()) && inSight(end) && bounds(end).x < bounds(item()).x);
        items()[0].child.grab_key_focus();
        await pause(500);
        check('the keyboard brings the first app back into sight', inSight(items()[0]));
        end.child.grab_key_focus();
        await pause(500);
        check('and the last', inSight(end) && inSight(item()));
        global.stage.set_key_focus(null);
        const {x, y, width, height} = bounds(items()[0]);
        check('a pinned app scrolled away is not in the way of the pointer',
            !items()[0].contains(global.stage.get_actor_at_pos(Clutter.PickMode.REACTIVE, x + width / 2, y + height / 2)));
        await away();
        await close();

        // The app in front comes into sight, once.
        const pinned = ids.filter(id => id !== targetId);
        global.settings.set_strv('favorite-apps', [...pinned, targetId]);
        await until(() => items().length === ids.length);
        await pause(800);
        scroll.hadjustment.value = 0;
        await open();
        await until(() => inSight(item()));
        check('a pinned app that comes to the front comes into sight', inSight(item()));
        scroll.hadjustment.value = 0;
        await pause(1000);
        check('the person may scroll away from it', scroll.hadjustment.value === 0);
        await close();

        // Fewer apps: they get smaller together until all of them fit.
        const work = () => {
            const area = Main.layoutManager.getWorkAreaForMonitor(Main.layoutManager.primaryIndex);
            return [area.x, area.y, area.width, area.height].join();
        };
        const size = () => Math.round(items()[0].child._delegate.icon.icon.natural_width);
        const all = () => items().every(inSight) && !shelf._dockScrolls;
        const pins = async count => {
            global.settings.set_strv('favorite-apps', pinned.slice(0, count));
            await until(() => items().length === count);
            await pause(1000);
        };
        await pins(8);
        const area = work();
        check('with room every icon has the full size', size() === 40 && all());
        let count = 18;
        while (size() === 40 && count < pinned.length) await pins(++count);
        await pins(count + 2);
        const before = size();
        observations.push({name: 'sizes', count: count + 2, before});
        check('without it they are smaller and all in sight', before < 40 && before >= 32 && all());
        check('the folders are as large as the apps', shelf.dockFolders.rail.get_children()
            .filter(tile => tile.visible).every(tile => Math.round(tile._mark.width) === before));
        await over();
        await open();
        check('an app that opens changes no size under the pointer', size() === before && inSight(item()));
        await away();
        await until(() => size() < before);
        await pause(500);
        check('but when it has left, and all are in sight again', all());
        await close();
        check('closed, they are as large as before', size() === before && all());
        check('no window was moved: the work area is the same', work() === area);

        // Little room, music, few apps: the music island is there or it isn't.
        // What stands beside the dock grows until there is no room for it.
        const settings = St.Settings.get(), look = new Gio.Settings({schema_id: 'org.gnome.desktop.interface'});
        const wide = Main.layoutManager.primaryMonitor.width;
        await pins(5);
        await scaleMonitor(5 / 3);
        await until(() => Main.layoutManager.primaryMonitor.width < wide * 0.7);
        look.set_boolean('enable-animations', true);
        settings.uninhibit_animations();
        await until(() => settings.enable_animations);
        const stop = await playMusic(), island = shelf.getIsland('media'), beside = shelf.getIsland('clock');
        await until(() => shelf._media.eligible && island.visible);
        const music = [];
        for (let room = 120; room <= 280; room += 20) {
            beside.margin_left = room;
            await pause(500);
            let turns = 0;
            const watch = island.connect('notify::visible', () => turns++);
            await pause(500);
            island.disconnect(watch);
            music.push({room, turns, visible: island.visible, tile: shelf._dockTile});
        }
        observations.push({name: 'music', width: Main.layoutManager.primaryMonitor.width, music});
        beside.margin_left = 0;
        stop();
        settings.inhibit_animations();
        look.reset('enable-animations');
        check('with little room the music island stays or goes, once', music[0].visible &&
            !music.at(-1).visible && music.every(({turns}) => turns === 0));
    } finally {
        reference?.destroy();
        global.settings.set_strv('favorite-apps', original);
        for (const path of created) Gio.File.new_for_path(path).delete(null);
        await pause(); pointer.run_dispose();
    }
}
export function init() {}
export async function run() {
    let error = null;
    await work().catch(e => { logError(e); error = e.message; });
    GLib.file_set_contents(`${out}/result.json`, JSON.stringify({pass: !error, results, observations, error}));
}
