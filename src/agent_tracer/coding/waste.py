"""Waste and loops in a coding agent's session, each with the tokens and dollars it cost.

A developer who lost $14,502 in a month to Claude Code broke it down by hand: retry storms about $3,140, repeated file
reads about $1,610 (dev.to/getburnd, a vendor's post); Anthropic's own /usage recommendations cover its sessions only,
in rows of 10% or more. These are found when a session is imported, from its model calls and tool calls, and kept on the
run, so `agent-tracer show`, the viewer and the browser show the same:

- retry storm: the same tool call, with the same arguments, failing 3 times or more; the model calls that asked for
  the retries are what they cost;
- loop: the same call getting the same (successful) result 3 times in a row, reads in between not breaking it;
- repeated reads: a file read again with nothing written to it in between; about a token per 4 characters of what was
  read, written to the cache once and read again by every later model call;
- idle cache expiry: a model call that wrote 10,000 tokens or more back to the cache after more than the cache's lifetime
  (5 minutes, or 1 hour for 1-hour writes) with no call: what writing cost over reading them;
- many subagents: more than 5 started from one session; what those after the fifth cost.

Repeated reads and loops are estimates and say "about". web/sessions.js finds the same, and the tests hold them equal.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Any

from ..costs import price
from ..sums import add_up

READ_ONLY = frozenset({"Read", "Grep", "Glob", "LS", "NotebookRead", "TodoWrite", "TodoRead", "WebSearch", "WebFetch", "ToolSearch"})
WRITERS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
AT_LEAST = 3  # a retry storm or a loop
BIG_WRITE = 10_000  # tokens written back to the cache for an idle expiry to count
SUBAGENTS = 5  # more than this many from one session is "many"
KINDS = {"retry_storm": "a retry storm", "loop": "a loop", "repeated_reads": "repeated reads", "idle_cache": "idle cache expiry",
         "subagents": "many subagents"}


@dataclass
class Call:
    step: int
    model: str
    start_ns: int
    end_ns: int
    tokens: int  # input with cache reads and writes, and output
    read: int
    write: int
    write_long: int
    usd: float | None
    day: date


@dataclass
class Tool:
    step: int  # the model call that asked for it
    name: str
    key: str  # its arguments, as kept (masked JSON, or their hash)
    args: Any  # the masked arguments, or None when content was left out
    is_error: bool
    result: str | None  # what it returned, as kept (to tell the same result from a new one)
    chars: int  # how long the result was, before it was cut or masked


def money(x: float | None) -> str:
    return "an unknown amount" if x is None else f"${x:,.2f}" if x >= 1 else f"${x:.4f}"


def _total(xs: list[float | None]) -> float | None:
    return None if any(x is None for x in xs) else round(add_up(xs), 8)  # type: ignore[arg-type]


def short(text: str, n: int = 60) -> str:
    return text if len(text) <= n else text[:n] + "…"


def what(t: Tool) -> str:
    """The call in a few words: `Bash npm run build`, `Read src/cart.ts`."""
    if isinstance(t.args, dict):
        for field in ("command", "file_path", "pattern", "url", "path", "query"):
            v = t.args.get(field)
            if isinstance(v, str) and v.strip():
                return f"{t.name} `{short(v.strip())}`"
    return f"{t.name} (with the same arguments)"


def _cost_of(steps: list[int], calls: list[Call]) -> tuple[float | None, int]:
    picked = [calls[s - 1] for s in sorted(set(steps)) if 0 < s <= len(calls)]
    return _total([c.usd for c in picked]), sum(c.tokens for c in picked)


def find(calls: list[Call], tools: list[Tool]) -> list[dict[str, Any]]:
    """The waste and loops in one run, in that order: retry storms, loops, repeated reads, idle cache expiry."""
    out: list[dict[str, Any]] = []

    failed: dict[str, list[Tool]] = {}
    for t in tools:
        if t.is_error:
            failed.setdefault(f"{t.name}\x00{t.key}", []).append(t)
    for same in failed.values():
        if len(same) >= AT_LEAST:
            usd, tokens = _cost_of([t.step for t in same[1:]], calls)
            out.append({"kind": "retry_storm", "usd": usd, "tokens": tokens, "steps": [t.step for t in same],
                        "text": f"Retry storm: {what(same[0])} failed {len(same)} times; the {len(same) - 1} retries cost {money(usd)} "
                                f"and {tokens:,} tokens."})

    streak: list[Tool] = []

    def close() -> None:
        if len(streak) >= AT_LEAST:
            usd, tokens = _cost_of([t.step for t in streak[1:]], calls)
            out.append({"kind": "loop", "usd": usd, "tokens": tokens, "steps": [t.step for t in streak],
                        "text": f"Loop: {what(streak[0])} got the same result {len(streak)} times in a row; the {len(streak) - 1} repeats "
                                f"cost {money(usd)} and {tokens:,} tokens."})

    for t in tools:
        if t.is_error:
            close()
            streak = []
            continue
        same = bool(streak) and t.name == streak[0].name and t.key == streak[0].key
        if t.name in READ_ONLY and not same:
            continue
        if same and t.result == streak[0].result:
            streak.append(t)
        else:
            close()
            streak = [t]
    close()

    seen: dict[str, Tool] = {}
    extra: dict[str, list[Tool]] = {}
    for t in tools:
        path = t.args.get("file_path") if isinstance(t.args, dict) else None
        if not isinstance(path, str):
            continue
        if t.name in WRITERS:
            for k in [k for k, r in seen.items() if r.args.get("file_path") == path]:
                del seen[k]
        elif t.name == "Read" and not t.is_error:
            if t.key in seen:
                extra.setdefault(path, []).append(t)
            else:
                seen[t.key] = t
    for path, again in extra.items():
        tokens, parts = 0, []
        for t in again:
            n = t.chars // 4
            tokens += n
            c = calls[t.step - 1] if 0 < t.step <= len(calls) else None
            row = price("anthropic", c.model, c.day) if c else None
            later = sum(1 for x in calls if x.step > t.step)
            w5, rd = (row.get("cache_write_5m"), row.get("cache_read")) if row else (None, None)
            parts.append(None if w5 is None or rd is None else n * (w5 + rd * later) / 1_000_000)
        usd = _total(parts)
        out.append({"kind": "repeated_reads", "usd": usd, "tokens": tokens, "steps": [t.step for t in again],
                    "text": f"Repeated reads: {short(path)} was read {len(again) + 1} times with nothing written to it in between; the "
                            f"{len(again)} re-read{'s' if len(again) != 1 else ''} added about {tokens:,} tokens to the context, about "
                            f"{money(usd)} as {'each was' if len(again) != 1 else 'it was'} cached and read again by every later call."})

    for prev, c in zip(calls, calls[1:]):
        if c.write < BIG_WRITE or c.read >= c.write:
            continue
        gap = (c.start_ns - prev.end_ns) // 1_000_000_000
        ttl = 3600 if c.write_long else 300
        if gap <= ttl:
            continue
        row = price("anthropic", c.model, c.day)
        lc = row.get("long_context") if row else None
        cls = lc if lc and c.tokens > lc["above"] else row
        w5, w1, rd = (cls.get("cache_write_5m"), cls.get("cache_write_1h"), cls.get("cache_read")) if cls else (None, None, None)
        usd = None if None in (w5, w1, rd) else round((c.write_long * (w1 - rd) + (c.write - c.write_long) * (w5 - rd)) / 1_000_000, 8)
        out.append({"kind": "idle_cache", "usd": usd, "tokens": c.write, "steps": [c.step],
                    "text": f"Idle cache expiry: after {gap // 60} min with no call, model call {c.step} wrote {c.write:,} tokens back to the "
                            f"cache, whose {'1-hour' if c.write_long else '5-minute'} lifetime had passed: {money(usd)} more than reading them."})
    return out


def subagents(children: list[tuple[int, float | None, int]]) -> dict[str, Any] | None:
    """Many subagents from one session: children as (start, cost, tokens)."""
    if len(children) <= SUBAGENTS:
        return None
    after = sorted(children, key=lambda c: c[0])[SUBAGENTS:]
    usd, tokens = _total([c[1] for c in after]), sum(c[2] for c in after)
    return {"kind": "subagents", "usd": usd, "tokens": tokens, "steps": [],
            "text": f"Many subagents: {len(children)} were started from this session; the {len(after)} after the fifth cost {money(usd)} "
                    f"and {tokens:,} tokens."}


def waste_usd(findings: list[dict[str, Any]]) -> float:
    return round(add_up([f["usd"] for f in findings if f["usd"] is not None]), 8)


def as_attr(findings: list[dict[str, Any]]) -> str:
    return json.dumps(findings, ensure_ascii=False)
