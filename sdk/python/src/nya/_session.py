from __future__ import annotations

import asyncio
import io
import math
import os
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple, Union, cast
from urllib.parse import quote

from ._errors import (
    BadRequestError,
    NotFoundError,
    NyaTimeoutError,
    NyaTransportError,
    ServiceUnavailableError,
    SessionNotRunningError,
)
from ._models import (
    CdpClientInfo,
    CdpEndpoint,
    FileEntry,
    PageSummary,
    Passkey,
    PasskeyEvent,
    PasskeyWaitResult,
    ProxySummary,
    ProxyTestResult,
    Record,
    RuntimeInfo,
    Tab,
    WebAuthnStatus,
    Window,
)
from ._playwright import AsyncBrowserSession, BrowserSession, connect_context, connect_context_async
from ._transport import _UNSET, AsyncTransport, SyncTransport, _UnsetType, camelize

if TYPE_CHECKING:
    from ._client import AsyncNya, Nya

UploadItem = Union[str, os.PathLike, Tuple[str, bytes]]

_WAIT_CHUNK_SECONDS = 25
_CONTENT_DISP_RE = re.compile(r'filename="?([^";]+)"?')


def _q(value: str) -> str:
    return quote(str(value), safe="")


def _plain(value: Union[Dict[str, Any], Record]) -> Dict[str, Any]:
    return value.to_dict() if isinstance(value, Record) else dict(value)


def _upload_parts(files: Union[UploadItem, Iterable[UploadItem]]) -> List[Tuple[str, Tuple[str, bytes]]]:
    items = [files] if isinstance(files, (str, os.PathLike, tuple)) else list(files)
    parts: List[Tuple[str, Tuple[str, bytes]]] = []
    for item in items:
        if isinstance(item, tuple):
            name, content = item
        else:
            p = Path(item)
            name, content = p.name, p.read_bytes()
        parts.append(("files", (name, content)))
    return parts


def _image_part(image: UploadItem) -> Tuple[str, bytes]:
    if isinstance(image, tuple):
        return image
    p = Path(image)
    return p.name, p.read_bytes()


def _wait_chunk(deadline: float) -> int:
    # Short long-polls stay under reverse-proxy idle timeouts and the server's 300s cap.
    return max(0, min(_WAIT_CHUNK_SECONDS, math.ceil(deadline - time.monotonic())))


def _wait_params(kind: Optional[str], rp_id: Optional[str], after: int, chunk: int) -> Dict[str, Any]:
    params: Dict[str, Any] = {"after": after, "timeout": chunk}
    if kind:
        params["kind"] = kind
    if rp_id:
        params["rpId"] = rp_id
    return params


def _events_params(
    after: int,
    limit: int,
    kind: Optional[str],
    rp_id: Optional[str],
    order: str,
) -> Dict[str, Any]:
    params: Dict[str, Any] = {"after": after, "limit": limit, "order": order}
    if kind:
        params["kind"] = kind
    if rp_id:
        params["rpId"] = rp_id
    return params


def _screenshot_body(
    target_id: Optional[str],
    source: str,
    format: str,
    quality: Optional[int],
    full_page: bool,
    window: Optional[str],
) -> Dict[str, Any]:
    body: Dict[str, Any] = {"source": source, "format": format, "fullPage": full_page}
    if target_id:
        body["targetId"] = target_id
    if quality is not None:
        body["quality"] = quality
    if window:
        body["window"] = window
    return body


def _summary_body(target_id: Optional[str], max_text: int, max_elements: int) -> Dict[str, Any]:
    body: Dict[str, Any] = {"maxText": max_text, "maxElements": max_elements}
    if target_id:
        body["targetId"] = target_id
    return body


def _filename_from_headers(headers: Dict[str, str], fallback: str) -> str:
    disp = headers.get("content-disposition", "")
    match = _CONTENT_DISP_RE.search(disp)
    raw = match.group(1) if match else fallback
    safe = Path(raw).name
    return safe or fallback


def _prepare_export_dir(dest: Union[str, os.PathLike, None]) -> Tuple[Path, bool, Optional[Path]]:
    """Return ``(tmp_dir, is_dir_target, explicit_path)`` for streaming export."""
    if dest is None:
        return Path.cwd(), True, None
    raw_str = os.fspath(dest)
    p = Path(dest)
    ends_with_sep = isinstance(raw_str, str) and (raw_str.endswith("/") or (os.sep != "/" and raw_str.endswith(os.sep)))
    if ends_with_sep or (p.exists() and p.is_dir()):
        return p, True, p
    return p.parent, False, p


def _resolve_export_target(
    tmp_dir: Path,
    is_dir_target: bool,
    explicit_path: Optional[Path],
    headers: Dict[str, str],
    session_id: str,
) -> Path:
    default_name = _filename_from_headers(headers, f"{session_id}.nya-session.tar.gz")
    if is_dir_target or explicit_path is None:
        return tmp_dir / default_name
    return explicit_path


def _resolve_download_target(remote_path: str, dest: Union[str, os.PathLike, None]) -> Path:
    target = Path(dest) if dest is not None else Path.cwd()
    if target.is_dir():
        target = target / Path(remote_path).name
    return target


def _new_part_file(directory: Path, prefix: str) -> Tuple[Any, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    fh = tempfile.NamedTemporaryFile(
        mode="wb",
        dir=directory,
        prefix=prefix,
        suffix=".part",
        delete=False,
    )
    return fh, Path(fh.name)


def _cleanup_part_file(part_path: Path) -> None:
    try:
        part_path.unlink()
    except OSError:
        pass


def _wait_http_timeout(chunk: int, remaining: float) -> float:
    if remaining <= 0:
        return 10.0
    return max(2.0, min(float(chunk) + 15.0, remaining + 5.0))


def _build_proxy_summary(data: Dict[str, Any]) -> ProxySummary:
    raw = data.get("proxySummary")
    if isinstance(raw, dict):
        return ProxySummary(raw)
    custom = data.get("customProxy")
    if isinstance(custom, dict):
        return ProxySummary(
            {
                "kind": "custom",
                "id": None,
                "name": None,
                "type": custom.get("type") or "none",
                "host": custom.get("host") or "",
                "port": custom.get("port"),
                "username": custom.get("username") or "",
                "viaProxyId": custom.get("viaProxyId"),
                "lastTestAt": custom.get("lastTestAt"),
                "lastTest": custom.get("lastTest"),
            }
        )
    proxy = data.get("proxy")
    if data.get("proxyId") and isinstance(proxy, dict) and proxy.get("type") not in (None, "none"):
        return ProxySummary(
            {
                "kind": "saved",
                "id": data.get("proxyId"),
                "name": None,
                "type": proxy.get("type") or "none",
                "host": proxy.get("host") or "",
                "port": proxy.get("port"),
                "username": proxy.get("username") or "",
                "viaProxyId": proxy.get("viaProxyId"),
                "lastTestAt": None,
                "lastTest": None,
            }
        )
    return ProxySummary(
        {
            "kind": "none",
            "id": None,
            "name": None,
            "type": "none",
            "host": "",
            "port": None,
            "username": "",
            "viaProxyId": None,
            "lastTestAt": None,
            "lastTest": None,
        }
    )


class _SessionBase(Record):
    """Typed read-only properties shared by :class:`Session` and :class:`AsyncSession`."""

    @property
    def id(self) -> str:
        return str(self._data.get("id") or "")

    @property
    def name(self) -> str:
        return str(self._data.get("name") or "")

    @property
    def description(self) -> str:
        return str(self._data.get("description") or "")

    @property
    def group_id(self) -> Optional[str]:
        return self._data.get("groupId")

    @property
    def proxy_id(self) -> Optional[str]:
        return self._data.get("proxyId")

    @property
    def custom_proxy(self) -> Optional[Record]:
        raw = self._data.get("customProxy")
        return Record(raw) if isinstance(raw, dict) else None

    @property
    def proxy(self) -> Record:
        raw = self._data.get("proxy")
        return Record(raw) if isinstance(raw, dict) else Record({})

    @property
    def proxy_summary(self) -> ProxySummary:
        return _build_proxy_summary(self._data)

    @property
    def fingerprint(self) -> Optional[Record]:
        raw = self._data.get("fingerprint")
        return Record(raw) if isinstance(raw, dict) else None

    @property
    def timezone(self) -> Optional[str]:
        return self._data.get("timezone")

    @property
    def chrome_language(self) -> Optional[str]:
        return self._data.get("chromeLanguage")

    @property
    def home_url(self) -> str:
        return str(self._data.get("homeUrl") or "")

    @property
    def idle_timeout_minutes(self) -> int:
        return int(self._data.get("idleTimeoutMinutes") or 0)

    @property
    def webauthn_config(self) -> Optional[Record]:
        raw = self._data.get("webauthn")
        return Record(raw) if isinstance(raw, dict) else None

    @property
    def runtime(self) -> RuntimeInfo:
        raw = self._data.get("runtime")
        return RuntimeInfo(raw if isinstance(raw, dict) else {})

    @property
    def running(self) -> bool:
        return bool((self._data.get("runtime") or {}).get("running"))

    @property
    def notepad(self) -> Optional[str]:
        return self._data.get("notepad")

    @property
    def can_notepad(self) -> bool:
        return bool(self._data.get("canNotepad"))

    @property
    def password_count(self) -> Optional[int]:
        return self._data.get("passwordCount")

    @property
    def passkey_count(self) -> Optional[int]:
        return self._data.get("passkeyCount")

    @property
    def grants(self) -> Optional[List[Record]]:
        raw = self._data.get("grants")
        if raw is None:
            return None
        return [Record(g) for g in raw if isinstance(g, dict)]

    @property
    def created_at(self) -> Optional[str]:
        return self._data.get("createdAt")

    @property
    def updated_at(self) -> Optional[str]:
        return self._data.get("updatedAt")

    def _path(self, leaf: str = "") -> str:
        return f"/sessions/{_q(self.id)}{leaf}"

    def _io_path(self, window: Optional[str], leaf: str) -> str:
        if window and window != "main":
            return self._path(f"/subs/{_q(window)}{leaf}")
        return self._path(leaf)

    def _absorb_data(self, other: Record) -> None:
        self._data = dict(other._data)


# =========================================================================
# Synchronous Session & Sub-resources
# =========================================================================


class Session(_SessionBase):
    """A synchronous browser session handle."""

    def __init__(self, client: "Nya", data: Dict[str, Any]) -> None:
        super().__init__(data)
        self._client = client
        self._t: SyncTransport = client._transport
        self.files = FilesResource(client, self.id)
        self.windows = WindowsResource(client, self.id)
        self.webauthn = WebAuthnResource(client, self.id)
        self.passkeys = PasskeysResource(client, self.id)

    def refresh(self, *, redact: bool = False) -> "Session":
        fresh = self._client.sessions.get(self.id, redact=redact)
        self._absorb_data(fresh)
        return self

    def update(
        self,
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
    ) -> "Session":
        fresh = self._client.sessions.update(
            self.id,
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
            os=os,
            windows_release=windows_release,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            fingerprint=fingerprint,
            home_url=home_url,
            idle_timeout_minutes=idle_timeout_minutes,
            webauthn=webauthn,
            **extra,
        )
        self._absorb_data(fresh)
        return self

    def delete(self) -> None:
        self._client.sessions.delete(self.id)

    def start(self, url: Optional[str] = None) -> "Session":
        fresh = self._client.sessions.start(self.id, url=url)
        self._absorb_data(fresh)
        return self

    def stop(self) -> None:
        self._client.sessions.stop(self.id)
        self._data["runtime"] = {"running": False, "cdpClients": 0, "windows": []}

    def restart(self, url: Optional[str] = None) -> RuntimeInfo:
        runtime = self._client.sessions.restart(self.id, url=url)
        self._data["runtime"] = runtime.to_dict()
        return runtime

    def set_proxy(self, proxy_id: Optional[str] = None, *, custom: Optional[Any] = None) -> "Session":
        fresh = self._client.sessions.set_proxy(self.id, proxy_id, custom=custom)
        self._absorb_data(fresh)
        return self

    def test_proxy(self, *, timeout_ms: Optional[int] = None, target_url: Optional[str] = None) -> ProxyTestResult:
        return self._client.sessions.test_proxy(self.id, timeout_ms=timeout_ms, target_url=target_url)

    def regenerate_fingerprint(self) -> "Session":
        fresh = self._client.sessions.regenerate_fingerprint(self.id)
        self._absorb_data(fresh)
        return self

    def cdp(self) -> CdpEndpoint:
        """CDP endpoint of the running browser. Raises SessionNotRunningError when stopped."""
        return self._client.sessions.cdp(self.id)

    def cdp_clients(self) -> List[CdpClientInfo]:
        """Active CDP client connections attached to this session."""
        return self._t.call(
            "GET",
            self._path("/cdp/clients"),
            parse=lambda d: [CdpClientInfo(c) for c in d.get("clients", [])],
        )

    def kick_cdp_client(self, client_id: str) -> None:
        """Disconnect one active CDP client."""
        self._t.call("DELETE", self._path(f"/cdp/clients/{_q(client_id)}"), parse=lambda _d: None)

    def kick_all_cdp_clients(self) -> int:
        """Disconnect all active CDP clients permitted for this key. Returns count disconnected."""
        return self._t.call("DELETE", self._path("/cdp/clients"), parse=lambda d: int(d.get("kicked", 0)))

    def tabs(self) -> List[Tab]:
        """List open browser tabs without launching Playwright or consuming a CDP slot."""
        return self._t.call(
            "GET",
            self._path("/tabs"),
            parse=lambda d: [Tab(t) for t in d.get("tabs", [])],
        )

    def screenshot(
        self,
        target_id: Optional[str] = None,
        *,
        source: str = "cdp",
        format: str = "png",
        quality: Optional[int] = None,
        full_page: bool = False,
        window: Optional[str] = None,
        fallback_x11: bool = False,
        save_to: Union[str, os.PathLike, None] = None,
    ) -> bytes:
        """Capture a screenshot via server-side CDP (default), X11, or ``auto``/``fallback_x11``."""
        want_fallback = (fallback_x11 and source == "cdp") or source == "auto"
        req_source = "auto" if want_fallback else source
        try:
            data, _headers = self._t.call_bytes(
                "POST",
                self._path("/screenshot"),
                json=_screenshot_body(target_id, req_source, format, quality, full_page, window),
            )
        except BadRequestError:
            if not want_fallback:
                raise
            # Older servers only accept "cdp" / "x11"; fall back client-side.
            try:
                data, _headers = self._t.call_bytes(
                    "POST",
                    self._path("/screenshot"),
                    json=_screenshot_body(target_id, "cdp", format, quality, full_page, window),
                )
            except (ServiceUnavailableError, NotFoundError) as cdp_err:
                try:
                    data, _headers = self._t.call_bytes(
                        "POST",
                        self._path("/screenshot"),
                        json=_screenshot_body(None, "x11", "png", None, False, window),
                    )
                except Exception:
                    raise cdp_err from None
        if save_to is not None:
            dest = Path(save_to)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        return data

    def page_summary(
        self,
        target_id: Optional[str] = None,
        *,
        max_text: int = 4000,
        max_elements: int = 50,
    ) -> PageSummary:
        """Return lightweight diagnostic metadata (URL, title, visible text, interactive elements)."""
        return self._t.call(
            "POST",
            self._path("/page-summary"),
            json=_summary_body(target_id, max_text, max_elements),
            parse=lambda d: PageSummary(d.get("summary") or {}),
        )

    def ensure_running(self, url: Optional[str] = None, timeout: float = 90.0) -> CdpEndpoint:
        """Start the session if needed and wait until its browser accepts CDP connections."""
        deadline = time.monotonic() + timeout
        started = False
        while True:
            try:
                return self.cdp()
            except SessionNotRunningError:
                if started and time.monotonic() > deadline:
                    raise
                if not started:
                    self.start(url)
                    started = True
                    continue
            except ServiceUnavailableError:
                if time.monotonic() > deadline:
                    raise
            time.sleep(0.5)

    def connect(self, playwright: Any, *, url: Optional[str] = None, timeout: float = 90.0) -> Any:
        """Attach a sync Playwright/Patchright instance and return the persistent BrowserContext.

        ``url`` is passed to ``ensure_running()`` and applies when the session is started from stopped state.
        """
        return connect_context(self, playwright, timeout, url=url)

    def browser(
        self,
        *,
        driver: str = "auto",
        url: Optional[str] = None,
        timeout: float = 90.0,
    ) -> BrowserSession:
        """Context manager that starts Playwright/Patchright, connects, and yields the persistent context.

        ``url`` is passed to ``ensure_running()`` and applies when the session is started from stopped state.
        """
        return BrowserSession(self, driver=driver, timeout=timeout, url=url)

    def get_notepad(self) -> str:
        return self._t.call("GET", self._path("/notepad"), parse=lambda d: str(d.get("notepad", "")))

    def set_notepad(self, text: str) -> str:
        return self._t.call(
            "PUT", self._path("/notepad"), json={"notepad": text}, parse=lambda d: str(d.get("notepad", ""))
        )

    def resize_display(self, width: int, height: int, *, window: Optional[str] = None) -> Record:
        """Resize the X desktop framebuffer and maximize Chrome to fit."""
        return self._t.call(
            "POST",
            self._io_path(window, "/display"),
            json={"width": int(width), "height": int(height)},
            parse=Record,
        )

    def logs(self, file: str = "chrome", *, tail: int = 200) -> Record:
        """Fetch recent session logs (admin only). ``file`` is chrome, x11vnc, openbox, or xvfb."""
        return self._t.call(
            "GET",
            f"/monitor/sessions/{_q(self.id)}/logs",
            params={"file": file, "tail": tail},
            parse=Record,
        )

    def export(self, dest: Union[str, os.PathLike, None] = None) -> Path:
        """Stream-export the session archive to disk via a temporary ``.part`` file (admin only)."""
        tmp_dir, is_dir_target, explicit_path = _prepare_export_dir(dest)
        fh, part_path = _new_part_file(tmp_dir, ".nya-export-")
        try:
            with fh:
                headers = self._t.stream_to(self._path("/export"), None, fh.write)
            target = _resolve_export_target(tmp_dir, is_dir_target, explicit_path, headers, self.id)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part_path, target)
            return target
        except BaseException:
            _cleanup_part_file(part_path)
            raise

    def type_text(self, text: str, *, window: Optional[str] = None) -> None:
        """Type text through the X server (OS-level key events, no CDP involved)."""
        self._t.call("POST", self._io_path(window, "/type"), json={"text": text}, parse=lambda _d: None)

    def get_clipboard(self, *, window: Optional[str] = None) -> Record:
        return self._t.call("GET", self._io_path(window, "/clipboard"), parse=Record)

    def set_clipboard(self, text: str, *, window: Optional[str] = None) -> Record:
        return self._t.call("PUT", self._io_path(window, "/clipboard"), json={"text": text}, parse=Record)

    def set_clipboard_image(self, image: UploadItem, *, window: Optional[str] = None) -> Record:
        """Put a PNG or WebP image into the session clipboard (path or ``(name, bytes)``)."""
        name, content = _image_part(image)
        return self._t.call(
            "POST",
            self._io_path(window, "/clipboard/image"),
            files={"image": (name, content)},
            parse=Record,
        )

    def set_clipboard_files(self, paths: Iterable[str], *, window: Optional[str] = None) -> Record:
        """Put relative paths from the session shared folder into the clipboard as file URIs."""
        return self._t.call(
            "POST",
            self._io_path(window, "/clipboard/files"),
            json={"paths": list(paths)},
            parse=Record,
        )


class WindowsResource:
    """Desktop windows of a session (the main window plus extra desktops)."""

    def __init__(self, client: "Nya", session_id: str) -> None:
        self._t: SyncTransport = client._transport
        self._base = f"/sessions/{_q(session_id)}/windows"

    def list(self) -> List[Window]:
        return self._t.call("GET", self._base, parse=lambda d: [Window(w) for w in d.get("windows", [])])

    def open(self, url: Optional[str] = None, *, takeover: bool = False) -> Window:
        body: Dict[str, Any] = {"takeover": takeover}
        if url:
            body["url"] = url
        return self._t.call("POST", self._base, json=body, parse=lambda d: Window(d["window"]))

    def close(self, window_id: str) -> None:
        self._t.call("DELETE", f"{self._base}/{_q(window_id)}", parse=lambda _d: None)


class FilesResource:
    """Files in the session's shared folder. Browser downloads land here too."""

    def __init__(self, client: "Nya", session_id: str) -> None:
        self._t: SyncTransport = client._transport
        self._base = f"/sessions/{_q(session_id)}/files"

    def list(self, path: str = ".") -> List[FileEntry]:
        return self._t.call(
            "GET", self._base, params={"path": path}, parse=lambda d: [FileEntry(e) for e in d.get("entries", [])]
        )

    def downloads(self) -> List[Record]:
        return self._t.call(
            "GET", f"{self._base}/downloads", parse=lambda d: [Record(x) for x in d.get("downloads", [])]
        )

    def uploads(self) -> List[Record]:
        return self._t.call("GET", f"{self._base}/uploads", parse=lambda d: [Record(x) for x in d.get("uploads", [])])

    def mkdir(self, path: str) -> None:
        self._t.call("POST", f"{self._base}/mkdir", json={"path": path}, parse=lambda _d: None)

    def delete(self, path: str) -> None:
        self._t.call("DELETE", self._base, params={"path": path}, parse=lambda _d: None)

    def upload(self, files: Union[UploadItem, Iterable[UploadItem]], *, dir: str = ".") -> List[Record]:
        return self._t.call(
            "POST",
            f"{self._base}/upload",
            params={"dir": dir},
            files=_upload_parts(files),
            parse=lambda d: [Record(x) for x in d.get("files", [])],
        )

    def read_bytes(self, path: str) -> bytes:
        buf = io.BytesIO()
        self._t.stream_to(f"{self._base}/download", {"path": path}, buf.write)
        return buf.getvalue()

    def download(self, path: str, dest: Union[str, os.PathLike, None] = None) -> Path:
        target = _resolve_download_target(path, dest)
        fh, part_path = _new_part_file(target.parent, ".nya-download-")
        try:
            with fh:
                self._t.stream_to(f"{self._base}/download", {"path": path}, fh.write)
            os.replace(part_path, target)
            return target
        except BaseException:
            _cleanup_part_file(part_path)
            raise


class WebAuthnResource:
    """Server-held virtual authenticator of a session."""

    def __init__(self, client: "Nya", session_id: str) -> None:
        self._t: SyncTransport = client._transport
        self._base = f"/sessions/{_q(session_id)}/webauthn"

    def get(self) -> WebAuthnStatus:
        return self._t.call("GET", self._base, parse=WebAuthnStatus)

    def configure(
        self,
        enabled: Optional[bool] = None,
        *,
        provider: Optional[str] = None,
        **options: Any,
    ) -> WebAuthnStatus:
        body: Dict[str, Any] = {}
        if enabled is not None:
            body["enabled"] = enabled
        if provider is not None:
            body["provider"] = provider
        if options:
            body["options"] = camelize(options, max_depth=2)
        return self._t.call("PUT", self._base, json=body, parse=WebAuthnStatus)

    def enable(self, *, provider: Optional[str] = None, **options: Any) -> WebAuthnStatus:
        return self.configure(True, provider=provider, **options)

    def disable(self) -> WebAuthnStatus:
        return self.configure(False)


class PasskeysResource:
    """Passkeys stored for a session, private keys included."""

    def __init__(self, client: "Nya", session_id: str) -> None:
        self._t: SyncTransport = client._transport
        self._base = f"/sessions/{_q(session_id)}/passkeys"

    def list(self, rp_id: Optional[str] = None, status: Optional[str] = None) -> List[Passkey]:
        params: Dict[str, Any] = {}
        if rp_id:
            params["rpId"] = rp_id
        if status:
            params["status"] = status
        return self._t.call(
            "GET", self._base, params=params, parse=lambda d: [Passkey(p) for p in d.get("passkeys", [])]
        )

    def get(self, passkey_id: str) -> Passkey:
        return self._t.call("GET", f"{self._base}/{_q(passkey_id)}", parse=lambda d: Passkey(d["passkey"]))

    def import_(
        self, credential: Union[Dict[str, Any], Record, Iterable[Union[Dict[str, Any], Record]]]
    ) -> Union[Passkey, List[Passkey]]:
        if isinstance(credential, (dict, Record)):
            return self._t.call(
                "POST", self._base, json=camelize(_plain(credential), max_depth=2), parse=lambda d: Passkey(d["passkey"])
            )
        seq = cast(Iterable[Union[Dict[str, Any], Record]], credential)
        items = [camelize(_plain(c), max_depth=2) for c in seq]
        return self._t.call(
            "POST", self._base, json={"passkeys": items}, parse=lambda d: [Passkey(p) for p in d.get("passkeys", [])]
        )

    def update(self, passkey_id: str, *, label: Optional[str] = None, sign_count: Optional[int] = None) -> Passkey:
        body: Dict[str, Any] = {}
        if label is not None:
            body["label"] = label
        if sign_count is not None:
            body["signCount"] = sign_count
        return self._t.call(
            "PATCH", f"{self._base}/{_q(passkey_id)}", json=body, parse=lambda d: Passkey(d["passkey"])
        )

    def delete(self, passkey_id: str) -> None:
        self._t.call("DELETE", f"{self._base}/{_q(passkey_id)}", parse=lambda _d: None)

    def cursor(self) -> int:
        return self._t.call("GET", f"{self._base}/cursor", parse=lambda d: int(d.get("cursor", 0)))

    def events(
        self,
        after: int = 0,
        limit: int = 200,
        *,
        kind: Optional[str] = None,
        rp_id: Optional[str] = None,
        order: str = "asc",
    ) -> List[PasskeyEvent]:
        return self._t.call(
            "GET",
            f"{self._base}/events",
            params=_events_params(after, limit, kind, rp_id, order),
            parse=lambda d: [PasskeyEvent(e) for e in d.get("events", [])],
        )

    def expect(
        self, kind: Optional[str] = "added", *, rp_id: Optional[str] = None, timeout: float = 60
    ) -> "PasskeyExpectation":
        return PasskeyExpectation(self, kind, rp_id, timeout)

    def wait(
        self,
        kind: Optional[str] = "added",
        *,
        rp_id: Optional[str] = None,
        after: Optional[int] = None,
        timeout: float = 60,
    ) -> PasskeyWaitResult:
        if after is None:
            after = self.cursor()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            chunk = _wait_chunk(deadline)
            params = _wait_params(kind, rp_id, after, chunk)
            http_timeout = _wait_http_timeout(chunk, remaining)
            try:
                r = self._t.call(
                    "GET",
                    f"{self._base}/wait",
                    params=params,
                    timeout=http_timeout,
                    retry=False,
                    parse=PasskeyWaitResult,
                )
            except (NyaTimeoutError, ServiceUnavailableError, NyaTransportError):
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise NyaTimeoutError(f"no passkey event within {timeout}s", code="TIMEOUT") from None
                time.sleep(min(0.5, rem))
                continue
            if not r.timed_out:
                return r
            if time.monotonic() >= deadline:
                raise NyaTimeoutError(f"no passkey event within {timeout}s", code="TIMEOUT")


class PasskeyExpectation:
    """Returned by :meth:`PasskeysResource.expect`; ``value`` is a :class:`PasskeyWaitResult`."""

    def __init__(self, resource: PasskeysResource, kind: Optional[str], rp_id: Optional[str], timeout: float) -> None:
        self._resource = resource
        self._kind = kind
        self._rp_id = rp_id
        self._timeout = timeout
        self._after = 0
        self._value: Optional[PasskeyWaitResult] = None

    @property
    def value(self) -> PasskeyWaitResult:
        if self._value is None:
            raise RuntimeError("the passkey event is available after the with block")
        return self._value

    def __enter__(self) -> "PasskeyExpectation":
        self._after = self._resource.cursor()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is None:
            self._value = self._resource.wait(
                self._kind, rp_id=self._rp_id, after=self._after, timeout=self._timeout
            )


# =========================================================================
# Asynchronous Session & Sub-resources
# =========================================================================


class AsyncSession(_SessionBase):
    """An asynchronous browser session handle."""

    def __init__(self, client: "AsyncNya", data: Dict[str, Any]) -> None:
        super().__init__(data)
        self._client = client
        self._t: AsyncTransport = client._transport
        self.files = AsyncFilesResource(client, self.id)
        self.windows = AsyncWindowsResource(client, self.id)
        self.webauthn = AsyncWebAuthnResource(client, self.id)
        self.passkeys = AsyncPasskeysResource(client, self.id)

    async def refresh(self, *, redact: bool = False) -> "AsyncSession":
        fresh = await self._client.sessions.get(self.id, redact=redact)
        self._absorb_data(fresh)
        return self

    async def update(
        self,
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
    ) -> "AsyncSession":
        fresh = await self._client.sessions.update(
            self.id,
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
            os=os,
            windows_release=windows_release,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            fingerprint=fingerprint,
            home_url=home_url,
            idle_timeout_minutes=idle_timeout_minutes,
            webauthn=webauthn,
            **extra,
        )
        self._absorb_data(fresh)
        return self

    async def delete(self) -> None:
        await self._client.sessions.delete(self.id)

    async def start(self, url: Optional[str] = None) -> "AsyncSession":
        fresh = await self._client.sessions.start(self.id, url=url)
        self._absorb_data(fresh)
        return self

    async def stop(self) -> None:
        await self._client.sessions.stop(self.id)
        self._data["runtime"] = {"running": False, "cdpClients": 0, "windows": []}

    async def restart(self, url: Optional[str] = None) -> RuntimeInfo:
        runtime = await self._client.sessions.restart(self.id, url=url)
        self._data["runtime"] = runtime.to_dict()
        return runtime

    async def set_proxy(self, proxy_id: Optional[str] = None, *, custom: Optional[Any] = None) -> "AsyncSession":
        fresh = await self._client.sessions.set_proxy(self.id, proxy_id, custom=custom)
        self._absorb_data(fresh)
        return self

    async def test_proxy(self, *, timeout_ms: Optional[int] = None, target_url: Optional[str] = None) -> ProxyTestResult:
        return await self._client.sessions.test_proxy(self.id, timeout_ms=timeout_ms, target_url=target_url)

    async def regenerate_fingerprint(self) -> "AsyncSession":
        fresh = await self._client.sessions.regenerate_fingerprint(self.id)
        self._absorb_data(fresh)
        return self

    async def cdp(self) -> CdpEndpoint:
        return await self._client.sessions.cdp(self.id)

    async def cdp_clients(self) -> List[CdpClientInfo]:
        return await self._t.call(
            "GET",
            self._path("/cdp/clients"),
            parse=lambda d: [CdpClientInfo(c) for c in d.get("clients", [])],
        )

    async def kick_cdp_client(self, client_id: str) -> None:
        await self._t.call("DELETE", self._path(f"/cdp/clients/{_q(client_id)}"), parse=lambda _d: None)

    async def kick_all_cdp_clients(self) -> int:
        return await self._t.call("DELETE", self._path("/cdp/clients"), parse=lambda d: int(d.get("kicked", 0)))

    async def tabs(self) -> List[Tab]:
        return await self._t.call(
            "GET",
            self._path("/tabs"),
            parse=lambda d: [Tab(t) for t in d.get("tabs", [])],
        )

    async def screenshot(
        self,
        target_id: Optional[str] = None,
        *,
        source: str = "cdp",
        format: str = "png",
        quality: Optional[int] = None,
        full_page: bool = False,
        window: Optional[str] = None,
        fallback_x11: bool = False,
        save_to: Union[str, os.PathLike, None] = None,
    ) -> bytes:
        want_fallback = (fallback_x11 and source == "cdp") or source == "auto"
        req_source = "auto" if want_fallback else source
        try:
            data, _headers = await self._t.call_bytes(
                "POST",
                self._path("/screenshot"),
                json=_screenshot_body(target_id, req_source, format, quality, full_page, window),
            )
        except BadRequestError:
            if not want_fallback:
                raise
            try:
                data, _headers = await self._t.call_bytes(
                    "POST",
                    self._path("/screenshot"),
                    json=_screenshot_body(target_id, "cdp", format, quality, full_page, window),
                )
            except (ServiceUnavailableError, NotFoundError) as cdp_err:
                try:
                    data, _headers = await self._t.call_bytes(
                        "POST",
                        self._path("/screenshot"),
                        json=_screenshot_body(None, "x11", "png", None, False, window),
                    )
                except Exception:
                    raise cdp_err from None
        if save_to is not None:
            dest = Path(save_to)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        return data

    async def page_summary(
        self,
        target_id: Optional[str] = None,
        *,
        max_text: int = 4000,
        max_elements: int = 50,
    ) -> PageSummary:
        return await self._t.call(
            "POST",
            self._path("/page-summary"),
            json=_summary_body(target_id, max_text, max_elements),
            parse=lambda d: PageSummary(d.get("summary") or {}),
        )

    async def ensure_running(self, url: Optional[str] = None, timeout: float = 90.0) -> CdpEndpoint:
        deadline = time.monotonic() + timeout
        started = False
        while True:
            try:
                return await self.cdp()
            except SessionNotRunningError:
                if started and time.monotonic() > deadline:
                    raise
                if not started:
                    await self.start(url)
                    started = True
                    continue
            except ServiceUnavailableError:
                if time.monotonic() > deadline:
                    raise
            await asyncio.sleep(0.5)

    async def connect(self, playwright: Any, *, url: Optional[str] = None, timeout: float = 90.0) -> Any:
        return await connect_context_async(self, playwright, timeout, url=url)

    def browser(
        self,
        *,
        driver: str = "auto",
        url: Optional[str] = None,
        timeout: float = 90.0,
    ) -> AsyncBrowserSession:
        return AsyncBrowserSession(self, driver=driver, timeout=timeout, url=url)

    async def get_notepad(self) -> str:
        return await self._t.call("GET", self._path("/notepad"), parse=lambda d: str(d.get("notepad", "")))

    async def set_notepad(self, text: str) -> str:
        return await self._t.call(
            "PUT", self._path("/notepad"), json={"notepad": text}, parse=lambda d: str(d.get("notepad", ""))
        )

    async def resize_display(self, width: int, height: int, *, window: Optional[str] = None) -> Record:
        return await self._t.call(
            "POST",
            self._io_path(window, "/display"),
            json={"width": int(width), "height": int(height)},
            parse=Record,
        )

    async def logs(self, file: str = "chrome", *, tail: int = 200) -> Record:
        return await self._t.call(
            "GET",
            f"/monitor/sessions/{_q(self.id)}/logs",
            params={"file": file, "tail": tail},
            parse=Record,
        )

    async def export(self, dest: Union[str, os.PathLike, None] = None) -> Path:
        tmp_dir, is_dir_target, explicit_path = _prepare_export_dir(dest)
        fh, part_path = _new_part_file(tmp_dir, ".nya-export-")
        try:
            with fh:
                headers = await self._t.stream_to(self._path("/export"), None, fh.write)
            target = _resolve_export_target(tmp_dir, is_dir_target, explicit_path, headers, self.id)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part_path, target)
            return target
        except BaseException:
            _cleanup_part_file(part_path)
            raise

    async def type_text(self, text: str, *, window: Optional[str] = None) -> None:
        await self._t.call("POST", self._io_path(window, "/type"), json={"text": text}, parse=lambda _d: None)

    async def get_clipboard(self, *, window: Optional[str] = None) -> Record:
        return await self._t.call("GET", self._io_path(window, "/clipboard"), parse=Record)

    async def set_clipboard(self, text: str, *, window: Optional[str] = None) -> Record:
        return await self._t.call("PUT", self._io_path(window, "/clipboard"), json={"text": text}, parse=Record)

    async def set_clipboard_image(self, image: UploadItem, *, window: Optional[str] = None) -> Record:
        name, content = _image_part(image)
        return await self._t.call(
            "POST",
            self._io_path(window, "/clipboard/image"),
            files={"image": (name, content)},
            parse=Record,
        )

    async def set_clipboard_files(self, paths: Iterable[str], *, window: Optional[str] = None) -> Record:
        return await self._t.call(
            "POST",
            self._io_path(window, "/clipboard/files"),
            json={"paths": list(paths)},
            parse=Record,
        )


class AsyncWindowsResource:
    def __init__(self, client: "AsyncNya", session_id: str) -> None:
        self._t: AsyncTransport = client._transport
        self._base = f"/sessions/{_q(session_id)}/windows"

    async def list(self) -> List[Window]:
        return await self._t.call("GET", self._base, parse=lambda d: [Window(w) for w in d.get("windows", [])])

    async def open(self, url: Optional[str] = None, *, takeover: bool = False) -> Window:
        body: Dict[str, Any] = {"takeover": takeover}
        if url:
            body["url"] = url
        return await self._t.call("POST", self._base, json=body, parse=lambda d: Window(d["window"]))

    async def close(self, window_id: str) -> None:
        await self._t.call("DELETE", f"{self._base}/{_q(window_id)}", parse=lambda _d: None)


class AsyncFilesResource:
    def __init__(self, client: "AsyncNya", session_id: str) -> None:
        self._t: AsyncTransport = client._transport
        self._base = f"/sessions/{_q(session_id)}/files"

    async def list(self, path: str = ".") -> List[FileEntry]:
        return await self._t.call(
            "GET", self._base, params={"path": path}, parse=lambda d: [FileEntry(e) for e in d.get("entries", [])]
        )

    async def downloads(self) -> List[Record]:
        return await self._t.call(
            "GET", f"{self._base}/downloads", parse=lambda d: [Record(x) for x in d.get("downloads", [])]
        )

    async def uploads(self) -> List[Record]:
        return await self._t.call(
            "GET", f"{self._base}/uploads", parse=lambda d: [Record(x) for x in d.get("uploads", [])]
        )

    async def mkdir(self, path: str) -> None:
        await self._t.call("POST", f"{self._base}/mkdir", json={"path": path}, parse=lambda _d: None)

    async def delete(self, path: str) -> None:
        await self._t.call("DELETE", self._base, params={"path": path}, parse=lambda _d: None)

    async def upload(self, files: Union[UploadItem, Iterable[UploadItem]], *, dir: str = ".") -> List[Record]:
        return await self._t.call(
            "POST",
            f"{self._base}/upload",
            params={"dir": dir},
            files=_upload_parts(files),
            parse=lambda d: [Record(x) for x in d.get("files", [])],
        )

    async def read_bytes(self, path: str) -> bytes:
        buf = io.BytesIO()
        await self._t.stream_to(f"{self._base}/download", {"path": path}, buf.write)
        return buf.getvalue()

    async def download(self, path: str, dest: Union[str, os.PathLike, None] = None) -> Path:
        target = _resolve_download_target(path, dest)
        fh, part_path = _new_part_file(target.parent, ".nya-download-")
        try:
            with fh:
                await self._t.stream_to(f"{self._base}/download", {"path": path}, fh.write)
            os.replace(part_path, target)
            return target
        except BaseException:
            _cleanup_part_file(part_path)
            raise


class AsyncWebAuthnResource:
    def __init__(self, client: "AsyncNya", session_id: str) -> None:
        self._t: AsyncTransport = client._transport
        self._base = f"/sessions/{_q(session_id)}/webauthn"

    async def get(self) -> WebAuthnStatus:
        return await self._t.call("GET", self._base, parse=WebAuthnStatus)

    async def configure(
        self,
        enabled: Optional[bool] = None,
        *,
        provider: Optional[str] = None,
        **options: Any,
    ) -> WebAuthnStatus:
        body: Dict[str, Any] = {}
        if enabled is not None:
            body["enabled"] = enabled
        if provider is not None:
            body["provider"] = provider
        if options:
            body["options"] = camelize(options, max_depth=2)
        return await self._t.call("PUT", self._base, json=body, parse=WebAuthnStatus)

    async def enable(self, *, provider: Optional[str] = None, **options: Any) -> WebAuthnStatus:
        return await self.configure(True, provider=provider, **options)

    async def disable(self) -> WebAuthnStatus:
        return await self.configure(False)


class AsyncPasskeysResource:
    def __init__(self, client: "AsyncNya", session_id: str) -> None:
        self._t: AsyncTransport = client._transport
        self._base = f"/sessions/{_q(session_id)}/passkeys"

    async def list(self, rp_id: Optional[str] = None, status: Optional[str] = None) -> List[Passkey]:
        params: Dict[str, Any] = {}
        if rp_id:
            params["rpId"] = rp_id
        if status:
            params["status"] = status
        return await self._t.call(
            "GET", self._base, params=params, parse=lambda d: [Passkey(p) for p in d.get("passkeys", [])]
        )

    async def get(self, passkey_id: str) -> Passkey:
        return await self._t.call("GET", f"{self._base}/{_q(passkey_id)}", parse=lambda d: Passkey(d["passkey"]))

    async def import_(
        self, credential: Union[Dict[str, Any], Record, Iterable[Union[Dict[str, Any], Record]]]
    ) -> Union[Passkey, List[Passkey]]:
        if isinstance(credential, (dict, Record)):
            return await self._t.call(
                "POST", self._base, json=camelize(_plain(credential), max_depth=2), parse=lambda d: Passkey(d["passkey"])
            )
        seq = cast(Iterable[Union[Dict[str, Any], Record]], credential)
        items = [camelize(_plain(c), max_depth=2) for c in seq]
        return await self._t.call(
            "POST", self._base, json={"passkeys": items}, parse=lambda d: [Passkey(p) for p in d.get("passkeys", [])]
        )

    async def update(self, passkey_id: str, *, label: Optional[str] = None, sign_count: Optional[int] = None) -> Passkey:
        body: Dict[str, Any] = {}
        if label is not None:
            body["label"] = label
        if sign_count is not None:
            body["signCount"] = sign_count
        return await self._t.call(
            "PATCH", f"{self._base}/{_q(passkey_id)}", json=body, parse=lambda d: Passkey(d["passkey"])
        )

    async def delete(self, passkey_id: str) -> None:
        await self._t.call("DELETE", f"{self._base}/{_q(passkey_id)}", parse=lambda _d: None)

    async def cursor(self) -> int:
        return await self._t.call("GET", f"{self._base}/cursor", parse=lambda d: int(d.get("cursor", 0)))

    async def events(
        self,
        after: int = 0,
        limit: int = 200,
        *,
        kind: Optional[str] = None,
        rp_id: Optional[str] = None,
        order: str = "asc",
    ) -> List[PasskeyEvent]:
        return await self._t.call(
            "GET",
            f"{self._base}/events",
            params=_events_params(after, limit, kind, rp_id, order),
            parse=lambda d: [PasskeyEvent(e) for e in d.get("events", [])],
        )

    def expect(
        self, kind: Optional[str] = "added", *, rp_id: Optional[str] = None, timeout: float = 60
    ) -> "AsyncPasskeyExpectation":
        return AsyncPasskeyExpectation(self, kind, rp_id, timeout)

    async def wait(
        self,
        kind: Optional[str] = "added",
        *,
        rp_id: Optional[str] = None,
        after: Optional[int] = None,
        timeout: float = 60,
    ) -> PasskeyWaitResult:
        if after is None:
            after = await self.cursor()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            chunk = _wait_chunk(deadline)
            params = _wait_params(kind, rp_id, after, chunk)
            http_timeout = _wait_http_timeout(chunk, remaining)
            try:
                r = await self._t.call(
                    "GET",
                    f"{self._base}/wait",
                    params=params,
                    timeout=http_timeout,
                    retry=False,
                    parse=PasskeyWaitResult,
                )
            except (NyaTimeoutError, ServiceUnavailableError, NyaTransportError):
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise NyaTimeoutError(f"no passkey event within {timeout}s", code="TIMEOUT") from None
                await asyncio.sleep(min(0.5, rem))
                continue
            if not r.timed_out:
                return r
            if time.monotonic() >= deadline:
                raise NyaTimeoutError(f"no passkey event within {timeout}s", code="TIMEOUT")


class AsyncPasskeyExpectation:
    """Returned by :meth:`AsyncPasskeysResource.expect`; ``value`` is a :class:`PasskeyWaitResult`."""

    def __init__(
        self, resource: AsyncPasskeysResource, kind: Optional[str], rp_id: Optional[str], timeout: float
    ) -> None:
        self._resource = resource
        self._kind = kind
        self._rp_id = rp_id
        self._timeout = timeout
        self._after = 0
        self._value: Optional[PasskeyWaitResult] = None

    @property
    def value(self) -> PasskeyWaitResult:
        if self._value is None:
            raise RuntimeError("the passkey event is available after the async with block")
        return self._value

    async def __aenter__(self) -> "AsyncPasskeyExpectation":
        self._after = await self._resource.cursor()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is None:
            self._value = await self._resource.wait(
                self._kind, rp_id=self._rp_id, after=self._after, timeout=self._timeout
            )
