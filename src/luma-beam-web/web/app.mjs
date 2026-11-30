// SPDX-License-Identifier: MPL-2.0
// The receiver page served by the sender. URL forms:
//   http://SENDER:PORT/#123456        join at once (what the sender's QR code holds)
//   ...?stats=1                       latency and decode overlay (window.beam exposes stats)
import { BeamReceiver, webSocketTransport, pictureCoordinates } from './receiver.mjs';

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const showStats = params.has('stats');
const tvMode = params.get('tv') === '1'; // receiver apps on TVs: remote control, no touch bar
const REMOTE = {
  ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Enter: 'select', NumpadEnter: 'select',
  MediaPlayPause: 'play-pause', MediaPlay: 'play', MediaPause: 'pause', MediaStop: 'stop',
  MediaTrackNext: 'next', MediaTrackPrevious: 'previous', MediaRewind: 'rewind', MediaFastForward: 'fast-forward',
  ContextMenu: 'menu', BrowserBack: 'back',
};
const REASONS = {
  'wrong code': 'That code didn’t work. Check the code on the Luma screen.',
  declined: 'The Luma device declined.',
  'sender stopped': 'Beam stopped on the Luma device.',
  network: 'Couldn’t reach the Luma device. Make sure both are on the same network.',
  'connection closed': 'The connection to the Luma device closed.',
};

function show(id) {
  for (const screen of document.querySelectorAll('.screen')) screen.hidden = screen.id !== id;
}

function setSoundIcon(muted) {
  $('sound').querySelector('use').setAttribute('href', muted ? '#i-volume-x' : '#i-volume-2');
  $('sound').setAttribute('aria-label', muted ? 'Turn sound on' : 'Turn sound off');
  $('unmute').hidden = !muted || tvMode;
}

let receiver = null;
let wakeLock = null;

function join(code) {
  const digits = code.replace(/\D/g, '');
  if (digits.length < 4) {
    $('join-error').textContent = 'Enter the whole code.';
    $('join-error').hidden = false;
    return;
  }
  $('join-error').hidden = true;
  history.replaceState(null, '', location.pathname + location.search); // drop the code from the address bar
  const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const video = $('video');
  receiver = new BeamReceiver({ video, transport: webSocketTransport(`${scheme}//${location.host}/beam/ws`), code: digits });
  window.beam = receiver;
  show('status');
  $('status-text').textContent = 'Connecting…';
  receiver.addEventListener('state', ({ detail }) => {
    if (detail.state === 'waiting') $('status-text').textContent = `Waiting for ${detail.sender} to accept…`;
    if (detail.state === 'proving') $('status-text').textContent = `Connecting to ${detail.sender}…`;
    if (detail.state === 'playing') {
      show('player');
      $('bar-title').textContent = detail.sender;
      document.title = `Beam · ${detail.sender}`;
      if (tvMode) video.muted = false; // receiver apps allow autoplay with sound
      setSoundIcon(video.muted);
      if (!tvMode) flashBar();
      if (showStats) { receiver.startProbe(); statsLoop(); }
      requestWakeLock();
    }
    if (detail.state === 'ended') {
      wakeLock?.release?.();
      if (document.fullscreenElement) document.exitFullscreen?.();
      video.srcObject = null;
      show('join');
      $('join-error').textContent = REASONS[detail.reason] || `Beam ended (${detail.reason}).`;
      $('join-error').hidden = detail.reason === 'receiver left';
      $('code').value = '';
    }
  });
}

// Screen Wake Lock needs a secure context; over plain HTTP the screen may sleep.
async function requestWakeLock() {
  try { wakeLock = await navigator.wakeLock?.request('screen'); } catch { wakeLock = null; }
}

let barTimer = 0;
function flashBar() {
  $('bar').hidden = false;
  clearTimeout(barTimer);
  barTimer = setTimeout(() => { $('bar').hidden = true; }, 3000);
}

async function statsLoop() {
  while (receiver && receiver.state === 'playing') {
    const s = await receiver.pollStats();
    const samples = s.latencySamples.slice().sort((a, b) => a - b);
    const median = samples.length ? samples[Math.floor(samples.length / 2)] : null;
    $('stats').hidden = false;
    $('stats').textContent = [
      `latency  ${s.latencyMs?.toFixed(0) ?? '–'} ms (median ${median?.toFixed(0) ?? '–'})`,
      `rtt      ${s.rttMs?.toFixed(1) ?? '–'} ms`,
      `jitter   ${s.jitterBufferMs?.toFixed(1) ?? '–'} ms`,
      `fps      ${s.fps ?? '–'}  frames ${s.framesDecoded}`,
      `codec    ${s.codec ?? '–'}`,
    ].join('\n');
    await new Promise((r) => setTimeout(r, 500));
  }
}

function wireInput(video) {
  const send = (event) => receiver?.sendInput(event);
  video.addEventListener('pointerdown', (e) => {
    flashBar();
    const p = pictureCoordinates(video, e.clientX, e.clientY);
    if (receiver?.inputAllowed && p.inside) {
      video.setPointerCapture(e.pointerId);
      send(e.pointerType === 'touch' ? { k: 'touch', e: 'start', id: e.pointerId % 32, ...p }
        : { k: 'pointer', e: 'down', b: e.buttons, ...p });
    }
  });
  video.addEventListener('pointermove', (e) => {
    if (!receiver?.inputAllowed) return;
    const p = pictureCoordinates(video, e.clientX, e.clientY);
    send(e.pointerType === 'touch' ? (e.buttons ? { k: 'touch', e: 'move', id: e.pointerId % 32, ...p } : null)
      : { k: 'pointer', e: 'move', b: e.buttons, ...p });
  });
  for (const type of ['pointerup', 'pointercancel']) {
    video.addEventListener(type, (e) => {
      if (!receiver?.inputAllowed) return;
      const p = pictureCoordinates(video, e.clientX, e.clientY);
      send(e.pointerType === 'touch' ? { k: 'touch', e: type === 'pointerup' ? 'end' : 'cancel', id: e.pointerId % 32, ...p }
        : { k: 'pointer', e: 'up', b: e.buttons, ...p });
    });
  }
  video.addEventListener('wheel', (e) => {
    if (receiver?.inputAllowed) { e.preventDefault(); send({ k: 'wheel', dx: e.deltaX, dy: e.deltaY }); }
  }, { passive: false });
  video.addEventListener('contextmenu', (e) => receiver?.inputAllowed && e.preventDefault());
  for (const type of ['keydown', 'keyup']) {
    window.addEventListener(type, (e) => {
      if (!receiver?.inputAllowed || $('player').hidden || e.repeat) return;
      e.preventDefault();
      const remote = REMOTE[e.key] || REMOTE[e.code];
      if (tvMode && remote) {
        if (type === 'keydown') send({ k: 'remote', key: remote });
      } else {
        send({ k: 'key', code: e.code, down: type === 'keydown' });
      }
    });
  }
}

function init() {
  const video = $('video');
  $('join-form').addEventListener('submit', (e) => { e.preventDefault(); join($('code').value); });
  $('status-cancel').addEventListener('click', () => receiver?.leave());
  $('leave').addEventListener('click', () => receiver?.leave());
  const toggleSound = () => { video.muted = !video.muted; video.play().catch(() => {}); setSoundIcon(video.muted); };
  $('sound').addEventListener('click', toggleSound);
  $('unmute').addEventListener('click', toggleSound);
  $('fullscreen').addEventListener('click', () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else ($('player').requestFullscreen?.() ?? video.webkitEnterFullscreen?.());
  });
  document.addEventListener('fullscreenchange', () => {
    $('fullscreen').querySelector('use').setAttribute('href', document.fullscreenElement ? '#i-minimize' : '#i-maximize');
  });
  wireInput(video);
  fetch('/beam/info').then((r) => r.json()).then((info) => {
    $('join-hint').textContent = `Enter the code shown on ${info.name}.`;
  }).catch(() => {});
  const fromHash = location.hash.slice(1);
  if (fromHash) join(decodeURIComponent(fromHash));
  else $('code').focus();
}

init();
