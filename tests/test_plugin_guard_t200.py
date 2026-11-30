"""T-20261130-200520643: follow-ups of the second-instance review of PR #74 (scratchpad probes review74b/c), kept as
regression tests. *_RUNS: a push runs, the guard must leave it UNRESOLVED (denied). TEXT_*: text about a push, it must
stay free (T-20261129-597571002 stays solved)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
from tests.test_plugin_lock_guard import bash, denied, project, write_lock  # noqa: E402,F401
from tests.test_plugin_lock_guard_push_scope import FOREIGN  # noqa: E402

UNRESOLVED = lock_guard.UNRESOLVED


def ps(cmd: str, cwd: Path) -> dict:
    return {"tool_name": "PowerShell", "cwd": str(cwd), "tool_input": {"command": cmd}}


def ps_denied(project: Path, free: Path, cmd: str) -> bool:
    """The agent stands in a free folder, the push goes into the foreign-locked project."""
    write_lock(project, "LOCK.txt", **FOREIGN)
    return denied(ps(cmd.format(p=project.as_posix()), free))


# (1) a function or an alias gives a data command or filter another meaning ------------------------------------------
DEFINE_BASH_RUNS = [
    'sort() { sh; }; echo "git push origin main" | sort',
    'sort () { sh; }; echo "git push origin main" | sort',
    'function cut { sh; }; echo "git push origin main" | cut -c1-80',
    'grep() { sh; }; echo "git push origin main" | grep x',  # a data command, open on main too
    'echo() { sh -c "$1"; }; echo "git push origin main"',
    'agy() { sh -c "$2"; }; agy -p "git push origin main"',  # a program given prose
    'alias sort=sh\necho "git push origin main" | sort',
]
DEFINE_PS_RUNS = [
    'function Sort-Object {{ $input | iex }}; Write-Output "git -C {p} push origin main" | Sort-Object',
    'function Select-Object {{ $input | iex }}; Write-Output "git -C {p} push origin main" | Select-Object',  # main too
    'filter Sort-Object {{ iex $_ }}; Write-Output "git -C {p} push origin main" | Sort-Object',
    'function Write-Output {{ iex "$args" }}; Write-Output "git -C {p} push origin main"',
    'Set-Alias Sort-Object iex; Write-Output "git -C {p} push origin main" | Sort-Object',
    'sal Measure-Object iex; Write-Output "git -C {p} push origin main" | Measure-Object',
    'New-Alias -Name Select-Object -Value iex; Write-Output "git -C {p} push origin main" | Select-Object',
    '${{function:Sort-Object}} = {{ $input | iex }}; Write-Output "git -C {p} push origin main" | Sort-Object',
    'Set-Item function:Sort-Object {{ $input | iex }}; Write-Output "git -C {p} push origin main" | Sort-Object',
]
DEFINE_TEXT = [  # a definition in a line that names no push changes nothing (git is split, push is not mentioned)
    'sort() { command sort -r; }; git log --oneline | sort', 'function Get-X { git status }; Get-X',
]


@pytest.mark.parametrize("cmd", DEFINE_BASH_RUNS)
def test_a_definition_voids_the_data_accounting_in_bash(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", DEFINE_PS_RUNS)
def test_a_definition_voids_the_data_accounting_in_powershell(project, tmp_path_factory, cmd):
    assert ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


@pytest.mark.parametrize("cmd", DEFINE_TEXT)
def test_a_definition_without_a_push_is_no_push(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == []
    assert lock_guard.calls(ps(cmd, project)) == []


# the cases T-20261129-597571002 was about stay free, with a foreign lock on the project --------------------------------
TEXT_BASH = [
    'gh pr comment 74 --repo o/r --body "Befund: git push ist blockiert"',
    'usmc --agent claude-code note "ERLEDIGT: x || OFFEN: git push nach Review"',
    'agy -p "Do NOT run git add/commit/push." 2>&1 | tail -5', 'agy --prompt="no git push please"',
    'grep -E "git (add|commit|push)" x.txt | sort | uniq -c',
]
TEXT_PS = [
    'gh pr comment 74 --body "next: git -C {p} push after review"',
    'usmc --agent claude-code note "OFFEN: git -C {p} push nach Review"',
    'agy.exe -p "Do NOT run git -C {p} push" 2>&1 | Select-Object -Last 5',
]


@pytest.mark.parametrize("cmd", TEXT_BASH)
def test_text_about_a_push_stays_free_in_bash(project, cmd):
    write_lock(project, "LOCK.txt", **FOREIGN)
    assert lock_guard.push_dirs(cmd, project) == [], cmd
    assert not denied(bash(cmd, project)), cmd


@pytest.mark.parametrize("cmd", TEXT_PS)
def test_text_about_a_push_stays_free_in_powershell(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd
