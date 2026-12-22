# Review runbook — v0.2.0 (local-only, no PyPI yet)

Self-contained Hermes provider: plugin + PyO3 wrapper (`native/`) + 7-target release workflow all in this repo. **No Maple repo changes required.** Maple draft #1982 is **closed/superseded** (reference only for the earlier `sdk/python`-in-Maple prototype).

## What to review (priority order)

1. `native/src/lib.rs` + `native/Cargo.toml`/`Cargo.lock`: PyO3 binding API, wrapper deadlines/cancel/finality, `maple-sdk` pinned git rev `6f14d258…` (`crates.io 5.1.0` predates `/v3/session`).
2. `maple_provider/{sessions,transport,client,catalog,errors,profile,setup_flow}.py`: sentinel allowlist/rewrite, owner-scoped cancel, session keying, catalog/reasoning, fail-closed classifier, setup flow.
3. `tests/` (132 = 131 fake/seam + 1 real-wheel) and `native/tests/` (64 encrypted COSE loopback).
4. `.github/workflows/{ci,native-publish-pypi}.yml` — validate → 7 wheels (3.11+3.14 tests) → attest → `pypi-native` OIDC.
5. Copy/docs: `README.md`, `docs/{setup,privacy,platforms,validation}.md`, `catalog/maple-provider.yaml`.

## Run locally (fresh clone, ~2 min after caches)

Prereqs: `git`, `uv`, Python 3.14 (uv can download it), Rust 1.94.1 if building native (`rustup` or Nix). No global venv paths assumed.

```sh
# 0. One-time: Hermes 1.0.6 env (Python 3.14)
git clone --depth 1 --branch v1.0.6 https://github.com/NousResearch/hermes-agent.git /tmp/hermes-1.0.6
uv venv /tmp/hermes-venv --python 3.14
UV_PROJECT_ENVIRONMENT=/tmp/hermes-venv uv sync --frozen --project /tmp/hermes-1.0.6 --python /tmp/hermes-venv/bin/python
uv pip install --python /tmp/hermes-venv/bin/python pytest==9.2.0 pytest-asyncio ruff

# 1. Plugin fake/seam tests (131 pass; live real-wheel test skips until step 2 installs wheel)
/tmp/hermes-venv/bin/python -m pytest -q tests
/tmp/hermes-venv/bin/ruff check .

# 2. Build native wheel + 64 encrypted loopback tests
uv venv /tmp/maple-test-venv --python 3.14
(cd native && CARGO_TARGET_DIR=/tmp/maple-native-target \
  uvx --from maturin==1.17.0 maturin build --release --locked \
  -i /tmp/maple-test-venv/bin/python --out /tmp/maple-native-dist)
uv pip install --python /tmp/maple-test-venv/bin/python --no-deps /tmp/maple-native-dist/*.whl
uv pip install --python /tmp/maple-test-venv/bin/python pytest==9.2.0 'cryptography>=47'
(cd native && /tmp/maple-test-venv/bin/python -m pytest -q)          # 64 passed
uv pip install --python /tmp/hermes-venv/bin/python --no-deps /tmp/maple-native-dist/*.whl
/tmp/hermes-venv/bin/python -m pytest -q tests                      # 132 passed

# 3. Hermes admission with LOCAL wheel (no PyPI)
UV_FIND_LINKS=/tmp/maple-native-dist /tmp/hermes-venv/bin/hermes plugins validate . --install-deps --json
# expect ok=true, warnings=[], in_process, host_ready=false

# 4. Optional: install into a real Hermes profile/Desktop while unpublished (macOS app path shown)
APP="/Applications/Hermes Agent.app/Contents/Resources/agent-payload"
HERMES_HOME="$HOME/.hermes" UV_FIND_LINKS=/tmp/maple-native-dist \
  "$APP/bin/hermes" plugins install "file://$PWD" --force --yes-deps --enable
# configure model.provider=maple, model.default=deepseek-v4-1-flash-1214, MAPLE_HERMES_API_KEY; restart/reload
```

## Verified evidence (2026-12-22)

- Local: 132 plugin tests; 64 native × Python 3.11/3.12/3.13/3.14; real-wheel sync+async loopback (1 session/3 requests); validate 1.0.6+main green.
- Live Dev+Prod: 10 models, 3 turns, forced tool, vision `Red`, reasoning low `42`, cancel, bad PCR Attestation, bad key 401.
- CLI 1.0.6: `hermes-maple-ok`.
- **Desktop 1.0.8** `/Applications/Hermes Agent.app` with bundled-hermes install + local wheel: UI reply **`native-desktop-ok`**; model chip `maple: deepseek-v4-1-flash-1214`.
- GitHub dry-run `native-publish-pypi.yml`: validate + mac arm64/Linux glibc x64+arm64/musl x64+arm64/Windows x64 = **7 jobs green** (py3.11+3.14); Intel `macos-26-intel` slow-compile pending (build-only; 90m timeout).

## Still external after review

- PyPI pending publisher `maple-provider-native` → `MaplePrivacyLabs/hermes-maple-provider`, workflow `native-publish-pypi.yml`, env `pypi-native` (`pypi-native` GitHub env already configured); dispatch dry_run=false; fresh Desktop/CLI from PyPI; flip repo INTERNAL → PUBLIC; Nous catalog PR asking Verified.
- Live 403 plan / 503 billing with unentitled/revoked account (classifier covered by tests). SSH/Docker/Cloud host smoke.
