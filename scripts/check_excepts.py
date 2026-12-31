#!/usr/bin/env python3
"""No new blind except handlers.

Counts two things per tracked Python file (git ls-files -- '*.py'):
  broad  - handlers that are bare `except:`, `except Exception`,
           `except BaseException`, or contain one inside a tuple
  silent - a broad handler whose body is exactly one `pass`

Limits live in scripts/except_baseline.json (relative to cwd) and may
only go down; each count is limited separately. A file missing from
the baseline has a limit of zero.

  --init    create the baseline (refuses if it exists)
  --update  lower limits to current counts (refuses if any count rose)
"""
import ast
import json
import subprocess
import sys
from pathlib import Path

BASELINE = Path("scripts") / "except_baseline.json"
ADVICE = "catch the specific error, or log it"


def tracked_files():
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.py"],
            capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"check_excepts: git ls-files failed: {exc}", file=sys.stderr)
        raise SystemExit(2)
    return sorted(p for p in proc.stdout.decode("utf-8").split("\0") if p)


def contains_broad(node):
    if isinstance(node, ast.Tuple):
        return any(contains_broad(e) for e in node.elts)
    return isinstance(node, ast.Name) and node.id in ("Exception", "BaseException")


def count_file(path):
    """Return (broad_lines, silent_lines) for one file."""
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"), filename=path)
    except (OSError, SyntaxError, ValueError) as exc:
        # Counting an unreadable file as clean would hide its handlers.
        print(f"check_excepts: cannot parse {path}: {exc}", file=sys.stderr)
        raise SystemExit(2)
    broad, silent = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and (
                node.type is None or contains_broad(node.type)):
            broad.append(node.lineno)
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                silent.append(node.lineno)
    return broad, silent


def load_baseline():
    try:
        with open(BASELINE, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"check_excepts: cannot read {BASELINE}: {exc}", file=sys.stderr)
        raise SystemExit(2)
    if not isinstance(data, dict):
        print(f"check_excepts: {BASELINE} is not a JSON object", file=sys.stderr)
        raise SystemExit(2)
    return data


def write_baseline(counts):
    data = {p: {"broad": len(b), "silent": len(s)}
            for p, (b, s) in sorted(counts.items())}
    with open(BASELINE, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")


def main(argv):
    mode = "check"
    for arg in argv:
        if arg in ("--init", "--update"):
            mode = arg
        else:
            print(f"check_excepts: unknown argument {arg}", file=sys.stderr)
            return 2
    counts = {p: count_file(p) for p in tracked_files()}
    if mode == "--init":
        if BASELINE.exists():
            print(f"check_excepts: {BASELINE} already exists; refusing --init",
                  file=sys.stderr)
            return 1
        write_baseline(counts)
        print(f"check_excepts: wrote {BASELINE} ({len(counts)} files)")
        return 0
    baseline = load_baseline()
    if mode == "--update":
        if not baseline:
            print(f"check_excepts: {BASELINE} missing; run --init first",
                  file=sys.stderr)
            return 1
        raised = [p for p, (b, s) in counts.items()
                  if len(b) > baseline.get(p, {}).get("broad", 0)
                  or len(s) > baseline.get(p, {}).get("silent", 0)]
        for p in raised:
            print(f"check_excepts: {p} rose above its limit -- {ADVICE}",
                  file=sys.stderr)
        if raised:
            return 1
        write_baseline(counts)
        print(f"check_excepts: lowered {BASELINE} to current counts")
        return 0
    bad, lowered = [], False
    for p, (b, s) in counts.items():
        limits = baseline.get(p, {})
        lb, ls = limits.get("broad", 0), limits.get("silent", 0)
        if len(b) > lb or len(s) > ls:
            bad.append(p)
            print(f"FAIL {p}: broad {len(b)} (limit {lb}), "
                  f"silent {len(s)} (limit {ls})")
            for line in b:
                print(f"  {p}:{line} broad handler -- {ADVICE}")
        elif len(b) < lb or len(s) < ls:
            lowered = True
    if bad:
        print(f"check_excepts: {len(bad)} file(s) over baseline -- {ADVICE}",
              file=sys.stderr)
        return 1
    if lowered:
        print("check_excepts: counts fell; baseline can be lowered "
              "(run --update)")
    print("check_excepts: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
