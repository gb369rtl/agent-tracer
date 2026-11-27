"""The demo fills a runs folder, offline, so the viewer has something to show the first time."""

from __future__ import annotations

from agent_tracer import cli
from agent_tracer.demo import fill
from agent_tracer.runfiles import Folder
from agent_tracer.runview import build, summaries


def test_the_demo_fills_the_runs_folder_with_every_kind_of_run(tmp_path):
    written = fill(tmp_path, realistic=False)
    assert [p.name for p in written] == ["demo-history.jsonl", "demo.jsonl", "demo-error.jsonl", "demo-gemini.jsonl", "demo-quota.jsonl", "live"]
    assert list((tmp_path / "live").glob("spool-*.jsonl"))  # the live run went through the disk spool
    folder = Folder(tmp_path)
    folder.refresh()
    runs = {r.run_id: r for r in summaries(folder)}
    assert {k: r.status for k, r in runs.items()} == {
        "ok-1": "completed", "ok-2": "completed", "ok-3": "completed", "ok-4": "completed",
        "loop": "stopped", "spend": "stopped", "overloaded": "error", "hidden": "completed", "quota": "stopped", "live": "stopped",
        **{f"d2-{i}": "completed" for i in range(1, 5)}, **{f"d1-{i}": "completed" for i in range(1, 6)}}
    days = sorted({r.day for r in runs.values()})
    assert len(days) == 3 and {r.day for k, r in runs.items() if k.startswith("d2-")} == {days[0]}  # the history is dated back
    assert all(r.stand_in for r in runs.values())  # every run says it was recorded with the stand-in
    assert runs["live"].stop == "dollar limit $1.00" and runs["live"].cost <= 1.00 and runs["live"].model_calls > 10
    assert runs["overloaded"].stop == "LLMError in claude-opus-5-5"
    assert runs["quota"].stop == "customer bluebell: $0.20 a day"  # stopped by a limit it shares with bluebell's other runs


def test_running_the_demo_again_replaces_its_runs(tmp_path):
    fill(tmp_path, realistic=False)
    fill(tmp_path, realistic=False)
    folder = Folder(tmp_path)
    folder.refresh()
    assert len(summaries(folder)) == 19


def test_the_demo_command(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENT_TRACER_RUNS", str(tmp_path / "from-env"))
    assert cli.main(["demo", "--fast"]) == 0
    assert (tmp_path / "from-env" / "demo.jsonl").exists()
    assert cli.main(["demo", "--fast", "--out", str(tmp_path / "one.jsonl")]) == 0  # the earlier form still works
    assert len({r.run_id for r in summaries(_read(tmp_path / "one.jsonl"))}) == 6
    out = capsys.readouterr().out
    assert "stand-in model" in out and "agent-tracer ui" in out
    assert "(stand-in model)" in cli.header(build(tmp_path / "one.jsonl", "loop"))


def _read(path):
    folder = Folder(path)
    folder.refresh()
    return folder
