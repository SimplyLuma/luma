// SPDX-License-Identifier: GPL-2.0-or-later
// Which app counts as used (0439, lumaAppUseModel.js).
// Run: gjs -m app-use-policy.js js/ui/lumaAppUseModel.js (node too)
const gjs = typeof globalThis.ARGV !== 'undefined';
const [file] = gjs ? globalThis.ARGV : process.argv.slice(2);
const path = file.startsWith('/') ? file
    : `${gjs ? (await import('gi://GLib')).default.get_current_dir() : process.cwd()}/${file}`;
const {AppUse, ENTER_GRACE_MS, POINTER_SETTLE_MS, QUIET_MS, RETURN_GRACE_MS, SETTLE_MS} = await import(`file://${path}`);

let failed = 0;
function check(what, got, wanted) {
    if (JSON.stringify(got) === JSON.stringify(wanted))
        return;
    failed++;
    console.error(`${what}: ${JSON.stringify(got)}, expected ${JSON.stringify(wanted)}`);
}

// The person: presses and waits, with Mutter's idle watch and one-shot active watch.
class Person {
    constructor(pointer = true) {
        this.up = 1_000_000;
        this.last = this.up;
        this.slept = 0;
        this.armed = false;
        this.changes = 0;
        this.use = new AppUse({
            clock: () => ({up: this.up, boot: this.up + this.slept}),
            idle: () => this.up - this.last,
            watch: (on, settle) => {
                this.armed = on;
                this.armedAt = settle ? this.up + (pointer ? POINTER_SETTLE_MS : SETTLE_MS) : this.up;
            },
            returnGrace: () => pointer ? RETURN_GRACE_MS : ENTER_GRACE_MS,
            changed: () => this.changes++,
        });
    }

    wait(ms) {
        const before = this.up - this.last;
        this.up += ms;
        if (before < QUIET_MS && before + ms >= QUIET_MS) {
            const end = this.up;
            this.up = this.last + QUIET_MS;
            this.use.quiet();
            this.up = end;
        }
        return this;
    }

    press() {
        this.last = this.up;
        if (this.armed && this.up >= this.armedAt) {
            this.armed = false;
            this.use.input();
        }
        return this;
    }

    open(app, chosen = true) {
        this.use.front(app && {app, sandbox: ''}, chosen);
        return this;
    }

    used(app) {
        return this.use.read().apps.find(row => row.app === app)?.used?.[0] ?? null;
    }
}

let p = new Person().press().open('a');
p.wait(2000).press().wait(5000).press().open('b');
check('worked in, then left', p.used('a'), p.up);
check('only just opened', p.used('b'), null);

p = new Person().press().open('a').wait(80).press().wait(5000).press().wait(300).open('b');
check('the keys that chose it let go, looked at, left', p.used('a'), null);

p = new Person(false).press().open('a').wait(800).press().wait(1800).press().open(null);
check('a quick tap on a phone, then home', p.used('a'), p.up);

p = new Person().press().open('a').wait(20_000).press().open(null);
check('looked at; the only input left it', p.used('a'), null);

p = new Person().press().open('a').wait(1000).press();
const tick = p.up;
p.wait(10 * 60_000);
check('one press and it stayed in front', p.used('a'), tick);
p.wait(12 * 3_600_000).press().wait(3000).press().open('b');
check('left open overnight, then straight to another app', p.used('a'), tick);

p = new Person().press().open('a').wait(1000).press().wait(3_600_000).press().wait(30_000).press().open('b');
check('came back and went on working', p.used('a'), p.up);

p = new Person(false).press().open('a').wait(1000).press().open(null).wait(60_000).press().open('a', false).wait(500).press();
p.wait(2500).press().open(null);
check('a phone unlocked, one tick, locked', p.used('a'), p.up);

p = new Person().press().open('a').wait(1000).press().wait(5000).press();
const typed = p.up;
p.use.suspend();
p.slept += 8 * 3_600_000;
p.press().wait(1000).press().open('b');
check('a sleep with the app in front', p.use.read().apps[0].used, [typed, typed]);

p = new Person().press().open('a');
const changes = p.changes;
for (let i = 0; i < 1000; i++)
    p.wait(500).press();
check('typing wakes nobody', p.changes, changes);
check('read while in use', p.used('a'), p.up);
p.open('a');
check('the same app again is no change', p.changes, changes);

p = new Person().press();
for (let i = 0; i < 400; i++)
    p.open(`app${i}`).wait(5000).press().wait(2000);
check('the list ends somewhere', p.use.read().apps.length, 256);
check('and keeps the newest', p.use.read().apps.at(-1).app, 'app399');

p = new Person().open('a').wait(70_000).press().open('b').wait(500_000).open('a').wait(10);
const row = p.use.read().apps.find(r => r.app === 'a');
check('in front since it came back, not since the first time', row.front[0] - row.since, 10);

if (failed)
    throw new Error(`${failed} checks failed`);
console.log('app use policy: ok');
