#!/usr/bin/env python3
"""Ensure the Herdr pi-swarm workspace is lead + N focused workers + shell.

Default N=3 (PI_WORKER_COUNT), matching Basalt's 4 slots: lead plus
worker1..worker3 (architect/builder, tester/verifier, judge/interrogator),
with a plain shell pane alongside that consumes no model slot. Scaling
beyond 3 workers is only allowed with a sharpened-plan justification
(`--justify` or PI_SCALE_JUSTIFICATION), which is recorded in the scale
justification log (PI_SCALE_LOG, default ~/.local/state/pi-swarm/
scale-justifications.log). Idempotent: existing labelled panes are left
untouched, missing roles are created by splitting the shell (or first)
pane.

Usage:
  pi_herdr_swarm.py [--dry-run] [--check] [--workers N] [--justify REASON]
"""
import argparse
from datetime import datetime, timezone
import json
import os
import subprocess
import sys

HERDR = os.environ.get("HERDR_BIN", os.path.expanduser("~/.local/bin/herdr"))
REPO = os.environ.get("PI_REPO", os.path.expanduser("~/code/pi-legion-setup"))
WT_BASE = os.path.expanduser("~/code/.worktrees/pi-legion-setup")
WORKSPACE_LABEL = os.environ.get("PI_HERDR_WORKSPACE", "pi-swarm")


def roles(worker_count, justification=None):
    """Lead + worker_count workers + shell; >3 workers need a justification."""
    if worker_count < 1:
        raise ValueError("worker count must be >= 1")
    if worker_count > 3 and not (justification or "").strip():
        raise ValueError(
            "scaling beyond the default lead + 3 focused roles requires a "
            "sharpened-plan justification (PI_SCALE_JUSTIFICATION or --justify)")
    return ["lead"] + [f"worker{i}" for i in range(1, worker_count + 1)] + ["shell"]


def record_justification(workers, reason, path=None):
    """Append the scale-up reason to the justification log; return the path."""
    path = path or os.environ.get(
        "PI_SCALE_LOG", os.path.expanduser("~/.local/state/pi-swarm/scale-justifications.log"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{stamp} workers={workers} reason={reason}\n")
    return path


def role_cwd(role):
    if role == "worker3":
        path = os.path.join(WT_BASE, "swarm-worker3")
        return path if os.path.isdir(path) else REPO
    if role in ("worker1", "worker2"):
        path = os.path.join(WT_BASE, f"prompt7-basalt-resume-{role}")
        return path if os.path.isdir(path) else REPO
    return REPO


def herdr(*args):
    out = subprocess.run([HERDR, *args], capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError(f"herdr {' '.join(args)} failed: {out.stderr.strip() or out.stdout.strip()}")
    return json.loads(out.stdout) if out.stdout.strip() else {}


def workspace_panes():
    workspaces = herdr("workspace", "list")["result"]["workspaces"]
    ws = next((w for w in workspaces if w.get("label") == WORKSPACE_LABEL), None)
    if ws is None:
        return None, {}, []
    panes = herdr("pane", "list")["result"]["panes"]
    mine = [p for p in panes if p.get("workspace_id") == ws["workspace_id"]]
    labelled = {p["label"]: p for p in mine if p.get("label")}
    return ws, labelled, mine


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true", help="report layout, exit 1 if a role is missing")
    ap.add_argument("--workers", type=int,
                    default=int(os.environ.get("PI_WORKER_COUNT", "3")))
    ap.add_argument("--justify", default="",
                    help="sharpened-plan reason for scaling beyond lead + 3 workers")
    args = ap.parse_args()
    justification = (args.justify or os.environ.get("PI_SCALE_JUSTIFICATION", "")).strip()
    try:
        want = roles(args.workers, justification)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.workers > 3 and not args.check and not args.dry_run:
        print(f"scale justification recorded: {record_justification(args.workers, justification)}")
    ws, panes, all_panes = workspace_panes()
    if ws is None:
        print(f"workspace {WORKSPACE_LABEL!r} not found; start Herdr and create it first")
        return 1
    if not all_panes:
        print(f"workspace {WORKSPACE_LABEL!r} has no panes; open a shell pane in it first")
        return 1
    missing = [r for r in want if r not in panes]
    for role in want:
        pane = panes.get(role)
        print(f"{role}: {pane['pane_id'] if pane else 'MISSING'}")
    if args.check:
        return 1 if missing else 0
    if not missing:
        print("layout already lead + %d workers + shell; nothing to do" % args.workers)
        return 0
    # Fresh workspace: adopt an unlabeled starter pane as the shell.
    if "shell" in missing:
        starter = next((p for p in all_panes if not p.get("label")), None)
        if starter is not None:
            if args.dry_run:
                print(f"would adopt unlabeled pane {starter['pane_id']} as shell")
            else:
                herdr("pane", "rename", starter["pane_id"], "shell")
                print(f"adopted {starter['pane_id']} as shell")
            panes["shell"] = starter
            missing.remove("shell")
    anchor = (panes.get("shell") or all_panes[0])["pane_id"]
    for role in missing:
        if args.dry_run:
            print(f"would create {role} by splitting {anchor}, cwd={role_cwd(role)}")
            continue
        result = herdr("pane", "split", "--pane", anchor, "--direction", "down",
                       "--cwd", role_cwd(role), "--env", f"PI_ROLE={role}", "--no-focus")
        pane_id = result["result"]["pane"]["pane_id"]
        herdr("pane", "rename", pane_id, role)
        if role != "shell":
            herdr("agent", "start", role, "--kind", "pi", "--pane", pane_id,
                  "--timeout", "60000")
        print(f"created {role}: {pane_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
