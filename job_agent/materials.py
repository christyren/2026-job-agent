"""Milestone 4: tailored application materials — RAG over the resume,
model routing (cheap extraction / strong generation), step cap + token log.

Pipeline (the order is the lesson, again):
1. EXTRACT (routed tier). Pull the JD's requirements out as a list.
   This is classification/extraction: bounded, repetitive, verifiable —
   exactly the work a cheap model is good enough for. Offline we simulate
   three tiers: cheap = exact keyword hits only; mid = exact hits PLUS
   the three most common paraphrases; strong = exact hits PLUS the full
   synonym map ("event streaming" -> Kafka). The eval below measures
   the recall gap instead of us guessing which tier is "good enough".
2. RETRIEVE (no LLM at all). For each requirement, find resume chunks
   whose keyword list covers it. This is the R in RAG: the facts come
   from data/resume_chunks.json (built from her real resume PDF),
   never from the model's memory.
3. GENERATE (strong tier). Build application points ONLY from retrieved
   chunks. Every point must carry evidence_chunk_id + an evidence_quote
   that is a verbatim substring of that chunk. A requirement with no
   retrieved chunk goes to `gaps` — the system says "resume has no
   evidence for this" instead of inventing experience. That grounding
   check is deterministic code (verify_grounding), not a prompt plea.
4. BUDGET. Every pipeline run goes through RunBudget: a hard max_steps
   cap (a runaway loop cannot burn money) and a token/cost log per step,
   so cost is computed per *successful task* (grounded points produced),
   not just per token — the routing question is "what does one usable
   draft cost on each tier?", and the eval answers it with numbers.

Prices below are TEACHING EXAMPLES in the same style as tools.estimate_cost
— re-check the vendor pricing page before quoting them anywhere real.
Nothing here submits an application; output is a draft for human review.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# ------------------------------------------------------------- model routing
# Static routing: task type -> tier. Extraction is cheap-tier work;
# generation (the prose a recruiter actually reads) is strong-tier work.
MODEL_TIERS = {
    "cheap": {  # extraction / classification / formatting
        "model_example": "small/fast model (e.g. Haiku-class)",
        "input_price_per_million": 1.0,   # teaching example, re-check vendor page
        "output_price_per_million": 5.0,  # teaching example, re-check vendor page
    },
    # Iteration 2026-11-14: the middle tier. Gemini 4 Hydrogen (2026-11-12)
    # is Google's fast executor tier: $1.50 in / $7.50 out per million
    # tokens, flat across the whole 1M-token context window, 2.5x faster
    # than Gemini 3.8 Flash, and in Cursor + Devin on launch day.
    # It sits between cheap and strong on price — the question this
    # iteration answers is whether it also sits between them on recall,
    # and what that middle is actually worth per grounded point.
    "mid": {  # fast executor tier: common paraphrases, not the rare ones
        "model_example": "Gemini 4 Hydrogen (fast executor tier)",
        "input_price_per_million": 1.5,   # Google blog 2026-11-12, flat over 1M ctx
        "output_price_per_million": 7.5,  # same source
    },
    "strong": {  # generation / ambiguous reasoning
        "model_example": "large model (e.g. Opus-class)",
        "input_price_per_million": 5.0,   # teaching example, re-check vendor page
        "output_price_per_million": 25.0,  # teaching example, re-check vendor page
    },
}
TASK_ROUTING = {"extract_requirements": "cheap", "generate_points": "strong"}

MAX_STEPS_PER_TASK = 6  # hard cap: extract + retrieve + generate + verify <= this

# Canonical requirements we know how to look for, lower-cased for matching.
REQUIREMENT_VOCAB = [
    "Java", "Python", "C#", "TypeScript", "Angular", "distributed systems",
    "REST API", "microservices", "Kafka", "AWS", "Azure", "SQL", "Docker",
    "CI/CD", "Spark", "ASP.NET Core", "Spring Boot", "Go", "Kubernetes",
    "GraphQL", "React", "machine learning",
]
# Strong tier only: phrases a JD uses that mean a vocab term without naming it.
SYNONYM_MAP = {
    "event streaming": "Kafka",
    "message queue": "Kafka",
    "stream processing": "Kafka",
    "api design": "REST API",
    "cloud infrastructure": "AWS",
    "relational database": "SQL",
    "containerization": "Docker",
    "containerised": "Docker",
    "decoupled services": "microservices",
}
# Mid tier only: the three most common paraphrases — a strict subset of
# SYNONYM_MAP. The mid tier is "cheap + the paraphrases you see every
# day"; the rarer ones (message queue / stream processing / decoupled
# services / containerised ...) stay strong-only. That is the whole
# bet of a middle tier: most JDs phrase things the common way, so most
# of the recall gain is already in these three lines — and the eval
# below measures exactly how much of the gap they close.
MID_SYNONYM_MAP = {
    "event streaming": "Kafka",
    "api design": "REST API",
    "relational database": "SQL",
}

# Iteration 2026-11-15: cascade (FrugalGPT-style). Instead of picking ONE
# tier up front, start cheap and escalate ONLY when the extraction looks
# thin: fewer than MIN_REQUIREMENTS requirements found. The trigger is a
# heuristic, not a proof — a JD can look fine (3 direct hits) and still
# hide a paraphrase — so the threshold itself is a tunable parameter and
# the eval below measures recall at MIN_REQUIREMENTS=3 vs 4. Tiers are
# nested (cheap synonym map is a subset of mid's, which is a subset of
# strong's), so escalating never LOSES a requirement already found.
CASCADE_TIERS = ("cheap", "mid", "strong")
MIN_REQUIREMENTS = 4  # escalate while fewer than this many requirements found

MATERIAL_SCHEMA = {
    "type": "object",
    "properties": {
        "job_company": {"type": "string"},
        "points": {"type": "array", "items": {"type": "object"}},
        "gaps": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["job_company", "points", "gaps"],
    "additionalProperties": False,
}


def estimate_tokens(text: str) -> int:
    """Rough offline token estimate (~4 chars/token for English). Good enough
    to compare tiers; a real integration reads usage from the API response."""
    return max(1, math.ceil(len(text) / 4))


def tier_cost_usd(tier: str, input_tokens: int, output_tokens: int) -> float:
    t = MODEL_TIERS[tier]
    return round(
        input_tokens / 1_000_000 * t["input_price_per_million"]
        + output_tokens / 1_000_000 * t["output_price_per_million"], 6)


@dataclass
class RunBudget:
    """Step cap + token log for one task run. The agent-loop max_steps idea
    from milestone 1, applied per pipeline task, with accounting attached."""
    max_steps: int = MAX_STEPS_PER_TASK
    steps: int = 0
    log: list[dict] = field(default_factory=list)

    def step(self, name: str, tier: str, input_text: str, output_text: str) -> dict:
        self.steps += 1
        if self.steps > self.max_steps:
            raise RuntimeError(
                f"step cap exceeded: {self.steps} > {self.max_steps} "
                f"(refusing to keep spending on step {name!r})")
        entry = {
            "step": self.steps, "name": name, "tier": tier,
            "input_tokens": estimate_tokens(input_text),
            "output_tokens": estimate_tokens(output_text),
        }
        entry["cost_usd"] = tier_cost_usd(tier, entry["input_tokens"], entry["output_tokens"])
        self.log.append(entry)
        return entry

    @property
    def total_cost_usd(self) -> float:
        return round(sum(e["cost_usd"] for e in self.log), 6)


# ------------------------------------------------------------------- resume
@dataclass
class ResumeChunk:
    id: str
    section: str
    text: str
    keywords: list[str]

    def covers(self, requirement: str) -> bool:
        r = requirement.lower()
        return any(r == k.lower() or r in k.lower() for k in self.keywords)


def load_resume_chunks(path: Path = DATA_DIR / "resume_chunks.json") -> list[ResumeChunk]:
    with open(path, encoding="utf-8") as f:
        return [ResumeChunk(**c) for c in json.load(f)]


def retrieve(requirement: str, chunks: list[ResumeChunk]) -> ResumeChunk | None:
    """Keyword retrieval: first chunk whose keywords cover the requirement.
    Deliberately simple — at 8 chunks, embeddings would be ceremony.
    The interface (requirement -> chunk | None) is what a vector store
    would later replace without touching the generation code."""
    for chunk in chunks:
        if chunk.covers(requirement):
            return chunk
    return None


# ---------------------------------------------------------------- extraction
def extract_requirements(job: dict, tier: str = "cheap") -> list[str]:
    """Pull requirements from the JD text. tier='cheap': exact vocab hits
    only. tier='mid': exact hits PLUS the three common paraphrases in
    MID_SYNONYM_MAP. tier='strong': exact hits PLUS the full SYNONYM_MAP.
    Order follows the vocab list so results are deterministic and
    diff-able in eval."""
    if tier not in MODEL_TIERS:
        raise ValueError(f"unknown tier: {tier}")
    text = (str(job.get("title", "")) + " " + str(job.get("description", ""))).lower()
    found: list[str] = []
    for term in REQUIREMENT_VOCAB:
        if term.lower() in text:
            found.append(term)
    synonym_map = {"mid": MID_SYNONYM_MAP, "strong": SYNONYM_MAP}.get(tier, {})
    for phrase, term in synonym_map.items():
        if phrase in text and term not in found:
            found.append(term)
    return found


def extract_requirements_cascade(job: dict,
                                 min_requirements: int = MIN_REQUIREMENTS) -> dict:
    """Cascade extraction: try cheap first; while fewer than
    min_requirements requirements are found and a stronger tier remains,
    re-extract on the next tier. Returns the final requirements plus the
    audit trail (which tiers ran, where it stopped, whether it escalated).
    Every attempt is billed at its own tier's price — a cascade that
    escalates twice pays for three extractions, which is exactly the
    cost the eval has to weigh against the recall it buys."""
    tiers_tried: list[str] = []
    requirements: list[str] = []
    for tier in CASCADE_TIERS:
        requirements = extract_requirements(job, tier=tier)
        tiers_tried.append(tier)
        if len(requirements) >= min_requirements or tier == CASCADE_TIERS[-1]:
            break
    return {"requirements": requirements,
            "tiers_tried": tiers_tried,
            "final_tier": tiers_tried[-1],
            "escalated": len(tiers_tried) > 1}


# ---------------------------------------------------------------- generation
def verify_grounding(points: list[dict], chunks: list[ResumeChunk]) -> list[dict]:
    """Deterministic faithfulness check: every point must cite a real chunk
    and quote it verbatim. Returns the list of violations (empty = grounded).
    This runs AFTER generation and can veto it — a prompt saying 'do not
    hallucinate' cannot veto anything."""
    by_id = {c.id: c for c in chunks}
    violations = []
    for p in points:
        chunk = by_id.get(p.get("evidence_chunk_id", ""))
        if chunk is None:
            violations.append({"point": p.get("requirement"), "why": "unknown chunk id"})
        elif p.get("evidence_quote", "") not in chunk.text:
            violations.append({"point": p.get("requirement"), "why": "quote not in chunk"})
    return violations


def validate_materials(raw: dict) -> dict:
    if not isinstance(raw, dict) or set(raw.keys()) != set(MATERIAL_SCHEMA["required"]):
        raise ValueError("materials must have exactly: job_company, points, gaps")
    if not isinstance(raw["points"], list) or not isinstance(raw["gaps"], list):
        raise ValueError("points and gaps must be lists")
    for p in raw["points"]:
        if set(p.keys()) != {"requirement", "evidence_chunk_id", "evidence_quote", "point"}:
            raise ValueError(f"bad point shape: {sorted(p.keys())}")
    return raw


def _anchor_pos(text_lower: str, anchor_lower: str) -> int:
    """First occurrence of anchor that starts at a word boundary.

    "SQL" must anchor on "SQL Server", not inside "MySQL" — so a hit
    whose preceding char is alphanumeric is skipped and the search
    continues. Falls back to the first occurrence of any kind, so a
    term that only ever appears glued to another word still matches.
    """
    start = 0
    first = -1
    while True:
        i = text_lower.find(anchor_lower, start)
        if i < 0:
            return first
        if first < 0:
            first = i
        if i == 0 or not text_lower[i - 1].isalnum():
            return i
        start = i + 1


# Iteration 2026-11-22: KWIC window. Sentence-level quotes still carry
# unrelated list items ("Data and messaging: SQL Server, MySQL, NoSQL,
# S3, Kafka, Azure Service Bus and Event Hubs, SQS and SNS" — the Kafka
# evidence is one item in a 108-char list). Keep this many chars of
# context on each side of the matched term, cut at separator boundaries.
QUOTE_WINDOW_CHARS = 30

# Iteration 2026-11-23: adaptive window. One fixed 30-char window is a
# compromise that is too generous for a 345-char sentence (it still
# leaves 60+ chars of list around the term) and too eager to cut a
# 60-char one (there is nothing to trim — the whole sentence IS the
# context). Scale the window to the sentence instead: short sentences
# come back whole, medium ones keep 30, long ones get 20.
SHORT_SENTENCE_CHARS = 80
LONG_SENTENCE_CHARS = 150
LONG_WINDOW_CHARS = 20


# Iteration 2026-11-24: density-aware window. Length alone is a blunt
# signal: a 345-char sentence can be prose with a list tail, while a
# 104-char sentence can be nothing but a list. Tighten one notch when
# the ANCHOR is buried in a list — at least this many separators
# (", ", "; ", ": ") within the length band's base window around it.
# Threshold picked by measuring the real sentences: the integration
# sentence has 0 separators near "Substrate" (its 9 items all sit
# after "services,"), Kafka 5, REST API 4, Spark 4, CI/CD 5 — so 4
# separates "anchor with a couple of neighbours" from "anchor buried
# in a list". Counting the whole sentence instead would misfire on
# the integration sentence and tighten it to 15, cutting "Query" off
# its quote for nothing.
# Iteration 2026-11-25: 4 -> 5. The sensitivity run showed 4 was
# trimming real context, not just list padding: at 4, REST API lost
# its "distributed systems" lead-in (45 -> 24 chars) and Spark lost
# "data pipelines" / ", APIs" (49 -> 38). Both sit exactly on the
# boundary, and what got cut was signal. At 5 only Kafka (5),
# CI/CD (5) and Docker (6) stay tight — pure item lists where the
# cut loses nothing — while REST API and Spark keep their fuller
# quotes. Cost of the fuller quotes: strong per grounded point
# $0.000582 -> $0.000606 (+4%, ~$0.005 on 200 jobs) — noise-level.
# Lesson: a threshold is a claim about where signal ends and noise
# begins; moving it one notch and re-measuring is how you check it.
# Iteration 2026-11-27: 5 -> 7 probed and reverted (sweep complete:
# 4 -> 5 -> 6 -> 7). At 7, Docker (6) also drops out of "dense":
# "Linux, CI/CD, Docker, CloudFormation" (38) -> "DevOps: Linux,
# CI/CD, Docker, CloudFormation, CDK" (49) — the extra 11 chars are
# the "DevOps: " list label plus one more item (CDK), again not
# context. Kafka (5) still does not move (cut pinned by the adjacent
# ", ", same as at 6); CI/CD stays at its 6-probe value (45). Recall
# unchanged 70%/85%/100%, checker still 8/8 + 8/8, but strong cost
# per grounded point rose $0.000606 -> $0.000649 (+7%) for zero
# recall gain. Four notches swept, the knob is saturated: 5 is the
# last setting that buys readability without paying for list items.
# Decision: keep 5, and stop sweeping this threshold — the next
# improvement has to come from a different factor (see
# docs/threshold-sensitivity.md, experiment 3), not a fifth notch.
# Iteration 2026-11-28: 2x2 factorial (threshold 5 vs 6 x LONG_WINDOW 20
# vs 30), experiments/factorial_2x2.py. (5,30) == (6,30) word for word:
# when LONG_WINDOW equals the base window, the dense tightening does
# nothing for medium sentences and the only long sentence is non-dense
# at both thresholds, so the threshold knob goes completely dead in the
# W30 column. Kafka is invariant in all four cells (both cuts pinned by
# adjacent separators). Keep 5 / 20; record the pair together, not the
# threshold alone. See docs/threshold-sensitivity.md, experiment 4.
# Iteration 2026-11-29: window-25 single-point probe (threshold stays
# 5), experiments/window_25_probe.py. 7/7 predictions exact: Docker
# 36 -> 49 and Substrate 32 -> 49 (both the same strings as W30),
# the other five quotes unchanged. CI/CD stays 28 by ONE char: its
# right-hand ", " at 44 needs end >= 46, but end = 20+25 = 45, and
# rfind's half-open end skips it -- it flips at window 26, not 25.
# The window knob is not monotone per quote: each quote flips at its
# own window (Docker 21, Substrate 21, CI/CD 26). Cost lands between
# W20 and W30 (strong $0.000625). Decision unchanged: keep 5 / 20.
# See docs/threshold-sensitivity.md, experiment 5.
# Iteration 2026-12-01: window 27-30 four-cell probe (threshold stays
# 5), experiments/window_27_30_probe.py. 12/12 predictions exact:
# SQL flips at 27 (44 -> 48, its SECOND flip -- the first was at 23,
# already behind us at W26, so the 11/30 note "flip points in 27-30"
# was half wrong: one quote can have several flip points); W28 flips
# NOTHING (empty cell, byte-identical to W27); microservices flips at
# 29 (37 -> 51); ASP.NET Core flips at 30 (38 -> 53). Cost lands
# exactly on the measured W30 values: strong $0.000649 per grounded
# point, checked pipeline $0.012213 -- the 11/30 cost miss is fully
# explained, and the probe scope finally matches the cost scope.
# Responsibility, AutoFA-style: an eval-coverage failure (probe scope
# != metric scope), owned by the probe design, not the window code.
# Decision unchanged: keep 5 / 20. The window knob is now fully
# swept: every quote's flip points are located (Kafka none, CI/CD 26,
# Docker 21, Substrate 21, SQL 23/27, microservices 29, ASP.NET Core
# 30). See docs/threshold-sensitivity.md, experiment 7.
# Iteration 2026-12-02: base-window probe (QUOTE_WINDOW_CHARS 30 ->
# 15), experiments/base_window_15_probe.py. One knob, two effects:
# the density neighbourhood shrinks (no anchor in the corpus stays
# dense -- counts 5-6 drop to 2-4) AND the non-dense medium window
# shrinks with it. Results: Kafka 23 -> 16 "NoSQL, S3, Kafka",
# Docker 36 -> 13 "CI/CD, Docker", Spark 49 -> 20 "using Spark,
# PySpark", SQL 37 -> 10 "SQL Server"; REST API 45 -> whole sentence
# 104 (stub fallback: 9 < anchor+4); CI/CD 28, microservices 37,
# ASP.NET Core 38, Substrate 32, Java 54 all UNCHANGED. Strong cost
# $0.000649 -> $0.000529, checked $0.012213 -> $0.01004. 10/11 quote
# predictions exact (Kafka hand-slip: start=39 is "NoSQL", not
# "S3"); 8 red tests, 7 predicted (missed the REST API pin in
# test_checker.py). Gotcha found while probing: QUOTE_WINDOW_CHARS
# is only a DEFAULT argument of _adaptive_window, bound once at def
# time -- monkeypatching the module attribute changes nothing; the
# probe edits the file value and runs in a fresh subprocess.
# Decision unchanged: keep 30 / 20 / 5. See
# docs/threshold-sensitivity.md, experiment 8.
DENSE_NEIGHBORHOOD_SEPARATORS = 5
DENSE_WINDOW_CHARS = 15


def _neighborhood_separators(sentence: str, pos: int, anchor_len: int,
                             window: int) -> int:
    """Separators sitting within `window` chars of the anchor at `pos`
    (the anchor itself plus `window` chars on each side). This is the
    density that matters: separators far from the anchor are items the
    snippet never reaches anyway."""
    seps = (", ", "; ", ": ")
    start = max(0, pos - window)
    end = min(len(sentence), pos + anchor_len + window)
    return sum(sentence.count(sep, start, end) for sep in seps)


def _adaptive_window(sentence_len: int,
                     base: int = QUOTE_WINDOW_CHARS,
                     dense: bool = False) -> int:
    """Window size for a sentence of `sentence_len` chars.

    <= 80 chars: return the length itself, so _kwic_snippet's
    start/end math covers the whole sentence and nothing is cut.
    81-150 chars: the usual 30, or 20 when the anchor is buried in a
    list (`dense`). > 150 chars: 20, or 15 when dense. Short sentences
    ignore `dense` — the whole sentence IS the context.
    """
    if sentence_len <= SHORT_SENTENCE_CHARS:
        return sentence_len
    if sentence_len <= LONG_SENTENCE_CHARS:
        return LONG_WINDOW_CHARS if dense else base
    return DENSE_WINDOW_CHARS if dense else LONG_WINDOW_CHARS


def _kwic_snippet(sentence: str, anchors: list[str],
                  window: int | None = None) -> str:
    """Keyword-in-context snippet: the matched term plus `window` chars
    of context on each side, cut at separator boundaries (", ", "; ",
    ": ") so the snippet never ends mid-phrase like "ASP.NET" without
    its " Core". Still a verbatim substring of the sentence — the
    grounding veto (quote must appear in the chunk) keeps passing, and
    evidence_supports_requirement never reads the quote at all, so no
    checker rule can turn red because a quote got shorter. If the
    sentence already fits inside the window, it comes back unchanged;
    if trimming would leave less than the term plus a little context,
    the whole sentence is kept instead of a stub. `window=None` means
    "pick it from the sentence length and the anchor's neighbourhood"
    (_adaptive_window + _neighborhood_separators); pass a number only
    to pin one window for a test.
    """
    lowered = sentence.lower()
    pos, anchor = -1, ""
    for a in anchors:
        i = _anchor_pos(lowered, a.lower())
        if i >= 0:
            pos, anchor = i, a
            break
    if pos < 0:
        return sentence
    if window is None:
        # Measure density around the anchor with the length band's base
        # window first, then tighten one notch only if the anchor is
        # buried in a list. The anchor search above runs first because
        # the density metric needs its position.
        base = _adaptive_window(len(sentence))
        dense = (_neighborhood_separators(sentence, pos, len(anchor), base)
                 >= DENSE_NEIGHBORHOOD_SEPARATORS)
        window = _adaptive_window(len(sentence), dense=dense)
    start = max(0, pos - window)
    end = min(len(sentence), pos + len(anchor) + window)
    if start == 0 and end == len(sentence):
        return sentence  # already fits in the window
    seps = (", ", "; ", ": ")
    if start > 0:
        # Move forward past the first separator at/after start that
        # still sits before the anchor; otherwise the first space.
        cut = -1
        for sep in seps:
            j = sentence.find(sep, start, pos)
            if j != -1 and (cut == -1 or j < cut):
                cut = j + len(sep)
        if cut != -1:
            start = cut
        else:
            nxt = sentence.find(" ", start, pos)
            if nxt != -1:
                start = nxt + 1
    if end < len(sentence):
        # Move back to the last separator before end that still sits
        # after the anchor; otherwise the last space.
        cut = -1
        anchor_end = pos + len(anchor)
        for sep in seps:
            j = sentence.rfind(sep, anchor_end, end)
            if j != -1 and j > cut:
                cut = j
        if cut != -1:
            end = cut
        else:
            prv = sentence.rfind(" ", anchor_end, end)
            if prv != -1:
                end = prv
    snippet = sentence[start:end].strip(" ,;:")
    if len(snippet) < len(anchor) + 4:
        return sentence
    return snippet


def _minimal_quote(chunk: ResumeChunk, requirement: str) -> str:
    """Quote only the keyword-in-context snippet that mentions the
    requirement.

    Iteration 2026-11-21: the generator used to paste the whole chunk
    (up to ~385 chars) into every point; the repair path has quoted
    minimally since 2026-11-20, and the two paths disagreed about what
    a point looks like. That iteration made both paths quote the same
    sentence. Iteration 2026-11-22 goes one level finer: inside that
    sentence, keep only the matched term plus ~30 chars of context on
    each side (KWIC snippet), cut at separator boundaries. The snippet
    is still a verbatim substring of the chunk, so evidence_verbatim
    still passes; evidence_supports_requirement never reads the quote
    (it checks the chunk's keywords), so trimming it cannot make that
    rule easier or harder — it only changes what the human reader
    sees, and shrinks the token log, so cost per grounded point drops
    again. Falls back to the full chunk text when no single sentence
    mentions the requirement. Lives here (not in checker.py) because
    the generator needs it too and checker.py already imports from
    here — the other direction would be a circular import.
    """
    req = requirement.lower()
    sentences = re.split(r"(?<=[.!?])\s+", chunk.text.strip())
    for sent in sentences:
        if req in sent.lower():
            return _kwic_snippet(sent, [requirement])
    # The requirement's wording may differ from the chunk's wording:
    # try any keyword that covers the requirement.
    for sent in sentences:
        covering = [k for k in chunk.keywords
                    if req in k.lower() and k.lower() in sent.lower()]
        if covering:
            return _kwic_snippet(sent, covering)
    return chunk.text


def _finish_materials(job: dict, chunks: list[ResumeChunk],
                      requirements: list[str], budget: RunBudget,
                      extract_tier: str, cascade: dict | None = None) -> dict:
    """Steps 2-3 shared by the fixed-tier and cascade pipelines:
    retrieval + grounded generation, then the grounding veto."""
    # Step 2 (no LLM): retrieval + grounded generation.
    # Offline, the 'strong model' is simulated by composing each point
    # directly from the retrieved chunk text — which is also exactly the
    # constraint a real strong-model prompt would carry.
    points, gaps = [], []
    for req in requirements:
        chunk = retrieve(req, chunks)
        if chunk is None:
            gaps.append(req)  # no evidence in resume -> say so, never invent
        else:
            quote = _minimal_quote(chunk, req)
            points.append({
                "requirement": req,
                "evidence_chunk_id": chunk.id,
                "evidence_quote": quote,
                "point": f"For {req}: {quote}",
            })
    budget.step("retrieve_and_generate", TASK_ROUTING["generate_points"],
                " ".join(p["evidence_quote"] for p in points) or "(no chunks)",
                " ".join(p["point"] for p in points) or "(no points)")

    # Step 3 (no LLM): grounding veto
    violations = verify_grounding(points, chunks)
    budget.step("verify_grounding", "cheap", json.dumps(points), json.dumps(violations))
    if violations:
        raise ValueError(f"ungrounded points slipped through: {violations}")

    draft = validate_materials({
        "job_company": str(job.get("company", "?")), "points": points, "gaps": gaps})
    result = {**draft, "extract_tier": extract_tier,
              "steps_used": budget.steps, "token_log": budget.log,
              "total_cost_usd": budget.total_cost_usd,
              "cost_per_grounded_point_usd": (
                  round(budget.total_cost_usd / len(points), 6) if points else None)}
    if cascade is not None:
        result["cascade"] = cascade
    return result


def generate_materials(job: dict, chunks: list[ResumeChunk] | None = None,
                       extract_tier: str = "cheap",
                       budget: RunBudget | None = None) -> dict:
    """Full milestone-4 pipeline for one job. Returns the validated draft
    plus the budget log (steps, tokens, cost) for inspection."""
    chunks = chunks if chunks is not None else load_resume_chunks()
    budget = budget if budget is not None else RunBudget()
    jd_text = str(job.get("description", ""))

    # Step 1 (routed tier): extraction. The budget must log the tier that
    # actually ran — earlier code logged "strong" for anything not cheap,
    # which would have billed the new mid tier at strong prices.
    requirements = extract_requirements(job, tier=extract_tier)
    budget.step("extract_requirements", extract_tier,
                jd_text, json.dumps(requirements))

    return _finish_materials(job, chunks, requirements, budget, extract_tier)


def generate_materials_cascade(job: dict, chunks: list[ResumeChunk] | None = None,
                               min_requirements: int = MIN_REQUIREMENTS,
                               budget: RunBudget | None = None) -> dict:
    """Cascade version of generate_materials: extraction escalates
    cheap -> mid -> strong while fewer than min_requirements are found.
    Each extraction attempt is its own budget step (worst case 3 extract
    steps + generate + verify = 5, still inside MAX_STEPS_PER_TASK=6).
    The draft carries the cascade audit trail so the eval — and a human —
    can see exactly where it stopped and what the extra attempts cost."""
    chunks = chunks if chunks is not None else load_resume_chunks()
    budget = budget if budget is not None else RunBudget()
    jd_text = str(job.get("description", ""))

    cascade = extract_requirements_cascade(job, min_requirements=min_requirements)
    for tier in cascade["tiers_tried"]:
        budget.step("extract_requirements", tier,
                    jd_text, json.dumps(extract_requirements(job, tier=tier)))

    return _finish_materials(job, chunks, cascade["requirements"], budget,
                             cascade["final_tier"], cascade=cascade)
