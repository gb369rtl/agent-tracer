// Coding-agent sessions read in the browser: a Claude Code transcript (~/.claude/projects/<project>/<session>.jsonl, and
// each subagent's <session>/subagents/agent-<id>.jsonl) or a Codex rollout (~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl)
// turned into the same OTLP JSON Lines run files `agent-tracer import claude-code` and `import codex` write, so the viewer's
// pages show them. It is agent_tracer/coding/claude_code.py and codex.py, line for line:
// the same de-duplication (one response written as a line per content block, copies in resumed sessions, a parent's
// responses replayed in a subagent's file, the Agent tool's last-request-only totals never added), the same prices, the
// same masking of secrets, the same ids. tests/test_sessions.py runs this file under Node against the Python importer and
// holds the two equal. Nothing here makes a request: the price table and the secret patterns arrive with the page.
(function (root) {
  "use strict";
  const T = root.AgentTracerTraces || (typeof require === "function" ? require("./traces.js") : null);
  const SOURCE = "claude-code", CODEX = "codex", TEXT_MAX = 2000, RESULT_MAX = 4000;
  const SC = Object.assign({}, T.SC, {
    RESPONSE_MODEL: "gen_ai.response.model", RESPONSE_ID: "gen_ai.response.id", FINISH_REASONS: "gen_ai.response.finish_reasons",
    TOOL_TYPE: "gen_ai.tool.type", SOURCE_VERSION: "agent_tracer.source.version", SESSION_ID: "agent_tracer.session.id",
    PROJECT_DIR: "agent_tracer.project.dir", REPO: "vcs.repository.name", BRANCH: "vcs.ref.head.name",
    SECRETS_MASKED: "agent_tracer.masked.secrets", CONTENT: "agent_tracer.content", CACHE_WRITE_1H: "agent_tracer.usage.cache_write_1h.input_tokens",
    FAST: "agent_tracer.request.fast", PROMPT_ID: "agent_tracer.prompt.id", CHILD_RUN: "agent_tracer.child.trace_id", PROMPTS: "agent_tracer.run.prompts",
    FINDINGS: "agent_tracer.findings", WASTE_USD: "agent_tracer.waste.usd",
  });

  // ---- SHA-256, for ids made from content (otlp.py's digest) -----------------------------------------
  const K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
    0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
    0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]);
  const utf8 = new TextEncoder();
  function sha256(text) {
    const data = utf8.encode(text), n = data.length, words = ((n + 9 + 63) >> 6) << 4, m = new Uint32Array(words);
    for (let i = 0; i < n; i++) m[i >> 2] |= data[i] << (24 - (i % 4) * 8);
    m[n >> 2] |= 0x80 << (24 - (n % 4) * 8);
    m[words - 1] = n * 8;
    m[words - 2] = Math.floor(n / 0x20000000);
    const h = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]), w = new Uint32Array(64);
    const rot = (x, r) => (x >>> r) | (x << (32 - r));
    for (let at = 0; at < words; at += 16) {
      for (let i = 0; i < 16; i++) w[i] = m[at + i];
      for (let i = 16; i < 64; i++) {
        const a = w[i - 15], b = w[i - 2];
        w[i] = (w[i - 16] + (rot(a, 7) ^ rot(a, 18) ^ (a >>> 3)) + w[i - 7] + (rot(b, 17) ^ rot(b, 19) ^ (b >>> 10))) >>> 0;
      }
      let [a, b, c, d, e, f, g, hh] = h;
      for (let i = 0; i < 64; i++) {
        const t1 = (hh + (rot(e, 6) ^ rot(e, 11) ^ rot(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
        const t2 = ((rot(a, 2) ^ rot(a, 13) ^ rot(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
        hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
    }
    return [...h].map((x) => x.toString(16).padStart(8, "0")).join("");
  }
  const traceId = (...parts) => sha256(parts.join(":")).slice(0, 32);
  const spanId = (trace, ...parts) => sha256([trace, ...parts].join(":")).slice(0, 16);

  // ---- small things both importers do the same way -------------------------------------------------
  const isDict = (d) => d !== null && typeof d === "object" && !Array.isArray(d);
  const isStr = (x) => typeof x === "string";
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const get = (o, k) => (isDict(o) && has(o, k) ? o[k] : undefined);
  const int = (x) => (typeof x === "number" && Number.isInteger(x) && x > 0 ? x : 0);
  const strOr = (x) => (x === undefined || x === null || x === false || x === 0 || x === "" ? "" : String(x));
  const ISO = /^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:[.]([0-9]+))?(Z|[+-][0-9]{2}:?[0-9]{2})?$/;
  // an ISO 8601 time in milliseconds since 1970 (claude_code.ns_of holds nanoseconds: these are a million times that)
  function msOf(ts) {
    if (!isStr(ts)) return null;
    const m = ISO.exec(ts.trim());
    if (!m) return null;
    const [y, mo, d, h, mi, s] = m.slice(1, 7).map(Number);
    if (y < 1 || mo < 1 || mo > 12 || d < 1 || h > 23 || mi > 59 || s > 59) return null;
    const t = Date.UTC(y, mo - 1, d, h, mi, s);
    const back = new Date(t);
    if (back.getUTCDate() !== d || back.getUTCMonth() !== mo - 1) return null;
    const ms = Number(((m[7] || "0").slice(0, 3) + "00").slice(0, 3));
    let offset = 0;
    const zone = m[8];
    if (zone && zone !== "Z") {
      const sign = zone[0] === "-" ? -1 : 1, z = zone.slice(1).replace(":", "");
      offset = sign * (Number(z.slice(0, 2)) * 60 + Number(z.slice(2))) * 60;
    }
    return (t / 1000 - offset) * 1000 + ms;
  }
  const utcDate = (ms) => new Date(Math.floor(ms / 1000) * 1000).toISOString().slice(0, 10);
  const ns = (ms) => (BigInt(ms) * 1000000n).toString();
  // at most `limit` characters (code points, as Python counts them), saying how long it was when it is cut
  function cut(text, limit) {
    if (text.length <= limit) return text;
    let count = 0, at = 0;
    for (const ch of text) { if (count === limit) break; count += 1; at += ch.length; }
    if (at === text.length) return text;
    let total = count;
    for (let i = at; i < text.length; i++) {
      const c = text.charCodeAt(i);
      if (c >= 0xd800 && c <= 0xdbff && i + 1 < text.length) { const d = text.charCodeAt(i + 1); if (d >= 0xdc00 && d <= 0xdfff) i += 1; }
      total += 1;
    }
    return text.slice(0, at) + `… [cut: ${total.toLocaleString("en-US")} characters in all]`;
  }
  function textOf(content) {
    if (isStr(content)) return content;
    if (!Array.isArray(content)) return "";
    const parts = [];
    for (const b of content) {
      if (isDict(b)) {
        if (b.type === "text" && isStr(b.text)) parts.push(b.text);
        else if (b.type === "image") parts.push("[image]");
      } else if (isStr(b)) parts.push(b);
    }
    return parts.join("\n");
  }
  const total = (u) => int(u.input_tokens) + int(u.output_tokens) + int(u.cache_read_input_tokens) + int(u.cache_creation_input_tokens);
  function userOf(cwd) {
    const m = /^(?:\/home\/|\/Users\/|[A-Za-z]:[\\/]Users[\\/])([^/\\]+)/.exec(cwd || "");
    return m ? m[1] : "";
  }
  const repoOf = (cwd) => (cwd ? cwd.replace(/[\\/]+$/, "").split(/[\\/]/).pop() : "");
  // json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(",", ":")): what a left-out value's hash is taken of
  function canonical(v) {
    if (Array.isArray(v)) return "[" + v.map(canonical).join(",") + "]";
    if (isDict(v)) return "{" + Object.keys(v).sort().map((k) => JSON.stringify(k) + ":" + canonical(v[k])).join(",") + "}";
    if (v === undefined) return "null";
    return JSON.stringify(v);
  }
  const hashed = (v) => JSON.stringify({ sha256: sha256(canonical(v)) });

  // ---- secrets (coding/secrets.py, whose patterns arrive in the tables) -----------------------------
  class Masker {
    constructor(patterns) {
      this.patterns = patterns.map((p) => ({ label: p.label, keep: p.keep, re: new RegExp(p.pattern, "g" + (p.flags || "")) }));
      this.found = {};
    }
    get count() { return Object.values(this.found).reduce((a, b) => a + b, 0); }
    text(s) {
      for (const { label, keep, re } of this.patterns) {
        re.lastIndex = 0;
        s = s.replace(re, (...m) => {
          this.found[label] = (this.found[label] || 0) + 1;
          return (keep ? m[keep] || "" : "") + `[secret:${label}]`;
        });
      }
      return s;
    }
  }

  // ---- prices (costs.cost, for the token classes a coding agent reports) ------------------------------
  function priceRow(table, provider, model, day) {
    const rows = (table.models || {})[`${provider}:${model}`];
    if (!rows || !rows.length) return null;
    const valid = rows.filter((e) => e.from <= day);
    if (!valid.length) return null;
    const entry = valid.reduce((a, b) => (b.from > a.from ? b : a));
    return entry.until != null && day > entry.until ? null : entry;
  }
  // t: {input (with cached reads and writes), output, cache_read, cache_write, cache_write_long}
  function price(table, provider, model, t, { fast = false, day }) {
    const entry = priceRow(table, provider, model, day);
    if (!entry) return [null, "unknown"];
    const lc = entry.long_context, c = lc && t.input > lc.above ? lc : entry;
    const found = entry.lifetimes || ((table.providers || {})[provider] || {}).cache_lifetimes || ["5m", "1h"];
    const [short, long] = [String(found[0]), String(found[1])];
    const uncached = Math.max(t.input - t.cache_read - t.cache_write, 0);
    const parts = [[uncached, c.input], [0, c.input_audio], [t.cache_read, c.cache_read], [0, c.cache_read_audio],
      [t.cache_write - t.cache_write_long, c[`cache_write_${short}`]], [t.cache_write_long, c[`cache_write_${long}`]], [t.output, c.output]];
    let sum = 0;
    for (const [n, p] of parts) {
      if (n) {
        if (p == null) return [null, "unknown"];
        sum += n * p / 1000000;
      }
    }
    let m = 1.0;
    if (fast) {
      if (entry.fast == null) return [null, "unknown"];
      m *= entry.fast;
    }
    return [sum * m, "price_table"];
  }

  // ---- reading -----------------------------------------------------------------------------------------
  function parse(name, text) {
    const lines = [];
    let bad = 0;
    for (const raw of text.split("\n")) {
      if (!raw.trim()) continue;
      let v;
      try { v = JSON.parse(raw); } catch (_) { bad += 1; continue; }
      if (isDict(v)) lines.push(v); else bad += 1;
    }
    if (!lines.some((l) => isStr(l.sessionId) && (l.type === "user" || l.type === "assistant"))) return null;
    const parts = name.split("/"), file = parts[parts.length - 1], dir = parts.length > 1 ? parts[parts.length - 2] : "";
    const stem = file.endsWith(".jsonl") ? file.slice(0, -6) : file;
    const subagent = dir === "subagents" || stem.startsWith("agent-");
    const first = lines.find((l) => isStr(l.sessionId) && l.sessionId);
    const session = first ? first.sessionId : stem;
    let agent = stem.startsWith("agent-") ? stem.slice(6) : "";
    if (subagent && !agent) { const a = lines.find((l) => l.agentId); agent = a ? String(a.agentId) : stem; }
    const times = lines.map((l) => msOf(l.timestamp)).filter((x) => x !== null);
    return { name, lines, bad, session, agent, subagent, first: times.length ? Math.min(...times) : 0 };
  }

  function stream(f, line) {
    if (f.subagent) return [f.name, f.agent, false];
    if (line.isSidechain === true) { const agent = strOr(line.agentId) || "sidechain"; return [`${f.name}#${agent}`, agent, false]; }
    return [f.name, "", true];
  }

  function newRun(key, file, session, agentId, main) {
    return { key, file, session, agent_id: agentId, main, calls: [], prompts: [], results: new Map(), when: new Map(), call_line: [],
      first: null, last: null, version: "", cwd: "", branch: "", links: new Map(), parent: null, agent_type: "", trace: "", guards: [],
      source: SOURCE, provider: "anthropic", parent_key: "" };
  }

  function read(files) {
    const parsed = [], skipped = [];
    let bad = 0;
    for (const [name, text] of files) {
      const f = parse(name, text);
      if (!f) { skipped.push(name); continue; }
      parsed.push(f);
      bad += f.bad;
    }
    parsed.sort((a, b) => (a.subagent !== b.subagent ? (a.subagent ? 1 : -1) : a.first !== b.first ? a.first - b.first : a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    const stats = { traces: [], runs: 0, subagents: 0, model_calls: 0, tool_calls: 0, copies: 0, replays: 0, synthetic: 0, bad_lines: bad,
      secrets: 0, unpriced: [], cost: 0, skipped, unverified: 0 };
    const runs = new Map(), seen = new Map(), mainIds = new Map(), dropped = new Set(), linesOf = new Map();
    for (const f of parsed) {
      const mine = [];
      f.lines.forEach((line, i) => {
        const [key, agentId, main] = stream(f, line);
        let run = runs.get(key);
        if (!run) { run = newRun(key, f.name, f.session, agentId, main); runs.set(key, run); mine.push(run); }
        const uuid = isStr(line.uuid) ? line.uuid : "";
        if (uuid && linesOf.has(uuid) && linesOf.get(uuid) !== key) {
          const msg = line.message;
          if (line.type === "assistant" && isDict(msg) && isStr(msg.id)) {
            const copy = key + "\u0001" + msg.id + "\u0000" + (isStr(line.requestId) ? line.requestId : "");
            if (!dropped.has(copy)) { dropped.add(copy); stats.copies += 1; }
          }
          return;
        }
        const t = msOf(line.timestamp);
        if (t !== null) {
          run.first = run.first === null ? t : Math.min(run.first, t);
          run.last = run.last === null ? t : Math.max(run.last, t);
          if (isStr(line.uuid)) run.when.set(line.uuid, t);
        }
        for (const [attr, name] of [["version", "version"], ["cwd", "cwd"], ["branch", "gitBranch"]]) {
          if (!run[attr] && isStr(line[name])) run[attr] = line[name];
        }
        if (line.type === "system" && isStr(line.content)) guard(run, line.content, t);
        const msg = line.message;
        if (!isDict(msg)) return;
        if (line.type === "assistant") response(run, line, msg, t, i, seen, mainIds, stats, dropped);
        else if (line.type === "user") user(run, line, msg, t, i);
      });
      f.lines.forEach((line) => { if (isStr(line.uuid) && line.uuid && !linesOf.has(line.uuid)) linesOf.set(line.uuid, stream(f, line)[0]); });
      for (const run of mine) {
        for (const c of run.calls) if (!seen.has(c.key)) seen.set(c.key, run.key);
        if (run.main) {
          if (!mainIds.has(run.session)) mainIds.set(run.session, new Set());
          for (const c of run.calls) mainIds.get(run.session).add(c.msg_id);
        }
      }
    }
    return [[...runs.values()], stats];
  }

  function response(run, line, msg, t, i, seen, mainIds, stats, dropped) {
    const usage = msg.usage, model = msg.model;
    if (model === "<synthetic>" || line.isApiErrorMessage === true || !isDict(usage) || !isStr(model)) { stats.synthetic += 1; return; }
    const mid = isStr(msg.id) ? msg.id : String(line.uuid || i);
    const rid = isStr(line.requestId) ? line.requestId : "";
    const key = mid + "\u0000" + rid;
    const when = t !== null ? t : (run.last || 0);
    let call = null;
    for (let j = run.calls.length - 1; j >= 0; j--) if (run.calls[j].key === key) { call = run.calls[j]; break; }
    if (!call) {
      const mark = run.key + "\u0001" + key;
      if (seen.has(key) && seen.get(key) !== run.key) {
        if (!dropped.has(mark)) { dropped.add(mark); stats.copies += 1; }
        return;
      }
      if (!run.main && mainIds.has(run.session) && mainIds.get(run.session).has(mid)) {
        if (!dropped.has(mark)) { dropped.add(mark); stats.replays += 1; }
        return;
      }
      call = { key, msg_id: mid, model, usage, first: when, last: when, parent_uuid: isStr(line.parentUuid) ? line.parentUuid : null,
        stop: isStr(msg.stop_reason) ? msg.stop_reason : null, blocks: [] };
      run.calls.push(call);
      run.call_line.push(i);
    } else {
      call.first = Math.min(call.first, when);
      call.last = Math.max(call.last, when);
      if (total(usage) >= total(call.usage)) call.usage = usage;
      if (isStr(msg.stop_reason)) call.stop = msg.stop_reason;
    }
    for (const block of Array.isArray(msg.content) ? msg.content : []) if (isDict(block)) call.blocks.push([block, when]);
  }

  function user(run, line, msg, t, i) {
    const content = msg.content, when = t !== null ? t : (run.last || 0);
    const results = Array.isArray(content) ? content.filter((b) => isDict(b) && b.type === "tool_result") : [];
    if (results.length) {
      for (const b of results) {
        if (!isStr(b.tool_use_id)) continue;
        const detail = line.toolUseResult;
        run.results.set(b.tool_use_id, { at: when, content: b.content, is_error: b.is_error === true, detail });
        guard(run, textOf(b.content), when);
        if (isDict(detail) && isStr(detail.agentId) && detail.agentId) run.links.set(detail.agentId, b.tool_use_id);
      }
      return;
    }
    if (line.isMeta === true || line.isCompactSummary === true) return;
    const text = textOf(content);
    if (text.trim()) run.prompts.push([i, { uuid: String(line.uuid || `line-${i}`), at: when, text }]);
  }

  // where agent-tracer's guard (the Claude Code hook) refused a call or stopped the session: the marker its refusals carry
  const GUARD = /\[agent-tracer guard: (block|stop) ([a-z_]+) ?([^\]]*)\]/g;
  function guard(run, text, t) {
    for (const m of text.matchAll(GUARD)) {
      if (m[1] === "stop" && run.guards.some((g) => g[1] === "stop")) continue;
      run.guards.push([t !== null ? t : (run.last || 0), m[1], m[2], m[3].trim()]);
    }
  }


  // ---- waste and loops in a session (coding/waste.py, line for line) ------------------------------------
  const READ_ONLY = new Set(["Read", "Grep", "Glob", "LS", "NotebookRead", "TodoWrite", "TodoRead", "WebSearch", "WebFetch", "ToolSearch"]);
  const WRITERS = new Set(["Edit", "Write", "MultiEdit", "NotebookEdit"]);
  const AT_LEAST = 3, BIG_WRITE = 10000, SUBAGENTS = 5;
  const commas = (s) => s.replace(/^(-?)(\d+)/, (_, sign, n) => sign + n.replace(/\B(?=(\d{3})+(?!\d))/g, ","));
  const money = (x) => (x == null ? "an unknown amount" : x >= 1 ? "$" + commas(T.fixed(x, 2)) : "$" + T.fixed(x, 4));
  const ints = (n) => commas(String(n));
  const totalOf = (xs) => (xs.some((x) => x == null) ? null : T.round(T.fsum(xs), 8));
  const codepoints = (s) => { let n = 0; for (const _ of s) n += 1; return n; };
  function short(text, n = 60) {
    if (text.length <= n) return text;
    const cps = [...text];
    return cps.length <= n ? text : cps.slice(0, n).join("") + "…";
  }
  function what(t) {
    if (isDict(t.args)) {
      for (const field of ["command", "file_path", "pattern", "url", "path", "query"]) {
        const v = t.args[field];
        if (isStr(v) && v.trim()) return `${t.name} \`${short(v.trim())}\``;
      }
    }
    return `${t.name} (with the same arguments)`;
  }
  function costOf(steps, calls) {
    const picked = [...new Set(steps)].sort((a, b) => a - b).filter((s) => s > 0 && s <= calls.length).map((s) => calls[s - 1]);
    return [totalOf(picked.map((c) => c.usd)), picked.reduce((n, c) => n + c.tokens, 0)];
  }
  function findWaste(calls, tools, prices) {
    const out = [];
    const failed = new Map();
    for (const t of tools) if (t.is_error) { const k = t.name + "\u0000" + t.key; if (!failed.has(k)) failed.set(k, []); failed.get(k).push(t); }
    for (const same of failed.values()) {
      if (same.length < AT_LEAST) continue;
      const [usd, tokens] = costOf(same.slice(1).map((t) => t.step), calls);
      out.push({ kind: "retry_storm", usd, tokens, steps: same.map((t) => t.step),
        text: `Retry storm: ${what(same[0])} failed ${same.length} times; the ${same.length - 1} retries cost ${money(usd)} and ${ints(tokens)} tokens.` });
    }
    let streak = [];
    const close = () => {
      if (streak.length < AT_LEAST) return;
      const [usd, tokens] = costOf(streak.slice(1).map((t) => t.step), calls);
      out.push({ kind: "loop", usd, tokens, steps: streak.map((t) => t.step),
        text: `Loop: ${what(streak[0])} got the same result ${streak.length} times in a row; the ${streak.length - 1} repeats cost ${money(usd)} and ${ints(tokens)} tokens.` });
    };
    for (const t of tools) {
      if (t.is_error) { close(); streak = []; continue; }
      const same = streak.length > 0 && t.name === streak[0].name && t.key === streak[0].key;
      if (READ_ONLY.has(t.name) && !same) continue;
      if (same && t.result === streak[0].result) streak.push(t);
      else { close(); streak = [t]; }
    }
    close();
    const seen = new Map(), extra = new Map();
    for (const t of tools) {
      const path = isDict(t.args) ? t.args.file_path : undefined;
      if (!isStr(path)) continue;
      if (WRITERS.has(t.name)) { for (const [k, r] of [...seen]) if (r.args.file_path === path) seen.delete(k); }
      else if (t.name === "Read" && !t.is_error) {
        if (seen.has(t.key)) { if (!extra.has(path)) extra.set(path, []); extra.get(path).push(t); } else seen.set(t.key, t);
      }
    }
    for (const [path, again] of extra) {
      let tokens = 0;
      const parts = [];
      for (const t of again) {
        const n = Math.floor(t.chars / 4);
        tokens += n;
        const c = t.step > 0 && t.step <= calls.length ? calls[t.step - 1] : null;
        const row = c ? priceRow(prices, "anthropic", c.model, c.day) : null;
        const later = calls.filter((x) => x.step > t.step).length;
        const w5 = row ? row.cache_write_5m : null, rd = row ? row.cache_read : null;
        parts.push(w5 == null || rd == null ? null : n * (w5 + rd * later) / 1000000);
      }
      const usd = totalOf(parts), k = again.length;
      out.push({ kind: "repeated_reads", usd, tokens, steps: again.map((t) => t.step),
        text: `Repeated reads: ${short(path)} was read ${k + 1} times with nothing written to it in between; the ${k} re-read${k !== 1 ? "s" : ""} ` +
          `added about ${ints(tokens)} tokens to the context, about ${money(usd)} as ${k !== 1 ? "each was" : "it was"} cached and read again by every later call.` });
    }
    for (let i = 1; i < calls.length; i++) {
      const prev = calls[i - 1], c = calls[i];
      if (c.write < BIG_WRITE || c.read >= c.write) continue;
      const gap = Math.floor((c.start - prev.end) / 1000), ttl = c.write_long ? 3600 : 300;
      if (gap <= ttl) continue;
      const row = priceRow(prices, "anthropic", c.model, c.day);
      const lc = row ? row.long_context : null, cls = lc && c.tokens > lc.above ? lc : row;
      const w5 = cls ? cls.cache_write_5m : null, w1 = cls ? cls.cache_write_1h : null, rd = cls ? cls.cache_read : null;
      const usd = w5 == null || w1 == null || rd == null ? null : T.round((c.write_long * (w1 - rd) + (c.write - c.write_long) * (w5 - rd)) / 1000000, 8);
      out.push({ kind: "idle_cache", usd, tokens: c.write, steps: [c.step],
        text: `Idle cache expiry: after ${Math.floor(gap / 60)} min with no call, model call ${c.step} wrote ${ints(c.write)} tokens back to the ` +
          `cache, whose ${c.write_long ? "1-hour" : "5-minute"} lifetime had passed: ${money(usd)} more than reading them.` });
    }
    return out;
  }
  function manySubagents(children) {  // [start, cost, tokens]
    if (children.length <= SUBAGENTS) return null;
    const after = [...children].sort((a, b) => a[0] - b[0]).slice(SUBAGENTS);
    const usd = totalOf(after.map((c) => c[1])), tokens = after.reduce((n, c) => n + c[2], 0);
    return { kind: "subagents", usd, tokens, steps: [],
      text: `Many subagents: ${children.length} were started from this session; the ${after.length} after the fifth cost ${money(usd)} and ${ints(tokens)} tokens.` };
  }
  const wasteUsd = (found) => T.round(T.fsum(found.filter((f) => f.usd != null).map((f) => f.usd)), 8);


  // ---- Codex rollouts (coding/codex.py, line for line) ---------------------------------------------------
  const SHELLS = new Set(["shell", "local_shell", "shell_command", "exec_command", "container.exec"]);
  const TEXT_RESULT = /^Exit code: (-?[0-9]+)\nWall time: [^\n]*\nOutput:\n([\s\S]*)$/;
  const tupleOf = (u) => {
    if (!isDict(u)) return null;
    const t = [int(u.input_tokens), int(u.cached_input_tokens), int(u.output_tokens)];
    return t[0] || t[1] || t[2] ? t : null;
  };
  function shellCommand(v) {
    if (Array.isArray(v) && v.length && v.every(isStr)) return v.length >= 3 && ["bash", "sh", "zsh"].includes(v[0]) && ["-lc", "-c"].includes(v[1]) ? v[2] : v.join(" ");
    return isStr(v) ? v : "";
  }
  function codexBlock(p) {
    const kind = p.type, cid = isStr(p.call_id) ? p.call_id : (isStr(p.id) ? p.id : "");
    if (kind === "local_shell_call") {
      const action = isDict(p.action) ? p.action : {};
      return { type: "tool_use", id: cid, name: "Bash", input: { command: shellCommand(action.command) } };
    }
    if (kind !== "function_call" && kind !== "custom_tool_call") return null;
    let name = isStr(p.name) && p.name ? p.name : "tool";
    let raw = kind === "function_call" ? p.arguments : p.input;
    raw = isStr(raw) ? raw : "";
    let args = { input: raw };
    if (kind === "function_call") {
      let v = null;
      try { v = JSON.parse(raw); } catch (_) { v = null; }
      if (isDict(v)) args = v;
    }
    if (SHELLS.has(name) && isDict(args)) {
      const command = shellCommand(has(args, "command") ? args.command : args.cmd);
      if (command) { const rest = {}; for (const [k, x] of Object.entries(args)) if (k !== "command" && k !== "cmd") rest[k] = x; args = Object.assign({ command }, rest); }
      name = "Bash";
    }
    return { type: "tool_use", id: cid, name, input: args };
  }
  function codexResult(output) {
    let ok = true;
    if (isDict(output)) { ok = output.success !== false; output = output.content; }
    if (!isStr(output)) return ["", !ok];
    let text = output, code = null;
    if (output.trimStart().startsWith("{")) {
      let v = null;
      try { v = JSON.parse(output); } catch (_) { v = null; }
      if (isDict(v) && isStr(v.output)) {
        text = v.output;
        if (isDict(v.metadata) && Number.isInteger(v.metadata.exit_code)) code = v.metadata.exit_code;
      }
    } else {
      const m = TEXT_RESULT.exec(output);
      if (m) { code = Number(m[1]); text = m[2]; }
    }
    return [text, (code !== null && code !== 0) || !ok || text.startsWith("apply_patch verification failed")];
  }
  function scanCodex(name, text) {
    const lines = [];
    let bad = 0;
    for (const raw of text.split("\n")) {
      if (!raw.trim()) continue;
      let v;
      try { v = JSON.parse(raw); } catch (_) { bad += 1; continue; }
      if (isDict(v)) lines.push(v); else bad += 1;
    }
    const metaLine = lines.find((l) => l.type === "session_meta" && isDict(l.payload) && isStr(l.payload.id) && l.payload.id);
    if (!metaLine) return null;
    const meta = metaLine.payload;
    const sc = { name, thread: meta.id, parent: "", forked: isStr(meta.forked_from_id) ? meta.forked_from_id : "", cwd: isStr(meta.cwd) ? meta.cwd : "", branch: "",
      version: isStr(meta.cli_version) ? meta.cli_version : "", bad, copies: 0, requests: [], prompts: [], results: [], times: [], replayed: 0 };
    const spawn = isDict(meta.source) && isDict(meta.source.subagent) ? meta.source.subagent.thread_spawn : null;
    if (isDict(spawn) && isStr(spawn.parent_thread_id)) sc.parent = spawn.parent_thread_id;
    if (isDict(meta.git) && isStr(meta.git.branch)) sc.branch = meta.git.branch;
    let model = "", tier = "", last = 0, pending = [], grand = 0, prev = null;
    lines.forEach((line, i) => {
      const t = msOf(line.timestamp), when = t !== null ? t : last;
      if (t !== null) { sc.times.push([i, t]); last = t; }
      const p = line.payload;
      if (!isDict(p)) return;
      const kind = line.type, sub = p.type;
      if (kind === "turn_context") {
        if (isStr(p.model) && p.model) model = p.model;
        if (!sc.cwd && isStr(p.cwd)) sc.cwd = p.cwd;
      } else if (kind === "event_msg") {
        if (sub === "user_message" && isStr(p.message) && p.message.trim()) sc.prompts.push([i, { uuid: `line-${i}`, at: when, text: p.message }]);
        else if (sub === "thread_settings_applied" && isDict(p.thread_settings) && has(p.thread_settings, "service_tier")) tier = isStr(p.thread_settings.service_tier) ? p.thread_settings.service_tier : "";
        else if (sub === "token_count" && isDict(p.info)) {
          const total = tupleOf(p.info.total_token_usage), one = tupleOf(p.info.last_token_usage);
          let delta;
          if (total !== null) {
            if (total[0] + total[2] <= grand) { sc.copies += 1; return; }
            const before = prev || [0, 0, 0];
            delta = one || [Math.max(total[0] - before[0], 0), Math.max(total[1] - before[1], 0), Math.max(total[2] - before[2], 0)];
            grand = total[0] + total[2]; prev = total;
          } else if (one !== null) delta = one;
          else return;
          sc.requests.push({ line: i, ns: t, model, tier, usage: delta, sig: JSON.stringify([total, one]), blocks: pending });
          pending = [];
        }
      } else if (kind === "response_item") {
        if (sub === "message" && p.role === "assistant") {
          const text = Array.isArray(p.content) ? p.content.filter((c) => isDict(c) && c.type === "output_text" && isStr(c.text)).map((c) => c.text).join("\n") : "";
          if (text) pending.push([{ type: "text", text }, when]);
        } else if (sub === "function_call" || sub === "custom_tool_call" || sub === "local_shell_call") {
          const b = codexBlock(p);
          if (b !== null) pending.push([b, when]);
        } else if ((sub === "function_call_output" || sub === "custom_tool_call_output") && isStr(p.call_id)) {
          const [out, failed] = codexResult(p.output);
          sc.results.push([i, p.call_id, { at: when, content: out, is_error: failed, detail: null }]);
        }
      }
    });
    return sc;
  }

  function readCodex(files) {
    const scans = [], skipped = [], byThread = new Map();
    const stats = { traces: [], runs: 0, subagents: 0, model_calls: 0, tool_calls: 0, copies: 0, replays: 0, synthetic: 0, bad_lines: 0,
      secrets: 0, unpriced: [], cost: 0, skipped, unverified: 0 };
    for (const [name, text] of files) {
      const sc = scanCodex(name, text);
      if (!sc) { skipped.push(name); continue; }
      stats.bad_lines += sc.bad;
      if (byThread.has(sc.thread)) { stats.copies += sc.requests.length; continue; }  // the same session kept twice: the first is counted
      stats.copies += sc.copies;
      byThread.set(sc.thread, sc);
      scans.push(sc);
    }
    for (const sc of scans) {  // a fork's or a subagent's copy of its parent's history, requests included
      const mark = sc.parent || sc.forked;
      if (!mark || !sc.requests.length) continue;
      const parent = byThread.get(mark);
      if (!parent) { stats.unverified += 1; continue; }
      let k = 0;
      while (k < sc.requests.length && k < parent.requests.length && sc.requests[k].sig === parent.requests[k].sig) k += 1;
      sc.replayed = k;
      stats.replays += k;
    }
    const sessionOf = (sc) => {
      let cur = sc;
      const seen = new Set([sc.thread]);
      while (cur.parent) {
        const nxt = byThread.get(cur.parent);
        if (!nxt || seen.has(nxt.thread)) return cur.parent;
        seen.add(nxt.thread);
        cur = nxt;
      }
      return cur.thread;
    };
    const runs = [];
    for (const sc of scans) {
      const main = !sc.parent;
      const run = newRun(sc.thread, sc.name, sessionOf(sc), main ? "" : sc.thread, main);
      Object.assign(run, { source: CODEX, provider: "openai", parent_key: sc.parent, version: sc.version, cwd: sc.cwd, branch: sc.branch });
      const k = sc.replayed, boundary = k ? sc.requests[k - 1].line : -1;
      const own = sc.times.filter(([i]) => i > boundary || i === 0).map(([, t]) => t);
      if (own.length) { run.first = Math.min(...own); run.last = Math.max(...own); }
      sc.requests.slice(k).forEach((rq, idx) => {
        const [inp, cached, out] = rq.usage;
        const usage = { input_tokens: Math.max(inp - cached, 0), cache_read_input_tokens: cached, output_tokens: out };
        if (!["", "default", "standard"].includes(rq.tier)) usage.unpriced_tier = rq.tier;
        const when = rq.ns !== null ? rq.ns : (run.last || 0);
        const first = Math.min(...rq.blocks.map(([, w]) => w), when);
        run.calls.push({ key: `${sc.thread}#${k + idx + 1}`, msg_id: "", model: rq.model || "unknown", usage, first, last: when, parent_uuid: null, stop: null, blocks: rq.blocks });
        run.call_line.push(rq.line);
      });
      run.prompts = sc.prompts.filter(([i]) => i > boundary);
      for (const [i, cid, res] of sc.results) if (i > boundary) { run.results.set(cid, res); guard(run, String(res.content), res.at); }
      runs.push(run);
    }
    const children = new Map();
    for (const r of runs) if (r.parent_key) { if (!children.has(r.parent_key)) children.set(r.parent_key, []); children.get(r.parent_key).push(r); }
    for (const r of runs) {  // a subagent's thread id, in the result of the call that started it, is the link
      for (const child of children.get(r.key) || []) {
        for (const [cid, res] of r.results) {
          if (String(res.content).includes(child.agent_id)) { if (!r.links.has(child.agent_id)) r.links.set(child.agent_id, cid); break; }
        }
      }
    }
    return [runs, stats];
  }
  function relateCodex(runs) {
    const byKey = new Map(runs.map((r) => [r.key, r]));
    for (const r of runs) {
      if (r.main) { r.agent_type = CODEX; r.trace = traceId(CODEX, r.session); }
      else { r.parent = byKey.get(r.parent_key) || null; r.agent_type = "subagent"; r.trace = traceId(CODEX, r.session, "agent", r.agent_id); }
    }
  }

  // ---- runs as spans ------------------------------------------------------------------------------
  function relate(runs) {
    const byLink = new Map(), mains = new Map();
    for (const r of runs) {
      if (r.main && !mains.has(r.session)) mains.set(r.session, r);
      for (const [agent, tid] of r.links) { const k = r.session + "\u0000" + agent; if (!byLink.has(k)) byLink.set(k, [r, tid]); }
    }
    const counts = new Map();
    for (const r of runs) {
      if (!r.main) continue;
      const n = (counts.get(r.session) || 0) + 1;
      counts.set(r.session, n);
      r.trace = n === 1 ? traceId(SOURCE, r.session) : traceId(SOURCE, r.session, r.file);
    }
    for (const r of runs) {
      if (r.main) { r.agent_type = SOURCE; continue; }
      const link = byLink.get(r.session + "\u0000" + r.agent_id);
      if (link && link[0] !== r) {
        r.parent = link[0];
        let block = null;
        for (const c of link[0].calls) { for (const [b] of c.blocks) if (b.type === "tool_use" && b.id === link[1]) { block = b; break; } if (block) break; }
        const args = block ? block.input : null;
        r.agent_type = isDict(args) ? strOr(args.subagent_type) : "";
      } else r.parent = mains.get(r.session) || null;
      r.agent_type = r.agent_type || (r.key.includes("#") ? "sidechain" : "subagent");
      r.trace = !r.key.endsWith("#sidechain") ? traceId(SOURCE, r.session, "agent", r.agent_id) : traceId(SOURCE, r.session, "sidechain");
    }
  }
  function depth(r) { let d = 0, p = r.parent; while (p && d < 64) { d += 1; p = p.parent; } return d; }

  class D { constructor(x) { this.x = x; } }  // a double, even when whole (otlp.Double)
  const masked = (masker, text, limit) => cut(masker ? masker.text(text) : text, limit);
  function args(masker, v) {
    if (isStr(v)) return masked(masker, v, TEXT_MAX);
    if (Array.isArray(v)) return v.map((x) => args(masker, x));
    if (isDict(v)) { const out = {}; for (const [k, x] of Object.entries(v)) out[masker ? masker.text(k) : k] = args(masker, x); return out; }
    return v;
  }

  function toTraces(runs, options, stats, tables, relater) {
    (relater || relate)(runs);
    const ordered = [...runs].sort((a, b) => depth(a) - depth(b) || (a.first || 0) - (b.first || 0) || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
    const traces = [], unpriced = new Set(), kept = [];
    for (const r of ordered) {
      if (!r.calls.length && !r.prompts.length) continue;
      const masker = options.content === "masked" ? new Masker(tables.secrets) : null;
      traces.push(trace(r, options, masker, unpriced, stats, tables));
      kept.push(r);
      stats.runs += 1;
      stats.subagents += r.main ? 0 : 1;
      if (masker) stats.secrets += masker.count;
    }
    kept.forEach((r, i) => {  // many subagents from one session: known once every run is priced
      const t = traces[i];
      const children = traces.filter((c) => c.spans[0].attrs[SC.PARENT_RUN] === t.trace).map((c) => c.spans[0]);
      const many = manySubagents(children.map((c) => [c.start, c.attrs[SC.RUN_COST_USD] ? c.attrs[SC.RUN_COST_USD].x : null,
        c.attrs[SC.INPUT_TOKENS] + c.attrs[SC.OUTPUT_TOKENS]]));
      const found = many ? [...r.findings, many] : r.findings;
      if (found.length) {
        t.spans[0].attrs[SC.FINDINGS] = JSON.stringify(found);
        t.spans[0].attrs[SC.WASTE_USD] = new D(wasteUsd(found));
      }
    });
    stats.unpriced = [...unpriced].sort();
    const costs = [];
    for (const t of traces) for (const s of t.spans) if (s.attrs[SC.COST_USD] !== undefined) costs.push(s.attrs[SC.COST_USD].x);
    stats.cost = T.round(T.fsum(costs), 8);
    stats.traces = traces;
    return traces;
  }

  function trace(r, options, masker, unpriced, stats, tables) {
    const t = r.trace, rootId = spanId(t, "run");
    const who = options.user != null ? options.user : userOf(r.cwd), repo = repoOf(r.cwd);
    const tags = [repo ? `repo:${repo}` : "", r.branch ? `branch:${r.branch}` : ""].filter(Boolean);
    const spans = [], costs = [];
    let known = true, tokensIn = 0, tokensOut = 0, toolCalls = 0;
    const prompts = [...r.prompts].sort((a, b) => a[0] - b[0]);
    let pAt = 0, prompt = null;
    const told = new Set(), asked = [], used = [];  // asked and used: for the waste and loops in it
    r.calls.forEach((call, idx) => {
      const n = idx + 1, lineNo = r.call_line[idx];
      while (pAt < prompts.length && prompts[pAt][0] < lineNo) { prompt = prompts[pAt][1]; pAt += 1; }
      const u = call.usage;
      const read = int(u.cache_read_input_tokens), write = int(u.cache_creation_input_tokens), out = int(u.output_tokens);
      const inp = int(u.input_tokens) + read + write;
      const split = isDict(u.cache_creation) ? u.cache_creation : null;
      const long = split ? Math.min(int(split.ephemeral_1h_input_tokens), write) : 0;
      const fast = u.speed === "fast";
      const tier = u.unpriced_tier || "";  // a service tier the price table has no rate for (Codex's flex, priority)
      const [usd, source] = tier ? [null, "unknown"] : price(tables.prices, r.provider, call.model, { input: inp, output: out, cache_read: read, cache_write: write, cache_write_long: long },
        { fast, day: utcDate(call.last) });
      if (usd === null) { known = false; unpriced.add(tier ? `${call.model} (${tier} service tier)` : call.model); } else costs.push(usd);
      tokensIn += inp; tokensOut += out;
      let start = r.when.has(call.parent_uuid || "") ? r.when.get(call.parent_uuid || "") : call.first;
      start = Math.min(start, call.first);
      const sid = spanId(t, "call", call.key);
      const a = { [SC.OPERATION]: SC.OP_CHAT, [SC.PROVIDER]: r.provider, [SC.REQUEST_MODEL]: call.model, [SC.RESPONSE_MODEL]: call.model };
      if (call.msg_id) a[SC.RESPONSE_ID] = call.msg_id;
      if (call.stop) a[SC.FINISH_REASONS] = [call.stop];
      Object.assign(a, { [SC.INPUT_TOKENS]: inp, [SC.OUTPUT_TOKENS]: out, [SC.CACHE_READ_TOKENS]: read, [SC.CACHE_WRITE_TOKENS]: write });
      if (split) a[SC.CACHE_WRITE_1H] = long;
      else if (write) a[SC.TTL_ASSUMED] = "5m";
      if (fast) a[SC.FAST] = true;
      if (usd !== null) a[SC.COST_USD] = new D(usd);
      a[SC.COST_SOURCE] = source;
      a[SC.BILLING] = options.billing;
      a[SC.STEP] = n;
      a[SC.RUN_AGENT] = r.agent_type;
      if (prompt) {
        a[SC.PROMPT_ID] = prompt.uuid;
        if (!told.has(prompt.uuid) && options.content === "masked") {
          a[SC.INPUT_MESSAGES] = JSON.stringify([{ role: "user", parts: [{ type: "text", content: masked(masker, prompt.text, TEXT_MAX) }] }]);
        }
        told.add(prompt.uuid);
      }
      if (options.content === "masked") {
        const parts = [];
        for (const [b] of call.blocks) {
          if (b.type === "text" && isStr(b.text) && b.text) parts.push({ type: "text", content: masked(masker, b.text, TEXT_MAX) });
          else if (b.type === "tool_use") parts.push({ type: "tool_call", id: strOr(b.id), name: strOr(b.name) });
        }
        if (parts.length) a[SC.OUTPUT_MESSAGES] = JSON.stringify([{ role: "assistant", parts }]);
      }
      spans.push({ trace: t, span: sid, parent: rootId, name: `chat ${call.model}`, start, end: Math.max(call.last, start), attrs: a, error: false });
      asked.push({ step: n, model: call.model, start, end: Math.max(call.last, start), tokens: inp + out, read, write, write_long: long, usd, day: utcDate(call.last) });
      for (const [b, at] of call.blocks) {
        if (b.type !== "tool_use") continue;
        toolCalls += 1;
        const tid = strOr(b.id), name = strOr(b.name) || "tool", res = r.results.get(tid);
        const ta = { [SC.OPERATION]: SC.OP_EXECUTE_TOOL, [SC.TOOL_NAME]: name, [SC.TOOL_CALL_ID]: tid, [SC.TOOL_TYPE]: "function" };
        const input = b.input === undefined ? null : b.input;
        let keptArgs = null, key;
        if (options.content === "masked") {
          keptArgs = args(masker, input);
          ta[SC.TOOL_ARGUMENTS] = JSON.stringify(keptArgs);
          key = canonical(keptArgs);
        } else key = ta[SC.TOOL_ARGUMENTS] = hashed(input);
        let kept = null, chars = 0;
        if (res) {
          const text = textOf(res.content);
          chars = codepoints(text);
          kept = options.content === "masked" ? masked(masker, text, RESULT_MAX) : hashed(text);
          ta[SC.TOOL_RESULT] = options.content === "masked" ? JSON.stringify(kept) : kept;
          if (res.is_error) ta[SC.ERROR_TYPE] = "tool_error";
        }
        used.push({ step: n, name, key, args: keptArgs, is_error: !!(res && res.is_error), result: kept, chars });
        let linked = null;
        for (const [c, tool] of r.links) if (tool === tid) { linked = c; break; }
        if (linked !== null) ta[SC.CHILD_RUN] = traceId(r.source, r.session, "agent", linked);
        ta[SC.RUN_AGENT] = r.agent_type;
        const end = res && res.at >= at ? res.at : at;
        spans.push({ trace: t, span: spanId(t, "tool", tid || `${call.key}:${spans.length}`), parent: sid, name: `execute_tool ${name}`, start: at, end, attrs: ta,
          error: !!(res && res.is_error) });
      }
    });
    const guards = [];  // first among spans that start at the same time: a refusal comes before the call that answers it
    for (const [at, action, limit, value] of r.guards) {
      const step = r.calls.filter((c) => c.first <= at).length || 1;
      guards.push({ trace: t, span: spanId(t, "guard", ns(at), action, limit), parent: rootId, name: `guard ${limit}`, start: at, end: at,
        attrs: { [SC.GUARD_LIMIT]: limit, [SC.GUARD_ACTION]: action, [SC.GUARD_VALUE]: value, [SC.STEP]: step }, error: false });
    }
    stats.model_calls += r.calls.length;
    stats.tool_calls += toolCalls;
    const first = r.first !== null ? r.first : 0, last = r.last !== null ? r.last : first;
    const ra = { [SC.OPERATION]: SC.OP_INVOKE_AGENT, [SC.AGENT_NAME]: r.agent_type, [SC.RUN_ID]: r.main ? r.session : r.agent_id };
    if (known) ra[SC.RUN_COST_USD] = new D(T.round(T.fsum(costs), 8));
    const stop = r.guards.find((g) => g[1] === "stop");
    Object.assign(ra, { [SC.COST_KNOWN]: known, [SC.RUN_STEPS]: r.calls.length, [SC.RUN_END_REASON]: stop ? `stopped: ${stop[2]}` : "completed", [SC.INPUT_TOKENS]: tokensIn,
      [SC.OUTPUT_TOKENS]: tokensOut, [SC.PROMPTS]: r.prompts.length });
    if (who) ra[SC.USER_ID] = who;
    if (tags.length) ra[SC.TAGS] = tags;
    if (r.parent) { ra[SC.PARENT_RUN] = r.parent.trace; ra[SC.DEPTH] = depth(r); }
    r.findings = findWaste(asked, used, tables.prices);
    const rootSpan = { trace: t, span: rootId, parent: "", name: `invoke_agent ${r.agent_type}`, start: first, end: last, attrs: ra, error: false };
    const resource = { "service.name": r.source, [SC.SOURCE]: r.source, [SC.SOURCE_VERSION]: r.version || null, [SC.BILLING]: options.billing,
      [SC.SESSION_ID]: r.session, [SC.PROJECT_DIR]: r.cwd || null, [SC.REPO]: repo || null, [SC.BRANCH]: r.branch || null,
      [SC.SECRETS_MASKED]: masker ? masker.count : null, [SC.CONTENT]: options.content };
    return { trace: t, resource, spans: [rootSpan, ...guards, ...spans] };
  }

  // ---- OTLP JSON Lines (otlp.lines) -----------------------------------------------------------------
  const PER_LINE = 500, SCOPE = { name: "agent-tracer.import", version: "1" };
  function value(v) {
    if (v === true || v === false) return { boolValue: v };
    if (v instanceof D) return { doubleValue: v.x };
    if (typeof v === "number") return Number.isInteger(v) ? { intValue: String(v) } : { doubleValue: v };
    if (Array.isArray(v)) return { arrayValue: { values: v.map(value) } };
    return { stringValue: String(v) };
  }
  const attrs = (a) => Object.entries(a).filter(([, v]) => v !== null && v !== undefined).map(([key, v]) => ({ key, value: value(v) }));
  function lines(traces) {
    const out = [];
    for (const t of traces) {
      const resource = { attributes: attrs(t.resource) };
      for (let at = 0; at < t.spans.length; at += PER_LINE) {
        const spans = t.spans.slice(at, at + PER_LINE).map((s) => Object.assign({ traceId: s.trace, spanId: s.span }, s.parent ? { parentSpanId: s.parent } : {},
          { name: s.name, kind: 1, startTimeUnixNano: ns(s.start), endTimeUnixNano: ns(s.end), attributes: attrs(s.attrs), status: s.error ? { code: 2 } : {} }));
        out.push(JSON.stringify({ resourceSpans: [{ resource, scopeSpans: [{ scope: SCOPE, spans }] }] }));
      }
    }
    return out;
  }

  // ---- what live.js uses -------------------------------------------------------------------------------
  // is this text a Claude Code transcript (a line with a session id that is a user's or an assistant's message) or a Codex
  // rollout (a session_meta line with an id)?
  function sniff(text) {
    let seen = 0;
    for (const raw of text.split("\n", 400)) {
      if (!raw.trim()) continue;
      let v;
      try { v = JSON.parse(raw); } catch (_) { continue; }
      if (isDict(v) && isStr(v.sessionId) && (v.type === "user" || v.type === "assistant")) return SOURCE;
      if (isDict(v) && v.type === "session_meta" && isDict(v.payload) && isStr(v.payload.id) && v.payload.id) return CODEX;
      if (isDict(v) && v.resourceSpans) return "otlp";
      if (++seen > 200) break;
    }
    return null;
  }

  // the run files of an import, one per session (its subagents' runs with it), under the source's name
  function finish(stats, source) {
    const sessions = new Map();
    for (const t of stats.traces) {
      const key = String(t.resource[SC.SESSION_ID]);
      if (!sessions.has(key)) sessions.set(key, []);
      sessions.get(key).push(t);
    }
    stats.files = [...sessions].map(([session, traces]) => {
      const project = (String(traces[0].resource[SC.PROJECT_DIR] || "unknown").replace(/^[/\\]+|[/\\]+$/g, "").replace(/[^A-Za-z0-9._-]/g, "-")) || "unknown";
      return { name: `${source}/${project}/${session.replace(/[^A-Za-z0-9._-]/g, "-")}.jsonl`, lines: lines(traces) };
    });
    return stats;
  }
  const optionsOf = (options) => ({ content: options.content || "masked", billing: options.billing || "unknown", user: options.user === undefined ? null : options.user });

  // files: [name (a path, "/"-separated), text]; returns the import's figures, with `lines` (OTLP JSON Lines) per session
  function importClaudeCode(files, options = {}, tables = root.AgentTracerTables) {
    const [runs, stats] = read(files);
    toTraces(runs, optionsOf(options), stats, tables);
    return finish(stats, SOURCE);
  }
  function importCodex(files, options = {}, tables = root.AgentTracerTables) {
    const [runs, stats] = readCodex(files);
    toTraces(runs, optionsOf(options), stats, tables, relateCodex);
    return finish(stats, CODEX);
  }

  const api = { sha256, sniff, importClaudeCode, importCodex, lines, msOf, cut, Masker, price };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.AgentTracerSessions = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
