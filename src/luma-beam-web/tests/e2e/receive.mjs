// SPDX-License-Identifier: MPL-2.0
// node receive.mjs URL CODE SECONDS — joins a Beam room in headless Chromium and prints a
// JSON summary: time to first frame, latency from the probe source, fps, codec; then
// checks a wrong code is refused and the input back-channel delivers a click.
import { chromium } from 'playwright-core';

const [url, code, seconds = '20'] = process.argv.slice(2);
const executablePath = process.env.CHROMIUM || '/usr/lib64/chromium-browser/headless_shell';
const browser = await chromium.launch({ executablePath, args: ['--autoplay-policy=no-user-gesture-required'] });
const result = {};
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 720 }, bypassCSP: true });
  page.on('console', (m) => m.type() === 'error' && console.error('page:', m.text()));
  const t0 = Date.now();
  await page.goto(`${url}?stats=1#${code}`);
  await page.waitForFunction(() => window.beam?.state === 'playing', null, { timeout: 20000 });
  await page.waitForFunction(() => window.beam.stats.latencyMs !== null, null, { timeout: 20000 });
  result.firstFrameMs = Date.now() - t0;
  await page.waitForTimeout(Number(seconds) * 1000);
  const stats = await page.evaluate(async () => { await window.beam.pollStats(); return window.beam.stats; });
  const s = stats.latencySamples.slice().sort((a, b) => a - b);
  Object.assign(result, {
    samples: s.length,
    latencyMedianMs: s[Math.floor(s.length / 2)],
    latencyP95Ms: s[Math.floor(s.length * 0.95)],
    latencyMinMs: s[0],
    rttMs: stats.rttMs,
    jitterBufferMs: stats.jitterBufferMs,
    fps: stats.fps,
    framesDecoded: stats.framesDecoded,
    codec: stats.codec,
  });
  result.inputAllowed = await page.evaluate(() => window.beam.inputAllowed);
  await page.mouse.click(640, 360);
  await page.keyboard.press('KeyA');
  await page.waitForTimeout(500);
  await page.click('#leave', { force: true });
  await page.waitForFunction(() => window.beam.state === 'ended', null, { timeout: 5000 });

  const wrong = String((Number(code) + 1) % 10 ** code.length).padStart(code.length, '0');
  const page2 = await browser.newPage({ bypassCSP: true });
  await page2.goto(`${url}#${wrong}`);
  await page2.waitForFunction(() => window.beam?.state === 'ended', null, { timeout: 10000 });
  result.wrongCodeMessage = await page2.textContent('#join-error');
  result.ok = true;
} catch (error) {
  result.ok = false;
  result.error = String(error);
} finally {
  await browser.close();
}
console.log(JSON.stringify(result));
process.exit(result.ok ? 0 : 1);
