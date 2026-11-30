// SPDX-License-Identifier: MPL-2.0
// Beam browser receiver: room-code SPAKE2, authenticated signalling, WebRTC playback,
// input back-channel and latency probe. Shared by the page served from the sender
// (app.mjs), the Cast Web Receiver and the Fire TV app.
import { Spake2, passwordScalar, utf8, toHex, fromHex, hkdf, hmac, equalBytes } from './beam-crypto.mjs';

export const PROTOCOL_VERSION = 1;
const ID_A = utf8('luma-beam-web/1 receiver');
const senderIdentity = (room) => utf8('luma-beam-web/1 sender ' + room);

function payloadOf(m) {
  if (m.t === 'offer' || m.t === 'answer') return String(m.sdp ?? '');
  if (m.t === 'ice') return `${m.mline | 0}\n${m.candidate ?? ''}`;
  if (m.t === 'allow') return JSON.stringify(Boolean(m.input));
  return '';
}

// A WebSocket to the sender's /beam/ws. Other transports (the Cast message bus) give
// the same shape: send(obj), onmessage(obj), onclose(reason), close().
export function webSocketTransport(url) {
  const ws = new WebSocket(url);
  const t = { onmessage: null, onclose: null, onopen: null };
  ws.onopen = () => t.onopen?.();
  ws.onmessage = (e) => { try { t.onmessage?.(JSON.parse(e.data)); } catch { t.close(); } };
  ws.onclose = (e) => t.onclose?.(e.reason || 'connection closed');
  t.send = (obj) => ws.readyState === WebSocket.OPEN && ws.send(JSON.stringify(obj));
  t.close = () => ws.close();
  return t;
}

export class BeamReceiver extends EventTarget {
  constructor({ video, transport, code, name }) {
    super();
    this.video = video;
    this.transport = transport;
    this.code = code;
    this.name = name || deviceName();
    this.state = 'connecting';
    this.inputAllowed = false;
    this.seqOut = 0;
    this.seqIn = 0;
    this.stats = { latencyMs: null, latencySamples: [], rttMs: null, offsetMs: null, framesDecoded: 0, codec: null };
    transport.onmessage = (m) => this.#receive(m).catch((err) => this.#fail(err.message || String(err)));
    transport.onclose = (reason) => this.#ended(reason);
  }

  #set(state, detail = {}) {
    this.state = state;
    this.dispatchEvent(new CustomEvent('state', { detail: { state, ...detail } }));
  }

  #fail(reason) {
    this.transport.send({ t: 'bye', reason });
    this.transport.close();
    this.#ended(reason);
  }

  #ended(reason) {
    if (this.state === 'ended') return;
    clearInterval(this.pingTimer);
    this.pc?.close();
    this.#set('ended', { reason });
  }

  leave() { this.#fail('receiver left'); }

  #signed(m) {
    this.seqOut += 1;
    m.seq = this.seqOut;
    m.mac = toHex(hmac(this.ks, utf8(`b2s\n${m.t}\n${m.seq}\n${payloadOf(m)}`)));
    this.transport.send(m);
  }

  #verify(m) {
    if (m.seq !== this.seqIn + 1) throw new Error('bad sequence');
    const expected = hmac(this.ks, utf8(`s2b\n${m.t}\n${m.seq}\n${payloadOf(m)}`));
    if (!equalBytes(expected, fromHex(String(m.mac ?? '')))) throw new Error('bad mac');
    this.seqIn = m.seq;
  }

  async #receive(m) {
    switch (m.t) {
      case 'welcome': {
        if (m.v !== PROTOCOL_VERSION) throw new Error('unsupported version');
        this.senderName = m.name;
        this.spake = new Spake2('A', passwordScalar(this.code), ID_A, senderIdentity(m.room));
        this.transport.send({ t: 'hello', v: PROTOCOL_VERSION, pA: toHex(this.spake.message), name: this.name });
        this.#set('proving', { sender: m.name });
        return;
      }
      case 'spake': {
        const keys = this.spake.finish(fromHex(m.pB));
        if (!equalBytes(keys.confirmation('B'), fromHex(m.cB))) {
          this.#fail('wrong code');
          return;
        }
        this.ks = hkdf(keys.ke, new Uint8Array(0), utf8('luma-beam-web/1 signalling'), 32);
        this.transport.send({ t: 'confirm', cA: toHex(keys.confirmation('A')) });
        return;
      }
      case 'waiting':
        this.#set('waiting', { sender: this.senderName });
        return;
      case 'allow':
        this.#verify(m);
        this.inputAllowed = Boolean(m.input);
        this.dispatchEvent(new CustomEvent('input-allowed', { detail: this.inputAllowed }));
        return;
      case 'offer':
        this.#verify(m);
        await this.#answer(m.sdp);
        return;
      case 'ice':
        this.#verify(m);
        if (m.candidate) await this.pc?.addIceCandidate({ candidate: m.candidate, sdpMLineIndex: m.mline | 0 });
        return;
      case 'bye':
        this.transport.close();
        this.#ended(m.reason || 'sender ended');
        return;
      default:
        throw new Error('unexpected message');
    }
  }

  async #answer(sdp) {
    const pc = (this.pc = new RTCPeerConnection({ iceServers: [], bundlePolicy: 'max-bundle' }));
    const stream = new MediaStream();
    pc.ontrack = (e) => {
      stream.addTrack(e.track);
      if ('jitterBufferTarget' in e.receiver) e.receiver.jitterBufferTarget = 0;
      if ('playoutDelayHint' in e.receiver) e.receiver.playoutDelayHint = 0;
      this.video.srcObject = stream;
    };
    const early = [];
    let answered = false;
    pc.onicecandidate = (e) => {
      if (!e.candidate || !e.candidate.candidate) return;
      const m = { t: 'ice', mline: e.candidate.sdpMLineIndex ?? 0, candidate: e.candidate.candidate };
      if (answered) this.#signed(m); else early.push(m);
    };
    pc.ondatachannel = (e) => this.#channel(e.channel);
    pc.onconnectionstatechange = () => {
      if (pc.connectionState === 'connected') this.#set('playing', { sender: this.senderName });
      if (pc.connectionState === 'failed') this.#fail('network');
    };
    await pc.setRemoteDescription({ type: 'offer', sdp });
    const answer = await pc.createAnswer();
    await pc.setLocalDescription(answer);
    this.#signed({ t: 'answer', sdp: pc.localDescription.sdp });
    answered = true;
    early.forEach((m) => this.#signed(m));
  }

  #channel(channel) {
    if (channel.label !== 'input') return;
    this.channel = channel;
    channel.onmessage = (e) => {
      try {
        const m = JSON.parse(e.data);
        if (m.k === 'pong') {
          const t3 = performance.timeOrigin + performance.now();
          this.stats.rttMs = t3 - m.t0;
          this.stats.offsetMs = m.t1 - (m.t0 + t3) / 2; // sender clock minus ours
        }
      } catch { /* ignore */ }
    };
    const ping = () => channel.readyState === 'open' &&
      channel.send(JSON.stringify({ k: 'ping', t0: performance.timeOrigin + performance.now() }));
    channel.onopen = ping;
    this.pingTimer = setInterval(ping, 1000);
  }

  sendInput(event) {
    if (this.inputAllowed && this.channel?.readyState === 'open') this.channel.send(JSON.stringify(event));
  }

  // Latency probe: the sender's "probe" source writes its wall clock (ms, 32 bits)
  // as bars across the top third of the picture.
  startProbe() {
    const canvas = document.createElement('canvas');
    canvas.width = 320; canvas.height = 180;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const onFrame = (now, meta) => {
      if (this.state === 'ended') return;
      if (this.video.videoWidth) {
        ctx.drawImage(this.video, 0, 0, 320, 180);
        const row = ctx.getImageData(0, 30, 320, 1).data;
        let value = 0;
        for (let i = 0; i < 32; i++) value = value * 2 + (row[(i * 10 + 5) * 4] > 127 ? 1 : 0);
        if (this.stats.offsetMs !== null) {
          const shown = performance.timeOrigin + (meta?.expectedDisplayTime ?? now);
          const senderNow = (shown + this.stats.offsetMs) % 4294967296;
          let latency = senderNow - value;
          if (latency < -2147483648) latency += 4294967296;
          if (latency > -50 && latency < 10000) {
            this.stats.latencySamples.push(latency);
            if (this.stats.latencySamples.length > 600) this.stats.latencySamples.shift();
            this.stats.latencyMs = latency;
          }
        }
      }
      schedule();
    };
    const schedule = () => ('requestVideoFrameCallback' in this.video
      ? this.video.requestVideoFrameCallback(onFrame)
      : requestAnimationFrame((t) => onFrame(t)));
    schedule();
  }

  async pollStats() {
    if (!this.pc) return this.stats;
    const report = await this.pc.getStats();
    report.forEach((s) => {
      if (s.type === 'inbound-rtp' && s.kind === 'video') {
        this.stats.framesDecoded = s.framesDecoded;
        this.stats.fps = s.framesPerSecond;
        this.stats.jitterBufferMs = s.jitterBufferEmittedCount
          ? (1000 * s.jitterBufferDelay) / s.jitterBufferEmittedCount : null;
        const codec = s.codecId && report.get(s.codecId);
        if (codec) this.stats.codec = codec.mimeType;
      }
    });
    return this.stats;
  }
}

export function deviceName() {
  const ua = navigator.userAgent;
  const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome'
    : /Safari\//.test(ua) ? 'Safari' : 'Browser';
  const os = /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iOS' : /Windows/.test(ua) ? 'Windows'
    : /Mac OS X/.test(ua) ? 'macOS' : /CrOS/.test(ua) ? 'ChromeOS' : /Linux/.test(ua) ? 'Linux' : '';
  return os ? `${browser} on ${os}` : browser;
}

// Maps a pointer position on the <video> element to 0..1 coordinates of the picture,
// accounting for letterboxing (object-fit: contain).
export function pictureCoordinates(video, clientX, clientY) {
  const r = video.getBoundingClientRect();
  const vw = video.videoWidth || r.width, vh = video.videoHeight || r.height;
  const scale = Math.min(r.width / vw, r.height / vh);
  const w = vw * scale, h = vh * scale;
  const x = (clientX - r.left - (r.width - w) / 2) / w;
  const y = (clientY - r.top - (r.height - h) / 2) / h;
  return { x: Math.min(1, Math.max(0, x)), y: Math.min(1, Math.max(0, y)), inside: x >= 0 && x <= 1 && y >= 0 && y <= 1 };
}
