from unittest import mock
import json, socket, sys, threading, types, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
sys.modules.setdefault('history', types.SimpleNamespace(data=lambda *a: {}))
import server
import voice


def proc(stdout='', returncode=0, stderr=''):
    return types.SimpleNamespace(stdout=stdout, stderr=stderr,
                                 returncode=returncode)


HERDR_WS = json.dumps({'result': {'workspaces': [
    {'workspace_id': 'w1', 'label': '~', 'focused': False},
    {'workspace_id': 'w3', 'label': 'pi-swarm', 'focused': True}]}})
HERDR_PANES = json.dumps({'result': {'panes': [
    {'pane_id': 'w1:p1', 'workspace_id': 'w1', 'label': 'lead'},
    {'pane_id': 'w3:p1', 'workspace_id': 'w3', 'label': 'lead'},
    {'pane_id': 'w3:p2', 'workspace_id': 'w3', 'label': 'worker1'},
    {'pane_id': 'w3:p4', 'workspace_id': 'w3', 'label': 'shell'},
    {'pane_id': 'w3:p5', 'workspace_id': 'w3', 'label': 'worker3'}]}})
TMUX_PANES = '%1|lead|pi\n%2|worker1|pi\n%4|shell|bash\n%5|worker3|pi\n'


class FakeRunner:
    """Stand-in for voice._run recording every command."""
    def __init__(self, herdr=True, herdr_panes=HERDR_PANES, tmux=True):
        self.calls = []
        self.herdr, self.herdr_panes, self.tmux = herdr, herdr_panes, tmux

    def __call__(self, cmd, timeout=30):
        self.calls.append(cmd)
        if cmd[1:3] == ['workspace', 'list']:
            return proc(HERDR_WS) if self.herdr else proc('', 1, 'no server')
        if cmd[1:3] == ['pane', 'list']:
            return proc(self.herdr_panes)
        if cmd[0] == 'tmux' and cmd[1] == 'list-panes':
            return proc(TMUX_PANES) if self.tmux else proc('', 1, 'no session')
        return proc('ok')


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

    def with_runner(self, runner):
        old = voice._run
        voice._run = runner
        self.addCleanup(setattr, voice, '_run', old)
        return runner

    def test_dispatch_dry_run_and_validation(self):
        self.with_runner(FakeRunner())
        out = voice.dispatch(' hello swarm ', 'lead', dry_run=True)
        self.assertTrue(out['dry_run'])
        self.assertEqual(out['text'], 'hello swarm')
        self.assertEqual((out['backend'], out['pane_id']), ('herdr', 'w3:p1'))
        with self.assertRaises(ValueError):
            voice.dispatch('x', 'nobody', dry_run=True)
        with self.assertRaises(ValueError):
            voice.dispatch('  ', 'lead', dry_run=True)

    def test_dispatch_herdr_preferred_over_tmux(self):
        # Identically named lead panes in both backends: Herdr wins.
        runner = self.with_runner(FakeRunner())
        sent = []
        old = voice._herdr_send_input
        voice._herdr_send_input = lambda pane, text: sent.append((pane, text))
        self.addCleanup(setattr, voice, '_herdr_send_input', old)
        # Standalone global flag: must travel as structured text field,
        # never as a CLI argument Herdr would parse as its own option.
        out = voice.dispatch('--session', 'lead')
        self.assertEqual((out['backend'], out['pane_id']), ('herdr', 'w3:p1'))
        self.assertEqual(sent, [('w3:p1', '--session')])
        self.assertFalse(any(c[0] == 'tmux' for c in runner.calls))
        self.assertFalse(any('send-text' in c for c in runner.calls))

    def test_dispatch_tmux_fallback_when_herdr_unavailable(self):
        runner = self.with_runner(FakeRunner(herdr=False))
        out = voice.dispatch('- Check status', 'worker1')
        self.assertEqual((out['backend'], out['pane_id']), ('tmux', '%2'))
        send = [c for c in runner.calls if c[:2] == ['tmux', 'send-keys']
                and '-l' in c]
        self.assertEqual(send[0][-4:], ['%2', '-l', '--', '- Check status'])

    def test_tmux_fallback_uses_configured_session(self):
        import os
        old = os.environ.get('PI_TMUX_SESSION')
        os.environ['PI_TMUX_SESSION'] = 'pi-fresh'
        self.addCleanup(
            lambda: os.environ.pop('PI_TMUX_SESSION', None)
            if old is None else os.environ.__setitem__(
                'PI_TMUX_SESSION', old))
        runner = self.with_runner(FakeRunner(herdr=False))
        out = voice.dispatch('hello', 'lead', dry_run=True)
        self.assertEqual(out['workspace_id'], 'pi-fresh:wall')
        listed = [c for c in runner.calls if c[:2] == ['tmux', 'list-panes']]
        self.assertIn('pi-fresh:wall', listed[0])

    def test_dispatch_no_tmux_fallback_when_herdr_pane_missing(self):
        # pi-swarm workspace exists but has no worker2: error, no tmux.
        runner = self.with_runner(FakeRunner())
        with self.assertRaises(RuntimeError):
            voice.dispatch('hello', 'worker2')
        self.assertFalse(any(c[0] == 'tmux' for c in runner.calls))

    def test_herdr_socket_path_selection(self):
        import os
        keys = ('HERDR_SOCKET_PATH', 'HERDR_SESSION',
                'HERDR_CONFIG_PATH', 'XDG_CONFIG_HOME')
        saved = {k: os.environ.get(k) for k in keys}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        for k in keys:
            os.environ.pop(k, None)
        # CLI status unavailable: reconstruct like the CLI does.
        self.with_runner(lambda cmd, timeout=30: proc('', 1, 'down'))
        # Named session socket, config file elsewhere must not move it.
        os.environ['HERDR_SESSION'] = 'view-wall'
        os.environ['HERDR_CONFIG_PATH'] = '/elsewhere/herdr.toml'
        self.assertTrue(voice._herdr_socket_path().endswith(
            '/.config/herdr/sessions/view-wall/herdr.sock'))
        # XDG_CONFIG_HOME moves the base.
        os.environ['XDG_CONFIG_HOME'] = '/xdg'
        self.assertEqual(voice._herdr_socket_path(),
                         '/xdg/herdr/sessions/view-wall/herdr.sock')
        # Explicit socket override wins over session and XDG.
        os.environ['HERDR_SOCKET_PATH'] = '/run/custom.sock'
        self.assertEqual(voice._herdr_socket_path(), '/run/custom.sock')
        # Socket reported by the CLI is trusted over reconstruction.
        os.environ.pop('HERDR_SOCKET_PATH')
        self.with_runner(lambda cmd, timeout=30: proc(
            'server:\n  socket: /reported/herdr.sock\n'))
        self.assertEqual(voice._herdr_socket_path(),
                         '/reported/herdr.sock')

    def test_dispatch_worker3_target(self):
        # lead+3 layout: worker3 is a dispatch target in both backends.
        self.assertEqual(voice.TARGETS,
                         ('lead', 'worker1', 'worker2', 'worker3', 'shell'))
        self.with_runner(FakeRunner())
        out = voice.dispatch('hello worker3', 'worker3', dry_run=True)
        self.assertEqual((out['backend'], out['pane_id']),
                         ('herdr', 'w3:p5'))
        self.with_runner(FakeRunner(herdr=False))
        out = voice.dispatch('hello worker3', 'worker3', dry_run=True)
        self.assertEqual((out['backend'], out['pane_id']), ('tmux', '%5'))

    def test_tmux_launcher_provisions_worker3(self):
        # The tmux fallback must actually create the worker3 pane the
        # voice page offers (Devin PR #56): default WORKER_COUNT=3.
        script = (Path(__file__).parents[1] / 'wsl' / 'pi-swarm.sh').read_text()
        create = script.split('create_wall_session()', 1)[1].split(
            'respawn_wall_in_place()', 1)[0]
        self.assertIn('WORKER_COUNT" -ge 3', create)
        self.assertIn('@pi_role "worker3"', create)
        self.assertIn('pane_launch_cmd worker3', create)
        self.assertIn('PI_WORKER3_MODEL:-$m_w2', create)
        self.assertIn('wall_reset_model worker3', script)
        autostart = (Path(__file__).parents[1] / 'scripts'
                     / 'legion-autostart.ps1').read_text()
        self.assertIn("PI_WORKER3_MODEL='@BACKEND_MODEL@'", autostart)

    def test_page_labels_fallback(self):
        self.assertIn('Win+H', voice.PAGE)
        self.assertIn('getUserMedia', voice.PAGE)
        self.assertIn('outside the Muse frame', voice.PAGE)
        for target in voice.TARGETS:
            if target == voice.DEFAULT_TARGET:
                self.assertIn(f'<option selected>{target}</option>', voice.PAGE)
            else:
                self.assertIn(f'<option>{target}</option>', voice.PAGE)


    def test_page_feedback_log_and_confirmation(self):
        # Brian 2026-12-22: send gave no visible return. Page must keep
        # a persistent confirmation + timestamped log, default worker3,
        # and say honestly that replies land in the pane, not here.
        self.assertEqual(voice.DEFAULT_TARGET, 'worker3')
        import inspect
        self.assertIsNone(
            inspect.signature(voice.dispatch).parameters['target'].default)
        for needle in ('id=confirm', 'id=log', 'Activity log',
                       'Recording on', 'Recording off.',
                       'Transcribing locally', 'Transcript ready',
                       'Sending', '✓ Sent to', 'Send failed:',
                       'does not receive replies',
                       "'recording'", "setState('idle')",
                       "'sent'", "'failed'", 'stamp()'):
            self.assertIn(needle, voice.PAGE, needle)

    def test_default_target_falls_back_without_worker3(self):
        with mock.patch.object(voice, 'available_targets',
                               return_value=['lead', 'worker1', 'worker2']):
            self.assertEqual(voice.default_target(), 'lead')
        with mock.patch.object(voice, 'available_targets',
                               return_value=['lead', 'worker3']):
            self.assertEqual(voice.default_target(), 'worker3')
        with mock.patch.object(voice, 'available_targets', return_value=['shell']):
            self.assertIsNone(voice.default_target())
            with self.assertRaises(ValueError):
                voice.dispatch('hello', dry_run=True)
        self.assertIn("if(!dry){$('confirm')", voice.PAGE)

    def test_page_new_project_confirms_and_logs_the_lead_reset(self):
        for text in ('id=new-project', '>New Project</button>',
                     "window.confirm('Start a new Pi conversation in the lead pane?",
                     "fetch('/api/voice/new-project',{method:'POST',headers:{'Content-Type':'application/json'}})",
                     "say('Requesting a fresh lead context", "say(msg,false,'sent')",
                     "say('New Project failed:"):
            self.assertIn(text, voice.PAGE)

    def test_page_live_panes_expand_and_stack_on_small_screens(self):
        for text in ('name=viewport', '<main class=panes>', '<label for=text>Transcript',
                     'aria-labelledby=activity-heading', 'height:clamp(250px,40vh,440px)',
                     'grid-template-columns:minmax(0,3fr) minmax(0,2fr)',
                     '@media(max-width:760px)', 'grid-template-columns:minmax(0,1fr)'):
            self.assertIn(text, voice.PAGE)

class ServerGuard(unittest.TestCase):
    def serve(self, host):
        srv = ThreadingHTTPServer(
            ('127.0.0.1', 0),
            server.make_handler('s', 'q', host=host))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def post(self, port, path, body=b'{}'):
        req = urllib.request.Request(
            f'http://127.0.0.1:{port}{path}', data=body, method='POST',
            headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def raw_request(self, port, request_line, *headers, body=b''):
        head = '\r\n'.join((request_line, *headers, 'Connection: close', '', ''))
        with socket.create_connection(('127.0.0.1', port), timeout=5) as s:
            s.sendall(head.encode() + body)
            # Headers and body can arrive separately: read until close.
            return b''.join(iter(lambda: s.recv(4096), b'')).decode(errors='replace')

    def raw_post(self, port, content_length):
        with socket.create_connection(('127.0.0.1', port), timeout=5) as s:
            s.sendall((f'POST /api/voice/dispatch HTTP/1.1\r\n'
                       f'Host: 127.0.0.1\r\n'
                       f'Content-Length: {content_length}\r\n'
                       f'Connection: close\r\n\r\n').encode())
            data = b''
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
            return data.decode(errors='replace')

    def test_voice_post_refused_on_non_loopback_bind(self):
        port = self.serve('0.0.0.0')
        for path in ('/api/voice/dispatch', '/api/voice/transcribe'):
            status, body = self.post(port, path)
            self.assertEqual(status, 403, path)
            self.assertIn('loopback-only', body['error'])

    def test_voice_post_allowed_on_loopback_bind(self):
        old = voice._run
        voice._run = FakeRunner()
        self.addCleanup(setattr, voice, '_run', old)
        port = self.serve('127.0.0.1')
        status, body = self.post(
            port, '/api/voice/dispatch',
            json.dumps({'text': 'hi', 'target': 'lead',
                        'dry_run': True}).encode())
        self.assertEqual(status, 200)
        self.assertEqual(body['backend'], 'herdr')

    def test_new_project_sends_new_only_to_lead(self):
        runner = FakeRunner()
        connection = mock.MagicMock()
        connection.__enter__.return_value.recv.return_value = b'{"result":{}}\n'
        herdr_socket = mock.Mock(AF_UNIX=socket.AF_UNIX, SOCK_STREAM=socket.SOCK_STREAM)
        herdr_socket.socket.return_value = connection
        with mock.patch.object(voice, '_run', runner), mock.patch.object(
            voice, '_herdr_socket_path', return_value='/fake/herdr.sock'
        ), mock.patch.object(voice, 'socket', herdr_socket):
            status, body = self.post(self.serve('127.0.0.1'), '/api/voice/new-project',
                                     b'{"target":"worker3","text":"ignored"}')
        self.assertEqual(status, 200)
        self.assertEqual((body['target'], body['pane_id']), ('lead', 'w3:p1'))
        send = connection.__enter__.return_value.sendall
        requests = [json.loads(call.args[0]) for call in send.call_args_list]
        self.assertEqual([(req['method'], req['params']) for req in requests], [
            ('pane.send_input', {'pane_id': 'w3:p1', 'text': '', 'keys': ['ctrl+a', 'ctrl+k']}),
            ('pane.send_input', {'pane_id': 'w3:p1', 'text': '/new', 'keys': ['enter']}),
        ])

    def test_new_project_clears_tmux_draft_before_submitting_new(self):
        runner = FakeRunner(herdr=False)
        with mock.patch.object(voice, '_run', runner):
            status, body = self.post(self.serve('127.0.0.1'), '/api/voice/new-project')
        self.assertEqual(status, 200)
        self.assertEqual((body['target'], body['pane_id']), ('lead', '%1'))
        send = [cmd for cmd in runner.calls if cmd[:2] == ['tmux', 'send-keys']]
        self.assertEqual(send, [
            ['tmux', 'send-keys', '-t', '%1', 'C-a', 'C-k'],
            ['tmux', 'send-keys', '-t', '%1', '-l', '--', '/new'],
            ['tmux', 'send-keys', '-t', '%1', 'Enter'],
        ])

    def test_new_project_does_not_submit_if_clear_fails(self):
        with mock.patch.object(voice, '_run', FakeRunner()), mock.patch.object(
            voice, '_herdr_send_input', side_effect=RuntimeError('could not clear draft')
        ) as send:
            status, body = self.post(self.serve('127.0.0.1'), '/api/voice/new-project')
        self.assertEqual(status, 400)
        self.assertIn('could not clear draft', body['error'])
        send.assert_called_once_with('w3:p1', '', keys=('ctrl+a', 'ctrl+k'))

    def test_new_project_refuses_remote_requests_and_missing_lead(self):
        runner = FakeRunner(herdr_panes=json.dumps({'result': {'panes': []}}))
        with mock.patch.object(voice, '_run', runner), mock.patch.object(voice, '_herdr_send_input') as send:
            path = '/api/voice/new-project'
            status, body = self.post(self.serve('0.0.0.0'), path)
            self.assertEqual(status, 403)
            self.assertIn('loopback-only', body['error'])
            status, body = self.post(self.serve('127.0.0.1'), path)
        self.assertEqual(status, 400)
        self.assertIn("no 'lead' pane", body['error'])
        send.assert_not_called()

    def test_new_project_refuses_form_posts(self):
        port = self.serve('127.0.0.1')
        req = urllib.request.Request(f'http://127.0.0.1:{port}/api/voice/new-project',
                                     data=b'', method='POST')
        with mock.patch.object(voice, 'reset_lead') as send:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(req, timeout=5)
        self.assertEqual(error.exception.code, 415)
        error.exception.close()
        send.assert_not_called()

    def test_negative_and_invalid_content_length_rejected(self):
        port = self.serve('127.0.0.1')
        for bad in ('-1', '-99999999', 'banana'):
            resp = self.raw_post(port, bad)
            self.assertIn(' 400 ', resp.splitlines()[0], bad)
            self.assertIn('invalid Content-Length', resp)

    def test_oversize_content_length_rejected(self):
        port = self.serve('127.0.0.1')
        resp = self.raw_post(port, str(voice.MAX_AUDIO_BYTES + 1))
        self.assertIn(' 413 ', resp.splitlines()[0])

    def test_dns_rebinding_host_rejected_on_get_and_post(self):
        port = self.serve('127.0.0.1')
        resp = self.raw_request(port, 'GET /api/health HTTP/1.1', 'Host: evil.example')
        self.assertIn(' 403 ', resp.splitlines()[0])
        self.assertIn('host not allowed', resp)

        with mock.patch.object(voice, 'dispatch') as dispatch_mock:
            body = b'{"text":"pwn","target":"lead"}'
            resp = self.raw_request(
                port, 'POST /api/voice/dispatch HTTP/1.1',
                f'Host: attacker.example:{port}', 'Content-Type: application/json',
                f'Content-Length: {len(body)}', body=body)
        self.assertIn(' 403 ', resp.splitlines()[0])
        self.assertIn('host not allowed', resp)
        dispatch_mock.assert_not_called()

    def test_voice_dispatch_rejects_non_json_content_types(self):
        port = self.serve('127.0.0.1')
        payload = b'{"text":"hi","target":"lead"}'
        for ctype in ('text/plain', 'application/x-www-form-urlencoded', 'multipart/form-data'):
            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/voice/dispatch',
                data=payload, method='POST',
                headers={'Content-Type': ctype})
            with mock.patch.object(voice, 'dispatch') as dispatch_mock:
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(req, timeout=5)
                body = json.loads(err.exception.read())
                err.exception.close()
            self.assertEqual(err.exception.code, 415, ctype)
            self.assertIn('application/json', body['error'])
            dispatch_mock.assert_not_called()

    def test_voice_transcribe_enforces_audio_content_type(self):
        port = self.serve('127.0.0.1')
        for bad_ctype in ('text/plain', 'application/x-www-form-urlencoded', 'application/json'):
            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/voice/transcribe',
                data=b'RIFF', method='POST',
                headers={'Content-Type': bad_ctype})
            with mock.patch.object(voice, 'transcribe') as tr_mock:
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(req, timeout=5)
                err.exception.close()
            self.assertEqual(err.exception.code, 415, bad_ctype)
            tr_mock.assert_not_called()

        for good_ctype in ('audio/wav', 'application/octet-stream'):
            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/voice/transcribe',
                data=b'RIFF', method='POST',
                headers={'Content-Type': good_ctype})
            with mock.patch.object(voice, 'transcribe', return_value=('hello', 8765)):
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertEqual(r.status, 200, good_ctype)
                    self.assertEqual(json.loads(r.read()), {'text': 'hello', 'port': 8765})

    def test_voice_post_origin_validation(self):
        port = self.serve('127.0.0.1')
        bad_origins = (
            'https://evil.example',
            'null',
            f'http://127.0.0.1:{port + 1}',
            'http://evil.example:8790',
            f'http://127.0.0.1:{port}/extra',
        )
        for origin in bad_origins:
            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/voice/dispatch',
                data=b'{"text":"hi","target":"lead"}', method='POST',
                headers={'Content-Type': 'application/json', 'Origin': origin})
            with mock.patch.object(voice, 'dispatch') as dispatch_mock:
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(req, timeout=5)
                body = json.loads(err.exception.read())
                err.exception.close()
            self.assertEqual(err.exception.code, 403, origin)
            self.assertIn('origin not allowed', body['error'])
            dispatch_mock.assert_not_called()

        # Same-origin loopback with matching port succeeds.
        old = voice._run
        voice._run = FakeRunner()
        self.addCleanup(setattr, voice, '_run', old)
        req = urllib.request.Request(
            f'http://127.0.0.1:{port}/api/voice/dispatch',
            data=json.dumps({'text': 'hi', 'target': 'lead', 'dry_run': True}).encode(),
            method='POST',
            headers={'Content-Type': 'application/json', 'Origin': f'http://localhost:{port}'})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(json.loads(r.read())['backend'], 'herdr')

    def status_of(self, port, request_line, *headers):
        return int(self.raw_request(port, request_line, *headers).split()[1])

    def test_host_header_forms(self):
        port = self.serve('127.0.0.1')
        line = 'GET /api/health HTTP/1.1'
        for good in ('127.0.0.1', f'127.0.0.1:{port}', 'LocalHost:8790', '[::1]', f'[::1]:{port}'):
            self.assertEqual(self.status_of(port, line, f'Host: {good}'), 200, good)
        for bad in ('', '::1', '[::1', '[::1]x', '127.0.0.1:', 'localhost:x',
                    'localhost.evil.example', 'evil@localhost', '192.168.50.7'):
            self.assertEqual(self.status_of(port, line, f'Host: {bad}'), 403, bad)
        self.assertEqual(self.status_of(port, line), 403)
        self.assertEqual(self.status_of(port, line, 'Host: localhost', 'Host: evil.example'), 403)

    def test_host_check_follows_bind_address(self):
        line = 'GET /api/health HTTP/1.1'
        port = self.serve('192.168.50.7')
        for host, status in (('192.168.50.7:8790', 200), ('localhost', 200), ('evil.example', 403)):
            self.assertEqual(self.status_of(port, line, f'Host: {host}'), status, host)
        port = self.serve('0.0.0.0')
        self.assertEqual(self.status_of(port, line, 'Host: legion.lan:8790'), 200)

    def test_origin_header_forms(self):
        port = self.serve('127.0.0.1')

        def post(*origins):
            # An unknown voice path answers 404 once Origin has passed.
            return self.status_of(
                port, 'POST /api/voice/none HTTP/1.1', f'Host: 127.0.0.1:{port}',
                *(f'Origin: {o}' for o in origins))

        good = f'http://127.0.0.1:{port}'
        for origin in (good, f'HTTP://LocalHost:{port}', f'http://[::1]:{port}'):
            self.assertEqual(post(origin), 404, origin)
        for origin in ('', 'http://[', f'http://[evil]:{port}', 'http://127.0.0.1:x',
                       'http://127.0.0.1:99999', f'http://@127.0.0.1:{port}',
                       f'http://evil.example@127.0.0.1:{port}',
                       f'http://127.0.0.1.evil.example:{port}', 'http://127.0.0.1'):
            self.assertEqual(post(origin), 403, origin)
        self.assertEqual(post(good, good), 403)

    def serve_with(self, host='127.0.0.1', allow_hosts=()):
        srv = ThreadingHTTPServer(
            ('127.0.0.1', 0),
            server.make_handler('s', 'q', host=host, allow_hosts=allow_hosts))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def test_tailscale_serve_magicdns_host_and_origin_allowed_on_loopback(self):
        old = voice._run
        voice._run = FakeRunner()
        self.addCleanup(setattr, voice, '_run', old)
        port = self.serve_with('127.0.0.1')

        # GET /api/health and /voice succeed via Tailscale Serve MagicDNS Host.
        for host in ('gaming.tail-example.ts.net', 'GAMING.Tail-Example.ts.net:443',
                     'gaming.tail-example.ts.net:8443'):
            self.assertEqual(
                self.status_of(port, 'GET /api/health HTTP/1.1', f'Host: {host}'),
                200, host)

        # Same-origin HTTPS POSTs via Tailscale Serve (default 443 and custom port) succeed.
        body = json.dumps({'text': 'hi', 'target': 'lead', 'dry_run': True}).encode()
        for host, origin in (
            ('gaming.tail-example.ts.net', 'https://gaming.tail-example.ts.net'),
            ('gaming.tail-example.ts.net', 'https://gaming.tail-example.ts.net:443'),
            ('gaming.tail-example.ts.net:8443', 'https://gaming.tail-example.ts.net:8443'),
        ):
            resp = self.raw_request(
                port, 'POST /api/voice/dispatch HTTP/1.1',
                f'Host: {host}', f'Origin: {origin}',
                'Content-Type: application/json', f'Content-Length: {len(body)}',
                body=body)
            self.assertIn(' 200 ', resp.splitlines()[0], (host, origin))

        # Spoofed/short .ts.net hosts are still blocked with 403.
        for bad_host in ('ts.net', 'tail-example.ts.net', '.ts.net',
                         'gaming.tail-example.ts.net.evil.example',
                         '-bad.tail-example.ts.net', 'gaming..ts.net'):
            self.assertEqual(
                self.status_of(port, 'GET /api/health HTTP/1.1', f'Host: {bad_host}'),
                403, bad_host)

        # HTTP downgrade, cross-node Origin, loopback Origin, or mismatched port are blocked.
        for host, bad_origin in (
            ('gaming.tail-example.ts.net', 'http://gaming.tail-example.ts.net'),
            ('gaming.tail-example.ts.net', 'https://other.tail-example.ts.net'),
            ('gaming.tail-example.ts.net', f'http://127.0.0.1:{port}'),
            ('gaming.tail-example.ts.net', 'https://gaming.tail-example.ts.net:8443'),
            ('gaming.tail-example.ts.net:8443', 'https://gaming.tail-example.ts.net'),
            ('gaming.tail-example.ts.net:8443', 'https://gaming.tail-example.ts.net:9443'),
        ):
            resp = self.raw_request(
                port, 'POST /api/voice/dispatch HTTP/1.1',
                f'Host: {host}', f'Origin: {bad_origin}',
                'Content-Type: application/json', f'Content-Length: {len(body)}',
                body=body)
            self.assertIn(' 403 ', resp.splitlines()[0], (host, bad_origin))
            self.assertIn('origin not allowed', resp)

    def test_explicit_allow_hosts_and_non_loopback_still_refuses_voice(self):
        old = voice._run
        voice._run = FakeRunner()
        self.addCleanup(setattr, voice, '_run', old)

        port = self.serve_with('127.0.0.1', allow_hosts=('gaming, legion.internal',))
        body = json.dumps({'text': 'hi', 'target': 'lead', 'dry_run': True}).encode()
        resp = self.raw_request(
            port, 'POST /api/voice/dispatch HTTP/1.1',
            f'Host: gaming:{port}', f'Origin: http://gaming:{port}',
            'Content-Type: application/json', f'Content-Length: {len(body)}',
            body=body)
        self.assertIn(' 200 ', resp.splitlines()[0])
        # Mismatched origin against allowlisted host is blocked.
        resp = self.raw_request(
            port, 'POST /api/voice/dispatch HTTP/1.1',
            f'Host: gaming:{port}', f'Origin: http://legion.internal:{port}',
            'Content-Type: application/json', f'Content-Length: {len(body)}',
            body=body)
        self.assertIn(' 403 ', resp.splitlines()[0])

        # Invalid allow_hosts entries are rejected up front.
        for bad in ('*.ts.net', 'gaming:8790', 'evil/path', 'user@host'):
            with self.assertRaises(ValueError):
                server.make_handler('s', 'q', host='127.0.0.1', allow_hosts=(bad,))

        # Non-loopback bind still refuses voice POSTs even with a .ts.net Host header.
        non_lb = self.serve_with('192.168.50.7')
        resp = self.raw_request(
            non_lb, 'POST /api/voice/dispatch HTTP/1.1',
            'Host: 192.168.50.7:8790', 'Content-Type: application/json',
            f'Content-Length: {len(body)}', body=body)
        self.assertIn(' 403 ', resp.splitlines()[0])
        self.assertIn('loopback-only', resp)


if __name__ == '__main__':
    unittest.main()
