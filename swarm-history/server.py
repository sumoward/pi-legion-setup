#!/usr/bin/env python3
"""Swarm History dashboard server (stdlib only, FT style)."""
import argparse, json, os, re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(1, str(Path(__file__).resolve().parents[1]))
import history
import live
import voice

ANNOTATION = Path(__file__).with_name('annotation.html')

PAGE = r"""<!doctype html><html><head><meta charset=utf-8><title>Pi Swarm History</title>
<style>:root{color-scheme:dark}body{background:#0b0e13;color:#c7cdd6;font-family:ui-sans-serif,system-ui,"Segoe UI",Roboto,sans-serif;margin:0}header{padding:20px 28px;border-bottom:3px solid #ff4d5e}
h1{margin:0}.sub{color:#4db8ff}main{display:grid;grid-template-columns:360px 1fr;gap:0;min-height:80vh}
#sessions{border-right:1px solid #2f3744;padding:16px;overflow:auto;max-height:85vh}.sess{padding:10px;border-bottom:1px solid #2f3744;cursor:pointer}
.sess:hover,.sess.on{background:#171c24}.agent{color:#ff4d5e;font-weight:bold}small{color:#8a94a3}
#view{padding:20px 28px;overflow:auto;max-height:85vh}.ev{border-left:3px solid #4db8ff;padding:8px 12px;margin:10px 0;background:#171c24}
.ev.thinking{border-color:#ff4d5e;font-style:italic}.ev.tool_call{border-color:#2f3744}.kind{text-transform:uppercase;font-size:11px;letter-spacing:1px;color:#4db8ff}
pre{white-space:pre-wrap;font-size:12px}button,input,select{font:inherit;padding:6px 10px;margin:2px}button{background:#b3121f;color:#fff}</style></head><body>
<header><h1>Pi Swarm History</h1><a href=/annotation>Annotate traces</a><div class=sub id=stats>loading…</div>
<input id=q placeholder="Search events"> <select id=kind><option value="">all kinds</option></select>
<button onclick=step(-1)>◀ Prev</button><button onclick=step(1)>Next ▶</button>
<input type=range id=slider min=0 value=0 style=width:300px> <span id=pos></span></header>
<main><div id=sessions></div><div id=view></div></main>
<script>
let D=null,cur=null,curKey=null,idx=0,evs=[],lastPayload='';
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const keyOf=s=>s.id+'|'+s.file;
async function load(){
 const payload=await(await fetch('/api/data')).text();
 if(payload===lastPayload)return;  // unchanged: keep place, filters, open logs
 lastPayload=payload; D=JSON.parse(payload);
 const keepKind=kind.value;
 stats.textContent=`${D.summary.sessions} sessions · ${D.summary.events} events · ${D.summary.queue} queue jobs · agents: ${D.summary.agents.join(', ')} · failed at: ${Object.entries(D.failures).map(([k,n])=>k+' '+n).join(', ')}`;
 sessions.innerHTML=D.sessions.map((s,i)=>`<div class="sess${keyOf(s)===curKey?' on':''}" onclick=pick(${i})><span class=agent>${esc(s.agent)}</span> ${esc(s.started.slice(0,16).replace('T',' '))}<br><small>${esc(s.cwd)}<br>${esc(s.model)} · ${s.events.length} events · ${esc(s.source||'session')}</small></div>`).join('')
 +'<h3>Queue / handoffs</h3>'+D.queue.map(j=>`<div class=sess><b>${esc(j.state)}</b> ${esc(j.id)}<br><small>${esc(j.summary)}</small></div>`).join('');
 let kinds=[...new Set(D.sessions.flatMap(s=>s.events.map(e=>e.kind)))];
 kind.innerHTML='<option value="">all kinds</option>'+kinds.map(k=>`<option>${esc(k)}</option>`).join('');
 if(kinds.includes(keepKind))kind.value=keepKind;
 const keepIdx=D.sessions.findIndex(s=>keyOf(s)===curKey);
 if(keepIdx>=0){cur=D.sessions[keepIdx];render(false)}
 else if(D.sessions.length)pick(0);
}
function pick(i){cur=D.sessions[i];curKey=keyOf(cur);idx=0;document.querySelectorAll('.sess').forEach((e,j)=>e.classList.toggle('on',j==i));render(true)}
function filtered(){return cur.events.filter(e=>(!kind.value||e.kind==kind.value)&&(!q.value||(e.summary+e.detail).toLowerCase().includes(q.value.toLowerCase())))}
function render(scroll){evs=filtered();slider.max=Math.max(0,evs.length-1);idx=Math.min(idx,Math.max(0,evs.length-1));slider.value=idx;
 pos.textContent=evs.length?`${idx+1} / ${evs.length}`:'0';
 view.innerHTML=`<h2>${esc(cur.agent)} — ${esc(cur.cwd)}</h2><small>${esc(cur.started)} → ${esc(cur.ended)} · ${esc(cur.model)}</small>`+
 evs.map((e,i)=>`<div class="ev ${esc(e.kind)}" id=ev${i} style="${i==idx?'outline:2px solid #990f3d':''}"><span class=kind>${esc(e.kind)}</span> <small>${esc(e.ts)}</small><div>${esc(e.summary)}</div>${e.detail?`<details><summary>raw log</summary><pre>${esc(e.detail)}</pre></details>`:''}</div>`).join('');
 if(scroll)document.getElementById('ev'+idx)?.scrollIntoView({block:'center'})}
function step(d){idx=Math.max(0,Math.min(evs.length-1,idx+d));render(true)}
slider.oninput=()=>{idx=+slider.value;render(true)};q.oninput=()=>{idx=0;render(true)};kind.onchange=()=>{idx=0;render(true)};
load();setInterval(load,15000);
</script></body></html>"""

LOOPBACK_HOSTS = ('127.0.0.1', '::1', 'localhost')
WILDCARD_HOSTS = ('0.0.0.0', '::', '')
_DNS_LABEL_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$')


def _is_tailscale_magicdns_host(hostname):
    """Return True iff hostname is a valid Tailscale MagicDNS FQDN (<node>.<tailnet>.ts.net)."""
    if not hostname or len(hostname) > 253 or not hostname.endswith('.ts.net'):
        return False
    labels = hostname.split('.')
    if len(labels) < 4:
        return False
    return all(_DNS_LABEL_RE.match(label) for label in labels)


def _parse_host_and_port(raw):
    """Extract (lowercase hostname, optional int port) from an HTTP Host header, or (None, None)."""
    if not raw:
        return None, None
    value = raw.strip().lower()
    if not value or any(ch.isspace() or ch in '/@' for ch in value):
        return None, None
    if value.startswith('['):
        if ']' not in value:
            return None, None
        hostname, rest = value[1:].split(']', 1)
        if not hostname:
            return None, None
        if not rest:
            return hostname, None
        if not rest.startswith(':') or not rest[1:].isdigit():
            return None, None
        port = int(rest[1:])
        return (hostname, port) if 1 <= port <= 65535 else (None, None)
    if ':' in value:
        hostname, port_str = value.split(':', 1)
        if not hostname or not port_str.isdigit():
            return None, None
        port = int(port_str)
        return (hostname, port) if 1 <= port <= 65535 else (None, None)
    return value, None


def _parse_host_header(raw):
    """Extract lowercase hostname from an HTTP Host header, or None if invalid."""
    return _parse_host_and_port(raw)[0]


def _normalize_allow_hosts(allow_hosts):
    """Normalize explicit extra allowed hostnames (no ports/wildcards/paths)."""
    out = set()
    for raw in allow_hosts or ():
        for part in str(raw).split(','):
            token = part.strip()
            if not token:
                continue
            hostname, port = _parse_host_and_port(token)
            if hostname is None or port is not None or '*' in hostname:
                raise ValueError(f'invalid allowed host: {token!r}')
            out.add(hostname)
    return out


def _is_audio_content_type(ctype):
    return ctype == 'application/octet-stream' or ctype.startswith('audio/')


def make_handler(sessions, queue, logs='~/pi-logs', host='127.0.0.1', allow_hosts=()):
    # Voice POSTs can dispatch text into swarm panes, so they are only
    # served on a loopback bind (including Tailscale Serve HTTPS proxying
    # to loopback). On any other bind they are refused outright.
    voice_allowed = host in LOOPBACK_HOSTS
    check_host = host not in WILDCARD_HOSTS
    explicit_hosts = _normalize_allow_hosts(allow_hosts)
    allowed_hosts = (
        set(LOOPBACK_HOSTS) if voice_allowed else (set(LOOPBACK_HOSTS) | {host.lower()})
    ) | explicit_hosts

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def send_body(self, body, ctype, status=200, no_store=False):
            b = body.encode() if isinstance(body, str) else body
            self.send_response(status); self.send_header('Content-Type', ctype)
            if no_store:
                self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
        def send_json(self, obj, status=200, no_store=False):
            self.send_body(json.dumps(obj), 'application/json', status, no_store)

        def _request_host_and_port(self):
            hosts = self.headers.get_all('Host') or []
            if len(hosts) != 1:
                return None, None
            return _parse_host_and_port(hosts[0])

        def _host_ok(self):
            if not check_host:
                return True
            hostname, _ = self._request_host_and_port()
            if hostname is None:
                return False
            return hostname in allowed_hosts or (
                voice_allowed and _is_tailscale_magicdns_host(hostname))

        def _origin_ok(self):
            origins = self.headers.get_all('Origin')
            if not origins:
                return True
            if len(origins) != 1:
                return False
            try:
                parsed = urlsplit(origins[0].strip())
                origin_port = parsed.port
            except ValueError:
                return False
            if parsed.scheme not in ('http', 'https'):
                return False
            if '@' in parsed.netloc or parsed.path or parsed.query or parsed.fragment:
                return False
            hostname = (parsed.hostname or '').lower()
            if not hostname:
                return False
            req_host, req_port = self._request_host_and_port()
            if req_host is None or req_host in LOOPBACK_HOSTS:
                if hostname not in LOOPBACK_HOSTS:
                    return False
                expected_port = getattr(self.server, 'server_port', None)
                if expected_port is None:
                    return True
                if origin_port is None:
                    return (parsed.scheme == 'http' and expected_port == 80) or (
                        parsed.scheme == 'https' and expected_port == 443)
                return origin_port == expected_port
            # Reverse-proxied / Tailscale Serve host: Origin must match Host
            # exactly (host + effective port), and auto-allowed *.ts.net
            # requires HTTPS unless explicitly allowlisted via --allow-host.
            if hostname != req_host:
                return False
            if _is_tailscale_magicdns_host(req_host) and req_host not in explicit_hosts:
                if parsed.scheme != 'https':
                    return False
            default_port = 443 if parsed.scheme == 'https' else 80
            eff_origin_port = origin_port if origin_port is not None else default_port
            if req_port is not None:
                return eff_origin_port == req_port
            return eff_origin_port == default_port

        def do_GET(self):
            if not self._host_ok():
                return self.send_json({'error': 'host not allowed'}, 403)
            path, _, query = self.path.partition('?')
            if path == '/live' or path.startswith('/live/'):
                return self._get_live(path, query)
            if self.path == '/api/health': self.send_body('{"ok":true}', 'application/json')
            elif self.path == '/api/data': self.send_body(json.dumps(history.data(sessions, queue, logs)), 'application/json')
            elif path == '/annotation' and ANNOTATION.is_file(): self.send_body(ANNOTATION.read_bytes(), 'text/html; charset=utf-8')
            elif self.path == '/voice': self.send_body(voice.PAGE, 'text/html; charset=utf-8')
            elif self.path == '/api/voice/status': self.send_json({'whisper': voice.whisper_status(), 'default_target': voice.default_target(), 'targets': voice.available_targets()})
            elif self.path in ('/', '/index.html'): self.send_body(PAGE, 'text/html; charset=utf-8')
            else: self.send_response(404); self.end_headers()

        def _get_live(self, path, query):
            if not voice_allowed:
                return self.send_json({'error': 'live terminal is loopback-only'}, 403, no_store=True)
            if path in ('/live', '/live/'):
                return self.send_body(live.PAGE, 'text/html; charset=utf-8', no_store=True)
            if path == '/live/api/jobs':
                return self.send_json(live.list_jobs(queue, logs), no_store=True)
            if path == '/live/api/system':
                return self.send_json(live.system(queue), no_store=True)
            if path == '/live/api/output':
                ids = parse_qs(query, keep_blank_values=True).get('id', [])
                if len(ids) != 1 or not live.valid_id(ids[0]):
                    return self.send_json({'error': 'invalid job id'}, 400, no_store=True)
                output = live.read_job_output(ids[0], queue, logs)
                if output is not None:
                    return self.send_json(output, no_store=True)
                return self.send_json({'error': 'job not found'}, 404, no_store=True)
            return self.send_json({'error': 'not found'}, 404, no_store=True)

        def do_POST(self):
            try:
                if not self._host_ok():
                    return self.send_json({'error': 'host not allowed'}, 403)
                if self.path.startswith('/api/voice/') and not voice_allowed:
                    return self.send_json(
                        {'error': 'voice endpoints are loopback-only; '
                                  'refusing on non-loopback bind'}, 403)
                if self.path.startswith('/api/voice/') and not self._origin_ok():
                    return self.send_json({'error': 'origin not allowed'}, 403)
                raw_length = self.headers.get('Content-Length')
                try:
                    length = int(raw_length) if raw_length is not None else 0
                except ValueError:
                    return self.send_json(
                        {'error': 'invalid Content-Length'}, 400)
                if length < 0:
                    return self.send_json(
                        {'error': 'invalid Content-Length'}, 400)
                if length > voice.MAX_AUDIO_BYTES:
                    return self.send_json({'error': 'audio too large'}, 413)
                ctype = self.headers.get_content_type()
                if self.path in ('/api/voice/dispatch', '/api/voice/new-project'):
                    if ctype != 'application/json':
                        return self.send_json({'error': 'expected application/json'}, 415)
                elif self.path == '/api/voice/transcribe':
                    if not _is_audio_content_type(ctype):
                        return self.send_json(
                            {'error': 'expected audio/* or application/octet-stream'}, 415)
                else:
                    self.send_response(404); self.end_headers()
                    return
                # Read exactly length bytes, in chunks, never past the cap.
                chunks, remaining = [], length
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65536))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
                raw = b''.join(chunks)
                if self.path == '/api/voice/transcribe':
                    text, port = voice.transcribe(raw)
                    self.send_json({'text': text, 'port': port})
                elif self.path == '/api/voice/dispatch':
                    req = json.loads(raw.decode() or '{}')
                    self.send_json(voice.dispatch(
                        req.get('text', ''), req.get('target'),
                        bool(req.get('dry_run'))))
                elif self.path == '/api/voice/new-project':
                    self.send_json(voice.reset_lead())
            except (ValueError, RuntimeError) as e:
                self.send_json({'error': str(e)}, 400)
    return H

if __name__ == '__main__':
    a = argparse.ArgumentParser(); a.add_argument('--host', default='127.0.0.1')
    a.add_argument('--port', type=int, default=8790)
    a.add_argument('--sessions', default='~/.pi/agent/sessions')
    a.add_argument('--queue', default='~/pi-queue')
    a.add_argument('--logs', default='~/pi-logs')
    a.add_argument('--allow-host', action='append', default=[],
                   help='additional allowed Host/Origin hostname (repeatable; also SWARM_ALLOWED_HOSTS)')
    x = a.parse_args()
    env_hosts = [h for h in os.environ.get('SWARM_ALLOWED_HOSTS', '').split(',') if h.strip()]
    allow_hosts = [*env_hosts, *x.allow_host]
    print(f"Pi Swarm History http://{x.host}:{x.port}")
    ThreadingHTTPServer(
        (x.host, x.port),
        make_handler(x.sessions, x.queue, x.logs, host=x.host, allow_hosts=allow_hosts),
    ).serve_forever()
