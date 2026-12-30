"""The faults Brian met in the first live checks, 30 December 2026."""

import asyncio
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from switchboard.call import Call  # noqa: E402
from switchboard.lanes.base import LaneEvent  # noqa: E402
from switchboard.lanes.pi_queue import PiQueueLane  # noqa: E402
from switchboard.router import parse  # noqa: E402
from switchboard.watcher import Watcher  # noqa: E402
from test_sb_review_fixes import StubLane, WithLedger  # noqa: E402


class TestSpeechWithoutAName(WithLedger):
    def setUp(self):
        super().setUp()
        self.sb = self.core(StubLane("pi"), StubLane("paul"))

    def hear(self, text, spoken=True):
        return [out.text for out in self.sb.handle("g", text, spoken=spoken)
                if out.kind == "say"]

    def tasks(self):
        return [(t["lane"], t["title"]) for t in self.ledger.open_tasks()]

    def test_speech_after_a_job_is_not_another_job(self):
        self.hear("Pi, build it")
        for text in ("Hello, can you hear me okay?", "Tell me about yourself."):
            self.assertEqual(self.hear(text), ["Who is that for?"])
        self.assertEqual(self.tasks(), [("pi", "build it")])

    def test_naming_an_ai_sends_what_was_held(self):
        self.hear("Pi, build it")
        self.hear("List the tests.")
        self.hear("That's for Pi Swan.")
        self.assertIn(("pi", "List the tests"), self.tasks())

    def test_a_name_alone_takes_the_next_words_once(self):
        self.assertEqual(self.hear("Pi."), ["What would you like Pi to do?"])
        self.hear("List the tests.")
        self.assertEqual(self.hear("Nice weather."), ["Who is that for?"])
        self.assertEqual(self.tasks(), [("pi", "List the tests")])

    def test_a_name_alone_is_forgotten_after_another_job(self):
        self.hear("Pi.")
        self.hear("Paul, review it")
        self.assertEqual(self.hear("Nice weather."), ["Who is that for?"])
        self.assertEqual(self.tasks(), [("paul", "review it")])

    def test_a_name_alone_expires(self):
        self.hear("Pi.")
        self.now += 31.0
        self.assertEqual(self.hear("Nice weather."), ["Who is that for?"])
        self.assertEqual(self.tasks(), [])

    def test_a_name_alone_still_works_within_the_window(self):
        self.hear("Pi.")
        self.now += 29.0
        self.hear("List the tests.")
        self.assertEqual(self.tasks(), [("pi", "List the tests")])

    def test_hang_up_clears_a_name_alone(self):
        self.hear("Pi.")
        self.hear("Hang up.")
        self.assertEqual(self.hear("Nice weather."), ["Who is that for?"])
        self.assertEqual(self.tasks(), [])

    def test_uh_huh_sends_a_waiting_job(self):
        self.hear("Pi, build it")
        self.assertEqual(self.hear("Uh-huh"), ["Sent."])

    def test_typing_still_follows_on(self):
        self.hear("Pi, build it", spoken=False)
        self.hear("and test it", spoken=False)
        self.assertEqual(len(self.tasks()), 2)

    def test_an_unknown_name_is_never_a_job(self):
        self.hear("Pi, build it", spoken=False)
        self.assertEqual(self.hear("Put me through to Gwendolyn.", spoken=False),
                         ["Who is that for?"])

    def test_cancel_checks_whose_task_it_is(self):
        self.hear("Pi, build it")
        self.assertIn("is for Pi, not Paul", self.hear("Cancel Paul, task one.")[0])
        self.assertEqual(self.hear("Cancel P one, task one, please."),
                         ["Cancelled Pi, task 1."])


class TestCall(unittest.IsolatedAsyncioTestCase):
    async def test_a_hesitation_is_noise_and_speech_is_marked(self):
        heard = []

        class Core:
            def handle(self, session, text, client_id=None, spoken=False):
                heard.append((text, spoken))
                return []
        call = Call(core=Core())
        self.addAsyncCleanup(call.close)
        for text in ("Mm.", "Um, uh", "Hmm?", "Uh-huh", "Mm-hmm.",
                     "Pi, build it"):
            await call.handle_final(text)
        await asyncio.sleep(0)
        self.assertEqual(heard, [("Uh-huh", True), ("Mm-hmm.", True),
                                 ("Pi, build it", True)])


class TestNamesAsHeard(unittest.TestCase):
    def test_names(self):
        route = parse("Put me through to Gwen.")
        self.assertEqual((route.kind, route.lanes), ("connect", ("qwen",)))
        for text in ("Pi Swan, build it", "Pie swarm, build it"):
            self.assertEqual((parse(text).lanes, parse(text).text),
                             (("pi",), "build it"))

    def test_cancel_with_a_name_and_a_number(self):
        for text in ("Cancel P one, task two, please.", "Cancel Pi, task 2",
                     "stop Pi task two", "Cancel P1, task two"):
            route = parse(text, focus="pi")
            self.assertEqual((route.kind, route.lanes, route.ref),
                             ("cancel", ("pi",), 2), text)
        # Without a task number the odd spelling cancels nothing.
        self.assertEqual(parse("Cancel P one").kind, "hold")
        self.assertEqual(parse("P one is broken").kind, "hold")


class TestCancelledIsNotFailed(WithLedger):
    def test_the_queue_says_cancelled(self):
        event = PiQueueLane("pi", "Pi")._event(
            "x", "cancelled", {"title": "it", "result": {"status": "cancelled"}})
        self.assertEqual(event.kind, "cancelled")

    def test_watcher_status_and_news(self):
        lane = StubLane("pi")
        lane.poll = lambda _id: [LaneEvent("x:cancelled", "cancelled",
                                           "Pi cancelled it.")]
        core = self.core(lane)
        self.ledger.create_task("a", "pi", "it", state="running", external_id="x")
        Watcher(self.ledger, {"pi": lane}).recover()
        self.assertEqual(self.ledger.get_task(1)["state"], "cancelled")
        said = [o.text for o in core.tick("g") if o.kind == "say"]
        self.assertIn("Pi cancelled it", " ".join(said))

    def test_own_cancel_is_not_announced_again(self):
        lane = StubLane("pi")
        core = self.core(lane)
        core.handle("g", "Pi, build it", spoken=True)
        said = [o.text for o in core.handle(
            "g", "Cancel Pi, task one.", spoken=True) if o.kind == "say"]
        self.assertEqual(said, ["Cancelled Pi, task 1."])
        # The lane's cancelled event, stored by the watcher meanwhile.
        self.ledger.add_event(1, "cancelled", "Pi cancelled it.")
        said = [o.text for o in core.tick("g") if o.kind == "say"]
        self.assertNotIn("Pi cancelled it", " ".join(said))


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestConnectButton(unittest.TestCase):
    def test_connect_says_so_when_already_connected(self):
        script = r"""
const fs = require("fs"), vm = require("vm");
const made = {}, sockets = [];
const element = () => { const on = {}; return new Proxy({ on, value: "", style: {},
  dataset: {}, classList: { add() {}, remove() {}, toggle() {} },
  addEventListener(kind, fn) { on[kind] = fn; }, focus() { this.focused = true; } },
  { get: (o, k) => k in o ? o[k] : () => element(), set: (o, k, v) => (o[k] = v, true) }); };
const store = { getItem: () => "t", setItem() {}, removeItem() {} };
class WebSocket { constructor() { this.on = {}; this.readyState = 0; sockets.push(this); }
  addEventListener(k, fn) { this.on[k] = fn; } send() {} close() { this.closed = true; } }
WebSocket.OPEN = 1; WebSocket.CONNECTING = 0;
const document = { getElementById: (id) => made[id] = made[id] || element(),
  createElement: element, addEventListener() {}, documentElement: element(), body: element(),
  visibilityState: "visible" };
const window = { document, location: { protocol: "http:", host: "x" }, addEventListener() {},
  setTimeout: () => 1, clearTimeout() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
const box = { window, document, WebSocket, sessionStorage: store, localStorage: store,
  navigator: {}, console, URL, setTimeout: () => 1, clearTimeout() {} };
Object.assign(window, { sessionStorage: store, localStorage: store, WebSocket });
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), box);
sockets[0].readyState = 1; sockets[0].on.open({});
made["token-form"].on.submit({ preventDefault() {} });
console.log(JSON.stringify({ status: made["connection-status"].textContent,
  sockets: sockets.length, closed: !!sockets[0].closed }));
"""
        done = subprocess.run(
            ["node", "-e", script, str(ROOT / "switchboard" / "web" / "app.js")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr[-800:])
        self.assertEqual(json.loads(done.stdout), {
            "status": "Already connected. Type a message below.",
            "sockets": 1, "closed": False})


if __name__ == "__main__":
    unittest.main()
