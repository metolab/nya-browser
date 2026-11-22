from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable, Dict, List

import httpx
import pytest

from nya import (
    AsyncNya,
    CdpClientLimitError,
    ConflictError,
    NotFoundError,
    Nya,
    Record,
    RuntimeInfo,
)
from nya._transport import resolve_config
from nya.cli import _mask_notepad, build_parser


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
