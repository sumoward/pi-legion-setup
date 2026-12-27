# Pi Swarm supply-chain and security audit

This is a repository audit/checklist, not a claim about the live Legion.
See the [acceptance runbook](LEGION-HARDENING-RUNBOOK.md) for machine evidence.

| Component | Reference to verify |
|---|---|
| CI and JS | Workflow actions use full commit IDs; CI uses Node 22.24.0, Python 3.12.16, PyYAML 6.0.3 and Bun 1.5.0. Use `npm ci` at root (also supplies meeting-recorder's CI tooling) and `bun install --frozen-lockfile` for the voice plugin. |
| Pi and extensions | Pi 1.12.0 by default. Optional stock extensions use top-level pins `@erikenz/pi-model-fallback@0.1.1` and `@gotgenes/pi-permission-system@58.1.0`; setup refuses a differently pinned or unpinned install. The repository lockfile pins the test dependency tree, not the global runtime. Review upstream source, package integrity and transitives before enabling, and follow the [backed-up permission migration](wiki/Autostart-and-Rollback.md#permission-system-upgrade-and-rollback) and [behavior notes](../SAFETY-EXTENSIONS.md#permission-system-5810). |
| Basalt | 0.9.0 in the handover. Qwen4 model pack `Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt` SHA-256 `59da9b6fe58703615bb3c912536e3465d3b95000a357cabf30a267a2c9f8cfbf`. Verify the engine hash against the approved release/install record; no Basalt binary is distributed here. |
| Herdr | Handover Linux build 0.9.5, SHA-256 `14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d`. Keep tmux available independently. |
| Strata | [Manifest](../config/strata-trial.json) pins release, engine/model revision and artifact SHA-256s. Remains opt-in on `127.0.0.1:8081`, never the default. |
| Whisper | [Install record](WHISPER-DICTATION.md#2-how-it-was-set-up-windows-11--smart-app-control--wsl2) pins package versions, AutoHotkey and model revision/hash. Check the deployed environment and `model.bin`; this repository does not install the live Windows service. |
| Ollama, model aliases, OS/driver/WSL | No approved exact Legion installer or full Ollama model digests are available in the repository. Record and verify those against an approved release and existing baseline before changing them. Ubuntu packages follow the distro repositories, not a repo-wide OS snapshot. Do not claim a bit-reproducible machine deployment. |

In PowerShell with Ollama active (no request to a paid service), record
installed versions and **full** digests. A model alias alone is mutable.
Repeat on both sides of an upgrade and compare before running a benchmark.

```powershell
$pinLog = Join-Path $out 'artifact-versions.txt'  # $out from the acceptance runbook
@(
  (node --version)
  (npm --version)
  (py -3 --version)
  (pi --version)
  (ollama --version)
) | Set-Content $pinLog
(Get-FileHash -Algorithm SHA256 (Get-Command ollama).Source).Hash | Add-Content $pinLog
(Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 5).models |
  Where-Object { $_.name -in @('qwen3.5:9b','qwen3.8:27b') } |
  Select-Object name,digest | Export-Csv -NoTypeInformation (Join-Path $out 'ollama-model-digests.csv')
Get-FileHash -Algorithm SHA256 -LiteralPath @(
  "$env:USERPROFILE\basalt\bin\basalt.exe",
  "$env:USERPROFILE\basalt\models\Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt",
  (Read-Host 'Absolute path to the installed Whisper model.bin')
) | Select-Object Hash | Export-Csv -NoTypeInformation (Join-Path $out 'native-artifact-hashes.csv')
```

- **Network:** In scope are IPv4 loopback inference/dictation listeners
  `8080`, `11434`, `8765` and optional `8081` only. Use mirrored WSL networking;
  do not fall back to a LAN/NAT listener. The legacy authenticated Whisper
  proxy and SSH paths are separate remote-access features; do not enable them
  for this run. A stock pane, native Pi, and `/free` are not egress isolation.
- **Secrets:** Environment only. Never record values, launch environments,
  private keys, transcripts or host/network identifiers in the repo, artifacts
  or screenshots. CI scans tracked content for known token forms and mesh
  IPs; it does not scan history, backups, or arbitrary credential formats.
  Follow [SECURITY.md](../SECURITY.md) for private issue handling.
- **Downloads:** Prefer reviewed official releases with version and hash
  recorded before installing. Avoid remote scripts piped to a shell. CI
  validates lockfiles and exact direct versions but is not a third-party
  source audit. Use `npm audit` for the npm tree and review Bun lock changes
  and upstream advisories before upgrades. Do not execute unreviewed plugins.

## Settings for Brian (proposed only)

- On [branch rules](https://github.com/sumoward/pi-legion-setup/settings/rules)
  protect `main`, require the CI gate and independent review, and keep human merge.
- In [security settings](https://github.com/sumoward/pi-legion-setup/settings/security_analysis)
  review Dependabot alerts/updates and secret scanning/push protection where
  available. Review dependency upgrade PRs as migrations.
- In [Actions settings](https://github.com/sumoward/pi-legion-setup/settings/actions)
  keep default workflow tokens read-only; review the separate owner-gated
  dispatch workflow's write permissions and self-hosted runner scope.
- Leave published wiki and external posts unchanged. Review [general
  settings](https://github.com/sumoward/pi-legion-setup/settings) for wiki
  visibility only when ready to approve publication of `docs/wiki/`.
