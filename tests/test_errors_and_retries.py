"""R6 fail-closed error classification and multi-layer retry/fallback budget tests."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import openai
import pytest
from fakes.fake_maple_sdk import (
    MapleClient,
    MapleError,
    MapleResponse,
    json_response,
    sse_response,
)
from fixtures.support import (
    BASE_URL,
    DEFAULT_MODEL,
    KEY,
    chat_completion_payload,
    install_fake_sdk,
    sse_chat_chunk,
    sse_chat_events,
)

from maple_provider.transport import (
    MapleAttestationError,
    MapleCancelledError,
    MapleConfigError,
    MapleNetworkError,
    MapleProtocolError,
    MapleTimeoutError,
)


def _http_status_error(
    status_code: int,
    payload: dict | None = None,
    *,
    headers: list[tuple[str, str]] | None = None,
) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", f"{BASE_URL}/chat/completions")
    body = json.dumps(payload or {"error": {"message": f"http {status_code}"}}).encode(
        "utf-8"
    )
    resp = httpx.Response(
        status_code,
        headers=[("content-type", "application/json"), *(headers or [])],
        content=body,
        request=req,
    )
    return httpx.HTTPStatusError(f"HTTP {status_code}", request=req, response=resp)


@pytest.mark.parametrize(
    ("label", "exc", "expected_reason", "expected_retryable", "expected_compress"),
    [
        (
            "local_missing_key_401",
            _http_status_error(
                401,
                {
                    "error": {
                        "code": "missing_api_key",
                        "message": "Missing Maple API key",
                    }
                },
            ),
            "auth_permanent",
            False,
            False,
        ),
        (
            "config_unsupported_host",
            MapleConfigError("Refusing Maple request to foreign host"),
            "format_error",
            False,
            False,
        ),
        (
            "401_auth",
            _http_status_error(
                401,
                {"error": {"code": "invalid_api_key", "message": "Invalid API key"}},
            ),
            "auth_permanent",
            False,
            False,
        ),
        (
            "403_auth_email_verify",
            _http_status_error(
                403,
                {
                    "error": {
                        "code": "email_not_verified",
                        "message": "Email verification required",
                    }
                },
            ),
            "auth_permanent",
            False,
            False,
        ),
        (
            "403_plan_gate",
            _http_status_error(
                403,
                {
                    "error": {
                        "code": "model_not_available_on_plan",
                        "message": "Model requires a paid plan",
                    }
                },
            ),
            "model_entitlement",
            False,
            False,
        ),
        (
            "403_usage_limit",
            _http_status_error(
                403,
                {
                    "error": {
                        "code": "usage_limit_reached",
                        "message": "Usage limit reached",
                    }
                },
            ),
            "billing",
            False,
            False,
        ),
        (
            "403_free_tier_tokens",
            _http_status_error(
                403,
                {
                    "error": {
                        "code": "free_tier_token_limit_exceeded",
                        "message": "Token limit exceeded",
                    }
                },
            ),
            "billing",
            False,
            False,
        ),
        (
            "404_model_not_found",
            _http_status_error(
                404,
                {"error": {"code": "model_not_found", "message": "Model not found"}},
            ),
            "model_not_found",
            False,
            False,
        ),
        (
            "400_invalid_params",
            _http_status_error(
                400,
                {
                    "error": {
                        "code": "invalid_request",
                        "message": "Invalid temperature",
                    }
                },
            ),
            "format_error",
            False,
            False,
        ),
        (
            "400_reasoning_effort",
            _http_status_error(
                400,
                {
                    "error": {
                        "code": "invalid_reasoning_effort",
                        "message": "reasoning_effort unsupported",
                    }
                },
            ),
            "reasoning_configuration",
            False,
            False,
        ),
        (
            "413_payload_too_large",
            _http_status_error(
                413,
                {
                    "error": {
                        "code": "payload_too_large",
                        "message": "Request entity too large",
                    }
                },
            ),
            "payload_too_large",
            False,
            True,
        ),
        (
            "400_context_length_exceeded",
            _http_status_error(
                400,
                {
                    "error": {
                        "code": "context_length_exceeded",
                        "message": "Maximum context length exceeded",
                    }
                },
            ),
            "context_overflow",
            False,
            True,
        ),
        (
            "429_rate_limit",
            _http_status_error(
                429,
                {
                    "error": {
                        "code": "rate_limit_exceeded",
                        "message": "Too many requests",
                    }
                },
            ),
            "rate_limit",
            True,
            False,
        ),
        (
            "429_capacity",
            _http_status_error(
                429,
                {"error": {"code": "at_capacity", "message": "Model is at capacity"}},
            ),
            "overloaded",
            True,
            False,
        ),
        (
            "502_upstream",
            _http_status_error(
                502, {"error": {"message": "Bad gateway upstream provider error"}}
            ),
            "server_error",
            True,
            False,
        ),
        (
            "503_billing_unconfirmed",
            _http_status_error(
                503,
                {"error": {"message": "Unable to confirm billing status right now"}},
            ),
            "overloaded",
            True,
            False,
        ),
        (
            "504_timeout",
            _http_status_error(
                504, {"error": {"message": "Gateway handshake timeout"}}
            ),
            "timeout",
            True,
            False,
        ),
        (
            "attestation_policy_failure",
            MapleAttestationError(
                "Nitro PCR0 mismatch; SSL_CERT_VERIFY certificate chain rejected"
            ),
            "server_error",
            False,
            False,
        ),
        (
            "pre_delta_timeout",
            MapleTimeoutError("request deadline exceeded", post_delta=False),
            "timeout",
            True,
            False,
        ),
        (
            "pre_delta_network",
            MapleNetworkError("DNS lookup failed", post_delta=False),
            "timeout",
            True,
            False,
        ),
        (
            "pre_delta_protocol_malformed",
            MapleProtocolError("truncated stream missing finality", post_delta=False),
            "incomplete_response",
            False,
            False,
        ),
        (
            "pre_delta_protocol_session",
            MapleProtocolError("session decrypt failed", post_delta=False),
            "server_error",
            True,
            False,
        ),
        (
            "post_delta_protocol_sse_cut",
            MapleProtocolError("stream cut mid-SSE", post_delta=True),
            "incomplete_response",
            False,
            False,
        ),
        (
            "post_delta_timeout_sse_cut",
            MapleTimeoutError("idle timeout mid-SSE", post_delta=True),
            "incomplete_response",
            False,
            False,
        ),
        (
            "post_delta_network_sse_cut",
            MapleNetworkError("connection reset mid-SSE", post_delta=True),
            "incomplete_response",
            False,
            False,
        ),
        (
            "cancelled",
            MapleCancelledError("request cancelled", post_delta=False),
            "unknown",
            False,
            False,
        ),
        (
            "unknown_catch_all",
            RuntimeError("unexpected opaque maple fault"),
            "unknown",
            False,
            False,
        ),
    ],
)
def test_r6_error_classification_matrix_fail_closed(
    profile,
    label: str,
    exc: Exception,
    expected_reason: str,
    expected_retryable: bool,
    expected_compress: bool,
):
    from agent.error_classifier import FailoverReason, classify_api_error

    classified = classify_api_error(
        exc,
        provider="maple",
        model=DEFAULT_MODEL,
        base_url=BASE_URL,
    )
    assert isinstance(classified.reason, FailoverReason), label
    assert classified.reason == FailoverReason(expected_reason), label
    assert classified.retryable is expected_retryable, label
    assert classified.should_compress is expected_compress, label
    assert classified.should_fallback is False, label
    assert classified.should_rotate_credential is False, label
    assert classified.error_context.get("hook_declines_fallback") is True, label
    assert classified.error_context.get("hook_declines_rotation") is True, label

    if label == "attestation_policy_failure":
        assert classified.reason != FailoverReason.ssl_cert_verification
        assert classified.error_context.get("attestation_failed") is True
    if label == "503_billing_unconfirmed":
        assert classified.error_context.get("billing_unconfirmed") is True
    if label == "pre_delta_network":
        assert classified.error_context.get("transport") == "connection"
    if label == "cancelled":
        assert classified.error_context.get("interrupted") is True


def test_openai_wrapped_attestation_error_never_becomes_ssl_cert_verification(
    profile, sdk
):
    from agent.error_classifier import FailoverReason, classify_api_error

    sdk.enqueue_error("Attestation", "certificate verify failed: PCR0 mismatch")
    client = profile.create_client(api_key=KEY)
    with pytest.raises(openai.APIConnectionError) as exc_info:
        client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hello"}],
        )

    assert isinstance(exc_info.value.__cause__, MapleAttestationError)
    classified = classify_api_error(
        exc_info.value, provider="maple", model=DEFAULT_MODEL, base_url=BASE_URL
    )
    assert classified.reason == FailoverReason.server_error
    assert classified.reason != FailoverReason.ssl_cert_verification
    assert classified.retryable is False
    assert classified.should_fallback is False
    assert classified.should_rotate_credential is False
    assert classified.error_context.get("hook_declines_fallback") is True
    assert classified.error_context.get("hook_declines_rotation") is True


def test_openai_client_max_retries_zero_sends_single_request_on_503(profile, sdk):
    sdk.enqueue(json_response(503, {"error": {"message": "billing unconfirmed"}}))
    client = profile.create_client(api_key=KEY)

    with pytest.raises(openai.InternalServerError):
        client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hi"}],
        )
    assert len(sdk.requests) == 1


def _make_maple_agent(profile):
    from run_agent import AIAgent

    agent = AIAgent(
        provider="maple",
        api_key=KEY,
        base_url=BASE_URL,
        model=DEFAULT_MODEL,
        quiet_mode=True,
        skip_context_files=True,
        skip_memory=True,
        enabled_toolsets=[],
    )
    agent.api_mode = "chat_completions"
    agent._interrupt_requested = False
    return agent


def test_hermes_streaming_empty_stream_takes_two_attempts_at_fake_boundary(
    profile, sdk, monkeypatch
):
    monkeypatch.setenv("HERMES_STREAM_RETRIES", "1")
    monkeypatch.setattr("time.sleep", lambda _s: None)

    sdk.enqueue(sse_response([b"data: [DONE]\n\n"]))
    sdk.enqueue(sse_response(sse_chat_events("recovered after empty")))

    agent = _make_maple_agent(profile)
    resp = agent._interruptible_streaming_api_call(
        {"model": DEFAULT_MODEL, "messages": [{"role": "user", "content": "hello"}]}
    )
    assert resp.choices[0].message.content == "recovered after empty"
    assert len(sdk.requests) == 2


def test_hermes_streaming_pre_delta_503_takes_two_attempts_at_fake_boundary(
    profile, sdk, monkeypatch
):
    monkeypatch.setattr("time.sleep", lambda _s: None)

    # Attempt 1: streaming 503 pre-delta -> Hermes non-streaming unmask probe (attempt 2) succeeds.
    sdk.enqueue(json_response(503, {"error": {"message": "temporary upstream 503"}}))
    sdk.enqueue_json(chat_completion_payload("recovered via unmask probe"))

    agent = _make_maple_agent(profile)
    resp = agent._interruptible_streaming_api_call(
        {"model": DEFAULT_MODEL, "messages": [{"role": "user", "content": "hello"}]}
    )
    assert resp.choices[0].message.content == "recovered via unmask probe"
    assert len(sdk.requests) == 2
    first_body = json.loads(sdk.requests[0].body.decode("utf-8"))
    second_body = json.loads(sdk.requests[1].body.decode("utf-8"))
    assert first_body.get("stream") is True
    assert second_body.get("stream") is not True


def test_hermes_streaming_interrupted_tool_call_takes_two_attempts_at_fake_boundary(
    profile, sdk, monkeypatch
):
    monkeypatch.setenv("HERMES_STREAM_RETRIES", "1")
    monkeypatch.setattr("time.sleep", lambda _s: None)

    partial_tool_chunk = sse_chat_chunk(
        role="assistant",
        tool_calls=[
            {
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "search", "arguments": '{"q":'},
            }
        ],
    )
    complete_tool_chunk = sse_chat_chunk(
        role="assistant",
        tool_calls=[
            {
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "search", "arguments": '{"q": "maple"}'},
            }
        ],
        finish_reason="tool_calls",
    )

    # Attempt 1 drops mid-tool-call with a Protocol error; attempt 2 delivers the complete tool call.
    sdk.enqueue(
        MapleResponse(
            status=200,
            headers=[("content-type", "text/event-stream")],
            chunks=[
                partial_tool_chunk,
                MapleError("Protocol", "connection dropped mid-tool-call"),
            ],
        )
    )
    sdk.enqueue(sse_response([complete_tool_chunk, b"data: [DONE]\n\n"]))

    agent = _make_maple_agent(profile)
    resp = agent._interruptible_streaming_api_call(
        {
            "model": DEFAULT_MODEL,
            "messages": [{"role": "user", "content": "search maple"}],
        }
    )
    assert resp.choices[0].message.tool_calls
    assert resp.choices[0].message.tool_calls[0].function.name == "search"
    assert json.loads(resp.choices[0].message.tool_calls[0].function.arguments) == {
        "q": "maple"
    }
    assert len(sdk.requests) == 2


def test_sdk_one_recovery_resend_on_error_contract_header(profile):
    """Simulate the Rust SDK's single session-recovery resend on 400 `x-opensecret-error-contract: 1`."""

    class _SessionRecoveryFakeClient(MapleClient):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.wire_attempts: list[tuple[str, int]] = []

        def request(self, method, path, headers, body, api_key, **kwargs):
            resp = super().request(method, path, headers, body, api_key, **kwargs)
            self.wire_attempts.append((path, resp.status))
            hdrs = {k.lower(): v for k, v in resp.headers}
            if resp.status == 400 and hdrs.get("x-opensecret-error-contract") == "1":
                # Exactly one recovery resend, then surface whatever the second attempt returns.
                retry_resp = super().request(
                    method, path, headers, body, api_key, **kwargs
                )
                self.wire_attempts.append((path, retry_resp.status))
                return retry_resp
            return resp

    recovery_sdk = _SessionRecoveryFakeClient()
    install_fake_sdk(recovery_sdk, monkeypatch=None, api_key=None)

    # Case 1: 400 with recovery contract header -> 1 internal resend -> 200 succeeds.
    recovery_sdk.enqueue(
        json_response(
            400,
            {"error": {"code": "session_expired", "message": "re-attest"}},
            headers=[("x-opensecret-error-contract", "1")],
        )
    )
    recovery_sdk.enqueue_json(chat_completion_payload("recovered-once"))

    client = profile.create_client(api_key=KEY)
    resp = client.chat.completions.create(
        model=DEFAULT_MODEL,
        messages=[{"role": "user", "content": "hello"}],
    )
    assert resp.choices[0].message.content == "recovered-once"
    assert recovery_sdk.wire_attempts == [
        ("/v1/chat/completions", 400),
        ("/v1/chat/completions", 200),
    ]

    # Case 2: Repeated 400 after the 1 recovery resend must stop after 2 wire attempts and raise 400.
    recovery_sdk.wire_attempts.clear()
    for _ in range(3):
        recovery_sdk.enqueue(
            json_response(
                400,
                {"error": {"code": "session_expired", "message": "still invalid"}},
                headers=[("x-opensecret-error-contract", "1")],
            )
        )
    with pytest.raises(openai.BadRequestError):
        client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "again"}],
        )
    assert recovery_sdk.wire_attempts == [
        ("/v1/chat/completions", 400),
        ("/v1/chat/completions", 400),
    ]


def test_maple_errors_never_trigger_fallback_or_credential_rotation(profile):
    from agent.auxiliary_error_policy import Failure, fallback_label, ladder_accepts
    from agent.error_classifier import classify_api_error
    from agent.turn_api_error import recover_with_pool_unless_declined

    sample_errors = [
        _http_status_error(401, {"error": {"message": "bad key"}}),
        _http_status_error(
            403,
            {"error": {"code": "model_not_available_on_plan", "message": "paid plan"}},
        ),
        _http_status_error(429, {"error": {"message": "rate limited"}}),
        _http_status_error(503, {"error": {"message": "billing unconfirmed"}}),
        MapleAttestationError("bad pcr0"),
        MapleProtocolError("truncated stream", post_delta=True),
    ]

    pool_agent = SimpleNamespace(
        _recover_with_credential_pool=Mock(return_value=(True, True))
    )

    for exc in sample_errors:
        classified = classify_api_error(
            exc, provider="maple", model=DEFAULT_MODEL, base_url=BASE_URL
        )
        assert classified.should_fallback is False
        assert classified.should_rotate_credential is False
        assert classified.error_context.get("hook_declines_fallback") is True
        assert classified.error_context.get("hook_declines_rotation") is True

        # Auxiliary recovery ladder declines both fallback and rotation.
        failure = Failure(exc, classified)
        assert fallback_label(failure) is None
        assert ladder_accepts(failure) is False

        # Main-loop pool rotation guard vetoes rotation before touching the pool.
        rotated, retried_429 = recover_with_pool_unless_declined(
            pool_agent,
            classified,
            False,
            status_code=classified.status_code,
            error_context=classified.error_context,
        )
        assert (rotated, retried_429) == (False, False)

    pool_agent._recover_with_credential_pool.assert_not_called()


def test_main_loop_settle_unrecovered_error_never_switches_to_fallback(
    profile, monkeypatch
):
    from agent.error_classifier import classify_api_error
    from agent.turn_api_error import settle_unrecovered_error
    from agent.turn_retry_state import TurnRetryState

    agent = _make_maple_agent(profile)
    agent._has_pending_fallback = Mock(return_value=True)
    agent._try_activate_fallback = Mock(return_value=True)
    agent._try_recover_primary_transport = Mock(return_value=False)
    monkeypatch.setattr(
        "agent.turn_recovery_autorecover.auto_recover_after_exhaustion",
        lambda *a, **k: None,
    )

    cases = [
        (
            _http_status_error(
                403,
                {
                    "error": {
                        "code": "model_not_available_on_plan",
                        "message": "paid plan",
                    }
                },
            ),
            0,
            2,
        ),
        (MapleAttestationError("bad pcr0"), 0, 2),
        (_http_status_error(503, {"error": {"message": "billing unconfirmed"}}), 2, 2),
    ]
    for exc, retry_count, max_retries in cases:
        classified = classify_api_error(
            exc, provider="maple", model=DEFAULT_MODEL, base_url=BASE_URL
        )
        verdict = settle_unrecovered_error(
            agent,
            api_error=exc,
            classified=classified,
            _retry=TurnRetryState(),
            status_code=classified.status_code,
            error_msg=str(exc),
            is_context_length_error=False,
            is_rate_limited=classified.status_code == 429,
            _is_zai_coding_overload=False,
            _provider="maple",
            _base=BASE_URL,
            _model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hi"}],
            api_messages=[{"role": "user", "content": "hi"}],
            api_kwargs={
                "model": DEFAULT_MODEL,
                "messages": [{"role": "user", "content": "hi"}],
            },
            active_system_prompt="",
            conversation_history=[],
            approx_tokens=10,
            retry_count=retry_count,
            max_retries=max_retries,
            compression_attempts=0,
            api_call_count=1,
            error_context=classified.error_context,
        )
        assert verdict.action == "return"

    agent._try_activate_fallback.assert_not_called()


@pytest.mark.parametrize(
    ("status", "payload", "expected_reason", "expected_compress"),
    [
        (
            403,
            {
                "error": {
                    "code": "model_not_available_on_plan",
                    "message": "upgrade plan",
                }
            },
            "model_entitlement",
            False,
        ),
        (
            403,
            {"error": {"code": "usage_limit_reached", "message": "limit hit"}},
            "billing",
            False,
        ),
        (
            400,
            {"error": {"message": "reasoning_effort 'ultra' is not supported"}},
            "reasoning_configuration",
            False,
        ),
        (
            413,
            {"error": {"code": "payload_too_large", "message": "payload too large"}},
            "payload_too_large",
            True,
        ),
        (
            429,
            {"error": {"code": "at_capacity", "message": "at capacity"}},
            "overloaded",
            False,
        ),
        (503, {"error": {"message": "billing check unavailable"}}, "overloaded", False),
    ],
)
def test_real_openai_http_exceptions_classified_fail_closed(
    profile,
    sdk,
    status: int,
    payload: dict,
    expected_reason: str,
    expected_compress: bool,
):
    from agent.error_classifier import FailoverReason, classify_api_error

    sdk.enqueue(json_response(status, payload))
    client = profile.create_client(api_key=KEY)
    with pytest.raises(openai.APIStatusError) as exc_info:
        client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[{"role": "user", "content": "hi"}],
        )

    classified = classify_api_error(
        exc_info.value, provider="maple", model=DEFAULT_MODEL, base_url=BASE_URL
    )
    assert classified.reason == FailoverReason(expected_reason)
    assert classified.should_compress is expected_compress
    assert classified.should_fallback is False
    assert classified.should_rotate_credential is False
    assert classified.error_context.get("hook_declines_fallback") is True
    assert classified.error_context.get("hook_declines_rotation") is True
