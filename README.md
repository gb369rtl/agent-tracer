# Agent Tracer

OpenTelemetry spans for every model call and tool call, with cost on each one, and a guard inside the running agent that stops a runaway run, or moves it to a cheaper model, before it crosses its budget.

- Two decorators and a run block. Every call becomes a span with its tokens, time, cost and (if you ask) its content and the change in the agent's state.
- The spans use the OpenTelemetry names for generative AI, so Langfuse, Jaeger, Phoenix or any OTLP backend can show them.
- A budget guard is asked before every call. It reserves the most the call could cost and refuses it if that could cross the limit, so a run's spend never passes its limit. It also catches loops, runaway steps, growing contexts and slow runs.
- Spans are written to disk as they end and sent from there, so a backend outage or a crash loses none.
- A command-line ledger and a timeline page read one run back step by step.

The design is in [DESIGN.md](DESIGN.md). Measured results are in [RESULTS.md](RESULTS.md). Departures from the design, with the reasons, are [at the end](#departures-from-the-design).

## Try it in a minute, offline

Needs [uv](https://docs.astral.sh/uv/) (it installs Python 3.15 for you). No key and no network: the demo's model is scripted, but its calls take time and report usage as a real model would, and cost comes from the real price table.

```sh
uv sync
uv run agent-tracer demo                                  # records six runs to runs/demo.jsonl
uv run agent-tracer runs runs/demo.jsonl                  # list them
uv run agent-tracer show runs/demo.jsonl --run loop       # the verdict and the ledger
uv run agent-tracer timeline runs/demo.jsonl --run spend -o runs/spend.html   # open it in a browser
```

`show` prints something like:

```
run loop · support-agent · stopped · 0.0183 / $1.00 · 6 model calls / 30 · 2.3 s · claude-opus-5-5
Stopped by the guard after model call 6: search kept getting the same result for the same arguments, was blocked once, and was called again.
4.9x the median of this agent's other 5 runs in the file.

step  kind   model/tool        in  out   ms       $      Σ$  note
   1  model  claude-opus-5-5  126   70  307  0.0019  0.0019
      tool   lookup_order                58          0.0019
   2  model  claude-opus-5-5  208   90  393  0.0026  0.0045
   2  loop   search ×3                  804  0.0062  0.0107  model calls 2–4, same arguments, same result
   5  model  claude-opus-5-5  442   90  381  0.0036  0.0143
      guard  repeated_calls               0                  block (repeated_calls: search x4)
   6  model  claude-opus-5-5  548   90  362  0.0040  0.0183
      guard  repeated_calls               0                  stop (repeated_calls: search x4)
```

The demo's runs: four ordinary ones; `loop`, which searches the same thing until the guard blocks it and then stops it; and `spend`, which pulls a long document into its context every turn until the guard moves it from Opus 5.5 to Haiku 5.5, and later stops it at its dollar limit.

## Use it in your agent

```python
from agent_tracer import export
from agent_tracer.guard import Budget, RunStopped
from agent_tracer.masking import chain, drop_keys, redact
from agent_tracer.spool import DiskSpool
from agent_tracer.tracer import Tracer, traced_model, traced_tool

tracer = Tracer(
    "support-desk",
    processor=DiskSpool("spool/", export.langfuse()),    # or export.jaeger(), export.otlp(), export.from_env()
    exporter=export.JsonLinesExporter("runs/today.jsonl"),  # a local run file for the CLI and the page
    capture=True,                                          # content is off by default
    masker=chain(drop_keys("password", "card_number"), redact),
)

@traced_model(tools=TOOLS, system=SYSTEM)                  # model is "provider:model-id"
def call_model(messages, model, max_tokens=4000):
    return client.messages.create(model=model.split(":")[1], system=SYSTEM, tools=TOOLS,
                                  messages=messages, max_tokens=max_tokens)

@traced_tool
def lookup_order(order_id: int): ...

budget = Budget(usd=2.00, steps=30, seconds=300, on_limit="downgrade", downgrade_to="anthropic:claude-haiku-5-5")
try:
    with tracer.run("support-agent", budget=budget) as run:
        answer = agent.handle(question)        # calls call_model("anthropic:claude-opus-5-5", ...) and the tools
except RunStopped as stop:
    answer = f"I stopped before finishing ({stop.limit} limit)."
```

**The model function** can return a raw response from the Anthropic, OpenAI, OpenRouter or Gemini SDK, or an agentllm `Response`: usage is read from any of them. It can be a plain function, an `async def`, or a generator for streaming (sync or async). For a stream, usage comes from the generator's return value (for example the Anthropic SDK's `stream.get_final_message()`) or from the last chunk that carries it (OpenAI with `stream_options={"include_usage": True}`); a stream that ends with no usage is an error, never a silent zero. Options: `provider=` when the model id has no `provider:` prefix; `tools=` and `system=` when they are not arguments; `count_tokens=` for an exact input count; `pricing={"batch": True}` (or `"inference_geo": "us"`, `"fast": True`, `"cache_ttl": "1h"`).

**Tools** take a `call_id=` keyword that is recorded and not passed on. Pass `loop_check=False` for a tool that is meant to be polled.

**State.** Call `run.state({...})` whenever the agent's state changes; what changed since the last model call is recorded on the next model span.

**Outside a run block** the decorators do nothing.

**Other SDKs' spans.** The tracer keeps its own TracerProvider and never registers a global one. The Anthropic SDK emits its own spans when a global provider exists; with both, every call would be shown twice and its cost counted twice. Cost is only ever written on this library's spans.

## The guard

Asked before every model call and every tool call.

| Limit | Checked | Notes |
|---|---|---|
| `usd` | before each model call | Reserves the worst case: input at the dearest class it could be billed as (a cache write costs more than plain input), plus `max_tokens` of output, with the call's pricing modifiers. Refuses the call if spent + reserved would cross the limit. A model with no price stops the run, because the limit could not be enforced. |
| `tokens` | before each model call | Tokens used so far, plus the estimated input and `max_tokens`. |
| `steps` | before each model call | Model calls made. |
| `seconds` | before each model call | Wall time. The call already running when the time runs out is allowed to finish. |
| `repeated_calls` (default 4) | before each tool call | The same tool, arguments and result this many times in a row. The result is part of the fingerprint, so polling that sees progress is not a loop, and a call that fails the same way every time is. The first time, the call is refused with `ToolBlocked` (an ordinary exception, so the agent hands it to the model like any tool error); if the model calls it again, the run stops. |

At a limit, `on_limit` decides: `stop` raises `RunStopped`; `downgrade` moves the rest of the run to `downgrade_to`, once, if that model fits (time and step limits always stop: a cheaper model does not make a run shorter); `pause` calls `ask(limit, value)`, and a yes lifts that limit for the rest of the run. `RunStopped` is a `BaseException`, like `asyncio.CancelledError`, so an agent's own `except Exception` around its tools cannot swallow it. Every guard action is a span.

The input size is estimated from what is sent, at three characters per token. That over-estimates English and code (about four is typical), but not every script: Chinese or Japanese text can approach one token per character. Pass `count_tokens=` (for example a provider's token-counting endpoint) where that matters.

## What a span carries

Names follow [semantic-conventions-genai](https://github.com/open-telemetry/semantic-conventions-genai) on 2026-11-20 (still marked Development) and all live in [`semconv.py`](src/agent_tracer/semconv.py).

| Span | Name | Attributes |
|---|---|---|
| Run | `invoke_agent {agent}` | `gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.usage.input_tokens`/`output_tokens`; `agent_tracer.run.id`, `.run.cost.usd`, `.run.steps`, `.run.end_reason`, `.budget.usd`, `.budget.steps`, `.cost.known` |
| Model call | `chat {model}` (`generate_content` for Gemini) | `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.request.max_tokens`, `gen_ai.response.model`, `gen_ai.response.id`, `gen_ai.response.finish_reasons`, `gen_ai.usage.input_tokens` (including cached reads and writes), `.output_tokens`, `.cache_read.input_tokens`, `.cache_write.input_tokens`, `.reasoning.output_tokens`; `agent_tracer.cost.usd`, `.cost.source` (`price_table`, `provider_reported` or `unknown`), `.guard.reserved.usd`, `.guard.reserved.input_tokens`, `.state.diff`, `.step`. Opt-in content: `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.definitions` |
| Tool call | `execute_tool {tool}` | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.type`, `error.type` and the `gen_ai.execute_tool.exception` event on failure. Opt-in: `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` |
| Guard action | `guard {limit}` | `agent_tracer.guard.limit`, `.guard.value`, `.guard.action` |

Content follows the conventions' message shape (`role` and typed `parts`) and the four capture modes they name: `no_content` (the default), `span_only`, `event_only` and `span_and_event`. A masker runs on every piece of content before it is attached, and on the local ledger too: `redact` (emails, secrets and tokens, bearer headers, Luhn-checked card numbers, phone numbers), `drop_keys(...)`, `sizes_only` (structure and lengths, no text), and `chain(...)`. The patterns are a safety net. `drop_keys` on fields known to be private is the dependable tool.

## Cost

[`prices.yaml`](src/agent_tracer/prices.yaml) holds dated rows per model: input, cache read, 5-minute and 1-hour cache writes, output, long-context tiers that reprice every class, provider modifiers (batch, US data residency), fast mode per model, and per-use fees for server tools. Every Anthropic row comes from Anthropic's pricing page, read on 2026-11-19. A model or token class with no price makes the cost `unknown`; it is never guessed, and a dollar budget on such a model stops the run. OpenRouter calls carry their own exact cost, which is used as is. OpenAI and Gemini rows are not in the table yet, so those calls record tokens and an unknown cost. A price change is a reviewed change to that file.

## Where spans go

- `export.langfuse()` reads `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` (default `https://cloud.langfuse.com`) and posts to `/api/public/otel/v1/traces` with Basic auth and `x-langfuse-ingestion-version: 4`. On the way out, cost is copied into `langfuse.observation.cost_details` (so Langfuse shows this ledger's figure instead of computing its own), model calls are marked as generations, and the run id becomes `langfuse.session.id`. The spans themselves stay plain OpenTelemetry.
- `export.jaeger()`, `export.phoenix()`, or `export.otlp()` (which honours `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS`). `export.from_env()` picks one from `AGENT_TRACER_EXPORT=langfuse|jaeger|phoenix|otlp|none`.
- `DiskSpool(directory, destination)` appends every span to disk as it ends, as a line of OTLP JSON, and sends from disk in the background with a checkpoint. While the backend is down it retries with no limit other than the disk; a new process on the same directory sends what an earlier one left. Delivery is at least once. Writes are flushed to the operating system on every span, which survives the process being killed; `fsync=True` also survives power loss, at a cost per span that [RESULTS.md](RESULTS.md) gives. One spool directory belongs to one process at a time.
- `HttpExporter(destination)` with the SDK's batch processor is the plain alternative. It loses spans in a crash or a long outage, as RESULTS.md shows.
- `JsonLinesExporter(path)` writes the run file: OTLP JSON Lines as the OTLP specification defines it (hex ids, integer enums).

Keys are read from environment variables only and never appear in a `repr`.

To see spans in a local Jaeger: `docker run --rm -p 16686:16686 -p 4318:4318 jaegertracing/jaeger:latest`, then use `export.jaeger()` and open http://localhost:16686.

## Reading a run back

```sh
agent-tracer runs RUNFILE                     # every run in the file
agent-tracer show RUNFILE [--run ID] [--all]  # verdict and ledger; --all expands repeated calls
agent-tracer timeline RUNFILE -o run.html     # the timeline page, one self-contained file
agent-tracer serve RUNFILE [--port 8040]      # the same page, re-reading the file every second
agent-tracer would-stop RUNFILE --usd 1.00    # which call a lower dollar limit would have refused
agent-tracer case RUNFILE --case NAME         # the command that makes the run a trajectory-gate case
```

RUNFILE is a run file, or a directory of them. The view is built only from exported spans, so it shows what a backend received. A run whose process died part-way through is still readable.

**The timeline page** ("Chart Recorder") is a strip chart on millimetre paper, with time on a true scale. Model calls are filled bars and tool calls are outlined, so shape carries the kind. A vermilion pen traces cumulative cost against the dashed limit, each model call's reservation is a shaded band, and guard actions are marked where they happened. Beside the chart is the ledger (repeated calls collapse to one row, such as `search ×3`, which expands on click). Below is a drawer with the selected step's figures, content and state diff. Keys follow Perfetto: W/S zoom, A/D pan, `,`/`.` step, F fit, Q drawer. A field asks what limit would have stopped the run sooner. Colour carries one meaning only: money against the limit.

**Turning a run into a test case.** A run recorded with `capture=True` can be imported by [trajectory-gate](../trajectory-gate) with `tg import-otel runs/today.jsonl --case NAME --cases cases/`. That was checked on 2026-11-20: the demo's healthy run became a replayable case with its input, tool call, result and answer. A masked run replays with masked values; give those fields an `ignore` or `type` rule in trajectory-gate.

## Measurements

```sh
uv run agent-tracer measure all --out results/   # overhead, runaway runs and lost spans; writes JSON
```

The numbers, the machine and the method are in [RESULTS.md](RESULTS.md). The fourth measurement, cost accuracy, needs keys. [`reconcile.py`](src/agent_tracer/reconcile.py) compares the ledger with each provider's own figures: OpenRouter exactly per call; Anthropic tokens per minute (Usage API) and dollars per day (Cost API), which needs an Admin key and a dedicated API key; OpenAI tokens per minute and dollars per day, which needs an admin key; Gemini has no independent figure, and the result says so. It is tested against the response shapes in the providers' documentation, but has not run against the live APIs yet.

## Tests

```sh
uv run pytest
```

72 tests, all offline, run in about 30 seconds. They cover the span tree and fields, usage from real Anthropic, OpenAI, OpenRouter and Gemini response objects, async calls and streams, the guard (zero overshoot, downgrade, pause, loops, growing contexts, unpriced models, healthy runs left alone), export to a stand-in OTLP backend and to Langfuse's endpoint shape, the spool through an outage, a long outage and a killed process, masking, the price model, the encoder's equality with the SDK's, the run view, the page and the CLI, and the measurement harness.

## Layout

```
src/agent_tracer/
  tracer.py      the run block and the two decorators
  guard.py       budgets, the reservation, loop detection, the three actions
  costs.py       usage from four providers; the price model     prices.yaml  the price table
  semconv.py     every attribute name                            messages.py  content in the conventions' shape
  masking.py     maskers                                         export.py    destinations, the run file, OTLP JSON
  spool.py       the write-ahead disk spool                      reconcile.py ledger against provider figures
  runview.py     one run, read back                              cli.py       the agent-tracer command
  timeline.py    the timeline page                               web/         its stylesheet and script
  demo.py        the offline demo                                sample/      the sample agent and scripted runaways
  measure/       overhead, runaways, lost spans, a stand-in OTLP receiver, the crash child
  llm/           agentllm, vendored: one client for Anthropic, OpenAI, Gemini and OpenRouter
```

## Departures from the design

1. **Attribute names follow the conventions' new home, not the frozen opentelemetry.io pages.** The conventions moved to `semantic-conventions-genai` and changed after the design was written: `gen_ai.usage.cache_creation.input_tokens` is now `cache_write`; input tokens include cached reads and writes; Gemini calls are `generate_content`, not `chat`. The run id lives in `agent_tracer.run.id`, because the conventions say `gen_ai.conversation.id` must not be filled with a made-up id. OpenRouter has no official provider value and is recorded as `openrouter`.
2. **Content attributes are JSON strings.** An unreleased change to the conventions asks for structured values, but the Python SDK's span attributes cannot hold maps. Readers (this library's view, trajectory-gate) accept both.
3. **Cost and budget have their own namespace (`agent_tracer.*`)**, because the conventions define neither. Vendor attributes (Langfuse's) are added only on the way out.
4. **"Check before the call" became a worst-case reservation.** The design said the prompt size is known before the call, but the output is not, and neither is whether input will be billed as a cache write. Reserving the worst case makes the overshoot zero. The price is that a run which would have finished just under its limit can be refused its last call; RESULTS.md measures this.
5. **Loop detection includes the result and blocks once before it stops.** The design said "the same tool with the same arguments several times in a row". Without the result, polling looks like a loop. Blocking first lets the model change course. `loop_check=False` exempts a tool that is polled by design.
6. **"Queue on disk when the backend is away" became a write-ahead spool for every span.** The SDK's batch processor keeps spans in memory, drops them past 2,048, and loses them in a crash, so queueing only after a failed send would still lose spans. Delivery is at least once.
7. **Pause is a callback** (`ask`) that the run waits on, not a suspended run that is resumed later. A suspended run needs a place to keep its state between processes, which this library does not have.
8. **The price table holds only rows with a checked source**: Anthropic's four current models. OpenAI and Gemini calls record tokens and an unknown cost until their rows are added; OpenRouter uses its reported cost. A model without a price never gets a guessed one.
9. **Writing a run out for trajectory-gate moved from "after the first version" into this one.** The run file is the OTLP JSON both projects read.
10. **Not built**: budgets per customer or per day (the design lists them for later); OpenTelemetry metrics alongside the spans; passing the remaining budget to the model through Anthropic's task budgets.
11. **Not yet checked against Langfuse itself.** Sending to Langfuse Cloud means an account and keys, which need Geetam's go-ahead. The endpoint, auth, ingestion header and cost mapping are tested against a stand-in receiver, and export to a real backend was checked with a local Jaeger (4 of 4 spans read back through its API on 2026-11-20).
12. **The live view was checked through its API, not watched.** `serve` was run against a file being written and reported the run as still open, but the moving "now" pen was not watched in a browser before the run ended.
