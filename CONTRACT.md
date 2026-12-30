# Frozen contract — v0.3.0

## Part 1 — `maple_sdk` (PyPI `maple-sdk>=0.1,<0.2`, `cp311-abi3`, zero runtime deps)

Owned and published by `MaplePrivacyLabs/Maple` (`sdk/python`, workflow `.github/workflows/sdk-publish-pypi.yml`, environment `sdk-pypi`). `maple-sdk 0.1.0` is published on PyPI with 7 prebuilt `cp311-abi3` wheels (`macosx_11_0` arm64/x86_64, `manylinux_2_28` x86_64/aarch64, `musllinux_1_2` x86_64/aarch64, `win_amd64`; CPython 3.11–3.14 GIL, no sdist, free-threaded unsupported), inline `py.typed` and `_native.pyi` type stubs, and zero runtime Python dependencies.

```python
ErrorKind = Literal[
    "Config", "Attestation", "Protocol", "Timeout", "Network", "Cancelled"
]
Pcr0Environment = Literal["production", "development"]


class MapleError(Exception):
    kind: ErrorKind
    message: str


class CancelToken:
    def __init__(self) -> None: ...
    def cancel(self) -> None: ...  # thread-safe, idempotent
    @property
    def is_cancelled(self) -> bool: ...


class MapleResponse:
    @property
    def status(self) -> int: ...
    @property
    def headers(self) -> list[tuple[str, str]]: ...  # repeats preserved

    def __enter__(self) -> Self: ...
    def __exit__(self, _exc_type, _exc_value, _traceback) -> None: ...
    def iter_chunks(self) -> Self: ...
    def __iter__(self) -> Self: ...
    def __next__(self) -> bytes: ...
    def cancel(self) -> None: ...
    def close(self) -> None: ...


class MapleClient:
    def __init__(
        self,
        base_url: str = "https://enclave.trymaple.ai",
        pcr0_env: Pcr0Environment = "production",
        *,
        cache_namespace_root: bytes | str | None = None,
        allow_insecure_loopback: bool = False,
    ) -> None: ...
    def request(
        self,
        method: str,
        path: str,
        headers: Sequence[tuple[str, str]],
        body: bytes | None,
        api_key: str,
        *,
        request_timeout_s: float = 300.0,
        stream_idle_timeout_s: float = 360.0,
        cancel_token: CancelToken | None = None,
    ) -> MapleResponse: ...
```

- Backend 4xx/5xx are `MapleResponse` (status/headers/body), never `MapleError`.
- SDK framing/decryption/finality failures = `Protocol`; Nitro/PCR/release = `Attestation`; wrapper deadlines/reqwest timeout = `Timeout`; DNS/TCP = `Network`; `CancelToken` = `Cancelled`; bad URL/config/header or forked-child runtime reuse = `Config`.
- `http://` rejected unless `allow_insecure_loopback=True` AND exact loopback host (`127.0.0.1`/`localhost`/`::1`). Plugin always passes `False`.
- Cancel: `request()` selects on token through attestation+Start; stream task selects on token per chunk. `response.cancel()` fires the request's token; `response.close()` stops only that response without cancelling a shared `CancelToken`.
- Deadlines: request deadline to Start (default 300s); SSE then stream-idle per chunk (default 360s); non-SSE keeps both deadlines across body. Shared in-process runtime and per-env release verifier live in upstream `maple-sdk`.
- No generic httpx adapter in `maple-sdk`; plugin owns HTTPX. `import maple_sdk` must work with no third-party packages.

## Part 2 — plugin injection surface

- `maple_provider.sessions.set_sdk_factory(factory: Callable[..., MapleClient] | None) -> None`; `None` imports `maple_sdk`. `sys.modules["maple_sdk"]` injection also works.
- `maple_provider.sessions.reset_sessions() -> None`
- `maple_provider.catalog.clear_caches() -> None`; `profile.invalidate_catalog_cache()` calls it; restores initial fallback capabilities.

## Frozen profile facts

`name="maple"`, `base_url="https://maple.invalid/v1"`, `models_url="https://maple.invalid/maple/models"`, `hostname="maple.invalid"`, `hostnames=("maple.invalid",)`, `supports_health_check=False`, `strict_client=True`, `supports_vision=True`, `fallback_models=("deepseek-v4-1-flash-1214",)`, aux/vision default `deepseek-v4-1-flash-1214`, cold `model_capabilities` `{context_window:1048576, supports_vision:true, supports_tools:true, supports_reasoning:true}`, `HERMES_SKIP_TRANSPORT_WRAP=True`, async `_real_client=sync_client`, relative imports only, no private Hermes imports, `classify_api_error` never `None` + explicit `should_fallback=False`/`should_rotate_credential=False`.

## Frozen files
`plugin.yaml`, `pyproject.toml` (no `build-system` / dev groups), `tests/fakes/fake_maple_sdk.py`, `CONTRACT.md`.
