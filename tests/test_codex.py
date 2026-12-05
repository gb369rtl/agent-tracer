"""Codex sessions imported as runs: each request counted once (a repeated token_count, a fork or subagent replaying its
parent's history), priced by hand-checkable rules, secrets masked, and the in-browser importer (web/sessions.js under
Node) giving the same spans as `agent-tracer import codex`.

The sessions are made up (coding/codex_sample.py), in the shape Codex's docs and ccusage's notes describe; nothing under
~/.codex is read."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_tracer import runview
from agent_tracer import semconv as sc
from agent_tracer.cli import main
from agent_tracer.coding import claude_code as cc
from agent_tracer.coding import codex, codex_sample as cs, sample, tables
from agent_tracer.coding.otlp import lines
from agent_tracer.runfiles import Folder
from test_sessions import comparable

ROOT = Path(__file__).parents[1]
DUMP = ROOT / "tests" / "sessions_dump.cjs"
NODE = shutil.which("node")
REQUIRED = bool(os.environ.get("AGENT_TRACER_BROWSER_TESTS"))
needs_node = pytest.mark.skipif(NODE is None and not REQUIRED, reason="needs Node.js to run the in-browser importer")

# Prices (dollars per million tokens, prices.yaml: OpenAI's page read 2026-11-27, Standard tier)
# gpt-5.4: input 2.50, cached input 0.25, output 15.00;  gpt-5.4-mini: 0.75, 0.075, 4.50
# a request's cost is (input - cached) * input + cached * cache_read + output * output, reasoning being inside output
MAIN_REQUESTS = [(12000, 0, 300), (12600, 12000, 180), (13000, 12600, 150), (13300, 13000, 140), (13400, 13300, 420), (13900, 13400, 260), (14200, 13900, 210)]
MAIN_COSTS = [34500, 7200, 6400, 6100, 9875, 8500, 7375]  # micro-dollars, by hand


@pytest.fixture
def sessions(tmp_path: Path) -> Path:
    root = tmp_path / "codex" / "sessions"
    cs.write(root)
    return root


def imported(root: Path, **options) -> cc.Imported:
    return codex.import_texts(codex.discover(root), cc.Options(**options))


def run_of(stats: cc.Imported, run_id: str):
    return next(t for t in stats.traces if str(t.spans[0].attrs[sc.RUN_ID]).startswith(run_id))


def calls(trace) -> list:
    return [s for s in trace.spans if s.attrs.get(sc.OPERATION) == sc.OP_CHAT]


# ---- counting -----------------------------------------------------------------------------------------------
def test_each_request_is_counted_once(sessions):
    """A token_count written again with the same figures (Codex does when only the rate limits changed), and one with no
    figures at all, add nothing: a request is when the cumulative total advances, and it is the request's own usage."""
    stats = imported(sessions)
    a = run_of(stats, cs.MAIN)
    assert [(s.attrs[sc.INPUT_TOKENS], s.attrs[sc.CACHE_READ_TOKENS], s.attrs[sc.OUTPUT_TOKENS]) for s in calls(a)] == MAIN_REQUESTS
    assert a.spans[0].attrs[sc.INPUT_TOKENS] == sum(r[0] for r in MAIN_REQUESTS) and a.spans[0].attrs[sc.OUTPUT_TOKENS] == sum(r[2] for r in MAIN_REQUESTS)
    assert a.spans[0].attrs[sc.RUN_STEPS] == 7
    assert stats.copies == 2  # the repeated token_count, and its copy in the subagent's replay of the history


def test_a_subagents_replayed_history_is_not_counted_again(sessions):
    """ccusage counted Codex subagents 91 times over (ccusage#950): a subagent's rollout begins with its parent's history,
    usage included. Its leading requests that equal the parent's, as a prefix, are the parent's."""
    stats = imported(sessions)
    assert stats.replays == 3
    child = run_of(stats, cs.CHILD)
    assert [(s.attrs[sc.INPUT_TOKENS], s.attrs[sc.CACHE_READ_TOKENS], s.attrs[sc.OUTPUT_TOKENS]) for s in calls(child)] == [(3000, 0, 200), (3400, 3000, 120)]
    assert stats.model_calls == 7 + 2 + 2  # the main session, the subagent's own, and the session with no prices
    a = run_of(stats, cs.MAIN)
    assert child.spans[0].attrs[sc.PARENT_RUN] == a.trace and child.spans[0].attrs[sc.DEPTH] == 1
    assert child.spans[0].attrs[sc.AGENT_NAME] == "subagent" and child.spans[0].attrs[sc.PROMPTS] == 1  # its own prompt, not the parent's replayed one
    spawn = next(s for s in a.spans if s.attrs.get(sc.TOOL_NAME) == "spawn_agent")
    assert spawn.attrs[sc.CHILD_RUN] == child.trace  # the tool result names the subagent's thread id


def test_a_fork_whose_parent_is_not_there_says_replayed_usage_may_be_counted_twice(sessions, tmp_path):
    alone = [(n, t) for n, t in codex.discover(sessions) if cs.CHILD in n]
    stats = codex.import_texts(alone)
    assert stats.unverified == 1 and stats.replays == 0 and stats.model_calls == 5
    assert sc.PARENT_RUN not in stats.traces[0].spans[0].attrs


def test_the_same_session_in_sessions_and_archived_sessions_is_counted_once(sessions):
    files = codex.discover(sessions)
    both = files + [(f"archived/{n}", t) for n, t in files if cs.MAIN in n]
    stats = codex.import_texts(both)
    assert stats.model_calls == 11 and stats.copies == 2 + 7  # the repeated token_count twice, and the archived copy's seven requests


# ---- prices, worked by hand ------------------------------------------------------------------------------
def test_cached_input_is_read_at_the_cache_price_and_reasoning_is_inside_output(sessions):
    a = run_of(imported(sessions), cs.MAIN)
    for span, micro in zip(calls(a), MAIN_COSTS):
        assert span.attrs[sc.COST_USD] == pytest.approx(micro / 1e6, abs=1e-12)
        assert span.attrs[sc.COST_SOURCE] == "price_table" and span.attrs[sc.PROVIDER] == "openai"
    inp, cached, out = MAIN_REQUESTS[1]
    assert MAIN_COSTS[1] == (inp - cached) * 2.5 + cached * 0.25 + out * 15.0
    assert a.spans[0].attrs[sc.RUN_COST_USD] == pytest.approx(sum(MAIN_COSTS) / 1e6, abs=1e-9) == pytest.approx(0.07995, abs=1e-9)
    child = run_of(imported(sessions), cs.CHILD)  # gpt-5.4-mini
    assert child.spans[0].attrs[sc.RUN_COST_USD] == pytest.approx((3000 * .75 + 200 * 4.5 + 400 * .75 + 3000 * .075 + 120 * 4.5) / 1e6, abs=1e-12)
    assert sc.RESPONSE_ID not in calls(a)[0].attrs  # Codex does not record a response id: none is made up


def test_a_model_with_no_price_and_a_service_tier_with_none_are_unknown_never_guessed(sessions):
    stats = imported(sessions)
    u = run_of(stats, cs.PRICED_ELSEWHERE)
    assert sc.RUN_COST_USD not in u.spans[0].attrs and u.spans[0].attrs[sc.COST_KNOWN] is False
    assert all(sc.COST_USD not in s.attrs and s.attrs[sc.COST_SOURCE] == "unknown" for s in calls(u))
    assert stats.unpriced == ["gpt-5.3-codex", "gpt-5.4 (priority service tier)"]
    assert stats.cost == pytest.approx(sum(MAIN_COSTS) / 1e6 + (3000 * .75 + 200 * 4.5 + 400 * .75 + 3000 * .075 + 120 * 4.5) / 1e6, abs=1e-9)


# ---- tools ---------------------------------------------------------------------------------------------------
def test_shell_commands_are_one_tool_and_results_say_whether_they_failed(sessions):
    """Codex names its shell tools `shell` and `exec_command`; its hooks call them Bash. The result is JSON with
    metadata.exit_code, or text starting "Exit code: N"; apply_patch is a custom tool."""
    a = run_of(imported(sessions), cs.MAIN)
    tools = [s for s in a.spans if s.attrs.get(sc.OPERATION) == sc.OP_EXECUTE_TOOL]
    assert [(s.attrs[sc.TOOL_NAME], s.error) for s in tools] == [("Bash", True), ("Bash", True), ("spawn_agent", False), ("Bash", True),
                                                                  ("apply_patch", False), ("Bash", False)]
    assert json.loads(tools[0].attrs[sc.TOOL_ARGUMENTS]) == {"command": "npm test", "workdir": "/home/dev/shop"}
    assert json.loads(tools[0].attrs[sc.TOOL_RESULT]) == "FAIL tests/cart.test.ts\n  expected 42 received 40"  # not the JSON around it
    assert json.loads(tools[5].attrs[sc.TOOL_RESULT]) == "PASS tests/cart.test.ts"  # not "Exit code: 0 / Wall time: ..."
    assert json.loads(tools[4].attrs[sc.TOOL_ARGUMENTS])["input"].startswith("*** Begin Patch")
    u = run_of(imported(sessions), cs.PRICED_ELSEWHERE)
    assert json.loads(next(s for s in u.spans if s.attrs.get(sc.TOOL_NAME) == "Bash").attrs[sc.TOOL_ARGUMENTS]) == {"command": "git grep -n helper", "yield_time_ms": 1000}


def test_a_retry_storm_is_found_and_priced(sessions):
    a = run_of(imported(sessions), cs.MAIN)
    (storm,) = json.loads(a.spans[0].attrs[sc.FINDINGS])
    assert storm["kind"] == "retry_storm" and storm["steps"] == [1, 2, 4]
    assert storm["usd"] == pytest.approx((7200 + 6100) / 1e6, abs=1e-12) and storm["tokens"] == (12600 + 180) + (13300 + 140)
    assert storm["text"] == "Retry storm: Bash `npm test` failed 3 times; the 2 retries cost $0.0133 and 26,220 tokens."


def test_prompts_are_what_the_person_typed_not_what_codex_injected(sessions):
    a = run_of(imported(sessions), cs.MAIN)
    assert a.spans[0].attrs[sc.PROMPTS] == 1  # the environment context, a user-role message, is not a prompt
    first = json.loads(calls(a)[0].attrs[sc.INPUT_MESSAGES])
    assert first[0]["parts"][0]["content"].startswith("the cart total test fails.")
    assert sc.INPUT_MESSAGES not in calls(a)[1].attrs and calls(a)[1].attrs[sc.PROMPT_ID] == calls(a)[0].attrs[sc.PROMPT_ID]
    assert json.loads(calls(a)[6].attrs[sc.OUTPUT_MESSAGES])[0]["parts"] == [{"type": "text", "content": "Fixed: the cart total left out shipping. The cart tests pass."}]


def test_the_session_is_described(sessions):
    a = run_of(imported(sessions), cs.MAIN)
    root = a.spans[0]
    assert root.attrs[sc.AGENT_NAME] == "codex" and root.attrs[sc.RUN_ID] == cs.MAIN
    assert a.resource[sc.SOURCE] == "codex" and a.resource[sc.SOURCE_VERSION] == "0.150.0" and a.resource[sc.PROJECT_DIR] == "/home/dev/shop"
    assert sorted(root.attrs[sc.TAGS]) == ["branch:gb/cart-total", "repo:shop"] and root.attrs[sc.USER_ID] == "dev"
    assert root.start_ns == cc.ns_of("2026-11-30T10:00:00.400Z") and root.end_ns > root.start_ns


# ---- secrets, content, ids ---------------------------------------------------------------------------------
def test_secrets_are_masked_in_everything_written(sessions, tmp_path):
    stats = imported(sessions)
    written = cc.write_runs(stats, tmp_path / "runs")
    text = "".join(p.read_text(encoding="utf-8") for p in written)
    secrets = sample.fake_secrets()
    assert secrets["password"] not in text and secrets["github"] not in text
    assert "postgres://shop:[secret:url-password]@db.internal/shop" in text and "GITHUB_TOKEN=[secret:github-token]" in text
    assert stats.secrets == 2


def test_content_can_be_left_out_altogether(sessions):
    stats = imported(sessions, content="none")
    text = "".join(lines(stats.traces))
    assert "cart total test fails" not in text and "npm test" not in text and "FAIL tests" not in text
    assert sc.INPUT_MESSAGES not in text and sc.OUTPUT_MESSAGES not in text


def test_importing_twice_gives_the_same_files(sessions, tmp_path):
    first = {p.name: p.read_text() for p in cc.write_runs(imported(sessions), tmp_path / "one")}
    second = {p.name: p.read_text() for p in cc.write_runs(imported(sessions), tmp_path / "two")}
    assert first == second and len(first) == 2  # the subagent's run is in its session's file


def test_a_write_cut_short_is_one_unreadable_line(tmp_path):
    root = tmp_path / "sessions"
    cs.write(root, bad_line=True)
    stats = imported(root)
    assert stats.bad_lines == 1 and stats.model_calls == 11


def test_other_files_are_skipped_and_named(sessions, tmp_path):
    (sessions / "notes.jsonl").write_text('{"hello": "world"}\n', encoding="utf-8")
    stats = imported(sessions)
    assert stats.skipped == ["notes.jsonl"] and stats.runs == 3


# ---- who paid, the viewer ---------------------------------------------------------------------------------
def test_the_viewer_calls_it_a_codex_session_and_says_who_paid(sessions, tmp_path):
    cc.write_runs(imported(sessions, billing="plan"), tmp_path / "runs")
    folder = Folder(tmp_path / "runs")
    folder.refresh()
    view = runview.view_of(folder, cs.MAIN)
    assert view.source == "codex" and view.billing == "plan"
    assert view.verdict.startswith("Codex session: 7 model calls for $0.0799 at API list prices; plan-billed, so that is the API-equivalent price, not a charge")
    assert "1 subagent spent $0.0042 more, in its own run." in view.verdict and "1 waste pattern found, about $0.0133: a retry storm." in view.verdict
    runs = {r.run_id: r for r in runview.summaries(folder)}
    assert runs[cs.CHILD].parent == view.trace_id and runs[cs.PRICED_ELSEWHERE].cost is None


def test_where_the_guard_acted_is_read_from_the_tools_results(tmp_path):
    """The guard's refusals reach Codex's model as the tool's result, with a marker the importer reads: the session shows as
    stopped, and why (as a Claude Code session does)."""
    root = tmp_path / "sessions"
    cs.guarded_session().write(root)
    cc.write_runs(imported(root), tmp_path / "runs")
    folder = Folder(tmp_path / "runs")
    folder.refresh()
    d = {r.run_id: r for r in runview.summaries(folder)}[cs.GUARDED]
    assert (d.status, d.stop, d.model_calls) == ("stopped", "loop: Bash ×4", 6)
    view = runview.view_of(folder, cs.GUARDED)
    assert view.verdict.startswith("Stopped by the guard after model call 6: Bash kept getting the same result for the same arguments, was refused once, "
                                   "and was asked for again. 6 model calls for $")
    assert [(r.guard_action, r.guard_value, r.step) for r in view.rows if r.kind == "guard"] == [("block", "Bash x4", 5), ("stop", "Bash x4", 6)]
    (storm,) = [f for f in view.findings if f["kind"] == "retry_storm"]
    assert storm["steps"] == [1, 2, 3, 4]


@needs_node
def test_the_browser_reads_the_guards_markers_as_python_does(tmp_path):
    root = tmp_path / "sessions"
    cs.guarded_session().write(root)
    theirs = browser_import(root, tmp_path)
    ours = {p.relative_to(tmp_path / "py").as_posix(): p.read_text(encoding="utf-8").splitlines() for p in cc.write_runs(imported(root), tmp_path / "py" / "codex")}
    for f in theirs["files"]:
        assert comparable(f["lines"]) == comparable(ours[f["name"]]), f["name"]
    assert any("agent_tracer.guard.action" in line for f in theirs["files"] for line in f["lines"])


# ---- the plan's own figures, and two plans ---------------------------------------------------------------------
def test_the_rollouts_plan_figures_are_kept_and_set_against_the_work(sessions, tmp_path, capsys, monkeypatch):
    """Codex records `rate_limits` beside a request's usage: the used percent of the 5-hour and weekly windows. The proof
    users offered for "the limit cost per token jumped" (codex#28879) came from those events."""
    monkeypatch.setenv("CODEX_HOME", str(sessions.parent))
    monkeypatch.setenv("AGENT_TRACER_RUNS", str(tmp_path / "runs"))
    assert main(["import", "codex", "--billing", "plan"]) == 0
    capsys.readouterr()
    records, found = codex.read_limits(tmp_path / "runs")
    assert [p.name for p in found] == ["codex-rate-limits.json"]
    assert [r["five_hour"]["used_percentage"] for r in records] == [10.0, 11.0, 11.4, 11.7, 12.2, 12.6, 13.0, 13.4]  # the repeat and the replays add none
    assert records[0]["session"] == cs.MAIN and records[0]["five_hour"]["resets_at"] == 1796032800 + 5 * 3600 and records[-1]["seven_day"]["used_percentage"] == 32.0
    assert main(["limits", str(tmp_path / "runs")]) == 0
    out = capsys.readouterr().out
    assert "3 coding-agent runs (Codex) not billed to an API key" in out and "records from Codex's rollouts" in out
    assert re.search(r"2026-11-30\s+1\s+13\.4\s+\$0\.0842\s+159\.2", out)  # 13.4% of the window for $0.084165: 159.2 per dollar


def test_claude_code_and_codex_are_different_plans_and_the_one_used_last_is_shown(sessions, tmp_path):
    from agent_tracer import planuse
    from agent_tracer.runview import summaries

    projects = tmp_path / "claude" / "projects"
    sample.write(projects)
    cc.write_runs(cc.import_texts(cc.discover(projects), cc.Options(billing="plan")), tmp_path / "runs" / "claude-code")
    cc.write_runs(imported(sessions, billing="plan"), tmp_path / "runs" / "codex")
    folder = Folder(tmp_path / "runs")
    folder.refresh()
    runs, traces = summaries(folder), folder.traces()
    both = planuse.explain(runs, traces)
    assert both["source"] == "claude-code"  # its sessions ran later (2026-11-30 14:00 and after; the Codex ones end at 12:00)
    assert "This is Claude Code's; the sessions of Codex are on a different plan and are left out." in both["note"]
    codex_only = planuse.explain(runs, traces, "codex")
    assert codex_only["runs"] == 3 and codex_only["source"] == "codex" and codex_only["note"].startswith("The sessions do not say how a plan's limits weigh")
    assert both["runs"] == len([r for r in runs if r.source == "claude-code"]) and both["runs"] + codex_only["runs"] == len(runs)


@needs_node
def test_the_browsers_plan_usage_picks_the_same_plan_as_python(sessions, tmp_path, monkeypatch):
    from test_live import browser_side, python_side, same

    projects = tmp_path / "claude" / "projects"
    sample.write(projects)
    cc.write_runs(cc.import_texts(cc.discover(projects), cc.Options(billing="plan")), tmp_path / "runs" / "claude-code")
    cc.write_runs(imported(sessions, billing="plan"), tmp_path / "runs" / "codex")
    folder = Folder(tmp_path / "runs")
    folder.refresh()
    now = max(s.end_ns for s in folder.spans.values())
    theirs = browser_side(tmp_path / "runs", now)
    assert theirs.pop("torn") == []
    same(python_side(tmp_path / "runs", now, monkeypatch), theirs)


# ---- the command -------------------------------------------------------------------------------------------
def test_the_import_command(sessions, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(sessions.parent))
    monkeypatch.setenv("AGENT_TRACER_RUNS", str(tmp_path / "runs"))
    assert main(["import", "codex", "--billing", "plan"]) == 0
    out = capsys.readouterr().out
    assert "Read 3 rollouts" in out and "2 sessions and 1 subagent run, 11 model calls, 8 tool calls" in out
    assert "and more not priced (plan-billed" in out
    assert "Counted once: 2 token_counts repeating figures already counted" in out and "3 requests replayed" in out and "gpt-5.3-codex" in out
    assert "Masked 2 secrets" in out
    written = sorted((tmp_path / "runs" / "codex").rglob("*.jsonl"))
    assert [p.name for p in written] == sorted(f"{s}.jsonl" for s in (cs.MAIN, cs.PRICED_ELSEWHERE))
    assert main(["show", str(tmp_path / "runs"), "--run", cs.MAIN]) == 0
    assert "Codex session" in capsys.readouterr().out


def test_the_import_command_says_where_it_looked(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nowhere"))
    assert main(["import", "codex"]) == 1
    assert f"{tmp_path / 'nowhere' / 'sessions'}" in capsys.readouterr().out


def test_only_the_rollout_folders_are_looked_in(tmp_path, monkeypatch):
    """The importer's roots are a Codex home's sessions/ and archived_sessions/ and nothing else there: not its auth,
    config or history files."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    assert codex.default_roots() == [tmp_path / "codex" / "sessions", tmp_path / "codex" / "archived_sessions"]
    monkeypatch.delenv("CODEX_HOME")
    assert codex.default_roots() == [Path.home() / ".codex" / "sessions", Path.home() / ".codex" / "archived_sessions"]


# ---- the in-browser importer -----------------------------------------------------------------------------
def browser_import(root: Path, tmp_path: Path, *flags: str) -> dict:
    (tmp_path / "tables.json").write_text(json.dumps(tables()), encoding="utf-8")
    files = sorted(str(p) for p in root.rglob("*.jsonl"))
    out = subprocess.run([NODE or "node", str(DUMP), "--tables", str(tmp_path / "tables.json"), "--root", str(root), "--source", "codex", *flags, *files],
                         capture_output=True, text=True, check=True, timeout=120)
    return json.loads(out.stdout)


@needs_node
@pytest.mark.parametrize("flags,options", [((), {}), (("--content", "none", "--billing", "plan", "--user", "geetam"),
                                                       {"content": "none", "billing": "plan", "user": "geetam"})])
def test_the_browser_imports_as_the_command_does(sessions, tmp_path, flags, options):
    theirs = browser_import(sessions, tmp_path, *flags)
    stats = imported(sessions, **options)
    ours = {p.relative_to(tmp_path / "py").as_posix(): p.read_text(encoding="utf-8").splitlines() for p in cc.write_runs(stats, tmp_path / "py" / "codex")}
    assert sorted(ours) == sorted(f["name"] for f in theirs["files"])
    for f in theirs["files"]:
        assert comparable(f["lines"]) == comparable(ours[f["name"]]), f["name"]
    for key, value in stats.summary().items():
        assert theirs[key] == value, key
    assert {s for _, s in theirs["sniffed"]} == {"codex"}


@needs_node
def test_the_browser_counts_a_missing_parent_and_a_duplicate_as_python_does(sessions, tmp_path):
    only = tmp_path / "only"
    for p in sessions.rglob("*.jsonl"):
        if cs.CHILD in p.name:
            (only / p.name).parent.mkdir(parents=True, exist_ok=True)
            (only / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    theirs = browser_import(only, tmp_path)
    stats = codex.import_texts(codex.discover(only))
    assert theirs["unverified"] == stats.unverified == 1 and theirs["model_calls"] == stats.model_calls == 5
