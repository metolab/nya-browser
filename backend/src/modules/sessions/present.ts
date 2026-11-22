import type { Request } from 'express';
import type { ProxySummary, RuntimeInfo, Session, UserPublic } from '@nya/shared';
import {
  getProxy,
  listAccessibleSessions,
  listProxies,
  listSessionGrants,
  listSessions,
  userCanAccessNotepad,
  type SessionRecord,
} from '../../store.js';
import { getRuntimePublic, listWindows } from '../../runtime/sessionManager.js';
import { countSessionPasswords } from '../../runtime/sessionPasswords.js';
import { getUserById, toPublicUser } from '../auth/service.js';
import { countPasskeys, countPasskeysBySession } from '../passkeys/store.js';

function redactProxy<T extends { password: string }>(proxy: T, revealSecret: boolean): T {
  if (revealSecret) return { ...proxy };
  return { ...proxy, password: proxy.password ? '***' : '' };
}

export type PresentSessionOptions = {
  redact?: boolean;
  proxiesById?: Map<string, ReturnType<typeof getProxy>>;
  passkeys?: Map<string, number>;
};

export function buildProxySummary(
  session: SessionRecord,
  proxiesById?: Map<string, ReturnType<typeof getProxy>>,
): ProxySummary {
  if (session.customProxy) {
    const cp = session.customProxy;
    return {
      kind: 'custom',
      id: null,
      name: null,
      type: cp.type,
      host: cp.host,
      port: cp.port,
      username: cp.username,
      viaProxyId: cp.viaProxyId,
      lastTestAt: cp.lastTestAt,
      lastTest: cp.lastTest,
    };
  }
  if (session.proxyId) {
    const saved = proxiesById ? proxiesById.get(session.proxyId) : getProxy(session.proxyId);
    if (saved) {
      return {
        kind: 'saved',
        id: saved.id,
        name: saved.name,
        type: saved.type,
        host: saved.host,
        port: saved.port,
        username: saved.username,
        viaProxyId: saved.viaProxyId,
        lastTestAt: saved.lastTestAt,
        lastTest: saved.lastTest,
      };
    }
  }
  return {
    kind: 'none',
    id: null,
    name: null,
    type: 'none',
    host: '',
    port: null,
    username: '',
    viaProxyId: null,
    lastTestAt: null,
    lastTest: null,
  };
}

export function presentSession(
  session: SessionRecord,
  user: UserPublic | undefined,
  opts?: PresentSessionOptions,
): Session {
  const admin = user?.role === 'admin';
  const revealSecret = Boolean(admin && !opts?.redact);
  const live = getRuntimePublic(session.id);
  const runtime = {
    running: Boolean(live),
    cdpClients: live?.cdpClients || 0,
    windows: (live?.windows || []).map((w) => {
      const owner = w.ownerUserId ? getUserById(w.ownerUserId) : null;
      return {
        ...w,
        ownerUsername: owner ? toPublicUser(owner).username : null,
      };
    }),
  } as RuntimeInfo;
  const base: Session = {
    id: session.id,
    name: session.name,
    description: session.description,
    canNotepad: admin || Boolean(user && userCanAccessNotepad(user.id, session)),
    groupId: session.groupId,
    proxyId: session.proxyId,
    customProxy: session.customProxy ? redactProxy(session.customProxy, revealSecret) : null,
    proxy: redactProxy(session.proxy, revealSecret),
    proxySummary: buildProxySummary(session, opts?.proxiesById),
    fingerprint: session.fingerprint,
    timezone: session.timezone,
    chromeLanguage: session.chromeLanguage,
    homeUrl: session.homeUrl,
    idleTimeoutMinutes: session.idleTimeoutMinutes,
    webauthn: session.webauthn,
    createdAt: session.createdAt,
    updatedAt: session.updatedAt,
    runtime,
  };
  if (admin) {
    base.notepad = session.notepad;
    base.grants = listSessionGrants(session.id);
    base.passwordCount = countSessionPasswords(session.id);
    base.passkeyCount = opts?.passkeys
      ? (opts.passkeys.get(session.id) ?? 0)
      : countPasskeys(session.id);
  }
  if (!admin && runtime.windows && user) {
    runtime.windows = runtime.windows.filter((w) => w.ownerUserId === user.id);
    base.runtime = runtime;
  }
  return base;
}

export type SessionListFilter = {
  name?: string;
  search?: string;
  groupId?: string;
  running?: boolean;
  redact?: boolean;
};

export function presentSessions(req: Request, filter: SessionListFilter = {}): Session[] {
  const user = req.user!;
  let all = user.role === 'admin' ? listSessions() : listAccessibleSessions(user.id);
  if (filter.name !== undefined) {
    all = all.filter((s) => s.name === filter.name);
  }
  if (filter.search) {
    const q = filter.search.toLowerCase();
    all = all.filter(
      (s) =>
        s.name.toLowerCase().includes(q) ||
        s.description.toLowerCase().includes(q) ||
        s.id.toLowerCase().includes(q),
    );
  }
  if (filter.groupId !== undefined) {
    all = all.filter((s) => (filter.groupId === '' ? s.groupId === null : s.groupId === filter.groupId));
  }
  if (filter.running !== undefined) {
    all = all.filter((s) => Boolean(getRuntimePublic(s.id)) === filter.running);
  }
  const passkeys = user.role === 'admin' ? countPasskeysBySession() : undefined;
  const proxiesById = new Map(listProxies().map((p) => [p.id, p]));
  return all.map((s) => presentSession(s, user, { passkeys, proxiesById, redact: filter.redact }));
}

export function visibleWindows(sessionId: string, user: UserPublic) {
  const windows = listWindows(sessionId);
  if (user.role === 'admin') {
    return windows.map((w) => {
      const owner = w.ownerUserId ? getUserById(w.ownerUserId) : null;
      return { ...w, ownerUsername: owner ? owner.username : null };
    });
  }
  return windows.filter((w) => w.ownerUserId === user.id);
}
