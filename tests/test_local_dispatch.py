"""Exercise dispatch entry points with a fake isolated runner and host commands."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class LocalDispatchTest(unittest.TestCase):
    def test_issue_header_selects_only_supported_local_profiles(self):
        workflow = (ROOT / ".github/workflows/pi-swarm-dispatch.yml").read_text()
        script = workflow.split("        run: |\n          set -euo pipefail\n          if", 1)[1]
        script = "set -euo pipefail\nif" + script.split("\n\n      - name:", 1)[0]
        for header, profile in (
            ("model: ollama/qwen3.5:9b", "ollama"),
            ("model: basalt/qwen4", "basalt"),
            ("local_profile: basalt\nmodel: ollama/qwen3.5:9b", "basalt"),
            ("model: moonshot/kimi-k2.6", "basalt"),
            ("local_profile: moonshot", None),
            ("Example:\n\x60\x60\x60yaml\nmodel: unsupported\n\x60\x60\x60", "basalt"),
            ("~~~yaml\nmodel: ollama/qwen3.5:9b\nlocal_profile: ollama\n~~~", "basalt"),
            ("model: ollama/qwen3.5:9b\nDescription:\n" + "x" * 100_000, "ollama"),
        ):
            with self.subTest(header=header), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "outputs"
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                        env=dict(os.environ, EVENT_NAME="issues", ISSUE_BODY=header,
                                                 ISSUE_NUMBER="1", ISSUE_TITLE="Fixture",
                                                 GITHUB_REPOSITORY="owner/fixture", GITHUB_OUTPUT=str(output)))
                if profile:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"local_profile={profile}\n", output.read_text())
                else:
                    self.assertEqual(result.returncode, 69, result.stderr)
                    self.assertFalse(output.exists())

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.bin = self.home / ".local/bin"
        self.bin.mkdir(parents=True)
        self.code = self.home / "code"
        self.repo = self.code / "fixture"
        (self.repo / ".git").mkdir(parents=True)
        self.runner = self.home / "pi_local.py"
        self.runner.write_text("""import os, sys
with open(os.environ["CALLS"], "a") as log:
    print("runner", *sys.argv[1:], file=log)
if sys.argv[2] == "--check" and os.environ.get("HOLD"):
    sys.exit("Held: fixture profile unavailable")
if sys.argv[2] == "--headless":
    assert sys.stdin.read().strip() == "test prompt"
""")
        self.stub("pi", 'echo "unexpected ordinary Pi" >&2; exit 98')
        self.stub("tmux", """
printf 'tmux %s\n' "$*" >> "$CALLS"
case "$1" in
  has-session) [[ "${MOCK_OLLAMA_WALL:-}" == 1 ]] ;;
  list-panes)
    if [[ "${MOCK_LEGACY_WALL:-}" == 1 ]]; then
      if [[ "$*" == *'#{@pi_local_profile}'* ]]; then
        printf 'lead|ollama\nworker1|ollama\nworker2|ollama\nshell|\n'
      else
        printf '%%1|lead\n%%2|worker1\n%%3|worker2\n%%4|shell\n'
      fi
    elif [[ "$*" == *'#{@pi_local_profile}'* ]]; then
      printf 'lead|ollama\nworker1|ollama\nworker2|ollama\nworker3|ollama\nshell|\n'
    else
      printf '%%1|lead\n%%2|worker1\n%%3|worker2\n%%5|worker3\n%%4|shell\n'
    fi
    ;;
  new-session|split-window|new-window) echo %1 ;;
esac
""")
        self.stub("git", """
printf 'git %s\n' "$*" >> "$CALLS"
if [[ "$1" == clone ]]; then
  mkdir -p "$3/.git"
  printf '%s\n' "$2" > "$3/.git/origin"
  exit 0
fi
case "$3" in
  config) cat "$2/.git/origin" ;;
  symbolic-ref) echo origin/main ;;
  show-ref) exit 1 ;;
  status) ;;
esac
""")
        self.stub("worktree", 'printf "worktree %s\\n" "$*" >> "$CALLS"; printf "%s\\n" "$4"')
        self.calls = self.home / "calls"
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"], CALLS=str(self.calls),
                        PI_LOCAL_RUNNER=str(self.runner), PI_WORKTREE_HELPER=str(self.bin / "worktree"),
                        PI_CODE_DIR=str(self.code), PI_LOCAL_PROFILE="basalt", PI_TARGET_REPO="owner/fixture",
                        PI_OPEN_DRAFT_PR="false", PI_PROMPT="test prompt")

    def stub(self, filename, script):
        path = self.bin / filename
        path.write_text("#!/bin/bash\n" + script + "\n")
        path.chmod(0o755)

    def launch(self, script, *args, **env):
        return subprocess.run(["bash", ROOT / "wsl" / script, *args], capture_output=True,
                              text=True, env=self.env | env, timeout=10)

    def test_interactive_wall_validates_then_uses_isolated_runner_for_every_role(self):
        result = self.launch("pi-swarm.sh", "start", str(self.repo), PI_LEAD_STRICT="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.calls.read_text().splitlines()
        check = commands.index("runner basalt --check")
        launches = [i for i, line in enumerate(commands) if "--system-prompt-file" in line]
        self.assertEqual(len(launches), 4)  # lead + 3 workers
        self.assertTrue(all(i > check and str(self.runner) in commands[i] for i in launches))
        self.assertIn("--lead-strict", commands[launches[0]])
        self.assertNotIn("--lead-strict", commands[launches[1]])

    def test_default_wall_prompts_name_the_three_focused_roles(self):
        result = self.launch("pi-swarm.sh", "start", str(self.repo))
        self.assertEqual(result.returncode, 0, result.stderr)
        prompts = self.code / ".swarm"
        self.assertIn("Plan and coordinate", (prompts / "prompt-default-lead.txt").read_text())
        for role, label in (("worker1", "Architect/builder"),
                            ("worker2", "Tester/verifier"),
                            ("worker3", "Judge/interrogator")):
            with self.subTest(role=role):
                self.assertIn(label, (prompts / f"prompt-default-{role}.txt").read_text())

    def test_wall_scaling_beyond_default_requires_recorded_justification(self):
        # Unjustified scale-up is refused before any pane is created.
        result = self.launch("pi-swarm.sh", "start", str(self.repo), PI_WORKER_COUNT="4")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PI_SCALE_JUSTIFICATION", result.stderr)
        self.assertNotIn("tmux new-session", self.calls.read_text())
        # A blank justification is refused too.
        self.calls.unlink(missing_ok=True)
        result = self.launch("pi-swarm.sh", "start", str(self.repo),
                             PI_WORKER_COUNT="4", PI_SCALE_JUSTIFICATION="   ")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PI_SCALE_JUSTIFICATION", result.stderr)
        # A justified scale-up launches the extra workers and records the reason.
        self.calls.unlink(missing_ok=True)
        result = self.launch("pi-swarm.sh", "start", str(self.repo), PI_WORKER_COUNT="5",
                             PI_SCALE_JUSTIFICATION="Sharpened plan: two parallel builders "
                                                    "need separate panes")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        commands = self.calls.read_text()
        launches = [line for line in commands.splitlines() if "--system-prompt-file" in line]
        self.assertEqual(len(launches), 6)  # lead + 5 workers
        self.assertIn("@pi_role worker5", commands)
        log = (self.code / ".swarm" / "scale-justifications.log").read_text()
        self.assertIn("worker_count=5", log)
        self.assertIn("Sharpened plan: two parallel builders need separate panes", log)

    def test_invalid_worker_count_is_rejected(self):
        for bad in ("abc", "1", "0"):
            with self.subTest(count=bad):
                result = self.launch("pi-swarm.sh", "start", str(self.repo), PI_WORKER_COUNT=bad)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("PI_WORKER_COUNT", result.stderr)

    def test_interactive_and_github_hold_instead_of_falling_back(self):
        for script, args in (("pi-swarm.sh", ("start", str(self.repo))), ("pi-github-dispatch.sh", ())):
            with self.subTest(script=script):
                self.calls.unlink(missing_ok=True)
                result = self.launch(script, *args, HOLD="1", PI_LOCAL_PROFILE="ollama")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Held: fixture profile unavailable", result.stderr)
                commands = self.calls.read_text()
                self.assertIn("runner ollama --check", commands)
                self.assertNotIn("tmux new-session", commands)
                self.assertNotIn("git ", commands)
                self.assertNotIn("--headless", commands)

    def test_reset_keeps_ollama_wall_without_an_explicit_override(self):
        result = self.launch("pi-swarm.sh", "reset-wall", str(self.repo), "fresh", "all",
                             PI_LOCAL_PROFILE="", MOCK_OLLAMA_WALL="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        commands = self.calls.read_text()
        self.assertIn("runner ollama --check", commands)
        self.assertNotIn("runner basalt --check", commands)
        self.assertEqual(sum("ollama --system-prompt-file" in line for line in commands.splitlines()), 4)  # lead + 3 workers keep Ollama

    def test_reset_legacy_wall_without_worker3_skips_its_backend(self):
        result = self.launch("pi-swarm.sh", "reset-wall", str(self.repo), "fresh", "all",
                             PI_LOCAL_PROFILE="", MOCK_OLLAMA_WALL="1",
                             MOCK_LEGACY_WALL="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        commands = self.calls.read_text()
        self.assertIn("runner ollama --check", commands)
        self.assertNotIn("runner basalt --check", commands)
        self.assertEqual(sum("ollama --system-prompt-file" in line for line in commands.splitlines()), 3)

    def test_github_host_git_and_headless_runner_have_separate_paths(self):
        checkout = self.code / "owner/fixture/.git"
        checkout.mkdir(parents=True)
        (checkout / "origin").write_text("git@github.com:Owner/Fixture.git\n")
        result = self.launch("pi-github-dispatch.sh", PI_TASK_ID="mock-dispatch")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.calls.read_text()
        self.assertLess(commands.index("runner basalt --check"), commands.index(" fetch origin"))
        self.assertLess(commands.index(" fetch origin"), commands.index("runner basalt --headless"))

    def test_github_clones_same_basename_under_each_owner(self):
        for owner in ("first", "second"):
            with self.subTest(owner=owner):
                result = self.launch("pi-github-dispatch.sh", PI_TASK_ID="same-task",
                                     PI_TARGET_REPO=f"{owner}/fixture")
                self.assertEqual(result.returncode, 0, result.stderr)
                checkout = self.code / owner / "fixture"
                self.assertIn(f"worktree create --github-repo {owner}/fixture {checkout} same-task origin/main",
                              self.calls.read_text())
                self.assertEqual((checkout / ".git/origin").read_text().strip(),
                                 f"https://github.com/{owner}/fixture.git")
        self.assertFalse((self.repo / ".git/origin").exists())

    def test_github_resumes_published_task_and_never_overwrites_local_work(self):
        (self.bin / "git").unlink()
        origin = self.home / "origin"

        def git(*args):
            return subprocess.check_output(["git", *args], text=True, stderr=subprocess.PIPE).strip()

        git("init", "-q", "-b", "main", origin)

        def commit(repo, message):
            git("-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                "commit", "-qm", message, "--allow-empty")
            return git("-C", repo, "rev-parse", "HEAD")

        commit(origin, "default branch")
        git("-C", origin, "switch", "-qc", "pi/same-task")
        first = commit(origin, "published task commit")
        git("-C", origin, "switch", "-q", "main")
        env = dict(PI_TASK_ID="same-task", PI_WORKTREE_HELPER=str(ROOT / "wsl/pi-worktree.sh"),
                   PI_WT_BASE=str(self.code / ".worktrees"), GIT_CONFIG_COUNT="1",
                   GIT_CONFIG_KEY_0=f"url.{origin}.insteadOf",
                   GIT_CONFIG_VALUE_0="https://github.com/owner/fixture.git")
        worktree = self.code / ".worktrees/.github/owner/fixture/same-task"
        result = self.launch("pi-github-dispatch.sh", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(git("-C", worktree, "rev-parse", "HEAD"), first)

        git("-C", origin, "switch", "-q", "pi/same-task")
        second = commit(origin, "new published task commit")
        result = self.launch("pi-github-dispatch.sh", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(git("-C", worktree, "rev-parse", "HEAD"), second)

        local = commit(worktree, "unpublished local work")
        result = self.launch("pi-github-dispatch.sh", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(git("-C", worktree, "rev-parse", "HEAD"), local)

        commit(origin, "divergent published task commit")
        self.calls.unlink()
        result = self.launch("pi-github-dispatch.sh", **env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local task work was preserved", result.stderr)
        self.assertEqual(git("-C", worktree, "rev-parse", "HEAD"), local)
        self.assertNotIn("--headless", self.calls.read_text())

    def test_github_rejects_wrong_or_missing_origin_without_fetching(self):
        checkout = self.code / "owner/fixture/.git"
        checkout.mkdir(parents=True)
        for origin in ("", "https://github.com/another/fixture.git"):
            with self.subTest(origin=origin):
                self.calls.unlink(missing_ok=True)
                (checkout / "origin").write_text(origin)
                result = self.launch("pi-github-dispatch.sh")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Checkout origin does not match owner/fixture", result.stderr)
                self.assertNotIn(" fetch ", self.calls.read_text())
                self.assertNotIn(" set-url ", self.calls.read_text())
                self.assertNotIn("--headless", self.calls.read_text())
                self.assertEqual((checkout / "origin").read_text(), origin)


class GithubWorktreeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.code = Path(directory.name)
        self.repos = [self.code / owner / "fixture" for owner in ("first", "second")]
        self.env = dict(os.environ, PI_CODE_DIR=str(self.code),
                        PI_WT_BASE=str(self.code / ".worktrees"))
        for repo in self.repos:
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
            subprocess.run(["git", "-C", repo, "-c", "user.name=Test",
                            "-c", "user.email=test@example.com", "commit", "-qm", "seed", "--allow-empty"],
                           check=True)

    def worktree(self, command, identity, repo):
        return subprocess.run(["bash", ROOT / "wsl/pi-worktree.sh", command,
                               "--github-repo", identity, repo, "same-task"],
                              capture_output=True, text=True, env=self.env, timeout=10)

    def test_worktree_namespaces_and_reuses_same_task_by_owner(self):
        for repo in self.repos:
            with self.subTest(repo=repo):
                identity = f"{repo.parent.name}/fixture"
                path = self.code / ".worktrees/.github" / identity / "same-task"
                for _ in range(2):
                    result = self.worktree("create", identity, repo)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), str(path))
                result = self.worktree("remove", identity, repo)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(path.exists())

    def test_wrong_repository_cannot_reuse_or_remove_existing_worktree(self):
        result = self.worktree("create", "first/fixture", self.repos[0])
        self.assertEqual(result.returncode, 0, result.stderr)
        path = Path(result.stdout.strip())
        for command in ("create", "remove"):
            with self.subTest(command=command):
                result = self.worktree(command, "first/fixture", self.repos[1])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Worktree does not belong", result.stderr)
                self.assertTrue(path.is_dir())
