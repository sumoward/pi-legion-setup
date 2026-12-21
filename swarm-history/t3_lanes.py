#!/usr/bin/env python3
"""T3 lane layer: role/model/cost per thread, approvals, worktrees.

Queue item 2 follow-up. The status API (``status.py``) already exposes
queue/jobs/factory state; this module turns that payload (or a single
thread description) into the lane view T3, the dashboard, and a phone
need, without touching T3 itself:

- one thread descriptor per role, titled with an honest cost lane:
  ``[FREE·local] lead · basalt/qwen4 · <task>``. Included-account
  capacity (Devin, Muse) is labelled ``INCLUDED·not-free``, never
  free; an unrecognised model is ``COST UNKNOWN``, never free.
- an approvals surface: per-project permission modes (``supervised``
  by default, ``read-only``, ``full-access`` only with a named
  approver) and a decision for every action. Merge, spend, delete,
  and publish require Brian's approval in *every* mode; a paid or
  unknown-cost dispatch always requires approval too.
- worktree-per-thread conventions matching factory mode
  (``factory/<id>`` + ``.worktrees/<id>``) and single-feature mode
  (``t3/<slug>`` + ``.worktrees/<slug>``), with collision checks and
  the exact argv commands for create/checkpoint/diff/PR. Commands are
  data only: this module never executes git/gh, writes state,
  approves, merges, or spends.

    python3 swarm-history/status.py --json | \
        python3 swarm-history/t3_lanes.py --status-file -
    python3 swarm-history/t3_lanes.py --title "Fix login" \
        --role lead --provider basalt --model qwen4
"""
import argparse
import json
import re
import sys

SCHEMA_VERSION = 1
MAX_ITEMS = 50

ROLES = ("lead", "worker", "reviewer", "tester")
_ROLE_ALIASES = {
    "lead": "lead", "architect": "lead", "planner": "lead",
    "worker": "worker", "worker1": "worker", "builder": "worker",
    "implementer": "worker", "factory": "worker",
    "worker2": "reviewer", "reviewer": "reviewer", "review": "reviewer",
    "shell": "tester", "test": "tester", "tester": "tester",
    "tests": "tester",
}

# Provider knowledge mirrors config/provider-registry.json. Anything
# not listed here and not explicitly classified stays unknown.
_LOCAL_FREE = {"basalt", "ollama", "local"}
_FREE_EXTERNAL = {"opencode-free", "copilot-free", "antigravity"}
_INCLUDED = {"devin", "muse"}
_PAID = {"moonshot", "kimi", "anthropic", "openai", "google",
         "mistral", "xai", "deepseek"}
_CLASSIFICATIONS = {"free", "local", "included", "subscription",
                    "paid", "unknown"}
_LANE_LABELS = {"free": "FREE", "included": "INCLUDED·not-free",
                "paid": "PAID", "unknown": "COST UNKNOWN"}

PERMISSION_MODES = ("supervised", "read-only", "full-access")
ACTIONS = ("read", "status", "diff", "edit_worktree", "run_tests",
           "commit", "push_branch", "open_pr", "dispatch_free",
           "dispatch_included", "dispatch_paid", "dispatch_unknown",
           "merge", "spend", "delete", "publish")
# Brian's gates: no permission mode delegates these away.
ALWAYS_APPROVAL = ("merge", "spend", "delete", "publish",
                   "dispatch_paid", "dispatch_unknown")

_SLUG = re.compile(r"[^a-z0-9]+")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_SECRET = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|token|password|secret|"
    r"authorization)(\s*[:=]\s*)(\S+)")
_BEARER = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=!-]+")
_BARE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
                   r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
                   r"|\bsk-[A-Za-z0-9_-]{20,}\b")


def _text(value, limit=200):
    out = " ".join(str(value or "").split())
    out = _BARE.sub("[redacted]", _BEARER.sub("Bearer [redacted]", out))
    out = _SECRET.sub(r"\1\2[redacted]", out)
    return out if len(out) <= limit else out[:limit - 1] + "…"


def slugify(title):
    slug = _SLUG.sub("-", str(title or "").lower()).strip("-")[:48]
    slug = slug.strip("-")
    if not slug:
        raise ValueError("title/id must contain letters or digits")
    return slug


def normalize_role(role):
    canonical = _ROLE_ALIASES.get(str(role or "").strip().lower())
    if canonical is None:
        raise ValueError(f"unknown role: {role!r} "
                         f"(expected one of {sorted(_ROLE_ALIASES)})")
    return canonical


def _known_lane(provider, model):
    """(lane, local) from provider/model knowledge, else (None, False)."""
    provider, model = provider.lower(), model.lower()
    head = model.split("/", 1)[0] if "/" in model else ""
    names = {provider, head, model} - {""}
    if names & {"bash", "sh", "shell"}:
        return "free", True  # local shell/tester: no model cost
    if names & _LOCAL_FREE:
        return "free", True
    if names & _PAID or "kimi" in model:
        return "paid", False
    if names & _INCLUDED:
        return "included", False
    if names & _FREE_EXTERNAL:
        return "free", False
    if "opencode" in names and ("-free" in model
                                or "big-pickle" in model):
        return "free", False
    if model.endswith("-free") or "/free" in model:
        return "free", False
    return None, False


def classify_lane(provider="", model="", classification=None):
    """Honest cost lane for one thread.

    A declared classification (factory/registry) is honoured unless
    provider knowledge contradicts it, in which case knowledge wins
    and a warning says so: a paid model declared "free" is labelled
    paid, included capacity declared "free" stays included. Unknown
    is a first-class answer; it is never rounded down to free.
    """
    provider = _text(provider, 80)
    model = _text(model, 120)
    # "basalt/qwen4" with no separate provider: split for labelling.
    if not provider and "/" in model:
        provider, model = model.split("/", 1)
    declared = str(classification or "").strip().lower() or None
    if declared is not None and declared not in _CLASSIFICATIONS:
        raise ValueError(f"unknown classification: {classification!r}")
    known, local = _known_lane(provider, model)
    warnings = []
    if declared in ("local",):
        lane, local = "free", True
    elif declared == "subscription":
        lane = "included"
    elif declared:
        lane = declared
    else:
        lane = known or "unknown"
    if known and lane != known:
        warnings.append(
            f"declared {declared or lane} contradicts known lane "
            f"{known} for {provider}/{model}; labelled {known}")
        lane = known
    if lane == "free" and local:
        label = "FREE·local"
    else:
        label = _LANE_LABELS[lane]
    return {"lane": lane, "local": bool(local and lane == "free"),
            "label": label, "provider": provider, "model": model,
            "source": "known" if known else
                      ("declared" if declared else "unknown"),
            "warnings": warnings}


def validate_branch(branch):
    branch = str(branch or "").strip()
    if (not _BRANCH.match(branch) or ".." in branch
            or branch.endswith(("/", ".", ".lock"))
            or "//" in branch or "@{" in branch):
        raise ValueError(f"unsafe branch name: {branch!r}")
    return branch


def _safe_path_arg(value, what):
    value = str(value or "").strip()
    if not value or value.startswith("-") or "\x00" in value:
        raise ValueError(f"unsafe {what}: {value!r}")
    return value


def worktree_plan(thread_id, *, source="t3", base_branch="main",
                  branch=None, repo=".", title=""):
    """Branch/worktree for one thread, plus argv commands (not run).

    Factory threads keep factory mode's ``factory/<id>`` branch; every
    other thread gets ``t3/<slug>``. The worktree is always
    ``.worktrees/<slug>`` so T3, factory, and a human agree on where a
    thread's checkout lives. An existing valid branch (structured job
    state) is kept rather than renamed under a running thread.
    """
    slug = slugify(thread_id)
    base_branch = validate_branch(base_branch)
    repo = _safe_path_arg(repo, "repo path")
    if branch:
        branch = validate_branch(branch)
    elif source == "factory":
        branch = f"factory/{slug}"
    else:
        branch = f"t3/{slug}"
    worktree = f".worktrees/{slug}"
    pr_title = _text(title or slug, 120)
    return {
        "branch": branch, "worktree": worktree,
        "baseBranch": base_branch,
        "commands": {
            "create": ["git", "-C", repo, "worktree", "add", "-b",
                       branch, worktree, base_branch],
            "checkpointStatus": ["git", "-C", worktree,
                                 "--no-optional-locks", "status",
                                 "--porcelain"],
            "checkpointDiff": ["git", "-C", worktree, "diff",
                               f"{base_branch}...HEAD", "--stat"],
            "prCreate": ["gh", "pr", "create", "--base", base_branch,
                         "--head", branch, "--title", pr_title,
                         "--body", "Opened from a Pi Swarm T3 thread; "
                                   "merge needs Brian's approval."],
        },
        "requiresApproval": {"create": False, "checkpointStatus": False,
                             "checkpointDiff": False, "prCreate": True},
    }


def approval_decision(mode, action, lane="unknown"):
    """allow / require_approval / deny for one action in one mode."""
    if mode not in PERMISSION_MODES:
        raise ValueError(f"unknown permission mode: {mode!r}")
    if action not in ACTIONS:
        raise ValueError(f"unknown action: {action!r}")
    if action in ALWAYS_APPROVAL:
        return {"decision": "require_approval",
                "reason": f"{action} always needs Brian's approval, "
                          f"in every permission mode"}
    if action in ("read", "status", "diff"):
        return {"decision": "allow", "reason": "read-only action"}
    if mode == "read-only":
        return {"decision": "deny",
                "reason": "read-only project: writes are denied, "
                          "not queued for approval"}
    if action == "dispatch_included" and mode == "supervised":
        return {"decision": "require_approval",
                "reason": "included-account capacity is not free; "
                          "select it explicitly"}
    if action in ("push_branch", "open_pr") and mode == "supervised":
        return {"decision": "require_approval",
                "reason": "supervised mode: publishing a branch/PR "
                          "is Brian's call"}
    return {"decision": "allow",
            "reason": f"{action} allowed in {mode} mode"
                      + (f" on the {lane} lane" if lane else "")}


def project_policy(project="default", mode="supervised",
                   full_access_approved_by=None):
    """Per-project permission policy. Supervised is the default;
    full-access exists only where Brian chose it, by name."""
    if mode not in PERMISSION_MODES:
        raise ValueError(f"unknown permission mode: {mode!r}")
    if mode == "full-access" and not str(
            full_access_approved_by or "").strip():
        raise ValueError("full-access needs a named approver "
                         "(Brian chooses it per project)")
    return {
        "project": _text(project, 80) or "default", "mode": mode,
        "fullAccessApprovedBy": _text(full_access_approved_by, 80)
                                if mode == "full-access" else "",
        "actions": {a: approval_decision(mode, a)["decision"]
                    for a in ACTIONS},
    }


def thread_descriptor(*, thread_id, title, role, provider="",
                      model="", classification=None, source="t3",
                      group="", status="", base_branch="main",
                      branch=None, mode="supervised", unit=None):
    """One T3 thread: role, model, honest lane, worktree, policy."""
    canonical = normalize_role(role)
    lane = classify_lane(provider, model, classification)
    # One work unit = one branch + one worktree, however many role
    # threads look at it (git refuses a branch in two worktrees).
    plan = worktree_plan(unit or thread_id, source=source,
                         base_branch=base_branch, branch=branch,
                         title=title)
    model_label = "/".join(p for p in (lane["provider"],
                                       lane["model"]) if p) or "no model"
    clean_title = _text(title, 120) or slugify(thread_id)
    return {
        "id": slugify(thread_id), "source": source,
        # Roles of one job/feature are one work unit sharing its
        # branch; collisions are checked between units, not roles.
        "unit": slugify(unit) if unit else slugify(thread_id),
        # Group membership is stable: a grouped thread shows working
        # status in place, never moves to a "Working" section.
        "group": _text(group, 80),
        "role": canonical, "roleAsReported": _text(role, 40),
        "status": _text(status, 40),
        "provider": lane["provider"], "model": lane["model"],
        "lane": lane["lane"], "local": lane["local"],
        "laneLabel": lane["label"], "laneSource": lane["source"],
        "title": clean_title,
        "threadTitle": _text(
            f"[{lane['label']}] {canonical} · {model_label} · "
            f"{clean_title}", 200),
        "branch": plan["branch"], "worktree": plan["worktree"],
        "baseBranch": plan["baseBranch"],
        "commands": plan["commands"],
        "permissionMode": mode,
        "dispatch": approval_decision(
            mode, f"dispatch_{lane['lane']}", lane["lane"]),
        "warnings": lane["warnings"],
    }


def check_collisions(threads, ownership=None):
    """Branch/worktree clashes and overlapping file ownership."""
    conflicts = []
    for field in ("branch", "worktree"):
        seen = {}
        for t in threads:
            value = t.get(field)
            if value and value in seen and seen[value][0] != t["id"] \
                    and seen[value][1] != t.get("unit", t["id"]):
                conflicts.append({"kind": field, "value": value,
                                  "threads": [seen[value][0], t["id"]]})
            elif value:
                seen[value] = (t["id"], t.get("unit", t["id"]))
    ownership = ownership or {}
    ids = sorted(ownership)
    for i, left in enumerate(ids):
        for right in ids[i + 1:]:
            for a in ownership[left]:
                for b in ownership[right]:
                    a, b = a.strip("/"), b.strip("/")
                    if a == b or a.startswith(b + "/") \
                            or b.startswith(a + "/"):
                        conflicts.append(
                            {"kind": "ownership",
                             "value": f"{a} ~ {b}",
                             "threads": [left, right]})
    return conflicts


def approvals_surface(requests, mode="supervised"):
    """Pending approvals for T3/phone: deduped, decided, capped.

    Requests are ``{id, action, title, lane, createdAt}``. Only
    ``require_approval`` items are pending; denied items are listed
    separately so a read-only project does not silently swallow them.
    Nothing here approves anything; it is the surface Brian acts on.
    """
    pending, denied, seen = [], [], set()
    for raw in requests or []:
        if not isinstance(raw, dict):
            continue
        rid = _text(raw.get("id"), 120)
        action = str(raw.get("action") or "")
        if not rid or rid in seen or action not in ACTIONS:
            continue
        seen.add(rid)
        decision = approval_decision(mode, action,
                                     raw.get("lane") or "unknown")
        item = {"id": rid, "action": action,
                "title": _text(raw.get("title"), 160),
                "lane": _text(raw.get("lane") or "unknown", 20),
                "createdAt": _text(raw.get("createdAt"), 40),
                "decision": decision["decision"],
                "reason": decision["reason"]}
        if decision["decision"] == "require_approval":
            pending.append(item)
        elif decision["decision"] == "deny":
            denied.append(item)
    key = lambda i: (i["createdAt"], i["id"])  # noqa: E731
    pending.sort(key=key)
    denied.sort(key=key)
    return {"pending": pending[:MAX_ITEMS],
            "denied": denied[:MAX_ITEMS],
            "pendingCount": len(pending), "deniedCount": len(denied),
            "truncated": len(pending) > MAX_ITEMS
                         or len(denied) > MAX_ITEMS}


def from_status(payload, *, project="default", mode="supervised",
                full_access_approved_by=None):
    """Lane view over a status.py payload (schemaVersion 1).

    Lanes are recomputed from provider/model, not copied from the
    payload's derived ``lane`` field, so a model the status API does
    not recognise yet (e.g. ``basalt/qwen4``) is still labelled by
    provider knowledge here. Factory classifications are declared
    data and are honoured subject to the same honesty check.
    """
    if not isinstance(payload, dict):
        raise ValueError("status payload must be a JSON object")
    policy = project_policy(project, mode, full_access_approved_by)
    threads, warnings, requests = [], [], []

    def add(**kw):
        try:
            threads.append(thread_descriptor(mode=mode, **kw))
        except ValueError as exc:
            warnings.append(str(exc))

    for job in payload.get("jobs") or []:
        if not isinstance(job, dict):
            continue
        roles = job.get("roles") if isinstance(
            job.get("roles"), dict) else {}
        for role, info in roles.items():
            info = info if isinstance(info, dict) else {}
            add(thread_id=f"{job.get('id')}-{role}",
                title=job.get("title") or job.get("id"), role=role,
                model=info.get("model") or "", source="job",
                group=job.get("id") or "",
                status=info.get("status") or job.get("status") or "",
                branch=job.get("branch") or None,
                unit=job.get("id") or role)
        if job.get("prReady"):
            requests.append(
                {"id": f"merge-{job.get('id')}", "action": "merge",
                 "title": job.get("title") or job.get("id"),
                 "lane": "unknown",
                 "createdAt": job.get("updatedAt") or ""})
    queue = payload.get("queue") if isinstance(
        payload.get("queue"), dict) else {}
    for state in ("claimed", "queued"):
        for item in queue.get(state) or []:
            if isinstance(item, dict) and item.get("model"):
                add(thread_id=f"queue-{item.get('id')}",
                    title=item.get("title") or item.get("id"),
                    role="worker", model=item["model"], source="queue",
                    status=state)
    factory = payload.get("factory") if isinstance(
        payload.get("factory"), dict) else {}
    for feature in factory.get("features") or []:
        if not isinstance(feature, dict):
            continue
        for role, model_key, class_key in (
                ("lead", "lead", "leadClass"),
                ("worker", "worker", "workerClass")):
            add(thread_id=f"{feature.get('id')}-{role}",
                title=feature.get("title") or feature.get("id"),
                role=role, model=feature.get(model_key) or "",
                classification=feature.get(class_key),
                source="factory", group=feature.get("group") or "",
                status=feature.get("state") or "",
                branch=feature.get("branch") or None,
                unit=feature.get("id") or role)

    for t in threads:
        warnings.extend(f"{t['id']}: {w}" for w in t["warnings"])
        if t["status"] in ("queued", "claimed", "running") and \
                t["dispatch"]["decision"] == "require_approval":
            requests.append(
                {"id": f"dispatch-{t['id']}",
                 "action": f"dispatch_{t['lane']}",
                 "title": t["threadTitle"], "lane": t["lane"],
                 "createdAt": ""})
    approvals = approvals_surface(requests, mode)
    conflicts = check_collisions(threads)
    counts = {lane: sum(1 for t in threads if t["lane"] == lane)
              for lane in ("free", "included", "paid", "unknown")}
    return {
        "schemaVersion": SCHEMA_VERSION,
        "generatedFrom": {"statusSchemaVersion":
                          payload.get("schemaVersion"),
                          "state": _text(payload.get("state"), 40)},
        "policy": policy,
        "threads": threads[:MAX_ITEMS],
        "threadCount": len(threads),
        "summary": {**counts,
                    "pendingApprovals": approvals["pendingCount"],
                    "conflicts": len(conflicts)},
        "approvals": approvals, "conflicts": conflicts,
        "warnings": warnings[:MAX_ITEMS],
        "truncated": len(threads) > MAX_ITEMS,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--status-file",
                        help="status.py JSON payload, or - for stdin")
    parser.add_argument("--project", default="default")
    parser.add_argument("--mode", default="supervised",
                        choices=PERMISSION_MODES)
    parser.add_argument("--full-access-approved-by")
    parser.add_argument("--title")
    parser.add_argument("--role", default="worker")
    parser.add_argument("--provider", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--classification")
    parser.add_argument("--source", default="t3")
    parser.add_argument("--base-branch", default="main")
    args = parser.parse_args(argv)
    if args.status_file:
        raw = sys.stdin.read() if args.status_file == "-" else \
            open(args.status_file, encoding="utf-8").read()
        out = from_status(json.loads(raw), project=args.project,
                          mode=args.mode,
                          full_access_approved_by=
                          args.full_access_approved_by)
    elif args.title:
        out = {"schemaVersion": SCHEMA_VERSION,
               "policy": project_policy(
                   args.project, args.mode,
                   args.full_access_approved_by),
               "thread": thread_descriptor(
                   thread_id=args.title, title=args.title,
                   role=args.role, provider=args.provider,
                   model=args.model,
                   classification=args.classification,
                   source=args.source, base_branch=args.base_branch,
                   mode=args.mode)}
    else:
        parser.error("give --status-file or --title")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
