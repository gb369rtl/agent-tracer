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
    reasoning: int = 0  # already inside output
    cache_write_1h: int = 0  # the part of cache_write written with the 1-hour lifetime, when the provider says
    web_searches: int = 0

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
        split = getattr(usage, "cache_creation", None)
        write_1h = (getattr(split, "ephemeral_1h_input_tokens", 0) or 0) if split else 0
        tools = getattr(usage, "server_tool_use", None)
        searches = (getattr(tools, "web_search_requests", 0) or 0) if tools else 0
        return Reply("anthropic", getattr(resp, "model", None), getattr(resp, "id", None), getattr(resp, "stop_reason", None),
                     Tokens(usage.input_tokens + read + write, usage.output_tokens, read, write, 0, write_1h, searches))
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
def _table(path: str | None) -> dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8") if path else Path(__file__).with_name("prices.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def price(provider: str, model: str, on: date | None = None, table: str | None = None) -> dict[str, Any] | None:
    entries = _table(table)["models"].get(f"{provider}:{model}")
    if not entries:
        return None
    on = on or date.today()
    valid = [e for e in entries if e["from"] <= on]
    return max(valid, key=lambda e: e["from"]) if valid else None


def _classes(entry: dict[str, Any], input_tokens: int) -> dict[str, Any]:
    lc = entry.get("long_context")
    return lc if lc and input_tokens > lc["above"] else entry


def _multiplier(provider: str, entry: dict[str, Any], table: str | None, batch: bool, inference_geo: str | None, fast: bool) -> float | None:
    mods = (_table(table).get("providers", {}).get(provider) or {}).get("modifiers", {})
    m = 1.0
    if batch:
        if "batch" not in mods:
            return None
        m *= mods["batch"]
    if inference_geo:
        key = f"inference_geo_{inference_geo}"
        if key not in mods:
            return None
        m *= mods[key]
    if fast:
        if "fast" not in entry:
            return None
        m *= entry["fast"]
    return m


def cost(reply: Reply, model: str, *, cache_ttl: str = "5m", batch: bool = False, inference_geo: str | None = None, fast: bool = False,
         on: date | None = None, table: str | None = None) -> tuple[float | None, str]:
    """(dollars, source). Provider-reported cost wins. A price that is missing for any token class used,
    or for a modifier asked for, gives (None, "unknown"): a partial figure would look exact and be wrong.

    cache_ttl is the lifetime assumed for cache writes the provider did not split by lifetime.
    """
    if reply.reported_cost is not None:
        return float(reply.reported_cost), "provider_reported"
    entry = price(reply.provider, model, on, table)
    if entry is None:
        return None, "unknown"
    t = reply.tokens
    c = _classes(entry, t.input)
    other_ttl = "1h" if cache_ttl == "5m" else "5m"
    unsplit = t.cache_write - t.cache_write_1h if cache_ttl == "5m" else t.cache_write
    parts = [(t.uncached_input, c.get("input")), (t.cache_read, c.get("cache_read")), (unsplit, c.get(f"cache_write_{cache_ttl}")),
             (t.cache_write_1h if cache_ttl == "5m" else 0, c.get(f"cache_write_{other_ttl}")), (t.output, c.get("output"))]
    total = 0.0
    for n, p in parts:
        if n:
            if p is None:
                return None, "unknown"
            total += n * p / 1_000_000
    m = _multiplier(reply.provider, entry, table, batch, inference_geo, fast)
    if m is None:
        return None, "unknown"
    total *= m
    if t.web_searches:
        fee = (_table(table).get("providers", {}).get(reply.provider) or {}).get("server_tools", {}).get("web_search")
        if fee is None:
            return None, "unknown"
        total += t.web_searches * fee / 1000
    return total, "price_table"


def estimate(input_tokens: int, max_output_tokens: int, provider: str, model: str, table: str | None = None, *, cache_ttl: str = "5m",
             batch: bool = False, inference_geo: str | None = None, fast: bool = False) -> float | None:
    """The most a call could cost: every input token at the dearest input class it could be billed as
    (a cache write costs more than plain input), plus max_tokens of output, with the call's modifiers."""
    entry = price(provider, model, None, table)
    if entry is None:
        return None
    c = _classes(entry, input_tokens)
    in_price = max(p for p in (c.get("input"), c.get(f"cache_write_{cache_ttl}")) if p is not None)
    m = _multiplier(provider, entry, table, batch, inference_geo, fast)
    if m is None or c.get("output") is None:
        return None
    return (input_tokens * in_price + max_output_tokens * c["output"]) / 1_000_000 * m
