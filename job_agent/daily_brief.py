"""Daily brief: one printable page that answers "what do I do today?"
(iteration 29, 2026-12-05).

Until now the agent had four separate answers, each behind its own
tool call:

  * plan_today        (milestone 6)  -- what should I do, in order
  * daily_summary     (milestone 5)  -- counts, stale items, interviews
  * submission gate   (iteration 27) -- may this one be submitted?
  * submission list   (iteration 28) -- what to tick before submitting

A human starting the morning had to ask four questions and stitch the
answers together by hand. This module does the stitching, once, in code.

Concepts for today:

* Orchestration (编排): composing existing tools into one workflow,
  instead of rewriting them. The brief contains NO new business logic
  about scoring, planning, or gating -- it only calls the four pieces
  that already exist and formats their outputs. When a piece improves
  (a better planner, a stricter gate), the brief improves for free.
  The opposite -- copy-pasting the planner's rules into a second
  place -- is how two versions of the truth are born.

* One snapshot (一次快照): the brief loads the durable store ONCE and
  passes the same list down to the plan, the summary, and the
  checklists. If each section re-read the disk separately, a write
  landing in between (an approval added, a status moved) could make
  section 1 disagree with section 3 about the same morning. Load once,
  pass down -- the same rule databases use when they read inside one
  transaction.

* Read-only reporting (只读汇报): building a brief never writes
  anything. It does not approve, does not move a status, does not
  touch the approval ledger. A report that silently changes state is
  a bug wearing a dashboard's clothes -- the same read-only guarantee
  iteration 28 proved for the checklist, now proved for the whole page.

Sections of the page, in order:

  1. 今日计划 -- the ordered typed decisions (plan_today).
  2. 进度汇总 -- counts by status, needs_review, stale, in-interview,
     plus the one-line cost accounting (daily_summary).
  3. 待提交就绪度 -- for every application in `materials_ready`,
     its checklist verdict: ready (5 verified + 4 to tick) or a fix
     list. Applications in any other status are NOT listed here:
     a brief that lists every application is a copy of the store,
     not a brief.
  4. 成本行 -- carried from the summary; over-cap is flagged.

`build_brief` returns a plain dict (testable); `format_brief` renders
it as printable text. Both are pure functions of the durable files.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import guardrails, planning, submission_checklist, tracking

# Sections in print order. Keep the page short on purpose: a brief
# that needs scrolling stops being read (same lesson as iteration 28's
# four-item human checklist).
SECTIONS = ("plan", "summary", "submission_readiness", "cost")


def build_brief(apps: list[dict] | None = None, today: str | None = None,
                memory_entries: list[dict] | None = None,
                run_stats: dict | None = None) -> dict:
    """Compose plan + summary + submission readiness into one dict.

    Loads the durable store ONCE (or uses the passed-in list) and hands
    the same snapshot to every section, so the page cannot disagree
    with itself. Read-only: nothing here writes any file.
    """
    if apps is None:
        apps = tracking.load_applications()
    day = today or datetime.now(timezone.utc).date().isoformat()

    plan = planning.plan_today(apps=apps, today=day,
                               memory_entries=memory_entries)
    summary = tracking.daily_summary(apps=apps, today=day,
                                     run_stats=run_stats)

    # Section 3: only `materials_ready` applications belong on the
    # to-submit page. The gate needs the store as a dict keyed by id.
    by_id = {a.get("id"): a for a in apps if a.get("id")}
    readiness = []
    for app in apps:
        if app.get("status") != "materials_ready":
            continue
        result = submission_checklist.checklist_for(
            app["id"], applications=by_id)
        readiness.append({
            "app_id": app["id"],
            "company": app.get("company", "?"),
            "ready": bool(result.get("ready")),
            "verified_count": sum(
                1 for i in result.get("items", [])
                if i.get("status") == "verified"),
            "pending_count": sum(
                1 for i in result.get("items", [])
                if i.get("status") == "pending"),
            "fix_list": result.get("fix_list", []),
        })

    needs_human = bool(
        summary.get("needs_human")
        or any(d.get("requires_human") for d in plan)
        or any(not r["ready"] for r in readiness)
    )
    return {
        "date": day,
        "plan": plan,
        "summary": summary,
        "submission_readiness": readiness,
        "cost_line": summary.get("cost_line", ""),
        "over_cap": bool(summary.get("over_cap")),
        "needs_human": needs_human,
        "total_applications": len(apps),
    }


def format_brief(brief: dict) -> str:
    """Render the brief as one printable page of Chinese text."""
    lines = [f"🗞️ 每日晨报 {brief['date']}（共 {brief['total_applications']} 条申请）"]
    if brief.get("needs_human"):
        lines.append("⚠ 今天有需要你亲自决定的事，见下面标（需人工）的条目")

    # 1. 今日计划
    lines.append("")
    lines.append("── 1. 今日计划 ──")
    for i, d in enumerate(brief["plan"], 1):
        human = "（需人工）" if d.get("requires_human") else ""
        lines.append(
            f"  {i}. [{d['action']}] {d.get('target_id', '')} "
            f"置信度 {d.get('confidence', '?')}{human}")
        for reason in d.get("reasons", [])[:2]:
            lines.append(f"     - {reason}")

    # 2. 进度汇总
    summary = brief["summary"]
    lines.append("")
    lines.append("── 2. 进度汇总 ──")
    counts = " / ".join(
        f"{k} {v}" for k, v in sorted(summary.get("by_status", {}).items()))
    lines.append(f"  状态分布：{counts or '（空）'}")
    for action in summary.get("next_actions", []):
        lines.append(f"  • {action}")

    # 3. 待提交就绪度
    lines.append("")
    lines.append("── 3. 待提交就绪度（仅 materials_ready）──")
    if not brief["submission_readiness"]:
        lines.append("  今天没有材料已就绪、等提交的申请")
    for r in brief["submission_readiness"]:
        if r["ready"]:
            lines.append(
                f"  ✓ {r['company']}（{r['app_id']}）：护栏已放行，"
                f"已核验 {r['verified_count']} 项、待你勾 {r['pending_count']} 项")
        else:
            fixes = "；".join(
                f"{f['check']}：{f['fix']}" for f in r["fix_list"])
            lines.append(
                f"  ✗ {r['company']}（{r['app_id']}）：未放行——{fixes}")

    # 4. 成本行
    lines.append("")
    lines.append(f"── 4. 成本 ──\n  {brief.get('cost_line', '')}")
    return "\n".join(lines)


def demo() -> None:
    """Print today's brief from the real durable store (read-only)."""
    print(format_brief(build_brief()))


if __name__ == "__main__":
    demo()
