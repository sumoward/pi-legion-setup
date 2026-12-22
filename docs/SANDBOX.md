# Sandbox hardening

Roadmap item 12 (Factory/OpenHands patterns, scaled down): deny-read secrets
paths, egress allowlist, secret scan on push, autonomy levels.

The decision layer is `swarm-history/sandbox_policy.py` — pure stdlib, no
imports from the runners, so adopting it cannot break the existing dispatch
(`wsl/pi_local.py`, bubblewrap) or eval (`eval/harness.py`) sandbox surface.
Runners enforce; the policy decides. Tests: `tests/test_sandbox_policy.py`.

## Defaults (all default-deny)

| Control | Default |
| --- | --- |
| Autonomy | `supervised` — human approves push/PR/merge/publish/delete/egress |
| Egress | empty allowlist — no outbound host reachable |
| Reads | confined to the workspace root; secrets paths denied everywhere |
| Worker env | keep-list only (`PATH`, `HOME`, locale, …); secret-named vars dropped |
| Hard denials | payment, reading secrets, using credentials, changing policy — at **every** autonomy level, approval cannot override |

## Autonomy levels

- **supervised** (default): read/write/test/shell inside the workspace only.
- **assisted**: additionally push branches, open PRs, install packages.
- **autonomous**: additionally merge own PRs *with green checks/review
  evidence* and use allowlisted egress. Publish, delete, and writes outside
  the workspace still need a human. Higher autonomy relaxes approval gates
  only — never the secrets, egress, or hard-denial rules.

## Deny-read secrets paths

Denied wherever they live, including inside the workspace: `.ssh/`, `.aws/`,
`.gnupg/`, `.azure/`, `.kube/`, `.docker/`, gcloud config, keyrings;
`.env*` (templates like `.env.example` excepted), `*.pem`, `*.key`, `*.p12`,
`id_rsa*`/`id_ed25519*`/…, `credentials*`, `*secret*`, `.netrc`, `.npmrc`,
`.pypirc`, `auth.json`, browser cookie/login stores, `*.kdbx`, token files.
Matching is case-insensitive and path-normalised (`..` and symlinks resolved
for the existing prefix). `bwrap_mask_args()` renders bubblewrap masks for
denied paths that exist on the host (tmpfs over directories, `/dev/null`
over files) so a worker sees an empty placeholder, not the real content.

## Egress allowlist

Rules are exact hosts (`api.example.com`) or subdomain wildcards
(`*.example.com` — subdomains only, never the bare domain, never a suffix
lookalike). Scheme defaults to https-only; non-default ports must be listed
explicitly, which is how a local model endpoint is admitted, e.g.
`{"host": "127.0.0.1", "schemes": ["http"], "ports": [8080]}`. URLs carrying
credentials are denied outright. This module checks URLs; actual network
enforcement (netns/proxy in the runner) is the runner's job — see below.

## Secret scan on push

`scan_text_for_secrets()` is a redacted tripwire (private-key blocks, AWS key
ids, bearer tokens, assigned secret literals) returning `{kind, line}` only —
values are never printed or logged. Run it over diffs/text before push or
publication; a clean scan is not proof of absence.

## Policy object / CLI

```python
import sandbox_policy as sp
policy = sp.default_policy(workspace_root)          # supervised, no egress
policy = sp.SandboxPolicy.from_dict({...})          # validated JSON config
policy.decide("merge_pr", checks_green=True)        # Decision(allowed, …)
policy.check_read(path); policy.check_egress(url)
sp.scrub_env(os.environ); sp.bwrap_mask_args(denied_paths)
```

```text
python3 swarm-history/sandbox_policy.py check-read <path> [--root <dir>]...
python3 swarm-history/sandbox_policy.py check-egress <url> [--allow <host>]...
python3 swarm-history/sandbox_policy.py decide <action> [--autonomy <level>]
python3 swarm-history/sandbox_policy.py default-policy
# exit 0 allowed, 2 denied/approval-required, 1 usage/config error; --json
```

## Integration points (runner wiring)

The dispatch masking hook is wired; the remaining hooks stay disjoint from
the parallel hardware/T3/eval-runner/CLI-proxy/Omarchy work. Each is a few
lines at an existing boundary:

1. **Dispatch** (`wsl/pi_local.py`): workspace masking is wired — `launch()`
   scans the workspace top level once with `workspace_mask_args()` and
   passes the masks to every sandbox invocation (pi, verify, test-only),
   placed after the workspace bind and before `--chdir`; empty masks leave
   argv unchanged. The classifier mirrors `sandbox_policy.py` exactly
   (case-insensitive, env templates like `.env.dist` allowed, `.docker/`
   and `.git-credentials` denied), with a parity test against the policy.
   Files are masked by a zero-length regular file from the launcher's
   private temp directory — not `/dev/null`, which bubblewrap's nodev
   binds make unreadable (`EACCES`) instead of empty. Denied symlinks are
   never mounted through (bubblewrap follows destination links and aborts
   when the target is unmounted): links are resolved against the sandbox
   mount layout, not the host's, and only a link that reaches a workspace
   path there (relative, `/workspace/...`, or a chain of those) masks that
   validated destination. A link storing the host worktree path dangles
   inside the sandbox — the worktree is bound at `/workspace` and `/tmp`
   is fresh — so it gets no mask and its allowed target stays directly
   readable instead of being hidden. The existing mount set already excludes the host Pi agent
   directory; masks are defence-in-depth for anything else mounted. Still
   open at this boundary: `scrub_env(os.environ)` at spawn and
   `policy.decide(...)` gating of push/merge/egress actions.
2. **Eval** (`eval/harness.py`): construct `default_policy(trial_workspace)`
   per trial and record `policy.to_dict()` in the results, so a run's
   autonomy/egress posture is auditable alongside pass counts.
3. **Egress enforcement**: URL checks only bite if workers cannot bypass
   them. The runner still needs a network namespace with no route plus an
   allowlist proxy (or equivalent) — that is the one genuinely missing piece
   and is **not** claimed here, masking or otherwise. Until it lands, treat
   egress as policy + audit, not a hard network boundary.
