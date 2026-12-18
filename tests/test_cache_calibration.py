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
    body_location_facts,
    body_years_required,
    cached_score_job_semantic,
    canonical_job_text,
    cosine_similarity,
    decisive_flags,
    sponsorship_stance,
    tf_vector,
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


class TestBodyLocationGuard(unittest.TestCase):
    """Iteration 40: city / work mode stated in the JD body."""

    def test_body_city_added_refused_despite_high_similarity(self):
        # Location FIELD stays Seattle; only the body moves the job.
        sem = SemanticCache()
        cached_score_job_semantic(BASE, PREFS, heuristic_scorer, sem, now=1000.0)
        moved = dict(BASE, description=BASE["description"]
                     + " This role is based in Austin.")
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(moved)))
        self.assertGreater(sim, 0.90)         # similarity alone would serve
        _, kind, _ = cached_score_job_semantic(
            moved, PREFS, heuristic_scorer, sem, now=1001.0)
        self.assertEqual(kind, "fresh")       # the guard refuses anyway

    def test_work_mode_change_changes_flags(self):
        remote = dict(BASE, description=BASE["description"] + " Fully remote.")
        hybrid = dict(BASE, description=BASE["description"] + " Hybrid role.")
        self.assertNotEqual(decisive_flags(remote), decisive_flags(hybrid))

    def test_same_city_and_mode_reworded_keeps_flags(self):
        a = dict(BASE, description=BASE["description"]
                 + " Based in Seattle, remote friendly.")
        b = dict(BASE, description=BASE["description"]
                 + " Seattle based, remote friendly.")
        self.assertEqual(decisive_flags(a), decisive_flags(b))

    def test_onsite_spellings_canonicalize(self):
        self.assertEqual(body_location_facts("on-site in Toronto"),
                         {"body_locations": ["toronto"],
                          "work_modes": ["onsite"]})
        self.assertEqual(body_location_facts("in office, Toronto"),
                         body_location_facts("onsite, Toronto"))

    def test_calibration_pair_13_guard_blocked(self):
        rows = {r["id"]: r for r in run_calibration()}
        row = rows["body-austin"]
        self.assertGreaterEqual(row["similarity"], 0.95)
        self.assertFalse(row["guards_pass"])
        # Candidate happens to be "correct" only because today's
        # heuristic scorer cannot read the body -- luck, not safety.
        self.assertTrue(row["candidate_correct"])


class TestSponsorshipNegationGuard(unittest.TestCase):
    """Iteration 41: mentioned != offered; a 'no' flips the meaning."""

    def test_stance_values(self):
        self.assertEqual(sponsorship_stance("Sponsorship available."),
                         "offered")
        self.assertEqual(sponsorship_stance("No visa sponsorship."),
                         "refused")
        self.assertEqual(
            sponsorship_stance("Sponsorship is not available."), "refused")
        self.assertEqual(sponsorship_stance("We will sponsor work visas."),
                         "offered")
        self.assertEqual(sponsorship_stance("Work authorization required."),
                         "mentioned")
        self.assertEqual(sponsorship_stance("Great benefits."), "unstated")

    def test_negated_repost_refused_despite_high_similarity(self):
        sem = SemanticCache()
        cached_score_job_semantic(BASE, PREFS, heuristic_scorer, sem, now=1000.0)
        negated = dict(BASE, description=BASE["description"].replace(
            "Sponsorship available for work authorization.",
            "No visa sponsorship is available for this role."))
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(negated)))
        self.assertGreater(sim, 0.90)         # similarity alone would serve
        # The old keyword flag is identical on both sides...
        self.assertTrue(decisive_flags(BASE)["sponsorship_mentioned"])
        self.assertTrue(decisive_flags(negated)["sponsorship_mentioned"])
        # ...the stance is what differs, and the guard refuses.
        self.assertNotEqual(decisive_flags(BASE)["sponsorship_stance"],
                            decisive_flags(negated)["sponsorship_stance"])
        _, kind, _ = cached_score_job_semantic(
            negated, PREFS, heuristic_scorer, sem, now=1001.0)
        self.assertEqual(kind, "fresh")

    def test_same_stance_reworded_keeps_flags(self):
        a = dict(BASE, description=BASE["description"])
        b = dict(BASE, description=BASE["description"].replace(
            "Sponsorship available for work authorization.",
            "Visa sponsorship is offered."))
        self.assertEqual(decisive_flags(a), decisive_flags(b))

    def test_mixed_stance_only_matches_mixed(self):
        mixed = ("Sponsorship available for some roles. "
                 "No visa sponsorship for this team.")
        self.assertEqual(sponsorship_stance(mixed), "mixed")

    def test_calibration_pair_14_guard_blocked(self):
        rows = {r["id"]: r for r in run_calibration()}
        row = rows["sponsorship-negated"]
        self.assertGreaterEqual(row["similarity"], 0.90)
        self.assertFalse(row["guards_pass"])


class TestBodyYearsGuard(unittest.TestCase):
    """Iteration 42: one digit crosses her max-4-years line."""

    def test_extraction_shapes(self):
        self.assertEqual(
            body_years_required("Requires 3+ years of experience."), [3])
        self.assertEqual(
            body_years_required("At least 5 years building backends."), [5])
        self.assertEqual(
            body_years_required("Minimum of 2 years of relevant "
                                "experience."), [2])
        self.assertEqual(body_years_required("Great benefits."), [])

    def test_unrelated_numbers_do_not_fire(self):
        # Company age / benefits numbers are not requirements.
        self.assertEqual(
            body_years_required("Founded 10 years ago. 401(k) match."),
            [])

    def test_digit_flip_refused_despite_near_identical_text(self):
        sem = SemanticCache()
        years3 = dict(BASE, description=BASE["description"]
                      + " Requires 3+ years of experience.")
        cached_score_job_semantic(years3, PREFS, heuristic_scorer, sem,
                                  now=1000.0)
        years8 = dict(years3, description=years3["description"].replace(
            "3+ years", "8+ years"))
        sim = cosine_similarity(tf_vector(canonical_job_text(years3)),
                                tf_vector(canonical_job_text(years8)))
        self.assertGreater(sim, 0.95)         # one digit, topic identical
        self.assertEqual(decisive_flags(years3)["body_years"], [3])
        self.assertEqual(decisive_flags(years8)["body_years"], [8])
        _, kind, _ = cached_score_job_semantic(
            years8, PREFS, heuristic_scorer, sem, now=1001.0)
        self.assertEqual(kind, "fresh")

    def test_same_years_reworded_keeps_flags(self):
        a = dict(BASE, description=BASE["description"]
                 + " Requires 3+ years of experience.")
        b = dict(BASE, description=BASE["description"]
                 + " At least 3 years of experience required.")
        self.assertEqual(decisive_flags(a), decisive_flags(b))

    def test_calibration_pair_15_guard_blocked(self):
        rows = {r["id"]: r for r in run_calibration()}
        row = rows["body-years-8"]
        self.assertGreaterEqual(row["similarity"], 0.90)
        self.assertFalse(row["guards_pass"])


if __name__ == "__main__":
    unittest.main()
