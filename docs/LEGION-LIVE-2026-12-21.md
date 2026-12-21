# Legion live verification — 21 December 2026

Three yet-to-implement pieces brought live on the Legion (WSL,
`~/code/pi-legion-setup`), supervised, free/local only. Dirty socat fixes
(`wsl/pi_local.py`, `tests/test_pi_local.py`, `events.jsonl`) untouched.

## 1. T3 status API :8791 — live + persistent

- systemd user unit `pi-status-api.service` (in `supervisor/systemd/`),
  `enable --now`, `Restart=always`, linger already on. Dashboard :8790
  and T3 unchanged.
- Verified: `GET /api/health` -> `{"ok": true, "schemaVersion": 1}`;
  `GET /api/status` -> factory payload (8 done, dailySpend $0);
  after `systemctl --user restart`, active again, health 200,
  listening on `127.0.0.1:8791` only.

## 2. CLI proxy :8317 — installed + live, loopback only

- CLIProxyAPI **v8.1.35** linux_amd64 from GitHub releases, SHA-256
  verified against the release `checksums.txt`
  (`9dfbfa57...dbaf`, OK), installed to
  `~/.local/opt/cli-proxy-api-8.1.35/` (reversible: disable the unit,
  delete that dir + `~/.config/pi-swarm/cli-proxy.*`).
- Config `~/.config/pi-swarm/cli-proxy.yaml` (chmod 600, generated local
  key, never committed): host `127.0.0.1`, port 8317, management panel
  disabled (`secret-key: ""`, `allow-remote: false`), **one lane only** —
  `basalt-local` -> `http://127.0.0.1:8080/v1` model `qwen4`.
  No OAuth logins performed; auth dir holds only `kv.db`. Subscription
  proxying stays blocked by the terms gate in `cli_proxy.py`/config —
  no Claude/Antigravity/Codex/Devin lane exists in the live config, and
  the paid Kimi lane is not configured in the proxy at all.
- `-check-config`: valid, host 127.0.0.1, management disabled, one
  openai-compatibility credential.
- systemd user unit `pi-cli-proxy.service`, enabled + active, restart
  verified. Unauthenticated `/v1/models` -> 401; authenticated ->
  `basalt-local`; chat completion through the proxy returned exactly
  `proxy-ok` (57 tokens, local Basalt, $0).
- `cli_proxy.py plan --role worker --probe`: `proxyUp: true`, chain
  `basalt-local -> basalt-direct -> opencode-free`, Kimi skipped
  (paid, needs explicit `--allow-paid`).

## 3. Eval v2 — Basalt baseline + Ollama A/B

See `eval/BASELINE-V2-2026-12-21.md`: Basalt 24/24 at 3 trials
(pass^3 8/8, 7.93s/success), Ollama qwen3.5:9b 8/8 at 1 trial
(15.6s/success), Basalt not evicted, Ollama unloaded after. $0 proven
(local lanes only).

Tests: `python3 -m unittest tests.test_cli_proxy tests.test_t3_status`
— 45 tests OK on the Legion.
