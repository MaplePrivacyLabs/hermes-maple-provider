"""Catalog filtering, caching, authoritative validation, context length, image/reasoning routing, and probe boundary tests."""

from __future__ import annotations

import json
import socket
import urllib.request
from pathlib import Path

import httpx
import pytest
from fakes.fake_maple_sdk import json_response
from fixtures.support import (
    BASE_URL,
    DEFAULT_MODEL,
    KEY,
    KEY_ENV,
    MODELS_URL,
    chat_completion_payload,
    listing,
    model,
)

from maple_provider import catalog
from maple_provider.transport import HermesMapleTransport, MapleConfigError


def test_parse_and_fetch_models_filters_chat_tool_generate_and_returns_ids_only(
    profile, sdk
):
    sdk.enqueue(
        listing(
            model("maple-chat-a", access="free", vision=True, context_window=262144),
            model("maple-chat-a", access="free"),  # duplicate id deduplicated
            model("maple-chat-b", access="pro", vision=False, context_window=131072),
            model("maple-no-tools", chat=True, tool_use=False),
            model("maple-no-chat", chat=False, tool_use=True),
            model("maple-embed", tasks=["embed"]),
            model("maple-audio", tasks=["audio"]),
            model("maple-mixed-audio", tasks=["generate", "audio"]),
            model("maple-safety", tasks=["generate", "safety"]),
            model("auto:fast", tasks=["generate"], chat=True, tool_use=True),
            model("AUTO:router", tasks=["generate"], chat=True, tool_use=True),
            {"id": "maple-missing-caps", "tasks": ["generate"]},
            {
                "id": "",
                "tasks": ["generate"],
                "capabilities": {"chat": True, "tool_use": True},
            },
        )
    )

    ids = profile.fetch_models(api_key=KEY, base_url=BASE_URL)
    assert ids == ["maple-chat-a", "maple-chat-b"]
    assert all(isinstance(mid, str) for mid in ids)
    assert [(r.method, r.path, r.api_key) for r in sdk.requests] == [
        ("GET", "/v1/models", KEY)
    ]


def test_fetch_models_missing_key_or_error_returns_none_and_atomic_caps_refresh(
    profile, sdk, monkeypatch
):
    cold_caps = profile.model_capabilities
    assert DEFAULT_MODEL in cold_caps

    # Missing key makes zero requests.
    monkeypatch.delenv(KEY_ENV, raising=False)
    assert profile.fetch_models(base_url=BASE_URL) is None
    assert sdk.requests == []

    # Live fetch atomically replaces capability map.
    monkeypatch.setenv(KEY_ENV, KEY)
    sdk.enqueue(
        listing(
            model(
                "maple-live-vision", access="free", vision=True, context_window=500000
            ),
            model("maple-live-text", access="pro", vision=False, context_window=128000),
        )
    )
    ids = profile.fetch_models(api_key=KEY, base_url=BASE_URL)
    assert ids == ["maple-live-vision", "maple-live-text"]

    live_caps = profile.model_capabilities
    assert live_caps is not cold_caps
    assert set(live_caps.keys()) == {"maple-live-vision", "maple-live-text"}
    assert live_caps["maple-live-vision"]["supports_vision"] is True
    assert live_caps["maple-live-vision"]["context_window"] == 500000
    assert live_caps["maple-live-text"]["supports_vision"] is False

    # invalidate_catalog_cache() clears caches and restores cold fallback capabilities.
    profile.invalidate_catalog_cache()
    restored = profile.model_capabilities
    assert set(restored.keys()) == {DEFAULT_MODEL}
    assert restored[DEFAULT_MODEL]["context_window"] == 1048576

    # Non-200 or SDK failure returns None without poisoning cold fallback.
    sdk.enqueue(json_response(503, {"error": {"message": "unavailable"}}))
    assert profile.fetch_models(api_key=KEY, base_url=BASE_URL) is None
    sdk.enqueue_error("Network", "dial failed")
    assert profile.fetch_models(api_key=KEY, base_url=BASE_URL) is None


def test_catalog_cache_isolated_per_key_and_profile(
    profile, sdk, tmp_path: Path, monkeypatch
):
    key_a = "maple-test-key-cat-a"
    key_b = "maple-test-key-cat-b"

    monkeypatch.setenv(KEY_ENV, key_a)
    sdk.enqueue(listing(model("maple-model-a", context_window=111111)))
    assert profile.fetch_models(api_key=key_a, base_url=BASE_URL) == ["maple-model-a"]
    assert profile.get_model_context_length("maple-model-a") == 111111

    # Switching to key_b in same profile must NOT serve key_a's cached metadata.
    monkeypatch.setenv(KEY_ENV, key_b)
    assert profile.get_model_context_length("maple-model-a") is None
    assert set(profile.model_capabilities.keys()) == {DEFAULT_MODEL}

    sdk.enqueue(listing(model("maple-model-b", context_window=222222)))
    assert profile.fetch_models(api_key=key_b, base_url=BASE_URL) == ["maple-model-b"]
    assert profile.get_model_context_length("maple-model-b") == 222222
    assert profile.get_model_context_length("maple-model-a") is None

    # Switching HERMES_HOME to a second profile isolates caches even with the same key.
    other_home = tmp_path / "hermes-home-other"
    other_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(other_home))
    assert profile.get_model_context_length("maple-model-b") is None


def test_probe_models_success_and_failure_3tuple_never_falls_back_to_raw_http(
    profile, sdk, monkeypatch
):
    from hermes_cli import models as hermes_models

    monkeypatch.setattr(hermes_models, "_get_json", pytest.fail)

    sdk.enqueue(listing(model("maple-probed-1")))
    ok_res = hermes_models.probe_api_models(KEY, BASE_URL)
    assert ok_res["models"] == ["maple-probed-1"]
    assert ok_res["probed_url"] == MODELS_URL
    assert ok_res["resolved_base_url"] == BASE_URL

    # Failure returns exact 3-tuple `(None, probed_url, base_url)` — never None.
    sdk.enqueue_error("Network", "enclave unreachable")
    # A transient refresh failure reuses same-key verified IDs instead of dropping the catalog.
    warm_tuple = profile.probe_models(base_url=BASE_URL, api_key=KEY)
    assert warm_tuple == (["maple-probed-1"], MODELS_URL, BASE_URL)
    # Cold failure still returns the exact 3-tuple with None ids.
    from maple_provider import catalog

    catalog.clear_caches()
    sdk.enqueue_error("Network", "enclave unreachable")
    failed_tuple = profile.probe_models(base_url=BASE_URL, api_key=KEY)
    assert failed_tuple == (None, MODELS_URL, BASE_URL)

    sdk.enqueue(json_response(500, {"error": {"message": "upstream err"}}))
    failed_res = hermes_models.probe_api_models(KEY, BASE_URL)
    assert failed_res["models"] is None
    assert failed_res["probed_url"] == MODELS_URL
    assert failed_res["resolved_base_url"] == BASE_URL


def test_profile_catalog_and_validate_requested_model_cold_and_warm(
    profile, sdk, monkeypatch
):
    from hermes_cli import models as hermes_models
    from hermes_cli.models_validate import _profile_catalog, validate_requested_model

    monkeypatch.setattr(hermes_models, "_get_json", pytest.fail)
    monkeypatch.setattr(hermes_models, "fetch_api_models", pytest.fail)

    # Cold (no key): authoritative fallback catalog contains DEFAULT_MODEL.
    monkeypatch.delenv(KEY_ENV, raising=False)
    cold_models, cold_auth = _profile_catalog("maple", BASE_URL)
    assert cold_auth is True
    assert DEFAULT_MODEL in cold_models

    verdict_ok_cold = validate_requested_model(
        DEFAULT_MODEL, "maple", base_url=BASE_URL
    )
    assert verdict_ok_cold["accepted"] is True
    assert verdict_ok_cold["recognized"] is True

    verdict_bad_cold = validate_requested_model(
        "nonexistent-maple-model", "maple", base_url=BASE_URL
    )
    assert verdict_bad_cold["accepted"] is False

    # Warm (with key): live attested model is accepted authoritatively; unknown rejected.
    monkeypatch.setenv(KEY_ENV, KEY)
    for _ in range(3):
        sdk.enqueue(listing(model("maple-warm-live")))
    warm_models, warm_auth = _profile_catalog("maple", BASE_URL)
    assert warm_auth is True
    assert "maple-warm-live" in warm_models

    verdict_ok_warm = validate_requested_model(
        "maple-warm-live", "maple", api_key=KEY, base_url=BASE_URL
    )
    assert verdict_ok_warm["accepted"] is True
    assert verdict_ok_warm["recognized"] is True

    verdict_bad_warm = validate_requested_model(
        "not-in-warm-catalog", "maple", api_key=KEY, base_url=BASE_URL
    )
    assert verdict_bad_warm["accepted"] is False


def test_context_length_cold_1m_and_warm_live_values(profile, sdk):
    from agent.model_metadata import get_model_context_length

    # Cold fallback: 1M context window (avoids generic 256k fallback).
    assert profile.get_model_context_length(DEFAULT_MODEL) == 1048576
    assert (
        get_model_context_length(DEFAULT_MODEL, base_url=BASE_URL, provider="maple")
        == 1048576
    )

    # Warm catalog: respects context_window and max_context_tokens.
    sdk.enqueue(
        listing(
            model("maple-ctx-256", context_window=262144),
            model("maple-ctx-512", context_window=None, max_context_tokens=524288),
        )
    )
    assert profile.fetch_models(api_key=KEY, base_url=BASE_URL) == [
        "maple-ctx-256",
        "maple-ctx-512",
    ]
    assert profile.get_model_context_length("maple-ctx-256") == 262144
    assert profile.get_model_context_length("maple-ctx-512") == 524288
    assert (
        get_model_context_length("maple-ctx-256", base_url=BASE_URL, provider="maple")
        == 262144
    )
    assert (
        get_model_context_length("maple-ctx-512", base_url=BASE_URL, provider="maple")
        == 524288
    )


def test_image_routing_decide_image_input_mode_cold_and_warm(profile, sdk, monkeypatch):
    from agent.image_routing import decide_image_input_mode

    # Ensure models.dev never touches the network during image routing.
    monkeypatch.setattr("agent.models_dev._get_provider_models", lambda *a, **k: None)

    cfg_auto = {"agent": {"image_input_mode": "auto"}}
    cfg_text = {"agent": {"image_input_mode": "text"}}

    # Cold fallback model supports vision -> native routing.
    assert decide_image_input_mode("maple", DEFAULT_MODEL, cfg_auto) == "native"
    assert decide_image_input_mode("maple", DEFAULT_MODEL, cfg_text) == "text"

    # Warm live catalog: vision model -> native, text-only model -> text.
    sdk.enqueue(
        listing(
            model("maple-vl-live", vision=True),
            model("maple-text-live", vision=False),
        )
    )
    profile.fetch_models(api_key=KEY, base_url=BASE_URL)

    assert decide_image_input_mode("maple", "maple-vl-live", cfg_auto) == "native"
    assert decide_image_input_mode("maple", "maple-text-live", cfg_auto) == "text"


def test_reasoning_effort_clamping_mandatory_optional_disabled_and_unknown(
    profile, sdk
):
    # Cold / unknown model -> omits reasoning_effort and supported_reasoning_efforts is None.
    assert profile.supported_reasoning_efforts("maple-unknown") is None
    assert profile.build_api_kwargs_extras(
        model="maple-unknown", reasoning_config={"effort": "high"}
    ) == ({}, {})

    sdk.enqueue(
        listing(
            model(
                "maple-mandatory",
                reasoning=True,
                reasoning_spec={
                    "mandatory": True,
                    "default_enabled": True,
                    "default_effort": "medium",
                    "supported_efforts": ["high", "low", "medium"],
                },
            ),
            model(
                "maple-optional",
                reasoning=True,
                reasoning_spec={
                    "mandatory": False,
                    "default_enabled": True,
                    "default_effort": "medium",
                    "supported_efforts": ["none", "low", "medium", "high"],
                },
            ),
            model(
                "maple-opt-off-default",
                reasoning=True,
                reasoning_spec={
                    "mandatory": False,
                    "default_enabled": False,
                    "default_effort": "low",
                    "supported_efforts": ["low", "high"],
                },
            ),
            model("maple-plain", reasoning=False),
        )
    )
    profile.fetch_models(api_key=KEY, base_url=BASE_URL)

    # Weak -> strong tuple ordering and tri-state vocabulary.
    assert profile.supported_reasoning_efforts("maple-mandatory") == (
        "low",
        "medium",
        "high",
    )
    assert profile.supported_reasoning_efforts("maple-optional") == (
        "none",
        "low",
        "medium",
        "high",
    )
    assert profile.supported_reasoning_efforts("maple-plain") == ()
    assert profile.supported_reasoning_efforts("maple-not-listed") is None

    # Mandatory model: disabling clamps up to weakest enabled effort ("low"), never sends "none".
    assert profile.build_api_kwargs_extras(
        model="maple-mandatory", reasoning_config={"enabled": False}
    ) == ({}, {"reasoning_effort": "low"})
    assert profile.build_api_kwargs_extras(
        model="maple-mandatory", reasoning_config={"effort": "none"}
    ) == ({}, {"reasoning_effort": "low"})
    # Unsupported internal/high levels clamp down to "high" (never send "ultra"/"max").
    assert profile.build_api_kwargs_extras(
        model="maple-mandatory", reasoning_config={"effort": "ultra"}
    ) == ({}, {"reasoning_effort": "high"})
    assert profile.build_api_kwargs_extras(
        model="maple-mandatory", reasoning_config={"effort": "max"}
    ) == ({}, {"reasoning_effort": "high"})
    # Enabled with no explicit effort picks default_effort.
    assert profile.build_api_kwargs_extras(
        model="maple-mandatory", reasoning_config={"enabled": True}
    ) == ({}, {"reasoning_effort": "medium"})

    # Optional model supporting "none": disabling emits top-level reasoning_effort="none".
    assert profile.build_api_kwargs_extras(
        model="maple-optional", reasoning_config={"enabled": False}
    ) == ({}, {"reasoning_effort": "none"})
    assert profile.build_api_kwargs_extras(
        model="maple-optional", reasoning_config={"effort": "minimal"}
    ) == ({}, {"reasoning_effort": "low"})

    # Optional tiers always accept `none` for chat mode even if server list omits it.
    assert profile.build_api_kwargs_extras(
        model="maple-opt-off-default", reasoning_config={"enabled": False}
    ) == ({}, {"reasoning_effort": "none"})

    # Non-reasoning model or unset config -> empty dicts.
    assert profile.build_api_kwargs_extras(
        model="maple-plain", reasoning_config={"effort": "high"}
    ) == ({}, {})
    assert profile.build_api_kwargs_extras(
        model="maple-mandatory", reasoning_config=None
    ) == ({}, {})


def test_aux_and_vision_picks_prefer_free_models_and_never_select_pro_only(
    profile, sdk
):
    # Cold fallback
    assert profile.default_aux_model == DEFAULT_MODEL
    assert profile.resolve_aux_model(vision=False) == DEFAULT_MODEL
    assert profile.resolve_aux_model(vision=True) == DEFAULT_MODEL
    assert profile.default_vision_model() == DEFAULT_MODEL

    # Warm with Pro-only vision first, Free text-only second, Free vision third.
    sdk.enqueue(
        listing(
            model("maple-pro-vision", access="pro", vision=True),
            model("maple-free-fast", access="free", vision=False),
            model("maple-free-vision", access="free", vision=True),
        )
    )
    profile.fetch_models(api_key=KEY, base_url=BASE_URL)
    assert profile.resolve_aux_model(vision=False) == "maple-free-fast"
    assert profile.resolve_aux_model(vision=True) == "maple-free-vision"
    assert profile.default_vision_model() == "maple-free-vision"

    # Warm with ONLY Pro models -> must fall back to static Free default, never pick Pro.
    catalog.clear_caches()
    sdk.enqueue(
        listing(
            model("maple-pro-only-a", access="pro", vision=True),
            model("maple-pro-only-b", access="pro", vision=False),
        )
    )
    profile.fetch_models(api_key=KEY, base_url=BASE_URL)
    assert profile.resolve_aux_model(vision=False) == DEFAULT_MODEL
    assert profile.resolve_aux_model(vision=True) == DEFAULT_MODEL
    assert profile.default_vision_model() == DEFAULT_MODEL


def test_doctor_connectivity_skips_raw_models_probe_for_maple(profile, monkeypatch):
    from hermes_cli import doctor_connectivity as dc

    dc._APIKEY_PROVIDERS_CACHE = None
    monkeypatch.setattr(httpx, "get", pytest.fail)

    rows = dc._build_apikey_providers_list()
    maple_rows = [row for row in rows if row[0] == profile.display_name]
    assert len(maple_rows) == 1
    pname, env_vars, default_url, _base_env, supports_hc = maple_rows[0]
    assert env_vars == (KEY_ENV,)
    assert default_url == MODELS_URL
    assert supports_hc is False

    result = dc._probe_apikey_provider(
        pname, env_vars, default_url, _base_env, supports_hc
    )
    assert result.issues == []
    assert result.lines
    assert "key configured" in result.lines[0][2].lower()


def test_raw_probe_boundary_hostname_models_url_and_zero_network_egress(
    profile, sdk, monkeypatch
):
    monkeypatch.setattr(socket, "create_connection", pytest.fail)
    monkeypatch.setattr(urllib.request, "urlopen", pytest.fail)

    assert profile.get_hostname() == "maple.invalid"

    # models_url `/maple/models` works through HermesMapleTransport -> `/v1/models`.
    sdk.enqueue(listing(model("maple-via-models-url")))
    transport = HermesMapleTransport()
    with httpx.Client(transport=transport) as client:
        resp = client.get(MODELS_URL, headers={"Authorization": f"Bearer {KEY}"})
    assert resp.status_code == 200
    assert sdk.requests[-1].path == "/v1/models"

    # Unknown raw URL on `.invalid` fails closed as Config without any socket egress.
    with pytest.raises(MapleConfigError) as exc_info:
        transport.handle_request(
            httpx.Request(
                "GET",
                "https://maple.invalid/v1/raw-probe",
                headers={"Authorization": f"Bearer {KEY}"},
            )
        )
    assert exc_info.value.maple_kind == "Config"


def test_reasoning_toggle_and_optional_none_rt2(profile, sdk, monkeypatch):
    sdk.enqueue(
        listing(
            model(
                "deepseek-optional",
                reasoning=True,
                reasoning_spec={
                    "mandatory": False,
                    "default_enabled": True,
                    "default_effort": "high",
                    "supported_efforts": ["low", "high", "xhigh", "max"],
                },
            ),
            model(
                "gemma-toggle",
                reasoning=True,
                reasoning_spec={
                    "mandatory": False,
                    "default_enabled": False,
                    "supported_efforts": [],
                },
            ),
        )
    )
    profile.fetch_models()
    assert profile.build_api_kwargs_extras(
        model="deepseek-optional", reasoning_config={"enabled": False}
    )[1] == {"reasoning_effort": "none"}
    assert profile.build_api_kwargs_extras(
        model="deepseek-optional", reasoning_config={"enabled": True}
    )[1] == {"reasoning_effort": "high"}
    # Toggle model (Gemma): disabling sends none, enabling without effort sends medium, explicit effort passes.
    assert profile.build_api_kwargs_extras(
        model="gemma-toggle", reasoning_config={"enabled": False}
    )[1] == {"reasoning_effort": "none"}
    assert profile.build_api_kwargs_extras(
        model="gemma-toggle", reasoning_config={"enabled": True}
    )[1] == {"reasoning_effort": "medium"}
    assert profile.build_api_kwargs_extras(
        model="gemma-toggle", reasoning_config={"enabled": True, "effort": "high"}
    )[1] == {"reasoning_effort": "high"}


def test_metadata_retained_past_ttl_and_cleared_with_key_rt2(profile, sdk, monkeypatch):
    from agent.image_routing import decide_image_input_mode

    sdk.enqueue(listing(model("glm-5-3", vision=False, context_window=262144)))
    profile.fetch_models()
    assert profile.get_model_context_length("glm-5-3") == 262144
    monkeypatch.setattr(catalog.time, "monotonic", lambda: 10_000.0)
    assert profile.get_model_context_length("glm-5-3") == 262144
    assert decide_image_input_mode("maple", "glm-5-3", {}) == "text"
    # failed refresh keeps verified same-key metadata
    sdk.enqueue_error("Network", "transient")
    assert profile.fetch_models() == ["glm-5-3"]
    assert profile.get_model_context_length("glm-5-3") == 262144
    # clearing key drops metadata to cold fallback
    monkeypatch.delenv(KEY_ENV, raising=False)
    assert catalog.get_model_capabilities() == catalog.COLD_MODEL_CAPABILITIES


def test_validate_rejects_malformed_200_and_empty_data_rt2(profile, sdk):
    for bad in (
        {"object": "list"},
        {"data": "nope"},
        {"error": {"message": "x"}, "data": []},
        {"data": []},
    ):
        sdk.enqueue(json_response(200, bad))
        assert profile.validate_setup_api_key(KEY) is False


def test_cold_default_reasoning_fallback_and_tristate_semantics(profile, monkeypatch):
    # Cold process (no live catalog snapshot, even with API key unset): default model has
    # verified fallback reasoning metadata.
    monkeypatch.delenv(KEY_ENV, raising=False)
    expected_efforts = ("none", "low", "high", "xhigh", "max")
    assert profile.supported_reasoning_efforts(DEFAULT_MODEL) == expected_efforts
    assert profile.supported_reasoning_efforts(f"  {DEFAULT_MODEL}  ") == (
        expected_efforts
    )

    for reasoning_config, expected_effort in (
        ({"effort": "none"}, "none"),
        ("none", "none"),
        ({"effort": "low"}, "low"),
        ({"effort": "medium"}, "low"),
        ({"effort": "high"}, "high"),
        ({"effort": "xhigh"}, "xhigh"),
        ({"effort": "max"}, "max"),
        ({"effort": "minimal"}, "low"),
        ({"effort": "ultra"}, "max"),
        ({"enabled": True}, "high"),
        ({"enabled": False}, "none"),
    ):
        assert profile.build_api_kwargs_extras(
            model=DEFAULT_MODEL, reasoning_config=reasoning_config
        ) == ({}, {"reasoning_effort": expected_effort})

    for unset_config in (None, {}, "default", "auto"):
        assert profile.build_api_kwargs_extras(
            model=DEFAULT_MODEL, reasoning_config=unset_config
        ) == ({}, {})

    # Unknown cold models keep tri-state None / empty kwargs extras.
    assert profile.supported_reasoning_efforts("maple-unknown-cold") is None
    assert profile.build_api_kwargs_extras(
        model="maple-unknown-cold", reasoning_config={"effort": "low"}
    ) == ({}, {})
    assert profile.supported_reasoning_efforts(None) is None
    assert profile.supported_reasoning_efforts("") is None

    # Models known cold to be explicitly non-reasoning stay () / ({}, {}).
    monkeypatch.setitem(
        catalog.COLD_REASONING_SPECS, "maple-cold-nonreasoning-spec", None
    )
    assert profile.supported_reasoning_efforts("maple-cold-nonreasoning-spec") == ()
    assert profile.build_api_kwargs_extras(
        model="maple-cold-nonreasoning-spec", reasoning_config={"effort": "high"}
    ) == ({}, {})

    monkeypatch.setitem(
        catalog.COLD_MODEL_CAPABILITIES,
        "maple-cold-nonreasoning-cap",
        {"supports_reasoning": False},
    )
    assert profile.supported_reasoning_efforts("maple-cold-nonreasoning-cap") == ()
    assert profile.build_api_kwargs_extras(
        model="maple-cold-nonreasoning-cap", reasoning_config={"effort": "high"}
    ) == ({}, {})


def test_warm_live_catalog_overrides_cold_reasoning_fallback(profile, sdk):
    assert profile.supported_reasoning_efforts(DEFAULT_MODEL) == (
        "none",
        "low",
        "high",
        "xhigh",
        "max",
    )

    # Live catalog with different tiers + mandatory=True overrides cold fallback.
    sdk.enqueue(
        listing(
            model(
                DEFAULT_MODEL,
                reasoning=True,
                reasoning_spec={
                    "mandatory": True,
                    "default_enabled": True,
                    "default_effort": "medium",
                    "supported_efforts": ["low", "medium"],
                },
            )
        )
    )
    assert profile.fetch_models(api_key=KEY, base_url=BASE_URL) == [DEFAULT_MODEL]
    assert profile.supported_reasoning_efforts(DEFAULT_MODEL) == ("low", "medium")
    assert profile.build_api_kwargs_extras(
        model=DEFAULT_MODEL, reasoning_config={"enabled": False}
    ) == ({}, {"reasoning_effort": "low"})
    assert profile.build_api_kwargs_extras(
        model=DEFAULT_MODEL, reasoning_config={"effort": "xhigh"}
    ) == ({}, {"reasoning_effort": "medium"})
    assert profile.build_api_kwargs_extras(
        model=DEFAULT_MODEL, reasoning_config={"enabled": True}
    ) == ({}, {"reasoning_effort": "medium"})

    # Live catalog marking default model non-reasoning overrides cold fallback with () / ({}, {}).
    sdk.enqueue(listing(model(DEFAULT_MODEL, reasoning=False)))
    assert profile.fetch_models(api_key=KEY, base_url=BASE_URL) == [DEFAULT_MODEL]
    assert profile.supported_reasoning_efforts(DEFAULT_MODEL) == ()
    assert profile.build_api_kwargs_extras(
        model=DEFAULT_MODEL, reasoning_config={"effort": "low"}
    ) == ({}, {})
    assert profile.build_api_kwargs_extras(
        model=DEFAULT_MODEL, reasoning_config={"enabled": False}
    ) == ({}, {})

    # Live catalog omitting the default model stays authoritative (unknown -> None).
    sdk.enqueue(listing(model("maple-live-other", reasoning=False)))
    assert profile.fetch_models(api_key=KEY, base_url=BASE_URL) == ["maple-live-other"]
    assert profile.supported_reasoning_efforts(DEFAULT_MODEL) is None
    assert profile.build_api_kwargs_extras(
        model=DEFAULT_MODEL, reasoning_config={"effort": "low"}
    ) == ({}, {})

    # Clearing caches restores cold fallback for the default model.
    profile.invalidate_catalog_cache()
    assert profile.supported_reasoning_efforts(DEFAULT_MODEL) == (
        "none",
        "low",
        "high",
        "xhigh",
        "max",
    )
    assert profile.build_api_kwargs_extras(
        model=DEFAULT_MODEL, reasoning_config={"effort": "none"}
    ) == ({}, {"reasoning_effort": "none"})


def test_cold_reasoning_effort_sent_in_outgoing_request_seam(profile, sdk):
    from agent.transports.chat_completions import ChatCompletionsTransport

    transport = ChatCompletionsTransport()
    client = profile.create_client(api_key=KEY)
    messages = [{"role": "user", "content": "ping"}]

    cases = (
        (DEFAULT_MODEL, {"effort": "none"}, "none"),
        (DEFAULT_MODEL, {"effort": "low"}, "low"),
        (DEFAULT_MODEL, None, None),
        ("maple-unknown-cold", {"effort": "low"}, None),
    )

    for model_id, reasoning_config, expected_wire_effort in cases:
        sdk.enqueue_json(chat_completion_payload("ok", model_id=model_id))
        api_kwargs = transport.build_kwargs(
            model=model_id,
            messages=messages,
            provider_profile=profile,
            provider_name="maple",
            base_url=BASE_URL,
            reasoning_config=reasoning_config,
        )
        resp = client.chat.completions.create(**api_kwargs)
        assert resp.choices[0].message.content == "ok"

        body = json.loads(sdk.requests[-1].body.decode("utf-8"))
        if expected_wire_effort is None:
            assert "reasoning_effort" not in body
        else:
            assert body["reasoning_effort"] == expected_wire_effort

    # Every call stayed cold: zero /v1/models fetches occurred.
    assert [(r.method, r.path) for r in sdk.requests] == [
        ("POST", "/v1/chat/completions"),
    ] * len(cases)
