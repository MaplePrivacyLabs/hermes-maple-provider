# hermes-maple-provider — agent guide

V1 model-provider plugin for Hermes `>=1.0.6`: `maple.invalid` sentinel + `HermesMapleTransport` over `maple_provider_native` (attestation/encryption in process). No proxy, no ports, no Work card.

## Environment
- Hermes 1.0.6 venv (Python 3.14.5): `/Users/admin/workspaces/hermes-plugin/state/hermes-research/venv` (`venv/bin/pytest`, `venv/bin/hermes`, `venv/bin/ruff`).
- Source refs: `/Users/admin/workspaces/hermes-plugin/state/hermes-research/hermes-agent` @ `b32b851`; spec `/Users/admin/workspaces/hermes-plugin/code-docs/research/hermes-maple-plugin/`.
- Frozen contract: `CONTRACT.md`; fake SDK: `tests/fakes/fake_maple_provider_native.py`.
- Plan: `/Users/admin/workspaces/hermes-plugin/state/hermes-research/hermes-maple-plugin-plan.md`.

## Rules
- Relative imports only in `__init__.py` / `maple_provider/*` (Hermes loads under `python -P`).
- Public Hermes imports only (plugin_api.json): `providers`, `providers.base`, `plugins.plugin_storage`, `agent.secret_scope`, `agent.reasoning_effort:clamp_effort`, `hermes_cli.model_setup`, `hermes_cli.auth_model_picker:prompt_model_selection`, `hermes_cli.config`, `hermes_cli.setup:prompt`. No `agent.error_classifier` import; return string reasons.
- Scanner-safe test keys: `maple-test-key-*` (never `sk-`/`ghp_`/`AKIA`); never read `.env` directly.
- `classify_api_error` never returns `None`; every row `should_fallback=False`, `should_rotate_credential=False`.
- `pyproject.toml`: `[project]` only (no build-system/dev groups); test deps in `requirements-dev.txt`.
- Test: `venv/bin/pytest`; lint: `venv/bin/ruff check .`; validate: `UV_FIND_LINKS=/Users/admin/workspaces/hermes-plugin/maple/sdk/python/target/wheels venv/bin/hermes plugins validate . --install-deps`.
