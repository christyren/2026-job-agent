"""Window-25 probe: LONG_WINDOW_CHARS 20 -> 25, threshold stays 5
(iteration 23, 2026-11-29). Answers the exercise left at the end of
iteration 22: "only change LONG_WINDOW to 25 -- do the 7 quotes move?"

Why 25 is interesting: iteration 22 showed W30 buys Docker 49 and
Substrate 49 but nothing else, while W20 keeps CI/CD at 28 and Docker
at 36. 25 sits between the two measured points, and the separator
positions put a sharp boundary inside that gap: CI/CD's right-hand
", " sits at 44 and needs end >= 46 to count (rfind's end is
half-open -- the 11/28 Substrate lesson), i.e. window >= 26. So 25
should buy the Docker/Substrate gains but NOT the CI/CD gain -- a
one-notch difference with a one-character explanation.

PREDICTIONS (written 2026-11-29, before running; derived by hand from
the separator positions printed by the probe in the 11/29 notes -- see
docs/threshold-sensitivity.md experiment 5 for the working):

Mechanics reminder (_adaptive_window / _kwic_snippet):
- Medium sentences (81-150): dense -> LONG_WINDOW, else base 30.
  Density is measured with the base window (30), so dense flags do not
  change when LONG_WINDOW moves: Kafka 5, CI/CD 5, Docker 6 stay
  dense; REST API 4, Spark 4 stay non-dense.
- Long sentences (>150): dense -> 15, else LONG_WINDOW. Substrate's
  density is measured with base = LONG_WINDOW itself (25 now, was 20)
  but its count is still 0 (first ", " is at 92, far from the anchor),
  so it stays non-dense and its window is LONG_WINDOW = 25.

Quotes at (T5, W25):
- Kafka "MySQL, NoSQL, S3, Kafka" (23): UNCHANGED. Left start 25,
  first sep in [25, 50) is ", " at 30 -> start 32; right end 80,
  rfind in [55, 80) hits ", " at 55 -> end 55. Both cuts pinned,
  same as W20 and W30.
- CI/CD "DevOps: Linux, CI/CD, Docker" (28): UNCHANGED -- the
  near-miss. Right end = 20+25 = 45, but ", " at 44 occupies 44-45
  and rfind needs it entirely inside [20, 45), so it is skipped and
  the cut falls back to ", " at 28. CI/CD flips at window 26, not 25.
- Docker (36 -> 49): "DevOps: Linux, CI/CD, Docker, CloudFormation,
  CDK" -- SAME string as W30 / the 7-probe. Left start = max(0,
  22-25) = 0, so the ": " cut never runs and the "DevOps: " prefix
  survives; right end = 53, ", " at 49 fits (ends 51 <= 53).
- REST API (45) / Spark (49): UNCHANGED -- non-dense, window stays 30.
- Substrate (32 -> 49): "integration between Substrate and Item Query
  data" -- SAME string as W30. Left start = 29, no separator in
  [29, 54), fallback first space at 33 -> start 34; right end = 88,
  ", " at 92 still out of reach, fallback last space at 83 -> end 83.
- Java: UNCHANGED, whole sentence (short, never cut).

So 2 of 7 move (Docker, Substrate), 5 stay. W25 captures both W30
gains that matter while keeping CI/CD at its tight 28 -- the window
knob is NOT monotone in "bigger = longer for everything": each quote
flips at its own window, when its own next separator comes in range.

Tests going red (failing test methods, predicted): 4 -- the SAME four
as (5,30), but the dense-medium one goes red on Docker only (CI/CD
stays green inside it):
- test_window_bands_and_boundaries (_adaptive_window(151)/(345) 20 -> 25)
- test_dense_flag_tightens_one_notch_per_band (104 dense 20 -> 25,
  345 non-dense 20 -> 25)
- test_prose_head_anchor_does_not_tighten (Substrate 32 -> 49)
- test_dense_medium_quotes_tighten_but_stay_verbatim (Docker 36 -> 49)

Eval (predicted): materials recall 70%/85%/100%, gap_accuracy 100%,
grounded 100%; checker 8/8 detected + 8/8 repaired. Quotes never feed
extraction (keywords) or checking (rules), so no cell should move these.

Cost (predicted direction only): strong $/grounded point rises from
(5,20) $0.000606 but stays BELOW the W30 $0.000649, because only two
quotes grow (Docker +13, Substrate +17 chars) while CI/CD does not.
Exact number from the run.

Usage: python3 experiments/window_25_probe.py
Writes experiments/window_25_results.json. Restores LONG_WINDOW_CHARS
to 20 when done; the run itself changes no shipped code.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments"))

from job_agent import materials  # noqa: E402
from factorial_2x2 import run_cell  # noqa: E402

BASE_THRESHOLD = 5
BASE_WINDOW = 20
PROBE_WINDOW = 25


def main():
    try:
        cell = run_cell(BASE_THRESHOLD, PROBE_WINDOW)
        print(f"--- T{BASE_THRESHOLD} x W{PROBE_WINDOW} ---")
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
    out = Path(__file__).resolve().parent / "window_25_results.json"
    out.write_text(json.dumps(
        {f"T{BASE_THRESHOLD}xW{PROBE_WINDOW}": cell},
        indent=2, ensure_ascii=False))
    print(f"\nwrote {out}")
    print(f"constants restored to threshold={BASE_THRESHOLD}, window={BASE_WINDOW}")


if __name__ == "__main__":
    main()
