"""Iteration 35 tests: the semantic layer is wired into score_jobs('store').

What these tests prove, beyond iteration 34 (semantic lookup in
isolation):
* the TOOL scores through exact -> semantic -> fresh: the first run
  over a store is all "fresh", the second run is all "exact", and a
  reworded repost of the same job comes back "semantic" -- with the
  scorer never re-running on either kind of hit
* each row carries kind + similarity (None on fresh: fresh means "we
  scored", not "similarity was 0"), and the reply carries a "kinds"
  counter plus the combined three-level cache stats
* the decisive-flags guard still refuses the trap THROUGH the tool:
  a repost that drops the sponsorship sentence is re-scored, not
  served the old 0.95
* the eval path still bypasses every cache, semantic included
* the semantic index survives a restart through the tool (persist ->
  reload -> reworded repost still semantic)
* cache_stats only reports a semantic block once score_jobs has built
  the shared wrapper (asking must not create state), and the re-wrap
  guard means reset_shared_cache() cannot leave the tool scoring
  against a dead cache
* hermetic: the store is mocked and the cache file lives in a temp
  dir, so these tests never touch data/jobs.json or data/cache.json
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from job_agent import cache as cache_mod
from job_agent import semantic_cache as sem_mod
from job_agent.tools import cache_stats, score_jobs

BASE_DESC = ("We are looking for a backend engineer to build distributed "
             "systems in Java on AWS with Kafka event streaming and REST "
             "API design. Sponsorship available for work authorization.")
REWORDED_DESC = ("Backend engineer to develop distributed systems using Java "
                 "on AWS, with event streaming via Kafka and REST API design. "
                 "Sponsorship available for work authorization.")
NO_SPONSOR_DESC = ("We are looking for a backend engineer to build distributed "
                   "systems in Java on AWS with Kafka event streaming and REST "
                   "API design.")


def _job(job_id, description):
    # A company name that cannot collide with the real store, so a test
    # entry can never semantically match a real job (or vice versa).
    return {"id": job_id, "company": "SemCacheTestCo",
            "title": "Backend Engineer", "location": "Seattle, WA",
            "description": description, "base_salary_usd": 180000,
            "years_required": 3}


class TestSemanticToolBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_path = Path(self.tmp.name) / "cache.json"
        self._path_patch = mock.patch.object(
            cache_mod, "DEFAULT_CACHE_PATH", self.cache_path)
        self._path_patch.start()
        cache_mod.reset_shared_cache()
        # Drop the wrapper WITHOUT creating one: reset_shared_semantic_cache()
        # would build it, and this class tests that a read-only stats call
        # does not create state.
        sem_mod._SHARED_SEMANTIC_CACHE = None
        self._store_patch = mock.patch("job_agent.jobs.load_store")
        self.mock_store = self._store_patch.start()
        self.mock_store.return_value = [_job("sample:301", BASE_DESC)]

    def tearDown(self):
        self._store_patch.stop()
        self._path_patch.stop()
        cache_mod.reset_shared_cache()
        sem_mod._SHARED_SEMANTIC_CACHE = None
        self.tmp.cleanup()


class TestThreeLevelTool(TestSemanticToolBase):
    def test_first_run_fresh_second_exact(self):
        first = score_jobs("store")
        self.assertEqual(first["kinds"], {"fresh": 1})
        row = first["rows"][0]
        self.assertEqual(row["kind"], "fresh")
        self.assertIsNone(row["similarity"])
        self.assertFalse(row["cached"])
        self.assertEqual(row["verdict"], "match")
        self.assertEqual(first["cache"]["misses"], 1)
        self.assertEqual(first["cache"]["calls_saved"], 0)

        second = score_jobs("store")
        self.assertEqual(second["kinds"], {"exact": 1})
        row = second["rows"][0]
        self.assertEqual(row["kind"], "exact")
        self.assertEqual(row["similarity"], 1.0)
        self.assertTrue(row["cached"])
        self.assertEqual(row["verdict"], first["rows"][0]["verdict"])
        self.assertEqual(row["confidence"], first["rows"][0]["confidence"])
        # 1 miss + 1 exact hit -> hit rate exactly 0.5, one call saved.
        self.assertEqual(second["cache"]["exact_hits"], 1)
        self.assertEqual(second["cache"]["hits"], 1)
        self.assertEqual(second["cache"]["hit_rate"], 0.5)
        self.assertEqual(second["cache"]["calls_saved"], 1)
        self.assertEqual(second["cache"]["est_usd_saved"], 0.011)

    def test_reworded_repost_is_semantic_hit(self):
        first = score_jobs("store")
        base_row = first["rows"][0]
        # A repost: new id (new exact key), same company, JD reworded.
        self.mock_store.return_value = [_job("sample:302", REWORDED_DESC)]
        second = score_jobs("store")
        self.assertEqual(second["kinds"], {"semantic": 1})
        row = second["rows"][0]
        self.assertEqual(row["kind"], "semantic")
        self.assertGreaterEqual(row["similarity"], 0.90)
        self.assertTrue(row["cached"])
        # Same verdict AND confidence as the original -- no re-score.
        self.assertEqual(row["verdict"], base_row["verdict"])
        self.assertEqual(row["confidence"], base_row["confidence"])
        self.assertEqual(second["cache"]["semantic_hits"], 1)
        self.assertEqual(second["cache"]["semantic_share"], 1.0)
        self.assertEqual(second["cache"]["calls_saved"], 1)

    def test_sponsorship_dropped_repost_is_fresh(self):
        first = score_jobs("store")
        base_conf = first["rows"][0]["confidence"]
        self.mock_store.return_value = [_job("sample:303", NO_SPONSOR_DESC)]
        second = score_jobs("store")
        self.assertEqual(second["kinds"], {"fresh": 1})
        row = second["rows"][0]
        self.assertEqual(row["kind"], "fresh")
        self.assertIsNone(row["similarity"])
        self.assertFalse(row["cached"])
        # Re-scored, not served the old confidence: sponsorship is
        # worth +0.15 in the scorer, and the reworded JD lost it.
        self.assertLess(row["confidence"], base_conf)

    def test_eval_path_still_bypasses_semantic_cache(self):
        score_jobs("store")
        before = sem_mod.get_shared_semantic_cache().combined_stats()
        report = score_jobs("eval")
        self.assertEqual(report["accuracy"], 1.0)
        after = sem_mod.get_shared_semantic_cache().combined_stats()
        self.assertEqual(before, after)

    def test_semantic_index_survives_restart(self):
        score_jobs("store")  # persists (meta rides in cache.json)
        cache_mod.reload_shared_cache()
        sem_mod.reset_shared_semantic_cache()
        self.mock_store.return_value = [_job("sample:302", REWORDED_DESC)]
        second = score_jobs("store")
        self.assertEqual(second["kinds"], {"semantic": 1})
        self.assertGreaterEqual(second["rows"][0]["similarity"], 0.90)

    def test_rewrap_guard_after_reset(self):
        score_jobs("store")
        cache_mod.reset_shared_cache()  # new empty underlying instance
        second = score_jobs("store")
        # The wrapper must follow the new instance: no stale hit from
        # the dead cache, the job is scored fresh again.
        self.assertEqual(second["kinds"], {"fresh": 1})
        self.assertEqual(second["cache"]["misses"], 1)


class TestCacheStatsSemanticBlock(TestSemanticToolBase):
    def test_no_semantic_block_before_any_store_run(self):
        reply = cache_stats("stats")
        self.assertNotIn("semantic", reply)

    def test_semantic_block_after_store_run(self):
        score_jobs("store")
        score_jobs("store")  # one exact hit
        reply = cache_stats("stats")
        self.assertIn("semantic", reply)
        self.assertEqual(reply["semantic"]["exact_hits"], 1)
        self.assertEqual(reply["semantic"]["misses"], 1)
        self.assertIn("语义命中", reply["summary"])
