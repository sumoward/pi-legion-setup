"""Plan gate: a job must state why, how, success, non-goals, inputs, stops and assumptions.

Shared by the supervisor queue (submit and claim) and the structured job wall
(job-init and dispatch) so no job is dispatched without a complete recorded plan.
"""

import json
import sys


# Required plan fields and what each must hold, in reporting order.
PLAN_FIELDS = {
    "why": "a nonempty string stating why the job exists",
    "how": "a nonempty string stating how the work will be done",
    "successCriteria": "a nonempty list of testable success criteria",
    "nonGoals": "a nonempty list of things the job will not do",
    "inputs": "a nonempty list of inputs the job needs",
    "stopConditions": "a nonempty list of conditions that stop the job",
    "assumptions": "a nonempty list of recorded assumptions",
}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _items(value):
    return isinstance(value, list) and bool(value) and all(_text(item) for item in value)


def plan_gate_errors(plan):
    """Return a clear message for every required plan field missing or malformed."""
    if not isinstance(plan, dict):
        return ["plan must be an object with: " + ", ".join(PLAN_FIELDS)]
    errors = []
    for name, requirement in PLAN_FIELDS.items():
        value = plan.get(name)
        kind = _text if name in ("why", "how") else _items
        if not kind(value):
            errors.append(f"plan.{name} requires {requirement}")
    return errors


def gate_message(errors):
    return "plan gate rejected job: " + "; ".join(errors)


def main(argv):
    if len(argv) != 2:
        print("usage: pi_plan_gate.py <plan-json-file>", file=sys.stderr)
        return 2
    try:
        with open(argv[1], encoding="utf-8") as plan_file:
            plan = json.load(plan_file)
    except (OSError, ValueError) as exc:
        print(f"plan gate: cannot read plan file {argv[1]!r}: {exc}", file=sys.stderr)
        return 2
    errors = plan_gate_errors(plan)
    if errors:
        print(gate_message(errors), file=sys.stderr)
        return 1
    print("plan gate: plan is complete")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))