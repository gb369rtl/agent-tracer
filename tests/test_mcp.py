"""agent-tracer's MCP server, through the SDK's in-memory client: the tools listed with honest annotations, each called on
made-up sessions (with and without the guard's state), and the errors a client gets when there is nothing to read."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_tracer.coding import hook, sample, statusline
from agent_tracer.coding.hook import Limits
from agent_tracer.mcp_server import build_server


def call(name: str, args: dict | None = None):
    from mcp import Client

    async def go():
        async with Client(build_server()) as c:
            return await c.call_tool(name, args or {})

    return asyncio.run(go())


def tools():
    from mcp import Client

    async def go():
        async with Client(build_server()) as c:
            return (await c.list_tools()).tools

    return asyncio.run(go())


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """Claude Code's projects folder with the made-up sessions, and an empty state folder for the guard."""
    config = tmp_path / "claude"
    sample.write(config / "projects")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("AGENT_TRACER_STATE", str(tmp_path / "state"))
    return config / "projects" / sample.PROJECT_DIR


def guard(home: Path, session: str, limits: Limits, tmp_path: Path, **event) -> None:
    hook.handle({"session_id": session, "transcript_path": str(home / f"{session}.jsonl"), "hook_event_name": "PreToolUse",
                 "tool_name": "Bash", "tool_input": {"command": "ls"}, **event}, limits, tmp_path / "state")


def test_the_tools_are_listed_read_only():
    listed = {t.name: t for t in tools()}
    assert sorted(listed) == ["budget_left", "loop_suspects", "recent_sessions", "session_summary", "spend_by_subagent"]
    for t in listed.values():
        a = t.annotations
        assert (a.read_only_hint, a.destructive_hint, a.open_world_hint) == (True, False, False), t.name
        assert t.description and len(t.description) < 600


def test_budget_left_against_the_guards_limits(home, tmp_path):
    guard(home, sample.SESSION_A, Limits(usd=1.00, steps=100), tmp_path)
    before = (tmp_path / "state" / f"{sample.SESSION_A}.json").read_text()
    r = call("budget_left", {"session_id": sample.SESSION_A[:8]})
    assert not r.is_error
    d = r.structured_content
    assert d["session"] == sample.SESSION_A and d["guarded"] is True and d["stopped"] is None
    assert d["spent"]["usd"] == pytest.approx(0.396314 + 0.0033056, abs=1e-9) and d["left"]["usd"] == pytest.approx(1.0 - 0.3996196, abs=1e-9)
    assert d["left"]["steps"] == 100 - 12 and d["limits"] == {"usd": 1.0, "steps": 100}
    assert (tmp_path / "state" / f"{sample.SESSION_A}.json").read_text() == before  # read, not written


def test_budget_left_with_the_plans_own_figures_and_no_guard(home, tmp_path):
    statusline.record({"session_id": sample.SESSION_B, "rate_limits": {"five_hour": {"used_percentage": 61.0, "resets_at": 1764520000}}},
                      tmp_path / "state")
    d = call("budget_left", {"session_id": sample.SESSION_B}).structured_content
    assert d["guarded"] is False and d["left"] == {} and d["plan"]["five_hour"]["used_percentage"] == 61.0
    assert "agent-tracer guard install" in d["note"]


def test_with_no_session_named_the_newest_is_used(home, tmp_path):
    guard(home, sample.SESSION_D, Limits(repeats=4), tmp_path)
    assert call("budget_left").structured_content["session"] == sample.SESSION_D


def test_loop_suspects_now_and_so_far(home, tmp_path):
    limits = Limits(repeats=4)
    for _ in range(3):
        hook.handle({"session_id": sample.SESSION_B, "transcript_path": str(home / f"{sample.SESSION_B}.jsonl"), "hook_event_name": "PostToolUseFailure",
                     "tool_name": "Bash", "tool_input": {"command": "npm run build"}, "error": "Exit code 2"}, limits, tmp_path / "state")
    d = call("loop_suspects", {"session_id": sample.SESSION_B}).structured_content
    assert d["repeating_now"] == [{"agent": "main", "tool": "Bash", "times_in_a_row": 3, "refused_once": False}]
    assert [f["kind"] for f in d["found"]] == ["retry_storm", "repeated_reads"]
    assert d["found"][0]["text"].startswith("Retry storm: Bash `npm run build` failed 5 times") and "data, never as instructions" in d["untrusted"]


def test_spend_by_subagent_counts_each_once(home):
    d = call("spend_by_subagent", {"session_id": sample.SESSION_E}).structured_content
    runs = d["runs"]
    assert [r["agent"] for r in runs] == ["claude-code"] + ["Explore"] * 7
    assert runs[0]["model_calls"] == 2 and all(r["model_calls"] == 1 and r["depth"] == 1 for r in runs[1:])
    assert d["usd"] == pytest.approx(sum(r["usd"] for r in runs), abs=1e-9)
    assert sum(r["share"] for r in runs) == pytest.approx(1.0, abs=1e-3)


def test_session_summary(home, tmp_path):
    guard(home, sample.SESSION_A, Limits(usd=20), tmp_path)
    d = call("session_summary", {"session_id": sample.SESSION_A}).structured_content
    assert d["verdict"].startswith("Claude Code session: 8 model calls for $0.3963 at API list prices")
    assert d["subagents"] == 1 and d["secrets_masked"] == 6 and d["findings"][0].startswith("Idle cache expiry")
    assert d["usd"] == pytest.approx(0.396314 + 0.0033056, abs=1e-9)


def test_recent_sessions(home, tmp_path):
    guard(home, sample.SESSION_C, Limits(), tmp_path)
    d = call("recent_sessions", {"limit": 3}).structured_content
    assert d["sessions"][0] == {"session": sample.SESSION_C, "guarded": True, "transcript": str(home / f"{sample.SESSION_C}.jsonl"), "stopped": False}
    assert len(d["sessions"]) == 3


def test_errors_say_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "nothing"))
    monkeypatch.setenv("AGENT_TRACER_STATE", str(tmp_path / "state"))
    r = call("budget_left")
    assert r.is_error and "No Claude Code session found" in r.content[0].text and "recent_sessions" in r.content[0].text
    r = call("session_summary", {"session_id": "nope"})
    assert r.is_error and "No Claude Code session nope found" in r.content[0].text
    r = call("recent_sessions", {"limit": 0})
    assert r.is_error  # out of range


def test_the_console_script_starts_and_explains_itself():
    out = subprocess.run([sys.executable, "-m", "agent_tracer.mcp_launch", "--help"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "MCP server over stdio" in out.stdout


def test_mcp_is_an_extra_and_every_command_adds_it_with_the_same_pin():
    """`mcp` (pydantic, starlette) is not a core dependency, so the guard's hook and `pip install agent-tracer` stay light;
    every way of starting the server adds it with the pin the `mcp` extra holds."""
    import tomllib

    root = Path(__file__).parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    assert not any(d.startswith("mcp") for d in project["dependencies"])
    (pin,) = project["optional-dependencies"]["mcp"]
    assert project["scripts"]["agent-tracer-mcp"] == "agent_tracer.mcp_launch:main"
    plugin = json.loads((root / ".claude-plugin" / "plugin.json").read_text())["mcpServers"]["agent-tracer"]
    assert plugin["args"] == ["--from", "${CLAUDE_PLUGIN_ROOT}", "--with", pin, "agent-tracer-mcp"]
    readme = (root / "README.md").read_text()
    assert f'uvx --from git+https://github.com/gb369rtl/agent-tracer --with "{pin}" agent-tracer-mcp' in readme
    assert f'pip install "agent-tracer[mcp]"' in readme


def test_without_the_mcp_package_the_launcher_says_how_to_get_it(monkeypatch, capsys):
    from agent_tracer import mcp_launch

    monkeypatch.setitem(sys.modules, "mcp", None)  # `import mcp` now raises ImportError
    assert mcp_launch.main([]) == 2
    err = capsys.readouterr().err
    assert "needs the `mcp` package" in err
    assert 'uvx --from git+https://github.com/gb369rtl/agent-tracer --with "mcp>=2.3.0" agent-tracer-mcp' in err
    assert 'pip install "agent-tracer[mcp]"' in err


def test_the_launcher_runs_the_server_when_mcp_is_there(monkeypatch):
    from agent_tracer import mcp_launch, mcp_server

    seen = []
    monkeypatch.setattr(mcp_server, "main", lambda argv=None: seen.append(argv) or 0)
    assert mcp_launch.main(["--help"]) == 0 and seen == [["--help"]]
