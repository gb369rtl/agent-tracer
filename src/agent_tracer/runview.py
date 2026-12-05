"""One run, read back from its OTLP JSON Lines file, step by step: what the CLI and the timeline page show.

The view is built only from exported spans, never from in-process state, so it
shows exactly what a backend received and works on a run recorded anywhere.
"""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import semconv as sc
from .runfiles import Folder, SpanData
from .sums import add_up

MODEL_OPS = (sc.OP_CHAT, sc.OP_GENERATE_CONTENT)
SHARED_LIMITS = ("customer", "user", "day", "month")  # the guard's names for a shared budget's limits
STATUSES = ("completed", "stopped", "error", "running", "unfinished")
STALE_AFTER = 300.0  # seconds with no new span before a run with no end is called unfinished rather than running

__all__ = ["STATUSES", "Folder", "RunNotFound", "RunSummary", "RunView", "SpanData", "Step", "build", "read_spans", "runs_in", "stop_point",
           "summaries", "view_of"]


@dataclass
class Step:
    row: int
    step: int  # the model-call number this row belongs to
    kind: str  # model | tool | guard
    name: str
    start_ms: float
    ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    reasoning: int = 0
    cost: float | None = None
    total: float | None = None  # cumulative cost after this row
    reserved: float | None = None
    cost_source: str = ""
    unexplained_tokens: int = 0  # in the provider's total but in no usage field
    unexplained_max: float | None = None  # what they would cost at the output price
    error: str = ""
    guard_limit: str = ""
    guard_action: str = ""
    guard_value: str = ""
    guard_key: str = ""  # a shared limit's customer or user
    guard_limit_usd: float | None = None  # a shared limit's dollars
    guard_period: str = ""  # a shared limit's day or month
    call_id: str = ""
    fingerprint: str = ""
    diff: Any = None
    content: dict[str, Any] = field(default_factory=dict)
    span_id: str = ""


@dataclass
class Repeat:
    """Consecutive calls of one tool with the same arguments (and result, when captured)."""

    tool: str
    count: int
    first_step: int
    last_step: int
    rows: list[int]
    same_result: bool | None  # None when results were not captured
    cost: float  # what the model calls in between cost


@dataclass
class RunView:
    trace_id: str
    run_id: str
    agent: str
    service: str
    finished: bool
    end_reason: str
    duration_ms: float
    cost: float | None
    cost_known: bool
    budget_usd: float | None
    budget_steps: int | None
    steps: int
    models: list[str]
    rows: list[Step]
    repeats: list[Repeat]
    verdict: str
    compared: str = ""
    started_ns: int = 0  # wall clock, for the live view's "now" pen
    status: str = ""  # as the runs index words it: one of STATUSES
    stop: str = ""  # why it ended, in a few words
    stand_in: bool = False  # recorded with a scripted stand-in model
    unexplained_tokens: int = 0  # tokens the providers counted but did not itemise, over the run
    unexplained_max: float = 0.0  # what those could have cost at the output price: the cost may be low by up to this
    user: str = ""  # who the run was for
    customer: str = ""
    tags: list[str] = field(default_factory=list)
    source: str = ""  # a coding agent's session imported into runs: claude-code, codex
    billing: str = ""  # who paid, for an imported session: plan, api, local or unknown
    parent: str = ""  # the trace id of the run that started this one (a subagent's session)
    children: list[dict[str, Any]] = field(default_factory=list)  # the runs this one started: trace_id, run_id, agent, cost
    ttl_assumed: int = 0  # model calls whose cache writes were not split by lifetime, priced at the 5-minute rate
    findings: list[dict[str, Any]] = field(default_factory=list)  # waste and loops: kind, text, tokens, usd, steps
    waste_usd: float = 0.0

    def to_json(self) -> str:
        return json.dumps(asdict(self), default=str)


class RunNotFound(LookupError, ValueError):
    """No such run (or no runs at all) in the file or folder."""


# ---- reading --------------------------------------------------------------
def read_spans(path: str | Path) -> tuple[list[SpanData], dict[str, str]]:
    """Every span in the file (or in every .jsonl file under a folder), de-duplicated by span id."""
    folder = Folder(path)
    folder.refresh()
    return sorted(folder.spans.values(), key=lambda s: s.start_ns), {t: folder.service(t) for t in folder.resources}


@dataclass
class RunSummary:
    """One run as the runs index lists it."""

    trace_id: str
    run_id: str
    agent: str
    service: str
    status: str  # one of STATUSES
    end_reason: str  # as the run recorded it: "completed", "stopped: usd", "error: KeyError"
    stop: str  # why it ended, in a few words: "dollar limit $0.60", "loop: search ×4", "LLMError in claude-opus-5-5"
    start_ns: int
    last_ns: int  # when the latest span ended (the run's own end, once it has one)
    duration_ms: float
    spans: int
    model_calls: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    cost: float | None
    budget_usd: float | None
    budget_steps: int | None
    models: list[str]
    downgraded_to: str
    stand_in: bool  # recorded with a scripted stand-in model, not a real one
    user: str = ""  # enduser.id
    customer: str = ""  # agent_tracer.customer.id
    tags: list[str] = field(default_factory=list)
    day: str = ""  # the UTC day the run started on, YYYY-MM-DD
    unexplained_tokens: int = 0  # tokens the providers counted but did not itemise: the cost may be low
    unexplained_max: float = 0.0  # what those could have cost at the output price
    source: str = ""  # a coding agent's session imported into runs: claude-code, codex
    billing: str = ""  # who paid, for an imported session: plan, api, local or unknown
    parent: str = ""  # the trace id of the run that started this one (a subagent's session)
    depth: int = 0  # how many runs up its parent chain goes
    waste_usd: float = 0.0  # what the waste and loops found in it cost, where priced (an imported coding agent's session)

    def matches(self, query: str) -> bool:
        """Every word must match. `customer:X`, `user:X`, `tag:X`, `day:YYYY-MM-DD`, `status:X`, `repo:X` and `branch:X` match
        that field exactly (the last two are the `repo:` and `branch:` tags of an imported coding-agent session); any other
        word must appear somewhere in the run id, agent, model, reason, user, customer, tags or day."""
        hay = " ".join([self.run_id, self.trace_id, self.agent, self.service, self.status, self.stop, *self.models, self.user, self.customer,
                        *self.tags, self.day]).lower()
        def tagged(name: str) -> str:
            return next((t[len(name) + 1:] for t in self.tags if t.startswith(f"{name}:")), "")

        fields = {"customer": [self.customer], "user": [self.user], "tag": self.tags, "day": [self.day], "status": [self.status],
                  "repo": [tagged("repo")], "branch": [tagged("branch")]}
        for word in query.strip().lower().split():
            name, sep, value = word.partition(":")
            if sep and name in fields:
                if value not in (v.lower() for v in fields[name]):
                    return False
            elif word not in hay:
                return False
        return True


def _root(spans: list[SpanData]) -> SpanData | None:
    return next((s for s in spans if s.attrs.get(sc.OPERATION) == sc.OP_INVOKE_AGENT), None)


def _plain(model: str) -> str:
    return model.rsplit(":", 1)[-1]


def utc_day(ns: int) -> str:
    """The UTC calendar day of a time in nanoseconds since the epoch, as YYYY-MM-DD."""
    return datetime.fromtimestamp(ns / 1e9, UTC).strftime("%Y-%m-%d")


def _labels(spans: list[SpanData], root: SpanData | None) -> tuple[str, str, list[str]]:
    """Who the run was for: from its own span, else from the first span that carries it (a run still being written)."""
    for s in ([root] if root else []) + spans:
        a = s.attrs
        if sc.USER_ID in a or sc.CUSTOMER_ID in a or sc.TAGS in a:
            tags = a.get(sc.TAGS) or []
            return str(a.get(sc.USER_ID) or ""), str(a.get(sc.CUSTOMER_ID) or ""), [str(t) for t in (tags if isinstance(tags, list) else [tags])]
    return "", "", []


def summarize(spans: list[SpanData], service: str = "", resource: dict[str, Any] | None = None, *, now_ns: int | None = None,
              stale_after: float = STALE_AFTER) -> RunSummary:
    """The index row for one trace's spans (in start order)."""
    root = _root(spans)
    ra = root.attrs if root else {}
    calls = [s for s in spans if s.attrs.get(sc.OPERATION) in MODEL_OPS]
    tools = [s for s in spans if s.attrs.get(sc.OPERATION) == sc.OP_EXECUTE_TOOL]
    guards = [s for s in spans if s.attrs.get(sc.GUARD_LIMIT)]
    models: list[str] = []
    for s in calls:
        m = s.attrs.get(sc.REQUEST_MODEL, s.name)
        if not models or models[-1] != m:
            models.append(m)
    costs = [s.attrs.get(sc.COST_USD) for s in calls if not s.error]
    cost = ra.get(sc.RUN_COST_USD) if root else (None if any(c is None for c in costs) else round(add_up(costs), 8))
    start = root.start_ns if root else spans[0].start_ns
    last = root.end_ns if root else max(s.end_ns for s in spans)
    reason = ra.get(sc.RUN_END_REASON, "") if root else "running or interrupted"
    if root is None:
        now = time.time_ns() if now_ns is None else now_ns
        status = "running" if (now - last) / 1e9 <= stale_after else "unfinished"
    elif reason.startswith("stopped"):
        status = "stopped"
    elif reason.startswith("error") or (not reason and root.error):
        status = "error"
    else:
        status = "completed"
    downgrade = next((g for g in guards if str(g.attrs.get(sc.GUARD_ACTION, "")).startswith("downgrade to ")), None)
    run_id = ra.get(sc.RUN_ID) or next((s.attrs[sc.RUN_ID] for s in spans if s.attrs.get(sc.RUN_ID)), "")
    first = calls[0].attrs if calls else {}  # until the run's own span arrives, its model calls carry its agent and budget
    user, customer, tags = _labels(spans, root)
    summary = RunSummary(
        trace_id=spans[0].trace_id, run_id=str(run_id), agent=str(ra.get(sc.AGENT_NAME) or first.get(sc.RUN_AGENT, "")), service=service, status=status,
        end_reason=reason or ("error" if status == "error" else "completed"), stop="", start_ns=start, last_ns=last,
        duration_ms=(last - start) / 1e6, spans=len(spans), model_calls=int(ra.get(sc.RUN_STEPS, len(calls))), tool_calls=len(tools),
        input_tokens=int(ra.get(sc.INPUT_TOKENS, sum(s.attrs.get(sc.INPUT_TOKENS, 0) for s in calls))),
        output_tokens=int(ra.get(sc.OUTPUT_TOKENS, sum(s.attrs.get(sc.OUTPUT_TOKENS, 0) for s in calls))),
        cost=cost, budget_usd=ra.get(sc.BUDGET_USD, first.get(sc.BUDGET_USD)), budget_steps=ra.get(sc.BUDGET_STEPS, first.get(sc.BUDGET_STEPS)),
        models=models,
        downgraded_to=_plain(str(downgrade.attrs[sc.GUARD_ACTION]).removeprefix("downgrade to ")) if downgrade else "",
        stand_in=bool((resource or {}).get(sc.STAND_IN)) or any(s.attrs.get(sc.PROVIDER) == "scripted" for s in calls),
        user=user, customer=customer, tags=tags, day=utc_day(start),
        unexplained_tokens=sum(int(s.attrs.get(sc.UNEXPLAINED_TOKENS, 0)) for s in calls),
        unexplained_max=round(add_up(float(s.attrs.get(sc.UNEXPLAINED_MAX_USD, 0.0)) for s in calls), 8),
        source=str((resource or {}).get(sc.SOURCE) or ""),
        billing=str((resource or {}).get(sc.BILLING) or ("local" if calls and all(s.attrs.get(sc.COST_SOURCE) == "local" for s in calls) else "")),
        parent=str(ra.get(sc.PARENT_RUN) or ""), depth=int(ra.get(sc.DEPTH) or 0), waste_usd=float(ra.get(sc.WASTE_USD) or 0.0),
    )
    summary.stop = _stop_words(summary, spans, guards)
    return summary


def _stop_words(r: RunSummary, spans: list[SpanData], guards: list[SpanData]) -> str:
    if r.status == "stopped":
        stop = next((g for g in reversed(guards) if g.attrs.get(sc.GUARD_ACTION) == "stop"), None)
        limit = str(stop.attrs[sc.GUARD_LIMIT]) if stop else r.end_reason.split(":", 1)[-1].strip()
        value = str(stop.attrs.get(sc.GUARD_VALUE, "")) if stop else ""
        if limit == "usd":
            return "dollar limit: the model has no price" if value == "unknown" else (
                f"dollar limit ${r.budget_usd:.2f}" if r.budget_usd is not None else "dollar limit")
        if limit in SHARED_LIMITS:
            a = stop.attrs if stop else {}
            if value == "unknown" or sc.GUARD_LIMIT_USD not in a:
                return "shared limit: the model has no price" if value == "unknown" else "shared limit"
            per = "a day" if len(str(a.get(sc.GUARD_PERIOD, ""))) == 10 else "a month"
            usd = float(a[sc.GUARD_LIMIT_USD])
            return f"{limit} {a.get(sc.GUARD_KEY)}: ${usd:.2f} {per}" if limit in ("customer", "user") else f"shared limit ${usd:.2f} {per}"
        if limit == "repeated_calls":
            return f"loop: {value.replace(' x', ' ×')}" if value else "loop"
        if limit == "steps":
            return f"step limit {r.budget_steps or value}".strip()
        if limit == "seconds":
            return f"time limit, {value} s" if value else "time limit"
        if limit == "tokens":
            return "token limit"
        return f"{limit} limit"
    if r.status == "error":
        kind = r.end_reason.split(":", 1)[-1].strip() if ":" in r.end_reason else "error"
        failed = next((s for s in reversed(spans) if s.error and s.attrs.get(sc.OPERATION) != sc.OP_INVOKE_AGENT), None)
        if failed is None:
            return kind
        where = failed.attrs.get(sc.REQUEST_MODEL) or failed.attrs.get(sc.TOOL_NAME) or failed.name
        return f"{kind} in {where}"
    if r.status == "unfinished":
        return "no end recorded"
    return ""


def summaries(folder: Folder, *, now_ns: int | None = None, stale_after: float = STALE_AFTER) -> list[RunSummary]:
    """Every run in the folder, oldest first."""
    with folder.lock:
        out = [summarize(spans, folder.service(trace), folder.resources.get(trace), now_ns=now_ns, stale_after=stale_after)
               for trace, spans in folder.traces().items()]
    return sorted(out, key=lambda r: r.start_ns)


def runs_in(path: str | Path) -> list[dict[str, Any]]:
    """Every run in a run file or folder, oldest first, as plain dicts."""
    folder = Folder(path)
    folder.refresh()
    return [asdict(r) for r in summaries(folder)]


# ---- building the view ----------------------------------------------------
def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _content(attrs: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    keys = (sc.INPUT_MESSAGES, sc.OUTPUT_MESSAGES, sc.SYSTEM_INSTRUCTIONS, sc.TOOL_DEFINITIONS, sc.TOOL_ARGUMENTS, sc.TOOL_RESULT)
    found = {k: _json(attrs[k]) for k in keys if k in attrs}
    for e in events:  # event_only capture
        found.update({k: _json(v) for k, v in e["attrs"].items() if k in keys and k not in found})
    return found


def _money(x: float | None) -> str:
    return "unknown" if x is None else f"${x:,.2f}" if x >= 1 else f"${x:.4f}"


def build(path: str | Path, run: str | None = None) -> RunView:
    """The run whose run id or trace id starts with `run`, or the last run in the file (or folder)."""
    folder = Folder(path)
    folder.refresh()
    return view_of(folder, run, where=str(path))


def view_of(folder: Folder, run: str | None = None, *, trace: str | None = None, where: str = "", now_ns: int | None = None,
            stale_after: float = STALE_AFTER) -> RunView:
    """One run of an already-read folder: the one with this exact `trace` id, else the one whose run id or trace id
    starts with `run`, else the last one."""
    with folder.lock:
        traces = folder.traces()
        runs = summaries(folder, now_ns=now_ns, stale_after=stale_after)
        where = where or str(folder.path)
        if not runs:
            raise RunNotFound(f"no spans in {where}")
        if trace is not None:
            chosen = next((r for r in runs if r.trace_id == trace), None)
            if chosen is None:
                raise RunNotFound(f"no run with trace id {trace[:32]!r} in {where}")
        elif run:
            match = [r for r in runs if r.run_id.startswith(run) or r.trace_id.startswith(run)]
            if not match:
                raise RunNotFound(f"no run {run!r} in {where}")
            chosen = match[-1]
        else:
            chosen = runs[-1]
        return _view(traces[chosen.trace_id], chosen, runs, now_ns)


def _view(mine: list[SpanData], chosen: RunSummary, runs: list[RunSummary], now_ns: int | None = None) -> RunView:
    root = _root(mine)
    t0 = root.start_ns if root else mine[0].start_ns
    t_end = root.end_ns if root else max(s.end_ns for s in mine)

    rows: list[Step] = []
    step, total, known, models = 0, 0.0, True, []
    for s in mine:
        if s is root:
            continue
        a = s.attrs
        op = a.get(sc.OPERATION)
        base = dict(row=len(rows), start_ms=(s.start_ns - t0) / 1e6, ms=(s.end_ns - s.start_ns) / 1e6, span_id=s.span_id,
                    error=a.get(sc.ERROR_TYPE, "") if s.error or sc.ERROR_TYPE in a else "", content=_content(a, s.events))
        if op in MODEL_OPS:
            step = int(a.get(sc.STEP, step + 1))
            model = a.get(sc.REQUEST_MODEL, s.name)
            if not models or models[-1] != model:
                models.append(model)
            usd = a.get(sc.COST_USD)
            if usd is None and not s.error:
                known = False
            elif usd is not None:
                total += usd
            rows.append(Step(step=step, kind="model", name=model, input_tokens=a.get(sc.INPUT_TOKENS, 0), output_tokens=a.get(sc.OUTPUT_TOKENS, 0),
                             cache_read=a.get(sc.CACHE_READ_TOKENS, 0), cache_write=a.get(sc.CACHE_WRITE_TOKENS, 0),
                             reasoning=a.get(sc.REASONING_TOKENS, 0), cost=usd, total=total if known else None,
                             reserved=a.get(sc.RESERVED_USD), cost_source=a.get(sc.COST_SOURCE, ""),
                             unexplained_tokens=int(a.get(sc.UNEXPLAINED_TOKENS, 0)), unexplained_max=a.get(sc.UNEXPLAINED_MAX_USD),
                             diff=_json(a.get(sc.STATE_DIFF)), **base))
        elif op == sc.OP_EXECUTE_TOOL:
            args, result = base["content"].get(sc.TOOL_ARGUMENTS), base["content"].get(sc.TOOL_RESULT)
            fp = a.get(sc.TOOL_NAME, "") + (json.dumps(args, sort_keys=True) if args is not None else "")
            rows.append(Step(step=step, kind="tool", name=a.get(sc.TOOL_NAME, s.name), call_id=a.get(sc.TOOL_CALL_ID, ""),
                             total=total if known else None, fingerprint=fp + "|" + (json.dumps(result, sort_keys=True) if result is not None else "?"),
                             **base))
        elif a.get(sc.GUARD_LIMIT):
            rows.append(Step(step=step, kind="guard", name=a[sc.GUARD_LIMIT], guard_limit=a[sc.GUARD_LIMIT], guard_action=a.get(sc.GUARD_ACTION, ""),
                             guard_value=a.get(sc.GUARD_VALUE, ""), guard_key=a.get(sc.GUARD_KEY, ""), guard_limit_usd=a.get(sc.GUARD_LIMIT_USD),
                             guard_period=a.get(sc.GUARD_PERIOD, ""), total=total if known else None, **base))

    ra = root.attrs if root else {}
    view = RunView(
        trace_id=chosen.trace_id, run_id=chosen.run_id, agent=chosen.agent or "agent", service=chosen.service,
        finished=root is not None, end_reason=ra.get(sc.RUN_END_REASON, "running or interrupted"),
        duration_ms=(t_end - t0) / 1e6, cost=ra.get(sc.RUN_COST_USD, total if known else None) if root else (total if known else None),
        cost_known=bool(ra.get(sc.COST_KNOWN, known)), budget_usd=chosen.budget_usd, budget_steps=chosen.budget_steps,
        steps=ra.get(sc.RUN_STEPS, step), models=models, rows=rows, repeats=find_repeats(rows), verdict="", started_ns=t0,
        status=chosen.status, stop=chosen.stop, stand_in=chosen.stand_in, user=chosen.user, customer=chosen.customer, tags=chosen.tags,
        unexplained_tokens=chosen.unexplained_tokens, unexplained_max=chosen.unexplained_max,
        source=chosen.source, billing=chosen.billing, parent=chosen.parent,
        children=[{"trace_id": r.trace_id, "run_id": r.run_id, "agent": r.agent, "cost": r.cost} for r in runs if r.parent and r.parent == chosen.trace_id],
        ttl_assumed=sum(1 for s in mine if s.attrs.get(sc.OPERATION) in MODEL_OPS and s.attrs.get(sc.TTL_ASSUMED)),
        findings=_findings(ra.get(sc.FINDINGS)), waste_usd=chosen.waste_usd,
    )
    quiet = ((time.time_ns() if now_ns is None else now_ns) - chosen.last_ns) / 1e9
    view.verdict = verdict(view, quiet)
    same_agent = [r.cost for r in runs if r.agent == view.agent and r.cost is not None and r.trace_id != view.trace_id]
    if len(same_agent) >= 3 and view.cost:
        median = statistics.median(same_agent)
        if median > 0:
            view.compared = f"{view.cost / median:.1f}x the median of this agent's other {len(same_agent)} runs."
    return view


def _findings(value: Any) -> list[dict[str, Any]]:
    found = _json(value) if value else []
    return [f for f in found if isinstance(f, dict)] if isinstance(found, list) else []


def find_repeats(rows: list[Step], at_least: int = 3) -> list[Repeat]:
    """Runs of the same tool call, with only model calls (and guard blocks) in between."""
    out: list[Repeat] = []
    current: list[Step] = []
    between = 0.0  # model calls between the first and the last repeat
    pending = 0.0  # model calls since the last repeat, counted only if another repeat follows

    def close() -> None:
        nonlocal current, between
        if len(current) >= at_least:
            results = {r.fingerprint.rsplit("|", 1)[1] for r in current}
            out.append(Repeat(current[0].name, len(current), current[0].step, current[-1].step, [r.row for r in current],
                              None if results == {"?"} else len(results) == 1, round(between, 8)))
        current, between = [], 0.0

    for r in rows:
        if r.kind == "tool":
            key = r.fingerprint.rsplit("|", 1)[0]
            if current and current[0].fingerprint.rsplit("|", 1)[0] != key:
                close()
            if current:
                between += pending
            pending = 0.0
            current.append(r)
        elif r.kind == "model":
            pending += r.cost or 0.0
        elif r.kind == "guard" and r.guard_action != "block":
            close()
    close()
    return out


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min"
    hours = minutes // 60
    return f"{hours} h {minutes % 60} min" if hours < 48 else f"{hours // 24} days"


SOURCES = {"claude-code": "Claude Code", "codex": "Codex"}
WASTE_KINDS = {"retry_storm": "a retry storm", "loop": "a loop", "repeated_reads": "repeated reads", "idle_cache": "idle cache expiry",
               "subagents": "many subagents"}
HOOK_LIMITS = {"usd": "dollar limit", "tokens": "token limit", "steps": "limit on model calls"}  # the guard as a coding agent's hook
BILLED = {  # how the dollars of an imported session are to be read, by who paid
    "plan": "; plan-billed, so that is the API-equivalent price, not a charge on the plan.",
    "api": "; billed to an API key.",
    "local": "; a local model, no API cost.",
    "unknown": "; which credential paid (a plan or an API key) was not recorded.",
}


def verdict(v: RunView, quiet: float = 0.0) -> str:
    """The run in one plain sentence: how it ended, and why. `quiet` is how long ago its latest span ended, in seconds."""
    last_guard = next((r for r in reversed(v.rows) if r.kind == "guard" and r.guard_action == "stop"), None)
    downgrade = next((r for r in v.rows if r.kind == "guard" and r.guard_action.startswith("downgrade")), None)
    reason = v.end_reason
    if not v.finished and v.status == "unfinished":
        text = (f"No end was recorded, and nothing new has been written for {_ago(quiet)}: the process most likely stopped "
                f"before the run ended. {len(v.rows)} steps were recorded.")
    elif not v.finished:
        text = f"Still running, or the process stopped before the run ended: {len(v.rows)} steps recorded so far."
    elif reason == "completed" and v.source:
        text = f"{SOURCES.get(v.source, v.source)} {'subagent (' + v.agent + ')' if v.parent else 'session'}: {v.steps} model calls"
        text += f" for {_money(v.cost)} at API list prices" if v.cost is not None else ""
        text += BILLED.get(v.billing, BILLED["unknown"])
    elif reason == "completed" and v.billing == "local":
        text = f"Completed in {v.steps} model calls on a local model, no API cost."
    elif reason == "completed":
        share = f" ({v.cost / v.budget_usd:.0%} of the ${v.budget_usd:.2f} budget)" if v.budget_usd and v.cost is not None else ""
        text = f"Completed in {v.steps} model calls for {_money(v.cost)}{share}."
    elif reason.startswith("stopped") and last_guard is not None and v.source:
        limit, value = last_guard.guard_limit, last_guard.guard_value
        if limit == "repeated_calls":
            text = (f"Stopped by the guard after model call {last_guard.step}: {value.split(' x')[0]} kept getting the same result for the same "
                    "arguments, was refused once, and was asked for again.")
        else:
            text = f"Stopped by the guard after model call {last_guard.step}: the session reached its {HOOK_LIMITS.get(limit, limit + ' limit')} ({value})."
        text += f" {v.steps} model calls for {_money(v.cost)} at API list prices" if v.cost is not None else f" {v.steps} model calls"
        text += BILLED.get(v.billing, BILLED["unknown"])
    elif reason.startswith("stopped") and last_guard is not None:
        limit, value = last_guard.guard_limit, last_guard.guard_value
        after = f"after model call {last_guard.step}"
        if limit == "usd" and value == "unknown":
            text = f"Stopped by the guard {after}: the model has no price, so a dollar limit cannot be enforced."
        elif limit == "usd":
            text = (f"Stopped by the guard {after}: the next call could have brought the total to ${float(value):.4f}, "
                    f"over the ${v.budget_usd:.2f} limit. Spent {_money(v.cost)}.")
        elif limit in SHARED_LIMITS and value == "unknown":
            text = f"Stopped by the guard {after}: the model has no price, so the shared dollar limits cannot be enforced."
        elif limit in SHARED_LIMITS and last_guard.guard_limit_usd is not None:
            who = {"customer": f"customer {last_guard.guard_key}", "user": f"user {last_guard.guard_key}"}.get(limit, "everything on this budget")
            text = (f"Stopped by the guard {after}: the next call could have brought {who} to ${float(value):.4f} for {last_guard.guard_period}, "
                    f"over its shared limit of ${last_guard.guard_limit_usd:.2f} (spent and held across every run and process). "
                    f"This run spent {_money(v.cost)}.")
        elif limit == "repeated_calls":
            text = f"Stopped by the guard {after}: {value.split(' x')[0]} kept getting the same result for the same arguments, was blocked once, and was called again."
        elif limit == "steps":
            text = f"Stopped by the guard at the step limit of {value}."
        elif limit == "tokens":
            text = f"Stopped by the guard {after}: the next call could have crossed the token limit ({value} used)."
        else:
            text = f"Stopped by the guard {after}: the {limit} limit was reached ({value})."
    elif reason.startswith("error"):
        failed = next((r for r in reversed(v.rows) if r.error), None)
        where = f" in {failed.name} at model call {failed.step}" if failed else ""
        text = f"Ended with an error ({reason.split(': ', 1)[-1]}){where}."
    else:
        text = f"Ended: {reason}."
    if v.source and v.children:
        spent = [c["cost"] for c in v.children]
        n = len(v.children)
        more = _money(add_up(spent)) if all(c is not None for c in spent) else "an amount not all priced"
        text += f" {n} subagent{'s' if n != 1 else ''} spent {more} more, in {'its' if n == 1 else 'their'} own run{'s' if n != 1 else ''}."
    if v.findings:
        n, kinds = len(v.findings), []
        for f in v.findings:
            word = WASTE_KINDS.get(str(f.get("kind")), str(f.get("kind")))
            if word not in kinds:
                kinds.append(word)
        text += (f" {n} waste pattern{'s' if n != 1 else ''} found" + (f", about {_money(v.waste_usd)}" if v.waste_usd else "")
                 + f": {', '.join(kinds)}.")
    if v.ttl_assumed and v.cost is not None:
        text += (f" {v.ttl_assumed} model call{'s' if v.ttl_assumed != 1 else ''} wrote to the cache without saying for how long; "
                 "priced at the 5-minute rate, the cost may be low.")
    if downgrade is not None:
        text += f" Moved to {downgrade.guard_action.removeprefix('downgrade to ').split(':')[-1]} after model call {downgrade.step}."
    if v.unexplained_tokens:
        calls = [r for r in v.rows if r.kind == "model" and r.unexplained_tokens]
        upto = f"; at the output price they would add up to {_money(v.unexplained_max)}" if v.unexplained_max else \
            "; the provider reported this cost itself, so it includes them" if all(r.cost_source == "provider_reported" for r in calls) else ""
        text += (f" Cost may be low: the provider's totals hold {v.unexplained_tokens:,} tokens that none of its usage fields explain, "
                 f"on {len(calls)} of {sum(r.kind == 'model' for r in v.rows)} model calls, and they are not priced{upto}.")
    if not v.cost_known:
        unpriced = sorted({r.name for r in v.rows if r.kind == "model" and r.cost is None})
        text += f" Cost unknown: {', '.join(unpriced)} {'is' if len(unpriced) == 1 else 'are'} not in the price table."
    return text


def stop_point(v: RunView, limit_usd: float) -> Step | None:
    """The model call a lower dollar limit would have refused: the first whose spent-plus-reserved crosses it."""
    spent = 0.0
    for r in v.rows:
        if r.kind != "model" or r.cost is None:
            continue
        reserved = r.reserved if r.reserved is not None else r.cost
        if spent + reserved > limit_usd:
            return r
        spent += r.cost
    return None
