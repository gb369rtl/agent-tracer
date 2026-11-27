"""The shortest way in: one tracer for the process, configured from the environment.

    import agent_tracer as at

    @at.traced_model(provider="anthropic")
    def ask(messages, model="claude-opus-5-5", max_tokens=1024):
        return client.messages.create(model=model, messages=messages, max_tokens=max_tokens)

    with at.run("support-agent", budget=at.Budget(usd=2.00)):
        ask([{"role": "user", "content": "Where is order 4471?"}])

The first `at.run` builds the tracer, unless `at.configure(...)` did already:

- Every span is written, as it ends, to a run file in the runs folder
  ($AGENT_TRACER_RUNS, else ./runs), one file per process, which
  `agent-tracer ui` shows (live, while the run is going).
- With AGENT_TRACER_EXPORT=langfuse|jaeger|phoenix|otlp the spans also go to that
  backend through a disk spool in <runs>/.spool, so an outage or a crash loses none.
- Content (prompts, replies, tool arguments and results) is recorded only with
  AGENT_TRACER_CAPTURE=1 (or a capture mode), and then through the `redact` masker
  unless another is given.
- The service name is $OTEL_SERVICE_NAME, else "agent".
- With AGENT_TRACER_PREVIOUS_NAMES=1, GenAI attributes the conventions renamed or
  removed are also written under their previous names (gen_ai.system, ...).

Build a `Tracer` yourself for anything else; the decorators work with any tracer.
"""

from __future__ import annotations

import atexit
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .tracer import CAPTURE_MODES, Run, Tracer

_tracer: Tracer | None = None
_lock = threading.Lock()


def _capture_from_env() -> bool | str:
    value = os.environ.get("AGENT_TRACER_CAPTURE", "").strip().lower()
    if value in CAPTURE_MODES:
        return value
    return value in ("1", "true", "yes", "on")


def configure(*, service: str | None = None, runs: str | Path | None | bool = True, export: Any = "env", capture: bool | str | None = None,
              masker: Callable[[Any], Any] | None = None, resource: dict[str, Any] | None = None, previous_names: bool | None = None) -> Tracer:
    """Build the process's tracer (replacing an earlier one) and return it.

    runs: the folder for run files; True means $AGENT_TRACER_RUNS, else ./runs; False or None writes none.
    export: a destination (export.langfuse(), export.otlp(), ...), None for none, or "env" for $AGENT_TRACER_EXPORT.
    capture: record content; None means $AGENT_TRACER_CAPTURE. masker: defaults to `redact` when capturing.
    previous_names: also write renamed GenAI attributes under their previous names; None means $AGENT_TRACER_PREVIOUS_NAMES.
    """
    from . import export as exp
    from .masking import redact
    from .spool import DiskSpool

    global _tracer
    with _lock:
        if _tracer is not None:
            _tracer.shutdown()
        service = service or os.environ.get("OTEL_SERVICE_NAME") or "agent"
        folder = Path(os.environ.get("AGENT_TRACER_RUNS") or "runs") if runs is True else (Path(runs) if runs else None)
        destination = exp.from_env() if export == "env" else export
        capture = _capture_from_env() if capture is None else capture
        exporter = None
        if folder is not None:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            exporter = exp.JsonLinesExporter(folder / f"{_safe(service)}-{stamp}-{os.getpid()}.jsonl")
        processor = DiskSpool(folder / ".spool" if folder is not None else Path(".agent-tracer-spool"), destination) if destination else None
        if previous_names is None:
            previous_names = os.environ.get("AGENT_TRACER_PREVIOUS_NAMES", "").strip().lower() in ("1", "true", "yes", "on")
        _tracer = Tracer(service, exporter, processor=processor, capture=capture, masker=masker or (redact if capture else None),
                         batch=False, keep_in_memory=False, resource=resource, previous_names=previous_names)
        return _tracer


def default_tracer() -> Tracer:
    """The process's tracer, built from the environment the first time it is needed."""
    return _tracer if _tracer is not None else configure()


@contextmanager
def run(agent: str, budget: Any = None, run_id: str | None = None, *, user: str | None = None, customer: str | None = None,
        tags: Iterable[str] | None = None) -> Iterator[Run]:
    """A run of `agent` on the process's tracer: `with at.run("support-agent", budget=at.Budget(usd=2.00), customer="acme"):`.

    user, customer and tags say who the run is for; they go on every span (`enduser.id`,
    `agent_tracer.customer.id`, `agent_tracer.tags`), so cost can be added up by each."""
    with default_tracer().run(agent, budget=budget, run_id=run_id, user=user, customer=customer, tags=tags) as current:
        yield current


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "-" for c in name)[:60] or "agent"


@atexit.register
def _shutdown() -> None:
    if _tracer is not None:
        _tracer.shutdown()
