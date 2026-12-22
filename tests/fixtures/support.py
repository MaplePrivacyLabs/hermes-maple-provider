"""Shared test constants, Maple catalog builders, SSE helpers, and fake SDK wiring."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from fakes.fake_maple_sdk import (
    FakeRequest,
    MapleClient,
    MapleError,
    MapleResponse,
    json_response,
    sse_response,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

SENTINEL_HOST = "maple.invalid"
BASE_URL = "https://maple.invalid/v1"
MODELS_URL = "https://maple.invalid/maple/models"
KEY = "maple-test-key-1"
KEY_ENV = "MAPLE_HERMES_API_KEY"
DEFAULT_MODEL = "deepseek-v4-1-flash-1214"


def model(
    model_id: str = DEFAULT_MODEL,
    *,
    display_name: str | None = None,
    access: str = "free",
    tasks: Sequence[str] | None = None,
    chat: bool = True,
    tool_use: bool = True,
    vision: bool = False,
    reasoning: bool = False,
    context_window: int | None = 1048576,
    max_context_tokens: int | None = None,
    max_completion_tokens: int | None = 32768,
    reasoning_spec: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build a Maple `/v1/models` catalog item matching the Maple enclave payload schema."""
    if tasks is None:
        resolved_tasks = ["generate", "vision"] if vision else ["generate"]
    else:
        resolved_tasks = list(tasks)

    item: dict[str, Any] = {
        "id": model_id,
        "object": "model",
        "display_name": display_name or model_id,
        "access": access,
        "tasks": resolved_tasks,
        "capabilities": {
            "chat": chat,
            "tool_use": tool_use,
            "vision": vision,
            "reasoning": reasoning
            or bool(reasoning_spec and reasoning_spec.get("supported_efforts")),
        },
    }
    if context_window is not None:
        item["context_window"] = context_window
    if max_context_tokens is not None:
        item["max_context_tokens"] = max_context_tokens
    if max_completion_tokens is not None:
        item["max_completion_tokens"] = max_completion_tokens
    if reasoning_spec is not None:
        item["reasoning"] = dict(reasoning_spec)
    item.update(extra)
    return item


def listing_payload(*models: dict[str, Any]) -> dict[str, Any]:
    """Build a `/v1/models` JSON response body."""
    items = list(models) if models else [model()]
    return {"object": "list", "data": items}


def listing(
    *models: dict[str, Any],
    status: int = 200,
    headers: Sequence[tuple[str, str]] = (),
) -> MapleResponse:
    """Build a `MapleResponse` carrying a Maple `/v1/models` listing."""
    return json_response(
        status=status, payload=listing_payload(*models), headers=headers
    )


def chat_completion_payload(
    content: str = "ok",
    *,
    model_id: str = DEFAULT_MODEL,
    finish_reason: str = "stop",
    tool_calls: list[dict[str, Any]] | None = None,
    usage: dict[str, int] | None = None,
    completion_id: str = "chatcmpl-maple-1",
) -> dict[str, Any]:
    """Build a non-streaming OpenAI Chat Completions payload."""
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": 1700000000,
        "model": model_id,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": usage
        or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def sse_chat_chunk(
    content: str | None = None,
    *,
    role: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str | None = None,
    model_id: str = DEFAULT_MODEL,
    chunk_id: str = "chatcmpl-maple-stream-1",
    usage: dict[str, int] | None = None,
    reasoning_content: str | None = None,
) -> bytes:
    """Encode a single OpenAI Chat Completions SSE `data:` frame."""
    delta: dict[str, Any] = {}
    if role is not None:
        delta["role"] = role
    if content is not None:
        delta["content"] = content
    if reasoning_content is not None:
        delta["reasoning_content"] = reasoning_content
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls
    payload: dict[str, Any] = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": 1700000000,
        "model": model_id,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        payload["usage"] = usage
    return b"data: " + json.dumps(payload).encode("utf-8") + b"\n\n"


def sse_chat_events(
    *texts: str,
    model_id: str = DEFAULT_MODEL,
    usage: dict[str, int] | None = None,
    include_done: bool = True,
) -> list[bytes]:
    """Build a full sequence of OpenAI Chat Completions SSE chunks."""
    events: list[bytes] = []
    for idx, text in enumerate(texts):
        events.append(
            sse_chat_chunk(
                text,
                role="assistant" if idx == 0 else None,
                model_id=model_id,
            )
        )
    events.append(sse_chat_chunk(finish_reason="stop", model_id=model_id, usage=usage))
    if include_done:
        events.append(b"data: [DONE]\n\n")
    return events


class GatedMapleResponse(MapleResponse):
    """`MapleResponse` subclass whose `iter_chunks()` blocks between chunks on a `threading.Event`.

    Used to prove incremental delivery (chunk 1 yields before chunk 2 is unblocked) and
    immediate unblocking on mid-stream `cancel()` / `close()`.
    """

    def __init__(
        self,
        chunks: Iterable[bytes | BaseException],
        *,
        gate: threading.Event,
        gate_after_index: int = 0,
        status: int = 200,
        headers: Sequence[tuple[str, str]] = (("content-type", "text/event-stream"),),
        chunk1_yielded: threading.Event | None = None,
        gate_entered: threading.Event | None = None,
        on_chunk_thread: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(status=status, headers=headers, chunks=chunks)
        self.gate = gate
        self.gate_after_index = gate_after_index
        self.chunk1_yielded = chunk1_yielded or threading.Event()
        self.gate_entered = gate_entered or threading.Event()
        self.on_chunk_thread = on_chunk_thread
        self._wake = threading.Event()
        self.iter_thread_ids: list[int] = []

    def cancel(self) -> None:
        super().cancel()
        self._wake.set()

    def close(self) -> None:
        super().close()
        self._wake.set()

    def _is_cancelled(self) -> bool:
        return self._cancelled or (
            self._cancel_token is not None and self._cancel_token.is_cancelled
        )

    def _wait_on_gate(self) -> None:
        self.gate_entered.set()
        while not self.gate.is_set():
            if self._closed:
                return
            if self._is_cancelled():
                raise MapleError("Cancelled", "stream cancelled while gated")
            if self._wake.wait(timeout=0.01):
                self._wake.clear()

    def iter_chunks(self) -> Iterable[bytes]:  # type: ignore[override]
        self.iter_started = True
        try:
            for idx, item in enumerate(self._chunks):
                tid = threading.get_ident()
                self.iter_thread_ids.append(tid)
                if self.on_chunk_thread is not None:
                    self.on_chunk_thread(tid)

                if idx > self.gate_after_index and idx == self.gate_after_index + 1:
                    self._wait_on_gate()

                if self._closed:
                    return
                if self._is_cancelled():
                    raise MapleError("Cancelled", "request cancelled")
                if isinstance(item, BaseException):
                    raise item
                yield bytes(item)
                if idx == self.gate_after_index:
                    self.chunk1_yielded.set()
            if not self._closed and self._is_cancelled():
                raise MapleError("Cancelled", "request cancelled")
        finally:
            self.iter_finished = True


class RecordingFakeClient(MapleClient):
    """Fake `MapleClient` tracking factory calls alongside every received `FakeRequest`."""

    def __init__(
        self,
        base_url: str = "https://enclave.trymaple.ai",
        pcr0_env: str = "production",
        *,
        cache_namespace_root: bytes | str | None = None,
        allow_insecure_loopback: bool = False,
    ) -> None:
        super().__init__(
            base_url=base_url,
            pcr0_env=pcr0_env,
            cache_namespace_root=cache_namespace_root,
            allow_insecure_loopback=allow_insecure_loopback,
        )
        self.factory_calls: list[dict[str, Any]] = []


def enqueue_json(
    client: MapleClient,
    payload: Any,
    status: int = 200,
    headers: Sequence[tuple[str, str]] = (),
) -> MapleClient:
    """Enqueue a JSON `MapleResponse` onto *client*."""
    return client.enqueue_json(payload, status=status, headers=headers)


def enqueue_sse(
    client: MapleClient,
    events: Iterable[str | bytes | BaseException],
    status: int = 200,
    headers: Sequence[tuple[str, str]] = (),
) -> MapleClient:
    """Enqueue an SSE `MapleResponse` onto *client*."""
    return client.enqueue(sse_response(events, status=status, headers=headers))


def install_fake_sdk(
    client: RecordingFakeClient | MapleClient | None = None,
    *,
    monkeypatch: Any = None,
    api_key: str | None = KEY,
) -> RecordingFakeClient | MapleClient:
    """Install *client* via `sessions.set_sdk_factory`, clear caches/sessions, and optionally set env key."""
    from maple_provider import catalog, sessions

    target = client if client is not None else RecordingFakeClient()
    catalog.clear_caches()
    sessions.reset_sessions()

    def _factory(**kwargs: Any) -> MapleClient:
        if isinstance(target, RecordingFakeClient):
            target.factory_calls.append(dict(kwargs))
        return target

    sessions.set_sdk_factory(_factory)
    if monkeypatch is not None and api_key is not None:
        monkeypatch.setenv(KEY_ENV, api_key)
    return target


def all_requests(client: MapleClient) -> list[FakeRequest]:
    """Return every `FakeRequest` recorded by *client* in order."""
    return list(client.requests)
