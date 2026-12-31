#!/usr/bin/env python3
"""CLI proxy routing layer: one localhost endpoint, free/local first.

Queue item 6. Pi Swarm optionally routes model calls through a local
CLIProxyAPI instance (MIT, github.com/router-for-me/CLIProxyAPI) bound
to 127.0.0.1 only. This module is the policy layer in front of it:

- per-agent / per-task routing rules (ordered lane chains, free first)
- lane choice (route-04): Brian picks which AI is tried first for a
  role; the pick only reorders the chain, every check still runs,
  and ``plan``/``failover`` apply the stored pick
- budgets/caps (per run and per day, USD and tokens), fail-closed
- free -> paid fallback, paid only behind explicit ``--allow-paid``
- cost/token log (JSONL) compatible with the build ledger's fields
- terms gate: subscription logins are never proxied where the vendor
  prohibits it (Claude, Antigravity/Gemini); API-key lanes only there.
  Devin takes no custom endpoint at all, so it stays a direct lane.
- direct fallback: the proxy is optional, never a single point of
  failure. If it is down (or killed via PI_SWARM_PROXY_DISABLED=1),
  routing skips proxy lanes and uses direct lanes (local Pi models,
  ``agy -p``, Devin handoff, ...).

No secrets live in config: lanes name an environment variable, never a
key value. Nothing here logs in, spends, or enables a paid lane by
default. The rendered CLIProxyAPI config is a template to diff against
the pinned release's ``config.example.yaml`` before first use
(UNVERIFIED against a live binary; see docs/CLI-PROXY.md).

    python3 swarm-history/cli_proxy.py check
    python3 swarm-history/cli_proxy.py lanes
    python3 swarm-history/cli_proxy.py terms
    python3 swarm-history/cli_proxy.py failover
    python3 swarm-history/cli_proxy.py choose kimi-api --role worker
    python3 swarm-history/cli_proxy.py choices
    python3 swarm-history/cli_proxy.py unchoose --role worker
    python3 swarm-history/cli_proxy.py plan --role worker --task docs
    python3 swarm-history/cli_proxy.py plan --role architect --allow-paid
    python3 swarm-history/cli_proxy.py render-config
    python3 swarm-history/cli_proxy.py budget --log ~/pi-logs/proxy-cost.jsonl
"""
import argparse
import ipaddress
import json
import math
import os
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
COST_CLASSES = ("local", "free", "subscription", "paid")
AUTH_TYPES = ("none", "api-key", "subscription-oauth", "direct-agent")
TRANSPORTS = ("proxy", "direct")
# allowed          - may be routed as configured
# api-key-only     - proxying a subscription login is prohibited by the
#                    vendor; only an official API key may go via proxy
# direct-only      - no proxyable endpoint; use the vendor's own harness
# unverified       - terms not confirmed; blocked until a human checks
TERMS_STATUSES = ("allowed", "api-key-only", "direct-only", "unverified")
PRIVACY_LEVELS = ("private", "public")
FAILOVER_FIELDS = ("mode", "defaultPrivacy", "moveAfterFailures",
                   "rateLimitCooldownMinutes", "moveOn", "finishLane")
FAILOVER_MODES = ("off", "advise", "on")
FAILOVER_MOVE_ON = ("verification_failed", "judge_rejected",
                    "out_of_credit", "rate_limited", "unavailable")
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
KILL_SWITCH_ENV = "PI_SWARM_PROXY_DISABLED"
LANE_CHOICE_ENV = "PI_LANE_CHOICE"
DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "cli-proxy.json"
DEFAULT_LANE_CHOICE = "~/.config/pi-swarm/lane-choice.json"


class ConfigError(ValueError):
    pass


def _is_loopback(host):
    host = str(host or "").strip().lower().strip("[]")
    if host in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


def load_config(path=None):
    path = Path(path) if path else DEFAULT_CONFIG
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    return validate_config(raw)


def validate_config(raw):
    """Validate and normalize a config dict. Raises ConfigError."""
    if not isinstance(raw, dict):
        raise ConfigError("config must be a JSON object")
    proxy = raw.get("proxy") or {}
    host = str(proxy.get("host") or "127.0.0.1")
    if not _is_loopback(host):
        raise ConfigError(
            f"proxy host {host!r} is not loopback; the proxy is "
            "localhost-only, never public")
    port = proxy.get("port", 8317)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError(f"proxy port {port!r} is not a valid port")

    lanes = {}
    for entry in raw.get("lanes") or []:
        if not isinstance(entry, dict) or not entry.get("id"):
            raise ConfigError("every lane needs an id")
        lane = dict(entry)
        lid = str(lane["id"])
        if lid in lanes:
            raise ConfigError(f"duplicate lane id {lid!r}")
        for field, allowed in (("costClass", COST_CLASSES),
                               ("authType", AUTH_TYPES),
                               ("transport", TRANSPORTS),
                               ("termsStatus", TERMS_STATUSES)):
            if lane.get(field) not in allowed:
                raise ConfigError(
                    f"lane {lid}: {field} must be one of {allowed}, "
                    f"got {lane.get(field)!r}")
        # The terms gate, enforced at config load so a bad edit fails
        # loudly instead of silently proxying a prohibited login.
        if lane["transport"] == "proxy" and lane["authType"] == "subscription-oauth":
            raise ConfigError(
                f"lane {lid}: subscription OAuth must never go through "
                "the proxy; use an API-key lane or a direct lane")
        if lane["transport"] == "proxy" and lane["termsStatus"] == "direct-only":
            raise ConfigError(
                f"lane {lid}: termsStatus direct-only cannot use proxy transport")
        if lane["authType"] == "api-key" and not lane.get("apiKeyEnv"):
            raise ConfigError(
                f"lane {lid}: api-key lanes name an env var (apiKeyEnv), "
                "never a key value")
        for price_field in ("inputUsdPerMTok", "outputUsdPerMTok"):
            if lane.get(price_field) is not None and _num(lane[price_field]) is None:
                raise ConfigError(f"lane {lid}: {price_field} must be >= 0 or null")
        if "privateOk" in lane and not isinstance(lane["privateOk"], bool):
            raise ConfigError(f"lane {lid}: privateOk must be a boolean")
        # Default-deny: non-local lanes are never privateOk unless explicitly marked.
        lane.setdefault("privateOk", lane["costClass"] == "local")
        lane.setdefault("enabled", True)
        lane.setdefault("provider", lid)
        lane.setdefault("model", "")
        lanes[lid] = lane
    if not lanes:
        raise ConfigError("config defines no lanes")

    rules = {}
    for name, rule in (raw.get("rules") or {}).items():
        chain = list((rule or {}).get("lanes") or [])
        for lid in chain:
            if lid not in lanes:
                raise ConfigError(f"rule {name}: unknown lane {lid!r}")
        rules[str(name)] = {"lanes": chain,
                            "description": str((rule or {}).get("description") or "")}
    if "default" not in rules:
        raise ConfigError("config needs a 'default' routing rule")

    budgets = raw.get("budgets") or {}
    for key in ("perRunUsd", "perDayUsd", "perRunTokens", "perDayTokens"):
        if budgets.get(key) is not None and _num(budgets[key]) is None:
            raise ConfigError(f"budgets.{key} must be >= 0 or null")

    raw_failover = raw.get("failover") or {}
    if not isinstance(raw_failover, dict):
        raise ConfigError("failover must be a JSON object")
    for key in raw_failover:
        if key not in FAILOVER_FIELDS:
            raise ConfigError(
                f"failover: unknown field {key!r}; allowed fields are "
                f"{list(FAILOVER_FIELDS)}")
    failover = dict(raw_failover)
    mode = failover.get("mode", "off")
    if mode not in FAILOVER_MODES:
        raise ConfigError(
            f"failover.mode must be one of {FAILOVER_MODES}, got {mode!r}")
    failover["mode"] = mode
    default_privacy = failover.get("defaultPrivacy", "private")
    if default_privacy not in PRIVACY_LEVELS:
        raise ConfigError(
            f"failover.defaultPrivacy must be one of {PRIVACY_LEVELS}, "
            f"got {default_privacy!r}")
    failover["defaultPrivacy"] = default_privacy
    for field, low, high in (("moveAfterFailures", 1, 5),
                             ("rateLimitCooldownMinutes", 1, 1440)):
        if field in failover:
            value = failover[field]
            if isinstance(value, bool) or not isinstance(value, int) \
                    or not low <= value <= high:
                raise ConfigError(
                    f"failover.{field} must be an integer {low}-{high}, "
                    f"got {value!r}")
    if "moveOn" in failover:
        move_on = failover["moveOn"]
        if not isinstance(move_on, list) or not move_on:
            raise ConfigError(
                f"failover.moveOn must be a non-empty list drawn from "
                f"{list(FAILOVER_MOVE_ON)}, got {move_on!r}")
        bad = [r for r in move_on if r not in FAILOVER_MOVE_ON]
        if bad:
            raise ConfigError(
                f"failover.moveOn: unknown reason(s) {bad}; allowed are "
                f"{list(FAILOVER_MOVE_ON)}")
    if "finishLane" in failover:
        lane_id = failover["finishLane"]
        lane = lanes.get(lane_id)
        if lane is None:
            raise ConfigError(
                f"failover.finishLane: unknown lane {lane_id!r}")
        if lane["costClass"] != "local":
            raise ConfigError(
                f"failover.finishLane {lane_id!r} must be a local lane, "
                f"got costClass {lane['costClass']!r}")
        if not lane.get("enabled", True):
            raise ConfigError(
                f"failover.finishLane {lane_id!r} is disabled in config")

    return {
        "version": raw.get("version", SCHEMA_VERSION),
        "proxy": {"host": host, "port": port,
                  "enabled": bool(proxy.get("enabled", True))},
        "lanes": lanes,
        "rules": rules,
        "budgets": budgets,
        "failover": failover,
    }


def estimate_cost_usd(lane, input_tokens, output_tokens):
    """Known cost, or None when it cannot be proven.

    Local/free lanes cost an explicit 0. Paid/subscription lanes need
    both prices; a missing price means unknown, never invented.
    """
    if lane["costClass"] in ("local", "free"):
        return 0.0
    pin, pout = _num(lane.get("inputUsdPerMTok")), _num(lane.get("outputUsdPerMTok"))
    if pin is None or pout is None:
        return None
    return (input_tokens * pin + output_tokens * pout) / 1_000_000.0


def _lane_block_reason(lane, *, allow_paid, allow_included, allow_cloud, privacy,
                       proxy_up, spent_usd_today, spent_tokens_today, budgets,
                       est_input_tokens, est_output_tokens):
    """None if the lane may be tried, else a human-readable reason."""
    if not lane.get("enabled", True):
        return "disabled in config"
    if lane["termsStatus"] == "unverified":
        return "terms unverified; blocked until a human checks them"
    if privacy != "public" and not allow_cloud and not lane.get("privateOk", False):
        return ("cloud/external lane; blocked for private/unclassified work "
                "(pass --allow-cloud or --privacy public to opt in)")
    if lane["transport"] == "proxy" and not proxy_up:
        return "proxy down/disabled; direct fallback"
    if lane["costClass"] == "paid" and not allow_paid:
        return "paid lane; needs explicit --allow-paid"
    if lane["costClass"] == "subscription" and not allow_included:
        return "subscription/included lane; needs explicit selection"
    est = estimate_cost_usd(lane, est_input_tokens, est_output_tokens)
    # Subscription lanes have no marginal USD spend (quota is opaque,
    # logged as unknown cost); only paid lanes fail closed on price.
    if lane["costClass"] == "paid" and est is None \
            and budgets.get("perDayUsd") is not None:
        return "price unknown and a USD cap is set; fail closed"
    cap_day = _num(budgets.get("perDayUsd"))
    if cap_day is not None and est is not None and spent_usd_today + est > cap_day:
        return f"daily USD cap {cap_day} would be exceeded"
    cap_run = _num(budgets.get("perRunUsd"))
    if cap_run is not None and est is not None and est > cap_run:
        return f"per-run USD cap {cap_run} would be exceeded"
    cap_tok = _num(budgets.get("perDayTokens"))
    est_tok = est_input_tokens + est_output_tokens
    if cap_tok is not None and spent_tokens_today + est_tok > cap_tok:
        return f"daily token cap {int(cap_tok)} would be exceeded"
    cap_run_tok = _num(budgets.get("perRunTokens"))
    if cap_run_tok is not None and est_tok > cap_run_tok:
        return f"per-run token cap {int(cap_run_tok)} would be exceeded"
    return None


def lane_choice_path():
    """Where lane choices live; PI_LANE_CHOICE overrides the default."""
    return Path(os.environ.get(LANE_CHOICE_ENV)
                or DEFAULT_LANE_CHOICE).expanduser()


def read_lane_choices():
    """role -> lane id. A missing file changes nothing; a damaged file is
    ignored with a warning on stderr, never fatal."""
    path = lane_choice_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        print(f"warning: cannot read lane choice {path}: {exc}",
              file=sys.stderr)
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        print(f"warning: ignoring damaged lane choice file {path}",
              file=sys.stderr)
        return {}
    if not isinstance(data, dict):
        print(f"warning: ignoring damaged lane choice file {path}",
              file=sys.stderr)
        return {}
    return {str(k): str(v) for k, v in data.items()
            if isinstance(k, str) and isinstance(v, str) and v}


def write_lane_choices(choices):
    """Atomic (mkstemp + os.replace), mode 600. Returns the path."""
    path = lane_choice_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name,
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(choices, fh, sort_keys=True, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _rule_candidates(role, task=""):
    """Rule lookup order: ``role:task`` then ``role`` then ``default``."""
    return ([f"{role}:{task}"] if task else []) + [role, "default"]


def _ordered_lanes(config, lanes, lane_choice):
    """Move Brian's pick (route-04) to the front of this rule's list,
    adding it if the rule does not name it; unknown ids are ignored.
    The checks in plan_route still run, so a choice can never enable
    a disabled lane, paid use, or cloud use for private work."""
    ordered = list(lanes)
    if lane_choice and lane_choice in config["lanes"]:
        if lane_choice in ordered:
            ordered.remove(lane_choice)
        ordered.insert(0, lane_choice)
    return ordered


def plan_route(config, *, role="worker", task="", allow_paid=False,
               allow_included=False, allow_cloud=False, privacy=None,
               proxy_up=True, spent_usd_today=0.0, spent_tokens_today=0,
               est_input_tokens=0, est_output_tokens=0, lane_choice=None):
    """Ordered fallback chain for a role/task, with skip reasons.

    Rule lookup: ``role:task`` then ``role`` then ``default``. Lanes
    keep rule order (config authors write free first); blocked lanes
    are reported, not silently dropped.

    Privacy gate: defaults to ``config["failover"]["defaultPrivacy"]``
    (``"private"`` when omitted). Private/unclassified work is
    default-deny for any lane with ``privateOk: false`` (all cloud and
    external lanes, including ``opencode-free``) unless the caller
    opts in with ``allow_cloud=True`` or ``privacy="public"``.
    """
    if privacy is None:
        privacy = (config.get("failover") or {}).get("defaultPrivacy", "private")
    if privacy not in PRIVACY_LEVELS:
        raise ConfigError(
            f"privacy must be one of {PRIVACY_LEVELS}, got {privacy!r}")
    if os.environ.get(KILL_SWITCH_ENV) == "1" or not config["proxy"]["enabled"]:
        proxy_up = False
    rule_name = next(n for n in _rule_candidates(role, task)
                     if n in config["rules"])
    # A blocked choice lands in skipped with its reason below.
    lanes = _ordered_lanes(config, config["rules"][rule_name]["lanes"],
                           lane_choice)
    chain, skipped = [], []
    for lid in lanes:
        lane = config["lanes"][lid]
        reason = _lane_block_reason(
            lane, allow_paid=allow_paid, allow_included=allow_included,
            allow_cloud=allow_cloud, privacy=privacy, proxy_up=proxy_up,
            spent_usd_today=spent_usd_today,
            spent_tokens_today=spent_tokens_today, budgets=config["budgets"],
            est_input_tokens=est_input_tokens, est_output_tokens=est_output_tokens)
        if reason:
            skipped.append({"lane": lid, "reason": reason})
        else:
            chain.append(lid)
    return {"rule": rule_name, "role": role, "task": task, "privacy": privacy,
            "allowCloud": bool(allow_cloud), "proxyUp": proxy_up,
            "chain": chain, "skipped": skipped}


def execute_chain(config, plan, sender, *, log_path=None, agent="", task=""):
    """Try lanes in order via ``sender(lane) -> dict``.

    ``sender`` returns {ok, inputTokens, outputTokens, error?,
    proxyDown?}. A proxyDown failure skips every remaining proxy lane
    (direct fallback); other failures fall through to the next lane,
    which is how free -> paid escalation happens when allowed. Every
    attempt is appended to the cost log when ``log_path`` is given.
    """
    attempts = []
    proxy_dead = False
    for lid in plan["chain"]:
        lane = config["lanes"][lid]
        if proxy_dead and lane["transport"] == "proxy":
            attempts.append({"lane": lid, "outcome": "skipped-proxy-down"})
            continue
        try:
            result = sender(lane) or {}
        except Exception as exc:  # sender bugs must not kill fallback
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        in_tok = int(_num(result.get("inputTokens")) or 0)
        out_tok = int(_num(result.get("outputTokens")) or 0)
        cost = estimate_cost_usd(lane, in_tok, out_tok)
        outcome = "ok" if result.get("ok") else "failed"
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "agent": agent, "role": plan.get("role", ""), "task": task,
            "lane": lid, "provider": lane["provider"], "model": lane["model"],
            "classification": lane["costClass"], "transport": lane["transport"],
            "inputTokens": in_tok, "outputTokens": out_tok,
            "costUsd": cost, "costKnown": cost is not None,
            "outcome": outcome,
            "error": str(result.get("error") or "")[:300],
        }
        attempts.append({"lane": lid, "outcome": outcome, "entry": entry})
        if log_path:
            append_cost_log(log_path, entry)
        if result.get("ok"):
            return {"ok": True, "lane": lid, "attempts": attempts,
                    "result": result}
        if result.get("proxyDown"):
            proxy_dead = True
    return {"ok": False, "lane": None, "attempts": attempts, "result": None}


def append_cost_log(path, entry):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


def read_cost_log(path):
    path = Path(path).expanduser()
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def spend_summary(rows, *, day=None):
    """Today's (UTC) spend. Unknown-cost rows are counted, not priced."""
    day = day or datetime.now(timezone.utc).date().isoformat()
    usd, tokens, unknown, calls = 0.0, 0, 0, 0
    by_lane = {}
    for row in rows:
        if not str(row.get("timestamp") or "").startswith(day):
            continue
        calls += 1
        tokens += int(_num(row.get("inputTokens")) or 0) \
            + int(_num(row.get("outputTokens")) or 0)
        cost = _num(row.get("costUsd")) if row.get("costKnown") else None
        if cost is None:
            unknown += 1
        else:
            usd += cost
            by_lane[row.get("lane", "?")] = by_lane.get(row.get("lane", "?"), 0.0) + cost
    return {"day": day, "calls": calls, "spentUsd": round(usd, 6),
            "tokens": tokens, "unknownCostCalls": unknown, "byLaneUsd": by_lane}


def probe_proxy(config, timeout=2.0):
    """True if the loopback proxy answers. Never probes off-box."""
    host, port = config["proxy"]["host"], config["proxy"]["port"]
    if not _is_loopback(host):
        return False
    url = f"http://{host}:{port}/v1/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500  # 401/404 still proves something is listening
    except (urllib.error.URLError, OSError, ValueError):
        return False


def render_cliproxyapi_config(config):
    """CLIProxyAPI config.yaml template: loopback, API-key/local lanes only.

    Deliberately contains no OAuth login lanes and no key values: keys
    are referenced by env-var name for the operator to fill in locally,
    and the management panel stays off. Diff against the pinned
    release's config.example.yaml before first use (schema versions
    differ between releases).
    """
    lines = [
        "# Generated by swarm-history/cli_proxy.py render-config.",
        "# Localhost only. No subscription OAuth lanes (terms gate).",
        "# Fill key values locally from your env; never commit them.",
        f"host: \"{config['proxy']['host']}\"",
        f"port: {config['proxy']['port']}",
        "remote-management:",
        "  allow-remote: false",
        "  secret-key: \"\"  # empty disables the management panel",
        "api-keys:",
        "  - \"${PI_SWARM_PROXY_KEY}\"  # invent a long random local key",
        "auth-dir: \"~/.cli-proxy-api\"  # stays empty: no OAuth logins",
    ]
    compat = []
    for lane in config["lanes"].values():
        if lane["transport"] != "proxy" or not lane.get("enabled", True):
            continue
        lines.append(f"# lane {lane['id']}: {lane['provider']}/{lane['model']} "
                     f"({lane['costClass']}, {lane['authType']}, "
                     f"terms: {lane['termsStatus']})")
        if lane["authType"] == "api-key":
            lines.append(f"#   upstream key from env {lane['apiKeyEnv']} "
                         "(set in the provider's *-api-key section)")
        elif lane.get("upstream"):
            compat.append(lane)
    if compat:
        lines.append("openai-compatibility:")
        for lane in compat:
            lines.append(f"  - name: \"{lane['id']}\"")
            lines.append(f"    base-url: \"{lane['upstream']}\"")
            lines.append("    api-key-entries:")
            lines.append("      - api-key: \"local\"  # local service, no key")
            lines.append("    models:")
            lines.append(f"      - name: \"{lane['model']}\"")
            lines.append(f"        alias: \"{lane['id']}\"")
    lines += [
        "# NOT configured, on purpose:",
        "# - Claude / Antigravity / Gemini subscription OAuth: vendor",
        "#   terms prohibit proxying those logins; API-key lanes only.",
        "# - Devin: no custom endpoint exists; direct handoff only.",
        "# - Codex/ChatGPT subscription OAuth: terms unverified here;",
        "#   use an OpenAI API key lane instead.",
    ]
    return "\n".join(lines) + "\n"


def failover_report(config):
    """Read-only failover view: settings + each rule's chain, blocked lanes
    marked with their reason, a stored lane choice shown first in that
    rule's chain. Uses plan_route; dispatches nothing."""
    fo = config["failover"]
    lines = ["failover settings (validated and inspectable; routing "
             "behaviour is unchanged until the queue reads them):"]
    for key in FAILOVER_FIELDS:
        lines.append(f"  {key}: {fo.get(key)!r}" if key in fo
                     else f"  {key}: (unset)")
    choices = read_lane_choices()
    for name, rule in config["rules"].items():
        choice = choices.get(name)
        # The choice is passed on so a blocked pick still gets its reason.
        plan = plan_route(config, role=name, lane_choice=choice)
        blocked = {row["lane"]: row["reason"] for row in plan["skipped"]}
        parts = [lid if lid not in blocked else f"{lid} [blocked: {blocked[lid]}]"
                 for lid in _ordered_lanes(config, rule["lanes"], choice)]
        lines.append(f"rule {name}: " + " -> ".join(parts))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("lanes")
    sub.add_parser("terms")
    sub.add_parser("failover")
    sub.add_parser("render-config")
    plan_p = sub.add_parser("plan")
    plan_p.add_argument("--role", default="worker")
    plan_p.add_argument("--task", default="")
    plan_p.add_argument("--allow-paid", action="store_true")
    plan_p.add_argument("--allow-included", action="store_true")
    plan_p.add_argument("--allow-cloud", action="store_true",
                        help="opt in to cloud/external lanes for private/unclassified work")
    plan_p.add_argument("--privacy", choices=PRIVACY_LEVELS, default=None,
                        help="job privacy level (defaults to failover.defaultPrivacy, i.e. private)")
    plan_p.add_argument("--probe", action="store_true",
                        help="probe the loopback proxy before planning")
    plan_p.add_argument("--log", default=None,
                        help="cost log to read today's spend from")
    plan_p.add_argument("--est-input-tokens", type=int, default=0)
    plan_p.add_argument("--est-output-tokens", type=int, default=0)
    budget_p = sub.add_parser("budget")
    budget_p.add_argument("--log", required=True)
    choose_p = sub.add_parser(
        "choose", help="pick which AI is tried first for a role")
    choose_p.add_argument("lane")
    choose_p.add_argument("--role", required=True)
    sub.add_parser("choices", help="list each role's chosen and first lane")
    unchoose_p = sub.add_parser("unchoose", help="drop a role's choice")
    unchoose_p.add_argument("--role", required=True)
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.cmd == "check":
        print(f"ok: {len(config['lanes'])} lanes, {len(config['rules'])} rules, "
              f"proxy {config['proxy']['host']}:{config['proxy']['port']}")
    elif args.cmd == "lanes":
        for lane in config["lanes"].values():
            print(f"{lane['id']:<22} {lane['costClass']:<12} "
                  f"{lane['transport']:<6} {lane['authType']:<18} "
                  f"terms={lane['termsStatus']:<12} "
                  f"{'enabled' if lane.get('enabled', True) else 'DISABLED'} "
                  f"{lane['provider']}/{lane['model']}")
    elif args.cmd == "terms":
        for lane in config["lanes"].values():
            print(f"{lane['id']:<22} {lane['termsStatus']:<12} "
                  f"{lane.get('termsNote', '')}")
    elif args.cmd == "failover":
        print(failover_report(config))
    elif args.cmd == "render-config":
        print(render_cliproxyapi_config(config), end="")
    elif args.cmd == "budget":
        summary = spend_summary(read_cost_log(args.log))
        summary["caps"] = config["budgets"]
        print(json.dumps(summary, indent=2, sort_keys=True))
    elif args.cmd == "choose":
        if args.role not in config["rules"]:
            print(f"unknown role {args.role!r}; known roles are "
                  f"{sorted(config['rules'])}", file=sys.stderr)
            return 2
        if args.lane not in config["lanes"]:
            print(f"unknown lane {args.lane!r}; see the 'lanes' command",
                  file=sys.stderr)
            return 2
        choices = read_lane_choices()
        choices[args.role] = args.lane
        path = write_lane_choices(choices)
        plan = plan_route(config, role=args.role, lane_choice=args.lane)
        if args.lane in plan["chain"]:
            print(f"ok: role {args.role} will try {args.lane} first "
                  f"(stored in {path})")
        else:
            reason = next((row["reason"] for row in plan["skipped"]
                           if row["lane"] == args.lane), "blocked")
            print(f"saved for role {args.role}, but {args.lane} would not "
                  f"be used now: {reason}")
    elif args.cmd == "choices":
        choices = read_lane_choices()
        for name in sorted(config["rules"]):
            chosen = choices.get(name)
            plan = plan_route(config, role=name, lane_choice=chosen)
            first = plan["chain"][0] if plan["chain"] else "(none allowed)"
            print(f"{name}: chosen={chosen or '(none)'} first-tried={first}")
    elif args.cmd == "unchoose":
        if args.role not in config["rules"]:
            print(f"unknown role {args.role!r}; known roles are "
                  f"{sorted(config['rules'])}", file=sys.stderr)
            return 2
        choices = read_lane_choices()
        had = choices.pop(args.role, None) is not None
        if had:
            write_lane_choices(choices)
        print(f"ok: removed the choice for role {args.role!r}" if had else
              f"no choice was stored for role {args.role!r}")
    elif args.cmd == "plan":
        spent_usd, spent_tokens = 0.0, 0
        if args.log:
            summary = spend_summary(read_cost_log(args.log))
            spent_usd, spent_tokens = summary["spentUsd"], summary["tokens"]
            if summary["unknownCostCalls"]:
                print("warning: unknown-cost calls today; USD cap is a "
                      "lower bound", file=sys.stderr)
        # Apply the stored lane choice for the rule this plan will use.
        choices = read_lane_choices()
        rule_name = next(n for n in _rule_candidates(args.role, args.task)
                         if n in config["rules"])
        plan = plan_route(
            config, role=args.role, task=args.task,
            allow_paid=args.allow_paid, allow_included=args.allow_included,
            allow_cloud=args.allow_cloud, privacy=args.privacy,
            proxy_up=probe_proxy(config) if args.probe else True,
            spent_usd_today=spent_usd, spent_tokens_today=spent_tokens,
            est_input_tokens=args.est_input_tokens,
            est_output_tokens=args.est_output_tokens,
            lane_choice=choices.get(rule_name))
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0 if plan["chain"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
