"""Run a traced agent that dies part-way through, as a separate process.

    python crash_child.py <spool dir> <backend url> <die at tool call>

Prints the id of every span the moment it has ended (after the spool has
written it), then kills itself with os._exit, which skips every cleanup: no
flush, no shutdown, no atexit.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult  # noqa: E402
from agent_tracer.sample.runaways import endless_steps  # noqa: E402
from agent_tracer.sample.agent import run_agent  # noqa: E402

import agent_tracer.sample.agent as sample_agent  # noqa: E402
from agent_tracer import export  # noqa: E402
from agent_tracer.spool import DiskSpool  # noqa: E402
from agent_tracer.tracer import Tracer  # noqa: E402


class PrintIds(SpanExporter):
    def export(self, spans):
        for s in spans:
            print(format(s.context.span_id, "016x"), flush=True)
        return SpanExportResult.SUCCESS


def main() -> None:
    directory, url, die_at = sys.argv[1], sys.argv[2], int(sys.argv[3])
    calls = {"n": 0}
    original = sample_agent.IMPL["search"]

    def search(**kwargs):
        calls["n"] += 1
        if calls["n"] == die_at:
            os._exit(9)
        return original(**kwargs)

    sample_agent.IMPL["search"] = search
    spool = DiskSpool(directory, export.otlp(url), interval=0.01, batch_size=7)
    tracer = Tracer("crash", PrintIds(), processor=spool, keep_in_memory=False, batch=False)
    with tracer.run("agent"):
        run_agent("go", endless_steps(), model="anthropic:claude-opus-5-5", max_turns=1000)


if __name__ == "__main__":
    main()
