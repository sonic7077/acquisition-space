// film/typo.js — 质感档的「花字 / 标注 / 贴纸」层（全部画在场景坐标里，跟着镜头一起推近）
// 每个工厂返回 { node, update(local) }：local = 镜头内秒；at 是弹出的时刻。
import { S, group, clamp, lerp, kf, easeOutBack, easeOutCubic, easeInOutCubic, shade, text, roundRect } from '../lib.js';

const FONT = '"PingFang SC","Hiragino Sans GB","Noto Sans SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif';
const INK = '#1b1c24';
const YELLOW = '#ffd84d';

function vis(local, at, until) {
  if (local < at) return 0;
  let o = clamp((local - at) / 0.12);
  if (until !== undefined) o = Math.min(o, clamp((until - local) / 0.16));
  return o;
}

/** 花字：粗描边大字 + 硬投影 + 回弹放大 + 轻微摇摆 */
export function huazi(str, x, y, o = {}) {
  const { at = 0, until, size = 96, fill = YELLOW, stroke = INK, rot = -3, letter = 4, weight = 900 } = o;
  const node = group({ transform: `translate(${x} ${y})` });
  const inner = group({});
  node.appendChild(inner);
  const mk = (fillCol, strokeCol, sw, dx, dy, op) => {
    const g = group({ transform: `translate(${dx} ${dy})` });
    g.appendChild(text(str, { x: 0, y: 0, size, fill: fillCol, weight, anchor: 'middle', letter, stroke: strokeCol, sw, family: FONT, opacity: op }));
    return g;
  };
  inner.appendChild(mk(INK, INK, size * 0.17, 6, 7, 0.5));
  inner.appendChild(mk(fill, stroke, size * 0.16, 0, 0, 1));
  node.setAttribute('opacity', '0');
  return {
    node,
    update(local) {
      const op = vis(local, at, until);
      node.setAttribute('opacity', String(op));
      if (op <= 0) return;
      const p = kf(local, [[at, 0], [at + 0.28, 1]], easeOutBack);
      const wig = Math.sin((local - at) * 2.6) * 1.4;
      inner.setAttribute('transform', `rotate(${(rot + wig).toFixed(2)}) scale(${lerp(0.35, 1, p).toFixed(3)})`);
    },
  };
}

/** 标注：小纸签 + 引线 + 目标点。x,y 是纸签中心；toX,toY 是被指的物件位置 */
export function callout(o = {}) {
  const { text: str = '', x = 0, y = 0, toX = 0, toY = 0, at = 0, until, size = 36, fill = '#fff6dd', ink = INK, accent = '#c8462f' } = o;
  const node = group({});
  const w = str.length * size * 0.98 + 44, h = size + 26;
  // 纸签在 (x,y) 中心；引线从纸签边缘最近点出发
  const nx = clamp(toX, x - w / 2, x + w / 2), ny = clamp(toY, y - h / 2, y + h / 2);
  const line = S('line', { x1: nx, y1: ny, x2: toX, y2: toY, stroke: ink, 'stroke-width': 5, 'stroke-linecap': 'round', pathLength: 1, 'stroke-dasharray': 1, 'stroke-dashoffset': 1 });
  const dot = S('circle', { cx: toX, cy: toY, r: 8, fill: accent, stroke: '#fff', 'stroke-width': 3 });
  const ring = S('circle', { cx: toX, cy: toY, r: 8, fill: 'none', stroke: accent, 'stroke-width': 5, opacity: 0 });
  node.appendChild(line); node.appendChild(ring); node.appendChild(dot);
  const box = group({});
  box.appendChild(roundRect(x - w / 2 + 4, y - h / 2 + 5, w, h, 12, 'rgba(20,18,14,0.35)'));
  box.appendChild(roundRect(x - w / 2, y - h / 2, w, h, 12, fill, { stroke: ink, 'stroke-width': 4 }));
  box.appendChild(text(str, { x, y: y + size * 0.36, size, fill: ink, weight: 800, family: FONT, letter: 1 }));
  node.appendChild(box);
  node.setAttribute('opacity', '0');
  return {
    node,
    update(local) {
      const op = vis(local, at, until);
      node.setAttribute('opacity', String(op));
      if (op <= 0) return;
      const lp = kf(local, [[at, 0], [at + 0.22, 1]], easeOutCubic);
      line.setAttribute('stroke-dashoffset', String(1 - lp));
      const bp = kf(local, [[at + 0.14, 0], [at + 0.42, 1]], easeOutBack);
      const cx = x, cy = y;
      box.setAttribute('transform', `translate(${cx} ${cy}) scale(${lerp(0.5, 1, bp).toFixed(3)}) translate(${-cx} ${-cy})`);
      // 目标点脉冲
      const ph = ((local - at) % 1.1) / 1.1;
      ring.setAttribute('r', String(8 + ph * 26));
      ring.setAttribute('opacity', String(local > at + 0.2 ? (1 - ph) * 0.8 : 0));
    },
  };
}

/** 贴纸：爆炸星 + 字符（默认「！」）+ 回弹放大 + 摇晃 */
export function burst(x, y, o = {}) {
  const { at = 0, until, ch = '!', fill = YELLOW, ink = INK, r = 58, rot = 8, size = 64 } = o;
  const node = group({ transform: `translate(${x} ${y})` });
  const inner = group({});
  node.appendChild(inner);
  // 12 角爆炸星
  const pts = [];
  for (let i = 0; i < 24; i++) {
    const ang = (Math.PI * 2 * i) / 24 - Math.PI / 2;
    const rr = i % 2 === 0 ? r : r * 0.68;
    pts.push(`${(Math.cos(ang) * rr).toFixed(1)},${(Math.sin(ang) * rr).toFixed(1)}`);
  }
  inner.appendChild(S('polygon', { points: pts.join(' '), fill, stroke: ink, 'stroke-width': 8, 'stroke-linejoin': 'round' }));
  inner.appendChild(text(ch, { x: 0, y: size * 0.36, size, fill: ink, weight: 900, family: FONT }));
  node.setAttribute('opacity', '0');
  return {
    node,
    update(local) {
      const op = vis(local, at, until);
      node.setAttribute('opacity', String(op));
      if (op <= 0) return;
      const p = kf(local, [[at, 0], [at + 0.26, 1]], easeOutBack);
      const wob = Math.sin((local - at) * 5.2) * 6 * Math.exp(-(local - at) * 1.4);
      inner.setAttribute('transform', `rotate(${(rot + wob).toFixed(1)}) scale(${lerp(0.15, 1, p).toFixed(3)})`);
    },
  };
}

/** 贴纸：圆环脉冲（圈住某个东西，比如叫号屏的 A032） */
export function ring(cx, cy, rx, ry, o = {}) {
  const { at = 0, until, color = '#ff6b5b', sw = 8, loops = 2, dur = 0.9 } = o;
  const node = group({});
  const e1 = S('ellipse', { cx, cy, rx, ry, fill: 'none', stroke: color, 'stroke-width': sw, opacity: 0 });
  const e2 = S('ellipse', { cx, cy, rx, ry, fill: 'none', stroke: color, 'stroke-width': sw, opacity: 0 });
  node.appendChild(e1); node.appendChild(e2);
  return {
    node,
    update(local) {
      const op = vis(local, at, until);
      const lt = local - at;
      if (op <= 0 || lt < 0 || lt > loops * dur) { e1.setAttribute('opacity', 0); e2.setAttribute('opacity', 0); return; }
      for (const [i, e] of [[0, e1], [1, e2]]) {
        const ph = clamp((lt - i * dur / 2) / dur);
        const sc = 0.86 + 0.3 * ph;
        e.setAttribute('rx', (rx * sc).toFixed(1)); e.setAttribute('ry', (ry * sc).toFixed(1));
        e.setAttribute('opacity', (lt >= i * dur / 2 ? (1 - ph) * 0.95 * op : 0).toFixed(3));
      }
    },
  };
}

/** 小火花（短放射线，做点缀；at 时刻闪一下） */
export function sparks(x, y, o = {}) {
  const { at = 0, until, color = '#ffe39a', n = 8, r0 = 44, r1 = 74, sw = 7, dur = 0.5 } = o;
  const node = group({});
  const lines = [];
  for (let i = 0; i < n; i++) {
    const a = (Math.PI * 2 * i) / n + 0.3;
    const ln = S('line', { x1: x + Math.cos(a) * r0, y1: y + Math.sin(a) * r0, x2: x + Math.cos(a) * r1, y2: y + Math.sin(a) * r1, stroke: color, 'stroke-width': sw, 'stroke-linecap': 'round' });
    node.appendChild(ln); lines.push({ ln, a });
  }
  return {
    node,
    update(local) {
      const op = vis(local, at, until);
      const lt = local - at;
      if (op <= 0 || lt < 0 || lt > dur) { node.setAttribute('opacity', 0); return; }
      const p = lt / dur;
      node.setAttribute('opacity', String((1 - p) * op));
      const grow = 0.6 + 0.8 * p;
      lines.forEach(({ ln, a }) => {
        ln.setAttribute('x1', (x + Math.cos(a) * r0 * grow).toFixed(1)); ln.setAttribute('y1', (y + Math.sin(a) * r0 * grow).toFixed(1));
        ln.setAttribute('x2', (x + Math.cos(a) * (r0 + (r1 - r0) * (0.4 + grow * 0.6))).toFixed(1)); ln.setAttribute('y2', (y + Math.sin(a) * (r0 + (r1 - r0) * (0.4 + grow * 0.6))).toFixed(1));
      });
    },
  };
}