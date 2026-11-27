"""The viewer: the runs index, each run's page, their JSON, and a run that is still being written."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from agent_tracer import cli, export, ui
from agent_tracer.demo import fill
from agent_tracer.guard import Budget
from agent_tracer.llm import Turn
from agent_tracer.sample import agent as sample
from agent_tracer.sample.runaways import Priced
from agent_tracer.tracer import Tracer


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("runs")
    fill(folder, realistic=False)
    return folder


@pytest.fixture
def client(runs):
    return TestClient(ui.create_app(runs, interval=0))


def _embedded(html: str) -> dict:
    return json.loads(html.split("window.INDEX = ")[1].split("; window.STATUSES")[0].replace("<\\/", "</"))


def test_the_index_lists_every_run_newest_first(client, runs):
    page = client.get("/")
    assert page.status_code == 200 and "Runs · agent-tracer" in page.text and "calls no model" in page.text
    data = _embedded(page.text)
    assert data["total"] == 19 and data["counts"] == {"completed": 14, "stopped": 4, "error": 1, "running": 0, "unfinished": 0}
    assert data["runs"][0]["run_id"] == "live" and data["runs"][-1]["run_id"] == "d2-1"  # the history, two days back, is oldest
    assert data["stand_in"] == 19 and data["where"] == str(runs) and data["files"] == 6
    loop = next(r for r in data["runs"] if r["run_id"] == "loop")
    assert (loop["status"], loop["stop"], loop["model_calls"], loop["budget_usd"]) == ("stopped", "loop: search ×4", 6, 1.0)
    for asset in ("static/runs.js", "static/runs.css", "static/tokens.css", "static/fonts.css", "static/fonts/B612-Regular.woff2"):
        assert client.get("/" + asset).status_code == 200, asset


def test_the_index_filters_by_status_and_words(client):
    stopped = client.get("/api/runs", params={"status": "stopped"}).json()
    assert [r["run_id"] for r in stopped["runs"]] == ["live", "quota", "spend", "loop"] and stopped["total"] == 19
    assert [r["run_id"] for r in client.get("/api/runs", params={"q": "haiku"}).json()["runs"]] == ["spend"]
    assert [r["run_id"] for r in client.get("/api/runs", params={"q": "LLMError opus"}).json()["runs"]] == ["overloaded"]
    bad = client.get("/api/runs", params={"status": "exploded"})
    assert bad.status_code == 400 and "status is one of completed" in bad.json()["detail"]


def test_a_run_opens_on_its_timeline(client, runs):
    trace = next(r["trace_id"] for r in client.get("/api/runs").json()["runs"] if r["run_id"] == "spend")
    page = client.get(f"/run/{trace}")
    assert page.status_code == 200 and "window.LIVE = false" in page.text and "window.SERVED" in page.text
    assert '"index": "../"' in page.text and "../static/fonts.css" in page.text and "fonts.googleapis.com" not in page.text
    assert f"tg import-otel {runs / 'demo.jsonl'}" in page.text  # the test-case command names the run's own file
    view = client.get(f"/api/run/{trace}").json()
    assert view["run_id"] == "spend" and view["status"] == "stopped" and view["stand_in"] is True and view["rows"]


def test_a_missing_run_is_a_page_not_a_traceback(client):
    page = client.get("/run/0123456789abcdef0123456789abcdef")
    assert page.status_code == 404 and "No run 0123456789abcdef" in page.text and "all runs" in page.text
    api = client.get("/api/run/0123456789abcdef0123456789abcdef")
    assert api.status_code == 404 and api.json()["error"].startswith("no run")


def test_health_says_what_is_read_and_that_no_model_is_called(client, runs):
    health = client.get("/healthz").json()
    assert health["status"] == "ok" and health["runs"] == 19 and health["runs_dir"] == str(runs) and health["exists"]
    assert health["model"].startswith("none")


def test_an_empty_or_missing_folder_says_how_to_fill_it(tmp_path):
    client = TestClient(ui.create_app(tmp_path / "not-yet", interval=0))
    data = _embedded(client.get("/").text)
    assert data["exists"] is False and data["total"] == 0 and data["runs"] == []
    assert client.get("/healthz").json()["exists"] is False


def test_a_run_being_written_shows_as_running_then_ends(tmp_path):
    runfile = tmp_path / "runs" / "live.jsonl"
    tracer = Tracer("desk", export.JsonLinesExporter(runfile), batch=False)
    client = TestClient(ui.create_app(runfile.parent, interval=0))
    seen = []

    pages = []

    def watch(r):
        seen.append(client.get("/api/runs").json())  # read while the run is still open
        if seen[-1]["runs"]:
            pages.append(client.get(f"/run/{seen[-1]['runs'][0]['trace_id']}").text)
        return Turn(tool_calls=[("lookup_order", {"order_id": 4471})]) if len(r.messages) < 3 else Turn("Delivered.")

    with tracer.run("support-agent", budget=Budget(usd=1.00, steps=10), run_id="watched"):
        sample.run_agent("Where is order 4471?", Priced(watch))
    tracer.shutdown()
    during = seen[-1]["runs"][0]
    assert during["status"] == "running" and during["model_calls"] == 1 and during["tool_calls"] == 1
    assert during["agent"] == "support-agent" and during["budget_usd"] == 1.0  # known before the run's own span arrives
    trace = during["trace_id"]
    assert "window.LIVE = true" in pages[-1] and '"status": "running"' in pages[-1]
    after = client.get("/api/runs").json()
    assert after["runs"][0]["status"] == "completed" and after["version"] > seen[-1]["version"]
    assert client.get(f"/api/run/{trace}").json()["finished"] is True


def test_nothing_in_a_run_can_break_out_of_the_page(tmp_path):
    runfile = tmp_path / "evil.jsonl"
    tracer = Tracer("</script><script>alert(1)</script>", export.JsonLinesExporter(runfile), batch=False)
    with tracer.run("</script><script>alert(2)</script>", run_id="</script>"):
        sample.run_agent("hi", Priced([Turn("hello")]))
    tracer.shutdown()
    client = TestClient(ui.create_app(tmp_path, interval=0))
    html = client.get("/").text
    assert "</script><script>alert" not in html and _embedded(html)["runs"][0]["run_id"] == "</script>"
    trace = _embedded(html)["runs"][0]["trace_id"]
    assert "</script><script>alert" not in client.get(f"/run/{trace}").text


def test_the_ui_and_serve_commands(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ui, "serve", lambda *a: calls.append(a))
    monkeypatch.setenv("AGENT_TRACER_RUNS", str(tmp_path / "env-runs"))
    assert cli.main(["ui"]) == 0
    assert cli.main(["ui", "--runs", str(tmp_path), "--host", "0.0.0.0", "--port", "8045"]) == 0
    assert cli.main(["serve", str(tmp_path / "one.jsonl"), "--run", "loop"]) == 0
    assert calls == [(tmp_path / "env-runs", "127.0.0.1", 8040, None), (tmp_path, "0.0.0.0", 8045, None),
                     (tmp_path / "one.jsonl", "127.0.0.1", 8040, "loop")]
