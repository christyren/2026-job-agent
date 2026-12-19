"""Iteration 38: threshold calibration on labelled repost pairs.

Iteration 37 built the warn band so near-misses leave labelled
samples. This module is the other half: take labelled pairs
(data/eval_cache_pairs.json -- one base JD, 12 reposts), measure
each pair's similarity, whether the guards pass, and whether serving
the cached verdict would have been correct (same verdict AND
confidence as a fresh score). Then sweep the accept threshold and
report, per threshold: served / wrong / false-hit rate.

Concepts:

* False-hit rate, not hit rate. A hit rate says how often the cache
  fires; it says nothing about whether it fired correctly. The
  number that decides a threshold is: of the answers served from
  cache, how many were wrong?
* Shadow mode. Calibration never serves anything: every pair is
  scored fresh (the "real" answer) and compared against what the
  cache WOULD have served. That is exactly what the warn ledger
  does in production -- pay for the fresh score, record whether the
  candidate agreed.
* A threshold cannot fix a missing guard. In this pair set the two
  wrong pairs (title-only changes, cosine 0.953) are MORE similar
  than every correct pair, so raising the threshold serves a higher
  share of wrong answers. Before iteration 38's title guard, the
  sweep at 0.95 was 2 served / 2 wrong; at 0.85 it was 7 served /
  2 wrong. When the wrong pairs sit above the right pairs, the fix
  is a guard (a decisive fact the comparison must check), not a
  stricter dial.
* Small samples do not license loosening. The warn band here holds
  2 pairs and both candidates agreed -- but 0 wrong in 2 samples
  still allows a true false-hit rate up to ~78% at 95% confidence
  (rule of three). "No observed error" is not "safe"; the
  recommendation keeps 0.90 until the ledger holds enough samples
  (MIN_SAMPLES_TO_LOOSEN) with zero disagreements.

Iteration 39 (2026-12-15): recommend_from_ledger() applies the same
rule to the REAL accumulated warn samples (data/warn_ledger.jsonl,
now persisted across restarts), filtered to one scorer version and
the current warn band -- samples are only evidence under the
conditions stamped on them. The labelled pairs above stay the
regression set; the ledger is the production evidence. main() prints
both, so "how close are we to 30 clean samples" is one command.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from job_agent.cache import DEFAULT_SCORER_VERSION
from job_agent.scoring import heuristic_scorer, score_job
from job_agent.warn_ledger import (
    DEFAULT_WARN_LEDGER_PATH,
    disagreement_kind,
    format_ledger_summary,
    ledger_summary,
    load_warn_events,
)
from job_agent.semantic_cache import (
    DEFAULT_SEMANTIC_THRESHOLD,
    DEFAULT_WARN_THRESHOLD,
    canonical_job_text,
    cosine_similarity,
    decisive_flags,
    nontext_snapshot,
    tf_vector,
)

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "eval_cache_pairs.json"
SWEEP_THRESHOLDS = (0.80, 0.85, 0.88, 0.90, 0.92, 0.95)
# Loosening the accept threshold needs this many warn-ledger samples
# with zero candidate disagreements. 30 clean samples still allow a
# ~10% true false-hit rate at 95% confidence (rule of three: 3/n) --
# that is the honest price of the evidence, stated up front.
MIN_SAMPLES_TO_LOOSEN = 30


def load_pairs(path: Path = DATA_PATH) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def run_calibration(data: dict | None = None) -> list[dict]:
    """One row per pair: similarity, guards, candidate vs fresh."""
    data = load_pairs() if data is None else data
    base, prefs = data["base"], data["prefs"]
    candidate = score_job(base, prefs, scorer=heuristic_scorer)
    base_flags = decisive_flags(base)
    base_nont = nontext_snapshot(base, prefs)
    rows = []
    for pair in data["pairs"]:
        job = dict(base)
        job.update({k: v for k, v in pair.items() if k not in ("id", "note")})
        fresh = score_job(job, prefs, scorer=heuristic_scorer)
        sim = cosine_similarity(tf_vector(canonical_job_text(base)),
                                tf_vector(canonical_job_text(job)))
        guards_pass = (decisive_flags(job) == base_flags
                       and nontext_snapshot(job, prefs) == base_nont
                       and job.get("company") == base.get("company"))
        rows.append({
            "id": pair["id"], "note": pair.get("note", ""),
            "similarity": round(sim, 3), "guards_pass": guards_pass,
            "candidate_verdict": candidate.verdict,
            "candidate_confidence": candidate.confidence,
            "fresh_verdict": fresh.verdict,
            "fresh_confidence": fresh.confidence,
            "candidate_correct": (candidate.verdict == fresh.verdict
                                  and candidate.confidence == fresh.confidence),
            "disagreement_kind": disagreement_kind(
                candidate.verdict, candidate.confidence,
                fresh.verdict, fresh.confidence),
        })
    return rows


def sweep_thresholds(rows: list[dict],
                     thresholds=SWEEP_THRESHOLDS) -> list[dict]:
    """What each accept threshold WOULD have served (shadow mode).

    A pair is served iff guards pass AND similarity >= threshold --
    the same two gates lookup() applies, in the same order.
    """
    out = []
    for t in thresholds:
        served = [r for r in rows
                  if r["guards_pass"] and r["similarity"] >= t]
        wrong = [r for r in served if not r["candidate_correct"]]
        out.append({
            "threshold": t, "served": len(served), "wrong": len(wrong),
            "false_hit_rate": round(len(wrong) / len(served), 3)
            if served else None,
            "wrong_ids": [r["id"] for r in wrong],
        })
    return out


def false_hit_upper_bound(wrong: int, n: int, confidence: float = 0.95) -> float:
    """95% upper bound on the true false-hit rate (rule of three).

    0 wrong in n samples -> upper bound ~= 3/n. With wrong > 0 this
    simple bound does not apply; return 1.0 (no comfort available).
    """
    if n == 0 or wrong > 0:
        return 1.0
    return round(1.0 - (1.0 - confidence) ** (1.0 / n), 3)


def _recommend_from_counts(samples: int, wrong: int,
                           current: float) -> dict:
    """The keep/loosen rule itself, shared by pairs and ledger."""
    upper = false_hit_upper_bound(wrong, samples)
    if wrong:
        action = "keep"
        why = (f"warn band holds {wrong} wrong candidate(s) -- "
               f"loosening would serve them")
    elif samples < MIN_SAMPLES_TO_LOOSEN:
        action = "keep"
        why = (f"warn band: {samples} samples, 0 wrong -- but the "
               f"95% upper bound on the false-hit rate is still "
               f"{upper:.0%}; need {MIN_SAMPLES_TO_LOOSEN} clean samples "
               f"before loosening")
    else:
        action = "consider_loosening"
        why = (f"{samples} clean warn samples, 0 wrong, "
               f"95% upper bound {upper:.0%}")
    return {"action": action, "threshold": current,
            "warn_samples": samples, "warn_wrong": wrong,
            "false_hit_upper_bound_95": upper, "why": why}


def recommend(rows: list[dict],
              current: float = DEFAULT_SEMANTIC_THRESHOLD,
              warn_floor: float = DEFAULT_WARN_THRESHOLD) -> dict:
    """Keep or loosen? Only loosen on enough clean warn samples."""
    warn_rows = [r for r in rows if r["guards_pass"]
                 and warn_floor <= r["similarity"] < current]
    wrong = sum(1 for r in warn_rows if not r["candidate_correct"])
    return _recommend_from_counts(len(warn_rows), wrong, current)


def recommend_from_ledger(events: list[dict],
                          current: float = DEFAULT_SEMANTIC_THRESHOLD,
                          warn_floor: float = DEFAULT_WARN_THRESHOLD,
                          scorer_version: str = DEFAULT_SCORER_VERSION
                          ) -> dict:
    """Same rule, on real accumulated warn samples (iteration 39).

    Filtered to the current scorer version and warn band: a sample
    stamped heuristic-v1 is not evidence about a future scorer, and
    loosening is a claim about THIS band under THIS scorer.
    """
    summary = ledger_summary(events, scorer_version=scorer_version,
                             warn_floor=warn_floor, threshold=current)
    rec = _recommend_from_counts(summary["samples"],
                                 summary["disagreed"], current)
    rec["scorer_version"] = scorer_version
    return rec


def format_calibration(rows: list[dict]) -> str:
    lines = ["pair                  sim    guards  candidate      fresh          correct?"]
    for r in sorted(rows, key=lambda r: -r["similarity"]):
        lines.append(
            f"{r['id']:<22}{r['similarity']:.3f}  "
            f"{'pass' if r['guards_pass'] else 'FAIL':<7}"
            f"{r['candidate_verdict']} {r['candidate_confidence']:<7}"
            f"{r['fresh_verdict']} {r['fresh_confidence']:<7}"
            f"{'yes' if r['candidate_correct'] else 'NO'}")
    lines.append("")
    lines.append("threshold sweep (shadow mode -- nothing was served):")
    for s in sweep_thresholds(rows):
        rate = ("n/a" if s["false_hit_rate"] is None
                else f"{s['false_hit_rate']:.1%}")
        lines.append(f"  >= {s['threshold']:.2f}: served {s['served']}, "
                     f"wrong {s['wrong']}, false-hit rate {rate}")
    rec = recommend(rows)
    lines.append(f"recommendation: {rec['action']} threshold "
                 f"{rec['threshold']:.2f} -- {rec['why']}")
    lines.append(format_disagreement_breakdown(
        disagreement_breakdown(rows)))
    return "\n".join(lines)


def main() -> None:
    print(format_calibration(run_calibration()))
    events, report = load_warn_events(DEFAULT_WARN_LEDGER_PATH)
    print()
    if report["missing"]:
        print("real warn ledger: no samples yet "
              "(data/warn_ledger.jsonl is created by the first warn)")
    else:
        summary = ledger_summary(
            events, scorer_version=DEFAULT_SCORER_VERSION,
            warn_floor=DEFAULT_WARN_THRESHOLD,
            threshold=DEFAULT_SEMANTIC_THRESHOLD)
        rec = recommend_from_ledger(events)
        print("real " + format_ledger_summary(summary, report)
              + f" -- {rec['action']}: {rec['why']}")



def disagreement_breakdown(rows: list[dict]) -> dict:
    """Critic experiment (iteration 43): fresh score = critic.

    One blended disagreement rate is a trap: slice it by KIND
    (verdict_flip vs confidence_only) and by whether the guards
    passed. A flip the guards already refuse is the system working;
    a flip inside the guard-passing warn band is the dangerous one.
    """
    def slice_(subset):
        kinds = [r["disagreement_kind"] for r in subset]
        n = len(subset)
        return {"samples": n,
                "agree": kinds.count("agree"),
                "confidence_only": kinds.count("confidence_only"),
                "verdict_flips": kinds.count("verdict_flip"),
                "disagreement_rate": (round(
                    (n - kinds.count("agree")) / n, 3) if n else None)}
    return {
        "all": slice_(rows),
        "guards_pass": slice_([r for r in rows if r["guards_pass"]]),
        "guards_fail": slice_([r for r in rows if not r["guards_pass"]]),
        "warn_band": slice_([r for r in rows if r["guards_pass"]
                             and DEFAULT_WARN_THRESHOLD <= r["similarity"]
                             < DEFAULT_SEMANTIC_THRESHOLD]),
    }


def format_disagreement_breakdown(b: dict) -> str:
    def line(name, d):
        rate = ("n/a" if d["disagreement_rate"] is None
                else f"{d['disagreement_rate']:.1%}")
        return (f"  {name:<12} n={d['samples']:<3} agree={d['agree']} "
                f"confidence_only={d['confidence_only']} "
                f"verdict_flip={d['verdict_flips']} "
                f"disagreement={rate}")
    return ("\ncritic disagreement breakdown (fresh score as critic):\n"
            + "\n".join([line("all pairs", b["all"]),
                          line("guards pass", b["guards_pass"]),
                          line("guards FAIL", b["guards_fail"]),
                          line("warn band", b["warn_band"])]))


if __name__ == "__main__":
    main()
