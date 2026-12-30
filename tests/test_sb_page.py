"""SB-09 text page: static checks plus a gateway serve smoke.

Static checks need no network: no external URL, no markup insertion
of data, every control labelled and keyboard-usable, token only in
session storage, reconnect with backoff resending hello and the
same client_id.  The smoke test serves the real page folder through
the SB-08 gateway on loopback, speaks the text protocol the page
speaks, reconnects with the same client_id (no second task), then
restarts the gateway on the same port and reconnects again.
"""
import asyncio
import http.client
import json
import logging
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

try:
    import websockets
except ImportError:  # system python without the package
    websockets = None

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "switchboard" / "web"
TOKEN = "test-device-token-0123456789"

logging.getLogger("switchboard.gateway").addHandler(logging.NullHandler())
logging.getLogger("switchboard.gateway").propagate = False


def read(name):
    return (WEB / name).read_text(encoding="utf-8")


class PageParser(HTMLParser):
    """Collect controls, labels, ids and resource references."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.controls = []       # (tag, attrs, text)
        self.labels_for = set()
        self.ids = set()
        self.resources = []      # (tag, url)
        self.headings = []
        self._open = None        # [tag, attrs, [text parts]]

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        if tag == "label" and attrs.get("for"):
            self.labels_for.add(attrs["for"])
        if tag == "link" and attrs.get("href"):
            self.resources.append((tag, attrs["href"]))
        if tag == "script" and attrs.get("src"):
            self.resources.append((tag, attrs["src"]))
        if tag == "input":  # void element: no end tag follows
            self.controls.append((tag, attrs, ""))
        elif tag in ("button", "textarea", "select", "a",
                     "h1", "h2", "title"):
            self._open = [tag, attrs, []]

    def handle_data(self, data):
        if self._open is not None:
            self._open[2].append(data)

    def handle_endtag(self, tag):
        if self._open is not None and self._open[0] == tag:
            kind, attrs, parts = self._open
            text = "".join(parts).strip()
            if kind in ("h1", "h2", "title"):
                self.headings.append(text)
            else:
                self.controls.append((kind, attrs, text))
            self._open = None


def parse_page():
    parser = PageParser()
    parser.feed(read("index.html"))
    return parser


class StaticPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read("index.html")
        cls.js = read("app.js")
        cls.css = read("app.css")
        cls.page = parse_page()

    def test_page_files_exist_and_are_the_only_resources(self):
        for name in ("index.html", "app.js", "app.css"):
            self.assertTrue((WEB / name).is_file(), name)
        self.assertEqual(
            sorted(url for _tag, url in self.page.resources),
            ["app.css", "app.js", "icon-192.png", "manifest.webmanifest"])

    def test_no_external_url_anywhere(self):
        for name, text in (("index.html", self.html),
                           ("app.js", self.js), ("app.css", self.css)):
            self.assertNotRegex(text, r"https?://", name)
            self.assertNotRegex(text, r"""(?:src|href)\s*=\s*["']//""", name)
            self.assertNotIn("@import", text, name)
            self.assertNotRegex(text, r"url\s*\(", name)
        # The socket address is built from the page's own origin.
        self.assertIn("window.location.host", self.js)
        self.assertIn('"/ws"', self.js)

    def test_data_is_inserted_as_text_never_markup(self):
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML",
                       "document.write", "eval(", "new Function"):
            self.assertNotIn(banned, self.js)
        self.assertGreaterEqual(self.js.count("textContent"), 10)
        self.assertIn("createElement", self.js)
        self.assertIn("appendChild", self.js)

    def test_token_only_in_session_storage_and_never_logged(self):
        self.assertIn("sessionStorage", self.js)
        self.assertIn('"switchboard-token"', self.js)
        self.assertNotIn("localStorage", self.js)
        self.assertNotIn("console.", self.js)
        self.assertNotIn("?token", self.js)
        self.assertNotIn("location.search", self.js)
        self.assertNotIn("document.cookie", self.js)
        # Presented in the handshake, as the gateway requires.
        self.assertIn('["switchboard", token]', self.js)
        # A password field, so it is not shown on screen.
        token_inputs = [attrs for tag, attrs, _text in self.page.controls
                        if tag == "input" and attrs.get("id") == "token"]
        self.assertEqual(len(token_inputs), 1)
        self.assertEqual(token_inputs[0].get("type"), "password")
        self.assertEqual(token_inputs[0].get("autocomplete"), "off")

    def test_every_control_is_labelled_and_keyboard_usable(self):
        self.assertTrue(self.page.controls)
        for tag, attrs, text in self.page.controls:
            label = (text or attrs.get("aria-label") or
                     attrs.get("aria-labelledby") or
                     (attrs.get("id") in self.page.labels_for))
            self.assertTrue(label, f"unlabelled {tag} {attrs}")
            self.assertNotEqual(attrs.get("tabindex"), "-1",
                                f"{tag} removed from tab order")
            if tag == "button":
                # Native buttons: Enter/Space work, and type is set so
                # a button inside a form cannot submit by accident.
                self.assertIn(attrs.get("type"), ("button", "submit"), attrs)
            if tag in ("input", "textarea", "select"):
                self.assertIn(attrs.get("id"), self.page.labels_for, attrs)
        # Lane buttons are built in script with an explicit label.
        self.assertIn('"aria-label", "Address "', self.js)
        self.assertIn('button.type = "button"', self.js)
        # Enter sends from the message box; Shift+Enter is a newline.
        self.assertIn('event.key === "Enter"', self.js)
        self.assertIn("event.shiftKey", self.js)
        self.assertIn("requestSubmit", self.js)

    def test_one_page_with_every_section(self):
        for element_id in ("conversation", "message", "lane-strip",
                           "task-list", "waiting-list", "call-state",
                           "connection-status", "token", "send", "stop"):
            self.assertIn(element_id, self.page.ids)
        for heading in ("Switchboard", "AIs", "Conversation",
                        "Tasks", "Waiting"):
            self.assertIn(heading, self.page.headings)
        self.assertIn('name="viewport"', self.html)
        self.assertIn('lang="en"', self.html)
        # Conversation and connection status announce politely.
        self.assertIn('role="log"', self.html)
        self.assertIn('aria-live="polite"', self.html)

    def test_protocol_frames_the_page_speaks(self):
        for frame in ('type: "hello"', '{ type: "stop" }',
                      'type: "text"', "client_id: next.clientId"):
            self.assertIn(frame, self.js)
        for kind in ("state", "say", "show", "card", "heard", "error"):
            self.assertIn(f'frame.type === "{kind}"', self.js)
        # Lane strip and open tasks come from the state frame.
        self.assertIn("frame.lanes", self.js)
        self.assertIn("frame.tasks", self.js)
        for state in ("idle", "listening", "thinking", "speaking"):
            self.assertIn(f'"{state}"', self.js)

    def test_reconnect_backoff_hello_and_client_id_dedupe(self):
        self.assertIn("scheduleReconnect", self.js)
        self.assertIn("backoffMs * 2", self.js)
        self.assertIn("Math.min(backoffMs * 2, BACKOFF_MAX_MS)", self.js)
        self.assertIn("setTimeout", self.js)
        # Hello is resent on every open, before queued messages.
        open_handler = self.js.split('addEventListener("open"', 1)[1]
        self.assertLess(open_handler.index('sayHello()'),
                        open_handler.index("pumpQueue()"))
        # A client_id is made once per message, never remade on resend:
        # one definition and one call site.
        self.assertEqual(self.js.count("makeClientId"), 2)
        self.assertIn("current.replay = true", self.js)
        # Replayed frames are not shown twice.
        self.assertIn("heardClientIds", self.js)
        self.assertIn("seenSayIds", self.js)
        self.assertIn("alreadyShown", self.js)
        # A second active call (1013) is not fought in a retry loop.
        self.assertIn("event.code === 1013 && !served", self.js)
        # A page that keeps trying says who is in the way.
        self.assertIn("scheduleReconnect(event.code === 1013)", self.js)

    def test_financial_times_look_phone_first_dark_mode(self):
        for colour in ("#fff1e5", "#33302e", "#990f3d", "#0d7680"):
            self.assertIn(colour, self.css)
        self.assertIn("Georgia", self.css)
        self.assertIn("serif", self.css)
        self.assertIn("prefers-color-scheme: dark", self.css)
        self.assertIn('[data-theme="dark"]', self.css)
        self.assertIn("color-scheme: dark", self.css)
        # Phone first: one column by default, wider layout after.
        self.assertIn("grid-template-columns: minmax(0, 1fr)", self.css)
        self.assertIn("@media (min-width: 52rem)", self.css)
        # Touch targets and a visible keyboard focus.
        self.assertIn("min-height: 44px", self.css)
        self.assertIn(":focus-visible", self.css)
        self.assertIn("position: sticky", self.css)

    def test_tokenator_theme_is_offered_beside_the_others(self):
        for theme in ("auto", "light", "dark"):
            self.assertIn(f'<option value="{theme}">', self.html)
            self.assertIn(f'"{theme}"', self.js)
        self.assertIn('<option value="tokenator" selected>', self.html)
        self.assertIn('data-theme="tokenator"', self.html)  # the default
        self.assertIn(':root[data-theme="tokenator"]', self.css)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_app_js_parses(self):
        result = subprocess.run(
            ["node", "--check", str(WEB / "app.js")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


@unittest.skipUnless(websockets is not None, "websockets package not installed")
class GatewayServeSmokeTest(unittest.IsolatedAsyncioTestCase):
    """Serve the real page folder; reconnect; restart; reconnect."""

    async def asyncSetUp(self):
        from switchboard.core import Switchboard
        from switchboard.gateway import Gateway
        from switchboard.lanes.fake import FakeWorkLane
        from switchboard.ledger import Ledger

        self._gateway_cls = Gateway
        self._switchboard_cls = Switchboard
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(str(Path(self.tmp.name) / "ledger.db"))
        self.pi = FakeWorkLane("pi", "Pi")
        core = Switchboard(self.ledger, {"pi": self.pi},
                           dispatch_delay=3600)
        # No web_root: the default switchboard/web folder, as served.
        self.gateway = Gateway(core, token=TOKEN, port=0)
        await self.gateway.start()
        self.port = self.gateway.effective_port

    async def asyncTearDown(self):
        await self.gateway.close()
        self.ledger.close()
        self.tmp.cleanup()

    async def http_get(self, path):
        def fetch():
            conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                              timeout=5)
            try:
                conn.request("GET", path)
                response = conn.getresponse()
                return (response.status, dict(response.getheaders()),
                        response.read())
            finally:
                conn.close()
        return await asyncio.to_thread(fetch)

    def connect(self):
        return websockets.connect(
            f"ws://127.0.0.1:{self.port}/ws",
            origin=f"http://127.0.0.1:{self.port}",
            subprotocols=["switchboard", TOKEN])

    async def recv_until(self, ws, predicate, limit=20):
        frames = []
        for _ in range(limit):
            frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
            frames.append(frame)
            if predicate(frame):
                return frames
        self.fail(f"no matching frame in {frames!r}")

    async def test_page_served_protocol_and_gateway_restart(self):
        # The page and its two files, byte for byte, with the CSP.
        for path, name, ctype in (("/", "index.html", "text/html"),
                                  ("/app.js", "app.js", "javascript"),
                                  ("/app.css", "app.css", "text/css")):
            status, headers, body = await self.http_get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(ctype, headers["Content-Type"])
            self.assertEqual(body, (WEB / name).read_bytes(), path)
            self.assertNotIn(TOKEN.encode(), body)
        _status, headers, _body = await self.http_get("/")
        self.assertIn("script-src 'self'",
                      headers["Content-Security-Policy"])

        message = {"type": "text", "text": "Pi, check the build",
                   "client_id": "page-smoke-1"}
        async with self.connect() as ws:
            self.assertEqual(ws.subprotocol, "switchboard")
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state")
            self.assertEqual([lane["id"] for lane in frames[-1]["lanes"]],
                             ["pi"])
            self.assertEqual(frames[-1]["tasks"], [])
            await ws.send(json.dumps({"type": "hello"}))
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state")
            self.assertEqual(frames[-1]["call"], "listening")
            await ws.send(json.dumps(message))
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state"
                and f["call"] == "listening" and f.get("tasks"))
            heard = [f for f in frames if f["type"] == "heard"]
            say = [f for f in frames if f["type"] == "say"]
            self.assertEqual(heard[0]["client_id"], "page-smoke-1")
            self.assertIn("task 1", say[0]["text"])
            self.assertEqual(len(frames[-1]["tasks"]), 1)
            await ws.send(json.dumps({"type": "stop"}))
            await self.recv_until(
                ws, lambda f: f["type"] == "state"
                and f["call"] == "listening")
        self.assertEqual(self.ledger.summary()["tasks"], 1)

        # Reconnect and resend the same client_id, as the page does
        # for an unanswered message: replay, no second task.
        async with self.connect() as ws:
            await self.recv_until(ws, lambda f: f["type"] == "state")
            await ws.send(json.dumps({"type": "hello"}))
            await self.recv_until(ws, lambda f: f["type"] == "state")
            await ws.send(json.dumps(message))
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state"
                and f["call"] == "listening" and f.get("tasks"))
            replayed = [f for f in frames if f["type"] == "say"]
            self.assertEqual(replayed, say)
        self.assertEqual(self.ledger.summary()["tasks"], 1)

        # Gateway restart on the same port: page and hello work, and
        # the open task is still reported from the ledger.
        await self.gateway.close()
        core = self._switchboard_cls(self.ledger, {"pi": self.pi},
                                     dispatch_delay=3600)
        self.gateway = self._gateway_cls(core, token=TOKEN, port=self.port)
        for attempt in range(50):
            try:
                await self.gateway.start()
                break
            except OSError:
                if attempt == 49:
                    raise
                await asyncio.sleep(0.1)
        status, _headers, body = await self.http_get("/")
        self.assertEqual(status, 200)
        self.assertEqual(body, (WEB / "index.html").read_bytes())
        async with self.connect() as ws:
            await ws.send(json.dumps({"type": "hello"}))
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state" and f.get("tasks"))
            self.assertEqual(len(frames[-1]["tasks"]), 1)
            self.assertEqual(frames[-1]["tasks"][0]["lane"], "pi")


if __name__ == "__main__":
    unittest.main()
