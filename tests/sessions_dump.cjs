// What the in-browser importer (web/sessions.js) makes of some coding-agent transcripts, as JSON, for
// tests/test_sessions.py to hold against what `agent-tracer import` makes of the same files.
//
//   node tests/sessions_dump.cjs --tables FILE --root DIR [--source claude-code|codex] [--content masked|none] [--billing B] [--user U] FILE...
//
// Prints the import's figures, with each run file's name and OTLP JSON lines.
"use strict";
const fs = require("fs");
const path = require("path");
const S = require("../src/agent_tracer/web/sessions.js");

const args = process.argv.slice(2);
let root = ".", tables = null, source = "claude-code";
const options = {}, files = [];
for (let i = 0; i < args.length; i++) {
  if (args[i] === "--root") root = args[++i];
  else if (args[i] === "--tables") tables = JSON.parse(fs.readFileSync(args[++i], "utf8"));
  else if (args[i] === "--source") source = args[++i];
  else if (args[i] === "--content") options.content = args[++i];
  else if (args[i] === "--billing") options.billing = args[++i];
  else if (args[i] === "--user") options.user = args[++i];
  else files.push(args[i]);
}
const read = files.map((f) => [path.relative(root, f).split(path.sep).join("/"), fs.readFileSync(f, "utf8")]);
const started = process.hrtime.bigint();
const out = source === "codex" ? S.importCodex(read, options, tables) : S.importClaudeCode(read, options, tables);
delete out.traces;
out.ms = Number(process.hrtime.bigint() - started) / 1e6;
out.sniffed = read.map(([name, text]) => [name, S.sniff(text)]);
process.stdout.write(JSON.stringify(out));
