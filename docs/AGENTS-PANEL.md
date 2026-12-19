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
- Panel view: iterate files and pretty-print each JSON into a single report

## Simplicity Rules Applied

- Delete over add: minimal code, no external dependencies
- Local first: Ollama local before any cloud services
- Evidence-based: real test run required (exit 0 verified)

## Status Table

| Collector | Endpoint          | Status   | Notes                  |
|-----------|-------------------|----------|------------------------|
| ollama    | localhost:11434   | DONE     | Local only, stdlib     |
| cloud-*   | TBD               | BLOCKED  | Awaiting Brian approval|

## Running the Panel Query

From worktree root:
```bash
ls -1 collectors/out/*.json | while read f; do python -m json.tool "$f"; done
```

This produces a human-readable panel view for swarm monitoring.
