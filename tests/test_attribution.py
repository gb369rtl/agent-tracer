"""Who a run is for: user, customer and tags on every span, and cost added up by customer, user and day."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

import agent_tracer as at
from agent_tracer import cli, export, spend, ui
from agent_tracer import semconv as sc
from agent_tracer.demo import fill
from agent_tracer.guard import Budget, RunStopped
from agent_tracer.llm import Turn
from agent_tracer.runfiles import Folder
from agent_tracer.runview import RunSummary, summaries
from agent_tracer.sample import agent as sample
from agent_tracer.sample.runaways import Priced, healthy
from agent_tracer.tracer import Tracer

OPUS = "anthropic:claude-opus-5-5"
DAY = 86_400 * 10**9


def test_user_customer_and_tags_go_on_every_span():
    tracer = Tracer("desk")
    loop = Priced(lambda r: Turn(tool_calls=[("search", {"query": "refunds"})]))
    with pytest.raises(RunStopped), tracer.run("support-agent", budget=Budget(usd=1.00, repeated_calls=3), user="u-1042", customer="acme",
                                               tags=["chat", "beta", "chat"]):
        sample.run_agent("Can I get a refund?", loop, model=OPUS)
    spans = tracer.finished_spans()
    kinds = {s.attributes.get(sc.OPERATION) or ("guard" if sc.GUARD_LIMIT in s.attributes else "?") for s in spans}
    assert kinds == {sc.OP_INVOKE_AGENT, sc.OP_CHAT, sc.OP_EXECUTE_TOOL, "guard"}  # every kind of span is checked
    for s in spans:
        assert s.attributes[sc.USER_ID] == "u-1042" and s.attributes[sc.CUSTOMER_ID] == "acme", s.name
        assert list(s.attributes[sc.TAGS]) == ["chat", "beta"], s.name  # repeats dropped, order kept


def test_a_run_for_no_one_carries_no_labels_and_tags_must_be_a_list():
    tracer = Tracer("desk")
    with tracer.run("support-agent", user="  ", customer=None):
        sample.run_agent("Where is order 4471?", healthy(), model=OPUS)
    assert not any(k in s.attributes for s in tracer.finished_spans() for k in (sc.USER_ID, sc.CUSTOMER_ID, sc.TAGS))
    with pytest.raises(TypeError), tracer.run("support-agent", tags="chat"):
        pass


def test_at_run_takes_them_too(tmp_path, monkeypatch):
    from agent_tracer import defaults

    monkeypatch.setattr(defaults, "_tracer", None)
    at.configure(runs=tmp_path, export=None)
    with at.run("support-agent", customer="northwind", user="u-2210", tags=["email"]):
        sample.run_agent("Where is order 4472?", healthy(), model=OPUS)
    defaults._tracer.shutdown()
    folder = Folder(tmp_path)
    folder.refresh()
    (run,) = summaries(folder)
    assert (run.customer, run.user, run.tags) == ("northwind", "u-2210", ["email"])


def test_langfuse_gets_the_user_tags_and_customer_on_every_span():
    tracer = Tracer("desk")
    with tracer.run("support-agent", user="u-1042", customer="acme", tags=["chat"]):
        sample.run_agent("Where is order 4471?", healthy(), model=OPUS)
    request = export.encode(tracer.finished_spans())
    export.langfuse_mapping(request)
    for rs in request.resource_spans:
        for ss in rs.scope_spans:
            for span in ss.spans:
                attrs = {kv.key: kv.value for kv in span.attributes}
                assert attrs["langfuse.user.id"].string_value == "u-1042"
                assert [v.string_value for v in attrs["langfuse.trace.tags"].array_value.values] == ["chat"]  # a string array, as Langfuse asks
                assert attrs["langfuse.trace.metadata.customer"].string_value == "acme"


def test_a_run_still_being_written_is_already_attributed(tmp_path):
    runfile = tmp_path / "live.jsonl"
    tracer = Tracer("desk", export.JsonLinesExporter(runfile), batch=False)
    seen = []

    def watch(r):
        folder = Folder(tmp_path)
        folder.refresh()
        seen.extend(summaries(folder))
        return Turn(tool_calls=[("lookup_order", {"order_id": 4471})]) if len(r.messages) < 3 else Turn("Delivered.")

    with tracer.run("support-agent", customer="acme", user="u-1077"):
        sample.run_agent("Where is order 4471?", Priced(watch), model=OPUS)
    tracer.shutdown()
    during = seen[-1]
    assert during.status == "running" and (during.customer, during.user) == ("acme", "u-1077")


def summary(run_id, customer="", user="", day_offset=0, cost=0.01, status="completed", calls=2, tokens=(100, 10), tags=()):
    start = int(datetime(2026, 11, 17, 8, 26, 40, tzinfo=UTC).timestamp()) * 10**9 + day_offset * DAY
    from agent_tracer.runview import utc_day

    return RunSummary(trace_id=run_id * 4, run_id=run_id, agent="a", service="s", status=status, end_reason=status, stop="", start_ns=start,
                      last_ns=start + 10**9, duration_ms=1000, spans=3, model_calls=calls, tool_calls=1, input_tokens=tokens[0],
                      output_tokens=tokens[1], cost=cost, budget_usd=1.0, budget_steps=None, models=["m"], downgraded_to="", stand_in=False,
                      user=user, customer=customer, tags=list(tags), day=utc_day(start))


RUNS = [
    summary("r1", "acme", "u-1", 0, 0.10, tokens=(1000, 100)),
    summary("r2", "acme", "u-2", 1, 0.30, status="stopped", calls=5, tokens=(3000, 300)),
    summary("r3", "northwind", "u-3", 1, 0.50, tokens=(5000, 500)),
    summary("r4", "northwind", "u-3", 2, None, tokens=(7, 3)),  # a model with no price
    summary("r5", "", "", 2, 0.05, tokens=(50, 5)),  # for no one
]


def test_cost_adds_up_by_customer_dearest_first_with_unknown_costs_counted_apart():
    groups = {g.key: g for g in spend.breakdown(RUNS, "customer")}
    assert [g.key for g in spend.breakdown(RUNS, "customer")] == ["northwind", "acme", ""]  # no customer goes last
    acme, nw, none = groups["acme"], groups["northwind"], groups[""]
    assert (acme.runs, acme.model_calls, acme.input_tokens, acme.output_tokens, acme.stopped) == (2, 7, 4000, 400, 1)
    assert acme.cost == pytest.approx(0.40) and acme.cost_known and acme.others == ["u-1", "u-2"]
    assert nw.runs == 2 and nw.cost == pytest.approx(0.50) and nw.unknown_cost_runs == 1 and not nw.cost_known
    assert none.runs == 1 and none.cost == pytest.approx(0.05)
    assert sum(g.share for g in groups.values()) == pytest.approx(1.0) and acme.share == pytest.approx(0.40 / 0.95)


def test_cost_adds_up_by_user_and_by_utc_day_newest_first():
    users = {g.key: g for g in spend.breakdown(RUNS, "user")}
    assert users["u-3"].runs == 2 and users["u-3"].others == ["northwind"] and users["u-3"].unknown_cost_runs == 1
    days = spend.breakdown(RUNS, "day")
    assert [g.key for g in days] == ["2026-11-19", "2026-11-18", "2026-11-17"]
    assert [g.runs for g in days] == [2, 2, 1] and days[1].cost == pytest.approx(0.80) and days[1].others == ["acme", "northwind"]
    with pytest.raises(ValueError):
        spend.breakdown(RUNS, "tenant")


def test_field_filters_in_the_search():
    r2 = RUNS[1]
    assert r2.matches("customer:acme") and r2.matches("customer:ACME user:u-2") and not r2.matches("customer:acm")
    assert r2.matches("day:2026-11-18") and not r2.matches("day:2026-11-17") and r2.matches("status:stopped acme")
    assert RUNS[4].matches("customer:") and not r2.matches("customer:")  # an empty value finds the runs for no customer
    tagged = summary("t", tags=("chat",))
    assert tagged.matches("tag:chat") and not tagged.matches("tag:email") and tagged.matches("chat")


def test_the_table_and_csv_say_when_a_total_is_a_lower_bound():
    groups = spend.breakdown(RUNS, "customer")
    text = spend.table(groups, "customer")
    assert "northwind" in text and "≥0.5000" in text and "(no customer)" in text and "least that was spent" in text
    assert text.splitlines()[-3].startswith("total") and "≥0.9500" in text.splitlines()[-3]
    rows = list(csv.DictReader(io.StringIO(spend.to_csv(groups, "customer"))))
    assert [r["customer"] for r in rows] == ["northwind", "acme", ""]
    assert rows[0]["cost_complete"] == "false" and rows[1]["cost_usd"] == "0.40000000" and rows[1]["first_run_utc"] == "2026-11-17T08:26:40Z"


@pytest.fixture(scope="module")
def demo_runs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("runs")
    fill(folder, realistic=False)
    return folder


def test_the_demo_has_three_customers_over_three_days(demo_runs):
    folder = Folder(demo_runs)
    folder.refresh()
    runs = summaries(folder)
    assert {r.customer for r in runs} == {"acme", "northwind", "bluebell"} and all(r.user for r in runs)
    assert len({r.day for r in runs}) == 3 and len({r.user for r in runs}) == 6


def test_the_costs_command(demo_runs, capsys):
    assert cli.main(["costs", str(demo_runs), "--by", "day"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("day (UTC)") and out.count("\n20") == 3 and "stand-in" in out
    assert cli.main(["costs", str(demo_runs), "--by", "user", "--format", "csv", "-q", "customer:acme"]) == 0
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert {r["user"] for r in rows} == {"u-1042", "u-1077"}
    assert cli.main(["costs", str(demo_runs), "--status", "stopped"]) == 0
    assert "northwind" in capsys.readouterr().out


def test_the_costs_page_and_its_json(demo_runs):
    client = TestClient(ui.create_app(demo_runs, interval=0))
    page = client.get("/costs", params={"by": "day"})
    assert page.status_code == 200 and "Costs · agent-tracer" in page.text and "static/costs.js" in page.text
    data = json.loads(page.text.split("window.COSTS = ")[1].split("; window.STATUSES")[0].replace("<\\/", "</"))
    assert data["by"] == "day" and len(data["groups"]) == 3 and data["shown"] == data["total"]
    assert client.get("/static/costs.js").status_code == 200
    by_customer = client.get("/api/costs").json()
    assert [g["key"] for g in by_customer["groups"]][0] == "northwind"
    assert by_customer["cost"] == pytest.approx(sum(g["cost"] for g in by_customer["groups"]))
    runs_total = sum(r["cost"] or 0 for r in client.get("/api/runs").json()["runs"])
    assert by_customer["cost"] == pytest.approx(runs_total)  # every run is counted once
    acme = client.get("/api/costs", params={"by": "user", "q": "customer:acme", "status": "completed"}).json()
    assert {g["key"] for g in acme["groups"]} == {"u-1042", "u-1077"} and acme["shown"] < acme["total"]
    assert client.get("/api/costs", params={"by": "tenant"}).status_code == 400
    assert client.get("/api/costs", params={"status": "exploded"}).status_code == 400
    assert 'href="costs"' in client.get("/").text  # the runs index links to it
