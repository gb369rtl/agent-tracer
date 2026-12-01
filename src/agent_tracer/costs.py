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
    cache_write_long: int = 0  # the part of cache_write written with the provider's longer lifetime (Anthropic 1h, OpenAI 12h), when it says
    web_searches: int = 0
    audio_input: int = 0  # the part of input that was audio, when the provider says (Gemini prices it apart)
    audio_cache_read: int = 0  # the part of cache_read that was audio
    total_reported: int | None = None  # the provider's own total for the call, when it gives one (OpenAI, Gemini)

    @property
    def unexplained(self) -> int:
        """Tokens in the provider's total that are in none of the parts this library prices (input and output).
        Gemini users have been billed for such tokens (8.5x and about 50x the visible output in 2026 forum reports)."""
        return max(self.total_reported - self.input - self.output, 0) if self.total_reported is not None else 0

    @property
    def uncached_input(self) -> int:
        return max(self.input - self.cache_read - self.cache_write, 0)

    @property
    def cache_write_1h(self) -> int:  # the name before OpenAI's 12-hour lifetime was priced
        return self.cache_write_long


@dataclass(frozen=True)
class Reply:
    """What a model call returned, normalised."""

    provider: str
    response_model: str | None
    response_id: str | None
    finish_reason: str | None
    tokens: Tokens
    reported_cost: float | None = None  # OpenRouter returns the exact cost of each call
    billing: str = "api"  # "local": a model on the user's own server (agentllm's local: provider), which has no API cost


def from_response(resp: Any, provider: str | None = None) -> Reply:
    """Read usage from an agentllm Response or a raw Anthropic, OpenAI/OpenRouter or Gemini response."""
    if hasattr(resp, "usage") and hasattr(resp, "message") and hasattr(resp, "provider"):  # agentllm Response
        u = resp.usage
        cached = u.cache_read_tokens + u.cache_write_tokens
        total = (getattr(resp, "extra", None) or {}).get("total_tokens")
        return Reply(
            resp.provider, resp.model, resp.request_id, resp.stop,
            Tokens(u.input_tokens + cached, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens, u.reasoning_tokens,
                   total_reported=int(total) if total is not None else None),
            u.cost_usd if u.cost_source == "provider_reported" else None,
            "local" if getattr(u, "billing", "api") == "local" or resp.provider == "local" else "api",
        )
    usage = getattr(resp, "usage", None)
    if usage is not None and hasattr(usage, "input_tokens_details"):  # OpenAI Responses API
        details = getattr(usage, "input_tokens_details", None)
        read = (getattr(details, "cached_tokens", 0) or 0) if details else 0  # billed reads; excludes writes
        write = _extra(details, "cache_write_tokens")
        write_12h = _extra(_extra(details, "cache_write_tokens_details", None), "ttl_12h_tokens")
        out_details = getattr(usage, "output_tokens_details", None)
        reasoning = (getattr(out_details, "reasoning_tokens", 0) or 0) if out_details else 0
        return Reply(provider or "openai", getattr(resp, "model", None), getattr(resp, "id", None), getattr(resp, "status", None),
                     Tokens(usage.input_tokens, usage.output_tokens, read, write, reasoning, write_12h,
                            total_reported=getattr(usage, "total_tokens", None)))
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
        write = _extra(details, "cache_write_tokens")  # OpenRouter reports cache writes here
        audio = (getattr(details, "audio_tokens", 0) or 0) if details else 0
        out_details = getattr(usage, "completion_tokens_details", None)
        reasoning = (getattr(out_details, "reasoning_tokens", 0) or 0) if out_details else 0
        extra = getattr(usage, "model_extra", None) or {}
        choice = resp.choices[0] if getattr(resp, "choices", None) else None
        return Reply(provider or "openai", getattr(resp, "model", None), getattr(resp, "id", None),
                     getattr(choice, "finish_reason", None),
                     Tokens(usage.prompt_tokens, usage.completion_tokens, cached, write, reasoning, audio_input=audio,
                            total_reported=getattr(usage, "total_tokens", None)),
                     extra.get("cost") if provider == "openrouter" else None, "local" if provider == "local" else "api")
    meta = getattr(resp, "usage_metadata", None)
    if meta is not None:  # Gemini
        cached = meta.cached_content_token_count or 0
        thoughts = meta.thoughts_token_count or 0
        tool_prompt = getattr(meta, "tool_use_prompt_token_count", 0) or 0  # what a tool (search, code) fed back in: billed as input
        cand = resp.candidates[0] if getattr(resp, "candidates", None) else None
        finish = getattr(getattr(cand, "finish_reason", None), "name", None)
        audio = _modality(getattr(meta, "prompt_tokens_details", None), "AUDIO") + _modality(getattr(meta, "tool_use_prompt_tokens_details", None), "AUDIO")
        return Reply("gemini", getattr(resp, "model_version", None), getattr(resp, "response_id", None), finish,
                     Tokens((meta.prompt_token_count or 0) + tool_prompt, (meta.candidates_token_count or 0) + thoughts, cached, 0, thoughts,
                            audio_input=audio, audio_cache_read=_modality(getattr(meta, "cache_tokens_details", None), "AUDIO"),
                            total_reported=getattr(meta, "total_token_count", None)))
    raise TypeError(f"cannot read usage from {type(resp).__name__}")


def _extra(obj: Any, name: str, default: Any = 0) -> Any:
    """A field the SDK's type may not declare yet: an attribute, a key, or one of pydantic's extra fields."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        value = obj.get(name)
    else:
        value = getattr(obj, name, None)
        if value is None:
            value = (getattr(obj, "model_extra", None) or {}).get(name)
    return default if value is None else value


def _modality(details: Any, modality: str) -> int:
    """Gemini's per-modality token counts: [ModalityTokenCount(modality=AUDIO, token_count=...)]."""
    total = 0
    for d in details or ():
        m = getattr(d, "modality", None)
        if str(getattr(m, "name", m)).upper() == modality:
            total += getattr(d, "token_count", 0) or 0
    return total


@lru_cache(maxsize=4)
def _table(path: str | None) -> dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8") if path else Path(__file__).with_name("prices.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def price(provider: str, model: str, on: date | None = None, table: str | None = None) -> dict[str, Any] | None:
    """The row that applies on `on` (today by default): the latest one that has begun, unless its `until` has passed."""
    entries = _table(table)["models"].get(f"{provider}:{model}")
    if not entries:
        return None
    on = on or date.today()
    valid = [e for e in entries if e["from"] <= on]
    if not valid:
        return None
    entry = max(valid, key=lambda e: e["from"])
    return None if entry.get("until") is not None and on > entry["until"] else entry


def _lifetimes(provider: str, entry: dict[str, Any], table: str | None) -> tuple[str, str]:
    """The provider's short and long cache lifetimes (Anthropic 5m and 1h, OpenAI 30m and 12h)."""
    found = entry.get("lifetimes") or (_table(table).get("providers", {}).get(provider) or {}).get("cache_lifetimes") or ["5m", "1h"]
    return str(found[0]), str(found[1])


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


def cost(reply: Reply, model: str, *, cache_ttl: str | None = None, batch: bool = False, inference_geo: str | None = None, fast: bool = False,
         on: date | None = None, table: str | None = None) -> tuple[float | None, str]:
    """(dollars, source). Provider-reported cost wins. A price that is missing for any token class used,
    or for a modifier asked for, gives (None, "unknown"): a partial figure would look exact and be wrong.

    cache_ttl is the lifetime assumed for cache writes the provider did not split by lifetime (by default
    the provider's short one: 5m for Anthropic, 30m for OpenAI).
    """
    if reply.billing == "local" or reply.provider == "local":
        return 0.0, "local"  # a model on the user's own server: no API cost
    if reply.reported_cost is not None:
        return float(reply.reported_cost), "provider_reported"
    entry = price(reply.provider, model, on, table)
    if entry is None:
        return None, "unknown"
    t = reply.tokens
    c = _classes(entry, t.input)
    short, long = _lifetimes(reply.provider, entry, table)
    ttl = cache_ttl or short
    audio = max(t.audio_input - t.audio_cache_read, 0)  # uncached audio input
    parts = [(max(t.uncached_input - audio, 0), c.get("input")), (audio, c.get("input_audio")),
             (max(t.cache_read - t.audio_cache_read, 0), c.get("cache_read")), (t.audio_cache_read, c.get("cache_read_audio")),
             (t.cache_write - t.cache_write_long, c.get(f"cache_write_{ttl}")), (t.cache_write_long, c.get(f"cache_write_{long}")),
             (t.output, c.get("output"))]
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


def unexplained_max(reply: Reply, model: str, *, on: date | None = None, table: str | None = None) -> float | None:
    """The most the unexplained tokens could cost: all of them at the output price, the dearest class (Gemini bills
    thinking as output). None when there are none, when the provider reported the call's exact cost (which already
    includes whatever it billed), or when there is no output price."""
    n = reply.tokens.unexplained
    if not n or reply.reported_cost is not None:
        return None
    entry = price(reply.provider, model, on, table)
    out = _classes(entry, reply.tokens.input).get("output") if entry else None
    return None if out is None else n * out / 1_000_000


def estimate(input_tokens: int, max_output_tokens: int, provider: str, model: str, table: str | None = None, *, cache_ttl: str | None = None,
             batch: bool = False, inference_geo: str | None = None, fast: bool = False) -> float | None:
    """The most a call could cost: every input token at the dearest input class it could be billed as
    (a cache write, or audio, can cost more than plain input), plus max_tokens of output, with the call's modifiers.
    A local model (agentllm's local: provider) costs nothing, so a dollar limit lets its calls through."""
    if provider == "local":
        return 0.0
    entry = price(provider, model, None, table)
    if entry is None:
        return None
    c = _classes(entry, input_tokens)
    ttl = cache_ttl or _lifetimes(provider, entry, table)[0]
    if c.get("input") is None:
        return None
    in_price = max(p for p in (c.get("input"), c.get("input_audio"), c.get(f"cache_write_{ttl}")) if p is not None)
    m = _multiplier(provider, entry, table, batch, inference_geo, fast)
    if m is None or c.get("output") is None:
        return None
    return (input_tokens * in_price + max_output_tokens * c["output"]) / 1_000_000 * m
