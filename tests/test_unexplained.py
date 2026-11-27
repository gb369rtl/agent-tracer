"""Tokens a provider's total counts but none of its usage fields explain: marked, shown, and counted by the guard.

Gemini users reported bills of 8.5x (2.5 Flash Lite, February 2026) and about 50x (3 Flash preview, March 2026)
what the visible usage fields priced to. In the second report, total_token_count exceeded prompt plus candidates
by 2,298 tokens on one call. These tests use that figure.
"""

from __future__ import annotations

import time
from datetime import date
from types import SimpleNamespace

import pytest
from google.genai import types as gtypes
from openai.types.chat import ChatCompletion

from agent_tracer import cli, export, spend
from agent_tracer import semconv as sc
from agent_tracer.costs import cost, from_response, unexplained_max
from agent_tracer.demo import fill
from agent_tracer.guard import Budget, RunStopped
from agent_tracer.llm import UserMessage
from agent_tracer.llm import gemini_llm, openai_llm
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries, view_of
from agent_tracer.shared import SharedBudget, read_ledgers
from agent_tracer.tracer import Tracer, traced_model

M = 1_000_000


def gemini_reply(prompt=1_000, candidates=200, thoughts=0, total=3_498):
    return gtypes.GenerateContentResponse.model_validate({
        "candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}, "finish_reason": "STOP"}],
        "usage_metadata": {"prompt_token_count": prompt, "candidates_token_count": candidates, "thoughts_token_count": thoughts,
                           "total_token_count": total}, "model_version": "gemini-3-flash-preview"})


def test_a_total_larger_than_its_parts_is_unexplained_and_not_priced():
    r = from_response(gemini_reply())
    assert r.tokens.total_reported == 3_498 and r.tokens.unexplained == 2_298
    usd, source = cost(r, "gemini-3-flash-preview", on=date(2026, 11, 27))
    assert usd == pytest.approx((1_000 * 0.50 + 200 * 3.00) / M) and source == "price_table"  # the parts, about $0.001 as the report expected
    assert unexplained_max(r, "gemini-3-flash-preview", on=date(2026, 11, 27)) == pytest.approx(2_298 * 3.00 / M)  # at the output price
    matched = from_response(gemini_reply(thoughts=300, total=1_500))  # thinking reported: everything is explained
    assert matched.tokens.unexplained == 0 and unexplained_max(matched, "gemini-3-flash-preview") is None


def test_openai_totals_that_match_mark_nothing_and_openrouter_costs_include_them():
    usage = {"prompt_tokens": 800, "completion_tokens": 100, "total_tokens": 900}
    chat = ChatCompletion.model_validate({"id": "c1", "object": "chat.completion", "created": 0, "model": "gpt-6.2-sol",
                                          "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
                                          "usage": usage})
    assert from_response(chat, "openai").tokens.unexplained == 0
    routed = ChatCompletion.model_validate({**chat.model_dump(), "usage": {**usage, "total_tokens": 1_400, "cost": 0.004}})
    r = from_response(routed, "openrouter")
    assert r.tokens.unexplained == 500 and unexplained_max(r, "openai/gpt-6.2-sol") is None  # the reported cost is what was billed


def test_the_vendored_clients_keep_the_providers_total():
    g = gemini_llm.parse_response(gemini_reply(), "gemini-3-flash-preview", time.monotonic())
    assert g.extra["total_tokens"] == 3_498 and from_response(g).tokens.unexplained == 2_298
    raw = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="hi", tool_calls=None, refusal=None, model_dump=lambda **k: {}),
                                                   finish_reason="stop")],
                          usage=SimpleNamespace(prompt_tokens=800, completion_tokens=100, total_tokens=1_000, prompt_tokens_details=None,
                                                completion_tokens_details=None), model="gpt-6.2-sol", id="c1")
    o = openai_llm.parse_response(raw, "openai", "gpt-6.2-sol", time.monotonic())
    assert o.extra["total_tokens"] == 1_000 and from_response(o).tokens.unexplained == 100


def run_with(tracer, replies, budget=None, **labels):
    it = iter(replies)

    @traced_model(provider="gemini")
    def ask(messages, model, max_tokens=1_000):
        return next(it)

    with tracer.run("agent", budget=budget, **labels) as run:
        for _ in replies:
            ask([UserMessage("hi")], "gemini-3-flash-preview")
    return run


def test_the_span_and_the_run_say_so_and_the_viewer_marks_the_cost(tmp_path):
    runfile = tmp_path / "r.jsonl"
    tracer = Tracer("t", export.JsonLinesExporter(runfile), batch=False)
    run = run_with(tracer, [gemini_reply(), gemini_reply(total=1_200)])
    tracer.shutdown()
    span = next(s for s in tracer.finished_spans() if s.name.startswith("generate_content"))
    assert span.attributes[sc.UNEXPLAINED_TOKENS] == 2_298 and span.attributes[sc.UNEXPLAINED_MAX_USD] == pytest.approx(0.006894)
    assert run.unexplained_tokens == 2_298 and run.spent_at_most == pytest.approx(run.cost_usd + 0.006894)
    folder = Folder(runfile)
    folder.refresh()
    (summary,) = summaries(folder)
    assert summary.unexplained_tokens == 2_298 and summary.unexplained_max == pytest.approx(0.006894)
    view = view_of(folder)
    assert "Cost may be low" in view.verdict and "2,298 tokens" in view.verdict and "on 1 of 2 model calls" in view.verdict
    assert "up to $0.0069" in view.verdict
    assert "≥" in cli.runs_table([summary]) and "+2,298 tokens unexplained" in cli.render(view)
    (group,) = spend.breakdown([summary], "day")
    assert not group.cost_known and group.unexplained_tokens == 2_298 and "≥" in spend.table([group], "day")


def test_the_guard_counts_them_at_the_output_price():
    # each call's total holds 100,000 tokens no field explains: $0.30 each at Gemini 3 Flash preview's $3.00 output price
    replies = [gemini_reply(total=101_200) for _ in range(5)]
    tracer = Tracer("t")
    with pytest.raises(RunStopped) as stop:
        run_with(tracer, replies, Budget(usd=0.50))
    run = tracer.runs[-1]
    assert stop.value.limit == "usd" and run.steps == 2  # the third call is refused: $0.60 may already have been billed
    assert run.cost_usd < 0.01 and run.spent_at_most == pytest.approx(run.cost_usd + 0.60)


def test_a_shared_budget_is_settled_with_them(tmp_path):
    shared = SharedBudget(tmp_path / "b.sqlite", overall=5.00)
    tracer = Tracer("t")
    run = run_with(tracer, [gemini_reply()], Budget(shared=shared))
    (everything,) = [r for r in read_ledgers(shared.path) if r.scope == "all"]
    assert everything.spent == pytest.approx(run.cost_usd + 2_298 * 3.00 / M)


def test_the_demo_has_a_run_with_unexplained_tokens(tmp_path):
    fill(tmp_path, realistic=False)
    folder = Folder(tmp_path)
    folder.refresh()
    runs = {r.run_id: r for r in summaries(folder)}
    hidden = runs["hidden"]
    assert hidden.models == ["gemini-3-flash-preview"] and hidden.status == "completed"
    assert hidden.unexplained_tokens >= 3 * 2_000 and hidden.unexplained_max > hidden.cost
    assert all(r.unexplained_tokens == 0 for k, r in runs.items() if k != "hidden")
