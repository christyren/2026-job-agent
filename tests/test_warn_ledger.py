"""Iteration 39 tests: warn ledger persistence (append-only JSONL)."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from job_agent.cache_calibration import (
    MIN_SAMPLES_TO_LOOSEN,
    disagreement_breakdown,
    recommend_from_ledger,
    run_calibration,
)
from job_agent.scoring import heuristic_scorer
from job_agent.semantic_cache import SemanticCache, cached_score_job_semantic
from job_agent.warn_ledger import (
    append_warn_event,
    disagreement_kind,
    event_disagreement_kind,
    ledger_summary,
    load_warn_events,
    make_warn_event,
    validate_warn_event,
)

PREFS = {"skills": ["java", "kafka", "aws", "distributed systems"],
         "preferred_locations": ["Seattle"],
         "min_base_usd": 150000}

BASE = {
    "id": "sample:201", "company": "ExampleCloud",
    "title": "Backend Engineer", "location": "Seattle, WA",
    "description": ("We are looking for a backend engineer to build "
                    "distributed systems in Java on AWS with Kafka "
                    "event streaming and REST API design. Sponsorship "
                    "available for work authorization."),
    "base_salary_usd": 180000, "years_required": 3,
}

# Same trimmed repost as iteration 37: cosine 0.895, inside the band.
TRIMMED = dict(BASE, description=(
    "Backend engineer, distributed systems, Java, AWS, Kafka event "
    "streaming, REST API design. Sponsorship available for work "
    "authorization. Join a small team building reliable backend "
    "services."))


def _event(company="ExampleCloud", similarity=0.895,
           candidate=("match", 0.95), fresh=("match", 0.95),
           scorer_version="heuristic-v1", now=1000.0, job_id="sample:201"):
    return make_warn_event(
        {"id": job_id, "company": company, "title": "Backend Engineer"},
        similarity,
        SimpleNamespace(verdict=candidate[0], confidence=candidate[1]),
        SimpleNamespace(verdict=fresh[0], confidence=fresh[1]),
        scorer_version=scorer_version, threshold=0.90,
        warn_threshold=0.85, now=now)


class TestAppendAndLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "warn_ledger.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_roundtrip_preserves_events_in_order(self):
        append_warn_event(self.path, _event(now=1000.0))
        append_warn_event(self.path, _event(company="OtherCo", now=1001.0))
        events, report = load_warn_events(self.path)
        self.assertEqual([e["company"] for e in events],
                         ["ExampleCloud", "OtherCo"])
        self.assertEqual(report["loaded"], 2)
        self.assertFalse(report["missing"])

    def test_missing_file_is_no_samples_not_an_error(self):
        events, report = load_warn_events(self.path)
        self.assertEqual(events, [])
        self.assertTrue(report["missing"])
        self.assertFalse(self.path.exists())  # load never creates state

    def test_torn_last_line_skipped_and_counted(self):
        append_warn_event(self.path, _event())
        with open(self.path, "a", encoding="utf-8") as f:
            f.write('{"format": "job-agent-warn-ledger/v1", "simil')
        events, report = load_warn_events(self.path)
        self.assertEqual(len(events), 1)  # intact sample survives
        self.assertEqual(report["torn_lines"], 1)

    def test_invalid_line_skipped_and_counted(self):
        append_warn_event(self.path, _event())
        bad = _event(company="BadCo")
        bad["agree"] = False  # contradicts candidate == fresh
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(bad) + "\n")
        events, report = load_warn_events(self.path)
        self.assertEqual(len(events), 1)
        self.assertEqual(report["invalid_lines"], 1)

    def test_duplicate_observation_counts_once(self):
        event = _event(now=1000.0)
        append_warn_event(self.path, event)
        append_warn_event(self.path, _event(now=2000.0))  # same sample
        events, report = load_warn_events(self.path)
        self.assertEqual(len(events), 1)
        self.assertEqual(report["duplicates"], 1)

    def test_event_id_stable_and_sensitive(self):
        self.assertEqual(_event(now=1.0)["event_id"],
                         _event(now=2.0)["event_id"])
        self.assertNotEqual(
            _event()["event_id"],
            _event(fresh=("no_match", 0.95))["event_id"])

    def test_append_refuses_malformed_event(self):
        bad = _event()
        bad["candidate_verdict"] = "maybe"
        with self.assertRaises(ValueError):
            append_warn_event(self.path, bad)
        self.assertFalse(self.path.exists())

    def test_validate_rejects_wrong_format(self):
        bad = _event()
        bad["format"] = "something-else/v9"
        with self.assertRaises(ValueError):
            validate_warn_event(bad)


class TestSemanticCachePersistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "warn_ledger.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_samples_survive_restart_counters_do_not(self):
        sem = SemanticCache(warn_ledger_path=self.path)
        cached_score_job_semantic(BASE, PREFS, heuristic_scorer, sem,
                                  now=1000.0)
        _r, kind, _s = cached_score_job_semantic(
            TRIMMED, PREFS, heuristic_scorer, sem, now=1001.0)
        self.assertEqual(kind, "warn")
        self.assertTrue(self.path.exists())

        restarted = SemanticCache(warn_ledger_path=self.path)
        stats = restarted.stats()
        self.assertEqual(stats["warns"], 0)  # session counter reset
        self.assertEqual(stats["warn_ledger_samples"], 1)
        self.assertEqual(stats["warn_candidate_agreed"], 1)
        self.assertTrue(stats["warn_ledger_persisted"])
        event = restarted.warn_ledger[0]
        self.assertEqual(event["scorer_version"], "heuristic-v1")
        self.assertEqual(event["threshold"], 0.90)
        self.assertEqual(event["warn_threshold"], 0.85)

    def test_record_warn_dedupes_in_memory_and_on_disk(self):
        sem = SemanticCache(warn_ledger_path=self.path)
        self.assertTrue(sem.record_warn(_event(now=1000.0)))
        self.assertFalse(sem.record_warn(_event(now=2000.0)))
        self.assertEqual(len(sem.warn_ledger), 1)
        events, _report = load_warn_events(self.path)
        self.assertEqual(len(events), 1)

    def test_no_path_is_session_only(self):
        sem = SemanticCache()
        cached_score_job_semantic(BASE, PREFS, heuristic_scorer, sem,
                                  now=1000.0)
        _r, kind, _s = cached_score_job_semantic(
            TRIMMED, PREFS, heuristic_scorer, sem, now=1001.0)
        self.assertEqual(kind, "warn")
        self.assertEqual(sem.stats()["warn_ledger_samples"], 1)
        self.assertFalse(sem.stats()["warn_ledger_persisted"])
        self.assertFalse(self.path.exists())


class TestRecommendFromLedger(unittest.TestCase):
    def _clean_events(self, n, scorer_version="heuristic-v1"):
        return [_event(company=f"Co{i}", job_id=f"sample:{i}",
                       scorer_version=scorer_version)
                for i in range(n)]

    def test_below_min_samples_keeps_threshold(self):
        rec = recommend_from_ledger(
            self._clean_events(MIN_SAMPLES_TO_LOOSEN - 1))
        self.assertEqual(rec["action"], "keep")
        self.assertEqual(rec["warn_samples"], MIN_SAMPLES_TO_LOOSEN - 1)

    def test_min_clean_samples_considers_loosening(self):
        rec = recommend_from_ledger(
            self._clean_events(MIN_SAMPLES_TO_LOOSEN))
        self.assertEqual(rec["action"], "consider_loosening")
        self.assertEqual(rec["warn_wrong"], 0)

    def test_one_disagreement_blocks_loosening(self):
        events = self._clean_events(MIN_SAMPLES_TO_LOOSEN)
        events.append(_event(company="WrongCo", job_id="sample:wrong",
                             fresh=("no_match", 0.95)))
        rec = recommend_from_ledger(events)
        self.assertEqual(rec["action"], "keep")
        self.assertEqual(rec["warn_wrong"], 1)

    def test_old_scorer_samples_are_not_evidence(self):
        events = self._clean_events(MIN_SAMPLES_TO_LOOSEN,
                                    scorer_version="heuristic-v0")
        rec = recommend_from_ledger(events)  # current: heuristic-v1
        self.assertEqual(rec["warn_samples"], 0)
        self.assertEqual(rec["action"], "keep")

    def test_ledger_summary_filters_band(self):
        events = [_event(similarity=0.895),
                  _event(company="LowCo", job_id="sample:low",
                         similarity=0.80)]
        summary = ledger_summary(events, warn_floor=0.85, threshold=0.90)
        self.assertEqual(summary["samples"], 1)


class TestDisagreementKinds(unittest.TestCase):
    """Iteration 43: eval/trace fields + critic disagreement split."""

    def test_three_kinds(self):
        self.assertEqual(disagreement_kind("match", 0.95, "match", 0.95),
                         "agree")
        self.assertEqual(disagreement_kind("match", 0.95, "match", 0.80),
                         "confidence_only")
        self.assertEqual(
            disagreement_kind("match", 0.95, "no_match", 0.95),
            "verdict_flip")

    def test_event_stamps_kind_delta_and_trace(self):
        e = make_warn_event(
            {"id": "sample:x", "company": "ExampleCloud",
             "title": "Backend Engineer"}, 0.895,
            SimpleNamespace(verdict="match", confidence=0.95),
            SimpleNamespace(verdict="match", confidence=0.80),
            scorer_version="heuristic-v1", threshold=0.90,
            warn_threshold=0.85, now=1000.0, trace_id="trace-abc")
        self.assertEqual(e["disagreement_kind"], "confidence_only")
        self.assertEqual(e["confidence_delta"], -0.15)
        self.assertEqual(e["trace_id"], "trace-abc")
        validate_warn_event(e)

    def test_trace_id_not_part_of_sample_identity(self):
        # Same observation, two runs: one independent sample, not two.
        a, b = _event(), _event()
        b["trace_id"] = "another-run"
        self.assertEqual(a["event_id"], b["event_id"])

    def test_old_line_without_new_fields_still_valid(self):
        e = _event(fresh=("no_match", 0.95))
        for k in ("disagreement_kind", "confidence_delta", "trace_id"):
            del e[k]
        validate_warn_event(e)  # additive schema: old lines stay valid
        self.assertEqual(event_disagreement_kind(e), "verdict_flip")

    def test_stamped_kind_contradicting_verdicts_rejected(self):
        e = _event()
        e["disagreement_kind"] = "verdict_flip"  # actually agree
        with self.assertRaises(ValueError):
            validate_warn_event(e)

    def test_summary_splits_kinds_and_rates(self):
        events = [_event(),
                  _event(company="FlipCo", job_id="sample:flip",
                         fresh=("no_match", 0.95)),
                  _event(company="WobbleCo", job_id="sample:wobble",
                         fresh=("match", 0.80))]
        summary = ledger_summary(events)
        self.assertEqual(summary["verdict_flips"], 1)
        self.assertEqual(summary["confidence_only"], 1)
        self.assertEqual(summary["disagreement_rate"], 0.667)
        self.assertEqual(summary["verdict_flip_rate"], 0.333)
        self.assertIsNone(ledger_summary([])["disagreement_rate"])

    def test_critic_breakdown_on_calibration_pairs(self):
        # Fresh score as critic over the 15 labelled pairs: all
        # disagreement sits behind failed guards; warn band is clean.
        b = disagreement_breakdown(run_calibration())
        self.assertEqual(b["all"]["samples"], 15)
        self.assertEqual(b["all"]["verdict_flips"], 2)
        self.assertEqual(b["all"]["confidence_only"], 1)
        self.assertEqual(b["guards_pass"]["disagreement_rate"], 0.0)
        self.assertEqual(b["warn_band"]["samples"], 2)
        self.assertEqual(b["warn_band"]["verdict_flips"], 0)


if __name__ == "__main__":
    unittest.main()
