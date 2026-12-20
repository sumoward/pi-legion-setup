#!/usr/bin/env python3
"""Pi Swarm history: parse Pi session JSONL + dispatch queue into readable timeline."""
import argparse, json, os, re
from pathlib import Path

SECRET = re.compile(r'(?i)(api[_-]?key|token|password|secret|authorization)\s*[:=]\s*\S+')
def redact(s):
    return SECRET.sub(r'\1=[redacted]', str(s or ''))
def trunc(s, n=220):
    s = ' '.join(redact(s).split())
    return s if len(s) <= n else s[:n-1] + '…'
def agent_of(cwd):
    c = (cwd or '').lower()
    for a in ('worker1','worker2','lead','shell'):
        if a in c: return a
    return 'lead' if c.endswith('pi-legion-setup') else 'unknown'
def blocks(content):
    if isinstance(content, str): return [{'type':'text','text':content}]
    if isinstance(content, list): return [b for b in content if isinstance(b, dict)]
    return []
def parse_session(path):
    sess = {'id':Path(path).stem,'file':str(path),'cwd':'','agent':'unknown','model':'',
            'started':'','ended':'','events':[],'counts':{}}
    for line in Path(path).read_text(errors='replace').splitlines():
        try: o = json.loads(line)
        except Exception: continue
        ts = o.get('timestamp','')
        if ts:
            sess['started'] = sess['started'] or ts; sess['ended'] = ts
        t = o.get('type')
        if t == 'session':
            sess['id'] = o.get('id', sess['id']); sess['cwd'] = o.get('cwd','')
            sess['agent'] = agent_of(sess['cwd'])
        elif t == 'model_change':
            sess['model'] = f"{o.get('provider','')}/{o.get('modelId','')}".strip('/')
            sess['events'].append({'ts':ts,'kind':'model','role':'system','summary':f"Model → {sess['model']}",'detail':''})
        elif t == 'message':
            m = o.get('message') or {}; role = m.get('role','')
            for b in blocks(m.get('content')):
                bt = b.get('type')
                if bt == 'thinking':
                    txt = b.get('thinking') or b.get('text') or ''
                    if txt.strip(): sess['events'].append({'ts':ts,'kind':'thinking','role':role,'summary':trunc(txt),'detail':redact(txt)[:4000]})
                elif bt in ('toolCall','tool_call'):
                    name = b.get('name') or b.get('toolName') or 'tool'
                    args = json.dumps(b.get('arguments') or b.get('args') or {}, default=str)
                    sess['events'].append({'ts':ts,'kind':'tool_call','role':role,'tool':name,'summary':f"{name} {trunc(args,140)}",'detail':redact(args)[:4000]})
                elif bt == 'text' and (b.get('text') or '').strip():
                    kind = {'user':'prompt','assistant':'reply','toolResult':'tool_result'}.get(role, role or 'message')
                    sess['events'].append({'ts':ts,'kind':kind,'role':role,'summary':trunc(b['text']),'detail':redact(b['text'])[:4000]})
            u = m.get('usage') or {}
            if u: sess['tokens'] = sess.get('tokens',0) + int(u.get('totalTokens') or u.get('total') or 0)
        elif t == 'custom':
            sess['events'].append({'ts':ts,'kind':'custom','role':'system','summary':trunc(o.get('customType','custom')),'detail':redact(json.dumps(o.get('data'),default=str))[:2000]})
    for e in sess['events']: sess['counts'][e['kind']] = sess['counts'].get(e['kind'],0)+1
    return sess
def load_sessions(root):
    root = Path(os.path.expanduser(str(root)))
    return sorted((parse_session(p) for p in root.glob('*/*.jsonl')), key=lambda s:s['started'], reverse=True)
def load_queue(root):
    root = Path(os.path.expanduser(str(root))); out=[]
    for state in ('queued','claimed','done','failed','cancelled','rejected'):
        for p in sorted((root/state).glob('*.json')):
            try: d=json.loads(p.read_text())
            except Exception: d={}
            out.append({'id':d.get('id',p.stem),'state':state,'summary':trunc(d.get('prompt') or d.get('task') or d.get('title') or p.stem),
                        'detail':redact(json.dumps(d,default=str))[:3000]})
    return out
def data(sessions_root='~/.pi/agent/sessions', queue_root='~/pi-queue'):
    s = load_sessions(sessions_root); q = load_queue(queue_root)
    return {'sessions':s,'queue':q,'summary':{'sessions':len(s),'events':sum(len(x['events']) for x in s),
            'queue':len(q),'agents':sorted({x['agent'] for x in s})}}
if __name__ == '__main__':
    a=argparse.ArgumentParser(); a.add_argument('--json',action='store_true')
    a.add_argument('--sessions',default='~/.pi/agent/sessions'); a.add_argument('--queue',default='~/pi-queue')
    x=a.parse_args(); print(json.dumps(data(x.sessions,x.queue)))
