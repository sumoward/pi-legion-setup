#!/usr/bin/env python3
"""Tests for swarm-history/sandbox_policy.py (fake paths/hosts only)."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "swarm-history"))
import sandbox_policy as sp  # noqa: E402


class DenyReadTests(unittest.TestCase):
    def test_secrets_paths_denied_anywhere(self):
        for path in ("/home/fake/.ssh/id_ed25519", "/work/repo/.env",
                     "/work/repo/.env.local", "/work/repo/server.pem",
                     "/work/repo/private.key", "/home/fake/.aws/credentials",
                     "/home/fake/.gnupg/pubring.kbx", "/work/credentials.json",
                     "/work/my_secret.txt", "/home/fake/.netrc",
                     "/work/ID_RSA", "/work/.ENV"):
            denied, _ = sp.is_denied_read(path)
            self.assertTrue(denied, path)

    def test_ordinary_and_template_files_allowed(self):
        for path in ("/work/repo/README.md", "/work/repo/.env.example",
                     "/work/repo/src/keyboard.py", "/work/repo/env.py"):
            denied, _ = sp.is_denied_read(path)
            self.assertFalse(denied, path)

    def test_traversal_into_secrets_dir_denied(self):
        denied, _ = sp.is_denied_read("/work/repo/../../home/fake/.ssh/config")
        self.assertTrue(denied)

    def test_extra_globs(self):
        denied, _ = sp.is_denied_read("/work/repo/internal-notes.md",
                                      extra_globs=("internal-*",))
        self.assertTrue(denied)

    def test_check_read_confines_to_roots(self):
        inside = sp.check_read("/work/repo/src/app.py",
                               allowed_roots=["/work/repo"])
        outside = sp.check_read("/etc/hostname", allowed_roots=["/work/repo"])
        secret_inside = sp.check_read("/work/repo/.env",
                                      allowed_roots=["/work/repo"])
        self.assertTrue(inside.allowed)
        self.assertFalse(outside.allowed)
        self.assertTrue(outside.requires_approval)
        # Secrets denial beats workspace containment and is not approvable.
        self.assertFalse(secret_inside.allowed)
        self.assertFalse(secret_inside.requires_approval)

    def test_bwrap_masks(self):
        args = sp.bwrap_mask_args(
            ["/home/fake/.ssh", "/home/fake/.env"],
            is_dir=lambda p: str(p).endswith(".ssh"))
        self.assertEqual(args, ["--tmpfs", "/home/fake/.ssh",
                                "--ro-bind", "/dev/null", "/home/fake/.env"])
        self.assertEqual(sp.bwrap_mask_args(["/no/such/path/fake"]), [])


class EgressTests(unittest.TestCase):
    def test_default_deny(self):
        self.assertFalse(sp.check_egress("https://example.com/").allowed)

    def test_exact_host_and_scheme_and_port(self):
        allow = ["api.example.com"]
        self.assertTrue(sp.check_egress("https://api.example.com/v1", allow).allowed)
        self.assertFalse(sp.check_egress("http://api.example.com/v1", allow).allowed)
        self.assertFalse(sp.check_egress("https://api.example.com:8443/", allow).allowed)
        self.assertFalse(sp.check_egress("https://evilapi.example.com/", allow).allowed)
        self.assertFalse(sp.check_egress("https://api.example.com.evil.test/", allow).allowed)

    def test_wildcard_matches_subdomains_only(self):
        allow = ["*.example.com"]
        self.assertTrue(sp.check_egress("https://a.example.com/", allow).allowed)
        self.assertFalse(sp.check_egress("https://example.com/", allow).allowed)
        self.assertFalse(sp.check_egress("https://notexample.com/", allow).allowed)

    def test_loopback_only_when_explicit_with_port(self):
        allow = [{"host": "127.0.0.1", "schemes": ["http"], "ports": [8080]}]
        self.assertTrue(sp.check_egress("http://127.0.0.1:8080/v1", allow).allowed)
        self.assertFalse(sp.check_egress("http://127.0.0.1:9999/", allow).allowed)

    def test_ipv6_loopback_allowlist(self):
        for host in ("::1", "[::1]", "0:0:0:0:0:0:0:1"):
            allow = [{"host": host, "schemes": ["http"], "ports": [8080]}]
            self.assertTrue(sp.check_egress("http://[::1]:8080/v1", allow).allowed, host)
            self.assertFalse(sp.check_egress("http://[::1]:9999/", allow).allowed, host)
        with self.assertRaises(ValueError):
            sp.EgressRule.parse({"host": "::g"})

    def test_credentials_and_bad_urls_denied(self):
        allow = ["example.com"]
        self.assertFalse(sp.check_egress("https://user:pass@example.com/", allow).allowed)
        self.assertFalse(sp.check_egress("ftp://example.com/", allow).allowed)
        self.assertFalse(sp.check_egress("example.com", allow).allowed)
        # Explicit port 0 is not the default port.
        zero = sp.check_egress("https://example.com:0/", allow)
        self.assertFalse(zero.allowed)
        self.assertFalse(zero.requires_approval)  # invalid, not approvable

    def test_invalid_rules_rejected(self):
        for raw in ("*example.com", "exam ple.com/x", "", {"host": "a.com", "ports": [0]},
                    {"host": "a.com", "ports": "8443"},
                    {"host": "a.com", "schemes": "https"},
                    {"host": "a.com", "ports": [True]}):
            with self.assertRaises(ValueError, msg=repr(raw)):
                sp.EgressRule.parse(raw)


class AutonomyTests(unittest.TestCase):
    def test_supervised_is_default_and_gates_consequential_acts(self):
        policy = sp.default_policy("/work/repo")
        self.assertEqual(policy.autonomy, sp.AutonomyLevel.SUPERVISED)
        self.assertTrue(policy.decide("write_workspace").allowed)
        for action in ("push_branch", "open_pr", "merge_pr", "publish",
                       "delete", "network_egress"):
            d = policy.decide(action, checks_green=True)
            self.assertFalse(d.allowed, action)
            self.assertTrue(d.requires_approval, action)
        self.assertTrue(policy.decide("push_branch", approved=True).allowed)

    def test_assisted_and_autonomous_relax_approval_only(self):
        self.assertTrue(sp.decide("push_branch", "assisted").allowed)
        self.assertFalse(sp.decide("merge_pr", "assisted",
                                   checks_green=True).allowed)
        self.assertTrue(sp.decide("merge_pr", "autonomous",
                                  checks_green=True).allowed)
        # Merge still needs evidence; publish/delete always need a human.
        self.assertFalse(sp.decide("merge_pr", "autonomous").allowed)
        for action in ("publish", "delete", "write_outside_workspace"):
            self.assertFalse(sp.decide(action, "autonomous").allowed, action)

    def test_hard_denials_at_every_level_even_if_approved(self):
        for level in ("supervised", "assisted", "autonomous"):
            for action in ("payment", "read_secrets", "use_credentials",
                           "change_policy"):
                d = sp.decide(action, level, approved=True, checks_green=True)
                self.assertFalse(d.allowed, (level, action))
                self.assertFalse(d.requires_approval, (level, action))

    def test_unknown_action_and_level(self):
        self.assertFalse(sp.decide("launch_missiles", "autonomous").allowed)
        with self.assertRaises(ValueError):
            sp.decide("read_workspace", "yolo")


class PolicyAndHelpersTests(unittest.TestCase):
    def test_policy_round_trip_and_validation(self):
        policy = sp.SandboxPolicy.from_dict({
            "autonomy": "assisted",
            "egressAllowlist": [{"host": "127.0.0.1", "schemes": ["http"],
                                 "ports": [8080]}],
            "allowedReadRoots": ["/work/repo"],
            "extraDenyGlobs": ["internal-*"],
        })
        again = sp.SandboxPolicy.from_dict(json.loads(json.dumps(policy.to_dict())))
        self.assertEqual(policy.to_dict(), again.to_dict())
        self.assertTrue(policy.check_egress("http://127.0.0.1:8080/").allowed)
        with self.assertRaises(ValueError):
            sp.SandboxPolicy.from_dict({"autonomy": "supervised", "surprise": 1})
        with self.assertRaises(ValueError):
            sp.SandboxPolicy.from_dict({"schemaVersion": 99})

    def test_scrub_env(self):
        env = {"PATH": "/usr/bin", "HOME": "/home/fake",
               "FAKE_API_KEY": "x", "SOME_TOKEN": "y", "EDITOR": "vi"}
        self.assertEqual(sp.scrub_env(env),
                         {"PATH": "/usr/bin", "HOME": "/home/fake"})
        # Secret-named vars stay dropped even if explicitly kept.
        self.assertNotIn("FAKE_API_KEY",
                         sp.scrub_env(env, keep={"PATH", "FAKE_API_KEY"}))

    def test_secret_scan_is_redacted(self):
        text = "ok line\nkey = 'fakefakefake123'\n"
        findings = sp.scan_text_for_secrets(text)
        self.assertEqual(findings, [{"kind": "assigned-secret", "line": 2}])
        self.assertNotIn("fakefakefake123", json.dumps(findings))
        self.assertEqual(sp.scan_text_for_secrets("nothing here\n"), [])

    def test_cli_exit_codes(self):
        self.assertEqual(sp.main(["check-read", "/home/fake/.ssh/id_rsa"]), 2)
        self.assertEqual(sp.main(["check-read", "/work/repo/README.md"]), 0)
        self.assertEqual(sp.main(["check-egress", "https://example.com"]), 2)
        self.assertEqual(sp.main(["decide", "merge_pr"]), 2)
        self.assertEqual(sp.main(["decide", "bogus", "--autonomy", "yolo"]), 1)
        # Usage errors exit 1, never 2 (reserved for policy denial).
        for argv in (["check-egress"], ["--bogus"], ["check-read", "--bogus"]):
            with self.assertRaises(SystemExit) as ctx:
                sp.main(argv)
            self.assertEqual(ctx.exception.code, 1, argv)
        with self.assertRaises(SystemExit) as ctx:
            sp.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
