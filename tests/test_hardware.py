import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import hardware


class T(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(hardware.recommend(24, 64)['tier'], 'workstation-24')
        self.assertEqual(hardware.recommend(12, 64)['tier'], 'gaming-12')
        self.assertEqual(hardware.recommend(8, 32)['tier'], 'gaming-8')
        self.assertEqual(hardware.recommend(4, 16)['tier'], 'gaming-4')
        cpu = hardware.recommend(0, 16)
        self.assertEqual(cpu['tier'], 'cpu-only')
        self.assertIn('remote', cpu['model'])

    def test_ram_degrades_context_and_workers(self):
        roomy = hardware.recommend(12, 64)
        tight = hardware.recommend(12, 8)
        self.assertLess(tight['contextTokens'], roomy['contextTokens'])
        self.assertEqual(tight['parallelWorkers'], 1)

    def test_free_local_identity(self):
        for vram in (0, 4, 6, 8, 12, 16, 24):
            r = hardware.recommend(vram, 32)
            self.assertEqual(r['classification'], 'local')
            self.assertEqual(r['costClass'], '$0')
            self.assertTrue(r['estimate'])

    def test_detect_never_raises(self):
        d = hardware.detect()
        self.assertIn('ramGb', d)
        self.assertIn('vramGb', d)


if __name__ == '__main__':
    unittest.main()
