#!/usr/bin/env node
// Automation-trace e2e: drive a Nya session with Playwright through the CDP
// gateway (as SDK users do) and report what a page can detect.
//
//   node scripts/e2e-automation.mjs [--os=windows|linux] [--release=win11|win10]
//                                   [--session=<id>] [--external] [--out=DIR]
//
// Runs on the host next to the Nya container: Playwright from the repo's
// node_modules, the probe page served on an address Chrome can reach (the
// container network's gateway unless NYA_PROBE_HOST is set), the X11 wheel
// step through `docker exec`.
import { chromium } from 'playwright';
import { execFileSync } from 'child_process';
import fs from 'fs';
import http from 'http';
import os from 'os';
import path from 'path';
import { fileURLToPath } from 'url';
import { API, api, login, sleep } from '../e2e/lib/nya.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const PROBE_DIR = path.join(ROOT, 'e2e', 'probe');
const CONTAINER = process.env.NYA_CONTAINER || 'nya-browser';
const PREFIX = 'auto-e2e-';

const args = Object.fromEntries(
  process.argv.slice(2).map((a) => {
    const [k, v] = a.replace(/^--/, '').split('=');
    return [k, v ?? 'true'];
  }),
);
const OUT = path.resolve(args.out || path.join(ROOT, 'e2e', 'results', 'automation'));
const TARGET_OS = args.os || 'windows';

const EXTERNAL = [
  { id: 'rebrowser', url: 'https://bot-detector.rebrowser.net/', waitMs: 12000 },
  { id: 'deviceandbrowserinfo', url: 'https://deviceandbrowserinfo.com/are_you_a_bot', waitMs: 15000 },
  { id: 'creepjs', url: 'https://abrahamjuliot.github.io/creepjs/', waitMs: 25000 },
  { id: 'pixelscan', url: 'https://pixelscan.net/fingerprint-check', waitMs: 25000 },
  { id: 'iphey', url: 'https://iphey.com/', waitMs: 25000 },
];

function docker(cmd) {
  return execFileSync('docker', ['exec', CONTAINER, 'bash', '-lc', cmd], { encoding: 'utf8', timeout: 20000 }).trim();
}

function probeHost() {
  if (process.env.NYA_PROBE_HOST) return process.env.NYA_PROBE_HOST;
  try {
    const gw = execFileSync('docker', ['inspect', CONTAINER, '-f', '{{range .NetworkSettings.Networks}}{{.Gateway}} {{end}}'], {
      encoding: 'utf8',
    })
      .trim()
      .split(/\s+/)
      .find(Boolean);
    if (gw) return gw;
  } catch {
    /* no docker: fall back to a local address */
  }
  for (const list of Object.values(os.networkInterfaces())) {
    for (const addr of list || []) if (addr.family === 'IPv4' && !addr.internal) return addr.address;
  }
  throw new Error('no address for the probe server; set NYA_PROBE_HOST');
}

function startServer() {
  const types = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8' };
  const server = http.createServer((req, res) => {
    const name = path.basename(new URL(req.url, 'http://probe').pathname) || 'automation.html';
    const file = path.join(PROBE_DIR, name);
    if (!/^automation\.(html|js)$/.test(name) || !fs.existsSync(file)) {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, { 'Content-Type': types[path.extname(name)], 'Cache-Control': 'no-store' });
    res.end(fs.readFileSync(file));
  });
  return new Promise((resolve) => server.listen(0, '0.0.0.0', () => resolve(server)));
}

async function runProbe(page, base, { x11Display = null } = {}) {
  await page.goto(`${base}/automation.html`, { waitUntil: 'load', timeout: 60000 });
  await page.locator('#status[data-ready="1"]').waitFor({ timeout: 90000 });
  await page.click('#btn');
  await page.fill('#inp', 'hello nya');
  await page.press('#inp', 'Enter');
  await page.hover('#target');
  await page.locator('#btn').boundingBox();
  await page.mouse.wheel(0, 100);
  await sleep(300);
  if (x11Display !== null) {
    await page.click('#phase-x11');
    const box = await page.locator('#target').boundingBox();
    const geo = await page.locator('#status').evaluate(() => [window.screenX, window.screenY, window.outerHeight - window.innerHeight]);
    const x = Math.round(geo[0] + box.x + box.width / 2);
    const y = Math.round(geo[1] + geo[2] + box.y + box.height / 2);
    const auth = `$(ps -eo args | sed -n 's/.*Xvfb :${x11Display} .*-auth \\([^ ]*\\).*/\\1/p' | head -1)`;
    docker(`XAUTHORITY="${auth}" DISPLAY=:${x11Display} xdotool mousemove ${x} ${y} sleep 0.2 click 5`);
    await sleep(500);
  }
  await page.click('#phase-eval');
  await page.evaluate(() => document.querySelector('#btn') !== null);
  await page.click('#finish');
  await page.locator('#status[data-done="1"]').waitFor({ timeout: 30000 });
  return JSON.parse(await page.locator('#result').textContent());
}

const IDENTITY_KEYS = ['ua', 'platform', 'language', 'timeZone', 'locale', 'hardwareConcurrency', 'maxTouchPoints', 'ontouchstart', 'dpr', 'screen'];

function maximizedCheck(identity) {
  const [, , availW, availH] = identity.screen;
  const pass = identity.outer[0] === availW && identity.outer[1] === availH && identity.screenXY.every((v) => v === 0) && identity.inner[0] === identity.outer[0];
  return { id: 'window.maximized', pass, detail: { inner: identity.inner, outer: identity.outer, screenXY: identity.screenXY, avail: [availW, availH] } };
}

// A sized popup keeps the requested viewport instead of following the maximized window.
async function popupCheck(page) {
  await page.evaluate(() => {
    const button = document.createElement('button');
    button.id = 'nya-popup';
    button.textContent = 'popup';
    button.style.cssText = 'position:fixed;left:40px;top:40px;z-index:9';
    button.onclick = () => window.open('about:blank', 'nya-popup', 'popup,width=500,height=400');
    document.body.append(button);
  });
  const [popup] = await Promise.all([page.waitForEvent('popup', { timeout: 10000 }), page.click('#nya-popup')]);
  await sleep(1500);
  const size = await popup.evaluate(() => [innerWidth, innerHeight, outerWidth, outerHeight]);
  await popup.close();
  // Chrome sizes the popup frame from the toolbar's preferred height, which can leave the viewport 1px short.
  const pass = Math.abs(size[0] - 500) <= 1 && Math.abs(size[1] - 400) <= 1;
  return { id: 'window.popupSize', pass, detail: { inner: size.slice(0, 2), outer: size.slice(2), want: [500, 400] } };
}

function compareIdentity(base, other) {
  const diff = {};
  for (const key of IDENTITY_KEYS) {
    if (JSON.stringify(base[key]) !== JSON.stringify(other[key])) diff[key] = { default: base[key], newContext: other[key] };
  }
  return diff;
}

function wheelCheck(report, osName) {
  const wheel = report.checks.find((c) => c.id === 'input.wheel');
  const x11 = (wheel?.detail || []).filter((w) => w.phase === 'x11');
  if (!x11.length) return { id: 'input.wheel.x11', pass: false, detail: 'no X11 wheel event' };
  const w = x11[0];
  const want = osName === 'windows' ? { deltaY: 100, wheelDeltaY: -120 } : { deltaY: 120, wheelDeltaY: -120 };
  return { id: 'input.wheel.x11', pass: w.trusted && w.deltaY === want.deltaY && w.wheelDeltaY === want.wheelDeltaY && w.deltaMode === 0, detail: { got: w, want } };
}

function printChecks(title, checks) {
  console.log(`\n== ${title}`);
  for (const c of checks) {
    const mark = c.pass === true ? 'PASS' : c.pass === false ? 'FAIL' : 'INFO';
    const detail = c.detail === null ? '' : JSON.stringify(c.detail);
    console.log(`${mark.padEnd(5)} ${c.id.padEnd(34)} ${detail.length > 220 ? `${detail.slice(0, 220)}...` : detail}`);
  }
}

async function external(context, outDir) {
  const results = [];
  for (const site of EXTERNAL) {
    const page = await context.newPage();
    try {
      await page.goto(site.url, { waitUntil: 'load', timeout: 90000 });
      await sleep(site.waitMs);
      await page.mouse.move(200, 300);
      await page.mouse.wheel(0, 400);
      await sleep(3000);
      const text = await page.locator('body').innerText({ timeout: 15000 });
      const shot = path.join(outDir, `${site.id}.png`);
      await page.screenshot({ path: shot, fullPage: true, timeout: 60000 }).catch(() => page.screenshot({ path: shot }));
      fs.writeFileSync(path.join(outDir, `${site.id}.txt`), text);
      results.push({ id: site.id, url: site.url, screenshot: shot, excerpt: text.replace(/\s+/g, ' ').slice(0, 600) });
    } catch (err) {
      results.push({ id: site.id, url: site.url, error: String(err.message || err) });
    } finally {
      await page.close().catch(() => {});
    }
  }
  return results;
}

async function main() {
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const outDir = path.join(OUT, stamp);
  fs.mkdirSync(outDir, { recursive: true });
  const server = await startServer();
  const base = `http://${probeHost()}:${server.address().port}`;
  const cookie = await login();
  const { apiKey, key } = await api(cookie, '/api/me/api-keys', 'POST', { name: `${PREFIX}${stamp}`, expiresInDays: 1 });

  let sessionId = args.session || null;
  const owned = !sessionId;
  let browser;
  try {
    if (owned) {
      const spec = TARGET_OS === 'windows'
        ? { os: 'windows', windowsRelease: args.release || 'win11', gpuProfile: 'native', webrtcMode: 'offline' }
        : { os: 'linux', gpuProfile: 'native' };
      const created = await api(cookie, '/api/sessions', 'POST', { name: `${PREFIX}${TARGET_OS}-${Date.now().toString(36)}`, ...spec });
      sessionId = created.session.id;
    }
    const started = await api(cookie, `/api/sessions/${sessionId}/start`, 'POST');
    const runtime = started.runtime;
    if (!runtime?.cdpPort) throw new Error(`session ${sessionId} is not running`);
    const osName = started.session?.os || started.session?.fingerprint?.os || TARGET_OS;

    const ws = `${API.replace(/^http/, 'ws')}/ws/cdp/${sessionId}?token=${encodeURIComponent(key)}`;
    for (let i = 0; ; i += 1) {
      try {
        browser = await chromium.connectOverCDP(ws, { timeout: 30000 });
        break;
      } catch (err) {
        if (i >= 20) throw err;
        await sleep(1500);
      }
    }

    const defaultContext = browser.contexts()[0];
    const page = await defaultContext.newPage();
    const first = await runProbe(page, base, { x11Display: runtime.display ?? null });
    first.checks.push(wheelCheck(first, osName), maximizedCheck(first.identity), await popupCheck(page));
    await page.close();

    const overrides = {
      viewport: { width: 800, height: 600 },
      deviceScaleFactor: 2,
      hasTouch: true,
      locale: 'de-DE',
      timezoneId: 'Asia/Tokyo',
      userAgent: 'Mozilla/5.0 (X11; Linux x86_64) NyaProbe/1.0',
    };
    const context = await browser.newContext(overrides);
    const page2 = await context.newPage();
    const second = await runProbe(page2, base);
    const identityDiff = compareIdentity(first.identity, second.identity);
    const viewportApplied = second.identity.inner[0] === overrides.viewport.width && second.identity.inner[1] === overrides.viewport.height;
    second.checks.push(
      { id: 'cdp.overridesSwallowed', pass: Object.keys(identityDiff).length === 0 && !viewportApplied, detail: { diff: identityDiff, inner: second.identity.inner } },
      maximizedCheck(second.identity),
    );
    await page2.close();

    const report = { sessionId, os: osName, probe: base, default: first, newContext: second };
    printChecks(`default context (${osName})`, first.checks);
    printChecks('new context with viewport/locale/timezone/UA/touch overrides', second.checks);
    console.log('\nidentity', JSON.stringify(first.identity));

    if (args.external) {
      report.external = await external(defaultContext, outDir);
      console.log('\n== external');
      for (const r of report.external) console.log(`${r.id.padEnd(22)} ${r.error ? `ERROR ${r.error}` : r.excerpt.slice(0, 300)}`);
    }
    await context.close().catch(() => {});
    fs.writeFileSync(path.join(outDir, 'report.json'), JSON.stringify(report, null, 2));
    console.log(`\nreport: ${path.join(outDir, 'report.json')}`);
    const failed = [...first.checks, ...second.checks].filter((c) => c.pass === false).map((c) => c.id);
    if (failed.length) console.log(`FAILED: ${failed.join(', ')}`);
  } finally {
    await browser?.close().catch(() => {});
    if (owned && sessionId) {
      await api(cookie, `/api/sessions/${sessionId}/stop`, 'POST').catch(() => {});
      await api(cookie, `/api/sessions/${sessionId}`, 'DELETE').catch(() => {});
    }
    await api(cookie, `/api/me/api-keys/${apiKey.id}`, 'DELETE').catch(() => {});
    server.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
