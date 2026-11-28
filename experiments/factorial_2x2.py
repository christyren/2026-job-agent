"""2x2 factorial experiment: threshold x window (iteration 22, 2026-11-28).

Factor A: DENSE_NEIGHBORHOOD_SEPARATORS (threshold) = 5 vs 6
Factor B: LONG_WINDOW_CHARS (window) = 20 vs 30

Why these two: iterations 19-21 swept the threshold one notch at a time
(OFAT) and found an interaction the sweep could not measure -- Kafka's
quote does not move when the threshold moves, because the cut rule pins
it. A factorial runs all four combinations, so a threshold effect that
only appears at one window (or vanishes at the other) shows up as a
difference between cells instead of a guess.

PREDICTIONS (written 2026-11-28, before running; derived by hand from
the separator positions in the five real sentences, not by running the
code -- see docs/threshold-sensitivity.md experiment 4 for the working):

Quotes, per cell (T x W):
- Kafka "MySQL, NoSQL, S3, Kafka": IDENTICAL in all 4 cells. Double
  pinned: the right cut is the ", " immediately after Kafka (55), and
  the left cut finds the same ", " at 30 in both windows -- at window
  30 start=20, the ": " at 18 is still outside the search range.
- CI/CD: (5,20) "DevOps: Linux, CI/CD, Docker" (28) | (6,20) grows to
  "DevOps: Linux, CI/CD, Docker, CloudFormation" (45) | (5,30) SAME as
  (6,20) (45) | (6,30) same (45). At W30 the dense window IS the base
  window, so dropping out of "dense" changes nothing.
- Docker: (5,20) "Linux, CI/CD, Docker, CloudFormation" (36) | (6,20)
  same | (5,30) "DevOps: Linux, CI/CD, Docker, CloudFormation, CDK"
  (49, the same string the 7-probe produced) | (6,30) same (49).
- REST API "distributed systems, REST APIs, microservices" (45) and
  Spark "data pipelines using Spark, PySpark, Hadoop, APIs" (49):
  identical in all 4 cells (4 separators < both thresholds, so the
  window is 30 in every cell).
- Substrate: (5,20)/(6,20) "between Substrate and Item Query" (32) |
  (5,30)/(6,30) "integration between Substrate and Item Query data
  services" (58) -- the only long sentence, non-dense at both
  thresholds, so its window is LONG_WINDOW itself: 20 -> 30.
- Java: whole sentence, all 4 cells (short sentence, never cut).

Headline interaction to check: (5,30) == (6,30) on EVERY quote. When
LONG_WINDOW equals the base window (30), the threshold knob goes
completely dead for medium sentences, and the only long sentence is
non-dense at both thresholds -- so the threshold has no effect at all
in the W30 column. OFAT could never show this: it only ever moved the
threshold at W20.

Tests going red (failing test methods, predicted):
- (5,20): 0. (6,20): 1 (test_dense_medium_quotes_tighten_but_stay_verbatim).
- (5,30): 4 -- the dense-medium test + test_prose_head_anchor_does_not_tighten
  (Substrate) + test_window_bands_and_boundaries (_adaptive_window(151)/(345)
  become 30) + test_dense_flag_tightens_one_notch_per_band (104 dense and
  345 non-dense become 30).
- (6,30): same 4 as (5,30).

Eval (all cells): materials recall 70%/85%/100%, gap_accuracy 100%,
grounded 100%; checker 8/8 detected + 8/8 repaired. Quotes never feed
extraction (keywords) or checking (rules), so no cell should move these.

Cost: strong $/grounded point (5,20) 0.000606 (measured, iter 19),
(6,20) 0.000638 (measured, iter 20), (5,30) = (6,30) > 0.000638
(direction predicted; exact number from the run). Checked-pipeline
total cost rises in the same order.

Usage: python3 experiments/factorial_2x2.py
Writes experiments/factorial_2x2_results.json. Restores both constants
to (5, 20) when done; the run itself changes no shipped code.
"""

import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from job_agent import evaluate, materials  # noqa: E402

BASE_THRESHOLD = 5
BASE_WINDOW = 20

ANCHORS = [
    ("resume-skills", "Kafka"),
    ("resume-skills", "CI/CD"),
    ("resume-skills", "Docker"),
    ("resume-skills", "REST API"),
    ("microsoft-data-ai", "Spark"),
    ("microsoft-integration", "Substrate"),
    ("resume-skills", "Java"),
]


def run_tests_once():
    """Run the full unit suite in-process and return (ran, failures, errors, ids)."""
    loader = unittest.TestLoader()
    suite = loader.discover(str(ROOT / "tests"))  # same as `python3 -m unittest discover -s tests`
    stream = io.StringIO()
    runner = unittest.TextTestRunner(stream=stream, verbosity=0)
    result = runner.run(suite)
    failed_ids = sorted({t.id() for t, _ in result.failures + result.errors})
    return result.testsRun, len(result.failures), len(result.errors), failed_ids


def run_cell(threshold, window):
    materials.DENSE_NEIGHBORHOOD_SEPARATORS = threshold
    materials.LONG_WINDOW_CHARS = window
    chunks = materials.load_resume_chunks()
    by_id = {c.id: c for c in chunks}
    quotes = {}
    for chunk_id, req in ANCHORS:
        quotes[req] = materials._minimal_quote(by_id[chunk_id], req)
    mat = evaluate.run_materials_eval()
    chk = evaluate.run_checker_eval()
    ran, nfail, nerr, failed_ids = run_tests_once()
    return {
        "threshold": threshold,
        "window": window,
        "quotes": quotes,
        "quote_lengths": {k: len(v) for k, v in quotes.items()},
        "materials_recall": {t: mat["tiers"][t]["requirement_recall"]
                             for t in ("cheap", "mid", "strong")},
        "materials_gap_accuracy": {t: mat["tiers"][t]["gap_accuracy"]
                                   for t in ("cheap", "mid", "strong")},
        "materials_grounded_rate": {t: mat["tiers"][t]["grounded_rate"]
                                    for t in ("cheap", "mid", "strong")},
        "strong_cost_per_point": mat["tiers"]["strong"]["cost_per_grounded_point_usd"],
        "cascade_cost_per_point": evaluate.run_materials_cascade_eval()["cost_per_grounded_point_usd"],
        "checker": {"detected": chk["adversarial"]["detected"],
                    "repaired": chk["adversarial"]["repaired"],
                    "checked_pipeline_cost_usd": chk["checked_pipeline"]["total_cost_usd"]},
        "tests_run": ran,
        "tests_failed": nfail,
        "tests_errored": nerr,
        "failed_test_ids": failed_ids,
    }


def main():
    results = {}
    try:
        for threshold, window in ((5, 20), (6, 20), (5, 30), (6, 30)):
            cell = run_cell(threshold, window)
            results[f"T{threshold}xW{window}"] = cell
            print(f"--- T{threshold} x W{window} ---")
            for req, q in cell["quotes"].items():
                print(f"  {req:10s} ({len(q):3d}) {q!r}")
            print(f"  recall cheap/mid/strong: "
                  f"{cell['materials_recall']['cheap']}/"
                  f"{cell['materials_recall']['mid']}/"
                  f"{cell['materials_recall']['strong']}")
            print(f"  checker: {cell['checker']}")
            print(f"  strong $/point: {cell['strong_cost_per_point']}  "
                  f"cascade $/point: {cell['cascade_cost_per_point']}")
            print(f"  tests: {cell['tests_run']} run, "
                  f"{cell['tests_failed']} failed, {cell['tests_errored']} errors")
            for fid in cell["failed_test_ids"]:
                print(f"    RED: {fid}")
    finally:
        materials.DENSE_NEIGHBORHOOD_SEPARATORS = BASE_THRESHOLD
        materials.LONG_WINDOW_CHARS = BASE_WINDOW
    out = Path(__file__).resolve().parent / "factorial_2x2_results.json"
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"\nwrote {out}")
    print(f"constants restored to threshold={BASE_THRESHOLD}, window={BASE_WINDOW}")


if __name__ == "__main__":
    main()
