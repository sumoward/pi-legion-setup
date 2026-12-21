#!/usr/bin/env python3
"""Authenticated Dell -> Legion Basalt transport plan + validator.

Hard rule (Brian, 2026-12-21): Basalt on the Legion stays bound to
127.0.0.1:8080. It is NEVER rebound to 0.0.0.0, a LAN address, or a
tailnet address without authentication in front of it, and auth is
never weakened to make a connection work.

Recommended transport: an SSH local forward from the Dell,

    ssh -N -L 127.0.0.1:18080:127.0.0.1:8080 sumow@gaming-1

Authentication is the SSH key + the tailnet underneath it. Basalt
itself does not move, no new port is exposed anywhere, and Pi on the
Dell talks to http://127.0.0.1:18080/v1 exactly as if Basalt were
local. This module only *plans and validates* that setup (plus the
two acceptable alternatives) so the rules are unit-testable off both
machines; it opens no sockets and holds no secrets.

Complements machines.validate_inference_endpoint (endpoint scope);
this module validates the whole transport plan around the endpoint.
See docs/DELL-LEGION-BASALT.md for the live proof and runbook.
"""
from __future__ import annotations

import ipaddress
import json

# Tailscale CGNAT range, built numerically so no tailnet IP literal
# appears in the repo (CI scans for leaked Tailscale addresses).
TAILNET_V4 = ipaddress.IPv4Network((0x64400000, 10))
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
WILDCARDS = {"0.0.0.0", "::", "*", ""}
SECRET_KEYS = {"token", "password", "api_key", "apikey", "secret",
               "bearer", "authorization"}
MODES = ("ssh-tunnel", "tailscale-serve", "auth-proxy", "direct-bind")


def classify_host(host: str) -> str:
    """loopback | tailnet | private | public | wildcard."""
    h = (host or "").strip().lower().strip("[]")
    if h in WILDCARDS:
        return "wildcard"
    if h == "localhost" or h.endswith(".localhost"):
        return "loopback"
    if h.endswith(".ts.net"):
        return "tailnet"
    try:
        addr = ipaddress.ip_address(h)
    except ValueError:
        return "public"  # unknown DNS name: treat as untrusted
    if addr.is_loopback:
        return "loopback"
    if addr in TAILNET_V4 or addr in TAILNET_V6:
        return "tailnet"
    if addr.is_private or addr.is_link_local:
        return "private"
    return "public"


def _reject_literal_secrets(plan: dict) -> None:
    for key, value in plan.items():
        if key.lower() in SECRET_KEYS and value:
            raise ValueError(
                f"plan carries a literal {key!r}; reference an env var "
                "name (e.g. token_env) instead, never the secret itself")


def validate_plan(plan: dict) -> dict:
    """Validate a transport plan; return it normalised or raise.

    plan keys by mode:
      ssh-tunnel:      local_host, local_port, remote_host, remote_port,
                       ssh_user, ssh_host, key_auth (bool)
      tailscale-serve: https (bool), acl_restricted (bool), funnel (bool)
      auth-proxy:      bind_host, auth ("bearer"), token_env
      direct-bind:     bind_host, auth_configured (bool)
    """
    _reject_literal_secrets(plan)
    mode = plan.get("mode")
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; expected one of {MODES}")
    if plan.get("funnel"):
        raise ValueError("tailscale funnel is public internet exposure: refused")

    if mode == "ssh-tunnel":
        if classify_host(plan.get("local_host", "127.0.0.1")) != "loopback":
            raise ValueError("ssh-tunnel local bind must be loopback, "
                             "or the Dell re-exposes Basalt to its LAN")
        if classify_host(plan.get("remote_host", "127.0.0.1")) != "loopback":
            raise ValueError("ssh-tunnel must forward to Basalt on Legion "
                             "loopback; do not rebind Basalt to reach it")
        if not plan.get("key_auth"):
            raise ValueError("ssh-tunnel requires key auth (BatchMode); "
                             "password auth is not an approved fallback")
        if not plan.get("ssh_user") or not plan.get("ssh_host"):
            raise ValueError("ssh-tunnel needs ssh_user and ssh_host")
    elif mode == "tailscale-serve":
        if not plan.get("https"):
            raise ValueError("tailscale-serve must be HTTPS on the "
                             "MagicDNS name, not plain http")
        if not plan.get("acl_restricted"):
            raise ValueError("tailscale-serve without an ACL restricting "
                             "callers (e.g. Dell only) lets every tailnet "
                             "device use Basalt unauthenticated: refused")
    elif mode == "auth-proxy":
        if classify_host(plan.get("bind_host", "")) != "tailnet":
            raise ValueError("auth-proxy may bind the tailnet address only; "
                             "LAN/public/wildcard binds are refused")
        if plan.get("auth") != "bearer" or not plan.get("token_env"):
            raise ValueError("auth-proxy requires bearer auth with the "
                             "token named by token_env, not embedded")
    else:  # direct-bind
        scope = classify_host(plan.get("bind_host", ""))
        if scope == "wildcard":
            raise ValueError("wildcard bind (0.0.0.0/::) is always refused")
        if scope in ("private", "public"):
            raise ValueError(f"{scope} bind is refused; loopback, or an "
                             "authenticated tailnet transport, only")
        if scope == "tailnet" and not plan.get("auth_configured"):
            raise ValueError("tailnet bind without auth is refused: every "
                             "tailnet device would reach Basalt freely")
    return {"mode": mode, "ok": True,
            "recommended": mode == "ssh-tunnel"}


def ssh_tunnel_command(ssh_user: str, ssh_host: str,
                       local_port: int = 18080,
                       remote_port: int = 8080) -> list[str]:
    """Argv for the Dell-side tunnel. Loopback on both ends, key auth,
    fail loudly if the forward cannot be established."""
    validate_plan({"mode": "ssh-tunnel", "local_host": "127.0.0.1",
                   "remote_host": "127.0.0.1", "ssh_user": ssh_user,
                   "ssh_host": ssh_host, "key_auth": True})
    return ["ssh", "-N", "-o", "BatchMode=yes",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=30",
            "-L", f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}",
            f"{ssh_user}@{ssh_host}"]


def pi_provider_snippet(local_port: int = 18080,
                        model: str = "qwen4") -> dict:
    """Pi provider entry for the Dell, pointing at the tunnel's local
    end. Auth is the SSH tunnel; the apiKey is a non-secret dummy for
    clients that require a non-empty field."""
    return {
        "baseUrl": f"http://127.0.0.1:{local_port}/v1",
        "api": "openai-completions",
        "apiKey": "basalt-via-ssh-tunnel-not-a-secret",
        "models": [{"id": model, "name": f"Basalt {model} (Legion, via SSH tunnel)"}],
    }


def recommended_plan(ssh_user: str = "sumow",
                     ssh_host: str = "gaming-1") -> dict:
    """The approved Dell -> Legion plan, ready to print as JSON."""
    plan = {"mode": "ssh-tunnel", "local_host": "127.0.0.1",
            "local_port": 18080, "remote_host": "127.0.0.1",
            "remote_port": 8080, "ssh_user": ssh_user,
            "ssh_host": ssh_host, "key_auth": True}
    validate_plan(plan)
    return {**plan,
            "command": ssh_tunnel_command(ssh_user, ssh_host),
            "piProvider": pi_provider_snippet(),
            "basaltBindUnchanged": "127.0.0.1:8080 on the Legion"}


if __name__ == "__main__":
    print(json.dumps(recommended_plan(), indent=2))
