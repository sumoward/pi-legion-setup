# Pi Swarm operator tooling: Legion verification for Muse

The repository tests use mocks. Windows PowerShell 5.1, WSL interop,
listener/timer/GPU readings, and the Monitor UI below still need Legion
verification. Run the checks as the normal Windows and WSL user. Compare the
deployed and checkout SHAs first; don't change profiles, ports, capacity,
context, slots, or VRAM floors to make a check pass.

## Windows PowerShell (from the Windows checkout)

```powershell
git rev-parse HEAD
.\scripts\swarm-cli.ps1 --check
.\scripts\swarm-cli.ps1 wall --json
.\scripts\swarm-cli.ps1 wall status
.\scripts\swarm-cli.ps1 herdr launch --not-a-herdr-option
$expectedFailure = $LASTEXITCODE  # Expected 2 from the WSL Herdr launcher
if ($expectedFailure -ne 2) { throw "Expected WSL exit 2, got $expectedFailure" }
.\scripts\swarm-cli.ps1 doctor run --json
$doctorResult = $LASTEXITCODE
"Doctor exit: $doctorResult"
```

The doctor is read-only apart from one UTC-timestamped redacted file at
`logs/swarm-doctor-*.log` in the checkout. Nonzero means a failed or unverified
check; keep the report instead of changing the setup. Confirm it covers
Windows and WSL listeners, the WSL user timer, NVIDIA VRAM, and configured
versus effective WSL memory/swap. Report missing interop or denied probes.

## WSL (from the WSL checkout)

```bash
cd ~/code/pi-legion-setup
git rev-parse HEAD
export PATH="$PWD/bin:$PATH"
swarm --check
swarm --json
swarm wall status --check
swarm backend status
swarm backend health
swarm doctor run --json
systemctl --user is-active pi-supervisor.timer
swarm hotkeys
swarm herdr status
```

Expected topology: Basalt on loopback by itself, or Ollama and Whisper on
loopback with Basalt stopped, matching the approved active setup. Doctor
identifies the profile by listeners, not model residency; supply
`swarm doctor --profile-evidence /path/to/last-switch.jsonl` to compare with a
verified backend switch record. Report present or absent user timer state as
observed and compare with the latest scheduled Windows autostart log's
`SUPERVISOR_TIMER` line; do not enable/start the timer just for this test.
Check wall/ops navigation on the deployed tmux config; if Herdr is installed,
open the configured view-wall and inspect the actual bindings with its help key.

## A7 — one upload for identical audio

Only run this if the approved active profile already has local Whisper ready
at `127.0.0.1:8765`. Use a consented, non-sensitive short speech clip; do not
switch engines for this test. From the WSL checkout with npm dependencies
already installed:

```bash
read -r -p 'Absolute path to consented short WAV: ' audio
scratch="$(mktemp -d)"
mkdir "$scratch/input"
cp -- "$audio" "$scratch/input/a.wav" &&
cp -- "$audio" "$scratch/input/b.wav" &&
MEETING_TRANSCRIPTION_CONSENT=yes SWARM_AUDIO_CHECK="$scratch" node --import tsx --input-type=module - <<'JS'
import { BatchProcessor } from "./meeting-recorder/src/batch-processor.ts";
import { WhisperProcessor, WHISPER_URL } from "./meeting-recorder/src/whisper-processor.ts";
const scratch = process.env.SWARM_AUDIO_CHECK;
let uploads = 0;
const whisper = new WhisperProcessor({ url: WHISPER_URL, fetchFn: (url, init) => {
  uploads++;
  return fetch(url, { ...init, redirect: "error" });
} });
const result = await new BatchProcessor({
  whisper, watchDirectories: [scratch + "/input"], outputDirectory: scratch + "/output",
}).processWatchDirectories();
console.log(JSON.stringify({
  uploads, processed: result.processedFiles, duplicates: result.skippedDuplicates,
}));
if (uploads !== 1 || result.processedFiles !== 1 || result.skippedDuplicates !== 1)
  process.exitCode = 1;
JS
rm -r -- "$scratch"
```

Keep only the count line (expected `{"uploads":1,"processed":1,"duplicates":1}`).
If Whisper is inactive, record **not run**; do not hand off audio or text.

## A8 — Monitor auto-refresh and receipts

1. Open the deployed Pi Swarm Voice Monitor bound to a dedicated test
   `pi:wall`. Use **Refresh Wall** and confirm a pane preview has a capture time.
   When the next auto-refresh fires, verify status updates without requesting
   new scrollback: the pane preview keeps its previous capture time and the
   activity badge says **NOT CAPTURED**. **Refresh Wall** captures output again.
2. Dispatch the harmless command `printf '%s\n' 'SWARM_RECEIPT_TEST'` to
   **shell** with model **keep**. Verify the marker appears in fresh output and
   the new receipt identifies that pane. After another refresh, send a new
   unique marker and verify a distinct receipt, not the cached output. A
   sent-but-unconfirmed receipt is not a pass; note it without retrying a
   real job. Do not target agent panes or change models.

## Handoff

Put the redacted `logs/swarm-doctor-*.log` from Windows and WSL, both SHAs,
the exit-code/timer results, the A7 count line, and cropped screenshots of the
A8 preview and receipt in Muse's existing Legion evidence Drive handoff. Mark
each check **passed**, **failed**, or **not run**, and link the evidence in
the handoff. Review screenshots/logs for secrets, private paths, addresses and
unrelated pane contents before sharing; never upload raw audio, prompts, or
unredacted logs.
