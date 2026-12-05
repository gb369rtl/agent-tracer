// The in-browser viewer: the landing page's "Try it live". A visitor opens trace files (or the sample traces), this page
// reads them with traces.js, in the browser, and shows them in the viewer's own pages (runs.js, costs.js, recorder.js),
// mounted one at a time in this document. Nothing is uploaded and nothing is stored: the files live in this tab's
// memory, so a reload forgets them. The only requests after the page has loaded are for the sample, from this site.
//
// Views live in the address's fragment, so the back button works: #file/runs?status=stopped, #file/costs?by=day,
// #file/run/<trace id>, and the same under #sample/ (the sample is fetched again after a reload; a visitor's file is not).
(() => {
  "use strict";
  const T = window.AgentTracerTraces, S = window.AgentTracerSessions;
  const $ = (sel, root = document) => root.querySelector(sel);
  const about = $("#about"), view = $("#view"), box = $("#try");
  const state = $(".try-state", box), opened = $(".try-open", box), buttons = [...box.querySelectorAll(".drop button")];
  const filesInput = $("#try-files"), folderInput = $("#try-folder");
  const MAX_BYTES = 512 * 1024 * 1024;  // more than this is better read by `agent-tracer ui`, which reads a folder as it grows
  const KINDS = /\.(jsonl|ndjson)(\.gz)?$/i;  // what a folder is read for (runfiles.py reads *.jsonl, and skips hidden folders)
  const KIND_NAMES = { "claude-code": "Claude Code", codex: "Codex" };
  const HINT = "agent-tracer reads Claude Code's session files (<code>~/.claude/projects</code>), Codex's (<code>~/.codex/sessions</code>) and OTLP JSON Lines: one OTLP/HTTP JSON " +
    "request per line, as <code>at.run</code>'s run files, a <code>DiskSpool</code>'s segments and the OpenTelemetry Collector's file exporter write them.";
  const PAID_WORDS = { plan: "plan-billed: the API-equivalent price, not a charge", api: "billed to an API key",
    unknown: "API-equivalent; who paid was not recorded" };
  const billing = $("#try-billing");
  let model = null, source = "", controller = null, busy = false, reopen = null;  // reopen: what to read again when "who paid" changes

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const plural = (n, word) => `${n.toLocaleString("en-US")} ${word}${n === 1 ? "" : "s"}`;
  const mb = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : n >= 1e3 ? Math.round(n / 1e3) + " KB" : plural(n, "byte"));
  // let the page paint and take input between pieces of a big file (a timer would be slowed to once a second in a hidden tab)
  const breathe = () => (window.scheduler && scheduler.yield ? scheduler.yield() : new Promise((done) => {
    const ch = new MessageChannel();
    ch.port1.onmessage = () => done();
    ch.port2.postMessage(0);
  }));

  // ---- what the viewer's pages are given (window.LOCAL, read by runs.js and costs.js) -------------------
  const route = () => {
    const h = location.hash.slice(1), q = h.indexOf("?");
    const [src = "", page = "", ...rest] = (q < 0 ? h : h.slice(0, q)).split("/");
    return { src, page, arg: rest.join("/"), query: q < 0 ? "" : h.slice(q + 1) };
  };
  const LOCAL = {
    href: (path) => `#${source}/${path}`,
    query: () => route().query,
    replace: (page, params) => { const p = String(params); history.replaceState(null, "", LOCAL.href(page) + (p ? "?" + p : "")); },
    index: () => model.index(),
    costs: (by, status, q) => model.costs(by, status, q),
  };

  // ---- the try box's line: what is happening, or what went wrong ----------------------------------------
  function say(html, kind = "") {
    state.innerHTML = html;
    state.className = "try-state" + (kind ? " " + kind : "");
    state.hidden = !html;
  }
  function fail(html) {
    say(html, "problem");
    if (about.hidden) location.hash = "try";
  }

  // ---- reading files -----------------------------------------------------------------------------------
  async function readBlob(name, blob, progress) {
    const f = new T.TraceFile(name);
    const head = new Uint8Array(await blob.slice(0, 2).arrayBuffer());
    const gz = head[0] === 0x1f && head[1] === 0x8b;
    let stream = blob.stream();
    if (gz) {
      if (typeof DecompressionStream !== "function") throw new Error(`${name} is gzipped, and this browser cannot unpack it: unzip it first`);
      stream = stream.pipeThrough(new DecompressionStream("gzip"));
    }
    const reader = stream.pipeThrough(new TextDecoderStream()).getReader();
    let last = performance.now(), read = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        f.feed(value);
        read += value.length;
        if (performance.now() - last > 40) { progress(read, gz); await breathe(); last = performance.now(); }
      }
    } catch (err) {
      throw new Error(gz ? `${name} looks gzipped but could not be unpacked (${err.message || err})` : `${name} could not be read (${err.message || err})`);
    }
    return f.finish();
  }

  // why one file showed nothing, in a clause
  function reason(r) {
    const name = `<b>${esc(r.name)}</b>`;
    if (r.error) return esc(r.error);
    if (!r.file.lines) return `${name} is empty`;
    const bad = r.file.badLines + (r.file.torn ? 1 : 0), first = r.file.firstBad;
    if (bad === r.file.lines) {
      return `${name} is not a trace file this viewer can read: ${bad === 1 ? "its one line is not" : `none of its ${plural(bad, "line")} is`} ` +
        `OTLP JSON (line ${first.line}: ${esc(first.why)})`;
    }
    return `${name} holds no spans: its lines are JSON, but none has <code>resourceSpans</code> with spans in them`;
  }
  function refusal(results) {
    const doc = results.some((r) => r.pretty) ? " It looks like one JSON document spread over several lines: put it on one line " +
      "(<code>jq -c . FILE &gt; FILE.jsonl</code>) and open that." : "";
    const more = results.length > 3 ? `; and ${results.length - 3} more files like them` : "";
    return `${results.slice(0, 3).map(reason).join("; ")}${more}.${doc} ${HINT}`;
  }

  // a Claude Code session file or a Codex rollout, told by what is in it (a user's or an assistant's message with a session id;
  // a session_meta line), not its name: "claude-code", "codex", or "" for anything else
  async function transcriptKind(blob) {
    const head = new Uint8Array(await blob.slice(0, 2).arrayBuffer());
    if (head[0] === 0x1f && head[1] === 0x8b) return "";
    const kind = S.sniff(await blob.slice(0, 1 << 20).text());
    return kind === "claude-code" || kind === "codex" ? kind : "";
  }

  // what the import did, in a sentence or two
  function importWords(r, kind) {
    const sessions = r.runs - r.subagents;
    let text = `Read ${plural(sessions, KIND_NAMES[kind] + " session")}${r.subagents ? ` and ${plural(r.subagents, "subagent run")}` : ""}: ` +
      `${plural(r.model_calls, "model call")}, $${r.cost >= 1 ? T.fixed(r.cost, 2) : T.fixed(r.cost, 4)}${r.unpriced.length ? " and more" : ""} at API list prices ` +
      `(${PAID_WORDS[billing ? billing.value : "unknown"]}).`;
    const once = kind === "codex"
      ? [r.copies ? `${plural(r.copies, "token_count")} repeating figures already counted` : "",
        r.replays ? `${plural(r.replays, "request")} replayed in a subagent's or fork's rollout` : ""].filter(Boolean)
      : [r.copies ? `${plural(r.copies, "response")} copied into a later session's file` : "",
        r.replays ? `${plural(r.replays, "response")} replayed in a subagent's file` : ""].filter(Boolean);
    if (once.length) text += ` Counted once: ${once.join(", ")}.`;
    if (r.unverified) text += ` ${plural(r.unverified, "fork or subagent rollout")} had no parent rollout to compare with, so replayed requests in ${r.unverified === 1 ? "it" : "them"} ` +
      "may be counted twice: open the parent's rollout too.";
    text += ` Masked ${plural(r.secrets, "secret")}.`;
    if (r.unpriced.length) text += ` Not in the price table, so unknown: ${r.unpriced.map(esc).join(", ")}.`;
    return text;
  }

  // read every entry ({name, blob}); true if anything could be shown
  async function open(entries, how) {
    if (busy) return false;
    if (!entries.length) {
      fail("No trace files were found there: a folder is read for its <code>.jsonl</code> files (gzipped ones too).");
      return false;
    }
    const total = entries.reduce((n, e) => n + e.blob.size, 0);
    if (total > MAX_BYTES) {
      fail(`That is ${mb(total)}, more than this page reads in a browser tab (${mb(MAX_BYTES)}). Read it with the viewer itself: install ` +
        `agent-tracer as below, then <code>agent-tracer ui --runs FOLDER</code>.`);
      return false;
    }
    if (about.hidden) location.hash = "try";
    busy = true;
    box.classList.add("reading");
    buttons.forEach((b) => { b.disabled = true; });
    const started = performance.now(), results = [], transcripts = { "claude-code": [], codex: [] };
    let before = 0, imported = null;
    try {
      for (const e of entries) {
        const kind = await transcriptKind(e.blob);
        if (kind) { transcripts[kind].push(e); before += e.blob.size; continue; }
        const progress = (bytes, gz) => say(`Reading ${esc(e.name)}${entries.length > 1 ? ` (${results.length + 1} of ${entries.length})` : ""}: ` +
          (gz ? `${mb(bytes)} unpacked so far` : `${mb(before + bytes)} of ${mb(total)}`) + "…", "busy");
        progress(0, false);
        const r = { name: e.name, file: null, error: "", pretty: false };
        try {
          r.file = await readBlob(e.name, e.blob, progress);
          if (!r.file.spans.size && r.file.badLines) r.pretty = /^\s*[[{]\s*(\r?\n|$)/.test(await e.blob.slice(0, 256).text());
        } catch (err) {
          r.error = err.message || String(err);
        }
        results.push(r);
        before += e.blob.size;
      }
      for (const kind of Object.keys(transcripts)) {
        if (!transcripts[kind].length) continue;
        say(`Reading ${plural(transcripts[kind].length, kind === "codex" ? "Codex rollout" : "Claude Code session file")}: counting each ` +
          `${kind === "codex" ? "request" : "response"} once, pricing it, masking secrets…`, "busy");
        await breathe();
        const texts = [];
        for (const e of transcripts[kind]) texts.push([e.name, await e.blob.text()]);
        const done = (kind === "codex" ? S.importCodex : S.importClaudeCode)(texts, { billing: billing ? billing.value : "unknown" });
        for (const f of done.files) {
          const file = new T.TraceFile(f.name);
          file.feed(f.lines.join("\n") + "\n");
          results.push({ name: f.name, file: file.finish(), error: "", pretty: false });
        }
        for (const name of done.skipped) results.push({ name, file: null, error: `${name} has no ${KIND_NAMES[kind]} messages in it`, pretty: false });
        (imported = imported || []).push([kind, done]);
      }
      const good = results.filter((r) => r.file && r.file.spans.size);
      if (!good.length) { fail(refusal(results)); return false; }
      say("Adding it up…", "busy");
      await breathe();
      // a file that could not be read at all is listed with the others' unreadable lines, as the viewer lists a folder's
      const files = results.map((r) => r.file || Object.assign(new T.TraceFile(r.name), { badLines: 1 }));
      model = new T.Model(files, how);
      source = how.source;
      const skipped = results.filter((r) => !(r.file && r.file.spans.size));
      model.note = (imported ? imported.map(([kind, done]) => `<span class="read">${importWords(done, kind)}</span> `).join("") : "") +
        (skipped.length ? `Skipped ${skipped.map((r) => esc(r.name)).join(", ")}: no spans in ${skipped.length === 1 ? "it" : "them"}.` : "");
      reopen = imported ? { entries, how } : null;
      model.seconds = (performance.now() - started) / 1000;
      say("");
      return true;
    } catch (err) {
      fail(`Something went wrong reading that: ${esc(err.message || err)}. Nothing was sent anywhere.`);
      return false;
    } finally {
      busy = false;
      box.classList.remove("reading");
      buttons.forEach((b) => { b.disabled = false; });
    }
  }

  const where = (top, entries) => top || (entries.length === 1 ? entries[0].name : `${entries.length} files`);
  async function openFiles(list, folder = false) {
    const entries = [];
    for (const file of list) {
      const path = (folder && file.webkitRelativePath) || file.name;
      const inside = folder ? path.split("/").slice(1) : [path];  // a folder's files are named from inside it, as the viewer names them
      if (folder && (!KINDS.test(path) || inside.some((part) => part.startsWith(".")))) continue;
      entries.push({ name: inside.join("/") || file.name, blob: file });
    }
    const top = folder && list.length ? (list[0].webkitRelativePath || "").split("/")[0] : "";
    if (await open(entries, { source: "file", where: where(top, entries) })) location.hash = "file/runs";
  }

  // dropped files and folders, read through the entries API; a folder as the viewer reads a runs folder
  async function dropped(items) {
    const entries = [];
    const file = (entry) => new Promise((ok, no) => entry.file(ok, no));
    const children = async (dir) => {
      const reader = dir.createReader(), all = [];
      for (;;) {
        const batch = await new Promise((ok, no) => reader.readEntries(ok, no));
        if (!batch.length) return all;
        all.push(...batch);
      }
    };
    const walk = async (entry, path) => {
      if (entry.name.startsWith(".")) return;
      if (entry.isFile) {
        if (KINDS.test(entry.name)) entries.push({ name: [...path, entry.name].join("/"), blob: await file(entry) });
        return;
      }
      for (const child of await children(entry)) await walk(child, [...path, entry.name]);
    };
    let top = "";
    try {
      for (const entry of items) {
        if (entry.isDirectory) {
          top = top || entry.name;
          for (const child of await children(entry)) await walk(child, []);
        } else entries.push({ name: entry.name, blob: await file(entry) });
      }
    } catch (err) {
      fail(`The browser would not hand over those files (${esc(err.message || err)}). Choose them with the button instead.`);
      return;
    }
    if (await open(entries, { source: "file", where: where(top, entries) })) location.hash = "file/runs";
  }

  const SAMPLES = { sample: "#try-sample", "sample-cc": "#try-sample-cc" };
  async function loadSample(which = "sample") {
    const button = $(SAMPLES[which]), files = JSON.parse(button.dataset.files), budgets = button.dataset.budgets;
    if (busy) return false;
    say("Fetching the sample traces from this site…", "busy");
    let got, ledgers;
    try {
      got = await Promise.all(files.map(async (name) => {
        const res = await fetch(name, { cache: "force-cache" });
        if (!res.ok) throw new Error(`${name}: HTTP ${res.status}`);
        return { name: name.replace(/^sample\/(claude-code\/)?/, "").replace(/\.gz$/, ""), blob: await res.blob() };
      }));
      ledgers = budgets ? await (await fetch(budgets, { cache: "force-cache" })).json() : [];
    } catch (err) {
      fail(`The sample traces could not be fetched (${esc(err.message || err)}). The recorded runs further down show the same runs.`);
      return false;
    }
    return open(got, which === "sample" ? { source: "sample", where: "the sample traces", ledgers, budgets }
      : { source: which, where: "the sample Claude Code sessions" });
  }

  // ---- the try box -----------------------------------------------------------------------------------
  function openLine() {
    if (!model) { opened.hidden = true; return; }
    const c = model.counts, what = source.startsWith("sample") ? esc(model.folder.where) : `<b>${esc(model.folder.where)}</b>`;
    const stopped = c.stopped ? `, ${c.stopped} stopped by the guard` : "";
    opened.hidden = false;
    $(".what", opened).innerHTML = `Open now: ${what}, ${plural(model.runs.length, "run")}${stopped}, read in ${model.seconds.toFixed(1)} s.` +
      (model.note ? ` <span class="note">${model.note}</span>` : "");
    $(".to-runs", opened).href = LOCAL.href("runs");
    $(".to-costs", opened).href = LOCAL.href("costs");
  }

  $("#try-choose").addEventListener("click", () => filesInput.click());
  $("#try-choose-folder").addEventListener("click", () => folderInput.click());
  filesInput.addEventListener("change", () => { const list = [...filesInput.files]; filesInput.value = ""; if (list.length) openFiles(list); });
  folderInput.addEventListener("change", () => { const list = [...folderInput.files]; folderInput.value = ""; if (list.length) openFiles(list, true); });
  for (const which of Object.keys(SAMPLES)) {
    $(SAMPLES[which]).addEventListener("click", async () => {
      if (source === which && model) location.hash = `${which}/runs`;
      else if (await loadSample(which)) location.hash = `${which}/runs`;
    });
  }
  // who paid for the Claude Code sessions open now: read them again, labelled so (the files are still at hand; nothing was kept)
  billing?.addEventListener("change", async () => {
    if (!reopen || busy) return;
    const { entries, how } = reopen;
    if (await open(entries, how)) { if (about.hidden) go(); else openLine(); }
  });
  $(".forget", opened).addEventListener("click", () => {
    model = null; source = ""; reopen = null;
    openLine();
    say("Closed. Nothing of it was kept.");
    $("#try-choose").focus();
  });

  // dropping files (or a folder) anywhere on the page opens them
  let depth = 0;
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  addEventListener("dragenter", (e) => { if (hasFiles(e)) { depth++; document.body.classList.add("dragging"); } });
  addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; document.body.classList.remove("dragging"); } });
  addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
  addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    depth = 0;
    document.body.classList.remove("dragging");
    const items = [...e.dataTransfer.items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean);  // only while the event lasts
    if (items.length) dropped(items);
    else openFiles([...e.dataTransfer.files]);
  });

  // ---- the views -----------------------------------------------------------------------------------
  const styles = (kind) => {  // the index and costs pages, and the timeline, each have their own stylesheet
    $("#css-runs").media = kind === "run" ? "not all" : "all";
    $("#css-run").media = kind === "run" ? "all" : "not all";
  };
  function label() {
    $(".live-band .what").textContent = source === "sample" && model
      ? "The viewer, running in your browser, on the sample traces: recorded runs, the real-model ones and the offline demo's stand-in runs."
      : source === "sample-cc" && model
        ? "The viewer, running in your browser, on made-up Claude Code sessions: read, priced and masked here, as your own would be."
        : "The viewer, running in your browser. A file you open is read here and never uploaded; closing or reloading the tab forgets it.";
  }

  function show(kind, title, setup) {
    if (controller) controller.abort();
    controller = new AbortController();
    window.LOCAL = LOCAL;
    window.STATUSES = T.STATUSES;
    document.body.className = "live-view";
    styles(kind);
    about.hidden = true;
    view.replaceChildren($(`#view-${kind}`).content.cloneNode(true));
    for (const a of view.querySelectorAll('a[href="#runs"], a[href="#costs"]')) a.href = LOCAL.href(a.getAttribute("href").slice(1));
    const named = $(".where", view);
    if (named) named.textContent = model.folder.where;
    label();
    document.title = `${title} · agent-tracer, live`;
    if (setup) setup();
    window.AgentTracerViews[kind]?.(controller.signal);
    scrollTo(0, 0);
  }

  function showAbout(message) {
    if (controller) controller.abort();
    controller = null;
    view.replaceChildren();
    styles("about");
    document.body.className = "about";
    about.hidden = false;
    label();
    document.title = "agent-tracer · trace an agent, keep it inside its budget";
    openLine();
    if (message) say(message, "problem");
    const target = location.hash.length > 1 && document.getElementById(location.hash.slice(1));
    if (target) target.scrollIntoView();
  }

  async function go() {
    const r = route();
    if (!SAMPLES[r.src] && r.src !== "file") return showAbout();
    if (SAMPLES[r.src] && (!model || source !== r.src)) {
      const asked = location.hash;
      showAbout();
      if (!(await loadSample(r.src)) || location.hash !== asked) return;  // failed, or the visitor went elsewhere meanwhile
    }
    if (r.src === "file" && (!model || source !== "file")) {
      history.replaceState(null, "", "#try");
      return showAbout("Nothing is open: a file you open is held in this tab's memory only, so reloading the page, or opening one of its " +
        "views in another tab, forgets it. Open it again here.");
    }
    if (r.page === "costs") return show("costs", "Costs");
    if (r.page === "run") {
      const run = model.run(r.arg.toLowerCase());
      if (!run) {
        return show("missing", "No such run", () => {
          $(".missing-what", view).textContent = `No run ${r.arg.slice(0, 32)} in ${model.folder.where}`;
          $(".back", view).href = LOCAL.href("runs");
        });
      }
      return show("run", `${run.agent} · run ${run.run_id || run.trace_id.slice(0, 16)}`, () => {
        window.RUN = run;
        window.LIVE = false;
        window.SERVED = { index: LOCAL.href("runs"), static: "static/" };
        const file = model.fileOf(run.trace_id) || model.folder.where;
        $("#case", view).textContent = `tg import-otel ${file} --case ${run.agent}-${(run.run_id || run.trace_id).slice(0, 8)} --cases cases/`;
      });
    }
    return show("runs", "Runs");
  }

  addEventListener("hashchange", go);
  go();
})();
