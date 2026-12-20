"""Schedule local Legion engines without overlapping incompatible GPU loads."""
import argparse
import csv
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import heapq
from itertools import count
import json
from pathlib import Path
import sys
from typing import Callable, Iterator

if __package__:
    from . import backend_profile as backend, strata_trial
else:
    import backend_profile as backend
    import strata_trial


@dataclass(frozen=True)
class Mode:
    name: str
    engines: tuple[tuple[str, str], ...]
    min_free_vram_mib: int
    min_free_ram_mib: int
    opt_in: bool = False


WHISPER = ("whisper", "large-v3-turbo")
MODES = {
    "A": Mode("Everyday Swarm", (WHISPER, ("ollama", "qwen3.5:9b")), 8600, 4096),
    "B": Mode("Basalt Default", (("basalt", "qwen4"),), 10500, 4096),
    "C": Mode("Ollama Heavy", (("ollama", "qwen3.8:27b"),), 9000, 12288),
    "D": Mode("Strata Trial", (("strata", "qwen3.8-flash-next-iq3_xxs"),), 9500, 12288, True),
    "E": Mode("Dictation / Idle", (WHISPER,), 2000, 2048),
}
PRIORITIES = {"dictation": 0, "interactive": 1, "batch": 2}
GPU_QUERY = ("memory.used,memory.total,memory.free,temperature.gpu,utilization.gpu,"
             "clocks_throttle_reasons.active")
GPU_IDLE_REASON = 0x1
ERRORS = (backend.SwitchError, *backend.OPERATION_ERRORS)


class ContentionError(backend.SwitchError):
    pass


def parse_gpu(output):
    rows = list(csv.reader(output.splitlines(), skipinitialspace=True))
    backend.require(len(rows) == 1 and len(rows[0]) == 6, "expected one NVIDIA GPU")
    used, total, free = map(int, rows[0][:3])
    backend.require(total > 0 and 0 <= used <= total and 0 <= free <= total,
                    "invalid NVIDIA GPU memory reading")
    temp, busy, reasons = (field.strip() for field in rows[0][3:])
    missing = {"N/A", "[N/A]", "[Not Supported]"}
    return {
        "used_mib": used, "total_mib": total, "free_mib": free,
        "utilization_pct": 100 * used / total,
        "gpu_utilization_pct": None if busy in missing else int(busy),
        "temp_c": None if temp in missing else int(temp),
        "throttle_reasons": None if reasons in missing else reasons,
        "throttle_active": None if reasons in missing else (int(reasons, 16) & ~GPU_IDLE_REASON) != 0,
    }


def free_ram_mib():
    if sys.platform == "win32":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total_phys", ctypes.c_uint64), ("avail_phys", ctypes.c_uint64),
                        ("rest", ctypes.c_uint64 * 5)]

        status = MemoryStatus()
        status.size = ctypes.sizeof(status)
        query = ctypes.windll.kernel32.GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(MemoryStatus)]
        query.restype = ctypes.c_int
        if not query(ctypes.byref(status)):
            raise ctypes.WinError()
        return status.avail_phys // 1024**2
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    raise backend.SwitchError("MemAvailable not found in /proc/meminfo")


class SchedulerIO:
    def __init__(self, log_path):
        self.log_path = Path(log_path)

    def record(self, event, **fields):
        row = {"utc": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
        with self.log_path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(row, allow_nan=False) + "\n")

    def resources(self):
        gpu = parse_gpu(backend.command(
            ["nvidia-smi", f"--query-gpu={GPU_QUERY}", "--format=csv,noheader,nounits"]))
        return {"gpu": gpu, "ram_free_mib": free_ram_mib()}

    def prepare(self, mode):
        pass

    def inventory(self):
        """Map running engines to their ready model, or None if not ready."""
        raise NotImplementedError

    def retain(self, engine, model):
        pass

    def load(self, engine, model, check_resources):
        raise NotImplementedError

    def unload(self, engine):
        raise NotImplementedError


class WindowsIO(SchedulerIO):
    def __init__(self, args):
        super().__init__(args.log.resolve())
        self.trial_prepared = False
        self.host = (
            strata_trial.TrialWindows(argparse.Namespace(**vars(args), evidence=self.log_path),
                                      json.loads(strata_trial.PIN.read_text(encoding="utf-8")))
            if args.trial_dir else backend.Windows(args, self.log_path)
        )
        self.host.record = self.record

    def prepare(self, mode):
        engines = dict(mode.engines)
        self.host.preflight("basalt" if "basalt" in engines else "ollama")
        if "strata" in engines:
            backend.require(isinstance(self.host, strata_trial.TrialWindows),
                            "Mode D requires --trial-dir with staged pinned artifacts")
            backend.require(engines["strata"] == self.host.pin["model"], "Strata mode differs from pin")
            if not self.trial_prepared:
                self.host.prepare()
                self.trial_prepared = True

    def ready(self, engine):
        if engine == "ollama":
            models = self.host.http(engine, "/api/ps")["models"]
            if len(models) == 1 and models[0].get("size_vram", 0) > 0:
                return models[0]["name"]
        elif engine == "whisper" and backend.whisper_ready(self.host):
            return WHISPER[1]
        elif engine == "basalt" and self.host.http(engine, "/health").get("loaded") is True:
            return backend.MODELS["basalt"]
        elif engine == "strata":
            model = self.host.pin["model"]
            if strata_trial.model_ready(self.host.http(engine, "/v1/models"), model):
                return model
        return None

    def inventory(self):
        state, listeners = self.host.scan()
        return {engine: self.ready(engine) if listeners[engine] else None
                for engine, pids in state.items() if pids}

    def unload(self, engine):
        if engine == "ollama" and self.host.listening(engine):
            for model in self.host.http(engine, "/api/ps")["models"]:
                self.host.http(engine, "/api/generate",
                               {"model": model["name"], "keep_alive": 0, "stream": False})
            self.host.wait("Ollama models unloaded",
                           lambda: self.host.http(engine, "/api/ps")["models"] == [])
        backend.stop(self.host, engine, lambda: None)

    def pin_ollama(self, model):
        self.host.http("ollama", "/api/generate",
                       {"model": model, "keep_alive": -1, "stream": False}, timeout=90)

    def retain(self, engine, model):
        if engine == "ollama":
            backend.require(self.ready(engine) == model, "Ollama model no longer resident")
            self.pin_ollama(model)

    def load(self, engine, model, check_resources):
        if engine == "strata":
            admit(self, "D", 10240, 42 * 1024, engine)
            self.host.admit()
            admit(self, "D", 10240, 42 * 1024, engine)
            self.host.start_trial()
        else:
            self.host.start(engine, lambda: None)
        self.host.wait(f"{engine} listener", lambda: self.host.listening(engine))
        if engine == "ollama":
            models = self.host.http(engine, "/api/tags")["models"]
            backend.require(any(item.get("name") == model for item in models),
                            f"{model} must already be installed")
            check_resources()
            self.pin_ollama(model)
        elif engine == "whisper" and not backend.whisper_ready(self.host):
            check_resources()
            self.host.http(engine, "/admin/load", {}, timeout=90)
        self.host.wait(f"{engine} ready with {model}", lambda: self.ready(engine) == model)


def requested_mode(code, allow_strata):
    mode = MODES[code]
    backend.require(not mode.opt_in or allow_strata, "Mode D requires --allow-strata")
    return mode


def admit(io, code, min_vram, min_ram, engine=None):
    status = io.resources()
    fields = {"mode": code, "engine": engine, "min_free_vram_mib": min_vram,
              "min_free_ram_mib": min_ram, **status}
    io.record("admission", **fields)
    if status["gpu"]["free_mib"] < min_vram or status["ram_free_mib"] < min_ram:
        io.record("contention", alert="oom_guard", **fields)
        raise ContentionError(f"Mode {code} needs {min_vram} MiB free VRAM and {min_ram} MiB free RAM")


def switch_mode(io, code, *, allow_strata=False):
    mode = requested_mode(code, allow_strata)
    target = dict(mode.engines)
    state = io.inventory()
    io.record("before", mode=code, engines=state, **io.resources())
    if state != target:
        io.prepare(mode)
        for engine, model in state.items():
            if engine not in target or target[engine] != model:
                io.unload(engine)
                io.record("unload", mode=code, engine=engine, model=model)
        state = io.inventory()
        backend.require(all(engine in target and model == target[engine] for engine, model in state.items()),
                        "conflicting engine still running after unload")
    retained = list(state.items())
    pending = [(engine, model) for engine, model in mode.engines if engine not in state]
    reserved_vram = mode.min_free_vram_mib
    if code == "A":
        floors = {"whisper": MODES["E"].min_free_vram_mib, "ollama": backend.MIN_FREE["ollama"]}
        reserved_vram = sum(floors[engine] for engine, _ in pending)
    attempted = []
    try:
        for engine, model in pending:
            def check_resources():
                others = {name: value for name, value in io.inventory().items() if name != engine}
                backend.require(others == state, "engine state changed before model load")
                admit(io, code, reserved_vram, mode.min_free_ram_mib, engine)

            backend.require(io.inventory() == state, "engine state changed before load")
            check_resources()
            attempted.append(engine)
            io.load(engine, model, check_resources)
            io.record("load", mode=code, engine=engine, model=model)
            state[engine] = model
            if code == "A":
                reserved_vram -= floors[engine]
        for engine, model in retained:
            io.retain(engine, model)
        backend.require(io.inventory() == target, "engine state changed during switch")
    except (*ERRORS, KeyboardInterrupt):
        for engine in reversed(attempted):
            try:
                io.unload(engine)
                io.record("unload", mode=code, engine=engine, reason="switch_failed")
            except ERRORS as exc:
                io.record("cleanup_failed", mode=code, engine=engine, reason=str(exc))
        raise
    io.record("active", mode=code, engines=target, **io.resources())


@dataclass
class Job:
    name: str
    mode: str
    steps: Callable[[], Iterator[None]]
    iterator: Iterator[None] | None = None
    paused: bool = False


class Scheduler:
    """Single-owner queue. Jobs yield only after all in-flight engine work is complete."""

    def __init__(self, io, *, allow_strata=False):
        self.io = io
        self.allow_strata = allow_strata
        self.queue = []
        self.sequence = count()

    def submit(self, lane, name, mode, steps):
        requested_mode(mode, self.allow_strata)
        heapq.heappush(self.queue, (PRIORITIES[lane], next(self.sequence), Job(name, mode, steps)))
        self.io.record("queued", job=name, mode=mode, lane=lane)

    def run(self):
        while self.queue:
            entry = heapq.heappop(self.queue)
            priority, _, job = entry
            try:
                switch_mode(self.io, job.mode, allow_strata=self.allow_strata)
            except ContentionError:
                self.io.record("refused", job=job.name, mode=job.mode, reason="oom_guard")
                continue
            if job.iterator is None:
                self.io.record("started", job=job.name, mode=job.mode)
                job.iterator = iter(job.steps())
            elif job.paused:
                self.io.record("resumed", job=job.name, mode=job.mode)
                job.paused = False
            while True:
                try:
                    next(job.iterator)
                except StopIteration:
                    self.io.record("finished", job=job.name, mode=job.mode)
                    break
                if self.queue and self.queue[0][0] < priority:
                    incoming = self.queue[0][2]
                    if incoming.mode != job.mode:
                        self.io.record("contention", alert="preemption", job=job.name, mode=job.mode,
                                       incoming_job=incoming.name, incoming_mode=incoming.mode)
                    self.io.record("paused", job=job.name, mode=job.mode)
                    job.paused = True
                    heapq.heappush(self.queue, entry)
                    break


class SimulatedIO(SchedulerIO):
    def __init__(self, log_path):
        super().__init__(log_path)
        self.engines = {}
        self.free_vram = 12227

    def resources(self):
        used = 12227 - self.free_vram + sum(
            {"whisper": 2000, "basalt": 10500, "ollama": 6600}[engine]
            for engine in self.engines
        )
        return {"gpu": parse_gpu(f"{used},12227,{12227 - used},50,0,0x0"),
                "ram_free_mib": 32768}

    def inventory(self):
        return self.engines.copy()

    def unload(self, engine):
        del self.engines[engine]

    def load(self, engine, model, check_resources):
        backend.require(not self.engines or (engine == "ollama" and self.engines == dict((WHISPER,))),
                        "simulated incompatible load")
        self.engines[engine] = model


def simulate_contention(log_path="events.jsonl"):
    io = SimulatedIO(log_path)
    scheduler = Scheduler(io)

    def dictation():
        io.record("checkpoint", job="dictation")
        yield

    def interactive():
        scheduler.submit("dictation", "dictation", "E", dictation)
        yield
        io.record("checkpoint", job="interactive")

    def batch():
        scheduler.submit("interactive", "interactive", "A", interactive)
        yield
        io.record("checkpoint", job="batch")

    io.record("simulation_started", simulated=True)
    scheduler.submit("batch", "batch", "B", batch)
    scheduler.run()
    switch_mode(io, "E")
    io.free_vram = 2500
    scheduler.submit("batch", "low-vram", "C", batch)
    scheduler.run()
    io.record("simulation_finished", simulated=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status")
    switch = sub.add_parser("switch")
    simulate = sub.add_parser("simulate-contention")
    for command in (status, switch, simulate):
        command.add_argument("--log", type=Path, default=Path("events.jsonl"))
    switch.add_argument("mode", choices=MODES)
    switch.add_argument("--allow-strata", action="store_true")
    switch.add_argument("--dry-run", action="store_true")
    switch.add_argument("--basalt-dir", type=Path, default=Path.home() / "basalt")
    switch.add_argument("--whisper-watchdog", type=Path)
    switch.add_argument("--whisper-server", type=Path)
    switch.add_argument("--trial-dir", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "simulate-contention":
            simulate_contention(args.log)
            print(f"Mock contention evidence: {args.log}")
        elif args.command == "status":
            io = SchedulerIO(args.log)
            snapshot = io.resources()
            io.record("status", **snapshot)
            print(json.dumps(snapshot, indent=2))
        else:
            mode = requested_mode(args.mode, args.allow_strata)
            if args.dry_run:
                plan = {"mode": args.mode, "engines": dict(mode.engines),
                        "min_free_vram_mib": mode.min_free_vram_mib,
                        "min_free_ram_mib": mode.min_free_ram_mib}
                SchedulerIO(args.log).record("dry_run", **plan)
                print(json.dumps(plan, indent=2))
                return 0
            backend.require(sys.platform == "win32" and args.whisper_watchdog and args.whisper_server,
                            "run switch on Windows with both verified Whisper script paths")
            if args.trial_dir:
                backend.require(not args.log.resolve().is_relative_to(args.trial_dir.resolve()),
                                "keep scheduler evidence outside the Strata trial directory")
            with backend.backend_lock():
                switch_mode(WindowsIO(args), args.mode, allow_strata=args.allow_strata)
            print(f"Mode {args.mode} active; evidence: {args.log}")
    except ERRORS as exc:
        print(f"VRAM scheduler: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
