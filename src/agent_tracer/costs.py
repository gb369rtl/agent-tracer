"""Usage from any of the four providers' responses, and its cost from the versioned price table."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Tokens:
    """Counted the way the GenAI conventions count: input includes cached reads and writes."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    reasoning: int = 0

    @property
    def uncached_input(self) -> int:
        return max(self.input - self.cache_read - self.cache_write, 0)


@dataclass(frozen=True)
class Reply:
    """What a model call returned, normalised."""

    provider: str
    response_model: str | None
    response_id: str | None
    finish_reason: str | None
    tokens: Tokens
    reported_cost: float | None = None  # OpenRouter returns the exact cost of each call


def from_response(resp: Any, provider: str | None = None) -> Reply:
    """Read usage from an agentllm Response or a raw Anthropic, OpenAI/OpenRouter or Gemini response."""
    if hasattr(resp, "usage") and hasattr(resp, "message") and hasattr(resp, "provider"):  # agentllm Response
        u = resp.usage
        cached = u.cache_read_tokens + u.cache_write_tokens
        return Reply(
            resp.provider, resp.model, resp.request_id, resp.stop,
            Tokens(u.input_tokens + cached, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens, u.reasoning_tokens),
            u.cost_usd if u.cost_source == "provider_reported" else None,
        )
    usage = getattr(resp, "usage", None)
    if usage is not None and hasattr(usage, "cache_read_input_tokens"):  # Anthropic Message
        read = usage.cache_read_input_tokens or 0
        write = usage.cache_creation_input_tokens or 0
        return Reply("anthropic", getattr(resp, "model", None), getattr(resp, "id", None), getattr(resp, "stop_reason", None),
                     Tokens(usage.input_tokens + read + write, usage.output_tokens, read, write))
    if usage is not None and hasattr(usage, "prompt_tokens"):  # OpenAI chat completion (also OpenRouter)
        details = getattr(usage, "prompt_tokens_details", None)
        cached = (getattr(details, "cached_tokens", 0) or 0) if details else 0
        out_details = getattr(usage, "completion_tokens_details", None)
        reasoning = (getattr(out_details, "reasoning_tokens", 0) or 0) if out_details else 0
        extra = getattr(usage, "model_extra", None) or {}
        choice = resp.choices[0] if getattr(resp, "choices", None) else None
        return Reply(provider or "openai", getattr(resp, "model", None), getattr(resp, "id", None),
                     getattr(choice, "finish_reason", None), Tokens(usage.prompt_tokens, usage.completion_tokens, cached, 0, reasoning),
                     extra.get("cost") if provider == "openrouter" else None)
    meta = getattr(resp, "usage_metadata", None)
    if meta is not None:  # Gemini
        cached = meta.cached_content_token_count or 0
        thoughts = meta.thoughts_token_count or 0
        cand = resp.candidates[0] if getattr(resp, "candidates", None) else None
        finish = getattr(getattr(cand, "finish_reason", None), "name", None)
        return Reply("gemini", getattr(resp, "model_version", None), getattr(resp, "response_id", None), finish,
                     Tokens(meta.prompt_token_count or 0, (meta.candidates_token_count or 0) + thoughts, cached, 0, thoughts))
    raise TypeError(f"cannot read usage from {type(resp).__name__}")


@lru_cache(maxsize=4)
def _table(path: str | None) -> dict[str, list[dict[str, Any]]]:
    text = Path(path).read_text(encoding="utf-8") if path else Path(__file__).with_name("prices.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["models"]


def price(provider: str, model: str, on: date | None = None, table: str | None = None) -> dict[str, Any] | None:
    entries = _table(table).get(f"{provider}:{model}")
    if not entries:
        return None
    on = on or date.today()
    valid = [e for e in entries if e["from"] <= on]
    return max(valid, key=lambda e: e["from"]) if valid else None


def cost(reply: Reply, model: str, *, cache_ttl: str = "5m", on: date | None = None, table: str | None = None) -> tuple[float | None, str]:
    """(dollars, source). Provider-reported cost wins; a missing price gives (None, "unknown")."""
    if reply.reported_cost is not None:
        return float(reply.reported_cost), "provider_reported"
    entry = price(reply.provider, model, on, table)
    if entry is None:
        return None, "unknown"
    t = reply.tokens
    in_price, out_price = entry["input"], entry["output"]
    lc = entry.get("long_context")
    if lc and t.input > lc["threshold"]:
        in_price, out_price = lc["input"], lc["output"]
    parts = [(t.uncached_input, in_price), (t.output, out_price), (t.cache_read, entry.get("cache_read")), (t.cache_write, entry.get(f"cache_write_{cache_ttl}"))]
    total = 0.0
    for n, p in parts:
        if n:
            if p is None:
                return None, "unknown"
            total += n * p / 1_000_000
    return total, "price_table"


def estimate(input_tokens: int, max_output_tokens: int, provider: str, model: str, table: str | None = None) -> float | None:
    """The most a call could cost: every input token at the full input price, plus max_tokens of output."""
    entry = price(provider, model, None, table)
    if entry is None:
        return None
    in_price, out_price = entry["input"], entry["output"]
    lc = entry.get("long_context")
    if lc and input_tokens > lc["threshold"]:
        in_price, out_price = lc["input"], lc["output"]
    return (input_tokens * in_price + max_output_tokens * out_price) / 1_000_000
