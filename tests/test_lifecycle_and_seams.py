import asyncio

import fake_maple_sdk as f
import pytest
from agent.auxiliary_client import _to_async_client
from fixtures.support import BASE_URL, KEY, listing, sse_events
from openai import AuthenticationError

from maple_provider import sessions
from maple_provider.client import MapleAsyncOpenAI, MapleOpenAI
from maple_provider.transport import AsyncHermesMapleTransport, HermesMapleTransport


def _consume(c, content="ok"):
    sdk_calls = f.MapleClient.instances[-1]
    sdk_calls.enqueue_sse(sse_events(content))
    st = c.chat.completions.create(
        model="deepseek-v4-1-flash-1214",
        messages=[{"role": "user", "content": "x"}],
        stream=True,
    )
    return "".join(ch.choices[0].delta.content or "" for ch in st if ch.choices)


def test_lazy_client_and_hermes_async_factory(profile, sdk):
    before = len(f.MapleClient.instances)
    c = profile.create_client(api_key=KEY)
    assert isinstance(c, MapleOpenAI) and str(c.base_url).startswith(
        "https://maple.invalid/v1"
    )
    assert (
        len(f.MapleClient.instances) == before and sdk.requests == []
    )  # lazy: built, no session/request
    assert c.HERMES_SKIP_TRANSPORT_WRAP is True
    assert c.max_retries == 0
    ac, model = _to_async_client(c, "deepseek-v4-1-flash-1214")
    assert model == "deepseek-v4-1-flash-1214"
    assert isinstance(ac, MapleAsyncOpenAI) and isinstance(
        ac._client._transport, AsyncHermesMapleTransport
    )
    assert ac._real_client is c
    assert c.HERMES_ASYNC_CLIENT(c)._client._transport is not None
    assert "cancel" in dir(type(c))


def test_sync_async_stream_and_with_options(profile, sdk):
    c = profile.create_client(api_key=KEY)
    assert _consume(c, "sync") == "sync"
    for kwargs in (
        {"max_retries": 0},
        {"timeout": 7.0},
        {"default_headers": {"x-aux": "yes"}},
    ):
        sub = c.with_options(**kwargs)
        assert sub._client._transport is c._client._transport
        assert _consume(sub, "x") == "x"
        req = sdk.requests[-1]
        if "timeout" in kwargs:
            assert req.request_timeout_s == 7.0 and req.stream_idle_timeout_s == 7.0
        else:
            assert req.request_timeout_s == 300.0 and req.stream_idle_timeout_s == 360.0
        if "default_headers" in kwargs:
            assert req.header("x-aux") == "yes"
        assert "cancel" in dir(type(sub))

    async def go():
        ac = c.HERMES_ASYNC_CLIENT(c)
        sdk.enqueue_sse(sse_events("async"))
        st = await ac.chat.completions.create(
            model="deepseek-v4-1-flash-1214",
            messages=[{"role": "user", "content": "x"}],
            stream=True,
        )
        out = ""
        async for ch in st:
            if ch.choices:
                out += ch.choices[0].delta.content or ""
        assert out == "async"

    asyncio.run(go())


def test_close_child_keeps_shared_sdk(profile, sdk):
    c = profile.create_client(api_key=KEY)
    sub = c.with_options(timeout=7)
    assert _consume(sub) == "ok"
    sub.close()
    assert sessions.get_client() is sdk
    assert _consume(c) == "ok"
    c.close()
    assert sessions.get_client() is sdk


def test_cancel_only_this_client_transport(profile, sdk):
    # two clients create independent transports; cancelling c1 doesn't cancel c2's token
    c1 = profile.create_client(api_key=KEY)
    t2 = HermesMapleTransport()
    c2 = MapleOpenAI(api_key=KEY, base_url=BASE_URL, _maple_transport=t2)
    started = []
    import threading

    ev = threading.Event()

    def slow(req):
        started.append(req)
        ev.set()
        assert req.cancel_token.wait(3)
        return f.sse_response(sse_events("late"))

    sdk.enqueue(slow)
    sdk.enqueue_sse(sse_events("two"))
    import contextlib

    def run1():
        with contextlib.suppress(Exception):
            c1.chat.completions.create(
                model="m", messages=[{"role": "user", "content": "x"}]
            )

    th = threading.Thread(target=run1)
    th.start()
    assert ev.wait(2)
    c2.cancel()  # different transport -> must not cancel c1
    assert not started[0].cancel_token.is_cancelled
    c1.cancel()
    th.join(3)
    assert started[0].cancel_token.is_cancelled


def test_openai_key_not_used_when_blank(profile, sdk, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "maple-test-wrong-key")
    monkeypatch.delenv("MAPLE_HERMES_API_KEY", raising=False)
    c = profile.create_client(api_key="")
    # explicit blank key should stay local (401), not pick OPENAI_API_KEY
    sdk.enqueue_json(listing())
    with pytest.raises(AuthenticationError):
        c.models.list()
    # OpenAI SDK raises AuthenticationError on 401; verify no sdk request happened
    assert sdk.requests == []
