from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union
from urllib.parse import quote

from ._errors import ConflictError, NotFoundError
from ._models import CdpEndpoint, Group, Proxy, Record, RuntimeInfo
from ._session import AsyncSession, Session
from ._transport import AsyncTransport, SyncTransport, camelize

if TYPE_CHECKING:
    from ._client import AsyncNya, Nya

ArchiveInput = Union[str, os.PathLike, Tuple[str, bytes]]


def _q(value: str) -> str:
    return quote(str(value), safe="")


def _none(_data: Any) -> None:
    return None


def _session_list_params(
    *,
    name: Optional[str] = None,
    search: Optional[str] = None,
    group_id: Optional[str] = None,
    running: Optional[bool] = None,
    redact: bool = False,
) -> Dict[str, Any]:
    params: Dict[str, Any] = {}
    if name is not None:
        params["name"] = name
    if search:
        params["search"] = search
    if group_id is not None:
        params["groupId"] = group_id
    if running is not None:
        params["running"] = "true" if running else "false"
    if redact:
        params["redact"] = "1"
    return params


def _proxy_test_body(timeout_ms: Optional[int], target_url: Optional[str]) -> Dict[str, Any]:
    body: Dict[str, Any] = {}
    if timeout_ms is not None:
        body["timeoutMs"] = int(timeout_ms)
    if target_url:
        body["targetUrl"] = target_url
    return body


def _parse_proxy_test(data: Dict[str, Any]) -> Record:
    result = dict(data.get("result") or {})
    if "target" in data and data["target"] is not None:
        result["target"] = data["target"]
    return Record(result)


def _archive_file(archive: ArchiveInput) -> Tuple[str, bytes]:
    if isinstance(archive, tuple):
        return archive
    p = Path(archive)
    return p.name, p.read_bytes()


# =========================================================================
# Synchronous Resources
# =========================================================================


class SessionsResource:
    """Create, edit, start and stop sessions. Creating/editing/stopping requires an admin key."""

    def __init__(self, client: "Nya") -> None:
        self._c = client
        self._t: SyncTransport = client._transport

    def _session(self, data: Dict[str, Any]) -> Session:
        return Session(self._c, data)

    def list(
        self,
        *,
        name: Optional[str] = None,
        search: Optional[str] = None,
        group_id: Optional[str] = None,
        running: Optional[bool] = None,
        redact: bool = False,
    ) -> List[Session]:
        params = _session_list_params(
            name=name, search=search, group_id=group_id, running=running, redact=redact
        )
        return self._t.call(
            "GET",
            "/sessions",
            params=params or None,
            parse=lambda d: [self._session(s) for s in d.get("sessions", [])],
        )

    def get(self, session_id: str, *, redact: bool = False) -> Session:
        params = {"redact": "1"} if redact else None
        return self._t.call(
            "GET",
            f"/sessions/{_q(session_id)}",
            params=params,
            parse=lambda d: self._session(d["session"]),
        )

    def find(self, name: str, *, redact: bool = False) -> Optional[Session]:
        """First session whose name matches exactly, or None."""
        matches = self.list(name=name, redact=redact)
        return matches[0] if matches else None

    def resolve(self, ref: str, *, redact: bool = False) -> Session:
        """Look up a session by id or exact name. Raises NotFoundError or ConflictError on ambiguity."""
        try:
            return self.get(ref, redact=redact)
        except NotFoundError:
            pass
        matches = self.list(name=ref, redact=redact)
        if not matches:
            raise NotFoundError(f"No session with id or name {ref!r}", status=404)
        if len(matches) > 1:
            ids = ", ".join(s.id for s in matches)
            raise ConflictError(f"Multiple sessions named {ref!r} ({ids}); specify an id", status=409)
        return matches[0]

    def create(self, name: str, **fields: Any) -> Session:
        body = camelize({"name": name, **fields}, max_depth=3)
        return self._t.call("POST", "/sessions", json=body, parse=lambda d: self._session(d["session"]))

    def update(self, session_id: str, **fields: Any) -> Session:
        """Patch a session. A running browser restarts when launch settings change."""
        return self._t.call(
            "PATCH",
            f"/sessions/{_q(session_id)}",
            json=camelize(fields, max_depth=3),
            parse=lambda d: self._session(d["session"]),
        )

    def delete(self, session_id: str) -> None:
        self._t.call("DELETE", f"/sessions/{_q(session_id)}", parse=_none)

    def start(self, session_id: str, *, url: Optional[str] = None) -> Session:
        body = {"url": url} if url else {}
        return self._t.call(
            "POST", f"/sessions/{_q(session_id)}/start", json=body, parse=lambda d: self._session(d["session"])
        )

    def stop(self, session_id: str) -> None:
        self._t.call("POST", f"/sessions/{_q(session_id)}/stop", parse=_none)

    def restart(self, session_id: str, *, url: Optional[str] = None) -> RuntimeInfo:
        body = {"url": url} if url else {}
        return self._t.call(
            "POST",
            f"/sessions/{_q(session_id)}/restart",
            json=body,
            parse=lambda d: RuntimeInfo(d.get("runtime") or {}),
        )

    def set_proxy(
        self, session_id: str, proxy_id: Optional[str] = None, *, custom: Optional[Any] = None
    ) -> Session:
        body: Dict[str, Any] = (
            {"customProxy": camelize(custom, max_depth=3)} if custom is not None else {"proxyId": proxy_id}
        )
        return self._t.call(
            "PUT",
            f"/sessions/{_q(session_id)}/proxy",
            json=body,
            parse=lambda d: self._session(d["session"]),
        )

    def test_proxy(
        self,
        session_id: str,
        *,
        timeout_ms: Optional[int] = None,
        target_url: Optional[str] = None,
    ) -> Record:
        """Probe the proxy the session runs with and keep the exit result."""
        body = _proxy_test_body(timeout_ms, target_url)
        return self._t.call(
            "POST",
            f"/sessions/{_q(session_id)}/proxy/test",
            json=body or None,
            parse=_parse_proxy_test,
        )

    def regenerate_fingerprint(self, session_id: str) -> Session:
        return self._t.call(
            "POST",
            f"/sessions/{_q(session_id)}/fingerprint/regenerate",
            parse=lambda d: self._session(d["session"]),
        )

    def cdp(self, session_id: str) -> CdpEndpoint:
        return self._t.call(
            "GET",
            f"/sessions/{_q(session_id)}/cdp",
            parse=lambda d: CdpEndpoint.from_response(session_id, d, self._t.api_key),
        )

    def import_(self, archive: ArchiveInput) -> Session:
        """Import a session archive exported via :meth:`Session.export` (admin only)."""
        name, content = _archive_file(archive)
        return self._t.call(
            "POST",
            "/sessions/import",
            files={"file": (name, content)},
            parse=lambda d: self._session(d["session"]),
        )


class ProxiesResource:
    """Proxy records (admin only)."""

    def __init__(self, client: "Nya") -> None:
        self._t: SyncTransport = client._transport

    def list(self, *, search: Optional[str] = None, redact: bool = False) -> List[Proxy]:
        params: Dict[str, Any] = {}
        if search:
            params["search"] = search
        if redact:
            params["redact"] = "1"
        return self._t.call(
            "GET",
            "/proxies",
            params=params or None,
            parse=lambda d: [Proxy(p) for p in d.get("proxies", [])],
        )

    def get(self, proxy_id: str, *, redact: bool = False) -> Proxy:
        params = {"redact": "1"} if redact else None
        return self._t.call(
            "GET",
            f"/proxies/{_q(proxy_id)}",
            params=params,
            parse=lambda d: Proxy(d["proxy"]),
        )

    def create(self, *, name: str, type: str, host: str, port: int, **fields: Any) -> Proxy:
        body = camelize({"name": name, "type": type, "host": host, "port": port, **fields}, max_depth=3)
        return self._t.call("POST", "/proxies", json=body, parse=lambda d: Proxy(d["proxy"]))

    def update(self, proxy_id: str, **fields: Any) -> Proxy:
        return self._t.call(
            "PATCH",
            f"/proxies/{_q(proxy_id)}",
            json=camelize(fields, max_depth=3),
            parse=lambda d: Proxy(d["proxy"]),
        )

    def delete(self, proxy_id: str) -> None:
        self._t.call("DELETE", f"/proxies/{_q(proxy_id)}", parse=_none)

    def test(
        self,
        proxy_id: str,
        *,
        timeout_ms: Optional[int] = None,
        target_url: Optional[str] = None,
    ) -> Record:
        """Probe a saved proxy: latency, exit IP, location, and optional target URL."""
        body = _proxy_test_body(timeout_ms, target_url)
        return self._t.call(
            "POST",
            f"/proxies/{_q(proxy_id)}/test",
            json=body or None,
            parse=_parse_proxy_test,
        )

    def probe(
        self,
        *,
        type: str,
        host: str,
        port: int,
        timeout_ms: Optional[int] = None,
        target_url: Optional[str] = None,
        **fields: Any,
    ) -> Record:
        """Probe an unsaved proxy."""
        payload = {"type": type, "host": host, "port": port, **fields}
        if timeout_ms is not None:
            payload["timeout_ms"] = int(timeout_ms)
        if target_url:
            payload["target_url"] = target_url
        return self._t.call(
            "POST", "/proxies/probe", json=camelize(payload, max_depth=3), parse=_parse_proxy_test
        )


class GroupsResource:
    """Session folders."""

    def __init__(self, client: "Nya") -> None:
        self._t: SyncTransport = client._transport

    def list(self) -> List[Group]:
        return self._t.call("GET", "/groups", parse=lambda d: [Group(g) for g in d.get("groups", [])])

    def create(self, name: str, *, parent_id: Optional[str] = None) -> Group:
        return self._t.call(
            "POST", "/groups", json={"name": name, "parentId": parent_id}, parse=lambda d: Group(d["group"])
        )

    def update(self, group_id: str, **fields: Any) -> Group:
        return self._t.call(
            "PATCH", f"/groups/{_q(group_id)}", json=camelize(fields, max_depth=2), parse=lambda d: Group(d["group"])
        )

    def delete(self, group_id: str) -> None:
        self._t.call("DELETE", f"/groups/{_q(group_id)}", parse=_none)


# =========================================================================
# Asynchronous Resources
# =========================================================================


class AsyncSessionsResource:
    """Asynchronous session management resource."""

    def __init__(self, client: "AsyncNya") -> None:
        self._c = client
        self._t: AsyncTransport = client._transport

    def _session(self, data: Dict[str, Any]) -> AsyncSession:
        return AsyncSession(self._c, data)

    async def list(
        self,
        *,
        name: Optional[str] = None,
        search: Optional[str] = None,
        group_id: Optional[str] = None,
        running: Optional[bool] = None,
        redact: bool = False,
    ) -> List[AsyncSession]:
        params = _session_list_params(
            name=name, search=search, group_id=group_id, running=running, redact=redact
        )
        return await self._t.call(
            "GET",
            "/sessions",
            params=params or None,
            parse=lambda d: [self._session(s) for s in d.get("sessions", [])],
        )

    async def get(self, session_id: str, *, redact: bool = False) -> AsyncSession:
        params = {"redact": "1"} if redact else None
        return await self._t.call(
            "GET",
            f"/sessions/{_q(session_id)}",
            params=params,
            parse=lambda d: self._session(d["session"]),
        )

    async def find(self, name: str, *, redact: bool = False) -> Optional[AsyncSession]:
        matches = await self.list(name=name, redact=redact)
        return matches[0] if matches else None

    async def resolve(self, ref: str, *, redact: bool = False) -> AsyncSession:
        try:
            return await self.get(ref, redact=redact)
        except NotFoundError:
            pass
        matches = await self.list(name=ref, redact=redact)
        if not matches:
            raise NotFoundError(f"No session with id or name {ref!r}", status=404)
        if len(matches) > 1:
            ids = ", ".join(s.id for s in matches)
            raise ConflictError(f"Multiple sessions named {ref!r} ({ids}); specify an id", status=409)
        return matches[0]

    async def create(self, name: str, **fields: Any) -> AsyncSession:
        body = camelize({"name": name, **fields}, max_depth=3)
        return await self._t.call("POST", "/sessions", json=body, parse=lambda d: self._session(d["session"]))

    async def update(self, session_id: str, **fields: Any) -> AsyncSession:
        return await self._t.call(
            "PATCH",
            f"/sessions/{_q(session_id)}",
            json=camelize(fields, max_depth=3),
            parse=lambda d: self._session(d["session"]),
        )

    async def delete(self, session_id: str) -> None:
        await self._t.call("DELETE", f"/sessions/{_q(session_id)}", parse=_none)

    async def start(self, session_id: str, *, url: Optional[str] = None) -> AsyncSession:
        body = {"url": url} if url else {}
        return await self._t.call(
            "POST", f"/sessions/{_q(session_id)}/start", json=body, parse=lambda d: self._session(d["session"])
        )

    async def stop(self, session_id: str) -> None:
        await self._t.call("POST", f"/sessions/{_q(session_id)}/stop", parse=_none)

    async def restart(self, session_id: str, *, url: Optional[str] = None) -> RuntimeInfo:
        body = {"url": url} if url else {}
        return await self._t.call(
            "POST",
            f"/sessions/{_q(session_id)}/restart",
            json=body,
            parse=lambda d: RuntimeInfo(d.get("runtime") or {}),
        )

    async def set_proxy(
        self, session_id: str, proxy_id: Optional[str] = None, *, custom: Optional[Any] = None
    ) -> AsyncSession:
        body: Dict[str, Any] = (
            {"customProxy": camelize(custom, max_depth=3)} if custom is not None else {"proxyId": proxy_id}
        )
        return await self._t.call(
            "PUT",
            f"/sessions/{_q(session_id)}/proxy",
            json=body,
            parse=lambda d: self._session(d["session"]),
        )

    async def test_proxy(
        self,
        session_id: str,
        *,
        timeout_ms: Optional[int] = None,
        target_url: Optional[str] = None,
    ) -> Record:
        body = _proxy_test_body(timeout_ms, target_url)
        return await self._t.call(
            "POST",
            f"/sessions/{_q(session_id)}/proxy/test",
            json=body or None,
            parse=_parse_proxy_test,
        )

    async def regenerate_fingerprint(self, session_id: str) -> AsyncSession:
        return await self._t.call(
            "POST",
            f"/sessions/{_q(session_id)}/fingerprint/regenerate",
            parse=lambda d: self._session(d["session"]),
        )

    async def cdp(self, session_id: str) -> CdpEndpoint:
        return await self._t.call(
            "GET",
            f"/sessions/{_q(session_id)}/cdp",
            parse=lambda d: CdpEndpoint.from_response(session_id, d, self._t.api_key),
        )

    async def import_(self, archive: ArchiveInput) -> AsyncSession:
        name, content = _archive_file(archive)
        return await self._t.call(
            "POST",
            "/sessions/import",
            files={"file": (name, content)},
            parse=lambda d: self._session(d["session"]),
        )


class AsyncProxiesResource:
    def __init__(self, client: "AsyncNya") -> None:
        self._t: AsyncTransport = client._transport

    async def list(self, *, search: Optional[str] = None, redact: bool = False) -> List[Proxy]:
        params: Dict[str, Any] = {}
        if search:
            params["search"] = search
        if redact:
            params["redact"] = "1"
        return await self._t.call(
            "GET",
            "/proxies",
            params=params or None,
            parse=lambda d: [Proxy(p) for p in d.get("proxies", [])],
        )

    async def get(self, proxy_id: str, *, redact: bool = False) -> Proxy:
        params = {"redact": "1"} if redact else None
        return await self._t.call(
            "GET",
            f"/proxies/{_q(proxy_id)}",
            params=params,
            parse=lambda d: Proxy(d["proxy"]),
        )

    async def create(self, *, name: str, type: str, host: str, port: int, **fields: Any) -> Proxy:
        body = camelize({"name": name, "type": type, "host": host, "port": port, **fields}, max_depth=3)
        return await self._t.call("POST", "/proxies", json=body, parse=lambda d: Proxy(d["proxy"]))

    async def update(self, proxy_id: str, **fields: Any) -> Proxy:
        return await self._t.call(
            "PATCH",
            f"/proxies/{_q(proxy_id)}",
            json=camelize(fields, max_depth=3),
            parse=lambda d: Proxy(d["proxy"]),
        )

    async def delete(self, proxy_id: str) -> None:
        await self._t.call("DELETE", f"/proxies/{_q(proxy_id)}", parse=_none)

    async def test(
        self,
        proxy_id: str,
        *,
        timeout_ms: Optional[int] = None,
        target_url: Optional[str] = None,
    ) -> Record:
        body = _proxy_test_body(timeout_ms, target_url)
        return await self._t.call(
            "POST",
            f"/proxies/{_q(proxy_id)}/test",
            json=body or None,
            parse=_parse_proxy_test,
        )

    async def probe(
        self,
        *,
        type: str,
        host: str,
        port: int,
        timeout_ms: Optional[int] = None,
        target_url: Optional[str] = None,
        **fields: Any,
    ) -> Record:
        payload = {"type": type, "host": host, "port": port, **fields}
        if timeout_ms is not None:
            payload["timeout_ms"] = int(timeout_ms)
        if target_url:
            payload["target_url"] = target_url
        return await self._t.call(
            "POST", "/proxies/probe", json=camelize(payload, max_depth=3), parse=_parse_proxy_test
        )


class AsyncGroupsResource:
    def __init__(self, client: "AsyncNya") -> None:
        self._t: AsyncTransport = client._transport

    async def list(self) -> List[Group]:
        return await self._t.call("GET", "/groups", parse=lambda d: [Group(g) for g in d.get("groups", [])])

    async def create(self, name: str, *, parent_id: Optional[str] = None) -> Group:
        return await self._t.call(
            "POST", "/groups", json={"name": name, "parentId": parent_id}, parse=lambda d: Group(d["group"])
        )

    async def update(self, group_id: str, **fields: Any) -> Group:
        return await self._t.call(
            "PATCH", f"/groups/{_q(group_id)}", json=camelize(fields, max_depth=2), parse=lambda d: Group(d["group"])
        )

    async def delete(self, group_id: str) -> None:
        await self._t.call("DELETE", f"/groups/{_q(group_id)}", parse=_none)
