"""Lazy OpenAI / AsyncOpenAI client subclasses backed by Maple's in-process transports."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

import httpx
from openai import AsyncOpenAI, NotGiven, OpenAI, not_given

from .transport import (
    SENTINEL_BASE_URL,
    AsyncHermesMapleTransport,
    HermesMapleTransport,
)

# OpenAI.__init__ keyword arguments accepted by openai>=2.x (unknown Hermes kwargs are ignored).
_OPENAI_INIT_KEYS = frozenset(
    {
        "api_key",
        "admin_api_key",
        "workload_identity",
        "organization",
        "project",
        "webhook_secret",
        "provider",
        "base_url",
        "websocket_base_url",
        "timeout",
        "max_retries",
        "default_headers",
        "default_query",
        "http_client",
        "_strict_response_validation",
        "_enforce_credentials",
    }
)


def _normalize_httpx_timeout(timeout: Any) -> httpx.Timeout:
    if isinstance(timeout, NotGiven) or timeout is None:
        return httpx.Timeout(None)
    if isinstance(timeout, httpx.Timeout):
        return timeout
    return httpx.Timeout(timeout)


def _filter_openai_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if k in _OPENAI_INIT_KEYS}


def _normalize_base_url(base_url: Any) -> str | httpx.URL:
    if base_url is None:
        return SENTINEL_BASE_URL
    if isinstance(base_url, httpx.URL):
        return base_url if str(base_url).strip() else SENTINEL_BASE_URL
    cleaned = str(base_url).strip()
    return cleaned or SENTINEL_BASE_URL


class _MapleHttpxClient(httpx.Client):
    """Lightweight httpx.Client sharing a `HermesMapleTransport` while closing only its own responses."""

    def __init__(
        self,
        *,
        transport: HermesMapleTransport,
        owner_id: object,
        timeout: httpx.Timeout,
        follow_redirects: bool = False,
    ) -> None:
        self._maple_owner_id = owner_id
        self._maple_transport = transport
        self._maple_closed = False
        super().__init__(
            transport=transport,
            timeout=timeout,
            follow_redirects=follow_redirects,
        )

    @property
    def is_closed(self) -> bool:
        return self._maple_closed or super().is_closed

    def send(self, request: httpx.Request, *args: Any, **kwargs: Any) -> httpx.Response:
        if self._maple_closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        request.extensions["maple_owner_id"] = self._maple_owner_id
        return super().send(request, *args, **kwargs)

    def close(self) -> None:
        if not self._maple_closed:
            self._maple_closed = True
            self._maple_transport.close_owner(self._maple_owner_id)


class _MapleAsyncHttpxClient(httpx.AsyncClient):
    """Lightweight httpx.AsyncClient sharing an `AsyncHermesMapleTransport` while closing only own responses."""

    def __init__(
        self,
        *,
        transport: AsyncHermesMapleTransport,
        owner_id: object,
        timeout: httpx.Timeout,
        follow_redirects: bool = False,
    ) -> None:
        self._maple_owner_id = owner_id
        self._maple_transport = transport
        self._maple_closed = False
        super().__init__(
            transport=transport,
            timeout=timeout,
            follow_redirects=follow_redirects,
        )

    @property
    def is_closed(self) -> bool:
        return self._maple_closed or super().is_closed

    async def send(
        self, request: httpx.Request, *args: Any, **kwargs: Any
    ) -> httpx.Response:
        if self._maple_closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        request.extensions["maple_owner_id"] = self._maple_owner_id
        return await super().send(request, *args, **kwargs)

    async def aclose(self) -> None:
        if not self._maple_closed:
            self._maple_closed = True
            self._maple_transport.close_owner(self._maple_owner_id)


def _extract_sync_transport(http_client: Any) -> HermesMapleTransport | None:
    if isinstance(http_client, _MapleHttpxClient):
        return http_client._maple_transport
    candidate = getattr(http_client, "_transport", None)
    if isinstance(candidate, HermesMapleTransport):
        return candidate
    return None


def _extract_async_transport(http_client: Any) -> AsyncHermesMapleTransport | None:
    if isinstance(http_client, _MapleAsyncHttpxClient):
        return http_client._maple_transport
    candidate = getattr(http_client, "_transport", None)
    if isinstance(candidate, AsyncHermesMapleTransport):
        return candidate
    return None


def _async_api_key_from_sync(sync_client: Any) -> Any:
    provider = getattr(sync_client, "_api_key_provider", None)
    if callable(provider):

        async def _provide() -> str:
            return str(await asyncio.to_thread(provider))

        return _provide
    return getattr(sync_client, "api_key", "") or ""


def _make_async(sync_client: Any) -> MapleAsyncOpenAI:
    """`HERMES_ASYNC_CLIENT(sync_client)` factory preserving Maple transport & credentials."""
    custom_headers = getattr(sync_client, "_custom_headers", None)
    custom_query = getattr(sync_client, "_custom_query", None)
    kwargs: dict[str, Any] = {
        "api_key": _async_api_key_from_sync(sync_client),
        "base_url": getattr(sync_client, "base_url", SENTINEL_BASE_URL),
        "max_retries": getattr(sync_client, "max_retries", 0),
        "timeout": getattr(sync_client, "timeout", None),
        "_real_client": sync_client,
    }
    if isinstance(custom_headers, Mapping) and custom_headers:
        kwargs["default_headers"] = dict(custom_headers)
    if isinstance(custom_query, Mapping) and custom_query:
        kwargs["default_query"] = dict(custom_query)
    return MapleAsyncOpenAI(**kwargs)


class MapleOpenAI(OpenAI):
    """Synchronous OpenAI client routed exclusively through `HermesMapleTransport`."""

    HERMES_SKIP_TRANSPORT_WRAP = True
    HERMES_ASYNC_CLIENT: Callable[[Any], MapleAsyncOpenAI] = staticmethod(_make_async)

    def __init__(self, **kwargs: Any) -> None:
        explicit_transport = kwargs.pop("_maple_transport", None)
        filtered = _filter_openai_kwargs(kwargs)

        filtered["base_url"] = _normalize_base_url(filtered.get("base_url"))
        filtered.setdefault("max_retries", 0)

        timeout_arg = filtered.get("timeout", not_given)
        if isinstance(timeout_arg, NotGiven):
            # Default to None so httpx leaves read/connect unset and HermesMapleTransport applies
            # its 300s request / 360s stream-idle defaults unless explicitly overridden.
            timeout_arg = None
            filtered["timeout"] = None

        # Never fall back to OPENAI_API_KEY in os.environ when api_key is omitted or blank.
        if (
            filtered.get("provider") is None
            and filtered.get("workload_identity") is None
            and filtered.get("admin_api_key") is None
        ):
            raw_key = filtered.get("api_key")
            if raw_key is None or (isinstance(raw_key, str) and not raw_key.strip()):
                filtered["api_key"] = ""
                filtered["_enforce_credentials"] = False

        provided_http = filtered.pop("http_client", None)
        if isinstance(explicit_transport, HermesMapleTransport):
            transport = explicit_transport
        else:
            transport = _extract_sync_transport(provided_http) or HermesMapleTransport()

        self._maple_owner_id = object()
        self._maple_transport = transport
        httpx_timeout = _normalize_httpx_timeout(timeout_arg)
        filtered["http_client"] = _MapleHttpxClient(
            transport=transport,
            owner_id=self._maple_owner_id,
            timeout=httpx_timeout,
            follow_redirects=False,
        )
        super().__init__(**filtered)

    def _validate_headers(self, headers: Any, custom_headers: Any) -> None:
        # Allow requests without Authorization to reach HermesMapleTransport so it returns local 401 JSON.
        del headers, custom_headers

    def cancel(self) -> None:
        """Thread-safely cancel only this client's in-flight requests (not with_options siblings)."""
        self._maple_transport.cancel_owner(self._maple_owner_id)

    def copy(self, *args: Any, **kwargs: Any) -> MapleOpenAI:
        """Clone options into a fresh lightweight client sharing this transport and cancel hook."""
        extra = dict(kwargs.pop("_extra_kwargs", {}) or {})
        extra.setdefault("_maple_transport", self._maple_transport)
        kwargs["_extra_kwargs"] = extra
        if (
            "_enforce_credentials" not in kwargs
            and not self.api_key
            and self._api_key_provider is None
        ):
            kwargs["_enforce_credentials"] = False
        return super().copy(*args, **kwargs)

    with_options = copy


class MapleAsyncOpenAI(AsyncOpenAI):
    """Asynchronous OpenAI client routed exclusively through `AsyncHermesMapleTransport`."""

    HERMES_SKIP_TRANSPORT_WRAP = True

    def __init__(self, **kwargs: Any) -> None:
        explicit_transport = kwargs.pop("_maple_transport", None)
        real_client = kwargs.pop("_real_client", None)
        filtered = _filter_openai_kwargs(kwargs)

        filtered["base_url"] = _normalize_base_url(filtered.get("base_url"))
        filtered.setdefault("max_retries", 0)

        timeout_arg = filtered.get("timeout", not_given)
        if isinstance(timeout_arg, NotGiven):
            timeout_arg = None
            filtered["timeout"] = None

        if (
            filtered.get("provider") is None
            and filtered.get("workload_identity") is None
            and filtered.get("admin_api_key") is None
        ):
            raw_key = filtered.get("api_key")
            if raw_key is None or (isinstance(raw_key, str) and not raw_key.strip()):
                filtered["api_key"] = ""
                filtered["_enforce_credentials"] = False

        provided_http = filtered.pop("http_client", None)
        if isinstance(explicit_transport, AsyncHermesMapleTransport):
            transport = explicit_transport
        else:
            transport = (
                _extract_async_transport(provided_http) or AsyncHermesMapleTransport()
            )

        self._maple_owner_id = object()
        self._maple_transport = transport
        self._real_client = real_client
        httpx_timeout = _normalize_httpx_timeout(timeout_arg)
        filtered["http_client"] = _MapleAsyncHttpxClient(
            transport=transport,
            owner_id=self._maple_owner_id,
            timeout=httpx_timeout,
            follow_redirects=False,
        )
        super().__init__(**filtered)

    def _validate_headers(self, headers: Any, custom_headers: Any) -> None:
        # Allow requests without Authorization to reach AsyncHermesMapleTransport so it returns local 401 JSON.
        del headers, custom_headers

    def cancel(self) -> None:
        """Thread-safely cancel only this client's in-flight requests."""
        self._maple_transport.cancel_owner(self._maple_owner_id)

    def copy(self, *args: Any, **kwargs: Any) -> MapleAsyncOpenAI:
        """Clone options into a fresh lightweight async client sharing this transport and cancel hook."""
        extra = dict(kwargs.pop("_extra_kwargs", {}) or {})
        extra.setdefault("_maple_transport", self._maple_transport)
        if self._real_client is not None:
            extra.setdefault("_real_client", self._real_client)
        kwargs["_extra_kwargs"] = extra
        if (
            "_enforce_credentials" not in kwargs
            and not self.api_key
            and self._api_key_provider is None
        ):
            kwargs["_enforce_credentials"] = False
        return super().copy(*args, **kwargs)

    with_options = copy


def build_sync_client(**client_kwargs: Any) -> MapleOpenAI:
    """Lazily build a `MapleOpenAI` client without touching `maple_provider_native` or the network."""
    return MapleOpenAI(**client_kwargs)
