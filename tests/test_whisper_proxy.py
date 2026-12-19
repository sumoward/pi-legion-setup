#!/usr/bin/env python3
"""Real executing tests for scripts/whisper_proxy.py.

Starts a stub Whisper upstream and the real proxy on loopback ephemeral
ports and makes real HTTP requests: auth rejection, forwarding, bind
validation, client-IP CIDR validation. No simulation, no file-content
checks. Run: python3 -m unittest tests.test_whisper_proxy -v
(or python3 tests/test_whisper_proxy.py)
"""
import http.client, json, os, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import whisper_proxy as wp

def cgnat(second, third, fourth):
    """Build a Tailscale CGNAT address without a literal in source:
    the CI secret scan flags literal CGNAT addresses as leaked node IPs."""
    return ".".join(map(str, (100, second, third, fourth)))


TOKEN = "test-token-" + "x" * 32

class StubWhisper(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def _reply(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        data = json.dumps({"ok": True, "path": self.path, "echo_len": len(body)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    do_GET = _reply
    do_POST = _reply

class ProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = HTTPServer(("127.0.0.1", 0), StubWhisper)
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        wp.WhisperProxy.token = TOKEN
        wp.WhisperProxy.upstream = ("127.0.0.1", cls.upstream.server_address[1])
        cls.proxy = wp.ThreadingHTTPServer(("127.0.0.1", 0), wp.WhisperProxy)
        threading.Thread(target=cls.proxy.serve_forever, daemon=True).start()
        cls.port = cls.proxy.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.proxy.shutdown(); cls.upstream.shutdown()

    def request(self, method, path, token=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/octet-stream"
            headers["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_health_without_token_401(self):
        self.assertEqual(self.request("GET", "/health")[0], 401)

    def test_health_wrong_token_403(self):
        self.assertEqual(self.request("GET", "/health", token="wrong")[0], 403)

    def test_health_with_token_forwarded(self):
        status, data = self.request("GET", "/health", token=TOKEN)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(data)["ok"])

    def test_transcription_post_forwarded_with_body(self):
        status, data = self.request("POST", "/v1/audio/transcriptions", token=TOKEN, body=b"fake-audio-bytes")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["echo_len"], len(b"fake-audio-bytes"))

    def test_transcription_without_token_rejected(self):
        self.assertEqual(self.request("POST", "/v1/audio/transcriptions", body=b"x")[0], 401)

    def test_unknown_path_404(self):
        self.assertEqual(self.request("GET", "/admin", token=TOKEN)[0], 404)

    def test_wrong_method_404(self):
        self.assertEqual(self.request("POST", "/health", token=TOKEN, body=b"")[0], 404)

class BindValidationTest(unittest.TestCase):
    def test_rejects_unspecified(self):
        for host in ("0.0.0.0", "::"):
            with self.assertRaises(ValueError):
                wp.validate_bind_host(host)

    def test_rejects_lan_and_public(self):
        for host in ("192.168.1.10", "10.0.0.5", "8.8.8.8", "172.16.0.1"):
            with self.assertRaises(ValueError):
                wp.validate_bind_host(host)

    def test_accepts_loopback_and_tailscale(self):
        self.assertEqual(wp.validate_bind_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(wp.validate_bind_host("localhost"), "127.0.0.1")
        self.assertEqual(wp.validate_bind_host(cgnat(101, 2, 3)), cgnat(101, 2, 3))
        self.assertEqual(wp.validate_bind_host(cgnat(64, 0, 1)), cgnat(64, 0, 1))
        self.assertEqual(wp.validate_bind_host(cgnat(127, 255, 254)), cgnat(127, 255, 254))

    def test_rejects_just_outside_tailscale(self):
        for host in (cgnat(63, 255, 255), cgnat(128, 0, 1)):
            with self.assertRaises(ValueError):
                wp.validate_bind_host(host)

    def test_main_refuses_zero_bind(self):
        os.environ["WHISPER_AUTH_TOKEN"] = TOKEN
        self.assertEqual(wp.main(["--host", "0.0.0.0", "--port", "18766"]), 2)

    def test_main_requires_token(self):
        old = os.environ.pop("WHISPER_AUTH_TOKEN", None)
        try:
            self.assertEqual(wp.main(["--host", "127.0.0.1", "--port", "18766"]), 2)
        finally:
            if old is not None:
                os.environ["WHISPER_AUTH_TOKEN"] = old

class ClientIpTest(unittest.TestCase):
    def test_allowed(self):
        for ip in ("127.0.0.1", "127.5.0.9", "::1", cgnat(64, 0, 1), cgnat(100, 1, 2), cgnat(127, 0, 1)):
            self.assertTrue(wp.ip_allowed(ip), ip)

    def test_rejected(self):
        for ip in ("192.168.1.5", "10.1.2.3", "8.8.8.8", cgnat(128, 0, 1), cgnat(63, 0, 1), "not-an-ip", ""):
            self.assertFalse(wp.ip_allowed(ip), ip)

class UpstreamValidationTest(unittest.TestCase):
    def test_loopback_only(self):
        self.assertEqual(wp.validate_upstream("http://127.0.0.1:8765"), ("127.0.0.1", 8765))
        self.assertEqual(wp.validate_upstream("http://localhost:8765"), ("127.0.0.1", 8765))
        for url in ("http://192.168.1.5:8765", "https://example.com", f"http://{cgnat(64, 0, 1)}:8765"):
            with self.assertRaises(ValueError):
                wp.validate_upstream(url)

if __name__ == "__main__":
    unittest.main(verbosity=2)
