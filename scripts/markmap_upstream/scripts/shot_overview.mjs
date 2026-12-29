// 截 dist/mindmap.html 全览（隐藏 shadow DOM 里的工具栏）→ dist/导图全览.png
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { launchBrowser } from './browser_launch.mjs';

const rootDir = path.resolve(process.cwd(), '..');
const browser = await launchBrowser();
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 2 });
await page.goto(pathToFileURL(path.join(rootDir, 'dist', 'mindmap.html')).href);
await page.waitForTimeout(1800);
await page.evaluate(() => {
  const sr = document.querySelector('markmap-view')?.shadowRoot;
  if (!sr) return;
  const st = document.createElement('style');
  st.textContent = '.markmap-toolbar{display:none!important}';
  sr.appendChild(st);
});
await page.waitForTimeout(400);
fs.mkdirSync(path.join(rootDir, 'dist'), { recursive: true });
await page.screenshot({ path: path.join(rootDir, 'dist', '导图全览.png') });
await browser.close();
console.log('wrote dist/导图全览.png');