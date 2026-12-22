"""Fixtures: Hermes 1.0.6 profile registration + FakeMapleSDK session."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parent
_ROOT = _TESTS.parent
for p in (str(_ROOT), str(_TESTS), str(_TESTS / "fakes")):
    if p not in sys.path:
        sys.path.insert(0, p)

import fake_maple_sdk as fake_sdk  # noqa: E402


class _RepoRootIsNotATestPackage:
    """Repo root is the plugin package (relative imports); don't import it as top-level test pkg."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == _ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("maple-repo-root"):
        config.pluginmanager.register(_RepoRootIsNotATestPackage(), "maple-repo-root")


@pytest.fixture(autouse=True)
def _isolated_hermes_home(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("MAPLE_HERMES_API_KEY", raising=False)
    return home


@pytest.fixture
def profile(monkeypatch):
    monkeypatch.delenv("MAPLE_SDK_BACKEND", raising=False)
    monkeypatch.delenv("MAPLE_SDK_PCR0_ENV", raising=False)
    from providers import register_provider

    from maple_provider.profile import profile as p

    register_provider(p)
    return p


@pytest.fixture
def sdk(profile, monkeypatch):
    from maple_provider import catalog, sessions

    fake_sdk.FakeMapleSDK.reset()
    client = fake_sdk.MapleClient()
    sessions.reset_sessions()
    catalog.clear_caches()
    sessions.set_sdk_factory(lambda **kwargs: client)
    yield client
    sessions.set_sdk_factory(None)
    sessions.reset_sessions()
    catalog.clear_caches()
