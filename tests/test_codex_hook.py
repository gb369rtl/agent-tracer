"""The guard as a Codex hook, fed the documented hook JSON on stdin (learn.chatgpt.com/docs/hooks, read 2026-12-01): limits
counted from the session's rollout, the block-then-stop loop rule, the API-key warning, and what differs from Claude Code's
because Codex's hooks differ (a PreToolUse answer has no `continue`; a stop is every further call denied, PostToolUse's
`continue: false`, and the next prompt blocked); and `guard install --agent codex`.

Codex is never run: the rollouts are made up (coding/codex_sample.py) and the hook is driven with the events its docs list."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_tracer.cli import main
from agent_tracer.coding import codex_hook, codex_sample as cs, hook, install
from agent_tracer.coding.hook import Limits
from agent_tracer.coding.codex_hook import CodexState, handle

MAIN_USD = 0.07995  # the main session's seven requests (tests/test_codex.py works it by hand)
CHILD_USD = 0.004215  # the subagent's own two requests, on gpt-5.4-mini
FAILED = {"output": "FAIL tests/cart.test.ts", "metadata": {"exit_code": 1, "duration_seconds": 0.8}}


@pytest.fixture
def state(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "state"
    monkeypatch.setenv("AGENT_TRACER_STATE", str(root))
    return root


@pytest.fixture
def rollout(tmp_path) -> Path:
    """The main session of the sample and its subagent's rollout beside it."""
    return cs.write(tmp_path / "codex" / "sessions")["main"]


def ev(name: str, session: str = "s1", **fields) -> dict:
    return {"session_id": session, "transcript_path": fields.pop("transcript", None), "cwd": "/home/dev/shop", "permission_mode": "default",
            "model": "gpt-5.4", "turn_id": "turn-1", "hook_event_name": name, **fields}


def pre(session="s1", tool="Bash", command="npm test", **kw) -> dict:
    return ev("PreToolUse", session, tool_name=tool, tool_input={"command": command}, tool_use_id="call_x", **kw)


def post(session="s1", tool="Bash", command="npm test", response=FAILED, **kw) -> dict:
    return ev("PostToolUse", session, tool_name=tool, tool_input={"command": command}, tool_use_id="call_x", tool_response=response, **kw)


# ---- spending limits ------------------------------------------------------------------------------------------
def test_spend_is_counted_from_the_rollout_each_request_once(state, rollout):
    with CodexState("s1", state) as s:
        s.read(str(rollout))
        t = s.totals()
    assert t["usd"] == pytest.approx(MAIN_USD, abs=1e-9) and t["steps"] == 7  # the repeated token_count is not a request
    assert t["tokens"] == sum(i + o for i, _, o in [(12000, 0, 300), (12600, 12000, 180), (13000, 12600, 150), (13300, 13000, 140), (13400, 13300, 420),
                                                    (13900, 13400, 260), (14200, 13900, 210)])


def test_a_subagents_rollout_is_counted_once_it_has_started_and_its_replay_is_not(state, rollout):
    handle(ev("SubagentStart", agent_id=cs.CHILD, agent_type="explorer", transcript=str(rollout)), Limits(), state)
    with CodexState("s1", state) as s:
        s.read(str(rollout))
        t = s.totals()
    assert t["usd"] == pytest.approx(MAIN_USD + CHILD_USD, abs=1e-9) and t["steps"] == 7 + 2  # its first three requests are its parent's, replayed
    assert str(next(Path(rollout).parent.glob(f"*{cs.CHILD}.jsonl"))) == s.data["agent_files"][cs.CHILD]
    again = CodexState("s1", state)  # reading on adds nothing
    with again:
        again.read(str(rollout))
        assert again.totals()["steps"] == 9


def test_a_session_over_its_dollar_limit_stops_and_what_codex_does_not_support_is_not_sent(state, rollout):
    out = handle(pre(transcript=str(rollout)), Limits(usd=0.05), state)
    deny = out["hookSpecificOutput"]
    assert deny["hookEventName"] == "PreToolUse" and deny["permissionDecision"] == "deny"
    assert deny["permissionDecisionReason"].startswith("[agent-tracer guard: stop usd $0.0799 of $0.05] This session reached its dollar limit")
    assert "stop and tell the user" in deny["permissionDecisionReason"] and "agent-tracer guard reset s1" in deny["permissionDecisionReason"]
    assert set(out) == {"hookSpecificOutput"}  # `continue` and `stopReason` mark a PreToolUse hook failed in Codex, and the call goes ahead
    assert handle(pre(command="ls"), Limits(usd=0.05), state)["hookSpecificOutput"]["permissionDecision"] == "deny"  # stopped stays stopped
    prompt = handle(ev("UserPromptSubmit", prompt="carry on"), Limits(usd=0.05), state)
    assert prompt["decision"] == "block" and "dollar limit" in prompt["reason"]
    after = handle(post(command="ls", response={"output": "x", "metadata": {"exit_code": 0}}), Limits(usd=0.05), state)
    assert after["continue"] is False and after["stopReason"].startswith("[agent-tracer guard: stop usd")  # PostToolUse supports it


def test_post_tool_use_stops_the_session_the_tool_call_pushed_over_its_limit(state, rollout):
    out = handle(post(transcript=str(rollout)), Limits(steps=7), state)
    assert out["continue"] is False and out["stopReason"].startswith("[agent-tracer guard: stop steps 7 of 7 model calls]")
    assert set(out) == {"continue", "stopReason"}


def test_a_warning_at_80_percent_once(state, rollout):
    first = handle(pre(transcript=str(rollout)), Limits(usd=0.099), state)
    assert first["systemMessage"].startswith("[agent-tracer guard: warn usd 80%] 80% of this session's dollar limit is used ($0.08 of $0.10)")
    assert "permissionDecision" not in first["hookSpecificOutput"]
    assert handle(pre(transcript=str(rollout)), Limits(usd=0.099), state) is None


def test_a_resumed_or_forked_session_counts_from_when_it_started_again(state, rollout):
    start = handle(ev("SessionStart", source="resume", transcript=str(rollout)), Limits(usd=0.05), state, env={})
    assert "limits this session to $0.05 (API-equivalent)" in start["hookSpecificOutput"]["additionalContext"] and start["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert handle(pre(transcript=str(rollout)), Limits(usd=0.05), state) is None  # the history is not new spend
    compact = handle(ev("SessionStart", "s2", source="compact", transcript=str(rollout)), Limits(usd=0.05), state, env={})
    assert compact is not None and handle(pre("s2", transcript=str(rollout)), Limits(usd=0.05), state)["hookSpecificOutput"]["permissionDecision"] == "deny"  # a compaction is not a new start


def test_a_model_with_no_price_or_a_tier_with_none_is_said_and_never_counted_as_free(state, tmp_path):
    path = cs.unpriced_session().write(tmp_path / "sessions")
    out = handle(pre(transcript=str(path)), Limits(usd=1.0), state)
    assert out["systemMessage"].startswith("[agent-tracer guard: warn usd unpriced] gpt-5.3-codex, gpt-5.4 (priority service tier) are not in agent-tracer's price table")
    assert handle(pre(transcript=str(path)), Limits(steps=2), state)["hookSpecificOutput"]["permissionDecision"] == "deny"  # the call limit still holds


# ---- loops ---------------------------------------------------------------------------------------------------
def test_the_same_failing_command_is_refused_once_then_the_session_stops(state):
    limits = Limits(repeats=4)
    for _ in range(4):
        assert handle(pre(), limits, state) is None
        handle(post(), limits, state)
    block = handle(pre(), limits, state)
    reason = block["hookSpecificOutput"]["permissionDecisionReason"]
    assert reason.startswith("[agent-tracer guard: block repeated_calls Bash x4]") and set(block) == {"hookSpecificOutput"}
    assert handle(pre(command="npm run lint"), limits, state) is None  # something different is fine
    stop = handle(pre(), limits, state)
    assert stop["hookSpecificOutput"]["permissionDecisionReason"].startswith("[agent-tracer guard: stop repeated_calls Bash x4]") and set(stop) == {"hookSpecificOutput"}
    assert handle(pre(command="ls"), limits, state)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert main(["guard", "reset", "s1"]) == 0
    assert handle(pre(command="ls"), limits, state) is None


def test_how_long_a_command_took_does_not_hide_a_loop(state):
    limits = Limits(repeats=3)
    for i in range(3):
        handle(post(response={"output": "FAIL", "metadata": {"exit_code": 1, "duration_seconds": 0.5 + i}}), limits, state)
    assert handle(pre(), limits, state)["hookSpecificOutput"]["permissionDecisionReason"].startswith("[agent-tracer guard: block repeated_calls")


def test_progress_is_not_a_loop(state):
    limits = Limits(repeats=3)
    for i in range(6):
        handle(post(response={"output": f"{i} of 6 done", "metadata": {"exit_code": 1}}), limits, state)
        assert handle(pre(), limits, state) is None
    for i in range(6):
        handle(post("s2", command=f"pytest tests/test_{i}.py"), limits, state)
        assert handle(pre("s2", command=f"pytest tests/test_{i + 1}.py"), limits, state) is None


def test_every_shell_tool_is_one_tool_as_codex_names_it(state):
    """Codex's hooks give a shell command's tool_name as Bash (and `tool_input.command`); a shell tool under another name
    (exec_command, as the rollout calls it) is the same tool here."""
    assert codex_hook._tool("shell") == codex_hook._tool("exec_command") == codex_hook._tool("Bash") == "Bash"
    assert codex_hook._tool("apply_patch") == "apply_patch"
    limits = Limits(repeats=3)
    for tool in ("Bash", "exec_command", "shell"):
        handle(post(tool=tool), limits, state)
    assert "block repeated_calls Bash x3" in handle(pre(tool="Bash"), limits, state)["hookSpecificOutput"]["permissionDecisionReason"]


def test_without_a_rollout_the_loop_rule_still_works(state):
    limits = Limits(repeats=2, usd=1.0)
    for _ in range(2):
        handle(post(), limits, state)  # transcript_path is null
    assert "block repeated_calls" in handle(pre(), limits, state)["hookSpecificOutput"]["permissionDecisionReason"]


# ---- who pays ------------------------------------------------------------------------------------------------
def test_an_api_key_in_the_environment_is_warned_about_and_never_shown(state):
    key = "sk-" + "x" * 40
    out = handle(ev("SessionStart", source="startup"), Limits(usd=20), state, env={"CODEX_API_KEY": key})
    assert out["systemMessage"].startswith("[agent-tracer guard: warn billing CODEX_API_KEY] CODEX_API_KEY is set in this shell")
    assert "unset CODEX_API_KEY" in out["systemMessage"] and key not in json.dumps(out) and key not in (state / "s1.json").read_text()
    assert "systemMessage" not in handle(ev("SessionStart", "s2", source="startup"), Limits(usd=20), state, env={})
    assert "systemMessage" not in handle(ev("SessionStart", "s3", source="startup"), Limits(warn_api_key=False), state, env={"OPENAI_API_KEY": key})


# ---- the command Codex runs --------------------------------------------------------------------------------------
def test_the_hook_command_reads_stdin_and_answers_on_stdout(state, rollout):
    run = subprocess.run([sys.executable, "-m", "agent_tracer", "hook", "codex", "--usd", "0.05"], input=json.dumps(pre(transcript=str(rollout))),
                         capture_output=True, text=True, timeout=60, env={"AGENT_TRACER_STATE": str(state), "PATH": "/usr/bin:/bin"})
    assert run.returncode == 0 and json.loads(run.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_hook_fails_open_on_its_own_errors(state, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert main(["hook", "codex"]) == 0
    assert capsys.readouterr().out == "" and "JSONDecodeError" in (state / "errors.log").read_text()


def test_status_shows_each_session_and_which_agent(state, rollout, capsys):
    handle(pre(transcript=str(rollout)), Limits(usd=0.05), state)
    assert main(["guard", "status"]) == 0
    out = capsys.readouterr().out
    assert "s1  $0.0799  " in out and "[codex]" in out and "STOPPED: usd $0.0799 of $0.05" in out


# ---- install and uninstall -----------------------------------------------------------------------------------------
@pytest.fixture
def hooks_file(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    path = home / "hooks.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "./lint.sh"}]}]}}, indent=2) + "\n")
    return path


def test_install_shows_the_change_keeps_the_users_hooks_and_says_to_trust_them(hooks_file, capsys):
    before = json.loads(hooks_file.read_text())
    assert install.hooks_path("codex", "user") == hooks_file
    assert main(["guard", "install", "--agent", "codex", "--usd", "15", "--yes"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("The guard will limit each Codex session to $15.00 (API-equivalent)") and "cannot say which subagent a call came from" in out
    assert f"+++ {hooks_file} (after)" in out and "/hooks" in out and "trust" in out
    after = json.loads(hooks_file.read_text())
    assert after["hooks"]["PreToolUse"][0] == before["hooks"]["PreToolUse"][0]
    group = after["hooks"]["PreToolUse"][1]
    assert group["matcher"] == "*" and group["hooks"][0]["type"] == "command" and group["hooks"][0]["timeout"] == 10
    assert group["hooks"][0]["command"].endswith("-m agent_tracer hook codex --usd 15 --repeats 4") and sys.executable in group["hooks"][0]["command"]  # no depth
    assert sorted(after["hooks"]) == sorted(codex_hook.EVENTS) and "matcher" not in after["hooks"]["SessionStart"][0]
    assert main(["guard", "install", "--agent", "codex", "--usd", "15", "--yes"]) == 0 and "nothing to change" in capsys.readouterr().out
    assert main(["guard", "uninstall", "--agent", "codex", "--yes"]) == 0
    assert json.loads(hooks_file.read_text()) == before


def test_installing_for_codex_and_for_claude_code_do_not_touch_each_others_hooks(tmp_path, monkeypatch):
    settings = {"hooks": {}}
    both = install.with_guard(install.with_guard(settings, Limits(usd=5), agent="codex"), Limits(usd=5), agent="claude-code")
    assert sum("hook codex" in h["command"] for g in both["hooks"]["PreToolUse"] for h in g["hooks"]) == 1
    assert sum("hook claude-code" in h["command"] for g in both["hooks"]["PreToolUse"] for h in g["hooks"]) == 1
    assert "hook claude-code" not in json.dumps(install.without(both, "claude-code")["hooks"]) and "hook codex" in json.dumps(install.without(both, "claude-code")["hooks"])


def test_project_scope_is_the_projects_codex_folder_and_there_is_no_local_scope(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert install.hooks_path("codex", "project") == tmp_path / ".codex" / "hooks.json"
    assert main(["guard", "install", "--agent", "codex", "--scope", "project", "--yes", "--usd", "5", "--repeats", "0"]) == 0
    written = json.loads((tmp_path / ".codex" / "hooks.json").read_text())
    assert written["hooks"]["PreToolUse"][0]["hooks"][0]["command"].endswith("hook codex --usd 5")
    assert main(["guard", "install", "--agent", "codex", "--scope", "local", "--yes"]) == 1
    assert "no local scope" in capsys.readouterr().out
