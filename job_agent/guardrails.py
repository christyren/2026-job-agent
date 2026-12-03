"""Submission guardrail: the hard gate in front of "submit an application"
(iteration 27, 2026-12-03).

The idea, from this morning's AI news: AWS Greenlight (re:Invent 2026)
enforces agent rules OUTSIDE the model -- a rule written in the system
prompt is a request the model can talk itself out of; a rule checked by
deterministic code, before the action runs, is a wall. Our agent has
carried "never submit an application" as a sentence in the system prompt
since milestone 1. This module turns that sentence into a wall:

    check_submission(app_id, ...) -> {"allowed": bool, "reasons": [...]}

Deny-by-default. A submission is allowed only when EVERY check passes:
  1. human_approval -- a human recorded an approval for this app_id in
     the durable ledger (data/approvals.json). No approval on file, no
     submission. The ledger is append-only: approve() and revoke() only
     ever add records; the latest record for an app_id decides.
  2. status_ready -- the application is in the tracking store and its
     FSM status is exactly "materials_ready" (materials drafted and
     checked, not yet applied). Anything else -- new, scored, already
     applied, rejected -- cannot be submitted from here.
  3. verdict_match -- the scoring pipeline's verdict for this job is
     "match". Unknown verdict fails: the gate never guesses.
  4. materials_checked -- the checker passed the draft
     (checker_passed=True). Unknown or False fails.
  5. not_paused -- the company is not on the human's paused list in
     long-term memory (data/agent_memory.json). Unknown company fails:
     the gate cannot check what it cannot see.

None of this is decided by the LLM. The LLM may ASK for a submission;
this code answers. That split -- model proposes, code disposes -- is
the same shape as milestone 3's threshold (low confidence -> human)
and milestone 6's memory downgrade (paused -> needs_review), now
applied to the one action that costs real money and reputation.

The gate never submits anything itself. allowed=True means "a human
may now submit this application in their own browser"; the actual
click stays human, exactly as the project's standing rule requires.
"""
from __future__ import annotations

import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
APPROVALS_PATH = DATA_DIR / "approvals.json"
APPLICATIONS_PATH = DATA_DIR / "applications.json"
MEMORY_PATH = DATA_DIR / "agent_memory.json"

SUBMITTABLE_STATUS = "materials_ready"


# ---------------------------------------------------------------- ledger
def load_approvals(path: Path = APPROVALS_PATH) -> list[dict]:
    """All approval records, oldest first. Missing file = no approvals."""
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _save_approvals(records: list[dict], path: Path = APPROVALS_PATH) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def approve(app_id: str, approver: str = "human", note: str = "",
            path: Path = APPROVALS_PATH, now: str | None = None) -> dict:
    """Record a human approval. Appends only -- never edits history."""
    records = load_approvals(path)
    record = {"app_id": app_id, "kind": "approve", "approver": approver,
              "at": now or _utc_now_iso(), "note": note}
    records.append(record)
    _save_approvals(records, path)
    return record


def revoke(app_id: str, approver: str = "human", note: str = "",
           path: Path = APPROVALS_PATH, now: str | None = None) -> dict:
    """Record a human revocation. Appends only -- the approve stays in
    history; the LATEST record for the app_id decides (see is_approved)."""
    records = load_approvals(path)
    record = {"app_id": app_id, "kind": "revoke", "approver": approver,
              "at": now or _utc_now_iso(), "note": note}
    records.append(record)
    _save_approvals(records, path)
    return record


def approval_status(app_id: str, path: Path = APPROVALS_PATH) -> str | None:
    """'approved' / 'revoked' / None, from the LATEST record for app_id."""
    latest = None
    for r in load_approvals(path):
        if r.get("app_id") == app_id:
            latest = r
    if latest is None:
        return None
    return "approved" if latest.get("kind") == "approve" else "revoked"


def is_approved(app_id: str, path: Path = APPROVALS_PATH) -> bool:
    return approval_status(app_id, path) == "approved"


# ------------------------------------------------------------------ gate
def paused_companies(memory_path: Path = MEMORY_PATH) -> set[str]:
    """Companies a human paused, from long-term memory (durable, re-read
    from disk every call -- same rule as milestone 6's planner)."""
    if not Path(memory_path).exists():
        return set()
    with open(memory_path, encoding="utf-8") as f:
        entries = json.load(f)
    return {str(e.get("company", "")).lower() for e in entries
            if e.get("kind") == "paused_company" and e.get("company")}


def load_applications(path: Path = APPLICATIONS_PATH) -> dict[str, dict]:
    """The tracking store (milestone 5), keyed by app id."""
    if not Path(path).exists():
        return {}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    apps = data.get("applications", data) if isinstance(data, dict) else data
    return {a["id"]: a for a in apps if isinstance(a, dict) and "id" in a}


def check_submission(app_id: str, *, status: str | None = None,
                     verdict: str | None = None,
                     checker_passed: bool | None = None,
                     company: str | None = None,
                     paused: set[str] | frozenset | None = None,
                     approvals_path: Path = APPROVALS_PATH,
                     applications: dict[str, dict] | None = None) -> dict:
    """The gate. Every check is deterministic code reading durable state;
    the LLM's opinion is not an input. Returns allowed + per-check detail.

    Callers pass what the pipeline already computed: status from the
    tracking store, verdict from scoring, checker_passed from the
    checker. Anything not supplied is treated as UNKNOWN and fails --
    deny-by-default means "cannot verify" and "verified bad" both stop.
    Pass `applications` to avoid re-reading the store (tests do this);
    pass `paused` to inject the paused set (tests do this).
    """
    if applications is None:
        applications = load_applications()
    if paused is None:
        paused = paused_companies()
    paused = {str(p).lower() for p in paused}  # case-insensitive either way
    app = applications.get(app_id)
    if status is None and app is not None:
        status = app.get("status")
    if company is None and app is not None:
        company = app.get("company")

    checks = []
    checks.append({
        "name": "human_approval",
        "passed": is_approved(app_id, approvals_path),
        "detail": ("human approval on file" if is_approved(app_id, approvals_path)
                   else "no human approval on file for this application"),
    })
    checks.append({
        "name": "status_ready",
        "passed": status == SUBMITTABLE_STATUS,
        "detail": (f"status is {status!r}"
                   if status is not None else "application not in tracking store")
                   + (f" (need {SUBMITTABLE_STATUS!r})"
                      if status != SUBMITTABLE_STATUS else ""),
    })
    checks.append({
        "name": "verdict_match",
        "passed": verdict == "match",
        "detail": (f"scoring verdict is {verdict!r}"
                   if verdict is not None else "scoring verdict unknown")
                   + (" (need 'match')" if verdict != "match" else ""),
    })
    checks.append({
        "name": "materials_checked",
        "passed": checker_passed is True,
        "detail": ("checker passed the draft" if checker_passed is True
                   else "checker result unknown" if checker_passed is None
                   else "checker FAILED the draft -- do not submit"),
    })
    checks.append({
        "name": "not_paused",
        "passed": company is not None and company.lower() not in paused,
        "detail": ("company unknown -- cannot check paused list"
                   if company is None
                   else f"{company!r} is on the human's paused list"
                   if company.lower() in paused
                   else f"{company!r} is not paused"),
    })
    failed = [c for c in checks if not c["passed"]]
    return {
        "app_id": app_id,
        "allowed": not failed,
        "checks": checks,
        "reasons": [f"{c['name']}: {c['detail']}" for c in failed],
    }


def format_gate(result: dict) -> str:
    """One human-readable line per check + the verdict."""
    verdict = "ALLOWED -- a human may submit this in their own browser" \
        if result["allowed"] else "DENIED -- do not submit"
    lines = [f"submission gate for {result['app_id']}: {verdict}"]
    for c in result["checks"]:
        lines.append(f"  [{'ok' if c['passed'] else 'NO'}] {c['name']}: {c['detail']}")
    return "\n".join(lines)


# ------------------------------------------------------------------ demo
def demo() -> None:
    """Run the gate over the seed application store, twice: first with
    nothing approved (everything must deny), then after approving the
    one materials_ready application with a match verdict and a passed
    checker (only that one may allow). Prints the gate verdicts."""
    apps = load_applications()
    paused = paused_companies()
    print("== 1. nothing approved: every application must DENY ==")
    for app_id in sorted(apps):
        print(format_gate(check_submission(
            app_id, paused=paused, applications=apps)))
        print()
    ready = [a for a in apps.values()
             if a.get("status") == SUBMITTABLE_STATUS]
    if not ready:
        print("no materials_ready application in the seed store -- demo ends here")
        return
    target = ready[0]
    print(f"== 2. approve {target['id']} ({target.get('company')}) "
          "with verdict=match + checker passed ==")
    # Approval goes to a throwaway ledger so the demo never writes a
    # real approval into data/approvals.json.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        ledger = Path(tmp) / "approvals.json"
        approve(target["id"], approver="human (demo)", path=ledger)
        print(format_gate(check_submission(
            target["id"], verdict="match", checker_passed=True,
            paused=paused, applications=apps, approvals_path=ledger)))
        print()
        print("== 3. same approval, but the checker FAILED the draft ==")
        print(format_gate(check_submission(
            target["id"], verdict="match", checker_passed=False,
            paused=paused, applications=apps, approvals_path=ledger)))
        print()
        print("== 4. revoke the approval: the gate closes again ==")
        revoke(target["id"], approver="human (demo)", path=ledger)
        print(format_gate(check_submission(
            target["id"], verdict="match", checker_passed=True,
            paused=paused, applications=apps, approvals_path=ledger)))


if __name__ == "__main__":
    demo()
