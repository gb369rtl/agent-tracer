"""OpenAI, Gemini and OpenRouter prices, each figure worked by hand from the providers' pages as read on 2026-11-27.

Sources (also in prices.yaml): developers.openai.com/api/docs/pricing and /guides/prompt-caching,
ai.google.dev/gemini-api/docs/pricing, openrouter.ai/api/v1/models. Every test prices on a fixed day,
so a dated price change does not move it.
"""

from __future__ import annotations

from datetime import date

import pytest
from google.genai import types as gtypes
from openai.types.chat import ChatCompletion
from openai.types.responses import Response

from agent_tracer import semconv as sc
from agent_tracer.costs import Reply, Tokens, _table, cost, estimate, from_response
from agent_tracer.guard import Budget
from agent_tracer.llm import UserMessage
from agent_tracer.tracer import Tracer, traced_model

M = 1_000_000
DAY = date(2026, 11, 27)


def chat(model: str, usage: dict) -> ChatCompletion:
    return ChatCompletion.model_validate({"id": "c1", "object": "chat.completion", "created": 0, "model": model,
                                          "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                                          "usage": usage})


def responses(model: str, usage: dict) -> Response:
    return Response.model_validate({"id": "resp_1", "object": "response", "created_at": 0, "model": model, "status": "completed", "output": [],
                                    "parallel_tool_calls": False, "tool_choice": "auto", "tools": [], "usage": usage})


def gemini(model: str, usage: dict) -> gtypes.GenerateContentResponse:
    return gtypes.GenerateContentResponse.model_validate({"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}, "finish_reason": "STOP"}],
                                                          "usage_metadata": usage, "model_version": model})


def test_openai_chat_completion_with_cached_input_and_reasoning():
    r = from_response(chat("gpt-6.2-sol", {"prompt_tokens": 10_000, "completion_tokens": 500, "total_tokens": 10_500,
                                           "prompt_tokens_details": {"cached_tokens": 3_000}, "completion_tokens_details": {"reasoning_tokens": 200}}), "openai")
    # 7,000 uncached at $2.00, 3,000 cached at $0.10, 500 output (reasoning included) at $10.00
    assert cost(r, "gpt-6.2-sol", on=DAY) == (pytest.approx((7_000 * 2.00 + 3_000 * 0.10 + 500 * 10.00) / M), "price_table")
    assert cost(r, "gpt-6.2-sol", on=DAY)[0] == pytest.approx(0.0193)


def test_openai_responses_api_cache_writes_by_lifetime():
    r = from_response(responses("gpt-6.2-astra", {
        "input_tokens": 20_000, "output_tokens": 1_000, "total_tokens": 21_000, "output_tokens_details": {"reasoning_tokens": 300},
        "input_tokens_details": {"cached_tokens": 4_000, "cache_write_tokens": 6_000, "cache_write_tokens_details": {"ttl_30m_tokens": 4_000, "ttl_12h_tokens": 2_000}}}))
    t = r.tokens
    assert (t.input, t.cache_read, t.cache_write, t.cache_write_long, t.reasoning) == (20_000, 4_000, 6_000, 2_000, 300)
    # OpenAI's rule: ordinary input = input - cached - cache writes = 10,000 at $8.00; reads $0.40 (0.05x on GPT-6.2 Astra);
    # 30-minute writes $10.00 (1.25x); 12-hour writes $20.00 (2.5x); output $40.00
    expected = (10_000 * 8.00 + 4_000 * 0.40 + 4_000 * 10.00 + 2_000 * 20.00 + 1_000 * 40.00) / M
    assert cost(r, "gpt-6.2-astra", on=DAY)[0] == pytest.approx(expected) == pytest.approx(0.2016)


def test_openai_long_context_and_models_with_no_write_price():
    long = Reply("openai", None, None, None, Tokens(input=300_000, output=2_000))
    assert cost(long, "gpt-5.4", on=DAY)[0] == pytest.approx((300_000 * 5.00 + 2_000 * 22.50) / M)  # over 272K: every class repriced
    short = Reply("openai", None, None, None, Tokens(input=272_000, output=2_000))
    assert cost(short, "gpt-5.4", on=DAY)[0] == pytest.approx((272_000 * 2.50 + 2_000 * 15.00) / M)
    # GPT-5.5 and earlier have no cache-write price; a write reported for one is unknown, never priced as plain input
    assert cost(Reply("openai", None, None, None, Tokens(input=1_000, output=10, cache_write=500)), "gpt-5.5", on=DAY) == (None, "unknown")
    assert cost(Reply("openai", None, None, None, Tokens(input=1_000, output=10)), "gpt-5.6-sol", on=DAY) == (None, "unknown")  # promotional price: left out


def test_gemini_counts_tool_prompts_as_input_and_prices_audio_apart():
    r = from_response(gemini("gemini-3-flash-preview", {
        "prompt_token_count": 12_000, "cached_content_token_count": 4_000, "candidates_token_count": 800, "thoughts_token_count": 1_200,
        "tool_use_prompt_token_count": 500, "total_token_count": 14_500,
        "prompt_tokens_details": [{"modality": "TEXT", "token_count": 10_000}, {"modality": "AUDIO", "token_count": 2_000}],
        "cache_tokens_details": [{"modality": "TEXT", "token_count": 4_000}]}))
    t = r.tokens
    assert (t.input, t.output, t.cache_read, t.reasoning, t.audio_input, t.audio_cache_read) == (12_500, 2_000, 4_000, 1_200, 2_000, 0)
    # 6,500 uncached text at $0.50, 2,000 audio at $1.00, 4,000 cached text at $0.05, 2,000 output (answer and thinking) at $3.00
    assert cost(r, "gemini-3-flash-preview", on=DAY)[0] == pytest.approx((6_500 * 0.50 + 2_000 * 1.00 + 4_000 * 0.05 + 2_000 * 3.00) / M)
    # the page gives no audio price for Gemini 4 Carbon: audio there is unknown, never priced as text
    assert cost(r, "gemini-4-carbon", on=DAY) == (None, "unknown")
    text_only = Reply("gemini", None, None, None, Tokens(input=10_000, output=1_000, cache_read=2_000))
    assert cost(text_only, "gemini-4-carbon", on=DAY)[0] == pytest.approx((8_000 * 2.00 + 2_000 * 0.10 + 1_000 * 10.00) / M)


def test_gemini_dated_prices_and_long_context():
    one = Reply("gemini", None, None, None, Tokens(input=M, output=0))
    assert cost(one, "gemini-4-carbon", on=date(2026, 11, 30))[0] == pytest.approx(2.00)
    assert cost(one, "gemini-4-carbon", on=date(2026, 12, 1))[0] == pytest.approx(4.00)  # Google's announced rise
    assert cost(one, "gemini-3.8-flash", on=date(2027, 1, 1))[0] == pytest.approx(1.50)
    big = Reply("gemini", None, None, None, Tokens(input=250_000, output=1_000))
    assert cost(big, "gemini-3.1-pro-preview", on=DAY)[0] == pytest.approx((250_000 * 4.00 + 1_000 * 18.00) / M)


def test_openrouter_reported_cost_wins_and_its_own_prices_fill_in():
    with_cost = from_response(chat("openai/gpt-6.2-sol", {"prompt_tokens": 1_000, "completion_tokens": 100, "total_tokens": 1_100, "cost": 0.0031}), "openrouter")
    assert cost(with_cost, "openai/gpt-6.2-sol", on=DAY) == (0.0031, "provider_reported")
    no_cost = from_response(chat("openai/gpt-6.2-sol", {"prompt_tokens": 1_000, "completion_tokens": 100, "total_tokens": 1_100,
                                                        "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 400}}), "openrouter")
    assert no_cost.tokens.cache_write == 400
    # 600 uncached at $2.00, 400 written to the cache at OpenRouter's $2.50, 100 output at $10.00
    assert cost(no_cost, "openai/gpt-6.2-sol", on=DAY) == (pytest.approx((600 * 2.00 + 400 * 2.50 + 100 * 10.00) / M), "price_table")
    # OpenRouter's price can differ from the provider's own: Gemini 3.8 Flash is 10% above Google's
    one = Reply("openrouter", None, None, None, Tokens(input=M, output=0))
    assert cost(one, "google/gemini-3.8-flash", on=DAY)[0] == pytest.approx(0.825)
    assert cost(Reply("gemini", None, None, None, Tokens(input=M, output=0)), "gemini-3.8-flash", on=DAY)[0] == pytest.approx(0.75)
    # a row that ends: Google raises Gemini 4 Carbon on 2026-12-01 and OpenRouter has published nothing for then
    assert cost(one, "google/gemini-4-carbon", on=date(2026, 11, 30))[0] == pytest.approx(2.00)
    assert cost(one, "google/gemini-4-carbon", on=date(2026, 12, 1)) == (None, "unknown")


def test_the_reservation_takes_the_dearest_input_class():
    assert estimate(1_000, 0, "gemini", "gemini-3-flash-preview") == pytest.approx(1_000 * 1.00 / M)  # audio costs more than text
    assert estimate(1_000, 1_000, "openai", "gpt-6.2-sol") == pytest.approx((1_000 * 2.50 + 1_000 * 10.00) / M)  # a 30-minute write
    assert estimate(1_000, 0, "openai", "gpt-6.2-sol", cache_ttl="12h") == pytest.approx(1_000 * 5.00 / M)


def test_a_dollar_budget_now_admits_an_openrouter_call():
    """Before these rows an OpenRouter call had no price to reserve against, so a dollar budget stopped the run first."""

    @traced_model(provider="openrouter")
    def ask(messages, model, max_tokens=1_000):
        return chat(model, {"prompt_tokens": 1_000, "completion_tokens": 100, "total_tokens": 1_100, "cost": 0.0031})

    tracer = Tracer("t")
    with tracer.run("a", budget=Budget(usd=1.00)) as run:
        ask([UserMessage("hi")], "openai/gpt-6.2-sol")
    span = next(s for s in tracer.finished_spans() if s.name.startswith("chat"))
    assert span.attributes[sc.COST_SOURCE] == "provider_reported" and run.cost_usd == pytest.approx(0.0031)
    assert span.attributes[sc.RESERVED_USD] > 0  # reserved from OpenRouter's own price before the call


def test_every_row_names_its_source_and_the_day_it_was_read():
    table = _table(None)
    sources = table["sources"]
    assert all(s["url"].startswith("https://") and isinstance(s["read"], date) for s in sources.values())
    for model, rows in table["models"].items():
        for row in rows:
            assert row.get("src") in sources, model
            assert isinstance(row["from"], date) and row["from"] >= date(2026, 1, 1), model
            prices = [v for k, v in row.items() if k in ("input", "output", "cache_read") or k.startswith(("cache_write_", "input_", "cache_read_"))]
            assert prices and all(isinstance(v, (int, float)) and v > 0 for v in prices), model
    assert {m.split(":")[0] for m in table["models"]} == {"anthropic", "openai", "gemini", "openrouter"}
