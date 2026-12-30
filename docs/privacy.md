# Privacy, Attestation & Data Path

## Exact request and response path

```text
1. Hermes Agent (chat, tools, vision, auxiliary tasks)
   │  uses MapleOpenAI / MapleAsyncOpenAI
   │  base_url = https://maple.invalid/v1   (max_retries = 0)
   ▼
2. HermesMapleTransport / AsyncHermesMapleTransport
   │  • rejects any host != maple.invalid and any route outside:
   │    GET /v1/models (incl. /maple/models → /v1/models),
   │    POST /v1/chat/completions, POST /v1/embeddings
   │  • strips Authorization & Host; extracts Bearer key per request
   ▼
3. maple-sdk (PyPI maple-sdk>=0.1,<0.2; upstream PyO3 package from MaplePrivacyLabs/Maple sdk/python)
   │  • verifies AWS Nitro attestation document + AWS certificate chain
   │  • checks PCR0 allowlist (production by default)
   │  • verifies Sigstore release evidence (PCR1/PCR2), with signed-PCR0 fallback
   │  • negotiates X25519MLKEM768 + HKDF/ChaCha20 session (~3,570 s TTL)
   │  • seals request headers, API key, and prompt body into Transport V2
   ▼
4. https://enclave.trymaple.ai  (AWS Nitro Enclave)
   │  • decrypts inside the attested enclave
   │  • sends the selected model input (prompts, tool content, images) to the upstream inference provider
   │  • streams provider output back through the encrypted enclave session
   ▼
5. maple-sdk decrypts response chunks and HermesMapleTransport streams bytes incrementally to Hermes
```

## What traffic still leaves your machine

This plugin adds **no analytics or telemetry**. The following network interactions still occur during normal operation:

- **Attestation & session establishment:** `maple-sdk` connects over HTTPS to `https://enclave.trymaple.ai` (`/v3/session`) to fetch and verify the enclave's AWS Nitro attestation document and establish a Transport V2 encrypted session.
- **Sigstore release-evidence verification:** `maple-sdk` checks release-evidence metadata in memory to verify enclave measurements after key exchange; if that check fails, the signed PCR0 allowlist is still required as the legacy fallback.
- **Attested model catalog:** `GET /v1/models` runs through the attested encrypted session with your explicit API key when listing models or validating setup credentials.
- **Encrypted inference:** `POST /v1/chat/completions` and `POST /v1/embeddings` are sealed inside Transport V2 (`/v2/request`). Inside the enclave, plaintext model input is forwarded to the selected upstream inference provider; provider processing and retention are separate from Hermes/Maple.
- **Logging:** Maple host diagnostics may retain coarse method/route/stage/outcome/reason/status/count metadata (not raw prompts, responses, or credentials), under host log-group retention policy. "No analytics" applies only to code added by this plugin.

## Credential and secret handling

- Apart from an explicitly supplied per-request key, `MAPLE_HERMES_API_KEY` is resolved only through `agent.secret_scope.get_secret`; the plugin never reads `MAPLE_API_KEY` and never opens `.env` directly.
- The API key is stripped from HTTP headers before entering `maple-sdk` and passed as a per-request argument; it is **not** cached on the shared `MapleClient` singleton.
- In Hermes, the key persists in the active profile's `.env` file and runtime process environment. Input masking in CLI/Desktop is display masking only, not encryption at rest. Uninstalling the plugin does not revoke the key.

## Caching honesty

- **No TUF disk cache:** `maple-sdk` configures `TufConfig::production().without_cache()`. Release-evidence verification is cached **in memory only** per process — do not expect or rely on a TUF cache directory on disk.
- **Provider cache namespace:** `maple-sdk` generates a random 32-byte provider-cache namespace per `MapleClient` instance (so per profile/backend env singleton); it is never persisted or written to `plugin-data/maple-provider/`. Cache partitioning is not a retention or unlinkability guarantee.
- **Model metadata cache:** Live `/v1/models` metadata (context windows, vision/tool flags, supported reasoning efforts) is held **in memory only**, keyed on `(active profile data_dir, backend_url, pcr0_env, SHA-256 prefix of API key)`, so profiles and keys never share cached catalog state.

## What stays local in Hermes

Hermes Agent continues to own its local runtime state inside your profile directory (`$HERMES_HOME`):

- Session transcripts, memory files, tool outputs, and configuration (`config.yaml`, `.env`).
- **Redacted failure dumps:** When an API call fails, Hermes's diagnostics may record redacted request bodies or partial outputs locally.
- The plugin itself writes no secret files or custom logs to `plugin-data/maple-provider/`.

## Fail-closed boundaries and caveats

- **Sentinel containment (`maple.invalid`):** Because `maple.invalid` is an RFC 2606 reserved non-resolving domain and `probe_models()` / `supports_health_check=False` / `get_model_context_length()` keep metadata lookups inside the attested path, any accidental raw-HTTP probe outside `create_client()` fails locally instead of leaking plaintext traffic to `enclave.trymaple.ai`.
- **No silent failover off Maple:** `classify_api_error` never returns `None` and sets `should_fallback=False` and `should_rotate_credential=False` on every error, including Nitro attestation failures.
- **Explicit Hermes fallbacks and auxiliary overrides:** User-configured `fallback_providers`, `auxiliary.*` providers, or per-task `auxiliary.*.fallback_chain` rules pointing at other providers can still route outside Maple. Additionally, if `create_client()` raises at agent startup, Hermes may fall back to another configured provider in `fallback_chain`.
- **Foreign `model.base_url` override:** With `provider: maple`, setting `model.base_url` to a non-default origin bypasses the sentinel/transport for that turn; Hermes model-switch validation can probe that origin with the key. Unset it (unsupported override) and never point it at `enclave.trymaple.ai` directly.
- **Custom provider bypass:** Configuring `provider: custom` with `base_url: https://enclave.trymaple.ai/v1` bypasses this plugin and does **not** perform Nitro attestation or Transport V2 encryption.
