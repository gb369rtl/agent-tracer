"""A model on the user's own server (agentllm's local: provider, at LOCAL_LLM_BASE_URL): its calls cost nothing, the guard
lets them through a dollar limit, and the ledger and the viewer say "local model, no API cost"."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agent_tracer import semconv as sc
from agent_tracer.costs import Reply, Tokens, cost, estimate
from agent_tracer.demo import real_run
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries, view_of


class FakeServer(BaseHTTPRequestHandler):
    """An OpenAI-compatible server, as Ollama or LM Studio answer: the model list and one plain reply."""

    def log_message(self, *args):
        pass

    def _json(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        self._json({"object": "list", "data": [{"id": "qwen3:8b", "object": "model", "owned_by": "library"}]})

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._json({"id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "qwen3:8b",
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": "Order 4471 was delivered on Tuesday; you can return it until the 30th."}}],
                    "usage": {"prompt_tokens": 410, "completion_tokens": 22, "total_tokens": 432}})


@pytest.fixture
def server(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", f"http://127.0.0.1:{srv.server_address[1]}/v1")
    monkeypatch.delenv("LOCAL_LLM_API_KEY", raising=False)
    yield srv
    srv.shutdown()


def test_a_local_models_calls_cost_nothing_and_pass_a_dollar_limit():
    assert cost(Reply("local", "qwen3:8b", None, None, Tokens(5000, 400)), "qwen3:8b") == (0.0, "local")
    assert estimate(100_000, 4000, "local", "qwen3:8b") == 0.0  # the guard reserves nothing, so a dollar limit lets it through
    assert cost(Reply("openai", "qwen3:8b", None, None, Tokens(5000, 400)), "qwen3:8b") == (None, "unknown")  # elsewhere: unknown


def test_a_run_on_a_local_model_is_shown_as_local(server, tmp_path):
    path, answer = real_run(tmp_path, "local:qwen3:8b")
    assert answer.startswith("Order 4471 was delivered")
    folder = Folder(path)
    folder.refresh()
    (run,) = summaries(folder)
    assert (run.status, run.billing, run.cost) == ("completed", "local", 0.0)
    view = view_of(folder)
    assert view.verdict == "Completed in 1 model calls on a local model, no API cost."
    call = next(s for s in folder.spans.values() if s.attrs.get(sc.OPERATION) == sc.OP_CHAT)
    assert (call.attrs[sc.COST_SOURCE], call.attrs[sc.BILLING], call.attrs[sc.COST_USD]) == ("local", "local", 0.0)


def test_no_local_server_is_said_plainly(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:9/v1")  # nothing listens on the discard port
    with pytest.raises(PermissionError, match="No local model server at"):
        real_run(tmp_path, "local:qwen3:8b")


def test_the_browser_shows_a_local_run_as_python_does(server, tmp_path, monkeypatch):
    from test_live import NODE, REQUIRED, browser_side, python_side, same

    if NODE is None and not REQUIRED:
        pytest.skip("needs Node.js to run the in-browser viewer's reader")
    real_run(tmp_path, "local:qwen3:8b")
    now = max(s.end_ns for s in (lambda f: (f.refresh(), f)[1])(Folder(tmp_path)).spans.values())
    theirs = browser_side(tmp_path, now)
    assert theirs.pop("torn") == []
    same(python_side(tmp_path, now, monkeypatch), theirs)
