"""An offline demo: a few runs of the sample support agent, written to a run file, with no key and no network.

    agent-tracer demo                      # writes runs/demo.jsonl
    agent-tracer show runs/demo.jsonl --run loop
    agent-tracer timeline runs/demo.jsonl --run spend -o runs/spend.html

The model is scripted, but its calls take time and report usage the way a real
one would, and cost comes from the real price table. Four ordinary runs, then:
- loop: the agent searches the same thing over and over; the guard blocks it
  once, and stops the run when the agent tries again
- spend: each call pulls a long document into the context; at the dollar limit
  the guard moves the run to Haiku 5.5, and stops it when even that would cross
"""

from __future__ import annotations

import inspect
import random
import time
from pathlib import Path

from .export import JsonLinesExporter
from .guard import Budget, RunStopped
from .llm import Turn
from .masking import redact
from .sample import agent as sample
from .sample.runaways import Priced
from .tracer import Tracer, traced_tool

OPUS = "anthropic:claude-opus-5-5"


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
    tracer = Tracer("support-desk", JsonLinesExporter(out), capture=True, masker=redact, batch=False)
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
