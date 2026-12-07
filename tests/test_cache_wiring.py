"""Iteration 31 tests: the cache is wired into the score_jobs tool.

The iteration-30 tests proved ResultCache works in isolation. These
tests prove the WIRING: the tool reuses one shared instance across
calls (so the second run actually hits), the eval path deliberately
bypasses the cache, and the cache_stats tool can look at / clear it.
"""
import unittest

from job_agent import cache as cache_mod
from job_agent.agent import _mock_decide, run_mock
from job_agent.cache import ResultCache, cached_score_job
from job_agent.tools import cache_stats, score_jobs


class TestSharedCache(unittest.TestCase):
    def setUp(self):
        cache_mod.reset_shared_cache()

    def test_shared_cache_is_singleton(self):
        self.assertIs(cache_mod.get_shared_cache(),
                      cache_mod.get_shared_cache())

    def test_reset_gives_fresh_empty_cache(self):
        c = cache_mod.get_shared_cache()
        c.put("k", "v")
        self.assertEqual(len(c), 1)
        fresh = cache_mod.reset_shared_cache()
        self.assertEqual(len(fresh), 0)
        self.assertEqual(fresh.hits, 0)
        self.assertEqual(fresh.misses, 0)
        self.assertIs(cache_mod.get_shared_cache(), fresh)

    def test_clear_drops_entries_keeps_counters(self):
        c = ResultCache()
        c.put("a", 1)
        c.put("b", 2)
        c.get("a")  # one hit on the counter
        dropped = c.clear()
        self.assertEqual(dropped, 2)
        self.assertEqual(len(c), 0)
        self.assertEqual(c.hits, 1)      # counters survive the clear
        self.assertIsNone(c.get("a"))    # but the entry is really gone


class TestScoreJobsWiredToCache(unittest.TestCase):
    def setUp(self):
        cache_mod.reset_shared_cache()

    def test_first_store_run_all_miss_second_all_hit(self):
        first = score_jobs("store")
        self.assertEqual(first["cached"], 0)
        self.assertTrue(all(not r["cached"] for r in first["rows"]))
        self.assertEqual(first["cache"]["misses"], len(first["rows"]))
        second = score_jobs("store")
        self.assertEqual(second["cached"], len(second["rows"]))
        self.assertTrue(all(r["cached"] for r in second["rows"]))
        self.assertEqual(second["cache"]["hits"], len(second["rows"]))
        # 3 misses + 3 hits -> hit rate exactly 0.5
        self.assertEqual(second["cache"]["hit_rate"], 0.5)

    def test_cached_verdict_equals_fresh_verdict(self):
        first = score_jobs("store")
        second = score_jobs("store")
        for r1, r2 in zip(first["rows"], second["rows"]):
            self.assertEqual(r1["id"], r2["id"])
            self.assertEqual(r1["verdict"], r2["verdict"])
            self.assertEqual(r1["confidence"], r2["confidence"])

    def test_eval_path_bypasses_shared_cache(self):
        before = cache_mod.get_shared_cache().stats()
        report = score_jobs("eval")
        self.assertEqual(report["accuracy"], 1.0)  # scorer still 10/10
        after = cache_mod.get_shared_cache().stats()
        self.assertEqual(before, after)  # eval must not touch the cache

    def test_clear_then_store_run_misses_again(self):
        score_jobs("store")
        cleared = cache_stats("clear")
        self.assertEqual(cleared["dropped"], 3)
        self.assertEqual(cleared["cache"]["size"], 0)
        again = score_jobs("store")
        self.assertEqual(again["cached"], 0)
        self.assertTrue(all(not r["cached"] for r in again["rows"]))

    def test_scorer_version_busts_shared_cache(self):
        from job_agent.scoring import heuristic_scorer

        prefs = {"excluded_companies": [], "min_base_salary_usd": 150000}
        job = {"id": "sample:101", "company": "ExampleCloud",
               "title": "Backend Engineer", "location": "Seattle, WA",
               "description": "Java distributed systems AWS",
               "base_salary_usd": 180000}
        shared = cache_mod.get_shared_cache()
        _, hit1 = cached_score_job(job, prefs, heuristic_scorer, shared)
        _, hit2 = cached_score_job(job, prefs, heuristic_scorer, shared)
        self.assertFalse(hit1)
        self.assertTrue(hit2)
        # Same job, new scorer version -> miss on purpose, old verdict
        # from the retired scorer must never be served.
        _, hit3 = cached_score_job(job, prefs, heuristic_scorer, shared,
                                   scorer_version="heuristic-v2")
        self.assertFalse(hit3)


class TestCacheStatsTool(unittest.TestCase):
    def setUp(self):
        cache_mod.reset_shared_cache()

    def test_stats_action_is_read_only(self):
        score_jobs("store")
        stats = cache_stats("stats")
        self.assertEqual(stats["action"], "stats")
        self.assertEqual(stats["cache"]["misses"], 3)
        self.assertIn("命中率", stats["summary"])
        # A stats call must not change the cache at all.
        self.assertEqual(cache_stats("stats")["cache"],
                         stats["cache"])

    def test_clear_action_keeps_counters(self):
        score_jobs("store")
        cleared = cache_stats("clear")
        self.assertEqual(cleared["cache"]["misses"], 3)  # history kept
        self.assertEqual(cleared["cache"]["size"], 0)

    def test_unknown_action_raises(self):
        with self.assertRaises(ValueError):
            cache_stats("explode")


class TestMockRouting(unittest.TestCase):
    def test_cache_question_routes_to_cache_stats(self):
        name, args = _mock_decide("缓存命中率怎么样？")
        self.assertEqual((name, args), ("cache_stats", {"action": "stats"}))

    def test_clear_cache_question_routes_to_clear(self):
        name, args = _mock_decide("帮我清空缓存")
        self.assertEqual((name, args), ("cache_stats", {"action": "clear"}))

    def test_run_mock_cache_question(self):
        out = run_mock("缓存命中率怎么样？")
        self.assertIn("cache_stats", out)


if __name__ == "__main__":
    unittest.main()
