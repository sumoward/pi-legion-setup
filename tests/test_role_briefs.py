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

    def test_lead_brief_asks_for_goal_before_the_plan(self):
        brief = BRIEFS["lead"]
        self.assertIn("'GOAL:'", brief)
        self.assertLess(brief.index("GOAL:"), brief.index("Plan only; the workspace is read-only"))
        self.assertIn("three sentences or fewer", brief)
        self.assertIn("out of scope", brief)

    def test_lead_brief_declares_unclear_on_contradiction(self):
        brief = BRIEFS["lead"]
        self.assertIn("'GOAL: unclear'", brief)
        self.assertIn("contradict", brief)
        self.assertIn("exact conflict", brief)

    def test_builder_brief_stops_on_unclear_goal_and_builds_to_the_task(self):
        brief = BRIEFS["builder"]
        self.assertIn("'GOAL: unclear'", brief)
        self.assertIn("stop", brief)
        self.assertIn("Build to the task itself, not the lead's restatement", brief)

    def test_judge_brief_compares_result_with_original_task_for_drift(self):
        brief = BRIEFS["judge"]
        self.assertIn("original task", brief)
        self.assertIn("drifted", brief)

    def test_judge_brief_names_git_status_and_git_diff(self):
        brief = BRIEFS["judge"]
        self.assertIn("git status", brief)
        self.assertIn("git diff", brief)
        self.assertIn("Compare git status and git diff with the task and the earlier reports",
                      brief)

    def test_lead_and_builder_briefs_and_read_only_flags_unchanged(self):
        self.assertEqual(
            [(role, read_only) for role, _a, _d, read_only, _b in JOB_ROLES],
            [("lead", True), ("builder", False), ("tester", False), ("judge", True)])
        self.assertIn("Plan only; the workspace is read-only", BRIEFS["lead"])
        self.assertIn("Implement the task in /workspace", BRIEFS["builder"])


if __name__ == "__main__":
    unittest.main()
