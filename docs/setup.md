# Setup & Troubleshooting

## Prerequisites

- **Hermes Agent `>=1.0.6`** (CLI, Desktop, SSH, Docker, or Hermes Cloud) with default `plugins.isolation: in_process`.
- **Paid Maple plan:** Sign in at [app.maple.ai](https://app.maple.ai) and confirm an eligible paid plan. Chat Completions requires a paid Maple plan on every authentication method; creating a key or seeing a `Free` model label in `/v1/models` does not grant unpaid API completions.
- **Dedicated Maple API key:** Create one key per Hermes profile at [app.maple.ai/settings/api/keys/new](https://app.maple.ai/settings/api/keys/new) and copy it immediately (it is displayed only once).

> **Dependency & platform note:** `maple-provider 0.3.0` depends on [`maple-sdk`](https://pypi.org/project/maple-sdk/) (`>=0.1,<0.2`), with `maple-sdk 0.1.0` published on PyPI as 7 prebuilt `cp311-abi3` wheels (`macosx_11_0` arm64/x86_64, `manylinux_2_28` x86_64/aarch64, `musllinux_1_2` x86_64/aarch64, `win_amd64`; CPython 3.11–3.14 GIL, zero runtime Python dependencies, no sdist, free-threaded unsupported). The standard commands below resolve `maple-sdk` directly from PyPI. For optional local/offline SDK development only, see `UV_FIND_LINKS` in [`RUNBOOK.md`](../RUNBOOK.md).

## Step-by-step installation

### 1. Install `maple-provider` and accept `maple-sdk`

> **Catalog availability:** bare-name `hermes plugins install maple-provider` and Desktop **Plugins → Catalog → Maple Private AI** require the Nous catalog listing to be live. Until that listing is accepted, install from the public Git repository or a local checkout; dependency resolution from PyPI is the same.

Direct Git install (works before catalog listing once the repository is public):

```sh
hermes plugins install https://github.com/MaplePrivacyLabs/hermes-maple-provider --yes-deps --enable
```

Once listed, interactive CLI:

```sh
hermes plugins install maple-provider
```

Accept the prompt to install the `maple-sdk` Python dependency.

Headless environments (SSH, Docker, CI, Hermes Cloud):

```sh
hermes plugins install maple-provider --yes-deps
```

Hermes Desktop: open **Plugins → Catalog**, choose **Maple Private AI**, and confirm installation of the `maple-sdk` dependency.

### 2. Configure `MAPLE_HERMES_API_KEY`

If the install command did not prompt for the required secret, configure it for the active profile:

```sh
hermes plugins config maple-provider
```

Paste your key when prompted (input is masked). On Hermes Desktop, open **Plugins → Maple → Settings** and paste the key into **Maple API key**.

> **Desktop validation note:** Hermes Desktop's `/api/providers/validate` endpoint only validates built-in provider keys and may report `reachable: false` for `MAPLE_HERMES_API_KEY`. This is expected in Hermes 1.0.x; save the key and continue to model selection, where the attested catalog probe verifies the key.

### 3. Select a Maple model

CLI:

```sh
hermes model
```

Pick **Maple**. Maple's custom setup flow:
- prints paid-plan guidance,
- confirms or prompts for `MAPLE_HERMES_API_KEY` (never asks for a Base URL and never shows `maple.invalid`),
- verifies the key via an explicit keyed attested `/v1/models` request,
- lists available chat + tool-capable models from the live attested catalog, and
- saves your choice via Hermes's standard `persist_model_selection`.

Desktop: open **Settings → Model → Main model**, select **Maple** and a model, then click **Apply**.

### 4. Optional: enforce Maple-only routing

To prevent auxiliary tasks (vision, compression, title generation) or fallbacks from routing to another configured provider, set `fallback_providers: []`, pin `auxiliary.*` to `provider: maple`, and give each task `fallback_chain: []` in your profile's `config.yaml`:

```yaml
model:
  provider: maple
  default: deepseek-v4-1-flash-1214

fallback_providers: []

auxiliary:
  vision:
    provider: maple
    model: deepseek-v4-1-flash-1214
    fallback_chain: []
  compression:
    provider: maple
    model: deepseek-v4-1-flash-1214
    fallback_chain: []
  title_generation:
    provider: maple
    model: deepseek-v4-1-flash-1214
    fallback_chain: []
```

## Clearing a key, revoking access, and uninstalling

**Important:** Uninstalling the plugin does **not** revoke your Maple API key and does not automatically delete profile `.env` entries or `plugin-data/maple-provider/` directories.

1. **Clear the key in Hermes:**
   - CLI: run `hermes config unset MAPLE_HERMES_API_KEY` in the target profile (for a named profile: `hermes -p <profile> config unset MAPLE_HERMES_API_KEY`, or remove the `MAPLE_HERMES_API_KEY` line from that profile's `.env` file). Note that leaving a secret field blank in `hermes plugins config maple-provider` preserves the existing key rather than clearing it.
   - Desktop: remove or replace **Maple API key** in the target profile (or run `hermes config unset MAPLE_HERMES_API_KEY` for that profile, since blank secret edits preserve an existing key).
2. **Revoke the key in Maple:**
   - Visit [app.maple.ai/settings/api/keys](https://app.maple.ai/settings/api/keys) and revoke the dedicated key created for this Hermes profile.
3. **Uninstall the plugin (optional):**
   ```sh
   hermes plugins remove maple-provider
   ```

## Troubleshooting

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| **401 Unauthorized** / missing key | `MAPLE_HERMES_API_KEY` unset, mistyped, or revoked | Run `hermes plugins config maple-provider` and verify the key is active at [app.maple.ai/settings/api/keys](https://app.maple.ai/settings/api/keys). |
| **403 `model_not_available_on_plan`** | Account plan does not include Chat Completions or the chosen model | Confirm an eligible paid Maple plan at [app.maple.ai](https://app.maple.ai), or switch to a model included on your plan. This is not a bad API key. |
| **403 `usage_limit_reached` / `free_tier_token_limit_exceeded`** | Plan quota or token limit exhausted | Check your plan limits at [app.maple.ai](https://app.maple.ai). |
| **503 billing unconfirmed** | Maple could not transiently confirm billing status | Treated as transient `overloaded` (retryable); wait briefly and retry. Do not treat as an upgrade prompt. |
| **Attestation failure** (`server_error`, non-retryable) | Enclave Nitro attestation, PCR0 policy, or Sigstore release evidence failed verification | Fail-closed by design. Check that `MAPLE_SDK_BACKEND` and `MAPLE_SDK_PCR0_ENV` are not mis-paired in your shell environment, and update `maple-sdk` / `maple-provider` if enclave releases rotated. |
| **Plugin refused under `plugins.isolation: host`** | Host isolation refuses profiles that override `create_client()` | Switch back to default `plugins.isolation: in_process`. |
| **`hermes doctor` shows Maple `(key configured)` without an HTTP check** | Intentional (`supports_health_check=False`) | `maple.invalid` is a non-resolving sentinel; `hermes doctor` skips raw HTTP probes by design. |
| **Foreign `model.base_url` or `provider: custom` to `enclave.trymaple.ai`** | Overriding `model.base_url` or pointing `provider: custom` at `https://enclave.trymaple.ai/v1` bypasses the sentinel and attested transport | Unset `model.base_url` and always select `provider: maple` so traffic goes through attested in-process encryption. |

## Internal development backend override (non-production)

For internal testing against Maple's development enclave only, set both hidden environment variables before launching Hermes:

```sh
export MAPLE_SDK_BACKEND=https://enclave.secretgpt.ai
export MAPLE_SDK_PCR0_ENV=development
```

These variables are intentionally absent from `plugin.yaml` and Desktop UI settings. Plain `http://` URLs are rejected unconditionally by the plugin.
