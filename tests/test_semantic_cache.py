"""Iteration 34 tests: semantic cache (TF vectors + cosine + guards)."""
import tempfile
import unittest
from pathlib import Path

from job_agent.cache import ResultCache
from job_agent.scoring import heuristic_scorer
from job_agent.semantic_cache import (
    DEFAULT_SEMANTIC_THRESHOLD,
    SemanticCache,
    cached_score_job_semantic,
    canonical_job_text,
    cosine_similarity,
    decisive_flags,
    nontext_snapshot,
    semantic_meta,
    skill_terms,
    tf_vector,
    tokenize,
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

REWORDED = dict(BASE, description=(
    "Backend engineer to develop distributed systems using Java on AWS, "
    "with event streaming via Kafka and REST API design. Sponsorship "
    "available for work authorization."))

# Iteration 37: heavily trimmed repost -- same decisive facts (Java,
# AWS, Kafka, REST API, sponsorship, long description), but so much
# wording changed that cosine lands in the warn band [0.85, 0.90).
TRIMMED = dict(BASE, description=(
    "Backend engineer, distributed systems, Java, AWS, Kafka event "
    "streaming, REST API design. Sponsorship available for work "
    "authorization. Join a small team building reliable backend "
    "services."))

# Same decisive facts again, but reworded so far (0.73) that it falls
# below even the warn floor -- a plain miss, not even interesting.
HEAVILY_REWORDED = dict(BASE, description=(
    "Backend engineer to develop distributed systems using Java on AWS, "
    "with event streaming via Kafka and REST API design. Sponsorship "
    "available for work authorization. You will own services end to "
    "end, mentor teammates, and ship reliable software for customers "
    "around the world."))

# Same words, but the sponsorship sentence is GONE -- the decisive fact
# changed while the text stayed ~0.91 similar.
NO_SPONSORSHIP = dict(BASE, description=(
    "We are looking for a backend engineer to build distributed "
    "systems in Java on AWS with Kafka event streaming and REST "
    "API design."))

FRONTEND = {
    "id": "sample:202", "company": "ExampleCloud",
    "title": "Frontend Engineer", "location": "Seattle, WA",
    "description": ("Frontend engineer to build user interfaces in React "
                    "and TypeScript with CSS design systems."),
    "base_salary_usd": 180000, "years_required": 3,
}


def _score(base_job, prefs, sem, now=1000.0):
    calls = {"n": 0}

    def counting(job, prefs):
        calls["n"] += 1
        return heuristic_scorer(job, prefs)

    result, kind, score = cached_score_job_semantic(
        base_job, prefs, counting, sem, now=now)
    return result, kind, score, calls["n"]


class TestTokenizeAndCosine(unittest.TestCase):
    def test_tokenize_lowercases_and_drops_stopwords(self):
        self.assertEqual(
            tokenize("We Are Looking For A Backend Engineer"),
            ["backend", "engineer"])

    def test_tokenize_empty(self):
        self.assertEqual(tokenize(""), [])
        self.assertEqual(tokenize("the and of"), [])

    def test_cosine_identical_is_one(self):
        v = tf_vector(canonical_job_text(BASE))
        self.assertAlmostEqual(cosine_similarity(v, v), 1.0)

    def test_cosine_disjoint_is_zero(self):
        self.assertEqual(cosine_similarity(
            tf_vector("java kafka backend"),
            tf_vector("react typescript frontend")), 0.0)

    def test_cosine_empty_is_zero_never_crashes(self):
        self.assertEqual(cosine_similarity({}, tf_vector("java")), 0.0)
        self.assertEqual(cosine_similarity(tf_vector("java"), {}), 0.0)

    def test_cosine_word_order_does_not_matter(self):
        self.assertAlmostEqual(
            cosine_similarity(tf_vector("java kafka aws"),
                              tf_vector("aws kafka java")), 1.0)


class TestSemanticLookup(unittest.TestCase):
    def setUp(self):
        self.sem = SemanticCache(threshold=0.90)
        self.t0 = 1000.0
        # Seed: score the base JD once (fresh).
        _, kind, _, _ = _score(BASE, PREFS, self.sem, now=self.t0)
        self.assertEqual(kind, "fresh")

    def test_exact_hit_still_wins(self):
        _, kind, score, calls = _score(BASE, PREFS, self.sem, now=self.t0 + 1)
        self.assertEqual(kind, "exact")
        self.assertEqual(score, 1.0)
        self.assertEqual(calls, 0)

    def test_reworded_jd_semantic_hit(self):
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(REWORDED)))
        self.assertGreaterEqual(sim, 0.90)  # the pair is built to clear it
        result, kind, score, calls = _score(REWORDED, PREFS, self.sem,
                                            now=self.t0 + 1)
        self.assertEqual(kind, "semantic")
        self.assertGreaterEqual(score, 0.90)
        self.assertEqual(result.verdict, "match")
        self.assertEqual(calls, 0)  # scorer never ran

    def test_sponsorship_dropped_refused_despite_high_similarity(self):
        """The trap: 0.91 similar, but a decisive fact changed."""
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(NO_SPONSORSHIP)))
        self.assertGreaterEqual(sim, 0.90)  # similarity alone would hit
        self.assertNotEqual(decisive_flags(BASE),
                            decisive_flags(NO_SPONSORSHIP))
        result, kind, score, calls = _score(NO_SPONSORSHIP, PREFS, self.sem,
                                            now=self.t0 + 1)
        self.assertEqual(kind, "fresh")  # flags guard refuses the hit
        self.assertEqual(calls, 1)       # re-scored, honestly
        self.assertEqual(result.confidence, 0.80)  # 0.95 -> 0.80

    def test_salary_change_refused(self):
        """Iteration 33's rule survives the semantic layer."""
        cheaper = dict(BASE, base_salary_usd=140000)
        result, kind, _, calls = _score(cheaper, PREFS, self.sem,
                                        now=self.t0 + 1)
        self.assertEqual(kind, "fresh")
        self.assertEqual(result.verdict, "no_match")
        # calls == 0, NOT 1: the hard rule (below the $150k floor)
        # decides no_match before the scorer ever runs -- the same
        # "re-score is free" behavior iteration 33 documented.
        self.assertEqual(calls, 0)

    def test_different_company_never_matches(self):
        other = dict(REWORDED, company="OtherCorp")
        _, kind, _, calls = _score(other, PREFS, self.sem, now=self.t0 + 1)
        self.assertEqual(kind, "fresh")
        self.assertEqual(calls, 1)

    def test_different_role_below_threshold(self):
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(FRONTEND)))
        self.assertLess(sim, 0.90)
        _, kind, _, calls = _score(FRONTEND, PREFS, self.sem, now=self.t0 + 1)
        self.assertEqual(kind, "fresh")
        self.assertEqual(calls, 1)

    def test_threshold_is_a_dial(self):
        """The same reworded pair hits at 0.90 and warns at 0.95.

        Iteration 37 changed this test's expectation on purpose: at
        threshold 0.95 the 0.914 pair used to be a plain fresh miss;
        now it lands in the warn band [0.85, 0.95) -- flagged, not
        served, and the scorer still runs (calls == 1).
        """
        sem_strict = SemanticCache(threshold=0.95)
        _score(BASE, PREFS, sem_strict, now=self.t0)
        _, kind, score, calls = _score(REWORDED, PREFS, sem_strict,
                                       now=self.t0 + 1)
        self.assertEqual(kind, "warn")
        self.assertGreaterEqual(score, 0.85)
        self.assertLess(score, 0.95)
        self.assertEqual(calls, 1)  # re-scored: a warn never serves

    def test_empty_description_never_semantic_hits(self):
        empty = dict(BASE, description="")
        _, kind, score, _ = _score(empty, PREFS, self.sem, now=self.t0 + 1)
        self.assertEqual(kind, "fresh")
        self.assertEqual(score, 0.0)

    def test_stats_split_exact_and_semantic(self):
        _score(BASE, PREFS, self.sem, now=self.t0 + 1)      # exact
        _score(REWORDED, PREFS, self.sem, now=self.t0 + 2)  # semantic
        _score(FRONTEND, PREFS, self.sem, now=self.t0 + 3)  # fresh
        stats = self.sem.stats()
        self.assertEqual(stats["exact_hits"], 1)
        self.assertEqual(stats["semantic_hits"], 1)
        # misses == 2: the FRONTEND miss here + the setUp seed (fresh).
        self.assertEqual(stats["misses"], 2)
        self.assertEqual(stats["hit_rate"], 0.5)
        self.assertEqual(stats["semantic_share"], 0.5)

    def test_invalid_threshold_rejected(self):
        with self.assertRaises(ValueError):
            SemanticCache(threshold=1.5)


class TestWarnBand(unittest.TestCase):
    """Iteration 37: similarities in [0.85, 0.90) are flagged, not served."""

    def setUp(self):
        self.sem = SemanticCache(threshold=0.90, warn_threshold=0.85)
        self.t0 = 1000.0
        _, kind, _, _ = _score(BASE, PREFS, self.sem, now=self.t0)
        self.assertEqual(kind, "fresh")

    def test_trimmed_repost_lands_in_warn_band(self):
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(TRIMMED)))
        self.assertGreaterEqual(sim, 0.85)
        self.assertLess(sim, 0.90)  # the pair is built to sit in the band
        self.assertEqual(decisive_flags(TRIMMED), decisive_flags(BASE))

    def test_warn_flags_candidate_but_does_not_serve_it(self):
        kind, cand, score = self.sem.lookup(TRIMMED, PREFS, now=self.t0 + 1)
        self.assertEqual(kind, "warn")
        self.assertGreaterEqual(score, 0.85)
        self.assertLess(score, 0.90)
        self.assertEqual(cand.verdict, "match")  # the candidate is visible...
        # ...but cached_score_job_semantic pays for a fresh score anyway:
        result, kind2, score2, calls = _score(TRIMMED, PREFS, self.sem,
                                              now=self.t0 + 2)
        self.assertEqual(kind2, "warn")
        self.assertEqual(score2, score)
        self.assertEqual(calls, 1)  # scorer ran: a warn costs like a miss
        self.assertEqual(result.verdict, "match")
        self.assertEqual(result.confidence, 0.95)  # fresh verdict, not borrowed
        # The fresh verdict is now stored: the same wording exact-hits.
        _, kind3, _, calls3 = _score(TRIMMED, PREFS, self.sem,
                                     now=self.t0 + 3)
        self.assertEqual(kind3, "exact")
        self.assertEqual(calls3, 0)

    def test_below_warn_floor_is_plain_miss(self):
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(HEAVILY_REWORDED)))
        self.assertLess(sim, 0.85)
        kind, cand, score = self.sem.lookup(HEAVILY_REWORDED, PREFS,
                                            now=self.t0 + 1)
        self.assertIsNone(kind)
        self.assertIsNone(cand)
        self.assertLess(score, 0.85)
        _, kind2, _, calls = _score(HEAVILY_REWORDED, PREFS, self.sem,
                                    now=self.t0 + 2)
        self.assertEqual(kind2, "fresh")
        self.assertEqual(calls, 1)

    def test_warn_still_requires_guards(self):
        """Same warn-band wording, but salary changed: plain miss, no warn."""
        cheaper = dict(TRIMMED, base_salary_usd=140000)
        kind, cand, score = self.sem.lookup(cheaper, PREFS, now=self.t0 + 1)
        self.assertIsNone(kind)  # non-text snapshot differs -> no candidate
        self.assertIsNone(cand)

    def test_invalid_warn_threshold_rejected(self):
        with self.assertRaises(ValueError):  # warn must be BELOW threshold
            SemanticCache(threshold=0.90, warn_threshold=0.90)
        with self.assertRaises(ValueError):  # warn above threshold
            SemanticCache(threshold=0.90, warn_threshold=0.95)
        with self.assertRaises(ValueError):  # warn below zero
            SemanticCache(threshold=0.90, warn_threshold=-0.1)

    def test_stats_count_warns_and_exclude_them_from_savings(self):
        _score(TRIMMED, PREFS, self.sem, now=self.t0 + 1)  # warn
        stats = self.sem.stats()
        self.assertEqual(stats["warns"], 1)
        self.assertEqual(stats["semantic_hits"], 0)
        self.assertEqual(stats["exact_hits"], 0)
        # misses == 1: only the setUp seed. A warn is NOT a miss and
        # NOT a hit -- it is a third outcome with its own counter.
        self.assertEqual(stats["misses"], 1)
        combined = self.sem.combined_stats()
        self.assertEqual(combined["calls_saved"], 0)  # warns save nothing


class TestSkillTerms(unittest.TestCase):
    def test_extraction_basics(self):
        self.assertEqual(skill_terms("Java and Kafka on AWS"),
                         frozenset({"java", "kafka", "aws"}))

    def test_javascript_is_not_java(self):
        """Whole-term match: the scorer's substring check has this bug,
        the guard does not inherit it."""
        self.assertEqual(skill_terms("javascript developer"),
                         frozenset({"javascript"}))
        self.assertNotIn("java", skill_terms("javascript developer"))

    def test_bare_go_matches_nothing(self):
        """'go' is deliberately not in the vocabulary: it matches
        ordinary English ('we are going to...')."""
        self.assertEqual(skill_terms("we are going to build systems"),
                         frozenset())

    def test_phrase_terms_match_whole(self):
        self.assertIn("rest api", skill_terms("REST API design"))
        self.assertIn("distributed systems",
                      skill_terms("build distributed systems"))

    def test_restful_api_is_not_rest_api(self):
        """Known over-refusal, pinned on purpose: a true synonym the
        vocabulary does not know is refused and re-scored. A miss
        costs one call; a false hit costs a wrong answer."""
        self.assertNotIn("rest api", skill_terms("RESTful API design"))

    def test_postgres_alias_canonicalizes(self):
        self.assertEqual(skill_terms("postgresql database"),
                         skill_terms("postgres database"))
        self.assertEqual(skill_terms("postgresql database"),
                         frozenset({"postgres"}))

    def test_csharp_matches(self):
        self.assertIn("c#", skill_terms("backend in C# and .NET"))


class TestSkillGuard(unittest.TestCase):
    def setUp(self):
        self.sem = SemanticCache(threshold=0.90)
        self.t0 = 1000.0
        _, kind, _, _ = _score(BASE, PREFS, self.sem, now=self.t0)
        self.assertEqual(kind, "fresh")

    def _swapped(self, old, new):
        return dict(BASE, description=BASE["description"].replace(old, new))

    def test_kafka_to_rabbitmq_refused_despite_high_similarity(self):
        """Iteration 35's exercise, closed in code: one skill word
        swapped, cosine ~0.97, still re-scored."""
        swapped = self._swapped("Kafka", "RabbitMQ")
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(swapped)))
        self.assertGreaterEqual(sim, 0.90)  # similarity alone would hit
        self.assertNotEqual(decisive_flags(BASE),
                            decisive_flags(swapped))
        result, kind, score, calls = _score(swapped, PREFS, self.sem,
                                            now=self.t0 + 1)
        self.assertEqual(kind, "fresh")
        self.assertEqual(calls, 1)  # re-scored, honestly

    def test_java_to_golang_refused_despite_high_similarity(self):
        swapped = self._swapped("Java", "Golang")
        sim = cosine_similarity(tf_vector(canonical_job_text(BASE)),
                                tf_vector(canonical_job_text(swapped)))
        self.assertGreaterEqual(sim, 0.90)
        result, kind, score, calls = _score(swapped, PREFS, self.sem,
                                            now=self.t0 + 1)
        self.assertEqual(kind, "fresh")
        self.assertEqual(calls, 1)

    def test_filler_word_change_still_semantic_hit(self):
        """The guard fires ONLY on skill words: rewording filler
        text must not lose the hit."""
        changed = dict(BASE, description=(
            "We are looking for an amazing backend engineer to build "
            "distributed systems in Java on AWS with Kafka event "
            "streaming and REST API design. Sponsorship available for "
            "work authorization."))
        self.assertEqual(decisive_flags(BASE), decisive_flags(changed))
        _, kind, score, calls = _score(changed, PREFS, self.sem,
                                       now=self.t0 + 1)
        self.assertEqual(kind, "semantic")
        self.assertEqual(calls, 0)

    def test_flags_carry_skill_set(self):
        flags = decisive_flags(BASE)
        self.assertEqual(flags["skills"],
                         ["aws", "distributed systems", "java", "kafka",
                          "rest api"])


class TestSemanticPersistence(unittest.TestCase):
    def test_semantic_hit_survives_restart(self):
        """meta rides in the cache file (iteration 32 format)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "cache.json"
            sem = SemanticCache(threshold=0.90)
            _score(BASE, PREFS, sem, now=1000.0)
            sem.cache.save(path)
            reloaded, _report = ResultCache.load(path, now=1001.0)
            sem2 = SemanticCache(cache=reloaded, threshold=0.90)
            result, kind, score, calls = _score(REWORDED, PREFS, sem2,
                                                now=1002.0)
            self.assertEqual(kind, "semantic")
            self.assertGreaterEqual(score, 0.90)
            self.assertEqual(calls, 0)

    def test_old_entries_without_meta_exact_hit_only(self):
        """Pre-iteration-34 entries have no meta: exact-hit yes,
        semantic-hit no (they simply cannot be found by meaning)."""
        from job_agent.cache import cached_score_job
        cache = ResultCache(capacity=10, ttl_seconds=3600)
        cached_score_job(BASE, PREFS, heuristic_scorer, cache, now=1000.0)
        sem = SemanticCache(cache=cache, threshold=0.90)
        _, kind, _, calls = _score(REWORDED, PREFS, sem, now=1001.0)
        self.assertEqual(kind, "fresh")  # no meta -> no semantic match
        self.assertEqual(calls, 1)


class TestMetaHelpers(unittest.TestCase):
    def test_nontext_snapshot_ignores_text_but_not_salary(self):
        a = nontext_snapshot(BASE, PREFS)
        self.assertEqual(a, nontext_snapshot(REWORDED, PREFS))
        self.assertNotEqual(a, nontext_snapshot(
            dict(BASE, base_salary_usd=140000), PREFS))
        self.assertNotEqual(a, nontext_snapshot(BASE, dict(
            PREFS, min_base_usd=160000)))

    def test_semantic_meta_shape(self):
        meta = semantic_meta(BASE, PREFS)
        self.assertEqual(meta["company"], "examplecloud")
        self.assertTrue(meta["flags"]["sponsorship_mentioned"])
        self.assertTrue(meta["flags"]["long_description"])
        self.assertEqual(meta["flags"]["skills"],
                         ["aws", "distributed systems", "java", "kafka",
                          "rest api"])
        self.assertIn("java", meta["text"])


if __name__ == "__main__":
    unittest.main()
