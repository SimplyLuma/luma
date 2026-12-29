// SPDX-License-Identifier: GPL-2.0-or-later
// The icon of the calendar shows today (0482). The Shell's own CalendarIcon
// runs here on the icon theme's own drawing, with a pretend clock.
// Run: gjs -m calendar-icon.js js/ui/lumaCalendarIcon.js path/to/calendar.svg
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const [source, artwork] = globalThis.ARGV;
let failures = 0;
function same(got, wanted, message) {
    const good = JSON.stringify(got) === JSON.stringify(wanted);
    print(`${good ? 'ok' : 'FAIL'} - ${message}${good ? '' : `: ${JSON.stringify(got)}, not ${JSON.stringify(wanted)}`}`);
    failures += good ? 0 : 1;
}

class Emitter {
    handlers = [];
    connectObject(...args) {
        args.pop();
        for (let i = 0; i < args.length; i += 2)
            this.handlers.push([args[i], args[i + 1]]);
    }

    emit(name) {
        this.handlers.filter(row => row[0] === name).forEach(row => row[1]());
    }
}

const directory = GLib.dir_make_tmp('calendar-icon-XXXXXX');
let now = GLib.DateTime.new_local(2026, 12, 27, 23, 59, 0);
let clock = null;
let changes = 0;
let theme = artwork;
const app = {
    app_info: {get_icon: () => 'org.projectluma.Calendar'},
    icon: null,
    set_live_icon(icon) {
        changes += icon?.get_file().get_path() === this.icon?.get_file().get_path() ? 0 : 1;
        this.icon = icon;
    },
};
let installed = app;
const system = Object.assign(new Emitter(), {
    lookup_app: id => id === 'org.projectluma.Calendar.desktop' ? installed : null,
});
const themes = new Emitter();
globalThis.fakes = {
    Gio,
    GLib: new Proxy(GLib, {
        get(target, name) {
            if (name === 'get_user_runtime_dir')
                return () => directory;
            if (name === 'DateTime')
                return {new_now_local: () => now};
            return target[name];
        },
    }),
    GnomeDesktop: {WallClock: class extends Emitter {
        constructor() {
            super();
            clock = this;
        }
    }},
    Shell: {AppSystem: {get_default: () => system}},
    St: {IconTheme: function () {
        return Object.assign(themes, {lookup_by_gicon: () => ({get_filename: () => theme})});
    }},
};
const problems = [];
globalThis.logError = error => problems.push(`${error}`);

const text = new TextDecoder().decode(GLib.file_get_contents(source)[1])
    .replace(/^import (\w+) from .*$/gm, 'const $1 = globalThis.fakes.$1;');
const [file, stream] = Gio.File.new_tmp('calendar-icon-XXXXXX.js');
stream.get_output_stream().write_all(text, null);
stream.close(null);
const {CalendarIcon, drawDate} = await import(file.get_uri());
file.delete(null);

const svg = new TextDecoder().decode(GLib.file_get_contents(artwork)[1]);
const written = drawing => [...drawing.matchAll(/<text x="512" y="(\d+)"[^>]*>([^<]*)<\/text>/g)].map(m => [m[1], m[2]]);
const shown = () => written(new TextDecoder().decode(app.icon.load_contents?.(null)[1] ??
    GLib.file_get_contents(app.icon.get_file().get_path())[1])).map(row => row[1]);

same(written(drawDate(svg, 'Mon', '28')), [['338', 'MON'], ['758', '28'], ['758', '28']],
    'the theme names the places of the weekday, the day and its shadow');
same(/<(path|circle)/.test(drawDate(svg, 'Mon', '28').replace(/<defs>[\s\S]*<\/defs>/, '')), false,
    'nothing of the drawing without a date is left');
same(written(drawDate(svg, 'pon.', '1'))[0][1], 'PON', 'a point after the weekday is left out');
same(drawDate(svg, 'الاثنين', '1').match(/y="338" font-size="([\d.]+)"/)[1], '58.8', 'a long weekday is written smaller');
same(drawDate('<svg viewBox="0 0 1 1"><g><text>27</text></g></svg>', 'Mon', '28'), null,
    'a drawing without those places stays as it is');

globalThis.calendar = new CalendarIcon();
const weekday = date => date.format('%a').replace(/\.$/, '').toLocaleUpperCase();
same(shown(), [weekday(now), '27', '27'], 'the day at the start');
clock.emit('notify::clock');
same(changes, 1, 'nothing is drawn again on the same day');

now = GLib.DateTime.new_local(2026, 12, 28, 0, 0, 0);
clock.emit('notify::clock');
same([...shown(), changes], [weekday(now), '28', '28', 2], 'midnight');
now = GLib.DateTime.new_local(2027, 1, 3, 9, 0, 0);
clock.emit('notify::clock');
same(shown()[1], '3', 'after days of sleep, or with the clock set');
now = GLib.DateTime.new_local(2027, 1, 2, 23, 0, 0);
clock.emit('notify::timezone');
same(shown()[1], '2', 'a time zone where it is still the day before');

installed = null;
system.emit('installed-changed');
now = GLib.DateTime.new_local(2027, 1, 4, 0, 0, 0);
clock.emit('notify::clock');
app.icon = null;
installed = app;
system.emit('installed-changed');
same(shown()[1], '4', 'the calendar removed and installed again');

const [plain] = [GLib.build_filenamev([directory, 'plain.svg'])];
GLib.file_set_contents(plain, '<svg viewBox="0 0 1 1"><g><path d="M0 0"/></g></svg>');
theme = plain;
themes.emit('changed');
same(app.icon, null, 'another icon theme keeps its own icon');
theme = artwork;
themes.emit('changed');
same(shown()[1], '4', 'and back');

const folder = Gio.File.new_for_path(directory).get_child('gnome-shell');
const names = [...folder.enumerate_children('standard::name', Gio.FileQueryInfoFlags.NONE, null)];
same(names.length <= 2, true, 'the drawings of earlier days are removed');
same(problems, [], 'no errors');
names.forEach(info => folder.get_child(info.get_name()).delete(null));
folder.delete(null);
GLib.unlink(plain);
GLib.rmdir(directory);

if (failures)
    imports.system.exit(1);
print('calendar icon: all good');
