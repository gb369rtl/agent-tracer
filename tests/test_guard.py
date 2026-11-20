"""Stage 4: the budget guard. A looping agent is stopped at its limit, and no run crosses its budget."""

from __future__ import annotations

import pytest
from agent_tracer.sample.runaways import big_spender, endless_steps, growing_context, healthy, poller, tool_loop
from agent_tracer.sample.agent import run_agent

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


def test_a_looping_agent_is_blocked_once_then_stopped():
    tracer, run, stop = go(tool_loop(), Budget(repeated_calls=3))
    assert stop.limit == "repeated_calls" and run.end_reason == "stopped: repeated_calls"
    tools = [s for s in tracer.finished_spans() if s.name == "execute_tool search"]
    assert len(tools) == 2  # the third identical call was refused, and the fourth stopped the run
    actions = [s.attributes[sc.GUARD_ACTION] for s in sorted(tracer.finished_spans(), key=lambda s: s.start_time) if s.name == "guard repeated_calls"]
    assert actions == ["block", "stop"]
    assert run.steps == 4  # the model saw the refusal as a tool error and was asked once more
    root = next(s for s in tracer.finished_spans() if s.name == "invoke_agent agent")
    assert root.attributes[sc.RUN_END_REASON] == "stopped: repeated_calls"


def test_polling_that_sees_progress_is_not_a_loop():
    import agent_tracer.sample.agent as sample_agent

    progress = iter(range(100))
    llm = poller(polls=12)

    sample_agent.IMPL["job_status"] = sample_agent.traced_tool(lambda job: {"percent": next(progress) * 10}, name="job_status")
    try:
        tracer = Tracer("t")
        with tracer.run("agent", budget=Budget(repeated_calls=3)) as run:
            assert run_agent("Export my data", llm, model=OPUS) == "The export finished."
    finally:
        del sample_agent.IMPL["job_status"]
    assert run.end_reason == "completed" and not any(r.kind == "guard" for r in run.ledger)


def test_the_step_limit_stops_before_the_extra_call():
    _, run, stop = go(endless_steps(), Budget(steps=5))
    assert stop.limit == "steps" and run.steps == 5


def test_the_dollar_limit_is_never_crossed():
    for limit in (0.50, 1.00, 2.00):
        _, run, stop = go(big_spender(), Budget(usd=limit))
        assert stop.limit == "usd"
        assert run.cost_usd <= limit  # overshoot is zero: the next call was refused before it was sent
        assert run.steps >= 2  # and it did not stop before doing anything


def test_downgrade_moves_the_rest_of_the_run_to_a_cheaper_model():
    tracer = Tracer("t")
    budget = Budget(usd=0.60, on_limit="downgrade", downgrade_to="anthropic:claude-haiku-5-5")
    llm = big_spender()
    # The context keeps growing, so even the cheaper model reaches the limit in the end; then the run stops.
    with pytest.raises(RunStopped):
        with tracer.run("agent", budget=budget):
            run_agent("help", llm, model=OPUS, max_turns=200)
    models = [s.attributes[sc.REQUEST_MODEL] for s in sorted(tracer.finished_spans(), key=lambda s: s.start_time) if s.name.startswith("chat")]
    first_haiku = models.index("claude-haiku-5-5")
    assert set(models[:first_haiku]) == {"claude-opus-5-5"} and set(models[first_haiku:]) == {"claude-haiku-5-5"}
    run = tracer.runs[-1]
    assert run.cost_usd <= 0.60
    assert [r.detail.split(" at ")[0] for r in run.ledger if r.kind == "guard"] == ["downgrade to anthropic:claude-haiku-5-5", "stop"]
    assert models.count("claude-haiku-5-5") > 2  # the cheaper model did real work before the stop


def test_pause_asks_a_person_once():
    asked = []
    budget = Budget(steps=3, on_limit="pause", ask=lambda limit, value: asked.append((limit, value)) or True, repeated_calls=None)
    tracer = Tracer("t")
    llm = ScriptedLLM([Turn(tool_calls=[("search", {"query": str(i)})]) for i in range(6)] + [Turn("done")])
    with tracer.run("agent", budget=budget):
        assert run_agent("help", llm, model="scripted:x", max_turns=20) == "done"  # the person said continue
    assert asked == [("steps", 3)]


def test_context_that_keeps_growing_hits_the_token_limit():
    _, run, stop = go(growing_context(), Budget(tokens=40_000, repeated_calls=None))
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
