"""What tracing adds to each call, measured against the same call untraced.

The model is a stub that returns a ready-made response with usage, so there is
no network and no jitter: the difference between arms is the library's own work.
Each arm makes `calls` calls after a warm-up, `repeats` times; every call is
timed on its own with perf_counter_ns. Process CPU time is also taken per arm,
after flushing, so work done on the exporter's background thread is counted too.

Arms, each adding one thing to the one before:
  untraced         the plain function
  outside a run    decorated, but not inside a run block (the decorator steps aside)
  spans            inside a run: spans with tokens and cost, kept nowhere
  + guard          the budget guard checks every call
  + guard, 100k    the same, with a 100,000-token conversation (the guard sizes what is sent)
  + run file       spans exported in batches to an OTLP JSON Lines file (background thread)
  + disk spool     every span written to disk as it ends, before anything else
  + spool, fsync   the same, forced to the disk on every span
"""

from __future__ import annotations

import gc
import platform
import statistics
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..export import JsonLinesExporter
from ..guard import Budget
from ..llm import AssistantMessage, Response, ToolCall, Usage, UserMessage
from ..spool import DiskSpool
from ..tracer import Tracer, traced_model, traced_tool

RESPONSE = Response(
    message=AssistantMessage("", (ToolCall("call_1", "lookup_order", {"order_id": 4471}),)),
    stop="tool_use", usage=Usage(input_tokens=1_200, output_tokens=80), provider="anthropic", model="claude-opus-5-5", latency_ms=0.0,
    request_id="msg_stub",
)
SHORT = [UserMessage("Where is order 4471?")]
LONG = [UserMessage("x" * 400_000)]  # about 100,000 tokens


def stub_model(messages, model, max_tokens: int = 4_000):
    return RESPONSE


def stub_tool(order_id: int):
    return {"order_id": order_id, "status": "delivered"}


def _time_calls(call: Callable[[int], Any], n: int) -> list[int]:
    out = [0] * n
    clock = time.perf_counter_ns
    for i in range(n):
        t = clock()
        call(i)
        out[i] = clock() - t
    return out


def _arm(name: str, make: Callable[[Path], tuple[Callable[[int], Any], Callable[[], None], Callable[[], None]]], calls: int, warmup: int,
         repeats: int) -> dict[str, Any]:
    samples: list[int] = []
    cpu = 0.0
    for _ in range(repeats):
        with tempfile.TemporaryDirectory() as d:
            call, enter, leave = make(Path(d))
            enter()
            _time_calls(call, warmup)
            gc.collect()
            gc.disable()
            c0 = time.process_time()
            samples += _time_calls(call, calls)
            leave()  # flushes and shuts down, so background export work is inside the CPU figure
            cpu += time.process_time() - c0
            gc.enable()
    samples.sort()
    return {"arm": name, "calls": len(samples), "median_us": statistics.median(samples) / 1000,
            "p99_us": samples[int(len(samples) * 0.99)] / 1000, "cpu_us_per_call": cpu / (calls * repeats) * 1e6}


def _traced(processor_factory: Callable[[Path], dict[str, Any]], budget: Budget | None, messages: list, tool: bool):
    def make(d: Path):
        tracer = Tracer("overhead", keep_in_memory=False, **processor_factory(d))
        model = traced_model(stub_model, provider="anthropic")
        lookup = traced_tool(stub_tool, name="lookup_order")
        ctx = tracer.run("overhead", budget=budget)

        def call(i: int):
            if tool:
                return lookup(order_id=i)  # different arguments every time, so loop detection never fires
            return model(messages, "claude-opus-5-5")

        return call, ctx.__enter__, lambda: (ctx.__exit__(None, None, None), tracer.shutdown())

    return make


def measure(calls: int = 10_000, warmup: int = 1_000, repeats: int = 5) -> dict[str, Any]:
    roomy = Budget(usd=1e9, tokens=10**15, steps=10**9, repeated_calls=4)
    nothing = lambda d: {}  # noqa: E731
    run_file = lambda d: {"exporter": JsonLinesExporter(d / "run.jsonl")}  # noqa: E731
    spool = lambda d: {"processor": DiskSpool(d / "spool")}  # noqa: E731
    spool_fsync = lambda d: {"processor": DiskSpool(d / "spool", fsync=True)}  # noqa: E731

    def plain(model: bool):
        def make(d: Path):
            fn = (lambda i: stub_model(SHORT, "claude-opus-5-5")) if model else (lambda i: stub_tool(i))
            return fn, lambda: None, lambda: None
        return make

    def outside(model: bool):
        def make(d: Path):
            m = traced_model(stub_model, provider="anthropic")
            t = traced_tool(stub_tool, name="lookup_order")
            fn = (lambda i: m(SHORT, "claude-opus-5-5")) if model else (lambda i: t(order_id=i))
            return fn, lambda: None, lambda: None
        return make

    model_arms = [
        ("untraced", plain(True)), ("outside a run", outside(True)), ("spans", _traced(nothing, None, SHORT, False)),
        ("+ guard", _traced(nothing, roomy, SHORT, False)), ("+ guard, 100k-token conversation", _traced(nothing, roomy, LONG, False)),
        ("+ run file", _traced(run_file, roomy, SHORT, False)), ("+ disk spool", _traced(spool, roomy, SHORT, False)),
        ("+ spool, fsync", _traced(spool_fsync, roomy, SHORT, False)),
    ]
    tool_arms = [("untraced", plain(False)), ("spans", _traced(nothing, None, SHORT, True)), ("+ guard", _traced(nothing, roomy, SHORT, True)),
                 ("+ disk spool", _traced(spool, roomy, SHORT, True))]
    results: dict[str, Any] = {"calls_per_arm": calls, "repeats": repeats, "warmup": warmup, "model_calls": [], "tool_calls": []}
    for name, make in model_arms:
        n = calls if "100k" not in name and "fsync" not in name else max(calls // 10, 100)  # the slow arms need fewer calls for a stable median
        results["model_calls"].append(_arm(name, make, n, min(warmup, n), repeats))
    for name, make in tool_arms:
        results["tool_calls"].append(_arm(name, make, calls, warmup, repeats))
    for group in ("model_calls", "tool_calls"):
        base = results[group][0]["median_us"]
        for row in results[group]:
            row["added_median_us"] = row["median_us"] - base
    results["timer_resolution_ns"] = time.get_clock_info("perf_counter").resolution * 1e9
    results["python"] = platform.python_version()
    return results
