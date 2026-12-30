"""Sync and async HTTPX transport boundary, streaming, cancellation, timeout, and error mapping tests."""

from __future__ import annotations

import asyncio
import json
import threading
import time

import httpx
import pytest
from fakes.fake_maple_sdk import MapleError, MapleResponse
from fixtures.support import (
    BASE_URL,
    DEFAULT_MODEL,
    KEY,
    MODELS_URL,
    GatedMapleResponse,
    chat_completion_payload,
    listing,
    sse_chat_chunk,
)

from maple_provider.client import MapleAsyncOpenAI, MapleOpenAI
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


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://enclave.trymaple.ai/v1/models",
        "https://sub.maple.invalid/v1/models",
        "https://maple.invalid.evil.test/v1/models",
        "http://maple.invalid/v1/models",
    ],
)
def test_sync_and_async_reject_non_sentinel_host_or_scheme(sdk, bad_url: str):
    transport = HermesMapleTransport()
    req = httpx.Request("GET", bad_url, headers={"Authorization": f"Bearer {KEY}"})
    with pytest.raises(MapleConfigError) as exc_info:
        transport.handle_request(req)
    assert exc_info.value.maple_kind == "Config"
    assert exc_info.value.post_delta is False
    assert sdk.requests == []

    async_transport = AsyncHermesMapleTransport()

    async def _run() -> None:
        with pytest.raises(MapleConfigError) as aexc:
            await async_transport.handle_async_request(req)
        assert aexc.value.maple_kind == "Config"

    asyncio.run(_run())
    assert sdk.requests == []


def test_allowed_routes_and_maple_models_rewrite(sdk):
    transport = HermesMapleTransport()
    sdk.enqueue(listing())
    sdk.enqueue(listing())
    sdk.enqueue_json(chat_completion_payload("hello"))
    sdk.enqueue_json({"object": "list", "data": [{"embedding": [0.1], "index": 0}]})

    with httpx.Client(transport=transport) as client:
        r_models = client.get(
            f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
        )
        r_rewrite = client.get(MODELS_URL, headers={"Authorization": f"Bearer {KEY}"})
        r_chat = client.post(
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}", "X-Logical": "kept"},
            json={
                "model": DEFAULT_MODEL,
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        r_embed = client.post(
            f"{BASE_URL}/embeddings",
            headers={"Authorization": f"Bearer {KEY}"},
            json={"model": "embed-1", "input": "abc"},
        )

    assert [r.status_code for r in (r_models, r_rewrite, r_chat, r_embed)] == [
        200,
        200,
        200,
        200,
    ]
    assert [(req.method, req.path) for req in sdk.requests] == [
        ("GET", "/v1/models"),
        ("GET", "/v1/models"),
        ("POST", "/v1/chat/completions"),
        ("POST", "/v1/embeddings"),
    ]
    assert json.loads(sdk.requests[2].body.decode("utf-8"))["model"] == DEFAULT_MODEL
    assert sdk.requests[2].header("x-logical") == "kept"


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("GET", "https://maple.invalid/v1/files"),
        ("POST", "https://maple.invalid/v1/responses"),
        ("DELETE", "https://maple.invalid/v1/models"),
        ("GET", "https://maple.invalid/v1/chat/completions"),
        ("GET", "https://maple.invalid/v1/models?redirect=https://evil.test"),
    ],
)
def test_unknown_paths_and_absolute_query_rejected_as_config(
    sdk, method: str, url: str
):
    transport = HermesMapleTransport()
    req = httpx.Request(method, url, headers={"Authorization": f"Bearer {KEY}"})
    with pytest.raises(MapleConfigError) as exc_info:
        transport.handle_request(req)
    assert exc_info.value.maple_kind == "Config"
    assert sdk.requests == []


def test_strips_authorization_host_hop_headers_and_forwards_api_key(sdk):
    transport = HermesMapleTransport()
    sdk.enqueue(listing())

    req = httpx.Request(
        "GET",
        f"{BASE_URL}/models?limit=5",
        headers={
            "Authorization": f"Bearer {KEY}",
            "Host": "maple.invalid",
            "Connection": "keep-alive",
            "Keep-Alive": "timeout=5",
            "Accept": "application/json",
            "X-Maple-Trace": "trace-42",
        },
    )
    resp = transport.handle_request(req)
    resp.read()
    assert resp.status_code == 200
    assert len(sdk.requests) == 1

    recorded = sdk.requests[0]
    assert recorded.path == "/v1/models?limit=5"
    assert recorded.api_key == KEY
    header_names = {k.lower() for k, _v in recorded.headers}
    assert "authorization" not in header_names
    assert "host" not in header_names
    assert "connection" not in header_names
    assert "keep-alive" not in header_names
    assert recorded.header("x-maple-trace") == "trace-42"
    assert recorded.header("accept") == "application/json"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer   "},
    ],
)
def test_missing_or_malformed_bearer_returns_local_401_without_sdk_call(
    sdk, headers: dict[str, str]
):
    req = httpx.Request("GET", f"{BASE_URL}/models", headers=headers)

    sync_resp = HermesMapleTransport().handle_request(req)
    assert sync_resp.status_code == 401
    assert sync_resp.json()["error"]["code"] == "missing_api_key"
    assert sdk.requests == []

    async def _run() -> httpx.Response:
        return await AsyncHermesMapleTransport().handle_async_request(req)

    async_resp = asyncio.run(_run())
    assert async_resp.status_code == 401
    assert async_resp.json()["error"]["code"] == "missing_api_key"
    assert sdk.requests == []


def test_maple_openai_blank_api_key_gets_local_401(sdk):
    import openai

    client = MapleOpenAI(api_key="", base_url=BASE_URL)
    with pytest.raises(openai.AuthenticationError) as exc_info:
        client.models.list()
    assert exc_info.value.status_code == 401
    assert sdk.requests == []


def test_repeated_headers_status_and_error_body_passthrough(sdk):
    payload = {"error": {"code": "usage_limit_reached", "message": "quota exceeded"}}
    sdk.enqueue(
        MapleResponse(
            status=403,
            headers=[
                ("content-type", "application/json"),
                ("x-opensecret-error-contract", "1"),
                ("x-opensecret-warning", "first"),
                ("x-opensecret-warning", "second"),
            ],
            chunks=[json.dumps(payload).encode("utf-8")],
        )
    )

    transport = HermesMapleTransport()
    with httpx.Client(transport=transport) as client:
        resp = client.post(
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            json={"model": DEFAULT_MODEL, "messages": []},
        )

    assert resp.status_code == 403
    assert resp.json() == payload
    assert resp.headers.get("x-opensecret-error-contract") == "1"
    assert resp.headers.get_list("x-opensecret-warning") == ["first", "second"]


def test_sync_incremental_sse_yields_chunk1_before_chunk2_unblocked(sdk):
    gate = threading.Event()
    chunk1 = sse_chat_chunk("hello ", role="assistant")
    chunk2 = sse_chat_chunk("world", finish_reason="stop")
    done = b"data: [DONE]\n\n"
    sdk.enqueue(GatedMapleResponse([chunk1, chunk2, done], gate=gate))

    transport = HermesMapleTransport()
    with httpx.Client(transport=transport) as client:
        with client.stream(
            "POST",
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            json={"model": DEFAULT_MODEL, "stream": True, "messages": []},
        ) as resp:
            assert resp.status_code == 200
            it = resp.iter_bytes()
            first = next(it)
            assert first == chunk1
            assert not gate.is_set()

            gate.set()
            rest = list(it)
            assert rest == [chunk2, done]


def test_async_incremental_sse_uses_worker_thread_and_clean_pep479_eof(sdk):
    gate = threading.Event()
    chunk1 = sse_chat_chunk("alpha ", role="assistant")
    chunk2 = sse_chat_chunk("beta", finish_reason="stop")
    done = b"data: [DONE]\n\n"
    gated = GatedMapleResponse([chunk1, chunk2, done], gate=gate)
    sdk.enqueue(gated)

    async def _run() -> None:
        loop_tid = threading.get_ident()
        async_transport = AsyncHermesMapleTransport()
        async with httpx.AsyncClient(transport=async_transport) as client:
            async with client.stream(
                "POST",
                f"{BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {KEY}"},
                json={"model": DEFAULT_MODEL, "stream": True, "messages": []},
            ) as resp:
                assert resp.status_code == 200
                ait = resp.aiter_bytes()
                first = await anext(ait)
                assert first == chunk1
                assert not gate.is_set()

                # Prove event loop stays responsive while chunk 2 is blocked on worker thread.
                tick_ran = False

                async def _ticker() -> None:
                    nonlocal tick_ran
                    await asyncio.sleep(0.02)
                    tick_ran = True
                    gate.set()

                ticker = asyncio.create_task(_ticker())
                remaining = [chunk async for chunk in ait]
                await ticker

                assert tick_ran is True
                assert remaining == [chunk2, done]

        assert gated.iter_thread_ids
        assert all(tid != loop_tid for tid in gated.iter_thread_ids)

    asyncio.run(_run())


def test_preheader_cancel_unblocks_sync_request(sdk):
    entered = threading.Event()
    captured_token: list[object] = []

    def _blocking_request(req):
        captured_token.append(req.cancel_token)
        entered.set()
        assert req.cancel_token.wait(timeout=5.0), "cancel token was never signalled"
        raise MapleError("Cancelled", "cancelled pre-headers")

    sdk.enqueue(_blocking_request)
    transport = HermesMapleTransport()
    outcome: dict[str, BaseException] = {}

    def _worker() -> None:
        try:
            transport.handle_request(
                httpx.Request(
                    "GET",
                    f"{BASE_URL}/models",
                    headers={"Authorization": f"Bearer {KEY}"},
                )
            )
        except BaseException as exc:
            outcome["exc"] = exc

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    assert entered.wait(timeout=2.0)

    t0 = time.monotonic()
    transport.cancel_active()
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert (time.monotonic() - t0) < 1.5

    exc = outcome.get("exc")
    assert isinstance(exc, MapleCancelledError)
    assert exc.maple_kind == "Cancelled"
    assert exc.post_delta is False
    assert captured_token and captured_token[0].is_cancelled is True


def test_preheader_cancel_unblocks_async_request(sdk):
    entered = threading.Event()
    captured_token: list[object] = []

    def _blocking_request(req):
        captured_token.append(req.cancel_token)
        entered.set()
        assert req.cancel_token.wait(timeout=5.0), "cancel token was never signalled"
        raise MapleError("Cancelled", "cancelled async pre-headers")

    sdk.enqueue(_blocking_request)

    async def _run() -> MapleCancelledError:
        atransport = AsyncHermesMapleTransport()
        req = httpx.Request(
            "GET", f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
        )

        async def _cancel_once_entered() -> None:
            await asyncio.to_thread(entered.wait, 2.0)
            atransport.cancel_active()

        canceller = asyncio.create_task(_cancel_once_entered())
        with pytest.raises(MapleCancelledError) as exc_info:
            await atransport.handle_async_request(req)
        await canceller
        return exc_info.value

    err = asyncio.run(_run())
    assert err.maple_kind == "Cancelled"
    assert err.post_delta is False
    assert captured_token and captured_token[0].is_cancelled is True


def test_preheader_cancel_race_closes_late_response(sdk):
    entered = threading.Event()
    late_resp = listing()

    def _late_return(req):
        entered.set()
        assert req.cancel_token.wait(timeout=5.0)
        return late_resp

    sdk.enqueue(_late_return)
    transport = HermesMapleTransport()
    outcome: dict[str, BaseException] = {}

    def _worker() -> None:
        try:
            transport.handle_request(
                httpx.Request(
                    "GET",
                    f"{BASE_URL}/models",
                    headers={"Authorization": f"Bearer {KEY}"},
                )
            )
        except BaseException as exc:
            outcome["exc"] = exc

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    assert entered.wait(timeout=2.0)
    transport.cancel_active()
    t.join(timeout=2.0)

    exc = outcome.get("exc")
    assert isinstance(exc, MapleCancelledError)
    assert exc.post_delta is False
    assert late_resp.closed_count >= 1


def test_midstream_cancel_sync_and_async_sets_post_delta(sdk):
    # Sync mid-stream cancel
    gate = threading.Event()
    chunk1 = sse_chat_chunk("part1", role="assistant")
    chunk2 = sse_chat_chunk("part2", finish_reason="stop")
    gated_sync = GatedMapleResponse([chunk1, chunk2], gate=gate)
    sdk.enqueue(gated_sync)

    transport = HermesMapleTransport()
    with httpx.Client(transport=transport) as client:
        with client.stream(
            "POST",
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            json={"model": DEFAULT_MODEL, "stream": True, "messages": []},
        ) as resp:
            it = resp.iter_bytes()
            assert next(it) == chunk1

            canceller = threading.Thread(
                target=lambda: (
                    gated_sync.gate_entered.wait(timeout=2.0),
                    transport.cancel_active(),
                ),
                daemon=True,
            )
            canceller.start()
            with pytest.raises(MapleCancelledError) as exc_info:
                next(it)
            canceller.join(timeout=2.0)

    assert exc_info.value.maple_kind == "Cancelled"
    assert exc_info.value.post_delta is True
    assert gated_sync.closed_count >= 1

    # Async mid-stream cancel
    async_gate = threading.Event()
    gated_async = GatedMapleResponse([chunk1, chunk2], gate=async_gate)
    sdk.enqueue(gated_async)

    async def _run_async() -> MapleCancelledError:
        atransport = AsyncHermesMapleTransport()
        async with httpx.AsyncClient(transport=atransport) as aclient:
            async with aclient.stream(
                "POST",
                f"{BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {KEY}"},
                json={"model": DEFAULT_MODEL, "stream": True, "messages": []},
            ) as resp:
                ait = resp.aiter_bytes()
                assert await anext(ait) == chunk1

                async def _cancel_soon() -> None:
                    await asyncio.to_thread(gated_async.gate_entered.wait, 2.0)
                    atransport.cancel_active()

                task = asyncio.create_task(_cancel_soon())
                with pytest.raises(MapleCancelledError) as aexc:
                    await anext(ait)
                await task
                return aexc.value

    aerr = asyncio.run(_run_async())
    assert aerr.maple_kind == "Cancelled"
    assert aerr.post_delta is True
    assert gated_async.closed_count >= 1


def test_timeout_extensions_forwarded_sync_and_async(sdk):
    transport = HermesMapleTransport()
    for _ in range(3):
        sdk.enqueue(listing())

    # Default timeouts (300s / 360s)
    r1 = transport.handle_request(
        httpx.Request(
            "GET", f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
        )
    )
    r1.read()

    # Read + connect timeout extension -> read governs both request and stream-idle
    r2 = transport.handle_request(
        httpx.Request(
            "GET",
            f"{BASE_URL}/models",
            headers={"Authorization": f"Bearer {KEY}"},
            extensions={"timeout": {"connect": 4.0, "read": 12.5}},
        )
    )
    r2.read()

    # Connect-only timeout extension -> connect governs request_timeout_s, idle stays default 360.0
    r3 = transport.handle_request(
        httpx.Request(
            "GET",
            f"{BASE_URL}/models",
            headers={"Authorization": f"Bearer {KEY}"},
            extensions={"timeout": {"connect": 6.0, "read": None}},
        )
    )
    r3.read()

    assert (
        sdk.requests[0].request_timeout_s,
        sdk.requests[0].stream_idle_timeout_s,
    ) == (300.0, 360.0)
    assert (
        sdk.requests[1].request_timeout_s,
        sdk.requests[1].stream_idle_timeout_s,
    ) == (12.5, 12.5)
    assert (
        sdk.requests[2].request_timeout_s,
        sdk.requests[2].stream_idle_timeout_s,
    ) == (6.0, 360.0)

    # Async timeout extension forwarding
    sdk.enqueue(listing())

    async def _run() -> None:
        atransport = AsyncHermesMapleTransport()
        async with httpx.AsyncClient(
            transport=atransport, timeout=httpx.Timeout(9.5)
        ) as aclient:
            resp = await aclient.get(
                f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
            )
            assert resp.status_code == 200

    asyncio.run(_run())
    assert (
        sdk.requests[3].request_timeout_s,
        sdk.requests[3].stream_idle_timeout_s,
    ) == (9.5, 9.5)


@pytest.mark.parametrize(
    ("kind", "expected_cls", "expected_httpx_base"),
    [
        ("Config", MapleConfigError, httpx.TransportError),
        ("Attestation", MapleAttestationError, httpx.TransportError),
        ("Protocol", MapleProtocolError, httpx.RemoteProtocolError),
        ("Timeout", MapleTimeoutError, httpx.ReadTimeout),
        ("Network", MapleNetworkError, httpx.ConnectError),
        ("Cancelled", MapleCancelledError, httpx.ReadError),
    ],
)
def test_maple_error_kinds_map_to_typed_transport_errors_pre_delta(
    sdk,
    kind: str,
    expected_cls: type[httpx.TransportError],
    expected_httpx_base: type[httpx.TransportError],
):
    sdk.enqueue_error(kind, f"simulated {kind} failure")
    transport = HermesMapleTransport()
    req = httpx.Request(
        "GET", f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
    )

    with pytest.raises(expected_cls) as exc_info:
        transport.handle_request(req)

    err = exc_info.value
    assert isinstance(err, expected_httpx_base)
    assert err.maple_kind == kind
    assert err.post_delta is False


def test_sse_comment_keepalive_keeps_post_delta_false_while_data_sets_post_delta_true(
    sdk,
):
    # Only an SSE comment before a Protocol failure -> post_delta stays False
    sdk.enqueue(
        MapleResponse(
            status=200,
            headers=[("content-type", "text/event-stream")],
            chunks=[
                b": ping\n\n",
                MapleError("Protocol", "dropped before first delta"),
            ],
        )
    )
    # Meaningful SSE data followed by truncated-stream Protocol failure -> post_delta is True
    sdk.enqueue(
        MapleResponse(
            status=200,
            headers=[("content-type", "text/event-stream")],
            chunks=[
                sse_chat_chunk("partial", role="assistant"),
                MapleError("Protocol", "missing terminal finality: truncated response"),
            ],
        )
    )

    transport = HermesMapleTransport()
    with httpx.Client(transport=transport) as client:
        with pytest.raises(MapleProtocolError) as pre_err:
            with client.stream(
                "POST",
                f"{BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {KEY}"},
                json={"model": DEFAULT_MODEL, "stream": True, "messages": []},
            ) as resp:
                list(resp.iter_bytes())
        assert pre_err.value.maple_kind == "Protocol"
        assert pre_err.value.post_delta is False

        with pytest.raises(MapleProtocolError) as post_err:
            with client.stream(
                "POST",
                f"{BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {KEY}"},
                json={"model": DEFAULT_MODEL, "stream": True, "messages": []},
            ) as resp:
                list(resp.iter_bytes())
        assert post_err.value.maple_kind == "Protocol"
        assert post_err.value.post_delta is True


def test_maple_openai_and_async_openai_roundtrip_over_transport(sdk):
    sdk.enqueue_json(chat_completion_payload("sync reply"))
    sync_client = MapleOpenAI(api_key=KEY, base_url=BASE_URL)
    sync_resp = sync_client.chat.completions.create(
        model=DEFAULT_MODEL,
        messages=[{"role": "user", "content": "hi"}],
    )
    assert sync_resp.choices[0].message.content == "sync reply"

    sdk.enqueue_json(chat_completion_payload("async reply"))

    async def _run_async() -> str:
        async_client = MapleAsyncOpenAI(api_key=KEY, base_url=BASE_URL)
        resp = await async_client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hi async"}],
        )
        return resp.choices[0].message.content or ""

    assert asyncio.run(_run_async()) == "async reply"
    assert [r.path for r in sdk.requests] == [
        "/v1/chat/completions",
        "/v1/chat/completions",
    ]


def test_sse_done_waits_for_sdk_finality_rt2(sdk):
    # Normal EOF after DONE still delivers DONE.
    sdk.enqueue(
        MapleResponse(
            200,
            [("content-type", "text/event-stream")],
            [sse_chat_chunk("hi"), b"data: [DONE]\n\n"],
        )
    )
    r = HermesMapleTransport().handle_request(
        httpx.Request(
            "POST",
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            content=b"{}",
        )
    )
    assert b"[DONE]" in b"".join(r.iter_bytes())
    # Finality failure AFTER [DONE] must surface before DONE is handed to OpenAI.
    sdk.enqueue(
        MapleResponse(
            200,
            [("content-type", "text/event-stream")],
            [
                sse_chat_chunk("hi"),
                b"data: [DONE]\n\n",
                MapleError("Protocol", "missing finality"),
            ],
        )
    )
    r2 = HermesMapleTransport().handle_request(
        httpx.Request(
            "POST",
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            content=b"{}",
        )
    )
    with pytest.raises(MapleProtocolError) as exc:
        list(r2.iter_bytes())
    assert exc.value.maple_kind == "Protocol" and exc.value.post_delta is True


def test_transport_preserves_utf8_response_headers(sdk):
    sdk.enqueue(
        MapleResponse(
            status=200,
            headers=[("content-type", "application/json"), ("x-note", "café")],
            chunks=[b"{}"],
        )
    )
    with httpx.Client(transport=HermesMapleTransport()) as client:
        response = client.get(
            f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
        )
    assert response.status_code == 200
    assert response.headers["x-note"] == "café"


def test_sync_pre_header_keyboard_interrupt_unregisters_request(sdk):
    sdk.enqueue(KeyboardInterrupt())
    transport = HermesMapleTransport()
    request = httpx.Request(
        "GET", f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
    )
    with pytest.raises(KeyboardInterrupt):
        transport.handle_request(request)
    assert transport._tracker._active == {}


def test_async_pre_header_cancelled_error_unregisters_request(sdk):
    sdk.enqueue(asyncio.CancelledError())
    transport = AsyncHermesMapleTransport()
    request = httpx.Request(
        "GET", f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
    )

    async def _run() -> None:
        with pytest.raises(asyncio.CancelledError):
            await transport.handle_async_request(request)

    asyncio.run(_run())
    assert transport._tracker._active == {}


def test_async_task_cancel_preheader_cancels_token_unregisters_and_closes_late_response(
    sdk,
):
    entered = threading.Event()
    release_late = threading.Event()
    worker_returned = threading.Event()
    captured_token: list[object] = []
    late_resp = listing()

    def _blocking_late_response(req):
        captured_token.append(req.cancel_token)
        entered.set()
        assert req.cancel_token.wait(timeout=5.0), "cancel token was never signalled"
        assert release_late.wait(timeout=5.0), "late-response gate was never released"
        worker_returned.set()
        return late_resp

    sdk.enqueue(_blocking_late_response)
    transport = AsyncHermesMapleTransport()
    request = httpx.Request(
        "GET", f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
    )

    async def _run() -> None:
        task = asyncio.create_task(transport.handle_async_request(request))
        assert await asyncio.to_thread(entered.wait, 2.0)

        t0 = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0, f"task cancellation stalled ({elapsed:.2f}s)"

        assert captured_token and captured_token[0].is_cancelled is True
        assert transport._tracker._active == {}

        # Release the worker so it returns late_resp after task cancellation;
        # the done callback must cancel and close late_resp instead of leaking it.
        release_late.set()
        assert await asyncio.to_thread(worker_returned.wait, 2.0)
        deadline = time.monotonic() + 2.0
        while late_resp.closed_count == 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)

    asyncio.run(_run())
    assert late_resp._cancelled is True
    assert late_resp.closed_count >= 1
    assert transport._tracker._active == {}


def test_async_preheader_normal_maple_error_maps_and_unregisters(sdk):
    sdk.enqueue_error("Attestation", "async enclave attestation failed")
    transport = AsyncHermesMapleTransport()
    request = httpx.Request(
        "GET", f"{BASE_URL}/models", headers={"Authorization": f"Bearer {KEY}"}
    )

    async def _run() -> MapleAttestationError:
        with pytest.raises(MapleAttestationError) as exc_info:
            await transport.handle_async_request(request)
        return exc_info.value

    err = asyncio.run(_run())
    assert err.maple_kind == "Attestation"
    assert err.post_delta is False
    assert transport._tracker._active == {}


@pytest.mark.parametrize(
    "done_parts",
    [
        [b"data: [DO", b"NE]\n\n"],
        [b"data:[D", b"ONE]\n\n"],
        [b"da", b"ta: ", b"[D", b"ONE]", b"\n\n"],
    ],
)
def test_sse_split_done_with_protocol_error_raises_sync_and_async(
    sdk, done_parts: list[bytes]
):
    delta = sse_chat_chunk("hi", role="assistant")
    chunks = [delta, *done_parts, MapleError("Protocol", "missing finality")]

    # Sync raw transport
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sync_resp = HermesMapleTransport().handle_request(
        httpx.Request(
            "POST",
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            content=b"{}",
        )
    )
    sync_seen: list[bytes] = []
    with pytest.raises(MapleProtocolError) as sync_exc:
        for part in sync_resp.iter_bytes():
            sync_seen.append(part)
    assert sync_exc.value.maple_kind == "Protocol"
    assert sync_exc.value.post_delta is True
    assert b"[DONE]" not in b"".join(sync_seen)

    # Sync OpenAI stream consumer must also fail rather than treating [DONE] as success.
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sync_client = MapleOpenAI(api_key=KEY, base_url=BASE_URL)
    with pytest.raises(MapleProtocolError) as sync_oa_exc:
        with sync_client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hi"}],
            stream=True,
        ) as stream:
            list(stream)
    assert sync_oa_exc.value.maple_kind == "Protocol"
    assert sync_oa_exc.value.post_delta is True

    # Async raw transport + Async OpenAI stream consumer
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )

    async def _run_async() -> None:
        async_resp = await AsyncHermesMapleTransport().handle_async_request(
            httpx.Request(
                "POST",
                f"{BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {KEY}"},
                content=b"{}",
            )
        )
        async_seen: list[bytes] = []
        with pytest.raises(MapleProtocolError) as async_exc:
            async for part in async_resp.aiter_bytes():
                async_seen.append(part)
        assert async_exc.value.maple_kind == "Protocol"
        assert async_exc.value.post_delta is True
        assert b"[DONE]" not in b"".join(async_seen)

        async_client = MapleAsyncOpenAI(api_key=KEY, base_url=BASE_URL)
        try:
            with pytest.raises(MapleProtocolError) as async_oa_exc:
                async_stream = await async_client.chat.completions.create(
                    model=DEFAULT_MODEL,
                    messages=[{"role": "user", "content": "hi"}],
                    stream=True,
                )
                async with async_stream:
                    async for _chunk in async_stream:
                        pass
            assert async_oa_exc.value.maple_kind == "Protocol"
            assert async_oa_exc.value.post_delta is True
        finally:
            await async_client.close()

    asyncio.run(_run_async())


def test_sse_done_followed_by_comment_and_extra_chunk_raises_on_protocol_error_sync_and_async(
    sdk,
):
    delta = sse_chat_chunk("hi", role="assistant")
    chunks = [
        delta,
        b"data: [DONE]\n\n",
        b": keepalive comment\n\n",
        b": extra trailing chunk\n\n",
        MapleError("Protocol", "missing finality after comment"),
    ]

    # Sync raw transport + OpenAI consumer
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sync_resp = HermesMapleTransport().handle_request(
        httpx.Request(
            "POST",
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            content=b"{}",
        )
    )
    sync_seen: list[bytes] = []
    with pytest.raises(MapleProtocolError) as sync_exc:
        for part in sync_resp.iter_bytes():
            sync_seen.append(part)
    assert sync_exc.value.maple_kind == "Protocol"
    assert sync_exc.value.post_delta is True
    assert b"[DONE]" not in b"".join(sync_seen)

    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sync_client = MapleOpenAI(api_key=KEY, base_url=BASE_URL)
    with pytest.raises(MapleProtocolError) as sync_oa_exc:
        with sync_client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hi"}],
            stream=True,
        ) as stream:
            list(stream)
    assert sync_oa_exc.value.maple_kind == "Protocol"
    assert sync_oa_exc.value.post_delta is True

    # Async raw transport + Async OpenAI consumer
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )

    async def _run_async() -> None:
        async_resp = await AsyncHermesMapleTransport().handle_async_request(
            httpx.Request(
                "POST",
                f"{BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {KEY}"},
                content=b"{}",
            )
        )
        async_seen: list[bytes] = []
        with pytest.raises(MapleProtocolError) as async_exc:
            async for part in async_resp.aiter_bytes():
                async_seen.append(part)
        assert async_exc.value.maple_kind == "Protocol"
        assert async_exc.value.post_delta is True
        assert b"[DONE]" not in b"".join(async_seen)

        async_client = MapleAsyncOpenAI(api_key=KEY, base_url=BASE_URL)
        try:
            with pytest.raises(MapleProtocolError) as async_oa_exc:
                async_stream = await async_client.chat.completions.create(
                    model=DEFAULT_MODEL,
                    messages=[{"role": "user", "content": "hi"}],
                    stream=True,
                )
                async with async_stream:
                    async for _chunk in async_stream:
                        pass
            assert async_oa_exc.value.maple_kind == "Protocol"
            assert async_oa_exc.value.post_delta is True
        finally:
            await async_client.close()

    asyncio.run(_run_async())


def test_sse_split_done_normal_eof_emits_done_and_preserves_content_sync_and_async(sdk):
    delta = sse_chat_chunk("ok [DONE] text", role="assistant", finish_reason="stop")
    chunks = [delta, b"data: [DO", b"NE]\n\n", b": trailing\n\n"]
    expected_bytes = b"".join(chunks)

    # Sync raw transport
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sync_resp = HermesMapleTransport().handle_request(
        httpx.Request(
            "POST",
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            content=b"{}",
        )
    )
    sync_body = b"".join(sync_resp.iter_bytes())
    assert sync_body == expected_bytes
    assert b"data: [DONE]\n\n" in sync_body

    # Sync OpenAI stream consumer
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sync_client = MapleOpenAI(api_key=KEY, base_url=BASE_URL)
    with sync_client.chat.completions.create(
        model=DEFAULT_MODEL,
        messages=[{"role": "user", "content": "hi"}],
        stream=True,
    ) as stream:
        sync_text = "".join(
            c.choices[0].delta.content
            for c in stream
            if c.choices and c.choices[0].delta.content
        )
    assert sync_text == "ok [DONE] text"

    # Async raw transport + Async OpenAI stream consumer
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )
    sdk.enqueue(
        MapleResponse(200, [("content-type", "text/event-stream")], chunks)
    )

    async def _run_async() -> tuple[bytes, str]:
        async_resp = await AsyncHermesMapleTransport().handle_async_request(
            httpx.Request(
                "POST",
                f"{BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {KEY}"},
                content=b"{}",
            )
        )
        body = b"".join([part async for part in async_resp.aiter_bytes()])

        async_client = MapleAsyncOpenAI(api_key=KEY, base_url=BASE_URL)
        try:
            async_stream = await async_client.chat.completions.create(
                model=DEFAULT_MODEL,
                messages=[{"role": "user", "content": "hi"}],
                stream=True,
            )
            async with async_stream:
                parts = [
                    c.choices[0].delta.content
                    async for c in async_stream
                    if c.choices and c.choices[0].delta.content
                ]
            return body, "".join(parts)
        finally:
            await async_client.close()

    async_body, async_text = asyncio.run(_run_async())
    assert async_body == expected_bytes
    assert b"data: [DONE]\n\n" in async_body
    assert async_text == "ok [DONE] text"


def test_sse_literal_done_inside_delta_still_streams_incrementally(sdk):
    gate = threading.Event()
    chunk1 = sse_chat_chunk("mentions [DONE] mid-stream", role="assistant")
    chunk2 = sse_chat_chunk(" and continues", finish_reason="stop")
    done = b"data: [DONE]\n\n"
    sdk.enqueue(GatedMapleResponse([chunk1, chunk2, done], gate=gate))

    with httpx.Client(transport=HermesMapleTransport()) as client:
        with client.stream(
            "POST",
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {KEY}"},
            json={"model": DEFAULT_MODEL, "stream": True, "messages": []},
        ) as resp:
            it = resp.iter_bytes()
            assert next(it) == chunk1
            assert not gate.is_set()
            gate.set()
            assert list(it) == [chunk2, done]
