"""How many spans reach the backend when it goes away, or when the agent's process dies.

Two ways of exporting are compared under the same conditions:
  batch   the OpenTelemetry SDK's BatchSpanProcessor (an in-memory queue of 2,048
          spans, exporting every 5 seconds) with an OTLP/HTTP exporter that retries
  spool   agent_tracer.spool.DiskSpool: each span on disk as it ends, sent from disk

Scenarios:
  outage     1,000 steps, 20 ms apart; the backend is down from step 200 to step 700
  long       5,000 spans while the backend is down, more than the SDK queue holds; then it returns
  crash      the agent process is killed (os._exit) at step 300 of a run; a new process starts

Spans are counted by span id: emitted (ended in the agent), received (distinct at the
backend), lost, and duplicated (received more than once, which at-least-once delivery allows).
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from ..export import HttpExporter, otlp
from ..sample import agent as sample
from ..spool import DiskSpool
from ..tracer import Tracer
from .receiver import Receiver


def _ids(tracer: Tracer) -> set[str]:
    return {format(s.context.span_id, "016x") for s in tracer.finished_spans()}


def _tally(emitted: set[str], backend: Receiver, drained_s: float | None = None) -> dict[str, Any]:
    counts = Counter(s.span_id.hex() for s in backend.spans())
    received = set(counts) & emitted
    return {"emitted": len(emitted), "received": len(received), "lost": len(emitted - received),
            "duplicated": sum(c - 1 for i, c in counts.items() if c > 1 and i in emitted), "drain_seconds": drained_s}


def _make(arm: str, backend: Receiver, directory: Path) -> tuple[Tracer, DiskSpool | None]:
    if arm == "spool":
        spool = DiskSpool(directory, otlp(backend.url), interval=0.05, max_backoff=1.0)
        return Tracer("lost", processor=spool), spool
    return Tracer("lost", HttpExporter(otlp(backend.url), retries=3, backoff=0.5)), None


def _settle(arm: str, tracer: Tracer, spool: DiskSpool | None, backend: Receiver, emitted: set[str], timeout: float = 60) -> float:
    """Seconds from the backend being back to every span being there (or the timeout)."""
    t0 = time.monotonic()
    if spool is not None:
        spool.force_flush(int(timeout * 1000))
    else:
        tracer.flush()
    while time.monotonic() - t0 < timeout and not emitted <= backend.span_ids():
        time.sleep(0.05)
        if arm == "batch":
            break  # what the SDK has not delivered by now, it has dropped
    return round(time.monotonic() - t0, 2)


def outage(arm: str, steps: int = 1_000, down: tuple[int, int] = (200, 700), step_s: float = 0.02) -> dict[str, Any]:
    backend = Receiver()
    with tempfile.TemporaryDirectory() as d:
        tracer, spool = _make(arm, backend, Path(d))
        with tracer.run("agent"):
            for i in range(steps):
                backend.status = 503 if down[0] <= i < down[1] else 200
                sample.search(query=f"q{i}")
                time.sleep(step_s)
        backend.status = 200
        emitted = _ids(tracer)
        drained = _settle(arm, tracer, spool, backend, emitted)
        result = _tally(emitted, backend, drained)
        tracer.shutdown()
    backend.close()
    return result


def long_outage(arm: str, spans: int = 5_000) -> dict[str, Any]:
    backend = Receiver()
    backend.status = 503
    with tempfile.TemporaryDirectory() as d:
        tracer, spool = _make(arm, backend, Path(d))
        with tracer.run("agent"):
            for i in range(spans):
                sample.search(query=f"q{i}")
        time.sleep(1)
        backend.status = 200
        emitted = _ids(tracer)
        drained = _settle(arm, tracer, spool, backend, emitted)
        result = _tally(emitted, backend, drained)
        tracer.shutdown()
    backend.close()
    return result


def crash(arm: str, die_at: int = 300, step_ms: float = 5.0) -> dict[str, Any]:
    backend = Receiver()
    with tempfile.TemporaryDirectory() as d:
        out = subprocess.run([sys.executable, "-m", "agent_tracer.measure.crash_child", d, backend.url, str(die_at), arm, str(step_ms)],
                             capture_output=True, text=True, timeout=600)
        emitted = set(out.stdout.split())
        before = len(backend.span_ids() & emitted)
        drained = None
        if arm == "spool":  # the next process on the same spool sends what the dead one left
            spool = DiskSpool(d, otlp(backend.url), interval=0.05)
            t0 = time.monotonic()
            spool.force_flush(60_000)
            drained = round(time.monotonic() - t0, 2)
            spool.shutdown()
        result = _tally(emitted, backend, drained)
        result["received_before_the_crash"] = before
        result["exit_code"] = out.returncode
    backend.close()
    return result


def measure() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, fn in (("outage", outage), ("long", long_outage), ("crash", crash)):
        out[name] = {arm: fn(arm) for arm in ("batch", "spool")}
    return out
