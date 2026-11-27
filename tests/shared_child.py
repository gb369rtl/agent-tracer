"""One of two processes that share a customer's budget (see test_shared.py). Not a test itself.

    python shared_child.py DB CUSTOMER LIMIT START_AT

Waits until START_AT (a Unix time), so both processes begin together, then runs the
customer's runs one after another (each a few model calls under its own step limit)
until the shared customer limit stops one. Prints what it spent and how its runs ended.
"""

from __future__ import annotations

import json
import os
import sys
import time

from agent_tracer.guard import Budget, RunStopped
from agent_tracer.sample import agent as sample
from agent_tracer.sample.runaways import endless_steps
from agent_tracer.shared import SharedBudget
from agent_tracer.tracer import Tracer


def main() -> None:
    db, customer, limit, start_at = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])
    shared = SharedBudget(db, per_customer=limit)
    tracer = Tracer("child", keep_in_memory=False)
    while time.time() < start_at:
        time.sleep(0.001)
    stops: list[str] = []
    starts: list[float] = []
    for _ in range(500):
        starts.append(time.time())
        try:
            with tracer.run("agent", budget=Budget(usd=0.50, steps=4, shared=shared), customer=customer, user=f"u-{os.getpid()}"):
                sample.run_agent("Keep asking.", endless_steps(), model="anthropic:claude-opus-5-5")
        except RunStopped as stop:
            stops.append(stop.limit)
            if stop.limit == "customer":
                break
    print(json.dumps({"spent": sum(r.cost_usd for r in tracer.runs), "calls": sum(r.steps for r in tracer.runs), "runs": len(tracer.runs),
                      "last_stop": stops[-1] if stops else None, "first_run_at": starts[0], "last_run_at": starts[-1]}))


if __name__ == "__main__":
    main()
