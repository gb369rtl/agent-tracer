"""The Claude Code plugin and its marketplace, checked against the rules of the plugin manifest reference and the
marketplace docs (code.claude.com/docs/en/plugins-reference and /plugin-marketplaces, read 2026-12-01). `claude plugin
validate .` is the authoritative check; these hold the same rules in the test suite."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

from agent_tracer.coding.hook import EVENTS

ROOT = Path(__file__).parents[1]
PLUGIN = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
MARKET = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
HOOKS = json.loads((ROOT / "hooks" / "hooks.json").read_text())
USER_CONFIG_KEYS = {"type", "title", "description", "required", "default", "options", "multiple", "sensitive", "min", "max"}
TOP = {"$schema", "name", "displayName", "version", "description", "author", "homepage", "repository", "license", "keywords", "metadata", "icon",
       "documentationUrl", "supportUrl", "privacyPolicyUrl", "termsOfServiceUrl", "defaultEnabled", "engines", "dependencies", "network",
       "userConfig", "types", "channels", "skills", "commands", "agents", "hooks", "mcpServers", "lspServers", "outputStyles", "workflows",
       "experimental"}


def test_the_manifest():
    assert set(PLUGIN) <= TOP
    name = PLUGIN["name"]
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name)  # kebab-case
    assert not re.match(r"(claude|anthropic|anthropics|cc-plugin)-", name) and name not in ("claude", "anthropic", "claude-code")
    assert not re.search(r"(^|-)(claude|anthropic|anthropics)(-|$)", name)  # not even as a whole word (a warning)
    assert PLUGIN["version"] and PLUGIN["description"] and PLUGIN["author"]["name"]
    for key, option in PLUGIN["userConfig"].items():
        assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) and set(option) <= USER_CONFIG_KEYS
        assert {"type", "title", "description"} <= set(option) and option["type"] in ("string", "number", "boolean", "directory", "file")
    server = PLUGIN["mcpServers"]["agent-tracer"]
    assert server["command"] == "uvx" and server["args"] == ["--from", "${CLAUDE_PLUGIN_ROOT}", "--with", "mcp>=2.3.0", "agent-tracer-mcp"]


def test_the_marketplace_lists_the_plugin_from_this_repository():
    assert MARKET["name"] == "agent-tracer" and MARKET["owner"]["name"] and MARKET["plugins"]
    (entry,) = MARKET["plugins"]
    assert entry["name"] == PLUGIN["name"]  # the install id: agent-tracer@agent-tracer
    assert entry["source"] == "./" and ".." not in entry["source"]
    assert (ROOT / entry["source"] / ".claude-plugin" / "plugin.json").exists()


def test_the_hooks_run_the_guard_on_every_event_it_needs():
    assert set(HOOKS) == {"description", "hooks"}  # a hooks file wraps its events in "hooks"
    assert sorted(HOOKS["hooks"]) == sorted(EVENTS)
    for event, groups in HOOKS["hooks"].items():
        (group,) = groups
        assert ("matcher" in group) == (event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"))
        (handler,) = group["hooks"]
        assert handler["type"] == "command" and handler["timeout"] == 30
        argv = shlex.split(handler["command"])
        assert argv[:3] == ["uvx", "--from", "${CLAUDE_PLUGIN_ROOT}"] and argv[3:6] == ["agent-tracer", "hook", "claude-code"]
        assert '"${CLAUDE_PLUGIN_ROOT}"' in handler["command"]  # quoted, so a path with spaces stays one word


def test_the_skill():
    text = (ROOT / "skills" / "spend" / "SKILL.md").read_text()
    front = text.split("---")[1]
    assert re.search(r"^name: spend$", front, re.M) and re.search(r"^description: .{20,300}$", front, re.M)
    for tool in ("budget_left", "spend_by_subagent", "loop_suspects"):
        assert f"`{tool}`" in text


def test_the_plugin_options_set_the_guards_limits(monkeypatch):
    from argparse import Namespace

    from agent_tracer.coding.commands import _limits

    args = Namespace(usd=20.0, tokens=None, steps=None, repeats=4, depth=3, warn_api_key=True)
    limits = _limits(args, env={"CLAUDE_PLUGIN_OPTION_USD": "35", "CLAUDE_PLUGIN_OPTION_DEPTH": "0"})
    assert (limits.usd, limits.repeats, limits.depth) == (35.0, 4, None)
