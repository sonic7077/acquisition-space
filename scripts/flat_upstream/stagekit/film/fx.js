// film/fx.js — 质感档共用件：渐变 / 光晕 / 带五官的侧面人物 2.1 / 后脑勺 2.0 / 纸纹
import { S, group, clamp, lerp, kf, easeOutCubic, easeOutBack, easeInOutCubic, easeInOutSine, shade, text, roundRect, NS } from '../lib.js';

let _gid = 0;

/** 运行期往 <defs> 里塞一个渐变，返回 url(#id)。只在建景期调用（id 递增，update 里调会破坏纯函数） */
export function grad(stops, o = {}) {
  const defs = document.getElementById('defs');
  const id = 'dg' + (++_gid);
  const el = document.createElementNS(NS, o.radial ? 'radialGradient' : 'linearGradient');
  el.setAttribute('id', id);
  if (o.radial) {
    el.setAttribute('cx', o.cx ?? '0.5'); el.setAttribute('cy', o.cy ?? '0.5'); el.setAttribute('r', o.r ?? '0.5');
    if (o.fx !== undefined) el.setAttribute('fx', o.fx);
    if (o.fy !== undefined) el.setAttribute('fy', o.fy);
  } else {
    el.setAttribute('x1', o.x1 ?? 0); el.setAttribute('y1', o.y1 ?? 0); el.setAttribute('x2', o.x2 ?? 0); el.setAttribute('y2', o.y2 ?? 1);
  }
  if (o.units) el.setAttribute('gradientUnits', o.units);
  for (const [off, col, op] of stops) {
    const st = document.createElementNS(NS, 'stop');
    st.setAttribute('offset', off); st.setAttribute('stop-color', col);
    if (op !== undefined) st.setAttribute('stop-opacity', op);
    el.appendChild(st);
  }
  defs.appendChild(el);
  return `url(#${id})`;
}

/** 光晕（径向渐变椭圆） */
export function glow(cx, cy, rx, ry, color, a = 0.6) {
  return S('ellipse', { cx, cy, rx, ry, fill: grad([[0, color, a], [0.55, color, a * 0.45], [1, color, 0]], { radial: true }) });
}

/** 柔光矩形（竖向线性渐变） */
export function softFill(w, h, top, bot, o = {}) {
  return S('rect', Object.assign({ x: 0, y: 0, width: w, height: h, fill: grad([[0, top], [1, bot]]) }, o));
}

/** 纸纹：往 #defs 塞一个确定性点阵 <pattern>（LCG，无随机），返回 url(#grainP)。整片盖一层 rect 用 */
export function grainPattern() {
  const defs = document.getElementById('defs');
  if (document.getElementById('grainP')) return 'url(#grainP)';
  const p = document.createElementNS(NS, 'pattern');
  p.setAttribute('id', 'grainP'); p.setAttribute('width', '260'); p.setAttribute('height', '260'); p.setAttribute('patternUnits', 'userSpaceOnUse');
  let seed = 20261222;
  const rnd = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; };
  for (let i = 0; i < 240; i++) {
    const x = rnd() * 260, y = rnd() * 260, r = 0.6 + rnd() * 1.3;
    const dark = i % 3 !== 0;
    p.appendChild(S('circle', { cx: x.toFixed(1), cy: y.toFixed(1), r: r.toFixed(2), fill: dark ? '#1c140c' : '#ffffff', opacity: (dark ? 0.055 + rnd() * 0.05 : 0.05 + rnd() * 0.04).toFixed(3) }));
  }
  defs.appendChild(p);
  return 'url(#grainP)';
}

/** 眼皮眨动：给 local 与相位，返回 0..1（1=闭眼）。默认每 3.2s 眨一次，一次 0.15s */
export function blinkAt(local, phase = 0, period = 3.2, dur = 0.15) {
  const x = ((local + phase) % period + period) % period;
  if (x < period - dur) return 0;
  const u = (x - (period - dur)) / dur;
  return clamp(Math.sin(u * Math.PI) * 1.6);
}

/**
 * 侧面人物 2.1：带五官 + 可眨眼 / 说话口型 / 视线 / 整体呼吸
 * 原点在胯部，脚底 y=124（s=1 时身高约 300）。
 * set({ lean, head, armF:[a1,a2], armB:[a1,a2], blink:0..1, mouth:0|1|2, gaze:-1..1, bob:px })
 */
export function person2(o = {}) {
  const {
    x = 0, y = 0, s = 1.5, dir = 1, anchor = 'foot',
    skin = '#f2c69d', skinD = '#d8a37a', hair = '#2a2a33', hairStyle = 'short',
    shirt = '#c9b79b', pants = '#3c4358', shoe = '#2b2f3a',
    lean = 0, headTilt = 0,
    showLegs = true, armF = [10, 8], armB = [10, 8],
    smile = 1, blush = 1, glasses = false, bag = null,
  } = o;

  const root = group({});
  const baseY = anchor === 'foot' ? y - 124 * s : y;
  root.setAttribute('transform', `translate(${x} ${baseY}) scale(${dir * s} ${s})`);
  if (anchor === 'foot') root.appendChild(S('ellipse', { cx: 0, cy: 124, rx: 54, ry: 9, fill: '#000', opacity: 0.14 }));

  // —— 腿 ——
  if (showLegs) {
    const leg = (dx, col) => group({}, [
      S('path', { d: `M${-15 + dx} -4 L${5 + dx} -4 L${3 + dx} 112 L${-13 + dx} 112 Z`, fill: col }),
      S('path', { d: `M${-15 + dx} 106 L${5 + dx} 106 Q${22 + dx} 108 ${26 + dx} 116 Q${28 + dx} 122 ${20 + dx} 122 L${-15 + dx} 122 Z`, fill: shoe }),
    ]);
    root.appendChild(leg(-11, shade(pants, -18)));
    root.appendChild(leg(3, pants));
  }

  const body = group({});
  root.appendChild(body);

  // —— 手臂 ——
  const mkArm = (sx, sy, fillA, handCol) => {
    const a = group({ transform: `translate(${sx} ${sy})` });
    a.appendChild(S('path', { d: 'M-8.5 0 L-8.5 40 Q0 48 8.5 40 L8.5 0 Z', fill: fillA }));
    const fore = group({ transform: 'translate(0 44)' });
    fore.appendChild(S('path', { d: 'M-7.2 0 L-7.2 34 Q0 42 7.2 34 L7.2 0 Z', fill: fillA }));
    fore.appendChild(S('rect', { x: -7.2, y: 36, width: 14.4, height: 7, fill: shade(skin, -2) }));
    fore.appendChild(S('circle', { cx: 0, cy: 46, r: 8.6, fill: handCol }));
    a.appendChild(fore);
    return { a, fore };
  };
  const armBEl = mkArm(-5, -137, grad([[0, shade(shirt, -12)], [1, shade(shirt, -30)]]), shade(skin, -10));
  body.appendChild(armBEl.a);

  // —— 脖子 + 躯干 ——
  body.appendChild(S('rect', { x: -7, y: -162, width: 14, height: 28, rx: 5, fill: shade(skin, -12) }));
  body.appendChild(S('path', {
    d: 'M-19 -145 Q1 -155 22 -144 Q30 -134 27 -104 L19 -8 Q10 4 -4 4 Q-18 3 -26 -10 L-27 -106 Q-25 -138 -19 -145 Z',
    fill: grad([[0, shade(shirt, 26)], [0.5, shirt], [1, shade(shirt, -20)]]),
  }));
  body.appendChild(S('path', { d: 'M-12 -147 Q0 -137 13 -147 L10 -140 Q0 -131 -10 -140 Z', fill: shade(shirt, -26) }));

  // —— 头 ——
  const head = group({ transform: 'translate(0 -150)' });
  head.appendChild(S('ellipse', { cx: 2, cy: -30, rx: 25, ry: 27.5, fill: grad([[0, shade(skin, 12)], [1, skinD]]) }));
  head.appendChild(S('path', { d: 'M24 -33 Q32 -30 31 -23 Q30.5 -19 25 -20 Z', fill: skin }));           // 鼻
  head.appendChild(S('ellipse', { cx: -9, cy: -28, rx: 5.4, ry: 7, fill: shade(skin, -8) }));          // 耳
  head.appendChild(S('path', { d: 'M-10 -31 q3 2 1 6', stroke: shade(skin, -34), 'stroke-width': 1.6, fill: 'none', 'stroke-linecap': 'round' }));

  const H = (d, col = hair) => head.appendChild(S('path', { d, fill: col }));
  if (hairStyle === 'short' || hairStyle === 'elder') {
    H('M-23 -34 Q-25 -62 3 -63 Q28 -63 27 -37 Q19 -49 5 -49 Q-11 -49 -23 -34 Z');
    H('M-23 -36 Q-27 -27 -23 -20 Q-17 -28 -18 -38 Z');
  } else if (hairStyle === 'bun') {
    H('M-22 -36 Q-23 -62 3 -62 Q28 -62 27 -38 Q18 -49 5 -49 Q-10 -49 -22 -36 Z');
    H('M-20 -36 q-11 5 -11 15 q0 10 9 12 q8 -4 9 -14 q0 -8 -2 -13 z');
  } else if (hairStyle === 'pony') {
    H('M-22 -36 Q-23 -62 3 -62 Q28 -62 27 -38 Q18 -49 5 -49 Q-10 -49 -22 -36 Z');
    H('M-22 -32 Q-33 -22 -34 -2 Q-34 6 -29 10 Q-26 2 -23 -10 Q-21 -20 -18 -27 Z');
  } else if (hairStyle === 'cap') {
    H('M-22 -44 Q-20 -66 3 -66 Q26 -66 26 -46 Q12 -54 -6 -52 Q-16 -50 -22 -44 Z', shade(hair, 18));
    H('M-22 -44 Q-2 -50 26 -44 L38 -40 Q28 -33 18 -37 Q2 -42 -22 -38 Z', shade(hair, 18));
  } else if (hairStyle === 'baldSide') {
    H('M-21 -30 Q-24 -56 -2 -56 Q14 -56 18 -46 Q6 -48 -5 -44 Q-14 -40 -17 -28 Z');
  }

  // —— 五官（可眨眼 / 视线 / 口型） ——
  const gazeG = group({});
  const eye = S('circle', { cx: 13, cy: -33, r: 2.8, fill: '#2b2b34' });
  const brow = S('path', { d: 'M7.5 -40 Q12 -43.5 17.5 -41', stroke: '#3a3640', 'stroke-width': 2.2, fill: 'none', 'stroke-linecap': 'round' });
  gazeG.appendChild(eye); gazeG.appendChild(brow);
  head.appendChild(gazeG);
  const lid = S('path', { d: 'M9.5 -33.5 Q13 -31.2 16.8 -33.5', stroke: '#3a3640', 'stroke-width': 2.2, fill: 'none', 'stroke-linecap': 'round', opacity: 0 });
  head.appendChild(lid);

  const mSmile = smile
    ? S('path', { d: 'M13 -15 Q18 -11.5 22.5 -15', stroke: '#7a4a3a', 'stroke-width': 2.2, fill: 'none', 'stroke-linecap': 'round' })
    : S('path', { d: 'M14 -13 L21 -13', stroke: '#7a4a3a', 'stroke-width': 2.2, fill: 'none', 'stroke-linecap': 'round' });
  const mHalf = S('path', { d: 'M14 -16.2 Q21.6 -16.4 21.2 -12.8 Q17.8 -9.8 14.4 -12 Z', fill: '#7a4a3a', opacity: 0 });
  const mOpen = S('ellipse', { cx: 17.2, cy: -13, rx: 3.7, ry: 4.3, fill: '#7a4a3a', opacity: 0 });
  const mTongue = S('ellipse', { cx: 17.3, cy: -11, rx: 2.2, ry: 1.4, fill: '#c9705c', opacity: 0 });
  head.appendChild(mSmile); head.appendChild(mHalf); head.appendChild(mOpen); head.appendChild(mTongue);

  if (blush) head.appendChild(S('ellipse', { cx: 11, cy: -19, rx: 5.5, ry: 3, fill: '#e58c6f', opacity: 0.24 }));
  if (glasses) {
    head.appendChild(S('circle', { cx: 13, cy: -32, r: 8.5, stroke: '#3a3f4d', 'stroke-width': 2.4, fill: 'none', opacity: 0.85 }));
    head.appendChild(S('path', { d: 'M4.5 -32 L-9 -29', stroke: '#3a3f4d', 'stroke-width': 2.2, fill: 'none', 'stroke-linecap': 'round' }));
  }
  body.appendChild(head);

  // —— 前臂 ——
  const armFEl = mkArm(7, -137, grad([[0, shade(shirt, 16)], [1, shade(shirt, -10)]]), skin);
  body.appendChild(armFEl.a);

  // —— 布包（挂后手） ——
  if (bag) {
    const bagEl = group({});
    bagEl.appendChild(S('path', { d: 'M-22 46 Q-22 20 -4 18 Q14 20 14 46 L16 92 Q-4 100 -24 92 Z', fill: bag.col || '#b08d6e' }));
    bagEl.appendChild(S('path', { d: 'M-6 18 Q-4 4 0 2 Q4 4 6 18', stroke: shade(bag.col || '#b08d6e', -18), 'stroke-width': 4, fill: 'none' }));
    armBEl.fore.appendChild(bagEl);
  }

  let lastMouth = 0;
  const api = {
    node: root,
    set(p = {}) {
      if (p.lean !== undefined || p.bob !== undefined) body.setAttribute('transform', `translate(0 ${p.bob || 0}) rotate(${p.lean || 0} 0 0)`);
      if (p.head !== undefined) head.setAttribute('transform', `translate(0 -150) rotate(${p.head})`);
      if (p.armF) {
        armFEl.a.setAttribute('transform', `translate(7 -137) rotate(${-p.armF[0]})`);
        armFEl.fore.setAttribute('transform', `translate(0 44) rotate(${-p.armF[1]})`);
      }
      if (p.armB) {
        armBEl.a.setAttribute('transform', `translate(-5 -137) rotate(${-p.armB[0]})`);
        armBEl.fore.setAttribute('transform', `translate(0 44) rotate(${-p.armB[1]})`);
      }
      if (p.gaze !== undefined) gazeG.setAttribute('transform', `translate(${(p.gaze * 1.4).toFixed(2)} ${(p.gaze * -0.5).toFixed(2)})`);
      if (p.blink !== undefined) {
        const b = p.blink > 0.35 ? 1 : 0;
        eye.setAttribute('opacity', String(1 - b));
        lid.setAttribute('opacity', String(b));
      }
      if (p.mouth !== undefined && p.mouth !== lastMouth) {
        lastMouth = p.mouth;
        const m = p.mouth | 0;
        mSmile.setAttribute('opacity', String(m === 0 ? 1 : 0));
        mHalf.setAttribute('opacity', String(m === 1 ? 1 : 0));
        mOpen.setAttribute('opacity', String(m === 2 ? 1 : 0));
        mTongue.setAttribute('opacity', String(m === 2 ? 1 : 0));
      }
    }
  };
  api.set({ armF, armB, head: headTilt, lean });
  return api;
}

/**
 * 后脑勺 2.0（观众/排队的人）：圆头 + 肩，无五官；原点在头心 (cx, cy)
 * hairStyle: 'round'(默认) | 'bun' 丸子 | 'pony' 马尾 | 'cap' 帽子 | 'scarf' 围巾 | 'bob' 齐肩发
 */
export function backHead(o = {}) {
  const { cx = 0, cy = 0, r = 70, hair = '#2a2a33', coat = '#4f5b74', showNeck = true, hairStyle = 'round', accent = null } = o;
  const g = group({ transform: `translate(${cx} ${cy})` });
  g.appendChild(S('path', { d: `M${-r * 1.9} ${r * 2.0} Q${-r * 1.75} ${r * 0.95} ${-r * 0.55} ${r * 0.72} L${r * 0.55} ${r * 0.72} Q${r * 1.75} ${r * 0.95} ${r * 1.9} ${r * 2.0} Z`, fill: grad([[0, shade(coat, 16)], [1, shade(coat, -18)]]) }));
  if (hairStyle === 'scarf') {
    g.appendChild(roundRect(-r * 0.62, r * 0.66, r * 1.24, r * 0.36, r * 0.16, accent || '#c8563f'));
    g.appendChild(roundRect(-r * 0.62, r * 0.66, r * 1.24, r * 0.12, r * 0.06, shade(accent || '#c8563f', 22)));
  }
  if (showNeck && hairStyle !== 'scarf') g.appendChild(S('rect', { x: -r * 0.26, y: r * 0.4, width: r * 0.52, height: r * 0.45, fill: '#d9a67c' }));

  if (hairStyle === 'bob') {
    g.appendChild(S('ellipse', { cx: 0, cy: r * 0.12, rx: r * 1.14, ry: r * 1.12, fill: hair }));
    g.appendChild(roundRect(-r * 1.12, -r * 0.05, r * 0.36, r * 0.85, r * 0.16, shade(hair, -8)));
    g.appendChild(roundRect(r * 0.76, -r * 0.05, r * 0.36, r * 0.85, r * 0.16, shade(hair, -8)));
  } else {
    g.appendChild(S('ellipse', { cx: 0, cy: 0, rx: r, ry: r * 1.06, fill: hair }));
    g.appendChild(S('path', { d: `M${-r * 0.94} ${r * 0.3} Q0 ${r * 1.28} ${r * 0.94} ${r * 0.3} Q0 ${r * 0.92} ${-r * 0.94} ${r * 0.3} Z`, fill: shade(hair, -18), opacity: 0.9 }));
  }
  if (hairStyle === 'bun') {
    g.appendChild(S('circle', { cx: 0, cy: -r * 1.08, r: r * 0.42, fill: shade(hair, 12) }));
    g.appendChild(S('path', { d: `M${-r * 0.34} ${-r * 0.98} Q0 ${-r * 1.62} ${r * 0.34} ${-r * 0.98}`, stroke: shade(hair, -22), 'stroke-width': r * 0.09, fill: 'none' }));
  } else if (hairStyle === 'pony') {
    g.appendChild(S('path', { d: `M${r * 0.62} ${-r * 0.15} Q${r * 1.62} ${r * 0.25} ${r * 1.28} ${r * 1.32} Q${r * 1.02} ${r * 0.8} ${r * 0.82} ${r * 0.3} Z`, fill: shade(hair, -6) }));
    g.appendChild(S('circle', { cx: r * 0.7, cy: -r * 0.12, r: r * 0.16, fill: accent || '#e6c15a' }));
  } else if (hairStyle === 'cap') {
    const cc = accent || '#3f5d8c';
    g.appendChild(S('path', { d: `M${-r * 1.04} ${-r * 0.05} Q${-r * 1.0} ${-r * 1.3} 0 ${-r * 1.32} Q${r * 1.0} ${-r * 1.3} ${r * 1.04} ${-r * 0.05} Z`, fill: cc }));
    g.appendChild(roundRect(-r * 1.16, -r * 0.12, r * 2.32, r * 0.3, r * 0.15, shade(cc, -22)));
    g.appendChild(S('circle', { cx: 0, cy: -r * 1.3, r: r * 0.1, fill: shade(cc, 26) }));
  }
  return g;
}