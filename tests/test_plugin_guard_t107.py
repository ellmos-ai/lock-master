"""T-20261129-107563884 after part (1): the PowerShell write ways with a literal target (K2), the push targets read from
the configuration (F1, F2), the location of a PowerShell line (F3-F5); and T-20261129-597571002, text about a push given
to a program is no push. Every test names the denial and its negative control."""
import os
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


# --- K2: write ways with a literal target -----------------------------------------------------------------------------

K2_WRITES = [
    "cmd /c del {f}", 'cmd /c "del /q {f} && echo ok"', "cmd.exe /C erase {f}", 'cmd /c rd /s /q "{d}/src"',
    "robocopy {free} {d}/src /MIR", "xcopy {free} {d}/src /E /I", "robocopy {d}/src {free} /MOVE",
    "robocopy {free} {free}/x /LOG:{d}/robo.log",
    "Expand-Archive {free}/a.zip -DestinationPath {d}/src", "Expand-Archive {free}/a.zip {d}",
    "Compress-Archive -Path {free}/x {d}/a.zip", "Compress-Archive {free}/x -DestinationPath {d}/a.zip",
    "Invoke-WebRequest https://example.org -OutFile {f}", "irm https://example.org -OutFile {f}",
    "Export-Csv -Path {f}", "$rows | Export-Csv {f} -NoTypeInformation -Delimiter ';'",
    "git -C {d} checkout -- src/a.py", "git -C {d} checkout HEAD~1 -- src", "git -C {d} restore src/a.py",
    "git -C {d} restore --source HEAD~1 -- src/a.py", "git -C {d} clean -fd", "git -C {d} clean -fdx -- src",
    "cmd /c git -C {d} clean -fd",
]
WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="cmd.exe, robocopy and xcopy take Windows paths: /x is a switch")
K2_WRITES = [pytest.param(c, marks=WINDOWS_ONLY) if c.split()[0] in ("cmd", "cmd.exe", "robocopy", "xcopy") else c
             for c in K2_WRITES]


@pytest.mark.parametrize("cmd", K2_WRITES)
def test_a_write_with_a_literal_target_is_seen_under_a_foreign_lock(project, tmp_path_factory, cmd):
    free = tmp_path_factory.mktemp("free")  # the agent stands outside the locked tree
    write_lock(project, "LOCK.txt", **FOREIGN)
    into = dict(f=(project / "src" / "a.py").as_posix(), d=project.as_posix(), free=free.as_posix())
    assert denied(ps(cmd.format(**into), free)), cmd
    elsewhere = dict(f=(free / "a.py").as_posix(), d=free.as_posix(), free=free.as_posix())
    assert not denied(ps(cmd.format(**elsewhere), free)), cmd  # negative control: the same write outside the lock


@pytest.mark.parametrize("cmd", ["git -C {d} clean -n", "git -C {d} clean --dry-run -d", "git -C {d} checkout main",
                                 "iwr https://example.org", "cmd /c dir {d}", "Expand-Archive {d}/a.zip {free}",
                                 "robocopy {d}/src {free} /E", "Copy-Item -Path {d}/src/a.py {free}/b.py"])
def test_reading_from_a_locked_tree_is_no_write(project, tmp_path_factory, cmd):
    free = tmp_path_factory.mktemp("free")
    write_lock(project, "LOCK.txt", **FOREIGN)
    assert not denied(ps(cmd.format(d=project.as_posix(), free=free.as_posix()), free)), cmd


def test_a_target_that_cannot_be_read_is_unresolved(project):
    for cmd in ("cmd /c del %TEMP%/x", "git restore :/src/a.py", "git --work-tree=C:/x clean -fd",
                "git checkout --pathspec-from-file=list.txt", "cmd /c del $x", "cmd /c 'del \"x'"):
        assert ("edit", UNRESOLVED, None) in lock_guard.calls(ps(cmd, project)), cmd


@pytest.mark.xfail(strict=True, reason="K2, documented open way (README): a write from code the guard does not read")
@pytest.mark.parametrize("cmd", ["python -c \"open(r'{f}', 'w').write('x')\"",
                                 "$w = New-Object IO.StreamWriter('{f}'); $w.Close()", "cmd /c d^el {f}"])
def test_a_write_from_code_is_seen(project, tmp_path_factory, cmd):
    free = tmp_path_factory.mktemp("free")
    write_lock(project, "LOCK.txt", **FOREIGN)
    assert denied(ps(cmd.format(f=(project / "src" / "a.py").as_posix()), free))


# --- F3-F5: the location of a PowerShell line -------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", ["Write-Output $(iex 'cd {p}'); git push", "Write-Output $(. ./mv.ps1); git push",
                                 "Write-Output $(& ./mv.ps1); git push", "Write-Output $(./tools/mv); git push",
                                 "Invoke-Expression 'cd {p}'; git push"])
def test_code_that_may_move_the_location_leaves_the_push_unresolved(project, tmp_path_factory, cmd):
    """F3: PowerShell runs `$(...)`, a dot-sourced or called script and iex in the same runspace: a cd there moves the
    push."""
    free = tmp_path_factory.mktemp("free")
    assert ("push", UNRESOLVED, None) in lock_guard.calls(ps(cmd.format(p=project.as_posix()), free)), cmd
    plain = lock_guard.calls(ps("Write-Output $(Get-Date); & git.exe push", free))  # negative control
    assert [(op, path) for op, path, _ in plain] == [("push", free.resolve())]


@pytest.mark.parametrize("cmd, beside", [
    ("cd {p}; Remove-Item system/hub/task.py", "cd {p}; Remove-Item src/a.py"),
    ("Set-Location -Path {p}/system; rm hub/task.py", "Set-Location -Path {p}/src; rm a.py"),
    ("cd {p}; cd system/hub; Set-Content task.py x", "cd {p}; cd src; Set-Content a.py x"),
])
def test_a_relative_write_after_a_literal_cd_lands_in_its_folder(project, tmp_path_factory, cmd, beside):
    """F4: the location moves with each literal cd; a lock below the cd target counts for the file written there."""
    free = tmp_path_factory.mktemp("free")
    (project / "system" / "hub").mkdir(parents=True)
    write_lock(project / "system", "LOCK.txt", **FOREIGN)
    assert denied(ps(cmd.format(p=project.as_posix()), free)), cmd
    assert not denied(ps(beside.format(p=project.as_posix()), free)), beside  # negative control: beside the lock


def test_the_location_after_an_unclear_cd_is_unknown(project):
    for cmd in ("cd $d; Remove-Item a.txt", "cd -; Remove-Item a.txt", "cd ./missing; Remove-Item a.txt",
                "Write-Output $(cd src); Remove-Item a.txt", "Get-Item x | ForEach-Object { cd src }; rm a.txt"):
        assert ("edit", UNRESOLVED, None) in lock_guard.calls(ps(cmd, project)), cmd
    assert lock_guard.calls(ps("cd $d; cd {}; rm a.txt".format(project.as_posix()), project)) == [
        ("edit", (project / "a.txt").resolve(), None)]  # an absolute cd makes it known again
    assert lock_guard.calls(ps("Remove-Item a.txt; Set-Location sub", project)) == [
        ("edit", (project / "a.txt").resolve(), None)]  # a write before the cd is in the working directory


def test_a_cd_target_is_checked_against_locks_without_lease_or_claim(project, monkeypatch):
    """F5: the folder an unclear write may land in is an area: its locks count, a lease or a board claim on it does not
    (two sessions running `cd src; Set-Content $p x` held each other off for 900 s)."""
    seen = []
    monkeypatch.setattr(lock_guard, "lease_denial", lambda payload, path: seen.append(("lease", path)))
    monkeypatch.setattr(lock_guard, "foreign_claim", lambda path, *a: seen.append(("claim", path)))
    src = (project / "src").resolve()
    assert ("area", src, None) in lock_guard.calls(ps("cd src; Set-Content $p x", project))
    assert not denied(ps("cd src; Set-Content $p x", project))
    assert seen == []
    assert not denied(ps("Set-Content src/a.py x", project))  # negative control: a file written is leased and claimed
    assert seen == [("claim", src / "a.py"), ("lease", src / "a.py")]
    write_lock(project / "src", "LOCK.txt", **FOREIGN)
    assert denied(ps("cd src; Set-Content $p x", project))


# --- T-20261129-597571002: text about a push given to a program is no push --------------------------------------------

TEXT_ABOUT_A_PUSH = [  # the reported false alarms, and the ones this session's own commands met
    'agy.exe --dangerously-skip-permissions -p "Reply with OK. Do NOT run git add/commit/push." > probe.log 2>&1',
    '"C:/Users/U/AppData/Local/agy/bin/agy.exe" --add-dir "$D" -p "Do NOT run git add/commit/push."',
    'usmc --agent claude-code note "ERLEDIGT: x || OFFEN: git push nach Review"',
    'gh release create v1 --notes "run git push --tags first"', 'rg -n "git push" plugin',
    'grep -E "git (add|commit|push)" x.txt | sort', "git stash push -q a.py && python -m pytest -q tests/a.py",
    'agy -p "Do NOT run git push." > probe.log 2>&1; cat probe.log', 'agy -p "no git push" | tee probe.log',
]
RUNS_THE_TEXT = [  # adversarial probes: the text reaches something that runs it
    'bash -c "git push"', 'sh -c "cd x && git push"', 'eval "git push"', 'pwsh -Command "git push"',
    'cmd //c "git push origin main"', 'echo x | xargs -I{} sh -c "git push"', "python -c \"import os; os.system('git push')\"",
    'nohup bash -c "git push origin main"', 'env X=1 bash -c "git push"', 'sudo sh -c "git push"',
    'ssh host "cd repo && git push"', 'find . -exec sh -c "git push" \\;', 'flock /tmp/l -c "git push"',
    'agy -p "x git push" | sh', 'timeout 5 sh -c "git push"', './run.sh "git push"', 'npm run push', 'usmc note push',
    'make "git push"', 'git -c alias.p="!git push" p', 'docker exec c sh -c "git push"', 'watch "git push"',
    'agy <<EOF\ngit push\nEOF', 'agy -p "$(git push)"', "./agy 'git push'", "/usr/local/bin/tool 'git push'",
    'agy -p "git push" > x.sh; bash x.sh', 'agy -p "git push" > conftest.py && pytest', "alias p='git push'; p",
    "trap 'git push' EXIT", "printf -v c 'git push'; $c", 'gh alias set --shell p "git push origin"',
]


@pytest.mark.parametrize("cmd", TEXT_ABOUT_A_PUSH)
def test_text_about_a_push_given_to_a_program_is_no_push(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd
    assert not denied(bash(cmd, project)), cmd


@pytest.mark.parametrize("cmd", RUNS_THE_TEXT)
def test_text_about_a_push_given_to_something_that_runs_it_stays_unresolved(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd
    assert denied(bash(cmd, project)), cmd  # with or without a lock


@pytest.mark.parametrize("cmd, denies", [
    ('agy.exe -p "Do NOT run git add/commit/push." 2>&1 | Out-String', False),
    ("usmc note 'OFFEN: git push nach Review'", False), ('pwsh -c "git push"', True),
    ("Start-Process git -ArgumentList 'push origin main'", True), ("iex 'git push'", True),
    ("Set-Content notes.md 'next: git push'", False), ("Set-Content r.ps1 'git push'; ./r.ps1", True),
])
def test_text_about_a_push_in_powershell(project, cmd, denies):
    assert denied(ps(cmd, project)) == denies, cmd
