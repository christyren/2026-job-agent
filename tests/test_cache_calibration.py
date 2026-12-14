"""Iteration 38 tests: warn ledger, title guard, threshold calibration."""
import unittest

from job_agent.cache_calibration import (
    false_hit_upper_bound,
    recommend,
    run_calibration,
    sweep_thresholds,
)
from job_agent.scoring import heuristic_scorer
from job_agent.semantic_cache import (
    SemanticCache,
    cached_score_job_semantic,
    decisive_flags,
    title_facts,
)

PREFS = {"skills": ["java", "kafka", "aws", "distributed systems"],
         "preferred_locations": ["Seattle"], "min_base_usd": 150000,
         "exclude_role_types": ["frontend-only", "mobile-only",
                                "data-science-only"]}
BASE = {"id": "sample:201", "company": "ExampleCloud",
        "title": "Backend Engineer", "location": "Seattle, WA",
        "description": ("We are looking for a backend engineer to build "
                        "distributed systems in Java on AWS with Kafka "
                        "event streaming and REST API design. Sponsorship "
                        "available for work authorization."),
        "base_salary_usd": 180000, "years_required": 3}
TRIMMED = dict(BASE, description=(
    "Backend engineer, distributed systems, Java, AWS, Kafka event "
    "streaming, REST API design. Sponsorship available for work "
    "authorization. Join a small team building reliable backend services."))


class TestTitleGuard(unittest.TestCase):
    def test_title_only_change_refused_despite_high_similarity(self):
        sem = SemanticCache()
        cached_score_job_semantic(BASE, PREFS, heuristic_scorer, sem, now=1000.0)
        result, kind, _ = cached_score_job_semantic(
            dict(BASE, title="Platform Engineer"), PREFS,
            heuristic_scorer, sem, now=1001.0)
        self.assertEqual(kind, "fresh")  # not semantic, not warn
        self.assertEqual(result.verdict, "no_match")

    def test_frontend_title_refused(self):
        self.assertNotEqual(decisive_flags(BASE),
                            decisive_flags(dict(BASE, title="Frontend Engineer")))
        self.assertEqual(title_facts(dict(BASE, title="Frontend Engineer")),
                         {"title_role": "frontend-only", "target_title": False})

    def test_target_title_swap_still_matches_flags(self):
        # Backend Engineer -> Software Engineer II: both target titles,
        # same role -- flags agree, semantic hit stays possible.
        self.assertEqual(decisive_flags(BASE),
                         decisive_flags(dict(BASE, title="Software Engineer II")))


class TestWarnLedger(unittest.TestCase):
    def test_warn_appends_ledger_event(self):
        sem = SemanticCache()
        cached_score_job_semantic(BASE, PREFS, heuristic_scorer, sem, now=1000.0)
        _, kind, score = cached_score_job_semantic(
            TRIMMED, PREFS, heuristic_scorer, sem, now=1001.0)
        self.assertEqual(kind, "warn")
        self.assertEqual(len(sem.warn_ledger), 1)
        event = sem.warn_ledger[0]
        self.assertEqual(event["similarity"], score)
        self.assertEqual(event["candidate_verdict"], "match")
        self.assertEqual(event["fresh_verdict"], "match")
        self.assertTrue(event["agree"])
        stats = sem.stats()
        self.assertEqual(stats["warn_candidate_agreed"], 1)
        self.assertEqual(stats["warn_candidate_disagreed"], 0)


class TestCalibration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = run_calibration()
        cls.by_id = {r["id"]: r for r in cls.rows}

    def test_wrong_pairs_are_the_most_similar_and_guard_blocked(self):
        # The iteration-38 finding, pinned: title flips sit at 0.953,
        # above every guard-passing pair, and the guards block them.
        for pid in ("title-platform", "title-frontend"):
            self.assertGreaterEqual(self.by_id[pid]["similarity"], 0.95)
            self.assertFalse(self.by_id[pid]["guards_pass"])
            self.assertFalse(self.by_id[pid]["candidate_correct"])

    def test_sweep_serves_zero_wrong_at_every_threshold(self):
        for s in sweep_thresholds(self.rows):
            self.assertEqual(s["wrong"], 0, s)
        at_090 = [s for s in sweep_thresholds(self.rows)
                  if s["threshold"] == 0.90][0]
        self.assertEqual(at_090["served"], 3)

    def test_warn_band_samples_too_few_to_loosen(self):
        rec = recommend(self.rows)
        self.assertEqual(rec["action"], "keep")
        self.assertEqual(rec["warn_samples"], 2)
        self.assertEqual(rec["warn_wrong"], 0)
        self.assertGreater(rec["false_hit_upper_bound_95"], 0.7)

    def test_upper_bound_rule_of_three(self):
        self.assertAlmostEqual(false_hit_upper_bound(0, 30), 0.095, places=2)
        self.assertEqual(false_hit_upper_bound(1, 30), 1.0)
        self.assertEqual(false_hit_upper_bound(0, 0), 1.0)


if __name__ == "__main__":
    unittest.main()
