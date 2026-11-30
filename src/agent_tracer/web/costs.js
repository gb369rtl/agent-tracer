// The costs page: the runs that pass the filters, added up per customer, user or day (UTC), read again every two seconds.
// The first breakdown arrives inside the page (window.COSTS); later ones come from api/costs with the same filters.
// In a static replay (window.REPLAY, from agent_tracer.replay) each grouping and status is a JSON file written beside
// the page, nothing is read again, and the free-text search, which needs the viewer, is switched off.
// In the in-browser viewer (window.LOCAL, from live.js) the page adds up a visitor's own files, read by the page, search
// included; it is one of several views in one document, so its listeners go when `signal` aborts.
window.AgentTracerViews = window.AgentTracerViews || {};
window.AgentTracerViews.costs = (signal) => {
  "use strict";
  const $ = (sel) => document.querySelector(sel);
  const on = { signal };
  const STATUSES = window.STATUSES;
  const R = window.REPLAY || null;
  const L = window.LOCAL || null;
  const BY = ["customer", "user", "day"];
  const KEYS = { customer: "customer", user: "user", day: "day (UTC)" };
  const OTHERS = { customer: "users", user: "customers", day: "customers" };
  const asked = L ? new URLSearchParams(L.query()) : null;  // the grouping, status and words the link names
  let data = L ? L.costs(BY.includes(asked.get("by")) ? asked.get("by") : "customer", STATUSES.includes(asked.get("status")) ? asked.get("status") : "",
    (asked.get("q") || "").trim()) : window.COSTS;
  let by = data.by, status = data.status, query = data.q, problem = "", lastOk = Date.now(), pending = null;

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const usd = (x) => x == null ? "?" : x >= 1 ? "$" + x.toFixed(2) : "$" + x.toFixed(4);
  const int = (x) => (x || 0).toLocaleString("en-US");
  const pct = (x) => (x * 100 < 1 && x > 0 ? "<1" : Math.round(x * 100)) + "%";
  const plural = (n, word, many) => `${n} ${n === 1 ? word : (many || word + "s")}`;
  const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  const named = (g) => g.key || `no ${by}`;

  // a share of the total, in graphite: the vermilion pen is kept for money against a limit
  function share(g) {
    const w = 64, f = Math.max(0, Math.min(g.share, 1));
    return `<svg class="share" width="${w}" height="10" viewBox="0 0 ${w} 10" aria-hidden="true">` +
      `<rect class="track" x="0" y="3" width="${w}" height="4"/><rect class="part" x="0" y="3" width="${(f * w).toFixed(1)}" height="4"/></svg>` +
      `<span class="num">${pct(g.share)}</span>`;
  }

  function summary() {
    let text;
    if (!data.exists) text = `The folder ${data.where} does not exist yet. Costs appear here as soon as something writes a run file into it.`;
    else if (!data.total) text = "No runs yet, so nothing to add up. This page reads the folder every two seconds.";
    else if (!data.shown) text = `None of the ${plural(data.total, "run")} match the filter.`;
    else {
      const days = data.days, span = days.length > 1 ? ` from ${days[0]} to ${days[days.length - 1]}` : ` on ${days[0]}`;
      const of = data.shown < data.total ? ` of ${data.total}` : "";
      const atLeast = data.groups.some((g) => !g.cost_known) ? "at least " : "";
      text = `${data.shown}${of} runs cost ${atLeast}${usd(data.cost)}${span} (UTC).`;
      const named_ = data.groups.filter((g) => g.key), top = named_[0];
      if (top && data.cost > 0) {
        const dearest = [...named_].sort((a, b) => b.cost - a.cost)[0];
        text += by === "day" ? ` The dearest day was ${dearest.key}: ${usd(dearest.cost)}, ${pct(dearest.share)} of it.`
          : ` ${plural(named_.length, by)}; ${top.key} cost the most: ${usd(top.cost)}, ${pct(top.share)} of it.`;
      }
      const none = data.groups.find((g) => !g.key);
      if (none && by !== "day") text += ` ${plural(none.runs, "run")} name${none.runs === 1 ? "s" : ""} no ${by}.`;
      if (data.unknown_cost_runs) text += ` ${plural(data.unknown_cost_runs, "run")} used a model with no price; ${data.unknown_cost_runs === 1 ? "its" : "their"} cost is left out.`;
      const hiddenTokens = data.groups.reduce((n, g) => n + g.unexplained_tokens, 0), upTo = data.groups.reduce((n, g) => n + g.unexplained_max, 0);
      if (hiddenTokens) text += ` The providers counted ${int(hiddenTokens)} tokens their usage fields do not explain; they are not priced${upTo ? `, and at the output price would add up to ${usd(upTo)}` : ""}.`;
    }
    let html = esc(text);
    if (data.stand_in) html += ` <small>${data.stand_in === data.shown ? "All of them were" : `${data.stand_in} of them were`} recorded with the offline demo's stand-in model: priced as the model named, but no real model was called.</small>`;
    if (R && data.shown > data.stand_in) html += ` <small>${data.stand_in ? "The other " : ""}${data.shown - data.stand_in} ${esc(R.real_words)}.</small>`;
    if (problem) html += ` <small class="problem">${esc(problem)}</small>`;
    $(".verdict").innerHTML = html;
  }

  function filters() {
    $(".by").innerHTML = BY.map((b) =>
      `<button type="button" data-by="${b}" aria-pressed="${b === by}" title="key ${b[0].toUpperCase()}">by ${esc(b)}</button>`).join("");
    const all = [["", "all", data.total], ...STATUSES.map((s) => [s, s, data.counts[s]])];
    $(".status-filter").innerHTML = all.map(([s, label, n]) =>
      `<button type="button" class="${esc(s)}${n ? "" : " zero"}" data-status="${esc(s)}" aria-pressed="${s === status}">` +
      `${esc(label)}<span class="num">${n}</span></button>`).join("");
  }

  function row(g) {
    const filter = `${by}:${g.key}`, href = (L ? L.href("runs") : (R ? R.runs : "./")) + "?q=" + encodeURIComponent(query ? `${query} ${filter}` : filter) + (status ? "&status=" + status : "");
    const unknown = (g.unknown_cost_runs ? `<span class="of note" title="${plural(g.unknown_cost_runs, "run")} with no price, left out">+ ${g.unknown_cost_runs} unpriced</span>` : "") +
      (g.unexplained_tokens ? `<span class="of note" title="tokens in the providers' totals that no usage field explains; not priced` +
        (g.unexplained_max ? `, up to ${usd(g.unexplained_max)} at the output price` : "") + `">+ ${int(g.unexplained_tokens)} tokens unexplained</span>` : "");
    return `<tr><td class="l c-key"><a href="${esc(href)}" class="${g.key ? "" : "none"}">${esc(named(g))}</a></td>` +
      `<td class="n c-runs">${g.runs}</td><td class="n c-stopped">${g.stopped || ""}</td><td class="n c-calls">${int(g.model_calls)}</td>` +
      `<td class="n c-in">${int(g.input_tokens)}</td><td class="n c-out">${int(g.output_tokens)}</td>` +
      `<td class="n c-money">${g.cost_known ? "" : "≥"}${usd(g.cost)}${unknown}</td>` +
      `<td class="l c-share">${share(g)}</td>` +
      `<td class="l c-sum num">${plural(g.runs, "run")} · ${int(g.model_calls)} calls · ${int(g.input_tokens)} in · ${int(g.output_tokens)} out</td>` +
      `<td class="l c-others">${esc(g.others.join(", "))}</td></tr>`;
  }

  function foot() {
    const gs = data.groups;
    if (gs.length < 2) { $(".costs tfoot").innerHTML = ""; return; }
    const sum = (k) => gs.reduce((s, g) => s + g[k], 0);
    $(".costs tfoot").innerHTML = `<tr><th class="l" scope="row">total</th><td class="n">${sum("runs")}</td><td class="n">${sum("stopped") || ""}</td>` +
      `<td class="n">${int(sum("model_calls"))}</td><td class="n">${int(sum("input_tokens"))}</td><td class="n">${int(sum("output_tokens"))}</td>` +
      `<td class="n c-money">${gs.some((g) => !g.cost_known) ? "≥" : ""}${usd(data.cost)}</td><td class="l c-share"></td><td class="l c-sum"></td><td class="l c-others"></td></tr>`;
  }

  function empty() {
    const box = $(".empty"), table = $("table.costs");
    if (data.groups.length) { box.hidden = true; table.hidden = false; return; }
    table.hidden = true; box.hidden = false;
    if (data.total) {
      box.innerHTML = `<h1>No runs match${query ? ` &ldquo;${esc(query)}&rdquo;` : ""}${status ? ` among the ${esc(status)} runs` : ""}</h1>` +
        `<p>${plural(data.total, "run")} in the folder in all.</p><button type="button" id="clear">Add up every run</button>`;
      return;
    }
    const where = esc(data.where);
    box.innerHTML = `<h1>${data.exists ? `No runs in ${where} yet` : `${where} does not exist yet`}</h1>` +
      `<p>Say who each run is for, and its cost is added up here by customer, by user and by day:</p>` +
      `<pre>with at.run("support-agent", budget=at.Budget(usd=2.00), customer="acme", user="u-1042", tags=["chat"]):\n    ...</pre>` +
      `<p>Or fill the folder with the offline demo, which needs no key: <code>agent-tracer demo --runs ${where}</code></p>`;
  }

  // the shared budgets' limits for today (or this month): money against a limit, so the vermilion pen
  function limits() {
    const box = $(".limits"), rows = data.limits || [];
    if (!rows.length) { box.hidden = true; return; }
    box.hidden = false;
    const who = (r) => r.scope === "all" ? "everything" : `${r.scope} ${r.key}`;
    const pen = (r) => {
      if (r.limit_usd == null || r.limit_usd <= 0) return "";
      const w = 80, f = Math.min((r.spent + r.held) / r.limit_usd, 1);
      return `<svg class="pen" width="${w}" height="12" viewBox="0 0 ${w} 12" role="img" aria-label="${Math.round(f * 100)}% of the limit spent or held">` +
        `<line class="track" x1="0" x2="${w - 2}" y1="8" y2="8"/><line class="spent" x1="0" x2="${(f * (w - 2)).toFixed(1)}" y1="8" y2="8"/>` +
        `<line class="limit" x1="${w - 1}" x2="${w - 1}" y1="1" y2="12"/></svg>`;
    };
    box.innerHTML = `<h2>Shared limits <small>from <code>${esc(data.budgets)}</code>, across every run and process</small></h2>` +
      `<table class="runs shared"><thead><tr><th class="l" scope="col">who</th><th class="l c-period" scope="col">period</th><th class="c-calls" scope="col">calls</th>` +
      `<th class="c-spent" scope="col">spent</th><th class="c-held" scope="col">held</th><th scope="col">$ / limit</th><th scope="col">left</th></tr></thead><tbody>` +
      rows.map((r) => `<tr><td class="l">${esc(who(r))}</td><td class="l num c-period">${esc(r.period)}</td><td class="n c-calls">${int(r.calls)}</td>` +
        `<td class="n c-spent">${usd(r.spent)}</td><td class="n c-held">${r.held ? usd(r.held) : ""}</td>` +
        `<td class="n c-money">${r.limit_usd != null ? `${usd(r.spent + r.held)} <span class="of">/ $${r.limit_usd.toFixed(2)}</span>${pen(r)}` : '<span class="of">no limit</span>'}</td>` +
        `<td class="n">${r.left != null ? usd(Math.max(r.left, 0)) : ""}</td></tr>`).join("") + `</tbody></table>`;
  }

  function source() {
    if (R) {
      $(".source").innerHTML = `${plural(data.files, "file")} · ${plural(data.spans, "span")} · in the replay this is not live; <a href="${esc(R.quick_start)}">run it yourself</a>`;
      return;
    }
    const read = L ? `read in this browser at ${esc(clock(data.now_ns / 1e6))}; nothing was uploaded` : `read ${esc(clock(lastOk))}`;
    $(".source").innerHTML = `${plural(data.files, "file")} · ${plural(data.spans, "span")} · ${read}`;
  }

  function render() {
    document.querySelector(".costs th.c-key").textContent = KEYS[by];
    document.querySelector(".costs th.c-others").textContent = OTHERS[by];
    $(".costs tbody").innerHTML = data.groups.map(row).join("");
    foot(); summary(); filters(); empty(); limits(); source();
  }

  // ---- reading again, with the current filters ------------------------------------
  const params = () => {
    const p = new URLSearchParams({ by });
    if (status) p.set("status", status);
    if (query) p.set("q", query);
    return p;
  };
  async function load() {
    if (signal?.aborted) return;  // the in-browser viewer has moved to another view
    if (L) { data = L.costs(by, status, query); render(); return; }
    const asked = params().toString();
    try {
      const res = await fetch(R ? `${R.costs}${by}-${status || "all"}.json` : "api/costs?" + asked, { cache: "no-store" });
      if (!res.ok) throw new Error(String(res.status));
      const next = await res.json();
      if (asked !== params().toString()) return;  // the filters changed while this was on its way
      const changed = next.version !== data.version || next.by !== data.by || next.status !== data.status || next.q !== data.q || problem;
      data = next; lastOk = Date.now(); problem = "";
      if (changed) render(); else source();
    } catch (_) {
      problem = R ? "These figures could not be loaded; the ones below are the last shown."
        : `Lost contact with the viewer at ${clock(Date.now())}; trying again. The figures below are the last ones read.`;
      summary();
    }
  }
  function poll() { load().finally(() => setTimeout(poll, problem ? 4000 : 2000)); }
  function refilter() {
    if (L) L.replace("costs", params());
    else history.replaceState(null, "", "?" + params());
    clearTimeout(pending);
    pending = setTimeout(load, 120);
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-by]");
    if (b) { by = b.dataset.by; filters(); return refilter(); }
    const s = e.target.closest("[data-status]");
    if (s) { status = s.dataset.status; filters(); return refilter(); }
    if (e.target.id === "clear") { query = ""; status = ""; $("#q").value = ""; filters(); refilter(); }
  }, on);
  const input = $("#q");
  input.value = query;
  if (R) {
    input.disabled = true;
    input.placeholder = "in the replay this is not live";
    input.title = "Search needs the viewer itself: run it yourself (see the line at the foot of the page)";
  }
  input.addEventListener("input", () => { query = input.value.trim(); refilter(); });
  input.addEventListener("keydown", (e) => { if (e.key === "Escape") { input.value = ""; query = ""; refilter(); input.blur(); } });
  document.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "/") { e.preventDefault(); input.focus(); input.select(); }
    const pick = { c: "customer", u: "user", d: "day" }[e.key];
    if (pick) { by = pick; filters(); refilter(); }
  }, on);

  render();
  if (!R && !L) setTimeout(poll, 2000);
  else if (R) {  // a replay opened on a link that names a grouping or status: load that one
    const p = new URLSearchParams(location.search), b = p.get("by"), s = p.get("status");
    if ((BY.includes(b) && b !== by) || (STATUSES.includes(s) && s !== status)) {
      by = BY.includes(b) ? b : by; status = STATUSES.includes(s) ? s : status;
      filters(); load();
    }
  }
};
if (window.COSTS) window.AgentTracerViews.costs();
