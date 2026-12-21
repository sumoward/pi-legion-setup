"""Free-first provider registry for Pi Swarm.

Detection is metadata-only: command presence, config-path existence, env-var
presence (never values), and optional loopback HTTP probes. External agents
(OpenCode, Copilot, Antigravity, Devin, Muse) are dispatch options, not Pi
model providers, and are labelled as such.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY = ROOT / "config" / "provider-registry.json"
GUARDED = {"paid", "included"}


def load_registry(path=DEFAULT_REGISTRY):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    providers = data.get("providers")
    if not isinstance(providers, list) or not providers:
        raise ValueError("registry providers must be a non-empty list")
    ids = [p.get("id") for p in providers]
    if len(ids) != len(set(ids)) or not all(ids):
        raise ValueError("provider ids must be unique and non-empty")
    for policy, spec in data.get("policies", {}).items():
        unknown = [pid for pid in spec.get("providers", []) if pid not in ids]
        if unknown:
            raise ValueError(f"policy {policy} references unknown providers: {unknown}")
    return data


def _command_found(provider, which=shutil.which):
    names = [provider.get("command"), *(provider.get("windowsCommands") or [])]
    return next((name for name in names if name and which(name)), None)


def _windows_found(provider, *, executable=None):
    for raw in provider.get("windowsPaths") or []:
        is_exe = raw.lower().endswith(".exe")
        if executable is not None and is_exe != executable:
            continue
        if Path(raw).exists():
            return raw
    return None


def _config_found(provider, home=None):
    home = Path.home() if home is None else Path(home)
    for raw in (provider.get("auth") or {}).get("configPaths") or []:
        path = home / raw[2:] if raw.startswith("~/") else Path(raw)
        if path.exists():
            return str(path)
    return None


def _probe(provider, opener=urllib.request.urlopen, timeout=1.5):
    probe = provider.get("probe") or {}
    if probe.get("type") != "http":
        return None
    try:
        with opener(probe["url"], timeout=timeout) as response:
            if not 200 <= response.status < 300:
                return False
            try:
                payload = json.loads(response.read().decode("utf-8"))
            except (ValueError, UnicodeDecodeError, AttributeError):
                return True
    except (OSError, urllib.error.URLError):
        return False
    if isinstance(payload, dict) and "loaded" in payload:
        return bool(payload["loaded"])
    if isinstance(payload, dict) and isinstance(payload.get("models"), list):
        model = (provider.get("model") or "").split("/", 1)[-1]
        names = {m.get("name") or m.get("model") for m in payload["models"]
                 if isinstance(m, dict)}
        return model in names
    return True


def provider_status(provider, *, environ=None, which=shutil.which, home=None,
                    probe=False, opener=urllib.request.urlopen):
    environ = os.environ if environ is None else environ
    auth = provider.get("auth") or {}
    command = _command_found(provider, which) or _windows_found(provider, executable=True)
    config = _config_found(provider, home) or _windows_found(provider, executable=False)
    env_present = bool(auth.get("env") and environ.get(auth["env"]))
    reachable = _probe(provider, opener) if probe else None
    if not provider.get("enabled", True):
        state, reason = "disabled", "planned/disabled in registry"
    elif auth.get("type") == "none":
        state = "ready" if reachable is not False else "unreachable"
        reason = "local service probe passed" if reachable else "local; use --probe to verify service"
    elif auth.get("type") == "manual-account":
        state, reason = "manual", "account/chat handoff; no local CLI dispatch assumed"
    elif auth.get("type") == "optional-account":
        state = "ready" if command else "not-installed"
        reason = "free models need no account" if state == "ready" else "command not found (config alone cannot run it)"
    elif auth.get("type") == "env":
        state = "ready" if env_present else "auth-missing"
        reason = f"{auth['env']} present (value not read)" if env_present else f"{auth['env']} not present"
    elif command or config:
        state, reason = "installed-auth-unverified", "command/config found; account login not probed"
    else:
        state, reason = "auth-missing", "command/config not found; login may be required"
    return {
        "id": provider["id"], "name": provider["name"], "kind": provider["kind"],
        "costClass": provider["costClass"], "model": provider.get("model"),
        "state": state, "reason": reason, "commandFound": command,
        "configFound": bool(config), "envPresent": env_present if auth.get("env") else None,
        "probeReachable": reachable, "authLabel": auth.get("label"),
        "privacy": provider.get("privacy"), "notes": provider.get("notes"),
    }


def route(registry, policy=None, *, allow_paid=False, allow_included=False,
          exclude=(), statuses=None):
    policies = registry.get("policies", {})
    if policy is None:
        policy = registry.get("defaultPolicy") or "free"
    if policy not in policies:
        raise ValueError(f"unknown policy {policy}; choose {sorted(policies)}")
    by_id = {p["id"]: p for p in registry["providers"]}
    excluded = set(exclude)
    selected, blocked = [], []
    for pid in policies[policy]["providers"]:
        provider = by_id[pid]
        if pid in excluded:
            blocked.append({"id": pid, "reason": "excluded"})
        elif not provider.get("enabled", True):
            blocked.append({"id": pid, "reason": "disabled/planned"})
        elif provider["costClass"] == "paid" and not allow_paid:
            blocked.append({"id": pid, "reason": "paid blocked; pass --allow-paid"})
        elif provider["costClass"] == "included" and not allow_included:
            blocked.append({"id": pid, "reason": "included-account blocked; pass --allow-included"})
        else:
            entry = {"id": pid, "name": provider["name"], "kind": provider["kind"],
                     "costClass": provider["costClass"], "model": provider.get("model")}
            if statuses and pid in statuses:
                entry["state"] = statuses[pid]["state"]
            selected.append(entry)
    return {"policy": policy, "allowPaid": allow_paid, "allowIncluded": allow_included,
            "chain": selected, "blocked": blocked,
            "primary": selected[0] if selected else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    check = sub.add_parser("check")
    check.add_argument("--probe", action="store_true", help="probe loopback local services")
    route_cmd = sub.add_parser("route")
    route_cmd.add_argument("--policy", default=None)
    route_cmd.add_argument("--allow-paid", action="store_true")
    route_cmd.add_argument("--allow-included", action="store_true")
    route_cmd.add_argument("--exclude", action="append", default=[])
    route_cmd.add_argument("--probe", action="store_true")
    for name in ("list", "check", "route"):
        sub.choices[name].add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        registry = load_registry(args.registry)
        providers = sorted(registry["providers"], key=lambda p: p.get("priority", 999))
        if args.command == "list":
            rows = [{"id": p["id"], "name": p["name"], "kind": p["kind"],
                     "costClass": p["costClass"], "model": p.get("model"),
                     "enabled": p.get("enabled", True)} for p in providers]
            result = {"defaultPolicy": registry.get("defaultPolicy"), "providers": rows,
                      "policies": registry.get("policies", {})}
        elif args.command == "check":
            result = {"providers": [provider_status(p, probe=args.probe) for p in providers]}
        else:
            statuses = {p["id"]: provider_status(p, probe=args.probe) for p in providers}
            result = route(registry, args.policy, allow_paid=args.allow_paid,
                           allow_included=args.allow_included, exclude=args.exclude,
                           statuses=statuses)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"provider-registry: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    elif args.command == "route":
        print(f"policy={result['policy']} allowPaid={result['allowPaid']}")
        for i, entry in enumerate(result["chain"], 1):
            print(f"{i}. {entry['id']} [{entry['costClass']}/{entry['kind']}] {entry['model']} state={entry.get('state','-')}")
        for entry in result["blocked"]:
            print(f"blocked: {entry['id']} ({entry['reason']})")
    else:
        for row in result["providers"]:
            extra = f" state={row['state']}" if "state" in row else ""
            print(f"{row['id']}: {row['name']} [{row['costClass']}/{row['kind']}] {row['model']}{extra}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
