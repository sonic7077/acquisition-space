// flat_stages.js — Parametric stagekit-texture physical SVG stages (1920x1080, deterministic pure-time functions).
// Built directly on vendored stagekit-texture primitives (lib.js, fx.js, act80.js, kit.js).
import { S, group, clamp, lerp, kf, easeOutBack, easeOutCubic, easeInOutCubic, easeInOutSine, text, roundRect } from '../stagekit/lib.js';
import { grad, glow, person2, backHead, blinkAt } from '../stagekit/film/fx.js';
import { handAt, REST, lerpArm, popIn } from '../stagekit/film/act80.js';
import { moneyBundle } from '../stagekit/kit.js';

const T = (str, x, y, size, fill, o = {}) => text(str, { x, y, size, fill, weight: 700, ...o });
const TALK = [1, 2, 1, 0, 2, 1, 2, 1];

function fitSize(str, maxWidth, baseSize, minSize = 18) {
  const s = String(str || '');
  let units = 0;
  for (const ch of s) units += ch.charCodeAt(0) > 255 ? 1.0 : 0.56;
  if (units <= 0) return baseSize;
  const est = units * baseSize * 1.04;
  if (est <= maxWidth) return baseSize;
  return Math.max(minSize, Math.floor(baseSize * (maxWidth / est)));
}

function clipStr(str, maxChars) {
  const s = String(str || '').replace(/\s+/g, ' ').replace(/[…]+$/g, '').trim();
  if (s.length <= maxChars) return s;
  return s.slice(0, maxChars).replace(/[，。、；：,.;: ]+$/g, '');
}

function rectBlockNight(x, y, w, h) {
  return S('rect', { x, y, width: w, height: h, fill: grad([[0, '#14203c'], [1, '#0d1730']]) });
}

function rectBlockDay(x, y, w, h) {
  return S('rect', { x, y, width: w, height: h, fill: grad([[0, '#bccfe2'], [1, '#9fb6cf']], { x2: 0, y2: 1 }) });
}

/* ============================================================================
 * Stage 1: service_window — 政务/服务窗口实景 (Daylight warm interior + glass slot + receipt stamp)
 * ============================================================================ */
export function makeServiceWindow(cfg = {}) {
  const node = group({});
  const signTxt = clipStr(cfg.sign || '保障规划服务窗口', 14);
  const screenTop = clipStr(cfg.screen_top || '办 理 进 度', 10);
  const screenBig = clipStr(cfg.screen_big || 'A032', 8);
  const screenSub = clipStr(cfg.screen_sub || '请到 3 号窗口', 12);
  const screenWait = clipStr(cfg.screen_wait || '核验条款细节', 12);
  const bannerTxt = clipStr(cfg.banner || '条款核对 · 责任确认 · 清晰办理', 22);
  const docTxt = clipStr(cfg.doc_text || '方案单', 6);
  const stampTxt = clipStr(cfg.stamp || '已核验', 4);
  const guideTxt = clipStr(cfg.guide || '办理清单', 6);

  // 1. Walls & ceiling lights
  node.appendChild(S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#f7f1e5'], [0.62, '#efe5d2'], [1, '#d9cbb4']]) }));
  node.appendChild(S('rect', { x: 0, y: 0, width: 1920, height: 84, fill: grad([[0, '#fdf9f0'], [1, '#ebe1cd']]) }));
  node.appendChild(S('rect', { x: 0, y: 84, width: 1920, height: 8, fill: '#c8baa2' }));
  [430, 960, 1490].forEach(cx => {
    node.appendChild(glow(cx, 110, 300, 140, '#fff4d6', 0.85));
    node.appendChild(roundRect(cx - 92, 26, 184, 18, 9, '#fffdf5'));
  });

  // 2. Left glass door with sky & trees
  const win = group({ transform: 'translate(10 44)' });
  win.appendChild(roundRect(92, 126, 360, 540, 10, '#7f8fa3'));
  win.appendChild(roundRect(108, 142, 328, 508, 6, grad([[0, '#d9edfc'], [0.6, '#b7d8ef'], [1, '#93bcd8']])));
  win.appendChild(S('circle', { cx: 200, cy: 470, r: 96, fill: '#8fbc8b' }));
  win.appendChild(S('circle', { cx: 320, cy: 420, r: 74, fill: '#7cab7e' }));
  win.appendChild(S('circle', { cx: 260, cy: 540, r: 90, fill: '#6d9c74' }));
  win.appendChild(S('path', { d: 'M108 430 L436 300 L436 360 L108 490 Z', fill: '#ffffff', opacity: 0.14 }));
  win.appendChild(S('rect', { x: 264, y: 142, width: 10, height: 508, fill: '#7f8fa3' }));
  win.appendChild(S('rect', { x: 108, y: 386, width: 328, height: 10, fill: '#7f8fa3' }));
  node.appendChild(win);

  // 3. Business sign + compact LED screen (both positioned cleanly below y=138 HUDs and above y=350 closeup top edge)
  const sign = group({});
  sign.appendChild(roundRect(500, 150, 480, 82, 14, grad([[0, '#3f85d1'], [1, '#23538f']])));
  sign.appendChild(T(signTxt, 740, 206, fitSize(signTxt, 444, 42, 24), '#ffffff', { weight: 800, letter: 2 }));
  node.appendChild(sign);

  const screen = group({});
  screen.appendChild(roundRect(1130, 148, 484, 200, 14, '#0e1a2e'));
  screen.appendChild(roundRect(1142, 160, 460, 176, 9, grad([[0, '#16263f'], [1, '#0d1a2f']])));
  screen.appendChild(T(screenTop, 1162, 194, 22, '#8fb0d4', { anchor: 'start', weight: 600, letter: 2 }));
  const noText = T(screenBig, 1372, 256, fitSize(screenBig, 410, 62, 34), '#ffd166', { weight: 800, letter: 2 });
  screen.appendChild(noText);
  screen.appendChild(T(screenSub, 1372, 294, fitSize(screenSub, 420, 26, 18), '#e8eef7', { weight: 600 }));
  const dot = S('circle', { cx: 1168, cy: 320, r: 6, fill: '#ff6b5b' });
  screen.appendChild(dot);
  screen.appendChild(T(screenWait, 1184, 328, fitSize(screenWait, 396, 22, 16), '#9db4cf', { anchor: 'start', weight: 500 }));
  node.appendChild(screen);

  const board = group({});
  board.appendChild(roundRect(1656, 186, 236, 356, 8, '#8c7a5f'));
  board.appendChild(roundRect(1668, 198, 212, 332, 4, '#f7f2e3'));
  board.appendChild(T(guideTxt, 1774, 240, fitSize(guideTxt, 190, 28, 20), '#5b4b36', { weight: 800, letter: 2 }));
  [0, 1, 2].forEach(i => {
    board.appendChild(roundRect(1684, 262 + i * 88, 180, 68, 4, '#ffffff'));
    board.appendChild(S('rect', { x: 1694, y: 276 + i * 88, width: 150, height: 6, rx: 3, fill: '#c9c0ad' }));
    board.appendChild(S('rect', { x: 1694, y: 292 + i * 88, width: 118, height: 6, rx: 3, fill: '#d9d1c0' }));
    board.appendChild(S('rect', { x: 1694, y: 308 + i * 88, width: 132, height: 6, rx: 3, fill: '#d9d1c0' }));
  });
  node.appendChild(board);

  // 4. Staff behind counter
  const worker = person2({
    x: 940, y: 782, s: 1.42, dir: -1, anchor: 'hip',
    hair: '#3b3038', hairStyle: 'bun', shirt: '#9cc0df', pants: '#3d4458',
    showLegs: false, armF: [18, 22], armB: [12, 10], smile: 1,
  });
  node.appendChild(worker.node);

  // 5. Glass partition + pass-through slot
  const glass = group({});
  glass.appendChild(S('rect', { x: 520, y: 428, width: 1160, height: 262, fill: grad([[0, '#d7ecf8', 0.30], [1, '#9fc4dc', 0.20]]) }));
  glass.appendChild(S('path', { d: 'M640 428 L700 428 L560 690 L500 690 Z', fill: '#ffffff', opacity: 0.16 }));
  glass.appendChild(S('path', { d: 'M780 428 L812 428 L672 690 L640 690 Z', fill: '#ffffff', opacity: 0.10 }));
  glass.appendChild(S('rect', { x: 520, y: 428, width: 1160, height: 10, fill: '#9fb4c2' }));
  glass.appendChild(S('rect', { x: 520, y: 428, width: 10, height: 262, fill: '#9fb4c2' }));
  glass.appendChild(S('rect', { x: 1670, y: 428, width: 10, height: 262, fill: '#9fb4c2' }));
  glass.appendChild(roundRect(660, 618, 330, 72, 8, '#efe7d6'));
  glass.appendChild(roundRect(660, 618, 330, 12, 6, '#c9bda6'));
  node.appendChild(glass);

  // 6. Counter (banner positioned cleanly above bottom subtitle bar even in closeup)
  const counter = group({});
  counter.appendChild(roundRect(236, 730, 1460, 162, 10, grad([[0, '#8b6444'], [1, '#6a4a30']])));
  counter.appendChild(roundRect(236, 788, 1460, 96, 0, grad([[0, '#2f6bb0'], [1, '#214f88']])));
  counter.appendChild(T(bannerTxt, 1020, 848, fitSize(bannerTxt, 1120, 36, 22), '#ffffff', { weight: 700, letter: 2 }));
  counter.appendChild(roundRect(210, 688, 1512, 48, 8, grad([[0, '#b8916b'], [1, '#8f6a48']])));
  counter.appendChild(roundRect(210, 688, 1512, 11, 6, '#d8b790', { opacity: 0.85 }));
  node.appendChild(counter);

  // 7. Desk props
  const props = group({});
  const forms = group({ transform: 'translate(1024 656)' });
  for (let i = 0; i < 4; i++) forms.appendChild(roundRect(-80, -26 - i * 5, 160, 40, 3, i === 3 ? '#ffffff' : '#f1ecdf', { transform: `rotate(${(i - 1.5) * 1.6} 0 0)` }));
  props.appendChild(forms);
  const potPlant = group({ transform: 'translate(1630 690)' });
  potPlant.appendChild(S('path', { d: 'M-26 0 L-20 -40 L20 -40 L26 0 Z', fill: '#c47a55' }));
  [[-16, -64, 22], [6, -78, 26], [22, -56, 20], [-2, -52, 20]].forEach(([cx, cy, r]) => potPlant.appendChild(S('circle', { cx, cy, r, fill: '#6da067' })));
  props.appendChild(potPlant);
  node.appendChild(props);

  // 8. Customer + sheet + receipt stamp
  const customer = person2({
    x: 560, y: 922, s: 1.45, dir: 1,
    hair: '#5c5864', hairStyle: 'elder', shirt: '#c9b596', pants: '#4a4e5e',
    armF: [14, 18], armB: [10, 12], bag: { col: '#b08d6e' }, smile: 1, blush: 1,
  });
  node.appendChild(customer.node);

  const sheet = group({});
  sheet.appendChild(roundRect(-48, -60, 96, 120, 4, grad([[0, '#ffffff'], [1, '#eee7d6']])));
  sheet.appendChild(S('rect', { x: -30, y: -44, width: 60, height: 8, rx: 3, fill: '#c9c0ad' }));
  sheet.appendChild(T(docTxt, 0, 14, fitSize(docTxt, 82, 34, 18), '#c0392b', { weight: 800 }));
  sheet.appendChild(S('rect', { x: -30, y: 30, width: 60, height: 6, rx: 3, fill: '#d9d1c0' }));
  node.appendChild(sheet);

  const receiptG = group({});
  receiptG.appendChild(roundRect(-64, -48, 128, 96, 6, '#fffdf4', { stroke: '#b9ac93', 'stroke-width': 3 }));
  receiptG.appendChild(S('rect', { x: -46, y: -30, width: 70, height: 8, rx: 3, fill: '#c9c0ad' }));
  receiptG.appendChild(S('rect', { x: -46, y: -12, width: 90, height: 7, rx: 3, fill: '#d9d1c0' }));
  const stampG = group({});
  stampG.appendChild(roundRect(-50, -20, 100, 40, 9, 'rgba(192,57,43,0.06)', { stroke: '#c0392b', 'stroke-width': 5 }));
  stampG.appendChild(text(stampTxt, { x: 0, y: 10, size: fitSize(stampTxt, 88, 26, 18), fill: '#c0392b', weight: 800 }));
  receiptG.appendChild(stampG);
  node.appendChild(receiptG);

  // 9. Blurred foreground queue + light shaft
  const fg = group({ filter: 'url(#blur18)' });
  const q1 = backHead({ cx: 96, cy: 986, r: 118, hair: '#3a3a44', coat: '#4c5568' });
  const q2 = backHead({ cx: 330, cy: 1046, r: 142, hair: '#514538', coat: '#6a5c4c', hairStyle: 'bob' });
  fg.appendChild(q1); fg.appendChild(q2);
  node.appendChild(fg);

  const shaft = S('path', { d: 'M 118 190 L 440 190 L 980 1080 L 420 1080 Z', fill: grad([[0, '#fff6dc', 0.30], [1, '#fff6dc', 0]], { x1: 0, y1: 0, x2: 0.7, y2: 1 }) });
  node.appendChild(shaft);

  return {
    node,
    update(t, local) {
      const give = kf(local, [[0.55, 0], [1.25, 1]], easeOutCubic);
      const relax = kf(local, [[2.35, 0], [2.95, 1]], easeInOutCubic);
      const armA = lerp(lerp(14, 58, give), 34, relax);
      customer.set({
        armF: [armA, lerp(lerp(18, 6, give), 22, relax)],
        head: kf(local, [[0.4, 0], [1.1, 4], [2.2, 4], [3.0, -3]]),
        lean: 2 * give - 1.5 * relax,
        blink: blinkAt(local, 0.4),
        gaze: lerp(-0.3, 0.5, give),
        bob: Math.sin(local * 1.7) * 1.2,
      });
      const fly = kf(local, [[1.15, 0], [1.85, 1]], easeInOutCubic);
      const pull = kf(local, [[1.95, 0], [2.45, 1]], easeInOutCubic);
      const sx = lerp(lerp(672, 806, fly), 902, pull);
      const sy = lerp(596, 636, fly) - Math.sin(fly * Math.PI) * 26;
      sheet.setAttribute('transform', `translate(${sx.toFixed(1)} ${sy.toFixed(1)}) rotate(${lerp(-14, 2, fly).toFixed(1)})`);
      sheet.setAttribute('opacity', local < 0.6 ? '0' : local > 2.5 ? String(clamp(1 - (local - 2.5) / 0.25)) : '1');

      const take = kf(local, [[1.45, 0], [2.05, 1]], easeOutCubic);
      const back = kf(local, [[2.5, 0], [2.95, 1]], easeInOutCubic);
      const press = kf(local, [[2.95, 0], [3.2, 1], [3.4, 1], [3.65, 0]]);
      let wArm = lerp(lerp(18, 74, take), 26, back);
      let wElb = lerp(lerp(22, 4, take), 20, back);
      wArm = lerp(wArm, 50, press); wElb = lerp(wElb, 32, press);
      worker.set({
        armF: [wArm, wElb],
        head: kf(local, [[1.9, 0], [2.2, -8], [2.6, -8], [2.95, 0]]),
        blink: blinkAt(local, 1.7),
        gaze: -0.55,
        bob: Math.sin(local * 1.5 + 1) * 1.1,
      });
      dot.setAttribute('opacity', String(0.45 + 0.55 * (0.5 + 0.5 * Math.sin(local * 5))));
      if (local < 2.6) { receiptG.setAttribute('opacity', '0'); }
      else {
        const rp = kf(local, [[2.6, 0], [3.0, 1]], easeOutBack);
        receiptG.setAttribute('opacity', '1');
        receiptG.setAttribute('transform', `translate(806 ${(706 - 72 * rp).toFixed(1)})`);
      }
      if (local < 3.15) stampG.setAttribute('opacity', '0');
      else {
        const sp = kf(local, [[3.15, 0], [3.45, 1]], easeOutBack);
        stampG.setAttribute('opacity', '1');
        stampG.setAttribute('transform', `translate(0 8) rotate(-9) scale(${(1.75 - 0.75 * sp).toFixed(3)})`);
      }
      q1.setAttribute('transform', `translate(96 ${(986 + Math.sin(local * 1.6) * 2.2).toFixed(1)})`);
      q2.setAttribute('transform', `translate(330 ${(1046 + Math.sin(local * 1.3 + 1) * 2.6).toFixed(1)})`);
      shaft.setAttribute('opacity', String(0.8 + 0.2 * Math.sin(local * 1.4)));
    }
  };
}

/* ============================================================================
 * Stage 2: night_desk — 深夜台灯书桌算账实景 (Deep blue night + warm lamp + paper formula)
 * ============================================================================ */
export function makeNightDesk(cfg = {}) {
  const node = group({});
  const calcNum = clipStr(cfg.calc_num || '3913', 8);
  const paperTitle = clipStr(cfg.paper_title || '核心账单拆解', 14);
  const paperExpr = clipStr(cfg.paper_expr || '先医保打底 + 医疗兜底', 18);
  const paperResult = clipStr(cfg.paper_result || '把钱花在刀刃上', 14);

  // 1. Night wall & framed picture
  node.appendChild(S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#1a2339'], [0.55, '#222d4b'], [1, '#2b3757']]) }));
  node.appendChild(roundRect(180, 190, 300, 230, 6, '#121a2c'));
  node.appendChild(roundRect(196, 206, 268, 198, 3, grad([[0, '#31405f'], [1, '#243151']])));
  node.appendChild(S('circle', { cx: 280, cy: 300, r: 24, fill: '#4f5e7d' }));
  node.appendChild(S('circle', { cx: 380, cy: 310, r: 20, fill: '#4a5877' }));
  node.appendChild(S('path', { d: 'M246 404 Q280 340 314 404 Z', fill: '#44536f' }));
  node.appendChild(S('path', { d: 'M352 404 Q380 354 408 404 Z', fill: '#3f4d68' }));

  // 2. Moonlit city window
  const winW = { x: 1270, y: 168, w: 540, h: 500 };
  node.appendChild(roundRect(winW.x - 16, winW.y - 16, winW.w + 32, winW.h + 32, 10, '#0c1220'));
  node.appendChild(roundRect(winW.x, winW.y, winW.w, winW.h, 4, grad([[0, '#0d1932'], [0.55, '#17294d'], [1, '#253b66']])));
  node.appendChild(glow(1722, 268, 150, 150, '#f7e7b0', 0.35));
  node.appendChild(S('circle', { cx: 1722, cy: 268, r: 44, fill: grad([[0, '#fbf0c8'], [1, '#e8d093']]) }));
  const stars = [];
  for (let i = 0; i < 24; i++) {
    const cx = winW.x + 14 + (i * 113) % (winW.w - 28);
    const cy = winW.y + 14 + (i * 67) % (winW.h - 190);
    const el = S('circle', { cx, cy, r: 1.4 + (i % 3) * 0.8, fill: '#fff5cf' });
    node.appendChild(el);
    stars.push({ el, ph: i * 0.9 });
  }
  [[1280, 470, 120, 200], [1420, 520, 90, 150], [1530, 440, 130, 230], [1670, 500, 110, 170]].forEach(([x, y, w, h]) => node.appendChild(rectBlockNight(x, y, w, h)));
  [[1300, 500, 3, 4], [1440, 548, 2, 3], [1560, 470, 4, 5], [1700, 530, 3, 4]].forEach(([x, y, c, r]) => {
    for (let i = 0; i < c; i++) for (let j = 0; j < r; j++) {
      if ((i * 3 + j * 5 + x) % 4 === 0) node.appendChild(S('rect', { x: x + i * 18, y: y + j * 22, width: 8, height: 10, fill: '#f3c96a', opacity: 0.75 }));
    }
  });
  node.appendChild(S('rect', { x: winW.x + winW.w / 2 - 7, y: winW.y, width: 14, height: winW.h, fill: '#0c1220' }));
  node.appendChild(S('rect', { x: winW.x, y: winW.y + 236, width: winW.w, height: 12, fill: '#0c1220' }));
  node.appendChild(roundRect(winW.x - 30, winW.y + winW.h + 10, winW.w + 60, 20, 4, '#0c1220'));

  // 3. Wooden desk
  node.appendChild(roundRect(0, 768, 1920, 320, 0, grad([[0, '#7c5b40'], [0.5, '#5f452f'], [1, '#3a2919']])));
  node.appendChild(roundRect(0, 760, 1920, 18, 0, '#a37c58'));
  node.appendChild(S('rect', { x: 0, y: 778, width: 1920, height: 8, fill: '#2c1e11', opacity: 0.35 }));
  node.appendChild(roundRect(750, 778, 460, 70, 14, grad([[0, '#ffe9bd', 0.16], [1, '#ffe9bd', 0]], { x1: 0, y1: 0, x2: 0, y2: 1 })));

  // 4. Desk lamp & light cone
  node.appendChild(S('ellipse', { cx: 336, cy: 812, rx: 78, ry: 14, fill: '#0e1424' }));
  node.appendChild(roundRect(326, 560, 14, 250, 6, '#2f3a52'));
  node.appendChild(S('path', { d: 'M262 566 L424 566 L398 466 L300 466 Z', fill: grad([[0, '#f8da90'], [1, '#d7a649']]) }));
  node.appendChild(S('ellipse', { cx: 343, cy: 566, rx: 80, ry: 11, fill: '#fff2c4' }));
  const lampLight = group({});
  const cone = S('path', { d: 'M264 570 L422 570 L980 800 L580 800 Z', fill: grad([[0, '#ffe1a0', 0.46], [0.55, '#ffe1a0', 0.16], [1, '#ffe1a0', 0]], { units: 'userSpaceOnUse', x1: 343, y1: 570, x2: 760, y2: 790 }) });
  lampLight.appendChild(cone);
  lampLight.appendChild(S('ellipse', { cx: 790, cy: 782, rx: 350, ry: 34, fill: grad([[0, '#ffe3a3', 0.5], [1, '#ffe3a3', 0]], { radial: true }) }));
  lampLight.appendChild(glow(343, 520, 210, 190, '#ffe9b4', 0.34));
  node.appendChild(lampLight);

  // 5. Calculator + Thermos
  const calc = group({ transform: 'translate(470 770)' });
  calc.appendChild(roundRect(-88, -128, 176, 128, 12, '#39414f'));
  calc.appendChild(roundRect(-76, -116, 152, 36, 5, '#bdd6b4'));
  calc.appendChild(T(calcNum, 0, -90, fitSize(calcNum, 136, 28, 18), '#1e3a22', { weight: 800, letter: 1 }));
  for (let r = 0; r < 3; r++) for (let c = 0; c < 5; c++) calc.appendChild(roundRect(-76 + c * 31, -70 + r * 20, 25, 14, 4, '#6d788b'));
  node.appendChild(calc);

  node.appendChild(S('ellipse', { cx: 681, cy: 772, rx: 40, ry: 7, fill: '#0e1424', opacity: 0.6 }));
  node.appendChild(roundRect(650, 652, 62, 118, 16, grad([[0, '#e8e0d0'], [1, '#b9ad97']])));
  node.appendChild(roundRect(664, 640, 34, 16, 6, '#8e8574'));
  const steam = [];
  for (let i = 0; i < 3; i++) {
    const c = S('circle', { cx: 681, cy: 630, r: 9 + i * 3, fill: '#ffffff', opacity: 0 });
    node.appendChild(c); steam.push(c);
  }

  // 6. Paper sheet + calculation
  node.appendChild(S('ellipse', { cx: 980, cy: 772, rx: 240, ry: 12, fill: '#0a0d16', opacity: 0.35 }));
  const paper = group({ transform: 'translate(744 596) rotate(-1.5)' });
  paper.appendChild(roundRect(0, 0, 470, 184, 6, grad([[0, '#fffdf5'], [1, '#ece3ce']])));
  paper.appendChild(T(paperTitle, 24, 40, fitSize(paperTitle, 420, 26, 18), '#7a7466', { anchor: 'start', weight: 600, letter: 1 }));
  paper.appendChild(T(paperExpr, 24, 96, fitSize(paperExpr, 424, 34, 22), '#28324a', { anchor: 'start', weight: 700 }));
  const resG = group({ transform: 'translate(24 156)' });
  resG.appendChild(text(paperResult, { x: 0, y: 0, size: fitSize(paperResult, 424, 48, 26), fill: '#c8462f', weight: 800, anchor: 'start', letter: 1 }));
  paper.appendChild(resG);
  node.appendChild(paper);

  // 7. Seated writer
  const writer = person2({
    x: 1285, y: 800, s: 1.5, dir: -1, anchor: 'hip',
    hair: '#4a4c58', hairStyle: 'short', shirt: '#7b8d7a', pants: '#3e4356',
    showLegs: false, armF: [61, 8], armB: [18, 30], headTilt: 8, smile: 0, blush: 1, glasses: true,
  });
  node.appendChild(writer.node);
  const pen = group({ transform: 'translate(1165 662) rotate(38)' });
  pen.appendChild(roundRect(-4, -46, 8, 62, 4, '#2b3245'));
  pen.appendChild(S('path', { d: 'M-4 16 L0 30 L4 16 Z', fill: '#c9a06a' }));
  node.appendChild(pen);

  // 8. Night vignette
  node.appendChild(S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#050810', 0], [0.62, '#050810', 0.06], [1, '#050810', 0.56]], { radial: true, cx: 0.5, cy: 0.44, r: 0.78 }) }));

  return {
    node,
    update(t, local) {
      const lampP = kf(local, [[0.04, 0], [0.16, 0.75], [0.24, 0.35], [0.36, 1]], easeInOutSine);
      lampLight.setAttribute('opacity', lampP.toFixed(3));
      cone.setAttribute('opacity', String(0.92 + 0.08 * Math.sin(local * 1.9)));
      const wOn = clamp((1.95 - local) / 0.22);
      const wob = (Math.sin(local * 5.2) * 3.4 + Math.sin(local * 2.3) * 1.2) * wOn;
      const rest = kf(local, [[1.95, 0], [2.45, 1]], easeInOutCubic);
      writer.set({
        armF: [lerp(61 + wob, 47, rest), lerp(8 + wob * 0.6, 26, rest)],
        head: kf(local, [[0, 8], [1.95, 8], [2.5, 0], [6.0, 0]]),
        lean: kf(local, [[0, 0], [2.0, 0], [2.5, -3], [6.0, -3]]),
        blink: blinkAt(local, 0.9),
        gaze: lerp(-0.6, 0.3, kf(local, [[1.95, 0], [2.4, 1]], easeOutCubic)),
        mouth: local > 2.5 ? 1 : 0,
        bob: Math.sin(local * 1.55) * 1.2,
      });
      pen.setAttribute('transform', `translate(${(1165 + wob * 1.2 + 16 * rest).toFixed(1)} ${(662 + 44 * rest).toFixed(1)}) rotate(${(38 + 40 * rest).toFixed(1)})`);
      const pop = kf(local, [[1.85, 0], [2.45, 1]], easeOutBack);
      resG.setAttribute('opacity', String(clamp((local - 1.85) / 0.2)));
      resG.setAttribute('transform', `translate(24 156) scale(${(0.45 + 0.55 * pop).toFixed(3)})`);
      steam.forEach((c, i) => {
        const ph = (((local * 0.55 + i * 0.33) % 1) + 1) % 1;
        c.setAttribute('cy', String(628 - ph * 90));
        c.setAttribute('cx', String(681 + Math.sin(ph * 6 + i) * 12));
        c.setAttribute('opacity', String(Math.sin(ph * Math.PI) * 0.32));
      });
      stars.forEach(({ el, ph }) => el.setAttribute('opacity', String(0.35 + 0.6 * (0.5 + 0.5 * Math.sin(local * 2.2 + ph)))));
    }
  };
}

/* ============================================================================
 * Stage 3: notice_board — 社区宣传栏正反对比与三要点实景 (Bright outdoor)
 * ============================================================================ */
export function makeNoticeBoard(cfg = {}) {
  const node = group({});
  const boardTitle = clipStr(cfg.board_title || '核心避坑对照清单', 14);
  const okTitle = clipStr(cfg.ok_title || '正确做法', 8);
  const okSub = clipStr(cfg.ok_sub || '条款明确稳妥', 9);
  const noTitle = clipStr(cfg.no_title || '常见误区', 8);
  const noSub = clipStr(cfg.no_sub || '容易白花钱', 9);
  const rawChips = Array.isArray(cfg.chips) && cfg.chips.length ? cfg.chips : ['先查医保', '核对条款', '量力配置'];
  const chipLabels = [0, 1, 2].map(i => clipStr(rawChips[i] || rawChips[0] || `要点 ${i + 1}`, 8));

  // 1. Sky + sun + clouds
  node.appendChild(S('rect', { x: 0, y: 0, width: 1920, height: 640, fill: grad([[0, '#9cc6ee'], [0.6, '#c6e0f6'], [1, '#e9f3fb']]) }));
  node.appendChild(glow(1560, 80, 420, 300, '#fff6d8', 0.8));
  const cloud = (x, y, s) => group({ transform: `translate(${x} ${y}) scale(${s})` }, [
    S('ellipse', { cx: 0, cy: 0, rx: 96, ry: 30, fill: '#ffffff', opacity: 0.9 }),
    S('ellipse', { cx: -44, cy: -16, rx: 46, ry: 30, fill: '#ffffff', opacity: 0.92 }),
    S('ellipse', { cx: 26, cy: -22, rx: 54, ry: 36, fill: '#ffffff', opacity: 0.94 }),
  ]);
  const c1 = cloud(300, 130, 1.0), c2 = cloud(880, 90, 0.72), c3 = cloud(1500, 170, 0.85);
  node.appendChild(c1); node.appendChild(c2); node.appendChild(c3);

  // 2. Soft-focus far skyline
  const far = group({ filter: 'url(#blur2)' });
  [[0, 380, 190, 220], [200, 430, 160, 170], [380, 360, 210, 240], [610, 440, 150, 160], [780, 390, 230, 210], [1030, 450, 170, 150], [1220, 370, 220, 230], [1460, 430, 180, 170], [1660, 380, 260, 220]].forEach(([x, y, w, h]) => far.appendChild(rectBlockDay(x, y, w, h)));
  node.appendChild(far);

  // 3. Wall + pavement + tree
  node.appendChild(S('rect', { x: 0, y: 596, width: 1920, height: 360, fill: grad([[0, '#efe5cf'], [0.5, '#e3d6bc'], [1, '#cbbb9d']]) }));
  node.appendChild(roundRect(0, 580, 1920, 22, 0, '#c2b08e'));
  node.appendChild(S('rect', { x: 0, y: 956, width: 1920, height: 124, fill: grad([[0, '#cfc4aa'], [1, '#aa9e84']]) }));
  node.appendChild(S('path', { d: 'M236 956 L232 560 Q246 480 262 470 Q276 540 270 956 Z', fill: grad([[0, '#7a5a3c'], [1, '#553c27']]) }));
  const canopy = group({});
  [[250, 340, 168, '#5c9a55'], [128, 420, 110, '#4e8a4c'], [372, 430, 104, '#69a862'], [252, 470, 96, '#457f44']].forEach(([cx, cy, r, col]) => canopy.appendChild(S('circle', { cx, cy, r, fill: col })));
  node.appendChild(canopy);

  // 4. Bulletin board
  node.appendChild(roundRect(618, 238, 858, 560, 12, grad([[0, '#3a76ad'], [1, '#234c74']])));
  node.appendChild(roundRect(640, 260, 814, 516, 6, grad([[0, '#fffdf6'], [1, '#f0ead9']])));
  node.appendChild(S('rect', { x: 640, y: 260, width: 814, height: 100, fill: grad([[0, '#c94435'], [1, '#a93326']]) }));
  node.appendChild(T(boardTitle, 1047, 330, fitSize(boardTitle, 760, 56, 30), '#ffffff', { weight: 800, letter: 4 }));

  const okCard = group({});
  okCard.appendChild(roundRect(664, 384, 370, 190, 14, '#e9f5e4', { stroke: '#3d8f4f', 'stroke-width': 5 }));
  okCard.appendChild(T(okTitle, 694, 448, fitSize(okTitle, 250, 44, 24), '#2c6a3a', { weight: 800, anchor: 'start' }));
  okCard.appendChild(T(okSub, 694, 526, fitSize(okSub, 310, 40, 22), '#2c6a3a', { weight: 800, anchor: 'start' }));
  okCard.appendChild(S('circle', { cx: 986, cy: 428, r: 30, fill: '#3d8f4f' }));
  okCard.appendChild(S('path', { d: 'M970 428 L982 440 L1002 416', stroke: '#ffffff', 'stroke-width': 7, fill: 'none', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
  node.appendChild(okCard);

  const noCard = group({});
  noCard.appendChild(roundRect(1058, 384, 374, 190, 14, '#fbecea', { stroke: '#c0392b', 'stroke-width': 5 }));
  noCard.appendChild(T(noTitle, 1088, 448, fitSize(noTitle, 250, 44, 24), '#a52d21', { weight: 800, anchor: 'start' }));
  noCard.appendChild(T(noSub, 1088, 526, fitSize(noSub, 310, 40, 22), '#a52d21', { weight: 800, anchor: 'start' }));
  noCard.appendChild(S('circle', { cx: 1384, cy: 428, r: 30, fill: '#c0392b' }));
  noCard.appendChild(S('path', { d: 'M1372 416 L1396 440 M1396 416 L1372 440', stroke: '#ffffff', 'stroke-width': 7, 'stroke-linecap': 'round' }));
  node.appendChild(noCard);

  const chips = chipLabels.map((s, i) => {
    const x = 664 + i * 262;
    const g = group({});
    g.appendChild(roundRect(x, 620, 240, 92, 12, '#ffffff', { stroke: '#d5cdb8', 'stroke-width': 3 }));
    g.appendChild(T(s, x + 120, 678, fitSize(s, 210, 36, 22), '#4a5568', { weight: 700 }));
    const hl = roundRect(x, 620, 240, 92, 12, 'none', { stroke: '#3d8f4f', 'stroke-width': 6, opacity: 0 });
    g.appendChild(hl);
    const tick = group({});
    tick.appendChild(S('circle', { cx: x + 214, cy: 632, r: 20, fill: '#3d8f4f' }));
    tick.appendChild(S('path', { d: `M${x + 204} 632 l8 9 l13 -15`, stroke: '#ffffff', 'stroke-width': 5, fill: 'none', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
    tick.setAttribute('opacity', '0');
    g.appendChild(tick);
    node.appendChild(g);
    return { hl, tick, x, t: 2.3 + i * 0.42 };
  });
  node.appendChild(S('path', { d: 'M700 260 L780 260 L660 776 L580 776 Z', fill: '#ffffff', opacity: 0.10 }));

  // 5. Lamp post + bin + character
  node.appendChild(roundRect(1722, 236, 14, 720, 5, '#59657a'));
  node.appendChild(roundRect(1560, 800, 96, 156, 14, grad([[0, '#4d8a68'], [1, '#356349']])));
  const viewer = person2({
    x: 500, y: 992, s: 1.6, dir: 1,
    hair: '#5a5763', hairStyle: 'bun', shirt: '#9a5a78', pants: '#3b4052',
    armF: [18, 16], armB: [12, 14], bag: { col: '#8a6b4f' }, headTilt: -7, smile: 1, glasses: true,
  });
  node.appendChild(viewer.node);
  const sunShaft = S('path', { d: 'M0 0 L520 0 L1920 760 L1920 1080 L980 1080 Z', fill: grad([[0, '#fff4cf', 0.25], [1, '#fff4cf', 0]]), opacity: 0.85 });
  node.appendChild(sunShaft);

  return {
    node,
    update(t, local) {
      c1.setAttribute('transform', `translate(${(300 + local * 9).toFixed(1)} 130) scale(1.0)`);
      c2.setAttribute('transform', `translate(${(880 + local * 6).toFixed(1)} 90) scale(0.72)`);
      c3.setAttribute('transform', `translate(${(1500 + local * 11).toFixed(1)} 170) scale(0.85)`);
      canopy.setAttribute('transform', `rotate(${(Math.sin(local * 1.5) * 0.9).toFixed(2)} 250 470)`);
      const point = kf(local, [[0.8, 0], [1.45, 1]], easeOutCubic);
      const nod = kf(local, [[1.7, 0], [2.0, 6], [2.3, 6], [2.6, 0]]);
      const glance = kf(local, [[2.5, 0], [3.0, 1]], easeInOutCubic);
      viewer.set({
        armF: [lerp(18, 86, point) + Math.sin(local * 7) * 1.4 * (local > 1.45 && local < 2.5 ? 1 : 0), lerp(16, 4, point)],
        head: -7 + nod + Math.sin(local * 1.3) * 0.8 + glance * 4,
        lean: 3 * point - 1.5 * glance,
        blink: blinkAt(local, 2.1),
        gaze: lerp(0.5, 0.8, glance),
        mouth: local > 1.8 && local < 2.4 ? 1 : 0,
        bob: Math.sin(local * 1.45 + 0.5) * 1.3,
      });
      const k = 0.45 + 0.55 * (0.5 + 0.5 * Math.sin((local - 1.2) * 3.2));
      okCard.setAttribute('opacity', local > 1.2 ? String(0.86 + 0.14 * k) : '1');
      for (const c of chips) {
        if (local < c.t) { c.hl.setAttribute('opacity', '0'); c.tick.setAttribute('opacity', '0'); continue; }
        const p = kf(local, [[c.t, 0], [c.t + 0.26, 1]], easeOutBack);
        c.hl.setAttribute('opacity', String(clamp((local - c.t) / 0.14) * 0.95));
        c.tick.setAttribute('opacity', String(clamp((local - c.t) / 0.1)));
        c.tick.setAttribute('transform', `translate(${c.x + 214} 632) scale(${(0.2 + 0.8 * p).toFixed(3)}) translate(${-(c.x + 214)} -632)`);
      }
      sunShaft.setAttribute('opacity', String(0.78 + 0.22 * Math.sin(local * 1.1)));
    }
  };
}

/* ============================================================================
 * Stage 4: lecture_hall — 专业讲堂投影幕与群像实景 (Warm amber hall)
 * ============================================================================ */
export function makeLectureHall(cfg = {}) {
  const node = group({});
  const bannerTxt = clipStr(cfg.banner || '保障配置实战拆解', 14);
  const screenTitle = clipStr(cfg.screen_title || '关键两步怎么选？', 14);
  const opt1 = clipStr(cfg.opt1 || '① 先定底线', 10);
  const opt2 = clipStr(cfg.opt2 || '② 再看条款', 10);
  const noteTxt = clipStr(cfg.note || '具体以合同条款与核保为准', 16);
  const podiumTxt = clipStr(cfg.podium_label || '实 战', 4);

  // 1. Hall wall + ceiling lamps + wall clock
  node.appendChild(S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#f4ebd9'], [0.6, '#eadfc8'], [1, '#d7c9ad']]) }));
  [420, 1360].forEach(cx => {
    node.appendChild(glow(cx, 60, 380, 200, '#fff6da', 0.8));
    node.appendChild(roundRect(cx - 110, 18, 220, 16, 8, '#fffdf4'));
  });
  node.appendChild(S('circle', { cx: 120, cy: 330, r: 52, fill: '#ffffff', stroke: '#7d6b52', 'stroke-width': 8 }));
  node.appendChild(S('path', { d: 'M120 330 L120 298 M120 330 L146 342', stroke: '#3f3a33', 'stroke-width': 6, 'stroke-linecap': 'round' }));

  // 2. Top banner (clear of left/right HUDs, and cleanly above closeup top edge y=156)
  node.appendChild(S('path', { d: 'M510 46 L1410 46 L1410 138 Q960 154 510 138 Z', fill: grad([[0, '#cf4a39'], [1, '#a52f21']]) }));
  node.appendChild(T(bannerTxt, 960, 112, fitSize(bannerTxt, 820, 48, 28), '#ffffff', { weight: 800, letter: 4 }));

  // 3. Projection screen (y=260..660 clears HUDs in both wide and closeup views)
  const screen = group({});
  screen.appendChild(roundRect(1010, 260, 720, 400, 10, '#3d4658'));
  screen.appendChild(roundRect(1026, 276, 688, 368, 4, grad([[0, '#fdfdf8'], [1, '#ecebdf']])));
  screen.appendChild(T(screenTitle, 1370, 346, fitSize(screenTitle, 640, 48, 26), '#22345a', { weight: 800, letter: 2 }));
  screen.appendChild(roundRect(1054, 396, 290, 92, 12, '#e8f1fb', { stroke: '#3f6fa8', 'stroke-width': 4 }));
  screen.appendChild(T(opt1, 1199, 454, fitSize(opt1, 264, 36, 22), '#274c7c', { weight: 800 }));
  screen.appendChild(roundRect(1400, 396, 296, 92, 12, '#fdeeea', { stroke: '#c0392b', 'stroke-width': 4 }));
  screen.appendChild(T(opt2, 1548, 454, fitSize(opt2, 268, 36, 22), '#a52d21', { weight: 800 }));
  const box1Glow = roundRect(1054, 396, 290, 92, 12, 'none', { stroke: '#3f6fa8', 'stroke-width': 8, opacity: 0 });
  const box2Glow = roundRect(1400, 396, 296, 92, 12, 'none', { stroke: '#c0392b', 'stroke-width': 8, opacity: 0 });
  screen.appendChild(box1Glow); screen.appendChild(box2Glow);
  const noteHl = roundRect(1130, 546, 480, 54, 12, '#ffe58a', { opacity: 0 });
  screen.appendChild(noteHl);
  screen.appendChild(T(noteTxt, 1370, 583, fitSize(noteTxt, 456, 32, 20), '#4a5568', { weight: 700 }));
  node.appendChild(screen);

  // 4. Presenter + podium
  const teacher = person2({
    x: 620, y: 742, s: 1.5, dir: 1, anchor: 'hip',
    hair: '#2e2a33', hairStyle: 'pony', shirt: '#3a5680', pants: '#2f3a52',
    showLegs: false, armF: [22, 22], armB: [14, 12], smile: 1,
  });
  node.appendChild(teacher.node);
  const podium = group({});
  podium.appendChild(roundRect(340, 552, 600, 44, 10, grad([[0, '#b4895d'], [1, '#8a6541']])));
  podium.appendChild(roundRect(372, 592, 536, 330, 6, grad([[0, '#8a6541'], [1, '#654628']])));
  podium.appendChild(S('circle', { cx: 640, cy: 740, r: 62, fill: '#f4ecdb', opacity: 0.14 }));
  podium.appendChild(T(podiumTxt, 640, 756, 42, '#f4ecdb', { weight: 800, letter: 4, opacity: 0.92 }));
  podium.appendChild(S('path', { d: 'M700 552 Q700 500 742 494', stroke: '#3a3f4d', 'stroke-width': 8, fill: 'none', 'stroke-linecap': 'round' }));
  podium.appendChild(S('circle', { cx: 748, cy: 493, r: 12, fill: '#3a3f4d' }));
  node.appendChild(podium);

  // 5. Two-row audience silhouettes + raised hand
  const farRow = [
    { x: 220, cy: 790, r: 52, hair: '#3a3540', coat: '#5a6f8a', hairStyle: 'round' },
    { x: 1040, cy: 800, r: 50, hair: '#4a3f36', coat: '#7a6a58', hairStyle: 'bun' },
    { x: 1226, cy: 794, r: 54, hair: '#2f2c35', coat: '#4f6a5a', hairStyle: 'cap', accent: '#3f5d8c' },
    { x: 1416, cy: 802, r: 50, hair: '#6a646e', coat: '#8a6f7a', hairStyle: 'scarf', accent: '#c8563f' },
    { x: 1604, cy: 796, r: 54, hair: '#332f2a', coat: '#5b6680', hairStyle: 'pony', accent: '#e6c15a' },
    { x: 1790, cy: 800, r: 52, hair: '#514539', coat: '#6e7d5e', hairStyle: 'bob' },
  ];
  const farHeads = farRow.map(o => { const g = backHead(o); node.appendChild(g); return g; });

  const nearRow = [
    { x: 260, cy: 1010, r: 86, hair: '#2c2a33', coat: '#43506a', hairStyle: 'bun' },
    { x: 610, cy: 1026, r: 82, hair: '#4b3c30', coat: '#6d5c4c', hairStyle: 'pony', accent: '#e6c15a' },
    { x: 980, cy: 1018, r: 88, hair: '#5d5a66', coat: '#7a5f6d', hairStyle: 'round' },
    { x: 1330, cy: 1026, r: 84, hair: '#2f3a34', coat: '#4e6a5a', hairStyle: 'cap', accent: '#6b4f3a' },
    { x: 1680, cy: 1012, r: 86, hair: '#3a3f52', coat: '#5d6b84', hairStyle: 'scarf', accent: '#d9a03f' },
  ];
  const raiser = group({});
  raiser.appendChild(roundRect(-17, -150, 34, 168, 16, '#7a5f6d'));
  raiser.appendChild(roundRect(-12, -180, 24, 44, 10, '#e9b58d'));
  raiser.appendChild(S('circle', { cx: 0, cy: -192, r: 21, fill: '#e9b58d' }));
  node.appendChild(raiser);
  const raiserX = nearRow[2].x + 66;
  const nearHeads = nearRow.map(o => { const g = backHead(o); node.appendChild(g); return g; });

  node.appendChild(S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#1b1208', 0], [0.7, '#1b1208', 0.04], [1, '#1b1208', 0.38]], { radial: true, cx: 0.5, cy: 0.42, r: 0.8 }) }));

  return {
    node,
    update(t, local) {
      const pt = kf(local, [[0.5, 0], [1.15, 1]], easeOutCubic);
      const wag = Math.sin(local * 4.4) * 3 * (local > 1.15 ? 1 : 0);
      const talking = (local > 0.35 && local < 2.2) || (local > 3.2 && local < 6.0);
      teacher.set({
        armF: [lerp(22, 82, pt) + wag, lerp(22, 4, pt)],
        head: kf(local, [[0.3, 0], [1.1, -8], [2.4, -8], [2.9, -3]]),
        lean: 2 * pt,
        mouth: talking ? TALK[Math.floor(local * 8) % TALK.length] : 0,
        blink: blinkAt(local, 0.5),
        gaze: 0.6,
        bob: Math.sin(local * 1.6) * 1.2,
      });
      box1Glow.setAttribute('opacity', String(kf(local, [[1.3, 0], [1.55, 1], [2.1, 1], [2.4, 0.28]])));
      box2Glow.setAttribute('opacity', String(kf(local, [[2.0, 0], [2.25, 1], [2.9, 1], [3.2, 0.28]])));
      noteHl.setAttribute('opacity', String(kf(local, [[2.6, 0], [2.9, 1]]) * 0.9));
      const up = kf(local, [[3.3, 0], [3.9, 1]], easeOutBack);
      raiser.setAttribute('transform', `translate(${raiserX} 995) rotate(${lerp(0, -14, up).toFixed(1)})`);
      raiser.setAttribute('opacity', String(clamp((local - 3.15) / 0.18)));
      nearHeads.forEach((g, i) => g.setAttribute('transform', `translate(${nearRow[i].x} ${(nearRow[i].cy + Math.sin(local * 1.4 + i * 1.3) * 2.2).toFixed(1)})`));
      farHeads.forEach((g, i) => g.setAttribute('transform', `translate(${farRow[i].x} ${(farRow[i].cy + Math.sin(local * 1.2 + i * 0.9) * 1.6).toFixed(1)})`));
    }
  };
}

/* ============================================================================
 * Stage 5: money_table — 木桌三摞资金分配实景 (Physical money bundles + tags + IK hand)
 * ============================================================================ */
export function makeMoneyTable(cfg = {}) {
  const node = group({});
  const titleTxt = clipStr(cfg.table_title || '家庭预算分配方案', 14);
  const rawPiles = Array.isArray(cfg.piles) && cfg.piles.length >= 2 ? cfg.piles : [
    { label: '基础医保', amount: '打底', count: 2 },
    { label: '百万医疗', amount: '大额兜底', count: 4 },
    { label: '意外重疾', amount: '收入补偿', count: 3 },
  ];
  const piles = rawPiles.slice(0, 3);

  // Warm study wall + window + framed header plaque
  node.appendChild(S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#f4efe3'], [0.6, '#e7decb'], [1, '#d1c4aa']]) }));
  node.appendChild(glow(960, 120, 620, 260, '#fff7dc', 0.72));
  node.appendChild(roundRect(540, 146, 840, 92, 14, grad([[0, '#2c4166'], [1, '#1e2e4a']])));
  node.appendChild(T(titleTxt, 960, 208, fitSize(titleTxt, 780, 46, 26), '#f8fafc', { weight: 800, letter: 3 }));

  // Wooden tabletop
  node.appendChild(roundRect(0, 742, 1920, 340, 0, grad([[0, '#8d6643'], [0.5, '#6b4c30'], [1, '#432e1c']])));
  node.appendChild(roundRect(0, 732, 1920, 20, 0, '#b38961'));
  node.appendChild(S('rect', { x: 0, y: 752, width: 1920, height: 8, fill: '#2c1e11', opacity: 0.28 }));

  // Side-profile advisor reaching toward the highlighted stack (x=305 keeps even outstretched hand cleanly off-frame on closeup!)
  const ax = 305, ay = 945, asc = 1.48;
  const advisor = person2({
    x: ax, y: ay, s: asc, dir: 1,
    hair: '#323542', hairStyle: 'short', shirt: '#486a8c', pants: '#2f374a',
    armF: [16, 14], armB: [10, 12], smile: 1, glasses: false,
  });
  node.appendChild(advisor.node);

  // Physical money stacks + standing wooden price tags (clear above subtitle bar even in closeup)
  const xs = piles.length === 2 ? [940, 1360] : [780, 1140, 1500];
  const stackNodes = piles.map((p, idx) => {
    const cx = xs[idx];
    const cnt = Math.max(1, Math.min(5, Number(p.count) || (idx + 2)));
    const stackG = group({});
    // Shadow
    stackG.appendChild(S('ellipse', { cx: 0, cy: 0, rx: 105, ry: 16, fill: '#2a1b0e', opacity: 0.32 }));
    const bundles = [];
    for (let k = 0; k < cnt; k++) {
      const b = moneyBundle({ scale: 1.12, band: idx === 1 ? '#d9534f' : '#f0c25c' });
      stackG.appendChild(b);
      bundles.push({ node: b, y: -36 - k * 34 });
    }
    // Standing table card in front of pile
    const tagG = group({ transform: 'translate(0 30)' });
    tagG.appendChild(roundRect(-126, -14, 252, 112, 12, '#fffdf6', { stroke: idx === 1 ? '#f0c25c' : '#c9bda4', 'stroke-width': idx === 1 ? 6 : 3 }));
    const lbl = clipStr(p.label || `第${idx + 1}份`, 8);
    const amt = clipStr(p.amount || '', 8);
    tagG.appendChild(T(lbl, 0, 28, fitSize(lbl, 228, 32, 20), '#2a3347', { weight: 800 }));
    tagG.appendChild(T(amt, 0, 74, fitSize(amt, 228, 34, 20), idx === 1 ? '#c8462f' : '#2f6bb0', { weight: 800 }));
    stackG.appendChild(tagG);
    stackG.setAttribute('transform', `translate(${cx} 730)`);
    node.appendChild(stackG);
    return { cx, bundles, tagG, t0: 0.35 + idx * 0.55 };
  });

  const targetX = xs[Math.min(1, xs.length - 1)] - 110;
  const targetY = 630;
  const reachArm = handAt(targetX, targetY, ax, ay, asc, 1, false);

  return {
    node,
    update(t, local) {
      const reach = kf(local, [[0.85, 0], [1.65, 1]], easeOutCubic);
      advisor.set({
        armF: lerpArm(REST, reachArm, reach),
        head: kf(local, [[0.3, 0], [1.2, 5], [3.0, 5]]),
        lean: 2.5 * reach,
        blink: blinkAt(local, 0.8),
        gaze: 0.55,
        mouth: local > 0.6 && local < 3.4 ? TALK[Math.floor(local * 7) % TALK.length] : 0,
        bob: Math.sin(local * 1.6) * 1.2,
      });
      stackNodes.forEach((st, idx) => {
        st.bundles.forEach((b, k) => {
          const bt = st.t0 + k * 0.14;
          popIn(b.node, 0, b.y, ((k % 2 ? 1 : -1) * 1.4), 1.0, local, bt, { d: 0.32, from: 0.55, drop: 26 });
        });
        const tp = kf(local, [[st.t0, 0], [st.t0 + 0.34, 1]], easeOutBack);
        st.tagG.setAttribute('opacity', String(clamp((local - st.t0) / 0.16)));
        st.tagG.setAttribute('transform', `translate(0 ${(30 + (1 - tp) * 24).toFixed(1)}) scale(${(0.85 + 0.15 * tp).toFixed(3)})`);
      });
    }
  };
}

// Atmospheric world themes shared by object_scene and process_map (deterministic pure-time functions).
const FLAT_THEMES = {
  night_city: {
    dark: true,
    ink: '#172e42',
    textMain: '#fff9ec',
    textActive: '#ffca56',
    link: '#79b5b0',
    shadow: 'rgba(6,14,28,0.48)',
    signBg: '#172e42',
    signAccent: '#ffca56',
    signText: '#fff9ec',
  },
  warm_study: {
    dark: false,
    ink: '#183747',
    textMain: '#183747',
    textActive: '#007866',
    link: '#008875',
    shadow: '#dfd4be',
    signBg: '#183747',
    signAccent: '#ffb550',
    signText: '#fff9ec',
  },
  day_city: {
    dark: false,
    ink: '#172e42',
    textMain: '#172e42',
    textActive: '#007866',
    link: '#008875',
    shadow: '#cfdbe3',
    signBg: '#172e42',
    signAccent: '#008875',
    signText: '#fff9ec',
  },
  clinic_hall: {
    dark: false,
    ink: '#173742',
    textMain: '#173742',
    textActive: '#007866',
    link: '#176c70',
    shadow: '#cde0da',
    signBg: '#176c70',
    signAccent: '#ffca56',
    signText: '#fff9ec',
  },
  studio_blue: {
    dark: true,
    ink: '#172e42',
    textMain: '#f8fafc',
    textActive: '#ffca56',
    link: '#79b5b0',
    shadow: 'rgba(5,12,24,0.52)',
    signBg: '#102235',
    signAccent: '#ffca56',
    signText: '#fff9ec',
  },
};

function buildFlatBackdrop(themeKey, title, brandPalette = null) {
  const key = Object.hasOwn(FLAT_THEMES, themeKey) ? themeKey : 'warm_study';
  const baseTheme = FLAT_THEMES[key];
  const bp = brandPalette && brandPalette.primary ? brandPalette : null;
  const theme = bp
    ? {
        dark: Boolean(bp.dark),
        ink: bp.ink || baseTheme.ink,
        textMain: bp.dark ? '#fff8f5' : (bp.ink || '#2d1816'),
        textActive: bp.primary,
        link: bp.primary,
        shadow: bp.dark ? 'rgba(12,6,8,0.52)' : (bp.gridLine || '#e5c2ba'),
        signBg: bp.primary,
        signAccent: bp.accentLight || '#ffd166',
        signText: '#ffffff',
      }
    : baseTheme;
  const node = group({});
  const anims = [];

  if (bp) {
    // Custom brand-color atmospheric studio (e.g. editorial crimson / royal blue / forest green)
    node.append(
      S('rect', {
        x: 0, y: 0, width: 1920, height: 1080,
        fill: grad([[0, bp.bgTop || '#fdf4f2'], [0.65, bp.bgMid || '#f7e1dc'], [1, bp.bgBot || '#ecd0c9']]),
      }),
      glow(320, 180, 440, 300, bp.primary, bp.dark ? 0.24 : 0.12),
      glow(1580, 220, 380, 240, bp.accentLight || bp.primary, bp.dark ? 0.18 : 0.10),
    );
    for (let i = 0; i < 18; i++) {
      node.append(S('path', {
        d: `M 0 ${70 + i * 44} H 1920`,
        stroke: bp.gridLine || bp.primary,
        opacity: bp.dark ? 0.16 : 0.32,
      }));
    }
    node.append(
      S('rect', {
        x: 0, y: 825, width: 1920, height: 255,
        fill: grad([[0, bp.deskTop || '#d48d81'], [1, bp.deskBot || '#b5685b']]),
      }),
      S('rect', { x: 0, y: 818, width: 1920, height: 10, fill: bp.primary, opacity: 0.85 }),
    );
  } else if (key === 'night_city') {
    node.append(S('rect', {
      x: 0, y: 0, width: 1920, height: 1080,
      fill: grad([[0, '#101b38'], [0.60, '#445786'], [0.88, '#e8a87e'], [1, '#102235']]),
    }));
    const stars = [];
    for (let i = 0; i < 42; i++) {
      const st = S('circle', {
        cx: (i * 257 + 70) % 1840 + 40,
        cy: 36 + (i * 139) % 340,
        r: 1.8 + (i % 3) * 0.9,
        fill: '#fff9ec',
        opacity: 0.75,
      });
      node.append(st);
      stars.push({ el: st, ph: i * 0.73 });
    }
    anims.push((local) => {
      for (const s of stars) s.el.setAttribute('opacity', (0.35 + 0.6 * (0.5 + 0.5 * Math.sin(local * 2.6 + s.ph))).toFixed(2));
    });
    node.append(
      S('circle', { cx: 1650, cy: 220, r: 96, fill: '#fff9ec', opacity: 0.11 }),
      S('circle', { cx: 1650, cy: 220, r: 62, fill: '#fff9ec', opacity: 0.92 }),
    );
    // Layered twilight city skyline with warm lit windows
    for (let layer = 0; layer < 2; layer++) {
      const col = layer ? '#172e42' : '#2e4369';
      for (let i = 0; i < 19; i++) {
        const bx = i * 112 - 20;
        const bh = 150 + ((i * 77 + layer * 43) % 210) - layer * 72;
        const by = 785 - bh;
        node.append(S('rect', { x: bx, y: by, width: 106, height: bh + 95, fill: col }));
        for (let wy = by + 22; wy < 760; wy += 42) {
          for (let wx = 0; wx < 3; wx++) {
            node.append(S('rect', {
              x: bx + 16 + wx * 28, y: wy, width: 14, height: 20, rx: 2,
              fill: (i + wx + Math.floor(wy / 42)) % 5 === 0 ? '#f4d79c' : '#3a5778',
              opacity: layer ? 0.85 : 0.55,
            }));
          }
        }
      }
    }
    // Platform & glowing rail accent
    node.append(
      S('rect', { x: 0, y: 800, width: 1920, height: 280, fill: '#102235' }),
      S('rect', { x: 0, y: 812, width: 1920, height: 10, fill: '#79b5b0', opacity: 0.75 }),
      S('rect', { x: 0, y: 842, width: 1920, height: 6, fill: '#426483', opacity: 0.6 }),
    );
    for (let i = 0; i < 28; i++) {
      node.append(S('rect', { x: i * 72 + 12, y: 822, width: 36, height: 20, rx: 3, fill: '#2a4460', opacity: 0.7 }));
    }
  } else if (key === 'day_city') {
    node.append(
      S('rect', { x: 0, y: 0, width: 1920, height: 820, fill: grad([[0, '#b5d8f4'], [0.62, '#dcedfa'], [1, '#f4efe3']]) }),
      glow(1580, 140, 360, 260, '#fff7d6', 0.75),
    );
    const clouds = [[280, 175, 1.0], [1080, 130, 0.75], [1560, 210, 0.88]].map(([cx, cy, sc]) => {
      const cl = group({ transform: `translate(${cx} ${cy}) scale(${sc})` }, [
        S('ellipse', { cx: 0, cy: 0, rx: 104, ry: 30, fill: '#ffffff', opacity: 0.86 }),
        S('ellipse', { cx: -46, cy: -16, rx: 48, ry: 28, fill: '#ffffff', opacity: 0.9 }),
        S('ellipse', { cx: 28, cy: -20, rx: 56, ry: 34, fill: '#ffffff', opacity: 0.92 }),
      ]);
      node.append(cl);
      return { cl, cx, cy, sc };
    });
    anims.push((local) => {
      clouds.forEach((c, idx) => c.cl.setAttribute('transform', `translate(${(c.cx + local * (7 + idx * 3)).toFixed(1)} ${c.cy}) scale(${c.sc})`));
    });
    for (let i = 0; i < 16; i++) {
      const bx = i * 130 - 20;
      const bh = 140 + (i * 67) % 190;
      node.append(S('rect', { x: bx, y: 790 - bh, width: 112, height: bh + 40, rx: 4, fill: i % 2 ? '#c5d7e6' : '#b2c8dc', opacity: 0.75 }));
    }
    node.append(
      S('rect', { x: 0, y: 790, width: 1920, height: 290, fill: grad([[0, '#ebe2cf'], [1, '#d7cbb4']]) }),
      S('rect', { x: 0, y: 790, width: 1920, height: 10, fill: '#008875', opacity: 0.45 }),
    );
  } else if (key === 'clinic_hall') {
    node.append(
      S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#eff8f6'], [0.68, '#e2f1ed'], [1, '#cde3dd']]) }),
      glow(960, 120, 620, 220, '#ffffff', 0.85),
    );
    for (let i = 0; i < 4; i++) {
      node.append(roundRect(140 + i * 440, 260, 320, 420, 14, '#ffffff', { opacity: 0.42, stroke: '#b5d6ce', 'stroke-width': 3 }));
    }
    node.append(
      S('rect', { x: 0, y: 805, width: 1920, height: 275, fill: grad([[0, '#d8ebe5'], [1, '#bed9d2']]) }),
      S('rect', { x: 0, y: 805, width: 1920, height: 8, fill: '#176c70', opacity: 0.55 }),
    );
  } else if (key === 'studio_blue') {
    node.append(
      S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#101d32'], [0.55, '#1b3152'], [1, '#0e192b']]) }),
      S('path', { d: 'M 420 0 L 1500 0 L 1780 860 L 140 860 Z', fill: grad([[0, '#79b5b0', 0.16], [1, '#79b5b0', 0]]) }),
    );
    for (let i = 0; i < 14; i++) {
      node.append(S('path', { d: `M 0 ${90 + i * 68} H 1920`, stroke: '#325175', opacity: 0.25 }));
    }
    node.append(
      S('rect', { x: 0, y: 815, width: 1920, height: 265, fill: '#0b1424' }),
      S('rect', { x: 0, y: 815, width: 1920, height: 6, fill: '#ffca56', opacity: 0.65 }),
    );
  } else {
    // warm_study (default enhanced warm desk & study lamp atmosphere)
    node.append(
      S('rect', { x: 0, y: 0, width: 1920, height: 1080, fill: grad([[0, '#fdf8ec'], [0.68, '#f4ead4'], [1, '#e6d8bc']]) }),
      glow(320, 180, 420, 280, '#fff2c2', 0.7),
    );
    for (let i = 0; i < 18; i++) {
      node.append(S('path', { d: `M 0 ${70 + i * 44} H 1920`, stroke: '#e6d9be', opacity: 0.55 }));
    }
    node.append(
      S('rect', { x: 0, y: 825, width: 1920, height: 255, fill: grad([[0, '#d7c3a1'], [1, '#bfa680']]) }),
      S('rect', { x: 0, y: 820, width: 1920, height: 10, fill: '#8b6a46', opacity: 0.55 }),
    );
  }

  // Overhead documentary hanging signplate (centered cleanly between left & right HUDs)
  const cleanTitle = clipStr(title || '核心拆解', 22);
  if (cleanTitle) {
    const signW = Math.min(920, Math.max(540, cleanTitle.length * 52 + 120));
    const sx = 960 - signW / 2;
    const sy = 136;
    const sh = 92;
    for (const dir of [-1, 1]) {
      node.append(S('line', {
        x1: 960 + dir * signW * 0.36, y1: 0,
        x2: 960 + dir * signW * 0.36, y2: sy + 6,
        stroke: theme.dark ? '#0b1626' : '#64748b', 'stroke-width': 8, 'stroke-linecap': 'round',
      }));
    }
    node.append(
      roundRect(sx + 8, sy + 10, signW, sh, 14, theme.dark ? 'rgba(4,10,20,0.45)' : 'rgba(24,55,71,0.18)'),
      roundRect(sx, sy, signW, sh, 14, theme.signBg),
      roundRect(sx, sy + sh - 10, signW, 10, 4, theme.signAccent),
      T(cleanTitle, 960, sy + 52, fitSize(cleanTitle, signW - 64, 46, 26), theme.signText, { weight: 800, letter: 1 }),
    );
  }

  return {
    node,
    theme,
    dark: theme.dark,
    update(local) {
      for (const fn of anims) fn(local);
    },
  };
}

// High-craft side-profile documentary flat actor (inspired by steady/main.js).
function buildFlatActor(actorCfg, dark) {
  if (!actorCfg || typeof actorCfg !== 'object') return null;
  const side = actorCfg.side === 'right' ? 'right' : 'left';
  const dir = side === 'left' ? 1 : -1;
  const coatMap = {
    gold: ['#ffca56', '#df992e'],
    teal: ['#008875', '#006356'],
    coral: ['#e46447', '#ba482f'],
    white: ['#fff9ec', '#d7cdba'],
    sky: ['#69b3d1', '#4589a8'],
  };
  const [coat, sleeve] = coatMap[actorCfg.coat] || coatMap.gold;
  const mood = actorCfg.mood || 'talk';
  const x = side === 'left' ? 196 : 1724;
  const y = 874;
  const scale = 1.62;
  const rootG = group({ transform: `translate(${x} ${y}) scale(${(dir * scale).toFixed(2)} ${scale.toFixed(2)})` });

  // Ground shadow + legs + shoes
  rootG.append(
    S('ellipse', { cx: 0, cy: 2, rx: 56, ry: 9, fill: dark ? 'rgba(5,12,24,0.48)' : 'rgba(24,55,71,0.18)' }),
    S('line', { x1: -10, y1: -112, x2: -15, y2: -10, stroke: '#102235', 'stroke-width': 20, 'stroke-linecap': 'round' }),
    S('line', { x1: 10, y1: -112, x2: 15, y2: -10, stroke: '#172e42', 'stroke-width': 20, 'stroke-linecap': 'round' }),
    roundRect(-26, -12, 36, 12, 6, '#102235'),
    roundRect(4, -12, 36, 12, 6, '#102235'),
  );

  // Upper body + animated head + gesturing arm
  const torso = group({ transform: 'translate(0 -111)' });
  torso.append(
    roundRect(-13, -115, 24, 37, 6, '#efae83'),
    S('path', { d: 'M-31 5 L-28 -77 Q-26 -96 -8 -96 L12 -94 Q28 -90 28 -66 L36 6 Z', fill: coat }),
  );
  const head = group({ transform: 'translate(0 -113)' });
  head.append(
    S('ellipse', { cx: 0, cy: -18, rx: 27, ry: 34, fill: '#efae83' }),
    S('path', { d: 'M22 -27 L33 -13 L23 -11 Z', fill: '#efae83' }),
    S('ellipse', { cx: -5, cy: -28, rx: 30, ry: 29, fill: '#102235' }),
    S('path', { d: 'M-30 -30 Q-32 -62 6 -58 Q30 -57 33 -35 Q9 -40 -3 -14 L-14 2 L-27 -4 Z', fill: '#102235' }),
  );
  if (actorCfg.coat === 'gold') {
    head.append(S('ellipse', { cx: -33, cy: -47, rx: 16, ry: 17, fill: '#172e42' }));
  }
  const eye = S('ellipse', { cx: 19, cy: -20, rx: 2.5, ry: 3.1, fill: '#102235' });
  const mouth = S('ellipse', { cx: 22, cy: -5, rx: 3.2, ry: 1.5, fill: '#bc5643' });
  head.append(
    S('ellipse', { cx: -4, cy: -14, rx: 6, ry: 8, fill: '#efae83' }),
    eye,
    S('line', { x1: 16, y1: -29, x2: 22, y2: -28, stroke: '#102235', 'stroke-width': 2.2, 'stroke-linecap': 'round' }),
    mouth,
  );
  torso.append(head);

  const upperArm = S('line', { x1: -9, y1: -74, x2: 22, y2: -32, stroke: sleeve, 'stroke-width': 22, 'stroke-linecap': 'round' });
  const foreArm = S('line', { x1: 22, y1: -32, x2: 56, y2: -18, stroke: sleeve, 'stroke-width': 18, 'stroke-linecap': 'round' });
  const hand = S('circle', { cx: 56, cy: -18, r: 10, fill: '#efae83' });
  torso.append(upperArm, foreArm, hand);
  rootG.append(torso);

  return {
    node: rootG,
    side,
    update(t, local) {
      const enter = easeOutCubic(clamp(local / 0.45));
      const baseReach = mood === 'point' ? 0.85 : mood === 'think' ? 0.25 : mood === 'nod' ? 0.45 : 0.55;
      const reach = clamp(baseReach + 0.22 * Math.sin(local * 2.8) * enter, 0.1, 1);
      const tiltDeg = (mood === 'nod' ? 2.5 * Math.sin(local * 4.2) : 0.9 * Math.sin(local * 2.4));
      const headDeg = (-9 * reach + 2.2 * Math.sin(local * 3.1));
      torso.setAttribute('transform', `translate(0 -111) rotate(${tiltDeg.toFixed(2)})`);
      head.setAttribute('transform', `translate(0 -113) rotate(${headDeg.toFixed(2)})`);
      const ax = 12 + 21 * reach, ay = -28 - 10 * reach;
      const ux = 34 + 43 * reach, uy = 5 - 50 * reach;
      upperArm.setAttribute('x2', ax.toFixed(1));
      upperArm.setAttribute('y2', ay.toFixed(1));
      foreArm.setAttribute('x1', ax.toFixed(1));
      foreArm.setAttribute('y1', ay.toFixed(1));
      foreArm.setAttribute('x2', ux.toFixed(1));
      foreArm.setAttribute('y2', uy.toFixed(1));
      hand.setAttribute('cx', ux.toFixed(1));
      hand.setAttribute('cy', uy.toFixed(1));
      eye.setAttribute('ry', (t % 3.1 < 0.13) ? '0.45' : '3.1');
      mouth.setAttribute('ry', mood === 'think' ? '1.2' : (1.5 + 1.8 * Math.abs(Math.sin(local * 7.2))).toFixed(2));
      rootG.setAttribute('opacity', enter.toFixed(3));
    },
  };
}

// Structured high-craft native props: meter (10-window illuminated gauge), ticket (notched voucher), bin (coin-drop tray).
function buildStructuredProp(item, size, dark, palette) {
  const kind = item.kind || 'drawn';
  const toneCol = palette[item.tone] || (kind === 'ticket' ? palette.teal : palette.gold);
  const propG = group({});
  const updateFns = [];

  if (kind === 'meter') {
    const w = Math.max(300, Math.min(460, size * 1.28));
    const h = 216;
    const total = Math.max(2, Math.min(10, Number(item.total) || 10));
    const filled = Math.max(0, Math.min(total, Number(item.filled) || 0));
    propG.append(
      roundRect(-w / 2 + 10, -h / 2 + 12, w, h, 22, 'rgba(8,18,34,0.34)'),
      roundRect(-w / 2, -h / 2, w, h, 22, '#172e42'),
      roundRect(-w / 2 + 14, -h / 2 + 14, w - 28, h - 28, 14, '#102235'),
    );
    const headerTxt = clipStr(item.unit_text || `${filled}/${total}`, 14);
    propG.append(T(headerTxt, 0, -h / 2 + 54, fitSize(headerTxt, w - 56, 30, 18), '#ffca56', { weight: 800 }));
    const padX = 28;
    const gap = 8;
    const cellW = (w - padX * 2 - gap * (total - 1)) / total;
    const cellH = 74;
    const cellY = -22;
    const cells = [];
    for (let c = 0; c < total; c++) {
      const cx = -w / 2 + padX + c * (cellW + gap);
      const cellBg = roundRect(cx, cellY, cellW, cellH, 7, '#2c4663', { stroke: '#172e42', 'stroke-width': 2 });
      propG.append(cellBg);
      cells.push(cellBg);
    }
    if (item.caption) {
      const capTxt = clipStr(item.caption, 14);
      propG.append(T(capTxt, 0, h / 2 - 26, fitSize(capTxt, w - 52, 22, 16), '#c2dcd5', { weight: 700 }));
    }
    updateFns.push((age) => {
      const prog = easeOutCubic(clamp(age / 0.85));
      const litCount = Math.round(filled * prog);
      cells.forEach((el, idx) => {
        el.setAttribute('fill', idx < litCount ? toneCol : '#2c4663');
      });
    });
    return { node: propG, halfH: h / 2, update: (age) => updateFns.forEach(fn => fn(age)) };
  }

  if (kind === 'ticket') {
    const w = Math.max(280, Math.min(390, size * 1.12));
    const h = 236;
    const notchCol = dark ? '#102235' : '#dfd4be';
    propG.append(
      roundRect(-w / 2 + 9, -h / 2 + 12, w, h, 16, 'rgba(8,18,34,0.32)'),
      roundRect(-w / 2, -h / 2, w, h, 16, '#fff9ec', { stroke: '#172e42', 'stroke-width': 4 }),
      roundRect(-w / 2 + 4, -h / 2 + 4, w - 8, 22, 10, toneCol),
      S('circle', { cx: -w / 2, cy: 18, r: 16, fill: notchCol }),
      S('circle', { cx: w / 2, cy: 18, r: 16, fill: notchCol }),
    );
    for (let dx = -w / 2 + 26; dx < w / 2 - 24; dx += 18) {
      propG.append(S('rect', { x: dx, y: 16, width: 10, height: 4, rx: 2, fill: '#94b8b2' }));
    }
    const headTxt = clipStr(item.head || item.label, 14);
    const valTxt = clipStr(item.value || '', 14);
    propG.append(
      T(headTxt, 0, -34, fitSize(headTxt, w - 44, 30, 19), '#172e42', { weight: 800 }),
      T(valTxt, 0, 68, fitSize(valTxt, w - 44, 36, 22), toneCol === palette.gold ? '#ba4e28' : toneCol, { weight: 800 }),
    );
    if (item.foot) {
      const footTxt = clipStr(item.foot, 14);
      propG.append(T(footTxt, 0, h / 2 - 14, fitSize(footTxt, w - 40, 19, 15), '#526b82', { weight: 700 }));
    }
    return { node: propG, halfH: h / 2, update: () => {} };
  }

  if (kind === 'bin') {
    const w = Math.max(250, Math.min(340, size * 1.02));
    const h = 152;
    const coinG = group({ transform: 'translate(0 -116)' });
    coinG.append(
      S('circle', { cx: 0, cy: 0, r: 30, fill: '#ffca56', stroke: '#172e42', 'stroke-width': 4 }),
      T('¥', 0, 11, 34, '#172e42', { weight: 800 }),
    );
    propG.append(
      coinG,
      roundRect(-w / 2 + 8, -28 + 10, w, h, 16, 'rgba(8,18,34,0.34)'),
      roundRect(-w / 2, -28, w, h, 16, toneCol === palette.white ? palette.teal : toneCol),
      roundRect(-w / 2 - 10, -40, w + 20, 26, 10, '#ffca56', { stroke: '#172e42', 'stroke-width': 3 }),
      roundRect(-64, -18, 128, 12, 6, '#102235'),
    );
    const tagTxt = clipStr(item.tag || item.label, 10);
    propG.append(T(tagTxt, 0, 48, fitSize(tagTxt, w - 36, 34, 20), '#fff9ec', { weight: 800 }));
    if (item.value) {
      const valTxt = clipStr(item.value, 12);
      propG.append(T(valTxt, 0, 92, fitSize(valTxt, w - 36, 24, 17), '#ffca56', { weight: 800 }));
    }
    updateFns.push((age) => {
      const drop = easeOutCubic(clamp(age / 0.65));
      const cy = -130 + 108 * drop;
      const op = age < 0 ? 0 : (drop > 0.85 ? clamp((1 - drop) / 0.15) : 1);
      coinG.setAttribute('transform', `translate(0 ${cy.toFixed(1)})`);
      coinG.setAttribute('opacity', op.toFixed(3));
    });
    return { node: propG, halfH: h / 2 + 34, update: (age) => updateFns.forEach(fn => fn(age)) };
  }

  return null;
}

// Each anchor is local to this scene. Recompute state from t so parallel renders can seek.
function makeProcessMap({ title, mode, items, backdrop, _planTheme, _brandPalette }) {
  const bg = buildFlatBackdrop(backdrop || _planTheme || 'warm_study', title, _brandPalette);
  const ink = (_brandPalette && _brandPalette.ink) || '#183747';
  const teal = (_brandPalette && _brandPalette.primary) || '#007866';
  const gold = (_brandPalette && _brandPalette.accentLight) || '#ffb550';
  const node = group();
  const split = mode === 'compare', stack = mode === 'steps';
  node.append(bg.node);
  const stride = 1560 / items.length;
  const cells = items.map(({ label, at }, i) => {
    const x = stack ? 960 : 180 + stride * (i + 0.5);
    const y = stack ? 574 + (i - (items.length - 1) / 2) * 124 : 548;
    const w = stack ? 1080 : stride - 56, h = stack ? 100 : split ? 286 : 168;
    const cell = group();
    const accent = split && i === 1 ? '#ba4e28' : teal;
    const bgRect = roundRect(-w / 2, -h / 2, w, h, 26, '#fffdf7', { stroke: ink, 'stroke-width': 4 });
    const word = T(label, stack ? 44 : 0, 18, fitSize(label, w - (stack ? 190 : 36), split ? 64 : 50), ink);
    cell.append(roundRect(-w / 2 + 8, -h / 2 + 10, w, h, 26, bg.dark ? 'rgba(4,10,20,0.48)' : ink), bgRect, word);
    if (stack) {
      cell.append(S('circle', { cx: -452, cy: 0, r: 34, fill: gold }), T(String(i + 1), -452, 14, 40, ink));
    } else if (mode === 'timeline') {
      cell.append(S('circle', { cx: 0, cy: 162, r: 18, fill: accent, stroke: bg.dark ? '#fff9ec' : ink, 'stroke-width': 3 }));
    } else if (mode === 'cause' && i) {
      cell.append(S('path', { d: 'M ' + (-w / 2 - 43) + ' -20 l 28 20 l -28 20', fill: 'none', stroke: bg.dark ? '#ffca56' : ink, 'stroke-width': 9, 'stroke-linecap': 'round' }));
    }
    const line = mode === 'timeline' && i ? S('path', {
      d: 'M ' + (x - stride) + ' 710 h ' + stride, stroke: bg.dark ? '#79b5b0' : teal, 'stroke-width': 7, 'stroke-dasharray': stride,
    }) : null;
    if (line) node.append(line);
    node.append(cell);
    return { cell, bg: bgRect, word, x, y, at, accent, line };
  });
  if (split) node.append(T('／', 960, 568, 68, bg.dark ? '#ffca56' : ink));
  return { node, update(t, local) {
    bg.update(local);
    cells.forEach(({ cell, bg: bgRect, word, x, y, at, accent, line }, i) => {
      const k = easeOutCubic(clamp((local - at) / 0.34));
      const active = local >= at && (!cells[i + 1] || local < cells[i + 1].at);
      cell.setAttribute('opacity', k);
      cell.setAttribute('transform', 'translate(' + x + ' ' + (y + 36 * (1 - k)) + ')');
      bgRect.setAttribute('fill', active ? accent : '#fffdf7');
      word.setAttribute('fill', active ? '#ffffff' : ink);
      if (line) line.setAttribute('stroke-dashoffset', stride * (1 - k));
    });
  } };
}

// Model-authored vector shapes + structured documentary props, never HTML, CSS, URLs or executable code.
function makeObjectScene({ title, items, backdrop, actor, _planTheme, _brandPalette }) {
  const palette = {
    ink: (_brandPalette && _brandPalette.ink) || '#183747',
    teal: (_brandPalette && _brandPalette.primary) || '#008875',
    gold: (_brandPalette && _brandPalette.accentLight) || '#ffc35b',
    coral: (_brandPalette && _brandPalette.primaryDark) || '#e46447',
    white: '#ffffff',
    sky: '#90c9dc',
  };
  const bg = buildFlatBackdrop(backdrop || _planTheme || 'warm_study', title, _brandPalette);
  const node = group();
  node.append(bg.node);

  const actorObj = buildFlatActor(actor, bg.dark);
  const spanLeft = actorObj && actorObj.side === 'left' ? 320 : 130;
  const spanWidth = actorObj ? 1460 : 1660;
  const stride = spanWidth / items.length;
  const boxes = items.map((o, i) => o.position || [spanLeft + stride * (i + 0.5), 552, Math.min(410, stride - 74)]);

  const links = [];
  items.forEach(({ link_to, at }, i) => {
    if (!link_to) return;
    const [x, y, w] = boxes[i], [u, v, h] = boxes[link_to - 1];
    const gap = Math.hypot(u - x, v - y);
    const line = S('line', {
      x1: 0, y1: 0, x2: Math.max(10, gap - (w + h) / 2), y2: 0,
      stroke: bg.theme.link, 'stroke-width': 7, 'stroke-linecap': 'round',
      pathLength: 1, 'stroke-dasharray': '1 1',
      transform: 'translate(' + x + ' ' + y + ') rotate(' + Math.atan2(v - y, u - x) * 180 / Math.PI + ') translate(' + w / 2 + ' 0)',
    });
    node.append(line);
    links.push({ line, start: Math.max(at, items[link_to - 1].at) });
  });

  const objects = items.map((item, i) => {
    const { label, at, motion, layers, track, parts, position, badge } = item;
    const kind = item.kind || 'drawn';
    const [x, y, size] = boxes[i];
    const frame = group({ transform: 'translate(' + x + ' ' + y + ')' });
    const sprite = group();
    let glyph = null;
    let structured = null;
    let shadowY = size / 2 + 16;

    if (kind !== 'drawn') {
      structured = buildStructuredProp(item, size, bg.dark, palette);
      if (structured) {
        sprite.append(structured.node);
        shadowY = structured.halfH + 18;
      }
    } else {
      // On dark backdrops, mount the 100x100 vector illustration on a crisp stage plaque so ink strokes stay razor-sharp.
      if (bg.dark) {
        const cardW = size + 36, cardH = size + 36;
        sprite.append(
          roundRect(-cardW / 2 + 8, -cardH / 2 + 10, cardW, cardH, 24, 'rgba(4,10,20,0.44)'),
          roundRect(-cardW / 2, -cardH / 2, cardW, cardH, 24, '#fff9ec', { stroke: '#79b5b0', 'stroke-width': 3 }),
          roundRect(-cardW / 2 + 24, -cardH / 2, cardW - 48, 8, 4, '#ffca56'),
        );
        shadowY = cardH / 2 + 18;
      }
      glyph = group({ transform: 'scale(' + size / 100 + ') translate(-50 -50)' });
      for (const [color, d] of (layers || [])) {
        glyph.append(S('path', {
          d, fill: palette[color], stroke: palette.ink,
          'stroke-width': 1.15, 'stroke-linejoin': 'round', 'stroke-linecap': 'round',
        }));
      }
      sprite.append(glyph);
    }

    if (badge && String(badge).trim()) {
      const bTxt = clipStr(badge, 12);
      const bW = Math.max(96, Math.min(220, bTxt.length * 24 + 34));
      const bx = Math.min(size / 2 + 14, 170) - bW / 2;
      const by = -(shadowY - 8);
      sprite.append(
        roundRect(bx - bW / 2 + 4, by - 22 + 5, bW, 44, 22, 'rgba(8,18,34,0.34)'),
        roundRect(bx - bW / 2, by - 22, bW, 44, 22, '#ffca56', { stroke: '#172e42', 'stroke-width': 3 }),
        T(bTxt, bx, by + 9, fitSize(bTxt, bW - 22, 24, 16), '#172e42', { weight: 800 }),
      );
    }

    const capY = position ? shadowY + 46 : Math.min(292, shadowY + 54);
    const capSize = fitSize(label, position ? size + 40 : stride - 28, 44, 22);
    const caption = T(label, 0, capY, capSize, bg.theme.textMain, { weight: 800 });
    frame.append(S('ellipse', { cx: 0, cy: shadowY, rx: size * 0.42, ry: 12, fill: bg.theme.shadow }), sprite);
    if (bg.dark) {
      const capW = Math.min(position ? size + 64 : stride - 16, Math.max(180, String(label || '').length * capSize * 1.05 + 48));
      frame.append(roundRect(-capW / 2, capY - capSize * 0.92, capW, capSize * 1.38, 16, 'rgba(10,22,38,0.78)'));
    }
    frame.append(caption);
    node.append(frame);
    const moves = kind === 'drawn'
      ? (track ? [{ layers: [(layers || []).length], pivot: [50, 50], track }] : (parts || []))
      : [];
    return { frame, sprite, caption, motion, at, glyph, moves, structured };
  });

  if (actorObj) node.append(actorObj.node);

  return { node, update(t, local) {
    bg.update(local);
    if (actorObj) actorObj.update(t, local);
    for (const { line, start } of links) line.setAttribute('stroke-dashoffset', 1 - clamp((local - start) / 0.6));
    objects.forEach(({ frame, sprite, caption, motion, at, glyph, moves, structured }, i) => {
      const age = local - at, reveal = easeOutCubic(clamp(age / 0.52));
      if (structured) structured.update(age);
      if (glyph) {
        for (const { layers, pivot, track } of moves) {
          const ms = Math.max(0, age * 1000);
          let k = 1;
          while (k < track.length - 1 && track[k][0] < ms) k++;
          const a = track[k - 1], b = track[k];
          const u = clamp((ms - a[0]) / (b[0] - a[0]));
          const tween = j => a[j] + (b[j] - a[j]) * u * u * (3 - 2 * u);
          const transform = 'translate(' + tween(1) + ' ' + tween(2) + ') rotate(' + tween(3) + ' ' + pivot.join(' ') + ')';
          for (const id of layers) {
            if (glyph.children[id - 1]) glyph.children[id - 1].setAttribute('transform', transform);
          }
        }
      }
      const active = !objects[i + 1] || local < objects[i + 1].at;
      const wave = active ? Math.sin(age * 4) : 0;
      const dx = motion === 'slide' ? (reveal - 1) * 128 : 0;
      const dy = motion === 'rise' ? (1 - reveal) * 110 : -4 * wave;
      const rotate = motion === 'swing' ? wave * 6 : 0;
      const scale = 0.79 + 0.21 * reveal + (motion === 'pulse' ? wave * 0.048 : 0);
      frame.setAttribute('opacity', reveal);
      caption.setAttribute('fill', active ? bg.theme.textActive : bg.theme.textMain);
      sprite.setAttribute('transform', 'translate(' + dx + ' ' + dy + ') rotate(' + rotate + ') scale(' + scale + ')');
    });
  } };
}

export const STAGE_MAKERS = {
  object_scene: makeObjectScene,
  process_map: makeProcessMap,
  service_window: makeServiceWindow,
  night_desk: makeNightDesk,
  notice_board: makeNoticeBoard,
  lecture_hall: makeLectureHall,
  money_table: makeMoneyTable,
};
