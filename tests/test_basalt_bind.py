"""Dell -> Legion Basalt transport rules (docs/DELL-LEGION-BASALT.md).

The invariant under test: Basalt :8080 is never exposed
unauthenticated — no wildcard/LAN/public bind, no tailnet bind
without auth, no funnel, no literal secrets in a plan.
"""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "basalt_bind", ROOT / "swarm-history" / "basalt_bind.py")
bb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bb)

# A host inside the tailnet CGNAT range, derived at runtime so no
# tailnet IP literal appears in the repo (CI leak scan).
TAILNET_HOST = str(next(bb.TAILNET_V4.hosts()))


class ClassifyTests(unittest.TestCase):
    def test_scopes(self):
        self.assertEqual(bb.classify_host("127.0.0.1"), "loopback")
        self.assertEqual(bb.classify_host("localhost"), "loopback")
        self.assertEqual(bb.classify_host(TAILNET_HOST), "tailnet")
        self.assertEqual(bb.classify_host("gaming-1.tail1234.ts.net"), "tailnet")
        self.assertEqual(bb.classify_host("192.168.1.20"), "private")
        self.assertEqual(bb.classify_host("8.8.8.8"), "public")
        self.assertEqual(bb.classify_host("0.0.0.0"), "wildcard")
        self.assertEqual(bb.classify_host("::"), "wildcard")


class RefusalTests(unittest.TestCase):
    def assertRefused(self, plan):
        with self.assertRaises(ValueError):
            bb.validate_plan(plan)

    def test_direct_bind_refusals(self):
        self.assertRefused({"mode": "direct-bind", "bind_host": "0.0.0.0",
                            "auth_configured": True})
        self.assertRefused({"mode": "direct-bind", "bind_host": "192.168.1.20",
                            "auth_configured": True})
        self.assertRefused({"mode": "direct-bind", "bind_host": TAILNET_HOST,
                            "auth_configured": False})

    def test_funnel_always_refused(self):
        self.assertRefused({"mode": "tailscale-serve", "https": True,
                            "acl_restricted": True, "funnel": True})

    def test_serve_needs_https_and_acl(self):
        self.assertRefused({"mode": "tailscale-serve", "https": False,
                            "acl_restricted": True})
        self.assertRefused({"mode": "tailscale-serve", "https": True,
                            "acl_restricted": False})

    def test_auth_proxy_rules(self):
        self.assertRefused({"mode": "auth-proxy", "bind_host": "0.0.0.0",
                            "auth": "bearer", "token_env": "BASALT_TOKEN"})
        self.assertRefused({"mode": "auth-proxy", "bind_host": TAILNET_HOST,
                            "auth": "none", "token_env": "BASALT_TOKEN"})
        self.assertRefused({"mode": "auth-proxy", "bind_host": TAILNET_HOST,
                            "auth": "bearer"})  # no token_env

    def test_ssh_tunnel_rules(self):
        base = {"mode": "ssh-tunnel", "ssh_user": "sumow",
                "ssh_host": "gaming-1", "key_auth": True}
        self.assertRefused({**base, "local_host": "0.0.0.0"})
        self.assertRefused({**base, "remote_host": TAILNET_HOST})
        self.assertRefused({**base, "key_auth": False})

    def test_literal_secret_refused(self):
        self.assertRefused({"mode": "auth-proxy", "bind_host": TAILNET_HOST,
                            "auth": "bearer", "token_env": "BASALT_TOKEN",
                            "token": "hunter2"})


class ApprovedPlanTests(unittest.TestCase):
    def test_recommended_plan_is_ssh_tunnel_loopback_both_ends(self):
        plan = bb.recommended_plan()
        self.assertEqual(plan["mode"], "ssh-tunnel")
        cmd = plan["command"]
        self.assertIn("127.0.0.1:18080:127.0.0.1:8080", cmd)
        self.assertIn("BatchMode=yes", cmd)
        self.assertIn("ExitOnForwardFailure=yes", cmd)
        self.assertEqual(plan["piProvider"]["baseUrl"],
                         "http://127.0.0.1:18080/v1")

    def test_acceptable_alternatives_validate(self):
        self.assertTrue(bb.validate_plan(
            {"mode": "tailscale-serve", "https": True,
             "acl_restricted": True})["ok"])
        self.assertTrue(bb.validate_plan(
            {"mode": "auth-proxy", "bind_host": TAILNET_HOST,
             "auth": "bearer", "token_env": "BASALT_TOKEN"})["ok"])
        self.assertTrue(bb.validate_plan(
            {"mode": "direct-bind", "bind_host": "127.0.0.1",
             "auth_configured": False})["ok"])


if __name__ == "__main__":
    unittest.main()
