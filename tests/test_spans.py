"""Stages 1 and 2: a sample agent produces a nested trace; each model span shows tokens and cost."""

from __future__ import annotations

import anthropic.types
import pytest
from google.genai import types as gtypes
from openai.types.chat import ChatCompletion
from agent_tracer.sample.agent import call_model, lookup_order, run_agent

from agent_tracer import semconv as sc
from agent_tracer.costs import cost, from_response
from agent_tracer.llm import ScriptedLLM, Turn, UserMessage
from agent_tracer.tracer import Tracer


def scripted():
    return ScriptedLLM([
        Turn("Looking it up.", tool_calls=[("lookup_order", {"order_id": 4471})], input_tokens=900, output_tokens=40),
        Turn(tool_calls=[("lookup_order", {"order_id": 9999}), ("search", {"query": "refund"})], input_tokens=1100, output_tokens=50),
        Turn("Your order 4471 was delivered.", input_tokens=1300, output_tokens=30),
    ])


def test_a_sample_agent_produces_a_nested_trace():
    tracer = Tracer("support", capture=True)
    with tracer.run("support-agent") as run:
        answer = run_agent("Where is order 4471?", scripted(), model="scripted:scripted-1")
    assert answer == "Your order 4471 was delivered."
    spans = tracer.finished_spans()
    root = next(s for s in spans if s.attributes[sc.OPERATION] == sc.OP_INVOKE_AGENT)
    children = [s for s in spans if s is not root]
    assert all(s.parent.span_id == root.context.span_id for s in children)  # everything nests under the run
    assert [s.name for s in sorted(children, key=lambda s: s.start_time)] == [
        "chat scripted-1", "execute_tool lookup_order", "chat scripted-1", "execute_tool lookup_order", "execute_tool search", "chat scripted-1",
    ]
    failed = next(s for s in children if s.attributes.get(sc.TOOL_ARGUMENTS) == '{"order_id": 9999}')
    assert failed.attributes[sc.ERROR_TYPE] == "KeyError" and failed.events[0].name == sc.TOOL_EXCEPTION_EVENT
    assert root.attributes[sc.RUN_STEPS] == 3 and root.attributes[sc.INPUT_TOKENS] == 3300
    assert run.ledger[0].kind == "model" and len(run.ledger) == 6
    # The state change since the previous model call rides on the next model span.
    second = sorted((s for s in children if s.name.startswith("chat")), key=lambda s: s.start_time)[1]
    assert '"last_tool"' in second.attributes[sc.STATE_DIFF]


def test_content_is_off_by_default_and_decorators_do_nothing_outside_a_run():
    tracer = Tracer("support")
    with tracer.run("support-agent"):
        run_agent("Where is order 4471?", scripted(), model="scripted:scripted-1")
    assert not any(sc.TOOL_ARGUMENTS in s.attributes or sc.INPUT_MESSAGES in s.attributes for s in tracer.finished_spans())
    assert lookup_order(4471)["total"] == 180  # no run: plain call, no span
    assert len(tracer.finished_spans()) == 7


def test_model_spans_show_tokens_and_cost_for_anthropic():
    msg = anthropic.types.Message.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "hi"}],
        "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 500},
    })
    tracer = Tracer("t")
    with tracer.run("a"):
        call_model([UserMessage("hi")], "anthropic:claude-opus-5-5", llm=type("L", (), {"complete": lambda self, **k: msg})())
    span = next(s for s in tracer.finished_spans() if s.name.startswith("chat"))
    a = span.attributes
    assert a[sc.PROVIDER] == "anthropic" and a[sc.REQUEST_MODEL] == "claude-opus-5-5" and a[sc.RESPONSE_ID] == "msg_1"
    assert a[sc.INPUT_TOKENS] == 5500  # input includes cached reads and writes, per the conventions
    assert a[sc.CACHE_READ_TOKENS] == 4000 and a[sc.CACHE_WRITE_TOKENS] == 500 and a[sc.OUTPUT_TOKENS] == 200
    expected = (1000 * 4 + 200 * 20 + 4000 * 0.20 + 500 * 5) / 1e6
    assert a[sc.COST_USD] == pytest.approx(expected) and a[sc.COST_SOURCE] == "price_table"


def test_usage_from_openai_openrouter_and_gemini():
    completion = ChatCompletion.model_validate({
        "id": "c1", "object": "chat.completion", "created": 0, "model": "gpt-x",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 800, "completion_tokens": 100, "total_tokens": 900, "prompt_tokens_details": {"cached_tokens": 300},
                  "completion_tokens_details": {"reasoning_tokens": 40}, "cost": 0.0042},
    })
    r = from_response(completion, "openai")
    assert (r.tokens.input, r.tokens.cache_read, r.tokens.reasoning, r.reported_cost) == (800, 300, 40, None)
    assert cost(r, "gpt-x") == (None, "unknown")  # not in the price table: unknown, never guessed
    routed = from_response(completion, "openrouter")
    assert cost(routed, "anything") == (0.0042, "provider_reported")
    gem = gtypes.GenerateContentResponse.model_validate({
        "candidates": [{"content": {"role": "model", "parts": [{"text": "hi"}]}, "finish_reason": "STOP"}],
        "usage_metadata": {"prompt_token_count": 600, "cached_content_token_count": 200, "candidates_token_count": 50, "thoughts_token_count": 25},
        "model_version": "gemini-x", "response_id": "g1",
    })
    g = from_response(gem)
    assert (g.provider, g.tokens.input, g.tokens.output, g.tokens.reasoning, g.finish_reason) == ("gemini", 600, 75, 25, "STOP")


def test_long_context_tier():
    from agent_tracer.costs import Reply, Tokens

    small = cost(Reply("anthropic", None, None, None, Tokens(50_000, 1000)), "claude-haiku-5-5")
    large = cost(Reply("anthropic", None, None, None, Tokens(150_000, 1000)), "claude-haiku-5-5")
    assert small[0] == pytest.approx((50_000 * 0.10 + 1000 * 0.50) / 1e6)
    assert large[0] == pytest.approx((150_000 * 0.50 + 1000 * 2.50) / 1e6)
