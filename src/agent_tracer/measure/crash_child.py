"""Run a traced agent that dies part-way through, as a separate process.

    python -m agent_tracer.measure.crash_child <spool dir> <backend url> <die at tool call> [spool|batch] [step ms]

Prints the id of every span the moment it has ended (after the exporter under
test has been handed it), then kills itself with os._exit, which skips every
cleanup: no flush, no shutdown, no atexit. `spool` writes each span to disk
first; `batch` is the SDK's in-memory BatchSpanProcessor, for comparison.
"""

from __future__ import annotations

import os
import sys
import time

from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from agent_tracer import export
from agent_tracer.sample import agent as sample
from agent_tracer.sample.runaways import endless_steps
from agent_tracer.spool import DiskSpool
from agent_tracer.tracer import Tracer


class PrintIds(SpanExporter):
    def export(self, spans):
        for s in spans:
            print(format(s.context.span_id, "016x"), flush=True)
        return SpanExportResult.SUCCESS


def main() -> None:
    directory, url, die_at = sys.argv[1], sys.argv[2], int(sys.argv[3])
    arm = sys.argv[4] if len(sys.argv) > 4 else "spool"
    step_s = (float(sys.argv[5]) if len(sys.argv) > 5 else 0.0) / 1000
    calls = {"n": 0}
    original = sample.IMPL["search"]

    def search(**kwargs):
        calls["n"] += 1
        if calls["n"] == die_at:
            os._exit(9)
        if step_s:
            time.sleep(step_s)
        return original(**kwargs)

    sample.IMPL["search"] = search
    if arm == "spool":
        tracer = Tracer("crash", processor=DiskSpool(directory, export.otlp(url), interval=0.01, batch_size=7), keep_in_memory=False)
    else:
        tracer = Tracer("crash", export.HttpExporter(export.otlp(url)), keep_in_memory=False)
    # The id printer comes after the exporter under test, so an id is printed only once that exporter has the span.
    tracer.provider.add_span_processor(SimpleSpanProcessor(PrintIds()))
    with tracer.run("agent"):
        sample.run_agent("go", endless_steps(), model="anthropic:claude-opus-5-5", max_turns=100_000)


if __name__ == "__main__":
    main()
