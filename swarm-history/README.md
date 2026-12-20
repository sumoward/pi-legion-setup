# Pi Swarm History

Logging/monitoring dashboard for the Legion Pi Swarm: historical, human-readable,
step-through view of what each agent/window did, backed by the actual logs.

## Run (Legion WSL)
```bash
python3 swarm-history/server.py            # http://127.0.0.1:8790
python3 swarm-history/history.py --json    # raw JSON export
```

## Data sources (read-only)
- Pi sessions: `~/.pi/agent/sessions/*/*.jsonl` (prompts, thinking, tool calls/results, model changes)
- Dispatch queue/handoffs: `~/pi-queue/{queued,claimed,done,failed,cancelled}/*.json`

## Features
Session list by agent (lead/worker1/worker2), timeline with Prev/Next + slider
step-through, filter by kind, full-text search, expandable raw log per event,
queue panel, 15s auto-refresh. FT styling, no external assets, stdlib only.

## Privacy
Localhost by default. Secret-looking `key=value` strings are redacted in summaries
and raw detail. Thinking blocks are shown labelled as thinking — this is a
local operator tool, do not expose it publicly without auth.

## Limitations
Agent/window is inferred from session cwd; older sessions may show `unknown`.
Token totals only where Pi recorded usage.
