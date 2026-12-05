"""Claude Code sessions read as runs: each session a run, each subagent a child run, every response and tool call a span.

Claude Code keeps a transcript per session at `~/.claude/projects/<project>/<session id>.jsonl` and, for each subagent,
`<project>/<session id>/subagents/agent-<agent id>.jsonl` (the hooks reference names both: `transcript_path` and
`agent_transcript_path`). The format is not documented as an interface; what this reads is what Claude Code writes and
what other readers have observed, and anything else on a line is ignored.

Counting it correctly is the point, because the trackers people use have not (ccusage counted Codex subagents 91 times
over, ccusage#950; Claude Code's own /cost once doubled usage, claude-code#5904):

- One response is written as one line per content block (thinking, text, each tool call), every line repeating the
  response's `message.id`, `requestId` and usage. It is one model call, counted once.
- A resumed session's file can begin with copies of earlier responses, with the same message and request ids. A copy is
  counted once, in the session it came from (files are read oldest first).
- A subagent's file can replay a parent response under a new request id. A response whose message id is in the parent
  session is the parent's, not the subagent's.
- The Agent tool's result carries `totalTokens` and `usage`, which are the subagent's final request only, not its run
  (the hooks reference says so). They are never added: the subagent's own transcript is.
- `<synthetic>` lines (API errors, interruptions) carry no usage and are not model calls.
- Cache writes are priced by lifetime (`usage.cache_creation.ephemeral_5m_input_tokens` and `..._1h_...`, 1.25x and 2x
  the input price); a write not split by lifetime is priced at the 5-minute rate and the run says so. Cache reads at the
  read price; `usage.speed` "fast" at the model's fast-mode multiplier; each model by its exact id, a model not in the
  table is unknown, never a near match's price.
- Which credential paid is not in the transcript. A run says plan-billed, API key or not recorded, and its dollars are
  always the API-equivalent price at list rates, never $0.

Secrets are masked in everything kept (prompts, replies, tool arguments and results) unless content is left out
altogether. The in-browser importer, web/sessions.js, does the same, and tests/test_sessions.py holds the two equal.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from .. import semconv as sc
from ..costs import Reply, Tokens, cost
from ..sums import add_up
from .otlp import Double, Span, Trace, digest, span_id, trace_id
from . import waste
from .secrets import Masker

SOURCE = "claude-code"
TEXT_MAX = 2000  # characters kept of a prompt, a reply's text or a tool argument
RESULT_MAX = 4000  # of a tool's result
BILLING = ("plan", "api", "local", "unknown")
CONTENT = ("masked", "none")

# attribute names for what coding-agent sessions add: in semconv.py with the rest
SOURCE_ATTR, SOURCE_VERSION, SESSION_ID, PROJECT_DIR = sc.SOURCE, sc.SOURCE_VERSION, sc.SESSION_ID, sc.PROJECT_DIR
REPO, BRANCH, BILLING_ATTR, SECRETS_MASKED, CONTENT_ATTR = sc.REPO, sc.BRANCH, sc.BILLING, sc.SECRETS_MASKED, sc.CONTENT
CACHE_WRITE_1H, TTL_ASSUMED, FAST, PROMPT_ID = sc.CACHE_WRITE_1H, sc.TTL_ASSUMED, sc.FAST, sc.PROMPT_ID
PARENT_RUN, DEPTH, CHILD_RUN, PROMPTS = sc.PARENT_RUN, sc.DEPTH, sc.CHILD_RUN, sc.PROMPTS


@dataclass
class Options:
    content: str = "masked"  # masked | none
    billing: str = "unknown"  # plan | api | unknown: which credential paid, if known
    user: str | None = None  # who ran them; by default the user in the project's path
    plan_sessions: set[str] = field(default_factory=set)  # sessions `agent-tracer statusline` saw with a plan's rate limits


@dataclass
class Prompt:
    uuid: str
    ns: int
    text: str


@dataclass
class Result:
    ns: int
    content: Any
    is_error: bool
    detail: Any  # toolUseResult


@dataclass
class Call:
    key: str
    msg_id: str
    model: str
    usage: dict[str, Any]
    first_ns: int
    last_ns: int
    parent_uuid: str | None
    stop: str | None
    blocks: list[tuple[dict[str, Any], int]] = field(default_factory=list)  # (content block, when its line was written)


@dataclass
class Run:
    key: str
    file: str
    session: str
    agent_id: str  # "" for the main conversation
    main: bool
    calls: list[Call] = field(default_factory=list)
    prompts: list[tuple[int, Prompt]] = field(default_factory=list)  # (line number, prompt)
    results: dict[str, Result] = field(default_factory=dict)
    when: dict[str, int] = field(default_factory=dict)  # line uuid -> time
    call_line: list[int] = field(default_factory=list)  # the line number each call began on
    first_ns: int | None = None
    last_ns: int | None = None
    version: str = ""
    cwd: str = ""
    branch: str = ""
    links: dict[str, str] = field(default_factory=dict)  # a subagent's agent id -> the tool call id that started it
    guards: list[tuple[int, str, str, str]] = field(default_factory=list)  # where the guard acted: (time, action, limit, value)
    findings: list[dict[str, Any]] = field(default_factory=list)  # waste and loops (waste.py)
    parent: Run | None = None
    agent_type: str = ""
    trace: str = ""
    source: str = SOURCE  # whose session it is (codex.py's runs say "codex")
    provider: str = "anthropic"  # whose prices apply
    parent_key: str = ""  # Codex: the key of the run that started this one


@dataclass
class Imported:
    traces: list[Trace]
    runs: int = 0
    subagents: int = 0
    model_calls: int = 0
    tool_calls: int = 0
    copies: int = 0  # responses already counted in an earlier session's file
    replays: int = 0  # parent responses replayed in a subagent's file
    synthetic: int = 0  # <synthetic> lines and API errors, not model calls
    bad_lines: int = 0
    secrets: int = 0
    unpriced: list[str] = field(default_factory=list)
    cost: float = 0.0  # what is priced, API-equivalent
    skipped: list[str] = field(default_factory=list)  # files that are not Claude Code transcripts
    limits: list[dict[str, Any]] = field(default_factory=list)  # Codex: the plan's own figures its rollouts recorded (not in the browser's import)
    unverified: int = 0  # Codex forks whose parent's log was not there to tell replayed usage from new (so it may be counted twice)

    def summary(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("runs", "subagents", "model_calls", "tool_calls", "copies", "replays", "synthetic",
                                              "bad_lines", "secrets", "unpriced", "cost", "skipped", "unverified")}


# ---- small things both importers do the same way -----------------------------------------------------
_ISO = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:[.]([0-9]+))?(Z|[+-][0-9]{2}:?[0-9]{2})?$")


def ns_of(ts: Any) -> int | None:
    """An ISO 8601 time in nanoseconds since 1970, to the millisecond (what a browser's Date holds)."""
    if not isinstance(ts, str):
        return None
    m = _ISO.match(ts.strip())
    if not m:
        return None
    y, mo, d, h, mi, s, frac, zone = m.groups()
    try:
        t = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), tzinfo=UTC)
    except ValueError:
        return None
    ms = int((frac or "0")[:3].ljust(3, "0"))
    offset = 0
    if zone and zone != "Z":
        sign = -1 if zone[0] == "-" else 1
        z = zone[1:].replace(":", "")
        offset = sign * (int(z[:2]) * 60 + int(z[2:])) * 60
    seconds = int(t.timestamp()) - offset
    return (seconds * 1000 + ms) * 1_000_000


def utc_date(ns: int) -> date:
    return datetime.fromtimestamp(ns // 1_000_000_000, UTC).date()


def cut(text: str, limit: int) -> str:
    """At most `limit` characters (code points), saying how long it was when it is cut."""
    if len(text) <= limit:
        return text
    return text[:limit] + f"… [cut: {len(text):,} characters in all]"


def _int(x: Any) -> int:
    return x if isinstance(x, int) and not isinstance(x, bool) and x > 0 else 0


def _text_of(content: Any) -> str:
    """The text in a message's content: a string, or the text of its blocks (an image as "[image]")."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for b in content:
        if isinstance(b, dict):
            if b.get("type") == "text" and isinstance(b.get("text"), str):
                parts.append(b["text"])
            elif b.get("type") == "image":
                parts.append("[image]")
        elif isinstance(b, str):
            parts.append(b)
    return "\n".join(parts)


def _total(u: dict[str, Any]) -> int:
    return _int(u.get("input_tokens")) + _int(u.get("output_tokens")) + _int(u.get("cache_read_input_tokens")) + _int(u.get("cache_creation_input_tokens"))


def user_of(cwd: str) -> str:
    """The user in a project's path (/home/<user>/..., /Users/<user>/..., C:\\Users\\<user>\\...), or ""."""
    m = re.match(r"^(?:/home/|/Users/|[A-Za-z]:[\\/]Users[\\/])([^/\\]+)", cwd or "")
    return m.group(1) if m else ""


def repo_of(cwd: str) -> str:
    return re.split(r"[\\/]", (cwd or "").rstrip("/\\"))[-1] if cwd else ""


# ---- reading --------------------------------------------------------------------------------------------
def discover(root: str | Path) -> list[tuple[str, str]]:
    """Every .jsonl file under `root` (or `root` itself), as (path relative to root, text)."""
    root = Path(root)
    if root.is_file():
        return [(root.name, root.read_text(encoding="utf-8", errors="replace"))]
    out = []
    for p in sorted(root.rglob("*.jsonl")):
        rel = p.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        out.append((rel.as_posix(), p.read_text(encoding="utf-8", errors="replace")))
    return out


def default_roots() -> list[Path]:
    """Where Claude Code keeps its projects: $CLAUDE_CONFIG_DIR/projects (each of a comma-separated list), else
    ~/.claude/projects and ~/.config/claude/projects. Only the session transcripts there are read."""
    import os

    env = os.environ.get("CLAUDE_CONFIG_DIR", "")
    if env.strip():
        return [Path(p.strip()).expanduser() / "projects" for p in env.split(",") if p.strip()]
    home = Path.home()
    return [home / ".claude" / "projects", home / ".config" / "claude" / "projects"]


@dataclass
class _File:
    name: str
    lines: list[dict[str, Any]]
    bad: int
    session: str
    agent: str
    subagent: bool
    first_ns: int


def _parse(name: str, text: str) -> _File | None:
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
    if not any(isinstance(l.get("sessionId"), str) and l.get("type") in ("user", "assistant") for l in lines):
        return None
    path = PurePosixPath(name)
    stem = path.name[:-len(".jsonl")] if path.name.endswith(".jsonl") else path.name
    subagent = path.parent.name == "subagents" or stem.startswith("agent-")
    session = next((l["sessionId"] for l in lines if isinstance(l.get("sessionId"), str) and l["sessionId"]), stem)
    agent = stem[len("agent-"):] if stem.startswith("agent-") else ""
    if subagent and not agent:
        agent = next((str(l["agentId"]) for l in lines if l.get("agentId")), stem)
    times = [n for n in (ns_of(l.get("timestamp")) for l in lines) if n is not None]
    return _File(name, lines, bad, session, agent, subagent, min(times) if times else 0)


def _stream(f: _File, line: dict[str, Any]) -> tuple[str, str, bool]:
    """(run key, agent id, main?) for a line: a subagent's file is one run; in a main file, sidechain lines (the format
    before subagents had files of their own) are a run per agent."""
    if f.subagent:
        return f.name, f.agent, False
    if line.get("isSidechain") is True:
        agent = str(line.get("agentId") or "sidechain")
        return f"{f.name}#{agent}", agent, False
    return f.name, "", True


def read(files: list[tuple[str, str]]) -> tuple[list[Run], Imported]:
    """Every run in these transcripts, with each response counted once."""
    parsed, skipped, bad = [], [], 0
    for name, text in files:
        f = _parse(name, text)
        if f is None:
            skipped.append(name)
            continue
        parsed.append(f)
        bad += f.bad
    # oldest first, main conversations before subagents, so an original is met before its copies
    parsed.sort(key=lambda f: (f.subagent, f.first_ns, f.name))
    stats = Imported(traces=[], skipped=skipped, bad_lines=bad)
    runs: dict[str, Run] = {}
    seen: dict[str, str] = {}  # response key -> the run that has it
    main_ids: dict[str, set[str]] = {}  # session -> message ids of its main conversation
    dropped: set[tuple[str, str]] = set()
    lines_of: dict[str, str] = {}  # line uuid -> the run that has it: a resumed session copies lines with their uuids
    for f in parsed:
        mine: list[Run] = []
        for i, line in enumerate(f.lines):
            key, agent_id, main = _stream(f, line)
            run = runs.get(key)
            if run is None:
                run = runs[key] = Run(key, f.name, f.session, agent_id, main)
                mine.append(run)
            uuid = line.get("uuid") if isinstance(line.get("uuid"), str) else ""
            if uuid and lines_of.get(uuid, key) != key:
                msg = line.get("message")
                if line.get("type") == "assistant" and isinstance(msg, dict) and isinstance(msg.get("id"), str):
                    copy = (key, f"{msg['id']}\x00{line.get('requestId') if isinstance(line.get('requestId'), str) else ''}")
                    if copy not in dropped:
                        dropped.add(copy)
                        stats.copies += 1
                continue
            ns = ns_of(line.get("timestamp"))
            if ns is not None:
                run.first_ns = ns if run.first_ns is None else min(run.first_ns, ns)
                run.last_ns = ns if run.last_ns is None else max(run.last_ns, ns)
                if isinstance(line.get("uuid"), str):
                    run.when[line["uuid"]] = ns
            for attr, name in (("version", "version"), ("cwd", "cwd"), ("branch", "gitBranch")):
                if not getattr(run, attr) and isinstance(line.get(name), str):
                    setattr(run, attr, line[name])
            kind, msg = line.get("type"), line.get("message")
            if kind == "system" and isinstance(line.get("content"), str):
                _guard(run, line["content"], ns)
            if not isinstance(msg, dict):
                continue
            if kind == "assistant":
                _response(run, f, line, msg, ns, i, seen, main_ids, stats, dropped)
            elif kind == "user":
                _user(run, line, msg, ns, i)
        for i, line in enumerate(f.lines):
            if isinstance(line.get("uuid"), str) and line["uuid"]:
                lines_of.setdefault(line["uuid"], _stream(f, line)[0])
        for run in mine:
            for c in run.calls:
                seen.setdefault(c.key, run.key)
            if run.main:
                main_ids.setdefault(run.session, set()).update(c.msg_id for c in run.calls)
    return list(runs.values()), stats


def _response(run: Run, f: _File, line: dict[str, Any], msg: dict[str, Any], ns: int | None, i: int, seen: dict[str, str],
              main_ids: dict[str, set[str]], stats: Imported, dropped: set[tuple[str, str]]) -> None:
    usage, model = msg.get("usage"), msg.get("model")
    if model == "<synthetic>" or line.get("isApiErrorMessage") is True or not isinstance(usage, dict) or not isinstance(model, str):
        stats.synthetic += 1
        return
    mid = msg.get("id") if isinstance(msg.get("id"), str) else str(line.get("uuid") or i)
    rid = line.get("requestId") if isinstance(line.get("requestId"), str) else ""
    key = f"{mid}\x00{rid}"
    when = ns if ns is not None else (run.last_ns or 0)
    call = next((c for c in reversed(run.calls) if c.key == key), None)
    if call is None:
        if key in seen and seen[key] != run.key:
            if (run.key, key) not in dropped:
                dropped.add((run.key, key))
                stats.copies += 1
            return
        if not run.main and mid in main_ids.get(run.session, ()):
            if (run.key, key) not in dropped:
                dropped.add((run.key, key))
                stats.replays += 1
            return
        call = Call(key, mid, model, usage, when, when, line.get("parentUuid") if isinstance(line.get("parentUuid"), str) else None,
                    msg.get("stop_reason") if isinstance(msg.get("stop_reason"), str) else None)
        run.calls.append(call)
        run.call_line.append(i)
    else:
        call.first_ns, call.last_ns = min(call.first_ns, when), max(call.last_ns, when)
        if _total(usage) >= _total(call.usage):
            call.usage = usage
        if isinstance(msg.get("stop_reason"), str):
            call.stop = msg["stop_reason"]
    for block in msg.get("content") if isinstance(msg.get("content"), list) else []:
        if isinstance(block, dict):
            call.blocks.append((block, when))


def _user(run: Run, line: dict[str, Any], msg: dict[str, Any], ns: int | None, i: int) -> None:
    content = msg.get("content")
    when = ns if ns is not None else (run.last_ns or 0)
    results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(content, list) else []
    if results:
        for b in results:
            tid = b.get("tool_use_id")
            if isinstance(tid, str):
                detail = line.get("toolUseResult")
                run.results[tid] = Result(when, b.get("content"), b.get("is_error") is True, detail)
                _guard(run, _text_of(b.get("content")), when)
                if isinstance(detail, dict) and isinstance(detail.get("agentId"), str) and detail["agentId"]:
                    run.links[detail["agentId"]] = tid
        return
    if line.get("isMeta") is True or line.get("isCompactSummary") is True:
        return
    text = _text_of(content)
    if text.strip():
        run.prompts.append((i, Prompt(str(line.get("uuid") or f"line-{i}"), when, text)))


GUARD = re.compile(r"\[agent-tracer guard: (block|stop) ([a-z_]+) ?([^\]]*)\]")


def _guard(run: Run, text: str, ns: int | None) -> None:
    """Where agent-tracer's guard (the Claude Code hook) refused a call or stopped the session: its refusals carry a marker,
    which Claude Code keeps in the tool's result. A session is stopped once, however many times that is repeated."""
    for action, limit, value in GUARD.findall(text):
        if action == "stop" and any(g[1] == "stop" for g in run.guards):
            continue
        run.guards.append((ns if ns is not None else (run.last_ns or 0), action, limit, value.strip()))


# ---- runs as spans ---------------------------------------------------------------------------------------
def _relate(runs: list[Run]) -> None:
    """Each subagent's parent run (the one whose Agent tool started it, else its session's main conversation), its
    agent type, and every run's trace id."""
    by_link: dict[tuple[str, str], tuple[Run, str]] = {}
    mains: dict[str, Run] = {}
    for r in runs:
        if r.main:
            mains.setdefault(r.session, r)
        for agent, tid in r.links.items():
            by_link.setdefault((r.session, agent), (r, tid))
    counts: dict[str, int] = {}
    for r in runs:
        if r.main:
            n = counts[r.session] = counts.get(r.session, 0) + 1
            r.trace = trace_id(SOURCE, r.session) if n == 1 else trace_id(SOURCE, r.session, r.file)
    for r in runs:
        if r.main:
            r.agent_type = SOURCE
            continue
        link = by_link.get((r.session, r.agent_id))
        if link and link[0] is not r:
            r.parent = link[0]
            block = next((b for c in link[0].calls for b, _ in c.blocks if b.get("type") == "tool_use" and b.get("id") == link[1]), None)
            args = block.get("input") if block else None
            r.agent_type = str(args.get("subagent_type") or "") if isinstance(args, dict) else ""
        else:
            r.parent = mains.get(r.session)
        r.agent_type = r.agent_type or ("sidechain" if "#" in r.key else "subagent")
        r.trace = trace_id(SOURCE, r.session, "agent", r.agent_id) if not r.key.endswith("#sidechain") else trace_id(SOURCE, r.session, "sidechain")


def _depth(r: Run) -> int:
    d, p = 0, r.parent
    while p is not None and d < 64:
        d, p = d + 1, p.parent
    return d


def _masked(masker: Masker | None, text: str, limit: int) -> str:
    return cut(masker.text(text) if masker else text, limit)


def _args(masker: Masker | None, v: Any) -> Any:
    if isinstance(v, str):
        return _masked(masker, v, TEXT_MAX)
    if isinstance(v, list):
        return [_args(masker, x) for x in v]
    if isinstance(v, dict):
        return {(masker.text(k) if masker else k): _args(masker, x) for k, x in v.items()}
    return v


def _hash(v: Any) -> str:
    return json.dumps({"sha256": digest(json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(",", ":")))}, separators=(",", ":"))


def to_traces(runs: list[Run], options: Options, stats: Imported, relate: Any = None) -> list[Trace]:
    (relate or _relate)(runs)
    ordered = sorted(runs, key=lambda r: (_depth(r), r.first_ns or 0, r.key))
    traces = []
    unpriced: set[str] = set()
    kept: list[Run] = []
    for r in ordered:
        if not r.calls and not r.prompts:
            continue
        masker = Masker() if options.content == "masked" else None
        t = _trace(r, options, masker, unpriced, stats)
        traces.append(t)
        kept.append(r)
        stats.runs += 1
        stats.subagents += 0 if r.main else 1
        if masker:
            stats.secrets += masker.count
    for r, t in zip(kept, traces):  # many subagents from one session: known once every run is priced
        children = [c.spans[0] for c in traces if c.spans[0].attrs.get(PARENT_RUN) == t.trace]
        many = waste.subagents([(c.start_ns, c.attrs.get(sc.RUN_COST_USD), c.attrs[sc.INPUT_TOKENS] + c.attrs[sc.OUTPUT_TOKENS]) for c in children])
        found = r.findings + ([many] if many else [])
        if found:
            t.spans[0].attrs[sc.FINDINGS] = waste.as_attr(found)
            t.spans[0].attrs[sc.WASTE_USD] = Double(waste.waste_usd(found))
    stats.unpriced = sorted(unpriced)
    stats.cost = round(add_up(s.attrs[sc.COST_USD] for t in traces for s in t.spans if sc.COST_USD in s.attrs), 8)
    stats.traces = traces
    return traces


def _trace(r: Run, options: Options, masker: Masker | None, unpriced: set[str], stats: Imported) -> Trace:
    t = r.trace
    root_id = span_id(t, "run")
    if options.billing == "unknown" and r.session in options.plan_sessions:
        options = Options(options.content, "plan", options.user, options.plan_sessions)
    user = options.user if options.user is not None else user_of(r.cwd)
    repo = repo_of(r.cwd)
    tags = [x for x in (f"repo:{repo}" if repo else "", f"branch:{r.branch}" if r.branch else "") if x]
    spans: list[Span] = []
    costs: list[float] = []
    known = True
    tokens_in = tokens_out = 0
    tool_calls = 0
    prompts = sorted(r.prompts, key=lambda p: p[0])
    p_at = 0
    prompt: Prompt | None = None
    told: set[str] = set()
    asked: list[waste.Call] = []  # for the waste and loops in it
    used: list[waste.Tool] = []
    for n, (call, line_no) in enumerate(zip(r.calls, r.call_line), start=1):
        while p_at < len(prompts) and prompts[p_at][0] < line_no:
            prompt = prompts[p_at][1]
            p_at += 1
        u = call.usage
        read, write, out = _int(u.get("cache_read_input_tokens")), _int(u.get("cache_creation_input_tokens")), _int(u.get("output_tokens"))
        inp = _int(u.get("input_tokens")) + read + write
        split = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else None
        long = min(_int(split.get("ephemeral_1h_input_tokens")), write) if split else 0
        fast = u.get("speed") == "fast"
        tier = u.get("unpriced_tier")  # a service tier the price table has no rate for (Codex's flex, priority)
        if tier:
            usd, source = None, "unknown"
        else:
            usd, source = cost(Reply(r.provider, call.model, call.msg_id, call.stop, Tokens(inp, out, read, write, 0, long)), call.model,
                               fast=fast, on=utc_date(call.last_ns))
        if usd is None:
            known = False
            unpriced.add(f"{call.model} ({tier} service tier)" if tier else call.model)
        else:
            costs.append(usd)
        tokens_in, tokens_out = tokens_in + inp, tokens_out + out
        start = r.when.get(call.parent_uuid or "", call.first_ns)
        start = min(start, call.first_ns)
        sid = span_id(t, "call", call.key)
        a: dict[str, Any] = {sc.OPERATION: sc.OP_CHAT, sc.PROVIDER: r.provider, sc.REQUEST_MODEL: call.model, sc.RESPONSE_MODEL: call.model}
        if call.msg_id:
            a[sc.RESPONSE_ID] = call.msg_id
        if call.stop:
            a[sc.FINISH_REASONS] = [call.stop]
        a.update({sc.INPUT_TOKENS: inp, sc.OUTPUT_TOKENS: out, sc.CACHE_READ_TOKENS: read, sc.CACHE_WRITE_TOKENS: write})
        if split:
            a[CACHE_WRITE_1H] = long
        elif write:
            a[TTL_ASSUMED] = "5m"
        if fast:
            a[FAST] = True
        if usd is not None:
            a[sc.COST_USD] = Double(usd)
        a[sc.COST_SOURCE] = source
        a[BILLING_ATTR] = options.billing
        a[sc.STEP] = n
        a[sc.RUN_AGENT] = r.agent_type
        if prompt is not None:
            a[PROMPT_ID] = prompt.uuid
            if prompt.uuid not in told and options.content == "masked":
                a[sc.INPUT_MESSAGES] = json.dumps([{"role": "user", "parts": [{"type": "text", "content": _masked(masker, prompt.text, TEXT_MAX)}]}],
                                                  ensure_ascii=False)
            told.add(prompt.uuid)
        if options.content == "masked":
            parts = []
            for b, _ in call.blocks:
                if b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"]:
                    parts.append({"type": "text", "content": _masked(masker, b["text"], TEXT_MAX)})
                elif b.get("type") == "tool_use":
                    parts.append({"type": "tool_call", "id": str(b.get("id") or ""), "name": str(b.get("name") or "")})
            if parts:
                a[sc.OUTPUT_MESSAGES] = json.dumps([{"role": "assistant", "parts": parts}], ensure_ascii=False)
        spans.append(Span(t, sid, root_id, f"chat {call.model}", start, max(call.last_ns, start), a))
        asked.append(waste.Call(n, call.model, start, max(call.last_ns, start), inp + out, read, write, long, usd, utc_date(call.last_ns)))
        for b, at in call.blocks:
            if b.get("type") != "tool_use":
                continue
            tool_calls += 1
            tid = str(b.get("id") or "")
            name = str(b.get("name") or "tool")
            res = r.results.get(tid)
            ta: dict[str, Any] = {sc.OPERATION: sc.OP_EXECUTE_TOOL, sc.TOOL_NAME: name, sc.TOOL_CALL_ID: tid, sc.TOOL_TYPE: "function"}
            args = b.get("input")
            if options.content == "masked":
                kept_args = _args(masker, args)
                ta[sc.TOOL_ARGUMENTS] = json.dumps(kept_args, ensure_ascii=False)
                key = json.dumps(kept_args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            else:
                kept_args = None
                key = ta[sc.TOOL_ARGUMENTS] = _hash(args)
            kept, chars = None, 0
            if res is not None:
                text = _text_of(res.content)
                chars = len(text)
                kept = _masked(masker, text, RESULT_MAX) if options.content == "masked" else _hash(text)
                ta[sc.TOOL_RESULT] = json.dumps(kept, ensure_ascii=False) if options.content == "masked" else kept
                if res.is_error:
                    ta[sc.ERROR_TYPE] = "tool_error"
            used.append(waste.Tool(n, name, key, kept_args, res is not None and res.is_error, kept, chars))
            linked = next((c for c, tool in r.links.items() if tool == tid), None)
            if linked is not None:
                ta[CHILD_RUN] = trace_id(r.source, r.session, "agent", linked)
            ta[sc.RUN_AGENT] = r.agent_type
            end = res.ns if res is not None and res.ns >= at else at
            spans.append(Span(t, span_id(t, "tool", tid or f"{call.key}:{len(spans)}"), sid, f"execute_tool {name}", at, end, ta,
                              error=res is not None and res.is_error))
    guards: list[Span] = []  # first among spans that start at the same time: a refusal comes before the call that answers it
    for at, action, limit, value in r.guards:
        step = sum(1 for c in r.calls if c.first_ns <= at) or 1
        guards.append(Span(t, span_id(t, "guard", str(at), action, limit), root_id, f"guard {limit}", at, at,
                          {sc.GUARD_LIMIT: limit, sc.GUARD_ACTION: action, sc.GUARD_VALUE: value, sc.STEP: step}))
    stats.model_calls += len(r.calls)
    stats.tool_calls += tool_calls
    first = r.first_ns if r.first_ns is not None else 0
    last = r.last_ns if r.last_ns is not None else first
    ra: dict[str, Any] = {sc.OPERATION: sc.OP_INVOKE_AGENT, sc.AGENT_NAME: r.agent_type, sc.RUN_ID: r.session if r.main else r.agent_id}
    if known:
        ra[sc.RUN_COST_USD] = Double(round(add_up(costs), 8))
    stop = next((g for g in r.guards if g[1] == "stop"), None)
    ra.update({sc.COST_KNOWN: known, sc.RUN_STEPS: len(r.calls), sc.RUN_END_REASON: f"stopped: {stop[2]}" if stop else "completed", sc.INPUT_TOKENS: tokens_in,
               sc.OUTPUT_TOKENS: tokens_out, PROMPTS: len(r.prompts)})
    if user:
        ra[sc.USER_ID] = user
    if tags:
        ra[sc.TAGS] = tags
    if r.parent is not None:
        ra[PARENT_RUN] = r.parent.trace
        ra[DEPTH] = _depth(r)
    r.findings = waste.find(asked, used)
    root = Span(t, root_id, "", f"invoke_agent {r.agent_type}", first, last, ra)
    resource = {"service.name": r.source, SOURCE_ATTR: r.source, SOURCE_VERSION: r.version or None, BILLING_ATTR: options.billing,
                SESSION_ID: r.session, PROJECT_DIR: r.cwd or None, REPO: repo or None, BRANCH: r.branch or None,
                SECRETS_MASKED: masker.count if masker else None, CONTENT_ATTR: options.content}
    return Trace(t, resource, [root, *guards, *spans])


def import_texts(files: list[tuple[str, str]], options: Options | None = None) -> Imported:
    """Claude Code transcripts (relative path, text) as runs, ready to write as OTLP JSON Lines."""
    options = options or Options()
    if options.billing not in BILLING:
        raise ValueError(f"billing is one of {', '.join(BILLING)}, not {options.billing!r}")
    if options.content not in CONTENT:
        raise ValueError(f"content is one of {', '.join(CONTENT)}, not {options.content!r}")
    runs, stats = read(files)
    to_traces(runs, options, stats)
    return stats


def write_runs(stats: Imported, out: str | Path) -> list[Path]:
    """One run file per session (its subagents' runs with it), under `out`, named by the session id."""
    from .otlp import lines

    out = Path(out)
    by_session: dict[str, list[Trace]] = {}
    for t in stats.traces:
        by_session.setdefault(str(t.resource.get(SESSION_ID)), []).append(t)
    written = []
    for session, traces in by_session.items():
        project = re.sub(r"[^A-Za-z0-9._-]", "-", str(traces[0].resource.get(PROJECT_DIR) or "unknown").strip("/\\")) or "unknown"
        path = out / project / f"{re.sub(r'[^A-Za-z0-9._-]', '-', session)}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(line + "\n" for line in lines(traces)), encoding="utf-8")
        written.append(path)
    return written
