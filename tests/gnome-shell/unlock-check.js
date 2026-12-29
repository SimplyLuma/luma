// SPDX-License-Identifier: GPL-2.0-or-later
// The password check of the lock screen (0481). The Shell's own
// ShellUserVerifier runs here against a pretend GDM whose answers arrive when
// the test says so: a check that was replaced while its channel was opening
// must not take over, and the prompt never waits without a running check.
// Run: gjs -m unlock-check.js js/gdm/util.js js/gdm/batch.js
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const [source, batch] = globalThis.ARGV;
let failures = 0;
function same(got, wanted, message) {
    const good = JSON.stringify(got) === JSON.stringify(wanted);
    print(`${good ? 'ok' : 'FAIL'} - ${message}${good ? '' : `: ${JSON.stringify(got)}, not ${JSON.stringify(wanted)}`}`);
    failures += good ? 0 : 1;
}

class Emitter {
    handlers = new Map();
    next = 1;
    connect(name, handler) {
        this.handlers.set(this.next, [name, handler, null]);
        return this.next++;
    }

    connectObject(...args) {
        const owner = args.pop();
        for (let i = 0; i < args.length; i += 2)
            this.handlers.set(this.next++, [args[i], args[i + 1], owner]);
    }

    disconnect(id) {
        this.handlers.delete(id);
    }

    disconnectObject(owner) {
        for (const [id, row] of this.handlers) {
            if (row[2] === owner)
                this.handlers.delete(id);
        }
    }

    emit(name, ...args) {
        for (const [, handler] of [...this.handlers.values()].filter(row => row[0] === name))
            handler(this, ...args);
    }
}

// One channel to GDM, as the daemon keeps it: opening another closes it.
class Channel extends Emitter {
    services = [];
    answers = [];
    cancels = 0;
    closed = false;
    connection = Object.assign(new Emitter(), {is_closed: () => this.closed});
    startWaits = null;
    startFails = null;

    get_connection() {
        return this.connection;
    }

    close() {
        this.closed = true;
        this.connection.emit('closed');
    }

    async call_begin_verification_for_user(service) {
        if (this.closed)
            throw new GLib.Error(Gio.IOErrorEnum, Gio.IOErrorEnum.CLOSED, 'The connection is closed');
        this.services.push(service);
        if (this.startWaits)
            await this.startWaits.promise;
        if (this.startFails)
            throw this.startFails;
        this.emit('conversation-started', service);
        this.emit('secret-info-query', service, 'Password: ');
    }

    async call_answer_query(service, answer) {
        if (this.closed)
            throw new GLib.Error(Gio.IOErrorEnum, Gio.IOErrorEnum.CLOSED, 'The connection is closed');
        this.answers.push(answer);
        await null;
    }

    call_cancel_sync() {
        if (this.closed)
            throw new GLib.Error(Gio.IOErrorEnum, Gio.IOErrorEnum.CLOSED, 'The connection is closed');
        this.cancels++;
    }
}

const client = {
    opening: [],
    open_reauthentication_channel(user, cancellable) {
        const {promise, resolve, reject} = Promise.withResolvers();
        this.opening.push({resolve, reject, cancellable});
        return promise;
    },
};

const settings = {
    connect: () => 0, connectObject() {}, disconnectObject() {}, run_dispose() {}, get_int: () => 3,
    get_boolean: key => key === 'enable-password-authentication',
};
const manager = Object.assign(new Emitter(), {token: null});
globalThis.fakes = {
    Clutter: {}, Main: {}, SmartcardManager: {},
    Gdm: {Client: {prototype: {}}, UserVerifierProxy: {prototype: {}}, UserVerifierChoiceListProxy: {prototype: {}}},
    Gio: new Proxy(Gio, {
        get(target, name) {
            if (name === 'DBusInterfaceInfo')
                return {new_for_xml: () => ({name: 'fake'})};
            if (name === '_promisify')
                return () => {};
            if (name === 'Settings')
                return function () { return settings; };
            return target[name];
        },
    }),
    Signals: {EventEmitter: class extends Emitter {
        emit(name, ...args) {
            for (const [, handler] of [...this.handlers.values()].filter(row => row[0] === name))
                handler(this, ...args);
        }
    }},
    OVirt: {SERVICE_NAME: 'ovirt', getOVirtCredentialsManager: () => manager},
    Vmware: {SERVICE_NAME: 'vmware', getVmwareCredentialsManager: () => manager},
    Params: {parse: (params, defaults) => ({...defaults, ...params})},
    loadInterfaceXML: () => '',
    logErrorUnlessCancelled() {},
};
globalThis._ = text => text;
globalThis.logError = () => {};
globalThis.log = () => {};

async function load(path, change = text => text) {
    let text = new TextDecoder().decode(GLib.file_get_contents(path)[1])
        .replace(/^import GObject from .*$/gm, '')
        .replace(/^import GLib from .*$/gm, "import GLib from 'gi://GLib';")
        .replace(/^import \{(\w+)\} from .*$/gm, 'const $1 = globalThis.fakes.$1;')
        .replace(/^import (?:\* as )?((?!GLib)\w+) from .*$/gm, 'const $1 = globalThis.fakes.$1;');
    text = change(text);
    const [file, stream] = Gio.File.new_tmp('unlock-check-XXXXXX.js');
    stream.get_output_stream().write_all(text, null);
    stream.close(null);
    const module = await import(file.get_uri());
    file.delete(null);
    return module;
}
globalThis.fakes.Batch = await load(batch);
const {ShellUserVerifier} = await load(source);

const rest = (ms = 0) => new Promise(resolve =>
    GLib.timeout_add_once(GLib.PRIORITY_LOW, ms, resolve));

// The prompt, as authPrompt.js drives its verifier on the lock screen.
function start() {
    client.opening = [];
    const prompt = {
        asks: null, unlocked: 0, failed: 0, preemptive: null,
        verifier: new ShellUserVerifier(client, {reauthenticationOnly: true}),
        reset() {
            this.verifier.cancel();
            this.asks = null;
            this.preemptive = null;
            this.verifier.begin('ann', new globalThis.fakes.Batch.Hold());
        },
        answer(password) {
            if (this.asks)
                this.verifier.answerQuery(this.asks, password);
            else
                this.preemptive = password;
        },
        open(channel) {
            client.opening.shift().resolve(channel);
            return rest();
        },
    };
    prompt.verifier.connect('ask-question', (_v, service) => {
        prompt.asks = service;
    });
    prompt.verifier.connect('show-message', (_v, service, text, type, resolver) => resolver?.());
    prompt.verifier.connect('verification-failed', () => {
        prompt.asks = null;
        prompt.failed++;
    });
    prompt.verifier.connect('verification-complete', () => prompt.unlocked++);
    prompt.verifier.connect('reset', () => prompt.reset());
    return prompt;
}

async function main() {
    // The fault: the first check's channel is open, but what waits for it goes
    // on only after the lock was reported as idle and the check begun again.
    let prompt = start();
    let [old, now] = [new Channel(), new Channel()];
    prompt.reset();
    const first = client.opening.shift();
    first.resolve(old);
    prompt.reset();
    await prompt.open(now);
    old.close();
    await rest();
    same([old.services, now.services], [[], ['gdm-password']], 'one check runs, the newest one');
    prompt.answer('secret');
    await rest();
    same([old.answers, now.answers], [[], ['secret']], 'the password goes to the running check');
    now.emit('verification-complete', 'gdm-password');
    same(prompt.unlocked, 1, 'the running check unlocks');

    // The other order: the late one is really late.
    prompt = start();
    [old, now] = [new Channel(), new Channel()];
    prompt.reset();
    const late = client.opening.shift();
    prompt.reset();
    await prompt.open(now);
    late.resolve(old);
    await rest();
    old.emit('verification-complete', 'gdm-password');
    same([old.services, prompt.unlocked], [[], 0], 'a replaced check starts nothing and unlocks nothing');
    prompt.answer('secret');
    await rest();
    same(now.answers, ['secret'], 'and takes no password');

    // Replaced while the service starts.
    prompt = start();
    [old, now] = [new Channel(), new Channel()];
    old.startWaits = Promise.withResolvers();
    prompt.reset();
    await prompt.open(old);
    prompt.reset();
    await prompt.open(now);
    old.startWaits.resolve();
    await rest();
    same([old.cancels, now.services.length, prompt.verifier._activeServices.has('gdm-password')],
        [1, 1, true], 'a service that starts late changes nothing of the next check');
    old.emit('verification-complete', 'gdm-password');
    old.emit('secret-info-query', 'gdm-password', 'Password: ');
    same([prompt.unlocked, prompt.failed], [0, 0], 'and the success of the one before unlocks nothing');

    // Begun again without being cancelled first.
    prompt = start();
    [old, now] = [new Channel(), new Channel()];
    prompt.reset();
    await prompt.open(old);
    prompt.verifier.begin('ann', new globalThis.fakes.Batch.Hold());
    await prompt.open(now);
    old.emit('verification-complete', 'gdm-password');
    same([prompt.unlocked, now.services], [0, ['gdm-password']], 'of two checks only the newest unlocks');

    // An answer that was still waiting when the check was replaced.
    prompt = start();
    [old, now] = [new Channel(), new Channel()];
    prompt.reset();
    await prompt.open(old);
    prompt.answer('secret');
    prompt.reset();
    await prompt.open(now);
    same([old.answers, now.answers], [[], []], 'a password is not carried over to another check');

    // GDM closed the channel: say so, begin again, and cancelling still works.
    prompt = start();
    [old, now] = [new Channel(), new Channel()];
    prompt.reset();
    await prompt.open(old);
    old.close();
    prompt.reset();
    await prompt.open(now);
    same(now.services, ['gdm-password'], 'cancelling a check whose channel is closed begins another');

    prompt = start();
    [old, now] = [new Channel(), new Channel()];
    prompt.reset();
    await prompt.open(old);
    prompt.answer('secret');
    old.close();
    await rest(2600);
    same([client.opening.length, prompt.failed > 0, prompt.unlocked], [1, true, 0], 'a closed channel leads to a new check');
    if (client.opening.length)
        await prompt.open(now);
    prompt.answer('secret');
    await rest();
    same([now.services, now.answers], [['gdm-password'], ['secret']], 'which takes the password');

    prompt = start();
    [old, now] = [new Channel(), new Channel()];
    old.closed = true;
    prompt.reset();
    await prompt.open(old);
    await rest(2600);
    await prompt.open(now);
    same([old.services, now.services], [[], ['gdm-password']], 'a channel that opens closed leads to a new check');

    // What a cancelled check had to say isn't shown for the next one.
    prompt = start();
    [old, now] = [new Channel(), new Channel()];
    prompt.reset();
    await prompt.open(old);
    old.close();
    prompt.reset();
    same([prompt.verifier.hasPendingMessages, client.opening.length], [false, 1], 'a message of a cancelled check is dropped');
    await rest(2600);
    same(client.opening.length, 1, 'and only one check begins again');

    // The check is over: nothing asks, and what fails now undoes nothing.
    prompt = start();
    now = new Channel();
    prompt.reset();
    await prompt.open(now);
    now.emit('verification-complete', 'gdm-password');
    now.closed = true;
    prompt.answer('secret');
    await rest();
    same([prompt.unlocked, prompt.failed], [1, 0], 'an answer that fails after the success undoes nothing');
    prompt.verifier.clear();
    prompt.verifier.answerQuery('gdm-password', 'secret');
    await rest();
    same([now.answers, prompt.failed], [[], 0], 'an answer without a check goes nowhere');

    // Any error at the start, of whatever kind, leads to a new check too.
    for (const [error, what] of [[new TypeError('x is null'), 'an error of the code'],
        [new GLib.Error(Gio.IOErrorEnum, Gio.IOErrorEnum.FAILED, 'no worker'), 'an error of GDM']]) {
        prompt = start();
        [old, now] = [new Channel(), new Channel()];
        old.startFails = error;
        prompt.reset();
        await prompt.open(old); // eslint-disable-line no-await-in-loop
        await rest(2600); // eslint-disable-line no-await-in-loop
        same([client.opening.length, prompt.unlocked], [1, 0], `${what} leads to a new check`);
    }

    // Wrong passwords: counted, tried again on the same channel, never in.
    prompt = start();
    now = new Channel();
    prompt.reset();
    await prompt.open(now);
    for (let i = 1; i <= 4; i++) {
        prompt.answer('wrong');
        await rest(); // eslint-disable-line no-await-in-loop
        now.emit('conversation-stopped', 'gdm-password');
        await rest(); // eslint-disable-line no-await-in-loop
    }
    same([now.answers.length, now.services.length, prompt.verifier._failCounter, prompt.failed, prompt.unlocked],
        [4, 5, 4, 4, 0], 'wrong passwords are counted and asked for again');
    await rest();
}

await Promise.race([main(), rest(60000).then(() => {
    throw new Error('the test did not finish');
})]).catch(e => {
    print(`FAIL - ${e}\n${e.stack}`);
    failures++;
});
if (failures)
    imports.system.exit(1);
print('unlock check: all good');
