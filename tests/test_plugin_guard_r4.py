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


# (2) a type name with blanks inside its brackets (valid PowerShell, measured) --------------------------------------
CREATE = "::Create('function global:Sort-Object " + PS_BLOCK + "').Invoke()"
TYPE_PS_RUNS = [
    "[ scriptblock ]" + CREATE + "; " + PUSH_PS, "[scriptblock ]" + CREATE + "; " + PUSH_PS,
    "[ System.Management.Automation.ScriptBlock ]" + CREATE + "; " + PUSH_PS,
    'Write-Output "$([ scriptblock ]' + CREATE + ')"; ' + PUSH_PS,
]
TYPE_PS_TEXT = ['gh pr comment 76 --body "a scriptblock, no git -C {p} push" > log.txt']


@pytest.mark.parametrize("cmd", TYPE_PS_RUNS)
def test_a_type_name_with_blanks_is_read(project, cmd):
    assert ps_push(cmd.format(p=project.as_posix()), project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", TYPE_PS_TEXT)
def test_the_word_scriptblock_alone_stays_prose(project, tmp_path_factory, cmd):
    assert not ps_denied(project, tmp_path_factory.mktemp("free"), cmd), cmd


# (3) bash ways to set PATH or define behind a keyword or a variable command word (measured with Git Bash) -----------
PUSH_BASH = 'echo "git push origin main" | sort'
PATH_BASH_RUNS = [
    'printf -v PATH "%s" ".:$PATH"; ' + PUSH_BASH, 'printf -vPATH "%s" ".:$PATH"; ' + PUSH_BASH,
    'printf -v "$v" "%s" ".:$PATH"; ' + PUSH_BASH, 'read -r PATH <<< ".:$PATH"; ' + PUSH_BASH,
    'read -r "$v" <<< ".:$PATH"; ' + PUSH_BASH, 'mapfile -t PATH <<< ".:$PATH"; ' + PUSH_BASH,
    'readarray PATH <<< ".:$PATH"; ' + PUSH_BASH, 'builtin read -r PATH <<< ".:$PATH"; ' + PUSH_BASH,
    "let PATH=0; " + PUSH_BASH, "declare -n p=PATH; p=.:$PATH; " + PUSH_BASH,  # a nameref
    'while read PATH; do :; done <<< ".:$PATH"; ' + PUSH_BASH, 'if read PATH <<< ".:$PATH"; then :; fi; ' + PUSH_BASH,
    "if alias sort=sh; then :; fi; " + PUSH_BASH, "{ alias sort=sh; }; " + PUSH_BASH, "! read PATH <<< .; " + PUSH_BASH,
    "x=eval; $x 'sort() { sh; }'; " + PUSH_BASH,  # a command word known at run time may be eval
]
PATH_BASH_TEXT = ['read -r x <<< "y"; printf "%s\\n" "$PATH"; ' + PUSH_BASH,
                  'if true; then echo ok; fi; ' + PUSH_BASH, "local x=$PATH; " + PUSH_BASH]


@pytest.mark.parametrize("cmd", PATH_BASH_RUNS)
def test_a_path_set_by_a_builtin_or_a_definer_behind_a_keyword_is_read(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", PATH_BASH_TEXT)
def test_reading_other_variables_stays_data(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd


# (4) PowerShell runs $(...), blocks and every pipeline stage in the line's process (measured: each sets GIT_DIR) ---
GP = "git push origin main"
SET_ENV = "[Environment]::SetEnvironmentVariable('GIT_DIR', '{p}/.git')"
PROCESS_PS_RUNS = [
    "Write-Output $(" + SET_ENV + "); " + GP,
    "Write-Output 1 | Where-Object {{ " + SET_ENV + "; $true }} | Out-Null; " + GP,
    "Write-Output 1 | ForEach-Object {{ " + SET_ENV + " }}; " + GP,
    "Write-Output 1 | ForEach-Object {{ $env:GIT_DIR = Join-Path '{p}' '.git' }}; " + GP,
    "Get-Content x.txt | Select-Object -Property {{ $env:GIT_DIR = Join-Path '{p}' '.git' }}; " + GP,
    "Write-Output \"$($env:GIT_DIR = Join-Path '{p}' '.git')\"; " + GP,
    "New-Item env:GIT_DIR -Value '{p}/.git' | Out-Null; " + GP,  # a pipeline stage, no block
    "Write-Output $(Get-Date -Date $(Set-Location {p})); " + GP,  # a Get- cmdlet's own arguments still count
    "Write-Output $(Get-Date.exe); " + GP, "Write-Output $(Get-Variable x); " + GP,  # a program; a definer
    # review #77: an unlisted Get- name may be an alias, function or module command that moves the push
    "Write-Output $(Get-Repo); " + GP, "Get-Workspace | Out-Null; " + GP, "Write-Output $(get-gitdir); " + GP,
]
PROCESS_PS_FREE = [
    GP, "if ($LASTEXITCODE -eq 0) { Write-Output ok }; " + GP, GP + " 2>&1 | ForEach-Object { \"$_\" }",
    GP + " 2>&1 | Where-Object { $_ -match 'error' } | Out-String", 'Write-Output "$($r.Count)"; ' + GP,
    GP + " 2>&1 | Select-Object -Last 3", GP + " 2>&1 | Sort-Object | Out-Null",
    "Write-Output $(Get-Date); " + GP, 'Write-Output "at $(Get-Date -Format o)"; ' + GP,  # a Get- cmdlet only reads
    "Get-Date | Out-Null; " + GP,  # (T-107's negative control)
    "Write-Output $(Get-Location); " + GP, "Get-ChildItem | Out-Null; " + GP,  # listed built-in readers
]


@pytest.mark.parametrize("cmd", PROCESS_PS_RUNS)
def test_code_run_in_the_line_process_may_move_the_push(project, tmp_path_factory, cmd):
    free = tmp_path_factory.mktemp("free")
    assert ps_push(cmd.format(p=project.as_posix()), free) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", PROCESS_PS_FREE)
def test_data_in_the_line_process_keeps_the_push_resolved(tmp_path_factory, cmd):
    free = tmp_path_factory.mktemp("free")
    assert [Path(t).resolve() for t in ps_push(cmd, free)] == [free.resolve()], cmd


# (5) a name with .exe or another spelling is not the cmdlet or the builtin (measured: each fails, no cd) ---------
AGY_P = '$r = agy.exe -p "Do NOT run git -C {p} push origin main" 2>&1; '
EXE_PS_RUNS = [AGY_P + "$r | Out-File.exe x.txt"]
CD_RUNS = [("ps", "cd.exe {f}; " + GP), ("ps", "Set-Location.exe {f}; " + GP), ("ps", "pushd.exe {f}; " + GP),
           ("bash", "cd.exe {f}; " + GP), ("bash", "CD {f}; " + GP), ("bash", "/usr/bin/cd {f}; " + GP)]
CD_FREE = [("ps", "cd {f}; " + GP), ("ps", "Set-Location {f}; " + GP), ("ps", "CD {f}; " + GP),
           ("bash", "cd {f}; " + GP), ("bash", "cd {f} && " + GP), ("bash", '"cd" {f}; ' + GP)]


@pytest.mark.parametrize("cmd", EXE_PS_RUNS)
def test_a_program_named_out_file_exe_is_no_out_file(project, cmd):
    assert ps_push(cmd.format(p=project.as_posix()), project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("shell, cmd", CD_RUNS)
def test_a_cd_that_is_no_builtin_does_not_move_the_push(project, tmp_path_factory, shell, cmd):
    """The agent stands in the locked project; only a real cd leaves it."""
    cmd = cmd.format(f=tmp_path_factory.mktemp("free").as_posix())
    got = lock_guard.push_dirs(cmd, project) if shell == "bash" else ps_push(cmd, project)
    assert got == [UNRESOLVED], cmd


@pytest.mark.parametrize("shell, cmd", CD_FREE)
def test_a_real_cd_still_moves_the_push(project, tmp_path_factory, shell, cmd):
    free = tmp_path_factory.mktemp("free")
    cmd = cmd.format(f=free.as_posix())
    got = lock_guard.push_dirs(cmd, project) if shell == "bash" else ps_push(cmd, project)
    assert [Path(t).resolve() for t in got] == [free.resolve()], cmd


# (7) PATH= sets PATH in assignment position only: `echo PATH=x` prints it (measured with Git Bash) -----------------
ASSIGN_BASH_RUNS = [
    "PATH=x " + GP, "PATH=.:$PATH; " + PUSH_BASH, "X=1 PATH=.:$PATH; " + PUSH_BASH,
    "if true; then PATH=.:$PATH; fi; " + PUSH_BASH, "export PATH=.:$PATH; " + PUSH_BASH,
    'echo "git push origin main" | PATH=. sort', "unset PATH; " + PUSH_BASH,  # unset: bash looks in the folder
    "env PATH=.:$PATH sh -c 'echo'; " + PUSH_BASH,  # for env's child only (measured), kept unresolved as on main
]
ASSIGN_BASH_FREE = ["echo PATH=x; " + GP, "grep PATH= .env; " + GP, "echo PATH=x && " + GP]
ASSIGN_BASH_DATA = ["echo PATH=.:$PATH; " + PUSH_BASH, "unset -f sort; " + PUSH_BASH,
                    'gh pr comment 1 --body "PATH=x, no git push"']


@pytest.mark.parametrize("cmd", ASSIGN_BASH_RUNS)
def test_an_assignment_to_path_is_read(tmp_path, cmd):
    assert lock_guard.push_dirs(cmd, tmp_path) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", ASSIGN_BASH_FREE)
def test_path_as_an_argument_sets_nothing(tmp_path, cmd):
    assert [Path(t).resolve() for t in lock_guard.push_dirs(cmd, tmp_path)] == [tmp_path.resolve()], cmd


@pytest.mark.parametrize("cmd", ASSIGN_BASH_DATA)
def test_path_as_an_argument_keeps_text_data(tmp_path, cmd):
    assert lock_guard.push_dirs(cmd, tmp_path) == [], cmd


def test_a_dotnet_write_with_blanks_in_the_brackets_is_unclear(project, tmp_path):
    p = project.as_posix()
    assert ("edit", UNRESOLVED, None) in lock_guard._ps_calls(f"[ IO.File ]::WriteAllText('{p}/x.txt', 'y')", tmp_path)
    assert ("edit", UNRESOLVED, None) not in lock_guard._ps_calls("[IO.Path]::Combine('a', 'b')", tmp_path)
