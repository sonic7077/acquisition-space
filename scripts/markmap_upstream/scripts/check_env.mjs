// 跨平台环境自检：node scripts/check_env.mjs （macOS / Windows 通用）
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const WIN = process.platform === 'win32';
const MAC = process.platform === 'darwin';
let ok = 0, bad = 0;
const pass = m => { console.log('  [OK] ' + m); ok++; };
const fail = (m, how) => { console.log('  [缺] ' + m + '  →  ' + how); bad++; };
const warn = m => console.log('  [注意] ' + m);
const run = (cmd, args, opt = {}) => spawnSync(cmd, args, { encoding: 'utf8', timeout: 20000, ...opt });

console.log(`== markmap-explainer-video 环境自检（${WIN ? 'Windows' : MAC ? 'macOS' : os.platform()}）==`);

// 1) 系统
if (MAC) pass(`macOS ${run('sw_vers', ['-productVersion']).stdout?.trim() || ''}`);
else if (WIN) pass(`Windows ${os.release()}`);
else fail(`当前系统 ${os.platform()}`, '本 skill 支持 macOS / Windows；Linux 需自行装中文字体并用真人录音');

// 2) Node ≥ 20
const nv = process.versions.node;
if (parseInt(nv, 10) >= 20) pass(`node v${nv}`); else fail(`node v${nv} 版本过低`, '装 Node 22 LTS：https://nodejs.org/ 或 brew install node@22 / winget install OpenJS.NodeJS.LTS');
const npmv = run(WIN ? 'npm.cmd' : 'npm', ['-v'], { shell: WIN });
if (npmv.status === 0) pass(`npm ${npmv.stdout.trim()}`); else fail('未找到 npm', '随 Node 一起安装');

// 3) Python3 + numpy
let py = null;
const cands = WIN ? [['py', ['-3']], ['python', []], ['python3', []]] : [['python3', []], ['python', []]];
for (const [cmd, pre] of cands) {
  const r = run(cmd, [...pre, '-c', 'import sys; print(sys.version.split()[0])']);
  if (r.status === 0) { py = { cmd, pre, ver: (r.stdout || '').trim() }; break; }
}
if (py) {
  pass(`python3 ${py.ver}（命令：${py.cmd} ${py.pre.join(' ')}）`);
  const nr = run(py.cmd, [...py.pre, '-c', 'import numpy; print(numpy.__version__)']);
  if (nr.status === 0) pass(`numpy ${nr.stdout.trim()}`);
  else fail('缺 numpy', `${py.cmd} ${py.pre.join(' ')} -m pip install numpy`);
} else fail('未找到 python3', 'macOS: brew install python@3；Windows: 到 python.org 装 Python 3（勾 Add to PATH）');

// 4) ffmpeg / ffprobe
for (const t of ['ffmpeg', 'ffprobe']) {
  const r = run(t, ['-version']);
  if (r.status === 0) pass(`${t} (${r.stdout.split('\n')[0].slice(0, 46)}…)`);
  else fail(`未装 ${t}`, 'macOS: brew install ffmpeg；Windows: winget install Gyan.FFmpeg（或 choco install ffmpeg），装完重开终端');
}

// 5) Google Chrome（脚本用 channel:'chrome'，需要正式版 Chrome）
const chromePaths = WIN
  ? [path.join(process.env.ProgramFiles || 'C:\\Program Files', 'Google', 'Chrome', 'Application', 'chrome.exe'),
     path.join(process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)', 'Google', 'Chrome', 'Application', 'chrome.exe'),
     path.join(process.env.LOCALAPPDATA || '', 'Google', 'Chrome', 'Application', 'chrome.exe')]
  : ['/Applications/Google Chrome.app'];
if (chromePaths.some(p => p && fs.existsSync(p))) pass('Google Chrome');
else fail('未装正式版 Google Chrome', WIN ? 'winget install Google.Chrome（或到 google.com/chrome 下载；不要用 Edge/Chromium 代替）' : '装正式版 Chrome 到 /Applications');

// 6) 真人配音路径（mp3 + srt → srt_to_timing.py）不需要任何系统 TTS；下面只检查「可选」的占位配音（没录音打草稿用）
console.log('  -- 以下为可选：没录音时打草稿用的占位 TTS（真人配音 MP3+SRT 路径不依赖它）--');
if (MAC) {
  const r = run('say', ['-v', '?']);
  if (r.status === 0 && /Tingting/.test(r.stdout || '')) pass('可选：say 中文音色 Tingting');
  else warn('未检测到 say Tingting —— 不影响真人配音（mp3+srt）主线；要打草稿再装中文语音');
} else if (WIN) {
  const ps = "Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; $v=@($s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'zh-*' } | ForEach-Object { $_.VoiceInfo.Name }); if($v.Count){$v -join ', '}else{'NONE'}";
  const r = run('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', ps]);
  const out = (r.stdout || '').trim();
  if (r.status === 0 && out && out !== 'NONE') pass(`可选：Windows 中文语音包（${out}）`);
  else warn('Windows 未装中文语音包 —— 不影响真人配音（mp3+srt）主线；要打草稿可在 设置→时间和语言→语音 添加「中文(简体)」');
}

// 7) 字体（手写体 + 字幕体）
if (MAC) {
  const fl = run('fc-list', []);
  let list = fl.status === 0 ? fl.stdout : '';
  if (!list) { const sp = run('system_profiler', ['SPFontsDataType']); list = sp.stdout || ''; }
  if (list.includes('Hannotate SC')) pass('字体 Hannotate SC（手写体）');
  else fail('缺字体 Hannotate SC', '打开「字体册」搜 Hannotate SC / 手札体-简 → 点下载（会回退 HanziPen SC / Kaiti SC，手写字会变样）');
  if (list.includes('PingFang SC')) pass('字体 PingFang SC（字幕）');
  else warn('未检测到 PingFang SC，字幕会回退系统无衬线，不影响跑通');
} else if (WIN) {
  const fonts = path.join(process.env.WINDIR || 'C:\\Windows', 'Fonts');
  const has = f => fs.existsSync(path.join(fonts, f));
  if (has('simkai.ttf') || has('kaiti.ttf')) pass('字体 楷体 KaiTi（手写体回退）');
  else warn('没找到楷体 simkai.ttf：手写标注会回退微软雅黑，能跑通但手写味弱（可装 Office/中文字体包补楷体）');
  if (has('msyh.ttc') || has('msyh.ttf')) pass('字体 微软雅黑 Microsoft YaHei（字幕/名片）');
  else fail('缺微软雅黑', 'Windows 简体中文系统自带；缺的话从中文语言包/字体包补 msyh.ttc');
}

// 8) 磁盘：短片 2GB，长片 ≥ 8GB
try {
  const st = fs.statfsSync(process.cwd());
  const gb = (st.bavail * st.bsize) / 1e9;
  if (gb >= 8) pass(`磁盘可用 ${gb.toFixed(1)}GB`);
  else if (gb >= 2) warn(`磁盘仅剩 ${gb.toFixed(1)}GB：短片够用，10 分钟长片请用 render_chunks.py 分块渲染`);
  else fail(`磁盘仅剩 ${gb.toFixed(1)}GB`, '至少清出 2GB 再跑');
} catch { /* ignore */ }

console.log('----');
console.log(`通过 ${ok} 项，缺失 ${bad} 项。`);
console.log(bad === 0 ? '环境齐活，下一步：node scripts/scaffold.mjs <项目目录> --example' : '先把 [缺] 项补齐，再跑流水线。');
process.exit(0);