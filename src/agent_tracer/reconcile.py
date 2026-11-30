"""Compare the ledger (cost on the spans) with what each provider reports for the same calls.

The provider's figure is the truth, but each provider offers it differently:

| provider   | truth available                         | joined on                  | needs                    |
|------------|-----------------------------------------|----------------------------|--------------------------|
| OpenRouter | exact cost per call (/api/v1/generation) | gen_ai.response.id         | OPENROUTER_API_KEY       |
| Anthropic  | tokens per minute (Usage API), dollars per day (Cost API) | minute, model | ANTHROPIC_ADMIN_KEY, a dedicated API key id |
| OpenAI     | tokens per minute, dollars per day       | minute / day               | OPENAI_ADMIN_KEY, a dedicated project or key |
| Gemini     | tokens in each response only             | (none independent)         | -                        |

Use a key that nothing else uses during the measurement, so the provider's totals
contain only the measured calls. The request shapes follow each provider's
documentation as read in November 2026; they have not yet been run against the
live APIs (no keys were available when this was written), so the first real run
is also the check of this module.
"""

from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from . import semconv as sc
from .runview import read_spans
from .sums import add_up

TOKEN_CLASSES = ("uncached_input", "cache_read", "cache_write_5m", "cache_write_1h", "output")


@dataclass
class Call:
    provider: str
    model: str
    response_id: str
    minute: datetime
    cost: float | None
    tokens: dict[str, int]


@dataclass
class Comparison:
    provider: str
    granularity: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    token_error: dict[str, float] = field(default_factory=dict)  # per class: (ledger - provider) / provider
    cost_error: float | None = None
    note: str = ""


def ledger_calls(runfile: str | Path) -> list[Call]:
    """Every model call in a run file, with its tokens split into billing classes."""
    spans, _ = read_spans(runfile)
    calls = []
    for s in spans:
        a = s.attrs
        if a.get(sc.OPERATION) not in (sc.OP_CHAT, sc.OP_GENERATE_CONTENT):
            continue
        read, write = a.get(sc.CACHE_READ_TOKENS, 0), a.get(sc.CACHE_WRITE_TOKENS, 0)
        provider = {"gcp.gemini": "gemini"}.get(a.get(sc.PROVIDER, ""), a.get(sc.PROVIDER, ""))
        calls.append(Call(
            provider, a.get(sc.REQUEST_MODEL, ""), a.get(sc.RESPONSE_ID, ""),
            datetime.fromtimestamp(s.start_ns / 1e9, UTC).replace(second=0, microsecond=0), a.get(sc.COST_USD),
            {"uncached_input": a.get(sc.INPUT_TOKENS, 0) - read - write, "cache_read": read, "cache_write_5m": write,
             "cache_write_1h": 0, "output": a.get(sc.OUTPUT_TOKENS, 0)},
        ))
    return calls


def _error(ledger: float, truth: float) -> float:
    return 0.0 if ledger == truth == 0 else (ledger - truth) / truth if truth else float("inf")


# ---- OpenRouter: exact, per call ----------------------------------------------
def openrouter(calls: list[Call], key: str | None = None, client: httpx.Client | None = None) -> Comparison:
    key = key or os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("set OPENROUTER_API_KEY")
    client = client or httpx.Client(timeout=30)
    out = Comparison("openrouter", "per call", note="the ledger records OpenRouter's own usage.cost; this checks it against the generation record")
    ledger_total = truth_total = 0.0
    for c in (c for c in calls if c.provider == "openrouter" and c.response_id):
        r = client.get("https://openrouter.ai/api/v1/generation", params={"id": c.response_id}, headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        truth = float(r.json()["data"]["total_cost"])
        out.rows.append({"response_id": c.response_id, "model": c.model, "ledger": c.cost, "provider": truth})
        ledger_total += c.cost or 0.0
        truth_total += truth
    out.cost_error = _error(ledger_total, truth_total) if out.rows else None
    return out


# ---- Anthropic: tokens per minute, dollars per day ----------------------------
def _anthropic_pages(client: httpx.Client, url: str, params: dict[str, Any], key: str) -> list[dict[str, Any]]:
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    buckets, page = [], None
    while True:
        r = client.get(url, params={**params, **({"page": page} if page else {})}, headers=headers)
        r.raise_for_status()
        body = r.json()
        buckets += body.get("data", [])
        if not body.get("has_more"):
            return buckets
        page = body.get("next_page")


def anthropic(calls: list[Call], api_key_id: str, admin_key: str | None = None, client: httpx.Client | None = None) -> list[Comparison]:
    admin_key = admin_key or os.environ.get("ANTHROPIC_ADMIN_KEY")
    if not admin_key:
        raise RuntimeError("set ANTHROPIC_ADMIN_KEY (an Admin API key; it needs an organization)")
    mine = [c for c in calls if c.provider == "anthropic"]
    if not mine:
        return []
    client = client or httpx.Client(timeout=60)
    start = min(c.minute for c in mine)
    end = max(c.minute for c in mine) + timedelta(minutes=1)
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    buckets = _anthropic_pages(client, "https://api.anthropic.com/v1/organizations/usage_report/messages",
                               {"starting_at": iso(start), "ending_at": iso(end), "bucket_width": "1m", "api_key_ids[]": api_key_id,
                                "group_by[]": "model"}, admin_key)
    truth: dict[str, int] = defaultdict(int)
    for b in buckets:
        for r in b.get("results", []):
            cc = r.get("cache_creation") or {}
            truth["uncached_input"] += r.get("uncached_input_tokens", 0)
            truth["cache_read"] += r.get("cache_read_input_tokens", 0)
            truth["cache_write_5m"] += cc.get("ephemeral_5m_input_tokens", 0)
            truth["cache_write_1h"] += cc.get("ephemeral_1h_input_tokens", 0)
            truth["output"] += r.get("output_tokens", 0)
    ledger: dict[str, int] = defaultdict(int)
    for c in mine:
        for k, v in c.tokens.items():
            ledger[k] += v
    # The ledger cannot tell 5-minute from 1-hour writes unless the response split them; compare writes together.
    ledger_w, truth_w = ledger["cache_write_5m"] + ledger["cache_write_1h"], truth["cache_write_5m"] + truth["cache_write_1h"]
    tokens = Comparison("anthropic", "per minute, tokens",
                        rows=[{"class": k, "ledger": ledger[k], "provider": truth[k]} for k in TOKEN_CLASSES])
    tokens.token_error = {k: _error(ledger[k], truth[k]) for k in ("uncached_input", "cache_read", "output")}
    tokens.token_error["cache_write"] = _error(ledger_w, truth_w)

    day0 = start.replace(hour=0, minute=0)
    days = _anthropic_pages(client, "https://api.anthropic.com/v1/organizations/cost_report",
                            {"starting_at": iso(day0), "ending_at": iso(day0 + timedelta(days=(end - day0).days + 1))}, admin_key)
    cents = add_up(float(r.get("amount", 0)) for d in days for r in d.get("results", []))
    spent = add_up(c.cost or 0.0 for c in mine)
    dollars = Comparison("anthropic", "per day, dollars", rows=[{"ledger": spent, "provider": cents / 100}],
                         note="the Cost API is per day and per organization; it matches the ledger only if nothing else used the organization that day")
    dollars.cost_error = _error(spent, cents / 100)
    return [tokens, dollars]


# ---- OpenAI: tokens per minute, dollars per day --------------------------------
def openai(calls: list[Call], admin_key: str | None = None, project_id: str | None = None, client: httpx.Client | None = None) -> list[Comparison]:
    admin_key = admin_key or os.environ.get("OPENAI_ADMIN_KEY")
    if not admin_key:
        raise RuntimeError("set OPENAI_ADMIN_KEY")
    mine = [c for c in calls if c.provider == "openai"]
    if not mine:
        return []
    client = client or httpx.Client(timeout=60)
    headers = {"Authorization": f"Bearer {admin_key}"}
    start = int(min(c.minute for c in mine).timestamp())
    end = int((max(c.minute for c in mine) + timedelta(minutes=1)).timestamp())
    params: dict[str, Any] = {"start_time": start, "end_time": end, "bucket_width": "1m", "limit": 1440}
    if project_id:
        params["project_ids"] = project_id
    r = client.get("https://api.openai.com/v1/organization/usage/completions", params=params, headers=headers)
    r.raise_for_status()
    truth: dict[str, int] = defaultdict(int)
    for b in r.json().get("data", []):
        for x in b.get("results", []):
            truth["cache_read"] += x.get("input_cached_tokens", 0)
            truth["uncached_input"] += x.get("input_tokens", 0) - x.get("input_cached_tokens", 0)
            truth["output"] += x.get("output_tokens", 0)
    ledger: dict[str, int] = defaultdict(int)
    for c in mine:
        for k, v in c.tokens.items():
            ledger[k] += v
    tokens = Comparison("openai", "per minute, tokens", rows=[{"class": k, "ledger": ledger[k], "provider": truth[k]} for k in ("uncached_input", "cache_read", "output")])
    tokens.token_error = {k: _error(ledger[k], truth[k]) for k in ("uncached_input", "cache_read", "output")}
    out = [tokens]
    day = int(min(c.minute for c in mine).replace(hour=0, minute=0).timestamp())
    cost_params: dict[str, Any] = {"start_time": day, "bucket_width": "1d", "limit": 7}
    if project_id:
        cost_params["project_ids"] = project_id
    r = client.get("https://api.openai.com/v1/organization/costs", params=cost_params, headers=headers)
    r.raise_for_status()
    usd = add_up(float(x.get("amount", {}).get("value", 0)) for b in r.json().get("data", []) for x in b.get("results", []))
    spent = add_up(c.cost or 0.0 for c in mine)
    dollars = Comparison("openai", "per day, dollars", rows=[{"ledger": spent, "provider": usd}],
                         note="per day and per project; matches only if nothing else used the project that day")
    dollars.cost_error = _error(spent, usd) if any(c.cost is not None for c in mine) else None
    out.append(dollars)
    return out


def gemini(calls: list[Call]) -> Comparison:
    """Gemini reports tokens only in each response, which is where the ledger read them: nothing independent to compare."""
    mine = [c for c in calls if c.provider == "gemini"]
    return Comparison("gemini", "none independent", rows=[{"calls": len(mine)}],
                      note="tokens come from usage_metadata in each response, the same source as the ledger; a check needs the Cloud Billing export")
