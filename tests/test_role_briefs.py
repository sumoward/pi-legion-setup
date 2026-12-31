import unittest

from supervisor.herdr_runner import JOB_ROLES

BRIEFS = {role: brief for role, _anchor, _dir, _read_only, brief in JOB_ROLES}


class RoleBriefsTest(unittest.TestCase):
    def test_tester_brief_asks_for_command_and_outputs(self):
        brief = BRIEFS["tester"]
        self.assertIn("command run", brief)
        self.assertIn("output seen", brief)
        self.assertIn("output expected", brief)
        self.assertIn("leave out style and guesses", brief)

    def test_judge_brief_names_only_three_fail_grounds(self):
        brief = BRIEFS["judge"]
        self.assertIn("read-only", brief)
        self.assertIn("tester failure", brief)
        self.assertIn("no evidence", brief)
        self.assertIn("plainly contradicts the task", brief)
        self.assertIn("note that does not affect the verdict", brief)

    def test_criterion_without_evidence_is_a_fail_ground_not_a_note(self):
        brief = BRIEFS["judge"]
        self.assertIn("acceptance criterion with no evidence", brief)
        self.assertIn("Fail the job only", brief)

    def test_both_briefs_keep_the_verdict_final_line(self):
        for role in ("tester", "judge"):
            self.assertTrue(BRIEFS[role].endswith("end with a final line: Verdict: pass or "
                                                  "Verdict: fail."), role)

    def test_lead_and_builder_briefs_and_read_only_flags_unchanged(self):
        self.assertEqual(
            [(role, read_only) for role, _a, _d, read_only, _b in JOB_ROLES],
            [("lead", True), ("builder", False), ("tester", False), ("judge", True)])
        self.assertIn("Plan only; the workspace is read-only", BRIEFS["lead"])
        self.assertIn("Implement the task in /workspace", BRIEFS["builder"])


if __name__ == "__main__":
    unittest.main()
