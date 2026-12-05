"""Codex sessions read as runs: each session a run, each subagent a child run, every request and tool call a span.

Codex keeps a rollout per session at `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl` (default `~/.codex`;
archived ones in `archived_sessions/`); a hook's `transcript_path` is that file. Its format is not a documented
interface: what this reads is what Codex writes and what other readers have observed (ccusage's notes, rust/adapters/
codex/src/README.md), and anything else on a line is ignored. One JSON object per line, `{timestamp, type, payload}`:

- `session_meta` (the session's id, folder, git branch, Codex version, and for a fork `forked_from_id`, for a spawned
  subagent `source.subagent.thread_spawn.parent_thread_id`), `turn_context` (the model of the turns that follow),
  `response_item`s (assistant messages, function calls and their outputs) and `event_msg`s.
- A request's usage is an `event_msg` `token_count`: `info.last_token_usage` is that request's own, `info.total_token_usage`
  the running total. Codex writes a token_count again when only the rate limits changed, and one with `info` null; neither
  spent anything, so a request is counted when the running total advances. `input_tokens` includes `cached_input_tokens`,
  and `output_tokens` includes `reasoning_output_tokens`, which are not added again.
- A fork or a spawned subagent begins with a copy of its parent's history, usage included (ccusage#950: "91x
  inflation"). Its leading requests that equal the parent's, in order, are the parent's and are not counted again; with
  the parent's log not there to compare, they are counted and the import says so (`unverified`).

Counting it correctly is the point (ccusage counted Codex subagents 91 times over, and by 10-20x on some days,
ccusage#950, #1434):

- Cached input at the cache-read price, the rest at the input price, output (reasoning included) at the output price, each
  model by its exact id; a model not in the price table, or a service tier with no rate in it (priority, flex), is unknown,
  never a near match's price. OpenAI charges for cache writes only on its newest models, and Codex does not report them, so
  a model that charges for them is priced without that part.
- Which credential paid is not in the rollout. A run says plan-billed, API key or not recorded, and its dollars are always
  the API-equivalent price at list rates, never $0.
- Not counted yet: the requests of a remote compaction (a `token_usage_record` item with no token_count of its own).

Shell tools (`shell`, `exec_command`, ...) are one tool, `Bash`, as Codex's hooks name them; a result's exit code is read
from its JSON (`metadata.exit_code`) or its text (`Exit code: N`). Secrets are masked in everything kept unless content is
left out altogether. The in-browser importer, web/sessions.js, does the same, and tests/test_codex.py holds the two equal.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import claude_code as cc
from .claude_code import Call, Imported, Options, Prompt, Result, Run
from .otlp import trace_id

SOURCE = "codex"
PROVIDER = "openai"
LIMITS = "codex-rate-limits.json"
SHELLS = frozenset({"shell", "local_shell", "shell_command", "exec_command", "container.exec"})
STANDARD_TIERS = frozenset({"", "default", "standard"})
TEXT_RESULT = re.compile(r"^Exit code: (-?[0-9]+)\nWall time: [^\n]*\nOutput:\n(.*)\Z", re.S)


def default_roots() -> list[Path]:
    """Where Codex keeps its sessions: $CODEX_HOME (else ~/.codex) `sessions` and `archived_sessions`. Only the rollouts
    there are read, never the home's auth, config or history files."""
    env = os.environ.get("CODEX_HOME", "")
    home = Path(env.strip()).expanduser() if env.strip() else Path.home() / ".codex"
    return [home / "sessions", home / "archived_sessions"]


discover = cc.discover


@dataclass
class _Request:
    line: int  # the line the token_count is on
    ns: int | None
    model: str
    tier: str
    usage: tuple[int, int, int]  # (input including cached, cached, output including reasoning)
    sig: tuple[Any, ...]  # what a copy of it in a child's file repeats
    blocks: list[tuple[dict[str, Any], int]]


@dataclass
class _Scan:
    name: str
    thread: str
    parent: str = ""  # a spawned subagent's parent thread
    forked: str = ""
    cwd: str = ""
    branch: str = ""
    version: str = ""
    bad: int = 0
    copies: int = 0  # token_counts that repeated figures already counted
    requests: list[_Request] = field(default_factory=list)
    prompts: list[tuple[int, Prompt]] = field(default_factory=list)
    results: list[tuple[int, str, Result]] = field(default_factory=list)
    times: list[tuple[int, int]] = field(default_factory=list)  # (line, time)
    limits: list[tuple[int, int, dict[str, Any]]] = field(default_factory=list)  # (line, time, the plan's windows) each time they changed
    replayed: int = 0  # leading requests that are the parent's


def _tuple(u: Any) -> tuple[int, int, int] | None:
    if not isinstance(u, dict):
        return None
    inp, cached, out = cc._int(u.get("input_tokens")), cc._int(u.get("cached_input_tokens")), cc._int(u.get("output_tokens"))
    return (inp, cached, out) if inp or cached or out else None


WINDOWS = {300: "five_hour", 10080: "seven_day"}  # a rate limit's window_minutes: Codex's 5-hour and weekly limits


def _windows(rl: Any) -> dict[str, Any]:
    """The plan's own figures in a token_count's `rate_limits`, named as the status line names Claude's:
    {"five_hour": {"used_percentage", "resets_at"}, "seven_day": ...}."""
    out: dict[str, Any] = {}
    for key in ("primary", "secondary"):
        w = rl.get(key) if isinstance(rl, dict) else None
        if isinstance(w, dict) and w.get("window_minutes") in WINDOWS:
            pct, at = w.get("used_percent"), w.get("resets_at")
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (pct, at)):
                out[WINDOWS[w["window_minutes"]]] = {"used_percentage": float(pct), "resets_at": at}
    return out


def advance(info: dict[str, Any], grand: int, prev: tuple[int, int, int] | None) -> tuple[Any, Any, Any, int, Any, bool]:
    """What a token_count's `info` adds to a session whose running total (input plus output) was `grand`, last `prev`:
    (the request's own usage or None, the running total, the last request, the new grand, the new prev, whether it only
    repeated figures already counted). A request is when the running total advances; its usage is `last_token_usage`, or the
    difference of the totals when that is missing."""
    total, one = _tuple(info.get("total_token_usage")), _tuple(info.get("last_token_usage"))
    if total is not None:
        if total[0] + total[2] <= grand:
            return None, total, one, grand, prev, True
        before = prev or (0, 0, 0)
        delta = one or (max(total[0] - before[0], 0), max(total[1] - before[1], 0), max(total[2] - before[2], 0))
        return delta, total, one, total[0] + total[2], total, False
    return one, total, one, grand, prev, False


def _shell_command(v: Any) -> str:
    if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
        return v[2] if len(v) >= 3 and v[0] in ("bash", "sh", "zsh") and v[1] in ("-lc", "-c") else " ".join(v)
    return v if isinstance(v, str) else ""


def _block(p: dict[str, Any]) -> dict[str, Any] | None:
    """A call the model made, as the importer's tool_use block: (id, canonical name, arguments)."""
    kind = p.get("type")
    cid = p.get("call_id") if isinstance(p.get("call_id"), str) else (p.get("id") if isinstance(p.get("id"), str) else "")
    if kind == "local_shell_call":
        action = p.get("action") if isinstance(p.get("action"), dict) else {}
        return {"type": "tool_use", "id": cid, "name": "Bash", "input": {"command": _shell_command(action.get("command"))}}
    if kind not in ("function_call", "custom_tool_call"):
        return None
    name = p.get("name") if isinstance(p.get("name"), str) and p.get("name") else "tool"
    raw = p.get("arguments") if kind == "function_call" else p.get("input")
    raw = raw if isinstance(raw, str) else ""
    args: Any = {"input": raw}
    if kind == "function_call":
        try:
            v = json.loads(raw)
        except ValueError:
            v = None
        if isinstance(v, dict):
            args = v
    if name in SHELLS and isinstance(args, dict):
        command = _shell_command(args["command"] if "command" in args else args.get("cmd"))
        if command:
            args = {"command": command, **{k: x for k, x in args.items() if k not in ("command", "cmd")}}
        name = "Bash"
    return {"type": "tool_use", "id": cid, "name": name, "input": args}


def _result(output: Any) -> tuple[str, bool]:
    """(the text a tool returned, whether it failed): from the JSON Codex wraps a shell result in, or its text form."""
    ok = True
    if isinstance(output, dict):
        ok = output.get("success") is not False
        output = output.get("content")
    if not isinstance(output, str):
        return "", not ok
    text, code = output, None
    if output.lstrip().startswith("{"):
        try:
            v = json.loads(output)
        except ValueError:
            v = None
        if isinstance(v, dict) and isinstance(v.get("output"), str):
            text = v["output"]
            meta = v.get("metadata")
            if isinstance(meta, dict) and isinstance(meta.get("exit_code"), int) and not isinstance(meta.get("exit_code"), bool):
                code = meta["exit_code"]
    else:
        m = TEXT_RESULT.match(output)
        if m:
            code, text = int(m.group(1)), m.group(2)
    return text, (code not in (None, 0)) or not ok or text.startswith("apply_patch verification failed")


def _scan(name: str, text: str) -> _Scan | None:
    lines, bad = [], 0
    for raw in text.split("\n"):
        if not raw.strip():
            continue
        try:
            v = json.loads(raw)
        except ValueError:
            bad += 1
            continue
        if isinstance(v, dict):
            lines.append(v)
        else:
            bad += 1
    meta = next((l["payload"] for l in lines if l.get("type") == "session_meta" and isinstance(l.get("payload"), dict)
                 and isinstance(l["payload"].get("id"), str) and l["payload"]["id"]), None)
    if meta is None:
        return None
    sc = _Scan(name, meta["id"], bad=bad)
    sc.forked = meta["forked_from_id"] if isinstance(meta.get("forked_from_id"), str) else ""
    src = meta.get("source")
    spawn = src.get("subagent") if isinstance(src, dict) else None
    spawn = spawn.get("thread_spawn") if isinstance(spawn, dict) else None
    if isinstance(spawn, dict) and isinstance(spawn.get("parent_thread_id"), str):
        sc.parent = spawn["parent_thread_id"]
    sc.cwd = meta["cwd"] if isinstance(meta.get("cwd"), str) else ""
    sc.version = meta["cli_version"] if isinstance(meta.get("cli_version"), str) else ""
    git = meta.get("git")
    sc.branch = git["branch"] if isinstance(git, dict) and isinstance(git.get("branch"), str) else ""
    model, tier, last = "", "", 0
    pending: list[tuple[dict[str, Any], int]] = []
    grand = 0  # the running total's input and output, the last time it advanced
    prev: tuple[int, int, int] | None = None
    for i, line in enumerate(lines):
        t = cc.ns_of(line.get("timestamp"))
        when = t if t is not None else last
        if t is not None:
            sc.times.append((i, t))
            last = t
        p = line.get("payload")
        if not isinstance(p, dict):
            continue
        kind, sub = line.get("type"), p.get("type")
        if kind == "turn_context":
            if isinstance(p.get("model"), str) and p["model"]:
                model = p["model"]
            if not sc.cwd and isinstance(p.get("cwd"), str):
                sc.cwd = p["cwd"]
        elif kind == "event_msg":
            if sub == "user_message" and isinstance(p.get("message"), str) and p["message"].strip():
                sc.prompts.append((i, Prompt(f"line-{i}", when, p["message"])))
            elif sub == "thread_settings_applied" and isinstance(p.get("thread_settings"), dict) and "service_tier" in p["thread_settings"]:
                v = p["thread_settings"]["service_tier"]
                tier = v if isinstance(v, str) else ""
            elif sub == "token_count":
                seen = _windows(p.get("rate_limits"))  # the plan's own figures, whether or not anything was spent
                if seen and t is not None and (not sc.limits or sc.limits[-1][2] != seen):
                    sc.limits.append((i, t, seen))
                info = p.get("info")
                if not isinstance(info, dict):
                    continue
                delta, total, one, grand, prev, repeated = advance(info, grand, prev)
                if repeated:
                    sc.copies += 1
                if delta is None:
                    continue
                sc.requests.append(_Request(i, t, model, tier, delta, (total, one), pending))
                pending = []
        elif kind == "response_item":
            if sub == "message" and p.get("role") == "assistant":
                text = "\n".join(c["text"] for c in p.get("content", []) if isinstance(c, dict) and c.get("type") == "output_text" and isinstance(c.get("text"), str)) \
                    if isinstance(p.get("content"), list) else ""
                if text:
                    pending.append(({"type": "text", "text": text}, when))
            elif sub in ("function_call", "custom_tool_call", "local_shell_call"):
                b = _block(p)
                if b is not None:
                    pending.append((b, when))
            elif sub in ("function_call_output", "custom_tool_call_output") and isinstance(p.get("call_id"), str):
                text_out, failed = _result(p.get("output"))
                sc.results.append((i, p["call_id"], Result(when, text_out, failed, None)))
    return sc


def read(files: list[tuple[str, str]]) -> tuple[list[Run], Imported]:
    """Every run in these rollouts, with each request counted once."""
    scans: list[_Scan] = []
    skipped: list[str] = []
    stats = Imported(traces=[], skipped=skipped)
    by_thread: dict[str, _Scan] = {}
    for name, text in files:
        sc = _scan(name, text)
        if sc is None:
            skipped.append(name)
            continue
        stats.bad_lines += sc.bad
        if sc.thread in by_thread:  # the same session kept twice (sessions/ and archived_sessions/): the first is counted
            stats.copies += len(sc.requests)
            continue
        stats.copies += sc.copies
        by_thread[sc.thread] = sc
        scans.append(sc)
    for sc in scans:  # a fork's or a subagent's copy of its parent's history, requests included
        mark = sc.parent or sc.forked
        if not mark or not sc.requests:
            continue
        parent = by_thread.get(mark)
        if parent is None:
            stats.unverified += 1
            continue
        k = 0
        while k < len(sc.requests) and k < len(parent.requests) and sc.requests[k].sig == parent.requests[k].sig:
            k += 1
        sc.replayed = k
        stats.replays += k

    def session_of(sc: _Scan) -> str:
        cur, seen = sc, {sc.thread}
        while cur.parent:
            nxt = by_thread.get(cur.parent)
            if nxt is None or nxt.thread in seen:
                return cur.parent
            seen.add(nxt.thread)
            cur = nxt
        return cur.thread

    runs: list[Run] = []
    for sc in scans:
        main = not sc.parent
        run = Run(sc.thread, sc.name, session_of(sc), "" if main else sc.thread, main, source=SOURCE, provider=PROVIDER, parent_key=sc.parent)
        run.version, run.cwd, run.branch = sc.version, sc.cwd, sc.branch
        k = sc.replayed
        boundary = sc.requests[k - 1].line if k else -1
        own = [(i, t) for i, t in sc.times if i > boundary or i == 0]
        if own:
            run.first_ns, run.last_ns = min(t for _, t in own), max(t for _, t in own)
        for n, rq in enumerate(sc.requests[k:], start=k + 1):
            inp, cached, out = rq.usage
            usage = {"input_tokens": max(inp - cached, 0), "cache_read_input_tokens": cached, "output_tokens": out}
            if rq.tier not in STANDARD_TIERS:
                usage["unpriced_tier"] = rq.tier
            when = rq.ns if rq.ns is not None else (run.last_ns or 0)
            first = min([w for _, w in rq.blocks] + [when])
            run.calls.append(Call(f"{sc.thread}#{n}", "", rq.model or "unknown", usage, first, when, None, None, rq.blocks))
            run.call_line.append(rq.line)
        stats.limits += [{"ns": t, "session": sc.thread, **w} for i, t, w in sc.limits if i > boundary]
        run.prompts = [(i, p) for i, p in sc.prompts if i > boundary]
        for i, cid, res in sc.results:
            if i > boundary:
                run.results[cid] = res
                cc._guard(run, str(res.content), res.ns)  # where agent-tracer's guard refused a call: its marker is in the result
        runs.append(run)
    children: dict[str, list[Run]] = {}
    for r in runs:
        if r.parent_key:
            children.setdefault(r.parent_key, []).append(r)
    for r in runs:  # a subagent's thread id, in the result of the call that started it, is the link
        for child in children.get(r.key, []):
            for cid, res in r.results.items():
                if child.agent_id in str(res.content):
                    r.links.setdefault(child.agent_id, cid)
                    break
    return runs, stats


def _relate(runs: list[Run]) -> None:
    by_key = {r.key: r for r in runs}
    for r in runs:
        if r.main:
            r.agent_type = SOURCE
            r.trace = trace_id(SOURCE, r.session)
        else:
            r.parent = by_key.get(r.parent_key)
            r.agent_type = "subagent"
            r.trace = trace_id(SOURCE, r.session, "agent", r.agent_id)


def import_texts(files: list[tuple[str, str]], options: Options | None = None) -> Imported:
    """Codex rollouts (relative path, text) as runs, ready to write as OTLP JSON Lines (claude_code.write_runs)."""
    options = options or Options()
    if options.billing not in cc.BILLING:
        raise ValueError(f"billing is one of {', '.join(cc.BILLING)}, not {options.billing!r}")
    if options.content not in cc.CONTENT:
        raise ValueError(f"content is one of {', '.join(cc.CONTENT)}, not {options.content!r}")
    runs, stats = read(files)
    cc.to_traces(runs, options, stats, relate=_relate)
    return stats


def write_limits(stats: Imported, out: str | Path) -> Path | None:
    """The plan's own figures the rollouts recorded (the used percent of the 5-hour and weekly windows, and when they
    reset), next to the run files, for `agent-tracer limits`. A .json file, so the runs folder does not read it as spans."""
    if not stats.limits:
        return None
    path = Path(out) / LIMITS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(stats.limits, key=lambda r: (r["ns"], r["session"])), separators=(",", ":")), encoding="utf-8")
    return path


def read_limits(folder: str | Path) -> tuple[list[dict[str, Any]], list[Path]]:
    """The plan's own figures `import codex` kept under a runs folder (or in the file named), with where they were."""
    root = Path(folder)
    found = [root] if root.is_file() else sorted(root.rglob(LIMITS)) if root.is_dir() else []
    out: list[dict[str, Any]] = []
    for path in found:
        try:
            records = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out += [r for r in records if isinstance(r, dict) and isinstance(r.get("five_hour"), dict)] if isinstance(records, list) else []
    return out, found
