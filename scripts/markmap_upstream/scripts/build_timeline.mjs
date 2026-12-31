// 读 layout.json + timing.json + storyboard.json → timeline.json（绝对时间 + 世界坐标路径）
// v4: cards 卡片主题；笔迹持久保留（不淡出）；
//     标注 10 种：circle 圈 / underline 波浪线 / highlight 荧光 / mark 符号(cross/check/star) / num 序号 /
//                label 手写 / brace 大括号归类 / arrow 箭头连线 / strike 删除线 / sticky 便签气泡
//     支持 subtitles 字幕条（写进 timeline.subtitles，view 自动给字幕留底边）；
//     支持 audio 配置（交给 make_mix.py 生成笔迹音效 + BGM 混音）
import fs from 'node:fs';
import path from 'node:path';

const rootDir = path.resolve(process.cwd(), '..');
const read = f => JSON.parse(fs.readFileSync(path.join(rootDir, f), 'utf8'));
const layout = read('video/layout.json');
const timing = read('video/timing.json');
const sb = read('video/storyboard.json');

const W = 1920, H = 1080, FPS = 30;
const nodes = layout.nodes;
const boxOf = n => n.cardRect || n.textRect;
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const r2 = v => +v.toFixed(2);

// 屏幕像素速度（模拟人手）
const PEN_SPEED = 800;       // 画圈 px/s
const LINE_SPEED = 700;      // 划线 px/s
const MARK_SPEED = 760;      // 手绘符号/序号 px/s
const HL_SPEED = 1100;       // 荧光笔横扫 px/s
const BRACE_SPEED = 760;     // 大括号 px/s
const ARROW_SPEED = 760;     // 箭头 px/s
const CHAR_TIME = 0.28;      // 手写每字秒
const BASE_DRAW = 0.22;

function expandKeep(ids) {
  const set = new Set();
  for (const id of ids) {
    let cur = id;
    while (cur >= 0 && !set.has(cur)) { set.add(cur); cur = nodes[cur].parent; }
  }
  return [...set].sort((a, b) => a - b);
}

function anchorTime(at) {
  if (at.t != null) return at.t;
  if (at.endMinus != null) return timing.total - at.endMinus;
  const cl = timing.sentences[at.s].clauses[at.c];
  const frac = at.frac ?? 0;
  return cl.start + frac * (cl.end - cl.start) + (at.off ?? 0);
}

function unionRect(rects) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const r of rects) {
    x0 = Math.min(x0, r.x); y0 = Math.min(y0, r.y);
    x1 = Math.max(x1, r.x + r.w); y1 = Math.max(y1, r.y + r.h);
  }
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}

function polyLen(paths) {
  let total = 0;
  for (const pts of paths) for (let i = 1; i < pts.length; i++) total += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
  return total;
}

function pathsBBox(paths) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const pts of paths) for (const [x, y] of pts) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}
function expandBox(b, k) { return { x: b.x - k, y: b.y - k, w: b.w + 2 * k, h: b.h + 2 * k }; }
function boxUnion(a, b) {
  const x0 = Math.min(a.x, b.x), y0 = Math.min(a.y, b.y);
  const x1 = Math.max(a.x + a.w, b.x + b.w), y1 = Math.max(a.y + a.h, b.y + b.h);
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}

// ---------- 1. 笔迹几何（世界坐标） ----------
function mulberry32(a) {
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function circlePaths(rect, seed, isKw = false) {
  const rnd = mulberry32(seed);
  // kw=关键词级圈：字盒高 18，留更小余量让圈贴字、落在卡片内
  const padX = isKw ? 4.2 + rnd() * 1.5 : 6.5 + rnd() * 2.0;
  const padY = isKw ? 1.8 + rnd() * 0.9 : 1.5 + rnd() * 0.8;
  const cx = rect.x + rect.w / 2, cy = rect.y + rect.h / 2;
  const rx = rect.w / 2 + padX, ry = rect.h / 2 + padY;
  const turns = 1.09 + rnd() * 0.05;
  const start = -2.45 + rnd() * 0.5;
  const N = Math.max(56, Math.round((Math.PI * (rx + ry) * 2 * turns) / 11));
  const p1 = rnd() * 6.283, p2 = rnd() * 6.283, p3 = rnd() * 6.283;
  const jx = 1.2 * clamp(rx / 70, 0.35, 1), jy = 0.9 * clamp(ry / 16, 0.5, 1);
  const pts = [];
  for (let k = 0; k <= N; k++) {
    const u = k / N;
    const a = start + turns * 2 * Math.PI * u;
    const wob = 1 + 0.022 * Math.sin(3 * a + p1) + 0.008 * Math.sin(5 * a + p2) + 0.03 * u;
    const x = cx + rx * wob * Math.cos(a) + jx * Math.sin(2 * a + p3);
    const y = cy + ry * wob * Math.sin(a) + jy * Math.cos(3 * a + p3);
    pts.push([r2(x), r2(y)]);
  }
  return [pts];
}

function underlinePaths(rect, seed, isKw = false) {
  const rnd = mulberry32(seed);
  const x0 = isKw ? rect.x - 2 : rect.x - 4, x1 = isKw ? rect.x + rect.w + 2 : rect.x + rect.w + 4;
  const y0 = isKw ? rect.y + rect.h + 2.2 : rect.y + rect.h + 5.5;
  const amp = 1.4 + rnd() * 0.5, k = 0.075 + rnd() * 0.02, ph = rnd() * 6.283;
  function pass(dy, xa, xb, ampK) {
    const n = Math.max(18, Math.round((xb - xa) / 7));
    const pts = [];
    for (let i = 0; i <= n; i++) {
      const u = i / n;
      const x = xa + (xb - xa) * u;
      const y = y0 + dy + Math.sin((x - x0) * k + ph) * amp * ampK + (u - 0.5) * 0.8 * (rnd() - 0.5);
      pts.push([r2(x), r2(y)]);
    }
    return pts;
  }
  return [pass(0, x0, x1, 1), pass(1.9, x0 + (x1 - x0) * 0.16, x1 + 1, 0.62)];
}

// 荧光笔高亮：一条宽的半透明色带横扫整张卡片（世界坐标），乘色混合交给 player
function highlightPaths(rect, seed, isKw = false) {
  const rnd = mulberry32(seed);
  const x0 = isKw ? rect.x - 1 : rect.x + 3;
  const x1 = isKw ? rect.x + rect.w + 1 : rect.x + rect.w - 1 + rnd() * 3;
  const cy = rect.y + rect.h / 2 + 0.8;
  const slope = (rnd() - 0.5) * 0.012;
  const n = 18, pts = [];
  for (let i = 0; i <= n; i++) {
    const u = i / n;
    const x = x0 + (x1 - x0) * u;
    const y = cy + (x - x0) * slope + Math.sin(u * Math.PI * 2.2 + rnd()) * 0.4;
    pts.push([r2(x), r2(y)]);
  }
  return [pts];
}

// 删除线：一笔横穿卡片文字，略微上斜/下斜 + 手抖
function strikePaths(rect, seed, isKw = false) {
  const rnd = mulberry32(seed);
  const x0 = isKw ? rect.x - 2 : rect.x - 7, x1 = isKw ? rect.x + rect.w + 2 : rect.x + rect.w + 8;
  const yc = rect.y + rect.h / 2 + 0.5;
  const slope = (rnd() - 0.5) * 0.03;
  const ph = rnd() * 6.283;
  const n = Math.max(16, Math.round((x1 - x0) / 8));
  const pts = [];
  for (let i = 0; i <= n; i++) {
    const u = i / n;
    const x = x0 + (x1 - x0) * u;
    const y = yc + (x - (rect.x + rect.w / 2)) * slope + Math.sin(u * Math.PI * 2.6 + ph) * 0.55 + (rnd() - 0.5) * 0.3;
    pts.push([r2(x), r2(y)]);
  }
  return [pts];
}

// 手绘直线（带轻微弧度 + 抖动）
function handLine(ax, ay, bx, by, bow, rnd, n = 8) {
  const dx = bx - ax, dy = by - ay, len = Math.hypot(dx, dy) || 1, nx = -dy / len, ny = dx / len;
  const pts = [];
  for (let i = 0; i <= n; i++) {
    const u = i / n;
    const bo = (i === 0 || i === n) ? 0 : Math.sin(Math.PI * u) * bow;
    pts.push([r2(ax + dx * u + nx * bo + (rnd() - 0.5) * 0.25), r2(ay + dy * u + ny * bo + (rnd() - 0.5) * 0.25)]);
  }
  return pts;
}

// 手绘叉号 ✗
function crossPaths(cx, cy, s, seed) {
  const rnd = mulberry32(seed);
  return [
    handLine(cx - s, cy - s * 0.95, cx + s * 0.95, cy + s, 0.55 + rnd() * 0.35, rnd),
    handLine(cx + s * 0.98, cy - s, cx - s * 0.92, cy + s * 0.95, -0.5 - rnd() * 0.35, rnd),
  ];
}

// 手绘对勾 ✓：短下笔 + 长上挑
function checkPaths(cx, cy, s, seed) {
  const rnd = mulberry32(seed);
  return [
    handLine(cx - s, cy + s * 0.02, cx - s * 0.28, cy + s * 0.62, 0.35 + rnd() * 0.3, rnd, 5),
    handLine(cx - s * 0.28, cy + s * 0.62, cx + s * 1.05, cy - s * 0.82, -0.65 - rnd() * 0.4, rnd, 8),
  ];
}

// 手绘五角星 ★：一笔画五角星（外顶点隔点连线）
function starPaths(cx, cy, R, seed) {
  const rnd = mulberry32(seed);
  const verts = [];
  const rot = -Math.PI / 2 + (rnd() - 0.5) * 0.18;
  for (let k = 0; k < 5; k++) {
    const a = rot + k * (4 * Math.PI / 5);
    verts.push([cx + R * Math.cos(a), cy + R * Math.sin(a)]);
  }
  const pts = [];
  for (let k = 0; k < 5; k++) {
    const a = verts[k], b = verts[(k + 1) % 5];
    const seg = handLine(a[0], a[1], b[0], b[1], (rnd() - 0.5) * 1.0, rnd, 5);
    if (k > 0) seg.shift();
    pts.push(...seg);
  }
  return [pts];
}

// 手绘序号：小圈（数字本身用 Hannotate SC 手写字体在 player 里写出来）
function numRingPaths(cx, cy, seed) {
  const rnd = mulberry32(seed);
  const R = 12.6, ring = [];
  const turns = 1.1 + rnd() * 0.05, start = -2.35 + rnd() * 0.4, N = 40;
  const p1 = rnd() * 6.283;
  for (let k = 0; k <= N; k++) {
    const u = k / N, a = start + turns * 2 * Math.PI * u;
    const wob = 1 + 0.035 * Math.sin(2 * a + p1) + 0.05 * u;
    ring.push([r2(cx + R * wob * Math.cos(a)), r2(cy + R * 0.97 * wob * Math.sin(a))]);
  }
  return [ring];
}

// 大括号归类：沿着若干张卡片的外侧画一个手绘花括号（默认贴右边；side=left 贴左边）
// 几何：xa=括号两臂端点；xs=脊线；xt=中间尖角（朝着文字标签）
function braceGeom(rect, side, dx = 0) {
  const dir = side === 'left' ? -1 : 1;
  const xa = (dir > 0 ? rect.x + rect.w + 9 : rect.x - 9) + dx;
  const xs = xa + dir * 9;
  const xt = xs + dir * 9;
  const y0 = rect.y + 2, y1 = rect.y + rect.h - 2, ym = (y0 + y1) / 2;
  return { dir, xa, xs, xt, y0, y1, ym };
}
function bracePath(rect, side, seed, dx = 0) {
  const rnd = mulberry32(seed);
  const { dir, xa, xs, xt, y0, y1, ym } = braceGeom(rect, side, dx);
  const R = Math.min(11, (y1 - y0) / 6);
  const cubic = (p0, c1, c2, p1, n) => {
    const out = [];
    for (let i = 1; i <= n; i++) {
      const u = i / n, a = (1 - u) ** 3, b = 3 * (1 - u) ** 2 * u, c = 3 * (1 - u) * u * u, d = u ** 3;
      out.push([a * p0[0] + b * c1[0] + c * c2[0] + d * p1[0], a * p0[1] + b * c1[1] + c * c2[1] + d * p1[1]]);
    }
    return out;
  };
  let pts = [[xa, y0]];
  pts.push(...cubic([xa, y0], [xs, y0], [xs, y0], [xs, y0 + R], 8));
  const seg = (ax, ay, bx, by, n) => { for (let i = 1; i <= n; i++) pts.push([ax + (bx - ax) * i / n, ay + (by - ay) * i / n]); };
  seg(xs, y0 + R, xs, ym - R * 0.9, 8);
  // 脊线上半 → 中间尖角 → 脊线下半（两段二次曲线）
  for (let i = 1; i <= 8; i++) {
    const u = i / 8, a = (1 - u) ** 2, b = 2 * (1 - u) * u, d = u * u;
    pts.push([a * xs + b * xs + d * xt, a * (ym - R * 0.9) + b * ym + d * ym]);
  }
  for (let i = 1; i <= 8; i++) {
    const u = i / 8, a = (1 - u) ** 2, b = 2 * (1 - u) * u, d = u * u;
    pts.push([a * xt + b * xs + d * xs, a * ym + b * ym + d * (ym + R * 0.9)]);
  }
  seg(xs, ym + R * 0.9, xs, y1 - R, 8);
  pts.push(...cubic([xs, y1 - R], [xs, y1], [xs, y1], [xa, y1], 8));
  // 手抖：沿 x 加一点点正弦
  const p1 = rnd() * 6.283;
  const out = pts.map(([x, y], i) => [r2(x + Math.sin(i * 0.55 + p1) * 0.28 * dir), r2(y + (rnd() - 0.5) * 0.18)]);
  return [out];
}

// 箭头连线：从 from 卡片连到 to 卡片，微弯 + 手绘箭头
function edgePoint(rect, side, off) {
  const cx = rect.x + rect.w / 2, cy = rect.y + rect.h / 2;
  if (side === 'right') return [rect.x + rect.w + off, cy];
  if (side === 'left') return [rect.x - off, cy];
  if (side === 'top') return [cx, rect.y - off];
  return [cx, rect.y + rect.h + off];
}
function arrowGeom(fromRect, toRect, s, seed) {
  const rnd = mulberry32(seed);
  const fc = [fromRect.x + fromRect.w / 2, fromRect.y + fromRect.h / 2];
  const tc = [toRect.x + toRect.w / 2, toRect.y + toRect.h / 2];
  const dx = tc[0] - fc[0], dy = tc[1] - fc[1];
  let fs, ts;
  if (Math.abs(dx) >= Math.abs(dy) * 1.15) { fs = dx > 0 ? 'right' : 'left'; ts = dx > 0 ? 'left' : 'right'; }
  else { fs = dy > 0 ? 'bottom' : 'top'; ts = dy > 0 ? 'top' : 'bottom'; }
  if (s.fromSide) fs = s.fromSide;
  if (s.toSide) ts = s.toSide;
  const P0 = edgePoint(fromRect, fs, 5);
  const P1 = edgePoint(toRect, ts, 8);
  const vx = P1[0] - P0[0], vy = P1[1] - P0[1];
  const dist = Math.hypot(vx, vy) || 1;
  const nx = vy / dist, ny = -vx / dist;    // 行进方向顺时针 90°；正 bow 往这边鼓
  const bow = s.bow != null ? s.bow : Math.min(36, dist * 0.16);
  const C = [(P0[0] + P1[0]) / 2 + nx * bow, (P0[1] + P1[1]) / 2 + ny * bow];
  const shaft = [];
  const n = 28;
  for (let i = 0; i <= n; i++) {
    const u = i / n, a = (1 - u) ** 2, b = 2 * (1 - u) * u, d = u * u;
    shaft.push([r2(a * P0[0] + b * C[0] + d * P1[0] + (i > 0 && i < n ? (rnd() - 0.5) * 0.4 : 0)),
                r2(a * P0[1] + b * C[1] + d * P1[1] + (i > 0 && i < n ? (rnd() - 0.5) * 0.4 : 0))]);
  }
  const tx = P1[0] - C[0], ty = P1[1] - C[1];
  const ta = Math.atan2(ty, tx);
  const hl = s.head || 14, ha = s.headAngle ?? 0.48;
  const paths = [shaft];
  for (const sgn of [-1, 1]) {
    const hx = P1[0] - hl * Math.cos(ta + sgn * ha), hy = P1[1] - hl * Math.sin(ta + sgn * ha);
    paths.push(handLine(hx, hy, P1[0], P1[1], 0.4 * sgn, rnd, 5));
  }
  return paths;
}

// 便签气泡：把文字排成 1~N 行，算纸条盒子、尾巴三角形、文字基线
function stickyLayout(rect, s) {
  const size = s.size || 22;
  const maxChars = s.maxChars || 8;
  const rawLines = String(s.text).split('\n');
  const lines = [];
  for (const ln of rawLines) {
    for (let i = 0; i < ln.length; i += maxChars) lines.push(ln.slice(i, i + maxChars));
  }
  const padX = 14, padY = 11, lineH = Math.round(size * 1.36);
  const maxLen = Math.max(...lines.map(l => l.length));
  const w = Math.round(maxLen * size * 1.04 + padX * 2);
  const h = Math.round(padY * 2 + lines.length * lineH);
  const place = s.place || 'right';
  const gap = s.gap ?? 24, tip = 12;
  const cx = rect.x + rect.w / 2, cy = rect.y + rect.h / 2;
  const dx = s.dx ?? 0, dy = s.dy ?? 0;
  let x, y, tail;
  if (place === 'below') {
    x = cx - w / 2 + dx; y = rect.y + rect.h + gap + dy;
    tail = [[x + w / 2 - 9, y + 1], [x + w / 2 + 9, y + 1], [cx + dx, rect.y + rect.h + 8 + dy]];
  } else if (place === 'above') {
    x = cx - w / 2 + dx; y = rect.y - h - gap + dy;
    tail = [[x + w / 2 - 9, y + h - 1], [x + w / 2 + 9, y + h - 1], [cx + dx, rect.y - 8 + dy]];
  } else if (place === 'left') {
    x = rect.x - w - gap + dx; y = cy - h / 2 + dy;
    tail = [[x + w - 1, y + h / 2 - 9], [x + w - 1, y + h / 2 + 9], [rect.x - 8 + dx, cy + dy]];
  } else {
    x = rect.x + rect.w + gap + dx; y = cy - h / 2 + dy;
    tail = [[x + 1, y + h / 2 - 9], [x + 1, y + h / 2 + 9], [rect.x + rect.w + 8 + dx, cy + dy]];
  }
  x = Math.round(x); y = Math.round(y);
  return {
    box: { x, y, w, h }, lines, size, lineH, padX, padY, tail,
    rotate: s.rotate ?? -2,
    x: x + padX, y: y + padY + Math.round(size * 0.86),
    charCount: lines.reduce((a, l) => a + l.length, 0),
  };
}

// 关键词包围盒：用 measure.mjs 导出的逐字坐标拼出 kw 的矩形（世界坐标）
function kwRect(node, kw) {
  const txt = node.text;
  if (!Array.isArray(node.glyphs)) throw new Error(`node ${node.i} has no glyphs in layout.json — rerun measure.mjs`);
  const idx = txt.indexOf(kw);
  if (idx < 0) throw new Error(`kw not found: ${JSON.stringify(kw)} in node ${node.i} ${JSON.stringify(txt)}`);
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (let k = idx; k < idx + kw.length; k++) {
    const g = node.glyphs[k];
    if (!g) throw new Error(`glyph out of range for kw ${kw} in node ${node.i}`);
    x0 = Math.min(x0, g[1]); y0 = Math.min(y0, g[2]);
    x1 = Math.max(x1, g[1] + g[3]); y1 = Math.max(y1, g[2] + g[4]);
  }
  return { x: r2(x0), y: r2(y0), w: r2(x1 - x0), h: r2(y1 - y0) };
}

const INK = '#E0413A';
let strokes = sb.strokes.map((s, i) => {
  const t0 = anchorTime(s.at);
  const isArrow = s.kind === 'arrow';
  const KW_KINDS = ['circle', 'underline', 'highlight', 'strike'];
  const isKw = !!s.kw && KW_KINDS.includes(s.kind);
  if (s.kw && !isKw) throw new Error(`kw only valid on ${KW_KINDS.join('/')}: #${i} ${s.kind}`);
  if (isKw && (!s.targets || s.targets.length !== 1)) throw new Error(`kw needs exactly 1 target: #${i}`);
  const rect = isArrow ? null : (isKw ? kwRect(nodes[s.targets[0]], s.kw) : unionRect(s.targets.map(id => boxOf(nodes[id]))));
  const base = {
    i, kind: s.kind, t0: +t0.toFixed(3), targets: isArrow ? [s.from, s.to] : s.targets,
    color: s.color || INK, width: s.width || 3.0, opacity: 1,
    durOverride: s.dur != null ? s.dur : null,
    _rect: rect,
  };
  if (isKw) base.kw = s.kw;
  const seed = s.seed || 100 + i;
  if (s.kind === 'circle') base.paths = circlePaths(rect, seed, isKw);
  else if (s.kind === 'underline') base.paths = underlinePaths(rect, seed, isKw);
  else if (s.kind === 'highlight') {
    base.paths = highlightPaths(rect, seed, isKw);
    base.color = s.color || '#FFDD3C'; base.width = s.width || 18; base.opacity = s.strokeOpacity ?? 0.78;
  } else if (s.kind === 'strike') {
    base.paths = strikePaths(rect, seed, isKw);
    base.width = s.width || 3.2;
  } else if (s.kind === 'mark') {
    const shape = s.shape || 'cross';
    const size = s.size || (shape === 'star' ? 10.5 : 9.5);
    const cx = rect.x + rect.w + (s.dx ?? 10), cy = rect.y + (s.dy ?? 2);
    base.shape = shape;
    if (shape === 'cross') base.paths = crossPaths(cx, cy, size, seed);
    else if (shape === 'check') { base.paths = checkPaths(cx, cy, size, seed); if (!s.color) base.color = '#1E9E5A'; base.width = s.width || 3.2; }
    else if (shape === 'star') { base.paths = starPaths(cx, cy, size, seed); if (!s.color) base.color = '#EFA51C'; base.width = s.width || 3.0; }
    else throw new Error('unsupported mark shape ' + shape);
    base.extraBox = expandBox(pathsBBox(base.paths), 4);
  } else if (s.kind === 'num') {
    const cx = rect.x + rect.w + (s.dx ?? 11), cy = rect.y + (s.dy ?? 0);
    base.paths = numRingPaths(cx, cy, seed);
    base.width = s.width || 2.8;
    base.text = String(s.digit); base.x = r2(cx); base.y = r2(cy); base.size = s.size || 17.5; base.rotate = 0;
    base.extraBox = expandBox(pathsBBox(base.paths), 4);
  } else if (s.kind === 'label') {
    const size = s.size || 20;
    const est = Math.ceil(s.text.length * size * 1.04);
    const dx = s.dx ?? 0, dy = s.dy ?? 0;
    let x, y, anchor = 'start';
    if (s.place === 'below') { x = rect.x + 4 + dx; y = rect.y + rect.h + 34 + dy; }
    else if (s.place === 'above') { x = rect.x + 4 + dx; y = rect.y - 12 + dy; }
    else if (s.place === 'left') { x = rect.x - 22 + dx; y = rect.y + rect.h / 2 + 7 + dy; anchor = 'end'; }
    else { x = rect.x + rect.w + 22 + dx; y = rect.y + rect.h / 2 + 7 + dy; }   // right（默认）：与卡片文字基线对齐
    base.text = s.text; base.x = r2(x); base.y = r2(y); base.size = size;
    base.rotate = s.rotate ?? -2;
    base.textAnchor = anchor;
    base.extraBox = {
      x: anchor === 'end' ? x - est - 4 : x - 2,
      y: y - size * 1.05,
      w: est + 6,
      h: size * 1.4,
    };
  } else if (s.kind === 'brace') {
    const side = s.side || 'right';
    const bdx = s.dx ?? 0;
    const g = braceGeom(rect, side, bdx);
    base.side = side;
    base.paths = bracePath(rect, side, seed, bdx);
    base.width = s.width || 3.0;
    base.extraBox = expandBox(pathsBBox(base.paths), 4);
    if (s.text) {
      const size = s.size || 20;
      base.text = s.text; base.size = size;
      base.x = r2(g.xt + g.dir * 8);
      base.y = r2(g.ym + size * 0.36);
      base.rotate = s.rotate ?? -1.5;
      base.textAnchor = g.dir > 0 ? 'start' : 'end';
      const est = Math.ceil(s.text.length * size * 1.05) + 6;
      const tb = { x: g.dir > 0 ? base.x - 2 : base.x - est, y: base.y - size * 1.05, w: est, h: size * 1.4 };
      base.extraBox = boxUnion(base.extraBox, tb);
    }
  } else if (s.kind === 'arrow') {
    if (!s.from || !s.to) throw new Error('arrow needs from/to');
    const fr = boxOf(nodes[s.from]), tr = boxOf(nodes[s.to]);
    base.from = s.from; base.to = s.to;
    base.paths = arrowGeom(fr, tr, s, seed);
    base.width = s.width || 3.0;
    base.extraBox = expandBox(pathsBBox(base.paths), 6);
  } else if (s.kind === 'sticky') {
    const lay = stickyLayout(rect, s);
    Object.assign(base, {
      text: s.text, box: lay.box, lines: lay.lines, size: lay.size, lineH: lay.lineH,
      padX: lay.padX, padY: lay.padY, tail: lay.tail.map(p => [r2(p[0]), r2(p[1])]), rotate: lay.rotate,
      x: r2(lay.x), y: r2(lay.y), charCount: lay.charCount,
      paperColor: s.paperColor || '#FFF3B0', plus: s.plusColor || '#E3C55C', inkColor: s.inkColor || '#3F3324',
    });
    base.extraBox = expandBox(boxUnion(lay.box, pathsBBox([lay.tail])), 8);
  } else {
    throw new Error('unsupported stroke kind ' + s.kind);
  }
  return base;
});

// ---------- 2. 取景框（字幕条开启时给底部留白） ----------
const sc = sb.subtitles;
const subEnabled = sc === true || (sc != null && typeof sc === 'object' && sc.enabled !== false);
const subCfg = (sc && typeof sc === 'object') ? sc : {};
const subSize = subCfg.size || 42, subBottom = subCfg.bottom ?? 34;
// 资质名片：仅当 storyboard.badge 显式提供 name/license_no 且未禁用时开启（避免泄露第三方个人信息）
const BADGE_DEFAULTS = {
  enabled: true, name: '', role: '', org: '', license_no: '',
  pos: 'bottom-left', left: 40, bottom: 34,
};
let badge = (sb.badge && typeof sb.badge === 'object' && sb.badge.enabled !== false)
  ? { ...BADGE_DEFAULTS, ...sb.badge }
  : null;
if (badge && !String(badge.name || '').trim() && !String(badge.license_no || '').trim()) {
  badge = null;
}
if (badge) {
  for (const k of ['name', 'role', 'org', 'license_no']) if (typeof badge[k] !== 'string') badge[k] = '';
  badge.pos = badge.pos === 'bottom-right' ? 'bottom-right' : 'bottom-left';
  badge.left = Number.isFinite(+badge.left) ? +badge.left : 40;
  badge.bottom = Number.isFinite(+badge.bottom) ? +badge.bottom : 34;
}
// 名片高度与 player_core.js #certBadge 的排版一致：上下 padding 21 + 边框 3 + 三行(25/17/15px×1.25 + 间距)
const badgeH = badge ? Math.ceil(24 + 25 * 1.25 + (badge.org ? 3 + 17 * 1.25 : 0) + (badge.license_no ? 2 + 15 * 1.25 : 0)) : 0;
const subReserve = subEnabled ? Math.round(subBottom + subSize * 1.35 + 22 + 16) : 40;
const badgeReserve = badge ? Math.ceil(badge.bottom + badgeH + 12) : 40;
const view = { left: 130, right: 130, top: 40, bottom: Math.max(subReserve, badgeReserve) };
const AVAIL_W = W - view.left - view.right, AVAIL_H = H - view.top - view.bottom, ZOOM_MAX = 2.5;

function shotPose(shot, extraBoxes = []) {
  const isAll = shot.fit === 'all';
  let rects;
  if (isAll) rects = [layout.bounds];
  else rects = shot.fit.map(id => boxOf(nodes[id]));
  if (extraBoxes.length) rects = rects.concat(extraBoxes);
  const bbox = unionRect(rects);
  const pad = isAll ? 8 : 26;
  const bw = bbox.w + pad * 2, bh = bbox.h + pad * 2;
  const zoom = Math.min(AVAIL_W / bw, AVAIL_H / bh, ZOOM_MAX);
  return {
    cx: +(bbox.x + bbox.w / 2).toFixed(2), cy: +(bbox.y + bbox.h / 2).toFixed(2),
    zoom: +zoom.toFixed(4),
  };
}

let shots = sb.shots.map((s, i) => {
  let t = anchorTime(s.at);
  if (i === 0) t = 0;
  const pose = shotPose(s);
  return {
    i, t: +t.toFixed(3), dur: s.dur ?? 0, ...pose, keep: s.keep == null ? null : expandKeep(s.keep),
    _fit: s.fit, _extra: [],
  };
});

// 笔迹归到所属镜头（按 t0）
for (const st of strokes) {
  let k = 0;
  for (let i = 0; i < shots.length; i++) if (shots[i].t <= st.t0) k = i;
  st.shotIndex = k;
  if (st.extraBox && shots[k]._fit !== 'all') shots[k]._extra.push(st.extraBox);
}
// 把标注（标签/便签/大括号/箭头）并入取景框后重算镜头 pose；中段与片尾全景同步包入已画出的外侧标注，防止右翼便签出画裁切
shots = shots.map((sh, i) => {
  const s = sb.shots[i];
  const extras = sh._fit === 'all'
    ? (i > 0 ? strokes.filter(st => st.extraBox && st.t0 <= sh.t + 0.25).map(st => st.extraBox) : [])
    : sh._extra;
  const pose = shotPose(s, extras);
  return { ...sh, ...pose };
});

// ---------- 3. 时长（按该镜头最终 zoom 换算成屏幕像素） ----------
for (const st of strokes) {
  const zoom = shots[st.shotIndex].zoom;
  let dur;
  if (st.durOverride != null) dur = st.durOverride;
  else if (st.kind === 'circle') {
    const r = st._rect;
    const rx = r.w / 2 + 8, ry = r.h / 2 + 2;
    const per = 2 * Math.PI * Math.sqrt((rx * rx + ry * ry) / 2);
    dur = clamp(BASE_DRAW + per * zoom / PEN_SPEED, 0.55, 1.9);
  } else if (st.kind === 'underline') {
    dur = clamp(0.18 + (st._rect.w + 10) * zoom / LINE_SPEED, 0.45, 1.2);
  } else if (st.kind === 'highlight') {
    dur = clamp(0.12 + (st._rect.w + 4) * zoom / HL_SPEED, 0.42, 0.9);
  } else if (st.kind === 'strike') {
    dur = clamp(0.18 + (st._rect.w + 15) * zoom / LINE_SPEED, 0.45, 1.1);
  } else if (st.kind === 'mark') {
    dur = clamp(0.16 + polyLen(st.paths) * zoom / MARK_SPEED, 0.32, 0.85);
  } else if (st.kind === 'num') {
    dur = clamp(0.22 + polyLen(st.paths) * zoom / 650, 0.55, 0.95);
  } else if (st.kind === 'label') {
    dur = clamp(0.25 + CHAR_TIME * st.text.length, 0.6, 1.9);
  } else if (st.kind === 'brace') {
    const drawDur = clamp(0.18 + polyLen(st.paths) * zoom / BRACE_SPEED, 0.45, 1.6);
    const textDur = st.text ? clamp(0.18 + CHAR_TIME * st.text.length, 0.4, 1.6) : 0;
    st.pathDur = +drawDur.toFixed(2); st.textDur = +textDur.toFixed(2);
    dur = drawDur + textDur;
  } else if (st.kind === 'arrow') {
    dur = clamp(0.2 + polyLen(st.paths) * zoom / ARROW_SPEED, 0.45, 1.35);
  } else if (st.kind === 'sticky') {
    const popDur = 0.16;
    const textDur = clamp(0.18 + CHAR_TIME * st.charCount, 0.5, 1.9);
    st.popDur = popDur; st.textDur = +textDur.toFixed(2);
    dur = popDur + textDur;
  }
  st.dur = +dur.toFixed(2);
  st.t1 = +(st.t0 + st.dur).toFixed(3);
}
// 笔迹不淡出：全部保留到片尾（hide 字段保留为 null，仅供旧版 player 兼容）
for (const st of strokes) st.hide = null;

// ---------- 4. 字幕条（按分句，句内无缝衔接） ----------
let subtitles = [];
if (subEnabled) {
  for (const s of timing.sentences) {
    const cs = s.clauses || [];
    for (let j = 0; j < cs.length; j++) {
      const t0 = Math.max(0, cs[j].start - 0.04);
      const t1 = j + 1 < cs.length ? cs[j + 1].start - 0.04 : cs[j].end + 0.22;
      subtitles.push({ t0: +t0.toFixed(3), t1: +t1.toFixed(3), text: cs[j].text.replace(/\s+$/, '') });
    }
  }
}

// ---------- 5. 校验：笔迹不互相重叠、不跨镜头 ----------
let warn = 0;
const sorted = [...strokes].sort((a, b) => a.t0 - b.t0);
for (let i = 0; i < sorted.length; i++) {
  const s = sorted[i];
  const nextShotT = s.shotIndex + 1 < shots.length ? shots[s.shotIndex + 1].t : Infinity;
  if (s.t1 > nextShotT - 0.02) { warn++; console.log(`[WARN 跨镜头] #${s.i} ${s.kind} ${s.t0}→${s.t1} 越过下一镜头 ${nextShotT} targets=${(s.targets || [s.from]).join(',')} ${s.text || ''}`); }
  if (i + 1 < sorted.length) {
    const n = sorted[i + 1];
    if (n.t0 < s.t1 - 0.01) { warn++; console.log(`[WARN 重叠] #${s.i}(${s.t1}) 与 #${n.i}(${n.t0}) 重叠 ${s.kind}/${n.kind} targets=${(s.targets || [s.from]).join(',')}→${(n.targets || [n.from]).join(',')}`); }
  }
}

const audio = { bgm: false, sfx: false, ...(sb.audio || {}) };   // 定稿：默认无 BGM、无笔迹音效
const videoDuration = +(timing.total + 1.1).toFixed(3);
const timeline = {
  meta: {
    fps: FPS, width: W, height: H, videoDuration, view,
    audio: 'assets/audio/demo_tts.wav', mix: 'assets/audio/mix.wav',
    timingTotal: timing.total, penSpeedPxPerSec: PEN_SPEED,
    persistent: true, audioCfg: audio,
    subtitles: subtitles.length ? { size: subSize, bottom: subBottom } : null,
    badge: badge || undefined,
    note: '笔迹不淡出、节点不变淡；绝对时间由 timing.json 分句锚点算出；换真人配音后改 timing.json 重跑即可',
  },
  shots: shots.map(({ _fit, _extra, ...rest }) => rest),
  strokes: strokes.map(({ _rect, extraBox, durOverride, ...rest }) => rest),
  subtitles,
};
fs.writeFileSync(path.join(rootDir, 'video', 'timeline.json'), JSON.stringify(timeline, null, 1));
console.log('videoDuration', videoDuration, 'shots', shots.length, 'strokes', strokes.length, 'warnings', warn);
const cnt = {}; for (const s of strokes) cnt[s.kind] = (cnt[s.kind] || 0) + 1;
console.log('kinds', JSON.stringify(cnt));
console.log('subtitles', subtitles.length, 'view', JSON.stringify(view));
console.log('--- shots ---');
for (const s of shots) console.log(`  t=${String(s.t).padStart(6)} dur=${s.dur} zoom=${s.zoom} center=(${s.cx},${s.cy})`);
console.log('--- strokes ---');
for (const s of sorted) console.log(`  #${String(s.i).padStart(2)} ${s.kind.padEnd(9)} ${s.t0.toFixed(2)}→${s.t1.toFixed(2)} (${s.dur}s) shot=${s.shotIndex} targets=${(s.targets || [s.from]).join(',')} ${s.kw ? 'kw=' + s.kw : ''} ${s.text || s.shape || s.digit || ''}${s.kind === 'arrow' ? ' ' + s.from + '→' + s.to : ''}`);