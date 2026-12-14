/* Rich topic choreographer for Lanshu v9-clay (Three.js Clay Town).
 * Supports structured AI storyboard layouts (bars, compare, number, steps, journey, formula,
 * warning, receipt, hero, summary) with 3D clay bar charts, contrasting plinths, stepped
 * platforms, and all 9 handcrafted clay props.
 */
const CLAY_TERMS = {
  home: /房贷|房子|住房|买房|家庭|家里|房屋|租房/,
  document: /健康告知|条款|合同|保单|材料|凭证|文件|资料|清单|签字/,
  money: /预算|保费|价格|存款|储蓄|积蓄|费用|支出|消费|投资|现金|资金|金额|养老金/,
  health: /医院|医疗|住院|手术|体检|生病|门诊|治疗|药品|药费|重疾|疾病|健康/,
  shield: /保障责任|保障范围|保险|保障|风险|理赔|赔付|意外|报销|保护|安全/,
  clock: /等待期|时间|到期|每年|每月|日期|年期|以后|之前|期限|分钟|小时|早上/,
  people: /同事|朋友|用户|医生|孩子|家长|父母|伴侣|人群|本人|客户|小朋友/,
  map: /路径|路线|步骤|流程|地址|地方|到达|顺序|位置|方向/,
};

function clayTopic(text, preferred, cue = '') {
  const matches = Object.entries(CLAY_TERMS)
    .map(([motif, pattern]) => ({ motif, match: text.match(pattern) }))
    .filter(entry => entry.match)
    .sort((a, b) => a.match.index - b.match.index);
  const focus = matches.find(entry => entry.motif === preferred) || matches[0];
  const term = cue && text.includes(cue) ? cue : focus?.match[0];
  const excerpt = text.trim().split(/[，,。！？；;：:]/).find(part => part.trim()) || '';
  const fallback = Object.hasOwn(CLAY_TERMS, preferred) ? preferred : 'light';
  return { motif: focus?.motif || fallback, term: Array.from(term || excerpt).slice(0, 14).join('') };
}

function clayCueTime(story, line, term, fallback) {
  if (!term || !line.text.includes(term)) return fallback;
  try {
    return Math.max(line.start, Math.min(line.end, story.phrase(line.i, term)));
  } catch {
    if (!line.words?.length) return fallback;
    const target = line.text.replace(/\s/g, '').indexOf(term.replace(/\s/g, ''));
    let offset = 0;
    for (const [word, time] of line.words) {
      offset += word.length;
      if (offset > target) return Math.max(line.start, Math.min(line.end, time));
    }
    return fallback;
  }
}

function planClayLine(story, line, beats) {
  const { start, end, text } = line;
  const beat = line.visual?.layout ? line.visual : (beats.find(item => item.start < end && item.end > start) || {});
  const layout = beat.layout || beat.kind || 'scene';
  const kind = beat.kind || 'scene';
  const emphasize = (phrase) => (line.emphasis || []).find(term => phrase.includes(term))
    || (beat.keywords || []).find(term => phrase.includes(term));
  const focus = clayTopic(text, beat.motif, emphasize(text) || beat.cue || beat.headline);
  const reveal = (topic, motion, fallback = start) => ({
    at: clayCueTime(story, line, topic.term, fallback), ...topic, motion,
  });

  if (layout === 'bars' && Array.isArray(beat.bars) && beat.bars.length >= 2) {
    return {
      layout: 'bars',
      kind: 'number',
      bars: beat.bars.slice(0, 4),
      reveals: beat.bars.slice(0, 4).map((b, idx) => ({
        at: start + (end - start) * (idx * 0.16),
        motif: focus.motif,
        term: `${String(b.label || '').slice(0, 6)} ${String(b.value_text || b.value || '').slice(0, 6)}`.trim(),
        ratio: Math.min(1, Math.max(0.18, (Number(b.value) || 50) / Math.max(0.1, Number(b.max) || 100))),
        tone: b.tone || 'default',
        motion: 'rise',
      })),
    };
  }

  if (layout === 'compare' && beat.compare) {
    return {
      layout: 'compare',
      kind: 'compare',
      reveals: [
        reveal({ motif: focus.motif, term: String(beat.compare.left_body || beat.compare.left_title || '对比 A').slice(0, 12) }, 'slide', start),
        reveal({ motif: 'shield', term: String(beat.compare.right_body || beat.compare.right_title || '关键做法').slice(0, 12) }, 'slide', start + (end - start) * 0.45),
      ],
    };
  }

  if (layout === 'steps' || layout === 'journey') {
    const items = (layout === 'journey'
      ? (beat.landmarks || []).map(x => ({ detail: x }))
      : (beat.steps || [])).slice(0, 3);
    if (items.length >= 2) {
      return {
        layout: 'steps',
        kind: 'steps',
        reveals: items.map((st, idx) => reveal(
          { motif: idx === 0 ? focus.motif : idx === 1 ? 'document' : 'shield', term: String(st.detail || st.title || '').slice(0, 12) },
          idx ? 'hop' : 'drop',
          start + (end - start) * (idx / items.length) * 0.72,
        )),
      };
    }
  }

  if (layout === 'number' && beat.metric) {
    return {
      layout: 'number',
      kind: 'number',
      reveals: [reveal({ ...focus, term: String(beat.metric.display || beat.cue || focus.term).slice(0, 12) }, 'drop', start)],
    };
  }

  if (kind === 'compare') {
    const pivot = /还是|相比|相对|而是|而非|不过|对比|和|与/.exec(text);
    if (pivot) {
      const before = text.slice(0, pivot.index);
      const left = before.split(/[，,。；;：:]/).filter(part => part.trim()).at(-1) || before;
      const option = left.match(/(?:到底算|分清是|说是|算是|究竟是)(.+)$/)?.[1] || left;
      const right = text.slice(pivot.index + pivot[0].length);
      const topics = [clayTopic(option, beat.motif, emphasize(option) || beat.cue),
                      clayTopic(right, undefined, emphasize(right))];
      if (topics.every(topic => topic.term)) {
        return { layout: 'compare', kind, reveals: [
          reveal(topics[0], 'slide'),
          reveal(topics[1], 'slide', start + (end - start) * 0.55),
        ] };
      }
    }
  }
  const scene = kind === 'warning' || kind === 'opening' || kind === 'close' ? kind : 'scene';
  return { layout, kind: scene, reveals: [reveal(focus, scene === 'warning' ? 'rise' : 'drop')] };
}

function makeClayProps(api, tone) {
  const { THREE, M, rbox, mesh, CL } = api;
  const paper = M('#fff6e7');
  const butter = M(tone === 'cool' ? '#9ed6f4' : '#ffd45c');
  const blue = M('#8bc7e7');
  const green = M('#a4d9b2');
  const plum = M('#736283');
  const peach = M(tone === 'warm' ? '#f69980' : '#f5b3a6');
  const brown = M('#a97960');
  const amber = M('#e0a044');
  const clay = M('#f7e0c2');
  const red = M('#d96d5d');
  const soft = new THREE.SphereGeometry(0.5, 24, 16);
  const coin = new THREE.CylinderGeometry(0.45, 0.45, 0.13, 32);
  const cylinder = new THREE.CylinderGeometry(0.5, 0.5, 1, 32);
  const box = (parent, size, xyz, material) => mesh(rbox(...size), material, ...xyz, parent);
  const ball = (parent, xyz, scale, material) => {
    const object = mesh(soft, material, ...xyz, parent);
    object.scale.set(...scale);
    return object;
  };
  const face = (object, y, z) => CL.dotFace(object, y, z, 0.19, 0.76);

  const builders = {
    home(group) {
      box(group, [1.3, 0.96, 0.95], [0, 0.53, 0], paper);
      const roof = mesh(new THREE.ConeGeometry(1.02, 0.74, 4), peach, 0, 1.23, 0, group);
      roof.rotation.y = Math.PI / 4;
      box(group, [0.31, 0.58, 0.07], [0, 0.31, 0.49], brown);
      for (const x of [-0.41, 0.41]) box(group, [0.26, 0.3, 0.07], [x, 0.63, 0.49], blue);
      box(group, [0.19, 0.36, 0.2], [0.37, 1.36, -0.19], brown);
    },
    document(group) {
      box(group, [1.45, 1.64, 0.24], [0, 0.86, 0], brown);
      box(group, [1.29, 1.48, 0.07], [0, 0.86, 0.145], paper);
      box(group, [0.48, 0.22, 0.17], [0, 1.61, 0.17], butter);
      for (const y of [0.48, 0.8, 1.12]) {
        box(group, [0.15, 0.14, 0.055], [-0.41, y, 0.2], green);
        box(group, [0.55, 0.07, 0.05], [0.09, y, 0.2], blue);
      }
    },
    money(group) {
      for (const [x, count] of [[-0.37, 5], [0.36, 3]]) {
        for (let i = 0; i < count; i++) mesh(coin, i % 2 ? amber : butter, x, 0.1 + 0.145 * i, 0, group);
      }
      const standing = mesh(coin, butter, 0.12, 1.03, 0.36, group);
      standing.rotation.x = Math.PI / 2;
      box(group, [0.09, 0.3, 0.025], [0.12, 1.03, 0.437], amber);
      box(group, [0.27, 0.09, 0.025], [0.12, 1.03, 0.44], amber);
    },
    health(group) {
      box(group, [1.57, 1.16, 0.81], [0, 0.62, 0], paper);
      box(group, [0.66, 0.27, 0.23], [0, 1.29, -0.04], red);
      box(group, [0.16, 0.63, 0.09], [0, 0.64, 0.43], red);
      box(group, [0.63, 0.16, 0.09], [0, 0.64, 0.44], red);
      for (const x of [-0.55, 0.55]) box(group, [0.15, 0.12, 0.1], [x, 0.99, 0.41], blue);
    },
    shield(group) {
      const shape = new THREE.Shape();
      shape.moveTo(-0.68, 1.5);
      shape.quadraticCurveTo(0, 1.48, 0, 1.71);
      shape.quadraticCurveTo(0.22, 1.49, 0.68, 1.5);
      shape.quadraticCurveTo(0.71, 0.52, 0, 0.15);
      shape.quadraticCurveTo(-0.71, 0.52, -0.68, 1.5);
      const geometry = new THREE.ExtrudeGeometry(shape, { depth: 0.19, bevelEnabled: true,
        bevelSize: 0.07, bevelThickness: 0.06, bevelSegments: 3, steps: 1 });
      mesh(geometry, green, 0, 0, -0.12, group);
      const left = box(group, [0.31, 0.13, 0.08], [-0.17, 0.84, 0.14], paper);
      const right = box(group, [0.54, 0.13, 0.08], [0.09, 0.92, 0.14], paper);
      left.rotation.z = -0.64;
      right.rotation.z = 0.79;
    },
    clock(group) {
      box(group, [1, 0.16, 0.64], [0, 0.13, 0], plum);
      const clock = mesh(cylinder, blue, 0, 0.9, 0, group);
      clock.rotation.x = Math.PI / 2;
      clock.scale.set(1.43, 0.28, 1.43);
      const dial = mesh(cylinder, paper, 0, 0.9, 0.155, group);
      dial.rotation.x = Math.PI / 2;
      dial.scale.set(1.17, 0.06, 1.17);
      for (const angle of [0, Math.PI / 2, Math.PI, Math.PI * 1.5]) {
        ball(group, [0.47 * Math.sin(angle), 0.9 + 0.47 * Math.cos(angle), 0.19], [0.08, 0.08, 0.05], plum);
      }
      const minute = box(group, [0.08, 0.42, 0.05], [0, 1.04, 0.21], plum);
      const hour = box(group, [0.29, 0.08, 0.06], [0.1, 0.9, 0.22], red);
      return (progress) => {
        const angle = Math.PI * (0.5 - progress);
        minute.position.set(0.12 * Math.cos(angle), 0.9 + 0.12 * Math.sin(angle), 0.21);
        minute.rotation.z = angle - Math.PI / 2;
        hour.rotation.z = progress * 0.25;
      };
    },
    people(group) {
      for (const [x, fabric, width] of [[-0.37, blue, 1], [0.4, peach, 0.85]]) {
        box(group, [0.59 * width, 0.65 * width, 0.47], [x, 0.42 * width, 0], fabric);
        const head = ball(group, [x, 1.02 * width, 0], [0.66 * width, 0.65 * width, 0.67 * width], clay);
        face(head, 0.01, 0.43);
      }
    },
    map(group) {
      box(group, [1.75, 0.2, 1.23], [0, 0.16, 0], green);
      for (let i = 0; i < 5; i++) {
        box(group, [0.22, 0.05, 0.1], [-0.61 + i * 0.25, 0.28, 0.26 - i * 0.11], paper);
      }
      for (const [x, z, color] of [[-0.61, 0.27, blue], [0.56, -0.24, peach]]) {
        box(group, [0.09, 0.47, 0.09], [x, 0.51, z], paper);
        ball(group, [x, 0.82, z], [0.49, 0.52, 0.48], color);
      }
    },
    light(group) {
      box(group, [0.55, 0.38, 0.52], [0, 0.42, 0], blue);
      const bulb = ball(group, [0, 1.03, 0], [0.91, 0.97, 0.86], butter);
      face(bulb, 0.01, 0.43);
      for (const x of [-0.72, 0.72]) {
        const ray = box(group, [0.22, 0.105, 0.12], [x, 1.04, 0.05], butter);
        ray.rotation.z = x * 0.42;
      }
    },
  };

  return { builders, box, ball, paper, butter, peach, red, blue, green, amber };
}

window.Beats = function (api) {
  const { story, THREE, Kit, CL, C, V } = api;
  const inputs = window.ACQUISITION_BEATS || [];
  const { builders, box, ball, paper, butter, peach, red, blue, green, amber } = makeClayProps(api, window.ACQUISITION_OPTIONS?.tone);
  const staged = [];
  const representatives = new Set();

  for (const line of story.lines) {
    const slot = api.slotOf(line.i);
    if (!slot) continue;
    const station = api.station(slot.k);
    const row = station.slot(slot.j);
    const plan = planClayLine(story, line, inputs);
    const { reveals, kind, layout } = plan;
    const representative = !representatives.has(slot.k);
    representatives.add(slot.k);
    const start = Math.max(0, line.start - 0.12);
    const end = line.end + 0.1;
    const stage = new THREE.Group();
    station.group.add(stage);
    stage.position.set(row.cx - station.cx, 0, row.cz - station.cz);
    api.face(stage);
    station.rowLen[slot.j] = reveals.length > 1 ? 7.6 : 6.0;

    box(stage, [reveals.length > 1 ? 6.2 : 4.2, 0.22, 1.85], [0, 0.12, 0],
      kind === 'warning' ? peach : paper);

    const slots = reveals.map((item, index) => {
      const { at, motif, term, motion } = item;
      const spread = reveals.length === 2 ? 2.45 : reveals.length >= 3 ? 1.72 : 0;
      const x = (index - (reveals.length - 1) / 2) * spread;
      const prop = new THREE.Group();
      stage.add(prop);

      let animate = null;
      let labelY = 1.98;
      if (layout === 'bars') {
        const barH = 0.75 + 1.65 * (item.ratio || 0.6);
        const mat = item.tone === 'accent' ? amber : item.tone === 'warn' ? red : item.tone === 'ok' ? green : blue;
        box(prop, [0.92, barH, 0.88], [0, barH / 2, 0], mat);
        box(prop, [0.98, 0.12, 0.94], [0, barH + 0.04, 0], butter);
        labelY = barH + 0.42;
      } else {
        animate = (builders[motif] || builders.light)(prop);
      }

      if (term) {
        api.stick(Kit.label({
          text: term,
          tone: kind === 'warning' ? 'warn' : index === reveals.length - 1 ? 'accent' : 'sky',
          stem: true, size: 'sm', fi: 0.14, fo: 0.14, win: [Math.min(at + 0.08, end - 0.14), end],
        }), () => prop.localToWorld(V(0, labelY, 0)));
      }
      if (kind === 'steps') {
        const plinthH = 0.14 + index * 0.16;
        box(stage, [1.46, plinthH, 1.24], [x, 0.22 + plinthH / 2, 0], index % 2 ? blue : butter);
      } else if (layout === 'compare') {
        box(stage, [2.05, 0.14, 1.38], [x, 0.28, 0], index === 0 ? peach : green);
      }
      const approach = Math.min(0.34, Math.max(0.10, (line.end - at) * 0.35));
      return { prop, animate, x, at, approach, motion, direction: index ? 1 : -1, stepLift: kind === 'steps' ? 0.28 + index * 0.16 : 0.24 };
    });

    const sparks = Array.from({ length: kind === 'warning' ? 4 : 3 }, (_, index) => {
      const object = ball(stage, [0, 0, 0], [0.09, 0.09, 0.09], kind === 'warning' ? red : butter);
      return { object, angle: index * 2.2 + 0.4 };
    });
    const recapAt = representative && story.recap ? story.recap.start : Infinity;
    const active = (time) => {
      const recap = time >= recapAt;
      stage.visible = recap || (time >= start && time < end);
      if (!stage.visible) return;

      for (const { prop, animate, x, at, approach, direction, motion, stepLift } of slots) {
        const progress = recap ? 1 : C.pr(time, at, approach);
        prop.visible = recap || time >= at;
        if (!prop.visible) continue;
        const u = C.E.o3(progress);
        prop.position.set(x, stepLift, 0);
        if (layout === 'bars') {
          prop.scale.set(1, Math.max(0.05, u), 1);
        } else {
          prop.scale.setScalar(Math.max(0.01, 0.55 + 0.45 * u));
          if (motion === 'slide') prop.position.x += direction * (1 - u) * 1.05;
          if (motion === 'rise') prop.scale.setScalar(Math.max(0.01, C.E.back(progress)));
          if (motion === 'hop') prop.position.y += 0.64 * Math.sin(Math.PI * progress);
          if (motion === 'drop') prop.position.y += 1.25 * (1 - C.E.i2(progress));
          if (progress >= 1 && !recap) CL.squash(prop, time, at + approach, 0.7);
        }
        if (animate) animate(recap ? 1 : C.pr(time, at, Math.max(0.1, line.end - at)));
      }

      const trigger = slots[0].at + slots[0].approach;
      const burst = C.pr(time, trigger, 0.32);
      for (const { object, angle } of sparks) {
        object.visible = !recap && burst > 0 && burst < 1;
        if (object.visible) {
          const radius = 0.48 + 1.08 * C.E.o2(burst);
          object.position.set(slots[0].x + radius * Math.cos(angle), 0.34 + 0.34 * Math.sin(Math.PI * burst), 0.72 * radius * Math.sin(angle));
          object.scale.setScalar(0.13 * (1 - burst));
        }
      }
    };
    staged.push(active);
  }

  return { render(time) { for (const active of staged) active(time); } };
};
