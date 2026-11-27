"""One of two processes that share a customer's budget (see test_shared.py). Not a test itself.

    python shared_child.py DB CUSTOMER LIMIT READY_FILE GO_FILE

Imports everything, writes READY_FILE, and waits for GO_FILE, so the two processes
begin together however long their imports took. Then it runs the customer's runs one
after another (each a few model calls under its own step limit) until the shared
customer limit stops one. Each scripted call takes a few milliseconds, as a real one
takes far longer: the shared budget's lock is held only around the reservation and the
settlement, never during a call. Prints what it spent, how its runs ended, and when it
started and ended.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from agent_tracer.guard import Budget, RunStopped
from agent_tracer.llm import Turn
from agent_tracer.sample import agent as sample
from agent_tracer.sample.runaways import Priced
from agent_tracer.shared import SharedBudget
from agent_tracer.tracer import Tracer


def main() -> None:
    db, customer, limit, ready, go = sys.argv[1], sys.argv[2], float(sys.argv[3]), Path(sys.argv[4]), Path(sys.argv[5])
    shared = SharedBudget(db, per_customer=limit)
    tracer = Tracer("child", keep_in_memory=False)
    n = {"i": 0}

    def asks(r):
        n["i"] += 1
        return Turn(tool_calls=[("search", {"query": f"question {n['i']}"})], output_tokens=50)

    ready.write_text(str(os.getpid()))
    while not go.exists():
        time.sleep(0.001)
    started = time.time()
    stops: list[str] = []
    for _ in range(500):
        try:
            with tracer.run("agent", budget=Budget(usd=0.50, steps=4, shared=shared), customer=customer, user=f"u-{os.getpid()}"):
                sample.run_agent("Keep asking.", Priced(asks, latency=(0.004, 0.008), seed=os.getpid()), model="anthropic:claude-opus-5-5")
        except RunStopped as stop:
            stops.append(stop.limit)
            if stop.limit == "customer":
                break
    print(json.dumps({"spent": sum(r.cost_usd for r in tracer.runs), "calls": sum(r.steps for r in tracer.runs), "runs": len(tracer.runs),
                      "last_stop": stops[-1] if stops else None, "started": started, "ended": time.time()}))


if __name__ == "__main__":
    main()
