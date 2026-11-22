from __future__ import annotations

import asyncio
import importlib.metadata
import json
from pathlib import Path
from typing import Any, Callable, Dict, List

import httpx
import pytest
from websockets.exceptions import InvalidStatus
from websockets.http11 import Headers as WsHeaders
from websockets.http11 import Request as WsRequest
from websockets.http11 import Response as WsResponse

import nya as nya_pkg
from nya import (
    AsyncNya,
    CdpClientLimitError,
    CdpEndpoint,
    ConflictError,
    NotFoundError,
    Nya,
    NyaError,
    NyaTimeoutError,
    Passkey,
    PasskeyEvent,
    PasskeyWaitResult,
    ProxyTargetResult,
    ProxyTestResult,
    Record,
    RuntimeInfo,
    WebAuthnStatus,
)
from nya._playwright import AsyncBrowserSession, BrowserSession
from nya._transport import resolve_config
from nya.cdp import CdpClient
from nya.cli import _mask_notepad, build_parser
from nya.forward import CdpForwarder


def _make_sync_client(handler: Callable[[httpx.Request], httpx.Response], **kw: Any) -> Nya:
    client = Nya("https://nya.test", "nya_secret_key", **kw)
    client._transport.http = httpx.Client(
        base_url="https://nya.test/api",
        headers=client._transport.auth_headers,
        transport=httpx.MockTransport(handler),
    )
    return client


def _make_async_client(handler: Callable[[httpx.Request], httpx.Response], **kw: Any) -> AsyncNya:
    client = AsyncNya("https://nya.test", "nya_secret_key", **kw)
    client._transport.http = httpx.AsyncClient(
        base_url="https://nya.test/api",
        headers=client._transport.auth_headers,
        transport=httpx.MockTransport(handler),
    )
    return client


def test_record_ergonomics_and_list_wrapping() -> None:
    r = Record(
        {
            "proxyId": "p1",
            "customProxy": None,
            "runtime": {
                "running": True,
                "windows": [{"id": "main", "vncConnections": 2}],
            },
        }
    )
    assert r.get("proxy_id") == "p1"
    assert r.get("custom_proxy") is None
    assert r.get("missing_key", "fallback") == "fallback"
    assert "proxy_id" in r
    assert r.runtime.windows[0].vnc_connections == 2


def test_session_typed_properties_and_proxy_summary() -> None:
    session_payload = {
        "id": "s1",
        "name": "shop-01",
        "description": "",
        "groupId": None,
        "proxyId": None,
        "customProxy": None,
        "proxy": {"type": "none", "host": "", "port": None, "username": "", "password": ""},
        "proxySummary": {
            "kind": "saved",
            "id": "p1",
            "name": "us-1",
            "type": "socks5",
            "host": "1.2.3.4",
            "port": 1080,
            "username": "u",
            "viaProxyId": None,
            "lastTestAt": None,
            "lastTest": {"ok": True, "exitIp": "1.2.3.4", "loc": "US"},
        },
        "homeUrl": "",
        "idleTimeoutMinutes": 30,
        "runtime": {"running": False, "cdpClients": 0, "windows": []},
    }

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/sessions/s1"
        return httpx.Response(200, json={"session": session_payload})

    with _make_sync_client(handler) as nya:
        s = nya.sessions.get("s1")
        assert s.proxy_id is None
        assert s.custom_proxy is None
        assert s.notepad is None
        assert s.passkey_count is None
        assert s.running is False
        assert s.proxy_summary.kind == "saved"
        assert s.proxy_summary.name == "us-1"
        assert s.proxy_summary.last_test.exit_ip == "1.2.3.4"
        assert "password" not in s.proxy_summary


def test_resolve_by_id_name_and_conflict() -> None:
    calls: List[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.method} {req.url.path}?{req.url.query.decode()}")
        if req.url.path == "/api/sessions/dup":
            return httpx.Response(404, json={"error": "Not found"})
        if req.url.path == "/api/sessions" and req.url.params.get("name") == "dup":
            return httpx.Response(200, json={"sessions": [{"id": "a", "name": "dup"}, {"id": "b", "name": "dup"}]})
        if req.url.path == "/api/sessions/only":
            return httpx.Response(404, json={"error": "Not found"})
        if req.url.path == "/api/sessions" and req.url.params.get("name") == "only":
            return httpx.Response(200, json={"sessions": [{"id": "s9", "name": "only"}]})
        return httpx.Response(404, json={"error": "Not found"})

    with _make_sync_client(handler) as nya:
        s = nya.sessions.resolve("only")
        assert s.id == "s9"
        with pytest.raises(ConflictError):
            nya.sessions.resolve("dup")
        with pytest.raises(NotFoundError):
            nya.sessions.resolve("missing")


def test_idempotent_get_retries_and_post_does_not() -> None:
    counts = {"get": 0, "post": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            counts["get"] += 1
            if counts["get"] < 3:
                return httpx.Response(503, json={"error": "temporary"})
            return httpx.Response(200, json={"sessions": []})
        counts["post"] += 1
        return httpx.Response(503, json={"error": "temporary"})

    with _make_sync_client(handler, max_retries=2) as nya:
        assert nya.sessions.list() == []
        assert counts["get"] == 3
        with pytest.raises(Exception):
            nya.sessions.stop("s1")
        assert counts["post"] == 1


def test_diagnostics_proxy_test_restart_and_passkey_events(tmp_path: Path) -> None:
    seen: List[Dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else None
        seen.append({"method": req.method, "path": req.url.path, "params": dict(req.url.params), "body": body})
        if req.url.path == "/api/sessions/s1":
            return httpx.Response(200, json={"session": {"id": "s1", "name": "n1", "runtime": {"running": True}}})
        if req.url.path == "/api/sessions/s1/tabs":
            return httpx.Response(200, json={"tabs": [{"targetId": "T1", "type": "page", "title": "Hi", "url": "https://a.test", "active": True}]})
        if req.url.path == "/api/sessions/s1/screenshot":
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nfake", headers={"Content-Type": "image/png", "X-Nya-Target-Id": "T1"})
        if req.url.path == "/api/sessions/s1/page-summary":
            return httpx.Response(200, json={"summary": {"targetId": "T1", "url": "https://a.test", "title": "Hi", "readyState": "complete", "viewport": {"width": 1280, "height": 720}, "text": "hello", "textTruncated": False, "elements": []}})
        if req.url.path == "/api/sessions/s1/cdp/clients":
            if req.method == "GET":
                return httpx.Response(200, json={"clients": [{"id": "c1", "actorUsername": "admin", "apiKeyId": "k1", "ip": "127.0.0.1", "target": "browser", "connectedAt": "2026-01-01T00:00:00Z", "lastActivityAt": "2026-01-01T00:00:00Z"}]})
            return httpx.Response(200, json={"ok": True, "kicked": 1})
        if req.url.path == "/api/sessions/s1/proxy/test":
            return httpx.Response(200, json={"result": {"ok": True, "exitIp": "1.1.1.1", "loc": "US"}, "target": {"url": "https://example.com", "ok": True, "status": 200, "latencyMs": 42, "finalUrl": "https://example.com/", "error": None}})
        if req.url.path == "/api/sessions/s1/restart":
            return httpx.Response(200, json={"runtime": {"running": True, "cdpClients": 0, "windows": []}})
        if req.url.path == "/api/sessions/s1/passkeys/events":
            return httpx.Response(200, json={"events": [{"seq": 5, "sessionId": "s1", "at": "2026-01-01T00:00:00Z", "kind": "added", "passkeyId": "pk1", "rpId": "example.com", "credentialId": "abc", "signCount": 0, "url": "https://example.com/login", "origin": "https://example.com", "actor": "browser"}]})
        if req.url.path == "/api/sessions/s1/cdp":
            return httpx.Response(429, json={"error": "Too many CDP clients", "code": "CDP_CLIENT_LIMIT"})
        return httpx.Response(404, json={"error": "Not found"})

    with _make_sync_client(handler) as nya:
        s = nya.sessions.get("s1")
        tabs = s.tabs()
        assert len(tabs) == 1 and tabs[0].target_id == "T1" and tabs[0].active is True

        shot_path = tmp_path / "out.png"
        raw = s.screenshot(save_to=shot_path)
        assert raw.startswith(b"\x89PNG") and shot_path.read_bytes() == raw

        summary = s.page_summary(max_text=100)
        assert summary.title == "Hi" and summary.text == "hello"

        clients = s.cdp_clients()
        assert len(clients) == 1 and clients[0].id == "c1"
        assert s.kick_all_cdp_clients() == 1

        test_res = s.test_proxy(timeout_ms=5000, target_url="https://example.com")
        assert test_res.ok is True and test_res.target.status == 200

        rt = s.restart()
        assert isinstance(rt, RuntimeInfo) and rt.running is True and s.running is True

        evs = s.passkeys.events(kind="added", rp_id="example.com", order="desc")
        assert len(evs) == 1 and evs[0].origin == "https://example.com"
        ev_req = [x for x in seen if x["path"].endswith("/passkeys/events")][0]
        assert ev_req["params"]["kind"] == "added"
        assert ev_req["params"]["rpId"] == "example.com"
        assert ev_req["params"]["order"] == "desc"

        with pytest.raises(CdpClientLimitError):
            s.cdp()


def test_async_download_does_not_open_file_before_await(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/sessions/s1":
            return httpx.Response(200, json={"session": {"id": "s1", "name": "n1", "runtime": {"running": True}}})
        if req.url.path == "/api/sessions/s1/files/download":
            return httpx.Response(200, content=b"hello-async")
        return httpx.Response(404, json={"error": "Not found"})

    async def run() -> None:
        async with _make_async_client(handler) as nya:
            s = await nya.sessions.get("s1")
            dest = tmp_path / "dl.txt"
            coro = s.files.download("dl.txt", dest)
            assert not dest.exists()
            saved = await coro
            assert saved == dest
            assert dest.read_bytes() == b"hello-async"

    asyncio.run(run())


def test_env_file_config_and_cli_parser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NYA_BASE_URL", raising=False)
    monkeypatch.delenv("NYA_API_KEY", raising=False)
    env_path = tmp_path / "nya.env"
    env_path.write_text('NYA_BASE_URL="https://from-file.test/"\nNYA_API_KEY=nya_file_key\n', encoding="utf-8")

    base, key = resolve_config(None, None, env_file=env_path)
    assert base == "https://from-file.test"
    assert key == "nya_file_key"

    parser = build_parser()
    assert parser.prog == "nya-browser"
    parsed = parser.parse_args(["screenshot", "shop-01", "-o", "a.png", "--source", "x11"])
    assert parsed.command == "screenshot" and parsed.source == "x11" and parsed.output == "a.png"
    assert _mask_notepad("user: alice\npassword: s3cr3t\ntoken=abc123") == "user: alice\npassword: ***\ntoken=***"


def test_version_matches_package_metadata() -> None:
    assert importlib.metadata.version("nya-browser") == nya_pkg.__version__


def test_browser_session_preserves_body_exception_and_passes_url(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_urls: List[Any] = []
    stopped: List[bool] = []

    class FakeBrowser:
        contexts = ["ctx-1"]

        def close(self) -> None:
            raise RuntimeError("socket already closed")

    class FakeChromium:
        def connect_over_cdp(self, ws_url: str, headers: Dict[str, str], timeout: float) -> FakeBrowser:
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

        def stop(self) -> None:
            stopped.append(True)
            raise RuntimeError("stop failed too")

    class FakeManager:
        def start(self) -> FakePlaywright:
            return FakePlaywright()

    class FakeSession:
        def ensure_running(self, url: Any = None, timeout: float = 90.0) -> CdpEndpoint:
            seen_urls.append(url)
            return CdpEndpoint(session_id="s1", ws_url="ws://x", http_url="http://x", headers={})

    monkeypatch.setattr("nya._playwright.load_driver", lambda driver, is_async: FakeManager)

    with pytest.raises(ValueError, match="business failure"):
        with BrowserSession(FakeSession(), driver="auto", timeout=10.0, url="https://init.test") as ctx:  # type: ignore[arg-type]
            assert ctx == "ctx-1"
            raise ValueError("business failure")

    assert seen_urls == ["https://init.test"]
    assert stopped == [True]


def test_async_browser_session_preserves_body_exception_and_passes_url(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_urls: List[Any] = []
    stopped: List[bool] = []

    class FakeAsyncBrowser:
        contexts = ["async-ctx"]

        async def close(self) -> None:
            raise RuntimeError("remote kicked")

    class FakeAsyncChromium:
        async def connect_over_cdp(self, ws_url: str, headers: Dict[str, str], timeout: float) -> FakeAsyncBrowser:
            return FakeAsyncBrowser()

    class FakeAsyncPlaywright:
        chromium = FakeAsyncChromium()

        async def stop(self) -> None:
            stopped.append(True)
            raise RuntimeError("async stop failed")

    class FakeAsyncManager:
        async def start(self) -> FakeAsyncPlaywright:
            return FakeAsyncPlaywright()

    class FakeAsyncSession:
        async def ensure_running(self, url: Any = None, timeout: float = 90.0) -> CdpEndpoint:
            seen_urls.append(url)
            return CdpEndpoint(session_id="s1", ws_url="ws://x", http_url="http://x", headers={})

    monkeypatch.setattr("nya._playwright.load_driver", lambda driver, is_async: FakeAsyncManager)

    async def run() -> None:
        with pytest.raises(ValueError, match="async business failure"):
            async with AsyncBrowserSession(FakeAsyncSession(), driver="auto", timeout=10.0, url="https://async.test") as ctx:  # type: ignore[arg-type]
                assert ctx == "async-ctx"
                raise ValueError("async business failure")

    asyncio.run(run())
    assert seen_urls == ["https://async.test"]
    assert stopped == [True]


def test_passkey_wait_typed_result_and_no_retry_timeout() -> None:
    wait_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal wait_calls
        if req.url.path == "/api/sessions/s1":
            return httpx.Response(200, json={"session": {"id": "s1", "name": "n1"}})
        if req.url.path == "/api/sessions/s1/passkeys/cursor":
            return httpx.Response(200, json={"cursor": 10})
        if req.url.path == "/api/sessions/s1/passkeys/wait":
            wait_calls += 1
            if req.url.params.get("rpId") == "ok.test":
                return httpx.Response(
                    200,
                    json={
                        "timedOut": False,
                        "cursor": 11,
                        "event": {"seq": 11, "sessionId": "s1", "kind": "added", "rpId": "ok.test", "credentialId": "c1"},
                        "passkey": {"id": "pk1", "sessionId": "s1", "rpId": "ok.test", "credentialId": "c1", "signCount": 1},
                    },
                )
            return httpx.Response(503, json={"error": "gateway busy"})
        return httpx.Response(404, json={"error": "Not found"})

    with _make_sync_client(handler, max_retries=2) as nya:
        s = nya.sessions.get("s1")
        res = s.passkeys.wait("added", rp_id="ok.test", after=10, timeout=5)
        assert isinstance(res, PasskeyWaitResult)
        assert isinstance(res.event, PasskeyEvent) and res.event.seq == 11
        assert isinstance(res.passkey, Passkey) and res.passkey.id == "pk1"
        assert res.cursor == 11 and res.timed_out is False

        wait_calls = 0
        with pytest.raises(NyaTimeoutError) as exc_info:
            s.passkeys.wait("added", rp_id="fail.test", after=10, timeout=0)
        assert isinstance(exc_info.value, TimeoutError)
        assert isinstance(exc_info.value, NyaError)
        assert wait_calls == 1


def test_typed_models_proxy_test_and_webauthn_status() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/sessions/s1":
            return httpx.Response(
                200,
                json={
                    "session": {
                        "id": "s1",
                        "name": "n1",
                        "proxySummary": {
                            "kind": "saved",
                            "id": "p1",
                            "name": "us",
                            "type": "socks5",
                            "host": "1.2.3.4",
                            "port": 1080,
                            "lastTest": {"ok": True, "exitIp": "1.2.3.4", "loc": "US", "latencyMs": 33},
                        },
                    }
                },
            )
        if req.url.path == "/api/sessions/s1/proxy/test":
            return httpx.Response(
                200,
                json={
                    "result": {"ok": True, "exitIp": "9.9.9.9", "loc": "JP", "colo": "NRT", "region": "APAC", "latencyMs": 50, "error": None},
                    "target": {"url": "https://example.com", "ok": True, "status": 200, "latencyMs": 80, "finalUrl": "https://example.com/", "error": None},
                },
            )
        if req.url.path == "/api/sessions/s1/webauthn":
            return httpx.Response(
                200,
                json={
                    "webauthn": {"enabled": True, "provider": "google", "options": {"protocol": "ctap2", "hasResidentKey": True}},
                    "runtime": {"attached": True, "tabs": 2, "armedTabs": 2},
                    "restarted": False,
                },
            )
        return httpx.Response(404, json={"error": "Not found"})

    with _make_sync_client(handler) as nya:
        s = nya.sessions.get("s1")
        assert isinstance(s.proxy_summary.last_test, ProxyTestResult)
        assert s.proxy_summary.last_test.latency_ms == 33

        pt = s.test_proxy(target_url="https://example.com")
        assert isinstance(pt, ProxyTestResult)
        assert pt.ok is True and pt.exit_ip == "9.9.9.9" and pt.loc == "JP" and pt.latency_ms == 50
        assert isinstance(pt.target, ProxyTargetResult)
        assert pt.target.status == 200 and pt.target.final_url == "https://example.com/"

        wb = s.webauthn.get()
        assert isinstance(wb, WebAuthnStatus)
        assert wb.enabled is True
        assert wb.provider == "google"
        assert wb.options.protocol == "ctap2"
        assert wb.attached is True and wb.tabs == 2 and wb.armed_tabs == 2
        # Backward-compatible nested Record access still works.
        assert wb.webauthn.enabled is True
        assert wb.get("runtime").get("armed_tabs") == 2


def test_session_create_update_explicit_signature_and_null_clearing() -> None:
    bodies: List[Dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else {}
        bodies.append({"method": req.method, "path": req.url.path, "body": body})
        return httpx.Response(200, json={"session": {"id": "s1", "name": body.get("name", "n1")}})

    with _make_sync_client(handler) as nya:
        s = nya.sessions.create(
            "demo",
            group_id="g1",
            os="linux",
            idle_timeout_minutes=0,
            home_url="https://example.com",
        )
        assert bodies[-1]["body"] == {
            "name": "demo",
            "groupId": "g1",
            "os": "linux",
            "idleTimeoutMinutes": 0,
            "homeUrl": "https://example.com",
        }
        s.update(group_id=None, proxy_id=None, description="cleared")
        assert bodies[-1]["body"] == {
            "groupId": None,
            "proxyId": None,
            "description": "cleared",
        }


def test_export_streaming_atomic_rename_and_cleanup_on_error(tmp_path: Path) -> None:
    fail_mode = {"fail": False}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/sessions/s1":
            return httpx.Response(200, json={"session": {"id": "s1", "name": "n1"}})
        if req.url.path == "/api/sessions/s1/export":
            if fail_mode["fail"]:
                return httpx.Response(500, json={"error": "export boom"})
            return httpx.Response(
                200,
                content=b"ARCHIVE-BYTES",
                headers={"Content-Disposition": 'attachment; filename="s1-backup.tar.zst"'},
            )
        if req.url.path == "/api/sessions/import":
            assert b"ARCHIVE-BYTES" in req.content
            return httpx.Response(201, json={"session": {"id": "s2", "name": "restored"}})
        return httpx.Response(404, json={"error": "Not found"})

    with _make_sync_client(handler) as nya:
        s = nya.sessions.get("s1")
        out_dir = tmp_path / "backups"
        out_dir.mkdir()
        saved = s.export(out_dir)
        assert saved == out_dir / "s1-backup.tar.zst"
        assert saved.read_bytes() == b"ARCHIVE-BYTES"
        assert [p.name for p in out_dir.iterdir()] == ["s1-backup.tar.zst"]

        restored = nya.sessions.import_(saved)
        assert restored.id == "s2"

        fail_mode["fail"] = True
        fail_dir = tmp_path / "failed"
        fail_dir.mkdir()
        with pytest.raises(NyaError):
            s.export(fail_dir)
        assert list(fail_dir.iterdir()) == []


def test_cdp_client_429_translation_and_close_awaits_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_connect_429(*args: Any, **kwargs: Any) -> Any:
        resp = WsResponse(
            429,
            "Too Many Requests",
            WsHeaders(),
            b'{"error":"Too many CDP clients for this session","code":"CDP_CLIENT_LIMIT"}',
        )
        raise InvalidStatus(resp)

    monkeypatch.setattr("nya.cdp.connect", fake_connect_429)
    ep = CdpEndpoint(session_id="s1", ws_url="ws://nya.test/ws/cdp/s1", http_url="http://nya.test", headers={})

    async def run_429() -> None:
        with pytest.raises(CdpClientLimitError) as exc_info:
            async with CdpClient.connect(ep):
                pass
        assert exc_info.value.status == 429
        assert exc_info.value.code == "CDP_CLIENT_LIMIT"

    asyncio.run(run_429())

    class FakeWs:
        close_code = 1000

        def __init__(self) -> None:
            self._gate = asyncio.Event()
            self.closed = False

        async def close(self) -> None:
            self.closed = True
            self._gate.set()

        def __aiter__(self) -> "FakeWs":
            return self

        async def __anext__(self) -> str:
            await asyncio.sleep(60)
            raise StopAsyncIteration

    async def run_close() -> None:
        ws = FakeWs()
        client = CdpClient(ws)  # type: ignore[arg-type]
        await asyncio.sleep(0)
        await client.close()
        assert ws.closed is True
        assert client._reader.done() is True

    asyncio.run(run_close())


def test_transport_proxy_and_trust_env_configuration() -> None:
    with Nya("https://nya.test", "k", proxy="http://127.0.0.1:8888", trust_env=False) as nya:
        assert nya._transport.proxy == "http://127.0.0.1:8888"
        assert nya._transport.trust_env is False
        assert nya._transport.http._trust_env is False

    async def run_async() -> None:
        async with AsyncNya("https://nya.test", "k", proxy="http://127.0.0.1:8888", trust_env=False) as anya:
            assert anya._transport.proxy == "http://127.0.0.1:8888"
            assert anya._transport.trust_env is False
            assert anya._transport.http._trust_env is False

    asyncio.run(run_async())


def test_groups_nested_path_helpers() -> None:
    store: List[Dict[str, Any]] = [
        {"id": "g1", "name": "google", "parentId": None, "sortOrder": 1},
    ]
    next_id = {"n": 2}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/api/groups":
            return httpx.Response(200, json={"groups": list(store)})
        if req.method == "POST" and req.url.path == "/api/groups":
            body = json.loads(req.content.decode())
            item = {
                "id": f"g{next_id['n']}",
                "name": body["name"],
                "parentId": body.get("parentId"),
                "sortOrder": next_id["n"],
            }
            next_id["n"] += 1
            store.append(item)
            return httpx.Response(201, json={"group": item})
        return httpx.Response(404, json={"error": "Not found"})

    with _make_sync_client(handler) as nya:
        leaf = nya.groups.ensure_path("/google/mi-3m/sub/")
        assert leaf.name == "sub"
        assert nya.groups.path_of(leaf.id) == "google/mi-3m/sub"
        found = nya.groups.find_by_path("google/mi-3m")
        assert found is not None and found.parent_id == "g1"
        assert nya.groups.find_by_path("google/missing") is None
        # Calling again reuses existing folders without creating duplicates.
        before_len = len(store)
        assert nya.groups.ensure_path("google/mi-3m/sub").id == leaf.id
        assert len(store) == before_len


def test_screenshot_auto_and_legacy_fallback_x11() -> None:
    calls: List[str] = []

    def handler_legacy(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/sessions/s1":
            return httpx.Response(200, json={"session": {"id": "s1", "name": "n1"}})
        if req.url.path == "/api/sessions/s1/screenshot":
            body = json.loads(req.content.decode())
            src = body["source"]
            calls.append(src)
            if src == "auto":
                return httpx.Response(400, json={"error": "Invalid enum value"})
            if src == "cdp":
                return httpx.Response(502, json={"error": "Screenshot failed"})
            if src == "x11":
                return httpx.Response(200, content=b"X11-PNG")
        return httpx.Response(404, json={"error": "Not found"})

    with _make_sync_client(handler_legacy) as nya:
        s = nya.sessions.get("s1")
        data = s.screenshot(fallback_x11=True)
        assert data == b"X11-PNG"
        assert calls == ["auto", "cdp", "x11"]


def test_cdp_forwarder_encodes_session_id_and_forwards_json_control_routes() -> None:
    seen: List[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(f"{req.method} {req.url.raw_path.decode()}")
        if req.url.raw_path.startswith(b"/api/sessions/a%2Fb/cdp/json/new"):
            return httpx.Response(200, json={"id": "T99", "type": "page", "url": "https://example.com"})
        if req.url.raw_path == b"/api/sessions/a%2Fb/cdp/json/activate/T99":
            return httpx.Response(200, text="Target activated")
        if req.url.raw_path == b"/api/sessions/a%2Fb/cdp/json/close/T99":
            return httpx.Response(200, text="Target is closing")
        return httpx.Response(404, json={"error": "Not found"})

    class FakeConn:
        def respond(self, status: Any, text: str) -> WsResponse:
            return WsResponse(int(status), "OK", WsHeaders([("Content-Type", "text/plain")]), text.encode("utf-8"))

    async def run() -> None:
        async with _make_async_client(handler) as anya:
            fwd = CdpForwarder(anya, "a/b", host="127.0.0.1", port=9333)
            conn = FakeConn()
            r_new = await fwd._process_request(conn, WsRequest("/json/new?https://example.com", WsHeaders()))  # type: ignore[arg-type]
            assert r_new is not None and r_new.status_code == 200
            payload = json.loads(r_new.body.decode("utf-8"))
            assert payload["webSocketDebuggerUrl"] == "ws://127.0.0.1:9333/devtools/page/T99"

            r_act = await fwd._process_request(conn, WsRequest("/json/activate/T99", WsHeaders()))  # type: ignore[arg-type]
            assert r_act is not None and r_act.status_code == 200 and r_act.body == b"Target activated"

            r_cls = await fwd._process_request(conn, WsRequest("/json/close/T99", WsHeaders()))  # type: ignore[arg-type]
            assert r_cls is not None and r_cls.status_code == 200 and r_cls.body == b"Target is closing"

    asyncio.run(run())
    assert seen == [
        "PUT /api/sessions/a%2Fb/cdp/json/new?https://example.com",
        "GET /api/sessions/a%2Fb/cdp/json/activate/T99",
        "GET /api/sessions/a%2Fb/cdp/json/close/T99",
    ]


def test_cli_global_args_position_version_and_new_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    parser = build_parser()

    before = parser.parse_args(
        ["--env-file", "/tmp/a.env", "--json", "--proxy", "socks5://127.0.0.1:6153", "--no-trust-env", "sessions"]
    )
    assert before.env_file == "/tmp/a.env"
    assert before.as_json is True
    assert before.proxy == "socks5://127.0.0.1:6153"
    assert before.no_trust_env is True
    assert before.command == "sessions"

    after = parser.parse_args(["sessions", "--env-file", "/tmp/b.env", "--json"])
    assert after.env_file == "/tmp/b.env"
    assert after.as_json is True

    p_set = parser.parse_args(["--env-file", "/tmp/a.env", "proxy", "set", "s1", "--custom", "socks5://1.2.3.4:1080"])
    assert p_set.env_file == "/tmp/a.env" and p_set.proxy_cmd == "set" and p_set.custom == "socks5://1.2.3.4:1080"

    wa_en = parser.parse_args(["webauthn", "enable", "s1", "--provider", "google"])
    assert wa_en.webauthn_cmd == "enable" and wa_en.provider == "google"

    fl_up = parser.parse_args(["files", "upload", "s1", "a.txt", "b.txt", "--dir", "docs"])
    assert fl_up.files_cmd == "upload" and fl_up.files == ["a.txt", "b.txt"] and fl_up.dir == "docs"

    shot = parser.parse_args(["screenshot", "s1", "--source", "auto", "--fallback-x11"])
    assert shot.source == "auto" and shot.fallback_x11 is True

    with pytest.raises(SystemExit) as exit_info:
        parser.parse_args(["--version"])
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert nya_pkg.__version__ in out
