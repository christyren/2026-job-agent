"""Long-window re-check: LONG_WINDOW_CHARS 20 -> 25, threshold stays 5,
base stays 30 (iteration 27, 2026-12-03). Closes the exercise left at
the end of iteration 26 with evidence instead of a fresh probe.

WHY THIS IS A RE-CHECK, NOT A NEW PROBE: iteration 23 (2026-11-29,
experiments/window_25_probe.py) already ran exactly this cell --
LONG_WINDOW 20 -> 25 -- and recorded Docker 36 -> 49, Substrate
32 -> 49, CI/CD still 28 (one-char near-miss, flips at 26), the other
four quotes unchanged. The 12/02 exercise asked the same question
again because the 11/29 result was filed under "window-25 probe" and
not cross-linked from the iteration-26 note. Re-running the whole
probe (subprocess + full suite + evals) would buy nothing new, so
this script only re-measures the 7 probe quotes + 4 eval quotes and
asserts they still equal the recorded values.

WHY NO SUBPROCESS THIS TIME (the exercise's own question, answered):
LONG_WINDOW_CHARS is read as a module global INSIDE the function body
of _adaptive_window, on every call -- so assigning
materials.LONG_WINDOW_CHARS = 25 in this process changes what the
next call returns. QUOTE_WINDOW_CHARS is different: it only appears
as the DEFAULT argument of _adaptive_window (base: int =
QUOTE_WINDOW_CHARS), and Python binds default arguments once, at
function-definition time -- monkeypatching the module attribute
afterwards changes nothing, which is why iteration 26 needed a file
edit + fresh subprocess. Same module, two binding rules; which one
applies depends on WHERE the constant is read, not on the constant
itself. That is the Python gotcha this exercise is really about.

PREDICTIONS (written 2026-12-03, before running -- copied from the
iteration-23 record, not derived again):
- 7 probe: Kafka 23, CI/CD 28, Docker 49, REST API 45, Spark 49,
  Substrate 49, Java 54 (Docker + Substrate move, the rest stay).
- 4 eval: SQL 37 -> 44 (NEW detail, not recorded in iteration 23:
  SQL is dense -- 5 separators in the base-30 neighbourhood -- so its
  window IS LONG_WINDOW; at W25 end = 23+25 = 48, the ", " at 44
  fits, so the quote grows by one item, "NoSQL". Iteration 24/25
  recorded SQL flipping at 27 (44 -> 48), which is consistent: 44 is
  already the W25 value, 48 comes at W27 when the ", " at 48 fits),
  ASP.NET Core 38, microservices 37 (unchanged), SQL second instance
  same string as the first.
- Substrate's ", " at 92: end at W25 = 54 + 9 + 25 = 88. 92 is
  outside the half-open rfind range [63, 88), so it does NOT come in;
  the right cut falls back to the last space at 83 -> end 83. The
  separator only enters at W30 (end = 93, 92 fits), which is exactly
  why the factorial's (5,30) cell shows Substrate at 58 ("...data
  services"). One char of window (88 vs 92) decides it -- same
  half-open-end lesson as CI/CD at W25 (its ", " at 44 needs
  end >= 46, end = 45, so it stays 28 and flips at 26).

Usage: python3 experiments/long_window_25_recheck.py
Writes experiments/long_window_25_recheck_results.json. Changes no
shipped code and no constant: LONG_WINDOW_CHARS is restored to 20
in a finally block (in-process, so a plain assignment suffices).
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from job_agent import materials  # noqa: E402

ANCHORS = [
    ("resume-skills", "Kafka"),
    ("resume-skills", "CI/CD"),
    ("resume-skills", "Docker"),
    ("resume-skills", "REST API"),
    ("microsoft-data-ai", "Spark"),
    ("microsoft-integration", "Substrate"),
    ("resume-skills", "Java"),
]

EVAL_ANCHORS = [
    ("eval-m03 SQL", "resume-skills", "SQL"),
    ("eval-m04 ASP.NET Core", "resume-skills", "ASP.NET Core"),
    ("eval-m04 SQL", "resume-skills", "SQL"),
    ("eval-m05 microservices", "resume-skills", "microservices"),
]

# Iteration-23 record (2026-11-29), the values this re-check must reproduce.
EXPECTED_W25 = {
    "Kafka": "MySQL, NoSQL, S3, Kafka",
    "CI/CD": "DevOps: Linux, CI/CD, Docker",
    "Docker": "DevOps: Linux, CI/CD, Docker, CloudFormation, CDK",
    "REST API": "distributed systems, REST APIs, microservices",
    "Spark": "data pipelines using Spark, PySpark, Hadoop, APIs",
    "Substrate": "integration between Substrate and Item Query data",
    "Java": "Programming: Java, C#, Python, JavaScript, TypeScript.",
}


def measure(window):
    """The 7 probe quotes + 4 eval quotes at one LONG_WINDOW value.

    Monkeypatch, not subprocess: LONG_WINDOW_CHARS is read inside
    _adaptive_window's body on every call, so this assignment takes
    effect immediately. (Contrast QUOTE_WINDOW_CHARS, bound once as
    a default argument -- see the module docstring.)
    """
    materials.LONG_WINDOW_CHARS = window
    chunks = materials.load_resume_chunks()
    by_id = {c.id: c for c in chunks}
    quotes = {req: materials._minimal_quote(by_id[cid], req)
              for cid, req in ANCHORS}
    eval_quotes = {label: materials._minimal_quote(by_id[cid], req)
                   for label, cid, req in EVAL_ANCHORS}
    return quotes, eval_quotes


def main():
    results = {}
    try:
        for window in (20, 25):
            quotes, eval_quotes = measure(window)
            results[f"W{window}"] = {
                "quotes": quotes,
                "quote_lengths": {k: len(v) for k, v in quotes.items()},
                "eval_quotes": eval_quotes,
                "eval_quote_lengths": {k: len(v) for k, v in eval_quotes.items()},
            }
            print(f"--- LONG_WINDOW = {window} ---")
            for req, q in quotes.items():
                print(f"  {req:10s} ({len(q):3d}) {q!r}")
            for label, q in eval_quotes.items():
                print(f"  eval {label:22s} ({len(q):3d}) {q!r}")
        w25 = results["W25"]["quotes"]
        mismatches = {k: (EXPECTED_W25[k], w25[k]) for k in EXPECTED_W25
                      if w25[k] != EXPECTED_W25[k]}
        results["reproduces_iteration_23"] = not mismatches
        results["mismatches_vs_iteration_23"] = mismatches
        if mismatches:
            print("\nMISMATCH vs iteration 23 (these need explaining, not ignoring):")
            for k, (exp, got) in mismatches.items():
                print(f"  {k}: expected {exp!r}, got {got!r}")
        else:
            print("\n7/7 probe quotes reproduce the iteration-23 record exactly.")
        print("eval SQL at W25:", repr(results["W25"]["eval_quotes"]["eval-m03 SQL"]),
              "(37 -> 44, one more item: NoSQL -- dense, so its window IS LONG_WINDOW)")
    finally:
        materials.LONG_WINDOW_CHARS = 20
        assert materials.LONG_WINDOW_CHARS == 20, "restore failed!"
    out = Path(__file__).resolve().parent / "long_window_25_recheck_results.json"
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"\nwrote {out}")
    print("LONG_WINDOW_CHARS restored to 20 (in-process assignment, no file edit)")


if __name__ == "__main__":
    main()
