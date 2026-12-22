"""Pytest configuration and shared fixtures for the Maple Hermes provider plugin."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent

for _path in (str(REPO_ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from fakes.fake_maple_sdk import FakeMapleSDK  # noqa: E402
from fixtures.support import KEY, KEY_ENV, RecordingFakeClient, install_fake_sdk  # noqa: E402


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip pytest's root Package.setup() on the Hermes plugin root `__init__.py`.

    Hermes loads plugin directories via `spec_from_file_location(..., submodule_search_locations=[root])`
    so root `__init__.py` uses relative imports (`from .maple_provider...`), which fail if pytest
    imports `<root>/__init__.py` directly as a top-level `__init__` module during package setup.
    """
    seen: set[int] = set()
    for item in items:
        for node in item.listchain():
            if id(node) in seen:
                continue
            seen.add(id(node))
            if isinstance(node, pytest.Package) and node.path == REPO_ROOT:
                node.setup = lambda: None  # type: ignore[method-assign]


@pytest.fixture
def repo_root() -> Path:
    """Return the root directory of the `hermes-maple-provider` plugin checkout."""
    return REPO_ROOT


@pytest.fixture(autouse=True)
def isolated_hermes_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate every test to a fresh temporary `HERMES_HOME` and clean Maple/Hermes state."""
    from maple_provider import catalog, sessions

    hermes_home = tmp_path / "hermes-home"
    hermes_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv(KEY_ENV, KEY)
    for var in (
        "HERMES_PROFILE",
        "MAPLE_SDK_BACKEND",
        "MAPLE_SDK_PCR0_ENV",
        "OPENAI_API_KEY",
        "MAPLE_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)

    catalog.clear_caches()
    sessions.reset_sessions()
    sessions.set_sdk_factory(None)
    FakeMapleSDK.reset()

    yield hermes_home

    catalog.clear_caches()
    sessions.reset_sessions()
    sessions.set_sdk_factory(None)
    FakeMapleSDK.reset()

    if "hermes_cli.doctor_connectivity" in sys.modules:
        sys.modules["hermes_cli.doctor_connectivity"]._APIKEY_PROVIDERS_CACHE = None
    if "hermes_cli.models" in sys.modules:
        sys.modules["hermes_cli.models"]._probe_neg_cache.clear()


@pytest.fixture
def profile():
    """Return the registered `MapleProfile` singleton in Hermes's provider registry."""
    from providers import register_provider

    from maple_provider.profile import profile as maple_profile

    register_provider(maple_profile)
    return maple_profile


@pytest.fixture
def sdk() -> RecordingFakeClient:
    """Install a fresh fake `MapleClient` factory that records all requests for this test."""
    client = RecordingFakeClient()
    # Keep ambient env state set by earlier fixtures (e.g. `wizard` deleting KEY_ENV).
    install_fake_sdk(client, monkeypatch=None, api_key=None)
    return client


@pytest.fixture
def setup(profile, sdk: RecordingFakeClient) -> RecordingFakeClient:
    """Combined convenience fixture registering `maple` and yielding the recording fake client."""
    del profile
    return sdk
