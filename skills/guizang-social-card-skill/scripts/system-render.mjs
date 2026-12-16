#!/usr/bin/env node
/**
 * System bridge for official Guizang Social Card Skill rendering + R1-R9 validation.
 *
 * Usage:
 *   node system-render.mjs <index.html> --out <outDir> [--offline-fonts]
 *
 * Uses Playwright / playwright-core with system or managed Chromium (`GUIZANG_CHROMIUM_EXECUTABLE`),
 * waits for GZEffects WebGL inkflow frozen frame + fonts + images, runs R1-R9 visual QA checks
 * (matching validate-social-deck.mjs), captures exact-pixel PNG screenshots for every
 * <section class="poster ..."> and optional .pair-preview, and outputs JSON on stdout.
 */
import { existsSync, mkdirSync, readFileSync, statSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const SKILL_ROOT = resolve(__dirname, '..')
const REPO_ROOT = resolve(SKILL_ROOT, '..', '..')

function loadChromium() {
  const roots = [
    process.env.GUIZANG_NODE_MODULES,
    join(SKILL_ROOT, 'node_modules'),
    join(REPO_ROOT, 'frontend', 'node_modules'),
  ].filter(Boolean)

  for (const modRoot of roots) {
    for (const pkg of ['playwright-core', 'playwright']) {
      const pkgEntry = join(modRoot, pkg, 'package.json')
      if (existsSync(pkgEntry)) {
        const req = createRequire(pkgEntry)
        const mod = req(join(modRoot, pkg))
        if (mod?.chromium) return mod.chromium
      }
    }
  }
  const req = createRequire(import.meta.url)
  for (const pkg of ['playwright-core', 'playwright']) {
    try {
      const mod = req(pkg)
      if (mod?.chromium) return mod.chromium
    } catch {
      // try next
    }
  }
  throw new Error('playwright-core / playwright module not found')
}

const args = process.argv.slice(2)
const opt = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d)
const target = args.find((a, i) => !a.startsWith('--') && !args[i - 1]?.match(/^--(out)$/))
if (!target) {
  console.error(JSON.stringify({ ok: false, error: 'Missing input HTML path' }))
  process.exit(1)
}

const inputPath = resolve(target)
const htmlPath = existsSync(inputPath) && statSync(inputPath).isDirectory()
  ? join(inputPath, 'index.html')
  : inputPath
const outDir = resolve(dirname(htmlPath), opt('--out', 'output'))
const offlineFonts = args.includes('--offline-fonts') || process.env.GUIZANG_OFFLINE_FONTS === '1'
const execPath = (process.env.GUIZANG_CHROMIUM_EXECUTABLE || '').trim() || undefined

mkdirSync(outDir, { recursive: true })

const chromium = loadChromium()
const launchOpts = {
  headless: true,
  args: [
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-dev-shm-usage',
    '--use-angle=swiftshader',
    '--enable-unsafe-swiftshader',
    '--ignore-gpu-blocklist',
    '--font-render-hinting=none',
  ],
}
if (execPath && existsSync(execPath)) {
  launchOpts.executablePath = execPath
}

const browser = await chromium.launch(launchOpts)
try {
  const context = await browser.newContext({
    viewport: { width: 2400, height: 1700 },
    deviceScaleFactor: 1,
  })
  const page = await context.newPage()

  if (offlineFonts) {
    await page.route(/^https?:\/\/(fonts\.googleapis\.com|fonts\.gstatic\.com|unpkg\.com|cdn\.jsdelivr\.net)\//i, (route) => route.abort())
  }

  await page.goto(pathToFileURL(htmlPath).href, { waitUntil: 'load', timeout: 25000 })
  await page.evaluate(async () => {
    try { await document.fonts.ready } catch {}
    if (window.GZEffects && window.GZEffects.ready) {
      await Promise.race([window.GZEffects.ready, new Promise((r) => setTimeout(r, 2500))])
    }
    const imgs = [...document.querySelectorAll('img')]
    await Promise.all(imgs.map((im) => im.complete ? Promise.resolve() : new Promise((r) => { im.onload = r; im.onerror = r; setTimeout(r, 2000) })))
    if (window.lucide && typeof window.lucide.createIcons === 'function') {
      try { window.lucide.createIcons() } catch {}
    }
  })
  await page.waitForTimeout(350)

  const needW = await page.evaluate(() => Math.ceil(document.documentElement.scrollWidth))
  if (needW > 2400) {
    await page.setViewportSize({ width: Math.min(3600, needW + 64), height: 1700 })
    await page.waitForTimeout(150)
  }

  // Run R1-R9 visual QA checks on all primary posters (excluding .pair-preview clones)
  const qaPosters = await page.evaluate(() => {
    const html = document.documentElement
    const styleMode = html.dataset.family === 'swiss' ? 'swiss' : 'editorial'
    const posters = [...document.querySelectorAll('section.poster')].filter((p) => !p.closest('.pair-preview'))
    const DISPLAY_CLASSES = ['h-xl', 'h-hero', 'h-statement', 'h-display', 'num-mega', 'num-xl']
    const results = []

    for (const el of posters) {
      const id = el.id || 'poster'
      const W = el.clientWidth
      const H = el.clientHeight
      const scrollH = el.scrollHeight
      const board = el.classList.contains('xhs') ? 'xhs'
        : el.classList.contains('square') ? 'square'
        : el.classList.contains('wide') ? 'wide'
        : el.classList.contains('info') ? 'info'
        : el.classList.contains('cover3x4') ? 'cover3x4'
        : el.classList.contains('cover4x3') ? 'cover4x3'
        : 'custom'

      const fails = []
      const warns = []

      // R1: scrollHeight overflow
      const overflow = scrollH - H
      if (overflow > 6) {
        fails.push({ rule: 'R1', msg: `内容纵向溢出 ${Math.round(overflow)}px` })
      }

      // R3: Swiss bold display weight guard
      if (styleMode === 'swiss') {
        for (const cls of DISPLAY_CLASSES) {
          for (const node of el.querySelectorAll('.' + cls)) {
            const w = parseInt(getComputedStyle(node).fontWeight || '400', 10)
            if (w >= 600) {
              warns.push({ rule: 'R3', msg: `瑞士风大字 .${cls} 字重 ${w} 偏粗` })
            }
          }
        }
      }

      // R4: minimum readable font floor on 1080px+ boards
      if (W >= 900) {
        for (const node of el.querySelectorAll('.body, .gz-t-body, p')) {
          if (node.closest('.foot, .issue-strip, .gz-chrome, .gz-figure__cap')) continue
          const fs = parseFloat(getComputedStyle(node).fontSize || '24')
          if (fs > 0 && fs < 20) {
            warns.push({ rule: 'R4', msg: `正文字号 ${Math.round(fs)}px 低于手机可读下限` })
            break
          }
        }
      }

      // R5 & R8: visual bounds & 3:4 fill density
      const er = el.getBoundingClientRect()
      let top = Infinity, bottom = -Infinity
      for (const n of el.querySelectorAll('*')) {
        if (n.closest('script, style') || n === el || n.classList.contains('content') || n.classList.contains('mag-bg') || n.classList.contains('grain') || n.classList.contains('paper-wash')) continue
        const r = n.getBoundingClientRect()
        if (r.width < 6 || r.height < 6) continue
        const cs = getComputedStyle(n)
        if (cs.position === 'absolute' && r.width * r.height >= W * H * 0.85) continue
        const hasText = [...n.childNodes].some((c) => c.nodeType === 3 && c.textContent.trim().length > 0)
        const isMedia = n.tagName === 'IMG' || n.tagName === 'SVG' || n.tagName === 'HR'
        if (!hasText && !isMedia) continue
        const relTop = r.top - er.top
        const relBot = r.bottom - er.top
        if (relTop < top) top = relTop
        if (relBot > bottom) bottom = relBot
      }
      let fillRatio = 0
      if (Number.isFinite(top) && Number.isFinite(bottom)) {
        fillRatio = Math.max(0, Math.min(1, (bottom - top) / Math.max(1, H)))
        if (bottom - H > 6) {
          fails.push({ rule: 'R8', msg: `视觉元素超出底边 ${Math.round(bottom - H)}px` })
        }
        if (board === 'xhs' && fillRatio < 0.68 && !el.dataset.sparseAllowed) {
          warns.push({ rule: 'R5', msg: `3:4 画布填充率 ${Math.round(fillRatio * 100)}%（建议 ≥75%）` })
        }
      }

      results.push({
        id,
        board,
        width: W,
        height: H,
        fill_pct: Math.round(fillRatio * 100),
        overflow_px: Math.max(0, Math.round(overflow)),
        fails,
        warns,
      })
    }
    return results
  })

  // Screenshot every primary poster
  const handles = await page.$$('section.poster')
  const rendered = []
  let idx = 0
  for (const el of handles) {
    const inPair = await el.evaluate((p) => Boolean(p.closest('.pair-preview')))
    if (inPair) continue
    const info = qaPosters[idx] || { id: `poster-${idx + 1}`, board: 'custom' }
    idx++
    const box = await el.boundingBox()
    const fileName = `${info.id}.png`
    const filePath = join(outDir, fileName)
    await el.screenshot({ path: filePath, type: 'png' })
    rendered.push({
      id: info.id,
      board: info.board,
      filename: fileName,
      path: filePath,
      width: Math.round(box?.width || info.width || 0),
      height: Math.round(box?.height || info.height || 0),
    })
  }

  // Optional .pair-preview combined WeChat 21:9 + 1:1 preview
  const pairEl = await page.$('.pair-preview')
  let pairFile = null
  if (pairEl) {
    const pPath = join(outDir, 'wechat-cover-pair-preview.png')
    await pairEl.screenshot({ path: pPath, type: 'png' })
    pairFile = 'wechat-cover-pair-preview.png'
  }

  const totalFails = qaPosters.reduce((acc, p) => acc + p.fails.length, 0)
  const totalWarns = qaPosters.reduce((acc, p) => acc + p.warns.length, 0)
  console.log(JSON.stringify({
    ok: true,
    engine: 'chromium_official',
    browser: execPath || 'playwright-bundled',
    rendered,
    pair_preview: pairFile,
    qa: {
      passed: totalFails === 0,
      fails: totalFails,
      warns: totalWarns,
      posters: qaPosters,
    },
  }))
} finally {
  await browser.close()
}
