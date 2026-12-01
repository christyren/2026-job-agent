"""Window 27-30 probe: LONG_WINDOW_CHARS 27 -> 28 -> 29 -> 30,
threshold stays 5 (iteration 25, 2026-12-01). Answers the exercise
left at the end of iteration 24: the 4 eval quotes outside the
7-quote probe (SQL in eval-m03, ASP.NET Core + SQL in eval-m04,
microservices in eval-m05) flip somewhere in 27-30 -- which cell
each, and does the cost land back on the W30 $0.000649?

Responsibility (AutoFA-style, written before probing): this is an
eval-coverage failure, not a code failure -- the 7-quote probe's scope
did not cover the 17 points the cost metric reads (probe scope !=
metric scope). The probe design owns the miss; the window code does
not. AutoFA's lesson applied here: classify the failure first, then
fix the harness (widen the probe), not the system under test.

Why these 4 points: retrieve() returns the FIRST chunk whose keywords
cover the requirement, and resume-skills is first in the file, so all
four points quote from the resume-skills chunk -- SQL from its "Data
and messaging" sentence, ASP.NET Core and microservices from its
"Backend and cloud" sentence. Both sentences are medium band
(104 / 103 chars) and dense (5 separators in the base-30
neighbourhood), so their window IS LONG_WINDOW_CHARS, same band as
Kafka / CI/CD / Docker. The 7-probe quotes are already known to be
identical at (5,26) and (5,30), so nothing in that set moves in
27-30; only these 3 distinct strings (4 point instances -- SQL
appears twice, eval-m03 and eval-m04, same string) can move the cost.

PREDICTIONS (written 2026-12-01, before running; derived by hand
from the separator positions below):

Sentence A "Backend and cloud: distributed systems, REST APIs,
microservices, Spring Boot, ASP.NET Core, AWS, Azure." (len 104).
Separators: ": " 17, ", " 38, 49, 64, 77, 91, 96.
  - microservices at 51-64. Left: start0 = 51-W, first sep in
    [start0, 51) is 38 for every W in 20-30 (start0 >= 21, so the
    ": " at 17 never enters) -> start stays 40. Right: rfind in
    [64, 64+W): at W<=28 end0 <= 92, the ", " at 91 (occupies 91-92)
    does not fit the half-open end, so the cut stays 77 -> 37 chars
    ("REST APIs, microservices, Spring Boot"). At W=29 end0 = 93,
    91 fits -> end = 91 -> 51 chars. FLIP AT 29.
  - ASP.NET Core at 79-91. Right: end0 = min(104, 91+W) = 104 = len
    for all W>=13, so no right cut ever; end stays 104. Left:
    start0 = 79-W; first sep in [start0, 79) is 64 until start0
    drops to 49, i.e. W=30, when the ", " at 49 enters and start
    jumps 66 -> 51. FLIP AT 30: 38 chars ("Spring Boot, ASP.NET
    Core, AWS, Azure.") -> 53 chars ("microservices, Spring Boot,
    ASP.NET Core, AWS, Azure.").
Sentence B "Data and messaging: SQL Server, MySQL, NoSQL, S3, Kafka,
Azure Service Bus and Event Hubs, SQS and SNS." (len 103).
Separators: ": " 18, ", " 30, 37, 44, 48, 55, 89.
  - SQL at 20-23. Left: start0 = max(0, 20-W) = 0 for all W>=20,
    so start stays 0. Right: rfind in [23, 23+W): at W<=22 the last
    sep that fits is 37 -> 37 chars ("Data and messaging: SQL
    Server, MySQL"). At W=23 end0 = 46, the ", " at 44 (44-45)
    fits -> end = 44 -> 44 chars. FIRST FLIP AT 23 -- already
    behind us at W26, so the 11/30 note ("flip points in 27-30")
    was half wrong: SQL had flipped once before W26. At W=27
    end0 = 50, the ", " at 48 (48-49) fits -> end = 48 -> 48 chars
    ("...NoSQL, S3"). SECOND FLIP AT 27. W28-30: next sep 55 needs
    end0 > 56, i.e. W >= 34, out of range -> stays 48.

So, per cell (threshold 5):
- W27: SQL 44 -> 48 (both eval-m03 and eval-m04 instances); ASP.NET
  Core 38, microservices 37 unchanged. Cost steps up from W26's
  $0.000632 (two points grow by 4 chars each).
- W28: NOTHING flips -- the empty cell. Quotes and cost should be
  identical to W27, character for character. (A probe cell with no
  change is still a result: it pins the flip points to single cells.)
- W29: microservices 37 -> 51; SQL 48, ASP.NET Core 38. Cost steps
  up again.
- W30: ASP.NET Core 38 -> 53; all four points now at their long
  form. Cost should EQUAL the measured W30 values exactly: strong
  $0.000649 per grounded point, checked-pipeline total $0.012213.
  If it lands there, the probe scope finally matches the cost scope
  and the 11/30 miss is fully explained: W26 $0.000632 + SQL's
  second flip + microservices' flip + ASP.NET Core's flip = W30
  $0.000649.

Tests going red (predicted): the SAME 4 methods as W25/W26 -- the
pinned W20 values for the 7-probe quotes still fail at every W in
27-30, and no test pins SQL / ASP.NET Core / microservices quotes:
- test_window_bands_and_boundaries
- test_dense_flag_tightens_one_notch_per_band
- test_prose_head_anchor_does_not_tighten
- test_dense_medium_quotes_tighten_but_stay_verbatim

Eval (predicted): materials recall 70%/85%/100%, gap_accuracy 100%,
grounded 100%; checker 8/8 detected + 8/8 repaired, in every cell.
Quotes never feed extraction or checking.

Usage: python3 experiments/window_27_30_probe.py
Writes experiments/window_27_30_results.json. Restores
LONG_WINDOW_CHARS to 20 when done; the run itself changes no
shipped code.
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
PROBE_WINDOWS = (27, 28, 29, 30)

# The 4 eval points outside the 7-quote probe. SQL appears twice
# (eval-m03 and eval-m04) but is one distinct string; all three
# distinct strings come from the resume-skills chunk.
EVAL_ANCHORS = [
    ("eval-m03 SQL", "resume-skills", "SQL"),
    ("eval-m04 ASP.NET Core", "resume-skills", "ASP.NET Core"),
    ("eval-m04 SQL", "resume-skills", "SQL"),
    ("eval-m05 microservices", "resume-skills", "microservices"),
]


def main():
    results = {}
    try:
        for window in PROBE_WINDOWS:
            cell = run_cell(BASE_THRESHOLD, window)
            chunks = materials.load_resume_chunks()
            by_id = {c.id: c for c in chunks}
            eval_quotes = {
                label: materials._minimal_quote(by_id[chunk_id], req)
                for label, chunk_id, req in EVAL_ANCHORS
            }
            cell["eval_quotes"] = eval_quotes
            cell["eval_quote_lengths"] = {k: len(v)
                                          for k, v in eval_quotes.items()}
            results[f"T{BASE_THRESHOLD}xW{window}"] = cell
            print(f"--- T{BASE_THRESHOLD} x W{window} ---")
            for label, q in eval_quotes.items():
                print(f"  {label:22s} ({len(q):3d}) {q!r}")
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
    out = Path(__file__).resolve().parent / "window_27_30_results.json"
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"\nwrote {out}")
    print(f"constants restored to threshold={BASE_THRESHOLD}, window={BASE_WINDOW}")


if __name__ == "__main__":
    main()
