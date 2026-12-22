"""Shared payloads for the Maple provider suite (scanner-safe keys only)."""

from __future__ import annotations

import json
from typing import Any

BASE_URL = "https://maple.invalid/v1"
MODELS_URL = "https://maple.invalid/maple/models"
KEY = "maple-test-key-1"
DEFAULT_MODEL = "deepseek-v4-1-flash-1214"


def model(
    model_id: str = DEFAULT_MODEL,
    *,
    access: str = "free",
    chat: bool = True,
    vision: bool = True,
    tool_use: bool = True,
    reasoning: bool = True,
    tasks: tuple[str, ...] = ("generate",),
    context_window: int = 1048576,
    max_context_tokens: int | None = None,
    max_completion_tokens: int = 65536,
    supported_efforts: tuple[str, ...] = ("low", "medium", "high"),
    mandatory: bool = False,
    default_enabled: bool = True,
    default_effort: str = "medium",
    **extra: Any,
) -> dict[str, Any]:
    row = {
        "id": model_id,
        "display_name": extra.pop("display_name", model_id),
        "context_window": context_window,
        "max_context_tokens": max_context_tokens
        if max_context_tokens is not None
        else context_window,
        "max_completion_tokens": max_completion_tokens,
        "access": access,
        "tasks": list(tasks),
        "capabilities": {
            "chat": chat,
            "vision": vision,
            "reasoning": reasoning,
            "tool_use": tool_use,
        },
        "reasoning": {
            "mandatory": mandatory,
            "default_enabled": default_enabled,
            "default_effort": default_effort,
            "supported_efforts": list(supported_efforts),
        },
    }
    row.update(extra)
    return row


def listing(*models: dict[str, Any], **extra: Any) -> dict[str, Any]:
    rows = list(models) if models else [model()]
    return {"object": "list", "data": rows, **extra}


def sse_events(content: str = "hi") -> list[bytes]:
    chunk = json.dumps(
        {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": DEFAULT_MODEL,
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": content},
                    "finish_reason": None,
                }
            ],
        }
    )
    return [b"data: " + chunk.encode() + b"\n\n", b"data: [DONE]\n\n"]
