"""Made-up Codex session rollouts, written the way Codex writes them, for the tests (and nothing else).

Nothing here comes from a real machine, and nothing under ~/.codex was read to write it. The shape is what Codex's own
documentation says about where sessions are kept (`$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl`, a hook's
`transcript_path`, the subagent hooks' `agent_transcript_path`) and what open-source readers of these files have written
down (ccusage's notes, rust/adapters/codex/src/README.md): one JSON object per line, `{"timestamp", "type", "payload"}`;
`session_meta` first, with `forked_from_id` or `source.subagent.thread_spawn.parent_thread_id` on a fork or a spawned
subagent; `turn_context` naming the model; `response_item`s (messages, function calls and their outputs);
`event_msg`s, among them `user_message`, `token_count` (`info.total_token_usage` cumulative, `info.last_token_usage` the
request's own, `rate_limits` beside it, `info` null when only the limits changed) and `thread_settings_applied`; a
`token_count` repeated with the same figures; and a fork or a subagent replaying its parent's history, usage included.

The secrets in it are invented and assembled at run time (see sample.fake_secrets), so no secret-shaped string sits in the
repository. They are there to be masked.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .sample import fake_secrets

PROJECT = "/home/dev/shop"
VERSION = "0.150.0"
MAIN = "019ab3c4-1e2f-7a8b-9c0d-1e2f3a4b5c6d"  # a session with a retry storm, and the subagent it started
CHILD = "019ab3c4-9d8e-7f6a-8b5c-4d3e2f1a0b9c"  # its subagent, which replays the first three of its parent's requests
GUARDED = "019ab3e1-7c6d-7e5f-8a4b-3c2d1e0f9a8b"  # a session agent-tracer's guard stopped
PRICED_ELSEWHERE = "019ab3d0-5a6b-7c8d-9e0f-1a2b3c4d5e6f"  # a model with no price, and a service tier with none
DAY = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
# the shape of a request's usage, as Codex's token_count carries it: (input incl. cached, cached, output incl. reasoning, reasoning)
Usage = tuple[int, int, int, int]


def _ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


class Rollout:
    """Lines of one rollout file, with the cumulative totals a token_count carries kept as Codex keeps them."""

    def __init__(self, thread: str, at: datetime = DAY, **meta: Any):
        self.thread, self.at, self.lines = thread, at, []
        self.total = [0, 0, 0, 0]
        self.requests: list[dict[str, Any]] = []  # the token_count payloads that spent something, for a child to replay
        self.request_lines: list[int] = []  # and the line each is on
        payload = {"id": thread, "timestamp": _ts(at), "cwd": PROJECT, "originator": "codex_cli_rs", "cli_version": VERSION, "source": "cli",
                   "git": {"commit_hash": "9f8e7d6c5b4a39281706f5e4d3c2b1a098765432", "branch": "gb/cart-total", "repository_url": None}}
        payload.update(meta)
        self._add("session_meta", payload)

    def _add(self, kind: str, payload: dict[str, Any], gap_ms: int = 400) -> None:
        self.at += timedelta(milliseconds=gap_ms)
        self.lines.append({"timestamp": _ts(self.at), "type": kind, "payload": payload})

    def wait(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)

    def context(self, model: str) -> None:
        self._add("turn_context", {"turn_id": f"turn-{len(self.lines)}", "cwd": PROJECT, "approval_policy": "on-request", "model": model, "effort": "medium"})

    def tier(self, service_tier: str | None) -> None:
        self._add("event_msg", {"type": "thread_settings_applied", "thread_settings": {"service_tier": service_tier}})

    def prompt(self, text: str) -> None:
        self._add("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]})
        self._add("event_msg", {"type": "user_message", "message": text, "kind": "plain"})

    def environment(self) -> None:
        """What Codex injects as a user-role message (the project's instructions): it is not a prompt."""
        self._add("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>\n  <cwd>/home/dev/shop</cwd>\n</environment_context>"}]})

    def reasoning(self) -> None:
        self._add("response_item", {"type": "reasoning", "summary": [], "encrypted_content": "gAAAA-not-readable"})

    def say(self, text: str) -> None:
        self._add("response_item", {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})

    def shell(self, call_id: str, command: str) -> None:
        self._add("response_item", {"type": "function_call", "name": "shell", "call_id": call_id,
                                    "arguments": json.dumps({"command": ["bash", "-lc", command], "workdir": PROJECT})})

    def exec_command(self, call_id: str, cmd: str) -> None:
        self._add("response_item", {"type": "function_call", "name": "exec_command", "call_id": call_id, "arguments": json.dumps({"cmd": cmd, "yield_time_ms": 1000})})

    def patch(self, call_id: str, text: str) -> None:
        self._add("response_item", {"type": "custom_tool_call", "name": "apply_patch", "call_id": call_id, "status": "completed", "input": text})

    def call(self, call_id: str, name: str, arguments: dict[str, Any]) -> None:
        self._add("response_item", {"type": "function_call", "name": name, "call_id": call_id, "arguments": json.dumps(arguments)})

    def output(self, call_id: str, text: str, exit_code: int | None = 0, *, as_text: bool = False, kind: str = "function_call_output") -> None:
        """A tool's result: as the JSON Codex wraps a shell result in (`output` and `metadata.exit_code`), or as plain text."""
        if as_text:
            body = f"Exit code: {exit_code}\nWall time: {0.1 + len(text) / 1000:.1f} seconds\nOutput:\n{text}"
        elif exit_code is None:
            body = text
        else:
            body = json.dumps({"output": text, "metadata": {"exit_code": exit_code, "duration_seconds": round(0.2 + len(text) / 900, 1)}})
        self._add("response_item", {"type": kind, "call_id": call_id, "output": body})

    def tokens(self, usage: Usage, *, limits: tuple[float, float] | None = None, window_start: int = 1796032800) -> dict[str, Any]:
        """The token_count for a request: its own usage, the running total, and (optionally) the used percent of the 5-hour and
        weekly windows."""
        inp, cached, out, reasoning = usage
        self.total = [a + b for a, b in zip(self.total, usage)]
        payload = self._count(usage, self.total, limits, window_start)
        self.requests.append(payload)
        self._add("event_msg", payload)
        self.request_lines.append(len(self.lines) - 1)
        return payload

    @staticmethod
    def _count(usage: Usage, total: list[int], limits: tuple[float, float] | None, window_start: int) -> dict[str, Any]:
        def shape(u: Any) -> dict[str, int]:
            return {"input_tokens": u[0], "cached_input_tokens": u[1], "output_tokens": u[2], "reasoning_output_tokens": u[3], "total_tokens": u[0] + u[2]}

        payload: dict[str, Any] = {"type": "token_count", "info": {"total_token_usage": shape(total), "last_token_usage": shape(usage), "model_context_window": 272000}}
        if limits:
            payload["rate_limits"] = {"primary": {"used_percent": limits[0], "window_minutes": 300, "resets_at": window_start + 5 * 3600},
                                      "secondary": {"used_percent": limits[1], "window_minutes": 10080, "resets_at": window_start + 4 * 86400},
                                      "credits": None, "plan_type": "pro"}
        return payload

    def again(self) -> None:
        """Codex writes a token_count again when only the rate limits changed: the same figures, nothing new spent."""
        self._add("event_msg", json.loads(json.dumps(self.requests[-1])))

    def limits_only(self, primary: float, secondary: float) -> None:
        payload = {"type": "token_count", "info": None, "rate_limits": self._count((0, 0, 0, 0), [0, 0, 0, 0], (primary, secondary), 1796032800)["rate_limits"]}
        self._add("event_msg", payload)

    def replay(self, parent: Rollout, requests: int) -> None:
        """A fork's or a subagent's copy of its parent's history: the parent's lines up to and with its `requests`-th request,
        with their own times, and the parent's running total carried on."""
        upto = parent.request_lines[requests - 1]
        for line in parent.lines[1 : upto + 1]:
            self.lines.append(json.loads(json.dumps(line)))
        self.requests = json.loads(json.dumps(parent.requests[:requests]))
        self.request_lines = list(parent.request_lines[:requests])
        self.total = [sum(r["info"]["last_token_usage"][k] for r in self.requests)
                      for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")]

    def write(self, root: Path, *, bad_line: bool = False) -> Path:
        stamp = self.lines[0]["payload"]["timestamp"][:19].replace(":", "-")
        path = root / DAYS / f"rollout-{stamp}-{self.thread}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in self.lines)
        if bad_line:
            body += '{"timestamp": "2026-11-30T10:59:59.000Z", "type": "event_msg", "payl'  # a write cut short
        path.write_text(body, encoding="utf-8")
        return path


DAYS = Path("2026/11/30")


def main_session() -> Rollout:
    """A session that runs a failing test three times, starts a subagent, patches the code, and finishes."""
    s = fake_secrets()
    r = Rollout(MAIN)
    r.limits_only(10.0, 31.0)  # the limits arrive before any request
    r.environment()
    r.context("gpt-5.4")
    r.tier("default")
    r.prompt(f"the cart total test fails. the database is postgres://shop:{s['password']}@db.internal/shop")
    r.reasoning()
    r.shell("call_1", "npm test")
    r.tokens((12000, 0, 300, 120), limits=(11.0, 31.2))
    r.again()
    r.output("call_1", "FAIL tests/cart.test.ts\n  expected 42 received 40", 1)
    r.shell("call_2", "npm test")
    r.tokens((12600, 12000, 180, 40), limits=(11.4, 31.3))
    r.output("call_2", "FAIL tests/cart.test.ts\n  expected 42 received 40", 1)
    r.call("call_3", "spawn_agent", {"message": "look at src/cart and report what computes the total", "agent_type": "explorer"})
    r.tokens((13000, 12600, 150, 30), limits=(11.7, 31.4))
    r.output("call_3", json.dumps({"agent_id": CHILD, "nickname": "Locke"}), None, kind="function_call_output")
    return r


def finish_main(r: Rollout, child: Rollout | None = None) -> Rollout:
    """The rest of the main session (after the subagent was started)."""
    s = fake_secrets()
    r.wait(120)
    r.shell("call_4", "npm test")
    r.tokens((13300, 13000, 140, 20), limits=(12.2, 31.6))
    r.output("call_4", f"FAIL tests/cart.test.ts\nGITHUB_TOKEN={s['github']}\n  expected 42 received 40", 1, as_text=True)
    r.patch("call_5", "*** Begin Patch\n*** Update File: src/cart/total.ts\n@@\n-  return sum - discount;\n+  return sum - discount + shipping;\n*** End Patch")
    r.tokens((13400, 13300, 420, 200), limits=(12.6, 31.8))
    r.output("call_5", "Success. Updated the following files:\nM src/cart/total.ts", None, kind="custom_tool_call_output")
    r.shell("call_6", "npm test")
    r.tokens((13900, 13400, 260, 60), limits=(13.0, 31.9))
    r.output("call_6", "PASS tests/cart.test.ts", 0, as_text=True)
    r.say("Fixed: the cart total left out shipping. The cart tests pass.")
    r.tokens((14200, 13900, 210, 0), limits=(13.4, 32.0))
    return r


def child_session(parent: Rollout) -> Rollout:
    """The subagent: a copy of its parent's history up to the request that started it, then its own two requests."""
    r = Rollout(CHILD, at=parent.at + timedelta(seconds=1), forked_from_id=MAIN,
                source={"subagent": {"thread_spawn": {"parent_thread_id": MAIN, "depth": 1}}})
    r.replay(parent, 3)
    r.wait(5)
    r.context("gpt-5.4-mini")
    r.prompt("look at src/cart and report what computes the total")
    r.shell("call_c1", "ls src/cart")
    r.tokens((3000, 0, 200, 50))
    r.output("call_c1", "total.ts\ncart.ts", 0)
    r.say("src/cart/total.ts computes the total.")
    r.tokens((3400, 3000, 120, 0))
    return r


def unpriced_session() -> Rollout:
    """A model that is not in the price table, then a service tier that is not either."""
    r = Rollout(PRICED_ELSEWHERE, at=DAY + timedelta(hours=2))
    r.context("gpt-5.3-codex")
    r.prompt("rename the helper")
    r.exec_command("call_u1", "git grep -n helper")
    r.tokens((5000, 0, 100, 10))
    r.output("call_u1", "src/a.ts:1:helper", 0)
    r.context("gpt-5.4")
    r.tier("priority")
    r.say("Renamed.")
    r.tokens((6000, 5000, 80, 0))
    return r


def guarded_session() -> Rollout:
    """The same failing command four times, refused once by the guard's hook and, asked for again, the session stopped: the
    guard's refusals are the text of the tool's result, with the marker the importer looks for."""
    r = Rollout(GUARDED, at=DAY + timedelta(hours=4))
    r.context("gpt-5.4")
    r.prompt("make the build pass")
    for i in range(1, 5):
        r.shell(f"call_g{i}", "npm run build")
        r.tokens((9000 + 100 * i, 8000 + 100 * i if i > 1 else 0, 100, 10))
        r.output(f"call_g{i}", "error TS2322: Type 'string' is not assignable to type 'number'", 2)
    r.shell("call_g5", "npm run build")
    r.tokens((9500, 8500, 90, 0))
    r.output("call_g5", "[agent-tracer guard: block repeated_calls Bash x4] This exact Bash call has run 4 times in a row with the same result. "
             "agent-tracer's guard refused it this once; try something different. Asking for it again stops the session.", None)
    r.shell("call_g6", "npm run build")
    r.tokens((9600, 9500, 60, 0))
    r.output("call_g6", "[agent-tracer guard: stop repeated_calls Bash x4] The same Bash call kept getting the same result, was refused once, and was "
             f"asked for again, so agent-tracer's guard stopped this session. Start a new one, or: agent-tracer guard reset {GUARDED}", None)
    return r


def write(root: Path, *, bad_line: bool = False) -> dict[str, Path]:
    """The made-up sessions under `root` (a CODEX_HOME's `sessions` folder), by name."""
    main = main_session()
    child = child_session(main)
    finish_main(main)
    return {"main": main.write(root, bad_line=bad_line), "child": child.write(root), "unpriced": unpriced_session().write(root)}
