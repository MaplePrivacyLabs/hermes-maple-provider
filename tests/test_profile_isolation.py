import fake_maple_sdk
import fake_maple_sdk as f
import pytest
from fixtures.support import listing

from maple_provider import catalog, paths, sessions
from maple_provider.transport import MapleConfigError


def test_two_profiles_isolated(profile, monkeypatch, tmp_path):
    f.MapleClient()
    created = []

    def factory(**kwargs):
        c = f.MapleClient(**kwargs)
        created.append(c)
        return c

    monkeypatch.setenv("MAPLE_SDK_BACKEND", "https://enclave.secretgpt.ai")
    monkeypatch.setenv("MAPLE_SDK_PCR0_ENV", "development")
    sessions.set_sdk_factory(factory)
    sessions.reset_sessions()
    catalog.clear_caches()
    home_a = tmp_path / "a"
    home_a.mkdir()
    home_b = tmp_path / "b"
    home_b.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home_a))
    a1 = sessions.get_client()
    a2 = sessions.get_client()
    assert a1 is a2 and len(created) == 1
    da = paths.get_data_dir()
    assert str(home_a) in str(da)
    c1 = created[0]
    c1.enqueue_json(listing())
    monkeypatch.setenv("MAPLE_HERMES_API_KEY", "maple-test-key-A")
    profile.fetch_models()
    assert (
        len(c1.requests) == 1
        and c1.requests[-1].base_url == "https://enclave.secretgpt.ai"
    )
    monkeypatch.setenv("HERMES_HOME", str(home_b))
    b = sessions.get_client()
    assert b is not a1 and len(created) == 2
    db = paths.get_data_dir()
    assert str(home_b) in str(db) and str(db) != str(da)
    b.enqueue_json(listing())
    monkeypatch.setenv("MAPLE_HERMES_API_KEY", "maple-test-key-B")
    profile.fetch_models()
    assert b.requests[-1].api_key == "maple-test-key-B"
    assert c1.requests[-1].api_key == "maple-test-key-A"
    sessions.set_sdk_factory(None)
    sessions.reset_sessions()
    catalog.clear_caches()


def test_backend_env_strict_and_loopback_false(profile, sdk, monkeypatch):
    made = []

    def factory(**kw):
        made.append(fake_maple_sdk.MapleClient(**kw))
        return made[-1]

    sessions.reset_sessions()
    sessions.set_sdk_factory(factory)
    monkeypatch.setenv("MAPLE_SDK_BACKEND", "http://127.0.0.1:9")
    with pytest.raises(MapleConfigError) as e:
        sessions.get_client()
    assert "https" in str(e.value).lower()
    monkeypatch.setenv("MAPLE_SDK_BACKEND", "https://enclave.secretgpt.ai")
    monkeypatch.setenv("MAPLE_SDK_PCR0_ENV", "nonsense")
    with pytest.raises(MapleConfigError):
        sessions.get_client()
    monkeypatch.setenv("MAPLE_SDK_PCR0_ENV", "development")
    sessions.reset_sessions()
    c = sessions.get_client()
    assert c.allow_insecure_loopback is False and c.pcr0_env == "development"
