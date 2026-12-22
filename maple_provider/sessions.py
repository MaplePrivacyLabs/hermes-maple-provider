"""Process-wide MapleClient session singleton table and credential helpers."""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from agent.secret_scope import get_secret
from hermes_cli.config import get_env_value

from . import paths

DEFAULT_BACKEND_URL = "https://enclave.trymaple.ai"
DEFAULT_PCR0_ENV = "production"
VALID_PCR0_ENVS = frozenset({"production", "development"})

API_KEY_ENV_VAR = "MAPLE_HERMES_API_KEY"
BACKEND_ENV_VAR = "MAPLE_SDK_BACKEND"
PCR0_ENV_VAR = "MAPLE_SDK_PCR0_ENV"

_LOCK = threading.RLock()
_SESSIONS: dict[tuple[str, str, str], Any] = {}
_SDK_FACTORY: Callable[..., Any] | None = None


class _LocalCancelToken:
    """Fallback thread-safe cancel token when a custom test factory omits CancelToken."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)


def _config_error(message: str) -> Exception:
    from .transport import MapleConfigError

    return MapleConfigError(message)


def resolve_backend_config() -> tuple[str, str]:
    """Resolve and strictly validate `(backend_url, pcr0_env)`.

    Honors only the hidden debug environment pair `MAPLE_SDK_BACKEND` and
    `MAPLE_SDK_PCR0_ENV`. Strictly requires `https://` and a valid PCR0 environment.
    """
    raw_backend = os.environ.get(BACKEND_ENV_VAR, "").strip()
    backend_url = (raw_backend or DEFAULT_BACKEND_URL).rstrip("/")
    parsed = urlparse(backend_url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise _config_error(
            f"Invalid Maple backend URL {backend_url!r}: only https:// URLs with a valid host are allowed."
        )
    if parsed.username is not None or parsed.password is not None:
        raise _config_error(
            "Invalid Maple backend URL: embedded credentials are not allowed."
        )

    raw_pcr0 = os.environ.get(PCR0_ENV_VAR, "").strip().lower()
    pcr0_env = raw_pcr0 or DEFAULT_PCR0_ENV
    if pcr0_env not in VALID_PCR0_ENVS:
        raise _config_error(
            f"Invalid {PCR0_ENV_VAR}={pcr0_env!r}: expected 'production' or 'development'."
        )
    return backend_url, pcr0_env


def get_session_key() -> tuple[str, str, str]:
    """Return `(backend_url, pcr0_env, str(data_dir))` for the active Hermes profile."""
    backend_url, pcr0_env = resolve_backend_config()
    data_dir = paths.get_data_dir()
    return (backend_url, pcr0_env, str(data_dir))


def _load_maple_sdk_module() -> Any:
    """Load `maple_sdk` lazily, honoring any `sys.modules['maple_sdk']` injection."""
    injected = sys.modules.get("maple_sdk")
    if injected is not None:
        return injected
    try:
        import maple_sdk  # type: ignore[import-not-found]
    except ImportError as exc:
        raise _config_error(
            "The `maple-sdk` package is not installed. Re-enable `maple-provider` and accept its Python dependency."
        ) from exc
    return maple_sdk


def set_sdk_factory(factory: Callable[..., Any] | None) -> None:
    """Override `MapleClient` creation for tests; pass `None` to restore `import maple_sdk`."""
    global _SDK_FACTORY
    with _LOCK:
        _SDK_FACTORY = factory
        _SESSIONS.clear()


def reset_sessions() -> None:
    """Clear the process-wide `MapleClient` singleton table."""
    with _LOCK:
        _SESSIONS.clear()


def get_client() -> Any:
    """Return the process-wide singleton `MapleClient` for the active profile and backend."""
    key = get_session_key()
    backend_url, pcr0_env, _data_dir = key
    with _LOCK:
        existing = _SESSIONS.get(key)
        if existing is not None:
            return existing
        factory = _SDK_FACTORY
        if factory is None:
            sdk = _load_maple_sdk_module()
            factory = sdk.MapleClient
        client = factory(
            base_url=backend_url,
            pcr0_env=pcr0_env,
            allow_insecure_loopback=False,
        )
        _SESSIONS[key] = client
        return client


def make_cancel_token(sdk_client: Any = None) -> Any:
    """Allocate a `CancelToken` compatible with *sdk_client* before starting a request."""
    if sdk_client is not None:
        client_mod = sys.modules.get(type(sdk_client).__module__)
        token_cls = getattr(client_mod, "CancelToken", None)
        if callable(token_cls):
            return token_cls()

    injected = sys.modules.get("maple_sdk")
    if injected is not None:
        token_cls = getattr(injected, "CancelToken", None)
        if callable(token_cls):
            return token_cls()

    with _LOCK:
        has_custom_factory = _SDK_FACTORY is not None

    if not has_custom_factory:
        sdk = _load_maple_sdk_module()
        token_cls = getattr(sdk, "CancelToken", None)
        if callable(token_cls):
            return token_cls()

    return _LocalCancelToken()


def resolve_api_key(explicit_api_key: str | None = None) -> str:
    """Resolve `MAPLE_HERMES_API_KEY` through Hermes's profile-scoped secret helpers.

    Never reads `MAPLE_API_KEY` or opens `.env` directly.
    """
    if isinstance(explicit_api_key, str) and explicit_api_key.strip():
        return explicit_api_key.strip()

    scoped = get_secret(API_KEY_ENV_VAR)
    if isinstance(scoped, str) and scoped.strip():
        return scoped.strip()

    configured = get_env_value(API_KEY_ENV_VAR)
    if isinstance(configured, str) and configured.strip():
        return configured.strip()

    return ""
