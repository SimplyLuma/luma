// SPDX-License-Identifier: Apache-2.0
// What the engine needs from the browser: USB and downloads. No layout, no
// text; a page brings its own `person` (see index.html).

const FASTBOOT = { classCode: 0xff, subclassCode: 0x42, protocolCode: 0x03 };
// 1 MiB at a time, four on their way. Chrome on Linux fails above 16 MiB in
// total, and 16 KiB one by one reaches a tenth of the speed.
const PIECE = 1 << 20;
const IN_FLIGHT = 4;

const wait = ms => new Promise(done => setTimeout(done, ms));
const fault = (kind, message = '') => Object.assign(new Error(message), { kind });

function limited(promise, ms) {
  let timer;
  const late = new Promise((_, no) => { timer = setTimeout(() => no(fault('timeout')), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

function endpoints(device) {
  for (const c of device.configurations)
    for (const i of c.interfaces)
      for (const a of i.alternates)
        if (a.interfaceClass === 0xff && a.interfaceSubclass === 0x42 && a.interfaceProtocol === 0x03) {
          const way = d => a.endpoints.find(e => e.direction === d && e.type === 'bulk')?.endpointNumber;
          return { configuration: c.configurationValue, interface: i.interfaceNumber, out: way('out'), in: way('in') };
        }
  return null;
}

export class WebUsb {
  static available() { return 'usb' in navigator; }

  // Must be called from a click. The browser asks which phone, and remembers it.
  static async choose() {
    try { return await navigator.usb.requestDevice({ filters: [FASTBOOT] }); }
    catch (e) { if (e.name === 'NotFoundError') return null; throw e; }
  }

  #ids = new WeakMap(); #next = 1; #open = null;

  #id(device) {
    if (!this.#ids.has(device)) this.#ids.set(device, String(this.#next++));
    return this.#ids.get(device);
  }

  async #devices() { return (await navigator.usb.getDevices()).filter(endpoints); }

  async phones() {
    return (await this.#devices()).map(d => ({ id: this.#id(d), serial: d.serialNumber || undefined }));
  }

  async open(id, reset) {
    const device = (await this.#devices()).find(d => this.#id(d) === id);
    if (!device) throw fault('gone');
    const ends = endpoints(device);
    try {
      await device.open();
      // Not possible on every system; opening anew then has to do.
      if (reset) await device.reset().catch(() => {});
      if (!device.opened) await device.open();
      if (device.configuration?.configurationValue !== ends.configuration) await device.selectConfiguration(ends.configuration);
      await device.claimInterface(ends.interface);
    } catch (e) {
      await wait(300);
      if (!(await this.#devices()).includes(device)) throw fault('gone');
      throw fault(['SecurityError', 'NetworkError'].includes(e.name) ? 'denied' : 'other', e.message);
    }
    this.#open = { device, ends };
  }

  async close() {
    const o = this.#open;
    this.#open = null;
    // Also ends a transfer that nobody waits for any more.
    if (o?.device.opened) await o.device.close().catch(() => {});
  }

  async #transfer(work, ms) {
    const o = this.#open;
    if (!o) throw fault('other', 'not open');
    try { return await limited(work(o), ms); }
    catch (e) {
      if (e.kind) throw e;
      await wait(300);
      throw (await this.#devices()).includes(o.device) ? fault('other', e.message) : fault('gone');
    }
  }

  send(data, ms) {
    return this.#transfer(async ({ device, ends }) => {
      const going = [];
      const check = r => { if (r.status !== 'ok') throw new Error(`transfer: ${r.status}`); };
      for (let at = 0; at < data.length; at += PIECE) {
        const one = device.transferOut(ends.out, data.subarray(at, at + PIECE));
        // When the cable is out they all fail; the first one is reported.
        one.catch(() => {});
        going.push(one);
        if (going.length >= IN_FLIGHT) check(await going.shift());
      }
      (await Promise.all(going)).forEach(check);
    }, ms);
  }

  receive(ms) {
    return this.#transfer(async ({ device, ends }) => {
      const r = await device.transferIn(ends.in, 4096);
      if (r.status !== 'ok') throw new Error(`transfer: ${r.status}`);
      return new Uint8Array(r.data.buffer, r.data.byteOffset, r.data.byteLength);
    }, ms);
  }
}

// A server that doesn't say how much it sends is stopped at the limit.
async function body(r, max) {
  if (r.headers.has('Content-Length') || !r.body) {
    const data = new Uint8Array(await r.arrayBuffer());
    if (data.length > max) throw fault('never', 'larger than announced');
    return data;
  }
  const parts = [];
  let size = 0;
  for (const reader = r.body.getReader(); ;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > max) { reader.cancel().catch(() => {}); throw fault('never', 'larger than announced'); }
    parts.push(value);
  }
  const data = new Uint8Array(size);
  let at = 0;
  for (const p of parts) { data.set(p, at); at += p.length; }
  return data;
}

export class BrowserNet {
  async fetch(url, from, length, max) {
    const range = from >= 0;
    const control = new AbortController();
    const timer = setTimeout(() => control.abort(), 300_000);
    try {
      const r = await fetch(url, {
        cache: 'no-store', credentials: 'omit', signal: control.signal,
        headers: range ? { Range: `bytes=${from}-${from + length - 1}` } : {},
      });
      if (range && r.status === 200) throw fault('never', 'the server ignores range requests');
      if (r.status !== (range ? 206 : 200))
        throw fault([408, 425, 429].includes(r.status) || r.status >= 500 ? 'later' : 'never', `status ${r.status}`);
      if (Number(r.headers.get('Content-Length')) > max) throw fault('never', 'larger than announced');
      const data = await body(r, max);
      if (range && data.length !== length) throw fault('later', 'cut short');
      return data;
    } catch (e) {
      throw e.kind ? e : fault('later', e.message);
    } finally { clearTimeout(timer); }
  }

  async sha256(data) { return new Uint8Array(await crypto.subtle.digest('SHA-256', data)); }
}

// The pretend phone of a test build, on a cable that isn't there.
export class PretendUsb {
  constructor(phone) { this.phone = phone; }
  async phones() { return this.phone.onBus() ? [{ id: 'pretend', serial: this.phone.serial() }] : []; }
  async open(_, reset) {
    if (!this.phone.onBus()) throw fault('gone');
    if (reset) this.phone.fresh();
  }
  async close() {}
  async send(data) {
    for (let at = 0; at < data.length; at += PIECE) {
      this.phone.onBus();
      if (!this.phone.send(data.subarray(at, at + PIECE))) throw fault('gone');
      if (data.length > PIECE) await wait(0);
    }
  }
  async receive(ms) {
    for (const end = performance.now() + ms; performance.now() < end; await wait(20)) {
      this.phone.onBus();
      const a = this.phone.receive();
      if (a === false) throw fault('gone');
      if (a) return a;
    }
    throw fault('timeout');
  }
}

export function newSession() {
  return [...crypto.getRandomValues(new Uint8Array(8))].map(b => b.toString(16).padStart(2, '0')).join('');
}
