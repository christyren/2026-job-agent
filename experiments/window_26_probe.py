"""Window-26 probe: LONG_WINDOW_CHARS 20 -> 26, threshold stays 5
(iteration 24, 2026-11-30). Answers the exercise left at the end of
iteration 23: "only change the window to 26 -- do the 7 quotes move?"

Why 26 is interesting: iteration 23 showed W25 buys the Docker /
Substrate gains but NOT the CI/CD gain -- CI/CD's right-hand ", " at
44 needs end >= 46 (rfind's end is half-open), and W25 gives end =
20+25 = 45, one char short. W26 gives end = 46, exactly enough. So
26 is the predicted flip point: the first window where CI/CD moves,
and the first window where all three flippable quotes have flipped.
If the prediction holds, the (5,26) quote set is identical to the
(5,30) set -- the window knob saturates at 26 for these 7 quotes,
and every window from 26 to 30 buys nothing more.

PREDICTIONS (written 2026-11-30, before running; derived by hand from
the separator positions -- see docs/threshold-sensitivity.md
experiment 6 for the working):

Mechanics reminder (_adaptive_window / _kwic_snippet):
- Medium sentences (81-150): dense -> LONG_WINDOW, else base 30.
  Density is measured with the base window (30), so dense flags do not
  change when LONG_WINDOW moves: Kafka 5, CI/CD 5, Docker 6 stay
  dense; REST API 4, Spark 4 stay non-dense.
- Long sentences (>150): dense -> 15, else LONG_WINDOW. Substrate's
  density is measured with base = LONG_WINDOW itself (26 now, was 25)
  but its count is still 0 (first ", " is at 92, far from the anchor),
  so it stays non-dense and its window is LONG_WINDOW = 26.

Quotes at (T5, W26):
- Kafka "MySQL, NoSQL, S3, Kafka" (23): UNCHANGED. Both cuts pinned
  by adjacent separators, same as W20 / W25 / W30.
- CI/CD (28 -> 44): "DevOps: Linux, CI/CD, Docker, CloudFormation" --
  SAME string as W30 / the T6xW20 cell. THE FLIP. Anchor "CI/CD" at
  15, anchor_end 20. Left start = max(0, 15-26) = 0. Right end =
  min(49, 20+26) = 46. rfind(", ", 20, 46) now finds ", " at 44: it
  occupies 44-45, entirely inside the half-open [20, 46), so the cut
  lands at 44 and end = 44. One char of window buys 16 chars of quote.
- Docker (49): UNCHANGED from W25 -- whole sentence. Anchor
  "Docker" at 22, start = max(0, 22-26) = 0, end = min(49, 28+26) =
  49 = len(sentence), so start == 0 and end == len -> return as-is.
- REST API (45) / Spark (49): UNCHANGED -- non-dense, window stays 30.
- Substrate (49): UNCHANGED from W25 -- same string as W30.
  "integration between Substrate and Item Query data". Anchor
  "Substrate" at 54, anchor_end 63. Left start = max(0, 54-26) = 28
  (was 29 at W25); no separator in [28, 54) -- the first ", " is at
  92 -- so the fallback first space at 33 still gives start = 34.
  Right end = min(345, 63+26) = 89 (was 88); ", " at 92 is STILL out
  of reach, and the fallback last space in [63, 89) is still 83, so
  end = 83. The extra char on each side buys nothing: both cuts are
  pinned by fallback spaces, not by separators.
- Java: UNCHANGED, whole sentence (short, never cut).

So 1 of 7 moves (CI/CD only), 6 stay. And the (5,26) set equals the
(5,30) set quote for quote: Docker 21, Substrate 21, CI/CD 26 -- the
three flip points are now all behind us, so W26..W30 are one plateau.
The window knob is saturated for this quote set at 26.

Tests going red (failing test methods, predicted): 4 -- the SAME four
as W25, but the dense-medium one now goes red on TWO rows (Docker AND
CI/CD) instead of one:
- test_window_bands_and_boundaries (_adaptive_window(151)/(345) 20 -> 26)
- test_dense_flag_tightens_one_notch_per_band (104 dense 20 -> 26,
  345 non-dense 20 -> 26)
- test_prose_head_anchor_does_not_tighten (Substrate 32 -> 49)
- test_dense_medium_quotes_tighten_but_stay_verbatim (Docker 36 -> 49,
  CI/CD 28 -> 44)

Eval (predicted): materials recall 70%/85%/100%, gap_accuracy 100%,
grounded 100%; checker 8/8 detected + 8/8 repaired. Quotes never feed
extraction (keywords) or checking (rules), so no cell should move these.

Cost (predicted): strong $/grounded point should EQUAL the W30
$0.000649 exactly -- same quote set, same token counts -- and the
checked-pipeline total should equal the W30 $0.012213. If it lands
there, the cost curve has the same plateau as the quotes.

Usage: python3 experiments/window_26_probe.py
Writes experiments/window_26_results.json. Restores LONG_WINDOW_CHARS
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
PROBE_WINDOW = 26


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
    out = Path(__file__).resolve().parent / "window_26_results.json"
    out.write_text(json.dumps(
        {f"T{BASE_THRESHOLD}xW{PROBE_WINDOW}": cell},
        indent=2, ensure_ascii=False))
    print(f"\nwrote {out}")
    print(f"constants restored to threshold={BASE_THRESHOLD}, window={BASE_WINDOW}")


if __name__ == "__main__":
    main()
