"""The decorators on async functions and streams, and content in the shape the conventions define."""

from __future__ import annotations

import asyncio
import json

import anthropic.types
import pytest
from openai.types.chat import ChatCompletionChunk
from agent_tracer.sample.agent import run_agent

from agent_tracer import semconv as sc
from agent_tracer.llm import ScriptedLLM, Turn, UserMessage
from agent_tracer.tracer import DETAILS_EVENT, Tracer, traced_model, traced_tool


def chunk(content=None, usage=None):
    return ChatCompletionChunk.model_validate({
        "id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
        "choices": [] if content is None else [{"index": 0, "delta": {"content": content}, "finish_reason": None}],
        "usage": usage,
    })


USAGE = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}


def model_span(tracer):
    return next(s for s in tracer.finished_spans() if s.attributes.get(sc.OPERATION) in (sc.OP_CHAT, sc.OP_GENERATE_CONTENT))


def test_async_model_and_tool_calls_nest_under_the_run():
    @traced_model(provider="openai")
    async def ask(messages, model):
        await asyncio.sleep(0)
        return chunk(usage=USAGE)

    @traced_tool
    async def fetch(url):
        await asyncio.sleep(0)
        return {"status": 200}

    async def agent():
        await ask([UserMessage("hi")], "gpt-x")
        return await fetch("https://example.test", call_id="call_1")

    tracer = Tracer("t")
    with tracer.run("agent"):
        assert asyncio.run(agent()) == {"status": 200}
    spans = {s.name: s for s in tracer.finished_spans()}
    root = spans["invoke_agent agent"]
    assert spans["chat gpt-x"].parent.span_id == root.context.span_id
    assert spans["execute_tool fetch"].attributes[sc.TOOL_CALL_ID] == "call_1"
    assert spans["chat gpt-x"].attributes[sc.INPUT_TOKENS] == 120


def test_a_stream_keeps_its_usage_from_the_last_chunk():
    @traced_model(provider="openai")
    def stream(messages, model):
        yield chunk("Hel")
        yield chunk("lo")
        yield chunk(usage=USAGE)  # OpenAI sends usage in a final chunk when include_usage is set

    tracer = Tracer("t")
    with tracer.run("agent"):
        assert [c.choices[0].delta.content for c in stream([], "gpt-x") if c.choices] == ["Hel", "lo"]
    span = model_span(tracer)
    assert span.attributes[sc.INPUT_TOKENS] == 120 and span.attributes[sc.OUTPUT_TOKENS] == 30
    assert span.end_time >= span.start_time


def test_a_stream_can_return_its_final_message():
    final = anthropic.types.Message.model_validate({
        "id": "msg_9", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "Hello"}],
        "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 80, "output_tokens": 5},
    })

    @traced_model(provider="anthropic")
    def stream(messages, model):
        yield "Hel"
        yield "lo"
        return final  # as with the Anthropic SDK's stream.get_final_message()

    tracer = Tracer("t")
    with tracer.run("agent") as run:
        assert "".join(stream([], "claude-opus-5-5")) == "Hello"
    assert model_span(tracer).attributes[sc.RESPONSE_ID] == "msg_9" and run.cost_usd > 0


def test_an_async_stream():
    @traced_model(provider="openai")
    async def stream(messages, model):
        for c in (chunk("a"), chunk("b"), chunk(usage=USAGE)):
            yield c

    async def consume():
        return [c async for c in stream([], "gpt-x")]

    tracer = Tracer("t")
    with tracer.run("agent"):
        assert len(asyncio.run(consume())) == 3
    assert model_span(tracer).attributes[sc.OUTPUT_TOKENS] == 30


def test_a_stream_without_usage_is_an_error_not_a_silent_zero():
    @traced_model(provider="openai")
    def stream(messages, model):
        yield chunk("a")

    tracer = Tracer("t")
    with tracer.run("agent"), pytest.raises(ValueError, match="usage"):
        list(stream([], "gpt-x"))
    assert model_span(tracer).attributes[sc.ERROR_TYPE] == "ValueError"


def script():
    return ScriptedLLM([Turn(tool_calls=[("lookup_order", {"order_id": 4471})]), Turn("It was delivered.")])


def test_content_follows_the_conventions_message_shape():
    tracer = Tracer("t", capture=True)
    with tracer.run("agent"):
        run_agent("Where is order 4471?", script(), model="scripted:s")
    chats = sorted((s for s in tracer.finished_spans() if s.name == "chat s"), key=lambda s: s.start_time)
    first_in = json.loads(chats[0].attributes[sc.INPUT_MESSAGES])
    assert first_in == [{"role": "user", "parts": [{"type": "text", "content": "Where is order 4471?"}]}]
    first_out = json.loads(chats[0].attributes[sc.OUTPUT_MESSAGES])
    assert first_out[0]["role"] == "assistant" and first_out[0]["parts"][0]["type"] == "tool_call"
    second_in = json.loads(chats[1].attributes[sc.INPUT_MESSAGES])
    assert second_in[-1]["role"] == "tool" and second_in[-1]["parts"][0]["type"] == "tool_call_response"
    tools = json.loads(chats[0].attributes[sc.TOOL_DEFINITIONS])
    assert {t["name"] for t in tools} == {"lookup_order", "search"} and tools[0]["type"] == "function"
    assert json.loads(chats[0].attributes[sc.SYSTEM_INSTRUCTIONS]) == [{"type": "text", "content": "You are a support agent."}]


def test_event_only_capture_keeps_content_off_the_span():
    tracer = Tracer("t", capture="event_only")
    with tracer.run("agent"):
        run_agent("Where is order 4471?", script(), model="scripted:s")
    chat = next(s for s in tracer.finished_spans() if s.name == "chat s")
    assert sc.INPUT_MESSAGES not in chat.attributes
    assert sc.INPUT_MESSAGES in chat.events[0].attributes and chat.events[0].name == DETAILS_EVENT


def test_unknown_capture_mode_is_rejected():
    with pytest.raises(ValueError):
        Tracer("t", capture="everything")
