// SPDX-License-Identifier: MPL-2.0
// Cast Web Receiver for Beam. The sender's Cast route launches this app, waits for
//   {t: "beam-ready"} (broadcast once the page listens), sends
//   {t: "beam-join", code, name}
// then opens a WebSocket to luma-beam-web (no Origin header) and relays every
// signalling message both ways unchanged, so the
// SPAKE2 exchange and the signed SDP run end to end between this page and the sender.
// The receiver page itself is served over HTTPS (a Cast requirement), so it cannot
// open ws:// on the LAN; the Cast channel carries the signalling instead.
import { BeamReceiver } from './receiver.mjs';

export const NAMESPACE = 'urn:x-cast:org.projectluma.beam';

const message = (text) => {
  document.getElementById('idle').hidden = false;
  document.getElementById('message').textContent = text;
};

export function castTransport(context, senderId) {
  const t = { onmessage: null, onclose: null };
  t.send = (obj) => context.sendCustomMessage(NAMESPACE, senderId, obj);
  t.close = () => t.onclose?.('receiver left');
  return t;
}

export function start(framework = globalThis.cast?.framework) {
  const context = framework.CastReceiverContext.getInstance();
  let receiver = null;
  let transport = null;
  context.addCustomMessageListener(NAMESPACE, (event) => {
    const data = typeof event.data === 'string' ? JSON.parse(event.data) : event.data;
    if (data?.t === 'beam-join') {
      receiver?.leave();
      transport = castTransport(context, event.senderId);
      receiver = new BeamReceiver({
        video: document.getElementById('video'), transport, code: String(data.code ?? ''), name: 'Chromecast',
      });
      globalThis.beam = receiver;
      message(`Connecting to ${data.name || 'Luma'}…`);
      receiver.addEventListener('state', ({ detail }) => {
        if (detail.state === 'playing') document.getElementById('idle').hidden = true;
        if (detail.state === 'waiting') message(`Waiting for ${detail.sender}…`);
        if (detail.state === 'ended') message('Beam ended.');
      });
      return;
    }
    if (transport && event.senderId) transport.onmessage?.(data);
  });
  context.addEventListener(framework.system.EventType.SENDER_DISCONNECTED, (event) => {
    if (transport && context.getSenders().length === 0) receiver?.leave();
  });
  const options = new framework.CastReceiverOptions();
  options.disableIdleTimeout = true;
  options.skipPlayersLoad = true;
  options.customNamespaces = { [NAMESPACE]: framework.system.MessageType.JSON };
  context.start(options);
  context.sendCustomMessage(NAMESPACE, undefined, { t: 'beam-ready' }); // to every connected sender
  message('Ready for Beam');
  return context;
}

if (globalThis.cast?.framework) start();
