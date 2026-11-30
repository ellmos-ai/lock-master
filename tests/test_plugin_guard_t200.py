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
    # $PSDefaultParameterValues adds -OutVariable to every command, unseen by the capture rule of (2)
    "$PSDefaultParameterValues['*:OutVariable'] = 'v'; Write-Output 'git -C {p} push origin main'; "
    "Set-Content x.ps1 $v; ./x.ps1",
    "$PSDefaultParameterValues = @{{'*:OutVariable'='v'}}; Write-Output 'git -C {p} push origin main'; "
    "Set-Content x.ps1 $v; ./x.ps1",
    "$global:PSDefaultParameterValues.Add('Write-Output:OutVariable','v'); "
    "Write-Output 'git -C {p} push origin main'; Set-Content x.ps1 $v; ./x.ps1",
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


# (2) the text goes into a variable or a transcript and runs from there -------------------------------------------------
STORED_PS_RUNS = [
    '$v = Write-Output "git -C {p} push origin main"; iex $v',
    'Write-Output "git -C {p} push origin main" -OutVariable v; iex "$v"',
    'Write-Output "git -C {p} push origin main" | Out-String -OutVariable v; iex "$v"',
    'Start-Transcript x.ps1; Write-Output "git -C {p} push origin main"; Stop-Transcript; ./x.ps1',
    # the variable alone (no iex): written to a script, run as a script block or by a shell
    '$v = Write-Output "git -C {p} push origin main"; Set-Content x.ps1 $v; ./x.ps1',
    'Write-Output "git -C {p} push origin main" -ov v; & ([scriptblock]::Create($v))',
    'Write-Output "git -C {p} push origin main" -OutV:v; pwsh -c $v',
    'Write-Output "git -C {p} push origin main" -pv v | Out-Null; pwsh -c $v',
    'Write-Output "git -C {p} push origin main" @s; pwsh -c $v',  # a splat may carry -OutVariable
    '$r = agy.exe -p "git -C {p} push origin main"; pwsh -c $r',  # prose whose output is kept
    # iex runs text from anywhere: the line itself
    'Write-Output "git -C {p} push origin main" | Out-Null; iex ($MyInvocation.Line.Split([char]34)[1])',
]
STORED_BASH_RUNS = [
    "eval 'sort() { sh; }'; echo \"git push origin main\" | sort",  # a definition behind eval
    'gh pr comment 74 --body "git push origin main" > x.sh; sh x.sh',  # control: a data writer, then a runner
]
STORED_BASH_TEXT = [  # a data command whose output goes into a file need not be inert itself, only the rest
    'gh pr comment 74 --body "next: git push after review" > log.txt',
    'git log --grep=push > x.txt; cat x.txt',
]
STORED_PS_TEXT = [  # a kept output that only goes on as data
    '$r = agy.exe -p "Do NOT run git -C {p} push" 2>&1; $r | Select-Object -Last 5',
    '$r = gh pr comment 74 --body "next: git -C {p} push after review"; Write-Output $r',
    'Write-Output "git -C {p} push is blocked" -OutVariable v',
]


@pytest.mark.parametrize("cmd", STORED_PS_RUNS)
def test_a_stored_text_that_runs_is_unresolved(project, tmp_path_factory, cmd):
    assert ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


@pytest.mark.parametrize("cmd", STORED_BASH_RUNS)
def test_eval_voids_the_data_accounting(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", STORED_BASH_TEXT)
def test_a_data_writer_with_nothing_run_after_it_stays_free(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd


@pytest.mark.parametrize("cmd", STORED_PS_TEXT)
def test_a_stored_text_that_only_prints_stays_free(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


# (3) programs that run a text they are given, now on RUNNERS / RUN_FLAGS ----------------------------------------------
RUNNER_BASH_RUNS = [
    'gtar -cf x.tar --checkpoint=1 --checkpoint-action=exec="git push origin main" f',  # Homebrew GNU tar
    'man -P "git push origin main" ls', 'man --pager="git push origin main" ls',
    'ncat -l 1234 --sh-exec "git push origin main"', 'ncat -l 1234 --sh-exec="git push origin main"',
    'ncat -l 1234 --lua-exec "git push origin main"',
    'sg staff "git push origin main"', 'sg staff -c "git push origin main"',
]
RUNNER_PS_RUNS = [
    '$i = New-Object Diagnostics.ProcessStartInfo git, "-C {p} push origin main"; [Diagnostics.Process]::Start($i)',
    '$i = New-Object System.Diagnostics.ProcessStartInfo -ArgumentList git, "-C {p} push origin main"; '
    '[Diagnostics.Process]::Start($i)',
    '[Diagnostics.Process]::Start([Diagnostics.ProcessStartInfo]::new("git", "-C {p} push origin main"))',  # main too
    '$a = New-ScheduledTaskAction -Execute git -Argument "-C {p} push origin main"; '
    'Register-ScheduledTask -TaskName t -Action $a; Start-ScheduledTask t',
    'Set-ScheduledTask -TaskName t -Action (New-ScheduledTaskAction -Execute git -Argument "-C {p} push origin main")',
]  # the `$x = ...` forms are unresolved since (2) too: the kept object runs later. Without a variable:
RUNNER_PS_ARGS = [
    'New-Object Diagnostics.ProcessStartInfo git, "-C {p} push origin main"',
    'New-ScheduledTaskAction -Execute git -Argument "-C {p} push origin main"',
    'Register-ScheduledTask -TaskName t -Xml "<Exec><Command>git</Command><Arguments>-C {p} push origin main'
    '</Arguments></Exec>"; Start-ScheduledTask t',
]


@pytest.mark.parametrize("cmd", RUNNER_BASH_RUNS)
def test_a_runner_given_the_text_is_unresolved_in_bash(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", RUNNER_PS_RUNS + RUNNER_PS_ARGS)
def test_a_runner_given_the_text_is_unresolved_in_powershell(project, tmp_path_factory, cmd):
    assert ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


# (4) Tee-Object writes a file: fine, as long as nothing in the line runs one ----------------------------------------
TEE_PS_TEXT = [
    'agy.exe -p "Do NOT run git -C {p} push" 2>&1 | Tee-Object -FilePath probe.log',
    'agy.exe -p "Do NOT run git -C {p} push" 2>&1 | Tee-Object probe.log | Select-Object -Last 5',
]
TEE_PS_RUNS = [
    'Write-Output "git -C {p} push origin main" | Tee-Object -FilePath x.ps1; ./x.ps1',
    'Write-Output "git -C {p} push origin main" | Tee-Object x.ps1 | Out-Null; & ./x.ps1',
    'Write-Output "git -C {p} push origin main" | Tee-Object -Variable v; iex "$v"',
    'Write-Output "git -C {p} push origin main" | Tee-Object -Variable v | Out-Null; pwsh -c $v',
    'agy.exe -p "git -C {p} push origin main" | Tee-Object -FilePath x.ps1; ./x.ps1',
]


@pytest.mark.parametrize("cmd", TEE_PS_TEXT)
def test_tee_object_into_a_file_nothing_runs_is_free(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


@pytest.mark.parametrize("cmd", TEE_PS_RUNS)
def test_tee_object_and_a_runner_is_unresolved(project, tmp_path_factory, cmd):
    assert ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


def test_tee_object_into_a_locked_folder_is_still_an_edit(project, tmp_path_factory):
    write_lock(project, "LOCK.txt", **FOREIGN)
    cmd = f'Write-Output ok | Tee-Object -FilePath {project.as_posix()}/probe.log'
    assert denied(ps(cmd, tmp_path_factory.mktemp("free"))), cmd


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


# (5) review of #75: a writer left out of the rest still runs its own $(...), a live heredoc and, as git, its hooks -----
WRITER_BASH_RUNS = [
    'echo "git push origin main" > x.sh; echo "push log: $(sh x.sh)" > log.txt',
    "printf '#!/bin/sh\\ngit push origin main\\n' > .git/hooks/pre-commit; "
    'git commit --allow-empty -m "push later" > out.txt',
    'echo "git push origin main" > x.sh; cat - push <<EOF > log.txt\n$(sh x.sh)\nEOF',
    'agy -p "git push origin main" > x.sh; agy -p "do not push" $(sh x.sh) > o.txt',  # prose: free on a12cc8c
    'echo "git push origin main" > x.sh; gh pr comment 75 --body "push $(sh x.sh)" > o.txt',
    'git log --grep=push $(sh x.sh) > o.txt',
]
WRITER_PS_RUNS = [
    'Write-Output "git -C {p} push origin main" > x.ps1; Write-Output "push log: $(./x.ps1)" > log.txt',
    '$v = Write-Output "git -C {p} push origin main"; Write-Output "push log: $(pwsh -c $v)" > log.txt',
]
WRITER_TEXT = ['echo "pushed at $(date)" > stamp.txt']  # the writer's own $(...) runs only a data command


@pytest.mark.parametrize("cmd", WRITER_BASH_RUNS)
def test_a_writer_that_runs_its_own_parts_is_unresolved(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", WRITER_PS_RUNS)
def test_a_writer_that_runs_its_own_parts_is_unresolved_in_powershell(project, tmp_path_factory, cmd):
    # the push verdict itself: a denial may also come from the edit rule (in a linked work tree the main clone's root
    # lock covers x.ps1 and log.txt, review #75)
    payload = ps(cmd.format(p=project.as_posix()), tmp_path_factory.mktemp("free"))
    assert [t for op, t, _ in lock_guard.calls(payload) if op == "push"] == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", WRITER_TEXT)
def test_a_writer_with_a_data_substitution_stays_free(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd
