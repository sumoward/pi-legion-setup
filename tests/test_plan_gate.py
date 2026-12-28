"""Plan gate: no job is dispatched without why, how, success, stops and assumptions."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from wsl.pi_plan_gate import PLAN_FIELDS, format_plan, plan_gate_errors

if __package__:
    from .test_supervisor import COMPLETE_PLAN, SupervisorFixture
else:
    from test_supervisor import COMPLETE_PLAN, SupervisorFixture


ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("pwsh")
GATE = ROOT / "wsl" / "pi_plan_gate.py"
SUPERVISOR = ROOT / "supervisor" / "pi-supervisor.sh"


class PlanGateUnitTest(unittest.TestCase):
    def test_complete_plan_passes(self):
        self.assertEqual(plan_gate_errors(COMPLETE_PLAN), [])

    def test_missing_plan_names_every_required_field(self):
        for plan in (None, [], "why", 7):
            with self.subTest(plan=plan):
                errors = plan_gate_errors(plan)
                self.assertEqual(len(errors), 1)
                for name in PLAN_FIELDS:
                    self.assertIn(name, errors[0])

    def test_empty_plan_object_names_every_field(self):
        errors = plan_gate_errors({})
        self.assertEqual(len(errors), len(PLAN_FIELDS))
        joined = " ".join(errors)
        for name in PLAN_FIELDS:
            self.assertIn(f"plan.{name}", joined)

    def test_each_missing_field_is_named(self):
        for missing in PLAN_FIELDS:
            with self.subTest(missing=missing):
                plan = {name: value for name, value in COMPLETE_PLAN.items() if name != missing}
                errors = plan_gate_errors(plan)
                self.assertEqual(len(errors), 1)
                self.assertIn(f"plan.{missing}", errors[0])

    def test_empty_and_malformed_values_are_rejected(self):
        mutations = (
            {"why": "   "}, {"why": 7}, {"how": ""}, {"how": ["list"]},
            {"successCriteria": []}, {"successCriteria": "pass"}, {"successCriteria": ["ok", "  "]},
            {"nonGoals": [None]}, {"inputs": {}}, {"stopConditions": ["ok", ""]}, {"assumptions": ["a", 3]},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                field = next(iter(mutation))
                plan = dict(COMPLETE_PLAN)
                plan.update(mutation)
                errors = plan_gate_errors(plan)
                self.assertEqual(len(errors), 1)
                self.assertIn(f"plan.{field}", errors[0])

    def test_cli_accepts_a_complete_plan_file(self):
        with tempfile.TemporaryDirectory() as directory:
            plan_file = Path(directory) / "plan.json"
            plan_file.write_text(json.dumps(COMPLETE_PLAN))
            result = subprocess.run([sys.executable, GATE, str(plan_file)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cli_rejects_an_incomplete_plan_file(self):
        with tempfile.TemporaryDirectory() as directory:
            plan_file = Path(directory) / "plan.json"
            plan = {name: value for name, value in COMPLETE_PLAN.items() if name not in ("why", "nonGoals")}
            plan_file.write_text(json.dumps(plan))
            result = subprocess.run([sys.executable, GATE, str(plan_file)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("plan gate", result.stderr)
        self.assertIn("plan.why", result.stderr)
        self.assertIn("plan.nonGoals", result.stderr)

    def test_cli_rejects_an_unreadable_plan_file(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "absent.json"
            result = subprocess.run([sys.executable, GATE, str(missing)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("cannot read plan file", result.stderr)
            broken = Path(directory) / "broken.json"
            broken.write_text("{not json")
            result = subprocess.run([sys.executable, GATE, str(broken)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot read plan file", result.stderr)

    def test_cli_accepts_a_bom_and_prints_the_validated_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            plan_file = Path(directory) / "plan.json"
            plan_file.write_text(json.dumps(COMPLETE_PLAN), encoding="utf-8-sig")
            result = subprocess.run([sys.executable, GATE, str(plan_file)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), COMPLETE_PLAN)

    def test_shipped_examples_pass_the_gate(self):
        plan = json.loads((ROOT / "supervisor" / "plan-example.json").read_text())
        task = json.loads((ROOT / "supervisor" / "task-example.json").read_text())
        self.assertEqual(plan_gate_errors(plan), [])
        self.assertEqual(plan_gate_errors(task["plan"]), [])


@unittest.skipUnless(POWERSHELL and os.name != "nt", "pwsh with a stand-in wsl command is required")
class WindowsDispatchPlanGateTest(unittest.TestCase):
    def test_queue_reads_a_plan_file_with_brackets_in_its_name(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "wsl").write_text('#!/bin/sh\nshift 3\nexec "$@"\n')
            (home / "pi-supervisor.sh").write_text('#!/bin/sh\n[ "$1" != submit ] || cat > "$HOME/payload.json"\n')
            for name in ("wsl", "pi-supervisor.sh"):
                (home / name).chmod(0o700)
            plan = home / "plan[1].json"
            plan.write_text(json.dumps(COMPLETE_PLAN))
            env = dict(os.environ, HOME=str(home), PATH=f"{home}{os.pathsep}{os.environ['PATH']}")
            result = subprocess.run(
                [POWERSHELL, "-NoProfile", "-File", ROOT / "scripts" / "swarm.ps1", "queue", "-Repo", "~/code/x",
                 "-TaskId", "bracket", "-Plan", plan, "-Distro", "fake"], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads((home / "payload.json").read_text())["plan"], COMPLETE_PLAN)


class InstallerPlanGateTest(unittest.TestCase):
    """The installed copies must import without the source checkout."""

    def install(self, files, entry_points):
        with tempfile.TemporaryDirectory() as directory:
            for name in files:
                target = Path(directory) / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, target)
            for name in entry_points:
                result = subprocess.run([sys.executable, "-B", Path(directory) / name, "--help"],
                                        cwd=directory, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((Path(directory) / "wsl" / "pi_plan_gate.py").is_file())

    def test_windows_installer_deploys_every_import(self):
        launcher = (ROOT / "scripts" / "04-tmux-launcher.ps1").read_text(encoding="utf-8-sig")
        block = re.search(r"\$localFiles = @\((.*?)\)", launcher, re.S)[1]
        self.install(re.findall(r'"([^"]+)"', block), ["supervisor/pi_supervisor.py", "wsl/pi_handoff.py"])

    def test_linux_setup_deploys_every_import(self):
        setup = (ROOT / "linux" / "setup.sh").read_text()
        files = re.findall(r'(?m)^install -Dm 0644 "\$ROOT/([^"]+)"', setup)
        self.install(files, ["wsl/pi_handoff.py"])


class SupervisorPlanGateTest(SupervisorFixture, unittest.TestCase):
    def submit_raw(self, payload):
        return subprocess.run([SUPERVISOR, "submit"], input=json.dumps(payload), text=True,
                              capture_output=True, env=self.env, timeout=15)

    def test_submit_without_a_plan_is_rejected_with_a_clear_message(self):
        self.command("status")
        result = self.submit_raw(dict(id="g-no-plan", repo=str(self.repo), localProfile="basalt"))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("plan gate", result.stderr)
        for name in PLAN_FIELDS:
            self.assertIn(name, result.stderr)
        self.assertEqual(list((self.queue / "queued").glob("*.json")), [])

    def test_submit_names_each_missing_plan_field(self):
        self.command("status")
        for missing in PLAN_FIELDS:
            with self.subTest(missing=missing):
                plan = {name: value for name, value in COMPLETE_PLAN.items() if name != missing}
                result = self.submit_raw(dict(id="g-partial", repo=str(self.repo), localProfile="basalt",
                                              plan=plan))
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"plan.{missing}", result.stderr)
        self.assertEqual(list((self.queue / "queued").glob("*.json")), [])

    def test_submit_with_a_complete_plan_queues_the_job(self):
        self.command("status")
        result = self.submit_raw(dict(id="g-ok", repo=str(self.repo), localProfile="basalt",
                                      plan=COMPLETE_PLAN))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Queued: g-ok", result.stdout)
        self.assertTrue((self.queue / "queued" / "g-ok.json").is_file())

    def test_dropped_job_without_a_plan_is_rejected_before_dispatch(self):
        self.command("status")
        (self.queue / "queued" / "drop.json").write_text(json.dumps(
            dict(id="drop", repo=str(self.repo), localProfile="basalt")))
        self.command("once")
        self.assertEqual(list((self.queue / "queued").glob("*.json")), [])
        rejected = list((self.queue / "rejected").glob("*.json"))
        self.assertEqual(len(rejected), 1)
        self.assertEqual(json.loads(rejected[0].read_text())["id"], "drop")
        report = next((self.root / "reports").glob("*.md")).read_text()
        self.assertIn("plan_gate", report)
        self.assertIn("why", report)
        self.assertEqual(self.event_list(), [])

    def test_dropped_job_with_a_complete_plan_is_dispatched(self):
        self.command("status")
        (self.queue / "queued" / "drop.json").write_text(json.dumps(
            dict(id="drop", repo=str(self.repo), localProfile="basalt", plan=COMPLETE_PLAN)))
        self.command("once")
        self.assertEqual(self.event_list(), [["drop", "start", "basalt"], ["drop", "end", "basalt"]])
        self.assertEqual(self.receipt("needs_review", "drop")["plan"], COMPLETE_PLAN)

    def test_a_planless_drop_does_not_block_a_corrected_drop_with_the_same_id(self):
        self.command("status")
        job = dict(id="drop", repo=str(self.repo), localProfile="basalt")
        (self.queue / "queued" / "drop.json").write_text(json.dumps(job))
        (self.queue / "queued" / "drop-fixed.json").write_text(json.dumps(job | {"plan": COMPLETE_PLAN}))
        self.command("once")
        self.assertEqual(self.receipt("needs_review", "drop")["plan"], COMPLETE_PLAN)
        rejected = list((self.queue / "rejected").glob("*.json"))
        self.assertEqual([json.loads(path.read_text()) for path in rejected], [job])
        self.assertEqual(list((self.queue / "queued").glob("*.json")), [])

    def test_the_plan_reaches_the_model_prompt(self):
        prompt = self.root / "prompt.txt"
        runner = self.root / "prompt-runner.py"
        runner.write_text("import pathlib, sys\n"
                          "if '--check' not in sys.argv:\n"
                          f"    pathlib.Path({str(prompt)!r}).write_text(sys.stdin.read())\n")
        self.env["PI_LOCAL_RUNNER"] = str(runner)
        self.submit("prompted", prompt="Do the work")
        self.command("once")
        self.assertIn("Instructions: Do the work\n" + format_plan(COMPLETE_PLAN), prompt.read_text())


class WallPlanGateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.code = self.home / "code"
        self.repo = self.code / "example"
        self.repo.mkdir(parents=True)
        worktree = self.home / "pi-worktree.sh"
        shutil.copyfile(ROOT / "wsl" / "pi-worktree.sh", worktree)
        worktree.chmod(0o700)
        self.runner = self.home / "fake-runner.py"
        self.runner.write_text("import sys\nsys.exit(0)\n")
        self.plan_file = self.home / "plan.json"
        self.plan_file.write_text(json.dumps(COMPLETE_PLAN))
        self.env = dict(os.environ, HOME=str(self.home), PI_ROLE="",
                        PI_CODE_DIR=str(self.code), PI_LOG_DIR=str(self.home / "pi-logs"),
                        PI_LOCAL_PROFILE="basalt", PI_LOCAL_RUNNER=str(self.runner),
                        PI_WORKTREE_HELPER=str(worktree),
                        GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
        self.git("init", "-b", "main")
        self.git("commit", "--allow-empty", "-m", "base")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True,
                                       env=self.env, stderr=subprocess.DEVNULL)

    def run_swarm(self, *args):
        return subprocess.run(["bash", ROOT / "wsl" / "pi-swarm.sh", *args], capture_output=True,
                              text=True, env=self.env, timeout=30)

    def state(self, task):
        return json.loads((self.code / ".swarm" / f"{task}.json").read_text())

    def test_job_init_without_a_plan_is_rejected(self):
        result = self.run_swarm("job-init", str(self.repo), "gated", "free", "0", "Fixture")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("plan gate", result.stderr)
        for name in PLAN_FIELDS:
            self.assertIn(name, result.stderr)
        self.assertFalse((self.code / ".swarm" / "gated.json").exists())

    def test_job_init_with_an_incomplete_plan_names_the_missing_fields(self):
        plan = {name: value for name, value in COMPLETE_PLAN.items() if name not in ("why", "stopConditions")}
        self.plan_file.write_text(json.dumps(plan))
        result = self.run_swarm("job-init", "--plan", str(self.plan_file), str(self.repo), "gated",
                                "free", "0", "Fixture")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("plan.why", result.stderr)
        self.assertIn("plan.stopConditions", result.stderr)
        self.assertFalse((self.code / ".swarm" / "gated.json").exists())

    def test_job_init_with_a_missing_plan_file_is_rejected(self):
        result = self.run_swarm("job-init", "--plan", str(self.home / "absent.json"), str(self.repo),
                                "gated", "free", "0", "Fixture")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot read plan file", result.stderr)

    def test_job_init_with_a_complete_plan_records_the_plan(self):
        result = self.run_swarm("job-init", "--plan", str(self.plan_file), str(self.repo), "planned",
                                "free", "0", "Fixture")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.state("planned")["plan"], COMPLETE_PLAN)

    def test_job_init_expands_a_home_relative_plan_path(self):
        result = self.run_swarm("job-init", "--plan", "~/plan.json", str(self.repo), "tilde", "free", "0", "Fixture")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.state("tilde")["plan"], COMPLETE_PLAN)

    def test_the_plan_reaches_the_stage_prompt(self):
        prompt = self.home / "prompt.txt"
        self.runner.write_text("import pathlib, sys\n"
                               "if '--check' not in sys.argv:\n"
                               f"    pathlib.Path({str(prompt)!r}).write_text(sys.stdin.read())\n")
        init = self.run_swarm("job-init", "--plan", str(self.plan_file), str(self.repo), "staged",
                              "free", "0", "Fixture")
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        result = self.run_swarm("delegate", "lead", "Plan it", "staged")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Stage assignment:\nPlan it\n\n" + format_plan(COMPLETE_PLAN), prompt.read_text())

    def test_dispatch_requires_and_forwards_the_plan(self):
        refused = self.run_swarm("dispatch", str(self.repo), "dispatched")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("plan gate", refused.stderr)
        result = self.run_swarm("dispatch", "--plan", str(self.plan_file), str(self.repo), "dispatched")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.state("dispatched")["plan"], COMPLETE_PLAN)


if __name__ == "__main__":
    unittest.main()
