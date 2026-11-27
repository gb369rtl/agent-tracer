"""The budget guard: asked before every model call and every tool call, it keeps the run inside its limits.

Before a model call it reserves the most that call could cost (every input token
at the full input price, plus max_tokens of output) and acts if spent plus
reserved would cross the dollar limit. The limit is therefore never crossed, not
noticed one call late. It also watches tokens, steps and wall time, and loops.

A loop is the same tool called with the same arguments and getting the same
result several times in a row. The result is part of the fingerprint, so polling
that sees progress is never flagged. The first time a loop is seen the call is
blocked: ToolBlocked, an ordinary Exception, goes back to the model as the
tool's error so it can change course. If the model repeats the call anyway, the
loop is a limit like any other.

At a limit it does what the budget says:
- stop: raise RunStopped; the agent loop turns that into a final answer
- downgrade: move the rest of the run to a cheaper model, once, if that model
  fits; otherwise stop (time and step limits always stop: a cheaper model does
  not make a run shorter)
- pause: ask a person (the `ask` callback); a yes lifts that limit for the rest
  of the run, anything else stops
A dollar limit that cannot be checked, because the model has no price, stops the
run instead of being silently ignored. Every guard action is a span.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from opentelemetry.trace import SpanKind

from . import semconv as sc
from .costs import estimate

CHARS_PER_TOKEN = 3.0  # deliberately low, so the input estimate errs towards more tokens


class ToolBlocked(Exception):
    """A repeated tool call, refused once. The agent loop reports it to the model like any tool error."""


class RunStopped(BaseException):
    """Raised at a limit. A BaseException, like asyncio.CancelledError, so an agent's
    ordinary `except Exception` around its tool calls cannot swallow the stop."""

    def __init__(self, limit: str, value: Any, message: str):
        super().__init__(message)
        self.limit, self.value = limit, value


@dataclass
class Budget:
    usd: float | None = None
    tokens: int | None = None
    steps: int | None = None
    seconds: float | None = None
    repeated_calls: int | None = 4  # the same tool, arguments and result this many times in a row
    on_limit: str = "stop"  # stop | downgrade | pause
    downgrade_to: str | None = None  # provider:model, for on_limit="downgrade"
    ask: Callable[[str, Any], bool] | None = None  # for on_limit="pause": return True to continue

    def __post_init__(self) -> None:
        if self.on_limit not in ("stop", "downgrade", "pause"):
            raise ValueError("on_limit is stop, downgrade or pause")
        if self.on_limit == "downgrade" and not self.downgrade_to:
            raise ValueError("on_limit='downgrade' needs downgrade_to")


@dataclass(frozen=True)
class Decision:
    model: str | None = None  # set when the run moves to a cheaper model
    reserved_usd: float | None = None  # the worst case the call was allowed to cost
    input_estimate: int | None = None  # input tokens the reservation assumed


def estimate_tokens(content: Any) -> int:
    """An over-estimate of the input tokens for everything a call sends: system prompt, messages and tool definitions.

    Three characters per token is generous for English and code (about four is
    typical). It is not an upper bound for every script: Chinese or Japanese text
    can run near one token per character. Pass an exact count (traced_model's
    count_tokens=) where that matters.
    """
    if content is None:
        return 0
    return int(_json_size(content) / CHARS_PER_TOKEN) + 1


def _json_size(value: Any, depth: int = 0) -> int:
    """About the length of the value as JSON, without building the JSON: a long conversation is
    sized in microseconds rather than serialised on every call. Escaping is not counted."""
    if isinstance(value, str):
        return len(value) + 2
    if value is None or isinstance(value, bool):
        return 5
    if isinstance(value, (int, float)):
        return len(repr(value))
    if depth > 64:
        return len(str(value))
    if isinstance(value, dict):
        return 2 + sum(len(str(k)) + 4 + _json_size(v, depth + 1) for k, v in value.items())
    if isinstance(value, (list, tuple, set)):
        return 2 + sum(_json_size(v, depth + 1) + 1 for v in value)
    if hasattr(value, "__dict__"):
        return _json_size(vars(value), depth + 1)
    if hasattr(value, "__slots__"):
        return _json_size({k: getattr(value, k, None) for k in value.__slots__}, depth + 1)
    return len(str(value)) + 2


class Guard:
    def __init__(self, budget: Budget, run: Any):
        self.budget = budget
        self.run = run
        self.downgraded = False
        self.lifted: set[str] = set()  # limits a person said to ignore for this run
        self.blocked: set[str] = set()  # tool calls already refused once

    # ---- recording ---------------------------------------------------
    def _span(self, limit: str, value: Any, action: str) -> None:
        attrs = {sc.GUARD_LIMIT: limit, sc.GUARD_VALUE: str(value), sc.GUARD_ACTION: action, sc.RUN_ID: self.run.id, **self.run.labels}
        with self.run.tracer.otel.start_as_current_span(f"guard {limit}", kind=SpanKind.INTERNAL, attributes=attrs):
            pass
        from .tracer import LedgerRow

        self.run.ledger.append(LedgerRow(self.run.steps, "guard", limit, self.run.elapsed, 0.0, detail=f"{action} at {value}",
                                         total_usd=self.run.cost_usd if self.run.cost_known else None))

    def _stop(self, limit: str, value: Any, message: str) -> None:
        self._span(limit, value, "stop")
        self.run.end_reason = f"stopped: {limit}"
        raise RunStopped(limit, value, message)

    def _limit(self, limit: str, value: Any, message: str, cheaper_fits: Callable[[str], bool] | None = None) -> Decision:
        b = self.budget
        if b.on_limit == "downgrade" and cheaper_fits is not None and not self.downgraded:
            if cheaper_fits(b.downgrade_to):
                self.downgraded = True
                self._span(limit, value, f"downgrade to {b.downgrade_to}")
                return Decision(model=b.downgrade_to)
            self._stop(limit, value, f"{message}, even on {b.downgrade_to}")
        if b.on_limit == "pause" and b.ask is not None and b.ask(limit, value):
            self.lifted.add(limit)
            self._span(limit, value, "continued after a person approved")
            return Decision()
        self._stop(limit, value, message)
        return Decision()  # not reached

    # ---- the checks --------------------------------------------------
    def before_model_call(self, provider: str, model: str, content: Any, max_tokens: int, input_tokens: int | None = None,
                          pricing: dict[str, Any] | None = None) -> Decision:
        """content is everything the call sends; input_tokens, if given, is an exact count that replaces the estimate."""
        b, run = self.budget, self.run
        if b.seconds is not None and "seconds" not in self.lifted and run.elapsed >= b.seconds:
            self._limit("seconds", round(run.elapsed, 1), f"the time limit of {b.seconds:g}s was reached")
        if b.steps is not None and "steps" not in self.lifted and run.steps >= b.steps:
            self._limit("steps", run.steps, f"the step limit of {b.steps} was reached")
        needed_in = input_tokens if input_tokens is not None else estimate_tokens(content)
        if b.tokens is not None and "tokens" not in self.lifted:
            used = run.input_tokens + run.output_tokens
            if used + needed_in + max_tokens > b.tokens:
                return self._limit("tokens", used, f"the next call could cross the token limit of {b.tokens}",
                                   cheaper_fits=lambda spec: False)
        if b.usd is not None and "usd" not in self.lifted:
            pricing = pricing or {}
            reserved = estimate(needed_in, max_tokens, provider, model, **pricing)
            if not run.cost_known or reserved is None:
                self._stop("usd", "unknown", "this model has no price, so the dollar limit cannot be enforced")
            if run.cost_usd + reserved > b.usd:

                def fits(spec: str) -> bool:
                    p, _, m = spec.partition(":")
                    cheaper = estimate(needed_in, max_tokens, p, m, **pricing)
                    return cheaper is not None and run.cost_usd + cheaper <= b.usd

                decision = self._limit("usd", round(run.cost_usd + reserved, 6), f"the next call could cross the ${b.usd:.2f} limit", cheaper_fits=fits)
                if decision.model:
                    p, _, m = decision.model.partition(":")
                    return Decision(decision.model, estimate(needed_in, max_tokens, p, m, **pricing), needed_in)
            return Decision(None, reserved, needed_in)
        return Decision(input_estimate=needed_in)

    @staticmethod
    def call_key(tool: str, arguments: dict[str, Any]) -> str:
        return tool + json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)

    def before_tool_call(self, tool: str, arguments: dict[str, Any]) -> None:
        n = self.budget.repeated_calls
        if not n or "repeated_calls" in self.lifted:
            return
        key = self.call_key(tool, arguments)
        recent = self.run.tool_calls[-(n - 1):] if n > 1 else []
        if len(recent) < n - 1 or any(k != key for k, _ in recent) or len({h for _, h in recent}) > 1:
            return
        if key not in self.blocked:
            self.blocked.add(key)
            self._span("repeated_calls", f"{tool} x{n}", "block")
            raise ToolBlocked(f"{tool} has returned the same result for the same arguments {n - 1} times in a row; "
                              "calling it again will not change the answer. Try something else or answer with what you have.")
        self._limit("repeated_calls", f"{tool} x{n}", f"{tool} was called again with the same arguments after it was blocked")

    def after_tool_call(self, tool: str, arguments: dict[str, Any], result: Any) -> None:
        digest = hashlib.sha256(json.dumps(result, sort_keys=True, default=str).encode()).hexdigest()[:16]
        self.run.tool_calls.append((self.call_key(tool, arguments), digest))
