"""Iteration 39: the warn ledger survives a restart (append-only JSONL).

Iteration 38 gave every warn a ledger event -- similarity, candidate
verdict, fresh verdict, agree? -- but the ledger lived in memory.
Restart the process and the tuning samples vanished, so the rule
"30 clean warn samples before loosening the 0.90 threshold"
(cache_calibration.MIN_SAMPLES_TO_LOOSEN) could never actually be
reached: the clock reset on every run. Today the ledger goes to disk.

Concepts for today:

* Derived data vs truth (派生数据 vs 真理数据): data/cache.json is
  DERIVED -- delete it and every verdict can be recomputed; losing it
  costs only money already saved, which is why iteration 32 made its
  loader fail-soft (corrupt file -> empty cache) and git-ignored it.
  A warn event is the opposite: it is an OBSERVATION of a moment
  ("on this day, this rewording scored 0.895 and the candidate was
  right"). You cannot recompute yesterday's observation -- re-running
  today measures today's scorer on today's cache. So the ledger is
  truth-like, like applications.json / agent_memory.json: it is
  committed, never silently reset, and a damaged line is reported,
  not swallowed.
* Append-only log / WAL shape (只追加日志): the file is JSONL -- one
  JSON object per line, only ever appended to, never rewritten.
  Writing one warn costs O(one event), not O(whole ledger) the way
  re-saving a whole JSON document would (write amplification), and
  history bytes are never in the line of fire: a crash can only
  damage the tail, never an event that already landed. This is the
  write-ahead-log shape every database uses, minus the database.
  Each append flushes and fsyncs before returning, so "recorded"
  means on disk, not in an OS buffer.
* Torn write (撕裂写): crash mid-append and the last line is half a
  JSON object. The loader skips unparseable / invalid lines and
  COUNTS them in its report (torn_lines / invalid_lines) -- the good
  events before the tear are untouched and still true. Contrast
  cache.json: there, corruption means "start empty"; here it means
  "keep every intact observation and say exactly what was lost".
* Replay must be idempotent (重放幂等): every event carries an
  event_id hashed from the observation itself (company, title,
  similarity, candidate, fresh, scorer version). Appending the same
  observation twice -- a retry, a replay, a re-run of the same
  scoring pass -- produces the same id, and both the in-memory ledger
  and the loader dedupe on it. This is not just tidiness: the
  rule-of-three bound assumes INDEPENDENT samples. Thirty copies of
  one warn are one sample wearing thirty hats, and must not license
  loosening anything.
* Stamp the conditions (样本要带条件): each event records the scorer
  version and the threshold / warn floor in force when it was
  observed. Samples gathered under heuristic-v1 say nothing about a
  future LLM scorer, and a warn at floor 0.85 is a different
  population from a warn at floor 0.80. Calibration filters on the
  stamp instead of mixing populations and hoping.

Iteration 43 (2026-12-19): eval/trace fields. Each new event also
stamps disagreement_kind (agree / confidence_only / verdict_flip),
confidence_delta, and trace_id (join key to the run trace). The
fields are additive: pre-43 lines without them still load, and
ledger_summary derives the kind for them. Threshold unchanged.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

# Truth-like (observations cannot be recomputed) -> committed, unlike
# data/cache.json which is derived and git-ignored.
DEFAULT_WARN_LEDGER_PATH = (Path(__file__).resolve().parent.parent
                            / "data" / "warn_ledger.jsonl")
LEDGER_FORMAT = "job-agent-warn-ledger/v1"

VERDICTS = ("match", "no_match", "needs_review")

# Iteration 43: not all disagreements cost the same. A verdict_flip
# (match -> no_match) changes what she would DO; a confidence_only
# wobble (match 0.95 -> match 0.80) changes how sure we are, not the
# decision. One blended disagreement rate hides which one you have.
DISAGREEMENT_KINDS = ("agree", "confidence_only", "verdict_flip")


def disagreement_kind(candidate_verdict: str, candidate_confidence: float,
                      fresh_verdict: str, fresh_confidence: float) -> str:
    """Classify candidate-vs-fresh: agree / confidence_only / verdict_flip."""
    if candidate_verdict != fresh_verdict:
        return "verdict_flip"
    if candidate_confidence != fresh_confidence:
        return "confidence_only"
    return "agree"


def event_disagreement_kind(event: dict) -> str:
    """Kind for any event, deriving it for pre-iteration-43 lines.

    Schema evolution rule: new fields are additive and optional on
    read, so an old ledger line stays a valid sample forever; the
    summary derives what the old writer did not stamp.
    """
    return event.get("disagreement_kind") or disagreement_kind(
        event["candidate_verdict"], event["candidate_confidence"],
        event["fresh_verdict"], event["fresh_confidence"])


def _event_id(fields: dict) -> str:
    """Stable id for one observation (see module docstring: dedupe)."""
    canonical = json.dumps(fields, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def make_warn_event(job: dict, similarity: float, candidate, fresh,
                    scorer_version: str, threshold: float,
                    warn_threshold: float,
                    now: float | None = None,
                    trace_id: str = "") -> dict:
    """Build one ledger event: candidate vs fresh, conditions stamped.

    ``agree`` means verdict AND confidence both match -- serving the
    candidate would have been indistinguishable from re-scoring.
    ``now`` is injectable so tests and the demo stay deterministic.
    """
    event = {
        "format": LEDGER_FORMAT,
        "recorded_at": time.time() if now is None else now,
        "company": job.get("company", ""),
        "title": job.get("title", ""),
        "job_id": str(job.get("id") or ""),
        "similarity": similarity,
        "candidate_verdict": candidate.verdict,
        "candidate_confidence": candidate.confidence,
        "fresh_verdict": fresh.verdict,
        "fresh_confidence": fresh.confidence,
        "agree": (candidate.verdict == fresh.verdict
                  and candidate.confidence == fresh.confidence),
        # Iteration 43 eval/trace fields: WHAT KIND of disagreement,
        # how far confidence moved, and which run produced the sample
        # (trace_id joins this line to data/traces.jsonl). trace_id is
        # deliberately NOT in event_id below: the same observation in
        # two runs is still one independent sample.
        "disagreement_kind": disagreement_kind(
            candidate.verdict, candidate.confidence,
            fresh.verdict, fresh.confidence),
        "confidence_delta": round(
            fresh.confidence - candidate.confidence, 3),
        "trace_id": trace_id,
        "scorer_version": scorer_version,
        "threshold": threshold,
        "warn_threshold": warn_threshold,
    }
    # The id covers the OBSERVATION, not the timestamp: the same warn
    # re-recorded tomorrow is the same sample, not a new one.
    event["event_id"] = _event_id({
        k: event[k] for k in (
            "company", "title", "job_id", "similarity",
            "candidate_verdict", "candidate_confidence",
            "fresh_verdict", "fresh_confidence", "scorer_version")})
    return event


def validate_warn_event(raw) -> dict:
    """Strict shape check for one loaded line. Raises ValueError.

    Same contract as milestone 3's validate_match_result: a line that
    does not match the schema is not "close enough" -- it is skipped
    and counted by the loader, never silently repaired into a sample.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"event is not an object: {type(raw).__name__}")
    if raw.get("format") != LEDGER_FORMAT:
        raise ValueError(f"unexpected format: {raw.get('format')!r}")
    for key in ("event_id", "company", "scorer_version"):
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise ValueError(f"{key} must be a non-empty string")
    for key in ("candidate_verdict", "fresh_verdict"):
        if raw.get(key) not in VERDICTS:
            raise ValueError(f"{key} not in {VERDICTS}: {raw.get(key)!r}")
    for key in ("similarity", "candidate_confidence",
                "fresh_confidence", "threshold", "warn_threshold",
                "recorded_at"):
        value = raw.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"{key} must be a number")
    if not 0.0 <= raw["similarity"] <= 1.0:
        raise ValueError(f"similarity out of [0, 1]: {raw['similarity']}")
    if not isinstance(raw.get("agree"), bool):
        raise ValueError("agree must be a bool")
    # agree is derived, not free text: a line claiming agree=true for
    # two different verdicts is corrupt, not a sample.
    derived = (raw["candidate_verdict"] == raw["fresh_verdict"]
               and raw["candidate_confidence"] == raw["fresh_confidence"])
    if raw["agree"] != derived:
        raise ValueError("agree does not match candidate vs fresh")
    # Iteration 43 fields are optional on read (old lines predate
    # them) but, when present, must be self-consistent -- a stamped
    # kind that contradicts the verdicts is corrupt, not a sample.
    if "disagreement_kind" in raw:
        expected = disagreement_kind(
            raw["candidate_verdict"], raw["candidate_confidence"],
            raw["fresh_verdict"], raw["fresh_confidence"])
        if raw["disagreement_kind"] != expected:
            raise ValueError("disagreement_kind does not match "
                             "candidate vs fresh")
    if "confidence_delta" in raw:
        delta = raw["confidence_delta"]
        if not isinstance(delta, (int, float)) or isinstance(delta, bool):
            raise ValueError("confidence_delta must be a number")
        if abs(delta - (raw["fresh_confidence"]
                        - raw["candidate_confidence"])) > 0.001:
            raise ValueError("confidence_delta does not match "
                             "candidate vs fresh")
    if "trace_id" in raw and not isinstance(raw["trace_id"], str):
        raise ValueError("trace_id must be a string")
    return raw


def append_warn_event(path: str | Path, event: dict) -> Path:
    """Append ONE event line and fsync before returning.

    Append mode only -- existing bytes are never touched, so a crash
    can tear at most this line. The event is validated first: writing
    a malformed sample to a truth file is worse than not writing.
    """
    validate_warn_event(event)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())  # "recorded" means on disk, not buffered
    return path


def load_warn_events(path: str | Path = DEFAULT_WARN_LEDGER_PATH):
    """Read the ledger back. Returns (events, report).

    * missing file -> no samples yet, report says so (not an error:
      the file is created by the first warn)
    * torn / invalid line -> skipped and COUNTED, intact events kept
      (truth file: never "corrupt -> empty" like the derived cache)
    * duplicate event_id -> counted once (replay is idempotent;
      copies of one observation are one independent sample)
    Events come back in file order, oldest first.
    """
    path = Path(path)
    report = {"path": str(path), "loaded": 0, "missing": False,
              "torn_lines": 0, "invalid_lines": 0, "duplicates": 0}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        report["missing"] = True
        return [], report
    events, seen = [], set()
    for line in lines:
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            report["torn_lines"] += 1  # crash mid-append: tail only
            continue
        try:
            event = validate_warn_event(raw)
        except ValueError:
            report["invalid_lines"] += 1
            continue
        if event["event_id"] in seen:
            report["duplicates"] += 1
            continue
        seen.add(event["event_id"])
        events.append(event)
    report["loaded"] = len(events)
    return events, report


def ledger_summary(events: list[dict],
                   scorer_version: str | None = None,
                   warn_floor: float | None = None,
                   threshold: float | None = None) -> dict:
    """Count samples under ONE set of conditions (see docstring).

    Filters are opt-in but calibration always passes them: mixing
    scorer versions or warn floors mixes populations, and the
    false-hit bound would describe neither.
    """
    rows = [e for e in events
            if (scorer_version is None
                or e["scorer_version"] == scorer_version)
            and (warn_floor is None or e["similarity"] >= warn_floor)
            and (threshold is None or e["similarity"] < threshold)]
    disagreed = sum(1 for e in rows if not e["agree"])
    kinds = [event_disagreement_kind(e) for e in rows]
    n = len(rows)
    return {"samples": n, "agreed": n - disagreed,
            "disagreed": disagreed,
            "verdict_flips": kinds.count("verdict_flip"),
            "confidence_only": kinds.count("confidence_only"),
            # Rates are None (not 0.0) with no samples: "no evidence"
            # and "measured zero" must never print the same.
            "disagreement_rate": round(disagreed / n, 3) if n else None,
            "verdict_flip_rate": (round(kinds.count("verdict_flip") / n, 3)
                                  if n else None)}


def format_ledger_summary(summary: dict, report: dict | None = None) -> str:
    line = (f"warn 账本：{summary['samples']} 条样本，候选对 "
            f"{summary['agreed']} 条 / 错 {summary['disagreed']} 条")
    if summary.get("disagreed"):
        line += (f"（结论翻转 {summary.get('verdict_flips', 0)} 条 / "
                 f"只有信心变 {summary.get('confidence_only', 0)} 条）")
    if report and (report["torn_lines"] or report["invalid_lines"]
                   or report["duplicates"]):
        line += (f"（加载时跳过撕裂行 {report['torn_lines']}、"
                 f"无效行 {report['invalid_lines']}、"
                 f"重复 {report['duplicates']}）")
    return line
