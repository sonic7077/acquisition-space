/* Rich kit-native scene choreographer for all Lanshu HyperFrames styles (v1-v8, v10-v12).
 * Driven by structured AI/rule storyboard beats (layout: hero, compare, bars, number, formula,
 * steps, receipt, warning, chalk, journey, dialogue, summary). Story content enters only via
 * safe text nodes (never innerHTML). Every frame is a pure deterministic function of time t.
 */
(function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const SHAPES = {
    home: "M9 46 49 12 90 46 M19 41V88H80V41 M42 88V63H58V88",
    document: "M27 13H62L78 29V89H23V13Z M62 13V30H78 M34 45H67 M34 58H67 M34 71H59",
    money: "M18 32C18 11 81 11 81 32V68C81 88 18 88 18 68V32 M18 32C18 54 81 54 81 32 M18 51C18 72 81 72 81 51",
    health: "M42 17H58V41H82V58H58V83H42V58H17V41H42Z",
    shield: "M50 10 82 24V51Q78 75 50 90 22 75 18 51V24Z M34 50 46 63 67 37",
    clock: "M50 13A37 37 0 1 1 49.9 13 M50 27V52L66 61",
    people: "M50 17A13 13 0 1 1 49.9 17 M25 33A10 10 0 1 1 24.9 33 M75 33A10 10 0 1 1 74.9 33 M31 81V69Q31 52 50 52T69 69V81 M12 69Q12 58 24 57 M88 69Q88 58 76 57",
    map: "M12 24 37 15 61 25 87 16V76L61 85 37 75 12 85Z M37 15V75 M61 25V85 M21 62 50 38 75 55",
    light: "M35 70V60Q25 52 25 39A25 25 0 1 1 75 39Q75 52 65 60V70Z M38 81H62 M43 90H57",
  };

  // Authentic style tokens matching each upstream kit.css
  const THEMES = {
    "v1-editorial": {
      ink: "#1c1713", muted: "#6b5f52", accent: "#c23b2b", accent2: "#2c5f78",
      ok: "#2d6f4b", warn: "#b83c2a", surface: "rgba(255,252,245,0.92)",
      cardBg: "rgba(250,244,234,0.96)", border: "rgba(28,23,19,0.22)",
      dark: false, font: "'Noto Serif SC','Noto Sans SC',serif", mono: "'IBM Plex Mono',monospace",
    },
    "v2-signal": {
      ink: "#ecf6fb", muted: "#8db4c8", accent: "#c9f65a", accent2: "#4bc8e8",
      ok: "#7ef09b", warn: "#ff725c", surface: "rgba(17,31,40,0.88)",
      cardBg: "rgba(20,38,49,0.94)", border: "rgba(104,196,220,0.34)",
      dark: true, font: "'Noto Sans SC',sans-serif", mono: "'JetBrains Mono',monospace",
    },
    "v3-notebook": {
      ink: "#1f3f6e", muted: "#586c86", accent: "#c73c28", accent2: "#2a6a52",
      ok: "#2f7854", warn: "#c73c28", surface: "rgba(255,252,240,0.86)",
      cardBg: "rgba(255,250,235,0.92)", border: "rgba(39,88,146,0.30)",
      dark: false, font: "'Noto Serif SC','Long Cang',serif", mono: "'IBM Plex Mono',monospace",
    },
    "v4-paper": {
      ink: "#2d281f", muted: "#6d6250", accent: "#b84e2e", accent2: "#5e743c",
      ok: "#4e7c44", warn: "#b84e2e", surface: "rgba(252,243,225,0.94)",
      cardBg: "rgba(248,236,212,0.96)", border: "rgba(92,76,52,0.28)",
      dark: false, font: "'Noto Sans SC',sans-serif", mono: "'IBM Plex Mono',monospace",
    },
    "v5-comic": {
      ink: "#151622", muted: "#44485c", accent: "#e01f66", accent2: "#1d74e8",
      ok: "#179b5c", warn: "#e01f66", surface: "#fffdf3",
      cardBg: "#fff6cc", border: "#151622",
      dark: false, font: "'Smiley Sans','Noto Sans SC',sans-serif", mono: "'JetBrains Mono',monospace",
      comic: true,
    },
    "v7-drafting": {
      ink: "#edebe6", muted: "#b6b4ae", accent: "#ffd21e", accent2: "#7fc8f8",
      ok: "#7be0a0", warn: "#ff6b4a", surface: "rgba(20,20,22,0.92)",
      cardBg: "rgba(28,28,32,0.96)", border: "rgba(237,235,230,0.34)",
      dark: true, font: "'Noto Sans SC',sans-serif", mono: "'IBM Plex Mono',monospace",
    },
    "v8-chalkboard": {
      ink: "#f6f2e2", muted: "#c9d4c4", accent: "#f8df7c", accent2: "#9edbc4",
      ok: "#9be0a8", warn: "#f2917a", surface: "rgba(28,58,49,0.72)",
      cardBg: "rgba(33,66,56,0.82)", border: "rgba(244,238,214,0.42)",
      dark: true, font: "'ZCOOL XiaoWei','Noto Serif SC',serif", mono: "'IBM Plex Mono',monospace",
      chalk: true,
    },
    "v10-reasoning": {
      ink: "#e8f3ff", muted: "#9ab6d6", accent: "#88c8ff", accent2: "#b6a4ff",
      ok: "#7be6b4", warn: "#ff8c7a", surface: "rgba(22,44,72,0.84)",
      cardBg: "rgba(28,55,88,0.90)", border: "rgba(136,200,255,0.34)",
      dark: true, font: "'Noto Sans SC',sans-serif", mono: "'JetBrains Mono',monospace",
    },
    "v11-casefile": {
      ink: "#2b211a", muted: "#685542", accent: "#c43228", accent2: "#2e5c8a",
      ok: "#2f6b43", warn: "#c43228", surface: "rgba(251,246,232,0.94)",
      cardBg: "rgba(255,251,240,0.96)", border: "rgba(75,54,36,0.28)",
      dark: false, font: "'Noto Serif SC','Noto Sans SC',serif", mono: "'IBM Plex Mono',monospace",
    },
  };

  const clamp = (v) => Math.min(1, Math.max(0, v));
  const ease = (v) => 1 - (1 - clamp(v)) ** 3;
  const back = (v) => {
    const u = clamp(v);
    const c1 = 1.45, c3 = c1 + 1;
    return 1 + c3 * Math.pow(u - 1, 3) + c1 * Math.pow(u - 1, 2);
  };

  function el(tag, parent, styles, text) {
    const node = document.createElement(tag);
    if (styles) Object.assign(node.style, styles);
    if (text != null) node.textContent = String(text);
    if (parent) parent.appendChild(node);
    return node;
  }

  function svgEl(parent, tag, attrs) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, String(v));
    if (parent) parent.appendChild(node);
    return node;
  }

  function makeSvgIcon(motif, size, color) {
    const s = document.createElementNS(NS, "svg");
    s.setAttribute("viewBox", "0 0 100 100");
    s.setAttribute("width", String(size));
    s.setAttribute("height", String(size));
    s.style.flexShrink = "0";
    svgEl(s, "path", {
      d: SHAPES[motif] || SHAPES.light,
      fill: "none", stroke: color, "stroke-width": 6,
      "stroke-linecap": "round", "stroke-linejoin": "round",
    });
    return s;
  }

  function objectPalette(th) {
    return {
      ink: th.ink,
      white: th.dark ? "#f5eedc" : "#fffcf4",
      teal: th.accent2 || "#2a8c82",
      gold: "#e5a934",
      coral: th.warn || th.accent || "#d95b43",
      sky: "#5fa8dc",
    };
  }

  function interpTrack(track, elapsedMs) {
    if (!Array.isArray(track) || !track.length) return [0, 0, 0];
    const tMs = Math.max(0, Number(elapsedMs) || 0);
    if (tMs <= track[0][0]) return [track[0][1] || 0, track[0][2] || 0, track[0][3] || 0];
    for (let i = 0; i < track.length - 1; i++) {
      const a = track[i], b = track[i + 1];
      if (tMs <= b[0]) {
        const span = Math.max(1, b[0] - a[0]);
        let u = (tMs - a[0]) / span;
        u = u * u * (3 - 2 * u);
        return [
          a[1] + (b[1] - a[1]) * u,
          a[2] + (b[2] - a[2]) * u,
          a[3] + (b[3] - a[3]) * u,
        ];
      }
    }
    const last = track[track.length - 1];
    return [last[1] || 0, last[2] || 0, last[3] || 0];
  }

  function buildDrawnObjectSvg(obj, th, size) {
    const pal = objectPalette(th);
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 100 100");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.style.display = "block";
    svg.style.overflow = "visible";

    const rootG = svgEl(svg, "g", {});
    const layers = Array.isArray(obj.layers) ? obj.layers : [];
    const parts = Array.isArray(obj.parts) ? obj.parts : [];
    const layerToPart = new Map();
    const partGroups = [];

    for (let p = 0; p < parts.length; p++) {
      const part = parts[p];
      if (!part || !Array.isArray(part.layers)) continue;
      const g = svgEl(rootG, "g", {});
      const entry = {
        g,
        pivot: Array.isArray(part.pivot) ? part.pivot : [50, 50],
        track: Array.isArray(part.track) ? part.track : null,
      };
      partGroups.push(entry);
      for (const lId of part.layers) layerToPart.set(Number(lId), g);
    }

    layers.forEach((layer, idx) => {
      if (!Array.isArray(layer) || layer.length !== 2) return;
      const [tok, dStr] = layer;
      const col = pal[String(tok)] || th.accent;
      const targetG = layerToPart.get(idx + 1) || rootG;
      const isClosed = /Z\s*$/i.test(String(dStr).trim());
      const openStroke = (!th.dark && String(tok) === "white") ? (th.muted || th.ink) : col;
      svgEl(targetG, "path", {
        d: String(dStr),
        fill: th.chalk ? "none" : (isClosed ? col : "none"),
        stroke: th.chalk ? col : (th.comic ? "#151622" : (isClosed ? th.ink : openStroke)),
        "stroke-width": th.chalk ? "3.2" : (th.comic ? "2.6" : (isClosed ? "1.6" : "4.2")),
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
        "fill-opacity": th.dark && isClosed ? "0.92" : "1",
      });
    });

    return {
      svg,
      update(localSec) {
        const ms = Math.max(0, localSec * 1000);
        if (partGroups.length) {
          for (const pg of partGroups) {
            if (!pg.track) continue;
            const [dx, dy, ang] = interpTrack(pg.track, ms);
            pg.g.setAttribute(
              "transform",
              `translate(${dx.toFixed(2)} ${dy.toFixed(2)}) rotate(${ang.toFixed(2)} ${pg.pivot[0]} ${pg.pivot[1]})`
            );
          }
        } else if (Array.isArray(obj.track)) {
          const [dx, dy, ang] = interpTrack(obj.track, ms);
          rootG.setAttribute("transform", `translate(${dx.toFixed(2)} ${dy.toFixed(2)}) rotate(${ang.toFixed(2)} 50 50)`);
        } else if (obj.motion === "swing") {
          const ang = (3.4 * Math.sin(localSec * 3.2)).toFixed(2);
          rootG.setAttribute("transform", `rotate(${ang} 50 50)`);
        } else if (obj.motion === "pulse") {
          const sc = (1 + 0.04 * Math.sin(localSec * 3.6)).toFixed(3);
          rootG.setAttribute("transform", `translate(50 50) scale(${sc}) translate(-50 -50)`);
        }
      },
    };
  }

  function beatForLine(line, story) {
    const beats = window.ACQUISITION_BEATS || [];
    let best = line.visual || {};
    if (!best.layout && beats.length) {
      let maxOv = 0;
      for (const b of beats) {
        const ov = Math.max(0, Math.min(line.end, b.end) - Math.max(line.start, b.start));
        if (ov > maxOv) { maxOv = ov; best = b; }
      }
    }
    let cueTime = Number.isFinite(best.cue_at) ? best.cue_at : line.start + Math.min(1.4, (line.end - line.start) * 0.32);
    const emphasis = (line.emphasis || []).find(t => line.text.includes(t))
      || (best.keywords || []).find(t => line.text.includes(t));
    if (emphasis) {
      try { cueTime = story.phrase(line.i, emphasis); } catch { /* keep fallback */ }
    }
    cueTime = Math.max(line.start, Math.min(line.end - 0.08, cueTime));
    const headline = String(best.headline || best.label || emphasis || line.text.slice(0, 14)).slice(0, 18);
    const subline = String(best.subline || best.summary || line.text).slice(0, 30);
    const layout = best.layout || (
      best.kind === "compare" ? "compare" :
      best.kind === "number" ? "number" :
      best.kind === "warning" ? "warning" :
      best.kind === "steps" ? "steps" :
      best.kind === "close" ? "summary" :
      best.kind === "opening" ? "hero" : "chalk"
    );
    return {
      ...best,
      layout,
      kind: best.kind || "scene",
      motif: best.motif in SHAPES ? best.motif : "light",
      headline,
      subline,
      cue: emphasis || best.cue || headline.slice(0, 8),
      keywords: (best.keywords || (emphasis ? [emphasis] : [])).slice(0, 3),
      stamp: String(best.stamp || "").slice(0, 8),
      cueTime,
    };
  }

  function themeFor(style, options) {
    const base = { ...(THEMES[style] || THEMES["v1-editorial"]) };
    if (options.tone === "warm") {
      base.accent = base.dark ? "#ff9f5a" : "#c94c24";
      base.accent2 = base.dark ? "#f5c469" : "#b86b24";
      if (!base.dark && !base.comic) base.surface = "rgba(255,248,236,0.95)";
    }
    if (options.tone === "cool") {
      base.accent = base.dark ? "#5fd4f8" : "#1d76a8";
      base.accent2 = base.dark ? "#7be6c4" : "#2d6a8e";
      if (!base.dark && !base.comic) base.surface = "rgba(240,248,255,0.95)";
    }
    return base;
  }

  function paceFactor(options) {
    if (options && options.pace === "fast") return 0.65;
    if (options && options.pace === "slow") return 1.35;
    return 1.0;
  }

  // Build rich, responsive, kit-native visual choreography inside `box` (DOM/SVG styles)
  function buildRichScene(api, box, line, style, options) {
    const data = beatForLine(line, api.story);
    const th = themeFor(style, options);
    const compact = box.width < 680 || box.height < 360;
    const tiny = box.width < 480 || box.height < 280;
    const pad = tiny ? 14 : compact ? 20 : 28;
    const radius = th.comic ? "4px" : th.chalk ? "10px" : "16px";
    const borderCss = th.comic
      ? `4px solid ${th.ink}`
      : th.chalk
        ? `2.5px dashed ${th.border}`
        : `1.5px solid ${th.border}`;
    const shadowCss = th.comic
      ? `6px 6px 0 ${th.ink}`
      : th.dark
        ? "0 14px 36px rgba(0,0,0,0.34)"
        : "0 10px 28px rgba(32,24,18,0.10)";

    const root = el("div", box.parent, {
      position: "absolute",
      left: box.x + "px",
      top: box.y + "px",
      width: box.width + "px",
      height: box.height + "px",
      boxSizing: "border-box",
      padding: pad + "px",
      display: "flex",
      flexDirection: "column",
      justifyContent: "center",
      gap: (tiny ? 8 : compact ? 12 : 16) + "px",
      overflow: "hidden",
      opacity: "0",
      fontFamily: th.font,
      color: th.ink,
      pointerEvents: "none",
    });
    root.className = "acq-beat-art";
    root.dataset.shot = data.layout;

    // Style-specific background card (skip heavy card on v11-casefile which is already inside an index card)
    const isCaseCard = style === "v11-casefile";
    if (!isCaseCard && style !== "v8-chalkboard") {
      Object.assign(root.style, {
        background: th.surface,
        border: borderCss,
        borderRadius: radius,
        boxShadow: shadowCss,
      });
    }

    const updaters = [];
    const total = Math.max(0.25, line.end - line.start);
    const pf = paceFactor(options);

    // Optional v2-signal animated telemetry wire across top
    if (style === "v2-signal" && api.Kit && api.Kit.wire) {
      const wsvg = svgEl(root, "svg", {
        width: String(box.width), height: "42",
        viewBox: `0 0 ${box.width} 42`,
      });
      Object.assign(wsvg.style, { position: "absolute", left: "0", top: "0", pointerEvents: "none" });
      const wire = api.Kit.wire(wsvg, { color: th.accent, base: th.accent2, width: 3 });
      const pts = [
        { x: 24, y: 20 }, { x: box.width * 0.3, y: 10 },
        { x: box.width * 0.7, y: 10 }, { x: box.width - 24, y: 20 },
      ];
      updaters.push((t) => {
        wire.render(t, pts, { draw: ease((t - line.start) * 2.4), live: t >= data.cueTime, t0: data.cueTime, rate: 1.2 });
      });
    }

    // Header strip: motif icon + headline + stamp pill
    const headRow = el("div", root, {
      display: "flex", alignItems: "center", justifyContent: "space-between",
      gap: "12px", width: "100%", flexShrink: "0",
    });
    const headLeft = el("div", headRow, {
      display: "flex", alignItems: "center", gap: (tiny ? 8 : 12) + "px", minWidth: "0", flex: "1",
    });
    const iconWrap = el("div", headLeft, {
      width: (tiny ? 34 : compact ? 42 : 52) + "px",
      height: (tiny ? 34 : compact ? 42 : 52) + "px",
      borderRadius: th.comic ? "4px" : "12px",
      background: th.dark ? "rgba(255,255,255,0.08)" : "rgba(0,0,0,0.05)",
      border: `1.5px solid ${th.accent}`,
      display: "flex", alignItems: "center", justifyContent: "center", flexShrink: "0",
    });
    iconWrap.appendChild(makeSvgIcon(data.motif, tiny ? 22 : compact ? 28 : 34, th.accent));

    const persona = window.ACQUISITION_PERSONA || api.story?.persona || null;
    const personaName = persona && persona.name ? String(persona.name).trim() : "";
    const personaRole = persona && persona.role ? String(persona.role).trim() : "";
    const personaDisplay = persona && persona.display ? String(persona.display).trim()
      : (personaName && personaRole ? `${personaName} · ${personaRole}` : (personaName || personaRole));
    const crispSans = "'Noto Sans SC', sans-serif";

    const titleEl = el("div", headLeft, {
      fontSize: (tiny ? 24 : compact ? 30 : 38) + "px",
      fontFamily: crispSans,
      fontWeight: "700",
      lineHeight: "1.24",
      letterSpacing: "0.015em",
      color: th.ink,
      overflow: "hidden",
      textOverflow: "ellipsis",
      whiteSpace: "nowrap",
    }, data.headline);

    // v3-notebook: authentic pen-written headline
    if (style === "v3-notebook" && api.write) {
      api.write(titleEl, line.start + 0.05, Math.min(0.65, total * 0.4), "ink");
    }

    let stampEl = null;
    if (data.stamp) {
      stampEl = el("div", headRow, {
        padding: tiny ? "3px 10px" : "5px 14px",
        borderRadius: th.comic ? "4px" : "999px",
        border: `2px solid ${data.layout === "warning" ? th.warn : th.accent}`,
        color: data.layout === "warning" ? th.warn : th.accent,
        fontSize: (tiny ? 15 : compact ? 18 : 21) + "px",
        fontWeight: "800",
        letterSpacing: "0.06em",
        whiteSpace: "nowrap",
        transform: "rotate(-3deg) scale(1.4)",
        opacity: "0",
        flexShrink: "0",
      }, data.stamp);
      updaters.push((t) => {
        const p = clamp((t - data.cueTime) / 0.24);
        stampEl.style.opacity = String(p > 0 ? Math.min(1, p * 2.5) : 0);
        const s = 1.4 - 0.4 * ease(p);
        stampEl.style.transform = `rotate(-3deg) scale(${s.toFixed(3)})`;
      });
    }

    // Accent hairline rule under header
    const rule = el("div", root, {
      width: "100%", height: th.comic ? "3px" : "2px",
      background: `linear-gradient(90deg, ${th.accent}, ${th.border})`,
      transformOrigin: "left center", transform: "scaleX(0)", flexShrink: "0",
    });
    updaters.push((t) => {
      rule.style.transform = `scaleX(${ease((t - line.start) / (0.35 * pf)).toFixed(4)})`;
    });

    // Main stage body container
    const body = el("div", root, {
      flex: "1", display: "flex", flexDirection: "column",
      justifyContent: "center", gap: (tiny ? 8 : 12) + "px", minHeight: "0", width: "100%",
    });

    // ---------------- LAYOUT-SPECIFIC RICH VISUALS ----------------
    if (data.layout === "bars") {
      const rows = (data.bars || []).slice(0, 4);
      const toneMap = { accent: th.accent, warn: th.warn, ok: th.ok, default: th.accent2 };
      const barUpdaters = rows.map((r, idx) => {
        const row = el("div", body, {
          display: "grid",
          gridTemplateColumns: tiny ? "96px 1fr 68px" : compact ? "136px 1fr 90px" : "200px 1fr 118px",
          alignItems: "center", gap: (tiny ? 8 : 14) + "px",
        });
        el("div", row, {
          fontSize: (tiny ? 17 : compact ? 21 : 26) + "px", fontWeight: "700",
          color: th.ink, textAlign: "right", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
        }, r.label || `项 ${idx + 1}`);
        const track = el("div", row, {
          height: (tiny ? 18 : compact ? 24 : 32) + "px",
          borderRadius: th.comic ? "3px" : "999px",
          background: th.dark ? "rgba(255,255,255,0.10)" : "rgba(0,0,0,0.08)",
          border: th.comic ? `2.5px solid ${th.ink}` : `1px solid ${th.border}`,
          overflow: "hidden", position: "relative",
        });
        const col = toneMap[r.tone] || th.accent;
        const fill = el("div", track, {
          height: "100%", width: "100%", background: col,
          borderRadius: th.comic ? "0" : "999px",
          transformOrigin: "left center", transform: "scaleX(0)",
        });
        const valEl = el("div", row, {
          fontSize: (tiny ? 17 : compact ? 22 : 26) + "px", fontWeight: "800",
          fontFamily: th.mono, color: col, opacity: "0", whiteSpace: "nowrap",
        }, r.value_text || String(r.value));
        const frac = clamp((Number(r.value) || 50) / Math.max(0.1, Number(r.max) || 100));
        const t0 = line.start + (0.14 + idx * 0.14) * pf;
        return (t) => {
          const u = ease((t - t0) / (0.45 * pf));
          fill.style.transform = `scaleX(${(frac * u).toFixed(4)})`;
          valEl.style.opacity = String(clamp((u - 0.3) / 0.5));
        };
      });
      updaters.push((t) => { for (const fn of barUpdaters) fn(t); });

    } else if (data.layout === "compare") {
      const cmp = data.compare || {};
      const grid = el("div", body, {
        display: "grid",
        gridTemplateColumns: "1fr auto 1fr",
        alignItems: "stretch",
        gap: (tiny ? 8 : 16) + "px",
        width: "100%",
      });
      const makeCol = (badgeText, text, colColor, tintBg) => {
        const card = el("div", grid, {
          background: tintBg,
          border: th.comic ? `3px solid ${th.ink}` : `2px solid ${colColor}`,
          borderRadius: th.comic ? "4px" : "12px",
          padding: (tiny ? 10 : compact ? 14 : 20) + "px",
          display: "flex", flexDirection: "column", gap: (tiny ? 6 : 10) + "px",
          opacity: "0", transform: "translateY(16px)",
        });
        el("div", card, {
          display: "inline-flex", alignSelf: "flex-start",
          padding: "2px 10px", borderRadius: "6px",
          background: colColor, color: th.dark ? "#101c26" : "#ffffff",
          fontSize: (tiny ? 14 : compact ? 16 : 19) + "px", fontWeight: "800",
        }, badgeText);
        el("div", card, {
          fontSize: (tiny ? 18 : compact ? 23 : 29) + "px", fontWeight: "700",
          lineHeight: "1.35", color: th.ink,
        }, text);
        return card;
      };
      const leftCard = makeCol(
        cmp.left_title || "常见做法", cmp.left_body || data.subline,
        th.warn, th.dark ? "rgba(230,85,70,0.14)" : "rgba(198,60,44,0.08)"
      );
      const vs = el("div", grid, {
        alignSelf: "center",
        fontSize: (tiny ? 22 : compact ? 30 : 38) + "px",
        fontWeight: "900", fontFamily: th.mono, color: th.accent,
        padding: "0 4px", opacity: "0",
      }, "VS");
      const rightCard = makeCol(
        cmp.right_title || "关键做法", cmp.right_body || data.headline,
        th.ok, th.dark ? "rgba(92,218,146,0.14)" : "rgba(45,118,78,0.08)"
      );
      updaters.push((t) => {
        const u1 = ease((t - line.start - 0.08) / 0.32);
        leftCard.style.opacity = String(u1);
        leftCard.style.transform = `translateY(${((1 - u1) * 16).toFixed(1)}px)`;
        const u2 = ease((t - data.cueTime + 0.08) / 0.34);
        vs.style.opacity = String(u2);
        rightCard.style.opacity = String(u2);
        rightCard.style.transform = `translateY(${((1 - u2) * 16).toFixed(1)}px) scale(${(0.95 + 0.05 * u2).toFixed(3)})`;
      });

    } else if (data.layout === "number") {
      const m = data.metric || {};
      const numVal = Number(m.value);
      const hasNumeric = Number.isFinite(numVal) && numVal > 0 && numVal <= 1e8;
      const decimals = String(m.value || "").includes(".") ? 1 : 0;
      const prefix = m.prefix || "";
      const unit = m.unit || "";
      const displayFallback = m.display || data.cue;
      const center = el("div", body, {
        display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: "8px",
      });
      const numRow = el("div", center, {
        display: "flex", alignItems: "baseline", gap: "8px",
      });
      const valNode = el("span", numRow, {
        fontSize: (tiny ? 56 : compact ? 78 : 112) + "px",
        fontWeight: "900", fontFamily: th.mono, lineHeight: "1.0", color: th.accent,
      }, displayFallback);
      if (hasNumeric && unit && !String(displayFallback).endsWith(unit)) {
        el("span", numRow, {
          fontSize: (tiny ? 24 : compact ? 32 : 42) + "px", fontWeight: "800", color: th.ink,
        }, unit);
      }
      const cap = el("div", center, {
        fontSize: (tiny ? 18 : compact ? 24 : 30) + "px", fontWeight: "700",
        color: th.muted, textAlign: "center",
      }, m.caption || data.subline);
      updaters.push((t) => {
        const p = clamp((t - data.cueTime + 0.12) / 0.55);
        const u = ease(p);
        if (hasNumeric) {
          const cur = numVal * u;
          valNode.textContent = p >= 0.98 && displayFallback ? displayFallback
            : prefix + (decimals ? cur.toFixed(decimals) : String(Math.round(cur))) + (unit || "");
        }
        valNode.style.transform = `scale(${(0.86 + 0.14 * back(p)).toFixed(3)})`;
        cap.style.opacity = String(ease((t - data.cueTime) / 0.35));
      });

    } else if (data.layout === "formula") {
      const f = data.formula || {};
      let parts = Array.isArray(f.parts) ? f.parts : [];
      if (!parts.length && (f.a || f.left || f.result)) {
        parts = [
          f.a || f.left ? { text: String(f.a || f.left), sub: String(f.a_sub || f.left_sub || "") } : null,
          f.op ? { text: String(f.op), role: "op" } : null,
          f.b || f.right ? { text: String(f.b || f.right), sub: String(f.b_sub || f.right_sub || "") } : null,
          f.result ? { text: "=", role: "op" } : null,
          f.result ? { text: String(f.result), sub: String(f.result_sub || ""), role: "res" } : null,
        ].filter(Boolean);
      }
      if (!parts.length) {
        parts = [{ text: data.subline || data.headline, role: "res" }];
      }
      const row = el("div", body, {
        display: "flex", alignItems: "center", justifyContent: "center",
        flexWrap: "wrap", gap: (tiny ? 8 : 14) + "px",
      });
      const nodes = parts.slice(0, 5).map((pt, idx) => {
        const isOp = pt.role === "op" || /^[+\-×÷=≈→⇒]$/.test(pt.text);
        const isRes = pt.role === "res";
        const boxEl = el("div", row, isOp ? {
          fontSize: (tiny ? 28 : compact ? 38 : 48) + "px",
          fontWeight: "900", color: th.accent, opacity: "0",
        } : {
          padding: tiny ? "8px 12px" : compact ? "12px 18px" : "16px 24px",
          borderRadius: th.comic ? "4px" : "12px",
          border: `2px solid ${isRes ? th.accent : th.border}`,
          background: isRes ? (th.dark ? "rgba(255,255,255,0.12)" : "rgba(194,59,43,0.09)") : th.cardBg,
          display: "flex", flexDirection: "column", alignItems: "center", gap: "4px",
          opacity: "0", transform: "translateY(14px)",
        });
        if (isOp) {
          boxEl.textContent = pt.text;
        } else {
          el("div", boxEl, {
            fontSize: (tiny ? 20 : compact ? 26 : 34) + "px",
            fontWeight: "800", color: isRes ? th.accent : th.ink,
          }, pt.text);
          if (pt.sub) {
            el("div", boxEl, {
              fontSize: (tiny ? 13 : compact ? 15 : 18) + "px", color: th.muted,
            }, pt.sub);
          }
        }
        return { el: boxEl, at: line.start + 0.1 + idx * Math.min(0.24, total / Math.max(3, parts.length + 1)) };
      });
      updaters.push((t) => {
        for (const item of nodes) {
          const u = ease((t - item.at) / 0.28);
          item.el.style.opacity = String(u);
          item.el.style.transform = `translateY(${((1 - u) * 14).toFixed(1)}px)`;
        }
      });

    } else if (data.layout === "receipt") {
      const rc = data.receipt || {};
      const rows = (rc.rows || []).slice(0, 4);
      const slip = el("div", body, {
        width: "100%", maxWidth: "780px", alignSelf: "center",
        background: th.cardBg,
        border: `2px dashed ${th.border}`,
        borderRadius: "10px",
        padding: (tiny ? 10 : compact ? 14 : 20) + "px",
        display: "flex", flexDirection: "column", gap: (tiny ? 6 : 10) + "px",
      });
      const rNodes = rows.map((r, idx) => {
        const ln = el("div", slip, {
          display: "flex", justifyContent: "space-between", alignItems: "center",
          borderBottom: `1px dotted ${th.border}`, paddingBottom: "6px",
          opacity: "0", transform: "translateX(-12px)",
        });
        el("span", ln, { fontSize: (tiny ? 17 : compact ? 22 : 26) + "px", fontWeight: "700", color: th.ink }, r.k);
        el("span", ln, {
          fontSize: (tiny ? 17 : compact ? 22 : 26) + "px", fontWeight: "800",
          fontFamily: th.mono, color: th.accent,
        }, r.v);
        return { el: ln, at: line.start + 0.12 + idx * 0.18 };
      });
      const tot = el("div", slip, {
        display: "flex", justifyContent: "space-between", alignItems: "center", paddingTop: "4px",
        fontSize: (tiny ? 19 : compact ? 24 : 28) + "px", fontWeight: "900", color: th.accent, opacity: "0",
      });
      el("span", tot, {}, "核心结论");
      el("span", tot, {}, rc.total || data.cue);
      const totAt = line.start + 0.14 + rows.length * 0.18;
      updaters.push((t) => {
        for (const item of rNodes) {
          const u = ease((t - item.at) / 0.25);
          item.el.style.opacity = String(u);
          item.el.style.transform = `translateX(${((1 - u) * -12).toFixed(1)}px)`;
        }
        tot.style.opacity = String(ease((t - totAt) / 0.25));
      });

    } else if (data.layout === "steps" || data.layout === "summary") {
      const rawItems = data.layout === "summary"
        ? (data.takeaways || [data.subline]).map((txt, idx) => ({ num: idx + 1, title: `要点 ${idx + 1}`, detail: txt }))
        : (data.steps || [{ num: 1, title: "第1步", detail: data.subline }]);
      const nodes = rawItems.slice(0, 4).map((st, idx) => {
        const sNum = Number(st.num) > 0 ? Number(st.num) : (idx + 1);
        const stepAt = (typeof st.at === "number" && Number.isFinite(st.at))
          ? Math.max(line.start, Math.min(line.end - 0.12, st.at))
          : (line.start + 0.1 + idx * 0.22);
        const row = el("div", body, {
          display: "flex", alignItems: "center", gap: (tiny ? 10 : 16) + "px",
          padding: tiny ? "8px 12px" : compact ? "11px 16px" : "14px 20px",
          borderRadius: th.comic ? "4px" : "10px",
          background: th.cardBg,
          border: `1.5px solid ${idx === 0 ? th.accent : th.border}`,
          opacity: "0", transform: "translateX(20px)",
          transition: "none",
        });
        const badgeEl = el("div", row, {
          minWidth: (tiny ? 34 : 44) + "px", height: (tiny ? 30 : 40) + "px",
          borderRadius: th.comic ? "4px" : "999px",
          background: idx === 0 ? th.accent : th.accent2,
          color: th.dark ? "#101c26" : "#ffffff",
          display: "flex", alignItems: "center", justifyContent: "center",
          fontWeight: "700", fontFamily: th.mono, fontSize: (tiny ? 15 : 20) + "px",
          letterSpacing: "0", flexShrink: "0",
        }, data.layout === "summary" ? "★" : String(sNum).padStart(2, "0"));
        const textWrap = el("div", row, {
          display: "flex", flexDirection: "column", gap: "2px", minWidth: "0", flex: "1",
        });
        const stepTitle = String(st.title || "").trim();
        const stepDetail = String(st.detail || "").trim();
        if (data.layout === "steps" && stepTitle && stepDetail && stepTitle !== stepDetail && !/^第\d+步$/.test(stepTitle)) {
          const tNode = el("div", textWrap, {
            fontSize: (tiny ? 15 : compact ? 18 : 22) + "px",
            fontFamily: crispSans, fontWeight: "600",
            letterSpacing: "0.02em", lineHeight: "1.28",
            color: idx === 0 ? th.accent : th.accent2,
            overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
          }, stepTitle);
          tNode.className = "acq-step-title";
        }
        const dNode = el("div", textWrap, {
          fontSize: (tiny ? 17 : compact ? 22 : 26) + "px",
          fontFamily: crispSans, fontWeight: "500",
          letterSpacing: "0.02em", lineHeight: "1.38",
          color: th.ink,
          display: "-webkit-box", WebkitLineClamp: "2", WebkitBoxOrient: "vertical",
          overflow: "hidden",
        }, stepDetail || stepTitle);
        dNode.className = "acq-step-text";
        return { el: row, badge: badgeEl, at: stepAt };
      });
      const outroText = personaName && personaRole
        ? `我是${personaName}，${personaRole}。`
        : personaName
          ? `我是${personaName}。`
          : personaRole
            ? `我是${personaRole}。`
            : "";
      let footerEl = null;
      if (data.layout === "summary" && outroText) {
        footerEl = el("div", body, {
          alignSelf: "stretch", marginTop: "6px",
          padding: tiny ? "8px 14px" : "12px 20px",
          borderRadius: "12px",
          background: "linear-gradient(135deg, rgba(22,20,16,0.94), rgba(38,30,16,0.92))",
          border: "2px solid #F5C451",
          boxShadow: "0 0 18px rgba(245,196,81,0.34), inset 0 1px 0 rgba(255,244,198,0.55)",
          fontSize: (tiny ? 16 : compact ? 20 : 24) + "px",
          fontFamily: crispSans, fontWeight: "600", textAlign: "center",
          letterSpacing: "0.03em", color: "#FFE28A", opacity: "0",
        }, outroText);
        footerEl.className = "acq-persona-badge";
      }
      updaters.push((t) => {
        let activeIdx = 0;
        for (let i = 0; i < nodes.length; i++) {
          if (t >= nodes[i].at) activeIdx = i;
        }
        for (let i = 0; i < nodes.length; i++) {
          const item = nodes[i];
          const u = ease((t - item.at) / 0.30);
          item.el.style.opacity = String(u);
          item.el.style.transform = `translateX(${((1 - u) * 20).toFixed(1)}px)`;
          if (data.layout === "steps") {
            item.el.style.borderColor = i === activeIdx ? "#F5C451" : th.border;
            item.badge.style.background = i === activeIdx ? th.accent : th.accent2;
          }
        }
        if (footerEl) {
          footerEl.style.opacity = String(ease((t - line.start - 0.15) / 0.35));
        }
      });

    } else if (data.layout === "warning") {
      const boxWarn = el("div", body, {
        padding: (tiny ? 12 : compact ? 18 : 26) + "px",
        borderRadius: th.comic ? "4px" : "14px",
        background: th.dark ? "rgba(235,84,70,0.16)" : "rgba(196,52,40,0.09)",
        border: `2.5px solid ${th.warn}`,
        display: "flex", flexDirection: "column", gap: "10px",
      });
      el("div", boxWarn, {
        fontSize: (tiny ? 21 : compact ? 28 : 36) + "px",
        fontWeight: "900", color: th.warn, lineHeight: "1.3",
      }, "⚠ " + (data.callout || data.subline));
      el("div", boxWarn, {
        fontSize: (tiny ? 16 : compact ? 20 : 24) + "px",
        color: th.muted,
      }, `关键词：${data.keywords.join(" · ") || data.cue}`);
      updaters.push((t) => {
        const p = clamp((t - data.cueTime + 0.08) / 0.32);
        boxWarn.style.transform = `scale(${(0.94 + 0.06 * back(p)).toFixed(3)})`;
      });

    } else if (data.layout === "journey" || data.layout === "chalk") {
      const items = (data.layout === "journey" ? data.landmarks : data.flow) || [data.headline, data.subline];
      const list = items.slice(0, 3);
      const track = el("div", body, {
        display: "flex", alignItems: "center", justifyContent: "space-between",
        gap: (tiny ? 6 : 12) + "px", width: "100%",
      });
      const nodes = [];
      list.forEach((txt, idx) => {
        const card = el("div", track, {
          flex: "1",
          padding: (tiny ? 10 : compact ? 14 : 20) + "px",
          borderRadius: th.comic ? "4px" : "12px",
          background: th.cardBg,
          border: `2px solid ${idx === list.length - 1 ? th.accent : th.border}`,
          textAlign: "center",
          opacity: "0", transform: "translateY(14px)",
        });
        el("div", card, {
          fontSize: (tiny ? 14 : 17) + "px", fontFamily: th.mono, fontWeight: "700",
          color: idx === list.length - 1 ? th.accent : th.muted, marginBottom: "6px",
        }, `0${idx + 1}`);
        const stepCardText = el("div", card, {
          fontSize: (tiny ? 17 : compact ? 22 : 26) + "px",
          fontFamily: crispSans, fontWeight: "600",
          letterSpacing: "0.02em", color: th.ink, lineHeight: "1.36",
        }, txt);
        stepCardText.className = "acq-step-text";
        nodes.push({ el: card, at: line.start + 0.1 + idx * 0.22 });
        if (idx < list.length - 1) {
          const arrow = el("div", track, {
            fontSize: (tiny ? 20 : 30) + "px", fontWeight: "900", color: th.accent, opacity: "0",
          }, "→");
          nodes.push({ el: arrow, at: line.start + 0.2 + idx * 0.22 });
        }
      });
      updaters.push((t) => {
        for (const item of nodes) {
          const u = ease((t - item.at) / 0.28);
          item.el.style.opacity = String(u);
          item.el.style.transform = `translateY(${((1 - u) * 14).toFixed(1)}px)`;
        }
      });

    } else if (data.layout === "object_scene" && Array.isArray(data.objects) && data.objects.length) {
      const objs = data.objects.slice(0, 4);
      const stageRow = el("div", body, {
        display: "flex", alignItems: "stretch", justifyContent: "center",
        gap: (tiny ? 8 : 16) + "px", width: "100%", flex: "1",
      });
      const svgSize = tiny ? 96 : compact ? 132 : (objs.length <= 2 ? 210 : 188);
      const beatBase = Number.isFinite(data.start) ? Number(data.start) : line.start;
      const lineDur = Math.max(0.4, line.end - line.start);
      const rendered = objs.map((obj, idx) => {
        const rawAt = beatBase + Math.max(0, Number(obj.at ?? idx * 0.45));
        const atSec = rawAt < line.start
          ? line.start + idx * 0.04
          : (rawAt <= line.end - 0.18
            ? rawAt
            : line.start + Math.min(idx * 0.22, lineDur * 0.45));
        const motionBase = rawAt < line.start ? rawAt : atSec;
        const card = el("div", stageRow, {
          flex: "1", minWidth: "0",
          display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center",
          gap: (tiny ? 6 : 10) + "px",
          padding: (tiny ? 8 : compact ? 12 : 16) + "px",
          borderRadius: th.comic ? "4px" : "14px",
          background: th.cardBg,
          border: `${th.comic ? "3px" : "1.5px"} solid ${th.border}`,
          opacity: "0",
          transform: obj.motion === "slide" ? "translateX(-18px)" : "translateY(16px)",
        });
        const art = buildDrawnObjectSvg(obj, th, svgSize);
        card.appendChild(art.svg);
        const lbl = el("div", card, {
          fontSize: (tiny ? 15 : compact ? 19 : 23) + "px",
          fontFamily: crispSans, fontWeight: "700",
          color: th.ink, textAlign: "center", lineHeight: "1.28",
          padding: "3px 10px", borderRadius: "999px",
          background: th.dark ? "rgba(255,255,255,0.08)" : "rgba(0,0,0,0.05)",
        }, String(obj.label || ""));
        const nextObj = objs[idx + 1];
        const linkGlyph = (typeof obj.link_to === "number" && obj.link_to === idx + 2 && idx < objs.length - 1)
          ? "→"
          : (nextObj && typeof nextObj.link_to === "number" && nextObj.link_to === idx + 1 ? "←" : "");
        const linkArrow = linkGlyph
          ? el("div", stageRow, {
            alignSelf: "center", fontSize: (tiny ? 20 : 30) + "px",
            fontWeight: "900", color: th.accent, opacity: "0", flexShrink: "0",
          }, linkGlyph)
          : null;
        return { card, lbl, art, atSec, motionBase, motion: obj.motion || "rise", linkArrow };
      });
      updaters.push((t) => {
        let activeIdx = 0;
        for (let i = 0; i < rendered.length; i++) {
          if (t >= rendered[i].atSec) activeIdx = i;
        }
        for (let i = 0; i < rendered.length; i++) {
          const r = rendered[i];
          const localSec = Math.max(0, t - r.motionBase);
          const u = ease((t - r.atSec) / 0.30);
          r.card.style.opacity = String(u);
          if (r.motion === "slide") {
            r.card.style.transform = `translateX(${((1 - u) * -18).toFixed(1)}px)`;
          } else {
            r.card.style.transform = `translateY(${((1 - u) * 16).toFixed(1)}px)`;
          }
          r.card.style.borderColor = i === activeIdx ? th.accent : th.border;
          r.lbl.style.color = i === activeIdx ? th.accent : th.ink;
          if (u > 0.01) r.art.update(localSec);
          if (r.linkArrow) {
            const nxtAt = rendered[i + 1] ? rendered[i + 1].atSec : r.atSec + 0.25;
            r.linkArrow.style.opacity = String(ease((t - Math.max(r.atSec, nxtAt) - 0.06) / 0.25));
          }
        }
      });

    } else if (data.layout === "dialogue") {
      const dlg = data.dialogue || [
        { speaker: "client", text: data.headline },
        { speaker: "host", text: data.subline },
      ];
      const q = el("div", body, {
        alignSelf: "flex-start", maxWidth: "82%",
        padding: tiny ? "8px 12px" : "12px 18px",
        borderRadius: "14px 14px 14px 4px",
        background: th.cardBg, border: `2px solid ${th.border}`,
        fontSize: (tiny ? 18 : compact ? 22 : 27) + "px", fontFamily: crispSans, fontWeight: "500",
        letterSpacing: "0.015em", lineHeight: "1.36", color: th.ink, opacity: "0",
      }, "问：" + (dlg[0]?.text || data.headline));
      const hostPrefix = personaName ? `${personaName}答：` : "答：";
      const a = el("div", body, {
        alignSelf: "flex-end", maxWidth: "82%",
        padding: tiny ? "8px 12px" : "12px 18px",
        borderRadius: "14px 14px 4px 14px",
        background: th.dark ? "rgba(255,255,255,0.12)" : "rgba(194,59,43,0.10)",
        border: `2px solid ${th.accent}`,
        fontSize: (tiny ? 18 : compact ? 22 : 27) + "px", fontFamily: crispSans, fontWeight: "600",
        letterSpacing: "0.015em", lineHeight: "1.36", color: th.accent, opacity: "0",
      }, hostPrefix + (dlg[1]?.text || data.subline));
      updaters.push((t) => {
        const u1 = ease((t - line.start - 0.08) / 0.28);
        const u2 = ease((t - data.cueTime) / 0.30);
        q.style.opacity = String(u1);
        a.style.opacity = String(u2);
      });

    } else {
      // hero / editorial thesis card
      const heroBox = el("div", body, {
        display: "flex", flexDirection: "column", gap: (tiny ? 8 : 14) + "px",
        padding: (tiny ? 8 : 14) + "px 4px",
      });
      const sub = el("div", heroBox, {
        fontSize: (tiny ? 20 : compact ? 26 : 33) + "px",
        fontFamily: crispSans, fontWeight: "600",
        letterSpacing: "0.015em", lineHeight: "1.42", color: th.ink, opacity: "0",
      }, data.subline || data.headline);
      const chips = el("div", heroBox, { display: "flex", flexWrap: "wrap", gap: "10px", opacity: "0" });
      for (const kw of (data.keywords.length ? data.keywords : [data.cue]).slice(0, 3)) {
        el("span", chips, {
          padding: "4px 12px", borderRadius: "999px",
          background: th.dark ? "rgba(255,255,255,0.10)" : "rgba(0,0,0,0.06)",
          border: `1.5px solid ${th.accent}`,
          fontSize: (tiny ? 15 : 20) + "px", fontFamily: crispSans, fontWeight: "600", color: th.accent,
        }, "# " + kw);
      }
      let heroPersona = null;
      if (personaDisplay) {
        heroPersona = el("div", heroBox, {
          display: "inline-flex", alignItems: "center", gap: "8px", alignSelf: "flex-start",
          padding: tiny ? "4px 10px" : "6px 14px", borderRadius: "999px",
          background: th.dark ? "rgba(255,255,255,0.09)" : "rgba(0,0,0,0.05)",
          border: `1px solid ${th.border}`,
          fontSize: (tiny ? 14 : compact ? 17 : 21) + "px",
          fontFamily: crispSans, fontWeight: "600", color: th.ink, opacity: "0",
        });
        heroPersona.className = "acq-persona-badge";
        el("span", heroPersona, {
          width: "8px", height: "8px", borderRadius: "999px",
          background: th.accent, display: "inline-block", flexShrink: "0",
        });
        el("span", heroPersona, {}, `主讲：${personaDisplay}`);
      }
      updaters.push((t) => {
        sub.style.opacity = String(ease((t - line.start - 0.1) / 0.34));
        chips.style.opacity = String(ease((t - data.cueTime) / 0.30));
        if (heroPersona) heroPersona.style.opacity = String(ease((t - line.start - 0.16) / 0.34));
      });
    }

    // Style-specific extra flourishes
    if (style === "v10-reasoning" && api.keys && data.keywords.length) {
      api.keys(line.i, data.keywords);
    }
    let comicSfx = null;
    if (style === "v5-comic" && api.sfx) {
      const impact = data.layout === "warning" ? "避坑!" : data.layout === "compare" ? "VS!"
        : data.layout === "number" ? (data.metric?.display || data.cue) : data.layout === "bars" ? "数据!" : null;
      if (impact) {
        comicSfx = api.sfx(impact, root, Math.round(box.width * 0.72), Math.round(box.height * 0.12), { size: 54 });
        if (api.boom) api.boom(data.cueTime, 7, 0.18);
      }
    }

    return {
      element: root,
      render(t) {
        const age = style === "v11-casefile" ? (t - (line.start - 0.08)) : (t - line.start);
        const reveal = style === "v11-casefile"
          ? ease(age / 0.22)
          : ease((age + 0.12) / Math.min(0.28, total * 0.24));
        const tail = style === "v11-casefile" ? 1 : ease((line.end + 0.12 - t) / Math.min(0.28, total * 0.30));
        const visible = Math.min(reveal, tail);
        root.style.opacity = visible.toFixed(3);
        root.style.visibility = visible > 0.005 ? "visible" : "hidden";
        if (comicSfx) comicSfx.render(t, data.cueTime, Math.min(line.end, data.cueTime + 0.7), { s0: 1.3 });
        if (visible <= 0.005) return;
        for (const fn of updaters) fn(t);
      },
    };
  }

  function layoutSlot(api, line, style, caseCards) {
    const i = line.i;
    switch (style) {
      case "v1-editorial":
        return { parent: api.station(api.chapterOf(i)).el, x: 220, y: 245, width: 1480, height: 560 };
      case "v2-signal":
        return { parent: api.station(api.chapterOf(line)), x: 220, y: 240, width: 1480, height: 575 };
      case "v3-notebook": {
        const p = api.cardPlan(i);
        return { parent: p.st.el, x: 180, y: 170, width: 1680, height: 660 };
      }
      case "v4-paper": {
        const spot = api.spot(i);
        return { parent: api.world, x: spot.x - 590, y: api.FLOOR - 590, width: 1180, height: 550 };
      }
      case "v5-comic": {
        const frame = api.frame(i);
        return { parent: frame.el, x: 32, y: 28, width: frame.w - 64, height: frame.h - 56 };
      }
      case "v7-drafting": {
        const s = api.slot(i);
        return { parent: s.fig.el, x: s.zone.x, y: s.zone.y, width: s.zone.w, height: s.zone.h };
      }
      case "v8-chalkboard": {
        const s = api.slot(i);
        return { parent: s.P.el, panel: s.P, x: s.x, y: s.y, width: s.w, height: s.h };
      }
      case "v10-reasoning": {
        const s = api.slot(i);
        return { parent: s.station.el, x: s.rect.x, y: s.rect.y, width: s.rect.w, height: s.rect.h };
      }
      case "v11-casefile": {
        const stationK = line._stationK ?? api.chapterOf(i);
        const beatIdx = line._beatIdx ?? 0;
        const p = typeof api.beatCardSlot === "function"
          ? api.beatCardSlot(stationK, beatIdx)
          : api.cardPlan(i);
        const card = api.card(p.st.k, {
          kind: "index", x: p.x, y: p.y, w: p.cw, h: p.ch,
          at: Math.max(0, line.start - 0.08), pin: "red", pinY: 20, rot: beatIdx % 2 ? -0.9 : 0.9,
        });
        const previous = caseCards.get(p.st.k);
        if (previous) {
          const [a, b] = api.Kit.ties(previous, card);
          api.string(a, b, { at: line.start, dur: Math.min(0.55, (line.end - line.start) * 0.4), sound: false });
        }
        caseCards.set(p.st.k, card);
        return { parent: card.el, x: 16, y: 36, width: p.cw - 32, height: p.ch - 48 };
      }
    }
    throw new Error("Unmapped Lanshu scene " + style);
  }

  // ---------------- v6-cinematic (3D Three.js Stage — Fixed Bounds & Layout-Aware 3D) ----------------
  function cinematic(api, line) {
    const { THREE } = api;
    const data = beatForLine(line, api.story);
    const station = api.stationOf(line.i);
    const holder = new THREE.Group();
    station.group.add(holder);

    const tinted = {
      home: 0x7ec2eb, document: 0xb0cdf0, money: 0xf0be54, health: 0x6cdbc4,
      shield: 0x65a0e8, clock: 0x90a2ea, people: 0xd09ac4, map: 0x8ec48a, light: 0xf6bc68,
    };
    const accentHex = data.layout === "warning" ? 0xe86452 : (tinted[data.motif] || 0x7ec2eb);
    const mainMat = new THREE.MeshStandardMaterial({ color: accentHex, metalness: 0.38, roughness: 0.28 });
    const slateMat = new THREE.MeshStandardMaterial({ color: 0x4b5c74, metalness: 0.28, roughness: 0.42 });
    const goldMat = new THREE.MeshStandardMaterial({ color: 0xf2c15a, metalness: 0.48, roughness: 0.22 });

    // Safe title plane scaled strictly inside x in [-4.8, 4.8] so text NEVER clips!
    const titleStr = data.headline.slice(0, 14);
    const titleFontPx = titleStr.length > 10 ? 64 : 78;
    const titlePlane = api.text(titleStr, 8.6, 1.5, { font: `700 ${titleFontPx}px "Noto Sans SC"`, tint: "#f5f8ff" });
    titlePlane.mesh.position.set(0, 5.05, 0);
    holder.add(titlePlane.mesh);

    const subStr = (data.layout === "number" && data.metric?.display)
      ? `${data.metric.display} · ${data.metric.caption || ""}`.slice(0, 18)
      : (line.i === 1 && window.ACQUISITION_PERSONA?.display
        ? `主讲：${String(window.ACQUISITION_PERSONA.display).slice(0, 18)}`
        : data.subline.slice(0, 20));
    const subPlane = api.text(subStr, 8.4, 1.0, { font: '600 44px "Noto Sans SC"', tint: "#b7cce4" });
    subPlane.mesh.position.set(0, 1.05, 0.2);
    holder.add(subPlane.mesh);

    const animMeshes = [];
    if (data.layout === "bars") {
      const rows = (data.bars || [{ value: 45, max: 100 }, { value: 78, max: 100 }, { value: 96, max: 100 }]).slice(0, 4);
      const base = new THREE.Mesh(new THREE.BoxGeometry(rows.length * 1.6 + 1.2, 0.16, 1.4), slateMat);
      base.position.set(0, 1.65, 0);
      holder.add(base);
      rows.forEach((r, idx) => {
        const h = 0.7 + 2.3 * clamp((Number(r.value) || 50) / Math.max(0.1, Number(r.max) || 100));
        const col = new THREE.Mesh(
          new THREE.BoxGeometry(0.95, h, 0.95),
          r.tone === "accent" || idx === rows.length - 1 ? goldMat : mainMat
        );
        const x = (idx - (rows.length - 1) / 2) * 1.55;
        col.position.set(x, 1.73 + h / 2, 0);
        holder.add(col);
        animMeshes.push({ mesh: col, kind: "bar", baseH: h, baseY: 1.73, idx });
      });
    } else if (data.layout === "compare") {
      const left = new THREE.Mesh(new THREE.BoxGeometry(1.9, 2.0, 0.8), slateMat);
      left.position.set(-2.1, 2.85, 0);
      const right = new THREE.Mesh(new THREE.BoxGeometry(2.1, 2.5, 0.9), goldMat);
      right.position.set(2.1, 3.1, 0);
      const bridge = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.12, 3.2, 16), mainMat);
      bridge.rotation.z = Math.PI / 2;
      bridge.position.set(0, 2.95, 0);
      holder.add(left, right, bridge);
      animMeshes.push({ mesh: left, kind: "float", idx: 0 }, { mesh: right, kind: "float", idx: 1 });
    } else if (data.layout === "number") {
      const ring = new THREE.Mesh(new THREE.TorusGeometry(1.45, 0.12, 16, 48), goldMat);
      ring.position.set(0, 3.05, -0.35);
      holder.add(ring);
      const big = api.text(String(data.metric?.display || data.cue).slice(0, 10), 6.2, 1.9, {
        font: '900 116px "Noto Sans SC"', tint: "#ffd66b",
      });
      big.mesh.position.set(0, 3.05, 0.25);
      holder.add(big.mesh);
      animMeshes.push({ mesh: ring, kind: "spin", idx: 0 });
    } else if (data.layout === "object_scene" && Array.isArray(data.objects) && data.objects.length) {
      const objs = data.objects.slice(0, 3);
      const pal = objectPalette(THEMES["v6-cinematic"]);
      const spanX = objs.length <= 2 ? 3.2 : 2.8;
      objs.forEach((obj, idx) => {
        const cvs = document.createElement("canvas");
        cvs.width = 256;
        cvs.height = 256;
        const ctx = cvs.getContext("2d");
        if (ctx) {
          ctx.fillStyle = "rgba(18, 28, 44, 0.92)";
          ctx.strokeStyle = "#f2c15a";
          ctx.lineWidth = 6;
          ctx.fillRect(8, 8, 240, 240);
          ctx.strokeRect(8, 8, 240, 240);
          ctx.save();
          ctx.translate(28, 28);
          ctx.scale(2.0, 2.0);
          ctx.lineCap = "round";
          ctx.lineJoin = "round";
          const layers = Array.isArray(obj.layers) ? obj.layers : [];
          for (const layer of layers) {
            if (!Array.isArray(layer) || layer.length !== 2) continue;
            const [tok, dStr] = layer;
            const col = pal[String(tok)] || "#7ec2eb";
            try {
              const p2d = new Path2D(String(dStr));
              if (/Z\s*$/i.test(String(dStr).trim())) {
                ctx.fillStyle = col;
                ctx.fill(p2d);
                ctx.strokeStyle = "#0e1622";
                ctx.lineWidth = 1.8;
                ctx.stroke(p2d);
              } else {
                ctx.strokeStyle = col;
                ctx.lineWidth = 4.0;
                ctx.stroke(p2d);
              }
            } catch { /* ignore malformed path */ }
          }
          ctx.restore();
        }
        const tex = new THREE.CanvasTexture(cvs);
        const cardMat = new THREE.MeshStandardMaterial({ map: tex, roughness: 0.35, metalness: 0.15 });
        const cardMesh = new THREE.Mesh(new THREE.BoxGeometry(2.1, 2.1, 0.18), cardMat);
        const x = (idx - (objs.length - 1) / 2) * spanX;
        cardMesh.position.set(x, 3.2, 0);
        holder.add(cardMesh);
        animMeshes.push({ mesh: cardMesh, kind: "float", idx });
        const lblPl = api.text(String(obj.label || "").slice(0, 10), 2.5, 0.62, {
          font: '700 42px "Noto Sans SC"', tint: "#ffd66b",
        });
        lblPl.mesh.position.set(x, 1.82, 0.14);
        holder.add(lblPl.mesh);
      });
    } else if (data.layout === "steps" || data.layout === "journey") {
      const count = 3;
      for (let idx = 0; idx < count; idx++) {
        const h = 0.9 + idx * 0.7;
        const step = new THREE.Mesh(new THREE.BoxGeometry(1.65, h, 1.15), idx === count - 1 ? goldMat : mainMat);
        step.position.set((idx - 1) * 2.1, 1.7 + h / 2, 0);
        holder.add(step);
        animMeshes.push({ mesh: step, kind: "bar", baseH: h, baseY: 1.7, idx });
      }
    } else {
      const core = new THREE.Mesh(
        data.layout === "warning" ? new THREE.OctahedronGeometry(1.25, 0) : new THREE.IcosahedronGeometry(1.2, 1),
        mainMat
      );
      core.position.set(0, 3.05, 0);
      const halo = new THREE.Mesh(new THREE.TorusGeometry(1.75, 0.06, 12, 48), goldMat);
      halo.position.set(0, 3.05, 0);
      holder.add(core, halo);
      animMeshes.push({ mesh: core, kind: "spin", idx: 0 }, { mesh: halo, kind: "spin", idx: 1 });
    }

    station.fit({ x0: -5.4, x1: 5.4, y0: 0.6, y1: 6.2 }, line.start, line.end);
    return {
      render(t) {
        holder.visible = t >= line.start - 0.18 && t <= line.end + 0.10;
        if (!holder.visible) return;
        const local = t - line.start;
        const u = ease((t - data.cueTime + 0.18) / 0.55);
        titlePlane.mesh.scale.setScalar(0.92 + 0.08 * ease(local / 0.35));
        subPlane.mesh.scale.setScalar(0.94 + 0.06 * ease((local - 0.12) / 0.35));
        for (const item of animMeshes) {
          if (item.kind === "bar") {
            const g = Math.max(0.05, ease((local - item.idx * 0.15) / 0.45));
            item.mesh.scale.y = g;
            item.mesh.position.y = item.baseY + (item.baseH * g) / 2;
          } else if (item.kind === "spin") {
            item.mesh.rotation.y = 0.3 + local * (0.5 + item.idx * 0.35);
            item.mesh.rotation.x = 0.2 + Math.sin(local * 1.4 + item.idx) * 0.25;
          } else {
            item.mesh.position.y = 2.95 + 0.22 * Math.sin(local * 1.8 + item.idx * 1.6);
            item.mesh.rotation.y = 0.25 * Math.sin(local * 0.9 + item.idx);
          }
        }
        api.hot(u * 1.8, station.at(1.2, 4.0, 2.4));
      },
    };
  }

  // ---------------- v12-sitcom (Two-Character Stage + Live Evidence Board!) ----------------
  function sitcom(api, line) {
    const data = beatForLine(line, api.story);
    const station = api.stationOf(line.i);
    const index = station.lines.indexOf(line.i);
    const pair = api.cast(station);
    const left = index % 2 === 0;
    const speaker = pair[left ? 0 : 1], listener = pair[left ? 1 : 0];
    const next = api.story.line(station.lines[index + 1]);
    const dialog = data.headline.slice(0, 14);
    const bubble = api.bubble({
      text: dialog, size: 42, maxW: 560, tail: "down",
      along: left ? 0.22 : 0.78, tip: left ? [-24, 64] : [24, 64],
      times: api.alignTimes(api.Kit.units(dialog), line),
    });
    bubble.place(station.cx + (left ? -540 : 540), api.FEET - 430);

    // Stage evidence board hung cleanly on upper center wall (well clear of both speech bubbles!)
    const board = el("div", api.world, {
      position: "absolute",
      left: (station.cx - 270) + "px",
      top: (api.FEET - 785) + "px",
      width: "540px",
      height: "215px",
      padding: "14px 18px",
      borderRadius: "12px",
      background: "rgba(255,252,242,0.97)",
      border: "3px solid #2b241d",
      boxShadow: "0 8px 20px rgba(30,22,16,0.16)",
      display: "flex", flexDirection: "column", gap: "6px",
      fontFamily: "'Noto Sans SC',sans-serif", color: "#221c16",
      overflow: "hidden", opacity: "0", pointerEvents: "none",
    });
    const sitcomPersona = window.ACQUISITION_PERSONA || api.story?.persona || null;
    const sitcomHostTag = sitcomPersona?.display ? ` · ${String(sitcomPersona.display).slice(0, 16)}` : "";
    el("div", board, {
      fontSize: "20px", fontWeight: "700", color: "#c23b2b",
      borderBottom: "2px solid rgba(43,36,29,0.18)", paddingBottom: "4px",
    }, (data.stamp ? `【${data.stamp}】` : "") + data.headline + (index === 0 ? sitcomHostTag : ""));

    const sitcomArts = [];
    if (data.layout === "bars" && data.bars?.length) {
      for (const r of data.bars.slice(0, 3)) {
        const row = el("div", board, { display: "flex", alignItems: "center", gap: "10px", fontSize: "19px" });
        el("span", row, { width: "120px", fontWeight: "700", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, r.label);
        const trk = el("div", row, { flex: "1", height: "16px", background: "#e8dfd0", borderRadius: "999px", overflow: "hidden" });
        el("div", trk, {
          width: Math.round(clamp((Number(r.value) || 50) / Math.max(0.1, Number(r.max) || 100)) * 100) + "%",
          height: "100%", background: r.tone === "accent" ? "#c23b2b" : "#2f6b8a",
        });
        el("span", row, { fontWeight: "800", color: "#c23b2b" }, r.value_text || String(r.value));
      }
    } else if (data.layout === "compare" && data.compare) {
      el("div", board, { fontSize: "20px", color: "#9e3325" }, `✗ ${data.compare.left_body}`);
      el("div", board, { fontSize: "21px", fontWeight: "800", color: "#216e47" }, `✓ ${data.compare.right_body}`);
    } else if (data.layout === "object_scene" && Array.isArray(data.objects) && data.objects.length) {
      const sitcomTh = THEMES["v1-editorial"];
      const beatBase = Number.isFinite(data.start) ? Number(data.start) : line.start;
      const row = el("div", board, {
        display: "flex", alignItems: "center", justifyContent: "space-around", gap: "8px", paddingTop: "4px",
      });
      data.objects.slice(0, 3).forEach((obj, idx) => {
        const col = el("div", row, { display: "flex", flexDirection: "column", alignItems: "center", gap: "4px" });
        const art = buildDrawnObjectSvg(obj, sitcomTh, 68);
        col.appendChild(art.svg);
        el("div", col, { fontSize: "15px", fontWeight: "700", color: "#221c16" }, String(obj.label || ""));
        sitcomArts.push({ art, base: beatBase + Math.max(0, Number(obj.at ?? idx * 0.4)) });
      });
    } else if (data.layout === "number" && data.metric) {
      el("div", board, { fontSize: "48px", fontWeight: "900", color: "#c23b2b", textAlign: "center" }, data.metric.display || data.cue);
      el("div", board, { fontSize: "20px", color: "#5e5347", textAlign: "center" }, data.metric.caption || data.subline);
    } else {
      const bullets = (data.steps?.map(s => s.detail) || data.flow || [data.subline]).slice(0, 3);
      for (const item of bullets) {
        el("div", board, { fontSize: "20px", fontWeight: "500", letterSpacing: "0.015em", lineHeight: "1.38" }, "• " + item);
      }
    }

    speaker.cue(line.start, { face: "happy", arms: left ? ["down", "point"] : ["point", "down"] });
    speaker.cue(line.end, { face: "smile", arms: ["down", "down"] });
    listener.cue(data.cueTime, { face: data.layout === "warning" ? "worried" : "surprised" });
    listener.hop(data.cueTime, data.layout === "warning" ? 12 : 28, 0.32);
    listener.cue(Math.min(line.end, data.cueTime + 0.48), { face: "smile" });
    for (const kw of data.keywords) {
      if (kw && line.text.includes(kw)) api.mark(line.i, kw);
    }
    const end = next ? Math.min(line.end + 0.25, next.start) : Math.min(station.end, line.end + 0.25);
    return {
      render(t) {
        bubble.render(t, line.start, end);
        const vis = t >= line.start - 0.1 && t <= end + 0.1
          ? Math.min(ease((t - line.start + 0.1) / 0.25), ease((end + 0.1 - t) / 0.25))
          : 0;
        board.style.opacity = vis.toFixed(3);
        board.style.visibility = vis > 0.01 ? "visible" : "hidden";
        if (vis > 0.01 && sitcomArts.length) {
          for (const sa of sitcomArts) sa.art.update(Math.max(0, t - sa.base));
        }
      },
    };
  }

  function mergeConsecutiveBeats(lines, api, story, style) {
    const shouldMerge = style === "v11-casefile" || style === "v1-editorial" || style === "v2-signal" || style === "v3-notebook";
    if (!shouldMerge) return lines;
    const chapterIndexOf = (line) => {
      if (typeof api.chapterOf === "function") {
        try { return style === "v2-signal" ? api.chapterOf(line) : api.chapterOf(line.i); } catch { /* fallback */ }
      }
      return line.chapter || 1;
    };
    const sigOf = (line) => {
      const v = line.visual || {};
      const layout = String(v.layout || v.kind || "").trim();
      const hl = String(v.headline || v.label || "").trim();
      if (Number.isFinite(v.start) && Number.isFinite(v.end) && (layout || hl)) {
        return `${Number(v.start).toFixed(2)}-${Number(v.end).toFixed(2)}|${layout}|${hl}`;
      }
      if (layout || hl) {
        return `${layout}|${hl}|${String(v.subline || v.summary || "").trim()}`;
      }
      return `line-${line.i}`;
    };
    const merged = [];
    const perStationCount = new Map();
    for (const line of lines) {
      const stKey = chapterIndexOf(line);
      const sig = `${stKey}::${sigOf(line)}`;
      const prev = merged[merged.length - 1];
      if (prev && prev._beatSig === sig) {
        prev.end = Math.max(prev.end, line.end);
        continue;
      }
      const beatIdx = perStationCount.get(stKey) || 0;
      perStationCount.set(stKey, beatIdx + 1);
      merged.push({
        ...line,
        _beatSig: sig,
        _stationK: stKey,
        _beatIdx: beatIdx,
      });
    }
    return merged;
  }

  window.Beats = function (api) {
    const style = window.ACQUISITION_STYLE;
    const options = window.ACQUISITION_OPTIONS || {};
    const story = api.story;
    const closing = story.end ? story.end.line : null;
    const caseCards = new Map();
    const rawLines = story.lines.filter(line => line.i !== closing);
    const activeLines = mergeConsecutiveBeats(rawLines, api, story, style);
    const items = activeLines.map(line => {
      if (style === "v6-cinematic") return cinematic(api, line);
      if (style === "v12-sitcom") return sitcom(api, line);
      const box = layoutSlot(api, line, style, caseCards);
      const art = buildRichScene(api, box, line, style, options);
      if (style === "v4-paper") {
        const shadow = api.shadowFor(box.x, box.width, 120);
        return {
          render(t) {
            api.standUp(art.element, shadow, t, line.start, 0.45, null, 0, 270, 1350);
            art.render(t);
          },
        };
      }
      return art;
    });
    // Persistent top-left luminous gold-bordered executive business-card badge (老板说明书)
    const persona = window.ACQUISITION_PERSONA || story.persona || null;
    const cardName = persona && persona.name ? String(persona.name).trim().slice(0, 12) : "";
    const cardRole = persona && (persona.industry || persona.role)
      ? String(persona.industry || persona.role).trim().slice(0, 16)
      : "";
    const hasCard = Boolean(cardName || cardRole);
    let cornerBadge = null;
    if (hasCard) {
      const stageRoot = document.getElementById("root") || document.body;
      stageRoot.classList.add("acq-has-gold-namecard");
      const topPos = style === "v6-cinematic" ? "82px" : "24px";
      cornerBadge = el("div", stageRoot, {
        position: "absolute",
        top: topPos,
        left: "30px",
        zIndex: "85",
        display: "inline-flex",
        alignItems: "center",
        gap: "12px",
        padding: "10px 18px 10px 12px",
        borderRadius: "14px",
        background: "linear-gradient(135deg, rgba(20,22,32,0.94) 0%, rgba(36,29,18,0.92) 100%)",
        border: "2.5px solid #F5C451",
        boxShadow: "0 0 22px rgba(245,196,81,0.44), inset 0 1px 0 rgba(255,244,198,0.68), 0 8px 20px rgba(0,0,0,0.34)",
        opacity: "1",
      });
      cornerBadge.className = "acq-persona-badge acq-gold-namecard";
      cornerBadge.setAttribute("data-layout-allow-overlap", "true");
      const displayName = cardName || cardRole.slice(0, 10);
      const displayRole = cardName ? cardRole : "";
      el("div", cornerBadge, {
        width: "42px",
        height: "42px",
        borderRadius: "10px",
        background: "linear-gradient(135deg, #FFE494 0%, #EAB338 100%)",
        border: "1.5px solid #FFF4C8",
        color: "#1C140A",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        fontSize: "21px",
        fontWeight: "700",
        flexShrink: "0",
      }, displayName.slice(0, 1));
      const infoCol = el("div", cornerBadge, {
        display: "flex",
        flexDirection: "column",
        gap: "2px",
        minWidth: "0",
      });
      const nameRow = el("div", infoCol, {
        display: "inline-flex",
        alignItems: "center",
        gap: "8px",
      });
      el("span", nameRow, {
        color: "#FFE28A",
        fontSize: "21px",
        fontWeight: "700",
        lineHeight: "1.2",
        letterSpacing: "0.02em",
      }, displayName);
      if (displayRole) {
        if (!displayRole.includes("主理人")) {
          el("span", nameRow, {
            padding: "1px 7px",
            borderRadius: "5px",
            background: "rgba(245,196,81,0.18)",
            border: "1px solid rgba(245,196,81,0.65)",
            color: "#FFEAAC",
            fontSize: "12px",
            fontWeight: "600",
            lineHeight: "1.35",
          }, "主理人");
        }
        el("span", infoCol, {
          color: "#F8FAFC",
          fontSize: "15px",
          fontWeight: "500",
          lineHeight: "1.25",
          letterSpacing: "0.02em",
          whiteSpace: "nowrap",
        }, displayRole);
      }
    }

    return {
      render(t) {
        for (const item of items) item.render(t);
        if (cornerBadge) {
          const vis = ease(t / 0.25);
          cornerBadge.style.opacity = String(Math.max(0.92, vis));
          cornerBadge.style.visibility = "visible";
        }
      },
    };
  };
})();
