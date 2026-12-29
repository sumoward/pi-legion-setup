import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import history, server

class T(unittest.TestCase):
    def test_parse_and_json_redaction(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'proj'; p.mkdir()
            rows = [
                {'type': 'session', 'id': 's1', 'timestamp': '2026-12-20T10:00:00Z', 'cwd': '/x/worker1'},
                {'type': 'model_change', 'timestamp': '2026-12-20T10:00:01Z', 'provider': 'basalt', 'modelId': 'qwen4'},
                {'type': 'message', 'timestamp': '2026-12-20T10:00:02Z',
                 'message': {'role': 'user', 'content': 'build it api_key=abc123 {"token": "sekrit456", "password":"hunter2"}'}},
                {'type': 'message', 'timestamp': '2026-12-20T10:00:03Z',
                 'message': {'role': 'assistant', 'content': [
                     {'type': 'thinking', 'thinking': 'plan first'},
                     {'type': 'toolCall', 'name': 'bash',
                      'arguments': {'cmd': 'ls', 'api_key': 'toolsecret', 'nested': {'authorization': 'Bearer xyz'}}}]}},
                {'type': 'message', 'timestamp': '2026-12-20T10:00:04Z',
                 'message': {'role': 'toolResult', 'content': [{'type': 'text', 'text': 'done'}]}},
            ]
            (p / 's.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\nnot json\n[1,2]\n')
            s = history.load_sessions(d)[0]
            self.assertEqual(s['agent'], 'worker1')
            self.assertEqual(s['model'], 'basalt/qwen4')
            self.assertEqual([e['kind'] for e in s['events']],
                             ['model', 'prompt', 'thinking', 'tool_call', 'tool_result'])
            blob = json.dumps(s)
            for secret in ('abc123', 'sekrit456', 'hunter2', 'toolsecret', 'Bearer xyz'):
                self.assertNotIn(secret, blob)

    def test_queue_array_entry_does_not_crash(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'done').mkdir()
            (Path(d) / 'done' / 'j1.json').write_text('{"id":"j1","prompt":"hi"}')
            (Path(d) / 'rejected').mkdir()
            (Path(d) / 'rejected' / 'bad.json').write_text('["not", "a", "dict"]')
            q = history.load_queue(d)
            self.assertEqual({j['state'] for j in q}, {'done', 'rejected'})

    def test_headless_log_and_ledger_are_selectable_sessions(self):
        with tempfile.TemporaryDirectory() as d:
            logs = Path(d) / 'pi-logs'; logs.mkdir()
            (logs / 'job1-build-r1.log').write_text('starting build\n<script>alert(1)</script>\ndone api_key=leakme\n')
            (logs / 'cost-ledger.jsonl').write_text(json.dumps(
                {'taskId': 'job1', 'role': 'worker2', 'model': 'basalt/qwen4',
                 'timestamp': '2026-12-20T11:00:00Z', 'totalTokens': 42, 'cost': 0}) + '\n')
            sessions = history.load_headless_logs(logs)
            by_source = {s['source']: s for s in sessions}
            self.assertEqual(by_source['headless-log']['agent'], 'worker1')
            self.assertEqual(len(by_source['headless-log']['events']), 3)
            self.assertEqual(by_source['cost-ledger']['agent'], 'worker2')
            self.assertNotIn('leakme', json.dumps(sessions))

    def test_page_escapes_and_preserves_place(self):
        self.assertIn('esc(j.summary)', server.PAGE)
        self.assertIn('esc(s.cwd)', server.PAGE)
        self.assertIn('esc(e.summary)', server.PAGE)
        self.assertIn('payload===lastPayload', server.PAGE)
        self.assertIn('curKey', server.PAGE)
        self.assertIn('keepKind', server.PAGE)

    def test_history_payload_omits_private_judge_output_and_diagnostics(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            logs = root / 'pi-logs'; logs.mkdir()
            (logs / 'job1-review-r12.log').write_text('ordinary review output\n')
            for suffix, message in (('log', 'judge-only finding'), ('stderr.log', 'judge-only diagnostic')):
                path = logs / f'job1-review-r12-judge.{suffix}'
                path.touch(mode=0o600)
                path.write_text(json.dumps({'type': 'message_end', 'message': {'role': 'assistant',
                                            'content': [{'type': 'text', 'text': message}]}}) + '\n')
            payload = history.data(root / 'sessions', root / 'queue', logs)
            self.assertEqual([s['id'] for s in payload['sessions']], ['log:job1-review-r12.log'])
            self.assertNotIn('judge-only', json.dumps(payload))

    def test_long_headless_log_keeps_early_history(self):
        with tempfile.TemporaryDirectory() as d:
            logs = Path(d); (logs / 'job-build.log').write_text('\n'.join(f'line {i}' for i in range(2505)))
            s = history.load_headless_logs(logs)[0]
            self.assertEqual(len(s['events']), 2505)
            self.assertEqual(s['events'][0]['summary'], 'line 0')

    def test_bearer_redaction_preserves_compact_json_neighbours(self):
        out = history.redact('{"authorization":"Bearer abc.def-123","model":"qwen4","tokens":42}')
        self.assertNotIn('abc.def-123', out)
        self.assertIn('"model":"qwen4"', out)
        self.assertIn('"tokens":42', out)

    def test_bearer_redaction_covers_bang_prefixed_unquoted_token(self):
        out = history.redact('Authorization: Bearer !whisper-secret-123 next=ok')
        self.assertNotIn('!whisper-secret-123', out)
        self.assertIn('next=ok', out)
        compact = history.redact(
            '{"authorization":"Bearer !abc.def-123","model":"qwen4","tokens":42}')
        self.assertNotIn('!abc.def-123', compact)
        self.assertIn('"model":"qwen4"', compact)
        self.assertIn('"tokens":42', compact)

    def test_supervisor_completion_is_not_a_model_turn(self):
        with tempfile.TemporaryDirectory() as d:
            logs = Path(d)
            rows = [
                {'taskId': 'job1', 'role': 'worker1', 'model': 'basalt/qwen4', 'totalTokens': 10},
                {'taskId': 'job1', 'role': 'supervisor', 'type': 'completion', 'status': 'done'},
            ]
            (logs / 'cost-ledger.jsonl').write_text('\n'.join(json.dumps(r) for r in rows))
            events = [e for s in history.load_headless_logs(logs) for e in s['events']]
            self.assertEqual([e['kind'] for e in events], ['turn', 'supervisor'])
            self.assertNotIn('turn', events[1]['summary'].lower())

    def test_failed_jobs_are_counted_by_recorded_stage(self):
        with tempfile.TemporaryDirectory() as d:
            q = Path(d)
            for state, name, reason in (
                    ('failed', 'a', 'turn_budget_exhausted'), ('failed', 'b', 'role_verdict_failed'),
                    ('failed', 'c', 'ambiguous_side_effect'), ('failed', 'd', None),
                    ('rejected', 'e', None), ('cancelled', 'f', 'cancelled'), ('done', 'g', 'success')):
                (q / state).mkdir(exist_ok=True)
                (q / state / f'{name}.json').write_text(json.dumps({'id': name, 'result': {'reason': reason}}))
            out = history.data(q / 'none', q, q / 'none')
            self.assertEqual(out['failures'], {'dispatch': 1, 'claim': 0, 'work': 1, 'review': 1, 'unknown': 2})


if __name__ == '__main__':
    unittest.main()
