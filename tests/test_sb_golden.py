"""Reference utterances for the switchboard router. Written before the router; do not edit in a build job."""
import json
import re
import unittest
from pathlib import Path

try:
    from switchboard.router import parse
except ImportError:
    parse = None

CASES = json.loads((Path(__file__).parent / "fixtures" / "switchboard_utterances.json").read_text(encoding="utf-8"))


def plain(text):
    return re.sub(r"\s+", " ", re.sub(r"[.,?!]", "", text or "")).strip().lower()


@unittest.skipIf(parse is None, "switchboard.router is not built yet")
class GoldenRouting(unittest.TestCase):
    def test_reference_utterances(self):
        for case in CASES:
            with self.subTest(say=case["say"], focus=case.get("focus"), connected=case.get("connected")):
                route = parse(case["say"], focus=case.get("focus"), connected=case.get("connected"))
                self.assertEqual(route.kind, case["kind"])
                self.assertEqual(tuple(route.lanes), tuple(case.get("lanes", ())))
                self.assertEqual(route.ref, case.get("ref"))
                if "text" in case:
                    self.assertEqual(plain(route.text), plain(case["text"]))


if __name__ == "__main__":
    unittest.main()
