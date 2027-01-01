// flat_player.js — Data-driven Flat Vector Explainer player (1920x1080@30fps, stagekit-texture).
// Driven entirely by window.__FLAT_PLAN__ (or ./plan.json); ZERO hardcoded third-party broker names.
import { S, text, roundRect, group, clamp, lerp, easeOutCubic } from '../stagekit/lib.js';
import { makeSubtitle } from '../stagekit/ui.js';
import { grainPattern } from '../stagekit/film/fx.js';
import { huazi, callout, burst, ring, sparks } from '../stagekit/film/typo.js';
import { STAGE_MAKERS } from './flat_stages.js';

const W = 1920, H = 1080;
const root = document.getElementById('root');
const defs = document.getElementById('defs');
defs.innerHTML = `<filter id="blur18"><feGaussianBlur stdDeviation="18"/></filter>
<filter id="blur2" x="-5%" y="-5%" width="110%" height="110%"><feGaussianBlur stdDeviation="2.2"/></filter>`;

const STAGE_GRADES = {
  service_window: ['#ffd9a3', 0.24],
  night_desk: ['#2a3f86', 0.34],
  notice_board: ['#bfe6ff', 0.22],
  lecture_hall: ['#ffc97e', 0.24],
  money_table: ['#ffe1b0', 0.20],
};

function clampCam(cam) {
  const k = Math.max(1, Math.min(2.2, Number(cam?.k) || 1));
  const hw = 960 / k, hh = 540 / k;
  const cx = Math.min(1920 - hw, Math.max(hw, Number(cam?.cx) || 960));
  const cy = Math.min(1080 - hh, Math.max(hh, Number(cam?.cy) || 540));
  return { cx, cy, k };
}

function camTransform(cam0) {
  const { cx, cy, k } = clampCam(cam0);
  if (Math.abs(k - 1) < 1e-6 && Math.abs(cx - 960) < 0.5 && Math.abs(cy - 540) < 0.5) return '';
  return `translate(960 540) scale(${k.toFixed(4)}) translate(${(-cx).toFixed(2)} ${(-cy).toFixed(2)})`;
}

function makeSegHUD(badge, bp = null) {
  const accent = (bp && bp.primary) || '#f0c25c';
  const pillText = (bp && bp.primary) ? '#ffffff' : '#20263a';
  const g = group({ transform: 'translate(36 30)' });
  const hasOwner = Boolean(badge && (badge.name || badge.role));
  if (hasOwner) {
    const name = String(badge.name || '').slice(0, 12);
    const role = String(badge.industry || badge.role || '').slice(0, 16);
    const nameSize = name.length > 9 ? 24 : name.length > 7 ? 28 : 32;
    g.appendChild(roundRect(0, 0, 444, 108, 14, 'rgba(12,14,20,0.82)'));
    g.appendChild(roundRect(0, 0, 8, 108, 4, accent));
    g.appendChild(text(name || '主讲顾问', { x: 26, y: 46, size: nameSize, fill: '#ffffff', weight: 800, anchor: 'start', letter: 1 }));
    if (role) {
      g.appendChild(text(role, { x: 26, y: 84, size: 21, fill: '#c9d0de', weight: 500, anchor: 'start' }));
    }
    g.appendChild(roundRect(306, 18, 124, 40, 20, accent));
    const v = text('01', { x: 368, y: 46, size: 22, fill: pillText, weight: 800, anchor: 'middle', letter: 1 });
    g.appendChild(v);
    let last = null;
    return { node: g, set(s) { if (s === last) return; last = s; v.textContent = s; } };
  }
  // Compact chapter pill when no owner persona is configured (zero hardcoded third-party name!)
  g.appendChild(roundRect(0, 0, 214, 58, 29, 'rgba(12,14,20,0.80)'));
  g.appendChild(roundRect(8, 8, 14, 42, 7, accent));
  const v = text('第 01 幕', { x: 118, y: 39, size: 25, fill: '#f8fafc', weight: 800, anchor: 'middle', letter: 1 });
  g.appendChild(v);
  let last = null;
  return { node: g, set(s) { if (s === last) return; last = s; v.textContent = s; } };
}

function makePotHUD(topicLabel, bp = null) {
  const accent = (bp && (bp.accentLight || bp.primary)) || '#f0c25c';
  const g = group({ transform: 'translate(1474 30)' });
  g.appendChild(roundRect(0, 0, 410, 108, 10, 'rgba(12,14,20,0.80)'));
  if (bp && bp.primary) {
    g.appendChild(roundRect(0, 0, 8, 108, 4, bp.primary));
  }
  const topLabel = String(topicLabel || '核心拆解').replace(/[…]+$/g, '').slice(0, 14);
  g.appendChild(text(topLabel, { x: 20, y: 34, size: 19, fill: '#cbd5e1', weight: 500, anchor: 'start' }));
  const v = text('', { x: 20, y: 84, size: 36, fill: accent, weight: 800, anchor: 'start', letter: 1 });
  g.appendChild(v);
  let last = null;
  return {
    node: g,
    set(s) {
      const txt = String(s || '').replace(/[…]+$/g, '').slice(0, 9);
      if (txt === last) return;
      last = txt;
      v.textContent = txt;
      const sz = txt.length > 7 ? 26 : txt.length > 5 ? 30 : 36;
      v.setAttribute('font-size', String(sz));
    },
  };
}

function buildOverlay(ov) {
  if (!ov || !ov.kind) return null;
  const at = Number(ov.at) || 0.35;
  const until = Number(ov.until) || 2.4;
  if (ov.kind === 'huazi') {
    return huazi(String(ov.text || '').replace(/[…]+$/g, '').slice(0, 8), Number(ov.x) || 740, Number(ov.y) || 300, {
      at, until, size: Number(ov.size) || 74, rot: Number(ov.rot) || -3, letter: 4,
    });
  }
  if (ov.kind === 'callout') {
    return callout({
      text: String(ov.text || '').replace(/[…]+$/g, '').slice(0, 8),
      x: Number(ov.x) || 1140, y: Number(ov.y) || 385,
      toX: Number(ov.toX) || 1140, toY: Number(ov.toY) || 505,
      at, until, size: Number(ov.size) || 36,
    });
  }
  if (ov.kind === 'burst') {
    return burst(Number(ov.x) || 1150, Number(ov.y) || 530, {
      ch: String(ov.ch || '!').slice(0, 2), at, until, r: Number(ov.r) || 54, rot: Number(ov.rot) || -6,
    });
  }
  if (ov.kind === 'ring') {
    return ring(Number(ov.x) || 1000, Number(ov.y) || 440, Number(ov.rx) || 88, Number(ov.ry) || 56, {
      at, loops: 2, dur: 0.78, color: ov.color || '#ff8b5b',
    });
  }
  if (ov.kind === 'sparks') {
    return sparks(Number(ov.x) || 940, Number(ov.y) || 720, {
      at, dur: 0.65, n: 8, r0: 56, r1: 98, sw: 6, color: ov.color || '#ffcf6a',
    });
  }
  return null;
}

async function boot() {
  let plan = window.__FLAT_PLAN__;
  if (!plan) {
    const resp = await fetch('./plan.json');
    plan = await resp.json();
  }
  const layers = group({});
  root.appendChild(layers);

  const bp = plan.brand_palette && plan.brand_palette.primary ? plan.brand_palette : null;
  const segHUD = makeSegHUD(plan.badge || null, bp);
  const potHUD = makePotHUD(plan.topic || plan.title || '平涂拆解', bp);
  const sub = makeSubtitle();

  // Paper grain overlay above scenes, below HUD
  const grain = S('rect', { x: 0, y: 0, width: W, height: H, fill: grainPattern(), opacity: 0.55 });
  root.appendChild(grain);
  root.appendChild(segHUD.node);
  root.appendChild(potHUD.node);
  root.appendChild(sub.node);

  // Build unique scene instances per scene_group so continuous multi-angle shots share animation state
  const planTheme = plan.theme || 'warm_study';
  const shots = (plan.shots || []).map((raw, i) => {
    const stageKey = raw.stage;
    if (!Object.hasOwn(STAGE_MAKERS, stageKey)) throw new Error('未知平涂舞台：' + stageKey);
    const maker = STAGE_MAKERS[stageKey];
    const obj = maker({ ...(raw.props || {}), _planTheme: planTheme, _brandPalette: bp });
    const camG = group({ transform: camTransform(raw.cam) });
    camG.appendChild(obj.node);
    const ovList = (raw.overlays || []).map(buildOverlay).filter(Boolean);
    ovList.forEach(o => camG.appendChild(o.node));
    const grade = bp ? [bp.primary, stageKey === 'object_scene' || stageKey === 'process_map' ? 0.14 : 0.28] : STAGE_GRADES[stageKey];
    if (grade) {
      const gr = S('rect', { x: 0, y: 0, width: W, height: H, fill: grade[0], opacity: grade[1] });
      gr.style.mixBlendMode = 'soft-light';
      camG.appendChild(gr);
    }
    const wrap = group({ opacity: '0' });
    wrap.appendChild(camG);
    layers.appendChild(wrap);
    return {
      ...raw,
      from: Number(raw.from) || 0,
      to: Number(raw.to) || 1,
      sceneAt: Number(raw.sceneAt ?? raw.from) || 0,
      trans: raw.trans || 'cut',
      tab: raw.tab || `镜 ${String(i + 1).padStart(2, '0')}`,
      pot: raw.pot || '',
      obj,
      camG,
      ovList,
      wrap,
    };
  });

  const subs = (plan.subtitles || []).map(row => [Number(row[0]) || 0, Number(row[1]) || 0, String(row[2] || '')]);
  const total = Math.max(1, Number(plan.duration) || (shots.length ? shots[shots.length - 1].to : 5));
  window.TOTAL = total;
  window.__duration = total;
  window.__tl = shots;

  const chapters = Array.isArray(plan.chapters) ? plan.chapters : [];
  const progTrack = roundRect(60, 1058, 1800, 8, 4, 'rgba(16,34,53,0.45)');
  const progFill = roundRect(60, 1058, 1, 8, 4, (bp && bp.primary) || '#ffca56');
  root.appendChild(progTrack);
  root.appendChild(progFill);

  const black = S('rect', { x: 0, y: 0, width: W, height: H, fill: '#0b0c10', opacity: 0 });
  root.appendChild(black);

  const clamp01 = v => Math.min(1, Math.max(0, v));
  const lerpN = (a, b, k) => a + (b - a) * k;

  window.renderAt = function renderAt(t) {
    for (let i = 0; i < shots.length; i++) {
      const s = shots[i], next = shots[i + 1];
      const tr = s.trans, ntr = next ? next.trans : null;
      const Din = tr === 'dissolve' ? 0.28 : tr === 'zoom' ? 0.34 : tr === 'push' ? 0.32 : 0;
      const visFrom = s.from - Din;
      if (t < visFrom - 1e-6 || t > s.to + 1e-6) {
        s.wrap.setAttribute('opacity', '0');
        continue;
      }
      let op = 1, sc = 1, tx = 0;
      if (tr === 'dissolve') op = clamp01((t - visFrom) / 0.28);
      else if (tr === 'zoom') { const a = clamp01((t - visFrom) / 0.34); op = a; sc = 1.10 - 0.10 * easeOutCubic(a); }
      else if (tr === 'push') { const a = clamp01((t - visFrom) / 0.32); tx = 1920 * (1 - easeOutCubic(a)); }
      if (ntr === 'dissolve') op = Math.min(op, clamp01((s.to - t) / 0.28));
      else if (ntr === 'zoom') { const b = clamp01((s.to - t) / 0.2); op = Math.min(op, b); sc *= lerpN(0.92, 1, b); }
      s.wrap.setAttribute('opacity', op.toFixed(4));
      if (Math.abs(sc - 1) > 1e-4 || Math.abs(tx) > 0.1) {
        s.wrap.setAttribute('transform', `translate(${tx.toFixed(1)} 0) translate(960 540) scale(${sc.toFixed(4)}) translate(-960 -540)`);
      } else {
        s.wrap.removeAttribute('transform');
      }
      const sceneLocal = Math.max(0, t - s.sceneAt);
      const shotLocal = Math.max(0, t - s.from);
      s.obj.update(t, sceneLocal);
      for (const ov of s.ovList) ov.update(shotLocal);
    }

    const cur = shots.find(s => t >= s.from - 1e-6 && t < s.to) || shots[shots.length - 1];
    if (cur) {
      // Keep production notes and internal shot numbers out of the published picture.
      const directed = plan.source === 'ai_flat_storyboard';
      const owner = plan.badge && (plan.badge.name || plan.badge.role);
      const curChapIdx = chapters.reduce((acc, ch, ci) => (t >= Number(ch.from || 0) - 0.05 ? ci : acc), -1);
      const chapLabel = curChapIdx >= 0 ? `${String(curChapIdx + 1).padStart(2, '0')} ${String(chapters[curChapIdx].title || '').slice(0, 7)}` : cur.tab;
      segHUD.node.setAttribute('visibility', !directed || owner || curChapIdx >= 0 ? 'visible' : 'hidden');
      potHUD.node.setAttribute('visibility', (!directed || cur.pot) ? 'visible' : 'hidden');
      segHUD.set(owner ? (curChapIdx >= 0 ? `第 ${String(curChapIdx + 1).padStart(2, '0')} 章` : cur.tab) : chapLabel);
      potHUD.set(cur.pot);
    }
    progFill.setAttribute('width', Math.max(4, Math.min(1800, (t / total) * 1800)).toFixed(1));

    const hit = subs.find(([a, b]) => t >= a && t < b);
    if (hit && hit[2]) {
      sub.set(hit[2]);
      sub.node.setAttribute('opacity', '1');
    } else {
      sub.node.setAttribute('opacity', '0');
    }

    const fadeIn = t < 0.22 ? 1 - clamp01(t / 0.22) : 0;
    const fadeOut = t > total - 0.35 ? clamp01((t - (total - 0.35)) / 0.35) : 0;
    black.setAttribute('opacity', Math.max(fadeIn, fadeOut).toFixed(3));
  };

  if (document.fonts && document.fonts.ready) {
    try { await document.fonts.ready; } catch {}
  }
  window.renderAt(0);
  window.__ready = true;
}

boot().catch(err => {
  console.error('[flat_player boot error]', err);
  window.__bootError = String(err);
});
