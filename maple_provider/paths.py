"""Profile-scoped data directory resolution for the Maple provider plugin."""

from __future__ import annotations

from pathlib import Path

from plugins.plugin_storage import plugin_data_dir

PLUGIN_NAME = "maple-provider"


def get_data_dir() -> Path:
    """Resolve the active Hermes profile's Maple plugin data directory on every call.

    Never caches the resolved path so multi-profile switches always isolate state.
    """
    return plugin_data_dir(PLUGIN_NAME)
