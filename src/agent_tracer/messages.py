"""Message content in the shape the GenAI conventions define for gen_ai.input.messages and gen_ai.output.messages.

A message is {"role": ..., "parts": [...]}; a part is one of
    {"type": "text", "content": "..."}
    {"type": "tool_call", "id": "...", "name": "...", "arguments": {...}}
    {"type": "tool_call_response", "id": "...", "response": ...}
Output messages also carry "finish_reason". Tool definitions are
{"type": "function", "name", "description", "parameters"}.

Inputs can be agentllm messages, provider-style dicts (Anthropic or OpenAI), or a
plain string. Outputs can be an agentllm Response or a raw Anthropic, OpenAI or
Gemini response. Anything not recognised is kept as a text part, so nothing is lost.
"""

from __future__ import annotations

import json
from typing import Any


def _text(content: str) -> dict[str, Any]:
    return {"type": "text", "content": content}


def _block_parts(blocks: Any) -> list[dict[str, Any]]:
    if blocks is None:
        return []
    if isinstance(blocks, str):
        return [_text(blocks)]
    parts = []
    for b in blocks:
        b = b if isinstance(b, dict) else getattr(b, "model_dump", lambda: {"type": "text", "text": str(b)})()
        kind = b.get("type")
        if kind == "text":
            parts.append(_text(b.get("text", "")))
        elif kind == "tool_use":  # Anthropic
            parts.append({"type": "tool_call", "id": b.get("id"), "name": b.get("name"), "arguments": b.get("input", {})})
        elif kind == "tool_result":  # Anthropic
            content = b.get("content")
            if isinstance(content, list):
                content = " ".join(x.get("text", "") for x in content if isinstance(x, dict))
            parts.append({"type": "tool_call_response", "id": b.get("tool_use_id"), "response": content})
        elif kind in ("thinking", "redacted_thinking"):
            continue  # reasoning is counted in tokens; its text is not message content
        else:
            parts.append(_text(json.dumps(b, default=str)))
    return parts


def _one(message: Any) -> dict[str, Any]:
    from .llm.datatypes import AssistantMessage, ToolResultsMessage, UserMessage

    if isinstance(message, UserMessage):
        return {"role": "user", "parts": [_text(message.text)]}
    if isinstance(message, AssistantMessage):
        parts = [_text(message.text)] if message.text else []
        parts += [{"type": "tool_call", "id": c.id, "name": c.name, "arguments": c.arguments} for c in message.tool_calls]
        return {"role": "assistant", "parts": parts}
    if isinstance(message, ToolResultsMessage):
        return {"role": "tool", "parts": [{"type": "tool_call_response", "id": r.call_id, "response": r.content} for r in message.results]}
    if isinstance(message, str):
        return {"role": "user", "parts": [_text(message)]}
    if isinstance(message, dict):
        role = message.get("role", "user")
        parts = _block_parts(message.get("content"))
        for call in message.get("tool_calls") or []:  # OpenAI assistant message
            fn = call.get("function", {})
            args = fn.get("arguments")
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except json.JSONDecodeError:
                pass
            parts.append({"type": "tool_call", "id": call.get("id"), "name": fn.get("name"), "arguments": args})
        if role == "tool":  # OpenAI tool result
            return {"role": "tool", "parts": [{"type": "tool_call_response", "id": message.get("tool_call_id"), "response": message.get("content")}]}
        return {"role": role, "parts": parts}
    return {"role": "user", "parts": [_text(str(message))]}


def input_messages(messages: Any) -> list[dict[str, Any]]:
    if messages is None:
        return []
    if isinstance(messages, (str, dict)) or not hasattr(messages, "__iter__"):
        messages = [messages]
    return [_one(m) for m in messages]


def output_messages(result: Any, finish_reason: str | None = None) -> list[dict[str, Any]]:
    if hasattr(result, "message") and hasattr(result, "usage") and hasattr(result, "provider"):  # agentllm Response
        message = _one(result.message)
    elif hasattr(result, "content") and hasattr(result, "stop_reason"):  # Anthropic Message
        message = {"role": "assistant", "parts": _block_parts(result.content)}
    elif getattr(result, "choices", None):  # OpenAI / OpenRouter
        m = result.choices[0].message
        message = _one(m.model_dump(exclude_none=True) if hasattr(m, "model_dump") else m)
        message["role"] = "assistant"
    elif getattr(result, "candidates", None):  # Gemini
        parts = []
        for p in result.candidates[0].content.parts or []:
            if getattr(p, "text", None) and not getattr(p, "thought", False):
                parts.append(_text(p.text))
            elif getattr(p, "function_call", None):
                fc = p.function_call
                parts.append({"type": "tool_call", "id": getattr(fc, "id", None), "name": fc.name, "arguments": dict(fc.args or {})})
        message = {"role": "assistant", "parts": parts}
    elif isinstance(result, str):
        message = {"role": "assistant", "parts": [_text(result)]}
    else:
        message = {"role": "assistant", "parts": [_text(str(getattr(result, "text", result)))]}
    if finish_reason:
        message["finish_reason"] = str(finish_reason)
    return [message]


def tool_definitions(tools: Any) -> list[dict[str, Any]]:
    out = []
    for t in tools or []:
        if hasattr(t, "input_schema") and hasattr(t, "name"):  # agentllm ToolSpec
            out.append({"type": "function", "name": t.name, "description": t.description, "parameters": t.input_schema})
        elif isinstance(t, dict) and "function" in t:  # OpenAI
            fn = t["function"]
            out.append({"type": "function", "name": fn.get("name"), "description": fn.get("description"), "parameters": fn.get("parameters")})
        elif isinstance(t, dict):  # Anthropic
            out.append({"type": "function", "name": t.get("name"), "description": t.get("description"), "parameters": t.get("input_schema")})
    return out
