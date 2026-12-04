"""Tests for the submission checklist (iteration 28, 2026-12-04).

The checklist is the human half of the gate: allowed -> 5 verified
items + 4 pending human items; denied -> a fix list, one concrete
action per failed check. The one property these tests guard hardest
is read-only: building a checklist must never write the approval
ledger or change a tracking status.
"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from job_agent import guardrails
from job_agent.submission_checklist import (
    HUMAN_ITEMS,
    build_checklist,
    checklist_for,
    fix_for,
    format_checklist,
)

APPS = {
    "app:sample:101": {"id": "app:sample:101", "company": "ExampleCloud",
                       "status": "materials_ready",
                       "url": "https://example.com/jobs/101"},
    "app:stale-demo": {"id": "app:stale-demo", "company": "DataFlow",
                       "status": "applied",
                       "url": "https://example.com/jobs/202"},
    "app:snowflake-backend": {"id": "app:snowflake-backend",
                              "company": "Snowflake", "status": "interview",
                              "url": ""},
}
PAUSED = {"snowflake"}


def _gate(app_id, **kw):
    return guardrails.check_submission(
        app_id, paused=PAUSED, applications=APPS,
        approvals_path=Path(tempfile.mkdtemp()) / "approvals.json", **kw)


class TestFixList(unittest.TestCase):
    def test_denied_gives_one_fix_per_failed_check(self):
        result = build_checklist("app:sample:101", _gate("app:sample:101"),
                                 app=APPS["app:sample:101"])
        self.assertFalse(result["ready"])
        failed = [c["name"] for c in _gate("app:sample:101")["checks"]
                  if not c["passed"]]
        self.assertEqual([f["check"] for f in result["fix_list"]], failed)
        self.assertTrue(all(f["fix"] for f in result["fix_list"]))

    def test_applied_status_fix_says_do_not_resubmit(self):
        fix = fix_for("status_ready", APPS["app:stale-demo"])
        self.assertIn("不要重复提交", fix)

    def test_needs_review_fix_says_clear_it_first(self):
        fix = fix_for("status_ready", {"status": "needs_review"})
        self.assertIn("先清 needs_review", fix)

    def test_unknown_app_fix_says_not_in_store(self):
        fix = fix_for("status_ready", None)
        self.assertIn("不在 tracking 库", fix)

    def test_paused_fix_offers_unpause_or_switch(self):
        fix = fix_for("not_paused", APPS["app:snowflake-backend"])
        self.assertIn("暂停名单", fix)


class TestAllowedChecklist(unittest.TestCase):
    def _allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "approvals.json"
            guardrails.approve("app:sample:101", path=ledger)
            return checklist_for(
                "app:sample:101", verdict="match", checker_passed=True,
                paused=PAUSED, applications=APPS, approvals_path=ledger)

    def test_allowed_has_five_verified_plus_human_items(self):
        result = self._allowed()
        self.assertTrue(result["ready"])
        verified = [i for i in result["items"] if i["status"] == "verified"]
        pending = [i for i in result["items"] if i["status"] == "pending"]
        self.assertEqual(len(verified), 5)
        self.assertEqual(len(pending), len(HUMAN_ITEMS))

    def test_human_items_are_never_auto_verified(self):
        result = self._allowed()
        human_ids = {h["id"] for h in HUMAN_ITEMS}
        for item in result["items"]:
            if item["id"] in human_ids:
                self.assertEqual(item["status"], "pending")
                self.assertIn("human", item["source"])

    def test_job_link_appears_in_the_still_open_item(self):
        result = self._allowed()
        item = next(i for i in result["items"]
                    if i["id"] == "job_still_open")
        self.assertIn("https://example.com/jobs/101", item["detail"])

    def test_format_marks_verified_and_pending_differently(self):
        text = format_checklist(self._allowed())
        self.assertIn("✓ 已核验", text)
        self.assertIn("□ 待你勾", text)
        self.assertIn("app:sample:101", text)

    def test_denied_format_lists_fixes_not_empty_page(self):
        result = checklist_for("app:snowflake-backend", paused=PAUSED,
                               applications=APPS,
                               approvals_path=Path(tempfile.mkdtemp())
                               / "approvals.json")
        self.assertFalse(result["ready"])
        text = format_checklist(result)
        self.assertIn("[修]", text)
        self.assertIn("暂停名单", text)


class TestReadOnly(unittest.TestCase):
    def test_building_checklists_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            ledger = tmp / "approvals.json"
            store = tmp / "applications.json"
            guardrails.approve("app:sample:101", path=ledger)
            with open(store, "w", encoding="utf-8") as f:
                json.dump({"applications": list(APPS.values())}, f)
            before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in (ledger, store)}
            checklist_for("app:sample:101", verdict="match",
                          checker_passed=True, paused=PAUSED,
                          applications=APPS, approvals_path=ledger)
            checklist_for("app:stale-demo", paused=PAUSED,
                          applications=APPS, approvals_path=ledger)
            after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in (ledger, store)}
            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
