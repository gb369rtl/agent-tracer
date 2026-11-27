"""Budgets that span runs and processes: per customer, per user and per day, in one SQLite file every process shares."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import agent_tracer as at
from agent_tracer import cli, export
from agent_tracer import semconv as sc
from agent_tracer.guard import Budget, RunStopped
from agent_tracer.llm import LLMError, Turn
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries, view_of
from agent_tracer.sample import agent as sample
from agent_tracer.sample.runaways import Priced, endless_steps, healthy
from agent_tracer.shared import Refusal, SharedBudget, Ticket, read_ledgers
from agent_tracer.tracer import Tracer

OPUS = "anthropic:claude-opus-5-5"
HERE = Path(__file__).parent


def ledger(path, scope, key):
    return next((r for r in read_ledgers(path) if r.scope == scope and r.key == key), None)


def test_reserve_settle_and_release(tmp_path):
    shared = SharedBudget(tmp_path / "b.sqlite", per_customer={"acme": 1.00, "*": 0.10}, per_user=0.50, overall=5.00)
    run = SimpleNamespace(customer="acme", user="u-1")
    first = shared.reserve(run, 0.40)
    assert isinstance(first, Ticket) and [s for s, _ in first.scopes] == ["customer", "user", "all"]
    second = shared.reserve(run, 0.40)  # the customer's $1.00 would hold $0.80, but the user's $0.50 would not
    assert isinstance(second, Refusal) and (second.scope, second.key, second.limit_usd) == ("user", "u-1", 0.50)
    assert second.committed == pytest.approx(0.40) and second.total == pytest.approx(0.80)
    assert ledger(shared.path, "customer", "acme").held == pytest.approx(0.40)  # a refusal holds nothing
    shared.settle(first, 0.05)  # the call cost far less than its worst case
    assert ledger(shared.path, "user", "u-1").spent == pytest.approx(0.05) and ledger(shared.path, "user", "u-1").held == 0
    third = shared.reserve(run, 0.40)
    assert isinstance(third, Ticket)
    shared.release(third)  # the call failed: nothing was spent
    acme = ledger(shared.path, "customer", "acme")
    assert (acme.spent, acme.held, acme.calls, acme.limit_usd) == (pytest.approx(0.05), 0, 1, 1.00)
    other = shared.reserve(SimpleNamespace(customer="bluebell", user=None), 0.11)  # the "*" default applies to other customers
    assert isinstance(other, Refusal) and (other.scope, other.limit_usd) == ("customer", 0.10)
    assert "customer bluebell has $0.0000 of its $0.10" in other.words()


def test_limits_must_be_dollars(tmp_path):
    with pytest.raises(ValueError):
        SharedBudget(tmp_path / "b.sqlite", per_customer=-1)
    with pytest.raises(ValueError):
        SharedBudget(tmp_path / "b.sqlite", period="week")
    assert SharedBudget(tmp_path / "b.sqlite", period="month").period_key().count("-") == 1


def test_a_reservation_left_by_a_dead_process_is_released(tmp_path):
    shared = SharedBudget(tmp_path / "b.sqlite", overall=1.00)
    gone = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True, check=True)
    shared.reserve(SimpleNamespace(customer=None, user=None), 0.90)  # held by this process: it is alive, so it stays
    db = shared._db()
    db.execute("UPDATE held SET pid = ?", (int(gone.stdout),))  # as if a process that has exited had made it
    assert isinstance(shared.reserve(SimpleNamespace(customer=None, user=None), 0.90), Ticket)  # its hold was dropped first


def test_the_guard_stops_a_customer_at_its_shared_limit_across_runs(tmp_path):
    shared = SharedBudget(tmp_path / "b.sqlite", per_customer=0.10)  # an Opus call with 4,000 output tokens reserves about $0.08
    runfile = tmp_path / "runs" / "r.jsonl"
    tracer = Tracer("desk", export.JsonLinesExporter(runfile), batch=False)
    ended = []
    for i in range(40):  # many cheap runs, each well inside its own $1.00
        try:
            with tracer.run("support-agent", budget=Budget(usd=1.00, shared=shared), run_id=f"r{i}", customer="acme", user="u-1"):
                sample.run_agent("Where is order 4471?", healthy(), model=OPUS)
            ended.append("completed")
        except RunStopped as stop:
            ended.append(stop.limit)
            break
    tracer.shutdown()
    assert ended[-1] == "customer" and ended.count("completed") >= 2
    acme = ledger(shared.path, "customer", "acme")
    assert acme.spent <= 0.10 and acme.held == 0
    assert acme.spent == pytest.approx(sum(r.cost_usd for r in tracer.runs))  # settled to what was spent, not to the worst case
    folder = Folder(runfile.parent)
    folder.refresh()
    last = summaries(folder)[-1]
    assert last.status == "stopped" and last.stop == "customer acme: $0.10 a day"
    view = view_of(folder, last.run_id)
    guard = next(r for r in view.rows if r.kind == "guard")
    assert (guard.guard_key, guard.guard_limit_usd, guard.guard_period) == ("acme", 0.10, shared.period_key())
    assert "customer acme" in view.verdict and "shared limit of $0.10" in view.verdict and "every run and process" in view.verdict


def test_a_user_limit_and_the_daily_limit_for_everything(tmp_path):
    shared = SharedBudget(tmp_path / "b.sqlite", per_user=0.10, overall=0.11)
    tracer = Tracer("desk")
    with pytest.raises(RunStopped) as stop:
        with tracer.run("a", budget=Budget(shared=shared), user="u-7"):  # no dollar limit of its own
            sample.run_agent("go", endless_steps(), model=OPUS)
    assert stop.value.limit == "user"
    with pytest.raises(RunStopped) as stop:
        with tracer.run("a", budget=Budget(shared=shared), user="u-8"):
            sample.run_agent("go", endless_steps(), model=OPUS)
    assert stop.value.limit == "day"  # u-8 is new, but everything together has reached its daily limit
    assert ledger(shared.path, "all", "*").spent <= 0.11


def test_downgrade_and_pause_work_on_shared_limits(tmp_path):
    shared = SharedBudget(tmp_path / "b.sqlite", per_customer=0.12)
    tracer = Tracer("desk")
    budget = Budget(shared=shared, on_limit="downgrade", downgrade_to="anthropic:claude-haiku-5-5")
    with pytest.raises(RunStopped):
        with tracer.run("a", budget=budget, customer="acme"):
            sample.run_agent("go", endless_steps(), model=OPUS, max_turns=400)
    run = tracer.runs[-1]
    assert run.model_override == "anthropic:claude-haiku-5-5" and run.steps > 10  # moved to Haiku at the customer's limit, then ran on
    asked = []
    paused = Budget(shared=SharedBudget(tmp_path / "p.sqlite", per_customer=0.10), steps=40, on_limit="pause",
                    ask=lambda limit, value: asked.append(limit) or limit == "customer")
    with pytest.raises(RunStopped) as stop:
        with tracer.run("a", budget=paused, customer="acme"):
            sample.run_agent("go", endless_steps(), model=OPUS)
    assert asked == ["customer", "steps"] and stop.value.limit == "steps"  # a person lifted the customer limit for this run


def test_a_failed_call_gives_its_reservation_back_and_an_unpriced_model_stops(tmp_path):
    shared = SharedBudget(tmp_path / "b.sqlite", overall=1.00)
    tracer = Tracer("desk")

    def fails(r):
        raise LLMError("the provider answered 529")

    with pytest.raises(LLMError), tracer.run("a", budget=Budget(shared=shared)):
        sample.run_agent("go", Priced(fails), model=OPUS)
    everything = ledger(shared.path, "all", "*")
    assert everything.held == 0 and everything.spent == 0 and everything.calls == 0
    with pytest.raises(RunStopped) as stop, tracer.run("a", budget=Budget(shared=shared)):
        sample.run_agent("go", Priced([Turn("hi")], model="unpriced-model"), model="anthropic:unpriced-model")
    assert stop.value.limit == "day" and stop.value.value == "unknown"


def test_two_processes_share_one_customer_limit_without_crossing_it(tmp_path):
    db, limit = tmp_path / "b.sqlite", 0.30
    SharedBudget(db)._db()  # create the file first, so neither child races to create the tables
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(HERE.parent / "src"), os.environ.get("PYTHONPATH", "")])}
    go = tmp_path / "go"
    ready = [tmp_path / f"ready-{i}" for i in range(2)]
    procs = [subprocess.Popen([sys.executable, str(HERE / "shared_child.py"), str(db), "acme", str(limit), str(ready[i]), str(go)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env) for i in range(2)]
    deadline = time.time() + 60
    while not all(r.exists() for r in ready) and time.time() < deadline and all(p.poll() is None for p in procs):
        time.sleep(0.01)
    go.touch()  # both have imported everything: start them together
    results = []
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
        results.append(json.loads(out))
    acme = ledger(db, "customer", "acme")
    a, b = results
    assert a["started"] < b["ended"] and b["started"] < a["ended"]  # they ran at the same time
    assert all(r["last_stop"] == "customer" for r in results)  # both were stopped by the shared limit, not by their own
    assert all(r["calls"] > 5 for r in results)  # and both got calls through: neither was starved by the other
    assert acme.held == 0 and acme.calls == sum(r["calls"] for r in results)
    assert acme.spent == pytest.approx(sum(r["spent"] for r in results), abs=1e-9)  # every call settled exactly once
    assert acme.spent <= limit  # never crossed, though two processes checked it at once
    assert acme.spent > limit - 2 * 0.09  # and stopped near it: at most one worst-case Opus call ($0.08) held by each


def test_at_exposes_it_and_the_budgets_command(tmp_path, capsys):
    shared = at.SharedBudget(tmp_path / "b.sqlite", per_customer=1.00)
    tracer = Tracer("desk")
    with tracer.run("a", budget=at.Budget(shared=shared), customer="acme", user="u-1"):
        sample.run_agent("Where is order 4471?", healthy(), model=OPUS)
    assert cli.main(["budgets", str(shared.path)]) == 0
    out = capsys.readouterr().out
    assert "customer  acme" in out and "everything" in out and "1.00" in out and "left" in out
    assert cli.main(["budgets", str(tmp_path / "none.sqlite")]) == 1
    assert "SharedBudget(" in repr(shared) and read_ledgers(tmp_path / "none.sqlite") == []
    spans = tracer.finished_spans()
    assert not any(k.startswith("agent_tracer.guard") and "key" in k for s in spans for k in s.attributes)  # no guard action, no guard span
    assert sc.GUARD_KEY == "agent_tracer.guard.key"


def test_the_demo_shares_a_budget_and_the_costs_page_shows_its_limits(tmp_path):
    from fastapi.testclient import TestClient

    from agent_tracer import ui
    from agent_tracer.demo import fill

    fill(tmp_path, realistic=False)
    bluebell = ledger(tmp_path / "budgets.sqlite", "customer", "bluebell")
    assert bluebell.limit_usd == 0.20 and bluebell.spent <= 0.20 and bluebell.held == 0
    folder = Folder(tmp_path)
    folder.refresh()
    today = [r for r in summaries(folder) if not r.run_id.startswith("d")]  # the history is not under the shared budget
    # the ledger counts each run's cost, and tokens a provider did not itemise at the output price
    assert ledger(tmp_path / "budgets.sqlite", "all", "*").spent == pytest.approx(sum(r.cost + r.unexplained_max for r in today))
    limits = TestClient(ui.create_app(tmp_path, interval=0)).get("/api/costs").json()["limits"]
    assert [(r["scope"], r["key"], r["limit_usd"]) for r in limits] == [("customer", "bluebell", 0.20), ("all", "*", None)]
    assert limits[0]["left"] == pytest.approx(0.20 - bluebell.spent)
    fill(tmp_path, realistic=False)  # running the demo again starts today's shared spend again
    assert ledger(tmp_path / "budgets.sqlite", "customer", "bluebell").spent == pytest.approx(bluebell.spent)
