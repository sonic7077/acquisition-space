// ui.js — HUD / 字幕 / 手机面板 / 对话气泡
import { S, C, text, roundRect, group, shade, clamp, lerp, easeOutCubic, easeOutBack, prog } from './lib.js';

export const FONT = '"PingFang SC","Hiragino Sans GB","Noto Sans SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif';

/** 左上角数据 HUD */
export function makeHUD() {
  const g = group({ transform: 'translate(36 30)' });
  g.appendChild(roundRect(0, 0, 208, 96, 8, 'rgba(12,14,20,0.74)'));
  const items = [
    { label: '睡眠', value: '1 分钟', color: '#ffd166', y: 36 },
    { label: '多醒着', value: '0 小时', color: '#ffffff', y: 76 }
  ];
  const vals = [];
  items.forEach(it => {
    g.appendChild(text(it.label, { x: 20, y: it.y, size: 21, fill: '#9aa3b5', weight: 500, anchor: 'start' }));
    const v = text(it.value, { x: 108, y: it.y, size: 25, fill: it.color, weight: 800, anchor: 'start', letter: 1 });
    vals.push(v);
    g.appendChild(v);
  });
  return { node: g, set(v1, v2) { vals[0].textContent = v1; vals[1].textContent = v2; } };
}

/** 右上角数字钟 */
export function makeClock() {
  const g = group({ transform: 'translate(1682 30)' });
  g.appendChild(roundRect(0, 0, 202, 72, 10, 'rgba(12,12,16,0.82)'));
  g.appendChild(roundRect(4, 4, 194, 64, 8, 'rgba(0,0,0,0.35)'));
  const t = text('23:00', {
    x: 101, y: 46, size: 40, fill: '#d0654d', weight: 700, letter: 8,
    family: '"SF Mono",Menlo,"Courier New",monospace'
  });
  g.appendChild(t);
  return { node: g, set(s) { t.textContent = s; } };
}

/** 底部字幕：深色半透明圆角底条 + 白字（宽度按实测文字长度 ± 左右留白）
 *  超长句（实测 > MAXW，80 集 44 字长句踩过）自动缩字号 + 收窄底条，保证整句留在画面内不被裁 */
export function makeSubtitle() {
  const g = group({ transform: 'translate(960 1002)' });
  const bar = roundRect(-10, -54, 20, 78, 18, 'rgba(11,12,16,0.62)');
  const BASE = 46, MAXW = 1700;
  const t = text('', { x: 0, y: 6, size: BASE, fill: '#ffffff', weight: 600, letter: 1 });
  g.appendChild(bar); g.appendChild(t);
  let last = null;
  function set(s) {
    if (s === last) return;
    last = s;
    t.textContent = s || ' ';
    t.setAttribute('font-size', String(BASE));
    let w = 0;
    try { w = t.getComputedTextLength(); } catch (e) { w = 0; }
    if (!w) { for (const ch of (s || '')) w += ch.charCodeAt(0) > 255 ? 47 : 27; }   // QA 帧隐藏时量不到，按字数估
    let size = BASE;
    if (w > MAXW) {                       // 实测超宽 → 等比缩字号（letter-spacing 不缩，按字数补回）
      size = Math.floor(BASE * MAXW / w);
      t.setAttribute('font-size', String(size));
      const n = (s || '').length;
      w = Math.min(MAXW, (w - n) * size / BASE + n);
    }
    bar.setAttribute('y', String(-Math.round(size * 1.17)));
    bar.setAttribute('height', String(Math.round(size * 1.7)));
    w = Math.max(40, w);
    bar.setAttribute('x', String((-w / 2 - 34).toFixed(1)));
    bar.setAttribute('width', String((w + 68).toFixed(1)));
  }
  set('');
  g.setAttribute('opacity', '0');
  return { node: g, set };
}

/** 章节标签 */
export function makeTag(label) {
  const g = group({});
  g.appendChild(roundRect(0, 0, 8, 0, 0, 'transparent'));
  const box = roundRect(0, 0, 0, 0, 6, 'rgba(12,14,20,0.82)');
  const t = text(label, { x: 0, y: 0, size: 30, fill: '#fff', weight: 700, anchor: 'start', letter: 3 });
  g.appendChild(box); g.appendChild(t);
  const w = label.length * 32 + 36;
  box.setAttribute('width', w); box.setAttribute('height', 54);
  t.setAttribute('x', 18); t.setAttribute('y', 38);
  g.setAttribute('transform', 'translate(44 150)');
  return g;
}

/** 手机面板：type = feed | chat | end */
let phoneSeq = 0;
export function makePhone(o = {}) {
  const { x = 1450, y = 110, w = 440, h = 850 } = o;
  const id = 'pclip' + (++phoneSeq);
  const defs = document.getElementById('defs');
  defs.insertAdjacentHTML('beforeend', `<clipPath id="${id}"><rect x="12" y="12" width="${w - 24}" height="${h - 24}" rx="34"/></clipPath>`);
  const g = group({ transform: `translate(${x} ${y})` });
  g.appendChild(roundRect(-12, -12, w + 24, h + 24, 56, '#0d0f14'));
  g.appendChild(roundRect(0, 0, w, h, 46, '#191c24'));
  const screen = group({ 'clip-path': `url(#${id})` });
  screen.appendChild(roundRect(12, 12, w - 24, h - 24, 34, '#0f1118'));
  g.appendChild(screen);
  // 刘海
  g.appendChild(roundRect(w / 2 - 48, 26, 96, 22, 11, '#0a0b0f'));
  // 侧键
  g.appendChild(roundRect(-14, 150, 6, 70, 3, '#2a2e38'));
  g.appendChild(roundRect(-14, 235, 6, 46, 3, '#2a2e38'));
  return { node: g, screen, w, h };
}

export function phoneFeedCard(p, o = {}) {
  const { w, h } = p;
  const { bg = '#f2c9c0', kind = 'cat' } = o;
  const g = group({});
  g.appendChild(roundRect(12, 12, w - 24, h - 24, 34, bg));
  const cx = w / 2 - 20, cy = h / 2 - 60;

  if (kind === 'cat') {
    g.appendChild(S('circle', { cx, cy, r: 96, fill: '#fff6ec' }));
    g.appendChild(S('path', { d: `M${cx - 80} ${cy - 66} l-12 -78 l68 32 z`, fill: '#fff6ec' }));
    g.appendChild(S('path', { d: `M${cx + 80} ${cy - 66} l12 -78 l-68 32 z`, fill: '#fff6ec' }));
    g.appendChild(S('circle', { cx: cx - 34, cy: cy - 8, r: 9, fill: '#3a3340' }));
    g.appendChild(S('circle', { cx: cx + 34, cy: cy - 8, r: 9, fill: '#3a3340' }));
    g.appendChild(S('ellipse', { cx, cy: cy + 28, rx: 10, ry: 7, fill: '#e79a8a' }));
    g.appendChild(S('path', { d: `M${cx - 22} ${cy + 42} q22 20 44 0`, stroke: '#3a3340', 'stroke-width': 6, fill: 'none', 'stroke-linecap': 'round' }));
  } else if (kind === 'food') {
    g.appendChild(S('circle', { cx, cy, r: 118, fill: '#fff3dc' }));
    g.appendChild(S('path', { d: `M${cx - 96} ${cy + 8} q96 -74 192 0 q-14 86 -96 86 q-82 0 -96 -86 z`, fill: '#d9793f' }));
    g.appendChild(S('path', { d: `M${cx - 74} ${cy + 12} q74 -46 148 0`, stroke: '#f7c46b', 'stroke-width': 10, fill: 'none' }));
    g.appendChild(S('ellipse', { cx: cx - 40, cy: cy - 44, rx: 16, ry: 10, fill: '#f7c46b', transform: `rotate(-20 ${cx - 40} ${cy - 44})` }));
  } else if (kind === 'dance') {
    // 舞台光斑
    g.appendChild(S('circle', { cx: cx, cy: cy - 10, r: 150, fill: '#ffffff', opacity: .35 }));
    // 剪影舞者：头/躯干/四肢
    g.appendChild(S('circle', { cx: cx + 6, cy: cy - 96, r: 26, fill: '#3b2f36' }));
    g.appendChild(S('path', { d: `M${cx - 14} ${cy - 62} q20 -10 38 0 l8 78 q-26 12 -52 0 z`, fill: '#3b2f36' }));
    g.appendChild(S('path', { d: `M${cx - 14} ${cy - 54} l-52 -26 l-16 20`, stroke: '#3b2f36', 'stroke-width': 17, fill: 'none', 'stroke-linecap': 'round' }));
    g.appendChild(S('path', { d: `M${cx + 24} ${cy - 54} l54 -34 l8 24`, stroke: '#3b2f36', 'stroke-width': 17, fill: 'none', 'stroke-linecap': 'round' }));
    g.appendChild(S('path', { d: `M${cx - 8} ${cy + 16} l-30 92`, stroke: '#3b2f36', 'stroke-width': 18, fill: 'none', 'stroke-linecap': 'round' }));
    g.appendChild(S('path', { d: `M${cx + 14} ${cy + 16} l34 88`, stroke: '#3b2f36', 'stroke-width': 18, fill: 'none', 'stroke-linecap': 'round' }));
  }

  // 右侧互动列
  const ix = w - 48;
  g.appendChild(S('circle', { cx: ix, cy: h * .40, r: 25, fill: 'rgba(255,255,255,0.16)' }));
  g.appendChild(S('circle', { cx: ix, cy: h * .40, r: 21, fill: '#fff' }));
  for (let i = 1; i <= 3; i++) {
    g.appendChild(S('circle', { cx: ix, cy: h * .40 + i * 86, r: 19, fill: 'rgba(255,255,255,0.85)' }));
  }
  // 底部文案
  g.appendChild(roundRect(30, h - 178, w - 96, 13, 6, 'rgba(255,255,255,0.92)'));
  g.appendChild(roundRect(30, h - 152, w - 176, 13, 6, 'rgba(255,255,255,0.6)'));
  g.appendChild(text('@永恒世界服务器', { x: 30, y: h - 96, size: 21, fill: 'rgba(255,255,255,0.85)', anchor: 'start', weight: 500 }));
  return g;
}

export function phoneChat(p, o = {}) {
  const { w, h } = p;
  const g = group({});
  g.appendChild(roundRect(12, 12, w - 24, h - 24, 34, '#1a1d25'));
  // 顶栏
  g.appendChild(roundRect(12, 12, w - 24, 92, 30, '#1d202a'));
  g.appendChild(text('‹', { x: 44, y: 74, size: 46, fill: '#cfd6e4', weight: 400 }));
  g.appendChild(text('宿舍群(4)', { x: w / 2, y: 70, size: 28, fill: '#eef1f7', weight: 600 }));
  // 时间
  g.appendChild(text('03:12', { x: w / 2, y: 150, size: 22, fill: '#6b7280', weight: 500 }));
  // 消息
  const msgs = o.msgs || [];
  msgs.forEach((m, i) => {
    const yy = 196 + i * 116;
    g.appendChild(S('circle', { cx: 54, cy: yy + 28, r: 20, fill: m.color || '#5b7fc4' }));
    g.appendChild(text(m.name || '室友', { x: 88, y: yy + 8, size: 20, fill: '#8b93a5' }));
    g.appendChild(text(m.text, { x: 88, y: yy + 42, size: 28, fill: '#eef2f8', anchor: 'start' }));
    g.appendChild(S('rect', { x: 24, y: yy + 62, width: w - 70, height: 1, fill: '#242833' }));
  });
  // 输入框
  g.appendChild(roundRect(24, h - 96, w - 130, 56, 12, '#22262f'));
  g.appendChild(text('有人吗', { x: 44, y: h - 60, size: 24, fill: '#e6ebf3', anchor: 'start' }));
  g.appendChild(roundRect(w - 96, h - 96, 72, 56, 12, '#2f6ee0'));
  g.appendChild(text('发送', { x: w - 60, y: h - 60, size: 22, fill: '#fff', weight: 600 }));
  return g;
}

/** 对话气泡 */
export function bubble(str, o = {}) {
  const { x = 0, y = 0, size = 26, scale = 1, tail = 'down' } = o;
  const w = str.length * size + 40, h = size + 34;
  const g = group({ transform: `translate(${x} ${y}) scale(${scale})` });
  g.appendChild(roundRect(-w / 2, -h, w, h, 14, '#ffffff'));
  if (tail === 'left') {
    g.appendChild(S('path', { d: `M${-w / 2 + 2} ${-h / 2 - 10} l-24 16 l24 16 z`, fill: '#ffffff' }));
  } else {
    g.appendChild(S('path', { d: `M-10 ${-2} l8 18 l12 -18 z`, fill: '#ffffff' }));
  }
  g.appendChild(text(str, { x: 0, y: -12, size, fill: '#2a2f3a', weight: 600 }));
  return g;
}

/** 睡眠 Z 字 */
export function zzz(o = {}) {
  const g = group({});
  const items = [];
  for (let i = 0; i < 3; i++) {
    const t = text('Z', { x: 0, y: 0, size: 30 + i * 8, fill: '#dfe7ff', weight: 700, opacity: .7 });
    items.push(t); g.appendChild(t);
  }
  return { node: g, update(t, x, y) {
    items.forEach((el, i) => {
      const p = ((t * .45 + i / 3) % 1);
      el.setAttribute('x', x + Math.sin(p * Math.PI * 2 + i) * 16);
      el.setAttribute('y', y - p * 90);
      el.setAttribute('opacity', String(.75 * (1 - p)));
    });
  } };
}

/** 金额格式化：1000 → 1,000 / 128000 → 12.8 万 / 1.05e9 → 10.5 亿 / 1.07e12 → 1.07 万亿 */
export function fmtMoney(v) {
  if (v < 1e4) return Math.round(v).toLocaleString('en-US');
  if (v < 1e8) { const w = v / 1e4; return (w < 100 ? w.toFixed(1) : Math.round(w).toLocaleString('en-US')) + ' 万'; }
  if (v < 1e12) { const y = v / 1e8; return (y < 100 ? y.toFixed(1) : Math.round(y).toLocaleString('en-US')) + ' 亿'; }
  return (v / 1e12).toFixed(2) + ' 万亿';
}

/** 左上：第 N 天 */
export function makeDayHUD() {
  const g = group({ transform: 'translate(36 30)' });
  g.appendChild(roundRect(0, 0, 224, 96, 8, 'rgba(12,14,20,0.74)'));
  g.appendChild(text('时间', { x: 20, y: 34, size: 19, fill: '#9aa3b5', weight: 500, anchor: 'start' }));
  const v = text('第 0 天', { x: 20, y: 78, size: 36, fill: '#ffffff', weight: 800, anchor: 'start', letter: 1 });
  g.appendChild(v);
  return { node: g, set(s) { v.textContent = s; } };
}

/** 右上：账户余额（数字等宽，翻倍时闪） */
export function makeBalance() {
  const g = group({ transform: 'translate(1490 30)' });
  g.appendChild(roundRect(0, 0, 394, 108, 8, 'rgba(12,14,20,0.78)'));
  g.appendChild(text('账户余额', { x: 20, y: 34, size: 19, fill: '#9aa3b5', weight: 500, anchor: 'start' }));
  const v = text('¥1,000', {
    x: 20, y: 88, size: 46, fill: '#f0c25c', weight: 800, anchor: 'start', letter: 1,
    family: '"SF Mono",Menlo,"Courier New",monospace'
  });
  g.appendChild(v);
  const badge = text('×2', {
    x: 250, y: 40, size: 28, fill: '#d0654d', weight: 800, anchor: 'start',
    family: '"SF Mono",Menlo,"Courier New",monospace'
  });
  badge.setAttribute('opacity', '0');
  g.appendChild(badge);
  return {
    node: g,
    set(money, flash = 0) {
      v.textContent = '¥' + money;
      badge.setAttribute('opacity', String(flash));
      v.setAttribute('fill', flash > 0.15 ? '#ffe9a8' : '#f0c25c');
    }
  };
}
