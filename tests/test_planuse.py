"""The usage-limit explainer: each prompt's share of its 5-hour window and week, days when a prompt cost more or the
cache was written more, and, with the plan's own figures from the status line, days when the plan counted more of its
window per API-equivalent dollar. And the status line command that records those figures."""

from __future__ import annotations

import io
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from agent_tracer import planuse
from agent_tracer.cli import main
from agent_tracer.coding import claude_code as cc
from agent_tracer.coding import sample, statusline
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries


def folder_of(root: Path, billing: str = "unknown") -> Folder:
    cc.write_runs(cc.import_texts(cc.discover(root), cc.Options(billing=billing)), root.parent / "runs")
    f = Folder(root.parent / "runs")
    f.refresh()
    return f


@pytest.fixture
def projects(tmp_path) -> Path:
    root = tmp_path / "projects"
    sample.write(root)
    return root


def test_each_prompts_share_of_its_window_with_its_subagents(projects):
    f = folder_of(projects)
    p = planuse.explain(summaries(f), f.traces())
    assert [(w["calls"], w["prompts"]) for w in p["windows"]] == [(2, 1), (28, 5), (9, 1)]
    w = p["windows"][1]  # 09:00 to 14:00 UTC on 30 November: sessions A, D and E
    first = w["top"][0]
    a_first_prompt = (129936 + 22186 + 22256 + 17660 + 10920 + 10440) / 1e6 + 0.0033056  # its six calls, and the subagent it started
    assert first["prompt"].startswith("The cart total test fails on rounding. Fix it. The price API key is [secret:anth")
    assert first["usd"] == pytest.approx(a_first_prompt, abs=1e-9) and first["share"] == round(a_first_prompt / w["usd"], 4)
    assert w["week_share"] == round(w["usd"] / p["weeks"][0]["usd"], 4)
    survey = next(t for t in w["top"] if t["prompt"].startswith("Survey"))
    assert survey["calls"] == 2 + 7  # the fan-out's seven subagents count to the prompt that started them
    assert p["note"].startswith("Anthropic does not publish how a plan's limits weigh")


def test_api_billed_sessions_are_left_out(projects):
    f = folder_of(projects, billing="api")
    assert planuse.explain(summaries(f), f.traces())["windows"] == []


def _days(root: Path, prices: list[tuple[int, int]]) -> None:
    """One session a day, one prompt each: (cache writes, output) per day."""
    for d, (write, out) in enumerate(prices):
        session = f"00000000-0000-4000-8000-00000000000{d}"
        w = sample._Writer(session, "main")
        t = sample.DAY + timedelta(days=d - len(prices))
        w.prompt(t, f"Day {d}: fix the next bug.")
        w.response(t + timedelta(seconds=3), f"msg_day{d}", f"req_day{d}", sample.SONNET, sample._usage(5, write_5m=write, read=20000, out=out),
                   [sample._text("Done.")], stop="end_turn")
        w.write(root / sample.PROJECT_DIR / f"{session}.jsonl")


def test_a_day_when_a_prompt_cost_more_is_flagged(tmp_path):
    root = tmp_path / "projects"
    _days(root, [(4000, 300), (4200, 320), (3900, 310), (16000, 900)])
    f = folder_of(root)
    days = planuse.explain(summaries(f), f.traces())["days"]
    assert [d["flags"] for d in days[:3]] == [[], [], []]
    texts = [x["text"] for x in days[3]["flags"]]
    assert texts[0].startswith("price per prompt ") and texts[0].endswith("x the median of the 3 days before")
    assert texts[1].startswith("share of tokens written to the cache ")


def test_with_the_plans_own_figures_a_day_that_used_more_of_its_window_is_flagged(tmp_path):
    root = tmp_path / "projects"
    _days(root, [(4000, 300)] * 4)
    f = folder_of(root, billing="plan")
    runs = summaries(f)
    starts = sorted(r.start_ns for r in runs)
    snaps = [{"session": "x", "five_hour": {"used_percentage": pct, "resets_at": s // 10**9 + 3600}} for s, pct in zip(starts, (4.0, 4.2, 3.9, 9.5))]
    use = planuse.window_use(runs, f.traces(), snaps)
    assert [d["flag"] == "" for d in use] == [True, True, True, False]
    assert use[3]["flag"].startswith("the plan counted 2.4x more of its 5-hour window per API-equivalent dollar than the median of the 3 days before")


# ---- the status line ----------------------------------------------------------------------------------------------
STATUS = {"session_id": "s1", "model": {"id": "claude-opus-5-5", "display_name": "Opus"}, "cost": {"total_cost_usd": 0.4021},
          "rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": 1764500000}, "seven_day": {"used_percentage": 41.2, "resets_at": 1764900000}}}


def test_the_status_line_records_the_plans_figures_once_each(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_TRACER_STATE", str(tmp_path))
    for _ in range(2):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(STATUS)))
        assert main(["statusline"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("5h 24% (resets ") and out[0].endswith("· week 41% · session $0.40 API-equivalent")
    records = (tmp_path / statusline.LOG).read_text().splitlines()
    assert len(records) == 1 and json.loads(records[0])["five_hour"]["used_percentage"] == 23.5  # the same figures twice: once
    assert statusline.plan_sessions(tmp_path) == {"s1"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "s2", "cost": {"total_cost_usd": 1.0}})))  # an API-key session
    main(["statusline", "--then", "echo my own line"])
    assert capsys.readouterr().out == "my own line\n" and statusline.plan_sessions(tmp_path) == {"s1"}


def test_sessions_the_status_line_saw_on_a_plan_import_as_plan_billed(projects, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_TRACER_STATE", str(tmp_path / "state"))
    statusline.record({**STATUS, "session_id": sample.SESSION_A}, tmp_path / "state")
    assert main(["import", "claude-code", str(projects), "--out", str(tmp_path / "out")]) == 0
    assert "Sessions the status line saw on a plan are labelled plan-billed (1 known)." in capsys.readouterr().out
    f = Folder(tmp_path / "out")
    f.refresh()
    billing = {r.run_id: r.billing for r in summaries(f)}
    assert billing[sample.SESSION_A] == "plan" and billing[sample.SESSION_B] == "unknown"


def test_the_limits_command(projects, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_TRACER_STATE", str(tmp_path / "state"))
    folder_of(projects)
    assert main(["limits", str(projects.parent / "runs")]) == 0
    out = capsys.readouterr().out
    assert "13 coding-agent runs not billed to an API key." in out and "  43%  $0.2167  The cart total test fails" in out
    assert "use `agent-tracer statusline` as Claude Code's status line" in out


def test_install_can_add_the_status_line_and_keeps_one_of_your_own(tmp_path, monkeypatch, capsys):
    config = tmp_path / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    assert main(["guard", "install", "--statusline", "--yes"]) == 0
    settings = json.loads((config / "settings.json").read_text())
    assert settings["statusLine"]["command"].endswith("-m agent_tracer statusline")
    assert main(["guard", "uninstall", "--yes"]) == 0 and not (json.loads((config / "settings.json").read_text()))
    (config / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": "~/.claude/statusline.sh"}}))
    capsys.readouterr()
    assert main(["guard", "install", "--statusline", "--yes"]) == 0
    assert '-m agent_tracer statusline --then "~/.claude/statusline.sh"' in capsys.readouterr().out
    assert json.loads((config / "settings.json").read_text())["statusLine"]["command"] == "~/.claude/statusline.sh"
