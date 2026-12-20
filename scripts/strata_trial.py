"""Run the pinned, one-lane Windows Strata trial and restore Ollama + Whisper on exit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

if __package__:
    from . import backend_profile as backend
else:
    import backend_profile as backend


PIN = Path(__file__).resolve().parents[1] / "config/strata-trial.json"
GIB = 1024**3


def verified_artifacts(folder, pin):
    paths = []
    for entry in pin["artifacts"]:
        path = folder / entry["file"]
        backend.require(path.is_file() and path.resolve() == path,
                        f"missing or redirected pinned artifact: {entry['file']}")
        with path.open("rb") as source:
            digest = hashlib.sha256()
            for chunk in iter(lambda: source.read(8 * 1024**2), b""):
                digest.update(chunk)
        backend.require(digest.hexdigest() == entry["sha256"],
                        f"SHA-256 mismatch: {entry['file']}")
        paths.append(path)
    backend.require(set(paths[2].parent.iterdir()) == set(paths[2:]),
                    "the model folder must contain only the pinned GGUF shards")
    return paths


def model_ready(payload, model):
    return isinstance(payload.get("data"), list) and [
        entry.get("id") for entry in payload["data"] if isinstance(entry, dict)
    ] == [model] and len(payload["data"]) == 1


def restore(io):
    io.stop("strata", lambda: None)
    io.wait("Strata processes and listener gone", lambda: backend.absent(io, "strata"))
    io.record("rollback", target="ollama")
    backend.switch_to(io, "ollama")


def run_trial(io):
    io.preflight("ollama")
    backend.require(backend.absent(io, "strata"), "an existing Strata process must be removed first")
    io.prepare()
    try:
        for engine in ("basalt", "ollama", "whisper"):
            backend.stop(io, engine, lambda: None)
        io.admit()
        backend.require(not any(io.snapshot().values()), "an engine restarted before Strata launch")
        io.start_trial()
        io.wait("only the pinned Strata model on 127.0.0.1:8081", lambda:
                io.listening("strata") and model_ready(io.http("strata", "/v1/models"), io.pin["model"]))
        payload = io.http("strata", "/v1/chat/completions", {
            "model": io.pin["model"], "messages": [{"role": "user", "content": "Reply with OK."}],
            "temperature": 0, "max_tokens": 512, "stream": False,
        }, timeout=180)
        backend.require((payload.get("choices") or [{}])[0].get("message", {}).get("content", "").strip(),
                        "Strata produced no smoke response")
        state = io.snapshot()
        backend.require(not any(state[name] for name in ("basalt", "ollama", "whisper")),
                        "a conflicting engine restarted after Strata launched")
        io.record("active", profile="strata", processes=state)
        try:
            io.monitor()
        except KeyboardInterrupt:
            pass
    finally:
        restore(io)


class TrialWindows(backend.Windows):
    def __init__(self, args, pin):
        super().__init__(args, args.evidence.resolve())
        self.pin = pin
        self.root = args.trial_dir.resolve()
        self.strata_runtime = self.root / "runtime"
        self.control = self.strata_runtime / "control"
        self.data = self.strata_runtime / "data"
        self.env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE",
        }}
        self.env.update({
            key: str(self.strata_runtime / name) for key, name in {
                "TEMP": "temp", "TMP": "temp", "APPDATA": "appdata", "LOCALAPPDATA": "local",
                "HOME": "home", "USERPROFILE": "home", "STRATA_HOME": "home",
                "STRATA_COMPONENTS_DIR": "components", "STRATA_DATA_DIR": "data",
                "STRATA_UPDATE_FEED": "offline-feed",
            }.items()
        })
        self.env.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1", STRATA_OFFLINE="1",
                        HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", PIP_NO_INDEX="1")

    def cli(self, *args, timeout=120):
        return backend.command(
            [str(self.control / "python/python.exe"), str(self.control / "strata.py"), *map(str, args)],
            cwd=self.control, env=self.env, timeout=timeout,
        )

    def prepare(self):
        backend.require(not self.strata_runtime.exists(), "remove the previous trial runtime first")
        backend.require(shutil.disk_usage(self.root).free >= 20 * GIB,
                        "trial needs 20 GiB free SSD space after staging the artifacts")
        control, engine, first_shard, *_ = verified_artifacts(self.root / "artifacts", self.pin)
        self.record("verified_artifacts", release=self.pin["release"], model_revision=self.pin["model_revision"],
                    quantization=self.pin["quantization"], artifacts=self.pin["artifacts"])
        self.control.mkdir(parents=True)
        for name in ("temp", "appdata", "local", "home", "offline-feed"):
            (self.strata_runtime / name).mkdir()
        backend.command(["tar.exe", "-xf", str(control), "-C", str(self.control)], timeout=120)
        self.cli("components", "install-file", engine)
        self.launch_args = (
            "launch", "--family", "qwen", "--model", self.pin["quantization"],
            "--model-path", first_shard.parent, "--data-dir", self.data, "--context", "128k",
            "--vision", "off", "--parallel", "1", "--drafting", "off", "--tune", "skip",
            "--access", "local", "--port", "8081", "--no-api-key", "--no-tui",
        )

    def sample(self):
        ram_kib = int(backend.command(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                       "(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory"]).strip())
        gpu = backend.command(["nvidia-smi", "--query-gpu=memory.free,temperature.gpu",
                               "--format=csv,noheader,nounits"])
        vram_mib, temp_c = map(int, gpu.strip().split(","))
        fields = {"ram_free_mib": ram_kib // 1024, "vram_free_mib": vram_mib,
                  "gpu_temp_c": temp_c, "disk_free_bytes": shutil.disk_usage(self.root).free}
        return fields

    def admit(self):
        fields = self.sample()
        self.record("admission", engine="strata", **fields)
        backend.require(fields["ram_free_mib"] >= 42 * 1024 and fields["vram_free_mib"] >= 10240,
                        "trial needs 42 GiB free host RAM and 10 GiB free VRAM")
        backend.require(fields["disk_free_bytes"] >= 20 * GIB,
                        "trial needs 20 GiB free SSD space after staging the artifacts")
        plan = json.loads(self.cli(*self.launch_args, "--plan", "--output", "json"))["plan"]
        download = plan["download"]
        backend.require(download.get("gb") == 0 and not download.get("parts") and
                        download.get("engine_usable") is True,
                        "Strata plan did not prove the engine and model can launch without downloading")
        self.record("launch_plan", plan=plan)

    def start_trial(self):
        argv = [str(self.control / "python/python.exe"), str(self.control / "strata.py"),
                *map(str, self.launch_args), "--yes"]
        with self.log.with_suffix(".strata.log").open("ab") as log:
            child = subprocess.run(argv, cwd=self.control, env=self.env, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT, timeout=1800,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        backend.require(child.returncode == 0, "Strata launch failed; see the .strata.log file")

    def monitor(self):
        print("Strata trial running; close the WSL trial pane, then press Ctrl+C here to restore Ollama + Whisper.",
              flush=True)
        while True:
            state, listeners = self.scan()
            backend.require(listeners["strata"] and not any(state[name] for name in ("basalt", "ollama", "whisper")),
                            "Strata stopped listening or a conflicting engine restarted")
            self.record("sample", utc=time.time(), **self.sample())
            time.sleep(10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-dir", required=True, type=Path)
    parser.add_argument("--whisper-watchdog", required=True, type=Path)
    parser.add_argument("--whisper-server", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--recover", action="store_true", help="stop an orphaned trial before restoring Ollama")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("run the pinned trial in Windows PowerShell on the Legion")
    try:
        root, evidence = args.trial_dir.resolve(), args.evidence.resolve()
        backend.require(root.is_dir() and evidence.parent.is_dir() and not evidence.is_relative_to(root),
                        "create the trial directory and a separate evidence directory first")
        io = TrialWindows(args, json.loads(PIN.read_text(encoding="utf-8")))
        with backend.backend_lock():
            if args.recover:
                backend.require((io.control / "strata.py").is_file(), "expected the original trial runtime directory")
                restore(io)
            else:
                run_trial(io)
    except (backend.SwitchError, *backend.OPERATION_ERRORS) as exc:
        print(f"Strata trial failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
