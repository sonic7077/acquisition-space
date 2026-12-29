/* markmap 讲解样片播放器 v4：确定性 seek(t)
   相机推近（不淡入淡出/不变淡）+ 手绘层（multiply）+ 便签/画笔层（normal）+ 字幕条
   笔迹：circle / underline / highlight / mark(cross|check|star) / num / label / brace / arrow / strike / sticky */
(async function () {
  const layout = window.__LAYOUT__;
  const TL = window.__TIMELINE__;
  const W = TL.meta.width, H = TL.meta.height;
  const view = TL.meta.view || { left: 130, right: 130, top: 40, bottom: 40 };
  const AX = view.left + (W - view.left - view.right) / 2;
  const AY = view.top + (H - view.top - view.bottom) / 2;
  const nodes = layout.nodes;
  const shotList = TL.shots;
  const strokeList = TL.strokes;
  const NS = 'http://www.w3.org/2000/svg';
  const HF = '"Hannotate SC","HanziPen SC","Kaiti SC","STKaiti","KaiTi","SimKai","Long Cang","ZCOOL XiaoWei","Noto Sans SC Variable","Noto Sans CJK SC","Microsoft YaHei",cursive';

  const waitFor = (fn, timeout = 15000) => new Promise((res, rej) => {
    const t0 = performance.now();
    (function loop() {
      let v = null;
      try { v = fn(); } catch (e) {}
      if (v) return res(v);
      if (performance.now() - t0 > timeout) return rej(new Error('wait timeout'));
      requestAnimationFrame(loop);
    })();
  });

  const mv = await waitFor(() => document.querySelector('markmap-view'));
  const svg = await waitFor(() => {
    const sr = mv.shadowRoot;
    return sr && sr.querySelector('svg g[data-node-id]') ? sr.querySelector('svg') : null;
  });
  const sr = mv.shadowRoot;
  const topG = svg.querySelector(':scope > g');

  // 隐藏 markmap 自带工具条，禁用交互，并注入本地中文字体以保证 Linux/macOS 渲染一致
  const st = document.createElement('style');
  st.textContent = (window.__MARKMAP_FONT_CSS__ ? window.__MARKMAP_FONT_CSS__ + '\n' : '') + '.markmap-toolbar{display:none!important} svg{cursor:default!important}';
  sr.appendChild(st);
  if (document.fonts && document.fonts.ready) {
    await document.fonts.ready.catch(() => {});
  }
  document.querySelectorAll('.markmap-toolbar').forEach(e => { e.style.display = 'none'; });
  mv.style.pointerEvents = 'none';
  document.documentElement.style.overflow = 'hidden';
  document.body.style.overflow = 'hidden';
  document.body.style.margin = '0';
  document.body.style.background = '#ffffff';

  const mkSVG = (id, blend, z) => {
    const s = document.createElementNS(NS, 'svg');
    s.setAttribute('id', id);
    s.setAttribute('width', W); s.setAttribute('height', H);
    s.setAttribute('viewBox', `0 0 ${W} ${H}`);
    s.style.cssText = `position:fixed;left:0;top:0;width:${W}px;height:${H}px;pointer-events:none;z-index:${z};overflow:visible;${blend ? 'mix-blend-mode:multiply;' : ''}`;
    document.body.appendChild(s);
    return s;
  };

  // 手绘层（multiply：荧光笔压字不挡字）
  const overlay = mkSVG('penOverlay', true, 9999);
  const defs = document.createElementNS(NS, 'defs');
  overlay.appendChild(defs);
  const inkG = document.createElementNS(NS, 'g');
  inkG.setAttribute('id', 'inkLayer');
  overlay.appendChild(inkG);

  // 便签 / 画笔层（normal：便签不透明，画笔颜色准确）
  const uiOverlay = mkSVG('uiOverlay', false, 10000);
  const stickyG = document.createElementNS(NS, 'g');
  stickyG.setAttribute('id', 'stickyLayer');
  uiOverlay.appendChild(stickyG);
  const penG = document.createElementNS(NS, 'g');
  penG.setAttribute('id', 'penLayer');
  uiOverlay.appendChild(penG);

  // 字幕条
  const subCfg = TL.meta.subtitles;
  let subEl = null;
  if (subCfg && TL.subtitles && TL.subtitles.length) {
    subEl = document.createElement('div');
    subEl.id = 'subtitleBar';
    subEl.style.cssText = `position:fixed;left:50%;bottom:${subCfg.bottom ?? 34}px;transform:translateX(-50%);max-width:1660px;padding:9px 34px 11px;border-radius:14px;background:rgba(28,30,38,0.84);color:#ffffff;font-family:"PingFang SC","Hiragino Sans GB","Noto Sans SC Variable","Noto Sans CJK SC","Microsoft YaHei",sans-serif;font-size:${subCfg.size || 42}px;font-weight:600;line-height:1.35;letter-spacing:0.5px;text-align:center;white-space:normal;z-index:100001;pointer-events:none;box-sizing:border-box;display:none;`;
    document.body.appendChild(subEl);
  }

  // 资质名片（2026-12-29 定稿：左下角常驻，和字幕条同一条底部安全带；不随相机移动）
  const badgeCfg = TL.meta.badge;
  if (badgeCfg && badgeCfg.enabled !== false && (badgeCfg.name || badgeCfg.license_no)) {
    const esc = s => String(s || '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    const bb = document.createElement('div');
    bb.id = 'certBadge';
    const posCss = badgeCfg.pos === 'bottom-right' ? `right:${badgeCfg.left ?? 40}px;` : `left:${badgeCfg.left ?? 40}px;`;
    bb.style.cssText = `position:fixed;${posCss}bottom:${badgeCfg.bottom ?? 34}px;z-index:100002;padding:10px 18px 11px 12px;border-radius:12px;background:rgba(28,30,38,0.84);border:1.5px solid rgba(214,169,87,0.72);box-shadow:0 3px 10px rgba(0,0,0,0.22);font-family:"PingFang SC","Hiragino Sans GB","Noto Sans SC Variable","Noto Sans CJK SC","Microsoft YaHei",sans-serif;line-height:1.25;pointer-events:none;box-sizing:border-box;`;
    const rows = [];
    rows.push(`<div style="font-size:25px;font-weight:700;color:#fff;letter-spacing:.5px;white-space:nowrap">${esc(badgeCfg.name)}${badgeCfg.role ? `<span style="font-size:19px;font-weight:500;color:#c9ced9"> · ${esc(badgeCfg.role)}</span>` : ''}</div>`);
    if (badgeCfg.org) rows.push(`<div style="font-size:17px;font-weight:400;color:#b9bfcb;margin-top:3px;white-space:nowrap">${esc(badgeCfg.org)}</div>`);
    if (badgeCfg.license_no) rows.push(`<div style="font-size:15px;font-weight:400;color:#9aa1b0;margin-top:2px;letter-spacing:.3px;white-space:nowrap">执业证号 ${esc(badgeCfg.license_no)}</div>`);
    bb.innerHTML = `<div style="display:flex;align-items:center;gap:10px"><div style="width:3px;align-self:stretch;border-radius:2px;background:linear-gradient(180deg,#e7bf6a,#c9973f)"></div><div>${rows.join('')}</div></div>`;
    document.body.appendChild(bb);
  }

  // 节点 DOM 句柄
  const nodeEls = new Map();
  for (const g of topG.querySelectorAll('g[data-node-id]')) {
    const id = g.getAttribute('data-node-id');
    if (!nodeEls.has(id)) nodeEls.set(id, []);
    nodeEls.get(id).push(g);
  }

  // 每条笔迹的 SVG 元素
  const strokeEls = [];
  for (const s of strokeList) {
    const rec = { s, paths: [], total: 0, text: null, sticky: null };
    if (s.kind === 'sticky') {
      const ang = s.rotate || 0;
      const cx = s.box.x + s.box.w / 2, cy = s.box.y + s.box.h / 2;
      const rot = `rotate(${ang} ${cx} ${cy})`;
      const bg = document.createElementNS(NS, 'g');
      const shadow = document.createElementNS(NS, 'rect');
      shadow.setAttribute('x', s.box.x + 4); shadow.setAttribute('y', s.box.y + 5);
      shadow.setAttribute('width', s.box.w); shadow.setAttribute('height', s.box.h);
      shadow.setAttribute('rx', 5); shadow.setAttribute('fill', 'rgba(50,40,15,0.22)');
      shadow.setAttribute('transform', rot);
      const tail = document.createElementNS(NS, 'polygon');
      tail.setAttribute('points', s.tail.map(p => p[0] + ',' + p[1]).join(' '));
      tail.setAttribute('fill', s.paperColor); tail.setAttribute('stroke', s.plus);
      tail.setAttribute('stroke-width', 1.4); tail.setAttribute('stroke-linejoin', 'round');
      tail.setAttribute('transform', rot);
      const note = document.createElementNS(NS, 'rect');
      note.setAttribute('x', s.box.x); note.setAttribute('y', s.box.y);
      note.setAttribute('width', s.box.w); note.setAttribute('height', s.box.h);
      note.setAttribute('rx', 4); note.setAttribute('fill', s.paperColor);
      note.setAttribute('stroke', s.plus); note.setAttribute('stroke-width', 1.4);
      note.setAttribute('transform', rot);
      bg.append(shadow, tail, note);
      bg.style.display = 'none';
      stickyG.appendChild(bg);
      const texts = [];
      for (let j = 0; j < s.lines.length; j++) {
        const clip = document.createElementNS(NS, 'clipPath');
        clip.setAttribute('id', `sclip-${s.i}-${j}`);
        const r = document.createElementNS(NS, 'rect');
        r.setAttribute('x', s.x - 4);
        r.setAttribute('y', s.y + j * s.lineH - s.size * 1.05);
        r.setAttribute('height', s.size * 1.6);
        r.setAttribute('width', 0);
        clip.appendChild(r);
        defs.appendChild(clip);
        const t = document.createElementNS(NS, 'text');
        t.textContent = s.lines[j];
        t.setAttribute('x', s.x);
        t.setAttribute('y', s.y + j * s.lineH);
        t.setAttribute('font-size', s.size);
        t.setAttribute('font-family', HF);
        t.setAttribute('font-weight', '700');
        t.setAttribute('fill', s.inkColor);
        t.setAttribute('transform', rot);
        t.setAttribute('clip-path', `url(#sclip-${s.i}-${j})`);
        t.style.opacity = '0';
        stickyG.appendChild(t);
        texts.push({ el: t, clipRect: r, textW: 0, chars: s.lines[j].length });
      }
      rec.sticky = { bg, texts, cx, cy };
      strokeEls.push(rec);
      continue;
    }

    if (s.paths) {
      for (const pts of s.paths) {
        const p = document.createElementNS(NS, 'path');
        p.setAttribute('d', 'M' + pts.map(pt => pt[0] + ',' + pt[1]).join(' L'));
        p.setAttribute('fill', 'none');
        p.setAttribute('stroke', s.color);
        p.setAttribute('stroke-width', s.width);
        p.setAttribute('stroke-linecap', 'round');
        p.setAttribute('stroke-linejoin', 'round');
        p.setAttribute('stroke-opacity', s.opacity ?? 1);
        p.style.opacity = '0';
        inkG.appendChild(p);
        const len = p.getTotalLength();
        rec.paths.push({ el: p, len, off: rec.total });
        rec.total += len;
      }
    }
    if (s.kind === 'num' || s.kind === 'label' || s.kind === 'brace') {
      if (s.kind === 'brace' && !s.text) { strokeEls.push(rec); continue; }
      const isNum = s.kind === 'num';
      const isEnd = s.textAnchor === 'end';
      const clip = document.createElementNS(NS, 'clipPath');
      clip.setAttribute('id', 'clip-' + s.i);
      const r = document.createElementNS(NS, 'rect');
      if (isNum) {
        r.setAttribute('x', s.x - 14);
        r.setAttribute('y', s.y - s.size * 1.05);
        r.setAttribute('height', s.size * 1.9);
      } else {
        r.setAttribute('x', isEnd ? s.x : s.x - 3);
        r.setAttribute('y', s.y - s.size * 1.25);
        r.setAttribute('height', s.size * 1.75);
      }
      r.setAttribute('width', 0);
      clip.appendChild(r);
      defs.appendChild(clip);
      const t = document.createElementNS(NS, 'text');
      t.textContent = s.text;
      t.setAttribute('x', s.x);
      t.setAttribute('y', isNum ? s.y + s.size * 0.36 : s.y);
      t.setAttribute('text-anchor', isNum ? 'middle' : (isEnd ? 'end' : 'start'));
      t.setAttribute('font-size', s.size);
      t.setAttribute('font-family', HF);
      t.setAttribute('font-weight', '700');
      t.setAttribute('fill', s.color);
      if (!isNum) {   // 白色描边打底，压在线条上也看得清
        t.setAttribute('stroke', '#ffffff');
        t.setAttribute('stroke-width', 5);
        t.setAttribute('stroke-linejoin', 'round');
        t.setAttribute('stroke-opacity', 0.88);
        t.setAttribute('paint-order', 'stroke');
      }
      t.setAttribute('transform', `rotate(${s.rotate || 0} ${s.x} ${s.y})`);
      t.setAttribute('clip-path', `url(#clip-${s.i})`);
      t.style.opacity = '0';
      inkG.appendChild(t);
      rec.text = t; rec.clipRect = r; rec.textW = 0; rec.isNum = isNum; rec.isEnd = isEnd;
    }
    strokeEls.push(rec);
  }
  for (const rec of strokeEls) {
    if (rec.text) rec.textW = rec.text.getComputedTextLength();
    if (rec.sticky) for (const tx of rec.sticky.texts) tx.textW = tx.el.getComputedTextLength();
  }

  // 画笔光标（屏幕坐标系）
  const pen = document.createElementNS(NS, 'g');
  pen.innerHTML = `
    <ellipse cx="-4" cy="10" rx="20" ry="6" fill="rgba(0,0,0,0.10)" transform="rotate(30)"/>
    <path d="M0,0 L-6.5,-17 L6.5,-17 Z" fill="#E0413A"/>
    <path d="M0,0 L-2.2,-7 L2.2,-7 Z" fill="#7a1c19"/>
    <rect x="-8" y="-64" width="16" height="48" rx="5" fill="#2e3140"/>
    <rect x="-8" y="-64" width="16" height="10" rx="5" fill="#454a61"/>
    <rect x="-8.5" y="-31" width="17" height="7" rx="2.5" fill="#E0413A"/>
    <rect x="-7" y="-68" width="14" height="6" rx="3" fill="#1f2230"/>`;
  pen.style.opacity = '0';
  pen.style.display = 'none';
  penG.appendChild(pen);

  const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
  const easeInOutCubic = p => p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2;
  const easeInOutSine = p => -(Math.cos(Math.PI * p) - 1) / 2;

  const keepSets = shotList.map(s => s.keep == null ? null : new Set(s.keep));

  function camState(t) {
    let i = 0;
    for (let k = 0; k < shotList.length; k++) if (shotList[k].t <= t) i = k;
    const cur = shotList[i];
    if (i === 0 || cur.dur <= 0) return { i, e: 1, cur, prev: i > 0 ? shotList[i - 1] : cur };
    const prev = shotList[i - 1];
    const p = clamp((t - cur.t) / cur.dur);
    return { i, e: easeInOutCubic(p), cur, prev };
  }
  function poseAt(t) {
    const { e, cur, prev } = camState(t);
    const z = Math.exp(Math.log(prev.zoom) * (1 - e) + Math.log(cur.zoom) * e);
    return { cx: prev.cx + (cur.cx - prev.cx) * e, cy: prev.cy + (cur.cy - prev.cy) * e, zoom: z };
  }
  function applyCamera(t) {
    const pose = poseAt(t);
    const tr = `translate(${(AX - pose.cx * pose.zoom).toFixed(3)} ${(AY - pose.cy * pose.zoom).toFixed(3)}) scale(${pose.zoom.toFixed(5)})`;
    topG.setAttribute('transform', tr);
    inkG.setAttribute('transform', tr);
    stickyG.setAttribute('transform', tr);
  }
  function toScreen(pt, pose) {
    return [AX + (pt[0] - pose.cx) * pose.zoom, AY + (pt[1] - pose.cy) * pose.zoom];
  }

  function setPathText(rec, s, tp, visible) {
    rec.text.style.opacity = visible ? '1' : '0';
    const w = rec.textW * tp + 3;
    if (rec.isEnd) rec.clipRect.setAttribute('x', s.x - rec.textW - 3);
    else if (!rec.isNum) rec.clipRect.setAttribute('x', s.x - 3);
    rec.clipRect.setAttribute('width', Math.max(0, w));
  }

  function ridePaths(active, pe) {
    const remain = pe * active.total;
    let k = active.paths.length - 1, local = 1;
    for (let j = 0; j < active.paths.length; j++) {
      const sp = active.paths[j];
      if (remain <= sp.off + sp.len) { k = j; local = clamp((remain - sp.off) / sp.len); break; }
    }
    const el = active.paths[k].el;
    const L = active.paths[k].len;
    const at = el.getPointAtLength(local * L);
    return [at.x, at.y];
  }

  window.__duration = TL.meta.videoDuration;
  window.__ready = false;
  window.__seek = function (t) {
    const pose = poseAt(t);
    applyCamera(t);

    for (const rec of strokeEls) {
      const s = rec.s;
      const t0 = s.t0, t1 = s.t1;
      const p = clamp((t - t0) / (t1 - t0));
      const vis = t >= t0;

      if (s.kind === 'sticky') {
        const stk = rec.sticky;
        const pop = s.popDur || 0.16;
        const tStart = t0 + pop;
        if (!vis) {
          stk.bg.style.display = 'none';
          for (const tx of stk.texts) tx.el.style.opacity = '0';
          continue;
        }
        stk.bg.style.display = '';
        const u = clamp((t - t0) / pop);
        const c1 = 1.4, c3 = c1 + 1;
        const e = 1 + c3 * Math.pow(u - 1, 3) + c1 * Math.pow(u - 1, 2);
        const k = 0.86 + 0.14 * e;
        stk.bg.setAttribute('transform', `translate(${stk.cx} ${stk.cy}) scale(${k.toFixed(4)}) translate(${-stk.cx} ${-stk.cy})`);
        const tp = clamp((t - tStart) / (s.textDur || 0.6));
        let prog = tp * s.charCount, acc = 0;
        for (const tx of stk.texts) {
          const local = clamp((prog - acc) / tx.chars);
          acc += tx.chars;
          tx.el.style.opacity = local > 0 ? '1' : '0';
          tx.clipRect.setAttribute('width', Math.max(0, tx.textW * local + 3));
        }
        continue;
      }

      if (s.kind === 'num') {
        const pn = clamp((t - t0) / (t1 - t0));
        const pe = easeInOutSine(pn);
        const ringP = clamp(pe / 0.52);
        const sp = rec.paths[0];
        sp.el.style.strokeDasharray = `${sp.len} ${sp.len}`;
        sp.el.style.strokeDashoffset = sp.len * (1 - ringP);
        sp.el.style.opacity = vis ? '1' : '0';
        const tp = clamp((pe - 0.48) / 0.52);
        rec.text.style.opacity = vis ? '1' : '0';
        rec.clipRect.setAttribute('width', Math.max(0, 28 * tp));
        continue;
      }

      if (s.kind === 'label') {
        const pe = easeInOutSine(p);
        rec.text.style.opacity = vis ? '1' : '0';
        rec.clipRect.setAttribute('width', Math.max(0, rec.textW * pe + 3));
        continue;
      }

      if (s.paths) {
        if (s.kind === 'brace' && s.text) {
          const pd = s.pathDur || (t1 - t0) * 0.5;
          const pathP = easeInOutSine(clamp((t - t0) / pd));
          for (const sp of rec.paths) {
            const local = clamp((pathP * rec.total - sp.off) / sp.len);
            sp.el.style.strokeDasharray = `${sp.len} ${sp.len}`;
            sp.el.style.strokeDashoffset = sp.len * (1 - local);
            sp.el.style.opacity = vis ? '1' : '0';
          }
          const tp = easeInOutSine(clamp((t - t0 - pd) / (s.textDur || 0.5)));
          setPathText(rec, s, tp, vis);
        } else {
          const pe = easeInOutSine(p);
          for (const sp of rec.paths) {
            const local = clamp((pe * rec.total - sp.off) / sp.len);
            sp.el.style.strokeDasharray = `${sp.len} ${sp.len}`;
            sp.el.style.strokeDashoffset = sp.len * (1 - local);
            sp.el.style.opacity = vis ? '1' : '0';
          }
        }
      }
    }

    // 字幕条（硬切，不淡入淡出）
    if (subEl) {
      let cur = null;
      const subs = TL.subtitles;
      for (let i = 0; i < subs.length; i++) if (t >= subs[i].t0 && t < subs[i].t1) { cur = subs[i]; break; }
      if (cur) {
        if (subEl.textContent !== cur.text) subEl.textContent = cur.text;
        subEl.style.display = 'block';
      } else subEl.style.display = 'none';
    }

    // 画笔光标
    let active = null;
    for (const rec of strokeEls) {
      const s = rec.s;
      if (t >= s.t0 - 0.30 && t <= s.t1 + 0.22) active = rec;
    }
    if (!active) { pen.style.display = 'none'; pen.style.opacity = '0'; return; }
    const s = active.s;
    let pt = null, alpha = 1;
    if (s.kind === 'num') {
      const pn = clamp((t - s.t0) / (s.t1 - s.t0));
      const pe = easeInOutSine(pn);
      if (pe < 0.5) {
        const el = active.paths[0].el, L = active.paths[0].len;
        const at = el.getPointAtLength(clamp(pe / 0.5) * L);
        pt = [at.x, at.y];
      } else {
        const tp = clamp((pe - 0.48) / 0.52);
        pt = [s.x - 8 + 16 * tp, s.y - s.size * 0.15];
      }
      if (t < s.t0) {
        const lead = 1 - clamp((t - (s.t0 - 0.30)) / 0.30);
        alpha = clamp((t - (s.t0 - 0.30)) / 0.14);
        pt = [pt[0] + 70 * lead, pt[1] + 46 * lead];
      }
    } else if (s.kind === 'label') {
      const pe = easeInOutSine(clamp((t - s.t0) / (s.t1 - s.t0)));
      pt = [s.x + active.textW * pe, s.y - s.size * 0.28];
      if (t < s.t0 || alpha < 1) {
        const lead = 1 - clamp((t - (s.t0 - 0.30)) / 0.30);
        alpha = clamp((t - (s.t0 - 0.30)) / 0.14);
        pt = [pt[0] + 70 * lead, pt[1] + 46 * lead];
      }
    } else if (s.kind === 'sticky') {
      const tStart = s.t0 + (s.popDur || 0.16);
      const tp = easeInOutSine(clamp((t - tStart) / (s.textDur || 0.6)));
      const prog = tp * s.charCount;
      let acc = 0, line = 0, inLine = 0;
      for (let j = 0; j < s.lines.length; j++) {
        const len = s.lines[j].length;
        if (prog <= acc + len || j === s.lines.length - 1) { line = j; inLine = clamp(prog - acc, 0, len); break; }
        acc += len;
      }
      pt = [s.x + inLine * s.size * 1.02, s.y + line * s.lineH - s.size * 0.28];
      if (t < s.t0) {
        const lead = 1 - clamp((t - (s.t0 - 0.30)) / 0.30);
        alpha = clamp((t - (s.t0 - 0.30)) / 0.14);
        pt = [pt[0] + 70 * lead, pt[1] + 46 * lead];
      }
    } else if (s.kind === 'brace' && s.text) {
      const pd = s.pathDur || (s.t1 - s.t0) * 0.5;
      if (t < s.t0 + pd) {
        const pe = easeInOutSine(clamp((t - s.t0) / pd));
        pt = ridePaths(active, pe);
      } else {
        const tp = easeInOutSine(clamp((t - s.t0 - pd) / (s.textDur || 0.5)));
        const x = active.isEnd ? s.x - active.textW * (1 - tp) : s.x + active.textW * tp;
        pt = [x, s.y - s.size * 0.28];
      }
      if (t < s.t0) {
        const lead = 1 - clamp((t - (s.t0 - 0.30)) / 0.30);
        alpha = clamp((t - (s.t0 - 0.30)) / 0.14);
        pt = [pt[0] + 70 * lead, pt[1] + 46 * lead];
      }
    } else {
      const pe = easeInOutSine(clamp((t - s.t0) / (s.t1 - s.t0)));
      pt = ridePaths(active, pe);
      if (t < s.t0) {
        const lead = 1 - clamp((t - (s.t0 - 0.30)) / 0.30);
        alpha = clamp((t - (s.t0 - 0.30)) / 0.14);
        pt = [pt[0] + 70 * lead, pt[1] + 46 * lead];
      }
    }
    if (t > s.t1) {
      const tail = clamp((t - s.t1) / 0.22);
      alpha = 1 - tail;
      pt = [pt[0] + 5 * tail, pt[1] + 4 * tail];
    }
    const [sx, sy] = toScreen(pt, pose);
    pen.style.display = '';
    pen.style.opacity = alpha.toFixed(3);
    pen.setAttribute('transform', `translate(${sx.toFixed(2)} ${sy.toFixed(2)}) rotate(42)`);
  };

  window.__seek(0);
  window.__ready = true;
})();