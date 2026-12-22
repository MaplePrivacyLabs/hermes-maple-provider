import asyncio
import threading

import fake_maple_sdk as f
import httpx
import pytest
from fixtures.support import KEY, listing, sse_events

from maple_provider.transport import (
    AsyncHermesMapleTransport,
    HermesMapleTransport,
    MapleAttestationError,
    MapleCancelledError,
    MapleConfigError,
    MapleNetworkError,
    MapleProtocolError,
    MapleTimeoutError,
)


def _req(
    url="https://maple.invalid/v1/chat/completions",
    *,
    method="POST",
    headers=None,
    body=b"{}",
    timeout=None,
):
    h = {"content-type": "application/json"}
    h.update(headers or {})
    req = httpx.Request(method, url, headers=h, content=body)
    if timeout is not None:
        req.extensions["timeout"] = timeout
    return req


class _GatedChunks(f.MapleResponse):
    def __init__(self, chunks, release, first_done):
        super().__init__(200, [("content-type", "text/event-stream")], [])
        self._list = chunks
        self._release = release
        self._first_done = first_done

    def iter_chunks(self):
        self._first_done.set()
        yield self._list[0]
        assert self._release.wait(3)
        yield from self._list[1:]


def test_rewrite_missing_auth_and_headers(sdk):
    sdk.enqueue_json(listing())
    t = HermesMapleTransport()
    r = t.handle_request(
        _req(
            "https://maple.invalid/maple/models",
            method="GET",
            headers={"Authorization": f"Bearer {KEY}", "x-custom": "v"},
            body=b"",
        )
    )
    assert r.status_code == 200
    call = sdk.requests[-1]
    assert (call.method, call.path, call.api_key) == ("GET", "/v1/models", KEY)
    assert call.header("x-custom") == "v"
    assert call.header("authorization") is None and call.header("host") is None
    # missing bearer is local 401, no SDK call
    r2 = t.handle_request(_req(headers={"Authorization": ""}))
    assert r2.status_code == 401 and "MAPLE_HERMES_API_KEY" in r2.text
    assert len(sdk.requests) == 1


def test_host_and_route_rejects(sdk):
    t = HermesMapleTransport()
    with pytest.raises(MapleConfigError) as e:
        t.handle_request(
            _req(
                "https://evil.test/v1/models",
                method="GET",
                headers={"Authorization": f"Bearer {KEY}"},
                body=b"",
            )
        )
    assert e.value.maple_kind == "Config"
    with pytest.raises(MapleConfigError):
        t.handle_request(
            _req(
                "https://maple.invalid/v1/responses",
                headers={"Authorization": f"Bearer {KEY}"},
            )
        )
    assert sdk.requests == []


def test_timeout_extensions_and_status_headers(sdk):
    sdk.enqueue(
        f.MapleResponse(
            429,
            [("x-a", "1"), ("x-a", "2"), ("content-type", "application/json")],
            [b"body"],
        )
    )
    t = HermesMapleTransport()
    r = t.handle_request(
        _req(headers={"Authorization": f"Bearer {KEY}"}, timeout={"read": 15.0})
    )
    assert r.status_code == 429 and r.read() == b"body"
    assert r.headers.get_list("x-a") == ["1", "2"]
    assert (
        sdk.requests[-1].request_timeout_s == 15.0
        and sdk.requests[-1].stream_idle_timeout_s == 15.0
    )
    sdk.enqueue_json(listing())
    t.handle_request(
        _req(
            "https://maple.invalid/v1/models",
            method="GET",
            headers={"Authorization": f"Bearer {KEY}"},
            body=b"",
            timeout={"connect": 9.0},
        )
    )
    assert (
        sdk.requests[-1].request_timeout_s == 9.0
        and sdk.requests[-1].stream_idle_timeout_s == 360.0
    )


@pytest.mark.parametrize(
    "kind,cls",
    [
        ("Attestation", MapleAttestationError),
        ("Protocol", MapleProtocolError),
        ("Timeout", MapleTimeoutError),
        ("Network", MapleNetworkError),
        ("Config", MapleConfigError),
    ],
)
def test_error_mapping(sdk, kind, cls):
    sdk.enqueue_error(kind)
    with pytest.raises(cls) as e:
        HermesMapleTransport().handle_request(
            _req(headers={"Authorization": f"Bearer {KEY}"})
        )
    assert e.value.maple_kind == kind
    assert isinstance(e.value, httpx.TransportError)


def test_incremental_sse_sync_and_cancel(sdk):
    release = threading.Event()
    first_done = threading.Event()
    chunks = sse_events("hi")
    sdk.enqueue(_GatedChunks(chunks, release, first_done))
    r = HermesMapleTransport().handle_request(
        _req(headers={"Authorization": f"Bearer {KEY}"})
    )
    it = r.iter_bytes()
    got = []
    th = threading.Thread(target=lambda: got.append(next(it)))
    th.start()
    assert first_done.wait(2)
    release.set()
    th.join(2)
    assert got and b"hi" in got[0] and b"[DONE]" in next(it)
    # midstream cancel: 32 chunks no gate -> consume one, cancel, next raises Cancelled
    sdk.enqueue(f.sse_response([b"one", b"two", b"three"]))
    t = HermesMapleTransport()
    r2 = t.handle_request(_req(headers={"Authorization": f"Bearer {KEY}"}))
    it2 = r2.iter_bytes()
    next(it2)
    t.cancel_active()
    with pytest.raises(MapleCancelledError) as e:
        next(it2)
    assert e.value.maple_kind == "Cancelled"


def test_preheader_cancel(sdk):
    entered = threading.Event()

    def slow(req):
        entered.set()
        assert req.cancel_token.wait(3)
        raise f.MapleError("Cancelled")

    sdk.enqueue(slow)
    t = HermesMapleTransport()
    err = []
    th = threading.Thread(target=lambda: _call_catch(t, err))
    th.start()
    assert entered.wait(2)
    t.cancel_active()
    th.join(3)
    assert err and isinstance(err[0], MapleCancelledError)


def _call_catch(t, err):
    try:
        t.handle_request(_req(headers={"Authorization": f"Bearer {KEY}"}))
    except Exception as exc:
        err.append(exc)


def test_async_stream_incremental(sdk):
    release = threading.Event()
    first_done = threading.Event()
    sdk.enqueue(_GatedChunks(sse_events("yo"), release, first_done))

    async def go():
        r = await AsyncHermesMapleTransport().handle_async_request(
            _req(headers={"Authorization": f"Bearer {KEY}"})
        )
        aiter = r.aiter_bytes()
        first = await asyncio.wait_for(anext(aiter), 3)
        assert b"yo" in first and first_done.is_set()
        release.set()
        rest = b""
        async for b in aiter:
            rest += b
        assert b"[DONE]" in rest

    asyncio.run(go())


def test_sse_done_waits_for_finality(sdk):
    good = f.MapleResponse(
        200, [("content-type", "text/event-stream")], [*sse_events("hi")]
    )
    sdk.enqueue(good)
    r = HermesMapleTransport().handle_request(
        _req(headers={"Authorization": f"Bearer {KEY}"})
    )
    assert b"[DONE]" in b"".join(r.iter_bytes())
    # SDK finality error after DONE must surface before DONE reaches OpenAI
    sdk.enqueue(
        f.MapleResponse(
            200,
            [("content-type", "text/event-stream")],
            [*sse_events("hi"), f.MapleError("Protocol", "missing finality")],
        )
    )
    r2 = HermesMapleTransport().handle_request(
        _req(headers={"Authorization": f"Bearer {KEY}"})
    )
    with pytest.raises(MapleProtocolError) as e:
        list(r2.iter_bytes())
    assert e.value.maple_kind == "Protocol" and e.value.post_delta is True
