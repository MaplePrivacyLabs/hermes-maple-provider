# Release & validation runbook — v0.3.1

Pure-Python Hermes model-provider plugin (`0.3.1`) depending on `maple-sdk>=0.1,<0.2` from PyPI. This repository contains **no embedded Rust crate, no maturin build, no `cargo-deny`, and no PyPI publish workflow**.

Upstream `MaplePrivacyLabs/Maple` (`sdk/python`, merged in PR #2061) owns the Rust/PyO3 `maple-sdk` package, its 7-wheel build/test matrix, and PyPI Trusted Publishing via `.github/workflows/sdk-publish-pypi.yml` and the `sdk-pypi` GitHub environment.

> **Current status:** `maple-sdk 0.1.0` is published on [PyPI](https://pypi.org/project/maple-sdk/) with all 7 prebuilt `cp311-abi3` wheels (`macosx_11_0` arm64/x86_64, `manylinux_2_28` x86_64/aarch64, `musllinux_1_2` x86_64/aarch64, `win_amd64`; CPython 3.11–3.14 GIL, zero runtime Python dependencies, no sdist, free-threaded unsupported). Standard local installs, `hermes plugins validate --install-deps`, and GitHub CI resolve `maple-sdk>=0.1,<0.2` directly from PyPI without `UV_FIND_LINKS`. `v0.3.1` is merged on `main` (PR #4, `38e219ac`); the final disclosure/docs commit and annotated tag remain pending. `catalog/maple-provider.yaml` remains pinned to the released `v0.3.0` tag (`e71c271`) until `v0.3.1` is tagged.

## What to review (priority order)

1. `pyproject.toml`, `plugin.yaml`, `CONTRACT.md`: plugin version `0.3.1`, dependency `maple-sdk>=0.1,<0.2`, `[project]`-only manifest rules.
2. `maple_provider/{sessions,transport,client,catalog,errors,profile,setup_flow}.py`: lazy `import maple_sdk` / `sys.modules["maple_sdk"]` loading, sentinel allowlist/rewrite, owner-scoped cancel, session keying, catalog/reasoning (including cold-start fallback for `DEFAULT_FALLBACK_MODEL`), fail-closed classifier, setup flow.
3. `tests/`: 146 tests (145 fake/seam + 1 live wheel loopback via `tests/fixtures/maple_sdk_loopback.py`, copied from `MaplePrivacyLabs/Maple` `sdk/python/tests/conftest.py`).
4. `.github/workflows/ci.yml`: `plugin-tests` and `live-wheel` across Hermes `v1.0.6` and `main`, pulling `maple-sdk>=0.1,<0.2` from PyPI (no `UV_FIND_LINKS`).
5. Docs & catalog: `README.md`, `SECURITY.md`, `AGENTS.md`, `docs/{setup,privacy,platforms,validation}.md`, `catalog/maple-provider.yaml`.

## Local validation

Prereqs: `git`, `uv`, Python 3.14 (`uv` can download it). No Rust toolchain is required in this repository.

```sh
# 0. One-time: Hermes 1.0.6 env (Python 3.14)
git clone --depth 1 --branch v1.0.6 https://github.com/NousResearch/hermes-agent.git /tmp/hermes-1.0.6
uv venv /tmp/hermes-venv --python 3.14
UV_PROJECT_ENVIRONMENT=/tmp/hermes-venv uv sync --frozen --project /tmp/hermes-1.0.6 --python /tmp/hermes-venv/bin/python
uv pip install --python /tmp/hermes-venv/bin/python -r requirements-dev.txt
uv pip install --python /tmp/hermes-venv/bin/python --only-binary :all: 'cryptography>=47,<52'

# 1. Install maple-sdk from PyPI (primary path; no UV_FIND_LINKS)
uv pip install --python /tmp/hermes-venv/bin/python --only-binary :all: 'maple-sdk>=0.1,<0.2'

# 2. Run plugin tests, linter, fake SDK self-test, and mandatory real-wheel loopback
/tmp/hermes-venv/bin/python -m pytest -q tests
/tmp/hermes-venv/bin/ruff check .
/tmp/hermes-venv/bin/python tests/fakes/fake_maple_sdk.py
MAPLE_REQUIRE_LIVE_WHEEL=1 /tmp/hermes-venv/bin/python -m pytest -q -rs tests/test_live_wheel_loopback.py

# 3. Hermes plugin validation from PyPI (no UV_FIND_LINKS)
HERMES_HOME=$(mktemp -d) \
  /tmp/hermes-venv/bin/hermes plugins validate . --install-deps --json
# expect ok=true, warnings=[], isolation.verdict=in_process, isolation.host_ready=false

# 4. Optional isolated fresh-profile CLI smoke from PyPI (never mutates ~/.hermes)
SMOKE_HOME=$(mktemp -d)
HERMES_HOME="$SMOKE_HOME" /tmp/hermes-venv/bin/hermes plugins install "file://$PWD" --yes-deps --enable
# After catalog listing, also verify bare-name install and Desktop catalog discovery in a separate clean profile.
```

For Desktop verification use a separate clean `HERMES_HOME`/profile and the bundled Desktop `hermes` launcher; do not point smoke commands at your real `~/.hermes` profile. Catalog/bare-name install requires the Nous catalog listing; direct Git/file install works before then.

### Optional: local / offline SDK development

Only when testing an unreleased local `maple-sdk` build offline (never redistribute local test wheels):

```sh
mkdir -p /tmp/maple-sdk-local-wheel
cp /path/to/maple_sdk-0.1.0-cp311-abi3-*.whl /tmp/maple-sdk-local-wheel/
uv pip install --python /tmp/hermes-venv/bin/python --no-deps --force-reinstall /tmp/maple-sdk-local-wheel/maple_sdk-*.whl
HERMES_HOME=$(mktemp -d) UV_FIND_LINKS=/tmp/maple-sdk-local-wheel \
  /tmp/hermes-venv/bin/hermes plugins validate . --install-deps --json
```

## Release & catalog steps

`maple-sdk 0.1.0` is live on PyPI (`https://pypi.org/pypi/maple-sdk/json` serves all 7 `cp311-abi3` wheels) and `v0.3.0` is tagged (`e71c271`). Remaining steps to release `v0.3.1`:

1. **Verify plugin CI is green from PyPI:**
   - Push the final release commit and confirm `.github/workflows/ci.yml` passes both `plugin-tests` and `live-wheel` on Hermes `v1.0.6` and `main` without `UV_FIND_LINKS`.
2. **Smoke-test cold-process reasoning on fresh CLI/Desktop install:**
   - Confirm explicit reasoning controls (`--reasoning none`, `--reasoning low`) on a cold process with `deepseek-v4-1-flash-1214` transmit `reasoning_effort` before any `/v1/models` fetch.
3. **Tag `v0.3.1`:**
   - Cut annotated tag `v0.3.1` on the final release commit once CI is green.
4. **Update `catalog/maple-provider.yaml`:**
   - Update `version: "0.3.1"`, `sha:`, and `image:` in `catalog/maple-provider.yaml` to the `v0.3.1` tag commit SHA after tagging.
5. **Update the Nous catalog PR:**
   - Update the `NousResearch/hermes-agent` `plugin-catalog/maple-provider.yaml` PR to point to the `v0.3.1` tag commit SHA (requesting `Verified` tier).
