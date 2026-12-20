# Pi Swarm task timing and replay — Muse (Windows + WSL)

CI verifies parsers, unknown-versus-zero handling, report math, and the workflow
and contention fixtures on an ephemeral loopback mock. These checks do not verify
the Legion, physical cache reuse, the Windows/WSL listener boundary, live
contention, or GPU performance. Do not change the deployed profile, capacity,
context, slots, VRAM floors, or fail-closed launcher for this capture.

## Windows PowerShell

On the approved Basalt profile, record the deployed SHA from its checkout and
verify the listener and health without restarting any service:

```powershell
git rev-parse HEAD
Get-NetTCPConnection -State Listen -LocalPort 8080 | Select-Object LocalAddress, LocalPort
curl.exe --noproxy '*' --fail --silent --show-error http://127.0.0.1:8080/health
wsl.exe -d Ubuntu
```

Stop if Basalt is not loopback-only or the expected model is not healthy. Check
Ollama and Whisper, if enabled, against the existing
[Legion hardening runbook](LEGION-HARDENING-RUNBOOK.md); do not start them for this capture.

## Ubuntu WSL

From the dedicated native WSL checkout, verify its SHA separately. Check GPU
visibility without replacing the existing PATH, then collect redacted evidence:

```bash
git rev-parse HEAD
export PATH="/usr/lib/wsl/lib:$PATH"
python3 scripts/task_timing.py preflight
umask 077
mkdir -p logs
python3 scripts/task_timing.py basalt-metrics --base-url http://127.0.0.1:8080 \
  > logs/basalt-metrics.json
set -o pipefail
python3 wsl/pi_local.py basalt --smoke |
  python3 scripts/task_timing.py attempt --task-id legion-smoke --role builder \
    --provider basalt --model qwen4 --basalt-metrics-file logs/basalt-metrics.json \
    > logs/pi-attempt.jsonl
python3 scripts/task_timing.py report --events logs/pi-attempt.jsonl --format markdown \
  > logs/pi-timing-report.md
python3 -m benchmarks.basalt.operational_replay --self-test --profile basalt-default \
  --source-sha "$(git rev-parse HEAD)" --out logs/operational-replay.json
```

The fail-closed `--smoke` runs Pi in `--mode json`. Do not save its raw output.
Check the smoke's exit status and tool verification; the capture deliberately
leaves outcome unknown unless the caller provides a verified `--outcome`.
Use `--attempt`, `--retries`, `--queue-wait-ms` and `--readiness-ms` for each
attempt when the owning dispatcher has those observations. Missing timestamps
stay unknown. Do not derive timing from receipt of the smoke's buffered stdout.
Confirm whether the installed Pi build emits lifecycle timestamps and whether
Basalt exposes queue, cached prompt, and draft series. The scrape is process-wide,
not per-request or a substitute for verified attempt-level cache/queue measurements.
Cost totals use known observations only; check known-cost coverage before comparing
tasks. Capture only explicit actual cost, not Pi's rate-derived `cost.total` or
the uncached Kimi counterfactual.

Hand off the redacted JSON/Markdown from `logs/` to Muse's Legion evidence handoff
with the source/deployed SHAs, verification status, and any missing observations.
Do not commit logs or share prompt/tool text, headers, secrets, or private network
addresses. Replay uses a mock endpoint and synthetic clock even when run on the
Legion; it is **never a performance result or formal gate pass**.
