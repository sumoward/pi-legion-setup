"""Plan gate: no job is dispatched until it states how, why and the sharpened task.

A plan carries the rationale (why), the approach (how), what a passing run
looks like (successCriteria), what is out of scope (nonGoals), what the work
reads (inputs), when to stop (stopConditions) and what is taken as given
(assumptions). The gate checks that every field is stated; it cannot judge
whether the plan is good.

Used by the queue supervisor (`supervisor/pi_supervisor.py`) and the
structured job wall (`wsl/pi-swarm.sh job-init`), which also put the plan in
the model's prompt.
"""

import json
import sys


# field -> True for a list of nonempty strings, False for a nonempty string
PLAN_FIELDS = {
    "why": False,
    "how": False,
    "successCriteria": True,
    "nonGoals": True,
    "inputs": True,
    "stopConditions": True,
    "assumptions": True,
}


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def plan_gate_errors(plan):
    """Return a list naming every missing or malformed plan field (empty = pass)."""
    if not isinstance(plan, dict):
        return ["plan is missing: provide a JSON object with " + ", ".join(PLAN_FIELDS)]
    errors = []
    for name, is_list in PLAN_FIELDS.items():
        value = plan.get(name)
        if is_list:
            if not isinstance(value, list) or not value or not all(_is_text(item) for item in value):
                errors.append(f"plan.{name} must be a nonempty array of nonempty strings")
        elif not _is_text(value):
            errors.append(f"plan.{name} must be a nonempty string")
    return errors


def gate_message(errors):
    return "plan gate rejected job: " + "; ".join(errors)


def format_plan(plan):
    """Render a plan for a model prompt; empty for jobs that predate the gate."""
    if not isinstance(plan, dict):
        return ""
    lines = ["Plan:"]
    for name, is_list in PLAN_FIELDS.items():
        value = plan.get(name)
        if not value:
            continue
        if is_list:
            lines.append(f"{name}:")
            lines += [f"- {item}" for item in value]
        else:
            lines.append(f"{name}: {value}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    """Validate a plan file and print the validated JSON."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: pi_plan_gate.py <plan-json-file>", file=sys.stderr)
        return 2
    try:
        with open(args[0], encoding="utf-8-sig") as handle:
            plan = json.load(handle)
    except (OSError, ValueError) as error:
        print(f"plan gate: cannot read plan file {args[0]}: {error}", file=sys.stderr)
        return 2
    errors = plan_gate_errors(plan)
    if errors:
        print(gate_message(errors), file=sys.stderr)
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
