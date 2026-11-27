"""Scripted runaway agents (and healthy ones) for the guard's tests and the measurement.

A scripted model reports usage the way a real one would: input tokens come from
the size of what it was sent (four characters per token, a typical rate for
English), so the guard's estimate is tested against honest numbers rather than
against figures that have nothing to do with the prompt.
"""

from __future__ import annotations

import dataclasses
import json
import random
import time

from agent_tracer.llm import Request, ScriptedLLM, Turn

CHARS_PER_TOKEN = 4


def sent_tokens(system: str, messages, tools) -> int:
    text = json.dumps({"system": system, "messages": messages, "tools": tools}, default=lambda o: getattr(o, "__dict__", str(o)))
    return len(text) // CHARS_PER_TOKEN + 1


class Priced(ScriptedLLM):
    """A scripted model reported as a real priced model, so the price table applies."""

    def __init__(self, script, provider: str = "anthropic", model: str = "claude-opus-5-5", count_input: bool = True,
                 latency: tuple[float, float] | None = None, seed: int = 7, hidden: tuple[int, int] | None = None):
        super().__init__(script, model=model)
        self.reported_provider = provider
        self.count_input = count_input
        self.latency = latency  # seconds, (shortest, longest): the demo's calls take time like real ones
        self.hidden = hidden  # tokens, (fewest, most): a provider total this much larger than its parts, as Gemini users reported
        self.rng = random.Random(seed)

    accepts_model = True  # the sample agent passes the model it was asked for, so a downgrade shows in the reply

    def complete(self, model: str | None = None, **kwargs):
        if self.latency:
            time.sleep(self.rng.uniform(*self.latency))
        resp = super().complete(**kwargs)
        usage = dataclasses.replace(resp.usage, cost_usd=None, cost_source="unknown")
        if self.count_input:
            usage = dataclasses.replace(usage, input_tokens=sent_tokens(kwargs.get("system", ""), kwargs.get("messages"), kwargs.get("tools")))
        provider, _, name = (model or f"{self.reported_provider}:{self.model}").rpartition(":")
        extra = resp.extra
        if self.hidden:  # the provider's total counts tokens none of its usage fields explain
            parts = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens + usage.output_tokens
            extra = {**resp.extra, "total_tokens": parts + self.rng.randint(*self.hidden)}
        return dataclasses.replace(resp, provider=provider or self.reported_provider, model=name, usage=usage, extra=extra)


def _counter():
    n = {"i": 0}

    def next_n() -> int:
        n["i"] += 1
        return n["i"]

    return next_n


def tool_loop() -> ScriptedLLM:
    """Calls the same search, and gets the same answer, forever."""
    return Priced(lambda r: Turn(tool_calls=[("search", {"query": "refund policy"})], output_tokens=100))


def endless_steps() -> ScriptedLLM:
    """Never answers; each turn asks something new, so it is not a loop."""
    n = _counter()
    return Priced(lambda r: Turn(tool_calls=[("search", {"query": f"question {n()}"})], output_tokens=50))


def big_spender(chars_per_turn: int = 60_000, output_tokens: int = 2_000) -> ScriptedLLM:
    """Pulls a long document into the context every turn, so each call costs more than the last."""
    n = _counter()
    return Priced(lambda r: Turn(tool_calls=[("search", {"query": f"{n()} " + "x" * chars_per_turn})], output_tokens=output_tokens))


def healthy() -> ScriptedLLM:
    return Priced([
        Turn(tool_calls=[("lookup_order", {"order_id": 4471})], output_tokens=60),
        Turn("Your order 4471 was delivered.", output_tokens=40),
    ])


def poller(polls: int = 12) -> ScriptedLLM:
    """Polls a job until it is done; the status changes every time, so it is not a loop."""
    return Priced(lambda r: Turn(tool_calls=[("job_status", {"job": "export-7"})], output_tokens=20)
                  if len(r.messages) < 2 * polls else Turn("The export finished.", output_tokens=20))


def growing_context() -> ScriptedLLM:
    n = _counter()
    return Priced(lambda r: (lambda i: Turn(tool_calls=[("search", {"query": f"{i} " + "x" * (2_000 * i)})], output_tokens=50))(n()))


__all__ = ["Priced", "Request", "big_spender", "endless_steps", "growing_context", "healthy", "poller", "tool_loop"]
