// 抽关键帧做静态自检（不渲染整片）
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { launchBrowser } from './browser_launch.mjs';

const rootDir = path.resolve(process.cwd(), '..');
const qaDir = path.join(rootDir, 'video', 'qa');
fs.mkdirSync(qaDir, { recursive: true });
const times = process.argv.slice(2).map(Number);
const T = times.length ? times : [0.3, 2.3, 5.2, 8.5, 12.4, 16.8, 18.6, 22.4, 26.3, 28.4, 34.5, 40.8, 43.4, 46.8, 49.0, 54.4, 56.7, 59.6, 63.0];

const browser = await launchBrowser();
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
page.on('pageerror', e => console.log('[pageerror]', e.message));
page.on('console', m => { if (m.type() === 'error') console.log('[console.error]', m.text()); });
await page.goto(pathToFileURL(path.join(rootDir, 'video', 'player.html')).href);
await page.waitForFunction(() => window.__ready === true, null, { timeout: 20000 });
await page.waitForTimeout(700);
for (const t of T) {
  await page.evaluate(tt => window.__seek(tt), t);
  await page.waitForTimeout(60);
  const fn = path.join(qaDir, `t_${t.toFixed(2).padStart(5, '0')}.png`);
  await page.screenshot({ path: fn });
  console.log('shot', t);
}
await browser.close();