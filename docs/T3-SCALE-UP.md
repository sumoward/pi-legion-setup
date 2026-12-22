# T3 scale-up + Dell proof: live state 2026-12-22 ~00:05 GMT

Queue items 1-2 after merge-all (main 3715d408). Companion:
`docs/T3-LANES.md` (lane/approval policy), `docs/DELL-LEGION-BASALT.md`,
`docs/OMARCHY-DELL-VERIFY.md`. No pairing code was minted in this run:
a QR lives 5 minutes and Brian was not present to scan it, so minting
one would only leave a stale credential image on disk.

## Dell-side proof: BLOCKED, Dell still offline

- SSH `sumom@omarchy-dell` over the tailnet proxy: CONNECT failed.
- Legion `tailscale status`: `omarchy-dell` offline, last seen ~1h
  before 00:05 GMT — consistent with the pending `omarchy update`
  (6 updates incl. kernel) + reboot not having completed/returned.
- Therefore UNVERIFIED: updates/kernel after reboot, T3 service on
  Dell after reboot, Dell Pi -> Legion Basalt SSH tunnel, Omarchy
  surface on-device checks. Checklists in the two docs above stand.
- Next step is Brian's: power/wake the Dell, finish
  `omarchy update` + reboot if still pending, then say "Dell back".
  No sudo is assumed for any verification step.

## Legion T3: verified live

- `t3 v0.1.17`; `t3code.service` enabled + active since
  2026-12-20 21:42 GMT, loopback-only ephemeral port (service
  managed). `t3 status`: service installed, T3 Connect off, local
  network off. No Tailscale Serve config yet on the Legion.
- Environment name: `Legion Pi Swarm`. Project `Pi Swarm (Legion)`
  -> `~/code/pi-legion-setup` exists.
- **Defaults not set**: project `default_thread_env_mode` and
  `default_model_selection` are both null, i.e. shipped defaults
  apply — including Full access for new threads. No threads and no
  paired auth sessions exist yet on this environment, so nothing has
  run unprompted; but set the defaults before first dispatch.
- No linked environments (`t3 environment list`: none).
- Basalt healthy meanwhile: `127.0.0.1:8080/v1/models` -> `qwen4`
  loaded, 131072 ctx. Loopback only, as required.
- Legion checkout is still on pre-merge main with the dirty socat
  diff (now also merged via PR #37); pull/verify identity before
  discarding anything. Not touched in this run.

## Brian-present steps (in order, ~10 minutes)

1. **Pair phone to Legion** (phone in hand; QR expires in 5 min):
   in Legion WSL: `t3 pair --tailscale --label "Brian phone"`,
   scan with the T3 Code app. This also creates the Tailscale
   Serve HTTPS mapping (tailnet-only; never Funnel).
2. **Per-project defaults** (T3 UI, project `Pi Swarm (Legion)`):
   permission mode **Supervised**, new worktree per thread,
   provider Pi / model `qwen4` (Basalt). There is no CLI for these
   defaults in v0.1.17 (`t3 project` is add/remove/rename only), so
   this is a UI step; repeat on the Dell project (provider
   Antigravity/OpenCode until Dell->Basalt lands) once it is back.
   Lane titles per `docs/T3-LANES.md`: `[FREE·local] worker · basalt/qwen4 · <task>`.
3. **Link Legion <-> Dell** (Dell back first, both on v0.1.17):
   on Dell mint a pairing code (`t3 pair --tailscale`), then on
   Legion: `t3 environment link https://<dell-magicdns-name> --pairing-code <code> --access approval-required`.
   Repeat in the other direction. Access is capped at
   approval-required, never full-access; links expire after 30 days
   idle. Brian approves the access level — that approval is the
   gate, do not widen it to make a proof pass.
4. **Delegated-thread proof** (after linking): from a Legion lead
   thread, delegate one read-only docs/test task to the Dell in its
   own worktree; confirm it appears on the Dell, asks for approval
   in Supervised mode, and reports back. Then one Dell -> Legion
   Basalt prompt through the SSH tunnel in
   `docs/DELL-LEGION-BASALT.md`, ledger-recorded $0 local.
5. **Monthly**: open T3 on the phone and check both environments
   (30-day idle session/link expiry; Dell phone session ~20 Jan 2027).

## Not done / not claimed

- No QR minted, no defaults changed, no environments linked, no
  delegated thread run — each needs Brian present or the Dell back.
- Dell proof remains blocked on the Dell returning; retry once per
  run, do not chase.
