// rig2.js — 带 IK / 手锚点 / 姿态库 / 关节限位 的角色骨架
//
// 约定（全工程统一，改动前先看这里）：
//   · 角度单位是度，0 = 垂直向下，正 = 朝 +x（顺时针）。
//   · L / R 指「画面左 / 画面右」：L 在 -x，R 在 +x。不是人物解剖左右。
//   · armL / armR 第一个数：正 = 向外；第二个数：肘弯，正 = 往身前/居中折（两边同号，不镜像）。
//   · 原点在胯部中点，y 向下为正。s=1 时身高约 320。
//
// 绘制层级（后 → 前）：腿 → 左臂 → 躯干 → 头 → 右臂。
// 左臂在身后、右臂在身前，是平涂正面角色最稳的排法，也省掉半个遮挡问题。
import { S, shade, clamp, C, HAIR_BACK, HOOD_BACK, roundRect } from './lib.js';

// 人体比例（s=1 时身高 ≈ 330，约 5.6 个头）：腿占 45%，肩到胯 31%，手臂下垂到胯
// 侧面（side）用单独一套更顺的骨架：腿 60.6+55.6（踝 y≈116，鞋底正好落 local 126）、臂 46+40
export const SK = {
  thigh: 68, shin: 58,
  sthigh: 60.6, sshin: 55.6,
  upper: 48, fore: 42,
  supper: 34, sfore: 30,
  shW: 23, shY: -110,
  waist: -18, chestTop: -108, neckTop: -132,
  headR: 26.5, headY: -146, sheadY: -85.8, hipX: 16
};

// 关节限位：越界会被夹住并记一次违规，preflight 读这个计数
export const LIMIT = {
  shoulder: [-108, 108],
  elbow: [-6, 150],
  hip: [-48, 112],
  knee: [-145, 4],
  wrist: [-55, 75],
  neck: [-38, 38],
  lean: [-14, 22]
};

const R = Math.PI / 180;

// 变宽肢体（平涂实心块）：沿骨段 p0→p1 的梯形 + 关节圆的 d 拼成一条 path（同色叠合无缝）
const f1 = n => n.toFixed(1);
const quadD = (p0, r0, p1, r1) => {
  const dx = p1[0] - p0[0], dy = p1[1] - p0[1], L = Math.hypot(dx, dy) || 1;
  const nx = -dy / L, ny = dx / L;
  return `M${f1(p0[0] + nx * r0)} ${f1(p0[1] + ny * r0)} L${f1(p1[0] + nx * r1)} ${f1(p1[1] + ny * r1)} L${f1(p1[0] - nx * r1)} ${f1(p1[1] - ny * r1)} L${f1(p0[0] - nx * r0)} ${f1(p0[1] - ny * r0)} Z`;
};
const circleD = (c, r) => `M${f1(c[0] - r)} ${f1(c[1])} A${r} ${r} 0 1 0 ${f1(c[0] + r)} ${f1(c[1])} A${r} ${r} 0 1 0 ${f1(c[0] - r)} ${f1(c[1])} Z`;

/** 极坐标推进：从 (x,y) 沿角度 a 走 l */
export const polar = (x, y, a, l) => [x + Math.sin(a * R) * l, y + Math.cos(a * R) * l];

/**
 * 两骨 IK：已知根点与末端目标，解出 a1（骨段一绝对角）与 a2（骨段二相对角）。
 * bend = +1 关节朝 +x 鼓，-1 朝 -x 鼓。目标超出可达范围拉回边界并 ok=false。
 */
export function ik2(sx, sy, tx, ty, l1, l2, bend = 1) {
  const dx = tx - sx, dy = ty - sy;
  const d = Math.hypot(dx, dy) || 1e-6;
  const dmin = Math.abs(l1 - l2) + 0.8, dmax = l1 + l2 - 0.8;
  const want = clamp(d, dmin, dmax);
  const ex = sx + (dx / d) * want, ey = sy + (dy / d) * want;
  const base = Math.atan2(ex - sx, ey - sy) / R;
  const cosA = clamp((l1 * l1 + want * want - l2 * l2) / (2 * l1 * want), -1, 1);
  const a1 = base + bend * (Math.acos(cosA) / R);
  const kx = sx + Math.sin(a1 * R) * l1, ky = sy + Math.cos(a1 * R) * l1;
  const a2 = Math.atan2(ex - kx, ey - ky) / R - a1;
  return { a1, a2, joint: [kx, ky], end: [ex, ey], ok: d <= dmax + 0.001 && d >= dmin - 0.001 };
}

/**
 * 姿态库：一组命名关节角。场景只写「从 stand 转到 reachOut，1.2 秒」。
 * 键名与 set() 参数一致，可以只写关心的几个。
 */
export const POSE = {
  stand: { armL: [9, 5], armR: [9, 5], wristL: 0, wristR: 0, legL: [3, 0], legR: [-3, 0], head: 0, lean: 0, shoulder: 0 },
  relax: { armL: [18, 26], armR: [18, 26], legL: [5, -3], legR: [-5, -3], head: 1, shoulder: -0.1 },
  lookUp: { armL: [9, 5], armR: [9, 5], head: -12, shoulder: 0.15, lean: -1 },
  reachOut: { armR: [82, 4], armL: [9, 5], wristR: 8, head: -3, lean: 2 },
  holdBoth: { armL: [36, 113], armR: [36, 113], wristL: 6, wristR: 6, lean: 1, head: 2 },
  offerCard: { armR: [70, 12], armL: [9, 5], wristR: 12, head: -2, lean: 3 },
  waveNo: { armL: [52, 130], armR: [9, 5], wristL: 10, head: -5, shoulder: 0.3 },
  bow: { lean: 9, head: 14, shoulder: -0.15, armL: [7, 4], armR: [7, 4], legL: [2, 0], legR: [-2, 0] },
  sit: { legL: [24, -14], legR: [-21, 11], armL: [14, 20], armR: [14, 20], lean: 3, head: 1 },
  leanIn: { lean: 5, head: 3, shoulder: -0.1 }
};

const NUM = ['shoulder', 'head', 'lean', 'hipTilt', 'wristL', 'wristR', 'squash'];
const PAIR = ['armL', 'armR', 'legL', 'legR'];

/** 姿态混合：mix = [['stand', .4], ['reachOut', .6]] */
export function blendPose(mix) {
  const out = {};
  if (!mix || !mix.length) return out;
  const total = mix.reduce((a, [, w]) => a + w, 0) || 1;
  for (const [name, w] of mix) {
    const p = POSE[name];
    if (!p) continue;
    const k = w / total;
    for (const key of NUM) if (p[key] !== undefined) out[key] = (out[key] || 0) + p[key] * k;
    for (const key of PAIR) {
      if (p[key] === undefined) continue;
      const cur = out[key] || [0, 0];
      out[key] = [cur[0] + p[key][0] * k, cur[1] + p[key][1] * k];
    }
  }
  return out;
}

// 供 preflight 读取的注册表
export const ACTORS = [];

/**
 * 角色。返回 { node, set(), anchor(side), attach(), reach(), probe() }
 * anchor('R') → { x, y, a } 画面坐标 + 角度，道具直接挂这里。
 */
export function Actor(o = {}) {
  const {
    shirt = C.yellow, pants = '#3d4a66', skin = C.skin, hair = C.hair,
    s = 1, back = false, hood = true, shoes = true, name = '',
    style = 'short',      // 发型：short 短发 | swept 背头 | cap 布帽
    glasses = false, mustache = false, tie = null, apron = null,
    bulk = 0,             // 体型：0 = 标准，正数 = 加宽（微胖）
    capCol = '#e5ded3',
    side = false,         // 正侧面剪影 3.1（生图复刻试验）：极简侧脸（小鼻梁+小下巴，无眼无嘴）+ 整块头发 + 长袖 + 水滴手 + 细直腿 + 小扁鞋
    sleeves = 'long',     // 侧面 3.1：long 同色长袖到腕（默认）| short 短袖露前臂
    shoeCol = '#2a2f3d',  // 侧面 3.1：小扁鞋颜色
    backpack = null,      // 侧面 3.1：双肩包（true = 深藏青，或直接传色值）
    hold = null,          // 侧面 3.1：前手拿的道具（'folder' 文件夹）
    holdCol = '#fbf4ef',  // 侧面 3.1：手持道具颜色
    headScale = null      // 侧面 3.1：头放大系数（默认 side 1.06；小孩可传 1.15）
  } = o;

  const _id = name || ('actor' + ACTORS.length);
  const g = S('g', {});
  // 落影：脚下一块椭圆影子（局部脚底 y≈126），垫在最底层；3.0 细长身形收小收淡
  g.appendChild(S('ellipse', { cx: 0, cy: 126, rx: side ? 19 : 44, ry: side ? 4.2 : 9.5, fill: '#000000', opacity: side ? 0.12 : 0.15 }));
  const body = S('g', {});
  const armBack = S('g', {});
  const armFront = S('g', {});

  // ---------- 腿 ----------
  // 大腿粗、小腿细，两段叠出锥形，比一根等宽粗线像腿
  const mkLeg = (col, dark) => {
    const wrap = S('g', {});
    const th = S('path', { stroke: col, 'stroke-width': 25, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', fill: 'none' });
    const sh = S('path', { stroke: col, 'stroke-width': 19, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', fill: 'none' });
    const ft = S('path', { fill: '#2c3345', opacity: shoes ? 1 : 0 });
    wrap.appendChild(th); wrap.appendChild(sh); wrap.appendChild(ft);
    return { wrap, th, sh, ft };
  };
  // 侧面腿 3.0（永恒世界风）：细长直筒裤 + 贴地小扁鞋，不再有浅色鞋底条
  const mkLegSide = (col) => {
    const wrap = S('g', {});
    const th = S('path', { fill: col });
    const sh = S('path', { fill: col });
    const ft = S('path', { fill: shoeCol, opacity: shoes ? 1 : 0 });
    const sole = S('rect', { fill: '#d9d2c2', rx: 2, ry: 2, opacity: 0 });   // 3.0 不用鞋底条，保留节点防止旧代码引用
    wrap.appendChild(th); wrap.appendChild(sh); wrap.appendChild(sole); wrap.appendChild(ft);
    return { wrap, th, sh, ft, sole };
  };
  const legL = side ? mkLegSide(shade(pants, 5)) : mkLeg(shade(pants, 2), shade(pants, -10));
  const legR = side ? mkLegSide(shade(pants, -15)) : mkLeg(shade(pants, -12), shade(pants, -20));
  g.appendChild(legR.wrap); g.appendChild(legL.wrap);

  // ---------- 侧面 3.1 配件组 ----------
  const bagCol = backpack === true ? '#1a3343' : (backpack || '#1a3343');
  const bagG = S('g', {});
  if (side && backpack) {
    bagG.appendChild(S('path', { d: 'M-20 -44.5 C-18 -52.5 -9.5 -52.5 -7.5 -44.5', stroke: shade(bagCol, -14), 'stroke-width': 3.4, fill: 'none', 'stroke-linecap': 'round' }));
    bagG.appendChild(roundRect(-31, -46, 21, 58, 8, bagCol));
    bagG.appendChild(S('path', { d: 'M-29.5 -36.5 C-24 -40 -17 -40 -12 -36.2 L-12 -31.4 C-17.6 -34.6 -23.6 -34.6 -29.5 -31.4 Z', fill: shade(bagCol, 10) }));
    bagG.appendChild(roundRect(-30, -20, 11, 26, 5, shade(bagCol, -9)));
    bagG.appendChild(S('path', { d: 'M-27.6 -15.5 C-26.4 -7 -25.8 -1 -24.6 4.2', stroke: shade(bagCol, 18), 'stroke-width': 1.6, fill: 'none', 'stroke-linecap': 'round' }));
  }
  const strapG = S('g', {});
  if (side && backpack) {
    strapG.appendChild(S('path', { d: 'M-13.5 -43.5 C-12.5 -50.5 -5.5 -52.5 1.2 -50.5 C6.6 -48.8 9.8 -43.6 10.6 -36.8 C11.0 -32.0 10.4 -27.2 9.6 -22.2', stroke: shade(bagCol, 4), 'stroke-width': 5.0, fill: 'none', 'stroke-linecap': 'round' }));
  }
  const apronG = S('g', {});
  if (side && apron) {
    apronG.appendChild(S('path', { d: 'M-7.2 2.4 L15.0 2.4 L17.6 95 Q6 99.5 -7.4 95 Z', fill: apron }));
    apronG.appendChild(S('path', { d: 'M-7.2 2.4 L15.0 2.4 L15.1 6.0 L-7.0 6.0 Z', fill: shade(apron, -7) }));
    apronG.appendChild(roundRect(-12.6, -1.4, 27.8, 4.6, 2, shade(apron, 7)));
    apronG.appendChild(S('path', { d: 'M-12.4 -0.4 C-17.6 -3.2 -19.6 0.2 -18.4 3.2 C-17.4 5.8 -14.0 4.8 -12.4 2.8 Z', fill: shade(apron, -3) }));
    apronG.appendChild(S('path', { d: 'M-12.8 1.4 L-15.8 20.2 L-11.6 20.6 L-10.6 3.0 Z', fill: shade(apron, -9) }));
  }

  // ---------- 躯干 ----------
  if (side && backpack) body.appendChild(bagG);
  body.appendChild(armBack);
  // 骨盆 / 裤腰（侧面收窄，贴合侧身躯干）
  body.appendChild(S('path', { d: side ? 'M-10 -8 L9.6 -8 L10.2 3 Q10.4 10 6 13.5 Q0 16 -4 13.4 Q-10.4 10.5 -11.2 2.5 Q-11.8 -2 -10 -8 Z' : `M-26 ${SK.waist} Q0 ${SK.waist + 8} 26 ${SK.waist} L25 6 Q0 14 -25 6 Z`, fill: side ? shade(pants, 5) : shade(pants, 4) }));
  // T 恤：肩线略拱、腰收。d 每帧按 turn 重算 —— 肩线横移 = 躯干扭转
  // bulk：躯干加宽（微胖体型）；肩点也跟着外移一点
  const bw = bulk;
  const shW = SK.shW + bw * 0.55;
  const torsoPath = ts =>
    `M${-33 - bw + ts} ${SK.shY - 2} Q${ts} ${SK.chestTop - 8} ${33 + bw + ts} ${SK.shY - 2} L${25 + bw * 0.7} ${SK.waist + 6} Q0 ${SK.waist + 16} ${-25 - bw * 0.7} ${SK.waist + 6} Z`;
  // 侧面躯干 3.0（永恒世界风）：约 6.9 头身的细长直筒，肩窄胸薄腰收，衣摆微盖胯（朝 +x）
  const torsoPathSide = () => {
    const b = bw * 0.5, f = bw * 0.5;
    return `M-4.4 -60.5 C-9.4 -59.9 ${-13.8 - b} -56.4 ${-14.4 - b} -50.2 C-15.0 -40.5 ${-13.2 - b} -30 ${-12.2 - b} -18.5 C-11.6 -9.5 ${-11.8 - b} -0.6 ${-13.0 - b} 8.2 C-13.4 11.2 ${-12.2 - b} 13.4 ${-8.0 - b} 14.2 Q2 16.4 ${12.2 + f} 13.6 C13.9 7 ${14.4 + f} -3 ${14.1 + f} -14.5 C13.8 -26.5 ${13.2 + f} -38.5 ${12.8 + f} -47.2 C12.4 -54.4 10.4 -58.4 5.6 -60.0 Q0 -61.6 -4.4 -60.5 Z`;
  };
  const torso = S('path', { d: side ? torsoPathSide() : torsoPath(0), fill: shirt, 'data-part': 'torso' });
  body.appendChild(torso);
  if (side && backpack) body.appendChild(strapG);
  if (side && apron) body.appendChild(apronG);
  // 领口（跟着肩线一起移）
  const collar = S('g', {});
  collar.appendChild(S('path', {
    d: side ? `M-5.6 -59.8 Q0 -54.8 6.2 -59.8 L5.6 -56.8 Q0 -52.4 -5.0 -56.8 Z`
            : back ? `M-12 ${SK.shY - 4} Q0 ${SK.shY + 6} 12 ${SK.shY - 4} Q0 ${SK.shY - 1} -12 ${SK.shY - 4} Z`
            : `M-11 ${SK.shY - 3} Q0 ${SK.shY + 12} 11 ${SK.shY - 3} Q0 ${SK.shY + 2} -11 ${SK.shY - 3} Z`,
    fill: shade(shirt, -18)
  }));
  if (tie && !side) {
    // 西装三件套：白衬衫 V 领 + 两片驳领 + 领带（都挂在 collar 组里，跟着 turn 一起横移）
    collar.appendChild(S('path', { d: `M-11 ${SK.shY + 2} L0 ${SK.shY + 36} L11 ${SK.shY + 2} Z`, fill: '#f2ede1' }));
    collar.appendChild(S('path', { d: `M-12 ${SK.shY - 1} L-28 ${SK.shY + 3} L-8 ${SK.shY + 46} Z`, fill: shade(shirt, -18) }));
    collar.appendChild(S('path', { d: `M12 ${SK.shY - 1} L28 ${SK.shY + 3} L8 ${SK.shY + 46} Z`, fill: shade(shirt, 12) }));
    collar.appendChild(S('path', { d: `M-4.5 ${SK.shY + 28} L4.5 ${SK.shY + 28} L6.5 ${SK.shY + 36} L2.5 ${SK.shY + 82} L0 ${SK.shY + 88} L-2.5 ${SK.shY + 82} L-6.5 ${SK.shY + 36} Z`, fill: tie }));
  }
  if (apron && !side) {
    // 围裙：胸前围片 + 两条挂脖带 + 口袋
    collar.appendChild(S('path', { d: `M-20 ${SK.shY + 36} L20 ${SK.shY + 36} L24 ${SK.waist + 12} Q0 ${SK.waist + 22} -24 ${SK.waist + 12} Z`, fill: apron }));
    collar.appendChild(S('path', { d: `M-16 ${SK.shY + 38} L-11 ${SK.shY + 2}`, stroke: apron, 'stroke-width': 7, fill: 'none' }));
    collar.appendChild(S('path', { d: `M16 ${SK.shY + 38} L11 ${SK.shY + 2}`, stroke: apron, 'stroke-width': 7, fill: 'none' }));
    collar.appendChild(roundRect(-13, SK.shY + 62, 26, 22, 5, shade(apron, -14)));
  }
  if (!side) body.appendChild(collar);
  const hoodP = S('path', {
    d: side ? `M-15 ${SK.shY - 2} q-15 5 -13 27 q11 -3 17 -13 z`
            : back ? `M-30 ${SK.shY - 6} q30 7 60 0 l-5 15 q-25 9 -50 0 z`
            : `M-25 ${SK.shY - 5} q25 16 50 0 q8 9 2 18 q-27 11 -54 0 z`,
    fill: shade(shirt, -10), opacity: (hood && !side) ? 1 : 0
  });
  body.appendChild(hoodP);
  // 脖子
  const neck = S('rect', { x: -9, y: SK.neckTop, width: 18, height: 30, fill: shade(skin, back ? -8 : 0) });
  body.appendChild(neck);
  if (side) body.appendChild(collar);

  // ---------- 头 ----------
  const head = S('g', {});
  const face = S('g', {});   // 五官单独一组：turn 时整体横移，做出转头的错位感
  if (!side) head.appendChild(S('ellipse', { cx: 0, cy: 0, rx: SK.headR, ry: SK.headR + 2.5, fill: skin }));
  if (side) {
    // 正侧面 3.1（照生图复刻）：极简侧脸——额→小鼻梁→小下巴，不画眼睛和嘴，靠发型和耳朵认人
    head.appendChild(S('path', {
      d: 'M-1.2 -17.4 C3.4 -17.5 8.4 -15.4 10.8 -11.4 C12.0 -9.3 12.9 -6.6 13.1 -4.2 C13.2 -3.0 13.2 -2.0 14.2 -0.9 C15.2 0.2 15.3 1.4 14.0 2.0 C13.5 2.2 13.0 2.3 12.7 2.5 C12.9 3.2 13.5 3.7 13.3 4.5 C13.2 5.0 12.8 5.2 12.9 5.9 C13.1 7.2 12.8 8.4 11.8 9.4 C11.0 10.2 10.6 11.6 9.4 12.8 C8.0 14.2 5.4 15.3 2.6 15.5 C0.6 15.6 -1.8 15.3 -4.2 14.6 C-8.4 13.3 -11.6 10.5 -13.2 6.4 C-14.5 3.0 -14.7 -1.4 -13.8 -5.8 C-12.7 -11.2 -9.0 -15.5 -4.6 -16.9 C-3.4 -17.3 -2.2 -17.4 -1.2 -17.4 Z',
      fill: skin
    }));
    let showEar = false;
    if (style === 'quiff') {
      // 青年翘发（主角）：额前大波浪上翘 + 后脑小尖
      head.appendChild(S('path', { d: 'M-15.8 -7.6 L-19.6 -12.6 L-17.2 -5.2 Z', fill: hair }));
      head.appendChild(S('path', { d: 'M10.6 -6.6 C12.8 -8.6 14.6 -10.8 15.4 -13.2 C16.0 -14.6 16.2 -15.8 16.6 -17.4 C17.0 -19.0 17.4 -20.4 16.6 -21.6 C15.6 -20.2 14.4 -19.2 13.0 -18.8 C10.4 -21.8 5.6 -22.8 0.8 -22.0 C-5.8 -21.0 -11.8 -17.2 -14.8 -11.6 C-16.8 -7.8 -17.2 -2.8 -16.2 1.8 C-15.4 5.4 -13.8 8.6 -11.8 10.4 C-12.0 7.0 -11.2 3.6 -9.6 0.8 C-8.2 -1.8 -6.4 -4.0 -4.6 -5.4 C-1.6 -7.6 4.0 -7.8 7.6 -7.0 C8.8 -6.8 9.8 -6.7 10.6 -6.6 Z', fill: hair }));
      showEar = true;
    } else if (style === 'sweptBack' || style === 'swept') {
      // 中年背头上梳（圆润飞机头；swept 为 3.0 旧名兼容别名）
      head.appendChild(S('path', { d: 'M11.6 -5.6 C13.4 -7.6 14.2 -10.2 13.6 -12.8 C12.6 -16.6 8.4 -19.6 2.6 -19.8 C-4.2 -19.9 -10.6 -16.8 -13.6 -11.4 C-15.2 -8.4 -15.6 -3.8 -15.0 0.4 C-14.4 4.0 -13.2 6.6 -11.8 8.2 C-11.8 5.0 -10.8 1.6 -8.8 -1.2 C-6.6 -4.2 -3.4 -6.4 0.6 -7.2 C4.6 -8.0 8.6 -7.4 11.6 -5.6 Z', fill: hair }));
      showEar = true;
    } else if (style === 'pony') {
      // 低马尾：发帽 + 后颈垂下的水滴马尾
      head.appendChild(S('path', { d: 'M-14.2 0.8 C-17.8 2.2 -20.4 6.2 -21.6 11.8 C-22.6 16.4 -22.6 20.8 -21.4 24.2 C-20.4 26.4 -18.4 27.0 -16.6 25.6 C-15.0 23.8 -14.0 20.2 -13.0 15.8 C-12.4 12.0 -11.4 8.4 -10.2 5.8 C-12.0 4.6 -13.4 3.0 -14.2 0.8 Z', fill: hair }));
      head.appendChild(S('path', { d: 'M11.6 -5.8 C13.4 -8.4 13.2 -12.0 11.0 -15.0 C7.4 -18.8 0.8 -19.4 -4.6 -17.8 C-10.6 -16.0 -15.3 -11.2 -17.0 -4.6 C-17.9 -0.8 -17.6 3.6 -16.2 7.4 C-15.0 5.4 -13.6 3.0 -11.4 0.6 C-8.2 -3.2 -3.2 -5.8 1.8 -7.0 C5.4 -7.8 9.4 -7.8 11.6 -5.8 Z', fill: hair }));
    } else if (style === 'bun') {
      // 低丸子头：后脑偏上圆髻 + 发帽
      head.appendChild(S('circle', { cx: -14.0, cy: -9.4, r: 7.4, fill: hair }));
      head.appendChild(S('path', { d: 'M11.6 -5.8 C13.4 -8.4 13.2 -12.0 11.0 -15.0 C7.4 -18.8 0.8 -19.4 -4.6 -17.8 C-10.6 -16.0 -15.3 -11.2 -17.0 -4.6 C-17.9 -0.8 -17.6 3.6 -16.2 7.4 C-15.0 5.4 -13.6 3.0 -11.4 0.6 C-8.2 -3.2 -3.2 -5.8 1.8 -7.0 C5.4 -7.8 9.4 -7.8 11.6 -5.8 Z', fill: hair }));
      showEar = true;
    } else if (style === 'elderShort') {
      // 老年短发：灰发贴头、额前略退
      head.appendChild(S('path', { d: 'M10.6 -7.4 C12.6 -9.4 12.6 -12.2 10.6 -14.8 C7.6 -18.2 1.6 -18.8 -4.0 -17.2 C-9.6 -15.6 -13.8 -11.6 -15.3 -6.2 C-16.2 -2.6 -16.0 1.4 -14.8 4.8 C-13.6 3.0 -12.4 0.8 -10.4 -1.6 C-7.8 -4.6 -3.2 -6.6 1.4 -7.4 C4.6 -8.0 8.2 -8.2 10.6 -7.4 Z', fill: hair }));
      showEar = true;
    } else if (style === 'elderBun') {
      // 老年低髻：灰发 + 后颈低髻
      head.appendChild(S('circle', { cx: -15.4, cy: 3.6, r: 6.4, fill: hair }));
      head.appendChild(S('path', { d: 'M11.4 -6.0 C13.2 -8.6 12.9 -12.2 10.6 -15.0 C7.0 -18.6 0.6 -19.2 -4.8 -17.6 C-10.6 -15.8 -15.0 -11.2 -16.6 -4.8 C-17.4 -1.2 -17.2 2.6 -16.2 5.8 C-14.6 4.0 -13.0 1.6 -10.8 -0.6 C-7.8 -4.0 -3.0 -6.4 1.6 -7.4 C5.2 -8.2 9.2 -8.0 11.4 -6.0 Z', fill: hair }));
    } else if (style === 'bob') {
      // 波波头：后脑圆弧垂到下颌
      head.appendChild(S('path', { d: 'M12.4 -5.6 C13.6 -8.8 13 -12.3 10.6 -14.9 C7.2 -18.3 0.8 -18.9 -4.6 -17.4 C-11.5 -15.4 -17.2 -9.6 -18.7 -1.7 C-19.8 4.1 -19.6 9.3 -18.4 13.2 C-17.6 15.3 -15.8 16.4 -13.5 15.6 C-12.8 12.1 -11.4 7.9 -8.9 4.2 C-5.8 -0.3 -0.8 -2.9 3.8 -4.4 C7 -5.5 10.1 -6 12.4 -5.6 Z', fill: hair }));
    } else if (style === 'cap') {
      // 布帽（3.0 保留分支）：帽顶 + 帽檐 + 帽箍
      head.appendChild(S('path', { d: 'M-15.1 -2.4 C-16 -13.2 -7.7 -19 0.8 -19 C9.2 -19 15.4 -13.2 14.6 -4 C7.7 -7.7 -1.5 -8 -8.5 -4.9 C-11.6 -3.5 -13.7 -2.8 -15.1 -2.4 Z', fill: capCol }));
      head.appendChild(S('path', { d: 'M12.2 -5.6 C17.4 -6.4 22.4 -3.8 23.4 0.2 C19.1 -1.3 15.1 -1.6 11.1 -1.3 Z', fill: shade(capCol, -16) }));
      head.appendChild(S('path', { d: 'M-14.9 -3.3 C-7.7 -7.3 2.3 -8.4 11.3 -5.6 L10.8 -2.4 C2 -5.2 -6 -4.3 -14.4 -0.6 Z', fill: shade(capCol, -16) }));
    } else {
      // 学生短发 / 默认：整块发盖到后脑，额前碎刘海
      head.appendChild(S('path', { d: 'M12.6 -6.2 C13.4 -9.2 12.6 -12.4 10.2 -15.4 C6.6 -19.4 0.2 -20.4 -5.4 -18.8 C-11.6 -16.8 -16.2 -12.0 -17.8 -5.6 C-18.8 -1.4 -18.4 3.0 -16.8 6.8 C-15.2 5.0 -13.8 2.8 -11.6 0.4 C-8.6 -3.0 -3.8 -5.6 1.0 -6.8 C4.8 -7.8 9.8 -7.8 12.6 -6.2 Z', fill: hair }));
    }
    if (showEar) {
      head.appendChild(S('ellipse', { cx: -4.3, cy: -1.2, rx: 2.9, ry: 4.9, fill: skin }));
      head.appendChild(S('path', { d: 'M-5.2 -3.0 C-3.9 -3.5 -3.3 -1.7 -3.8 0.3 C-4.1 1.7 -5.0 2.3 -5.7 1.7', stroke: shade(skin, -13), 'stroke-width': 1.0, fill: 'none', 'stroke-linecap': 'round' }));
    }
  } else if (back) {
    head.appendChild(S('circle', { cx: -25, cy: 2, r: 5, fill: shade(skin, -6) }));
    head.appendChild(S('circle', { cx: 25, cy: 2, r: 5, fill: shade(skin, -6) }));
    head.appendChild(S('path', { d: HAIR_BACK, fill: hair }));
  } else {
    face.appendChild(S('circle', { cx: -8.5, cy: -2, r: 3.1, fill: '#33281f' }));
    face.appendChild(S('circle', { cx: 8.5, cy: -2, r: 3.1, fill: '#33281f' }));
    face.appendChild(S('path', { d: 'M0 2 l0 6.5', stroke: shade(skin, -20), 'stroke-width': 2.4, fill: 'none' }));
    face.appendChild(S('path', { d: 'M-5.5 13 q5.5 4.5 11 0', stroke: '#8a5f4f', 'stroke-width': 2.4, 'stroke-linecap': 'round', fill: 'none' }));
    if (glasses) {
      face.appendChild(S('circle', { cx: -8.5, cy: -2, r: 7.4, fill: 'none', stroke: '#33281f', 'stroke-width': 2.2 }));
      face.appendChild(S('circle', { cx: 8.5, cy: -2, r: 7.4, fill: 'none', stroke: '#33281f', 'stroke-width': 2.2 }));
      face.appendChild(S('path', { d: 'M-1.3 -2 L1.3 -2 M-15.8 -2.5 L-24 -3.5 M15.8 -2.5 L24 -3.5', stroke: '#33281f', 'stroke-width': 2.2, fill: 'none' }));
    }
    if (mustache) {
      face.appendChild(S('path', { d: 'M-9 11.5 q4.5 -5 9 -2.2 q4.5 -2.8 9 2.2 q-4.5 2.2 -9 0.6 q-4.5 1.6 -9 -0.6 z', fill: '#33281f' }));
    }
    head.appendChild(face);
    if (style === 'swept') {
      // 背头：顶部头发更高，一道分缝（行长）
      head.appendChild(S('path', { d: 'M-25 3 q-3 -32 25 -32 q28 0 25 32 q-7 -18 -24 -17 q-18 1 -26 17 z', fill: hair }));
      head.appendChild(S('path', { d: 'M-13 -25 q11 -6 24 -3', stroke: shade(hair, -22), 'stroke-width': 2.4, fill: 'none', 'stroke-linecap': 'round' }));
    } else if (style === 'cap') {
      // 布帽：帽顶 + 帽箍（包子铺老板）
      head.appendChild(S('path', { d: 'M-28 -4 q-1 -29 28 -29 q29 0 28 29 q-28 -10 -56 0 z', fill: capCol }));
      head.appendChild(S('path', { d: 'M-28 -5 q28 -10 56 0 l0 7 q-28 -9 -56 0 z', fill: shade(capCol, -16) }));
    } else {
      head.appendChild(S('path', { d: 'M-24 -3 q-2 -27 24 -27 q26 0 24 27 q-7 -17 -24 -17 q-17 0 -24 17 z', fill: hair }));
    }
  }
  body.appendChild(head);
  body.appendChild(armFront);
  g.appendChild(body);

  // ---------- 手臂 ----------
  // 整条手臂一条折线（肩 → 肘 → 腕）：stroke-linejoin round 让肘弯是一条顺滑的弧，
  // 不再用「两段管 + 肘关节球」，肘怎么弯都不会鼓包/错位。
  const mkArm = (shirtCol, skinCol) => {
    const arm = S('path', { stroke: skinCol, 'stroke-width': 15, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', fill: 'none' });
    // 袖管用平口（butt），袖口是一条直线；肩头那块由 cap 圆补上（收小一档，别鼓成泡泡袖）
    const sleeve = S('path', { stroke: shirtCol, 'stroke-width': 20, 'stroke-linecap': 'butt', fill: 'none' });
    const cap = S('circle', { r: 10, fill: shirtCol });
    const hand = S('g', {});
    hand.appendChild(S('ellipse', { cx: 0, cy: 2, rx: 8, ry: 10.2, fill: skinCol }));
    hand.appendChild(S('ellipse', { cx: 6.6, cy: -2, rx: 3.4, ry: 5.6, fill: shade(skinCol, -8) }));
    return { arm, sleeve, cap, hand };
  };
  // 侧面手臂 3.1：长袖和衣身同色盖到腕，手放大 1.15，可选手持文件夹（hold:'folder'）
  const mkArmSide = (shirtCol, skinCol) => {
    const skin = S('path', { fill: skinCol });
    const sleeve = S('path', { fill: shirtCol });
    const hand = S('g', {});
    if (hold === 'folder') {
      const fg = S('g', {});
      fg.appendChild(roundRect(-13.0, -12.5, 25.5, 36.5, 2.6, shade(holdCol, -20)));
      fg.appendChild(roundRect(-11.6, -11.2, 22.4, 34.0, 2.2, holdCol));
      fg.appendChild(roundRect(-8.6, -7.6, 10.5, 22.0, 1.6, shade(holdCol, -6)));
      hand.appendChild(fg);
    }
    const hi = S('g', { transform: 'scale(1.2)' });
    hi.appendChild(S('path', { d: 'M0 -5.2 C2.7 -5.2 4.6 -3.5 4.9 -1.1 C5.2 1.7 4.6 4.3 2.7 5.6 C0.9 6.6 -1.4 6.2 -2.8 4.4 C-4.1 2.7 -4.4 0 -3.5 -2.4 C-2.7 -4.3 -1.4 -5.2 0 -5.2 Z', fill: skinCol }));
    hi.appendChild(S('ellipse', { cx: 3.3, cy: 0.4, rx: 2.0, ry: 3.3, fill: shade(skinCol, -9), transform: 'rotate(-22 3.3 0.4)' }));
    hand.appendChild(hi);
    return { skin, sleeve, hand };
  };
  const armL = side ? mkArmSide(shade(shirt, -12), shade(skin, -8)) : mkArm(shade(shirt, -10), shade(skin, -6));
  const armR = side ? mkArmSide(shirt, skin) : mkArm(shade(shirt, 6), skin);
  if (side) {
    [armL.skin, armL.sleeve, armL.hand].forEach(n => armBack.appendChild(n));
    [armR.skin, armR.sleeve, armR.hand].forEach(n => armFront.appendChild(n));
  } else {
    const seq = a => [a.arm, a.sleeve, a.cap, a.hand];
    seq(armL).forEach(n => armBack.appendChild(n));
    seq(armR).forEach(n => armFront.appendChild(n));
  }

  // ---------- 状态 ----------
  const anchor = { L: { x: 0, y: 0, a: 0 }, R: { x: 0, y: 0, a: 0 } };
  const violations = { shoulder: 0, elbow: 0, hip: 0, knee: 0, wrist: 0, neck: 0, lean: 0, reach: 0 };
  const contacts = [];
  const joints = {};

  // ---------- 次级运动（欠阻尼弹簧）----------
  // set() 收到 t（场景内秒）时启用：头、手、手臂比目标晚 2–4 帧到位，到位带一点回弹。
  // 弹簧只平滑「追目标」的过程；违规计数记的是场景给的目标角，不会被弹簧放大。
  const spr = {};
  const SPRING = {
    head: [2.3, 0.60], lean: [4.2, 0.78], shoulder: [3.2, 0.70], turn: [3.8, 0.78],
    armL0: [4.8, 0.72], armL1: [4.8, 0.72], armR0: [4.8, 0.72], armR1: [4.8, 0.72],
    handL: [3.0, 0.64], handR: [3.0, 0.64]
  };
  let lastT = null;
  function springStep(key, target, dt) {
    const [f, z] = SPRING[key];
    const w = 2 * Math.PI * f, n = Math.max(1, Math.ceil(dt / 0.008)), h = dt / n;
    const st = spr[key];
    for (let i = 0; i < n; i++) {
      const a = (target - st.v) * w * w - st.vel * 2 * z * w;
      st.vel += a * h; st.v += st.vel * h;
    }
    return st.v;
  }

  const lim = (v, [a, b], key) => {
    if (v < a || v > b) violations[key]++;
    return clamp(v, a, b);
  };

  function placeLeg(seg, hx, hip, knee, sideFoot) {
    const [kx, ky] = polar(hx, 0, hip, SK.thigh);
    const [ax, ay] = polar(kx, ky, hip + knee, SK.shin);
    seg.th.setAttribute('d', `M${hx} 0 L${kx.toFixed(1)} ${ky.toFixed(1)}`);
    seg.sh.setAttribute('d', `M${kx.toFixed(1)} ${ky.toFixed(1)} L${ax.toFixed(1)} ${ay.toFixed(1)}`);
    // 鞋：正面（圆头居中）/ 侧面（鞋尖朝 +x、脚后跟收在后面），跟着小腿末端
    const X = ax.toFixed(1), Y = (ay + 4).toFixed(1);
    if (sideFoot) {
      seg.ft.setAttribute('d', `M${(ax - 13).toFixed(1)} ${(ay - 4).toFixed(1)} L${(ax + 12).toFixed(1)} ${(ay - 4).toFixed(1)} Q${(ax + 26).toFixed(1)} ${(ay - 3).toFixed(1)} ${(ax + 27).toFixed(1)} ${(ay + 5).toFixed(1)} Q${(ax + 27).toFixed(1)} ${(ay + 11).toFixed(1)} ${(ax + 17).toFixed(1)} ${(ay + 11).toFixed(1)} L${(ax - 8).toFixed(1)} ${(ay + 11).toFixed(1)} Q${(ax - 14).toFixed(1)} ${(ay + 11).toFixed(1)} ${(ax - 14).toFixed(1)} ${(ay + 4).toFixed(1)} Z`);
    } else {
      seg.ft.setAttribute('d', `M${X} ${ay - 4} q-17 1 -18 9 q-1 7 7 7 l22 0 q8 0 8 -8 q0 -8 -19 -8 z`);
    }
    return { knee: [kx, ky], ankle: [ax, ay], foot: [ax, ay + 6] };
  }

  function armPts(sx, a1, a2) {
    const [ex, ey] = polar(sx, SK.shY, a1, SK.upper);
    const [wx, wy] = polar(ex, ey, a1 + a2, SK.fore);
    return { ex, ey, wx, wy, ca: a1 + a2 };
  }

  // 侧面腿 3.1：细长直筒裤（大腿 7.8→膝 6.2→小腿肚 6.4→踝 5.0），鞋底落在 local ≈126
  function placeLegSide(seg, hx, hip, knee) {
    const [kx, ky] = polar(hx, 0, hip, SK.sthigh);
    const [ax, ay] = polar(kx, ky, hip + knee, SK.sshin);
    seg.th.setAttribute('d', quadD([hx, 0], 8.4, [kx, ky], 6.6) + circleD([kx, ky], 6.6));
    const [bx, by] = polar(kx, ky, hip + knee, SK.sshin * 0.32);
    seg.sh.setAttribute('d',
      quadD([kx, ky], 6.6, [bx, by], 6.8) + circleD([bx, by], 6.8) +
      quadD([bx, by], 6.8, [ax, ay], 5.4) + circleD([ax, ay], 5.4));
    // 侧面小扁鞋：脚跟收后、鞋尖朝 +x，纯色贴地（底落 ay+9.8 ≈ 126）
    seg.ft.setAttribute('d',
      `M${f1(ax - 7.4)} ${f1(ay + 1.2)} L${f1(ax - 7.6)} ${f1(ay + 8.8)} Q${f1(ax - 7.6)} ${f1(ay + 9.8)} ${f1(ax - 6.4)} ${f1(ay + 9.8)} ` +
      `L${f1(ax + 6.8)} ${f1(ay + 9.8)} Q${f1(ax + 12.8)} ${f1(ay + 9.8)} ${f1(ax + 13.2)} ${f1(ay + 5.4)} ` +
      `Q${f1(ax + 13.4)} ${f1(ay + 2.2)} ${f1(ax + 9.6)} ${f1(ay + 0.7)} Q${f1(ax + 5.2)} ${f1(ay - 0.8)} ${f1(ax + 0.4)} ${f1(ay - 1.0)} ` +
      `Q${f1(ax - 4.8)} ${f1(ay - 1.0)} ${f1(ax - 7.4)} ${f1(ay + 1.2)} Z`);
    return { knee: [kx, ky], ankle: [ax, ay], foot: [ax, ay + 6] };
  }

  // 侧面手臂 3.0：长袖同色到前臂 84%（余下露腕 + 水滴手）；sleeves:'short' 时回到短袖露臂
  function drawArmSide(seg, sx, shY, a1, a2, handAbs) {
    const [ex, ey] = polar(sx, shY, a1, SK.supper);
    const [wx, wy] = polar(ex, ey, a1 + a2, SK.sfore);
    if (sleeves === 'short') {
      seg.skin.setAttribute('d',
        quadD([sx, shY], 4.5, [ex, ey], 3.8) + circleD([ex, ey], 3.8) +
        quadD([ex, ey], 3.8, [wx, wy], 3.1) + circleD([wx, wy], 3.1));
      const [cx, cy] = polar(sx, shY, a1, SK.supper * 0.58);
      seg.sleeve.setAttribute('d', quadD([sx, shY], 6.0, [cx, cy], 5.5) + circleD([sx, shY], 6.0));
    } else {
      const [fx, fy] = polar(ex, ey, a1 + a2, SK.sfore * 0.84);
      seg.skin.setAttribute('d', quadD([fx, fy], 4.0, [wx, wy], 3.4) + circleD([wx, wy], 3.4));
      seg.sleeve.setAttribute('d',
        quadD([sx, shY], 5.4, [ex, ey], 4.6) + circleD([ex, ey], 4.6) +
        quadD([ex, ey], 4.6, [fx, fy], 4.0) + circleD([fx, fy], 4.0) + circleD([sx, shY], 5.4));
    }
    seg.hand.setAttribute('transform', `translate(${f1(wx)} ${f1(wy)}) rotate(${f1(handAbs)})`);
    return { elbow: [ex, ey], hand: [wx, wy], angle: handAbs };
  }

  function drawArm(seg, sx, a1, a2, wrist, mirror, handAbs) {
    const { ex, ey, wx, wy, ca } = armPts(sx, a1, a2);
    // 袖口落在上臂 52% 处
    const [cx, cy] = polar(sx, SK.shY, a1, SK.upper * 0.52);
    seg.arm.setAttribute('d', `M${sx} ${SK.shY} L${ex.toFixed(1)} ${ey.toFixed(1)} L${wx.toFixed(1)} ${wy.toFixed(1)}`);
    seg.sleeve.setAttribute('d', `M${sx} ${SK.shY} L${cx.toFixed(1)} ${cy.toFixed(1)}`);
    seg.cap.setAttribute('cx', sx); seg.cap.setAttribute('cy', SK.shY);
    const ha = handAbs !== undefined && handAbs !== null ? handAbs : ca + mirror * wrist;
    seg.hand.setAttribute('transform', `translate(${wx.toFixed(1)} ${wy.toFixed(1)}) rotate(${ha.toFixed(1)})`);
    return { elbow: [ex, ey], hand: [wx, wy], angle: ha };
  }

  function drawArmIK(seg, sx, tx, ty, wrist, mirror, handAbs) {
    const sol = ik2(sx, SK.shY, tx, ty, SK.upper, SK.fore, -mirror);
    if (!sol.ok) violations.reach++;
    const a1 = sol.a1, a2 = sol.a2;
    return drawArm(seg, sx, a1, a2, wrist, mirror, handAbs);
  }

  function set(p = {}) {
    const mix = p.mix || (p.pose ? [[p.pose, 1]] : null);
    const base = mix ? blendPose(mix) : {};

    const x = p.x ?? 0, y = p.y ?? 0;
    const scale = p.scale ?? s;
    const flip = !!p.flip;
    const alpha = p.alpha ?? 1;
    const squash = p.squash ?? base.squash ?? 0;

    // 次级运动：p.t（场景内秒）给了才走弹簧，否则直接到位（poses.html 这类静态测试页不受影响）
    const tt = (p.motion === false || p.t === undefined || p.t === null) ? null : p.t;
    let dt = 0;
    if (tt !== null) { dt = lastT === null ? 0 : clamp(tt - lastT, 0, 0.12); lastT = tt; }
    const sp = (key, v) => {
      if (tt === null) return v;
      if (!spr[key]) { spr[key] = { v, vel: 0 }; return v; }
      if (dt <= 0) return spr[key].v;
      return springStep(key, v, dt);
    };

    const leanT = lim(p.lean ?? base.lean ?? 0, LIMIT.lean, 'lean');
    const lean = clamp(sp('lean', leanT), -18, 26);
    const hipTilt = p.hipTilt ?? base.hipTilt ?? 0;
    const shoulder = clamp(sp('shoulder', clamp(p.shoulder ?? base.shoulder ?? 0, -1, 1)), -1.06, 1.06);
    const headT = lim(p.head ?? base.head ?? 0, LIMIT.neck, 'neck');
    const headA = sp('head', headT);
    // turn：躯干扭转 −1..1（正 = 朝画面右 / 局部 +x）。0 就完全退回原来的正面造型。
    const turn = clamp(sp('turn', clamp(p.turn ?? base.turn ?? 0, -1.06, 1.06)), -1.08, 1.08);
    const ts = side ? 0 : turn * 7;

    const armLin = p.armL ?? base.armL ?? POSE.stand.armL;
    const armRin = p.armR ?? base.armR ?? POSE.stand.armR;
    const legLin = p.legL ?? base.legL ?? POSE.stand.legL;
    const legRin = p.legR ?? base.legR ?? POSE.stand.legR;
    const wristL = lim(p.wristL ?? base.wristL ?? 0, LIMIT.wrist, 'wrist');
    const wristR = lim(p.wristR ?? base.wristR ?? 0, LIMIT.wrist, 'wrist');

    g.setAttribute('transform', `translate(${x.toFixed(1)} ${y.toFixed(1)}) scale(${(flip ? -scale : scale).toFixed(3)} ${(scale * (1 - squash)).toFixed(3)})`);
    g.setAttribute('opacity', String(alpha));

    // 肩点整体升降；塌肩时头跟着沉，耸肩时只抬肩
    const shDrop = shoulder * 4;
    const drop = Math.max(0, -shoulder) * 6;
    if (side) {
      // 侧面 3.1：细脖子从肩顶(-60)伸到下巴(-69.4)，只露约 9
      neck.setAttribute('y', String((-74 - drop).toFixed(1)));
      neck.setAttribute('height', String(16.2 + drop * 0.5));
      neck.setAttribute('x', '-4.3');
      neck.setAttribute('width', '9.0');
    } else {
      neck.setAttribute('height', String((SK.shY + 8 - SK.neckTop + drop * 0.5).toFixed(1)));
      neck.setAttribute('y', String(SK.neckTop - drop));
      neck.setAttribute('x', String((-9 + ts * 0.55).toFixed(1)));
      neck.setAttribute('width', '18');
    }
    torso.setAttribute('d', side ? torsoPathSide() : torsoPath(ts));
    collar.setAttribute('transform', side ? '' : `translate(${(ts * 0.82).toFixed(1)} 0)`);
    if (!side) face.setAttribute('transform', `translate(${(turn * 6).toFixed(1)} 0)`);
    hoodP.setAttribute('transform', `translate(${(ts * 0.9).toFixed(1)} ${(-shoulder * 5).toFixed(1)})`);
    body.setAttribute('transform', `rotate(${(lean + hipTilt).toFixed(2)})`);
    const headY = side ? SK.sheadY : SK.headY;
    const hs = headScale ?? (side ? 1.06 : 1);
    head.setAttribute('transform', `translate(${(hipTilt * 3 + ts * 0.8 + (side ? 0.6 : 0)).toFixed(1)} ${(headY - drop + shoulder * 2).toFixed(1)}) rotate(${headA.toFixed(2)})${hs !== 1 ? ` scale(${hs})` : ''}`);

    // 腿
    [['L', legL, SK.hipX, legLin, p.footL], ['R', legR, -SK.hipX, legRin, p.footR]].forEach(([k, seg, hx, ang, foot]) => {
      const hxUse = side ? (k === 'L' ? 2 : -3) : hx;
      const thL = side ? SK.sthigh : SK.thigh, shL = side ? SK.sshin : SK.shin;
      let hip, knee;
      if (foot) {
        const sol = ik2(hxUse, 0, foot[0], foot[1], thL, shL, side ? 1 : (k === 'L' ? -1 : 1));
        if (!sol.ok) violations.reach++;
        hip = sol.a1; knee = sol.a2;
      } else {
        hip = lim(ang[0], LIMIT.hip, 'hip');
        knee = lim(ang[1], LIMIT.knee, 'knee');
      }
      joints['leg' + k] = side ? placeLegSide(seg, hxUse, hip, knee) : placeLeg(seg, hxUse, hip, knee, false);
    });

    // 臂：优先 IK 目标，其次角度
    [['L', armL, -shW + ts, -1, armLin, p.handL || p.handLWorld, wristL, p.handAbsL],
     ['R', armR, shW + ts, 1, armRin, p.handR || p.handRWorld, wristR, p.handAbsR]].forEach(([k, seg, sx0, mirror, ang, target, wrist, handAbs]) => {
      const sx = side ? (k === 'L' ? -2 : 2) : sx0;
      const shYa = side ? (k === 'L' ? -52 : -54) : SK.shY;
      const UP = side ? SK.supper : SK.upper, FO = side ? SK.sfore : SK.fore;
      // 肩角要按左右镜像（正数=向外）；肘弯统一「正数 = 往身前/居中折」，
      // 所以是 -elbow * mirror：L 侧 +elbow 往 +x 折，R 侧 +elbow 往 -x 折
      // 侧面视角：手臂只在前后一个平面里摆，+角 = 向前（+x），肘弯 + = 前臂朝前折
      const out0 = lim(ang[0], LIMIT.shoulder, 'shoulder') * mirror;
      const elb = side ? lim(ang[1], LIMIT.elbow, 'elbow') : -lim(ang[1], LIMIT.elbow, 'elbow') * mirror;
      let t = target;
      if (t && t.world) t = [(t.x - x) / scale * (flip ? -1 : 1), (t.y - y) / scale];
      let a1, a2;
      if (t) {
        const sol = ik2(sx, shYa, t[0], t[1], UP, FO, side ? -1 : -mirror);
        if (!sol.ok) violations.reach++;
        a1 = sol.a1; a2 = sol.a2;
      } else { a1 = out0; a2 = elb; }
      // 弹簧只改过程，不改目标；夹一次防止回弹把关节带出限位
      a1 = clamp(sp('arm' + k + '0', a1), -128, 128);
      a2 = clamp(sp('arm' + k + '1', a2), -168, 168);
      const haRaw = handAbs !== undefined && handAbs !== null ? handAbs : a1 + a2 + mirror * wrist;
      const ha = sp('hand' + k, haRaw);
      joints['arm' + k] = side ? drawArmSide(seg, sx, shYa, a1, a2, ha) : drawArm(seg, sx, a1, a2, 0, mirror, ha);
    });

    // 锚点换算成画面坐标
    for (const side of ['L', 'R']) {
      const h = joints['arm' + side];
      const lx = h.hand[0], ly = h.hand[1];
      anchor[side] = {
        x: x + (flip ? -lx : lx) * scale,
        y: y + ly * scale,
        a: flip ? -(h.angle + lean) : h.angle + lean
      };
    }

    // 挂在手上的道具：每次 set 后重挂，永远跟手
    for (const c of contacts) {
      const a = anchor[c.side];
      const rot = a.a + (c.rot || 0);
      const off = c.offset ? `translate(${c.offset[0]} ${c.offset[1]}) ` : '';
      c.node.setAttribute('transform', `translate(${a.x.toFixed(1)} ${a.y.toFixed(1)}) ${off}rotate(${rot.toFixed(1)}) scale(${c.scale || 1})`);
    }
    return this;
  }

  const api = {
    node: g,
    set,
    name,
    hand: anchor,
    anchor: side => anchor[side],
    /** 把道具挂到手上，从此位置由手决定 */
    attach(node, side = 'R', opt = {}) {
      contacts.push({ node, side, rot: opt.rot || 0, offset: opt.offset, scale: opt.scale || 1 });
      node.dataset.grip = side;   // preflight: 道具挂在哪只手上
      return node;
    },
    detach(node) {
      const i = contacts.findIndex(c => c.node === node);
      if (i >= 0) contacts.splice(i, 1);
    },
    /** 生成「手够向画面坐标」的参数片段 */
    reach(side, wx, wy) {
      return { [side === 'L' ? 'handLWorld' : 'handRWorld']: { x: wx, y: wy, world: true } };
    },
    probe() {
      const r = g.getBoundingClientRect();
      const t = g.querySelector('[data-part="torso"]');
      const tr = t ? t.getBoundingClientRect() : null;
      return {
        name: _id,
        bb: { x: r.x, y: r.y, w: r.width, h: r.height },
        torso: tr ? { x: tr.x, y: tr.y, w: tr.width, h: tr.height } : null,
        anchor: { L: { ...anchor.L }, R: { ...anchor.R } },
        violations: { ...violations },
        nContacts: contacts.length,
        order: [...body.childNodes].indexOf(armFront) > [...body.childNodes].indexOf(head) ? 'front-ok' : 'front-bad'
      };
    }
  };
  ACTORS.push(api);
  set({ pose: 'stand' });
  return api;
}