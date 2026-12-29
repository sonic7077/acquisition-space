// kit.js — 场景模板 + 道具库
//
// 模板：stageShell() 给每个场景同一套外壳 —— 墙 → 背景层(back) → 地 → 踢脚线 → 中景层(mid) → 前景层(front)。
//       外面只往 back / mid / front 里塞东西，图层前后关系由模板保证，不再每场手摆顺序。
// 道具：windowBox / plant / hangerRow+hanger / steamStack / teaTray / noodleBowl+noodleStrands / moneyBundle。
//       道具全部是「局部坐标 + 调 translate 定位」，拿走/挂手都是同一个节点。
import { S, C, text, roundRect, group, shade, clamp, lerp } from './lib.js';

export const W = 1920, H = 1080;
export const GROUND = 920;   // 人物脚底统一地面线

/* ================= 场景外壳模板 ================= */
/**
 * stageShell({ wall, floor, floorY, wallH, skirting })
 *   wall      墙面底色（到 floorY 为止）
 *   floor     地面底色（floorY 以下）
 *   skirting  踢脚线：可直接给颜色（floorY-20 起 22 高），或 [y, h, fill] 精确定位
 * 返回 { node, back, mid, front, floorY }
 */
export function stageShell({ wall = null, floor = null, floorY = GROUND, wallH = null, skirting = null } = {}) {
  const node = group({});
  const back = group({});
  const mid = group({});
  const front = group({});
  if (wall) node.appendChild(S('rect', { x: 0, y: 0, width: W, height: wallH ?? floorY, fill: wall }));
  node.appendChild(back);
  if (floor) node.appendChild(S('rect', { x: 0, y: floorY, width: W, height: H - floorY, fill: floor }));
  if (skirting) {
    if (Array.isArray(skirting)) node.appendChild(S('rect', { x: 0, y: skirting[0], width: W, height: skirting[1], fill: skirting[2] }));
    else node.appendChild(S('rect', { x: 0, y: floorY - 20, width: W, height: 22, fill: skirting }));
  }
  node.appendChild(mid);
  node.appendChild(front);
  return { node, back, mid, front, floorY };
}

/* ================= 道具库 ================= */

/**
 * 窗模板：外框 + 玻璃 + 顶部天光带 + 竖棂/横棂（位置都给相对窗框的坐标）。
 */
export function windowBox(x, y, w, h, o = {}) {
  const {
    frame = '#b6b09e', glass = '#dfe3d6', sky = null, skyH = 0,
    bar = frame, barW = 12, split = null, transom = null, rx = 6, inset = 22
  } = o;
  const g = group({ transform: `translate(${x} ${y})` });
  g.appendChild(roundRect(0, 0, w, h, rx, frame));
  g.appendChild(S('rect', { x: inset, y: inset, width: w - inset * 2, height: h - inset * 2, fill: glass }));
  if (sky) g.appendChild(S('rect', { x: inset, y: inset, width: w - inset * 2, height: skyH, fill: sky }));
  if (split !== null) g.appendChild(S('rect', { x: split, y: inset, width: barW, height: h - inset * 2, fill: bar }));
  if (transom !== null) g.appendChild(S('rect', { x: inset, y: transom, width: w - inset * 2, height: 14, fill: bar }));
  return g;
}

/** 盆栽：pot 底部中心 (x, y)，叶子按 [dx, dy, rot] 列表生长 */
export function plant(x, y, o = {}) {
  const {
    potW = 100, potH = 210, pot = '#7c5a42', leaf = '#6f9a72',
    leaves = [[-34, -130, -28], [34, -154, 24], [0, -190, 0], [-18, -232, -12]]
  } = o;
  const g = group({});
  g.appendChild(S('rect', { x: x - potW / 2, y: y - potH, width: potW, height: potH, fill: pot }));
  leaves.forEach(([dx, dy, rot]) => g.appendChild(S('path', {
    d: 'M0 0 q-40 -54 0 -112 q40 58 0 112 z', fill: leaf,
    transform: `translate(${x + dx} ${y - potH + dy}) rotate(${rot}) scale(${rot ? 0.8 : 1})`
  })));
  return g;
}

/** 单件挂衣（挂在杆上，原点在挂钩顶端） */
export function hanger(color) {
  const g = group({});
  g.appendChild(S('path', { d: 'M0 0 l0 20', stroke: '#8a8fa2', 'stroke-width': 5, fill: 'none' }));
  g.appendChild(S('path', { d: 'M0 22 L-66 34 L-54 60 L-44 52 L-52 130 Q0 144 52 130 L44 52 L54 60 L66 34 Z', fill: color }));
  g.appendChild(S('path', { d: 'M-20 23 q20 16 40 0 q-20 6 -40 0 z', fill: shade(color, -18) }));
  return g;
}

/**
 * 一排挂衣：给杆的 y、起点与间距、颜色表。
 * 返回 { node, hangers: [{ node, x }] }，hangers[i].node 可直接拿去做「取下」动画。
 */
export function hangerRow({ y, xs, colors, scale = 1 }) {
  const node = group({});
  const hangers = [];
  colors.forEach((col, i) => {
    const h = hanger(col);
    const x = xs[i];
    h.setAttribute('transform', `translate(${x} ${y})${scale !== 1 ? ` scale(${scale})` : ''}`);
    node.appendChild(h);
    hangers.push({ node: h, x });
  });
  return { node, hangers };
}

/** 蒸笼摞（带 3 层蒸汽）：返回 { node, puffs, set(local) } */
export function steamStack({ x, y, w = 300, tiers = 3, step = 88, h = 84, lid = true } = {}) {
  const g = group({});
  const puffs = [];
  for (let i = 0; i < tiers; i++) {
    const yy = y - i * step;
    g.appendChild(roundRect(x, yy, w, h, 10, i % 2 ? '#9a7355' : '#a67c5b'));
    g.appendChild(S('rect', { x, y: yy + h - 14, width: w, height: 14, fill: '#7c5a42' }));
    const s = S('ellipse', { cx: x + w / 2, cy: yy - 14, rx: w * 0.36, ry: 30, fill: '#e5ded3', opacity: 0 });
    g.appendChild(s);
    puffs.push({ node: s, y: yy });
  }
  if (lid) g.appendChild(S('ellipse', { cx: x + w / 2, cy: y - tiers * step + 16, rx: w * 0.507, ry: 38, fill: '#b98d6a' }));
  return {
    node: g, puffs,
    set(local) {
      puffs.forEach(({ node, y: yy }, i) => {
        const p = (local * 0.5 + i * 0.3) % 1;
        node.setAttribute('cy', String(yy - 20 - p * 130));
        node.setAttribute('opacity', String(Math.sin(Math.PI * p) * 0.45));
        node.setAttribute('rx', String(100 + p * 70));
        node.setAttribute('ry', String(26 + p * 18));
      });
    }
  };
}

/** 茶盘 + 茶杯（道具是主：手 IK 够它） */
export function teaTray() {
  const g = group({});
  g.appendChild(S('ellipse', { cx: 0, cy: 0, rx: 46, ry: 12, fill: '#ded5c2' }));
  g.appendChild(roundRect(-16, -30, 32, 30, 5, '#e5ded3'));
  g.appendChild(S('ellipse', { cx: 0, cy: -30, rx: 16, ry: 5, fill: '#a67c5b' }));
  return g;
}

/** 一捆钞票：票面 + 两道叠层线 + 中间捆钞带（原点在底边中点，方便从地面往上涨） */
export function moneyBundle(o = {}) {
  const { w = 172, h = 56, col = '#f0c25c', band = '#8c6f5c' } = o;
  const g = group({});
  g.appendChild(roundRect(-w / 2, -h, w, h, 7, col));
  g.appendChild(S('rect', { x: -w / 2, y: -h * 0.72, width: w, height: 3, fill: shade(col, -22), opacity: 0.55 }));
  g.appendChild(S('rect', { x: -w / 2, y: -h * 0.36, width: w, height: 3, fill: shade(col, -22), opacity: 0.55 }));
  g.appendChild(roundRect(-15, -h - 2, 30, h + 4, 3, band));
  g.appendChild(text('¥', { x: 0, y: -h * 0.5 + 7, size: 20, fill: '#e5ded3', weight: 800, anchor: 'middle' }));
  return g;
}

/** 面碗（侧角俯视）。面条不在碗里画，由 noodleStrands() 挂在筷尖上。 */
export function noodleBowl(x, y, k = 1) {
  const g = group({ transform: `translate(${x} ${y}) scale(${k})` });
  g.appendChild(S('ellipse', { cx: 0, cy: 46, rx: 168, ry: 34, fill: '#00000022' }));
  g.appendChild(S('path', { d: 'M-156 0 q156 110 312 0 q0 34 -156 34 z', fill: '#ded5c2' }));
  g.appendChild(S('ellipse', { cx: 0, cy: 0, rx: 156, ry: 46, fill: '#ebe3d2' }));
  g.appendChild(S('ellipse', { cx: 0, cy: 10, rx: 134, ry: 36, fill: '#d9a63f' }));
  for (let i = 0; i < 6; i++) g.appendChild(S('circle', { cx: -84 + i * 34, cy: -6 + (i % 2) * 16, r: 6, fill: '#6f9a72' }));
  return { node: g };
}

/**
 * 一撮面（3 根），上端钉在筷尖 (x, y)，下端垂进汤里。
 * eat 0..1：被挑起的高度（挑得越高，垂下来的面越长）；t：摆动相位。
 */
export function noodleStrands() {
  const g = group({});
  const mk = (w, col) => S('path', { d: '', stroke: col, 'stroke-width': w, fill: 'none', 'stroke-linecap': 'round' });
  const a = mk(8.5, '#f2d59b'), b = mk(8.5, '#f2d59b'), c = mk(8, '#e8c98a'), d = mk(7.5, '#efd091');
  [d, a, c, b].forEach(p => g.appendChild(p));
  return {
    node: g,
    set(x, y, eat = 0, t = 0) {
      const len = 40 + eat * 26;                        // 挑起来时面被拉长
      const sw = Math.sin(t * 3.1) * 2.5 * eat;         // 悬空时的轻摆
      const X = x.toFixed(1), Y = y.toFixed(1);
      a.setAttribute('d', `M${X} ${Y} C ${x - 7} ${y + len * 0.35} ${x - 11 + sw} ${y + len * 0.72} ${x - 7 + sw} ${y + len}`);
      b.setAttribute('d', `M${X} ${Y} C ${x + 2} ${y + len * 0.38} ${x - 1 + sw} ${y + len * 0.74} ${x + 2 + sw} ${y + len * 1.02}`);
      c.setAttribute('d', `M${X} ${Y} C ${x + 6} ${y + len * 0.34} ${x + 8 + sw} ${y + len * 0.7} ${x + 8 + sw} ${y + len * 0.95}`);
      d.setAttribute('d', `M${X} ${Y} C ${x + 10} ${y + len * 0.36} ${x + 12 + sw} ${y + len * 0.68} ${x + 13 + sw} ${y + len * 0.9}`);
    }
  };
}