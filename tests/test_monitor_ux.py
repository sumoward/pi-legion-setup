import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import status


def build(queue_files=(), job_files=(), **kwargs):
    tmp = tempfile.TemporaryDirectory()
    d = Path(tmp.name)
    q, s = d / 'queue', d / 'swarm'
    q.mkdir(); s.mkdir()
    for state in status.QUEUE_STATES:
        (q / state).mkdir()
    for rel, data in queue_files:
        p = q / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data if isinstance(data, str) else json.dumps(data))
    for name, data in job_files:
        (s / name).write_text(json.dumps(data))
    try:
        return status.build_status(queue_root=q, swarm_dir=s, **kwargs)
    finally:
        tmp.cleanup()


class T(unittest.TestCase):
    def test_queued_items_carry_pre_dispatch_expectations(self):
        out = build(queue_files=[
            ('queued/j1.json', {'id': 'j1', 'title': 'T',
                                'expectedCostUsd': 0.5, 'expectedMinutes': 20}),
            ('queued/j2.json', {'id': 'j2', 'title': 'T2'}),
        ])
        items = {i['id']: i for i in out['queue']['queued']}
        self.assertEqual(items['j1']['expectedCostUsd'], 0.5)
        self.assertEqual(items['j1']['expectedMinutes'], 20)
        # Missing expectations are unknown (None), never guessed.
        self.assertIsNone(items['j2']['expectedCostUsd'])
        self.assertIsNone(items['j2']['expectedMinutes'])

    def test_blocked_without_recorded_reason_is_plain_unknown(self):
        out = build(job_files=[('job1.json',
                                {'id': 'j1', 'status': 'blocked',
                                 'purpose': 'stuck job'})])
        reasons = {b['id']: b['reason'] for b in out['blocked']}
        self.assertEqual(reasons['j1'], 'blocked: no recorded reason (unknown)')

    def test_summary_numbers_are_stamped_and_verified_flag(self):
        clean = build()
        self.assertEqual(clean['summary']['asOf'], clean['generatedAt'])
        self.assertTrue(clean['summary']['verified'])
        dirty = build(queue_files=[('rejected/junk.json', '["not", "an", "object"]')])
        self.assertFalse(dirty['summary']['verified'])
        self.assertEqual(dirty['state'], 'unknown')


if __name__ == '__main__':
    unittest.main()