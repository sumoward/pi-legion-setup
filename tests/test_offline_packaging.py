import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import offline_packaging as pkg
import offline_packs as op

ROOT = Path(__file__).parents[1]
MANIFEST = ROOT / 'swarm-history' / 'offline-essentials-manifest.json'


def demo_manifest(tmp, **over):
    blob = b'offline essentials demo\n'
    (Path(tmp) / 'demo.txt').write_bytes(blob)
    pack = {"id": "demo-pack", "title": "Demo", "kind": "library",
            "sizeGb": 0.001, "sizeBytes": len(blob),
            "filename": "demo.txt", "licence": "MIT",
            "licenceClass": "permissive", "tiers": ["essentials"],
            "sourceUrl": "https://example.org/",
            "downloadUrl": "https://example.org/demo.txt",
            "sha256": hashlib.sha256(blob).hexdigest(),
            "safetyCritical": False, "citationRequired": False}
    pack.update(over)
    return {"schemaVersion": 1, "name": "demo", "version": "1",
            "packs": [pack]}


class RealManifest(unittest.TestCase):
    def setUp(self):
        self.manifest = pkg.load_manifest(MANIFEST)

    def test_real_checksums_and_exact_sizes(self):
        result = pkg.plan(self.manifest)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["totalBytes"], 38755637)
        self.assertLess(result["totalMb"], 50)
        for pack in self.manifest["packs"]:
            self.assertRegex(pack["sha256"], r'^[0-9a-f]{64}$')
            self.assertGreater(pack["sizeBytes"], 0)
            self.assertTrue(pack["downloadUrl"].startswith('https://'))

    def test_no_nc_content_so_commercial_plan_passes(self):
        self.assertFalse(any(
            p["licenceClass"] == "non-commercial"
            for p in self.manifest["packs"]))
        self.assertTrue(pkg.plan(self.manifest, commercial=True)["ok"])

    def test_gpl_service_is_separate_and_laid_out_apart(self):
        kiwix = next(p for p in self.manifest["packs"]
                     if p["id"].startswith('kiwix-tools'))
        self.assertEqual(kiwix["licenceClass"], "copyleft")
        self.assertTrue(kiwix["separateService"])
        self.assertEqual(pkg.layout_dir(kiwix), "services")
        nhs = next(p for p in self.manifest["packs"]
                   if p["id"].startswith('nhs-'))
        self.assertTrue(nhs["safetyCritical"])
        self.assertTrue(nhs["citationRequired"])
        self.assertEqual(pkg.layout_dir(nhs), "content/zim")


class Packaging(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            result = pkg.plan(manifest)
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["dryRun"])
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),
                             ['demo.txt'])

    def test_build_from_cache_verifies_and_lays_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            out = Path(tmp) / 'usb'
            result = pkg.build(manifest, out, cache_dir=tmp)
            self.assertTrue(result["built"], result)
            self.assertTrue(
                (out / 'content/library/demo.txt').is_file())
            self.assertIn('demo.txt',
                          (out / 'SHA256SUMS').read_text())
            self.assertIn('MIT', (out / 'ATTRIBUTION.txt').read_text())

    def test_checksum_mismatch_blocks_build_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            (Path(tmp) / 'demo.txt').write_bytes(b'x' * 25)
            out = Path(tmp) / 'usb'
            result = pkg.build(manifest, out, cache_dir=tmp)
            self.assertFalse(result["built"])
            self.assertIn('mismatch', result["errors"][0])
            self.assertFalse(out.exists())
            self.assertEqual(
                [p.name for p in Path(tmp).iterdir()
                 if 'staging' in p.name], [])

    def test_download_cap_and_nc_commercial_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            big = demo_manifest(tmp, sizeBytes=200_000_000)
            result = pkg.plan(big, max_download_mb=100)
            self.assertFalse(result["ok"])
            self.assertIn('exceeds download cap',
                          ' '.join(result["errors"]))
            nc = demo_manifest(tmp, licence='CC BY-NC-SA',
                               licenceClass='non-commercial')
            self.assertTrue(pkg.plan(nc)["ok"])
            self.assertFalse(pkg.plan(nc, commercial=True)["ok"])

    def test_fetch_uses_injected_fetcher_and_verifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            seen = []

            def fake_fetch(url, dest, max_bytes=None):
                seen.append(url)
                Path(dest).write_bytes(b'offline essentials demo\n')

            out = Path(tmp) / 'usb'
            result = pkg.build(manifest, out, fetch=True,
                               fetcher=fake_fetch)
            self.assertTrue(result["built"], result)
            self.assertEqual(seen, ['https://example.org/demo.txt'])

    def test_validator_rejects_bad_size_bytes_and_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = demo_manifest(tmp, sizeBytes=-1,
                                filename='../escape.txt')
            result = op.validate_manifest(bad)
            self.assertFalse(result["ok"])
            joined = ' '.join(result["errors"])
            self.assertIn('sizeBytes', joined)
            self.assertIn('filename', joined)

    def test_existing_output_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            out = Path(tmp) / 'usb'
            out.mkdir()
            (out / 'notes.txt').write_text('keep me')
            result = pkg.build(manifest, out, cache_dir=tmp)
            self.assertFalse(result["built"])
            self.assertEqual((out / 'notes.txt').read_text(), 'keep me')

    def test_duplicate_layout_paths_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            twin = dict(manifest["packs"][0], id='twin-pack')
            manifest["packs"].append(twin)
            result = pkg.plan(manifest)
            self.assertFalse(result["ok"])
            self.assertIn('duplicate layout path',
                          ' '.join(result["errors"]))

    def test_cache_build_not_blocked_by_download_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            out = Path(tmp) / 'usb'
            result = pkg.build(manifest, out, cache_dir=tmp,
                               max_download_mb=0.000001)
            self.assertTrue(result["built"], result)

    def test_oversized_fetch_aborts_at_manifest_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)

            def greedy_fetch(url, dest, max_bytes=None):
                self.assertEqual(max_bytes,
                                 manifest["packs"][0]["sizeBytes"])
                raise ValueError('download exceeded manifest size')

            result = pkg.build(manifest, Path(tmp) / 'usb',
                               fetch=True, fetcher=greedy_fetch)
            self.assertFalse(result["built"])
            self.assertIn('exceeded', result["errors"][0])

    @unittest.skipUnless(os.name == 'posix',
                         'Unix mode bits / umask only')
    def test_published_package_honours_umask_not_owner_only(self):
        # Regression: mkdtemp staging is 0700; renaming it into
        # place published an owner-only package a recipient with a
        # different user ID could not traverse. The published root
        # must carry ordinary mkdir permissions (0777 & ~umask).
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            out = Path(tmp) / 'usb'
            old_umask = os.umask(0o002)
            try:
                result = pkg.build(manifest, out, cache_dir=tmp)
            finally:
                os.umask(old_umask)
            self.assertTrue(result["built"], result)
            self.assertEqual(
                stat.S_IMODE(out.stat().st_mode), 0o775)
            self.assertEqual(
                [p.name for p in Path(tmp).iterdir()
                 if 'staging' in p.name], [])

    def test_cancelled_build_cleans_staging_and_retry_succeeds(self):
        # Regression: KeyboardInterrupt is not an Exception, so it
        # bypassed cleanup and a retry left the partial staging
        # directory (with its partial file) behind forever.
        with tempfile.TemporaryDirectory() as tmp:
            manifest = demo_manifest(tmp)
            out = Path(tmp) / 'usb'

            def interrupted_fetch(url, dest, max_bytes=None):
                Path(dest).write_bytes(b'partial')
                raise KeyboardInterrupt

            with self.assertRaises(KeyboardInterrupt):
                pkg.build(manifest, out, fetch=True,
                          fetcher=interrupted_fetch)
            self.assertFalse(out.exists())
            self.assertEqual(
                [p.name for p in Path(tmp).iterdir()
                 if 'staging' in p.name], [])
            result = pkg.build(manifest, out, cache_dir=tmp)
            self.assertTrue(result["built"], result)
            self.assertTrue(
                (out / 'content/library/demo.txt').is_file())
            self.assertEqual(
                [p.name for p in Path(tmp).iterdir()
                 if 'staging' in p.name], [])

    def test_cli_plan_is_dry_run_json(self):
        proc = subprocess.run(
            [sys.executable,
             str(ROOT / 'swarm-history' / 'offline_packaging.py'),
             'plan', '--dry-run'],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertTrue(result["dryRun"])
        self.assertEqual(result["totalBytes"], 38755637)


if __name__ == '__main__':
    unittest.main()
