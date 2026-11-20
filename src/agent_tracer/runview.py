"""One run, read back from its OTLP JSON Lines file, step by step: what the CLI and the timeline page show.

The view is built only from exported spans, never from in-process state, so it
shows exactly what a backend received and works on a run recorded anywhere.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import semconv as sc
from .export import read_run_file

MODEL_OPS = (sc.OP_CHAT, sc.OP_GENERATE_CONTENT)


@dataclass
class SpanData:
    trace_id: str
    span_id: str
    parent_id: str
    name: str
    start_ns: int
    end_ns: int
    attrs: dict[str, Any]
    events: list[dict[str, Any]]
    error: bool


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
    error: str = ""
    guard_limit: str = ""
    guard_action: str = ""
    guard_value: str = ""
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

    def to_json(self) -> str:
        return json.dumps(asdict(self), default=str)


# ---- reading --------------------------------------------------------------
def _value(v: Any) -> Any:
    kind = v.WhichOneof("value")
    if kind is None:
        return None
    if kind == "array_value":
        return [_value(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _value(kv.value) for kv in v.kvlist_value.values}
    return getattr(v, kind)


def read_spans(path: str | Path) -> tuple[list[SpanData], dict[str, str]]:
    """Every span in the file (or in every .jsonl file of a directory), de-duplicated by span id."""
    path = Path(path)
    files = sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    spans: dict[str, SpanData] = {}
    services: dict[str, str] = {}
    for f in files:
        for request in read_run_file(f):
            for rs in request.resource_spans:
                service = next((_value(kv.value) for kv in rs.resource.attributes if kv.key == "service.name"), "")
                for ss in rs.scope_spans:
                    for s in ss.spans:
                        sid = s.span_id.hex()
                        spans[sid] = SpanData(
                            s.trace_id.hex(), sid, s.parent_span_id.hex(), s.name, s.start_time_unix_nano, s.end_time_unix_nano,
                            {kv.key: _value(kv.value) for kv in s.attributes},
                            [{"name": e.name, "attrs": {kv.key: _value(kv.value) for kv in e.attributes}} for e in s.events],
                            s.status.code == 2,
                        )
                        services[s.trace_id.hex()] = service
    return sorted(spans.values(), key=lambda s: s.start_ns), services


def runs_in(path: str | Path) -> list[dict[str, Any]]:
    spans, _ = read_spans(path)
    out: dict[str, dict[str, Any]] = {}
    for s in spans:
        r = out.setdefault(s.trace_id, {"trace_id": s.trace_id, "run_id": "", "agent": "", "start_ns": s.start_ns, "spans": 0,
                                          "end_reason": "running or interrupted", "cost": None})
        r["spans"] += 1
        if s.attrs.get(sc.OPERATION) == sc.OP_INVOKE_AGENT:
            r.update(run_id=s.attrs.get(sc.RUN_ID, ""), agent=s.attrs.get(sc.AGENT_NAME, ""), end_reason=s.attrs.get(sc.RUN_END_REASON, ""),
                     cost=s.attrs.get(sc.RUN_COST_USD))
        elif not r["run_id"] and s.attrs.get(sc.RUN_ID):
            r["run_id"] = s.attrs[sc.RUN_ID]
    return sorted(out.values(), key=lambda r: r["start_ns"])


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
    """The run whose run id or trace id starts with `run`, or the last run in the file."""
    spans, services = read_spans(path)
    runs = runs_in(path)
    if not runs:
        raise ValueError(f"no spans in {path}")
    if run:
        match = [r for r in runs if r["run_id"].startswith(run) or r["trace_id"].startswith(run)]
        if not match:
            raise ValueError(f"no run {run!r} in {path}")
        chosen = match[-1]
    else:
        chosen = runs[-1]
    mine = [s for s in spans if s.trace_id == chosen["trace_id"]]
    root = next((s for s in mine if s.attrs.get(sc.OPERATION) == sc.OP_INVOKE_AGENT), None)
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
                             diff=_json(a.get(sc.STATE_DIFF)), **base))
        elif op == sc.OP_EXECUTE_TOOL:
            args, result = base["content"].get(sc.TOOL_ARGUMENTS), base["content"].get(sc.TOOL_RESULT)
            fp = a.get(sc.TOOL_NAME, "") + (json.dumps(args, sort_keys=True) if args is not None else "")
            rows.append(Step(step=step, kind="tool", name=a.get(sc.TOOL_NAME, s.name), call_id=a.get(sc.TOOL_CALL_ID, ""),
                             total=total if known else None, fingerprint=fp + "|" + (json.dumps(result, sort_keys=True) if result is not None else "?"),
                             **base))
        elif a.get(sc.GUARD_LIMIT):
            rows.append(Step(step=step, kind="guard", name=a[sc.GUARD_LIMIT], guard_limit=a[sc.GUARD_LIMIT], guard_action=a.get(sc.GUARD_ACTION, ""),
                             guard_value=a.get(sc.GUARD_VALUE, ""), total=total if known else None, **base))

    ra = root.attrs if root else {}
    view = RunView(
        trace_id=chosen["trace_id"], run_id=chosen["run_id"], agent=chosen["agent"] or "agent", service=services.get(chosen["trace_id"], ""),
        finished=root is not None, end_reason=ra.get(sc.RUN_END_REASON, "running or interrupted"),
        duration_ms=(t_end - t0) / 1e6, cost=ra.get(sc.RUN_COST_USD, total if known else None) if root else (total if known else None),
        cost_known=bool(ra.get(sc.COST_KNOWN, known)), budget_usd=ra.get(sc.BUDGET_USD), budget_steps=ra.get(sc.BUDGET_STEPS),
        steps=ra.get(sc.RUN_STEPS, step), models=models, rows=rows, repeats=find_repeats(rows), verdict="", started_ns=t0,
    )
    view.verdict = verdict(view)
    same_agent = [r["cost"] for r in runs if r["agent"] == view.agent and r["cost"] is not None and r["trace_id"] != view.trace_id]
    if len(same_agent) >= 3 and view.cost:
        median = statistics.median(same_agent)
        if median > 0:
            view.compared = f"{view.cost / median:.1f}x the median of this agent's other {len(same_agent)} runs in the file."
    return view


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


def verdict(v: RunView) -> str:
    """The run in one plain sentence: how it ended, and why."""
    last_guard = next((r for r in reversed(v.rows) if r.kind == "guard" and r.guard_action == "stop"), None)
    downgrade = next((r for r in v.rows if r.kind == "guard" and r.guard_action.startswith("downgrade")), None)
    reason = v.end_reason
    if not v.finished:
        text = f"Still running, or the process stopped before the run ended: {len(v.rows)} steps recorded so far."
    elif reason == "completed":
        share = f" ({v.cost / v.budget_usd:.0%} of the ${v.budget_usd:.2f} budget)" if v.budget_usd and v.cost is not None else ""
        text = f"Completed in {v.steps} model calls for {_money(v.cost)}{share}."
    elif reason.startswith("stopped") and last_guard is not None:
        limit, value = last_guard.guard_limit, last_guard.guard_value
        after = f"after model call {last_guard.step}"
        if limit == "usd" and value == "unknown":
            text = f"Stopped by the guard {after}: the model has no price, so a dollar limit cannot be enforced."
        elif limit == "usd":
            text = (f"Stopped by the guard {after}: the next call could have brought the total to ${float(value):.4f}, "
                    f"over the ${v.budget_usd:.2f} limit. Spent {_money(v.cost)}.")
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
    if downgrade is not None:
        text += f" Moved to {downgrade.guard_action.removeprefix('downgrade to ').split(':')[-1]} after model call {downgrade.step}."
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
