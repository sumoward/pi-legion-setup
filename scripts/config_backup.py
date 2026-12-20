"""Snapshot or restore an allowlist of Pi Swarm configuration files."""

import argparse
import base64
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4


PI_CONFIGS = (
    ".pi/agent/models.json",
    ".pi/agent/settings.json",
    ".pi/agent/model-fallback.json",
    ".pi/damage-control-rules.yaml",
    ".pi/agent/extensions/damage-control.ts",
    ".pi/agent/extensions/free-mode.ts",
    ".pi/agent/extensions/purpose-gate.ts",
    ".pi/agent/extensions/tilldone.ts",
)
CONFIGS = {
    "windows": PI_CONFIGS + (".wslconfig", "basalt/basalt_config.json"),
    "wsl": PI_CONFIGS + (
        ".config/herdr/config.toml",
        ".config/pi-swarm/default-terminal",
        ".tmux.conf",
    ),
}


def config_path(home, name):
    path = home
    parts = Path(name).parts
    for index, part in enumerate(parts):
        path /= part
        if path.is_symlink() or (path.exists() and path.resolve() != path):
            raise ValueError(f"Refusing linked configuration path: {name}")
        if index < len(parts) - 1 and path.exists() and not path.is_dir():
            raise ValueError(f"Configuration parent is not a directory: {name}")
    if path.exists() and not path.is_file():
        raise ValueError(f"Not a regular configuration file: {name}")
    return path


def snapshot(home, platform, backup, *, allow_empty=False):
    entries = {}
    for name in CONFIGS[platform]:
        path = config_path(home, name)
        if path.is_file():
            entries[name] = base64.b64encode(path.read_bytes()).decode("ascii")
    if not entries:
        if allow_empty:
            return 0
        raise ValueError("No recognized configuration files to back up")
    with open(backup, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as out:
        out.write(json.dumps({"format": 1, "platform": platform, "files": entries}).encode())
    return len(entries)


def automatic_backup(home, platform):
    folder = home / ".pi-legion-backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.resolve() != folder:
        raise ValueError("Refusing linked configuration backup directory")
    if os.name != "nt" and folder.stat().st_mode & 0o077:
        raise ValueError("Configuration backup directory must be private")
    backup = folder / f"{platform}-{uuid4().hex}.json"
    count = snapshot(home, platform, backup, allow_empty=True)
    print(f"Configuration backup: {count} {platform} file(s)" +
          (f" -> {backup}" if count else " (nothing to save)"), flush=True)
    return backup if count else None


def restore(home, platform, backup):
    document = json.loads(backup.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("format") != 1 or document.get("platform") != platform:
        raise ValueError("Backup format or platform does not match")
    entries = document.get("files")
    if not isinstance(entries, dict) or not entries or entries.keys() - set(CONFIGS[platform]):
        raise ValueError("Invalid backup file list")
    if not all(isinstance(encoded, str) for encoded in entries.values()):
        raise ValueError("Invalid backup content")
    pending = [
        (config_path(home, name), base64.b64decode(encoded, validate=True))
        for name, encoded in entries.items()
    ]
    for path, data in pending:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            try:
                out.write(data)
                out.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    return len(pending)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"))
    parser.add_argument("platform", choices=CONFIGS)
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--auto", action="store_true", help="back up to the current user's private directory")
    parser.add_argument("--home", type=Path, default=Path.home())
    args = parser.parse_args()
    if args.auto != (args.file is None) or (args.auto and args.action != "backup"):
        parser.error("provide a backup file, or use backup with --auto")
    try:
        home = args.home.resolve(strict=True)
        if args.auto:
            automatic_backup(home, args.platform)
            return
        operation = snapshot if args.action == "backup" else restore
        count = operation(home, args.platform, args.file)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Configuration {args.action} failed: {error}\n")
    print(f"Configuration {args.action}: {count} {args.platform} file(s)")


if __name__ == "__main__":
    main()
