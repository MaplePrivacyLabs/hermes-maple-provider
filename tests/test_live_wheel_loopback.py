"""Real native wheel → HermesMapleTransport → encrypted COSE_Sign1 loopback peer."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

try:
    import maple_provider_native as native
except ImportError:  # plugin/unit CI uses the fake only
    native = None

pytestmark = pytest.mark.skipif(
    native is None,
    reason="maple-provider-native wheel not installed (run live-wheel CI job)",
)


def _load_server():
    path = ROOT / "native" / "tests" / "conftest.py"
    spec = importlib.util.spec_from_file_location(
        "maple_native_loopback_conftest", path
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.Server


def _frames(model: str, text: str) -> list[bytes]:
    ev = json.dumps(
        {
            "id": "chatcmpl-native",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": text},
                    "finish_reason": None,
                }
            ],
        }
    )
    return [b"data: " + ev.encode() + b"\n\n", b"data: [DONE]\n\n"]


def test_plugin_real_native_loopback_sync_and_async(profile, monkeypatch):
    from fixtures.support import KEY

    from maple_provider import catalog, sessions

    Server = _load_server()
    server = Server()
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}
    )
    thread.start()
    monkeypatch.setattr(sessions, "_SDK_FACTORY", None)
    sessions.set_sdk_factory(
        lambda **kw: native.MapleClient(
            server.url, "development", allow_insecure_loopback=True
        )
    )
    sessions.reset_sessions()
    catalog.clear_caches()
    try:
        listing = {
            "object": "list",
            "data": [
                {
                    "id": "deepseek-v4-1-flash-1214",
                    "display_name": "DeepSeek 1214",
                    "context_window": 1048576,
                    "access": "free",
                    "tasks": ["generate"],
                    "capabilities": {
                        "chat": True,
                        "vision": True,
                        "reasoning": True,
                        "tool_use": True,
                    },
                    "reasoning": {
                        "mandatory": False,
                        "default_enabled": True,
                        "default_effort": "medium",
                        "supported_efforts": ["low", "medium", "high"],
                    },
                }
            ],
        }
        server.headers = [("content-type", "application/json")]
        server.chunks = [json.dumps(listing).encode()]
        assert profile.fetch_models(api_key=KEY) == ["deepseek-v4-1-flash-1214"]
        assert profile.get_model_context_length("deepseek-v4-1-flash-1214") == 1048576

        server.headers = [("content-type", "text/event-stream")]
        server.chunks = _frames("deepseek-v4-1-flash-1214", "sync-ok")
        client = profile.create_client(api_key=KEY)
        stream = client.chat.completions.create(
            model="deepseek-v4-1-flash-1214",
            messages=[{"role": "user", "content": "x"}],
            stream=True,
        )
        assert (
            "".join(ch.choices[0].delta.content or "" for ch in stream if ch.choices)
            == "sync-ok"
        )

        async def run_async():
            server.chunks = _frames("deepseek-v4-1-flash-1214", "async-ok")
            ac = client.HERMES_ASYNC_CLIENT(client)
            ast = await ac.chat.completions.create(
                model="deepseek-v4-1-flash-1214",
                messages=[{"role": "user", "content": "x"}],
                stream=True,
            )
            out = ""
            async for ch in ast:
                if ch.choices:
                    out += ch.choices[0].delta.content or ""
            await ast.close()
            return out

        assert asyncio.run(run_async()) == "async-ok"
        assert len(server.sessions) == 1
        assert len(server.requests) == 3
    finally:
        for gate in (server.handshake, server.start, server.after_first):
            gate.release.set()
        server.shutdown()
        thread.join()
        sessions.set_sdk_factory(None)
        sessions.reset_sessions()
        catalog.clear_caches()
    assert not server.failed.is_set()
