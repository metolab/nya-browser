from __future__ import annotations

import os
from typing import Any, Optional, Union

from ._models import Record
from ._resources import (
    AsyncGroupsResource,
    AsyncProxiesResource,
    AsyncSessionsResource,
    GroupsResource,
    ProxiesResource,
    SessionsResource,
)
from ._transport import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    AsyncTransport,
    SyncTransport,
    resolve_config,
)


class Nya:
    """Synchronous client.

    ``base_url`` is the public URL including any ``BASE_PATH`` (e.g. ``https://host/nya-browser``).
    Both arguments fall back to ``NYA_BASE_URL`` / ``NYA_API_KEY`` and then ``~/.config/nya-browser/env``.
    ``proxy`` and ``trust_env`` control the underlying ``httpx.Client`` used for HTTP API calls.
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        *,
        env_file: Union[str, os.PathLike, None] = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        verify: Any = True,
        proxy: Optional[Any] = None,
        trust_env: bool = True,
    ) -> None:
        base, key = resolve_config(base_url, api_key, env_file=env_file)
        self._transport = SyncTransport(
            base,
            key,
            timeout=timeout,
            verify=verify,
            max_retries=max_retries,
            proxy=proxy,
            trust_env=trust_env,
        )
        self.sessions = SessionsResource(self)
        self.proxies = ProxiesResource(self)
        self.groups = GroupsResource(self)

    @property
    def base_url(self) -> str:
        return self._transport.base_url

    def me(self) -> Record:
        """The user that owns the API key."""
        return self._transport.call("GET", "/me", parse=lambda d: Record(d["user"]))

    def close(self) -> None:
        self._transport.close()

    def __enter__(self) -> "Nya":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class AsyncNya:
    """Asyncio client. Every network method returns an awaitable."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        *,
        env_file: Union[str, os.PathLike, None] = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        verify: Any = True,
        proxy: Optional[Any] = None,
        trust_env: bool = True,
    ) -> None:
        base, key = resolve_config(base_url, api_key, env_file=env_file)
        self._transport = AsyncTransport(
            base,
            key,
            timeout=timeout,
            verify=verify,
            max_retries=max_retries,
            proxy=proxy,
            trust_env=trust_env,
        )
        self.sessions = AsyncSessionsResource(self)
        self.proxies = AsyncProxiesResource(self)
        self.groups = AsyncGroupsResource(self)

    @property
    def base_url(self) -> str:
        return self._transport.base_url

    async def me(self) -> Record:
        """The user that owns the API key."""
        return await self._transport.call("GET", "/me", parse=lambda d: Record(d["user"]))

    async def close(self) -> None:
        await self._transport.close()

    async def __aenter__(self) -> "AsyncNya":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()
