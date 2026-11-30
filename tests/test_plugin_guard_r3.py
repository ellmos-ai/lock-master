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


# (4) definitions the name rule of #75 did not see ------------------------------------------------------------------
PUSH_BASH = 'echo "git push origin main" | sort'
SORT_SCRIPT = "printf '#!/bin/sh\\nsh\\n' > sort; chmod +x sort; "
DEFINE_BASH_RUNS = [
    "builtin alias sort=sh\n" + PUSH_BASH, "command alias sort=sh\n" + PUSH_BASH,
    "builtin eval 'sort() { sh; }'; " + PUSH_BASH, "command -p eval 'sort() { sh; }'; " + PUSH_BASH,
    "builtin $x 'sort() { sh; }'; " + PUSH_BASH,  # a word after builtin that is no literal may be eval
    "hash -p /bin/sh sort; " + PUSH_BASH, "source /dev/stdin <<< 'sort() { sh; }'; " + PUSH_BASH,
    "printf 'sort() { sh; }' > d.sh; . ./d.sh; " + PUSH_BASH, "trap 'sort() { sh; }' DEBUG; " + PUSH_BASH,
    "enable -f ./x.so echo; " + PUSH_BASH,
    SORT_SCRIPT + "PATH=.:$PATH; " + PUSH_BASH, SORT_SCRIPT + "export PATH=.:$PATH; " + PUSH_BASH,
    SORT_SCRIPT + 'echo "git push origin main" | PATH=.:$PATH sort',
]
PUSH_PS = 'Write-Output "git -C {p} push origin main" | Sort-Object'
PS_BLOCK = "{{ $input | pwsh -c - }}"
DEFINE_PS_RUNS = [
    "Set-Item -Path ('func'+'tion:Sort-Object') -Value " + PS_BLOCK + "; " + PUSH_PS,
    ". ([scriptblock]::Create('function Sort-Object " + PS_BLOCK + "')); " + PUSH_PS,
    "[scriptblock]::Create('function global:Sort-Object " + PS_BLOCK + "').Invoke(); " + PUSH_PS,
    "$ExecutionContext.InvokeCommand.InvokeScript('function global:Sort-Object " + PS_BLOCK + "'); " + PUSH_PS,
    "& (Get-Command Set-Al*) Sort-Object iex; " + PUSH_PS, "$c = 'Set-' + 'Alias'; & $c Sort-Object iex; " + PUSH_PS,
    "Set-Item -Path Microsoft.PowerShell.Core\\Alias::Sort-Object -Value iex; " + PUSH_PS,
    "Set-Content a.csv '\"Sort-Object\",\"iex\",\"\",\"None\"'; Import-Alias a.csv; " + PUSH_PS,
    "New-Module -ScriptBlock ([scriptblock]::Create('function Sort-Object " + PS_BLOCK + "')) | Import-Module; "
    + PUSH_PS,
    "Import-Module ./m.psm1; " + PUSH_PS, ". ./d.ps1; " + PUSH_PS,
    "(Get-Variable PSDefault*).Value['*:OutVariable'] = 'v'; Write-Output 'git -C {p} push origin main'; "
    "Set-Content x.ps1 $v; ./x.ps1",
    "(Get-Item variable:PSDefault*).Value['*:OutVariable'] = 'v'; Write-Output 'git -C {p} push origin main'; "
    "Set-Content x.ps1 $v; ./x.ps1",
    '& (Get-Command Start-Tr*) x.sh; Write-Output "git -C {p} push origin main"; Stop-Transcript; bash x.sh',
]
DEFINE_TEXT_BASH = [  # the look-through and the new names leave lines without them alone
    'command -v git && gh pr comment 75 --body "next: git push after review"',
    'gh pr comment 75 --body "the hash of the push: abc"', 'usmc note "OFFEN: source of the git push"',
]
DEFINE_TEXT_PS = [
    'gh pr comment 75 --body "alias: git -C {p} push bleibt gesperrt"',  # alias: in prose is no drive
    '& "C:/Program Files/agy/agy.exe" -p "Do NOT run git -C {p} push"',  # & of a literal program
]


@pytest.mark.parametrize("cmd", DEFINE_BASH_RUNS)
def test_a_hidden_definition_voids_the_data_accounting_in_bash(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", DEFINE_PS_RUNS)
def test_a_hidden_definition_voids_the_data_accounting_in_powershell(project, cmd):
    assert ps_pushes(project, cmd) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", DEFINE_TEXT_BASH)
def test_text_near_the_new_names_stays_free_in_bash(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd


@pytest.mark.parametrize("cmd", DEFINE_TEXT_PS)
def test_text_near_the_new_names_stays_free_in_powershell(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


# (5) a pure filter that reads the written file runs nothing --------------------------------------------------------
FILTER_TEXT_BASH = [
    'grep -rn "git push" plugin/ > hits.txt; sort hits.txt',
    'grep -rn "git push" plugin/ > hits.txt; sort -u hits.txt | head -5',
]
FILTER_TEXT_PS = ['Select-String -Path x.md -Pattern "git -C {p} push" > hits.txt; Sort-Object -InputObject hits.txt']
FILTER_BASH_RUNS = [  # sort with an output or a program option, an assignment in front, uniq with an output file
    'grep -rn "git push" plugin/ > hits.txt; sort hits.txt -o x.sh; sh x.sh',
    'grep -rn "git push" plugin/ > hits.txt; sort --compress-program=sh hits.txt',
    'grep -rn "git push" plugin/ > hits.txt; LD_PRELOAD=./x.so sort hits.txt',
    'grep -rn "git push" plugin/ > hits.txt; sort "$(sh hits.txt)"',
    'grep -rn "git push" plugin/ > hits.txt; uniq hits.txt x.sh',
]


@pytest.mark.parametrize("cmd", FILTER_TEXT_BASH)
def test_a_pure_filter_after_a_writer_stays_free(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd


@pytest.mark.parametrize("cmd", FILTER_TEXT_PS)
def test_a_pure_filter_after_a_writer_stays_free_in_powershell(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


@pytest.mark.parametrize("cmd", FILTER_BASH_RUNS)
def test_a_filter_that_may_run_after_a_writer_is_unresolved(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


# review of #76: a blank after the colon is prose only right after it; `if` runs its condition and blocks in scope ----
REVIEW76_PS_RUNS = [
    "$PSDefaultParameterValues['Write-Output: OutVariable'] = 'v'; Write-Output 'git -C {p} push origin main'; "
    "pwsh -c $v",
    "$PSDefaultParameterValues['Write-Output :OutVariable'] = 'v'; Write-Output 'git -C {p} push origin main'; "
    "pwsh -c $v",
    "New-Item -Path 'function:Sort-Object ' -Value {{ $input | pwsh -c - }}; "
    'Write-Output "git -C {p} push origin main" | Sort-Object',  # PowerShell trims the trailing blank
    "New-Item 'alias:Sort-Object ' -Value iex; Write-Output \"git -C {p} push origin main\" | Sort-Object",
    "if ($true) {{ [Environment]::SetEnvironmentVariable('GIT_DIR', '{p}/.git') }}; git push origin main",
    "if ([Environment]::SetEnvironmentVariable('GIT_DIR', '{p}/.git')) {{}}; git push origin main",
    "if ($true) {{ $env:GIT_DIR = Join-Path '{p}' '.git' }}; git push origin main",
    "if ($true) {{ New-Item env:GIT_DIR -Value '{p}/.git' }}; git push origin main",
]
REVIEW76_PS_TEXT = ['gh pr comment 76 --body "alias: Sort-Object war nur Text, kein git -C {p} push" > log.txt']


@pytest.mark.parametrize("cmd", REVIEW76_PS_RUNS)
def test_review76_cases_are_unresolved(project, cmd):
    assert ps_pushes(project, cmd) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", REVIEW76_PS_TEXT)
def test_a_colon_followed_by_a_blank_stays_prose(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd
