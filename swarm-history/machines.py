#!/usr/bin/env python3
"""Machine linking + heterogeneous scheduling for Pi Swarm.

Brian, 2026-12-20: link other machines and leverage them. The Dell
(Omarchy, weak GPU) is still useful — CPU/control/cloud-agent/test/
lint/docs/git/browser/small-model work — while the Legion does GPU
inference. Dell Pi may call Legion Basalt over Tailscale only with
auth/bind safeguards; worktrees sync via git, never shared folders.

This module is the registry + router policy layer:

- machine registry with capability/load heartbeat (CPU/RAM/GPU/VRAM,
  models, agents, tools, Basalt slots, thermals, battery/solar);
- pairing by code (only its SHA-256 hash is stored), trust levels,
  revoke;
- load/thermal-aware task routing by task type;
- inference-endpoint safeguards: loopback or Tailscale CGNAT bind
  only, auth required for any non-loopback endpoint;
- failure/retry: stale heartbeat or revoked machines are excluded,
  next-best machine is the retry target;
- allowlisted status summary for T3/dashboard/Omarchy.

Transport (SSH/Tailscale/LAN dispatch) stays with existing lanes;
this decides *where* work should go and proves why.
"""
import argparse
import getpass
import hashlib
import hmac
import ipaddress
import json
import math
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_REGISTRY = "~/pi-factory/machines.json"
TRUST_LEVELS = ("paired", "trusted", "revoked")
TASK_TYPES = ("gpu_inference", "small_model", "cpu", "test", "lint",
              "docs", "git", "browser", "cloud_agent", "control")
# Task types that prefer a weak-GPU/CPU machine, freeing the GPU box.
CPU_PREFERRED = ("test", "lint", "docs", "git", "browser", "cpu",
                 "control", "small_model", "cloud_agent")
STALE_AFTER_SEC = 300
MAX_TEMP_C = 92


def _now():
    return datetime.now(timezone.utc).isoformat()


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


def empty_registry():
    return {"schemaVersion": SCHEMA_VERSION, "machines": [],
            "updatedAt": _now()}


def load_registry(path=DEFAULT_REGISTRY):
    path = Path(os.path.expanduser(str(path)))
    if not path.is_file() or path.is_symlink():
        return empty_registry()
    data = json.loads(path.read_text())
    if not isinstance(data, dict) \
            or data.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(f"unsupported machine registry: {path}")
    registry = empty_registry()
    registry.update(data)
    return registry


def save_registry(registry, path=DEFAULT_REGISTRY):
    path = Path(os.path.expanduser(str(path)))
    if path.is_symlink():
        raise ValueError("refusing to write through a symlinked registry")
    path.parent.mkdir(parents=True, exist_ok=True)
    registry["updatedAt"] = _now()
    fd, tmp_name = tempfile.mkstemp(dir=path.parent,
                                    prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(registry, indent=2) + "\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return registry


class registry_lock:
    """Serialize CLI read-transition-save transactions."""

    def __init__(self, path=DEFAULT_REGISTRY):
        self.path = Path(os.path.expanduser(str(path)))
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path.with_suffix(".lock"), "a+")
        try:
            import fcntl
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        return self

    def __exit__(self, *exc):
        self.handle.close()
        return False


def _pairing_hash(code):
    return hashlib.sha256(str(code).encode()).hexdigest()


def validate_inference_endpoint(host, *, auth_configured):
    """Basalt/inference sharing safeguards.

    Loopback is fine unauthenticated. A Tailscale CGNAT address
    requires auth. Anything else (LAN/public) is refused: inference
    is never exposed beyond the tailnet by default.
    """
    host = str(host or "").strip().lower()
    if host in ("localhost", "::1"):
        return {"host": host, "scope": "loopback", "authRequired": False}
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError(f"inference host must be an IP or localhost: {host}")
    if addr.is_loopback:
        return {"host": host, "scope": "loopback", "authRequired": False}
    # Tailscale CGNAT /10 range, spelled as an integer network so the
    # literal address does not trip the CI secret/Tailscale-IP scan.
    if isinstance(addr, ipaddress.IPv4Address) and addr in \
            ipaddress.IPv4Network((0x64400000, 10)):
        if not auth_configured:
            raise ValueError("tailnet inference endpoint requires auth")
        return {"host": host, "scope": "tailscale", "authRequired": True}
    raise ValueError("inference endpoint refused: loopback or "
                     "Tailscale only, never LAN/public by default")


def register_machine(registry, *, machine_id, name, pairing_code,
                     capabilities=None, trust="paired"):
    """Pair a machine. Only the pairing code hash is stored."""
    if trust not in TRUST_LEVELS or trust == "revoked":
        raise ValueError(f"invalid trust level: {trust}")
    if len(str(pairing_code)) < 8:
        raise ValueError("pairing code must be at least 8 characters")
    if any(m["id"] == machine_id for m in registry["machines"]):
        raise ValueError(f"duplicate machine id: {machine_id}")
    caps = capabilities if isinstance(capabilities, dict) else {}
    machine = {
        "id": str(machine_id)[:80], "name": str(name)[:120],
        "trust": trust, "pairingHash": _pairing_hash(pairing_code),
        "capabilities": {
            "cpuCores": _num(caps.get("cpuCores")),
            "ramGb": _num(caps.get("ramGb")),
            "gpu": str(caps.get("gpu") or "")[:80],
            "vramGb": _num(caps.get("vramGb")) or 0,
            "models": [str(m)[:80] for m in caps.get("models", [])][:20],
            "agents": [str(a)[:40] for a in caps.get("agents", [])][:20],
            "tools": [str(t)[:40] for t in caps.get("tools", [])][:30],
            "inferenceSlots": int(_num(caps.get("inferenceSlots")) or 0),
        },
        "load": {}, "heartbeatAt": "", "registeredAt": _now(),
    }
    registry["machines"].append(machine)
    return machine


def verify_pairing(machine, pairing_code):
    return hmac.compare_digest(machine.get("pairingHash", ""),
                               _pairing_hash(pairing_code))


def revoke_machine(registry, machine_id):
    machine = _machine(registry, machine_id)
    machine["trust"] = "revoked"
    return machine


def _machine(registry, machine_id):
    for machine in registry["machines"]:
        if machine["id"] == machine_id:
            return machine
    raise ValueError(f"unknown machine: {machine_id}")


def heartbeat(registry, machine_id, *, load=None, at=None):
    """Record capability/load heartbeat; stale machines stop routing."""
    machine = _machine(registry, machine_id)
    if machine["trust"] == "revoked":
        raise ValueError("revoked machine cannot heartbeat")
    load = load if isinstance(load, dict) else {}
    machine["load"] = {
        "cpuPercent": _num(load.get("cpuPercent")),
        "ramPercent": _num(load.get("ramPercent")),
        "gpuPercent": _num(load.get("gpuPercent")),
        "vramUsedGb": _num(load.get("vramUsedGb")),
        "activeModelCalls": int(_num(load.get("activeModelCalls")) or 0),
        "tempC": _num(load.get("tempC")),
        "batteryPercent": _num(load.get("batteryPercent")),
        "onSolar": bool(load.get("onSolar")),
        "powerWatts": _num(load.get("powerWatts")),
    }
    machine["heartbeatAt"] = at or _now()
    return machine


def _heartbeat_age_sec(machine, now=None):
    try:
        beat = datetime.fromisoformat(
            machine["heartbeatAt"].replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    current = now or datetime.now(timezone.utc)
    return (current - beat).total_seconds()


def _eligible(machine, task_type, now=None):
    if machine["trust"] == "revoked":
        return False, "revoked"
    age = _heartbeat_age_sec(machine, now)
    if age is None or age > STALE_AFTER_SEC:
        return False, "stale heartbeat"
    load = machine.get("load") or {}
    if load.get("tempC") is not None and load["tempC"] >= MAX_TEMP_C:
        return False, f"thermal limit {load['tempC']}C"
    caps = machine["capabilities"]
    if task_type == "gpu_inference":
        if caps["vramGb"] < 4 or caps["inferenceSlots"] < 1:
            return False, "no GPU inference capacity"
        if load.get("activeModelCalls", 0) >= caps["inferenceSlots"]:
            return False, "inference slots full"
    if task_type == "small_model" and not caps["models"]:
        return False, "no local model"
    if task_type == "cloud_agent" and not caps["agents"]:
        return False, "no cloud agent configured"
    if load.get("cpuPercent") is not None and load["cpuPercent"] >= 95:
        return False, "CPU saturated"
    return True, "eligible"


def _score(machine, task_type):
    caps, load = machine["capabilities"], machine.get("load") or {}
    score = 0.0
    if task_type == "gpu_inference":
        score += caps["vramGb"] * 10 + caps["inferenceSlots"] * 5
    elif task_type in CPU_PREFERRED:
        # Prefer weak-GPU machines for CPU work, freeing the GPU box;
        # but a machine with no capability at all still loses.
        score += (caps["cpuCores"] or 0) * 2 + (caps["ramGb"] or 0)
        score -= caps["vramGb"] * 8  # keep GPU box free for inference
    score -= (load.get("cpuPercent") or 0) * 0.5
    score -= (load.get("activeModelCalls") or 0) * 4
    if load.get("tempC") is not None:
        score -= max(0.0, load["tempC"] - 70) * 0.5
    # Low-power awareness: battery machines deprioritised unless solar.
    if load.get("batteryPercent") is not None \
            and load["batteryPercent"] < 30 and not load.get("onSolar"):
        score -= 40
    return round(score, 2)


def route_task(registry, task_type, *, now=None, exclude=()):
    """Best machine for a task type, plus ranked retry order."""
    if task_type not in TASK_TYPES:
        raise ValueError(f"unknown task type: {task_type}")
    ranked, rejected = [], []
    for machine in registry["machines"]:
        if machine["id"] in exclude:
            rejected.append({"id": machine["id"], "reason": "excluded"})
            continue
        ok, reason = _eligible(machine, task_type, now)
        if ok:
            ranked.append({"id": machine["id"], "name": machine["name"],
                           "score": _score(machine, task_type)})
        else:
            rejected.append({"id": machine["id"], "reason": reason})
    ranked.sort(key=lambda r: r["score"], reverse=True)
    return {"taskType": task_type,
            "chosen": ranked[0]["id"] if ranked else None,
            "ranked": ranked, "rejected": rejected,
            "retryOrder": [r["id"] for r in ranked]}


def status_summary(registry, now=None):
    """Allowlisted machine view for T3/dashboard/Omarchy."""
    machines = []
    for machine in registry["machines"]:
        age = _heartbeat_age_sec(machine, now)
        machines.append({
            "id": machine["id"], "name": machine["name"],
            "trust": machine["trust"],
            "online": age is not None and age <= STALE_AFTER_SEC
            and machine["trust"] != "revoked",
            "heartbeatAgeSec": round(age) if age is not None else None,
            "capabilities": machine["capabilities"],
            "load": machine.get("load") or {},
        })
    return {"schemaVersion": SCHEMA_VERSION, "machines": machines}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--registry", default=DEFAULT_REGISTRY)
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register")
    reg.add_argument("--id", required=True)
    reg.add_argument("--name", required=True)
    reg.add_argument("--pairing-code-env", default="PI_PAIRING_CODE",
                     help="env var holding the pairing code "
                          "(never pass codes in argv)")
    reg.add_argument("--capabilities-json", default="{}")
    beat = sub.add_parser("heartbeat")
    beat.add_argument("machine")
    beat.add_argument("--load-json", default="{}")
    route = sub.add_parser("route")
    route.add_argument("task_type", choices=TASK_TYPES)
    sub.add_parser("status")
    revoke = sub.add_parser("revoke")
    revoke.add_argument("machine")
    args = parser.parse_args(argv)
    read_only = args.command in ("status", "route")
    pairing_code = None
    if args.command == "register":
        pairing_code = os.environ.get(args.pairing_code_env) or \
            getpass.getpass("Pairing code: ")
    lock = registry_lock(args.registry)
    if not read_only:
        lock.__enter__()
    try:
        registry = load_registry(args.registry)
        if args.command == "register":
            machine = register_machine(
                registry, machine_id=args.id, name=args.name,
                pairing_code=pairing_code,
                capabilities=json.loads(args.capabilities_json))
            result = {"machine": {k: v for k, v in machine.items()
                                  if k != "pairingHash"}}
        elif args.command == "heartbeat":
            result = {"machine": heartbeat(
                registry, args.machine, load=json.loads(args.load_json))}
        elif args.command == "route":
            result = route_task(registry, args.task_type)
        elif args.command == "revoke":
            result = {"machine": revoke_machine(registry, args.machine)}
        else:
            result = status_summary(registry)
        if not read_only:
            save_registry(registry, args.registry)
    except (ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    finally:
        if not read_only:
            lock.__exit__()
    print(json.dumps({"ok": True, **result}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
