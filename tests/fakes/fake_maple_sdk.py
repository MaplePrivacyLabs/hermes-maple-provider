"""In-memory `maple_sdk` contract fake (Phase 0).

Self-test: `python tests/fakes/fake_maple_sdk.py`.
Supports scripted responses: `MapleResponse`, `MapleError`/`Exception`, or
`callable(FakeRequest) -> MapleResponse | Exception`.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

MapleErrorKind = Literal[
    "Config", "Attestation", "Protocol", "Timeout", "Network", "Cancelled"
]


class MapleError(Exception):
    def __init__(self, kind: MapleErrorKind, message: str = "") -> None:
        self.kind = kind
        self.message = message
        super().__init__(message or kind)


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)


@dataclass(frozen=True)
class FakeRequest:
    method: str
    path: str
    headers: tuple[tuple[str, str], ...]
    body: bytes | None
    api_key: str
    request_timeout_s: float
    stream_idle_timeout_s: float
    cancel_token: CancelToken
    base_url: str
    pcr0_env: str
    cache_namespace_root: bytes | str | None
    allow_insecure_loopback: bool

    def header(self, name: str, default: str | None = None) -> str | None:
        lname = name.lower()
        for k, v in reversed(self.headers):
            if k.lower() == lname:
                return v
        return default


class MapleResponse:
    """Response whose chunks may contain bytes or exceptions (raised when reached)."""

    def __init__(
        self,
        status: int = 200,
        headers: Sequence[tuple[str, str]] = (),
        chunks: Iterable[bytes | BaseException] = (),
        *,
        cancel_token: CancelToken | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self.status = int(status)
        self.headers: list[tuple[str, str]] = [(str(k), str(v)) for k, v in headers]
        self._chunks = list(chunks)
        self._cancel_token = cancel_token
        self._delay_s = delay_s
        self._closed = False
        self._cancelled = False
        self.iter_started = False
        self.iter_finished = False
        self.closed_count = 0

    def cancel(self) -> None:
        self._cancelled = True
        if self._cancel_token is not None:
            self._cancel_token.cancel()

    def close(self) -> None:
        self._closed = True
        self.closed_count += 1

    def iter_chunks(self) -> Iterator[bytes]:
        self.iter_started = True
        try:
            for item in self._chunks:
                if self._closed:
                    return
                if self._cancelled or (
                    self._cancel_token is not None and self._cancel_token.is_cancelled
                ):
                    raise MapleError("Cancelled", "request cancelled")
                if self._delay_s:
                    timer = threading.Timer(self._delay_s, lambda: None)
                    timer.start()
                    timer.join()
                if isinstance(item, BaseException):
                    raise item
                yield bytes(item)
            if not self._closed and (
                self._cancelled
                or (self._cancel_token is not None and self._cancel_token.is_cancelled)
            ):
                raise MapleError("Cancelled", "request cancelled")
        finally:
            self.iter_finished = True


def json_response(
    status: int = 200,
    payload: Any = None,
    headers: Sequence[tuple[str, str]] = (),
) -> MapleResponse:
    body = json.dumps({} if payload is None else payload).encode()
    return MapleResponse(
        status, [("content-type", "application/json"), *headers], [body]
    )


def sse_response(
    events: Iterable[str | bytes | BaseException],
    status: int = 200,
    headers: Sequence[tuple[str, str]] = (),
) -> MapleResponse:
    chunks: list[bytes | BaseException] = []
    for ev in events:
        if isinstance(ev, BaseException):
            chunks.append(ev)
        else:
            raw = ev if isinstance(ev, bytes) else ev.encode()
            chunks.append(
                raw if raw.startswith(b"data:") else b"data: " + raw + b"\n\n"
            )
    return MapleResponse(
        status, [("content-type", "text/event-stream"), *headers], chunks
    )


class MapleClient:
    """Thread-safe scripted fake of the frozen v0.1.0 client."""

    instances: list[MapleClient] = []
    lock = threading.Lock()

    def __init__(
        self,
        base_url: str = "https://enclave.trymaple.ai",
        pcr0_env: str = "production",
        *,
        cache_namespace_root: bytes | str | None = None,
        allow_insecure_loopback: bool = False,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme != "https":
            host = (parsed.hostname or "").lower()
            if not (
                allow_insecure_loopback
                and parsed.scheme == "http"
                and host in {"127.0.0.1", "localhost", "::1"}
            ):
                raise MapleError(
                    "Config",
                    "base_url must be https:// (loopback requires allow_insecure_loopback=True)",
                )
        if pcr0_env not in {"production", "development"}:
            raise MapleError("Config", f"invalid pcr0_env: {pcr0_env}")
        if cache_namespace_root is not None:
            if isinstance(cache_namespace_root, str):
                try:
                    raw = __import__("base64").b64decode(
                        cache_namespace_root, validate=True
                    )
                except Exception as exc:
                    raise MapleError(
                        "Config", "cache_namespace_root must be 32-byte base64"
                    ) from exc
                if len(raw) != 32:
                    raise MapleError(
                        "Config", "cache_namespace_root must decode to 32 bytes"
                    )
            elif isinstance(cache_namespace_root, bytes):
                if len(cache_namespace_root) != 32:
                    raise MapleError("Config", "cache_namespace_root must be 32 bytes")
        self.base_url = base_url.rstrip("/")
        self.pcr0_env = pcr0_env
        self.cache_namespace_root = cache_namespace_root
        self.allow_insecure_loopback = allow_insecure_loopback
        self.requests: list[FakeRequest] = []
        self._script: deque[Any] = deque()
        with MapleClient.lock:
            MapleClient.instances.append(self)

    def enqueue(self, item: Any) -> MapleClient:
        if isinstance(item, (dict, list)):
            item = json_response(200, item)
        self._script.append(item)
        return self

    def enqueue_json(
        self, payload: Any, status: int = 200, headers: Sequence[tuple[str, str]] = ()
    ) -> MapleClient:
        return self.enqueue(json_response(status, payload, headers))

    def enqueue_sse(
        self, events: Iterable[str | bytes | BaseException], status: int = 200
    ) -> MapleClient:
        return self.enqueue(sse_response(events, status))

    def enqueue_error(self, kind: MapleErrorKind, message: str = "") -> MapleClient:
        return self.enqueue(MapleError(kind, message))

    def request(
        self,
        method: str,
        path: str,
        headers: Sequence[tuple[str, str]],
        body: bytes | None,
        api_key: str,
        *,
        request_timeout_s: float = 300.0,
        stream_idle_timeout_s: float = 360.0,
        cancel_token: CancelToken | None = None,
    ) -> MapleResponse:
        if not isinstance(path, str) or not path.startswith("/"):
            raise MapleError("Config", "path must be relative and start with /")
        if "://" in path:
            raise MapleError("Config", "absolute URL not allowed")
        token = cancel_token if cancel_token is not None else CancelToken()
        norm_headers: list[tuple[str, str]] = []
        for k, v in headers:
            if not isinstance(k, str) or not isinstance(v, str):
                raise MapleError("Config", "headers must be (str, str)")
            if "\r" in k or "\n" in k or "\r" in v or "\n" in v:
                raise MapleError("Config", "header CR/LF rejected")
            norm_headers.append((k, v))
        req = FakeRequest(
            method=method.upper(),
            path=path,
            headers=tuple(norm_headers),
            body=None if body is None else bytes(body),
            api_key=api_key,
            request_timeout_s=request_timeout_s,
            stream_idle_timeout_s=stream_idle_timeout_s,
            cancel_token=token,
            base_url=self.base_url,
            pcr0_env=self.pcr0_env,
            cache_namespace_root=self.cache_namespace_root,
            allow_insecure_loopback=self.allow_insecure_loopback,
        )
        self.requests.append(req)
        if token.is_cancelled:
            raise MapleError("Cancelled", "cancelled before request")
        item: Any = json_response(200, {"object": "list", "data": []})
        if self._script:
            item = self._script.popleft()
            if callable(item):
                item = item(req)
        if isinstance(item, BaseException):
            raise item
        if not isinstance(item, MapleResponse):
            raise TypeError(
                f"fake script item must be MapleResponse/Exception/callable, got {type(item)!r}"
            )
        item._cancel_token = token
        return item


class FakeMapleSDK:
    MapleClient = MapleClient
    MapleResponse = MapleResponse
    MapleError = MapleError
    CancelToken = CancelToken
    json_response = staticmethod(json_response)
    sse_response = staticmethod(sse_response)

    @classmethod
    def reset(cls) -> None:
        with MapleClient.lock:
            MapleClient.instances.clear()


def _self_test() -> None:
    client = MapleClient("https://example.test", "development")
    token = CancelToken()
    resp = client.enqueue_sse([b"one", b"two"]).request(
        "POST",
        "/v1/chat/completions",
        [("content-type", "application/json")],
        b"{}",
        "maple-test-key",
        cancel_token=token,
    )
    assert list(resp.iter_chunks()) == [b"data: one\n\n", b"data: two\n\n"]
    assert client.requests[0].path == "/v1/chat/completions"
    try:
        MapleClient("http://127.0.0.1:9", allow_insecure_loopback=False)
    except MapleError as exc:
        assert exc.kind == "Config"
    else:
        raise AssertionError("http should be rejected")
    MapleClient("http://127.0.0.1:9", allow_insecure_loopback=True)
    print("fake_maple_sdk self-test ok")


if __name__ == "__main__":
    _self_test()
