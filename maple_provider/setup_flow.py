"""Interactive `hermes model` setup flow for Maple (no Base URL prompt, paid-plan guidance)."""

from __future__ import annotations

from typing import Any

from agent.secret_scope import secret_source_label
from hermes_cli.auth_model_picker import prompt_model_selection
from hermes_cli.config import save_env_value_secure
from hermes_cli.model_setup import note_setup_failure, persist_model_selection
from hermes_cli.setup import prompt

from . import catalog, sessions

MAPLE_APP_URL = "https://app.maple.ai"
MAPLE_KEYS_URL = "https://app.maple.ai/settings/api/keys/new"


def _print_paid_plan_guidance() -> None:
    print()
    print("Maple confidential inference setup")
    print(f"  1. Sign in at {MAPLE_APP_URL} and confirm an eligible paid Maple plan.")
    print(
        "     Chat Completions requires a paid plan on every auth method (a 'Free' model"
    )
    print("     label does not grant unpaid API completions).")
    print(f"  2. Create one dedicated key for this Hermes profile at {MAPLE_KEYS_URL}")
    print("     and copy it before closing (keys are shown once).")
    print()


def _prompt_api_key(existing_key: str) -> tuple[str, bool, bool]:
    """Prompt for `MAPLE_HERMES_API_KEY`.

    Returns `(api_key, changed, cancelled)`.
    """
    if existing_key:
        source_note = secret_source_label(sessions.API_KEY_ENV_VAR)
        print(f"  {sessions.API_KEY_ENV_VAR} is configured{source_note}.")
        question = f"Enter a new {sessions.API_KEY_ENV_VAR} (or press Enter to keep the existing key)"
        default = ""
    else:
        question = f"Paste your {sessions.API_KEY_ENV_VAR}"
        default = None

    try:
        entered = prompt(question, default=default, password=True)
    except (KeyboardInterrupt, EOFError, SystemExit):
        print("Cancelled.")
        return "", False, True

    cleaned = (entered or "").strip()
    if not cleaned:
        if existing_key:
            return existing_key, False, False
        return "", False, False
    return cleaned, cleaned != existing_key, False


def run_maple_setup_flow(
    config: Any, current_model: str = "", args: Any = None
) -> None:
    """Custom `ProviderProfile.model_setup_flow(config, current_model, args)` for Maple.

    Never prompts for a Base URL or prints the internal sentinel hostname.
    """
    del args
    from . import profile as profile_module

    profile = profile_module.profile

    _print_paid_plan_guidance()

    existing_key = sessions.resolve_api_key()
    api_key, changed, cancelled = _prompt_api_key(existing_key)
    if cancelled:
        note_setup_failure("auth")
        return
    if not api_key:
        print(
            f"No {sessions.API_KEY_ENV_VAR} provided. Configure it via `hermes plugins config maple-provider`."
        )
        note_setup_failure("auth")
        return

    print("  Verifying Maple API key against the attested Maple catalog...")
    if not profile.validate_setup_api_key(api_key, base_url=profile.base_url):
        print("  Could not verify your Maple API key.")
        print(
            f"  Check that the key is active at {MAPLE_KEYS_URL} and that your network can reach Maple."
        )
        note_setup_failure("auth")
        return

    live_models = catalog.cached_model_ids(api_key)
    if live_models:
        model_list = list(live_models)
        print(f"  Found {len(model_list)} attested Maple model(s).")
    else:
        model_list = list(profile.fallback_models)
        if not model_list:
            print("  No Maple models available.")
            note_setup_failure("no_models")
            return
        print(
            "  Could not refresh the live Maple catalog; showing fallback Maple models."
        )

    selected = prompt_model_selection(
        model_list,
        current_model=current_model,
        confirm_provider=profile.name,
        title="Select default Maple model:",
    )
    if not selected:
        print("No change.")
        return

    if changed or not existing_key:
        try:
            stored = save_env_value_secure(sessions.API_KEY_ENV_VAR, api_key)
        except Exception as exc:
            print(f"  Could not save {sessions.API_KEY_ENV_VAR}: {exc}")
            note_setup_failure("save")
            return
        if isinstance(stored, dict) and stored.get("success") is False:
            print(
                f"  Could not save {sessions.API_KEY_ENV_VAR}: {stored.get('error', 'write refused')}"
            )
            note_setup_failure("save")
            return

    saved = persist_model_selection(
        selected,
        profile.name,
        base_url=profile.base_url,
        api_mode=profile.api_mode,
    )
    if isinstance(config, dict) and isinstance(saved, dict):
        config["model"] = dict(saved)

    print(f"Default model set to: {selected} (via {profile.display_name})")
