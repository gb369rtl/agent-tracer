"""Cost added up by customer, by user, by day, by repository or by branch, from the runs index.

    agent-tracer costs runs/ --by customer            a table
    agent-tracer costs runs/ --by day --format csv    the same as CSV
    agent-tracer costs team/ --by repo                a team's coding sessions, merged from their folders (rollup.py)

A run says who it is for with `at.run(..., user=..., customer=..., tags=...)`; those
go on every span (`enduser.id`, `agent_tracer.customer.id`, `agent_tracer.tags`). An imported coding-agent
session carries its user, and `repo:<name>` and `branch:<name>` tags from the folder it ran in: the repository
and branch groups read those (a branch is shown with its repository, `main (shop)`, as `main` is in every one).
Days are UTC calendar days, by when the run started. A run whose cost is unknown (a
model with no price) is counted in its group's runs and tokens but not in its dollars,
and the group says how many such runs it holds, so a total is never shown as complete
when it is not.
"""

from __future__ import annotations

import csv
import io
from dataclasses import asdict, dataclass, field
from typing import Any

from .runview import RunSummary
from .sums import add_up

BY = ("customer", "user", "day", "repo", "branch")
NONE = ""  # the group of runs that carry no customer (or no user)


@dataclass
class Group:
    key: str  # the customer, the user or the day (YYYY-MM-DD); "" for runs that carry none
    runs: int = 0
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0  # the sum of the known costs
    unknown_cost_runs: int = 0  # runs whose cost is unknown: the cost above leaves them out
    stopped: int = 0  # runs the guard stopped
    stand_in: int = 0  # runs recorded with the stand-in model
    unexplained_tokens: int = 0  # tokens the providers counted but did not itemise: not priced, so the cost may be low
    unexplained_max: float = 0.0  # what they would cost at the output price
    first_ns: int = 0
    last_ns: int = 0
    share: float = 0.0  # of the known cost of every group shown
    others: list[str] = field(default_factory=list)  # for a day: its customers; for a customer: its users; for a user: its customers

    @property
    def cost_known(self) -> bool:
        """The dollars are the whole cost: no run with an unpriced model, and no unexplained tokens."""
        return self.unknown_cost_runs == 0 and self.unexplained_tokens == 0


def _tag(run: RunSummary, name: str) -> str:
    """The value of the run's `name:value` tag (the first), or ""."""
    prefix = f"{name}:"
    return next((t[len(prefix):] for t in run.tags if t.startswith(prefix)), "")


def _key(run: RunSummary, by: str) -> str:
    if by == "repo":
        return _tag(run, "repo")
    if by == "branch":
        branch, repo = _tag(run, "branch"), _tag(run, "repo")
        return f"{branch} ({repo})" if branch and repo else branch
    return {"customer": run.customer, "user": run.user, "day": run.day}[by]


def _other(run: RunSummary, by: str) -> str:
    if by in ("repo", "branch"):
        return run.user
    return {"customer": run.user, "user": run.customer, "day": run.customer}[by]


def breakdown(runs: list[RunSummary], by: str) -> list[Group]:
    """One group per customer, user or day. Customers and users dearest first; days newest first."""
    if by not in BY:
        raise ValueError(f"by is one of {', '.join(BY)}")
    groups: dict[str, Group] = {}
    for r in runs:
        key = _key(r, by)
        g = groups.get(key)
        if g is None:
            g = groups[key] = Group(key, first_ns=r.start_ns, last_ns=r.last_ns)
        g.runs += 1
        g.model_calls += r.model_calls
        g.input_tokens += r.input_tokens
        g.output_tokens += r.output_tokens
        if r.cost is None:
            g.unknown_cost_runs += 1
        else:
            g.cost += r.cost
        g.stopped += r.status == "stopped"
        g.stand_in += r.stand_in
        g.unexplained_tokens += r.unexplained_tokens
        g.unexplained_max += r.unexplained_max
        g.first_ns, g.last_ns = min(g.first_ns, r.start_ns), max(g.last_ns, r.last_ns)
        other = _other(r, by)
        if other and other not in g.others:
            g.others.append(other)
    total = add_up(g.cost for g in groups.values())
    for g in groups.values():
        g.cost = round(g.cost, 8)
        g.share = g.cost / total if total > 0 else 0.0
        g.others.sort()
    if by == "day":
        return sorted(groups.values(), key=lambda g: g.key, reverse=True)
    return sorted(groups.values(), key=lambda g: (g.key == NONE, -g.cost, g.key))  # runs that name no one go last


def as_dicts(groups: list[Group]) -> list[dict[str, Any]]:
    return [{**asdict(g), "cost_known": g.cost_known} for g in groups]


COLUMNS = ("runs", "stopped", "model calls", "in", "out", "$", "share", "unknown cost")


def _usd(x: float) -> str:
    return f"{x:.4f}"


def table(groups: list[Group], by: str) -> str:
    """The breakdown as aligned text, with a total line."""
    if not groups:
        return "no runs"
    label = {"customer": "customer", "user": "user", "day": "day (UTC)", "repo": "repo", "branch": "branch"}[by]
    rows = [[g.key or f"(no {by})", str(g.runs), str(g.stopped), f"{g.model_calls:,}", f"{g.input_tokens:,}", f"{g.output_tokens:,}",
             ("≥" if not g.cost_known else "") + _usd(g.cost), f"{g.share:.0%}", str(g.unknown_cost_runs) if g.unknown_cost_runs else ""]
            for g in groups]
    unknown = sum(g.unknown_cost_runs for g in groups)  # runs on an unpriced model
    hidden = sum(g.unexplained_tokens for g in groups)
    lower = bool(unknown or hidden)  # the total is a lower bound
    rows.append(["total", str(sum(g.runs for g in groups)), str(sum(g.stopped for g in groups)), f"{sum(g.model_calls for g in groups):,}",
                 f"{sum(g.input_tokens for g in groups):,}", f"{sum(g.output_tokens for g in groups):,}",
                 ("≥" if lower else "") + _usd(add_up(g.cost for g in groups)), "100%" if any(g.cost for g in groups) else "0%",
                 str(unknown) if unknown else ""])
    head = [label, *COLUMNS]
    widths = [max(len(head[i]), *(len(r[i]) for r in rows)) for i in range(len(head))]

    def line(cells: list[str]) -> str:
        return "  ".join(c.ljust(widths[i]) if i == 0 else c.rjust(widths[i]) for i, c in enumerate(cells)).rstrip()

    out = [line(head), *(line(r) for r in rows[:-1]), line(["-" * w for w in widths]), line(rows[-1])]
    unpriced = sum(g.unknown_cost_runs for g in groups)
    if unpriced:
        out += ["", f"{unpriced} run{'s' if unpriced != 1 else ''} used a model with no price; {'its' if unpriced == 1 else 'their'} cost is left out, "
                    "so a figure marked ≥ is the least that was spent."]
    if hidden:
        upto = add_up(g.unexplained_max for g in groups)
        out += ["", f"The providers' totals hold {hidden:,} tokens that their usage fields do not explain; they are not priced, so a figure "
                    f"marked ≥ may be low" + (f" (by up to ${upto:.4f} at the output price)." if upto else ".")]
    if any(g.stand_in for g in groups):
        out += ["", "Some runs were recorded with the offline demo's stand-in model: priced as the model named, but no real model was called."]
    return "\n".join(out)


def to_csv(groups: list[Group], by: str) -> str:
    """The breakdown as CSV, one row per group, costs in US dollars."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([by, "runs", "stopped", "model_calls", "input_tokens", "output_tokens", "cost_usd", "cost_complete", "unknown_cost_runs", "share",
                "first_run_utc", "last_run_utc", "unexplained_tokens", "unexplained_max_usd"])
    from datetime import UTC, datetime

    def iso(ns: int) -> str:
        return datetime.fromtimestamp(ns / 1e9, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    for g in groups:
        w.writerow([g.key, g.runs, g.stopped, g.model_calls, g.input_tokens, g.output_tokens, f"{g.cost:.8f}", str(g.cost_known).lower(),
                    g.unknown_cost_runs, f"{g.share:.4f}", iso(g.first_ns), iso(g.last_ns), g.unexplained_tokens, f"{g.unexplained_max:.8f}"])
    return buf.getvalue()
