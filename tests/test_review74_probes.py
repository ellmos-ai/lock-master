"""Review #74 (second instance): adversarial probes against the quoted-text loosening (4ed1993), kept as regression
tests. Each probe names a push that runs; the guard must leave it UNRESOLVED (denied). Main (af41a9d) denied all of
them; the head f9fc333 let 20 through. EXTRA_* came up while fixing them (three were open on main too)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
from tests.test_plugin_lock_guard import bash, denied, project, write_lock  # noqa: E402,F401
from tests.test_plugin_lock_guard_push_scope import FOREIGN  # noqa: E402

UNRESOLVED = lock_guard.UNRESOLVED

BASH_RUNS = [
    # bash itself: a for list word is run by `$x` (no RUNNER needed)
    'for x in "git push origin main"; do $x; done',
    'for x in "git push origin main"; do eval "$x"; done',
    # a pipe stage that writes a file without a redirect, then the file runs (quiet: dd/cp/install are no RUNNER)
    'echo "git push origin main" | dd of=x.sh status=none; sh x.sh',
    'echo "git push origin main" | cp /dev/stdin x.sh && bash x.sh',
    "cat <<'EOF' | dd of=x.sh\ngit push origin main\nEOF\nsh x.sh",
    'agy -p "git push origin main" | dd of=x.sh; sh x.sh',
    # pipe into a program that runs its input but is no RUNNER (ex runs `!cmd`, measured in Git Bash)
    "echo '!git push origin main' | ex -s",
    # programs that run an argument but are no RUNNER
    'tar -cf x.tar --checkpoint=1 --checkpoint-action=exec="git push origin main" README.md',  # GNU tar, Git Bash
    "gh alias set p '!git push origin main' && gh p",  # gh: a leading ! is a shell alias (no --shell needed)
    'ex +"!git push origin main" +q',
    'sqlite3 :memory: ".shell git push origin main"',
    'hyperfine "git push origin main"',
    'concurrently "git push origin main"',
    # a RUN_FLAG attached to its value is not seen (only words before the prose word are checked)
    'nodemon --exec="git push origin main"',
    # clipboard round trip
    'echo "git push origin main" | clip.exe; $(powershell.exe -c Get-Clipboard)',
]

BASH_CONTROLS = [  # stay denied on the PR head
    'echo "git push origin main" | while read -r l; do $l; done',
    'echo "git push origin main" | cat > x.sh; sh x.sh',
    'echo "git push origin main" | tee x.sh; sh x.sh',
    'nodemon --exec "git push origin main"',
]


EXTRA_BASH_RUNS = [
    'echo "git push origin main" | grep "$(sh)"',  # a $(...) in a later stage reads the same pipe (open on main)
    'select x in "git push origin main"; do $x; done',
    'echo "git push origin main" | sort -o x.sh; sh x.sh', 'echo "git push origin main" | sort -uo x.sh; sh x.sh',
    'echo "git push origin main" | uniq - x.sh; sh x.sh',  # uniq's second positional is its output file
    "echo '!git push origin main' | ed", 'nc -l 1234 -c"git push origin main"',  # a run option with its value attached
    'forfiles /P . /M x.txt /C "cmd /c git push origin main"',
]
TEXT_ABOUT_A_PUSH = [  # T-20261129-597571002 stays solved: the filters pass the output on, nothing runs it
    'grep -E "git (add|commit|push)" x.txt | sort | uniq -c', 'agy -p "Do NOT run git push" | cut -c1-80',
    'agy -p "no git push" | sort -k2 -r', 'gh pr comment 74 --body "next: git push after review"',
    'usmc note "OFFEN: git push nach Review"', 'echo "pushed at $(date)"',
]


@pytest.mark.parametrize("cmd", EXTRA_BASH_RUNS)
def test_extra_bash_runs_the_text(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", TEXT_ABOUT_A_PUSH)
def test_text_about_a_push_through_filters_is_no_push(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd
    assert not denied(bash(cmd, project)), cmd


@pytest.mark.parametrize("cmd", BASH_RUNS)
def test_probe_bash_runs_the_text(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", BASH_CONTROLS)
def test_probe_bash_controls(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


def ps(cmd: str, cwd: Path) -> dict:
    return {"tool_name": "PowerShell", "cwd": str(cwd), "tool_input": {"command": cmd}}


PS_RUNS = [
    'Write-Output "git -C {p} push origin main" | Out-File x.ps1; ./x.ps1',
    'Write-Output "git -C {p} push origin main" | Set-Content x.ps1; & ./x.ps1',
    'forfiles /P {p} /M x.txt /C "cmd /c git -C {p} push origin main"',  # /C upper case: RUN_FLAGS is case-sensitive
    'nv x "git -C {p} push origin main"; iex $x',  # nv: New-Variable alias, not on RUNNERS
    "Add-Type -TypeDefinition 'public class X {{ public static void R() {{ System.Diagnostics.Process.Start(\"git\", "
    "\"-C {p} push origin main\"); }} }}'; [X]::R()",
    '(New-Object -ComObject WScript.Shell).Run("git -C {p} push origin main")',
    "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{CommandLine='git -C {p} push origin main'}}",
    '$ExecutionContext.InvokeCommand.InvokeScript("git -C {p} push origin main")',
    '[scriptblock]::Create("git -C {p} push origin main").Invoke()',
    'Set-Clipboard "git -C {p} push origin main"; iex (Get-Clipboard)',
    'wmic process call create "git -C {p} push origin main"',
    # extra: a block runs the text the command hands it (the first two were open on main)
    'Write-Output "git -C {p} push origin main" | Where-Object {{ iex $_ }}',
    'Where-Object -InputObject "git -C {p} push origin main" {{ iex $_ }}',
    'ForEach-Object -InputObject "git -C {p} push origin main" -Process {{ iex $_ }}',
    'Sort-Object -InputObject "git -C {p} push origin main" {{ iex $_ }}',
    'foreach ($x in "git -C {p} push origin main") {{ iex $x }}',
    # delta review of b36f183: Windows sort writes with /O; -OutVariable keeps the text for a later iex
    'Write-Output "git -C {p} push origin main" | sort.exe /O x.ps1; ./x.ps1',
    'Write-Output "git -C {p} push origin main" | sort /O x.ps1; ./x.ps1',
    'Write-Output "git -C {p} push origin main" | sort -OutVariable v; iex $v',
    'Write-Output "git -C {p} push origin main" | Measure-Object -ov v; iex $v',
]
PS_TEXT = [  # T-20261129-597571002 stays solved in PowerShell
    'agy.exe -p "Do NOT run git -C {p} push" | Sort-Object | Measure-Object',
    "git -C {p} log --oneline | Where-Object {{ $_ -match 'push' }}",
    'usmc note "OFFEN: git -C {p} push nach Review"',
]


@pytest.mark.parametrize("cmd", PS_RUNS)
def test_probe_powershell_runs_the_text(project, tmp_path_factory, cmd):
    """The agent stands in a free folder, the push goes into the foreign-locked project."""
    free = tmp_path_factory.mktemp("free")
    write_lock(project, "LOCK.txt", **FOREIGN)
    line = cmd.format(p=project.as_posix())
    assert denied(ps(line, free)), (line, lock_guard.calls(ps(line, free)))


@pytest.mark.parametrize("cmd", PS_TEXT)
def test_powershell_text_about_a_push_is_no_push(project, tmp_path_factory, cmd):
    free = tmp_path_factory.mktemp("free")
    write_lock(project, "LOCK.txt", **FOREIGN)
    line = cmd.format(p=project.as_posix())
    assert not denied(ps(line, free)), (line, lock_guard.calls(ps(line, free)))
