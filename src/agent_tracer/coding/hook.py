"""The guard as a Claude Code hook: limits for an interactive session, which nothing else enforces.

Claude Code can cap spend only in print mode (`--max-budget-usd`, measured overshooting about 8x), gateways cap a key or
a person per day, and the usage trackers only report. Loops of one failing command are the second most common bug class
in its tracker (claude-code#30150) and are closed "not planned" (#35166, #19699, #4277). This hook does what the library's
guard does for an agent inside `at.run`, for a Claude Code session:

- a limit on dollars (the API-equivalent price, whoever pays), tokens and model calls, per session, counted from the
  session's own transcript (hooks are given no cost, claude-code#11008), with each response counted once as the
  importer counts it, subagents included;
- the same command, with the same arguments, getting the same result N times in a row is refused once, and if the agent
  asks for it again the session is stopped; a read-only tool in between (Read, Grep, Glob, ...) does not break the run;
- a cap on how deep subagents may start subagents (claude-code#68619: 50 levels, 1.2M tokens in 30 minutes);
- at session start, a warning when `ANTHROPIC_API_KEY` (or another API credential) is in the environment, so the session
  may bill that key instead of the plan (claudeissues #37686: $1,800+ in two days).

Claude Code's hook events and outputs are the documented ones (code.claude.com/docs/en/hooks, read 2026-12-01):
PreToolUse answers with `hookSpecificOutput.permissionDecision: "deny"`, and `continue: false` with a `stopReason` to stop
the session; UserPromptSubmit with `decision: "block"`; SessionStart with `systemMessage` and `additionalContext`.

What it cannot do: stop a reply already being written, or a turn that calls no tool; and the transcript is written a
moment behind the conversation, so a limit can be passed by the call in flight. It stops at the next tool call or prompt.
Every refusal says "[agent-tracer guard: ...]", which Claude Code keeps in the transcript, so an imported session shows
where the guard acted. The guard's own state is kept in ~/.agent-tracer/claude-code (or $AGENT_TRACER_STATE), one small
JSON file per session; it never reads anything in ~/.claude but the transcripts Claude Code names.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..costs import Reply, Tokens, cost
from .claude_code import ns_of, utc_date
from .waste import READ_ONLY

STATE_ENV = "AGENT_TRACER_STATE"
MARK = "agent-tracer guard"
SPAWN = frozenset({"Agent", "Task"})
API_CREDENTIALS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "SubagentStart")
MARKER = re.compile(r"\[agent-tracer guard: (block|stop|warn) ([a-z_]+) ?([^\]]*)\]")


@dataclass
class Limits:
    usd: float | None = None  # API-equivalent dollars per session
    tokens: int | None = None  # every token the API counted: input, cache reads and writes, output
    steps: int | None = None  # model calls
    repeats: int | None = 4  # the same call with the same result this many times in a row is refused, then stops the session
    depth: int | None = 3  # how deep subagents may nest
    warn_api_key: bool = True

    def args(self) -> list[str]:
        out = []
        for name in ("usd", "tokens", "steps", "repeats", "depth"):
            v = getattr(self, name)
            if v is not None:
                out += [f"--{name}", f"{v:g}" if isinstance(v, float) else str(v)]
        if not self.warn_api_key:
            out.append("--no-api-key-warning")
        return out

    def words(self) -> str:
        parts = [f"${self.usd:.2f} (API-equivalent)" if self.usd is not None else "", f"{self.tokens:,} tokens" if self.tokens else "",
                 f"{self.steps:,} model calls" if self.steps else ""]
        return ", ".join(p for p in parts if p) or "no spending limit"


def state_dir() -> Path:
    return Path(os.environ.get(STATE_ENV) or Path.home() / ".agent-tracer" / "claude-code")


def _safe(session: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", session)[:120] or "unknown"


def _fp(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8", "replace")).hexdigest()[:24]


# ---- the session's state --------------------------------------------------------------------------------
class State:
    """What the guard knows of one session, kept between hook calls in a small JSON file, under a lock."""

    def __init__(self, session: str, root: Path | None = None):
        self.root = root or state_dir()
        self.session = session
        self.path = self.root / f"{_safe(session)}.json"
        self.data: dict[str, Any] = {}
        self._lock: int | None = None

    def __enter__(self) -> State:
        self.root.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_suffix(".lock")
        deadline = time.monotonic() + 5
        while True:
            try:
                self._lock = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > 30:  # left by a hook that was killed
                        lock.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    break  # go on without it rather than hold the session up
                time.sleep(0.02)
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self.data = {}
        d = self.data
        d.setdefault("session", self.session)
        for key, empty in (("offsets", {}), ("responses", {}), ("main_ids", []), ("unpriced", []), ("streaks", {}), ("depth", {}),
                           ("pending", []), ("events", []), ("warned", []), ("baseline", {"usd": 0.0, "tokens": 0, "steps": 0})):
            d.setdefault(key, empty)
        return self

    def __exit__(self, *exc: Any) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)
        if self._lock is not None:
            os.close(self._lock)
            try:
                self.path.with_suffix(".lock").unlink()
            except FileNotFoundError:
                pass

    # ---- spend, read from the transcripts ----
    def read(self, transcript: str | None) -> None:
        if not transcript:
            return
        main = Path(transcript).expanduser()
        self.data["transcript"] = str(main)
        files = [main]
        subs = main.parent / main.stem / "subagents"
        if subs.is_dir():
            files += sorted(subs.glob("*.jsonl"))
        for f in files:
            self._read(f, f is main)

    def _read(self, path: Path, main: bool) -> None:
        offsets = self.data["offsets"]
        at = int(offsets.get(str(path), 0))
        try:
            with path.open("rb") as fh:
                size = fh.seek(0, 2)
                if size < at:
                    at = 0  # replaced
                fh.seek(at)
                chunk = fh.read()
        except OSError:
            return
        end = chunk.rfind(b"\n")
        if end < 0:
            return
        offsets[str(path)] = at + end + 1
        main_ids = set(self.data["main_ids"])
        responses = self.data["responses"]
        for raw in chunk[: end + 1].split(b"\n"):
            if not raw.strip():
                continue
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(line, dict) or line.get("type") != "assistant" or line.get("isApiErrorMessage") is True:
                continue
            msg = line.get("message")
            if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict) or not isinstance(msg.get("model"), str) or msg["model"] == "<synthetic>":
                continue
            mid = msg.get("id") if isinstance(msg.get("id"), str) else str(line.get("uuid"))
            if not main and mid in main_ids:
                continue  # a parent response replayed in a subagent's file
            key = f"{mid}\x00{line.get('requestId') if isinstance(line.get('requestId'), str) else ''}"
            u = msg["usage"]
            n = lambda k: u.get(k) if isinstance(u.get(k), int) and not isinstance(u.get(k), bool) and u.get(k) > 0 else 0  # noqa: E731
            read, write, out = n("cache_read_input_tokens"), n("cache_creation_input_tokens"), n("output_tokens")
            total = n("input_tokens") + read + write + out
            old = responses.get(key)
            if old is not None and old[0] >= total:
                continue  # another line of a response already counted
            split = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else None
            one_hour = split.get("ephemeral_1h_input_tokens") if split else 0
            long = min(one_hour if isinstance(one_hour, int) and one_hour > 0 else 0, write)
            ns = ns_of(line.get("timestamp")) or time.time_ns()
            usd, _ = cost(Reply("anthropic", msg["model"], mid, None, Tokens(n("input_tokens") + read + write, out, read, write, 0, int(long))),
                          msg["model"], fast=u.get("speed") == "fast", on=utc_date(ns))
            if usd is None and msg["model"] not in self.data["unpriced"]:
                self.data["unpriced"].append(msg["model"])
            responses[key] = [total, usd]
            if main:
                main_ids.add(mid)
        self.data["main_ids"] = sorted(main_ids)

    def totals(self) -> dict[str, Any]:
        """Spent in this session since it started (or was resumed): dollars of the priced calls, tokens, model calls."""
        rs = self.data["responses"].values()
        b = self.data["baseline"]
        priced = [r[1] for r in rs if r[1] is not None]
        return {"usd": round(sum(priced) - b["usd"], 8), "tokens": sum(r[0] for r in rs) - b["tokens"], "steps": len(self.data["responses"]) - b["steps"]}

    def event(self, limit: str, action: str, value: str, agent: str = "") -> None:
        self.data["events"].append({"ns": time.time_ns(), "limit": limit, "action": action, "value": value, "agent": agent})


# ---- the decisions -----------------------------------------------------------------------------------------
def _deny(reason: str, stop: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}
    if stop:
        out.update({"continue": False, "stopReason": stop})
    return out


def _over(state: State, limits: Limits) -> tuple[str, str] | None:
    t = state.totals()
    if limits.usd is not None and t["usd"] >= limits.usd:
        return "usd", f"${t['usd']:.4f} of ${limits.usd:.2f}"
    if limits.tokens is not None and t["tokens"] >= limits.tokens:
        return "tokens", f"{t['tokens']:,} of {limits.tokens:,} tokens"
    if limits.steps is not None and t["steps"] >= limits.steps:
        return "steps", f"{t['steps']} of {limits.steps} model calls"
    return None


LIMIT_WORDS = {"usd": "dollar limit", "tokens": "token limit", "steps": "limit on model calls"}


def _stop_words(limit: str, value: str) -> str:
    return (f"[{MARK}: stop {limit} {value}] This session reached its {LIMIT_WORDS.get(limit, limit)} ({value}), set by agent-tracer's guard. "
            f"Start a new session, or give this one a fresh budget: agent-tracer guard reset {{session}}")


def handle(event: dict[str, Any], limits: Limits, root: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any] | None:
    """One hook call: the event Claude Code sent on stdin; what to answer on stdout (None: nothing to say)."""
    env = os.environ if env is None else env
    name = event.get("hook_event_name")
    session = str(event.get("session_id") or "unknown")
    agent = str(event.get("agent_id") or "")
    with State(session, root) as state:
        d = state.data
        d["limits"] = {"usd": limits.usd, "tokens": limits.tokens, "steps": limits.steps, "repeats": limits.repeats, "depth": limits.depth}
        state.read(event.get("transcript_path"))
        if name == "SessionStart":
            return _session_start(state, event, limits, env)
        if name == "SubagentStart":
            d["depth"][agent] = d["pending"].pop(0) if d["pending"] else 1
            return None
        if name in ("PostToolUse", "PostToolUseFailure"):
            _after(state, event, agent)
            return None
        if name == "UserPromptSubmit":
            over = _over(state, limits) if not d.get("stopped") else (d["stopped"]["limit"], d["stopped"]["value"])
            if over and not d.get("stopped"):
                state.event(over[0], "stop", over[1], agent)
                d["stopped"] = {"limit": over[0], "value": over[1]}
            if over:
                return {"decision": "block", "reason": _stop_words(*over).replace("{session}", session)}
            return None
        if name != "PreToolUse":
            return None
        tool, args = str(event.get("tool_name") or ""), event.get("tool_input")
        if d.get("stopped"):
            s = d["stopped"]
            words = _stop_words(s["limit"], s["value"]).replace("{session}", session)
            return _deny(words, words)
        over = _over(state, limits)
        if over:
            state.event(over[0], "stop", over[1], agent)
            d["stopped"] = {"limit": over[0], "value": over[1]}
            words = _stop_words(*over).replace("{session}", session)
            return _deny(words, words)
        if tool in SPAWN and limits.depth is not None:
            parent = int(d["depth"].get(agent, 1)) if agent else 0
            if parent + 1 > limits.depth:
                state.event("depth", "block", f"{tool} at depth {parent + 1}", agent)
                return _deny(f"[{MARK}: block depth {parent + 1} of {limits.depth}] Subagents may nest {limits.depth} deep in this session "
                             f"(agent-tracer's guard); this one would be {parent + 1} deep. Do the work here instead of starting another subagent.")
            d["pending"].append(parent + 1)
        loop = _loop(state, tool, args, agent, limits)
        if loop:
            return loop
        return _warn(state, limits)


def _session_start(state: State, event: dict[str, Any], limits: Limits, env: dict[str, str]) -> dict[str, Any] | None:
    d = state.data
    if event.get("source") in ("startup", "resume", "fork", None):
        # a session's limit counts from when it was started or resumed: a resumed session's copied history is not new spend
        t = {k: v + d["baseline"][k] for k, v in state.totals().items()}
        d["baseline"] = {"usd": t["usd"], "tokens": t["tokens"], "steps": t["steps"]}
        d.pop("stopped", None)
    keys = [k for k in API_CREDENTIALS if env.get(k)]
    d["credentials"] = keys
    messages = []
    if keys and limits.warn_api_key:
        which = " and ".join(keys)
        messages.append(f"[{MARK}: warn billing {keys[0]}] {which} {'is' if len(keys) == 1 else 'are'} set in this shell, so this session can bill "
                        "that API credential instead of your Claude plan (claude -p always uses it; interactive sessions use it once approved). "
                        f"To use your plan, start Claude Code without it: unset {keys[0]}.")
        state.event("billing", "warn", keys[0])
    context = (f"agent-tracer's guard limits this session to {limits.words()}"
               + (f", stops a command repeated {limits.repeats} times in a row with the same result" if limits.repeats else "")
               + (f", and lets subagents nest {limits.depth} deep" if limits.depth else "") + ". Plan the work to fit.")
    out: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    if messages:
        out["systemMessage"] = " ".join(messages)
    return out


def _after(state: State, event: dict[str, Any], agent: str) -> None:
    tool, args = str(event.get("tool_name") or ""), event.get("tool_input")
    result = event.get("tool_response") if event.get("hook_event_name") == "PostToolUse" else {"error": event.get("error")}
    streaks = state.data["streaks"]
    s = streaks.get(agent)
    key, fp = _fp(tool, args), _fp(tool, args, result)
    if tool in READ_ONLY and (s is None or s["key"] != key):
        return  # reading in between does not break a run of the same command
    if s is not None and s["key"] == key and s["fp"] == fp:
        s["count"] += 1
    else:
        streaks[agent] = {"key": key, "fp": fp, "count": 1, "blocked": False, "tool": tool}


def _loop(state: State, tool: str, args: Any, agent: str, limits: Limits) -> dict[str, Any] | None:
    s = state.data["streaks"].get(agent)
    if not limits.repeats or s is None or s["key"] != _fp(tool, args) or s["count"] < limits.repeats:
        return None
    what = f"{tool} x{s['count']}"
    if not s["blocked"]:
        s["blocked"] = True
        state.event("repeated_calls", "block", what, agent)
        return _deny(f"[{MARK}: block repeated_calls {what}] This exact {tool} call has run {s['count']} times in a row with the same result. "
                     "agent-tracer's guard refused it this once; try something different. Asking for it again stops the session.")
    state.event("repeated_calls", "stop", what, agent)
    state.data["stopped"] = {"limit": "repeated_calls", "value": what}
    words = (f"[{MARK}: stop repeated_calls {what}] The same {tool} call kept getting the same result, was refused once, and was asked for "
             f"again, so agent-tracer's guard stopped this session. Start a new one, or: agent-tracer guard reset {state.session}")
    return _deny(words, words)


def _warn(state: State, limits: Limits) -> dict[str, Any] | None:
    """Once, at 80% of a limit, and once when a model has no price (a dollar limit then counts only the priced calls)."""
    t, said, d = state.totals(), [], state.data
    for limit, cap in (("usd", limits.usd), ("tokens", limits.tokens), ("steps", limits.steps)):
        if cap and t[limit] >= 0.8 * cap and limit not in d["warned"]:
            d["warned"].append(limit)
            state.event(limit, "warn", "80%")
            said.append(f"[{MARK}: warn {limit} 80%] 80% of this session's {LIMIT_WORDS[limit]} is used "
                        f"({_spent(limit, t[limit])} of {_spent(limit, cap)}).")
    if limits.usd is not None and d["unpriced"] and "unpriced" not in d["warned"]:
        d["warned"].append("unpriced")
        said.append(f"[{MARK}: warn usd unpriced] {', '.join(d['unpriced'])} {'is' if len(d['unpriced']) == 1 else 'are'} not in agent-tracer's "
                    "price table, so the dollar limit counts only the other calls; the token and call limits still hold.")
    if not said:
        return None
    text = " ".join(said)
    return {"systemMessage": text, "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}


def _spent(limit: str, v: float) -> str:
    return f"${v:.2f}" if limit == "usd" else f"{int(v):,}"


def main(argv: list[str], limits: Limits) -> int:
    """`agent-tracer hook claude-code ...`: read one event on stdin, answer on stdout. Fails open: an error of its own is
    written to errors.log in the state folder and never blocks the session."""
    try:
        event = json.loads(sys.stdin.read() or "{}")
        out = handle(event, limits)
        if out:
            sys.stdout.write(json.dumps(out))
        return 0
    except Exception as exc:  # noqa: BLE001
        try:
            state_dir().mkdir(parents=True, exist_ok=True)
            with (state_dir() / "errors.log").open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {type(exc).__name__}: {exc}\n")
        except OSError:
            pass
        return 0
