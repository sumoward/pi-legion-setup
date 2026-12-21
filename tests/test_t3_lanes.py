import json, subprocess, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import t3_lanes as lanes


def status_payload():
    return {
        "schemaVersion": 1, "state": "running",
        "jobs": [{
            "id": "job1", "title": "Fix login", "status": "running",
            "branch": "swarm/job1", "prReady": True,
            "updatedAt": "2026-12-21T22:00:00+00:00",
            "roles": {
                "lead": {"model": "basalt/qwen4", "status": "running",
                         "lane": "unknown"},
                "worker1": {"model": "moonshot/kimi-k3.1-pro",
                            "status": "running", "lane": "paid"},
                "worker2": {"model": "devin/default",
                            "status": "idle", "lane": "paid"},
                "shell": {"model": "bash", "status": "idle",
                          "lane": "unknown"},
            }}],
        "queue": {"claimed": [{"id": "q1", "title": "Docs",
                               "model": "local/basalt",
                               "lane": "free"}],
                  "queued": [{"id": "q2", "title": "Mystery",
                              "model": "acme/model-x",
                              "lane": "unknown"}]},
        "factory": {"features": [{
            "id": "alpha-widget", "title": "Alpha widget",
            "state": "running", "group": "ghosts",
            "branch": "factory/alpha-widget",
            "lead": "basalt/qwen4", "leadClass": "local",
            "worker": "basalt/qwen4", "workerClass": "local"}]},
    }


class Classify(unittest.TestCase):
    def test_basalt_is_free_local_even_as_provider_model(self):
        # status.py's derived lane calls basalt/qwen4 unknown; the
        # lane layer recomputes from provider knowledge.
        lane = lanes.classify_lane(model="basalt/qwen4")
        self.assertEqual((lane["lane"], lane["local"], lane["label"]),
                         ("free", True, "FREE·local"))

    def test_included_is_never_free(self):
        for provider in ("devin", "muse"):
            lane = lanes.classify_lane(provider, "default",
                                       classification="free")
            self.assertEqual(lane["lane"], "included")
            self.assertIn("not-free", lane["label"])
            self.assertTrue(lane["warnings"])

    def test_paid_declared_free_is_corrected(self):
        lane = lanes.classify_lane("moonshot", "kimi-k3.1-pro",
                                   classification="free")
        self.assertEqual(lane["lane"], "paid")
        self.assertTrue(lane["warnings"])

    def test_unknown_stays_unknown(self):
        lane = lanes.classify_lane(model="acme/model-x")
        self.assertEqual((lane["lane"], lane["label"]),
                         ("unknown", "COST UNKNOWN"))

    def test_free_external_and_declared_local(self):
        self.assertEqual(lanes.classify_lane(
            model="opencode/deepseek-v4.1-flash-free")["lane"], "free")
        lane = lanes.classify_lane("custom", "m", classification="local")
        self.assertEqual((lane["lane"], lane["local"]), ("free", True))

    def test_bad_classification_rejected(self):
        with self.assertRaises(ValueError):
            lanes.classify_lane("x", "y", classification="cheap")


class Threads(unittest.TestCase):
    def test_thread_title_labels_lane_role_model(self):
        t = lanes.thread_descriptor(
            thread_id="fix-login", title="Fix login", role="lead",
            provider="basalt", model="qwen4")
        self.assertEqual(t["threadTitle"],
                         "[FREE·local] lead · basalt/qwen4 · Fix login")
        self.assertEqual(t["branch"], "t3/fix-login")
        self.assertEqual(t["worktree"], ".worktrees/fix-login")
        self.assertEqual(t["dispatch"]["decision"], "allow")

    def test_paid_thread_dispatch_needs_approval(self):
        t = lanes.thread_descriptor(
            thread_id="x", title="X", role="worker1",
            model="moonshot/kimi-k3.1-pro")
        self.assertEqual(t["role"], "worker")
        self.assertTrue(t["threadTitle"].startswith("[PAID] worker"))
        self.assertEqual(t["dispatch"]["decision"], "require_approval")

    def test_roles_normalised_and_unknown_rejected(self):
        self.assertEqual(lanes.normalize_role("worker2"), "reviewer")
        self.assertEqual(lanes.normalize_role("shell"), "tester")
        with self.assertRaises(ValueError):
            lanes.normalize_role("boss")

    def test_factory_conventions_kept(self):
        plan = lanes.worktree_plan("alpha-widget", source="factory")
        self.assertEqual(plan["branch"], "factory/alpha-widget")
        self.assertEqual(plan["worktree"], ".worktrees/alpha-widget")
        self.assertEqual(plan["commands"]["create"][:5],
                         ["git", "-C", ".", "worktree", "add"])
        self.assertTrue(plan["requiresApproval"]["prCreate"])
        self.assertFalse(plan["requiresApproval"]["create"])

    def test_unsafe_branch_and_repo_rejected(self):
        for bad in ("../x", "-x", "a..b", "a//b", "a.lock", ""):
            with self.assertRaises(ValueError):
                lanes.validate_branch(bad)
        with self.assertRaises(ValueError):
            lanes.worktree_plan("x", repo="--upload-pack=touch")
        with self.assertRaises(ValueError):
            lanes.worktree_plan("!!!")

    def test_title_secrets_redacted(self):
        t = lanes.thread_descriptor(
            thread_id="x", title="key api_key=supersecretvalue",
            role="worker", provider="basalt", model="qwen4")
        self.assertNotIn("supersecretvalue", t["threadTitle"])


class Approvals(unittest.TestCase):
    def test_supervised_default_matrix(self):
        d = lambda a: lanes.approval_decision("supervised", a)["decision"]
        self.assertEqual(d("edit_worktree"), "allow")
        self.assertEqual(d("run_tests"), "allow")
        self.assertEqual(d("push_branch"), "require_approval")
        self.assertEqual(d("open_pr"), "require_approval")
        self.assertEqual(d("dispatch_included"), "require_approval")

    def test_brian_gates_hold_in_every_mode(self):
        for mode in lanes.PERMISSION_MODES:
            for action in ("merge", "spend", "delete", "publish",
                           "dispatch_paid", "dispatch_unknown"):
                self.assertEqual(
                    lanes.approval_decision(mode, action)["decision"],
                    "require_approval", (mode, action))

    def test_read_only_denies_writes(self):
        self.assertEqual(lanes.approval_decision(
            "read-only", "edit_worktree")["decision"], "deny")
        self.assertEqual(lanes.approval_decision(
            "read-only", "diff")["decision"], "allow")

    def test_full_access_needs_named_approver(self):
        with self.assertRaises(ValueError):
            lanes.project_policy("p", "full-access")
        policy = lanes.project_policy("p", "full-access", "Brian")
        self.assertEqual(policy["actions"]["push_branch"], "allow")
        self.assertEqual(policy["actions"]["merge"],
                         "require_approval")

    def test_surface_dedupes_decides_and_caps(self):
        reqs = [{"id": "a", "action": "merge", "title": "M"},
                {"id": "a", "action": "merge", "title": "dup"},
                {"id": "b", "action": "edit_worktree", "title": "E"},
                {"id": "c", "action": "bogus", "title": "B"}]
        out = lanes.approvals_surface(reqs, "read-only")
        self.assertEqual([i["id"] for i in out["pending"]], ["a"])
        self.assertEqual([i["id"] for i in out["denied"]], ["b"])
        many = [{"id": str(i), "action": "merge"} for i in range(60)]
        out = lanes.approvals_surface(many)
        self.assertEqual((len(out["pending"]), out["pendingCount"],
                          out["truncated"]), (50, 60, True))


class FromStatus(unittest.TestCase):
    def test_lane_view_over_status_payload(self):
        out = lanes.from_status(status_payload())
        by_id = {t["id"]: t for t in out["threads"]}
        self.assertEqual(by_id["job1-lead"]["lane"], "free")
        self.assertEqual(by_id["job1-worker1"]["lane"], "paid")
        self.assertEqual(by_id["job1-worker2"]["lane"], "included")
        self.assertEqual(by_id["job1-worker2"]["role"], "reviewer")
        self.assertEqual(by_id["job1-shell"]["lane"], "free")
        self.assertEqual(by_id["queue-q2"]["lane"], "unknown")
        # Roles of one unit share branch+worktree: no false clash.
        self.assertEqual(by_id["alpha-widget-lead"]["worktree"],
                         ".worktrees/alpha-widget")
        self.assertEqual(by_id["alpha-widget-worker"]["branch"],
                         "factory/alpha-widget")
        self.assertEqual(by_id["alpha-widget-lead"]["group"], "ghosts")
        self.assertEqual(out["conflicts"], [])
        pending = {i["id"] for i in out["approvals"]["pending"]}
        self.assertIn("merge-job1", pending)          # prReady gate
        self.assertIn("dispatch-job1-worker1", pending)  # paid, running
        self.assertIn("dispatch-queue-q2", pending)   # unknown, queued
        self.assertNotIn("dispatch-job1-lead", pending)  # free local
        self.assertEqual(out["summary"]["paid"], 1)
        self.assertEqual(out["policy"]["mode"], "supervised")

    def test_collisions_between_units(self):
        payload = status_payload()
        payload["factory"]["features"].append({
            "id": "beta", "title": "Beta", "state": "queued",
            "group": "", "branch": "factory/alpha-widget",
            "lead": "basalt/qwen4", "leadClass": "local",
            "worker": "basalt/qwen4", "workerClass": "local"})
        out = lanes.from_status(payload)
        self.assertTrue(any(c["kind"] == "branch"
                            for c in out["conflicts"]))

    def test_ownership_overlap(self):
        conflicts = lanes.check_collisions(
            [], {"a": ["src/x"], "b": ["src/x/y"], "c": ["docs"]})
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["threads"], ["a", "b"])

    def test_bad_payload_rejected(self):
        with self.assertRaises(ValueError):
            lanes.from_status(["not", "a", "dict"])


class Cli(unittest.TestCase):
    def run_cli(self, *args, stdin=None):
        script = Path(__file__).parents[1] / 'swarm-history' / 't3_lanes.py'
        return subprocess.run([sys.executable, str(script), *args],
                              input=stdin, capture_output=True, text=True)

    def test_single_thread_cli(self):
        r = self.run_cli("--title", "Fix login", "--role", "lead",
                         "--provider", "basalt", "--model", "qwen4")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertIn("[FREE·local] lead", out["thread"]["threadTitle"])

    def test_status_stdin_cli(self):
        r = self.run_cli("--status-file", "-",
                         stdin=json.dumps(status_payload()))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["summary"]["paid"], 1)


if __name__ == '__main__':
    unittest.main()
