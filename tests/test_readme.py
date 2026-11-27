"""The README's "Use it in your agent" block runs as written, against the Anthropic SDK with its HTTP call stubbed."""

from __future__ import annotations

import re
from pathlib import Path

import anthropic
import httpx2
import pytest

from agent_tracer import defaults
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries

README = Path(__file__).parents[1] / "README.md"


def snippet() -> str:
    text = README.read_text(encoding="utf-8")
    section = text.split("## Use it in your agent", 1)[1].split("\n## ", 1)[0]
    return re.findall(r"```python\n(.*?)```", section, re.S)[0]


def test_the_readme_block_runs_and_its_run_is_listed(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TRACER_RUNS", str(tmp_path))
    monkeypatch.setattr(defaults, "_tracer", None)
    for name in ("AGENT_TRACER_EXPORT", "AGENT_TRACER_CAPTURE", "OTEL_SERVICE_NAME"):
        monkeypatch.delenv(name, raising=False)
    sent = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": "Order 4471 was delivered on Tuesday."}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 25, "output_tokens": 12}})

    client = anthropic.Anthropic(api_key="stub", http_client=httpx2.Client(transport=httpx2.MockTransport(reply)))

    class Agent:  # the reader's agent: it calls ask() once
        def handle(self, question):
            return ns["ask"]([{"role": "user", "content": question}]).content[0].text

    ns = {"client": client, "agent": Agent(), "question": "Where is order 4471?"}
    exec(compile(snippet(), str(README), "exec"), ns)
    defaults._tracer.shutdown()

    assert ns["answer"] == "Order 4471 was delivered on Tuesday." and len(sent) == 1
    folder = Folder(tmp_path)
    folder.refresh()
    (run,) = summaries(folder)
    assert (run.agent, run.status, run.models, run.budget_usd) == ("support-agent", "completed", ["claude-opus-5-5"], 2.0)
    assert run.cost == pytest.approx((25 * 4 + 12 * 20) / 1e6)
