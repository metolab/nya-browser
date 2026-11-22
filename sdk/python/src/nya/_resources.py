from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote

from ._errors import ConflictError, NotFoundError
from ._models import CdpEndpoint, Group, Proxy, ProxyTestResult, Record, RuntimeInfo
from ._session import AsyncSession, Session
from ._transport import _UNSET, AsyncTransport, SyncTransport, _UnsetType, camelize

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


def _session_payload(
    *,
    name: Union[str, _UnsetType] = _UNSET,
    description: Union[str, _UnsetType] = _UNSET,
    notepad: Union[str, _UnsetType] = _UNSET,
    group_id: Union[str, None, _UnsetType] = _UNSET,
    proxy_id: Union[str, None, _UnsetType] = _UNSET,
    custom_proxy: Union[str, Dict[str, Any], None, _UnsetType] = _UNSET,
    timezone: Union[str, _UnsetType] = _UNSET,
    chrome_language: Union[str, _UnsetType] = _UNSET,
    gpu_profile: Union[str, _UnsetType] = _UNSET,
    webrtc_mode: Union[str, _UnsetType] = _UNSET,
    geo: Union[Dict[str, Any], _UnsetType] = _UNSET,
    os_type: Union[str, _UnsetType] = _UNSET,
    windows_release: Union[str, _UnsetType] = _UNSET,
    hardware_concurrency: Union[int, _UnsetType] = _UNSET,
    device_memory: Union[int, _UnsetType] = _UNSET,
    fingerprint: Union[Dict[str, Any], _UnsetType] = _UNSET,
    home_url: Union[str, _UnsetType] = _UNSET,
    idle_timeout_minutes: Union[int, _UnsetType] = _UNSET,
    webauthn: Union[Dict[str, Any], _UnsetType] = _UNSET,
    extra: Dict[str, Any],
) -> Dict[str, Any]:
    fields: Dict[str, Any] = dict(extra)
    named = {
        "name": name,
        "description": description,
        "notepad": notepad,
        "group_id": group_id,
        "proxy_id": proxy_id,
        "custom_proxy": custom_proxy,
        "timezone": timezone,
        "chrome_language": chrome_language,
        "gpu_profile": gpu_profile,
        "webrtc_mode": webrtc_mode,
        "geo": geo,
        "os": os_type,
        "windows_release": windows_release,
        "hardware_concurrency": hardware_concurrency,
        "device_memory": device_memory,
        "fingerprint": fingerprint,
        "home_url": home_url,
        "idle_timeout_minutes": idle_timeout_minutes,
        "webauthn": webauthn,
    }
    for key, val in named.items():
        if val is not _UNSET:
            fields[key] = val
    return camelize(fields, max_depth=3)


def _proxy_test_body(timeout_ms: Optional[int], target_url: Optional[str]) -> Dict[str, Any]:
    body: Dict[str, Any] = {}
    if timeout_ms is not None:
        body["timeoutMs"] = int(timeout_ms)
    if target_url:
        body["targetUrl"] = target_url
    return body


def _parse_proxy_test(data: Dict[str, Any]) -> ProxyTestResult:
    result = dict(data.get("result") or {})
    if "target" in data and data["target"] is not None:
        result["target"] = data["target"]
    return ProxyTestResult(result)


def _open_archive_upload(archive: ArchiveInput, stack: ExitStack) -> Tuple[str, Any]:
    if isinstance(archive, tuple):
        return archive
    p = Path(archive)
    fh = stack.enter_context(open(p, "rb"))
    return p.name, fh


def _split_group_path(path: Union[str, Sequence[str]], *, sep: str = "/") -> List[str]:
    if isinstance(path, str):
        raw_parts = path.split(sep)
    else:
        raw_parts = list(path)
    parts = [str(part).strip() for part in raw_parts if str(part).strip()]
    if not parts:
        raise ValueError("group path cannot be empty")
    return parts


def _group_path_of(groups: Sequence[Group], group_id: str, *, sep: str = "/") -> str:
    by_id = {g.id: g for g in groups}
    cur = by_id.get(group_id)
    if cur is None:
        raise NotFoundError(f"Group not found: {group_id}", status=404)
    parts: List[str] = []
    seen: set[str] = set()
    while cur is not None:
        if cur.id in seen:
            break
        seen.add(cur.id)
        parts.append(cur.name)
        cur = by_id.get(cur.parent_id) if cur.parent_id else None
    parts.reverse()
    return sep.join(parts)


def _group_find_by_path(groups: Sequence[Group], path: Union[str, Sequence[str]], *, sep: str = "/") -> Optional[Group]:
    parts = _split_group_path(path, sep=sep)
    by_parent_name = {(g.parent_id, g.name): g for g in groups}
    parent_id: Optional[str] = None
    found: Optional[Group] = None
    for seg in parts:
        found = by_parent_name.get((parent_id, seg))
        if found is None:
            return None
        parent_id = found.id
    return found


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

    def create(
        self,
        name: str,
        *,
        description: Union[str, _UnsetType] = _UNSET,
        notepad: Union[str, _UnsetType] = _UNSET,
        group_id: Union[str, None, _UnsetType] = _UNSET,
        proxy_id: Union[str, None, _UnsetType] = _UNSET,
        custom_proxy: Union[str, Dict[str, Any], None, _UnsetType] = _UNSET,
        timezone: Union[str, _UnsetType] = _UNSET,
        chrome_language: Union[str, _UnsetType] = _UNSET,
        gpu_profile: Union[str, _UnsetType] = _UNSET,
        webrtc_mode: Union[str, _UnsetType] = _UNSET,
        geo: Union[Dict[str, Any], _UnsetType] = _UNSET,
        os: Union[str, _UnsetType] = _UNSET,
        windows_release: Union[str, _UnsetType] = _UNSET,
        hardware_concurrency: Union[int, _UnsetType] = _UNSET,
        device_memory: Union[int, _UnsetType] = _UNSET,
        fingerprint: Union[Dict[str, Any], _UnsetType] = _UNSET,
        home_url: Union[str, _UnsetType] = _UNSET,
        idle_timeout_minutes: Union[int, _UnsetType] = _UNSET,
        webauthn: Union[Dict[str, Any], _UnsetType] = _UNSET,
        **extra: Any,
    ) -> Session:
        body = _session_payload(
            name=name,
            description=description,
            notepad=notepad,
            group_id=group_id,
            proxy_id=proxy_id,
            custom_proxy=custom_proxy,
            timezone=timezone,
            chrome_language=chrome_language,
            gpu_profile=gpu_profile,
            webrtc_mode=webrtc_mode,
            geo=geo,
            os_type=os,
            windows_release=windows_release,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            fingerprint=fingerprint,
            home_url=home_url,
            idle_timeout_minutes=idle_timeout_minutes,
            webauthn=webauthn,
            extra=extra,
        )
        return self._t.call("POST", "/sessions", json=body, parse=lambda d: self._session(d["session"]))

    def update(
        self,
        session_id: str,
        *,
        name: Union[str, _UnsetType] = _UNSET,
        description: Union[str, _UnsetType] = _UNSET,
        notepad: Union[str, _UnsetType] = _UNSET,
        group_id: Union[str, None, _UnsetType] = _UNSET,
        proxy_id: Union[str, None, _UnsetType] = _UNSET,
        custom_proxy: Union[str, Dict[str, Any], None, _UnsetType] = _UNSET,
        timezone: Union[str, _UnsetType] = _UNSET,
        chrome_language: Union[str, _UnsetType] = _UNSET,
        gpu_profile: Union[str, _UnsetType] = _UNSET,
        webrtc_mode: Union[str, _UnsetType] = _UNSET,
        geo: Union[Dict[str, Any], _UnsetType] = _UNSET,
        os: Union[str, _UnsetType] = _UNSET,
        windows_release: Union[str, _UnsetType] = _UNSET,
        hardware_concurrency: Union[int, _UnsetType] = _UNSET,
        device_memory: Union[int, _UnsetType] = _UNSET,
        fingerprint: Union[Dict[str, Any], _UnsetType] = _UNSET,
        home_url: Union[str, _UnsetType] = _UNSET,
        idle_timeout_minutes: Union[int, _UnsetType] = _UNSET,
        webauthn: Union[Dict[str, Any], _UnsetType] = _UNSET,
        **extra: Any,
    ) -> Session:
        """Patch a session. A running browser restarts when launch settings change."""
        body = _session_payload(
            name=name,
            description=description,
            notepad=notepad,
            group_id=group_id,
            proxy_id=proxy_id,
            custom_proxy=custom_proxy,
            timezone=timezone,
            chrome_language=chrome_language,
            gpu_profile=gpu_profile,
            webrtc_mode=webrtc_mode,
            geo=geo,
            os_type=os,
            windows_release=windows_release,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            fingerprint=fingerprint,
            home_url=home_url,
            idle_timeout_minutes=idle_timeout_minutes,
            webauthn=webauthn,
            extra=extra,
        )
        return self._t.call(
            "PATCH",
            f"/sessions/{_q(session_id)}",
            json=body,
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
    ) -> ProxyTestResult:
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
        with ExitStack() as stack:
            name, content = _open_archive_upload(archive, stack)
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
    ) -> ProxyTestResult:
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
    ) -> ProxyTestResult:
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

    def find_by_path(
        self,
        path: Union[str, Sequence[str]],
        *,
        sep: str = "/",
        groups: Optional[Sequence[Group]] = None,
    ) -> Optional[Group]:
        """Find a nested group by slash-separated path (or segment list), returning None if missing."""
        items = list(groups) if groups is not None else self.list()
        return _group_find_by_path(items, path, sep=sep)

    def ensure_path(self, path: Union[str, Sequence[str]], *, sep: str = "/") -> Group:
        """Ensure every folder along ``path`` exists, creating missing levels in order."""
        parts = _split_group_path(path, sep=sep)
        by_parent_name: Dict[Tuple[Optional[str], str], Group] = {(g.parent_id, g.name): g for g in self.list()}
        parent_id: Optional[str] = None
        current: Optional[Group] = None
        for seg in parts:
            current = by_parent_name.get((parent_id, seg))
            if current is None:
                current = self.create(seg, parent_id=parent_id)
                by_parent_name[(parent_id, seg)] = current
            parent_id = current.id
        assert current is not None
        return current

    def path_of(
        self,
        group_id: str,
        *,
        sep: str = "/",
        groups: Optional[Sequence[Group]] = None,
    ) -> str:
        """Return the full nested path (e.g. ``'google/mi-3m'``) for ``group_id``."""
        items = list(groups) if groups is not None else self.list()
        return _group_path_of(items, group_id, sep=sep)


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

    async def create(
        self,
        name: str,
        *,
        description: Union[str, _UnsetType] = _UNSET,
        notepad: Union[str, _UnsetType] = _UNSET,
        group_id: Union[str, None, _UnsetType] = _UNSET,
        proxy_id: Union[str, None, _UnsetType] = _UNSET,
        custom_proxy: Union[str, Dict[str, Any], None, _UnsetType] = _UNSET,
        timezone: Union[str, _UnsetType] = _UNSET,
        chrome_language: Union[str, _UnsetType] = _UNSET,
        gpu_profile: Union[str, _UnsetType] = _UNSET,
        webrtc_mode: Union[str, _UnsetType] = _UNSET,
        geo: Union[Dict[str, Any], _UnsetType] = _UNSET,
        os: Union[str, _UnsetType] = _UNSET,
        windows_release: Union[str, _UnsetType] = _UNSET,
        hardware_concurrency: Union[int, _UnsetType] = _UNSET,
        device_memory: Union[int, _UnsetType] = _UNSET,
        fingerprint: Union[Dict[str, Any], _UnsetType] = _UNSET,
        home_url: Union[str, _UnsetType] = _UNSET,
        idle_timeout_minutes: Union[int, _UnsetType] = _UNSET,
        webauthn: Union[Dict[str, Any], _UnsetType] = _UNSET,
        **extra: Any,
    ) -> AsyncSession:
        body = _session_payload(
            name=name,
            description=description,
            notepad=notepad,
            group_id=group_id,
            proxy_id=proxy_id,
            custom_proxy=custom_proxy,
            timezone=timezone,
            chrome_language=chrome_language,
            gpu_profile=gpu_profile,
            webrtc_mode=webrtc_mode,
            geo=geo,
            os_type=os,
            windows_release=windows_release,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            fingerprint=fingerprint,
            home_url=home_url,
            idle_timeout_minutes=idle_timeout_minutes,
            webauthn=webauthn,
            extra=extra,
        )
        return await self._t.call("POST", "/sessions", json=body, parse=lambda d: self._session(d["session"]))

    async def update(
        self,
        session_id: str,
        *,
        name: Union[str, _UnsetType] = _UNSET,
        description: Union[str, _UnsetType] = _UNSET,
        notepad: Union[str, _UnsetType] = _UNSET,
        group_id: Union[str, None, _UnsetType] = _UNSET,
        proxy_id: Union[str, None, _UnsetType] = _UNSET,
        custom_proxy: Union[str, Dict[str, Any], None, _UnsetType] = _UNSET,
        timezone: Union[str, _UnsetType] = _UNSET,
        chrome_language: Union[str, _UnsetType] = _UNSET,
        gpu_profile: Union[str, _UnsetType] = _UNSET,
        webrtc_mode: Union[str, _UnsetType] = _UNSET,
        geo: Union[Dict[str, Any], _UnsetType] = _UNSET,
        os: Union[str, _UnsetType] = _UNSET,
        windows_release: Union[str, _UnsetType] = _UNSET,
        hardware_concurrency: Union[int, _UnsetType] = _UNSET,
        device_memory: Union[int, _UnsetType] = _UNSET,
        fingerprint: Union[Dict[str, Any], _UnsetType] = _UNSET,
        home_url: Union[str, _UnsetType] = _UNSET,
        idle_timeout_minutes: Union[int, _UnsetType] = _UNSET,
        webauthn: Union[Dict[str, Any], _UnsetType] = _UNSET,
        **extra: Any,
    ) -> AsyncSession:
        body = _session_payload(
            name=name,
            description=description,
            notepad=notepad,
            group_id=group_id,
            proxy_id=proxy_id,
            custom_proxy=custom_proxy,
            timezone=timezone,
            chrome_language=chrome_language,
            gpu_profile=gpu_profile,
            webrtc_mode=webrtc_mode,
            geo=geo,
            os_type=os,
            windows_release=windows_release,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            fingerprint=fingerprint,
            home_url=home_url,
            idle_timeout_minutes=idle_timeout_minutes,
            webauthn=webauthn,
            extra=extra,
        )
        return await self._t.call(
            "PATCH",
            f"/sessions/{_q(session_id)}",
            json=body,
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
    ) -> ProxyTestResult:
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
        with ExitStack() as stack:
            name, content = _open_archive_upload(archive, stack)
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
    ) -> ProxyTestResult:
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
    ) -> ProxyTestResult:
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

    async def find_by_path(
        self,
        path: Union[str, Sequence[str]],
        *,
        sep: str = "/",
        groups: Optional[Sequence[Group]] = None,
    ) -> Optional[Group]:
        items = list(groups) if groups is not None else await self.list()
        return _group_find_by_path(items, path, sep=sep)

    async def ensure_path(self, path: Union[str, Sequence[str]], *, sep: str = "/") -> Group:
        parts = _split_group_path(path, sep=sep)
        by_parent_name: Dict[Tuple[Optional[str], str], Group] = {(g.parent_id, g.name): g for g in await self.list()}
        parent_id: Optional[str] = None
        current: Optional[Group] = None
        for seg in parts:
            current = by_parent_name.get((parent_id, seg))
            if current is None:
                current = await self.create(seg, parent_id=parent_id)
                by_parent_name[(parent_id, seg)] = current
            parent_id = current.id
        assert current is not None
        return current

    async def path_of(
        self,
        group_id: str,
        *,
        sep: str = "/",
        groups: Optional[Sequence[Group]] = None,
    ) -> str:
        items = list(groups) if groups is not None else await self.list()
        return _group_path_of(items, group_id, sep=sep)
