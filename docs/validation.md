# Validation evidence — v0.3.1 & v0.3.0 (`maple-sdk`)

## v0.3.1 cold-process reasoning fix

- **Defect (verified via fresh CLI E2E):** On a cold process with no live `/v1/models` catalog snapshot cached yet, `get_supported_reasoning_efforts()` and `build_reasoning_kwargs_extras()` called `get_model_record(model)` (returning `None`), silently omitting `reasoning_effort` even when explicit reasoning controls (`--reasoning none`, `--reasoning low`, or `reasoning_config`) were requested for `deepseek-v4-1-flash-1214`.
- **Fix:** Added `COLD_REASONING_SPECS` in `maple_provider/catalog.py` for `DEFAULT_FALLBACK_MODEL` (`deepseek-v4-1-flash-1214`) only, matching the verified live production catalog spec (`mandatory=False`, `default_enabled=True`, `default_effort="high"`, `supported_efforts=("low", "high", "xhigh", "max")`, `has_tiers=True`). Warm live catalog snapshots continue to take precedence (including live records with different tiers or `reasoning=False`), unknown cold models keep tri-state `None` / `({}, {})`, and explicitly non-reasoning cold models keep `()` / `({}, {})`.
- **Catalog pin status:** `v0.3.1` is merged on `main` (PR #4, `38e219ac`); the final disclosure/docs commit, annotated tag, and catalog pin update remain pending, so `catalog/maple-provider.yaml` stays pinned to released `v0.3.0` (`e71c271`) until `v0.3.1` is tagged.

### v0.3.1 local validation gates (Hermes 1.0.6, Python 3.14.5)

| Gate | Result |
| --- | --- |
| `ruff check .` | clean (`All checks passed!`) |
| Full plugin pytest (`python -m pytest -q tests`) | **146 passed** (145 unit/seam + 1 real-wheel encrypted loopback, 0 skipped; adds 3 cold/warm reasoning & outgoing request seam tests) |
| Mandatory live-wheel loopback (`MAPLE_REQUIRE_LIVE_WHEEL=1 pytest -q -rs tests/test_live_wheel_loopback.py`) | **1 passed** (1 attested Transport V2 session, 3 requests: `/v1/models` + sync SSE + async SSE via `tests/fixtures/maple_sdk_loopback.py`) |
| Python 3.11 AST syntax check (`python3.11` over all 24 `.py` files) | clean (24 files) |

## v0.3.0 architecture & PyPI status

- Plugin **`0.3.x`** is pure Python and depends on upstream **`maple-sdk>=0.1,<0.2`** (`MaplePrivacyLabs/Maple` `sdk/python`, merged in PR #2061; 89 SDK tests passed locally).
- Embedded Rust build files, `cargo-deny`, and the plugin PyPI publish workflow have been removed. `MaplePrivacyLabs/Maple` owns building, testing, attesting, and publishing the 7 `maple-sdk` wheels via `.github/workflows/sdk-publish-pypi.yml` (`sdk-pypi` environment).
- **PyPI publication status:** **`maple-sdk 0.1.0` is live on [PyPI](https://pypi.org/project/maple-sdk/)** (`https://pypi.org/pypi/maple-sdk/json` serves all 7 `cp311-abi3` wheels: `macosx_11_0` arm64/x86_64, `manylinux_2_28` x86_64/aarch64, `musllinux_1_2` x86_64/aarch64, `win_amd64`; CPython 3.11–3.14 GIL, zero runtime Python dependencies, no sdist, free-threaded unsupported, inline `py.typed` and `_native.pyi`). `catalog/maple-provider.yaml` stays pinned to released `v0.3.0` (`e71c271`) until `v0.3.1` is tagged.

## v0.3.0 local gates from live PyPI (Hermes 1.0.6, Python 3.14.5, no `UV_FIND_LINKS`)

Verified directly against PyPI `maple_sdk-0.1.0-cp311-abi3-macosx_11_0_arm64.whl` (`sha256:d69f1b285613297c68e9c4a0cd38486b872493b2cf1efaafd526e79b93e6042c`, `https://pypi.org/simple`):

| Gate | Result |
| --- | --- |
| Fresh zero-dep venv PyPI install (`pip install --no-cache-dir --only-binary :all: maple-sdk==0.1.0`) | Installed from `files.pythonhosted.org`; `maple_sdk.__version__ == "0.1.0"`, zero runtime deps, `py.typed` & `_native.pyi` (1,644 bytes) present, no local `direct_url.json` |
| Full plugin pytest (`python -m pytest -q tests`) | **143 passed** (142 unit/seam + 1 real-wheel encrypted loopback, 0 skipped) |
| Mandatory live-wheel loopback (`MAPLE_REQUIRE_LIVE_WHEEL=1 pytest -q -rs tests/test_live_wheel_loopback.py`) | **1 passed** (1 attested Transport V2 session, 3 requests: `/v1/models` + sync SSE + async SSE via `tests/fixtures/maple_sdk_loopback.py`) |
| `ruff check .` | clean (`All checks passed!`) |
| `python tests/fakes/fake_maple_sdk.py` | `fake_maple_sdk self-test ok` |
| Python 3.11 AST syntax check (`python3.11` over all 24 `.py` files) | clean (24 files) |
| `HERMES_HOME=$(mktemp -d) hermes plugins validate . --install-deps --json` (no `UV_FIND_LINKS`, clean `UV_CACHE_DIR`) | `ok=True`, `warnings=[]`, `isolation.verdict="in_process"`, `isolation.host_ready=False`, security scan `safe`; `uv.lock` resolved `maple-sdk 0.1.0` from `https://pypi.org/simple` with matching PyPI wheel sha256 |

## Fresh Hermes CLI PyPI smoke (2026-12-30, clean temp `HERMES_HOME`, no `UV_FIND_LINKS`)

- Installed `maple-provider 0.3.0` via `hermes plugins install "file://$PWD" --yes-deps --enable` into a clean temporary `HERMES_HOME` (without modifying `~/.hermes`). PM resolved `maple-sdk 0.1.0` directly from `https://pypi.org/simple` (`sha256:d69f1b285613297c68e9c4a0cd38486b872493b2cf1efaafd526e79b93e6042c`) and enabled `maple-provider`.
- Executed a minimal live production enclave oneshot query (`hermes chat --oneshot -Q --ignore-rules --provider maple -m deepseek-v4-1-flash-1214 --max-turns 1 --run-budget 45 -q 'Reply with exactly: maple-cli-sdk-ok'`) against the merged main branch with `MAPLE_HERMES_API_KEY` passed only via process environment: returned `maple-cli-sdk-ok`; PM env had `maple-sdk 0.1.0`, `Requires-Dist: None`, no `direct_url.json` (PyPI install), `py.typed` present.

## Hermes Desktop 1.0.8 live smoke from PyPI (2026-12-30)

- Installed plugin `0.3.0` from merged `main` (`d84ebb3`) into the Desktop `~/.hermes` profile with bundled Hermes 1.0.8 (`hermes plugins install "file://$PWD" --force --yes-deps --enable`, **no `UV_FIND_LINKS`**); dependency `maple-sdk 0.1.0` resolved from PyPI into Desktop environment `879c59459c7c4decb984b532339aa3e0`.
- Restarted the Hermes gateway and opened a new Desktop chat on **`maple: deepseek-v4-1-flash-1214`**. Prompt `Reply with exactly: maple-desktop-sdk-ok` returned **`maple-desktop-sdk-ok`** in the chat UI (assistant message persisted; `finish_reason=stop`).
- Note: a previous probe string starting with `pypi-` was intentionally scrubbed to `***` by Hermes secret redaction (matches the PyPI token prefix), confirming redaction is active; the non-token-shaped probe above is the recorded smoke result.

## Prior v0.2.0 live enclave / CLI / Desktop baseline (2026-12-22)

The plugin runtime surface (`maple.invalid` sentinel, `HermesMapleTransport`, `MapleOpenAI`, catalog/reasoning/error policies, and setup flow) was previously verified end-to-end against both Dev (`enclave.secretgpt.ai`, `development` PCR) and Prod (`enclave.trymaple.ai`, `production` PCR) enclaves:

- Dev & Prod live checks: `validate_setup_api_key`, 10-model `/v1/models` catalog, 3 multi-turn completions on one session, forced tool call, 16x16 vision image (`Red`), reasoning effort `low`, mid-stream cancel (`MapleCancelledError`), bad PCR fail-closed (`Attestation`), bad key HTTP 401.
- Hermes CLI 1.0.6 oneshot chat (`hermes-maple-ok`) and Hermes Desktop 1.0.8 macOS arm64 chat UI (`model chip: maple: deepseek-v4-1-flash-1214`, `1048576` context window).

## Release close-out

- **GitHub CI:** PR #3 head `378cdb7` passed all four jobs (`plugin-tests` + `live-wheel` on Hermes `v1.0.6` and `main`) against PyPI without `UV_FIND_LINKS`; squash-merged to `main` as `d84ebb3`.
- **Release tag:** annotated `v0.3.0` on `e71c271`; `catalog/maple-provider.yaml` on `main` pins `version: "0.3.0"`, `sha` and `image` to that tag commit; repository visibility is PUBLIC.
- **Catalog PR:** `NousResearch/hermes-agent` `plugin-catalog/maple-provider.yaml` submission (omit `tier`, request `Verified`); bare-name/Desktop catalog installs wait on Nous acceptance.
- **Unverified edge surfaces:** Live 403 plan gate / 503 billing-unconfirmed with an unentitled account (covered by classifier tests), Desktop plugin settings form paste/masking UI, SSH/Docker/Cloud host smoke, and Nous catalog CI (legacy non-`hermes_sdk` imports pass under the documented grace-period warning).
