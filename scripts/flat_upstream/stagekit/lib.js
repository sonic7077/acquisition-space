// lib.js — 基础 SVG 绘制 / 缓动 / 角色装配
export const NS = 'http://www.w3.org/2000/svg';

export function S(tag, attrs = {}, kids = []) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null) continue;
    el.setAttribute(k, v);
  }
  for (const c of [].concat(kids)) {
    if (c == null) continue;
    el.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  }
  return el;
}

export const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
export const lerp = (a, b, t) => a + (b - a) * t;
export const prog = (t, from, to) => clamp((t - from) / (to - from));
export const easeOutCubic = t => 1 - Math.pow(1 - t, 3);
export const easeInOutCubic = t => (t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
export const easeOutBack = (t, s = 1.7) => 1 + (s + 1) * Math.pow(t - 1, 3) + s * Math.pow(t - 1, 2);
export const easeOutQuint = t => 1 - Math.pow(1 - t, 5);

// 角色配色（取自原片取样）
export const C = {
  skin: '#e9b58d', skinShade: '#d79c74', hair: '#2b2b34',
  yellow: '#f0c25c', yellowDark: '#d9a63f',
  blue: '#5b7fc4', blueDark: '#3f5f9e',
  steel: '#5a76a8', steelLight: '#7d94bd',
  wood: '#7c5a42', woodLight: '#9a7355', woodDark: '#5d4130',
  cream: '#ded5c2', creamLight: '#ebe3d2', sage: '#9cb2a1',
  ink: '#20263a', night: '#242b42', nightDeep: '#1a2035',
  warm: '#ffd9a0', lamp: '#ffe8b8',
  red: '#e2603f', green: '#6f9a72', purple: '#7b6a9e'
};

/**
 * 双段肢体（带圆头），角度以“向下”为 0，顺时针为正
 */
export function limbPath(x, y, a1, l1, a2, l2) {
  const r = d => (d * Math.PI) / 180;
  const x1 = x + Math.sin(r(a1)) * l1;
  const y1 = y + Math.cos(r(a1)) * l1;
  const x2 = x1 + Math.sin(r(a1 + a2)) * l2;
  const y2 = y1 + Math.cos(r(a1 + a2)) * l2;
  return { d: `M${x} ${y} L${x1} ${y1} L${x2} ${y2}`, end: [x2, y2], mid: [x1, y1] };
}

export function limb(x, y, a1, l1, a2, l2, w, color) {
  return S('path', {
    d: limbPath(x, y, a1, l1, a2, l2).d,
    stroke: color, 'stroke-width': w, 'stroke-linecap': 'round',
    'stroke-linejoin': 'round', fill: 'none'
  });
}

/**
 * 角色：原点在胯部。总高约 300（s=1）
 * pose = { head, lean, armL:[a1,a2], armR:[a1,a2], legL:[a1,a2], legR:[a1,a2] }
 */
export function person(o = {}) {
  const {
    x = 0, y = 0, s = 1, flip = false,
    shirt = C.yellow, pants = '#3d4a66', skin = C.skin, hair = C.hair,
    pose = {}, hood = true, hairStyle = 'short', legsHidden = false, shoes = true,
    shoulder = 0, wristL, wristR
  } = o;
  const p = Object.assign({
    head: 0, lean: 0,
    armL: [22, 4], armR: [-22, 4],
    legL: [5, 0], legR: [-5, 0]
  }, pose);

  const g = S('g', { transform: `translate(${x} ${y}) scale(${flip ? -s : s} ${s})` });
  const hip = 0;

  // 腿
  if (!legsHidden) {
    const leg = (hx, ang, col) => {
      const path = limbPath(hx, hip, ang[0], 62, ang[1], 58);
      const el = S('g', {});
      el.appendChild(S('path', { d: path.d, stroke: col, 'stroke-width': 25, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', fill: 'none' }));
      if (shoes) el.appendChild(S('ellipse', { cx: path.end[0] + 6, cy: path.end[1] + 4, rx: 17, ry: 9, fill: '#2c3345' }));
      return el;
    };
    g.appendChild(leg(-18, p.legR, shade(pants, -14)));
    g.appendChild(leg(18, p.legL, pants));
  }

  const body = S('g', { transform: `rotate(${p.lean} 0 ${hip})` });
  // 肩线：-1 塌下去（沮丧/疲惫）、0 常态、+1 耸起（紧张/发力）
  const shoulderY = -146 - shoulder * 5;   // 抬升上限 5px：再高手臂就从躯干里长出来了
  // 塌肩时整个人往下沉（头跟着落 6px），耸肩时只抬肩、头不动 → 脖子被吃掉
  const headDrop = Math.max(0, -shoulder) * 6;
  // 后臂
  body.appendChild(limb(-36, shoulderY, p.armL[0] + 10, 44, p.armL[1], 40, 21, shade(shirt, -16)));
  // 躯干
  body.appendChild(S('path', {
    d: `M-36 -152 q36 -12 72 0 l7 158 q-40 14 -86 0 z`,
    fill: shirt
  }));
  if (hood) {
    body.appendChild(S('path', {
      d: `M-30 ${shoulderY} q30 22 60 0 q10 12 2 24 q-32 16 -64 0 z`,
      fill: shade(shirt, -12)
    }));
  }
  body.appendChild(S('rect', { x: -10, y: -176, width: 20, height: 180 + shoulderY + headDrop, fill: skin }));
  const head = S('g', { transform: `translate(0 ${-196 + headDrop}) rotate(${p.head})` });
  head.appendChild(S('ellipse', { cx: 0, cy: 0, rx: 26, ry: 29, fill: skin }));
  if (hairStyle === 'short') {
    head.appendChild(S('path', { d: 'M-27 -4 q-2 -30 27 -30 q29 0 27 30 q-8 -15 -27 -15 q-19 0 -27 15 z', fill: hair }));
    head.appendChild(S('path', { d: 'M-27 -4 q-4 9 -2 15 q7 -8 6 -15 z', fill: hair }));
  } else if (hairStyle === 'bun') {
    head.appendChild(S('path', { d: 'M-27 -2 q-2 -32 27 -32 q29 0 27 32 q-10 -16 -27 -16 q-17 0 -27 16 z', fill: hair }));
    head.appendChild(S('circle', { cx: 0, cy: -36, r: 11, fill: hair }));
  } else if (hairStyle === 'long') {
    head.appendChild(S('path', { d: 'M-27 0 q-3 -34 27 -34 q30 0 27 34 l5 62 q-9 6 -15 0 l-2 -56 q-11 -12 -28 -12 q-17 0 -28 12 l-2 56 q-6 6 -15 0 z', fill: hair }));
  }
  body.appendChild(head);
  // 前臂
  body.appendChild(limb(36, shoulderY, p.armR[0], 44, p.armR[1], 40, 21, shade(shirt, 6)));
  const a = limbPath(36, shoulderY, p.armR[0], 44, p.armR[1], 40).end;
  body.appendChild(hand(a[0], a[1], wristR, skin));
  const b = limbPath(-36, shoulderY, p.armL[0] + 10, 44, p.armL[1], 40).end;
  body.appendChild(hand(b[0], b[1], wristL, shade(skin, -10)));

  g.appendChild(body);
  return g;
}

/**
 * 关键帧链：keys = [[t, v], ...]，段内用 ease 插值。
 * 用来把"一个动作"拆成若干姿态，姿态之间不留静止帧。
 */
export function kf(t, keys, ease = easeInOutSine) {
  if (t <= keys[0][0]) return keys[0][1];
  for (let i = 1; i < keys.length; i++) {
    if (t <= keys[i][0]) {
      const [t0, v0] = keys[i - 1], [t1, v1] = keys[i];
      return lerp(v0, v1, ease((t - t0) / (t1 - t0)));
    }
  }
  return keys[keys.length - 1][1];
}

const D2R = Math.PI / 180;

/** 手：w 给了就画成有朝向的短棒（w 单位度，0=向下），没给就还是圆点（向后兼容） */
export function hand(cx, cy, w, fill, len = 13, w0 = 7) {
  if (w === undefined || w === null) return S('circle', { cx, cy, r: w0 + 3, fill });
  const tx = cx + Math.sin(w * D2R) * len, ty = cy + Math.cos(w * D2R) * len;
  return S('path', {
    d: `M${cx.toFixed(1)} ${cy.toFixed(1)} L${tx.toFixed(1)} ${ty.toFixed(1)}`,
    stroke: fill, 'stroke-width': (w0 * 2 + 3).toFixed(1),
    'stroke-linecap': 'round', fill: 'none'
  });
}

// ---- 背影造型（全片共用：personBack 与 buildActor(back) 必须是同一个人） ----
export const HAIR_BACK = 'M-27 5 q-3 -34 27 -34 q30 0 27 34 q-5 15 -27 15 q-22 0 -27 -15 z';
export const HAIR_SIDE = 'M-22 -2 q-1 -29 22 -29 q23 0 22 29 q-8 -15 -22 -14 q-14 1 -22 14 z';
// 侧后 3/4：后脑占三分之二，露出右前方一小块脸和一只耳朵
export const HAIR_QUARTER = 'M-27 6 q-4 -36 27 -36 q22 0 26 21 q-7 -7 -18 -7 q-15 0 -22 11 q-5 8 -4 18 q-9 0 -9 -7 z';
export const HOOD_BACK = 'M-29 -150 q29 -9 58 0 q9 26 -5 40 q-24 10 -48 0 q-14 -14 -5 -40 z';

/**
 * 背影角色：原点在胯部，造型与 person() 同款（同一套躯干/头/四肢尺寸），
 * 区别只有三处——后脑勺全是头发、帽子挂在背上、两臂都画在躯干外侧。
 * 极简画风画不了五官，所以演动作的镜头一律用背影。
 */
export function personBack(o = {}) {
  const {
    x = 0, y = 0, s = 1, flip = false,
    shirt = C.yellow, pants = '#3d4a66', skin = C.skin, hair = C.hair,
    pose = {}, hood = true, legsHidden = false, shoulder = 0, wristL, wristR
  } = o;
  const p = Object.assign({
    head: 0, lean: 0,
    armL: [22, 4], armR: [-22, 4],
    legL: [5, 0], legR: [-5, 0]
  }, pose);

  const g = S('g', { transform: `translate(${x} ${y}) scale(${flip ? -s : s} ${s})` });
  if (!legsHidden) {
    const leg = (hx, ang, col) => {
      const path = limbPath(hx, 0, ang[0], 62, ang[1], 58);
      const el = S('g', {});
      el.appendChild(S('path', { d: path.d, stroke: col, 'stroke-width': 25, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', fill: 'none' }));
      el.appendChild(S('ellipse', { cx: path.end[0] + 6, cy: path.end[1] + 4, rx: 17, ry: 9, fill: '#2c3345' }));
      return el;
    };
    g.appendChild(leg(-18, p.legR, shade(pants, -14)));
    g.appendChild(leg(18, p.legL, pants));
  }

  const body = S('g', { transform: `rotate(${p.lean} 0 0)` });
  const shoulderY = -146 - shoulder * 5;   // 抬升上限 5px：再高手臂就从躯干里长出来了
  // 塌肩时整个人往下沉（头跟着落 6px），耸肩时只抬肩、头不动 → 脖子被吃掉
  const headDrop = Math.max(0, -shoulder) * 6;
  body.appendChild(S('path', { d: 'M-36 -152 q36 -12 72 0 l7 158 q-40 14 -86 0 z', fill: shirt }));
  if (hood) body.appendChild(S('path', { d: HOOD_BACK, fill: shade(shirt, -12), transform: `translate(0 ${-shoulder * 5})` }));
  body.appendChild(S('rect', { x: -10, y: -176, width: 20, height: 180 + shoulderY + headDrop, fill: shade(skin, -8) }));
  const head = S('g', { transform: `translate(0 ${-196 + headDrop}) rotate(${p.head})` });
  head.appendChild(S('ellipse', { cx: 0, cy: 0, rx: 26, ry: 29, fill: skin }));
  head.appendChild(S('circle', { cx: -25, cy: 4, r: 5, fill: shade(skin, -6) }));
  head.appendChild(S('circle', { cx: 25, cy: 4, r: 5, fill: shade(skin, -6) }));
  head.appendChild(S('path', { d: HAIR_BACK, fill: hair }));
  body.appendChild(head);
  // 背面视角：两臂都在身体外侧，画在躯干之上
  body.appendChild(limb(-36, shoulderY, p.armL[0], 44, p.armL[1], 40, 21, shade(shirt, -10)));
  body.appendChild(limb(36, shoulderY, p.armR[0], 44, p.armR[1], 40, 21, shade(shirt, 6)));
  const a = limbPath(36, shoulderY, p.armR[0], 44, p.armR[1], 40).end;
  body.appendChild(hand(a[0], a[1], wristR, skin));
  const b = limbPath(-36, shoulderY, p.armL[0], 44, p.armL[1], 40).end;
  body.appendChild(hand(b[0], b[1], wristL, shade(skin, -8)));
  g.appendChild(body);
  return g;
}

export function shade(hex, amt) {
  const n = parseInt(hex.slice(1), 16);
  const r = clamp(((n >> 16) & 255) + amt, 0, 255);
  const g = clamp(((n >> 8) & 255) + amt, 0, 255);
  const b = clamp((n & 255) + amt, 0, 255);
  return '#' + ((r << 16) | (g << 8) | b).toString(16).padStart(6, '0');
}

export function text(str, o = {}) {
  const {
    x = 0, y = 0, size = 48, fill = '#fff', weight = 700, anchor = 'middle',
    stroke = null, sw = 0, family = '"PingFang SC","Hiragino Sans GB","Noto Sans SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif',
    letter = 0, opacity = 1, cls = ''
  } = o;
  return S('text', {
    x, y, 'font-size': size, fill, 'font-weight': weight, 'text-anchor': anchor,
    'font-family': family, 'letter-spacing': letter,
    stroke: stroke || 'none', 'stroke-width': sw,
    'paint-order': 'stroke', 'stroke-linejoin': 'round', opacity, class: cls
  }, str);
}

export function roundRect(x, y, w, h, r, fill, extra = {}) {
  return S('rect', Object.assign({ x, y, width: w, height: h, rx: r, fill }, extra));
}

export function group(attrs = {}, kids = []) { return S('g', attrs, kids); }

/**
 * 四拍·预备：在 t0 前 dur 秒给一个反向小摆（返回值 ≤ 0），到 t0 回 0。
 * 用法：const reach = clamp(kf(local, [[1.55, 0], [2.1, 1]]) + windup(local, 1.55, 0.12, 0.24), 0, 1);
 */
export function windup(t, t0, amp = 0.1, dur = 0.22) {
  const p = (t - (t0 - dur)) / dur;
  return p > 0 && p < 1 ? -amp * Math.sin(Math.PI * p) : 0;
}

export const easeInOutSine = t => -(Math.cos(Math.PI * t) - 1) / 2;

/**
 * 粒子群（完全确定性，无随机）：尘埃 / 光点 / 尘土 / 蒸汽
 * spec 每项：{x,y,r,fill,dx,dy,life,phase,alpha,curve}
 */
export function motes(spec = []) {
  const g = S('g', {});
  const items = spec.map((m, i) => {
    const el = S('circle', { cx: m.x || 0, cy: m.y || 0, r: m.r || 3, fill: m.fill || '#fff', opacity: 0 });
    g.appendChild(el);
    return { el, m, i };
  });
  return {
    node: g,
    update(t, on = 1) {
      for (const { el, m, i } of items) {
        const life = m.life || 1.8;
        const ph = (((t + (m.phase !== undefined ? m.phase : i * 0.37)) / life) % 1 + 1) % 1;
        const curve = m.curve || 0;
        const x = (m.x || 0) + (m.dx || 0) * ph + Math.sin(ph * Math.PI * 2 + i) * (m.sway || 0);
        const y = (m.y || 0) + (m.dy || -40) * ph + curve * ph * ph;
        el.setAttribute('cx', x.toFixed(1));
        el.setAttribute('cy', y.toFixed(1));
        el.setAttribute('opacity', (on * Math.sin(Math.PI * ph) * (m.alpha === undefined ? 0.7 : m.alpha)).toFixed(3));
      }
    }
  };
}
