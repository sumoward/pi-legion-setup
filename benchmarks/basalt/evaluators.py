"""Tool-call schema + silent argument corruption evaluator and patch verifier."""

from __future__ import annotations

import ast
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any

SAFE_PATCH_IMPORTS = frozenset(
    {
        "collections",
        "dataclasses",
        "enum",
        "functools",
        "ipaddress",
        "itertools",
        "json",
        "math",
        "re",
        "typing",
    }
)
BLOCKED_PATCH_CALLS = frozenset(
    {"__import__", "breakpoint", "compile", "eval", "exec", "getattr", "globals", "locals", "open", "vars"}
)


@dataclass
class ToolEvalResult:
    valid: bool
    schema_valid: bool
    silent_arg_corruption: bool
    reason: str
    parsed_arguments: dict[str, Any] | None = None


def _matches_json_type(value: Any, expected_type: str) -> bool:
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return True


def _values_strictly_equal(actual: Any, expected: Any) -> bool:
    """Strict equality that distinguishes bool from int (True != 1)."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        if set(actual.keys()) != set(expected.keys()):
            return False
        return all(_values_strictly_equal(actual[k], expected[k]) for k in expected)
    if isinstance(expected, list):
        if len(actual) != len(expected):
            return False
        return all(_values_strictly_equal(a, b) for a, b in zip(actual, expected))
    return actual == expected


def _validate_single_tool_call(
    call: Any,
    tool_def: dict[str, Any],
    expected_tool: dict[str, Any],
) -> ToolEvalResult:
    """Validate one tool call payload for schema compliance and silent argument corruption."""
    fn = call.get("function") if isinstance(call, dict) else None
    if not isinstance(fn, dict):
        return ToolEvalResult(False, False, False, "missing function payload")

    expected_name = expected_tool["name"]
    actual_name = fn.get("name")
    if actual_name != expected_name:
        return ToolEvalResult(
            False, False, False, f"wrong tool name: got {actual_name!r}, expected {expected_name!r}"
        )

    raw_args = fn.get("arguments")
    if isinstance(raw_args, dict):
        parsed = raw_args
    elif isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            return ToolEvalResult(False, False, False, f"invalid JSON arguments: {exc}")
    else:
        return ToolEvalResult(False, False, False, "arguments missing or non-JSON")

    if not isinstance(parsed, dict):
        return ToolEvalResult(False, False, False, "arguments must be a JSON object")

    params_schema = (tool_def.get("function") or {}).get("parameters") or {}
    props = params_schema.get("properties") or {}
    required = params_schema.get("required") or []
    allow_additional = params_schema.get("additionalProperties", True)

    for req_key in required:
        if req_key not in parsed:
            return ToolEvalResult(False, False, False, f"missing required field {req_key!r}", parsed)

    if allow_additional is False:
        extra = set(parsed.keys()) - set(props.keys())
        if extra:
            return ToolEvalResult(
                False, False, False, f"unexpected properties: {sorted(extra)}", parsed
            )

    for key, val in parsed.items():
        prop_schema = props.get(key)
        if prop_schema and "type" in prop_schema:
            if not _matches_json_type(val, prop_schema["type"]):
                return ToolEvalResult(
                    False,
                    False,
                    False,
                    f"field {key!r} has wrong type: expected {prop_schema['type']}, got {type(val).__name__}",
                    parsed,
                )

    # Schema is valid. Now check for silent argument corruption (values drifted despite valid schema).
    expected_args = expected_tool.get("arguments") or {}
    mismatches: list[str] = []
    for key, exp_val in expected_args.items():
        if key not in parsed:
            mismatches.append(f"{key}: missing")
        elif not _values_strictly_equal(parsed[key], exp_val):
            mismatches.append(f"{key}: got {parsed[key]!r}, expected {exp_val!r}")

    if mismatches:
        return ToolEvalResult(
            valid=False,
            schema_valid=True,
            silent_arg_corruption=True,
            reason="silent argument corruption: " + "; ".join(mismatches),
            parsed_arguments=parsed,
        )

    return ToolEvalResult(
        valid=True,
        schema_valid=True,
        silent_arg_corruption=False,
        reason="ok",
        parsed_arguments=parsed,
    )


def validate_tool_call(
    tool_calls: list[dict[str, Any]],
    tool_def: dict[str, Any],
    expected_tool: dict[str, Any],
) -> ToolEvalResult:
    """Validate tool call JSON, schema compliance, and silent argument corruption."""
    if not tool_calls:
        return ToolEvalResult(False, False, False, "no tool call returned")

    if len(tool_calls) == 1:
        return _validate_single_tool_call(tool_calls[0], tool_def, expected_tool)

    results = [_validate_single_tool_call(call, tool_def, expected_tool) for call in tool_calls]
    has_corruption = any(res.silent_arg_corruption for res in results)
    return ToolEvalResult(
        valid=False,
        schema_valid=False,
        silent_arg_corruption=has_corruption,
        reason=f"expected exactly 1 tool call, got {len(tool_calls)}",
    )


def expand_tool_suite(corpus: dict[str, Any], total_trials: int = 100) -> list[dict[str, Any]]:
    """Deterministically expand tool_suite_templates to total_trials cases."""
    templates = corpus.get("tool_suite_templates") or []
    flat_cases: list[dict[str, Any]] = []
    for tmpl in templates:
        tool_def = tmpl["tool"]
        tool_name = tool_def["function"]["name"]
        prompt_tpl = tmpl["prompt_template"]
        for case_idx, args in enumerate(tmpl.get("cases") or []):
            fmt_ctx = dict(args)
            for k, v in args.items():
                if isinstance(v, bool):
                    fmt_ctx[f"{k}_str"] = "true" if v else "false"
            flat_cases.append(
                {
                    "template_id": tmpl["id"],
                    "case_index": case_idx,
                    "prompt": prompt_tpl.format(**fmt_ctx),
                    "tools": [tool_def],
                    "expected_tool": {"name": tool_name, "arguments": dict(args)},
                }
            )
    if not flat_cases:
        return []
    trials: list[dict[str, Any]] = []
    for i in range(total_trials):
        base = flat_cases[i % len(flat_cases)]
        trials.append(
            {
                "trial_index": i + 1,
                "template_id": base["template_id"],
                "prompt": base["prompt"],
                "tools": base["tools"],
                "expected_tool": base["expected_tool"],
            }
        )
    return trials


@dataclass
class PatchEvalResult:
    passed: bool
    applied: bool
    mode: str
    error: str | None = None


_CODE_BLOCK_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_DIFF_BLOCK_RE = re.compile(r"```diff\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def apply_unified_diff(original_text: str, diff_text: str) -> str | None:
    """Pure-Python single-file unified diff applier (cross-platform)."""
    orig_lines = original_text.splitlines(keepends=True)
    diff_lines = diff_text.splitlines(keepends=True)
    hunks: list[tuple[int, list[str]]] = []
    i = 0
    while i < len(diff_lines):
        m = _HUNK_HEADER_RE.match(diff_lines[i])
        if m:
            old_start = int(m.group(1))
            i += 1
            body: list[str] = []
            while i < len(diff_lines) and not diff_lines[i].startswith("@@ "):
                line = diff_lines[i]
                if line.startswith((" ", "+", "-")):
                    body.append(line)
                elif line.startswith("\\ No newline"):
                    pass
                else:
                    break
                i += 1
            hunks.append((old_start, body))
        else:
            i += 1

    if not hunks:
        return None

    out: list[str] = []
    orig_idx = 0
    for old_start, body in hunks:
        target_idx = max(0, old_start - 1)
        if target_idx < orig_idx or target_idx > len(orig_lines):
            return None
        out.extend(orig_lines[orig_idx:target_idx])
        orig_idx = target_idx
        for hline in body:
            prefix, payload = hline[0], hline[1:]
            if prefix == " ":
                if orig_idx >= len(orig_lines) or orig_lines[orig_idx].rstrip("\r\n") != payload.rstrip("\r\n"):
                    return None
                out.append(orig_lines[orig_idx])
                orig_idx += 1
            elif prefix == "-":
                if orig_idx >= len(orig_lines) or orig_lines[orig_idx].rstrip("\r\n") != payload.rstrip("\r\n"):
                    return None
                orig_idx += 1
            elif prefix == "+":
                out.append(payload)
    out.extend(orig_lines[orig_idx:])
    return "".join(out)


def extract_patched_code(original_code: str, response_text: str) -> tuple[str | None, str]:
    """Extract patched code from a unified diff or fenced python block."""
    diff_match = _DIFF_BLOCK_RE.search(response_text)
    if diff_match:
        patched = apply_unified_diff(original_code, diff_match.group(1))
        if patched is not None:
            return patched, "unified_diff"

    if "@@ -" in response_text and ("--- " in response_text or "+++ " in response_text):
        patched = apply_unified_diff(original_code, response_text)
        if patched is not None:
            return patched, "unified_diff"

    code_match = _CODE_BLOCK_RE.search(response_text)
    if code_match:
        return code_match.group(1), "code_block"

    return None, "none"


def _audit_patch_ast(source: str) -> str | None:
    """Reject model-generated patches that import non-allowlisted modules or call unsafe builtins."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return f"patch syntax error: {exc}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod not in SAFE_PATCH_IMPORTS:
                    return f"disallowed import in patch: {alias.name!r}"
        elif isinstance(node, ast.ImportFrom):
            root_mod = (node.module or "").split(".")[0]
            if node.level != 0 or root_mod not in SAFE_PATCH_IMPORTS:
                return f"disallowed import-from in patch: {node.module!r}"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_PATCH_CALLS:
                return f"disallowed builtin call in patch: {node.func.id!r}"
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__") and node.attr.endswith("__"):
            return f"disallowed dunder attribute access in patch: {node.attr!r}"
    return None


def _minimal_subprocess_env() -> dict[str, str]:
    """Return a stripped environment so operator secrets are not exposed to patch verification."""
    env: dict[str, str] = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    for key in ("PATH", "SYSTEMROOT", "WINDIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def evaluate_patch(
    response_text: str,
    patch_spec: dict[str, Any],
    *,
    timeout_sec: float = 10.0,
) -> PatchEvalResult:
    """Apply model patch in an isolated temp directory and run verification assertions."""
    original_code = patch_spec["original_code"]
    patched, mode = extract_patched_code(original_code, response_text)
    if patched is None:
        return PatchEvalResult(False, False, mode, "could not extract valid diff or python code block")

    audit_err = _audit_patch_ast(patched)
    if audit_err is not None:
        return PatchEvalResult(False, False, mode, audit_err)

    with tempfile.TemporaryDirectory(prefix="basalt-patch-") as tmp:
        tmp_dir = pathlib.Path(tmp)
        target = tmp_dir / patch_spec["filename"]
        target.write_text(patched, encoding="utf-8")
        test_file = tmp_dir / "verify_patch.py"
        # Prepend tmp_dir inside the test harness because python -I omits CWD from sys.path.
        wrapped_test = f"import sys\nsys.path.insert(0, {str(tmp_dir)!r})\n" + patch_spec["test_code"]
        test_file.write_text(wrapped_test, encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(test_file)],
                cwd=str(tmp_dir),
                env=_minimal_subprocess_env(),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return PatchEvalResult(False, True, mode, f"verification timed out after {timeout_sec}s")
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()[:400]
            return PatchEvalResult(False, True, mode, f"tests failed (rc={proc.returncode}): {detail}")
        return PatchEvalResult(True, True, mode, None)
