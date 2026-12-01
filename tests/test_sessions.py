"""Claude Code sessions imported as runs: counted once, priced by hand-checkable rules, secrets masked; and the in-browser
importer (web/sessions.js, run here under Node) giving the same spans as `agent-tracer import`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_tracer import runview
from agent_tracer import semconv as sc
from agent_tracer.cli import main
from agent_tracer.coding import claude_code as cc
from agent_tracer.coding import sample, tables
from agent_tracer.coding.otlp import lines
from agent_tracer.coding.secrets import Masker
from agent_tracer.runfiles import Folder, parse_line

ROOT = Path(__file__).parents[1]
DUMP = ROOT / "tests" / "sessions_dump.cjs"
NODE = shutil.which("node")
REQUIRED = bool(os.environ.get("AGENT_TRACER_BROWSER_TESTS"))
needs_node = pytest.mark.skipif(NODE is None and not REQUIRED, reason="needs Node.js to run the in-browser importer")


@pytest.fixture
def projects(tmp_path: Path) -> Path:
    root = tmp_path / "projects"
    sample.write(root)
    return root


def imported(projects: Path, **options) -> cc.Imported:
    return cc.import_texts(cc.discover(projects), cc.Options(**options))


def run_of(stats: cc.Imported, run_id: str):
    return next(t for t in stats.traces if str(t.spans[0].attrs[sc.RUN_ID]).startswith(run_id))


def calls(trace) -> list:
    return [s for s in trace.spans if s.attrs.get(sc.OPERATION) == sc.OP_CHAT]


# ---- counting -------------------------------------------------------------------------------------------
def test_one_response_written_over_several_lines_is_one_call(projects):
    a = run_of(imported(projects), sample.SESSION_A)
    ids = [s.attrs[sc.RESPONSE_ID] for s in calls(a)]
    assert ids == ["msg_01A1shop", "msg_01B1shop", "msg_01C1shop", "msg_01D1shop", "msg_01E1shop", "msg_01F1shop", "msg_01G1shop", "msg_01H1shop"]
    first = calls(a)[0]
    assert first.attrs[sc.INPUT_TOKENS] == 4 + 15210 and first.attrs[sc.OUTPUT_TOKENS] == 412  # once, not three times
    assert [s.attrs[sc.TOOL_NAME] for s in a.spans if s.attrs.get(sc.OPERATION) == sc.OP_EXECUTE_TOOL] == ["Bash", "Read", "Agent", "Edit", "Bash", "Edit"]


def test_copies_replays_and_errors_are_not_counted_again(projects):
    stats = imported(projects)
    assert (stats.copies, stats.replays, stats.synthetic) == (1, 1, 1)
    assert stats.model_calls == 8 + 4 + 10 + 2 + 6 + 2 + 7  # session A, its subagent, B (resumed), C, D (guarded), E and its 7 subagents
    b = run_of(stats, sample.SESSION_B)
    assert "msg_01A1shop" not in [s.attrs[sc.RESPONSE_ID] for s in calls(b)]  # the copy of A's first response
    assert b.spans[0].start_ns == cc.ns_of("2026-11-30T14:00:00.000Z")  # its copied history does not stretch it back to 09:00
    sub = run_of(stats, sample.AGENT)
    assert [s.attrs[sc.RESPONSE_ID] for s in calls(sub)] == ["msg_01S1shop", "msg_01S2shop", "msg_01S3shop", "msg_01S4shop"]


def test_the_agent_tools_totals_are_never_added(projects):
    """The Agent tool's result says totalTokens 21,544 (its final request); the subagent's own transcript is what counts."""
    stats = imported(projects)
    a, sub = run_of(stats, sample.SESSION_A), run_of(stats, sample.AGENT)
    assert sub.spans[0].attrs[sc.INPUT_TOKENS] == (3 + 9800) + (4 + 1400 + 9800) + (4 + 8900 + 11200) + (5 + 1200 + 20100)
    assert a.spans[0].attrs[sc.INPUT_TOKENS] == sum(s.attrs[sc.INPUT_TOKENS] for s in calls(a))
    agent_call = next(s for s in a.spans if s.attrs.get(sc.TOOL_NAME) == "Agent")
    assert agent_call.attrs[sc.CHILD_RUN] == sub.trace
    assert sub.spans[0].attrs[sc.PARENT_RUN] == a.trace and sub.spans[0].attrs[sc.DEPTH] == 1
    assert sub.spans[0].attrs[sc.AGENT_NAME] == "Explore"


# ---- prices, worked by hand (Anthropic's page, read 2026-11-19: dollars per million tokens) ------------------------
# Opus 5.5: input 4.00, cache write 5 min 5.00, 1 h 8.00, cache read 0.20, output 20.00, fast mode 2x
# Haiku 5.5: input 0.10, write 5 min 0.125, read 0.01, output 0.50;  Sonnet 5.5: 2.00, 2.50, 0.10, 10.00
def test_cache_writes_are_priced_by_their_lifetime(projects):
    a = run_of(imported(projects), sample.SESSION_A)
    first = calls(a)[0]
    assert first.attrs[sc.COST_USD] == pytest.approx((4 * 4.00 + 15210 * 8.00 + 412 * 20.00) / 1e6, abs=1e-12)  # 1-hour writes at 2x input
    assert first.attrs[sc.CACHE_WRITE_1H] == 15210
    by_hand = [4 * 4 + 15210 * 8 + 412 * 20, 6 * 4 + 2150 * 8 + 15210 * 0.2 + 96 * 20, 6 * 4 + 1820 * 8 + 17360 * 0.2 + 210 * 20,
               6 * 4 + 900 * 8 + 19180 * 0.2 + 330 * 20, 6 * 4 + 640 * 8 + 20080 * 0.2 + 88 * 20, 4 * 4 + 410 * 8 + 20720 * 0.2 + 150 * 20,
               8 * 4 + 21540 * 8 + 120 * 20, 4 * 4 + 380 * 8 + 21540 * 0.2 + 40 * 20]
    assert a.spans[0].attrs[sc.RUN_COST_USD] == pytest.approx(sum(by_hand) / 1e6, abs=1e-9) == pytest.approx(0.396314, abs=1e-9)
    sub = run_of(imported(projects), sample.AGENT)  # 5-minute writes at 1.25x input, on Haiku
    assert sub.spans[0].attrs[sc.RUN_COST_USD] == pytest.approx((3 * .1 + 9800 * .125 + 88 * .5 + 4 * .1 + 1400 * .125 + 9800 * .01 + 70 * .5
                                                                + 4 * .1 + 8900 * .125 + 11200 * .01 + 64 * .5 + 5 * .1 + 1200 * .125 + 20100 * .01
                                                                + 239 * .5) / 1e6, abs=1e-12)


def test_fast_mode_and_exact_model_ids(projects):
    stats = imported(projects)
    fast = next(s for s in calls(run_of(stats, sample.SESSION_B)) if s.attrs.get(sc.FAST))
    assert fast.attrs[sc.COST_USD] == pytest.approx((8 * 4 + 2400 * 5 + 41000 * 0.2 + 420 * 20) * 2 / 1e6, abs=1e-12)
    c = run_of(stats, sample.SESSION_C)  # claude-sonnet-4-5-20250929: not in the table, so unknown, never $0 or a near match
    assert sc.RUN_COST_USD not in c.spans[0].attrs and c.spans[0].attrs[sc.COST_KNOWN] is False
    assert all(sc.COST_USD not in s.attrs and s.attrs[sc.COST_SOURCE] == "unknown" for s in calls(c))
    assert stats.unpriced == ["claude-sonnet-4-5-20250929"]
    assert calls(c)[0].attrs[sc.TTL_ASSUMED] == "5m"  # its cache writes were not split by lifetime


# ---- who paid -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("billing,words", [
    ("plan", "plan-billed, so that is the API-equivalent price, not a charge on the plan."),
    ("api", "billed to an API key."),
    ("unknown", "which credential paid (a plan or an API key) was not recorded."),
])
def test_the_verdict_says_who_paid_and_never_shows_zero(projects, tmp_path, billing, words):
    cc.write_runs(imported(projects, billing=billing), tmp_path / "runs")
    folder = Folder(tmp_path / "runs")
    folder.refresh()
    view = runview.view_of(folder, sample.SESSION_A)
    assert view.billing == billing and view.source == "claude-code"
    assert view.verdict.startswith("Claude Code session: 8 model calls for $0.3963 at API list prices; " + words)
    assert "1 subagent spent $0.0033 more, in its own run." in view.verdict
    assert view.children == [{"trace_id": run_of(imported(projects), sample.AGENT).trace, "run_id": sample.AGENT, "agent": "Explore", "cost": 0.0033056}]
    runs = {r.run_id: r for r in runview.summaries(folder)}
    assert runs[sample.AGENT].parent == view.trace_id and runs[sample.AGENT].depth == 1
    assert runs[sample.SESSION_C].cost is None  # unknown, not $0


# ---- secrets ------------------------------------------------------------------------------------------------
def test_secrets_are_masked_in_everything_written(projects, tmp_path):
    stats = imported(projects)
    written = cc.write_runs(stats, tmp_path / "runs")
    text = "".join(p.read_text(encoding="utf-8") for p in written)
    for name, secret in sample.fake_secrets().items():
        needle = secret.splitlines()[1] if name == "key_block" else secret
        assert needle not in text, name
    assert stats.secrets == 6
    for label in ("anthropic-key", "stripe-key", "github-token", "aws-access-key", "url-password", "private-key"):
        assert f"[secret:{label}]" in text
    assert "postgres://shop:[secret:url-password]@db.internal" in text  # the rest of what was there stays readable


@pytest.mark.parametrize("text,masked", [
    ("export ANTHROPIC_API_KEY=abc123def456ghi", "export ANTHROPIC_API_KEY=[secret:assignment]"),
    ('{"api_key": "x9y8z7w6v5u4"}', '{"api_key": "[secret:assignment]"}'),
    ("token = self.token", "token = self.token"),  # code, not a secret: no digit in the value
    ("password: str", "password: str"),
    ("Authorization: Bearer abcdefghijklmnop1234", "Authorization: Bearer [secret:bearer]"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U", "[secret:jwt]"),
    ("https://hooks.slack.com/services/T000/B000/XXXX", "[secret:slack-webhook]"),
    ("AIza" + "SyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY", "[secret:google-api-key]"),
    ("nothing secret here: 10.30 dollars", "nothing secret here: 10.30 dollars"),
])
def test_secret_patterns(text, masked):
    assert Masker().text(text) == masked


@needs_node
def test_the_browser_masks_as_python_does(tmp_path):
    cases = ["export ANTHROPIC_API_KEY=abc123def456ghi", '{"api_key": "x9y8z7w6v5u4"}', "token = self.token", "Bearer abcdefghijklmnop1234",
             "ſecret=abc123def456", "SECRET\n=abc123def456", "-----BEGIN RSA PRIVATE KEY-----\nabc\n", "a://u:p@h and b://v:q@i",
             *sample.fake_secrets().values()]
    script = ("const S=require(process.argv[1]);const t=JSON.parse(require('fs').readFileSync(process.argv[2],'utf8'));"
              "const c=JSON.parse(process.argv[3]);process.stdout.write(JSON.stringify(c.map((x)=>{const m=new S.Masker(t.secrets);"
              "return [m.text(x),m.found];})))")
    (tmp_path / "t.json").write_text(json.dumps(tables()), encoding="utf-8")
    out = subprocess.run([NODE or "node", "-e", script, str(ROOT / "src/agent_tracer/web/sessions.js"), str(tmp_path / "t.json"), json.dumps(cases)],
                         capture_output=True, text=True, check=True, timeout=60)
    theirs = json.loads(out.stdout)
    for case, (text, found) in zip(cases, theirs):
        m = Masker()
        assert m.text(case) == text, case
        assert m.found == found, case


def test_content_can_be_left_out_altogether(projects, tmp_path):
    stats = imported(projects, content="none")
    text = "".join(lines(stats.traces))
    assert "cart total test fails" not in text and "FAIL tests/cart.test.ts" not in text and "npm test" not in text
    assert sc.INPUT_MESSAGES not in text and sc.OUTPUT_MESSAGES not in text
    bash = [s for s in run_of(stats, sample.SESSION_B).spans if s.attrs.get(sc.TOOL_NAME) == "Bash"]
    assert len({s.attrs[sc.TOOL_ARGUMENTS] for s in bash}) == 1 and json.loads(bash[0].attrs[sc.TOOL_ARGUMENTS])["sha256"]  # repeats still show


# ---- ids and files ------------------------------------------------------------------------------------------
def test_importing_twice_gives_the_same_files(projects, tmp_path):
    first = {p.name: p.read_text() for p in cc.write_runs(imported(projects), tmp_path / "one")}
    second = {p.name: p.read_text() for p in cc.write_runs(imported(projects), tmp_path / "two")}
    assert first == second and len(first) == 5


def test_a_subagent_file_on_its_own_is_still_a_run(projects):
    alone = [(n, t) for n, t in cc.discover(projects) if sample.AGENT in n]
    stats = cc.import_texts(alone)
    assert stats.runs == 1 and stats.model_calls == 5  # without its parent, the replayed response cannot be told apart
    assert sc.PARENT_RUN not in stats.traces[0].spans[0].attrs


def test_the_import_command(projects, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(projects.parent))
    monkeypatch.setenv("AGENT_TRACER_RUNS", str(tmp_path / "runs"))
    assert main(["import", "claude-code", "--billing", "plan"]) == 0
    out = capsys.readouterr().out
    assert "5 sessions and 8 subagent runs, 39 model calls, 32 tool calls" in out
    assert "$0.6120 and more not priced (plan-billed: the API-equivalent price, not a charge)" in out
    assert "Masked 6 secrets" in out and "claude-sonnet-4-5-20250929" in out
    written = sorted((tmp_path / "runs" / "claude-code").rglob("*.jsonl"))
    assert [p.name for p in written] == sorted(f"{s}.jsonl" for s in (sample.SESSION_A, sample.SESSION_B, sample.SESSION_C, sample.SESSION_D, sample.SESSION_E))
    assert main(["show", str(tmp_path / "runs"), "--run", sample.SESSION_A[:8]]) == 0
    assert "plan-billed" in capsys.readouterr().out


def test_the_import_command_says_where_it_looked(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "nowhere"))
    assert main(["import", "claude-code"]) == 1
    assert f"{tmp_path / 'nowhere' / 'projects'} does not exist" in capsys.readouterr().out


# ---- the in-browser importer --------------------------------------------------------------------------------
def browser_import(projects: Path, tmp_path: Path, *flags: str) -> dict:
    (tmp_path / "tables.json").write_text(json.dumps(tables()), encoding="utf-8")
    files = sorted(str(p) for p in projects.rglob("*.jsonl"))
    out = subprocess.run([NODE or "node", str(DUMP), "--tables", str(tmp_path / "tables.json"), "--root", str(projects), *flags, *files],
                         capture_output=True, text=True, check=True, timeout=120)
    return json.loads(out.stdout)


def comparable(text_lines: list[str]) -> list:
    """Spans as the viewer reads them, with JSON held in string attributes compared as values (the two languages space
    and number JSON differently: 1e-05 against 0.00001)."""
    out = []
    for line in text_lines:
        for span, resource in parse_line(line):
            attrs = {}
            for k, v in span.attrs.items():
                if isinstance(v, str) and v[:1] in "[{\"":
                    try:
                        v = json.loads(v)
                    except ValueError:
                        pass
                attrs[k] = v
            out.append((span.trace_id, span.span_id, span.parent_id, span.name, span.start_ns, span.end_ns, attrs, span.error,
                        sorted(resource.items())))
    return out


@needs_node
@pytest.mark.parametrize("flags,options", [((), {}), (("--content", "none", "--billing", "plan", "--user", "geetam"),
                                                       {"content": "none", "billing": "plan", "user": "geetam"})])
def test_the_browser_imports_as_the_command_does(projects, tmp_path, flags, options):
    theirs = browser_import(projects, tmp_path, *flags)
    stats = imported(projects, **options)
    ours = {p.relative_to(tmp_path / "py").as_posix(): p.read_text(encoding="utf-8").splitlines() for p in cc.write_runs(stats, tmp_path / "py" / "claude-code")}
    assert sorted(ours) == sorted(f["name"] for f in theirs["files"])
    for f in theirs["files"]:
        assert comparable(f["lines"]) == comparable(ours[f["name"]]), f["name"]
    for key, value in stats.summary().items():
        assert theirs[key] == value, key
    assert {s for _, s in theirs["sniffed"]} == {"claude-code"}


def test_where_the_guard_acted_is_read_from_the_transcript(projects, tmp_path):
    """The guard's refusals carry a marker Claude Code keeps in the tool's result: the session shows as stopped, and why."""
    cc.write_runs(imported(projects), tmp_path / "runs")
    folder = Folder(tmp_path / "runs")
    folder.refresh()
    runs = {r.run_id: r for r in runview.summaries(folder)}
    d = runs[sample.SESSION_D]
    assert (d.status, d.stop, d.model_calls) == ("stopped", "loop: Bash ×4", 6)
    view = runview.view_of(folder, sample.SESSION_D)
    assert view.verdict.startswith("Stopped by the guard after model call 6: Bash kept getting the same result for the same arguments, "
                                   "was refused once, and was asked for again. 6 model calls for $0.0305 at API list prices")
    assert [(r.guard_action, r.guard_value, r.step) for r in view.rows if r.kind == "guard"] == [("block", "Bash x4", 5), ("stop", "Bash x4", 6)]


# ---- waste and loops ------------------------------------------------------------------------------------------
def findings_of(stats, run_id):
    root = run_of(stats, run_id).spans[0]
    return json.loads(root.attrs.get(sc.FINDINGS, "[]")), root.attrs.get(sc.WASTE_USD)


def test_waste_and_loops_are_found_and_priced(projects):
    stats = imported(projects)
    (idle,), usd = findings_of(stats, sample.SESSION_A)
    assert idle["kind"] == "idle_cache" and idle["steps"] == [7] and idle["tokens"] == 21540
    assert idle["usd"] == pytest.approx(21540 * (8.00 - 0.20) / 1e6, abs=1e-12) == usd  # rewritten at the 1-hour price, not read
    assert idle["text"].startswith("Idle cache expiry: after 74 min with no call, model call 7 wrote 21,540 tokens back to the cache")
    (storm, reads), usd = findings_of(stats, sample.SESSION_B)
    assert storm["kind"] == "retry_storm" and storm["steps"] == [1, 3, 4, 6, 7]  # npm run build, five times, failing the same way
    assert storm["usd"] == pytest.approx(sum(12 + 900 * 2.5 + (31000 + 1500 * i) * 0.1 + 75 * 10 for i in (1, 2, 3, 4)) / 1e6, abs=1e-12)
    assert storm["text"] == "Retry storm: Bash `npm run build` failed 5 times; the 4 retries cost $0.0259 and 142,924 tokens."
    assert reads["kind"] == "repeated_reads" and reads["steps"] == [5, 8] and reads["text"].startswith(
        "Repeated reads: /home/dev/shop/src/cart/total.ts was read 3 times with nothing written to it in between")
    many = findings_of(stats, sample.SESSION_E)[0][0]
    assert many["kind"] == "subagents" and many["text"].startswith("Many subagents: 7 were started from this session; the 2 after the fifth cost")
    assert findings_of(stats, sample.SESSION_C) == ([], None)


def test_the_viewer_and_the_command_show_the_waste(projects, tmp_path, capsys):
    cc.write_runs(imported(projects), tmp_path / "runs")
    folder = Folder(tmp_path / "runs")
    folder.refresh()
    view = runview.view_of(folder, sample.SESSION_B)
    assert view.verdict.endswith("2 waste patterns found, about $0.0261: a retry storm, repeated reads.")
    assert {r.run_id: r.waste_usd for r in runview.summaries(folder)}[sample.SESSION_A] == pytest.approx(0.168012)
    assert main(["show", str(tmp_path / "runs"), "--run", sample.SESSION_B[:8]]) == 0
    assert "  · Retry storm: Bash `npm run build` failed 5 times" in capsys.readouterr().out
    assert main(["waste", str(tmp_path / "runs")]) == 0
    out = capsys.readouterr().out
    assert out.startswith("4 of 13 runs had waste or loops, about $0.2222 where priced.")
    assert "idle cache expiry" in out and "retry storms" in out and "many subagents" in out


@needs_node
def test_the_browser_viewer_shows_imported_sessions_as_python_does(projects, tmp_path, monkeypatch):
    """The runs index, costs, timelines and sentences of imported sessions (subagents, the guard, waste) in both viewers."""
    from test_live import browser_side, python_side, same

    cc.write_runs(imported(projects, billing="plan"), tmp_path / "runs")
    folder = Folder(tmp_path / "runs")
    folder.refresh()
    now = max(s.end_ns for s in folder.spans.values())
    theirs = browser_side(tmp_path / "runs", now)
    assert theirs.pop("torn") == []
    same(python_side(tmp_path / "runs", now, monkeypatch), theirs)
