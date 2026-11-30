// What the in-browser viewer (web/traces.js) makes of some trace files, as JSON, for tests/test_live.py to hold
// against what the Python viewer makes of the same files.
//
//   node tests/live_dump.cjs --root DIR --now NS [--q WORDS]... [--budgets FILE] FILE...
//
// Prints {"index": ..., "costs": {"<by>-<status or all>": ..., "q:<words>": ...}, "views": {"<trace id>": ...}}.
"use strict";
const fs = require("fs");
const path = require("path");
const zlib = require("zlib");
const T = require("../src/agent_tracer/web/traces.js");

const args = process.argv.slice(2);
let root = ".", now = null, budgets = null;
const queries = [], files = [];
for (let i = 0; i < args.length; i++) {
  if (args[i] === "--root") root = args[++i];
  else if (args[i] === "--now") now = BigInt(args[++i]);
  else if (args[i] === "--q") queries.push(args[++i]);
  else if (args[i] === "--budgets") budgets = args[++i];
  else files.push(args[i]);
}

const read = files.map((file) => {
  let bytes = fs.readFileSync(file);
  if (bytes[0] === 0x1f && bytes[1] === 0x8b) bytes = zlib.gunzipSync(bytes);
  const f = new T.TraceFile(path.relative(root, file).split(path.sep).join("/").replace(/\.gz$/, ""));
  const text = new TextDecoder().decode(bytes);
  for (let at = 0; at < text.length; at += 65536) f.feed(text.slice(at, at + 65536));  // in pieces, as a stream gives them
  return f.finish();
});
const ledgers = budgets ? JSON.parse(fs.readFileSync(budgets, "utf8")) : [];
const model = new T.Model(read, { where: root, nowNs: now, ledgers, budgets: budgets || "" });
const out = { index: model.index(), costs: {}, views: {}, torn: read.filter((f) => f.torn).map((f) => f.name) };
for (const by of T.BY) for (const status of ["", ...T.STATUSES]) out.costs[`${by}-${status || "all"}`] = model.costs(by, status, "");
for (const q of queries) out.costs[`q:${q}`] = model.costs("customer", "", q);
for (const r of model.runs) out.views[r.trace_id] = model.run(r.trace_id);
process.stdout.write(JSON.stringify(out, (k, v) => (typeof v === "bigint" ? Number(v) : v)));
