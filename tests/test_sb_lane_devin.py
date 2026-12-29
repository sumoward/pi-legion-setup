"""SB-17: the Paul lane against a loopback fake of the Devin v3 API.

Every test points ``base_url`` at a ``ThreadingHTTPServer`` bound to
127.0.0.1, so no test ever leaves the machine (contract rule 2).  The
fake records every request, and each test installs the ``behavior``
answers it needs.  Nothing here reads a real key: the only key value
used is an obvious test placeholder.
"""

import dataclasses
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from switchboard.lanes.base import LaneError
from switchboard.lanes.devin import (
    DevinLane, cost_entry, session_tag_for)

_KEY = "sb17-test-key-not-a-real-secret"
_ORG = "org-test"


class _Delay:
    """Marker: the handler stalls past the client timeout."""


DELAY = _Delay()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass

    def _handle(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        server = self.server
        # Behaviors speak paths below the documented organisation root.
        root = f"/v3/organizations/{_ORG}"
        path = self.path
        if not path.startswith(root):
            self.send_error(404)
            return
        path = path[len(root):]
        server.keys.append(self.headers.get("Authorization"))
        server.requests.append((method, path))
        result = server.behavior(method, path,
                                 json.loads(raw) if raw else None)
        if result is DELAY:
            threading.Event().wait(0.5)  # outlasts the client timeout
            return
        status, payload, headers = result
        data = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class DevinFixture(unittest.TestCase):
    behavior = None  # replaced per test; default answers "no sessions"

    def setUp(self):
        self.requests: list = []
        self.keys: list = []
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        outer = self

        class Server(ThreadingHTTPServer):
            def __init__(self, addr, handler):
                super().__init__(addr, handler)
                self.requests = outer.requests
                self.keys = outer.keys

            @property
            def behavior(self):
                return outer.behavior

            @behavior.setter
            def behavior(self, value):
                pass  # the property above reads the test's attribute

        self.server = Server(("127.0.0.1", 0), _Handler)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}/v3"
        self.clock = FakeClock()
        self.sleeps: list = []

    def behavior_default(self, method, path, payload):
        if method == "GET" and path.startswith("/sessions"):
            return 200, {"items": []}, None
        return 201, {"session_id": "sess-default"}, None

    def lane(self, **kwargs):
        kwargs.setdefault("url", self.base)
        for variable, value in (("DEVIN_API_KEY", kwargs.pop("api_key", _KEY)),
                                ("DEVIN_ORG_ID", kwargs.pop("org_id", _ORG))):
            if value:
                os.environ[variable] = value
        kwargs.setdefault("timeout", 0.2)
        kwargs.setdefault("clock", self.clock)
        kwargs.setdefault("sleep", self.sleeps.append)
        return DevinLane(**kwargs)

    @staticmethod
    def behavior_fn(fn):
        DevinFixture.behavior = staticmethod(fn)
        return staticmethod(fn)


def _no_key_env():
    env = dict(os.environ)
    env.pop("DEVIN_API_KEY", None)
    env.pop("DEVIN_ORG_ID", None)
    return env


class Criterion1NoKey(DevinFixture):
    """No key means health says so and nothing is sent."""

    def setUp(self):
        super().setUp()
        self.behavior = self.behavior_fn(self.behavior_default)

    def test_health_says_so_without_a_key_and_sends_nothing(self):
        with mock.patch.dict(os.environ, _no_key_env(), clear=True):
            lane = self.lane(api_key=None, org_id=None)
            health = lane.health()
        self.assertFalse(health.ok)
        self.assertIn("key", health.detail.lower())
        self.assertEqual(self.requests, [])  # nothing was sent

    def test_missing_org_id_also_says_so_and_sends_nothing(self):
        with mock.patch.dict(os.environ, _no_key_env(), clear=True):
            lane = self.lane(api_key=_KEY, org_id=None)
            health = lane.health()
        self.assertFalse(health.ok)
        self.assertIn("organisation", health.detail.lower())
        self.assertEqual(self.requests, [])

    def test_dispatch_and_poll_send_nothing_without_a_key(self):
        with mock.patch.dict(os.environ, _no_key_env(), clear=True):
            lane = self.lane(api_key=None, org_id=None)
            with self.assertRaises(LaneError):
                lane.dispatch({"client_id": "c1", "title": "t", "prompt": "p"})
            events = lane.poll("sess-1")
        self.assertEqual(self.requests, [])
        self.assertEqual([event.kind for event in events], ["unknown"])

    def test_health_with_a_key_is_ok_and_still_sends_nothing(self):
        lane = self.lane()
        self.assertTrue(lane.health().ok)
        self.assertEqual(self.requests, [])  # health never probes the API


class Criterion2TimeoutRetry(DevinFixture):
    """A retry after a timeout looks for the first session before
    making another."""

    def setUp(self):
        super().setUp()
        self.posts = 0

        gets = []

        def behavior(method, path, payload):
            if method == "POST" and path == "/sessions":
                self.posts += 1
                first_tag = session_tag_for("call-1-task-1")
                if self.posts == 1 and (payload or {}).get("tags") == [first_tag]:
                    return DELAY  # that create times out on the client
                return 201, {"session_id": "sess-second"}, None
            if method == "GET" and path.startswith("/sessions"):
                gets.append(path)
                if len(gets) == 1:
                    return 200, {"items": []}, None  # not listed yet
                return 200, {"items": [{"session_id": "sess-first",
                              "tags": [session_tag_for("call-1-task-1")]}]}, None
            return 200, {}, None

        self.behavior = self.behavior_fn(behavior)

    def test_retry_after_timeout_finds_the_first_session(self):
        lane = self.lane()
        task = {"client_id": "call-1-task-1", "title": "tidy", "prompt": "Tidy."}
        with self.assertRaises(LaneError):
            lane.dispatch(task)  # first create timed out
        self.assertEqual(self.posts, 1)
        # The retry looks for the session the timed-out create made.
        external_id = lane.dispatch(task)
        self.assertEqual(external_id, "sess-first")
        self.assertEqual(self.posts, 1)  # no second session was made

    def test_dispatch_is_idempotent_on_client_id(self):
        lane = self.lane()
        task = {"client_id": "call-2-task-2", "title": "t", "prompt": "p"}
        first = lane.dispatch(task)
        self.assertEqual(lane.dispatch(task), first)
        creates = [path for method, path in self.requests if method == "POST"]
        self.assertEqual(len(creates), 1)  # one job, one session

    def test_existing_session_is_found_before_creating(self):
        def behavior(method, path, payload):
            if method == "GET" and path.startswith("/sessions"):
                return 200, {"items": [{"session_id": "sess-first",
                              "tags": [session_tag_for("call-1-task-1")]}]}, None
            return 201, {"session_id": "sess-new"}, None

        self.behavior = self.behavior_fn(behavior)
        lane = self.lane()
        external_id = lane.dispatch(
            {"client_id": "call-1-task-1", "title": "t", "prompt": "p"})
        self.assertEqual(external_id, "sess-first")
        creates = [path for method, path in self.requests if method == "POST"]
        self.assertEqual(creates, [])  # the session already existed


    def test_nothing_is_started_when_it_cannot_look_first(self):
        for answer in ((500, {"error": "boom"}, None), (429, {}, None),
                       (200, ["not", "the", "documented", "shape"], None),
                       (200, {"items": [], "has_next_page": True}, None)):
            with self.subTest(answer=answer):
                self.behavior = self.behavior_fn(
                    lambda method, path, payload: answer if method == "GET"
                    else (201, {"session_id": "sess-new"}, None))
                with self.assertRaises(LaneError):
                    self.lane().dispatch({"client_id": "c", "title": "t", "prompt": "p"})
        self.assertNotIn("POST", [method for method, _path in self.requests])


class KeyStaysHome(DevinFixture):
    def test_a_badly_saved_key_is_never_repeated(self):
        self.behavior = self.behavior_fn(self.behavior_default)
        lane = self.lane(api_key=_KEY + "\r\n")
        self.assertTrue(lane.health().ok)  # a stray line ending is dropped
        lane.poll("sess-1")
        self.assertEqual(self.keys, [f"Bearer {_KEY}"])
        for bad in (_KEY + "\rx", _KEY + "\u2019", "two words"):
            with self.subTest(bad=ascii(bad)):
                lane = self.lane(api_key=bad)
                said = lane.health().detail + lane.poll("sess-2")[0].summary
                self.assertFalse(lane.health().ok)
                self.assertNotIn(bad[:9], said)
        self.assertEqual(len(self.requests), 1)

    def test_a_redirect_is_not_followed_with_the_key(self):
        elsewhere = f"http://127.0.0.1:{self.server.server_port}/v3/organizations/{_ORG}/stolen"
        self.behavior = self.behavior_fn(
            lambda method, path, payload: (302, None, {"Location": elsewhere}))
        events = self.lane().poll("sess-1")
        self.assertEqual([event.kind for event in events], ["unknown"])
        self.assertEqual([path for _method, path in self.requests], ["/sessions/sess-1"])

    def test_the_lane_file_sets_the_address_but_cannot_supply_a_key(self):
        from switchboard.lanes import registry
        config = next(c for c in registry.load_config(registry.DEFAULT_CONFIG_PATH)
                      if c.id == "paul")
        config = dataclasses.replace(config, enabled=True, url=self.base,
                                     extra={"api_key": _KEY, "org_id": _ORG})
        lane = registry.load_lanes(configs=[config])["paul"]
        self.assertIsInstance(lane, DevinLane)
        self.assertEqual(lane.url, self.base)
        with mock.patch.dict(os.environ, _no_key_env(), clear=True):
            self.assertFalse(lane.health().ok)


class Criterion3RateLimited(DevinFixture):
    """429 waits, then reports."""

    def setUp(self):
        super().setUp()

    def _limited_then_finished(self, retry_after="2"):
        calls = []

        def behavior(method, path, payload):
            if method == "GET" and path == "/sessions/sess-rl":
                calls.append(path)
                if len(calls) == 1:
                    return 429, {"Retry-After": retry_after}, \
                        {"Retry-After": retry_after}
                return 200, {"status": "running", "status_detail": "finished", "title": "tidy"}, None
            return 200, [], None

        self.behavior = self.behavior_fn(behavior)
        return calls

    def test_429_waits_then_reports_the_result(self):
        calls = self._limited_then_finished("2")
        lane = self.lane()
        events = lane.poll("sess-rl")
        self.assertEqual(self.sleeps, [2.0])  # it waited as asked
        self.assertEqual(len(calls), 2)  # and tried again after waiting
        self.assertEqual([(event.kind, event.key) for event in events],
                         [("completion", "sess-rl:completed")])

    def test_429_wait_is_capped(self):
        self._limited_then_finished("999")
        lane = self.lane(retry_after_cap=3.0)
        lane.poll("sess-rl")
        self.assertEqual(self.sleeps, [3.0])  # capped, not 999 seconds

    def test_persistent_429_is_reported_not_hammered(self):
        def behavior(method, path, payload):
            if path == "/sessions/sess-rl":
                return 429, {"Retry-After": "0"}, None
            return 200, [], None

        self.behavior = self.behavior_fn(behavior)
        lane = self.lane()
        events = lane.poll("sess-rl")
        self.assertEqual([event.kind for event in events], ["question"])
        self.assertIn("rate_limited", events[0].key)
        # A bounded number of tries, then the honest report.
        self.assertLessEqual(
            len([1 for method, path in self.requests if path == "/sessions/sess-rl"]), 3)


class Criterion4IncludedCost(DevinFixture):
    """Cost is recorded as included, amount unknown."""

    def test_lane_cost_class_is_included(self):
        lane = self.lane()
        self.assertEqual(lane.cost_class, "included")

    def test_cost_entry_records_included_with_unknown_amount(self):
        entry = cost_entry(model="devin-v3")
        self.assertIsNone(entry["usd"])  # never 0; unproven is NULL
        self.assertIn("included", entry["basis"])
        self.assertIn("unknown", entry["basis"])
        self.assertEqual(entry["provider"], "devin")


class PollBehaviour(DevinFixture):
    """Polling is throttled and unknown statuses stay unknown."""

    def setUp(self):
        super().setUp()

    def test_poll_is_throttled_to_once_a_minute(self):
        def behavior(method, path, payload):
            return 200, {"status": "running", "title": "tidy"}, None

        self.behavior = self.behavior_fn(behavior)
        lane = self.lane()
        first = lane.poll("sess-t")
        reads = len([1 for m, p in self.requests if p == "/sessions/sess-t"])
        second = lane.poll("sess-t")  # inside the 60 s window: no news
        self.assertEqual(second, [])
        self.assertEqual(reads, 1)  # the API was read only once
        self.clock.advance(61)
        third = lane.poll("sess-t")
        reads = len([1 for m, p in self.requests if p == "/sessions/sess-t"])
        self.assertEqual(reads, 2)
        self.assertEqual([event.kind for event in third], ["progress"])

    def test_unknown_status_is_unknown_never_success(self):
        def behavior(method, path, payload):
            return 200, {"status": "frobnicated", "title": "tidy"}, None

        self.behavior = self.behavior_fn(behavior)
        lane = self.lane()
        events = lane.poll("sess-u")
        self.assertEqual([event.kind for event in events], ["unknown"])

    def test_documented_statuses(self):
        for status, detail, kind in (
                ("new", None, "progress"), ("claimed", None, "progress"),
                ("resuming", None, "progress"), ("running", None, "progress"),
                ("running", "working", "progress"),
                ("running", "waiting_for_user", "question"),
                ("running", "waiting_for_approval", "question"),
                ("running", "finished", "completion"),
                ("running", "something_new", "unknown"),
                ("suspended", "out_of_credits", "question"),
                ("exit", "finished", "completion"), ("exit", None, "unknown"),
                ("error", None, "failure"), ("finished", None, "unknown")):
            with self.subTest(status=status, detail=detail):
                self.behavior = self.behavior_fn(
                    lambda method, path, payload: (200, {
                        "status": status, "status_detail": detail, "title": "tidy"}, None))
                self.assertEqual([e.kind for e in self.lane().poll("sess-s")], [kind])

    def test_error_answers_are_unknown(self):
        def behavior(method, path, payload):
            return 500, {"error": "boom"}, None

        self.behavior = self.behavior_fn(behavior)
        lane = self.lane()
        events = lane.poll("sess-e")
        self.assertEqual([event.kind for event in events], ["unknown"])

    def test_no_token_is_ever_logged_or_stored(self):
        # The placeholder key must not appear in events or reprs.
        def behavior(method, path, payload):
            return 200, {"status": "error", "title": "tidy"}, None

        self.behavior = self.behavior_fn(behavior)
        lane = self.lane()
        events = lane.poll("sess-k")
        blob = repr(lane) + repr(events) + \
            " ".join(event.summary for event in events)
        self.assertNotIn(_KEY, blob)


if __name__ == "__main__":
    unittest.main()