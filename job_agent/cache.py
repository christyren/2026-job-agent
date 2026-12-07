"""Iteration 30: result cache for per-job LLM calls (scoring, materials).

Why cache at all? Milestone 3 scores every job by calling an LLM (or the
offline heuristic stand-in). Re-running the same pipeline -- a second
``score_jobs`` pass, a morning brief that re-checks readiness, a re-run
after a crash -- re-scores jobs whose JD has not changed. Each repeat
call costs the same money and returns (almost) the same verdict. A cache
remembers the answer keyed by "which job, scored by which version" and
hands it back for free.

Concepts for today:

* Caching (缓存): trade memory for time/money. Store the result of an
  expensive call; on a repeat request, return the stored result instead
  of paying again. The win is measured by the hit rate, not by feelings.
* LRU eviction (最近最少使用淘汰): the cache has a fixed capacity. When
  it is full and a new entry arrives, evict the entry nobody touched for
  the longest. ``OrderedDict.move_to_end`` on every hit is the whole
  trick -- the front of the dict is always the least recently used.
  This is exactly the data structure behind LC 146 LRU Cache (today's
  LeetCode step): HashMap + doubly-linked list in Java, OrderedDict
  in Python.
* TTL expiry (过期时间): a cached verdict is only as fresh as the JD it
  was scored from. JDs get edited, salary bands move, roles close. So
  every entry carries ``stored_at`` and dies after ``ttl_seconds``
  (default one week). An expired entry counts as a miss and is dropped
  on read -- never silently served stale.
* Cache key (缓存键): what counts as "the same request". Reuse the
  milestone-2 job fingerprint (stable id, ``jobs.job_fingerprint``) plus
  the scorer version: ``{job_id}|{scorer_version}``. Change the scorer
  (heuristic -> LLM, or prompt v1 -> v2) and the old entries stop
  matching -- no stale verdicts from a retired scorer.
* Hit rate (命中率): hits / (hits + misses). The one number that says
  whether the cache is earning its memory. A cache with a 0% hit rate
  is pure overhead; a 90% one pays for itself ten times over.
* Cache invalidation (缓存失效) is deliberately NOT solved here: there
  is no "delete this job's verdict" API yet. TTL is the only invalidation
  mechanism, which is why the default TTL is short (one week). If a JD
  changes mid-week, the stale verdict survives until TTL -- that trade-off
  is written down here, not hidden.

The cache is in-memory only (no file, no persistence): it is a
performance layer, not durable state. Restart the process and it starts
empty -- exactly like the milestone-5 rule that only durable files
(applications / memory / approvals) are truth.
"""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass

from job_agent.jobs import job_fingerprint
from job_agent.scoring import score_job

DEFAULT_CAPACITY = 100
DEFAULT_TTL_SECONDS = 7 * 24 * 3600  # one week: JDs change, cache must not outlive them
DEFAULT_SCORER_VERSION = "heuristic-v1"

# Milestone-1 example pricing (3000 in / 500 out tokens at $2 / $10 per M):
# one scoring call ≈ $0.011. Used ONLY for the demo's savings estimate.
EST_SCORING_COST_USD_PER_CALL = 0.011

_MISSING = object()


@dataclass
class _Entry:
    value: object
    stored_at: float


class ResultCache:
    """Fixed-capacity, TTL-bounded LRU cache. ``now`` is injectable so
    expiry is testable without sleeping."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY,
                 ttl_seconds: float = DEFAULT_TTL_SECONDS):
        if capacity < 1:
            raise ValueError(f"capacity must be >= 1, got {capacity}")
        if ttl_seconds < 0:
            raise ValueError(f"ttl_seconds must be >= 0, got {ttl_seconds}")
        self.capacity = capacity
        self.ttl_seconds = ttl_seconds
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.expired = 0

    def get(self, key: str, now: float | None = None):
        entry = self._entries.get(key, _MISSING)
        if entry is _MISSING:
            self.misses += 1
            return None
        now = time.time() if now is None else now
        if now - entry.stored_at > self.ttl_seconds:
            del self._entries[key]
            self.expired += 1
            self.misses += 1
            return None
        self._entries.move_to_end(key)  # touch: most recently used
        self.hits += 1
        return entry.value

    def put(self, key: str, value, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if key in self._entries:
            self._entries.move_to_end(key)
        self._entries[key] = _Entry(value=value, stored_at=now)
        while len(self._entries) > self.capacity:
            self._entries.popitem(last=False)  # evict least recently used
            self.evictions += 1

    def __len__(self) -> int:
        return len(self._entries)

    def clear(self) -> int:
        """Manual invalidation: drop every entry, keep the counters.

        Returns how many entries were dropped. This is the escape hatch
        for "the JD changed and I cannot wait for TTL" -- the one
        invalidation mechanism iteration 30 deliberately left out.
        Counters stay: the history of hits/misses is still the record
        of what the cache did, even after the entries are gone.
        """
        dropped = len(self._entries)
        self._entries.clear()
        return dropped

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "size": len(self._entries),
            "capacity": self.capacity,
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 3) if total else 0.0,
            "evictions": self.evictions,
            "expired": self.expired,
            "calls_saved": self.hits,
            "est_usd_saved": round(self.hits * EST_SCORING_COST_USD_PER_CALL, 4),
        }


def cache_key_for_job(job: dict, scorer_version: str = DEFAULT_SCORER_VERSION) -> str:
    """Cache key = stable job id + scorer version. A changed scorer
    version busts every old entry on purpose."""
    job_id = job.get("id") or job_fingerprint(
        job.get("source", "unknown"), job.get("external_id", ""),
        job.get("company", ""), job.get("title", ""),
        job.get("location", ""), job.get("url", ""))
    return f"{job_id}|{scorer_version}"


def cached_score_job(job: dict, prefs: dict, scorer, cache: ResultCache,
                     scorer_version: str = DEFAULT_SCORER_VERSION,
                     now: float | None = None):
    """Score one job through the cache. Returns (MatchResult, was_cached).

    Miss -> call score_job (hard rules + scorer + threshold, milestone 3),
    store the result, return it. Hit -> return the stored verdict, scorer
    never runs, no LLM money spent.
    """
    key = cache_key_for_job(job, scorer_version)
    cached = cache.get(key, now=now)
    if cached is not None:
        return cached, True
    result = score_job(job, prefs, scorer=scorer)
    cache.put(key, result, now=now)
    return result, False


def format_cache_stats(stats: dict) -> str:
    return (f"缓存：{stats['size']}/{stats['capacity']} 条，命中 {stats['hits']} 次 / "
            f"未命中 {stats['misses']} 次，命中率 {stats['hit_rate']:.1%}，"
            f"淘汰 {stats['evictions']} 条、过期 {stats['expired']} 条，"
            f"省下约 {stats['calls_saved']} 次评分调用（约 ${stats['est_usd_saved']:.4f}）")


# --- Shared cache: the cache must outlive one tool call -------------------
# Iteration 30 built ResultCache but left it as a standalone wrapper:
# whoever called cached_score_job had to bring their own cache instance.
# If the tool creates a FRESH ResultCache on every call, the hit rate
# is 0% forever -- every call starts empty. So the tool layer owns ONE
# module-level instance and reuses it across calls. That is the whole
# point of this iteration: wiring, not a new cache.
#
# In production this would be a process-level cache or a shared store
# (Redis / Memcached) so every worker sees the same entries. The shape
# is identical: one shared instance, created once, reused everywhere.
# The cache is still in-memory only (milestone-5 rule unchanged):
# restarting the process empties it, and durable truth stays in files.
_SHARED_CACHE: ResultCache | None = None


def get_shared_cache() -> ResultCache:
    """The one cache instance the tools share. Created lazily, once."""
    global _SHARED_CACHE
    if _SHARED_CACHE is None:
        _SHARED_CACHE = ResultCache()
    return _SHARED_CACHE


def reset_shared_cache(capacity: int = DEFAULT_CAPACITY,
                       ttl_seconds: float = DEFAULT_TTL_SECONDS) -> ResultCache:
    """Replace the shared cache with a fresh empty one (tests + restarts).

    Deliberately a separate, explicit function: silently recreating the
    cache inside a tool call would hide the "who owns the lifetime"
    question this iteration is about.
    """
    global _SHARED_CACHE
    _SHARED_CACHE = ResultCache(capacity=capacity, ttl_seconds=ttl_seconds)
    return _SHARED_CACHE


def demo() -> None:
    """Deterministic demo (fake clock, no sleeping, no LLM calls)."""
    from job_agent.scoring import heuristic_scorer

    prefs = {"excluded_companies": ["Microsoft"], "min_base_salary_usd": 150000}
    jobs = [
        {"id": "sample:101", "company": "ExampleCloud", "title": "Backend Engineer",
         "location": "Seattle, WA", "description": "Java distributed systems AWS",
         "base_salary_usd": 180000},
        {"id": "sample:102", "company": "DataFlow", "title": "Backend Engineer",
         "location": "Remote", "description": "Python Kafka",
         "base_salary_usd": 170000},
        {"id": "sample:103", "company": "Northwind", "title": "Backend Engineer",
         "location": "Austin, TX", "description": "Go microservices",
         "base_salary_usd": 160000},
    ]
    calls = {"n": 0}

    def counting_scorer(job, prefs):
        calls["n"] += 1
        return heuristic_scorer(job, prefs)

    cache = ResultCache(capacity=2, ttl_seconds=60)
    t0 = 1000.0
    print("── 1. 同一个岗位评两次，第二次不调评分器 ──")
    r1, hit1 = cached_score_job(jobs[0], prefs, counting_scorer, cache, now=t0)
    r2, hit2 = cached_score_job(jobs[0], prefs, counting_scorer, cache, now=t0 + 1)
    print(f"  第 1 次 cached={hit1} verdict={r1.verdict} | 第 2 次 cached={hit2} "
          f"verdict={r2.verdict} | 评分器实际调用 {calls['n']} 次（不是 2 次）")
    print("── 2. TTL 过期：61 秒后再来，缓存当没命中 ──")
    r3, hit3 = cached_score_job(jobs[0], prefs, counting_scorer, cache, now=t0 + 61)
    print(f"  过期后 cached={hit3} verdict={r3.verdict} | 评分器实际调用 {calls['n']} 次")
    print("── 3. 容量满了：新岗位进来，踢掉最久没人碰的那条 ──")
    cached_score_job(jobs[1], prefs, counting_scorer, cache, now=t0 + 62)
    cached_score_job(jobs[2], prefs, counting_scorer, cache, now=t0 + 63)
    print(f"  缓存里还剩 {len(cache)} 条（容量 2）：sample:101 已被淘汰，"
          f"因为它最久没被碰过")
    print("── 4. 账本 ──")
    print("  " + format_cache_stats(cache.stats()))


if __name__ == "__main__":
    demo()
