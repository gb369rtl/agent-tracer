"""Where spans go: any OTLP/HTTP backend, Langfuse, or a run file on disk.

Spans are encoded once as an OTLP ExportTraceServiceRequest. The same request
becomes a protobuf body for a backend, or one line of OTLP JSON for a file (the
OpenTelemetry file format, which trajectory-gate reads to turn a run into a
test case).

Vendor-specific attributes are added here, on the way out, and never on the
spans themselves: the spans stay plain OpenTelemetry, and each destination gets
what it understands. Langfuse is the one that needs help: it has no standard
cost attribute to read, so cost is copied into langfuse.observation.cost_details
and model calls are marked as generations. The run's user, tags and customer are
copied to langfuse.user.id, langfuse.trace.tags and langfuse.trace.metadata.customer.
"""

from __future__ import annotations

import base64
import json
import math
import os
import threading
import time
from collections import abc
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from google.protobuf import json_format
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from . import semconv as sc

Mapping = Callable[[ExportTraceServiceRequest], None]


# ---- encoding ------------------------------------------------------------
def encode(spans: Sequence[ReadableSpan]) -> ExportTraceServiceRequest:
    return encode_spans(spans)


_ID_KEYS = ("traceId", "spanId", "parentSpanId")


def _ids(obj: Any, convert: Callable[[str], str]) -> Any:
    """Rewrite trace and span ids wherever they occur (spans and their links)."""
    if isinstance(obj, dict):
        return {k: convert(v) if k in _ID_KEYS and isinstance(v, str) and v else _ids(v, convert) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_ids(x, convert) for x in obj]
    return obj


def to_json_line(request: ExportTraceServiceRequest) -> str:
    """OTLP JSON as the OTLP specification defines it, which differs from protobuf's own JSON mapping in two
    ways: trace and span ids are hex strings, not base64, and enums are integers, not names."""
    data = json_format.MessageToDict(request, use_integers_for_enums=True)
    return json.dumps(_ids(data, lambda v: base64.b64decode(v).hex()), separators=(",", ":"))


def from_json_line(line: str) -> ExportTraceServiceRequest:
    data = _ids(json.loads(line), lambda v: base64.urlsafe_b64encode(bytes.fromhex(v)).decode())  # protobuf parses bytes as URL-safe base64
    return json_format.ParseDict(data, ExportTraceServiceRequest())


# ---- OTLP JSON straight from the spans ------------------------------------
# The SDK's protobuf encoder and protobuf's JSON conversion are pure Python and cost
# about 150 microseconds per span together. The disk spool writes every span on the
# agent's own thread, so it builds the same OTLP JSON directly, field for field as the
# SDK encoder does (a test holds the two equal).
def _any(v: Any) -> dict[str, Any]:
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v if math.isfinite(v) else ("NaN" if math.isnan(v) else ("Infinity" if v > 0 else "-Infinity"))}
    if isinstance(v, (bytes, bytearray)):
        return {"bytesValue": base64.b64encode(bytes(v)).decode()}
    if isinstance(v, abc.Mapping):
        return {"kvlistValue": {"values": [{"key": str(k), "value": _any(x)} for k, x in v.items()]}}
    if isinstance(v, abc.Sequence):
        return {"arrayValue": {"values": [_any(x) for x in v]}}
    return {"stringValue": str(v)}


def _kvs(attributes: Any) -> list[dict[str, Any]]:
    return [{"key": k, "value": _any(v)} for k, v in (attributes or {}).items()]


def _flags(parent: Any) -> int:
    return 0x100 | (0x200 if parent is not None and parent.is_remote else 0)  # as the SDK encoder sets them


def _span_json(s: ReadableSpan) -> dict[str, Any]:
    ctx = s.get_span_context()
    out: dict[str, Any] = {"traceId": format(ctx.trace_id, "032x"), "spanId": format(ctx.span_id, "016x")}
    if ctx.trace_state:
        out["traceState"] = ",".join(f"{k}={v}" for k, v in ctx.trace_state.items())
    if s.parent is not None:
        out["parentSpanId"] = format(s.parent.span_id, "016x")
    out.update(name=s.name, kind=s.kind.value + 1, startTimeUnixNano=str(s.start_time), endTimeUnixNano=str(s.end_time))
    if s.attributes:
        out["attributes"] = _kvs(s.attributes)
    if s.dropped_attributes:
        out["droppedAttributesCount"] = s.dropped_attributes
    if s.events:
        events = []
        for e in s.events:
            ev: dict[str, Any] = {"timeUnixNano": str(e.timestamp), "name": e.name}
            if e.attributes:
                ev["attributes"] = _kvs(e.attributes)
            if e.dropped_attributes:
                ev["droppedAttributesCount"] = e.dropped_attributes
            events.append(ev)
        out["events"] = events
    if s.dropped_events:
        out["droppedEventsCount"] = s.dropped_events
    if s.links:
        out["links"] = [{"traceId": format(link.context.trace_id, "032x"), "spanId": format(link.context.span_id, "016x"),
                         **({"attributes": _kvs(link.attributes)} if link.attributes else {}), "flags": _flags(link.context)} for link in s.links]
    if s.dropped_links:
        out["droppedLinksCount"] = s.dropped_links
    status: dict[str, Any] = {}
    if s.status.description:
        status["message"] = s.status.description
    if s.status.status_code.value:
        status["code"] = s.status.status_code.value
    out["status"] = status
    out["flags"] = _flags(s.parent)
    return out


def spans_to_json_line(spans: Sequence[ReadableSpan]) -> str:
    """One line of OTLP JSON for these spans, grouped by resource and scope as the SDK encoder groups them."""
    groups: dict[int, tuple[Any, dict[int, tuple[Any, list[dict[str, Any]]]]]] = {}
    for s in spans:
        res = groups.setdefault(id(s.resource), (s.resource, {}))
        res[1].setdefault(id(s.instrumentation_scope), (s.instrumentation_scope, []))[1].append(_span_json(s))
    resource_spans = []
    for resource, scopes in groups.values():
        scope_spans = []
        for scope, items in scopes.values():
            entry: dict[str, Any] = {}
            if scope is not None:
                sc_json: dict[str, Any] = {"name": scope.name}
                if scope.version:
                    sc_json["version"] = scope.version
                if scope.attributes:
                    sc_json["attributes"] = _kvs(scope.attributes)
                entry["scope"] = sc_json
            entry["spans"] = items
            if scope is not None and scope.schema_url:
                entry["schemaUrl"] = scope.schema_url
            scope_spans.append(entry)
        rs: dict[str, Any] = {"resource": {"attributes": _kvs(resource.attributes)} if resource.attributes else {}, "scopeSpans": scope_spans}
        if resource.schema_url:
            rs["schemaUrl"] = resource.schema_url
        resource_spans.append(rs)
    return json.dumps({"resourceSpans": resource_spans}, separators=(",", ":"), ensure_ascii=False)


def span_ids(request: ExportTraceServiceRequest) -> list[str]:
    return [s.span_id.hex() for rs in request.resource_spans for ss in rs.scope_spans for s in ss.spans]


def _attr(span: Any, key: str) -> Any:
    for kv in span.attributes:
        if kv.key == key:
            v = kv.value
            return getattr(v, v.WhichOneof("value")) if v.WhichOneof("value") else None
    return None


def _set(span: Any, key: str, value: str) -> None:
    span.attributes.append(KeyValue(key=key, value=AnyValue(string_value=value)))


def _copy(span: Any, source: str, target: str) -> None:
    """Copy an attribute (any type, string arrays too) under another name."""
    for kv in list(span.attributes):
        if kv.key == source:
            copied = KeyValue(key=target)
            copied.value.CopyFrom(kv.value)
            span.attributes.append(copied)
            return


# ---- Langfuse ------------------------------------------------------------
def langfuse_mapping(request: ExportTraceServiceRequest) -> None:
    """Add the attributes Langfuse reads, so it shows this library's cost instead of recomputing its own."""
    for rs in request.resource_spans:
        for ss in rs.scope_spans:
            for span in ss.spans:
                op = _attr(span, sc.OPERATION)
                run_id = _attr(span, sc.RUN_ID)
                if run_id:
                    _set(span, "langfuse.session.id", str(run_id))
                # who the run is for, on every span, as Langfuse recommends, so it can filter and add up by them
                _copy(span, sc.USER_ID, "langfuse.user.id")
                _copy(span, sc.TAGS, "langfuse.trace.tags")
                _copy(span, sc.CUSTOMER_ID, "langfuse.trace.metadata.customer")
                if op in (sc.OP_CHAT, sc.OP_GENERATE_CONTENT):
                    _set(span, "langfuse.observation.type", "generation")
                    usd = _attr(span, sc.COST_USD)
                    if usd is not None:
                        _set(span, "langfuse.observation.cost_details", json.dumps({"total": usd}))
                elif op == sc.OP_EXECUTE_TOOL:
                    _set(span, "langfuse.observation.type", "tool")
                elif op == sc.OP_INVOKE_AGENT:
                    _set(span, "langfuse.observation.type", "agent")
                    _set(span, "langfuse.trace.name", str(_attr(span, sc.AGENT_NAME) or "agent"))


# ---- destinations --------------------------------------------------------
@dataclass
class Destination:
    """An OTLP/HTTP endpoint for traces, with its headers and its vendor mapping."""

    name: str
    endpoint: str  # the full traces URL, ending in /v1/traces
    headers: dict[str, str] = field(default_factory=dict)
    mapping: Mapping | None = None
    timeout: float = 10.0

    def __repr__(self) -> str:  # never print credentials
        return f"Destination({self.name!r}, {self.endpoint!r})"

    def body(self, request: ExportTraceServiceRequest) -> bytes:
        if self.mapping is not None:
            copy = ExportTraceServiceRequest()
            copy.CopyFrom(request)
            self.mapping(copy)
            request = copy
        return request.SerializeToString()

    def post(self, request: ExportTraceServiceRequest, client: httpx.Client | None = None) -> None:
        """Send one request. Raises on any failure, so the caller decides whether to retry."""
        headers = {"Content-Type": "application/x-protobuf", **self.headers}
        if client is not None:
            response = client.post(self.endpoint, content=self.body(request), headers=headers, timeout=self.timeout)
        else:
            response = httpx.post(self.endpoint, content=self.body(request), headers=headers, timeout=self.timeout)
        if response.status_code >= 300:
            raise ConnectionError(f"{self.name} answered {response.status_code}: {response.text[:200]}")


def otlp(endpoint: str | None = None, headers: dict[str, str] | None = None) -> Destination:
    """Any OTLP/HTTP collector. Defaults follow the standard OTEL_EXPORTER_OTLP_* variables."""
    base = endpoint or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")
    url = base if base.rstrip("/").endswith("/v1/traces") else base.rstrip("/") + "/v1/traces"
    env_headers = os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", "")
    parsed = dict(h.split("=", 1) for h in env_headers.split(",") if "=" in h)
    return Destination("otlp", url, {**parsed, **(headers or {})})


def jaeger(host: str = "http://localhost:4318") -> Destination:
    return Destination("jaeger", host.rstrip("/") + "/v1/traces")


def phoenix(host: str = "http://localhost:6006") -> Destination:
    return Destination("phoenix", host.rstrip("/") + "/v1/traces")


def langfuse(host: str | None = None, public_key: str | None = None, secret_key: str | None = None) -> Destination:
    """Langfuse's OTLP endpoint. Keys come from LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY; never pass them in code."""
    host = host or os.environ.get("LANGFUSE_HOST", "https://cloud.langfuse.com")
    public_key = public_key or os.environ.get("LANGFUSE_PUBLIC_KEY")
    secret_key = secret_key or os.environ.get("LANGFUSE_SECRET_KEY")
    if not public_key or not secret_key:
        raise RuntimeError("set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY")
    auth = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    headers = {"Authorization": f"Basic {auth}", "x-langfuse-ingestion-version": "4"}
    return Destination("langfuse", host.rstrip("/") + "/api/public/otel/v1/traces", headers, langfuse_mapping)


def from_env() -> Destination | None:
    """AGENT_TRACER_EXPORT=langfuse|jaeger|phoenix|otlp|none picks the destination."""
    kind = os.environ.get("AGENT_TRACER_EXPORT", "none").lower()
    return {"langfuse": langfuse, "jaeger": jaeger, "phoenix": phoenix, "otlp": otlp}.get(kind, lambda: None)()


# ---- exporters for the SDK's span processors -----------------------------
class HttpExporter(SpanExporter):
    """Send each batch to a destination, retrying a few times. Spans in a batch that still fails are lost:
    use agent_tracer.spool.DiskSpool where that matters."""

    def __init__(self, destination: Destination, retries: int = 3, backoff: float = 0.5):
        self.destination, self.retries, self.backoff = destination, retries, backoff
        self.client = httpx.Client()
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        request = encode(spans)
        for attempt in range(self.retries + 1):
            try:
                with self._lock:
                    self.destination.post(request, self.client)
                return SpanExportResult.SUCCESS
            except (ConnectionError, httpx.HTTPError):
                if attempt == self.retries:
                    return SpanExportResult.FAILURE
                time.sleep(self.backoff * 2**attempt)
        return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        self.client.close()


class JsonLinesExporter(SpanExporter):
    """Append each batch as one line of OTLP JSON: the run file."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        line = spans_to_json_line(spans)
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass


def read_run_file(path: str | Path) -> list[ExportTraceServiceRequest]:
    return [from_json_line(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
