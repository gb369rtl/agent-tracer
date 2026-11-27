"""Previous GenAI attribute names, written beside the current ones on request, for dashboards built on either."""

from __future__ import annotations

import json

import agent_tracer as at
from agent_tracer import defaults
from agent_tracer import semconv as sc
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries
from agent_tracer.sample.agent import run_agent
from agent_tracer.sample.runaways import healthy
from agent_tracer.tracer import Tracer

OPUS = "anthropic:claude-opus-5-5"
OLD = ("gen_ai.system", "gen_ai.usage.prompt_tokens", "gen_ai.usage.completion_tokens", "gen_ai.usage.cache_creation.input_tokens",
       "gen_ai.prompt", "gen_ai.completion")


def spans_of(**options):
    tracer = Tracer("t", capture=True, **options)
    with tracer.run("support-agent"):
        run_agent("Where is order 4471?", healthy(), model=OPUS)
    return tracer.finished_spans()


def test_off_by_default_only_the_current_names():
    names = {k for s in spans_of() for k in s.attributes}
    assert not names & set(OLD) and sc.PROVIDER in names and sc.INPUT_MESSAGES in names


def test_on_request_every_renamed_attribute_is_written_twice_with_the_same_value():
    spans = spans_of(previous_names=True)
    chat = next(s for s in spans if s.attributes.get(sc.OPERATION) == sc.OP_CHAT)
    a = chat.attributes
    for current, previous in sc.PREVIOUS.items():
        assert a[previous] == a[current], previous
    assert a["gen_ai.system"] == "anthropic" and json.loads(a["gen_ai.prompt"])[0]["role"] == "user"
    root = next(s for s in spans if s.attributes.get(sc.OPERATION) == sc.OP_INVOKE_AGENT)
    assert root.attributes["gen_ai.usage.prompt_tokens"] == root.attributes[sc.INPUT_TOKENS] > 0


def test_the_environment_turns_it_on_for_at_run_and_the_viewer_reads_the_file_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(defaults, "_tracer", None)
    monkeypatch.setenv("AGENT_TRACER_PREVIOUS_NAMES", "1")
    at.configure(runs=tmp_path, export=None)
    with at.run("support-agent"):
        run_agent("Where is order 4471?", healthy(), model=OPUS)
    defaults._tracer.shutdown()
    text = next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8")
    assert '"gen_ai.system"' in text and '"gen_ai.usage.prompt_tokens"' in text
    folder = Folder(tmp_path)
    folder.refresh()
    (run,) = summaries(folder)
    assert run.model_calls == 2 and run.input_tokens > 0  # counted once, not twice
