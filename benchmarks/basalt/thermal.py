"""15-minute thermal and VRAM soak logger using nvidia-smi (injectable for tests)."""

from __future__ import annotations

import csv
import pathlib
import statistics
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Callable


def _parse_float(raw: str) -> float | None:
    cleaned = raw.strip()
    if not cleaned or cleaned.upper() in ("N/A", "[N/A]", "[NOT SUPPORTED]"):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def sample_nvidia_smi(timeout_sec: float = 5.0) -> dict[str, Any]:
    """Query GPU temperature, VRAM, power, SM clock, and throttle bitmask."""
    cmd = [
        "nvidia-smi",
        "--query-gpu=temperature.gpu,memory.used,memory.total,power.draw,clocks.sm,clocks_throttle_reasons.active",
        "--format=csv,noheader,nounits",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout).strip()[:200]}
        line = next((ln for ln in proc.stdout.splitlines() if ln.strip()), "")
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 6:
            return {"ok": False, "error": f"unexpected nvidia-smi output: {line!r}"}
        throttle_raw = parts[5]
        # 0x0000000000000000 or 0x0000000000000001 (GpuIdle) means not thermally/power throttled
        throttled = False
        try:
            mask = int(throttle_raw, 16) if throttle_raw.lower().startswith("0x") else int(throttle_raw)
            # Bit 0x1 is GpuIdle; ignore idle bit when counting active throttling
            throttled = (mask & ~0x1) != 0
        except ValueError:
            throttled = throttle_raw.lower() not in ("", "none", "n/a", "[not supported]")
        return {
            "ok": True,
            "temp_c": _parse_float(parts[0]),
            "vram_used_mib": _parse_float(parts[1]),
            "vram_total_mib": _parse_float(parts[2]),
            "power_w": _parse_float(parts[3]),
            "sm_clock_mhz": _parse_float(parts[4]),
            "throttle_raw": throttle_raw,
            "throttled": throttled,
        }
    except FileNotFoundError:
        return {"ok": False, "error": "nvidia-smi not found"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def run_thermal_soak(
    workload_fn: Callable[[int], dict[str, Any]],
    csv_path: pathlib.Path,
    *,
    duration_sec: float = 900.0,
    sample_interval_sec: float = 5.0,
    gpu_sampler: Callable[[], dict[str, Any]] = sample_nvidia_smi,
    clock: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run sustained workload for duration_sec while logging GPU thermal/VRAM telemetry."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    start = clock()
    deadline = start + duration_sec
    last_sample_t = start - sample_interval_sec

    temps: list[float] = []
    vram_used: list[float] = []
    vram_total: float | None = None
    powers: list[float] = []
    throttle_events = 0
    gpu_sample_count = 0
    gpu_errors = 0

    decode_series: list[float] = []
    requests_completed = 0
    requests_failed = 0
    iteration = 0

    fieldnames = [
        "timestamp_utc",
        "elapsed_sec",
        "temp_c",
        "vram_used_mib",
        "vram_total_mib",
        "power_w",
        "sm_clock_mhz",
        "throttled",
        "throttle_raw",
        "last_decode_tok_s",
        "gpu_error",
    ]

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()

        while True:
            now = clock()
            if iteration > 0 and now >= deadline:
                break

            res = workload_fn(iteration)
            iteration += 1
            if res.get("ok"):
                requests_completed += 1
                if isinstance(res.get("decode_tok_s"), (int, float)):
                    decode_series.append(float(res["decode_tok_s"]))
            else:
                requests_failed += 1

            now = clock()
            if now - last_sample_t >= sample_interval_sec or now >= deadline:
                sample = gpu_sampler()
                last_sample_t = now
                elapsed = round(max(0.0, now - start), 2)
                if sample.get("ok"):
                    gpu_sample_count += 1
                    if sample.get("temp_c") is not None:
                        temps.append(float(sample["temp_c"]))
                    if sample.get("vram_used_mib") is not None:
                        vram_used.append(float(sample["vram_used_mib"]))
                    if sample.get("vram_total_mib") is not None:
                        vram_total = float(sample["vram_total_mib"])
                    if sample.get("power_w") is not None:
                        powers.append(float(sample["power_w"]))
                    if sample.get("throttled"):
                        throttle_events += 1
                else:
                    gpu_errors += 1

                writer.writerow(
                    {
                        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                        "elapsed_sec": elapsed,
                        "temp_c": sample.get("temp_c", ""),
                        "vram_used_mib": sample.get("vram_used_mib", ""),
                        "vram_total_mib": sample.get("vram_total_mib", ""),
                        "power_w": sample.get("power_w", ""),
                        "sm_clock_mhz": sample.get("sm_clock_mhz", ""),
                        "throttled": sample.get("throttled", ""),
                        "throttle_raw": sample.get("throttle_raw", ""),
                        "last_decode_tok_s": res.get("decode_tok_s", ""),
                        "gpu_error": sample.get("error", ""),
                    }
                )

            if now >= deadline:
                break
            remaining = deadline - now
            if sample_interval_sec > 0 and remaining > 0:
                sleep_fn(min(0.05, remaining))

    actual_duration = round(max(0.0, clock() - start), 2)
    early_decode = None
    late_decode = None
    drift_pct = None
    if len(decode_series) >= 4:
        window = max(1, len(decode_series) // 5)
        early_decode = round(statistics.median(decode_series[:window]), 3)
        late_decode = round(statistics.median(decode_series[-window:]), 3)
        if early_decode > 0:
            drift_pct = round(((late_decode - early_decode) / early_decode) * 100.0, 2)

    return {
        "status": "completed",
        "csv_path": str(csv_path),
        "target_duration_sec": duration_sec,
        "actual_duration_sec": actual_duration,
        "gpu_samples": gpu_sample_count,
        "gpu_errors": gpu_errors,
        "temp_min_c": min(temps) if temps else None,
        "temp_max_c": max(temps) if temps else None,
        "temp_final_c": temps[-1] if temps else None,
        "vram_peak_mib": max(vram_used) if vram_used else None,
        "vram_total_mib": vram_total,
        "power_max_w": max(powers) if powers else None,
        "throttle_events": throttle_events,
        "requests_completed": requests_completed,
        "requests_failed": requests_failed,
        "early_decode_tok_s": early_decode,
        "late_decode_tok_s": late_decode,
        "throughput_drift_pct": drift_pct,
    }
