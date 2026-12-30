"""Sync and async HTTPX transports bridging Hermes's `maple.invalid` sentinel to `maple_sdk`."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import math
import threading
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx

from . import sessions

SENTINEL_HOST = "maple.invalid"
SENTINEL_BASE_URL = "https://maple.invalid/v1"
SENTINEL_MODELS_URL = "https://maple.invalid/maple/models"

DEFAULT_REQUEST_TIMEOUT_S = 300.0
DEFAULT_STREAM_IDLE_TIMEOUT_S = 360.0

_ALLOWED_ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/v1/models"): "/v1/models",
    ("GET", "/maple/models"): "/v1/models",
    ("POST", "/v1/chat/completions"): "/v1/chat/completions",
    ("POST", "/v1/embeddings"): "/v1/embeddings",
}

_STRIPPED_REQUEST_HEADERS = frozenset(
    {
        "authorization",
        "host",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

_VALID_MAPLE_KINDS = frozenset(
    {"Config", "Attestation", "Protocol", "Timeout", "Network", "Cancelled"}
)
_EOF = object()


class _MapleTransportErrorMixin:
    """Typed marker mixin for Maple errors surfaced across the HTTPX transport boundary."""

    maple_kind: str = "Protocol"
    post_delta: bool = False

    def __init__(
        self,
        message: str,
        *,
        maple_kind: str | None = None,
        post_delta: bool = False,
        request: httpx.Request | None = None,
    ) -> None:
        if maple_kind is not None:
            self.maple_kind = maple_kind
        self.post_delta = bool(post_delta)
        super().__init__(message, request=request)  # type: ignore[call-arg]


class MapleTimeoutError(_MapleTransportErrorMixin, httpx.ReadTimeout):
    maple_kind = "Timeout"


class MapleAttestationError(_MapleTransportErrorMixin, httpx.TransportError):
    maple_kind = "Attestation"


class MapleProtocolError(_MapleTransportErrorMixin, httpx.RemoteProtocolError):
    maple_kind = "Protocol"


class MapleNetworkError(_MapleTransportErrorMixin, httpx.ConnectError):
    maple_kind = "Network"


class MapleCancelledError(_MapleTransportErrorMixin, httpx.ReadError):
    maple_kind = "Cancelled"


class MapleConfigError(_MapleTransportErrorMixin, httpx.TransportError):
    maple_kind = "Config"


_KIND_TO_EXCEPTION: dict[str, type[httpx.TransportError]] = {
    "Timeout": MapleTimeoutError,
    "Attestation": MapleAttestationError,
    "Protocol": MapleProtocolError,
    "Network": MapleNetworkError,
    "Cancelled": MapleCancelledError,
    "Config": MapleConfigError,
}


def map_maple_error(
    exc: BaseException,
    *,
    post_delta: bool = False,
    request: httpx.Request | None = None,
) -> httpx.TransportError | None:
    """Translate an SDK `MapleError` (or Maple transport error) into a typed `httpx.TransportError`."""
    if isinstance(exc, _MapleTransportErrorMixin):
        if post_delta and not exc.post_delta:
            cls = _KIND_TO_EXCEPTION.get(exc.maple_kind, MapleProtocolError)
            return cls(
                str(exc), maple_kind=exc.maple_kind, post_delta=True, request=request
            )
        if request is not None and getattr(exc, "_request", None) is None:
            exc._request = request  # type: ignore[attr-defined]
        return exc  # type: ignore[return-value]

    kind = getattr(exc, "kind", None)
    if isinstance(kind, str) and kind in _VALID_MAPLE_KINDS:
        cls = _KIND_TO_EXCEPTION[kind]
        msg = str(getattr(exc, "message", "") or exc or kind)
        return cls(msg, maple_kind=kind, post_delta=post_delta, request=request)

    if isinstance(exc, TimeoutError):
        return MapleTimeoutError(
            str(exc) or "Maple request timed out",
            post_delta=post_delta,
            request=request,
        )

    return None


def _is_sse_response(headers: list[tuple[str, str]]) -> bool:
    for name, value in headers:
        if name.lower() == "content-type" and value.lower().startswith(
            "text/event-stream"
        ):
            return True
    return False


def _is_meaningful_chunk(chunk: bytes, *, is_sse: bool) -> bool:
    if not chunk:
        return False
    if not is_sse:
        return True
    for line in chunk.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(b":"):
            continue
        return True
    return False


def _positive_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        fval = float(value)
        if math.isfinite(fval) and fval > 0.0:
            return fval
    return None


def _resolve_timeouts(
    request: httpx.Request,
    *,
    default_request_timeout_s: float,
    default_stream_idle_timeout_s: float,
) -> tuple[float, float]:
    ext = (
        request.extensions.get("timeout")
        if isinstance(request.extensions, dict)
        else None
    )
    if not isinstance(ext, dict):
        return default_request_timeout_s, default_stream_idle_timeout_s

    read_t = _positive_finite_float(ext.get("read"))
    connect_t = _positive_finite_float(ext.get("connect"))

    if read_t is not None:
        return read_t, read_t
    if connect_t is not None:
        return connect_t, default_stream_idle_timeout_s
    return default_request_timeout_s, default_stream_idle_timeout_s


def _prepare_request_parts(
    request: httpx.Request,
) -> tuple[str, str, list[tuple[str, str]], str]:
    """Validate sentinel host + route, strip auth/host headers, and extract Bearer token."""
    scheme = (request.url.scheme or "").lower()
    host = (request.url.host or "").lower()
    if scheme != "https" or host != SENTINEL_HOST:
        raise MapleConfigError(
            f"Refusing Maple request to {request.url.scheme}://{request.url.host}: "
            f"only https://{SENTINEL_HOST} is permitted.",
            request=request,
        )

    method = request.method.upper()
    raw_path = request.url.path or "/"
    target_path = _ALLOWED_ROUTES.get((method, raw_path))
    if target_path is None:
        raise MapleConfigError(
            f"Unsupported Maple route: {method} {raw_path}",
            request=request,
        )

    if request.url.query:
        query_str = request.url.query.decode("ascii", errors="strict")
        if "://" in query_str:
            raise MapleConfigError(
                "Absolute URL in query string is not allowed.", request=request
            )
        target_path = f"{target_path}?{query_str}"

    api_key = ""
    forwarded_headers: list[tuple[str, str]] = []
    for key, value in request.headers.multi_items():
        lower_key = key.lower()
        if lower_key == "authorization":
            scheme_part, _, token_part = value.strip().partition(" ")
            if scheme_part.lower() == "bearer" and token_part.strip():
                api_key = token_part.strip()
            continue
        if lower_key in _STRIPPED_REQUEST_HEADERS:
            continue
        forwarded_headers.append((key, value))

    return method, target_path, forwarded_headers, api_key


def _missing_api_key_response(request: httpx.Request) -> httpx.Response:
    payload = {
        "error": {
            "message": (
                "Missing Maple API key. Configure MAPLE_HERMES_API_KEY via "
                "`hermes plugins config maple-provider`."
            ),
            "type": "authentication_error",
            "code": "missing_api_key",
        }
    }
    return httpx.Response(
        status_code=401,
        headers=[("content-type", "application/json")],
        content=json.dumps(payload).encode("utf-8"),
        request=request,
    )


def _safe_cancel_token(token: Any) -> None:
    if token is None:
        return
    try:
        token.cancel()
    except Exception:
        pass


def _safe_cancel_response(resp: Any) -> None:
    if resp is None:
        return
    try:
        resp.cancel()
    except Exception:
        pass


def _safe_close_response(resp: Any) -> None:
    if resp is None:
        return
    try:
        resp.close()
    except Exception:
        pass


class _ActiveRequestTracker:
    """Thread-safe tracker for per-transport active cancel tokens and SDK responses."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next_id = 0
        # req_id -> (owner_id, cancel_token, sdk_response_or_none)
        self._active: dict[int, tuple[object | None, Any, Any | None]] = {}

    def register(self, owner_id: object | None, token: Any) -> int:
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            self._active[req_id] = (owner_id, token, None)
            return req_id

    def attach_response(self, req_id: int, sdk_response: Any) -> bool:
        """Attach *sdk_response* if the request is still active and uncancelled.

        Returns False if the request was cancelled/closed before headers returned.
        """
        with self._lock:
            entry = self._active.get(req_id)
            if entry is None:
                return False
            owner_id, token, _ = entry
            if getattr(token, "is_cancelled", False):
                self._active.pop(req_id, None)
                return False
            self._active[req_id] = (owner_id, token, sdk_response)
            return True

    def unregister(self, req_id: int) -> None:
        with self._lock:
            self._active.pop(req_id, None)

    def cancel_owner(self, owner_id: object) -> None:
        with self._lock:
            entries = [entry for entry in self._active.values() if entry[0] == owner_id]
        for _owner_id, token, sdk_response in entries:
            try:
                token.cancel()
            except Exception:
                pass
            _safe_cancel_response(sdk_response)

    def cancel_all(self) -> None:
        with self._lock:
            entries = list(self._active.values())
        for _owner_id, token, sdk_response in entries:
            try:
                token.cancel()
            except Exception:
                pass
            _safe_cancel_response(sdk_response)

    def close_owner(self, owner_id: object) -> None:
        with self._lock:
            matched = [
                (req_id, entry)
                for req_id, entry in self._active.items()
                if entry[0] == owner_id
            ]
            for req_id, _ in matched:
                self._active.pop(req_id, None)
        for _req_id, (_owner, token, sdk_response) in matched:
            try:
                token.cancel()
            except Exception:
                pass
            _safe_cancel_response(sdk_response)
            _safe_close_response(sdk_response)

    def close_all(self) -> None:
        with self._lock:
            entries = list(self._active.values())
            self._active.clear()
        for _owner_id, token, sdk_response in entries:
            try:
                token.cancel()
            except Exception:
                pass
            _safe_cancel_response(sdk_response)
            _safe_close_response(sdk_response)


_SSE_DONE_MARKERS = (b"data: [DONE]", b"data:[DONE]")


class _SseDoneHoldBuffer:
    """Incremental SSE buffer that holds from a line-start `[DONE]` marker until SDK EOF."""

    def __init__(self) -> None:
        self._holding = False
        self._held = bytearray()
        self._candidate = bytearray()
        self._at_line_start = True

    def feed(self, raw: bytes) -> bytes | None:
        if not raw:
            return None
        if self._holding:
            self._held.extend(raw)
            return None

        out = bytearray()
        data = bytes(self._candidate) + raw if self._candidate else raw
        self._candidate.clear()

        pos = 0
        n = len(data)
        while pos < n:
            if not self._at_line_start:
                nl = data.find(b"\n", pos)
                cr = data.find(b"\r", pos)
                if nl == -1 and cr == -1:
                    out.extend(data[pos:])
                    break
                if nl == -1:
                    brk = cr
                elif cr == -1:
                    brk = nl
                else:
                    brk = min(nl, cr)
                out.extend(data[pos : brk + 1])
                pos = brk + 1
                self._at_line_start = True
                continue

            b0 = data[pos]
            if b0 in (10, 13):  # \n or \r
                out.append(b0)
                pos += 1
                continue

            rem = data[pos:]
            if any(rem.startswith(marker) for marker in _SSE_DONE_MARKERS):
                self._holding = True
                self._held.extend(rem)
                break

            if any(marker.startswith(rem) for marker in _SSE_DONE_MARKERS):
                self._candidate.extend(rem)
                break

            self._at_line_start = False

        return bytes(out) if out else None

    def finish(self) -> bytes | None:
        if self._candidate:
            self._held.extend(self._candidate)
            self._candidate.clear()
        if not self._held:
            return None
        final = bytes(self._held)
        self._held.clear()
        return final


class _MapleSyncByteStream(httpx.SyncByteStream):
    def __init__(
        self,
        sdk_response: Any,
        *,
        request: httpx.Request,
        is_sse: bool,
        on_finish: Any,
    ) -> None:
        self._sdk_response = sdk_response
        self._request = request
        self._is_sse = is_sse
        self._on_finish = on_finish
        self._post_delta = False
        self._exhausted = False
        self._closed = False

    def __iter__(self) -> Iterator[bytes]:
        try:
            iterator = iter(self._sdk_response.iter_chunks())
            done_buffer = _SseDoneHoldBuffer() if self._is_sse else None
            while True:
                try:
                    chunk = next(iterator)
                except StopIteration:
                    self._exhausted = True
                    if done_buffer is not None:
                        tail = done_buffer.finish()
                        if tail:
                            yield tail
                    break
                if not chunk:
                    continue
                raw = bytes(chunk)
                if _is_meaningful_chunk(raw, is_sse=self._is_sse):
                    self._post_delta = True
                if done_buffer is not None:
                    emitted = done_buffer.feed(raw)
                    if emitted:
                        yield emitted
                    continue
                yield raw
        except Exception as exc:
            mapped = map_maple_error(
                exc, post_delta=self._post_delta, request=self._request
            )
            if mapped is not None:
                raise mapped from exc
            raise
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._on_finish()
        finally:
            if not self._exhausted:
                _safe_cancel_response(self._sdk_response)
            _safe_close_response(self._sdk_response)


class _MapleAsyncByteStream(httpx.AsyncByteStream):
    def __init__(
        self,
        sdk_response: Any,
        *,
        request: httpx.Request,
        is_sse: bool,
        on_finish: Any,
    ) -> None:
        self._sdk_response = sdk_response
        self._request = request
        self._is_sse = is_sse
        self._on_finish = on_finish
        self._post_delta = False
        self._exhausted = False
        self._closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        it = iter(self._sdk_response.iter_chunks())
        try:
            done_buffer = _SseDoneHoldBuffer() if self._is_sse else None
            while True:
                chunk = await asyncio.to_thread(next, it, _EOF)
                if chunk is _EOF:
                    self._exhausted = True
                    if done_buffer is not None:
                        tail = done_buffer.finish()
                        if tail:
                            yield tail
                    break
                if not chunk:
                    continue
                raw = bytes(chunk)
                if _is_meaningful_chunk(raw, is_sse=self._is_sse):
                    self._post_delta = True
                if done_buffer is not None:
                    emitted = done_buffer.feed(raw)
                    if emitted:
                        yield emitted
                    continue
                yield raw
        except Exception as exc:
            mapped = map_maple_error(
                exc, post_delta=self._post_delta, request=self._request
            )
            if mapped is not None:
                raise mapped from exc
            raise
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._on_finish()
        finally:
            if not self._exhausted:
                _safe_cancel_response(self._sdk_response)
            _safe_close_response(self._sdk_response)


class HermesMapleTransport(httpx.BaseTransport):
    """Synchronous HTTPX transport forwarding `maple.invalid` requests to `maple_sdk`."""

    def __init__(
        self,
        *,
        request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
        stream_idle_timeout_s: float = DEFAULT_STREAM_IDLE_TIMEOUT_S,
    ) -> None:
        self._default_request_timeout_s = float(request_timeout_s)
        self._default_stream_idle_timeout_s = float(stream_idle_timeout_s)
        self._tracker = _ActiveRequestTracker()

    def cancel_active(self) -> None:
        """Cancel all in-flight requests on this transport instance."""
        self._tracker.cancel_all()

    def cancel_owner(self, owner_id: object) -> None:
        """Cancel only requests owned by *owner_id* (a client/copy sharing this transport)."""
        self._tracker.cancel_owner(owner_id)

    def close_owner(self, owner_id: object) -> None:
        """Close only in-flight responses started by *owner_id*; never touches the shared client."""
        self._tracker.close_owner(owner_id)

    def close(self) -> None:
        """Close only responses owned by this transport; never closes the shared `MapleClient`."""
        self._tracker.close_all()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        method, target_path, forwarded_headers, api_key = _prepare_request_parts(
            request
        )
        if not api_key:
            return _missing_api_key_response(request)

        raw_body = request.read()
        body: bytes | None = (
            None if (method == "GET" and not raw_body) else bytes(raw_body)
        )
        req_timeout_s, idle_timeout_s = _resolve_timeouts(
            request,
            default_request_timeout_s=self._default_request_timeout_s,
            default_stream_idle_timeout_s=self._default_stream_idle_timeout_s,
        )

        owner_id = (
            request.extensions.get("maple_owner_id")
            if isinstance(request.extensions, dict)
            else None
        )
        try:
            sdk_client = sessions.get_client()
        except Exception as exc:
            mapped = map_maple_error(exc, post_delta=False, request=request)
            if mapped is not None:
                raise mapped from exc
            raise

        token = sessions.make_cancel_token(sdk_client)
        req_id = self._tracker.register(owner_id, token)
        try:
            sdk_response = sdk_client.request(
                method,
                target_path,
                forwarded_headers,
                body,
                api_key,
                request_timeout_s=req_timeout_s,
                stream_idle_timeout_s=idle_timeout_s,
                cancel_token=token,
            )
        except BaseException as exc:
            _safe_cancel_token(token)
            self._tracker.unregister(req_id)
            if isinstance(exc, Exception):
                mapped = map_maple_error(exc, post_delta=False, request=request)
                if mapped is not None:
                    raise mapped from exc
            raise

        if not self._tracker.attach_response(req_id, sdk_response):
            _safe_cancel_response(sdk_response)
            _safe_close_response(sdk_response)
            raise MapleCancelledError(
                "Maple request cancelled", post_delta=False, request=request
            )

        resp_headers = [(str(k), str(v)) for k, v in sdk_response.headers]
        stream = _MapleSyncByteStream(
            sdk_response,
            request=request,
            is_sse=_is_sse_response(resp_headers),
            on_finish=lambda: self._tracker.unregister(req_id),
        )
        return httpx.Response(
            status_code=int(sdk_response.status),
            headers=[
                (k.encode("ascii"), v.encode("utf-8")) for k, v in resp_headers
            ],
            stream=stream,
            request=request,
        )


class AsyncHermesMapleTransport(httpx.AsyncBaseTransport):
    """Asynchronous HTTPX transport forwarding `maple.invalid` requests to `maple_sdk`."""

    def __init__(
        self,
        *,
        request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
        stream_idle_timeout_s: float = DEFAULT_STREAM_IDLE_TIMEOUT_S,
    ) -> None:
        self._default_request_timeout_s = float(request_timeout_s)
        self._default_stream_idle_timeout_s = float(stream_idle_timeout_s)
        self._tracker = _ActiveRequestTracker()

    def cancel_active(self) -> None:
        """Cancel all in-flight requests on this transport instance."""
        self._tracker.cancel_all()

    def cancel_owner(self, owner_id: object) -> None:
        """Cancel only requests owned by *owner_id* (a client/copy sharing this transport)."""
        self._tracker.cancel_owner(owner_id)

    def close_owner(self, owner_id: object) -> None:
        """Close only in-flight responses started by *owner_id*; never touches the shared client."""
        self._tracker.close_owner(owner_id)

    async def aclose(self) -> None:
        """Close only responses owned by this transport; never closes the shared `MapleClient`."""
        self._tracker.close_all()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        method, target_path, forwarded_headers, api_key = _prepare_request_parts(
            request
        )
        if not api_key:
            return _missing_api_key_response(request)

        raw_body = await request.aread()
        body: bytes | None = (
            None if (method == "GET" and not raw_body) else bytes(raw_body)
        )
        req_timeout_s, idle_timeout_s = _resolve_timeouts(
            request,
            default_request_timeout_s=self._default_request_timeout_s,
            default_stream_idle_timeout_s=self._default_stream_idle_timeout_s,
        )

        owner_id = (
            request.extensions.get("maple_owner_id")
            if isinstance(request.extensions, dict)
            else None
        )
        try:
            sdk_client = await asyncio.to_thread(sessions.get_client)
        except Exception as exc:
            mapped = map_maple_error(exc, post_delta=False, request=request)
            if mapped is not None:
                raise mapped from exc
            raise

        token = sessions.make_cancel_token(sdk_client)
        req_id = self._tracker.register(owner_id, token)
        loop = asyncio.get_running_loop()
        cf_future: concurrent.futures.Future[Any] = concurrent.futures.Future()

        def _run_request() -> None:
            if not cf_future.set_running_or_notify_cancel():
                return
            try:
                response = sdk_client.request(
                    method,
                    target_path,
                    forwarded_headers,
                    body,
                    api_key,
                    request_timeout_s=req_timeout_s,
                    stream_idle_timeout_s=idle_timeout_s,
                    cancel_token=token,
                )
            except BaseException as exc:
                cf_future.set_exception(exc)
            else:
                cf_future.set_result(response)

        def _cleanup_late_response(fut: concurrent.futures.Future[Any]) -> None:
            if fut.cancelled():
                return
            try:
                if fut.exception() is not None:
                    return
                late_response = fut.result()
            except BaseException:
                return
            _safe_cancel_response(late_response)
            _safe_close_response(late_response)

        worker = threading.Thread(
            target=_run_request,
            name="maple-sdk-request",
            daemon=True,
        )
        try:
            worker.start()
            sdk_response = await asyncio.wrap_future(cf_future, loop=loop)
        except BaseException as exc:
            _safe_cancel_token(token)
            self._tracker.unregister(req_id)
            cf_future.add_done_callback(_cleanup_late_response)
            if isinstance(exc, Exception):
                mapped = map_maple_error(exc, post_delta=False, request=request)
                if mapped is not None:
                    raise mapped from exc
            raise

        if not self._tracker.attach_response(req_id, sdk_response):
            _safe_cancel_response(sdk_response)
            _safe_close_response(sdk_response)
            raise MapleCancelledError(
                "Maple request cancelled", post_delta=False, request=request
            )

        resp_headers = [(str(k), str(v)) for k, v in sdk_response.headers]
        stream = _MapleAsyncByteStream(
            sdk_response,
            request=request,
            is_sse=_is_sse_response(resp_headers),
            on_finish=lambda: self._tracker.unregister(req_id),
        )
        return httpx.Response(
            status_code=int(sdk_response.status),
            headers=[
                (k.encode("ascii"), v.encode("utf-8")) for k, v in resp_headers
            ],
            stream=stream,
            request=request,
        )


# Conventional aliases matching the technical plan.
MapleTransport = HermesMapleTransport
AsyncMapleTransport = AsyncHermesMapleTransport
