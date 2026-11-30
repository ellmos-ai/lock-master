"""T-20261130-186677620: follow-ups of the second-instance review of PR #76 (scratchpad probes review76), kept as
regression tests. *_RUNS: a push runs, the guard must leave it UNRESOLVED. *_TEXT: text about a push or a push from the
agent's own folder, it must stay free. Each case was checked against PowerShell (`pwsh -NoProfile`) or Git Bash
semantics where the guard's reading changed; nothing was pushed."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
from tests.test_plugin_guard_t200 import ps_denied  # noqa: E402
from tests.test_plugin_lock_guard import project  # noqa: E402,F401

UNRESOLVED = lock_guard.UNRESOLVED
PUSH_PS = 'Write-Output "git -C {p} push origin main" | Sort-Object'
PS_BLOCK = "{{ $input | pwsh -c - }}"


def ps_push(cmd: str, cwd: Path) -> list:
    return [t for t, _ in lock_guard._push_calls(cmd, cwd, lock_guard._PsLexer)]


# (1) a drive in an array or after a parameter's colon, a new drive on the Function provider ------------------------
DRIVE_PS_RUNS = [
    "New-Item -Path x.txt,function:Sort-Object -Value " + PS_BLOCK + "; " + PUSH_PS,
    "New-Item -Path 'x y.txt','function:Sort-Object' -Value " + PS_BLOCK + "; " + PUSH_PS,  # one word, quotes removed
    "New-Item -Path x.txt,alias:Sort-Object -Value iex; " + PUSH_PS,
    "New-Item -Path:function:Sort-Object -Value " + PS_BLOCK + "; " + PUSH_PS,  # measured: defines Sort-Object
    "New-PSDrive q Function '' | Out-Null; New-Item q:Sort-Object -Value " + PS_BLOCK + "; " + PUSH_PS,
    "ndr q Function '' | Out-Null; New-Item q:Sort-Object -Value " + PS_BLOCK + "; " + PUSH_PS,
    "mount q Function '' | Out-Null; New-Item q:Sort-Object -Value " + PS_BLOCK + "; " + PUSH_PS,
]
DRIVE_PS_TEXT = ['gh pr comment 76 --body "function: a, alias: b -- kein git -C {p} push" > log.txt']


@pytest.mark.parametrize("cmd", DRIVE_PS_RUNS)
def test_a_drive_in_an_array_or_a_new_drive_is_a_definition(project, cmd):
    assert ps_push(cmd.format(p=project.as_posix()), project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", DRIVE_PS_TEXT)
def test_a_drive_followed_by_a_blank_stays_prose(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd
