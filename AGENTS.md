# hermes-maple-provider — agent guide

V0.3 pure-Python model-provider plugin for Hermes `>=1.0.6`: `maple.invalid` sentinel + `HermesMapleTransport` over upstream `maple-sdk>=0.1,<0.2` (`import maple_sdk`; `0.1.0` published on PyPI with 7 `cp311-abi3` wheels: `macosx_11_0` arm64/x86_64, `manylinux_2_28` x86_64/aarch64, `musllinux_1_2` x86_64/aarch64, `win_amd64`; CPython 3.11–3.14 GIL, zero runtime Python deps, no sdist, free-threaded unsupported; owned by `MaplePrivacyLabs/Maple` `sdk/python`). Attestation and Transport V2 encryption run in process. No embedded Rust/maturin/`cargo-deny`, no plugin PyPI publish workflow, no proxy, no ports, no Work card.

## Environment
- Repo-relative workflow: follow `RUNBOOK.md` (fresh Hermes 1.0.6 env in `/tmp/hermes-venv`, normal PyPI install of `maple-sdk>=0.1,<0.2`; optional `UV_FIND_LINKS` only for local/offline SDK development).
- Source pins: Hermes `v1.0.6` (`b32b851`) + `main`; spec/implementation record in `MaplePrivacyLabs/code-docs` `research/hermes-maple-plugin/`; frozen contract `CONTRACT.md`; fake SDK `tests/fakes/fake_maple_sdk.py`; loopback peer `tests/fixtures/maple_sdk_loopback.py` (copied from `MaplePrivacyLabs/Maple` `sdk/python/tests/conftest.py`); release plan `RUNBOOK.md`.
- Upstream SDK publishing belongs to `MaplePrivacyLabs/Maple` (`.github/workflows/sdk-publish-pypi.yml`, environment `sdk-pypi`).

## Rules
- Relative imports only in `__init__.py` / `maple_provider/*` (Hermes loads under `python -P`).
- Public Hermes imports only (`plugin_api.json`): `providers`, `providers.base`, `plugins.plugin_storage`, `agent.secret_scope`, `agent.reasoning_effort:clamp_effort`, `hermes_cli.model_setup`, `hermes_cli.auth_model_picker:prompt_model_selection`, `hermes_cli.config`, `hermes_cli.setup:prompt`. No `agent.error_classifier` import; return string reasons.
- Scanner-safe test keys: `maple-test-key-*` (never `sk-`/`ghp_`/`AKIA`); never read `.env` directly.
- `classify_api_error` never returns `None`; every row `should_fallback=False`, `should_rotate_credential=False`.
- `pyproject.toml`: `[project]` only (no `build-system` / dev dependency groups); test deps live in `requirements-dev.txt`.
- Plugin tests: `/tmp/hermes-venv/bin/python -m pytest -q tests` (134 fake/seam + 1 live loopback when `maple_sdk` + `cryptography>=47` installed); lint `/tmp/hermes-venv/bin/ruff check .`; fake self-test `/tmp/hermes-venv/bin/python tests/fakes/fake_maple_sdk.py`; mandatory loopback `MAPLE_REQUIRE_LIVE_WHEEL=1 /tmp/hermes-venv/bin/python -m pytest -q -rs tests/test_live_wheel_loopback.py`.
- Validate: `HERMES_HOME=$(mktemp -d) /tmp/hermes-venv/bin/hermes plugins validate . --install-deps --json` (resolves `maple-sdk>=0.1,<0.2` directly from PyPI; optional `UV_FIND_LINKS=<local-wheel-dir>` only for local/offline dev).
