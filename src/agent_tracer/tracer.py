"""The run block and the two decorators.

    tracer = Tracer("support-agent", exporter=...)

    with tracer.run("support-agent", budget=Budget(usd=2.00, steps=30, on_limit="downgrade")) as run:
        answer = agent.handle(question)

    @traced_model
    def call_model(messages, model): ...

    @traced_tool
    def lookup_order(order_id): ...

Inside a run every decorated call opens a span: `invoke_agent` for the run,
`chat` (or `generate_content` for Gemini) for a model call, `execute_tool` for a
tool. Outside a run the decorators do nothing at all.

The tracer keeps its own TracerProvider and never registers a global one. The
Anthropic SDK emits its own spans when a global provider exists; with two
providers the same call would be shown and counted twice.
"""

from __future__ import annotations

import functools
import inspect
import json
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, Status, StatusCode

from . import semconv as sc
from .costs import Reply, cost, from_response

_current: ContextVar[Run | None] = ContextVar("agent_tracer_run", default=None)


@dataclass
class LedgerRow:
    """One step as the CLI and the timeline show it."""

    step: int
    kind: str  # model | tool | guard
    name: str
    started: float
    ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    total_usd: float | None = 0.0
    detail: str = ""
    span_id: str = ""


@dataclass
class Run:
    id: str
    agent: str
    tracer: Tracer
    budget: Any = None
    started: float = field(default_factory=time.monotonic)
    cost_usd: float = 0.0
    cost_known: bool = True
    input_tokens: int = 0
    output_tokens: int = 0
    steps: int = 0
    model_override: str | None = None
    end_reason: str = "completed"
    ledger: list[LedgerRow] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)  # fingerprints, for loop detection
    _state: dict[str, Any] | None = None
    _pending_diff: dict[str, Any] | None = None
    guard: Any = None

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def state(self, snapshot: dict[str, Any]) -> None:
        """Tell the tracer what the agent's state is now; the change since last time goes on the next span."""
        before = self._state or {}
        diff = {k: {"before": before.get(k), "after": v} for k, v in snapshot.items() if before.get(k) != v}
        diff.update({k: {"before": v, "after": None} for k, v in before.items() if k not in snapshot})
        self._state = dict(snapshot)
        self._pending_diff = diff or None

    def _take_diff(self) -> dict[str, Any] | None:
        d, self._pending_diff = self._pending_diff, None
        return d


class Tracer:
    def __init__(
        self,
        service: str = "agent",
        exporter: SpanExporter | None = None,
        *,
        capture_content: bool = False,
        masker: Callable[[Any], Any] | None = None,
        keep_in_memory: bool = True,
        batch: bool = True,
        price_table: str | None = None,
    ):
        self.provider = TracerProvider(resource=Resource.create({"service.name": service}))
        self.memory = InMemorySpanExporter() if keep_in_memory else None
        if self.memory is not None:
            self.provider.add_span_processor(SimpleSpanProcessor(self.memory))
        if exporter is not None:
            self.provider.add_span_processor(BatchSpanProcessor(exporter) if batch else SimpleSpanProcessor(exporter))
        self.otel = self.provider.get_tracer("agent_tracer")
        self.capture_content = capture_content
        self.masker = masker or (lambda value: value)
        self.price_table = price_table
        self.runs: list[Run] = []

    @contextmanager
    def run(self, agent: str, budget: Any = None, run_id: str | None = None) -> Iterator[Run]:
        run = Run(run_id or uuid.uuid4().hex[:16], agent, self, budget)
        if budget is not None:
            from .guard import Guard

            run.guard = Guard(budget, run)
        attrs = {sc.OPERATION: sc.OP_INVOKE_AGENT, sc.AGENT_NAME: agent, sc.RUN_ID: run.id}
        if budget is not None and getattr(budget, "usd", None) is not None:
            attrs[sc.BUDGET_USD] = budget.usd
        if budget is not None and getattr(budget, "steps", None) is not None:
            attrs[sc.BUDGET_STEPS] = budget.steps
        token = _current.set(run)
        with self.otel.start_as_current_span(f"invoke_agent {agent}", kind=SpanKind.INTERNAL, attributes=attrs) as span:
            try:
                yield run
            except Exception as exc:
                from .guard import RunStopped

                if isinstance(exc, RunStopped):
                    run.end_reason = f"stopped: {exc.limit}"
                    raise
                run.end_reason = f"error: {type(exc).__name__}"
                span.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
                span.set_attribute(sc.ERROR_TYPE, type(exc).__name__)
                raise
            finally:
                span.set_attribute(sc.INPUT_TOKENS, run.input_tokens)
                span.set_attribute(sc.OUTPUT_TOKENS, run.output_tokens)
                span.set_attribute(sc.RUN_STEPS, run.steps)
                span.set_attribute(sc.RUN_END_REASON, run.end_reason)
                span.set_attribute(sc.COST_KNOWN, run.cost_known)
                if run.cost_known:
                    span.set_attribute(sc.RUN_COST_USD, round(run.cost_usd, 8))
                _current.reset(token)
                self.runs.append(run)

    def finished_spans(self) -> list[Any]:
        return list(self.memory.get_finished_spans()) if self.memory else []

    def flush(self) -> None:
        self.provider.force_flush()

    def shutdown(self) -> None:
        self.provider.shutdown()

    # ---- content -----------------------------------------------------
    def content(self, value: Any) -> str | None:
        """Masked content as JSON, or None when content capture is off."""
        if not self.capture_content:
            return None
        return json.dumps(self.masker(value), ensure_ascii=False, default=str)


def current_run() -> Run | None:
    return _current.get()


def _model_name(kwargs: dict[str, Any], args: tuple, fn: Callable, model_arg: str) -> str | None:
    if model_arg in kwargs:
        return kwargs[model_arg]
    try:
        bound = inspect.signature(fn).bind_partial(*args, **kwargs)
        return bound.arguments.get(model_arg)
    except TypeError:
        return None


def traced_model(fn: Callable | None = None, *, provider: str | None = None, model_arg: str = "model", messages_arg: str = "messages", max_tokens: int = 16_000):
    """Trace a model call. The function returns an agentllm Response or a provider's raw response.

    `model` names the model as "provider:model" or just the model id with `provider=` given.
    """

    def wrap(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            run = current_run()
            if run is None:
                return func(*args, **kwargs)
            requested = run.model_override or _model_name(kwargs, args, func, model_arg) or "unknown"
            prov, _, model = requested.partition(":") if ":" in requested else (provider or "unknown", "", requested)
            if run.model_override and model_arg in inspect.signature(func).parameters:
                kwargs[model_arg] = run.model_override  # an earlier downgrade holds for the rest of the run
            if run.guard is not None:
                messages = kwargs.get(messages_arg) if messages_arg in kwargs else (args[0] if args else None)
                decision = run.guard.before_model_call(prov, model, messages, kwargs.get("max_tokens", max_tokens))
                if decision.model:  # downgraded for the rest of the run
                    run.model_override = decision.model
                    prov, _, model = decision.model.partition(":")
                    if model_arg in inspect.signature(func).parameters:
                        kwargs[model_arg] = decision.model
            op = sc.OP_GENERATE_CONTENT if prov == "gemini" else sc.OP_CHAT
            attrs = {sc.OPERATION: op, sc.PROVIDER: sc.PROVIDER_VALUES.get(prov, prov), sc.REQUEST_MODEL: model, sc.RUN_ID: run.id, sc.STEP: run.steps + 1}
            t0 = time.monotonic()
            with run.tracer.otel.start_as_current_span(f"{op} {model}", kind=SpanKind.CLIENT, attributes=attrs) as span:
                if diff := run._take_diff():
                    span.set_attribute(sc.STATE_DIFF, json.dumps(diff, default=str))
                content = run.tracer.content(kwargs.get(messages_arg))
                if content:
                    span.set_attribute(sc.INPUT_MESSAGES, content)
                try:
                    result = func(*args, **kwargs)
                except Exception as exc:
                    span.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
                    span.set_attribute(sc.ERROR_TYPE, type(exc).__name__)
                    raise
                reply: Reply = from_response(result, prov)
                usd, source = cost(reply, model, table=run.tracer.price_table)
                t = reply.tokens
                for key, value in ((sc.INPUT_TOKENS, t.input), (sc.OUTPUT_TOKENS, t.output), (sc.CACHE_READ_TOKENS, t.cache_read),
                                   (sc.CACHE_WRITE_TOKENS, t.cache_write), (sc.REASONING_TOKENS, t.reasoning)):
                    span.set_attribute(key, value)
                if reply.response_model:
                    span.set_attribute(sc.RESPONSE_MODEL, reply.response_model)
                if reply.response_id:
                    span.set_attribute(sc.RESPONSE_ID, reply.response_id)
                if reply.finish_reason:
                    span.set_attribute(sc.FINISH_REASONS, [str(reply.finish_reason)])
                span.set_attribute(sc.COST_SOURCE, source)
                span.set_attribute(sc.COST_KNOWN, usd is not None)
                if usd is not None:
                    span.set_attribute(sc.COST_USD, round(usd, 8))
                out = run.tracer.content(getattr(result, "text", None))
                if out:
                    span.set_attribute(sc.OUTPUT_MESSAGES, out)
                run.steps += 1
                run.input_tokens += t.input
                run.output_tokens += t.output
                if usd is None:
                    run.cost_known = False
                else:
                    run.cost_usd += usd
                run.ledger.append(LedgerRow(run.steps, "model", model, t0 - run.started, (time.monotonic() - t0) * 1000,
                                            t.input, t.output, usd, run.cost_usd if run.cost_known else None, source,
                                            format(span.get_span_context().span_id, "016x")))
                return result

        return wrapper

    return wrap(fn) if fn is not None else wrap


def traced_tool(fn: Callable | None = None, *, name: str | None = None, call_id_arg: str = "call_id"):
    """Trace a tool. A `call_id=` keyword, if the tool does not take one itself, is recorded and not passed on."""

    def wrap(func: Callable) -> Callable:
        tool = name or func.__name__
        takes_call_id = call_id_arg in inspect.signature(func).parameters

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            run = current_run()
            call_id = kwargs.get(call_id_arg) if takes_call_id else kwargs.pop(call_id_arg, None)
            if run is None:
                return func(*args, **kwargs)
            bound = inspect.signature(func).bind_partial(*args, **kwargs).arguments
            arguments = {k: v for k, v in bound.items() if k != call_id_arg}
            if run.guard is not None:
                run.guard.before_tool_call(tool, arguments)
            attrs = {sc.OPERATION: sc.OP_EXECUTE_TOOL, sc.TOOL_NAME: tool, sc.TOOL_TYPE: "function", sc.RUN_ID: run.id}
            if call_id:
                attrs[sc.TOOL_CALL_ID] = str(call_id)
            t0 = time.monotonic()
            with run.tracer.otel.start_as_current_span(f"execute_tool {tool}", kind=SpanKind.INTERNAL, attributes=attrs) as span:
                content = run.tracer.content(arguments)
                if content:
                    span.set_attribute(sc.TOOL_ARGUMENTS, content)
                try:
                    result = func(*args, **kwargs)
                except Exception as exc:
                    span.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
                    span.set_attribute(sc.ERROR_TYPE, type(exc).__name__)
                    span.add_event(sc.TOOL_EXCEPTION_EVENT, {"exception.type": type(exc).__name__, "exception.message": str(exc)[:500]})
                    run.ledger.append(LedgerRow(run.steps, "tool", tool, t0 - run.started, (time.monotonic() - t0) * 1000,
                                                detail=f"error: {exc}", total_usd=run.cost_usd if run.cost_known else None,
                                                span_id=format(span.get_span_context().span_id, "016x")))
                    raise
                out = run.tracer.content(result)
                if out:
                    span.set_attribute(sc.TOOL_RESULT, out)
                run.ledger.append(LedgerRow(run.steps, "tool", tool, t0 - run.started, (time.monotonic() - t0) * 1000,
                                            total_usd=run.cost_usd if run.cost_known else None,
                                            detail=json.dumps(arguments, default=str)[:120], span_id=format(span.get_span_context().span_id, "016x")))
                return result

        return wrapper

    return wrap(fn) if fn is not None else wrap
