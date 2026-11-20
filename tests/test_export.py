"""Stage 3: the same run reaches an OTLP backend, Langfuse's endpoint shape, and a run file."""

from __future__ import annotations

import base64
import json

import pytest
from agent_tracer.measure.receiver import Receiver
from agent_tracer.sample.runaways import healthy
from agent_tracer.sample.agent import run_agent

from agent_tracer import export
from agent_tracer import semconv as sc
from agent_tracer.tracer import Tracer

OPUS = "anthropic:claude-opus-5-5"


@pytest.fixture
def backend():
    r = Receiver()
    yield r
    r.close()


def traced_run(exporter, capture=False):
    tracer = Tracer("support", exporter, capture=capture)
    with tracer.run("support-agent") as run:
        run_agent("Where is order 4471?", healthy(), model=OPUS)
    tracer.shutdown()  # flushes the batch processor
    return tracer, run


def attrs(span):
    return {kv.key: getattr(kv.value, kv.value.WhichOneof("value")) for kv in span.attributes}


def test_the_same_run_arrives_at_an_otlp_backend(backend):
    tracer, run = traced_run(export.HttpExporter(export.otlp(backend.url)))
    sent = {format(s.context.span_id, "016x") for s in tracer.finished_spans()}
    assert backend.span_ids() == sent and len(sent) == 4
    path, headers, _ = backend.requests[0]
    assert path == "/v1/traces" and headers["Content-Type"] == "application/x-protobuf"
    chat = next(attrs(s) for s in backend.spans() if s.name.startswith("chat"))
    assert chat[sc.REQUEST_MODEL] == "claude-opus-5-5" and chat[sc.COST_USD] > 0 and chat[sc.RUN_ID] == run.id


def test_langfuse_gets_its_endpoint_auth_and_cost_attributes(backend, monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    destination = export.langfuse(host=backend.url)
    assert "sk-lf-test" not in repr(destination)
    tracer, run = traced_run(export.HttpExporter(destination))
    path, headers, _ = backend.requests[0]
    assert path == "/api/public/otel/v1/traces"
    assert headers["Authorization"] == "Basic " + base64.b64encode(b"pk-lf-test:sk-lf-test").decode()
    assert headers["x-langfuse-ingestion-version"] == "4"
    received = [attrs(s) for s in backend.spans()]
    chat = next(a for a in received if a.get(sc.OPERATION) == sc.OP_CHAT)
    assert chat["langfuse.observation.type"] == "generation"
    assert json.loads(chat["langfuse.observation.cost_details"])["total"] == chat[sc.COST_USD]
    assert all(a["langfuse.session.id"] == run.id for a in received)
    # The vendor attributes were added on the way out; the spans themselves stay plain OpenTelemetry.
    assert not any(k.startswith("langfuse.") for s in tracer.finished_spans() for k in s.attributes)


def test_langfuse_needs_its_keys_from_the_environment(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="LANGFUSE_PUBLIC_KEY"):
        export.langfuse()


def test_a_backend_that_stays_down_fails_the_batch(backend):
    backend.status = 503
    exporter = export.HttpExporter(export.otlp(backend.url), retries=1, backoff=0.01)
    tracer, _ = traced_run(exporter)
    assert backend.spans() == []  # the plain exporter loses them; the disk spool (stage 5) does not


def test_the_run_file_is_otlp_json_lines(tmp_path):
    path = tmp_path / "run.jsonl"
    tracer, run = traced_run(export.JsonLinesExporter(path), capture=True)
    lines = path.read_text(encoding="utf-8").splitlines()
    payload = json.loads(lines[0])
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert {"traceId", "spanId", "name", "attributes", "startTimeUnixNano"} <= span.keys()
    assert len(span["traceId"]) == 32 and int(span["spanId"], 16) >= 0  # hex, as OTLP JSON requires, not base64
    assert isinstance(span["kind"], int)  # enums are integers in OTLP JSON
    ids = {i for r in export.read_run_file(path) for i in export.span_ids(r)}
    assert ids == {format(s.context.span_id, "016x") for s in tracer.finished_spans()}


def test_destination_from_the_environment(monkeypatch):
    monkeypatch.setenv("AGENT_TRACER_EXPORT", "jaeger")
    assert export.from_env().endpoint == "http://localhost:4318/v1/traces"
    monkeypatch.setenv("AGENT_TRACER_EXPORT", "none")
    assert export.from_env() is None
    monkeypatch.setenv("AGENT_TRACER_EXPORT", "otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318/")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-team=agents")
    d = export.from_env()
    assert d.endpoint == "http://collector:4318/v1/traces" and d.headers == {"x-team": "agents"}
