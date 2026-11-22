import { Router } from 'express';
import {
  AUDIT_ACTIONS,
  createSessionSchema,
  createWindowSchema,
  pageSummarySchema,
  pickSessionFingerprint,
  proxyTestOptionsSchema,
  putNotepadSchema,
  putSessionProxySchema,
  putTargetGrantsSchema,
  screenshotSchema,
  startSessionSchema,
  updateSessionSchema,
  webauthnOptionsProblem,
} from '@nya/shared';
import { fingerprintLaunchChanged } from '../../runtime/fingerprint.js';
import { proxyTestPublicIpChanged } from '../../runtime/proxyLastTest.js';
import { checkSingboxProxy } from '../../runtime/singbox.js';
import { asyncHandler, requireAdmin } from '../../http/util.js';
import { HttpError, assertNotepadAccess, assertSessionAccess, handleHttpError } from '../../http/access.js';
import { auditFromReq } from '../audit/service.js';
import { testProxy, testProxyWithOptions } from '../proxies/tester.js';
import {
  captureSessionScreenshot,
  listSessionTabs,
  summarizeSessionPage,
} from '../../runtime/diagnostics.js';
import {
  createSession,
  customProxyInputConfig,
  deleteSession,
  getProxy,
  getSession,
  listSessionGrants,
  regenerateSessionFingerprint,
  restoreSessionProxy,
  sessionProxyChanged,
  setCustomProxyTest,
  setSessionGrants,
  updateProxyRecord,
  updateSession,
  type SessionRecord,
} from '../../store.js';
import {
  applyProxy,
  applyWebAuthn,
  canAccessWindow,
  claimMainWindow,
  createSub,
  getRuntimePublic,
  getWindow,
  maybeStopIdle,
  ownedWindows,
  releaseMainWindow,
  restartBrowser,
  restartSessionsForProxyExitIp,
  startSession,
  stopSession,
  stopSub,
  syncIdleWatch,
  takeoverOwnedWindow,
} from '../../runtime/sessionManager.js';
import { sessionIoRouter } from './io.js';
import { passkeysRouter } from '../passkeys/routes.js';
import { filesRouter } from '../files/routes.js';
import { cdpRouter } from '../cdp/routes.js';
import { presentSession, presentSessions, visibleWindows } from './present.js';
import { listSessionPasswords } from '../../runtime/sessionPasswords.js';

export const sessionsRouter = Router();

function wantBool(value: unknown): boolean | undefined {
  if (value === '1' || value === 'true') return true;
  if (value === '0' || value === 'false') return false;
  return undefined;
}

sessionsRouter.get(
  '/',
  asyncHandler((req, res) => {
    const name = typeof req.query.name === 'string' && req.query.name !== '' ? req.query.name : undefined;
    const search = typeof req.query.search === 'string' ? req.query.search.trim() : undefined;
    const groupId = typeof req.query.groupId === 'string' ? req.query.groupId : undefined;
    const running = wantBool(req.query.running);
    const redact = wantBool(req.query.redact) === true;
    res.json({
      sessions: presentSessions(req, { name, search, groupId, running, redact }),
    });
  }),
);

sessionsRouter.get(
  '/:id',
  asyncHandler((req, res) => {
    try {
      const { session } = assertSessionAccess(req, req.params.id);
      const redact = wantBool(req.query.redact) === true;
      res.json({ session: presentSession(session, req.user, { redact }) });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.get(
  '/:id/tabs',
  asyncHandler(async (req, res) => {
    try {
      assertSessionAccess(req, req.params.id);
      const tabs = await listSessionTabs(req.params.id);
      res.json({ tabs });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.post(
  '/:id/screenshot',
  asyncHandler(async (req, res) => {
    try {
      assertSessionAccess(req, req.params.id);
      const parsed = screenshotSchema.safeParse(req.body || {});
      if (!parsed.success) {
        return res.status(400).json({ error: parsed.error.issues[0]?.message || 'Invalid' });
      }
      const winId = parsed.data.window || 'main';
      let canX11 = true;
      if (req.user?.role !== 'admin') {
        const win = getWindow(req.params.id, winId);
        if (win && win.ownerUserId && win.ownerUserId !== req.user?.id) {
          canX11 = false;
        }
        if (winId !== 'main' && !canAccessWindow(req.params.id, winId, req.user)) {
          canX11 = false;
        }
      }
      if (parsed.data.source === 'x11' && !canX11) {
        return res.status(403).json({ error: 'Forbidden' });
      }
      const { buffer, contentType, targetId, sourceUsed } = await captureSessionScreenshot(req.params.id, {
        ...parsed.data,
        allowX11Fallback: canX11,
      });
      res.setHeader('Content-Type', contentType);
      res.setHeader('Cache-Control', 'no-store');
      res.setHeader('X-Nya-Screenshot-Source', sourceUsed);
      if (targetId) res.setHeader('X-Nya-Target-Id', targetId);
      res.send(buffer);
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.post(
  '/:id/page-summary',
  asyncHandler(async (req, res) => {
    try {
      assertSessionAccess(req, req.params.id);
      const parsed = pageSummarySchema.safeParse(req.body || {});
      if (!parsed.success) {
        return res.status(400).json({ error: parsed.error.issues[0]?.message || 'Invalid' });
      }
      const summary = await summarizeSessionPage(req.params.id, parsed.data);
      res.json({ summary });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

/** Probe a session's own proxy and keep the result; the exit drives the WebRTC IP. */
async function testCustomProxy(sessionId: string) {
  const session = getSession(sessionId)!;
  if (!session.customProxy) return session;
  const result = await testProxy(session.proxy);
  return setCustomProxyTest(sessionId, result) || session;
}

/** Reject a custom proxy input before anything is stored. */
async function precheckCustomProxy(input: unknown) {
  if (input == null) return;
  await checkSingboxProxy(customProxyInputConfig(input));
}

/**
 * After a session's proxy is stored: probe a changed custom proxy, then switch
 * the running browser over. A failed switch puts the previous proxy back.
 */
async function switchSessionProxy(before: SessionRecord, after: SessionRecord) {
  if (!sessionProxyChanged(before, after)) return { session: after, restarted: false };
  const session = after.customProxy && !after.customProxy.lastTest ? await testCustomProxy(after.id) : after;
  try {
    const { restarted } = await applyProxy(session.id);
    return { session: getSession(session.id) || session, restarted };
  } catch (err) {
    restoreSessionProxy(before);
    throw new HttpError(400, `切换代理失败，已恢复原代理：${err instanceof Error ? err.message : String(err)}`);
  }
}

sessionsRouter.post(
  '/',
  requireAdmin,
  asyncHandler(async (req, res) => {
    const parsed = createSessionSchema.safeParse(req.body);
    if (!parsed.success) return res.status(400).json({ error: parsed.error.issues[0]?.message || 'Invalid' });
    let session;
    try {
      await precheckCustomProxy(parsed.data.customProxy);
      session = createSession({
        name: parsed.data.name,
        description: parsed.data.description,
        notepad: parsed.data.notepad,
        groupId: parsed.data.groupId ?? null,
        proxyId: parsed.data.proxyId ?? null,
        customProxy: parsed.data.customProxy ?? null,
        timezone: parsed.data.timezone,
        chromeLanguage: parsed.data.chromeLanguage,
        ...pickSessionFingerprint(parsed.data),
        homeUrl: parsed.data.homeUrl,
        idleTimeoutMinutes: parsed.data.idleTimeoutMinutes,
        webauthn: parsed.data.webauthn,
      });
      const problem = webauthnOptionsProblem(session.webauthn.options);
      if (problem) {
        deleteSession(session.id);
        throw new Error(problem);
      }
    } catch (err) {
      return res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
    }
    if (session.customProxy) session = await testCustomProxy(session.id);
    auditFromReq(req, {
      action: AUDIT_ACTIONS.sessionCreate,
      resourceType: 'session',
      resourceId: session.id,
      success: true,
      detail: { name: session.name },
    });
    res.status(201).json({ session: presentSession(session, req.user) });
  }),
);

sessionsRouter.patch(
  '/:id',
  requireAdmin,
  asyncHandler(async (req, res) => {
    const parsed = updateSessionSchema.safeParse(req.body);
    if (!parsed.success) return res.status(400).json({ error: parsed.error.issues[0]?.message || 'Invalid' });
    const before = getSession(req.params.id);
    if (!before) return res.status(404).json({ error: 'Not found' });
    let session;
    try {
      await precheckCustomProxy(parsed.data.customProxy);
      const { fingerprint: _nested, ...rest } = parsed.data;
      session = updateSession(req.params.id, {
        ...rest,
        ...pickSessionFingerprint(parsed.data),
      });
      const problem = session && webauthnOptionsProblem(session.webauthn.options);
      if (problem) {
        updateSession(req.params.id, { webauthn: before.webauthn });
        throw new Error(problem);
      }
    } catch (err) {
      return res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
    }
    if (!session) return res.status(404).json({ error: 'Not found' });
    let restarted = false;
    try {
      ({ session, restarted } = await switchSessionProxy(before, session));
    } catch (err) {
      return handleHttpError(err, res);
    }
    if (
      !restarted &&
      getRuntimePublic(session.id) &&
      ((parsed.data.timezone && parsed.data.timezone !== before.timezone) ||
        (parsed.data.chromeLanguage && parsed.data.chromeLanguage !== before.chromeLanguage) ||
        before.webauthn.provider !== session.webauthn.provider ||
        fingerprintLaunchChanged(before.fingerprint, session.fingerprint))
    ) {
      await restartBrowser(session.id);
      restarted = true;
    }
    if (parsed.data.idleTimeoutMinutes !== undefined) {
      syncIdleWatch(session.id);
    }
    if (parsed.data.webauthn !== undefined && !restarted) {
      await applyWebAuthn(session.id);
    }
    auditFromReq(req, {
      action: AUDIT_ACTIONS.sessionUpdate,
      resourceType: 'session',
      resourceId: session.id,
      success: true,
    });
    res.json({ session: presentSession(session, req.user), restarted });
  }),
);

sessionsRouter.delete(
  '/:id',
  requireAdmin,
  asyncHandler(async (req, res) => {
    await stopSession(req.params.id);
    const ok = deleteSession(req.params.id);
    if (!ok) return res.status(404).json({ error: 'Not found' });
    auditFromReq(req, {
      action: AUDIT_ACTIONS.sessionDelete,
      resourceType: 'session',
      resourceId: req.params.id,
      success: true,
    });
    res.json({ ok: true });
  }),
);

sessionsRouter.get(
  '/:id/grants',
  requireAdmin,
  asyncHandler((req, res) => {
    if (!getSession(req.params.id)) return res.status(404).json({ error: 'Not found' });
    res.json({ grants: listSessionGrants(req.params.id) });
  }),
);

sessionsRouter.put(
  '/:id/grants',
  requireAdmin,
  asyncHandler((req, res) => {
    if (!getSession(req.params.id)) return res.status(404).json({ error: 'Not found' });
    const parsed = putTargetGrantsSchema.safeParse(req.body);
    if (!parsed.success) return res.status(400).json({ error: parsed.error.issues[0]?.message || 'Invalid' });
    let grants;
    try {
      grants = setSessionGrants(req.params.id, parsed.data.userIds, parsed.data.notepadUserIds);
    } catch (err) {
      return res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
    }
    auditFromReq(req, {
      action: AUDIT_ACTIONS.assignmentSet,
      resourceType: 'session',
      resourceId: req.params.id,
      success: true,
      detail: { userIds: parsed.data.userIds, notepadUserIds: parsed.data.notepadUserIds },
    });
    res.json({ grants });
  }),
);

sessionsRouter.get(
  '/:id/notepad',
  asyncHandler((req, res) => {
    try {
      const { session } = assertNotepadAccess(req, req.params.id);
      res.json({ notepad: session.notepad || '' });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.get(
  '/:id/passwords',
  requireAdmin,
  asyncHandler((req, res) => {
    if (!getSession(req.params.id)) return res.status(404).json({ error: 'Not found' });
    res.json({ passwords: listSessionPasswords(req.params.id) });
  }),
);

sessionsRouter.put(
  '/:id/notepad',
  asyncHandler((req, res) => {
    try {
      assertNotepadAccess(req, req.params.id);
      const parsed = putNotepadSchema.safeParse(req.body);
      if (!parsed.success) {
        return res.status(400).json({ error: parsed.error.issues[0]?.message || 'Invalid' });
      }
      const session = updateSession(req.params.id, { notepad: parsed.data.notepad });
      if (!session) return res.status(404).json({ error: 'Not found' });
      auditFromReq(req, {
        action: AUDIT_ACTIONS.sessionNotepad,
        resourceType: 'session',
        resourceId: session.id,
        success: true,
      });
      res.json({ notepad: session.notepad || '' });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.post(
  '/:id/start',
  asyncHandler(async (req, res) => {
    try {
      const { session, admin } = assertSessionAccess(req, req.params.id);
      const parsed = startSessionSchema.safeParse(req.body || {});
      const url = parsed.success ? parsed.data.url : undefined;
      const running = getRuntimePublic(session.id);
      const runtime = await startSession(session.id, {
        url,
        ownerUserId: admin ? undefined : req.user!.id,
      });
      if (!admin && !running) {
        claimMainWindow(session.id, req.user!.id);
      }
      auditFromReq(req, {
        action: AUDIT_ACTIONS.sessionStart,
        resourceType: 'session',
        resourceId: session.id,
        success: true,
      });
      res.json({ runtime, session: presentSession(getSession(session.id)!, req.user) });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.post(
  '/:id/stop',
  requireAdmin,
  asyncHandler(async (req, res) => {
    await stopSession(req.params.id);
    auditFromReq(req, {
      action: AUDIT_ACTIONS.sessionStop,
      resourceType: 'session',
      resourceId: req.params.id,
      success: true,
    });
    res.json({ ok: true });
  }),
);

sessionsRouter.post(
  '/:id/restart',
  requireAdmin,
  asyncHandler(async (req, res) => {
    const parsed = startSessionSchema.safeParse(req.body || {});
    const runtime = await restartBrowser(req.params.id, {
      url: parsed.success ? parsed.data.url : undefined,
    });
    auditFromReq(req, {
      action: AUDIT_ACTIONS.sessionRestart,
      resourceType: 'session',
      resourceId: req.params.id,
      success: true,
    });
    res.json({ runtime });
  }),
);

sessionsRouter.post(
  '/:id/fingerprint/regenerate',
  requireAdmin,
  asyncHandler(async (req, res) => {
    const session = regenerateSessionFingerprint(req.params.id);
    if (!session) return res.status(404).json({ error: 'Not found' });
    let runtime = getRuntimePublic(session.id);
    if (runtime) runtime = await restartBrowser(session.id);
    auditFromReq(req, {
      action: AUDIT_ACTIONS.sessionFingerprint,
      resourceType: 'session',
      resourceId: session.id,
      success: true,
    });
    res.json({ session: presentSession(session, req.user) });
  }),
);

/** Set a saved proxy (`proxyId`), the session's own proxy (`customProxy`, fields or URI), or neither for direct. */
sessionsRouter.put(
  '/:id/proxy',
  requireAdmin,
  asyncHandler(async (req, res) => {
    const parsed = putSessionProxySchema.safeParse(req.body || {});
    if (!parsed.success) return res.status(400).json({ error: parsed.error.issues[0]?.message || 'Invalid' });
    const before = getSession(req.params.id);
    if (!before) return res.status(404).json({ error: 'Not found' });
    const customProxy = parsed.data.customProxy ?? null;
    const proxyId = customProxy ? null : (parsed.data.proxyId ?? null);
    let session;
    try {
      await precheckCustomProxy(customProxy);
      session = updateSession(req.params.id, customProxy ? { customProxy } : { proxyId });
    } catch (err) {
      return res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
    }
    if (!session) return res.status(404).json({ error: 'Not found' });
    let restarted = false;
    try {
      ({ session, restarted } = await switchSessionProxy(before, session));
    } catch (err) {
      return handleHttpError(err, res);
    }
    auditFromReq(req, {
      action: AUDIT_ACTIONS.sessionUpdate,
      resourceType: 'session',
      resourceId: session.id,
      success: true,
      detail: { proxyId, customProxy: session.customProxy ? `${session.proxy.type}://${session.proxy.host}:${session.proxy.port}` : null },
    });
    res.json({ session: presentSession(session, req.user), restarted });
  }),
);

/** Probe the proxy a session runs with and keep the result on that proxy. */
sessionsRouter.post(
  '/:id/proxy/test',
  requireAdmin,
  asyncHandler(async (req, res) => {
    const session = getSession(req.params.id);
    if (!session) return res.status(404).json({ error: 'Not found' });
    if (session.proxy.type === 'none') return res.status(400).json({ error: 'Session has no proxy' });
    const parsed = proxyTestOptionsSchema.safeParse(req.body || {});
    if (!parsed.success) return res.status(400).json({ error: parsed.error.issues[0]?.message || 'Invalid' });
    const saved = session.customProxy ? null : getProxy(session.proxyId);
    const previous = session.customProxy ? session.customProxy.lastTest : saved?.lastTest || null;
    let tested;
    try {
      tested = await testProxyWithOptions(session.proxy, parsed.data);
    } catch (err) {
      return res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
    }
    const { result, target } = tested;
    if (session.customProxy) setCustomProxyTest(session.id, result);
    else if (saved) updateProxyRecord(saved.id, { lastTestAt: new Date().toISOString(), lastTest: result });
    if (proxyTestPublicIpChanged(previous, result)) {
      await restartSessionsForProxyExitIp(saved ? { proxyId: saved.id } : { sessionId: session.id });
    }
    auditFromReq(req, {
      action: AUDIT_ACTIONS.proxyTest,
      resourceType: 'session',
      resourceId: session.id,
      success: result.ok,
      detail: {
        latencyMs: result.latencyMs,
        exitIp: result.exitIp,
        loc: result.loc,
        error: result.error,
        ...(target ? { targetUrl: target.url, targetStatus: target.status, targetOk: target.ok } : {}),
      },
    });
    res.json({
      result,
      ...(target ? { target } : {}),
      session: presentSession(getSession(session.id)!, req.user),
    });
  }),
);

sessionsRouter.get(
  '/:id/windows',
  asyncHandler((req, res) => {
    try {
      assertSessionAccess(req, req.params.id);
      res.json({ windows: visibleWindows(req.params.id, req.user!) });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.post(
  '/:id/windows',
  asyncHandler(async (req, res) => {
    try {
      const { session } = assertSessionAccess(req, req.params.id);
      const parsed = createWindowSchema.safeParse(req.body || {});
      const url = parsed.success ? parsed.data.url : undefined;
      const takeover = Boolean(parsed.success && parsed.data.takeover);
      const userId = req.user!.id;

      const owned = ownedWindows(session.id, userId);
      if (owned.length) {
        const live = owned.some((w) => (w.vncConnections || 0) > 0);
        if (live && !takeover) {
          throw new HttpError(409, '该会话已在其他页面打开', { code: 'WINDOW_OWNED' });
        }
        const win = await takeoverOwnedWindow(session.id, userId);
        auditFromReq(req, {
          action: AUDIT_ACTIONS.windowCreate,
          resourceType: 'window',
          resourceId: `${session.id}:${win?.id || 'main'}`,
          success: true,
          detail: { takeover: live },
        });
        return res.status(201).json({ window: win, takenOver: live, runtime: getRuntimePublic(session.id) });
      }

      let runtime = getRuntimePublic(session.id);
      if (!runtime) {
        await startSession(session.id, { url, ownerUserId: userId });
        const win = claimMainWindow(session.id, userId);
        auditFromReq(req, {
          action: AUDIT_ACTIONS.windowCreate,
          resourceType: 'window',
          resourceId: `${session.id}:${win?.id || 'main'}`,
          success: true,
        });
        return res.status(201).json({ window: win, runtime: getRuntimePublic(session.id) });
      }

      const existing = getWindow(session.id, 'main');
      if (existing && !existing.ownerUserId) {
        const win = claimMainWindow(session.id, userId);
        auditFromReq(req, {
          action: AUDIT_ACTIONS.windowCreate,
          resourceType: 'window',
          resourceId: `${session.id}:main`,
          success: true,
        });
        return res.status(201).json({ window: win, runtime: getRuntimePublic(session.id) });
      }

      const sub = await createSub(session.id, url, { ownerUserId: userId });
      auditFromReq(req, {
        action: AUDIT_ACTIONS.windowCreate,
        resourceType: 'window',
        resourceId: `${session.id}:${sub.id}`,
        success: true,
      });
      res.status(201).json({ window: { ...sub, vncConnections: 0 }, runtime: getRuntimePublic(session.id) });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.delete(
  '/:id/windows/:windowId',
  asyncHandler(async (req, res) => {
    try {
      const { admin } = assertSessionAccess(req, req.params.id);
      const windowId = req.params.windowId;
      if (!canAccessWindow(req.params.id, windowId, req.user) && !admin) {
        throw new HttpError(403, 'Forbidden');
      }
      if (windowId === 'main') {
        releaseMainWindow(req.params.id, req.user!.id, admin);
      } else {
        await stopSub(req.params.id, windowId);
      }
      await maybeStopIdle(req.params.id);
      auditFromReq(req, {
        action: AUDIT_ACTIONS.windowClose,
        resourceType: 'window',
        resourceId: `${req.params.id}:${windowId}`,
        success: true,
      });
      res.json({ ok: true });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

// Compatibility aliases used by the existing desk UI.
sessionsRouter.post(
  '/:id/subs',
  asyncHandler(async (req, res) => {
    try {
      const { session } = assertSessionAccess(req, req.params.id);
      const userId = req.user!.id;
      if (!getRuntimePublic(session.id)) {
        await startSession(session.id, { url: req.body?.url, ownerUserId: userId });
      }
      const sub = await createSub(session.id, req.body?.url, { ownerUserId: userId });
      auditFromReq(req, {
        action: AUDIT_ACTIONS.windowCreate,
        resourceType: 'window',
        resourceId: `${session.id}:${sub.id}`,
        success: true,
      });
      res.json({ sub });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.get(
  '/:id/subs',
  asyncHandler((req, res) => {
    try {
      assertSessionAccess(req, req.params.id);
      const windows = visibleWindows(req.params.id, req.user!).filter((w) => w.kind === 'sub');
      res.json({ subs: windows });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.delete(
  '/:id/subs/:subId',
  asyncHandler(async (req, res) => {
    try {
      const { admin } = assertSessionAccess(req, req.params.id);
      if (!canAccessWindow(req.params.id, req.params.subId, req.user) && !admin) {
        throw new HttpError(403, 'Forbidden');
      }
      await stopSub(req.params.id, req.params.subId);
      auditFromReq(req, {
        action: AUDIT_ACTIONS.windowClose,
        resourceType: 'window',
        resourceId: `${req.params.id}:${req.params.subId}`,
        success: true,
      });
      res.json({ ok: true });
    } catch (err) {
      handleHttpError(err, res);
    }
  }),
);

sessionsRouter.use('/:id/files', filesRouter);
sessionsRouter.use('/:id/cdp', cdpRouter);
sessionsRouter.use('/:id', passkeysRouter);
sessionsRouter.use('/:id', sessionIoRouter);

