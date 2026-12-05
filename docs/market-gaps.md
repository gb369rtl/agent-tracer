# Market gaps closed, with the evidence

On 2026-12-01 agent-tracer was pointed at the coding agents people already use (Claude Code first, then Codex). This
file lists each gap users report that no product serves well, what agent-tracer now does about it, and what is still
open. The evidence is from the research notes of 2026-12-01; every claim has its source.

## 1. Claude Code sessions in the viewer, counted correctly

**The gap.** Users want to see where coding-agent usage goes, per session and per subagent, and the trackers they use
miscount it:

- ccusage counted Codex subagent sessions 91 times over, because subagent rollouts replay the parent's usage
  ([ccusage#950](https://github.com/ccusage/ccusage/issues/950)), and some days 10 to 20 times
  ([ccusage#1434](https://github.com/ccusage/ccusage/issues/1434)); Claude Code's own `/cost` once doubled usage
  ([claude-code#5904](https://github.com/anthropics/claude-code/issues/5904)).
- Claude Code removed `subagentStatusLine`, "the only place ... a user could see, per running subagent ... what it has
  spent so far" ([#109446](https://github.com/anthropics/claude-code/issues/109446)); per-subagent usage requests were
  closed ([#48040](https://github.com/anthropics/claude-code/issues/48040), [#22625](https://github.com/anthropics/claude-code/issues/22625)).
- Phoenix priced claude-opus-5-5 at claude-opus-5's rates by prefix ([phoenix#16402](https://github.com/Arize-ai/phoenix/issues/16402)).
- A cache-lifetime change raised cache-creation costs 20 to 32%, proven by hand from session JSONL
  ([#46829](https://github.com/anthropics/claude-code/issues/46829)).
- Subscription users see $0 where a cap counts dollars ([#85400](https://github.com/anthropics/claude-code/issues/85400)),
  and a key in the environment silently billed one Max subscriber $1,800+
  ([claudeissues #37686](https://claudeissues.com/issue/37686-claude-p-suggested-to-max-subscriber-caused-unintended-api-billing-1-800-in-two)).
- About 600 secrets were found in one developer's transcripts
  ([DEV](https://dev.to/rentierdigital/i-spent-25-years-avoiding-malware-claude-code-stored-600-of-my-secrets-anyway-3e2j));
  write-time redaction is requested ([claudeissues #50014](https://claudeissues.com/issue/50014-feature-secret-scrubbing-and-rotation-for-session-logs-claude-projects-jsonl)).

**What agent-tracer does.** `agent-tracer import claude-code`, and the same import in the browser on the site (drop
`~/.claude/projects`; nothing is uploaded): each session a run, each subagent a run under it, every response and tool
call a span. Each response counted once (split lines, copies in resumed sessions, replays in subagent files); the
Agent tool's last-request totals never added; cache writes priced by lifetime; fast mode; exact model ids, unknown
never $0; who paid (plan-billed shown as the API-equivalent price, never $0); secrets masked by default. See the
README, [Claude Code sessions](../README.md#claude-code-sessions).

**Still open.**
- The transcripts do not say which credential paid; the user says it (`--billing`), or the guard records it (below).
- The format is not a documented interface. The rules are tested on made-up transcripts in the observed format, not
  on real sessions (this build may not read a real `~/.claude`); a format change can break them.
- Advisor-tool iterations (`usage.iterations`, priced under their own model by ccusage since 2026-11) are not split out.
- Secret patterns are a safety net: a secret of a shape not listed is not caught.

## 2. A guard that stops an interactive coding-agent session

**The gap.** Nothing stops a single interactive Claude Code session at a budget, or breaks a loop of one command:

- Loop non-termination is the second largest bug class among about 200 open Claude Code bugs
  ([#30150](https://github.com/anthropics/claude-code/issues/30150)); loop reports are closed "not planned":
  [#35166](https://github.com/anthropics/claude-code/issues/35166) ($500+ over several hours, asking it to "detect
  repeated/looping request patterns and automatically stop"), [#19699](https://github.com/anthropics/claude-code/issues/19699),
  [#63863](https://github.com/anthropics/claude-code/issues/63863), [#72417](https://github.com/anthropics/claude-code/issues/72417),
  [#4277](https://github.com/anthropics/claude-code/issues/4277).
- Recursive subagents: 50+ levels, 1.2M tokens in 30 minutes ([#68619](https://github.com/anthropics/claude-code/issues/68619)).
- `--max-budget-usd` is print-mode only and overshot about 8x in a test
  ([#85400](https://github.com/anthropics/claude-code/issues/85400), [linuxjedi](https://linuxjedi.co.uk/when-the-docs-fall-short-investigating-claude-codes-budget-cap/));
  gateways cap per key or person per day ([Claude apps gateway](https://code.claude.com/docs/en/claude-apps-gateway-spend-limits.md));
  hooks receive no cost ([#11008](https://github.com/anthropics/claude-code/issues/11008)).
- An API key in the environment billed a Max subscriber $1,800+
  ([claudeissues #37686](https://claudeissues.com/issue/37686-claude-p-suggested-to-max-subscriber-caused-unintended-api-billing-1-800-in-two),
  [#91777](https://claudeissues.com/issue/91777-claude-p-silently-bills-a-project-env-anthropic-api-key-while-a-valid-subscripti)).

**What agent-tracer does.** `agent-tracer guard install` adds hooks (shown as a diff, asked first, `uninstall` reverses
it): per-session limits on API-equivalent dollars, tokens and model calls, read from the session's own transcript and
its subagents'; the same failing call refused after N identical results and the session stopped if asked again; a cap
on subagent nesting; a warning at session start when an API credential in the environment can bill the session; the
limits told to the agent at session start ([#81691](https://github.com/anthropics/claude-code/issues/81691)). Its
refusals are marked in the transcript, so the viewer shows a stopped session as stopped. See the README,
[The guard for Claude Code](../README.md#the-guard-for-claude-code).

**Still open.**
- Hooks act at tool calls and prompts: a reply being written, or a turn with no tool call, cannot be cut short, and the
  transcript lags the conversation, so a limit can be passed by the calls in flight.
- Not run against a real Claude Code session in this build (the brief forbids running the installed `claude`); it is
  tested with the documented hook JSON. The wording Claude Code puts around a hook's refusal in the transcript is not
  documented; the guard's own marker inside it is what the importer looks for.
- A limit as "% of the 5-hour window" for plan users needs the plan's own usage figures; see the usage-limit explainer.

## 3. Waste and loop verdicts, with what each cost

**The gap.** Users do this forensics by hand: retry storms (~$3,140) and repeated file reads (~$1,610) in a $14,502
month ([DEV, a vendor's post](https://dev.to/getburnd/i-lost-14502-to-claude-code-in-one-month-heres-the-autopsy-1n1n));
a cache-lifetime regression proven from session JSONL ([#46829](https://github.com/anthropics/claude-code/issues/46829));
cache expiry cost ([#66115](https://github.com/anthropics/claude-code/issues/66115)); hidden background calls making up
22.7% of requests ([#86879](https://github.com/anthropics/claude-code/issues/86879)). Claude Code's own `/usage`
recommendations cover its sessions only, in rows of 10% or more ([costs doc](https://code.claude.com/docs/en/costs.md)).

**What agent-tracer does.** Each imported session is checked for retry storms, loops, repeated reads, idle cache
expiry and many subagents; each finding says what it cost in tokens and dollars (estimates say "about"), under the
run's verdict, in the index, in `agent-tracer show`, and across runs with `agent-tracer waste`.

**Still open.**
- Near-duplicate searches (47 greps in one session, per the same post) and hidden background calls (agent summaries,
  #86879) are not looked for: the transcript does not mark background calls.
- The thresholds (3 repeats, 10,000 tokens, 5 subagents) are judgements, not measured against real sessions.

## 4. Where a plan's usage limit went

**The gap.** The loudest demand in the space: [#16157](https://github.com/anthropics/claude-code/issues/16157) (697
reactions, 1,502 comments), [#38335](https://github.com/anthropics/claude-code/issues/38335) (476: "the usage limit is now
hit within 1-2 hours instead of the usual full 5-hour window", "jumps from 21% to 100% usage on a single prompt"),
[#45756](https://github.com/anthropics/claude-code/issues/45756), [#41930](https://github.com/anthropics/claude-code/issues/41930);
requests for usage data a tool can read ([#13585](https://github.com/anthropics/claude-code/issues/13585),
[#21943](https://github.com/anthropics/claude-code/issues/21943)); Codex's per-token limit cost "jumped ~10-20x", proven
from its session logs ([openai/codex#28879](https://github.com/openai/codex/issues/28879)). `/usage` keeps no history
beyond its window; ccusage's blocks are "not accurate" ([ccusage#483](https://github.com/ccusage/ccusage/issues/483)).

**What agent-tracer does.** For sessions not billed to an API key: 5-hour windows and weeks with each prompt's share
(subagents counted to the prompt that started them), days flagged when the price per prompt or the cache-write share
jumps; and, with `agent-tracer statusline` recording Claude Code's own `rate_limits`, the share of the window per
API-equivalent dollar by day, flagged when it jumps. On the costs page (site included) and `agent-tracer limits`.

**Still open.**
- How the plan weighs tokens is not published; shares are by API-equivalent price, which may not be how the plan counts.
- Windows from transcripts alone are approximations of Claude's; only the status line's `resets_at` gives the real ones,
  and only for sessions run with it. Usage from other devices or claude.ai is not in these files.
- Codex's own `rate_limits` events (in its rollouts) are read with Codex sessions (section 6).

## 5. A local MCP server over the session's own spend, and a Claude Code plugin

**The gap.** "Claude Code knows exactly how much of the subscription is left, how many tasks are running, and what each
of them has spent. The model doing the planning knows none of it" ([#81691](https://github.com/anthropics/claude-code/issues/81691));
"Agents cannot query their own token consumption" ([#10388](https://github.com/anthropics/claude-code/issues/10388), closed).
The MCP servers of Logfire, Langfuse, Phoenix, Braintrust and LangSmith need their vendor's backend; ccusage's reports
daily and monthly totals only ([ccusage MCP](https://www.mintlify.com/ryoppippi/ccusage/advanced/mcp-server)); query
tools that aggregate beat span dumps ([Pydantic](https://pydantic.dev/articles/observability-tools-agents-want)).

**What agent-tracer does.** `agent-tracer-mcp` (stdio, `uvx --from git+...`, no install step): `budget_left`,
`loop_suspects`, `spend_by_subagent`, `session_summary`, `recent_sessions`, read-only over local files, no model, no
sampling. A Claude Code plugin bundles it with the guard's hooks and a skill; the README gives the checked
configuration for Codex, Cursor, Gemini CLI and Antigravity.

**Still open.**
- `claude plugin validate .` passes (2026-12-05). Only a submission to the plugin directory (`--profile directory`) would
  also need a `LICENSE` and an icon, which this repository does not have; neither is added here (the licence is the
  owner's choice).
- `mcp` is an optional extra, not a core dependency: the guard's hooks run on every tool call and the plain
  `pip install agent-tracer` stays light, so the uvx command adds it with `--with "mcp>=2.3.0"` (22 packages without it,
  45 with, as `uvx` installed them) and `agent-tracer-mcp` says how to get it when it is missing.
- The MCP server reads Claude Code's sessions only.

## 6. Codex sessions: imported, counted correctly, and guarded

**The gap.** The coding agent with the second largest demand has the same gaps as Claude Code, and its usage trackers have
a worse accounting record:

- ccusage counted Codex subagent sessions 91 times over, because a subagent's rollout begins with its parent's history,
  usage included ([ccusage#950](https://github.com/ccusage/ccusage/issues/950)), and some days 10 to 20 times
  ([ccusage#1434](https://github.com/ccusage/ccusage/issues/1434)).
- "Rate-limit cost per token jumped ~10-20x since June 16, draining the 5h budget in 2-3 prompts" (364 reactions), proven
  by the reporter from Codex's `token_count` and `rate_limits` events ([openai/codex#28879](https://github.com/openai/codex/issues/28879));
  "Burning tokens very fast" (284 reactions, 630 comments, [#14593](https://github.com/openai/codex/issues/14593));
  "Show global usage and reset time for 5h/weekly guardrails" (140 reactions, [#1986](https://github.com/openai/codex/issues/1986)).
- Cost allocation by team or cost centre is requested ([#7821](https://github.com/openai/codex/issues/7821), [#19897](https://github.com/openai/codex/issues/19897)).
- Nothing limits an interactive Codex session at a budget or breaks a loop. Codex has hooks now, and the docs say a
  `PreToolUse` hook can deny a call ([hooks](https://learn.chatgpt.com/docs/hooks)); the notes of 2026-12-01 could not
  confirm that from the docs alone, so it was checked against the current reference before building (read 2026-12-01:
  `hookSpecificOutput.permissionDecision: "deny"`, or exit 2).

**What agent-tracer does.** `agent-tracer import codex`, and the same import in the browser on the site (drop
`~/.codex/sessions`, alone or with Claude Code's folder): each rollout a run, each subagent a run under it. A request is
counted when the running total advances, so a repeated `token_count` adds nothing; a fork's or subagent's replay of its
parent's history is matched against the parent's rollout and not counted again; cached input at the cache price; an
unpriced model or service tier unknown, never $0; shell tools as `Bash` with their exit codes, so retry storms and loops
are found; secrets masked. `rate_limits` are kept and `agent-tracer limits` sets them against the work. The guard runs
as Codex hooks: `agent-tracer guard install --agent codex` (dollar, token and call limits from the rollout, the
block-then-stop loop rule, the API-key warning). See the README, [Codex sessions](../README.md#codex-sessions) and
[The guard for Codex](../README.md#the-guard-for-codex).

**Still open.**
- The rollout format is not a documented interface and was learned from ccusage's notes and Codex's hook docs, not from a
  real `~/.codex` (this build must not read one): the rules are tested on made-up rollouts. A format change can break them.
- The requests of a remote compaction (`token_usage_record` items) are not counted; `.jsonl.zst` rollouts and the older
  layout without `session_meta` are not read.
- A fork or subagent whose parent's rollout is not among the files may be counted twice for the replayed history (the
  import says so).
- Codex's hooks do not say which subagent a call came from, so subagent nesting cannot be capped.
- The docs do not say whether `continue: false` ends Codex's turn, and `PreToolUse` cannot send it; a stop is every
  further tool call denied, `PostToolUse` `continue: false`, and the next prompt blocked. Codex was not run to see more.
- Hooks must be reviewed and trusted in Codex (`/hooks`) before they run; `guard install` cannot do that for the user.
- The MCP server (section 5) reads Claude Code's sessions only.

## 7. A team's rollup with no service

**The gap.** Several developers on several machines and two coding agents, and no one can say what a repository or a
branch costs without running a stack:

- ccusage's multi-device tracking has been open since 2025-06-30 ([ccusage#222](https://github.com/ccusage/ccusage/issues/222));
  "unified usage stats across machines" was closed in February 2026 ([claudeissues #15434](https://claudeissues.com/issue/15434-feature-request-unified-usage-stats-across-machines-and-claude-interfaces));
  cross-machine `/insights` was requested ([#44455](https://claudeissues.com/issue/44455-cross-machine-insights-support-reading-from-multiple-usage-data-sources)).
- A team of about 100 developers asked for the branch on every event, "to attribute sessions, cost and activity to the
  piece of work being done, not just the repository" ([#102277](https://github.com/anthropics/claude-code/issues/102277), 11 reactions);
  Codex users ask for a cost centre ([#7821](https://github.com/openai/codex/issues/7821)) and user identity ([#19897](https://github.com/openai/codex/issues/19897)).
- What exists needs infrastructure: ccusage-fleet over SSH ([socket.dev](https://socket.dev/npm/package/ccusage-fleet)),
  Grafana dashboards that need Prometheus and a collector, Anthropic's analytics (Team and Enterprise only; usage inside a
  seat's allowance "isn't metered in dollars", [costs doc](https://code.claude.com/docs/en/costs.md)), CloudWatch and Datadog (paid).

**What agent-tracer does.** `agent-tracer merge DIR... --out DIR` copies several runs folders into one; the ids come from
the sessions' own ids, so a run in two folders (a synced folder, two machines) is the same spans and counts once, and a
session imported at two moments is kept beside, not overwritten. Every imported session carries its user, `repo:` and
`branch:`, so `agent-tracer costs --by user|repo|branch` and the costs page (the site included: drop the folders, nothing
is uploaded) add them up, a branch shown with its repository, and a group opens the runs filtered to it. Codex's plan
figures are merged with them. See the README, [A team's rollup](../README.md#a-teams-rollup-with-no-service).

**Still open.**
- The user is the one in the session's path or `--user` at import; the transcripts say no more, and nothing checks that
  two people did not import under one name.
- Cost is at API list prices whoever pays: a team's plan seats are not turned into dollars.
- Merging is by copying files people share some other way; there is no sync, no live view across machines, and no
  shared budget across them (the shared budgets file is one machine's ledger; the gateways cover the org-level cap).
- No ticket attribution: a branch is as far as the folder says.

