"""T-20261129-107563884 after part (1): the PowerShell write ways with a literal target (K2), the push targets read from
the configuration (F1, F2), the location of a PowerShell line (F3-F5); and T-20261129-597571002, text about a push given
to a program is no push. Every test names the denial and its negative control."""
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
