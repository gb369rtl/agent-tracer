"""The replay: the static site built from the committed recordings, its links, its labels, and the demo recorded again."""

from __future__ import annotations

import gzip
import html
import json
import re
import shutil
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest
import yaml

from agent_tracer import cli, replay, ui
from agent_tracer.demo import fill
from agent_tracer.runfiles import Folder
from agent_tracer.runview import STATUSES, summaries

ROOT = Path(__file__).parents[1]
DATA = ROOT / "replay" / "data"
OPUS_RUN, HAIKU_RUN = "29bb391d04894740", "ad11c33a2c074206"  # the two real runs of 2026-11-27 (RESULTS.md section 4)


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("site") / "_site"
    replay.build(DATA, out)
    return out


def embedded(page: str, name: str) -> dict:
    return json.loads(page.split(f"window.{name} = ")[1].split("; window.STATUSES")[0].replace("<\\/", "</"))


def pages(site: Path) -> list[Path]:
    return sorted(site.rglob("*.html"))


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.found += [v for k, v in attrs if k in ("href", "src") and v]


def test_the_site_builds_from_the_committed_recordings(site):
    index = embedded((site / "runs.html").read_text(encoding="utf-8"), "INDEX")
    assert index["total"] == 21 and index["stand_in"] == 19
    assert index["counts"] == {"completed": 16, "stopped": 4, "error": 1, "running": 0, "unfinished": 0}
    for r in index["runs"]:
        assert (site / "run" / f"{r['trace_id']}.html").is_file(), r["run_id"]
    assert len(list((site / "run").glob("*.html"))) == 21
    for by in ("customer", "user", "day"):
        for status in ("all", *STATUSES):
            assert (site / "data" / "costs" / f"{by}-{status}.json").is_file()
    assert (site / "index.html").is_file() and (site / "costs.html").is_file()
    kept = sum(p.stat().st_size for p in DATA.rglob("*") if p.is_file())
    assert kept < 1_000_000  # the recordings stay small: about 130 KB, the demo's run files gzipped


def test_real_runs_come_first_and_are_marked_as_real(site):
    index = embedded((site / "runs.html").read_text(encoding="utf-8"), "INDEX")
    runs = index["runs"]
    assert [r["run_id"] for r in runs[:2]] == [HAIKU_RUN, OPUS_RUN] and not any(r["stand_in"] for r in runs[:2])
    assert all(r["stand_in"] for r in runs[2:])
    real = {r["run_id"]: r for r in runs[:2]}
    assert real[OPUS_RUN]["cost"] == 0.009602 and real[OPUS_RUN]["models"] == ["claude-opus-5-5"]
    assert real[HAIKU_RUN]["cost"] == 0.00031096 and real[HAIKU_RUN]["models"] == ["claude-haiku-5-5"]
    page = (site / "runs.html").read_text(encoding="utf-8")
    config = json.loads(page.split("window.REPLAY = ")[1].split(";</script>")[0])
    assert config["groups"]["real"] == "Real models · Claude Opus 5.5 and Claude Haiku 5.5 · recorded 2026-11-27"
    assert config["real_words"] == "ran on real models (Claude Opus 5.5 and Claude Haiku 5.5) on 2026-11-27"
    opus = (site / "run" / f"{real[OPUS_RUN]['trace_id']}.html").read_text(encoding="utf-8")
    band = opus.split('class="replay-band"')[1].split("</p>")[0]
    assert "Recorded run, 2026-11-27, Claude Opus 5.5, replayed: not live." in band and "stand-in" not in band
    assert '"replay": {"real_title"' in opus and '"stand_in": false' in opus
    landing = (site / "index.html").read_text(encoding="utf-8")
    assert landing.index(OPUS_RUN) < landing.index(HAIKU_RUN) < landing.index(">loop<")
    assert "Its $0.009602 matched an independent calculation" in landing and "Its $0.000311 matched" in landing


def test_every_stand_in_run_says_so(site):
    index = embedded((site / "runs.html").read_text(encoding="utf-8"), "INDEX")
    for r in index["runs"][2:]:
        band = (site / "run" / f"{r['trace_id']}.html").read_text(encoding="utf-8").split('class="replay-band"')[1].split("</p>")[0]
        assert "stand-in model priced as" in band and "replayed: not live." in band, r["run_id"]
        assert ("the demo dates it" in band) == (r["day"] != "2026-11-28"), r["run_id"]
    spend = next(r for r in index["runs"] if r["run_id"] == "spend")
    page = (site / "run" / f"{spend['trace_id']}.html").read_text(encoding="utf-8")
    assert "Recorded run, 2026-11-28, stand-in model priced as Claude Opus 5.5 and Claude Haiku 5.5, replayed: not live." in page
    assert "tg import-otel runs/demo.jsonl" in page  # its file, named as `agent-tracer demo` writes it


def test_every_page_carries_the_label_band(site):
    for page in pages(site):
        text = page.read_text(encoding="utf-8")
        assert 'href="https://github.com/gb369rtl/agent-tracer#quick-start">Run it yourself</a>' in text, page
        if page == site / "index.html":  # the landing page is the viewer itself, live: labelled live, never as a replay
            assert 'class="replay-band"' not in text and text.count('class="live-band"') == 1, page
            assert "running in your browser" in text.split('class="live-band"')[1].split("</p>")[0]
            continue
        assert text.count('class="replay-band"') == 1 and "replayed: not live" in text and "live-band" not in text, page


def test_every_internal_link_and_asset_resolves(site):
    checked = 0
    for page in pages(site):
        parser = Links()
        parser.feed(page.read_text(encoding="utf-8"))
        for link in parser.found:
            url = urlparse(link)
            if url.scheme in ("http", "https", "mailto", "data") or link.startswith("#"):
                continue
            target = (page.parent / unquote(url.path)).resolve()
            if url.path in ("", "./") or url.path.endswith("/"):
                target = target / "index.html"
            assert target.is_file() and target.is_relative_to(site.resolve()), f"{page.relative_to(site)}: {link}"
            if url.fragment and target.suffix == ".html":  # a link into a section of a page: the section is there
                assert f'id="{url.fragment}"' in target.read_text(encoding="utf-8"), f"{page.relative_to(site)}: {link}"
            checked += 1
    for css in site.rglob("*.css"):
        for ref in re.findall(r"url\(\s*[\"']?([^\"')]+)", css.read_text(encoding="utf-8")):
            if not ref.startswith(("data:", "http")):
                assert (css.parent / ref).is_file(), f"{css.relative_to(site)}: {ref}"
                checked += 1
    assert checked > 100
    # links the scripts make: each run's page (runs.js), the index filtered by a group (costs.js), each grouping's JSON (costs.js)
    js = (site / "static" / "runs.js").read_text(encoding="utf-8") + (site / "static" / "costs.js").read_text(encoding="utf-8")
    assert '`run/${trace}${R ? ".html" : ""}`' in js and "(R ? R.runs : \"./\")" in js and '`${R.costs}${by}-${status || "all"}.json`' in js
    replay_config = json.loads((site / "costs.html").read_text(encoding="utf-8").split("window.REPLAY = ")[1].split(";</script>")[0])
    assert (site / replay_config["runs"]).is_file() and (site / replay_config["costs"]).is_dir()


def test_no_page_reaches_outside_the_site_for_what_it_needs(site):
    for path in [*pages(site), *site.rglob("*.css"), *site.rglob("*.js")]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"""(href|src)\s*=\s*["']/""", text), path  # the site is served under /agent-tracer/, so / is wrong
        assert not re.search(r"""url\(\s*["']?/""", text) and not re.search(r"""fetch\(\s*["'`]/""", text), path
        assert "fonts.googleapis" not in text and "fonts.gstatic" not in text, path
        for tag in re.findall(r"<(?:script|link|img)\b[^>]*>", text):
            assert not re.search(r"""(src|href)\s*=\s*["']https?:""", tag), f"{path}: {tag}"  # no asset from elsewhere


def test_the_costs_page_reads_each_grouping_from_a_static_file(site):
    page = (site / "costs.html").read_text(encoding="utf-8")
    first = embedded(page, "COSTS")
    assert first == json.loads((site / "data" / "costs" / "customer-all.json").read_text(encoding="utf-8"))
    by_customer = {g["key"]: g for g in first["groups"]}
    assert list(by_customer) == ["northwind", "acme", "bluebell", ""]  # the two real runs name no customer
    assert by_customer[""]["runs"] == 2 and by_customer[""]["stand_in"] == 0 and by_customer[""]["cost"] == round(0.009602 + 0.00031096, 8)
    assert [(r["scope"], r["key"], r["limit_usd"]) for r in first["limits"]] == [("customer", "bluebell", 0.2), ("all", "*", None)]
    days = json.loads((site / "data" / "costs" / "day-all.json").read_text(encoding="utf-8"))
    assert [g["key"] for g in days["groups"]] == ["2026-11-28", "2026-11-27", "2026-11-26"]
    stopped = json.loads((site / "data" / "costs" / "user-stopped.json").read_text(encoding="utf-8"))
    assert stopped["shown"] == 4 and stopped["status"] == "stopped" and stopped["stand_in"] == 4


def test_the_replay_data_has_the_viewers_shape(site, tmp_path):
    fill(tmp_path, realistic=False)
    viewer = ui.Viewer(tmp_path, interval=0)
    assert set(embedded((site / "runs.html").read_text(encoding="utf-8"), "INDEX")) == set(viewer.index())
    assert set(json.loads((site / "data" / "costs" / "day-error.json").read_text(encoding="utf-8"))) == set(viewer.costs("day", "error"))


def test_the_landing_page_shows_the_readme_block_the_tests_run(site):
    from test_readme import snippet

    assert replay.SNIPPET == snippet()
    landing = (site / "index.html").read_text(encoding="utf-8")
    assert "with at.run(&quot;support-agent&quot;, budget=at.Budget(usd=2.00)):" in landing
    # Try it live first, then how to use it, a recorded run and how to run it yourself
    order = ['id="try"', 'id="use"', 'id="replays"', 'id="yourself"', 'id="problem"', 'id="measured"']
    assert [landing.index(x) for x in order] == sorted(landing.index(x) for x in order)
    assert html.escape(replay.INSTALL) in landing and "at.SharedBudget(" in landing
    assert "git clone https://github.com/gb369rtl/agent-tracer &amp;&amp; cd agent-tracer &amp;&amp; docker compose up --build" in landing
    assert 'href="https://github.com/gb369rtl/agent-tracer#the-problem"' in landing


def test_a_stand_in_run_among_the_real_ones_stops_the_build(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(DATA, data)
    stand_in = gzip.decompress((DATA / "demo" / "demo-error.jsonl.gz").read_bytes())
    (data / "real" / "slipped-in.jsonl").write_bytes(stand_in)
    with pytest.raises(ValueError, match="holds stand-in runs: overloaded"):
        replay.build(data, tmp_path / "out")


def test_a_build_replaces_its_own_output_and_leaves_other_folders_alone(site, tmp_path):
    out = tmp_path / "out"
    replay.build(DATA, out)
    (out / "stale.html").write_text("old", encoding="utf-8")
    replay.build(DATA, out)
    assert not (out / "stale.html").exists() and (out / "index.html").exists()
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "notes.txt").write_text("keep", encoding="utf-8")
    assert cli.main(["replay", "--data", str(DATA), "--out", str(mine)]) == 1
    assert (mine / "notes.txt").read_text(encoding="utf-8") == "keep"


def _runs(folder: Path) -> list[tuple]:
    f = Folder(folder)
    f.refresh()
    return [(r.run_id, r.status, r.stop, r.cost, r.model_calls, r.input_tokens, r.output_tokens, r.start_ns, r.last_ns, r.customer, r.user)
            for r in summaries(f, now_ns=0)]


def test_the_demo_is_recorded_the_same_every_time_and_as_committed(tmp_path):
    import opentelemetry.sdk.trace as otel_trace

    from agent_tracer.sample import agent as sample

    tools = dict(sample.IMPL)
    first, second = tmp_path / "a", tmp_path / "b"
    assert cli.main(["replay", "--record-demo", "--data", str(first)]) == 0
    replay.record_demo(second / "demo")
    files = sorted(p.relative_to(first) for p in first.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(second) for p in second.rglob("*") if p.is_file()) and len(files) == 7
    for rel in files:
        assert (first / rel).read_bytes() == (second / rel).read_bytes(), rel
    # the committed recordings are what the recorder makes (compared run by run, so a newer SDK version string does not matter)
    unpacked = [replay._unpack(d / "demo", tmp_path / f"unpacked-{i}") for i, d in enumerate((first, DATA))]
    assert _runs(unpacked[0]) == _runs(unpacked[1]) and len(_runs(unpacked[1])) == 19
    assert json.loads((first / "demo" / "budgets.json").read_text()) == json.loads((DATA / "demo" / "budgets.json").read_text())
    # and everything it changed to do so is put back
    assert otel_trace.time_ns is time.time_ns and sample.IMPL == tools


def test_the_recordings_hold_no_keys_or_personal_data():
    for path in DATA.rglob("*"):
        if not path.is_file():
            continue
        text = (gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()).decode("utf-8")
        assert not re.search(r"sk-[A-Za-z0-9_-]{8,}|AKIA[0-9A-Z]{12}|Bearer\s+[A-Za-z0-9._-]{8,}|api[_-]?key", text, re.I), path
        assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text), path  # the demo's one address was masked when it was recorded


def test_the_pages_workflow_builds_and_deploys_the_site():
    flow = yaml.safe_load((ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8"))
    on = flow.get("on", flow.get(True))  # YAML 1.1 reads a bare `on` as true
    assert on["push"]["branches"] == ["main"] and "workflow_dispatch" in on
    assert flow["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"} and flow["concurrency"]["group"] == "pages"
    steps = [s.get("uses", s.get("run", "")) for job in flow["jobs"].values() for s in job["steps"]]
    for needed in ("actions/configure-pages@v6", "actions/upload-pages-artifact@v5", "actions/deploy-pages@v5"):
        assert needed in steps
    assert any("agent-tracer replay --out _site" in s for s in steps)
