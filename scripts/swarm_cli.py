"""Discover and route Pi Swarm commands without loading operator services."""

import base64
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Command:
    description: str
    target: str
    kind: str = "bash"
    prefix: tuple[str, ...] = ()


WALL = "wsl/pi-swarm.sh"
WINDOWS_WALL = "scripts/swarm.ps1"
BACKEND = "scripts/backend_profile.py"
SCHEDULER = "scripts/vram_scheduler.py"
HERDR = "bin/herdr-launch.sh"
DOCTOR = "scripts/swarm_doctor.py"
PROVIDERS = "scripts/provider_registry.py"
HOTKEYS = Command("Show the Pi Swarm and Herdr key reference", "docs/HOTKEY-CHEAT-SHEET.md", "text")
GROUPS = {
    "wall": {
        **{name: Command(description, WALL, prefix=(name,)) for name, description in {
            "start": "Start the tmux wall",
            "status": "Show wall, backend, and task state",
            "attach": "Attach to the tmux wall",
            "stop": "Stop a named task window",
            "cleanup": "Remove a task's worktrees",
            "kill-all": "Stop the swarm tmux session",
            "tag-panes": "Restore stable pane role labels",
            "send": "Send a message to a wall pane",
            "peek": "Capture recent lines from a wall pane",
        }.items()},
        "repos": Command("List WSL repo workspaces", WINDOWS_WALL, "powershell", ("repos",)),
        "logs": Command("Show recent supervisor logs", WINDOWS_WALL, "powershell", ("logs",)),
    },
    "job": {
        **{name: Command(description, WALL, prefix=(name,)) for name, description in {
            "dispatch": "Dispatch a swarm task",
            "job-init": "Initialize a swarm job",
            "delegate": "Run a bounded planning, building, review or test stage",
            "job-freeze": "Pin the committed candidate before review and tests",
            "job-revise": "Start a new handoff revision",
            "job-done": "Request human approval after both candidate receipts",
            "state": "Read or update job state",
            "approve-merge": "Open the existing interactive human merge gate",
            "spawn": "Spawn a task window",
        }.items()},
        "queue": Command("Show queue status or run an existing supervisor subcommand",
                         "supervisor/pi-supervisor.sh", "supervisor"),
        "master": Command("Run one job end to end: intake, sharpen, plan, dispatch, verify, report and log",
                          "wsl/pi_master.py", "python"),
        "correct": Command("Record a failure correction with a permanent guard",
                           "supervisor/pi-supervisor.sh", "supervisor", ("correct",)),
        "guards": Command("List permanent guards; fail if a recorded failure has no guard",
                          "supervisor/pi-supervisor.sh", "supervisor", ("guards",)),
    },
    "herdr": {
        "launch": Command("Launch the Herdr view-wall", HERDR),
        "status": Command("Check the installed Herdr version", HERDR, prefix=("--version",)),
        "hotkeys": HOTKEYS,
    },
    "backend": {
        "status": Command("Identify the active local backend", DOCTOR, "python", ("--backend-status",)),
        "select": Command("Select the specified Windows backend profile", BACKEND, "windows-python"),
        "rollback": Command("Restore the Windows Ollama profile", BACKEND, "windows-python", ("ollama",)),
        "health": Command("Probe the active backend using local read-only health endpoints",
                          DOCTOR, "python", ("--backend-health",)),
    },
    "scheduler": {
        "status": Command("Show scheduler GPU and RAM status", SCHEDULER, "python", ("status",)),
        "modes": Command("List scheduler mode definitions", SCHEDULER, "modes"),
        "observability": Command("Show the scheduler dashboard or alerts",
                                 "scripts/vram_observability.py", "observability"),
    },
    "doctor": {"run": Command("Write a redacted local diagnostic log", DOCTOR, "python")},
    "providers": {
        "list": Command("List free-first AI provider options", PROVIDERS, "python", ("list",)),
        "check": Command("Check provider availability without secrets", PROVIDERS, "python", ("check",)),
        "route": Command("Show free-first provider routing chain", PROVIDERS, "python", ("route",)),
    },
    "hotkeys": {"show": HOTKEYS},
}


def run_command(command, args, root, run):
    target = root / command.target
    forwarded = [*command.prefix, *args]
    kind = command.kind
    if kind == "text":
        if args:
            raise ValueError("this command does not take arguments")
        print(target.read_text(encoding="utf-8"), end="")
        return 0
    if kind == "modes":
        if args:
            raise ValueError("this command does not take arguments")
        if __package__:
            from .vram_scheduler import MODES
        else:
            from vram_scheduler import MODES
        for code, mode in MODES.items():
            print(f"{code}: {mode.name}" + (" (opt-in)" if mode.opt_in else ""))
        return 0
    if kind in {"powershell", "windows-python"}:
        if kind == "windows-python" and not command.prefix and (
            not args or args[0] not in {"basalt", "ollama", "strata", "--help", "-h"}
        ):
            raise ValueError("backend select requires an explicit profile")
        path = run(["wslpath", "-w", str(target)], capture_output=True, text=True)
        if path.returncode:
            print(path.stderr.strip(), file=sys.stderr)
            return path.returncode
        launcher = (["powershell.exe", "-NoProfile", "-File"] if kind == "powershell"
                    else ["py.exe", "-3"])
        argv = [*launcher, path.stdout.strip(), *forwarded]
    elif kind == "supervisor":
        argv = ["bash", str(target), *(forwarded or ["status"])]
    elif kind == "observability":
        if not forwarded or forwarded[0].startswith("-"):
            forwarded.insert(0, "dashboard")
        argv = [sys.executable, str(target), *forwarded]
    else:
        argv = [sys.executable if kind == "python" else "bash", str(target), *forwarded]
    rc = run(argv).returncode
    return 128 - rc if rc < 0 else rc


def main(argv=None, *, root=ROOT, run=subprocess.run):
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(args) == 2 and args[0] == "--windows-argv":
            args = json.loads(base64.b64decode(args[1], validate=True))
            if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
                raise ValueError("invalid Windows argument list")
        if not args or args == ["--help"]:
            print("Usage: swarm <group> <command> [args] | swarm [<group>] --json | swarm [<group> <command>] --check")
            print("Groups: " + ", ".join(GROUPS))
            return 0
        group = args.pop(0)
        groups = GROUPS if group in {"--json", "--check"} else {group: GROUPS[group]}
        if (group == "--json" and not args) or (group in GROUPS and args == ["--json"]):
            print(json.dumps({"groups": {
                name: {verb: {"description": command.description, "target": command.target}
                       for verb, command in commands.items()}
                for name, commands in groups.items()
            }}, indent=2))
            return 0
        if group == "--check" and not args:
            return check((command.target for commands in groups.values() for command in commands.values()), root)
        if group in {"--json", "--check"}:
            raise ValueError(f"unexpected arguments to {group}")
        shorthand = {"doctor": "run", "hotkeys": "show"}.get(group)
        if not args and not shorthand:
            raise ValueError(f"{group} requires a command")
        verb = shorthand if shorthand and (not args or args[0].startswith("-")) else args.pop(0)
        command = groups[group][verb]
        if args == ["--check"]:
            return check([command.target], root)
        return run_command(command, args, root, run)
    except (OSError, KeyError, IndexError, ValueError) as exc:
        print(f"swarm: {exc}. See swarm --help or swarm --json.", file=sys.stderr)
        return 2


def check(targets, root):
    missing = []
    for target in sorted(set(targets)):
        try:
            path = root / target
            if not path.is_file():
                raise OSError("not a regular file")
            with path.open("rb"):
                pass
        except OSError as exc:
            missing.append(target)
            print(f"swarm: {target}: {exc}", file=sys.stderr)
    if not missing:
        print("Swarm targets are readable.")
    return int(bool(missing))


if __name__ == "__main__":
    sys.exit(main())
