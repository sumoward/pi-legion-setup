"""Read-only Pi Swarm diagnostics from the Legion's WSL user session."""

import argparse
from configparser import ConfigParser, Error as ConfigError
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

if __name__ == "__main__":
    sys.dont_write_bytecode = True

if __package__:
    from . import backend_profile as backend
else:
    import backend_profile as backend


PORTS = {name: backend.PORTS[name] for name in ("basalt", "ollama", "whisper")}
LOG_DIR = Path(__file__).resolve().parents[1] / "logs"
WINDOWS_PROBE = (
    "$ErrorActionPreference='Stop';"
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "$listeners=@([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()."
    "GetActiveTcpListeners() | ForEach-Object {"
    "@{address=$_.Address.ToString();port=$_.Port}});"
    "@{listeners=$listeners; userProfile=$env:USERPROFILE} | ConvertTo-Json -Depth 4 -Compress"
)
REDACTIONS = [
    r"-----BEGIN [^\r\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^\r\n]*PRIVATE KEY-----|\Z)",
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|AIza[\w-]{35}|(?:AKIA|ASIA)[A-Z0-9]{16}|tskey-[\w-]+)\b",
    r"(?i)\b[\w-]*(?:api[_-]?key|token|secret|password)[\w-]*['\"]?\s*[:=]\s*(?:Bearer\s+)?(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;]+)",
    r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*",
    r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b",
    r"(?i)\bfd7a:115c:a1e0:[0-9a-f:]+",
]


def redact(text):
    for pattern in REDACTIONS:
        text = re.sub(pattern, "[REDACTED]", text)
    return text


def redact_fields(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: redact_fields(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_fields(item) for item in value]
    return value


def command(run, argv, **kwargs):
    return run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
               timeout=15, **kwargs)


def output(run, argv, **kwargs):
    result = command(run, argv, **kwargs)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip() or f"exit {result.returncode}")
    return result.stdout


def windows(run):
    result = json.loads(output(run, ["powershell.exe", "-NoProfile", "-NonInteractive",
                                     "-Command", WINDOWS_PROBE]))
    return [(row["address"], int(row["port"])) for row in result["listeners"]], result["userProfile"]


def linux_listeners(run):
    listeners = []
    for line in output(run, ["ss", "-H", "-ltn"]).splitlines():
        address, _, port = line.split()[3].rpartition(":")
        listeners.append((address.strip("[]"), int(port)))
    return listeners


def is_loopback(address):
    try:
        ip = ipaddress.ip_address(address)
        return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback
    except ValueError:
        return False


PROBE_ERRORS = (OSError, ValueError, IndexError, KeyError, TypeError, subprocess.SubprocessError)


def bindings(run):
    listeners = {name: [] for name in PORTS}
    errors = {}
    user_profile = None
    for host in ("wsl", "windows"):
        try:
            if host == "wsl":
                rows = linux_listeners(run)
            else:
                rows, user_profile = windows(run)
            for address, port in rows:
                for name, expected in PORTS.items():
                    if port == expected:
                        listeners[name].append({"host": host, "address": address, "port": port,
                                                "loopback": is_loopback(address)})
        except PROBE_ERRORS as exc:
            errors[host] = str(exc)
    return {
        "ok": not errors and all(row["loopback"] for rows in listeners.values() for row in rows),
        "listeners": listeners,
        "errors": errors,
    }, user_profile


def active_profile(binding, evidence, read):
    listeners = binding["listeners"]
    active = None
    if binding["ok"]:
        present = {name for name, rows in listeners.items() if rows}
        active = {frozenset({"basalt"}): "basalt", frozenset({"ollama", "whisper"}): "ollama"}.get(
            frozenset(present))
    result = {
        "ok": active is not None,
        "profile": active,
        "source": "listener topology (not model residency)",
    }
    if not active:
        result["detail"] = "No exclusive Basalt or Ollama + Whisper profile could be identified"
    if evidence:
        try:
            rows = [json.loads(line) for line in read(evidence).splitlines() if line.strip()]
            last = rows[-1] if rows else {}
            recorded = last.get("profile") if last.get("event") == "active" else None
            result.update(recorded_profile=recorded, ok=active is not None and active == recorded)
            if not result["ok"]:
                result["detail"] = "Backend evidence and current listener topology do not agree"
        except (*PROBE_ERRORS, AttributeError) as exc:
            result.update(ok=False, detail=f"Could not read backend evidence: {exc}")
    return result


def backend_health(profile, request):
    try:
        if profile == "basalt":
            healthy = request("basalt", "/health").get("loaded") is True
        elif profile == "ollama":
            models = request("ollama", "/api/ps")["models"]
            healthy = ([model.get("name") for model in models] == [backend.MODELS["ollama"]]
                       and all(model.get("size_vram", 0) > 0 for model in models)
                       and backend.whisper_ready(SimpleNamespace(http=request)))
        else:
            return {"ok": False, "detail": "No safe active profile to probe"}
        return {"ok": healthy, "detail": "Local readiness matches profile" if healthy else "Local readiness does not match profile"}
    except (*PROBE_ERRORS, backend.SwitchError) as exc:
        return {"ok": False, "detail": str(exc)}


def timer_state(run):
    try:
        result = command(run, ["systemctl", "--user", "is-active", "pi-supervisor.timer"])
        return {"ok": result.returncode == 0 and result.stdout.strip() == "active",
                "detail": result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"}
    except PROBE_ERRORS as exc:
        return {"ok": False, "detail": str(exc)}


def gpu_memory(run):
    env = os.environ.copy()
    wsl_lib = "/usr/lib/wsl/lib"
    path = env.get("PATH", "").split(os.pathsep) if env.get("PATH") else []
    if wsl_lib not in path:
        env["PATH"] = os.pathsep.join([*path, wsl_lib])
    try:
        data = output(run, ["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free",
                            "--format=csv,noheader,nounits"], env=env)
        gpus = []
        for row in data.splitlines():
            total, used, free = map(int, row.split(","))
            if total <= 0 or not (0 <= used <= total and 0 <= free <= total):
                raise ValueError("Invalid NVIDIA VRAM reading")
            gpus.append({"total_mib": total, "used_mib": used, "free_mib": free})
        if not gpus:
            raise ValueError("nvidia-smi returned no GPUs")
        return {"ok": True, "gpus": gpus}
    except FileNotFoundError:
        return {"ok": False, "detail": "nvidia-smi not found on PATH or in /usr/lib/wsl/lib"}
    except PROBE_ERRORS as exc:
        return {"ok": False, "detail": str(exc)}


def wsl_limits(run, read, user_profile, config_path):
    result = {"ok": True}
    try:
        meminfo = read(Path("/proc/meminfo"))
        totals = {name: int(value) for name, value in
                  re.findall(r"^(MemTotal|MemAvailable|SwapTotal):\s*(\d+)\s+kB$", meminfo, re.M)}
        if "MemTotal" not in totals:
            raise ValueError("/proc/meminfo did not report MemTotal")
        result["effective_kib"] = totals
    except PROBE_ERRORS as exc:
        result.update(ok=False, meminfo_error=str(exc))
    if config_path is None:
        try:
            if not user_profile:
                raise ValueError("Windows user profile unavailable")
            config_path = Path(output(run, ["wslpath", "-u", user_profile]).strip()) / ".wslconfig"
        except PROBE_ERRORS as exc:
            return dict(result, ok=False, config_error=str(exc))
    try:
        config = ConfigParser(interpolation=None)
        config.read_string(read(config_path).lstrip("\ufeff"))
        section = config["wsl2"] if config.has_section("wsl2") else {}
        result["configured"] = {name: section[name] for name in ("memory", "swap", "processors")
                                if name in section}
    except FileNotFoundError:
        result["configured"] = {}
        result["config_detail"] = ".wslconfig not present; no configured overrides found"
    except (*PROBE_ERRORS, ConfigError) as exc:
        result.update(ok=False, config_error=str(exc))
    return result


def collect(*, run, read, evidence=None, config_path=None):
    binding, user_profile = bindings(run)
    return {
        "active_profile": active_profile(binding, evidence, read),
        "user_timer": timer_state(run),
        "loopback_bindings": binding,
        "vram": gpu_memory(run),
        "wsl_limits": wsl_limits(run, read, user_profile, config_path),
    }


def read_file(path):
    return path.read_text(encoding="utf-8")


def main(argv=None, *, run=subprocess.run, read=read_file, now=None, request=backend.request):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print the redacted report as JSON")
    parser.add_argument("--log-dir", type=Path, default=LOG_DIR)
    parser.add_argument("--profile-evidence", type=Path, help="Verify the last switch's JSONL active event")
    parser.add_argument("--wslconfig", type=Path, help="Override the Windows user's .wslconfig path")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--backend-status", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--backend-health", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.backend_status or args.backend_health:
        binding, _ = bindings(run)
        profile = active_profile(binding, args.profile_evidence, read)
        result = {"active_profile": profile, "loopback_bindings": binding}
        if args.backend_health:
            result["health"] = backend_health(profile["profile"] if profile["ok"] else None, request)
        print(json.dumps(redact_fields(result), indent=2))
        return int(not all(check["ok"] for check in result.values()))

    timestamp = now or datetime.now(timezone.utc)
    checks = redact_fields(collect(run=run, read=read, evidence=args.profile_evidence,
                                   config_path=args.wslconfig))
    report = {"timestamp": timestamp.isoformat(), "checks": checks,
              "ok": all(check["ok"] for check in checks.values())}
    try:
        args.log_dir.mkdir(parents=True, exist_ok=True)
        stem = timestamp.strftime("swarm-doctor-%Y%m%d-%H%M%S")
        path = args.log_dir / f"{stem}.log"
        try:
            log = path.open("x", encoding="utf-8", newline="\n")
        except FileExistsError:
            path = args.log_dir / timestamp.strftime(f"{stem}-%f.log")
            log = path.open("x", encoding="utf-8", newline="\n")
        with log:
            report["log"] = redact(str(path))
            payload = json.dumps(report, indent=2)
            log.write(payload + "\n")
    except OSError as exc:
        parser.exit(1, f"swarm doctor: could not write log: {redact(str(exc))}\n")
    if args.json:
        print(payload)
    else:
        for name, check in checks.items():
            print(f"{'OK' if check['ok'] else 'CHECK'} {name}: {json.dumps(check)}")
        print(f"Log: {report['log']}")
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
