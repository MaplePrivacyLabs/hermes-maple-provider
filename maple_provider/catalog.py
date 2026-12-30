"""Maple live model catalog, scoped metadata cache, capability projection, and reasoning clamp."""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from agent.reasoning_effort import clamp_effort

from . import paths, sessions
from .transport import SENTINEL_BASE_URL, SENTINEL_MODELS_URL, HermesMapleTransport

DEFAULT_FALLBACK_MODEL = "deepseek-v4-1-flash-1214"
FALLBACK_MODELS: tuple[str, ...] = (DEFAULT_FALLBACK_MODEL,)

COLD_MODEL_CAPABILITIES: dict[str, dict[str, Any]] = {
    DEFAULT_FALLBACK_MODEL: {
        "context_window": 1048576,
        "supports_vision": True,
        "supports_tools": True,
        "supports_reasoning": True,
    }
}

# Local 6-level wire effort ladder (agent.reasoning_effort exports only clamp_effort publicly).
EFFORT_LEVELS: tuple[str, ...] = ("minimal", "low", "medium", "high", "xhigh", "max")
_ALLOWED_WIRE_EFFORTS = frozenset({"none", *EFFORT_LEVELS})
_LADDER_ORDER: dict[str, int] = {
    "none": 0,
    "minimal": 1,
    "low": 2,
    "medium": 3,
    "high": 4,
    "xhigh": 5,
    "max": 6,
    "ultra": 7,
    "persistent": 8,
}

_EXCLUDED_TASKS = frozenset(
    {
        "embed",
        "embedding",
        "embeddings",
        "audio",
        "speech",
        "tts",
        "transcribe",
        "transcription",
        "safety",
        "moderation",
        "guard",
    }
)
_EXCLUDED_ID_MARKERS = ("embed", "whisper", "tts", "moderation", "guard", "safety")
_FAST_NAME_MARKERS = ("flash", "mini", "lite", "nano", "fast")

DEFAULT_CATALOG_TTL_S = 300.0


@dataclass(frozen=True)
class MapleReasoningSpec:
    mandatory: bool
    default_enabled: bool
    default_effort: str | None
    supported_efforts: tuple[str, ...]  # normalized weak -> strong (empty for toggle)
    has_tiers: bool = True


# Cold-start reasoning specs for known fallback models only (verified against live
# production `/v1/models`). Warm live catalog records always take precedence.
# A `None` entry marks a model known cold to be explicitly non-reasoning (`()`).
COLD_REASONING_SPECS: dict[str, MapleReasoningSpec | None] = {
    DEFAULT_FALLBACK_MODEL: MapleReasoningSpec(
        mandatory=False,
        default_enabled=True,
        default_effort="high",
        supported_efforts=("low", "high", "xhigh", "max"),
        has_tiers=True,
    )
}


@dataclass(frozen=True)
class MapleModelRecord:
    id: str
    display_name: str
    access: str
    context_window: int | None
    max_completion_tokens: int | None
    supports_chat: bool
    supports_vision: bool
    supports_tool_use: bool
    supports_reasoning: bool
    reasoning: MapleReasoningSpec | None

    def to_capability_entry(self) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "supports_vision": self.supports_vision,
            "supports_tools": self.supports_tool_use,
            "supports_reasoning": self.supports_reasoning,
        }
        if self.context_window is not None:
            entry["context_window"] = self.context_window
        return entry


@dataclass(frozen=True)
class _CatalogSnapshot:
    fetched_at: float
    model_ids: tuple[str, ...]
    records: dict[str, MapleModelRecord]
    capabilities: dict[str, dict[str, Any]]


_LOCK = threading.RLock()
# (data_dir, backend_url, pcr0_env, key_hash) -> _CatalogSnapshot
_CACHE: dict[tuple[str, str, str, str], _CatalogSnapshot] = {}
_COLD_CAPS_SNAPSHOT: dict[str, dict[str, Any]] = {
    mid: dict(meta) for mid, meta in COLD_MODEL_CAPABILITIES.items()
}


def _fresh_cold_capabilities() -> dict[str, dict[str, Any]]:
    return {mid: dict(meta) for mid, meta in COLD_MODEL_CAPABILITIES.items()}


def _key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        ival = int(value)
    except (TypeError, ValueError):
        return None
    return ival if ival > 0 else None


def _normalize_supported_efforts(raw: Any, *, mandatory: bool) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw:
        lvl = str(item or "").strip().lower()
        if lvl not in _ALLOWED_WIRE_EFFORTS:
            continue
        if mandatory and lvl == "none":
            continue
        if lvl not in seen:
            seen.add(lvl)
            cleaned.append(lvl)
    cleaned.sort(key=lambda lvl: _LADDER_ORDER[lvl])
    return tuple(cleaned)


def _parse_reasoning_spec(raw: Any) -> MapleReasoningSpec | None:
    if not isinstance(raw, Mapping):
        return None
    mandatory = bool(raw.get("mandatory", False))
    default_enabled = bool(raw.get("default_enabled", mandatory))
    raw_supported = raw.get("supported_efforts")
    has_tiers = (
        isinstance(raw_supported, Sequence)
        and not isinstance(raw_supported, (str, bytes))
        and len(raw_supported) > 0
    )
    supported = (
        _normalize_supported_efforts(raw_supported, mandatory=mandatory)
        if has_tiers
        else ()
    )
    raw_default = str(raw.get("default_effort") or "").strip().lower()
    default_effort = raw_default if raw_default in supported else None
    return MapleReasoningSpec(
        mandatory=mandatory,
        default_enabled=default_enabled,
        default_effort=default_effort,
        supported_efforts=supported,
        has_tiers=has_tiers,
    )


def _parse_model_item(item: Any) -> MapleModelRecord | None:
    if not isinstance(item, Mapping):
        return None
    model_id = str(item.get("id") or "").strip()
    if not model_id:
        return None
    lower_id = model_id.lower()
    if lower_id.startswith("auto:"):
        return None

    raw_tasks = item.get("tasks")
    tasks_lower: set[str] = set()
    if isinstance(raw_tasks, Sequence) and not isinstance(raw_tasks, (str, bytes)):
        tasks_lower = {
            str(t or "").strip().lower() for t in raw_tasks if str(t or "").strip()
        }
        if "generate" not in tasks_lower:
            return None
        if tasks_lower & _EXCLUDED_TASKS:
            return None
    else:
        if any(marker in lower_id for marker in _EXCLUDED_ID_MARKERS):
            return None

    caps = item.get("capabilities")
    if not isinstance(caps, Mapping):
        return None
    supports_chat = bool(caps.get("chat"))
    supports_tool_use = bool(caps.get("tool_use"))
    if not (supports_chat and supports_tool_use):
        return None

    supports_vision = bool(caps.get("vision")) or ("vision" in tasks_lower)
    reasoning_spec = _parse_reasoning_spec(item.get("reasoning"))
    supports_reasoning = bool(caps.get("reasoning")) or bool(
        reasoning_spec is not None and reasoning_spec.supported_efforts
    )

    context_window = _positive_int(item.get("context_window"))
    if context_window is None:
        context_window = _positive_int(item.get("max_context_tokens"))
    max_completion_tokens = _positive_int(item.get("max_completion_tokens"))

    return MapleModelRecord(
        id=model_id,
        display_name=str(item.get("display_name") or model_id).strip() or model_id,
        access=str(item.get("access") or "").strip().lower(),
        context_window=context_window,
        max_completion_tokens=max_completion_tokens,
        supports_chat=supports_chat,
        supports_vision=supports_vision,
        supports_tool_use=supports_tool_use,
        supports_reasoning=supports_reasoning,
        reasoning=reasoning_spec,
    )


def parse_catalog_payload(payload: Any) -> list[MapleModelRecord]:
    """Filter raw `/v1/models` JSON into chat + tool-capable Maple model records."""
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, Mapping) and isinstance(payload.get("data"), list):
        items = payload["data"]
    else:
        return []

    records: list[MapleModelRecord] = []
    seen: set[str] = set()
    for item in items:
        rec = _parse_model_item(item)
        if rec is None or rec.id in seen:
            continue
        seen.add(rec.id)
        records.append(rec)
    return records


def _scope_dir_key() -> tuple[str, str, str] | None:
    try:
        backend_url, pcr0_env = sessions.resolve_backend_config()
        data_dir = str(paths.get_data_dir())
        return (data_dir, backend_url, pcr0_env)
    except Exception:
        return None


def _is_fresh(snapshot: _CatalogSnapshot) -> bool:
    return (time.monotonic() - snapshot.fetched_at) < DEFAULT_CATALOG_TTL_S


def _store_snapshot(
    api_key: str, records: list[MapleModelRecord]
) -> _CatalogSnapshot | None:
    dir_key = _scope_dir_key()
    if dir_key is None:
        return None
    khash = _key_hash(api_key)
    rec_map = {rec.id: rec for rec in records}
    cap_map = {rec.id: rec.to_capability_entry() for rec in records}
    snapshot = _CatalogSnapshot(
        fetched_at=time.monotonic(),
        model_ids=tuple(rec.id for rec in records),
        records=rec_map,
        capabilities=cap_map,
    )
    full_key = (*dir_key, khash)
    with _LOCK:
        _CACHE[full_key] = snapshot
    return snapshot


def _cached_for_key(key: str) -> _CatalogSnapshot | None:
    dir_key = _scope_dir_key()
    if dir_key is None or not key:
        return None
    with _LOCK:
        return _CACHE.get((*dir_key, _key_hash(key)))


def _current_snapshot(explicit_api_key: str | None = None) -> _CatalogSnapshot | None:
    """Same-key snapshot retained across TTL; never leaks a different/cleared key's metadata."""
    dir_key = _scope_dir_key()
    if dir_key is None:
        return None
    try:
        key = sessions.resolve_api_key(explicit_api_key)
    except Exception:
        key = (
            (explicit_api_key or "").strip()
            if isinstance(explicit_api_key, str)
            else ""
        )
    if not key:
        return None
    with _LOCK:
        return _CACHE.get((*dir_key, _key_hash(key)))


def clear_caches() -> None:
    """Clear all in-memory per-profile Maple model caches and restore cold fallback capabilities."""
    global _COLD_CAPS_SNAPSHOT
    with _LOCK:
        _CACHE.clear()
        _COLD_CAPS_SNAPSHOT = _fresh_cold_capabilities()


def get_model_capabilities() -> dict[str, dict[str, Any]]:
    """Return the active profile's live capability map, or the cold fallback capability map."""
    snap = _current_snapshot()
    if snap is not None and snap.capabilities:
        return snap.capabilities
    with _LOCK:
        return _COLD_CAPS_SNAPSHOT


def get_model_record(model: str | None) -> MapleModelRecord | None:
    if not model:
        return None
    snap = _current_snapshot()
    if snap is None:
        return None
    return snap.records.get(model.strip())


def get_model_context_length(model: str) -> int | None:
    """Return cached context window for *model* in the active profile, or cold fallback if known."""
    cleaned = (model or "").strip()
    if not cleaned:
        return None
    rec = get_model_record(cleaned)
    if rec is not None and rec.context_window is not None:
        return rec.context_window
    cold = COLD_MODEL_CAPABILITIES.get(cleaned)
    if cold is not None:
        return _positive_int(cold.get("context_window"))
    return None


def _resolve_reasoning_spec(
    model: str | None,
) -> tuple[bool, MapleReasoningSpec | None]:
    """Resolve `(known, reasoning_spec)` from the live catalog first, then cold fallback.

    Returns `(False, None)` when *model* is empty or unknown, `(True, None)` when *model* is
    known and explicitly non-reasoning (or lacks a spec), and `(True, spec)` when reasoning is
    supported. When a warm live catalog snapshot is cached for the active scope, live records
    take precedence over cold fallbacks.
    """
    cleaned = model.strip() if isinstance(model, str) else ""
    if not cleaned:
        return False, None

    snap = _current_snapshot()
    if snap is not None and snap.records:
        rec = snap.records.get(cleaned)
        if rec is None:
            return False, None
        if not rec.supports_reasoning or rec.reasoning is None:
            return True, None
        return True, rec.reasoning

    cold_caps = COLD_MODEL_CAPABILITIES.get(cleaned)
    if cleaned in COLD_REASONING_SPECS:
        spec = COLD_REASONING_SPECS[cleaned]
        if spec is None or (
            cold_caps is not None and cold_caps.get("supports_reasoning") is False
        ):
            return True, None
        return True, spec
    if cold_caps is not None and cold_caps.get("supports_reasoning") is False:
        return True, None
    return False, None


def get_supported_reasoning_efforts(model: str | None) -> tuple[str, ...] | None:
    """Tri-state reasoning effort vocabulary: weak->strong tuple (incl. 'none' when optional), () if non-reasoning, or None if unknown."""
    known, spec = _resolve_reasoning_spec(model)
    if not known:
        return None
    if spec is None:
        return ()
    if not spec.has_tiers:
        levels = ("minimal", "low", "medium", "high", "xhigh", "max")
        return levels if spec.mandatory else ("none", *levels)
    levels = spec.supported_efforts
    if not levels:
        return ()
    if not spec.mandatory and "none" not in levels:
        return ("none", *levels)
    return levels


def _parse_reasoning_config(reasoning_config: Any) -> tuple[bool | None, str | None]:
    """Extract `(enabled, effort)` from Hermes's reasoning_config dict or string."""
    if reasoning_config is None:
        return None, None
    if isinstance(reasoning_config, str):
        cleaned = reasoning_config.strip().lower()
        if not cleaned or cleaned in {"default", "auto"}:
            return None, None
        if cleaned in {"none", "off", "false", "disabled"}:
            return False, "none"
        return True, cleaned
    if isinstance(reasoning_config, Mapping):
        raw_enabled = reasoning_config.get("enabled")
        raw_effort = reasoning_config.get("effort")
        effort = (
            str(raw_effort).strip().lower()
            if isinstance(raw_effort, str) and raw_effort.strip()
            else None
        )
        if raw_enabled is False or effort in {"none", "off", "disabled"}:
            return False, "none"
        if raw_enabled is True:
            return True, effort
        if effort is not None:
            return True, effort
    return None, None


def build_reasoning_kwargs_extras(
    *,
    model: str | None,
    reasoning_config: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Map Hermes reasoning_config to Maple top-level `reasoning_effort` (live catalog, cold fallback for default model)."""
    enabled, requested_effort = _parse_reasoning_config(reasoning_config)
    if enabled is None and requested_effort is None:
        return {}, {}

    known, spec = _resolve_reasoning_spec(model)
    if not known or spec is None:
        return {}, {}
    if spec.has_tiers:
        enabled_levels = tuple(lvl for lvl in spec.supported_efforts if lvl != "none")
        if not enabled_levels:
            return {}, {}
    else:
        enabled_levels = ("minimal", "low", "medium", "high", "xhigh", "max")

    if enabled is False:
        if not spec.mandatory:
            return {}, {"reasoning_effort": "none"}
        return {}, {"reasoning_effort": enabled_levels[0]}

    if requested_effort is None or requested_effort == "none":
        if spec.default_effort in enabled_levels:
            return {}, {"reasoning_effort": spec.default_effort}
        fallback = clamp_effort("medium", enabled_levels)
        if fallback not in enabled_levels:
            fallback = enabled_levels[0]
        return {}, {"reasoning_effort": fallback}

    if requested_effort not in _LADDER_ORDER:
        if spec.default_effort in enabled_levels:
            return {}, {"reasoning_effort": spec.default_effort}
        fallback = clamp_effort("medium", enabled_levels)
        if fallback not in enabled_levels:
            fallback = enabled_levels[0]
        return {}, {"reasoning_effort": fallback}

    clamped = clamp_effort(requested_effort, enabled_levels)
    if clamped not in enabled_levels:
        clamped = enabled_levels[0]
    return {}, {"reasoning_effort": clamped}


def select_aux_model(*, vision: bool = False) -> str:
    """Pick a Free-access chat+tool (and optionally vision) model from cache, fallback 1214.

    Never silently selects a Pro-only model.
    """
    snap = _current_snapshot()
    if snap is not None and snap.records:
        candidates = [
            rec
            for rec in snap.records.values()
            if rec.supports_chat
            and rec.supports_tool_use
            and rec.access == "free"
            and (not vision or rec.supports_vision)
        ]
        if candidates:
            by_id = {rec.id: rec for rec in candidates}
            for preferred in (DEFAULT_FALLBACK_MODEL, "deepseek-v4-1-flash"):
                if preferred in by_id:
                    return preferred
            for rec in candidates:
                low = rec.id.lower()
                if any(marker in low for marker in _FAST_NAME_MARKERS):
                    return rec.id
            return candidates[0].id
    return DEFAULT_FALLBACK_MODEL


def _models_endpoint_url(
    base_url: str | None,
    *,
    default_base_url: str = SENTINEL_BASE_URL,
    models_url: str = SENTINEL_MODELS_URL,
) -> str:
    cleaned = (base_url or "").strip().rstrip("/")
    default_clean = (default_base_url or SENTINEL_BASE_URL).strip().rstrip("/")
    if not cleaned or cleaned == default_clean:
        return models_url
    return cleaned + "/models"


def _request_models_payload(
    api_key: str,
    url: str,
    *,
    timeout: float = 8.0,
) -> tuple[int, Any] | None:
    transport = HermesMapleTransport()
    try:
        with httpx.Client(
            transport=transport, timeout=timeout, follow_redirects=False
        ) as client:
            resp = client.get(
                url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json",
                },
            )
            status = resp.status_code
            try:
                payload = resp.json()
            except Exception:
                payload = None
            return status, payload
    except Exception:
        return None


def _payload_items(payload: Any) -> list[Any] | None:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, Mapping):
        if "error" in payload:
            return None
        data = payload.get("data")
        if isinstance(data, list):
            return data
    return None


def cached_model_ids(api_key: str | None = None) -> list[str] | None:
    """Return last verified same-key IDs without network (used by setup flow after validate)."""
    snap = _current_snapshot(api_key)
    if snap is None:
        return None
    return list(snap.model_ids)


def fetch_models(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    default_base_url: str = SENTINEL_BASE_URL,
    models_url: str = SENTINEL_MODELS_URL,
    timeout: float = 8.0,
) -> list[str] | None:
    """Fetch attested Maple chat+tool model IDs through `HermesMapleTransport` and refresh cache."""
    key = sessions.resolve_api_key(api_key)
    if not key:
        return None

    url = _models_endpoint_url(
        base_url, default_base_url=default_base_url, models_url=models_url
    )
    result = _request_models_payload(key, url, timeout=timeout)
    if result is not None:
        status, payload = result
        items = _payload_items(payload) if status == 200 else None
        if items is not None:
            records = parse_catalog_payload(payload)
            if records:
                _store_snapshot(key, records)
                return [rec.id for rec in records]
            cached = _cached_for_key(key)
            if cached is not None:
                return list(cached.model_ids)
            return []
    cached = _cached_for_key(key)
    return list(cached.model_ids) if cached is not None else None


def probe_models(
    *,
    base_url: str,
    api_key: str | None = None,
    default_base_url: str = SENTINEL_BASE_URL,
    models_url: str = SENTINEL_MODELS_URL,
    timeout: float = 5.0,
) -> tuple[list[str] | None, str, str]:
    """Answer Hermes's `/models` probe via attested transport; return 3-tuple even on failure."""
    resolved_base = (base_url or default_base_url).strip().rstrip(
        "/"
    ) or default_base_url
    probed_url = _models_endpoint_url(
        resolved_base, default_base_url=default_base_url, models_url=models_url
    )
    ids = fetch_models(
        api_key=api_key,
        base_url=resolved_base,
        default_base_url=default_base_url,
        models_url=models_url,
        timeout=timeout,
    )
    return (ids if ids else None, probed_url, resolved_base)


def validate_setup_api_key(
    api_key: str,
    *,
    base_url: str = "",
    default_base_url: str = SENTINEL_BASE_URL,
    models_url: str = SENTINEL_MODELS_URL,
    timeout: float = 8.0,
) -> bool:
    """Explicitly validate a Maple API key against the attested `/v1/models` endpoint."""
    token = (api_key or "").strip() if isinstance(api_key, str) else ""
    if not token:
        return False

    url = _models_endpoint_url(
        base_url, default_base_url=default_base_url, models_url=models_url
    )
    result = _request_models_payload(token, url, timeout=timeout)
    if result is None:
        return False
    status, payload = result
    if status != 200:
        return False
    items = _payload_items(payload)
    if not items:
        return False
    records = parse_catalog_payload(payload)
    if not records:
        return False
    _store_snapshot(token, records)
    return True
