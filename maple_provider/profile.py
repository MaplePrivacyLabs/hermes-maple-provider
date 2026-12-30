"""Hermes `ProviderProfile` implementation for Maple confidential inference."""

from __future__ import annotations

from typing import Any

from providers.base import ProviderProfile

from . import catalog, sessions
from .client import MapleOpenAI, build_sync_client
from .errors import classify
from .setup_flow import run_maple_setup_flow
from .transport import SENTINEL_BASE_URL, SENTINEL_HOST, SENTINEL_MODELS_URL


class MapleProfile(ProviderProfile):
    """In-process attested and encrypted Maple provider profile."""

    def __init__(self, **overrides: Any) -> None:
        self._initial_capabilities: dict[str, dict[str, Any]] = {}
        defaults: dict[str, Any] = {
            "name": "maple",
            "api_mode": "chat_completions",
            "display_name": "Maple",
            "description": "Private AI for Hermes. Your data stays yours.",
            "signup_url": "https://app.maple.ai/settings/api/keys/new",
            "env_vars": (sessions.API_KEY_ENV_VAR,),
            "secret_env_vars": (sessions.API_KEY_ENV_VAR,),
            "base_url": SENTINEL_BASE_URL,
            "models_url": SENTINEL_MODELS_URL,
            "hostname": SENTINEL_HOST,
            "hostnames": (SENTINEL_HOST,),
            "auth_type": "api_key",
            "supports_health_check": False,
            "supports_model_listing": True,
            "strict_client": True,
            "supports_vision": True,
            "fallback_models": catalog.FALLBACK_MODELS,
            "default_aux_model": catalog.DEFAULT_FALLBACK_MODEL,
            "model_capabilities": dict(catalog.COLD_MODEL_CAPABILITIES),
            "classify_api_error": classify,
            "model_setup_flow": run_maple_setup_flow,
            "setup_reasoning_efforts": self.supported_reasoning_efforts,
        }
        defaults.update(overrides)
        super().__init__(**defaults)

    @property
    def model_capabilities(self) -> dict[str, dict[str, Any]]:
        """Profile-scoped live capability map (atomically refreshed by `fetch_models`)."""
        return catalog.get_model_capabilities()

    @model_capabilities.setter
    def model_capabilities(self, value: dict[str, dict[str, Any]]) -> None:
        self._initial_capabilities = dict(value) if isinstance(value, dict) else {}

    def create_client(self, **client_kwargs: Any) -> MapleOpenAI:
        """Lazily construct a `MapleOpenAI` client (no attestation, network, or env key read)."""
        kwargs = dict(client_kwargs)
        kwargs.setdefault("base_url", self.base_url)
        kwargs.setdefault("max_retries", 0)
        return build_sync_client(**kwargs)

    def fetch_models(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 8.0,
    ) -> list[str] | None:
        """Return chat+tool Maple model IDs via attested transport and atomically refresh capabilities."""
        return catalog.fetch_models(
            api_key=api_key,
            base_url=base_url,
            default_base_url=self.base_url,
            models_url=self.models_url,
            timeout=timeout,
        )

    def probe_models(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout: float = 5.0,
    ) -> tuple[list[str] | None, str, str]:
        """Answer `/models` probe via attested transport; returns `(None, probed_url, base_url)` on failure."""
        return catalog.probe_models(
            base_url=base_url,
            api_key=api_key,
            default_base_url=self.base_url,
            models_url=self.models_url,
            timeout=timeout,
        )

    def validate_setup_api_key(self, api_key: str, *, base_url: str = "") -> bool:
        """Validate a Maple API key via an explicit keyed attested `/v1/models` request."""
        return catalog.validate_setup_api_key(
            api_key,
            base_url=base_url,
            default_base_url=self.base_url,
            models_url=self.models_url,
        )

    def get_model_context_length(self, model: str) -> int | None:
        """Return context window for *model* from the active profile's Maple catalog."""
        return catalog.get_model_context_length(model)

    def supported_reasoning_efforts(self, model: str | None) -> tuple[str, ...] | None:
        """Return weak-to-strong supported reasoning efforts for *model*, () if non-reasoning, or None if unknown."""
        return catalog.get_supported_reasoning_efforts(model)

    def build_api_kwargs_extras(
        self,
        *,
        reasoning_config: dict[str, Any] | None = None,
        **context: Any,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Clamp Hermes reasoning settings to top-level `reasoning_effort` (live catalog or cold default fallback)."""
        return catalog.build_reasoning_kwargs_extras(
            model=context.get("model"),
            reasoning_config=reasoning_config,
        )

    def resolve_aux_model(self, *, vision: bool = False) -> str:
        """Pick a Free-access live auxiliary model (fallback: `deepseek-v4-1-flash-1214`)."""
        return catalog.select_aux_model(vision=vision)

    def default_vision_model(self) -> str | None:
        """Pick a Free-access live vision model (fallback: `deepseek-v4-1-flash-1214`)."""
        return catalog.select_aux_model(vision=True)

    def invalidate_catalog_cache(self) -> None:
        """Drop in-process Maple catalog caches and restore cold fallback capabilities."""
        catalog.clear_caches()

    def missing_credentials_hint(self) -> str | None:
        """Actionable setup hint appended when `MAPLE_HERMES_API_KEY` is missing."""
        return (
            "Configure MAPLE_HERMES_API_KEY via `hermes plugins config maple-provider` "
            "(paid Maple plan required for chat; create a dedicated key at "
            "https://app.maple.ai/settings/api/keys/new)."
        )


profile = MapleProfile()
