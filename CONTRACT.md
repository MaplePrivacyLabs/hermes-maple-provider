# Frozen contract — v0.2.0

Lane A implements Part 1. Lane B exposes Part 2. Lane C tests against both.

## Part 1 — `maple_provider_native` (PyPI `maple-provider-native==0.2.0`, `abi3-py311`, zero runtime deps)

```python
MapleErrorKind = Literal[
    "Config", "Attestation", "Protocol", "Timeout", "Network", "Cancelled"
]


class MapleError(Exception):
    kind: MapleErrorKind
    message: str


class CancelToken:
    def cancel(self) -> None: ...  # thread-safe, idempotent
    @property
    def is_cancelled(self) -> bool: ...


class MapleResponse:
    status: int
    headers: list[tuple[str, str]]  # repeats preserved

    def iter_chunks(self) -> Iterator[bytes]: ...
    def cancel(self) -> None: ...
    def close(self) -> None: ...


class MapleClient:
    def __init__(
        self,
        base_url="https://enclave.trymaple.ai",
        pcr0_env="production",
        *,
        cache_namespace_root=None,
        allow_insecure_loopback=False,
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
- SDK framing/decryption/finality failures = `Protocol`; Nitro/PCR/release = `Attestation`; wrapper deadlines/reqwest timeout = `Timeout`; DNS/TCP = `Network`; CancelToken = `Cancelled`; bad URL/config/header = `Config`.
- `http://` rejected unless `allow_insecure_loopback=True` AND exact loopback host (`127.0.0.1`/`localhost`/`::1`). Plugin always passes `False`.
- Cancel: `request()` selects on token through attestation+Start; stream task selects on token per chunk. `response.cancel()` fires same token. Bounded channel capacity 8; `__next__` releases GIL via `allow_threads(blocking_recv)`; `Drop` only cancel+abort (never `block_on`).
- Deadlines: request deadline to Start; SSE then stream-idle per chunk; non-SSE keeps request deadline across body. Maple Rust `maple-sdk` git dep @ `6f14d258…` `default-features=false`; one process runtime; shared ReleaseVerifier per env (`new_with_release_verifier`).
- No generic httpx adapter in the native wheel; plugin owns HTTPX. `import maple_provider_native` must work with no third-party packages.

## Part 2 — plugin injection surface

- `maple_provider.sessions.set_sdk_factory(factory: Callable[..., MapleClient] | None) -> None`; `None` imports `maple_provider_native`. `sys.modules["maple_provider_native"]` injection also works.
- `maple_provider.sessions.reset_sessions() -> None`
- `maple_provider.catalog.clear_caches() -> None`; `profile.invalidate_catalog_cache()` calls it; restores initial fallback capabilities.

## Frozen profile facts

`name="maple"`, `base_url="https://maple.invalid/v1"`, `models_url="https://maple.invalid/maple/models"`, `hostname="maple.invalid"`, `hostnames=("maple.invalid",)`, `supports_health_check=False`, `strict_client=True`, `supports_vision=True`, `fallback_models=("deepseek-v4-1-flash-1214",)`, aux/vision default `deepseek-v4-1-flash-1214`, cold `model_capabilities` `{context_window:1048576, supports_vision:true, supports_tools:true, supports_reasoning:true}`, `HERMES_SKIP_TRANSPORT_WRAP=True`, async `_real_client=sync_client`, relative imports only, no private Hermes imports, `classify_api_error` never `None` + explicit `should_fallback=False`/`should_rotate_credential=False`.

## Frozen files (Phase 0)
`plugin.yaml`, `pyproject.toml` (no build-system/dev groups), `tests/fakes/fake_maple_sdk.py`, `CONTRACT.md`.
