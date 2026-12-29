"""Switch the Windows Legion's local inference engines without overlapping GPU loads."""
import argparse
from contextlib import contextmanager
import csv
import ctypes
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if __package__:
    from .config_backup import automatic_backup
else:
    from config_backup import automatic_backup


PORTS = {"basalt": 8080, "ollama": 11434, "whisper": 8765, "strata": 8081}
MODELS = {"basalt": "qwen4", "ollama": "qwen3.5:9b"}
# Conservative free-MiB floor from the Legion's measured deltas, before loading.
MIN_FREE = {"basalt": 10500, "ollama": 6600, "whisper": 2000}
OPERATION_ERRORS = (OSError, KeyError, TypeError, ValueError, AttributeError,
                    subprocess.SubprocessError)


class SwitchError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise SwitchError(message)


def request(engine, path, data=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", PORTS[engine], timeout=timeout)
    try:
        conn.request("GET" if data is None else "POST", path,
                     None if data is None else json.dumps(data),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        require(response.status == 200, f"{engine} {path}: HTTP {response.status}")
        value = json.loads(response.read(2**20))
        require(isinstance(value, dict), f"{engine} {path}: expected JSON object")
        return value
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise SwitchError(f"{engine} {path}: {type(exc).__name__}") from exc
    finally:
        conn.close()


def wait_for(description, probe, timeout=90):
    end = time.monotonic() + timeout
    while True:
        try:
            if probe():
                return
        except SwitchError:
            pass
        if time.monotonic() >= end:
            raise SwitchError(f"not ready: {description}")
        time.sleep(1)


def installed(io):
    return any(model.get("name") == MODELS["ollama"]
               for model in io.http("ollama", "/api/tags")["models"])


def whisper_ready(io):
    health = io.http("whisper", "/health")
    return health.get("model") == "large-v3-turbo" and health.get("loaded", True) is True


def ollama_resident(io):
    models = io.http("ollama", "/api/ps")["models"]
    return (len(models) == 1 and models[0].get("name") == MODELS["ollama"] and
            models[0].get("size_vram", 0) > 0)


def basalt_ready(io):
    health = io.http("basalt", "/health")
    return health.get("loaded") is True and health.get("model") == MODELS["basalt"]


def resident(io, profile, state):
    conflicts = ("ollama", "whisper") if profile == "basalt" else ("basalt",)
    if not state[profile] or any(state[name] for name in conflicts):
        return False
    if not io.listening(profile) or (profile == "ollama" and not io.listening("whisper")):
        return False
    try:
        ready = basalt_ready(io) if profile == "basalt" else whisper_ready(io) and ollama_resident(io)
    except (SwitchError, *OPERATION_ERRORS):
        return False
    return ready and io.snapshot() == state


def admission(io, engine):
    gpu = io.gpu()
    io.record("admission", engine=engine, **gpu)
    require(gpu["free_mib"] >= MIN_FREE[engine],
            f"{engine}: need {MIN_FREE[engine]} MiB free")


def absent(io, engine):
    return not io.snapshot()[engine]


def stop(io, engine, before_change):
    if not absent(io, engine):
        io.stop(engine, before_change)
        io.wait(f"{engine} processes and listeners gone", lambda: absent(io, engine))


def smoke(io, profile):
    response = io.http(profile, "/v1/chat/completions", {
        "model": MODELS[profile], "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": 512, "temperature": 0, "stream": False,
    }, timeout=90)
    choices = response.get("choices") or [{}]
    require((choices[0].get("message", {}).get("content") or "").strip(),
            f"{profile}: empty smoke response")


def switch_to(io, profile, before_change=lambda: None):
    io.snapshot()  # Reject unknown/wildcard listeners before mutating anything.
    if profile == "basalt":
        if not absent(io, "ollama"):
            if io.listening("ollama"):
                for model in io.http("ollama", "/api/ps")["models"]:
                    unload = {"model": model["name"], "keep_alive": 0, "stream": False}
                    before_change()
                    io.http("ollama", "/api/generate", unload)
                io.wait("Ollama models unloaded", lambda: io.http("ollama", "/api/ps")["models"] == [])
            stop(io, "ollama", before_change)
        stop(io, "whisper", before_change)
        stop(io, "basalt", before_change)
        if absent(io, "basalt"):
            require(absent(io, "ollama") and absent(io, "whisper"), "conflicting engine restarted")
            admission(io, "basalt")
            io.start("basalt", before_change)
        io.wait("Basalt qwen4 loaded",
                lambda: io.listening("basalt") and basalt_ready(io))
    else:
        stop(io, "basalt", before_change)
        # Rebuild the rollback pair cleanly; never warm a second Ollama model.
        stop(io, "ollama", before_change)
        if absent(io, "whisper"):
            admission(io, "whisper")
            io.start("whisper", before_change)
        io.wait("Whisper listener", lambda: io.listening("whisper"))
        if not whisper_ready(io):
            admission(io, "whisper")
            before_change()
            io.http("whisper", "/admin/load", {}, timeout=90)
        io.wait("Whisper large-v3-turbo", lambda: whisper_ready(io))
        io.start("ollama", before_change)
        io.wait("Ollama /api/tags", lambda: io.listening("ollama") and installed(io))
        require(absent(io, "basalt"), "Basalt restarted before loading Ollama")
        admission(io, "ollama")
        io.http("ollama", "/api/generate",
                {"model": MODELS["ollama"], "keep_alive": -1, "stream": False}, timeout=90)
    smoke(io, profile)
    state = io.snapshot()
    if profile == "basalt":
        require(not state["ollama"] and not state["whisper"], "conflicting process after Basalt load")
    else:
        require(not state["basalt"] and whisper_ready(io), "Basalt present or Whisper not restored")
        require(ollama_resident(io), "Ollama 9B is not the sole GPU-resident model")
    io.record("active", profile=profile, processes=state, **io.gpu())


def switch(io, profile, *, force=False):
    io.preflight(profile)
    state = io.snapshot()
    io.record("before", requested=profile, processes=state, **io.gpu())
    if not force and resident(io, profile, state):
        io.record("unchanged", profile=profile, processes=state)
        return 0
    io.backup()
    changed = False

    def mark_changed():
        nonlocal changed
        changed = True

    try:
        switch_to(io, profile, mark_changed)
    except BaseException as exc:
        if profile != "basalt" or (not changed and not isinstance(exc, Exception)):
            raise
        io.record("rollback", reason=str(exc), target="ollama")
        try:
            switch_to(io, "ollama")
        except BaseException as recovery_error:
            if not isinstance(exc, (SwitchError, *OPERATION_ERRORS)):
                raise exc from recovery_error
            raise
        if not isinstance(exc, (SwitchError, *OPERATION_ERRORS)):
            raise
        return 2
    return 0


def warm_selected(io, profile, *, skip_preload=False):
    started = time.monotonic()

    def phase(name):
        io.record(name, profile=profile, timestamp=datetime.now(timezone.utc).isoformat(),
                  elapsed_ms=round((time.monotonic() - started) * 1000))

    def safe_state():
        state = io.snapshot()
        conflicts = ("ollama", "whisper", "strata") if profile == "basalt" else ("basalt", "strata")
        require(not any(state[name] for name in conflicts), "conflicting engine present; switch profiles first")
        return state

    if not safe_state()[profile]:
        if profile == "basalt":
            admission(io, profile)
        io.start(profile, lambda: None)
    io.wait(f"{profile} listener", lambda: io.listening(profile))
    phase("listener-up")
    if skip_preload:
        return
    safe_state()
    if profile == "basalt":
        io.wait("Basalt model", lambda: basalt_ready(io))
    else:
        io.wait("Ollama installed model", lambda: installed(io))
        if not ollama_resident(io):
            require(not io.http("ollama", "/api/ps")["models"],
                    "Ollama has another model or a non-GPU load; switch profiles first")
            admission(io, profile)
            io.http(profile, "/api/generate",
                    {"model": MODELS[profile], "keep_alive": "30m", "stream": False}, timeout=90)
        io.wait("Ollama GPU-resident model", lambda: ollama_resident(io))
    phase("model-ready")
    safe_state()
    smoke(io, profile)
    phase("first-completion")


def command(argv, *, timeout=30, **kwargs):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, **kwargs)
    require(result.returncode == 0, f"{Path(argv[0]).name} exited {result.returncode}")
    return result.stdout


def windows_argv(line):
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    length = ctypes.c_int()
    result = parse(line, ctypes.byref(length))
    require(result, "cannot parse Windows command line")
    try:
        return result[:length.value]
    finally:
        free(result)


def basalt_children(processes, roots):
    """Python processes below basalt.exe, parents first: one of them holds the port."""
    by_pid = {item["ProcessId"]: item for item in processes}
    children = []
    level = set(roots)
    seen = set(level)
    while level:
        # Windows reuses PIDs, so a parent must be older than its child.
        level = {pid for pid, item in by_pid.items()
                 if pid not in seen and item.get("ParentProcessId") in level and item.get("Created")
                 and 0 < (by_pid[item["ParentProcessId"]].get("Created") or 0) <= item["Created"]}
        seen |= level
        children += sorted(pid for pid in level if by_pid[pid]["Name"].lower() == "python.exe")
    return children


class Windows:
    http = staticmethod(request)
    wait = staticmethod(wait_for)
    strata_runtime = None

    def __init__(self, args, evidence):
        self.log = evidence
        self.basalt = args.basalt_dir.resolve() / "bin" / "basalt.exe"
        self.model = self.basalt.parents[1] / "models" / "Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt"
        self.ollama = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ollama" / "ollama.exe"
        self.whisper_scripts = [path.resolve() for path in
                                (args.whisper_watchdog, args.whisper_server) if path]
        self.launcher = (Path(os.environ["APPDATA"]) /
                         "Microsoft/Windows/Start Menu/Programs/Startup/LegionWhisperService.cmd")

    def record(self, event, **fields):
        line = json.dumps({"event": event, **fields})
        print(line, flush=True)
        with self.log.open("a", encoding="utf-8") as out:
            out.write(line + "\n")

    def backup(self):
        backup = automatic_backup(Path.home().resolve(strict=True), "windows")
        self.record("backup", path=str(backup) if backup else None)

    def preflight(self, profile):
        paths = [self.ollama, self.launcher, *self.whisper_scripts]
        if profile == "basalt":
            paths += [self.basalt, self.model, self.basalt.parents[1] / "basalt_config.json"]
        require(all(path.is_file() for path in paths), "required engine or Whisper files missing")
        self.gpu()
        self.snapshot()
        if profile == "basalt":
            command([str(self.basalt), "config", "check"], cwd=self.basalt.parents[1])

    def scan(self, check_listeners=True):
        data = json.loads(command(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference='Stop'; "
            "$p=@(Get-CimInstance Win32_Process | Select-Object Name,ProcessId,ParentProcessId,ExecutablePath,"
            "CommandLine,@{n='Created';e={$_.CreationDate.Ticks}}); "
            "$l=@(Get-NetTCPConnection -State Listen | Select-Object LocalAddress,LocalPort,OwningProcess); "
            "@{processes=$p;listeners=$l} | ConvertTo-Json -Depth 4 -Compress"]))
        found = {name: [] for name in PORTS}
        owned = {name: set() for name in PORTS}
        # Record ordered tiers: watchdog before server; desktop Ollama before its daemon.
        ordered = {name: [] for name in PORTS}
        for item in data["processes"]:
            name = item["Name"].lower()
            path = Path(item["ExecutablePath"] or "")
            pid = item["ProcessId"]
            if self.strata_runtime and path.is_relative_to(self.strata_runtime):
                ordered["strata"].append((name != "python.exe", pid))
            elif not check_listeners:
                continue
            elif name in {"ollama.exe", "ollama app.exe"}:
                require(path in {self.ollama, self.ollama.with_name("ollama app.exe")},
                        f"unrecognized Ollama process: PID {pid}")
                ordered["ollama"].append((name != "ollama app.exe", pid))
            elif name == "basalt.exe":
                # Windows hides the path of a program that the boot task started from a normal shell.
                require(item["ExecutablePath"], f"Basalt (PID {pid}) was started by the boot task, "
                                                "so this needs an administrator PowerShell")
                require(path == self.basalt, f"unrecognized Basalt process: PID {pid}")
                ordered["basalt"].append((0, pid))
            elif self.whisper_scripts and name in {"python.exe", "pythonw.exe"} and item["CommandLine"]:
                argv = windows_argv(item["CommandLine"])[1:]
                if "--cpu" in argv:
                    continue  # CPU Whisper on :8766 uses no VRAM, so it may run beside any engine.
                for priority, script in enumerate(self.whisper_scripts):
                    if any(Path(arg) == script for arg in argv):
                        ordered["whisper"].append((priority, pid))
                        break
        for engine, procs in ordered.items():
            found[engine] = [pid for _, pid in sorted(procs)]
        found["basalt"] += basalt_children(data["processes"], found["basalt"])
        names = {item["ProcessId"]: item["Name"] for item in data["processes"]}
        for listener in data["listeners"] if check_listeners else ():
            for engine, port in PORTS.items():
                if listener["LocalPort"] == port:
                    pid = listener["OwningProcess"]
                    if engine == "whisper" and not self.whisper_scripts:
                        found[engine].append(pid)
                    require(listener["LocalAddress"] == "127.0.0.1" and pid in found[engine],
                            f"{engine}: unsafe or unrecognized listener on port {port} "
                            f"(PID {pid}, {names.get(pid, 'unknown program')}, {listener['LocalAddress']})")
                    owned[engine].add(pid)
        return found, owned

    def snapshot(self):
        processes, _ = self.scan()
        return processes

    def listening(self, engine):
        _, listeners = self.scan()
        return bool(listeners[engine])

    def gpu(self):
        output = command(["nvidia-smi", "--query-gpu=memory.total,memory.free",
                          "--format=csv,noheader,nounits"])
        rows = list(csv.reader(output.splitlines()))
        require(len(rows) == 1 and len(rows[0]) == 2, "expected one NVIDIA GPU")
        total, free = map(int, rows[0])
        require(0 <= free <= total, "invalid NVIDIA GPU memory reading")
        return {"total_mib": total, "free_mib": free}

    def stop(self, engine, before_change):
        def pids():
            return (self.scan(check_listeners=False)[0] if engine == "strata" else self.snapshot())[engine]

        if engine == "basalt":
            # Stop the whole tree at once: a child left without basalt.exe is an unrecognized listener.
            # The caller waits for the processes to go, which also catches a failed taskkill.
            running = pids()
            if running:
                before_change()
                subprocess.run(["taskkill.exe", "/F", "/T", *(arg for pid in running for arg in ("/PID", str(pid)))],
                               capture_output=True, timeout=30)
            return
        for pid in pids():
            if pid not in pids():
                continue
            before_change()
            result = subprocess.run(["taskkill.exe", "/F", "/PID", str(pid)], capture_output=True,
                                    timeout=30)
            require(result.returncode == 0 or pid not in pids(),
                    f"failed to stop {engine} PID {pid}")

    def start(self, engine, before_change):
        if engine == "whisper":
            before_change()
            os.startfile(self.launcher, arguments="gpu")  # Without it the launcher exits, as at sign-in.
            return
        env = os.environ.copy()
        if engine == "basalt":
            # The config names the model "qwen4"; without it Basalt reports the file name.
            cwd = self.basalt.parents[1]
            argv = [str(self.basalt), "serve", "--config", str(cwd / "basalt_config.json"),
                    "--drafter", "mtp", "--ple-io", "direct"]
        else:
            argv = [str(self.ollama), "serve"]
            cwd = self.ollama.parent
            env.update(OLLAMA_HOST="127.0.0.1:11434", OLLAMA_NO_CLOUD="1", OLLAMA_CONTEXT_LENGTH="32768")
        with self.log.with_suffix(f".{engine}.log").open("ab") as log:
            before_change()
            subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)


@contextmanager
def backend_lock():
    import msvcrt

    with (Path.home() / ".pi-legion-backend.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", nargs="?", default="basalt", choices=("basalt", "ollama", "strata"))
    parser.add_argument("--basalt-dir", type=Path, default=Path.home() / "basalt")
    parser.add_argument("--whisper-watchdog", type=Path)
    parser.add_argument("--whisper-server", type=Path)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--force", action="store_true", help="switch and smoke-test even if already resident")
    parser.add_argument("--autostart", action="store_true", help="warm only the requested backend; never switch")
    parser.add_argument("--skip-preload", action="store_true", help="autostart: stop after listener verification")
    args = parser.parse_args()
    if args.profile == "strata":
        parser.error("experimental Strata is disabled (Prompt 10); no probe or switch performed")
    if (args.autostart and args.force) or (args.skip_preload and not args.autostart):
        parser.error("--force is for switches; --skip-preload is for autostart")
    if (sys.platform != "win32" or not args.evidence or
            (not args.autostart and not all((args.whisper_watchdog, args.whisper_server)))):
        parser.error("run on Windows with --evidence (switches also need both verified Whisper script paths)")
    io = Windows(args, args.evidence.resolve())
    try:
        with backend_lock():
            if args.autostart:
                warm_selected(io, args.profile, skip_preload=args.skip_preload)
                return 0
            return switch(io, args.profile, force=args.force)
    except (SwitchError, *OPERATION_ERRORS) as exc:
        print(f"{'Backend autostart' if args.autostart else 'Profile switch'} failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
