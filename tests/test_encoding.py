"""The direct OTLP JSON encoder writes exactly what the SDK's encoder writes, and the guard sizes prompts quickly."""

from __future__ import annotations

import json
import time

from opentelemetry.trace import Link, Status, StatusCode

from agent_tracer.export import encode, from_json_line, spans_to_json_line
from agent_tracer.guard import estimate_tokens
from agent_tracer.llm import AssistantMessage, ToolCall, ToolResult, ToolResultsMessage, UserMessage
from agent_tracer.tracer import Tracer


def spans_of_every_kind():
    tracer = Tracer("enc", capture=True)
    otel = tracer.otel
    with tracer.run("agent"):
        with otel.start_as_current_span("typed", attributes={"s": "text", "i": 7, "f": 0.25, "b": True, "ss": ["a", "b"], "ii": [1, 2],
                                                               "ff": [0.5], "bb": [True, False], "big": 2**62, "neg": -3, "uni": "ünïcödé ✓"}) as sp:
            sp.add_event("an event", {"k": "v", "n": 1})
            sp.add_event("bare")
        first = tracer.finished_spans()[-1]
        with otel.start_as_current_span("linked", links=[Link(first.context, {"why": "follows"})]) as sp:
            sp.set_status(Status(StatusCode.ERROR, "it broke"))
        with otel.start_as_current_span("ok") as sp:
            sp.set_status(StatusCode.OK)
    return tracer.finished_spans()


def test_the_direct_encoder_matches_the_sdk_encoder():
    spans = spans_of_every_kind()
    assert len(spans) == 4
    for batch in ([s] for s in spans):
        assert from_json_line(spans_to_json_line(batch)) == encode(batch)
    assert from_json_line(spans_to_json_line(spans)) == encode(spans)


def test_the_direct_encoder_writes_spec_ids():
    span = spans_of_every_kind()[0]
    data = json.loads(spans_to_json_line([span]))
    out = data["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert out["traceId"] == format(span.context.trace_id, "032x") and out["spanId"] == format(span.context.span_id, "016x")


def conversation(chars: int):
    return {"system": "You are a support agent.", "messages": [
        UserMessage("x" * chars),
        AssistantMessage("", (ToolCall("c1", "search", {"query": "refund"}),)),
        ToolResultsMessage((ToolResult("c1", "search", '{"articles": []}'),)),
    ], "tools": [{"name": "search", "description": "Search.", "input_schema": {"type": "object"}}]}


def test_the_estimate_tracks_the_json_size_and_stays_generous():
    for chars in (10, 1_000, 400_000):
        content = conversation(chars)
        as_json = len(json.dumps(content, default=lambda o: getattr(o, "__dict__", str(o))))
        estimate = estimate_tokens(content)
        assert estimate >= as_json / 4  # at least the four-characters-per-token reading of the same JSON
        assert estimate <= as_json / 2.5


def test_a_long_conversation_is_sized_in_well_under_a_millisecond():
    content = conversation(400_000)
    t = time.perf_counter()
    for _ in range(200):
        estimate_tokens(content)
    assert (time.perf_counter() - t) / 200 < 0.0005
