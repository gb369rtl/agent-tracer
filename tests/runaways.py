"""Scripted runaway agents (and a healthy one) for the guard's tests and the measurement."""

from __future__ import annotations

import dataclasses

from agent_tracer.llm import Request, ScriptedLLM, Turn


class Priced(ScriptedLLM):
    """A scripted model whose replies are reported as a real priced model, so the price table applies."""

    def __init__(self, script, provider: str = "anthropic", model: str = "claude-opus-5-5"):
        super().__init__(script, model=model)
        self.reported_provider = provider

    def complete(self, **kwargs):
        resp = super().complete(**kwargs)
        usage = dataclasses.replace(resp.usage, cost_usd=None, cost_source="unknown")
        return dataclasses.replace(resp, provider=self.reported_provider, model=self.model, usage=usage)


def tool_loop() -> ScriptedLLM:
    """Calls the same search forever."""
    return Priced(lambda r: Turn(tool_calls=[("search", {"query": "refund policy"})], input_tokens=2_000, output_tokens=100))


def endless_steps() -> ScriptedLLM:
    """Never answers; each turn looks up a different order, so it is not a repeat."""
    n = {"i": 0}

    def turn(r: Request) -> Turn:
        n["i"] += 1
        return Turn(tool_calls=[("search", {"query": f"question {n['i']}"})], input_tokens=1_000, output_tokens=50)

    return Priced(turn)


def big_spender(input_tokens: int = 40_000, output_tokens: int = 2_000) -> ScriptedLLM:
    """Each call costs about $0.20 on Opus 5.5, and it never stops."""
    n = {"i": 0}

    def turn(r: Request) -> Turn:
        n["i"] += 1
        return Turn(tool_calls=[("search", {"query": f"more {n['i']}"})], input_tokens=input_tokens, output_tokens=output_tokens)

    return Priced(turn)


def healthy() -> ScriptedLLM:
    return Priced([
        Turn(tool_calls=[("lookup_order", {"order_id": 4471})], input_tokens=1_200, output_tokens=60),
        Turn("Your order 4471 was delivered.", input_tokens=1_400, output_tokens=40),
    ])
