// flat_canvas_host.js — Curated deterministic 960x540 (2x->1920x1080) Canvas 2D documentary engine.
// Hosts statically validated per-episode window.FlatCanvasScene(api) scripts with built-in world backdrops,
// actors, structured props, 0.28s crossfade transitions, chapter/beat HUDs, subtitles & progress bar.

const FONT_STACK = '"Noto Sans SC Variable", "Noto Sans SC", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif';

const PALETTE = Object.freeze({
  I: '#172e42', D: '#102235', B: '#426483', M: '#79b5b0', G: '#176c70',
  Y: '#ffca56', W: '#fff9ec', P: '#e8decb', R: '#bc5643', S: '#efae83',
  L: '#c2dcd5', A: '#d5a37c',
  ink: '#172e42', deep: '#102235', slate: '#426483', mint: '#79b5b0', teal: '#176c70',
  gold: '#ffca56', cream: '#fff9ec', sand: '#e8decb', coral: '#bc5643', skin: '#efae83',
  mist: '#c2dcd5', amber: '#d5a37c',
});

function clamp(v, a = 0, b = 1) {
  return v < a ? a : v > b ? b : v;
}

function lerp(a, b, k) {
  return a + (b - a) * k;
}

function easeOutCubic(u) {
  const x = clamp(u, 0, 1);
  return 1 - Math.pow(1 - x, 3);
}

function easeInOutCubic(u) {
  const x = clamp(u, 0, 1);
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
}

function splitSubtitleLines(rawSubs) {
  const out = [];
  for (const row of (rawSubs || [])) {
    const a = Number(row[0]) || 0;
    const b = Number(row[1]) || 0;
    const s = String(row[2] || '').trim();
    if (!s || b <= a) continue;
    if (s.length <= 22) {
      out.push([a, b, s]);
      continue;
    }
    const midIdx = Math.floor(s.length / 2);
    let splitAt = -1;
    let bestDist = 999;
    for (let i = 5; i < s.length - 4; i++) {
      if ('，。、；！？,.;!?'.includes(s[i])) {
        const d = Math.abs(i - midIdx);
        if (d < bestDist) {
          bestDist = d;
          splitAt = i + 1;
        }
      }
    }
    if (splitAt > 4 && splitAt < s.length - 3) {
      const m = a + (b - a) * (splitAt / s.length);
      out.push([a, m, s.slice(0, splitAt).trim()]);
      out.push([m, b, s.slice(splitAt).trim()]);
    } else {
      out.push([a, b, s]);
    }
  }
  return out;
}

function createApi(ctx, cfg) {
  const C = PALETTE;
  const sin = Math.sin;
  const cos = Math.cos;

  function g(x, y, s, r, fn) {
    ctx.save();
    try {
      ctx.translate(x, y);
      if (s !== 1) ctx.scale(s, s);
      if (r) ctx.rotate(r);
      fn();
    } finally {
      ctx.restore();
    }
  }

  function alpha(a, fn) {
    ctx.save();
    try {
      ctx.globalAlpha = clamp(a, 0, 1);
      fn();
    } finally {
      ctx.restore();
    }
  }

  function rect(x, y, w, h, col, r = 0) {
    ctx.fillStyle = col;
    ctx.beginPath();
    if (r > 0 && typeof ctx.roundRect === 'function') ctx.roundRect(x, y, w, h, r);
    else ctx.rect(x, y, w, h);
    ctx.fill();
  }

  function strokeRect(x, y, w, h, col, lw = 2, r = 0) {
    ctx.strokeStyle = col;
    ctx.lineWidth = lw;
    ctx.beginPath();
    if (r > 0 && typeof ctx.roundRect === 'function') ctx.roundRect(x, y, w, h, r);
    else ctx.rect(x, y, w, h);
    ctx.stroke();
  }

  function shell(x, y, w, h, col, r = 12) {
    rect(x + 6, y + 8, w, h, 'rgba(12,26,45,0.24)', r);
    rect(x, y, w, h, col, r);
  }

  function o(x, y, rx, ry, col) {
    ctx.fillStyle = col;
    ctx.beginPath();
    ctx.ellipse(x, y, Math.max(0.1, rx), Math.max(0.1, ry), 0, 0, Math.PI * 2);
    ctx.fill();
  }

  function path(d, col, strokeCol = null, lw = 0) {
    const p = new Path2D(String(d || ''));
    if (col) {
      ctx.fillStyle = col;
      ctx.fill(p);
    }
    if (strokeCol && lw > 0) {
      ctx.strokeStyle = strokeCol;
      ctx.lineWidth = lw;
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.stroke(p);
    }
  }

  function line(x1, y1, x2, y2, w, col) {
    ctx.strokeStyle = col;
    ctx.lineWidth = w;
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
  }

  function dashedLine(x1, y1, x2, y2, w, col, dash = [6, 5]) {
    ctx.save();
    try {
      ctx.strokeStyle = col;
      ctx.lineWidth = w;
      ctx.lineCap = 'round';
      ctx.setLineDash(dash);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    } finally {
      ctx.restore();
    }
  }

  function grad(x1, y1, x2, y2, stops) {
    const gr = ctx.createLinearGradient(x1, y1, x2, y2);
    for (const [offset, color] of (stops || [])) {
      gr.addColorStop(clamp(Number(offset) || 0, 0, 1), String(color || '#172e42'));
    }
    return gr;
  }

  function txt(str, x, y, size, col = C.I, align = 'center', maxWidth = 900) {
    const text = String(str ?? '');
    if (!text) return;
    ctx.font = `700 ${Math.max(10, Number(size) || 20)}px ${FONT_STACK}`;
    ctx.textAlign = align || 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = col || C.I;
    ctx.fillText(text, x, y, Math.max(20, Number(maxWidth) || 900));
  }

  function plus(x, y, z, col) {
    rect(x - z, y - z * 0.3, z * 2, z * 0.6, col, 3);
    rect(x - z * 0.3, y - z, z * 0.6, z * 2, col, 3);
  }

  function backdrop(theme = 'night_city', t = 0, speed = 0) {
    const key = String(theme || 'night_city');
    if (key === 'night_city') {
      const h = grad(0, 0, 0, 440, [[0, '#101b38'], [0.65, '#536593'], [1, '#f1ad81']]);
      rect(-20, -20, 1000, 580, h);
      for (let i = 0; i < 42; i++) {
        o((i * 131) % 960, 23 + (i * 71) % 190, 1.3 + 0.6 * sin(t * 3 + i), 1.5, C.W);
      }
      o(825, 117, 55, 55, 'rgba(255,255,255,0.08)');
      o(825, 117, 39, 39, C.W);
      for (let j = 0; j < 2; j++) {
        for (let i = 0; i < 21; i++) {
          const x = i * 65 - ((t * speed * (1 + j)) % 260);
          const bh = 68 + ((i * 77) % 128) - j * 56;
          rect(x, 363 - bh, 63, bh + 60, j ? C.I : '#354b72');
          for (let k = 0; k < bh - 20; k += 26) {
            for (let l = 0; l < 3; l++) {
              rect(x + 10 + l * 17, 375 - bh + k, 8, 12, (k + i + l) % 5 ? C.B : '#f4d79c');
            }
          }
        }
      }
      rect(0, 390, 960, 170, C.D);
      for (let i = 0; i < 32; i++) rect(i * 35 - ((t * speed * 3) % 35), 411, 19, 16, C.B);
      rect(0, 405, 960, 7, C.M);
      rect(0, 427, 960, 5, C.B);
    } else if (key === 'day_city') {
      const sky = grad(0, 0, 0, 410, [[0, '#aed5f3'], [0.68, '#d9eefc'], [1, '#f4efe3']]);
      rect(0, 0, 960, 420, sky);
      o(790, 92, 60, 60, 'rgba(255,244,200,0.55)');
      o(790, 92, 34, 34, '#fff9de');
      for (let i = 0; i < 3; i++) {
        const cx = ((180 + i * 310 + t * (6 + i * 2)) % 1080) - 60;
        const cy = 78 + (i % 2) * 34;
        o(cx, cy, 48, 15, 'rgba(255,255,255,0.88)');
        o(cx - 22, cy - 8, 24, 15, 'rgba(255,255,255,0.92)');
        o(cx + 16, cy - 10, 28, 18, 'rgba(255,255,255,0.94)');
      }
      for (let i = 0; i < 16; i++) {
        const bx = i * 66 - 10;
        const bh = 72 + (i * 53) % 104;
        rect(bx, 396 - bh, 58, bh + 18, i % 2 ? '#b7ccdf' : '#9fb8d1', 3);
      }
      rect(0, 396, 960, 150, '#e8dfcd');
      rect(0, 396, 960, 6, C.G);
    } else if (key === 'clinic_hall') {
      rect(0, 0, 960, 540, grad(0, 0, 0, 540, [[0, '#f0f9f7'], [0.72, '#dfefeb'], [1, '#c8e0da']]));
      for (let i = 0; i < 4; i++) {
        rect(70 + i * 220, 128, 160, 212, 'rgba(255,255,255,0.48)', 8);
        strokeRect(70 + i * 220, 128, 160, 212, '#b4d6ce', 2, 8);
      }
      rect(0, 404, 960, 136, '#cfe3dd');
      rect(0, 404, 960, 5, C.G);
    } else if (key === 'studio_blue') {
      rect(0, 0, 960, 540, grad(0, 0, 0, 540, [[0, '#0f1c30'], [0.55, '#1b3152'], [1, '#0d1829']]));
      path('M210 0 L750 0 L890 430 L70 430 Z', 'rgba(121,181,176,0.12)');
      for (let i = 0; i < 12; i++) line(0, 44 + i * 36, 960, 44 + i * 36, 1, 'rgba(121,181,176,0.10)');
      rect(0, 408, 960, 132, '#0a1423');
      rect(0, 408, 960, 4, C.Y);
    } else {
      // warm_study
      rect(0, 0, 960, 540, grad(0, 0, 0, 540, [[0, '#fdf8ec'], [0.7, '#f3e7cf'], [1, '#e4d4b5']]));
      for (let i = 0; i < 18; i++) line(0, 36 + i * 22, 960, 36 + i * 22, 1, 'rgba(218,200,170,0.45)');
      rect(0, 412, 960, 128, '#d5c09e');
      rect(0, 410, 960, 6, '#8b6a46');
    }
  }

  function sign(x, y, w, title, n = 25) {
    const sw = clamp(Number(w) || 460, 220, 620);
    for (const v of [-1, 1]) line(x + v * sw * 0.38, 0, x + v * sw * 0.38, y, 4, C.D);
    shell(x - sw / 2, y - 28, sw, 56, C.I, 6);
    rect(x - sw / 2, y + 21, sw, 5, C.Y);
    txt(title, x, y - 2, n, C.W, 'center', sw - 34);
  }

  function actor(x, y, s, dir, coat, reach, t = 0, tilt = 0) {
    const coatCol = PALETTE[coat] || coat || C.Y;
    const armCol = (coatCol === C.Y || coat === 'gold') ? '#df992e' : C.B;
    const r = clamp(Number(reach) || 0.5, 0, 1);
    g(x, y, s, 0, () => {
      ctx.scale(dir < 0 ? -1 : 1, 1);
      o(0, 0, 51, 7, 'rgba(18,43,65,0.22)');
      for (const j of [-1, 1]) {
        line(10 * j, -112, 15 * j, -9, 20, j < 0 ? C.D : C.I);
        rect(j * 15 - 11, -11, 36, 12, C.D, 6);
      }
      g(0, -111, 1, tilt + 0.012 * sin(t * 3), () => {
        rect(-13, -115, 24, 37, C.S, 6);
        path('M-31 5 L-28 -77 Q-26 -96 -8 -96 L12 -94 Q28 -90 28 -66 L36 6Z', coatCol);
        g(0, -113, 1, -0.16 * r + 0.034 * sin(t * 3), () => {
          o(0, -18, 27, 34, C.S);
          path('M22 -27 L33 -13 L23 -11Z', C.S);
          o(-5, -28, 30, 29, C.D);
          path('M-30 -30 Q-32 -62 6 -58 Q30 -57 33 -35 Q9 -40 -3 -14 L-14 2 L-27 -4Z', C.D);
          if (coatCol === C.Y) o(-33, -47, 16, 17, C.I);
          o(-4, -14, 6, 8, C.S);
          o(19, -20, 2.4, (t % 3) < 0.13 ? 0.4 : 3, C.D);
          line(16, -29, 22, -28, 2, C.D);
          line(21, -5, 25, -6, 1.7, C.R);
        });
        const a = 12 + 21 * r, b = -28 - 10 * r, u = 34 + 43 * r, v = 5 - 50 * r;
        line(-9, -74, a, b, 22, armCol);
        line(a, b, u, v, 18, armCol);
        o(u, v, 10, 10, C.S);
      });
    });
  }

  function meter(x, y, w, h, total, filled, col = C.Y, label = '') {
    const n = clamp(Math.round(Number(total) || 10), 2, 12);
    const lit = clamp(Math.round(Number(filled) || 0), 0, n);
    shell(x - w / 2, y - h / 2, w, h, C.I, 12);
    rect(x - w / 2 + 8, y - h / 2 + 8, w - 16, h - 16, C.D, 8);
    const topOff = label ? 38 : 14;
    if (label) txt(label, x, y - h / 2 + 23, 15, C.Y, 'center', w - 24);
    const pad = 16, gap = 5;
    const cw = (w - pad * 2 - gap * (n - 1)) / n;
    const ch = Math.max(24, h - topOff - 16);
    for (let i = 0; i < n; i++) {
      const cx = x - w / 2 + pad + i * (cw + gap);
      rect(cx, y - h / 2 + topOff, cw, ch, i < lit ? col : '#2c4663', 4);
    }
  }

  function ticket(x, y, w, h, head, value, col = C.G, foot = '') {
    g(x, y, 1, 0, () => {
      shell(-w / 2, -h / 2, w, h, C.W, 7);
      rect(-w / 2, -h / 2, w, 12, col, 4);
      for (const m of [-1, 1]) o(m * w / 2, 8, 10, 10, C.D);
      for (let dx = -w / 2 + 16; dx < w / 2 - 14; dx += 11) rect(dx, 7, 6, 2, C.M);
      txt(head, 0, -h * 0.19, 21, C.I, 'center', w - 24);
      txt(value, 0, h * 0.24, 24, col, 'center', w - 24);
      if (foot) txt(foot, 0, h * 0.42, 13, C.B, 'center', w - 20);
    });
  }

  function tray(x, y, w, h, tag, col = C.G, value = '') {
    shell(x - w / 2, y - h / 2, w, h, col, 10);
    rect(x - w / 2 - 6, y - h / 2 - 8, w + 12, 18, C.Y, 6);
    rect(x - w * 0.28, y - h / 2 + 4, w * 0.56, 8, C.D, 4);
    txt(tag, x, value ? y - 2 : y + 8, 22, C.W, 'center', w - 18);
    if (value) txt(value, x, y + 26, 16, C.Y, 'center', w - 18);
  }

  function bill(x, y, s, head = '费用清单', foot = '实际支出') {
    g(x, y, s, -0.07, () => {
      shell(-94, -123, 188, 246, C.W, 2);
      txt(head, 0, -90, 22, C.I, 'center', 168);
      for (let i = 0; i < 4; i++) {
        rect(-70, i * 25 - 55, 62 + (i % 2) * 28, 7, C.L);
        rect(40, i * 25 - 55, 30, 7, C.B);
      }
      for (let k = 0; k < 15; k++) rect(k * 10 - 73, 51, 6, 2, C.B);
      txt(foot, 0, 84, 20, C.R, 'center', 168);
      for (let k = 0; k < 12; k++) o(k * 16 - 88, 122, 4, 4, '#b9aa95');
    });
  }

  function bottle(x, y, s, col = C.G, label = '') {
    g(x, y, s, 0, () => {
      o(0, 0, 47, 8, 'rgba(13,35,55,0.22)');
      rect(-20, -109, 40, 30, C.P, 6);
      rect(-34, -88, 68, 88, C.W, 13);
      rect(-28, -118, 56, 22, C.I, 5);
      for (let i = -20; i <= 20; i += 8) rect(i, -115, 3, 15, C.B);
      rect(-34, -70, 68, 52, col);
      if (label) txt(label, 0, -44, 13, C.W, 'center', 62);
      else plus(0, -44, 14, C.W);
      rect(-25, -82, 6, 9, C.L, 3);
    });
  }

  function coin(x, y, r = 16, sym = '¥') {
    o(x, y, r, r, C.Y);
    ctx.strokeStyle = C.I;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.ellipse(x, y, r, r, 0, 0, Math.PI * 2);
    ctx.stroke();
    txt(sym, x, y + 1, Math.round(r * 1.15), C.I);
  }

  function vehicle(x, y, s, label = '', litWindows = 5, totalWindows = 10, t = 0, col = C.G) {
    const n = clamp(Math.round(Number(totalWindows) || 10), 4, 10);
    const lit = clamp(Math.round(Number(litWindows) || 0), 0, n);
    g(x, y + 1.5 * sin(t * 8), s, 0, () => {
      for (const a of [65, 122, 524, 581]) {
        o(a, -23, 25, 25, C.D);
        o(a, -23, 14, 14, C.B);
        line(a, -23, a + 11 * sin(6 * t), -23 + 11 * cos(6 * t), 4, C.M);
      }
      rect(32, -215, 511, 43, C.I, 18);
      rect(0, -200, 665, 171, C.W, 38);
      rect(0, -89, 665, 48, col, 12);
      rect(0, -50, 665, 9, C.Y);
      rect(550, -180, 102, 81, C.I, 18);
      rect(569, -168, 68, 57, C.B, 9);
      rect(632, -77, 28, 15, C.Y, 6);
      path('M665 -66 L955 -135 V-15Z', 'rgba(255,243,188,0.18)');
      const slotW = 530 / n;
      for (let i = 0; i < n; i++) {
        const a = 17 + i * slotW;
        const ww = Math.max(24, slotW - 7);
        rect(a, -178, ww, 79, C.I, 8);
        rect(a + 4, -174, ww - 8, 70, i < lit ? C.Y : C.B, 5);
        if (i < lit) {
          o(a + ww / 2, -145, Math.min(10, ww * 0.22), 11, C.I);
          o(a + ww / 2, -117, Math.min(15, ww * 0.33), 14, C.I);
        }
      }
      if (label) txt(label, 301, -66, 25, C.W, 'center', 540);
    });
  }

  function stamp(x, y, text, col = C.R, rot = -0.12) {
    g(x, y, 1, rot, () => {
      const w = clamp(String(text || '').length * 22 + 34, 96, 260);
      rect(-w / 2, -22, w, 44, 'rgba(255,249,236,0.92)', 8);
      strokeRect(-w / 2, -22, w, 44, col, 3.5, 8);
      txt(text, 0, 1, 22, col, 'center', w - 20);
    });
  }

  return Object.freeze({
    C,
    W: 960,
    H: 540,
    duration: Number(cfg.duration) || 10,
    title: String(cfg.title || ''),
    subtitles: cfg.subtitles || [],
    chapters: cfg.chapters || [],
    persona: cfg.persona || null,
    clamp,
    lerp,
    ease: (t, start, dur = 0.55) => easeOutCubic((t - start) / Math.max(0.05, dur)),
    easeInOut: (t, start, dur = 0.55) => easeInOutCubic((t - start) / Math.max(0.05, dur)),
    sin,
    cos,
    PI: Math.PI,
    abs: Math.abs,
    min: Math.min,
    max: Math.max,
    floor: Math.floor,
    ceil: Math.ceil,
    round: Math.round,
    g,
    alpha,
    rect,
    strokeRect,
    shell,
    o,
    path,
    line,
    dashedLine,
    grad,
    txt,
    plus,
    backdrop,
    sign,
    actor,
    meter,
    ticket,
    tray,
    bill,
    bottle,
    coin,
    vehicle,
    stamp,
  });
}

async function boot() {
  const canvas = document.getElementById('root');
  if (!canvas) throw new Error('missing canvas#root');
  const ctx = canvas.getContext('2d', { alpha: false });
  if (!ctx) throw new Error('missing 2d context');

  let cfg = window.__CANVAS_CONFIG__;
  if (!cfg) {
    const resp = await fetch('./canvas_config.json');
    cfg = await resp.json();
  }
  if (typeof window.FlatCanvasScene !== 'function') {
    throw new Error('scene.js did not define window.FlatCanvasScene');
  }

  const total = Math.max(1, Number(cfg.duration) || 10);
  const subs = splitSubtitleLines(cfg.subtitles || []);
  const api = createApi(ctx, cfg);
  const sceneObj = window.FlatCanvasScene(api);
  const renderFn = typeof sceneObj === 'function'
    ? sceneObj
    : (sceneObj && typeof sceneObj.render === 'function' ? sceneObj.render : null);
  if (!renderFn) {
    throw new Error('FlatCanvasScene(api) must return { render(t) } or function(t)');
  }

  const cfgChapters = Array.isArray(cfg.chapters) && cfg.chapters.length
    ? cfg.chapters.map(c => [Number(c.from ?? c[0]) || 0, String(c.title ?? c[1] ?? '').slice(0, 10)])
    : [];
  const sceneChapters = Array.isArray(sceneObj?.chapters) && sceneObj.chapters.length
    ? sceneObj.chapters.map(c => [Number(c.from ?? c[0]) || 0, String(c.title ?? c[1] ?? '').slice(0, 10)])
    : cfgChapters;
  const sceneCuts = Array.isArray(sceneObj?.cuts) && sceneObj.cuts.length
    ? sceneObj.cuts.map(c => [Number(c.from ?? c[0]) || 0, String(c.label ?? c.name ?? c[1] ?? '').slice(0, 12)])
    : (Array.isArray(cfg.cuts) ? cfg.cuts.map(c => [Number(c.from ?? c[0]) || 0, String(c.label ?? c.name ?? c[1] ?? '').slice(0, 12)]) : []);
  const dissolves = Array.isArray(sceneObj?.dissolves)
    ? sceneObj.dissolves.map(Number).filter(v => Number.isFinite(v) && v > 0.05)
    : sceneCuts.map(c => c[0]).filter(v => v > 0.05);

  const cacheCanvas = document.createElement('canvas');
  cacheCanvas.width = 1920;
  cacheCanvas.height = 1080;
  const cacheCtx = cacheCanvas.getContext('2d');
  const holdCanvas = document.createElement('canvas');
  holdCanvas.width = 1920;
  holdCanvas.height = 1080;
  const holdCtx = holdCanvas.getContext('2d');
  let cachedBoundary = -1;
  let qaMode = false;

  const persona = cfg.persona && (cfg.persona.name || cfg.persona.role) ? cfg.persona : null;

  function drawSceneAt(tt) {
    ctx.setTransform(2, 0, 0, 2, 0, 0);
    ctx.globalAlpha = 1;
    renderFn(clamp(Number(tt) || 0, 0, total));
  }

  window.renderAt = function renderAt(time) {
    const t = clamp(Number(time) || 0, 0, total);
    drawSceneAt(t);

    // 0.28s smooth crossfade across declared act boundaries (mirrors steady/main.js).
    let activeCut = -1;
    for (let i = dissolves.length - 1; i >= 0; i--) {
      if (dissolves[i] <= t) {
        activeCut = dissolves[i];
        break;
      }
    }
    if (activeCut > 0 && t - activeCut < 0.28) {
      if (cachedBoundary !== activeCut) {
        holdCtx.drawImage(canvas, 0, 0);
        drawSceneAt(Math.max(0, activeCut - 0.001));
        cacheCtx.drawImage(canvas, 0, 0);
        cachedBoundary = activeCut;
        ctx.setTransform(2, 0, 0, 2, 0, 0);
        ctx.drawImage(holdCanvas, 0, 0, 960, 540);
      }
      const u = clamp((t - activeCut) / 0.28, 0, 1);
      ctx.setTransform(2, 0, 0, 2, 0, 0);
      ctx.globalAlpha = 1 - u * u * (3 - 2 * u);
      ctx.drawImage(cacheCanvas, 0, 0, 960, 540);
      ctx.globalAlpha = 1;
    }

    if (qaMode) return;
    ctx.setTransform(2, 0, 0, 2, 0, 0);
    ctx.globalAlpha = 1;

    // Top-left documentary chapter pill (or owner persona badge + chapter number)
    let chIdx = -1;
    for (let i = sceneChapters.length - 1; i >= 0; i--) {
      if (t >= sceneChapters[i][0] - 0.05) { chIdx = i; break; }
    }
    if (chIdx >= 0) {
      const chTitle = sceneChapters[chIdx][1] || String(cfg.title || '核心拆解').slice(0, 9);
      const pillW = Math.min(242, Math.max(176, chTitle.length * 16 + 76));
      api.rect(28, 20, pillW, 35, PALETTE.G, 9);
      api.txt(String(chIdx + 1).padStart(2, '0'), 50, 38, 16, PALETTE.Y);
      api.txt(chTitle, 74, 38, 16, PALETTE.W, 'left', pillW - 56);
    } else if (persona) {
      const pName = String(persona.name || '主讲顾问').slice(0, 10);
      const pillW = Math.min(230, Math.max(150, pName.length * 17 + 44));
      api.rect(28, 20, pillW, 35, 'rgba(16,34,53,0.84)', 9);
      api.rect(28, 20, 6, 35, PALETTE.Y, 3);
      api.txt(pName, 44, 38, 16, PALETTE.W, 'left', pillW - 24);
    }

    // Top-right current micro-beat tag pill
    let cutLabel = '';
    for (let i = sceneCuts.length - 1; i >= 0; i--) {
      if (t >= sceneCuts[i][0] - 0.05) { cutLabel = sceneCuts[i][1]; break; }
    }
    if (cutLabel) {
      const rw = Math.min(220, Math.max(146, cutLabel.length * 15 + 38));
      api.rect(932 - rw, 20, rw, 35, PALETTE.I, 9);
      api.txt(cutLabel, 932 - rw / 2, 38, 15, PALETTE.W, 'center', rw - 20);
    }

    // Bottom subtitle bar
    const hit = subs.find(([a, b]) => t >= a && t < b);
    if (hit && hit[2]) {
      const sw = 824;
      api.rect(480 - sw / 2, 466, sw, 48, 'rgba(12,32,51,0.92)', 11);
      api.txt(hit[2], 480, 491, hit[2].length > 20 ? 22 : 25, PALETTE.W, 'center', sw - 36);
    }

    // Bottom golden progress bar
    api.rect(30, 528, 900, 4, PALETTE.I, 2);
    api.rect(30, 528, Math.max(4, (t / total) * 900), 4, PALETTE.Y, 2);

    // Subtle fade-in / fade-out
    const fadeIn = t < 0.2 ? 1 - clamp(t / 0.2) : 0;
    const fadeOut = t > total - 0.32 ? clamp((t - (total - 0.32)) / 0.32) : 0;
    const blackOp = Math.max(fadeIn, fadeOut);
    if (blackOp > 0.002) {
      api.rect(0, 0, 960, 540, `rgba(11,14,22,${blackOp.toFixed(3)})`);
    }
  };

  window.__qa = (x) => { qaMode = Boolean(x); };
  window.TOTAL = total;
  window.__duration = total;

  if (document.fonts && document.fonts.ready) {
    try { await document.fonts.ready; } catch {}
  }
  window.renderAt(0);
  window.__ready = true;
}

boot().catch((err) => {
  console.error('[flat_canvas_host boot error]', err);
  window.__bootError = String(err && err.stack ? err.stack : err);
});
