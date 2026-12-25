import json, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import factory


def features():
    return [{"title": "Alpha widget", "ownership": ["src/alpha"]},
            {"title": "Beta widget", "ownership": ["src/beta"]},
            {"title": "Gamma widget", "ownership": ["docs/gamma.md"]}]


class Factory(unittest.TestCase):
    def planned(self, **kw):
        state = factory.empty_state()
        state, run = factory.plan_run(state, features(), run_id="run-1", **kw)
        return state, run

    def test_free_local_defaults_and_branches(self):
        state, run = self.planned()
        self.assertEqual(run["estimatedCostUsd"], 0)
        for f in state["features"]:
            self.assertEqual(f["worker"]["classification"], "local")
            self.assertEqual(f["lead"]["classification"], "local")
            self.assertTrue(f["branch"].startswith("factory/"))
            self.assertTrue(f["worktree"].startswith(".worktrees/"))

    def test_single_feature_is_not_factory(self):
        with self.assertRaises(ValueError):
            factory.plan_run(factory.empty_state(), features()[:1])

    def test_supervised_parallelism_cap(self):
        with self.assertRaises(ValueError):
            self.planned(max_parallel=4)
        state, _ = self.planned(max_parallel=2)
        factory.start_feature(state, "alpha-widget")
        factory.start_feature(state, "beta-widget")
        with self.assertRaises(ValueError):
            factory.start_feature(state, "gamma-widget")

    def test_ownership_conflicts_and_unsafe_paths(self):
        bad = [{"title": "A", "ownership": ["src"]},
               {"title": "B", "ownership": ["src/beta"]}]
        with self.assertRaises(ValueError):
            factory.plan_run(factory.empty_state(), bad)
        with self.assertRaises(ValueError):
            factory.plan_run(factory.empty_state(),
                             [{"title": "A", "ownership": ["../etc"]},
                              {"title": "B", "ownership": ["src"]}])

    def test_paid_lead_requires_caps_and_estimate(self):
        lead = {"provider": "moonshot", "model": "kimi",
                "classification": "paid", "estimatedCostUsd": 1.0}
        with self.assertRaises(ValueError):
            self.planned(lead=lead)
        with self.assertRaises(ValueError):
            self.planned(lead={**lead, "estimatedCostUsd": None},
                         run_cost_cap_usd=10, daily_cost_cap_usd=10)
        with self.assertRaises(ValueError):  # 3 features x $1 > $2 cap
            self.planned(lead=lead, run_cost_cap_usd=2,
                         daily_cost_cap_usd=10)
        state, run = self.planned(lead=lead, run_cost_cap_usd=10,
                                  daily_cost_cap_usd=10)
        self.assertEqual(run["estimatedCostUsd"], 3.0)

    def test_cost_breach_trips_kill_switch(self):
        lead = {"provider": "moonshot", "model": "kimi",
                "classification": "paid", "estimatedCostUsd": 1.0}
        state, _ = self.planned(lead=lead, run_cost_cap_usd=5,
                                daily_cost_cap_usd=5)
        factory.start_feature(state, "alpha-widget")
        factory.record_cost(state, "alpha-widget", 6.0, today="2026-12-20")
        self.assertTrue(state["killSwitch"])
        self.assertEqual(factory._feature(state, "alpha-widget")["state"],
                         "blocked")
        with self.assertRaises(ValueError):
            factory.start_feature(state, "beta-widget")
        factory.resume(state)
        # Budget is exhausted: paid start is refused at admission.
        with self.assertRaises(ValueError):
            factory.start_feature(state, "beta-widget")

    def test_eval_gate_and_merge_queue(self):
        state, _ = self.planned()
        factory.start_feature(state, "alpha-widget")
        factory.complete_feature(state, "alpha-widget", cost_usd=0)
        factory.record_eval(state, "alpha-widget", passed=8, total=8)
        self.assertEqual([f["id"] for f in factory.merge_queue(state)],
                         ["alpha-widget"])
        with self.assertRaises(ValueError):
            factory.approve_merge(state, "alpha-widget", approved_by="")
        factory.approve_merge(state, "alpha-widget", approved_by="Brian")
        factory.mark_merged(state, "alpha-widget", commit="abc123")
        self.assertEqual(factory._feature(state, "alpha-widget")["state"],
                         "done")

    def test_eval_failures_block_merge(self):
        state, _ = self.planned()
        for fid, kw in (("alpha-widget", dict(passed=7, total=8)),
                        ("beta-widget", dict(passed=8, total=8,
                                             critical_failures=1)),
                        ("gamma-widget", dict(passed=8, total=8,
                                              false_completion_rate=0.5))):
            factory.start_feature(state, fid)
            factory.complete_feature(state, fid, cost_usd=0)
            factory.record_eval(state, fid, **kw)
            self.assertEqual(factory._feature(state, fid)["state"], "blocked")
        self.assertEqual(factory.merge_queue(state), [])

    def test_kill_switch_blocks_running(self):
        state, _ = self.planned()
        factory.start_feature(state, "alpha-widget")
        factory.kill(state, "stop")
        self.assertEqual(factory._feature(state, "alpha-widget")["state"],
                         "blocked")
        with self.assertRaises(ValueError):
            factory.plan_run(state, features(), run_id="run-2")

    def test_ledger_entry_unknown_cost_and_record(self):
        state, _ = self.planned()
        feature = factory._feature(state, "alpha-widget")
        entry = factory.ledger_entry(feature)
        self.assertIsNone(entry["costUsd"])
        self.assertEqual(entry["classification"], "local")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            factory.record_ledger(feature, ledger)
            factory.record_ledger(feature, ledger)  # idempotent
            rows = Path(ledger).read_text().strip().splitlines()
            self.assertEqual(len(rows), 1)
            self.assertEqual(json.loads(rows[0])["id"],
                             f"factory:{state['stateId']}:run-1:"
                             "alpha-widget")

    def test_ledger_merged_supersedes_complete_record(self):
        # Regression: complete and mark-merged share the base ledger
        # id; the merged record used to be silently dropped as a
        # "duplicate", leaving the ledger at the eval outcome with
        # no commit.
        import build_ledger
        state, _ = self.planned()
        factory.start_feature(state, "alpha-widget")
        feature = factory.complete_feature(
            state, "alpha-widget", cost_usd=0,
            pr_url="https://github.com/sumoward/pi-legion-setup/pull/99")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            factory.record_ledger(feature, ledger)
            factory.record_eval(state, "alpha-widget", passed=8, total=8)
            factory.approve_merge(state, "alpha-widget",
                                  approved_by="Brian")
            factory.mark_merged(state, "alpha-widget", commit="abc1234")
            merged = factory.record_ledger(feature, ledger,
                                           outcome="merged")
            base = f"factory:{state['stateId']}:run-1:alpha-widget"
            self.assertEqual(merged["id"], base + ":v2")
            self.assertEqual(merged["supersedes"], base)
            self.assertEqual(merged["outcome"], "merged")
            self.assertEqual(merged["commit"], "abc1234")
            # Identical retry stays idempotent: no third row.
            retry = factory.record_ledger(feature, ledger,
                                          outcome="merged")
            self.assertEqual(retry["id"], merged["id"])
            rows = [json.loads(line) for line in
                    Path(ledger).read_text().strip().splitlines()]
            self.assertEqual([r["outcome"] for r in rows],
                             ["eval", "merged"])  # history preserved
            entries, _ = build_ledger.load_entries(
                ledger=ledger, cost_ledger=str(Path(tmp) / "none.jsonl"),
                queue_root=str(Path(tmp) / "no-queue"),
                eval_root=str(Path(tmp) / "no-eval"))
            self.assertEqual(len(entries), 1)  # counted once
            self.assertEqual(entries[0]["outcome"], "merged")
            summary = build_ledger.summarize(entries)
            self.assertEqual(summary["builds"], 1)
            self.assertEqual(summary["knownCostUsd"], 0)
            self.assertEqual(summary["zeroCostBuilds"], 1)

    def test_ledger_changed_cost_supersedes_not_dropped(self):
        # Unknown -> proven $0 -> corrected paid cost: each change is
        # a superseding record; none is silently ignored, and the
        # aggregate uses only the latest cost.
        import build_ledger
        state, _ = self.planned()
        feature = factory._feature(state, "alpha-widget")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            first = factory.record_ledger(feature, ledger)
            self.assertIsNone(first["costUsd"])  # unknown, not $0
            feature["costUsd"], feature["costKnown"] = 0, True
            second = factory.record_ledger(feature, ledger)
            self.assertEqual(second["id"], first["id"] + ":v2")
            self.assertEqual(second["costUsd"], 0)
            feature["costUsd"] = 1.5
            third = factory.record_ledger(feature, ledger)
            self.assertEqual(third["id"], first["id"] + ":v3")
            self.assertEqual(third["supersedes"], second["id"])
            factory.record_ledger(feature, ledger)  # identical retry
            rows = Path(ledger).read_text().strip().splitlines()
            self.assertEqual(len(rows), 3)
            entries, _ = build_ledger.load_entries(
                ledger=ledger, cost_ledger=str(Path(tmp) / "none.jsonl"),
                queue_root=str(Path(tmp) / "no-queue"),
                eval_root=str(Path(tmp) / "no-eval"))
            self.assertEqual(len(entries), 1)
            summary = build_ledger.summarize(entries)
            self.assertEqual(summary["knownCostUsd"], 1.5)
            self.assertEqual(summary["zeroCostBuilds"], 0)

    def _summary(self, build_ledger, tmp, ledger):
        entries, _ = build_ledger.load_entries(
            ledger=ledger, cost_ledger=str(Path(tmp) / "none.jsonl"),
            queue_root=str(Path(tmp) / "no-queue"),
            eval_root=str(Path(tmp) / "no-eval"))
        return build_ledger.summarize(entries)

    def test_ledger_manual_correction_then_merged_counts_once(self):
        # Devin review: a manual --supersedes correction with an
        # unrelated id is the active record; mark-merged must
        # supersede it (carrying the corrected cost), not the
        # already-superseded completion.
        import build_ledger
        state, _ = self.planned()
        factory.start_feature(state, "alpha-widget")
        feature = factory.complete_feature(state, "alpha-widget",
                                           cost_usd=1.0)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            first = factory.record_ledger(feature, ledger)
            build_ledger.append_entry(build_ledger.normalize({
                **first, "id": "manual-correction-1",
                "supersedes": first["id"], "costUsd": 1.5}, "manual"),
                ledger)
            factory.record_eval(state, "alpha-widget", passed=8, total=8)
            factory.approve_merge(state, "alpha-widget",
                                  approved_by="Brian")
            factory.mark_merged(state, "alpha-widget", commit="abc1234")
            merged = factory.record_ledger(feature, ledger,
                                           outcome="merged")
            self.assertEqual(merged["supersedes"], "manual-correction-1")
            self.assertEqual(merged["costUsd"], 1.5)  # correction kept
            summary = self._summary(build_ledger, tmp, ledger)
            self.assertEqual(summary["builds"], 1)
            self.assertEqual(summary["knownCostUsd"], 1.5)

    def test_ledger_chained_corrections_keep_corrected_cost(self):
        # Devin review round 2: chained manual corrections, and a
        # manual correction occupying a factory-style :v2 id, must
        # not revert the corrected cost on mark-merged.
        import build_ledger
        for manual_id in ("manual-1", None):  # None -> <base>:v2
            state, _ = self.planned()
            factory.start_feature(state, "alpha-widget")
            feature = factory.complete_feature(state, "alpha-widget",
                                               cost_usd=1.0)
            with tempfile.TemporaryDirectory() as tmp:
                ledger = str(Path(tmp) / "build-ledger.jsonl")
                first = factory.record_ledger(feature, ledger)
                corr = build_ledger.append_entry(
                    build_ledger.normalize({
                        **first, "id": manual_id or first["id"] + ":v2",
                        "supersedes": first["id"], "costUsd": 1.5},
                        "manual"), ledger)
                if manual_id:  # second correction, title only
                    build_ledger.append_entry(build_ledger.normalize({
                        **corr, "id": "manual-2",
                        "supersedes": corr["id"],
                        "title": "Alpha widget (corrected)"},
                        "manual"), ledger)
                factory.record_eval(state, "alpha-widget",
                                    passed=8, total=8)
                factory.approve_merge(state, "alpha-widget",
                                      approved_by="Brian")
                factory.mark_merged(state, "alpha-widget",
                                    commit="abc1234")
                merged = factory.record_ledger(feature, ledger,
                                               outcome="merged")
                self.assertEqual(merged["costUsd"], 1.5, manual_id)
                summary = self._summary(build_ledger, tmp, ledger)
                self.assertEqual(summary["builds"], 1)
                self.assertEqual(summary["knownCostUsd"], 1.5)

    def test_ledger_imported_completion_correction_kept(self):
        # Devin review round 3: a backfilled completion without
        # factory provenance (import) plus a linked correction
        # must keep the corrected cost on mark-merged.
        import build_ledger
        state, _ = self.planned()
        factory.start_feature(state, "alpha-widget")
        feature = factory.complete_feature(state, "alpha-widget",
                                           cost_usd=1.0)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            imported = build_ledger.append_entry(
                build_ledger.normalize(
                    factory.ledger_entry(feature), "import"), ledger)
            build_ledger.append_entry(build_ledger.normalize({
                **imported, "id": "manual-correction-1",
                "supersedes": imported["id"], "costUsd": 1.5},
                "manual"), ledger)
            factory.record_eval(state, "alpha-widget", passed=8, total=8)
            factory.approve_merge(state, "alpha-widget",
                                  approved_by="Brian")
            factory.mark_merged(state, "alpha-widget", commit="abc1234")
            merged = factory.record_ledger(feature, ledger,
                                           outcome="merged")
            self.assertEqual(merged["costUsd"], 1.5)
            summary = self._summary(build_ledger, tmp, ledger)
            self.assertEqual(summary["builds"], 1)
            self.assertEqual(summary["knownCostUsd"], 1.5)

    def test_ledger_cost_correction_keeps_confirmed_merge(self):
        # Devin review round 4: cost-only correction (outcome
        # "recorded", no commit) over an imported merged row must
        # not hide the confirmed merge; new row is freshly dated.
        import build_ledger
        state, _ = self.planned()
        factory.start_feature(state, "alpha-widget")
        feature = factory.complete_feature(state, "alpha-widget",
                                           cost_usd=1.0)
        factory.record_eval(state, "alpha-widget", passed=8, total=8)
        factory.approve_merge(state, "alpha-widget", approved_by="Brian")
        factory.mark_merged(state, "alpha-widget", commit="abc1234")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            imported = build_ledger.append_entry(
                build_ledger.normalize(
                    factory.ledger_entry(feature, outcome="merged"),
                    "import"), ledger)
            build_ledger.append_entry(build_ledger.normalize({
                "id": "manual-correction-1",
                "supersedes": imported["id"], "title": imported["title"],
                "taskId": imported["taskId"], "costUsd": 1.5,
                "outcome": "recorded", "commit": "",
                "timestamp": "2026-12-20T00:00:00Z"}, "manual"), ledger)
            merged = factory.record_ledger(feature, ledger,
                                           outcome="merged")
            self.assertEqual(merged["outcome"], "merged")
            self.assertEqual(merged["commit"], "abc1234")
            self.assertEqual(merged["costUsd"], 1.5)
            self.assertGreater(merged["timestamp"],
                               "2026-12-20T00:00:00Z")

    def test_ledger_merge_keeps_corrected_pr_link(self):
        # Devin review round 5: recording the merge must not
        # revert an operator-corrected PR link (or commit).
        import build_ledger
        state, _ = self.planned()
        factory.start_feature(state, "alpha-widget")
        feature = factory.complete_feature(
            state, "alpha-widget", cost_usd=1.0,
            pr_url="https://github.com/example/repo/pull/1")
        factory.record_eval(state, "alpha-widget", passed=8, total=8)
        factory.approve_merge(state, "alpha-widget", approved_by="Brian")
        factory.mark_merged(state, "alpha-widget", commit="abc1234")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            imported = build_ledger.append_entry(
                build_ledger.normalize(
                    factory.ledger_entry(feature, outcome="merged"),
                    "import"), ledger)
            build_ledger.append_entry(build_ledger.normalize({
                "id": "manual-correction-1",
                "supersedes": imported["id"], "title": imported["title"],
                "taskId": imported["taskId"], "costUsd": 1.0,
                "outcome": "merged", "commit": "def5678",
                "prUrl": "https://github.com/example/repo/pull/2",
                "timestamp": "2026-12-20T00:00:00Z"}, "manual"), ledger)
            merged = factory.record_ledger(feature, ledger,
                                           outcome="merged")
            self.assertEqual(merged["prUrl"],
                             "https://github.com/example/repo/pull/2")
            self.assertEqual(merged["commit"], "def5678")

    def test_ledger_redacted_run_id_keeps_features_separate(self):
        # Devin review: run id "rotate-token" made redaction mask
        # the feature suffix, merging unrelated features.
        import build_ledger
        state = factory.empty_state()
        state, _ = factory.plan_run(state, features(),
                                    run_id="rotate-token")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            for fid, cost in (("alpha-widget", 1.0),
                              ("beta-widget", 2.0)):
                feature = factory._feature(state, fid)
                feature["costUsd"], feature["costKnown"] = cost, True
                factory.record_ledger(feature, ledger)
            summary = self._summary(build_ledger, tmp, ledger)
            self.assertEqual(summary["builds"], 2)
            self.assertEqual(summary["knownCostUsd"], 3.0)

    def test_ledger_same_ids_in_two_states_count_separately(self):
        # Devin review: two factory states sharing one ledger and
        # the same run/feature ids are two builds, not a revision.
        import build_ledger
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "build-ledger.jsonl")
            for cost in (1.0, 2.0):
                state, _ = self.planned()
                feature = factory._feature(state, "alpha-widget")
                feature["costUsd"], feature["costKnown"] = cost, True
                factory.record_ledger(feature, ledger)
            summary = self._summary(build_ledger, tmp, ledger)
            self.assertEqual(summary["builds"], 2)
            self.assertEqual(summary["knownCostUsd"], 3.0)

    def test_status_summary_allowlisted(self):
        state, _ = self.planned()
        summary = factory.status_summary(state)
        self.assertEqual(summary["counts"]["queued"], 3)
        self.assertEqual(summary["features"][0]["worker"], "basalt/qwen4")
        self.assertIsNone(summary["features"][0]["costUsd"])
        json.dumps(summary)  # serialisable for T3

    def test_worktree_creation(self):
        state, _ = self.planned()
        feature = factory._feature(state, "alpha-widget")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)],
                           check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t",
                            "-c", "user.name=t", "commit", "-q",
                            "--allow-empty", "-m", "init"], check=True)
            target = factory.create_worktree(feature, str(repo))
            self.assertTrue(Path(target).is_dir())
            branch = subprocess.run(
                ["git", "-C", target, "branch", "--show-current"],
                capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(branch, "factory/alpha-widget")
            # Retry reuses the correct-branch worktree.
            self.assertEqual(factory.create_worktree(feature, str(repo)),
                             target)

    def test_group_membership_stable_across_states(self):
        # Brian UX note: grouped threads stay in their group, working
        # status shown in place, never moved to a Working section.
        state = factory.empty_state()
        factory.plan_run(state, [
            {"title": "A one", "ownership": ["src/a"], "group": "widgets"},
            {"title": "B two", "ownership": ["src/b"], "group": "widgets"}],
            run_id="r-group")
        factory.start_feature(state, "a-one")
        summary = factory.status_summary(state)
        by_id = {f["id"]: f for f in summary["features"]}
        self.assertEqual(by_id["a-one"]["group"], "widgets")
        self.assertEqual(by_id["a-one"]["state"], "running")
        self.assertEqual(by_id["b-two"]["group"], "widgets")

    def test_worker_count_default_lead_plus_three(self):
        state, run = self.planned()
        self.assertEqual(run["workerCount"], 3)
        self.assertEqual(run["maxParallel"], 3)
        self.assertEqual(run["activeModelCallCap"], 4)  # lead + 3
        state, run = self.planned(worker_count=2)
        self.assertEqual(run["activeModelCallCap"], 3)
        with self.assertRaises(ValueError):
            self.planned(worker_count=0)
        with self.assertRaises(ValueError):
            self.planned(worker_count=2, max_parallel=3)

    def test_worker_benchmark_recommendation(self):
        import worker_benchmark
        results = [
            {"concurrency": 2, "calls": 4, "passed": 4, "failures": 0,
             "callsPerMin": 10.0},
            {"concurrency": 3, "calls": 6, "passed": 6, "failures": 0,
             "callsPerMin": 15.0},
            {"concurrency": 4, "calls": 8, "passed": 7, "failures": 0,
             "callsPerMin": 16.0}]
        self.assertEqual(worker_benchmark.recommend(results), 3)
        fake = lambda base, model, n: {"n": n, "ok": True,
                                       "latencySec": 0.1, "tokens": 10,
                                       "error": ""}
        out = worker_benchmark.benchmark("http://x", "m", (2, 3), 1,
                                         caller=fake, clock=iter((0, 1, 2, 3)).__next__)
        self.assertEqual(out["recommendedActiveCalls"], 3)
        self.assertEqual(out["recommendedWorkers"], 2)  # lead takes a slot

    def test_cost_breach_blocks_siblings(self):
        lead = {"provider": "moonshot", "model": "kimi",
                "classification": "paid", "estimatedCostUsd": 1.0}
        state, _ = self.planned(lead=lead, run_cost_cap_usd=5,
                                daily_cost_cap_usd=5)
        factory.start_feature(state, "alpha-widget")
        factory.start_feature(state, "beta-widget")
        factory.complete_feature(state, "alpha-widget", cost_usd=6.0)
        self.assertEqual(factory._feature(state, "beta-widget")["state"],
                         "blocked")
        self.assertEqual(factory._feature(state, "alpha-widget")["state"],
                         "blocked")

    def test_status_redacts_credentials(self):
        state, _ = self.planned()
        state["features"][0]["title"] = "fix api_key=supersecretvalue123"
        state["killReason"] = "token: abcdefghijklmnop"
        summary = factory.status_summary(state)
        blob = json.dumps(summary)
        self.assertNotIn("supersecretvalue123", blob)
        self.assertNotIn("abcdefghijklmnop", blob)

    def test_cli_start_provisions_worktree_and_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"; repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)],
                           check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t",
                            "-c", "user.name=t", "commit", "-q",
                            "--allow-empty", "-m", "init"], check=True)
            feats = Path(tmp) / "features.json"
            feats.write_text(json.dumps(features()))
            state_path = str(Path(tmp) / "state.json")
            self.assertEqual(factory.main(
                ["--state", state_path, "plan", "--features", str(feats)]), 0)
            self.assertEqual(factory.main(
                ["--state", state_path, "start", "alpha-widget",
                 "--repo", str(repo)]), 0)
            self.assertTrue((repo / ".worktrees" / "alpha-widget").is_dir())
            # Read-only commands do not rewrite state.
            before = Path(state_path).read_text()
            self.assertEqual(factory.main(
                ["--state", state_path, "merge-next"]), 0)
            self.assertEqual(Path(state_path).read_text(), before)

    def test_state_roundtrip(self):
        state, _ = self.planned()
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "state.json")
            factory.save_state(state, path)
            loaded = factory.load_state(path)
            self.assertEqual(len(loaded["features"]), 3)


if __name__ == '__main__':
    unittest.main()


class SiblingReconcileTests(unittest.TestCase):
    def test_cost_breach_sibling_can_reconcile_and_resume(self):
        state = factory.empty_state()
        lead = {"provider": "x", "model": "y", "classification": "paid",
                "estimatedCostUsd": 1}
        factory.plan_run(state, [{"title": "Alpha widget", "ownership": ["a/"]},
                                 {"title": "Beta widget", "ownership": ["b/"]}],
                         lead=lead, run_cost_cap_usd=5, daily_cost_cap_usd=5)
        factory.start_feature(state, "alpha-widget")
        factory.start_feature(state, "beta-widget")
        factory.complete_feature(state, "alpha-widget", cost_usd=6.0)
        beta = factory._feature(state, "beta-widget")
        self.assertEqual(beta["state"], "blocked")
        # Reconcile in-flight sibling cost/result despite halt.
        factory.complete_feature(state, "beta-widget", cost_usd=0.25)
        self.assertEqual(beta["state"], "eval")
        self.assertEqual(beta["costUsd"], 0.25)

    def test_failed_eval_stays_blocked_after_resume(self):
        state = factory.empty_state()
        factory.plan_run(state, [{"title": "Alpha widget", "ownership": ["a/"]},
                                 {"title": "Beta widget", "ownership": ["b/"]}])
        factory.start_feature(state, "alpha-widget")
        factory.complete_feature(state, "alpha-widget", cost_usd=0)
        factory.kill(state, "stop")
        factory.record_eval(state, "alpha-widget", passed=7, total=8)
        factory.resume(state)
        self.assertEqual(factory._feature(state, "alpha-widget")["state"], "blocked")
