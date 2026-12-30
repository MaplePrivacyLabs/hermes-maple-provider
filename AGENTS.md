# hermes-maple-provider — agent guide

V0.3 pure-Python model-provider plugin for Hermes `>=1.0.6`: `maple.invalid` sentinel + `HermesMapleTransport` over upstream `maple-sdk>=0.1,<0.2` (`import maple_sdk`, zero runtime Python deps, published from `MaplePrivacyLabs/Maple` `sdk/python`; `0.1.0` pending PyPI publication). Attestation and Transport V2 encryption run in process. No embedded Rust/maturin/`cargo-deny`, no plugin PyPI publish workflow, no proxy, no ports, no Work card.

## Environment
- Repo-relative workflow: follow `RUNBOOK.md` (fresh Hermes 1.0.6 env in `/tmp/hermes-venv`, local `maple-sdk` wheel via `UV_FIND_LINKS` before PyPI publication, normal PyPI install after).
- Source pins: Hermes `v1.0.6` (`b32b851`) + `main`; spec/implementation record in `MaplePrivacyLabs/code-docs` `research/hermes-maple-plugin/`; frozen contract `CONTRACT.md`; fake SDK `tests/fakes/fake_maple_sdk.py`; loopback peer `tests/fixtures/maple_sdk_loopback.py` (copied from `MaplePrivacyLabs/Maple` `sdk/python/tests/conftest.py`); release plan `RUNBOOK.md`.
- Upstream SDK publishing belongs to `MaplePrivacyLabs/Maple` (`.github/workflows/sdk-publish-pypi.yml`, environment `sdk-pypi`).

## Rules
- Relative imports only in `__init__.py` / `maple_provider/*` (Hermes loads under `python -P`).
- Public Hermes imports only (`plugin_api.json`): `providers`, `providers.base`, `plugins.plugin_storage`, `agent.secret_scope`, `agent.reasoning_effort:clamp_effort`, `hermes_cli.model_setup`, `hermes_cli.auth_model_picker:prompt_model_selection`, `hermes_cli.config`, `hermes_cli.setup:prompt`. No `agent.error_classifier` import; return string reasons.
- Scanner-safe test keys: `maple-test-key-*` (never `sk-`/`ghp_`/`AKIA`); never read `.env` directly.
- `classify_api_error` never returns `None`; every row `should_fallback=False`, `should_rotate_credential=False`.
- `pyproject.toml`: `[project]` only (no `build-system` / dev dependency groups); test deps live in `requirements-dev.txt`.
- Plugin tests: `/tmp/hermes-venv/bin/python -m pytest -q tests` (131 fake/seam + 1 live loopback when `maple_sdk` + `cryptography>=47` installed); lint `/tmp/hermes-venv/bin/ruff check .`; fake self-test `/tmp/hermes-venv/bin/python tests/fakes/fake_maple_sdk.py`; mandatory loopback `MAPLE_REQUIRE_LIVE_WHEEL=1 /tmp/hermes-venv/bin/python -m pytest -q -rs tests/test_live_wheel_loopback.py`.
- Validate: `HERMES_HOME=$(mktemp -d) /tmp/hermes-venv/bin/hermes plugins validate . --install-deps --json` (prefix `UV_FIND_LINKS=<local-wheel-dir>` while `maple-sdk 0.1.0` is pending PyPI publication).
