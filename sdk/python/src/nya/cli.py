from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, List, Optional

from . import __version__
from ._client import AsyncNya, Nya
from ._errors import NyaError
from ._models import ProxySummary
from ._transport import DEFAULT_TIMEOUT

_SECRET_LINE_RE = re.compile(
    r"(?i)(\b(?:pass(?:word)?|pwd|secret|token|key|otp|totp|2fa|pin|cookie|auth)\b\s*[:=]\s*)(\S+)"
)


def _client_args(p: argparse.ArgumentParser, *, is_root: bool = False) -> None:
    def opt_default(val: Any) -> Any:
        return val if is_root else argparse.SUPPRESS

    p.add_argument("--base-url", default=opt_default(None), help="Nya Browser URL (default: $NYA_BASE_URL)")
    p.add_argument("--api-key", default=opt_default(None), help="API key (default: $NYA_API_KEY)")
    p.add_argument(
        "--env-file",
        default=opt_default(None),
        help="Env file with NYA_BASE_URL / NYA_API_KEY (default: ~/.config/nya-browser/env)",
    )
    p.add_argument("--proxy", default=opt_default(None), help="HTTP/SOCKS proxy URL for talking to the Nya API")
    p.add_argument(
        "--no-trust-env",
        action="store_true",
        default=opt_default(False),
        help="Ignore system HTTP_PROXY/HTTPS_PROXY environment variables",
    )
    p.add_argument(
        "--insecure",
        action="store_true",
        default=opt_default(False),
        help="Disable TLS certificate verification",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=opt_default(DEFAULT_TIMEOUT),
        help=f"HTTP request timeout in seconds (default: {int(DEFAULT_TIMEOUT)})",
    )
    p.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        default=opt_default(False),
        help="Print JSON output",
    )


def _open_client(args: argparse.Namespace) -> Nya:
    return Nya(
        args.base_url,
        args.api_key,
        env_file=args.env_file,
        timeout=args.timeout,
        verify=not args.insecure,
        proxy=args.proxy,
        trust_env=not args.no_trust_env,
    )


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _format_proxy_summary(ps: ProxySummary) -> str:
    if ps.kind == "none" or ps.type == "none":
        return "direct"
    endpoint = f"{ps.type}://{ps.host}:{ps.port}" if ps.port else f"{ps.type}://{ps.host}"
    tag = f"saved:{ps.name}" if ps.kind == "saved" and ps.name else ps.kind
    exit_ip = ps.last_test.get("exit_ip") if ps.last_test else None
    loc = ps.last_test.get("loc") if ps.last_test else None
    suffix = f" ({exit_ip}{',' + loc if loc else ''})" if exit_ip else ""
    return f"{tag} {endpoint}{suffix}"


def _mask_notepad(text: str) -> str:
    return _SECRET_LINE_RE.sub(r"\1***", text)


def cmd_sessions(args: argparse.Namespace) -> int:
    running: Optional[bool] = None
    if args.running:
        running = True
    elif args.stopped:
        running = False
    with _open_client(args) as nya:
        items = nya.sessions.list(
            search=args.search,
            group_id=args.group,
            running=running,
            redact=True,
        )
        if args.as_json:
            _print_json([s.to_dict() for s in items])
            return 0
        for s in items:
            state = "running" if s.running else "stopped"
            cdp_n = s.runtime.cdp_clients
            proxy_s = _format_proxy_summary(s.proxy_summary)
            print(f"{s.id}\t{state}\tcdp={cdp_n}\t{proxy_s}\t{s.name}")
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        s.start(url=args.url)
        if args.as_json:
            _print_json(s.to_dict())
        else:
            print(f"started {s.id} ({s.name})")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        s.stop()
        if args.as_json:
            _print_json({"ok": True, "id": s.id})
        else:
            print(f"stopped {s.id} ({s.name})")
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        runtime = s.restart(url=args.url)
        if args.as_json:
            _print_json(runtime.to_dict())
        else:
            print(f"restarted {s.id} ({s.name})")
    return 0


def cmd_cdp_url(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        session = nya.sessions.resolve(args.session, redact=True)
        endpoint = session.ensure_running() if args.start else session.cdp()
        url = endpoint.ws_url_with_token if args.with_token else endpoint.ws_url
        if args.as_json:
            _print_json({"sessionId": session.id, "wsUrl": url, "httpUrl": endpoint.http_url})
        else:
            print(url)
    return 0


def cmd_cdp_forward(args: argparse.Namespace) -> int:
    from .forward import CdpForwarder

    with _open_client(args) as nya:
        session = nya.sessions.resolve(args.session, redact=True)
        session_id = session.id
        t = nya._transport
        base_url, api_key = nya.base_url, t.api_key
        timeout, verify, max_retries, proxy, trust_env = t.timeout, t.verify, t.max_retries, t.proxy, t.trust_env

    async def run() -> None:
        async with AsyncNya(
            base_url,
            api_key,
            timeout=timeout,
            verify=verify,
            max_retries=max_retries,
            proxy=proxy,
            trust_env=trust_env,
        ) as client:
            forwarder = CdpForwarder(client, session_id, host=args.host, port=args.port, start=args.start)
            print(f"CDP for session {session_id} at {forwarder.local_url}  (Ctrl+C to stop)", flush=True)
            await forwarder.serve_forever()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


def cmd_cdp_clients(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        if args.kick_all:
            kicked = s.kick_all_cdp_clients()
            if args.as_json:
                _print_json({"ok": True, "kicked": kicked})
            else:
                print(f"kicked {kicked} CDP client(s)")
            return 0
        if args.kick:
            s.kick_cdp_client(args.kick)
            if args.as_json:
                _print_json({"ok": True, "kicked": args.kick})
            else:
                print(f"kicked {args.kick}")
            return 0
        clients = s.cdp_clients()
        if args.as_json:
            _print_json([c.to_dict() for c in clients])
            return 0
        for c in clients:
            print(f"{c.id}\t{c.actor_username}\t{c.target}\t{c.ip}\tactive={c.last_activity_at}")
    return 0


def cmd_tabs(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        tabs = s.tabs()
        if args.as_json:
            _print_json([t.to_dict() for t in tabs])
            return 0
        for t in tabs:
            mark = "*" if t.active else " "
            print(f"{mark} {t.target_id}\t{t.url}\t{t.title}")
    return 0


def cmd_screenshot(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        data = s.screenshot(
            target_id=args.target,
            source=args.source,
            format=args.format,
            quality=args.quality,
            full_page=args.full_page,
            window=args.window,
            fallback_x11=args.fallback_x11,
        )
        out_path = Path(args.output) if args.output else Path(f"{s.id}.{args.format}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        try:
            os.chmod(out_path, 0o600)
        except OSError:
            pass
        if args.as_json:
            _print_json({"path": str(out_path), "bytes": len(data)})
        else:
            print(f"{out_path} ({len(data)} bytes)")
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        summary = s.page_summary(
            target_id=args.target,
            max_text=args.max_text,
            max_elements=args.max_elements,
        )
        if args.as_json:
            _print_json(summary.to_dict())
            return 0
        print(f"target: {summary.target_id}")
        print(f"url:    {summary.url}")
        print(f"title:  {summary.title}")
        print(f"state:  {summary.ready_state} ({summary.viewport.get('width')}x{summary.viewport.get('height')})")
        if summary.text:
            print("\n--- text ---")
            print(summary.text)
        if summary.elements:
            print(f"\n--- elements ({len(summary.elements)}) ---")
            for el in summary.elements:
                label = el.get("text") or el.get("placeholder") or el.get("name") or el.get("href") or ""
                role = el.get("role") or el.get("type") or ""
                tag = f"{el.get('tag')}[{role}]" if role else str(el.get("tag"))
                print(f"  {tag}\t{label}")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        res = s.logs(args.file, tail=args.tail)
        if args.as_json:
            _print_json(res.to_dict())
        else:
            print(res.get("content", ""), end="")
    return 0


def cmd_display(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        res = s.resize_display(args.width, args.height, window=args.window)
        if args.as_json:
            _print_json(res.to_dict())
        else:
            geom = res.get("geometry") or {}
            print(f"{s.id} display={geom.get('w')}x{geom.get('h')}")
    return 0


def cmd_proxy_ls(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        proxies = nya.proxies.list(search=args.search, redact=True)
        if args.as_json:
            _print_json([p.to_dict() for p in proxies])
            return 0
        for p in proxies:
            exit_ip = p.last_test.get("exit_ip") if p.last_test else "-"
            loc = p.last_test.get("loc") if p.last_test else "-"
            print(f"{p.id}\t{p.type}://{p.host}:{p.port}\t{exit_ip}\t{loc}\t{p.name}")
    return 0


def cmd_proxy_test(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        res = s.test_proxy(timeout_ms=args.timeout_ms, target_url=args.target_url)
        if args.as_json:
            _print_json(res.to_dict())
            return 0
        status = "ok" if res.ok else f"fail ({res.error})"
        print(f"trace:  {status}  ip={res.exit_ip}  loc={res.loc}  {res.latency_ms}ms")
        target = res.target
        if target:
            t_status = f"HTTP {target.status}" if target.status else f"fail ({target.error})"
            print(f"target: {t_status}  {target.latency_ms}ms  {target.final_url or target.url}")
    return 0


def cmd_proxy_set(args: argparse.Namespace) -> int:
    custom: Any = None
    proxy_id: Optional[str] = None
    if args.direct:
        proxy_id = None
        custom = None
    elif args.custom is not None:
        raw = args.custom.strip()
        if raw.startswith("{"):
            try:
                custom = json.loads(raw)
            except ValueError as err:
                raise NyaError(f"Invalid --custom JSON: {err}") from err
        else:
            custom = raw
    elif args.proxy_id:
        proxy_id = args.proxy_id
    else:
        raise NyaError("Specify a saved proxy_id, --custom <uri|json>, or --direct")

    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        s.set_proxy(proxy_id, custom=custom)
        if args.as_json:
            _print_json(s.to_dict())
        else:
            print(f"{s.id}\t{_format_proxy_summary(s.proxy_summary)}")
    return 0


def cmd_webauthn_status(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        st = s.webauthn.get()
        if args.as_json:
            _print_json(st.to_dict())
        else:
            state = "enabled" if st.enabled else "disabled"
            print(
                f"{s.id}\t{state}\tprovider={st.provider}\tattached={st.attached}\t"
                f"armed={st.armed_tabs}/{st.tabs}"
            )
    return 0


def cmd_webauthn_enable(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        st = s.webauthn.enable(provider=args.provider)
        if args.as_json:
            _print_json(st.to_dict())
        else:
            print(
                f"{s.id}\tenabled\tprovider={st.provider}\tattached={st.attached}\t"
                f"armed={st.armed_tabs}/{st.tabs}"
            )
    return 0


def cmd_webauthn_disable(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        st = s.webauthn.disable()
        if args.as_json:
            _print_json(st.to_dict())
        else:
            print(f"{s.id}\tdisabled\tattached={st.attached}\tarmed={st.armed_tabs}/{st.tabs}")
    return 0


def cmd_files_ls(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        entries = s.files.list(args.path)
        if args.as_json:
            _print_json([e.to_dict() for e in entries])
            return 0
        for e in entries:
            size_s = "-" if e.size is None else str(e.size)
            print(f"{e.type}\t{size_s}\t{e.mtime or '-'}\t{e.name}")
    return 0


def cmd_files_upload(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        uploaded = s.files.upload(args.files, dir=args.dir)
        if args.as_json:
            _print_json([u.to_dict() for u in uploaded])
            return 0
        for u in uploaded:
            print(f"uploaded\t{u.get('path') or u.get('name')}")
    return 0


def cmd_files_download(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        saved = s.files.download(args.remote_path, args.output)
        if args.as_json:
            _print_json({"path": str(saved)})
        else:
            print(str(saved))
    return 0


def cmd_notepad_get(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        text = s.get_notepad()
        if args.mask:
            text = _mask_notepad(text)
        if args.as_json:
            _print_json({"id": s.id, "notepad": text})
        else:
            print(text)
    return 0


def cmd_notepad_set(args: argparse.Namespace) -> int:
    text = sys.stdin.read() if args.stdin else (args.text or "")
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        saved = s.set_notepad(text)
        if args.as_json:
            _print_json({"id": s.id, "length": len(saved)})
        else:
            print(f"updated notepad for {s.id} ({len(saved)} chars)")
    return 0


def cmd_passkeys_ls(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        items = s.passkeys.list(rp_id=args.rp_id, status=args.status)
        if args.as_json:
            _print_json([p.to_dict() for p in items])
            return 0
        for p in items:
            print(f"{p.id}\t{p.status}\t{p.rp_id}\t{p.user_name}\tcount={p.sign_count}\t{p.label}")
    return 0


def cmd_passkeys_events(args: argparse.Namespace) -> int:
    with _open_client(args) as nya:
        s = nya.sessions.resolve(args.session, redact=True)
        items = s.passkeys.events(
            after=args.after,
            limit=args.limit,
            kind=args.kind,
            rp_id=args.rp_id,
            order=args.order,
        )
        if args.as_json:
            _print_json([e.to_dict() for e in items])
            return 0
        for e in items:
            print(f"#{e.seq}\t{e.at}\t{e.kind}\t{e.rp_id}\t{e.actor}\t{e.origin or e.url}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nya-browser", description="Nya Browser command line tools")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    _client_args(parser, is_root=True)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("sessions", aliases=["ls"], help="list sessions")
    _client_args(p)
    p.add_argument("--search", "-s", help="filter by name, description, or id")
    p.add_argument("--group", help="filter by group id")
    p.add_argument("--running", action="store_true", help="only running sessions")
    p.add_argument("--stopped", action="store_true", help="only stopped sessions")
    p.set_defaults(func=cmd_sessions)

    p = sub.add_parser("start", help="start a session")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--url", help="initial URL to open")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="stop a session (admin)")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("restart", help="restart a session's browser (admin)")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--url", help="URL to open after restart")
    p.set_defaults(func=cmd_restart)

    p = sub.add_parser("cdp-url", help="print the CDP WebSocket URL of a session")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--start", action="store_true", help="start the session if it is stopped")
    p.add_argument("--with-token", action="store_true", help="embed the API key in the URL")
    p.set_defaults(func=cmd_cdp_url)

    p = sub.add_parser("cdp-forward", help="expose a session as a local unauthenticated CDP endpoint")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=9222)
    p.add_argument("--start", action="store_true", help="start the session on first use")
    p.set_defaults(func=cmd_cdp_forward)

    p = sub.add_parser("cdp-clients", help="list or kick active CDP clients of a session")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--kick", metavar="CLIENT_ID", help="disconnect a specific CDP client")
    p.add_argument("--kick-all", action="store_true", help="disconnect all permitted CDP clients")
    p.set_defaults(func=cmd_cdp_clients)

    p = sub.add_parser("tabs", help="list open browser tabs of a running session")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.set_defaults(func=cmd_tabs)

    p = sub.add_parser("screenshot", help="capture a screenshot without launching Playwright")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("-o", "--output", help="output image path")
    p.add_argument("--target", help="targetId of the tab to capture (default: active tab)")
    p.add_argument("--source", choices=("cdp", "x11", "auto"), default="cdp")
    p.add_argument(
        "--fallback-x11",
        action="store_true",
        help="automatically fall back to X11 screenshot if CDP capture fails",
    )
    p.add_argument("--format", choices=("png", "jpeg", "webp"), default="png")
    p.add_argument("--quality", type=int, help="JPEG/WebP quality (1-100)")
    p.add_argument("--full-page", action="store_true", help="capture beyond viewport (CDP only)")
    p.add_argument("--window", help="window id for x11 source (default: main)")
    p.set_defaults(func=cmd_screenshot)

    p = sub.add_parser("summary", help="inspect page URL, title, text, and interactive elements")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--target", help="targetId of the tab to inspect")
    p.add_argument("--max-text", type=int, default=4000)
    p.add_argument("--max-elements", type=int, default=50)
    p.set_defaults(func=cmd_summary)

    p = sub.add_parser("logs", help="fetch recent session process logs (admin)")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--file", choices=("chrome", "x11vnc", "openbox", "xvfb"), default="chrome")
    p.add_argument("--tail", type=int, default=200)
    p.set_defaults(func=cmd_logs)

    p = sub.add_parser("display", help="resize a running session's desktop display")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("width", type=int)
    p.add_argument("height", type=int)
    p.add_argument("--window", help="window id (default: main)")
    p.set_defaults(func=cmd_display)

    p_proxy = sub.add_parser("proxy", help="proxy listing, assignment, and testing")
    _client_args(p_proxy)
    proxy_sub = p_proxy.add_subparsers(dest="proxy_cmd", required=True)
    p = proxy_sub.add_parser("ls", help="list saved proxies (admin)")
    _client_args(p)
    p.add_argument("--search", "-s", help="filter by name, host, or type")
    p.set_defaults(func=cmd_proxy_ls)
    p = proxy_sub.add_parser("set", help="assign or clear a session's proxy (admin)")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("proxy_id", nargs="?", help="saved proxy id")
    p.add_argument("--custom", help="custom proxy URI or JSON object")
    p.add_argument("--direct", action="store_true", help="clear proxy and connect directly")
    p.set_defaults(func=cmd_proxy_set)
    p = proxy_sub.add_parser("test", help="test a session's active proxy (admin)")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--target-url", help="optional target http(s) URL to probe through the proxy")
    p.add_argument("--timeout-ms", type=int, help="probe timeout in milliseconds (1000-30000)")
    p.set_defaults(func=cmd_proxy_test)

    p_wa = sub.add_parser("webauthn", help="inspect or toggle a session's virtual authenticator")
    _client_args(p_wa)
    wa_sub = p_wa.add_subparsers(dest="webauthn_cmd", required=True)
    p = wa_sub.add_parser("status", help="show WebAuthn configuration and runtime status")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.set_defaults(func=cmd_webauthn_status)
    p = wa_sub.add_parser("enable", help="enable virtual authenticator (admin)")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument(
        "--provider",
        choices=("google", "apple", "windows", "1password", "yubikey"),
        help="authenticator identity provider",
    )
    p.set_defaults(func=cmd_webauthn_enable)
    p = wa_sub.add_parser("disable", help="disable virtual authenticator (admin)")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.set_defaults(func=cmd_webauthn_disable)

    p_files = sub.add_parser("files", help="list, upload, or download session shared files")
    _client_args(p_files)
    files_sub = p_files.add_subparsers(dest="files_cmd", required=True)
    p = files_sub.add_parser("ls", help="list files in the session shared folder")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("path", nargs="?", default=".", help="relative directory path (default: .)")
    p.set_defaults(func=cmd_files_ls)
    p = files_sub.add_parser("upload", help="upload one or more local files into the session")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("files", nargs="+", help="local file paths to upload")
    p.add_argument("--dir", default=".", help="target directory inside the session (default: .)")
    p.set_defaults(func=cmd_files_upload)
    p = files_sub.add_parser("download", help="download a file from the session shared folder")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("remote_path", help="relative path inside the session shared folder")
    p.add_argument("-o", "--output", help="destination file or directory (default: current directory)")
    p.set_defaults(func=cmd_files_download)

    p_note = sub.add_parser("notepad", help="read or write a session's notepad")
    _client_args(p_note)
    note_sub = p_note.add_subparsers(dest="note_cmd", required=True)
    p = note_sub.add_parser("get", help="read notepad")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--mask", action="store_true", help="mask common secret values in output")
    p.set_defaults(func=cmd_notepad_get)
    p = note_sub.add_parser("set", help="write notepad")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("text", nargs="?", help="notepad text")
    p.add_argument("--stdin", action="store_true", help="read notepad text from stdin")
    p.set_defaults(func=cmd_notepad_set)

    p_pk = sub.add_parser("passkeys", help="inspect stored passkeys and events")
    _client_args(p_pk)
    pk_sub = p_pk.add_subparsers(dest="pk_cmd", required=True)
    p = pk_sub.add_parser("ls", help="list passkeys of a session")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--rp-id", help="filter by RP ID")
    p.add_argument("--status", help="filter by status (comma list: active,replaced,deleted_by_rp)")
    p.set_defaults(func=cmd_passkeys_ls)
    p = pk_sub.add_parser("events", help="list passkey events of a session")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--after", type=int, default=0)
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--kind", help="filter by kind (comma list)")
    p.add_argument("--rp-id", help="filter by RP ID")
    p.add_argument("--order", choices=("asc", "desc"), default="desc")
    p.set_defaults(func=cmd_passkeys_events)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        return args.func(args)
    except NyaError as err:
        print(json.dumps({"error": str(err), "code": err.code}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
