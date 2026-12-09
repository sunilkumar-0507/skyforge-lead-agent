"""Thin wrapper around the Claude API for JSON-shaped answers."""

from __future__ import annotations

import json
import logging
from typing import Any

import anthropic

from skyforge import config

log = logging.getLogger(__name__)

_client: anthropic.Anthropic | None = None


class RefusedError(RuntimeError):
    pass


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        key = config.settings.anthropic_api_key
        _client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    return _client


def ask_json(
    *,
    model: str,
    system: str,
    prompt: str,
    schema: dict,
    effort: str = "medium",
    max_tokens: int = 4000,
) -> dict[str, Any]:
    """Ask Claude for an answer that matches `schema` and return it as a dict."""
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": prompt}],
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    }
    # Sonnet / Opus: if a safety check declines, the API retries on a fallback model in the same call.
    if not model.startswith("claude-haiku"):
        kwargs["betas"] = ["server-side-fallback-2026-07-01"]
        kwargs["fallbacks"] = "default"
    response = client().beta.messages.create(**kwargs)
    if response.stop_reason == "refusal":
        raise RefusedError(f"{model} declined the request")
    if response.stop_reason == "max_tokens":
        raise RuntimeError(f"{model} ran out of tokens")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)
