#!/usr/bin/env python3
"""Local voice-input page for Pi Swarm (stdlib only, FT style).

Served by the dashboard on loopback. Brian opens it in Chrome on the
Legion, outside the Muse frame (whose iframe does not delegate
microphone access, so in-space tap-to-speak is refused with no prompt).
The page records 16 kHz mono WAV via getUserMedia, posts it here, and
this module forwards it to the local Whisper service: GPU :8765 first,
CPU :8766 fallback (CPU mode coexists with Basalt holding the GPU).
Dispatch is Herdr-aware: it resolves the role in the active Herdr
pi-swarm workspace first and only falls back to the tmux session when
Herdr is unavailable, reporting which backend/pane received the text.
Loopback only; no audio is stored.
"""
import json
import os
import shutil
import socket
import subprocess
import urllib.error
import urllib.request
import uuid

WHISPER_PORTS = (8765, 8766)  # GPU service, then CPU fallback
TARGETS = ("lead", "worker1", "worker2", "worker3", "shell")
DEFAULT_TARGET = "worker3"
MAX_AUDIO_BYTES = 25 * 1024 * 1024
HERDR_WORKSPACE_LABEL = "pi-swarm"


def _tmux_session():
    # Match wsl/pi-swarm.sh: PI_TMUX_SESSION names the swarm session.
    return os.environ.get("PI_TMUX_SESSION") or "pi"


def whisper_status(timeout=2):
    """Probe both Whisper ports; return list of {port, ok, device}."""
    out = []
    for port in WHISPER_PORTS:
        entry = {"port": port, "ok": False, "device": None}
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=timeout
            ) as r:
                data = json.loads(r.read().decode())
            entry["ok"] = data.get("status") == "ok" and bool(data.get("loaded"))
            entry["device"] = data.get("device")
        except Exception:
            pass
        out.append(entry)
    return out


def transcribe(audio_bytes, filename="voice.wav", timeout=180):
    """Forward audio to the first healthy Whisper; return (text, port).

    Raises RuntimeError with a plain message when neither is reachable.
    """
    if not audio_bytes:
        raise ValueError("empty audio")
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise ValueError("audio too large")
    errors = []
    # From WSL a closed Windows port never answers, so ask which copy is up instead of waiting on it.
    answering = [entry["port"] for entry in whisper_status() if entry["ok"] or entry["device"]]
    for port in answering:
        boundary = "----voice" + uuid.uuid4().hex
        body = b""
        for name, value in (("model", "large-v3-turbo"),):
            body += (
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="{name}"\r\n\r\n{value}\r\n'
            ).encode()
        body += (
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="file"; filename="{filename}"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode() + audio_bytes + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/audio/transcriptions",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode())
            return (data.get("text") or "").strip(), port
        except Exception as e:  # try next port
            errors.append(f":{port} {type(e).__name__}")
    raise RuntimeError(
        "Local Whisper unreachable on :8765 (GPU) and :8766 (CPU). "
        "Start the CPU service or use Win+H dictation into the box. "
        f"({'; '.join(errors)})"
    )


def _run(cmd, timeout=30):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _herdr_bin():
    return (os.environ.get("HERDR_BIN") or shutil.which("herdr")
            or os.path.expanduser("~/.local/bin/herdr"))


def _herdr_socket_path():
    """Socket of the Herdr server pane discovery just talked to.

    Same selection as the Herdr CLI: HERDR_SOCKET_PATH wins, then a
    named HERDR_SESSION under <config>/herdr/sessions/<name>/, else
    the default <config>/herdr/herdr.sock, where <config> is
    XDG_CONFIG_HOME or ~/.config. HERDR_CONFIG_PATH only chooses the
    config file, never the socket directory, so it is ignored here.
    When the CLI reports its socket (`herdr status`), trust that
    over reconstructing the path.
    """
    explicit = os.environ.get("HERDR_SOCKET_PATH")
    if explicit:
        return os.path.expanduser(explicit)
    try:
        proc = _run([_herdr_bin(), "status"], timeout=10)
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("socket:"):
                return line.split(":", 1)[1].strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    config_home = (os.environ.get("XDG_CONFIG_HOME")
                   or os.path.expanduser("~/.config"))
    base = os.path.join(os.path.expanduser(config_home), "herdr")
    session = os.environ.get("HERDR_SESSION")
    if session:
        return os.path.join(base, "sessions", session, "herdr.sock")
    return os.path.join(base, "herdr.sock")


def _herdr_send_input(pane_id, text, *, keys=("enter",)):
    """Structured pane.send_input: text travels as a JSON field, never
    as a CLI argument, so standalone flags (--session, --remote) and
    leading hyphens reach the pane exactly as written."""
    req = {"id": "voice-dispatch", "method": "pane.send_input",
           "params": {"pane_id": pane_id, "text": text, "keys": list(keys)}}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(30)
        sock.connect(_herdr_socket_path())
        sock.sendall((json.dumps(req) + "\n").encode())
        data = b""
        while b"\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    if not data:
        raise RuntimeError("Herdr closed the connection without a reply")
    resp = json.loads(data.decode())
    if "error" in resp:
        raise RuntimeError(str(resp["error"])[:300])
    return resp


def _herdr_json(args):
    proc = _run([_herdr_bin()] + args)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip()[:200])
    return json.loads(proc.stdout)["result"]


def resolve_dispatch_target(target):
    """Resolve role -> {backend, pane_id, workspace_id}.

    Herdr is the default backend: if a pi-swarm workspace exists, the
    role must resolve there (no silent tmux fallback into the wrong
    panes). Tmux is used only when Herdr itself is unavailable (binary
    missing, server unreachable, or no pi-swarm workspace).
    """
    herdr_error = None
    try:
        workspaces = _herdr_json(["workspace", "list"])["workspaces"]
        swarm = [w for w in workspaces
                 if w.get("label") == HERDR_WORKSPACE_LABEL]
        if swarm:
            # Prefer the focused pi-swarm workspace when several exist.
            swarm.sort(key=lambda w: not w.get("focused"))
            ws_ids = [w["workspace_id"] for w in swarm]
            panes = _herdr_json(["pane", "list"])["panes"]
            for ws_id in ws_ids:
                for pane in panes:
                    if (pane.get("workspace_id") == ws_id
                            and pane.get("label") == target):
                        return {"backend": "herdr",
                                "pane_id": pane["pane_id"],
                                "workspace_id": ws_id}
            raise RuntimeError(
                f"Herdr pi-swarm workspace has no '{target}' pane; "
                "not falling back to tmux")
        herdr_error = "no pi-swarm workspace"
    except RuntimeError as e:
        if "not falling back" in str(e):
            raise
        herdr_error = str(e)
    except (OSError, ValueError, KeyError) as e:
        herdr_error = f"{type(e).__name__}: {e}"
    # Herdr unavailable: tmux fallback, resolved by immutable @pi_role
    # first, then exact pane title (mirrors pi-swarm.sh find_pane_by_role).
    session = _tmux_session()
    try:
        proc = _run(["tmux", "list-panes", "-t", f"{session}:wall",
                     "-F", "#{pane_id}|#{@pi_role}|#{pane_title}"])
    except OSError as e:
        raise RuntimeError(
            f"Herdr unavailable ({herdr_error}) and tmux unavailable ({e})")
    if proc.returncode == 0:
        rows = [line.split("|") for line in proc.stdout.splitlines()]
        for col in (1, 2):  # @pi_role, then pane_title
            for row in rows:
                if len(row) > col and row[col].strip().lower() == target:
                    return {"backend": "tmux", "pane_id": row[0],
                            "workspace_id": f"{session}:wall"}
    raise RuntimeError(
        f"no '{target}' pane: Herdr unavailable ({herdr_error}) and "
        f"tmux session '{session}:wall' has no such role")


def available_targets():
    """Roles present in active layout (herdr pi-swarm, else tmux)."""
    try:
        workspaces=_herdr_json(["workspace","list"])["workspaces"]
        swarm=[w for w in workspaces if w.get("label")==HERDR_WORKSPACE_LABEL]
        if swarm:
            swarm.sort(key=lambda w: not w.get("focused"))
            ws={w["workspace_id"] for w in swarm}
            labels={x.get("label") for x in _herdr_json(["pane","list"])["panes"] if x.get("workspace_id") in ws}
            return [t for t in TARGETS if t in labels]
    except Exception:
        pass
    try:
        proc=_run(["tmux","list-panes","-t",f"{_tmux_session()}:wall","-F","#{@pi_role}|#{pane_title}"])
        if proc.returncode==0:
            labels=set()
            for line in proc.stdout.splitlines():
                labels.update(x.strip().lower() for x in line.split("|"))
            return [t for t in TARGETS if t in labels]
    except OSError:
        pass
    return []

def default_target():
    avail=[t for t in available_targets() if t != "shell"]
    if DEFAULT_TARGET in avail: return DEFAULT_TARGET
    if "lead" in avail: return "lead"
    return avail[0] if avail else None

def reset_lead():
    return dispatch("/new", "lead", clear_draft=True)


def dispatch(text, target=None, dry_run=False, *, clear_draft=False):
    """Send transcript to a swarm pane; dry_run resolves but sends nothing.

    Always reports the backend and pane that received (or would
    receive) the text, so success is never claimed for the wrong place.
    """
    text = (text or "").strip()
    if target is None:
        target = default_target()
        if target is None:
            raise ValueError("no agent pane available; choose a target explicitly")
    if target not in TARGETS:
        raise ValueError(f"target must be one of {', '.join(TARGETS)}")
    if not text:
        raise ValueError("empty text")
    dest = resolve_dispatch_target(target)
    if dry_run:
        return {"dry_run": True, "target": target, "text": text, **dest,
                "would_run": (f"{dest['backend']} pane {dest['pane_id']} "
                              f"({target})")}
    if dest["backend"] == "herdr":
        try:
            if clear_draft:
                _herdr_send_input(dest["pane_id"], "", keys=("ctrl+a", "ctrl+k"))
            _herdr_send_input(dest["pane_id"], text)
        except (OSError, ValueError, RuntimeError) as e:
            raise RuntimeError(
                f"herdr dispatch to {target} ({dest['pane_id']}) "
                f"failed: {e}")
        return {"dry_run": False, "target": target, "text": text, **dest,
                "output": f"sent via herdr to {target} "
                          f"pane {dest['pane_id']}"}
    else:
        # "-l --" sends literally; leading hyphens are not tmux options.
        cmds = [["tmux", "send-keys", "-t", dest["pane_id"], "-l", "--",
                 text],
                ["tmux", "send-keys", "-t", dest["pane_id"], "Enter"]]
        if clear_draft:
            cmds.insert(0, ["tmux", "send-keys", "-t", dest["pane_id"], "C-a", "C-k"])
    for cmd in cmds:
        proc = _run(cmd, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(
                f"{dest['backend']} dispatch to {target} "
                f"({dest['pane_id']}) failed: "
                f"{(proc.stderr or proc.stdout).strip()[:300]}")
    return {"dry_run": False, "target": target, "text": text, **dest,
            "output": f"sent via {dest['backend']} to {target} "
                      f"pane {dest['pane_id']}"}


PAGE = r"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<title>Pi Swarm Voice (local)</title>
<style>:root{color-scheme:dark}body{background:#0b0e13;color:#c7cdd6;font-family:ui-sans-serif,system-ui,"Segoe UI",Roboto,sans-serif;margin:0;padding:28px}
h1{margin:0 0 4px}.sub{color:#4db8ff;margin-bottom:20px;max-width:760px}
button{font:inherit;padding:12px 22px;margin:4px;cursor:pointer;border:2px solid #b3121f;background:#b3121f;color:#fff}
button.secondary{background:#171c24;color:#c7cdd6;border-color:#4db8ff}
button:disabled{opacity:.5;cursor:default}
.panes{display:grid;grid-template-columns:minmax(0,3fr) minmax(0,2fr);gap:24px;max-width:1440px;margin-top:22px}
.panes h2{margin:0 0 8px}
textarea,#log{width:100%;height:clamp(250px,40vh,440px);font:inherit;line-height:1.45;background:#171c24;border:1px solid #2f3744;box-sizing:border-box}
textarea{display:block;padding:12px}
#status{margin:14px 0;padding:10px 14px;border-left:3px solid #4db8ff;background:#171c24;max-width:760px}
#status.err{border-color:#ff4d5e}
#state{display:inline-block;padding:3px 10px;border:1px solid #4db8ff;border-radius:999px;color:#4db8ff;font-size:14px;margin-left:8px;vertical-align:middle}
#state.recording,#state.sending,#state.transcribing{border-color:#ff4d5e;color:#ff4d5e;font-weight:bold}
#state.sent{border-color:#4db8ff;background:#4db8ff;color:#0b0e13;font-weight:bold}
#state.failed{border-color:#ff4d5e;background:#ff4d5e;color:#0b0e13;font-weight:bold}
#confirm{display:none;margin:14px 0;padding:14px 16px;border:2px solid #4db8ff;background:#171c24;max-width:760px;font-size:18px}
#confirm.show{display:block}
#whisper{color:#8a94a3;font-size:14px;margin:6px 0}
#log{margin:0;padding:10px 14px 10px 34px;overflow:auto;overflow-wrap:anywhere}
#log li{margin:4px 0}#log .t{color:#8a94a3;font-variant-numeric:tabular-nums}
#log li.err{color:#ff4d5e;font-weight:bold}
select{font:inherit;padding:8px}
@media(max-width:760px){body{padding:16px}.panes{grid-template-columns:minmax(0,1fr);gap:16px}}
</style></head><body>
<h1>Pi Swarm Voice <span id=state>idle</span></h1>
<div class=sub>Local page on the Legion — outside the Muse frame, so Chrome can use the microphone.
Audio goes only to local Whisper on this machine and is not stored.
Replies appear in the swarm pane you send to; this page does not receive replies.</div>
<div id=status>Checking Whisper…</div>
<div id=confirm role=status aria-live=polite></div>
<button id=rec>● Record</button>
<button id=stop class=secondary disabled>■ Stop &amp; transcribe</button>
<div id=whisper></div>
<main class=panes>
<section aria-labelledby=transcript-heading>
<h2 id=transcript-heading><label for=text>Transcript</label></h2>
<textarea id=text placeholder="Transcript appears here. You can also click here and dictate with Win+H, or type."></textarea>
<p>
<label>Send to <select id=target><option>lead</option><option>worker1</option>
<option>worker2</option><option selected>worker3</option><option>shell</option></select></label>
<button id=send>Send to swarm</button>
<button id=dry class=secondary>Dry-run check</button>
<button id=new-project class=secondary>New Project</button>
</p>
</section>
<section id=logwrap aria-labelledby=activity-heading><h2 id=activity-heading>Activity log</h2><ol id=log aria-live=polite></ol></section>
</main>
<script>
const $=id=>document.getElementById(id);
function stamp(){return new Date().toLocaleTimeString([],{hour12:false})}
function log(msg,err){
  const li=document.createElement('li');if(err)li.className='err';
  const t=document.createElement('span');t.className='t';t.textContent=stamp()+' ';
  li.appendChild(t);li.appendChild(document.createTextNode(msg));
  $('log').appendChild(li);li.scrollIntoView({block:'nearest'});
}
function setState(state){
  const el=$('state');el.textContent=state;el.className=state;
  const busy=['recording','transcribing','sending'].includes(state);
  $('rec').disabled=busy;$('stop').disabled=state!=='recording';
  $('send').disabled=busy;$('dry').disabled=busy;$('target').disabled=busy;
  $('new-project').disabled=busy;
}
function say(msg,err,state){
  const s=$('status');s.textContent=msg;s.className=err?'err':'';
  log(msg,err);if(state)setState(state);
}
async function refresh(){
  try{const d=await(await fetch('/api/voice/status')).json();
    const up=d.whisper.filter(w=>w.ok);
    const msg=up.length?('Whisper ready: '+up.map(w=>':'+w.port+' ('+w.device+')').join(', '))
      :'Whisper is not running on :8765 or :8766. Win+H dictation into the box still works.';
    $('whisper').textContent=msg;
    if($('state').textContent==='idle'){$('status').textContent=msg+'. Press Record and speak.';$('status').className=up.length?'':'err';}
    log(msg,!up.length); if(d.default_target && !window._targetTouched){$('target').value=d.default_target;}
  }catch(e){$('whisper').textContent='Could not check Whisper status: '+e.message;log('Whisper status check failed: '+e.message,true)}
}
let ctx,stream,proc,chunks=[],rate=16000;
$('rec').onclick=async()=>{
  try{
    stream=await navigator.mediaDevices.getUserMedia({audio:true});
  }catch(e){say('Microphone refused by Chrome ('+e.name+'). Check the site mic permission in Chrome address bar — this page is local, so Chrome can allow it.',true,'failed');return}
  ctx=new AudioContext({sampleRate:rate});rate=ctx.sampleRate;
  const src=ctx.createMediaStreamSource(stream);
  proc=ctx.createScriptProcessor(4096,1,1);chunks=[];
  proc.onaudioprocess=e=>chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
  src.connect(proc);proc.connect(ctx.destination);
  say('Recording on — speak now, then Stop & transcribe.',false,'recording');
};
function wavBlob(){
  const n=chunks.reduce((a,c)=>a+c.length,0),buf=new ArrayBuffer(44+n*2),v=new DataView(buf);
  const wstr=(o,s)=>{for(let i=0;i<s.length;i++)v.setUint8(o+i,s.charCodeAt(i))};
  wstr(0,'RIFF');v.setUint32(4,36+n*2,true);wstr(8,'WAVEfmt ');v.setUint32(16,16,true);
  v.setUint16(20,1,true);v.setUint16(22,1,true);v.setUint32(24,rate,true);
  v.setUint32(28,rate*2,true);v.setUint16(32,2,true);v.setUint16(34,16,true);
  wstr(36,'data');v.setUint32(40,n*2,true);
  let o=44;for(const c of chunks)for(const x of c){v.setInt16(o,Math.max(-1,Math.min(1,x))*32767,true);o+=2}
  return new Blob([buf],{type:'audio/wav'});
}
$('stop').onclick=async()=>{
  setState('transcribing');proc.disconnect();stream.getTracks().forEach(t=>t.stop());await ctx.close();
  log('Recording off.');
  say('Transcribing locally… (CPU Whisper can take a few seconds)',false,'transcribing');
  try{
    const r=await fetch('/api/voice/transcribe',{method:'POST',body:wavBlob()});
    const d=await r.json();
    if(!r.ok)throw new Error(d.error||r.status);
    $('text').value=d.text;
    say('Transcript ready via Whisper :'+d.port+'. Check the text, then Send to swarm.',false,'ready');
  }catch(e){say('Transcription failed: '+e.message,true,'failed')}
  refresh();
};
async function send(dry){
  const target=$('target').value,text=$('text').value.trim();
  if(!text){say('Nothing to send — record, dictate with Win+H, or type first.',true,'failed');return}
  if(!dry){$('confirm').className='';$('confirm').textContent='';}
  say((dry?'Dry-run check':'Sending')+' to '+target+'…',false,'sending');
  try{
    const r=await fetch('/api/voice/dispatch',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text:text,target:target,dry_run:dry})});
    const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);
    if(d.dry_run){
      say('Dry-run OK at '+stamp()+': would send via '+d.backend+' to '+d.target+' pane '+d.pane_id+': “'+d.text+'”',false,'ready');
    }else{
      const msg='✓ Sent to '+d.target+' via '+d.backend+' pane '+d.pane_id+' at '+stamp()+
        '. Reply will appear in that pane; this page does not receive replies.';
      const c=$('confirm');c.textContent=msg;c.className='show';
      say(msg,false,'sent');
    }
  }catch(e){say('Send failed: '+e.message,true,'failed')}
}
$('send').onclick=()=>send(false);$('dry').onclick=()=>send(true);
$('new-project').onclick=async()=>{
  if(!window.confirm('Start a new Pi conversation in the lead pane? This clears the current input line. Make sure the lead is at the Pi prompt and clear any multi-line draft first. Workers stay unchanged.'))return;
  $('confirm').className='';$('confirm').textContent='';
  say('Requesting a fresh lead context…',false,'sending');
  try{
    const r=await fetch('/api/voice/new-project',{method:'POST',headers:{'Content-Type':'application/json'}});
    const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);
    const msg='✓ New Project: sent /new to lead via '+d.backend+' pane '+d.pane_id+
      '. Check the lead pane for the fresh context.';
    const c=$('confirm');c.textContent=msg;c.className='show';
    say(msg,false,'sent');
  }catch(e){say('New Project failed: '+e.message,true,'failed')}
};
$('target').onchange=()=>{window._targetTouched=true;log('Target changed to '+$('target').value+'.');};
setState('idle');log('Voice page ready. Default target: worker3 if present, else lead.');
refresh();
</script></body></html>"""
