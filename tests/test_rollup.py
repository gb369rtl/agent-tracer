"""A team's rollup with no service: runs folders from several people and machines merged (a run in two of them counted
once), and cost added up by user, repository and branch, in the command and in the browser's costs page.

The sessions are made up (coding/sample.py for Claude Code, coding/codex_sample.py for Codex); each "person" imports a
share of them with `--user`, as a team's members would import their own."""

from __future__ import annotations

import json
import os
import shutil
from datetime import timedelta
from pathlib import Path

import pytest

from agent_tracer import rollup, spend
from agent_tracer.cli import main
from agent_tracer.coding import claude_code as cc
from agent_tracer.coding import codex, codex_sample as cs, sample
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries

NODE = shutil.which("node")
REQUIRED = bool(os.environ.get("AGENT_TRACER_BROWSER_TESTS"))
needs_node = pytest.mark.skipif(NODE is None and not REQUIRED, reason="needs Node.js to run the in-browser viewer")


def share(root: Path, *ids: str) -> list[tuple[str, str]]:
    return [(n, t) for n, t in cc.discover(root) if any(i in n for i in ids)]


@pytest.fixture
def team(tmp_path) -> dict[str, Path]:
    """Alice's laptop (session A, the session B she resumed from it, and C) and desktop (A again, as a synced folder would), Bob's (D and E), and Carol's, who uses Codex in two
    repositories. Each is a runs folder, as `agent-tracer import` leaves it."""
    projects = tmp_path / "claude" / "projects"
    sample.write(projects)
    folders = {name: tmp_path / name for name in ("alice-laptop", "alice-desktop", "bob", "carol")}
    for name, ids in (("alice-laptop", (sample.SESSION_A, sample.SESSION_B, sample.SESSION_C)), ("alice-desktop", (sample.SESSION_A,)),
                      ("bob", (sample.SESSION_D, sample.SESSION_E))):
        user = name.split("-")[0]
        cc.write_runs(cc.import_texts(share(projects, *ids), cc.Options(user=user, billing="plan")), folders[name] / "claude-code")
    sessions = tmp_path / "codex" / "sessions"
    cs.write(sessions)
    other = cs.Rollout("019ab3f0-1111-7222-8333-444455556666", at=cs.DAY + timedelta(days=1), cwd="/home/dev/api",
                       git={"branch": "main", "commit_hash": "1" * 40, "repository_url": None})
    other.context("gpt-5.4")
    other.prompt("add the health endpoint")
    other.tokens((8000, 0, 200, 0))
    other.write(sessions)
    stats = codex.import_texts(codex.discover(sessions), cc.Options(user="carol", billing="plan"))
    cc.write_runs(stats, folders["carol"] / "codex")
    codex.write_limits(stats, folders["carol"] / "codex")
    return folders


def runs_of(folder: Path):
    f = Folder(folder)
    f.refresh()
    return summaries(f)


# ---- merging -------------------------------------------------------------------------------------------------
def test_a_run_in_two_folders_is_counted_once(team, tmp_path):
    out = tmp_path / "team"
    r = rollup.merge(list(team.values()), out)
    assert r.folders == 4 and r.identical == 1 and r.renamed == 0  # session A's file, in both of Alice's folders
    separate = [x for name in team for x in runs_of(team[name])]
    together = runs_of(out)
    assert r.runs_in == len(separate) and r.runs_out == len(together) == len(separate) - 2  # session A and its subagent, once each
    assert len({x.trace_id for x in together}) == len(together)
    cost = lambda runs: sum(x.cost or 0 for x in runs)  # noqa: E731
    assert cost(together) == pytest.approx(cost([x for n in ("alice-laptop", "bob", "carol") for x in runs_of(team[n])]), abs=1e-9)


def test_merging_again_adds_nothing_and_changes_nothing(team, tmp_path):
    out = tmp_path / "team"
    first = rollup.merge(list(team.values()), out)
    before = {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    again = rollup.merge(list(team.values()), out)
    assert again.copied == 0 and again.renamed == 0 and again.runs_out == first.runs_out
    assert {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()} == before


def test_the_same_session_imported_at_two_moments_is_kept_beside_and_not_counted_twice(team, tmp_path):
    older = tmp_path / "older"
    src = next((team["alice-laptop"]).rglob(f"{sample.SESSION_A}.jsonl"))
    cut = older / "claude-code" / src.parent.name / src.name
    cut.parent.mkdir(parents=True)
    cut.write_text(src.read_text(encoding="utf-8").splitlines(True)[0], encoding="utf-8")  # the session's own run, without its subagent's
    out = tmp_path / "team"
    r = rollup.merge([older, team["alice-laptop"]], out)
    assert r.renamed == 1 and len(list(out.rglob(f"{sample.SESSION_A}*.jsonl"))) == 2
    a = next(x for x in runs_of(out) if x.run_id == sample.SESSION_A)
    assert a.model_calls == 8 and a.cost == pytest.approx(0.396314, abs=1e-9)  # the longer file's spans, each once


def test_merge_will_not_write_into_a_folder_it_merges_and_names_a_missing_one(team, tmp_path):
    with pytest.raises(ValueError, match="is one of the folders to merge"):
        rollup.merge([team["bob"]], team["bob"])
    with pytest.raises(ValueError, match="is not a folder"):
        rollup.merge([tmp_path / "nowhere"], tmp_path / "team")


def test_codex_plan_figures_are_merged_by_record(team, tmp_path):
    out = tmp_path / "team"
    r = rollup.merge([team["carol"], team["carol"]], out)
    records, found = codex.read_limits(out)
    assert r.limits == len(records) == 8 and [p.name for p in found] == ["codex-rate-limits.json"]


def test_the_merge_command(team, tmp_path, capsys):
    out = tmp_path / "team"
    assert main(["merge", *map(str, team.values()), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "Merged 4 folders" in text and "1 already there" in text and "(2 were in more than one folder)" in text
    assert main(["merge", str(out), "--out", str(out)]) == 1 and "is one of the folders to merge" in capsys.readouterr().out


# ---- adding it up ----------------------------------------------------------------------------------------------
def test_cost_by_user_repository_and_branch(team, tmp_path):
    out = tmp_path / "team"
    rollup.merge(list(team.values()), out)
    runs = runs_of(out)
    by_user = {g.key: g for g in spend.breakdown(runs, "user")}
    assert sorted(by_user) == ["alice", "bob", "carol"]
    for name in ("alice", "bob", "carol"):
        mine = [x for x in runs if x.user == name]
        assert by_user[name].runs == len(mine) and by_user[name].cost == pytest.approx(sum(x.cost or 0 for x in mine), abs=1e-9)
    assert by_user["alice"].runs == 4  # session A and its subagent, once, B and C
    repos = {g.key: g for g in spend.breakdown(runs, "repo")}
    assert sorted(repos) == ["api", "shop"] and repos["api"].runs == 1 and repos["api"].others == ["carol"]
    assert repos["shop"].others == ["alice", "bob", "carol"] and repos["shop"].runs == len(runs) - 1
    assert sum(g.cost for g in repos.values()) == pytest.approx(sum(x.cost or 0 for x in runs), abs=1e-9)
    branches = {g.key: g for g in spend.breakdown(runs, "branch")}
    assert {"main (shop)", "main (api)", "fix/cart-total (shop)", "gb/cart-total (shop)"} <= set(branches)  # main is two different branches
    assert branches["main (api)"].others == ["carol"] and branches["fix/cart-total (shop)"].others == ["alice"]
    assert [g.key for g in spend.breakdown(runs, "repo")][0] in ("shop", "api") and spend.breakdown([], "repo") == []


def test_a_run_with_no_repo_goes_last_in_a_group_of_its_own(tmp_path):
    folder = tmp_path / "runs"
    cc.write_runs(cc.import_texts([("a/s.jsonl", json.dumps({"type": "user", "sessionId": "s1", "uuid": "u1", "timestamp": "2026-11-30T09:00:00.000Z",
                                                              "message": {"role": "user", "content": "hi"}}) + "\n")]), folder)
    groups = spend.breakdown(runs_of(folder), "repo")
    assert [g.key for g in groups] == [""] and spend.table(groups, "repo").splitlines()[1].startswith("(no repo)")


def test_the_costs_command_by_repo_and_branch(team, tmp_path, capsys):
    out = tmp_path / "team"
    rollup.merge(list(team.values()), out)
    assert main(["costs", str(out), "--by", "repo"]) == 0
    table = capsys.readouterr().out
    assert table.splitlines()[0].startswith("repo") and any(line.startswith("shop ") for line in table.splitlines()) and any(line.startswith("api ") for line in table.splitlines())
    assert main(["costs", str(out), "--by", "branch", "--format", "csv"]) == 0
    csv_text = capsys.readouterr().out
    assert csv_text.splitlines()[0].startswith("branch,runs,") and "main (api)," in csv_text and "fix/cart-total (shop)," in csv_text
    assert main(["costs", str(out), "--by", "user", "-q", "repo:api"]) == 0
    only = capsys.readouterr().out
    assert "carol" in only and "alice" not in only and "bob" not in only


# ---- the browser ----------------------------------------------------------------------------------------------------
@needs_node
def test_the_browsers_costs_page_adds_up_the_same_groups(team, tmp_path, monkeypatch):
    """Cost by repository and branch (and the rest) for a team's merged folders, in the viewer and in the browser."""
    from test_live import browser_side, python_side, same

    out = tmp_path / "team"
    rollup.merge(list(team.values()), out)
    folder = Folder(out)
    folder.refresh()
    now = max(s.end_ns for s in folder.spans.values())
    queries = ("repo:api", "branch:main", "branch:main repo:shop", "repo:", "user:alice repo:shop")  # the search the groups' links use
    theirs = browser_side(out, now, queries)
    assert theirs.pop("torn") == []
    ours = python_side(out, now, monkeypatch, queries)
    same(ours, theirs)
    assert theirs["costs"]["q:repo:api"]["shown"] == 1 and theirs["costs"]["q:repo:"]["shown"] == 0 and theirs["costs"]["q:branch:main"]["shown"] > 1
    assert {g["key"] for g in theirs["costs"]["repo-all"]["groups"]} == {"shop", "api"}
    assert "main (api)" in {g["key"] for g in theirs["costs"]["branch-all"]["groups"]}
