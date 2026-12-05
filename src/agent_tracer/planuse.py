"""How a plan's usage limits were used: each prompt's share of its 5-hour window and its week, and days when it cost more.

The most-reacted Claude Code issues are about limits running out (#16157, 697 reactions: "instantly hitting usage
limits"; #38335, 476: "the usage limit is now hit within 1-2 hours instead of the usual full 5-hour window"), and users
prove regressions by hand from their session files (#46829). Anthropic does not publish how a plan's limits weigh input,
output and cache tokens, so this weighs them by their price at API list rates, says so, and shows tokens beside it.

Over the imported coding-agent sessions that were not billed to an API key or a local model:

- windows: 5 hours from the first call not already in one (Claude's limits reset five hours after a window's first
  message), and weeks the same way, 7 days; in each, what it cost, how many prompts, and the prompts that took the most,
  with their share. A subagent's calls count to the prompt that started it.
- days (UTC): the API-equivalent price per prompt and the share of tokens that were cache writes, flagged when either is
  1.5 times or more the median of the days before (three or more of them).

web/traces.js computes the same for the browser, and the tests hold the two equal.
"""

from __future__ import annotations

import json
import statistics
from typing import Any

from . import semconv as sc
from .runfiles import SpanData
from .runview import MODEL_OPS, RunSummary, utc_day
from .sums import add_up

WINDOW_NS = 5 * 3600 * 10**9
WEEK_NS = 7 * 24 * 3600 * 10**9
JUMP = 1.5
BEFORE = 3  # days before, at least, for a jump to be called one
NAMES = {"claude-code": "Claude Code", "codex": "Codex"}
NOTE_CODEX = ("The sessions do not say how a plan's limits weigh input, cached input and output tokens, so shares here are by price at API "
              "list rates; tokens are shown beside them. Windows start at the first call not already in one.")
NOTE = ("Anthropic does not publish how a plan's limits weigh input, output and cache tokens, so shares here are by price at API "
        "list rates; tokens are shown beside them. Windows start at the first call not already in one, as Claude's do.")


def _prompt_text(attrs: dict[str, Any]) -> str:
    raw = attrs.get(sc.INPUT_MESSAGES)
    try:
        messages = json.loads(raw) if isinstance(raw, str) else []
        for m in messages if isinstance(messages, list) else []:
            for p in m.get("parts", []) if isinstance(m, dict) else []:
                if isinstance(p, dict) and isinstance(p.get("content"), str):
                    t = " ".join(p["content"].split())
                    return t if len(t) <= 80 else t[:80] + "…"
    except ValueError:
        pass
    return ""


def explain(runs: list[RunSummary], traces: dict[str, list[SpanData]], source: str | None = None) -> dict[str, Any]:
    """The plan-usage explainer for these runs (the runs index's summaries, as shown) and their spans. Claude Code and Codex
    are different plans: with sessions of both, `source` picks one, by default the one used most recently."""
    every = [r for r in runs if r.source and r.billing not in ("api", "local")]
    sources = sorted({r.source for r in every})
    if source is None and len(sources) > 1:
        source = max(every, key=lambda r: (r.last_ns, r.run_id)).source
    chosen = [r for r in every if source is None or r.source == source]
    by_trace = {r.trace_id: r for r in chosen}
    prompt_of: dict[str, tuple[str, str]] = {}  # a child run's trace -> the (trace, prompt id) that started it
    texts: dict[tuple[str, str], str] = {}
    calls: list[tuple[int, str, str, float | None, int, int]] = []  # (end, trace, prompt, usd, tokens, cache writes)
    for r in chosen:
        spans = traces.get(r.trace_id, [])
        by_id = {s.span_id: s for s in spans}
        for s in spans:
            a = s.attrs
            if a.get(sc.CHILD_RUN) and s.parent_id in by_id:
                prompt_of[str(a[sc.CHILD_RUN])] = (r.trace_id, str(by_id[s.parent_id].attrs.get(sc.PROMPT_ID) or ""))
            if a.get(sc.OPERATION) in MODEL_OPS:
                key = (r.trace_id, str(a.get(sc.PROMPT_ID) or ""))
                if key not in texts or not texts[key]:
                    texts[key] = _prompt_text(a)
                usd = a.get(sc.COST_USD)
                calls.append((s.end_ns, r.trace_id, key[1], None if usd is None else float(usd),
                              int(a.get(sc.INPUT_TOKENS, 0)) + int(a.get(sc.OUTPUT_TOKENS, 0)), int(a.get(sc.CACHE_WRITE_TOKENS, 0))))

    def owner(trace: str, prompt: str) -> tuple[str, str]:
        seen = 0
        while trace in prompt_of and seen < 64:  # a subagent's calls count to the prompt that started it
            trace, prompt = prompt_of[trace]
            seen += 1
        return trace, prompt

    calls.sort(key=lambda c: (c[0], c[1]))
    rows = [(end, owner(trace, prompt), usd, tokens, writes) for end, trace, prompt, usd, tokens, writes in calls]

    def blocks(span: int) -> list[list[tuple]]:
        out: list[list[tuple]] = []
        for row in rows:
            if out and row[0] < out[-1][0][0] + span:
                out[-1].append(row)
            else:
                out.append([row])
        return out

    weeks = []
    week_of: list[tuple[int, int, float]] = []
    for b in blocks(WEEK_NS):
        usd = round(add_up(r[2] or 0.0 for r in b), 8)
        weeks.append({"start_ms": b[0][0] // 10**6, "end_ms": (b[0][0] + WEEK_NS) // 10**6, "usd": usd, "tokens": sum(r[3] for r in b), "calls": len(b),
                      "prompts": len({r[1] for r in b}), "unpriced": sum(1 for r in b if r[2] is None)})
        week_of.append((b[0][0], b[0][0] + WEEK_NS, usd))
    windows = []
    for b in blocks(WINDOW_NS):
        usd = round(add_up(r[2] or 0.0 for r in b), 8)
        tokens = sum(r[3] for r in b)
        per: dict[tuple[str, str], list] = {}
        for r in b:
            p = per.setdefault(r[1], [0.0, 0, 0])
            p[0] += r[2] or 0.0
            p[1] += r[3]
            p[2] += 1
        week = next((w for w in week_of if w[0] <= b[0][0] < w[1]), None)
        top = sorted(per.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))[:3]
        windows.append({
            "start_ms": b[0][0] // 10**6, "end_ms": (b[0][0] + WINDOW_NS) // 10**6, "usd": usd, "tokens": tokens, "calls": len(b), "prompts": len(per),
            "unpriced": sum(1 for r in b if r[2] is None),
            "week_share": round(usd / week[2], 4) if week and week[2] > 0 else None,
            "top": [{"trace_id": k[0], "run_id": by_trace[k[0]].run_id if k[0] in by_trace else "", "prompt": texts.get(k, ""),
                     "usd": round(v[0], 8), "tokens": v[1], "calls": v[2],
                     "share": round(v[0] / usd, 4) if usd > 0 else (round(v[1] / tokens, 4) if tokens else None)} for k, v in top],
        })
    days: dict[str, list] = {}
    for r in rows:
        d = days.setdefault(utc_day(r[0]), [0.0, 0, 0, set(), 0])
        d[0] += r[2] or 0.0
        d[1] += r[3]
        d[2] += r[4]
        d[3].add(r[1])
        d[4] += 1
    day_rows = []
    for day in sorted(days):
        usd, tokens, writes, prompts, n = days[day]
        day_rows.append({"day": day, "usd": round(usd, 8), "tokens": tokens, "prompts": len(prompts), "calls": n,
                         "usd_per_prompt": round(usd / len(prompts), 8) if prompts else 0.0,
                         "write_share": round(writes / tokens, 4) if tokens else 0.0, "flags": []})
    for i, d in enumerate(day_rows):
        before = day_rows[:i]
        if len(before) < BEFORE:
            continue
        for field, words in (("usd_per_prompt", "price per prompt"), ("write_share", "share of tokens written to the cache")):
            median = statistics.median(x[field] for x in before)
            if median > 0 and d[field] >= JUMP * median:
                d["flags"].append({"field": field, "times": round(d[field] / median, 2),
                                   "text": f"{words} {d[field] / median:.1f}x the median of the {len(before)} days before"})
    shown = source or (sources[0] if sources else "")
    note = NOTE_CODEX if shown == "codex" else NOTE
    if len(sources) > 1:
        note += (f" This is {NAMES.get(shown, shown)}'s; the sessions of {' and '.join(NAMES.get(x, x) for x in sources if x != shown)} "
                 "are on a different plan and are left out.")
    return {"note": note, "source": shown, "runs": len(chosen), "windows": windows, "weeks": weeks, "days": day_rows,
            "billing": sorted({r.billing or "unknown" for r in chosen})}


def window_use(runs: list[RunSummary], traces: dict[str, list[SpanData]], snaps: list[dict[str, Any]], source: str | None = None) -> list[dict[str, Any]]:
    """With the plan's own figures (Claude Code's status line, as `agent-tracer statusline` records them, or the `rate_limits`
    in Codex's rollouts): for each 5-hour window they name, the share of it used and the API-equivalent dollars of the calls
    in it (of `source`'s sessions), by UTC day of the window's start, flagged when the share per dollar is 1.5 times or more
    the median of the days before."""
    chosen = {r.trace_id for r in runs if r.source and r.billing not in ("api", "local") and (source is None or r.source == source)}
    calls = [(s.end_ns, float(s.attrs[sc.COST_USD])) for t in chosen for s in traces.get(t, [])
             if s.attrs.get(sc.OPERATION) in MODEL_OPS and s.attrs.get(sc.COST_USD) is not None]
    used: dict[int, float] = {}
    for rec in snaps:
        w = rec.get("five_hour") or {}
        at, pct = w.get("resets_at"), w.get("used_percentage")
        if isinstance(at, (int, float)) and isinstance(pct, (int, float)):
            used[int(at)] = max(used.get(int(at), 0.0), float(pct))
    days: dict[str, list[float]] = {}
    for resets, pct in sorted(used.items()):
        start, end = (resets - 5 * 3600) * 10**9, resets * 10**9
        usd = add_up(c for t, c in calls if start <= t < end)
        d = days.setdefault(utc_day(start), [0.0, 0.0, 0])
        d[0] += pct
        d[1] += usd
        d[2] += 1
    out = []
    for day in sorted(days):
        pct, usd, n = days[day]
        out.append({"day": day, "windows": n, "used_percentage": round(pct, 2), "usd": round(usd, 8),
                    "per_dollar": round(pct / usd, 4) if usd > 0 else None, "flag": ""})
    for i, d in enumerate(out):
        before = [x["per_dollar"] for x in out[:i] if x["per_dollar"]]
        if len(before) >= BEFORE and d["per_dollar"]:
            median = statistics.median(before)
            if d["per_dollar"] >= JUMP * median:
                d["flag"] = (f"the plan counted {d['per_dollar'] / median:.1f}x more of its 5-hour window per API-equivalent dollar "
                             f"than the median of the {len(before)} days before")
    return out
