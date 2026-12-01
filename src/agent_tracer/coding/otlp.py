"""Imported runs written as OTLP JSON Lines: the run files the viewer, `agent-tracer show` and every backend read.

Ids come from the content (a session id, a message id, a tool call id), so importing the same session twice, or on
two machines, gives the same spans, and the viewer's de-duplication by span id merges them. The in-browser importer
(web/sessions.js) builds the same ids and the same lines.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

SCOPE = {"name": "agent-tracer.import", "version": "1"}
PER_LINE = 500  # spans per line, so one long session is not one enormous line


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def trace_id(*parts: str) -> str:
    return digest(":".join(parts))[:32]


def span_id(trace: str, *parts: str) -> str:
    return digest(":".join((trace, *parts)))[:16]


class Double(float):
    """A number written as a double even when it is whole (a cost of exactly $0.0)."""


@dataclass
class Span:
    trace: str
    span: str
    parent: str
    name: str
    start_ns: int
    end_ns: int
    attrs: dict[str, Any] = field(default_factory=dict)
    error: bool = False


@dataclass
class Trace:
    trace: str
    resource: dict[str, Any]
    spans: list[Span]


def _value(v: Any) -> dict[str, Any]:
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, Double) or isinstance(v, float):
        return {"doubleValue": float(v)}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [_value(x) for x in v]}}
    return {"stringValue": str(v)}


def _attrs(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _value(v)} for k, v in attrs.items() if v is not None]


def lines(traces: list[Trace]) -> list[str]:
    """Each trace's spans as OTLP/HTTP JSON requests, one per line, at most PER_LINE spans each."""
    out = []
    for t in traces:
        resource = {"attributes": _attrs(t.resource)}
        for at in range(0, len(t.spans), PER_LINE):
            spans = [{"traceId": s.trace, "spanId": s.span, **({"parentSpanId": s.parent} if s.parent else {}), "name": s.name, "kind": 1,
                      "startTimeUnixNano": str(s.start_ns), "endTimeUnixNano": str(s.end_ns), "attributes": _attrs(s.attrs),
                      "status": {"code": 2} if s.error else {}} for s in t.spans[at:at + PER_LINE]]
            out.append(json.dumps({"resourceSpans": [{"resource": resource, "scopeSpans": [{"scope": SCOPE, "spans": spans}]}]},
                                  ensure_ascii=False, separators=(",", ":")))
    return out
