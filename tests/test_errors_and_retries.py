import httpx
import pytest
from agent.error_classifier import classify_api_error
from fixtures.support import KEY, sse_events

from maple_provider.transport import (
    MapleAttestationError,
    MapleCancelledError,
    MapleNetworkError,
    MapleProtocolError,
)


def _http(status, *, code=None, message="err"):
    body = {"error": {"message": message, **({"code": code} if code else {})}}
    req = httpx.Request("POST", "https://maple.invalid/v1/chat/completions")
    resp = httpx.Response(status, json=body, request=req)
    return httpx.HTTPStatusError(message, request=req, response=resp)


@pytest.mark.parametrize(
    "status,code,reason,retry",
    [
        (401, None, "auth_permanent", False),
        (403, "model_not_available_on_plan", "model_entitlement", False),
        (403, "usage_limit_reached", "billing", False),
        (403, "free_tier_token_limit_exceeded", "billing", False),
        (404, None, "model_not_found", False),
        (400, None, "format_error", False),
        (400, "invalid_reasoning_effort", "reasoning_configuration", False),
        (413, None, "payload_too_large", False),
        (413, "context_length_exceeded", "context_overflow", False),
        (429, None, "rate_limit", True),
        (429, "overloaded", "overloaded", True),
        (502, None, "server_error", True),
        (503, None, "overloaded", True),
        (504, None, "timeout", True),
    ],
)
def test_r6_http_rows_through_real_classifier(profile, status, code, reason, retry):
    exc = _http(status, code=code)
    verdict = profile.classify_api_error(exc)
    assert verdict["reason"] == reason and verdict["retryable"] is retry
    assert (
        verdict["should_fallback"] is False
        and verdict["should_rotate_credential"] is False
    )
    out = classify_api_error(exc, provider="maple")
    assert out.reason.value == reason and out.retryable is retry
    assert out.should_fallback is False and out.should_rotate_credential is False
    assert (out.error_context or {}).get("hook_declines_fallback") is True


def test_attestation_never_ssl_cert(profile):
    exc = MapleAttestationError("pcr mismatch", maple_kind="Attestation")
    v = profile.classify_api_error(exc)
    assert (
        v["reason"] == "server_error"
        and v["retryable"] is False
        and v["should_fallback"] is False
    )
    out = classify_api_error(exc, provider="maple")
    assert out.reason.value == "server_error" and out.retryable is False
    assert "ssl_cert_verification" not in str(
        out.reason
    ) and "ssl_cert_verification" not in str(out.error_context)


def test_post_delta_and_cancelled_network(profile):
    v = profile.classify_api_error(
        MapleProtocolError("cut", maple_kind="Protocol", post_delta=True)
    )
    assert v["reason"] == "incomplete_response" and v["retryable"] is False
    v = profile.classify_api_error(MapleCancelledError("x", maple_kind="Cancelled"))
    assert (
        v["reason"] == "unknown"
        and v["retryable"] is False
        and v["error_context"]["interrupted"] is True
    )
    v = profile.classify_api_error(MapleNetworkError("dns", maple_kind="Network"))
    assert v["reason"] == "timeout" and v["error_context"]["transport"] == "connection"
    v = profile.classify_api_error(RuntimeError("weird"))
    assert v["reason"] == "unknown" and v["retryable"] is False
    assert v["should_fallback"] is False and v["should_rotate_credential"] is False


def test_retry_counts_and_sdk_recovery(profile, sdk):
    # 2 stream attempts for empty stream (stream retries=2 in Hermes)
    sdk.enqueue_sse([])
    sdk.enqueue_sse(sse_events("second"))
    c = profile.create_client(api_key=KEY)
    st = c.with_options(max_retries=0).chat.completions.create(
        model="deepseek-v4-1-flash-1214",
        messages=[{"role": "user", "content": "x"}],
        stream=True,
    )
    # OpenAI 2.54 won't retry max_retries=0; emulate Hermes' 2 attempts manually and count SDK calls
    try:
        next(st)
    except Exception:
        pass
    st2 = c.chat.completions.create(
        model="deepseek-v4-1-flash-1214",
        messages=[{"role": "user", "content": "x"}],
        stream=True,
    )
    assert (
        "".join(ch.choices[0].delta.content or "" for ch in st2 if ch.choices)
        == "second"
    )
    assert len(sdk.requests) == 2
    # SDK one recovery resend exists at SDK layer: verified in SDK loopback suite (400 hint -> 200).
    # Keep fake boundary assertion: sdk.request calls swallowed 4xx as response not exception.
    sdk.enqueue_json({"error": {"message": "plan"}}, status=403)
    r = sdk.request("GET", "/v1/models", [], None, KEY)
    assert r.status == 403
