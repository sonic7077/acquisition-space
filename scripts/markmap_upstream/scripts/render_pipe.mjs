// Streaming 1920x1080@30fps renderer: Playwright screenshot -> ffmpeg stdin pipe (zero PNG disk bloat).
// Supports --from <idx> --to <idx> --out <mp4> [--audio <wav>] [--ffmpeg <bin>] [--preset <p>] [--crf <n>]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { launchBrowser } from './browser_launch.mjs';

const rootDir = path.resolve(process.cwd(), '..');
const arg = (k, d) => {
  const i = process.argv.indexOf(k);
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : d;
};

const FPS = 30;
const outFile = arg('--out', path.join(rootDir, 'video', 'video_only.mp4'));
const audioFile = arg('--audio', '');
const ffmpegBin = arg('--ffmpeg', process.env.MARKMAP_FFMPEG_PATH || process.env.HYPERFRAMES_FFMPEG_PATH || 'ffmpeg');
const preset = arg('--preset', 'medium');
const crf = arg('--crf', '18');
const progressBase = parseInt(arg('--progress-base', '0'), 10);
const progressSpan = parseInt(arg('--progress-span', '100'), 10);

fs.mkdirSync(path.dirname(outFile), { recursive: true });

const browser = await launchBrowser();
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
page.on('pageerror', e => console.error('[pageerror]', e.message));
await page.goto(pathToFileURL(path.join(rootDir, 'video', 'player.html')).href);
await page.waitForFunction(() => window.__ready === true, null, { timeout: 30000 });
await page.waitForTimeout(300);

const duration = await page.evaluate(() => window.__duration);
const total = Math.max(1, Math.round(duration * FPS));
const from = Math.max(0, parseInt(arg('--from', '0'), 10));
const to = Math.min(total, parseInt(arg('--to', String(total)), 10));
const count = Math.max(0, to - from);

const ffArgs = [
  '-y', '-loglevel', 'error',
  '-f', 'image2pipe', '-vcodec', 'png', '-framerate', String(FPS), '-i', 'pipe:0',
];
if (audioFile) {
  ffArgs.push('-i', audioFile);
}
ffArgs.push(
  '-c:v', 'libx264', '-preset', preset, '-crf', crf,
  '-pix_fmt', 'yuv420p', '-profile:v', 'high', '-level', '4.1',
  '-r', String(FPS),
);
if (audioFile) {
  ffArgs.push('-c:a', 'aac', '-b:a', '192k', '-ar', '48000', '-af', 'apad', '-shortest');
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
try {
  for (let i = from; i < to; i++) {
    const t = i / FPS;
    await page.evaluate(tt => window.__seek(tt), t);
    const buf = await page.screenshot({ type: 'png' });
    if (!ff.stdin.write(buf)) {
      await new Promise(resolve => ff.stdin.once('drain', resolve));
    }
    const done = i - from + 1;
    if (count > 0 && (done === count || done % 15 === 0)) {
      const pct = Math.min(100, progressBase + Math.floor((done * progressSpan) / count));
      if (pct !== lastPct) {
        console.log(`PROGRESS ${pct}`);
        lastPct = pct;
      }
    }
  }
  ff.stdin.end();
  await ffExit;
  console.log(`rendered ${from}..${to - 1} (${count} frames) in ${((Date.now() - t0) / 1000).toFixed(1)}s -> ${outFile}`);
} finally {
  await Promise.race([browser.close().catch(() => {}), new Promise(r => setTimeout(r, 4000))]);
}
process.exit(0);
