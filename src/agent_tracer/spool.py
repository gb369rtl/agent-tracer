"""A write-ahead spool: every span is on disk the moment it ends, and is sent from disk.

The SDK's BatchSpanProcessor keeps spans in memory: it drops them once 2,048
are waiting, and loses whatever it holds if the process dies. DiskSpool is a
SpanProcessor that appends each finished span, as one line of OTLP JSON, to a
segment file before doing anything else. A background sender reads the
segments in order, posts complete lines in batches, and records how far it got
in a checkpoint file, written atomically. If the backend is down it waits and
retries, with no limit on time or size other than the disk. If the process dies,
the next DiskSpool on the same directory sends what was left.

Delivery is at least once: a crash between a successful post and the checkpoint
write sends that batch again. Backends keyed on span id (Langfuse) absorb the
repeat; the lost-span test counts distinct span ids.

Writes are flushed to the operating system on every span, which survives the
process being killed. fsync=True also survives the machine losing power, at a
cost per span that the overhead measurement reports.

One spool directory belongs to one process at a time.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import httpx
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor

from .export import Destination, encode, from_json_line, to_json_line

CHECKPOINT = "checkpoint.json"


class DiskSpool(SpanProcessor):
    def __init__(self, directory: str | Path, destination: Destination | None = None, *, batch_size: int = 256,
                 interval: float = 0.5, max_backoff: float = 30.0, fsync: bool = False, segment_bytes: int = 8 * 1024 * 1024):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fsync, self.segment_bytes = fsync, segment_bytes
        self._lock = threading.Lock()
        self._open_segment()
        self.sender = _Sender(self, destination, batch_size, interval, max_backoff) if destination else None

    # ---- writing -----------------------------------------------------
    def _open_segment(self) -> None:
        self.segment = self.dir / f"spool-{time.time_ns():020d}-{os.getpid()}.jsonl"
        self._file = self.segment.open("ab")
        self._size = 0

    def on_start(self, span, parent_context=None) -> None:
        pass

    def on_end(self, span: ReadableSpan) -> None:
        line = (to_json_line(encode([span])) + "\n").encode("utf-8")
        with self._lock:
            self._file.write(line)
            self._file.flush()
            if self.fsync:
                os.fsync(self._file.fileno())
            self._size += len(line)
            if self._size >= self.segment_bytes:
                self._file.close()
                self._open_segment()

    def segments(self) -> list[Path]:
        return sorted(self.dir.glob("spool-*.jsonl"))

    def pending(self) -> int:
        """Spans written but not yet confirmed sent."""
        cp = _read_checkpoint(self.dir)
        count = 0
        for seg in self.segments():
            if cp and seg.name < cp["segment"]:
                continue
            data = _read(seg)
            start = cp["offset"] if cp and seg.name == cp["segment"] else 0
            count += data[start:].count(b"\n")
        return count

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        if self.sender is None:
            return True
        deadline = time.monotonic() + timeout_millis / 1000
        self.sender.wake.set()
        while time.monotonic() < deadline:
            if self.pending() == 0:
                return True
            time.sleep(0.05)
        return False

    def shutdown(self) -> None:
        if self.sender is not None:
            self.force_flush(5_000)
            self.sender.stop()
        with self._lock:
            self._file.close()


def _read(segment: Path) -> bytes:
    """A segment's bytes, or none if the sender has just removed it (sent and retired)."""
    try:
        return segment.read_bytes()
    except FileNotFoundError:
        return b""


def _read_checkpoint(directory: Path) -> dict | None:
    for _ in range(50):
        try:
            return json.loads((directory / CHECKPOINT).read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        except PermissionError:  # Windows: being replaced by the sender this instant
            time.sleep(0.002)
    return None


def _write_checkpoint(directory: Path, segment: str, offset: int) -> None:
    tmp = directory / (CHECKPOINT + ".tmp")
    tmp.write_text(json.dumps({"segment": segment, "offset": offset}), encoding="utf-8")
    for attempt in range(50):
        try:
            os.replace(tmp, directory / CHECKPOINT)
            return
        except PermissionError:  # Windows will not replace a file another thread has open for reading
            if attempt == 49:
                raise
            time.sleep(0.002)


class _Sender:
    def __init__(self, spool: DiskSpool, destination: Destination, batch_size: int, interval: float, max_backoff: float):
        self.spool, self.destination = spool, destination
        self.batch_size, self.interval, self.max_backoff = batch_size, interval, max_backoff
        self.sent = 0
        self.failures = 0
        self.torn = 0
        self.wake = threading.Event()
        self._stop = threading.Event()
        self.client = httpx.Client()
        self.thread = threading.Thread(target=self._loop, name="agent-tracer-spool", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.wake.set()
        self.thread.join(timeout=5)
        self.client.close()

    def _next_batch(self) -> tuple[Path, int, list[bytes]] | None:
        """The next complete lines after the checkpoint, and the offset just past them."""
        cp = _read_checkpoint(self.spool.dir)
        for seg in self.spool.segments():
            if cp and seg.name < cp["segment"]:
                self._retire(seg)  # wholly sent earlier
                continue
            start = cp["offset"] if cp and seg.name == cp["segment"] else 0
            data = _read(seg)[start:]
            end = data.rfind(b"\n")
            if end < 0:
                if seg != self.spool.segment:
                    # Fully sent, or left by a process that died part-way through writing its last line
                    # (that span never finished being written, so it was never on disk to lose).
                    self.torn += 1 if data else 0
                    self._retire(seg)
                continue
            lines = data[: end + 1].splitlines(keepends=True)[: self.batch_size]
            return seg, start + sum(len(x) for x in lines), lines
        return None

    def _retire(self, seg: Path) -> None:
        try:
            seg.unlink()
        except OSError:
            pass  # still open on Windows, or already gone; tried again next pass

    def _loop(self) -> None:
        backoff = self.interval
        while not self._stop.is_set():
            batch = self._next_batch()
            if batch is None:
                self.wake.wait(self.interval)
                self.wake.clear()
                continue
            seg, offset, lines = batch
            request = ExportTraceServiceRequest()
            for line in lines:
                request.MergeFrom(from_json_line(line.decode("utf-8")))
            try:
                self.destination.post(request, self.client)
            except (ConnectionError, httpx.HTTPError):
                self.failures += 1
                self.wake.wait(backoff)
                self.wake.clear()
                backoff = min(backoff * 2, self.max_backoff)
                continue
            _write_checkpoint(self.spool.dir, seg.name, offset)
            self.sent += len(lines)
            backoff = self.interval
