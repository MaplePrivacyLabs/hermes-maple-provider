# Validation evidence — 2026-12-22

## Local gates

| Gate | Result |
| --- | --- |
| Plugin pytest (FakeMapleSDK + Hermes 1.0.6 seams + real-wheel live loopback) | **132 passed** (131 unit/seam + 1 live wheel) |
| `ruff check .` | clean |
| `scan_plugin` | safe (no findings/high; only test hardcoded loopback low in earlier run) |
| `hermes plugins validate --install-deps` Hermes 1.0.6 (`b32b851`) + current main (`b1645bc`) | `ok=True`, warnings `[]`, `in_process`, `host_ready=False` using local wheel via `UV_FIND_LINKS` |
| Native `maple-provider-native 0.2.0` loopback suite | **64 passed** on CPython 3.11, 3.12, 3.13, 3.14 (macOS arm64 wheel; `maple-sdk` git rev `6f14d258…`, Cargo.lock 284 pkgs) |
| Real wheel → plugin encrypted loopback (sync+async SSE) | passed; 1 session / 3 requests |
| Plugin repo scanner | safe (14 informational medium/low findings in tests/workflows, 0 high/critical) |

## v0.2.0 embedded native migration

- Plugin **`0.2.0`**, native **`maple-provider-native 0.2.0`**, tag **`v0.2.0` = `46f9483...`**; `Cargo.lock` pins Maple `maple-sdk` git `6f14d258…` (crates.io 5.1.0 predates v3 handshake).
- Native wheel: `maple_provider_native-0.2.0-cp311-abi3-macosx_14_0_arm64.whl`; 64/64 loopback tests on CPython 3.11–3.14; live-wheel plugin loopback `1 session / 3 requests`; `verify validate --install-deps` green on Hermes 1.0.6 + main via `UV_FIND_LINKS`.
- Release workflow: `.github/workflows/native-publish-pypi.yml` (validate → 7 wheels, 3.11+3.14 64-test suite → attest → `pypi-native` OIDC publish). PyPI pending publisher target: project `maple-provider-native`, repo `MaplePrivacyLabs/hermes-maple-provider`, workflow `native-publish-pypi.yml`, env `pypi-native`.
- Maple PR #1982 remains **draft** (not merged); no Maple repo edits required for 0.2.0.

## Live enclave spike (real keys, 2026-12-22)

Both Dev (`enclave.secretgpt.ai`, development PCR) and Prod (`enclave.trymaple.ai`, production PCR):

| Case | Dev | Prod |
| --- | --- | --- |
| `validate_setup_api_key` | True | True |
| `/v1/models` | 10 models (incl. `deepseek-v4-1-flash-1214`, uncensored, glm/kimi/gemma/inkling/llama) | same 10 |
| 3 turns on one client/session | `0`,`1`,`2` (reasoning none) | `0`,`1`,`2` |
| forced tool call | `get_weather({"city":"Paris"})` | same |
| vision (16x16 red PNG) | `Red` | `Red` |
| reasoning effort low | HTTP 200, content `42` | same |
| mid-stream cancel | `MapleCancelledError` after first chunk | same |
| bad PCR (Dev enclave + production PCR) | `MapleError.kind=Attestation` before inference | n/a |
| bad/revoked key on `/v1/models` | n/a | HTTP 401 (`Unauthorized`) |

Tool schemas, vision image parts, top-level `reasoning_effort`, and streaming all round-trip through the in-process Transport V2 session. No raw prompt/key logging.

## Hermes CLI e2e (1.0.6 venv)

Temp `HERMES_HOME=/tmp/hermes-e2e`: local install via `file://`, `--yes-deps --enable`; `model.provider=maple`, `model.default=deepseek-v4-1-flash-1214`, Dev key + dev backend env.
`hermes chat -q 'Reply with exactly: hermes-maple-ok' --oneshot -Q --max-turns 1` → **`hermes-maple-ok`**, exit 0.

## Hermes Desktop 1.0.8 e2e (macOS arm64)

Official DMG: `HermesBundled-1.0.8-mac-arm64.dmg` (sha256 `beb2f38f2616f749cbc00a46a056ca207146a9aa48607175fa5cd6be5ca22f8d`), installed `/Applications/Hermes Agent.app` (`CFBundleShortVersionString 1.0.8`).
Installed plugin into `~/.hermes` with the **bundled Desktop 1.0.8 `hermes`** + `UV_FIND_LINKS=/tmp/maple-native-dist` (required while native wheel is not yet on PyPI), syncing Desktop's own `755d…/fac923…` env, then gateway re-wired plugins. Final 0.2.0 UI reply: **`native-desktop-ok`** (gateway response 17 chars). Earlier v0.1.0 reply `desktop-maple-ok` also passed; stale error card was an old session before env sync.
- Model chip: `Model · maple: deepseek-v4-1-flash-1214`
- Gateway log: `Model context warmed: deepseek-v4-1-flash-1214 -> 1048576 tokens`
- Desktop chat UI response: **`desktop-maple-ok`** (gateway `response ready … 16 chars`)

## Not yet live-verified

- 403 plan gate (`model_not_available_on_plan`) / 503 billing-unconfirmed with an unentitled key (covered by fake/classifier tests).
- Desktop plugin settings form paste/key-masking (key was provisioned via CLI + pm repair).
- SSH/Docker/Cloud hosts; PyPI OIDC release; six non-arm64 wheels (build-only until CI runs).

## Dry-run 7-target CI (2026-12-22)

`native-publish-pypi.yml` `workflow_dispatch` dry_run=true on `main`: validate + mac arm64 + manylinux x64/arm64 + musllinux x64/arm64 + win_amd64 green (7×64 native tests on py3.11+3.14); Intel mac row (`macos-26-intel`) did not reach tests after ~49m (slow compile; build-only until runner passes; build timeout raised to 90m). No publish.
