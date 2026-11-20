"""A small agent for the tests: a decorated model call, two decorated tools, and a loop."""

from __future__ import annotations

import json

from agent_tracer.llm import LLM, ToolResult, ToolResultsMessage, ToolSpec, UserMessage
from agent_tracer.tracer import current_run, traced_model, traced_tool

ORDERS = {4471: {"total": 180, "status": "delivered"}, 4472: {"total": 45, "status": "shipped"}}
TOOLS = [
    ToolSpec("lookup_order", "Look up an order.", {"type": "object", "properties": {"order_id": {"type": "integer"}}, "required": ["order_id"]}),
    ToolSpec("search", "Search the help centre.", {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}),
]


SYSTEM = "You are a support agent."


@traced_model(system=SYSTEM, tools=TOOLS)
def call_model(messages, model, llm: LLM, max_tokens: int = 4000):
    extra = {"model": model} if getattr(llm, "accepts_model", False) else {}  # a real agent would pick its client by model
    return llm.complete(system=SYSTEM, messages=messages, tools=TOOLS, max_tokens=max_tokens, **extra)


@traced_tool
def lookup_order(order_id: int):
    if order_id not in ORDERS:
        raise KeyError(f"order {order_id} not found")
    return {"order_id": order_id, **ORDERS[order_id]}


@traced_tool
def search(query: str):
    return {"articles": [f"How to: {query}"]}


IMPL = {"lookup_order": lookup_order, "search": search}


def run_agent(question: str, llm: LLM, model: str = "anthropic:claude-opus-5-5", max_turns: int = 50) -> str:
    messages: list = [UserMessage(question)]
    for _ in range(max_turns):
        run = current_run()
        if run is not None:
            run.state({"turns": len(messages), "last_tool": getattr(messages[-1], "results", [None])[-1].name if isinstance(messages[-1], ToolResultsMessage) else None})
        resp = call_model(messages, model, llm=llm)
        messages.append(resp.message)
        if not resp.tool_calls:
            return resp.text
        results = []
        for c in resp.tool_calls:
            try:
                out = IMPL[c.name](**c.arguments, call_id=c.id)
                results.append(ToolResult(c.id, c.name, json.dumps(out)))
            except Exception as exc:  # the tool's failure goes back to the model
                results.append(ToolResult(c.id, c.name, str(exc), True))
        messages.append(ToolResultsMessage(tuple(results)))
    return ""
