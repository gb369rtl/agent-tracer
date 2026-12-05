# Agent Tracer

A Python library that traces an AI agent with OpenTelemetry, with tokens and cost on every model call and tool call, and a guard inside the running agent that stops a runaway run, or moves it to a cheaper model, before it crosses its budget. A viewer lists every run in a folder (completed, stopped by the guard, failed, or still running, live), opens each one on a strip-chart timeline with its ledger, and adds up cost by customer, user and day; budgets can also be shared by every run and process on a machine, per customer, per user or per day. The spans use the OpenTelemetry names for generative AI, so Langfuse, Jaeger, Phoenix or any OTLP backend can show them too.

Try it: https://gb369rtl.github.io/agent-tracer/ (the viewer, live in your browser): drop your own Claude Code sessions (`~/.claude/projects`) or trace files on it, and see each session, subagent and tool call on a timeline, priced, with secrets masked. They are read there and never uploaded. Sample sessions, sample traces and recorded runs are there too.

It also reads the coding agents people already use: [Claude Code sessions](#claude-code-sessions) become runs, each subagent a run under its session, counted once and priced by the rules the trackers people use have got wrong. And [the guard works as a Claude Code hook](#the-guard-for-claude-code): a limit per interactive session, a loop of one failing command stopped, subagent nesting capped, a warning when an API key can bill the session instead of the plan.

![The runs index: nineteen runs of the demo agent over three days, one still running, with who each was for, status, duration, model calls, tokens, cost against the limit and why each ended, including a customer's shared daily limit and a run with unexplained tokens](docs/runs.png)

![The costs page: cost added up by customer, with run counts, tokens and each customer's share, a lower bound marked where a provider counted tokens it did not itemise, and the shared daily limit for one customer against what it has spent](docs/costs.png)

![One run on the timeline: model calls as filled bars, tool calls outlined, the vermilion cost pen climbing to the dashed $0.60 limit, the guard moving the run to Haiku 5.5 and then stopping it](docs/timeline.png)

<img src="docs/runs-phone.png" alt="The runs index on a 390 px phone screen" width="260">

The screenshots are the offline demo: its model is a scripted stand-in priced as Claude Opus 5.5, and the viewer says so on every page.

The design is in [DESIGN.md](DESIGN.md), the measured results in [RESULTS.md](RESULTS.md), and the departures from the design, with the reasons, [at the end](#departures-from-the-design).

## The problem

Most teams running agents already have observability (89% in [LangChain's survey of 1,340, December 2025](https://langchain.com/state-of-agent-engineering)); what they lack is control of the money. Only 43% of companies track AI cost by customer ([CloudZero, February 2026](https://cloudzero.com/press-releases/20260212)) and 11% forecast their AI spend within 10% ([Mavvrik, July 2026](https://www.wboc.com/online_features/press_releases/ai-bill-shock-hits-the-boardroom-40-of-companies-escalated-surprise-ai-costs-1-in/article_96bcba22-8751-5f95-8070-c438f3f66945.html)). The costliest incidents are loops nobody stops in time, such as a sub-agent that ran the same failing command more than 300 times over 4.6 hours and about 27M tokens ([claude-code#15909](https://github.com/anthropics/claude-code/issues/15909)), while provider budgets only alert: "Spend alerts do not enforce a cap" ([OpenAI](https://developers.openai.com/api/docs/guides/spend-limits.md)).

| What users run into | Evidence | What agent-tracer does | Proof |
|---|---|---|---|
| Cost that cannot be tied to a customer, a user or a day | 43% track AI cost by customer ([CloudZero](https://cloudzero.com/press-releases/20260212)); 89% miss a ±10% forecast ([Mavvrik](https://www.channelinsider.com/ai/mavvrik-state-of-ai-cost-governance/)) | `at.run(..., customer=, user=, tags=)` puts `enduser.id`, the customer and tags on every span; the costs page and `agent-tracer costs --by customer\|user\|day` (table or CSV) add up runs, calls, tokens and dollars per group, filtered like the runs list | [test_attribution.py](tests/test_attribution.py) |
| A runaway loop runs until the bill arrives, and provider budgets only alert | 300+ identical calls, about 27M tokens ([#15909](https://github.com/anthropics/claude-code/issues/15909)); about $50,000 in under an hour, the incident firm's own unverified figure ([Mandiant via Help Net Security](https://www.helpnetsecurity.com/2026/09/16/google-mandiant-enterprise-ai-security-risks-report/)) | A guard asked before every model and tool call: it reserves each call's worst case against the dollar limit, stops a tool returning the same result for the same arguments, and stops, downgrades or asks a person at a limit | [RESULTS §2](RESULTS.md#2-runaway-runs): 10 of 10 scripted runaways stopped, none past its dollar limit |
| The loop spans many runs, agents or processes | $47,000 over 11 days in a multi-agent loop (self-reported, unverified: [DEV](https://dev.to/waxell/the-47000-agent-loop-why-token-budget-alerts-arent-budget-enforcement-389i)) | `SharedBudget`: dollar limits per customer, per user and per day in a SQLite file every process on the machine shares; each call reserves its worst case under the write lock and settles to its real cost | [test_shared.py](tests/test_shared.py): two processes against one $0.30 limit never cross it |
| Cost estimates that disagree with the invoice | 30.8% under on cached Anthropic calls ([langfuse#13571](https://github.com/langfuse/langfuse/issues/13571)); 23% to over 50% over on Gemini ([langfuse-python#1451](https://github.com/langfuse/langfuse-python/pull/1451)) | A dated price table by token class (cache reads, writes by lifetime, long context, audio) for Anthropic, OpenAI, Gemini and OpenRouter, each row with its source and read date; a missing price is `unknown`, never guessed; OpenRouter's own cost is used as is | [test_provider_prices.py](tests/test_provider_prices.py) (worked by hand); [RESULTS §4](RESULTS.md#4-cost-accuracy-against-the-invoice-not-measured-against-an-independent-calculation-matched): five real Claude calls matched an independent calculation; against the invoice, not measured yet |
| Tokens the bill counts but the usage fields do not show | Billed 8.5x the reported output tokens ([Google forum](https://discuss.ai.google.dev/t/bug-gemini-2-5-flash-lite-candidatestokencount-underreports-output-tokens-by-8-5x-vs-actual-billing/124448)); about 50x, with 2,298 tokens of `total_token_count` unexplained on one call ([Google forum](https://discuss.ai.google.dev/t/gemini-3-flash-preview-billing-50x-higher-than-expected-hidden-thinking-tokens-not-reported-by-deprecated-sdk/135886)) | Compares the provider's total with the parts it prices; a larger total marks the span with its unexplained tokens, shows the cost as `≥` with how much they could add, and the guard counts them at the output price | [test_unexplained.py](tests/test_unexplained.py) |
| Spans lost in a crash or an outage | "If you do not flush the client, you may lose events" ([Langfuse](https://langfuse.com/faq/all/aws-lambda-and-serverless-functions)) | Every span is appended to disk as it ends and sent from there, at least once | [RESULTS §3](RESULTS.md#3-lost-spans): 0 lost, against 243, 2,441 and 87 for the SDK's batch processor |
| Private data in traces, including model output | Grafana's sanitizer does not scan generated text ([Grafana](https://grafana.com/docs/grafana-cloud/machine-learning/ai-observability/privacy-and-security/pii-and-secrets-redaction/)) | Content is off by default; when on, every piece, replies included, is masked before it is attached | [test_masking.py](tests/test_masking.py); not measured on real data |
| Attribute names that keep changing | `gen_ai.system`, `prompt_tokens` and `gen_ai.prompt` renamed or removed in 2025-2026, all still Development ([DEV](https://dev.to/azena-ai/opentelemetrys-genai-semantic-conventions-are-not-stable-yet-heres-what-actually-shipped-in-2026-3mke)) | Every name in one module; `previous_names=True` writes the old names beside the new | [test_previous_names.py](tests/test_previous_names.py) |

### Not solved yet

- **Cost against the invoice.** The ledger has never been compared with a provider's billed figures; [`reconcile.py`](src/agent_tracer/reconcile.py) is ready for Anthropic's and OpenAI's usage and cost APIs and OpenRouter's generation records, but needs admin keys and a dedicated key per provider. Gemini offers no independent figure at all.
- **Forecasting.** Cost by day is there, but no projection, trend or month-to-date view; it would need a store that keeps history beyond the runs folder and a check of projections against invoices.
- **Limits across machines.** A shared budget covers the processes on one machine; across machines it needs a shared database (Postgres or Redis) with the same reserve-then-settle transaction.
- **Hidden tokens are seen only after the call.** The guard cannot reserve for tokens it cannot see coming, so one such call can pass the limit before the next is refused; closing that needs the ratio learned per model, or the provider's billing data as a second check.
- **A cautious reservation.** Reserving each call's worst case (a median 33 times its actual cost, RESULTS §2) stopped 2 of 11 healthy scripted runs; `count_tokens=` and a lower `max_tokens` narrow it.
- **Real models.** The guard's results come from a scripted model; a run of the runaway scenarios against real models is still to do.
- **Code outside `at.run`.** A leaked key or a caller that does not use this library is stopped only by the provider's own spend limits.
- **Metrics.** No OpenTelemetry metrics (token and cost counters) for FinOps tools yet, and Langfuse's and Phoenix's display of these spans is unchecked.

The full evidence, with every source, is in [docs/user-problems.md](docs/user-problems.md).

## Use it in your agent

```sh
pip install "agent-tracer @ git+https://github.com/gb369rtl/agent-tracer@53bf80f76bb846f97e6f3d18771c52aa86ff97e4"
```

That installs it from this repository, pinned to a commit; it needs Python 3.11 or later (CI runs the tests on 3.11 to 3.15). Add `[ui]` after `agent-tracer` for the viewer on your own machine (`agent-tracer ui`). It is not on PyPI, and `pip install agent-tracer` would install a different project that has that name there.

```python
import agent_tracer as at

@at.traced_model(provider="anthropic")                      # the function that calls the model
def ask(messages, model="claude-opus-5-5", max_tokens=1024):
    return client.messages.create(model=model, messages=messages, max_tokens=max_tokens)

with at.run("support-agent", budget=at.Budget(usd=2.00)):   # one run, with a dollar limit
    answer = agent.handle(question)                         # every ask() inside is a span with tokens and cost
```

Say who a run is for, and its cost can be added up by customer, by user and by day (the viewer's costs page, or `agent-tracer costs`):

```python
with at.run("support-agent", budget=at.Budget(usd=2.00), customer="acme", user="u-1042", tags=["chat"]):
    answer = agent.handle(question)
```

They go on every span of the run, as `enduser.id` (OpenTelemetry's name for the end user), `agent_tracer.customer.id` and `agent_tracer.tags` (the conventions have no customer attribute). Use ids, not names or email addresses: they are not masked.

A limit for a customer, a user or a whole day, shared by every run and every process on the machine:

```python
shared = at.SharedBudget("runs/budgets.sqlite", per_customer=50.00, per_user=5.00, overall=200.00)   # dollars a day (UTC)
with at.run("support-agent", budget=at.Budget(usd=2.00, shared=shared), customer="acme", user="u-1042"):
    answer = agent.handle(question)
```

Then open the run file in the viewer: drop it, or the whole `runs` folder, on [Try it live](https://gb369rtl.github.io/agent-tracer/#try), which reads it in your browser and uploads nothing; or run `agent-tracer ui` (with `[ui]` installed) and open http://127.0.0.1:8040. Each span is written to a run file in `./runs` (or `$AGENT_TRACER_RUNS`) as it ends, so the viewer shows the run while it is going, and a crash loses nothing that finished. If the run would cross $2.00, the guard refuses the call and raises `at.RunStopped`. Content (prompts, replies, tool arguments) is not recorded unless you set `AGENT_TRACER_CAPTURE=1`, and is then masked. `@at.traced_tool` does the same for tools. The [Configuration](#configuration) table lists the rest; `at.configure(...)` sets the same things in code.

That block is run by the tests against the Anthropic SDK (with its HTTP call stubbed), so it stays true.

### More control

Build the tracer yourself to choose the destinations, the content policy and the masking:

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

**The model function** can return a raw response from the Anthropic, OpenAI, OpenRouter or Gemini SDK, or an agentllm `Response`: usage is read from any of them. A model on your own server (`provider="local"`, or agentllm's `local:` provider) costs nothing: its calls are recorded as `local`, $0, and a dollar limit lets them through. It can be a plain function, an `async def`, or a generator for streaming (sync or async). For a stream, usage comes from the generator's return value (for example the Anthropic SDK's `stream.get_final_message()`) or from the last chunk that carries it (OpenAI with `stream_options={"include_usage": True}`); a stream that ends with no usage is an error, never a silent zero. Options: `provider=` when the model id has no `provider:` prefix; `tools=` and `system=` when they are not arguments; `count_tokens=` for an exact input count; `pricing={"batch": True}` (or `"inference_geo": "us"`, `"fast": True`, `"cache_ttl": "1h"`).

**Tools** take a `call_id=` keyword that is recorded and not passed on. Pass `loop_check=False` for a tool that is meant to be polled.

**State.** Call `run.state({...})` whenever the agent's state changes; what changed since the last model call is recorded on the next model span.

**Outside a run block** the decorators do nothing.

**The model** is the `model` argument, as `"provider:model"`, or a bare id with `provider=` given (a downgrade then passes the bare id too). A default on the parameter counts.

**Other SDKs' spans.** The tracer keeps its own TracerProvider and never registers a global one. The Anthropic SDK emits its own spans when a global provider exists; with both, every call would be shown twice and its cost counted twice. Cost is only ever written on this library's spans.

## Claude Code sessions

Claude Code keeps every session as a transcript under `~/.claude/projects/<project>/<session id>.jsonl`, and each subagent's in `<session id>/subagents/agent-<id>.jsonl`. agent-tracer reads them into runs: each session a run, each subagent a run under it (the runs index lists it under its session, and each links to the other), every response a model call and every tool call a span on the timeline, with tokens and the price at API list rates. The usage trackers people rely on have miscounted these files ([ccusage#950](https://github.com/ccusage/ccusage/issues/950) counted Codex subagents 91 times over, [#1434](https://github.com/ccusage/ccusage/issues/1434) 10 to 20 times; Claude Code's own `/cost` once doubled usage, [claude-code#5904](https://github.com/anthropics/claude-code/issues/5904)), and Claude Code removed the one place that showed what each running subagent had spent ([#109446](https://github.com/anthropics/claude-code/issues/109446)).

![Made-up Claude Code sessions read in the browser: three sessions and an Explore subagent listed under the session that started it, each priced at API list prices and marked "billing?" because the transcripts do not say who paid; one session on a model the price table does not have shows "?", not $0](docs/claude-code-runs.png)

![One session on the timeline: eight model calls on Opus 5.5 and their tool calls, the verdict saying it cost $0.3963 at API list prices and that its Explore subagent spent $0.0033 more in its own run, with a link to it; the drawer shows the prompt with the API key in it masked as [secret:anthropic-key]](docs/claude-code-session.png)

**In the browser, now:** on [the site](https://gb369rtl.github.io/agent-tracer/#claude-code), choose or drop the folder (or a project's folder, or single files). It is read in the page; nothing is uploaded, nothing is kept after the tab closes, and the page makes no request once it has loaded. Where the folder is: `~/.claude/projects` on macOS and Linux (or `~/.config/claude/projects`), `%USERPROFILE%\.claude\projects` on Windows, `$CLAUDE_CONFIG_DIR/projects` when that is set. Only `.jsonl` files are read.

**On your machine:**

```sh
agent-tracer import claude-code                     # $CLAUDE_CONFIG_DIR/projects, else ~/.claude/projects and ~/.config/claude/projects
agent-tracer import claude-code ~/.claude/projects/-home-me-shop --billing plan
agent-tracer ui                                     # the runs folder, with the sessions in runs/claude-code/
```

It writes one run file per session (its subagents' runs with it) under `<runs>/claude-code/<project>/`, the same OTLP JSON Lines every other run is, so `show`, `costs`, the viewer and any OTLP backend read them. The ids come from the session, message and tool call ids, so importing again gives the same files and the viewer de-duplicates whatever overlaps.

**How it counts**, each rule tested on made-up transcripts in the format Claude Code writes ([`coding/sample.py`](src/agent_tracer/coding/sample.py), [`tests/test_sessions.py`](tests/test_sessions.py)):

| What is in the files | What agent-tracer does |
|---|---|
| One response written as a line per content block (thinking, text, each tool call), each line repeating its `message.id`, `requestId` and usage | One model call, counted once |
| A resumed session's file beginning with copies of earlier responses, same ids, same line uuids | Counted once, in the session it came from; the copied lines do not stretch the resumed run back in time |
| A parent response replayed in a subagent's file under a new request id | The parent's, not the subagent's |
| The Agent tool's result: `totalTokens` and `usage` | Never added: the [hooks reference](https://code.claude.com/docs/en/hooks) says they cover the subagent's final request only. The subagent's own transcript is what counts |
| `<synthetic>` lines (API errors, interruptions) | Not model calls |
| `usage.cache_creation.ephemeral_5m_input_tokens` and `..._1h_...` | Priced by lifetime (1.25x and 2x input); writes not split by lifetime are priced at the 5-minute rate and the run says the cost may be low |
| `usage.speed: "fast"` | The model's fast-mode multiplier (Opus 5.5: 2x) |
| A model id the price table does not have | Cost unknown, shown as `?`, never $0 and never a near match's price ([phoenix#16402](https://github.com/Arize-ai/phoenix/issues/16402) priced claude-opus-5-5 as claude-opus-5) |

**Who paid** is not in the transcripts. Say it with `--billing plan` (a Claude subscription), `api` (an API key) or `local`; without it a run says it was not recorded. Every figure is the price at API list rates: for a plan-billed session the viewer says it is the API-equivalent price, not a charge, and never shows $0 ([#85400](https://github.com/anthropics/claude-code/issues/85400): `/usage` showed $0.0000 for a session `--max-budget-usd` had stopped at $1).

**Secrets are masked by default**, before anything is written or shown: API keys (Anthropic, OpenAI, Stripe, Google, npm), cloud and repository tokens (AWS access keys, GitHub, GitLab, Slack), private key blocks, JWTs, bearer tokens, passwords in URLs, and `.env`-style `NAME=value` lines whose name says secret and whose value has a digit (so `token = self.token` in code is left alone). One developer found about 600 secrets in 171 transcript files ([DEV](https://dev.to/rentierdigital/i-spent-25-years-avoiding-malware-claude-code-stored-600-of-my-secrets-anyway-3e2j)). The patterns are in [`coding/secrets.py`](src/agent_tracer/coding/secrets.py), and the browser is given the same list. They are a safety net: a secret of a shape not listed is not caught. `--content none` keeps no text at all, only figures and hashes of each tool call (so a repeated command still shows as one).

**The browser and the command agree.** [`web/sessions.js`](src/agent_tracer/web/sessions.js) is [`coding/claude_code.py`](src/agent_tracer/coding/claude_code.py) line for line; the tests run it under Node on the same transcripts and hold the two equal, span for span, and the masking pattern by pattern.

**Waste and loops**, each with the tokens and dollars it cost, are found when a session is imported and shown under its verdict, in the index (`waste ≈$…`), in `agent-tracer show` and across every run with `agent-tracer waste` (a developer's $14,502 month broke down into retry storms, about $3,140, and repeated file reads, about $1,610, by hand: [DEV](https://dev.to/getburnd/i-lost-14502-to-claude-code-in-one-month-heres-the-autopsy-1n1n)):

| Finding | When | What it cost |
|---|---|---|
| Retry storm | the same tool call, same arguments, failing 3 times or more | the model calls that asked for the retries |
| Loop | the same call getting the same result 3 times in a row (reads in between do not break it) | the model calls that asked for the repeats |
| Repeated reads | a file read again with nothing written to it in between | about a token per 4 characters re-read, written to the cache once and read again by every later call (an estimate: "about") |
| Idle cache expiry | a call that wrote 10,000 tokens or more back to the cache after its lifetime (5 minutes, or 1 hour for 1-hour writes) had passed with no call ([#46829](https://github.com/anthropics/claude-code/issues/46829), [#66115](https://github.com/anthropics/claude-code/issues/66115)) | the write price over the read price for those tokens |
| Many subagents | more than 5 started from one session | the subagents after the fifth |

With `--content none` the arguments are hashes, so repeated reads (which need the file's path) are not looked for; the rest are.

What it does not read: anything in `~/.claude` other than the session transcripts (never a credential file), and Claude Code's OpenTelemetry export (that is a live stream, not a file; agent-tracer's own spans go to any OTLP backend).

## Codex sessions

Codex keeps every session as a rollout, `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl` (`~/.codex/sessions` by default; archived ones in `archived_sessions` beside it). agent-tracer reads them into runs the way it reads Claude Code's: each session a run, each subagent a run under it, every request a model call and every tool call a span, with tokens and the price at API list rates. The trackers people use have miscounted these files: subagent rollouts replay the parent's usage, so ccusage counted them 91 times over ([ccusage#950](https://github.com/ccusage/ccusage/issues/950)), and some days 10 to 20 times ([#1434](https://github.com/ccusage/ccusage/issues/1434)).

![Made-up Codex and Claude Code sessions from three people in one runs folder: each session and its subagents listed with who ran it, the model, calls, tokens and the price at API list prices, a Codex session on gpt-5.3-codex shown as "?" because that model has no price, a retry storm and a loop marked as waste](docs/codex-and-claude-code-runs.png)

**In the browser:** on [the site](https://gb369rtl.github.io/agent-tracer/#codex), choose or drop `~/.codex/sessions` (on Windows `%USERPROFILE%\.codex\sessions`), alone or with Claude Code's folder; Claude Code transcripts and Codex rollouts are told apart by what is in them. Nothing is uploaded. **On your machine:**

```sh
agent-tracer import codex                           # $CODEX_HOME/sessions and archived_sessions, else ~/.codex/...
agent-tracer import codex ~/.codex/sessions/2026/11 --billing plan
agent-tracer ui                                     # the runs folder, with the sessions in runs/codex/
```

**How it counts**, each rule tested on made-up rollouts in the format Codex writes ([`coding/codex_sample.py`](src/agent_tracer/coding/codex_sample.py), [`tests/test_codex.py`](tests/test_codex.py); the format is what Codex's docs and [ccusage's notes](https://github.com/ccusage/ccusage/blob/main/rust/adapters/codex/src/README.md) describe, and no real `~/.codex` was read to write them):

| What is in the files | What agent-tracer does |
|---|---|
| A `token_count` event, with `info.last_token_usage` (that request's own) and `info.total_token_usage` (the running total) | A request is counted when the running total advances, at `last_token_usage` |
| A `token_count` written again with the same figures (when only the rate limits changed), or with `info` null | Nothing spent: not a request |
| `input_tokens` including `cached_input_tokens`; `output_tokens` including `reasoning_output_tokens` | Cached input at the cache-read price, the rest at the input price; output (reasoning included) at the output price, not added again |
| A subagent's or fork's rollout beginning with its parent's history, usage included (`source.subagent.thread_spawn.parent_thread_id`, `forked_from_id`) | Its leading requests that equal the parent's, in order, are the parent's and are not counted again. With the parent's rollout not there to compare, they are counted and the import says so (`replayed requests may be counted twice`) |
| The same session in `sessions` and `archived_sessions` | Counted once |
| A model id or a service tier (priority, flex) the price table has no rate for | Cost unknown, shown as `?`, never $0 and never a near match's price. OpenAI charges for cache writes on its newest models and Codex does not report them, so those are priced without that part |
| `shell`, `exec_command` and the other shell tools | One tool, `Bash`, as Codex's hooks name it; a result's exit code (`metadata.exit_code`, or `Exit code: N`) says whether it failed, so retry storms and loops are found as in Claude Code's sessions |
| The environment context and project instructions Codex adds as user messages | Not prompts: a prompt is a `user_message` event |

**Plan usage.** Codex records `rate_limits` (the used percent and reset time of its 5-hour and weekly windows) beside each request; the proof users offered for "the limit cost per token jumped 10-20x" came from those events ([codex#28879](https://github.com/openai/codex/issues/28879), 364 reactions). `import codex` keeps them next to the run files (`codex-rate-limits.json`), and `agent-tracer limits` sets them against the work: the points of the 5-hour window each API-equivalent dollar used, by day, flagged when it jumps. Claude Code and Codex are different plans, so the costs page and `limits` show one at a time (the one used most recently; `limits --source codex`).

**Who paid** is not in the rollouts: say it with `--billing plan` (a ChatGPT plan), `api` or `local`, as for Claude Code. Secrets are masked by default (the same patterns, `--content none` keeps only figures), and the browser's import is [`web/sessions.js`](src/agent_tracer/web/sessions.js), held equal to the command's by the tests.

**Not read yet:** requests that remote compaction makes (a `token_usage_record` item with no `token_count` of its own) are not counted, compressed rollouts (`.jsonl.zst`) are not read (the import says how many it skipped), and the older rollout layout from before 2025-09 (no `session_meta` wrapper) is skipped and named. Nothing in `~/.codex` is read but the rollouts: not its auth, config or history files.

## A team's rollup, with no service

Several developers on Claude Code and Codex, and nobody can say what a repository or a branch costs: ccusage's multi-device request has been open since June 2025 ([ccusage#222](https://github.com/ccusage/ccusage/issues/222)), "unified usage stats across machines" was closed ([claudeissues #15434](https://claudeissues.com/issue/15434-feature-request-unified-usage-stats-across-machines-and-claude-interfaces)), a team asked for the branch on every event "to attribute sessions, cost and activity to the piece of work being done, not just the repository" ([#102277](https://github.com/anthropics/claude-code/issues/102277)), and Codex users ask for a cost centre ([codex#7821](https://github.com/openai/codex/issues/7821)). The answers on offer are an SSH fan-out, a Grafana stack, or a paid backend. Here each person imports their own sessions (`import claude-code` and `import codex` tag every run with its user, `repo:` and `branch:` from the folder it ran in), shares the runs folder however the team shares files, and one person merges them:

```sh
agent-tracer merge alice/runs bob/runs carol/runs --out team/    # copies the run files; a run in more than one folder is counted once
agent-tracer costs team/ --by user                               # or --by repo, --by branch, --by day, --by customer
agent-tracer ui --runs team/                                     # the same on the costs page: by user | by repo | by branch
```

![The costs page over three people's merged folders, by repository: shop and api, their runs, calls, tokens, cost at API list prices with a lower bound where two runs have no price, share, and the users in each](docs/team-costs-by-repo.png)

On a phone (390 px wide) the same page, by branch, with each branch shown with its repository and who worked on it:

![The costs page on a 390 px phone, by branch: six branches, each with its repository, runs, calls, cost, share and users](docs/team-costs-by-branch-phone.png)

Every run's ids come from its content (a session id, a message id, a tool call id), so merging is only copying: a file already there with the same bytes is skipped, a file of the same name with different bytes (the same session imported at two moments) is kept beside it under a name with its hash, and the viewer and `costs` read each span once, so nothing is counted twice. Codex's plan figures are merged by record. The shared budgets file (`budgets.sqlite`) is one machine's ledger and is not merged. A branch is shown with its repository (`main (shop)`), since `main` is in every one; a group opens the runs index filtered to it (`repo:shop`, `branch:main repo:shop`, also in the search box). In the browser, drop several folders at once, or the merged one: nothing is uploaded.

Who a run is for comes from the user in the session's path (`/home/<user>`, `/Users/<user>`), or `--user` at import; the transcripts do not say more. Cost is at API list prices, whoever pays, so a team's plan seats are not turned into dollars (Anthropic says usage inside a Team seat's allowance "isn't metered in dollars", [costs doc](https://code.claude.com/docs/en/costs.md)); tests: [`tests/test_rollup.py`](tests/test_rollup.py), on made-up sessions imported by four "people" on five machines.

## Use it with your own AI tool

**As a Claude Code plugin**: the guard's hooks for every session, and the MCP server below, with a skill (`/agent-tracer:spend`) that asks it what the session has spent. It needs [uv](https://docs.astral.sh/uv/) (the plugin runs from its own folder with `uvx`); when you enable it, it asks for the dollar limit (default 20, at API list prices), the repeats before a call is refused (4) and the subagent nesting (3), and those override the limits in its hooks.

```
/plugin marketplace add gb369rtl/agent-tracer
/plugin install agent-tracer@agent-tracer
```

The manifest is [`.claude-plugin/plugin.json`](.claude-plugin/plugin.json), listed by [`.claude-plugin/marketplace.json`](.claude-plugin/marketplace.json); its hooks are [`hooks/hooks.json`](hooks/hooks.json). They follow the [plugin manifest reference](https://code.claude.com/docs/en/plugins-reference) and the [marketplace docs](https://code.claude.com/docs/en/plugin-marketplaces) as read on 2026-12-01, and [`tests/test_plugin.py`](tests/test_plugin.py) holds those rules. `claude plugin validate .` passes (run on 2026-12-05); with `--profile directory` it also asks for a `LICENSE` and an icon, which a submission to Anthropic's plugin directory would need and this repository does not have yet.

**The MCP server** (stdio), for Claude Code, Codex, Cursor, Gemini CLI, Antigravity or any MCP client, with no install step:

```sh
uvx --from git+https://github.com/gb369rtl/agent-tracer --with "mcp>=2.3.0" agent-tracer-mcp
```

The MCP SDK is an optional extra, so the guard's hooks (which run on every tool call) and `pip install agent-tracer` stay light: the command above adds it with `--with`, and `pip install "agent-tracer[mcp]"` installs it for a local `agent-tracer-mcp`. Run without it, the command says so and prints how to get it.

| Tool | What it answers |
|---|---|
| `budget_left` | What this session has spent and has left against the guard's limits (API-equivalent dollars, tokens, model calls), whether the guard stopped it, and the plan's own 5-hour and weekly figures when the status line recorded them ([#81691](https://github.com/anthropics/claude-code/issues/81691): "The model doing the planning knows none of it"). |
| `loop_suspects` | The same call repeating right now with the same result (as the guard counts it), and the retry storms, loops and repeated reads so far, with what each cost. |
| `spend_by_subagent` | The session and each subagent: model calls, tool calls, tokens, the price at API list rates and the share of each. |
| `session_summary` | The viewer's verdict, models, who paid, subagents, where the guard acted, the waste found, secrets masked. |
| `recent_sessions` | The sessions it can see, newest first. |

Every tool reads local files only (the session's transcript, the guard's state, the status line's record), changes nothing and calls no model: your own client's model does the reasoning. The annotations say so (`readOnlyHint`, no `destructiveHint`, no `openWorldHint`). With no session named, a tool uses the session the guard saw last, else the newest transcript. Text quoted from a session is marked as data, not instructions. Configuration, each checked against the tool's own docs on 2026-12-01:

- **Claude Code** (without the plugin): `claude mcp add agent-tracer -- uvx --from git+https://github.com/gb369rtl/agent-tracer --with "mcp>=2.3.0" agent-tracer-mcp`
- **Codex**: `codex mcp add agent-tracer -- uvx --from git+https://github.com/gb369rtl/agent-tracer --with "mcp>=2.3.0" agent-tracer-mcp`, or in `~/.codex/config.toml` ([Codex MCP docs](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)):

  ```toml
  [mcp_servers.agent-tracer]
  command = "uvx"
  args = ["--from", "git+https://github.com/gb369rtl/agent-tracer", "--with", "mcp>=2.3.0", "agent-tracer-mcp"]
  ```

- **Cursor**: `.cursor/mcp.json` in the project, or `~/.cursor/mcp.json` for every project ([Cursor MCP docs](https://cursor.com/docs/context/mcp), which now redirect to Grok Build's page of the same content); **Gemini CLI**: `~/.gemini/settings.json` or the project's `.gemini/settings.json` ([Gemini CLI MCP docs](https://geminicli.com/docs/tools/mcp-server)); **Antigravity CLI**: `~/.gemini/config/mcp_config.json`, or `<workspace>/.agents/mcp_config.json` ([Antigravity MCP docs](https://antigravity.google/docs/mcp?tab=cli)). All three take the same entry:

  ```json
  {"mcpServers": {"agent-tracer": {"command": "uvx", "args": ["--from", "git+https://github.com/gb369rtl/agent-tracer", "--with", "mcp>=2.3.0", "agent-tracer-mcp"]}}}
  ```

The guard's hooks are Claude Code's ([The guard for Claude Code](#the-guard-for-claude-code)) and Codex's ([The guard for Codex](#the-guard-for-codex)); agent-tracer itself calls no model, so there is no engine or key to choose. A run traced in your own agent on a model of your own server is recorded as local, with no API cost ([Configuration](#configuration)).

## Plan usage: where the 5-hour window went

The most-reacted Claude Code issues are about limits: "Instantly hitting usage limits with Max subscription" ([#16157](https://github.com/anthropics/claude-code/issues/16157), 697 reactions), "the usage limit is now hit within 1-2 hours instead of the usual full 5-hour window" with "the exact same workload" ([#38335](https://github.com/anthropics/claude-code/issues/38335), 476), and users prove regressions by hand from their session files ([#46829](https://github.com/anthropics/claude-code/issues/46829)). For imported sessions not billed to an API key, the viewer's costs page (on the site too) and `agent-tracer limits` show:

- **5-hour windows and weeks**, each starting at the first call not already in one, as Claude's do: what each cost at API list prices, its tokens, its prompts, the three prompts that took the most with their share, and its share of its week. A subagent's calls count to the prompt that started it.
- **Days** (UTC): the price per prompt and the share of tokens written to the cache, flagged when either is 1.5 times or more the median of the days before (three or more): a cache expiring more often, or prompts getting dearer.
- **With the plan's own figures**: Claude Code gives a status line command `rate_limits.five_hour` and `seven_day` (`used_percentage`, `resets_at`), for Pro, Max and Ultra subscribers only ([status line docs](https://code.claude.com/docs/en/statusline)). `agent-tracer statusline` as the status line records each change of them (and prints the windows and the session's API-equivalent cost). `agent-tracer limits` then says, day by day, how many points of the 5-hour window each API-equivalent dollar used, and flags a day when the plan counted 1.5 times or more of its window per dollar than before: the #38335 complaint, measured. A session the status line saw on a plan is imported as plan-billed.

Anthropic does not publish how a plan's limits weigh input, output and cache tokens, so shares are by price at API list rates, and tokens are shown beside them; the page says so. For Codex sessions the same windows and days are shown, with the plan's own figures taken from the `rate_limits` in the rollouts ([Codex sessions](#codex-sessions)); Claude Code and Codex are different plans, so one is shown at a time.

```sh
agent-tracer limits                                  # the latest windows, their top prompts, and the days
agent-tracer guard install --statusline              # also make agent-tracer the status line (unless you have your own)
```

With a status line of your own, keep it and record the figures too: set its command to `python -m agent_tracer statusline --then "<your command>"`.

## The guard for Claude Code

Nothing else stops an interactive Claude Code session. `--max-budget-usd` works only with `-p` and overshot about 8x in one test ([linuxjedi](https://linuxjedi.co.uk/when-the-docs-fall-short-investigating-claude-codes-budget-cap/)); gateways cap a key or a person per day; the trackers only report. Loops of one failing command are the second most common bug class in Claude Code's tracker ([#30150](https://github.com/anthropics/claude-code/issues/30150)), and requests to detect them are closed "not planned" ([#35166](https://github.com/anthropics/claude-code/issues/35166), $500+; [#19699](https://github.com/anthropics/claude-code/issues/19699); [#4277](https://github.com/anthropics/claude-code/issues/4277)). The guard that keeps an agent inside `at.run` within its budget runs as a Claude Code hook:

```sh
uv tool install git+https://github.com/gb369rtl/agent-tracer   # or pip install into a Python that stays
agent-tracer guard install --usd 20                           # shows the change to ~/.claude/settings.json and asks first
agent-tracer guard status                                     # what each session has spent, and where the guard acted
agent-tracer guard uninstall                                  # takes exactly its own hooks out again
```

| Limit | When it acts | What happens |
|---|---|---|
| `--usd` (default 20 when installed) | before every tool call, and on every prompt | Spend is read from the session's own transcript and its subagents' (hooks are given no cost, [#11008](https://github.com/anthropics/claude-code/issues/11008)), counted as the importer counts it and priced at API list prices, whoever pays. At 80% it warns once; at the limit the tool call is refused and the session stopped (`continue: false`), and a new prompt is refused until `agent-tracer guard reset SESSION` gives it a fresh budget or a new session starts. |
| `--tokens`, `--steps` | the same | Every token the API counted (input, cache reads and writes, output), or model calls. For a plan, these are closer to what the plan limits than dollars are ([#85400](https://github.com/anthropics/claude-code/issues/85400)). |
| `--repeats` (default 4) | before every tool call | The same tool with the same arguments, getting the same result 4 times in a row (a read-only tool in between, such as Read or Grep, does not break the run): the call is refused once with a reason the agent reads, and if it asks for it again the session is stopped. The result is part of the test, so polling that sees progress is not a loop. |
| `--depth` (default 3) | before the Agent tool | A subagent that would start a subagent deeper than this is refused ([#68619](https://github.com/anthropics/claude-code/issues/68619): 50 levels deep, 1.2M tokens in 30 minutes). |
| API key warning (on unless `--no-api-key-warning`) | at session start | When `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or a cloud provider's switch is set, the session can bill that instead of the plan ($1,800+ in two days, [#37686](https://claudeissues.com/issue/37686-claude-p-suggested-to-max-subscriber-caused-unintended-api-billing-1-800-in-two)); the guard says so, and how to start without it. It never shows or stores the key. |

At session start the guard also tells the agent its limits (`additionalContext`), so it can plan to fit ([#81691](https://github.com/anthropics/claude-code/issues/81691)). A session's limit counts from when it was started or resumed, so a resumed session's copied history is not counted again. The hooks are the documented ones ([hooks reference](https://code.claude.com/docs/en/hooks), read 2026-12-01): `SessionStart`, `UserPromptSubmit`, `PreToolUse` (answering `permissionDecision: "deny"`, plus `continue: false` and a `stopReason` to stop), `PostToolUse` and `PostToolUseFailure` (the result, for the loop test), `SubagentStart` (for the depth). The tests feed it that JSON on stdin.

**Where it is installed.** `--scope user` (the default) is `~/.claude/settings.json` (`$CLAUDE_CONFIG_DIR/settings.json` when set), every session; `--scope project` is the repository's `.claude/settings.json`, shared with whoever clones it; `--scope local` is `.claude/settings.local.json`, yours only. Each hook runs `<the Python agent-tracer is installed in> -m agent_tracer hook claude-code <limits>`, so install agent-tracer where it stays (`uv tool install`, or a virtual environment); it refuses to point hooks into uvx's cache. Installing again replaces its own entries; your other hooks and settings are kept, and the previous file is saved beside it as `settings.json.agent-tracer.bak`. `AGENT_TRACER_GUARD_USD`, `_TOKENS`, `_STEPS`, `_REPEATS` and `_DEPTH` in the environment (or the settings file's `env` block) override the installed limits; `off` turns one off.

**In the viewer.** Each refusal says `[agent-tracer guard: block|stop <limit> <value>]`, which Claude Code keeps in the tool's result, so an imported session the guard stopped shows as stopped, with the loop and where it was refused, in `agent-tracer show`, the viewer and the browser alike.

**What it cannot do.** It acts at tool calls and prompts: a reply already being written, or a turn that calls no tool, runs to its end, and the transcript is written a moment behind the conversation, so the limit can be passed by the calls in flight. A model the price table does not have is counted in tokens and calls but not dollars, and the guard says so once (the library's guard stops instead; stopping every session on a new model's first day would be worse here). It fails open: an error of its own is written to `errors.log` in its state folder (`~/.agent-tracer/claude-code`, or `$AGENT_TRACER_STATE`) and never blocks the session. It keeps one small JSON file per session there, and reads nothing in `~/.claude` but the transcripts Claude Code names in each hook call.

## The guard for Codex

The same guard, for Codex sessions: Codex has hooks too, enabled by default, and a `PreToolUse` hook can deny a tool call ([hooks reference](https://learn.chatgpt.com/docs/hooks), read 2026-12-01). Nothing else limits an interactive Codex session either: users report the limit cost per token jumping 10-20x ([codex#28879](https://github.com/openai/codex/issues/28879)) and burning tokens very fast ([#14593](https://github.com/openai/codex/issues/14593), 284 reactions, 630 comments).

```sh
agent-tracer guard install --agent codex --usd 20     # shows the change to ~/.codex/hooks.json and asks first
# then, in Codex, review and trust the hooks: /hooks   (Codex runs no hook it has not been told to trust)
agent-tracer guard status                             # Claude Code's and Codex's sessions, each labelled
agent-tracer guard uninstall --agent codex
```

| Limit | When it acts | What happens |
|---|---|---|
| `--usd`, `--tokens`, `--steps` | before every tool call, after every tool call, and on every prompt | Spend is read from the session's own rollout (`transcript_path`) and its subagents' (found by the id `SubagentStart` gives), counted as the importer counts it, priced at API list prices, whoever pays. At 80% it warns once; at the limit every further tool call is denied with a reason that tells the model to stop and tell you, the next tool result is answered with `continue: false` and a `stopReason`, and a new prompt is refused (`decision: "block"`) until `agent-tracer guard reset SESSION` or a new session. |
| `--repeats` (default 4) | before every tool call | The same tool call with the same result 4 times in a row (how long it took is not part of the result): refused once, and if it is asked for again the session is stopped as above. |
| API key warning | at session start | `CODEX_API_KEY` or `OPENAI_API_KEY` set in the shell: `codex exec` bills the API with the first instead of your ChatGPT plan ([Codex non-interactive docs](https://learn.chatgpt.com/docs/non-interactive-mode)), and the second can bill the API if Codex is signed in with a key. The guard says so, never shows or stores the key. |

**How a stop differs from Claude Code's.** Codex's `PreToolUse` does not support `continue` or `stopReason` (it marks the hook failed and the call goes ahead), so a stop there is a denial of everything that follows; `PostToolUse` and `SessionStart` do take `continue: false`, and `UserPromptSubmit` blocks. Whether Codex ends the turn at `continue: false` is not stated in its docs, and Codex was not run to find out (this work never runs the real `codex`): what holds is that no further tool runs and the next prompt is refused. The tests feed the hook the events the docs list, and check the JSON it answers.

**What it cannot do.** Codex's hooks do not say which subagent a call came from, so the nesting depth is not capped (the subagents' spend is counted); it acts at tool calls and prompts, so a reply already being written runs to its end and a limit can be passed by the request in flight; and a model or service tier the price table has no rate for is counted in tokens and calls, not dollars, and the guard says so once. It fails open, keeps one small JSON file per session in `~/.agent-tracer/codex` (or `$AGENT_TRACER_STATE`), and reads nothing in `~/.codex` but the rollouts Codex names. Each refusal says `[agent-tracer guard: ...]`; if Codex keeps the refusal's text in the tool's result in the rollout, an imported session shows where the guard acted, as Claude Code's does (not verified here).

## Quick start

### Docker

```sh
docker compose up --build
```

Then open http://127.0.0.1:8040. No key is needed. A `demo` service fills a volume with runs of the sample support agent recorded with the stand-in model (four ordinary runs, a loop the guard stops, a run the guard moves to Haiku 5.5 and then stops at its dollar limit, a run whose provider fails, and nine ordinary runs dated one and two days back), and writes one more run live over about a minute, so the index shows it running and its timeline grows. Every run is for one of three made-up customers and one of their users, so the costs page has customers, users and days to add up. One run is priced as Gemini 3 Flash preview, and its stand-in reports totals with thousands of tokens its usage fields do not explain, so its cost shows as a lower bound. Today's runs share a budget (`budgets.sqlite` in the runs folder) that limits the customer bluebell to $0.20 a day, and one more run for bluebell is stopped at that limit. The `ui` service is the viewer over that volume, published on 127.0.0.1 only. `docker compose down` stops both (`down -v` also deletes the runs).

To view your own runs instead:

```sh
docker build -t agent-tracer:dev .
docker run --rm -p 127.0.0.1:8040:8040 -v "$PWD/runs:/data/runs:ro" agent-tracer:dev
```

One real run, with a key from your shell: `docker compose run --rm demo agent-tracer demo --model anthropic:claude-haiku-5-5`.

### uv

Needs [uv](https://docs.astral.sh/uv/) (it installs Python 3.15, the version `.python-version` names, for you; the library itself runs on 3.11 and later). No key and no network.

```sh
uv sync
uv run agent-tracer demo                 # fills runs/ (add --live to write the last run slowly, and watch it)
uv run agent-tracer ui                   # the viewer on http://127.0.0.1:8040
```

The same runs in the terminal:

```sh
uv run agent-tracer runs runs/                           # the index
uv run agent-tracer show runs/demo.jsonl --run loop      # the verdict and the ledger
uv run agent-tracer timeline runs/demo.jsonl --run spend -o spend.html   # one run as a self-contained page
uv run agent-tracer costs --by customer                 # cost per customer (also --by user, --by day, --format csv)
```

`show` prints something like:

```
run loop · support-agent · stopped · 0.0183 / $1.00 · 6 model calls / 30 · 2.3 s · claude-opus-5-5 (stand-in model)
Stopped by the guard after model call 6: search kept getting the same result for the same arguments, was blocked once, and was called again.
4.9x the median of this agent's other 5 runs.

step  kind   model/tool        in  out   ms       $      Σ$  note
   1  model  claude-opus-5-5  126   70  307  0.0019  0.0019
      tool   lookup_order                58          0.0019
   2  model  claude-opus-5-5  208   90  393  0.0026  0.0045
   2  loop   search ×3                  802  0.0062  0.0107  model calls 2–4, same arguments, same result
   5  model  claude-opus-5-5  442   90  380  0.0036  0.0143
      guard  repeated_calls               0                  block (repeated_calls: search x4)
   6  model  claude-opus-5-5  548   90  362  0.0040  0.0183
      guard  repeated_calls               0                  stop (repeated_calls: search x4)
```

## Configuration

Everything is optional. Keys come only from the environment and are never written to a file or shown in the viewer. [`.env.example`](.env.example) lists them all.

| Variable | Default | What it does |
|---|---|---|
| `AGENT_TRACER_RUNS` | `./runs` | The runs folder: `at.run` writes run files there; `ui` and `demo` read and fill it. In the image, `/data/runs`. |
| `AGENT_TRACER_EXPORT` | `none` | Also send `at.run`'s spans to `langfuse`, `jaeger`, `phoenix` or `otlp`, through a disk spool in `<runs>/.spool`. |
| `AGENT_TRACER_CAPTURE` | off | `1` (or a capture mode: `span_only`, `event_only`, `span_and_event`) records content, masked by `redact`. |
| `AGENT_TRACER_PREVIOUS_NAMES` | off | `1` also writes each GenAI attribute the conventions renamed or removed in 2025-2026 under its previous name (`gen_ai.system`, `gen_ai.usage.prompt_tokens`, `gen_ai.usage.completion_tokens`, `gen_ai.usage.cache_creation.input_tokens`, `gen_ai.prompt`, `gen_ai.completion`). Same as `Tracer(previous_names=True)` or `at.configure(previous_names=True)`. |
| `OTEL_SERVICE_NAME` | `agent` | The service name on every span from `at.run`; also names its run files. |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | empty, empty, `https://cloud.langfuse.com` | For `AGENT_TRACER_EXPORT=langfuse` or `export.langfuse()`. |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS` | `http://localhost:4318` | For `AGENT_TRACER_EXPORT=otlp` or `export.otlp()`. |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` | empty | Used only by `agent-tracer demo --model provider:model`. Nothing else here calls a model. |
| `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_API_KEY` | `http://localhost:11434/v1` (Ollama), empty | For `demo --model local:<model>`: a model on your own server (Ollama, LM Studio, llama.cpp, vLLM). Its calls cost nothing: the ledger records them as `local`, the viewer says "local model, no API cost", and a dollar limit lets them through. The key is optional. If no server answers, the demo says so before it starts. |
| `COMPAT_LLM_BASE_URL`, `COMPAT_LLM_API_KEY` | empty | For `demo --model compat:<model>`: any other OpenAI-compatible endpoint, such as a gateway. Its price is unknown unless the table has the model. |
| `AGENT_TRACER_BUDGETS` | `<runs>/budgets.sqlite` | The shared budgets file that `SharedBudget()` (with no path), `agent-tracer budgets` and the viewer's costs page use. |
| `AGENT_TRACER_PORT` | `8040` | The host port compose publishes the viewer on (on 127.0.0.1). |
| `AGENT_TRACER_LOG_LEVEL` | `warning` | The viewer's server log level. |
| `AGENT_TRACER_STATE` | `~/.agent-tracer/claude-code` (Codex: `~/.agent-tracer/codex`) | Where the guard's hooks keep a small JSON file per session (spend read so far, where it acted) and their `errors.log`. |
| `AGENT_TRACER_GUARD_USD`, `_TOKENS`, `_STEPS`, `_REPEATS`, `_DEPTH` | unset | Override the limits the guard's hook was installed with; `off` turns one off. |
| `CODEX_HOME` | unset | Codex's own setting: where `import codex` looks (`$CODEX_HOME/sessions` and `archived_sessions`) and where `guard install --agent codex` writes `hooks.json`. Unset, `~/.codex`. |
| `CLAUDE_CONFIG_DIR` | unset | Claude Code's own setting: where `import claude-code` looks first (`$CLAUDE_CONFIG_DIR/projects`; a comma-separated list is read whole). Unset, it reads `~/.claude/projects` and `~/.config/claude/projects`. |

| Command | Flags |
|---|---|
| `agent-tracer ui` (`serve` is the same) | `--runs DIR` (default `$AGENT_TRACER_RUNS`, else `./runs`), `--host` (default `127.0.0.1`), `--port` (default `8040`). `serve PATH --run ID` also takes a single run file and prints the link to one run. |
| `agent-tracer demo` | `--runs DIR`, `--live` (the last run takes about a minute), `--fast` (no simulated latency), `--out FILE` (only the six-run file), `--model provider:model` (one real run instead; $0.25 limit). |
| `agent-tracer budgets [FILE]` | FILE is a budgets file or the folder holding `budgets.sqlite` (default `$AGENT_TRACER_BUDGETS`, else the runs folder's); `--period YYYY-MM-DD` or `YYYY-MM`. |
| `agent-tracer replay` | `--data DIR` (default `replay/data`), `--out DIR` (default `_site`): the static replay site. `--record-demo` records the demo's runs into `DIR/demo` instead, on a fixed clock. |
| `agent-tracer import codex [PATH]` | PATH is a folder of rollouts or one rollout (default: `$CODEX_HOME/sessions` and `archived_sessions`, else `~/.codex/...`). `--out DIR` (default `<runs>/codex`), `--billing`, `--content`, `--user` as for Claude Code. Also writes `codex-rate-limits.json` beside the run files. |
| `agent-tracer import claude-code [PATH]` | PATH is a projects folder, one project's folder or one transcript (default: as `CLAUDE_CONFIG_DIR` above). `--out DIR` (default `<runs>/claude-code`), `--billing plan\|api\|local\|unknown` (who paid; default unknown), `--content masked\|none` (default masked), `--user NAME` (default: the user in each project's path). |
| `agent-tracer guard install` | `--agent claude-code\|codex` (default claude-code), `--scope user\|project\|local` (default user; Codex has no local),  `--usd` (default 20), `--tokens`, `--steps`, `--repeats` (default 4, 0 off), `--depth` (default 3, 0 off), `--no-api-key-warning`, `--yes` (write without asking). `uninstall --scope ... [--yes]`, `status [SESSION]`, `reset SESSION`. |
| `agent-tracer waste [RUNS]` | The waste and loops in imported coding-agent sessions, added up by kind, then the worst runs with each finding. `--top N` (default 10). |
| `agent-tracer limits [RUNS]` | Plan usage: the latest 5-hour windows with their top prompts and share of the week, the days and their flags; with the status line's record, the share of the window per API-equivalent dollar, by day. `--windows N` (default 10), `--snapshots FILE` (default `rate-limits.jsonl` in the guard's state folder; for Codex, `codex-rate-limits.json` under the runs folder), `--source claude-code\|codex` (different plans; default the one used most recently). |
| `agent-tracer statusline` | Claude Code's status line: records the plan's 5-hour and weekly figures, prints a short line. `--then "<command>"` runs your own status line with the same input and prints its line instead. `guard install --statusline` sets it up. |
| `agent-tracer-mcp` | The MCP server, over stdio (needs the `mcp` extra, above). Reads `CLAUDE_CONFIG_DIR` and `AGENT_TRACER_STATE` as above. |
| `agent-tracer hook claude-code\|codex` | What the installed hooks run: one hook event as JSON on stdin, the decision as JSON on stdout. Takes the same limit flags. |
| `agent-tracer merge DIR [DIR...]` | `--out DIR` (required, and not one of the folders): copies the run files of several runs folders into one, a run in more than one counted once; prints what was copied, what was already there and how many runs there are together. |
| `agent-tracer costs [RUNS]` | `--by customer\|user\|day\|repo\|branch` (days are UTC), `--format table\|csv`, `--status STATUS`, `-q WORDS` (the viewer's search, including `customer:acme`, `user:u-1042`, `tag:chat`, `day:2026-11-26`, `repo:shop`, `branch:main`). RUNS defaults to the runs folder. |

**Models.** The library calls no model of its own: it traces yours, and the viewer only reads files. Where models do appear:

| Role | Default | Other providers |
|---|---|---|
| The demo's agent | the scripted stand-in, priced as Claude Opus 5.5 (`claude-opus-5-5`); every page marks it | none: it is offline by design |
| The guard's cheaper model in the demo | Claude Haiku 5.5 (`claude-haiku-5-5`) | any `provider:model` as `Budget(downgrade_to=...)` |
| `demo --model` (one real run) | none until you name one, e.g. `anthropic:claude-opus-5-5` or `anthropic:claude-haiku-5-5` | `openai:<model id>`, `gemini:<model id>`, `openrouter:<vendor>/<model id>`, `local:<model>` (your own server, no API cost), `compat:<model>` |
| The price table | Claude Opus 5.5, Sonnet 5.5, Haiku 5.5 and Opus 5 | OpenAI GPT-6.2 Astra, 6.2 Sol, 6.1 Terra, 6 Luna, 5.5, 5.4, 5.4 mini and 5.4 nano; Gemini 4 Carbon, 4 Argon, 4 Neon, 4 Hydrogen, 3.8 Flash, 3.5 Flash-Lite, 3.1 Pro preview, 3 Flash preview and 2.5 Flash-Lite; OpenRouter's own prices for those and the Claude models. OpenRouter calls carry their own exact cost, which wins. Any other model's cost is unknown |

There is no checker or judge role in this project.

**Running on a remote server.** The viewer binds to 127.0.0.1, and compose publishes it on 127.0.0.1 only. From your own machine, `ssh -L 8040:127.0.0.1:8040 user@host` and open http://127.0.0.1:8040. There is no login, so do not expose it publicly; `--host 0.0.0.0` prints a warning saying so.

## The viewer

`agent-tracer ui` reads every `.jsonl` file under the runs folder: run files from `at.run` or `JsonLinesExporter`, and disk spool segments (a `DiskSpool` with no destination keeps every span; one that sends to a backend deletes what it has sent, so put it in a hidden folder such as `runs/.spool`, which the viewer skips). Spans are de-duplicated by span id. The folder is read again when a page asks, at most twice a second, and only what was appended is parsed.

**The index** ("Chart Recorder", like the timeline) is a ledger of runs, newest first: status, run id, agent, model, start, duration, model calls, tokens in and out, cost against the dollar limit with a small cost pen, and why it ended (`dollar limit $0.60 (moved to claude-haiku-5-5)`, `loop: search ×4`, `LLMError in claude-opus-5-5`). A line above it sums the folder up in one sentence. Filter by status, or search by run id, agent, model or reason (all words must match); the filter is kept in the URL. Keys: `/` search, `J`/`K` move, `Enter` open, `1`–`6` status.

| Status | Meaning |
|---|---|
| completed | The run block ended normally. |
| stopped | The guard stopped it at a limit. |
| error | The run block ended with an exception (a provider failure, a bug). |
| running | No end yet, and a span ended in the last five minutes. Its duration and figures update by themselves. |
| unfinished | No end, and nothing written for five minutes: the process most likely died. Its verdict says how long it has been quiet. |

**A run** opens on the timeline page described below, with a way back. While the run is being written the page reads it every second: the "now" pen advances, bars appear, and the dashed limit is there from the first model call (each model call carries the run's limits, because the run's own span only arrives at its end). A run whose file is removed or replaced while you look at it says so, as does a lost connection; the last picture stays.

**Costs** (the `costs` link at the top) adds up the runs' cost by customer, by user or by day (UTC), with the number of runs, how many the guard stopped, model calls, tokens in and out, and each group's share of the total. It takes the same status filter and search as the index, and each customer, user or day opens the index filtered to its runs. Under it, when the runs folder holds a shared budgets file (or `AGENT_TRACER_BUDGETS` names one), every shared limit for today is shown with what was spent and is held against it, as a vermilion pen like the runs' own. A run with an unpriced model is counted in its group's runs and tokens but not in its dollars, and the figure is shown as `≥`, a lower bound. Keys: `/` search, `C`, `U`, `D` switch between customer, user and day. In the search on both pages, `customer:acme`, `user:u-1042`, `tag:chat`, `day:2026-11-26` and `status:stopped` match that field exactly (`customer:` alone finds runs for no customer); other words match anywhere.

![The site's landing page: Try it live first, with buttons to choose trace files or a folder, or load the sample traces, and the line saying files are read in the browser and never uploaded](docs/try-live.png)

**In your browser** ([Try it live](https://gb369rtl.github.io/agent-tracer/#try)): the landing page of the site is the viewer itself, running in the visitor's browser. Choose trace files, choose or drop a whole runs folder (its `.jsonl` files, hidden folders skipped, as `ui` reads a folder), or press "Load the sample traces"; the page shows them in the same three pages, with the same figures and sentences: the runs index with its filters and search, each run's timeline, and the costs by customer, user and day, search included. It reads OTLP JSON Lines (run files, spool segments, the OpenTelemetry Collector's file exporter's output), gzipped or not, up to 512 MB in all. [`web/traces.js`](src/agent_tracer/web/traces.js) reads the files as `runfiles.py`, `runview.py` and `spend.py` do, down to Python's rounding and its compensated sums, and [`tests/test_live.py`](tests/test_live.py) holds the two equal on the demo, the recorded runs, failures, captured content, unpriced models, spools, torn lines and runs with no end. Nothing is uploaded and nothing is stored: the files are read into the tab's memory, so a reload forgets them (the views are in the address's fragment, `#file/runs`, `#file/run/<trace id>`, so the back button works). Once the page has loaded it fetches only the sample, from the site, when asked; its Content-Security-Policy allows scripts, styles and fonts from the site only and no request to any other. A file that cannot be shown is refused with a sentence saying why (empty, not OTLP JSON and on which line, JSON with no spans, one JSON document over several lines, a gzip that will not unpack). What it cannot read: the shared budgets' SQLite file (the sample's shared limit comes from `budgets.json`; `agent-tracer budgets` prints yours). A file of 50.7 MB (190 runs with their content) and one of 147.6 MB (20,000 runs, 80,000 spans) were read in headless Chromium with no task over 1 s; the index draws the newest 1,000 runs that match, with a button for 1,000 more, here and in `ui`.

**The replay site** (https://gb369rtl.github.io/agent-tracer/: runs.html, costs.html, run/) is these pages as static files, built by `agent-tracer replay` from the recordings in [`replay/data/`](replay/data): the two real runs of 2026-11-27 (`real/`, as `demo --model` wrote them, on Claude Opus 5.5 and Haiku 5.5) and the demo's folder (`demo/`, run files gzipped and the shared budgets as JSON). The index, costs and timeline pages are the viewer's own templates and scripts with their data embedded; where the viewer would ask the server again (the costs page by user or by day, or by status), the replay reads a JSON file written beside the pages, and the costs page's search, which needs the server, is switched off. Nothing polls. Every page carries a band saying what was recorded, when and on which model, and that it is replayed, not live; real-model runs are listed first and marked real, and the build refuses a stand-in run among the real ones. `agent-tracer replay --record-demo` records the demo again on a clock fixed at 2026-11-28 09:00 UTC with seeded ids, so it writes the same files every time; the history runs are dated back one and two days, as the demo does. Every page of the site carries a Content-Security-Policy; the replay pages' inline scripts and styles are allowed by their hashes. The [Pages workflow](.github/workflows/pages.yml) checks and deploys it on every push to `main`. A timeline page keeps only the last input message of each model call, the one its drawer shows, so a long run's page stays small.

Runs recorded with the stand-in model carry a `agent_tracer.stand_in` resource attribute, and the viewer marks them on the index and on the run. `/healthz` returns `{"status": "ok", "runs_dir": ..., "runs": ..., "files": ..., "model": "none: ..."}`. `/api/runs` (`?status=`, `?q=`), `/api/costs` (`?by=customer|user|day`, `?status=`, `?q=`) and `/api/run/{trace id}` return the same data as JSON.

## The guard

Asked before every model call and every tool call.

| Limit | Checked | Notes |
|---|---|---|
| `usd` | before each model call | Reserves the worst case: input at the dearest class it could be billed as (a cache write costs more than plain input), plus `max_tokens` of output, with the call's pricing modifiers. Refuses the call if spent + reserved would cross the limit. A model with no price stops the run, because the limit could not be enforced. |
| `tokens` | before each model call | Tokens used so far, plus the estimated input and `max_tokens`. |
| `steps` | before each model call | Model calls made. |
| `seconds` | before each model call | Wall time. The call already running when the time runs out is allowed to finish. |
| `repeated_calls` (default 4) | before each tool call | The same tool, arguments and result this many times in a row. The result is part of the fingerprint, so polling that sees progress is not a loop, and a call that fails the same way every time is. The first time, the call is refused with `ToolBlocked` (an ordinary exception, so the agent hands it to the model like any tool error); if the model calls it again, the run stops. |
| shared: `customer`, `user`, `day` (or `month`) | before each model call, after the run's own limits | `Budget(shared=at.SharedBudget(path, per_customer=..., per_user=..., overall=..., period="day"))`. Limits are dollars, or a dict per customer or user with `"*"` for the rest. The call's worst case (the same reservation as `usd`) is held against every limit that applies to the run, in a SQLite file every process opens, inside one transaction under the write lock, so two processes cannot both pass a check only one of them fits; when the call returns the hold is settled to its actual cost, and a failed call releases it. A hold left by a process that died is dropped the next time any process checks. Spend is recorded per customer, per user and for everything even where no limit is set. |

At a limit, `on_limit` decides: `stop` raises `RunStopped`; `downgrade` moves the rest of the run to `downgrade_to`, once, if that model fits (time and step limits always stop: a cheaper model does not make a run shorter); `pause` calls `ask(limit, value)`, and a yes lifts that limit for the rest of the run. `RunStopped` is a `BaseException`, like `asyncio.CancelledError`, so an agent's own `except Exception` around its tools cannot swallow it. Every guard action is a span.

Shared budgets answer loops that one run budget cannot see: two agents handing work back and forth, a job a scheduler keeps restarting, a customer whose every run is cheap but who sends thousands. A worst-case Opus 5.5 call with 4,000 output tokens holds about $0.08, so a shared limit needs that much headroom too. On POSIX the processes queue on a lock file beside the database, so one in a tight loop cannot starve the others (SQLite's own busy handler polls). The file must be on a local disk: SQLite's locking is not reliable on a network file system. `agent-tracer budgets` prints what each customer, user and day has spent, held and has left; the viewer's costs page shows the same for today. These limits guard code that runs inside `at.run`; a leaked key or a caller that does not use this library is stopped only by the provider's own spend limits, so keep those set too.

The input size is estimated from what is sent, at three characters per token. That over-estimates English and code (about four is typical), but not every script: Chinese or Japanese text can approach one token per character. Pass `count_tokens=` (for example a provider's token-counting endpoint) where that matters.

## What a span carries

Names follow [semantic-conventions-genai](https://github.com/open-telemetry/semantic-conventions-genai) on 2026-11-20 (still marked Development) and all live in [`semconv.py`](src/agent_tracer/semconv.py).

| Span | Name | Attributes |
|---|---|---|
| Every span of a run | | `enduser.id`, `agent_tracer.customer.id`, `agent_tracer.tags` when the run names them |
| Run | `invoke_agent {agent}` | `gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.usage.input_tokens`/`output_tokens`; `agent_tracer.run.id`, `.run.cost.usd`, `.run.steps`, `.run.end_reason`, `.budget.usd`, `.budget.steps`, `.cost.known`, `.run.unexplained_tokens`, `.run.cost.unexplained_max.usd` |
| Model call | `chat {model}` (`generate_content` for Gemini) | `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.request.max_tokens`, `gen_ai.response.model`, `gen_ai.response.id`, `gen_ai.response.finish_reasons`, `gen_ai.usage.input_tokens` (including cached reads and writes), `.output_tokens`, `.cache_read.input_tokens`, `.cache_write.input_tokens`, `.reasoning.output_tokens`; `agent_tracer.cost.usd`, `.cost.source` (`price_table`, `provider_reported` or `unknown`), `.usage.unexplained_tokens` and `.cost.unexplained_max.usd` (when the provider's total is larger than its parts), `.guard.reserved.usd`, `.guard.reserved.input_tokens`, `.state.diff`, `.step`, and the run's `.run.agent`, `.budget.usd` and `.budget.steps` (for a view of a run still being written). Opt-in content: `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.definitions` |
| Tool call | `execute_tool {tool}` | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.type`, `error.type` and the `gen_ai.execute_tool.exception` event on failure. Opt-in: `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` |
| Guard action | `guard {limit}` | `agent_tracer.guard.limit`, `.guard.value`, `.guard.action` |

The resource carries `service.name`, anything passed as `Tracer(resource=...)`, and, for the demo's runs, `agent_tracer.stand_in`.

**Older dashboards.** The conventions renamed `gen_ai.system` to `gen_ai.provider.name`, `gen_ai.usage.prompt_tokens` and `completion_tokens` to `input_tokens` and `output_tokens`, and `cache_creation` to `cache_write`, and replaced `gen_ai.prompt` and `gen_ai.completion` with the opt-in message attributes, all within 2025-2026; Langfuse still maps the old content names, and OpenLLMetry still emits them. `previous_names=True` (or `AGENT_TRACER_PREVIOUS_NAMES=1`) writes each of these under both names, with the same value, so a dashboard or backend mapping built on either keeps working. The list is `PREVIOUS` in [`semconv.py`](src/agent_tracer/semconv.py). It is off by default, because it doubles those attributes. OpenInference's `llm.*` names (Phoenix) are a different convention and are not written.

Content follows the conventions' message shape (`role` and typed `parts`) and the four capture modes they name: `no_content` (the default), `span_only`, `event_only` and `span_and_event`. A masker runs on every piece of content before it is attached, and on the local ledger too: `redact` (emails, secrets and tokens, bearer headers, Luhn-checked card numbers, phone numbers), `drop_keys(...)`, `sizes_only` (structure and lengths, no text), and `chain(...)`. The patterns are a safety net. `drop_keys` on fields known to be private is the dependable tool.

## Cost

[`prices.yaml`](src/agent_tracer/prices.yaml) holds dated rows per model: input, cache read, cache writes per lifetime (Anthropic's 5 minutes and 1 hour, OpenAI's 30 minutes and 12 hours), output, audio input where a provider prices it apart, long-context tiers that reprice every class (Haiku 5.5 over 100K tokens, OpenAI over 272K, Gemini 3.1 Pro over 200K), provider modifiers (batch, US data residency), fast mode per model, and per-use fees for server tools. Every row names its source and the day it was read: Anthropic's pricing page (2026-11-19); OpenAI's pricing page and prompt-caching guide, Google's Gemini API pricing page, and OpenRouter's published model prices (all 2026-11-27). The OpenAI, Gemini and OpenRouter figures were checked against each other: OpenRouter's agree with the providers' own except Gemini 3.8 Flash, which OpenRouter lists 10% higher, so OpenRouter has its own rows rather than borrowing the providers'. Prices a provider has announced are dated rows (Gemini 4 Carbon and Argon double on 2026-12-01, Gemini 3.8 Flash on 2027-01-01); a row with an `until` day, for a price that will change to something not yet published, makes the cost unknown after it.

**Tokens a provider counts but does not explain.** Gemini users were billed 8.5 times and about 50 times what the response's usage fields priced to in 2026 (one call's `total_token_count` was 2,298 tokens more than its prompt and answer). Where a response gives a total (OpenAI's `total_tokens`, Gemini's `total_token_count`), it is compared with the parts this library prices: input (with Gemini's tool-use prompt tokens) and output (with thinking tokens). A call whose total is larger gets `agent_tracer.usage.unexplained_tokens` and `agent_tracer.cost.unexplained_max.usd` (those tokens at the output price, the dearest class), and its cost stays the priced parts, marked as a lower bound: `≥` on the runs index, the costs page, the run's ledger and `agent-tracer runs`, with a sentence in the run's verdict saying how many tokens and how much they could add. They are not added to the cost, because no field says what they are. The guard does count them as spent at the output price, for the run's dollar limit and when settling a shared budget; it cannot reserve for tokens it cannot see coming, so one such call can take that worst-case figure past the limit, and the next call is refused. OpenRouter's reported cost is what it billed, so there the tokens are marked but not priced again.

A model or token class with no price makes the cost `unknown`; it is never guessed, and a dollar budget on such a model stops the run. So a cache write reported for GPT-5.5 (which has no write price), or audio input on a Gemini model whose page gives no audio price, is unknown rather than priced as plain input. Left out on purpose: GPT-5.6 Sol, whose promotional price ends on 2026-11-30 with no price given for after; OpenAI and Gemini batch discounts, which are not one multiplier on every class (Gemini's batch caching is not discounted on some models). How usage is read: OpenAI's Chat Completions and Responses APIs (Responses reports cache writes by lifetime, which are priced as such; OpenAI's caching guide documents writes only for the Responses API, so a GPT-6 call through Chat Completions whose writes are not reported is priced as plain input, up to 0.25x low on the written part for 30 minutes and 1.5x for 12 hours); Gemini's tool-use prompt tokens are input, thinking tokens are output, and audio is split out by modality. OpenRouter calls carry their own exact cost (`usage.cost`, always present), which is used as is; its rows let the guard reserve before the call, where before a dollar budget refused every OpenRouter call as unpriced. A price change is a reviewed change to that file. Dollars are added up the same way on every Python: the built-in `sum()` of floats changed in 3.12 and again in 3.14, so totals use `add_up` ([`sums.py`](src/agent_tracer/sums.py)), which is 3.14's `sum()` on every version, and what the in-browser viewer does.

## Where spans go

- `export.langfuse()` reads `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` (default `https://cloud.langfuse.com`) and posts to `/api/public/otel/v1/traces` with Basic auth and `x-langfuse-ingestion-version: 4`. On the way out, cost is copied into `langfuse.observation.cost_details` (so Langfuse shows this ledger's figure instead of computing its own), model calls are marked as generations, the run id becomes `langfuse.session.id`, and the run's user, tags and customer become `langfuse.user.id`, `langfuse.trace.tags` and `langfuse.trace.metadata.customer` on every span. The spans themselves stay plain OpenTelemetry.
- `export.jaeger()`, `export.phoenix()`, or `export.otlp()` (which honours `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS`). `export.from_env()` picks one from `AGENT_TRACER_EXPORT=langfuse|jaeger|phoenix|otlp|none`.
- `DiskSpool(directory, destination)` appends every span to disk as it ends, as a line of OTLP JSON, and sends from disk in the background with a checkpoint. While the backend is down it retries with no limit other than the disk; a new process on the same directory sends what an earlier one left. Delivery is at least once. Writes are flushed to the operating system on every span, which survives the process being killed; `fsync=True` also survives power loss, at a cost per span that [RESULTS.md](RESULTS.md) gives. One spool directory belongs to one process at a time.
- `HttpExporter(destination)` with the SDK's batch processor is the plain alternative. It loses spans in a crash or a long outage, as RESULTS.md shows.
- `JsonLinesExporter(path)` writes the run file: OTLP JSON Lines as the OTLP specification defines it (hex ids, integer enums).

Keys are read from environment variables only and never appear in a `repr`.

To see spans in a local Jaeger: `docker run --rm -p 16686:16686 -p 4318:4318 jaegertracing/jaeger:latest`, then use `export.jaeger()` and open http://localhost:16686.

## Reading a run back

```sh
agent-tracer runs RUNFILE                     # every run in the file or folder, with its status
agent-tracer show RUNFILE [--run ID] [--all]  # verdict and ledger; --all expands repeated calls
agent-tracer timeline RUNFILE -o run.html     # the timeline page, one self-contained file
agent-tracer ui [--runs DIR]                  # the viewer: every run in a folder, live (serve is the same)
agent-tracer costs [RUNS] --by customer       # cost per customer, user, day, repo or branch; --format csv for a spreadsheet
agent-tracer budgets [FILE]                   # the shared budgets: spent, held and left per customer, user and day
agent-tracer would-stop RUNFILE --usd 1.00    # which call a lower dollar limit would have refused
agent-tracer case RUNFILE --case NAME         # the command that makes the run a trajectory-gate case
```

RUNFILE is a run file, or a folder of them (and of spools). The view is built only from exported spans, so it shows what a backend received. A run whose process died part-way through is still readable.

**The timeline page** ("Chart Recorder") is a strip chart on millimetre paper, with time on a true scale. Model calls are filled bars and tool calls are outlined, so shape carries the kind. A vermilion pen traces cumulative cost against the dashed limit, each model call's reservation is a shaded band, and guard actions are marked where they happened. Beside the chart is the ledger (repeated calls collapse to one row, such as `search ×3`, which expands on click). Below is a drawer with the selected step's figures, content and state diff. Keys follow Perfetto: W/S zoom, A/D pan, `,`/`.` step, F fit, Q drawer. A field asks what limit would have stopped the run sooner. Colour carries one meaning only: money against the limit.

**Turning a run into a test case.** A run recorded with `capture=True` can be imported by [trajectory-gate](../trajectory-gate) with `tg import-otel runs/today.jsonl --case NAME --cases cases/`. That was checked on 2026-11-20: the demo's healthy run became a replayable case with its input, tool call, result and answer. A masked run replays with masked values; give those fields an `ignore` or `type` rule in trajectory-gate.

## Measurements

```sh
uv run agent-tracer measure runaways --out results/     # deterministic: the guard against 21 scripted runs
uv run agent-tracer measure overhead --out results/     # timing: run it alone on a quiet machine
uv run agent-tracer measure lost-spans --out results/   # timing (outages and a crash): also alone
uv run agent-tracer measure all --out results/          # all three; each writes JSON with the machine it ran on
```

The numbers, the machine and the method are in [RESULTS.md](RESULTS.md). The fourth measurement, cost accuracy, needs keys. [`reconcile.py`](src/agent_tracer/reconcile.py) compares the ledger with each provider's own figures: OpenRouter exactly per call; Anthropic tokens per minute (Usage API) and dollars per day (Cost API), which needs an Admin key and a dedicated API key; OpenAI tokens per minute and dollars per day, which needs an admin key; Gemini has no independent figure, and the result says so. It is tested against the response shapes in the providers' documentation, but has not run against the live APIs yet.

## Tests

```sh
uv run pytest
```

258 tests, all offline, run in about a minute; CI runs them on Python 3.11, 3.12, 3.13, 3.14 and 3.15 (one, which holds `add_up` to the built-in `sum()`, runs only on 3.14 and later). They cover who a run is for and the cost added up by customer, user and day (the command and the costs page); shared budgets, including two processes against one limit; OpenAI, Gemini and OpenRouter prices worked by hand; tokens a provider counts but does not explain; the previous attribute names; and the span tree and fields, usage from real Anthropic, OpenAI, OpenRouter and Gemini response objects, async calls and streams, the guard (zero overshoot, downgrade, pause, loops, growing contexts, unpriced models, healthy runs left alone), export to a stand-in OTLP backend and to Langfuse's endpoint shape, the spool through an outage, a long outage and a killed process, masking, the price model, the encoder's equality with the SDK's, the run view, the page and the CLI, the measurement harness; reading a folder while it grows (torn lines, replaced and removed files, spools), every run status, the demo, the viewer's pages and JSON through FastAPI's TestClient (including a run read while it is written, and run content that tries to close the script element), `at.run` with the Anthropic SDK, and the code block under [Use it in your agent](#use-it-in-your-agent); and the replay site: it builds from the committed recordings, every internal link and asset resolves, no page uses an absolute path or a font from elsewhere, every page carries its label, real runs come first, a stand-in run among the real ones stops the build, and the demo records the same files every time. The in-browser viewer: its reader gives the same index, costs, timelines and sentences as the Python viewer (run under Node), and in headless Chromium, on the site served under `/agent-tracer/` as Pages serves it, the sample opens in every view, a trace and a runs folder this library wrote open with no request made after the page loaded, a reload forgets them, six kinds of file it cannot read are refused with a clear message, the two large files above are read without a long task, and the replay pages work under their policy with no console error and no policy violation. Claude Code sessions: each way a response can be counted twice is counted once (split lines, copies in a resumed session, a subagent's replay, the Agent tool's totals), costs worked by hand (cache writes by lifetime, fast mode, an unpriced model never $0), who paid in the verdict, secrets masked in everything written, `--content none`, the same files on a second import, the command; and the in-browser importer giving the same spans and the same masks as the Python one under Node, and in Chromium opening a projects folder with no request after load, the subagent under its session, the who-paid choice relabelling what is open. The guard as a Claude Code hook, fed the documented hook JSON on stdin: spend read from the transcript and its subagents', each limit (dollars, tokens, calls) with its warning at 80%, the loop refused once then stopped (reads in between, polling that progresses), the depth cap, the API key warning that never shows the key, a resumed session's history not counted again, the command failing open; waste and loops found by hand-checked rules (idle cache expiry at the 1-hour write price, a retry storm's retries, repeated reads, many subagents) and the Python and browser viewers giving the same index, timelines and sentences for imported sessions; plan usage (each prompt's share of its window with its subagents, API-billed sessions left out, a dearer day flagged, and with the plan's own figures a day that used more of its window per dollar), the status line recording each change once and running your own after it, sessions it saw imported as plan-billed; install and uninstall showing the diff, asking, keeping other settings and a backup, not duplicating, and refusing a broken file or uvx's cache. The browser tests need Chromium (`uv run playwright install chromium`) and Node; without them they are skipped, except in CI, which installs both.

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs the tests with `uv sync --frozen`, and builds the image, starts it and waits for `/healthz`. [`pages.yml`](.github/workflows/pages.yml) builds the replay site and deploys it to GitHub Pages.

## Layout

```
src/agent_tracer/
  __init__.py    at.run, at.Budget, the decorators            defaults.py  the process's tracer, from the environment
  tracer.py      the run block and the two decorators
  guard.py       budgets, the reservation, loop detection, the three actions
  costs.py       usage from four providers; the price model     prices.yaml  the price table
  semconv.py     every attribute name                            messages.py  content in the conventions' shape
  masking.py     maskers                                         export.py    destinations, the run file, OTLP JSON
  spool.py       the write-ahead disk spool                      reconcile.py ledger against provider figures
  runfiles.py    a folder of run files and spools, read as it grows
  runview.py     the runs index and one run, read back           cli.py       the agent-tracer command
  spend.py       cost added up by customer, user or day           shared.py    budgets every process shares, in SQLite
  sums.py        add_up: dollars added the same way on every Python
  ui.py          the viewer: index, run pages, JSON, /healthz    timeline.py  the timeline page
  web/           tokens, the index, costs and timeline styles and scripts, B612 fonts (OFL);
                 traces.js (run files read in a browser), sessions.js (Claude Code transcripts read in a browser)
                 and live.js (the in-browser viewer)
  demo.py        the offline demo, and one real run on request   sample/      the sample agent and scripted runaways
  replay.py      the site: the in-browser viewer, the replay, the demo recorded on a fixed clock
  coding/        coding agents' own sessions: claude_code.py (transcripts read as runs), secrets.py (the masking
                 patterns), otlp.py (run files with ids from content), sample.py (made-up transcripts), hook.py (the
                 guard as a Claude Code hook), install.py (its settings, shown before written), commands.py
  measure/       overhead, runaways, lost spans, a stand-in OTLP receiver, the crash child
  llm/           agentllm, vendored: one client for Anthropic, OpenAI, Gemini and OpenRouter
replay/data/   the recordings the replay site is built from: real/ (real models) and demo/ (the stand-in)
Dockerfile, compose.yaml   the viewer's image; compose adds the demo
```

## Departures from the design

1. **Attribute names follow the conventions' new home, not the frozen opentelemetry.io pages.** The conventions moved to `semantic-conventions-genai` and changed after the design was written: `gen_ai.usage.cache_creation.input_tokens` is now `cache_write`; input tokens include cached reads and writes; Gemini calls are `generate_content`, not `chat`. The run id lives in `agent_tracer.run.id`, because the conventions say `gen_ai.conversation.id` must not be filled with a made-up id. OpenRouter has no official provider value and is recorded as `openrouter`.
2. **Content attributes are JSON strings.** An unreleased change to the conventions asks for structured values, but the Python SDK's span attributes cannot hold maps. Readers (this library's view, trajectory-gate) accept both.
3. **Cost and budget have their own namespace (`agent_tracer.*`)**, because the conventions define neither. Vendor attributes (Langfuse's) are added only on the way out.
4. **"Check before the call" became a worst-case reservation.** The design said the prompt size is known before the call, but the output is not, and neither is whether input will be billed as a cache write. Reserving the worst case makes the overshoot zero. The price is that a run which would have finished just under its limit can be refused its last call; RESULTS.md measures this.
5. **Loop detection includes the result and blocks once before it stops.** The design said "the same tool with the same arguments several times in a row". Without the result, polling looks like a loop. Blocking first lets the model change course. `loop_check=False` exempts a tool that is polled by design.
6. **"Queue on disk when the backend is away" became a write-ahead spool for every span.** The SDK's batch processor keeps spans in memory, drops them past 2,048, and loses them in a crash, so queueing only after a failed send would still lose spans. Delivery is at least once.
7. **Pause is a callback** (`ask`) that the run waits on, not a suspended run that is resumed later. A suspended run needs a place to keep its state between processes, which this library does not have.
8. **The price table holds only rows with a checked source.** It began with Anthropic's four current models; on 2026-11-27 OpenAI's, Google's and OpenRouter's main models were added, each checked against the provider's own page that day, with the source and the day on every row. A model without a price never gets a guessed one. The design's "per model, the price of input, output and cached tokens" became more classes, because the providers bill more: cache writes by lifetime, audio input, long-context tiers.
9. **Writing a run out for trajectory-gate moved from "after the first version" into this one.** The run file is the OTLP JSON both projects read.
10. **Budgets per customer or per day are built; the rest of this item is not.** The design listed per-customer and per-day budgets for after the first version. They are now `SharedBudget`: limits per customer, per user and for everything, per day or month, in a SQLite file every process on the machine shares, checked by the guard with the same worst-case reservation as the run's limit and settled after each call. It is machine-wide, not cluster-wide: processes on different machines need a shared store this library does not have. Still not built: OpenTelemetry metrics alongside the spans; passing the remaining budget to the model through Anthropic's task budgets.
11. **Not yet checked against Langfuse itself.** Sending to Langfuse Cloud means an account and keys, which need Geetam's go-ahead. The endpoint, auth, ingestion header and cost mapping are tested against a stand-in receiver, and export to a real backend was checked with a local Jaeger (4 of 4 spans read back through its API on 2026-11-20).
12. **The live view has now been watched.** On 2026-11-27 the viewer showed the demo's live run as running, with its duration, figures and timeline growing every second and the dashed limit drawn from the first model call, and then stopped at its dollar limit ([`docs/runs.png`](docs/runs.png) was taken mid-run). It was first checked only through its API.
13. **"Replay and timeline" became a viewer for a folder of runs.** The design asked for "a small page that shows one run". A stranger's first question is which run to open, so `agent-tracer ui` lists every run in a folder (statuses, figures, why each ended, filter and search) and opens each on the timeline page. `serve` now starts the same viewer.
14. **"Running" is inferred.** OpenTelemetry exports a span only when it ends, so nothing marks a run as started. A run with no end is shown as running while spans keep arriving, and as unfinished once nothing has been written for five minutes. A model call that takes longer than that shows the run as unfinished until it returns.
15. **Model calls repeat the run's agent and limits** (`agent_tracer.run.agent`, `agent_tracer.budget.usd`, `agent_tracer.budget.steps`). They are on the run's span too, but that span arrives last, and a live view needs the limit to draw the cost pen against.
16. **Two decorators and a run block became one import and two lines.** `at.run` builds a tracer from the environment the first time it is used: a run file per process, written span by span (not batched, so a live view and a crash both see every finished span), and an optional spool to a backend. The explicit `Tracer` is unchanged.
17. **The package is split into a core and two extras.** Installing the package brings OpenTelemetry, httpx and PyYAML (and what they need) only; `[ui]` adds FastAPI and uvicorn, `[providers]` the three provider SDKs. The design listed FastAPI in the stack; it is now needed only for the viewer.
18. **The viewer serves its own fonts.** B612 and B612 Mono (SIL Open Font License) ship in the package, so the viewer makes no request to Google. A timeline written to a single HTML file still links Google Fonts, with system fallbacks, to stay one file.
19. **The viewer can also be a static site.** The design's viewer is a local server. Since the repositories became public, the same pages are published as a replay of recorded runs on GitHub Pages, which needs no server and no key and never sleeps; the viewer's templates and scripts take a replay mode for it (links to `.html` files, static JSON in place of the API, no polling, a label band) and are otherwise unchanged.
20. **The viewer also runs in the browser, with no server.** The design's viewer reads run files on the machine that wrote them. So that a visitor can use it with their own traces, and no server of ours holds them, the site's landing page reads trace files in the browser: the reading code (runfiles, runview, spend) exists a second time, in JavaScript, and tests hold the two equal; the three pages' scripts take a third mode for it, and are mounted one at a time in that page. The same change made the runs index draw a page of 1,000 runs at a time, because 20,000 rows held a browser for 6 s.
