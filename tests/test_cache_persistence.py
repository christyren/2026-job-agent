"""Iteration 32 tests: the result cache persists to disk (durable cache).

What these tests prove, beyond iteration 30-31:
* save -> load round-trips verdicts (and LRU order) across a "restart"
* the load is defensive: missing file / corrupt JSON / wrong format /
  malformed entries never crash the program -- they load empty or skip
  the bad entry and SAY SO in the report
* entries already past TTL are dropped at load time, capacity is
  enforced on load, and the save itself is atomic (temp file + rename,
  no .tmp left behind)
* the 2026-12-07 review question, answered in code: a one-word JD edit
  changes the cache key (description hash), so the job is re-scored
  instead of being served the stale verdict
* the shared cache survives a process restart via the persisted file,
  and cache_stats('clear') deletes the file too, so cleared entries
  cannot resurrect
"""
import json
import tempfile
import unittest
from pathlib import Path

from job_agent import cache as cache_mod
from job_agent.cache import (
    ResultCache, cached_score_job, cache_key_for_job,
)
from job_agent.scoring import MatchResult, heuristic_scorer
from job_agent.tools import cache_stats, score_jobs


def _result(verdict="match", confidence=0.9):
    return MatchResult(verdict=verdict, confidence=confidence,
                       reasons=["test"], hard_filter_failed=None)


def _job(job_id, description="Java distributed systems AWS"):
    return {"id": job_id, "company": "ExampleCloud",
            "title": "Backend Engineer", "location": "Seattle, WA",
            "description": description, "base_salary_usd": 180000}


class TestSaveLoadRoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "cache.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_preserves_verdict_and_timestamp(self):
        c = ResultCache(capacity=10, ttl_seconds=3600)
        c.put("k1", _result("match", 0.95), now=1000.0)
        c.put("k2", _result("no_match", 1.0), now=1001.0)
        c.save(self.path)
        reloaded, report = ResultCache.load(self.path, now=1002.0)
        self.assertEqual(report["loaded"], 2)
        self.assertEqual(report["dropped_expired"], 0)
        self.assertEqual(report["dropped_invalid"], 0)
        got = reloaded.get("k1", now=1002.0)
        self.assertIsNotNone(got)
        self.assertEqual(got.verdict, "match")
        self.assertEqual(got.confidence, 0.95)
        self.assertEqual(got.reasons, ["test"])
        self.assertEqual(reloaded._entries["k1"].stored_at, 1000.0)
        self.assertEqual(reloaded.get("k2", now=1002.0).verdict, "no_match")

    def test_lru_order_survives_reload(self):
        c = ResultCache(capacity=2, ttl_seconds=3600)
        c.put("a", _result(), now=1000.0)
        c.put("b", _result(), now=1001.0)
        c.put("c", _result(), now=1002.0)  # evicts a
        c.save(self.path)
        reloaded, _ = ResultCache.load(self.path, now=1003.0)
        self.assertEqual(list(reloaded._entries), ["b", "c"])
        reloaded.put("d", _result(), now=1004.0)  # capacity 2: evicts b, not c
        self.assertEqual(list(reloaded._entries), ["c", "d"])

    def test_save_is_atomic_no_tmp_left_behind(self):
        c = ResultCache(capacity=10, ttl_seconds=3600)
        c.put("k1", _result(), now=1000.0)
        c.save(self.path)
        self.assertEqual(list(Path(self.tmp.name).glob("*.tmp")), [])
        with open(self.path, encoding="utf-8") as f:
            payload = json.load(f)  # parses: never a half-written file
        self.assertEqual(payload["format"], "job-agent-cache/v1")
        self.assertEqual(len(payload["entries"]), 1)

    def test_metadata_capacity_used_when_not_overridden(self):
        c = ResultCache(capacity=2, ttl_seconds=60)
        c.put("a", _result(), now=1000.0)
        c.save(self.path)
        reloaded, _ = ResultCache.load(self.path, now=1001.0)
        self.assertEqual(reloaded.capacity, 2)
        self.assertEqual(reloaded.ttl_seconds, 60)

    def test_expired_entries_dropped_on_load(self):
        c = ResultCache(capacity=10, ttl_seconds=60)
        c.put("old", _result(), now=1000.0)
        c.put("fresh", _result(), now=2000.0)
        c.save(self.path)
        reloaded, report = ResultCache.load(self.path, now=2050.0)
        self.assertEqual(report["loaded"], 1)
        self.assertEqual(report["dropped_expired"], 1)
        self.assertEqual(reloaded.expired, 1)
        self.assertIsNone(reloaded.get("old", now=2050.0))
        self.assertIsNotNone(reloaded.get("fresh", now=2050.0))

    def test_capacity_enforced_on_load(self):
        c = ResultCache(capacity=10, ttl_seconds=3600)
        for key in ("a", "b", "c"):
            c.put(key, _result(), now=1000.0)
        c.save(self.path)
        reloaded, _ = ResultCache.load(self.path, capacity=2, now=1001.0)
        self.assertEqual(len(reloaded), 2)
        self.assertEqual(list(reloaded._entries), ["b", "c"])  # oldest dropped


class TestDefensiveLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "cache.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_loads_empty_no_crash(self):
        reloaded, report = ResultCache.load(self.path, now=1000.0)
        self.assertEqual(len(reloaded), 0)
        self.assertEqual(report["loaded"], 0)
        self.assertEqual(report["errors"], [])

    def test_corrupt_json_loads_empty_with_error(self):
        self.path.write_text("{not json at all", encoding="utf-8")
        reloaded, report = ResultCache.load(self.path, now=1000.0)
        self.assertEqual(len(reloaded), 0)
        self.assertEqual(report["loaded"], 0)
        self.assertTrue(report["errors"])  # the failure is recorded, not hidden

    def test_wrong_format_loads_empty_with_error(self):
        self.path.write_text(json.dumps({"format": "something-else/v9",
                                         "entries": []}), encoding="utf-8")
        reloaded, report = ResultCache.load(self.path, now=1000.0)
        self.assertEqual(len(reloaded), 0)
        self.assertTrue(report["errors"])

    def test_malformed_entry_skipped_good_ones_kept(self):
        payload = {"format": "job-agent-cache/v1", "capacity": 10,
                   "ttl_seconds": 3600, "saved_at": 1000.0,
                   "entries": [
                       {"key": "bad", "value": {"verdict": "maybe",
                        "confidence": 0.9, "reasons": [],
                        "hard_filter_failed": None}, "stored_at": 1000.0},
                       {"key": "good", "value": {"verdict": "match",
                        "confidence": 0.9, "reasons": ["ok"],
                        "hard_filter_failed": None}, "stored_at": 1000.0},
                   ]}
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        reloaded, report = ResultCache.load(self.path, now=1001.0)
        self.assertEqual(report["loaded"], 1)
        self.assertEqual(report["dropped_invalid"], 1)
        self.assertIsNone(reloaded.get("bad", now=1001.0))
        self.assertEqual(reloaded.get("good", now=1001.0).verdict, "match")


class TestDescriptionHashKey(unittest.TestCase):
    def test_one_word_jd_change_busts_key(self):
        # The 2026-12-07 review question, answered in code: the old key
        # ({job_id}|{scorer_version}) could not see a JD edit, because
        # the milestone-2 fingerprint does not cover the description.
        k1 = cache_key_for_job(_job("sample:101", "Java distributed systems AWS"))
        k2 = cache_key_for_job(_job("sample:101", "Java distributed systems Kafka"))
        self.assertNotEqual(k1, k2)

    def test_same_description_same_key(self):
        job = _job("sample:101")
        self.assertEqual(cache_key_for_job(job), cache_key_for_job(job))

    def test_no_description_is_stable(self):
        job = {"id": "sample:101", "company": "ExampleCloud",
               "title": "Backend Engineer", "location": "Seattle, WA"}
        self.assertEqual(cache_key_for_job(job), cache_key_for_job(job))
        # No description on the record: the inputs hash covers the empty
        # description, so the key is stable (iteration 33: no literal
        # "nodesc" marker any more -- the snapshot hashes "" as-is).

    def test_jd_edit_rescores_integration(self):
        prefs = {"excluded_companies": ["Microsoft"],
                 "min_base_salary_usd": 150000}
        calls = {"n": 0}

        def counting_scorer(job, prefs):
            calls["n"] += 1
            return heuristic_scorer(job, prefs)

        cache = ResultCache(capacity=10, ttl_seconds=3600)
        job = _job("sample:101")
        _, hit1 = cached_score_job(job, prefs, counting_scorer, cache, now=1000.0)
        _, hit2 = cached_score_job(job, prefs, counting_scorer, cache, now=1001.0)
        self.assertFalse(hit1)
        self.assertTrue(hit2)   # same JD: served from cache
        self.assertEqual(calls["n"], 1)
        edited = dict(job, description="Java distributed systems Flink")
        _, hit3 = cached_score_job(edited, prefs, counting_scorer, cache, now=1002.0)
        self.assertFalse(hit3)  # JD changed: re-scored, old verdict not served
        self.assertEqual(calls["n"], 2)


class TestSharedCachePersistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "cache.json"
        cache_mod.reset_shared_cache()

    def tearDown(self):
        cache_mod.reset_shared_cache()
        self.tmp.cleanup()

    def test_shared_cache_survives_restart_via_file(self):
        prefs = {"excluded_companies": ["Microsoft"],
                 "min_base_salary_usd": 150000}
        calls = {"n": 0}

        def counting_scorer(job, prefs):
            calls["n"] += 1
            return heuristic_scorer(job, prefs)

        first = cache_mod.get_shared_cache(path=self.path)
        # Real clock here, not a fake one: the persisted stored_at must
        # be fresh when the "restarted" process loads it, or TTL would
        # (correctly) drop it as expired.
        cached_score_job(_job("sample:101"), prefs, counting_scorer, first)
        self.assertEqual(calls["n"], 1)
        cache_mod.persist_shared_cache(path=self.path)
        # Simulate a process restart: forget memory, re-load from disk.
        second = cache_mod.reload_shared_cache(path=self.path)
        _, hit = cached_score_job(_job("sample:101"), prefs, counting_scorer,
                                  second)
        self.assertTrue(hit)  # yesterday's verdict is still there
        self.assertEqual(calls["n"], 1)  # scorer never ran again

    def test_clear_deletes_persisted_file_too(self):
        # Clearing memory but leaving the file would resurrect every
        # entry on the next process start -- the two must clear together.
        cache = cache_mod.get_shared_cache()
        cache.put("k1", _result(), now=1000.0)
        cache_mod.persist_shared_cache()  # writes the real data/cache.json
        self.assertTrue(cache_mod.DEFAULT_CACHE_PATH.exists())
        report = cache_stats("clear")
        self.assertTrue(report["file_deleted"])
        self.assertFalse(cache_mod.DEFAULT_CACHE_PATH.exists())
        self.assertEqual(report["dropped"], 1)
        cache_mod.reset_shared_cache()  # fresh process: nothing resurrects
        self.assertEqual(len(cache_mod.get_shared_cache()), 0)

    def test_store_run_persists_and_next_process_hits(self):
        first = score_jobs("store")
        self.assertEqual(first["cached"], 0)
        self.assertTrue(cache_mod.DEFAULT_CACHE_PATH.exists())
        # Fresh process: forget memory, re-load from the persisted file.
        cache_mod.reload_shared_cache()
        second = score_jobs("store")
        self.assertEqual(second["cached"], len(second["rows"]))
        self.assertTrue(all(r["cached"] for r in second["rows"]))
        cache_stats("clear")  # leave no persisted file behind for other tests


if __name__ == "__main__":
    unittest.main()
