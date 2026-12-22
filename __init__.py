"""Maple confidential inference model-provider plugin for Hermes Agent."""

from __future__ import annotations

from providers import register_provider

from .maple_provider.profile import profile

register_provider(profile)

__all__ = ["profile"]
