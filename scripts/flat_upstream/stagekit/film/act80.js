// film/act80.js — 质感档 v3「表演优先」动作库（80 集首用，已回流模板）
// 把 pixel-explainer 的 motion 词汇翻成 SVG 版：popIn / dropIn / unfold / flipTo / shakeIt / squash / toss /
// tickUp / gavelHit，外加 person2 两骨 IK「手够向画面坐标」handAt。
// 约定：这些函数只写 transform / opacity，不建元素、不碰 color；返回值都是 0..1 的进度。
import { clamp, easeOutBack, easeOutCubic, easeInOutCubic } from '../lib.js';
/* 模板自包含：不依赖 props80 的 setAt */
const setAt = (g, x, y, rot = 0, s = 1) => g.setAttribute('transform', `translate(${x.toFixed(1)} ${y.toFixed(1)}) rotate(${rot.toFixed(2)}) scale(${s} ${s})`);

/* ============ 人物（person2）两骨 IK：手够向画面坐标 ============
   person2 的 root 在脚底 (ax, ay)：baseY = ay − 124·s；肩 = 局部 (7, −137)（前手 armF）/ (−5, −137)（后手 armB）。
   上臂 44 + 前臂 46。返回 [肩角°, 肘弯°] —— 直接喂 idle(…, { armF: handAt(...) })。
   back=true 时按后手肩位算。 */
export function handAt(wx, wy, ax, ay, s = 1.45, dir = 1, back = false) {
  const sx = ax + dir * (back ? -5 : 7) * s;
  const sy = ay - 261 * s;
  const lx = (wx - sx) / (dir * s);
  const ly = (wy - sy) / s;
  const L1 = 44, L2 = 46;
  const d = Math.min(L1 + L2 - 2, Math.max(6, Math.hypot(lx, ly)));
  const al = Math.atan2(lx, ly);
  const be = Math.acos(clamp((L1 * L1 + d * d - L2 * L2) / (2 * L1 * d), -1, 1));
  const ga = Math.acos(clamp((L1 * L1 + L2 * L2 - d * d) / (2 * L1 * L2), -1, 1));
  return [((al - be) * 180) / Math.PI, ((Math.PI - ga) * 180) / Math.PI];
}
/* 手臂姿态插值：垂手 REST=[10,8] → 目标 [肩角, 肘弯] */
export const REST = [10, 8];
export function lerpArm(a, b, w) {
  const k = clamp(w);
  return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k];
}

/* ============ 动效 ============ */
/* 弹出回弹（硬出现，不淡入）：缩放 from→1 带 overshoot + 轻落 */
export function popIn(g, x, y, rot, s, l, t0, o = {}) {
  const { d = 0.36, from = 0.55, drop = 16 } = o;
  if (l < t0) { g.setAttribute('opacity', '0'); setAt(g, x, y - drop, rot, s * from); return 0; }
  const p = clamp((l - t0) / d);
  const e = easeOutBack(p, 1.8);
  g.setAttribute('opacity', '1');
  setAt(g, x, y - (1 - e) * drop, rot, s * (from + (1 - from) * e));
  return p;
}

/* 自上砸落：加速下落 → 落地小弹（比 slam 多一段回弹，落定后不再动） */
export function dropIn(g, x, y, rot, s, l, t0, o = {}) {
  const { h = 130, d = 0.24, bounce = 16 } = o;
  if (l < t0) { g.setAttribute('opacity', '0'); setAt(g, x, y - h, rot, s); return 0; }
  g.setAttribute('opacity', '1');
  const p = clamp((l - t0) / d);
  let dy = 0;
  if (p < 1) dy = -(1 - p * p) * h;
  else {
    const q = clamp((l - t0 - d) / 0.24);
    dy = -bounce * Math.sin(q * Math.PI) * (1 - q);
  }
  setAt(g, x, y + dy, rot, s);
  return p;
}

/* 竖向展开（纸/清单从中间拉开） */
export function unfold(g, x, y, rot, s, l, t0, o = {}) {
  const { d = 0.34 } = o;
  if (l < t0) { g.setAttribute('opacity', '0'); return 0; }
  const p = clamp((l - t0) / d);
  const e = easeOutBack(p, 1.3);
  g.setAttribute('opacity', '1');
  g.setAttribute('transform', `translate(${x} ${y}) rotate(${rot}) scale(${s} ${s * Math.max(0.05, e)})`);
  return p;
}

/* 翻面/翻页：A 绕竖轴翻走 → B 翻进来（同位置） */
export function flipTo(a, b, x, y, rot, s, l, t0, o = {}) {
  const { d = 0.42 } = o;
  const put = (node, k, vis) => {
    node.setAttribute('opacity', vis);
    node.setAttribute('transform', `translate(${x} ${y}) rotate(${rot}) scale(${s * Math.max(0.03, k)} ${s})`);
  };
  if (l < t0) { a.setAttribute('opacity', '1'); b.setAttribute('opacity', '0'); setAt(a, x, y, rot, s); return 0; }
  const p = clamp((l - t0) / d);
  if (p >= 1) { a.setAttribute('opacity', '0'); b.setAttribute('opacity', '1'); setAt(b, x, y, rot, s); return 1; }
  if (p < 0.5) { put(a, Math.cos((p / 0.5) * Math.PI / 2), '1'); b.setAttribute('opacity', '0'); }
  else { a.setAttribute('opacity', '0'); put(b, Math.sin(((p - 0.5) / 0.5) * Math.PI / 2), '1'); }
  return p;
}

/* 抖动（被拒/被撞）：x 方向短促抖 + 轻转 */
export function shakeIt(g, x, y, rot, s, l, t0, o = {}) {
  const { amp = 10, d = 0.42 } = o;
  if (l < t0) return 0;
  const p = clamp((l - t0) / d);
  const k = Math.sin(p * Math.PI * 4.5) * (1 - p) * amp;
  setAt(g, x + k, y, rot + k * 0.35, s);
  return p;
}

/* 被压一下（盖章/砸到时的 squash 回弹） */
export function squash(g, x, y, rot, s, l, t0, o = {}) {
  const { k = 0.06, d = 0.32 } = o;
  if (l < t0) return 0;
  const p = clamp((l - t0) / d);
  const e = Math.sin(p * Math.PI) * (1 - 0.3 * p);
  setAt(g, x, y + e * 9 * s, rot, s * (1 - k * e));
  return p;
}

/* 抛物线飞走 / 被拿走（toss 到目标点，末段淡出） */
export function toss(g, x, y, rot, s, x2, y2, rot2, l, t0, o = {}) {
  const { d = 0.55, arc = 50, hide = true } = o;
  if (l < t0) { g.setAttribute('opacity', '1'); setAt(g, x, y, rot, s); return 0; }
  const p = easeInOutCubic(clamp((l - t0) / d));
  const px = x + (x2 - x) * p, py = y + (y2 - y) * p - Math.sin(p * Math.PI) * arc;
  setAt(g, px, py, rot + (rot2 - rot) * p, s);
  if (hide) g.setAttribute('opacity', String(clamp(1 - Math.max(0, (p - 0.72) / 0.28))));
  return p;
}

/* 数字滚动（帧纯函数版；默认千分位） */
export function tickUp(setter, l, t0, d, v0, v1, fmt = v => Math.round(v).toLocaleString('en-US')) {
  const p = easeOutCubic(clamp((l - t0) / d));
  setter(fmt(v0 + (v1 - v0) * p));
  return p;
}

/* 法槌：抬 24° → 砸过 10° → 回弹归位（d 总长） */
export function gavelHit(g, x, y, rot, s, l, t0, o = {}) {
  const { d = 0.42 } = o;
  const p = clamp((l - t0) / d);
  let a;
  if (p < 0.55) a = rot - 24 + 34 * easeOutCubic(p / 0.55);
  else a = rot + 10 - 10 * ((p - 0.55) / 0.45);
  setAt(g, x, y, a, s);
  return p;
}