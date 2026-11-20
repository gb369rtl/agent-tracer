"""The price model: every token class, both cache lifetimes, long-context tiers, modifiers, fees and dates."""

from __future__ import annotations

from datetime import date

import anthropic.types
import pytest

from agent_tracer import semconv as sc
from agent_tracer.costs import Reply, Tokens, cost, estimate, from_response
from agent_tracer.llm import UserMessage
from agent_tracer.tracer import Tracer, traced_model

M = 1_000_000


def reply(model_tokens: Tokens, provider: str = "anthropic") -> Reply:
    return Reply(provider, None, None, None, model_tokens)


def message(usage: dict) -> anthropic.types.Message:
    return anthropic.types.Message.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn", "stop_sequence": None, "usage": usage,
    })


def test_haiku_cache_reads_and_writes_are_priced():
    t = Tokens(input=10_000, output=1_000, cache_read=6_000, cache_write=2_000)
    usd, source = cost(reply(t), "claude-haiku-5-5")
    assert source == "price_table"
    assert usd == pytest.approx((2_000 * 0.10 + 6_000 * 0.01 + 2_000 * 0.125 + 1_000 * 0.50) / M)


def test_the_long_context_tier_reprices_every_class():
    t = Tokens(input=150_000, output=1_000, cache_read=100_000, cache_write=0)
    usd, _ = cost(reply(t), "claude-haiku-5-5")
    assert usd == pytest.approx((50_000 * 0.50 + 100_000 * 0.05 + 1_000 * 2.50) / M)


def test_cache_writes_split_by_lifetime_from_the_anthropic_response():
    msg = message({"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 500,
                   "cache_creation": {"ephemeral_5m_input_tokens": 300, "ephemeral_1h_input_tokens": 200},
                   "server_tool_use": {"web_search_requests": 3, "web_fetch_requests": 0}})
    r = from_response(msg)
    assert (r.tokens.cache_write, r.tokens.cache_write_1h, r.tokens.web_searches) == (500, 200, 3)
    usd, _ = cost(r, "claude-opus-5-5")
    assert usd == pytest.approx((100 * 4 + 300 * 5 + 200 * 8 + 50 * 20) / M + 3 * 10 / 1000)


def test_modifiers_multiply_and_an_unknown_modifier_is_unknown():
    t = Tokens(input=1_000, output=1_000)
    base, _ = cost(reply(t), "claude-opus-5-5")
    assert cost(reply(t), "claude-opus-5-5", batch=True)[0] == pytest.approx(base * 0.5)
    assert cost(reply(t), "claude-opus-5-5", inference_geo="us")[0] == pytest.approx(base * 1.1)
    assert cost(reply(t), "claude-opus-5-5", fast=True)[0] == pytest.approx(base * 2)
    assert cost(reply(t), "claude-sonnet-5-5", fast=True) == (None, "unknown")  # no fast mode price for Sonnet 5.5
    assert cost(reply(t), "claude-opus-5-5", inference_geo="eu") == (None, "unknown")


def test_models_without_a_sourced_price_are_unknown():
    assert cost(reply(Tokens(input=10, output=10)), "claude-fable-5-2") == (None, "unknown")
    assert cost(reply(Tokens(input=10, output=10), "openai"), "gpt-x") == (None, "unknown")


def test_dated_rows(tmp_path):
    table = tmp_path / "prices.yaml"
    table.write_text("models:\n  anthropic:m:\n    - {from: 2026-01-01, input: 1.0, output: 2.0}\n    - {from: 2026-09-01, input: 3.0, output: 6.0}\n",
                     encoding="utf-8")
    t = Tokens(input=M, output=0)
    assert cost(reply(t), "m", on=date(2026, 8, 31), table=str(table))[0] == pytest.approx(1.0)
    assert cost(reply(t), "m", on=date(2026, 9, 1), table=str(table))[0] == pytest.approx(3.0)
    assert cost(reply(t), "m", on=date(2025, 12, 31), table=str(table)) == (None, "unknown")


def test_the_reservation_assumes_the_dearest_input_class():
    # Input could be billed as a cache write, which costs more than plain input.
    assert estimate(1_000, 0, "anthropic", "claude-opus-5-5") == pytest.approx(1_000 * 5.00 / M)
    assert estimate(1_000, 0, "anthropic", "claude-opus-5-5", cache_ttl="1h") == pytest.approx(1_000 * 8.00 / M)
    assert estimate(1_000, 1_000, "anthropic", "claude-opus-5-5", batch=True) == pytest.approx((1_000 * 5 + 1_000 * 20) / M * 0.5)


def test_pricing_options_reach_the_span():
    msg = message({"input_tokens": 1_000, "output_tokens": 1_000})

    @traced_model(provider="anthropic", pricing={"fast": True})
    def call(messages, model):
        return msg

    tracer = Tracer("t")
    with tracer.run("a"):
        call([UserMessage("hi")], "claude-opus-5-5")
    span = next(s for s in tracer.finished_spans() if s.name.startswith("chat"))
    assert span.attributes[sc.COST_USD] == pytest.approx((1_000 * 4 + 1_000 * 20) / M * 2)
