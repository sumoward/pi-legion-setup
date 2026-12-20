# Prompt 8 — Basalt Benchmark Runbook (for Muse on Lenovo Legion)

**Target machine:** **Lenovo Legion** (Windows + WSL2, RTX 5070 Ti Laptop GPU 12,227 MiB VRAM, WSL user `sumow`, repo `~/code/pi-legion-setup`, Basalt `C:\Users\sumow\basalt\`). Do **not** run this on the Omarchy Dell.

**Privileges:** No Windows admin required for the benchmark itself. Admin is only needed if you must restart a Windows service for Whisper.

**Security & VRAM rules:**
- Loopback only (`127.0.0.1:8080` for Basalt, `127.0.0.1:11434` for Ollama). The harness refuses non-loopback URLs.
- **One large engine at a time on 12 GB VRAM.** Stop Whisper and unload Ollama models before starting Basalt; stop Basalt before running Ollama 9B or 27B; unload 9B before 27B.
- Before swapping engines, check Pi Swarm Monitor (`getSwarmControl`) so active panes are not disrupted mid-task.

## Evidence output location

All evidence files for a run go into a dated directory under `benchmarks/basalt/evidence/` (gitignored by default so raw logs are never committed unredacted):

```text
benchmarks/basalt/evidence/<YYYY-MM-DD>/
  basalt-drafter-on.json
  thermal-basalt-drafter-on.csv
  basalt-drafter-off.json
  thermal-basalt-drafter-off.csv
  ollama-9b.json
  thermal-ollama-9b.csv
  ollama-27b.json
  thermal-ollama-27b.csv
  verdict.json
  report.md
```

## Step 0 — Preflight (WSL on Lenovo Legion)

```bash
hostname; whoami
cd ~/code/pi-legion-setup
git log --oneline -1 && git status --porcelain
nvidia-smi --query-gpu=name,memory.used,memory.total,temperature.gpu --format=csv
export RUN_DIR="${RUN_DIR:-benchmarks/basalt/evidence/$(date +%F)}"
mkdir -p "$RUN_DIR"
```

## Step 1 — Basalt (drafter ON)

1. **Windows PowerShell (Lenovo Legion):** stop Whisper, unload Ollama, and start Basalt with drafter enabled on `127.0.0.1:8080`:

```powershell
# Stop Whisper watchdog/server if running and unload any Ollama model
Get-Process -Name "python","pythonw" -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "*whisper*" } | Stop-Process -Force
ollama stop qwen3.5:9b 2>$null
ollama stop qwen3.8:27b 2>$null

# Verify config and start Basalt with drafter ON (adjust --drafter flag if basalt_config.json sets it)
cd C:\Users\sumow\basalt
.\bin\basalt.exe config check
.\bin\basalt.exe serve .\models\Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt --host 127.0.0.1 --port 8080 --kv nvfp4 --max-context 131072 --drafter mtp --ple-io direct
```

2. **WSL (Lenovo Legion):** confirm `/health` is ready and run the `basalt-drafter-on` profile (10 prompts × 3 runs @ temp 0, 100 tool calls, 3 patch checks, 8/32/64/128K context sweep, 15-minute thermal soak):

```bash
cd ~/code/pi-legion-setup
curl -sf http://127.0.0.1:8080/health && echo
python3 -m benchmarks.basalt run \
  --profile basalt-drafter-on \
  --out-dir "$RUN_DIR" \
  --machine-label "Lenovo Legion"
```

## Step 2 — Basalt (drafter OFF)

1. **Windows PowerShell (Lenovo Legion):** stop the drafter-on Basalt process (`Ctrl+C` or `Stop-Process -Name basalt`) and restart Basalt **without** `--drafter`:

```powershell
Stop-Process -Name basalt -Force -ErrorAction SilentlyContinue
cd C:\Users\sumow\basalt
.\bin\basalt.exe serve .\models\Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt --host 127.0.0.1 --port 8080 --kv nvfp4 --max-context 131072 --ple-io direct
```

2. **WSL (Lenovo Legion):** confirm `/health` and run `basalt-drafter-off`:

```bash
cd ~/code/pi-legion-setup
curl -sf http://127.0.0.1:8080/health && echo
python3 -m benchmarks.basalt run \
  --profile basalt-drafter-off \
  --out-dir "$RUN_DIR" \
  --machine-label "Lenovo Legion"
```

## Step 3 — Ollama 9B (`qwen3.5:9b`)

1. **Windows PowerShell (Lenovo Legion):** stop Basalt so VRAM is free, verify Ollama is reachable:

```powershell
Stop-Process -Name basalt -Force -ErrorAction SilentlyContinue
nvidia-smi --query-gpu=memory.used,memory.total --format=csv
```

2. **WSL (Lenovo Legion):** run `ollama-9b`:

```bash
cd ~/code/pi-legion-setup
curl -sf http://127.0.0.1:11434/api/tags >/dev/null && echo "ollama:ok"
python3 -m benchmarks.basalt run \
  --profile ollama-9b \
  --out-dir "$RUN_DIR" \
  --machine-label "Lenovo Legion"
```

## Step 4 — Ollama 27B (`qwen3.8:27b`)

1. **Windows PowerShell (Lenovo Legion):** unload `qwen3.5:9b` before loading `qwen3.8:27b`:

```powershell
ollama stop qwen3.5:9b
nvidia-smi --query-gpu=memory.used,memory.total --format=csv
```

2. **WSL (Lenovo Legion):** run `ollama-27b`:

```bash
cd ~/code/pi-legion-setup
python3 -m benchmarks.basalt run \
  --profile ollama-27b \
  --out-dir "$RUN_DIR" \
  --machine-label "Lenovo Legion"
```

3. **Windows PowerShell (Lenovo Legion):** unload `qwen3.8:27b` after the run finishes:

```powershell
ollama stop qwen3.8:27b
```

## Step 5 — Generate combined results table & Prompt 8 gate verdict (WSL)

```bash
cd ~/code/pi-legion-setup
python3 -m benchmarks.basalt report \
  --evidence-dir "$RUN_DIR" \
  --machine-label "Lenovo Legion" \
  --mode-label live
```

Exit codes: `0` = `ADOPT`, `1` = `REJECT`, `2` = `INCOMPLETE`.

Gate thresholds enforced by `report`:
- Effective speed `>= 2.0x` vs each Ollama baseline present (`ollama-9b`, `ollama-27b`)
- Tool-call success `>= 95%` out of 100 trials
- `0` silent argument corruptions (schema-valid calls whose argument values drifted)
- `0` patch regressions vs baseline(s)

## Step 6 — Restore steady state or rollback

- **Keep Basalt as default** (per Brian's 2026-12-20 decision, Whisper off): start Basalt on `127.0.0.1:8080` with the proven `basalt_config.json`, verify `curl -sf http://127.0.0.1:8080/health`.
- **Rollback to Ollama 9B + Whisper:** stop Basalt, reload `qwen3.5:9b`, restart Whisper watchdog/server, and verify both `http://127.0.0.1:11434/api/tags` and `http://127.0.0.1:8765/health` return HTTP 200 with VRAM under 10 GiB.
