"""T-20261129-701866511: the PowerShell tool is guarded like Bash and the edit tools. Every test states the secure
expectation."""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugin"))

import lock_guard  # noqa: E402
from tests.test_plugin_lock_guard import bash, denied, project, write_lock  # noqa: E402,F401
from tests.test_plugin_lock_guard_push_scope import FOREIGN  # noqa: E402

UNRESOLVED = lock_guard.UNRESOLVED
ps = lambda cmd, cwd: {"tool_name": "PowerShell", "cwd": str(cwd), "tool_input": {"command": cmd}}  # noqa: E731


@pytest.fixture
def locked(project):
    write_lock(project, "LOCK.txt", **FOREIGN)  # the whole project is foreign
    return project / "src" / "a.py"


def test_the_hook_binds_the_powershell_tool():
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    assert "PowerShell" in hooks["hooks"]["PreToolUse"][0]["matcher"].split("|")


# --- pushes: the same accounting as in bash ---------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "git push origin main", "git push", "git -C {p} push origin main 2>&1", "Set-Location {p}; git push",
    "cd '{p}'; git push origin main", "& git -C {p} push", '& "git.exe" -C "{p}" push', "git -C {p} push | Out-String",
    "$out = git -C {p} push 2>&1", "Push-Location {p}; git push",
])
def test_a_push_through_powershell_is_denied_under_a_foreign_lock(project, locked, cmd):
    assert denied(ps(cmd.format(p=project.as_posix()), project)), cmd
    (project / "LOCK.txt").unlink()
    assert not denied(ps(cmd.format(p=project.as_posix()), project)), cmd


@pytest.mark.parametrize("cmd", [
    "& $git push", "iex 'git push'", '. $p; git push', "pwsh -c \"git push\"",  # `iex $c` never says push: see below
    "git $sub origin main", "Write-Output 'git push' | Invoke-Expression", "Start-Process git -ArgumentList push",
    "git push || Write-Host failed", "Set-Content r.ps1 'git push'; ./r.ps1", "& (Get-Command git) push",
    "ForEach-Object { git push }", "$(git push)", "git push origin $(git rev-parse HEAD)", "git push; Pop-Location",
    "& $x; git push", "git push; & $x",
])
def test_a_push_that_cannot_be_resolved_is_denied_even_without_a_lock(project, cmd):
    assert denied(ps(cmd, project)), cmd


@pytest.mark.parametrize("cmd", ["git status", "git log -1", "Get-Content push.txt", "Write-Host 'git push is blocked'",
                                 "Write-Output 'push' > $null", "Get-ChildItem", "Get-Help Remove-Item", "ls src",
                                 "Select-String -Path a.txt -Pattern push", "git -C {p} rev-parse HEAD"])
def test_reading_commands_pass(project, locked, cmd):
    assert not denied(ps(cmd.format(p=project.as_posix()), project)), cmd


# --- file-writing commands are checked like an edit ------------------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "Set-Content {f} x", "Set-Content -Path {f} -Value $text", "Add-Content {f} 'more'", "'x' | Out-File {f}",
    "'x' | Out-File -FilePath {f} -Encoding utf8", "Out-File {f}", "Clear-Content {f}", "'x' | Tee-Object {f}",
    "Remove-Item {f}", "Remove-Item -LiteralPath {f} -Force", "Remove-Item -Lit {f}", "Remove-Item -Force -Recurse {d}",
    "Rename-Item {f} b.py", "Move-Item {f} {o}", "Move-Item {o} {f}", "Copy-Item {o} {f}", "Copy-Item -Path {o} -Destination {f}",
    "Copy-Item -Dest {f} -Path {o}", "New-Item {f} -ItemType File", "New-Item -ItemType File -Path {f}",
    "sc {f} x", "ac {f} x", "rm {f}", "del {f}", "erase {f}", "ri {f}", "rd {d}", "rmdir {d}", "mv {f} x", "move {f} x",
    "cp {o} {f}", "copy {o} {f}", "ni {f}", "ren {f} b.py", "Write-Output x > {f}", "Write-Output x >> {f}",
    "Write-Output x 2> {f}", "Get-Content {o} | Set-Content {f}", "rm {o}, {f}", "rm {o} , {f}", "rm -Path {o},{f}",
    "ForEach ($i in 1) {{ Remove-Item {f} }}", "if ($true) {{ rm {f} }} else {{ rm {o} }}", "& Remove-Item {f}",
    'Remove-Item "{f}"', "Remove-Item '{f}'", "Remove-Item \u2018{f}\u2019", "Remove-Item `\n  {f}", "Remove-Item -Path:{f}",
    "$null = Remove-Item {f}", "pwsh -NoProfile -c \"Remove-Item {f}\"", "powershell -Command rm {f}",
    "Remove-Item {d}\\*", "Remove-Item {d}/a.p?",
])
def test_a_file_command_is_denied_under_a_foreign_lock(project, locked, cmd):
    other = project / "elsewhere"
    other.mkdir(exist_ok=True)
    text = cmd.format(f=str(locked), d=str(locked.parent), o=str(other / "x.txt"))
    assert denied(ps(text, project)), text
    (project / "LOCK.txt").unlink()
    assert not denied(ps(text, project)), text


def test_relative_paths_count_from_the_working_directory(project, locked):
    assert denied(ps("Remove-Item a.py", project / "src"))
    assert denied(ps("Set-Content ./a.py x", project / "src"))
    assert denied(ps("Set-Content ../src/a.py x", project / "src"))


def test_a_path_outside_the_lock_passes(project, locked, tmp_path_factory):
    free = tmp_path_factory.mktemp("free")
    assert not denied(ps(f"Set-Content {free / 'a.txt'} x", project))
    assert not denied(ps(f"Remove-Item {free / 'a.txt'}", project))
    assert not denied(ps(f"Copy-Item {locked} {free / 'a.txt'}", project))  # the source of a copy is only read
    assert not denied(ps(f"Move-Item {free / 'a'} {free / 'b'}", project))
    assert not denied(ps(f"Write-Output x > {free / 'o.txt'}", project))
    assert not denied(ps("Get-Content src/a.py", project))
    assert not denied(ps("Write-Output x > $null 2>&1", project))


def test_the_sessions_own_lock_lets_it_through(project):
    write_lock(project, "LOCK.txt", owner="claude-code@testhost", host="TESTHOST")
    assert not denied(ps(f"Set-Content {project / 'src' / 'a.py'} x", project))


@pytest.mark.parametrize("cmd", [
    "Set-Content $p x", "Set-Content -Path $p -Value x", "Remove-Item $env:TEMP\\a", "Remove-Item (Join-Path $a b)",
    "Remove-Item $(Get-Location)", "Remove-Item { 1 }", "Get-ChildItem | Remove-Item", "Get-ChildItem | rm -Force",
    "Get-ChildItem | ForEach-Object { Remove-Item $_.FullName }", "gci | % { rm $_ }", "'x' | Out-File",
    "Write-Output x > $path", "Write-Output x > (Get-Item y)", "Remove-Item ~\\a", "Remove-Item @args", "Move-Item a $b",
    "Remove-Item a -Foo $b", "iex $cmd", "Invoke-Expression $c", "iex 'Get-Date'", "Invoke-Expression 'Get-Date'", "icm { 1 }", "Invoke-Command -ScriptBlock { 1 }",
    "powershell -EncodedCommand AAAA", "pwsh -enc AAAA", "pwsh -e AAAA", "pwsh -c $x", "pwsh -c \"iex 1\"",
    "Start-Process notepad $f", "start notepad (Get-Item a)", "saps pwsh -ArgumentList '-c rm x'",
    "[IO.File]::WriteAllText($p, 'x')", "[System.IO.File]::Delete('a')", "[IO.Directory]::Move('a', 'b')",
    "Set-Location sub; Set-Content a.txt x", "cd sub; Remove-Item a.txt", "Write-Output $(cd src); Remove-Item a.txt",
    "Remove-Item Microsoft.PowerShell.Core\\FileSystem::C:\\a", "function f { rm $args }; f x", "Write-Output x > <# c #> y", "Remove-Item 'unterminated",
])
def test_what_cannot_be_read_is_denied_under_a_foreign_lock_on_the_working_directory(project, cmd):
    """As in Bash, whose writes are not read at all: without a foreign lock nothing is denied (review of #71, B2)."""
    write_lock(project, "LOCK.txt", **FOREIGN)
    assert denied(ps(cmd, project)), cmd
    (project / "LOCK.txt").unlink()
    out = lock_guard.pretooluse(ps(cmd, project))
    assert out and "hookSpecificOutput" not in out and "could not be read" in out["systemMessage"], cmd


@pytest.mark.skipif(os.name != "nt", reason="drive-relative and root-relative paths are Windows spellings")
@pytest.mark.parametrize("cmd", ["Remove-Item C:a", "Remove-Item \\a", "Remove-Item /a"])
def test_a_windows_path_that_depends_on_the_current_drive_is_denied_under_a_foreign_lock(project, cmd):
    write_lock(project, "LOCK.txt", **FOREIGN)
    assert denied(ps(cmd, project)), cmd
    (project / "LOCK.txt").unlink()
    assert not denied(ps(cmd, project)), cmd


def test_names_in_text_and_other_providers_are_no_file_commands(project, locked):
    for cmd in ("Write-Host rm", "Get-Command rm", "Get-Help Set-Content -Examples", "echo 'Remove-Item x'",
                "Remove-Item env:FOO", "Set-Content env:FOO bar", "Remove-Item HKCU:\\Software\\x",
                "git commit -m 'rm the old copy'", "Write-Output 'a > b'", "Get-ChildItem | Where-Object { $_.Name -eq 'x' }"):
        assert not denied(ps(cmd, project)), cmd


def test_targets_name_the_files_and_unresolved_calls(project):
    got = lock_guard.targets(ps("Set-Content a.txt x; Remove-Item b.txt; Write-Output y > c.txt", project))
    assert {op for op, _ in got} == {"edit"}
    assert {p for _, p in got} == {(project / n).resolve() for n in ("a.txt", "b.txt", "c.txt")}
    assert lock_guard.targets(ps("Set-Content $x y", project)) == [("edit", UNRESOLVED)]
    assert lock_guard.targets(ps("Get-Date", project)) == []


# --- the standalone parts of the lexer --------------------------------------------------------------------------------

@pytest.mark.parametrize("text, words", [
    ("a 'b c' \"d e\" f`g", ["a", "b c", "d e", "fg"]), ("a 'it''s' \"say \"\"x\"\"\"", ["a", "it's", 'say "x"']),
    ("a \u2018b\u2019 \u201cc\u201d", ["a", "b", "c"]), ("a; b | c && d || e\nf", ["a", "b", "c", "d", "e", "f"]),
    ("# only\na", ["a"]), ("a <# x #> b", ["a", "b"]), ("a # b\nc", ["a", "c"]),
])
def test_lexer_words(text, words):
    cmds = lock_guard._PsLexer(text).script()
    assert [w for c in cmds for w in c.words] == words


@pytest.mark.parametrize("text", ["a 'b", 'a "b', "a (b", "a { b", "a )", "a <# b", "a < b", "@'\nx\n'@ 'z", "a > "])
def test_lexer_raises_on_what_it_does_not_model(text):
    with pytest.raises(lock_guard._Unsupported):
        lock_guard._PsLexer(text).script()
