// 逐帧截屏：page.evaluate(__seek(t)) → screenshot；支持 --from/--to 分段
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { launchBrowser } from './browser_launch.mjs';

const rootDir = path.resolve(process.cwd(), '..');
const arg0 = (k, d) => { const i = process.argv.indexOf(k); return i >= 0 ? process.argv[i + 1] : d; };
const framesDir = arg0('--dir', path.join(rootDir, 'video', 'frames'));
fs.mkdirSync(framesDir, { recursive: true });
const FPS = 30;

const arg = (k, d) => { const i = process.argv.indexOf(k); return i >= 0 ? process.argv[i + 1] : d; };

const browser = await launchBrowser();
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
page.on('pageerror', e => console.log('[pageerror]', e.message));
await page.goto(pathToFileURL(path.join(rootDir, 'video', 'player.html')).href);
await page.waitForFunction(() => window.__ready === true, null, { timeout: 20000 });
await page.waitForTimeout(800);
const duration = await page.evaluate(() => window.__duration);
const total = Math.round(duration * FPS);
const from = parseInt(arg('--from', '0'), 10);
const to = Math.min(total, parseInt(arg('--to', String(total)), 10));
console.log(`duration=${duration}s totalFrames=${total} render ${from}..${to - 1}`);
const t0 = Date.now();
for (let i = from; i < to; i++) {
  const t = i / FPS;
  await page.evaluate(tt => window.__seek(tt), t);
  const fn = path.join(framesDir, `f_${String(i).padStart(5, '0')}.png`);
  await page.screenshot({ path: fn, type: 'png' });
  if (i % 100 === 0) console.log(`frame ${i}/${total} elapsed ${((Date.now() - t0) / 1000).toFixed(1)}s`);
}
console.log('done', from, '..', to, 'elapsed', ((Date.now() - t0) / 1000).toFixed(1) + 's');
// 防御：并发渲染时偶发 browser.close() 不返回，最多等 4s 后强制退出（所有帧已落盘）
await Promise.race([browser.close().catch(() => {}), new Promise(r => setTimeout(r, 4000))]);
process.exit(0);