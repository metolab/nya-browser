from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import quote, urlencode

from ._transport import camel


def _wrap(value: Any) -> Any:
    if isinstance(value, dict):
        return Record(value)
    if isinstance(value, list):
        return [_wrap(item) for item in value]
    return value


class Record:
    """Read-only view over a server JSON object; ``obj.proxy_id`` reads ``proxyId``."""

    def __init__(self, data: Optional[Dict[str, Any]] = None) -> None:
        self._data: Dict[str, Any] = dict(data or {})

    def _lookup(self, name: str) -> tuple[bool, Any]:
        data = self.__dict__.get("_data", {})
        for key in (name, camel(name)):
            if key in data:
                return True, data[key]
        return False, None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        found, value = self._lookup(name)
        if found:
            return _wrap(value)
        raise AttributeError(name)

    def __getitem__(self, key: str) -> Any:
        found, value = self._lookup(key)
        if found:
            return value
        raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        found, _ = self._lookup(key)
        return found

    def keys(self) -> Iterator[str]:
        return iter(self._data.keys())

    def get(self, key: str, default: Any = None) -> Any:
        """Read ``key`` (supporting both snake_case and camelCase) with nested Record wrapping."""
        found, value = self._lookup(key)
        if not found:
            return default
        return _wrap(value)

    def to_dict(self) -> Dict[str, Any]:
        return dict(self._data)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Record) and other._data == self._data

    def __repr__(self) -> str:
        label = self._data.get("name") or self._data.get("id") or ""
        return f"<{type(self).__name__} {label!r}>"


@dataclass(frozen=True)
class CdpEndpoint:
    """Where and how to open a CDP connection to one session's browser."""

    session_id: str
    ws_url: str
    http_url: str
    headers: Dict[str, str] = field(repr=False)
    browser: Optional[str] = None
    protocol_version: Optional[str] = None
    user_agent: Optional[str] = None
    api_key: str = field(default="", repr=False)

    @classmethod
    def from_response(cls, session_id: str, data: Dict[str, Any], api_key: str) -> "CdpEndpoint":
        return cls(
            session_id=session_id,
            ws_url=data["wsUrl"],
            http_url=data["httpUrl"],
            headers={"Authorization": f"Bearer {api_key}"},
            browser=data.get("browser"),
            protocol_version=data.get("protocolVersion"),
            user_agent=data.get("userAgent"),
            api_key=api_key,
        )

    @property
    def ws_url_with_token(self) -> str:
        """WebSocket URL that carries the key in the query string, for tools that cannot send headers."""
        return f"{self.ws_url}?{urlencode({'token': self.api_key})}"

    def page_ws_url(self, target_id: str, *, with_token: bool = False) -> str:
        url = f"{self.ws_url}/page/{quote(target_id, safe='')}"
        return f"{url}?{urlencode({'token': self.api_key})}" if with_token else url


class ProxyTargetResult(Record):
    """Result of probing a target URL through a proxy."""

    @property
    def url(self) -> str:
        return str(self._data.get("url") or "")

    @property
    def ok(self) -> bool:
        return bool(self._data.get("ok"))

    @property
    def status(self) -> Optional[int]:
        return self._data.get("status")

    @property
    def latency_ms(self) -> Optional[int]:
        return self._data.get("latencyMs")

    @property
    def final_url(self) -> Optional[str]:
        return self._data.get("finalUrl")

    @property
    def error(self) -> Optional[str]:
        return self._data.get("error")


class ProxyTestResult(Record):
    """Result of probing a proxy (exit trace and optional target URL)."""

    @property
    def ok(self) -> bool:
        return bool(self._data.get("ok"))

    @property
    def latency_ms(self) -> Optional[int]:
        return self._data.get("latencyMs")

    @property
    def exit_ip(self) -> Optional[str]:
        return self._data.get("exitIp")

    @property
    def loc(self) -> Optional[str]:
        return self._data.get("loc")

    @property
    def colo(self) -> Optional[str]:
        return self._data.get("colo")

    @property
    def region(self) -> Optional[str]:
        return self._data.get("region")

    @property
    def error(self) -> Optional[str]:
        return self._data.get("error")

    @property
    def target(self) -> Optional[ProxyTargetResult]:
        raw = self._data.get("target")
        return ProxyTargetResult(raw) if isinstance(raw, dict) else None


class ProxySummary(Record):
    """Credential-free summary of a session's active proxy."""

    @property
    def kind(self) -> str:
        return str(self._data.get("kind") or "none")

    @property
    def id(self) -> Optional[str]:
        return self._data.get("id")

    @property
    def name(self) -> Optional[str]:
        return self._data.get("name")

    @property
    def type(self) -> str:
        return str(self._data.get("type") or "none")

    @property
    def host(self) -> str:
        return str(self._data.get("host") or "")

    @property
    def port(self) -> Optional[int]:
        return self._data.get("port")

    @property
    def username(self) -> str:
        return str(self._data.get("username") or "")

    @property
    def via_proxy_id(self) -> Optional[str]:
        return self._data.get("viaProxyId")

    @property
    def last_test_at(self) -> Optional[str]:
        return self._data.get("lastTestAt")

    @property
    def last_test(self) -> Optional[ProxyTestResult]:
        raw = self._data.get("lastTest")
        return ProxyTestResult(raw) if isinstance(raw, dict) else None


class Window(Record):
    @property
    def id(self) -> str:
        return str(self._data.get("id") or "")

    @property
    def kind(self) -> str:
        return str(self._data.get("kind") or "main")

    @property
    def display(self) -> Optional[int]:
        return self._data.get("display")

    @property
    def running(self) -> bool:
        return bool(self._data.get("running"))

    @property
    def owner_user_id(self) -> Optional[str]:
        return self._data.get("ownerUserId")

    @property
    def owner_username(self) -> Optional[str]:
        return self._data.get("ownerUsername")

    @property
    def vnc_connections(self) -> int:
        return int(self._data.get("vncConnections") or 0)

    @property
    def width(self) -> Optional[int]:
        return self._data.get("width")

    @property
    def height(self) -> Optional[int]:
        return self._data.get("height")

    @property
    def occupancy_id(self) -> Optional[str]:
        return self._data.get("occupancyId")


class RuntimeInfo(Record):
    @property
    def running(self) -> bool:
        return bool(self._data.get("running"))

    @property
    def display(self) -> Optional[int]:
        return self._data.get("display")

    @property
    def has_proxy(self) -> Optional[bool]:
        val = self._data.get("hasProxy")
        return None if val is None else bool(val)

    @property
    def started_at(self) -> Optional[str]:
        return self._data.get("startedAt")

    @property
    def cdp_port(self) -> Optional[int]:
        return self._data.get("cdpPort")

    @property
    def cdp_clients(self) -> int:
        return int(self._data.get("cdpClients") or 0)

    @property
    def windows(self) -> List[Window]:
        raw = self._data.get("windows")
        if not isinstance(raw, list):
            return []
        return [Window(w) for w in raw if isinstance(w, dict)]


class Proxy(Record):
    @property
    def id(self) -> str:
        return str(self._data.get("id") or "")

    @property
    def name(self) -> str:
        return str(self._data.get("name") or "")

    @property
    def type(self) -> str:
        return str(self._data.get("type") or "")

    @property
    def host(self) -> str:
        return str(self._data.get("host") or "")

    @property
    def port(self) -> Optional[int]:
        return self._data.get("port")

    @property
    def username(self) -> str:
        return str(self._data.get("username") or "")

    @property
    def password(self) -> str:
        return str(self._data.get("password") or "")

    @property
    def extra(self) -> Record:
        raw = self._data.get("extra")
        return Record(raw) if isinstance(raw, dict) else Record({})

    @property
    def via_proxy_id(self) -> Optional[str]:
        return self._data.get("viaProxyId")

    @property
    def created_at(self) -> Optional[str]:
        return self._data.get("createdAt")

    @property
    def last_test_at(self) -> Optional[str]:
        return self._data.get("lastTestAt")

    @property
    def last_test(self) -> Optional[ProxyTestResult]:
        raw = self._data.get("lastTest")
        return ProxyTestResult(raw) if isinstance(raw, dict) else None


class Group(Record):
    @property
    def id(self) -> str:
        return str(self._data.get("id") or "")

    @property
    def name(self) -> str:
        return str(self._data.get("name") or "")

    @property
    def parent_id(self) -> Optional[str]:
        return self._data.get("parentId")

    @property
    def sort_order(self) -> int:
        return int(self._data.get("sortOrder") or 0)

    @property
    def created_at(self) -> Optional[str]:
        return self._data.get("createdAt")


class FileEntry(Record):
    @property
    def name(self) -> str:
        return str(self._data.get("name") or "")

    @property
    def type(self) -> str:
        return str(self._data.get("type") or "")

    @property
    def size(self) -> Optional[int]:
        return self._data.get("size")

    @property
    def mtime(self) -> Optional[str]:
        return self._data.get("mtime")


class CdpClientInfo(Record):
    @property
    def id(self) -> str:
        return str(self._data.get("id") or "")

    @property
    def actor_username(self) -> str:
        return str(self._data.get("actorUsername") or "")

    @property
    def api_key_id(self) -> Optional[str]:
        return self._data.get("apiKeyId")

    @property
    def ip(self) -> str:
        return str(self._data.get("ip") or "")

    @property
    def target(self) -> str:
        return str(self._data.get("target") or "")

    @property
    def connected_at(self) -> Optional[str]:
        return self._data.get("connectedAt")

    @property
    def last_activity_at(self) -> Optional[str]:
        return self._data.get("lastActivityAt")


class Tab(Record):
    @property
    def target_id(self) -> str:
        return str(self._data.get("targetId") or self._data.get("id") or "")

    @property
    def type(self) -> str:
        return str(self._data.get("type") or "page")

    @property
    def title(self) -> str:
        return str(self._data.get("title") or "")

    @property
    def url(self) -> str:
        return str(self._data.get("url") or "")

    @property
    def active(self) -> bool:
        return bool(self._data.get("active"))


class PageSummary(Record):
    @property
    def target_id(self) -> str:
        return str(self._data.get("targetId") or "")

    @property
    def url(self) -> str:
        return str(self._data.get("url") or "")

    @property
    def title(self) -> str:
        return str(self._data.get("title") or "")

    @property
    def ready_state(self) -> str:
        return str(self._data.get("readyState") or "")

    @property
    def viewport(self) -> Record:
        raw = self._data.get("viewport")
        return Record(raw) if isinstance(raw, dict) else Record({})

    @property
    def text(self) -> str:
        return str(self._data.get("text") or "")

    @property
    def text_truncated(self) -> bool:
        return bool(self._data.get("textTruncated"))

    @property
    def elements(self) -> List[Record]:
        raw = self._data.get("elements")
        if not isinstance(raw, list):
            return []
        return [Record(e) for e in raw if isinstance(e, dict)]


class Passkey(Record):
    @property
    def id(self) -> str:
        return str(self._data.get("id") or "")

    @property
    def session_id(self) -> str:
        return str(self._data.get("sessionId") or "")

    @property
    def rp_id(self) -> str:
        return str(self._data.get("rpId") or "")

    @property
    def credential_id(self) -> str:
        return str(self._data.get("credentialId") or "")

    @property
    def is_resident_credential(self) -> bool:
        return bool(self._data.get("isResidentCredential"))

    @property
    def user_handle(self) -> Optional[str]:
        return self._data.get("userHandle")

    @property
    def user_name(self) -> str:
        return str(self._data.get("userName") or "")

    @property
    def user_display_name(self) -> str:
        return str(self._data.get("userDisplayName") or "")

    @property
    def private_key(self) -> str:
        return str(self._data.get("privateKey") or "")

    @property
    def sign_count(self) -> int:
        return int(self._data.get("signCount") or 0)

    @property
    def status(self) -> str:
        return str(self._data.get("status") or "")

    @property
    def label(self) -> str:
        return str(self._data.get("label") or "")

    @property
    def origin(self) -> str:
        return str(self._data.get("origin") or "")

    @property
    def created_at(self) -> Optional[str]:
        return self._data.get("createdAt")

    @property
    def updated_at(self) -> Optional[str]:
        return self._data.get("updatedAt")

    @property
    def last_used_at(self) -> Optional[str]:
        return self._data.get("lastUsedAt")


class PasskeyEvent(Record):
    @property
    def seq(self) -> int:
        return int(self._data.get("seq") or 0)

    @property
    def session_id(self) -> str:
        return str(self._data.get("sessionId") or "")

    @property
    def at(self) -> Optional[str]:
        return self._data.get("at")

    @property
    def kind(self) -> str:
        return str(self._data.get("kind") or "")

    @property
    def passkey_id(self) -> Optional[str]:
        return self._data.get("passkeyId")

    @property
    def rp_id(self) -> str:
        return str(self._data.get("rpId") or "")

    @property
    def credential_id(self) -> str:
        return str(self._data.get("credentialId") or "")

    @property
    def sign_count(self) -> Optional[int]:
        return self._data.get("signCount")

    @property
    def url(self) -> str:
        return str(self._data.get("url") or "")

    @property
    def origin(self) -> str:
        return str(self._data.get("origin") or "")

    @property
    def actor(self) -> str:
        return str(self._data.get("actor") or "")


class PasskeyWaitResult(Record):
    """Result returned by :meth:`PasskeysResource.wait` and :attr:`PasskeyExpectation.value`."""

    @property
    def event(self) -> Optional[PasskeyEvent]:
        raw = self._data.get("event")
        return PasskeyEvent(raw) if isinstance(raw, dict) else None

    @property
    def passkey(self) -> Optional[Passkey]:
        raw = self._data.get("passkey")
        return Passkey(raw) if isinstance(raw, dict) else None

    @property
    def timed_out(self) -> bool:
        return bool(self._data.get("timedOut"))

    @property
    def cursor(self) -> int:
        return int(self._data.get("cursor") or 0)


class WebAuthnStatus(Record):
    """Virtual authenticator configuration and runtime attachment status for a session."""

    @property
    def webauthn(self) -> Record:
        raw = self._data.get("webauthn")
        return Record(raw) if isinstance(raw, dict) else Record({})

    @property
    def runtime(self) -> Record:
        raw = self._data.get("runtime")
        return Record(raw) if isinstance(raw, dict) else Record({})

    @property
    def enabled(self) -> bool:
        cfg = self._data.get("webauthn")
        if isinstance(cfg, dict) and "enabled" in cfg:
            return bool(cfg.get("enabled"))
        return bool(self._data.get("enabled"))

    @property
    def provider(self) -> str:
        cfg = self._data.get("webauthn")
        if isinstance(cfg, dict) and cfg.get("provider") is not None:
            return str(cfg.get("provider") or "")
        return str(self._data.get("provider") or "")

    @property
    def options(self) -> Record:
        cfg = self._data.get("webauthn")
        raw = cfg.get("options") if isinstance(cfg, dict) else self._data.get("options")
        return Record(raw) if isinstance(raw, dict) else Record({})

    @property
    def attached(self) -> bool:
        rt = self._data.get("runtime")
        if isinstance(rt, dict) and "attached" in rt:
            return bool(rt.get("attached"))
        return bool(self._data.get("attached"))

    @property
    def tabs(self) -> int:
        rt = self._data.get("runtime")
        if isinstance(rt, dict) and rt.get("tabs") is not None:
            return int(rt.get("tabs") or 0)
        return int(self._data.get("tabs") or 0)

    @property
    def armed_tabs(self) -> int:
        rt = self._data.get("runtime")
        if isinstance(rt, dict) and rt.get("armedTabs") is not None:
            return int(rt.get("armedTabs") or 0)
        return int(self._data.get("armedTabs") or 0)

    @property
    def restarted(self) -> bool:
        return bool(self._data.get("restarted"))
