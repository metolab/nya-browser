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

from ._client import AsyncNya, Nya
from ._errors import NyaError
from ._models import ProxySummary

_SECRET_LINE_RE = re.compile(
    r"(?i)(\b(?:pass(?:word)?|pwd|secret|token|key|otp|totp|2fa|pin|cookie|auth)\b\s*[:=]\s*)(\S+)"
)


def _client_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--base-url", help="Nya Browser URL (default: $NYA_BASE_URL)")
    p.add_argument("--api-key", help="API key (default: $NYA_API_KEY)")
    p.add_argument("--env-file", help="Env file with NYA_BASE_URL / NYA_API_KEY (default: ~/.config/nya-browser/env)")
    p.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")


def _open_client(args: argparse.Namespace) -> Nya:
    return Nya(args.base_url, args.api_key, env_file=args.env_file)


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
        base_url, api_key = nya.base_url, nya._transport.api_key

    async def run() -> None:
        async with AsyncNya(base_url, api_key) as client:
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
        status = "ok" if res.get("ok") else f"fail ({res.get('error')})"
        print(f"trace:  {status}  ip={res.get('exit_ip')}  loc={res.get('loc')}  {res.get('latency_ms')}ms")
        target = res.get("target")
        if target:
            t_status = f"HTTP {target.get('status')}" if target.get("status") else f"fail ({target.get('error')})"
            print(f"target: {t_status}  {target.get('latency_ms')}ms  {target.get('final_url') or target.get('url')}")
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
    p.add_argument("--source", choices=("cdp", "x11"), default="cdp")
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

    p_proxy = sub.add_parser("proxy", help="proxy listing and testing")
    proxy_sub = p_proxy.add_subparsers(dest="proxy_cmd", required=True)
    p = proxy_sub.add_parser("ls", help="list saved proxies (admin)")
    _client_args(p)
    p.add_argument("--search", "-s", help="filter by name, host, or type")
    p.set_defaults(func=cmd_proxy_ls)
    p = proxy_sub.add_parser("test", help="test a session's active proxy (admin)")
    _client_args(p)
    p.add_argument("session", help="session id or name")
    p.add_argument("--target-url", help="optional target http(s) URL to probe through the proxy")
    p.add_argument("--timeout-ms", type=int, help="probe timeout in milliseconds (1000-30000)")
    p.set_defaults(func=cmd_proxy_test)

    p_note = sub.add_parser("notepad", help="read or write a session's notepad")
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
