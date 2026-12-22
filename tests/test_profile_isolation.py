"""Multi-profile isolation, session singletons, key separation, and backend URL/PCR policy tests."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fakes.fake_maple_sdk import FakeMapleSDK, MapleClient
from fixtures.support import (
    BASE_URL,
    DEFAULT_MODEL,
    KEY,
    KEY_ENV,
    chat_completion_payload,
    listing,
    model,
)

from maple_provider import catalog, paths, sessions
from maple_provider.transport import MapleConfigError


def test_plugin_data_dir_resolves_dynamically_per_hermes_home(
    tmp_path: Path, monkeypatch
):
    home_a = tmp_path / "profile-a"
    home_b = tmp_path / "profile-b"
    home_a.mkdir()
    home_b.mkdir()

    monkeypatch.setenv("HERMES_HOME", str(home_a))
    dir_a = paths.get_data_dir()
    assert dir_a == home_a / "plugin-data" / "maple-provider"
    assert dir_a.is_dir()

    monkeypatch.setenv("HERMES_HOME", str(home_b))
    dir_b = paths.get_data_dir()
    assert dir_b == home_b / "plugin-data" / "maple-provider"
    assert dir_b.is_dir()
    assert dir_a != dir_b

    # Switching back resolves profile A again without stale caching.
    monkeypatch.setenv("HERMES_HOME", str(home_a))
    assert paths.get_data_dir() == dir_a


def test_two_profiles_and_two_keys_isolate_sessions_caches_and_auth(
    profile, tmp_path: Path, monkeypatch
):
    home_a = tmp_path / "hermes-a"
    home_b = tmp_path / "hermes-b"
    home_a.mkdir()
    home_b.mkdir()

    key_a = "maple-test-key-profile-a"
    key_b = "maple-test-key-profile-b"

    created: list[tuple[Path, dict[str, Any], MapleClient]] = []

    def _recording_factory(**kwargs: Any) -> MapleClient:
        client = MapleClient(**kwargs)
        created.append((paths.get_data_dir(), dict(kwargs), client))
        return client

    sessions.set_sdk_factory(_recording_factory)

    # Profile A
    monkeypatch.setenv("HERMES_HOME", str(home_a))
    monkeypatch.setenv(KEY_ENV, key_a)
    sdk_a = sessions.get_client()
    sdk_a.enqueue(listing(model("maple-profile-a-model", context_window=333333)))
    sdk_a.enqueue_json(chat_completion_payload("reply-a"))

    assert profile.fetch_models(api_key=key_a, base_url=BASE_URL) == [
        "maple-profile-a-model"
    ]
    client_a = profile.create_client(api_key=key_a)
    res_a = client_a.chat.completions.create(
        model="maple-profile-a-model",
        messages=[{"role": "user", "content": "from a"}],
    )
    assert res_a.choices[0].message.content == "reply-a"
    assert profile.get_model_context_length("maple-profile-a-model") == 333333
    assert sessions.get_client() is sdk_a

    # Profile B
    monkeypatch.setenv("HERMES_HOME", str(home_b))
    monkeypatch.setenv(KEY_ENV, key_b)
    sdk_b = sessions.get_client()
    assert sdk_b is not sdk_a
    assert profile.get_model_context_length("maple-profile-a-model") is None
    assert set(profile.model_capabilities.keys()) == {DEFAULT_MODEL}

    sdk_b.enqueue(listing(model("maple-profile-b-model", context_window=444444)))
    sdk_b.enqueue_json(chat_completion_payload("reply-b"))

    assert profile.fetch_models(api_key=key_b, base_url=BASE_URL) == [
        "maple-profile-b-model"
    ]
    client_b = profile.create_client(api_key=key_b)
    res_b = client_b.chat.completions.create(
        model="maple-profile-b-model",
        messages=[{"role": "user", "content": "from b"}],
    )
    assert res_b.choices[0].message.content == "reply-b"
    assert profile.get_model_context_length("maple-profile-b-model") == 444444
    assert profile.get_model_context_length("maple-profile-a-model") is None

    # Switching back to Profile A reuses sdk_a and restores A's isolated catalog.
    monkeypatch.setenv("HERMES_HOME", str(home_a))
    monkeypatch.setenv(KEY_ENV, key_a)
    assert sessions.get_client() is sdk_a
    assert profile.get_model_context_length("maple-profile-a-model") == 333333
    assert profile.get_model_context_length("maple-profile-b-model") is None

    # Verify factory creation count, per-profile auth separation, and allow_insecure_loopback=False.
    assert len(created) == 2
    assert created[0][0] != created[1][0]
    assert all(kw["allow_insecure_loopback"] is False for _, kw, _ in created)
    assert [r.api_key for r in sdk_a.requests] == [key_a, key_a]
    assert [r.api_key for r in sdk_b.requests] == [key_b, key_b]


def test_two_keys_in_same_profile_never_share_auth_or_catalog_cache(
    profile, sdk, monkeypatch
):
    key_1 = "maple-test-key-same-profile-1"
    key_2 = "maple-test-key-same-profile-2"

    c1 = profile.create_client(api_key=key_1)
    c2 = profile.create_client(api_key=key_2)

    sdk.enqueue_json(chat_completion_payload("for-key-1"))
    sdk.enqueue_json(chat_completion_payload("for-key-2"))
    assert (
        c1.chat.completions.create(model=DEFAULT_MODEL, messages=[])
        .choices[0]
        .message.content
        == "for-key-1"
    )
    assert (
        c2.chat.completions.create(model=DEFAULT_MODEL, messages=[])
        .choices[0]
        .message.content
        == "for-key-2"
    )
    assert [r.api_key for r in sdk.requests] == [key_1, key_2]

    # Catalog metadata cached under key_1 is invisible when key_2 is active.
    monkeypatch.setenv(KEY_ENV, key_1)
    sdk.enqueue(listing(model("maple-key1-only", context_window=777777)))
    assert profile.fetch_models(api_key=key_1, base_url=BASE_URL) == ["maple-key1-only"]
    assert profile.get_model_context_length("maple-key1-only") == 777777

    monkeypatch.setenv(KEY_ENV, key_2)
    assert profile.get_model_context_length("maple-key1-only") is None
    sdk.enqueue(listing(model("maple-key2-only", context_window=888888)))
    assert profile.fetch_models(api_key=key_2, base_url=BASE_URL) == ["maple-key2-only"]
    assert profile.get_model_context_length("maple-key2-only") == 888888
    assert profile.get_model_context_length("maple-key1-only") is None


def test_backend_env_defaults_dev_pair_and_always_disallows_insecure_loopback(
    monkeypatch,
):
    recorded: list[dict[str, Any]] = []

    def _factory(**kwargs: Any) -> MapleClient:
        recorded.append(dict(kwargs))
        return MapleClient(**kwargs)

    sessions.set_sdk_factory(_factory)

    # Default prod backend
    assert sessions.resolve_backend_config() == (
        "https://enclave.trymaple.ai",
        "production",
    )
    prod_client = sessions.get_client()
    assert recorded[-1] == {
        "base_url": "https://enclave.trymaple.ai",
        "pcr0_env": "production",
        "allow_insecure_loopback": False,
    }

    # Hidden debug dev pair creates a separate singleton and still enforces allow_insecure_loopback=False.
    monkeypatch.setenv("MAPLE_SDK_BACKEND", "https://enclave.secretgpt.ai/")
    monkeypatch.setenv("MAPLE_SDK_PCR0_ENV", "development")
    assert sessions.resolve_backend_config() == (
        "https://enclave.secretgpt.ai",
        "development",
    )
    dev_client = sessions.get_client()
    assert dev_client is not prod_client
    assert recorded[-1] == {
        "base_url": "https://enclave.secretgpt.ai",
        "pcr0_env": "development",
        "allow_insecure_loopback": False,
    }


@pytest.mark.parametrize(
    ("backend", "pcr0"),
    [
        ("http://enclave.secretgpt.ai", "development"),
        ("http://127.0.0.1:8080", "development"),
        ("http://localhost:8080", "development"),
        ("http://[::1]:8080", "development"),
        ("ftp://enclave.trymaple.ai", "production"),
        ("not-a-url", "production"),
        ("https://user:pass@enclave.trymaple.ai", "production"),
        ("https://enclave.trymaple.ai", "staging"),
    ],
)
def test_invalid_backend_url_or_pcr0_env_rejected(monkeypatch, backend: str, pcr0: str):
    monkeypatch.setenv("MAPLE_SDK_BACKEND", backend)
    monkeypatch.setenv("MAPLE_SDK_PCR0_ENV", pcr0)

    with pytest.raises(MapleConfigError) as exc_info:
        sessions.resolve_backend_config()
    assert exc_info.value.maple_kind == "Config"


def test_reset_sessions_sys_modules_fallback_and_maple_api_key_ignored(monkeypatch):
    # sys.modules["maple_provider_native"] injection works identically when set_sdk_factory(None).
    sessions.set_sdk_factory(None)
    FakeMapleSDK.reset()
    monkeypatch.setitem(sys.modules, "maple_provider_native", FakeMapleSDK)

    c1 = sessions.get_client()
    assert isinstance(c1, MapleClient)
    assert c1.allow_insecure_loopback is False
    assert sessions.get_client() is c1

    # reset_sessions() clears the singleton table.
    sessions.reset_sessions()
    c2 = sessions.get_client()
    assert c2 is not c1

    # MAPLE_API_KEY (non-Hermes key) is never read by resolve_api_key().
    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.setenv("MAPLE_API_KEY", "maple-test-key-wrong-env")
    assert sessions.resolve_api_key() == ""

    # Explicit key wins over env.
    monkeypatch.setenv(KEY_ENV, KEY)
    assert (
        sessions.resolve_api_key("maple-test-key-override") == "maple-test-key-override"
    )
    assert catalog.get_model_capabilities()[DEFAULT_MODEL]["context_window"] == 1048576
