"""Stage 5: a run with the backend switched off loses no spans, and neither does a crash."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest
from receiver import Receiver
from agent_tracer.sample.runaways import endless_steps
from agent_tracer.sample.agent import run_agent, search

from agent_tracer import export
from agent_tracer.spool import DiskSpool
from agent_tracer.tracer import Tracer

OPUS = "anthropic:claude-opus-5-5"


@pytest.fixture
def backend():
    r = Receiver()
    yield r
    r.close()


def ids(tracer):
    return {format(s.context.span_id, "016x") for s in tracer.finished_spans()}


def test_switching_the_backend_off_and_on_during_a_run_loses_nothing(backend, tmp_path):
    spool = DiskSpool(tmp_path, export.otlp(backend.url), interval=0.01, max_backoff=0.05, batch_size=5)
    tracer = Tracer("t", processor=spool)
    with tracer.run("agent"):
        for i in range(60):
            backend.status = 503 if 10 <= i < 40 else 200  # down for the middle half of the run
            search(query=f"q{i}")
            time.sleep(0.002)
    backend.status = 200
    assert spool.force_flush(10_000)
    assert backend.span_ids() == ids(tracer) and len(ids(tracer)) == 61
    assert spool.sender.failures > 0  # the outage was real
    tracer.shutdown()


def test_an_outage_longer_than_the_sdk_queue_loses_nothing(backend, tmp_path):
    backend.status = 503
    spool = DiskSpool(tmp_path, export.otlp(backend.url), interval=0.01, max_backoff=0.05, batch_size=512)
    tracer = Tracer("t", processor=spool, keep_in_memory=True)
    with tracer.run("agent"):
        for i in range(5_000):  # BatchSpanProcessor would drop everything past 2,048 waiting spans
            search(query=f"q{i}")
    assert spool.pending() == 5_001 and backend.spans() == []
    backend.status = 200
    assert spool.force_flush(60_000)
    assert backend.span_ids() == ids(tracer)
    tracer.shutdown()


def test_a_crashed_process_loses_no_finished_span(backend, tmp_path):
    child = Path(__file__).with_name("crash_child.py")
    out = subprocess.run([sys.executable, str(child), str(tmp_path), backend.url, "40"], capture_output=True, text=True, timeout=120)
    assert out.returncode == 9, out.stderr
    finished = set(out.stdout.split())
    assert len(finished) >= 70  # 39 tool calls and 40 model calls ended before the crash
    before_restart = backend.span_ids()
    assert before_restart < finished  # some were sent before the crash, not all

    spool = DiskSpool(tmp_path, export.otlp(backend.url), interval=0.01)  # the next process picks up what was left
    assert spool.force_flush(30_000)
    assert finished <= backend.span_ids()  # every span that ended before the crash arrived
    spool.shutdown()


def test_a_restart_does_not_send_again_what_was_already_sent(backend, tmp_path):
    spool = DiskSpool(tmp_path, export.otlp(backend.url), interval=0.01)
    tracer = Tracer("t", processor=spool)
    with tracer.run("agent"):
        run_agent("go", endless_steps(), model=OPUS, max_turns=5)
    tracer.shutdown()
    sent = len(backend.spans())
    again = DiskSpool(tmp_path, export.otlp(backend.url), interval=0.01)
    assert again.force_flush(5_000)
    again.shutdown()
    assert len(backend.spans()) == sent


def test_segments_rotate_and_are_removed_once_sent(backend, tmp_path):
    spool = DiskSpool(tmp_path, export.otlp(backend.url), interval=0.01, segment_bytes=4_000)
    tracer = Tracer("t", processor=spool)
    with tracer.run("agent"):
        for i in range(80):
            search(query=f"q{i}")
    assert spool.force_flush(10_000)
    deadline = time.monotonic() + 5
    while len(spool.segments()) > 1 and time.monotonic() < deadline:
        spool.sender.wake.set()
        time.sleep(0.05)
    assert len(spool.segments()) == 1  # only the one still being written
    assert backend.span_ids() == ids(tracer)
    tracer.shutdown()
