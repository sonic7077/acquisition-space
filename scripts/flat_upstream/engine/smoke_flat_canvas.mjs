// smoke_flat_canvas.mjs — Fast headless Chromium smoke test & multi-frame preview exporter for Tier-2 Flat Canvas scenes.
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { launchBrowser } from './browser_launch.mjs';

const arg = (k, d) => {
  const i = process.argv.indexOf(k);
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : d;
};

const stageDir = path.resolve(arg('--dir', process.cwd()));
const outDir = path.resolve(arg('--out-dir', path.join(stageDir, 'previews')));
const sampleTimesRaw = arg('--times', '');
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
  '.ttf': 'font/ttf',
};

const server = http.createServer((req, res) => {
  const urlPath = decodeURIComponent((req.url || '/').split('?')[0]);
  const rel = urlPath === '/' ? 'index.html' : urlPath.replace(/^\/+/, '');
  const full = path.resolve(stageDir, rel);
  if (!full.startsWith(stageDir) || !fs.existsSync(full) || fs.statSync(full).isDirectory()) {
    res.writeHead(404);
    res.end('Not found');
    return;
  }
  const ext = path.extname(full).toLowerCase();
  res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' });
  fs.createReadStream(full).pipe(res);
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
fs.mkdirSync(outDir, { recursive: true });

const pageErrors = [];
const browser = await launchBrowser();
try {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  page.on('pageerror', (err) => pageErrors.push(String(err && err.message ? err.message : err)));
  await page.goto(`http://127.0.0.1:${port}/index.html`, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => window.__ready === true || Boolean(window.__bootError), null, { timeout: 20000 });
  const bootErr = await page.evaluate(() => window.__bootError || '');
  if (bootErr) {
    console.log(JSON.stringify({ ok: false, errors: [bootErr], frames: [] }));
    process.exit(1);
  }
  const duration = await page.evaluate(() => Number(window.TOTAL || window.__duration || 10));
  let times = sampleTimesRaw
    ? sampleTimesRaw.split(',').map(Number).filter((v) => Number.isFinite(v) && v >= 0)
    : [0.08, 0.28, 0.50, 0.72, 0.90].map((f) => Number((duration * f).toFixed(2)));
  if (!times.length) times = [0.2, Math.max(0.5, duration * 0.5), Math.max(0.8, duration - 0.5)];

  const frames = [];
  for (let i = 0; i < times.length; i++) {
    const t = Math.max(0, Math.min(duration, times[i]));
    await page.evaluate((tt) => window.renderAt(tt), t);
    const fname = `preview_${i}.jpg`;
    const fpath = path.join(outDir, fname);
    await page.screenshot({ path: fpath, type: 'jpeg', quality: 84 });
    frames.push({ time: Number(t.toFixed(2)), path: fpath });
  }
  const ok = pageErrors.length === 0;
  console.log(JSON.stringify({ ok, duration, errors: pageErrors, frames }));
  process.exit(ok ? 0 : 1);
} finally {
  await browser.close();
  server.close();
}
