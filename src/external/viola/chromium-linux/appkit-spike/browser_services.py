# SPDX-License-Identifier: GPL-3.0-only
"""Probe adapter for existing Viola services; no replacement browser model.

Only the owned process's exact trusted WebUI targets receive bindings or
commands. Their generated host contract remains the authorization boundary.
"""
import json
import hashlib
import threading
import time


# What the generated bridge (host-bootstrap.js) throws for a channel this
# engine does not carry: not in its contract, or not implemented by it.
BRIDGE_REFUSALS = ('Native Viola host transport is not connected',
                   'Blocked unauthorized Viola host channel')


class HostChannelUnavailable(RuntimeError):
    """The engine's bridge refused a channel. One feature is unavailable; the host carries on."""

    def __init__(self, surface, channel):
        super().__init__(f'{surface}: {channel} is not available in this engine')
        self.surface, self.channel = surface, channel


def bridge_refused(error):
    return any(text in str(error) for text in BRIDGE_REFUSALS)


def recoverable(exception):
    """A failed command the host survives: one channel missing from the engine's bridge."""
    return isinstance(exception, HostChannelUnavailable)


class BrowserServices:
    def __init__(self, engine, on_state, native_media=False):
        self.native_media = native_media
        self.on_native_media = lambda _payload: None
        self.engine = engine
        self.on_state = on_state
        self.sessions = {}
        self.state = None
        self.state_payload = None
        self.state_metrics = {'published': 0, 'unchanged': 0}
        self.menu = None
        self.updated = threading.Condition()
        self.previous_event = engine.on_event
        self.on_native_event = lambda _name, _payload: None
        self.on_native_menu = lambda _description: None
        self.on_native_find = lambda _result: None
        self.find_available = False
        engine.on_event = self._event

    def connect(self, timeout=60, targets=None):
        # A loaded machine can take tens of seconds to load the WebUI surfaces.
        deadline = self.deadline(timeout)
        wanted = {'chrome://viola/': 'sidebar',
                  'chrome://viola/overlay.html': 'overlay'}
        while time.monotonic() < deadline:
            for target in self.engine.call('Target.getTargets')['targetInfos']:
                surface = wanted.get(target['url'])
                if not surface or surface in self.sessions:
                    continue
                if targets and target['targetId'] != targets.get(surface):
                    continue
                if target['type'] != 'browser_ui':
                    raise RuntimeError('Expected a trusted Chromium WebUI target')
                session = self.engine.call('Target.attachToTarget', {
                    'targetId': target['targetId'], 'flatten': True})['sessionId']
                self.sessions[surface] = session
            if len(self.sessions) == len(wanted):
                break
            time.sleep(.05)
        if len(self.sessions) != len(wanted):
            raise RuntimeError('Existing Viola service surfaces are unavailable')
        self.wait_ready('sidebar', 'chrome://viola/', deadline)
        self.wait_ready('overlay', 'chrome://viola/overlay.html', deadline)
        session = self.sessions['sidebar']
        self.engine.call('Runtime.enable', session=session)
        self.engine.call('Runtime.addBinding', {'name': 'violaNativeStateProbe'}, session)
        self.engine.call('Runtime.addBinding', {'name': 'violaNativeMenuProbeJSON'}, session)
        self.engine.call('Runtime.addBinding', {'name': 'violaNativeEventProbeJSON'}, session)
        self.evaluate('sidebar', '''(() => {
          if (location.href !== 'chrome://viola/') throw Error('Wrong surface');
          globalThis.__violaNativeProbeUnsubscribe?.();
          // A render with nothing new reaches the host as nothing at all.
          let published = null;
          const publish = state => {
            const payload = JSON.stringify({...state,
              nativePrettyUrl: typeof prettyUrl === 'function' ? prettyUrl(state.activeUrl) : state.activeUrl});
            if (payload === published) return;
            published = payload;
            violaNativeStateProbe(payload);
          };
          globalThis.__violaNativeProbeUnsubscribe = vela.on('render', publish);
          globalThis.__violaNativeEventUnsubscribe?.forEach(stop => stop());
          globalThis.__violaNativeEventUnsubscribe = ['media:preview', 'download:update', 'permission:prompt']
            .map(name => vela.on(name, payload => violaNativeEventProbeJSON(JSON.stringify({name, payload}))));
          globalThis.__violaNativeMenuProbe = menu =>
            violaNativeMenuProbeJSON(JSON.stringify(menu));
          if (typeof S !== 'undefined' && S) publish(S);
          return true;
        })()''')
        if self.native_media:
            self.enable_native_media()
        self.enable_native_find()
        self.wait_state(lambda state: bool(state), timeout)

    def deadline(self, timeout):
        # While the browser starts, only the engine's end is one.
        return float('inf') if getattr(self.engine, 'patient', False) else time.monotonic() + timeout

    def wait_updated(self, deadline, missing):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(missing)
        if getattr(self.engine, 'pipe_closed', False):
            raise RuntimeError('Viola engine pipe closed')
        self.updated.wait(min(remaining, 1))

    def wait_ready(self, surface, url, deadline):
        """Wait until the surface's own document has run its host bridge.

        Its target is listed with its final URL before that. On a busy or slow
        computer the subscription below then met a page without `vela`, and
        that one failed command closed the browser with every window in it.
        """
        question = "location.href === " + json.dumps(url) + " && typeof vela === 'object' && typeof vela.on === 'function'"
        while True:
            try:
                if self.evaluate(surface, question):
                    return
            except RuntimeError as error:
                # The first document gives way to the surface's own.
                if not any(text in str(error) for text in ('context was destroyed', 'Cannot find context',
                                                           'navigated or closed')):
                    raise
            if time.monotonic() >= deadline:
                raise RuntimeError('Existing Viola service surfaces are unavailable')
            time.sleep(.025)

    def enable_native_find(self):
        """Subscribe the overlay surface's find:result; False when this engine's bridge lacks find.

        An engine whose generated contract does not implement the overlay's find
        channels rejects find:close here; find then reports itself unavailable
        instead of failing later."""
        self.find_available = False
        try:
            session = self.sessions['overlay']
            self.engine.call('Runtime.enable', session=session)
            self.engine.call('Runtime.addBinding', {'name': 'violaNativeFindProbeJSON'}, session)
            self.find_available = bool(self.evaluate('overlay', '''(() => {
              if (location.href !== 'chrome://viola/overlay.html') throw Error('Wrong surface');
              try { vela.send('find:close'); } catch { return false; }
              globalThis.__violaNativeFindUnsubscribe?.();
              globalThis.__violaNativeFindUnsubscribe = vela.on('find:result',
                result => violaNativeFindProbeJSON(JSON.stringify(result)));
              return true;
            })()'''))
        except Exception as error:
            print(f'Viola: find on page is unavailable: {error}', flush=True)
        return self.find_available

    def enable_native_media(self):
        self.engine.call('Runtime.addBinding', {'name': 'violaNativeMediaProbeJSON'}, self.sessions['sidebar'])
        self.evaluate('sidebar', """(() => {
            const pending = new Map();
            // The sidebar calls stop on every render without media; only the
            // first stop after an offer has a receiver to tear down.
            let offered = false;
            const answer = window.__velaPreviewAnswer, stop = window.__velaPreviewStop;
            window.__violaNativeMediaRestore = () => {
                for (const resolve of pending.values()) resolve(null); pending.clear();
                window.__velaPreviewAnswer = answer; window.__velaPreviewStop = stop;
                delete window.__violaNativeMediaHealthy;
            };
            window.__violaNativeMediaReply = (generation, value) => {
                const resolve = pending.get(generation); pending.delete(generation);
                if (resolve) resolve(value);
            };
            window.__violaNativeMediaHealthy = generation => {
                const h = window.__violaNativeMediaHealth;
                return !!h && h.generation === generation && h.frames > 0 &&
                    (S?.media?.playing === false || (Date.now() - h.lastFrameAt < 3500 && h.blackMs < 4000));
            };
            window.__velaPreviewAnswer = (offer, generation) => new Promise(resolve => {
                pending.set(generation, resolve);
                offered = true;
                violaNativeMediaProbeJSON(JSON.stringify({kind:'offer', offer, generation, tabId:S?.media?.tabId}));
            });
            window.__velaPreviewStop = () => {
                for (const resolve of pending.values()) resolve(null); pending.clear();
                window.__violaNativeMediaHealth = null;
                if (offered) {
                    offered = false;
                    violaNativeMediaProbeJSON(JSON.stringify({kind:'stop'}));
                }
                stop?.();
            };
            return true;
        })()""")

    def housekeeping(self, expression):
        """Nobody asked for this: when it fails, nobody is told."""
        try:
            return self.evaluate('sidebar', expression)
        except RuntimeError as error:
            error.quiet = True
            raise

    def media_answer(self, generation, answer):
        return self.housekeeping('window.__violaNativeMediaReply?.(' + json.dumps(generation)
                             + ',' + json.dumps(answer) + '); true')

    def media_health(self, health):
        return self.housekeeping('window.__violaNativeMediaHealth=' + json.dumps(health) + '; true')

    def _event(self, event):
        if (event.get('method') == 'Runtime.bindingCalled'
                and event.get('sessionId') == self.sessions.get('overlay')
                and event.get('params', {}).get('name') == 'violaNativeFindProbeJSON'):
            payload = event['params']['payload']
            if len(payload) <= 16384:
                self.on_native_find(json.loads(payload))
            return
        if (event.get('method') in ('Runtime.executionContextCreated', 'Runtime.executionContextDestroyed',
                                    'Runtime.executionContextsCleared', 'Runtime.consoleAPICalled',
                                    'Runtime.exceptionThrown')
                and event.get('sessionId') == self.sessions.get('overlay')):
            return
        if (self.native_media and event.get('method') == 'Runtime.bindingCalled'
                and event.get('sessionId') == self.sessions.get('sidebar')
                and event.get('params', {}).get('name') == 'violaNativeMediaProbeJSON'):
            payload = event['params']['payload']
            if len(payload) <= 300000:
                self.on_native_media(json.loads(payload))
            return
        if (event.get('method') == 'Runtime.bindingCalled'
                and event.get('sessionId') == self.sessions.get('sidebar')
                and event.get('params', {}).get('name') == 'violaNativeEventProbeJSON'):
            raw = event['params']['payload']
            if len(raw) > 8 * 1024 * 1024:
                raise RuntimeError('Unexpectedly large native service event')
            value = json.loads(raw)
            if value['name'] in ('media:preview', 'download:update', 'permission:prompt'):
                self.on_native_event(value['name'], value['payload'])
            return
        if (event.get('method') == 'Runtime.bindingCalled'
                and event.get('sessionId') == self.sessions.get('sidebar')
                and event.get('params', {}).get('name') == 'violaNativeMenuProbeJSON'):
            payload = event['params']['payload']
            if len(payload) > 1024 * 1024:
                raise RuntimeError('Unexpectedly large menu model')
            with self.updated:
                self.menu = json.loads(payload)
                self.updated.notify_all()
            self.on_native_menu(self.menu)
            return
        if (event.get('method') == 'Runtime.bindingCalled'
                and event.get('sessionId') == self.sessions.get('sidebar')
                and event.get('params', {}).get('name') == 'violaNativeStateProbe'):
            payload = event['params']['payload']
            if len(payload) > 8 * 1024 * 1024:
                raise RuntimeError('Unexpectedly large browser state')
            if payload == self.state_payload:
                self.state_metrics['unchanged'] += 1
                return
            state = json.loads(payload)
            if not isinstance(state, dict):
                raise RuntimeError('Invalid browser state')
            with self.updated:
                self.state = state
                self.state_payload = payload
                self.state_metrics['published'] += 1
                self.updated.notify_all()
            self.on_state(state)
        else:
            self.previous_event(event)

    def evaluate(self, surface, expression):
        result = self.engine.call('Runtime.evaluate', {
            'expression': expression, 'returnByValue': True,
            'awaitPromise': True}, self.sessions[surface])
        if result.get('exceptionDetails'):
            raise RuntimeError(str(result['exceptionDetails']))
        return result['result'].get('value')

    def send(self, surface, channel, payload=None):
        # JSON is transported directly in the anonymous protocol, never a
        # shell command. vela.send checks the existing surface capability list.
        try:
            return self.evaluate(surface, 'vela.send(' + json.dumps(channel) + ','
                                 + json.dumps(payload) + '); true')
        except RuntimeError as error:
            if bridge_refused(error):
                raise HostChannelUnavailable(surface, channel) from error
            raise

    def create_new_tab(self):
        if not getattr(self.engine, 'native_new_tabs', False):
            raise RuntimeError('Immediate new tabs require the native Linux engine')
        previous = self.state.get('activeTabId') if self.state else None
        self.send('sidebar', 'tab:new', {})
        return self.wait_state(lambda state: state and state.get('activeTabId')
                               and state.get('activeTabId') != previous
                               and state.get('activeUrl') == 'about:blank')

    def navigate(self, text, *, new_tab=False):
        if new_tab and getattr(self.engine, 'native_new_tabs', False):
            self.create_new_tab()
            new_tab = False
        mode = 'new' if new_tab else 'edit'
        if new_tab:
            self.send('sidebar', 'tab:new', {})
        else:
            self.send('sidebar', 'palette:open', {'mode': mode})
        self.send('overlay', 'palette:commit', {
            'item': {'type': 'raw', 'url': text, 'title': text},
            'mode': mode, 'meta': False})

    def wait_state(self, predicate, timeout=10):
        deadline = self.deadline(timeout)
        with self.updated:
            while not predicate(self.state):
                self.wait_updated(deadline, 'Expected existing browser state was not published')
            return self.state

    def open_menu(self, channel, payload):
        previous = self.menu
        self.send('sidebar', channel, payload)
        deadline = self.deadline(10)
        with self.updated:
            while self.menu is previous:
                self.wait_updated(deadline, 'Native menu model was not published')
            return self.menu

    def activate_menu(self, nonce, path, *, wait=True):
        expression = 'chrome.send("violaNativeMenuProbeAction", ' + json.dumps([nonce, path]) + '); true'
        if wait:
            return self.evaluate('sidebar', expression)
        # A close command destroys its own evaluator. Its reply is not a
        # prerequisite for other windows to continue handling commands.
        return self.engine.request('Runtime.evaluate', {
            'expression': expression, 'returnByValue': True}, self.sessions['sidebar'])

    def dismiss_menu(self, nonce):
        return self.housekeeping('chrome.send("violaNativeMenuProbeDismiss", '
                             + json.dumps([nonce]) + '); true')

    def favicon(self, page_url, revision=None):
        # Reuse Chromium's favicon database and browser-owned image decoder.
        # fetch() does not support this internal source; an image does. The
        # bounded canvas exports only this 32px icon, never a page frame.
        if not isinstance(page_url, str) or len(page_url) > 32768:
            raise ValueError('Invalid favicon page URL')
        revision_key = hashlib.sha256(json.dumps(revision).encode()).hexdigest()[:16]
        return self.evaluate('sidebar', '''new Promise(resolve => {
          const image = new Image();
          const timer = setTimeout(() => resolve(null), 3000);
          image.onload = () => {
            clearTimeout(timer);
            try {
              const canvas = document.createElement('canvas');
              canvas.width = canvas.height = 32;
              canvas.getContext('2d').drawImage(image, 0, 0, 32, 32);
              const data = canvas.toDataURL('image/png');
              resolve(data.length <= 131072 ? data : null);
            } catch (_) { resolve(null); }
          };
          image.onerror = () => { clearTimeout(timer); resolve(null); };
          image.src = 'chrome://favicon2/?size=32&scaleFactor=1x&allowGoogleServerFallback=0&pageUrl='
            + encodeURIComponent(''' + json.dumps(page_url) + ''')
            + '&nativeProbeRevision=' + ''' + json.dumps(revision_key) + ''';
        })''')

    def extension_icon(self, icon_url, revision=None):
        # The engine's own extension icon source, drawn the same bounded way
        # as a favicon; only chrome://extension-icon/ URLs are accepted.
        if (not isinstance(icon_url, str) or len(icon_url) > 512
                or not icon_url.startswith('chrome://extension-icon/')):
            raise ValueError('Invalid extension icon URL')
        return self.evaluate('sidebar', '''new Promise(resolve => {
          const image = new Image();
          const timer = setTimeout(() => resolve(null), 3000);
          image.onload = () => {
            clearTimeout(timer);
            try {
              const canvas = document.createElement('canvas');
              canvas.width = canvas.height = 48;
              canvas.getContext('2d').drawImage(image, 0, 0, 48, 48);
              const data = canvas.toDataURL('image/png');
              resolve(data.length <= 131072 ? data : null);
            } catch (_) { resolve(null); }
          };
          image.onerror = () => { clearTimeout(timer); resolve(null); };
          image.src = ''' + json.dumps(icon_url) + ''';
        })''')

    def close(self, *, local_only=False):
        if not local_only and self.engine.process.poll() is None and 'sidebar' in self.sessions:
            try:
                if self.native_media:
                    self.evaluate('sidebar', 'window.__violaNativeMediaRestore?.(); true')
                    self.engine.call('Runtime.removeBinding', {'name': 'violaNativeMediaProbeJSON'}, self.sessions['sidebar'])
                if 'overlay' in self.sessions:
                    self.evaluate('overlay', 'globalThis.__violaNativeFindUnsubscribe?.(); true')
                    self.engine.call('Runtime.removeBinding', {'name': 'violaNativeFindProbeJSON'},
                                     self.sessions['overlay'])
                self.evaluate('sidebar', 'globalThis.__violaNativeProbeUnsubscribe?.(); true')
                self.evaluate('sidebar', 'globalThis.__violaNativeEventUnsubscribe?.forEach(stop => stop()); true')
                self.engine.call('Runtime.removeBinding', {'name': 'violaNativeStateProbe'},
                                 self.sessions['sidebar'])
                self.engine.call('Runtime.removeBinding', {'name': 'violaNativeMenuProbeJSON'},
                                 self.sessions['sidebar'])
                self.engine.call('Runtime.removeBinding', {'name': 'violaNativeEventProbeJSON'},
                                 self.sessions['sidebar'])
            except Exception:
                pass
        self.engine.on_event = self.previous_event
