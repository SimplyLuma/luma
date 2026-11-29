// SPDX-License-Identifier: MPL-2.0
// node cast.test.mjs HARNESS_URL — the Cast receiver joins through the relayed channel.
import { chromium } from 'playwright-core';
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || '/usr/lib64/chromium-browser/headless_shell',
  args: ['--autoplay-policy=no-user-gesture-required'] });
const result = {};
try {
  const page = await browser.newPage({ bypassCSP: true });
  page.on('console', (m) => m.type() === 'error' && console.error('page:', m.text()));
  await page.goto(process.argv[2]);
  await page.waitForFunction(() => window.beam?.state === 'playing', null, { timeout: 20000 });
  await page.waitForTimeout(4000);
  const stats = await page.evaluate(async () => (await window.beam.pollStats(), window.beam.stats));
  Object.assign(result, { framesDecoded: stats.framesDecoded, codec: stats.codec,
    idleTimeoutDisabled: await page.evaluate(() => window.castOptions.disableIdleTimeout),
    customNamespace: await page.evaluate(() => Object.keys(window.castOptions.customNamespaces)[0]) });
  result.ok = stats.framesDecoded > 30 && result.idleTimeoutDisabled === true;
} catch (error) {
  result.ok = false; result.error = String(error);
} finally {
  await browser.close();
}
console.log(JSON.stringify(result));
process.exit(result.ok ? 0 : 1);
