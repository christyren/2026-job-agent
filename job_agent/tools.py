"""Tools for the job-search agent.

Key idea (Tool Use): the LLM does NOT execute code itself.
It only *decides* to call a tool and fills in the arguments.
Our program executes the function and feeds the result back.
"""
from __future__ import annotations

import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def get_preferences() -> dict:
    """Return the user's job-search criteria (read from a local JSON file)."""
    with open(DATA_DIR / "preferences.json", encoding="utf-8") as f:
        return json.load(f)


def estimate_cost(
    num_jobs: int,
    input_tokens_per_job: int = 3000,
    output_tokens_per_job: int = 500,
    input_price_per_million: float = 2.0,
    output_price_per_million: float = 10.0,
) -> dict:
    """Estimate LLM API cost. Prices are examples — always re-check the vendor page.

    Teaching note: cost = tokens / 1_000_000 * price_per_million.
    The $2 / 1M input tokens figure was today's (2026-10-02) news floor price,
    NOT a permanent price for any specific model.
    """
    total_input = num_jobs * input_tokens_per_job
    total_output = num_jobs * output_tokens_per_job
    cost = (
        total_input / 1_000_000 * input_price_per_million
        + total_output / 1_000_000 * output_price_per_million
    )
    return {
        "num_jobs": num_jobs,
        "total_input_tokens": total_input,
        "total_output_tokens": total_output,
        "estimated_cost_usd": round(cost, 4),
    }


def fetch_jobs(source: str = "sample", board: str = "") -> dict:
    """Milestone 2 tool: fetch -> normalize -> deduplicate -> store (idempotent).

    Run it twice with the same source: the second run must report new=0.
    That is the pipeline's idempotency check, not a bug.
    """
    from .fetchers import fetch_greenhouse, fetch_sample
    from .jobs import deduplicate, merge_into_store, normalize_job, utc_now_iso

    if source == "greenhouse":
        if not board:
            raise ValueError("greenhouse source needs a board token, e.g. board='stripe'")
        raw_jobs = fetch_greenhouse(board)
    elif source == "sample":
        raw_jobs = fetch_sample()
    else:
        raise ValueError(f"unknown source: {source} (use 'sample' or 'greenhouse')")

    fetched_at = utc_now_iso()
    normalized = [normalize_job(r, source=source, fetched_at=fetched_at) for r in raw_jobs]
    unique, skipped_in_batch = deduplicate(normalized)
    summary = merge_into_store(unique)
    return {
        "source": source,
        "fetched": len(raw_jobs),
        "duplicates_in_batch": skipped_in_batch,
        **summary,
        "fetched_at": fetched_at,
        "store": "data/jobs.json",
    }


def score_jobs(source: str = "eval") -> dict:
    """Milestone 3 tool: score jobs through hard rules -> structured scorer -> threshold.

    source='eval'  -> score the 10 hand-labelled cases in data/eval_jobs.json
                      and report accuracy (this is the eval run).
    source='store' -> score the jobs already in data/jobs.json. Those records
                      have no JD text / salary, so most will honestly land in
                      needs_review — that is the threshold working, not a bug.
    Iteration 31: the 'store' path scores THROUGH the shared cache
    (cache.get_shared_cache): the second run over the same store returns
    the stored verdicts, each row carries cached=True/False, and the
    reply carries a "cache" stats block (hits / misses / hit rate /
    est. dollars saved). The 'eval' path deliberately does NOT use the
    cache: an eval must measure the scorer, not the cache — a stale
    cached verdict could fake a 10/10 after the scorer changed.
    Iteration 35: the 'store' path now scores through the shared
    SEMANTIC cache (semantic_cache.get_shared_semantic_cache): three
    levels, exact -> semantic -> fresh. Each row carries kind
    ("exact" | "semantic" | "fresh") and similarity (1.0 / cosine /
    None on fresh -- fresh means we scored, not that similarity was 0),
    cached=True still means kind != "fresh", and the "cache" block is
    the combined three-level stats (exact_hits / semantic_hits /
    misses / hit_rate / semantic_share / calls_saved / est_usd_saved).
    The eval path still bypasses every cache, semantic included.
    Iteration 37: a fourth kind, "warn" -- a candidate sat in the
    warn band [0.85, 0.90) and was NOT served; the scorer ran and the
    row carries the fresh verdict plus the near-match similarity, so
    a human can review it. cached=True means kind in ("exact",
    "semantic") only: a warn row PAID for its score, so it must not
    count as cached (and calls_saved must not include it).
    Nothing here ever submits an application; needs_review means a human decides.
    """
    from collections import Counter

    from .jobs import load_store
    from .scoring import score_job

    prefs = get_preferences()
    if source == "eval":
        from .evaluate import run_eval

        report = run_eval(prefs=prefs)
        return {
            "source": "eval",
            "total": report["total"],
            "accuracy": report["accuracy"],
            "mismatches": report["mismatches"],
            "verdicts": dict(Counter(r["got"] for r in report["rows"])),
        }
    if source == "store":
        from .cache import persist_shared_cache
        from .scoring import heuristic_scorer
        from .semantic_cache import (cached_score_job_semantic,
                                     get_shared_semantic_cache)

        sem = get_shared_semantic_cache()
        rows = []
        for j in load_store():
            result, kind, score = cached_score_job_semantic(
                j, prefs, heuristic_scorer, sem)
            rows.append({"id": j.get("id"), "company": j.get("company"),
                         "kind": kind,
                         "similarity": score if kind != "fresh" else None,
                         # Iteration 37: a warn row PAID for a fresh
                         # score, so it is not cached -- the old
                         # "kind != fresh" test would have counted it.
                         "cached": kind in ("exact", "semantic"),
                         **result.to_dict()})
        # Iteration 32 write-through: verdicts computed in this process
        # are still hits in the next one (data/cache.json, atomic save).
        # The semantic index rides in the same file (meta per entry).
        persist_shared_cache()
        return {"source": "store", "scored": len(rows),
                "verdicts": dict(Counter(r["verdict"] for r in rows)),
                "kinds": dict(Counter(r["kind"] for r in rows)),
                "cached": sum(1 for r in rows if r["cached"]),
                "cache": sem.combined_stats(), "rows": rows}
    raise ValueError(f"unknown source: {source} (use 'eval' or 'store')")


def cache_stats(action: str = "stats") -> dict:
    """Iteration 31 tool: look at (or clear) the shared scoring cache.

    action='stats' -> read-only: size / capacity / hits / misses /
                     hit rate / evictions / expired / est. dollars saved,
                     plus the one-line Chinese summary. This is the
                     observability half of iteration 30: a cache you
                     cannot see is a cache you cannot trust.
    action='clear' -> manual invalidation: drop every cached verdict
                     (returns how many), counters kept. Use it when a
                     JD changed and you cannot wait for the 7-day TTL.
                     Iteration 32: clearing also deletes the persisted
                     file (data/cache.json) -- leaving the file would
                     resurrect every entry on the next process start,
                     so memory and disk are cleared together. Clearing
                     never touches durable truth (applications / memory
                     / approvals): the cache file is derived data and
                     rebuilds itself from scratch.
    Iteration 35: when a shared semantic wrapper exists, the stats
    reply also carries its three-level block ("semantic") and the
    summary appends the semantic line -- the exact-cache numbers
    alone undercount the saving (a semantic hit is an exact-cache
    miss underneath). Asking for stats must not create the wrapper,
    so this reads it only if score_jobs already built one.
    """
    from .cache import (delete_persisted_cache, format_cache_stats,
                        get_shared_cache)
    from .semantic_cache import format_semantic_stats, shared_semantic_stats

    cache = get_shared_cache()
    if action == "stats":
        stats = cache.stats()
        reply = {"action": "stats", "cache": stats,
                 "summary": format_cache_stats(stats)}
        sem = shared_semantic_stats()
        if sem is not None:
            reply["semantic"] = sem
            reply["summary"] += "；" + format_semantic_stats(sem)
        return reply
    if action == "clear":
        dropped = cache.clear()
        file_deleted = delete_persisted_cache()
        stats = cache.stats()
        return {"action": "clear", "dropped": dropped,
                "file_deleted": file_deleted, "cache": stats,
                "summary": f"已清空缓存：丢弃 {dropped} 条"
                           f"{'，落盘文件已一并删除' if file_deleted else '（无落盘文件）'}，"
                           f"命中率历史仍保留（命中 {stats['hits']} / "
                           f"未命中 {stats['misses']}）"}
    raise ValueError(f"unknown action: {action} (use 'stats' or 'clear')")


def draft_materials(source: str = "eval", case_id: str = "",
                    extract_tier: str = "cheap") -> dict:
    """Milestone 4 tool: RAG-tailored application points from the resume.

    source='eval' (no case_id) -> run the cheap/mid/strong extraction-tier
    comparison over data/eval_materials.json and report recall / gaps /
    grounded rate / cost per grounded point for each tier.
    case_id='eval-m01' etc. -> generate one draft for that labelled case:
    points grounded in resume chunks + explicit gaps. extract_tier picks
    the extraction tier for the single draft ('cheap' default, 'mid' =
    Gemini 4 Hydrogen-class fast executor, 'strong' = full synonyms).
    Draft only — a human reviews and approves before anything is ever
    submitted.
    """
    from .evaluate import load_material_cases, run_materials_eval
    from .materials import generate_materials

    if case_id:
        cases = {c["id"]: c for c in load_material_cases()}
        if case_id not in cases:
            raise ValueError(f"unknown case_id: {case_id} (have {sorted(cases)})")
        case = cases[case_id]
        job = {k: v for k, v in case.items()
               if k not in ("expected_requirements", "expected_gaps", "note")}
        draft = generate_materials(job, extract_tier=extract_tier)
        return {"case_id": case_id, **draft}
    if source == "eval":
        return {"source": "eval", **run_materials_eval()}
    raise ValueError(f"unknown source: {source} (use 'eval', or pass case_id)")


def draft_materials_cascade(source: str = "eval", case_id: str = "",
                            min_requirements: int = 4) -> dict:
    """Iteration 2026-11-15 tool: cascade extraction for materials.

    source='eval' (no case_id) -> run the cascade eval over
    data/eval_materials.json: recall / gap accuracy / grounded rate /
    cost, plus per-case tiers tried and recall at min_requirements 3 vs 4.
    case_id='eval-m01' etc. -> generate one draft with cascade
    extraction (cheap first, escalate while fewer than min_requirements
    found); the draft carries the cascade audit trail. Draft only —
    a human reviews and approves before anything is ever submitted.
    """
    from .evaluate import load_material_cases, run_materials_cascade_eval
    from .materials import generate_materials_cascade

    if case_id:
        cases = {c["id"]: c for c in load_material_cases()}
        if case_id not in cases:
            raise ValueError(f"unknown case_id: {case_id} (have {sorted(cases)})")
        case = cases[case_id]
        job = {k: v for k, v in case.items()
               if k not in ("expected_requirements", "expected_gaps", "note")}
        draft = generate_materials_cascade(job, min_requirements=min_requirements)
        return {"case_id": case_id, **draft}
    if source == "eval":
        return {"source": "eval", **run_materials_cascade_eval(
            min_requirements=min_requirements)}
    raise ValueError(f"unknown source: {source} (use 'eval', or pass case_id)")


def draft_materials_checked(source: str = "eval", case_id: str = "",
                            min_requirements: int = 4) -> dict:
    """Iteration 2026-11-16 tool: checked materials (solver / checker split).

    source='eval' (no case_id) -> run the checker eval: baseline pass
    rate on honest cascade drafts, detection + repair rates on 5
    hand-built bad drafts (one per checker rule), and the full checked
    pipeline (checker_passed rate, repairs used, steps vs the cap of 8,
    total cost).
    case_id='eval-m01' etc. -> generate one draft with cascade
    extraction, then check it independently (5 rules), repair once if
    it fails, and re-check; the draft carries the cascade audit trail,
    the checker report, and any repairs. If it still fails, it comes
    back flagged checker_passed=False + needs_human=True — never
    silently shipped. Drafts only — never submits an application.
    """
    from .checker import generate_materials_checked
    from .evaluate import load_material_cases, run_checker_eval

    if case_id:
        cases = {c["id"]: c for c in load_material_cases()}
        if case_id not in cases:
            raise ValueError(f"unknown case_id: {case_id} (have {sorted(cases)})")
        case = cases[case_id]
        job = {k: v for k, v in case.items()
               if k not in ("expected_requirements", "expected_gaps", "note")}
        draft = generate_materials_checked(job, min_requirements=min_requirements)
        return {"case_id": case_id, **draft}
    if source == "eval":
        return {"source": "eval", **run_checker_eval()}
    raise ValueError(f"unknown source: {source} (use 'eval', or pass case_id)")


def draft_materials_traced(source: str = "eval", case_id: str = "",
                           min_requirements: int = 4,
                           max_cost_usd: float = 0.10) -> dict:
    """Iteration 2026-11-17 tool: traced materials + cost-cap governance.

    source='eval' (no case_id) -> run the trace eval: 5 labelled cases
    under the normal $0.10 cap (all must finish ok and ship a draft),
    plus one forced over-cap run at $0.001 (must trip, ship nothing,
    and flag needs_human), plus the rollup over saved traces.
    source='summary' -> rollup over data/traces.jsonl: runs, total
    cost, over-cap runs, most expensive run.
    case_id='eval-m01' etc. -> generate one checked draft inside a
    trace (trace_id + per-step tier/tokens/cost, saved to
    data/traces.jsonl); if the run crosses max_cost_usd it stops and
    returns no draft, flagged over_cap + needs_human.
    Drafts only — never submits an application.
    """
    from .evaluate import load_material_cases, run_trace_eval
    from .tracing import run_traced_checked, trace_summary

    if source == "summary":
        return {"source": "summary", **trace_summary()}
    if case_id:
        cases = {c["id"]: c for c in load_material_cases()}
        if case_id not in cases:
            raise ValueError(f"unknown case_id: {case_id} (have {sorted(cases)})")
        case = cases[case_id]
        job = {k: v for k, v in case.items()
               if k not in ("expected_requirements", "expected_gaps", "note")}
        return {"case_id": case_id,
                **run_traced_checked(job, max_cost_usd=max_cost_usd)}
    if source == "eval":
        return {"source": "eval", **run_trace_eval(max_cost_usd=max_cost_usd)}
    raise ValueError(f"unknown source: {source} (use 'eval', 'summary', or pass case_id)")


def track_applications(action: str = "summary", app_id: str = "",
                         to: str = "", note: str = "") -> dict:
    """Milestone 5 tool: application tracking over the durable store.

    action='summary'    -> daily summary (counts, needs_review, stale,
                           interview list, one-line cost accounting).
    action='transition' -> move one application along a legal FSM edge
                           (app_id + to required); illegal moves raise.
    State lives in data/applications.json and is re-read from disk on
    every call — the agent's memory is never the source of truth.
    Nothing here submits or withdraws anything in the real world.
    """
    from .tracking import daily_summary, transition_in_store

    if action == "summary":
        return daily_summary()
    if action == "transition":
        if not app_id or not to:
            raise ValueError("transition needs app_id and to")
        return transition_in_store(app_id, to, note=note)
    raise ValueError(f"unknown action: {action} (use 'summary' or 'transition')")


def plan_today() -> dict:
    """Milestone 6 tool: build today's ordered plan (typed decisions).

    Reads the durable application store (milestone 5) plus long-term
    memory (data/agent_memory.json) from disk on every call, emits an
    ordered list of typed decisions, and downgrades any decision with
    confidence < 0.7 to needs_review for a human. The planner only
    PROPOSES — it executes nothing and never submits anything.
    """
    from .planning import load_memory, plan_today as _build_plan

    plan = _build_plan()
    return {
        "decisions": plan,
        "top_action": plan[0]["action"] if plan else "wait",
        "needs_human_count": sum(1 for d in plan if d["requires_human"]),
        "memory_entries_used": len(load_memory()),
        "store": "data/applications.json + data/agent_memory.json",
    }


def typed_decisions() -> dict:
    """Iteration 2026-11-12 tool: today's plan as a Decisions-API batch.

    Same durable inputs as plan_today (applications + long-term memory),
    repacked as typed questions: one `choice` (pick the next action from
    the 8 planner actions) + one `noul` (P(can it auto-execute?) =
    confidence) per decision, plus one batch `score` grading the whole
    plan. Includes the batch cost estimate (shared input billed once,
    output $0). Proposes only — never executes, submits, or messages.
    """
    from .decisions import build_decisions_batch

    return build_decisions_batch()


def score_jobs_batch(source: str = "eval") -> dict:
    """Iteration 2026-11-13 tool: score many jobs as ONE batch.

    Same pipeline as score_jobs (hard rules -> structured scorer ->
    threshold), but the jobs are packed into one Decisions-API-shaped
    batch: one `choice` question per job (verdict = match / no_match /
    needs_review, winner = final verdict, score = confidence) plus
    one batch `score` (mean confidence). The report also shows the
    cost of the batch vs one LLM call per job — batching bills the
    shared input (preferences + criteria) once instead of once per
    job. Scores only — never submits an application.
    """
    from .batch_scoring import build_batch_from_source

    return build_batch_from_source(source)


def submission_gate(action: str = "check", app_id: str = "",
                    approver: str = "human", note: str = "",
                    verdict: str = "", checker_passed: bool | None = None) -> dict:
    """Iteration 2026-12-03 tool: the hard submission guardrail.

    action='check'   -> run the gate for one application: allowed only
                         when a human approval is on file AND the
                         tracking status is materials_ready AND the
                         scoring verdict is 'match' AND the checker
                         passed the draft AND the company is not paused
                         in long-term memory. Anything unverified
                         fails; the gate never guesses.
    action='checklist' -> run the gate, then turn the verdict into a
                         one-page checklist: allowed -> 5 verified
                         items + 4 pending human items (job still
                         open, salary/location, resume version, flip
                         the status to applied afterwards); denied ->
                         a fix list, one concrete action per failed
                         check. Read-only: never writes the ledger,
                         never changes a status, never submits.
    action='approve' -> record a human approval for app_id (append-only
                         ledger data/approvals.json), then report the
                         gate verdict. Approving alone never submits.
    action='revoke'  -> record a human revocation, then report the gate.
    verdict / checker_passed are the pipeline's own outputs, passed in
    by the caller ('' / None = unknown -> the gate denies). The gate
    itself never submits an application: allowed=True means a human may
    submit it in their own browser.
    """
    from . import guardrails

    if not app_id:
        raise ValueError("submission_gate needs app_id")
    if action == "approve":
        record = guardrails.approve(app_id, approver=approver, note=note)
        return {"action": "approve", "record": record,
                "gate": guardrails.check_submission(
                    app_id, verdict=verdict or None,
                    checker_passed=checker_passed)}
    if action == "revoke":
        record = guardrails.revoke(app_id, approver=approver, note=note)
        return {"action": "revoke", "record": record,
                "gate": guardrails.check_submission(
                    app_id, verdict=verdict or None,
                    checker_passed=checker_passed)}
    if action == "check":
        return guardrails.check_submission(
            app_id, verdict=verdict or None, checker_passed=checker_passed)
    if action == "checklist":
        from . import submission_checklist
        return submission_checklist.checklist_for(
            app_id, verdict=verdict or None, checker_passed=checker_passed)
    raise ValueError(f"unknown action: {action} (use 'check', 'checklist', 'approve' or 'revoke')")


def daily_brief() -> dict:
    """Iteration 2026-12-05 tool: one printable morning brief.

    Composes plan_today (milestone 6) + daily_summary (milestone 5) +
    the submission readiness of every `materials_ready` application
    (iterations 27-28) into a single dict. Read-only: it loads the
    durable store once and writes nothing. Use when the user asks for
    today's brief / morning brief / what to do today.
    """
    from .daily_brief import build_brief

    return build_brief()


# Registry: name -> python function. The agent loop dispatches through this dict.
TOOL_FUNCTIONS = {
    "get_preferences": get_preferences,
    "estimate_cost": estimate_cost,
    "fetch_jobs": fetch_jobs,
    "score_jobs": score_jobs,
    "draft_materials": draft_materials,
    "track_applications": track_applications,
    "plan_today": plan_today,
    "typed_decisions": typed_decisions,
    "score_jobs_batch": score_jobs_batch,
    "draft_materials_cascade": draft_materials_cascade,
    "draft_materials_checked": draft_materials_checked,
    "draft_materials_traced": draft_materials_traced,
    "submission_gate": submission_gate,
    "daily_brief": daily_brief,
    "cache_stats": cache_stats,
}

# Schemas in Anthropic Messages API format: name + description + input_schema (JSON Schema).
# The *description* matters a lot: the LLM decides whether/when to call a tool based on it.
TOOL_SCHEMAS = [
    {
        "name": "get_preferences",
        "description": "Get the user's job-search criteria: target roles, locations, minimum base salary, and excluded companies. Call this before judging whether a job is a good fit.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "estimate_cost",
        "description": "Estimate the total LLM API cost for processing a number of job postings, given average input/output tokens per job.",
        "input_schema": {
            "type": "object",
            "properties": {
                "num_jobs": {"type": "integer", "description": "How many jobs to process"},
                "input_tokens_per_job": {"type": "integer"},
                "output_tokens_per_job": {"type": "integer"},
            },
            "required": ["num_jobs"],
        },
    },
    {
        "name": "fetch_jobs",
        "description": "Fetch job postings from a source, deduplicate them, and store them locally in data/jobs.json with source URL and fetch timestamp. Use source='sample' for the offline sample file, or source='greenhouse' with a board token for a company's public Greenhouse board. Safe to run repeatedly: duplicates are skipped.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["sample", "greenhouse"], "description": "Where to fetch jobs from"},
                "board": {"type": "string", "description": "Greenhouse board token, required when source='greenhouse'"},
            },
            "required": [],
        },
    },
    {
        "name": "score_jobs",
        "description": "Score job postings against the user's criteria using hard rules first, then structured scoring, downgrading low-confidence results to needs_review for human decision. Use source='eval' to run the labelled evaluation set and report accuracy, or source='store' to score jobs already stored in data/jobs.json. Never submits an application.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["eval", "store"], "description": "Which jobs to score: the labelled eval set, or the stored jobs"},
            },
            "required": [],
        },
    },
    {
        "name": "track_applications",
        "description": "Track job applications in the durable store (data/applications.json) using a finite state machine. Use action='summary' for the daily summary: counts by status, applications parked in needs_review for a human, stale applied/replied applications, interviews in progress, and a one-line tasks/steps/cost accounting that flags over-cap runs for human review. Use action='transition' with app_id and to to record a legal status move; illegal moves are refused. Never submits or withdraws an application in the real world.",
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["summary", "transition"], "description": "What to do: daily summary, or record one status transition"},
                "app_id": {"type": "string", "description": "Application id, required for action='transition'"},
                "to": {"type": "string", "description": "New status, required for action='transition'"},
                "note": {"type": "string", "description": "Optional note stored in the transition history"},
            },
            "required": [],
        },
    },
    {
        "name": "plan_today",
        "description": "Build today's ordered action plan for the job search as typed decisions (action enum + target + confidence + reasons). Reads the durable application store and long-term memory (human decisions that still bind, e.g. paused companies) from disk; decisions below 0.7 confidence are returned as needs_review for a human. Use when the user asks what to do next, for today's plan, or for priorities. Proposes only — never executes, submits, or messages anyone.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "draft_materials",
        "description": "Draft tailored application points for a job, grounded only in retrieved resume chunks (RAG): every point cites its resume evidence, and requirements with no resume evidence are reported as gaps instead of being invented. With source='eval' and no case_id, compares cheap vs mid vs strong extraction tiers (recall, gap accuracy, grounded rate, cost per grounded point). With a case_id like 'eval-m01', generates one draft; extract_tier picks its extraction tier ('cheap', 'mid', or 'strong'). Drafts only — never submits an application.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["eval"], "description": "Use 'eval' for the tier-comparison evaluation set"},
                "case_id": {"type": "string", "description": "Optional labelled case id (e.g. 'eval-m01') to generate a single draft for"},
                "extract_tier": {"type": "string", "enum": ["cheap", "mid", "strong"], "description": "Extraction tier for a single draft: 'cheap' (exact hits only), 'mid' (common paraphrases), 'strong' (full synonyms)"},
            },
            "required": [],
        },
    },
    {
        "name": "draft_materials_cascade",
        "description": "Draft tailored application points using cascade extraction (FrugalGPT-style): start with the cheap extraction tier and escalate to mid, then strong, only while fewer than min_requirements requirements have been found. With source='eval' and no case_id, reports cascade recall, gap accuracy, grounded rate, cost, per-case tiers tried, and recall at min_requirements 3 vs 4. With a case_id like 'eval-m05', generates one draft carrying the cascade audit trail. Drafts only — never submits an application.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["eval"], "description": "Use 'eval' for the cascade evaluation set"},
                "case_id": {"type": "string", "description": "Optional labelled case id (e.g. 'eval-m05') to generate a single draft for"},
                "min_requirements": {"type": "integer", "description": "Escalate while fewer than this many requirements are found (default 4)"},
            },
            "required": [],
        },
    },
    {
        "name": "draft_materials_checked",
        "description": "Draft tailored application points with an independent checker step (solver / checker split): cascade extraction generates the draft, then a separate checker re-derives the JD requirements and resume evidence from the raw inputs and verifies 5 rules (requirement really in the JD, cited chunk covers the requirement, quote verbatim, gaps really lack evidence, no requirement silently dropped). On failure it repairs once from the checker's structured failure list and re-checks; a draft that still fails comes back flagged needs_human=True. With source='eval' and no case_id, reports baseline pass rate, detection and repair rates on 8 hand-built bad drafts, and checked-pipeline cost/steps. With a case_id like 'eval-m01', generates one checked draft. Drafts only — never submits an application.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["eval"], "description": "Use 'eval' for the checker evaluation set"},
                "case_id": {"type": "string", "description": "Optional labelled case id (e.g. 'eval-m01') to generate a single checked draft for"},
                "min_requirements": {"type": "integer", "description": "Cascade escalation threshold: escalate while fewer than this many requirements are found (default 4)"},
            },
            "required": [],
        },
    },
    {
        "name": "draft_materials_traced",
        "description": "Draft tailored application points inside a run trace with a hard per-run cost cap (governance): each run gets a trace_id and a per-step log (step name, model tier, input/output tokens, cost, running total), saved append-only to data/traces.jsonl for later audit. With source='eval' and no case_id, runs the trace eval (5 labelled cases under the normal $0.10 cap plus one forced over-cap run at $0.001 that must stop, ship no draft, and flag needs_human). With source='summary', rolls up saved traces: runs, total cost, over-cap runs, most expensive run. With a case_id like 'eval-m01', generates one checked draft inside a trace; if the run crosses max_cost_usd it stops and returns no draft. Drafts only — never submits an application.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["eval", "summary"], "description": "Use 'eval' for the trace + cost-cap evaluation, or 'summary' for the rollup over saved traces"},
                "case_id": {"type": "string", "description": "Optional labelled case id (e.g. 'eval-m01') to generate a single traced draft for"},
                "max_cost_usd": {"type": "number", "description": "Hard per-run cost ceiling in USD (default 0.10, about 2x a healthy checked run)"},
            },
            "required": [],
        },
    },
    {
        "name": "typed_decisions",
        "description": "Return today's job-search plan as a batch of typed decisions in the Gemini Decisions API shape: one 'choice' question per application (pick the next action from the 8 planner actions, every option scored), one 'noul' yes/no question per decision (probability it can auto-execute, equal to its confidence), and one batch 'score' grading the whole plan, plus the batch cost estimate (shared input billed once, output tokens free). Use when the user asks for today's decisions, the typed plan, or the batch cost. Proposes only — never executes, submits, or messages anyone.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "score_jobs_batch",
        "description": "Score many job postings as ONE batch of typed choice questions (Decisions-API shape): one 'choice' question per job (verdict = match / no_match / needs_review, winner = the pipeline's final verdict after hard rules and the confidence threshold, score = confidence), plus one batch 'score' (mean confidence). The report also compares the batch cost against one LLM call per job — the shared input (criteria) is billed once per batch instead of once per job. Use source='eval' for the labelled evaluation set or 'store' for jobs in data/jobs.json. Use when the user asks to batch-score jobs or compare batch vs per-job cost. Scores only — never submits an application.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": ["eval", "store"], "description": "Which jobs to batch-score: the labelled eval set, or the stored jobs"},
            },
            "required": [],
        },
    },
    {
        "name": "daily_brief",
        "description": "One printable morning brief for today: the ordered plan (typed decisions), the progress summary (counts by status, needs_review, stale applications, in-interview list, one-line cost accounting), and the submission readiness of every application whose status is materials_ready (ready -> 5 verified + 4 pending human items; not ready -> a fix list). It composes the existing plan, summary, gate and checklist tools; it adds no new logic and never writes anything — read-only. Use when the user asks for today's brief, the morning brief, or what to do today.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "cache_stats",
        "description": "Look at the shared scoring cache (iteration 30-32): action='stats' returns size, hits, misses, hit rate, evictions, expired entries and estimated dollars saved, plus a one-line Chinese summary. action='clear' manually invalidates it — drops every cached verdict (returns how many) and deletes the persisted cache file (data/cache.json) so entries cannot resurrect on the next process start; counters are kept. The cache persists across restarts (write-through to data/cache.json), but the file is derived data — deleting it only loses already-saved scoring calls, never truth. Use when the user asks about the cache, hit rate, or savings.",
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["stats", "clear"], "description": "Show cache stats, or clear all cached verdicts"},
            },
            "required": [],
        },
    },
    {
        "name": "submission_gate",
        "description": "The hard guardrail in front of submitting a job application (deterministic code, not a prompt): action='check' runs the gate for one application id and reports allowed=true only when ALL five checks pass — a human approval is recorded in the append-only ledger, the tracking status is materials_ready, the scoring verdict is 'match', the checker passed the draft, and the company is not paused in long-term memory; anything unverified fails, and the gate never submits anything itself (allowed means a human may submit it in their own browser). action='checklist' runs the gate and turns the verdict into a one-page submission checklist: allowed -> 5 verified items plus 4 pending human items the reviewer must tick in their own browser (job still open, salary/location, resume version, flip the status to applied afterwards); denied -> a fix list with one concrete action per failed check. action='approve' records a human approval (with approver and note) and action='revoke' records a revocation; both re-report the gate afterwards. Use when the user asks whether an application may be submitted, for approval, for the submission guardrail, or for a submission checklist. Pass verdict ('match'/'no_match'/'needs_review') and checker_passed (true/false) from the pipeline's own outputs; leaving them out means unknown, and the gate denies.",
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["check", "checklist", "approve", "revoke"], "description": "What to do: run the gate, build the submission checklist, record a human approval, or record a revocation"},
                "app_id": {"type": "string", "description": "Application id, e.g. 'app:sample:101'"},
                "approver": {"type": "string", "description": "Who approved/revoked (default 'human')"},
                "note": {"type": "string", "description": "Optional note stored in the approval ledger"},
                "verdict": {"type": "string", "enum": ["", "match", "no_match", "needs_review"], "description": "Scoring verdict from the pipeline; empty means unknown and the gate denies"},
                "checker_passed": {"type": ["boolean", "null"], "description": "Whether the checker passed the draft; null means unknown and the gate denies"},
            },
            "required": ["app_id"],
        },
    },
]


def dispatch_tool(name: str, args: dict):
    """Execute one tool call. Raises KeyError for unknown tools (agent must handle it)."""
    if name not in TOOL_FUNCTIONS:
        raise KeyError(f"unknown tool: {name}")
    return TOOL_FUNCTIONS[name](**args)
