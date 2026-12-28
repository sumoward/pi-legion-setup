"""Every page that shows swarm output must hide the same secrets."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "swarm-history"), str(ROOT)]
import history  # noqa: E402
import live  # noqa: E402
import status  # noqa: E402

F = "x1Y2" * 9
SAMPLES = {
    "github": "gh" + "p_" + F, "github fine-grained": "github" + "_pat_11AAAA_" + F, "sk": "s" + "k-ant-api03-" + F,
    "hugging face": "h" + "f_" + F, "groq": "gs" + "k_" + F, "google": "AI" + "za" + F[:35],
    "aws": "AK" + "IA" + "ABCD1234EFGH5678", "slack": "xox" + "b-1234567890-" + F,
    "jwt": f"eyJhbGciOi.eyJzdWIiOi.{F}", "tailscale": "tskey" + "-auth-kAbc-" + F, "env": f"MISTRAL_API_KEY={F}",
    "authorization token": f"Authorization: token {F}", "bearer": f"Authorization: Bearer {F}",
    "cookie": f"Set-Cookie: session={F}", "url": f"https://user:{F}@host/path",
}


class RedactionTest(unittest.TestCase):
    def test_every_surface_hides_every_known_secret_shape(self):
        for name, text in SAMPLES.items():
            secret = "ABCD1234EFGH5678" if name == "aws" else F[:35]
            for surface, show in (("history", history.redact), ("live", live._clean), ("status", status._text)):
                with self.subTest(name=name, surface=surface):
                    shown = show(f"before {text}")
                    self.assertNotIn(secret, shown)
                    self.assertIn("before", shown)

    def test_ordinary_text_is_left_alone(self):
        for text in ("task-1 finished in 12 s", "tests/test_skills.py passed", "sha eb1c3035a885c6afdcd53c770a67a2587ee96773",
                     '{"tokens":42,"model":"qwen4"}'):
            self.assertEqual(history.redact(text), text)

    def test_dashboard_reads_only_recent_log_tails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for number in range(history.MAX_LOGS + 5):
                path = root / f"sup-{number:03}.log"
                path.write_text(f"line {number}\n")
                os.utime(path, (1_000_000 + number, 1_000_000 + number))
            big = root / "sup-big.log"
            big.write_text("early\n" + "padding\n" * history.MAX_LOG_BYTES + "latest\n")
            shown = history.load_headless_logs(root)
            self.assertEqual(len(shown), history.MAX_LOGS)
            names = {Path(session["file"]).name for session in shown}
            self.assertIn("sup-big.log", names)
            self.assertNotIn("sup-000.log", names)
            text = json.dumps([session for session in shown if session["file"].endswith("big.log")])
            self.assertIn("latest", text)
            self.assertNotIn("early", text)


if __name__ == "__main__":
    unittest.main()
