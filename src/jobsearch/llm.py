"""Minimal OpenAI-compatible chat client (Ollama, LM Studio). Optional everywhere: callers catch
LLMUnavailable and carry on without it. Settings in config/settings.toml [llm]; the API key, if
any, comes from the environment variable named there (never from the repo)."""
from __future__ import annotations

import os

import httpx

from .config import settings


class LLMUnavailable(Exception):
    """No server reachable (not installed, not running) or it timed out."""


def chat(messages: list[dict], *, model: str | None = None, client: httpx.Client | None = None,
         timeout: float = 120) -> str:
    cfg = settings.get("llm", {})
    url = cfg.get("base_url", "http://localhost:11434/v1").rstrip("/") + "/chat/completions"
    headers = {}
    key = os.environ.get(cfg.get("api_key_env") or "", "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = {"model": model or cfg.get("model"), "messages": messages, "temperature": 0}
    if cfg.get("reasoning_effort"):
        body["reasoning_effort"] = cfg["reasoning_effort"]
    own = client is None
    c = client or httpx.Client(timeout=timeout)
    try:
        r = c.post(url, json=body, headers=headers)
    except httpx.HTTPError as e:
        raise LLMUnavailable(f"{url}: {e.__class__.__name__}") from None
    finally:
        if own:
            c.close()
    if r.status_code >= 400:
        raise LLMUnavailable(f"{url}: HTTP {r.status_code}")
    try:
        return r.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError):
        raise LLMUnavailable(f"{url}: unexpected reply") from None
