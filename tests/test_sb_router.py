"""SB-02 router tests. The 52 reference utterances live in
tests/test_sb_golden.py; these cover the rules around them."""
import unittest

from switchboard.router import ALIASES, LANES, Route, parse


class Names(unittest.TestCase):
    def test_lanes_exactly_as_contract(self):
        self.assertEqual(
            LANES,
            (
                "tokenator", "claude", "paul", "antigravity", "gemini", "pi",
                "qwen", "copilot", "opencode", "codex", "grok",
            ),
        )

    def test_aliases_from_contract(self):
        for spoken, lane in {
            "clawed": "claude",
            "pie": "pi",
            "anti gravity": "antigravity",
            "token eater": "tokenator",
            "devin": "paul",
            "muse": "tokenator",
            "chatgpt": "codex",
            "chat gpt": "codex",
            "chat g p t": "codex",
            "open code": "opencode",
        }.items():
            with self.subTest(spoken=spoken):
                self.assertEqual(ALIASES[spoken], lane)

    def test_every_lane_routes_by_its_own_name(self):
        for lane in LANES:
            with self.subTest(lane=lane):
                route = parse(f"{lane}, do the thing")
                self.assertEqual(route.kind, "dispatch")
                self.assertEqual(route.lanes, (lane,))
                self.assertEqual(route.text, "do the thing")

    def test_spoken_variants_route(self):
        cases = {
            "Chat G P T, compare these": "codex",
            "chatgpt compare these": "codex",
            "Anti-Gravity, check it": "antigravity",
            "Pi Swarm, run it": "pi",
            "Token eater, check it": "tokenator",
            "Open Code, list the open issues": "opencode",
            "Open Code, run the linter": "opencode",
        }
        for say, lane in cases.items():
            with self.subTest(say=say):
                self.assertEqual(parse(say).lanes, (lane,))


class NeverRoutes(unittest.TestCase):
    """Possessives and names later in a sentence never route."""

    def test_possessive_at_start_holds(self):
        for say in ("Paul's pull request is broken", "Claude's answer was wrong",
                    "Devin's session failed"):
            with self.subTest(say=say):
                route = parse(say)
                self.assertEqual(route.kind, "hold")
                self.assertEqual(route.lanes, ())

    def test_name_later_in_sentence_holds(self):
        for say in ("fix the thing Claude wrote", "ask about Paul later",
                    "the report from Gemini is ready", "tell me what Pi did"):
            with self.subTest(say=say):
                self.assertEqual(parse(say).kind, "hold")

    def test_statement_about_a_lane_holds(self):
        for say in ("Paul said it was fine", "Claude is broken",
                    "Gemini was slow yesterday"):
            with self.subTest(say=say):
                self.assertEqual(parse(say).kind, "hold")

    def test_unknown_input_holds_with_text_kept(self):
        route = parse("pick up the milk")
        self.assertEqual(route, Route("hold", text="pick up the milk"))

    def test_empty_and_blank_hold(self):
        for say in ("", "   ", "..."):
            with self.subTest(say=say):
                self.assertEqual(parse(say).kind, "hold")

    def test_bare_name_holds(self):
        # A name with nothing after it is not a task; never guess.
        self.assertEqual(parse("Claude").kind, "hold")
        self.assertEqual(parse("Claude,").kind, "hold")


class LeadingNames(unittest.TestCase):
    def test_comma_and_bare_forms(self):
        self.assertEqual(parse("Claude, review it").text, "review it")
        self.assertEqual(parse("clawed review it").text, "review it")
        self.assertEqual(parse("Hey Claude, look at it").lanes, ("claude",))

    def test_original_wording_and_case_kept(self):
        route = parse("Paul, fix the SSH autostart.")
        self.assertEqual(route.text, "fix the SSH autostart")

    def test_ask_and_tell_forms(self):
        self.assertEqual(parse("Ask Paul to check it").lanes, ("paul",))
        self.assertEqual(parse("Tell Gemini to summarise it").text, "summarise it")
        route = parse("Ask Claude and Paul to review it")
        self.assertEqual(route.lanes, ("claude", "paul"))
        self.assertEqual(route.text, "review it")

    def test_ask_without_to_does_not_route(self):
        self.assertEqual(parse("ask Paul about the build").kind, "hold")

    def test_multi_name_lists(self):
        route = parse("Claude and Paul, both review this")
        self.assertEqual(route.lanes, ("claude", "paul"))
        route = parse("Claude, Paul and Pi, review the plan")
        self.assertEqual(route.lanes, ("claude", "paul", "pi"))
        self.assertEqual(route.text, "review the plan")

    def test_duplicate_name_is_one_lane(self):
        self.assertEqual(parse("Claude and Claude, review it").lanes, ("claude",))

    def test_question_to_a_lane_dispatches(self):
        route = parse("Claude, is this plan too big?")
        self.assertEqual(route.kind, "dispatch")
        self.assertEqual(route.text, "is this plan too big")


class ControlPhrases(unittest.TestCase):
    def test_exact_phrases(self):
        cases = {
            "stop": "stop",
            "Stop.": "stop",
            "be quiet": "stop",
            "switchboard": "switchboard",
            "back to the switchboard": "switchboard",
            "hang up": "hang_up",
            "that's it": "hang_up",
            "next": "next",
            "say that again": "repeat",
            "status": "status",
            "everyone, status": "status",
        }
        for say, kind in cases.items():
            with self.subTest(say=say):
                self.assertEqual(parse(say).kind, kind)

    def test_control_words_inside_a_task_are_not_controls(self):
        # Only exact phrases control; these are work, routed by focus/hold.
        self.assertEqual(parse("stop the tests from failing").kind, "hold")
        route = parse("stop the tests from failing", focus="claude")
        self.assertEqual(route, Route("dispatch", ("claude",),
                                      "stop the tests from failing"))
        self.assertEqual(parse("next week is busy").kind, "hold")
        self.assertEqual(parse("status of the build").kind, "hold")

    def test_cancel_forms(self):
        self.assertEqual(parse("Stop Paul"), Route("cancel", ("paul",)))
        self.assertEqual(parse("cancel Paul and Claude").lanes, ("paul", "claude"))
        self.assertEqual(parse("Cancel task 14"), Route("cancel", ref=14))
        self.assertEqual(parse("cancel task fourteen").ref, 14)
        self.assertEqual(parse("cancel task twenty one").ref, 21)
        self.assertEqual(parse("cancel that"), Route("cancel"))

    def test_approval_forms_execute_nothing(self):
        self.assertEqual(parse("Approve 2"), Route("approval", ref=2))
        self.assertEqual(parse("approve two").ref, 2)
        self.assertEqual(parse("show approval 3").ref, 3)

    def test_status_of_a_lane(self):
        self.assertEqual(parse("Status of Paul"), Route("status", ("paul",)))

    def test_connect_forms(self):
        cases = {
            "Put me through to Claude": "claude",
            "Let me talk to Pi": "pi",
            "Connect me to anti-gravity": "antigravity",
            "Put me through to ChatGPT": "codex",
        }
        for say, lane in cases.items():
            with self.subTest(say=say):
                route = parse(say)
                self.assertEqual(route.kind, "connect")
                self.assertEqual(route.lanes, (lane,))

    def test_connect_with_extra_words_does_not_connect(self):
        self.assertEqual(parse("put me through to Claude about the build").kind,
                         "hold")

    def test_ask_everyone(self):
        route = parse("Ask everyone what we should build next")
        self.assertEqual(route, Route("ask_all", text="what we should build next"))
        route = parse("Everyone, is this plan too big?")
        self.assertEqual(route, Route("ask_all", text="is this plan too big"))


class FocusAndConnected(unittest.TestCase):
    def test_focus_takes_bare_follow_up(self):
        route = parse("and check the tests too", focus="claude")
        self.assertEqual(route, Route("dispatch", ("claude",),
                                      "and check the tests too"))

    def test_leading_name_beats_focus(self):
        route = parse("Paul, take the next one", focus="claude")
        self.assertEqual(route.lanes, ("paul",))

    def test_possessive_falls_back_to_focus(self):
        route = parse("Paul's pull request is broken", focus="claude")
        self.assertEqual(route.kind, "dispatch")
        self.assertEqual(route.lanes, ("claude",))
        self.assertEqual(route.text, "Paul's pull request is broken")

    def test_connected_takes_everything_but_controls(self):
        route = parse("what do you think of that idea", connected="claude")
        self.assertEqual(route, Route("talk", ("claude",),
                                      "what do you think of that idea"))
        # A name mentioned mid-conversation is talk, not a new dispatch.
        route = parse("Paul said it was fine", connected="claude")
        self.assertEqual(route.kind, "talk")
        self.assertEqual(route.lanes, ("claude",))

    def test_controls_escape_a_connection(self):
        cases = {
            "stop": "stop",
            "switchboard": "switchboard",
            "back to the switchboard": "switchboard",
            "hang up": "hang_up",
            "status": "status",
            "cancel task 14": "cancel",
            "next": "next",
        }
        for say, kind in cases.items():
            with self.subTest(say=say):
                self.assertEqual(parse(say, connected="claude").kind, kind)
        route = parse("Put me through to Qwen", connected="claude")
        self.assertEqual(route, Route("connect", ("qwen",)))

    def test_unknown_focus_or_connected_is_ignored(self):
        self.assertEqual(parse("pick up the milk", focus="nobody").kind, "hold")
        self.assertEqual(parse("pick up the milk", connected="nobody").kind, "hold")


class RouteShape(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(Route("hold"), Route("hold", (), "", None))

    def test_lanes_coerced_to_tuple(self):
        self.assertEqual(Route("dispatch", ["claude"]).lanes, ("claude",))

    def test_unknown_kind_refused(self):
        with self.assertRaises(ValueError):
            Route("teleport")


if __name__ == "__main__":
    unittest.main()
