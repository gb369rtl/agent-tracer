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
tool. Outside a run the decorators do nothing at all. Both decorators accept
plain functions, `async def` functions and generator functions (streaming);
for a generator the span closes when the stream ends, and usage is read from the
generator's return value or from the last chunk that carries usage, so a
stream never loses its token counts.

The tracer keeps its own TracerProvider and never registers a global one. The
Anthropic SDK emits its own spans when a global provider exists; with both, the
same call would be shown twice and its cost counted twice. Cost is written only
on this library's spans.
"""

from __future__ import annotations

import functools
import inspect
import json
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from . import messages as msg
from . import semconv as sc
from .costs import Reply, cost, from_response, unexplained_max

_current: ContextVar[Run | None] = ContextVar("agent_tracer_run", default=None)

CAPTURE_MODES = ("no_content", "span_only", "event_only", "span_and_event")  # as the GenAI conventions name them
DETAILS_EVENT = "gen_ai.client.inference.operation.details"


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
    user: str | None = None  # who the run is for: enduser.id on every span
    customer: str | None = None  # agent_tracer.customer.id on every span
    tags: tuple[str, ...] = ()  # agent_tracer.tags on every span
    started: float = field(default_factory=time.monotonic)
    cost_usd: float = 0.0
    cost_known: bool = True
    input_tokens: int = 0
    output_tokens: int = 0
    steps: int = 0
    unexplained_tokens: int = 0  # in providers' totals but in no usage field
    unexplained_usd: float = 0.0  # what those could cost at the output price: the guard counts it as spent
    model_override: str | None = None
    end_reason: str = "completed"
    ledger: list[LedgerRow] = field(default_factory=list)
    tool_calls: list[tuple[str, str]] = field(default_factory=list)  # (call key, result digest), for loop detection
    guard: Any = None
    _state: dict[str, Any] | None = None
    _pending_diff: dict[str, Any] | None = None

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    @property
    def total_usd(self) -> float | None:
        return self.cost_usd if self.cost_known else None

    @property
    def spent_at_most(self) -> float:
        """What the guard counts as spent: the priced cost, plus the most the unexplained tokens could have cost."""
        return self.cost_usd + self.unexplained_usd

    @property
    def labels(self) -> dict[str, Any]:
        """Who the run is for, as span attributes: put on the run's span and on every span inside it."""
        out: dict[str, Any] = {}
        if self.user:
            out[sc.USER_ID] = self.user
        if self.customer:
            out[sc.CUSTOMER_ID] = self.customer
        if self.tags:
            out[sc.TAGS] = list(self.tags)
        return out

    def state(self, snapshot: dict[str, Any]) -> None:
        """Tell the tracer what the agent's state is now; the change since last time goes on the next span."""
        before = self._state or {}
        diff = {k: {"before": before.get(k), "after": v} for k, v in snapshot.items() if before.get(k) != v}
        diff.update({k: {"before": v, "after": None} for k, v in before.items() if k not in snapshot})
        self._state = dict(snapshot)
        self._pending_diff = diff or None

    def take_diff(self) -> dict[str, Any] | None:
        d, self._pending_diff = self._pending_diff, None
        return d


class Tracer:
    """Owns the TracerProvider, the content policy and the price table.

    capture: one of CAPTURE_MODES (True means span_only). Content is off by default,
        as the conventions ask. `masker` runs on every piece of content before it is
        attached; see agent_tracer.masking.
    exporter / processor: where finished spans go. A SpanProcessor (such as
        agent_tracer.spool.DiskSpool) is used as given; an exporter is batched.
    resource: more resource attributes for every span, beside service.name
        (for example {"deployment.environment.name": "staging"}).
    previous_names: also write each GenAI attribute the conventions renamed or removed in
        2025-2026 under its previous name (gen_ai.system, gen_ai.usage.prompt_tokens,
        gen_ai.prompt, ...; see semconv.PREVIOUS), for dashboards built on either.
    """

    def __init__(
        self,
        service: str = "agent",
        exporter: SpanExporter | None = None,
        *,
        processor: SpanProcessor | None = None,
        capture: bool | str = False,
        masker: Callable[[Any], Any] | None = None,
        keep_in_memory: bool = True,
        batch: bool = True,
        price_table: str | None = None,
        resource: dict[str, Any] | None = None,
        previous_names: bool = False,
    ):
        capture = "span_only" if capture is True else "no_content" if capture is False else capture
        if capture not in CAPTURE_MODES:
            raise ValueError(f"capture is one of {CAPTURE_MODES}")
        self.capture = capture
        self.provider = TracerProvider(resource=Resource.create({**(resource or {}), "service.name": service}))
        self.memory = InMemorySpanExporter() if keep_in_memory else None
        if self.memory is not None:
            self.provider.add_span_processor(SimpleSpanProcessor(self.memory))
        if processor is not None:
            self.provider.add_span_processor(processor)
        if exporter is not None:
            self.provider.add_span_processor(BatchSpanProcessor(exporter) if batch else SimpleSpanProcessor(exporter))
        self.otel = self.provider.get_tracer("agent_tracer")
        self.masker = masker or (lambda value: value)
        self.price_table = price_table
        self.previous_names = previous_names
        self.runs: list[Run] = []

    @contextmanager
    def run(self, agent: str, budget: Any = None, run_id: str | None = None, *, user: str | None = None, customer: str | None = None,
            tags: Iterable[str] | None = None) -> Iterator[Run]:
        """One run of `agent`. `user`, `customer` and `tags` say who it is for; they go on every span of the run,
        so cost can be added up per customer, per user or per tag (the viewer's costs page, `agent-tracer costs`)."""
        from .guard import Guard, RunStopped

        if isinstance(tags, str):
            raise TypeError("tags is a list of strings, not one string")
        run = Run(run_id or uuid.uuid4().hex[:16], agent, self, budget, user=_label(user), customer=_label(customer),
                  tags=tuple(dict.fromkeys(t for t in (_label(t) for t in tags or ()) if t)))
        if budget is not None:
            run.guard = Guard(budget, run)
        attrs = {sc.OPERATION: sc.OP_INVOKE_AGENT, sc.AGENT_NAME: agent, sc.RUN_ID: run.id, **run.labels}
        for key, value in ((sc.BUDGET_USD, getattr(budget, "usd", None)), (sc.BUDGET_STEPS, getattr(budget, "steps", None))):
            if value is not None:
                attrs[key] = value
        token = _current.set(run)
        with self.otel.start_as_current_span(f"invoke_agent {agent}", kind=SpanKind.INTERNAL, attributes=attrs,
                                             record_exception=False, set_status_on_exception=False) as span:
            try:
                yield run
            except RunStopped as stop:
                run.end_reason = f"stopped: {stop.limit}"
                raise
            except Exception as exc:
                run.end_reason = f"error: {type(exc).__name__}"
                span.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
                span.set_attribute(sc.ERROR_TYPE, type(exc).__name__)
                raise
            finally:
                span.set_attributes(sc.with_previous({sc.INPUT_TOKENS: run.input_tokens, sc.OUTPUT_TOKENS: run.output_tokens}, self.previous_names))
                span.set_attribute(sc.RUN_STEPS, run.steps)
                span.set_attribute(sc.RUN_END_REASON, run.end_reason)
                span.set_attribute(sc.COST_KNOWN, run.cost_known)
                if run.cost_known:
                    span.set_attribute(sc.RUN_COST_USD, round(run.cost_usd, 8))
                if run.unexplained_tokens:
                    span.set_attribute(sc.RUN_UNEXPLAINED_TOKENS, run.unexplained_tokens)
                    span.set_attribute(sc.RUN_UNEXPLAINED_MAX_USD, round(run.unexplained_usd, 8))
                _current.reset(token)
                self.runs.append(run)

    def finished_spans(self) -> list[Any]:
        return list(self.memory.get_finished_spans()) if self.memory else []

    def flush(self) -> None:
        self.provider.force_flush()

    def shutdown(self) -> None:
        self.provider.shutdown()

    # ---- content -----------------------------------------------------
    def attach(self, span: Span, attributes: dict[str, Any]) -> None:
        """Attach content attributes to the span, an event, both or neither, per the capture mode."""
        if self.capture == "no_content":
            return
        encoded = {k: json.dumps(self.masker(v), ensure_ascii=False, default=str) for k, v in attributes.items() if v not in (None, [], {})}
        encoded = sc.with_previous(encoded, self.previous_names)
        if not encoded:
            return
        if self.capture in ("span_only", "span_and_event"):
            span.set_attributes(encoded)
        if self.capture in ("event_only", "span_and_event"):
            span.add_event(DETAILS_EVENT, encoded)


def current_run() -> Run | None:
    return _current.get()


def _label(value: Any) -> str | None:
    """A user, customer or tag as given, trimmed; None when empty."""
    if value is None:
        return None
    text = str(value).strip()
    return text[:200] or None


def _span_id(span: Span) -> str:
    return format(span.get_span_context().span_id, "016x")


def _default(signature: inspect.Signature, name: str) -> Any:
    param = signature.parameters.get(name)
    return None if param is None or param.default is inspect.Parameter.empty else param.default


def _error(span: Span, exc: BaseException) -> None:
    span.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
    span.set_attribute(sc.ERROR_TYPE, type(exc).__name__)


# ---- model calls ---------------------------------------------------------
class _ModelCall:
    """One traced model call: the guard check, the span, and the totals."""

    def __init__(self, run: Run, opts: dict[str, Any], signature: inspect.Signature, args: tuple, kwargs: dict[str, Any]):
        self.run, self.opts = run, opts
        bound = signature.bind_partial(*args, **kwargs)  # bound once, so the model can be swapped by name or by position
        arguments = bound.arguments
        model_arg = opts["model_arg"]
        given = arguments.get(model_arg) or _default(signature, model_arg)  # passed, or the parameter's default
        bare = bool(opts["provider"]) and ":" not in str(given or "")  # the function takes "claude-opus-5-5", not "anthropic:..."
        self.bare = bare
        requested = run.model_override or given or "unknown"
        prov, _, model = requested.partition(":") if ":" in requested else (opts["provider"] or "unknown", "", requested)
        if run.model_override and model_arg in signature.parameters:
            arguments[model_arg] = self._as_given(run.model_override)  # an earlier downgrade holds for the rest of the run
        param = signature.parameters.get("max_tokens")
        fallback = param.default if param is not None and param.default is not inspect.Parameter.empty else opts["max_tokens"]
        self.max_tokens = arguments.get("max_tokens", fallback)  # the guard's worst case assumes the whole allowance is used
        self.declares_max_tokens = param is not None
        self.system = arguments.get(opts["system_arg"]) or opts["system"]
        self.tools = arguments.get(opts["tools_arg"]) or opts["tools"]
        self.decision = None
        if run.guard is not None:
            counted = opts["count_tokens"](arguments) if opts["count_tokens"] else None
            sent = {"system": self.system, "messages": arguments.get(opts["messages_arg"]), "tools": self.tools}
            decision = self.decision = run.guard.before_model_call(prov, model, sent, self.max_tokens, counted, opts["pricing"])
            if decision.model:
                run.model_override = decision.model
                prov, _, model = decision.model.partition(":")
                if model_arg in signature.parameters:
                    arguments[model_arg] = self._as_given(decision.model)
        self.args, self.kwargs = bound.args, bound.kwargs
        self.provider, self.model, self.arguments = prov, model, arguments
        self.span: Span | None = None
        self.t0 = 0.0

    def _as_given(self, spec: str) -> str:
        """A model to switch to, in the form the function takes: "provider:model", or the bare id with provider= given."""
        return spec.partition(":")[2] if self.bare and ":" in spec else spec

    def start(self) -> Span:
        run, opts = self.run, self.opts
        op = sc.OP_GENERATE_CONTENT if self.provider == "gemini" else sc.OP_CHAT
        attrs = {sc.OPERATION: op, sc.PROVIDER: sc.PROVIDER_VALUES.get(self.provider, self.provider), sc.REQUEST_MODEL: self.model,
                 sc.RUN_ID: run.id, sc.RUN_AGENT: run.agent, sc.STEP: run.steps + 1, **run.labels}
        for key, value in ((sc.BUDGET_USD, getattr(run.budget, "usd", None)), (sc.BUDGET_STEPS, getattr(run.budget, "steps", None))):
            if value is not None:  # the run's own span only arrives at its end; a live view needs the limits sooner
                attrs[key] = value
        if self.declares_max_tokens and isinstance(self.max_tokens, int):
            attrs[sc.REQUEST_MAX_TOKENS] = self.max_tokens
        if self.decision is not None and self.decision.reserved_usd is not None:
            attrs[sc.RESERVED_USD] = round(self.decision.reserved_usd, 8)
        if self.decision is not None and self.decision.input_estimate is not None:
            attrs[sc.RESERVED_INPUT_TOKENS] = self.decision.input_estimate
        self.span = run.tracer.otel.start_span(f"{op} {self.model}", kind=SpanKind.CLIENT, attributes=sc.with_previous(attrs, run.tracer.previous_names))
        if diff := run.take_diff():
            self.span.set_attribute(sc.STATE_DIFF, json.dumps(diff, default=str))
        if run.tracer.capture != "no_content":
            run.tracer.attach(self.span, {
                sc.INPUT_MESSAGES: msg.input_messages(self.arguments.get(opts["messages_arg"])),
                sc.SYSTEM_INSTRUCTIONS: [{"type": "text", "content": self.system}] if isinstance(self.system, str) else self.system,
                sc.TOOL_DEFINITIONS: msg.tool_definitions(self.tools),
            })
        self.t0 = time.monotonic()
        return self.span

    def fail(self, exc: BaseException) -> None:
        if self.run.guard is not None:
            self.run.guard.release(self.decision)
        _error(self.span, exc)
        self.span.end()

    def finish(self, result: Any) -> None:
        run, span = self.run, self.span
        try:
            reply: Reply = from_response(result, self.provider)
            usd, source = cost(reply, self.model, table=run.tracer.price_table, **self.opts["pricing"])
        except BaseException:
            if run.guard is not None:
                run.guard.settle(self.decision, None)  # the call happened but could not be read: count its worst case
            raise
        t = reply.tokens
        hidden_usd = unexplained_max(reply, self.model, table=run.tracer.price_table) if t.unexplained else None
        if run.guard is not None:
            run.guard.settle(self.decision, None if usd is None else usd + (hidden_usd or 0.0))
        if t.unexplained:
            span.set_attribute(sc.UNEXPLAINED_TOKENS, t.unexplained)
            run.unexplained_tokens += t.unexplained
            if hidden_usd is not None:
                span.set_attribute(sc.UNEXPLAINED_MAX_USD, round(hidden_usd, 8))
                run.unexplained_usd += hidden_usd
        span.set_attributes(sc.with_previous({sc.INPUT_TOKENS: t.input, sc.OUTPUT_TOKENS: t.output, sc.CACHE_READ_TOKENS: t.cache_read,
                                              sc.CACHE_WRITE_TOKENS: t.cache_write, sc.REASONING_TOKENS: t.reasoning,
                                              sc.COST_SOURCE: source, sc.COST_KNOWN: usd is not None}, run.tracer.previous_names))
        if reply.response_model:
            span.set_attribute(sc.RESPONSE_MODEL, reply.response_model)
        if reply.response_id:
            span.set_attribute(sc.RESPONSE_ID, reply.response_id)
        if reply.finish_reason:
            span.set_attribute(sc.FINISH_REASONS, [str(reply.finish_reason)])
        if usd is not None:
            span.set_attribute(sc.COST_USD, round(usd, 8))
        if source == "local":
            span.set_attribute(sc.BILLING, "local")
        if run.tracer.capture != "no_content":
            run.tracer.attach(span, {sc.OUTPUT_MESSAGES: msg.output_messages(result, reply.finish_reason)})
        run.steps += 1
        run.input_tokens += t.input
        run.output_tokens += t.output
        if usd is None:
            run.cost_known = False
        else:
            run.cost_usd += usd
        run.ledger.append(LedgerRow(run.steps, "model", self.model, self.t0 - run.started, (time.monotonic() - self.t0) * 1000,
                                    t.input, t.output, usd, run.total_usd, source, _span_id(span)))
        span.end()


def _usage_of(chunk: Any, provider: str) -> bool:
    try:
        reply = from_response(chunk, provider)
    except (TypeError, AttributeError):
        return False
    return reply.tokens.input > 0 or reply.tokens.output > 0


def traced_model(fn: Callable | None = None, *, provider: str | None = None, model_arg: str = "model", messages_arg: str = "messages",
                 tools_arg: str = "tools", system_arg: str = "system", tools: Any = None, system: Any = None, max_tokens: int = 16_000,
                 count_tokens: Callable[[dict[str, Any]], int] | None = None, pricing: dict[str, Any] | None = None):
    """Trace a model call. The function returns an agentllm Response or a provider's raw response.

    The model is named as "provider:model", or as the bare model id with `provider=` given.
    `tools` and `system` describe what the function sends when they are not its arguments.
    `max_tokens` is the fallback for the guard's worst-case estimate when the function has no max_tokens argument.
    `count_tokens(arguments)` returns the exact input tokens (for example from a provider's token-counting
    endpoint); without it the guard over-estimates from the size of what is sent.
    `pricing` says how the calls are billed: {"batch": True}, {"inference_geo": "us"}, {"fast": True},
    {"cache_ttl": "1h"}. The cost and the guard's reservation both use it.
    """
    opts = {"provider": provider, "model_arg": model_arg, "messages_arg": messages_arg, "tools_arg": tools_arg, "system_arg": system_arg,
            "tools": tools, "system": system, "max_tokens": max_tokens, "count_tokens": count_tokens, "pricing": dict(pricing or {})}

    def wrap(func: Callable) -> Callable:
        signature = inspect.signature(func)

        if inspect.isasyncgenfunction(func):
            @functools.wraps(func)
            async def agen_wrapper(*args, **kwargs):
                run = current_run()
                if run is None:
                    async for chunk in func(*args, **kwargs):
                        yield chunk
                    return
                call = _ModelCall(run, opts, signature, args, kwargs)
                span, last = call.start(), None
                try:
                    with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                        async for chunk in func(*call.args, **call.kwargs):
                            if _usage_of(chunk, call.provider):
                                last = chunk
                            yield chunk
                except BaseException as exc:
                    call.fail(exc)
                    raise
                if last is None:
                    call.fail(ValueError("the stream ended without usage"))
                    raise ValueError("the stream ended without a chunk that carries usage; enable usage in the stream options")
                call.finish(last)

            return agen_wrapper

        if inspect.isgeneratorfunction(func):
            @functools.wraps(func)
            def gen_wrapper(*args, **kwargs):
                run = current_run()
                if run is None:
                    return (yield from func(*args, **kwargs))
                call = _ModelCall(run, opts, signature, args, kwargs)
                span, last = call.start(), None
                try:
                    with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                        stream = func(*call.args, **call.kwargs)
                        while True:
                            try:
                                chunk = next(stream)
                            except StopIteration as done:
                                if done.value is not None:
                                    last = done.value  # the full response, returned at the end of the stream
                                break
                            if _usage_of(chunk, call.provider):
                                last = chunk
                            yield chunk
                except BaseException as exc:
                    call.fail(exc)
                    raise
                if last is None:
                    call.fail(ValueError("the stream ended without usage"))
                    raise ValueError("the stream ended without usage; return the final message or enable usage in the stream options")
                call.finish(last)
                return last

            return gen_wrapper

        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args, **kwargs):
                run = current_run()
                if run is None:
                    return await func(*args, **kwargs)
                call = _ModelCall(run, opts, signature, args, kwargs)
                span = call.start()
                try:
                    with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                        result = await func(*call.args, **call.kwargs)
                except BaseException as exc:
                    call.fail(exc)
                    raise
                call.finish(result)
                return result

            return async_wrapper

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            run = current_run()
            if run is None:
                return func(*args, **kwargs)
            call = _ModelCall(run, opts, signature, args, kwargs)
            span = call.start()
            try:
                with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                    result = func(*call.args, **call.kwargs)
            except BaseException as exc:
                call.fail(exc)
                raise
            call.finish(result)
            return result

        return wrapper

    return wrap(fn) if fn is not None else wrap


# ---- tool calls ----------------------------------------------------------
class _ToolCall:
    def __init__(self, run: Run, tool: str, signature: inspect.Signature, call_id_arg: str, takes_call_id: bool, args: tuple, kwargs: dict[str, Any],
                 loop_check: bool = True):
        self.run, self.tool, self.loop_check = run, tool, loop_check
        self.call_id = kwargs.get(call_id_arg) if takes_call_id else kwargs.pop(call_id_arg, None)
        self.args, self.kwargs = args, kwargs
        self.arguments = {k: v for k, v in signature.bind_partial(*args, **kwargs).arguments.items() if k != call_id_arg}
        if run.guard is not None and loop_check:
            run.guard.before_tool_call(tool, self.arguments)

    def start(self) -> Span:
        run = self.run
        attrs = {sc.OPERATION: sc.OP_EXECUTE_TOOL, sc.TOOL_NAME: self.tool, sc.TOOL_TYPE: "function", sc.RUN_ID: run.id, **run.labels}
        if self.call_id:
            attrs[sc.TOOL_CALL_ID] = str(self.call_id)
        self.span = run.tracer.otel.start_span(f"execute_tool {self.tool}", kind=SpanKind.INTERNAL, attributes=attrs)
        run.tracer.attach(self.span, {sc.TOOL_ARGUMENTS: self.arguments})
        self.t0 = time.monotonic()
        return self.span

    def _row(self, detail: str) -> None:
        run = self.run
        run.ledger.append(LedgerRow(run.steps, "tool", self.tool, self.t0 - run.started, (time.monotonic() - self.t0) * 1000,
                                    total_usd=run.total_usd, detail=detail, span_id=_span_id(self.span)))

    def fail(self, exc: BaseException) -> None:
        _error(self.span, exc)
        self.span.add_event(sc.TOOL_EXCEPTION_EVENT, {"exception.type": type(exc).__name__, "exception.message": str(exc)[:500]})
        if self.run.guard is not None and self.loop_check:  # the same failure, again and again, is a loop too
            self.run.guard.after_tool_call(self.tool, self.arguments, {"error": type(exc).__name__, "message": str(exc)})
        self._row(f"error: {exc}")
        self.span.end()

    def finish(self, result: Any) -> None:
        self.run.tracer.attach(self.span, {sc.TOOL_RESULT: result})
        if self.run.guard is not None and self.loop_check:
            self.run.guard.after_tool_call(self.tool, self.arguments, result)
        tracer = self.run.tracer
        shown = json.dumps(tracer.masker(self.arguments), default=str) if tracer.capture != "no_content" else ", ".join(self.arguments)
        self._row(shown[:120])  # the local view follows the same content policy as the spans
        self.span.end()


def traced_tool(fn: Callable | None = None, *, name: str | None = None, call_id_arg: str = "call_id", loop_check: bool = True):
    """Trace a tool. A `call_id=` keyword, if the tool does not take one itself, is recorded and not passed on.

    loop_check=False exempts a tool from loop detection, for a tool that is meant to be
    polled (a job status, a queue) and can rightly answer the same thing many times.
    The run's step, time and money limits still apply to it.
    """

    def wrap(func: Callable) -> Callable:
        tool = name or func.__name__
        signature = inspect.signature(func)
        takes_call_id = call_id_arg in signature.parameters

        def begin(args, kwargs) -> _ToolCall | None:
            run = current_run()
            if run is None:
                if not takes_call_id:
                    kwargs.pop(call_id_arg, None)
                return None
            return _ToolCall(run, tool, signature, call_id_arg, takes_call_id, args, kwargs, loop_check)

        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args, **kwargs):
                call = begin(args, kwargs)
                if call is None:
                    return await func(*args, **kwargs)
                span = call.start()
                try:
                    with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                        result = await func(*call.args, **call.kwargs)
                except Exception as exc:
                    call.fail(exc)
                    raise
                call.finish(result)
                return result

            return async_wrapper

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            call = begin(args, kwargs)
            if call is None:
                return func(*args, **kwargs)
            span = call.start()
            try:
                with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                    result = func(*call.args, **call.kwargs)
            except Exception as exc:
                call.fail(exc)
                raise
            call.finish(result)
            return result

        return wrapper

    return wrap(fn) if fn is not None else wrap
