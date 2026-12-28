"""Build gate: architect-first design, arena verdicts, and Pi Swarm's own
routing, prompts and judges for those stages."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import Mock

from scripts import swarm_cli
from wsl.pi_build_gate import (DESIGN_SECTIONS, arena_prompt, arena_verdict, architect_prompt,
                               design_from_log, final_assistant_text, validate_approaches,
                               validate_design)

ROOT = Path(__file__).resolve().parents[1]

DESIGN = {"boundaries": ["one writer per task"],
          "interfaces": ["pi_handoff.stage"],
          "failureModes": ["an unverifiable design never passes the gate"]}


def assistant_log(*texts):
    """A runner JSONL log whose last assistant message is the given text."""
    events = [dict(type="message_end", message=dict(role="assistant", stopReason="stop",
                content=[dict(type="text", text=text)])) for text in texts]
    return "\n".join(json.dumps(event) for event in events) + "\n"


class BuildGateUnitTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def log(self, text):
        path = self.dir / "log.jsonl"
        path.write_text(assistant_log(text), encoding="utf-8")
        return path

    def test_design_requires_the_three_named_sections(self):
        self.assertEqual(validate_design(DESIGN), DESIGN)
        self.assertEqual(validate_design({**DESIGN, "extra": ["dropped"]}), DESIGN)
        for section in DESIGN_SECTIONS:
            with self.subTest(section=section):
                with self.assertRaisesRegex(ValueError, f"design is missing {section}"):
                    validate_design({k: v for k, v in DESIGN.items() if k != section})
        with self.assertRaisesRegex(ValueError, "design must be a JSON object"):
            validate_design(["boundaries"])

    def test_design_sections_must_be_non_empty_string_lists(self):
        for value, message in (([], "non-empty list"), ("one writer", "non-empty list"),
                               ([3], "non-empty strings"), ([" "], "non-empty strings"),
                               ([dict(a=1)], "non-empty strings")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, message):
                    validate_design({**DESIGN, "boundaries": value})

    def test_approaches_need_two_distinctly_named_entries(self):
        self.assertEqual(validate_approaches([{"name": "fast", "summary": "quick"},
                                              {"name": "careful", "extra": 1}]),
                         [{"name": "fast", "summary": "quick"}, {"name": "careful", "summary": ""}])
        with self.assertRaisesRegex(ValueError, "at least two"):
            validate_approaches([{"name": "only"}])
        with self.assertRaisesRegex(ValueError, "unique"):
            validate_approaches([{"name": "a"}, {"name": "a", "summary": "x"}])
        for payload in (None, {}, "a,b", [{"name": ""}, {"name": "b"}],
                        [{"summary": "no name"}, {"name": "b"}],
                        [{"name": "a", "summary": 3}, {"name": "b"}], ["a", "b"]):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    validate_approaches(payload)

    def test_prompts_state_the_same_criteria_for_every_approach(self):
        instructions = "Task specification:\nFixture\n\nStage assignment:\nState the design"
        architect = architect_prompt(instructions)
        self.assertIn(instructions, architect)
        for section in DESIGN_SECTIONS:
            self.assertIn(section, architect)
        self.assertIn("single-line JSON", architect)
        approaches = validate_approaches([{"name": "fast", "summary": "quick"},
                                          {"name": "careful", "summary": "tested"}])
        arena = arena_prompt(instructions, DESIGN, approaches)
        self.assertIn(instructions, arena)
        self.assertIn("fast", arena)
        self.assertIn("careful", arena)
        for section in DESIGN_SECTIONS:
            for item in DESIGN[section]:
                self.assertIn(item, arena)
        self.assertIn("ARENA: WIN", arena)
        self.assertIn("LOST", arena)

    def test_design_judge_reads_only_a_valid_single_line_from_the_last_message(self):
        self.assertEqual(design_from_log(self.log(json.dumps(DESIGN))), DESIGN)
        self.assertEqual(design_from_log(self.log("prose\n" + json.dumps(DESIGN))), DESIGN)
        self.assertIsNone(design_from_log(self.log("REVIEW: PASS")))
        self.assertIsNone(design_from_log(self.log(json.dumps({"boundaries": ["x"]}))))
        self.assertIsNone(design_from_log(self.log(json.dumps({**DESIGN, "interfaces": []}))))
        self.assertIsNone(design_from_log(self.log("")))
        empty = self.dir / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        self.assertIsNone(design_from_log(empty))

    def test_final_assistant_text_uses_the_last_stopped_assistant_message(self):
        path = self.dir / "multi.jsonl"
        path.write_text(assistant_log("first", "ignored", "last") + "not json\n", encoding="utf-8")
        self.assertEqual(final_assistant_text(path), "last")

    def test_arena_verdict_records_why_every_loser_lost(self):
        verdict = arena_verdict("ARENA: WIN fast\nLOST careful: crosses the single-writer boundary",
                                ["fast", "careful"])
        self.assertEqual(verdict, {"winner": "fast",
                                   "losers": [{"name": "careful",
                                               "reason": "crosses the single-writer boundary"}]})
        verdict = arena_verdict("prose\nLOST slow: thrashes VRAM\nARENA: WIN fast\n"
                                "LOST careful: untested", ["fast", "careful", "slow"])
        self.assertEqual(verdict["winner"], "fast")
        self.assertEqual(verdict["losers"], [{"name": "careful", "reason": "untested"},
                                             {"name": "slow", "reason": "thrashes VRAM"}])

    def test_arena_verdict_matches_the_longest_proposed_loser_name(self):
        verdict = arena_verdict("ARENA: WIN fast\nLOST careful:batch : too slow: more I/O\n"
                                "LOST careful: no tests", ["fast", "careful", "careful:batch"])
        self.assertEqual(verdict["losers"], [{"name": "careful", "reason": "no tests"},
                                             {"name": "careful:batch", "reason": "too slow: more I/O"}])

    def test_arena_verdict_rejects_unverifiable_winners_and_reasons(self):
        for text, names, message in (
                ("ARENA: WIN phantom\nLOST careful: x", ["fast", "careful"], "proposed"),
                ("ARENA: WIN fast", ["fast", "careful"], "recorded reason"),
                ("ARENA: WIN fast\nLOST careful:", ["fast", "careful"], "reason"),
                ("ARENA: WIN fast\nLOST careful no colon", ["fast", "careful"], "reason"),
                ("ARENA: WIN fast\nLOST fast: winner cannot lose", ["fast", "careful"], "distinct"),
                ("LOST fast: winner cannot lose\nARENA: WIN fast", ["fast", "careful"], "distinct"),
                ("LOST fast: winner cannot lose\nARENA: WIN fast\nLOST careful: x",
                 ["fast", "careful"], "distinct"),
                ("ARENA: WIN fast\nLOST ghost: x", ["fast", "careful"], "distinct"),
                ("ARENA: WIN fast\nARENA: WIN careful", ["fast", "careful"], "named once"),
                ("ARENA: WIN fast\nLOST careful: x\nActually I retract this verdict.",
                 ["fast", "careful"], "final block"),
                ("no verdict here", ["fast", "careful"], "ARENA: WIN")):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, message):
                    arena_verdict(text, names)


class GatedJobTest(unittest.TestCase):
    """End-to-end gated jobs with the same fake-runner fixture as test_handoffs."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.code = self.home / "code"
        self.repo = self.code / "example"
        self.repo.mkdir(parents=True)
        self.runner = self.home / "fake.py"
        worktree = self.home / "pi-worktree.sh"
        shutil.copyfile(ROOT / "wsl/pi-worktree.sh", worktree)
        worktree.chmod(0o700)
        self.log = self.home / "pi-logs"
        self.env = dict(os.environ, HOME=str(self.home), PI_ROLE="", PI_CODE_DIR=str(self.code),
                        PI_LOG_DIR=str(self.log), PI_LOCAL_PROFILE="basalt",
                        PI_LOCAL_RUNNER=str(self.runner), PI_WORKTREE_HELPER=str(worktree),
                        GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
        self.runner.write_text(r"""
import json, os, pathlib, subprocess, sys
profile, mode, *args = sys.argv[1:]
assert profile == "basalt"
if mode == "--check":
    sys.exit(0)
if mode == "--test-only":
    sys.exit(0 if subprocess.run(json.loads(args[0])).returncode == 0 else 65)
role = args[1]
prompt = sys.stdin.read()
assert "Task specification:\nFixture\n\nStage assignment:\n" in prompt
if os.environ.get("PROMPT_DUMP"):
    pathlib.Path(os.environ["PROMPT_DUMP"]).write_text(prompt)
if role == "worker1":
    assert "--lead-strict" not in args
    pathlib.Path("candidate.txt").write_text("expected\n")
else:
    assert "--lead-strict" in args
if role == "worker2" and os.environ.get("ARENA_TEXT"):
    text = os.environ["ARENA_TEXT"]
elif role == "worker2":
    text = ("Evidence: candidate.txt\nBlast radius: candidate.txt only\n"
            "Rollback: revert candidate\nREVIEW: " + os.environ.get("VERDICT", "PASS"))
elif role == "lead" and "--system-prompt-file" in args:
    text = "VERDICT: ACCEPT"
else:
    text = os.environ.get("DESIGN_TEXT", "no design stated")
print(json.dumps(dict(type="message_end", message=dict(role="assistant", stopReason="stop",
    content=[dict(type="text", text=text)]))))
sys.exit(int(os.environ.get("STOP", "0")))
""")
        self.git(self.repo, "init", "-b", "main")
        self.git(self.repo, "commit", "--allow-empty", "-m", "base")

    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", repo, *args], text=True, env=self.env).strip()

    def cmd(self, *args, **env):
        return subprocess.run(["bash", ROOT / "wsl/pi-swarm.sh", *args],
                              env=self.env | env, capture_output=True, text=True, timeout=10)

    def ok(self, *args, **env):
        result = self.cmd(*args, **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def refused(self, *args, contains, **env):
        result = self.cmd(*args, **env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(contains, result.stdout + result.stderr)

    def state(self, task="job"):
        return json.loads((self.code / ".swarm" / f"{task}.json").read_text())

    def init(self, *, gated, task="job"):
        args = ["job-init", "--plan", str(ROOT / "supervisor" / "plan-example.json")]
        if gated:
            args.append("--build-gate")
        self.ok(*args, str(self.repo), task, "free", "0", "Fixture")
        self.wt = Path(self.state(task)["worktrees"]["worker1"])

    def plan(self):
        self.ok("delegate", "lead", "Plan")

    def architect(self, design=DESIGN, dump=None):
        env = {"DESIGN_TEXT": json.dumps(design)}
        if dump:
            env["PROMPT_DUMP"] = str(dump)
        self.ok("delegate", "architect", "State the design first", **env)

    def arena(self, approaches=None, verdict="ARENA: WIN fast\nLOST careful: crosses the boundary",
              dump=None):
        env = {"ARENA_TEXT": verdict}
        if dump:
            env["PROMPT_DUMP"] = str(dump)
        payload = approaches if approaches is not None else \
            [{"name": "fast", "summary": "quick"}, {"name": "careful", "summary": "tested"}]
        self.ok("delegate", "arena", json.dumps(payload), **env)

    def test_gated_job_init_records_the_gate_and_ungated_jobs_keep_legacy_order(self):
        self.init(gated=True)
        self.assertTrue(self.state()["buildGate"])
        mirror = self.repo / ".swarm" / "job.json"
        self.assertTrue(json.loads(mirror.read_text())["buildGate"])
        self.init(gated=False, task="legacy")
        self.assertNotIn("buildGate", self.state("legacy"))
        self.plan()
        self.ok("delegate", "worker1", "Build")

    def test_architect_and_arena_must_precede_build_in_a_gated_job(self):
        self.init(gated=True)
        self.refused("delegate", "worker1", "Build", contains="plan must complete first")
        self.refused("delegate", "architect", "Too early", contains="plan must complete first")
        self.plan()
        self.refused("delegate", "worker1", "Build", contains="architect must complete first")
        self.refused("delegate", "arena", json.dumps([{"name": "a"}, {"name": "b"}]),
                     contains="architect must complete first")
        self.architect()
        self.refused("delegate", "worker1", "Build", contains="arena must complete first")
        self.arena()
        self.ok("delegate", "worker1", "Build")

    def test_architect_states_boundaries_interfaces_and_failure_modes(self):
        self.init(gated=True)
        self.plan()
        dump = self.home / "architect-prompt.txt"
        self.architect(dump=dump)
        prompt = dump.read_text()
        self.assertIn("Fixture", prompt)
        for section in DESIGN_SECTIONS:
            self.assertIn(section, prompt)
        record = self.state()["handoffs"]["1"]["architect"]
        self.assertEqual((record["status"], record["owner"], record["stage"]),
                         ("passed", "lead", "architect"))
        self.assertEqual(record["reason"], "completed")
        self.assertEqual(record["design"], DESIGN)

    def test_architect_without_a_valid_stated_design_never_passes(self):
        self.init(gated=True)
        self.plan()
        self.refused("delegate", "architect", "State it", DESIGN_TEXT="a prose design",
                     contains="architect did not state a valid single-line design")
        record = self.state()["handoffs"]["1"]["architect"]
        self.assertEqual(record["status"], "stopped")
        self.assertNotIn("design", record)
        self.assertEqual(self.state()["status"], "blocked")

    def test_arena_judges_competing_approaches_and_records_why_the_loser_lost(self):
        self.init(gated=True)
        self.plan()
        self.architect()
        arena_dump = self.home / "arena-prompt.txt"
        build_dump = self.home / "build-prompt.txt"
        self.arena(dump=arena_dump)
        prompt = arena_dump.read_text()
        for name in ("fast", "careful"):
            self.assertIn(name, prompt)
        for item in DESIGN["boundaries"]:
            self.assertIn(item, prompt)
        record = self.state()["handoffs"]["1"]["arena"]
        self.assertEqual((record["status"], record["owner"]), ("passed", "worker2"))
        self.assertEqual(record["reason"], "completed")
        self.assertEqual(record["verdict"], {"winner": "fast",
                                             "losers": [{"name": "careful",
                                                         "reason": "crosses the boundary"}]})
        self.ok("delegate", "worker1", "Build", PROMPT_DUMP=str(build_dump))
        build_prompt = build_dump.read_text()
        self.assertIn("Arena winner to implement: fast", build_prompt)
        self.assertIn("Arena winner to implement: fast (quick)", build_prompt)
        self.assertNotIn("tested", build_prompt)
        self.assertIn("one writer per task", build_prompt)

    def test_build_prompt_omits_an_empty_winner_summary(self):
        self.init(gated=True)
        self.plan()
        self.architect()
        self.arena(approaches=[{"name": "fast"}, {"name": "careful", "summary": "tested"}])
        build_dump = self.home / "build-prompt.txt"
        self.ok("delegate", "worker1", "Build", PROMPT_DUMP=str(build_dump))
        self.assertIn("Arena winner to implement: fast", build_dump.read_text().splitlines())

    def test_unverifiable_arena_verdicts_never_record_a_winner(self):
        self.init(gated=True)
        approaches = json.dumps([{"name": "fast", "summary": "quick"},
                                 {"name": "careful", "summary": "tested"}])
        for verdict, message in (("ARENA: WIN phantom", "proposed"),
                                 ("ARENA: WIN fast", "recorded reason"),
                                 ("ARENA: WIN fast\nLOST careful:", "reason")):
            with self.subTest(verdict=verdict):
                self.plan()
                self.architect()
                result = self.cmd("delegate", "arena", approaches, ARENA_TEXT=verdict)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("arena verdict invalid", result.stdout + result.stderr)
                state = self.state()
                record = state["handoffs"][str(state["revision"])]["arena"]
                self.assertEqual(record["status"], "stopped")
                self.assertIn(message, record["reason"])
                self.assertNotIn("verdict", record)
                self.ok("job-revise", "job")
        self.assertEqual(self.state()["revision"], 4)

    def test_arena_requires_at_least_two_distinct_approaches(self):
        self.init(gated=True)
        self.plan()
        self.architect()
        self.refused("delegate", "arena", json.dumps([{"name": "only", "summary": "x"}]),
                     contains="at least two")
        self.refused("delegate", "arena", json.dumps([{"name": "a", "summary": "x"},
                                                      {"name": "a", "summary": "y"}]),
                     contains="unique")
        self.refused("delegate", "arena", "not json", contains="Expecting")

    def test_full_gated_flow_reaches_human_approval(self):
        self.init(gated=True)
        self.plan()
        self.architect()
        self.arena()
        self.ok("delegate", "worker1", "Build")
        self.git(self.wt, "add", "candidate.txt")
        self.git(self.wt, "commit", "-m", "candidate")
        sha = self.git(self.wt, "rev-parse", "HEAD")
        self.ok("job-freeze", "job")
        self.ok("delegate", "worker2", "Review")
        stages = self.state()["handoffs"]["1"]
        self.assertEqual(stages["arena"]["verdict"]["winner"], "fast")
        self.assertEqual(stages["review"]["receipt"]["gate"]["verdict"], "ACCEPT")
        test = ["python3", "-c", 'assert open("candidate.txt").read() == "expected\\n"']
        self.ok("delegate", "shell", json.dumps(test))
        self.assertIn(sha, self.ok("job-done", "job", "Ship the gated candidate"))
        self.assertFalse(self.state()["merge_approved"])


class SwarmRoutingTest(unittest.TestCase):
    """Pi Swarm's own routing keeps new gate stages on the existing wall target."""

    def call(self, args):
        run = Mock(return_value=subprocess.CompletedProcess([], 0))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = swarm_cli.main(args, run=run)
        self.assertEqual(rc, 0)
        return run

    def test_delegate_routes_architect_and_arena_to_the_wall_script(self):
        run = self.call(["job", "delegate", "architect", "State the design"])
        run.assert_called_once_with(["bash", str(ROOT / "wsl/pi-swarm.sh"),
                                     "delegate", "architect", "State the design"])
        run = self.call(["job", "delegate", "arena", json.dumps([{"name": "a"}, {"name": "b"}])])
        run.assert_called_once_with(["bash", str(ROOT / "wsl/pi-swarm.sh"),
                                     "delegate", "arena", json.dumps([{"name": "a"}, {"name": "b"}])])

    def test_job_init_routes_the_build_gate_flag_to_the_wall_script(self):
        run = self.call(["job", "job-init", "--build-gate", "~/code/x", "job", "free", "0", "Why"])
        run.assert_called_once_with(["bash", str(ROOT / "wsl/pi-swarm.sh"),
                                     "job-init", "--build-gate", "~/code/x", "job", "free", "0", "Why"])


if __name__ == "__main__":
    unittest.main()