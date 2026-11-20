"""The budget guard: asked before every model call and every tool call, it keeps the run inside its limits.

Before a model call it reserves the most that call could cost (every input token
at the full input price, plus max_tokens of output) and acts if spent plus
reserved would cross the dollar limit. The limit is therefore never crossed, not
noticed one call late. It also watches tokens, steps and wall time, and a tool
called with the same arguments several times in a row (a loop).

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

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from opentelemetry.trace import SpanKind

from . import semconv as sc
from .costs import estimate

CHARS_PER_TOKEN = 3.0  # deliberately low, so the input estimate errs towards more tokens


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
    repeated_calls: int | None = 3  # the same tool with the same arguments this many times in a row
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


def estimate_tokens(messages: Any) -> int:
    if messages is None:
        return 0
    try:
        text = json.dumps(messages, default=lambda o: getattr(o, "__dict__", str(o)))
    except (TypeError, ValueError):
        text = str(messages)
    return int(len(text) / CHARS_PER_TOKEN) + 1


class Guard:
    def __init__(self, budget: Budget, run: Any):
        self.budget = budget
        self.run = run
        self.downgraded = False
        self.lifted: set[str] = set()  # limits a person said to ignore for this run

    # ---- recording ---------------------------------------------------
    def _span(self, limit: str, value: Any, action: str) -> None:
        attrs = {sc.GUARD_LIMIT: limit, sc.GUARD_VALUE: str(value), sc.GUARD_ACTION: action, sc.RUN_ID: self.run.id}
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
    def before_model_call(self, provider: str, model: str, messages: Any, max_tokens: int) -> Decision:
        b, run = self.budget, self.run
        if b.seconds is not None and "seconds" not in self.lifted and run.elapsed >= b.seconds:
            self._limit("seconds", round(run.elapsed, 1), f"the time limit of {b.seconds:g}s was reached")
        if b.steps is not None and "steps" not in self.lifted and run.steps >= b.steps:
            self._limit("steps", run.steps, f"the step limit of {b.steps} was reached")
        needed_in = estimate_tokens(messages)
        if b.tokens is not None and "tokens" not in self.lifted:
            used = run.input_tokens + run.output_tokens
            if used + needed_in + max_tokens > b.tokens:
                return self._limit("tokens", used, f"the next call could cross the token limit of {b.tokens}",
                                   cheaper_fits=lambda spec: False)
        if b.usd is not None and "usd" not in self.lifted:
            reserved = estimate(needed_in, max_tokens, provider, model)
            if not run.cost_known or reserved is None:
                self._stop("usd", "unknown", "this model has no price, so the dollar limit cannot be enforced")
            if run.cost_usd + reserved > b.usd:

                def fits(spec: str) -> bool:
                    p, _, m = spec.partition(":")
                    cheaper = estimate(needed_in, max_tokens, p, m)
                    return cheaper is not None and run.cost_usd + cheaper <= b.usd

                return self._limit("usd", round(run.cost_usd + reserved, 6), f"the next call could cross the ${b.usd:.2f} limit", cheaper_fits=fits)
        return Decision()

    def before_tool_call(self, tool: str, arguments: dict[str, Any]) -> None:
        b, run = self.budget, self.run
        run.tool_calls.append(tool + json.dumps(arguments, sort_keys=True, default=str))
        n = b.repeated_calls
        if n and "repeated_calls" not in self.lifted and len(run.tool_calls) >= n and len(set(run.tool_calls[-n:])) == 1:
            self._limit("repeated_calls", f"{tool} x{n}", f"{tool} was called with the same arguments {n} times in a row")
