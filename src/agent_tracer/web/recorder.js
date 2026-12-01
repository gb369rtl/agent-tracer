// Chart Recorder: draws one run from the view JSON in window.RUN.
// Time runs left to right on a true scale; the vermilion pen is cumulative cost against the dashed limit.
// In the in-browser viewer (live.js) the page is one of several views in one document: its listeners go when `signal` aborts.
window.AgentTracerViews = window.AgentTracerViews || {};
window.AgentTracerViews.run = (signal) => {
  "use strict";
  const on = { signal };
  const ROW = 24, NS = "http://www.w3.org/2000/svg";
  const names = () => $(".names").getBoundingClientRect().width || 240;  // the sticky name column (narrower on a phone)
  const pad = () => Math.min(124, Math.max(84, $(".strip").clientWidth * 0.25));  // room right of the run for the limit and total labels
  const $ = (sel) => document.querySelector(sel);
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let run = window.RUN, scale = null, selected = 0, nowMs = null, problem = "";
  const replay = window.SERVED && window.SERVED.replay;  // a static replay of a recorded run (agent_tracer.replay)

  const usd = (x) => x == null ? "?" : x >= 1 ? "$" + x.toFixed(2) : "$" + x.toFixed(4);
  const int = (x) => (x || 0).toLocaleString("en-US");
  const limitUsd = (x) => x == null ? "?" : "$" + (x >= 0.1 || x === 0 ? x.toFixed(2) : String(+x.toPrecision(2)));
  const ms = (x) => x >= 10000 ? (x / 1000).toFixed(1) + " s" : Math.round(x).toLocaleString("en-US") + " ms";
  const plain = (a) => String(a).replace(/\b[a-z][\w.-]*:(?=[\w.-]+$)/i, "");  // "downgrade to anthropic:claude-haiku-5-5" -> "... claude-haiku-5-5"
  const guardText = (r) => `${plain(r.guard_action)} · ${r.guard_limit}`;
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const el = (tag, attrs = {}, parent) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  };

  // ---- the run line and verdict -------------------------------------------
  function runline() {
    const v = run, stopped = v.end_reason.startsWith("stopped");
    const over = v.budget_usd != null && v.cost != null && v.cost > v.budget_usd * 0.9;
    const status = v.status || (v.finished ? v.end_reason.split(":")[0] : "open");
    const back = window.SERVED ? `<a class="back" href="${esc(window.SERVED.index)}">&larr; all runs</a>` : "";
    $(".runline").innerHTML = back +
      `<span>run <b class="num">${esc(v.run_id || v.trace_id.slice(0, 16))}</b> · ${esc(v.agent)}</span>` +
      (v.customer || v.user ? `<span title="${esc((v.tags || []).length ? "tags: " + v.tags.join(", ") : "")}">for ${esc([v.customer, v.user].filter(Boolean).join(" · "))}</span>` : "") +
      `<span class="status ${esc(status)} ${stopped ? "stopped" : ""}">${esc(status)}</span>` +
      `<span class="num ${over ? "over" : ""}">${usd(v.cost)}${v.budget_usd != null ? " / " + limitUsd(v.budget_usd) : ""}</span>` +
      `<span class="num">${v.steps} model calls${v.budget_steps != null ? " / " + v.budget_steps : ""}</span>` +
      `<span class="num">${ms(v.duration_ms)}</span>` +
      `<span>${esc(v.models.join(" → ") || "no model calls")}</span>` +
      (v.stand_in ? `<span class="standin" title="Recorded with a scripted stand-in model, priced as the model named; no real model was called.">stand-in model</span>`
        : replay ? `<span class="real" title="${esc(replay.real_title)}">real model</span>` : "") +
      `<span class="spark" title="Input tokens per model call; the shaded part was read from cache">input per call ${sparkline()}</span>`;
    const runHref = (trace) => window.LOCAL ? window.LOCAL.href(`run/${trace}`) : `${trace}${replay ? ".html" : ""}`;
    const family = (v.parent ? ` <a class="family" href="${esc(runHref(v.parent))}">&uarr; the session that started it</a>` : "") +
      ((v.children || []).length ? ` <span class="family">Subagents: ${v.children.map((c) => `<a href="${esc(runHref(c.trace_id))}">${esc(c.agent)} ${usd(c.cost)}</a>`).join(", ")}.</span>` : "");
    $(".verdict").innerHTML = esc(v.verdict) + family + (v.compared ? ` <small>${esc(v.compared)}</small>` : "") +
      (v.stand_in ? ` <small>Recorded with the offline demo's stand-in model: it is priced as ${esc(v.models.join(" and ") || "the model named")}, but no real model was called.</small>` : "") +
      (problem ? ` <small class="problem">${esc(problem)}</small>` : "") +
      ((v.findings || []).length ? `<ul class="findings">${v.findings.map((f) => `<li>${esc(f.text || "")}</li>`).join("")}</ul>` : "");
  }

  function sparkline() {
    const calls = run.rows.filter((r) => r.kind === "model");
    if (calls.length < 2) return "";
    const w = 140, h = 22, max = Math.max(...calls.map((r) => r.input_tokens), 1), bw = w / calls.length;
    let bars = "";
    calls.forEach((r, i) => {
      const total = (r.input_tokens / max) * h, cached = (r.cache_read / max) * h;
      bars += `<rect x="${(i * bw).toFixed(1)}" y="${(h - total).toFixed(1)}" width="${Math.max(bw - 1, 1).toFixed(1)}" height="${total.toFixed(1)}" fill="#3A4048"/>`;
      if (cached) bars += `<rect x="${(i * bw).toFixed(1)}" y="${(h - cached).toFixed(1)}" width="${Math.max(bw - 1, 1).toFixed(1)}" height="${cached.toFixed(1)}" fill="#E9EBEE"/>`;
    });
    return `<svg width="${w}" height="${h}" role="img" aria-label="input tokens per model call, from ${int(calls[0].input_tokens)} to ${int(calls[calls.length - 1].input_tokens)}">${bars}</svg>` +
      `<span class="num">${int(calls[calls.length - 1].input_tokens)}</span>`;
  }

  // ---- the strip chart ------------------------------------------------------
  const units = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1e3, 2e3, 5e3, 1e4, 2e4, 6e4, 12e4, 3e5, 6e5];
  const span = () => Math.max(run.duration_ms, nowMs || 0, 1);
  const fit = () => { scale = Math.max(($(".strip").clientWidth - names() - pad()) / span(), 0.0005); };
  const unitFor = (pxPerMs) => units.find((u) => u * pxPerMs >= 7) || units[units.length - 1];
  const label = (t) => t >= 1000 ? (t / 1000).toFixed(t % 1000 ? 1 : 0) + "s" : t + "ms";

  function chart() {
    if (scale == null) fit();
    const rows = run.rows, width = Math.ceil(span() * scale) + pad(), height = Math.max(rows.length, 4) * ROW;
    const unit = unitFor(scale), x = (t) => t * scale;

    // names column
    $(".names").innerHTML = rows.map((r, i) => {
      const k = r.kind === "model" ? r.step : r.kind === "guard" ? "!" : "";
      return `<div class="${r.kind}${i === selected ? " sel" : ""}" data-row="${i}" title="${esc(r.name)}"><span class="k">${k}</span>${esc(r.kind === "guard" ? guardText(r) : r.name)}</div>`;
    }).join("");

    // the time scale
    const sc = $(".scale svg");
    sc.innerHTML = ""; sc.setAttribute("width", width); sc.setAttribute("height", 22);
    for (let t = 0; t <= span(); t += unit * 10) el("text", { x: x(t) + 3, y: 15 }, sc).textContent = label(t);

    const svg = $("svg.track");
    svg.innerHTML = ""; svg.setAttribute("width", width); svg.setAttribute("height", height);
    // millimetre paper, snapped to the scale: one minor cell is one unit of time
    const grid = el("g", {}, svg);
    for (let t = 0, i = 0; t <= span() + unit; t += unit, i++) {
      el("line", { x1: x(t), x2: x(t), y1: 0, y2: height, class: i % 10 === 0 ? "major" : "minor" }, grid);
    }
    for (let y = 0; y <= height; y += ROW / 2) el("line", { x1: 0, x2: width, y1: y, y2: y, class: y % (ROW * 5) === 0 ? "major" : "minor" }, grid);
    el("rect", { x: 0, y: selected * ROW, width, height: ROW, class: "selrow" }, svg);

    // the cost pen's vertical scale: the whole chart height, from $0 to a little over the limit or the total
    const top = Math.max(run.budget_usd || 0, ...rows.map((r) => r.total || 0), ...rows.map((r) => (r.total || 0) + (r.reserved || 0)), 1e-9) * 1.08;
    const y = (d) => height - (d / top) * (height - 8);

    // reservation bands: what each model call was allowed to cost, from spent to spent + reserved
    let spent = 0;
    rows.forEach((r) => {
      if (r.kind !== "model") return;
      if (r.reserved != null) {
        el("rect", { x: x(r.start_ms), width: Math.max(x(r.ms), 2), y: y(spent + r.reserved), height: Math.max(y(spent) - y(spent + r.reserved), 1), class: "reserve" }, svg)
          .appendChild(el("title")).textContent = `reserved ${usd(r.reserved)} before model call ${r.step}; it cost ${usd(r.cost)}`;
      }
      spent += r.cost || 0;
    });

    // bars: model calls filled, tool calls outlined, so shape carries the kind
    rows.forEach((r, i) => {
      const bx = x(r.start_ms), bw = Math.max(x(r.ms), 2), by = i * ROW + 5;
      if (r.kind === "guard") {
        el("line", { x1: bx, x2: bx, y1: 0, y2: height, class: "guard-line" }, svg);
        const words = r.guard_action === "stop" ? `stopped · ${r.guard_limit}` : guardText(r);
        el("text", bx > x(span()) * 0.55 ? { x: bx - 4, y: i * ROW + 16, class: "guard-label", "text-anchor": "end" } : { x: bx + 4, y: i * ROW + 16, class: "guard-label" }, svg).textContent = words;
        return;
      }
      el("rect", { x: bx, y: by, width: bw, height: ROW - 10, class: (r.kind === "model" ? "bar-model" : "bar-tool") + (r.error ? " bar-err" : "") }, svg);
      if (r.error) el("text", { x: bx + bw + 3, y: by + 12, class: "x" }, svg).textContent = "✕";
      const hit = el("rect", { x: 0, y: i * ROW, width, height: ROW, class: "hit", "data-row": i }, svg);
      el("title", {}, hit).textContent = `${r.name} · ${ms(r.ms)}${r.cost != null ? " · " + usd(r.cost) : ""}`;
    });

    // the limit, dashed, and the pen: cumulative cost, stepping up as each model call returns
    if (run.budget_usd != null) {
      el("line", { x1: 0, x2: width, y1: y(run.budget_usd), y2: y(run.budget_usd), class: "limit" }, svg);
      el("text", { x: x(span()) + 6, y: y(run.budget_usd) - 4, class: "limit-label" }, svg).textContent = `limit ${limitUsd(run.budget_usd)}`;
    }
    let pts = [[0, y(0)]], total = 0;
    rows.forEach((r) => {
      if (r.kind !== "model" || r.cost == null) return;
      const end = x(r.start_ms + r.ms);
      pts.push([end, y(total)]); total += r.cost; pts.push([end, y(total)]);
    });
    pts.push([x(span()), y(total)]);
    el("polyline", { points: pts.map((p) => p.map((n) => n.toFixed(1)).join(",")).join(" "), class: "pen" }, svg);
    el("text", { x: x(span()) + 6, y: Math.min(y(total) + 4, height - 4), class: "limit-label" }, svg).textContent = usd(total);
    if (nowMs != null) el("line", { x1: x(nowMs), x2: x(nowMs), y1: 0, y2: height, class: "now" }, svg);
  }

  // ---- the ledger -------------------------------------------------------------
  function ledger() {
    const rows = run.rows, cost = run.cost || rows.reduce((s, r) => s + (r.cost || 0), 0) || 1;
    const folded = new Map(), heads = new Map();
    run.repeats.forEach((rep, g) => {
      for (let i = rep.rows[0]; i <= rep.rows[rep.rows.length - 1]; i++) folded.set(i, g);
      heads.set(rep.rows[0], rep);
    });
    let html = "";
    rows.forEach((r, i) => {
      if (heads.has(i)) {
        const rep = heads.get(i), same = rep.same_result === true ? "same result" : rep.same_result === false ? "different results" : "results not captured";
        html += `<tr class="loop" data-group="${folded.get(i)}" title="model calls ${rep.first_step}–${rep.last_step}, same arguments, ${same}">` +
          `<td class="n">${rep.first_step}</td><td class="l">loop</td><td class="name">${esc(rep.tool)} ×${rep.count}</td><td></td><td></td><td></td>` +
          `<td class="n">${usd(rep.cost)}</td><td class="n">${usd(rows[rep.rows[rep.rows.length - 1]].total)}</td></tr>`;
      }
      const share = r.cost != null ? `<span class="share" aria-hidden="true"><i data-share="${Math.min(100, (r.cost / cost) * 100).toFixed(1)}"></i></span>` : "";
      const isModel = r.kind === "model";
      html += `<tr class="${r.kind}${folded.has(i) ? " folded" : ""}${i === selected ? " sel" : ""}" data-row="${i}" ${folded.has(i) ? `data-in="${folded.get(i)}"` : ""}>` +
        `<td class="n">${isModel ? r.step : ""}</td><td class="l">${r.kind}</td>` +
        `<td class="name" title="${esc(r.kind === "guard" ? r.guard_action : r.name)}">${esc(r.kind === "guard" ? guardText(r) : r.name)}${r.error ? " ✕" : ""}</td>` +
        `<td class="n">${isModel ? int(r.input_tokens) : ""}</td><td class="n">${isModel ? int(r.output_tokens) : ""}</td>` +
        `<td class="n">${r.kind === "guard" ? "" : Math.round(r.ms).toLocaleString("en-US")}</td>` +
        `<td class="n">${isModel ? (r.unexplained_tokens ? `<abbr class="hidden-tokens" title="${int(r.unexplained_tokens)} tokens in the provider's total that no usage field explains; not priced">≥</abbr>` : "") + usd(r.cost) + share : ""}</td><td class="n">${r.kind === "guard" ? "" : usd(r.total)}</td></tr>`;
    });
    $(".ledger tbody").innerHTML = html;
    // each call's share of the cost, set as a property: the pages' Content-Security-Policy allows no inline style attribute
    for (const bar of document.querySelectorAll(".ledger i[data-share]")) bar.style.width = bar.dataset.share + "%";
  }

  // ---- the drawer ---------------------------------------------------------------
  const pretty = (v) => esc(typeof v === "string" ? v : JSON.stringify(v, null, 2));
  function drawer() {
    const r = run.rows[selected];
    if (!r) { $(".drawer").innerHTML = "<h2>No steps recorded yet.</h2>"; return; }
    const facts = [["started", ms(r.start_ms)], ["took", ms(r.ms)]];
    if (r.kind === "model") facts.push(["input", int(r.input_tokens)], ["  cache read", int(r.cache_read)], ["  cache write", int(r.cache_write)],
      ["output", int(r.output_tokens)], ["  reasoning", int(r.reasoning)],
      ...(r.unexplained_tokens ? [["unexplained", int(r.unexplained_tokens) + " in the provider's total, in no usage field"],
        ["  not priced", r.unexplained_max != null ? "up to " + usd(r.unexplained_max) + " at the output price" : "the reported cost includes them"]] : []),
      ["cost", (r.unexplained_tokens && r.unexplained_max != null ? "≥ " : "") + usd(r.cost)], ["reserved first", usd(r.reserved)],
      ["cost source", r.cost_source || "?"], ["total after", usd(r.total)]);
    if (r.kind === "tool") facts.push(["call id", r.call_id || "none"], ["total so far", usd(r.total)]);
    if (r.kind === "guard") facts.push(["limit", r.guard_limit], ["at", r.guard_value], ["action", r.guard_action]);
    if (r.error) facts.push(["error", r.error]);
    const c = r.content || {};
    const parts = [];
    const add = (title, value) => { if (value != null) parts.push(`<div><h3>${title}</h3><pre>${pretty(value)}</pre></div>`); };
    add("arguments", c["gen_ai.tool.call.arguments"]); add("result", c["gen_ai.tool.call.result"]);
    const msgs = c["gen_ai.input.messages"];
    if (Array.isArray(msgs) && msgs.length) add(`last input message (of ${msgs.length})`, msgs[msgs.length - 1]);
    add("output", c["gen_ai.output.messages"]);
    if (!Object.keys(c).length && r.kind !== "guard") parts.push(`<div><h3>content</h3><pre>not captured (capture is off for this run)</pre></div>`);
    let diff = "";
    if (r.diff) {
      diff = `<div class="diff"><h3>state, changed since the last model call</h3><pre>` + Object.entries(r.diff).map(([k, d]) =>
        `${esc(k)}: <span class="before">${pretty(d.before)}</span> → <span class="after">${pretty(d.after)}</span>`).join("\n") + `</pre></div>`;
    }
    $(".drawer").innerHTML = `<h2>${r.kind === "model" ? "model call " + r.step + " · " : r.kind + " · "}${esc(r.name)}</h2>` +
      `<div><h3>figures</h3><dl>${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl></div>` +
      (diff + parts.join("") || "<div></div>");
  }

  // ---- would a lower limit have stopped it sooner? ---------------------------
  function wouldStop() {
    const limit = parseFloat($("#limit").value);
    if (!(limit > 0)) { $("#would").textContent = ""; return; }
    let spent = 0;
    for (const r of run.rows) {
      if (r.kind !== "model" || r.cost == null) continue;
      const reserved = r.reserved != null ? r.reserved : r.cost;
      if (spent + reserved > limit) { $("#would").textContent = `would have refused model call ${r.step} with ${usd(spent)} spent`; return; }
      spent += r.cost;
    }
    $("#would").textContent = `would not have stopped this run (${usd(run.cost)})`;
  }

  // ---- selection and keys (Perfetto's: W/S zoom, A/D pan, . and , step, F fit, Q drawer) ----
  function select(i, scroll = true) {
    selected = Math.max(0, Math.min(run.rows.length - 1, i));
    document.querySelectorAll(".names div.sel, .ledger tr.sel").forEach((n) => n.classList.remove("sel"));
    document.querySelectorAll(`[data-row="${selected}"]`).forEach((n) => { if (n.tagName !== "rect") n.classList.add("sel"); });
    $("svg.track .selrow")?.setAttribute("y", selected * ROW);
    drawer();
    if (scroll) {
      document.querySelector(`.names [data-row="${selected}"]`)?.scrollIntoView({ block: "nearest" });
      const tr = document.querySelector(`.ledger tr[data-row="${selected}"]:not(.folded)`);
      tr?.scrollIntoView({ block: "nearest" });
      const r = run.rows[selected], strip = $(".strip"), bx = r.start_ms * scale;
      if (bx < strip.scrollLeft || bx > strip.scrollLeft + strip.clientWidth - 260) strip.scrollLeft = Math.max(bx - 40, 0);
    }
  }

  function zoom(factor) {
    const strip = $(".strip"), centre = (strip.scrollLeft + strip.clientWidth / 2 - names()) / scale;
    scale *= factor; chart();
    strip.scrollLeft = centre * scale - strip.clientWidth / 2 + names();
  }

  document.addEventListener("click", (e) => {
    const loop = e.target.closest("tr.loop");
    if (loop) { document.querySelectorAll(`tr[data-in="${loop.dataset.group}"]`).forEach((n) => n.classList.toggle("open")); return; }
    const hit = e.target.closest("[data-row]");
    if (hit) select(+hit.dataset.row, hit.tagName === "TR" || hit.tagName === "DIV" ? false : true);
  }, on);
  document.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT") return;
    const k = e.key.toLowerCase(), strip = $(".strip");
    if (k === "w") zoom(1.5); else if (k === "s") zoom(1 / 1.5);
    else if (k === "a") strip.scrollLeft -= strip.clientWidth / 4; else if (k === "d") strip.scrollLeft += strip.clientWidth / 4;
    else if (k === "." || k === "j") select(selected + 1); else if (k === "," || k === "k") select(selected - 1);
    else if (k === "f") { fit(); chart(); } else if (k === "q") document.body.classList.toggle("drawer-closed");
    else return;
    e.preventDefault();
  }, on);
  $("#limit").addEventListener("input", wouldStop);
  $("#copy")?.addEventListener("click", () => navigator.clipboard?.writeText($("#case").textContent).then(() => { $("#copy").textContent = "copied"; }));
  addEventListener("resize", () => { fit(); chart(); }, on);

  function draw() { runline(); chart(); ledger(); select(selected, false); }
  draw();

  // ---- live: while the run is still being written, poll and let the now-pen advance ----
  if (window.LIVE) {
    const api = window.SERVED ? window.SERVED.api : "api/run" + location.search;
    const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const tick = async () => {
      let wait = 1000;
      try {
        const res = await fetch(api, { cache: "no-store" });
        if (res.status === 404) {
          problem = "This run is no longer in the folder (its file was removed or replaced); the picture below is the last one read.";
          nowMs = null; runline(); return;
        }
        if (!res.ok) throw new Error(String(res.status));
        const next = await res.json();
        const grew = next.rows.length !== run.rows.length, ended = next.finished !== run.finished;
        run = next; problem = "";
        nowMs = run.finished || run.status === "unfinished" ? null : Date.now() - run.started_ns / 1e6;
        if (grew || ended || nowMs != null) { fit(); draw(); }
        if (run.status === "unfinished") wait = 5000;
      } catch (_) {
        problem = `Lost contact with the viewer at ${clock(Date.now())}; trying again. The picture below is the last one read.`;
        runline(); wait = 3000;
      }
      if (!run.finished) setTimeout(tick, wait);
    };
    setTimeout(tick, 1000);
    if (!reduced) {
      const pen = () => { if (nowMs != null) { nowMs = Date.now() - run.started_ns / 1e6; const n = $("svg.track .now"); if (n) { n.setAttribute("x1", nowMs * scale); n.setAttribute("x2", nowMs * scale); } } if (!run.finished) requestAnimationFrame(pen); };
      requestAnimationFrame(pen);
    }
  }
};
if (window.RUN) window.AgentTracerViews.run();
