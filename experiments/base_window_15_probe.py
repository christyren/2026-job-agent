"""Base-window probe: QUOTE_WINDOW_CHARS 30 -> 15, threshold stays 5,
LONG_WINDOW_CHARS stays 20 (iteration 26, 2026-12-02). Answers the
exercise left at the end of iteration 25: what happens to the 7 probe
quotes + 4 eval quotes when the BASE window shrinks?

WHY THIS PROBE NEEDS A DIFFERENT SHAPE (the day's first lesson):
QUOTE_WINDOW_CHARS is not read where it matters -- it is only the
DEFAULT argument of _adaptive_window (materials.py:396,
`base: int = QUOTE_WINDOW_CHARS`). Python binds default arguments
once, at function-definition time. Monkeypatching
`materials.QUOTE_WINDOW_CHARS = 15` in a running process changes
nothing: every call that relies on the default still sees 30. (This
is exactly why LONG_WINDOW_CHARS *was* sweepable by monkeypatch: it
is read as a module global inside the function body, on every call.)
So this probe temporarily edits the constant IN THE FILE to 15, runs
the cell in a fresh subprocess (so the default binds to 15), and
restores the file to 30 in a finally block. `git diff` must be empty
afterwards except for this script and its results file.

WHAT THE KNOB DOES (two effects from one number -- read the code
before the predictions below):
1. Density is MEASURED with the base window: _kwic_snippet calls
   _adaptive_window(len(sentence)) with no base argument, so for a
   medium sentence (81-150 chars) the neighbourhood is [pos-30,
   pos+anchor+30] today and [pos-15, pos+anchor+15] at base 15.
   Fewer separators fit in the smaller window, so anchors can fall
   out of "dense" (>= 5 separators) without any sentence changing.
2. The non-dense medium window IS the base: _adaptive_window returns
   `base` for a medium non-dense sentence, so that window itself
   shrinks 30 -> 15. (Dense medium stays LONG_WINDOW 20; long
   sentences measure density with LONG_WINDOW 20 and keep window 20
   or 15 -- base never touches them; short sentences return their own
   length -- base never touches them either.)

Separator counts in the +/-window neighbourhood (measured 2026-12-02
from the real sentences, threshold 5):
  Kafka 5->4, CI/CD 6->4, Docker 6->3, REST API 5->2, Spark 4->2,
  Substrate 1->0, Java 5->4, SQL 5->3, ASP.NET Core 5->4,
  microservices 5->4. At base 15 NO anchor in the probe is dense
  any more -- the dense branch goes completely dead for this corpus.

PREDICTIONS (written 2026-12-02, before running; derived by hand
from the separator positions in the three real sentences):

Sentence A "Backend and cloud: distributed systems, REST APIs,
microservices, Spring Boot, ASP.NET Core, AWS, Azure." (len 104).
Separators: ": " 17, ", " 38, 49, 64, 77, 91, 96.
  - REST API at 40-48, non-dense, W15: start0=25, first sep in
    [25,40) is 38 -> start=40; end0=63, last sep in [48,63) is 49
    -> end=49; snippet "REST APIs" (9 chars) < anchor+4 (12) ->
    STUB FALLBACK: whole sentence (104). Was 45.
  - microservices at 51-64, non-dense, W15: start0=36, first sep
    in [36,51) is 38 -> start=40; end0=79, last sep in [64,79) is
    77 -> end=77 -> "REST APIs, microservices, Spring Boot" (37).
    UNCHANGED -- the same cuts the dense W20 window made.
  - ASP.NET Core at 79-91, non-dense, W15: start0=64, first sep in
    [64,79) is 64 -> start=66; end0=len -> no right cut ->
    "Spring Boot, ASP.NET Core, AWS, Azure." (38). UNCHANGED.
Sentence B "Data and messaging: SQL Server, MySQL, NoSQL, S3, Kafka,
Azure Service Bus and Event Hubs, SQS and SNS." (len 103).
Separators: ": " 18, ", " 30, 37, 44, 48, 55, 89.
  - SQL at 20-23, non-dense, W15: start0=5, first sep in [5,20)
    is 18 -> start=20; end0=38, last sep in [23,38) is 30 ->
    end=30 -> "SQL Server" (10). Was 37.
  - Kafka at 50-55, non-dense, W15: start0=35, first sep in
    [35,50) is 37 -> start=39; end0=70, last sep in [55,70) is 55
    -> end=55 -> "S3, Kafka" (9). Was 23. (9 is NOT < anchor+4=9,
    so no stub fallback -- exactly on the edge.)
Sentence C "DevOps: Linux, CI/CD, Docker, CloudFormation, CDK,
monitoring, metrics, alerting." (len 82). Separators: ": " 6,
", " 13, 20, 28, 44, 49, 61, 70.
  - CI/CD at 15-20, non-dense, W15: start0=0, no left cut;
    end0=35, last sep in [20,35) is 28 -> end=28 ->
    "DevOps: Linux, CI/CD, Docker" (28). UNCHANGED -- dense->20
    and non-dense->15 land on the same two separators.
  - Docker at 22-28, non-dense, W15: start0=7, first sep in
    [7,22) is 13 -> start=15; end0=43, last sep in [28,43) is 28
    -> end=28 -> "CI/CD, Docker" (13). Was 36.
Spark sentence (len 134, medium, non-dense at both bases: 4->2).
  - Spark at 73-78, W15: start0=58, no sep in [58,73) -> first
    space at 66 -> start=67 ("using..."); end0=93, last sep in
    [78,93) is 87 -> end=87 -> "using Spark, PySpark" (20).
    Was 49.
Substrate (len 345, long): density measured with LONG 20, window
LONG 20 -- base never touches it -> "between Substrate and Item
Query" (32), UNCHANGED. Java (short, 54): whole sentence,
UNCHANGED.

So, per quote (base 30 -> base 15):
- 7 probe: Kafka 23->9, CI/CD 28->28, Docker 36->13,
  REST API 45->104 (whole sentence), Spark 49->20,
  Substrate 32->32, Java 54->54.
- 4 eval: SQL 37->10 (both instances), ASP.NET Core 38->38,
  microservices 37->37.
- Eval (predicted): materials recall 70%/85%/100%,
  gap_accuracy 100%, grounded 100%; checker 8/8 detected + 8/8
  repaired. Quotes never feed extraction or checking.
- Cost (predicted): strong $/point DOWN from W30's $0.000649 --
  the cost set's quotes shrink 149 -> 95 chars (SQL 37->10 twice,
  ASP.NET 38, microservices 37). Exact number from the run; note
  the biggest visible change (REST API 45->104) is probe-only and
  invisible to the cost metric -- probe scope != metric scope again.
- Tests going red (predicted, 7 methods -- all pins of base-30
  values; the suite is run inside the base-15 subprocess):
  - test_kafka_quote_is_a_snippet_not_the_whole_sentence
    (pins "MySQL, NoSQL, S3, Kafka")
  - test_rest_api_snippet_cuts_at_a_separator_not_mid_phrase
    (pins the 45-char quote)
  - test_spark_quote_comes_from_the_data_ai_chunk
    (pins the 49-char quote)
  - test_medium_sentence_quotes_only_dense_ones_move
    (pins Kafka / REST API / Spark)
  - test_window_bands_and_boundaries
    (_adaptive_window(81)/(150) pin 30)
  - test_dense_flag_tightens_one_notch_per_band
    (_adaptive_window(104, dense=False) pins 30)
  - test_dense_medium_quotes_tighten_but_stay_verbatim
    (pins Docker 36; CI/CD pin should still pass)
  Predicted GREEN and worth noting: test_prose_head_anchor_does_not_
  tighten (Substrate, long band, untouched by base),
  test_sql_anchors_on_sql_server_not_inside_mysql ("SQL Server"
  still in the quote), test_neighborhood_separator_counts
  (passes explicit window args, never reads the constant),
  test_generated_points_quote_one_sentence_not_the_whole_chunk
  (whole sentence is still < whole chunk; Kafka still in quote).

Usage: python3 experiments/base_window_15_probe.py
Writes experiments/base_window_15_results.json. Restores
QUOTE_WINDOW_CHARS to 30 in the file when done.

CORRECTION (after the run, 2026-12-02 -- the predictions above are
kept verbatim as the pre-run record; these two lines were wrong):
- Kafka: predicted 9 chars "S3, Kafka", actual 16 "NoSQL, S3, Kafka".
  Hand-derivation slip, not a code surprise: the left cut lands at
  start=39, and position 39 in sentence B is "NoSQL", not "S3" --
  I read the string one item short. The cut rule itself behaved
  exactly as predicted (first sep in [35,50) is 37 -> start=39;
  last sep in [55,70) is 55 -> end=55). Score: 10/11 quotes exact.
- Red tests: predicted 7 methods, actual 8 -- the 8th is
  test_checker.TestMinimalQuote.test_minimal_quote_is_the_sentence_
  that_names_it, which pins the SAME 45-char REST API quote in
  test_checker.py. I only counted the materials.py pins; the same
  value can be pinned in two files. Score: 7/8 red tests predicted.
  Everything else landed exactly as predicted, including the two
  "unchanged" surprises (CI/CD 28, microservices 37, ASP.NET 38)
  and the stub fallback (REST API -> whole sentence 104).
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MATERIALS = ROOT / "job_agent" / "materials.py"
BASE = 30
PROBE_BASE = 15
THRESHOLD = 5
LONG_WINDOW = 20

EVAL_ANCHORS = [
    ("eval-m03 SQL", "resume-skills", "SQL"),
    ("eval-m04 ASP.NET Core", "resume-skills", "ASP.NET Core"),
    ("eval-m04 SQL", "resume-skills", "SQL"),
    ("eval-m05 microservices", "resume-skills", "microservices"),
]

# Runs inside a FRESH interpreter (so _adaptive_window's default
# base binds to the edited constant). Prints one JSON cell.
# NOTE: no .format() here -- the inner code is full of braces, so
# the __ROOT__ placeholder is replaced with plain .replace().
INNER = r"""
import json, sys
sys.path.insert(0, r"__ROOT__")
sys.path.insert(0, r"__ROOT__/experiments")
from job_agent import materials
from factorial_2x2 import run_cell
assert materials.QUOTE_WINDOW_CHARS == 15, materials.QUOTE_WINDOW_CHARS
cell = run_cell(5, 20)
chunks = materials.load_resume_chunks()
by_id = {c.id: c for c in chunks}
eval_quotes = {label: materials._minimal_quote(by_id[cid], req)
               for label, cid, req in [
                   ("eval-m03 SQL", "resume-skills", "SQL"),
                   ("eval-m04 ASP.NET Core", "resume-skills", "ASP.NET Core"),
                   ("eval-m04 SQL", "resume-skills", "SQL"),
                   ("eval-m05 microservices", "resume-skills", "microservices"),
               ]}
cell["eval_quotes"] = eval_quotes
cell["eval_quote_lengths"] = {k: len(v) for k, v in eval_quotes.items()}
cell["base_window"] = materials.QUOTE_WINDOW_CHARS
print(json.dumps(cell, ensure_ascii=False))
""".replace("__ROOT__", str(ROOT))


def main():
    original = MATERIALS.read_text()
    assert "QUOTE_WINDOW_CHARS = 30" in original, "constant line not found"
    results = {}
    try:
        MATERIALS.write_text(original.replace(
            "QUOTE_WINDOW_CHARS = 30", "QUOTE_WINDOW_CHARS = 15", 1))
        proc = subprocess.run(
            [sys.executable, "-c", INNER],
            cwd=ROOT, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            print(proc.stdout)
            print(proc.stderr, file=sys.stderr)
            raise SystemExit(f"inner probe failed (exit {proc.returncode})")
        cell = json.loads(proc.stdout.strip().splitlines()[-1])
        results["T5xBASE15"] = cell
        print("--- T5 x BASE15 ---")
        for label, q in cell["eval_quotes"].items():
            print(f"  {label:22s} ({len(q):3d}) {q!r}")
        print("  probe quotes:")
        for req, q in cell["quotes"].items():
            print(f"    {req:12s} ({len(q):3d}) {q!r}")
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
        MATERIALS.write_text(original)
        assert MATERIALS.read_text() == original, "restore failed!"
    out = Path(__file__).resolve().parent / "base_window_15_results.json"
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"\nwrote {out}")
    print("materials.py restored to QUOTE_WINDOW_CHARS = 30")


if __name__ == "__main__":
    main()
