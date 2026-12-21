import ctypes, sys, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import hardware


def detect_with_smi(stdout, which=None):
    """Run detect() against a fake nvidia-smi; return (detected, commands)."""
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(stdout=stdout)

    if which is None:
        which = lambda name, path=None: '/usr/bin/nvidia-smi'
    with mock.patch.object(hardware, 'shutil', SimpleNamespace(which=which)), \
            mock.patch.object(hardware, 'subprocess', SimpleNamespace(run=run)):
        return hardware.detect(), commands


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

    def test_wsl_nvidia_smi_outside_path(self):
        # WSL keeps nvidia-smi in /usr/lib/wsl/lib, often not on PATH.
        lookups = []

        def which(name, path=None):
            lookups.append((name, path))
            if path == '/usr/lib/wsl/lib':
                return '/usr/lib/wsl/lib/nvidia-smi'
            return None

        d, commands = detect_with_smi(
            'NVIDIA GeForce RTX 5070 Ti Laptop GPU, 12227\n', which=which)
        self.assertEqual(lookups, [('nvidia-smi', None),
                                   ('nvidia-smi', '/usr/lib/wsl/lib')])
        self.assertEqual(commands[0][0], '/usr/lib/wsl/lib/nvidia-smi')
        self.assertEqual(d['gpu'], 'NVIDIA GeForce RTX 5070 Ti Laptop GPU')
        self.assertEqual(d['vramGb'], 12.8)
        self.assertEqual(hardware.recommend(d['vramGb'], 64)['tier'],
                         'gaming-12')

    def test_multi_gpu_largest_card_wins_either_order(self):
        small = 'Small GPU, 4096'
        large = 'Large GPU, 12227'
        unusable = ['Broken GPU, [N/A]', 'not a gpu row', '',
                    'Zero GPU, 0', 'Negative GPU, -1024', 'NaN GPU, nan',
                    ', 99999']
        for rows in ([small, *unusable, large],
                     [large, *unusable, small]):
            with self.subTest(first=rows[0]):
                d, _ = detect_with_smi('\n'.join(rows) + '\n')
                self.assertEqual(d['gpu'], 'Large GPU')
                self.assertEqual(d['vramGb'], 12.8)
                self.assertEqual(
                    hardware.recommend(d['vramGb'], 64)['tier'], 'gaming-12')

    def test_windows_ram_via_global_memory_status_ex(self):
        # Windows has no os.sysconf; total physical RAM comes from
        # GlobalMemoryStatusEx (ullTotalPhys, not ullAvailPhys).
        total_phys = 64 * 10 ** 9
        seen = {}

        class MemoryStatus(ctypes.Structure):
            _fields_ = [('dwLength', ctypes.c_uint32),
                        ('dwMemoryLoad', ctypes.c_uint32),
                        ('ullTotalPhys', ctypes.c_uint64),
                        ('ullAvailPhys', ctypes.c_uint64),
                        ('ullTotalPageFile', ctypes.c_uint64),
                        ('ullAvailPageFile', ctypes.c_uint64),
                        ('ullTotalVirtual', ctypes.c_uint64),
                        ('ullAvailVirtual', ctypes.c_uint64),
                        ('ullAvailExtendedVirtual', ctypes.c_uint64)]

        def global_memory_status_ex(status_ptr):
            status = ctypes.cast(
                status_ptr, ctypes.POINTER(MemoryStatus)).contents
            seen['dwLength'] = status.dwLength
            status.ullTotalPhys = total_phys
            status.ullAvailPhys = total_phys // 2
            return 1

        windll = SimpleNamespace(kernel32=SimpleNamespace(
            GlobalMemoryStatusEx=global_memory_status_ex))
        no_sysconf = SimpleNamespace(
            sysconf=mock.Mock(side_effect=AssertionError('sysconf used')))
        with mock.patch.object(hardware, 'sys',
                               SimpleNamespace(platform='win32')), \
                mock.patch.object(hardware, 'os', no_sysconf), \
                mock.patch.object(hardware.ctypes, 'windll', windll,
                                  create=True), \
                mock.patch.object(hardware, 'shutil', SimpleNamespace(
                    which=lambda name, path=None: None)):
            d = hardware.detect()
        self.assertEqual(d['ramGb'], 64.0)
        self.assertEqual(seen['dwLength'], ctypes.sizeof(MemoryStatus))
        self.assertIsNotNone(global_memory_status_ex.argtypes)
        self.assertEqual(global_memory_status_ex.restype, ctypes.c_int)


if __name__ == '__main__':
    unittest.main()
