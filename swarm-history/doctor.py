#!/usr/bin/env python3
"""One-command onboarding doctor: is this machine ready for Pi Swarm?

Roadmap step 16. A fresh machine should get from clone to first $0
local build with one read-only command that says what is present,
what is missing, and the exact next step for each gap:

    python3 swarm-history/doctor.py           # human report
    python3 swarm-history/doctor.py --json    # machine report
    python3 swarm-history/doctor.py --strict  # warnings also fail

The doctor never installs, downloads, writes, or phones home. It
checks the toolchain (Python, git, Ollama, Pi), free disk, the
hardware tier from ``hardware.py``, whether the tier's model is
already pulled and registered with Pi (Ollama holding the weights
does not make a tag selectable by Pi), whether an eval baseline
exists for the gate, and
that the repo layout it expects is present. It only looks for the
baseline; it never runs the benchmark or eval itself.
Missing optional pieces warn with a fix pointer instead of failing,
so a CPU-only control-plane machine (Dell class) still gets a
useful report and a remote-worker next step.

This complements ``scripts/swarm_doctor.py`` (live Legion/WSL service
health: bindings, VRAM, timers). This one is onboarding: fresh
machine, any tier, no services assumed running.
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import sys

MIN_PYTHON = (3, 10)
MIN_DISK_GB = 10.0
EXPECTED_PATHS = (
    "swarm-history/hardware.py",
    "swarm-history/hardware_install.py",
    "docs/HARDWARE-MODEL-TIERS.md",
    "docs/HARDWARE-INSTALL.md",
    "docs/ONBOARDING.md",
)
# The task suite is a required input to the eval harness; the
# baseline report is only historical evidence. They are checked
# independently: a baseline without the suite cannot run the gate.
EVAL_SUITE_PATH = "eval/tasks-v2.json"
EVAL_BASELINE_PATH = "eval/BASELINE-V2-2026-12-21.md"
EVAL_BASELINE_PATHS = (EVAL_BASELINE_PATH,)
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
# Pi selects models from its own registry, not from Ollama: pulling
# a tier tag into Ollama does not make it selectable by the eval.
# The registry lives in Pi's agent directory: $PI_CODING_AGENT_DIR
# when set (non-empty), else ~/.pi/agent -- the same resolution Pi
# itself and extensions/local-templates/free-mode.ts use.
PI_MODELS_REL_PATH = ".pi/agent/models.json"
# The eval harness launches $PI_BIN, else ~/.npm-global/bin/pi
# (eval/harness.py agent_command) -- never a bare `pi` from PATH.
# It launches Pi from a fresh task directory per trial, inheriting
# $PI_BIN and $PI_CODING_AGENT_DIR: a relative override (./pi,
# ./profile) that works in the checkout would point into the trial
# directory there, so the verification and gate commands below
# first pin both to absolute paths resolved from the checkout
# (bare PI_BIN names via PATH lookup, a non-empty
# PI_CODING_AGENT_DIR as given). Pinning exports them, so
# registration, verification and the gate in one shell all agree
# on the same executable and the same registry.
PI_PIN_SHELL = (
    "# Pin Pi paths absolute first: eval trials run Pi from a fresh\n"
    "# directory, where a relative PI_BIN/PI_CODING_AGENT_DIR would\n"
    "# point somewhere else.\n"
    "export PI_BIN=\"$(python3 -c 'import os, shutil; "
    "p = os.path.expanduser(os.environ.get(\"PI_BIN\") or "
    "\"~/.npm-global/bin/pi\"); "
    "print(os.path.abspath(p) if \"/\" in p else "
    "os.path.abspath(shutil.which(p)) if shutil.which(p) else p)')\"\n"
    "[ -z \"${PI_CODING_AGENT_DIR:-}\" ] || "
    "export PI_CODING_AGENT_DIR=\"$(python3 -c 'import os; "
    "print(os.path.abspath(os.path.expanduser("
    "os.environ[\"PI_CODING_AGENT_DIR\"])))')\"")


def resolve_pi_models_path(environ=None):
    """Path of the models.json Pi will actually load.

    A relative $PI_CODING_AGENT_DIR is resolved against the
    current directory (the checkout the doctor/registration run
    from), matching the absolute path the gate commands export
    for the trials.
    """
    env = os.environ if environ is None else environ
    agent_dir = env.get("PI_CODING_AGENT_DIR")
    if agent_dir:
        return (pathlib.Path(os.path.abspath(
            os.path.expanduser(agent_dir))) / "models.json")
    return pathlib.Path.home() / PI_MODELS_REL_PATH
_MODEL_TAG = re.compile(r"^[a-z0-9][a-z0-9._-]*(:[a-z0-9][a-z0-9._-]*)?$")


def _valid_tag(model):
    return str(model) if model and _MODEL_TAG.match(str(model)) else None


def pi_registration_command(model=None, context_tokens=None):
    """Shell command registering the exact tier tag with Pi.

    The bundled Pi registry only lists the 9B/27B rollback models
    under ``ollama``, so a stock tier tag (e.g.
    ``qwen2.5-coder:14b``) is not selectable until it is added to
    Pi's registry -- ``$PI_CODING_AGENT_DIR/models.json`` when that
    variable is set, else ``~/.pi/agent/models.json`` -- against
    the local Ollama endpoint. The doctor stays read-only: it
    prints this command for the operator to run. The command is
    idempotent, preserves every other provider/model already
    registered (including a loopback ``baseUrl`` spelled
    ``localhost`` or ``[::1]``), and refuses -- writing nothing --
    if the registry is unreadable or its ``ollama`` provider
    points somewhere other than local Ollama. The replacement is
    written to a temporary file in the same directory and
    atomically renamed over the registry (following a symlinked
    registry to its target, preserving its permissions), so a
    failed write leaves the original registry byte-for-byte
    intact instead of truncating it into invalid JSON.
    """
    tag = _valid_tag(model) or "<tier-model-tag>"
    try:
        context = int(context_tokens)
    except (TypeError, ValueError):
        context = 32768
    if not 8192 <= context <= 262144:
        context = 32768
    max_tokens = min(8192, max(1024, context // 2))
    lines = [
        "python3 - <<'PY'",
        "import json, os, pathlib, stat, sys, tempfile",
        "from urllib.parse import urlparse",
        f"tag = {json.dumps(tag)}",
        f"context = {context}",
        f"max_tokens = {max_tokens}",
        "# Absolute, so the printed path is the registry the gate",
        "# trials will read even if PI_CODING_AGENT_DIR was relative.",
        "agent_dir = os.path.abspath(os.path.expanduser(",
        "    os.environ.get('PI_CODING_AGENT_DIR')",
        "    or str(pathlib.Path.home() / '.pi' / 'agent')))",
        "# $PI_CODING_AGENT_DIR/models.json, else ~/.pi/agent/models.json",
        "path = pathlib.Path(agent_dir) / 'models.json'",
        "try:",
        "    data = json.loads(path.read_text()) if path.exists() else {}",
        "except (OSError, ValueError) as exc:",
        "    sys.exit(f'cannot read {path} ({exc}); fix it first -- '",
        "             'nothing written')",
        "if not isinstance(data, dict):",
        "    sys.exit(f'{path} is not a JSON object; fix it first -- '",
        "             'nothing written')",
        "providers = data.setdefault('providers', {})",
        "if not isinstance(providers, dict):",
        "    sys.exit(f'{path}: providers is not an object -- '",
        "             'nothing written')",
        "ollama = providers.setdefault('ollama', {})",
        "if not isinstance(ollama, dict):",
        "    sys.exit(f'{path}: providers.ollama is not an object -- '",
        "             'nothing written')",
        f"base = ollama.setdefault('baseUrl', '{OLLAMA_BASE_URL}/v1')",
        "try:",
        "    parsed = urlparse(base)",
        "    local = (parsed.scheme == 'http'",
        "             and parsed.hostname in ('127.0.0.1', 'localhost',",
        "                                     'localhost.', '::1')",
        "             and parsed.port == 11434",
        "             and parsed.path.rstrip('/') == '/v1'",
        "             and not parsed.username and not parsed.password",
        "             and not parsed.query and not parsed.fragment)",
        "except (AttributeError, TypeError, ValueError):",
        "    local = False",
        "if not local:",
        "    sys.exit(f'ollama provider in {path} points at {base}, '",
        f"             'not local Ollama {OLLAMA_BASE_URL}/v1 '",
        "             '(or the same endpoint via localhost/[::1]); '",
        "             'fix it first -- nothing written')",
        "ollama.setdefault('api', 'openai-completions')",
        "ollama.setdefault('apiKey', 'ollama')",
        "ollama.setdefault('compat', {'supportsDeveloperRole': False,",
        "                             'supportsReasoningEffort': False})",
        "models = ollama.setdefault('models', [])",
        "if not isinstance(models, list):",
        "    sys.exit(f'{path}: providers.ollama.models is not a list -- '",
        "             'nothing written')",
        "if tag in [m.get('id') for m in models if isinstance(m, dict)]:",
        "    print(f'ollama/{tag} already registered in {path}')",
        "else:",
        "    models.append({'id': tag,",
        "                   'name': f'{tag} (Ollama tier model)',",
        "                   'reasoning': False, 'input': ['text'],",
        "                   'contextWindow': context,",
        "                   'maxTokens': max_tokens,",
        "                   'cost': {'input': 0, 'output': 0,",
        "                            'cacheRead': 0, 'cacheWrite': 0}})",
        "    # Write through a symlinked registry to its target, and",
        "    # replace atomically: a failed write must not truncate",
        "    # the registry Pi loads every provider from.",
        "    target = path.resolve() if path.is_symlink() else path",
        "    tmp = None",
        "    try:",
        "        target.parent.mkdir(parents=True, exist_ok=True)",
        "        mode = (stat.S_IMODE(target.stat().st_mode)",
        "                if target.exists() else None)",
        "        with tempfile.NamedTemporaryFile(",
        "                'w', dir=target.parent, encoding='utf-8',",
        "                prefix='.models.json.', suffix='.tmp',",
        "                delete=False) as fh:",
        "            tmp = pathlib.Path(fh.name)",
        "            fh.write(json.dumps(data, indent=2) + '\\n')",
        "            fh.flush()",
        "            os.fsync(fh.fileno())",
        "        if mode is not None:",
        "            os.chmod(tmp, mode)",
        "        os.replace(tmp, target)",
        "        tmp = None",
        "        try:",
        "            dir_fd = os.open(target.parent, os.O_RDONLY)",
        "            try:",
        "                os.fsync(dir_fd)",
        "            finally:",
        "                os.close(dir_fd)",
        "        except OSError:",
        "            pass",
        "    except OSError as exc:",
        "        if tmp is not None:",
        "            try:",
        "                tmp.unlink()",
        "            except OSError:",
        "                pass",
        "        sys.exit(f'cannot write {path} ({exc}); original '",
        "                 'registry unchanged')",
        "    print(f'registered ollama/{tag} in {path}')",
        "PY",
    ]
    return "\n".join(lines)


def pi_verify_command(model=None):
    """Read-only proof Pi can select the tag before the gate runs.

    Resolves Pi exactly as the eval harness does ($PI_BIN, else
    ~/.npm-global/bin/pi): a bare `pi` from PATH could list the
    tag while the gate launches a different, missing executable.
    Both paths are pinned absolute first (see PI_PIN_SHELL), so
    a relative $PI_BIN/./pi or $PI_CODING_AGENT_DIR that verifies
    in the checkout is the same executable and registry the
    trials -- launched from fresh directories -- will use.
    """
    tag = _valid_tag(model) or "<tier-model-tag>"
    return (f"{PI_PIN_SHELL}\n"
            f"\"$PI_BIN\" --list-models ollama  # must list "
            f"{tag}; stop if it does not (same executable and "
            "profile the eval gate launches; set PI_BIN if Pi "
            "lives elsewhere)")


def eval_gate_commands(model=None):
    """Tier-proof commands for the exact Ollama tag the installer pulled.

    A stock install pulls a tier model into Ollama; it does not
    provision Basalt. So the eval agent is ``pi:ollama:<tag>`` and
    the worker benchmark points at Ollama's endpoint with the same
    tag -- never the Basalt defaults (port 8080 / ``qwen4``), which
    would test a different model or block on a backend that was
    never installed. (Basalt setups keep their own recipe; see
    docs/ONBOARDING.md.) Each eval invocation also gets its own
    timestamped ``--out`` directory, so a rerun -- including one
    blocked at warmup -- never overwrites a prior run's results.
    The tag must also be registered with Pi first
    (``pi_registration_command``): Ollama holding the weights does
    not make the tag selectable by Pi. The eval command first
    pins ``PI_BIN`` and a non-empty ``PI_CODING_AGENT_DIR`` to
    absolute paths (see PI_PIN_SHELL) and exports them to the
    harness, so the gate launches the executable and reads the
    registry ``pi_verify_command`` checked -- even when PI_BIN
    was set but not exported, and even when either override was
    relative to the checkout while the trials run from fresh
    directories.
    """
    tag = _valid_tag(model) or "<tier-model-tag>"
    eval_cmd = (f"{PI_PIN_SHELL}\n"
                f"python3 -m eval.harness run --suite {EVAL_SUITE_PATH} "
                f"--agent pi:ollama:{tag} --trials 2 "
                "--out ~/eval-results/gate-$(date +%Y%m%d%H%M%S)-$$")
    bench_cmd = ("python3 swarm-history/worker_benchmark.py "
                 f"--base-url {OLLAMA_BASE_URL} --model {tag} "
                 "--concurrency 2,3,4 --rounds 2")
    return eval_cmd, bench_cmd


# Back-compat names: templates with a placeholder tag. Prefer
# eval_gate_commands(<exact tier tag>) so the proof tests the
# model that was actually installed.
EVAL_GATE_CMD, WORKER_BENCH_CMD = eval_gate_commands()


def _check(name, status, detail, fix=""):
    return {"name": name, "status": status, "detail": detail, "fix": fix}


def run_checks(*, python_version=None, which=None, disk_free_gb=None,
               detected=None, recommendation=None, installed_models=(),
               repo_root=None, path_exists=None, eval_baseline_present=None,
               eval_suite_present=None, pi_registered_models=None,
               pi_models_path=None):
    """Build the onboarding report from injected probes (pure, testable).

    ``which`` maps a tool name to a path or None; ``path_exists`` maps
    a repo-relative path to bool. Live probing lives in ``main``.
    """
    which = which or (lambda name: None)
    version = tuple(python_version or sys.version_info[:3])
    checks = []

    if version[:2] >= MIN_PYTHON:
        checks.append(_check("python", "pass",
                             f"Python {'.'.join(map(str, version))}"))
    else:
        checks.append(_check(
            "python", "fail",
            f"Python {'.'.join(map(str, version))} is too old",
            f"Install Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+; the swarm "
            "tooling is stdlib-only and needs nothing else from pip."))

    if which("git"):
        checks.append(_check("git", "pass", "git on PATH"))
    else:
        checks.append(_check(
            "git", "fail", "git not found on PATH",
            "Install git; branches, PRs and the merge queue all need it."))

    tier = (recommendation or {}).get("tier")
    cpu_only = tier == "cpu-only"
    if which("ollama"):
        checks.append(_check("ollama", "pass", "Ollama on PATH"))
    elif cpu_only:
        checks.append(_check(
            "ollama", "warn",
            "Ollama not found; fine for a CPU-only control plane",
            "Either install Ollama from https://ollama.com/download for "
            "the tiny local model, or dispatch to a remote worker on "
            "your tailnet (docs/HARDWARE-INSTALL.md)."))
    else:
        checks.append(_check(
            "ollama", "warn", "Ollama not found on PATH",
            "Install it manually from https://ollama.com/download -- "
            "Pi Swarm never installs software for you -- then re-run "
            "this doctor."))

    if which("pi"):
        checks.append(_check("pi", "pass", "Pi on PATH"))
    else:
        checks.append(_check(
            "pi", "warn", "Pi not found on PATH",
            "Install Pi (the coding agent the swarm drives) and sign in "
            "with a free/local provider first; see docs/ONBOARDING.md."))

    if disk_free_gb is None:
        checks.append(_check("disk", "warn", "free disk unknown",
                             "Check you have room for the model pull "
                             "before applying the install plan."))
    elif disk_free_gb >= MIN_DISK_GB:
        checks.append(_check("disk", "pass",
                             f"{disk_free_gb}GB free"))
    else:
        checks.append(_check(
            "disk", "fail", f"only {disk_free_gb}GB free",
            f"Free up space: model pulls need ~{MIN_DISK_GB:.0f}GB+ "
            "including headroom (see the install plan for your tier)."))

    if tier:
        gpu = (detected or {}).get("gpu") or "no NVIDIA GPU"
        detail = (f"tier {tier} ({gpu}, VRAM "
                  f"{(detected or {}).get('vramGb', '?')}GB, RAM "
                  f"{(detected or {}).get('ramGb', '?')}GB); model "
                  f"{recommendation.get('model')}, context "
                  f"{recommendation.get('contextTokens')}, workers "
                  f"{recommendation.get('parallelWorkers')} -- estimate "
                  "until the eval gate runs here")
        if cpu_only:
            checks.append(_check(
                "hardware", "warn", detail,
                "CPU-only is a control plane, not a coder: use the tiny "
                "model for small edits or dispatch to a gaming-laptop "
                "worker over Tailscale at $0."))
        else:
            checks.append(_check("hardware", "pass", detail))
    else:
        checks.append(_check(
            "hardware", "warn", "hardware tier unknown",
            "Run python3 swarm-history/hardware.py to detect this "
            "machine's tier."))

    # Model presence only makes sense when a pull target is known.
    target = None
    try:
        from hardware_install import TIER_PULLS
        target = TIER_PULLS.get(tier or "", {}).get("model")
    except Exception:
        target = None
    if target:
        installed = {str(m).strip() for m in installed_models or ()}
        if target in installed or f"{target}:latest" in installed:
            checks.append(_check("model", "pass",
                                 f"{target} already pulled"))
        else:
            checks.append(_check(
                "model", "warn", f"{target} not pulled yet",
                "Dry-run the plan first: python3 "
                "swarm-history/hardware_install.py -- then apply with "
                "--apply --yes when you are ready for the download."))

    # Pi registry check: the eval selects ollama/<tag> through Pi,
    # whose bundled registry lacks the stock tier tags. Only when
    # the registry was actually probed (None = not probed).
    gate_model = _valid_tag(target or (recommendation or {}).get("model"))
    context_tokens = (recommendation or {}).get("contextTokens")
    pi_registered = None
    registry_display = (str(pi_models_path) if pi_models_path
                        else f"~/{PI_MODELS_REL_PATH} "
                             "(or $PI_CODING_AGENT_DIR/models.json)")
    if pi_registered_models is not None and gate_model:
        pi_registered = gate_model in {
            str(m).strip() for m in pi_registered_models or ()}
        if pi_registered:
            checks.append(_check(
                "pi-model", "pass",
                f"ollama/{gate_model} registered in Pi "
                f"({registry_display})"))
        else:
            checks.append(_check(
                "pi-model", "warn",
                f"ollama/{gate_model} is not registered in Pi "
                f"({registry_display}); pulling it into Ollama "
                "does not make it selectable, so the eval gate "
                "cannot run against it yet",
                "Register the exact tag with Pi against local "
                "Ollama first (the doctor itself writes nothing): "
                f"{pi_registration_command(gate_model, context_tokens)}"
                f"\nThen verify: {pi_verify_command(gate_model)} "
                "(Basalt-only setups do not need this.)"))

    if path_exists is not None:
        missing = [p for p in EXPECTED_PATHS if not path_exists(p)]
        if missing:
            checks.append(_check(
                "repo", "warn",
                "missing expected files: " + ", ".join(missing),
                "Run the doctor from a full pi-legion-setup checkout; "
                "a partial copy cannot onboard itself."))
        else:
            checks.append(_check("repo", "pass",
                                 "repo layout complete"))
    elif repo_root is not None:
        root = pathlib.Path(repo_root)
        missing = [p for p in EXPECTED_PATHS if not (root / p).exists()]
        checks.append(_check(
            "repo", "warn" if missing else "pass",
            ("missing expected files: " + ", ".join(missing)) if missing
            else "repo layout complete",
            "Run the doctor from a full pi-legion-setup checkout."
            if missing else ""))

    if eval_suite_present is False:
        # Required input missing: no eval command is runnable yet,
        # whatever historical baseline happens to be lying around.
        checks.append(_check(
            "eval-gate", "warn",
            f"eval task suite {EVAL_SUITE_PATH} is missing; the "
            "eval gate cannot run"
            + (" (a historical baseline report is present, but it "
               "is not a substitute for the suite)"
               if eval_baseline_present else ""),
            f"Restore {EVAL_SUITE_PATH} from a full pi-legion-setup "
            "checkout (e.g. git restore -- "
            f"{EVAL_SUITE_PATH}) before running the eval gate; "
            "then re-run this doctor for the exact tier-proof "
            "commands."))
    elif eval_baseline_present is False:
        # Suite present, no baseline yet: warn with commands
        # generated for the exact tag the installer pulled
        # (falling back to the tier recommendation's model).
        model = target or (recommendation or {}).get("model")
        eval_cmd, bench_cmd = eval_gate_commands(model)
        if pi_registered:
            prefix = (f"Verify Pi can select the tag: "
                      f"{pi_verify_command(model)}; then run")
        else:
            # Registration before the gate, always: a pulled but
            # unregistered tag warms up in Ollama, then Pi cannot
            # select it and the eval never runs.
            prefix = (
                "First register the exact tag with Pi (pulling it "
                "into Ollama does not register it; the doctor "
                "itself writes nothing): "
                f"{pi_registration_command(model, context_tokens)}"
                f"\nThen verify Pi can select it: "
                f"{pi_verify_command(model)}. Then run")
        checks.append(_check(
            "eval-gate", "warn",
            "no eval baseline found yet; the tier is an estimate",
            f"{prefix} the eval gate against the installed Ollama "
            f"model: {eval_cmd} then the worker benchmark: "
            f"{bench_cmd} (each eval run writes to its own "
            "timestamped directory, so reruns never overwrite "
            "prior results)"))
    elif eval_baseline_present is True or eval_suite_present is True:
        checks.append(_check(
            "eval-gate", "pass",
            "eval task suite and baseline present; the tier "
            "can be proven against the gate"
            if eval_baseline_present is True else
            "eval task suite present; the tier can be proven "
            "against the gate"))

    failures = [c for c in checks if c["status"] == "fail"]
    warnings = [c for c in checks if c["status"] == "warn"]
    next_steps = [c["fix"] for c in failures + warnings if c["fix"]]
    if not next_steps:
        next_steps = ["All checks pass. Dry-run the install plan "
                      "(python3 swarm-history/hardware_install.py), "
                      "apply it, run the eval gate, and record the "
                      "proven tier in the build ledger."]
    return {
        "ok": not failures,
        "tier": tier,
        "classification": "local", "costClass": "$0",
        "estimate": True, "proven": False,
        "checks": checks,
        "failures": len(failures), "warnings": len(warnings),
        "nextSteps": next_steps,
        "note": "Read-only: nothing was installed, downloaded, or "
                "written. The tier is an estimate until the eval "
                "gate proves it on this machine.",
    }


def _live_probes(no_probe):
    detected = recommendation = None
    try:
        import hardware
        detected = hardware.detect()
        recommendation = hardware.recommend(detected["vramGb"],
                                            detected["ramGb"])
    except Exception:
        pass
    installed = ()
    ollama = shutil.which("ollama")
    if ollama and not no_probe:
        try:
            from hardware_install import _probe_installed_models
            installed = _probe_installed_models(ollama)
        except Exception:
            installed = ()
    try:
        disk_free_gb = round(shutil.disk_usage(
            pathlib.Path.home()).free / 1e9, 1)
    except Exception:
        disk_free_gb = None
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    return {
        "which": shutil.which, "disk_free_gb": disk_free_gb,
        "detected": detected, "recommendation": recommendation,
        "installed_models": installed, "repo_root": repo_root,
    }


def _registered_ollama_models(path):
    """Model ids registered under Pi's ollama provider (read-only).

    Missing or unreadable registry means none are registered; the
    registration command the doctor prints explains how to fix an
    unreadable file without overwriting it.
    """
    try:
        data = json.loads(pathlib.Path(path).read_text())
        models = data["providers"]["ollama"]["models"]
        return tuple(m["id"] for m in models
                     if isinstance(m, dict) and m.get("id"))
    except Exception:
        return ()


def main(argv=None, *, repo_root=None, pi_models_path=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true",
                        help="exit non-zero on warnings too")
    parser.add_argument("--no-probe", action="store_true",
                        help="do not query Ollama for installed models")
    parser.add_argument("--cache-dir", default=None,
                        help="exact-match cache dir for this report "
                             "(keyed by commit + probe facts; no semantic "
                             "cache, near-miss is a miss)")
    args = parser.parse_args(argv)
    probes = _live_probes(args.no_probe)
    if repo_root is not None:
        probes["repo_root"] = repo_root
    root = pathlib.Path(probes["repo_root"])
    probes["eval_suite_present"] = (root / EVAL_SUITE_PATH).exists()
    probes["eval_baseline_present"] = (root / EVAL_BASELINE_PATH).exists()
    registry_path = (pathlib.Path(pi_models_path) if pi_models_path
                     else resolve_pi_models_path())
    probes["pi_registered_models"] = _registered_ollama_models(
        registry_path)
    probes["pi_models_path"] = str(registry_path)
    report = run_checks(**probes)
    cache_meta = None
    if args.cache_dir:
        import hashlib
        import exact_cache
        cache = exact_cache.ExactCache(args.cache_dir)
        facts = {k: probes.get(k) for k in (
            'disk_free_gb', 'detected', 'recommendation',
            'installed_models', 'repo_root', 'eval_suite_present',
            'eval_baseline_present', 'pi_registered_models',
            'pi_models_path')}
        key = (f"{exact_cache.git_commit(str(root))}:"
               f"{hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()[:16]}")
        report, hit = exact_cache.cached(cache, 'doctor', key,
                                         lambda: run_checks(**probes))
        cache_meta = {"hit": hit, **cache.stats()}
    report["cache"] = cache_meta
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        marks = {"pass": "ok", "warn": "??", "fail": "XX"}
        print(f"Pi Swarm onboarding doctor -- tier "
              f"{report['tier'] or 'unknown'} (local $0, estimate)")
        for check in report["checks"]:
            print(f"[{marks.get(check['status'], check['status'])}] "
                  f"{check['name']}: {check['detail']}")
            if check["fix"]:
                print(f"     fix: {check['fix']}")
        if cache_meta:
            rate = cache_meta["hitRate"]
            print(f"[cache] {'hit' if cache_meta['hit'] else 'miss'}; "
                  f"hit rate {rate if rate is not None else 'n/a'} "
                  f"({cache_meta['hits']} hits / {cache_meta['misses']} "
                  "misses)")
        print("Next steps:")
        for i, step in enumerate(report["nextSteps"], 1):
            print(f"  {i}. {step}")
        print(report["note"])
    if not report["ok"] or (args.strict and report["warnings"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
