import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location(
    "pi_herdr_swarm", pathlib.Path(__file__).parent.parent / "wsl" / "pi_herdr_swarm.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class HerdrSwarmRolesTest(unittest.TestCase):
    def test_default_layout_is_lead_plus_3_workers_plus_shell(self):
        assert mod.roles(3) == ["lead", "worker1", "worker2", "worker3", "shell"]

    def test_worker_count_configurable(self):
        assert mod.roles(2) == ["lead", "worker1", "worker2", "shell"]

    def test_worker_count_capped_by_basalt_slots(self):
        for bad in (0, 4):
            try:
                mod.roles(bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"roles({bad}) should raise")
