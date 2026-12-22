"""Fail-closed error classification for Maple inference failures.

Returns plain dicts naming valid `FailoverReason` strings (never imports private
`agent.error_classifier`). Never returns `None`; every verdict sets
`should_fallback=False` and `should_rotate_credential=False`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from typing import Any

import httpx

_VALID_MAPLE_KINDS = frozenset(
    {"Config", "Attestation", "Protocol", "Timeout", "Network", "Cancelled"}
)

_PLAN_GATE_CODES = frozenset(
    {
        "model_not_available_on_plan",
        "plan_required",
        "paid_plan_required",
    }
)
_PLAN_GATE_PHRASES = (
    "model_not_available_on_plan",
    "not available on your plan",
    "not available on plan",
    "not available on the free plan",
    "requires a paid plan",
    "paid plan required",
    "upgrade your plan",
)

_QUOTA_BILLING_CODES = frozenset(
    {
        "usage_limit_reached",
        "free_tier_token_limit_exceeded",
        "quota_exceeded",
        "insufficient_quota",
        "billing_limit_reached",
    }
)
_QUOTA_BILLING_PHRASES = (
    "usage_limit_reached",
    "free_tier_token_limit_exceeded",
    "usage limit reached",
    "token limit exceeded",
    "quota exceeded",
    "insufficient quota",
)

_CONTEXT_OVERFLOW_CODES = frozenset(
    {
        "context_length_exceeded",
        "context_window_exceeded",
        "max_context_length_exceeded",
    }
)
_CONTEXT_OVERFLOW_PHRASES = (
    "context_length_exceeded",
    "context length exceeded",
    "maximum context length",
    "prompt is too long",
    "too many tokens",
    "exceeds the context window",
)

_PAYLOAD_TOO_LARGE_CODES = frozenset({"payload_too_large", "request_too_large"})
_PAYLOAD_TOO_LARGE_PHRASES = (
    "payload_too_large",
    "payload too large",
    "request entity too large",
    "request_too_large",
)

_REASONING_CONFIG_CODES = frozenset(
    {"invalid_reasoning_effort", "reasoning_configuration"}
)
_REASONING_REJECTION_HINTS = (
    "unsupported",
    "invalid",
    "not supported",
    "allowed",
    "must be one of",
    "cannot",
    "effort",
    "unknown value",
)

_CAPACITY_CODES = frozenset(
    {"overloaded", "at_capacity", "server_overloaded", "capacity_exceeded"}
)
_CAPACITY_PHRASES = ("at capacity", "over capacity", "overloaded", "capacity")

_MALFORMED_STREAM_PHRASES = (
    "truncat",
    "finality",
    "malformed",
    "incomplete",
    "premature",
    "post-terminal",
    "post_terminal",
    "sse",
)


def _verdict(
    reason: str,
    *,
    retryable: bool = False,
    should_compress: bool = False,
    error_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "reason": reason,
        "retryable": retryable,
        "should_compress": should_compress,
        "should_fallback": False,
        "should_rotate_credential": False,
    }
    if error_context:
        out["error_context"] = dict(error_context)
    return out


def _iter_cause_chain(error: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    cur = error
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        nxt = getattr(cur, "__cause__", None)
        if nxt is None:
            nxt = getattr(cur, "__context__", None)
        cur = nxt if isinstance(nxt, BaseException) else None


def _find_maple_kind(error: BaseException | None) -> tuple[str | None, bool]:
    for exc in _iter_cause_chain(error):
        kind = getattr(exc, "maple_kind", None)
        if isinstance(kind, str) and kind in _VALID_MAPLE_KINDS:
            return kind, bool(getattr(exc, "post_delta", False))
        sdk_kind = getattr(exc, "kind", None)
        if isinstance(sdk_kind, str) and sdk_kind in _VALID_MAPLE_KINDS:
            return sdk_kind, bool(getattr(exc, "post_delta", False))
    return None, False


def _extract_body_error_fields(body: Any) -> tuple[str, str]:
    if isinstance(body, str) and body.strip().startswith("{"):
        try:
            body = json.loads(body)
        except Exception:
            return "", body.strip().lower()
    if not isinstance(body, Mapping):
        return "", ""
    err = body.get("error")
    holder: Mapping[str, Any] = err if isinstance(err, Mapping) else body
    code = str(holder.get("code") or holder.get("type") or "").strip().lower()
    msg = str(holder.get("message") or "").strip().lower()
    return code, msg


def _response_body(error: BaseException | None) -> Any:
    if error is None:
        return None
    response = getattr(error, "response", None)
    if response is not None:
        try:
            return response.json()
        except Exception:
            try:
                return response.text
            except Exception:
                return None
    return getattr(error, "body", None)


def _extract_status_code(
    error: BaseException | None, status_code: int | None
) -> int | None:
    if isinstance(status_code, int):
        return status_code
    for exc in _iter_cause_chain(error):
        sc = getattr(exc, "status_code", None)
        if isinstance(sc, int):
            return sc
        resp = getattr(exc, "response", None)
        rsc = getattr(resp, "status_code", None)
        if isinstance(rsc, int):
            return rsc
    return None


def _is_reasoning_400(code: str, msg: str) -> bool:
    if code in _REASONING_CONFIG_CODES:
        return True
    if "reasoning_effort" in msg:
        return True
    return "reasoning" in msg and any(h in msg for h in _REASONING_REJECTION_HINTS)


def classify(
    error: Any,
    *,
    status_code: int | None = None,
    error_code: str = "",
    message: str = "",
    body: Any = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Classify any Maple transport, attestation, SDK, or backend HTTP error (fail-closed)."""
    del model  # unused, kept for ProviderProfile.classify_api_error hook contract
    exc_obj = error if isinstance(error, BaseException) else None
    if body is None:
        body = _response_body(exc_obj)

    body_code, body_msg = _extract_body_error_fields(body)
    code = (str(error_code or "").strip().lower()) or body_code
    raw_msg = " ".join(
        part
        for part in (
            str(message or "").strip(),
            body_msg,
            str(exc_obj or "").strip(),
        )
        if part
    ).lower()

    # 1. Typed Maple transport / SDK errors (anywhere in cause chain).
    maple_kind, post_delta = _find_maple_kind(exc_obj)
    if maple_kind is not None:
        if maple_kind == "Attestation":
            # Deterministic Nitro / PCR0 / release-evidence policy failure: never ssl_cert_verification.
            return _verdict(
                "server_error",
                retryable=False,
                error_context={"maple_kind": "Attestation", "attestation_failed": True},
            )
        if maple_kind == "Config":
            return _verdict(
                "format_error",
                retryable=False,
                error_context={"maple_kind": "Config"},
            )
        if maple_kind == "Cancelled":
            return _verdict(
                "unknown",
                retryable=False,
                error_context={"maple_kind": "Cancelled", "interrupted": True},
            )
        if post_delta:
            return _verdict(
                "incomplete_response",
                retryable=False,
                error_context={"maple_kind": maple_kind, "post_delta": True},
            )
        if maple_kind == "Timeout":
            return _verdict(
                "timeout",
                retryable=True,
                error_context={"maple_kind": "Timeout", "transport": "timeout"},
            )
        if maple_kind == "Network":
            return _verdict(
                "timeout",
                retryable=True,
                error_context={"maple_kind": "Network", "transport": "connection"},
            )
        # Protocol (pre-delta)
        if any(phrase in raw_msg for phrase in _MALFORMED_STREAM_PHRASES):
            return _verdict(
                "incomplete_response",
                retryable=False,
                error_context={"maple_kind": "Protocol"},
            )
        return _verdict(
            "server_error",
            retryable=True,
            error_context={"maple_kind": "Protocol"},
        )

    # 2. HTTP status code classification (R6 table).
    status = _extract_status_code(exc_obj, status_code)
    if status is not None:
        if status == 401:
            return _verdict("auth_permanent", retryable=False)

        if status == 403:
            if code in _PLAN_GATE_CODES or any(
                p in raw_msg for p in _PLAN_GATE_PHRASES
            ):
                return _verdict(
                    "model_entitlement",
                    retryable=False,
                    error_context={"plan_gate": True},
                )
            if code in _QUOTA_BILLING_CODES or any(
                p in raw_msg for p in _QUOTA_BILLING_PHRASES
            ):
                return _verdict("billing", retryable=False)
            return _verdict("auth_permanent", retryable=False)

        if status == 404:
            return _verdict("model_not_found", retryable=False)

        if status == 413:
            if code in _CONTEXT_OVERFLOW_CODES or any(
                p in raw_msg for p in _CONTEXT_OVERFLOW_PHRASES
            ):
                return _verdict(
                    "context_overflow", retryable=False, should_compress=True
                )
            return _verdict("payload_too_large", retryable=False, should_compress=True)

        if status in (400, 422):
            if code in _CONTEXT_OVERFLOW_CODES or any(
                p in raw_msg for p in _CONTEXT_OVERFLOW_PHRASES
            ):
                return _verdict(
                    "context_overflow", retryable=False, should_compress=True
                )
            if code in _PAYLOAD_TOO_LARGE_CODES or any(
                p in raw_msg for p in _PAYLOAD_TOO_LARGE_PHRASES
            ):
                return _verdict(
                    "payload_too_large", retryable=False, should_compress=True
                )
            if _is_reasoning_400(code, raw_msg):
                return _verdict("reasoning_configuration", retryable=False)
            return _verdict("format_error", retryable=False)

        if status == 408:
            return _verdict(
                "timeout", retryable=True, error_context={"transport": "timeout"}
            )

        if status == 429:
            if code in _CAPACITY_CODES or any(p in raw_msg for p in _CAPACITY_PHRASES):
                return _verdict("overloaded", retryable=True)
            return _verdict("rate_limit", retryable=True)

        if status == 502:
            return _verdict("server_error", retryable=True)

        if status in (503, 529):
            ctx = {"billing_unconfirmed": True} if "billing" in raw_msg else None
            return _verdict("overloaded", retryable=True, error_context=ctx)

        if status == 504:
            return _verdict(
                "timeout", retryable=True, error_context={"transport": "timeout"}
            )

        if 500 <= status < 600:
            return _verdict("server_error", retryable=True)

        if 400 <= status < 500:
            return _verdict("format_error", retryable=False)

    # 3. Status-less fallback (e.g., inline SSE error codes or generic transport exceptions).
    if code in _CONTEXT_OVERFLOW_CODES or any(
        p in raw_msg for p in _CONTEXT_OVERFLOW_PHRASES
    ):
        return _verdict("context_overflow", retryable=False, should_compress=True)
    if code in _PAYLOAD_TOO_LARGE_CODES or any(
        p in raw_msg for p in _PAYLOAD_TOO_LARGE_PHRASES
    ):
        return _verdict("payload_too_large", retryable=False, should_compress=True)
    if code in _PLAN_GATE_CODES:
        return _verdict(
            "model_entitlement", retryable=False, error_context={"plan_gate": True}
        )
    if code in _QUOTA_BILLING_CODES:
        return _verdict("billing", retryable=False)

    for exc in _iter_cause_chain(exc_obj):
        name = type(exc).__name__
        if isinstance(exc, (TimeoutError, httpx.TimeoutException)) or "Timeout" in name:
            return _verdict(
                "timeout", retryable=True, error_context={"transport": "timeout"}
            )
        if isinstance(exc, httpx.RemoteProtocolError):
            return _verdict("incomplete_response", retryable=False)
        if (
            isinstance(exc, (ConnectionError, httpx.NetworkError))
            or name == "APIConnectionError"
        ):
            return _verdict(
                "timeout", retryable=True, error_context={"transport": "connection"}
            )

    # 4. Fail-closed catch-all: never return None so built-in heuristics never override Maple policy.
    return _verdict("unknown", retryable=False)
