"""Reading run files and spools: OTLP JSON Lines, one file or a whole folder, while they grow.

A run file (export.JsonLinesExporter) and a disk spool's segments (spool.DiskSpool)
hold the same thing: lines of OTLP JSON, each one an ExportTraceServiceRequest.
This module reads those lines as JSON, without protobuf, so a folder can be read
again every second while runs are still being written.

`Folder` remembers how far it has read each file and, on `refresh()`, reads only
what was appended since. A file that is replaced or truncated is read again from
the start, and a file that disappears takes its spans with it. A line that is not
OTLP JSON is skipped and counted, never fatal: a writer that died part-way through
a line, and a new writer appending after it, leave one such line behind. The last
line of a file is read once it is complete JSON, with or without its newline.

Hidden files and folders (names starting with ".") are skipped, so a spool kept
inside the runs folder for sending to a backend (`runs/.spool/`) is not read twice.
A spool with a destination deletes what it has sent; one with no destination keeps
every span, which makes it a crash-safe local record the viewer can read.
"""

from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HEAD = 256  # bytes compared to notice a file that was replaced under the same name


@dataclass
class SpanData:
    trace_id: str
    span_id: str
    parent_id: str
    name: str
    start_ns: int
    end_ns: int
    attrs: dict[str, Any]
    events: list[dict[str, Any]]
    error: bool


# ---- OTLP JSON ------------------------------------------------------------
# The OTLP specification's JSON: lowerCamelCase names, hex ids, integer enums,
# 64-bit integers as strings. Protobuf's own field names are accepted too.
def _get(d: dict[str, Any], camel: str, default: Any = None) -> Any:
    if camel in d:
        return d[camel]
    snake = "".join("_" + c.lower() if c.isupper() else c for c in camel)
    return d.get(snake, default)


def _value(v: dict[str, Any] | None) -> Any:
    if not v:
        return None
    for key in ("stringValue", "string_value"):
        if key in v:
            return v[key]
    for key in ("boolValue", "bool_value"):
        if key in v:
            return bool(v[key])
    for key in ("intValue", "int_value"):
        if key in v:
            return int(v[key])
    for key in ("doubleValue", "double_value"):
        if key in v:
            return float(v[key])  # also "NaN", "Infinity" and "-Infinity"
    for key in ("arrayValue", "array_value"):
        if key in v:
            return [_value(x) for x in (v[key] or {}).get("values", [])]
    for key in ("kvlistValue", "kvlist_value"):
        if key in v:
            return {kv["key"]: _value(kv.get("value")) for kv in (v[key] or {}).get("values", [])}
    for key in ("bytesValue", "bytes_value"):
        if key in v:
            return base64.b64decode(v[key])
    return None


def _attrs(items: list[dict[str, Any]] | None) -> dict[str, Any]:
    return {kv["key"]: _value(kv.get("value")) for kv in items or ()}


def _is_error(status: dict[str, Any] | None) -> bool:
    code = (status or {}).get("code", 0)
    return code == 2 or code == "STATUS_CODE_ERROR"


def parse_line(line: str | bytes) -> list[tuple[SpanData, dict[str, Any]]]:
    """Every span in one line of OTLP JSON, each with its resource's attributes. Raises ValueError if the
    line is not OTLP JSON."""
    try:
        request = json.loads(line)
        out = []
        for rs in _get(request, "resourceSpans", []):
            resource = _attrs((rs.get("resource") or {}).get("attributes"))
            for ss in _get(rs, "scopeSpans", []):
                for s in ss.get("spans", []):
                    span = SpanData(
                        _get(s, "traceId").lower(), _get(s, "spanId").lower(), (_get(s, "parentSpanId") or "").lower(), s.get("name", ""),
                        int(_get(s, "startTimeUnixNano", 0)), int(_get(s, "endTimeUnixNano", 0)), _attrs(s.get("attributes")),
                        [{"name": e.get("name", ""), "attrs": _attrs(e.get("attributes"))} for e in s.get("events", [])],
                        _is_error(s.get("status")),
                    )
                    out.append((span, resource))
        return out
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ValueError(f"not a line of OTLP JSON ({type(exc).__name__}: {exc})") from None


# ---- one file, read as it grows -----------------------------------------------
@dataclass
class _File:
    inode: int
    head: bytes = b""
    offset: int = 0
    mtime_ns: int = 0
    spans: dict[str, SpanData] = field(default_factory=dict)
    resources: dict[str, dict[str, Any]] = field(default_factory=dict)  # trace id -> resource attributes
    bad_lines: int = 0

    def take(self, chunk: bytes) -> None:
        for line in chunk.split(b"\n"):
            if not line.strip():
                continue
            try:
                found = parse_line(line)
            except ValueError:
                self.bad_lines += 1
                continue
            for span, resource in found:
                self.spans[span.span_id] = span
                self.resources.setdefault(span.trace_id, resource)

    def read_more(self, path: Path) -> bool:
        """Read what was appended since the last call. True if anything new was read."""
        with path.open("rb") as fh:
            if not self.head:
                self.head = fh.read(HEAD)
            fh.seek(self.offset)
            data = fh.read()
        if not data:
            return False
        end = data.rfind(b"\n")
        complete, rest = data[: end + 1], data[end + 1 :]
        before = (len(self.spans), self.bad_lines)
        self.take(complete)
        self.offset += len(complete)
        if rest.strip():
            try:  # a last line with no newline yet: take it once it is whole JSON, or wait for the rest
                found = parse_line(rest)
            except ValueError:
                found = None
            if found is not None:
                self.take(rest)
                self.offset += len(rest)
        return (len(self.spans), self.bad_lines) != before


# ---- a folder (or one file) of run files and spools -----------------------------
class Folder:
    """Every span in a run file, or in every .jsonl file under a folder, de-duplicated by span id."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.version = 0  # goes up whenever something new is read, or a file goes away
        self.spans: dict[str, SpanData] = {}
        self.resources: dict[str, dict[str, Any]] = {}
        self._files: dict[Path, _File] = {}
        self._lock = threading.RLock()

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def files(self) -> list[Path]:
        if self.path.is_file():
            return [self.path]
        if not self.path.is_dir():
            return []
        found = []
        for p in self.path.rglob("*.jsonl"):
            if any(part.startswith(".") for part in p.relative_to(self.path).parts):
                continue
            found.append(p)
        return sorted(found)

    @property
    def bad_lines(self) -> dict[str, int]:
        """Lines that could not be read, per file (relative to the folder)."""
        base = self.path if self.path.is_dir() else self.path.parent
        return {str(p.relative_to(base)): f.bad_lines for p, f in self._files.items() if f.bad_lines}

    def refresh(self) -> bool:
        """Read whatever changed on disk since the last refresh. True if anything did."""
        with self._lock:
            changed = False
            present = set()
            for p in self.files():
                try:
                    st = p.stat()
                except OSError:
                    continue  # removed between listing and reading
                present.add(p)
                f = self._files.get(p)
                if f is not None and (st.st_ino != f.inode or st.st_size < f.offset or not self._same_head(p, f)):
                    f, changed = None, True  # replaced or truncated: read it again from the start
                if f is None:
                    f = self._files[p] = _File(st.st_ino)
                if st.st_size > f.offset or st.st_mtime_ns != f.mtime_ns:
                    try:
                        changed |= f.read_more(p)
                    except OSError:
                        continue
                    f.mtime_ns = st.st_mtime_ns
            for gone in set(self._files) - present:
                del self._files[gone]
                changed = True
            if changed:
                self.version += 1
                self.spans, self.resources = {}, {}
                for f in self._files.values():
                    self.spans.update(f.spans)
                    for trace, resource in f.resources.items():
                        self.resources.setdefault(trace, resource)
            return changed

    @staticmethod
    def _same_head(path: Path, f: _File) -> bool:
        if not f.head:
            return True
        try:
            with path.open("rb") as fh:
                return fh.read(len(f.head)) == f.head
        except OSError:
            return False

    def traces(self) -> dict[str, list[SpanData]]:
        """The spans of each trace, in start order."""
        with self._lock:
            out: dict[str, list[SpanData]] = {}
            for s in sorted(self.spans.values(), key=lambda s: s.start_ns):
                out.setdefault(s.trace_id, []).append(s)
            return out

    def file_of(self, trace_id: str) -> Path | None:
        """The first file (in name order) that holds spans of this trace."""
        with self._lock:
            return next((p for p, f in sorted(self._files.items()) if trace_id in f.resources), None)

    def service(self, trace_id: str) -> str:
        return str(self.resources.get(trace_id, {}).get("service.name", ""))
