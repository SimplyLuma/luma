// SPDX-License-Identifier: MPL-2.0
// node screens.mjs URL CODE OUT_DIR — screenshots of the receiver page on a phone and a
// laptop viewport, light and dark: join screen, wrong code, waiting, playing.
import { chromium } from 'playwright-core';
const [url, code, out] = process.argv.slice(2);
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || '/usr/lib64/chromium-browser/headless_shell',
  args: ['--autoplay-policy=no-user-gesture-required'] });
for (const [name, viewport, scheme] of [['phone', { width: 390, height: 844 }, 'light'], ['phone-dark', { width: 390, height: 844 }, 'dark'],
  ['laptop', { width: 1280, height: 800 }, 'dark']]) {
  const page = await browser.newPage({ viewport, colorScheme: scheme, bypassCSP: true, deviceScaleFactor: 2 });
  await page.goto(url);
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${out}/${name}-join.png` });
  await page.fill('#code', '000 001');
  await page.click('#join-button');
  await page.waitForFunction(() => window.beam?.state === 'ended', null, { timeout: 10000 });
  await page.screenshot({ path: `${out}/${name}-wrong-code.png` });
  await page.fill('#code', code);
  await page.click('#join-button');
  await page.waitForFunction(() => window.beam?.state === 'playing', null, { timeout: 20000 });
  await page.mouse.move(viewport.width / 2, viewport.height / 2);
  await page.mouse.down(); await page.mouse.up();
  await page.waitForTimeout(1500);
  await page.screenshot({ path: `${out}/${name}-playing.png` });
  await page.close();
}
await browser.close();
console.log('screens: ok');
