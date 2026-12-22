# hermes-maple-provider — agent guide

V0.2 model-provider plugin for Hermes `>=1.0.6`: `maple.invalid` sentinel + `HermesMapleTransport` over embedded `native/` (`maple_provider_native`, git-pinned Maple `maple-sdk` @ `6f14d258`) (attestation/encryption in process). No proxy, no ports, no Work card.

## Environment
- Repo-relative workflow: follow `RUNBOOK.md` (fresh Hermes 1.0.6 env in `/tmp/hermes-venv`, local wheel in `/tmp/maple-native-dist`, Desktop/CLI install steps).
- Source pins: Hermes `v1.0.6` (`b32b851`) + `main`; spec/implementation record in `MaplePrivacyLabs/code-docs` `research/hermes-maple-plugin/`; frozen contract `CONTRACT.md`; fake SDK `tests/fakes/fake_maple_sdk.py`; release plan `RUNBOOK.md`.
- Test env: `/tmp/hermes-venv/bin/python -m pytest -q tests` (132 with local wheel) and `/tmp/maple-test-venv/bin/python -m pytest -q` from `native/` (64).

## Rules
- Relative imports only in `__init__.py` / `maple_provider/*` (Hermes loads under `python -P`).
- Public Hermes imports only (plugin_api.json): `providers`, `providers.base`, `plugins.plugin_storage`, `agent.secret_scope`, `agent.reasoning_effort:clamp_effort`, `hermes_cli.model_setup`, `hermes_cli.auth_model_picker:prompt_model_selection`, `hermes_cli.config`, `hermes_cli.setup:prompt`. No `agent.error_classifier` import; return string reasons.
- Scanner-safe test keys: `maple-test-key-*` (never `sk-`/`ghp_`/`AKIA`); never read `.env` directly.
- `classify_api_error` never returns `None`; every row `should_fallback=False`, `should_rotate_credential=False`.
- `pyproject.toml`: `[project]` only (no build-system/dev groups); test deps in `requirements-dev.txt`.
- Plugin tests: `/tmp/hermes-venv/bin/python -m pytest -q tests` (131 fake/seam + 1 real-wheel if installed); lint `/tmp/hermes-venv/bin/ruff check .`.
- Native: `cd native && cargo fmt --check && cargo clippy --locked --all-targets -- -D warnings`; build `uvx --from maturin==1.17.0 maturin build --release --locked -i <py3.14> --out /tmp/maple-native-dist`; run 64 tests on 3.11–3.14.
- Validate: `UV_FIND_LINKS=/tmp/maple-native-dist /tmp/hermes-venv/bin/hermes plugins validate . --install-deps --json`.
