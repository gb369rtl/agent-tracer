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

from .export import JsonLinesExporter
from . import semconv as sc
from .guard import Budget, RunStopped
from .llm import LLMError, Turn
from .masking import redact
from .sample import agent as sample
from .sample.runaways import Priced
from .spool import DiskSpool
from .tracer import Tracer, traced_tool

OPUS = "anthropic:claude-opus-5-5"
STAND_IN = {sc.STAND_IN: True}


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


def demo(out: str | Path = "runs/demo.jsonl", seed: int = 7, realistic: bool = True) -> Path:
    """realistic=False skips the simulated latency (for tests)."""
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
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=30), run_id=f"ok-{i + 1}"):
            sample.run_agent(f"Where is order {order}? Reply to jane.doe@example.com", llm, model=OPUS)

    loop = Priced(lambda r: Turn(tool_calls=[("search", {"query": "refund policy for damaged items"})], output_tokens=90) if len(r.messages) > 2
                  else Turn("Let me check the policy.", tool_calls=[("lookup_order", {"order_id": 4471})], output_tokens=70),
                  latency=latency, seed=seed + 10)
    try:
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=30, repeated_calls=4), run_id="loop"):
            sample.run_agent("Order 4471 arrived damaged. Can I get a refund?", loop, model=OPUS)
    except RunStopped:
        pass

    n = {"i": 0}

    def spender(r):
        n["i"] += 1
        return Turn(tool_calls=[("search", {"query": f"warranty terms, part {n['i']}: " + "clause text " * 3_000})], output_tokens=1_500)

    try:
        budget = Budget(usd=0.60, steps=60, on_limit="downgrade", downgrade_to="anthropic:claude-haiku-5-5")
        with tracer.run("support-agent", budget=budget, run_id="spend"):
            sample.run_agent("Summarise every warranty clause that applies to order 4472.", Priced(spender, latency=latency, seed=seed + 20), model=OPUS, max_turns=200)
    except RunStopped:
        pass
    tracer.shutdown()
    return out


def error_run(out: str | Path, seed: int = 7, realistic: bool = True) -> Path:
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
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=30), run_id="overloaded"):
            sample.run_agent("Compare orders 4471 and 4472 and tell me which ships first.", llm, model=OPUS)
    except LLMError:
        pass
    tracer.shutdown()
    return out


def live_run(directory: str | Path, seed: int = 7, realistic: bool = True) -> Path:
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
        with tracer.run("support-agent", budget=Budget(usd=1.00, steps=40), run_id="live"):
            sample.run_agent("Go through the whole warranty for order 4472 and list every exclusion.", llm, model=OPUS, max_turns=200)
    except RunStopped:
        pass
    tracer.shutdown()
    return directory


def fill(runs: str | Path, seed: int = 7, realistic: bool = True, live: bool = False, on_written=None) -> list[Path]:
    """Fill a runs folder with the demo: demo.jsonl, demo-error.jsonl and live/. With live=False the live run
    is written at full speed; with live=True it takes about a minute, so a viewer can watch it."""
    runs = Path(runs)
    written = []
    for make in (lambda: demo(runs / "demo.jsonl", seed, realistic), lambda: error_run(runs / "demo-error.jsonl", seed, realistic),
                 lambda: live_run(runs / "live", seed, realistic and live)):
        written.append(make())
        if on_written is not None:
            on_written(written[-1])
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

    sdk = {"anthropic": "anthropic", "openai": "openai", "openrouter": "openai", "gemini": "google"}[provider]
    if find_spec(sdk) is None:
        raise PermissionError(f"{spec} needs the provider SDKs: pip install 'agent-tracer[providers]'")
    if not has_credentials(provider):
        raise PermissionError(f"{spec} needs {' or '.join(KEY_VARS[provider])} in the environment; without a key, run the demo with no --model")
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
