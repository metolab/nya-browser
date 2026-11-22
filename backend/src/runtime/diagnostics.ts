// Lightweight server-side page diagnostics reusing SessionCdp (zero Playwright startup,
// zero external CDP slots) plus X11 fallback capture.
import { spawn } from 'child_process';
import path from 'path';
import { fileURLToPath } from 'url';
import type { PageSummary, SessionTab } from '@nya/shared';
import { HttpError } from '../http/access.js';
import { getCdpJson, sessionCdpPort, TARGET_ID_RE, type CdpTarget } from '../modules/cdp/upstream.js';
import { ensureSessionCdp } from './sessionCdp.js';
import { getRuntime, getSubRuntime, sessionEnv } from './sessionManager.js';

const xshotScriptPath = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'scripts', 'xshot.py');

function isTabTarget(t: CdpTarget) {
  return t.type === 'page' || t.type === 'webview';
}

/**
 * List browser tabs via Chrome's local HTTP /json/list without injecting JS or
 * consuming an external CDP slot. Chrome orders /json/list with the most recently
 * active page first.
 */
export async function listSessionTabs(sessionId: string): Promise<SessionTab[]> {
  const port = sessionCdpPort(sessionId);
  let targets: CdpTarget[];
  try {
    targets = await getCdpJson<CdpTarget[]>(port, '/json/list', 3000);
  } catch {
    throw new HttpError(503, 'Browser is not ready for CDP yet', { code: 'CDP_NOT_READY' });
  }
  const pages = targets.filter(isTabTarget);
  return pages.map((t, index) => ({
    targetId: t.id,
    type: t.type,
    title: t.title || '',
    url: t.url || '',
    active: index === 0,
  }));
}

async function resolveTargetId(sessionId: string, requested?: string): Promise<string> {
  if (requested) {
    if (!TARGET_ID_RE.test(requested)) {
      throw new HttpError(400, 'Invalid targetId');
    }
    return requested;
  }
  const tabs = await listSessionTabs(sessionId);
  if (!tabs.length) {
    throw new HttpError(404, 'No open page tabs in session');
  }
  return tabs[0].targetId;
}

function runXshot(env: NodeJS.ProcessEnv, timeoutMs = 10_000): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const child = spawn('python3', [xshotScriptPath], {
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    const chunks: Buffer[] = [];
    let stderr = '';
    const timer = setTimeout(() => {
      child.kill('SIGKILL');
      reject(new Error('xshot timeout'));
    }, timeoutMs);
    child.stdout.on('data', (c: Buffer) => chunks.push(c));
    child.stderr.on('data', (c: Buffer) => {
      stderr += c.toString('utf8');
    });
    child.on('error', (err) => {
      clearTimeout(timer);
      reject(err);
    });
    child.on('close', (code) => {
      clearTimeout(timer);
      if (code === 0) {
        resolve(Buffer.concat(chunks));
      } else {
        reject(new Error(stderr.trim() || `xshot exit ${code}`));
      }
    });
  });
}

async function captureX11Screenshot(
  sessionId: string,
  window?: string,
): Promise<{ buffer: Buffer; contentType: string; targetId: string | null; sourceUsed: 'x11' }> {
  const runtime = getRuntime(sessionId);
  if (!runtime) throw new HttpError(409, 'Session is not running', { code: 'SESSION_NOT_RUNNING' });
  const subId = window && window !== 'main' ? window : null;
  const display = subId ? getSubRuntime(sessionId, subId)?.sub.display : runtime.display;
  if (display == null) throw new HttpError(404, 'Window not found');
  const buffer = await runXshot(sessionEnv(runtime, { DISPLAY: `:${display}` }));
  return { buffer, contentType: 'image/png', targetId: null, sourceUsed: 'x11' };
}

export async function captureSessionScreenshot(
  sessionId: string,
  opts: {
    targetId?: string;
    source?: 'cdp' | 'x11' | 'auto';
    format?: 'png' | 'jpeg' | 'webp';
    quality?: number;
    fullPage?: boolean;
    window?: string;
    allowX11Fallback?: boolean;
  } = {},
): Promise<{ buffer: Buffer; contentType: string; targetId: string | null; sourceUsed: 'cdp' | 'x11' }> {
  const source = opts.source || 'cdp';
  if (source === 'x11') {
    return captureX11Screenshot(sessionId, opts.window);
  }

  try {
    const port = sessionCdpPort(sessionId);
    const targetId = await resolveTargetId(sessionId, opts.targetId);
    const cdp = await ensureSessionCdp(sessionId, port, { timeoutMs: 8000 });
    if (!cdp) {
      throw new HttpError(503, 'Browser is not ready for CDP yet', { code: 'CDP_NOT_READY' });
    }
    let cdpSessionId: string;
    try {
      cdpSessionId = await cdp.ensureTargetAttached(targetId, 5000);
    } catch (err) {
      throw new HttpError(404, err instanceof Error ? err.message : 'Target not found');
    }
    const format = opts.format || 'png';
    const params: Record<string, unknown> = { format };
    if (format !== 'png' && opts.quality !== undefined) {
      params.quality = opts.quality;
    }
    if (opts.fullPage) {
      params.captureBeyondViewport = true;
      params.fromSurface = true;
    }
    let result: Record<string, unknown> | undefined;
    try {
      result = await cdp.call('Page.captureScreenshot', params, cdpSessionId, 15_000);
    } catch (err) {
      throw new HttpError(502, `Screenshot failed: ${err instanceof Error ? err.message : String(err)}`);
    }
    const data = typeof result?.data === 'string' ? result.data : '';
    if (!data) throw new HttpError(502, 'Empty screenshot from browser');
    const contentType = format === 'jpeg' ? 'image/jpeg' : format === 'webp' ? 'image/webp' : 'image/png';
    return { buffer: Buffer.from(data, 'base64'), contentType, targetId, sourceUsed: 'cdp' };
  } catch (err) {
    const canFallback =
      source === 'auto' &&
      opts.allowX11Fallback !== false &&
      err instanceof HttpError &&
      (err.status === 404 || err.status === 502 || err.status === 503);
    if (!canFallback) throw err;
    try {
      return await captureX11Screenshot(sessionId, opts.window);
    } catch {
      throw err;
    }
  }
}

/**
 * Collect objective diagnostic page metadata using a single Runtime.evaluate
 * without calling Runtime.enable.
 */
export async function summarizeSessionPage(
  sessionId: string,
  opts: { targetId?: string; maxText?: number; maxElements?: number } = {},
): Promise<PageSummary> {
  const port = sessionCdpPort(sessionId);
  const targetId = await resolveTargetId(sessionId, opts.targetId);
  const cdp = await ensureSessionCdp(sessionId, port, { timeoutMs: 8000 });
  if (!cdp) {
    throw new HttpError(503, 'Browser is not ready for CDP yet', { code: 'CDP_NOT_READY' });
  }
  let cdpSessionId: string;
  try {
    cdpSessionId = await cdp.ensureTargetAttached(targetId, 5000);
  } catch (err) {
    throw new HttpError(404, err instanceof Error ? err.message : 'Target not found');
  }

  const maxText = Math.max(0, Math.min(32_000, opts.maxText ?? 4000));
  const maxElements = Math.max(0, Math.min(200, opts.maxElements ?? 50));
  const expression = `(() => {
    const maxText = ${maxText};
    const maxElements = ${maxElements};
    const bodyText = ((document.body && document.body.innerText) || '').replace(/\\s+/g, ' ').trim();
    const textTruncated = bodyText.length > maxText;
    const text = textTruncated ? bodyText.slice(0, maxText) : bodyText;
    const elements = [];
    if (maxElements > 0) {
      const sel = 'a[href], button, input, textarea, select, [role="button"], [role="alert"], [role="textbox"], [role="dialog"]';
      const nodes = document.querySelectorAll(sel);
      for (let i = 0; i < nodes.length && elements.length < maxElements; i++) {
        const el = nodes[i];
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) continue;
        const style = window.getComputedStyle(el);
        if (style.visibility === 'hidden' || style.display === 'none') continue;
        const tag = el.tagName.toLowerCase();
        const rawText = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').replace(/\\s+/g, ' ').trim();
        elements.push({
          tag,
          role: el.getAttribute('role') || '',
          type: el.getAttribute('type') || '',
          text: rawText.slice(0, 120),
          name: el.getAttribute('name') || el.id || '',
          placeholder: el.getAttribute('placeholder') || '',
          href: tag === 'a' ? String(el.getAttribute('href') || '').slice(0, 200) : '',
          disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
        });
      }
    }
    return {
      url: String(location.href || ''),
      title: String(document.title || ''),
      readyState: String(document.readyState || ''),
      viewport: { width: window.innerWidth || 0, height: window.innerHeight || 0 },
      text,
      textTruncated,
      elements,
    };
  })()`;

  let evalRes: Record<string, unknown> | undefined;
  try {
    evalRes = await cdp.call(
      'Runtime.evaluate',
      { expression, returnByValue: true, awaitPromise: false, timeout: 4000 },
      cdpSessionId,
      5000,
    );
  } catch (err) {
    throw new HttpError(502, `Page summary failed: ${err instanceof Error ? err.message : String(err)}`);
  }

  const value = (evalRes?.result as { value?: Omit<PageSummary, 'targetId'> } | undefined)?.value;
  if (!value || typeof value !== 'object') {
    throw new HttpError(502, 'Page summary returned no data');
  }
  return {
    targetId,
    url: value.url || '',
    title: value.title || '',
    readyState: value.readyState || '',
    viewport: value.viewport || { width: 0, height: 0 },
    text: value.text || '',
    textTruncated: Boolean(value.textTruncated),
    elements: Array.isArray(value.elements) ? value.elements : [],
  };
}
