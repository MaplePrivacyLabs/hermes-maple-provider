"""Real-wheel end-to-end loopback test through HermesMapleTransport and MapleProfile.

Auto-skips when `maple_provider_native` is not installed (unless `MAPLE_REQUIRE_LIVE_WHEEL=1`).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from typing import Any

import pytest
from fixtures.support import DEFAULT_MODEL, listing_payload, model, sse_chat_events

from maple_provider import catalog, sessions

LIVE_TEST_API_KEY = "maple-test-key"
_REQUIRE_ENV = "MAPLE_REQUIRE_LIVE_WHEEL"


def _require_or_skip(reason: str) -> None:
    if os.environ.get(_REQUIRE_ENV) == "1":
        pytest.fail(f"{_REQUIRE_ENV}=1 but live wheel test cannot run: {reason}")
    pytest.skip(reason)


def _import_native() -> Any:
    try:
        import maple_provider_native  # type: ignore[import-not-found]
    except ImportError as exc:
        _require_or_skip(f"maple_provider_native is not importable ({exc})")
    return maple_provider_native


def _load_loopback_server_cls(repo_root: Path) -> type[Any]:
    conftest_path = repo_root / "native" / "tests" / "conftest.py"
    if not conftest_path.is_file():
        _require_or_skip(f"native loopback server module not found at {conftest_path}")

    module_name = "_maple_native_loopback_conftest"
    cached = sys.modules.get(module_name)
    if cached is not None and hasattr(cached, "Server"):
        return cached.Server

    spec = importlib.util.spec_from_file_location(module_name, conftest_path)
    if spec is None or spec.loader is None:
        _require_or_skip(f"unable to load module spec from {conftest_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except ImportError as exc:
        sys.modules.pop(module_name, None)
        _require_or_skip(
            f"native loopback server dependency unavailable (needs cryptography>=47): {exc}"
        )
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module.Server


@contextmanager
def _running_loopback_server(server_cls: type[Any]) -> Iterator[Any]:
    with server_cls() as peer:
        thread = Thread(target=peer.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield peer
        finally:
            for gate in (peer.handshake, peer.start, peer.after_first):
                gate.release.set()
            peer.shutdown()
            thread.join(timeout=5.0)
    assert not peer.failed.is_set(), "Loopback handler failed"


def test_live_wheel_loopback_models_sync_and_async_streams(
    profile: Any, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    native = _import_native()
    server_cls = _load_loopback_server_cls(repo_root)

    monkeypatch.setenv("MAPLE_HERMES_API_KEY", LIVE_TEST_API_KEY)
    sessions.reset_sessions()
    catalog.clear_caches()

    with _running_loopback_server(server_cls) as server:
        sessions.set_sdk_factory(
            lambda **_kw: native.MapleClient(
                server.url,
                "development",
                allow_insecure_loopback=True,
            )
        )
        try:
            # 1. `/v1/models` catalog fetch and context-window projection through real transport.
            live_context = 262144
            server.status = 200
            server.headers = [("content-type", "application/json")]
            server.chunks = [
                json.dumps(
                    listing_payload(
                        model(DEFAULT_MODEL, context_window=live_context),
                    )
                ).encode("utf-8")
            ]

            models = profile.fetch_models()
            assert models == [DEFAULT_MODEL]
            assert profile.get_model_context_length(DEFAULT_MODEL) == live_context

            # 2. Sync SSE stream through `profile.create_client`.
            sync_client = profile.create_client(api_key=LIVE_TEST_API_KEY)
            try:
                server.status = 200
                server.headers = [("content-type", "text/event-stream")]
                server.chunks = sse_chat_events("re", "al", model_id=DEFAULT_MODEL)

                with sync_client.chat.completions.create(
                    model=DEFAULT_MODEL,
                    messages=[{"role": "user", "content": "ping sync"}],
                    stream=True,
                ) as sync_stream:
                    sync_text = "".join(
                        chunk.choices[0].delta.content
                        for chunk in sync_stream
                        if chunk.choices and chunk.choices[0].delta.content
                    )
                assert sync_text == "real"

                # 3. Async SSE stream through `HERMES_ASYNC_CLIENT`.
                server.status = 200
                server.headers = [("content-type", "text/event-stream")]
                server.chunks = sse_chat_events("re", "al", model_id=DEFAULT_MODEL)

                async def _run_async_stream() -> str:
                    async_client = type(sync_client).HERMES_ASYNC_CLIENT(sync_client)
                    try:
                        async_stream = await async_client.chat.completions.create(
                            model=DEFAULT_MODEL,
                            messages=[{"role": "user", "content": "ping async"}],
                            stream=True,
                        )
                        async with async_stream:
                            parts = [
                                chunk.choices[0].delta.content
                                async for chunk in async_stream
                                if chunk.choices and chunk.choices[0].delta.content
                            ]
                        return "".join(parts)
                    finally:
                        await async_client.close()

                async_text = asyncio.run(_run_async_stream())
                assert async_text == "real"
            finally:
                sync_client.close()

            # All three requests must share a single attested Transport V2 session.
            assert len(server.sessions) == 1
            assert len(server.requests) == 3
            assert [req.metadata["target"] for req in server.requests] == [
                "/v1/models",
                "/v1/chat/completions",
                "/v1/chat/completions",
            ]
            assert all(
                req.metadata["credential"]
                == {"kind": "api_key", "value": LIVE_TEST_API_KEY}
                for req in server.requests
            )
            assert len({req.request_id for req in server.requests}) == 3
        finally:
            sessions.set_sdk_factory(None)
            sessions.reset_sessions()
            catalog.clear_caches()
