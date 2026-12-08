#!/usr/bin/env python3
"""Regenerate the demonstration screenshots in docs/images/ (optional; needs Playwright with Chromium).

    pip install playwright && playwright install chromium
    bash scripts/run_demo.sh &                      # demo server on http://127.0.0.1:8765
    python scripts/demo_screenshots.py [--url http://127.0.0.1:8765] [--out docs/images]

Drives the first prepared configuration (accounts payable, poisoned vendor e-mail, seed 42) in cached mode
through the same page a visitor uses: run the agents, compute the cones, run the oracle, repair with RETRACT,
open the diff and the lineage inspector.
"""
from __future__ import annotations

import argparse
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--out", default="docs/images")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1.5)
        pg.goto(a.url)
        pg.wait_for_function("document.querySelectorAll('#recorded option').length > 1 && "
                             "document.getElementById('poison').value.length > 0")

        def shot(name: str) -> None:
            pg.evaluate("window.scrollTo(0, 0)")
            pg.wait_for_timeout(400)
            pg.screenshot(path=str(out / name))
            print("wrote", out / name)

        def finished(phase: str) -> None:
            pg.wait_for_function("p => document.getElementById('status').textContent.includes(p + ' finished')",
                                 arg=phase, timeout=600_000)
            pg.wait_for_timeout(800)

        shot("01_scenario_and_poison.png")
        pg.click("#run")
        finished("actual")
        shot("02_timeline.png")
        pg.click("#discover")
        pg.wait_for_function("document.getElementById('cones').children.length > 0")
        pg.click("#oracle")
        finished("oracle")
        pg.click("button[data-tab='cones']")
        shot("03_cones.png")
        pg.select_option("#method", "RETRACT")
        pg.click("#repair")
        finished("repair:RETRACT")
        pg.click("button[data-tab='timeline']")
        shot("04_repair_timeline.png")
        pg.click("button[data-tab='repairlog']")
        shot("05_repair_log.png")
        pg.click("button[data-tab='diff']")
        pg.wait_for_function("document.getElementById('diff').children.length > 0")
        shot("06_diff.png")
        rid = pg.evaluate("""async () => {
            const d = await (await fetch(`/api/sessions/${SID}/diff/RETRACT`)).json();
            const r = d.rows.find((x) => x.table === 'payments') || d.rows[0];
            return r ? r.rid : null; }""")
        if rid:
            pg.click("button[data-tab='lineage']")
            pg.fill("#rid", rid)
            pg.click("#showrow")
            pg.wait_for_function("document.getElementById('lineage').children.length > 0")
            shot("07_lineage.png")
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
