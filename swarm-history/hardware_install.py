#!/usr/bin/env python3
"""Hardware auto-detect -> install/benchmark plan (dry-run by default).

Roadmap step 9: detect the machine, recommend a free/local tier
(``hardware.py``), then plan the model pull, a smoke test, and the
eval/benchmark gate that proves (or demotes) the pick.

Safety contract -- no surprise installs:

* The default is a *plan*. Nothing is downloaded, installed, or run
  unless the caller passes both ``--apply`` and ``--yes``.
* This module never installs Ollama (or anything else) itself. If
  Ollama is missing the plan is ``blocked`` with a manual-install
  pointer; there is no ``curl | sh``, no package manager, no sudo.
* Commands are argv lists, never shell strings, and the model tag
  must match a strict allowlist pattern before it can reach a command.
* Ledger honesty: the tier is an *estimate* (``proven: False``) until
  the benchmark/eval gate has actually run on this machine. A plan,
  a pull, or a smoke test never upgrades that claim, and ``$0`` is
  the local cost class, not a proven build cost.

    python3 swarm-history/hardware_install.py            # dry-run plan
    python3 swarm-history/hardware_install.py --json
    python3 swarm-history/hardware_install.py --vram-gb 12 --ram-gb 64
    python3 swarm-history/hardware_install.py --apply --yes   # pull+smoke
"""
import argparse
import json
import pathlib
import re
import shutil
import subprocess
import sys

# One concrete, pullable Ollama tag per tier from hardware.TIERS.
# Sizes are Q4_K_M download estimates from docs/HARDWARE-MODEL-TIERS.md
# (checked 2026-12-20); they size the disk check, nothing more.
# The Legion's Basalt profile is provisioned separately and is
# deliberately NOT auto-installed here -- gaming-12 pulls the stock
# 14B, and Basalt stays an operator decision.
TIER_PULLS = {
    "workstation-24": {"model": "qwen3-coder:30b", "downloadGb": 19.0,
                       "licence": "Apache-2.0"},
    "gaming-16": {"model": "qwen2.5-coder:14b", "downloadGb": 9.0,
                  "licence": "Apache-2.0"},
    "gaming-12": {"model": "qwen2.5-coder:14b", "downloadGb": 9.0,
                  "licence": "Apache-2.0"},
    "gaming-8": {"model": "qwen2.5-coder:7b", "downloadGb": 4.7,
                 "licence": "Apache-2.0"},
    "gaming-6": {"model": "qwen3:4b", "downloadGb": 2.5,
                  "licence": "Apache-2.0"},
    "gaming-4": {"model": "qwen3:4b", "downloadGb": 2.5,
                  "licence": "Apache-2.0"},
    "cpu-only": {"model": "qwen2.5-coder:1.5b", "downloadGb": 1.0,
                 "licence": "Apache-2.0"},
}

_MODEL_TAG = re.compile(r"^[a-z0-9][a-z0-9._-]*(:[a-z0-9][a-z0-9._-]*)?$")
SMOKE_PROMPT = "Reply with exactly: SWARM-OK"
DISK_HEADROOM = 1.2  # weights + KV cache + partial-download slack


def valid_model_tag(tag):
    """Strict allowlist so a tag can never smuggle shell/argv tricks."""
    return bool(tag) and bool(_MODEL_TAG.match(str(tag)))


def _step(step_id, title, status, command=None, mutating=False, reason=""):
    return {
        "id": step_id, "title": title, "status": status,
        "command": command, "mutating": mutating,
        "requiresConfirmation": mutating, "reason": reason,
    }


def build_plan(recommendation, detected=None, *, ollama_present=False,
               installed_models=(), disk_free_gb=None):
    """Turn a hardware.recommend() dict into an install/benchmark plan.

    Pure function: probes (Ollama presence, installed models, free
    disk) are passed in, so tests and the doctor can plan without
    touching the machine. Unknown disk space warns, never blocks;
    a missing Ollama or too little disk blocks the pull.
    """
    tier = (recommendation or {}).get("tier", "")
    pull = TIER_PULLS.get(tier)
    if pull is None:
        return {
            "ok": False, "dryRun": True, "tier": tier or None,
            "classification": "local", "costClass": "$0",
            "estimate": True, "proven": False, "steps": [],
            "blockedReason": f"unknown tier {tier!r}; run "
                             "swarm-history/hardware.py first",
        }
    model = pull["model"]
    assert valid_model_tag(model), model
    installed = {str(m).strip() for m in installed_models or ()}
    already = model in installed or f"{model}:latest" in installed
    needed_gb = round(pull["downloadGb"] * DISK_HEADROOM, 1)

    steps = [_step("detect", f"Detected tier {tier} "
                   f"({(detected or {}).get('gpu') or 'no NVIDIA GPU'}, "
                   f"VRAM {(detected or {}).get('vramGb', '?')}GB, "
                   f"RAM {(detected or {}).get('ramGb', '?')}GB)",
                   "done")]
    blocked = ""
    if not ollama_present:
        blocked = ("Ollama not found on PATH. Install it manually from "
                   "https://ollama.com/download, then re-run; this tool "
                   "never installs software for you.")
        steps.append(_step("ollama", "Check Ollama is installed",
                           "blocked", reason=blocked))
    else:
        steps.append(_step("ollama", "Check Ollama is installed", "done"))

    if already:
        steps.append(_step("disk", "Check free disk for the model pull",
                           "skipped", reason=f"{model} already installed"))
        steps.append(_step("pull", f"Pull {model} ({pull['licence']}, "
                           f"~{pull['downloadGb']}GB)", "skipped",
                           command=["ollama", "pull", model], mutating=True,
                           reason="already installed; nothing to download"))
    elif disk_free_gb is not None and disk_free_gb < needed_gb:
        blocked = blocked or (f"only {disk_free_gb}GB free; need "
                              f"~{needed_gb}GB for {model} plus headroom")
        steps.append(_step("disk", "Check free disk for the model pull",
                           "blocked", reason=blocked))
        steps.append(_step("pull", f"Pull {model}", "blocked",
                           command=["ollama", "pull", model], mutating=True,
                           reason="insufficient free disk"))
    else:
        disk_reason = (f"{disk_free_gb}GB free, ~{needed_gb}GB needed"
                       if disk_free_gb is not None else
                       "free disk unknown; check before applying")
        steps.append(_step("disk", "Check free disk for the model pull",
                           "ready" if disk_free_gb is not None else "warn",
                           reason=disk_reason))
        steps.append(_step("pull", f"Pull {model} ({pull['licence']}, "
                           f"~{pull['downloadGb']}GB)",
                           "blocked" if blocked else "ready",
                           command=["ollama", "pull", model], mutating=True,
                           reason=blocked or "downloads the model weights; "
                                             "the only mutating step"))

    steps.append(_step("smoke", "Smoke test: model answers a fixed prompt",
                       "blocked" if blocked else "ready",
                       command=["ollama", "run", model, SMOKE_PROMPT],
                       reason="expect exactly SWARM-OK; a pass proves the "
                              "model loads, not that the tier is good"))
    steps.append(_step("benchmark", "Benchmark / eval gate on this machine",
                       "manual",
                       reason="run the eval gate (and "
                              "swarm-history/worker_benchmark.py against "
                              "the serving endpoint) before trusting the "
                              "tier; a gate failure demotes the model for "
                              "this hardware, whatever the plan said"))
    steps.append(_step("ledger", "Record the proven tier in the build ledger",
                       "manual",
                       reason="only after the gate passes: record model, "
                              "tier, local/$0 classification and the gate "
                              "result. Until then this plan is an "
                              "estimate, not proof"))

    return {
        "ok": not blocked, "dryRun": True, "tier": tier,
        "model": model, "licence": pull["licence"],
        "downloadGb": pull["downloadGb"], "diskNeededGb": needed_gb,
        "alreadyInstalled": already,
        "contextTokens": recommendation.get("contextTokens"),
        "parallelWorkers": recommendation.get("parallelWorkers"),
        "classification": "local", "costClass": "$0",
        "estimate": True, "proven": False,
        "blockedReason": blocked, "steps": steps,
        "nextStep": ("Re-run with --apply --yes to pull and smoke-test, "
                     "then run the eval gate." if not blocked else
                     "Fix the blocked step, then re-run the dry-run plan."),
    }


def execute_plan(plan, runner, *, apply=False, confirm=False):
    """Run the ready command steps of a plan through ``runner(argv)``.

    Refuses unless ``apply`` and ``confirm`` are both true -- the
    dry-run default can never mutate by accident. ``runner`` returns
    an object/dict with ``returncode`` (and optionally ``stdout``);
    execution stops at the first failure. Manual/blocked/skipped
    steps are reported, never run. Even a clean run leaves
    ``proven`` False: only the benchmark/eval gate can prove a tier.
    """
    results = []
    if not (apply and confirm):
        return {"executed": False, "proven": False, "results": results,
                "reason": "dry-run: pass apply and confirm (CLI: "
                          "--apply --yes) to run anything"}
    if not plan.get("ok"):
        return {"executed": False, "proven": False, "results": results,
                "reason": plan.get("blockedReason") or "plan is blocked"}
    for step in plan.get("steps", []):
        command = step.get("command")
        if step.get("status") != "ready" or not command:
            results.append({"id": step.get("id"),
                            "status": step.get("status"), "ran": False})
            continue
        if command[:2] == ["ollama", "pull"] and not valid_model_tag(
                command[2] if len(command) > 2 else ""):
            results.append({"id": step["id"], "status": "refused",
                            "ran": False,
                            "reason": "model tag failed the allowlist"})
            break
        outcome = runner(list(command))
        code = (outcome.get("returncode") if isinstance(outcome, dict)
                else getattr(outcome, "returncode", 1))
        stdout = (outcome.get("stdout", "") if isinstance(outcome, dict)
                  else getattr(outcome, "stdout", "") or "")
        entry = {"id": step["id"], "ran": True, "returncode": code,
                 "status": "done" if code == 0 else "failed"}
        if step["id"] == "smoke":
            entry["smokeOk"] = stdout.strip() == "SWARM-OK"
            if code == 0 and not entry["smokeOk"]:
                entry["status"] = "failed"
                entry["reason"] = "smoke reply was not exactly SWARM-OK"
        results.append(entry)
        if entry["status"] == "failed":
            break
    return {"executed": True, "proven": False, "results": results,
            "reason": "pull/smoke done is not proof; run the benchmark/"
                      "eval gate, then record the tier in the ledger"}


def _probe_installed_models(ollama):
    """Read-only `ollama list`; any failure means 'unknown', not empty."""
    try:
        out = subprocess.run([ollama, "list"], capture_output=True,
                             text=True, timeout=15, check=False)
    except Exception:
        return ()
    if out.returncode != 0:
        return ()
    names = []
    for line in out.stdout.splitlines()[1:]:  # skip header
        parts = line.split()
        if parts:
            names.append(parts[0])
    return tuple(names)


def _detect_and_recommend(vram_gb, ram_gb):
    """Use the sibling hardware.py when present; degrade honestly."""
    try:
        import hardware  # swarm-history/hardware.py, same directory
    except Exception:
        detected = {"ramGb": ram_gb or 0, "vramGb": vram_gb or 0, "gpu": ""}
        return detected, {"tier": "cpu-only", "contextTokens": 8192,
                          "parallelWorkers": 1}
    detected = hardware.detect()
    vram = detected["vramGb"] if vram_gb is None else vram_gb
    ram = detected["ramGb"] if ram_gb is None else ram_gb
    return detected, hardware.recommend(vram, ram)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--vram-gb", type=float, default=None)
    parser.add_argument("--ram-gb", type=float, default=None)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--apply", action="store_true",
                        help="actually pull + smoke-test (needs --yes)")
    parser.add_argument("--yes", action="store_true",
                        help="confirm the mutating pull step")
    parser.add_argument("--no-probe", action="store_true",
                        help="do not query Ollama for installed models")
    args = parser.parse_args(argv)
    if args.apply and not args.yes:
        print("Refusing: --apply needs --yes. Nothing was run.",
              file=sys.stderr)
        return 2

    detected, recommendation = _detect_and_recommend(args.vram_gb,
                                                     args.ram_gb)
    ollama = shutil.which("ollama")
    installed = (_probe_installed_models(ollama)
                 if ollama and not args.no_probe else ())
    try:
        disk_free_gb = round(shutil.disk_usage(
            pathlib.Path.home()).free / 1e9, 1)
    except Exception:
        disk_free_gb = None
    plan = build_plan(recommendation, detected,
                      ollama_present=bool(ollama),
                      installed_models=installed,
                      disk_free_gb=disk_free_gb)

    outcome = None
    if args.apply:
        def runner(command):
            return subprocess.run(command, capture_output=True, text=True,
                                  timeout=3600, check=False)
        outcome = execute_plan(plan, runner, apply=True, confirm=True)
        plan = {**plan, "dryRun": False, "execution": outcome}

    if args.json:
        print(json.dumps(plan, indent=2))
    else:
        print(f"Tier {plan.get('tier')}: {plan.get('model')} "
              f"({plan.get('licence')}, ~{plan.get('downloadGb')}GB, "
              f"local $0, estimate -- not proven until the eval gate)")
        for step in plan["steps"]:
            mark = {"done": "ok", "ready": "->", "warn": "??",
                    "blocked": "XX", "skipped": "--",
                    "manual": ".."}.get(step["status"], step["status"])
            cmd = " ".join(step["command"]) if step["command"] else ""
            print(f"[{mark}] {step['title']}" + (f"  $ {cmd}" if cmd else ""))
            if step["reason"]:
                print(f"     {step['reason']}")
        if outcome is not None:
            print(f"Execution: {outcome['reason']}")
            for entry in outcome["results"]:
                if entry.get("ran"):
                    print(f"  {entry['id']}: {entry['status']}")
        else:
            print("Dry-run: nothing was downloaded or run.")
        print(plan["nextStep"])
    if outcome is not None and any(
            e.get("status") == "failed" for e in outcome["results"]):
        return 1
    return 0 if plan["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
