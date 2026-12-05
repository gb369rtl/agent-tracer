// Trace files read in the browser: the runs index, one run's view and the costs, from OTLP JSON Lines, computed as
// runfiles.py, runview.py, spend.py and ui.py compute them for the viewer on a server. The in-browser viewer (live.js)
// uses it on a visitor's own files, which never leave the page. tests/test_live.py runs this file under Node against
// the same files as the Python code and holds the two equal, number for number and sentence for sentence.
(function (root) {
  "use strict";

  // ---- the attribute names (semconv.py) ----------------------------------------------------
  const SC = {
    OPERATION: "gen_ai.operation.name", OP_CHAT: "chat", OP_GENERATE_CONTENT: "generate_content", OP_EXECUTE_TOOL: "execute_tool",
    OP_INVOKE_AGENT: "invoke_agent", PROVIDER: "gen_ai.provider.name", REQUEST_MODEL: "gen_ai.request.model",
    INPUT_MESSAGES: "gen_ai.input.messages", OUTPUT_MESSAGES: "gen_ai.output.messages", SYSTEM_INSTRUCTIONS: "gen_ai.system_instructions",
    TOOL_DEFINITIONS: "gen_ai.tool.definitions", INPUT_TOKENS: "gen_ai.usage.input_tokens", OUTPUT_TOKENS: "gen_ai.usage.output_tokens",
    CACHE_READ_TOKENS: "gen_ai.usage.cache_read.input_tokens", CACHE_WRITE_TOKENS: "gen_ai.usage.cache_write.input_tokens",
    REASONING_TOKENS: "gen_ai.usage.reasoning.output_tokens", TOOL_NAME: "gen_ai.tool.name", TOOL_CALL_ID: "gen_ai.tool.call.id",
    TOOL_ARGUMENTS: "gen_ai.tool.call.arguments", TOOL_RESULT: "gen_ai.tool.call.result", AGENT_NAME: "gen_ai.agent.name",
    ERROR_TYPE: "error.type", USER_ID: "enduser.id", CUSTOMER_ID: "agent_tracer.customer.id", TAGS: "agent_tracer.tags",
    RUN_ID: "agent_tracer.run.id", RUN_AGENT: "agent_tracer.run.agent", COST_USD: "agent_tracer.cost.usd", COST_KNOWN: "agent_tracer.cost.known",
    COST_SOURCE: "agent_tracer.cost.source", RUN_COST_USD: "agent_tracer.run.cost.usd", UNEXPLAINED_TOKENS: "agent_tracer.usage.unexplained_tokens",
    UNEXPLAINED_MAX_USD: "agent_tracer.cost.unexplained_max.usd", RUN_STEPS: "agent_tracer.run.steps", RUN_END_REASON: "agent_tracer.run.end_reason",
    BUDGET_USD: "agent_tracer.budget.usd", BUDGET_STEPS: "agent_tracer.budget.steps", GUARD_LIMIT: "agent_tracer.guard.limit",
    GUARD_ACTION: "agent_tracer.guard.action", GUARD_VALUE: "agent_tracer.guard.value", GUARD_KEY: "agent_tracer.guard.key",
    GUARD_LIMIT_USD: "agent_tracer.guard.limit_usd", GUARD_PERIOD: "agent_tracer.guard.period", RESERVED_USD: "agent_tracer.guard.reserved.usd",
    STATE_DIFF: "agent_tracer.state.diff", STEP: "agent_tracer.step", STAND_IN: "agent_tracer.stand_in",
    SOURCE: "agent_tracer.source", BILLING: "agent_tracer.billing", PARENT_RUN: "agent_tracer.run.parent", DEPTH: "agent_tracer.run.depth",
    PROMPT_ID: "agent_tracer.prompt.id", CHILD_RUN: "agent_tracer.child.trace_id",
    TTL_ASSUMED: "agent_tracer.cost.ttl_assumed", FINDINGS: "agent_tracer.findings", WASTE_USD: "agent_tracer.waste.usd",
  };
  const MODEL_OPS = [SC.OP_CHAT, SC.OP_GENERATE_CONTENT];
  const SHARED_LIMITS = ["customer", "user", "day", "month"];
  const STATUSES = ["completed", "stopped", "error", "running", "unfinished"];
  const BY = ["customer", "user", "day", "repo", "branch"];
  const STALE_AFTER = 300;  // seconds with no new span before a run with no end is called unfinished rather than running
  const CONTENT = [SC.INPUT_MESSAGES, SC.OUTPUT_MESSAGES, SC.SYSTEM_INSTRUCTIONS, SC.TOOL_DEFINITIONS, SC.TOOL_ARGUMENTS, SC.TOOL_RESULT];

  // ---- Python's arithmetic and formatting, so the figures and sentences come out the same ---------------
  // a double as mant * 2^e exactly
  const view64 = new DataView(new ArrayBuffer(8));
  function exact(x) {
    view64.setFloat64(0, x);
    const hi = view64.getUint32(0), lo = view64.getUint32(4), bits = (hi >>> 20) & 0x7ff;
    let mant = (BigInt(hi & 0xfffff) << 32n) | BigInt(lo);
    if (bits) mant |= 1n << 52n;
    return { negative: hi >>> 31 === 1, mant, e: bits ? bits - 1075 : -1074 };
  }
  // format(x, f".{d}f"): the exact binary value, rounded half to even (toFixed rounds an exact tie up)
  function fixed(x, d) {
    if (!Number.isFinite(x)) return Number.isNaN(x) ? "nan" : x > 0 ? "inf" : "-inf";
    const { negative, mant, e } = exact(x), scale = 10n ** BigInt(d);
    let q;
    if (e >= 0) q = (mant << BigInt(e)) * scale;
    else {
      const num = mant * scale, den = 1n << BigInt(-e);
      q = num / den;
      const twice = (num % den) * 2n;
      if (twice > den || (twice === den && (q & 1n) === 1n)) q += 1n;
    }
    const s = q.toString().padStart(d + 1, "0");
    return (negative ? "-" : "") + (d ? s.slice(0, -d) + "." + s.slice(-d) : s);
  }
  const grouped = (s) => s.replace(/^(-?)(\d+)/, (_, sign, n) => sign + n.replace(/\B(?=(\d{3})+(?!\d))/g, ","));
  const commas = (x, d) => grouped(fixed(x, d));  // f"{x:,.{d}f}"
  const intCommas = (n) => grouped(String(Math.trunc(n)));  // f"{n:,}" for an int
  const percent = (x) => fixed(x * 100, 0) + "%";  // f"{x:.0%}"
  const round = (x, d) => (x == null ? x : Number(fixed(x, d)));  // round(x, d): correctly rounded, like Python's
  // sum() of floats: Python 3.12+ adds with Neumaier's compensation
  function fsum(values) {
    let total = 0, c = 0;
    for (const x of values) {
      const t = total + x;
      c += Math.abs(total) >= Math.abs(x) ? (total - t) + x : (x - t) + total;
      total = t;
    }
    return c && Number.isFinite(c) ? total + c : total;
  }
  // repr() of a float
  function floatRepr(x) {
    if (!Number.isFinite(x)) return Number.isNaN(x) ? "nan" : x > 0 ? "inf" : "-inf";
    if (x === 0) return Object.is(x, -0) ? "-0.0" : "0.0";
    const [digits, exp] = x.toExponential().split("e"), e = Number(exp), sign = digits[0] === "-" ? "-" : "";
    const ds = digits.replace("-", "").replace(".", "");
    if (e < -4 || e >= 16) return sign + ds[0] + (ds.length > 1 ? "." + ds.slice(1) : "") + "e" + (e < 0 ? "-" : "+") + String(Math.abs(e)).padStart(2, "0");
    if (e < 0) return sign + "0." + "0".repeat(-e - 1) + ds;
    return sign + (ds.length > e + 1 ? ds.slice(0, e + 1) + "." + ds.slice(e + 1) : ds + "0".repeat(e + 1 - ds.length) + ".0");
  }
  // str(x) for what an attribute can hold (an int and a float with the same value both arrive as a JS number)
  function pyStr(x) {
    if (x == null) return "None";
    if (x === true) return "True";
    if (x === false) return "False";
    if (typeof x === "number") return Number.isInteger(x) ? String(x) : floatRepr(x);
    return String(x);
  }
  // json.dumps(value, sort_keys=True): the key that tells a repeated tool call from a new one
  function dumps(v) {
    if (v === null || v === undefined) return "null";
    if (v === true) return "true";
    if (v === false) return "false";
    if (typeof v === "number") return Number.isInteger(v) ? String(v) : Number.isFinite(v) ? floatRepr(v) : Number.isNaN(v) ? "NaN" : v > 0 ? "Infinity" : "-Infinity";
    if (typeof v === "string") return JSON.stringify(v).replace(/[\u007f-￿]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
    if (Array.isArray(v)) return "[" + v.map(dumps).join(", ") + "]";
    return "{" + Object.keys(v).sort().map((k) => dumps(k) + ": " + dumps(v[k])).join(", ") + "}";
  }
  const truthy = (x) => !(x == null || x === false || x === 0 || x === "" || (Array.isArray(x) && !x.length) ||
    (typeof x === "object" && !Array.isArray(x) && !Object.keys(x).length));
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const at = (o, k, dflt) => (has(o, k) ? o[k] : dflt);  // dict.get
  const median = (xs) => {
    const s = [...xs].sort((a, b) => a - b), n = s.length;
    return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
  };
  const utcDay = (ns) => new Date(Number(ns / 1000000n)).toISOString().slice(0, 10);

  // ---- OTLP JSON (runfiles.py): lowerCamelCase names, hex ids, integer enums, 64-bit integers as strings -----
  const isDict = (d) => d !== null && typeof d === "object" && !Array.isArray(d);
  function need(cond, what) { if (!cond) throw new TypeError(what); }
  function get(d, camel, dflt) {
    need(isDict(d), "expected an object");
    if (has(d, camel)) return d[camel];
    const snake = camel.replace(/[A-Z]/g, (c) => "_" + c.toLowerCase());
    return has(d, snake) ? d[snake] : dflt;
  }
  const list = (x) => { need(Array.isArray(x), "expected a list"); return x; };
  function int(v) {
    if (typeof v === "bigint") return v;
    if (typeof v === "boolean") return v ? 1n : 0n;
    if (typeof v === "number") { need(Number.isFinite(v), "not an integer"); return BigInt(Math.trunc(v)); }
    need(typeof v === "string" && /^\s*[+-]?\d+(_\d+)*\s*$/.test(v), `not an integer: ${JSON.stringify(v)}`);
    return BigInt(v.trim().replace(/_/g, ""));
  }
  function float(d) {  // float(): also " 1.5 ", "inf", "-Infinity" and "nan"
    if (typeof d === "number") return d;
    if (typeof d === "boolean") return d ? 1 : 0;
    need(typeof d === "string", "not a number");
    const t = d.trim().toLowerCase();
    if (/^[+-]?(inf|infinity)$/.test(t)) return t[0] === "-" ? -Infinity : Infinity;
    if (/^[+-]?nan$/.test(t)) return NaN;
    need(/^[+-]?(\d(_?\d)*\.?(\d(_?\d)*)?|\.\d(_?\d)*)(e[+-]?\d(_?\d)*)?$/.test(t), `not a number: ${JSON.stringify(d)}`);
    return Number(t.replace(/_/g, ""));
  }
  // (x or {}).get("values", [])
  const values = (x) => { const d = truthy(x) ? x : {}; need(isDict(d), "expected an object"); return at(d, "values", []); };
  function value(v) {
    if (!truthy(v)) return null;
    if (!isDict(v)) { need(typeof v === "string" || Array.isArray(v), "not an attribute value"); return null; }
    for (const k of ["stringValue", "string_value"]) if (has(v, k)) return v[k];
    for (const k of ["boolValue", "bool_value"]) if (has(v, k)) return truthy(v[k]);
    for (const k of ["intValue", "int_value"]) if (has(v, k)) return Number(int(v[k]));
    for (const k of ["doubleValue", "double_value"]) if (has(v, k)) return float(v[k]);
    for (const k of ["arrayValue", "array_value"]) if (has(v, k)) return list(values(v[k])).map(value);
    for (const k of ["kvlistValue", "kvlist_value"]) if (has(v, k)) return attrs(values(v[k]));
    for (const k of ["bytesValue", "bytes_value"]) if (has(v, k)) return v[k];
    return null;
  }
  function attrs(items) {
    const out = {};
    if (!truthy(items)) return out;
    for (const kv of list(items)) {
      need(isDict(kv) && has(kv, "key"), "an attribute with no key");
      out[kv.key] = value(at(kv, "value", null));
    }
    return out;
  }
  const isError = (status) => { const code = at(status || {}, "code", 0); return code === 2 || code === "STATUS_CODE_ERROR"; };
  const lower = (x, what) => { need(typeof x === "string", `${what} is missing`); return x.toLowerCase(); };

  // every span in one line of OTLP JSON, each with its resource's attributes; throws if the line is not OTLP JSON
  function parseLine(line) {
    const request = JSON.parse(line), out = [];
    for (const rs of list(get(request, "resourceSpans", []))) {
      need(isDict(rs), "expected an object");
      const resource = attrs(at(at(rs, "resource", null) || {}, "attributes", null));
      for (const ss of list(get(rs, "scopeSpans", []))) {
        need(isDict(ss), "expected an object");
        for (const s of list(at(ss, "spans", []))) {
          need(isDict(s), "expected an object");
          out.push([{
            trace_id: lower(get(s, "traceId"), "traceId"), span_id: lower(get(s, "spanId"), "spanId"),
            parent_id: lower(get(s, "parentSpanId") || "", "parentSpanId"), name: at(s, "name", ""),
            start_ns: int(get(s, "startTimeUnixNano", 0)), end_ns: int(get(s, "endTimeUnixNano", 0)), attrs: attrs(at(s, "attributes", null)),
            events: list(at(s, "events", [])).map((e) => { need(isDict(e), "expected an object"); return { name: at(e, "name", ""), attrs: attrs(at(e, "attributes", null)) }; }),
            error: isError(at(s, "status", null)),
          }, resource]);
        }
      }
    }
    return out;
  }

  // ---- one file, read whole (in the browser a file does not grow), in chunks so a big one does not freeze the page -----
  class TraceFile {
    constructor(name) {
      this.name = name;  // as the reader named it: a file name, or a path inside a dropped folder
      this.spans = new Map();
      this.resources = new Map();  // trace id -> resource attributes
      this.badLines = 0;  // lines that are not OTLP JSON, as runfiles.py counts them
      this.lines = 0;  // lines with something on them
      this.firstBad = null;  // {line, why}: the first line that could not be read, for the message
      this.torn = false;  // the last line had no newline and was not whole JSON: a writer stopped part-way (not counted)
      this._parts = [];
    }
    take(line) {
      if (!line.trim()) return;
      this.lines += 1;
      let found;
      try {
        found = parseLine(line);
      } catch (err) {
        this.badLines += 1;
        if (!this.firstBad) this.firstBad = { line: this.lines, why: String(err && err.message || err).slice(0, 160) };
        return;
      }
      for (const [span, resource] of found) {
        this.spans.set(span.span_id, span);
        if (!this.resources.has(span.trace_id)) this.resources.set(span.trace_id, resource);
      }
    }
    feed(chunk) {  // text, in any pieces
      const end = chunk.lastIndexOf("\n");
      if (end < 0) { this._parts.push(chunk); return; }
      this._parts.push(chunk.slice(0, end));
      const lines = this._parts.join("").split("\n");
      this._parts = [chunk.slice(end + 1)];
      for (const line of lines) this.take(line);
    }
    finish() {  // the last line, with no newline: read once it is whole JSON; otherwise the writer stopped part-way
      const rest = this._parts.join("");
      this._parts = [];
      if (!rest.trim()) return this;
      let whole = true;
      try { parseLine(rest); } catch (_) { whole = false; }
      if (whole) this.take(rest);
      else { this.torn = true; this.lines += 1; if (!this.firstBad) this.firstBad = { line: this.lines, why: "the last line is cut short" }; }
      return this;
    }
  }

  // path order as Python sorts Paths: part by part
  const byPath = (a, b) => {
    const x = a.name.split("/"), y = b.name.split("/");
    for (let i = 0; i < Math.min(x.length, y.length); i++) if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
    return x.length - y.length;
  };

  // ---- a set of files, read as one folder (runfiles.Folder) ---------------------------------
  class Folder {
    constructor(files, where) {
      this.files = [...files].sort(byPath);
      this.where = where;
      this.spans = new Map();
      this.resources = new Map();
      for (const f of this.files) {
        for (const [id, span] of f.spans) this.spans.set(id, span);
        for (const [trace, resource] of f.resources) if (!this.resources.has(trace)) this.resources.set(trace, resource);
      }
      this._traces = null;
    }
    get badLines() {  // lines that could not be read, per file
      const out = {};
      for (const f of this.files) if (f.badLines) out[f.name] = f.badLines;
      return out;
    }
    traces() {  // the spans of each trace, in start order
      if (!this._traces) {
        const sorted = [...this.spans.values()].sort((a, b) => (a.start_ns < b.start_ns ? -1 : a.start_ns > b.start_ns ? 1 : 0));
        this._traces = new Map();
        for (const s of sorted) {
          if (!this._traces.has(s.trace_id)) this._traces.set(s.trace_id, []);
          this._traces.get(s.trace_id).push(s);
        }
      }
      return this._traces;
    }
    fileOf(trace) {  // the first file (in name order) that holds spans of this trace
      const f = this.files.find((x) => x.resources.has(trace));
      return f ? f.name : null;
    }
    service(trace) { return pyStr(at(this.resources.get(trace) || {}, "service.name", "")); }
  }

  // ---- the runs index (runview.summarize) ------------------------------------------------------
  const rootOf = (spans) => spans.find((s) => s.attrs[SC.OPERATION] === SC.OP_INVOKE_AGENT) || null;
  const plain = (model) => { const s = String(model); return s.slice(s.lastIndexOf(":") + 1); };
  const afterColon = (s) => { const i = s.indexOf(":"); return (i < 0 ? s : s.slice(i + 1)).trim(); };  // s.split(":", 1)[-1].strip()
  const toInt = (x) => Math.trunc(Number(x));  // int()

  function labels(spans, root) {
    for (const s of (root ? [root] : []).concat(spans)) {
      const a = s.attrs;
      if (has(a, SC.USER_ID) || has(a, SC.CUSTOMER_ID) || has(a, SC.TAGS)) {
        const tags = a[SC.TAGS] || [];
        return [truthy(a[SC.USER_ID]) ? pyStr(a[SC.USER_ID]) : "", truthy(a[SC.CUSTOMER_ID]) ? pyStr(a[SC.CUSTOMER_ID]) : "",
          (Array.isArray(tags) ? tags : [tags]).map(pyStr)];
      }
    }
    return ["", "", []];
  }

  function summarize(spans, service, resource, nowNs, staleAfter = STALE_AFTER) {
    const root = rootOf(spans), ra = root ? root.attrs : {};
    const op = (s) => s.attrs[SC.OPERATION];
    const calls = spans.filter((s) => MODEL_OPS.includes(op(s))), tools = spans.filter((s) => op(s) === SC.OP_EXECUTE_TOOL);
    const guards = spans.filter((s) => truthy(s.attrs[SC.GUARD_LIMIT]));
    const models = [];
    for (const s of calls) {
      const m = at(s.attrs, SC.REQUEST_MODEL, s.name);
      if (!models.length || models[models.length - 1] !== m) models.push(m);
    }
    const costs = calls.filter((s) => !s.error).map((s) => at(s.attrs, SC.COST_USD, null));
    const cost = root ? at(ra, SC.RUN_COST_USD, null) : costs.some((c) => c == null) ? null : round(fsum(costs), 8);
    const start = root ? root.start_ns : spans[0].start_ns;
    const last = root ? root.end_ns : spans.reduce((m, s) => (s.end_ns > m ? s.end_ns : m), spans[0].end_ns);
    const reason = root ? at(ra, SC.RUN_END_REASON, "") : "running or interrupted";
    let status;
    if (!root) status = Number(nowNs - last) / 1e9 <= staleAfter ? "running" : "unfinished";
    else if (String(reason).startsWith("stopped")) status = "stopped";
    else if (String(reason).startsWith("error") || (!reason && root.error)) status = "error";
    else status = "completed";
    const downgrade = guards.find((g) => pyStr(at(g.attrs, SC.GUARD_ACTION, "")).startsWith("downgrade to ")) || null;
    const runId = truthy(ra[SC.RUN_ID]) ? ra[SC.RUN_ID] : ((spans.find((s) => truthy(s.attrs[SC.RUN_ID])) || { attrs: {} }).attrs[SC.RUN_ID] || "");
    const first = calls.length ? calls[0].attrs : {};  // until the run's own span arrives, its model calls carry its agent and budget
    const [user, customer, tags] = labels(spans, root);
    const r = {
      trace_id: spans[0].trace_id, run_id: pyStr(runId),
      agent: pyStr(truthy(ra[SC.AGENT_NAME]) ? ra[SC.AGENT_NAME] : at(first, SC.RUN_AGENT, "")), service, status,
      end_reason: reason || (status === "error" ? "error" : "completed"), stop: "", start_ns: start, last_ns: last,
      duration_ms: Number(last - start) / 1e6, spans: spans.length, model_calls: toInt(at(ra, SC.RUN_STEPS, calls.length)), tool_calls: tools.length,
      input_tokens: toInt(at(ra, SC.INPUT_TOKENS, calls.reduce((n, s) => n + at(s.attrs, SC.INPUT_TOKENS, 0), 0))),
      output_tokens: toInt(at(ra, SC.OUTPUT_TOKENS, calls.reduce((n, s) => n + at(s.attrs, SC.OUTPUT_TOKENS, 0), 0))),
      cost, budget_usd: at(ra, SC.BUDGET_USD, at(first, SC.BUDGET_USD, null)), budget_steps: at(ra, SC.BUDGET_STEPS, at(first, SC.BUDGET_STEPS, null)),
      models, downgraded_to: downgrade ? plain(pyStr(downgrade.attrs[SC.GUARD_ACTION]).replace(/^downgrade to /, "")) : "",
      stand_in: truthy(at(resource || {}, SC.STAND_IN, null)) || calls.some((s) => s.attrs[SC.PROVIDER] === "scripted"),
      user, customer, tags, day: utcDay(start),
      unexplained_tokens: calls.reduce((n, s) => n + toInt(at(s.attrs, SC.UNEXPLAINED_TOKENS, 0)), 0),
      unexplained_max: round(fsum(calls.map((s) => float(at(s.attrs, SC.UNEXPLAINED_MAX_USD, 0)))), 8),
      source: truthy(at(resource || {}, SC.SOURCE, null)) ? pyStr(resource[SC.SOURCE]) : "",
      billing: truthy(at(resource || {}, SC.BILLING, null)) ? pyStr(resource[SC.BILLING])
        : calls.length && calls.every((s) => s.attrs[SC.COST_SOURCE] === "local") ? "local" : "",
      parent: truthy(ra[SC.PARENT_RUN]) ? pyStr(ra[SC.PARENT_RUN]) : "", depth: truthy(ra[SC.DEPTH]) ? toInt(ra[SC.DEPTH]) : 0,
      waste_usd: truthy(ra[SC.WASTE_USD]) ? float(ra[SC.WASTE_USD]) : 0,
    };
    r.stop = stopWords(r, spans, guards);
    return r;
  }

  function stopWords(r, spans, guards) {
    if (r.status === "stopped") {
      const stop = [...guards].reverse().find((g) => g.attrs[SC.GUARD_ACTION] === "stop") || null;
      const limit = stop ? pyStr(stop.attrs[SC.GUARD_LIMIT]) : afterColon(r.end_reason);
      const value = stop ? pyStr(at(stop.attrs, SC.GUARD_VALUE, "")) : "";
      if (limit === "usd") return value === "unknown" ? "dollar limit: the model has no price" : r.budget_usd != null ? `dollar limit $${fixed(r.budget_usd, 2)}` : "dollar limit";
      if (SHARED_LIMITS.includes(limit)) {
        const a = stop ? stop.attrs : {};
        if (value === "unknown" || !has(a, SC.GUARD_LIMIT_USD)) return value === "unknown" ? "shared limit: the model has no price" : "shared limit";
        const per = pyStr(at(a, SC.GUARD_PERIOD, "")).length === 10 ? "a day" : "a month";
        const usd = float(a[SC.GUARD_LIMIT_USD]);
        return limit === "customer" || limit === "user" ? `${limit} ${pyStr(at(a, SC.GUARD_KEY, null))}: $${fixed(usd, 2)} ${per}` : `shared limit $${fixed(usd, 2)} ${per}`;
      }
      if (limit === "repeated_calls") return value ? `loop: ${value.split(" x").join(" ×")}` : "loop";
      if (limit === "steps") return `step limit ${truthy(r.budget_steps) ? pyStr(r.budget_steps) : value}`.trim();
      if (limit === "seconds") return value ? `time limit, ${value} s` : "time limit";
      if (limit === "tokens") return "token limit";
      return `${limit} limit`;
    }
    if (r.status === "error") {
      const kind = r.end_reason.includes(":") ? afterColon(r.end_reason) : "error";
      const failed = [...spans].reverse().find((s) => s.error && s.attrs[SC.OPERATION] !== SC.OP_INVOKE_AGENT) || null;
      if (!failed) return kind;
      const a = failed.attrs, where = truthy(a[SC.REQUEST_MODEL]) ? a[SC.REQUEST_MODEL] : truthy(a[SC.TOOL_NAME]) ? a[SC.TOOL_NAME] : failed.name;
      return `${kind} in ${pyStr(where)}`;
    }
    if (r.status === "unfinished") return "no end recorded";
    return "";
  }

  // every run in the folder, oldest first
  function summaries(folder, nowNs, staleAfter = STALE_AFTER) {
    const out = [];
    for (const [trace, spans] of folder.traces()) out.push(summarize(spans, folder.service(trace), folder.resources.get(trace), nowNs, staleAfter));
    return out.sort((a, b) => (a.start_ns < b.start_ns ? -1 : a.start_ns > b.start_ns ? 1 : 0));
  }

  // RunSummary.matches: every word must match; customer:X user:X tag:X day:X status:X match that field exactly
  function matches(r, query) {
    const hay = [r.run_id, r.trace_id, r.agent, r.service, r.status, r.stop, ...r.models.map(pyStr), r.user, r.customer, ...r.tags, r.day].join(" ").toLowerCase();
    const tagged = (name) => { const t = r.tags.find((x) => x.startsWith(name + ":")); return t === undefined ? "" : t.slice(name.length + 1); };
    const fields = { customer: [r.customer], user: [r.user], tag: r.tags, day: [r.day], status: [r.status], repo: [tagged("repo")], branch: [tagged("branch")] };
    for (const word of query.trim().toLowerCase().split(/\s+/).filter(Boolean)) {
      const i = word.indexOf(":"), name = i < 0 ? word : word.slice(0, i), val = word.slice(i + 1);
      if (i >= 0 && has(fields, name)) {
        if (!fields[name].some((v) => v.toLowerCase() === val)) return false;
      } else if (!hay.includes(word)) return false;
    }
    return true;
  }

  // ---- one run, step by step (runview.view_of) -------------------------------------------------
  function json(v) {
    if (typeof v !== "string") return v === undefined ? null : v;
    try { return JSON.parse(v); } catch (_) { return v; }
  }
  function content(a, events) {
    const found = {};
    for (const k of CONTENT) if (has(a, k)) found[k] = json(a[k]);
    for (const e of events) {
      const add = {};
      for (const [k, v] of Object.entries(e.attrs)) if (CONTENT.includes(k) && !has(found, k)) add[k] = json(v);
      Object.assign(found, add);
    }
    return found;
  }
  const money = (x) => (x == null ? "unknown" : x >= 1 ? `$${commas(x, 2)}` : `$${fixed(x, 4)}`);

  const STEP = {
    input_tokens: 0, output_tokens: 0, cache_read: 0, cache_write: 0, reasoning: 0, cost: null, total: null, reserved: null, cost_source: "",
    unexplained_tokens: 0, unexplained_max: null, error: "", guard_limit: "", guard_action: "", guard_value: "", guard_key: "", guard_limit_usd: null,
    guard_period: "", call_id: "", fingerprint: "", diff: null, content: {}, span_id: "",
  };

  class RunNotFound extends Error {}

  function viewOf(folder, { run = null, trace = null, nowNs, staleAfter = STALE_AFTER, runs = null } = {}) {
    const traces = folder.traces(), where = folder.where;
    runs = runs || summaries(folder, nowNs, staleAfter);
    if (!runs.length) throw new RunNotFound(`no spans in ${where}`);
    let chosen;
    if (trace != null) {
      chosen = runs.find((r) => r.trace_id === trace);
      if (!chosen) throw new RunNotFound(`no run with trace id ${trace.slice(0, 32)} in ${where}`);
    } else if (run) {
      const match = runs.filter((r) => r.run_id.startsWith(run) || r.trace_id.startsWith(run));
      if (!match.length) throw new RunNotFound(`no run ${run} in ${where}`);
      chosen = match[match.length - 1];
    } else chosen = runs[runs.length - 1];
    return buildView(traces.get(chosen.trace_id), chosen, runs, nowNs);
  }

  function buildView(mine, chosen, runs, nowNs) {
    const root = rootOf(mine);
    const t0 = root ? root.start_ns : mine[0].start_ns;
    const tEnd = root ? root.end_ns : mine.reduce((m, s) => (s.end_ns > m ? s.end_ns : m), mine[0].end_ns);
    const rows = [], models = [];
    let step = 0, total = 0, known = true;
    for (const s of mine) {
      if (s === root) continue;
      const a = s.attrs, op = a[SC.OPERATION];
      const base = { row: rows.length, start_ms: Number(s.start_ns - t0) / 1e6, ms: Number(s.end_ns - s.start_ns) / 1e6, span_id: s.span_id,
        error: s.error || has(a, SC.ERROR_TYPE) ? at(a, SC.ERROR_TYPE, "") : "", content: content(a, s.events) };
      if (MODEL_OPS.includes(op)) {
        step = toInt(at(a, SC.STEP, step + 1));
        const model = at(a, SC.REQUEST_MODEL, s.name);
        if (!models.length || models[models.length - 1] !== model) models.push(model);
        const usd = at(a, SC.COST_USD, null);
        if (usd == null && !s.error) known = false;
        else if (usd != null) total += usd;
        rows.push({ ...STEP, step, kind: "model", name: model, input_tokens: at(a, SC.INPUT_TOKENS, 0), output_tokens: at(a, SC.OUTPUT_TOKENS, 0),
          cache_read: at(a, SC.CACHE_READ_TOKENS, 0), cache_write: at(a, SC.CACHE_WRITE_TOKENS, 0), reasoning: at(a, SC.REASONING_TOKENS, 0),
          cost: usd, total: known ? total : null, reserved: at(a, SC.RESERVED_USD, null), cost_source: at(a, SC.COST_SOURCE, ""),
          unexplained_tokens: toInt(at(a, SC.UNEXPLAINED_TOKENS, 0)), unexplained_max: at(a, SC.UNEXPLAINED_MAX_USD, null),
          diff: json(at(a, SC.STATE_DIFF, null)), ...base });
      } else if (op === SC.OP_EXECUTE_TOOL) {
        const args = at(base.content, SC.TOOL_ARGUMENTS, null), result = at(base.content, SC.TOOL_RESULT, null);
        const fp = pyStr(at(a, SC.TOOL_NAME, "")) + (args != null ? dumps(args) : "");
        rows.push({ ...STEP, step, kind: "tool", name: at(a, SC.TOOL_NAME, s.name), call_id: at(a, SC.TOOL_CALL_ID, ""), total: known ? total : null,
          fingerprint: fp + "|" + (result != null ? dumps(result) : "?"), ...base });
      } else if (truthy(a[SC.GUARD_LIMIT])) {
        rows.push({ ...STEP, step, kind: "guard", name: a[SC.GUARD_LIMIT], guard_limit: a[SC.GUARD_LIMIT], guard_action: at(a, SC.GUARD_ACTION, ""),
          guard_value: at(a, SC.GUARD_VALUE, ""), guard_key: at(a, SC.GUARD_KEY, ""), guard_limit_usd: at(a, SC.GUARD_LIMIT_USD, null),
          guard_period: at(a, SC.GUARD_PERIOD, ""), total: known ? total : null, ...base });
      }
    }
    const ra = root ? root.attrs : {};
    const view = {
      trace_id: chosen.trace_id, run_id: chosen.run_id, agent: chosen.agent || "agent", service: chosen.service, finished: root !== null,
      end_reason: at(ra, SC.RUN_END_REASON, "running or interrupted"), duration_ms: Number(tEnd - t0) / 1e6,
      cost: root ? at(ra, SC.RUN_COST_USD, known ? total : null) : known ? total : null, cost_known: truthy(at(ra, SC.COST_KNOWN, known)),
      budget_usd: chosen.budget_usd, budget_steps: chosen.budget_steps, steps: at(ra, SC.RUN_STEPS, step), models, rows, repeats: findRepeats(rows),
      verdict: "", compared: "", started_ns: Number(t0), status: chosen.status, stop: chosen.stop, stand_in: chosen.stand_in,
      unexplained_tokens: chosen.unexplained_tokens, unexplained_max: chosen.unexplained_max, user: chosen.user, customer: chosen.customer, tags: chosen.tags,
      source: chosen.source, billing: chosen.billing, parent: chosen.parent,
      children: runs.filter((r) => r.parent && r.parent === chosen.trace_id).map((r) => ({ trace_id: r.trace_id, run_id: r.run_id, agent: r.agent, cost: r.cost })),
      ttl_assumed: mine.filter((s) => MODEL_OPS.includes(s.attrs[SC.OPERATION]) && truthy(s.attrs[SC.TTL_ASSUMED])).length,
      findings: findingsOf(ra[SC.FINDINGS]), waste_usd: chosen.waste_usd,
    };
    const quiet = Number(nowNs - chosen.last_ns) / 1e9;
    view.verdict = verdict(view, quiet);
    const same = runs.filter((r) => r.agent === view.agent && r.cost != null && r.trace_id !== view.trace_id).map((r) => r.cost);
    if (same.length >= 3 && truthy(view.cost)) {
      const m = median(same);
      if (m > 0) view.compared = `${fixed(view.cost / m, 1)}x the median of this agent's other ${same.length} runs.`;
    }
    return view;
  }

  function findingsOf(value) {
    const found = truthy(value) ? json(value) : [];
    return Array.isArray(found) ? found.filter(isDict) : [];
  }

  // runs of the same tool call, with only model calls (and guard blocks) in between
  function findRepeats(rows, atLeast = 3) {
    const out = [];
    let current = [], between = 0, pending = 0;
    const key = (r) => r.fingerprint.slice(0, r.fingerprint.lastIndexOf("|"));
    const close = () => {
      if (current.length >= atLeast) {
        const results = new Set(current.map((r) => r.fingerprint.slice(r.fingerprint.lastIndexOf("|") + 1)));
        out.push({ tool: current[0].name, count: current.length, first_step: current[0].step, last_step: current[current.length - 1].step,
          rows: current.map((r) => r.row), same_result: results.size === 1 && results.has("?") ? null : results.size === 1, cost: round(between, 8) });
      }
      current = []; between = 0;
    };
    for (const r of rows) {
      if (r.kind === "tool") {
        if (current.length && key(current[0]) !== key(r)) close();
        if (current.length) between += pending;
        pending = 0;
        current.push(r);
      } else if (r.kind === "model") pending += truthy(r.cost) ? r.cost : 0;
      else if (r.kind === "guard" && r.guard_action !== "block") close();
    }
    close();
    return out;
  }

  function ago(seconds) {
    const minutes = Math.trunc(Math.floor(seconds / 60));
    if (minutes < 60) return `${Math.max(minutes, 1)} min`;
    const hours = Math.floor(minutes / 60);
    return hours < 48 ? `${hours} h ${minutes % 60} min` : `${Math.floor(hours / 24)} days`;
  }

  const SOURCES = { "claude-code": "Claude Code", codex: "Codex" };
  const WASTE_KINDS = { retry_storm: "a retry storm", loop: "a loop", repeated_reads: "repeated reads", idle_cache: "idle cache expiry",
    subagents: "many subagents" };
  const HOOK_LIMITS = { usd: "dollar limit", tokens: "token limit", steps: "limit on model calls" };  // the guard as a coding agent's hook
  const BILLED = {  // how the dollars of an imported session are to be read, by who paid
    plan: "; plan-billed, so that is the API-equivalent price, not a charge on the plan.",
    api: "; billed to an API key.",
    local: "; a local model, no API cost.",
    unknown: "; which credential paid (a plan or an API key) was not recorded.",
  };

  // the run in one plain sentence: how it ended, and why
  function verdict(v, quiet = 0) {
    const lastGuard = [...v.rows].reverse().find((r) => r.kind === "guard" && r.guard_action === "stop") || null;
    const downgrade = v.rows.find((r) => r.kind === "guard" && pyStr(r.guard_action).startsWith("downgrade")) || null;
    const reason = pyStr(v.end_reason);
    let text;
    if (!v.finished && v.status === "unfinished") {
      text = `No end was recorded, and nothing new has been written for ${ago(quiet)}: the process most likely stopped ` +
        `before the run ended. ${v.rows.length} steps were recorded.`;
    } else if (!v.finished) text = `Still running, or the process stopped before the run ended: ${v.rows.length} steps recorded so far.`;
    else if (reason === "completed" && v.source) {
      text = `${at(SOURCES, v.source, v.source)} ${v.parent ? "subagent (" + v.agent + ")" : "session"}: ${pyStr(v.steps)} model calls`;
      text += v.cost != null ? ` for ${money(v.cost)} at API list prices` : "";
      text += at(BILLED, v.billing, BILLED.unknown);
    } else if (reason === "completed" && v.billing === "local") {
      text = `Completed in ${pyStr(v.steps)} model calls on a local model, no API cost.`;
    } else if (reason === "completed") {
      const share = truthy(v.budget_usd) && v.cost != null ? ` (${percent(v.cost / v.budget_usd)} of the $${fixed(v.budget_usd, 2)} budget)` : "";
      text = `Completed in ${pyStr(v.steps)} model calls for ${money(v.cost)}${share}.`;
    } else if (reason.startsWith("stopped") && lastGuard && v.source) {
      const limit = pyStr(lastGuard.guard_limit), value = pyStr(lastGuard.guard_value);
      if (limit === "repeated_calls") {
        text = `Stopped by the guard after model call ${lastGuard.step}: ${value.split(" x")[0]} kept getting the same result for the same ` +
          "arguments, was refused once, and was asked for again.";
      } else text = `Stopped by the guard after model call ${lastGuard.step}: the session reached its ${at(HOOK_LIMITS, limit, limit + " limit")} (${value}).`;
      text += v.cost != null ? ` ${pyStr(v.steps)} model calls for ${money(v.cost)} at API list prices` : ` ${pyStr(v.steps)} model calls`;
      text += at(BILLED, v.billing, BILLED.unknown);
    } else if (reason.startsWith("stopped") && lastGuard) {
      const limit = pyStr(lastGuard.guard_limit), value = pyStr(lastGuard.guard_value), after = `after model call ${lastGuard.step}`;
      if (limit === "usd" && value === "unknown") text = `Stopped by the guard ${after}: the model has no price, so a dollar limit cannot be enforced.`;
      else if (limit === "usd") {
        text = `Stopped by the guard ${after}: the next call could have brought the total to $${fixed(float(value), 4)}, ` +
          `over the $${fixed(v.budget_usd, 2)} limit. Spent ${money(v.cost)}.`;
      } else if (SHARED_LIMITS.includes(limit) && value === "unknown") text = `Stopped by the guard ${after}: the model has no price, so the shared dollar limits cannot be enforced.`;
      else if (SHARED_LIMITS.includes(limit) && lastGuard.guard_limit_usd != null) {
        const who = { customer: `customer ${pyStr(lastGuard.guard_key)}`, user: `user ${pyStr(lastGuard.guard_key)}` }[limit] || "everything on this budget";
        text = `Stopped by the guard ${after}: the next call could have brought ${who} to $${fixed(float(value), 4)} for ${pyStr(lastGuard.guard_period)}, ` +
          `over its shared limit of $${fixed(lastGuard.guard_limit_usd, 2)} (spent and held across every run and process). ` +
          `This run spent ${money(v.cost)}.`;
      } else if (limit === "repeated_calls") text = `Stopped by the guard ${after}: ${value.split(" x")[0]} kept getting the same result for the same arguments, was blocked once, and was called again.`;
      else if (limit === "steps") text = `Stopped by the guard at the step limit of ${value}.`;
      else if (limit === "tokens") text = `Stopped by the guard ${after}: the next call could have crossed the token limit (${value} used).`;
      else text = `Stopped by the guard ${after}: the ${limit} limit was reached (${value}).`;
    } else if (reason.startsWith("error")) {
      const failed = [...v.rows].reverse().find((r) => truthy(r.error)) || null;
      const where = failed ? ` in ${pyStr(failed.name)} at model call ${failed.step}` : "";
      const i = reason.indexOf(": ");
      text = `Ended with an error (${i < 0 ? reason : reason.slice(i + 2)})${where}.`;
    } else text = `Ended: ${reason}.`;
    if (v.source && v.children.length) {
      const spent = v.children.map((c) => c.cost), n = v.children.length;
      const more = spent.every((c) => c != null) ? money(fsum(spent)) : "an amount not all priced";
      text += ` ${n} subagent${n !== 1 ? "s" : ""} spent ${more} more, in ${n === 1 ? "its" : "their"} own run${n !== 1 ? "s" : ""}.`;
    }
    if (v.findings.length) {
      const n = v.findings.length, kinds = [];
      for (const f of v.findings) {
        const word = at(WASTE_KINDS, pyStr(f.kind), pyStr(f.kind));
        if (!kinds.includes(word)) kinds.push(word);
      }
      text += ` ${n} waste pattern${n !== 1 ? "s" : ""} found` + (truthy(v.waste_usd) ? `, about ${money(v.waste_usd)}` : "") + `: ${kinds.join(", ")}.`;
    }
    if (v.ttl_assumed && v.cost != null) {
      text += ` ${v.ttl_assumed} model call${v.ttl_assumed !== 1 ? "s" : ""} wrote to the cache without saying for how long; ` +
        "priced at the 5-minute rate, the cost may be low.";
    }
    if (downgrade) {
      const to = pyStr(downgrade.guard_action).replace(/^downgrade to /, "").split(":");
      text += ` Moved to ${to[to.length - 1]} after model call ${downgrade.step}.`;
    }
    if (v.unexplained_tokens) {
      const calls = v.rows.filter((r) => r.kind === "model" && r.unexplained_tokens);
      const upto = v.unexplained_max ? `; at the output price they would add up to ${money(v.unexplained_max)}`
        : calls.every((r) => r.cost_source === "provider_reported") ? "; the provider reported this cost itself, so it includes them" : "";
      text += ` Cost may be low: the provider's totals hold ${intCommas(v.unexplained_tokens)} tokens that none of its usage fields explain, ` +
        `on ${calls.length} of ${v.rows.filter((r) => r.kind === "model").length} model calls, and they are not priced${upto}.`;
    }
    if (!v.cost_known) {
      const unpriced = [...new Set(v.rows.filter((r) => r.kind === "model" && r.cost == null).map((r) => pyStr(r.name)))].sort();
      text += ` Cost unknown: ${unpriced.join(", ")} ${unpriced.length === 1 ? "is" : "are"} not in the price table.`;
    }
    return text;
  }

  // ---- cost added up by customer, user, day, repository or branch (spend.breakdown) ------------------
  function breakdown(runs, by) {
    if (!BY.includes(by)) throw new Error(`by is one of ${BY.join(", ")}`);
    const groups = new Map();
    const tag = (r, name) => { const t = (r.tags || []).find((x) => x.startsWith(name + ":")); return t === undefined ? "" : t.slice(name.length + 1); };
    const keyOf = (r) => {
      if (by === "repo") return tag(r, "repo");
      if (by === "branch") { const b = tag(r, "branch"), repo = tag(r, "repo"); return b && repo ? `${b} (${repo})` : b; }
      return ({ customer: r.customer, user: r.user, day: r.day })[by];
    };
    const otherOf = (r) => (by === "repo" || by === "branch" ? r.user : ({ customer: r.user, user: r.customer, day: r.customer })[by]);
    for (const r of runs) {
      const k = keyOf(r);
      let g = groups.get(k);
      if (!g) {
        g = { key: k, runs: 0, model_calls: 0, input_tokens: 0, output_tokens: 0, cost: 0, unknown_cost_runs: 0, stopped: 0, stand_in: 0,
          unexplained_tokens: 0, unexplained_max: 0, first_ns: r.start_ns, last_ns: r.last_ns, share: 0, others: [] };
        groups.set(k, g);
      }
      g.runs += 1; g.model_calls += r.model_calls; g.input_tokens += r.input_tokens; g.output_tokens += r.output_tokens;
      if (r.cost == null) g.unknown_cost_runs += 1; else g.cost += r.cost;
      g.stopped += r.status === "stopped" ? 1 : 0; g.stand_in += r.stand_in ? 1 : 0;
      g.unexplained_tokens += r.unexplained_tokens; g.unexplained_max += r.unexplained_max;
      if (r.start_ns < g.first_ns) g.first_ns = r.start_ns;
      if (r.last_ns > g.last_ns) g.last_ns = r.last_ns;
      const other = otherOf(r);
      if (other && !g.others.includes(other)) g.others.push(other);
    }
    const all = [...groups.values()], total = fsum(all.map((g) => g.cost));
    for (const g of all) {
      g.cost = round(g.cost, 8);
      g.share = total > 0 ? g.cost / total : 0;
      g.others.sort();
    }
    if (by === "day") return all.sort((a, b) => (a.key < b.key ? 1 : a.key > b.key ? -1 : 0));
    return all.sort((a, b) => (a.key === "") - (b.key === "") || b.cost - a.cost || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  }
  const asDicts = (groups) => groups.map((g) => ({ ...g, cost_known: g.unknown_cost_runs === 0 && g.unexplained_tokens === 0 }));

  // of the shared budgets' ledgers, the newest day's (and month's) that have a limit, and the one for everything (ui.current_limits)
  function currentLimits(ledgers) {
    const latest = new Map();
    for (const r of [...ledgers].sort((a, b) => (a.period < b.period ? -1 : a.period > b.period ? 1 : 0))) latest.set(r.period.length, r.period);
    const periods = new Set(latest.values());
    return ledgers.filter((r) => periods.has(r.period) && (r.limit_usd != null || r.scope === "all"))
      .map((r) => ({ ...r, left: r.limit_usd == null ? null : r.limit_usd - r.spent - r.held }));
  }


  // ---- how a plan's usage limits were used (planuse.explain) ---------------------------------------------
  const WINDOW_NS = 5n * 3600n * 1000000000n, WEEK_NS = 7n * 24n * 3600n * 1000000000n, JUMP = 1.5, BEFORE = 3;
  const PLAN_NAMES = { "claude-code": "Claude Code", codex: "Codex" };
  const PLAN_NOTE_CODEX = "The sessions do not say how a plan's limits weigh input, cached input and output tokens, so shares here are by price at API " +
    "list rates; tokens are shown beside them. Windows start at the first call not already in one.";
  const PLAN_NOTE = "Anthropic does not publish how a plan's limits weigh input, output and cache tokens, so shares here are by price at API " +
    "list rates; tokens are shown beside them. Windows start at the first call not already in one, as Claude's do.";
  function promptText(attrs) {
    const raw = attrs[SC.INPUT_MESSAGES];
    let messages;
    try { messages = typeof raw === "string" ? JSON.parse(raw) : []; } catch (_) { return ""; }
    for (const m of Array.isArray(messages) ? messages : []) {
      for (const p of isDict(m) && Array.isArray(m.parts) ? m.parts : []) {
        if (isDict(p) && typeof p.content === "string") {
          const t = p.content.split(/\s+/).filter(Boolean).join(" "), cps = [...t];
          return cps.length <= 80 ? t : cps.slice(0, 80).join("") + "…";
        }
      }
    }
    return "";
  }
  const ms = (ns) => Number(ns / 1000000n);
  function planUse(runs, traces) {
    const every = runs.filter((r) => r.source && r.billing !== "api" && r.billing !== "local");
    const sources = [...new Set(every.map((r) => r.source))].sort();
    let source = null;
    if (sources.length > 1) {  // different plans: the one used most recently
      let best = every[0];
      for (const r of every) if (r.last_ns > best.last_ns || (r.last_ns === best.last_ns && r.run_id > best.run_id)) best = r;
      source = best.source;
    }
    const chosen = every.filter((r) => source === null || r.source === source);
    const byTrace = new Map(chosen.map((r) => [r.trace_id, r]));
    const promptOf = new Map(), texts = new Map(), calls = [];
    const K = (trace, prompt) => trace + "\u0000" + prompt;
    for (const r of chosen) {
      const spans = traces.get(r.trace_id) || [];
      const byId = new Map(spans.map((s) => [s.span_id, s]));
      for (const s of spans) {
        const a = s.attrs;
        if (truthy(a[SC.CHILD_RUN]) && byId.has(s.parent_id)) promptOf.set(pyStr(a[SC.CHILD_RUN]), [r.trace_id, pyStr(byId.get(s.parent_id).attrs[SC.PROMPT_ID] || "")]);
        if (MODEL_OPS.includes(a[SC.OPERATION])) {
          const prompt = pyStr(a[SC.PROMPT_ID] || ""), key = K(r.trace_id, prompt);
          if (!texts.get(key)) texts.set(key, promptText(a));
          const usd = at(a, SC.COST_USD, null);
          calls.push([s.end_ns, r.trace_id, prompt, usd == null ? null : float(usd), toInt(at(a, SC.INPUT_TOKENS, 0)) + toInt(at(a, SC.OUTPUT_TOKENS, 0)),
            toInt(at(a, SC.CACHE_WRITE_TOKENS, 0))]);
        }
      }
    }
    const owner = (trace, prompt) => {
      let seen = 0;
      while (promptOf.has(trace) && seen < 64) { [trace, prompt] = promptOf.get(trace); seen += 1; }
      return [trace, prompt];
    };
    calls.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0));
    const rows = calls.map(([end, trace, prompt, usd, tokens, writes]) => [end, owner(trace, prompt), usd, tokens, writes]);
    const blocks = (span) => {
      const out = [];
      for (const row of rows) {
        if (out.length && row[0] < out[out.length - 1][0][0] + span) out[out.length - 1].push(row);
        else out.push([row]);
      }
      return out;
    };
    const weeks = [], weekOf = [];
    for (const b of blocks(WEEK_NS)) {
      const usd = round(fsum(b.map((r) => r[2] || 0)), 8);
      weeks.push({ start_ms: ms(b[0][0]), end_ms: ms(b[0][0] + WEEK_NS), usd, tokens: b.reduce((n, r) => n + r[3], 0), calls: b.length,
        prompts: new Set(b.map((r) => K(...r[1]))).size, unpriced: b.filter((r) => r[2] == null).length });
      weekOf.push([b[0][0], b[0][0] + WEEK_NS, usd]);
    }
    const windows = [];
    for (const b of blocks(WINDOW_NS)) {
      const usd = round(fsum(b.map((r) => r[2] || 0)), 8), tokens = b.reduce((n, r) => n + r[3], 0);
      const per = new Map();
      for (const r of b) {
        const k = K(...r[1]);
        if (!per.has(k)) per.set(k, [r[1], 0, 0, 0]);
        const p = per.get(k);
        p[1] += r[2] || 0; p[2] += r[3]; p[3] += 1;
      }
      const week = weekOf.find((w) => w[0] <= b[0][0] && b[0][0] < w[1]) || null;
      const top = [...per.values()].sort((x, y) => (y[1] - x[1]) || (y[2] - x[2]) ||
        (x[0][0] < y[0][0] ? -1 : x[0][0] > y[0][0] ? 1 : x[0][1] < y[0][1] ? -1 : x[0][1] > y[0][1] ? 1 : 0)).slice(0, 3);
      windows.push({ start_ms: ms(b[0][0]), end_ms: ms(b[0][0] + WINDOW_NS), usd, tokens, calls: b.length, prompts: per.size,
        unpriced: b.filter((r) => r[2] == null).length, week_share: week && week[2] > 0 ? round(usd / week[2], 4) : null,
        top: top.map(([k, u, t, n]) => ({ trace_id: k[0], run_id: byTrace.has(k[0]) ? byTrace.get(k[0]).run_id : "", prompt: texts.get(K(...k)) || "",
          usd: round(u, 8), tokens: t, calls: n, share: usd > 0 ? round(u / usd, 4) : tokens ? round(t / tokens, 4) : null })) });
    }
    const days = new Map();
    for (const r of rows) {
      const day = utcDay(r[0]);
      if (!days.has(day)) days.set(day, [0, 0, 0, new Set(), 0]);
      const d = days.get(day);
      d[0] += r[2] || 0; d[1] += r[3]; d[2] += r[4]; d[3].add(K(...r[1])); d[4] += 1;
    }
    const dayRows = [...days.keys()].sort().map((day) => {
      const [usd, tokens, writes, prompts, n] = days.get(day);
      return { day, usd: round(usd, 8), tokens, prompts: prompts.size, calls: n, usd_per_prompt: prompts.size ? round(usd / prompts.size, 8) : 0,
        write_share: tokens ? round(writes / tokens, 4) : 0, flags: [] };
    });
    dayRows.forEach((d, i) => {
      const before = dayRows.slice(0, i);
      if (before.length < BEFORE) return;
      for (const [field, words] of [["usd_per_prompt", "price per prompt"], ["write_share", "share of tokens written to the cache"]]) {
        const m = median(before.map((x) => x[field]));
        if (m > 0 && d[field] >= JUMP * m) {
          d.flags.push({ field, times: round(d[field] / m, 2), text: `${words} ${fixed(d[field] / m, 1)}x the median of the ${before.length} days before` });
        }
      }
    });
    const shown = source || (sources.length ? sources[0] : "");
    let note = shown === "codex" ? PLAN_NOTE_CODEX : PLAN_NOTE;
    if (sources.length > 1) note += ` This is ${PLAN_NAMES[shown] || shown}'s; the sessions of ${sources.filter((x) => x !== shown).map((x) => PLAN_NAMES[x] || x).join(" and ")} ` +
      "are on a different plan and are left out.";
    return { note, source: shown, runs: chosen.length, windows, weeks, days: dayRows, billing: [...new Set(chosen.map((r) => r.billing || "unknown"))].sort() };
  }

  // ---- what the pages are given: the same JSON as the viewer's /api/runs, /api/costs and /api/run ----------------
  const plainNs = (r) => ({ ...r, start_ns: Number(r.start_ns), last_ns: Number(r.last_ns) });  // as a browser has them after JSON.parse

  class Model {
    // files: TraceFile objects; where: how the pages name what was read; ledgers: a shared budgets' ledgers (budgets.json), if any
    constructor(files, { where = "", nowNs = BigInt(Date.now()) * 1000000n, ledgers = [], budgets = "", staleAfter = STALE_AFTER } = {}) {
      this.folder = new Folder(files, where);
      this.nowNs = nowNs;
      this.staleAfter = staleAfter;
      this.ledgers = ledgers;
      this.budgets = budgets;
      this.runs = summaries(this.folder, nowNs, staleAfter);
      this.counts = Object.fromEntries(STATUSES.map((s) => [s, this.runs.filter((r) => r.status === s).length]));
    }
    base() {
      return { version: 1, now_ns: Number(this.nowNs), where: this.folder.where, exists: true, files: this.folder.files.length, spans: this.folder.spans.size };
    }
    index() {
      return { ...this.base(), unreadable: this.folder.badLines, counts: this.counts, total: this.runs.length,
        stand_in: this.runs.filter((r) => r.stand_in).length, runs: [...this.runs].reverse().map(plainNs) };
    }
    costs(by = "customer", status = "", q = "") {
      const shown = this.runs.filter((r) => (!status || r.status === status) && (!q || matches(r, q)));
      const groups = breakdown(shown, by);
      return { ...this.base(), by, status: status || "", q: q || "", counts: this.counts, total: this.runs.length, shown: shown.length,
        stand_in: shown.filter((r) => r.stand_in).length, cost: round(fsum(groups.map((g) => g.cost)), 8),
        unknown_cost_runs: groups.reduce((n, g) => n + g.unknown_cost_runs, 0), days: [...new Set(shown.map((r) => r.day))].sort(),
        groups: asDicts(groups).map((g) => ({ ...g, first_ns: Number(g.first_ns), last_ns: Number(g.last_ns) })),
        limits: currentLimits(this.ledgers), budgets: this.budgets, plan: planUse(shown, this.folder.traces()) };
    }
    run(trace) {  // one run's view, or null
      try {
        return viewOf(this.folder, { trace, nowNs: this.nowNs, staleAfter: this.staleAfter, runs: this.runs });
      } catch (err) {
        if (err instanceof RunNotFound) return null;
        throw err;
      }
    }
    fileOf(trace) { return this.folder.fileOf(trace); }
  }

  const api = { SC, STATUSES, BY, STALE_AFTER, TraceFile, Folder, Model, RunNotFound, parseLine, summaries, viewOf, verdict, findRepeats,
    breakdown, asDicts, currentLimits, matches, fixed, round, fsum, floatRepr, pyStr, dumps, planUse };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.AgentTracerTraces = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
