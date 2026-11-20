"""Stage 5: content is masked before it is attached, so nothing unmasked leaves the process."""

from __future__ import annotations

import json

from agent_tracer.sample.agent import lookup_order, search

from agent_tracer import semconv as sc
from agent_tracer.masking import _luhn, chain, drop_keys, redact, sizes_only
from agent_tracer.tracer import Tracer


def test_redact_finds_the_usual_private_data():
    text = ("Mail jane.doe@example.com, card 4111 1111 1111 1111, call +44 20 7946 0958, "
            "key sk-test-abcdefghijklmnop1234, header Bearer abcdefghijklmnopqrstuvwx")
    out = redact(text)
    for raw in ("jane.doe@example.com", "4111 1111 1111 1111", "7946 0958", "sk-test-abcdefghijklmnop1234", "abcdefghijklmnopqrstuvwx"):
        assert raw not in out
    assert "[email]" in out and "[card]" in out and "[secret]" in out and "[bearer]" in out


def test_a_long_number_that_fails_luhn_is_not_a_card():
    assert not _luhn("1234567890123")
    assert "1234567890123" in redact("order 1234567890123")


def test_maskers_keep_structure():
    value = {"user": {"password": "hunter2", "email": "a@b.co"}, "items": ["one", "two"]}
    masked = chain(drop_keys("password"), redact)(value)
    assert masked == {"user": {"password": "[dropped]", "email": "[email]"}, "items": ["one", "two"]}
    assert sizes_only(value) == {"user": {"password": "[7 chars]", "email": "[6 chars]"}, "items": ["[3 chars]", "[3 chars]"]}


def test_spans_and_the_local_ledger_only_see_masked_content():
    tracer = Tracer("t", capture=True, masker=redact)
    with tracer.run("agent") as run:
        search(query="refund for jane.doe@example.com")
    span = next(s for s in tracer.finished_spans() if s.name == "execute_tool search")
    assert json.loads(span.attributes[sc.TOOL_ARGUMENTS]) == {"query": "refund for [email]"}
    assert "jane.doe" not in span.attributes[sc.TOOL_RESULT]
    assert "jane.doe" not in run.ledger[0].detail


def test_without_capture_the_ledger_shows_argument_names_only():
    tracer = Tracer("t")
    with tracer.run("agent") as run:
        lookup_order(order_id=4471)
    assert run.ledger[0].detail == "order_id"
