// 实测 markmap(cards 主题) 渲染后的节点卡片包围盒与树结构 → video/layout.json
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { launchBrowser } from './browser_launch.mjs';

const toolsDir = process.cwd();
const rootDir = path.resolve(toolsDir, '..');
const file = pathToFileURL(path.join(rootDir, 'dist', 'mindmap.html')).href;

// ---- 解析 outline.md 得到树 ----
const md = fs.readFileSync(path.join(rootDir, 'outline.md'), 'utf8');
const lines = md.split(/\r?\n/);
let inFm = false, fmDone = false;
const outline = [];
let lastHeadingDepth = 0;   // 列表项的深度 = 所属标题深度 + 1 + 列表缩进层数（支持 ### / #### 深层标题）
for (const raw of lines) {
  if (!fmDone && raw.trim() === '---') { inFm = !inFm; if (!inFm) fmDone = true; continue; }
  if (inFm || !fmDone) continue;
  let m;
  if ((m = raw.match(/^(#{1,6})\s+(.*)$/))) {
    lastHeadingDepth = m[1].length - 1;
    outline.push({ raw: m[2].trim(), depth: lastHeadingDepth });
  } else if ((m = raw.match(/^(\s*)[-*]\s+(.*)$/))) {
    outline.push({ raw: m[2].trim(), depth: lastHeadingDepth + 1 + Math.floor(m[1].replace(/\t/g, '  ').length / 2) });
  }
}
const stack = [];
outline.forEach((o, i) => {
  o.i = i;
  while (stack.length && stack[stack.length - 1].depth >= o.depth) stack.pop();
  o.parent = stack.length ? stack[stack.length - 1].i : -1;
  stack.push(o);
});

const browser = await launchBrowser();
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
const fontCssPath = path.join(rootDir, 'video', 'fonts.css');
const localFontCss = fs.existsSync(fontCssPath) ? fs.readFileSync(fontCssPath, 'utf8') : '';
await page.goto(file);
if (localFontCss) {
  await page.addStyleTag({ content: localFontCss });
}
await page.waitForFunction(() => {
  const v = document.querySelector('markmap-view');
  const sr = v && v.shadowRoot;
  return sr && sr.querySelectorAll('g[data-node-id]').length >= 3;
}, null, { timeout: 25000 });
if (localFontCss) {
  await page.evaluate((css) => {
    const sr = document.querySelector('markmap-view')?.shadowRoot;
    if (sr && !sr.querySelector('#mm-local-fonts')) {
      const st = document.createElement('style');
      st.id = 'mm-local-fonts';
      st.textContent = css;
      sr.appendChild(st);
    }
  }, localFontCss);
}
await page.evaluate(() => (document.fonts ? document.fonts.ready : Promise.resolve())).catch(() => {});
await page.waitForTimeout(800);

const measured = await page.evaluate(() => {
  const sr = document.querySelector('markmap-view').shadowRoot;
  const svg = sr.querySelector('svg');
  const topG = svg.querySelector(':scope > g');
  topG.setAttribute('transform', 'translate(0,0) scale(1)');
  const all = [...topG.querySelectorAll('g[data-node-id]')];
  const nodes = all.filter(n => !(n.getAttribute('data-key') || '').startsWith('edge:'));
  const rectOf = el => { const b = el.getBoundingClientRect(); return { x: +b.x.toFixed(2), y: +b.y.toFixed(2), w: +b.width.toFixed(2), h: +b.height.toFixed(2) }; };
  // 逐字包围盒（世界坐标）：供 build_timeline 做「只圈/划关键词」的 kw 标注
  const glyphsOf = el => {
    const out = [];
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let tn;
    while ((tn = w.nextNode())) {
      const s = tn.textContent;
      for (let k = 0; k < s.length; k++) {
        const r = document.createRange();
        r.setStart(tn, k); r.setEnd(tn, k + 1);
        const b = r.getBoundingClientRect();
        out.push([s[k], +b.x.toFixed(1), +b.y.toFixed(1), +b.width.toFixed(1), +b.height.toFixed(1)]);
      }
    }
    return out;
  };
  const out = nodes.map(n => {
    const textEl = n.querySelector('text');
    const rects = [...n.querySelectorAll(':scope > rect')];
    const tr = n.getAttribute('transform').match(/matrix\(1 0 0 1 ([\d.-]+) ([\d.-]+)\)/);
    const glyphs = glyphsOf(textEl);
    const joined = glyphs.map(g => g[0]).join('');
    if (joined !== textEl.textContent) throw new Error('glyph text mismatch: ' + JSON.stringify(joined) + ' vs ' + JSON.stringify(textEl.textContent));
    return {
      id: n.getAttribute('data-node-id'),
      text: textEl.textContent,
      anchor: tr ? { x: parseFloat(tr[1]), y: parseFloat(tr[2]) } : null,
      textRect: rectOf(textEl),
      cardRect: rects.length ? rectOf(rects[0]) : rectOf(textEl),
      toggleRect: rects.length > 1 ? rectOf(rects[1]) : null,
      cardStyle: rects.length ? rects[0].getAttribute('style') : '',
      font: textEl.querySelector('tspan')?.style.fontSize || null,
      glyphs,
    };
  });
  return { nodes: out };
});

console.log('outline:', outline.length, 'measured:', measured.nodes.length);
if (outline.length !== measured.nodes.length) { console.log('COUNT MISMATCH'); console.log(measured.nodes.map(n => n.text).join('\n')); process.exit(1); }
let bad = 0;
outline.forEach((o, i) => {
  if (o.raw !== measured.nodes[i].text) { bad++; console.log('TEXT DIFF', i, JSON.stringify(o.raw), '!=', JSON.stringify(measured.nodes[i].text)); }
});
if (bad) process.exit(1);

const nodes = outline.map((o, i) => {
  const mn = measured.nodes[i];
  return {
    i, id: mn.id, text: mn.text, depth: o.depth, parent: o.parent,
    children: outline.filter(x => x.parent === i).map(x => x.i),
    anchor: mn.anchor, font: mn.font,
    cardRect: mn.cardRect, textRect: mn.textRect, toggleRect: mn.toggleRect,
    glyphs: mn.glyphs,
  };
});
let minX = 1e9, minY = 1e9, maxX = -1e9, maxY = -1e9;
for (const n of nodes) {
  const r = n.cardRect;
  minX = Math.min(minX, r.x); minY = Math.min(minY, r.y);
  maxX = Math.max(maxX, r.x + r.w); maxY = Math.max(maxY, r.y + r.h);
  if (n.toggleRect) {
    const t = n.toggleRect;
    minX = Math.min(minX, t.x); minY = Math.min(minY, t.y);
    maxX = Math.max(maxX, t.x + t.w); maxY = Math.max(maxY, t.y + t.h);
  }
}
const layout = {
  viewport: { w: 1920, h: 1080 },
  source: 'dist/mindmap.html',
  theme: 'cards',
  bounds: { x: minX, y: minY, w: maxX - minX, h: maxY - minY },
  nodes,
};
fs.writeFileSync(path.join(rootDir, 'video', 'layout.json'), JSON.stringify(layout, null, 2));
console.log('bounds:', layout.bounds, 'nodes:', nodes.length);
console.log('sample root card:', JSON.stringify(nodes[0].cardRect), 'text:', JSON.stringify(nodes[0].textRect));
console.log('sample leaf card:', JSON.stringify(nodes[2].cardRect));
await browser.close();