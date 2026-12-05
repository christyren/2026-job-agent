"""Tests for the daily brief (iteration 29, 2026-12-05).

The brief is orchestration, not new business logic: it composes the
plan (milestone 6), the summary (milestone 5), and the submission
checklists (iterations 27-28) into one page. These tests guard the
composition itself:

  * all four sections present, in one snapshot (load once, pass down);
  * only `materials_ready` applications appear in section 3;
  * an empty store still produces a readable page (top action `wait`);
  * read-only: building + formatting a brief never writes the store,
    the long-term memory, or the approval ledger;
  * the `daily_brief` tool + the mock's keyword routing reach it.
"""
import hashlib
import unittest
from pathlib import Path

from job_agent import daily_brief
from job_agent.daily_brief import build_brief, format_brief
from job_agent.tools import daily_brief as daily_brief_tool

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# A small in-memory store (same four situations as the seed store,
# with fixed dates so the test does not depend on "today").
APPS = [
    {"id": "app:1", "company": "ExampleCloud", "title": "Backend Engineer",
     "status": "materials_ready", "updated_at": "2026-12-05T00:00:00+00:00",
     "url": "https://example.com/jobs/101"},
    {"id": "app:2", "company": "Northwind", "title": "Backend Engineer",
     "status": "needs_review", "updated_at": "2026-12-05T00:00:00+00:00"},
    {"id": "app:3", "company": "DataFlow", "title": "Backend Engineer",
     "status": "applied", "updated_at": "2026-11-27T00:00:00+00:00"},
    {"id": "app:4", "company": "Snowflake", "title": "Backend Engineer",
     "status": "interview", "updated_at": "2026-12-05T00:00:00+00:00"},
]
TODAY = "2026-12-05"
MEMORY = [{"id": "mem-001", "kind": "paused_company", "company": "Snowflake",
           "source": "human", "created_at": "2026-10-07T00:00:00+00:00"}]


class TestBuildBrief(unittest.TestCase):
    def test_four_sections_present(self):
        brief = build_brief(apps=APPS, today=TODAY, memory_entries=MEMORY)
        self.assertEqual(brief["date"], TODAY)
        self.assertEqual(brief["total_applications"], 4)
        self.assertTrue(brief["plan"])            # section 1
        self.assertEqual(brief["summary"]["total"], 4)   # section 2
        self.assertEqual(len(brief["submission_readiness"]), 1)  # section 3
        self.assertIn("cost_line", brief)         # section 4

    def test_plan_top_action_clears_needs_review_first(self):
        brief = build_brief(apps=APPS, today=TODAY, memory_entries=MEMORY)
        self.assertEqual(brief["plan"][0]["action"], "clear_needs_review")

    def test_paused_company_stays_downgraded_in_brief(self):
        # Snowflake is in interview but paused in memory: the brief must
        # show the downgraded needs_review, not a prep_interview push.
        brief = build_brief(apps=APPS, today=TODAY, memory_entries=MEMORY)
        snowflake = [d for d in brief["plan"]
                     if d.get("target_id") == "app:4"]
        self.assertEqual(len(snowflake), 1)
        self.assertEqual(snowflake[0]["action"], "needs_review")
        self.assertEqual(snowflake[0]["original_action"], "prep_interview")

    def test_only_materials_ready_in_readiness_section(self):
        brief = build_brief(apps=APPS, today=TODAY, memory_entries=MEMORY)
        ids = [r["app_id"] for r in brief["submission_readiness"]]
        self.assertEqual(ids, ["app:1"])  # not applied, not interview, not needs_review

    def test_unapproved_materials_ready_is_not_ready(self):
        # ExampleCloud has no approval / verdict / checker result, so
        # the brief must show a fix list, not a green light.
        brief = build_brief(apps=APPS, today=TODAY, memory_entries=MEMORY)
        r = brief["submission_readiness"][0]
        self.assertFalse(r["ready"])
        self.assertTrue(r["fix_list"])
        self.assertTrue(brief["needs_human"])

    def test_empty_store_still_readable(self):
        brief = build_brief(apps=[], today=TODAY, memory_entries=[])
        self.assertEqual(brief["total_applications"], 0)
        self.assertEqual(brief["plan"][0]["action"], "wait")
        self.assertEqual(brief["submission_readiness"], [])
        text = format_brief(brief)
        self.assertIn("没有材料已就绪", text)

    def test_stale_application_counted_in_summary(self):
        # DataFlow applied 2026-11-27, 8 days before TODAY -> stale.
        brief = build_brief(apps=APPS, today=TODAY, memory_entries=MEMORY)
        self.assertEqual(len(brief["summary"]["stale"]), 1)
        self.assertEqual(brief["summary"]["stale"][0]["company"], "DataFlow")


class TestFormatBrief(unittest.TestCase):
    def test_all_four_section_headers_present(self):
        brief = build_brief(apps=APPS, today=TODAY, memory_entries=MEMORY)
        text = format_brief(brief)
        for header in ("1. 今日计划", "2. 进度汇总", "3. 待提交就绪度", "4. 成本"):
            self.assertIn(header, text)
        self.assertIn("ExampleCloud", text)
        self.assertIn("跟进沉默申请", text)  # DataFlow 是那条沉默申请
        self.assertEqual(brief["summary"]["stale"][0]["company"], "DataFlow")

    def test_ready_application_renders_counts(self):
        # Hand-build a ready entry: format must show verified/pending counts.
        brief = build_brief(apps=APPS, today=TODAY, memory_entries=MEMORY)
        brief["submission_readiness"] = [{
            "app_id": "app:1", "company": "ExampleCloud", "ready": True,
            "verified_count": 5, "pending_count": 4, "fix_list": []}]
        text = format_brief(brief)
        self.assertIn("已核验 5 项、待你勾 4 项", text)


class TestReadOnly(unittest.TestCase):
    def test_building_brief_writes_nothing(self):
        # approvals.json may not exist yet (the ledger is created on the
        # first approval); hash only what exists, and assert nothing new
        # appears afterwards.
        files = [p for p in (DATA_DIR / "applications.json",
                             DATA_DIR / "agent_memory.json",
                             DATA_DIR / "approvals.json") if p.exists()]
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in files}
        existing_before = {p.name for p in DATA_DIR.iterdir()}
        brief = build_brief()  # real store, no injected lists
        format_brief(brief)
        after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in files}
        self.assertEqual(before, after)
        self.assertEqual(existing_before, {p.name for p in DATA_DIR.iterdir()})


class TestToolWiring(unittest.TestCase):
    def test_tool_returns_brief_dict(self):
        result = daily_brief_tool()
        self.assertIn("plan", result)
        self.assertIn("summary", result)
        self.assertIn("submission_readiness", result)
        self.assertIn("needs_human", result)

    def test_mock_routes_morning_brief(self):
        from job_agent.agent import _mock_decide
        name, args = _mock_decide("给我今天的晨报")
        self.assertEqual(name, "daily_brief")


if __name__ == "__main__":
    unittest.main()
