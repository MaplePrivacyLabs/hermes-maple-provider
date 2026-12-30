# Platforms, Wheels & Multi-Profile Support

## Hermes compatibility

- **Minimum Hermes version:** `requires_hermes: ">=1.0.6"` (validated against Hermes `1.0.6` and current `main`).
- **Isolation mode:** `plugins.isolation: in_process` only. `MapleProfile` overrides `create_client()` to supply the attested in-process client, so `isolation.host_ready` is `false` and `plugins.isolation: host` refuses to load the provider (matching built-in/official SDK provider plugins).
- **Python runtime:** `requires-python = ">=3.11"`. `maple-sdk` (`>=0.1,<0.2`) ships prebuilt `cp311-abi3` wheels targeting **CPython 3.11, 3.12, 3.13, and 3.14 with the GIL enabled**, with **zero runtime Python dependencies** (`openai` and `httpx` are supplied by Hermes).
- **Unsupported builds:** No source distribution (`sdist`) is published, and free-threaded Python builds (`3.13t`, `3.14t`) are unsupported.

## Upstream `maple-sdk` wheel matrix

`maple-sdk` is maintained in [`MaplePrivacyLabs/Maple` (`sdk/python`)](https://github.com/MaplePrivacyLabs/Maple/tree/master/sdk/python) and published via `.github/workflows/sdk-publish-pypi.yml` (GitHub environment `sdk-pypi`, Sigstore provenance + PyPI Trusted Publishing). **`maple-sdk 0.1.0` is published on [PyPI](https://pypi.org/project/maple-sdk/)**, so Hermes resolves and installs `maple-sdk>=0.1,<0.2` directly from PyPI by default. Optional local-wheel overrides via `UV_FIND_LINKS` are only needed for local or offline SDK development (see [`RUNBOOK.md`](../RUNBOOK.md)).

`maple-sdk 0.1.0` publishes **seven prebuilt `cp311-abi3` wheels** (tested on both CPython 3.11 and 3.14; CPython 3.11–3.14 GIL enabled, no sdist, free-threaded unsupported):

| Target wheel tag | OS / Arch | Minimum OS / libc | Python ABI |
| --- | --- | --- | --- |
| `macosx_11_0_arm64` | macOS Apple Silicon | macOS 11.0+ | `cp311-abi3` (CPython 3.11–3.14 GIL) |
| `macosx_11_0_x86_64` | macOS Intel | macOS 11.0+ | `cp311-abi3` (CPython 3.11–3.14 GIL) |
| `manylinux_2_28_x86_64` | Linux glibc x86_64 | glibc 2.28+ | `cp311-abi3` (CPython 3.11–3.14 GIL) |
| `manylinux_2_28_aarch64` | Linux glibc ARM64 | glibc 2.28+ | `cp311-abi3` (CPython 3.11–3.14 GIL) |
| `musllinux_1_2_x86_64` | Linux musl (Alpine) x86_64 | musl 1.2+ | `cp311-abi3` (CPython 3.11–3.14 GIL) |
| `musllinux_1_2_aarch64` | Linux musl (Alpine) ARM64 | musl 1.2+ | `cp311-abi3` (CPython 3.11–3.14 GIL) |
| `win_amd64` | Windows x86_64 | Windows x64 | `cp311-abi3` (CPython 3.11–3.14 GIL) |

## Supported Hermes surfaces

All five surfaces use the **same four-step setup** (install plugin + accept `maple-sdk`, confirm paid plan + create key, paste key, pick model). Bare-name/catalog installation and Desktop catalog discovery require the Nous catalog listing; before acceptance install from the public Git repository or a local checkout.

- **Hermes CLI (macOS, Linux, Windows):** Interactive `hermes plugins install maple-provider` (once catalog-listed; otherwise install the Git URL), `hermes plugins config maple-provider`, `hermes model`.
- **Hermes Desktop:** Install from the Plugins catalog once listed (or install the Git URL), paste `MAPLE_HERMES_API_KEY` under **Plugins → Maple → Settings**, and pick a model under **Settings → Model**. Note that Desktop's `/api/providers/validate` endpoint hardcodes built-in keys and reports `reachable: false` for plugin keys; actual verification runs during model listing / first completion.
- **SSH / headless terminals:** Use `hermes plugins install maple-provider --yes-deps` to accept `maple-sdk` non-interactively, then `hermes plugins config maple-provider` and `hermes model`.
- **Docker / containers:** Because attestation and encryption run entirely in process, **no `--network=host`, loopback proxy, or published local ports are required**. Only standard outbound HTTPS (`443`) to `enclave.trymaple.ai` (and Sigstore release-evidence hosts) is needed.
- **Hermes Cloud:** Identical four-step plugin flow (`--yes-deps` supported); no local daemon or companion desktop app is needed.

## Multi-profile isolation (`HERMES_HOME`)

In multi-profile setups (such as a multiplexed Hermes gateway or Desktop serving multiple profiles in one process):

- `maple_provider` resolves `plugin_data_dir("maple-provider")` on **every** session and catalog lookup (never cached across profile switches).
- `MapleClient` singletons are keyed by `(backend_url, pcr0_env, str(data_dir))`, so two profiles never share an attestation client singleton.
- Live `/v1/models` metadata caches are keyed by `(data_dir, backend_url, pcr0_env, key_hash)`, so two profiles — or two different keys within the same profile — never share cached catalog metadata or auth.
- Use **one dedicated Maple API key per Hermes profile**. Clearing a key or uninstalling the plugin in one profile does not revoke the key in Maple; revoke retired keys at [app.maple.ai/settings/api/keys](https://app.maple.ai/settings/api/keys).
