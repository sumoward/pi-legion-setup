# Pi Swarm History

Logging/monitoring dashboard for the Legion Pi Swarm: historical, human-readable,
step-through view of what each agent/window did, backed by the actual logs.

## Run (Legion WSL)
```bash
python3 swarm-history/server.py            # http://127.0.0.1:8790
python3 swarm-history/history.py --json    # raw JSON export
```

The same server serves the standalone [voice page](http://127.0.0.1:8790/voice)
and the [trace annotation page](http://127.0.0.1:8790/annotation).
See the [voice runbook](../docs/VOICE-PAGE.md) for local Whisper and dispatch.
Watch queue jobs at [`/live`](http://127.0.0.1:8790/live); see the
[live terminal runbook](../docs/LIVE-TERMINAL-PAGE.md) for tailnet setup.

## Data sources (read-only)
- Pi sessions: `~/.pi/agent/sessions/*/*.jsonl` (prompts, thinking, tool calls/results, model changes)
- Headless local runs: `~/pi-logs/*.log` — the isolated Basalt/Ollama runner
  uses `--no-session`, so stage/supervisor logs are its timeline; each log is
  a selectable session, agent inferred from the stage/role in the filename.
- Role-tagged turns: `~/pi-logs/cost-ledger.jsonl`, grouped by task + role,
  covering interactive local panes that append turns there.
- Dispatch queue/handoffs: `~/pi-queue/{queued,claimed,done,failed,cancelled,rejected}/*.json`
  (non-object/rejected entries are shown, not fatal)

Isolation is preserved: nothing mounts the host Pi agent directory into the
sandbox; the dashboard only reads logs the runners already persist.

## Features
Session list by agent (lead, worker1, worker2, worker3, shell), timeline with Prev/Next + slider
step-through, filter by kind, full-text search, expandable raw log per event,
queue panel, 15s auto-refresh that preserves the selected session, filter and
event position (and does nothing when data is unchanged). FT styling, no
external assets, stdlib only. All log/queue text is HTML-escaped before render.

## Privacy
Localhost by default. Requests whose `Host` is not loopback, the `--host`
address, a Tailscale Serve MagicDNS FQDN (`<node>.<tailnet>.ts.net` on
loopback), or an explicit `--allow-host` / `SWARM_ALLOWED_HOSTS` entry are
refused (403). A wildcard bind (`--host 0.0.0.0`) accepts any
`Host`, so it has no DNS-rebinding protection. Secret-looking values are redacted in summaries and raw
detail, including JSON credential fields (`"api_key": "..."`, tokens,
passwords, Authorization/Bearer). Thinking blocks are shown labelled as
thinking — this is a local operator tool, do not expose it publicly without auth.

## Limitations
Agent/window is inferred from session cwd or log filename; older sessions may
show `unknown`. Headless log events carry the log file's mtime, not per-line
timestamps. Token totals only where Pi recorded usage.
