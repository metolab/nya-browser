from __future__ import annotations

import asyncio
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple, Union

import httpx

from ._errors import NyaError, NyaTimeoutError, NyaTransportError, error_from_response

DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_RETRIES = 2
_RETRYABLE_STATUSES = frozenset({502, 503, 504})
DEFAULT_ENV_FILE = Path.home() / ".config" / "nya-browser" / "env"


class _UnsetType:
    """Sentinel type to distinguish omitted optional arguments from explicit ``None``."""

    def __repr__(self) -> str:
        return "UNSET"


_UNSET = _UnsetType()

_CAMEL_RE = re.compile(r"_([a-z0-9])")


def camel(name: str) -> str:
    return _CAMEL_RE.sub(lambda m: m.group(1).upper(), name)


def camelize(value: Any, *, max_depth: Optional[int] = None) -> Any:
    """Convert snake_case keys to the camelCase the server expects.

    ``max_depth`` bounds recursion so caller-defined maps stay intact when needed.
    """
    if max_depth is not None and max_depth <= 0:
        return value
    next_depth = None if max_depth is None else max_depth - 1
    if isinstance(value, dict):
        return {
            camel(k) if isinstance(k, str) else k: camelize(v, max_depth=next_depth)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [camelize(v, max_depth=next_depth) for v in value]
    return value


def load_env_file(path: Union[str, os.PathLike]) -> Dict[str, str]:
    """Parse a simple KEY=VALUE env file (comments and optional quotes supported)."""
    p = Path(path).expanduser()
    if not p.is_file():
        return {}
    out: Dict[str, str] = {}
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            out[key] = val
    return out


def resolve_config(
    base_url: Optional[str],
    api_key: Optional[str],
    *,
    env_file: Union[str, os.PathLike, None] = None,
) -> Tuple[str, str]:
    file_vars: Dict[str, str] = {}
    if env_file is not None:
        p = Path(env_file).expanduser()
        if not p.is_file():
            raise NyaError(f"env file not found: {p}")
        file_vars = load_env_file(p)
    elif not (base_url or os.environ.get("NYA_BASE_URL")) or not (api_key or os.environ.get("NYA_API_KEY")):
        file_vars = load_env_file(DEFAULT_ENV_FILE)

    base = (base_url or os.environ.get("NYA_BASE_URL") or file_vars.get("NYA_BASE_URL") or "").strip()
    key = (api_key or os.environ.get("NYA_API_KEY") or file_vars.get("NYA_API_KEY") or "").strip()
    if not base:
        raise NyaError("base_url is required (or set NYA_BASE_URL)")
    if not key:
        raise NyaError("api_key is required (or set NYA_API_KEY)")
    return base.rstrip("/"), key


def _decode(resp: httpx.Response) -> Any:
    try:
        data = resp.json() if resp.content else {}
    except ValueError:
        data = {"error": resp.text.strip() or f"HTTP {resp.status_code}"}
    if resp.is_error:
        raise error_from_response(resp.status_code, data if isinstance(data, dict) else {})
    return data


def _backoff(attempt: int) -> float:
    base = 0.2 * (2**attempt)
    return base + random.uniform(0.0, 0.1)


def _wrap_transport_error(err: Exception) -> NyaTransportError:
    if isinstance(err, httpx.TimeoutException):
        return NyaTimeoutError(f"Request timed out: {err}", code="TIMEOUT")
    return NyaTransportError(f"Network error: {err}", code="TRANSPORT_ERROR")


class _BaseTransport:
    is_async = False

    def __init__(self, base_url: str, api_key: str, *, max_retries: int = DEFAULT_MAX_RETRIES) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.api_url = f"{base_url}/api"
        self.max_retries = max(0, int(max_retries))

    @property
    def auth_headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _retries_for(self, method: str, retry: Optional[bool]) -> int:
        if retry is False:
            return 0
        if retry is True or method.upper() == "GET":
            return self.max_retries
        return 0


class SyncTransport(_BaseTransport):
    is_async = False

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float,
        verify: Any,
        max_retries: int = DEFAULT_MAX_RETRIES,
        proxy: Optional[Any] = None,
        trust_env: bool = True,
    ) -> None:
        super().__init__(base_url, api_key, max_retries=max_retries)
        self.timeout = timeout
        self.verify = verify
        self.proxy = proxy
        self.trust_env = trust_env
        client_kwargs: Dict[str, Any] = {
            "base_url": self.api_url,
            "headers": self.auth_headers,
            "timeout": timeout,
            "verify": verify,
            "follow_redirects": True,
            "trust_env": trust_env,
        }
        if proxy is not None:
            client_kwargs["proxy"] = proxy
        self.http = httpx.Client(**client_kwargs)

    def _request(self, method: str, path: str, *, retry: Optional[bool] = None, **kw: Any) -> httpx.Response:
        attempts = self._retries_for(method, retry) + 1
        for attempt in range(attempts):
            try:
                resp = self.http.request(method, path, **kw)
            except httpx.HTTPError as err:
                if attempt + 1 < attempts:
                    time.sleep(_backoff(attempt))
                    continue
                raise _wrap_transport_error(err) from err
            if resp.status_code in _RETRYABLE_STATUSES and attempt + 1 < attempts:
                time.sleep(_backoff(attempt))
                continue
            return resp
        raise NyaTransportError("Request failed after retries", code="TRANSPORT_ERROR")

    def call(
        self,
        method: str,
        path: str,
        *,
        parse: Optional[Callable[[Any], Any]] = None,
        retry: Optional[bool] = None,
        **kw: Any,
    ) -> Any:
        data = _decode(self._request(method, path, retry=retry, **kw))
        return parse(data) if parse else data

    def call_bytes(
        self,
        method: str,
        path: str,
        *,
        retry: Optional[bool] = None,
        **kw: Any,
    ) -> Tuple[bytes, Dict[str, str]]:
        resp = self._request(method, path, retry=retry, **kw)
        if resp.is_error:
            _decode(resp)
        return resp.content, {k.lower(): v for k, v in resp.headers.items()}

    def stream_to(self, path: str, params: Optional[Dict[str, Any]], write: Callable[[bytes], Any]) -> Dict[str, str]:
        try:
            with self.http.stream("GET", path, params=params or None) as resp:
                if resp.is_error:
                    resp.read()
                    _decode(resp)
                headers = {k.lower(): v for k, v in resp.headers.items()}
                for chunk in resp.iter_bytes():
                    write(chunk)
                return headers
        except httpx.HTTPError as err:
            raise _wrap_transport_error(err) from err

    def close(self) -> None:
        self.http.close()


class AsyncTransport(_BaseTransport):
    is_async = True

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float,
        verify: Any,
        max_retries: int = DEFAULT_MAX_RETRIES,
        proxy: Optional[Any] = None,
        trust_env: bool = True,
    ) -> None:
        super().__init__(base_url, api_key, max_retries=max_retries)
        self.timeout = timeout
        self.verify = verify
        self.proxy = proxy
        self.trust_env = trust_env
        client_kwargs: Dict[str, Any] = {
            "base_url": self.api_url,
            "headers": self.auth_headers,
            "timeout": timeout,
            "verify": verify,
            "follow_redirects": True,
            "trust_env": trust_env,
        }
        if proxy is not None:
            client_kwargs["proxy"] = proxy
        self.http = httpx.AsyncClient(**client_kwargs)

    async def _request(self, method: str, path: str, *, retry: Optional[bool] = None, **kw: Any) -> httpx.Response:
        attempts = self._retries_for(method, retry) + 1
        for attempt in range(attempts):
            try:
                resp = await self.http.request(method, path, **kw)
            except httpx.HTTPError as err:
                if attempt + 1 < attempts:
                    await asyncio.sleep(_backoff(attempt))
                    continue
                raise _wrap_transport_error(err) from err
            if resp.status_code in _RETRYABLE_STATUSES and attempt + 1 < attempts:
                await asyncio.sleep(_backoff(attempt))
                continue
            return resp
        raise NyaTransportError("Request failed after retries", code="TRANSPORT_ERROR")

    async def call(
        self,
        method: str,
        path: str,
        *,
        parse: Optional[Callable[[Any], Any]] = None,
        retry: Optional[bool] = None,
        **kw: Any,
    ) -> Any:
        data = _decode(await self._request(method, path, retry=retry, **kw))
        return parse(data) if parse else data

    async def call_bytes(
        self,
        method: str,
        path: str,
        *,
        retry: Optional[bool] = None,
        **kw: Any,
    ) -> Tuple[bytes, Dict[str, str]]:
        resp = await self._request(method, path, retry=retry, **kw)
        if resp.is_error:
            _decode(resp)
        return resp.content, {k.lower(): v for k, v in resp.headers.items()}

    async def stream_to(
        self, path: str, params: Optional[Dict[str, Any]], write: Callable[[bytes], Any]
    ) -> Dict[str, str]:
        try:
            async with self.http.stream("GET", path, params=params or None) as resp:
                if resp.is_error:
                    await resp.aread()
                    _decode(resp)
                headers = {k.lower(): v for k, v in resp.headers.items()}
                async for chunk in resp.aiter_bytes():
                    write(chunk)
                return headers
        except httpx.HTTPError as err:
            raise _wrap_transport_error(err) from err

    async def close(self) -> None:
        await self.http.aclose()
