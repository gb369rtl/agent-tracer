"""Made-up Claude Code session transcripts, written the way Claude Code writes them, for the tests and the site's sample.

Nothing here comes from a real machine. The shape follows what Claude Code documents (hook inputs name
`transcript_path` and, for a subagent, `agent_transcript_path` in `<session>/subagents/agent-<id>.jsonl`; the Agent
tool's result carries `agentId`, and its `totalTokens` and `usage` cover the subagent's final request only) and what
open-source readers of these files have observed (ccusage's notes): one line per content block of a response, each
repeating the response's `message.id`, `requestId` and usage; a resumed session copying earlier responses with the same
ids; a subagent file replaying a parent response under a new request id; `<synthetic>` error lines with no usage;
`usage.cache_creation` split by lifetime; `usage.speed` "fast".

The secrets in it are invented and are assembled here at run time, so no secret-shaped string sits in the repository
(GitHub's push protection would rightly refuse one). They are there to be masked.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = "/home/dev/shop"
PROJECT_DIR = "-home-dev-shop"  # Claude Code names a project's folder after its path, "/" (and ".") written as "-"
VERSION = "2.1.330"
SESSION_A = "5f2c1e9a-3b7d-4c8e-9a1f-0d2b6e4c8a17"
SESSION_B = "9c4b7a12-6e3f-4d21-8b5a-2f7e9c1d3a64"
SESSION_C = "e1d8f4b2-7a5c-4e93-b6d0-3c9a2f8e1b75"
SESSION_D = "b7e3a9d1-2c4f-4b8a-9e6d-5f1a3c7b9d20"
SESSION_E = "c2f8d6a4-9b1e-4c7d-8a3f-6e2b4d9c1a58"
FANOUT = [f"f{i}e2b4d9c1a58{i:02d}" for i in range(7)]
AGENT = "a3f9c2e1b7d04a68"
DAY = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def fake_secrets() -> dict[str, str]:
    """Invented secrets of the shapes a transcript leaks, built from pieces."""
    x = "EXAMPLE0" * 6
    return {
        "anthropic": "sk-" + "ant-api03-" + x[:40],
        "stripe": "sk" + "_live_" + x[:28],
        "github": "gh" + "p_" + x[:36],
        "aws": "AKIA" + "IOSFODNN7" + "EXAMPLE",
        "password": "hunter2" + "-correct-horse-42",
        "key_block": "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAAB\n-----END OPENSSH " + "PRIVATE KEY-----",
    }


def _ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


class _Writer:
    """Lines of one transcript file, with the fields Claude Code puts on every line."""

    def __init__(self, session: str, branch: str, sidechain: bool = False, agent_id: str = ""):
        self.session, self.branch, self.sidechain, self.agent_id = session, branch, sidechain, agent_id
        self.lines: list[dict[str, Any]] = []
        self.last_uuid: str | None = None
        self.n = 0

    def _uuid(self) -> str:
        self.n += 1
        h = hashlib.sha256(f"{self.session}:{self.agent_id}:{self.n}".encode()).hexdigest()[:32]
        h = h[:12] + "4" + h[13:16] + "8" + h[17:]  # a version 4 uuid's fixed digits
        return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"

    def _base(self, kind: str, at: datetime, parent: str | None = "same") -> dict[str, Any]:
        uuid = self._uuid()
        line = {"parentUuid": self.last_uuid if parent == "same" else parent, "isSidechain": self.sidechain, "userType": "external",
                "cwd": PROJECT, "sessionId": self.session, "version": VERSION, "gitBranch": self.branch}
        if self.agent_id:
            line["agentId"] = self.agent_id
        line.update({"type": kind, "uuid": uuid, "timestamp": _ts(at)})
        self.last_uuid = uuid
        return line

    def prompt(self, at: datetime, text: str, **extra: Any) -> str:
        line = self._base("user", at)
        line["message"] = {"role": "user", "content": text}
        line.update(extra)
        self.lines.append(line)
        return line["uuid"]

    def response(self, at: datetime, msg: str, req: str, model: str, usage: dict[str, Any], blocks: list[dict[str, Any]],
                 stop: str | None = "tool_use", gap_ms: int = 350) -> None:
        """One response, written as Claude Code writes it: a line per content block, each with the same id and usage."""
        for i, block in enumerate(blocks):
            line = self._base("assistant", at + timedelta(milliseconds=gap_ms * i))
            line["message"] = {"id": msg, "type": "message", "role": "assistant", "model": model, "content": [block],
                               "stop_reason": stop if i == len(blocks) - 1 else None, "stop_sequence": None, "usage": usage}
            line["requestId"] = req
            self.lines.append(line)

    def result(self, at: datetime, tool_id: str, content: Any, is_error: bool = False, tool_use_result: Any = None) -> None:
        line = self._base("user", at)
        line["message"] = {"role": "user", "content": [{"tool_use_id": tool_id, "type": "tool_result", "content": content, "is_error": is_error}]}
        if tool_use_result is not None:
            line["toolUseResult"] = tool_use_result
        self.lines.append(line)

    def raw(self, line: dict[str, Any]) -> None:
        self.lines.append(line)

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in self.lines), encoding="utf-8")
        return path


def _usage(inp: int, write_5m: int = 0, write_1h: int = 0, read: int = 0, out: int = 0, *, split: bool = True, speed: str | None = None) -> dict[str, Any]:
    u: dict[str, Any] = {"input_tokens": inp, "cache_creation_input_tokens": write_5m + write_1h, "cache_read_input_tokens": read}
    if split:
        u["cache_creation"] = {"ephemeral_5m_input_tokens": write_5m, "ephemeral_1h_input_tokens": write_1h}
    u["output_tokens"] = out
    u["service_tier"] = "standard"
    if speed:
        u["speed"] = speed
    return u


def _tool(tool_id: str, name: str, **args: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": args}


def _text(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _thinking() -> dict[str, Any]:
    return {"type": "thinking", "thinking": "", "signature": "EqoBCkYIBhgCKkDsample"}


OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"
FAILING = ("ERROR in src/cart/total.ts:14:3\n  TS2322: Type 'string' is not assignable to type 'number'.\n"
           "Found 1 error. Watching for file changes.\nnpm ERR! code 2")


def session_a(root: Path) -> list[Path]:
    """A fix with a subagent: thinking, text and a tool call in one response; an .env read with secrets in it; the Agent
    tool and its subagent's own transcript; a <synthetic> error line; a second prompt after the cache has gone cold."""
    s = fake_secrets()
    w = _Writer(SESSION_A, "fix/cart-total")
    t = DAY
    w.raw({"type": "summary", "summary": "Fix cart total rounding", "leafUuid": "00000000-0000-4000-8000-000000000000"})
    w.prompt(t, f"The cart total test fails on rounding. Fix it. The price API key is {s['anthropic']}, do not commit it.")
    w.response(t + timedelta(seconds=4.21), "msg_01A1shop", "req_011A1shop", OPUS, _usage(4, write_1h=15210, out=412),
               [_thinking(), _text("I'll run the failing test first."), _tool("toolu_01A1", "Bash", command="cat .env && npm test -- cart", description="Show env and run the cart tests")])
    w.result(t + timedelta(seconds=6.88), "toolu_01A1",
             f"STRIPE_SECRET_KEY={s['stripe']}\nDATABASE_URL=postgres://shop:{s['password']}@db.internal:5432/shop\nGITHUB_TOKEN={s['github']}\n"
             f"AWS_ACCESS_KEY_ID={s['aws']}\n{s['key_block']}\n\nFAIL tests/cart.test.ts\n  expected 10.3 to equal 10.30",
             tool_use_result={"stdout": "(as above)", "stderr": "", "interrupted": False, "isImage": False})
    w.response(t + timedelta(seconds=11.3), "msg_01B1shop", "req_011B1shop", OPUS, _usage(6, write_1h=2150, read=15210, out=96),
               [_tool("toolu_01B1", "Read", file_path=f"{PROJECT}/src/cart/total.ts")])
    w.result(t + timedelta(seconds=11.42), "toolu_01B1", "export function cartTotal(items: Item[]): number {\n  return items.reduce((s, i) => s + i.price * i.qty, 0);\n}\n")
    w.response(t + timedelta(seconds=15.99), "msg_01C1shop", "req_011C1shop", OPUS, _usage(6, write_1h=1820, read=17360, out=210),
               [_tool("toolu_01C1", "Agent", description="Find cartTotal callers", prompt="Find every caller of cartTotal and how it formats money.", subagent_type="Explore")])
    w.result(t + timedelta(seconds=41.5), "toolu_01C1", [{"type": "text", "text": "Two callers: checkout.ts and api/orders.ts; both format with toFixed(2)."}],
             tool_use_result={"status": "completed", "agentId": AGENT, "content": [{"type": "text", "text": "Two callers..."}],
                              "resolvedModel": HAIKU, "totalTokens": 21544, "totalDurationMs": 25310, "totalToolUseCount": 3,
                              "usage": {"input_tokens": 5, "output_tokens": 239, "cache_creation_input_tokens": 1200, "cache_read_input_tokens": 20100}})
    w.response(t + timedelta(seconds=47.1), "msg_01D1shop", "req_011D1shop", OPUS, _usage(6, write_1h=900, read=19180, out=330),
               [_tool("toolu_01D1", "Edit", file_path=f"{PROJECT}/src/cart/total.ts", old_string="return items.reduce(", new_string="return round2(items.reduce(")])
    w.result(t + timedelta(seconds=47.3), "toolu_01D1", "The file has been updated.")
    w.response(t + timedelta(seconds=52.7), "msg_01E1shop", "req_011E1shop", OPUS, _usage(6, write_1h=640, read=20080, out=88),
               [_tool("toolu_01E1", "Bash", command="npm test -- cart", description="Run the cart tests")])
    w.result(t + timedelta(seconds=56.1), "toolu_01E1", "PASS tests/cart.test.ts\n  3 passed")
    w.response(t + timedelta(seconds=60.4), "msg_01F1shop", "req_011F1shop", OPUS, _usage(4, write_1h=410, read=20720, out=150),
               [_text("Fixed: cartTotal now rounds to cents, and the cart tests pass.")], stop="end_turn")
    t2 = DAY + timedelta(minutes=75)  # more than an hour later: the cached prefix has expired
    w.prompt(t2, "Thanks. Also add a line to CHANGELOG.md.")
    synthetic = w._base("assistant", t2 + timedelta(seconds=2))
    synthetic.update({"message": {"id": "c0ffee00-0000-4000-8000-000000000001", "type": "message", "role": "assistant", "model": "<synthetic>",
                                  "content": [_text("API Error: 529 Overloaded")], "stop_reason": "stop_sequence", "stop_sequence": "",
                                  "usage": _usage(0, out=0)},
                      "isApiErrorMessage": True})
    w.raw(synthetic)
    w.response(t2 + timedelta(seconds=9.2), "msg_01G1shop", "req_011G1shop", OPUS, _usage(8, write_1h=21540, out=120),
               [_tool("toolu_01G1", "Edit", file_path=f"{PROJECT}/CHANGELOG.md", old_string="## Unreleased\n", new_string="## Unreleased\n- Cart totals round to cents.\n")])
    w.result(t2 + timedelta(seconds=9.4), "toolu_01G1", "The file has been updated.")
    w.response(t2 + timedelta(seconds=13.8), "msg_01H1shop", "req_011H1shop", OPUS, _usage(4, write_1h=380, read=21540, out=40),
               [_text("Added it.")], stop="end_turn")
    main = w.write(root / PROJECT_DIR / f"{SESSION_A}.jsonl")

    sub = _Writer(SESSION_A, "fix/cart-total", sidechain=True, agent_id=AGENT)
    st = DAY + timedelta(seconds=16.02)
    sub.prompt(st, "Find every caller of cartTotal and how it formats money.")
    # the parent's first response, replayed into the subagent's file under a new request id: counted once, in the parent
    sub.response(st + timedelta(milliseconds=5), "msg_01A1shop", "req_011Zshop", OPUS, _usage(4, write_1h=15210, out=412), [_text("I'll run the failing test first.")])
    sub.response(st + timedelta(seconds=3.4), "msg_01S1shop", "req_011S1shop", HAIKU, _usage(3, write_5m=9800, out=88),
                 [_tool("toolu_01S1", "Grep", pattern="cartTotal", path=PROJECT, output_mode="files_with_matches")])
    sub.result(st + timedelta(seconds=3.9), "toolu_01S1", "src/checkout.ts\nsrc/api/orders.ts")
    sub.response(st + timedelta(seconds=8.7), "msg_01S2shop", "req_011S2shop", HAIKU, _usage(4, write_5m=1400, read=9800, out=70),
                 [_tool("toolu_01S2", "Read", file_path=f"{PROJECT}/src/checkout.ts")])
    sub.result(st + timedelta(seconds=8.8), "toolu_01S2", "const total = cartTotal(items).toFixed(2);")
    sub.response(st + timedelta(seconds=15.2), "msg_01S3shop", "req_011S3shop", HAIKU, _usage(4, write_5m=8900, read=11200, out=64),
                 [_tool("toolu_01S3", "Read", file_path=f"{PROJECT}/src/api/orders.ts")])
    sub.result(st + timedelta(seconds=15.3), "toolu_01S3", "res.json({ total: cartTotal(order.items).toFixed(2) });")
    sub.response(st + timedelta(seconds=25.28), "msg_01S4shop", "req_011S4shop", HAIKU, _usage(5, write_5m=1200, read=20100, out=239),
                 [_text("Two callers: checkout.ts and api/orders.ts; both format with toFixed(2).")], stop="end_turn")
    child = sub.write(root / PROJECT_DIR / SESSION_A / "subagents" / f"agent-{AGENT}.jsonl")
    return [main, child]


def session_b(root: Path) -> Path:
    """A resumed session: it begins with copies of session A's first two responses (same message and request ids), then
    loops on a failing build, reads one file three times, and makes one fast-mode call."""
    a = [json.loads(line) for line in (root / PROJECT_DIR / f"{SESSION_A}.jsonl").read_text(encoding="utf-8").splitlines()]
    w = _Writer(SESSION_B, "fix/cart-types")
    for line in a[1:6]:  # the prompt and the first responses, copied into the resumed session's file
        copy = dict(line, sessionId=SESSION_B)
        w.raw(copy)
    w.last_uuid = a[5]["uuid"]
    t = DAY + timedelta(hours=5)
    w.prompt(t, "The build fails now. Fix the types.")
    t += timedelta(seconds=3)
    read_at = 0
    for i in range(5):  # the same failing command, five times in a row
        msg, tid = f"msg_01L{i}shop", f"toolu_01L{i}"
        if i in (1, 3):
            read_at += 1
            rid = f"toolu_01R{i}"
            w.response(t, f"msg_01R{i}shop", f"req_011R{i}shop", SONNET, _usage(6, write_5m=600, read=30000 + 1000 * i, out=60),
                       [_tool(rid, "Read", file_path=f"{PROJECT}/src/cart/total.ts")])
            w.result(t + timedelta(seconds=0.2), rid, "export function cartTotal(items: Item[]): number {\n  return round2(items.reduce((s, i) => s + i.price * i.qty, 0));\n}\n")
            t += timedelta(seconds=4)
        w.response(t, msg, f"req_011L{i}shop", SONNET, _usage(6, write_5m=900, read=31000 + 1500 * i, out=75),
                   [_tool(tid, "Bash", command="npm run build", description="Build")])
        w.result(t + timedelta(seconds=6), tid, FAILING, is_error=True)
        t += timedelta(seconds=11)
    w.response(t, "msg_01R9shop", "req_011R9shop", SONNET, _usage(6, write_5m=600, read=40000, out=60),
               [_tool("toolu_01R9", "Read", file_path=f"{PROJECT}/src/cart/total.ts")])
    w.result(t + timedelta(seconds=0.2), "toolu_01R9", "export function cartTotal(items: Item[]): number {\n  return round2(items.reduce((s, i) => s + i.price * i.qty, 0));\n}\n")
    t += timedelta(seconds=5)
    w.response(t, "msg_01P1shop", "req_011P1shop", OPUS, _usage(8, write_5m=2400, read=41000, out=420, speed="fast"),
               [_tool("toolu_01P1", "Edit", file_path=f"{PROJECT}/src/cart/total.ts", old_string="): number {", new_string="): Cents {")])
    w.result(t + timedelta(seconds=0.3), "toolu_01P1", "The file has been updated.")
    t += timedelta(seconds=6)
    w.response(t, "msg_01P2shop", "req_011P2shop", SONNET, _usage(6, write_5m=500, read=43400, out=120),
               [_text("Typed the total as Cents; the build passes.")], stop="end_turn")
    return w.write(root / PROJECT_DIR / f"{SESSION_B}.jsonl")


def session_c(root: Path) -> Path:
    """A short session on a model the price table does not have, with cache writes not split by lifetime."""
    w = _Writer(SESSION_C, "main")
    t = DAY + timedelta(days=-1, hours=7)
    w.prompt(t, "What does the checkout module do?")
    old = "claude-sonnet-4-5-20250929"
    w.response(t + timedelta(seconds=3), "msg_01C9shop", "req_011C9shop", old, _usage(5, write_5m=8000, out=60, split=False),
               [_tool("toolu_01C9", "Read", file_path=f"{PROJECT}/src/checkout.ts")])
    w.result(t + timedelta(seconds=3.2), "toolu_01C9", "const total = cartTotal(items).toFixed(2);")
    w.response(t + timedelta(seconds=7), "msg_01C8shop", "req_011C8shop", old, _usage(5, write_5m=300, read=8000, out=180, split=False),
               [_text("It totals the cart and formats it to two decimals.")], stop="end_turn")
    w.raw({"type": "user", "message": "not a line Claude Code writes"})
    path = w.write(root / PROJECT_DIR / f"{SESSION_C}.jsonl")
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"type": "assistant", "message": {"id": "msg_torn"\n')  # a line cut short by a crash
    return path


FLAKY = "FAIL tests/checkout.test.ts\n  checkout › applies the discount\n    expected 90 to equal 81\nTests: 1 failed, 11 passed"
DENIED = "Hook PreToolUse:Bash denied this tool call: "  # the wording around a hook's reason is Claude Code's; the guard's marker is inside it


def session_d(root: Path) -> Path:
    """A session the guard stopped: the same failing test run four times, refused once, asked for again, stopped."""
    w = _Writer(SESSION_D, "fix/flaky-checkout")
    t = DAY + timedelta(hours=2)
    w.prompt(t, "The checkout test is flaky. Make it pass.")
    t += timedelta(seconds=3)
    block = ("[agent-tracer guard: block repeated_calls Bash x4] This exact Bash call has run 4 times in a row with the same result. "
             "agent-tracer's guard refused it this once; try something different. Asking for it again stops the session.")
    stop = ("[agent-tracer guard: stop repeated_calls Bash x4] The same Bash call kept getting the same result, was refused once, and was "
            f"asked for again, so agent-tracer's guard stopped this session. Start a new one, or: agent-tracer guard reset {SESSION_D}")
    for i in range(6):
        tid = f"toolu_01D{i}"
        w.response(t, f"msg_01K{i}shop", f"req_011K{i}shop", SONNET, _usage(6, write_5m=700, read=24000 + 900 * i, out=70),
                   [_tool(tid, "Bash", command="npm test -- checkout", description="Run the checkout tests")])
        w.result(t + timedelta(seconds=5 if i < 4 else 0.1), tid, FLAKY if i < 4 else DENIED + (block if i == 4 else stop), is_error=True)
        t += timedelta(seconds=9)
    line = w._base("system", t)
    line.update({"subtype": "informational", "content": stop, "level": "warning"})
    w.raw(line)
    return w.write(root / PROJECT_DIR / f"{SESSION_D}.jsonl")


def session_e(root: Path) -> list[Path]:
    """A fan-out: seven Explore subagents started at once to look at one small question each."""
    w = _Writer(SESSION_E, "main")
    t = DAY + timedelta(hours=3)
    w.prompt(t, "Survey how each service handles retries.")
    t += timedelta(seconds=4)
    blocks = [_tool(f"toolu_01F{i}", "Agent", description=f"Retries in service {i}", prompt=f"How does service {i} retry?", subagent_type="Explore")
              for i in range(7)]
    w.response(t, "msg_01Z0shop", "req_011Z0shop", OPUS, _usage(6, write_1h=3000, read=18000, out=600), blocks, gap_ms=40)
    files = []
    for i, agent in enumerate(FANOUT):
        sub = _Writer(SESSION_E, "main", sidechain=True, agent_id=agent)
        st = t + timedelta(seconds=1 + i * 0.2)
        sub.prompt(st, f"How does service {i} retry?")
        sub.response(st + timedelta(seconds=6), f"msg_01X{i}shop", f"req_011X{i}shop", HAIKU, _usage(4, write_5m=6000 + 500 * i, out=180),
                     [_text(f"Service {i} retries three times with backoff.")], stop="end_turn")
        files.append(sub.write(root / PROJECT_DIR / SESSION_E / "subagents" / f"agent-{agent}.jsonl"))
        w.result(st + timedelta(seconds=7), f"toolu_01F{i}", [{"type": "text", "text": f"Service {i} retries three times with backoff."}],
                 tool_use_result={"status": "completed", "agentId": agent, "totalTokens": 6184 + 500 * i, "totalToolUseCount": 0})
    t += timedelta(seconds=20)
    w.response(t, "msg_01Z1shop", "req_011Z1shop", OPUS, _usage(6, write_1h=1500, read=21000, out=300),
               [_text("All seven retry three times with backoff.")], stop="end_turn")
    return [w.write(root / PROJECT_DIR / f"{SESSION_E}.jsonl"), *files]


def write(root: str | Path) -> list[Path]:
    """Write the sample sessions under `root` as Claude Code's `projects` folder holds them; return the files."""
    root = Path(root)
    files = session_a(root)
    files.append(session_b(root))
    files.append(session_c(root))
    files.append(session_d(root))
    files += session_e(root)
    return files
