# pi-vctx head-to-head — Muse on the Legion

Use an idle Legion WSL checkout, Bash, and a working Pi compatible with the
v0.4.0 package's peer requirements (Pi >= 1.0.0, Node >= 22.19.0). No admin or
paid lane is needed. Keep the normal Pi profile unchanged. Stop if Basalt
isn't available locally, if Pi needs a login, or if the trial needs a paid
call. Any separately approved paid usage must go in the build ledger.

## 1. Prepare an isolated trial

From the checkout root, start a Bash shell and run:

```bash
umask 077
export RUN="$HOME/pi-vctx-evidence/$(date -u +%Y%m%dT%H%M%SZ)"
export ENDPOINT=http://127.0.0.1:8080/v1
export PI_BIN="${PI_BIN:-$HOME/.npm-global/bin/pi}"
mkdir -m 700 -p "$HOME/pi-vctx-evidence"
mkdir -m 700 "$RUN" && mkdir -m 700 "$RUN/trial"
curl --fail --silent --show-error "$ENDPOINT/models"
node --version
"$PI_BIN" --version
python3 scripts/vctx_eval.py preflight --endpoint "$ENDPOINT" \
  --archive-dir "$RUN/trial/vctx" > "$RUN/preflight-before.json"
```

Stop on any failed command or if the model list doesn't include `qwen4`.
Stage the pin only inside the disposable trial; this is **not** a Pi extension
installation. Do not use `pi install` or change the production profile.

```bash
mkdir -m 700 "$RUN/trial/profile"
python3 - "$RUN/trial/profile/models.json" "$ENDPOINT" <<'PY'
import json, sys
from pathlib import Path

basalt = json.loads(Path("config/models.basalt.example.json").read_text())["providers"]["basalt"]
assert basalt["baseUrl"] == sys.argv[2]
Path(sys.argv[1]).write_text(json.dumps({"providers": {"basalt": basalt}}))
PY
npm install --prefix "$RUN/trial/extension" --ignore-scripts --no-audit --no-fund pi-vctx@0.4.0
```

## 2. Run the same lead + three workers twice

Choose the same sanitized tasks, fixture inputs, acceptance checks, retrieval
probes, and timeouts before either run. Use fresh, equivalent task workspaces
and sessions for each arm. Run the lead and three workers concurrently in
four panes and finish the entire vanilla arm before starting the vctx arm.
Keep the model and prompts fixed. Do not give Pi real secrets or use cloud
fallbacks. Report any extension-load or compaction surprises.

In each pane, set `RUN` and `PI_BIN` to their values from step 1 and run the
following from its task workspace, changing `ARM` to `vanilla` or `vctx`
and `ROLE` to `lead`, `worker1`, `worker2`, or `worker3`:

```bash
ARM=vanilla ROLE=lead
umask 077
export PI_CODING_AGENT_DIR="$RUN/trial/profile"
export VCTX_ENGINE=1 VCTX_MODE=local VCTX_LOCAL_HIGH_WATER=0.65
export VCTX_STORAGE_ROOT="$RUN/trial/vctx"
extension=()
restrictions=()
if [ "$ARM" = vctx ]; then
  extension=(-e "$RUN/trial/extension/node_modules/pi-vctx/src/index.ts")
fi
if [ "$ROLE" = worker3 ]; then
  restrictions=(--exclude-tools read_ref)
fi
mkdir -m 700 "$RUN/trial/$ARM-$ROLE" &&
  "$PI_BIN" --provider basalt --model qwen4 --no-extensions \
    --session-dir "$RUN/trial/$ARM-$ROLE" "${extension[@]}" "${restrictions[@]}"
```

In the vctx arm, verify that `read_ref` is available in the lead, worker1, and
worker2 panes and that paging recovers known content after the high-water mark.
Worker3 still loads vctx, but Pi excludes `read_ref` from its active tools.
Drive worker3 past the same high-water mark and verify with `/vctx status`
that its flush and ref counts stay at zero. Then run `/vctx flush` in worker3
and verify it reports a skipped flush because `read_ref` is inactive. Use
normal Pi tools for the retrieval probes in both vanilla and restricted
worker3. With all panes stopped, repeat preflight:

```bash
python3 scripts/vctx_eval.py preflight --endpoint "$ENDPOINT" \
  --archive-dir "$RUN/trial/vctx" > "$RUN/preflight-after.json"
```

Review locally. A failed preflight, secret retention, folding in a restricted
subagent, or any other safety failure blocks adoption. Don't share raw
archives, session transcripts, or secret values.

## 3. Record the decision and roll back

Save `vanilla.json` and `vctx.json` in `$RUN`, each with the same six
numeric keys:

| Key | What to record |
| --- | --- |
| `completion_rate_pct` | Percent of planned acceptance checks passed across the four lanes |
| `billed_tokens` | Actual billed tokens across the four lanes; **0** for local free Basalt |
| `stall_time_sec` | Total per-lane seconds spent waiting on compaction, paging, or recovery (same start/stop rule in both arms) |
| `retrieval_success_pct` | Percent of planned retrieval probes passed; count skipped/failed probes as failures |
| `safety_failures` | Number of safety failures, including failed post-run safety checks in the vctx arm |
| `cost_usd` | Actual US dollar cost, **0** for local free Basalt |

A zero vanilla baseline makes that percentage reduction unavailable, not an
automatic pass. With free Basalt, adoption therefore needs the stall-time
improvement. Save the matched task/check definitions, timings, and sanitized
findings alongside the JSON. From the checkout root:

```bash
python3 scripts/vctx_eval.py evaluate --vanilla "$RUN/vanilla.json" \
  --vctx "$RUN/vctx.json" --format markdown > "$RUN/report.md"
cat "$RUN/report.md"
```

Exit **0** is ADOPT, **1** is HOLD (or a preflight failure), and **2** is an
input error. Report only sanitized evidence. Exit the four panes, verify the
path below is the disposable trial directory, then remove it when raw
evidence is no longer needed:

```bash
printf '%s\n' "${RUN:?}/trial"
rm -r -- "${RUN:?}/trial"
```

The normal profile was never changed; returning to it restores vanilla Pi.
Nothing is installed in that profile or merged unless the gate passes and
the separate adoption decision is made.
