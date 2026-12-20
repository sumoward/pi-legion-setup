import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import history
class T(unittest.TestCase):
    def test_parse(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'proj'; p.mkdir()
            rows=[{'type':'session','id':'s1','timestamp':'2026-12-20T10:00:00Z','cwd':'/x/worker1'},
                  {'type':'model_change','timestamp':'2026-12-20T10:00:01Z','provider':'basalt','modelId':'qwen4'},
                  {'type':'message','timestamp':'2026-12-20T10:00:02Z','message':{'role':'user','content':'build it api_key=abc123'}},
                  {'type':'message','timestamp':'2026-12-20T10:00:03Z','message':{'role':'assistant','content':[{'type':'thinking','thinking':'plan first'},{'type':'toolCall','name':'bash','arguments':{'cmd':'ls'}}]}},
                  {'type':'message','timestamp':'2026-12-20T10:00:04Z','message':{'role':'toolResult','content':[{'type':'text','text':'done'}]}}]
            (p/'s.jsonl').write_text('\n'.join(json.dumps(r) for r in rows)+'\nnot json\n')
            s=history.load_sessions(d)[0]
            self.assertEqual(s['agent'],'worker1'); self.assertEqual(s['model'],'basalt/qwen4')
            self.assertEqual([e['kind'] for e in s['events']],['model','prompt','thinking','tool_call','tool_result'])
            self.assertNotIn('abc123', json.dumps(s))
    def test_queue(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'done').mkdir(); (Path(d)/'done'/'j1.json').write_text('{"id":"j1","prompt":"hi"}')
            self.assertEqual(history.load_queue(d)[0]['state'],'done')
if __name__=='__main__': unittest.main()
