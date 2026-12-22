import io, contextlib, json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import doctor, exact_cache


class T(unittest.TestCase):
    def test_exact_hit_miss_and_rate(self):
        with tempfile.TemporaryDirectory() as d:
            c = exact_cache.ExactCache(d)
            self.assertIsNone(c.get('doctor', 'k1'))
            c.put('doctor', 'k1', {'ok': True})
            self.assertEqual(c.get('doctor', 'k1'), {'ok': True})
            # Near-miss keys and other kinds are misses: exact only.
            self.assertIsNone(c.get('doctor', 'k2'))
            self.assertIsNone(c.get('repo', 'k1'))
            s = c.stats()
            self.assertEqual((s['hits'], s['misses']), (1, 3))
            self.assertAlmostEqual(s['hitRate'], 0.25, places=2)

    def test_cached_computes_once(self):
        calls = []

        def compute():
            calls.append(1)
            return {'v': 1}

        with tempfile.TemporaryDirectory() as d:
            c = exact_cache.ExactCache(d)
            v1, hit1 = exact_cache.cached(c, 'kind', 'key', compute)
            v2, hit2 = exact_cache.cached(c, 'kind', 'key', compute)
            self.assertEqual((v1, hit1), ({'v': 1}, False))
            self.assertEqual((v2, hit2), ({'v': 1}, True))
            self.assertEqual(len(calls), 1)

    def test_git_commit_unavailable_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(exact_cache.git_commit(d), '')

    def test_doctor_main_cache_roundtrip_and_hit_rate(self):
        with tempfile.TemporaryDirectory() as d:
            argv = ['--json', '--no-probe', '--cache-dir', str(Path(d) / 'cache')]
            kwargs = dict(repo_root=d, pi_models_path=str(Path(d) / 'none.json'))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                doctor.main(argv, **kwargs)
            out1 = json.loads(buf.getvalue())
            self.assertFalse(out1['cache']['hit'])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                doctor.main(argv, **kwargs)
            out2 = json.loads(buf.getvalue())
            self.assertTrue(out2['cache']['hit'])
            self.assertEqual(out1['checks'], out2['checks'])
            self.assertEqual(out2['cache']['hits'], 1)


if __name__ == '__main__':
    unittest.main()