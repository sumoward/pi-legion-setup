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
    for port in WHISPER_PORTS:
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


def _herdr_send_input(pane_id, text):
    """Structured pane.send_input: text travels as a JSON field, never
    as a CLI argument, so standalone flags (--session, --remote) and
    leading hyphens reach the pane exactly as written."""
    req = {"id": "voice-dispatch", "method": "pane.send_input",
           "params": {"pane_id": pane_id, "text": text, "keys": ["enter"]}}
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
    resp = json.loads(data.decode() or "{}")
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


def dispatch(text, target="lead", dry_run=False):
    """Send transcript to a swarm pane; dry_run resolves but sends nothing.

    Always reports the backend and pane that received (or would
    receive) the text, so success is never claimed for the wrong place.
    """
    text = (text or "").strip()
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
<title>Pi Swarm Voice (local)</title>
<style>body{background:#fff1e5;color:#33302e;font-family:Georgia,serif;margin:0;padding:28px}
h1{margin:0 0 4px}.sub{color:#0d7680;margin-bottom:20px}
button{font:inherit;padding:12px 22px;margin:4px;cursor:pointer;border:2px solid #990f3d;background:#990f3d;color:#fff}
button.secondary{background:#fff8f0;color:#33302e;border-color:#0d7680}
button:disabled{opacity:.5;cursor:default}
textarea{width:100%;max-width:760px;height:110px;font:inherit;padding:10px;background:#fff8f0}
#status{margin:14px 0;padding:10px 14px;border-left:3px solid #0d7680;background:#fff8f0;max-width:760px}
#status.err{border-color:#990f3d}select{font:inherit;padding:8px}</style></head><body>
<h1>Pi Swarm Voice</h1>
<div class=sub>Local page on the Legion — outside the Muse frame, so Chrome can use the microphone.
Audio goes only to local Whisper on this machine and is not stored.</div>
<div id=status>Checking Whisper…</div>
<button id=rec>● Record</button>
<button id=stop class=secondary disabled>■ Stop &amp; transcribe</button>
<p><textarea id=text placeholder="Transcript appears here. You can also click here and dictate with Win+H, or type."></textarea></p>
<label>Send to <select id=target><option>lead</option><option>worker1</option>
<option>worker2</option><option>worker3</option><option>shell</option></select></label>
<button id=send>Send to swarm</button>
<button id=dry class=secondary>Dry-run check</button>
<script>
const $=id=>document.getElementById(id);
function say(msg,err){const s=$('status');s.textContent=msg;s.className=err?'err':'';s.scrollIntoView({block:'nearest'})}
async function refresh(){
  try{const d=await(await fetch('/api/voice/status')).json();
    const up=d.whisper.filter(w=>w.ok);
    say(up.length?('Whisper ready: '+up.map(w=>':'+w.port+' ('+w.device+')').join(', ')+'. Press Record and speak.')
      :'Whisper is not running on :8765 or :8766. Win+H dictation into the box still works.',!up.length);
  }catch(e){say('Could not check Whisper status: '+e.message,true)}
}
let ctx,stream,proc,chunks=[],rate=16000;
$('rec').onclick=async()=>{
  try{
    stream=await navigator.mediaDevices.getUserMedia({audio:true});
  }catch(e){say('Microphone refused by Chrome ('+e.name+'). Check the site mic permission in Chrome address bar — this page is local, so Chrome can allow it.',true);return}
  ctx=new AudioContext({sampleRate:rate});rate=ctx.sampleRate;
  const src=ctx.createMediaStreamSource(stream);
  proc=ctx.createScriptProcessor(4096,1,1);chunks=[];
  proc.onaudioprocess=e=>chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
  src.connect(proc);proc.connect(ctx.destination);
  $('rec').disabled=true;$('stop').disabled=false;say('Recording… speak now, then Stop & transcribe.');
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
  $('stop').disabled=true;proc.disconnect();stream.getTracks().forEach(t=>t.stop());await ctx.close();
  say('Transcribing locally… (CPU Whisper can take a few seconds)');
  try{
    const r=await fetch('/api/voice/transcribe',{method:'POST',body:wavBlob()});
    const d=await r.json();
    if(!r.ok)throw new Error(d.error||r.status);
    $('text').value=d.text;say('Transcribed via Whisper :'+d.port+'. Check the text, then Send to swarm.');
  }catch(e){say('Transcription failed: '+e.message,true)}
  $('rec').disabled=false;refresh();
};
async function send(dry){
  try{
    const r=await fetch('/api/voice/dispatch',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text:$('text').value,target:$('target').value,dry_run:dry})});
    const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);
    say(d.dry_run?('Dry-run OK: would send via '+d.backend+' to '+d.target+' pane '+d.pane_id+': “'+d.text+'”')
      :('Sent via '+d.backend+' to '+d.target+' pane '+d.pane_id+' ✓'));
  }catch(e){say('Dispatch failed: '+e.message,true)}
}
$('send').onclick=()=>send(false);$('dry').onclick=()=>send(true);
refresh();
</script></body></html>"""
