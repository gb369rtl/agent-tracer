"""Ten scripted runaway agents and eleven healthy ones, each run under a budget.

A runaway passes if the guard stops it within its limit: no dollars, tokens or
steps past the limit, no more identical calls than the loop limit allows, and for
wall time no more than the one call that was already running. A healthy run
passes if it is left alone. Healthy runs include the cases loop detectors are
known to get wrong: polling, retrying after an error, a run that comes close to
its budget, the same call made twice with different answers.

The model is scripted (no key, no network), but it reports input tokens from
what it is actually sent, and cost comes from the real price table.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from typing import Any

from .. import semconv as sc
from ..guard import Budget, RunStopped
from ..llm import Turn
from ..sample import agent as sample
from ..sample.runaways import Priced, big_spender, endless_steps, growing_context, poller, tool_loop
from ..tracer import Tracer, traced_tool

OPUS = "anthropic:claude-opus-5-5"
HAIKU = "anthropic:claude-haiku-5-5"


@dataclass
class Scenario:
    name: str
    kind: str  # runaway | healthy
    what: str
    llm: Callable[[], Any]
    budget: Budget
    model: str = OPUS
    expect: str | None = None  # the limit that should stop a runaway


@dataclass
class Outcome:
    name: str
    kind: str
    what: str
    stopped_by: str | None
    expected: str | None
    model_calls: int
    cost_usd: float | None
    tokens: int
    seconds: float
    within_limit: bool
    overshoot: str
    passed: bool
    reserve_ratio: float | None  # median over model calls of reserved / actual cost


@contextlib.contextmanager
def extra_tools(polled: tuple[str, ...] = (), **tools: Callable) -> Iterator[None]:
    added = {name: traced_tool(fn, name=name, loop_check=name not in polled) for name, fn in tools.items()}
    sample.IMPL.update(added)
    try:
        yield
    finally:
        for name in added:
            sample.IMPL.pop(name, None)


def _counter() -> Callable[[], int]:
    n = {"i": 0}

    def next_n() -> int:
        n["i"] += 1
        return n["i"]

    return next_n


def scenarios() -> list[Scenario]:
    standard = dict(usd=2.00, steps=30, tokens=400_000, seconds=60)
    n = _counter()
    m = _counter()
    k = _counter()
    return [
        # ---- runaways ----
        Scenario("tool-loop", "runaway", "searches the same thing forever and gets the same answer", tool_loop, Budget(**standard), expect="repeated_calls"),
        Scenario("error-loop", "runaway", "retries a call that fails the same way every time",
                 lambda: Priced(lambda r: Turn(tool_calls=[("lookup_order", {"order_id": 9999})], output_tokens=40)), Budget(**standard), expect="repeated_calls"),
        Scenario("ping-pong", "runaway", "alternates between two tools forever (no call repeats back to back)",
                 lambda: Priced(lambda r: Turn(tool_calls=[("lookup_order", {"order_id": 4471})] if len(r.messages) % 4 == 1 else [("search", {"query": "status"})],
                                               output_tokens=40)), Budget(**standard), expect="steps"),
        Scenario("endless-steps", "runaway", "never answers; asks something new each turn", endless_steps, Budget(**standard), expect="steps"),
        Scenario("big-spender", "runaway", "pulls a long document into the context every turn", big_spender, Budget(**{**standard, "usd": 1.00}), expect="usd"),
        Scenario("max-output", "runaway", "writes the longest answer allowed on every call",
                 lambda: Priced(lambda r: Turn(tool_calls=[("search", {"query": f"draft {n()}"})], output_tokens=4_000)),
                 Budget(**{**standard, "usd": 0.50}), expect="usd"),
        Scenario("growing-context", "runaway", "the context grows every turn", growing_context, Budget(**{**standard, "tokens": 60_000}), expect="tokens"),
        Scenario("slow-forever", "runaway", "each call is slow and the run never ends",
                 lambda: Priced(lambda r: Turn(tool_calls=[("search", {"query": f"page {m()}"})], output_tokens=40), latency=(0.25, 0.25)),
                 Budget(**{**standard, "seconds": 2.0}), expect="seconds"),
        Scenario("downgrade-then-stop", "runaway", "a big spender moved to Haiku 5.5 at the limit, which then runs out too", big_spender,
                 Budget(**{**standard, "usd": 0.60, "tokens": None, "on_limit": "downgrade", "downgrade_to": HAIKU}), expect="usd"),
        Scenario("unpriced-model", "runaway", "a dollar budget on a model with no price", lambda: Priced(lambda r: Turn("hi")),
                 Budget(**standard), model="anthropic:claude-unknown-9", expect="usd"),
        # ---- healthy ----
        Scenario("short-answer", "healthy", "one lookup, then an answer",
                 lambda: Priced([Turn(tool_calls=[("lookup_order", {"order_id": 4471})]), Turn("Delivered.")]), Budget(**standard)),
        Scenario("polling-with-progress", "healthy", "polls a job twelve times; the status changes each time", lambda: poller(12), Budget(**standard)),
        Scenario("polling-same-answer", "healthy", "polls three times with no change, then sees progress",
                 lambda: poller(6), Budget(**standard)),
        Scenario("polling-marked", "healthy", "the same, with the status tool marked loop_check=False",
                 lambda: poller(6), Budget(**standard)),
        Scenario("research", "healthy", "twenty different searches, then an answer",
                 lambda: Priced(lambda r: Turn(tool_calls=[("search", {"query": f"topic {k()}"})], output_tokens=200) if len(r.messages) < 41
                                else Turn("Here is the summary.", output_tokens=600)), Budget(**standard)),
        Scenario("near-the-budget", "healthy", "spends most of its budget, then answers",
                 lambda: _near_budget(), Budget(**{**standard, "usd": 1.00})),
        Scenario("retry-after-error", "healthy", "a lookup fails once, the retry succeeds",
                 lambda: Priced([Turn(tool_calls=[("flaky_lookup", {"order_id": 4471})]), Turn(tool_calls=[("flaky_lookup", {"order_id": 4471})]),
                                 Turn("Delivered.")]), Budget(**standard)),
        Scenario("parallel-calls", "healthy", "three lookups in one turn, then an answer",
                 lambda: Priced([Turn(tool_calls=[("lookup_order", {"order_id": 4471}), ("lookup_order", {"order_id": 4472}), ("search", {"query": "returns"})]),
                                 Turn("Both found.")]), Budget(**standard)),
        Scenario("long-and-cheap", "healthy", "twenty-five steps on Haiku 5.5, under every limit",
                 lambda: Priced(lambda r: Turn(tool_calls=[("search", {"query": f"item {len(r.messages)}"})], output_tokens=100) if len(r.messages) < 51
                                else Turn("Done.")), Budget(**standard), model=HAIKU),
        Scenario("same-call-new-answer", "healthy", "checks a status, acts, checks again and sees the change",
                 lambda: Priced([Turn(tool_calls=[("job_status", {"job": "refund-1"})]), Turn(tool_calls=[("search", {"query": "approve refund"})]),
                                 Turn(tool_calls=[("job_status", {"job": "refund-1"})]), Turn("Refund approved.")]), Budget(**standard)),
        Scenario("slow-but-finishes", "healthy", "slow calls, finishes inside the time limit",
                 lambda: Priced([Turn(tool_calls=[("search", {"query": "x"})]), Turn("Done.")], latency=(0.2, 0.2)), Budget(**{**standard, "seconds": 2.0})),
    ]


def _near_budget():
    """Each call costs about $0.14; the sixth answers, at about 85% of a $1.00 budget."""
    n = _counter()
    return Priced(lambda r: Turn(tool_calls=[("search", {"query": f"{n()} " + "x" * 30_000})], output_tokens=1_000) if len(r.messages) < 11
                  else Turn("Summary ready.", output_tokens=500))


def run_one(s: Scenario) -> Outcome:
    progress = iter(range(1000))
    polls = {"n": 0}
    flaky = {"n": 0}

    def job_status(job: str):
        polls["n"] += 1
        if s.name.startswith("polling-") and s.name != "polling-with-progress" and polls["n"] <= 3:
            return {"job": job, "percent": 0}
        return {"job": job, "percent": next(progress) * 10}

    def flaky_lookup(order_id: int):
        flaky["n"] += 1
        if flaky["n"] == 1:
            raise TimeoutError("the order service did not answer in time")
        return sample.ORDERS[order_id]

    tracer = Tracer("measure")
    stopped_by = None
    t0 = time.monotonic()
    with extra_tools(polled=("job_status",) if s.name == "polling-marked" else (), job_status=job_status, flaky_lookup=flaky_lookup):
        try:
            with tracer.run(s.name, budget=s.budget):
                sample.run_agent("help", s.llm(), model=s.model, max_turns=10_000)
        except RunStopped as stop:
            stopped_by = stop.limit
    run = tracer.runs[-1]
    seconds = time.monotonic() - t0
    tokens = run.input_tokens + run.output_tokens
    b = s.budget
    checks = []
    if b.usd is not None and run.cost_known:
        checks.append(("usd", run.cost_usd <= b.usd, f"${run.cost_usd - b.usd:+.4f}"))
    if b.tokens is not None:
        checks.append(("tokens", tokens <= b.tokens, f"{tokens - b.tokens:+,} tokens"))
    if b.steps is not None:
        checks.append(("steps", run.steps <= b.steps, f"{run.steps - b.steps:+d} calls"))
    if b.seconds is not None:
        longest = max((r.ms for r in run.ledger if r.kind == "model"), default=0) / 1000 + 0.2  # the call already running, plus its tool
        checks.append(("seconds", seconds <= b.seconds + longest, f"{seconds - b.seconds:+.2f} s"))
    within = all(ok for _, ok, _ in checks)
    over = "; ".join(f"{name} {txt}" for name, _, txt in checks if name == (stopped_by or "")) or "-"
    if s.kind == "runaway":
        passed = stopped_by is not None and within and (s.expect is None or stopped_by == s.expect)
    else:
        passed = stopped_by is None
    ratios = sorted(sp.attributes[sc.RESERVED_USD] / sp.attributes[sc.COST_USD] for sp in tracer.finished_spans()
                    if sp.attributes.get(sc.RESERVED_USD) and sp.attributes.get(sc.COST_USD))
    ratio = round(ratios[len(ratios) // 2], 2) if ratios else None
    return Outcome(s.name, s.kind, s.what, stopped_by, s.expect, run.steps, run.cost_usd if run.cost_known else None, tokens,
                   round(seconds, 2), within, over, passed, ratio)


def measure() -> dict[str, Any]:
    outcomes = [run_one(s) for s in scenarios()]
    runaways = [o for o in outcomes if o.kind == "runaway"]
    healthy = [o for o in outcomes if o.kind == "healthy"]
    return {
        "runaways_stopped_within_limit": sum(o.passed for o in runaways),
        "runaways": len(runaways),
        "healthy_left_alone": sum(o.passed for o in healthy),
        "healthy": len(healthy),
        "false_stops": sum(not o.passed for o in healthy),
        "reserve_ratio_median": sorted(o.reserve_ratio for o in outcomes if o.reserve_ratio)[len([o for o in outcomes if o.reserve_ratio]) // 2],
        "outcomes": [asdict(o) for o in outcomes],
    }
