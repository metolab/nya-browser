import { Router, type Request } from 'express';
import { asyncHandler } from '../../http/util.js';
import { HttpError, assertSessionAccess, handleHttpError } from '../../http/access.js';
import {
  kickAllCdpClients,
  kickCdpClient,
  listCdpClients,
} from '../../runtime/sessionManager.js';
import {
  TARGET_ID_RE,
  browserVersion,
  getCdpJson,
  publicCdpUrls,
  requestCdpHttp,
  sessionCdpPort,
  type CdpTarget,
} from './upstream.js';

export const cdpRouter = Router({ mergeParams: true });

function sessionId(req: Request) {
  return String(req.params.id);
}

cdpRouter.use((req, res, next) => {
  try {
    assertSessionAccess(req, sessionId(req));
    next();
  } catch (err) {
    handleHttpError(err, res);
  }
});

cdpRouter.get(
  '/',
  asyncHandler(async (req, res) => {
    try {
      const id = sessionId(req);
      const version = await browserVersion(sessionCdpPort(id));
      const urls = publicCdpUrls(req, id);
      res.json({
        wsUrl: urls.wsUrl,
        httpUrl: urls.httpUrl,
        browser: version.Browser || null,
        protocolVersion: version['Protocol-Version'] || null,
        userAgent: version['User-Agent'] || null,
      });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

cdpRouter.get(
  '/json/version',
  asyncHandler(async (req, res) => {
    try {
      const id = sessionId(req);
      const version = await browserVersion(sessionCdpPort(id));
      res.json({ ...version, webSocketDebuggerUrl: publicCdpUrls(req, id).wsUrl });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

cdpRouter.get(
  ['/json', '/json/list'],
  asyncHandler(async (req, res) => {
    try {
      const id = sessionId(req);
      const port = sessionCdpPort(id);
      const urls = publicCdpUrls(req, id);
      let targets: CdpTarget[];
      try {
        targets = await getCdpJson<CdpTarget[]>(port, '/json/list');
      } catch {
        return res.status(503).json({ error: 'Browser is not ready for CDP yet', code: 'CDP_NOT_READY' });
      }
      res.json(
        targets.map(({ devtoolsFrontendUrl: _frontend, ...t }) => ({
          ...t,
          webSocketDebuggerUrl: urls.pageWsUrl(t.id),
        })),
      );
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

function parseNewTargetUrl(req: Request): string {
  if (typeof req.query.url === 'string' && req.query.url.trim()) {
    return req.query.url.trim();
  }
  const qIdx = req.originalUrl.indexOf('?');
  if (qIdx < 0) return '';
  const rawQuery = req.originalUrl.slice(qIdx + 1);
  if (!rawQuery) return '';
  // Chrome's /json/new?<url> convention passes the bare URL as the whole query string.
  let candidate = '';
  try {
    candidate = decodeURIComponent(rawQuery).trim();
  } catch {
    candidate = rawQuery.trim();
  }
  if (/^(https?:\/\/|about:)/i.test(candidate)) {
    return candidate;
  }
  return '';
}

function validateNewTargetUrl(raw: string): string {
  if (!raw) return '';
  if (raw.length > 2048) {
    throw new HttpError(400, 'URL is too long');
  }
  if (raw === 'about:blank') return raw;
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    throw new HttpError(400, 'Invalid target URL');
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') {
    throw new HttpError(400, 'Target URL must use http, https, or about:blank');
  }
  return u.toString();
}

async function callCdpEndpoint(
  port: number,
  pathname: string,
  preferred: 'GET' | 'PUT',
): Promise<{ status: number; contentType: string; body: string }> {
  const fallback: 'GET' | 'PUT' = preferred === 'PUT' ? 'GET' : 'PUT';
  try {
    const first = await requestCdpHttp(port, pathname, { method: preferred, timeoutMs: 5000 });
    if (first.status === 405) {
      return await requestCdpHttp(port, pathname, { method: fallback, timeoutMs: 5000 });
    }
    return first;
  } catch {
    throw new HttpError(503, 'Browser is not ready for CDP yet', { code: 'CDP_NOT_READY' });
  }
}

cdpRouter.all(
  '/json/new',
  asyncHandler(async (req, res) => {
    try {
      if (req.method !== 'GET' && req.method !== 'PUT') {
        return res.status(405).json({ error: 'Method not allowed' });
      }
      const id = sessionId(req);
      const port = sessionCdpPort(id);
      const urls = publicCdpUrls(req, id);
      const targetUrl = validateNewTargetUrl(parseNewTargetUrl(req));
      const upstreamPath = targetUrl ? `/json/new?${encodeURIComponent(targetUrl)}` : '/json/new';
      const upstream = await callCdpEndpoint(port, upstreamPath, 'PUT');
      if (upstream.status >= 400) {
        return res.status(upstream.status).type(upstream.contentType).send(upstream.body);
      }
      let target: CdpTarget;
      try {
        target = JSON.parse(upstream.body) as CdpTarget;
      } catch {
        return res.status(502).json({ error: 'Invalid response from browser CDP' });
      }
      const { devtoolsFrontendUrl: _frontend, ...rest } = target;
      res.json({
        ...rest,
        webSocketDebuggerUrl: urls.pageWsUrl(target.id),
      });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

cdpRouter.all(
  ['/json/activate/:targetId', '/json/close/:targetId'],
  asyncHandler(async (req, res) => {
    try {
      if (req.method !== 'GET' && req.method !== 'PUT') {
        return res.status(405).json({ error: 'Method not allowed' });
      }
      const id = sessionId(req);
      const port = sessionCdpPort(id);
      const targetId = String(req.params.targetId || '');
      if (!TARGET_ID_RE.test(targetId)) {
        return res.status(400).json({ error: 'Invalid target id' });
      }
      const action = req.path.includes('/json/close/') ? 'close' : 'activate';
      const upstream = await callCdpEndpoint(port, `/json/${action}/${encodeURIComponent(targetId)}`, 'GET');
      res.status(upstream.status).type(upstream.contentType).send(upstream.body);
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

cdpRouter.get(
  '/clients',
  asyncHandler((req, res) => {
    try {
      const id = sessionId(req);
      const admin = req.user?.role === 'admin';
      const clients = listCdpClients(id, admin ? undefined : { actorUsername: req.user?.username });
      res.json({ clients });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

cdpRouter.delete(
  '/clients',
  asyncHandler((req, res) => {
    try {
      const id = sessionId(req);
      const admin = req.user?.role === 'admin';
      const kicked = kickAllCdpClients(id, admin ? {} : { actorUsername: req.user?.username });
      res.json({ ok: true, kicked });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

cdpRouter.delete(
  '/clients/:clientId',
  asyncHandler((req, res) => {
    try {
      const id = sessionId(req);
      const admin = req.user?.role === 'admin';
      const ok = kickCdpClient(id, req.params.clientId, admin ? {} : { actorUsername: req.user?.username });
      if (!ok) return res.status(404).json({ error: 'CDP client not found' });
      res.json({ ok: true });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);
