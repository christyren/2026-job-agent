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

Iteration 32 (2026-12-08) -- the cache survives a restart (durable cache):
  * write-through persistence: after a scoring pass the shared cache is
    saved to data/cache.json; the next process loads it back instead of
    starting empty. Counters (hits/misses) stay in-memory -- they are
    session statistics, not truth.
  * atomic write: save to a temp file in the SAME directory, fsync, then
    os.replace() it into place. A crash mid-save leaves the old file or
    the new file, never a half-written one. (Same rule as milestone 5's
    durable files, applied to a cache.)
  * defensive load: a missing file means "empty cache", not an error; a
    corrupt file or a malformed entry is skipped and counted, never a
    crash; entries already past TTL are dropped at load time.
  * the cache file is DERIVED data, not truth: deleting it loses nothing
    but money already saved (every verdict can be recomputed). That is
    why it is git-ignored while applications.json / agent_memory.json
    are committed -- milestone 5's rule "only files are truth" is about
    data you cannot rebuild; a cache you CAN rebuild is not truth.
  * content-hash key fix (answers the 2026-12-07 review question "the JD
    changed by one word -- what happens?"): iteration 30's key was
    {job_id}|{scorer_version}, and the job fingerprint does NOT cover
    the JD text. A JD edit was invisible to the cache -- the old verdict
    was served until TTL. From now on the key also carries a short sha1
    of the normalized description, so any JD edit is a new key and the
    job is re-scored. No description on the record -> "nodesc".
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from job_agent.jobs import job_fingerprint
from job_agent.scoring import score_job, validate_match_result

DEFAULT_CAPACITY = 100
DEFAULT_TTL_SECONDS = 7 * 24 * 3600  # one week: JDs change, cache must not outlive them
DEFAULT_SCORER_VERSION = "heuristic-v1"

# Where the shared cache persists. Derived data (rebuildable) -> git-ignored.
DEFAULT_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "cache.json"
CACHE_FILE_FORMAT = "job-agent-cache/v1"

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
        # Report of the last load() (empty dict when nothing was loaded yet).
        self.last_load_report: dict = {}

    # --- persistence (iteration 32): the cache survives a restart --------
    def save(self, path: str | Path = DEFAULT_CACHE_PATH) -> Path:
        """Write the whole cache to disk, atomically.

        Temp file in the SAME directory (same filesystem, so the rename
        is atomic) -> fsync -> os.replace() into place. A reader always
        sees the old complete file or the new complete file, never a
        half-written one; a crash mid-save leaves the old file intact.
        Counters are NOT saved: hits/misses describe this process's
        session, and the file is derived data, not truth.
        """
        path = Path(path)
        entries = []
        for key, entry in self._entries.items():
            if not hasattr(entry.value, "to_dict"):
                raise TypeError(
                    "only MatchResult values can persist; "
                    f"entry {key!r} holds {type(entry.value).__name__}")
            entries.append({"key": key, "value": entry.value.to_dict(),
                            "stored_at": entry.stored_at})
        payload = {
            "format": CACHE_FILE_FORMAT,
            "capacity": self.capacity,
            "ttl_seconds": self.ttl_seconds,
            "saved_at": time.time(),
            "entries": entries,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)  # the atomic commit point
        return path

    @classmethod
    def load(cls, path: str | Path = DEFAULT_CACHE_PATH,
             capacity: int | None = None, ttl_seconds: float | None = None,
             now: float | None = None):
        """Rebuild a cache from disk. Returns (cache, report).

        Defensive by design -- a cache file is derived data, so a bad
        file must never take the program down:
        * missing file -> empty cache, report {"loaded": 0, ...}
        * corrupt JSON / wrong format -> empty cache, error recorded
        * malformed entry (fails validate_match_result) -> skipped,
          counted in dropped_invalid, the good entries still load
        * entry already past TTL -> dropped at load, counted expired
        * more entries than capacity -> oldest (LRU front) dropped
        Capacity/TTL come from the file's metadata unless the caller
        overrides them. LRU order is preserved: entries are stored as
        a list, front = least recently used, same as in memory.
        """
        path = Path(path)
        now = time.time() if now is None else now
        report = {"path": str(path), "loaded": 0, "dropped_expired": 0,
                  "dropped_invalid": 0, "errors": []}
        try:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
        except FileNotFoundError:
            cache = cls(capacity=capacity or DEFAULT_CAPACITY,
                        ttl_seconds=DEFAULT_TTL_SECONDS if ttl_seconds is None
                        else ttl_seconds)
            cache.last_load_report = report
            return cache, report
        except (OSError, json.JSONDecodeError) as exc:
            report["errors"].append(f"{type(exc).__name__}: {exc}")
            cache = cls(capacity=capacity or DEFAULT_CAPACITY,
                        ttl_seconds=DEFAULT_TTL_SECONDS if ttl_seconds is None
                        else ttl_seconds)
            cache.last_load_report = report
            return cache, report
        if not isinstance(payload, dict) or payload.get("format") != CACHE_FILE_FORMAT:
            report["errors"].append(
                f"unexpected format: {payload.get('format') if isinstance(payload, dict) else type(payload).__name__}")
            cache = cls(capacity=capacity or DEFAULT_CAPACITY,
                        ttl_seconds=DEFAULT_TTL_SECONDS if ttl_seconds is None
                        else ttl_seconds)
            cache.last_load_report = report
            return cache, report
        cap = capacity if capacity is not None else payload.get("capacity") or DEFAULT_CAPACITY
        ttl = ttl_seconds if ttl_seconds is not None else payload.get("ttl_seconds") or DEFAULT_TTL_SECONDS
        cache = cls(capacity=cap, ttl_seconds=ttl)
        for raw in payload.get("entries") or []:
            try:
                key = raw["key"]
                value = validate_match_result(raw["value"])  # strict, reuse milestone 3
                stored_at = float(raw["stored_at"])
            except (KeyError, TypeError, ValueError) as exc:
                report["dropped_invalid"] += 1
                report["errors"].append(f"bad entry skipped: {exc}")
                continue
            if now - stored_at > ttl:
                report["dropped_expired"] += 1
                cache.expired += 1
                continue
            cache._entries[key] = _Entry(value=value, stored_at=stored_at)
            report["loaded"] += 1
        while len(cache._entries) > cache.capacity:  # file held more than capacity
            cache._entries.popitem(last=False)
            cache.evictions += 1
        cache.last_load_report = report
        return cache, report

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


def _description_hash(job: dict) -> str:
    """Short sha1 of the normalized JD text (iteration 32).

    Whitespace is collapsed first, so re-wrapping the same JD does not
    bust the cache -- but changing one word does. No description on the
    record (e.g. the stored jobs from milestone 2) -> "nodesc".
    """
    desc = " ".join(str(job.get("description") or "").split())
    if not desc:
        return "nodesc"
    return "sha1:" + hashlib.sha1(desc.encode("utf-8")).hexdigest()[:12]


def cache_key_for_job(job: dict, scorer_version: str = DEFAULT_SCORER_VERSION) -> str:
    """Cache key = stable job id + scorer version + JD content hash.

    A changed scorer version busts every old entry on purpose, and
    (iteration 32) a changed JD does too: the milestone-2 fingerprint
    covers company/title/location/url but NOT the description, so
    without the hash a one-word JD edit was invisible to the cache and
    the stale verdict was served until TTL. Now it is a new key and the
    job is re-scored -- the cache key is a promise that "same key means
    same input", and the JD is part of the input.
    """
    job_id = job.get("id") or job_fingerprint(
        job.get("source", "unknown"), job.get("external_id", ""),
        job.get("company", ""), job.get("title", ""),
        job.get("location", ""), job.get("url", ""))
    return f"{job_id}|{scorer_version}|{_description_hash(job)}"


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
#
# Iteration 32: the shared cache now PERSISTS. The first creation loads
# data/cache.json if it exists (a missing or corrupt file just means
# "start empty" -- see ResultCache.load), and score_jobs('store')
# writes it back after each scoring pass (write-through). Restart the
# process and yesterday's verdicts are still there; delete the file and
# the cache rebuilds itself from scratch -- it is derived data, not
# truth, so losing it costs only the money already saved.
_SHARED_CACHE: ResultCache | None = None


def get_shared_cache(path: str | Path | None = None) -> ResultCache:
    """The one cache instance the tools share. Created lazily, once --
    and on first creation it loads the persisted file if there is one.

    Pass an explicit path in tests to keep them off the real data file.
    reset_shared_cache() still builds a fresh empty cache and never
    touches disk: tests must be able to start from a known-empty state.
    """
    global _SHARED_CACHE
    if _SHARED_CACHE is None:
        cache_path = Path(path) if path is not None else DEFAULT_CACHE_PATH
        _SHARED_CACHE, _report = ResultCache.load(cache_path)
    return _SHARED_CACHE


def reload_shared_cache(path: str | Path | None = None) -> ResultCache:
    """Simulate a process restart: drop the in-memory shared instance so
    the next get_shared_cache() re-loads it from the persisted file.

    Different from reset_shared_cache() on purpose: reset means "start
    from a known-empty state" (tests), reload means "forget memory and
    trust the file again" (restarts, or another process updated the
    file). If the file is missing or corrupt, the reload just starts
    empty -- see ResultCache.load.
    """
    global _SHARED_CACHE
    _SHARED_CACHE = None
    return get_shared_cache(path=path)


def persist_shared_cache(path: str | Path | None = None) -> Path:
    """Write-through: save the shared cache to disk (atomic, see save).

    Called by score_jobs('store') after a scoring pass, so a verdict
    computed in this process is still a hit in the next one.
    """
    cache = get_shared_cache()
    return cache.save(Path(path) if path is not None else DEFAULT_CACHE_PATH)


def delete_persisted_cache(path: str | Path | None = None) -> bool:
    """Delete the persisted cache file. Returns True if one existed.

    Used by cache_stats(action='clear'): clearing memory but leaving
    the file would resurrect every entry on the next process start --
    the file and the memory must be cleared together, or "clear" lies.
    """
    cache_path = Path(path) if path is not None else DEFAULT_CACHE_PATH
    try:
        cache_path.unlink()
        return True
    except FileNotFoundError:
        return False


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
    print("── 5. 落盘：重启后结论还在；JD 改一个字，重新评分 ──")
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "cache.json"
        cache.save(path)
        reloaded, report = ResultCache.load(path, now=t0 + 64)
        r4, hit4 = cached_score_job(jobs[1], prefs, counting_scorer, reloaded, now=t0 + 64)
        print(f"  存盘再读回：载入 {report['loaded']} 条，DataFlow 那条 cached={hit4} "
              f"（评分器仍是 {calls['n']} 次调用，没重算）")
        edited = dict(jobs[1], description="Python Kafka plus Flink")
        r5, hit5 = cached_score_job(edited, prefs, counting_scorer, reloaded, now=t0 + 65)
        print(f"  JD 改几个字：cached={hit5}，评分器调用变成 {calls['n']} 次"
              f"——描述变了就是新键，旧结论不背新 JD 的锅")
        print(f"  缓存文件 {path.name}：删了它只丢省下的钱，结论随时能重算")


if __name__ == "__main__":
    demo()
