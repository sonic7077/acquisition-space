// 把 dist/mindmap.html 包成带相机+画笔层的 video/player.html（单文件，自带 layout/timeline 数据）
import fs from 'node:fs';
import path from 'node:path';

const rootDir = path.resolve(process.cwd(), '..');
const htmlPath = path.join(rootDir, 'dist', 'mindmap.html');
const layout = JSON.parse(fs.readFileSync(path.join(rootDir, 'video', 'layout.json'), 'utf8'));
const timeline = JSON.parse(fs.readFileSync(path.join(rootDir, 'video', 'timeline.json'), 'utf8'));
const core = fs.readFileSync(path.join(rootDir, 'video', 'player_core.js'), 'utf8');
const fontCssPath = path.join(rootDir, 'video', 'fonts.css');
const localFontCss = fs.existsSync(fontCssPath) ? fs.readFileSync(fontCssPath, 'utf8') : '';

let html = fs.readFileSync(htmlPath, 'utf8');
if (localFontCss && html.includes('</head>')) {
  html = html.replace('</head>', `<style id="mm-local-fonts">${localFontCss}</style>\n</head>`);
}
const inject = `
<script id="layout-data" type="application/json">${JSON.stringify(layout).replace(/<\/script/gi, '<\\/script')}</script>
<script id="timeline-data" type="application/json">${JSON.stringify(timeline).replace(/<\/script/gi, '<\\/script')}</script>
<script>
window.__LAYOUT__ = JSON.parse(document.getElementById('layout-data').textContent);
window.__TIMELINE__ = JSON.parse(document.getElementById('timeline-data').textContent);
window.__MARKMAP_FONT_CSS__ = ${JSON.stringify(localFontCss).replace(/<\/script/gi, '<\\/script')};
</script>
<script>${core.replace(/<\/script/gi, '<\\/script')}</script>
`;
if (!html.includes('</body>')) throw new Error('no </body> in markmap html');
html = html.replace('</body>', inject + '</body>');
fs.writeFileSync(path.join(rootDir, 'video', 'player.html'), html);
console.log('wrote video/player.html', (html.length / 1024).toFixed(0) + 'KB');