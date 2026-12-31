// Cross-platform Chromium/Chrome launcher for macOS, Linux servers, and Windows.
import { chromium } from 'playwright';
import fs from 'node:fs';

const COMMON_LINUX_ARGS = [
  '--no-sandbox',
  '--disable-setuid-sandbox',
  '--disable-dev-shm-usage',
  '--disable-gpu-sandbox',
  '--font-render-hinting=none',
];

export async function launchBrowser() {
  const explicit = (process.env.MARKMAP_BROWSER_PATH || '').trim();
  if (explicit && fs.existsSync(explicit)) {
    return chromium.launch({
      executablePath: explicit,
      headless: true,
      args: COMMON_LINUX_ARGS,
    });
  }
  if (process.platform === 'darwin' && fs.existsSync('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')) {
    return chromium.launch({
      channel: 'chrome',
      headless: true,
    });
  }
  for (const cand of ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium', '/usr/bin/chromium-browser']) {
    if (fs.existsSync(cand)) {
      return chromium.launch({
        executablePath: cand,
        headless: true,
        args: COMMON_LINUX_ARGS,
      });
    }
  }
  try {
    return await chromium.launch({ channel: 'chrome', headless: true, args: COMMON_LINUX_ARGS });
  } catch {
    return chromium.launch({ headless: true, args: COMMON_LINUX_ARGS });
  }
}
