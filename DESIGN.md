# Agent Tracer

OpenTelemetry spans for every model call and tool call, with cost on each one, and a guard that stops a runaway run or moves it to a cheaper model.

**Stack:** Python, OpenTelemetry, Langfuse, FastAPI

> This is the design this project is built from. It is the same text the portfolio shows for this project.

---

# Overview

## What it is
A small library that traces an agent and keeps it inside a budget. Every model call and every tool call becomes a span with its tokens, time and cost. A guard adds the cost up while the run is still going, and stops the run or moves it to a cheaper model when it passes its limit.

## The problem
When an agent gives a bad answer, the question is which of its fifteen steps went wrong, and logs do not say. When an agent gets stuck in a loop, the first sign is usually the bill the next morning.

## How it works, in short
Two decorators, one for model calls and one for tools, and a block that marks where a run starts and ends. Inside that block every call opens a span. The spans use the OpenTelemetry names for generative AI, so any backend that understands those can show them. A running total of cost is kept for the run. Before each model call the guard compares that total, and the number of steps, with the limits. Past a limit, it acts.

## What it covers
- One trace per run, with a span for every model call and tool call
- Tokens in and out, latency and cost on each span
- The agent's state before and after each step
- Limits on cost, tokens, steps and time, and detection of repeated calls
- Three actions at a limit: stop, switch to a cheaper model, or ask a person
- Export to any OpenTelemetry backend, with Langfuse as the first
- Masking of private fields before anything is exported
- A command-line view and a timeline page for one run

## At a glance
| | |
|---|---|
| Input | Any Python agent |
| Output | A trace per run, and a run that cannot exceed its budget |
| Stack | Python, OpenTelemetry, Langfuse, FastAPI |
| Judged by | Overhead per call, and every runaway test stopped at its limit |

## Where it stands
Designed end to end. It generalizes the tracing and the cost ledger I run for the approvals system at work.

---

# Architecture

## The parts

- Agent run
- Tracing wrapper
- Budget guard
- Model and tools
- OpenTelemetry export
- Trace backend (storage)
- Replay and timeline
- Engineer (a person)

## How they connect

- Agent run -> Tracing wrapper
- Tracing wrapper -> Model and tools  (calls)
- Tracing wrapper -> Budget guard  (cost so far)
- Budget guard -> Agent run  (stop or downgrade)
- Tracing wrapper -> OpenTelemetry export  (spans)
- OpenTelemetry export -> Trace backend
- Trace backend -> Replay and timeline
- Replay and timeline -> Engineer

Every call passes through the wrapper. Spans go out to the backend; the running cost goes to the guard, which can stop the run or move it to a cheaper model.

## What each part does
- **Tracing wrapper.** The two decorators and the run block. It opens and closes spans and keeps the run's totals.
- **Budget guard.** Holds the limits and the action to take. It is asked before every model call.
- **Exporter.** Sends spans in batches over OpenTelemetry, and queues them on disk when the backend is away.
- **Trace backend.** Langfuse to begin with. Anything that accepts OpenTelemetry works.
- **Replay and timeline.** A command-line view and a small page that show one run step by step.

## What crosses each arrow
- **Wrapper to guard.** The cost and step count so far, and the size of the call about to be made.
- **Guard to run.** Carry on, stop, or switch model.
- **Wrapper to exporter.** Finished spans, already masked.

---

# Technical

## A traced run, step by step
1. **Start.** The code enters a run block with a budget, for example two dollars, 30 steps and five minutes. A root span opens for the whole run.
2. **Model call.** The decorated model function is called. Before it runs, the guard checks the totals. Then a span opens, the call is made, and on return the span records the model name, tokens in, tokens out, the time taken and the cost.
3. **Tool call.** The decorated tool runs inside its own span, with the tool name and the call id. The arguments and the result are attached after masking.
4. **State.** If the agent exposes its state, a short record of what changed is attached to the span.
5. **Total.** The cost of the call is added to the run's total. The step counter goes up.
6. **Guard.** Before the next model call the guard looks again. It also checks whether the same tool has been called with the same arguments several times in a row.
7. **At a limit.** The guard does what the budget says: raise a stop that the agent loop turns into a final answer, swap the model for a cheaper one for the rest of the run, or pause for a person.
8. **Export.** Spans leave in batches, off the main path. If the backend cannot be reached, they queue on disk.
9. **End.** The root span closes with the totals and the reason the run ended.

## How it looks in code
```
with tracer.run("support-agent", budget=Budget(usd=2.00, steps=30, on_limit="downgrade")):
    answer = agent.handle(question)

@traced_model
def call_model(messages, model): ...

@traced_tool
def lookup_order(order_id): ...
```

## What a span carries
| Span | Fields |
|---|---|
| The run | agent name, run id, total tokens, total cost, steps, how it ended |
| A model call | operation chat, model requested, input tokens, output tokens, latency, cost |
| A tool call | operation execute_tool, tool name, call id, arguments and result after masking, latency |
| A guard action | which limit, the total that triggered it, the action taken |

The field names follow OpenTelemetry's conventions for generative AI, such as gen_ai.usage.input_tokens and gen_ai.tool.name. The parts of those conventions that cover agents are still marked as in development, so all the names live in one module that can be updated in one place.

## Where cost comes from
A versioned price table holds, per model, the price of input, output and cached tokens. Cost is tokens multiplied by price, worked out when the call returns. The table is a file in the repository, so a price change is a reviewed change.

## Decisions, and what I turned down
- **OpenTelemetry, not a private format.** Teams already run a backend for it, and the same traces can go to more than one place.
- **Cost on the span.** A slow or expensive step is visible without joining tables afterward.
- **The guard sits in the loop, not in a dashboard.** A dashboard finds a runaway run tomorrow. The guard stops it now.
- **Check before the call, not after.** The prompt size is known before a call is made, so a call that would cross the limit is never sent.
- **State before and after.** Without it, a trace shows that something happened but not what changed.
- **I turned down patching model libraries automatically.** It is convenient, and it breaks whenever a library changes. Two explicit decorators are less magic and easier to trust.

## When things go wrong
| What happens | What the library does |
|---|---|
| The backend is unreachable | Spans queue on disk and are sent later. The agent is not slowed |
| A model is missing from the price table | Records tokens, marks the cost unknown, and counts the step |
| A field holds private data | A mask runs before export. Content can be dropped entirely, keeping only sizes |
| The guard stops a run | The stop is itself a span, so the trace shows why the run ended |

## Overhead
Opening and closing a span is in-memory work. Export happens on a background thread in batches. The target is well under a millisecond added per call.

---

# Build

## Build order
| Stage | What I build | It is done when |
|---|---|---|
| 1 | The two decorators and the run block | A sample agent produces a nested trace in memory |
| 2 | The span fields and the price table | Each model span shows tokens and cost |
| 3 | Export over OpenTelemetry | The same run appears in Langfuse |
| 4 | The budget guard | A looping agent is stopped at its limit |
| 5 | Masking and the offline queue | A run with the backend switched off loses no spans |
| 6 | The command-line view and the timeline page | One run can be read step by step |
| 7 | The measurements | The table below is published |

## How it is measured
| Test | What counts as passing |
|---|---|
| Overhead | Ten thousand traced calls against the same calls untraced, reported per call |
| Runaway runs | Ten scripted failures, such as a tool loop or a context that keeps growing. Each must stop within one call of its limit |
| Cost accuracy | The ledger total against the provider's own usage figures for the same period |
| Lost spans | None, with the backend switched off and on during a run |

## After the first version
- Writing a run out in the format Trajectory Gate replays, so a production trace can become a test case
- Budgets per customer or per day, not only per run

## Reading behind this design
- [OpenTelemetry conventions for generative AI](https://opentelemetry.io/docs/specs/semconv/gen-ai/): the span and field names

---

# Product

## The problem
An engineer is asked why one run of an agent cost forty times the usual amount. The logs show a thousand lines. There is no view that says: step 9 called the same search eleven times.

## Who it is for
Engineers who run agents in production and have to answer for what a run did and what it cost.

## How someone uses it
They add two decorators and wrap the entry point in a run block with a budget. From then on every run has a timeline they can open: each step, how long it took, what it cost, and what changed. And no single run can spend more than its limit, whatever the model decides to do.

## In scope
- Tracing, with cost on every step
- The budget guard
- Reading a run back from its trace

## Left out on purpose
- Scoring whether an answer was good
- Managing prompts

## How success is judged
- The time from a bad run to the step that caused it
- The number of runs that pass their budget, which should be none
- Overhead small enough that tracing is never switched off

## Risks
| Risk | What stands in the way |
|---|---|
| Traces that hold private data | Masking before export, and a mode that records sizes only |
| The guard stopping a run that was nearly done | The downgrade action, and a limit that can be set per kind of task |
| Conventions that are still changing | Every field name is in one module |

## What already exists
Langfuse, LangSmith and others collect traces well. What this adds is small and specific: the cost total lives inside the running agent, so the limit is enforced there, and the spans are plain OpenTelemetry, so they are not tied to one vendor.
