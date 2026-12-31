// SPDX-License-Identifier: GPL-2.0-or-later
// An icon is held with the mouse while the screen locks: the drag is over with
// the lock, nothing of it is seen on the lock screen, and nothing hangs on the
// pointer after the unlock.
//   bash tests/gnome-shell/shelf-arrange/run.sh OUT ../drag-at-lock/lock.js
import Clutter from 'gi://Clutter';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as L from '../shelf-arrange/lib.js';

let events = [];
for (const what of ['begin', 'end', 'cancelled'])
    Main.overview.connect(`item-drag-${what}`, () => events.push(what));
const dockIcons = () => Main.overview.dash._box.get_children().filter(c => c.child?._delegate?.app && c.visible).map(c => c.child);

async function held(what, icon, away) {
    const children = new Set(Main.uiGroup.get_children());
    events = [];
    const from = L.centre(L.rectOf(icon)), depth = Main.modalCount;
    await L.move(...from, 120);
    await L.press();
    await L.sleep(120);
    for (let i = 1; i <= 14; i++)
        await L.move(from[0] + away[0] * i / 14, from[1] + away[1] * i / 14, 40);
    L.check(`${what}: held, it is dragged`, events.join() === 'begin', events.join());
    const drawn = Main.uiGroup.get_children().filter(c => !children.has(c) && c.width > 0 && !c.reactive);

    Main.screenShield.activate(false);
    await L.until(() => Main.sessionMode.isLocked);
    L.check(`${what}: the drag ends with the lock`, events.join() === 'begin,cancelled,end', events.join());
    L.check(`${what}: nothing of it over the lock screen`, drawn.length > 0 && !drawn.some(a => a.get_stage?.()), `${drawn.length} drawn`);
    await L.move(600, 500, 60);
    await L.release();
    await L.sleep(400);
    await L.shot(`${what}-locked`.replaceAll(' ', '-'));
    Main.screenShield.deactivate(false);
    await L.until(() => !Main.sessionMode.isLocked && !Main.screenShield.active);
    await L.sleep(800);
    await L.move(900, 420, 60);
    await L.move(1000, 460, 60);
    await L.shot(`${what}-after`.replaceAll(' ', '-'));
    L.check(`${what}: no grab is left after the unlock`, Main.modalCount <= depth, `${Main.modalCount}, before ${depth}`);
    L.check(`${what}: said once`, events.join() === 'begin,cancelled,end', events.join());
    await L.release();
    if (global.stage.get_grab_actor())
        await L.key(Clutter.KEY_Escape);
}

async function work() {
    await L.waitForShelf();
    await held('dock', dockIcons()[2], [0, -260]);
    // Without a lock a drag is what it was.
    events = [];
    const from = L.centre(L.rectOf(dockIcons()[2]));
    await L.move(...from, 120);
    await L.press();
    await L.sleep(120);
    for (let i = 1; i <= 14; i++)
        await L.move(from[0], from[1] - 260 * i / 14, 40);
    await L.release();
    await L.sleep(900);
    L.check('afterwards a drag that is let go nowhere snaps back', events.join() === 'begin,cancelled,end', events.join());
}

/** What --automation-script calls; the Shell ends when it is over. */
export async function run() {
    await L.sleep(4000);
    await work().catch(e => L.check('ran without errors', false, `${e}\n${e.stack}`));
    L.finish('drag-at-lock');
}
