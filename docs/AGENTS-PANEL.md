# Agents Panel Design (DHH Push Item 4)

## Overview
The Agents panel displays live status of all local agents and models running on the machine. It serves as a dashboard for swarm health monitoring without any external dependencies.

## Collector Contract

Each collector must be a standalone Python script that:
- Writes exactly one JSON file to `collectors/out/<name>.json`
- Uses only Python 3 standard library (no npm, no pip installs)
- Produces JSON with this exact shape:

```json
{
  "collector": "<name>",
  "model": "<primary model name or null>",
  "endpoint": "<URL or null>",
  "collected_at": "<ISO timestamp>",
  "data": { ... },
  "error": null | "message"
}
```

## First Collector: Ollama Local (http://localhost:11434)

The initial collector monitors the local Ollama service:
- Endpoint: `http://localhost:11434`
- API calls: `/api/ps` (running models), `/api/tags` (available models)
- Checks if `qwen3.5:9b` is loaded (boolean flag in output)
- Returns exit 0 on success, exit 2 if endpoint unreachable

## Later Collectors (NOT NOW - Cloud Requirement)

Cloud collectors would follow the same contract but:
1. Require explicit Brian approval before implementation
2. Need secure credential handling via env vars only (never written to disk)
3. Would be added one at a time, respecting simplicity rules

## Architecture

- No shared state between collectors
- Each writes independently to its JSON file
- Simple text-based status: `ls -1 collectors/out/*.json | xargs python -m json.tool`
- Usage panel: read local files only; no provider logins or requests

## Simplicity Rules Applied

- Delete over add: minimal code, no external dependencies
- Local first: Ollama local before any cloud services
- Evidence-based: real test run required (exit 0 verified)

## Status Table

| Collector | Endpoint          | Status   | Notes                  |
|-----------|-------------------|----------|------------------------|
| ollama    | localhost:11434   | DONE     | Local only, stdlib     |
| agents_panel | —             | DONE     | Five-agent usage, local inputs only |
| cloud-*   | TBD               | BLOCKED  | Awaiting Brian approval|

## Running the Panel Query

From worktree root:
```bash
python3 scripts/agents_panel.py
python3 scripts/agents_panel.py --format markdown
python3 scripts/agents_panel.py --format json --write-collector
```

`config/agents-panel.json` lists Devin, Gemini, Muse, Pi and Kimi and sets
warning (80%) and critical (95%) utilization thresholds. It has no credentials.
An optional local snapshot (`collectors/out/subscriptions.json`, or
`--snapshot /path/to/snapshot.json`) supplies usage without any API calls:

```json
{"agents":{"devin":{"usage":80,"limit":100,"reset_at":"2026-12-26T00:00:00Z","credits":20}}}
```

Use the same units for an agent's usage and limit, and a timestamp with a time
zone for resets. A snapshot record takes precedence over a collector record
for the same agent; fields from different sources aren't mixed. Collector
inputs use the contract above, with quotas in `data.agents` or directly in
`data` for a collector named after the agent. Ollama health alone does not
imply subscription usage. Missing usage or a missing/zero limit shows
`unknown`; unavailable fields are not guessed.

`--config` and `--collectors-dir` override the default paths.
`--write-collector` writes `agents_panel.json` in that collectors directory
with the six contract fields above and the panel rows in `data.agents`.
