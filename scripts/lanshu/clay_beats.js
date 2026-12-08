/* Topic adapter for the Lanshu v9-clay starter. The data comes from the
 * storyboard; the upstream kit owns the town, camera, captions and recap. */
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
  return { motif: focus?.motif || fallback, term: Array.from(term || excerpt).slice(0, 16).join('') };
}

function clayCueTime(story, line, term, fallback) {
  // Mixed Latin/Chinese phrases may cross a tokenizer boundary. Use the
  // timestamp of the containing word in that case, still inside this line.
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
  const beat = beats.find(item => item.start < end && item.end > start);
  const kind = beat?.kind || 'scene';
  const emphasize = (phrase) => line.emphasis?.find(term => phrase.includes(term));
  const focus = clayTopic(text, beat?.motif, emphasize(text) || beat?.cue);
  const reveal = (topic, motion, fallback = start) => ({
    at: clayCueTime(story, line, topic.term, fallback), ...topic, motion,
  });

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
        return { kind, reveals: [
          reveal(topics[0], 'slide'),
          reveal(topics[1], 'slide', start + (end - start) * .55),
        ] };
      }
    }
  }
  if (kind === 'steps') {
    const markers = [...text.matchAll(/(?:^|[，,。；;、])\s*(先|接着|然后|再|最后|第[一二三四五六七八九十\d]+[步点])|再(?=核对|检查|记录|对照|确认|看|算|查|选)/g)];
    if (markers.length > 1) {
      return { kind, reveals: markers.slice(0, 3).map((marker, index) => {
        const following = text.slice(marker.index + marker[0].length, markers[index + 1]?.index);
        const topic = clayTopic(following, undefined, emphasize(following));
        const term = topic.term || marker[1] || marker[0];
        return reveal({ motif: topic.term ? topic.motif : focus.motif, term }, index ? 'hop' : 'drop',
          clayCueTime(story, line, marker[1] || marker[0], start + (end - start) * index / markers.length));
      }) };
    }
  }
  if (kind === 'number') {
    const number = text.match(/\d+(?:[.,，]\d+)*(?:\s*(?:万元|亿元|元|万|亿|%|％|天|月|年|岁|次|倍|笔|份|分钟|小时))?|百分之[零一二两三四五六七八九十百千万点]+|[零一二两三四五六七八九十百千万点]+(?:万|亿|元|天|岁|年|次|倍|份)/);
    if (number) return { kind, reveals: [reveal({ ...focus, term: number[0] }, 'drop')] };
  }
  const scene = kind === 'warning' || kind === 'opening' || kind === 'close' ? kind : 'scene';
  return { kind: scene, reveals: [reveal(focus, scene === 'warning' ? 'rise' : 'drop')] };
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
  const soft = new THREE.SphereGeometry(.5, 24, 16);
  const coin = new THREE.CylinderGeometry(.45, .45, .13, 32);
  const cylinder = new THREE.CylinderGeometry(.5, .5, 1, 32);
  const box = (parent, size, xyz, material) => mesh(rbox(...size), material, ...xyz, parent);
  const ball = (parent, xyz, scale, material) => {
    const object = mesh(soft, material, ...xyz, parent);
    object.scale.set(...scale);
    return object;
  };
  const face = (object, y, z) => CL.dotFace(object, y, z, .19, .76);

  const builders = {
    home(group) {
      box(group, [1.3, .96, .95], [0, .53, 0], paper);
      const roof = mesh(new THREE.ConeGeometry(1.02, .74, 4), peach, 0, 1.23, 0, group);
      roof.rotation.y = Math.PI / 4;
      box(group, [.31, .58, .07], [0, .31, .49], brown);
      for (const x of [-.41, .41]) box(group, [.26, .3, .07], [x, .63, .49], blue);
      box(group, [.19, .36, .2], [.37, 1.36, -.19], brown);
    },
    document(group) {
      box(group, [1.45, 1.64, .24], [0, .86, 0], brown);
      box(group, [1.29, 1.48, .07], [0, .86, .145], paper);
      box(group, [.48, .22, .17], [0, 1.61, .17], butter);
      for (const y of [.48, .8, 1.12]) {
        box(group, [.15, .14, .055], [-.41, y, .2], green);
        box(group, [.55, .07, .05], [.09, y, .2], blue);
      }
    },
    money(group) {
      for (const [x, count] of [[-.37, 5], [.36, 3]]) {
        for (let i = 0; i < count; i++) mesh(coin, i % 2 ? amber : butter, x, .1 + .145 * i, 0, group);
      }
      const standing = mesh(coin, butter, .12, 1.03, .36, group);
      standing.rotation.x = Math.PI / 2;
      box(group, [.09, .3, .025], [.12, 1.03, .437], amber);
      box(group, [.27, .09, .025], [.12, 1.03, .44], amber);
    },
    health(group) {
      box(group, [1.57, 1.16, .81], [0, .62, 0], paper);
      box(group, [.66, .27, .23], [0, 1.29, -.04], red);
      box(group, [.16, .63, .09], [0, .64, .43], red);
      box(group, [.63, .16, .09], [0, .64, .44], red);
      for (const x of [-.55, .55]) box(group, [.15, .12, .1], [x, .99, .41], blue);
    },
    shield(group) {
      const shape = new THREE.Shape();
      shape.moveTo(-.68, 1.5);
      shape.quadraticCurveTo(0, 1.48, 0, 1.71);
      shape.quadraticCurveTo(.22, 1.49, .68, 1.5);
      shape.quadraticCurveTo(.71, .52, 0, .15);
      shape.quadraticCurveTo(-.71, .52, -.68, 1.5);
      const geometry = new THREE.ExtrudeGeometry(shape, { depth: .19, bevelEnabled: true,
        bevelSize: .07, bevelThickness: .06, bevelSegments: 3, steps: 1 });
      mesh(geometry, green, 0, 0, -.12, group);
      const left = box(group, [.31, .13, .08], [-.17, .84, .14], paper);
      const right = box(group, [.54, .13, .08], [.09, .92, .14], paper);
      left.rotation.z = -.64;
      right.rotation.z = .79;
    },
    clock(group) {
      box(group, [1, .16, .64], [0, .13, 0], plum);
      const clock = mesh(cylinder, blue, 0, .9, 0, group);
      clock.rotation.x = Math.PI / 2;
      clock.scale.set(1.43, .28, 1.43);
      const dial = mesh(cylinder, paper, 0, .9, .155, group);
      dial.rotation.x = Math.PI / 2;
      dial.scale.set(1.17, .06, 1.17);
      for (const angle of [0, Math.PI / 2, Math.PI, Math.PI * 1.5]) {
        ball(group, [.47 * Math.sin(angle), .9 + .47 * Math.cos(angle), .19], [.08, .08, .05], plum);
      }
      const minute = box(group, [.08, .42, .05], [0, 1.04, .21], plum);
      const hour = box(group, [.29, .08, .06], [.1, .9, .22], red);
      return (progress) => {
        const angle = Math.PI * (.5 - progress);
        minute.position.set(.12 * Math.cos(angle), .9 + .12 * Math.sin(angle), .21);
        minute.rotation.z = angle - Math.PI / 2;
        hour.rotation.z = progress * .25;
      };
    },
    people(group) {
      for (const [x, fabric, width] of [[-.37, blue, 1], [.4, peach, .85]]) {
        box(group, [.59 * width, .65 * width, .47], [x, .42 * width, 0], fabric);
        const head = ball(group, [x, 1.02 * width, 0], [.66 * width, .65 * width, .67 * width], clay);
        face(head, .01, .43);
      }
    },
    map(group) {
      box(group, [1.75, .2, 1.23], [0, .16, 0], green);
      for (let i = 0; i < 5; i++) {
        box(group, [.22, .05, .1], [-.61 + i * .25, .28, .26 - i * .11], paper);
      }
      for (const [x, z, color] of [[-.61, .27, blue], [.56, -.24, peach]]) {
        box(group, [.09, .47, .09], [x, .51, z], paper);
        ball(group, [x, .82, z], [.49, .52, .48], color);
      }
    },
    light(group) {
      box(group, [.55, .38, .52], [0, .42, 0], blue);
      const bulb = ball(group, [0, 1.03, 0], [.91, .97, .86], butter);
      face(bulb, .01, .43);
      for (const x of [-.72, .72]) {
        const ray = box(group, [.22, .105, .12], [x, 1.04, .05], butter);
        ray.rotation.z = x * .42;
      }
    },
  };

  return { builders, box, ball, paper, butter, peach, red, blue };
}

window.Beats = function (api) {
  const { story, THREE, Kit, CL, C, V } = api;
  const inputs = window.ACQUISITION_BEATS || [];
  const { builders, box, ball, paper, butter, peach, red, blue } = makeClayProps(api, window.ACQUISITION_OPTIONS?.tone);
  const staged = [];
  const representatives = new Set();

  for (const line of story.lines) {
    const slot = api.slotOf(line.i);
    if (!slot) continue; // The upstream plaza/title performs the close line.
    const station = api.station(slot.k);
    const row = station.slot(slot.j);
    const { reveals, kind } = planClayLine(story, line, inputs);
    const representative = !representatives.has(slot.k);
    representatives.add(slot.k);
    const start = Math.max(0, line.start - .12);
    const end = line.end + .1;
    const stage = new THREE.Group();
    station.group.add(stage);
    stage.position.set(row.cx - station.cx, 0, row.cz - station.cz);
    api.face(stage);
    station.rowLen[slot.j] = reveals.length > 1 ? 7.5 : 5.9;

    box(stage, [reveals.length > 1 ? 5.95 : 3.9, .19, 1.73], [0, .12, 0],
      kind === 'warning' ? peach : paper);
    const slots = reveals.map(({ at, motif, term, motion }, index) => {
      const x = (index - (reveals.length - 1) / 2) * (reveals.length === 2 ? 2.45 : 1.8);
      const prop = new THREE.Group();
      stage.add(prop);
      const animate = builders[motif](prop);
      if (term) {
        api.stick(Kit.label({ text: term, tone: kind === 'warning' ? 'warn' : index ? 'sky' : 'accent',
          stem: true, size: 'sm', fi: .14, fo: .14, win: [Math.min(at + .1, end - .14), end] }),
        () => prop.localToWorld(V(0, 1.93, 0)));
      }
      if (kind === 'steps') {
        box(stage, [1.48, .1, 1.24], [x, .27, 0], index % 2 ? blue : butter);
      }
      const approach = Math.min(.34, Math.max(.10, (line.end - at) * .35));
      return { prop, animate, x, at, approach, motion, direction: index ? 1 : -1 };
    });

    const sparks = Array.from({ length: kind === 'warning' ? 4 : 3 }, (_, index) => {
      const object = ball(stage, [0, 0, 0], [.09, .09, .09], kind === 'warning' ? red : butter);
      return { object, angle: index * 2.2 + .4 };
    });
    const recapAt = representative && story.recap ? story.recap.start : Infinity;
    const active = (time) => {
      const recap = time >= recapAt;
      stage.visible = recap || (time >= start && time < end);
      if (!stage.visible) return;

      for (const { prop, animate, x, at, approach, direction, motion } of slots) {
        const progress = recap ? 1 : C.pr(time, at, approach);
        prop.visible = recap || time >= at;
        if (!prop.visible) continue;
        const u = C.E.o3(progress);
        prop.position.set(x, kind === 'steps' ? .34 : .22, 0);
        prop.scale.setScalar(Math.max(.01, .55 + .45 * u));
        if (motion === 'slide') prop.position.x += direction * (1 - u) * 1.05;
        if (motion === 'rise') prop.scale.setScalar(Math.max(.01, C.E.back(progress)));
        if (motion === 'hop') prop.position.y += .64 * Math.sin(Math.PI * progress);
        if (motion === 'drop') prop.position.y += 1.25 * (1 - C.E.i2(progress));
        if (progress >= 1 && !recap) CL.squash(prop, time, at + approach, .7);
        if (animate) animate(recap ? 1 : C.pr(time, at, Math.max(.1, line.end - at)));
      }

      const trigger = slots[0].at + slots[0].approach;
      const burst = C.pr(time, trigger, .32);
      for (const { object, angle } of sparks) {
        object.visible = !recap && burst > 0 && burst < 1;
        if (object.visible) {
          const radius = .48 + 1.08 * C.E.o2(burst);
          object.position.set(slots[0].x + radius * Math.cos(angle), .34 + .34 * Math.sin(Math.PI * burst), .72 * radius * Math.sin(angle));
          object.scale.setScalar(.13 * (1 - burst));
        }
      }
    };
    staged.push(active);
  }

  return { render(time) { for (const active of staged) active(time); } };
};
