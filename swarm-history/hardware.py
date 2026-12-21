#!/usr/bin/env python3
"""Hardware detection + free/local model tier recommendation.

Pi Swarm identity: free + local first, on hardware the user already
has. This module detects RAM/VRAM, picks a practical tier, and
recommends a model, context, and worker count with graceful
degradation. Recommendations are estimates until the eval gate
benchmarks the model on the actual machine; paid escalation is always
optional and never the default.

    python3 swarm-history/hardware.py          # detect this machine
    python3 swarm-history/hardware.py --vram-gb 12 --ram-gb 64
    python3 swarm-history/hardware.py --json
"""
import argparse
import ctypes
import json
import math
import os
import shutil
import subprocess
import sys

# Tier table: (min VRAM GB, tier, model, quant, context, workers, note)
# Model sizes/licences verified 2026-12-20; see docs/HARDWARE-MODEL-TIERS.md.
TIERS = [
    (24, "workstation-24", "qwen3-coder:30b / devstral-small-2:24b",
     "Q4_K_M", 131072, 4,
     "Strong local coding; 30B-A3B MoE or 24B dense, Apache-2.0."),
    (16, "gaming-16", "devstral-small-2:24b (tight) / qwen2.5-coder:14b",
     "Q4_K_M", 65536, 3,
     "14B comfortable; 24B only with short context."),
    (12, "gaming-12", "qwen2.5-coder:14b / basalt qwen4 (Legion profile)",
     "Q4_K_M", 65536, 3,
     "Brian's Legion class: MoE offload to RAM makes bigger models viable."),
    (8, "gaming-8", "qwen2.5-coder:7b", "Q4_K_M/Q6_K", 32768, 2,
     "Useful single-feature coding; sequential review."),
    (6, "gaming-6", "qwen2.5-coder:7b (Q3) / qwen3:4b", "Q3_K_M/Q4_K_M",
     16384, 1, "Small edits and explanations; one worker."),
    (4, "gaming-4", "qwen3:4b / qwen2.5-coder:3b", "Q4_K_M", 16384, 1,
     "Autocomplete-class plus simple tasks; escalate hard work."),
    (0, "cpu-only", "qwen2.5-coder:1.5b / qwen3:1.7b (or remote worker)",
     "Q4_K_M", 8192, 1,
     "Control plane + tiny model; prefer a remote Legion/tailnet worker "
     "for real coding. Dell Latitude 5310 class."),
]


def recommend(vram_gb=0, ram_gb=0):
    """Pick the highest tier the hardware supports; degrade gracefully."""
    vram = max(0.0, float(vram_gb or 0))
    ram = max(0.0, float(ram_gb or 0))
    for min_vram, tier, model, quant, context, workers, note in TIERS:
        if vram >= min_vram:
            # RAM pressure shrinks context/workers before model choice.
            if ram and ram < 16:
                context = min(context, 16384)
                workers = 1
            elif ram and ram < 32:
                context = min(context, 32768)
                workers = min(workers, 2)
            return {
                "tier": tier, "vramGb": vram, "ramGb": ram,
                "model": model, "quantization": quant,
                "contextTokens": context, "parallelWorkers": workers,
                "classification": "local", "costClass": "$0",
                "note": note,
                "estimate": True,
                "nextStep": "Install the model, run the eval gate on this "
                            "machine, and record the result in the build "
                            "ledger before trusting the tier.",
            }
    raise AssertionError("unreachable: cpu-only tier matches everything")


def _windows_ram_gb():
    """Total physical RAM via GlobalMemoryStatusEx (no os.sysconf there)."""
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_uint32),
                    ("dwMemoryLoad", ctypes.c_uint32),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64)]

    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    query = ctypes.windll.kernel32.GlobalMemoryStatusEx
    query.argtypes = [ctypes.POINTER(MemoryStatus)]
    query.restype = ctypes.c_int
    if not query(ctypes.byref(status)):
        return 0.0
    return status.ullTotalPhys / 1e9


def _detect_ram_gb():
    try:
        if sys.platform == "win32":
            ram_gb = _windows_ram_gb()
        else:
            ram_gb = (os.sysconf("SC_PHYS_PAGES")
                      * os.sysconf("SC_PAGE_SIZE") / 1e9)
    except Exception:
        return 0.0
    return ram_gb if math.isfinite(ram_gb) and ram_gb > 0 else 0.0


def _parse_gpu_inventory(stdout):
    """Largest usable card in nvidia-smi CSV output; skip unusable rows."""
    gpu, vram_gb = "", 0.0
    for line in (stdout or "").splitlines():
        if "," not in line:
            continue
        name, mib = line.rsplit(",", 1)
        name = name.strip()
        if not name:
            continue
        try:
            mib = float(mib.strip())
        except ValueError:
            continue
        if not math.isfinite(mib) or mib <= 0:
            continue
        card_vram_gb = mib * 1024 * 1024 / 1e9
        if card_vram_gb > vram_gb:
            gpu, vram_gb = name, card_vram_gb
    return gpu, vram_gb


def _detect_gpu():
    try:
        # WSL exposes nvidia-smi under /usr/lib/wsl/lib, often off PATH.
        smi = (shutil.which("nvidia-smi")
               or shutil.which("nvidia-smi", path="/usr/lib/wsl/lib"))
        if not smi:
            return "", 0.0
        out = subprocess.run(
            [smi, "--query-gpu=name,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=False)
    except Exception:
        return "", 0.0
    return _parse_gpu_inventory(out.stdout)


def detect():
    """Best-effort local detection; never raises, unknowns are 0."""
    ram_gb = _detect_ram_gb()
    gpu, vram_gb = _detect_gpu()
    return {"ramGb": round(ram_gb, 1), "vramGb": round(vram_gb, 1), "gpu": gpu}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--vram-gb", type=float, default=None)
    parser.add_argument("--ram-gb", type=float, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    detected = detect()
    vram = detected["vramGb"] if args.vram_gb is None else args.vram_gb
    ram = detected["ramGb"] if args.ram_gb is None else args.ram_gb
    result = {"detected": detected, "recommendation": recommend(vram, ram)}
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        r = result["recommendation"]
        print(f"Detected: {detected['gpu'] or 'no NVIDIA GPU'} "
              f"VRAM {vram}GB, RAM {ram}GB")
        print(f"Tier: {r['tier']}  model: {r['model']} ({r['quantization']})")
        print(f"Context: {r['contextTokens']}  workers: {r['parallelWorkers']}"
              f"  cost class: {r['costClass']} (estimate)")
        print(r["note"])
        print(r["nextStep"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
