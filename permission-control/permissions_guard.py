#!/usr/bin/env python3
"""permissions_guard.py — Mechanical PreToolUse enforcement adapter for LOCK.permissions.json.

Evaluates agent tool calls against all applicable ``LOCK.permissions.json`` (or
``LOCK.permissions.txt``) files along the target path and its ancestor directories
using ``permissions.evaluate``.

Precedence across ancestors: ``deny > ask > allow`` (a child directory can never
weaken an ancestor ``deny``). Malformed or unreadable permission files fail closed
to ``deny`` (exit code 2).

Exit codes:
  - ``0``: allowed (or ``ask`` in interactive hook mode with JSON ``permissionDecision: "ask"``)
  - ``2``: mechanically blocked (``deny`` or fail-closed parse/IO error)
  - ``3``: ``ask`` when ``--strict-ask`` is enabled for non-interactive callers
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

# Ensure sibling permissions.py is importable whether run as script or module.
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import permissions as perm_mod  # noqa: E402

DECISION_SEVERITY = {"allow": 0, "ask": 1, "deny": 2}
_CD_OR_GIT_C_RE = re.compile(r"(?:\bcd\s+|\bgit\s+-C\s+)(?:\"([^\"]+)\"|'([^']+)'|(\S+))")


def _normalize_tool_name(tool_name: str) -> str:
    raw = str(tool_name or "").strip()
    lowered = raw.casefold()
    if lowered in {"bash", "run_command", "execute_command", "shell"}:
        return "Bash"
    if lowered in {"write", "write_file", "edit", "edit_file", "multiedit", "create_file"}:
        return "Write"
    if lowered in {"read", "read_file", "view_file"}:
        return "Read"
    return raw


def _extract_action_and_paths(payload: dict[str, Any]) -> tuple[str, list[Path]]:
    tool_raw = str(payload.get("tool_name") or payload.get("tool") or "").strip()
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}

    norm_tool = _normalize_tool_name(tool_raw)
    paths: list[Path] = []
    cwd_raw = payload.get("cwd") or tool_input.get("cwd")
    if isinstance(cwd_raw, str) and cwd_raw.strip():
        paths.append(Path(cwd_raw.strip()))

    if norm_tool == "Bash":
        command = str(
            tool_input.get("command")
            or tool_input.get("CommandLine")
            or tool_input.get("cmd")
            or ""
        ).strip()
        for match in _CD_OR_GIT_C_RE.finditer(command):
            candidate = next((g for g in match.groups() if g), "")
            if candidate:
                paths.append(Path(candidate))
        action = f"Bash({command})" if command else "Bash"
    elif norm_tool in {"Write", "Read"}:
        file_path = str(
            tool_input.get("file_path")
            or tool_input.get("path")
            or tool_input.get("Path")
            or tool_input.get("TargetFile")
            or ""
        ).strip()
        if file_path:
            paths.append(Path(file_path))
            action = f"{norm_tool}({file_path.replace(chr(92), '/')})"
        else:
            action = norm_tool
    else:
        arg_path = str(
            tool_input.get("path")
            or tool_input.get("file_path")
            or tool_input.get("directory")
            or ""
        ).strip()
        if arg_path:
            paths.append(Path(arg_path))
            action = f"{norm_tool}({arg_path.replace(chr(92), '/')})"
        else:
            action = norm_tool

    if not paths:
        paths.append(Path.cwd())
    return action, paths


def discover_permission_files(target_path: Path) -> list[Path]:
    """Return all LOCK.permissions.{json,txt} files from ``target_path`` up to filesystem root."""
    try:
        resolved = target_path.expanduser().resolve(strict=False)
    except OSError:
        resolved = target_path
    start = resolved if resolved.is_dir() else resolved.parent
    found: list[Path] = []
    seen: set[Path] = set()
    for directory in (start, *start.parents):
        for filename in perm_mod.PERMISSIONS_FILENAMES:
            candidate = directory / filename
            if candidate.is_file() and candidate not in seen:
                seen.add(candidate)
                found.append(candidate)
                break
    return found


def evaluate_path_permissions(
    agent: str,
    action: str,
    target_paths: list[Path],
) -> dict[str, Any]:
    """Evaluate ``action`` for ``agent`` across all discovered ancestor LOCK.permissions files.

    Most restrictive decision wins (``deny > ask > allow``). Any unreadable or
    corrupt permission file fails closed to ``deny``.
    """
    perm_files: list[Path] = []
    seen: set[Path] = set()
    for path in target_paths:
        for pf in discover_permission_files(path):
            if pf not in seen:
                seen.add(pf)
                perm_files.append(pf)

    if not perm_files:
        return {
            "decision": "allow",
            "agent": agent,
            "action": action,
            "matched_file": None,
            "reason": "no_lock_permissions_file",
            "checked_files": [],
        }

    worst_decision = "allow"
    matched_file: str | None = None
    reason = "allowed_by_lock_permissions"

    for pf in perm_files:
        try:
            raw_text = pf.read_text(encoding="utf-8")
            perm_obj = json.loads(raw_text)
            if not isinstance(perm_obj, dict):
                raise ValueError("LOCK.permissions root must be a JSON object")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            return {
                "decision": "deny",
                "agent": agent,
                "action": action,
                "matched_file": str(pf),
                "reason": f"fail_closed_invalid_permissions_file: {exc}",
                "checked_files": [str(p) for p in perm_files],
            }

        decision = perm_mod.evaluate(perm_obj, agent, action)
        if decision not in DECISION_SEVERITY:
            decision = "deny"
        if DECISION_SEVERITY[decision] > DECISION_SEVERITY[worst_decision]:
            worst_decision = decision
            matched_file = str(pf)
            reason = f"{decision}_by_{pf.name}"

    return {
        "decision": worst_decision,
        "agent": agent,
        "action": action,
        "matched_file": matched_file,
        "reason": reason,
        "checked_files": [str(p) for p in perm_files],
    }


def evaluate_pretooluse_payload(
    payload: dict[str, Any],
    *,
    default_agent: str = "claude",
) -> dict[str, Any]:
    """Evaluate a PreToolUse hook payload dict against LOCK.permissions.json."""
    agent = str(
        payload.get("agent")
        or os.environ.get("ELLMOS_AGENT_PROVIDER")
        or default_agent
    ).strip() or default_agent
    action, paths = _extract_action_and_paths(payload)
    return evaluate_path_permissions(agent, action, paths)


def _read_stdin_payload() -> tuple[dict[str, Any] | None, str | None]:
    raw = sys.stdin.read()
    if not raw.strip():
        return None, "fail_closed_empty_stdin_payload"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"fail_closed_invalid_stdin_json: {exc}"
    if not isinstance(data, dict):
        return None, f"fail_closed_stdin_payload_not_object: {type(data).__name__}"
    return data, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mechanical PreToolUse enforcement guard for LOCK.permissions.json",
    )
    parser.add_argument("--agent", default="claude", help="Agent identifier (claude|codex|gemini|kimi)")
    parser.add_argument("--check", action="store_true", help="Direct CLI check mode (instead of stdin hook payload)")
    parser.add_argument("--action", help="Action string in --check mode, e.g. 'Bash(rm -rf x)'")
    parser.add_argument("--path", type=Path, default=Path.cwd(), help="Target file or directory in --check mode")
    parser.add_argument("--strict-ask", action="store_true", help="Return exit code 3 on 'ask' decisions")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON on stdout")
    args = parser.parse_args(argv)

    if args.check:
        if not args.action:
            print("permissions_guard: --action is required with --check", file=sys.stderr)
            return 2
        result = evaluate_path_permissions(args.agent, args.action, [args.path])
    else:
        payload, stdin_err = _read_stdin_payload()
        if stdin_err is not None or payload is None:
            result = {
                "decision": "deny",
                "agent": args.agent,
                "action": "<invalid-stdin>",
                "matched_file": "<stdin>",
                "reason": stdin_err or "fail_closed_invalid_stdin_payload",
                "checked_files": [],
            }
        else:
            result = evaluate_pretooluse_payload(payload, default_agent=args.agent)

    decision = result["decision"]
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False))
        if decision == "deny":
            return 2
        if decision == "ask" and args.strict_ask:
            return 3
        return 0

    if decision == "deny":
        print(
            f"BLOCKED by LOCK.permissions.json ({result['matched_file']}): "
            f"agent={result['agent']} action={result['action']} ({result['reason']})",
            file=sys.stderr,
        )
        return 2

    if decision == "ask":
        hook_response = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask",
                "permissionDecisionReason": (
                    f"LOCK.permissions.json ({result['matched_file']}) requires confirmation "
                    f"for {result['action']} (agent={result['agent']})"
                ),
            }
        }
        print(json.dumps(hook_response, ensure_ascii=False))
        return 3 if args.strict_ask else 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
