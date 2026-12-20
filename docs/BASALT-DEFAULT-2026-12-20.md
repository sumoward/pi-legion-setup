# Basalt default — 2026-12-20

Brian's decision (2026-12-20 08:41 Europe/Dublin): make Basalt the Pi Swarm
default and accept Whisper being off while it serves (VRAM cannot hold both).

## Verified state that morning
- Basalt serving Qwen4-35B-A3B STQ on 127.0.0.1:8080 only, trial config
  (128K context, nvfp4, 4 slots), health loaded=true, VRAM ~11.1-11.6/12.2 GiB.
- Gate PASS: 175.95 tok/s vs Ollama qwen3.5:9b 66.68 tok/s (2.64x), tool
  calls 20/20 valid, patch correct, no regression.
- Pi default provider/model: basalt / qwen4 (131072 context, $0).
  Fallback chains: builder = basalt/qwen4 -> moonshot/kimi-k3.1-pro ->
  ollama/qwen3.5:9b; free = basalt/qwen4 -> ollama/qwen3.5:9b.
  Sanitised examples: config/models.basalt.example.json,
  config/settings.basalt.example.json (no keys — add your own locally).
- Whisper watchdog + server stopped; :8765 unreachable. Ollama model
  unloaded, Ollama kept installed as rollback.
- Herdr 0.9.5 is the default multiplexer (workspace pi-swarm: lead,
  worker1, worker2, shell); tmux `pi` intact as fallback.
- Verified: direct chat + tool call valid; Herdr lead pane ran a bash tool
  on Basalt and replied correctly.
- Windows Smart App Control is OFF on the Legion (Brian, 2026-12-19,
  one-way without reinstall) — leave it off; it blocked basalt.exe.

## Rollback
Stop Basalt, reload Ollama qwen3.5:9b, restart Whisper, point Pi default
back to ollama/qwen3.5:9b. Config backups on the Legion carry the suffix
.bak-20261220-basalt. Exact commands were given to Brian in
basalt-default-legion-commands.txt (Muse workspace).

## Authorisation limits
Prompt 8 and prompts 10-12 are NOT authorised. Prompt 13 (Mistral) is
plan-only. No merge/push/spend without Brian's separate approval.
