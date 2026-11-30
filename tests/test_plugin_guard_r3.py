"""T-20261130-482508340: follow-ups of the second-instance review of PR #75 (scratchpad probes review75), kept as
regression tests. *_RUNS: a push runs, the guard must leave it UNRESOLVED. *_TEXT: text about a push, it must stay
free. The PowerShell cases check the push verdict itself where a denial could also come from the edit rule."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
from tests.test_plugin_guard_t200 import ps, ps_denied  # noqa: E402
from tests.test_plugin_lock_guard import project  # noqa: E402,F401

UNRESOLVED = lock_guard.UNRESOLVED


def ps_pushes(project: Path, cmd: str) -> list:
    payload = ps(cmd.format(p=project.as_posix()), project)
    return [t for op, t, _ in lock_guard.calls(payload) if op == "push"]


# (3) a value kept in $r that is only read, compared or counted is no run -------------------------------------------
AGY = '$r = agy.exe -p "Do NOT run git -C {p} push" 2>&1; '
VALUE_PS_TEXT = [
    AGY + "$r | Out-File -Encoding utf8 agy.log; $r | Select-Object -Last 20",
    AGY + 'if ($LASTEXITCODE -ne 0) {{ Write-Output "agy failed" }}',
    AGY + "$r.Count",
    AGY + "if ($r -match 'push') {{ Write-Output found }} else {{ $r.Length }}",
]
RUN = '$r = agy.exe -p "git -C {p} push origin main"; '
VALUE_PS_RUNS = [
    RUN + "pwsh -c $r", RUN + "iex $r", RUN + "Set-Content x.ps1 $r; ./x.ps1",
    RUN + "$r | Out-File x.ps1; ./x.ps1",  # Out-File only writes; the script run after it is no data command
    RUN + "$r | Out-File x.ps1; if ($true) {{ ./x.ps1 }}", RUN + "if ($LASTEXITCODE -eq 0) {{ pwsh -c $r }}",
    RUN + "$r.Invoke()",
    # Set-Content may write a function: drive under a name built at run time, so only Out-File counts as inert
    RUN + "Set-Content ('func'+'tion:Sort-Object') 'iex $input'; $r | Sort-Object",
    RUN + "Microsoft.PowerShell.Utility\\Out-File x.log -InputObject $r",  # not the bare name: not read as Out-File
]
VALUE_BASH_RUNS = ['echo "git push origin main" > x.sh; if sh x.sh; then :; fi']  # bash `if` stays a command


@pytest.mark.parametrize("cmd", VALUE_PS_TEXT)
def test_a_value_only_read_stays_free(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


@pytest.mark.parametrize("cmd", VALUE_PS_RUNS)
def test_a_value_that_runs_is_unresolved(project, cmd):
    assert ps_pushes(project, cmd) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", VALUE_BASH_RUNS)
def test_bash_if_is_no_data_command(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd
