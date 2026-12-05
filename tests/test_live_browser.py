"""The in-browser viewer in a real browser (Playwright's Chromium, headless), on the built site served under
/agent-tracer/ as GitHub Pages serves it: the sample, a trace this library wrote, a folder, files it must refuse, a
large file, the replay pages under their Content-Security-Policy, and no request after the page has loaded.

Needs Chromium (`uv run playwright install chromium`); without it these tests are skipped, unless
AGENT_TRACER_BROWSER_TESTS is set (CI sets it), when they fail instead."""

from __future__ import annotations

import functools
import gzip
import json
import os
import re
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agent_tracer import replay
from agent_tracer.demo import fill
from agent_tracer.runfiles import Folder
from agent_tracer.runview import summaries, view_of

ROOT = Path(__file__).parents[1]
REQUIRED = bool(os.environ.get("AGENT_TRACER_BROWSER_TESTS"))

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """The site, built and served under /agent-tracer/ on a port the system picks."""
    root = tmp_path_factory.mktemp("pages")
    replay.build(ROOT / "replay" / "data", root / "agent-tracer")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/agent-tracer/"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        if REQUIRED:
            pytest.fail("Playwright is not installed")
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except PlaywrightError as exc:
            if REQUIRED:
                raise
            pytest.skip(f"no Chromium for Playwright ({str(exc).splitlines()[0]}); run `uv run playwright install chromium`")
        yield b
        b.close()


class Visit:
    """A page that records every request, console error, uncaught error and Content-Security-Policy violation."""

    def __init__(self, browser, url: str, width: int = 1440):
        self.page = browser.new_page(viewport={"width": width, "height": 900})
        self.requests: list[str] = []
        self.problems: list[str] = []
        self.page.add_init_script("window.__csp = []; document.addEventListener('securitypolicyviolation', "
                                  "(e) => window.__csp.push(e.violatedDirective + ' ' + e.blockedURI));")
        self.page.on("request", lambda r: self.requests.append(r.url))
        self.page.on("console", lambda m: self.problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
        self.page.on("pageerror", lambda e: self.problems.append(f"page error: {e}"))
        self.page.on("requestfailed", lambda r: self.problems.append(f"request failed: {r.url}"))
        self.page.goto(url, wait_until="load")
        self.page.evaluate("document.fonts.ready.then(() => true)")
        self.loaded = len(self.requests)

    def after_load(self) -> list[str]:
        return self.requests[self.loaded:]

    def check(self) -> None:
        csp = self.page.evaluate("window.__csp")
        assert not self.problems and not csp, (self.problems, csp)
        self.page.close()


def rows(page, n: int | None = None) -> list[str]:
    page.wait_for_selector(".runs tbody tr[data-trace]")
    if n is not None:
        page.wait_for_function(f"() => document.querySelectorAll('.runs tbody tr[data-trace]').length === {n}")
    return page.eval_on_selector_all(".runs tbody tr[data-trace] td.c-run a", "els => els.map((a) => a.textContent)")


def test_the_landing_page_is_live_and_asks_for_nothing_else(site, browser):
    v = Visit(browser, site)
    page = v.page
    assert page.locator(".live-band").inner_text().startswith("The viewer, running in your browser")
    assert page.locator("#try h2").text_content() == "Try it live" and page.locator("#try-sample").is_visible()
    assert "never uploads them" in page.locator("#try .private").inner_text()
    csp = page.get_attribute('meta[http-equiv="Content-Security-Policy"]', "content")
    assert "default-src 'none'" in csp and "script-src 'self';" in csp and "connect-src 'self'" in csp and "unsafe" not in csp
    hosts = {re.match(r"https?://[^/]+", u).group(0) for u in v.requests if u.startswith("http")}
    assert hosts == {site.rsplit("/agent-tracer/", 1)[0]}, hosts  # nothing from any other site, not even a font
    v.check()


def test_the_sample_opens_in_every_view_and_only_the_sample_is_fetched(site, browser):
    v = Visit(browser, site)
    page = v.page
    page.click("#try-sample")
    assert len(rows(page, 21)) == 21
    assert page.url.endswith("#sample/runs") and page.locator(".verdict").inner_text().startswith("21 runs: 16 completed, 4 stopped by the guard")
    assert "nothing was uploaded" in page.locator(".foot .source").inner_text()
    page.click(".statuses button[data-status='stopped']")
    assert rows(page, 4) == ["live", "quota", "spend", "loop"] and page.url.endswith("#sample/runs?status=stopped")

    page.click(".pages a:text('costs')")
    page.wait_for_selector(".costs tbody tr")
    keys = page.eval_on_selector_all(".costs td.c-key a", "els => els.map((a) => a.textContent)")
    assert keys == ["northwind", "acme", "bluebell", "no customer"]
    assert "customer bluebell" in page.locator(".limits").inner_text()  # the sample's shared limit
    page.click("[data-by='day']")
    page.wait_for_function("() => document.querySelector('.costs th.c-key').textContent === 'day (UTC)'")
    assert page.eval_on_selector_all(".costs td.c-key a", "els => els.map((a) => a.textContent)") == ["2026-11-28", "2026-11-27", "2026-11-26"]
    page.fill("#q", "customer:acme")  # the search works here: the page adds up what it read
    page.wait_for_function("() => document.querySelector('.verdict').textContent.startsWith('7 of 21 runs')")
    page.click(".costs td.c-key a >> nth=0")  # a group opens the runs index filtered to it
    assert "#sample/runs?q=customer%3Aacme%20day%3A2026-11-28" in page.url and rows(page)
    assert all("acme" in t for t in page.eval_on_selector_all(".runs td.c-for", "els => els.map((td) => td.textContent)"))

    page.goto(site + "#sample/runs")
    page.click("td.c-run a:text-is('spend')")
    page.wait_for_selector(".ledger tbody tr")
    verdict = page.locator(".verdict").inner_text()
    assert verdict.startswith("Stopped by the guard after model call 9") and "Moved to claude-haiku-5-5 after model call 3" in verdict
    assert page.locator("#case").inner_text() == "tg import-otel demo/demo.jsonl --case support-agent-spend --cases cases/"
    assert page.evaluate("[...document.querySelectorAll('.ledger i[data-share]')].every((i) => i.style.width.endsWith('%'))")
    page.go_back()
    assert len(rows(page, 21)) == 21

    fetched = [u.split("/agent-tracer/", 1)[1] for u in v.after_load()]
    assert fetched and all(u.startswith("sample/") for u in fetched), fetched
    v.check()


def test_a_deep_link_into_the_sample_opens_that_view(site, browser):
    v = Visit(browser, site + "#sample/costs?by=user")
    v.page.wait_for_selector(".costs tbody tr")
    assert v.page.locator(".costs th.c-key").inner_text().lower() == "user"
    v.check()


@pytest.fixture(scope="module")
def written(tmp_path_factory) -> Path:
    """Runs this library wrote, as the tests make them: a provider failure, content and state captured, an unpriced
    model, a spool segment, and a torn line."""
    from test_live import _extra_runs

    folder = tmp_path_factory.mktemp("written")
    _extra_runs(folder)
    return folder


def test_a_trace_this_library_wrote_opens_and_nothing_is_requested(site, browser, written):
    folder = Folder(written)
    folder.refresh()
    expected = [r.run_id for r in reversed(summaries(folder))]
    v = Visit(browser, site)
    page = v.page
    page.set_input_files("#try-files", [str(p) for p in sorted(written.rglob("*.jsonl"))])
    assert rows(page, len(expected)) == expected
    assert page.url.endswith("#file/runs")
    assert "skipped 1 unreadable line in error.jsonl" in page.locator(".foot .source").inner_text()
    for run_id in ("failed", "captured", "unpriced"):
        page.click(f"td.c-run a:text-is('{run_id}')")
        page.wait_for_selector(".ledger tbody tr")
        trace = page.url.rsplit("/", 1)[1]
        assert page.locator(".verdict").evaluate("(el) => el.firstChild.textContent.trim()") == view_of(folder, trace=trace).verdict
        page.go_back()
        rows(page)
    assert v.after_load() == []  # the files were read in the page: nothing went anywhere
    page.reload()  # and nothing was kept
    page.wait_for_selector(".try-state.problem")
    assert "Nothing is open" in page.locator(".try-state").inner_text() and page.url.endswith("#try")
    v.check()


def test_a_runs_folder_opens_as_the_viewer_reads_it(site, browser, tmp_path):
    runs = tmp_path / "runs"
    fill(runs, realistic=False)
    v = Visit(browser, site)
    v.page.set_input_files("#try-folder", str(runs))
    assert len(rows(v.page, 19)) == 19
    assert v.page.locator(".runline .where").inner_text() == "runs"
    assert v.after_load() == []
    v.check()


BAD = [
    ("notes.txt", b"hello\nworld\n", "notes.txt is not a trace file this viewer can read: none of its 2 lines is OTLP JSON (line 1:"),
    ("empty.jsonl", b"", "empty.jsonl is empty"),
    ("other.jsonl", b'{"resourceLogs": []}\n{"hello": 1}\n', "other.jsonl holds no spans"),
    ("pretty.json", json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": []}]}]}, indent=2).encode(), "jq -c . FILE"),
    ("broken.jsonl.gz", b"\x1f\x8b\x08\x00not really gzip", "broken.jsonl.gz looks gzipped but could not be unpacked"),
    ("picture.png", bytes(range(256)) * 40, "picture.png is not a trace file this viewer can read"),
]


@pytest.mark.parametrize("name, body, says", BAD, ids=[b[0] for b in BAD])
def test_a_file_that_is_not_a_trace_is_refused_with_a_clear_message(site, browser, name, body, says):
    v = Visit(browser, site)
    page = v.page
    page.set_input_files("#try-files", files=[{"name": name, "mimeType": "application/octet-stream", "buffer": body}])
    page.wait_for_selector(".try-state.problem")
    text = page.locator(".try-state").inner_text()
    assert says in text and "OTLP JSON Lines" in text, text
    assert page.locator("#about").is_visible() and not page.locator("#view").inner_html()
    assert v.after_load() == []
    v.check()


IDS = re.compile(r'("(?:traceId|spanId|parentSpanId)":")([0-9a-f]{5})')


def _copies(text: str, path: Path, count: int) -> None:
    """`text` (lines of OTLP JSON) written `count` times, each copy with its own trace and span ids and run ids."""
    with path.open("w", encoding="utf-8") as out:
        for k in range(count):
            out.write(IDS.sub(lambda m: m.group(1) + f"{k:05x}", re.sub(r'("agent_tracer\.run\.id","value":\{"stringValue":")', rf"\g<1>{k}-", text)))


def _demo_runs(path: Path) -> tuple[int, str]:
    """50 MB of the demo's runs, which carry their content: few runs, long lines."""
    demo = path.parent / "demo-runs"
    fill(demo, realistic=False)
    text = "".join(p.read_text(encoding="utf-8") for p in sorted(demo.rglob("*.jsonl")))
    count = -(-50_000_000 // len(text.encode("utf-8")))
    _copies(text, path, count)
    return count * 19, "0-spend"


def _small_runs(path: Path) -> tuple[int, str]:
    """20,000 small runs (a model call, a tool, a model call), as a busy service writes them: many runs, short lines."""
    from agent_tracer import export
    from agent_tracer.guard import Budget
    from agent_tracer.llm import Turn
    from agent_tracer.sample import agent as sample
    from agent_tracer.sample.runaways import Priced
    from agent_tracer.tracer import Tracer

    one = path.with_suffix(".one")
    tracer = Tracer("desk", export.JsonLinesExporter(one), batch=False)
    with tracer.run("support-agent", budget=Budget(usd=1.00), run_id="small", customer="acme", user="u-1"):
        sample.run_agent("Where is order 4471?", Priced([Turn(tool_calls=[("lookup_order", {"order_id": 4471})]), Turn("Delivered.")]))
    tracer.shutdown()
    _copies(one.read_text(encoding="utf-8"), path, 20_000)
    return 20_000, "19999-small"


@pytest.mark.parametrize("make", [_demo_runs, _small_runs], ids=["50MB-of-demo-runs", "20000-small-runs"])
def test_a_large_file_is_read_without_freezing_the_page(site, browser, tmp_path, make):
    path = tmp_path / "large.jsonl"
    runs, newest = make(path)
    v = Visit(browser, site)
    page = v.page
    page.evaluate("""() => {  // the longest task the page ran (a task over 50 ms is a stretch it could not answer), and the progress line
        window.__long = 0; window.__updates = 0;
        new PerformanceObserver((list) => list.getEntries().forEach((e) => { window.__long = Math.max(window.__long, e.duration); }))
          .observe({ type: "longtask" });
        new MutationObserver(() => { window.__updates++; }).observe(document.querySelector(".try-state"), { childList: true });
    }""")
    assert page.evaluate("PerformanceObserver.supportedEntryTypes.includes('longtask')")
    started = time.monotonic()
    page.set_input_files("#try-files", str(path))
    page.wait_for_selector(".runs tbody tr[data-trace]", timeout=120_000)
    took = time.monotonic() - started
    longest, updates = page.evaluate("[window.__long, window.__updates]")
    print(f"\n{path.stat().st_size / 1e6:.1f} MB, {runs:,} runs: shown in {took:.1f} s; longest task {longest:.0f} ms; {updates} progress updates")
    assert page.locator(".verdict").inner_text().startswith(f"{runs} runs: ")  # every run is counted, drawn or not
    assert updates >= 5  # the progress line moved while the file was read
    assert longest < 1_000 and took < 60
    drawn = min(runs, 1000)  # a page of the newest runs at a time
    assert page.evaluate("document.querySelectorAll('.runs tbody tr[data-trace]').length") == drawn
    if runs > 1000:
        assert page.locator(".runs tr.more").inner_text().startswith(f"Showing the newest 1,000 of the {runs:,} runs that match.")
    page.fill("#q", newest)  # the search covers every run, not only those drawn
    page.wait_for_function("() => document.querySelectorAll('.runs tbody tr[data-trace]').length === 1")
    page.click(f"td.c-run a:text-is('{newest}')")
    page.wait_for_selector(".ledger tbody tr")
    assert v.after_load() == []
    v.check()


def test_the_replay_pages_work_under_their_policy(site, browser):
    for path in ("runs.html", "costs.html"):
        v = Visit(browser, site + path)
        v.page.wait_for_selector(".runs tbody tr")
        if path == "costs.html":
            v.page.click("[data-by='day']")  # read from a JSON file beside the page: allowed, it is this site
            v.page.wait_for_function("() => document.querySelector('.costs th.c-key').textContent === 'day (UTC)'")
        v.check()
    v = Visit(browser, site + "runs.html")
    v.page.click("td.c-run a:text-is('spend')")
    v.page.wait_for_selector(".ledger tbody tr")
    assert v.page.locator(".replay-band").inner_text().startswith("Recorded run, 2026-11-28")
    assert v.page.get_attribute('meta[http-equiv="Content-Security-Policy"]', "content").count("'sha256-") == 3  # data, script, style
    v.check()


def test_the_sample_is_the_recordings_as_kept(site):
    from urllib.request import urlopen

    page = urlopen(site).read().decode("utf-8")
    files = json.loads(re.search(r'id="try-sample" data-files="([^"]+)"', page).group(1).replace("&quot;", '"'))
    assert len(files) == 8 and any(f.endswith(".gz") for f in files)
    made_up = json.loads(re.search(r'id="try-sample-cc" data-files="([^"]+)"', page).group(1).replace("&quot;", '"'))
    assert len(made_up) == 13 and all(urlopen(site + f).read() for f in made_up)  # the Claude Code sample is built with the site
    for f in files:
        body = urlopen(site + f).read()
        kept = ROOT / "replay" / "data" / f.removeprefix("sample/")
        assert body == kept.read_bytes() and (gzip.decompress(body) if f.endswith(".gz") else body)


# ---- Claude Code sessions, read in the page ------------------------------------------------------------------
@pytest.fixture(scope="module")
def sessions(tmp_path_factory) -> Path:
    """Made-up Claude Code transcripts, laid out as ~/.claude/projects holds them."""
    from agent_tracer.coding import sample

    root = tmp_path_factory.mktemp("claude") / "projects"
    sample.write(root)
    return root


def test_the_landing_page_says_where_claude_code_keeps_sessions(site, browser):
    v = Visit(browser, site)
    page = v.page
    assert page.locator("#claude-code").inner_text() == "Open your own Claude Code session"
    paths = page.locator("dl.paths").inner_text()
    assert "~/.claude/projects" in paths and "%USERPROFILE%\\.claude\\projects" in paths and "macOS" in paths and "Windows" in paths
    assert page.locator("#own-tool").text_content() == "Use it with your own AI tool"
    code = page.locator("section:has(#own-tool) pre").all_inner_texts()
    assert code[0].splitlines() == ["/plugin marketplace add gb369rtl/agent-tracer", "/plugin install agent-tracer@agent-tracer"]
    assert "codex mcp add agent-tracer -- uvx --from git+https://github.com/gb369rtl/agent-tracer --with \"mcp>=2.3.0\" agent-tracer-mcp" in code[1]
    assert '"args": ["--from", "git+https://github.com/gb369rtl/agent-tracer", "--with", "mcp>=2.3.0", "agent-tracer-mcp"]' in code[1]
    assert "agent-tracer import claude-code" in code[2] and "agent-tracer import codex" in code[2] and "agent-tracer guard install --usd 20" in code[3]
    assert code[4].splitlines() == ["agent-tracer merge alice/runs bob/runs carol/runs --out team/", "agent-tracer costs team/ --by repo        # or --by user, --by branch"]
    assert "guard install --agent codex" in page.locator("section:has(#own-tool)").inner_text()
    assert page.locator("#codex").inner_text() == "Or your Codex sessions"
    assert "~/.codex/sessions" in page.locator("#codex + p").inner_text() and "never Codex's auth or config files" in page.locator("#codex + p").inner_text()
    v.check()


def test_claude_code_sessions_open_in_the_page_and_nothing_is_requested(site, browser, sessions):
    from agent_tracer.coding import sample

    v = Visit(browser, site)
    page = v.page
    page.set_input_files("#try-files", [str(p) for p in sorted(sessions.rglob("*.jsonl"))])
    shown = rows(page, 13)
    assert shown[0] == sample.SESSION_B and {sample.SESSION_A, sample.SESSION_B, sample.SESSION_C, sample.SESSION_D, sample.SESSION_E, sample.AGENT} <= set(shown)
    assert shown.index(sample.AGENT) == shown.index(sample.SESSION_A) + 1  # the subagent under the session that started it
    assert page.locator(f"tr.child:has(a:text-is('{sample.AGENT}')) td.c-run").inner_text().startswith("↳")
    assert "at API list prices in all" in page.locator(".verdict").inner_text()
    page.click(f"td.c-run a:text-is('{sample.SESSION_A}')")
    page.wait_for_selector(".ledger tbody tr")
    verdict = page.locator(".verdict").inner_text()
    assert verdict.startswith("Claude Code session: 8 model calls for $0.3963 at API list prices; which credential paid")
    assert "Subagents: Explore $0.0033" in verdict
    assert "[secret:anthropic-key]" in page.locator(".drawer").inner_text() and "EXAMPLE0" not in page.content()
    page.click(".verdict .family a")  # to the subagent's own run
    page.wait_for_function("() => document.querySelector('.verdict').textContent.startsWith('Claude Code subagent (Explore)')")
    assert v.after_load() == []  # read, priced and masked in the page: nothing went anywhere
    v.check()


@pytest.fixture(scope="module")
def codex_sessions(tmp_path_factory) -> Path:
    """Made-up Codex rollouts, laid out as ~/.codex/sessions holds them."""
    from agent_tracer.coding import codex_sample

    root = tmp_path_factory.mktemp("codex") / "sessions"
    codex_sample.write(root)
    return root


def test_codex_sessions_open_in_the_page_and_nothing_is_requested(site, browser, codex_sessions):
    from agent_tracer.coding import codex_sample as cs

    v = Visit(browser, site)
    page = v.page
    page.set_input_files("#try-files", [str(p) for p in sorted(codex_sessions.rglob("*.jsonl"))])
    shown = rows(page, 3)
    assert set(shown) == {cs.MAIN, cs.CHILD, cs.PRICED_ELSEWHERE} and shown.index(cs.CHILD) == shown.index(cs.MAIN) + 1  # the subagent under its parent
    page.goto(site + "#try")
    page.wait_for_function("() => document.querySelector('.try-open .what').textContent.includes('Codex')")
    note = page.locator(".try-open").inner_text()
    assert "Read 2 Codex sessions and 1 subagent run: 11 model calls" in note and "Counted once: 2 token_counts repeating figures already counted, 3 requests replayed" in note
    assert "Not in the price table, so unknown: gpt-5.3-codex, gpt-5.4 (priority service tier)" in note and "Masked 2 secrets" in note
    page.click(".try-open .to-runs")
    rows(page, 3)
    page.click(f"td.c-run a:text-is('{cs.MAIN}')")
    page.wait_for_selector(".ledger tbody tr")
    verdict = page.locator(".verdict").inner_text()
    assert verdict.startswith("Codex session: 7 model calls for $0.0799 at API list prices; which credential paid")
    assert "retry storm" in verdict
    assert "[secret:url-password]" in page.locator(".drawer").inner_text() and "EXAMPLE0" not in page.content() and "hunter2" not in page.content()
    assert v.after_load() == []  # read, priced and masked in the page: nothing went anywhere
    v.check()


def test_claude_code_and_codex_sessions_dropped_together_are_both_read(site, browser, sessions, codex_sessions):
    v = Visit(browser, site)
    page = v.page
    page.set_input_files("#try-files", [str(p) for p in sorted(sessions.rglob("*.jsonl")) + sorted(codex_sessions.rglob("*.jsonl"))])
    rows(page, 13 + 3)
    page.goto(site + "#try")
    page.wait_for_function("() => document.querySelector('.try-open .what').textContent.includes('Codex')")
    note = page.locator(".try-open").inner_text()
    assert "Claude Code sessions" in note and "Codex sessions" in note
    assert v.after_load() == []
    v.check()


def test_the_costs_page_adds_imported_sessions_up_by_repo_and_branch(site, browser, sessions, codex_sessions):
    """A team's merged folders, or one person's tools, by repository and by branch (a branch with its repository: `main` is in
    every repo); a group opens the runs index filtered to exactly it."""
    from agent_tracer.coding import sample

    v = Visit(browser, site)
    page = v.page
    page.set_input_files("#try-files", [str(p) for p in sorted(sessions.rglob("*.jsonl"))])
    rows(page, 13)
    page.goto(site + "#try")
    page.wait_for_function("() => document.querySelector('.try-open .what').textContent.includes('Claude Code')")
    page.click(".try-open .to-costs")
    page.wait_for_selector(".costs tbody tr")
    assert [b for b in page.eval_on_selector_all(".by button", "els => els.map((b) => b.textContent)")] == ["by customer", "by user", "by day", "by repo", "by branch"]
    page.click("[data-by='repo']")
    page.wait_for_function("() => document.querySelector('.costs th.c-key').textContent === 'repo'")
    assert page.eval_on_selector_all(".costs td.c-key a", "els => els.map((a) => a.textContent)") == ["shop"]
    page.click("[data-by='branch']")
    page.wait_for_function("() => document.querySelector('.costs th.c-key').textContent === 'branch'")
    keys = page.eval_on_selector_all(".costs td.c-key a", "els => els.map((a) => a.textContent)")
    assert "main (shop)" in keys and "fix/cart-total (shop)" in keys and len(keys) == 4
    page.click(".costs td.c-key a:text-is('fix/cart-total (shop)')")
    assert "q=branch%3Afix%2Fcart-total%20repo%3Ashop" in page.url
    shown = rows(page)
    assert set(shown) == {sample.SESSION_A, sample.AGENT}  # the session and its subagent, nothing else
    assert v.after_load() == []
    v.check()


def test_who_paid_relabels_what_is_open(site, browser, sessions):
    v = Visit(browser, site)
    page = v.page
    page.set_input_files("#try-files", [str(p) for p in sorted(sessions.rglob("*.jsonl"))])
    rows(page, 13)
    page.goto(site + "#try")
    page.wait_for_selector("#try-billing")
    page.select_option("#try-billing", "plan")
    page.wait_for_function("() => document.querySelector('.try-open .what').textContent.includes('plan-billed')")
    assert "Masked 6 secrets" in page.locator(".try-open").inner_text()
    page.click(".try-open .to-runs")
    rows(page, 13)
    assert set(page.eval_on_selector_all("abbr.billing", "els => els.map((e) => e.textContent)")) == {"plan"}
    assert v.after_load() == []
    v.check()


def test_the_sample_sessions_fetch_only_themselves(site, browser):
    v = Visit(browser, site)
    page = v.page
    page.click("#try-sample-cc")
    assert len(rows(page, 13)) == 13 and page.url.endswith("#sample-cc/runs")
    assert page.locator(".live-band .what").inner_text().startswith("The viewer, running in your browser, on made-up Claude Code sessions")
    fetched = [u.split("/agent-tracer/", 1)[1] for u in v.after_load()]
    assert fetched and all(u.startswith("sample/claude-code/projects/") for u in fetched), fetched
    v.check()
