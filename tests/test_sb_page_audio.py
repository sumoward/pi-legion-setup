"""SB-12 page audio: static checks, ordering receipts, and the real
worklet run under node.

The worklet test is the one that matters: a 440 Hz sine is fed through
the real mic-worklet.js in blocks of exactly 128 samples at 48000,
44100 and 16000 Hz, with AudioWorkletProcessor, registerProcessor and
sampleRate stubbed, and every output compared with the sine. The text
checks alone missed the turned-down fault (the resample position went
below zero at a join, frames[-1] was read, NaN was written as a
click); this catches it as non-finite output, a wrong count, a wrong
amplitude or a jump at a join.
"""
import asyncio
import http.client
import json
import math
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "switchboard" / "web"
FILES = ["index.html", "app.js", "audio.js", "mic-worklet.js"]

NODE = shutil.which("node")

try:
    import websockets  # noqa: F401
    HAVE_WEBSOCKETS = True
except ImportError:  # system python without the package
    HAVE_WEBSOCKETS = False


def read(name):
    return (WEB / name).read_text(encoding="utf-8")


# The node harness: stubs the worklet globals, evals the real
# mic-worklet.js, feeds a 440 Hz amplitude-0.5 sine generated in JS in
# blocks of exactly 128 samples, and prints a JSON summary. Run as
# .cjs in a temp folder so the repo's type:module package.json does
# not apply.
HARNESS = r"""
"use strict";
const fs = require("fs");
const RATE = Number(process.argv[2]);
const FILE = process.argv[3];
const BLOCKS = 30;
const BLOCK = 128;
const FREQ = 440;
const AMP = 0.5;

globalThis.sampleRate = RATE;
const posted = [];
globalThis.AudioWorkletProcessor = class AudioWorkletProcessor {
  constructor() {
    this.port = { onmessage: null, postMessage: (data) => posted.push(data) };
  }
};
let registered = null;
globalThis.registerProcessor = (name, ctor) => { registered = { name, ctor }; };

(0, eval)(fs.readFileSync(FILE, "utf8"));
if (!registered) {
  console.log(JSON.stringify({ error: "no processor registered" }));
  process.exit(1);
}
const proc = new registered.ctor("switchboard-mic", {});

let streamIndex = 0;
for (let b = 0; b < BLOCKS; b++) {
  const block = new Float32Array(BLOCK);
  for (let i = 0; i < BLOCK; i++) {
    block[i] = AMP * Math.sin((2 * Math.PI * FREQ * (streamIndex + i)) / RATE);
  }
  proc.process([[block]], [], {});
  streamIndex += BLOCK;
}

const L = streamIndex;
const step = RATE / 16000;
const out = [];
for (const chunk of posted) {
  for (const v of chunk) out.push(v);
}

let allFinite = true;
let maxErr = 0;
let maxDiff = 0;
for (let k = 0; k < out.length; k++) {
  const y = out[k] / 32768;
  if (!Number.isFinite(y)) { allFinite = false; continue; }
  const t = k * step;
  const expected = AMP * Math.sin((2 * Math.PI * FREQ * t) / RATE);
  maxErr = Math.max(maxErr, Math.abs(y - expected));
  if (k > 0) maxDiff = Math.max(maxDiff, Math.abs(y - out[k - 1] / 32768));
}
console.log(JSON.stringify({
  rate: RATE,
  name: registered.name,
  count: out.length,
  expectedCount: Math.floor((L - 2) / step) + 1,
  allFinite,
  maxErr,
  maxDiff,
}));
"""


class StaticChecks(unittest.TestCase):
    def test_page_audio_files_exist(self):
        for name in FILES + ["app.css"]:
            self.assertTrue((WEB / name).is_file(), name)

    def test_worklet_used_with_echo_cancellation(self):
        audio = read("audio.js")
        worklet = read("mic-worklet.js")
        self.assertIn("AudioWorkletNode", audio)
        self.assertIn('addModule("mic-worklet.js")', audio)
        self.assertIn("echoCancellation: true", audio)
        self.assertIn('registerProcessor("switchboard-mic"', worklet)

    def test_no_script_processor_anywhere(self):
        for name in FILES:
            lowered = read(name).lower()
            self.assertNotIn("scriptprocessor", lowered, name)
            self.assertNotIn("createscriptprocessor", lowered, name)

    def test_no_outside_files_or_urls(self):
        for name in FILES:
            text = read(name)
            self.assertNotRegex(text, r"https?://", name)
            self.assertNotIn("@import", text, name)
            self.assertNotRegex(text, r"url\s*\(", name)
        html = read("index.html")
        resources = re.findall(
            r'<(?:script[^>]+src|link[^>]+href)="([^"]+)"', html)
        # Page files only; audio.js and mic-worklet.js
        # are reached by import and addModule, never by a resource tag.
        self.assertEqual(sorted(resources), ["app.css", "app.js", "icon-192.png", "manifest.webmanifest"])
        self.assertIn('import("./audio.js")', read("app.js"))

    def test_call_button_and_playback_receipts(self):
        html = read("index.html")
        self.assertIn('<button id="call" type="button">Start call</button>',
                      html)
        audio = read("audio.js")
        app = read("app.js")
        # Playback: a queue of AudioBufferSourceNodes, dropped at once.
        self.assertIn("createBufferSource", audio)
        self.assertIn("PLAY_RATE = 44100", audio)
        self.assertIn("queueEnd", audio)
        self.assertIn("source.stop()", audio)
        # The page routes binary frames to the speaker.
        self.assertIn('ws.binaryType = "arraybuffer"', app)
        self.assertIn("event.data instanceof ArrayBuffer", app)
        self.assertIn("playPcm16", app)


class OrderingChecks(unittest.TestCase):
    """The faults of the turned-down attempt, as source receipts."""

    def setUp(self):
        self.app = read("app.js")
        self.audio = read("audio.js")

    def test_context_created_and_resumed_in_the_tap_before_any_await(self):
        handler = self.app.split('callButton.addEventListener("click"', 1)[1]
        body = handler.split("\n});", 1)[0]
        self.assertIn("new Ctor()", body)
        self.assertIn("ctx.resume()", body)
        self.assertIn("startCall(ctx)", body)
        # No await and no promise in the tap itself (comments aside).
        code = re.sub(r"//[^\n]*", "", body)
        self.assertNotRegex(code, r"\bawait\b")
        self.assertNotIn(".then(", code)
        # The module is preloaded before the tap, but the context is
        # never reached through the dynamic import promise.
        self.assertLess(self.app.index('import("./audio.js")'),
                        self.app.index('callButton.addEventListener("click"'))
        self.assertNotIn("await import", self.app)

    def test_audio_start_sent_before_the_microphone_starts(self):
        start = self.app.index("async function startCall")
        region = self.app[start:]
        region = region[:region.index("\n\nfunction effectiveDark")]
        region = re.sub(r"//[^\n]*", "", region)
        self.assertLess(region.index('"audio_start"'), region.index("await "))
        # and before the microphone is even asked for
        self.assertLess(self.app.index('"audio_start"'),
                        self.app.index("startMicrophone("))

    def test_epoch_guard_after_every_await(self):
        start = self.app.index("async function startCall")
        region = self.app[start:]
        region = region[:region.index("\n\nfunction effectiveDark")]
        self.assertIn("epoch !== callEpoch", region)
        # Each long await (module load, microphone prompt) is followed
        # by a staleness check before anything is used.
        for expr in ("await audioModulePromise", "audio.startMicrophone"):
            at = region.index(expr)
            self.assertIn("stale()", region[at:at + 500], expr)
        # A socket closing while the browser asks for the microphone
        # ends the call through the same epoch guard.
        self.assertIn("if (callActive) endCall(false);", self.app)

    def test_microphone_failure_releases_every_track(self):
        fail = self.audio.index("} catch (err) {")
        region = self.audio[fail:]
        self.assertIn("stream.getTracks()", region)
        self.assertIn("track.stop()", region)
        self.assertIn("throw err", region)

    def test_microphone_errors_are_plain_words(self):
        self.assertIn("The browser refused the microphone.", self.app)
        self.assertIn("No microphone was found.", self.app)
        self.assertIn("The microphone is busy in another app.", self.app)
        self.assertIn("The microphone could not be started.", self.app)
        # Raw error text is never shown to the person.
        self.assertNotIn("err.message", self.app)


@unittest.skipIf(NODE is None, "node is not installed")
class WorkletRuntimeTest(unittest.TestCase):
    """The sine through the real worklet, in 128-sample blocks."""

    def run_rate(self, rate):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.cjs"
            harness.write_text(HARNESS, encoding="utf-8")
            proc = subprocess.run(
                [NODE, str(harness), str(rate),
                 str(WEB / "mic-worklet.js")],
                capture_output=True, text=True, timeout=60, cwd=tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def check(self, rate):
        summary = self.run_rate(rate)
        self.assertEqual(summary["rate"], rate)
        self.assertEqual(summary["name"], "switchboard-mic")
        self.assertGreater(summary["count"], 0)
        # The count convention, independently in Python: outputs are
        # the multiples of step below L-1 (the final segment has no
        # right neighbour, so it is never emitted).
        length = 30 * 128
        step = rate / 16000
        expected = math.floor((length - 2) / step) + 1
        self.assertEqual(summary["expectedCount"], expected)
        self.assertEqual(summary["count"], expected)
        # Every sample finite: the old fault wrote NaN at the joins.
        self.assertTrue(summary["allFinite"])
        # Amplitude: linear interpolation of a 440 Hz sine at these
        # rates errs by well under 2e-3, plus Int16 quantization.
        self.assertLess(summary["maxErr"], 2e-3)
        # No jump at a join: consecutive outputs of a 440 Hz sine
        # differ by at most about 0.087; a click, a skipped or a
        # repeated sample at a block boundary would far exceed this.
        self.assertLess(summary["maxDiff"], 0.12)

    def test_48000(self):
        self.check(48000)

    def test_44100(self):
        self.check(44100)

    def test_16000(self):
        self.check(16000)


@unittest.skipIf(NODE is None, "node is not installed")
class SyntaxChecks(unittest.TestCase):
    def test_scripts_parse_under_node(self):
        for name in ("app.js", "audio.js", "mic-worklet.js"):
            proc = subprocess.run(
                [NODE, "--check", str(WEB / name)],
                capture_output=True, text=True, timeout=30, cwd=str(ROOT))
            self.assertEqual(proc.returncode, 0,
                             f"{name}: {proc.stderr}")


@unittest.skipUnless(HAVE_WEBSOCKETS,
                     "the websockets package is not installed")
class GatewaySmokeTest(unittest.IsolatedAsyncioTestCase):
    async def test_audio_files_are_served_byte_equal(self):
        from switchboard.core import Switchboard
        from switchboard.gateway import Gateway
        from switchboard.lanes.fake import FakeWorkLane
        from switchboard.ledger import Ledger

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(str(Path(tmp) / "ledger.db"))
            core = Switchboard(ledger, {"pi": FakeWorkLane("pi", "Pi")},
                               dispatch_delay=3600)
            gateway = Gateway(core, token="test-device-token-0123456789",
                              port=0, web_root=WEB)
            await gateway.start()
            try:
                port = gateway.effective_port
                for name in ("audio.js", "mic-worklet.js"):
                    def fetch(name=name):  # off the loop the server runs on
                        conn = http.client.HTTPConnection(
                            "127.0.0.1", port, timeout=5)
                        try:
                            conn.request("GET", "/" + name)
                            response = conn.getresponse()
                            return response, response.read()
                        finally:
                            conn.close()

                    response, body = await asyncio.to_thread(fetch)
                    self.assertEqual(response.status, 200, name)
                    self.assertEqual(body, (WEB / name).read_bytes(), name)
            finally:
                await gateway.close()
                ledger.close()


if __name__ == "__main__":
    unittest.main()
