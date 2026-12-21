#!/usr/bin/env python3
"""Sandbox hardening policy for Pi Swarm dispatch and eval runs.

Pure-stdlib decision layer, deliberately decoupled from the runners:
``wsl/pi_local.py`` (bubblewrap dispatch) and ``eval/harness.py`` can import
or shell out to this module without it importing them back, so wiring it in
cannot break their existing sandbox surface. Enforcement (mount masks,
network namespace, egress proxy) stays with the runner; this module decides
*what* must be denied and renders the arguments a runner needs.

Three controls, all default-deny:

1. Deny-read secrets paths — credential files/directories are never readable
   by a worker, at any autonomy level, even inside the workspace.
2. Egress allowlist — no outbound host is reachable unless explicitly
   allowlisted (exact host, or ``*.example.com`` for subdomains only).
3. Autonomy levels — ``supervised`` is the default. Higher levels relax
   *approval* gates only; they never relax (1), (2), payments, or
   credential handling.

Plus two helpers runners need at the boundary: environment scrubbing before
spawning a worker, and a redacted secret scan for text about to be pushed.

    python3 swarm-history/sandbox_policy.py check-read ~/.ssh/id_ed25519
    python3 swarm-history/sandbox_policy.py check-egress https://example.com
    python3 swarm-history/sandbox_policy.py decide merge --autonomy supervised
    python3 swarm-history/sandbox_policy.py default-policy --json

Exit codes: 0 allowed, 2 denied / approval required, 1 usage or config error.
No secret values are ever printed; findings carry kind + line number only.
"""
from __future__ import annotations

import argparse
import fnmatch
import ipaddress
import json
import re
import sys
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from urllib.parse import urlparse

SCHEMA_VERSION = 1


class AutonomyLevel(str, Enum):
    SUPERVISED = "supervised"      # default: human approves consequential acts
    ASSISTED = "assisted"          # may push branches; merge/publish gated
    AUTONOMOUS = "autonomous"      # may merge own green PRs; hard denials stay

    @classmethod
    def parse(cls, value):
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError:
            raise ValueError(
                "autonomy must be one of: " + ", ".join(m.value for m in cls)
            ) from None


DEFAULT_AUTONOMY = AutonomyLevel.SUPERVISED

# Actions a worker might attempt. Unknown actions are denied, not allowed.
ACTIONS = (
    "read_workspace", "write_workspace", "run_tests", "shell_in_workspace",
    "read_outside_workspace", "write_outside_workspace", "network_egress",
    "push_branch", "open_pr", "merge_pr", "publish", "delete",
    "payment", "read_secrets", "use_credentials", "install_packages",
    "change_policy",
)

# Hard denials: no autonomy level, approval flag, or context overrides these.
HARD_DENIED = frozenset({"payment", "read_secrets", "use_credentials",
                         "change_policy"})

# action -> lowest autonomy level at which it runs without human approval.
# Anything not listed (and not hard-denied) always needs approval.
_UNGATED_FROM = {
    "read_workspace": AutonomyLevel.SUPERVISED,
    "write_workspace": AutonomyLevel.SUPERVISED,
    "run_tests": AutonomyLevel.SUPERVISED,
    "shell_in_workspace": AutonomyLevel.SUPERVISED,
    "push_branch": AutonomyLevel.ASSISTED,
    "open_pr": AutonomyLevel.ASSISTED,
    "install_packages": AutonomyLevel.ASSISTED,
    "network_egress": AutonomyLevel.AUTONOMOUS,  # still allowlist-checked
    "merge_pr": AutonomyLevel.AUTONOMOUS,        # still needs green checks
}
_LEVEL_ORDER = {AutonomyLevel.SUPERVISED: 0, AutonomyLevel.ASSISTED: 1,
                AutonomyLevel.AUTONOMOUS: 2}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    requires_approval: bool
    reason: str

    def to_dict(self):
        return {"allowed": self.allowed,
                "requires_approval": self.requires_approval,
                "reason": self.reason}


def decide(action, autonomy=DEFAULT_AUTONOMY, *, approved=False,
           checks_green=False):
    """Decide one action. ``approved`` = a human approved this instance;
    ``checks_green`` = CI/review evidence exists (required to merge)."""
    level = AutonomyLevel.parse(autonomy)
    action = str(action).strip().lower()
    if action not in ACTIONS:
        return Decision(False, False, f"unknown action {action!r}: denied")
    if action in HARD_DENIED:
        return Decision(False, False,
                        f"{action} is hard-denied at every autonomy level")
    if action == "merge_pr" and not checks_green:
        return Decision(False, True,
                        "merge_pr requires green checks/review evidence")
    ungated = _UNGATED_FROM.get(action)
    if ungated is not None and _LEVEL_ORDER[level] >= _LEVEL_ORDER[ungated]:
        return Decision(True, False, f"allowed at {level.value} autonomy")
    if approved:
        return Decision(True, False, "allowed with explicit human approval")
    return Decision(False, True,
                    f"{action} requires human approval at {level.value} autonomy")


# ---------------------------------------------------------------- deny-read
# Directory names (any path component, case-insensitive) that are off limits.
DENY_DIR_NAMES = frozenset({
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker",
    ".config/gcloud", "keyrings", ".password-store",
})
# Basename globs (case-insensitive). ".env.example" style templates are the
# one carve-out, handled in is_denied_read.
DENY_BASENAME_GLOBS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*",
    "credentials*", "*secret*", "*.netrc", ".netrc", ".npmrc", ".pypirc",
    "auth.json", "cookies.sqlite", "login data", "*.kdbx",
    "*_token", "*_token.*", "token.json", ".git-credentials",
)
_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")


def _normalise(path, home=None):
    p = Path(str(path)).expanduser()
    if home is not None and str(path).startswith("~"):
        p = Path(home) / str(path)[1:].lstrip("/\\")
    if not p.is_absolute():
        p = Path.cwd() / p
    # resolve() collapses .. and symlinks for the existing prefix.
    try:
        return p.resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(re.sub(r"/+", "/", str(p)))


def is_denied_read(path, *, extra_globs=(), home=None):
    """Return (denied, reason). Secrets paths are denied wherever they live."""
    resolved = _normalise(path, home=home)
    parts = [part.lower() for part in resolved.parts]
    joined = "/".join(parts)
    for deny_dir in DENY_DIR_NAMES:
        if "/" in deny_dir:
            if f"/{deny_dir}/" in f"/{joined}/":
                return True, f"inside denied directory {deny_dir}"
        elif deny_dir in parts:
            return True, f"inside denied directory {deny_dir}"
    name = resolved.name.lower()
    if name.endswith(_TEMPLATE_SUFFIXES) and name.startswith(".env"):
        return False, "env template file, not a live secrets file"
    for glob in tuple(DENY_BASENAME_GLOBS) + tuple(extra_globs):
        if fnmatch.fnmatch(name, glob.lower()):
            return True, f"basename matches denied pattern {glob}"
    return False, "not a known secrets path"


def check_read(path, *, allowed_roots=(), extra_globs=(), home=None):
    """Full read decision: secrets denial first, then workspace containment.

    With no ``allowed_roots`` only the secrets rule applies (useful for
    auditing); runners should always pass their workspace root(s)."""
    denied, reason = is_denied_read(path, extra_globs=extra_globs, home=home)
    if denied:
        return Decision(False, False, reason)
    if allowed_roots:
        resolved = _normalise(path, home=home)
        for root in allowed_roots:
            root_resolved = _normalise(root, home=home)
            if resolved == root_resolved or root_resolved in resolved.parents:
                return Decision(True, False, "inside an allowed read root")
        return Decision(False, True, "outside allowed read roots")
    return Decision(True, False, reason)


def bwrap_mask_args(paths, *, is_dir=None):
    """bubblewrap args masking denied paths that exist on the host.

    Files are over-bound with /dev/null, directories with a fresh tmpfs, so
    a worker sees an empty placeholder instead of the real content. Paths
    that do not exist need no mask (nothing is mounted there) and are
    skipped; pass ``is_dir`` to override filesystem probing in tests."""
    args = []
    for path in paths:
        p = Path(str(path)).expanduser()
        directory = is_dir(p) if is_dir is not None else p.is_dir()
        exists = directory or (p.exists() if is_dir is None else True)
        if not exists:
            continue
        args += (["--tmpfs", str(p)] if directory
                 else ["--ro-bind", "/dev/null", str(p)])
    return args


# ------------------------------------------------------------------- egress
@dataclass(frozen=True)
class EgressRule:
    host: str                 # "example.com" or "*.example.com"
    schemes: tuple = ("https",)
    ports: tuple = ()         # empty = scheme default port only

    def to_dict(self):
        return {"host": self.host, "schemes": list(self.schemes),
                "ports": list(self.ports)}

    @classmethod
    def parse(cls, raw):
        if isinstance(raw, str):
            raw = {"host": raw}
        if not isinstance(raw, dict) or set(raw) - {"host", "schemes", "ports"}:
            raise ValueError(f"invalid egress rule: {raw!r}")
        host = str(raw.get("host", "")).strip().lower().rstrip(".")
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        if ":" in host:  # IPv6 literal, normalised so rule/URL forms match
            try:
                host = ipaddress.IPv6Address(host).compressed
            except ValueError:
                raise ValueError(f"invalid egress host: {host!r}") from None
        if not host or "/" in host or "@" in host:
            raise ValueError(f"invalid egress host: {host!r}")
        if host.startswith("*."):
            if len(host) <= 2 or "*" in host[2:]:
                raise ValueError(f"invalid wildcard egress host: {host!r}")
        elif "*" in host:
            raise ValueError(f"wildcard only as '*.' prefix: {host!r}")
        raw_schemes = raw.get("schemes", ("https",))
        raw_ports = raw.get("ports", ())
        if isinstance(raw_schemes, str) or isinstance(raw_ports, str):
            raise ValueError("egress schemes/ports must be lists, not strings")
        schemes = tuple(str(s).lower() for s in raw_schemes)
        if not schemes or any(s not in ("http", "https") for s in schemes):
            raise ValueError(f"egress schemes must be http/https: {schemes!r}")
        if any(isinstance(p, bool) for p in raw_ports):
            raise ValueError(f"invalid egress ports: {raw_ports!r}")
        ports = tuple(int(p) for p in raw_ports)
        if any(not 1 <= p <= 65535 for p in ports):
            raise ValueError(f"invalid egress ports: {ports!r}")
        return cls(host=host, schemes=schemes, ports=ports)

    def matches(self, scheme, host, port):
        if scheme not in self.schemes:
            return False
        if self.host.startswith("*."):
            suffix = self.host[1:]  # ".example.com"
            if not host.endswith(suffix) or host == suffix[1:]:
                return False
        elif host != self.host:
            return False
        if self.ports:
            return port in self.ports
        return port == (443 if scheme == "https" else 80)


def check_egress(url, allowlist=()):
    """Default-deny egress check for one URL against parsed/str rules."""
    parsed = urlparse(str(url))
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return Decision(False, False, "egress URL must be absolute http(s)")
    if parsed.username or parsed.password:
        return Decision(False, False, "credentials in egress URL are denied")
    host = parsed.hostname.lower().rstrip(".")
    if ":" in host:
        try:
            host = ipaddress.IPv6Address(host).compressed
        except ValueError:
            return Decision(False, False, "invalid IPv6 host in egress URL")
    try:
        # Explicit :0 is a real (invalid) port, not the scheme default.
        port = parsed.port if parsed.port is not None else (
            443 if parsed.scheme == "https" else 80)
    except ValueError:
        return Decision(False, False, "invalid port in egress URL")
    if port == 0:
        return Decision(False, False, "port 0 in egress URL is invalid")
    for raw in allowlist:
        rule = raw if isinstance(raw, EgressRule) else EgressRule.parse(raw)
        if rule.matches(parsed.scheme, host, port):
            return Decision(True, False, f"allowlisted by {rule.host}")
    return Decision(False, True, f"{host} is not on the egress allowlist")


# -------------------------------------------------------------- env + scan
_SECRET_ENV_RE = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|AUTH|CREDENTIAL|PRIVATE|SESSION|"
    r"COOKIE|BEARER)", re.IGNORECASE)
ENV_KEEP = frozenset({"PATH", "HOME", "LANG", "LC_ALL", "TERM", "TZ",
                      "TMPDIR", "SYSTEMROOT", "WINDIR", "COMSPEC"})


def scrub_env(env, *, keep=ENV_KEEP):
    """Worker environment: keep-list only, secret-named vars always dropped
    even if a caller adds them to ``keep``."""
    return {k: v for k, v in dict(env).items()
            if k in keep and not _SECRET_ENV_RE.search(k)}


_SECRET_TEXT_PATTERNS = (
    ("private-key-block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("bearer-token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}")),
    ("assigned-secret", re.compile(
        r"(?i)\b(?:api[_-]?key|key|secret|password|token)\s*[:=]\s*"
        r"['\"][^'\"\s]{8,}['\"]")),
)


def scan_text_for_secrets(text):
    """Redacted findings [{kind, line}] for text about to leave the sandbox.
    Values are never included. Heuristic tripwire, not a proof of absence."""
    findings = []
    for lineno, line in enumerate(str(text).splitlines(), start=1):
        for kind, pattern in _SECRET_TEXT_PATTERNS:
            if pattern.search(line):
                findings.append({"kind": kind, "line": lineno})
    return findings


# ------------------------------------------------------------------- policy
@dataclass
class SandboxPolicy:
    autonomy: AutonomyLevel = DEFAULT_AUTONOMY
    egress_allowlist: tuple = ()
    allowed_read_roots: tuple = ()
    extra_deny_globs: tuple = field(default_factory=tuple)

    def to_dict(self):
        return {
            "schemaVersion": SCHEMA_VERSION,
            "autonomy": self.autonomy.value,
            "egressAllowlist": [r.to_dict() for r in self.egress_allowlist],
            "allowedReadRoots": [str(p) for p in self.allowed_read_roots],
            "extraDenyGlobs": list(self.extra_deny_globs),
        }

    @classmethod
    def from_dict(cls, raw):
        if not isinstance(raw, dict):
            raise ValueError("policy must be a JSON object")
        unknown = set(raw) - {"schemaVersion", "autonomy", "egressAllowlist",
                              "allowedReadRoots", "extraDenyGlobs"}
        if unknown:
            raise ValueError(f"unknown policy keys: {sorted(unknown)}")
        if raw.get("schemaVersion", SCHEMA_VERSION) != SCHEMA_VERSION:
            raise ValueError("unsupported policy schemaVersion")
        return cls(
            autonomy=AutonomyLevel.parse(raw.get("autonomy", "supervised")),
            egress_allowlist=tuple(EgressRule.parse(r) for r in
                                   raw.get("egressAllowlist", ())),
            allowed_read_roots=tuple(str(p) for p in
                                     raw.get("allowedReadRoots", ())),
            extra_deny_globs=tuple(str(g) for g in
                                   raw.get("extraDenyGlobs", ())),
        )

    # Convenience wrappers so runners hold one object.
    def decide(self, action, **kw):
        return decide(action, self.autonomy, **kw)

    def check_read(self, path, **kw):
        kw.setdefault("allowed_roots", self.allowed_read_roots)
        kw.setdefault("extra_globs", self.extra_deny_globs)
        return check_read(path, **kw)

    def check_egress(self, url):
        return check_egress(url, self.egress_allowlist)


def default_policy(workspace_root=None):
    """Supervised, no egress, reads confined to the workspace if given."""
    roots = (str(workspace_root),) if workspace_root else ()
    return SandboxPolicy(allowed_read_roots=roots)


class _Parser(argparse.ArgumentParser):
    """Usage errors exit 1; exit 2 is reserved for policy denial."""
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def main(argv=None):
    parser = _Parser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True,
                                parser_class=_Parser)
    p = sub.add_parser("check-read"); p.add_argument("path")
    p.add_argument("--root", action="append", default=[])
    p = sub.add_parser("check-egress"); p.add_argument("url")
    p.add_argument("--allow", action="append", default=[],
                   help="allowlisted host, repeatable")
    p = sub.add_parser("decide"); p.add_argument("action")
    p.add_argument("--autonomy", default="supervised")
    p.add_argument("--approved", action="store_true")
    p.add_argument("--checks-green", action="store_true")
    sub.add_parser("default-policy")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "check-read":
            result = check_read(args.path, allowed_roots=args.root)
        elif args.cmd == "check-egress":
            result = check_egress(args.url, args.allow)
        elif args.cmd == "decide":
            result = decide(args.action, args.autonomy,
                            approved=args.approved,
                            checks_green=args.checks_green)
        else:
            print(json.dumps(default_policy().to_dict(), indent=2))
            return 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict()))
    else:
        verdict = ("ALLOW" if result.allowed else
                   "APPROVAL" if result.requires_approval else "DENY")
        print(f"{verdict}: {result.reason}")
    return 0 if result.allowed else 2


if __name__ == "__main__":
    raise SystemExit(main())
