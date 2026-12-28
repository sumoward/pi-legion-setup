"""Deterministic build-gate checks: the architect design and arena verdicts.

The architect states boundaries, interfaces and failure modes before any
build; the arena then judges competing approaches against those same
criteria and records why every loser lost. Parsing is strict on purpose:
a gate that cannot be verified does not pass.
"""

import json

DESIGN_SECTIONS = ("boundaries", "interfaces", "failureModes")


def _string_list(value, section):
    if not isinstance(value, list) or not value:
        raise ValueError(f"design {section} must be a non-empty list")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"design {section} must contain non-empty strings")
    return [item.strip() for item in value]


def validate_design(design):
    """Return only the three required sections, or raise ValueError."""
    if not isinstance(design, dict):
        raise ValueError("design must be a JSON object")
    result = {}
    for section in DESIGN_SECTIONS:
        if section not in design:
            raise ValueError(f"design is missing {section}")
        result[section] = _string_list(design[section], section)
    return result


def validate_approaches(approaches):
    """Return normalized approaches (name + summary), or raise ValueError."""
    if not isinstance(approaches, list):
        raise ValueError("arena requires a JSON array of approaches")
    if len(approaches) < 2:
        raise ValueError("arena requires at least two competing approaches")
    names, result = set(), []
    for approach in approaches:
        if not isinstance(approach, dict):
            raise ValueError("each approach must be a JSON object")
        name = approach.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("each approach needs a non-empty name")
        name = name.strip()
        if name in names:
            raise ValueError("approach names must be unique")
        names.add(name)
        summary = approach.get("summary", "")
        if not isinstance(summary, str):
            raise ValueError("approach summary must be a string")
        result.append({"name": name, "summary": summary.strip()})
    return result


def architect_prompt(instructions):
    return (f"{instructions}\n\n"
            "You are the architect. State the design before any build: what is inside the "
            "boundaries, which interfaces exist, and which failure modes must be guarded. "
            'End your reply with a single-line JSON object on its own last line: '
            '{"boundaries": [...], "interfaces": [...], "failureModes": [...]}, each a '
            "non-empty array of short strings. Do not edit files.\n")


def arena_prompt(instructions, design, approaches):
    criteria = "; ".join(item for section in DESIGN_SECTIONS for item in design[section])
    listed = "\n".join(f"- {approach['name']}: {approach['summary']}" for approach in approaches)
    return (f"{instructions}\n\n"
            f"Judge every competing approach against the same criteria:\n{criteria}\n\n"
            f"Approaches:\n{listed}\n\n"
            "End your reply with 'ARENA: WIN <name>' on its own line, then one "
            "'LOST <name>: <reason>' line for every other approach explaining why it lost "
            "against these criteria. Do not edit files.\n")


def final_assistant_text(log):
    """The last stopped assistant message text in a runner JSONL log ('' if none)."""
    last = ""
    for line in log.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "message_end":
            continue
        message = event.get("message", {})
        if isinstance(message, dict) and message.get("role") == "assistant" and message.get("stopReason") == "stop":
            content = message.get("content")
            last = "\n".join(item["text"] for item in content if isinstance(item, dict)
                             and item.get("type") == "text" and isinstance(item.get("text"), str)).strip() \
                if isinstance(content, list) else ""
    return last


def design_from_log(log):
    """The architect design stated in the log, or None when unverifiable."""
    lines = [line for line in final_assistant_text(log).splitlines() if line.strip()]
    if not lines:
        return None
    try:
        return validate_design(json.loads(lines[-1]))
    except ValueError:
        return None


def arena_verdict(text, names):
    """Parse the arena verdict convention; raise ValueError when unverifiable."""
    winner = None
    losers = {}
    longest_names = sorted(names, key=len, reverse=True)
    for line in (line.strip() for line in text.splitlines()):
        if line.startswith("ARENA: WIN "):
            name = line[len("ARENA: WIN "):].strip()
            if winner is not None or name not in names:
                raise ValueError("arena winner must be a proposed name, named once")
            winner = name
        elif line.startswith("LOST "):
            rest = line[len("LOST "):].strip()
            for candidate in longest_names:
                if rest.startswith(candidate):
                    suffix = rest[len(candidate):].lstrip()
                    if suffix.startswith(":"):
                        name, separator, reason = candidate, ":", suffix[1:]
                        break
            else:
                name, separator, reason = rest.partition(":")
                name = name.strip()
            if not separator or not reason.strip():
                raise ValueError("every loser needs a reason")
            if name not in names or name == winner or name in losers:
                raise ValueError("LOST lines must name distinct proposed losers")
            losers[name] = reason.strip()
        elif line and (winner is not None or losers):
            raise ValueError("arena verdict must be the final block, with no intervening or trailing prose")
    if winner is None:
        raise ValueError("arena verdict must end with ARENA: WIN <name>")
    if winner in losers:
        raise ValueError("LOST lines must name distinct proposed losers")
    missing = [name for name in names if name != winner and name not in losers]
    if missing:
        raise ValueError("every losing approach needs a recorded reason: " + ", ".join(missing))
    return {"winner": winner,
            "losers": [{"name": name, "reason": losers[name]} for name in names if name != winner]}