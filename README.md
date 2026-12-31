# Maple Private AI for Hermes

![Maple Private AI for Hermes](assets/maple.jpg)

**Private AI for Hermes. Your data stays yours.** Pure-Python in-process model-provider plugin (`v0.3.1`) for [Hermes Agent](https://github.com/NousResearch/hermes-agent) (`>=1.0.6`).

Attestation (AWS Nitro enclave verification, PCR0 allowlist, and Sigstore release evidence) and end-to-end Transport V2 encryption (`X25519MLKEM768` + HKDF/ChaCha20) run **inside the Hermes process** via the zero-dependency [`maple-sdk`](https://pypi.org/project/maple-sdk/) (`>=0.1,<0.2`) PyO3 wheel from [`MaplePrivacyLabs/Maple` (`sdk/python`)](https://github.com/MaplePrivacyLabs/Maple/tree/master/sdk/python). No Maple Work install, no `maple-agent proxy`, no local loopback ports, and no Docker host networking are needed.

> **Dependency availability:** `maple-sdk 0.1.0` is published on [PyPI](https://pypi.org/project/maple-sdk/) with 7 prebuilt `cp311-abi3` wheels (`macosx_11_0` arm64/x86_64, `manylinux_2_28` x86_64/aarch64, `musllinux_1_2` x86_64/aarch64, `win_amd64`; CPython 3.11–3.14 GIL, zero runtime Python dependencies, no sdist, free-threaded unsupported). Normal Hermes installation resolves `maple-sdk>=0.1,<0.2` directly from PyPI; optional local/offline wheel testing is documented in [RUNBOOK.md](RUNBOOK.md).

## Architecture & data path

```text
Hermes Agent (main loop, tools, vision, auxiliary tasks)
  └─ MapleOpenAI / MapleAsyncOpenAI  (base_url: https://maple.invalid/v1, max_retries=0)
       └─ HermesMapleTransport / AsyncHermesMapleTransport
            • enforces exact sentinel host `maple.invalid` (RFC 2606 non-resolving)
            • allowlists GET /v1/models (+ /maple/models → /v1/models),
              POST /v1/chat/completions, POST /v1/embeddings
            • strips Authorization / Host; passes Bearer key per request only
            └─ maple-sdk (upstream PyO3 package from MaplePrivacyLabs/Maple sdk/python)
                 • verifies Nitro attestation + AWS root chain + PCR0 allowlist + Sigstore release evidence (signed-PCR0 fallback)
                 • establishes X25519MLKEM768 session (~3,570 s TTL)
                 • encrypts every request & streams decrypted response chunks
                 └─ https://enclave.trymaple.ai  →  confidential enclave inference
```

## Four-step setup (Desktop, CLI, SSH, Docker, Hermes Cloud)

1. **Install the plugin and accept the `maple-sdk` dependency** (resolves `maple-sdk>=0.1,<0.2` directly from PyPI). The bare catalog name and Desktop **Plugins → Catalog** entry become available after the Nous catalog listing is accepted; until then install from the public Git repository or a local checkout:
   ```sh
   hermes plugins install https://github.com/MaplePrivacyLabs/hermes-maple-provider --yes-deps --enable
   # Headless / SSH / Docker / Cloud: add --yes-deps to the bare catalog name once listed:
   # hermes plugins install maple-provider --yes-deps
   ```
   Or, once listed, install **Maple Private AI** from the Hermes Desktop Plugins catalog and accept the `maple-sdk` Python dependency prompt.
2. **Confirm a paid Maple plan and create a dedicated API key:**
   Sign in at [app.maple.ai](https://app.maple.ai), verify your account has an eligible **paid Maple plan**, and create one dedicated key for this Hermes profile at [app.maple.ai/settings/api/keys/new](https://app.maple.ai/settings/api/keys/new). Copy it before dismissing the modal (keys are shown once).
3. **Configure your key for this Hermes profile:**
   If the installer did not prompt for the required key, paste it (masked) via CLI or Desktop:
   ```sh
   hermes plugins config maple-provider
   ```
   On Hermes Desktop, open **Plugins → Maple → Settings** and paste the key into **Maple API key**. Use one dedicated key per Hermes profile.
4. **Pick a Maple model:**
   ```sh
   hermes model
   ```
   Select **Maple** and choose from the attested model list (the custom setup flow skips the generic Base URL prompt so the internal sentinel URL is never shown). On Hermes Desktop, open **Settings → Model → Main model → Apply**.

Full walkthrough and troubleshooting: [docs/setup.md](https://github.com/MaplePrivacyLabs/hermes-maple-provider/blob/main/docs/setup.md).

## Paid plan requirement vs. `Free` model labels

- **Chat Completions requires an eligible paid Maple plan on every authentication method.**
- Key creation, a successful `/v1/models` listing, or a model labeled `Free` in Maple's catalog **does not grant unpaid Chat Completions**. `Free` only identifies a lower-tier model class (for example, `deepseek-v4-1-flash-1214`, which this plugin uses as its cold-start auxiliary and vision default so it never silently picks a Pro-only model).
- A **403 `model_not_available_on_plan`** response is a plan/model entitlement gate, not a bad API key.
- A **503** response indicating billing status could not be confirmed is treated as a transient `overloaded` condition, not an upgrade wall.

## Maple-only configuration (optional)

By default, Hermes's `fallback_providers` / `auxiliary.*` settings may still route side tasks to other configured providers if you have them set up. To keep main chat, vision, and auxiliary tasks strictly inside Maple:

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

## Release & validation runbook

Local test/validation workflow and post-PyPI release checklist: [`RUNBOOK.md`](RUNBOOK.md).

## Validation

Local gates, real-wheel loopback evidence, and release status: [`docs/validation.md`](docs/validation.md).

## Important security & operational disclosures

- **Credential storage, clearing, and revocation:** `MAPLE_HERMES_API_KEY` is stored in the active Hermes profile's `.env` file and exported into the profile's runtime environment. UI/CLI masking hides input on screen; it is **not** encryption at rest. **Uninstalling `maple-provider` does not revoke your API key** and does not delete profile `.env` entries or `plugin-data/maple-provider/` directories. To stop access, unset `MAPLE_HERMES_API_KEY` in that profile (for example `hermes config unset MAPLE_HERMES_API_KEY`) **and** revoke the key at [app.maple.ai/settings/api/keys](https://app.maple.ai/settings/api/keys).
- **Isolation mode (`in_process` only):** Because `MapleProfile` overrides `create_client()` to supply the attested in-process transport, `hermes plugins validate` reports `isolation.host_ready: false`. Hermes refuses to load this provider under `plugins.isolation: host`; keep the default `plugins.isolation: in_process`.
- **Desktop key validation caveat:** Hermes Desktop's `/api/providers/validate` endpoint hardcodes built-in provider keys and reports `reachable: false` for plugin keys such as `MAPLE_HERMES_API_KEY`. Saving the key and using the model picker still work; actual key verification runs on the attested model list or first request.
- **Do not override the endpoint:** `provider: maple` plus any foreign `model.base_url` (or `providers.*` base URL) is unsupported. Hermes's model-switch validation may probe that foreign origin with your key outside `maple_provider`, and requests routed there skip `maple.invalid` entirely. Keep `model.base_url` unset/default when provider is `maple`.
- **Do not bypass the plugin with `provider: custom`:** Manually configuring `provider: custom` with `base_url: https://enclave.trymaple.ai/v1` bypasses `maple-provider` completely and sends plain TLS HTTP without AWS Nitro attestation, PCR0 verification, or Transport V2 encryption.
- **Network, upstream processing, and local files:** This plugin adds no telemetry or analytics and logs no API keys. Attestation, Sigstore release-evidence checks, model-list fetches, and encrypted inference requests still occur. Inside the attested enclave, plaintext model input is forwarded to the selected upstream inference provider; that provider's processing and retention terms are separate from Hermes and Maple. Hermes itself may write local conversation history and redacted request/response failure dumps to your Hermes profile directory.
- **Sentinel host & `hermes doctor`:** `https://maple.invalid/v1` is an intentional RFC 2606 non-resolving sentinel so any stray raw-HTTP probe dies locally instead of leaking plaintext traffic. `supports_health_check` is `False`, so `hermes doctor` skips raw `/models` probes cleanly.
- **Startup fallback caveat:** `create_client()` is lazy and performs no network I/O or attestation during initialization. However, if client construction raises at agent startup, Hermes may still fall back to another configured entry in `fallback_chain`.
- **Retries and duplicate-send honesty:** OpenAI SDK internal retries are disabled (`max_retries=0`), and Maple error classification always sets `should_fallback=False` and `should_rotate_credential=False`. For empty streams, pre-delta 5xx responses, and partial tool calls, Hermes uses up to two stream attempts; other configured retry loops may add attempts. `maple-sdk` adds at most one exact-contract recovery resend on `x-opensecret-error-contract` session errors. Non-classifier paths (prompt-cache warmer, `model_cost_guard` pricing, fast titling, catalog-miss probes) stay on `.invalid` or the scoped catalog. Inference is **not** exactly-once.
- **Hidden development backend override:** For internal dev-enclave testing only, `MAPLE_SDK_BACKEND` and `MAPLE_SDK_PCR0_ENV=development` may be set in the environment. They are intentionally omitted from `plugin.yaml` and Desktop settings; insecure `http://` URLs are rejected unconditionally.

## Documentation

- [Setup & troubleshooting (`docs/setup.md`)](https://github.com/MaplePrivacyLabs/hermes-maple-provider/blob/main/docs/setup.md)
- [Privacy, attestation & caching (`docs/privacy.md`)](https://github.com/MaplePrivacyLabs/hermes-maple-provider/blob/main/docs/privacy.md)
- [Supported platforms, wheels & profiles (`docs/platforms.md`)](https://github.com/MaplePrivacyLabs/hermes-maple-provider/blob/main/docs/platforms.md)
- [Security policy (`SECURITY.md`)](https://github.com/MaplePrivacyLabs/hermes-maple-provider/blob/main/SECURITY.md)

## License

MIT — see [LICENSE](https://github.com/MaplePrivacyLabs/hermes-maple-provider/blob/main/LICENSE).
