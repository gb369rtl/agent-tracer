"""`agent-tracer guard install` and `uninstall`: the guard's hooks in a Claude Code settings file or a Codex hooks file, shown
before written.

Claude Code reads hooks from `~/.claude/settings.json` (user), `.claude/settings.json` (project, shared with the repository)
and `.claude/settings.local.json` (local, not committed). Install adds one hook per event it needs, each running
`<this Python> -m agent_tracer hook claude-code <limits>`; it shows the change as a diff and writes it only when asked to
(or with --yes), keeping the previous file beside it. Uninstall removes exactly the entries whose command runs
`agent_tracer hook claude-code` and leaves everything else as it was. Nothing else in ~/.claude is read.

Codex reads hooks from `$CODEX_HOME/hooks.json` (default ~/.codex/hooks.json; user) and a trusted project's
`.codex/hooks.json`, in the same three levels (event, matcher group, handlers); the same is done there with
`agent_tracer hook codex`, and the user must then review and trust the hooks in Codex (`/hooks`), which Codex requires of any
hook that is not managed (learn.chatgpt.com/docs/hooks, read 2026-12-01). Nothing else in ~/.codex is read.
"""

from __future__ import annotations

import difflib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import dataclasses

from . import codex_hook
from .hook import EVENTS, Limits

SCOPES = ("user", "project", "local")
AGENTS = ("claude-code", "codex")
OURS = "agent_tracer hook claude-code"
OURS_BY = {"claude-code": OURS, "codex": "agent_tracer hook codex"}
EVENTS_BY = {"claude-code": EVENTS, "codex": codex_hook.EVENTS}
STATUS = "agent_tracer statusline"
TIMEOUT = 10  # seconds: the hook reads only what was appended to the transcript since its last call


def settings_path(scope: str, cwd: Path | None = None) -> Path:
    cwd = cwd or Path.cwd()
    if scope == "user":
        config = os.environ.get("CLAUDE_CONFIG_DIR", "").split(",")[0].strip()
        return (Path(config).expanduser() if config else Path.home() / ".claude") / "settings.json"
    return cwd / ".claude" / ("settings.json" if scope == "project" else "settings.local.json")


def hooks_path(agent: str, scope: str, cwd: Path | None = None) -> Path:
    """The file the guard's hooks go in: Claude Code's settings, or Codex's hooks.json (user, or a project's .codex)."""
    if agent == "claude-code":
        return settings_path(scope, cwd)
    if scope == "local":
        raise ValueError("Codex has user hooks ($CODEX_HOME/hooks.json) and a trusted project's (.codex/hooks.json), no local scope")
    if scope == "user":
        home = os.environ.get("CODEX_HOME", "").strip()
        return (Path(home).expanduser() if home else Path.home() / ".codex") / "hooks.json"
    return (cwd or Path.cwd()) / ".codex" / "hooks.json"


def command(limits: Limits | None, python: str | None = None, agent: str = "claude-code") -> str:
    argv = [python or sys.executable, "-m", "agent_tracer", *(["hook", agent, *limits.args()] if limits else ["statusline"])]
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def ephemeral(python: str | None = None) -> bool:
    """Running from uvx's cache, which uv may clear: a hook pointing there would stop working."""
    p = (python or sys.executable).replace("\\", "/")
    return "/archive-v" in p or "/uv/cache/" in p or "/.cache/uv/" in p


def _is_ours(handler: Any, ours: str = OURS) -> bool:
    return isinstance(handler, dict) and ours in str(handler.get("command", "")).replace("agent_tracer.cli", "agent_tracer")


def without(settings: dict[str, Any], agent: str = "claude-code") -> dict[str, Any]:
    """The settings with the guard's hooks taken out (and any group or event left empty by that)."""
    out = json.loads(json.dumps(settings))
    line = out.get("statusLine")
    if isinstance(line, dict) and STATUS in str(line.get("command", "")):
        del out["statusLine"]
    hooks = out.get("hooks")
    if not isinstance(hooks, dict):
        return out
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept = []
        for g in groups:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                g = {**g, "hooks": [h for h in g["hooks"] if not _is_ours(h, OURS_BY[agent])]}
                if not g["hooks"]:
                    continue
            kept.append(g)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not hooks:
        del out["hooks"]
    return out


def with_guard(settings: dict[str, Any], limits: Limits, python: str | None = None, statusline: bool = False,
               agent: str = "claude-code") -> dict[str, Any]:
    """The settings with the guard's hooks in, replacing any it had before (so installing twice changes only the limits);
    with `statusline`, also agent-tracer's status line, unless the user has one of their own (Claude Code only). Codex's
    hooks cannot say which subagent a call came from, so a nesting depth is not part of its hooks."""
    out = without(settings, agent)
    if statusline and agent == "claude-code" and "statusLine" not in out:
        out["statusLine"] = {"type": "command", "command": command(None, python)}
    if agent == "codex":
        limits = dataclasses.replace(limits, depth=None)
    hooks = out.setdefault("hooks", {})
    handler = {"type": "command", "command": command(limits, python, agent), "timeout": TIMEOUT}
    for event in EVENTS_BY[agent]:
        group: dict[str, Any] = {"hooks": [handler]}
        if event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            group = {"matcher": "*", **group}
        hooks.setdefault(event, []).append(group)
    return out


def _text(settings: dict[str, Any] | None) -> str:
    return "" if settings is None else json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def diff(path: Path, before: dict[str, Any] | None, after: dict[str, Any]) -> str:
    return "".join(difflib.unified_diff(_text(before).splitlines(True), _text(after).splitlines(True),
                                        fromfile=f"{path} (now)" if before is not None else "/dev/null", tofile=f"{path} (after)"))


def read(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError(f"{path} is not a JSON object")
    return value


def change(path: Path, after_of: Callable[[dict[str, Any]], dict[str, Any]], *, yes: bool, ask: Callable[[str], str] = input,
           say: Callable[[str], None] = print) -> int:
    """Show the change to a settings file and make it if the user agrees. 0 written or nothing to do, 1 declined or failed."""
    try:
        before = read(path)
    except (ValueError, OSError) as exc:
        say(f"Could not read {path}: {exc}. Fix or move it first; nothing was changed.")
        return 1
    after = after_of(before or {})
    if after == (before or {}) and (before is not None or not after):
        say(f"{path}: nothing to change.")
        return 0
    say(diff(path, before, after))
    if not yes:
        if not sys.stdin.isatty() and ask is input:
            say("Not written: there is no terminal to ask. Run it again with --yes to write it.")
            return 1
        if ask(f"Write this to {path}? [y/N] ").strip().lower() not in ("y", "yes"):
            say("Not written.")
            return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    if before is not None:
        backup = path.with_name(path.name + ".agent-tracer.bak")
        backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        say(f"The previous file is kept as {backup}.")
    path.write_text(_text(after), encoding="utf-8")
    say(f"Written: {path}.")
    return 0
