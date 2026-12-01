// Coding-agent sessions read in the browser: a Claude Code transcript (~/.claude/projects/<project>/<session>.jsonl, and
// each subagent's <session>/subagents/agent-<id>.jsonl) turned into the same OTLP JSON Lines run files `agent-tracer
// import claude-code` writes, so the viewer's pages show them. It is agent_tracer/coding/claude_code.py, line for line:
// the same de-duplication (one response written as a line per content block, copies in resumed sessions, a parent's
// responses replayed in a subagent's file, the Agent tool's last-request-only totals never added), the same prices, the
// same masking of secrets, the same ids. tests/test_sessions.py runs this file under Node against the Python importer and
// holds the two equal. Nothing here makes a request: the price table and the secret patterns arrive with the page.
(function (root) {
  "use strict";
  const T = root.AgentTracerTraces || (typeof require === "function" ? require("./traces.js") : null);
  const SOURCE = "claude-code", TEXT_MAX = 2000, RESULT_MAX = 4000;
  const SC = Object.assign({}, T.SC, {
    RESPONSE_MODEL: "gen_ai.response.model", RESPONSE_ID: "gen_ai.response.id", FINISH_REASONS: "gen_ai.response.finish_reasons",
    TOOL_TYPE: "gen_ai.tool.type", SOURCE_VERSION: "agent_tracer.source.version", SESSION_ID: "agent_tracer.session.id",
    PROJECT_DIR: "agent_tracer.project.dir", REPO: "vcs.repository.name", BRANCH: "vcs.ref.head.name",
    SECRETS_MASKED: "agent_tracer.masked.secrets", CONTENT: "agent_tracer.content", CACHE_WRITE_1H: "agent_tracer.usage.cache_write_1h.input_tokens",
    FAST: "agent_tracer.request.fast", PROMPT_ID: "agent_tracer.prompt.id", CHILD_RUN: "agent_tracer.child.trace_id", PROMPTS: "agent_tracer.run.prompts",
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
      first: null, last: null, version: "", cwd: "", branch: "", links: new Map(), parent: null, agent_type: "", trace: "", guards: [] };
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
      secrets: 0, unpriced: [], cost: 0, skipped };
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

  function toTraces(runs, options, stats, tables) {
    relate(runs);
    const ordered = [...runs].sort((a, b) => depth(a) - depth(b) || (a.first || 0) - (b.first || 0) || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
    const traces = [], unpriced = new Set();
    for (const r of ordered) {
      if (!r.calls.length && !r.prompts.length) continue;
      const masker = options.content === "masked" ? new Masker(tables.secrets) : null;
      traces.push(trace(r, options, masker, unpriced, stats, tables));
      stats.runs += 1;
      stats.subagents += r.main ? 0 : 1;
      if (masker) stats.secrets += masker.count;
    }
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
    const told = new Set();
    r.calls.forEach((call, idx) => {
      const n = idx + 1, lineNo = r.call_line[idx];
      while (pAt < prompts.length && prompts[pAt][0] < lineNo) { prompt = prompts[pAt][1]; pAt += 1; }
      const u = call.usage;
      const read = int(u.cache_read_input_tokens), write = int(u.cache_creation_input_tokens), out = int(u.output_tokens);
      const inp = int(u.input_tokens) + read + write;
      const split = isDict(u.cache_creation) ? u.cache_creation : null;
      const long = split ? Math.min(int(split.ephemeral_1h_input_tokens), write) : 0;
      const fast = u.speed === "fast";
      const [usd, source] = price(tables.prices, "anthropic", call.model, { input: inp, output: out, cache_read: read, cache_write: write, cache_write_long: long },
        { fast, day: utcDate(call.last) });
      if (usd === null) { known = false; unpriced.add(call.model); } else costs.push(usd);
      tokensIn += inp; tokensOut += out;
      let start = r.when.has(call.parent_uuid || "") ? r.when.get(call.parent_uuid || "") : call.first;
      start = Math.min(start, call.first);
      const sid = spanId(t, "call", call.key);
      const a = { [SC.OPERATION]: SC.OP_CHAT, [SC.PROVIDER]: "anthropic", [SC.REQUEST_MODEL]: call.model, [SC.RESPONSE_MODEL]: call.model, [SC.RESPONSE_ID]: call.msg_id };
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
      for (const [b, at] of call.blocks) {
        if (b.type !== "tool_use") continue;
        toolCalls += 1;
        const tid = strOr(b.id), name = strOr(b.name) || "tool", res = r.results.get(tid);
        const ta = { [SC.OPERATION]: SC.OP_EXECUTE_TOOL, [SC.TOOL_NAME]: name, [SC.TOOL_CALL_ID]: tid, [SC.TOOL_TYPE]: "function" };
        ta[SC.TOOL_ARGUMENTS] = options.content === "masked" ? JSON.stringify(args(masker, b.input === undefined ? null : b.input)) : hashed(b.input === undefined ? null : b.input);
        if (res) {
          const text = textOf(res.content);
          ta[SC.TOOL_RESULT] = options.content === "masked" ? JSON.stringify(masked(masker, text, RESULT_MAX)) : hashed(text);
          if (res.is_error) ta[SC.ERROR_TYPE] = "tool_error";
        }
        let linked = null;
        for (const [c, tool] of r.links) if (tool === tid) { linked = c; break; }
        if (linked !== null) ta[SC.CHILD_RUN] = traceId(SOURCE, r.session, "agent", linked);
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
    const rootSpan = { trace: t, span: rootId, parent: "", name: `invoke_agent ${r.agent_type}`, start: first, end: last, attrs: ra, error: false };
    const resource = { "service.name": SOURCE, [SC.SOURCE]: SOURCE, [SC.SOURCE_VERSION]: r.version || null, [SC.BILLING]: options.billing,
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
  // is this text a Claude Code transcript? (a line with a session id that is a user's or an assistant's message)
  function sniff(text) {
    let seen = 0;
    for (const raw of text.split("\n", 400)) {
      if (!raw.trim()) continue;
      let v;
      try { v = JSON.parse(raw); } catch (_) { continue; }
      if (isDict(v) && isStr(v.sessionId) && (v.type === "user" || v.type === "assistant")) return SOURCE;
      if (isDict(v) && v.resourceSpans) return "otlp";
      if (++seen > 200) break;
    }
    return null;
  }

  // files: [name (a path, "/"-separated), text]; returns the import's figures, with `lines` (OTLP JSON Lines) per session
  function importClaudeCode(files, options = {}, tables = root.AgentTracerTables) {
    const opts = { content: options.content || "masked", billing: options.billing || "unknown", user: options.user === undefined ? null : options.user };
    const [runs, stats] = read(files);
    toTraces(runs, opts, stats, tables);
    const sessions = new Map();
    for (const t of stats.traces) {
      const key = String(t.resource[SC.SESSION_ID]);
      if (!sessions.has(key)) sessions.set(key, []);
      sessions.get(key).push(t);
    }
    stats.files = [...sessions].map(([session, traces]) => {
      const project = (String(traces[0].resource[SC.PROJECT_DIR] || "unknown").replace(/^[/\\]+|[/\\]+$/g, "").replace(/[^A-Za-z0-9._-]/g, "-")) || "unknown";
      return { name: `${SOURCE}/${project}/${session.replace(/[^A-Za-z0-9._-]/g, "-")}.jsonl`, lines: lines(traces) };
    });
    return stats;
  }

  const api = { sha256, sniff, importClaudeCode, lines, msOf, cut, Masker, price };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.AgentTracerSessions = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
