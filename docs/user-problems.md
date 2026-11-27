> **What this is.** The research notes behind the README's [The problem](../README.md#the-problem) section, copied here unchanged apart from this header. They were researched on 2026-11-27 by reading public sources and this project's code and documents, not by running it.
>
> **Read the verdicts with care.** The verdicts in Key question 4 (solves, partly, misses) were written before the fixes listed in the README: cost by customer, user and day; budgets shared across runs and processes; OpenAI, Gemini and OpenRouter prices; tokens a provider counts but does not explain; and previous attribute names. Each verdict acted on was checked in the code first, and each was right. Three things the fixes turned up that the notes do not say: a dollar budget refused every OpenRouter call before the first one, because OpenRouter's exact cost arrives only after the call and there was no price to reserve against; Gemini's `tool_use_prompt_token_count` was not counted as input; and the guard's token-limit pause skipped the dollar check for that one call.
>
> Links to this project's own files point to absolute paths on the machine where the notes were written; in this repository they are [README.md](../README.md), [RESULTS.md](../RESULTS.md) and the files under [src/agent_tracer](../src/agent_tracer).

# Observability and cost control for LLM agents in production: what teams struggle with, and how agent-tracer measures up

Researched 2026-11-27. Evidence window is 2025-2026; anything older is marked **[background]**. Labels used throughout: **[user report]** (practitioner, forum, GitHub issue), **[vendor claim]** (a tool vendor or provider describing its own product, or selling a fix), **[survey]** (a vendor-run survey, so the vendor has an interest), **[analyst]**, **[product doc]** (agent-tracer's own README/DESIGN/RESULTS, which no one outside the project has checked).

## Key question 1: What do teams complain about? (the problem catalogue)

### Takeaway
Tracing itself is now table stakes: 89% of surveyed agent teams have it. The complaints have moved to four places:
- **Control:** nothing stops a run in the loop, and provider budgets only send alerts.
- **Attribution:** cost can't be tied to a run, user or customer.
- **Cost truth:** tool estimates drift from invoices because of caching, thinking tokens and modality fields.
- **Plumbing:** semantic conventions keep changing, traces are fragmented or double-counted, spans are lost, PII ends up in traces, and backends lock you in or are heavy to run.

### Cited Findings

**P1. Runaway agent loops and surprise bills**
- **[vendor claim / IR firm]** Mandiant's AI Risk and Resilience Report (published 2026-09-16) describes an accounting agent that "entered a runaway execution loop": more than 15,000 high-cost API calls in under an hour, about $50,000 in charges, and disruption to live business transactions — [Help Net Security](https://www.helpnetsecurity.com/2026/09/16/google-mandiant-enterprise-ai-security-risks-report/). The Cloud Security Alliance notes that the $50k and 15,000-call figures come from Mandiant's own engagement and have not been independently verified — [CSA Frontier Ready Daily 2026-09-16](https://labs.cloudsecurityalliance.org/research/frontier-ready-daily-20260916/).
- **[user report]** Claude Code issue #15909 (opened 2025-12-31): a sub-agent ran the same failing `npm install` 300+ times over about 4.6 hours and used about 27M tokens on Opus 4.5. The reporter asked for "Detect identical consecutive commands and break the loop" and for reimbursement. A bot closed it as "not planned" on 2026-02-15 with no maintainer reply — [GitHub anthropics/claude-code#15909](https://github.com/anthropics/claude-code/issues/15909).
- **[user report, unverified]** The widely repeated "$47,000 over 11 days" multi-agent loop (November 2025, LangChain agents over A2A). Accounts disagree on whether two or four agents were involved, and no primary source has been verified — [techstartups.com 2025-11-14](https://techstartups.com/2025/11/14/ai-agents-horror-stories-how-a-47000-failure-exposed-the-hype-and-hidden-risks-of-multi-agent-systems/); [DEV: "token budget alerts aren't budget enforcement"](https://dev.to/waxell/the-47000-agent-loop-why-token-budget-alerts-arent-budget-enforcement-389i). One account says a billing-dashboard threshold caught it only after the $47k had accrued — [DEV (prashar32)](https://dev.to/prashar32/the-47k-agent-loop-why-logging-monitoring-and-maxtokens-all-failed-to-stop-it-19ch).
- **[aggregator]** A 2026 compilation states that self-reported figures make up "the bulk of the public record". It found no documented incident that an automated alert caught in the first minute: detection typically came at billing-cycle close or after damage was done — [vkorost/state-of-ai-observability-2026](https://github.com/vkorost/state-of-ai-observability-2026/blob/main/reports/Claude%20-%20Runaway%20agent%20cost%20loop%20incidents.md).

**P2. Provider budgets are alerts, not enforcement; hard caps are coarse and lag**
- **[vendor doc]** OpenAI: "Spend alerts do not enforce a cap." A separate "Enforce a hard limit" toggle returns 429 `project_spend_limit_exceeded` or `organization_spend_limit_exceeded`, and "Enforcement is not instantaneous, so recorded spend can slightly exceed the configured amount." Limits exist per organization and per project only, with nothing per run or per user — [OpenAI Spend limits guide](https://developers.openai.com/api/docs/guides/spend-limits.md).
- **[user report]** One user exceeded a $1 project budget and could keep calling after a warning email, and says support told them project limits were notification-only — [OpenAI community: Project limits not being respected](https://community.openai.com/t/project-limits-not-being-respected/1300634). **[background, 2024]** Reports of $90 spent against a $20 hard limit, and of about $1,000 charged above a hard limit — [OpenAI community 690388](https://community.openai.com/t/how-monthly-usage-limit-works-hard-limit-fails-to-limit-api-calls/690388); [OpenAI community 722967](https://community.openai.com/t/api-charged-1000-above-spending-hard-limit/722967).
- **[vendor doc]** LiteLLM's proxy budget fallbacks: once a key's per-model cap is crossed, "subsequent requests are transparently served by [another model] without any budget_exceeded error surfacing to the caller" — [LiteLLM budget fallbacks](https://docs.litellm.ai/docs/proxy/budget_fallbacks). Budgets there are per key, user or team, not per agent run — [LiteLLM Budgets, Rate Limits](https://docs.litellm.ai/docs/proxy/users).

**P3. No per-run, per-user or per-customer cost attribution**
- **[survey]** CloudZero with Benchmarkit (February 2026 press release, about 500 respondents): only 43% of companies track AI costs by customer and 22% by transaction — [CloudZero press release 2026-02-12](https://cloudzero.com/press-releases/20260212). The same 43%/22% figures are also attributed to CloudZero's May 2025 State of AI Costs report — [CloudZero State of AI Costs 2025](https://www.cloudzero.com/state-of-ai-costs/?cId=cj).
- **[survey]** Mavvrik 2026: 98% of respondents run agentic workloads, but only 36% include them in cost reporting. 98% use AI coding assistants, but only 42% include that spend in cost reporting — [Diginomica](https://diginomica.com/tokenomics-ai-bill-shock-goes-mainstream-key-cost-driver-becomes-task-complexity); [CFO Dive](https://cfodive.com/news/1-in-4-companies-delay-cancel-ai-projects-over-cost/827524).

**P4. Cost estimates disagree with the invoice (caching, thinking tokens, modality fields, hidden tokens)**
- **[vendor admission]** Langfuse changelog, 2026-11-06: automatic tokenization is being retired "so missing usage is visible instead of hidden behind misleading cost estimates". With thinking models and cached-token pricing, "these estimates can produce incorrect costs and mask broken instrumentation". Historical observations are not rewritten — [Langfuse changelog](https://langfuse.com/changelog/2026-11-06-retiring-tokenization).
- **[user report → merged fix]** Langfuse Python SDK PR #1451 (opened 2025-11-24, merged 2025-12-01): Gemini via LangChain on Vertex AI was inflated by about 23% in the author's example, and by more than 50% under heavy caching, because cached tokens were not subtracted from `input_modality_*` fields — [langfuse-python#1451](https://github.com/langfuse/langfuse-python/pull/1451).
- **[user report → fixed]** Langfuse issue #13571 (opened 2026-05-11, closed 2026-05-15): OpenInference `cache_read`/`cache_write` keys were not recognised, so a heavily cached Anthropic call priced at $0.047365 against Anthropic's actual $0.068427, a 30.8% under-report — [langfuse#13571](https://github.com/langfuse/langfuse/issues/13571).
- **[vendor status page]** Langfuse incident titled "Incorrect cost reporting for traces ingested between 2025-11-26 4PM and 2025-11-27 4PM UTC". The title is all that could be retrieved, not the body — [status.langfuse.com](https://status.langfuse.com//incidents/01KB3KSFJ5NJDVSSWWYFNEC6JJ).
- **[vendor doc]** Langfuse: `input` must exclude tokens already counted in `input_cached_tokens` or `input_cache_creation`. OpenAI-style `prompt_tokens` includes cached tokens, while Anthropic's `input_tokens` excludes cache reads. Directly ingested `cost_details` are used as sent — [Langfuse Token & Cost Tracking](https://langfuse.com/docs/observability/features/token-and-cost-tracking).
- **[user report]** Gemini 2.5 Flash Lite (2026-02-20): Cloud Billing showed 297,203 output tokens against about 34,800 in `candidatesTokenCount`, an 8.5x gap. That is $12.65 billed against about $1.49 expected over 28 days. The only reply pointed to billing support — [Google AI forum 124448](https://discuss.ai.google.dev/t/bug-gemini-2-5-flash-lite-candidatestokencount-underreports-output-tokens-by-8-5x-vs-actual-billing/124448).
- **[user report]** Gemini 3 Flash preview (2026-03-25): about $0.001 expected and about $0.05 billed per call (about 50x). `total_token_count` exceeded prompt plus candidates by 2,298 tokens, and by 5,800 to 15,000 on longer prompts. The reporter suspects thinking tokens that the deprecated SDK does not report (a hypothesis) — [Google AI forum 135886](https://discuss.ai.google.dev/t/gemini-3-flash-preview-billing-50x-higher-than-expected-hidden-thinking-tokens-not-reported-by-deprecated-sdk/135886).
- **[vendor doc]** Datadog's cost per request is an estimate from public pricing and annotated token counts. Unsupported providers show as unavailable until costs are supplied by hand — [Datadog LLM Obs cost](https://docs.datadoghq.com/llm_observability/monitoring/cost/).
- **[provider postmortem]** Anthropic's 2026-04-23 postmortem: a bug at the intersection of Claude Code's context management, the API and extended thinking drained subscribers' usage limits faster than expected. Anthropic reset limits for all subscribers — [Anthropic engineering](https://anthropic.com/engineering/april-23-postmortem); [InfoQ](https://infoq.com/news/2026/05/anthropic-claude-code-postmortem).

**P5. Lost spans (crashes, serverless, outages)**
- **[vendor doc]** Langfuse: tracing runs in the background, and "If you do not flush the client, you may lose events" in serverless or short-lived processes — [Langfuse: AWS Lambda and serverless](https://langfuse.com/faq/all/aws-lambda-and-serverless-functions); [Langfuse queuing and batching](https://langfuse.com/docs/observability/features/queuing-batching). A Discord thread traced a missing JS trace to a missing flush — [Langfuse Discord](https://discord.langfuse.com/m/1280385304037167104).
- **[user report / vendor guide]** Fragmented traces (spans that exist but aren't linked) and missing spans are listed as common LangChain/LangGraph problems: concurrent tasks detach from their parent span — [Last9 troubleshooting](https://last9.io/blog/troubleshooting-langchain-langgraph-traces-issues-and-fixes).

**P6. Tracing overhead, and a proxy in the critical path**
- **[vendor claim]** Helicone's benchmark over 500 requests: median 2.87 s direct against 2.90 s through Helicone, and p90 3.27 s against 3.29 s — [Helicone latency FAQ](https://docs.helicone.ai/faq/latency-affect). Helicone offers async logging that "completely removes Helicone from your critical path" — [Helicone availability](https://docs.helicone.ai/references/availability).
- **[third-party, anecdotal]** Practitioners report 40 to 120 ms of p50 proxy overhead, and call an observability layer taking down inference "an unacceptable failure mode" — [Enterprise DNA Helicone review](https://enterprisedna.co/resources/blog/practitioner-helicone-review).
- **[user report]** "Unexpected latency in minimal Deep Agent setup + confusing @traceable runs" — [LangChain forum](https://forum.langchain.com/t/unexpected-latency-in-minimal-deep-agent-setup-create-deep-agent-confusing-traceable-runs/3249).

**P7. Vendor lock-in, proprietary schemas, and the burden of self-hosting**
- **[competitor claim]** LangSmith's native SDK is LangSmith-specific (OTel ingestion reduces lock-in). LangSmith SaaS caps retention at 180 days — [Langfuse vs LangSmith](https://langfuse.com/compare/langsmith). LangSmith self-hosting is Enterprise-only — [OpenObserve](https://openobserve.ai/blog/langsmith-alternatives.md).
- **[third-party]** The schemas diverge: Arize Phoenix uses OpenInference (`llm.*`) and needs a translation layer. OpenLLMetry still emits the deprecated `gen_ai.prompt`/`gen_ai.completion`. Langfuse maps `gen_ai.*` onto its own model — [DEV/azena.ai, 2026-07-16](https://dev.to/azena-ai/opentelemetrys-genai-semantic-conventions-are-not-stable-yet-heres-what-actually-shipped-in-2026-3mke).
- **[vendor doc]** Self-hosting Langfuse needs web and worker containers plus PostgreSQL, Redis/Valkey, ClickHouse and S3/blob storage. Docker Compose is "Single VM without high availability, scaling, or backups" — [Langfuse self-hosting](https://langfuse.com/self-hosting). Langfuse's OTLP endpoint accepts traces only, with no gRPC — [Pydantic](https://pydantic.dev/articles/best-langfuse-alternatives.md).

**P8. PII in traces**
- **[vendor doc]** Langfuse masking runs client-side before sending. Self-hosted server-side masking is a "safety net", and by default an event is processed unmasked if the callback fails (fail-open) unless fail-closed is set — [Langfuse masking](https://langfuse.com/docs/observability/features/masking); [Langfuse data masking (self-hosting)](https://langfuse.com/self-hosting/security/data-masking).
- **[vendor doc]** Grafana's sanitizer does not scan generated text. LangSmith's gateway does not redact provider responses, so PII in model output reaches traces — [Grafana PII redaction](https://grafana.com/docs/grafana-cloud/machine-learning/ai-observability/privacy-and-security/pii-and-secrets-redaction/); [LangSmith gateway redaction](https://docs.langchain.com/langsmith/llm-gateway-redaction.md).
- **[vendor-authored opinion]** Datadog's Sensitive Data Scanner runs after the data has reached Datadog and is a separately priced product. Observability vendors are GDPR processors (DPA, minimisation under Art. 5(1)(c)) — [Grepture](https://grepture.com/blog/llm-observability-logging-pii).
- **[user report]** Langfuse community requests for PII and PCI masking — [langfuse discussion #9264](https://github.com/orgs/langfuse/discussions/9264); [#3402](https://github.com/orgs/langfuse/discussions/3402).

**P9. Traces that are too noisy to read, duplicated or double-counted**
- **[vendor doc]** Arize: agents chain "dozens—sometimes hundreds or even thousands—of operations… nearly impossible to trace an agent's behavior by manually inspecting individual spans" — [Arize agent observability](https://arize.com/docs/ax/observe/agents).
- **[user report]** About 7 extra traces per request after wrapping a LangGraph graph with `@traceable` — [LangChain forum](https://forum.langchain.com/t/unexpected-latency-in-minimal-deep-agent-setup-create-deep-agent-confusing-traceable-runs/3249). "All traces jumbled up and it was very hard to understand" — [Arize community](https://community.arize.com/x/phoenix-support/msg_p8xtELIPRWgW/how-to-instrument-a-langgraph-workflow-for-clear-t).
- **[user report]** Strands Agents SDK counted token and cost attributes twice, on the chat child spans and again on the parent agent span — [strands-agents/sdk-python#1267](https://github.com/strands-agents/sdk-python/issues/1267).

**P10. No way to stop a run mid-flight at a budget**
- **[user report]** The Claude Code #15909 reporter asked for "Maximum 3 retries for any single command" and loop-breaking — [GitHub #15909](https://github.com/anthropics/claude-code/issues/15909).
- **[practitioner opinion]** "Token budget alerts aren't budget enforcement". The $47k case is used to argue for per-agent caps that terminate before the next call — [DEV waxell](https://dev.to/waxell/the-47000-agent-loop-why-token-budget-alerts-arent-budget-enforcement-389i).
- **[technical analysis]** A check-then-update race lets concurrent requests pass a budget check before spend is written. The proposed fix is an atomic check-and-reserve — [DEV thsky21](https://dev.to/thsky21/rate-limiting-your-llm-api-is-useless-heres-what-actually-protects-you-mmc).
- See also P2: provider budgets alert but don't stop.

**P11. The OpenTelemetry GenAI conventions keep changing**
- **[third-party, checked against releases]** Changes in 2025-2026, per [DEV/azena.ai](https://dev.to/azena-ai/opentelemetrys-genai-semantic-conventions-are-not-stable-yet-heres-what-actually-shipped-in-2026-3mke):
  - Renamed: `gen_ai.system`→`gen_ai.provider.name`, `prompt_tokens`→`input_tokens`, `completion_tokens`→`output_tokens`.
  - Removed: `gen_ai.prompt` and `gen_ai.completion`, replaced by opt-in `gen_ai.input.messages` and `gen_ai.output.messages`.
  - v1.41.0 (2026-04-28): split `invoke_agent` into client and internal spans.
  - v1.42.0 (2026-06-12): moved GenAI to `semantic-conventions-genai`, a repo with no tagged release as of 2026-07-16.
  - Every `gen_ai.*` item is still "Development".
- **[user report]** Strands SDK reports breaking changes in semconv 1.37.0 — [strands-agents#877](https://github.com/strands-agents/sdk-python/issues/877). OpenLLMetry has an open migration issue — [traceloop/openllmetry#3460](https://github.com/traceloop/openllmetry/issues/3460).
- **[vendor doc]** Langfuse: "Semantic Conventions for GenAI attributes on traces are still evolving". Its input/output mapping table lists `gen_ai.prompt`/`gen_ai.completion` as sources — [Langfuse OTel integration](https://langfuse.com/integrations/native/opentelemetry.md); [Langfuse empty trace input/output FAQ](https://langfuse.com/faq/all/empty-trace-input-and-output). Datadog needs `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental` for the newer conventions — [Datadog OTel instrumentation](https://docs.datadoghq.com/llm_observability/instrument/otel_instrumentation/).

**P12. Streaming calls with missing usage (silent zeros)**
- **[user report]** OpenAI-compatible streams carry no token usage unless `stream_options: {"include_usage": true}` is set — [llama-stack#3981](https://github.com/llamastack/llama-stack/issues/3981). **[background, 2024]** OpenLIT estimated streaming tokens with tiktoken because the counts weren't reported — [Show HN: OpenLIT](https://hn.svelte.dev/item/40167461).

**P13. Cost of the observability tool itself**
- **[vendor doc + competitor claims]** Datadog meters "only on the count of LLM spans". Published per-span overage rates conflict across third-party pages ($3.5/10K vs $8–12/10K). Sampling (`DD_LLMOBS_SAMPLE_RATE`) is the main cost lever — [Datadog LLM Obs product](https://datadoghq.com/product/llm-observability); [Pydantic Logfire vs Datadog](https://pydantic.dev/logfire/vs-datadog); [TrueFoundry](https://www.truefoundry.com/blog/datadog-llm-observability-pricing).

### Inferences
- Tracing as such is not the unmet need. Survey adoption is high (see Q3), so a product pitched on "you get traces" competes in a crowded market. The documented gaps are enforcement inside the run (P1, P2, P10), honest cost figures (P4, P12), and attribution (P3).
- P4 runs in both directions: tools over-report (PR #1451) and under-report (#13571), and providers bill tokens that the SDK doesn't show (Gemini threads). Matching any single source of truth (the price table or the response's usage fields) can't settle the cost. Only reconciling against the provider's billing does.
- Many of the loudest incident write-ups (P1) come from vendors selling budget guards, which inflates how often these failures appear online. It does not make the failure mode itself less real: #15909 and the Mandiant case are concrete.

### Gaps
- I found no 2026 Hacker News or Reddit threads with direct practitioner complaints about Langfuse, LangSmith or Phoenix through these searches. Practitioner voice comes mostly from GitHub issues, vendor forums and DEV posts.
- The body of the Langfuse 2025-11-26 cost-reporting incident could not be retrieved, so its cause and size are unknown.
- I found no quantified independent study of tracing SDK overhead for Langfuse, LangSmith or OpenLLMetry in 2025-2026.
- I found no data on how often PII actually leaks into traces. The evidence is vendor guidance and feature requests.

## Key question 2: How often do runaway-cost incidents happen and how big are they, and how far apart are estimated and billed cost?

### Takeaway
No source counts runaway incidents per year. The public record is a list of anecdotes:
- About $50k in under an hour (Mandiant, 2026-09-16, unverified by third parties).
- About 27M tokens over 4.6 h from 300+ identical calls (#15909, 2025-12-31).
- A widely repeated but unverified $47k over 11 days (November 2025).
- A tail of self-reported $200 to $72k cases.

The gap between estimate and bill is better quantified:
- Observability tools: 23% to more than 50% over and 30.8% under in fixed bugs.
- Provider usage fields: 8.5x to about 50x under the billed amount, in single-user Gemini reports.
- Organisations: 89% cannot forecast AI spend within ±10% (Mavvrik 2026).

### Cited Findings

**Runaway incidents, with amounts and dates** (ordered by how well each is evidenced)

| Date | Amount | What happened | Evidence quality | Source |
|---|---|---|---|---|
| Reported 2026-09-16 | about $50,000 in under 1 h, 15,000+ calls | Accounting agent in a runaway loop; also locked the database | IR firm's own case, not independently verified | [Help Net Security](https://www.helpnetsecurity.com/2026/09/16/google-mandiant-enterprise-ai-security-risks-report/); [CSA](https://labs.cloudsecurityalliance.org/research/frontier-ready-daily-20260916/) |
| 2025-12-31 | about 27M tokens, 4.6 h (no dollar figure) | Claude Code sub-agent repeated a failing command 300+ times | Reproducible GitHub issue, labelled "has repro" | [anthropics/claude-code#15909](https://github.com/anthropics/claude-code/issues/15909) |
| November 2025 | about $47,000 over 11 days; weekly cost reportedly $127→$18,400 | LangChain A2A agents in a clarification loop | Self-reported; details conflict; unverified | [techstartups](https://techstartups.com/2025/11/14/ai-agents-horror-stories-how-a-47000-failure-exposed-the-hype-and-hidden-risks-of-multi-agent-systems/); [aggregator](https://github.com/vkorost/state-of-ai-observability-2026/blob/main/reports/Claude%20-%20Runaway%20agent%20cost%20loop%20incidents.md) |
| About 2026 | $72,000 overnight | Misconfigured OpenAI retry loop | From a vendor that sells budget limits; unverified | cited in [aggregator](https://github.com/vkorost/state-of-ai-observability-2026/blob/main/reports/Claude%20-%20Runaway%20agent%20cost%20loop%20incidents.md) |
| Late 2025 | $30,000 | Agent loop, details undisclosed | Second-hand | cited in [aggregator](https://github.com/vkorost/state-of-ai-observability-2026/blob/main/reports/Claude%20-%20Runaway%20agent%20cost%20loop%20incidents.md) |
| 2026 | $6,000 of Claude Code credits overnight; $1,800 over two nights from scheduled runs billed at API rates | Unattended coding-agent sessions | Self-reported, repeated by a blog | [devtoolpicks](https://devtoolpicks.com/blog/ai-agents-runaway-claude-code-bills-overnight-2026) |
| April 2026 | $437 overnight, about 14,000 `list_files` calls | Agent left running overnight | Self-reported | cited in [aggregator](https://github.com/vkorost/state-of-ai-observability-2026/blob/main/reports/Claude%20-%20Runaway%20agent%20cost%20loop%20incidents.md) |
| Late 2025 | $200 overnight | Same API call for 6 h, no loop detection | Self-reported | cited in [aggregator](https://github.com/vkorost/state-of-ai-observability-2026/blob/main/reports/Claude%20-%20Runaway%20agent%20cost%20loop%20incidents.md) |
| Undated (2026) | "$10,000 AWS bill" (title claim) | Amazon Bedrock agent loops | Title only, not read | [AWS Builder Center](https://builder.aws.com/content/3FemiD2KFjeKbKBfOuXWze0ILIF/woke-up-to-a-dollar10000-aws-bill-how-to-stop-runaway-amazon-bedrock-agent-loops-before-they-drain-your-wallet) |
| March–April 2026 | Subscribers' limits drained; limits reset for everyone | Claude Code bugs in context management, the API and extended thinking (not a loop) | Provider postmortem | [Anthropic](https://anthropic.com/engineering/april-23-postmortem) |

**Organisation-level frequency (surveys)**
- **[survey]** Mavvrik/Benchmarkit 2025 (372 organisations, about 70% SaaS or AI-native vendors): 80% miss AI cost forecasts by 25% or more, 24% are off by 50% or more, only 15% forecast within ±10%, and 84% see 6% or more gross-margin erosion — [CFO Dive](https://www.cfodive.com/news/one-in-four-firms-miss-ai-cost-projections-50percent-or-more-survey/760197/); [CIO.com](https://www.cio.com/article/4064319/ai-cost-overruns-are-adding-up-with-major-implications-for-cios.html).
- **[survey]** Mavvrik/Benchmarkit 2026 (396 organisations, surveyed April–May 2026, released 2026-07-29):
  - Only 11% forecast within ±10%.
  - 62% say an unexpected AI cost materially changed a business decision. Of those, 40% escalated to the board, 33% froze spending and 25% delayed or cancelled an initiative.
  - 49% had to reprice AI products.
  - [Channel Insider](https://www.channelinsider.com/ai/mavvrik-state-of-ai-cost-governance/); [CIO Dive](https://ciodive.com/news/mavvrik-AI-cost-overruns-CIO/827130); [WBOC press release](https://www.wboc.com/online_features/press_releases/ai-bill-shock-hits-the-boardroom-40-of-companies-escalated-surprise-ai-costs-1-in/article_96bcba22-8751-5f95-8070-c438f3f66945.html).
  - One outlet gave 3% rather than 11% for the ±10% figure. The 11% from the press release is treated as authoritative here.
- **[analyst prediction]** Gartner (2025-06-25): more than 40% of agentic AI projects will be cancelled by the end of 2027 "due to escalating costs, unclear business value or inadequate risk controls". This is a prediction from a January 2025 poll of webinar attendees — [Gartner](https://www.gartner.com/en/newsroom/press-releases/2025-06-25-gartner-predicts-over-40-percent-of-agentic-ai-projects-will-be-canceled-by-end-of-2027).

**Estimated against billed cost, with numbers**

| Date | Gap | Cause | Source |
|---|---|---|---|
| 2025-11-24 (merged 2025-12-01) | +23% in the example; more than +50% with heavy caching | Langfuse/LangChain/Vertex Gemini: cached tokens not subtracted from modality fields | [langfuse-python#1451](https://github.com/langfuse/langfuse-python/pull/1451) |
| 2026-05-11 (fixed 2026-05-15) | −30.8% per heavily cached Anthropic call ($0.047365 vs $0.068427) | Langfuse OTel ingestion ignored OpenInference cache keys | [langfuse#13571](https://github.com/langfuse/langfuse/issues/13571) |
| 2025-11-26/27 | Unknown | Langfuse incident: "Incorrect cost reporting" for a 24 h window | [Langfuse status](https://status.langfuse.com//incidents/01KB3KSFJ5NJDVSSWWYFNEC6JJ) |
| 2026-11-06 | Not quantified | Langfuse retires inferred tokenization: estimates "can produce incorrect costs" with thinking and caching | [Langfuse changelog](https://langfuse.com/changelog/2026-11-06-retiring-tokenization) |
| 2026-02-20 | Billed 8.5x the reported output tokens; $12.65 vs $1.49 over 28 days | Gemini 2.5 Flash Lite `candidatesTokenCount` under-reports (user claim) | [Google forum 124448](https://discuss.ai.google.dev/t/bug-gemini-2-5-flash-lite-candidatestokencount-underreports-output-tokens-by-8-5x-vs-actual-billing/124448) |
| 2026-03-25 | About 50x ($0.001 vs $0.05 per call); 2.3k to 15k hidden tokens per call | Gemini 3 Flash preview: total exceeds prompt plus candidates; suspected thinking tokens (hypothesis) | [Google forum 135886](https://discuss.ai.google.dev/t/gemini-3-flash-preview-billing-50x-higher-than-expected-hidden-thinking-tokens-not-reported-by-deprecated-sdk/135886) |
| Undated (current doc) | "Slightly exceed" | OpenAI hard-limit enforcement lag | [OpenAI spend limits](https://developers.openai.com/api/docs/guides/spend-limits.md) |
| 2024 [background] | $90 against a $20 hard limit; about $1,000 above a hard limit | OpenAI cap overshoot | [OpenAI community 690388](https://community.openai.com/t/how-monthly-usage-limit-works-hard-limit-fails-to-limit-api-calls/690388); [722967](https://community.openai.com/t/api-charged-1000-above-spending-hard-limit/722967) |

### Inferences
- These incidents are almost all detected after the fact: at billing close, by a dashboard threshold, or because something broke. That matches the aggregator's finding that no documented incident was caught within the first minute. The value of an in-loop guard therefore rests on prevention, not detection.
- The biggest per-incident numbers come from multi-agent or long unattended runs: 11 days, overnight, 4.6 h. A per-run budget only helps if one run boundary covers the whole loop. In the $47k case it would also have to span multiple agents.
- The large gaps between provider usage fields and the bill (8.5x, about 50x) mean a guard that trusts the response's usage fields can be blind to hidden tokens. A dollar cap should be checked against the provider's billing data as well.

### Gaps
- No independent incident database gives the frequency of runaway-loop cost incidents (incidents per 1,000 agents, or per year).
- The $47k, $72k, $30k and $6k figures have no verified primary sources.
- No 2025-2026 study systematically compares observability-tool cost totals against provider invoices across many customers. Every gap figure here comes from a single case or report.
- The Mavvrik full reports are behind a form, so their methodology could not be verified.

## Key question 3: Which problems are the most severe and the most frequent?

### Takeaway
Ranked by severity and frequency together, from the evidence above:
1. Unpredictable cost with no attribution (survey-backed, most widespread).
2. No enforcement inside the run (highest cost per incident).
3. Estimates that differ from the invoice (frequent, 20–50% tool errors, up to 50x provider-side).
4. Unreadable, fragmented or double-counted traces.
5. Semantic-convention churn.
6. PII in traces (high stakes, little frequency data).
7. Lost spans.
8. Lock-in and self-hosting burden.
9. Overhead, and the observability tool's own cost.

Counter-evidence: agent builders rank quality (32%) and latency (20%) above cost as blockers to production.

### Cited Findings
- **[survey]** LangChain State of Agent Engineering (1,340 responses, 2025-11-18 to 2025-12-02):
  - 57.3% have agents in production.
  - 89% have observability and 62% have detailed step-level tracing. Among teams in production the figures are 94% and 71.5%.
  - Top blocker is quality (32%), then latency (20%). Security is 24.9% at companies with 2,000+ staff.
  - "Cost is less frequently cited as a concern than in previous years."
  - [LangChain](https://langchain.com/state-of-agent-engineering)
- **[survey]** Frequency of forecasting failure: only 11% forecast within ±10% (2026), and 62% had a cost surprise that changed a decision — [Channel Insider](https://www.channelinsider.com/ai/mavvrik-state-of-ai-cost-governance/). Attribution: 43% by customer and 22% by transaction — [CloudZero](https://cloudzero.com/press-releases/20260212). Agentic workloads appear in cost reporting at only 36% of companies — [Diginomica](https://diginomica.com/tokenomics-ai-bill-shock-goes-mainstream-key-cost-driver-becomes-task-complexity).
- **[IR firm]** Severity per incident: about $50k in under an hour — [Help Net Security](https://www.helpnetsecurity.com/2026/09/16/google-mandiant-enterprise-ai-security-risks-report/).
- **[analyst]** Severity at project level: escalating costs are one of three named reasons more than 40% of agentic projects will be cancelled by 2027 — [Gartner](https://www.gartner.com/en/newsroom/press-releases/2025-06-25-gartner-predicts-over-40-percent-of-agentic-ai-projects-will-be-canceled-by-end-of-2027).
- **[vendor admission]** How often cost estimates are wrong: the main OSS vendor retired inferred costs on 2026-11-06, after multiple cache-related cost bugs in 2025-2026 — [Langfuse changelog](https://langfuse.com/changelog/2026-11-06-retiring-tokenization); [#1451](https://github.com/langfuse/langfuse-python/pull/1451); [#13571](https://github.com/langfuse/langfuse/issues/13571).
- Ranking table. "Frequency" and "severity" are judgements drawn from the cited evidence above:

| Rank | Problem | Frequency evidence | Severity evidence |
|---|---|---|---|
| 1 | P3 attribution and forecasting (org level) | Surveys: 89% miss ±10%; 57% can't attribute by customer; 64% leave agentic workloads out of cost reporting | Board escalations (40% of the 62%), freezes, repricing (49%) |
| 2 | P1/P2/P10 no in-loop enforcement | Recurring anecdotes 2025-2026; provider docs confirm budgets only alert | $50k/h; $47k (unverified); 27M tokens |
| 3 | P4/P12 estimate ≠ invoice | Repeated bugs in Langfuse plus vendor retreat; several Gemini threads | 23–50% (tools); 8.5–50x (provider fields, single users) |
| 4 | P9 noisy, duplicated or double-counted traces | Arize docs, LangChain and Arize forums, Strands issue | Slows debugging; double-counting corrupts cost totals |
| 5 | P11 semantic-convention churn | Renames and a repo move within 2026; all fields Development; backends disagree | Breaks dashboards and content display; rework for instrumentation |
| 6 | P8 PII in traces | Feature requests; vendor docs flag gaps in output redaction | Compliance exposure (GDPR, HIPAA, PCI) |
| 7 | P5 lost spans | Vendor FAQs (serverless flush) | Gaps exactly where a crash needs explaining |
| 8 | P7 lock-in and self-hosting burden | Competitor comparisons; Langfuse's 4-service stack | Migration cost, retention caps |
| 9 | P6/P13 overhead and tool cost | Vendor benchmark shows about 1% added latency; anecdotal 40–120 ms; pricing complaints come from competitors | Usually small; matters for latency-critical paths |

### Inferences
- The most frequent problem is organisational (forecasting and attribution across teams and months). The most severe single incidents are per-run (loops). A per-run guard addresses severity directly but only touches frequency indirectly.
- Because quality outranks cost as a blocker in the LangChain survey, a cost-guard product will land best where it is framed as part of debugging ("which step went wrong") as well as spend control.

### Gaps
- No survey ranks the specific observability pain points (lost spans, overhead, semantic-convention churn, noise) against each other. Ranks 4 to 9 are judgements from qualitative evidence.
- The LangChain report gives no percentage for cost as a blocker.

## Key question 4: Does agent-tracer solve, partly solve or miss each problem?

### Takeaway
agent-tracer directly targets the highest-severity gap: per-run enforcement inside the loop, with zero dollar overshoot in its own tests. It also has good answers for lost spans, PII, lock-in, overhead, streaming zeros and double-counting. It only partly addresses cost-against-invoice accuracy: Anthropic-only prices, and reconciliation never run against a live API. It also only partly handles trace readability and semantic-convention churn. It misses the most frequent problem, organisation-level attribution and forecasting: no per-user, per-customer or per-day budgets, no metrics, and no budget shared across processes. Every result so far is from scripted models, not production.

### Cited Findings
(All agent-tracer claims are **[product doc]**: the project's own statements and measurements, not independently verified.)

| Problem | Verdict | What agent-tracer does (cited) | What it would take to close the gap |
|---|---|---|---|
| P1 runaway loops | **Addresses (in-process)** | A guard runs before every model and tool call. `repeated_calls` (default 4) fingerprints tool, arguments **and result**: it blocks once with `ToolBlocked`, then stops. It also enforces `steps`, `seconds` and `usd` limits — [README "The guard"](/home/ubuntu/Companies/Projects/agent-tracer/README.md). 10 of 10 scripted runaways were stopped, including tool-loop, error-loop (the #15909 pattern), ping-pong and growing-context — [RESULTS §2](/home/ubuntu/Companies/Projects/agent-tracer/RESULTS.md). | Validate on real models, not only the scripted one. Add a budget shared across agents and processes, since the $47k case was a multi-agent A2A loop and budgets today are per `run` block in one process. |
| P2 provider budgets only alert | **Addresses for wrapped code** | The dollar limit is enforced locally before the call, with no propagation lag. A worst-case reservation gave zero overshoot in its tests ([README "The guard"](/home/ubuntu/Companies/Projects/agent-tracer/README.md); [RESULTS §2](/home/ubuntu/Companies/Projects/agent-tracer/RESULTS.md)). | Leaked keys and unwrapped callers still need provider hard limits. The docs should say so. |
| P10 can't stop mid-flight | **Addresses, with limits** | `stop`, `downgrade` (once) and `pause` (an `ask` callback) actions. `RunStopped` is a `BaseException`, so the agent's `except Exception` can't swallow it. Every guard action becomes a span — [README "The guard"](/home/ubuntu/Companies/Projects/agent-tracer/README.md). | It cannot cancel a call already in flight: the time limit lets it finish. Pause is synchronous, with no resumable suspended run ([Departures #7](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). Cost of the guarantee: the median reservation is 33x the actual call cost, and 2 of 11 healthy runs were stopped (near-the-budget, polling-same-answer) ([RESULTS §2](/home/ubuntu/Companies/Projects/agent-tracer/RESULTS.md)). Narrowing the reservation would need `count_tokens=`, a lower `max_tokens`, or output-size priors per agent. |
| P3 per-run / per-user / per-customer attribution | **Partly** | Per-run: cost on every span, run totals, run id mapped to `langfuse.session.id`, and a runs index with cost against the limit ([README "What a span carries", "Where spans go", "The viewer"](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). The ledger also says "4.9x the median of this agent's other 5 runs" ([README Quick start](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). **Not built:** budgets per customer or per day, and OTel metrics ([Departures #10](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). A grep of `tracer.py`/`guard.py` found no user, customer or tenant field. | Add first-class `user`/`customer`/`tenant` run attributes, mapped to Langfuse `userId` and tags. Add aggregation by those keys in the viewer, and a shared budget store (SQLite or Redis, atomic check-and-reserve) for per-customer and per-day caps across processes. Emit OTel metrics (token and cost counters) for FinOps tools. |
| Org-level forecasting (Mavvrik) | **Misses** | Out of scope: it is a per-run library with a local viewer and no time-series view. | Metrics export, daily rollups and trends, and a reconciled monthly total. |
| P4 estimate ≠ invoice | **Partly** | Dated price table covering cache read, 5m/1h cache writes, long-context tiers, batch, US residency, fast mode and server-tool fees. Unknown is never guessed, and an unpriced model stops a dollar-budgeted run. OpenRouter's own exact cost is used. Cost is pushed into Langfuse `cost_details`, which bypasses Langfuse's own inference (the #13571 bug class) ([README "Cost", "Where spans go"](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). Reasoning tokens are recorded. For Gemini, `thoughts_token_count` is added to output (`costs.py`, lines 76–80). **But:** only Anthropic rows exist, and OpenAI and Gemini costs are "unknown" ([Departures #8](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). Cost accuracy is "not measured", and `reconcile.py` "has not run against the live APIs" ([RESULTS §4](/home/ubuntu/Companies/Projects/agent-tracer/RESULTS.md)). | Run `reconcile.py` against live Anthropic and OpenAI usage and cost APIs and publish the gap. Add OpenAI and Gemini rows. For Gemini, cross-check `total_token_count` against prompt plus candidates plus thoughts and flag hidden tokens: the code reads `thoughts_token_count` but the grep shows no `total_token_count` check, so the March 2026 hidden-token pattern would go unnoticed. Add a billing-API backstop for the guard. |
| P12 streaming zero usage | **Addresses** | "A stream that ends with no usage is an error, never a silent zero". Usage is read from the final message or from the last chunk with `include_usage` ([README "More control"](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). | — |
| P5 lost spans | **Addresses (measured by the project)** | A write-ahead `DiskSpool` appends every span as it ends and sends from disk with a checkpoint, at-least-once. 0 lost against 243 of 1,001 (10 s outage), 2,441 of 5,001 (long outage) and 87 of 599 (killed process) for the SDK batch processor ([RESULTS §3](/home/ubuntu/Companies/Projects/agent-tracer/RESULTS.md); [README "Where spans go"](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). | The root span is lost in a crash (the run is shown as "unfinished"). One spool directory per process, so multi-worker servers need one each. Serverless has ephemeral disks. Measured only against a stand-in backend. |
| P6 overhead / proxy SPOF | **Addresses** | In-process with no proxy. Spans, guard and spool add about 0.1 ms median and 0.26 ms p99 per model call; fsync adds about 0.6 ms ([RESULTS §1](/home/ubuntu/Companies/Projects/agent-tracer/RESULTS.md)). | Measured on one laptop with a stub. Python only. |
| P7 lock-in / self-host burden | **Mostly addresses** | Plain OTel spans with GenAI names. Export to Langfuse, Jaeger, Phoenix or any OTLP backend. A local viewer reads JSONL with no database ([README intro, "Where spans go", "The viewer"](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). | Cost and budget live in `agent_tracer.*` because the conventions define no cost field ([Departures #3](/home/ubuntu/Companies/Projects/agent-tracer/README.md)), so other backends won't show cost natively. Phoenix uses OpenInference `llm.*`, and its rendering of these `gen_ai.*` spans is unverified. Langfuse itself is "not yet checked" ([Departures #11](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). The viewer has no login and is single-host. |
| P8 PII in traces | **Addresses (client-side)** | Content is off by default. When captured it is masked before it is attached, including output messages and the local ledger. Maskers: `redact` (emails, secrets, bearer tokens, Luhn-checked cards, phones), `drop_keys`, `sizes_only`, `chain` ([README "What a span carries"](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). This covers the model-output gap that Grafana and LangSmith leave. | Regex is a "safety net" in the project's own words. It does not catch names or addresses (no NER), and run-file retention and deletion are not described. |
| P9 noisy / duplicated traces | **Partly** | One span per model or tool call (explicit decorators, no auto-patching). It never registers a global TracerProvider, to avoid duplicates and double-counted cost, and cost is only written on its own spans ([README "Other SDKs' spans"](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). The ledger collapses repeats (`search ×3`), each run gets a one-line verdict, the timeline has a cost pen, and state diffs are recorded ([README "Reading a run back", "The viewer"](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). | Not tested at the scale of thousands of spans or runs (the viewer re-reads a JSONL folder). No search across span content. No sampling. |
| P11 semantic-convention churn | **Partly** | All names live in `semconv.py` and track `semantic-conventions-genai` as of 2026-11-20 (already applied: `cache_write`, `generate_content`, the `conversation.id` rule) ([README "What a span carries", Departures #1–2](/home/ubuntu/Companies/Projects/agent-tracer/README.md)). | No dual emission and no version pin: the grep found no `OTEL_SEMCONV_STABILITY_OPT_IN`. Backends that still map `gen_ai.prompt` (the Langfuse FAQ table) or `llm.*` (Phoenix) may not show content. Content is JSON strings rather than structured values (Departures #2). It would need an opt-in compatibility mode and contract tests per backend. |
| P13 observability tool's own cost | **Addresses (by design)** | Local files and a local viewer, with no per-span metering. | — |
| Leaked key / external abuse ("denial of wallet") | **Misses** | Only guards code wrapped in `at.run`. | Out of scope. Point users to provider hard limits. |

### Inferences
- agent-tracer's strongest match with the evidence is P1/P2/P10. It enforces in the loop what provider budgets ("Spend alerts do not enforce a cap") and dashboards don't. Its 21-scenario runaway test covers the documented failure shapes: identical failing retries (#15909), multi-agent ping-pong, contexts that keep growing.
- Its biggest credibility gap against the evidence is P4. The market's sharpest cost bugs involve caching and thinking tokens on Gemini and OpenAI-style counting, and those are exactly the providers agent-tracer leaves "unknown". Its reconciliation has never been run. Publishing even one live Anthropic reconciliation would turn its "dollar cap" claim from asserted into measured.
- Its biggest market-fit gap is P3. The most frequent survey-reported pain is attribution by customer and transaction and forecasting over months. agent-tracer stops at the run, and its own Departures #10 lists per-customer and per-day budgets as not built.
- The worst-case reservation (33x median) is the trade-off behind zero overshoot. Teams with tight budgets will see early refusals, so the downgrade and pause paths and `count_tokens=` matter in practice.

### Gaps
- No independent or production use of agent-tracer exists yet. All its numbers come from a scripted model on the author's machines ([RESULTS](/home/ubuntu/Companies/Projects/agent-tracer/RESULTS.md)).
- Whether Langfuse Cloud and Phoenix render agent-tracer's spans and costs correctly has not been verified ([Departures #11](/home/ubuntu/Companies/Projects/agent-tracer/README.md)).
- Whether agent-tracer's Gemini usage parsing would catch the hidden tokens of the March 2026 thread is an inference from a grep of `costs.py`, not a test.
