"""Capture README screenshots and a short demo video of a running DataLens instance.

Requires: pip install playwright (uses the locally installed Google Chrome) and ffmpeg.
Usage:    python scripts/capture.py [--url http://localhost:8000] [--video]
Outputs:  docs/screenshots/*.png, docs/demo.mp4
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "docs" / "screenshots"
VIEW = {"width": 1440, "height": 900}


def wait_answer(page: Page, n: int, timeout: int = 120_000) -> None:
    """Wait until the n-th answer card has finished streaming (follow-up chips appear)."""
    page.wait_for_function(
        f"document.querySelectorAll('.answer-card').length >= {n} && "
        f"!document.querySelector('.typing') && "
        f"document.querySelectorAll('.answer-card')[{n - 1}].querySelector('.followups, .error-box')",
        timeout=timeout,
    )
    page.wait_for_timeout(900)  # let chart animations settle


def ask(page: Page, q: str, n: int, type_delay: int = 0) -> None:
    box = page.get_by_label("Question")
    box.click()
    box.type(q, delay=type_delay) if type_delay else box.fill(q)
    box.press("Enter")
    wait_answer(page, n)


def start(page: Page, url: str, theme: str = "light") -> None:
    page.goto(url)
    page.evaluate(f"localStorage.clear(); localStorage.setItem('datalens-theme', '{theme}')")
    page.goto(url)
    page.get_by_role("button", name="Try it with sample sales data").click()
    page.wait_for_selector(".table-item")


def scroll_card(page: Page, n: int, selector: str | None = None) -> None:
    card = page.locator(".answer-card").nth(n - 1)
    (card.locator(selector).first if selector else card).scroll_into_view_if_needed()
    page.wait_for_timeout(400)


def screenshots(url: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        ctx = browser.new_context(viewport=VIEW, device_scale_factor=2)
        page = ctx.new_page()

        page.goto(url)
        page.evaluate("localStorage.clear(); localStorage.setItem('datalens-theme', 'light')")
        page.goto(url)
        page.wait_for_selector(".empty h1")
        page.screenshot(path=SHOTS / "01-home.png")

        start(page, url)
        ask(page, "Which region generated the highest revenue?", 1)
        page.locator(".conversation").evaluate("el => el.scrollTop = 0")
        page.wait_for_timeout(300)
        page.screenshot(path=SHOTS / "02-answer-chart.png")

        ask(page, "Generate SQL for this analysis.", 2)
        scroll_card(page, 2, ".code-panel")
        page.screenshot(path=SHOTS / "03-sql-pandas.png")

        ask(page, "Detect anomalies in the dataset.", 3)
        card = page.locator(".answer-card").nth(2)
        card.locator(".trace-toggle").click()
        card.scroll_into_view_if_needed()
        page.locator(".conversation").evaluate(
            "(el) => { const c = document.querySelectorAll('.answer-card')[2]; el.scrollTop = c.offsetTop - 70; }")
        page.wait_for_timeout(400)
        page.screenshot(path=SHOTS / "04-anomalies.png")
        scroll_card(page, 3, ".anomaly-card")
        page.screenshot(path=SHOTS / "05-anomaly-cards.png")

        ask(page, "Show monthly revenue by region", 4)
        scroll_card(page, 4, ".chart-card")
        page.screenshot(path=SHOTS / "06-trend-by-region.png")

        page.get_by_role("tab", name="Dashboard").click()
        page.wait_for_selector(".kpi")
        page.wait_for_timeout(1200)
        page.screenshot(path=SHOTS / "07-dashboard.png")

        dark = browser.new_context(viewport=VIEW, device_scale_factor=2)
        dp = dark.new_page()
        start(dp, url, theme="dark")
        ask(dp, "Forecast revenue for the next 3 months", 1)
        scroll_card(dp, 1, ".chart-card")
        dp.screenshot(path=SHOTS / "08-forecast-dark.png")
        ask(dp, "Which products are underperforming?", 2)
        dp.locator(".conversation").evaluate(
            "(el) => { const c = document.querySelectorAll('.answer-card')[1]; el.scrollTop = c.offsetTop - 70; }")
        dp.wait_for_timeout(500)
        dp.screenshot(path=SHOTS / "09-underperforming-dark.png")
        browser.close()
    print(f"screenshots -> {SHOTS}")


def video(url: str) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="datalens_video_"))
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        ctx = browser.new_context(viewport=VIEW, record_video_dir=str(tmp), record_video_size=VIEW)
        page = ctx.new_page()
        page.goto(url)
        page.evaluate("localStorage.clear(); localStorage.setItem('datalens-theme', 'light')")
        page.goto(url)
        page.wait_for_timeout(900)
        page.get_by_role("button", name="Try it with sample sales data").click()
        page.wait_for_selector(".table-item")
        page.wait_for_timeout(700)
        ask(page, "Which region generated the highest revenue?", 1, type_delay=35)
        page.wait_for_timeout(2000)
        ask(page, "Detect anomalies in the dataset.", 2, type_delay=35)
        page.locator(".answer-card").nth(1).locator(".trace-toggle").click()
        page.wait_for_timeout(1500)
        for _ in range(6):
            page.mouse.wheel(0, 420)
            page.wait_for_timeout(450)
        page.wait_for_timeout(800)
        ask(page, "Forecast revenue for the next 3 months", 3, type_delay=30)
        scroll_card(page, 3, ".chart-card")
        page.wait_for_timeout(3200)
        page.get_by_role("tab", name="Dashboard").click()
        page.wait_for_timeout(3500)
        ctx.close()
        browser.close()
    webm = next(tmp.glob("*.webm"))
    out = ROOT / "docs" / "demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(webm), "-t", "30",
                    "-vf", "scale=1440:-2,fps=30", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-crf", "23", "-movflags", "+faststart", str(out)], check=True)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"video -> {out}")


BANNER_JS = """(on) => {
  let b = document.getElementById('demo-banner');
  if (!on) { if (b) b.remove(); return; }
  if (!b) { b = document.createElement('div'); b.id = 'demo-banner'; document.body.appendChild(b); }
  b.textContent = '⏩  Sped up while the AI agent queries the data';
  b.style.cssText = 'position:fixed;top:14px;left:50%;transform:translateX(-50%);z-index:99;' +
    'background:#191919;color:#fff;padding:7px 14px;border-radius:999px;font:600 13px system-ui;' +
    'box-shadow:0 4px 14px rgba(0,0,0,.25)';
}"""


def video_llm(url: str, max_seconds: float = 29.0) -> None:
    """Record a live LLM session in real time, then speed up only the waiting stretches
    (marked on screen) so the demo fits in 30 s without faking any answer."""
    import time

    tmp = Path(tempfile.mkdtemp(prefix="datalens_video_"))
    marks: list[tuple[float, float]] = []  # (start, end) of waiting segments, seconds from t0
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        ctx = browser.new_context(viewport=VIEW, record_video_dir=str(tmp), record_video_size=VIEW)
        page = ctx.new_page()
        t0 = time.monotonic()
        page.goto(url)
        page.evaluate("localStorage.clear(); localStorage.setItem('datalens-theme', 'light')")
        page.goto(url)
        page.wait_for_timeout(800)
        page.get_by_role("button", name="Try it with sample sales data").click()
        page.wait_for_selector(".table-item")
        page.wait_for_timeout(600)

        def timed_ask(q: str, n: int) -> None:
            box = page.get_by_label("Question")
            box.click()
            box.type(q, delay=30)
            box.press("Enter")
            page.wait_for_timeout(1500)  # show the reasoning trace starting, at normal speed
            start = time.monotonic() - t0
            page.evaluate(BANNER_JS, True)
            wait_answer(page, n, timeout=240_000)
            page.evaluate(BANNER_JS, False)
            marks.append((start, time.monotonic() - t0))

        timed_ask("Which region generated the highest revenue?", 1)
        card = page.locator(".answer-card").nth(0)
        target = card.locator(".chart-card") if card.locator(".chart-card").count() else card
        target.first.scroll_into_view_if_needed()
        page.wait_for_timeout(2500)
        timed_ask("Detect anomalies in the dataset.", 2)
        page.locator(".answer-card").nth(1).locator(".trace-toggle").click()
        page.wait_for_timeout(1200)
        for _ in range(5):
            page.mouse.wheel(0, 420)
            page.wait_for_timeout(450)
        page.wait_for_timeout(800)
        page.get_by_role("tab", name="Dashboard").click()
        page.wait_for_timeout(3000)
        total = time.monotonic() - t0
        ctx.close()
        browser.close()

    webm = next(tmp.glob("*.webm"))
    fast_total = sum(e - s for s, e in marks)
    normal_total = total - fast_total
    factor = max(6.0, fast_total / max(1.0, max_seconds - normal_total))
    # Build segments: normal / fast alternating, then concat.
    cuts, t = [], 0.0
    for s_, e_ in marks:
        cuts.append((t, s_, 1.0))
        cuts.append((s_, e_, factor))
        t = e_
    cuts.append((t, total + 1, 1.0))
    parts, labels = [], []
    for i, (a, b, f) in enumerate(cuts):
        parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=(PTS-STARTPTS)/{f:.3f}[v{i}]")
        labels.append(f"[v{i}]")
    graph = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(cuts)}:v=1:a=0,fps=30,scale=1440:-2[out]"
    out = ROOT / "docs" / "demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(webm), "-filter_complex", graph,
                    "-map", "[out]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23",
                    "-movflags", "+faststart", str(out)], check=True)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"video -> {out}  (real {total:.0f}s, waits sped up {factor:.1f}x)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--video", action="store_true")
    ap.add_argument("--no-shots", action="store_true")
    ap.add_argument("--llm-video", action="store_true", help="record against a live LLM backend")
    a = ap.parse_args()
    if not a.no_shots:
        screenshots(a.url)
    if a.video:
        video(a.url)
    if a.llm_video:
        video_llm(a.url)
