// The runs index: every run in the folder, newest first, read again every second or two.
// The first list arrives inside the page (window.INDEX); later ones come from api/runs.
// In a static replay (window.REPLAY, from agent_tracer.replay) nothing is read again: the list is the recorded one,
// real-model runs come first under their own heading, and run pages are .html files.
// In the in-browser viewer (window.LOCAL, from live.js) the list is a visitor's own files, read by the page: nothing is
// read again, and the page is one of several views in one document, so its listeners go when `signal` aborts.
window.AgentTracerViews = window.AgentTracerViews || {};
window.AgentTracerViews.runs = (signal) => {
  "use strict";
  const $ = (sel) => document.querySelector(sel);
  const on = { signal };
  const STATUSES = window.STATUSES;
  const R = window.REPLAY || null;
  const L = window.LOCAL || null;
  const runHref = (trace) => L ? L.href(`run/${trace}`) : `run/${trace}${R ? ".html" : ""}`;
  const NAMES = { completed: "completed", stopped: "stopped by the guard", error: "ended with an error", running: "running", unfinished: "unfinished" };
  const params = new URLSearchParams(L ? L.query() : location.search);
  let data = L ? L.index() : window.INDEX, status = STATUSES.includes(params.get("status")) ? params.get("status") : "", query = params.get("q") || "";
  let offset = data.now_ns / 1e6 - Date.now();  // the viewer's clock minus this browser's, so live durations agree with the server
  let selected = null, problem = "", lastOk = Date.now();
  const PAGE = 1000;  // runs drawn at a time
  let limit = PAGE;

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const usd = (x) => x == null ? "?" : x >= 1 ? "$" + x.toFixed(2) : "$" + x.toFixed(4);
  const int = (x) => (x || 0).toLocaleString("en-US");
  const limitUsd = (x) => "$" + (x >= 0.1 || x === 0 ? x.toFixed(2) : String(+x.toPrecision(2)));
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const nowMs = () => Date.now() + offset;
  const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

  function took(ms) {
    if (ms < 1000) return Math.round(ms) + " ms";
    if (ms < 60000) return (ms / 1000).toFixed(1) + " s";
    const s = Math.round(ms / 1000), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return h ? `${h} h ${m} min` : `${m} min ${s % 60} s`;
  }
  function started(ns) {
    const d = new Date(ns / 1e6), today = new Date(nowMs());
    if (!R && d.toDateString() === today.toDateString()) return clock(d);  // a replay's "today" is not the reader's
    return d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  }
  const duration = (r) => r.status === "running" ? Math.max(r.duration_ms, nowMs() - r.start_ns / 1e6) : r.duration_ms;
  // every word must match; customer:X user:X tag:X day:YYYY-MM-DD status:X match that field exactly (as the server's RunSummary.matches)
  const matches = (r, q) => {
    const hay = [r.run_id, r.trace_id, r.agent, r.service, r.status, r.stop, ...r.models, r.user, r.customer, ...(r.tags || []), r.day].join(" ").toLowerCase();
    const fields = { customer: [r.customer], user: [r.user], tag: r.tags || [], day: [r.day], status: [r.status] };
    return q.toLowerCase().split(/\s+/).filter(Boolean).every((w) => {
      const at = w.indexOf(":"), name = w.slice(0, at);
      if (at > 0 && Object.hasOwn(fields, name)) return fields[name].some((v) => String(v || "").toLowerCase() === w.slice(at + 1));
      return hay.includes(w);
    });
  };
  const forWhom = (r) => [r.customer, r.user].filter(Boolean).join(" · ");
  // a subagent's run is listed under the run that started it (a coding agent's session), oldest first, when both are shown
  const depthOf = new Map();
  function nest(list) {
    const ids = new Set(list.map((r) => r.trace_id)), kids = new Map(), out = [];
    for (const r of list) if (r.parent && ids.has(r.parent)) { if (!kids.has(r.parent)) kids.set(r.parent, []); kids.get(r.parent).push(r); }
    const add = (r, d) => { out.push(r); depthOf.set(r.trace_id, d); for (const k of [...(kids.get(r.trace_id) || [])].reverse()) if (d < 8) add(k, d + 1); };
    for (const r of list) if (!(r.parent && ids.has(r.parent))) add(r, 0);
    return out;
  }
  const shown = () => nest(data.runs.filter((r) => (!status || r.status === status) && (!query || matches(r, query))));
  // who paid for an imported coding agent's session: its dollars are always the price at API list rates
  const PAID = {
    plan: ["plan", "Plan-billed: the price these calls would have at API list rates, not a charge on the plan"],
    api: ["API key", "Billed to an API key, at API list prices"],
    local: ["local", "A local model: no API cost"],
    unknown: ["billing?", "Which credential paid (a plan or an API key) was not recorded; this is the price at API list rates"],
  };
  const paid = (r) => r.billing && PAID[r.billing] ? ` <abbr class="billing ${esc(r.billing)}" title="${esc(PAID[r.billing][1])}">${esc(PAID[r.billing][0])}</abbr>` : "";

  // the pen: spent against the dollar limit, as the strip chart draws it
  function pen(r) {
    if (r.budget_usd == null || r.cost == null || r.budget_usd <= 0) return "";
    const w = 56, f = Math.min(r.cost / r.budget_usd, 1);
    return `<svg class="pen" width="${w}" height="12" viewBox="0 0 ${w} 12" role="img" aria-label="${Math.round(f * 100)}% of the dollar limit">` +
      `<line class="track" x1="0" x2="${w - 2}" y1="8" y2="8"/><line class="spent" x1="0" x2="${(f * (w - 2)).toFixed(1)}" y1="8" y2="8"/>` +
      `<line class="limit" x1="${w - 1}" x2="${w - 1}" y1="1" y2="12"/></svg>`;
  }

  // a cost that may be low: the provider counted tokens its usage fields do not explain, and they are not priced
  const hidden = (r) => r.unexplained_tokens && r.cost != null
    ? `<abbr class="hidden-tokens" title="${int(r.unexplained_tokens)} tokens in the provider's totals that no usage field explains; not priced` +
      (r.unexplained_max ? `, up to ${usd(r.unexplained_max)} at the output price` : "") + `">≥</abbr>` : "";

  // ---- the line under the header: the folder in one sentence ----------------
  function summary() {
    const c = data.counts, total = data.total;
    let text;
    if (!data.exists) text = `The folder ${data.where} does not exist yet. Runs appear here as soon as something writes a run file into it.`;
    else if (!total) text = "No runs yet. This page reads the folder every second, so runs appear as their spans are written.";
    else {
      const parts = ["completed", "stopped", "error", "running", "unfinished"].filter((s) => c[s]).map((s) => `${c[s]} ${NAMES[s]}`);
      const spent = data.runs.reduce((s, r) => s + (r.cost || 0), 0);
      const unexplained = data.runs.filter((r) => r.unexplained_tokens);
      const plan = data.runs.filter((r) => r.billing && r.billing !== "api").length;
      text = `${plural(total, "run")}: ${parts.join(", ")}. ${unexplained.length ? "At least " : ""}${usd(spent)} ${plan ? "at API list prices" : "spent"} in all.`;
      if (plan) text += ` ${plan === total ? (total === 1 ? "It is" : "They are") : `${plan} are`} coding-agent sessions on a plan or with billing not recorded: the figure is what the calls would cost on an API key, not a charge.`;
      if (unexplained.length) text += ` ${plural(unexplained.length, "run")} (marked ≥) had tokens the provider counted but did not itemise; they are not priced.`;
    }
    let html = esc(text);
    if (data.stand_in) html += ` <small>${data.stand_in === total ? (total === 1 ? "It was" : "All of them were") : `${data.stand_in} of ${total} were`} recorded with the offline demo's stand-in model: priced as the model named, but no real model was called.</small>`;
    if (R && total > data.stand_in) html += ` <small>${data.stand_in ? "The other " : ""}${total - data.stand_in}, listed first, ${esc(R.real_words)}.</small>`;
    if (problem) html += ` <small class="problem">${esc(problem)}</small>`;
    $(".verdict").innerHTML = html;
  }

  function filters() {
    const all = [["", "all", data.total], ...STATUSES.map((s) => [s, s, data.counts[s]])];
    $(".statuses").innerHTML = all.map(([s, label, n], i) =>
      `<button type="button" class="${esc(s)}${n ? "" : " zero"}" data-status="${esc(s)}" aria-pressed="${s === status}" title="key ${i + 1}">` +
      `${esc(label)}<span class="num">${n}</span></button>`).join("");
  }

  // ---- the ledger --------------------------------------------------------------
  function row(r) {
    const moved = r.downgraded_to ? ` <span class="moved">(moved to ${esc(r.downgraded_to)})</span>` : "";
    const standin = r.stand_in ? `<span class="standin" title="Recorded with a scripted stand-in model, priced as the model named; no real model was called.">stand-in</span>`
      : R ? `<span class="real" title="${esc(R.real_title)}">real</span>` : "";
    const limit = r.budget_usd != null ? ` <span class="of">/ ${limitUsd(r.budget_usd)}</span>` : "";
    const iso = new Date(r.start_ns / 1e6).toISOString(), nested = depthOf.get(r.trace_id) || 0;
    const sub = nested ? `<span class="nest d${Math.min(nested, 4)}" aria-label="subagent of the run above">↳ </span>` : "";
    return `<tr class="${esc(r.status)}${nested ? " child" : ""}${r.trace_id === selected ? " sel" : ""}" data-trace="${esc(r.trace_id)}">` +
      `<td class="l c-status"><span class="status ${esc(r.status)}">${esc(r.status)}</span></td>` +
      `<td class="l c-run">${sub}<a href="${esc(runHref(r.trace_id))}">${esc(r.run_id || r.trace_id.slice(0, 16))}</a>${standin}</td>` +
      `<td class="l c-agent">${esc(r.agent || r.service || "-")}</td>` +
      `<td class="l c-for" title="${esc((r.tags || []).length ? "tags: " + r.tags.join(", ") : "")}">${esc(forWhom(r))}</td>` +
      `<td class="l c-model" title="${esc(r.models.join(" → "))}">${esc(r.models.join(" → "))}</td>` +
      `<td class="l c-started num"><time datetime="${iso}" title="${iso}">${esc(started(r.start_ns))}</time></td>` +
      `<td class="n c-took">${took(duration(r))}</td>` +
      `<td class="n c-calls">${r.model_calls}</td>` +
      `<td class="n c-in">${int(r.input_tokens)}</td><td class="n c-out">${int(r.output_tokens)}</td>` +
      `<td class="n c-money">${hidden(r)}${usd(r.cost)}${limit}${pen(r)}${paid(r)}</td>` +
      `<td class="l c-sum num">${plural(r.model_calls, "call")} · ${int(r.input_tokens)} in · ${int(r.output_tokens)} out</td>` +
      `<td class="l c-end">${esc(r.stop)}${moved}${r.waste_usd ? `<span class="waste" title="Waste and loops found in it: open the run for each">${r.stop ? " · " : ""}waste ≈${usd(r.waste_usd)}</span>` : ""}${r.unexplained_tokens ? `<span class="unexplained">${r.stop ? " · " : ""}${int(r.unexplained_tokens)} tokens unexplained</span>` : ""}</td></tr>`;
  }

  function empty(list) {
    const box = $(".empty"), table = $("table.runs");
    if (list.length) { box.hidden = true; table.hidden = false; return; }
    table.hidden = true; box.hidden = false;
    if (data.total) {
      const what = status ? `among the ${NAMES[status]} runs` : "";
      box.innerHTML = `<h1>No runs match${query ? ` &ldquo;${esc(query)}&rdquo;` : ""} ${esc(what)}</h1>` +
        `<p>${plural(data.total, "run")} in the folder in all.</p><button type="button" id="clear">Show every run</button>`;
      return;
    }
    const where = esc(data.where);
    box.innerHTML = `<h1>${data.exists ? `No runs in ${where} yet` : `${where} does not exist yet`}</h1>` +
      `<p>Fill it with the offline demo. It uses a stand-in model, so it needs no key and no network:</p>` +
      `<pre>agent-tracer demo --runs ${where}</pre>` +
      `<p>Or trace your own agent into this folder:</p>` +
      `<pre>import agent_tracer as at\nat.configure(runs="${where}")   # the default is $AGENT_TRACER_RUNS, else ./runs\n\n` +
      `@at.traced_model(provider="anthropic")\ndef ask(messages, model="claude-opus-5-5", max_tokens=1024): ...\n\n` +
      `with at.run("support-agent", budget=at.Budget(usd=2.00)):\n    ...</pre>` +
      `<p>This page reads the folder every second, so runs appear here as their spans are written.</p>`;
  }

  function source() {
    if (R) {
      $(".source").innerHTML = `${plural(data.files, "file")} · ${plural(data.spans, "span")} · in the replay this is not live; <a href="${esc(R.quick_start)}">run it yourself</a>`;
      return;
    }
    const bad = Object.entries(data.unreadable || {});
    const warn = bad.length ? ` <span class="warn">· skipped ${bad.map(([f, n]) => `${plural(n, "unreadable line")} in ${esc(f)}`).join(", ")}</span>` : "";
    const read = L ? `read in this browser at ${esc(clock(data.now_ns / 1e6))}; nothing was uploaded` : `read ${esc(clock(lastOk))}`;
    $(".source").innerHTML = `${plural(data.files, "file")} · ${plural(data.spans, "span")} · ${read}${warn}`;
  }

  // a folder of thousands of runs: the newest that match are drawn, a page at a time, so the page stays quick to answer;
  // the filters, the search and the line above the ledger still cover every run
  function render() {
    const all = shown(), list = all.slice(0, limit), hidden = all.length - list.length;
    if (selected && !list.some((r) => r.trace_id === selected)) selected = null;
    const focused = document.activeElement?.closest?.("tr")?.dataset.trace;
    $(".runs tbody").innerHTML = (R ? grouped(list) : list.map(row).join("")) + (hidden ?
      `<tr class="more"><td class="l" colspan="12">Showing the newest ${int(list.length)} of the ${int(all.length)} runs that match. ` +
      `<button type="button" id="more">Show ${int(Math.min(PAGE, hidden))} more</button> <span>or narrow them with the status or the search.</span></td></tr>` : "");
    if (focused) document.querySelector(`tr[data-trace="${focused}"] a`)?.focus({ preventScroll: true });
    summary(); filters(); empty(all); source();
  }

  // a replay: the real-model runs, then the stand-in's, each under a heading
  function grouped(list) {
    let html = "", last = null;
    for (const r of list) {
      const kind = r.stand_in ? "stand_in" : "real";
      if (kind !== last) html += `<tr class="group ${kind}"><th class="l" colspan="12">${esc(R.groups[kind])}</th></tr>`;
      last = kind;
      html += row(r);
    }
    return html;
  }

  // durations of running runs move with the clock, without a round trip
  function tickDurations() {
    for (const r of data.runs) {
      if (r.status !== "running") continue;
      const cell = document.querySelector(`tr[data-trace="${r.trace_id}"] .c-took`);
      if (cell) cell.textContent = took(duration(r));
    }
  }

  // ---- reading again -------------------------------------------------------------
  async function poll() {
    let wait = 1500;
    try {
      const res = await fetch("api/runs", { cache: "no-store" });
      if (!res.ok) throw new Error(String(res.status));
      const next = await res.json();
      const changed = next.version !== data.version || next.runs.some((r) => r.status === "running") || data.runs.some((r) => r.status === "running") || problem;
      offset = next.now_ns / 1e6 - Date.now();
      data = next; lastOk = Date.now(); problem = "";
      if (changed) render(); else source();
    } catch (_) {
      problem = `Lost contact with the viewer at ${clock(Date.now())}; trying again. The list below is the last one read.`;
      summary(); wait = 4000;
    }
    setTimeout(poll, wait);
  }

  // ---- filters, selection and keys ----------------------------------------------------
  function setStatus(s) {
    status = s; selected = null; limit = PAGE; syncUrl(); render();
  }
  function syncUrl() {
    const p = new URLSearchParams();
    if (status) p.set("status", status);
    if (query) p.set("q", query);
    if (L) L.replace("runs", p);
    else history.replaceState(null, "", p.toString() ? "?" + p : location.pathname);
  }
  function move(step) {
    const rows = [...document.querySelectorAll(".runs tbody tr[data-trace]")];
    if (!rows.length) return;
    const at = rows.findIndex((tr) => tr.dataset.trace === selected);
    const next = rows[Math.max(0, Math.min(rows.length - 1, at < 0 ? 0 : at + step))];
    selected = next.dataset.trace;
    rows.forEach((tr) => tr.classList.toggle("sel", tr === next));
    next.querySelector("a").focus({ preventScroll: true });
    next.scrollIntoView({ block: "nearest" });
  }

  document.addEventListener("click", (e) => {
    const button = e.target.closest(".statuses button");
    if (button) return setStatus(button.dataset.status);
    if (e.target.id === "clear") { query = ""; $("#q").value = ""; return setStatus(""); }
    if (e.target.id === "more") { limit += PAGE; render(); return; }
    const tr = e.target.closest(".runs tbody tr[data-trace]");
    if (tr && !e.target.closest("a")) {
      const link = tr.querySelector("a");
      if (e.metaKey || e.ctrlKey) window.open(link.href, "_blank"); else location.href = link.href;
    }
  }, on);
  document.addEventListener("focusin", (e) => {
    const tr = e.target.closest?.(".runs tbody tr[data-trace]");
    if (!tr) return;
    selected = tr.dataset.trace;
    document.querySelectorAll(".runs tbody tr[data-trace]").forEach((r) => r.classList.toggle("sel", r === tr));
  }, on);
  const input = $("#q");
  input.value = query;
  input.addEventListener("input", () => { query = input.value; selected = null; limit = PAGE; syncUrl(); render(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { input.value = ""; query = ""; limit = PAGE; syncUrl(); render(); input.blur(); }
    if (e.key === "ArrowDown" || e.key === "Enter") { e.preventDefault(); input.blur(); move(0); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.metaKey || e.ctrlKey || e.altKey) return;
    const k = e.key;
    if (k === "/") { e.preventDefault(); input.focus(); input.select(); }
    else if (k === "j" || k === "ArrowDown") { e.preventDefault(); move(1); }
    else if (k === "k" || k === "ArrowUp") { e.preventDefault(); move(-1); }
    else if (/^[1-6]$/.test(k)) setStatus(["", ...STATUSES][+k - 1]);
  }, on);

  render();
  if (!R && !L) {
    setTimeout(poll, 1500);
    setInterval(tickDurations, 1000);
  }
};
if (window.INDEX) window.AgentTracerViews.runs();
