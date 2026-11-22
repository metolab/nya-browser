import { EventEmitter } from 'events';
import { describe, expect, it, vi } from 'vitest';
import type { WebSocket } from 'ws';
import {
  cdpClientCount,
  kickAllCdpClients,
  kickCdpClient,
  listCdpClients,
  pruneIdleCdpClients,
  registerCdpClient,
} from './windows.js';

function fakeWs() {
  const ee = new EventEmitter() as EventEmitter & {
    close: ReturnType<typeof vi.fn>;
    terminate: ReturnType<typeof vi.fn>;
  };
  ee.close = vi.fn(() => {
    ee.emit('close');
  });
  ee.terminate = vi.fn(() => {
    ee.emit('close');
  });
  return ee as unknown as WebSocket & { close: ReturnType<typeof vi.fn> };
}

describe('CDP client registry', () => {
  it('tracks metadata, enforces actor scoping, and kicks clients', () => {
    const sid = 'test-cdp-reg-1';
    const ws1 = fakeWs();
    const ws2 = fakeWs();
    const r1 = registerCdpClient(sid, ws1, {
      actorUsername: 'alice',
      apiKeyId: 'k1',
      ip: '1.2.3.4',
      target: 'browser',
    });
    const r2 = registerCdpClient(sid, ws2, {
      actorUsername: 'bob',
      apiKeyId: 'k2',
      ip: '5.6.7.8',
      target: 'page/T1',
    });

    expect(cdpClientCount(sid)).toBe(2);
    expect(listCdpClients(sid)).toHaveLength(2);
    expect(listCdpClients(sid, { actorUsername: 'alice' }).map((c) => c.id)).toEqual([r1.id]);

    // Non-owner cannot kick another user's client
    expect(kickCdpClient(sid, r2.id, { actorUsername: 'alice' })).toBe(false);
    expect(cdpClientCount(sid)).toBe(2);

    // Owner can kick own client
    expect(kickCdpClient(sid, r1.id, { actorUsername: 'alice' })).toBe(true);
    expect(ws1.close).toHaveBeenCalledWith(4003, 'kicked');
    expect(cdpClientCount(sid)).toBe(1);

    // Admin kickAll drops remaining
    expect(kickAllCdpClients(sid)).toBe(1);
    expect(ws2.close).toHaveBeenCalledWith(4003, 'kicked');
    expect(cdpClientCount(sid)).toBe(0);
  });

  it('prunes only idle clients whose activity exceeded timeout', async () => {
    const sid = 'test-cdp-reg-2';
    const wsIdle = fakeWs();
    const wsActive = fakeWs();
    registerCdpClient(sid, wsIdle, {
      actorUsername: 'alice',
      apiKeyId: null,
      ip: '127.0.0.1',
      target: 'browser',
    });
    const active = registerCdpClient(sid, wsActive, {
      actorUsername: 'alice',
      apiKeyId: null,
      ip: '127.0.0.1',
      target: 'browser',
    });

    await new Promise((r) => setTimeout(r, 30));
    active.touch();
    const pruned = pruneIdleCdpClients(20);
    expect(pruned).toBe(1);
    expect(wsIdle.close).toHaveBeenCalledWith(4003, 'cdp_idle_timeout');
    expect(wsActive.close).not.toHaveBeenCalled();

    kickAllCdpClients(sid);
    expect(cdpClientCount(sid)).toBe(0);
  });
});
