// Single internal browser-level CDP broker per running session.
// Shared by lifecycle management, WebAuthn, asset cache, and diagnostics
// without consuming external client CDP slots.
import http from 'http';
import WebSocket from 'ws';

export type TargetInfo = {
  targetId?: string;
  type?: string;
  title?: string;
  url?: string;
};

type CdpMessage = {
  id?: number;
  method?: string;
  sessionId?: string;
  error?: { message?: string };
  params?: {
    sessionId?: string;
    targetInfo?: TargetInfo;
    targetId?: string;
    waitingForDebugger?: boolean;
    [key: string]: unknown;
  };
  result?: {
    targetInfos?: TargetInfo[];
    targetId?: string;
    sessionId?: string;
    [key: string]: unknown;
  };
};

type PendingCall = {
  resolve: (value: CdpMessage['result']) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
};

export type TrackedPage = {
  targetId: string;
  type: string;
  url: string;
  title: string;
  primarySessionId: string;
  sessions: Set<string>;
};

export type PageAttachedEvent = {
  targetId: string;
  cdpSessionId: string;
  url: string;
  title: string;
  type: string;
};

type EventListener = (method: string, params: Record<string, unknown>, cdpSessionId?: string) => void;
type PageAttachedListener = (ev: PageAttachedEvent) => Promise<void> | void;
type PageDetachedListener = (targetId: string, cdpSessionId: string) => void;
type TargetInfoListener = (info: TargetInfo) => void;
type TargetGuard = (info: TargetInfo) => boolean;
type CloseListener = () => void;

export function isPageTarget(info?: TargetInfo) {
  return info?.type === 'page' || info?.type === 'webview';
}

function getJson(url: string, timeoutMs = 3000) {
  return new Promise<Record<string, unknown>>((resolve, reject) => {
    const req = http.get(url, { timeout: timeoutMs }, (res) => {
      let buf = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => {
        buf += chunk;
      });
      res.on('end', () => {
        try {
          resolve(JSON.parse(buf) as Record<string, unknown>);
        } catch (err) {
          reject(err);
        }
      });
    });
    req.on('error', reject);
    req.on('timeout', () => {
      req.destroy();
      reject(new Error('cdp timeout'));
    });
  });
}

function withTimeout<T>(promise: Promise<T>, ms: number): Promise<T | undefined> {
  let timer: ReturnType<typeof setTimeout> | null = null;
  return Promise.race([
    promise.finally(() => {
      if (timer) clearTimeout(timer);
    }),
    new Promise<undefined>((resolve) => {
      timer = setTimeout(() => resolve(undefined), ms);
    }),
  ]);
}

export class SessionCdp {
  private nextId = 0;
  private readonly pending = new Map<number, PendingCall>();
  private readonly pages = new Map<string, TrackedPage>();
  private readonly sessionToTarget = new Map<string, string>();
  private readonly inFlightAttaches = new Set<Promise<void>>();
  private readonly eventListeners = new Set<EventListener>();
  private readonly pageAttachedListeners = new Set<PageAttachedListener>();
  private readonly pageDetachedListeners = new Set<PageDetachedListener>();
  private readonly targetCreatedListeners = new Set<TargetInfoListener>();
  private readonly targetChangedListeners = new Set<TargetInfoListener>();
  private readonly targetGuards = new Set<TargetGuard>();
  private readonly closeListeners = new Set<CloseListener>();
  closed = false;

  constructor(
    readonly sessionId: string,
    private readonly ws: WebSocket,
  ) {
    ws.on('message', (raw) => this.handleMessage(raw));
    ws.on('error', (err) => {
      console.warn(`[session-cdp] session=${this.sessionId}`, err.message);
      this.rejectAll(err);
    });
    ws.on('close', () => {
      this.markClosed();
    });
  }

  get open() {
    return !this.closed && this.ws.readyState === WebSocket.OPEN;
  }

  onEvent(fn: EventListener) {
    this.eventListeners.add(fn);
    return () => this.eventListeners.delete(fn);
  }

  onPageAttached(fn: PageAttachedListener) {
    this.pageAttachedListeners.add(fn);
    return () => this.pageAttachedListeners.delete(fn);
  }

  onPageDetached(fn: PageDetachedListener) {
    this.pageDetachedListeners.add(fn);
    return () => this.pageDetachedListeners.delete(fn);
  }

  onTargetCreated(fn: TargetInfoListener) {
    this.targetCreatedListeners.add(fn);
    return () => this.targetCreatedListeners.delete(fn);
  }

  onTargetChanged(fn: TargetInfoListener) {
    this.targetChangedListeners.add(fn);
    return () => this.targetChangedListeners.delete(fn);
  }

  /** Return true from a guard to intercept and skip attaching a target (e.g., intro page). */
  addTargetGuard(fn: TargetGuard) {
    this.targetGuards.add(fn);
    return () => this.targetGuards.delete(fn);
  }

  onClose(fn: CloseListener) {
    this.closeListeners.add(fn);
    return () => this.closeListeners.delete(fn);
  }

  send(method: string, params?: Record<string, unknown>, cdpSessionId?: string) {
    if (!this.open) return;
    this.nextId += 1;
    const body: Record<string, unknown> = { id: this.nextId, method };
    if (params) body.params = params;
    if (cdpSessionId) body.sessionId = cdpSessionId;
    this.ws.send(JSON.stringify(body));
  }

  call(
    method: string,
    params: Record<string, unknown> = {},
    cdpSessionId?: string,
    timeoutMs = 8000,
  ) {
    return new Promise<CdpMessage['result']>((resolve, reject) => {
      if (!this.open) {
        reject(new Error('cdp closed'));
        return;
      }
      this.nextId += 1;
      const id = this.nextId;
      const timer = setTimeout(() => {
        if (!this.pending.has(id)) return;
        this.pending.delete(id);
        reject(new Error(`cdp timeout ${method}`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      const body: Record<string, unknown> = { id, method, params };
      if (cdpSessionId) body.sessionId = cdpSessionId;
      this.ws.send(JSON.stringify(body));
    });
  }

  setAutoAttach(waitForDebuggerOnStart: boolean) {
    return this.call(
      'Target.setAutoAttach',
      { autoAttach: true, flatten: true, waitForDebuggerOnStart },
      undefined,
      4000,
    ).catch(() => undefined);
  }

  setDiscoverTargets(discover = true) {
    return this.call('Target.setDiscoverTargets', { discover }, undefined, 4000).catch(() => undefined);
  }

  closeTarget(targetId?: string) {
    if (!targetId) return;
    this.send('Target.closeTarget', { targetId });
  }

  listTrackedPages(): TrackedPage[] {
    return [...this.pages.values()];
  }

  getPage(targetId: string) {
    return this.pages.get(targetId);
  }

  listCdpSessions(): string[] {
    return [...this.sessionToTarget.keys()];
  }

  /** Attach a specific page target if not yet attached, returning its CDP sessionId. */
  async ensureTargetAttached(targetId: string, timeoutMs = 5000): Promise<string> {
    const existing = this.pages.get(targetId);
    if (existing?.primarySessionId) return existing.primarySessionId;
    const res = await this.call('Target.attachToTarget', { targetId, flatten: true }, undefined, timeoutMs);
    const sid = String(res?.sessionId || '');
    if (!sid) throw new Error(`Failed to attach target ${targetId}`);
    if (!this.pages.has(targetId)) {
      this.recordAttach(targetId, sid, '', '', 'page');
    }
    return this.pages.get(targetId)?.primarySessionId || sid;
  }

  /**
   * Discover all existing page targets, attach any unattached ones, and wait for
   * all pageAttached consumer hooks (such as WebAuthn arming) to settle.
   */
  async syncTargets(timeoutMs = 5000): Promise<void> {
    if (!this.open) return;
    let infos: TargetInfo[] = [];
    try {
      const res = await this.call('Target.getTargets', {}, undefined, Math.min(timeoutMs, 4000));
      infos = (res?.targetInfos || []) as TargetInfo[];
    } catch {
      return;
    }
    const attachTasks: Promise<unknown>[] = [];
    for (const info of infos) {
      if (this.guarded(info)) continue;
      if (!isPageTarget(info) || !info.targetId) continue;
      const existing = this.pages.get(info.targetId);
      if (existing) {
        if (info.url) existing.url = info.url;
        if (info.title) existing.title = info.title;
        continue;
      }
      attachTasks.push(
        this.call('Target.attachToTarget', { targetId: info.targetId, flatten: true }, undefined, Math.min(timeoutMs, 3000)).catch(
          () => undefined,
        ),
      );
    }
    if (attachTasks.length) {
      await withTimeout(Promise.allSettled(attachTasks), timeoutMs);
    }
    if (this.inFlightAttaches.size) {
      await withTimeout(Promise.allSettled([...this.inFlightAttaches]), timeoutMs);
    }
  }

  close() {
    this.markClosed();
    try {
      this.ws.close();
    } catch {
      /* ignore */
    }
  }

  private guarded(info?: TargetInfo) {
    if (!info) return false;
    for (const guard of this.targetGuards) {
      if (guard(info)) return true;
    }
    return false;
  }

  private recordAttach(targetId: string, cdpSessionId: string, url: string, title: string, type: string) {
    this.sessionToTarget.set(cdpSessionId, targetId);
    const existing = this.pages.get(targetId);
    if (existing) {
      existing.sessions.add(cdpSessionId);
      if (url) existing.url = url;
      if (title) existing.title = title;
      return existing;
    }
    const entry: TrackedPage = {
      targetId,
      type,
      url,
      title,
      primarySessionId: cdpSessionId,
      sessions: new Set([cdpSessionId]),
    };
    this.pages.set(targetId, entry);
    return entry;
  }

  private handleMessage(raw: WebSocket.RawData) {
    let msg: CdpMessage;
    try {
      msg = JSON.parse(String(raw)) as CdpMessage;
    } catch {
      return;
    }
    this.settle(msg);
    if (!msg.method) return;

    if (msg.method === 'Target.attachedToTarget') {
      const cdpSessionId = msg.params?.sessionId;
      const info = msg.params?.targetInfo;
      const resume = () => {
        if (cdpSessionId && msg.params?.waitingForDebugger) {
          this.send('Runtime.runIfWaitingForDebugger', {}, cdpSessionId);
        }
      };
      if (this.guarded(info) || !cdpSessionId || !isPageTarget(info) || !info?.targetId) {
        resume();
        return;
      }
      this.recordAttach(info.targetId, cdpSessionId, info.url || '', info.title || '', info.type || 'page');
      const ev: PageAttachedEvent = {
        targetId: info.targetId,
        cdpSessionId,
        url: info.url || '',
        title: info.title || '',
        type: info.type || 'page',
      };
      const task = Promise.allSettled([...this.pageAttachedListeners].map((fn) => Promise.resolve(fn(ev))))
        .then(() => undefined)
        .finally(() => {
          this.inFlightAttaches.delete(task);
          resume();
        });
      this.inFlightAttaches.add(task);
      return;
    }

    if (msg.method === 'Target.detachedFromTarget') {
      const cdpSessionId = msg.params?.sessionId;
      if (!cdpSessionId) return;
      const targetId = this.sessionToTarget.get(cdpSessionId);
      this.sessionToTarget.delete(cdpSessionId);
      if (targetId) {
        const page = this.pages.get(targetId);
        if (page) {
          page.sessions.delete(cdpSessionId);
          if (page.primarySessionId === cdpSessionId) {
            const next = [...page.sessions][0];
            if (next) page.primarySessionId = next;
          }
          if (!page.sessions.size) this.pages.delete(targetId);
        }
        for (const fn of this.pageDetachedListeners) fn(targetId, cdpSessionId);
      }
      return;
    }

    if (msg.method === 'Target.targetCreated') {
      const info = msg.params?.targetInfo;
      if (!info || this.guarded(info)) return;
      if (isPageTarget(info) && info.targetId) {
        const targetId = info.targetId;
        setTimeout(() => {
          if (this.open && !this.pages.has(targetId)) {
            this.send('Target.attachToTarget', { targetId, flatten: true });
          }
        }, 1000);
      }
      for (const fn of this.targetCreatedListeners) fn(info);
      return;
    }

    if (msg.method === 'Target.targetInfoChanged') {
      const info = msg.params?.targetInfo;
      if (!info || this.guarded(info)) return;
      if (isPageTarget(info) && info.targetId) {
        const page = this.pages.get(info.targetId);
        if (page) {
          if (info.url !== undefined) page.url = info.url;
          if (info.title !== undefined) page.title = info.title;
        }
      }
      for (const fn of this.targetChangedListeners) fn(info);
      return;
    }

    for (const fn of this.eventListeners) {
      fn(msg.method, (msg.params || {}) as Record<string, unknown>, msg.sessionId);
    }
  }

  private settle(msg: CdpMessage) {
    if (typeof msg.id !== 'number') return;
    const pending = this.pending.get(msg.id);
    if (!pending) return;
    this.pending.delete(msg.id);
    clearTimeout(pending.timer);
    if (msg.error) {
      pending.reject(new Error(msg.error.message || 'cdp error'));
      return;
    }
    pending.resolve(msg.result);
  }

  private rejectAll(err: Error) {
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timer);
      pending.reject(err);
    }
    this.pending.clear();
  }

  private markClosed() {
    if (this.closed) return;
    this.closed = true;
    this.rejectAll(new Error('cdp closed'));
    this.pages.clear();
    this.sessionToTarget.clear();
    if (brokers.get(this.sessionId) === this) brokers.delete(this.sessionId);
    for (const fn of this.closeListeners) fn();
  }
}

const brokers = new Map<string, SessionCdp>();
const connecting = new Map<string, Promise<SessionCdp | null>>();
const generations = new Map<string, number>();

function currentGeneration(sessionId: string) {
  return generations.get(sessionId) ?? 0;
}

function openWebSocket(sessionId: string, url: string, gen: number) {
  return new Promise<SessionCdp | null>((resolve, reject) => {
    const ws = new WebSocket(url);
    const broker = new SessionCdp(sessionId, ws);
    let settled = false;
    ws.once('open', () => {
      if (settled) return;
      settled = true;
      if (currentGeneration(sessionId) !== gen) {
        broker.close();
        resolve(null);
        return;
      }
      brokers.set(sessionId, broker);
      resolve(broker);
    });
    ws.once('error', (err) => {
      if (settled) return;
      settled = true;
      broker.close();
      reject(err);
    });
  });
}

export function getSessionCdp(sessionId: string): SessionCdp | null {
  const broker = brokers.get(sessionId);
  return broker && broker.open ? broker : null;
}

export function hasSessionCdp(sessionId: string): boolean {
  return Boolean(getSessionCdp(sessionId));
}

export function stopSessionCdp(sessionId: string) {
  generations.set(sessionId, currentGeneration(sessionId) + 1);
  const broker = brokers.get(sessionId);
  if (broker) {
    brokers.delete(sessionId);
    broker.close();
  }
}

/** Single-flight connect to the session's local Chromium browser CDP WebSocket. */
export function ensureSessionCdp(
  sessionId: string,
  cdpPort: number | null,
  opts: { timeoutMs?: number } = {},
): Promise<SessionCdp | null> {
  const existing = getSessionCdp(sessionId);
  if (existing) return Promise.resolve(existing);
  if (!cdpPort) return Promise.resolve(null);
  const inflight = connecting.get(sessionId);
  if (inflight) return inflight;

  const gen = currentGeneration(sessionId);
  const task = (async (): Promise<SessionCdp | null> => {
    const deadline = Date.now() + (opts.timeoutMs ?? 15_000);
    let wsUrl = '';
    while (Date.now() < deadline) {
      if (currentGeneration(sessionId) !== gen) return null;
      try {
        const version = await getJson(`http://127.0.0.1:${cdpPort}/json/version`);
        wsUrl = String(version.webSocketDebuggerUrl || '');
        if (wsUrl) break;
      } catch {
        /* Chrome is still binding the debug port */
      }
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    if (!wsUrl || currentGeneration(sessionId) !== gen) {
      if (!wsUrl) console.warn(`[session-cdp] session=${sessionId} no CDP`);
      return null;
    }
    try {
      return await openWebSocket(sessionId, wsUrl, gen);
    } catch (err) {
      console.warn(`[session-cdp] session=${sessionId} open failed:`, err instanceof Error ? err.message : err);
      return null;
    }
  })().finally(() => {
    if (connecting.get(sessionId) === task) connecting.delete(sessionId);
  });

  connecting.set(sessionId, task);
  return task;
}
