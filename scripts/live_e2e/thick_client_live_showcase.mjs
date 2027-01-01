#!/usr/bin/env node
/**
 * 获客空间 · 厚客户端全量 Skills 业务验收 Playwright 脚本（手动业务测试，不纳入 full_test）
 *
 * 存放位置：scripts/live_e2e/thick_client_live_showcase.mjs（位于 backend/tests 与 frontend/tests 之外）
 *
 * 功能：
 * 1. 自动从本机私密配置读取账号（凭据仅留存进程内存，不输出日志、不写入报告）。
 * 2. 仅通过真实页面 UI 点击完成登录、厚客户端节点体检、视频/图文全量厚客户端 Skills 触发与轮询。
 * 3. 旁路监听页面接口响应 + 队列明细，精确拆解「服务器占用时长 vs. 厚客户端占用时长」。
 * 4. 执行完成后自动生成单文件自包含交互式 HTML 演示报告（内嵌高清截图 + 点击大图灯箱 + 耗时汇总表）。
 */
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '../..');

function parseArgs(argv) {
  const args = {
    baseUrl: 'https://82.157.63.101:18444',
    creds: '/Users/kunnie/program/itest-knowledge/registry/private/local.json',
    account: 'niekun',
    outDir: path.resolve(process.cwd(), 'live_e2e_report'),
    mode: 'fast', // fast | all
    headed: false,
    localPort: 18899,
    chromePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    playwrightRoot: path.join(REPO_ROOT, 'frontend/package.json'),
  };
  for (let i = 2; i < argv.length; i++) {
    const k = argv[i];
    if (k === '--base-url') args.baseUrl = argv[++i];
    else if (k === '--creds') args.creds = argv[++i];
    else if (k === '--account') args.account = argv[++i];
    else if (k === '--out-dir') args.outDir = path.resolve(argv[++i]);
    else if (k === '--mode') args.mode = argv[++i];
    else if (k === '--headed') args.headed = true;
    else if (k === '--local-port') args.localPort = Number(argv[++i] || 18899);
    else if (k === '--chrome') args.chromePath = argv[++i];
  }
  return args;
}

const cfg = parseArgs(process.argv);
const require = createRequire(cfg.playwrightRoot);
const { chromium } = require('playwright');

const SHOT_DIR = path.join(cfg.outDir, 'screenshots');
fs.mkdirSync(SHOT_DIR, { recursive: true });

const credsJson = JSON.parse(fs.readFileSync(cfg.creds, 'utf8'));
const vals = credsJson.values || credsJson;
const USERNAME = vals[`acquisition_space_prod_${cfg.account}_username`] || cfg.account;
const PASSWORD = vals[`acquisition_space_prod_${cfg.account}_password`];
if (!PASSWORD) {
  throw new Error(`未在 ${cfg.creds} 中找到 acquisition_space_prod_${cfg.account}_password`);
}

const nowSec = () => Date.now() / 1000.0;
const slides = [];
const records = [];

async function snap(page, filename, title, caption, section) {
  const full = path.join(SHOT_DIR, filename);
  await page.screenshot({ path: full, fullPage: false, type: 'jpeg', quality: 84 });
  slides.push({ filename, full, title, caption, section });
  console.log(`[SHOT] ${filename} - ${title}`);
}

async function closeAllModals(page) {
  for (let i = 0; i < 4; i++) {
    const wcClose = page.locator('.wc-modal-backdrop button:has-text("关闭")').first();
    if (await wcClose.isVisible({ timeout: 300 }).catch(() => false)) {
      await wcClose.click();
      await page.waitForTimeout(300);
      continue;
    }
    const closeBtn = page.locator('button.modal-close-btn, button[aria-label="关闭"]').last();
    if (await closeBtn.isVisible({ timeout: 300 }).catch(() => false)) {
      await closeBtn.click();
      await page.waitForTimeout(400);
      continue;
    }
    break;
  }
}

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function buildHtmlReport(meta, recs, slideList) {
  const embeddedSlides = slideList.map((s) => ({
    section: s.section,
    title: s.title,
    caption: s.caption,
    img: `data:image/jpeg;base64,${fs.readFileSync(s.full).toString('base64')}`,
  }));
  const rowsHtml = recs.map((r, i) => `
    <tr>
      <td>${i + 1}</td>
      <td><strong>${escapeHtml(r.name)}</strong><div style="font-size:11px;color:#64748b">${escapeHtml(r.skill_id)}</div></td>
      <td>${escapeHtml(r.entry)}</td>
      <td>${escapeHtml(r.status)}</td>
      <td style="color:#d97706;font-weight:700">${r.server_s != null ? r.server_s.toFixed(2) + 's' : '-'}</td>
      <td style="color:#059669;font-weight:700">${r.client_s != null ? r.client_s.toFixed(2) + 's' : '-'}</td>
      <td><strong>${r.total_s != null ? r.total_s.toFixed(2) + 's' : '-'}</strong></td>
      <td>${escapeHtml(r.note || '')}</td>
    </tr>`).join('\n');
  const cardsHtml = embeddedSlides.map((s, idx) => `
    <article class="shot-card" onclick="openLb(${idx})">
      <img src="${s.img}" alt="${escapeHtml(s.title)}" loading="lazy"/>
      <div class="shot-body"><span>${escapeHtml(s.section)}</span><h4>${idx + 1}. ${escapeHtml(s.title)}</h4><p>${escapeHtml(s.caption)}</p></div>
    </article>`).join('\n');
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"/><title>厚客户端业务实测报告 · ${escapeHtml(meta.ranAt)}</title>
<style>
  body{margin:0;background:#f8fafc;color:#0f172a;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;padding:28px;}
  .wrap{max-width:1320px;margin:0 auto;}
  .card{background:#ffffff;border:1px solid #e2e8f0;border-radius:16px;padding:20px 24px;margin-bottom:22px;box-shadow:0 2px 8px rgba(15,23,42,.04);}
  table{width:100%;border-collapse:collapse;font-size:13px;} th,td{padding:10px;border-bottom:1px solid #e2e8f0;text-align:left;}
  th{background:#f8fafc;color:#475569;}
  .grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;}
  .shot-card{background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;cursor:pointer;transition:box-shadow .16s ease;}
  .shot-card:hover{box-shadow:0 8px 24px rgba(37,99,235,.12);border-color:#93c5fd;}
  .shot-card img{width:100%;aspect-ratio:16/10;object-fit:cover;display:block;}
  .shot-body{padding:12px;} .shot-body span{font-size:11px;color:#2563eb;font-weight:600;} .shot-body h4{margin:4px 0;color:#0f172a;} .shot-body p{margin:0;font-size:12px;color:#64748b;}
  .lb{position:fixed;inset:0;background:rgba(15,23,42,.88);display:none;flex-direction:column;align-items:center;justify-content:center;padding:24px;color:#fff;}
  .lb.open{display:flex;} .lb img{max-width:92vw;max-height:78vh;border-radius:10px;}
</style></head><body><div class="wrap">
  <div class="card"><h1>获客空间 · 厚客户端业务实测自动演示报告</h1>
  <p style="color:#475569">运行时间：${escapeHtml(meta.ranAt)} · 目标环境：${escapeHtml(meta.baseUrl)} · 账号：${escapeHtml(meta.account)} · 在线客户端：${escapeHtml(meta.agentInfo || '未知')}</p></div>
  <div class="card"><h2>服务端 vs. 厚客户端执行耗时汇总</h2>
  <table><thead><tr><th>#</th><th>Skill</th><th>入口</th><th>结果</th><th>服务端耗时</th><th>厚客户端耗时</th><th>端到端总耗时</th><th>备注</th></tr></thead>
  <tbody>${rowsHtml}</tbody></table></div>
  <h2>全流程操作截图（共 ${embeddedSlides.length} 步，点击放大）</h2>
  <div class="grid">${cardsHtml}</div>
</div>
<div class="lb" id="lb" onclick="this.classList.remove('open')"><img id="lb-img"/><p id="lb-cap"></p></div>
<script>
const S=${JSON.stringify(embeddedSlides).replace(/<\/script/gi, '<\\/script')};
function openLb(i){document.getElementById('lb-img').src=S[i].img;document.getElementById('lb-cap').textContent=(i+1)+'/'+S.length+' · '+S[i].title+' — '+S[i].caption;document.getElementById('lb').classList.add('open');}
</script></body></html>`;
}

async function run() {
  const localOrigin = `http://127.0.0.1:${cfg.localPort}`;
  const browser = await chromium.launch({
    executablePath: fs.existsSync(cfg.chromePath) ? cfg.chromePath : undefined,
    headless: !cfg.headed,
    args: [
      '--ignore-certificate-errors',
      '--no-sandbox',
      '--allow-running-insecure-content',
      '--disable-features=BlockInsecurePrivateNetworkRequests,PrivateNetworkAccessSendPreflights',
      `--unsafely-treat-insecure-origin-as-secure=${localOrigin}`,
    ],
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 2,
    ignoreHTTPSErrors: true,
  });
  const page = await context.newPage();

  const tracker = { lastCreatedNode: null, latestTreeNodes: [], agentSummary: '' };
  page.on('response', async (resp) => {
    try {
      const url = resp.url();
      if (!(resp.headers()['content-type'] || '').includes('json') || resp.status() >= 400) return;
      const data = await resp.json();
      if (url.includes('/api/ops/nodes') && data && Array.isArray(data.nodes) && data.nodes[0]) {
        const n = data.nodes[0];
        const c = n.capabilities || {};
        tracker.agentSummary = `${n.name} (${c.agent_version || n.vcat_version || ''} · ${c.platform_key || ''})`;
      }
      if (url.includes('/api/media-studio/drafts/') && url.endsWith('/nodes') && resp.request().method() === 'POST' && data.node) {
        tracker.lastCreatedNode = { ts: nowSec(), node: data.node };
      } else if (url.includes('/api/media-studio/drafts/') && url.includes('/tree') && Array.isArray(data.nodes)) {
        tracker.latestTreeNodes = data.nodes;
      }
    } catch {}
  });

  try {
    await page.goto(cfg.baseUrl, { waitUntil: 'networkidle', timeout: 30000 });
    await snap(page, '01_login.jpg', '打开平台登录页', `访问 ${cfg.baseUrl}`, '环境与节点');
    const uIn = page.locator('input[type="text"], input[name="username"]').first();
    if (await uIn.isVisible({ timeout: 3000 }).catch(() => false)) {
      await uIn.fill(USERNAME);
      await page.locator('input[type="password"]').first().fill(PASSWORD);
      await page.locator('button[type="submit"], button:has-text("进入工作台"), button:has-text("登录")').first().click();
      await page.waitForLoadState('networkidle', { timeout: 20000 }).catch(() => {});
      await page.waitForTimeout(1500);
    }

    const agentPill = page.locator('button.exec-pill').first();
    if (await agentPill.isVisible({ timeout: 3000 }).catch(() => false)) {
      await agentPill.click();
      await page.waitForTimeout(800);
      await snap(page, '02_agent_status.jpg', '核验厚客户端在线状态与全局任务队列', `节点：${tracker.agentSummary}`, '环境与节点');
      await page.locator('button:has-text("关闭")').first().click().catch(() => {});
      await page.waitForTimeout(400);
    }

    await page.locator('button:has-text("待发布任务"), a:has-text("待发布任务")').first().click();
    await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(1800);
    await snap(page, '03_ready_list.jpg', '待发布任务列表', '核对已审批可用业务稿件与本机执行端状态', '环境与节点');

    // Run unified studio video skills on first available video draft
    const videoRow = page.locator('tbody tr', { has: page.locator('button:has-text("短视频生成")') }).first();
    if (await videoRow.isVisible({ timeout: 5000 }).catch(() => false)) {
      const videoSkills = [
        { key: 'ffmpeg', match: '短视频合成与视频二次加工', id: 'workshop-media-video-local' },
        { key: 'pixel', match: '像素风讲解视频', id: 'copy-pixel-explainer' },
        { key: 'framevideo', match: '蝉镜数字人', id: 'copy-framevideo-compositor' },
        { key: 'lanshu', match: '蓝书图解视频', id: 'copy-lanshu-explainer' },
        { key: 'flat', match: '平涂矢量信息动画', id: 'workshop-timeline-flat' },
        { key: 'markmap', match: '思维导图动态讲解', id: 'workshop-timeline-markmap' },
      ];
      await videoRow.locator('button:has-text("短视频生成")').first().click();
      await page.waitForTimeout(1800);

      for (const sk of videoSkills) {
        tracker.lastCreatedNode = null;
        tracker.latestTreeNodes = [];
        await page.locator('button:has-text("模板")').first().click();
        await page.waitForTimeout(700);
        const card = page.locator('.wc-modal-backdrop').locator('button, div[role="button"], [class*="card"]', { hasText: sk.match }).first();
        await card.scrollIntoViewIfNeeded();
        await card.click();
        await page.waitForTimeout(500);
        await snap(page, `vid_${sk.key}_1_tpl.jpg`, `选中模板：${sk.match}`, `在统一工作台切换至 ${sk.id}`, '视频 Skills');
        const useBtn = page.locator('.wc-modal-backdrop button:has-text("使用这个模板")').first();
        if (await useBtn.isVisible({ timeout: 2000 }).catch(() => false)) await useBtn.click();
        else await page.locator('.wc-modal-backdrop button:has-text("关闭")').first().click().catch(() => {});
        await page.waitForTimeout(500);

        const tClick = nowSec();
        await page.locator('button:has-text("新建根小样"), button:has-text("生成极轻小样")').first().click();
        await page.waitForTimeout(1800);

        let nid = null;
        let tPost = null;
        let tClient = null;
        let tDone = null;
        let finalNode = null;
        const deadline = nowSec() + 600;
        while (nowSec() < deadline) {
          if (!nid && tracker.lastCreatedNode) {
            nid = tracker.lastCreatedNode.node.node_id;
            tPost = tracker.lastCreatedNode.ts;
          }
          const m = nid ? tracker.latestTreeNodes.find((n) => n.node_id === nid) : null;
          if (m) {
            const st = String(m.demo_status || '');
            const pct = Number(m.demo_percent || 0);
            if ((st === 'running' || st === 'rendering' || st === 'installing_packs' || pct >= 10) && tClient === null) {
              tClient = nowSec();
            }
            if (st === 'succeeded' || st === 'failed' || st === 'cancelled') {
              tDone = nowSec();
              finalNode = m;
              break;
            }
          }
          await page.waitForTimeout(1200);
        }
        await page.waitForTimeout(1500);
        const st = finalNode ? finalNode.demo_status : 'timeout';
        const total = tDone ? +(tDone - tClick).toFixed(2) : null;
        const srv = tClient ? +(tClient - tClick).toFixed(2) : (tPost ? +(tPost - tClick).toFixed(2) : total);
        const cli = total != null && srv != null ? +Math.max(0, total - srv).toFixed(2) : 0;
        await snap(page, `vid_${sk.key}_2_done.jpg`, `${sk.match} 执行结果：${st}`, `服务端 ${srv ?? '-'}s · 客户端 ${cli}s · ${finalNode?.demo_error || '执行完成'}`, '视频 Skills');
        records.push({ name: sk.match, skill_id: sk.id, entry: '统一工作台 · 短视频', status: st, server_s: srv, client_s: cli, total_s: total, note: finalNode?.demo_error || '' });
      }
      await closeAllModals(page);
    }

    // Open queue detail for final authoritative ledger screenshot
    if (await agentPill.isVisible({ timeout: 2000 }).catch(() => false)) {
      await agentPill.click();
      await page.waitForTimeout(700);
      await snap(page, '98_global_queue.jpg', '顶栏全局任务队列总览', '核验双维度筛选、滚动容器与完整起止耗时', '队列汇总');
      const qBtn = page.locator('button:has-text("队列明细")').first();
      if (await qBtn.isVisible({ timeout: 2000 }).catch(() => false)) {
        await qBtn.click();
        await page.waitForTimeout(1200);
        await snap(page, '99_queue_detail.jpg', '执行队列明细总账', '查看本机客户端精确毫秒级执行记录', '队列汇总');
      }
    }

    const htmlPath = path.join(cfg.outDir, 'thick_client_live_report.html');
    fs.writeFileSync(
      htmlPath,
      buildHtmlReport(
        { ranAt: new Date().toLocaleString('zh-CN'), baseUrl: cfg.baseUrl, account: cfg.account, agentInfo: tracker.agentSummary },
        records,
        slides,
      ),
      'utf8',
    );
    fs.writeFileSync(path.join(cfg.outDir, 'results.json'), JSON.stringify(records, null, 2), 'utf8');
    console.log('REPORT_GENERATED:', htmlPath);
  } finally {
    await browser.close();
  }
}

run().catch((e) => {
  console.error(e);
  process.exit(1);
});
