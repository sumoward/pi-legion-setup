import json, sys, threading, unittest, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import voice


class FakeWhisper(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({'status': 'ok', 'loaded': True, 'device': 'cpu'}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length)
        assert b'RIFF' in raw  # wav forwarded in multipart
        body = json.dumps({'text': ' Lead, check status. '}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class T(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), FakeWhisper)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.old = voice.WHISPER_PORTS
        voice.WHISPER_PORTS = (self.port,)

    def tearDown(self):
        voice.WHISPER_PORTS = self.old
        self.srv.shutdown()

    def test_status_and_transcribe(self):
        st = voice.whisper_status()
        self.assertEqual(st, [{'port': self.port, 'ok': True, 'device': 'cpu'}])
        text, port = voice.transcribe(b'RIFF' + b'\x00' * 100)
        self.assertEqual((text, port), ('Lead, check status.', self.port))

    def test_transcribe_unreachable(self):
        voice.WHISPER_PORTS = (1,)
        with self.assertRaises(RuntimeError):
            voice.transcribe(b'RIFF' + b'\x00' * 10)

    def test_dispatch_dry_run_and_validation(self):
        out = voice.dispatch(' hello swarm ', 'lead', dry_run=True)
        self.assertTrue(out['dry_run'])
        self.assertEqual(out['text'], 'hello swarm')
        with self.assertRaises(ValueError):
            voice.dispatch('x', 'nobody', dry_run=True)
        with self.assertRaises(ValueError):
            voice.dispatch('  ', 'lead', dry_run=True)

    def test_page_labels_fallback(self):
        self.assertIn('Win+H', voice.PAGE)
        self.assertIn('getUserMedia', voice.PAGE)
        self.assertIn('outside the Muse frame', voice.PAGE)


if __name__ == '__main__':
    unittest.main()
