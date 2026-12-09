"""Iteration 33 tests: the cache key covers EVERY input score_job() reads.

The hole this closes (2026-12-08 exercise 2): the iteration-32 key
hashed only the JD description. A salary edit ($180k -> $140k, below
the $150k floor) left the key unchanged, so the stale "match" was
served until TTL. The fix: the key hashes a canonical snapshot of
exactly the fields score_job(job, prefs) reads -- every job field the
hard rules and the scorer touch, plus exactly the prefs fields they
read. Two rules, tested in both directions:
* every input that CHANGES the verdict busts the key (under-invalidation
  is the bug: stale answers served as fresh);
* every input that does NOT change the verdict keeps the key
  (over-invalidation is the waste: paying to re-score identical work).
"""
import unittest

from job_agent.cache import (
    ResultCache,
    cache_key_for_job,
    cached_score_job,
    scoring_inputs_snapshot,
)
from job_agent.scoring import heuristic_scorer


def _job(**overrides):
    job = {"id": "sample:101", "company": "ExampleCloud",
           "title": "Backend Engineer", "location": "Seattle, WA",
           "description": "Java distributed systems AWS",
           "base_salary_usd": 180000, "years_required": 3}
    job.update(overrides)
    return job


_PREFS = {
    "excluded_companies": ["Microsoft"],
    "exclude_role_types": ["frontend-only"],
    "max_years_required": 4,
    "min_base_usd": 150000,
    "skills": ["Java", "Kafka"],
    "preferred_locations": ["Seattle"],
}


def _counting_scorer(calls):
    def scorer(job, prefs):
        calls["n"] += 1
        return heuristic_scorer(job, prefs)
    return scorer


class TestKeyBustsOnRealInputChange(unittest.TestCase):
    """Each of these changes the verdict (or can change it) -- so the
    key MUST move. One test per input field, so a future regression
    names the exact field that leaked."""

    def test_salary_change_busts_key(self):
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(_job(base_salary_usd=140000), _PREFS))

    def test_years_required_change_busts_key(self):
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(_job(years_required=6), _PREFS))

    def test_role_type_change_busts_key(self):
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(_job(role_type="frontend-only"), _PREFS))

    def test_location_change_busts_key(self):
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(_job(location="Austin, TX"), _PREFS))

    def test_description_change_still_busts_key(self):
        # Iteration 32's fix, kept: the JD edit must still bust the key.
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(
                _job(description="Java distributed systems Flink"), _PREFS))

    def test_min_base_prefs_change_busts_key(self):
        prefs = dict(_PREFS, min_base_usd=170000)
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(_job(), prefs))

    def test_skills_prefs_change_busts_key(self):
        prefs = dict(_PREFS, skills=["Go"])
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(_job(), prefs))

    def test_exclude_companies_prefs_change_busts_key(self):
        prefs = dict(_PREFS, exclude_companies=["Microsoft", "ExampleCloud"])
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(_job(), prefs))

    def test_preferred_locations_prefs_change_busts_key(self):
        prefs = dict(_PREFS, preferred_locations=["Austin"])
        self.assertNotEqual(
            cache_key_for_job(_job(), _PREFS),
            cache_key_for_job(_job(), prefs))


class TestKeySurvivesCosmeticChange(unittest.TestCase):
    """These do NOT change the verdict -- so the key must NOT move.
    Over-invalidation wastes a re-score on every cosmetic edit."""

    def test_whitespace_only_description_edit_keeps_key(self):
        edited = _job(description="  Java   distributed\nsystems\tAWS  ")
        self.assertEqual(cache_key_for_job(_job(), _PREFS),
                         cache_key_for_job(edited, _PREFS))

    def test_case_only_company_edit_keeps_key(self):
        self.assertEqual(cache_key_for_job(_job(), _PREFS),
                         cache_key_for_job(_job(company="examplecloud"), _PREFS))

    def test_skills_list_order_keeps_key(self):
        prefs = dict(_PREFS, skills=["Kafka", "Java"])
        self.assertEqual(cache_key_for_job(_job(), _PREFS),
                         cache_key_for_job(_job(), prefs))

    def test_integral_float_salary_keeps_key(self):
        self.assertEqual(cache_key_for_job(_job(), _PREFS),
                         cache_key_for_job(_job(base_salary_usd=180000.0), _PREFS))

    def test_non_scoring_prefs_change_keeps_key(self):
        # The scorer never reads these prefs fields, so changing them
        # must NOT bust the cache -- otherwise every harmless prefs
        # edit would re-pay for every verdict.
        prefs = dict(_PREFS,
                     deprioritize_companies=["Amazon"],
                     target_roles=["SDE2"],
                     needs_sponsorship=True,
                     other_locations_ok=False)
        self.assertEqual(cache_key_for_job(_job(), _PREFS),
                         cache_key_for_job(_job(), prefs))

    def test_snapshot_excludes_non_scoring_fields(self):
        # The snapshot itself is the boundary: only scoring inputs in.
        snap = scoring_inputs_snapshot(_job(), _PREFS)
        self.assertNotIn("deprioritize_companies", snap["prefs"])
        self.assertNotIn("target_roles", snap["prefs"])
        self.assertNotIn("needs_sponsorship", snap["prefs"])
        self.assertNotIn("fetched_at", snap["job"])
        self.assertEqual(sorted(snap["job"]),
                         sorted(["company", "title", "location", "url",
                                 "description", "base_salary_usd",
                                 "years_required", "role_type"]))


class TestSalaryEditRescoresIntegration(unittest.TestCase):
    """The 2026-12-08 exercise, answered end-to-end: salary $180k ->
    $140k must re-score (not serve the cached verdict) and the new
    verdict must flip to no_match via the hard salary floor."""

    def test_salary_drop_rescores_and_flips_verdict(self):
        calls = {"n": 0}
        cache = ResultCache(capacity=10, ttl_seconds=3600)
        # A long, evidence-rich JD so confidence clears 0.7 (short JD
        # + no sponsorship mention would land at 0.65 -> needs_review
        # by design, and the verdict would not be "match" to flip from).
        rich = _job(description="Java distributed systems AWS, Kafka event "
                                "streaming, REST API design. Sponsorship "
                                "available for work authorization.")
        r1, hit1 = cached_score_job(rich, _PREFS,
                                    _counting_scorer(calls), cache, now=1000.0)
        self.assertFalse(hit1)
        self.assertEqual(r1.verdict, "match")
        r2, hit2 = cached_score_job(rich, _PREFS,
                                    _counting_scorer(calls), cache, now=1001.0)
        self.assertTrue(hit2)  # unchanged input: still a hit
        self.assertEqual(calls["n"], 1)
        r3, hit3 = cached_score_job(dict(rich, base_salary_usd=140000), _PREFS,
                                    _counting_scorer(calls), cache, now=1002.0)
        self.assertFalse(hit3)  # salary changed (and ONLY salary): re-scored
        # The re-score itself was FREE: the hard salary floor decided
        # no_match before the scorer (LLM) ever ran -- that is exactly
        # why milestone 3 puts hard rules first. So calls stays 1.
        self.assertEqual(calls["n"], 1)
        self.assertEqual(r3.verdict, "no_match")
        self.assertEqual(r3.hard_filter_failed, "min_base_usd")

    def test_non_scoring_prefs_edit_still_hits(self):
        calls = {"n": 0}
        cache = ResultCache(capacity=10, ttl_seconds=3600)
        cached_score_job(_job(), _PREFS, _counting_scorer(calls), cache, now=1000.0)
        prefs = dict(_PREFS, deprioritize_companies=["Amazon"])
        _, hit = cached_score_job(_job(), prefs,
                                  _counting_scorer(calls), cache, now=1001.0)
        self.assertTrue(hit)  # harmless prefs edit: no re-score, no waste
        self.assertEqual(calls["n"], 1)


class TestLegacyKeyNeverHits(unittest.TestCase):
    """Iteration-32 entries (key hashed only the description) sit in
    the persisted file with the same three-segment shape, but they
    must never match a new key: they load, sit unused, and expire
    by TTL. No migration is written -- they are derived data."""

    def test_old_format_key_is_a_miss(self):
        from job_agent.scoring import MatchResult
        cache = ResultCache(capacity=10, ttl_seconds=3600)
        old_key = f"sample:101|heuristic-v1|sha1:deadbeefcafe"
        cache.put(old_key,
                  MatchResult(verdict="match", confidence=0.9,
                              reasons=["old entry"], hard_filter_failed=None),
                  now=1000.0)
        calls = {"n": 0}
        result, hit = cached_score_job(_job(), _PREFS,
                                       _counting_scorer(calls), cache, now=1001.0)
        self.assertFalse(hit)  # the old entry is invisible to the new key
        self.assertEqual(calls["n"], 1)
        self.assertEqual(len(cache), 2)  # old entry still there, expires by TTL


if __name__ == "__main__":
    unittest.main()
