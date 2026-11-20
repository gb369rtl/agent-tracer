"""Stage 4: the budget guard. A looping agent is stopped at its limit, and no run crosses its budget."""

from __future__ import annotations

import pytest
from runaways import big_spender, endless_steps, healthy, tool_loop
from sample_agent import run_agent

from agent_tracer import semconv as sc
from agent_tracer.guard import Budget, RunStopped
from agent_tracer.llm import ScriptedLLM, Turn
from agent_tracer.tracer import Tracer

OPUS = "anthropic:claude-opus-5-5"


def go(llm, budget, model=OPUS):
    tracer = Tracer("t")
    with pytest.raises(RunStopped) as stopped:
        with tracer.run("agent", budget=budget):
            run_agent("help", llm, model=model, max_turns=500)
    return tracer, tracer.runs[-1], stopped.value


def test_a_looping_agent_is_stopped_at_its_limit():
    tracer, run, stop = go(tool_loop(), Budget(repeated_calls=3))
    assert stop.limit == "repeated_calls" and run.end_reason == "stopped: repeated_calls"
    tools = [s for s in tracer.finished_spans() if s.name == "execute_tool search"]
    assert len(tools) == 2  # the third identical call never ran
    guard = next(s for s in tracer.finished_spans() if s.name == "guard repeated_calls")
    assert guard.attributes[sc.GUARD_ACTION] == "stop"
    root = next(s for s in tracer.finished_spans() if s.name == "invoke_agent agent")
    assert root.attributes[sc.RUN_END_REASON] == "stopped: repeated_calls"


def test_the_step_limit_stops_before_the_extra_call():
    _, run, stop = go(endless_steps(), Budget(steps=5))
    assert stop.limit == "steps" and run.steps == 5


def test_the_dollar_limit_is_never_crossed():
    for limit in (0.50, 1.00, 2.00):
        _, run, stop = go(big_spender(), Budget(usd=limit))
        assert stop.limit == "usd"
        assert run.cost_usd <= limit  # overshoot is zero: the next call was refused before it was sent
        assert run.cost_usd > limit - 0.6  # and it did not stop absurdly early


def test_downgrade_moves_the_rest_of_the_run_to_a_cheaper_model():
    tracer = Tracer("t")
    budget = Budget(usd=0.60, on_limit="downgrade", downgrade_to="anthropic:claude-haiku-5-5")
    llm = big_spender()
    # After the switch each call costs about half a cent, so the run carries on inside its budget.
    with tracer.run("agent", budget=budget):
        run_agent("help", llm, model=OPUS, max_turns=40)
    models = [s.attributes[sc.REQUEST_MODEL] for s in sorted(tracer.finished_spans(), key=lambda s: s.start_time) if s.name.startswith("chat")]
    first_haiku = models.index("claude-haiku-5-5")
    assert set(models[:first_haiku]) == {"claude-opus-5-5"} and set(models[first_haiku:]) == {"claude-haiku-5-5"}
    run = tracer.runs[-1]
    assert run.cost_usd <= 0.60
    assert any(r.kind == "guard" and r.detail.startswith("downgrade to") for r in run.ledger)


def test_pause_asks_a_person_once():
    asked = []
    budget = Budget(steps=3, on_limit="pause", ask=lambda limit, value: asked.append((limit, value)) or True, repeated_calls=None)
    tracer = Tracer("t")
    llm = ScriptedLLM([Turn(tool_calls=[("search", {"query": str(i)})]) for i in range(6)] + [Turn("done")])
    with tracer.run("agent", budget=budget):
        assert run_agent("help", llm, model="scripted:x", max_turns=20) == "done"  # the person said continue
    assert asked == [("steps", 3)]


def test_context_that_keeps_growing_hits_the_token_limit():
    grow = {"n": 0}

    def turn(r):
        grow["n"] += 1
        return Turn(tool_calls=[("search", {"query": "x" * (2_000 * grow["n"])})], input_tokens=500 * grow["n"], output_tokens=50)

    from runaways import Priced

    _, run, stop = go(Priced(turn), Budget(tokens=40_000, repeated_calls=None))
    assert stop.limit == "tokens" and run.input_tokens + run.output_tokens <= 40_000


def test_an_unpriced_model_cannot_have_a_dollar_budget():
    _, run, stop = go(ScriptedLLM([Turn("hi")]), Budget(usd=1.0), model="scripted:x")
    assert stop.limit == "usd" and stop.value == "unknown" and run.steps == 0


def test_a_healthy_run_is_left_alone():
    tracer = Tracer("t")
    with tracer.run("agent", budget=Budget(usd=1.0, steps=10, tokens=100_000)) as run:
        assert run_agent("Where is 4471?", healthy(), model=OPUS) == "Your order 4471 was delivered."
    assert run.end_reason == "completed" and not any(r.kind == "guard" for r in run.ledger)


def test_budgets_are_validated():
    with pytest.raises(ValueError):
        Budget(on_limit="explode")
    with pytest.raises(ValueError):
        Budget(usd=1, on_limit="downgrade")
