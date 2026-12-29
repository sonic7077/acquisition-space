// 跨平台铺项目目录（macOS / Windows 通用）：
//   node scripts/scaffold.mjs <项目目录> [--example]
// 建 tools/ video/ dist/ assets/audio/，拷入运行脚本、package.json + package-lock.json；--example 时补示例模板。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SKILL_DIR = path.resolve(__dirname, '..');
const args = process.argv.slice(2);
const proj = args.find(a => !a.startsWith('--'));
const withExample = args.includes('--example');

if (!proj) {
  console.error('用法: node scripts/scaffold.mjs <项目目录> [--example]');
  process.exit(1);
}
const PROJ = path.resolve(proj);
const S = (...p) => path.join(SKILL_DIR, ...p);
const P = (...p) => path.join(PROJ, ...p);
const copy = (src, dst) => { fs.mkdirSync(path.dirname(dst), { recursive: true }); fs.copyFileSync(src, dst); };

for (const d of ['tools', 'video', 'dist', path.join('assets', 'audio'), 'source']) fs.mkdirSync(P(d), { recursive: true });

for (const f of ['measure.mjs', 'build_timeline.mjs', 'build_player.mjs', 'preview.mjs', 'render.mjs', 'shot_overview.mjs', 'srt_to_timing.py', 'make_tts.py', 'make_mix.py', 'render_chunks.py']) {
  copy(S('scripts', f), P('tools', f));
}
copy(S('scripts', 'player_core.js'), P('video', 'player_core.js'));
copy(S('assets', 'package.json'), P('tools', 'package.json'));
if (fs.existsSync(S('assets', 'package-lock.json'))) copy(S('assets', 'package-lock.json'), P('tools', 'package-lock.json'));

if (withExample) {
  for (const [dst, src] of [
    ['outline.md', 'outline.md'],
    [path.join('video', 'script.json'), 'script.json'],
    [path.join('video', 'storyboard.json'), 'storyboard.json'],
  ]) {
    if (!fs.existsSync(P(dst))) copy(S('assets', 'example', src), P(dst));
  }
}
console.log('scaffold ok:', PROJ);