"""Stage 6: one run can be read step by step, in the terminal and on the timeline page."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from agent_tracer import cli
from agent_tracer.demo import demo
from agent_tracer.runview import build, runs_in, stop_point
from agent_tracer.timeline import app, page


@pytest.fixture(scope="module")
def runfile(tmp_path_factory):
    return demo(tmp_path_factory.mktemp("runs") / "demo.jsonl", realistic=False)


def test_every_run_in_the_file_is_listed(runfile):
    runs = runs_in(runfile)
    assert [r["run_id"] for r in runs] == ["ok-1", "ok-2", "ok-3", "ok-4", "loop", "spend"]
    assert runs[-1]["end_reason"] == "stopped: usd" and runs[0]["end_reason"] == "completed"


def test_a_completed_run_reads_in_one_sentence(runfile):
    v = build(runfile, "ok-1")
    assert v.verdict.startswith("Completed in 2 model calls for $0.00") and "of the $1.00 budget" in v.verdict
    assert [r.kind for r in v.rows] == ["model", "tool", "model"]
    assert v.rows[-1].total == pytest.approx(v.cost)


def test_the_loop_collapses_and_the_verdict_names_it(runfile):
    v = build(runfile, "loop")
    assert "search kept getting the same result" in v.verdict
    (rep,) = v.repeats
    assert (rep.tool, rep.count, rep.same_result) == ("search", 3, True)
    text = cli.render(v)
    assert "search ×3" in text and "block (repeated_calls" in text
    assert "×" not in cli.render(v, collapse=False)  # --all shows every call
    assert "the median of this agent's other 5 runs" in v.compared


def test_the_downgrade_and_the_stop_are_both_in_the_verdict(runfile):
    v = build(runfile, "spend")
    assert v.models == ["claude-opus-5-5", "claude-haiku-5-5"]
    assert "over the $0.60 limit" in v.verdict and "Moved to claude-haiku-5-5 after model call 3" in v.verdict
    assert v.cost <= 0.60
    assert all(r.reserved is not None for r in v.rows if r.kind == "model")


def test_would_stop_finds_the_call_a_lower_limit_refuses(runfile):
    v = build(runfile, "spend")
    at = stop_point(v, 0.25)
    assert at.step == 3 and at.name == "claude-opus-5-5"
    assert stop_point(v, 100.0) is None


def test_a_run_whose_process_died_is_still_readable(runfile, tmp_path):
    lines = runfile.read_text(encoding="utf-8").splitlines()
    cut = tmp_path / "cut.jsonl"
    cut.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")  # the root span of the last run never arrived
    v = build(cut, "spend")
    assert not v.finished and v.verdict.startswith("Still running, or the process stopped")


def test_the_page_carries_the_run_and_cannot_be_broken_out_of(runfile):
    v = build(runfile, "loop")
    v.rows[0].content["gen_ai.output.messages"] = "</script><script>alert(1)</script>"
    html = page(v)
    assert "</script><script>alert(1)" not in html and r"<\/script>" in html
    assert "window.LIVE = false" in html and "B612" in html


def test_the_live_page_and_its_api(runfile):
    client = TestClient(app(runfile))
    assert "window.LIVE = true" in client.get("/").text
    data = client.get("/api/run", params={"run": "loop"}).json()
    assert data["run_id"] == "loop" and data["repeats"][0]["count"] == 3


def test_the_cli_commands(runfile, tmp_path, capsys):
    assert cli.main(["runs", str(runfile)]) == 0
    assert cli.main(["show", str(runfile), "--run", "spend"]) == 0
    assert cli.main(["would-stop", str(runfile), "--run", "spend", "--usd", "0.25"]) == 0
    assert cli.main(["timeline", str(runfile), "--run", "loop", "-o", str(tmp_path / "loop.html")]) == 0
    assert cli.main(["case", str(runfile), "--run", "loop", "--case", "refund-loop"]) == 0
    out = capsys.readouterr().out
    assert "would have refused model call 3" in out and "tg import-otel" in out
    assert json.loads(page(build(runfile, "loop")).split("window.RUN = ")[1].split("; window.LIVE")[0].replace(r"<\/", "</"))["run_id"] == "loop"
