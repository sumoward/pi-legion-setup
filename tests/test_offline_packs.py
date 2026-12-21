import json
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import offline_packs as op

ROOT = Path(__file__).parents[1]


def pack(**over):
    base = {"id": "demo-pack", "title": "Demo", "kind": "library",
            "sizeGb": 3, "licence": "MIT", "licenceClass": "permissive",
            "tiers": ["essentials"], "sourceUrl": "https://example.org/",
            "sha256": "a" * 64, "safetyCritical": False,
            "citationRequired": False}
    base.update(over)
    return base


def manifest(*packs):
    return {"schemaVersion": 1, "name": "demo", "version": "1",
            "packs": list(packs)}


class Validate(unittest.TestCase):
    def test_clean_pack_passes(self):
        r = op.validate_manifest(manifest(pack()))
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["warnings"], [])

    def test_bad_schema_and_empty_packs(self):
        self.assertFalse(op.validate_manifest({"packs": []})["ok"])
        self.assertFalse(op.validate_manifest("nope")["ok"])

    def test_duplicate_ids_and_bad_fields(self):
        r = op.validate_manifest(manifest(
            pack(), pack(kind="bogus", sizeGb=-1, tiers=["huge"])))
        self.assertFalse(r["ok"])
        joined = " ".join(r["errors"])
        for needle in ("duplicate", "kind", "sizeGb", "tiers"):
            self.assertIn(needle, joined)

    def test_noncommercial_flagged_personal_blocked_commercial(self):
        nc = pack(licence="CC BY-NC-SA", licenceClass="non-commercial")
        personal = op.validate_manifest(manifest(nc))
        self.assertTrue(personal["ok"])
        self.assertTrue(any("non-commercial" in w
                            for w in personal["warnings"]))
        commercial = op.validate_manifest(manifest(nc), commercial=True)
        self.assertFalse(commercial["ok"])

    def test_copyleft_must_be_separate_service(self):
        embedded = pack(licence="GPL-3.0", licenceClass="copyleft")
        self.assertFalse(op.validate_manifest(manifest(embedded))["ok"])
        separate = pack(licence="GPL-3.0", licenceClass="copyleft",
                        separateService=True)
        self.assertTrue(op.validate_manifest(manifest(separate))["ok"])

    def test_unknown_licence_blocks(self):
        r = op.validate_manifest(manifest(pack(licenceClass="unknown")))
        self.assertFalse(r["ok"])

    def test_safety_critical_needs_citations_and_date(self):
        bad = pack(safetyCritical=True)
        self.assertFalse(op.validate_manifest(manifest(bad))["ok"])
        good = pack(safetyCritical=True, citationRequired=True,
                    sourceDate="2026-12-01")
        r = op.validate_manifest(manifest(good),
                                 today=date(2026, 12, 21))
        self.assertTrue(r["ok"], r)
        stale = op.validate_manifest(manifest(good),
                                     today=date(2028, 6, 1))
        self.assertTrue(any("over a year old" in w
                            for w in stale["warnings"]))

    def test_sha256_format_and_missing_checksum_warning(self):
        self.assertFalse(op.validate_manifest(
            manifest(pack(sha256="xyz")))["ok"])
        r = op.validate_manifest(manifest(pack(sha256=None)))
        self.assertTrue(r["ok"])
        self.assertTrue(any("sha256" in w for w in r["warnings"]))

    def test_default_catalogue_validates_with_flags(self):
        r = op.validate_manifest(op.catalogue_manifest(),
                                 today=date(2026, 12, 21))
        self.assertTrue(r["ok"], r["errors"])
        self.assertTrue(any("non-commercial" in w for w in r["warnings"]))
        # ...but a commercial build of the full catalogue must fail.
        self.assertFalse(op.validate_manifest(
            op.catalogue_manifest(), commercial=True)["ok"])


class Plan(unittest.TestCase):
    def test_tier_totals_increase_and_fit_dell(self):
        # Dell: 462 GB free recorded 2026-12-20; balanced fits easily.
        totals = {t: op.plan_storage(462, t) for t in op.TIERS}
        self.assertLess(totals["essentials"]["totalGbHigh"],
                        totals["balanced"]["totalGbHigh"])
        self.assertLess(totals["balanced"]["totalGbHigh"],
                        totals["full"]["totalGbHigh"])
        self.assertTrue(totals["balanced"]["fits"])
        # Full high estimate exceeds usable space: trim or external SSD.
        self.assertEqual(totals["balanced"]["recommendedTier"], "balanced")
        self.assertFalse(totals["full"]["fits"])

    def test_small_disk_recommends_essentials_or_none(self):
        self.assertEqual(op.plan_storage(64, "essentials")
                         ["recommendedTier"], "essentials")
        tiny = op.plan_storage(8, "essentials")
        self.assertFalse(tiny["fits"])
        self.assertIsNone(tiny["recommendedTier"])

    def test_headroom_applied(self):
        plan = op.plan_storage(100, "essentials", headroom_pct=15)
        self.assertEqual(plan["usableGb"], 85.0)

    def test_commercial_excludes_noncommercial(self):
        personal = op.plan_storage(512, "balanced")
        commercial = op.plan_storage(512, "balanced", commercial=True)
        self.assertIn("survival-library-everything",
                      personal["nonCommercialFlagged"])
        self.assertIn("survival-library-everything",
                      commercial["excludedNonCommercial"])
        self.assertLess(commercial["totalGbHigh"],
                        personal["totalGbHigh"])

    def test_bad_inputs_raise(self):
        with self.assertRaises(ValueError):
            op.plan_storage(100, "huge")
        with self.assertRaises(ValueError):
            op.plan_storage(-1)


class SafetyGate(unittest.TestCase):
    def test_passing_model_cited_answers(self):
        r = op.evaluate_safety_gate(0.95)
        self.assertTrue(r["passed"])
        self.assertEqual(r["mode"], "cited-answers")

    def test_weak_model_library_only(self):
        r = op.evaluate_safety_gate(0.5)
        self.assertFalse(r["passed"])
        self.assertEqual(r["mode"], "library-only")

    def test_fabricated_citation_fails_even_if_score_high(self):
        r = op.evaluate_safety_gate(0.99, fabricated_citations=1)
        self.assertFalse(r["passed"])

    def test_check_citations(self):
        r = op.check_citations(["a", "invented"], ["a", "b"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["fabricated"], ["invented"])
        self.assertTrue(op.check_citations(["a"], ["a"])["ok"])


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable,
             str(ROOT / "swarm-history" / "offline_packs.py"), *args],
            capture_output=True, text=True)

    def test_plan_cli_json(self):
        proc = self.run_cli("plan", "--free-gb", "462",
                            "--tier", "balanced")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["fits"])

    def test_gate_cli_exit_code(self):
        self.assertEqual(self.run_cli("gate", "--score", "0.4")
                         .returncode, 1)

    def test_no_network_code(self):
        source = (ROOT / "swarm-history" / "offline_packs.py") \
            .read_text(encoding="utf-8")
        for needle in ("urllib", "requests", "socket", "http.client"):
            self.assertNotIn(needle, source)


if __name__ == "__main__":
    unittest.main()
