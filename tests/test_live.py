"""The in-browser viewer's reader (web/traces.js) against the Python viewer: the same files give the same runs, costs,
timelines and sentences. The reader runs under Node here, and in a real browser in tests/test_live_browser.py."""

from __future__ import annotations

import gzip
import json
import math
import re
import os
import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_tracer import export, runview, ui
from agent_tracer.demo import fill
from agent_tracer.guard import Budget, RunStopped
from agent_tracer.llm import LLMError, Turn
from agent_tracer.runview import STATUSES, view_of
from agent_tracer.sample import agent as sample
from agent_tracer.sample.runaways import Priced
from agent_tracer.shared import read_ledgers
from agent_tracer.spool import DiskSpool
from agent_tracer.sums import add_up
from agent_tracer.tracer import Tracer

ROOT = Path(__file__).parents[1]
DATA = ROOT / "replay" / "data"
DUMP = ROOT / "tests" / "live_dump.cjs"
NODE = shutil.which("node")
REQUIRED = bool(os.environ.get("AGENT_TRACER_BROWSER_TESTS"))  # CI sets it, so a missing Node fails instead of skipping

needs_node = pytest.mark.skipif(NODE is None and not REQUIRED, reason="needs Node.js to run the in-browser viewer's reader")
IGNORED = {"version", "now_ns", "where", "exists", "budgets"}  # where the files came from, and when they were read
NS = ("start_ns", "last_ns", "first_ns", "started_ns")  # nanoseconds since 1970: a browser holds them as doubles


def browser_side(root: Path, now_ns: int, queries=(), budgets: Path | None = None) -> dict:
    files = sorted(p for p in root.rglob("*") if p.is_file() and (p.name.endswith(".jsonl") or p.name.endswith(".jsonl.gz"))
                   and not any(part.startswith(".") for part in p.relative_to(root).parts))
    cmd = [NODE or "node", str(DUMP), "--root", str(root), "--now", str(now_ns)]
    for q in queries:
        cmd += ["--q", q]
    if budgets:
        cmd += ["--budgets", str(budgets)]
    out = subprocess.run(cmd + [str(f) for f in files], capture_output=True, text=True, timeout=120, check=True)
    return json.loads(out.stdout)


def python_side(root: Path, now_ns: int, monkeypatch, queries=()) -> dict:
    """What the viewer serves for the same folder (with its budgets.sqlite, if any), with its clock stopped at now_ns."""
    monkeypatch.setattr(runview, "time", SimpleNamespace(time_ns=lambda: now_ns))
    viewer = ui.Viewer(root, interval=0)
    costs = {f"{by}-{status or 'all'}": viewer.costs(by, status or None) for by in ("customer", "user", "day") for status in ("", *STATUSES)}
    costs.update({f"q:{q}": viewer.costs("customer", None, q) for q in queries})
    index = viewer.index()
    views = {r["trace_id"]: json.loads(view_of(viewer.folder, trace=r["trace_id"]).to_json()) for r in index["runs"]}
    return {"index": index, "costs": costs, "views": views}


def same(ours, theirs, where="", key=""):
    """Equal, with nanosecond times allowed the rounding of a double; every other number must be identical."""
    if isinstance(ours, dict):
        assert isinstance(theirs, dict), where
        assert set(ours) - IGNORED == set(theirs) - IGNORED, f"{where}: {sorted(set(ours) ^ set(theirs))}"
        for k in set(ours) - IGNORED:
            same(ours[k], theirs[k], f"{where}.{k}", k)
    elif isinstance(ours, list):
        assert isinstance(theirs, list) and len(ours) == len(theirs), f"{where}: {len(ours)} against {theirs if not isinstance(theirs, list) else len(theirs)}"
        for i, (a, b) in enumerate(zip(ours, theirs)):
            same(a, b, f"{where}[{i}]", key)
    elif isinstance(ours, bool) or ours is None or isinstance(ours, str):
        assert ours == theirs, f"{where}: {ours!r} against {theirs!r}"
    elif key in NS:
        assert abs(ours - theirs) <= 1024, f"{where}: {ours} against {theirs}"
    else:
        assert ours == theirs or (math.isnan(ours) and math.isnan(theirs)), f"{where}: {ours!r} against {theirs!r}"


def compare(root: Path, now_ns: int, monkeypatch, queries=(), ledgers: Path | None = None) -> dict:
    """ledgers: the folder's shared budgets as JSON, for the browser, which cannot open SQLite."""
    python = python_side(root, now_ns, monkeypatch, queries)
    browser = browser_side(root, now_ns, queries, ledgers)
    same(python["index"], browser["index"], "index")
    assert set(python["costs"]) == set(browser["costs"])
    for name in python["costs"]:
        same(python["costs"][name], browser["costs"][name], f"costs[{name}]")
    assert set(python["views"]) == set(browser["views"])
    for trace in python["views"]:
        same(python["views"][trace], browser["views"][trace], f"views[{python['views'][trace]['run_id']}]")
    return browser


def _ledgers(runs: Path, out: Path) -> Path:
    out.write_text(json.dumps([asdict(r) for r in read_ledgers(runs / "budgets.sqlite")]), encoding="utf-8")
    return out


def _last_ns(root: Path) -> int:
    from agent_tracer.runfiles import Folder

    f = Folder(root)
    f.refresh()
    return max(s.end_ns for s in f.spans.values())


@needs_node
def test_the_demo_reads_the_same_in_the_browser(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    fill(runs, realistic=False)
    budgets = _ledgers(runs, tmp_path / "budgets.json")
    out = compare(runs, _last_ns(runs) + 10**9, monkeypatch, queries=["customer:acme", "haiku", "LLMError opus", "tag:chat day:", "nothing-matches"],
                  ledgers=budgets)
    assert out["index"]["total"] == 19 and out["index"]["counts"]["stopped"] == 4
    assert {g["key"] for g in out["costs"]["customer-all"]["groups"]} == {"acme", "bluebell", "northwind"}
    assert [(r["scope"], r["key"]) for r in out["costs"]["customer-all"]["limits"]] == [("customer", "bluebell"), ("all", "*")]


@needs_node
def test_the_recorded_runs_read_the_same_in_the_browser(tmp_path, monkeypatch):
    root = tmp_path / "recorded"
    shutil.copytree(DATA / "real", root / "real")
    for gz in (DATA / "demo").rglob("*.jsonl.gz"):  # the Python viewer reads plain .jsonl; the browser reads either
        target = root / "demo" / gz.relative_to(DATA / "demo").with_suffix("")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(gzip.decompress(gz.read_bytes()))
    out = compare(root, _last_ns(root) + 10**9, monkeypatch)
    assert out["index"]["total"] == 21 and out["index"]["stand_in"] == 19
    opus = next(v for v in out["views"].values() if v["run_id"] == "29bb391d04894740")
    assert opus["cost"] == 0.009602 and opus["verdict"].startswith("Completed in")


def _extra_runs(folder: Path) -> None:
    """Runs the demo does not have: a provider failure, content and state captured, an unpriced model, a spool segment,
    a torn line from a writer that died and a last line cut short."""
    tracer = Tracer("desk", export.JsonLinesExporter(folder / "error.jsonl"), batch=False)

    def overloaded(r):
        if len(r.messages) > 2:
            raise LLMError("the provider answered 529: overloaded")
        return Turn(tool_calls=[("lookup_order", {"order_id": 4471})])

    with pytest.raises(LLMError), tracer.run("support-agent", budget=Budget(usd=1.00), run_id="failed", customer="acme"):
        sample.run_agent("Where is order 4471?", Priced(overloaded))
    tracer.shutdown()

    captured = Tracer("desk", export.JsonLinesExporter(folder / "captured.jsonl"), capture=True, batch=False)
    with captured.run("support-agent", budget=Budget(usd=2), run_id="captured", user="u-7", tags=["chat", "née"]):
        sample.run_agent("Où est la commande 4472 ?", Priced([Turn(tool_calls=[("lookup_order", {"order_id": 4472})]), Turn("Expédiée.")]))
    with pytest.raises(RunStopped), captured.run("support-agent", budget=Budget(usd=1.00), run_id="unpriced-stopped"):
        sample.run_agent("Where is order 4471?", Priced([Turn("Delivered.")], model="claude-unknown-9"), model="anthropic:claude-unknown-9")
    with captured.run("support-agent", budget=Budget(steps=5), run_id="unpriced"):
        sample.run_agent("Where is order 4471?", Priced([Turn("Delivered.")], model="claude-unknown-9"), model="anthropic:claude-unknown-9")
    with captured.run("other-agent", run_id="no-budget"):
        sample.run_agent("Where is order 4471?", Priced([Turn("Delivered.")]))
    captured.shutdown()

    spooled = Tracer("desk", processor=DiskSpool(folder / "spool"))
    with spooled.run("support-agent", run_id="spooled", customer="bluebell"):
        sample.run_agent("Where is order 4471?", Priced([Turn(tool_calls=[("search", {"query": "returns"})]), Turn("Yes.")]))
    spooled.shutdown()

    lines = (folder / "error.jsonl").read_text(encoding="utf-8").splitlines()
    (folder / "error.jsonl").write_text(lines[0][:60] + lines[1] + "\n" + "\n".join(lines[2:]) + "\n", encoding="utf-8")  # a torn line
    with (folder / "captured.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"resourceSpans": [{"scopeSpans": [{"spans": [')  # cut short: not counted, as the viewer waits for the rest


@needs_node
def test_failures_content_unpriced_models_spools_and_torn_lines_read_the_same(tmp_path, monkeypatch):
    folder = tmp_path / "mixed"
    folder.mkdir()
    _extra_runs(folder)
    out = compare(folder, _last_ns(folder) + 10**9, monkeypatch, queries=["user:u-7", "tag:née", "failed"])
    by_id = {r["run_id"]: r for r in out["index"]["runs"]}
    assert by_id["failed"]["status"] == "error" and by_id["unpriced"]["cost"] is None and by_id["spooled"]["customer"] == "bluebell"
    assert by_id["unpriced-stopped"]["stop"] == "dollar limit: the model has no price"
    assert out["index"]["unreadable"] == {"error.jsonl": 1} and out["torn"] == ["captured.jsonl"]
    captured = next(v for v in out["views"].values() if v["run_id"] == "captured")
    assert captured["rows"][0]["content"] and captured["rows"][0]["diff"]


@needs_node
@pytest.mark.parametrize("quiet_s, status", [(1, "running"), (3_600, "unfinished")])
def test_a_run_with_no_end_reads_the_same(tmp_path, monkeypatch, quiet_s, status):
    runs = tmp_path / "runs"
    fill(runs, realistic=False)
    lines = (runs / "demo.jsonl").read_text(encoding="utf-8").splitlines()
    cut = tmp_path / "cut"
    cut.mkdir()
    (cut / "demo.jsonl").write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")  # the last run's own span never arrived
    out = compare(cut, _last_ns(cut) + quiet_s * 10**9, monkeypatch)
    spend = next(r for r in out["index"]["runs"] if r["run_id"] == "spend")
    assert spend["status"] == status


NUMBERS = [0.03125, 1.005, 0.125, 2.675, 1e-05, 1e16, 1e15, 123.0, 0.0001, -0.0001, 0.1 + 0.2, 7.0000000049999995, 1234567.891, 5e-324, 0.6, 33.15]


@needs_node
def test_numbers_are_rounded_and_written_as_python_does():
    script = ("const t = require(process.argv[1]); const xs = JSON.parse(process.argv[2]);"
              "console.log(JSON.stringify(xs.map((x) => [t.fixed(x, 2), t.fixed(x, 4), t.round(x, 8), t.floatRepr(x)]).concat([[t.fsum(xs)]])))")
    out = subprocess.run([NODE or "node", "-e", script, str(ROOT / "src/agent_tracer/web/traces.js"), json.dumps(NUMBERS)],
                         capture_output=True, text=True, check=True)
    got = json.loads(out.stdout)
    assert got[:-1] == [[f"{x:.2f}", f"{x:.4f}", round(x, 8), repr(x)] for x in NUMBERS]
    assert got[-1] == [add_up(NUMBERS)]  # compensated, as the library adds dollars (Python 3.14's sum())


@needs_node
@pytest.mark.parametrize("line, ok", [
    ('{"resourceSpans": []}', True), ("{}", True), ("[1, 2]", False), ('"text"', False), ("not json", False),
    ('{"resourceSpans": [{"scopeSpans": [{"spans": [{"spanId": "ab"}]}]}]}', False),  # no trace id
    ('{"resourceSpans": [{"scopeSpans": [{"spans": [{"traceId": "AB", "spanId": "CD", "startTimeUnixNano": "x"}]}]}]}', False),
    ('{"resource_spans": [{"scope_spans": [{"spans": [{"trace_id": "AB", "span_id": "CD", "start_time_unix_nano": " 5 "}]}]}]}', True),
])
def test_a_line_is_read_or_refused_as_the_python_reader_does(line, ok):
    from agent_tracer.runfiles import parse_line

    try:
        parse_line(line)
        python_ok = True
    except ValueError:
        python_ok = False
    script = "const t = require(process.argv[1]); try { t.parseLine(process.argv[2]); console.log('ok') } catch (e) { console.log('bad') }"
    out = subprocess.run([NODE or "node", "-e", script, str(ROOT / "src/agent_tracer/web/traces.js"), line], capture_output=True, text=True, check=True)
    assert python_ok == ok and out.stdout.strip() == ("ok" if ok else "bad")


def test_the_readme_installs_the_commit_the_site_shows_and_it_exists():
    from agent_tracer import replay

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    use = readme.split("## Use it in your agent", 1)[1].split("\n## ", 1)[0]
    assert replay.INSTALL in use and re.fullmatch(r"[0-9a-f]{40}", replay.PIN)
    assert "https://gb369rtl.github.io/agent-tracer/#try" in use
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout, so the pinned commit cannot be looked up")
    git = ["git", "-C", str(ROOT)]
    if subprocess.run(git + ["rev-parse", "--is-shallow-repository"], capture_output=True, text=True).stdout.strip() == "true":
        pytest.skip("a shallow clone holds too little history to look the pinned commit up (CI fetches it all)")
    found = subprocess.run(git + ["cat-file", "-e", replay.PIN + "^{commit}"], capture_output=True)
    assert found.returncode == 0, f"{replay.PIN} is not in this repository's history"  # so not on GitHub either
