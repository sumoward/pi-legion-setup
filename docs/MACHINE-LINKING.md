# Machine linking + heterogeneous scheduling

Brian, 2026-12-20: link other machines and leverage them. First
proof pair: **Legion** (GPU inference) + **Dell Omarchy** (weak GPU,
still useful). The Dell takes CPU/control/cloud-agent/test/lint/
docs/git/browser/small-model work; the Legion keeps its GPU slots
for inference. Nobody's spare machine sits idle, and no machine is
asked to do what it is bad at.

## Implemented (`swarm-history/machines.py`)

- **Registry** (`~/pi-factory/machines.json`): capabilities
  (CPU/RAM/GPU/VRAM, models, agents, tools, inference slots),
  load heartbeat (CPU/RAM/GPU/VRAM used, active model calls,
  thermals, battery/solar/power), trust level.
- **Pairing:** register with a pairing code; only its SHA-256 hash
  is stored. **Revoke** excludes a machine immediately and blocks
  its heartbeat.
- **Routing:** `route_task` by task type — `gpu_inference` to a
  machine with VRAM + free slots; CPU-ish work preferentially to
  weak-GPU machines, freeing the GPU box; stale heartbeat
  (>5 min), thermal limit (≥92°C), saturated CPU, full inference
  slots, and revoked machines are excluded with reasons; ranked
  list is the failure/retry order.
- **Low-power awareness:** battery <30% deprioritises a machine
  unless it reports solar input.
- **Inference safeguards:** Dell Pi → Legion Basalt over Tailscale
  only with auth; endpoint validation refuses LAN/public binds —
  loopback unauthenticated, tailnet requires auth, anything else
  refused by default.
- **Visibility:** allowlisted `status_summary` for T3/dashboard/
  Omarchy (online, heartbeat age, capabilities, load).

```bash
PI_PAIRING_CODE='<code>' python3 swarm-history/machines.py register \
  --id dell --name "Dell Omarchy" \
  --capabilities-json '{"cpuCores":8,"ramGb":16,"vramGb":0,
    "models":["qwen3:1.7b"],"agents":["antigravity","devin","pi"]}'
python3 swarm-history/machines.py heartbeat dell \
  --load-json '{"cpuPercent":20,"tempC":65}'
python3 swarm-history/machines.py route test      # -> dell
python3 swarm-history/machines.py route gpu_inference  # -> legion
python3 swarm-history/machines.py status
python3 swarm-history/machines.py revoke dell
```

## Design rules

1. **Worktrees sync via git**, never shared folders: each machine
   clones/fetches, works on its branch/worktree, pushes; the merge
   queue (factory) is the integration point.
2. **Discovery:** Tailscale MagicDNS first, LAN/SSH as fallback;
   pairing is explicit (code shown on the new machine, entered on
   the control machine), never silent auto-join.
3. **Trust/permissions:** `paired` = route CPU tasks + read status;
   `trusted` = inference sharing + factory features; `revoked` =
   nothing. Paid lanes and merges stay behind their existing gates
   regardless of machine trust.
4. **Failure/retry:** heartbeat loss mid-task → task returns to the
   queue with the next machine in `retryOrder`; partial work is
   recovered from the pushed branch, not the dead machine.
5. **Heterogeneous by default:** capability/load-aware routing
   (CPU/RAM/GPU/VRAM/Basalt slots/thermals/battery) decides, not
   hardcoded machine names — Dell+Legion is the first proof, the
   same registry takes a refurb desktop or a Pi-class box later
   (control/tiny-model tier).

## Not yet

- Live Dell↔Legion proof (Dell offline/Tailscale pending Brian;
  Basalt tailnet auth bind not yet configured — do not expose
  `:8080` beyond loopback until auth is in place).
- Automatic heartbeat agent + dispatch transport wiring into
  queue/Herdr/T3; Omarchy panel rendering of machine status.
