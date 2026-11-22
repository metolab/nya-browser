// Keep every attached page active while running and wire session-level
// CDP consumers (WebAuthn, asset cache, geolocation, Tampermonkey) onto SessionCdp.
import { geoHasCoordinates } from '@nya/shared';
import { getSession } from '../store.js';
import { TAMPERMONKEY_ID, isTampermonkeyIntroUrl, resolveTampermonkeyDir } from './tampermonkey.js';
import {
  webauthnAttachBrowser,
  webauthnDetachBrowser,
  webauthnWantsPause,
  type SessionWebAuthn,
} from './webauthn.js';
import { attachSessionAssetCache, type SessionAssetCacheHook } from './assetCache/cdpHook.js';
import {
  ensureSessionCdp,
  getSessionCdp,
  hasSessionCdp,
  isPageTarget,
  stopSessionCdp,
  type SessionCdp,
  type TargetInfo,
} from './sessionCdp.js';

type LifecycleAttachment = {
  cdp: SessionCdp;
  webauthn: SessionWebAuthn;
  assetCache: SessionAssetCacheHook | null;
  unsubs: (() => void)[];
  tampermonkeyTimer: ReturnType<typeof setTimeout> | null;
};

const attachments = new Map<string, LifecycleAttachment>();
const starting = new Map<string, Promise<void>>();

function originFromUrl(url?: string) {
  try {
    const parsed = new URL(String(url || ''));
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') return parsed.origin;
  } catch {
    /* ignore */
  }
  return '';
}

function applyGeolocation(
  cdp: SessionCdp,
  cdpSessionId: string,
  nyaSessionId: string,
  pageUrl?: string,
) {
  let geo;
  try {
    geo = getSession(nyaSessionId)?.fingerprint?.geo;
  } catch {
    return;
  }
  if (!geo) return;
  const origin = originFromUrl(pageUrl);
  if (geo.permission === 'block') {
    cdp.send('Emulation.clearGeolocationOverride', undefined, cdpSessionId);
    if (origin) {
      cdp.send('Browser.setPermission', {
        permission: { name: 'geolocation' },
        setting: 'denied',
        origin,
      });
    }
    return;
  }
  if (geoHasCoordinates(geo)) {
    cdp.send(
      'Emulation.setGeolocationOverride',
      {
        latitude: geo.latitude,
        longitude: geo.longitude,
        accuracy: geo.accuracy || 100,
      },
      cdpSessionId,
    );
  }
  if (geo.permission === 'allow' && geoHasCoordinates(geo) && origin) {
    // Not Browser.grantPermissions: that denies every other permission of the origin.
    cdp.send('Browser.setPermission', {
      permission: { name: 'geolocation' },
      setting: 'granted',
      origin,
    });
  }
}

function activateSession(
  cdp: SessionCdp,
  cdpSessionId: string,
  nyaSessionId: string,
  pageUrl?: string,
) {
  cdp.send('Page.setWebLifecycleState', { state: 'active' }, cdpSessionId);
  cdp.send('Emulation.setIdleOverride', { isUserActive: true, isScreenUnlocked: true }, cdpSessionId);
  applyGeolocation(cdp, cdpSessionId, nyaSessionId, pageUrl);
}

async function enableTampermonkeyUserScripts(cdp: SessionCdp) {
  if (!resolveTampermonkeyDir() || !cdp.open) return;
  const created = await cdp.call('Target.createTarget', {
    url: `chrome://extensions/?id=${TAMPERMONKEY_ID}`,
  });
  const targetId = String(created?.targetId || '');
  if (!targetId) throw new Error('no extensions target');
  try {
    const attachedTarget = await cdp.call('Target.attachToTarget', {
      targetId,
      flatten: true,
    });
    const sessionId = String(attachedTarget?.sessionId || '');
    if (!sessionId) throw new Error('no extensions session');
    const evaluated = await cdp.call(
      'Runtime.evaluate',
      {
        expression: `(() => new Promise((resolve) => {
          const deadline = Date.now() + 5000;
          const tick = async () => {
            const api = globalThis.chrome && globalThis.chrome.developerPrivate;
            if (api && api.updateExtensionConfiguration) {
              try {
                await api.updateProfileConfiguration({ inDeveloperMode: true });
                await api.updateExtensionConfiguration({
                  extensionId: ${JSON.stringify(TAMPERMONKEY_ID)},
                  userScriptsAccess: true,
                  pinnedToToolbar: true,
                });
                resolve('ok');
              } catch (err) {
                resolve(String(err && err.message ? err.message : err));
              }
              return;
            }
            if (Date.now() > deadline) {
              resolve('no-api');
              return;
            }
            setTimeout(tick, 100);
          };
          tick();
        }))()`,
        awaitPromise: true,
        returnByValue: true,
      },
      sessionId,
      8000,
    );
    const value = (evaluated?.result as { value?: unknown } | undefined)?.value;
    if (value !== 'ok') {
      throw new Error(String(value || 'enable failed'));
    }
  } finally {
    try {
      await cdp.call('Target.closeTarget', { targetId }, undefined, 3000);
    } catch {
      cdp.closeTarget(targetId);
    }
  }
}

function attachConsumers(sessionId: string, cdp: SessionCdp): LifecycleAttachment {
  const existing = attachments.get(sessionId);
  if (existing && existing.cdp === cdp) return existing;
  detachConsumers(sessionId);

  const webauthn = webauthnAttachBrowser(sessionId, {
    call: (method, params, cdpSessionId, timeoutMs) => cdp.call(method, params, cdpSessionId, timeoutMs),
  });
  const assetCache = attachSessionAssetCache(sessionId, {
    send: (method, params) => cdp.send(method, params),
    call: (method, params, timeoutMs) => cdp.call(method, params || {}, undefined, timeoutMs),
  });

  const unsubs: (() => void)[] = [];
  unsubs.push(
    cdp.addTargetGuard((info: TargetInfo) => {
      if (!isTampermonkeyIntroUrl(info.url)) return false;
      cdp.closeTarget(info.targetId);
      return true;
    }),
  );
  unsubs.push(
    cdp.onEvent((method, params, cdpSessionId) => {
      if (!cdpSessionId && method.startsWith('Fetch.')) {
        assetCache.onEvent(method, params);
        return;
      }
      if (cdpSessionId && method.startsWith('WebAuthn.')) {
        webauthn.event(cdpSessionId, method, params);
      }
    }),
  );
  unsubs.push(
    cdp.onPageAttached(async (ev) => {
      activateSession(cdp, ev.cdpSessionId, sessionId, ev.url);
      await webauthn.pageAttached(ev.targetId, ev.cdpSessionId, ev.url);
    }),
  );
  unsubs.push(
    cdp.onPageDetached((_targetId, cdpSessionId) => {
      webauthn.detached(cdpSessionId);
    }),
  );
  unsubs.push(
    cdp.onTargetChanged((info) => {
      if (!isPageTarget(info)) return;
      if (info.targetId) webauthn.urlChanged(info.targetId, info.url || '');
      for (const cdpSession of cdp.listCdpSessions()) {
        applyGeolocation(cdp, cdpSession, sessionId, info.url);
      }
    }),
  );

  const tampermonkeyTimer = setTimeout(() => {
    void enableTampermonkeyUserScripts(cdp).catch((err) => {
      console.warn(`[chrome-lifecycle] session=${sessionId} tampermonkey:`, err instanceof Error ? err.message : err);
    });
  }, 1500);

  const attachment: LifecycleAttachment = {
    cdp,
    webauthn,
    assetCache,
    unsubs,
    tampermonkeyTimer,
  };
  attachments.set(sessionId, attachment);

  unsubs.push(
    cdp.onClose(() => {
      if (attachments.get(sessionId) === attachment) {
        cleanupAttachment(sessionId, attachment);
      }
    }),
  );

  return attachment;
}

function cleanupAttachment(sessionId: string, attachment: LifecycleAttachment) {
  if (attachment.tampermonkeyTimer) {
    clearTimeout(attachment.tampermonkeyTimer);
    attachment.tampermonkeyTimer = null;
  }
  for (const unsub of attachment.unsubs) unsub();
  attachment.unsubs = [];
  attachment.assetCache?.detach();
  attachment.assetCache = null;
  webauthnDetachBrowser(sessionId, attachment.webauthn);
  if (attachments.get(sessionId) === attachment) attachments.delete(sessionId);
}

function detachConsumers(sessionId: string) {
  const existing = attachments.get(sessionId);
  if (existing) cleanupAttachment(sessionId, existing);
}

/** Re-read whether new tabs should wait for the authenticator and sync any missed targets. */
export async function refreshChromeLifecycleAutoAttach(sessionId: string) {
  const cdp = getSessionCdp(sessionId);
  if (!cdp) return;
  await cdp.setAutoAttach(webauthnWantsPause(sessionId));
  await cdp.syncTargets();
}

export function stopChromeLifecycle(sessionId: string) {
  detachConsumers(sessionId);
  stopSessionCdp(sessionId);
}

export function hasChromeLifecycle(sessionId: string) {
  const att = attachments.get(sessionId);
  return Boolean(att && att.cdp.open && hasSessionCdp(sessionId));
}

export async function startChromeLifecycle(sessionId: string, cdpPort: number | null) {
  if (hasChromeLifecycle(sessionId)) return;
  if (!cdpPort) return;
  const inflight = starting.get(sessionId);
  if (inflight) return inflight;

  const task = (async () => {
    const cdp = await ensureSessionCdp(sessionId, cdpPort);
    if (!cdp) return;
    attachConsumers(sessionId, cdp);
    await cdp.setAutoAttach(webauthnWantsPause(sessionId));
    await cdp.setDiscoverTargets(true);
    await cdp.syncTargets();
  })().finally(() => {
    if (starting.get(sessionId) === task) starting.delete(sessionId);
  });

  starting.set(sessionId, task);
  await task;
}
