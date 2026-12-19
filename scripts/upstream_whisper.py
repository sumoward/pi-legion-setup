#!/usr/bin/env python3
"""Fake upstream Whisper service for testing proxy (Python stdlib only)."""

import http.server, json, socketserver


class UpstreamHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # Suppress logging
    
    def do_GET(self):
        if self.path == '/health':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'status': 'ok'}).encode())
        elif self.path.startswith('/v1/'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'models': ['whisper-base'] if '/models' in self.path else []
            }).encode())
        else:
            self.send_response(404)
            self.end_headers()
    
    def do_POST(self):
        if self.path == '/v1/audio/transcriptions':
            length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(length) if length else b''
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'text': f"Transcribed: {body[:50].decode()}"
            }).encode())
        else:
            self.send_response(404)
            self.end_headers()


class ReuseAddrTCP(socketserver.TCPServer):
    allow_reuse_address = True


def main():
    port = int(__import__('os').environ.get('UPSTREAM_PORT', 8765))
    server = ReuseAddrTCP(('127.0.0.1', port), UpstreamHandler)
    print(f"Upstream on {port}")
    server.serve_forever()


if __name__ == '__main__':
    main()
