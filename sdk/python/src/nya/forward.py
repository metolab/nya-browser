"""Local unauthenticated CDP endpoint that relays to a session through the Nya gateway.

Useful for tools that only accept ``http://127.0.0.1:9222`` style endpoints (Selenium
``debuggerAddress``, chrome-devtools-mcp ``--browserUrl``, ``chrome://inspect``).
Bind it to loopback only: anyone who can reach the port controls the session.
"""

from __future__ import annotations

import asyncio
import json
import logging
from http import HTTPStatus
from typing import Any, Optional
from urllib.parse import quote

from websockets.asyncio.client import connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from ._client import AsyncNya
from ._errors import NyaError

log = logging.getLogger("nya.forward")


def _q(value: str) -> str:
    return quote(str(value), safe="")


class CdpForwarder:
    def __init__(
        self,
        client: AsyncNya,
        session_id: str,
        *,
        host: str = "127.0.0.1",
        port: int = 9222,
        start: bool = False,
    ) -> None:
        self.client = client
        self.session_id = session_id
        self.host = host
        self.port = port
        self.start = start

    @property
    def local_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    async def _endpoint(self):
        if self.start:
            session = await self.client.sessions.get(self.session_id)
            return await session.ensure_running()
        return await self.client.sessions.cdp(self.session_id)

    def _json(self, connection: ServerConnection, body: Any, status: int = 200) -> Response:
        response = connection.respond(HTTPStatus(status), json.dumps(body))
        del response.headers["Content-Type"]
        response.headers["Content-Type"] = "application/json; charset=UTF-8"
        return response

    def _text(self, connection: ServerConnection, body: str, status: int = 200, content_type: str = "text/plain; charset=UTF-8") -> Response:
        response = connection.respond(HTTPStatus(status), body)
        del response.headers["Content-Type"]
        response.headers["Content-Type"] = content_type
        return response

    async def _process_request(self, connection: ServerConnection, request: Request) -> Optional[Response]:
        raw_path, _, raw_query = request.path.partition("?")
        path = raw_path.rstrip("/")
        if path.startswith("/devtools/"):
            return None
        local_ws = f"ws://{self.host}:{self.port}"
        encoded_sid = _q(self.session_id)
        try:
            if path == "/json/version":
                if self.start:
                    await self._endpoint()
                data = await self.client._transport.call("GET", f"/sessions/{encoded_sid}/cdp/json/version")
                data["webSocketDebuggerUrl"] = f"{local_ws}/devtools/browser/{encoded_sid}"
                return self._json(connection, data)
            if path in ("/json", "/json/list"):
                if self.start:
                    await self._endpoint()
                targets = await self.client._transport.call("GET", f"/sessions/{encoded_sid}/cdp/json/list")
                for t in targets:
                    t["webSocketDebuggerUrl"] = f"{local_ws}/devtools/page/{_q(t['id'])}"
                return self._json(connection, targets)
            if path == "/json/new":
                if self.start:
                    await self._endpoint()
                upstream = f"/sessions/{encoded_sid}/cdp/json/new"
                if raw_query:
                    upstream = f"{upstream}?{raw_query}"
                target = await self.client._transport.call("PUT", upstream, retry=False)
                if isinstance(target, dict) and target.get("id"):
                    target["webSocketDebuggerUrl"] = f"{local_ws}/devtools/page/{_q(target['id'])}"
                return self._json(connection, target)
            if path.startswith("/json/activate/"):
                target_id = path[len("/json/activate/") :]
                if not target_id or "/" in target_id:
                    return self._json(connection, {"error": "Invalid target id"}, 400)
                raw_body, headers = await self.client._transport.call_bytes(
                    "GET", f"/sessions/{encoded_sid}/cdp/json/activate/{_q(target_id)}", retry=False
                )
                ct = headers.get("content-type", "text/plain; charset=UTF-8")
                return self._text(connection, raw_body.decode("utf-8", errors="replace"), 200, ct)
            if path.startswith("/json/close/"):
                target_id = path[len("/json/close/") :]
                if not target_id or "/" in target_id:
                    return self._json(connection, {"error": "Invalid target id"}, 400)
                raw_body, headers = await self.client._transport.call_bytes(
                    "GET", f"/sessions/{encoded_sid}/cdp/json/close/{_q(target_id)}", retry=False
                )
                ct = headers.get("content-type", "text/plain; charset=UTF-8")
                return self._text(connection, raw_body.decode("utf-8", errors="replace"), 200, ct)
        except NyaError as err:
            return self._json(connection, {"error": err.message, "code": err.code}, err.status or 502)
        return self._json(connection, {"error": "Not found"}, 404)

    async def _handle(self, local: ServerConnection) -> None:
        req = local.request
        path = req.path.split("?", 1)[0] if req is not None else ""
        try:
            endpoint = await self._endpoint()
        except NyaError as err:
            await local.close(1011, err.message[:120])
            return
        if path.startswith("/devtools/page/"):
            url = endpoint.page_ws_url(path.rsplit("/", 1)[-1])
        else:
            url = endpoint.ws_url
        try:
            remote = await connect(url, additional_headers=endpoint.headers, max_size=None, ping_interval=20)
        except Exception as err:  # noqa: BLE001
            log.warning("upstream connect failed: %s", err)
            await local.close(1011, "upstream connect failed")
            return

        async def pump(src, dst) -> None:
            try:
                async for message in src:
                    await dst.send(message)
            except ConnectionClosed:
                pass

        tasks = [asyncio.create_task(pump(local, remote)), asyncio.create_task(pump(remote, local))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        code = remote.close_code if remote.close_code and remote.close_code >= 4000 else 1000
        await remote.close()
        await local.close(code, remote.close_reason or "")

    async def serve_forever(self) -> None:
        async with serve(
            self._handle,
            self.host,
            self.port,
            process_request=self._process_request,
            max_size=None,
            ping_interval=20,
        ) as server:
            log.info("forwarding %s -> session %s", self.local_url, self.session_id)
            await server.serve_forever()
