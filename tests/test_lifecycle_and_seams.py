"""Client lifecycle, openai==2.54 `with_options`, async adapter, cancel/close, and Hermes seam tests."""

from __future__ import annotations

import asyncio
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import openai
import pytest
from fakes import fake_maple_sdk as f
from fakes.fake_maple_sdk import FakeMapleSDK
from fixtures.support import (
    BASE_URL,
    DEFAULT_MODEL,
    KEY,
    GatedMapleResponse,
    chat_completion_payload,
    listing,
    sse_chat_chunk,
)

from maple_provider import sessions
from maple_provider.client import MapleAsyncOpenAI, MapleOpenAI
from maple_provider.transport import (
    AsyncHermesMapleTransport,
    HermesMapleTransport,
    MapleCancelledError,
)


def test_lazy_create_client_creates_zero_sdk_instances(profile, sdk, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "maple-test-key-should-be-ignored")

    client = profile.create_client(api_key=KEY)
    assert isinstance(client, MapleOpenAI)
    assert client.max_retries == 0
    assert str(client.base_url).rstrip("/") == BASE_URL
    assert sdk.factory_calls == []
    assert sdk.requests == []

    # Blank api_key must never fall back to OPENAI_API_KEY in os.environ.
    blank_client = profile.create_client(api_key="")
    assert blank_client.api_key == ""
    assert sdk.factory_calls == []

    # Also verify via sys.modules["maple_provider_native"] injection with set_sdk_factory(None).
    sessions.set_sdk_factory(None)
    FakeMapleSDK.reset()
    monkeypatch.setitem(sys.modules, "maple_provider_native", FakeMapleSDK)
    lazy_via_sysmod = profile.create_client(api_key=KEY)
    assert isinstance(lazy_via_sysmod, MapleOpenAI)
    assert FakeMapleSDK.MapleClient.instances == []


def test_hermes_create_openai_client_dispatches_lazily_to_maple_profile(profile, sdk):
    from agent.agent_runtime_helpers import create_openai_client

    fake_agent = SimpleNamespace(
        provider="maple",
        model=DEFAULT_MODEL,
        _client_log_context=lambda: "test-ctx",
    )
    client = create_openai_client(
        fake_agent,
        {"api_key": KEY, "base_url": BASE_URL},
        reason="agent_init",
        shared=True,
    )
    assert isinstance(client, MapleOpenAI)
    assert client.max_retries == 0
    assert str(client.base_url).rstrip("/") == BASE_URL
    assert sdk.factory_calls == []
    assert sdk.requests == []


def test_openai_with_options_preserves_transport_sentinel_cancel_timeout_and_headers(
    profile, sdk
):
    from hermes_cli.fallback_check import _without_sdk_retries

    parent = profile.create_client(api_key=KEY)
    assert isinstance(parent, MapleOpenAI)
    parent_transport = parent._maple_transport
    assert isinstance(parent_transport, HermesMapleTransport)

    # 1. fallback_check pattern: with_options(max_retries=0)
    no_retry = _without_sdk_retries(parent)
    assert isinstance(no_retry, MapleOpenAI)
    assert no_retry._maple_transport is parent_transport
    assert str(no_retry.base_url).rstrip("/") == BASE_URL
    assert no_retry.max_retries == 0
    assert callable(getattr(type(no_retry), "cancel", None))
    assert no_retry.HERMES_SKIP_TRANSPORT_WRAP is True

    # 2. warmer pattern: with_options(timeout=7) -> request.extensions["timeout"] reflects 7.0
    observed_extensions: list[dict] = []
    orig_handle = parent_transport.handle_request

    def _spy_handle(request: httpx.Request) -> httpx.Response:
        observed_extensions.append(dict(request.extensions))
        return orig_handle(request)

    parent_transport.handle_request = _spy_handle  # type: ignore[method-assign]
    try:
        timed = parent.with_options(max_retries=0, timeout=7)
        assert isinstance(timed, MapleOpenAI)
        assert timed._maple_transport is parent_transport
        assert str(timed.base_url).rstrip("/") == BASE_URL
        assert callable(getattr(type(timed), "cancel", None))

        sdk.enqueue(listing())
        timed.models.list()

        assert observed_extensions
        timeout_ext = observed_extensions[-1]["timeout"]
        assert timeout_ext["read"] == 7.0
        assert timeout_ext["connect"] == 7.0
        assert sdk.requests[-1].request_timeout_s == 7.0
        assert sdk.requests[-1].stream_idle_timeout_s == 7.0

        # 3. auxiliary_client pattern: with_options(default_headers=...)
        headed = parent.with_options(default_headers={"X-Hermes-Route": "aux-test"})
        assert isinstance(headed, MapleOpenAI)
        assert headed._maple_transport is parent_transport
        assert str(headed.base_url).rstrip("/") == BASE_URL
        assert callable(getattr(type(headed), "cancel", None))

        sdk.enqueue_json(chat_completion_payload("headed"))
        resp = headed.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "ping"}],
        )
        assert resp.choices[0].message.content == "headed"
        assert sdk.requests[-1].header("x-hermes-route") == "aux-test"
    finally:
        parent_transport.handle_request = orig_handle  # type: ignore[method-assign]


def test_hermes_async_client_via_to_async_client_and_skip_transport_wrap(profile, sdk):
    from agent.auxiliary_client import _maybe_wrap_anthropic, _to_async_client

    sync_client = profile.create_client(
        api_key=KEY,
        default_headers={"X-Aux-Sync": "preserved"},
    )
    assert sync_client.HERMES_SKIP_TRANSPORT_WRAP is True

    # Never rewrap MapleOpenAI even if api_mode="anthropic_messages" is passed.
    unwrapped = _maybe_wrap_anthropic(
        sync_client,
        DEFAULT_MODEL,
        KEY,
        BASE_URL,
        api_mode="anthropic_messages",
    )
    assert unwrapped is sync_client

    # Hermes auxiliary_client._to_async_client(sync_client, model) uses HERMES_ASYNC_CLIENT.
    async_client, resolved_model = _to_async_client(sync_client, DEFAULT_MODEL)
    assert resolved_model == DEFAULT_MODEL
    assert isinstance(async_client, MapleAsyncOpenAI)
    assert isinstance(async_client, openai.AsyncOpenAI)
    assert isinstance(async_client._client._transport, AsyncHermesMapleTransport)
    assert isinstance(async_client._client._transport, httpx.AsyncBaseTransport)
    assert async_client._real_client is sync_client
    assert async_client.HERMES_SKIP_TRANSPORT_WRAP is True
    assert str(async_client.base_url).rstrip("/") == BASE_URL

    # Direct class attribute call produces the same contract.
    direct_async = type(sync_client).HERMES_ASYNC_CLIENT(sync_client)
    assert isinstance(direct_async, MapleAsyncOpenAI)
    assert direct_async._real_client is sync_client

    # Async with_options preserves transport, _real_client, timeout, and headers.
    async_child = async_client.with_options(
        max_retries=0,
        timeout=9,
        default_headers={"X-Aux-Async": "added"},
    )
    assert isinstance(async_child, MapleAsyncOpenAI)
    assert async_child._maple_transport is async_client._maple_transport
    assert async_child._real_client is sync_client

    sdk.enqueue_json(chat_completion_payload("from async"))

    async def _call() -> str:
        res = await async_child.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hi"}],
        )
        return res.choices[0].message.content or ""

    assert asyncio.run(_call()) == "from async"
    assert sdk.requests[-1].header("x-aux-sync") == "preserved"
    assert sdk.requests[-1].header("x-aux-async") == "added"
    assert sdk.requests[-1].request_timeout_s == 9.0
    assert sdk.requests[-1].api_key == KEY

    # Callable api_key provider on sync client bridges cleanly to async client.
    dynamic_sync = profile.create_client(api_key=lambda: "maple-test-key-callable")
    dynamic_async, _ = _to_async_client(dynamic_sync, DEFAULT_MODEL)
    sdk.enqueue_json(chat_completion_payload("from callable async"))

    async def _call_dynamic() -> str:
        res = await dynamic_async.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hi"}],
        )
        return res.choices[0].message.content or ""

    assert asyncio.run(_call_dynamic()) == "from callable async"
    assert sdk.requests[-1].api_key == "maple-test-key-callable"


def test_close_child_and_primary_keeps_shared_sdk_session_and_sibling_stream_alive(
    profile, sdk
):
    parent = profile.create_client(api_key=KEY)
    child = parent.with_options(max_retries=0, timeout=5)

    # Prime shared MapleClient session via parent.
    gate = threading.Event()
    c1 = sse_chat_chunk("chunk-1", role="assistant")
    c2 = sse_chat_chunk("chunk-2", finish_reason="stop")
    done = b"data: [DONE]\n\n"
    sdk.enqueue(GatedMapleResponse([c1, c2, done], gate=gate))

    stream = parent.chat.completions.create(
        model=DEFAULT_MODEL,
        messages=[{"role": "user", "content": "stream"}],
        stream=True,
    )
    it = iter(stream)
    first_chunk = next(it)
    assert first_chunk.choices[0].delta.content == "chunk-1"
    assert len(sdk.factory_calls) == 1

    # Closing the with_options child must NOT kill parent's active stream or the shared session.
    child.close()
    assert child._client.is_closed is True
    assert parent._client.is_closed is False

    gate.set()
    remaining = [
        chunk.choices[0].delta.content for chunk in it if chunk.choices[0].delta.content
    ]
    assert remaining == ["chunk-2"]

    # Closing the primary client must still leave the shared MapleClient singleton intact.
    parent.close()
    assert parent._client.is_closed is True

    fresh = profile.create_client(api_key=KEY)
    sdk.enqueue(listing())
    fresh.models.list()
    assert len(sdk.factory_calls) == 1
    assert len(sdk.requests) == 2


def test_class_visible_cancel_aborts_only_this_client_and_integrates_with_lifecycle(
    profile, sdk
):
    from agent.client_lifecycle import ClientLifecycleMixin

    client_a = profile.create_client(api_key=KEY)
    client_b = profile.create_client(api_key=KEY)
    assert callable(getattr(type(client_a), "cancel", None))
    assert client_a._maple_transport is not client_b._maple_transport

    gate_a = threading.Event()
    gate_b = threading.Event()
    c1 = sse_chat_chunk("one", role="assistant")
    c2 = sse_chat_chunk("two", finish_reason="stop")
    done = b"data: [DONE]\n\n"
    resp_a = GatedMapleResponse([c1, c2, done], gate=gate_a)
    resp_b = GatedMapleResponse([c1, c2, done], gate=gate_b)
    sdk.enqueue(resp_a)
    sdk.enqueue(resp_b)

    stream_a = client_a.chat.completions.create(
        model=DEFAULT_MODEL,
        messages=[{"role": "user", "content": "a"}],
        stream=True,
    )
    stream_b = client_b.chat.completions.create(
        model=DEFAULT_MODEL,
        messages=[{"role": "user", "content": "b"}],
        stream=True,
    )
    it_a = iter(stream_a)
    it_b = iter(stream_b)
    assert next(it_a).choices[0].delta.content == "one"
    assert next(it_b).choices[0].delta.content == "one"

    # Drive Hermes's real ClientLifecycleMixin._abort_request_slot_client on client_a.
    class _Harness(ClientLifecycleMixin):
        def __init__(self) -> None:
            self._lock = threading.RLock()
            self._slot = {
                "client": client_a,
                "key": None,
                "poisoned": False,
                "in_use": True,
            }

        def _openai_client_lock(self):
            return self._lock

        def _request_slot(self, _slot_attr: str):
            return self._slot

        def _client_log_context(self) -> str:
            return "test-maple"

        def _force_close_tcp_sockets(self, _client):
            raise AssertionError("type(client).cancel must preempt TCP socket shutdown")

    harness = _Harness()
    canceller = threading.Thread(
        target=lambda: (
            resp_a.gate_entered.wait(timeout=2.0),
            harness._abort_request_slot_client(
                "_request_client_cache", client_a, reason="interrupt"
            ),
        ),
        daemon=True,
    )
    canceller.start()
    with pytest.raises((MapleCancelledError, openai.APIConnectionError)):
        next(it_a)
    canceller.join(timeout=2.0)

    assert harness._slot["poisoned"] is True

    # Client B's sibling stream must remain completely unaffected and finish cleanly.
    gate_b.set()
    b_tail = [ch.choices[0].delta.content for ch in it_b if ch.choices[0].delta.content]
    assert b_tail == ["two"]


def test_agent_init_preserves_base_url_str_and_strict_client_propagates_failure(
    profile, sdk, monkeypatch
):
    from agent.agent_init import _construct_openai_client, _init_openai_client
    from agent.agent_runtime_helpers import (
        _provider_supplied_client,
        create_openai_client,
    )

    class _AgentStub:
        provider = "maple"
        requested_provider = "maple"
        model = DEFAULT_MODEL
        base_url = BASE_URL
        api_key = ""
        api_mode = "chat_completions"
        quiet_mode = True
        platform = "cli"
        _client_kwargs: dict = {}
        _transport_cache: dict = {}

        def _apply_user_default_headers(self) -> None:
            return None

        def _client_log_context(self) -> str:
            return "agent-init-test"

        def _create_openai_client(
            self, client_kwargs: dict, *, reason: str, shared: bool
        ):
            return create_openai_client(
                self, client_kwargs, reason=reason, shared=shared
            )

    stub = _AgentStub()
    _construct_openai_client(stub, {"api_key": KEY, "base_url": BASE_URL}, BASE_URL)

    assert isinstance(stub.client, MapleOpenAI)
    assert isinstance(stub.base_url, str)
    assert stub.base_url == BASE_URL
    assert str(stub.client.base_url).rstrip("/") == BASE_URL
    assert sdk.factory_calls == []

    # strict_client=True: _provider_supplied_client propagates create_client errors (never falls back to stock OpenAI).
    monkeypatch.setattr(
        profile, "create_client", Mock(side_effect=RuntimeError("boom-create-client"))
    )
    with pytest.raises(RuntimeError, match="boom-create-client"):
        _provider_supplied_client(stub, {"api_key": KEY, "base_url": BASE_URL})

    # Documented startup fallback caveat (agent_init.py:837-865): when create_client raises at init,
    # _init_openai_client consults _build_on_init_fallback before re-raising.
    fallback_spy = Mock(return_value=False)
    monkeypatch.setattr("agent.agent_init._build_on_init_fallback", fallback_spy)
    with pytest.raises(RuntimeError, match="Failed to initialize OpenAI client"):
        _init_openai_client(
            stub, KEY, BASE_URL, fallback_model=None, _provider_timeout=None
        )
    fallback_spy.assert_called_once()


def test_with_options_cancel_is_owner_scoped_sync(profile, sdk):
    import threading

    c = profile.create_client(api_key=KEY)
    child = c.with_options(timeout=7)
    assert child._maple_transport is c._maple_transport
    entered = threading.Event()

    def slow(req):
        entered.set()
        assert req.cancel_token.wait(3)
        raise f.MapleError("Cancelled", "child cancelled")

    sdk.enqueue(slow)
    errs = []

    def run_child():
        try:
            child.chat.completions.create(
                model="deepseek-v4-1-flash-1214",
                messages=[{"role": "user", "content": "x"}],
            )
        except Exception as e:
            errs.append(e)

    th = threading.Thread(target=run_child)
    th.start()
    assert entered.wait(2)
    # cancelling parent must NOT cancel child's in-flight request
    c.cancel()
    assert not sdk.requests[-1].cancel_token.is_cancelled
    child.cancel()
    th.join(3)
    assert sdk.requests[-1].cancel_token.is_cancelled
    assert errs


def test_with_options_cancel_is_owner_scoped_async(profile, sdk):
    import asyncio

    c = profile.create_client(api_key=KEY)
    entered = threading.Event()

    def slow(req):
        entered.set()
        assert req.cancel_token.wait(3)
        raise f.MapleError("Cancelled", "child cancelled")

    sdk.enqueue(slow)

    async def go():
        ac = c.HERMES_ASYNC_CLIENT(c)
        ach = ac.with_options(timeout=7)
        assert ach._maple_transport is ac._maple_transport
        task = asyncio.create_task(
            ach.chat.completions.create(
                model="deepseek-v4-1-flash-1214",
                messages=[{"role": "user", "content": "x"}],
            )
        )
        assert await asyncio.to_thread(entered.wait, 2)
        ac.cancel()
        await asyncio.sleep(0.05)
        assert not task.done() and not sdk.requests[-1].cancel_token.is_cancelled
        ach.cancel()
        with pytest.raises(openai.APIConnectionError):
            await task
        assert sdk.requests[-1].cancel_token.is_cancelled

    asyncio.run(go())
