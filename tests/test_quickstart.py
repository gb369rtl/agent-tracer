"""The short way in: `import agent_tracer as at`, a decorator and `with at.run(...)`, and nothing else."""

from __future__ import annotations

import json

import anthropic
import pytest

import agent_tracer as at
from agent_tracer import cli, defaults
from agent_tracer import demo as demo_module
from agent_tracer import semconv as sc
from agent_tracer.llm import Turn
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries
from agent_tracer.sample.runaways import Priced


def message(text: str = "Order 4471 was delivered.", input_tokens: int = 1200, output_tokens: int = 40) -> anthropic.types.Message:
    return anthropic.types.Message.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    })


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(defaults, "_tracer", None)
    for name in ("AGENT_TRACER_RUNS", "AGENT_TRACER_EXPORT", "AGENT_TRACER_CAPTURE", "OTEL_SERVICE_NAME"):
        monkeypatch.delenv(name, raising=False)
    yield
    if defaults._tracer is not None:
        defaults._tracer.shutdown()


def _runs(folder):
    f = Folder(folder)
    f.refresh()
    return summaries(f)


def test_three_lines_write_a_run_the_viewer_lists(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TRACER_RUNS", str(tmp_path))
    sent = []

    @at.traced_model(provider="anthropic")
    def ask(messages, model="claude-opus-5-5", max_tokens=1024):  # the model is the parameter's default
        sent.append(model)
        return message()

    with at.run("support-agent", budget=at.Budget(usd=2.00)):
        ask([{"role": "user", "content": "Where is order 4471?"}])

    (runfile,) = tmp_path.glob("agent-*.jsonl")  # one run file per process, named after the service
    (run,) = _runs(tmp_path)
    assert (run.agent, run.status, run.model_calls, run.models, run.budget_usd) == ("support-agent", "completed", 1, ["claude-opus-5-5"], 2.0)
    assert run.cost == pytest.approx((1200 * 4 + 40 * 20) / 1e6) and not run.stand_in
    assert sent == ["claude-opus-5-5"]
    assert "gen_ai.input.messages" not in runfile.read_text(encoding="utf-8")  # content is off unless asked for


def test_content_is_captured_on_request_and_masked(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TRACER_CAPTURE", "1")
    at.configure(runs=tmp_path, service="desk")

    @at.traced_model(provider="anthropic")
    def ask(messages, model="claude-opus-5-5", max_tokens=1024):
        return message()

    with at.run("support-agent"):
        ask([{"role": "user", "content": "Write to jane.doe@example.com about order 4471"}])
    text = next(tmp_path.glob("desk-*.jsonl")).read_text(encoding="utf-8")
    assert sc.INPUT_MESSAGES in text and "order 4471" in text and "jane.doe@example.com" not in text


def test_a_downgrade_passes_the_model_in_the_form_the_function_takes(tmp_path):
    at.configure(runs=tmp_path)
    sent = []

    @at.traced_model(provider="anthropic")
    def ask(messages, model="claude-opus-5-5", max_tokens=4000):
        sent.append(model)
        return message(input_tokens=20_000, output_tokens=2_000)

    budget = at.Budget(usd=0.20, on_limit="downgrade", downgrade_to="anthropic:claude-haiku-5-5")
    with pytest.raises(at.RunStopped), at.run("spender", budget=budget):
        for _ in range(50):
            ask([{"role": "user", "content": "x" * 30_000}])
    assert sent[0] == "claude-opus-5-5" and "claude-haiku-5-5" in sent  # never "anthropic:claude-haiku-5-5"
    assert all(":" not in m for m in sent)


def test_without_configure_the_first_run_uses_the_environment(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OTEL_SERVICE_NAME", "billing bot")

    @at.traced_tool
    def lookup(order_id: int):
        return {"status": "shipped"}

    with at.run("billing"):
        lookup(4472)
    assert list((tmp_path / "runs").glob("billing-bot-*.jsonl"))  # ./runs by default
    assert at.default_tracer() is defaults._tracer


def test_the_real_model_demo_needs_a_key_and_is_not_marked_stand_in(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    assert cli.main(["demo", "--runs", str(tmp_path), "--model", "anthropic:claude-haiku-5-5"]) == 1
    assert "needs ANTHROPIC_API_KEY" in capsys.readouterr().err
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    script = [Turn(tool_calls=[("lookup_order", {"order_id": 4471})]), Turn("Delivered; you can return it within 30 days.")]
    monkeypatch.setattr("agent_tracer.llm.make_llm", lambda spec: Priced(script, model="claude-haiku-5-5"))
    out, answer = demo_module.real_run(tmp_path, "anthropic:claude-haiku-5-5")
    assert answer.startswith("Delivered") and out.exists()
    (run,) = _runs(out)
    assert run.status == "completed" and not run.stand_in and run.models == ["claude-haiku-5-5"]
    assert "test-key-not-used" not in out.read_text(encoding="utf-8")
    assert json.loads(out.read_text(encoding="utf-8").splitlines()[0])["resourceSpans"]
