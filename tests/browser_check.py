"""Optional Playwright checks. Run separately from the dependency-free test suite."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def cli(*args):
    return subprocess.check_output(
        [sys.executable, "-m", "context_replay_lab", *args], cwd=ROOT, timeout=20
    )


def exercise(page):
    assert page.get_by_role("heading", name="Replay comparison").is_visible()
    assert page.locator("#filters").is_visible()
    for width in (1440, 1040, 800, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth") <= width, width
    metric = page.get_by_role("combobox", name="Metric")
    outcome = page.get_by_role("combobox", name="Outcome")
    query = page.get_by_role("searchbox", name="Probe or evidence ID")
    results = page.locator(".cell.match:visible")
    outcome.select_option("regression")
    assert results.count() == 8
    for key, count in (("history", 5), ("retrieval", 2), ("available", 1), ("answer", 0)):
        metric.select_option(key)
        assert results.count() == count, key
    assert page.locator("#empty").is_visible()
    outcome.select_option("unknown")
    assert results.count() == 12
    outcome.select_option("fail")
    assert results.count() == 0
    metric.select_option("retrieval")
    outcome.select_option("blocked")
    query.fill("M14")
    assert page.locator(".name:visible").all_inner_texts() == ["citation"]
    page.locator("summary:visible").press("Enter")
    details = page.locator(".diagnostics:visible").inner_text()
    assert "Missing m13" in details and "Blocked m14" in details
    assert page.evaluate("document.documentElement.scrollWidth") <= 320
    outcome.select_option("missing")
    assert results.count() == 0  # History is missing m13, retrieval blocked m14.
    query.fill('<svg onload="alert(1)">')
    assert page.locator("#empty").is_visible() and page.locator("svg").count() == 0
    page.get_by_role("button", name="Reset").click()
    assert page.locator(".probe:visible").count() == 12
    page.get_by_role("button", name="Expand visible").click()
    assert page.locator("details[open]").count() == 12
    page.get_by_role("button", name="Collapse visible").click()
    assert page.locator("details[open]").count() == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", choices=["msedge", "chrome"])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
        folder = Path(temp)
        before, after = folder / "a.json", folder / "b.json"
        before.write_bytes(cli("run", "--format", "json", "--window", "100", "--top-k", "1"))
        after.write_bytes(cli("run", "--format", "json", "--window", "2", "--top-k", "2"))
        report = folder / "index.html"
        report.write_bytes(cli("view", before, after))
        browser = pw.chromium.launch(channel=args.channel, headless=True)
        failures = []
        for enabled in (True, False):
            page = browser.new_page(offline=True, java_script_enabled=enabled)
            page.set_default_timeout(5000)
            page.on("pageerror", lambda e: failures.append(str(e)))
            page.on("console", lambda m: failures.append(m.text) if m.type == "error" else None)
            page.on("request", lambda r: failures.append(r.url) if r.url != report.as_uri() else None)
            page.goto(report.as_uri())
            if enabled:
                exercise(page)
            else:
                assert not page.locator("#filters").is_visible()
                page.locator("summary").first.press("Space")
                assert page.locator(".diagnostics").first.is_visible()
            page.close()
        browser.close()
        assert not failures, failures
        print("Offline browser checks passed with and without JavaScript.")


if __name__ == "__main__":
    main()
