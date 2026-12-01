# Vendored copy of agentllm

One interface over Anthropic, OpenAI, Gemini and OpenRouter, a local or compatible OpenAI-style endpoint (`local:<model>`,
`compat:<model>`), plus a scripted model for tests. Copied from agentllm commit `244e241`. Edit it there and re-copy, so
every project stays the same. README.md is agentllm's own.

Kept here on top of that commit (agent-tracer compares a provider's total with the parts it prices, to find tokens the
usage fields do not explain): `openai_llm.py` and `gemini_llm.py` put the response's own total in `extra["total_tokens"]`,
each line marked `# agent-tracer`.
