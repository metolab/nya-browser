import http from 'http';
import https from 'https';
import { HttpsProxyAgent } from 'https-proxy-agent';
import type { ProxyConfig, ProxyTargetTestResult, ProxyTestResult } from '@nya/shared';
import { regionFromLoc } from '@nya/shared';
import { withEphemeralSidecar } from '../../runtime/singbox.js';

const TEST_URL = process.env.PROXY_TEST_URL || 'https://cp.cloudflare.com/cdn-cgi/trace';
const DEFAULT_TIMEOUT_MS = Number(process.env.PROXY_TEST_TIMEOUT_MS || 12000);
const MIN_TIMEOUT_MS = 1000;
const MAX_TIMEOUT_MS = 30000;
const MAX_TARGET_REDIRECTS = 3;
const BROWSER_UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36';

export type ProxyTestOptions = {
  timeoutMs?: number;
  targetUrl?: string;
};

function clampTimeout(ms?: number) {
  if (ms == null || !Number.isFinite(ms)) return DEFAULT_TIMEOUT_MS;
  return Math.max(MIN_TIMEOUT_MS, Math.min(MAX_TIMEOUT_MS, Math.floor(ms)));
}

function parseTrace(body: string) {
  const map: Record<string, string> = {};
  for (const line of body.split(/\r?\n/)) {
    const i = line.indexOf('=');
    if (i <= 0) continue;
    map[line.slice(0, i).trim()] = line.slice(i + 1).trim();
  }
  const loc = map.loc || null;
  return {
    exitIp: map.ip || null,
    loc,
    colo: map.colo || null,
    region: regionFromLoc(loc),
  };
}

function isDisallowedTargetHost(hostname: string) {
  const host = hostname.toLowerCase().replace(/^\[|\]$/g, '');
  if (!host) return true;
  if (host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local') || host.endsWith('.internal')) {
    return true;
  }
  if (host === '::1' || host === '::' || host.startsWith('fe80:') || host.startsWith('fc') || host.startsWith('fd')) {
    return true;
  }
  const v4 = host.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])];
    if (a === 0 || a === 10 || a === 127) return true;
    if (a === 169 && b === 254) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && b === 168) return true;
    if (a === 100 && b >= 64 && b <= 127) return true;
  }
  return false;
}

function validateTargetUrl(raw: string): URL {
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    throw new Error('Invalid targetUrl');
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') {
    throw new Error('targetUrl must use http or https');
  }
  if (isDisallowedTargetHost(u.hostname)) {
    throw new Error('targetUrl cannot target private or local hosts');
  }
  return u;
}

function requestOnce(
  url: string,
  agent: unknown,
  opts: { timeoutMs: number; headers?: Record<string, string>; readBody: boolean },
): Promise<{ status: number; location: string | null; body: string }> {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const lib = u.protocol === 'https:' ? https : http;
    const req = lib.request(
      url,
      {
        method: 'GET',
        agent: agent as http.Agent,
        timeout: opts.timeoutMs,
        headers: opts.headers,
      },
      (res) => {
        const status = res.statusCode || 0;
        const locHeader = res.headers.location;
        const location = typeof locHeader === 'string' ? locHeader : Array.isArray(locHeader) ? locHeader[0] || null : null;
        if (!opts.readBody) {
          res.resume();
          resolve({ status, location, body: '' });
          return;
        }
        const chunks: Buffer[] = [];
        let total = 0;
        res.on('data', (c: Buffer) => {
          total += c.length;
          if (total <= 65_536) chunks.push(c);
        });
        res.on('end', () =>
          resolve({ status, location, body: Buffer.concat(chunks).toString('utf8') }),
        );
      },
    );
    req.on('timeout', () => {
      req.destroy();
      reject(new Error('timeout'));
    });
    req.on('error', reject);
    req.end();
  });
}

async function probeTarget(
  targetUrl: string,
  agent: unknown,
  timeoutMs: number,
): Promise<ProxyTargetTestResult> {
  const started = Date.now();
  let current = validateTargetUrl(targetUrl).toString();
  try {
    for (let hop = 0; hop <= MAX_TARGET_REDIRECTS; hop += 1) {
      const remaining = Math.max(500, timeoutMs - (Date.now() - started));
      const { status, location } = await requestOnce(current, agent, {
        timeoutMs: remaining,
        readBody: false,
        headers: {
          'User-Agent': BROWSER_UA,
          Accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
          'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        },
      });
      if (status >= 300 && status < 400 && location && hop < MAX_TARGET_REDIRECTS) {
        current = validateTargetUrl(new URL(location, current).toString()).toString();
        continue;
      }
      const latencyMs = Date.now() - started;
      const ok = status >= 200 && status < 400;
      return {
        url: targetUrl,
        ok,
        status,
        latencyMs,
        finalUrl: current,
        error: ok ? null : `HTTP ${status}`,
      };
    }
    return {
      url: targetUrl,
      ok: false,
      status: null,
      latencyMs: Date.now() - started,
      finalUrl: current,
      error: 'too many redirects',
    };
  } catch (err) {
    return {
      url: targetUrl,
      ok: false,
      status: null,
      latencyMs: Date.now() - started,
      finalUrl: current,
      error: err instanceof Error ? err.message : String(err),
    };
  }
}

export async function testProxyWithOptions(
  proxy: ProxyConfig,
  opts: ProxyTestOptions = {},
): Promise<{ result: ProxyTestResult; target: ProxyTargetTestResult | null }> {
  const timeoutMs = clampTimeout(opts.timeoutMs);
  const targetUrl = opts.targetUrl?.trim() || '';
  if (targetUrl) {
    validateTargetUrl(targetUrl);
  }
  const started = Date.now();
  const empty = { exitIp: null, loc: null, colo: null, region: null };
  try {
    return await withEphemeralSidecar(
      proxy,
      async (port) => {
        const agent = new HttpsProxyAgent(`http://127.0.0.1:${port}`);
        let result: ProxyTestResult;
        try {
          const { status, body } = await requestOnce(TEST_URL, agent, {
            timeoutMs,
            readBody: true,
            headers: { 'User-Agent': 'nya-browser-proxy-test' },
          });
          const latencyMs = Date.now() - started;
          if (status < 200 || status >= 300) {
            result = { ok: false, latencyMs, ...empty, error: `HTTP ${status}` };
          } else {
            const parsed = parseTrace(body);
            if (!parsed.exitIp && !parsed.loc) {
              result = { ok: false, latencyMs, ...empty, error: 'unexpected trace response' };
            } else {
              result = { ok: true, latencyMs, ...parsed, error: null };
            }
          }
        } catch (err) {
          result = {
            ok: false,
            latencyMs: Date.now() - started,
            ...empty,
            error: err instanceof Error ? err.message : String(err),
          };
        }
        const target = targetUrl ? await probeTarget(targetUrl, agent, timeoutMs) : null;
        return { result, target };
      },
      { blockLoopback: true, blockPrivate: Boolean(targetUrl) },
    );
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return {
      result: {
        ok: false,
        latencyMs: Date.now() - started,
        ...empty,
        error: message,
      },
      target: targetUrl
        ? { url: targetUrl, ok: false, status: null, latencyMs: Date.now() - started, finalUrl: null, error: message }
        : null,
    };
  }
}

export async function testProxy(proxy: ProxyConfig): Promise<ProxyTestResult> {
  const { result } = await testProxyWithOptions(proxy);
  return result;
}
