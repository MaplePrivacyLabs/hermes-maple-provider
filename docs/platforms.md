# Platforms, Wheels & Multi-Profile Support

## Hermes compatibility

- **Minimum Hermes version:** `requires_hermes: ">=1.0.6"` (validated against Hermes `1.0.6` and current `main`).
- **Isolation mode:** `plugins.isolation: in_process` only. `MapleProfile` overrides `create_client()` to supply the attested in-process client, so `isolation.host_ready` is `false` and `plugins.isolation: host` refuses to load the provider (matching built-in/official native-SDK provider plugins).
- **Python runtime:** `requires-python = ">=3.11"`. `maple-provider-native` ships `cp311-abi3` wheels compatible with **Python 3.11, 3.12, 3.13, and 3.14**, with **zero runtime Python dependencies** (`openai` and `httpx` are supplied by Hermes).

## `maple-provider-native` wheel matrix

`maple-provider-native` targets **seven wheels across five OS/architecture platforms**. Release intent: CI-built with Sigstore provenance + PyPI OIDC.

**Current validation status:** macOS arm64 wheel is built locally and passes import + full 64-test sync/async stream suite on Python 3.11–3.14; Hermes 1.0.6 + current main `--install-deps` validate locally. CI dry-run has already passed full 64-test loopback on py3.11+3.14 for macOS arm64, manylinux x64/arm64, musllinux x64/arm64, and win_amd64; **macOS Intel (`macos-26-intel`) remains build-only pending a completed runner**:

| Target wheel | OS / Arch | Python ABI | Verification policy |
| --- | --- | --- | --- |
| `macosx_arm64` | macOS Apple Silicon | `cp311-abi3` (3.11–3.14) | Import + sync/async stream smoke |
| `macosx_x86_64` | macOS Intel | `cp311-abi3` (3.11–3.14) | Import + stream smoke (or marked build-only if native runner unavailable) |
| `manylinux_x86_64` | Linux glibc x86_64 | `cp311-abi3` (3.11–3.14) | Import + sync/async stream smoke |
| `manylinux_aarch64` | Linux glibc ARM64 | `cp311-abi3` (3.11–3.14) | Import + sync/async stream smoke |
| `musllinux_x86_64` | Linux musl (Alpine) x86_64 | `cp311-abi3` (3.11–3.14) | Import + stream smoke (or marked build-only if cross-compiled) |
| `musllinux_aarch64` | Linux musl (Alpine) ARM64 | `cp311-abi3` (3.11–3.14) | Import + stream smoke (or marked build-only if cross-compiled) |
| `win_amd64` | Windows x86_64 | `cp311-abi3` (3.11–3.14) | Import + sync/async stream smoke |

Each release notes which target artifacts completed live import+stream smoke tests on native runners versus build-only cross-compilation.

## Supported Hermes surfaces

All five surfaces use the **same four-step setup** (install plugin + accept `maple-provider-native`, confirm paid plan + create key, paste key, pick model):

- **Hermes CLI (macOS, Linux, Windows):** Interactive `hermes plugins install maple-provider`, `hermes plugins config maple-provider`, `hermes model`.
- **Hermes Desktop:** Install from the Plugins catalog, paste `MAPLE_HERMES_API_KEY` under **Plugins → Maple → Settings**, and pick a model under **Settings → Model**. Note that Desktop's `/api/providers/validate` endpoint hardcodes built-in keys and reports `reachable: false` for plugin keys; actual verification runs during model listing / first completion.
- **SSH / headless terminals:** Use `hermes plugins install maple-provider --yes-deps` to accept `maple-provider-native` non-interactively, then `hermes plugins config maple-provider` and `hermes model`.
- **Docker / containers:** Because attestation and encryption run entirely in process, **no `--network=host`, loopback proxy, or published local ports are required**. Only standard outbound HTTPS (`443`) to `enclave.trymaple.ai` (and Sigstore release-evidence hosts) is needed.
- **Hermes Cloud:** Identical four-step plugin flow (`--yes-deps` supported); no local daemon or companion desktop app is needed.

## Multi-profile isolation (`HERMES_HOME`)

In multi-profile setups (such as a multiplexed Hermes gateway or Desktop serving multiple profiles in one process):

- `maple_provider` resolves `plugin_data_dir("maple-provider")` on **every** session and catalog lookup (never cached across profile switches).
- `MapleClient` singletons are keyed by `(backend_url, pcr0_env, str(data_dir))`, so two profiles never share an attestation client singleton.
- Live `/v1/models` metadata caches are keyed by `(data_dir, backend_url, pcr0_env, key_hash)`, so two profiles — or two different keys within the same profile — never share cached catalog metadata or auth.
- Use **one dedicated Maple API key per Hermes profile**. Clearing a key or uninstalling the plugin in one profile does not revoke the key in Maple; revoke retired keys at [app.maple.ai/settings/api/keys](https://app.maple.ai/settings/api/keys).
