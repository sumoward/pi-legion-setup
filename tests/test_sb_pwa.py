"""SB-21 phone app: static receipts, no network.

The success criteria of the job, each with a test:

- No conversation is cached: sw.js is GET-only, stores page files
  only, and refuses the /ws socket before any caching.
- An update replaces the old page on next open: versioned cache,
  activate deletes older versions, skipWaiting and clients.claim.
- Offline shows a clear message: the offline listener in app.js and
  the plain fallback response in sw.js.

Plus the prompt: installable (manifest, standalone, runtime link,
registered worker), screen awake during a call (wake lock asked in
the tap, released in endCall, re-acquired when the page becomes
visible), and plain words when the switchboard cannot be reached.

Serving receipts call Gateway.static_file directly: no socket is
opened and no network is touched.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from switchboard.gateway import Gateway

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "switchboard" / "web"

NODE = shutil.which("node")


def read(name):
    return (WEB / name).read_text(encoding="utf-8")


class ManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read("manifest.webmanifest")
        cls.manifest = json.loads(cls.text)
        cls.css = read("app.css")

    def test_valid_json_with_required_fields(self):
        for field in ("name", "short_name", "start_url", "scope",
                      "display", "background_color", "theme_color"):
            self.assertIn(field, self.manifest, field)

    def test_start_url_and_scope_are_relative(self):
        for field in ("start_url", "scope"):
            value = self.manifest[field]
            self.assertTrue(value.startswith("./"), field)
            self.assertNotRegex(value, r"https?://", field)

    def test_standalone_display(self):
        self.assertEqual(self.manifest["display"], "standalone")

    def test_colors_come_from_the_page_palette(self):
        self.assertEqual(self.manifest["theme_color"], "#990f3d")
        self.assertIn("--claret: #990f3d", self.css)
        self.assertEqual(self.manifest["background_color"], "#fff1e5")
        self.assertIn("--paper: #fff1e5", self.css)

    def test_no_urls_in_the_manifest(self):
        self.assertNotRegex(self.text, r"https?://")


class ServiceWorkerTest(unittest.TestCase):
    def setUp(self):
        self.sw = read("sw.js")

    def test_versioned_cache(self):
        self.assertRegex(self.sw, r'VERSION\s*=\s*"switchboard-v\d+"')

    def test_page_files_only(self):
        for name in ("index.html", "app.js", "app.css", "audio.js",
                     "mic-worklet.js", "manifest.webmanifest"):
            self.assertIn(name, self.sw, name)
        # Nothing that could hold a conversation is ever stored.
        for banned in ("localStorage", "sessionStorage", "indexedDB",
                       "IDBKeyRange"):
            self.assertNotIn(banned, self.sw, banned)

    def test_get_only_and_the_socket_is_never_cached(self):
        self.assertIn('request.method !== "GET"', self.sw)
        self.assertIn('url.pathname === "/ws"', self.sw)
        # The socket is refused before respondWith can cache anything.
        self.assertLess(self.sw.index('url.pathname === "/ws"'),
                        self.sw.index("event.respondWith"))

    def test_network_first_with_a_cached_fallback(self):
        self.assertLess(self.sw.index("await fetch(request)"),
                        self.sw.index("caches.match(request"))
        # And when neither the network nor the cache can answer,
        # plain words say the switchboard cannot be reached.
        self.assertIn("the switchboard cannot be reached", self.sw)

    def test_update_replaces_the_old_page_on_next_open(self):
        self.assertIn("self.skipWaiting()", self.sw)
        self.assertIn("self.clients.claim()", self.sw)
        self.assertIn("keys.filter((key) => key !== VERSION)", self.sw)
        self.assertIn("caches.delete(key)", self.sw)

    def test_no_secrets_or_urls_in_the_worker(self):
        self.assertNotRegex(self.sw, r"https?://")
        self.assertNotIn("token", self.sw.lower())


class PageAppTest(unittest.TestCase):
    def setUp(self):
        self.app = read("app.js")
        self.html = read("index.html")

    def test_service_worker_registered(self):
        self.assertIn('navigator.serviceWorker.register("sw.js")', self.app)

    def test_manifest_link_added_at_runtime(self):
        self.assertIn('link.rel = "manifest"', self.app)
        self.assertIn('link.href = "manifest.webmanifest"', self.app)

    def test_wake_lock_held_during_the_call(self):
        self.assertIn('"wakeLock" in navigator', self.app)
        self.assertIn('navigator.wakeLock.request("screen")', self.app)
        # Asked inside the tap (fire and forget, so the tap stays
        # synchronous) and released when the call ends.
        tap = self.app.split('callButton.addEventListener("click"', 1)[1]
        tap = tap.split("\n});", 1)[0]
        self.assertIn("requestWakeLock();", tap)
        end = self.app.index("async function endCall")
        self.assertIn("releaseWakeLock();", self.app[end:end + 800])
        # Re-acquired when the page becomes visible mid-call.
        self.assertIn("if (callActive) requestWakeLock();", self.app)

    def test_offline_says_plain_words(self):
        self.assertIn('window.addEventListener("offline"', self.app)
        self.assertIn("the switchboard cannot be reached", self.app)

    def test_theme_color_meta_for_standalone_display(self):
        self.assertIn('<meta name="theme-color" content="#990f3d">',
                      self.html)


class ServeTest(unittest.TestCase):
    """Gateway.static_file without a socket: no network involved."""

    def setUp(self):
        self.gateway = Gateway.__new__(Gateway)
        self.gateway.web_root = WEB

    def test_manifest_served_as_manifest_json(self):
        status, ctype, body = self.gateway.static_file("/manifest.webmanifest")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "application/manifest+json")
        json.loads(body.decode("utf-8"))

    def test_sw_served_as_javascript(self):
        status, ctype, _body = self.gateway.static_file("/sw.js")
        self.assertEqual(status, 200)
        self.assertIn("text/javascript", ctype)

    def test_traversal_is_refused(self):
        for path in ("/../ledger.py", "/..%2fledger.py", "/./../gateway.py"):
            status, _ctype, _body = self.gateway.static_file(path)
            self.assertEqual(status, 404, path)


@unittest.skipUnless(NODE is not None, "node is not installed")
class ParseTest(unittest.TestCase):
    def test_scripts_parse(self):
        for name in ("sw.js", "app.js"):
            proc = subprocess.run(
                [NODE, "--check", str(WEB / name)],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0,
                             f"{name}: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()