"""The guard as a Codex hook: limits for an interactive Codex session, which nothing else enforces.

Codex's hooks (learn.chatgpt.com/docs/hooks, read 2026-12-01) are enabled by default, read from `$CODEX_HOME/hooks.json`
(or a trusted project's `.codex/hooks.json`) after the user has reviewed and trusted them with `/hooks`, and are given
`session_id`, `transcript_path` (a string or null: the rollout), `cwd`, `hook_event_name` and `model`. Like the Claude Code
guard (hook.py), this counts a session's spend from its own rollout, because hooks are given no cost, and limits:

- dollars (the API-equivalent price, whoever pays), tokens and model calls per session, each request counted once as the
  importer counts it (codex.py), subagents included: a subagent's rollout is found by the id SubagentStart names, and its
  leading requests that repeat the parent's history are not counted again;
- the same tool call with the same result N times in a row: refused once, and if it is asked for again the session is
  stopped;
- at session start, a warning when `CODEX_API_KEY` or `OPENAI_API_KEY` is set (`codex exec` bills the API with the first).

How a stop works here differs from Claude Code's, because Codex's hooks differ. A PreToolUse hook can deny a call
(`hookSpecificOutput.permissionDecision: "deny"` with a reason), but `continue` and `stopReason` are not supported there
(they mark the hook failed and the call goes ahead): so once a session is stopped every further tool call is denied, with
the reason telling the model to stop and report; PostToolUse answers `continue: false` with a `stopReason`, which Codex
documents as replacing the result with stop text; UserPromptSubmit answers `decision: "block"`, so the next prompt is
refused until `agent-tracer guard reset`. Whether Codex ends the turn at `continue: false` is not stated in its docs and
was not tried (the real Codex is not run for this work), so this does not claim it does: what is certain is that no
further tool runs and the next prompt is refused.

What it cannot do: stop a reply already being written, or a turn that calls no tool; the rollout is written a moment
behind the conversation, so a limit can be passed by the request in flight; Codex's hooks do not say which subagent a tool
call came from, so nesting depth cannot be capped (the subagents' spend is counted). The guard's own state is one small
JSON file per session in ~/.agent-tracer/codex (or $AGENT_TRACER_STATE); it reads nothing in ~/.codex but the rollouts
Codex names (and the subagents' beside them).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from ..costs import Reply, Tokens, cost
from . import codex
from .claude_code import ns_of, utc_date
from .hook import MARK, Limits, State, _fp, _over, _stop_words, _warn

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStart")
API_CREDENTIALS = ("CODEX_API_KEY", "OPENAI_API_KEY")
SPAWN = frozenset({"spawn_agent", "Agent"})
VARYING = ("duration", "wall", "elapsed", "time", "chunk_id", "session_id", "pid")  # parts of a tool's response that differ between identical runs


def state_dir() -> Path:
    return Path(os.environ.get("AGENT_TRACER_STATE") or Path.home() / ".agent-tracer" / "codex")


def _steady(v: Any) -> Any:
    """A tool's response without what differs between two identical runs (how long it took, a chunk id)."""
    if isinstance(v, dict):
        return {k: _steady(x) for k, x in v.items() if not any(w in k.lower() for w in VARYING)}
    if isinstance(v, list):
        return [_steady(x) for x in v]
    return v


def _tool(name: str) -> str:
    return "Bash" if name in codex.SHELLS else name


class CodexState(State):
    """The session's state, with spend read from Codex's rollouts."""

    def __init__(self, session: str, root: Path | None = None):
        super().__init__(session, root or state_dir())

    def __enter__(self) -> CodexState:
        super().__enter__()
        self.data.setdefault("agent", "codex")
        for key, empty in (("agents", []), ("agent_files", {}), ("rollouts", {}), ("sigs", [])):
            self.data.setdefault(key, empty)
        return self

    def read(self, transcript: str | None) -> None:
        if not transcript:
            return
        main = Path(transcript).expanduser()
        self.data["transcript"] = str(main)
        self._read(main, True)
        for agent in self.data["agents"]:
            path = self.data["agent_files"].get(agent)
            if path is None or not Path(path).is_file():
                found = next(iter(sorted(main.parent.glob(f"rollout-*-{agent}.jsonl"))), None)
                if found is None:
                    found = next(iter(sorted(main.parents[3].rglob(f"rollout-*-{agent}.jsonl"))), None) if len(main.parents) > 3 else None
                if found is None:
                    continue
                path = self.data["agent_files"][agent] = str(found)
            self._read(Path(path), False)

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
        rollout = self.data["rollouts"].setdefault(str(path), {"grand": 0, "prev": None, "model": "", "tier": "", "n": 0, "replaying": not main})
        responses, sigs = self.data["responses"], self.data["sigs"]
        for raw in chunk[: end + 1].split(b"\n"):
            if not raw.strip():
                continue
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            p = line.get("payload") if isinstance(line, dict) else None
            if not isinstance(p, dict):
                continue
            kind, sub = line.get("type"), p.get("type")
            if kind == "turn_context" and isinstance(p.get("model"), str) and p["model"]:
                rollout["model"] = p["model"]
            elif kind == "event_msg" and sub == "thread_settings_applied" and isinstance(p.get("thread_settings"), dict) \
                    and "service_tier" in p["thread_settings"]:
                v = p["thread_settings"]["service_tier"]
                rollout["tier"] = v if isinstance(v, str) else ""
            elif kind == "event_msg" and sub == "token_count" and isinstance(p.get("info"), dict):
                prev = tuple(rollout["prev"]) if rollout["prev"] else None
                delta, total, one, grand, prev, _ = codex.advance(p["info"], rollout["grand"], prev)
                rollout["grand"], rollout["prev"] = grand, list(prev) if prev else None
                if delta is None:
                    continue
                rollout["n"] += 1
                sig = _fp(total, one)
                if not main and rollout["replaying"]:
                    n = rollout["n"] - 1
                    if n < len(sigs) and sigs[n] == sig:
                        continue  # the parent's history, replayed in the subagent's rollout
                    rollout["replaying"] = False
                if main:
                    sigs.append(sig)
                inp, cached, out = delta
                model = rollout["model"] or "unknown"
                ns = ns_of(line.get("timestamp")) or time.time_ns()
                if rollout["tier"] not in codex.STANDARD_TIERS:
                    usd = None
                    label = f"{model} ({rollout['tier']} service tier)"
                else:
                    usd, _src = cost(Reply("openai", model, None, None, Tokens(inp, out, min(cached, inp), 0)), model, on=utc_date(ns))
                    label = model
                if usd is None and label not in self.data["unpriced"]:
                    self.data["unpriced"].append(label)
                responses[f"{path}#{rollout['n']}"] = [inp + out, usd]


# ---- the decisions -----------------------------------------------------------------------------------------
def _deny(reason: str) -> dict[str, Any]:
    """A PreToolUse refusal. Codex does not support `continue` or `stopReason` there (the hook would be marked failed and the
    call would go ahead), so there are none."""
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}


def _stopped_words(state: CodexState) -> str:
    s = state.data["stopped"]
    return _stop_words(s["limit"], s["value"]).replace("{session}", state.session) + " Do not try another tool call: stop and tell the user."


def _stop(state: CodexState, limit: str, value: str, agent: str = "") -> None:
    state.event(limit, "stop", value, agent)
    state.data["stopped"] = {"limit": limit, "value": value}


def handle(event: dict[str, Any], limits: Limits, root: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any] | None:
    """One hook call: the event Codex sent on stdin; what to answer on stdout (None: nothing to say)."""
    env = os.environ if env is None else env
    name = event.get("hook_event_name")
    session = str(event.get("session_id") or "unknown")
    with CodexState(session, root) as state:
        d = state.data
        d["limits"] = {"usd": limits.usd, "tokens": limits.tokens, "steps": limits.steps, "repeats": limits.repeats, "depth": None}
        if name == "SubagentStart" and isinstance(event.get("agent_id"), str) and event["agent_id"] not in d["agents"]:
            d["agents"].append(event["agent_id"])
        state.read(event.get("transcript_path") if isinstance(event.get("transcript_path"), str) else None)
        if name == "SessionStart":
            return _session_start(state, event, limits, env)
        if name == "PostToolUse":
            _after(state, event)
            over = _over(state, limits) if not d.get("stopped") else None
            if over:
                _stop(state, *over)
            if d.get("stopped"):
                return {"continue": False, "stopReason": _stopped_words(state)}
            return None
        if name == "UserPromptSubmit":
            over = _over(state, limits) if not d.get("stopped") else None
            if over:
                _stop(state, *over)
            if d.get("stopped"):
                return {"decision": "block", "reason": _stopped_words(state)}
            return None
        if name != "PreToolUse":
            return None
        tool, args = _tool(str(event.get("tool_name") or "")), event.get("tool_input")
        if d.get("stopped"):
            return _deny(_stopped_words(state))
        over = _over(state, limits)
        if over:
            _stop(state, *over)
            return _deny(_stopped_words(state))
        loop = _loop(state, tool, args, limits)
        if loop:
            return loop
        return _warn(state, limits)


def _session_start(state: CodexState, event: dict[str, Any], limits: Limits, env: dict[str, str]) -> dict[str, Any] | None:
    d = state.data
    if event.get("source") in ("startup", "resume", "fork", None):
        # a session's limit counts from when it was started or resumed: a resumed or forked session's copied history is not new spend
        t = {k: v + d["baseline"][k] for k, v in state.totals().items()}
        d["baseline"] = {"usd": t["usd"], "tokens": t["tokens"], "steps": t["steps"]}
        d.pop("stopped", None)
    keys = [k for k in API_CREDENTIALS if env.get(k)]
    d["credentials"] = keys
    messages = []
    if keys and limits.warn_api_key:
        which = " and ".join(keys)
        messages.append(f"[{MARK}: warn billing {keys[0]}] {which} {'is' if len(keys) == 1 else 'are'} set in this shell. `codex exec` bills the API with "
                        "CODEX_API_KEY instead of your ChatGPT plan, and an OPENAI_API_KEY can bill the API if Codex is signed in with an API key "
                        f"(`codex login status` says which). To use your plan, start Codex without it: unset {keys[0]}.")
        state.event("billing", "warn", keys[0])
    context = (f"agent-tracer's guard limits this session to {limits.words()}"
               + (f" and stops a command repeated {limits.repeats} times in a row with the same result" if limits.repeats else "") + ". Plan the work to fit.")
    out: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    if messages:
        out["systemMessage"] = " ".join(messages)
    return out


def _after(state: CodexState, event: dict[str, Any]) -> None:
    tool, args = _tool(str(event.get("tool_name") or "")), event.get("tool_input")
    streaks = state.data["streaks"]
    s = streaks.get("")
    key, fp = _fp(tool, args), _fp(tool, args, _steady(event.get("tool_response")))
    if s is not None and s["key"] == key and s["fp"] == fp:
        s["count"] += 1
    else:
        streaks[""] = {"key": key, "fp": fp, "count": 1, "blocked": False, "tool": tool}


def _loop(state: CodexState, tool: str, args: Any, limits: Limits) -> dict[str, Any] | None:
    s = state.data["streaks"].get("")
    if not limits.repeats or s is None or s["key"] != _fp(tool, args) or s["count"] < limits.repeats:
        return None
    what = f"{tool} x{s['count']}"
    if not s["blocked"]:
        s["blocked"] = True
        state.event("repeated_calls", "block", what)
        return _deny(f"[{MARK}: block repeated_calls {what}] This exact {tool} call has run {s['count']} times in a row with the same result. "
                     "agent-tracer's guard refused it this once; try something different. Asking for it again stops the session.")
    state.event("repeated_calls", "stop", what)
    state.data["stopped"] = {"limit": "repeated_calls", "value": what}
    return _deny(f"[{MARK}: stop repeated_calls {what}] The same {tool} call kept getting the same result, was refused once, and was asked for "
                 f"again, so agent-tracer's guard stopped this session. Start a new one, or: agent-tracer guard reset {state.session}. "
                 "Do not try another tool call: stop and tell the user.")


def main(argv: list[str], limits: Limits) -> int:
    """`agent-tracer hook codex ...`: read one event on stdin, answer on stdout. Fails open: an error of its own is written
    to errors.log in the state folder and never blocks the session."""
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
