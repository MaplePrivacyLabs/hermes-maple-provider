# Security Policy

## Reporting a vulnerability

Please report security vulnerabilities privately to Maple Privacy Labs rather than opening a public GitHub issue:

- Email: **security@opensecret.cloud** (or private security advisory on `MaplePrivacyLabs/hermes-maple-provider` / `MaplePrivacyLabs/Maple`).

Include the Hermes version, plugin version (`maple-provider`), `maple-sdk` version, OS/architecture, and minimal reproduction steps. Do not include live Maple API keys or sensitive user prompts in reports.

## Security architecture & guarantees

- **In-process attestation and encryption:** Requests from Hermes target only the RFC 2606 non-resolving sentinel `https://maple.invalid/v1`. `HermesMapleTransport` and `AsyncHermesMapleTransport` reject any foreign host or unlisted path and hand allowed requests directly to `maple-sdk` (`>=0.1,<0.2`, published on PyPI from `MaplePrivacyLabs/Maple` `sdk/python` as zero-dependency prebuilt `cp311-abi3` wheels with Sigstore provenance, wrapping the Maple Rust `OpenSecretClient`) in process.
- **Fail-closed attestation:** Before any API key or prompt leaves the client, `maple-sdk` verifies the AWS Nitro attestation document, AWS certificate chain, and signed PCR0 allowlist (`production` by default). For official environments, Sigstore release evidence is checked after key exchange, with the signed PCR0 check as the fallback. Attestation failures map to non-retryable `server_error` with `should_fallback=False` and `should_rotate_credential=False` (never `ssl_cert_verification`, so Hermes does not suggest weakening TLS CA settings).
- **No silent failover off Maple:** `classify_api_error` never returns `None` and sets `should_fallback=False` and `should_rotate_credential=False` on every verdict.
- **HTTPS-only backend policy:** `MAPLE_SDK_BACKEND` defaults to `https://enclave.trymaple.ai` and strictly rejects `http://` URLs (`allow_insecure_loopback=False` is always enforced by the plugin).
- **Per-request credential handling:** `MAPLE_HERMES_API_KEY` is read through Hermes's `agent.secret_scope.get_secret` only, stripped from outgoing HTTP headers, and passed per request into `maple-sdk`. It is never stored on the shared `MapleClient` singleton, and `MAPLE_API_KEY` is never read.

## Known boundaries and operational caveats

1. **API key storage & revocation:** Hermes stores `MAPLE_HERMES_API_KEY` in the active profile's `.env` file and runtime process environment. Input masking in CLI/Desktop prevents shoulder surfing only; it is **not** encryption at rest. **Uninstalling `maple-provider` does not revoke your key** and does not automatically scrub profile `.env` or `plugin-data/maple-provider/`. Always clear the key in Hermes and revoke it at [app.maple.ai/settings/api/keys](https://app.maple.ai/settings/api/keys).
2. **`plugins.isolation: host` is unsupported:** `MapleProfile.create_client()` returns a live in-process transport client, so `isolation.host_ready` is `false`. Hermes refuses to load `maple-provider` under `plugins.isolation: host`; use the default `plugins.isolation: in_process`.
3. **Desktop `/api/providers/validate` gap:** Hermes Desktop's key-validation endpoint checks only a hardcoded list of built-in keys and reports `reachable: false` for plugin-defined keys like `MAPLE_HERMES_API_KEY`. Validation occurs on the attested `/v1/models` call or first prompt instead.
4. **Custom provider bypass:** Manually pointing `provider: custom` at `https://enclave.trymaple.ai/v1` bypasses this plugin completely and uses plain TLS without Nitro attestation or Transport V2 encryption.
5. **Local Hermes artifacts & failure dumps:** Hermes may store local conversation history and redacted request/response failure dumps on disk inside your Hermes profile directory.
6. **Startup fallback caveat:** If `create_client()` raises during agent startup, Hermes may still fall back to another configured entry in `fallback_chain`. Keep `fallback_providers: []` and per-task `auxiliary.*.fallback_chain: []` if you require strict Maple-only operation.
7. **Caching behavior:** Release-evidence checks are shared in memory only (`TufConfig::production().without_cache()` — there is no TUF disk cache). `maple-sdk` uses a random per `MapleClient` 32-byte provider cache namespace and writes no secrets to `plugin-data/maple-provider/`.
