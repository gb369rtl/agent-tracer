"""Reading a folder of run files and spools while they grow, and the runs index built from it."""

from __future__ import annotations

import pytest

from agent_tracer import cli, export
from agent_tracer.demo import demo
from agent_tracer.guard import Budget
from agent_tracer.llm import LLMError, Turn
from agent_tracer.runfiles import Folder, parse_line
from agent_tracer.runview import RunNotFound, build, summaries, view_of
from agent_tracer.sample import agent as sample
from agent_tracer.sample.runaways import Priced
from agent_tracer.spool import DiskSpool
from agent_tracer.tracer import Tracer


@pytest.fixture(scope="module")
def runfile(tmp_path_factory):
    return demo(tmp_path_factory.mktemp("runs") / "demo.jsonl", realistic=False)


def test_the_json_reader_reads_what_protobuf_reads(runfile):
    for line in runfile.read_text(encoding="utf-8").splitlines():
        ours = [s for s, _ in parse_line(line)]
        theirs = [s for rs in export.from_json_line(line).resource_spans for ss in rs.scope_spans for s in ss.spans]
        assert [s.span_id for s in ours] == [s.span_id.hex() for s in theirs]
        assert [s.trace_id for s in ours] == [s.trace_id.hex() for s in theirs]
        assert [s.error for s in ours] == [s.status.code == 2 for s in theirs]
        for a, b in zip(ours, theirs):
            assert set(a.attrs) == {kv.key for kv in b.attributes}
            assert (a.start_ns, a.end_ns) == (b.start_time_unix_nano, b.end_time_unix_nano)


def test_a_folder_is_read_as_it_grows(runfile, tmp_path):
    lines = runfile.read_bytes().splitlines(keepends=True)
    growing = tmp_path / "runs" / "today.jsonl"
    growing.parent.mkdir()
    growing.write_bytes(b"".join(lines[:3]))
    folder = Folder(growing.parent)
    assert folder.refresh() and folder.version == 1
    first = len(folder.spans)
    assert not folder.refresh() and folder.version == 1  # nothing new, nothing re-read

    with growing.open("ab") as f:
        f.write(lines[3][:40])  # half a line: not read until it is whole
    assert not folder.refresh()
    with growing.open("ab") as f:
        f.write(lines[3][40:] + b"".join(lines[4:]))
    assert folder.refresh() and len(folder.spans) > first
    assert {r.run_id for r in summaries(folder)} == {"ok-1", "ok-2", "ok-3", "ok-4", "loop", "spend"}


def test_a_last_line_without_a_newline_is_read_once_whole(runfile, tmp_path):
    lines = runfile.read_text(encoding="utf-8").splitlines()
    f = tmp_path / "no-newline.jsonl"
    f.write_text("\n".join(lines), encoding="utf-8")
    folder = Folder(f)
    folder.refresh()
    assert len(summaries(folder)) == 6


def test_a_bad_line_is_skipped_and_counted(runfile, tmp_path):
    lines = runfile.read_text(encoding="utf-8").splitlines()
    f = tmp_path / "torn.jsonl"
    f.write_text(lines[0][:50] + lines[1] + "\n" + "\n".join(lines[2:]) + "\n", encoding="utf-8")  # a torn line, then a new writer
    folder = Folder(f)
    folder.refresh()
    assert folder.bad_lines == {"torn.jsonl": 1}
    assert len(summaries(folder)) == 6


def test_a_replaced_file_is_read_again_and_a_removed_one_forgotten(runfile, tmp_path):
    f = tmp_path / "a.jsonl"
    f.write_bytes(runfile.read_bytes())
    folder = Folder(tmp_path)
    folder.refresh()
    assert len(summaries(folder)) == 6
    lines = runfile.read_bytes().splitlines(keepends=True)
    f.unlink()
    f.write_bytes(b"".join(lines[:2]) + b"\n" * 4000)  # a different file under the same name, longer than before
    folder.refresh()
    assert len(folder.spans) == sum(len(parse_line(x)) for x in lines[:2])
    f.unlink()
    assert folder.refresh() and folder.spans == {}


def test_spools_are_read_and_hidden_folders_are_not(tmp_path):
    runs = tmp_path / "runs"
    tracer = Tracer("desk", processor=DiskSpool(runs / "spool"))
    with tracer.run("support-agent", run_id="spooled"):
        sample.run_agent("Where is order 4471?", Priced([Turn(tool_calls=[("lookup_order", {"order_id": 4471})]), Turn("Delivered.")]))
    tracer.shutdown()
    hidden = Tracer("desk", processor=DiskSpool(runs / ".spool"))
    with hidden.run("support-agent", run_id="hidden"):
        sample.run_agent("Where is order 4472?", Priced([Turn("Shipped.")]))
    hidden.shutdown()
    folder = Folder(runs)
    folder.refresh()
    assert [r.run_id for r in summaries(folder)] == ["spooled"]


def _cut(runfile, tmp_path):
    lines = runfile.read_text(encoding="utf-8").splitlines()
    cut = tmp_path / "cut.jsonl"
    cut.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")  # the last run's root span never arrived
    return cut


def test_every_status_and_its_reason(runfile, tmp_path):
    tracer = Tracer("desk", export.JsonLinesExporter(tmp_path / "error.jsonl"), batch=False)

    def overloaded(r):
        if len(r.messages) > 2:
            raise LLMError("the provider answered 529: overloaded")
        return Turn(tool_calls=[("lookup_order", {"order_id": 4471})])

    with pytest.raises(LLMError), tracer.run("support-agent", budget=Budget(usd=1.00), run_id="failed"):
        sample.run_agent("Where is order 4471?", Priced(overloaded))
    tracer.shutdown()
    _cut(runfile, tmp_path)
    folder = Folder(tmp_path)
    folder.refresh()
    by_id = {r.run_id: r for r in summaries(folder)}
    assert by_id["ok-1"].status == "completed" and by_id["ok-1"].stop == ""
    assert (by_id["loop"].status, by_id["loop"].stop) == ("stopped", "loop: search ×4")
    assert by_id["failed"].status == "error" and by_id["failed"].stop == "LLMError in claude-opus-5-5"
    assert by_id["spend"].status == "running" and by_id["spend"].cost is not None and by_id["spend"].model_calls > 0

    later = max(r.last_ns for r in by_id.values()) + 3_600 * 10**9
    by_id = {r.run_id: r for r in summaries(folder, now_ns=later)}
    assert (by_id["spend"].status, by_id["spend"].stop) == ("unfinished", "no end recorded")
    view = view_of(folder, "spend", now_ns=later)
    assert view.status == "unfinished" and "nothing new has been written for 1 h 0 min" in view.verdict


def test_the_stopped_runs_say_which_limit(runfile):
    folder = Folder(runfile)
    folder.refresh()
    spend = next(r for r in summaries(folder) if r.run_id == "spend")
    assert spend.stop == "dollar limit $0.60" and spend.downgraded_to == "claude-haiku-5-5"
    assert spend.models == ["claude-opus-5-5", "claude-haiku-5-5"] and spend.cost <= 0.60
    assert spend.input_tokens > 0 and spend.output_tokens > 0 and spend.budget_usd == 0.60
    assert spend.matches("haiku spend") and not spend.matches("ok-1")


def test_a_missing_run_is_a_plain_error(runfile, tmp_path, capsys):
    with pytest.raises(RunNotFound):
        build(runfile, "nope")
    with pytest.raises(ValueError):  # what build raised before; callers that caught it still do
        build(runfile, "nope")
    assert cli.main(["show", str(runfile), "--run", "nope"]) == 1
    assert cli.main(["runs", str(tmp_path / "missing")]) == 1
    err = capsys.readouterr().err
    assert "no run 'nope'" in err and "does not exist" in err


def test_the_runs_command_prints_the_index(runfile, capsys):
    assert cli.main(["runs", str(runfile)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split()[:3] == ["run", "status", "agent"]
    assert any(line.startswith("loop") and "stopped" in line and "loop: search ×4" in line for line in out)
