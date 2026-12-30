# Validation evidence — v0.3.0 migration (`maple-sdk`)

## v0.3.0 architecture summary

- Plugin **`0.3.0`** is now pure Python and depends on upstream **`maple-sdk>=0.1,<0.2`** (`MaplePrivacyLabs/Maple` `sdk/python`, merged in PR #2061; 89 SDK tests passed locally).
- Embedded Rust build files, `cargo-deny`, and the plugin PyPI publish workflow have been removed. `MaplePrivacyLabs/Maple` owns building, testing, attesting, and publishing the 7 `maple-sdk` wheels via `.github/workflows/sdk-publish-pypi.yml` (`sdk-pypi` environment).
- **PyPI publication status:** `maple-sdk 0.1.0` is **pending initial PyPI publication** (`https://pypi.org/pypi/maple-sdk/json` currently returns 404). Local validation below used a locally built validated wheel (`maple_sdk-0.1.0-cp311-abi3-macosx_11_0_arm64.whl`, never distributed). `catalog/maple-provider.yaml` stays pinned to released `v0.2.0` until `v0.3.0` is tagged after PyPI is live.

## Local gates (Hermes 1.0.6, Python 3.14.5, local `maple-sdk 0.1.0` wheel)

| Gate | Result |
| --- | --- |
| Full plugin pytest (`python -m pytest -q tests`) | **135 passed** (134 unit/seam + 1 real-wheel encrypted loopback, 0 skipped) |
| Mandatory live-wheel loopback (`MAPLE_REQUIRE_LIVE_WHEEL=1 pytest -q -rs tests/test_live_wheel_loopback.py`) | **1 passed** (1 attested Transport V2 session, 3 requests: `/v1/models` + sync SSE + async SSE via `tests/fixtures/maple_sdk_loopback.py`) |
| `ruff check .` | clean |
| `python tests/fakes/fake_maple_sdk.py` | `fake_maple_sdk self-test ok` |
| `HERMES_HOME=$(mktemp -d) UV_FIND_LINKS=/tmp/maple-sdk-local-wheel hermes plugins validate . --install-deps --json` | `ok=True`, `warnings=[]`, `isolation.verdict="in_process"`, `isolation.host_ready=False`, security scan `safe` |

## Prior v0.2.0 live enclave / CLI / Desktop baseline (2026-12-22)

The plugin runtime surface (`maple.invalid` sentinel, `HermesMapleTransport`, `MapleOpenAI`, catalog/reasoning/error policies, and setup flow) was previously verified end-to-end against both Dev (`enclave.secretgpt.ai`, `development` PCR) and Prod (`enclave.trymaple.ai`, `production` PCR) enclaves:

- Dev & Prod live checks: `validate_setup_api_key`, 10-model `/v1/models` catalog, 3 multi-turn completions on one session, forced tool call, 16x16 vision image (`Red`), reasoning effort `low`, mid-stream cancel (`MapleCancelledError`), bad PCR fail-closed (`Attestation`), bad key HTTP 401.
- Hermes CLI 1.0.6 oneshot chat (`hermes-maple-ok`) and Hermes Desktop 1.0.8 macOS arm64 chat UI (`model chip: maple: deepseek-v4-1-flash-1214`, `1048576` context window).

## Blocked / remaining external checks

- **PyPI publication of `maple-sdk==0.1.0`:** Waiting on PyPI Trusted Publisher setup and `sdk-publish-pypi.yml` (`dry_run=false`) in `MaplePrivacyLabs/Maple` (all 7 wheels across macOS 11.0+ arm64/x86_64, manylinux_2_28 x86_64/aarch64, musllinux_1_2 x86_64/aarch64, win_amd64).
- **GitHub CI (`ci.yml`):** Expected red on both `plugin-tests` and `live-wheel` (Hermes `v1.0.6` and `main`) until `maple-sdk==0.1.0` is live on PyPI (no `UV_FIND_LINKS` in CI).
- **Post-PyPI fresh CLI/Desktop install & v0.3.0 release:** Re-run `hermes plugins validate . --install-deps --json` and CLI/Desktop install without `UV_FIND_LINKS`, tag `v0.3.0`, update `catalog/maple-provider.yaml` from `v0.2.0` to `v0.3.0`, and submit/update the Nous catalog PR.
- **Unverified edge surfaces:** Live 403 plan gate / 503 billing-unconfirmed with an unentitled account (covered by classifier tests), Desktop plugin settings form paste/masking, and SSH/Docker/Cloud host smoke.
