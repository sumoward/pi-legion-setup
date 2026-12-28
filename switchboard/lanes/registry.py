"""Lane file loader and doctor (SB-06; see switchboard/CONTRACT.md).

Lanes are declared in ``config/switchboard-lanes.json`` so adding the
next AI is one entry in a file::

    {"version": 1, "allow_paid": false, "lanes": [
      {"id": "pi", "name": "Pi", "adapter": "pi_queue",
       "command": "python3 supervisor/pi_supervisor.py",
       "url": null, "voice": "pi", "live": false,
       "cost_class": "free", "private_ok": true, "enabled": true}
    ]}

Each entry carries ``id``, spoken ``name`` (``spoken_name`` is also
accepted), ``adapter``, ``command`` or ``url``, ``voice``, ``live``,
``cost_class`` (``cost`` also accepted), ``private_ok`` and
``enabled``.  ``command`` may be a string (split shell-style) or a
list of strings; adapters always receive it as a list.  Any further
keys (a blackboard lane's folders, an ACP lane's allowed permission
kinds, a local model's name, ...) are kept on the config and handed
to the adapter constructor when it declares a parameter of that name,
or as ``config`` when it declares that.

Rules enforced here:

- An unknown adapter, a duplicate id or a duplicate spoken name is
  refused on load, with the offending entry named.
- An adapter module is imported only when its lane is enabled (and
  not held back by the paid rule), so a disabled lane costs nothing
  and cannot break startup.
- A lane whose adapter module does not exist yet is reported as
  "not built yet" instead of crashing: the doctor prints that, and
  :func:`load_lanes` gives it a placeholder lane whose health says
  so and whose dispatch refuses.
- Paid lanes are off unless ``allow_paid`` is set, either at the top
  of the lane file or on the entry itself (an entry value wins over
  the file value).  An off paid lane is not imported, not returned
  by :func:`load_lanes`, and the doctor says why.

``python3 -m switchboard.lanes.registry doctor`` prints one plain
line per lane, in file order.  Health checks run in parallel daemon
threads under one deadline (5 seconds by default, never more than
9), so the doctor finishes inside 10 seconds even if a lane hangs.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import re
import shlex
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from .base import COST_CLASSES, Health, Lane, LaneError

# Adapter name -> module that provides it.  Modules for adapters that
# have not been built yet simply do not exist; that is reported, not
# an error.
ADAPTERS = {
    "fake": "switchboard.lanes.fake",
    "pi_queue": "switchboard.lanes.pi_queue",
    "local_chat": "switchboard.lanes.local_chat",
    "acp": "switchboard.lanes.acp",
    "blackboard": "switchboard.lanes.blackboard",
    "devin": "switchboard.lanes.devin",
}

DEFAULT_CONFIG_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "switchboard-lanes.json"
)

DEFAULT_DOCTOR_TIMEOUT = 5.0
MAX_DOCTOR_TIMEOUT = 9.0

_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_KNOWN_KEYS = {
    "id", "name", "spoken_name", "adapter", "command", "url", "voice",
    "live", "cost_class", "cost", "private_ok", "enabled", "allow_paid",
}


class RegistryError(ValueError):
    """The lane file is invalid; the message names the entry at fault."""


@dataclass(frozen=True)
class LaneConfig:
    """One validated entry from the lane file."""

    id: str
    name: str
    adapter: str
    command: tuple[str, ...] | None = None
    url: str | None = None
    voice: str = ""
    live: bool = False
    cost_class: str = "free"
    private_ok: bool = False
    enabled: bool = False
    allow_paid: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)
    raw: Mapping[str, Any] = field(default_factory=dict)

    @property
    def spoken_name(self) -> str:
        return self.name

    @property
    def cost(self) -> str:
        return self.cost_class

    @property
    def paid_blocked(self) -> bool:
        """A paid lane with no ``allow_paid``: off, whatever enabled says."""
        return self.cost_class == "paid" and not self.allow_paid


class UnavailableLane(Lane):
    """Placeholder for an enabled lane that cannot be built (yet).

    Health reports the reason, dispatch and converse refuse with it,
    and poll reports ``unknown`` through the base class: it never
    pretends work happened.
    """

    def __init__(self, config: LaneConfig, reason: str) -> None:
        super().__init__(
            config.id,
            config.name,
            live=config.live,
            cost_class=config.cost_class,
            private_ok=config.private_ok,
            allow_paid=config.allow_paid,
        )
        self.reason = reason
        self.voice = config.voice
        self.command = list(config.command) if config.command else None
        self.url = config.url
        self.config = dict(config.raw)

    def _check_health(self) -> Health:
        return Health(False, self.reason)

    def _dispatch(self, task: Any) -> str:
        raise LaneError(f"{self.name}: {self.reason}")

    def _converse(self, session: Any, text: str):  # type: ignore[override]
        raise LaneError(f"{self.name}: {self.reason}")


class NotBuiltLane(UnavailableLane):
    """An enabled lane whose adapter module does not exist yet."""

    def __init__(self, config: LaneConfig) -> None:
        super().__init__(config, "not built yet")


# -- loading and validation ----------------------------------------------


def _label(entry: Any, index: int) -> str:
    if isinstance(entry, Mapping):
        lane_id = entry.get("id")
        name = entry.get("name") or entry.get("spoken_name")
        if lane_id and name:
            return f"lane {lane_id!r} ({name})"
        if lane_id:
            return f"lane {lane_id!r}"
        if name:
            return f"lane entry {index} ({name})"
    return f"lane entry {index}"


def _bool_field(entry: Mapping, key: str, default: bool, label: str) -> bool:
    value = entry.get(key, default)
    if not isinstance(value, bool):
        raise RegistryError(f"{label}: {key} must be true or false, got {value!r}")
    return value


def _str_field(entry: Mapping, key: str, label: str) -> str | None:
    value = entry.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\n" in value:
        raise RegistryError(f"{label}: {key} must be a non-empty string, got {value!r}")
    return value.strip()


def _command_field(entry: Mapping, label: str) -> tuple[str, ...] | None:
    value = entry.get("command")
    if value is None:
        return None
    if isinstance(value, str):
        try:
            parts = shlex.split(value)
        except ValueError as exc:
            raise RegistryError(f"{label}: command is not parseable: {exc}") from exc
    elif isinstance(value, (list, tuple)):
        parts = list(value)
        if not all(isinstance(part, str) and part for part in parts):
            raise RegistryError(
                f"{label}: command list must hold non-empty strings, got {value!r}"
            )
    else:
        raise RegistryError(
            f"{label}: command must be a string or a list of strings, got {value!r}"
        )
    if not parts:
        raise RegistryError(f"{label}: command must not be empty")
    return tuple(parts)


def _parse_entry(entry: Any, index: int, file_allow_paid: bool) -> LaneConfig:
    label = _label(entry, index)
    if not isinstance(entry, Mapping):
        raise RegistryError(f"{label}: entry must be an object, got {entry!r}")

    lane_id = entry.get("id")
    if not isinstance(lane_id, str) or not _ID_RE.match(lane_id):
        raise RegistryError(
            f"{label}: id must be lowercase letters, digits, '-' or '_', "
            f"starting with a letter, got {lane_id!r}"
        )

    name = entry.get("name")
    spoken = entry.get("spoken_name")
    if name is not None and spoken is not None and name != spoken:
        raise RegistryError(f"{label}: name {name!r} and spoken_name {spoken!r} differ")
    name = name if name is not None else spoken
    if not isinstance(name, str) or not name.strip() or "\n" in name:
        raise RegistryError(f"{label}: spoken name must be a non-empty string, got {name!r}")
    name = name.strip()

    adapter = entry.get("adapter")
    if adapter not in ADAPTERS:
        raise RegistryError(
            f"{label}: unknown adapter {adapter!r} "
            f"(known adapters: {', '.join(sorted(ADAPTERS))})"
        )

    cost_class = entry.get("cost_class", entry.get("cost", "free"))
    if "cost_class" in entry and "cost" in entry and entry["cost_class"] != entry["cost"]:
        raise RegistryError(
            f"{label}: cost_class {entry['cost_class']!r} and cost {entry['cost']!r} differ"
        )
    if cost_class not in COST_CLASSES:
        raise RegistryError(
            f"{label}: cost_class must be one of {COST_CLASSES}, got {cost_class!r}"
        )

    if "allow_paid" in entry:
        allow_paid = _bool_field(entry, "allow_paid", False, label)
    else:
        allow_paid = file_allow_paid

    voice = _str_field(entry, "voice", label) or lane_id
    extra = {key: value for key, value in entry.items() if key not in _KNOWN_KEYS}

    return LaneConfig(
        id=lane_id,
        name=name,
        adapter=adapter,
        command=_command_field(entry, label),
        url=_str_field(entry, "url", label),
        voice=voice,
        live=_bool_field(entry, "live", False, label),
        cost_class=cost_class,
        private_ok=_bool_field(entry, "private_ok", False, label),
        enabled=_bool_field(entry, "enabled", False, label),
        allow_paid=allow_paid,
        extra=dict(extra),
        raw=dict(entry),
    )


def load_config(path: str | Path | None = None) -> list[LaneConfig]:
    """Read and validate the lane file.  Imports no adapter.

    Accepts ``{"lanes": [...], "allow_paid": bool}`` or a bare list of
    entries.  Raises :class:`RegistryError` naming the entry at fault
    for an unknown adapter, a duplicate id or spoken name, or any
    malformed field.
    """
    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RegistryError(f"cannot read lane file {config_path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RegistryError(f"lane file {config_path} is not valid JSON: {exc}") from exc

    if isinstance(data, list):
        entries, file_allow_paid = data, False
    elif isinstance(data, Mapping):
        entries = data.get("lanes")
        if not isinstance(entries, list):
            raise RegistryError(f"lane file {config_path}: 'lanes' must be a list")
        file_allow_paid = data.get("allow_paid", False)
        if not isinstance(file_allow_paid, bool):
            raise RegistryError(
                f"lane file {config_path}: allow_paid must be true or false, "
                f"got {file_allow_paid!r}"
            )
    else:
        raise RegistryError(
            f"lane file {config_path}: expected an object with 'lanes' or a list"
        )

    configs: list[LaneConfig] = []
    by_id: dict[str, LaneConfig] = {}
    by_name: dict[str, LaneConfig] = {}
    for index, entry in enumerate(entries):
        config = _parse_entry(entry, index, file_allow_paid)
        label = _label(entry, index)
        if config.id in by_id:
            raise RegistryError(
                f"{label}: duplicate lane id {config.id!r} "
                f"(already used by {by_id[config.id].name})"
            )
        name_key = config.name.casefold()
        if name_key in by_name:
            raise RegistryError(
                f"{label}: duplicate spoken name {config.name!r} "
                f"(already used by lane {by_name[name_key].id!r})"
            )
        by_id[config.id] = config
        by_name[name_key] = config
        configs.append(config)
    return configs


# -- building lanes --------------------------------------------------------


def _module_exists(adapter: str) -> bool:
    """True if the adapter's module is there, without importing it."""
    try:
        return importlib.util.find_spec(ADAPTERS[adapter]) is not None
    except (ImportError, ValueError):
        return False


# Preferred lane class names per adapter; a module with exactly one
# Lane subclass of its own is used even if its name is not listed.
_CLASS_CANDIDATES = {
    "pi_queue": ("PiQueueLane", "PiLane", "QueueLane"),
    "local_chat": ("LocalChatLane", "QwenLane", "LocalLane"),
    "acp": ("AcpLane", "ACPLane", "AgentClientProtocolLane"),
    "blackboard": ("BlackboardLane", "SharedDriveLane"),
    "devin": ("DevinLane", "PaulLane"),
}


def _adapter_class(module: Any, config: LaneConfig) -> Any:
    """The Lane subclass (or factory) an adapter module provides."""
    if config.adapter == "fake":
        from .fake import FakeTalkLane, FakeWorkLane

        return FakeTalkLane if config.live else FakeWorkLane
    for name in _CLASS_CANDIDATES.get(config.adapter, ()):
        candidate = getattr(module, name, None)
        if isinstance(candidate, type) and issubclass(candidate, Lane):
            return candidate
    own = [
        value
        for value in vars(module).values()
        if isinstance(value, type)
        and issubclass(value, Lane)
        and value is not Lane
        and value.__module__ == module.__name__
    ]
    if len(own) == 1:
        return own[0]
    for factory_name in ("create_lane", "build_lane"):
        factory = getattr(module, factory_name, None)
        if callable(factory):
            return factory
    if own:
        names = ", ".join(sorted(cls.__name__ for cls in own))
        raise LaneError(f"adapter module {module.__name__} has several lane classes ({names})")
    raise LaneError(f"adapter module {module.__name__} defines no lane class")


def _construct(factory: Any, config: LaneConfig) -> Lane:
    """Call an adapter constructor with the config values it declares.

    Only declared parameter names are passed, so a constructor taking
    just the base lane fields is not fed ``command``/``url``/extras it
    would reject; one declaring ``command``, ``config``, ``target``
    and so on receives them.
    """
    values: dict[str, Any] = {
        "id": config.id,
        "name": config.name,
        "spoken_name": config.name,
        "live": config.live,
        "cost_class": config.cost_class,
        "cost": config.cost_class,
        "private_ok": config.private_ok,
        "allow_paid": config.allow_paid,
        "command": list(config.command) if config.command else None,
        "url": config.url,
        "voice": config.voice,
        "adapter": config.adapter,
        "config": dict(config.raw),
        "entry": dict(config.raw),
        "options": dict(config.extra),
    }
    values.update(config.extra)
    try:
        parameters = {
            name
            for name, parameter in inspect.signature(factory).parameters.items()
            if parameter.kind
            not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        }
    except (TypeError, ValueError):
        parameters = set()
    kwargs = {key: value for key, value in values.items() if key in parameters}
    if not kwargs and not parameters:
        kwargs = {
            key: values[key]
            for key in ("id", "name", "live", "cost_class", "private_ok", "allow_paid")
        }
    lane = factory(**kwargs)
    if not isinstance(lane, Lane):
        raise LaneError(f"adapter for {config.name} did not return a Lane")
    # The lane file is the source of truth for identity and policy,
    # whatever the constructor defaulted or ignored.
    lane.id = config.id
    lane.name = config.name
    lane.live = config.live
    lane.cost_class = config.cost_class
    lane.private_ok = config.private_ok
    lane.allow_paid = config.allow_paid
    lane.voice = config.voice  # type: ignore[attr-defined]
    lane.command = list(config.command) if config.command else None  # type: ignore[attr-defined]
    lane.url = config.url  # type: ignore[attr-defined]
    lane.config = dict(config.raw)  # type: ignore[attr-defined]
    return lane


def _build_lane(config: LaneConfig) -> Lane:
    """Build one enabled lane; a placeholder instead of raising."""
    if not _module_exists(config.adapter):
        return NotBuiltLane(config)
    module_name = ADAPTERS[config.adapter]
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name == module_name or (exc.name or "").startswith(module_name + "."):
            return NotBuiltLane(config)
        return UnavailableLane(config, f"adapter failed to load: {exc}")
    except Exception as exc:  # a broken adapter is a health result
        return UnavailableLane(config, f"adapter failed to load: {exc}")
    try:
        return _construct(_adapter_class(module, config), config)
    except Exception as exc:
        return UnavailableLane(config, f"could not start: {exc}")


def _resolve_configs(
    path: str | Path | None, configs: Sequence[LaneConfig] | None
) -> list[LaneConfig]:
    if path is not None and configs is not None:
        raise RegistryError("give a lane file path or configs, not both")
    return list(configs) if configs is not None else load_config(path)


def load_lanes(
    path: str | Path | None = None,
    *,
    configs: Sequence[LaneConfig] | None = None,
) -> dict[str, Lane]:
    """Enabled lanes by id, ready to hand to the switchboard core.

    Disabled lanes and paid lanes without ``allow_paid`` are left out
    (and their adapters are never imported).  An enabled lane whose
    adapter is not built yet, or fails to start, is present as a
    placeholder whose health and dispatch say why.
    """
    lanes: dict[str, Lane] = {}
    for config in _resolve_configs(path, configs):
        if not config.enabled or config.paid_blocked:
            continue
        lanes[config.id] = _build_lane(config)
    return lanes


# -- doctor ----------------------------------------------------------------


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _doctor_line(config: LaneConfig, status: str, detail: str = "") -> str:
    line = f"{config.id} ({config.name}): {status}"
    detail = _one_line(detail)
    if detail and detail != status:
        line = f"{line} - {detail}"
    return line


def _health_line(config: LaneConfig, lane: Lane) -> str:
    try:
        health = lane.health()
    except Exception as exc:  # base Lane.health never raises; a stub might
        return _doctor_line(config, "unavailable", f"health check failed: {exc}")
    if isinstance(lane, NotBuiltLane):
        return _doctor_line(config, "not built yet")
    if health.ok:
        return _doctor_line(config, "ok", health.detail)
    return _doctor_line(config, "unavailable", health.detail or "not available")


def doctor(
    path: str | Path | None = None,
    *,
    timeout: float = DEFAULT_DOCTOR_TIMEOUT,
    configs: Sequence[LaneConfig] | None = None,
    lanes: Mapping[str, Lane] | None = None,
) -> list[str]:
    """One plain line per lane, in lane-file order.

    Enabled lanes are built and health-checked in parallel daemon
    threads under a single deadline (``timeout`` seconds, clamped to
    at most 9), so a hanging lane reports a timeout instead of
    hanging the doctor.  ``lanes`` may supply already-built lanes by
    id, which are health-checked instead of building new ones.
    """
    resolved = _resolve_configs(path, configs)
    deadline_seconds = min(max(float(timeout), 0.0), MAX_DOCTOR_TIMEOUT)
    lines: dict[int, str] = {}
    workers: list[tuple[int, LaneConfig, threading.Thread]] = []

    for index, config in enumerate(resolved):
        supplied = lanes.get(config.id) if lanes else None
        if supplied is None and not _module_exists(config.adapter):
            lines[index] = _doctor_line(config, "not built yet")
        elif not config.enabled:
            lines[index] = _doctor_line(config, "off", "disabled")
        elif config.paid_blocked:
            lines[index] = _doctor_line(
                config, "off", "paid lane and allow_paid is not set"
            )
        else:
            def run(index: int = index, config: LaneConfig = config,
                    supplied: Lane | None = supplied) -> None:
                lane = supplied if supplied is not None else _build_lane(config)
                lines[index] = _health_line(config, lane)

            thread = threading.Thread(
                target=run, name=f"doctor-{config.id}", daemon=True
            )
            workers.append((index, config, thread))

    deadline = time.monotonic() + deadline_seconds
    for _, _, thread in workers:
        thread.start()
    for index, config, thread in workers:
        thread.join(max(0.0, deadline - time.monotonic()))
        if index not in lines:
            lines[index] = _doctor_line(
                config, "unavailable", "health check timed out"
            )
    return [lines[index] for index in range(len(resolved))]


def main(argv: Sequence[str] | None = None) -> int:
    """``doctor [--config PATH] [--timeout SECONDS]``; 0 if reported."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "doctor":
        print(
            "usage: python3 -m switchboard.lanes.registry doctor "
            "[--config PATH] [--timeout SECONDS]",
            file=sys.stderr,
        )
        return 2
    args = args[1:]
    path: str | None = None
    timeout = DEFAULT_DOCTOR_TIMEOUT
    while args:
        flag = args.pop(0)
        if flag == "--config" and args:
            path = args.pop(0)
        elif flag == "--timeout" and args:
            try:
                timeout = float(args.pop(0))
            except ValueError:
                print("--timeout needs a number of seconds", file=sys.stderr)
                return 2
            if timeout <= 0:
                print("--timeout must be positive", file=sys.stderr)
                return 2
        else:
            print(f"unknown argument: {flag}", file=sys.stderr)
            return 2
    try:
        lines = doctor(path, timeout=timeout)
    except RegistryError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
