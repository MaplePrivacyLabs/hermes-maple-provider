from agent.image_routing import decide_image_input_mode
from fixtures.support import BASE_URL, KEY, listing, model
from hermes_cli.models_validate import _profile_catalog, validate_requested_model

from maple_provider import catalog


def test_filter_ids_caps_context(profile, sdk, monkeypatch):
    monkeypatch.setenv("MAPLE_HERMES_API_KEY", KEY)
    sdk.enqueue_json(
        listing(
            model("deepseek-v4-1-flash-1214", context_window=1048576),
            model("text-only", vision=False, context_window=128000),
            model("no-tools", tool_use=False),
            model("embed-1", tasks=("embed",)),
            model("auto:fast"),
        )
    )
    ids = profile.fetch_models(api_key=KEY)
    assert ids == ["deepseek-v4-1-flash-1214", "text-only"]
    assert profile.get_model_context_length("deepseek-v4-1-flash-1214") == 1048576
    caps = profile.model_capabilities
    assert caps["deepseek-v4-1-flash-1214"]["supports_vision"] is True
    assert caps["text-only"]["supports_vision"] is False
    assert sdk.requests[-1].path == "/v1/models"
    assert decide_image_input_mode("maple", "deepseek-v4-1-flash-1214", {}) == "native"
    assert decide_image_input_mode("maple", "text-only", {}) == "text"


def test_cold_fallback_catalog_and_context(profile, sdk):
    # no live fetch: cold caps + fallback_models keep native vision & 1M context
    catalog.clear_caches()
    assert profile.get_model_context_length("deepseek-v4-1-flash-1214") == 1048576
    assert decide_image_input_mode("maple", "deepseek-v4-1-flash-1214", {}) == "native"
    cat, authoritative = _profile_catalog("maple")
    assert "deepseek-v4-1-flash-1214" in cat and authoritative is True
    # validate: unknown model rejects via authoritative catalog with no raw HTTP listing
    sdk.enqueue_json(listing())
    verdict = validate_requested_model(
        "unknown-model-x", "maple", api_key=KEY, base_url=BASE_URL
    )
    assert verdict.get("accepted") is False
    assert sdk.requests == []  # cold authoritative catalog rejects locally, no network


def test_probe_failure_tuple_and_validator(profile, sdk):
    sdk.enqueue_error("Network")
    got = profile.probe_models(base_url=BASE_URL, api_key=KEY)
    assert got == (None, "https://maple.invalid/maple/models", BASE_URL)
    sdk.enqueue_json(listing())
    assert profile.validate_setup_api_key(KEY) is True
    assert sdk.requests[-1].api_key == KEY
    # 401 -> false
    sdk.enqueue_json({"error": {"message": "bad"}}, status=401)
    assert profile.validate_setup_api_key("maple-test-key-bad") is False


def test_reasoning_clamp_and_aux_pick(profile, sdk, monkeypatch):
    monkeypatch.setenv("MAPLE_HERMES_API_KEY", KEY)
    sdk.enqueue_json(
        listing(
            model("glm-pro", access="pro"),
            model("deepseek-v4-1-flash", access="free"),
            model(
                "deepseek-v4-1-flash-1214",
                access="free",
                supported_efforts=("low", "medium", "high"),
            ),
        )
    )
    profile.fetch_models(api_key=KEY)
    assert profile.resolve_aux_model() == "deepseek-v4-1-flash-1214"
    assert profile.default_vision_model() == "deepseek-v4-1-flash-1214"
    _, extra = profile.build_api_kwargs_extras(
        reasoning_config={"enabled": True, "effort": "ultra"},
        model="deepseek-v4-1-flash-1214",
    )
    assert extra == {"reasoning_effort": "high"}
    _, extra = profile.build_api_kwargs_extras(
        reasoning_config={"enabled": True, "effort": "nonsense"},
        model="deepseek-v4-1-flash-1214",
    )
    assert extra == {"reasoning_effort": "medium"}
    assert (
        profile.build_api_kwargs_extras(
            reasoning_config={"enabled": True}, model="unknown"
        )[1]
        == {}
    )


def test_doctor_skips_probe(profile, sdk):
    assert profile.supports_health_check is False
    assert profile.hostname == "maple.invalid" and profile.hostnames == (
        "maple.invalid",
    )
    assert profile.get_hostname() == "maple.invalid"
    assert profile.supports_model_listing is True and profile.strict_client is True


def test_reasoning_optional_none_and_toggle(profile, sdk, monkeypatch):
    monkeypatch.setenv("MAPLE_HERMES_API_KEY", KEY)
    sdk.enqueue_json(
        listing(
            model(
                "deepseek-v4-1-flash-1214",
                supported_efforts=("low", "high", "xhigh", "max"),
                mandatory=False,
                default_effort="high",
            ),
            model(
                "gemma-toggle",
                supported_efforts=(),
                mandatory=False,
                default_enabled=False,
            ),
        )
    )
    profile.fetch_models()
    # optional tiers omit "none" in server list but backend accepts none to disable
    assert profile.build_api_kwargs_extras(
        reasoning_config={"enabled": False}, model="deepseek-v4-1-flash-1214"
    )[1] == {"reasoning_effort": "none"}
    assert profile.build_api_kwargs_extras(
        reasoning_config={"enabled": True}, model="deepseek-v4-1-flash-1214"
    )[1] == {"reasoning_effort": "high"}
    # toggle model: enable emits medium, disable emits none
    assert profile.build_api_kwargs_extras(
        reasoning_config={"enabled": False}, model="gemma-toggle"
    )[1] == {"reasoning_effort": "none"}
    assert profile.build_api_kwargs_extras(
        reasoning_config={"enabled": True}, model="gemma-toggle"
    )[1] == {"reasoning_effort": "medium"}
    assert profile.build_api_kwargs_extras(
        reasoning_config={"enabled": True, "effort": "high"}, model="gemma-toggle"
    )[1] == {"reasoning_effort": "high"}


def test_metadata_survives_ttl_and_clears_everything(profile, sdk, monkeypatch):
    monkeypatch.setenv("MAPLE_HERMES_API_KEY", KEY)
    import maple_provider.catalog as c

    sdk.enqueue_json(listing(model("glm-5-3", vision=False, context_window=262144)))
    profile.fetch_models()
    assert profile.get_model_context_length("glm-5-3") == 262144
    monkeypatch.setattr(c.time, "monotonic", lambda: 10_000.0)
    assert profile.get_model_context_length("glm-5-3") == 262144
    assert decide_image_input_mode("maple", "glm-5-3", {}) == "text"
    # expired + failed refresh keeps same-key metadata
    sdk.enqueue_error("Network")
    assert profile.fetch_models() == ["glm-5-3"]
    assert profile.get_model_context_length("glm-5-3") == 262144
    # clearing key removes unkeyed latest fallback
    monkeypatch.delenv("MAPLE_HERMES_API_KEY", raising=False)
    assert c.get_model_capabilities() == c.COLD_MODEL_CAPABILITIES


def test_validate_rejects_malformed_200(profile, sdk):
    for bad in (
        {},
        {"foo": 1},
        {"data": "no"},
        {"error": {"message": "x"}, "data": listing()["data"]},
        [],
    ):
        sdk.enqueue_json(bad)
        assert profile.validate_setup_api_key(KEY) is False
