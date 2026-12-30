import os, sys, tempfile, unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import retrieval

NOW = datetime.now(timezone.utc)


def _age(path, seconds):
    ts = NOW.timestamp() - seconds
    os.utime(path, (ts, ts))


class T(unittest.TestCase):
    def test_freshness_fresh_stale_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            fresh = Path(d) / 'a.txt'; fresh.write_text('x')
            old = Path(d) / 'c.txt'; old.write_text('x')
            _age(old, 10 * 3600)
            self.assertEqual(retrieval.freshness(fresh, now=NOW)['stamp'], 'fresh')
            self.assertEqual(retrieval.freshness(old, now=NOW)['stamp'], 'stale')
            self.assertEqual(
                retrieval.freshness(Path(d) / 'missing', now=NOW),
                {'stamp': 'unknown', 'ageSeconds': None, 'mtime': ''})

    def test_search_citations_and_stale_beats_wrong(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'code.py').write_text('x = 1\nneedle here\n')
            ledger = root / 'cost-ledger.jsonl'
            ledger.write_text('{"note": "needle old"}\n')
            _age(ledger, 10 * 3600)
            out = retrieval.search('NEEDLE', [d], now=NOW)
            self.assertEqual(out['hitCount'], 2)
            hit = next(h for h in out['hits'] if h['source'] == 'repo')
            self.assertEqual(hit['line'], 2)
            self.assertEqual(hit['text'], 'needle here')
            self.assertEqual(hit['path'], str(root / 'code.py'))
            self.assertEqual(hit['freshness']['stamp'], 'fresh')
            # One stale citation labels the whole result set stale.
            self.assertTrue(out['stale'])
            self.assertEqual(out['freshness'], 'stale')

    def test_no_matches_invents_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'a.txt').write_text('nothing relevant')
            out = retrieval.search('zzz-no-such-token', [d])
            self.assertEqual(out['hits'], [])
            self.assertEqual(out['hitCount'], 0)
            self.assertEqual(out['freshness'], 'unknown')
            self.assertFalse(out['stale'])

    def test_hidden_files_are_skipped_and_secrets_redacted(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / '.git').mkdir()
            (root / '.git' / 'config').write_text('needle\n')
            (root / '.env').write_text('needle=1\n')
            for name in ('id_rsa', 'credentials.json'):
                (root / name).write_text('needle\n')
            (root / 'link.txt').symlink_to(root / '.env')
            (root / 'job.log').write_text('needle password is hunter2\n')
            hits = retrieval.search('needle', [d, root / '.env', root / 'link.txt'])['hits']
            self.assertEqual([Path(h['path']).name for h in hits], ['job.log'])
            self.assertNotIn('hunter2', hits[0]['text'])

    def test_hidden_or_linked_roots_and_secret_guesses_find_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / '.notes').write_text('needle\n')
            real = root / 'real'; real.mkdir()
            (real / 'app.log').write_text('needle token=ghp_' + '1234567890abcdef1234567890abcdef1234\n')
            (root / 'link').symlink_to(real)
            for bad in ('.notes', 'link'):
                self.assertEqual(retrieval.search('needle', [root / bad])['hitCount'], 0, bad)
            self.assertEqual(retrieval.search('ghp_1234567890', [real])['hitCount'], 0)
            self.assertEqual(retrieval.search('needle', [real])['hitCount'], 1)

    def test_source_labels(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            names = {'cost-ledger.jsonl': 'ledger', 'build-ledger.jsonl': 'ledger',
                     'job.log': 'log', 'pr-42.md': 'pr', 'diary.md': 'diary',
                     'code.py': 'repo', 'prompt.md': 'repo'}
            for name, kind in names.items():
                (root / name).write_text('needle\n')
                self.assertEqual(retrieval._source_kind(root / name), kind, name)
            out = retrieval.search('needle', [d])
            self.assertEqual({h['source'] for h in out['hits']}, set(names.values()))


if __name__ == '__main__':
    unittest.main()
