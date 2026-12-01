"""An offline demo: runs of the sample support agent, written to the runs folder, with no key and no network.

    agent-tracer demo                      # fills runs/ (or $AGENT_TRACER_RUNS)
    agent-tracer demo --live               # and then records one more run slowly, to watch in the viewer
    agent-tracer ui                        # the runs index and each run's timeline

The model is a scripted stand-in, but its calls take time and report usage the
way a real one would, and cost comes from the real price table. Every span is
marked with the resource attribute agent_tracer.stand_in, so the viewer says so.

demo.jsonl holds four ordinary runs, then:
- loop: the agent searches the same thing over and over; the guard blocks it
  once, and stops the run when the agent tries again
- spend: each call pulls a long document into the context; at the dollar limit
  the guard moves the run to Haiku 5.5, and stops it when even that would cross
demo-error.jsonl holds a run whose provider fails part-way through.
demo-gemini.jsonl holds a run priced as Gemini 3 Flash preview whose provider
totals hold 2,000 to 6,000 more tokens per call than its usage fields explain, as a
Gemini user reported in March 2026: the viewer marks its cost as a lower bound and
says by how much it could be low.
demo-quota.jsonl holds a run for bluebell that the guard stops at bluebell's
shared daily limit: today's runs all share budgets.sqlite, a SharedBudget that
records what each customer, user and everything spends today, and limits bluebell
to $0.20 a day across every run.
demo-history.jsonl holds ordinary runs from the two days before, so the costs page
has more than one day to add up: they are recorded now, like the others, and their
times are then moved back by whole days.
Every run is for one of three customers (acme, northwind, bluebell) and one of
their users, so cost can be added up by customer, by user and by day.
live/ is a disk spool (no destination, so it keeps every span) holding a run
that reads one more document every turn until the guard stops it at its
dollar limit; with --live it is written over about a minute.

    agent-tracer demo --model anthropic:claude-haiku-5-5

records one run of the same sample agent against a real model instead, with
the provider's key from the environment and a $0.25 limit. It is not marked as a
stand-in, because it is not one.
"""

from __future__ import annotations

import inspect
import random
import time
from pathlib import Path

import json

from .export import JsonLinesExporter, spans_to_json_line
from . import semconv as sc
from .guard import Budget, RunStopped
from .llm import LLMError, Turn
from .masking import redact
from .sample import agent as sample
from .sample.runaways import Priced
from .shared import SharedBudget
from .spool import DiskSpool
from .tracer import Tracer, traced_tool

OPUS = "anthropic:claude-opus-5-5"
STAND_IN = {sc.STAND_IN: True}
# who each run is for: three customers and their users (made up)
FOR = {"ok-1": ("acme", "u-1042", "chat"), "ok-2": ("northwind", "u-2210", "email"), "ok-3": ("acme", "u-1077", "chat"),
       "ok-4": ("bluebell", "u-3301", "chat"), "loop": ("northwind", "u-2210", "email"), "spend": ("acme", "u-1042", "chat"),
       "overloaded": ("bluebell", "u-3301", "email"), "live": ("northwind", "u-2215", "chat"), "quota": ("bluebell", "u-3302", "chat"),
       "hidden": ("northwind", "u-2210", "chat")}
GEMINI = "gemini:gemini-3-flash-preview"
BLUEBELL_PER_DAY = 0.20  # the demo's one shared limit: bluebell's dollars a day, across every run


def shared_budget(runs: str | Path) -> SharedBudget:
    """The demo's shared budget: budgets.sqlite in the runs folder, with bluebell limited to $0.20 a day."""
    return SharedBudget(Path(runs) / "budgets.sqlite", per_customer={"bluebell": BLUEBELL_PER_DAY})


def _for(run_id: str) -> dict:
    customer, user, channel = FOR[run_id]
    return {"customer": customer, "user": user, "tags": [channel]}


class _Backdated(JsonLinesExporter):
    """A run file whose span times are moved back by whole days: the demo's history, recorded now."""

    def __init__(self, path: str | Path, days: int):
        super().__init__(path)
        self.shift = days * 86_400 * 1_000_000_000

    def export(self, spans):
        data = json.loads(spans_to_json_line(spans))
        for rs in data["resourceSpans"]:
            for ss in rs["scopeSpans"]:
                for span in ss["spans"]:
                    for key in ("startTimeUnixNano", "endTimeUnixNano"):
                        span[key] = str(int(span[key]) - self.shift)
                    for event in span.get("events", []):
                        event["timeUnixNano"] = str(int(event["timeUnixNano"]) - self.shift)
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(data, separators=(",", ":"), ensure_ascii=False) + "\n")
        from opentelemetry.sdk.trace.export import SpanExportResult

        return SpanExportResult.SUCCESS


def _slow_tools(rng: random.Random) -> None:
    """Make the sample tools take a little time, as a database or a search index would."""
    base = {"lookup_order": sample.lookup_order.__wrapped__, "search": sample.search.__wrapped__}
    for name, fn in base.items():
        def slow(*args, _fn=fn, **kwargs):
            time.sleep(rng.uniform(0.02, 0.09))
            return _fn(*args, **kwargs)

        slow.__name__ = name
        slow.__signature__ = inspect.signature(fn)
        sample.IMPL[name] = traced_tool(slow, name=name)


def demo(out: str | Path = "runs/demo.jsonl", seed: int = 7, realistic: bool = True, shared: SharedBudget | None = None) -> Path:
    """realistic=False skips the simulated latency (for tests). `shared`, if given, is every run's shared budget."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    rng = random.Random(seed)
    if realistic:
        _slow_tools(rng)
    tracer = Tracer("support-desk", JsonLinesExporter(out), capture=True, masker=redact, batch=False, resource=STAND_IN)
    latency = (0.15, 0.45) if realistic else None

    for i, order in enumerate((4471, 4472, 4471, 4472)):
        llm = Priced([Turn(tool_calls=[("lookup_order", {"order_id": order})], output_tokens=60 + 10 * i),
                      Turn(f"Order {order} is {sample.ORDERS[order]['status']}.", output_tokens=40)], latency=latency, seed=seed + i)
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=30, shared=shared), run_id=f"ok-{i + 1}", **_for(f"ok-{i + 1}")):
            sample.run_agent(f"Where is order {order}? Reply to jane.doe@example.com", llm, model=OPUS)

    loop = Priced(lambda r: Turn(tool_calls=[("search", {"query": "refund policy for damaged items"})], output_tokens=90) if len(r.messages) > 2
                  else Turn("Let me check the policy.", tool_calls=[("lookup_order", {"order_id": 4471})], output_tokens=70),
                  latency=latency, seed=seed + 10)
    try:
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=30, repeated_calls=4, shared=shared), run_id="loop", **_for("loop")):
            sample.run_agent("Order 4471 arrived damaged. Can I get a refund?", loop, model=OPUS)
    except RunStopped:
        pass

    n = {"i": 0}

    def spender(r):
        n["i"] += 1
        return Turn(tool_calls=[("search", {"query": f"warranty terms, part {n['i']}: " + "clause text " * 3_000})], output_tokens=1_500)

    try:
        budget = Budget(usd=0.60, steps=60, on_limit="downgrade", downgrade_to="anthropic:claude-haiku-5-5", shared=shared)
        with tracer.run("support-agent", budget=budget, run_id="spend", **_for("spend")):
            sample.run_agent("Summarise every warranty clause that applies to order 4472.", Priced(spender, latency=latency, seed=seed + 20), model=OPUS, max_turns=200)
    except RunStopped:
        pass
    tracer.shutdown()
    return out


def error_run(out: str | Path, seed: int = 7, realistic: bool = True, shared: SharedBudget | None = None) -> Path:
    """One run whose provider fails at the third model call, after the SDK's own retries."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    tracer = Tracer("support-desk", JsonLinesExporter(out), capture=True, masker=redact, batch=False, resource=STAND_IN)
    calls = {"n": 0}

    def flaky(r):
        calls["n"] += 1
        if calls["n"] == 3:
            raise LLMError("the provider answered 529 (overloaded) after 2 retries")
        order = 4471 if calls["n"] == 1 else 4472
        return Turn(tool_calls=[("lookup_order", {"order_id": order})], output_tokens=70)

    llm = Priced(flaky, latency=(0.2, 0.5) if realistic else None, seed=seed + 30)
    try:
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=30, shared=shared), run_id="overloaded", **_for("overloaded")):
            sample.run_agent("Compare orders 4471 and 4472 and tell me which ships first.", llm, model=OPUS)
    except LLMError:
        pass
    tracer.shutdown()
    return out


def live_run(directory: str | Path, seed: int = 7, realistic: bool = True, shared: SharedBudget | None = None) -> Path:
    """A run that reads one more document every turn until the guard stops it at its dollar limit, written to
    a disk spool with no destination (which keeps every span). realistic=True takes about a minute."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for old in [*directory.glob("spool-*.jsonl"), directory / "checkpoint.json"]:
        old.unlink(missing_ok=True)
    spool = DiskSpool(directory)
    tracer = Tracer("support-desk", processor=spool, capture=True, masker=redact, resource=STAND_IN)
    n = {"i": 0}

    def reader(r):
        n["i"] += 1
        return Turn(f"Reading the warranty, part {n['i']}.",
                    tool_calls=[("search", {"query": f"warranty terms, part {n['i']}: " + "clause text " * 150})], output_tokens=300)

    llm = Priced(reader, latency=(1.6, 3.2) if realistic else None, seed=seed + 40)
    try:
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=40, shared=shared), run_id="live", **_for("live")):
            sample.run_agent("Go through the whole warranty for order 4472 and list every exclusion.", llm, model=OPUS, max_turns=200)
    except RunStopped:
        pass
    tracer.shutdown()
    return directory


def hidden_run(out: str | Path, shared: SharedBudget | None = None, seed: int = 7, realistic: bool = True) -> Path:
    """A run on a Gemini stand-in whose provider totals exceed what its usage fields explain."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    tracer = Tracer("support-desk", JsonLinesExporter(out), capture=True, masker=redact, batch=False, resource=STAND_IN)
    llm = Priced([Turn(tool_calls=[("lookup_order", {"order_id": 4472})], output_tokens=70),
                  Turn(tool_calls=[("search", {"query": "late delivery compensation"})], output_tokens=90),
                  Turn("Order 4472 has shipped; a late delivery earns a 10% credit.", output_tokens=60)],
                 latency=(0.3, 0.7) if realistic else None, seed=seed + 70, hidden=(2_000, 6_000))
    with tracer.run("support-agent", budget=Budget(usd=0.25, steps=10, shared=shared), run_id="hidden", **_for("hidden")):
        sample.run_agent("Where is order 4472, and is there anything for the delay?", llm, model=GEMINI)
    tracer.shutdown()
    return out


def quota_run(out: str | Path, shared: SharedBudget, seed: int = 7, realistic: bool = True) -> Path:
    """A run for bluebell that reads one article after another until bluebell's shared daily limit stops it."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    tracer = Tracer("support-desk", JsonLinesExporter(out), capture=True, masker=redact, batch=False, resource=STAND_IN)
    n = {"i": 0}

    def reader(r):
        n["i"] += 1
        return Turn(tool_calls=[("search", {"query": f"care guide for cut flowers, chapter {n['i']}: " + "guide text " * 200})], output_tokens=250)

    try:
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=40, shared=shared), run_id="quota", **_for("quota")):
            sample.run_agent("Put together every care guide we have for a wedding order.", Priced(reader, latency=(0.1, 0.3) if realistic else None,
                                                                                                   seed=seed + 60), model=OPUS, max_turns=200)
    except RunStopped:
        pass
    tracer.shutdown()
    return out


# the history: (days ago, run id, customer, user, channel, orders looked up, articles searched)
HISTORY = (
    (2, "d2-1", "acme", "u-1042", "chat", (4471,), 0), (2, "d2-2", "northwind", "u-2210", "email", (4472, 4471), 2),
    (2, "d2-3", "acme", "u-1077", "chat", (4472,), 1), (2, "d2-4", "bluebell", "u-3301", "chat", (4471,), 0),
    (1, "d1-1", "northwind", "u-2215", "chat", (4471, 4472), 3), (1, "d1-2", "acme", "u-1042", "email", (4472,), 1),
    (1, "d1-3", "northwind", "u-2210", "email", (4471,), 4), (1, "d1-4", "bluebell", "u-3301", "chat", (4472,), 0),
    (1, "d1-5", "acme", "u-1077", "chat", (4471, 4472), 2),
)


def history(out: str | Path, seed: int = 7, realistic: bool = True) -> Path:
    """Ordinary runs from one and two days ago, for three customers and their users: recorded now, dated back."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    latency = (0.05, 0.15) if realistic else None
    for days in sorted({h[0] for h in HISTORY}, reverse=True):
        tracer = Tracer("support-desk", _Backdated(out, days), capture=True, masker=redact, batch=False, resource=STAND_IN)
        for i, (_, run_id, customer, user, channel, orders, searches) in enumerate(h for h in HISTORY if h[0] == days):
            turns = [Turn(tool_calls=[("lookup_order", {"order_id": o})], output_tokens=60 + 15 * k) for k, o in enumerate(orders)]
            turns += [Turn(tool_calls=[("search", {"query": f"returns policy, section {k + 1}: " + "policy text " * 120})], output_tokens=180)
                      for k in range(searches)]
            turns.append(Turn("Here is what I found about your order.", output_tokens=90 + 40 * searches))
            llm = Priced(turns, latency=latency, seed=seed + 50 + 10 * days + i)
            with tracer.run("support-agent", budget=Budget(usd=1.00, steps=30), run_id=run_id, customer=customer, user=user, tags=[channel]):
                sample.run_agent(f"Where is order {orders[0]}, and can I return it?", llm, model=OPUS)
        tracer.shutdown()
    return out


def fill(runs: str | Path, seed: int = 7, realistic: bool = True, live: bool = False, on_written=None) -> list[Path]:
    """Fill a runs folder with the demo: demo-history.jsonl, demo.jsonl, demo-error.jsonl, demo-gemini.jsonl, demo-quota.jsonl, live/ and
    budgets.sqlite. With live=False the live run is written at full speed; with live=True it takes about a minute, so a
    viewer can watch it."""
    runs = Path(runs)
    runs.mkdir(parents=True, exist_ok=True)
    for old in ("budgets.sqlite", "budgets.sqlite-journal", "budgets.sqlite.lock"):  # today's shared spend starts again with the demo
        (runs / old).unlink(missing_ok=True)
    shared = shared_budget(runs)
    written = []
    for make in (lambda: history(runs / "demo-history.jsonl", seed, realistic), lambda: demo(runs / "demo.jsonl", seed, realistic, shared),
                 lambda: error_run(runs / "demo-error.jsonl", seed, realistic, shared), lambda: hidden_run(runs / "demo-gemini.jsonl", shared, seed, realistic),
                 lambda: quota_run(runs / "demo-quota.jsonl", shared, seed, realistic),
                 lambda: live_run(runs / "live", seed, realistic and live, shared)):
        written.append(make())
        if on_written is not None:
            on_written(written[-1])
    shared.close()
    return written


QUESTION = "Where is order 4471, and can I still return it? Use the tools; answer in two sentences."


def real_run(runs: str | Path, spec: str, question: str = QUESTION, budget: Budget | None = None) -> tuple[Path, str]:
    """One run of the sample agent against a real model ("provider:model"), with its key from the environment.
    Returns the run file and the agent's answer (or why it ended without one)."""
    from .llm import has_credentials, make_llm, parse_spec
    from .llm.factory import KEY_VARS

    provider, _ = parse_spec(spec)
    if provider == "scripted":
        raise ValueError("use the stand-in demo (no --model) for a scripted model")
    from importlib.util import find_spec

    sdk = {"anthropic": "anthropic", "openai": "openai", "openrouter": "openai", "gemini": "google", "local": "openai", "compat": "openai"}[provider]
    if find_spec(sdk) is None:
        raise PermissionError(f"{spec} needs the provider SDKs: pip install 'agent-tracer[providers]'")
    if not has_credentials(provider):
        raise PermissionError(f"{spec} needs {' or '.join(KEY_VARS[provider])} in the environment; without a key, run the demo with no --model")
    if provider == "local":
        from .llm import check_endpoint

        check = check_endpoint(provider="local")
        if not check.ok:
            raise PermissionError(check.message)
    out = Path(runs) / f"real-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    tracer = Tracer("support-desk", JsonLinesExporter(out), capture=True, masker=redact, batch=False)
    budget = budget or Budget(usd=0.25, steps=8, seconds=120)
    try:
        with tracer.run("support-agent", budget=budget):
            answer = sample.run_agent(question, make_llm(spec), model=spec, max_turns=8) or "(no answer within 8 turns)"
    except RunStopped as stop:
        answer = f"(stopped by the guard: {stop})"
    except LLMError as exc:
        answer = f"(the provider failed: {exc})"
    finally:
        tracer.shutdown()
    return out, answer
