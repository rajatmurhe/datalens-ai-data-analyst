"""Evaluation harness: runs the question set against the bundled sample data and scores answers.

Usage (from backend/):
    python -m evals.run_eval              # offline planner (deterministic, free)
    python -m evals.run_eval --llm        # Claude agent (needs ANTHROPIC_API_KEY; costs tokens)
    python -m evals.run_eval --json out.json

Each case checks:
  * expect_answer   — every entry must match the answer (an entry may list alternatives "a|b")
  * expect_artifacts — artifact types the turn must produce (sql, chart, anomalies, forecast)
  * expect_sql      — substrings any executed SQL must contain (case-insensitive)
  * expect_chart_type — at least one chart of one of these types
Ground truth comes from the anomalies injected in scripts/generate_samples.py.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from app.agent.runner import run_turn
from app.config import Settings, get_settings
from app.core.ingest import ingest_csv
from app.core.session import Session
from app.logging_setup import configure_logging

CASES = Path(__file__).with_name("cases.json")


_SPACES = str.maketrans({"\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u2011": "-", "\u2013": "-"})


def _matches(alternatives: str, text: str) -> bool:
    text = text.translate(_SPACES).lower()
    return any(alt.lower() in text for alt in alternatives.split("|"))


def run_case(session: Session, case: dict, settings: Settings) -> dict:
    start = time.perf_counter()
    events = list(run_turn(session, case["question"], settings))
    elapsed = time.perf_counter() - start
    done = events[-1].data if events and events[-1].type == "done" else {}
    answer = done.get("answer", "")
    types = {e.type for e in events}
    sqls = " ".join(e.data.get("sql", "") for e in events if e.type in ("sql", "chart"))
    charts = [e.data.get("type") for e in events if e.type == "chart"]

    failures = []
    if settings.llm_enabled and done.get("mode") != "llm":
        failures.append("answered by the offline fallback (LLM unavailable or rate-limited)")
    for alt in case.get("expect_answer", []):
        if not _matches(alt, answer):
            failures.append(f"answer missing {alt!r}")
    for t in case.get("expect_artifacts", []):
        if t not in types:
            failures.append(f"no {t} artifact")
    for frag in case.get("expect_sql", []):
        if frag.lower() not in sqls.lower():
            failures.append(f"sql missing {frag!r}")
    if case.get("expect_chart_type") and not set(charts) & set(case["expect_chart_type"]):
        failures.append(f"chart type {charts} not in {case['expect_chart_type']}")
    # Hallucination check for the LLM: offline answers compute extra figures in code.
    grounded = _numbers_grounded(answer, events) if done.get("mode") == "llm" else None
    return {
        "id": case["id"], "passed": not failures, "failures": failures,
        "seconds": round(elapsed, 2), "mode": done.get("mode"),
        "tokens": (done.get("usage") or {}).get("output_tokens", 0),
        "grounded_numbers_pct": grounded,
        "answer": answer[:1500],
    }


def _numbers_grounded(answer: str, events) -> float | None:
    """Share of large numbers in the answer that appear in some tool output (hallucination check)."""
    nums = {n.replace(",", "") for n in re.findall(r"\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b|\b\d{4,}(?:\.\d+)?\b", answer)}
    nums = {n for n in nums if not re.fullmatch(r"(19|20)\d\d", n)}  # skip years
    if not nums:
        return None
    blob = json.dumps([e.data for e in events if e.type not in ("token", "done", "thinking")], default=str)
    blob = blob.replace(",", "")
    hit = 0
    for n in nums:
        whole = n.split(".")[0]
        # allow rounding: the integer part (or its leading digits) appears in a tool result
        if whole in blob or whole[:-1] in blob:
            hit += 1
    return round(100 * hit / len(nums), 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="use the Claude agent instead of offline")
    ap.add_argument("--json", type=Path, help="write results to this file")
    ap.add_argument("--only", help="comma-separated case ids to run (saves tokens)")
    args = ap.parse_args()

    base = get_settings()
    settings = base.model_copy(update={"offline_mode": not args.llm, "log_level": "WARNING"})
    if args.llm and not settings.llm_enabled:
        print("--llm needs ANTHROPIC_API_KEY", file=sys.stderr)
        return 2

    configure_logging("WARNING", as_json=True)  # surface provider errors with their details
    session = Session(settings)
    for path in sorted(settings.samples_dir.glob("*.csv")):
        ingest_csv(session, path.name, path.read_bytes())

    cases = json.loads(CASES.read_text())
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    results = []
    for case in cases:
        if case.get("llm_only") and not args.llm:
            continue
        r = run_case(session, case, settings)
        results.append(r)
        mark = "PASS" if r["passed"] else "FAIL"
        extra = "" if r["passed"] else "  ← " + "; ".join(r["failures"])
        print(f"{mark}  {r['id']:<26} {r['seconds']:>5.1f}s  grounded={r['grounded_numbers_pct']}{extra}")

    passed = sum(r["passed"] for r in results)
    grounded = [r["grounded_numbers_pct"] for r in results if r["grounded_numbers_pct"] is not None]
    print(f"\n{passed}/{len(results)} passed · mode={'llm' if args.llm else 'offline'} · "
          f"mean latency {sum(r['seconds'] for r in results) / len(results):.1f}s"
          + (f"numbers grounded in tool output {sum(grounded) / len(grounded):.0f}%" if grounded else ""))
    if args.json:
        args.json.write_text(json.dumps(results, indent=2))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
