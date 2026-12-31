// Streaming 1920x1080@30fps Flat Vector renderer: Playwright screenshot -> ffmpeg stdin pipe.
// Serves staged workspace over ephemeral 127.0.0.1 HTTP server for ES module imports,
// performs 1st-frame warmup (prevents Chrome headless soft-light blend drop), zero PNG disk bloat.
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { launchBrowser } from './browser_launch.mjs';

const arg = (k, d) => {
  const i = process.argv.indexOf(k);
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : d;
};

const FPS = 30;
const stageDir = path.resolve(arg('--dir', process.cwd()));
const outFile = path.resolve(arg('--out', path.join(stageDir, 'video_only.mp4')));
const audioFile = arg('--audio', '');
const ffmpegBin = arg('--ffmpeg', process.env.MARKMAP_FFMPEG_PATH || process.env.HYPERFRAMES_FFMPEG_PATH || 'ffmpeg');
const preset = arg('--preset', 'medium');
const crf = arg('--crf', '18');
const progressBase = parseInt(arg('--progress-base', '0'), 10);
const progressSpan = parseInt(arg('--progress-span', '100'), 10);
// JPEG screenshots are several times cheaper than PNG (zlib) at 1920x1080 on CPU-only servers.
const frameFormat = arg('--format', 'png') === 'jpeg' ? 'jpeg' : 'png';
const jpegQuality = Math.max(60, Math.min(100, parseInt(arg('--quality', '92'), 10) || 92));
const shot = () => (frameFormat === 'jpeg'
  ? page.screenshot({ type: 'jpeg', quality: jpegQuality })
  : page.screenshot({ type: 'png' }));
let page;

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
  '.ttf': 'font/ttf',
  '.otf': 'font/otf',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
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

await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
fs.mkdirSync(path.dirname(outFile), { recursive: true });

const browser = await launchBrowser();
try {
  page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  page.on('pageerror', e => console.error('[flat pageerror]', e.message));
  await page.goto(`http://127.0.0.1:${port}/index.html`, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => window.__ready === true || Boolean(window.__bootError), null, { timeout: 30000 });
  const bootErr = await page.evaluate(() => window.__bootError || '');
  if (bootErr) throw new Error(`flat_player boot failed: ${bootErr}`);

  // Episode-80 headless Chrome warmup: discard first screenshot so soft-light blend layers initialize cleanly
  await page.evaluate(() => window.renderAt(0));
  await page.screenshot({ type: 'png' });

  const duration = await page.evaluate(() => window.TOTAL || window.__duration || 5);
  const total = Math.max(1, Math.round(duration * FPS));
  const from = Math.max(0, parseInt(arg('--from', '0'), 10));
  const to = Math.min(total, parseInt(arg('--to', String(total)), 10));
  const count = Math.max(0, to - from);

  const ffArgs = [
    '-y', '-loglevel', 'error',
    '-f', 'image2pipe', '-vcodec', frameFormat === 'jpeg' ? 'mjpeg' : 'png', '-framerate', String(FPS), '-i', 'pipe:0',
  ];
  if (audioFile) {
    ffArgs.push('-i', audioFile);
  }
  ffArgs.push(
    '-c:v', 'libx264', '-preset', preset, '-crf', crf, '-tune', 'animation',
    '-pix_fmt', 'yuv420p', '-profile:v', 'high', '-level', '4.1',
    '-r', String(FPS),
  );
  if (audioFile) {
    ffArgs.push('-c:a', 'aac', '-b:a', '192k', '-ar', '48000', '-ac', '2', '-af', 'apad', '-shortest');
  } else {
    ffArgs.push('-an');
  }
  ffArgs.push('-movflags', '+faststart', outFile);

  const ff = spawn(ffmpegBin, ffArgs, { stdio: ['pipe', 'ignore', 'pipe'] });
  let ffErr = '';
  ff.stderr.on('data', d => { ffErr += d.toString(); });
  const ffExit = new Promise((resolve, reject) => {
    ff.on('error', reject);
    ff.on('close', code => {
      if (code === 0) resolve();
      else reject(new Error(`ffmpeg exited ${code}: ${ffErr.slice(-600)}`));
    });
  });

  let lastPct = -1;
  const t0 = Date.now();
  for (let i = from; i < to; i++) {
    const t = i / FPS;
    await page.evaluate(tt => window.renderAt(tt), t);
    const buf = await shot();
    if (!ff.stdin.write(buf)) {
      await new Promise(resolve => ff.stdin.once('drain', resolve));
    }
    const done = i - from + 1;
    if (count > 0 && (done === count || done % 15 === 0)) {
      console.log(`FRAMES ${done} ${count}`);
      const pct = Math.min(100, progressBase + Math.floor((done * progressSpan) / count));
      if (pct !== lastPct) {
        console.log(`PROGRESS ${pct}`);
        lastPct = pct;
      }
    }
  }
  ff.stdin.end();
  await ffExit;
  console.log(`flat rendered ${from}..${to - 1} (${count} frames) in ${((Date.now() - t0) / 1000).toFixed(1)}s -> ${outFile}`);
} finally {
  await Promise.race([browser.close().catch(() => {}), new Promise(r => setTimeout(r, 4000))]);
  server.close();
}
process.exit(0);
