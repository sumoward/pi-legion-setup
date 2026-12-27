#!/usr/bin/env python3
"""Automatic peer link probe for Pi Swarm (Legion <-> Dell Omarchy).

Probes configured tailnet peers (default: omarchy-dell on SSH port 22) and
records fresh load heartbeats into ~/pi-factory/machines.json when a paired
peer is online. When a peer is powered off or unreachable, exits 0 quietly
with no noisy errors so machines.py's staleness timeout naturally stops
routing CPU tasks to it.

Respects explicit pairing: never silently registers an unpaired or revoked
machine. Pair machines first via `swarm-history/machines.py register`.
"""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import machines  # noqa: E402

DEFAULT_PEERS_CONFIG = "~/.config/pi-swarm/peers.json"
DEFAULT_STATE_PATH = "~/.local/state/pi-swarm/peer-link.json"
DEFAULT_LOCAL_ID = "legion"
DEFAULT_PEERS = [
    {
        "id": "dell",
        "name": "Dell Omarchy",
        "host": "omarchy-dell",
        "user": "sumom",
        "port": 22,
    }
]

_REMOTE_LOAD_CMD = (
    "python3 -c '"
    "import json, os, pathlib\n"
    "out = {}\n"
    "try:\n"
    "  l1 = float(pathlib.Path(\"/proc/loadavg\").read_text().split()[0])\n"
    "  out[\"cpuPercent\"] = round(min(100.0, (l1 / max(1, os.cpu_count() or 1)) * 100.0), 1)\n"
    "except Exception: pass\n"
    "try:\n"
    "  mi = {}\n"
    "  for line in pathlib.Path(\"/proc/meminfo\").read_text().splitlines():\n"
    "    k, v = line.split(\":\", 1)\n"
    "    mi[k] = int(v.strip().split()[0])\n"
    "  if mi.get(\"MemTotal\"):\n"
    "    used = mi[\"MemTotal\"] - mi.get(\"MemAvailable\", mi.get(\"MemFree\", 0))\n"
    "    out[\"ramPercent\"] = round(max(0.0, min(100.0, used * 100.0 / mi[\"MemTotal\"])), 1)\n"
    "except Exception: pass\n"
    "try:\n"
    "  temps = [int(p.read_text().strip()) / 1000.0 for p in pathlib.Path(\"/sys/class/thermal\").glob(\"thermal_zone*/temp\") if p.read_text().strip().isdigit()]\n"
    "  if temps: out[\"tempC\"] = round(max(temps), 1)\n"
    "except Exception: pass\n"
    "try:\n"
    "  caps = [int(p.read_text().strip()) for p in pathlib.Path(\"/sys/class/power_supply\").glob(\"BAT*/capacity\") if p.read_text().strip().isdigit()]\n"
    "  if caps: out[\"batteryPercent\"] = round(min(caps), 1)\n"
    "except Exception: pass\n"
    "print(json.dumps(out))\n"
    "'"
)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path, payload):
    path = Path(os.path.expanduser(str(path)))
    if path.is_symlink():
        raise ValueError(f"refusing to write through symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent,
                                    prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2) + "\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_peers(config_path=DEFAULT_PEERS_CONFIG):
    path = Path(os.path.expanduser(str(config_path)))
    if not path.is_file() or path.is_symlink():
        return [dict(p) for p in DEFAULT_PEERS]
    data = json.loads(path.read_text(encoding="utf-8"))
    peers = data.get("peers") if isinstance(data, dict) else None
    if not isinstance(peers, list):
        raise ValueError(f"invalid peers config: {path}")
    cleaned = []
    for entry in peers:
        if not isinstance(entry, dict):
            continue
        pid = str(entry.get("id") or "").strip()
        host = str(entry.get("host") or "").strip()
        user = str(entry.get("user") or "").strip()
        port = int(entry.get("port") or 22)
        if not pid or not host or not (1 <= port <= 65535):
            continue
        cleaned.append({
            "id": pid[:80],
            "name": str(entry.get("name") or pid)[:120],
            "host": host[:120],
            "user": user[:64],
            "port": port,
        })
    return cleaned


def save_peers(peers, config_path=DEFAULT_PEERS_CONFIG):
    _atomic_write_json(config_path, {"schemaVersion": 1, "peers": peers})


def _valid_ssh_token(value):
    return bool(re.fullmatch(r"[A-Za-z0-9._-]+", value or ""))


def collect_local_load():
    """Collect lightweight local Linux/WSL load metrics (best-effort)."""
    load = {}
    try:
        l1 = float(Path("/proc/loadavg").read_text(encoding="utf-8").split()[0])
        load["cpuPercent"] = round(min(100.0, (l1 / max(1, os.cpu_count() or 1)) * 100.0), 1)
    except (OSError, ValueError, IndexError):
        pass
    try:
        meminfo = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                key, val = line.split(":", 1)
                meminfo[key] = int(val.strip().split()[0])
        if meminfo.get("MemTotal"):
            used = meminfo["MemTotal"] - meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
            load["ramPercent"] = round(max(0.0, min(100.0, used * 100.0 / meminfo["MemTotal"])), 1)
    except (OSError, ValueError, IndexError):
        pass
    try:
        env = dict(os.environ)
        env["PATH"] = f"/usr/lib/wsl/lib:{env.get('PATH', '')}"
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,memory.used,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True, text=True, timeout=3, env=env, check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            if len(parts) == 3:
                load["gpuPercent"] = round(float(parts[0]), 1)
                load["vramUsedGb"] = round(float(parts[1]) / 1024.0, 2)
                load["tempC"] = round(float(parts[2]), 1)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return load


def tcp_reachable(host, port=22, timeout=2.0):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def ssh_collect_load(host, user="", port=22, timeout=4.0):
    if not _valid_ssh_token(host) or (user and not _valid_ssh_token(user)):
        return None, "invalid_ssh_target"
    target = f"{user}@{host}" if user else host
    cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={max(1, int(timeout))}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "LogLevel=ERROR",
        "-p", str(int(port)),
        target,
        _REMOTE_LOAD_CMD,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout + 2.0, check=False)
    except (OSError, subprocess.SubprocessError):
        return None, "ssh_timeout"
    if res.returncode != 0:
        return None, "ssh_failed"
    raw_out = (res.stdout or "").strip()
    if len(raw_out) > 8192:
        return None, "invalid_telemetry"
    try:
        data = json.loads(raw_out or "{}")
        if not isinstance(data, dict):
            return None, "invalid_telemetry"
        return data, "ok"
    except (json.JSONDecodeError, RecursionError, ValueError):
        return None, "invalid_telemetry"


def probe_peer(peer, *, tcp_timeout=2.0, ssh_timeout=4.0,
               tcp_probe=None, ssh_probe=None):
    tcp_fn = tcp_probe or tcp_reachable
    ssh_fn = ssh_probe or ssh_collect_load
    host = peer["host"]
    port = int(peer.get("port") or 22)
    user = peer.get("user") or ""
    if not tcp_fn(host, port, tcp_timeout):
        return {
            "id": peer["id"],
            "name": peer.get("name") or peer["id"],
            "host": host,
            "port": port,
            "online": False,
            "tcpReachable": False,
            "sshOk": False,
            "heartbeatRecorded": False,
            "reason": "unreachable",
        }
    load, reason = ssh_fn(host, user, port, ssh_timeout)
    if load is None:
        return {
            "id": peer["id"],
            "name": peer.get("name") or peer["id"],
            "host": host,
            "port": port,
            "online": False,
            "tcpReachable": True,
            "sshOk": False,
            "heartbeatRecorded": False,
            "reason": reason,
        }
    return {
        "id": peer["id"],
        "name": peer.get("name") or peer["id"],
        "host": host,
        "port": port,
        "online": True,
        "tcpReachable": True,
        "sshOk": True,
        "load": load,
        "heartbeatRecorded": False,
        "reason": "ok",
    }


_PRESERVED_LOAD_KEYS = ("activeModelCalls", "onSolar", "powerWatts")


def _merge_load(existing, fresh):
    merged = {k: v for k, v in (fresh or {}).items() if v is not None}
    if isinstance(existing, dict):
        for key in _PRESERVED_LOAD_KEYS:
            if key not in merged and existing.get(key) is not None:
                merged[key] = existing[key]
    return merged


def run_probe(*, registry_path=machines.DEFAULT_REGISTRY,
              peers_config=DEFAULT_PEERS_CONFIG,
              state_path=DEFAULT_STATE_PATH,
              local_id=DEFAULT_LOCAL_ID,
              tcp_timeout=2.0, ssh_timeout=4.0,
              local_load_fn=None, tcp_probe=None, ssh_probe=None):
    peers = load_peers(peers_config)
    local_load = (local_load_fn or collect_local_load)()
    peer_results = [
        probe_peer(peer, tcp_timeout=tcp_timeout, ssh_timeout=ssh_timeout,
                   tcp_probe=tcp_probe, ssh_probe=ssh_probe)
        for peer in peers
    ]

    local_recorded = False
    dirty = False
    with machines.registry_lock(registry_path):
        reg = machines.load_registry(registry_path)
        by_id = {m["id"]: m for m in reg["machines"]}

        if local_id and local_id in by_id:
            if by_id[local_id]["trust"] != "revoked":
                merged_local = _merge_load(by_id[local_id].get("load"), local_load)
                machines.heartbeat(reg, local_id, load=merged_local)
                local_recorded = True
                dirty = True

        for result in peer_results:
            if not result["sshOk"]:
                continue
            entry = by_id.get(result["id"])
            if entry is None:
                result["registered"] = False
                result["reason"] = "unregistered"
                continue
            if entry["trust"] == "revoked":
                result["registered"] = True
                result["online"] = False
                result["reason"] = "revoked"
                continue
            merged_peer = _merge_load(entry.get("load"), result.get("load") or {})
            machines.heartbeat(reg, result["id"], load=merged_peer)
            result["registered"] = True
            result["heartbeatRecorded"] = True
            dirty = True

        if dirty:
            machines.save_registry(reg, registry_path)

    snapshot = {
        "schemaVersion": 1,
        "checkedAt": _now(),
        "local": {
            "id": local_id,
            "heartbeatRecorded": local_recorded,
            "load": local_load,
        },
        "peers": peer_results,
    }
    _atomic_write_json(state_path, snapshot)
    return snapshot


def read_status(*, registry_path=machines.DEFAULT_REGISTRY,
                state_path=DEFAULT_STATE_PATH):
    state_file = Path(os.path.expanduser(str(state_path)))
    last_probe = None
    if state_file.is_file() and not state_file.is_symlink():
        try:
            last_probe = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            last_probe = None
    reg = machines.load_registry(registry_path)
    return {
        "ok": True,
        "lastProbe": last_probe,
        "registry": machines.status_summary(reg),
        "routing": {
            "gpu_inference": machines.route_task(reg, "gpu_inference")["chosen"],
            "test": machines.route_task(reg, "test")["chosen"],
            "docs": machines.route_task(reg, "docs")["chosen"],
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--registry", default=machines.DEFAULT_REGISTRY)
    parser.add_argument("--peers-config", default=DEFAULT_PEERS_CONFIG)
    parser.add_argument("--state", default=DEFAULT_STATE_PATH)
    parser.add_argument("--local-id", default=DEFAULT_LOCAL_ID)
    sub = parser.add_subparsers(dest="command", required=True)

    probe_p = sub.add_parser("probe")
    probe_p.add_argument("--tcp-timeout", type=float, default=2.0)
    probe_p.add_argument("--ssh-timeout", type=float, default=4.0)
    probe_p.add_argument("--quiet", action="store_true")

    sub.add_parser("status")

    init_p = sub.add_parser("init-peers")
    init_p.add_argument("--id", default="dell")
    init_p.add_argument("--name", default="Dell Omarchy")
    init_p.add_argument("--host", default="omarchy-dell")
    init_p.add_argument("--user", default="sumom")
    init_p.add_argument("--port", type=int, default=22)

    args = parser.parse_args(argv)
    if args.command == "probe":
        snapshot = run_probe(
            registry_path=args.registry,
            peers_config=args.peers_config,
            state_path=args.state,
            local_id=args.local_id,
            tcp_timeout=args.tcp_timeout,
            ssh_timeout=args.ssh_timeout,
        )
        if not args.quiet:
            print(json.dumps({"ok": True, **snapshot}, indent=2))
        return 0
    if args.command == "init-peers":
        peers = load_peers(args.peers_config)
        updated = False
        new_entry = {
            "id": args.id,
            "name": args.name,
            "host": args.host,
            "user": args.user,
            "port": args.port,
        }
        for idx, entry in enumerate(peers):
            if entry["id"] == args.id:
                peers[idx] = new_entry
                updated = True
                break
        if not updated:
            peers.append(new_entry)
        save_peers(peers, args.peers_config)
        print(json.dumps({"ok": True, "peersConfig": os.path.expanduser(args.peers_config), "peers": peers}, indent=2))
        return 0
    print(json.dumps(read_status(registry_path=args.registry, state_path=args.state), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
