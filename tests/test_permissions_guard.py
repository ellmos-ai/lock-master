# -*- coding: utf-8 -*-
"""TDD tests for B3.3 (T-20261122-370920224): mechanical PreToolUse enforcement for LOCK.permissions.json."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD_SCRIPT = ROOT / "permission-control" / "permissions_guard.py"
PERM_MODULE = ROOT / "permission-control" / "permissions.py"


def _write_perm(directory: Path, data: dict) -> Path:
    path = directory / "LOCK.permissions.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _run_guard(*args: str, stdin_payload: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(GUARD_SCRIPT), *args],
        input=json.dumps(stdin_payload) if stdin_payload is not None else None,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )


def test_pretooluse_blocks_deny_rules_with_exit_2(tmp_path: Path) -> None:
    _write_perm(
        tmp_path,
        {
            "format": "lock-permissions-v1",
            "default": "allow",
            "rules": {
                "allow": ["Read(**)", "Bash(python:*)"],
                "deny": ["Bash(rm:*)", "Write(**/CREDENTIALS/**)", "mcp__*__delete*"],
                "ask": ["Write(**)"],
            },
            "applies_to_agents": ["claude", "codex", "gemini", "kimi", "*"],
        },
    )

    # 1. Bash(rm -rf foo) -> Exit 2
    res_rm = _run_guard(
        "--agent",
        "claude",
        stdin_payload={
            "tool_name": "Bash",
            "tool_input": {"command": "rm -rf important.txt"},
            "cwd": str(tmp_path),
        },
    )
    assert res_rm.returncode == 2
    assert "deny" in res_rm.stderr.lower() or "LOCK.permissions.json" in res_rm.stderr

    # 2. Write(**/CREDENTIALS/**) -> Exit 2 (deny beats ask!)
    cred_file = tmp_path / "sub" / "CREDENTIALS" / "secret.json"
    res_cred = _run_guard(
        "--agent",
        "gemini",
        stdin_payload={
            "tool_name": "Write",
            "tool_input": {"file_path": str(cred_file)},
            "cwd": str(tmp_path),
        },
    )
    assert res_cred.returncode == 2

    # 3. MCP delete tool -> Exit 2
    res_mcp = _run_guard(
        "--agent",
        "codex",
        stdin_payload={
            "tool_name": "mcp__filecommander__delete_file",
            "tool_input": {"path": str(tmp_path / "a.txt")},
            "cwd": str(tmp_path),
        },
    )
    assert res_mcp.returncode == 2


def test_pretooluse_reports_ask_and_allows_permitted_actions(tmp_path: Path) -> None:
    _write_perm(
        tmp_path,
        {
            "format": "lock-permissions-v1",
            "default": "allow",
            "rules": {
                "allow": ["Read(**)", "Bash(python:*)"],
                "deny": ["Bash(rm:*)"],
                "ask": ["Write(**)"],
            },
            "applies_to_agents": ["*"],
        },
    )

    # Write -> ask (structured hookSpecificOutput JSON with permissionDecision="ask")
    res_ask = _run_guard(
        "--agent",
        "claude",
        stdin_payload={
            "tool_name": "Write",
            "tool_input": {"file_path": str(tmp_path / "notes.md")},
            "cwd": str(tmp_path),
        },
    )
    assert res_ask.returncode == 0
    out = json.loads(res_ask.stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"

    # Strict-ask mode exits non-zero (3) for non-interactive callers
    res_strict = _run_guard(
        "--agent",
        "claude",
        "--strict-ask",
        stdin_payload={
            "tool_name": "Write",
            "tool_input": {"file_path": str(tmp_path / "notes.md")},
            "cwd": str(tmp_path),
        },
    )
    assert res_strict.returncode == 3

    # Read -> allow (Exit 0, no block)
    res_allow = _run_guard(
        "--agent",
        "claude",
        stdin_payload={
            "tool_name": "Read",
            "tool_input": {"file_path": str(tmp_path / "README.md")},
            "cwd": str(tmp_path),
        },
    )
    assert res_allow.returncode == 0


def test_ancestor_deny_cannot_be_bypassed_and_corrupt_file_fails_closed(tmp_path: Path) -> None:
    child = tmp_path / "sub" / "nested"
    child.mkdir(parents=True)
    _write_perm(
        tmp_path,
        {
            "format": "lock-permissions-v1",
            "default": "allow",
            "rules": {"deny": ["Bash(rm:*)"]},
            "applies_to_agents": ["*"],
        },
    )
    _write_perm(
        child,
        {
            "format": "lock-permissions-v1",
            "default": "allow",
            "rules": {"allow": ["Bash(rm:*)"]},
            "applies_to_agents": ["*"],
        },
    )
    res = _run_guard(
        "--check",
        "--agent",
        "claude",
        "--action",
        "Bash(rm -rf x)",
        "--path",
        str(child),
        "--json",
    )
    assert res.returncode == 2
    assert json.loads(res.stdout)["decision"] == "deny"

    # Corrupt LOCK.permissions.json -> fail-closed deny (Exit 2)
    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / "LOCK.permissions.json").write_text("{not valid json", encoding="utf-8")
    res_corrupt = _run_guard(
        "--check",
        "--agent",
        "claude",
        "--action",
        "Read(a.txt)",
        "--path",
        str(corrupt_dir),
        "--json",
    )
    assert res_corrupt.returncode == 2
    assert json.loads(res_corrupt.stdout)["decision"] == "deny"


def test_hook_mode_invalid_or_non_dict_stdin_fails_closed() -> None:
    for raw_stdin in ("{not valid json", '["list", "not", "dict"]', "42", "   "):
        res = subprocess.run(
            [sys.executable, str(GUARD_SCRIPT), "--agent", "claude", "--json"],
            input=raw_stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        assert res.returncode == 2, f"Expected exit 2 for stdin={raw_stdin!r}, got {res.returncode}"
        parsed = json.loads(res.stdout)
        assert parsed["decision"] == "deny"
        assert "fail_closed_" in parsed["reason"]


def test_permissions_docstring_documents_mechanical_guard() -> None:
    doc = PERM_MODULE.read_text(encoding="utf-8")
    assert "permissions_guard.py" in doc
    assert "kein Agent wird hierdurch technisch gezwungen" not in doc
