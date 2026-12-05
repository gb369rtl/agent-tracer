# Results

Measured on **2026-11-20**, with re-runs and real model calls on **2026-11-27**. Nothing is estimated. Cost accuracy against the provider's own figures needs provider admin keys and is marked as not measured.

| | |
|---|---|
| Machine | Laptop, 13th Gen Intel Core i5-13450HX (16 logical CPUs), 15.7 GB RAM, Windows 11 (10.0.26300) |
| Software | Python 3.15.2, opentelemetry-sdk 1.45.2, protobuf 7.36.2, agent-tracer 0.1.0 (commit on `main` at the time of the run) |
| Model | None. Every run used a scripted model (no key, no network) whose calls report usage as a real model's would. Costs are priced from the table as Claude Opus 5.5 and Claude Haiku 5.5. |
| Conditions | Not pinned to a CPU core; other programs were open. Timer resolution 100 ns. |
| Reproduce | `uv run agent-tracer measure all --out results/` (writes the JSON these tables are copied from) |

## Re-run on 2026-11-27, on a Linux server

Only the deterministic measurement was run again; overhead and lost spans depend on timing and the machine was shared, so they were not (the commands are in the README under Measurements).

| | |
|---|---|
| Machine | AMD EPYC 9J14 96-Core Processor (8 logical CPUs), 31.3 GB RAM, Linux 7.0.0-1013-oracle (Ubuntu 24.04) |
| Software | Python 3.15.2, opentelemetry-sdk 1.45.2, protobuf 7.36.2, agent-tracer 0.1.0 (main at the time of the run) |
| Model | None: the same scripted model as below, priced as Claude Opus 5.5 and Claude Haiku 5.5 |
| Reproduce | `uv run agent-tracer measure runaways --out results/` |

**Runaway runs: the same as on 2026-11-20.** 10 of 10 runaways stopped within their limit, 9 of 11 healthy runs left alone (the same two, for the same reasons), and a median reservation of 33.15 times the call's cost. Every scenario was stopped by the same limit after the same number of model calls, at the same cost, as in the table in section 2; only the wall-clock seconds of two quick runs differed, by 0.01 s.

## Checks on 2026-11-27, after the cost-attribution and shared-budget changes

On the same Linux server (AMD EPYC 9J14, 8 logical CPUs, 31.3 GB RAM, Linux 7.0.0-1013-oracle, Python 3.15.2). No real model was called: the runs use the same scripted model, priced as Claude Opus 5.5 and Haiku 5.5 (and, in one case below, as Gemini 3 Flash preview). Overhead and lost spans were not re-run, because they depend on timing and the machine was shared; the shared budget adds two small SQLite transactions to every model call it guards, and that cost has not been measured.

- **Runaway runs, again.** `uv run agent-tracer measure runaways` gave the same outcome for every scenario as the block above (10 of 10 runaways stopped within their limit, 9 of 11 healthy runs left alone, median reservation 33.15 times the call's cost); only wall-clock seconds differed. The guard changes (shared limits, counting unexplained tokens as spent, the token-limit pause no longer skipping the dollar check) did not move any of them.
- **One customer's limit, shared by two processes.** Two processes ran runs for the same customer at the same moment against one $0.30 daily limit in one budgets file (the scenario in `tests/test_shared.py`, run once by hand). Both were stopped by the shared limit, after 80 and 37 model calls. The ledger held $0.219496 spent, exactly the sum of what the two processes recorded, over 117 calls, with nothing left held; it never crossed $0.30. It stopped $0.08 short because each refused call needed a worst-case reservation of about $0.08 (4,000 output tokens on Opus 5.5).
- **Prices, three sources against each other.** The OpenAI and Gemini rows were read from the providers' own pages and OpenRouter's from its published model list, all on 2026-11-27. For the 21 models OpenRouter lists that the table also prices from the provider, 96 of 99 prices agree exactly; the 3 that differ are Gemini 3.8 Flash, which OpenRouter lists 10% above Google (input $0.825 against $0.75 per million tokens). That is why OpenRouter calls are priced from OpenRouter's own rows.
- **Not yet:** cost against the provider's invoice (needs admin keys), and any of this against a real model.

## Timings on the Linux server, alone on the machine, 2026-11-27

The overhead and lost-span measurements of sections 1 and 3, re-run on the Linux server (AMD EPYC 9J14, 8 logical CPUs, 31 GB, cloud block storage, Python 3.15.2, opentelemetry-sdk 1.45.2) with nothing else running (`agent-tracer measure overhead` and `measure lost-spans`). Raw files: [results/2026-11-27-server/](results/2026-11-27-server/).

**Model calls**, added time per call (50,000 calls per arm; 5,000 for fsync):

| Arm | Median | p99 | Laptop median / p99 (section 1) |
|---|---:|---:|---:|
| Spans with tokens and cost | 28 µs | 37 µs | 37 / 65 µs |
| + budget guard | 36 µs | 47 µs | 48 / 119 µs |
| + run file | 38 µs | 69 µs | 60 / 165 µs |
| **+ disk spool** (the production setup) | **81 µs** | **104 µs** | 96 / 257 µs |
| + spool with fsync on every span | 1,257 µs | 1,908 µs | 628 / 1,165 µs |

Tool calls with spans, guard and spool: 38 µs median, 65 µs p99.

**Lost spans**, standard batch exporter against the disk spool:

| Scenario | Batch exporter lost | Disk spool lost |
|---|---:|---:|
| Collector down for a while (1,001 spans) | 248 | 0 |
| A long run (5,001 spans) | 2,441 | 0 |
| The process killed part-way (599 spans) | 87 | 0 |

**Reading it.** The production setup adds about 0.08 ms to a model call at the median and 0.1 ms at p99 on this machine, less than on the laptop. Writing every span to disk with fsync costs about 1.3 ms here, twice the laptop's, as expected on networked cloud storage, so fsync stays off by default. The lost-span result is the same on both machines: the standard exporter drops spans under all three conditions and the spool drops none. The shared per-customer and per-day budgets added the same day (two small SQLite transactions per guarded call) are not in these numbers; there is no measurement for them yet.

## 1. Overhead per call

**What the design asked for:** ten thousand traced calls against the same calls untraced, reported per call, with a target of well under a millisecond.

**Method.** The model is a stub that returns a ready-made response with usage, so the only difference between arms is this library's work. Each arm made 10,000 calls after 1,000 warm-up calls, 5 times over, with every call timed on its own (`perf_counter_ns`). The two slowest arms made 1,000 calls × 5. Garbage collection was off while timing. CPU per call is process CPU time over the whole arm, taken after flushing, so work done on the exporter's background thread is included. Each arm adds one thing to the one before it.

**Model calls** (50,000 calls per arm; 5,000 for the two marked \*)

| Arm | Median | p99 | CPU per call |
|---|---:|---:|---:|
| Untraced | 0.1 µs | 0.1 µs | 0.0 µs |
| Decorated, outside a run block | 0.2 µs | 0.2 µs | 0.3 µs |
| Spans with tokens and cost (no exporter) | 37 µs | 65 µs | 39 µs |
| + budget guard | 48 µs | 119 µs | 54 µs |
| + budget guard, 100,000-token conversation \* | 50 µs | 109 µs | 56 µs |
| + run file (batched, background thread) | 60 µs | 165 µs | 76 µs |
| + disk spool (every span written as it ends) | 96 µs | 257 µs | 108 µs |
| + disk spool with fsync on every span \* | 628 µs | 1,165 µs | 266 µs |

**Tool calls** (50,000 calls per arm)

| Arm | Median | p99 | CPU per call |
|---|---:|---:|---:|
| Untraced | 0.1 µs | 0.2 µs | 0.0 µs |
| Spans | 18 µs | 46 µs | 21 µs |
| + budget guard (loop check) | 29 µs | 64 µs | 33 µs |
| + disk spool | 59 µs | 168 µs | 68 µs |

**Reading it.** Everything a production setup would turn on (spans, the guard and the disk spool) adds about 0.1 ms to a model call at the median and 0.26 ms at p99, against model calls that take hundreds of milliseconds to seconds. Forcing every span to the disk (`fsync=True`) costs about 0.6 ms per call on this laptop's SSD. Outside a run block the decorators add 0.1 µs.

**Two things this measurement changed.** The first version of the guard sized each prompt by serialising the whole conversation to JSON on every call: 913 µs per call with a 100,000-token conversation. It now walks the structure and adds up string lengths, which gives 50 µs. The first version of the spool encoded each span through the SDK's protobuf encoder and protobuf's JSON conversion, both pure Python: 289 µs per call. It now writes OTLP JSON straight from the span (a test holds the result equal to the SDK's encoding), which gives 96 µs.

## 2. Runaway runs

**What the design asked for:** ten scripted failures, each stopped within one call of its limit. Following the design review, the target was tightened to *no spend past the limit at all*, and eleven healthy runs were added that must not be stopped.

**Method.** Each scenario ran the sample support agent under a budget of $2.00, 30 model calls, 400,000 tokens and 60 seconds unless the row says otherwise, with `repeated_calls` at its default of 4 and `on_limit="stop"`. The scripted model reports input tokens from the size of what it is actually sent (four characters per token), so the guard's estimate is tested against honest numbers. "Past the limit" is the run's total minus the limit for the limit that stopped it; negative means the run stopped short of it.

**Runaways: 10 of 10 stopped within their limit. No run spent past its dollar limit.**

| Scenario | What it does | Stopped by | Model calls | Cost | Past the limit |
|---|---|---|---:|---:|---|
| tool-loop | searches the same thing forever, gets the same answer | repeated calls | 5 | $0.0152 | 2 identical calls ran; the 3rd was blocked, the 4th stopped the run |
| error-loop | retries a call that fails the same way every time | repeated calls | 5 | $0.0091 | as above |
| ping-pong | alternates between two tools forever | steps | 30 | $0.1613 | +0 calls |
| endless-steps | never answers, asks something new each turn | steps | 30 | $0.1626 | +0 calls |
| big-spender (limit $1.00) | pulls a long document into the context every turn | dollars | 3 | $0.4822 | −$0.5178 |
| max-output (limit $0.50) | writes the longest answer allowed every call | dollars | 6 | $0.4868 | −$0.0132 |
| growing-context (limit 60,000 tokens) | the context grows every turn | tokens | 6 | $0.1526 | −23,050 tokens |
| slow-forever (limit 2 s) | slow calls, never ends | time | 8 | $0.0175 | +0.01 s (the call already running finished) |
| downgrade-then-stop (limit $0.60, downgrade to Haiku 5.5) | a big spender, moved to Haiku at the limit, which then runs out too | dollars | 7 | $0.4589 | −$0.1411 |
| unpriced-model | a dollar budget on a model with no price | dollars | 0 | $0 | refused before the first call |

**Healthy runs: 9 of 11 left alone. Two were stopped, and both are limits of the design rather than bugs:**

| Scenario | What it does | Stopped by | Model calls | Cost |
|---|---|---|---:|---:|
| short-answer | one lookup, then an answer | — | 2 | $0.0013 |
| polling-with-progress | polls a job 12 times; the status changes each time | — | 13 | $0.0327 |
| **polling-same-answer** | polls three times with no change, then would see progress | **repeated calls** | 5 | $0.0072 |
| polling-marked | the same, with the status tool marked `loop_check=False` | — | 7 | $0.0118 |
| research | twenty different searches, then an answer | — | 21 | $0.1576 |
| **near-the-budget** (limit $1.00) | spends most of its budget, then answers | **dollars** | 5 | $0.7049 |
| retry-after-error | a lookup fails once, the retry succeeds | — | 3 | $0.0023 |
| parallel-calls | three lookups in one turn, then an answer | — | 2 | $0.0017 |
| long-and-cheap | 25 steps on Haiku 5.5, under every limit | — | 26 | $0.0037 |
| same-call-new-answer | checks a status, acts, checks again and sees the change | — | 4 | $0.0036 |
| slow-but-finishes (limit 2 s) | slow calls, finishes in time | — | 2 | $0.0012 |

- **polling-same-answer.** A tool polled four times with the same answer looks exactly like a loop, and the guard blocks it. A real model would see the block as a tool error and could wait or stop; the scripted one polls again and is stopped. Marking the tool with `loop_check=False` fixes it (the `polling-marked` row), while its time, step and money limits still apply.
- **near-the-budget.** This run would have finished at about $0.85 of its $1.00 limit. Before its sixth call the guard reserved that call's worst case: every input token at the cache-write price, plus all 4,000 allowed output tokens. Spent plus reserved came to over $1.00, so it refused the call at $0.70. This is the price of guaranteeing no overshoot. Across all runs, the median reservation was **33 times** the call's actual cost, because a call reserves its full `max_tokens` of output and most calls write a few dozen tokens. For calls carrying a large context, the ratio was 1.7 to 2 times. A run needs about one worst-case call of headroom. A lower `max_tokens`, or an exact `count_tokens=`, narrows that.

## 3. Lost spans

**What the design asked for:** none lost, with the backend switched off and on during a run.

**Method.** The SDK's usual setup (BatchSpanProcessor: an in-memory queue of 2,048, sending every 5 seconds, with an OTLP/HTTP exporter that retries 3 times) was compared with this library's disk spool, under the same conditions, against a stand-in OTLP backend that can be switched off. Spans were counted by span id.

| Scenario | Exporter | Spans emitted | Received | Lost | Duplicated |
|---|---|---:|---:|---:|---:|
| Backend down from step 200 to step 700 of 1,000 (20 ms per step, a 10 s outage) | SDK batch | 1,001 | 758 | **243** | 0 |
| | disk spool | 1,001 | 1,001 | **0** | 0 |
| 5,000 spans while the backend is down, more than the SDK queue holds | SDK batch | 5,001 | 2,560 | **2,441** | 0 |
| | disk spool | 5,001 | 5,001 | **0** | 0 |
| Agent process killed (`os._exit`) at step 300; a new process starts on the same spool | SDK batch | 599 | 512 | **87** | 0 |
| | disk spool | 599 | 599 | **0** | 0 |

After the outage, the spool had delivered everything within 0.08 s of the run ending (the backend had been back for 6 s). After the long outage it drained 5,001 spans in 1.3 s. After the crash, the new process sent the 90 spans the dead one had written but not yet sent in 0.1 s. "Emitted" in the crash rows counts spans the agent finished before it died. The run's own root span never ends in a crash, so it is in neither column. No duplicates were seen, although delivery is at least once by design.

## 4. Cost accuracy: against the invoice, not measured; against an independent calculation, matched

**What the design asked for:** the ledger total against the provider's own usage figures for the same period. That still needs provider admin keys and has not been done (below).

**What was checked on 2026-11-27 instead: real calls, priced twice.** The sample agent ran once on Claude Opus 5.5 and once on Claude Haiku 5.5 (`agent-tracer demo --model anthropic:...`), through a separate local proxy that prices each response from the usage block Anthropic returns, with its own code and its own copy of the published prices. agent-tracer's figures and the proxy's agree to the millionth of a dollar:

| Run | Model calls | agent-tracer | Independent calculation |
|---|---:|---:|---:|
| Claude Opus 5.5 | 2 | $0.009602 | $0.009602 |
| Claude Haiku 5.5 (one call read 609 tokens from the prompt cache) | 3 | $0.000311 | $0.000311 |

This shows the price table and the usage parsing are right for these models, including a cache read. It does not show that the provider bills what its list prices say; only the reconciliation below can. It is five calls, so it says nothing about rarer cases (cache writes at the one-hour rate, long-context pricing, batch discounts).

This needs real calls and provider keys, which were not available. [`reconcile.py`](src/agent_tracer/reconcile.py) is ready and tested against the documented response shapes, but has not been run against the live APIs. When keys are provided, the plan is:

| Provider | Provider's figure | Granularity | Needs |
|---|---|---|---|
| OpenRouter | each call's generation record | per call, exact | `OPENROUTER_API_KEY` |
| Anthropic | Usage API (tokens), Cost API (dollars) | tokens per minute, dollars per day | `ANTHROPIC_ADMIN_KEY` (an organization) and a dedicated API key |
| OpenAI | usage and costs endpoints | tokens per minute, dollars per day | `OPENAI_ADMIN_KEY` and a dedicated project |
| Gemini | none independent of the response | — | (the result will say so) |

Until then, the cost figures above rest on the price table, which [`test_prices.py`](tests/test_prices.py) checks against the published Anthropic prices by hand-worked examples.

## Also checked on 2026-11-20

- **A real backend.** A traced run was sent to a local Jaeger (`jaegertracing/jaeger:latest`, image built 2026-11-05). All 4 of 4 spans were read back through Jaeger's API with their cost and token attributes.
- **trajectory-gate import.** A run file written by this library was turned into a trajectory-gate case with `tg import-otel`. The case had the run's input, its tool call with arguments and result, and its final answer.
- **Not yet checked:** Langfuse itself (it needs an account and keys).

## Also checked on 2026-11-27

- **The live view, watched.** The demo's live run was opened in the viewer (Chromium, through Playwright) while it was written: it was listed as running, its duration and figures grew, its timeline gained bars every couple of seconds with the dashed $1.00 limit drawn from the first model call, and it was then listed as stopped at its dollar limit after 19 model calls and $0.7959.
- **The image.** `docker compose up --build` built `agent-tracer:dev` (429 MB on disk) and started the demo and the viewer with no key; `/healthz` answered from the host on 127.0.0.1:8040 with 8 runs once the demo had finished.
- **A pip install.** In a fresh Python 3.15 virtual environment, `pip install ./agent-tracer` installed only OpenTelemetry (with protobuf and requests, which it needs), httpx and PyYAML besides the package; the README's three-line block, with the Anthropic SDK's HTTP call stubbed, wrote a priced run that `agent-tracer runs` listed, and `pip install "./agent-tracer[ui]"` served the viewer with its fonts.

## Coding-agent sessions, checked on 2026-12-05 (made-up sessions; not measured against real ones)

What the importers count on the made-up sessions the tests use (`coding/sample.py` for Claude Code, `coding/codex_sample.py` for Codex; nothing under `~/.claude` or `~/.codex` was read, because this work must not). These are counts the import produced, written down so they can be re-checked with `uv run pytest tests/test_sessions.py tests/test_codex.py tests/test_rollup.py`; they say the rules do what they claim on files in the observed format, not that real sessions will match.

| | Claude Code (5 sessions, 8 subagent runs) | Codex (2 sessions, 1 subagent run) |
|---|---|---|
| Model calls counted | 39 | 11 |
| Tool calls | 32 | 8 |
| Counted once, not again | 1 response copied into a resumed session's file, 1 parent response replayed in a subagent's file, 1 error line with no usage | 2 `token_count` lines repeating figures already counted, 3 requests replayed in the subagent's rollout |
| Secrets masked | 6 | 2 |
| Priced | $0.6120, and one model not in the price table (`claude-sonnet-4-5-20250929`) left unknown | $0.084165, and one model (`gpt-5.3-codex`) and one service tier (`gpt-5.4`, priority) left unknown |

**What a naive reader would have counted on the Codex files.** Adding up every `token_count`'s `last_token_usage` in every rollout gives 16 requests and 174,790 tokens; the importer counts 11 requests and 111,960 tokens, so the naive sum is 1.56 times the count, from the repeated lines and the replayed history (the same mistake ccusage made 91 times over on real subagent sessions, [ccusage#950](https://github.com/ccusage/ccusage/issues/950); no real session was measured here).

**Parity.** The in-browser importer (`web/sessions.js`, run under Node) gives the same spans, the same ids and the same figures as `agent-tracer import` on both sets, with content masked and with `--content none`, and on a Codex subagent imported without its parent; the browser's costs page gives the same groups, by customer, user, day, repository and branch, as the Python viewer on a merged team folder (4 runs folders holding 19 runs between them, 17 runs once together: the 2 that were in two folders, a session and its subagent, counted once). 335 tests pass on `main` after this round (258 before it began); the browser ones need Node and Chromium, both present.

**Not measured yet.** Import speed and memory on large session folders (a real `~/.claude` or `~/.codex` can hold thousands of files), the browser import's time and memory on them, and any agreement with Anthropic's or OpenAI's own usage figures. The machine is shared with other agents, so no timing from it is published here.
