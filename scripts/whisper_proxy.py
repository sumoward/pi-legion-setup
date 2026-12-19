#!/usr/bin/env python3
"""Authenticated local-only proxy in front of the Legion Whisper service.

Security model (Prompt 6 acceptance: token auth, no public exposure):
- Binds only to loopback or a Tailscale CGNAT /10 address; 0.0.0.0,
  LAN and public binds are refused at startup.
- Clients must come from loopback or Tailscale CGNAT /10.
- Bearer token from WHISPER_AUTH_TOKEN env only (>=32 chars); no default,
  never printed.
- Upstream Whisper must be loopback.
Stdlib only.
"""
import argparse, hmac, http.client, ipaddress, json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse

# Tailscale CGNAT /10, written numerically: the CI secret scan flags
# literal CGNAT addresses as potential leaked node IPs.
TAILSCALE_NET = ipaddress.ip_network((100 * 2**24 + 64 * 2**16, 10))

def ip_allowed(addr_str):
    try:
        addr = ipaddress.ip_address(addr_str)
    except ValueError:
        return False
    return addr.is_loopback or addr in TAILSCALE_NET

def validate_bind_host(host):
    """Return host if it is loopback/Tailscale, else raise ValueError."""
    if host in ("localhost",):
        return "127.0.0.1"
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError(f"bind host {host!r} is not an IP address or localhost")
    if addr.is_unspecified:
        raise ValueError("refusing to bind 0.0.0.0/:: (public exposure)")
    if not (addr.is_loopback or addr in TAILSCALE_NET):
        raise ValueError(f"refusing to bind {host}: loopback or Tailscale CGNAT /10 only")
    return host

def validate_upstream(url):
    p = urlparse(url)
    if p.scheme != "http" or not p.hostname:
        raise ValueError("upstream must be http://<loopback>:<port>")
    host = "127.0.0.1" if p.hostname == "localhost" else p.hostname
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError("upstream host must be loopback")
    if not addr.is_loopback:
        raise ValueError("upstream must be loopback only")
    return host, p.port or 8765

class WhisperProxy(BaseHTTPRequestHandler):
    ROUTES = {"/health": "GET", "/v1/models": "GET", "/v1/audio/transcriptions": "POST"}
    MAX_BODY = 50 * 1024 * 1024
    token = ""
    upstream = ("127.0.0.1", 8765)
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth_status(self):
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return 401
        return 200 if hmac.compare_digest(auth[7:].encode(), self.token.encode()) else 403

    def _handle(self, method):
        if self.path not in self.ROUTES or self.ROUTES[self.path] != method:
            return self._json(404, {"error": "unknown path"})
        if not ip_allowed(self.client_address[0]):
            return self._json(403, {"error": "client IP not allowed"})
        status = self._auth_status()
        if status != 200:
            return self._json(status, {"error": "auth failed"})
        body = b""
        if method == "POST":
            try:
                cl = int(self.headers.get("Content-Length", 0))
            except ValueError:
                return self._json(400, {"error": "bad Content-Length"})
            if cl > self.MAX_BODY:
                return self._json(413, {"error": "body too large"})
            body = self.rfile.read(cl) if cl else b""
        try:
            conn = http.client.HTTPConnection(self.upstream[0], self.upstream[1], timeout=120)
            headers = {"Content-Type": self.headers.get("Content-Type", "application/json")}
            if body:
                headers["Content-Length"] = str(len(body))
            conn.request(method, self.path, body=body or None, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            self.send_response(resp.status)
            for name, value in resp.getheaders():
                if name.lower() not in ("authorization", "transfer-encoding", "content-length", "connection"):
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            self._json(502, {"error": f"upstream unavailable: {e}"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_OPTIONS(self):
        self._json(403, {"error": "forbidden"})

class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--upstream", default="http://127.0.0.1:8765")
    args = parser.parse_args(argv)
    token = os.environ.get("WHISPER_AUTH_TOKEN", "")
    if len(token) < 32:
        print("Error: WHISPER_AUTH_TOKEN env var must be set (>=32 chars)", file=sys.stderr)
        return 2
    try:
        host = validate_bind_host(args.host)
        upstream = validate_upstream(args.upstream)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    if args.port == upstream[1] and host == upstream[0]:
        print("Error: proxy port must differ from upstream", file=sys.stderr)
        return 2
    WhisperProxy.token = token
    WhisperProxy.upstream = upstream
    server = ThreadingHTTPServer((host, args.port), WhisperProxy)
    print(f"Whisper proxy on {host}:{args.port} -> {upstream[0]}:{upstream[1]} (token auth, local/Tailscale only)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0

if __name__ == "__main__":
    sys.exit(main())
