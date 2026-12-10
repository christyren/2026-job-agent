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

Iteration 33 (2026-12-09) -- the key must cover EVERY input of the
cached function (cache-key completeness):
  * The 2026-12-08 exercise left a hole: the key carried the JD
    description hash but NOT the salary, years, role_type, or the
    preferences. Change a salary from $180k to $140k (below the floor)
    and the key did not move -- the old verdict was served until TTL.
    The fix: the key now hashes a canonical snapshot of everything
    score_job(job, prefs) actually reads -- every job field the
    hard rules and the scorer touch, plus exactly the prefs fields
    they read. Same snapshot = same input = same verdict, guaranteed;
    any input change = a new key = a re-score.
  * Only the inputs that CHANGE the output go in. Preferences fields
    the scorer never reads (deprioritize_companies, target_roles,
    needs_sponsorship, other_locations_ok) are deliberately LEFT OUT:
    changing them must NOT bust the cache, or every harmless prefs
    edit would re-pay for every verdict. Under-invalidation serves
    stale answers; over-invalidation wastes money. The snapshot is
    the exact boundary between the two -- which is why it is built
    by listing the fields score_job() reads, not by hashing the
    whole job dict.
  * Canonicalization first: strings are lowercased and whitespace-
    collapsed (a re-wrapped JD or "DataFlow" vs "dataflow" is the
    same input), lists are sorted (skills in a different order is
    the same input), integral floats become ints (180000.0 == 180000).
    Without canonicalization, cosmetic edits would bust the cache
    for nothing -- the opposite failure from the hole above.
  * Old entries are harmless: iteration-32 keys had the same three-
    segment shape but hashed only the description, so they simply
    never match a new key. They load, sit unused, and expire by TTL.
    (They are derived data -- losing them costs only money already
    saved -- so no migration is written; TTL does the cleanup.)
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from collections import OrderedDict
from dataclasses import dataclass, field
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
    # Optional per-entry index data (iteration 34: semantic cache stores
    # the canonical text + non-text snapshot + decisive flags here so a
    # lookup can find a verdict by meaning). Derived data, like the
    # verdict itself: losing it only loses money already saved.
    meta: dict = field(default_factory=dict)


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
            record = {"key": key, "value": entry.value.to_dict(),
                      "stored_at": entry.stored_at}
            if entry.meta:  # only when present: old readers ignore it
                record["meta"] = dict(entry.meta)
            entries.append(record)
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
                meta = raw.get("meta") or {}
                if not isinstance(meta, dict):
                    meta = {}
            except (KeyError, TypeError, ValueError) as exc:
                report["dropped_invalid"] += 1
                report["errors"].append(f"bad entry skipped: {exc}")
                continue
            if now - stored_at > ttl:
                report["dropped_expired"] += 1
                cache.expired += 1
                continue
            cache._entries[key] = _Entry(value=value, stored_at=stored_at, meta=meta)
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

    def put(self, key: str, value, now: float | None = None,
            meta: dict | None = None) -> None:
        now = time.time() if now is None else now
        if key in self._entries:
            self._entries.move_to_end(key)
        self._entries[key] = _Entry(value=value, stored_at=now,
                                    meta=dict(meta) if meta else {})
        while len(self._entries) > self.capacity:
            self._entries.popitem(last=False)  # evict least recently used
            self.evictions += 1

    def touch(self, key: str, now: float | None = None) -> bool:
        """Mark an entry as just used (LRU refresh) without counting a hit.

        Used by the semantic layer (iteration 34): a semantic hit reuses
        the verdict, so the entry was used -- but it was NOT an exact
        hit, and the exact-hit counter must not claim it. Returns False
        when the key is absent or expired.
        """
        entry = self._entries.get(key, _MISSING)
        if entry is _MISSING:
            return False
        now = time.time() if now is None else now
        if now - entry.stored_at > self.ttl_seconds:
            del self._entries[key]
            self.expired += 1
            return False
        self._entries.move_to_end(key)
        return True

    def live_entries(self, now: float | None = None):
        """[(key, value, stored_at, meta)] for entries not yet expired.

        Expired entries are dropped and counted, exactly like get()
        does on a read. Iteration 34's semantic scan uses this: it
        needs the verdict AND its stored text/meta, which get() alone
        cannot return.
        """
        now = time.time() if now is None else now
        live = []
        for key, entry in list(self._entries.items()):
            if now - entry.stored_at > self.ttl_seconds:
                del self._entries[key]
                self.expired += 1
                continue
            live.append((key, entry.value, entry.stored_at, entry.meta))
        return live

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


def _norm_text(value) -> str:
    """Canonical string: lowercase + whitespace collapsed + stripped.

    "DataFlow" and "dataflow" are the same input; a re-wrapped JD is
    the same input. Without this, cosmetic edits would bust the cache
    for nothing -- the opposite failure from the hole iteration 33
    fixes (real changes the key could not see).
    """
    return " ".join(str(value or "").split()).lower()


def _norm_number(value):
    """Canonical number: an integral float is the same as its int.

    180000.0 and 180000 must hash identically -- a JSON round-trip
    through different writers should not bust the cache.
    """
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


# Fields score_job(job, prefs) actually reads -- the exact boundary of
# the cache key. Built by reading scoring.py, not by hashing the whole
# job dict: hard_filter reads company / role_type / years_required /
# base_salary_usd against exclude_companies / exclude_role_types /
# max_years_required / min_base_usd; heuristic_scorer reads title /
# description / location / base_salary_usd / years_required against
# skills / preferred_locations. The fingerprint (company/title/
# location/url/external_id) is the job's identity and stays the key's
# first segment; the snapshot below is the "what was it scored ON".
_JOB_INPUT_FIELDS = ("company", "title", "location", "url", "description",
                     "base_salary_usd", "years_required", "role_type")
_PREFS_INPUT_FIELDS = ("exclude_companies", "exclude_role_types",
                       "max_years_required", "min_base_usd", "skills",
                       "preferred_locations")


def scoring_inputs_snapshot(job: dict, prefs: dict | None = None) -> dict:
    """Canonical snapshot of every input score_job() reads.

    Strings normalized, lists sorted (order is not an input), numbers
    normalized. Two snapshots are equal exactly when score_job would
    return the same verdict for both -- that is the promise the cache
    key makes. Fields the scorer never reads (deprioritize_companies,
    target_roles, needs_sponsorship, other_locations_ok, fetched_at,
    ...) are deliberately absent: changing them must NOT re-score.
    """
    prefs = prefs or {}
    job_part = {}
    for field in _JOB_INPUT_FIELDS:
        value = job.get(field)
        if field in ("base_salary_usd", "years_required"):
            job_part[field] = _norm_number(value)
        else:
            job_part[field] = _norm_text(value)
    prefs_part = {}
    for field in _PREFS_INPUT_FIELDS:
        value = prefs.get(field)
        if isinstance(value, list):
            prefs_part[field] = sorted(_norm_text(v) for v in value)
        elif isinstance(value, (int, float)):
            prefs_part[field] = _norm_number(value)
        else:
            prefs_part[field] = _norm_text(value)
    return {"job": job_part, "prefs": prefs_part}


def _scoring_inputs_hash(job: dict, prefs: dict | None = None) -> str:
    """Short sha1 of the canonical scoring-inputs snapshot (iteration 33)."""
    snapshot = scoring_inputs_snapshot(job, prefs)
    canonical = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    return "sha1:" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]


def cache_key_for_job(job: dict, prefs: dict | None = None,
                      scorer_version: str = DEFAULT_SCORER_VERSION) -> str:
    """Cache key = stable job id + scorer version + scoring-inputs hash.

    A changed scorer version busts every old entry on purpose, and
    (iteration 32) a changed JD does too. Iteration 33 completes the
    promise: the hash now covers EVERY input score_job() reads --
    description, salary, years, role_type, and the prefs fields the
    scorer uses. Change the salary from $180k to $140k and the key
    moves, so the stale "match" is never served: the job is re-scored
    and the hard rule (below the $150k floor) now decides no_match.
    The key is a promise that "same key means same input" -- and the
    snapshot is the exact list of what counts as input.
    """
    job_id = job.get("id") or job_fingerprint(
        job.get("source", "unknown"), job.get("external_id", ""),
        job.get("company", ""), job.get("title", ""),
        job.get("location", ""), job.get("url", ""))
    return f"{job_id}|{scorer_version}|{_scoring_inputs_hash(job, prefs)}"


def cached_score_job(job: dict, prefs: dict, scorer, cache: ResultCache,
                     scorer_version: str = DEFAULT_SCORER_VERSION,
                     now: float | None = None):
    """Score one job through the cache. Returns (MatchResult, was_cached).

    Miss -> call score_job (hard rules + scorer + threshold, milestone 3),
    store the result, return it. Hit -> return the stored verdict, scorer
    never runs, no LLM money spent.
    """
    key = cache_key_for_job(job, prefs, scorer_version)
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

    prefs = {"excluded_companies": ["Microsoft"], "min_base_usd": 150000}
    jobs = [
        {"id": "sample:101", "company": "ExampleCloud", "title": "Backend Engineer",
         "location": "Seattle, WA",
         "description": "Java distributed systems AWS, Kafka event streaming, "
                        "REST API design. Sponsorship available for work authorization.",
         "base_salary_usd": 180000, "years_required": 3},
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
    print("── 6. 迭代 33：薪资改了，旧结论不能再端上桌 ──")
    cache6 = ResultCache(capacity=10, ttl_seconds=3600)
    r6, hit6 = cached_score_job(jobs[0], prefs, counting_scorer, cache6, now=t0)
    print(f"  $180k 评一次：cached={hit6} verdict={r6.verdict}")
    r7, hit7 = cached_score_job(jobs[0], prefs, counting_scorer, cache6, now=t0 + 1)
    print(f"  什么都没改再评：cached={hit7}（命中，评分器没再跑）")
    cheaper = dict(jobs[0], base_salary_usd=140000)
    r8, hit8 = cached_score_job(cheaper, prefs, counting_scorer, cache6, now=t0 + 2)
    print(f"  薪资改成 $140k：cached={hit8} verdict={r8.verdict} "
          f"({r8.hard_filter_failed})——键变了，重新评分，硬规则拦下")
    harmless = dict(prefs, deprioritize_companies=["Amazon"])
    r9, hit9 = cached_score_job(jobs[0], harmless, counting_scorer, cache6, now=t0 + 3)
    print(f"  只改了不影响评分的偏好：cached={hit9}——不影响结论的输入"
          f"不进键，改了也不浪费一次重评")


if __name__ == "__main__":
    demo()
