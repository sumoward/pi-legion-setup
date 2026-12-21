# T3 status API (read-only)

Queue item 2, first slice: one versioned JSON payload T3, the dashboard,
and a phone can poll to see what the Pi Swarm is doing, without reading
queue files or logs directly. T3 stays the interface; Pi Swarm stays the
engine underneath.

## Run

```bash
python3 swarm-history/status.py --json     # one-shot payload
python3 swarm-history/status.py --serve    # http://127.0.0.1:8791/api/status
curl -s http://127.0.0.1:8791/api/status
curl -s http://127.0.0.1:8791/api/health
```

Defaults read `~/pi-queue` (dispatch queue + `control.json`) and
`~/code/.swarm/*.json` (structured job state); override with `--queue`
and `--swarm-dir`. The history dashboard keeps its own port (8790);
this API is 8791 so both can run side by side, and the dashboard can
import `build_status()` later instead of running a second process.

## Payload (`schemaVersion: 1`)

| Field | Meaning |
|---|---|
| `state` | Headline: `blocked` (actionable only) > `running` > `pr_ready` > `queued` > `unknown` (missing/corrupt state) > `idle` |
| `control` | Supervisor admission mode (`running`/`paused`/`draining`) + reason |
| `summary` | Counts: queued, claimed, done, failed, blocked, prReady, jobs, runningJobs |
| `currentTask` / `currentTasks` | Most recently active / all claimed queue jobs and running structured jobs, newest first |
| `nextQueued` | Oldest non-held waiting queue job by enqueue time, else `null` |
| `queue` | Per-state allowlisted items (id, title, reason, model, lane, handoff; a claimed item's handoff is the live claim's build handoff) |
| `jobs` | Structured jobs with per-role model + cost lane (`free`/`paid`/`unknown`), current-revision handoffs, candidate SHA, and `candidateState` when a would-be PR-ready candidate has drifted (`drift`), cannot be verified against Git (`unavailable`), or carries a malformed path (`malformed`) |
| `handoffs` | Flattened stage handoffs (including live claimed builds), newest first |
| `blocked` | Actionable: blocked jobs, held queue items (including `result.status: held`, e.g. conflicting payloads), candidate drift (`candidate_drift` — live base/worktree no longer matches the frozen candidate; re-review required), paused/unknown supervisor. Historical failed/rejected items are listed with `actionable: false` and do not mask current activity |
| `prReady` | Only jobs passing the frozen-candidate gate (below) |
| `pullRequests` | Queue items carrying a GitHub PR URL — a link alone is not gate evidence and may be closed/merged |
| `warnings` | Malformed/unreadable state files (shown, never fatal) |

Lists are capped at 50 entries (`truncated` flags say when), applied
after filtering/sorting the full valid set; counts in `summary` are
uncapped, so older files never hide current work. A malformed job file
(e.g. a NUL in a worktree path) yields a per-file warning and a
non-ready job, never a failed payload; unverifiable candidate Git
state is a warning (`unknown` headline), distinct from drift
(actionable `blocked`). The job file is never rewritten.

## PR-ready means the gate, not "done"

A structured job is `prReady` only when **all** of these hold, mirroring
`wsl/pi_handoff.py`: status `done`, a frozen candidate that has not been
invalidated, and separate passing review (worker2) and test (shell)
receipts for the current revision naming that exact candidate SHA.
A queue `done` receipt is a build handoff, not PR-ready evidence; it is
listed under `handoffs`. Queue items carrying a `prUrl` appear under
`pullRequests`, never `prReady`.

## Safety

- Read-only: `GET`/`HEAD` only; every other verb is `405` with an
  `Allow` header. No state is written, claimed, approved, or merged
  through this API. The `Host` header must match the bound
  loopback/Tailscale identity (DNS-rebinding guard).
- Allowlisted fields only. Queue prompts, raw queue/job payloads, log
  paths, and worktree paths are never emitted. Titles (job purpose is
  the job title), reasons, and handoff summaries are truncated and
  secret-redacted, including Basic/Bearer auth, bare provider tokens,
  and URL credentials.
- Bounded HTTP workers (16) with a 10-second socket read/write
  deadline: excess connections get `503`, and slow/partial requests
  cannot hold a worker indefinitely. Git polling uses
  `--no-optional-locks`, so it never rewrites a worktree index.
- No authentication. The server refuses to bind anything except
  loopback or a Tailscale CGNAT address unless
  `--allow-remote` is passed explicitly. Any tailnet peer that can
  reach a Tailscale bind can read the payload — there is no per-peer
  auth. Serve it to a phone over Tailscale (bind the machine's
  Tailscale IP) or Tailscale Serve; never Tailscale Funnel, never
  public.

## Not in this slice

Provider/role labelling in T3 thread titles, per-project permission
modes, worktree-per-thread conventions, Legion↔Dell linking, and phone
pairing (Brian-only QR) remain queue item 2 follow-ups. This slice is
the status surface those can read.
