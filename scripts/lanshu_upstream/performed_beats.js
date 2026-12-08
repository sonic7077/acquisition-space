/* Scene actions for the pinned Lanshu starter drivers. Story content enters only text nodes. */
(function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const shapes = {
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
  const palette = {
    "v1-editorial": ["#6c2625", "#e0ba9b", "#f7efe2"],
    "v2-signal": ["#c9f65a", "#628eac", "#182730"],
    "v3-notebook": ["#275892", "#bd3d28", "#ece4ce"],
    "v4-paper": ["#66723d", "#ac5337", "#f3daae"],
    "v5-comic": ["#1b1c29", "#dc2166", "#ffd644"],
    "v7-drafting": ["#ecf4fd", "#f2ad78", "#204565"],
    "v8-chalkboard": ["#f7e9b6", "#e6a58f", "#2c534a"],
    "v10-reasoning": ["#d6edff", "#abacff", "#1e4063"],
    "v11-casefile": ["#754638", "#a63823", "#f6e6b9"],
  };
  const clamp = (value) => Math.min(1, Math.max(0, value));
  const ease = (value) => 1 - (1 - clamp(value)) ** 3;
  const quantity = /\d+(?:[.,]\d+)*\s*(?:万元|亿元|分钟|小时|[万亿元%％年月天岁次倍份])?|百分之[零一二两三四五六七八九十百千万点]+|[零一二两三四五六七八九十百千万点]+[亿万元天岁年次倍份]/g;
  const packetPath = [{ x: 80, y: 115 }, { x: 150, y: 25 }, { x: 650, y: 25 }, { x: 720, y: 115 }];
  const subjectMotifs = {
    home: /房屋|家里|住房|房贷/,
    document: /保单|条款|合同|材料|资料|清单/,
    money: /预算|保费|金额|消费|投资|价格|支出/,
    health: /医院|医疗|住院|手术|疾病|药品/,
    shield: /保障|保险|理赔|风险|赔付|意外/,
    clock: /等待期|时间|期限|多久|到期/,
    people: /家人|同事|朋友|父母|孩子|用户/,
    map: /路径|流程|步骤|地址|位置|顺序/,
  };

  function model(line, story) {
    const data = line.visual || {};
    let cueTime = Number.isFinite(data.cue_at) ? data.cue_at : line.start + (line.end - line.start) * 0.37;
    const emphasis = line.emphasis?.find(term => line.text.includes(term));
    if (emphasis) {
      try { cueTime = story.phrase(line.i, emphasis); } catch { /* keep the measured interval */ }
    }
    cueTime = Math.max(line.start, Math.min(line.end - 0.1, cueTime));
    return {
      label: emphasis || data.label || line.text.slice(0, 10),
      cue: emphasis || (data.cue && line.text.includes(data.cue) ? data.cue : ""),
      cueTime,
      kind: data.kind || "scene",
      motif: data.motif in shapes ? data.motif : "light",
    };
  }

  function svg(parent, tag, attributes) {
    const node = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
    parent.appendChild(node);
    return node;
  }

  function icon(canvas, name, x, y, radius, color) {
    return svg(canvas, "path", {
      d: shapes[name], transform: "translate(" + (x - radius / 2) + " " + (y - radius / 2) + ") scale(" + radius / 100 + ")",
      fill: "none", stroke: color, "stroke-width": 5.4, "stroke-linejoin": "round", "stroke-linecap": "round",
    });
  }

  function subjects(text, data) {
    const clauses = data.kind === "compare"
      ? text.split(/还是|而是|相比|与(?=.{2,}相比)|对比/, 2)
      : text.split(/[，,；;、]\s*(?=接着|然后|再|最后|第[一二三四五六七八九十\d]+[步点])/, 3);
    if (clauses.length < 2) return [data.motif, data.kind === "steps" ? "map" : "light"];
    return clauses.map((clause, index) => {
      const match = Object.entries(subjectMotifs).find(([, pattern]) => pattern.test(clause));
      return match?.[0] || (index ? "light" : data.motif);
    });
  }

  function diagram(api, box, line, style, options) {
    const data = model(line, api.story);
    const [ink, alternate, fill] = palette[style];
    const accent = ({ warm: "#c57549", cool: "#4297bc" })[options.tone] || alternate;
    const container = document.createElement("div");
    container.className = "acq-beat-art";
    Object.assign(container.style, {
      position: "absolute", left: box.x + "px", top: box.y + "px",
      width: box.width + "px", height: box.height + "px", opacity: "0",
    });
    container.dataset.shot = data.kind;
    box.parent.appendChild(container);
    const canvas = svg(container, "svg", { width: "100%", height: "100%", viewBox: "0 0 800 370", color: ink });
    const wire = style === "v2-signal" ? api.Kit.wire(canvas, { color: ink, base: accent, width: 4 }) : null;
    const visual = svg(canvas, "g", {});
    const amounts = (line.text.match(quantity) || []).map(value => value.trim());
    const amount = amounts.find(value => line.visual?.cue && value.startsWith(line.visual.cue)) || amounts[0];
    const comicNumber = style === "v5-comic" && data.kind === "number" && amount;
    let signals = [];
    if (data.kind === "compare" || data.kind === "steps") {
      const compare = data.kind === "compare";
      const props = subjects(line.text, data);
      const centers = props.length === 2 ? [210, 590] : [145, 400, 655];
      const track = svg(visual, "path", { d: "M" + centers[0] + " 155H" + centers.at(-1), fill: "none", stroke: accent,
        "stroke-width": 5, "stroke-dasharray": compare ? "8 18" : "none" });
      const markers = centers.map((x, i) => {
        const g = svg(visual, "g", {});
        svg(g, "circle", { cx: x, cy: 155, r: 78, fill, stroke: ink, "stroke-width": 3 });
        icon(g, props[i], x, 155, 101, ink);
        return (phase) => { g.style.opacity = String(0.27 + 0.73 * ease(phase * 2.6 - i * 0.48)); };
      });
      signals = [phase => { track.style.opacity = String(ease(phase * 2)); }, ...markers];
    } else if (data.kind === "number" && amount) {
      if (!comicNumber) {
        const value = svg(visual, "text", { x: 463, y: 197, fill: accent, "font-size": 125,
          "font-weight": 850, "text-anchor": "middle", "font-family": "Noto Sans SC,sans-serif" });
        value.textContent = amount;
        signals.push(phase => { value.style.opacity = String(ease(phase * 2.4)); });
      }
      icon(visual, data.motif, 154, 158, 150, ink);
    } else {
      const warning = data.kind === "warning";
      if (warning) {
        svg(visual, "path", { d: "M400 29 535 242H265Z", fill, stroke: accent, "stroke-width": 7, "stroke-linejoin": "round" });
      } else {
        svg(visual, "circle", { cx: 400, cy: 147, r: 108, fill, stroke: accent, "stroke-width": 4 });
      }
      const glyph = icon(visual, data.motif, 400, 150, 147, ink);
      signals.push(phase => {
        glyph.style.strokeDasharray = "610";
        glyph.style.strokeDashoffset = String(610 * (1 - ease(phase * 2.4)));
      });
    }
    const excerpt = line.text.replace(/[。！？；;!?]+$/, "");
    const phrase = data.kind === "number" && amount
      ? (Array.from(excerpt).length <= 16 ? excerpt : amount)
      : Array.from(data.label).slice(0, 16).join("");
    let chalk = null;
    if (style === "v3-notebook") {
      const label = document.createElement("div");
      label.textContent = phrase;
      Object.assign(label.style, {
        position: "absolute", left: "17%", top: "69%", width: "66%", textAlign: "center",
        color: ink, fontSize: Math.min(58, Math.round(box.width * .045)) + "px",
        fontFamily: "'Long Cang', 'Noto Serif SC', serif", whiteSpace: "nowrap",
      });
      container.appendChild(label);
      api.write(label, data.cueTime, Math.min(.85, Math.max(.2, (line.end - data.cueTime) * .72)), "ink");
    } else if (style === "v8-chalkboard") {
      const text = Array.from(data.cue || phrase).slice(0, 12).join("");
      const size = Math.min(62, Math.floor(box.width / Math.max(text.length + 2, 9)));
      const x = Math.round(box.x + (box.width - api.wlen(text) * size) / 2);
      const end = Math.min(line.end, data.cueTime + .9);
      chalk = api.T(box.panel, x, Math.round(box.y + box.height * .72), size,
        [[text, data.cueTime, end, "cy"]]);
    } else {
      const label = svg(canvas, "text", {
        x: 400, y: 311, fill: ink, "font-size": data.label.length > 10 ? 43 : 51, "font-weight": 800,
        "font-family": "Noto Sans SC,sans-serif", "text-anchor": "middle",
      });
      label.textContent = phrase;
    }
    if (style === "v10-reasoning" && data.cue) api.keys(line.i, [data.cue]);
    const impact = { warning: "注意！", compare: "对比", number: amount }[data.kind];
    const comic = style === "v5-comic" && impact
      ? api.sfx(impact, container,
                Math.round(box.width * (comicNumber ? .46 : .12)),
                Math.round(box.height * (comicNumber ? .29 : .14)),
                { size: comicNumber ? Math.min(115, Math.floor(box.width / Math.max(impact.length * 3, 9))) : 60 }) : null;
    if (comic) api.boom(data.cueTime, 8, .18);
    return {
      element: container,
      render(t) {
        const total = Math.max(.15, line.end - line.start);
        const age = t - line.start;
        const reveal = ease((age + .12) / Math.min(.26, total * .22));
        const tail = style === "v11-casefile" ? 1 : ease((line.end + .12 - t) / Math.min(.27, total * .30));
        const visible = Math.min(reveal, tail);
        container.style.opacity = String(visible);
        if (chalk) chalk.el.style.opacity = String(visible);
        if (comic) comic.render(t, data.cueTime,
          comicNumber ? line.end : Math.min(line.end, data.cueTime + .65), { s0: 1.33 });
        if (!visible) return;
        const phase = clamp((t - data.cueTime + .14) / Math.max(.26, line.end - data.cueTime));
        if (wire) {
          wire.render(t, packetPath,
            { draw: ease((t - data.cueTime) * 3.5), live: t >= data.cueTime, t0: data.cueTime, rate: 1.1 });
        }
        for (const set of signals) set(phase);
        visual.style.transform = "translateY(" + ((1 - ease(age / .6)) * 18) + "px)";
      },
    };
  }

  function layout(api, line, style, caseCards) {
    const i = line.i;
    switch (style) {
      case "v1-editorial":
        return { parent: api.station(api.chapterOf(i)).el, x: 280, y: 324, width: 1360, height: 480 };
      case "v2-signal":
        return { parent: api.station(api.chapterOf(line)), x: 290, y: 295, width: 1340, height: 530 };
      case "v3-notebook": {
        const p = api.cardPlan(i);
        return { parent: p.st.el, x: p.slot.x, y: p.slot.y, width: p.slot.w, height: p.slot.h };
      }
      case "v4-paper": {
        const spot = api.spot(i);
        return { parent: api.world, x: spot.x - 580, y: api.FLOOR - 580, width: 1160, height: 545 };
      }
      case "v5-comic": {
        const frame = api.frame(i);
        return { parent: frame.el, x: 38, y: 34, width: frame.w - 76, height: frame.h - 70 };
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
        const p = api.cardPlan(i);
        const card = api.card(p.st.k, { kind: "index", x: p.x, y: p.y, w: p.cw, h: p.ch,
          at: line.start - 0.25, pin: "red", rot: i % 2 ? -1.3 : 1.3 });
        const previous = caseCards.get(p.st.k);
        if (previous) {
          const [a, b] = api.Kit.ties(previous, card);
          api.string(a, b, { at: line.start, dur: Math.min(.55, (line.end - line.start) * .4), sound: false });
        }
        caseCards.set(p.st.k, card);
        return { parent: card.el, x: 12, y: 7, width: p.cw - 24, height: p.ch - 14 };
      }
    }
    throw new Error("Unmapped Lanshu scene " + style);
  }

  function cinematic(api, line) {
    const { THREE } = api;
    const data = model(line, api.story);
    const station = api.stationOf(line.i);
    const holder = new THREE.Group();
    station.group.add(holder);
    const tinted = { home: 0x82c0e7, document: 0xb8ceeb, money: 0xe4b354, health: 0x79d8c5, shield: 0x6c9bd6,
      clock: 0x909fe0, people: 0xc79abe, map: 0x97bc8e, light: 0xf4ba6d };
    const color = tinted[data.motif];
    const material = new THREE.MeshStandardMaterial({ color, metalness: .32, roughness: .32 });
    const shapes3d = {
      home: () => new THREE.BoxGeometry(2.2, 1.7, 1.4),
      document: () => new THREE.BoxGeometry(1.6, 2.1, .2),
      money: () => new THREE.CylinderGeometry(.85, .85, .28, 32),
      health: () => new THREE.BoxGeometry(1.2, 1.7, .65),
      shield: () => new THREE.IcosahedronGeometry(1.15, 1),
      clock: () => new THREE.TorusGeometry(.85, .23, 12, 32),
      people: () => new THREE.CapsuleGeometry(.38, 1.05, 4, 12),
      map: () => new THREE.BoxGeometry(2.1, 1.35, .18),
      light: () => new THREE.SphereGeometry(.8, 22, 16),
    };
    const count = data.kind === "compare" ? 2 : data.kind === "steps" ? 3 : 1;
    const objects = Array.from({ length: count }, (_, i) => {
      const object = new THREE.Mesh(shapes3d[data.motif](), material);
      object.position.set((i - (count - 1) / 2) * 2.35, 2.8, 0);
      holder.add(object);
      return object;
    });
    const title = api.text(data.label.slice(0, 15), 8.0, 1.8, { font: '700 92px "Noto Sans SC"', tint: "#f4f8ff" });
    title.mesh.position.set(0, 4.7, 0);
    holder.add(title.mesh);
    station.fit({ x0: -5.5, x1: 5.5, y0: 1.0, y1: 6.1 }, line.start, line.end);
    return {
      render(t) {
        holder.visible = t >= line.start - .18 && t <= line.end + .10;
        if (!holder.visible) return;
        const local = t - line.start;
        const u = ease((t - data.cueTime + .18) / .55);
        title.mesh.scale.setScalar(.89 + .11 * ease(local / .4));
        objects.forEach((mesh, i) => {
          const growth = .15 + .85 * ease(u * 1.65 - .26 * i);
          mesh.scale.setScalar(growth);
          mesh.rotation.y = .45 + local * .48 + .18 * i;
          mesh.rotation.x = data.motif === "money" ? 1.38 + local * .14 : local * .13;
          mesh.position.y = 2.6 + .35 * Math.sin(local * 1.7 + i);
        });
        api.hot(u * 1.8, station.at(1.4, 4.0, 2.3));
      },
    };
  }

  function sitcom(api, line) {
    const data = model(line, api.story);
    const station = api.stationOf(line.i);
    const index = station.lines.indexOf(line.i);
    const pair = api.cast(station);
    const left = index % 2 === 0;
    const speaker = pair[left ? 0 : 1], listener = pair[left ? 1 : 0];
    const next = api.story.line(station.lines[index + 1]);
    const dialog = data.label.slice(0, 16);
    const bubble = api.bubble({ text: dialog, size: 48, maxW: 820, tail: "down",
      along: left ? .18 : .82, tip: left ? [-30, 76] : [30, 76],
      times: api.alignTimes(api.Kit.units(dialog), line) });
    bubble.place(station.cx + (left ? -510 : 510), api.FEET - 455);
    speaker.cue(line.start, { face: "happy", arms: left ? ["down", "point"] : ["point", "down"] });
    speaker.cue(line.end, { face: "smile", arms: ["down", "down"] });
    listener.cue(data.cueTime, { face: data.kind === "warning" ? "worried" : "surprised" });
    listener.hop(data.cueTime, data.kind === "warning" ? 12 : 28, .32);
    listener.cue(Math.min(line.end, data.cueTime + .48), { face: "smile" });
    if (data.cue && line.text.includes(data.cue)) api.mark(line.i, data.cue);
    const end = next ? Math.min(line.end + .25, next.start) : Math.min(station.end, line.end + .25);
    return { render(t) { bubble.render(t, line.start, end); } };
  }

  window.Beats = function (api) {
    const style = window.ACQUISITION_STYLE;
    const options = window.ACQUISITION_OPTIONS || {};
    const story = api.story;
    const closing = story.end ? story.end.line : null;
    const caseCards = new Map();
    const items = story.lines.filter(line => line.i !== closing).map(line => {
      if (style === "v6-cinematic") return cinematic(api, line);
      if (style === "v12-sitcom") return sitcom(api, line);
      const box = layout(api, line, style, caseCards);
      const art = diagram(api, box, line, style, options);
      if (style === "v4-paper") {
        const shadow = api.shadowFor(box.x, box.width, 120);
        return { render(t) {
          api.standUp(art.element, shadow, t, line.start, .45, null, 0, 270, 1350);
          art.render(t);
        } };
      }
      return art;
    });
    return { render(t) { for (const item of items) item.render(t); } };
  };
})();
