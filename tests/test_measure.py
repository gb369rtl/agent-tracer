"""The measurement harness itself, on small sizes: it runs, and the claims it measures hold."""

from __future__ import annotations

import pytest

from agent_tracer.guard import Budget, RunStopped
from agent_tracer.measure import lost_spans, overhead, runaways
from agent_tracer.measure.machine import describe
from agent_tracer.sample.agent import run_agent
from agent_tracer.sample.runaways import Priced
from agent_tracer.llm import Turn
from agent_tracer.tracer import Tracer


def test_a_tool_that_fails_the_same_way_every_time_is_a_loop():
    llm = Priced(lambda r: Turn(tool_calls=[("lookup_order", {"order_id": 9999})], output_tokens=20))
    tracer = Tracer("t")
    with pytest.raises(RunStopped) as stop:
        with tracer.run("agent", budget=Budget(repeated_calls=3)):
            run_agent("help", llm, model="anthropic:claude-opus-5-5", max_turns=50)
    assert stop.value.limit == "repeated_calls"


def test_every_runaway_is_stopped_within_its_limit():
    result = runaways.measure()
    failed = [o["name"] for o in result["outcomes"] if o["kind"] == "runaway" and not o["passed"]]
    assert failed == []
    for o in result["outcomes"]:
        if o["kind"] == "runaway" and o["stopped_by"] == "usd" and o["cost_usd"] is not None:
            assert o["overshoot"].startswith("usd $-") or o["overshoot"] == "usd $+0.0000"


def test_the_known_false_stops_are_the_ones_reported():
    # Two healthy runs are stopped by design: see RESULTS.md. If that changes, the results need rewriting.
    result = runaways.measure()
    stopped = sorted(o["name"] for o in result["outcomes"] if o["kind"] == "healthy" and not o["passed"])
    assert stopped == ["near-the-budget", "polling-same-answer"]


def test_overhead_harness_runs():
    r = overhead.measure(calls=200, warmup=20, repeats=1)
    arms = [row["arm"] for row in r["model_calls"]]
    assert arms[0] == "untraced" and "+ disk spool" in arms
    assert all(row["median_us"] >= 0 for row in r["model_calls"] + r["tool_calls"])


def test_the_spool_loses_nothing_in_a_short_crash_run():
    result = lost_spans.crash("spool", die_at=30, step_ms=0)
    assert result["exit_code"] == 9 and result["lost"] == 0 and result["emitted"] >= 50


def test_the_machine_is_described():
    d = describe()
    assert d["python"] and d["packages"]["opentelemetry-sdk"] and d["logical_cpus"]
