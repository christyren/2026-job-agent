"""Submission checklist: what a human actually ticks off before clicking
"submit" (iteration 28, 2026-12-04).

Yesterday's guardrail (iteration 27) answers ONE question -- "may this
application be submitted?" -- with allowed True/False. That is the
machine's half of the decision. But allowed=True is not a green light to
stop thinking: the gate can only verify what lives in our own files
(approval ledger, tracking status, verdict, checker result, paused
list). It cannot open the company's careers page, cannot tell whether
the posting closed yesterday, and cannot check that the resume file you
are about to upload is the corrected one. Those checks belong to the
human, in the browser, at submit time.

So this module turns a gate verdict into a checklist with two kinds of
items, and it never mixes them up:

  * verified  -- the gate already proved it (deterministic code, from
    durable state). The human does not re-check these; re-checking
    them by hand is how "I thought I checked" mistakes happen.
  * pending   -- only a human can verify this, in their own browser,
    right now. The list is short on purpose: a checklist with twenty
    items becomes a rubber stamp (see the DZone human-in-the-loop
    piece linked in the notes -- approvals only work when they are
    rare enough that the reviewer still reads them).

And when the gate DENIES, the checklist does not print an empty page:
it prints a fix list -- one concrete next action per failed check, so
"denied" always tells you what to do next instead of just saying no.
The applied-status fix is the one from yesterday's exercise: an
application that is already `applied` is denied on purpose, and the
fix is NOT "push it through" but "take it off the to-submit list" --
a second submission is either a duplicate or a sign that someone is
routing around the tracking store.

The checklist is read-only: building one never writes the approval
ledger, never changes a tracking status, never submits anything.
allowed=True still only means "a human may now submit this in their
own browser, after ticking the pending items".
"""
from __future__ import annotations

from pathlib import Path

from . import guardrails

# Human-only checks: things no code in this repo can verify, because
# they live in the company's own careers page or in the file the human
# is about to upload. Keep this list SHORT -- four items is the whole
# point; a long list stops being read.
HUMAN_ITEMS = [
    {
        "id": "job_still_open",
        "label": "岗位仍在招：打开公司官网的岗位链接，确认没有下线或招满",
        "detail": "聚合站快照会过期，投递前以官网 careers 页为准",
    },
    {
        "id": "salary_location_fit",
        "label": "薪资 / 地点再核对一遍：base ≥ $150k、西海岸优先、公司不在排除名单",
        "detail": "对照 preferences.json 的标准，不是凭印象",
    },
    {
        "id": "resume_version",
        "label": "确认上传的是最新简历（Corrected 版：WashU GPA 3.79、北外 86.51/100）",
        "detail": "旧版 Mengyuan_Ren_Resume.pdf 仍有旧数，别再用",
    },
    {
        "id": "after_submit",
        "label": "提交后记得把 tracking 状态改成 applied",
        "detail": "不改状态，下次护栏还会把它当成「待提交」放行一次",
    },
]


def fix_for(check_name: str, app: dict | None) -> str:
    """One concrete next action for a failed gate check. Never 'try again'
    -- every denial maps to a specific human or pipeline step."""
    if check_name == "human_approval":
        return "批一次：submission_gate(action='approve', app_id=申请 id)"
    if check_name == "status_ready":
        status = (app or {}).get("status")
        if status == "applied":
            return ("已经投过了：不要重复提交——把它从待提交清单里拿掉，"
                    "护栏拒它是对的")
        if status == "needs_review":
            return "先清 needs_review：等人裁决完、状态推进了再来"
        if app is None:
            return "这份申请不在 tracking 库里：先确认 app_id / 建档再来"
        return "先把材料审完，把状态推进到 materials_ready 再来"
    if check_name == "verdict_match":
        return "先跑评分：verdict 必须是 match（unknown 也算不过）"
    if check_name == "materials_checked":
        return "先跑 checker 修好材料草稿，checker 通过再来"
    if check_name == "not_paused":
        return "公司在暂停名单里：要么在 long-term memory 里恢复它，要么换一家"
    return "人工复核这一项"


def build_checklist(app_id: str, gate_result: dict,
                    app: dict | None = None) -> dict:
    """Turn a gate verdict into a checklist.

    Denied -> {"ready": False, "blocked_by": [...], "fix_list": [...]}.
    Allowed -> {"ready": True, "items": [...]} with 5 verified items
    (one per gate check) followed by the human-only items, pending.
    """
    if not gate_result.get("allowed"):
        failed = [c for c in gate_result.get("checks", []) if not c["passed"]]
        return {
            "app_id": app_id,
            "ready": False,
            "blocked_by": gate_result.get("reasons", []),
            "fix_list": [
                {"check": c["name"], "fix": fix_for(c["name"], app)}
                for c in failed
            ],
        }
    items = [
        {"id": c["name"], "label": c["detail"], "status": "verified",
         "source": "gate (deterministic code)"}
        for c in gate_result.get("checks", [])
    ]
    url = (app or {}).get("url") or ""
    for human in HUMAN_ITEMS:
        detail = human["detail"]
        if human["id"] == "job_still_open" and url:
            detail = f"{detail}：{url}"
        items.append({"id": human["id"], "label": human["label"],
                      "detail": detail, "status": "pending",
                      "source": "human, in their own browser"})
    return {"app_id": app_id, "ready": True, "items": items}


def checklist_for(app_id: str, *, verdict: str | None = None,
                  checker_passed: bool | None = None,
                  paused: set[str] | frozenset | None = None,
                  applications: dict[str, dict] | None = None,
                  approvals_path: Path = guardrails.APPROVALS_PATH) -> dict:
    """Run the gate, then build the checklist from its verdict. Read-only:
    this never writes the ledger and never changes a tracking status."""
    gate = guardrails.check_submission(
        app_id, verdict=verdict, checker_passed=checker_passed,
        paused=paused, applications=applications,
        approvals_path=approvals_path)
    apps = applications if applications is not None \
        else guardrails.load_applications()
    return build_checklist(app_id, gate, app=apps.get(app_id))


def format_checklist(result: dict) -> str:
    """One printable page: the verdict up top, then the items / fixes."""
    app_id = result["app_id"]
    if not result["ready"]:
        lines = [f"待提交清单 {app_id}：护栏未放行，先按下面修好再来"]
        for fix in result["fix_list"]:
            lines.append(f"  [修] {fix['check']}：{fix['fix']}")
        return "\n".join(lines)
    lines = [f"待提交清单 {app_id}：护栏已放行，勾完下面 4 项再点提交"]
    for item in result["items"]:
        mark = "✓ 已核验" if item["status"] == "verified" else "□ 待你勾"
        detail = item.get("detail") or item["label"]
        lines.append(f"  [{mark}] {item['label']}"
                     + (f"（{detail}）" if item["status"] == "verified"
                        and detail != item["label"] else ""))
        if item["status"] == "pending":
            lines.append(f"      {detail}")
    return "\n".join(lines)


# ------------------------------------------------------------------ demo
def demo() -> None:
    """Two pages: (1) the seed store with nothing approved -- every
    application gets a fix list, not an empty page; (2) the one
    materials_ready application, approved in a throwaway ledger with a
    match verdict and a passed checker -- the full checklist, 5
    verified + 4 pending."""
    apps = guardrails.load_applications()
    paused = guardrails.paused_companies()
    print("== 1. 什么都没批：每份申请都是一张「先修好这些」单子 ==")
    for app_id in sorted(apps):
        print(format_checklist(checklist_for(
            app_id, paused=paused, applications=apps)))
        print()
    ready = [a for a in apps.values()
             if a.get("status") == guardrails.SUBMITTABLE_STATUS]
    if not ready:
        print("no materials_ready application in the seed store -- demo ends here")
        return
    target = ready[0]
    print(f"== 2. 批 {target['id']}（{target.get('company')}）"
          "，verdict=match + checker 通过：完整清单 ==")
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        ledger = Path(tmp) / "approvals.json"
        guardrails.approve(target["id"], approver="human (demo)", path=ledger)
        print(format_checklist(checklist_for(
            target["id"], verdict="match", checker_passed=True,
            paused=paused, applications=apps, approvals_path=ledger)))


if __name__ == "__main__":
    demo()
