"""Tests for iteration 30: result cache (LRU + TTL)."""
import unittest

from job_agent.cache import (
    DEFAULT_SCORER_VERSION,
    ResultCache,
    cache_key_for_job,
    cached_score_job,
    format_cache_stats,
)
from job_agent.scoring import heuristic_scorer


def _job(job_id, company="ExampleCloud"):
    return {"id": job_id, "company": company, "title": "Backend Engineer",
            "location": "Seattle, WA",
            "description": "Java distributed systems AWS",
            "base_salary_usd": 180000}


_PREFS = {"excluded_companies": ["Microsoft"], "min_base_salary_usd": 150000}


class TestResultCacheBasics(unittest.TestCase):
    def test_put_get_roundtrip(self):
        c = ResultCache(capacity=10, ttl_seconds=60)
        c.put("a", "verdict-a", now=1000.0)
        self.assertEqual(c.get("a", now=1001.0), "verdict-a")
        self.assertEqual(len(c), 1)

    def test_miss_on_unknown_key(self):
        c = ResultCache(capacity=10, ttl_seconds=60)
        self.assertIsNone(c.get("nope", now=1000.0))
        self.assertEqual((c.hits, c.misses), (0, 1))

    def test_capacity_below_one_rejected(self):
        with self.assertRaises(ValueError):
            ResultCache(capacity=0)
        with self.assertRaises(ValueError):
            ResultCache(ttl_seconds=-1)

    def test_overwrite_same_key_keeps_size_one(self):
        c = ResultCache(capacity=10, ttl_seconds=60)
        c.put("a", "v1", now=1000.0)
        c.put("a", "v2", now=1001.0)
        self.assertEqual(len(c), 1)
        self.assertEqual(c.get("a", now=1002.0), "v2")


class TestLRUEviction(unittest.TestCase):
    def test_evicts_least_recently_used(self):
        c = ResultCache(capacity=2, ttl_seconds=3600)
        c.put("a", 1, now=1000.0)
        c.put("b", 2, now=1001.0)
        c.get("a", now=1002.0)  # touch a: b becomes the LRU entry
        c.put("c", 3, now=1003.0)
        self.assertIsNone(c.get("b", now=1004.0))  # evicted
        self.assertEqual(c.get("a", now=1004.0), 1)  # survived: touched
        self.assertEqual(c.get("c", now=1004.0), 3)
        self.assertEqual(c.evictions, 1)

    def test_put_without_touch_evicts_oldest_inserted(self):
        c = ResultCache(capacity=2, ttl_seconds=3600)
        c.put("a", 1, now=1000.0)
        c.put("b", 2, now=1001.0)
        c.put("c", 3, now=1002.0)  # nobody touched a: a goes
        self.assertIsNone(c.get("a", now=1003.0))
        self.assertEqual(c.evictions, 1)


class TestTTLExpiry(unittest.TestCase):
    def test_expired_entry_is_a_miss_and_dropped(self):
        c = ResultCache(capacity=10, ttl_seconds=60)
        c.put("a", "v", now=1000.0)
        self.assertIsNone(c.get("a", now=1061.0))  # 61s > 60s TTL
        self.assertEqual(c.expired, 1)
        self.assertEqual(len(c), 0)

    def test_exactly_at_ttl_still_a_hit(self):
        c = ResultCache(capacity=10, ttl_seconds=60)
        c.put("a", "v", now=1000.0)
        self.assertEqual(c.get("a", now=1060.0), "v")  # boundary: > TTL expires

    def test_zero_ttl_expires_on_next_tick(self):
        c = ResultCache(capacity=10, ttl_seconds=0)
        c.put("a", "v", now=1000.0)
        self.assertIsNone(c.get("a", now=1000.5))


class TestCacheKey(unittest.TestCase):
    def test_same_job_same_key(self):
        self.assertEqual(cache_key_for_job(_job("sample:101")),
                         cache_key_for_job(_job("sample:101")))

    def test_scorer_version_busts_old_entries(self):
        k1 = cache_key_for_job(_job("sample:101"), scorer_version="heuristic-v1")
        k2 = cache_key_for_job(_job("sample:101"), scorer_version="llm-v2")
        self.assertNotEqual(k1, k2)
        # Key shape (iteration 33): {job_id}|{scorer_version}|{inputs_hash}
        self.assertIn("|heuristic-v1|", k1)

    def test_job_without_id_falls_back_to_fingerprint(self):
        job = {"company": "ExampleCloud", "title": "Backend Engineer",
               "location": "Seattle, WA", "url": "https://example.com/jobs/101"}
        key = cache_key_for_job(job)
        self.assertTrue(key.startswith("unknown:sha1:"))
        self.assertIn(f"|{DEFAULT_SCORER_VERSION}|", key)
        # No description on the record: the inputs hash still covers the
        # (empty) description, so the key is stable -- it just no longer
        # carries a literal "nodesc" marker (iteration 33 snapshot).


class TestCachedScoreJob(unittest.TestCase):
    def test_second_score_of_same_job_is_cached(self):
        calls = {"n": 0}

        def counting(job, prefs):
            calls["n"] += 1
            return heuristic_scorer(job, prefs)

        cache = ResultCache(capacity=10, ttl_seconds=3600)
        r1, hit1 = cached_score_job(_job("sample:101"), _PREFS, counting, cache, now=1000.0)
        r2, hit2 = cached_score_job(_job("sample:101"), _PREFS, counting, cache, now=1001.0)
        self.assertFalse(hit1)
        self.assertTrue(hit2)
        self.assertEqual(calls["n"], 1)  # scorer ran once, not twice
        self.assertEqual(r1.verdict, r2.verdict)

    def test_different_job_is_a_miss(self):
        calls = {"n": 0}

        def counting(job, prefs):
            calls["n"] += 1
            return heuristic_scorer(job, prefs)

        cache = ResultCache(capacity=10, ttl_seconds=3600)
        cached_score_job(_job("sample:101"), _PREFS, counting, cache, now=1000.0)
        cached_score_job(_job("sample:102"), _PREFS, counting, cache, now=1001.0)
        self.assertEqual(calls["n"], 2)

    def test_expired_verdict_is_rescored(self):
        calls = {"n": 0}

        def counting(job, prefs):
            calls["n"] += 1
            return heuristic_scorer(job, prefs)

        cache = ResultCache(capacity=10, ttl_seconds=60)
        cached_score_job(_job("sample:101"), _PREFS, counting, cache, now=1000.0)
        _, hit = cached_score_job(_job("sample:101"), _PREFS, counting, cache, now=1061.0)
        self.assertFalse(hit)
        self.assertEqual(calls["n"], 2)

    def test_scorer_version_change_rescores(self):
        calls = {"n": 0}

        def counting(job, prefs):
            calls["n"] += 1
            return heuristic_scorer(job, prefs)

        cache = ResultCache(capacity=10, ttl_seconds=3600)
        cached_score_job(_job("sample:101"), _PREFS, counting, cache,
                         scorer_version="heuristic-v1", now=1000.0)
        _, hit = cached_score_job(_job("sample:101"), _PREFS, counting, cache,
                                  scorer_version="llm-v2", now=1001.0)
        self.assertFalse(hit)
        self.assertEqual(calls["n"], 2)


class TestStats(unittest.TestCase):
    def test_hit_rate_math(self):
        c = ResultCache(capacity=10, ttl_seconds=3600)
        c.put("a", 1, now=1000.0)
        c.get("a", now=1001.0)   # hit
        c.get("a", now=1002.0)   # hit
        c.get("zzz", now=1003.0)  # miss
        s = c.stats()
        self.assertEqual((s["hits"], s["misses"]), (2, 1))
        self.assertAlmostEqual(s["hit_rate"], 0.667)
        self.assertEqual(s["calls_saved"], 2)
        self.assertEqual(s["est_usd_saved"], round(2 * 0.011, 4))

    def test_empty_cache_hit_rate_is_zero_not_nan(self):
        self.assertEqual(ResultCache().stats()["hit_rate"], 0.0)

    def test_format_cache_stats_is_one_line(self):
        c = ResultCache(capacity=10, ttl_seconds=3600)
        c.put("a", 1, now=1000.0)
        c.get("a", now=1001.0)
        line = format_cache_stats(c.stats())
        self.assertNotIn("\n", line)
        self.assertIn("命中率 100.0%", line)


if __name__ == "__main__":
    unittest.main()
