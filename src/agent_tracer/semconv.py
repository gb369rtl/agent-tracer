"""Every span attribute name in one place.

The OpenTelemetry GenAI conventions (github.com/open-telemetry/semantic-conventions-genai)
are still marked Development and have changed this year: for example
`gen_ai.usage.cache_creation.input_tokens` became `gen_ai.usage.cache_write.input_tokens`.
Names follow the repository's main branch as of 2026-11-20; when they move, this
module is the only place to change. Cost and budget are not part of the
conventions, so they live under this library's own `agent_tracer.*` namespace.
"""

from __future__ import annotations

SEMCONV_SOURCE = "open-telemetry/semantic-conventions-genai@main (2026-11-20, Development)"

# operations
OPERATION = "gen_ai.operation.name"
OP_CHAT = "chat"
OP_GENERATE_CONTENT = "generate_content"  # Gemini
OP_EXECUTE_TOOL = "execute_tool"
OP_INVOKE_AGENT = "invoke_agent"

# model calls
PROVIDER = "gen_ai.provider.name"
REQUEST_MODEL = "gen_ai.request.model"
REQUEST_MAX_TOKENS = "gen_ai.request.max_tokens"
REQUEST_REASONING_LEVEL = "gen_ai.request.reasoning.level"  # Anthropic maps output_config.effort here
RESPONSE_MODEL = "gen_ai.response.model"
RESPONSE_ID = "gen_ai.response.id"
FINISH_REASONS = "gen_ai.response.finish_reasons"
INPUT_MESSAGES = "gen_ai.input.messages"  # opt-in content
OUTPUT_MESSAGES = "gen_ai.output.messages"  # opt-in content
SYSTEM_INSTRUCTIONS = "gen_ai.system_instructions"  # opt-in content
TOOL_DEFINITIONS = "gen_ai.tool.definitions"  # opt-in content

# usage: input_tokens includes cached reads and writes, per the conventions
INPUT_TOKENS = "gen_ai.usage.input_tokens"
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
CACHE_READ_TOKENS = "gen_ai.usage.cache_read.input_tokens"
CACHE_WRITE_TOKENS = "gen_ai.usage.cache_write.input_tokens"
REASONING_TOKENS = "gen_ai.usage.reasoning.output_tokens"

# tools
TOOL_NAME = "gen_ai.tool.name"
TOOL_CALL_ID = "gen_ai.tool.call.id"
TOOL_TYPE = "gen_ai.tool.type"
TOOL_ARGUMENTS = "gen_ai.tool.call.arguments"  # opt-in content
TOOL_RESULT = "gen_ai.tool.call.result"  # opt-in content, success only
TOOL_EXCEPTION_EVENT = "gen_ai.execute_tool.exception"

# agent
AGENT_NAME = "gen_ai.agent.name"
ERROR_TYPE = "error.type"

# who a run is for. `enduser.id` is OpenTelemetry's general attribute for the end user
# (Development); the conventions have no customer or tenant attribute, so that one, and the
# run's tags, live in this library's namespace. All three go on every span of the run.
USER_ID = "enduser.id"
CUSTOMER_ID = "agent_tracer.customer.id"
TAGS = "agent_tracer.tags"

# The names these attributes had before the conventions renamed or removed them in 2025-2026. With
# Tracer(previous_names=True) (or AGENT_TRACER_PREVIOUS_NAMES=1) each is written under both names, so a
# dashboard or backend mapping built on either keeps working: Langfuse still maps gen_ai.prompt and
# gen_ai.completion, and instrumentations such as OpenLLMetry still emit them.
PREVIOUS = {
    PROVIDER: "gen_ai.system",  # renamed to gen_ai.provider.name
    INPUT_TOKENS: "gen_ai.usage.prompt_tokens",  # renamed to gen_ai.usage.input_tokens
    OUTPUT_TOKENS: "gen_ai.usage.completion_tokens",  # renamed to gen_ai.usage.output_tokens
    CACHE_WRITE_TOKENS: "gen_ai.usage.cache_creation.input_tokens",  # renamed to gen_ai.usage.cache_write.input_tokens
    INPUT_MESSAGES: "gen_ai.prompt",  # removed; replaced by the opt-in gen_ai.input.messages
    OUTPUT_MESSAGES: "gen_ai.completion",  # removed; replaced by the opt-in gen_ai.output.messages
}


def with_previous(attributes: dict, previous: bool) -> dict:
    """The attributes, plus each one's previous name when `previous` is set."""
    if not previous:
        return attributes
    return {**attributes, **{PREVIOUS[k]: v for k, v in attributes.items() if k in PREVIOUS}}


# well-known provider values; OpenRouter has none, so this library uses "openrouter"
PROVIDER_VALUES = {"anthropic": "anthropic", "openai": "openai", "gemini": "gcp.gemini", "openrouter": "openrouter", "scripted": "scripted"}

# this library's own namespace
RUN_ID = "agent_tracer.run.id"
RUN_AGENT = "agent_tracer.run.agent"  # on model calls too, so a run still being written can be named and drawn against its budget
COST_USD = "agent_tracer.cost.usd"
COST_KNOWN = "agent_tracer.cost.known"
COST_SOURCE = "agent_tracer.cost.source"  # price_table | provider_reported | unknown
RUN_COST_USD = "agent_tracer.run.cost.usd"
# tokens the provider's own total counts but no usage field explains: priced nowhere, so the cost may be low
UNEXPLAINED_TOKENS = "agent_tracer.usage.unexplained_tokens"
UNEXPLAINED_MAX_USD = "agent_tracer.cost.unexplained_max.usd"  # what they would cost at the output price
RUN_UNEXPLAINED_TOKENS = "agent_tracer.run.unexplained_tokens"
RUN_UNEXPLAINED_MAX_USD = "agent_tracer.run.cost.unexplained_max.usd"
RUN_STEPS = "agent_tracer.run.steps"
RUN_END_REASON = "agent_tracer.run.end_reason"
BUDGET_USD = "agent_tracer.budget.usd"  # on the run and on each model call
BUDGET_STEPS = "agent_tracer.budget.steps"  # on the run and on each model call
GUARD_LIMIT = "agent_tracer.guard.limit"
GUARD_ACTION = "agent_tracer.guard.action"
GUARD_VALUE = "agent_tracer.guard.value"
GUARD_KEY = "agent_tracer.guard.key"  # a shared limit's customer or user ("*" for everything)
GUARD_LIMIT_USD = "agent_tracer.guard.limit_usd"  # a shared limit's dollars
GUARD_PERIOD = "agent_tracer.guard.period"  # a shared limit's period: 2026-11-27, or 2026-11
RESERVED_USD = "agent_tracer.guard.reserved.usd"
RESERVED_INPUT_TOKENS = "agent_tracer.guard.reserved.input_tokens"
STATE_DIFF = "agent_tracer.state.diff"
STEP = "agent_tracer.step"
STAND_IN = "agent_tracer.stand_in"  # resource attribute: the runs were recorded with a scripted stand-in model, not a real one

# coding-agent sessions imported as runs (agent_tracer.coding)
SOURCE = "agent_tracer.source"  # resource: claude-code | codex, for a session read from a coding agent's transcript
SOURCE_VERSION = "agent_tracer.source.version"  # resource: the coding agent's version
BILLING = "agent_tracer.billing"  # resource and model calls: plan | api | local | unknown: who paid
SESSION_ID = "agent_tracer.session.id"  # resource: the coding agent's own session id
PROJECT_DIR = "agent_tracer.project.dir"  # resource: the folder the session ran in
REPO = "vcs.repository.name"  # resource, OpenTelemetry's VCS name (Development)
BRANCH = "vcs.ref.head.name"  # resource
SECRETS_MASKED = "agent_tracer.masked.secrets"  # resource: how many secrets were masked on import
CONTENT = "agent_tracer.content"  # resource: masked | none
CACHE_WRITE_1H = "agent_tracer.usage.cache_write_1h.input_tokens"  # the part of the cache writes kept for an hour
TTL_ASSUMED = "agent_tracer.cost.ttl_assumed"  # a model call whose cache writes were not split by lifetime: the one assumed
FAST = "agent_tracer.request.fast"
PROMPT_ID = "agent_tracer.prompt.id"  # model calls: the prompt (the person's message) they answer
PARENT_RUN = "agent_tracer.run.parent"  # run: the trace id of the run that started it (a subagent's parent)
DEPTH = "agent_tracer.run.depth"  # run: how many runs up its parent chain goes
CHILD_RUN = "agent_tracer.child.trace_id"  # tool call: the run it started (the Agent tool's subagent)
PROMPTS = "agent_tracer.run.prompts"  # run: the prompts in it
FINDINGS = "agent_tracer.findings"  # run: waste and loops found in it, as JSON (coding/waste.py)
WASTE_USD = "agent_tracer.waste.usd"  # run: what those cost, where priced
