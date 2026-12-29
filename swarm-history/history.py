#!/usr/bin/env python3
"""Pi Swarm history: parse Pi sessions, headless logs, ledger + queue."""
import argparse, json, os, re, sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from redaction import redact

# The dashboard reloads every 15 seconds, so it reads recent logs only.
MAX_LOGS = 50
MAX_LOG_BYTES = 256 * 1024

SENSITIVE = re.compile(r'(?i)api[_-]?key|access[_-]?token|refresh[_-]?token|^token$|password|passwd|secret|authorization')
PRIVATE_JUDGE_LOG = re.compile(r'.+-review-r[0-9]+-judge(?:\.stderr)?\.log')

def redact_obj(o):
    if isinstance(o, dict):
        return {k: ('[redacted]' if SENSITIVE.search(str(k)) else redact_obj(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [redact_obj(v) for v in o]
    return redact(o) if isinstance(o, str) else o

def dumps(o):
    return redact(json.dumps(redact_obj(o), default=str))

def trunc(s, n=220):
    s = ' '.join(redact(s).split())
    return s if len(s) <= n else s[:n-1] + '…'

def agent_of(text):
    c = str(text or '').lower()
    for a in ('worker1', 'worker2', 'worker3', 'lead', 'shell'):
        if a in c:
            return a
    if 'review' in c:
        return 'worker2'
    if 'build' in c:
        return 'worker1'
    if 'plan' in c:
        return 'lead'
    return 'lead' if c.rstrip('/').endswith('pi-legion-setup') else 'unknown'

def blocks(content):
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []

def finish(sess):
    for e in sess['events']:
        sess['counts'][e['kind']] = sess['counts'].get(e['kind'], 0) + 1
    return sess

def parse_session(path):
    sess = {'id': Path(path).stem, 'file': str(path), 'cwd': '', 'agent': 'unknown',
            'model': '', 'started': '', 'ended': '', 'events': [], 'counts': {}, 'source': 'session'}
    for line in Path(path).read_text(errors='replace').splitlines():
        try:
            o = json.loads(line)
        except Exception:
            continue
        if not isinstance(o, dict):
            continue
        ts = o.get('timestamp', '')
        if ts:
            sess['started'] = sess['started'] or ts
            sess['ended'] = ts
        t = o.get('type')
        if t == 'session':
            sess['id'] = o.get('id', sess['id']); sess['cwd'] = o.get('cwd', '')
            sess['agent'] = agent_of(sess['cwd'])
        elif t == 'model_change':
            sess['model'] = f"{o.get('provider','')}/{o.get('modelId','')}".strip('/')
            sess['events'].append({'ts': ts, 'kind': 'model', 'role': 'system',
                                   'summary': f"Model → {sess['model']}", 'detail': ''})
        elif t == 'message':
            m = o.get('message') if isinstance(o.get('message'), dict) else {}
            role = m.get('role', '')
            for b in blocks(m.get('content')):
                bt = b.get('type')
                if bt == 'thinking':
                    txt = b.get('thinking') or b.get('text') or ''
                    if str(txt).strip():
                        sess['events'].append({'ts': ts, 'kind': 'thinking', 'role': role,
                                               'summary': trunc(txt), 'detail': redact(txt)[:4000]})
                elif bt in ('toolCall', 'tool_call'):
                    name = b.get('name') or b.get('toolName') or 'tool'
                    args = dumps(b.get('arguments') or b.get('args') or {})
                    sess['events'].append({'ts': ts, 'kind': 'tool_call', 'role': role, 'tool': name,
                                           'summary': f"{name} {trunc(args, 140)}", 'detail': args[:4000]})
                elif bt == 'text' and str(b.get('text') or '').strip():
                    kind = {'user': 'prompt', 'assistant': 'reply',
                            'toolResult': 'tool_result'}.get(role, role or 'message')
                    sess['events'].append({'ts': ts, 'kind': kind, 'role': role,
                                           'summary': trunc(b['text']), 'detail': redact(b['text'])[:4000]})
            u = m.get('usage') if isinstance(m.get('usage'), dict) else {}
            if u:
                sess['tokens'] = sess.get('tokens', 0) + int(u.get('totalTokens') or u.get('total') or 0)
        elif t == 'custom':
            sess['events'].append({'ts': ts, 'kind': 'custom', 'role': 'system',
                                   'summary': trunc(o.get('customType', 'custom')),
                                   'detail': dumps(o.get('data'))[:2000]})
    return finish(sess)

def load_sessions(root):
    root = Path(os.path.expanduser(str(root)))
    return [parse_session(p) for p in root.glob('*/*.jsonl')]

def _mtime_iso(p):
    try:
        return datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()
    except Exception:
        return ''

def load_headless_logs(root):
    """Local Basalt/Ollama runs use --no-session; their stage/supervisor
    logs in ~/pi-logs are the timeline. One selectable session per log."""
    root = Path(os.path.expanduser(str(root)))
    out = []
    if not root.is_dir():
        return out
    logs = [p for p in root.glob('*.log') if not PRIVATE_JUDGE_LOG.fullmatch(p.name)]
    for p in sorted(sorted(logs, key=_mtime_iso, reverse=True)[:MAX_LOGS]):
        try:
            with p.open('rb') as source:
                start = max(0, p.stat().st_size - MAX_LOG_BYTES)
                source.seek(start)
                raw = source.read(MAX_LOG_BYTES)
            if start:  # a cut first line may have lost the label that marks its secret
                raw = raw.partition(b'\n')[2]
            lines = raw.decode(errors='replace').splitlines()
        except OSError:
            continue
        ts = _mtime_iso(p)
        events = [{'ts': ts, 'kind': 'log', 'role': agent_of(p.name),
                   'summary': trunc(line), 'detail': redact(line)[:4000]}
                  for line in lines if line.strip()]
        if events:
            out.append(finish({'id': f'log:{p.name}', 'file': str(p), 'cwd': str(p),
                               'agent': agent_of(p.name), 'model': 'headless log',
                               'started': ts, 'ended': ts, 'events': events,
                               'counts': {}, 'source': 'headless-log'}))
    # Role-tagged turn ledger: interactive local panes append here even
    # though the isolated runner disables Pi session persistence.
    ledger = root / 'cost-ledger.jsonl'
    groups = {}
    if ledger.is_file():
        for line in ledger.read_text(errors='replace').splitlines():
            try:
                o = json.loads(line)
            except Exception:
                continue
            if not isinstance(o, dict):
                continue
            role = str(o.get('role') or o.get('PI_ROLE') or 'unknown')
            task = str(o.get('taskId') or o.get('task_id') or o.get('task') or 'local')
            ts = str(o.get('timestamp') or o.get('ts') or o.get('at') or '')
            key = (task, role)
            sess = groups.setdefault(key, {'id': f'ledger:{task}:{role}', 'file': str(ledger),
                                           'cwd': task, 'agent': agent_of(role), 'model': str(o.get('model') or ''),
                                           'started': ts, 'ended': ts, 'events': [], 'counts': {},
                                           'source': 'cost-ledger'})
            sess['started'] = sess['started'] or ts
            sess['ended'] = ts or sess['ended']
            is_supervisor = role.lower() == 'supervisor' or str(o.get('type') or '').lower() in ('supervisor', 'completion', 'complete', 'completed')
            kind = 'supervisor' if is_supervisor else 'turn'
            label = f"{role} completion {o.get('status') or o.get('result') or ''}" if is_supervisor else f"{role} turn {o.get('model','')} tokens={o.get('totalTokens') or o.get('tokens') or ''} cost={o.get('cost','')}"
            sess['events'].append({'ts': ts, 'kind': kind, 'role': role,
                                   'summary': trunc(label),
                                   'detail': dumps(o)[:2000]})
    out.extend(finish(s) for s in groups.values())
    return out

# Where a job broke, by the reason the supervisor recorded.
FAILED_STAGE = {
    'invalid_payload': 'dispatch', 'worktree_error': 'claim',
    'transient_transport': 'work', 'backend_overloaded': 'work',
    'role_stopped': 'work', 'turn_budget_exhausted': 'work',
    'deterministic_test_failure': 'review',
    'role_verdict_failed': 'review', 'role_verdict_missing': 'review',
}


def failed_stage(state, d):
    """Stage a failed job broke at, 'unknown' if not recorded, else ''."""
    if state == 'rejected':
        return 'dispatch'
    if state != 'failed':
        return ''
    result = d.get('result') if isinstance(d.get('result'), dict) else {}
    return FAILED_STAGE.get(str(result.get('reason')), 'unknown')


def load_queue(root):
    root = Path(os.path.expanduser(str(root))); out = []
    for state in ('queued', 'claimed', 'done', 'failed', 'needs_review', 'cancelled', 'rejected'):
        for p in sorted((root / state).glob('*.json')):
            try:
                d = json.loads(p.read_text())
            except Exception:
                d = {}
            if not isinstance(d, dict):
                d = {'rejected_payload': d}
            out.append({'id': str(d.get('id', p.stem)), 'state': state,
                        'failedStage': failed_stage(state, d),
                        'summary': trunc(d.get('prompt') or d.get('task') or d.get('title') or p.stem),
                        'detail': dumps(d)[:3000]})
    return out

def data(sessions_root='~/.pi/agent/sessions', queue_root='~/pi-queue', logs_root='~/pi-logs'):
    s = load_sessions(sessions_root) + load_headless_logs(logs_root)
    s.sort(key=lambda x: x['started'], reverse=True)
    q = load_queue(queue_root)
    failures = dict.fromkeys(('dispatch', 'claim', 'work', 'review', 'unknown'), 0)
    for job in q:
        if job['failedStage']:
            failures[job['failedStage']] += 1
    return {'sessions': s, 'queue': q, 'failures': failures,
            'summary': {'sessions': len(s), 'events': sum(len(x['events']) for x in s),
                        'queue': len(q), 'agents': sorted({x['agent'] for x in s})}}

if __name__ == '__main__':
    a = argparse.ArgumentParser(); a.add_argument('--json', action='store_true')
    a.add_argument('--sessions', default='~/.pi/agent/sessions')
    a.add_argument('--queue', default='~/pi-queue')
    a.add_argument('--logs', default='~/pi-logs')
    x = a.parse_args(); print(json.dumps(data(x.sessions, x.queue, x.logs)))
