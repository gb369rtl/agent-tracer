"""`agent-tracer statusline`: Claude Code's status line, which records how much of the plan's limits each session has used.

Claude Code gives a status line command its session as JSON on stdin, with `rate_limits.five_hour` and `seven_day`
(`used_percentage`, `resets_at`) "only for claude.ai Pro, Max, and Ultra subscribers", after the session's first answer
(code.claude.com/docs/en/statusline, read 2026-12-01). This records each change of those figures in
~/.agent-tracer/claude-code/rate-limits.jsonl, with the session id, and prints a short status line (or, with --then, runs
the user's own status line command and prints that). Two things follow from the record:

- a session that has rate limits is plan-billed: `agent-tracer import claude-code` labels it so;
- `agent-tracer limits` can say how much of the 5-hour window each API-equivalent dollar of work used, day by day, and flag
  a day when that jumps (claude-code#38335: "the usage limit is now hit within 1-2 hours instead of the usual full 5-hour
  window", with "the exact same workload").

Nothing else is kept: no prompt, no path, no cost beyond Claude Code's own session estimate.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .hook import state_dir

LOG = "rate-limits.jsonl"


def record(event: dict[str, Any], root: Path | None = None) -> dict[str, Any] | None:
    """Append what changed in the session's rate limits; return the record, or None if there was nothing new."""
    limits = event.get("rate_limits")
    if not isinstance(limits, dict):
        return None
    windows = {name: {"used_percentage": w.get("used_percentage"), "resets_at": w.get("resets_at")}
               for name in ("five_hour", "seven_day") if isinstance(w := limits.get(name), dict)}
    if not windows:
        return None
    root = root or state_dir()
    root.mkdir(parents=True, exist_ok=True)
    session = str(event.get("session_id") or "")
    last_path = root / "rate-limits.last.json"
    try:
        last = json.loads(last_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        last = {}
    if last.get(session) == windows:
        return None
    cost = event.get("cost") if isinstance(event.get("cost"), dict) else {}
    model = event.get("model") if isinstance(event.get("model"), dict) else {}
    rec = {"ns": time.time_ns(), "session": session, **windows, "session_cost_usd": cost.get("total_cost_usd"), "model": model.get("id")}
    with (root / LOG).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
    last[session] = windows
    if len(last) > 200:
        last = dict(list(last.items())[-200:])
    last_path.write_text(json.dumps(last), encoding="utf-8")
    return rec


def line(event: dict[str, Any]) -> str:
    """A short status line: the plan's windows when they are known, and the session's API-equivalent cost."""
    parts = []
    limits = event.get("rate_limits") if isinstance(event.get("rate_limits"), dict) else {}
    for name, label in (("five_hour", "5h"), ("seven_day", "week")):
        w = limits.get(name)
        if isinstance(w, dict) and isinstance(w.get("used_percentage"), (int, float)):
            resets = w.get("resets_at")
            when = time.strftime(" (resets %H:%M)", time.localtime(resets)) if name == "five_hour" and isinstance(resets, (int, float)) else ""
            parts.append(f"{label} {w['used_percentage']:.0f}%{when}")
    cost = event.get("cost") if isinstance(event.get("cost"), dict) else {}
    if isinstance(cost.get("total_cost_usd"), (int, float)):
        parts.append(f"session ${cost['total_cost_usd']:.2f} API-equivalent")
    return " · ".join(parts) or "agent-tracer"


def plan_sessions(root: Path | None = None) -> set[str]:
    """Sessions the status line saw with a plan's rate limits: plan-billed."""
    path = (root or state_dir()) / LOG
    out: set[str] = set()
    try:
        with path.open(encoding="utf-8") as fh:
            for raw in fh:
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("session") and (rec.get("five_hour") or rec.get("seven_day")):
                    out.add(str(rec["session"]))
    except OSError:
        pass
    return out


def snapshots(path: Path) -> list[dict[str, Any]]:
    out = []
    try:
        with path.open(encoding="utf-8") as fh:
            for raw in fh:
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(rec, dict) and isinstance(rec.get("five_hour"), dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def main(then: str | None = None) -> int:
    """Read the status line JSON on stdin, record it, print a line. It never fails the status line."""
    raw = sys.stdin.read()
    try:
        event = json.loads(raw or "{}")
    except ValueError:
        event = {}
    try:
        record(event)
    except OSError:
        pass
    if then:
        try:
            done = subprocess.run(then, shell=True, input=raw, capture_output=True, text=True, timeout=10)  # noqa: S602 (the user's own command)
            sys.stdout.write(done.stdout)
            return 0
        except (OSError, subprocess.SubprocessError):
            pass
    sys.stdout.write(line(event) + "\n")
    return 0
