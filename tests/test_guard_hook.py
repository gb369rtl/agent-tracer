"""The guard as a Claude Code hook, fed the documented hook JSON on stdin (code.claude.com/docs/en/hooks, read 2026-12-01):
limits counted from the session's transcript, the block-then-stop loop rule, the subagent depth cap, the warning about an
API key in the environment; and `guard install`/`uninstall`, which show the change to a settings file and ask first."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_tracer.cli import main
from agent_tracer.coding import hook, install, sample
from agent_tracer.coding.hook import Limits, handle

FAILED = "Exit code 1\nnpm ERR! code 2\nsrc/cart/total.ts:14:3 TS2322"


@pytest.fixture
def state(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "state"
    monkeypatch.setenv("AGENT_TRACER_STATE", str(root))
    return root


@pytest.fixture
def transcript(tmp_path) -> Path:
    """Session A of the sample, with its subagent: $0.396314 in the main conversation and $0.0033056 in the subagent."""
    root = tmp_path / "projects"
    sample.write(root)
    return root / sample.PROJECT_DIR / f"{sample.SESSION_A}.jsonl"


def ev(name: str, session: str = "s1", **fields) -> dict:
    return {"session_id": session, "transcript_path": fields.pop("transcript", None), "cwd": "/home/dev/shop", "permission_mode": "default",
            "hook_event_name": name, **fields}


def bash(command: str = "npm run build") -> dict:
    return {"command": command, "description": "Build"}


def failed(session="s1", command="npm run build", error=FAILED, **kw) -> dict:
    return ev("PostToolUseFailure", session, tool_name="Bash", tool_input=bash(command), tool_use_id="toolu_x", error=error, is_interrupt=False, **kw)


def pre(session="s1", tool="Bash", args=None, **kw) -> dict:
    return ev("PreToolUse", session, tool_name=tool, tool_input=bash() if args is None else args, tool_use_id="toolu_y", **kw)


# ---- spending limits ----------------------------------------------------------------------------------------
def test_spend_is_counted_from_the_transcript_and_subagents_once(state, transcript):
    with hook.State("s1", state) as s:
        s.read(str(transcript))
        t = s.totals()
    assert t["usd"] == pytest.approx(0.396314 + 0.0033056, abs=1e-9)  # the parent response replayed in the subagent's file once
    assert t["steps"] == 8 + 4


def test_a_session_over_its_dollar_limit_is_stopped_at_the_next_tool_call(state, transcript):
    out = handle(pre(transcript=str(transcript)), Limits(usd=0.39), state)
    assert out["continue"] is False and out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert out["stopReason"].startswith("[agent-tracer guard: stop usd $0.3996 of $0.39] This session reached its dollar limit")
    assert "agent-tracer guard reset s1" in out["stopReason"]
    block = handle(ev("UserPromptSubmit", prompt="carry on", transcript=str(transcript)), Limits(usd=0.39), state)
    assert block["decision"] == "block" and "dollar limit" in block["reason"]  # a new prompt is refused too


def test_a_warning_at_80_percent_once(state, transcript):
    first = handle(pre(transcript=str(transcript)), Limits(usd=0.45), state)
    assert first["systemMessage"].startswith("[agent-tracer guard: warn usd 80%] 80% of this session's dollar limit is used ($0.40 of $0.45)")
    assert "permissionDecision" not in first["hookSpecificOutput"]
    assert handle(pre(transcript=str(transcript)), Limits(usd=0.45), state) is None


def test_token_and_call_limits(state, transcript):
    assert handle(pre(transcript=str(transcript)), Limits(steps=12), state)["stopReason"].startswith("[agent-tracer guard: stop steps 12")
    out = handle(pre("s2", transcript=str(transcript)), Limits(tokens=100_000), state)
    assert out["stopReason"].startswith("[agent-tracer guard: stop tokens ") and "token limit" in out["stopReason"]


def test_a_resumed_session_counts_from_when_it_resumed(state, transcript):
    start = handle(ev("SessionStart", source="resume", model="claude-opus-5-5", transcript=str(transcript)), Limits(usd=0.39), state, env={})
    assert "limits this session to $0.39 (API-equivalent)" in start["hookSpecificOutput"]["additionalContext"]
    assert handle(pre(transcript=str(transcript)), Limits(usd=0.39), state) is None  # the history is not new spend


# ---- loops ---------------------------------------------------------------------------------------------------
def test_the_same_failing_command_is_refused_once_then_the_session_stops(state):
    limits = Limits(repeats=4)
    for i in range(4):
        assert handle(pre(), limits, state) is None
        handle(failed(), limits, state)
        if i == 1:  # reading a file in between does not break the run
            handle(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/x"}, tool_response={"content": "..."}), limits, state)
    block = handle(pre(), limits, state)
    assert block["hookSpecificOutput"]["permissionDecision"] == "deny" and "continue" not in block
    assert block["hookSpecificOutput"]["permissionDecisionReason"].startswith("[agent-tracer guard: block repeated_calls Bash x4]")
    assert handle(pre(args=bash("npm run lint")), limits, state) is None  # something different is fine
    stop = handle(pre(), limits, state)
    assert stop["continue"] is False and stop["stopReason"].startswith("[agent-tracer guard: stop repeated_calls Bash x4]")
    assert handle(pre(args=bash("ls")), limits, state)["continue"] is False  # stopped stays stopped
    assert main(["guard", "reset", "s1"]) == 0
    assert handle(pre(args=bash("ls")), limits, state) is None


def test_progress_is_not_a_loop(state):
    """Polling that sees a different result each time, or a command with different arguments, is left alone."""
    limits = Limits(repeats=3)
    for i in range(6):
        handle(failed(error=f"{i} of 6 done"), limits, state)
        assert handle(pre(), limits, state) is None
    for i in range(6):
        handle(failed("s2", command=f"pytest tests/test_{i}.py"), limits, state)
        assert handle(pre("s2", args=bash(f"pytest tests/test_{i + 1}.py")), limits, state) is None


def test_subagents_in_a_subagent_are_capped(state):
    limits = Limits(depth=2)
    spawn = {"description": "dig", "prompt": "dig deeper", "subagent_type": "general-purpose"}
    assert handle(pre(tool="Agent", args=spawn), limits, state) is None
    handle(ev("SubagentStart", agent_id="a1", agent_type="general-purpose"), limits, state)
    assert handle(pre(tool="Agent", args=spawn, agent_id="a1", agent_type="general-purpose"), limits, state) is None
    handle(ev("SubagentStart", agent_id="a2", agent_type="general-purpose"), limits, state)
    out = handle(pre(tool="Agent", args=spawn, agent_id="a2", agent_type="general-purpose"), limits, state)
    assert out["hookSpecificOutput"]["permissionDecisionReason"].startswith("[agent-tracer guard: block depth 3 of 2]")
    assert "continue" not in out


# ---- who pays ------------------------------------------------------------------------------------------------
def test_an_api_key_in_the_environment_is_warned_about_and_never_shown(state):
    key = "sk-ant-api03-" + "x" * 40
    out = handle(ev("SessionStart", source="startup"), Limits(usd=20), state, env={"ANTHROPIC_API_KEY": key})
    assert out["systemMessage"].startswith("[agent-tracer guard: warn billing ANTHROPIC_API_KEY] ANTHROPIC_API_KEY is set in this shell")
    assert "unset ANTHROPIC_API_KEY" in out["systemMessage"] and key not in json.dumps(out)
    assert key not in (state / "s1.json").read_text()
    assert "systemMessage" not in handle(ev("SessionStart", "s2", source="startup"), Limits(usd=20), state, env={})
    quiet = handle(ev("SessionStart", "s3", source="startup"), Limits(warn_api_key=False), state, env={"ANTHROPIC_API_KEY": key})
    assert "systemMessage" not in quiet


# ---- the command Claude Code runs ----------------------------------------------------------------------------------
def test_the_hook_command_reads_stdin_and_answers_on_stdout(state, transcript):
    run = subprocess.run([sys.executable, "-m", "agent_tracer", "hook", "claude-code", "--usd", "0.39"], input=json.dumps(pre(transcript=str(transcript))),
                         capture_output=True, text=True, timeout=60, env={"AGENT_TRACER_STATE": str(state), "PATH": "/usr/bin:/bin"})
    assert run.returncode == 0 and json.loads(run.stdout)["continue"] is False


def test_the_hook_fails_open_on_its_own_errors(state, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert main(["hook", "claude-code"]) == 0
    assert capsys.readouterr().out == "" and "JSONDecodeError" in (state / "errors.log").read_text()


def test_limits_can_be_changed_from_the_environment(state, transcript, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_TRACER_GUARD_USD", "0.39")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(pre(transcript=str(transcript)))))
    assert main(["hook", "claude-code", "--usd", "100"]) == 0
    assert json.loads(capsys.readouterr().out)["continue"] is False


def test_status_shows_each_session(state, transcript, capsys):
    handle(pre(transcript=str(transcript)), Limits(usd=0.39), state)
    assert main(["guard", "status"]) == 0
    out = capsys.readouterr().out
    assert "s1  $0.3996  " in out and "STOPPED: usd $0.3996 of $0.39" in out


# ---- install and uninstall -------------------------------------------------------------------------------------
@pytest.fixture
def settings(tmp_path, monkeypatch) -> Path:
    config = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    path = config / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"model": "opus", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "./lint.sh"}]}]},
                                "permissions": {"allow": ["Bash(npm test)"]}}, indent=2) + "\n")
    return path


def test_install_shows_the_change_asks_and_keeps_everything_else(settings, capsys):
    before = json.loads(settings.read_text())
    assert main(["guard", "install", "--usd", "15", "--yes"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("The guard will limit each Claude Code session to $15.00 (API-equivalent)")
    assert f"+++ {settings} (after)" in out and any(l.startswith("+") and "agent_tracer hook claude-code --usd 15" in l for l in out.splitlines())
    after = json.loads(settings.read_text())
    assert after["model"] == "opus" and after["permissions"] == before["permissions"]
    assert after["hooks"]["PreToolUse"][0] == before["hooks"]["PreToolUse"][0]  # the user's own hook, untouched
    cmd = after["hooks"]["PreToolUse"][1]["hooks"][0]["command"]
    assert cmd.endswith("-m agent_tracer hook claude-code --usd 15 --repeats 4 --depth 3") and sys.executable in cmd
    assert sorted(after["hooks"]) == sorted(hook.EVENTS)
    assert json.loads(settings.with_name("settings.json.agent-tracer.bak").read_text()) == before
    assert main(["guard", "install", "--usd", "15", "--yes"]) == 0 and "nothing to change" in capsys.readouterr().out  # twice: no duplicates
    assert main(["guard", "uninstall", "--yes"]) == 0
    assert json.loads(settings.read_text()) == before


def test_install_writes_nothing_unless_the_user_says_yes(settings):
    before = settings.read_text()
    said = []
    assert install.change(settings, lambda s: install.with_guard(s, Limits(usd=20)), yes=False, ask=lambda q: (said.append(q), "n")[1],
                          say=lambda _: None) == 1
    assert settings.read_text() == before and said == [f"Write this to {settings}? [y/N] "]
    assert install.change(settings, lambda s: install.with_guard(s, Limits(usd=20)), yes=False, ask=lambda q: "y", say=lambda _: None) == 0
    assert "agent_tracer hook claude-code" in settings.read_text()


def test_project_and_local_scopes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert install.settings_path("project") == tmp_path / ".claude" / "settings.json"
    assert install.settings_path("local") == tmp_path / ".claude" / "settings.local.json"
    assert main(["guard", "install", "--scope", "local", "--yes", "--repeats", "0", "--depth", "0", "--usd", "5"]) == 0
    written = json.loads((tmp_path / ".claude" / "settings.local.json").read_text())
    assert written["hooks"]["PreToolUse"][0]["hooks"][0]["command"].endswith("hook claude-code --usd 5")


def test_a_broken_settings_file_is_left_alone(settings, capsys):
    settings.write_text("{ not json")
    assert main(["guard", "install", "--yes"]) == 1
    assert "nothing was changed" in capsys.readouterr().out and settings.read_text() == "{ not json"


def test_install_refuses_to_point_hooks_into_uvx_s_cache():
    assert install.ephemeral("/home/u/.cache/uv/archive-v0/abc/bin/python") and not install.ephemeral("/home/u/.local/share/uv/tools/agent-tracer/bin/python")
