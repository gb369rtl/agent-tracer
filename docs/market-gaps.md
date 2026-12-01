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
