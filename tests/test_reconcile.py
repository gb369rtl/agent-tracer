"""Reconciliation against each provider's figures, using the response shapes in their documentation.

These run on fake HTTP. They check the arithmetic and the joins; the first run with real
keys is the check that the providers still answer in these shapes.
"""

from __future__ import annotations

import httpx
import pytest

from agent_tracer import reconcile
from agent_tracer.export import JsonLinesExporter
from agent_tracer.llm import Turn
from agent_tracer.sample.agent import run_agent
from agent_tracer.sample.runaways import Priced
from agent_tracer.tracer import Tracer


@pytest.fixture
def runfile(tmp_path):
    path = tmp_path / "run.jsonl"
    tracer = Tracer("t", JsonLinesExporter(path), batch=False)
    llm = Priced([Turn(tool_calls=[("lookup_order", {"order_id": 4471})], output_tokens=50), Turn("done", output_tokens=20)])
    with tracer.run("agent"):
        run_agent("Where is 4471?", llm, model="anthropic:claude-opus-5-5")
    tracer.shutdown()
    return path


def test_the_ledger_splits_tokens_into_billing_classes(runfile):
    calls = reconcile.ledger_calls(runfile)
    assert len(calls) == 2 and {c.provider for c in calls} == {"anthropic"}
    assert all(c.tokens["uncached_input"] > 0 and c.cost > 0 for c in calls)


def test_anthropic_tokens_and_dollars(runfile):
    calls = reconcile.ledger_calls(runfile)
    ledger_in = sum(c.tokens["uncached_input"] for c in calls)
    ledger_out = sum(c.tokens["output"] for c in calls)
    spent = sum(c.cost for c in calls)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["x-api-key"] == "admin-test" and request.headers["anthropic-version"]
        if request.url.path.endswith("usage_report/messages"):
            assert request.url.params["bucket_width"] == "1m" and request.url.params["api_key_ids[]"] == "apikey_1"
            return httpx.Response(200, json={"data": [{"starting_at": "x", "results": [
                {"uncached_input_tokens": ledger_in, "cache_read_input_tokens": 0, "output_tokens": ledger_out,
                 "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}}]}], "has_more": False})
        return httpx.Response(200, json={"data": [{"results": [{"amount": str(spent * 100 * 1.02), "currency": "USD"}]}], "has_more": False})

    tokens, dollars = reconcile.anthropic(calls, "apikey_1", "admin-test", httpx.Client(transport=httpx.MockTransport(handler)))
    assert tokens.token_error["uncached_input"] == 0 and tokens.token_error["output"] == 0
    assert dollars.cost_error == pytest.approx(1 / 1.02 - 1)  # the ledger is 2% under what was billed
    assert len(seen) == 2


def test_anthropic_follows_pages(runfile):
    calls = reconcile.ledger_calls(runfile)
    pages = iter([{"data": [{"results": [{"output_tokens": 10}]}], "has_more": True, "next_page": "p2"},
                  {"data": [{"results": [{"output_tokens": 5}]}], "has_more": False},
                  {"data": [], "has_more": False}])
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=next(pages))))
    tokens, _ = reconcile.anthropic(calls, "k", "admin-test", client)
    assert next(row for row in tokens.rows if row["class"] == "output")["provider"] == 15


def test_openrouter_is_exact_per_call(tmp_path):
    from openai.types.chat import ChatCompletion

    path = tmp_path / "or.jsonl"
    tracer = Tracer("t", JsonLinesExporter(path), batch=False)
    from agent_tracer.tracer import traced_model

    @traced_model(provider="openrouter")
    def call(messages, model):
        return ChatCompletion.model_validate({"id": "gen-1", "object": "chat.completion", "created": 0, "model": model,
                                              "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
                                              "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.00042}})

    with tracer.run("a"):
        call([], "some/model")
    tracer.shutdown()
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"data": {"id": r.url.params["id"], "total_cost": 0.00042}})))
    result = reconcile.openrouter(reconcile.ledger_calls(path), "or-test", client)
    assert result.rows == [{"response_id": "gen-1", "model": "some/model", "ledger": 0.00042, "provider": 0.00042}]
    assert result.cost_error == 0


def test_keys_come_from_the_environment(monkeypatch, runfile):
    for k in ("ANTHROPIC_ADMIN_KEY", "OPENAI_ADMIN_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    calls = reconcile.ledger_calls(runfile)
    with pytest.raises(RuntimeError, match="ANTHROPIC_ADMIN_KEY"):
        reconcile.anthropic(calls, "k")
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        reconcile.openrouter(calls)


def test_gemini_has_no_independent_figure():
    assert "same source" in reconcile.gemini([]).note
