"""Iteration 34: semantic cache -- "same meaning counts as a hit".

Iteration 33 finished the exact cache: the key is a hash of EVERY input
score_job() reads, so a JD that changes by one word is a new key and is
re-scored. That is correct -- and it is also wasteful in one specific
way: the same job is often reposted with the JD reworded ("build
distributed systems" becomes "develop distributed systems", the
paragraphs reordered, a sentence trimmed). The verdict would be
identical, but the exact key misses and we pay for a full re-score.

A semantic cache fixes that by comparing MEANING instead of bytes:
turn the job text into a vector, and if the new text is close enough
(cosine similarity above a threshold) to a cached text, serve the
stored verdict.

Concepts for today:

* Embedding (向量化): text -> a list of numbers (a vector) where
  "similar meaning" becomes "small angle between vectors". Production
  systems use a real embedding model (all-MiniLM-L6-v2,
  text-embedding-3-small, ...). This module has NO API key and NO new
  dependency, so it uses the honest stand-in: a TF (term-frequency)
  vector -- one dimension per word, value = how many times the word
  appears. Word order is lost, but "same words, different order" still
  scores ~1.0, which is exactly the repost case we want to catch.
  The vectorizer is a swappable function (see ``vectorize``): when a
  real embedding model arrives, only that one function changes --
  the lookup, the threshold and the guards stay the same. Milestone 4
  did the same trick with the retriever interface.
* Cosine similarity (余弦相似度): cos = dot(a, b) / (|a| * |b|).
  1.0 = identical word mix, 0.0 = no word in common. It measures the
  ANGLE between two vectors, not their length -- a long JD and a short
  JD with the same words score 1.0. That is why it is the standard
  similarity for embeddings, and why it is also blind to things a
  bag of words cannot see (see the trap below).
* Threshold as a precision dial (阈值是精度旋钮): 0.90 is the
  starting point from the references. Too low and near-misses slip
  through as hits (wrong verdict, served with confidence); too high
  and nothing ever hits (the cache is decoration). The right value is
  measured on YOUR traffic, not copied from a blog -- today's demo
  prints the actual scores of paraphrase pairs vs near-miss pairs so
  the gap is visible, not assumed.
* The near-miss trap (词袋看不见否定与缺失): a JD that drops the
  sponsorship sentence shares almost every word with the original --
  cosine ~0.91 -- but the scorer's confidence differs by 0.15
  (milestone 3: sponsorship mentioned is worth +0.15). Pure
  similarity would serve the old 0.95 confidence for a JD that only
  deserves 0.80. So a semantic hit ALSO requires the decisive flags
  to agree (sponsorship mentioned? long JD?) and every NON-TEXT
  scoring input to be identical (salary, years, role_type, location,
  prefs). The semantic layer is only allowed to forgive WORDING
  differences in the text -- never a real input change. That is
  iteration 33's rule, kept: the snapshot boundary does not move,
  only the text comparison inside it gets softer.
* Same company only: two different companies never share a verdict,
  however similar their JDs look. A semantic hit is "the same job,
  reworded", not "a similar-sounding job".
* Linear scan is fine at this scale (capacity 100, one scan per
  miss), and it is HONEST about its cost: O(n) per lookup. At 10k+
  entries the scan costs more than a fresh LLM call -- production
  swaps the scan for an ANN index (FAISS / HNSW / Redis Search).
  The lookup interface does not change when that happens.

What this iteration deliberately does NOT do: it does not wire the
semantic layer into tools.score_jobs yet (exact cache stays the
production path; semantic lookup is opt-in through
cached_score_job_semantic). It does not call any embedding API.

Iteration 35 (2026-12-11) -- the wiring: tools.score_jobs('store')
now scores through this module (exact -> semantic -> fresh), so the
three-level stats become the tool reply. The shared SemanticCache is
one module-level singleton wrapping the shared ResultCache, with a
re-wrap guard: reset_shared_cache() replaces the underlying instance,
and get_shared_semantic_cache() notices the wrapper is stale and
re-wraps instead of scoring against a dead cache.

Iteration 36 (2026-12-12) -- the skill-words guard: decisive_flags
gains a third flag, "skills" (the set of SKILL_TERMS present in the
text). A repost that swaps one decisive skill word -- Kafka ->
RabbitMQ, Java -> Golang -- is refused even at cosine ~0.97 and
re-scored. Old cache entries (iterations 34-35, flags without
"skills") can never semantic-match again -- exact-hit only, same
conservative degradation as iteration 34's no-meta entries.

Iteration 37 (2026-12-13) -- the warn band (警告区间): between the
warn floor (0.85) and the accept threshold (0.90) a candidate is
NEITHER served NOR silently re-scored -- it is flagged "warn". The
lookup returns the candidate so the caller can see it, but
cached_score_job_semantic still pays for a fresh score; the row's
kind="warn" tells the tool reply "a near-match existed, we did not
trust it, a human should look". This is the explainx pattern
("human review queue for similarities between configured warn band
and accept threshold") and the same shape as milestone 3's
needs_review: the system does not decide when it is not sure, it
parks the case where a human can see it. A warn costs one scoring
call (~$0.011) -- the same as a plain miss -- and buys a paper
trail: the similarity, the candidate verdict, and the fresh verdict
are all on the row, so a reviewer can later ask "was 0.87 actually
safe to serve?" and answer from data instead of from a feeling.
The band only fires when ALL the guards already pass (same company,
same non-text snapshot, same decisive flags): a near-miss that
fails a guard is a plain miss, never a warn -- the guards decide
TRUST, the band decides CONFIDENCE.

Iteration 38 (2026-12-14) -- warn ledger + calibration, and the
title guard it found. Every warn now appends a ledger event
(similarity, candidate verdict/confidence, fresh verdict/confidence,
agree?) so "was the candidate right?" is countable, not anecdotal.
Running the calibration pairs (job_agent/cache_calibration.py)
exposed a guard hole no threshold can fix: changing ONLY the title
"Backend Engineer" -> "Platform Engineer" keeps cosine at 0.953
(the description is untouched) but flips the verdict match ->
no_match, because the scorer's fit reads the title. The wrong pairs
were the MOST similar pairs in the set, so raising the threshold
made the false-hit rate worse, not better. Fix: decisive_flags gains
"title_role" + "target_title" -- the title facts the scorer reads.
Old entries (flags without them) can never semantic-match again,
same conservative degradation as iterations 34/36/37.

Iteration 39 (2026-12-15) -- the warn ledger goes to disk. Iteration
38's ledger was session state, so the "30 clean samples" clock reset
on every restart and could never be reached. Now SemanticCache takes
an optional warn_ledger_path: existing events load at construction
(stats survive the restart; hit counters still reset -- they are
session statistics, samples are observations), and every new warn is
appended to data/warn_ledger.jsonl and fsynced before the score
returns. The file is append-only JSONL (WAL shape) because a warn
event is truth-like -- an observation that cannot be recomputed --
unlike data/cache.json, which is derived and may fail soft to empty.
See job_agent/warn_ledger.py for the full reasoning. No path given =
session-only ledger, exactly iteration 38 behaviour (tests, demo).

Iteration 40 (2026-12-16) -- the body-location guard. The location
FIELD is already in the non-text snapshot, so "Seattle, WA" ->
"Austin, TX" can never semantic-hit. But a repost can keep the field
and move the job in the BODY: "... Sponsorship available. This role
is based in Austin." Today's heuristic scorer reads only the field,
so it cannot see that sentence; a future LLM scorer reads the whole
JD and can. The guard rule from iterations 36/38 -- whatever the
scorer reads, the guard must cover -- therefore extends to facts a
scorer COULD read: decisive_flags gains "body_locations" (curated
city terms found in the text) and "work_modes" (remote / hybrid /
onsite). A body that gains or loses a city or a work mode is refused
and re-scored, even at cosine ~0.95. Over-refusal is the known cost
("remote debugging" in a JD would count as a work mode); a miss
costs one scoring call, a false hit serves a verdict for a job in
the wrong city. Old entries (flags without the new fields) can
never semantic-match again, same conservative degradation.

Iteration 41 (2026-12-17) -- the negation guard. "Sponsorship
available" -> "No visa sponsorship is available" is a one-word
meaning flip at cosine ~0.93, and the old flag
(sponsorship_mentioned=True) was IDENTICAL on both sides: a keyword
check cannot see a "no". decisive_flags gains "sponsorship_stance"
(offered / refused / mixed / mentioned / unstated) from curated
phrase patterns, so a repost that flips the stance is refused and
re-scored. Same lesson as iterations 36/38/40, one level deeper:
similarity measures shared topic, the guard must check the words
that decide the answer -- and negation is the smallest such word.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

from job_agent.cache import (
    DEFAULT_SCORER_VERSION,
    EST_SCORING_COST_USD_PER_CALL,
    ResultCache,
    cache_key_for_job,
    get_shared_cache,
    scoring_inputs_snapshot,
    _norm_text,
)
from job_agent.scoring import score_job
from job_agent.warn_ledger import (
    DEFAULT_WARN_LEDGER_PATH,
    event_disagreement_kind,
    append_warn_event,
    load_warn_events,
    make_warn_event,
)

# Starting point from the references (production semantic caches
# typically run 0.90-0.95). Tune on your own traffic, not on a blog.
DEFAULT_SEMANTIC_THRESHOLD = 0.90

# Warn band floor (iteration 37): a candidate scoring in
# [WARN, THRESHOLD) is flagged, not served. Below WARN it is a plain
# miss -- too far to even be interesting. Both numbers are dials, and
# the band between them is where the tuning data lives: every warn
# row carries the similarity AND the fresh verdict, so the next
# tuning round can ask "how often was the candidate right?" instead
# of guessing.
DEFAULT_WARN_THRESHOLD = 0.85

# Small English stopword list: words that carry no scoring meaning.
# Dropping them keeps "the", "and", "we are looking for" from inflating
# similarity between two unrelated JDs.
STOPWORDS = frozenset("""
    a an the and or of to in on for with we you our your is are was were
    be been being will would can could should this that these those it its
    as at by from about into over under after before between through
    looking join team role work experience years plus per
""".split())

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SPONSORSHIP_RE = re.compile(r"sponsor|visa|work authorization")


# ------------------------------------------------- decisive skill vocabulary
# Iteration 36: the skill-words guard. The TF bag of words cannot tell a
# "requirement word" from filler: swap ONE word -- Java -> Golang,
# Kafka -> RabbitMQ -- and cosine similarity stays ~0.97, but the job
# is a different job FOR HER (iteration 35's exercise left this open).
# So a semantic hit now also requires the SET of decisive skill terms
# to be identical. The vocabulary is grounded in her own stack
# (resume chunks keywords + prefs["skills"]) plus the backend terms
# that actually appear in the JDs she applies to. It is a curated
# list, not a dictionary: edit it when her stack or the market moves.
# Deliberate exclusions: bare "go" (matches ordinary English -- "we
# are going to..."), "c" and "r" (single letters). A term that cannot
# be matched safely is left OUT; the guard only fires on terms it can
# prove are present.
SKILL_TERMS = frozenset({
    # Languages
    "java", "python", "c#", "c++", "typescript", "javascript", "golang",
    "ruby", "rust", "scala", "kotlin", "sql",
    # Frameworks / runtimes
    "spring boot", "asp.net core", "asp.net", "react", "angular", "node.js",
    # Cloud / infra
    "aws", "azure", "gcp", "kubernetes", "docker", "terraform", "ecs",
    "ci/cd",
    # Messaging / data
    "kafka", "rabbitmq", "sqs", "sns", "redis", "postgresql", "postgres",
    "mysql", "mongodb", "dynamodb", "elasticsearch", "spark", "pyspark",
    # Concepts that change the fit (matched as whole phrases)
    "rest api", "graphql", "grpc", "microservices", "distributed systems",
    "machine learning", "data pipelines", "nosql",
})

# Same skill, two spellings -- canonicalize so a reword is not refused
# for spelling. This is milestone 4's SYNONYM_MAP idea, one line.
_SKILL_ALIASES = {"postgresql": "postgres"}

# Whole-term match with lookarounds, not \b: "c#" and "node.js" end in
# non-word characters, so \b would never match them. The lookarounds
# also stop "java" from matching inside "javascript" -- the scorer's
# substring check (milestone 3) has exactly that bug; this guard does
# not inherit it.
_SKILL_PATTERNS = {
    term: re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")
    for term in SKILL_TERMS
}


def skill_terms(text: str) -> frozenset:
    """Decisive skill terms present in the text (whole-term match).

    "Java and Kafka" -> frozenset({"java", "kafka"}). "javascript"
    does NOT yield "java". Ordinary English ("we are going to")
    yields nothing -- "go" is not in the vocabulary on purpose.
    The input is normalized first (lowercase + whitespace collapsed),
    so callers can pass raw JD text; decisive_flags passes the
    already-normalized canonical text.
    """
    text = _norm_text(text)
    found = set()
    for term, pattern in _SKILL_PATTERNS.items():
        if pattern.search(text):
            found.add(_SKILL_ALIASES.get(term, term))
    return frozenset(found)


# ------------------------------------------------- body location vocabulary
# Iteration 40: cities + work modes mentioned in the JD BODY. Same
# shape as SKILL_TERMS -- a curated list, whole-term match, edit it
# when her target geography moves (Canada cities included: her
# search now runs Canada-first). Deliberate exclusions: state
# abbreviations ("wa", "ca" -- too ambiguous as bare tokens) and
# "office" alone ("home office support" is a benefit, not a mode).
LOCATION_TERMS = frozenset({
    # US tech hubs she applies to
    "seattle", "bellevue", "redmond", "kirkland", "portland",
    "san francisco", "bay area", "silicon valley", "san jose",
    "los angeles", "san diego", "new york", "austin", "denver",
    "chicago", "boston", "atlanta", "dallas", "houston", "phoenix",
    "salt lake city", "raleigh", "pittsburgh", "minneapolis",
    # Canada (2026-12-15: Canada-first search)
    "toronto", "vancouver", "waterloo", "ottawa", "montreal",
    "calgary", "edmonton",
})

# Work mode is a location fact too: remote -> hybrid changes whether
# the job is takeable at all. Spellings canonicalize to one term,
# like postgresql -> postgres in the skill guard.
_WORK_MODE_ALIASES = {
    "remote": "remote", "hybrid": "hybrid",
    "on-site": "onsite", "onsite": "onsite", "on site": "onsite",
    "in-office": "onsite", "in office": "onsite",
}

_LOCATION_PATTERNS = {
    term: re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")
    for term in LOCATION_TERMS
}
_WORK_MODE_PATTERNS = {
    term: re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")
    for term in _WORK_MODE_ALIASES
}


# ------------------------------------------------- sponsorship stance
# Iteration 41: mentioned != offered. "No visa sponsorship" contains
# the keyword and means the opposite. Curated phrase patterns, same
# shape as the other guards; ambiguous mentions stay "mentioned" and
# only match other ambiguous mentions.
_SPONSORSHIP_REFUSED = re.compile(
    r"no (?:visa |work authorization )?sponsorship"
    r"|sponsorship (?:is )?not (?:available|offered|provided)"
    r"|sponsorship unavailable"
    r"|(?:unable|cannot|can not|not able) to sponsor"
    r"|do(?:es)? not (?:offer |provide )?sponsor"
    r"|without (?:visa )?sponsorship")
_SPONSORSHIP_OFFERED = re.compile(
    r"sponsorship (?:is )?(?:available|offered|provided)"
    r"|will sponsor|we sponsor|sponsor work visas?")


def sponsorship_stance(text: str) -> str:
    """offered / refused / mixed / mentioned / unstated (iteration 41).

    "Sponsorship available" -> offered; "No visa sponsorship" ->
    refused; both phrases -> mixed (a human should look, and mixed
    only ever matches mixed); keyword with no stance phrase ->
    mentioned; no keyword at all -> unstated.
    """
    text = _norm_text(text)
    refused = bool(_SPONSORSHIP_REFUSED.search(text))
    offered = bool(_SPONSORSHIP_OFFERED.search(text))
    if refused and offered:
        return "mixed"
    if refused:
        return "refused"
    if offered:
        return "offered"
    return "mentioned" if _SPONSORSHIP_RE.search(text) else "unstated"


# ------------------------------------------------- body years required
# Iteration 42: numbers are the other classic blind spot. The
# years_required FIELD is guarded by the non-text snapshot, but a
# repost can keep the field and change the body: "3+ years of
# experience" -> "8+ years of experience" is one digit, cosine
# ~0.99, and it crosses her max-4-years line. Similarity measures
# topic; the digit decides. So the years stated in the body are
# extracted and must match exactly, same shape as the other guards.
# Only experience-context numbers count: "founded 10 years ago" and
# "401(k)" must not fire. Spelled-out numbers ("five years") are a
# known blind spot of the curated patterns, maintained like the
# other vocabularies.
_BODY_YEARS_PATTERNS = (
    re.compile(r"(\d{1,2})\s*\+?\s*(?:years|yrs)\.?\s+(?:of\s+)?"
               r"(?:relevant\s+|professional\s+|industry\s+|software\s+|"
               r"backend\s+|engineering\s+|hands-on\s+)*experience"),
    re.compile(r"(?:at least|minimum(?: of)?|min\.?)\s+(\d{1,2})\s*\+?\s*"
               r"(?:years|yrs)"),
    re.compile(r"experience[:\s]+(\d{1,2})\s*\+?\s*(?:years|yrs)"),
)


def body_years_required(text: str) -> list[int]:
    """Years-of-experience numbers stated in the JD body (iteration 42).

    "Requires 3+ years of experience" -> [3]; "at least 5 years" ->
    [5]; no such statement -> []. Sorted unique, compared as a
    whole: any added, dropped or changed number refuses the hit.
    """
    text = _norm_text(text)
    found = set()
    for pattern in _BODY_YEARS_PATTERNS:
        found.update(int(n) for n in pattern.findall(text))
    return sorted(found)


def body_location_facts(text: str) -> dict:
    """Location facts stated in the JD body (iteration 40).

    "Based in Austin, hybrid" -> {"body_locations": ["austin"],
    "work_modes": ["hybrid"]}. The location FIELD is guarded
    separately by the non-text snapshot; this covers what the body
    says, which today's heuristic scorer cannot read but an LLM
    scorer would. Known over-refusal: "remote debugging" counts as
    remote -- the guard refuses and re-scores rather than guess.
    """
    text = _norm_text(text)
    cities = sorted(t for t, p in _LOCATION_PATTERNS.items()
                    if p.search(text))
    modes = sorted({_WORK_MODE_ALIASES[t]
                    for t, p in _WORK_MODE_PATTERNS.items()
                    if p.search(text)})
    return {"body_locations": cities, "work_modes": modes}


# ------------------------------------------------------------------ vectors
def tokenize(text: str) -> list[str]:
    """Lowercase, split on non-alphanumerics, drop stopwords.

    "Senior Backend Engineer (Java)" -> ["senior", "backend", "engineer",
    "java"]. Single letters and pure stopwords never become dimensions.
    """
    return [t for t in _TOKEN_RE.findall(_norm_text(text))
            if t not in STOPWORDS and len(t) > 1]


def tf_vector(text: str) -> dict[str, float]:
    """Term-frequency vector: one dimension per surviving word.

    Stand-in for a real embedding: same interface (text -> vector),
    no API key, no dependency. A real model returns dense floats
    instead of word counts; cosine similarity does not care.
    """
    counts = Counter(tokenize(text))
    total = sum(counts.values())
    if total == 0:
        return {}
    return {token: n / total for token, n in counts.items()}


def cosine_similarity(a: dict[str, float], b: dict[str, float]) -> float:
    """cos(a, b) = dot / (|a| * |b|). 1.0 = same word mix, 0.0 = disjoint.

    Empty vector on either side -> 0.0 (nothing to compare), never a
    division by zero and never a hit on an empty JD.
    """
    if not a or not b:
        return 0.0
    dot = sum(a[t] * b[t] for t in a.keys() & b.keys())
    if dot == 0.0:
        return 0.0
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb)


# ------------------------------------------------------- what gets compared
def canonical_job_text(job: dict) -> str:
    """The text whose MEANING is compared: title + description."""
    return _norm_text(f"{job.get('title', '')} {job.get('description', '')}")


_TARGET_TITLE_KEYWORDS = ("backend", "software engineer ii", "sde2",
                          "sde ii", "software engineer, backend")


def title_facts(job: dict) -> dict:
    """The title facts the scorer reads (iteration 38).

    Mirrors scoring.py: hard_filter infers role_type from the title
    (frontend/mobile/data-science -> excluded) and heuristic_scorer
    gives +0.55 fit when the title hits a target keyword. The title
    is excluded from the non-text snapshot (it is text), so without
    these flags a title-only change sails through every guard at
    cosine 0.953 while flipping the verdict.
    """
    explicit = str(job.get("role_type") or "").strip().lower()
    title = str(job.get("title", "")).lower()
    if explicit:
        role = explicit
    elif "frontend" in title or "front-end" in title or "front end" in title:
        role = "frontend-only"
    elif "ios" in title or "android" in title or "mobile" in title:
        role = "mobile-only"
    elif "data scientist" in title or "data science" in title:
        role = "data-science-only"
    else:
        role = "backend"
    return {"title_role": role,
            "target_title": any(kw in title for kw in _TARGET_TITLE_KEYWORDS)}


def decisive_flags(job: dict) -> dict:
    """The scoring inputs a bag of words cannot see.

    Mirrors heuristic_scorer (milestone 3): confidence +0.15 if the
    text mentions sponsorship / visa / work authorization, +0.15 if
    the description is >= 80 chars. Two texts can be 0.91 similar
    and still disagree on these -- a JD that drops the sponsorship
    sentence is the textbook case. A semantic hit requires the
    flags to AGREE, so a wording change can never smuggle in a
    confidence change. The guard is deliberately conservative: it
    refuses whenever it cannot PROVE the decisive facts are the
    same, and the job is simply re-scored (a miss costs money,
    a false hit costs a wrong answer).

    Iteration 36 adds the third flag, "skills": the set of decisive
    skill terms present in the text (see SKILL_TERMS). Iteration 35
    left this hole open -- "Java" -> "Golang" keeps cosine ~0.97
    and the old sponsorship/length flags agree, so the old guard
    would have served the old verdict for a job that asks for a
    language she does not list. The skill set is compared as a
    whole: one term added or dropped refuses the hit. Over-refusal
    is possible (a true synonym the vocabulary does not know, e.g.
    "RESTful API" for "REST API", is refused and re-scored) -- that
    is the documented trade: a miss costs one scoring call, a false
    hit costs a wrong answer served with confidence.
    """
    text = canonical_job_text(job)
    return {
        "sponsorship_mentioned": bool(_SPONSORSHIP_RE.search(text)),
        "long_description": len(str(job.get("description", ""))) >= 80,
        "skills": sorted(skill_terms(text)),
        **title_facts(job),  # iteration 38: title_role + target_title
        **body_location_facts(text),  # iteration 40: body city + mode
        "sponsorship_stance": sponsorship_stance(text),  # iteration 41
        "body_years": body_years_required(text),  # iteration 42
    }


def nontext_snapshot(job: dict, prefs: dict | None = None) -> str:
    """Iteration 33's snapshot MINUS the text fields.

    Every scoring input EXCEPT title/description, canonicalized to one
    JSON string. A semantic hit requires this to be byte-identical:
    salary, years, role_type, location, company, url and the prefs
    fields the scorer reads must all be unchanged. Only the wording
    of the text is allowed to differ -- that is the whole point of
    this layer, and also its whole limit.
    """
    snapshot = scoring_inputs_snapshot(job, prefs)
    job_part = {k: v for k, v in snapshot["job"].items()
                if k not in ("title", "description")}
    canonical = json.dumps({"job": job_part, "prefs": snapshot["prefs"]},
                           sort_keys=True, ensure_ascii=False)
    return canonical


def semantic_meta(job: dict, prefs: dict | None = None) -> dict:
    """Everything a semantic lookup needs, stored beside the verdict.

    Kept in the ResultCache entry's ``meta`` (iteration 32's file
    format carries it, old files just have no meta and can never
    semantic-match -- they still exact-hit). The verdict stays the
    truth; this is the index that finds it by meaning.
    """
    return {
        "text": canonical_job_text(job),
        "nont": nontext_snapshot(job, prefs),
        "flags": decisive_flags(job),
        "company": _norm_text(job.get("company", "")),
    }


# ------------------------------------------------------------------- cache
class SemanticCache:
    """Exact cache first, semantic match second, miss last.

    Wraps a ResultCache (iteration 30-33). ``lookup`` returns
    (kind, result, score) where kind is "exact" | "semantic" | None.
    A semantic hit refreshes the matched entry's LRU position (it was
    just used) and is counted separately from exact hits, so the
    stats show how much of the saving came from meaning vs bytes.
    """

    def __init__(self, cache: ResultCache | None = None,
                 threshold: float = DEFAULT_SEMANTIC_THRESHOLD,
                 warn_threshold: float = DEFAULT_WARN_THRESHOLD,
                 vectorize=tf_vector,
                 warn_ledger_path=None):
        if not 0.0 <= threshold <= 1.0:
            raise ValueError(f"threshold must be in [0, 1], got {threshold}")
        if not 0.0 <= warn_threshold < threshold:
            raise ValueError(
                f"warn_threshold must be in [0, threshold), got "
                f"{warn_threshold} (threshold={threshold})")
        self.cache = cache if cache is not None else ResultCache()
        self.threshold = threshold
        self.warn_threshold = warn_threshold
        self.vectorize = vectorize
        self.exact_hits = 0
        self.semantic_hits = 0
        self.warns = 0
        self.misses = 0
        # Iteration 38: one event per warn -- similarity, candidate,
        # fresh, agree. Iteration 39: with a warn_ledger_path the
        # events are loaded from disk here and appended back on every
        # warn, so samples survive restarts. Losing them would lose
        # tuning evidence that cannot be recomputed -- unlike the
        # counters above, which are session statistics and reset.
        self.warn_ledger_path = warn_ledger_path
        self.warn_ledger: list[dict] = []
        self.warn_ledger_report: dict = {}
        if warn_ledger_path is not None:
            self.warn_ledger, self.warn_ledger_report = load_warn_events(
                warn_ledger_path)
        self._warn_event_ids = {e["event_id"] for e in self.warn_ledger}

    def record_warn(self, event: dict) -> bool:
        """Record one warn event in memory and (if configured) on disk.

        Returns False when this exact observation is already recorded:
        a retry or replay must not mint a second "independent" sample
        toward the 30-clean-samples rule. Disk first, then memory --
        if the append fails, the event is not counted anywhere.
        """
        if event["event_id"] in self._warn_event_ids:
            return False
        if self.warn_ledger_path is not None:
            append_warn_event(self.warn_ledger_path, event)
        self.warn_ledger.append(event)
        self._warn_event_ids.add(event["event_id"])
        return True

    # -- write -----------------------------------------------------------
    def put(self, job: dict, prefs: dict | None, result,
            scorer_version: str = DEFAULT_SCORER_VERSION,
            now: float | None = None) -> str:
        """Store a verdict WITH its semantic index. Returns the exact key."""
        key = cache_key_for_job(job, prefs, scorer_version)
        self.cache.put(key, result, now=now,
                       meta=semantic_meta(job, prefs))
        return key

    # -- read ------------------------------------------------------------
    def lookup(self, job: dict, prefs: dict | None = None,
               scorer_version: str = DEFAULT_SCORER_VERSION,
               threshold: float | None = None,
               now: float | None = None):
        """(kind, result, score) -- kind "exact" | "semantic" | "warn",
        or (None, None, best).

        Order matters: exact first (score 1.0, no judgement call),
        semantic second (best cosine above threshold, with all guards),
        warn third (best cosine in [warn_threshold, threshold), guards
        still passed -- a candidate we will NOT serve, only flag), miss
        last. Guards, in order: same company, same non-text snapshot,
        same decisive flags, cosine >= warn floor. The best score is
        returned even on a miss, so callers (and the demo) can see how
        close the miss was -- a miss at 0.89 and a miss at 0.12 are
        very different tuning signals. A warn returns the CANDIDATE
        result: the caller must not serve it as the verdict (see
        cached_score_job_semantic), but it is exactly what a human
        reviewer needs to judge "was this near-match actually safe?"
        """
        threshold = self.threshold if threshold is None else threshold
        warn_threshold = self.warn_threshold
        key = cache_key_for_job(job, prefs, scorer_version)
        exact = self.cache.get(key, now=now)
        if exact is not None:
            self.exact_hits += 1
            return "exact", exact, 1.0
        text = canonical_job_text(job)
        vector = self.vectorize(text)
        nont = nontext_snapshot(job, prefs)
        flags = decisive_flags(job)
        company = _norm_text(job.get("company", ""))
        best, best_score, best_key = None, 0.0, None
        for entry_key, value, _stored_at, meta in self.cache.live_entries(now=now):
            if not meta or not meta.get("text"):
                continue  # pre-iteration-34 entry: exact-hit only
            if meta.get("company") != company:
                continue
            if meta.get("nont") != nont:
                continue  # a real input changed (salary, years, prefs...)
            if meta.get("flags") != flags:
                continue  # wording changed a decisive fact (sponsorship...)
            score = cosine_similarity(vector, self.vectorize(meta["text"]))
            if score > best_score:
                best, best_score, best_key = value, score, entry_key
        if best is not None and best_score >= threshold:
            self.cache.touch(best_key, now=now)  # it was just used
            self.semantic_hits += 1
            return "semantic", best, round(best_score, 3)
        if best is not None and best_score >= warn_threshold:
            # Warn band (iteration 37): guards passed, but the wording
            # drifted far enough that we will not serve the old verdict
            # on similarity alone. Flag it -- do NOT touch the entry's
            # LRU position (a warn is not a use) and do NOT count it as
            # a hit (calls_saved must not include it: we are about to
            # pay for a fresh score).
            self.warns += 1
            return "warn", best, round(best_score, 3)
        self.misses += 1
        return None, None, round(best_score, 3)

    def stats(self) -> dict:
        total = self.exact_hits + self.semantic_hits + self.misses
        return {
            "size": len(self.cache),
            "exact_hits": self.exact_hits,
            "semantic_hits": self.semantic_hits,
            "warns": self.warns,
            "warn_candidate_agreed": sum(
                1 for e in self.warn_ledger if e["agree"]),
            "warn_candidate_disagreed": sum(
                1 for e in self.warn_ledger if not e["agree"]),
            # Iteration 43: split disagreements by kind (derived for
            # pre-43 ledger lines that predate the stamped field).
            "warn_verdict_flips": sum(
                1 for e in self.warn_ledger
                if event_disagreement_kind(e) == "verdict_flip"),
            "warn_confidence_only": sum(
                1 for e in self.warn_ledger
                if event_disagreement_kind(e) == "confidence_only"),
            "warn_ledger_samples": len(self.warn_ledger),
            "warn_ledger_persisted": self.warn_ledger_path is not None,
            "misses": self.misses,
            "hit_rate": round((self.exact_hits + self.semantic_hits) / total, 3)
            if total else 0.0,
            "semantic_share": round(
                self.semantic_hits / (self.exact_hits + self.semantic_hits), 3)
            if (self.exact_hits + self.semantic_hits) else 0.0,
        }

    def combined_stats(self) -> dict:
        """Three-level counters + the dollars line, in one dict.

        The tool reply (iteration 31) used ResultCache.stats(), whose
        ``hits`` counts only exact get() hits -- a semantic hit is a
        get() MISS underneath (the exact key did not match) followed by
        a vector match, so the raw cache counters undercount the saving.
        The SemanticCache counters are the source of truth for hits:
        calls_saved = exact_hits + semantic_hits. Size / capacity /
        evictions / expired still come from the underlying cache, which
        is the only one that owns entries. Counters are session stats
        (iteration 32): they reset on restart, entries do not.
        """
        base = self.cache.stats()
        s = self.stats()
        hits = s["exact_hits"] + s["semantic_hits"]
        return {**s,
                "hits": hits,
                "capacity": base["capacity"],
                "evictions": base["evictions"],
                "expired": base["expired"],
                "calls_saved": hits,
                "est_usd_saved": round(
                    hits * EST_SCORING_COST_USD_PER_CALL, 4)}


def cached_score_job_semantic(job: dict, prefs: dict, scorer,
                              sem_cache: SemanticCache,
                              scorer_version: str = DEFAULT_SCORER_VERSION,
                              threshold: float | None = None,
                              now: float | None = None,
                              trace_id: str = ""):
    """Score one job through exact + semantic cache.

    Returns (MatchResult, kind, score): kind "exact" | "semantic" |
    "warn" | "fresh". "fresh" means the scorer ran and the verdict
    was stored with its semantic index. The scorer never runs on an
    exact or semantic hit. "warn" (iteration 37) means a candidate
    sat in the warn band [warn_threshold, threshold): the cached
    verdict was NOT served -- the scorer ran and the FRESH result is
    returned -- but the kind says "a near-match existed, a human
    should look at this row". A warn costs exactly one scoring call,
    the same as a miss; what it buys is a reviewable paper trail
    (similarity + candidate + fresh verdict) instead of a silent
    re-score. Callers that want the candidate itself should call
    lookup() directly; this function deliberately returns only the
    fresh verdict, so a warn can never leak a borrowed answer into
    a downstream decision.
    """
    kind, result, score = sem_cache.lookup(
        job, prefs, scorer_version=scorer_version,
        threshold=threshold, now=now)
    if kind in ("exact", "semantic"):
        return result, kind, score
    if kind == "warn":
        # Do NOT serve the candidate. Score fresh, store it (the new
        # wording becomes a second index entry), and keep kind="warn"
        # so the row is visible as a near-match, not a plain fresh.
        fresh = score_job(job, prefs, scorer=scorer)
        # Ledger (iterations 38-39): candidate vs fresh, stamped with
        # the scorer version and thresholds in force, appended to disk
        # when a ledger path is configured. The sample is recorded
        # BEFORE the fresh verdict is stored: the observation is the
        # thing that cannot be recomputed later.
        sem_cache.record_warn(make_warn_event(
            job, score, result, fresh,
            scorer_version=scorer_version,
            threshold=sem_cache.threshold if threshold is None else threshold,
            warn_threshold=sem_cache.warn_threshold, now=now,
            trace_id=trace_id))
        sem_cache.put(job, prefs, fresh, scorer_version=scorer_version,
                      now=now)
        return fresh, "warn", score
    result = score_job(job, prefs, scorer=scorer)
    sem_cache.put(job, prefs, result, scorer_version=scorer_version, now=now)
    return result, "fresh", 0.0


def format_semantic_stats(stats: dict) -> str:
    return (f"语义缓存：{stats['size']} 条，精确命中 {stats['exact_hits']} 次 / "
            f"语义命中 {stats['semantic_hits']} 次 / 警告区间 {stats['warns']} 次 / "
            f"未命中 {stats['misses']} 次，"
            f"总命中率 {stats['hit_rate']:.1%}，语义命中占全部命中的 "
            f"{stats['semantic_share']:.1%}")


def format_combined_stats(stats: dict) -> str:
    """One line for the tool reply: three levels + dollars saved."""
    return (format_semantic_stats(stats) +
            f"，省下约 {stats['calls_saved']} 次评分调用"
            f"（约 ${stats['est_usd_saved']:.4f}）")


# --------------------------------------------- shared semantic cache (it. 35)
_SHARED_SEMANTIC_CACHE: "SemanticCache | None" = None


def get_shared_semantic_cache() -> SemanticCache:
    """The one SemanticCache the tools share, wrapping the shared ResultCache.

    Re-wrap guard: reset_shared_cache() replaces the underlying
    ResultCache instance. If this wrapper still pointed at the old one,
    the tool would score against a dead cache (writes invisible to the
    next process, reads missing fresh entries). So whenever the wrapped
    instance is not the current shared cache, build a fresh wrapper --
    counters restart with it, which is fine: counters are session stats.
    """
    global _SHARED_SEMANTIC_CACHE
    shared = get_shared_cache()
    if _SHARED_SEMANTIC_CACHE is None or _SHARED_SEMANTIC_CACHE.cache is not shared:
        # Iteration 39: the shared wrapper persists warn samples to
        # the real ledger; a re-wrap reloads them from disk, so the
        # sample count survives even though counters restart.
        _SHARED_SEMANTIC_CACHE = SemanticCache(
            cache=shared, warn_ledger_path=DEFAULT_WARN_LEDGER_PATH)
    return _SHARED_SEMANTIC_CACHE


def reset_shared_semantic_cache() -> SemanticCache:
    """Drop the shared wrapper (tests): the next get rebuilds it."""
    global _SHARED_SEMANTIC_CACHE
    _SHARED_SEMANTIC_CACHE = None
    return get_shared_semantic_cache()


def shared_semantic_stats() -> dict | None:
    """Three-level counters if a shared wrapper exists, else None.

    Read-only tools (cache_stats) use this instead of creating the
    wrapper: asking \"how is the cache doing\" must not create state.
    """
    if _SHARED_SEMANTIC_CACHE is None:
        return None
    return _SHARED_SEMANTIC_CACHE.combined_stats()


def demo() -> None:
    """Deterministic demo (fake clock, no LLM calls, no network)."""
    from job_agent.scoring import heuristic_scorer

    prefs = {"skills": ["java", "kafka", "aws", "distributed systems"],
             "preferred_locations": ["Seattle"],
             "min_base_usd": 150000}
    base = {
        "id": "sample:201", "company": "ExampleCloud",
        "title": "Backend Engineer", "location": "Seattle, WA",
        "description": ("We are looking for a backend engineer to build "
                        "distributed systems in Java on AWS with Kafka "
                        "event streaming and REST API design. Sponsorship "
                        "available for work authorization."),
        "base_salary_usd": 180000, "years_required": 3,
    }
    calls = {"n": 0}

    def counting_scorer(job, prefs):
        calls["n"] += 1
        return heuristic_scorer(job, prefs)

    sem = SemanticCache(threshold=0.90)
    t0 = 1000.0
    print("── 1. 先评一次原版 JD（fresh，评分器跑 1 次）──")
    r1, kind1, _ = cached_score_job_semantic(base, prefs, counting_scorer, sem, now=t0)
    print(f"  kind={kind1} verdict={r1.verdict} confidence={r1.confidence} "
          f"| 评分器调用 {calls['n']} 次")
    print("── 2. 同一岗位重贴、JD 换了说法（同义词 + 换顺序）──")
    reworded = dict(base, description=(
        "Backend engineer to develop distributed systems using Java on AWS, "
        "with event streaming via Kafka and REST API design. Sponsorship "
        "available for work authorization."))
    r2, kind2, s2 = cached_score_job_semantic(reworded, prefs, counting_scorer, sem, now=t0 + 1)
    print(f"  kind={kind2} score={s2} verdict={r2.verdict} "
          f"| 评分器仍是 {calls['n']} 次——意思一样，不用重算")
    print("── 3. 陷阱：删掉 sponsorship 那句话，意思看着一样 ──")
    flipped = dict(base, description=(
        "We are looking for a backend engineer to build distributed "
        "systems in Java on AWS with Kafka event streaming and REST "
        "API design."))
    sim = cosine_similarity(tf_vector(canonical_job_text(base)),
                            tf_vector(canonical_job_text(flipped)))
    r3, kind3, s3 = cached_score_job_semantic(flipped, prefs, counting_scorer, sem, now=t0 + 2)
    print(f"  两版 JD 余弦相似度 {sim:.3f}（看着几乎一样），但 kind={kind3} "
          f"score={s3}——decisive flags 不一致（sponsorship 掉了），拒绝语义命中")
    print(f"  重新评分：verdict={r3.verdict} confidence={r3.confidence} "
          f"（原版 {r1.confidence}，少了 sponsorship 的 0.15）| 评分器 {calls['n']} 次")
    print("  如果阈值只看相似度，这一分就会被错发成 0.95——省一次调用，"
          "赔一个错误答案")
    print("── 4. 真改动：薪资 $180k → $140k，意思再像也不行 ──")
    cheaper = dict(base, base_salary_usd=140000)
    r4, kind4, s4 = cached_score_job_semantic(cheaper, prefs, counting_scorer, sem, now=t0 + 3)
    print(f"  kind={kind4} verdict={r4.verdict}——非文本输入变了，语义层无权原谅")
    print("── 5. 账本：阈值 0.90 这一天的数字 ──")
    print("  " + format_semantic_stats(sem.stats()))
    print("  提醒：0.90 是起点不是答案——生产里要在自己的流量上量"
          " paraphrase 和 near-miss 两组的分数分布，再定阈值")
    print("── 6. 新陷阱（迭代 36）：只把 Kafka 换成 RabbitMQ ──")
    swapped = dict(base, description=(
        "We are looking for a backend engineer to build distributed "
        "systems in Java on AWS with RabbitMQ event streaming and REST "
        "API design. Sponsorship available for work authorization."))
    sim6 = cosine_similarity(tf_vector(canonical_job_text(base)),
                             tf_vector(canonical_job_text(swapped)))
    r6, kind6, s6 = cached_score_job_semantic(swapped, prefs, counting_scorer, sem, now=t0 + 4)
    print(f"  两版 JD 余弦相似度 {sim6:.3f}（看着几乎一样），但 kind={kind6} "
          f"score={s6}——技能词集合变了 (kafka → rabbitmq)，decisive flags "
          f"不一致，拒绝语义命中")
    print(f"  重新评分：verdict={r6.verdict} confidence={r6.confidence} "
          f"| 评分器 {calls['n']} 次")
    print("  这次重评后答案碰巧和原版一样——护栏不知道答案会不会变，"
          "它只保证「不知道就不借答案」；漏命中只花一次评分的钱，"
          "错命中赔一个错答案")
    print("── 7. 账本（含第 6 段之后）──")
    print("  " + format_semantic_stats(sem.stats()))
    print("── 8. 新区间（迭代 37）：改写幅度大了，落进警告区间 ──")
    trimmed = dict(base, description=(
        "Backend engineer, distributed systems, Java, AWS, Kafka event "
        "streaming, REST API design. Sponsorship available for work "
        "authorization. Join a small team building reliable backend "
        "services."))
    r8, kind8, s8 = cached_score_job_semantic(
        trimmed, prefs, counting_scorer, sem, now=t0 + 5)
    event = sem.warn_ledger[-1]  # 迭代 38：warn 账本自动记了一行
    print(f"  两版 JD 余弦相似度 {s8:.3f}——在警告区间 [0.85, 0.90) 内，"
          f"kind={kind8}")
    print(f"  候选结论是 {event['candidate_verdict']} "
          f"{event['candidate_confidence']}，但我们不直接用它："
          f"重新评分 verdict={r8.verdict} confidence={r8.confidence} "
          f"| 评分器 {calls['n']} 次（警告区间和 miss 一样花钱，买的是可复核）")
    print(f"  warn 账本记下：agree={event['agree']}——攒够这样的样本，"
          f"才能数「警告区间里候选错了几回」，再决定 0.90 挪不挪")
    print("── 9. 新陷阱（迭代 38 校准发现）：只改标题 ──")
    retitled = dict(base, title="Platform Engineer")
    sim10 = cosine_similarity(tf_vector(canonical_job_text(base)),
                              tf_vector(canonical_job_text(retitled)))
    r10, kind10, _ = cached_score_job_semantic(
        retitled, prefs, counting_scorer, sem, now=t0 + 6)
    print(f"  Backend Engineer → Platform Engineer，正文一字未改，"
          f"相似度 {sim10:.3f}，但 kind={kind10}，重新评分 "
          f"verdict={r10.verdict}——标题是评分器读的决定性事实，"
          f"迭代 38 已进 decisive_flags，阈值再高也拦不住它、护栏能")
    print("── 10. 账本（含第 8、9 段之后）──")
    print("  " + format_semantic_stats(sem.stats()))
    print("── 11. 新落盘（迭代 39）：warn 账本活过重启 ──")
    import tempfile
    from pathlib import Path as _Path

    from job_agent.warn_ledger import format_ledger_summary, ledger_summary
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger_path = _Path(tmpdir) / "warn_ledger.jsonl"
        sem_disk = SemanticCache(threshold=0.90,
                                 warn_ledger_path=ledger_path)
        cached_score_job_semantic(base, prefs, counting_scorer, sem_disk,
                                  now=t0 + 7)
        _r, kind11, s11 = cached_score_job_semantic(
            trimmed, prefs, counting_scorer, sem_disk, now=t0 + 8)
        print(f"  第一次进程：trimmed 重贴 kind={kind11} score={s11:.3f}，"
              f"账本样本 {sem_disk.stats()['warn_ledger_samples']} 条，"
              f"已追加落盘 {ledger_path.name}")
        # Simulate a restart: brand-new wrapper, same ledger file.
        sem_restarted = SemanticCache(threshold=0.90,
                                      warn_ledger_path=ledger_path)
        st = sem_restarted.stats()
        print(f"  重启后：命中计数器清零（warns={st['warns']}），但账本样本"
              f"还在（{st['warn_ledger_samples']} 条，候选对 "
              f"{st['warn_candidate_agreed']} 条）——计数器是会话统计，"
              f"样本是观测，两种数据的寿命不同")
        # Simulate a crash mid-append: half a JSON line at the tail.
        with open(ledger_path, "a", encoding="utf-8") as f:
            f.write('{"format": "job-agent-warn-ledger/v1", "simil')
        sem_torn = SemanticCache(threshold=0.90,
                                 warn_ledger_path=ledger_path)
        print("  崩溃撕裂最后一行后重读："
              + format_ledger_summary(ledger_summary(sem_torn.warn_ledger),
                                      sem_torn.warn_ledger_report)
              + "——撕裂的只是尾巴，之前的样本一条不少")

    print("── 12. 新陷阱（迭代 41）：只加一个 No，意思反过来 ──")
    negated = dict(base, description=base["description"].replace(
        "Sponsorship available for work authorization.",
        "No visa sponsorship is available for this role."))
    sim12 = cosine_similarity(tf_vector(canonical_job_text(base)),
                              tf_vector(canonical_job_text(negated)))
    r12, kind12, _ = cached_score_job_semantic(
        negated, prefs, counting_scorer, sem, now=t0 + 9)
    print(f"  Sponsorship available → No visa sponsorship，相似度 "
          f"{sim12:.3f}（过了 0.90），但 kind={kind12}，重新评分 "
          f"verdict={r12.verdict}——sponsorship_stance 从 offered "
          f"变 refused，护栏拒绝借旧结论")
    print("  关键词检查看不见 No：旧 flag 两边都是 mentioned=True；"
          "相似度量的是话题相同，决定答案的是那个最小的否定词")

    print("── 13. 新陷阱（迭代 42）：只改一个数字，3 年变 8 年 ──")
    years3 = dict(base, description=base["description"]
                  + " Requires 3+ years of experience.")
    cached_score_job_semantic(years3, prefs, counting_scorer, sem,
                              now=t0 + 10)
    years8 = dict(years3, description=years3["description"].replace(
        "3+ years", "8+ years"))
    sim13 = cosine_similarity(tf_vector(canonical_job_text(years3)),
                              tf_vector(canonical_job_text(years8)))
    r13, kind13, _ = cached_score_job_semantic(
        years8, prefs, counting_scorer, sem, now=t0 + 11)
    print(f"  3+ years → 8+ years，相似度 {sim13:.3f}（几乎没变），"
          f"但 kind={kind13}，重新评分 verdict={r13.verdict}"
          "——body_years 从 [3] 变 [8]，护栏拒绝借旧结论")
    print("  字段 years_required 两边都是 3、快照全过；决定答案的是"
          "正文里那个数字，它正好跨过她 4 年以下那条线")


    print("── 14. 新分账（迭代 43）：分歧分两种，危险的只有一种 ──")
    from job_agent.warn_ledger import disagreement_kind as _dk
    print(f"  match 0.95 → no_match 0.95 = "
          f"{_dk('match', 0.95, 'no_match', 0.95)}（结论翻转，"
          "借了旧答案就会做错决定）")
    print(f"  match 0.95 → match 0.80 = "
          f"{_dk('match', 0.95, 'match', 0.80)}（只有信心变，"
          "决定不变、把握变小）")
    print("  校准集 15 对里 critic（新评分）分歧 3 对：2 对结论翻转"
          "+ 1 对只有信心变——3 对全被护栏拦下；护栏通过的 8 对"
          "分歧率 0。只报一个总分歧率 20%，会把「护栏在工作」"
          "误读成「缓存很危险」。阈值 0.90 不动。")


if __name__ == "__main__":
    demo()
