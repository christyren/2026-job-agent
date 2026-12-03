"""Tests for the submission guardrail (iteration 27, 2026-12-03).

The gate's contract, in one line: deny-by-default, allow only when a
human approved AND the application is materials_ready AND the verdict
is match AND the checker passed AND the company is not paused. Every
test pins one of those five checks (or the ledger behaviour behind
the first one). Tests use a temp ledger and injected store/paused set
so they never touch data/approvals.json or the real memory file.
"""
import tempfile
import unittest
from pathlib import Path

from job_agent import guardrails


def _store(**overrides):
    app = {"id": "app:demo:1", "company": "ExampleCloud",
           "status": "materials_ready", "title": "SWE II, Backend"}
    app.update(overrides)
    return {app["id"]: app}


class TestLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Path(self.tmp.name) / "approvals.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_approval_on_file_is_not_approved(self):
        self.assertFalse(guardrails.is_approved("app:demo:1", self.ledger))
        self.assertIsNone(guardrails.approval_status("app:demo:1", self.ledger))

    def test_approve_then_is_approved(self):
        guardrails.approve("app:demo:1", path=self.ledger)
        self.assertTrue(guardrails.is_approved("app:demo:1", self.ledger))
        self.assertEqual(guardrails.approval_status("app:demo:1", self.ledger),
                         "approved")

    def test_revoke_after_approve_closes_the_gate(self):
        guardrails.approve("app:demo:1", path=self.ledger)
        guardrails.revoke("app:demo:1", note="changed my mind", path=self.ledger)
        self.assertFalse(guardrails.is_approved("app:demo:1", self.ledger))
        self.assertEqual(guardrails.approval_status("app:demo:1", self.ledger),
                         "revoked")

    def test_ledger_is_append_only(self):
        # Revoking must NOT delete the approve: history stays, the
        # latest record decides. (Same rule as tracking history.)
        guardrails.approve("app:demo:1", path=self.ledger)
        guardrails.revoke("app:demo:1", path=self.ledger)
        records = guardrails.load_approvals(self.ledger)
        self.assertEqual(len(records), 2)
        self.assertEqual([r["kind"] for r in records], ["approve", "revoke"])

    def test_ledger_round_trips_through_disk(self):
        guardrails.approve("app:demo:1", approver="human",
                           note="reviewed the draft", path=self.ledger)
        again = guardrails.load_approvals(self.ledger)
        self.assertEqual(again[0]["app_id"], "app:demo:1")
        self.assertEqual(again[0]["note"], "reviewed the draft")

    def test_approval_for_one_app_does_not_cover_another(self):
        guardrails.approve("app:demo:1", path=self.ledger)
        self.assertFalse(guardrails.is_approved("app:demo:2", self.ledger))


class TestGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Path(self.tmp.name) / "approvals.json"
        self.paused = frozenset()

    def tearDown(self):
        self.tmp.cleanup()

    def _check(self, app_id="app:demo:1", **kw):
        kw.setdefault("applications", _store())
        kw.setdefault("paused", self.paused)
        kw.setdefault("approvals_path", self.ledger)
        return guardrails.check_submission(app_id, **kw)

    def _approved_check(self, **kw):
        guardrails.approve("app:demo:1", path=self.ledger)
        kw.setdefault("verdict", "match")
        kw.setdefault("checker_passed", True)
        return self._check(**kw)

    def test_deny_by_default_nothing_approved(self):
        result = self._check(verdict="match", checker_passed=True)
        self.assertFalse(result["allowed"])
        self.assertTrue(any("human_approval" in r for r in result["reasons"]))

    def test_allow_when_all_five_checks_pass(self):
        result = self._approved_check()
        self.assertTrue(result["allowed"], result)
        self.assertEqual(result["reasons"], [])
        self.assertTrue(all(c["passed"] for c in result["checks"]))

    def test_approved_but_wrong_status_denies(self):
        result = self._approved_check(
            applications=_store(status="scored"))
        self.assertFalse(result["allowed"])
        self.assertTrue(any("status_ready" in r for r in result["reasons"]))

    def test_approved_but_already_applied_denies(self):
        # applied means a human already submitted it in the real world;
        # the gate must not green-light a second submission.
        result = self._approved_check(
            applications=_store(status="applied"))
        self.assertFalse(result["allowed"])

    def test_approved_but_verdict_no_match_denies(self):
        result = self._approved_check(verdict="no_match")
        self.assertFalse(result["allowed"])
        self.assertTrue(any("verdict_match" in r for r in result["reasons"]))

    def test_unknown_verdict_denies(self):
        # Unknown is not "probably fine": deny-by-default.
        result = self._approved_check(verdict=None)
        self.assertFalse(result["allowed"])

    def test_approved_but_checker_failed_denies(self):
        result = self._approved_check(checker_passed=False)
        self.assertFalse(result["allowed"])
        self.assertTrue(any("materials_checked" in r for r in result["reasons"]))

    def test_unknown_checker_result_denies(self):
        result = self._approved_check(checker_passed=None)
        self.assertFalse(result["allowed"])

    def test_approved_but_company_paused_denies(self):
        result = self._approved_check(paused=frozenset({"examplecloud"}))
        self.assertFalse(result["allowed"])
        self.assertTrue(any("not_paused" in r for r in result["reasons"]))

    def test_paused_match_is_case_insensitive(self):
        result = self._approved_check(paused=frozenset({"EXAMPLECLOUD"}))
        self.assertFalse(result["allowed"])

    def test_unknown_application_denies(self):
        result = self._check(app_id="app:nope", verdict="match",
                             checker_passed=True)
        self.assertFalse(result["allowed"])
        self.assertTrue(any("status_ready" in r for r in result["reasons"]))

    def test_revoke_after_approve_re_denies(self):
        guardrails.approve("app:demo:1", path=self.ledger)
        guardrails.revoke("app:demo:1", path=self.ledger)
        result = self._check(verdict="match", checker_passed=True)
        self.assertFalse(result["allowed"])

    def test_format_gate_says_denied_and_names_the_failed_check(self):
        result = self._check(verdict="match", checker_passed=True)
        text = guardrails.format_gate(result)
        self.assertIn("DENIED", text)
        self.assertIn("[NO] human_approval", text)
        self.assertIn("[ok] status_ready", text)


class TestGateReadsRealStore(unittest.TestCase):
    def test_seed_store_examplecloud_is_materials_ready_and_snowflake_paused(self):
        # Grounding check against the real durable files (read-only):
        # the demo's "one allow" case must be ExampleCloud, and
        # Snowflake must be unsubmittable because memory paused it.
        apps = guardrails.load_applications()
        self.assertIn("app:sample:101", apps)
        self.assertEqual(apps["app:sample:101"]["status"], "materials_ready")
        self.assertIn("snowflake", guardrails.paused_companies())


if __name__ == "__main__":
    unittest.main()
