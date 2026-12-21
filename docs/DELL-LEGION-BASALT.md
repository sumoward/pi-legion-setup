# Dell Pi → Legion Basalt: authenticated transport

Queue item (d), 2026-12-21. Companion to `docs/MACHINE-LINKING.md`
(registry/routing) and `swarm-history/machines.py`
(`validate_inference_endpoint`); this doc is the concrete transport
that gets Dell Pi onto Legion Basalt **without exposing Basalt**.

## Hard rule

Basalt stays bound to `127.0.0.1:8080` on the Legion. Never rebind
it to `0.0.0.0`, a LAN address, or the tailnet address to "make it
work", and never weaken authentication to get a connection. If a
step seems to need that, stop — the transport below needs neither.

## Chosen transport: SSH local forward (key auth over the tailnet)

On the Dell:

```bash
ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=30 \
    -L 127.0.0.1:18080:127.0.0.1:8080 sumow@gaming-1
```

Then Pi on the Dell uses provider baseUrl `http://127.0.0.1:18080/v1`
(model `qwen4`). Why this one:

1. **Authentication is real**: SSH key (BatchMode, no password
   fallback) over the already-authenticated tailnet. No new token
   to mint, store, rotate, or leak.
2. **Zero new exposure**: Basalt does not move; the Dell end binds
   loopback only, so the Dell does not re-expose it to its LAN.
3. **Nothing to install** on either machine beyond the SSH key pair
   the Dell needs anyway for git/worktrees.

`swarm-history/basalt_bind.py` encodes the rules as a validator
(`validate_plan`) plus generators for the tunnel command and the Pi
provider snippet; `tests/test_basalt_bind.py` proves the refusals:
wildcard/LAN/public binds, tailnet bind without auth, Tailscale
Funnel, Serve without HTTPS+ACL, auth-proxy without bearer
`token_env`, tunnel with non-loopback ends or password auth, and
literal secrets inside a plan.

### Alternatives considered (acceptable, not chosen)

- **Tailscale Serve (HTTPS, MagicDNS) + ACL** restricting callers to
  the Dell. Tailnet membership alone is not per-service auth — every
  tailnet device (phone included) could otherwise call Basalt. Only
  with the ACL, and **never Funnel** (that is the public internet).
- **Bearer-token auth proxy** bound to the tailnet address only,
  token via env var. Works, but adds a secret lifecycle the SSH
  tunnel avoids.

## Proof, 2026-12-21 ~23:10 GMT (Legion side + tunnel mechanism)

Verified live from Muse over the tailnet (SSH, key auth):

- Legion `gaming-1` (WSL2, user `sumow`) reachable; Basalt process
  running: `basalt.exe serve --config basalt_config.json`, config
  `"server": { "host": "127.0.0.1", "port": 8080 }`.
- `GET http://127.0.0.1:8080/v1/models` on the Legion → 200,
  `qwen4` loaded, 131072 ctx.
- `GET http://<legion-tailnet-ip>:8080/v1/models` (Legion tailnet IP) →
  unreachable. **Basalt is not exposed on the tailnet.** Keep it so.
- Authenticated SSH local forward to Legion loopback Basalt (the
  exact mechanism the Dell will use), then through the tunnel:
  `/v1/models` → `qwen4` loaded; chat completion
  "Reply with exactly: OK" → `OK`, 61 total tokens,
  ~101.7 predicted tok/s. Tunnel closed afterwards.

## Still to prove on the Dell (blocked 2026-12-21 night)

The Dell (`omarchy-dell`, <dell-tailnet-ip>) was **offline** — Legion's
`tailscale status` showed `offline, last seen 20m ago` at ~23:12 GMT,
consistent with Brian running `omarchy update` (6 updates incl.
kernel) + reboot. SSH via the tailnet proxy failed to connect. No
sudo was assumed or attempted. Once the Dell is back:

1. Confirm Dell → Legion key auth works:
   `ssh -o BatchMode=yes sumow@gaming-1 hostname` → `gaming`.
   (If the Dell has no key on the Legion yet, add its public key —
   that is the one manual pairing step; do not enable password auth
   as a shortcut.)
2. Start the tunnel command above (systemd user unit or Herdr pane;
   `ExitOnForwardFailure` makes a dead tunnel loud, not silent).
3. `curl http://127.0.0.1:18080/v1/models` on the Dell → `qwen4`.
4. Point Dell Pi at the provider snippet from
   `python3 swarm-history/basalt_bind.py` and run one prompt;
   record model/provider/cost ($0 local) in the build ledger.
5. Negative check from a third tailnet device (or the Dell without
   the tunnel): `curl http://<legion-tailnet-ip>:8080/v1/models` must
   still fail. If it ever succeeds, Basalt has been rebound —
   revert before anything else.
