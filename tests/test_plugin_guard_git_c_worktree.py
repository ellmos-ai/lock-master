"""T-20261129-979069750: `git -C <worktree> push` is checked like `cd <worktree> && git push`, in Bash and PowerShell.

The reported denial ("could not resolve the repository of this git push") came from the installed plugin 1.8.3: it took
every push followed by a pipe (`2>&1 | tail -4`) as unresolved, with `-C` and with `cd` alike. Since #45 (1.9.0) the
pipe and the worktree resolve (test_plugin_lock_guard.py: test_worktree_push_*). These tests pin the ticket's line and
what #71 adds for a worktree: the PowerShell tool and locks in subfolders of the worktree and of its main clone. A deny
must name the lock -- a push the guard cannot resolve is denied too, and would pass a bare `denied()` for a wrong reason.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
from tests.test_plugin_lock_guard import bash, project, write_lock  # noqa: E402,F401
from tests.test_plugin_lock_guard_push_scope import FOREIGN, commit, repos  # noqa: E402,F401


def ps(cmd: str, cwd: Path) -> dict:
    return {"tool_name": "PowerShell", "cwd": str(cwd), "tool_input": {"command": cmd}}


BASH_FORMS = ["git -C {r} push origin {s}:refs/heads/side",
              "git -C {r} push origin {s}:refs/heads/side 2>&1 | tail -4",  # the ticket's line (29.11.2026)
              'git -C "{r}" push origin {s}:refs/heads/side']
PS_FORMS = ["git -C {r} push origin {s}:refs/heads/side",
            "git -C {r} push origin {s}:refs/heads/side 2>&1 | Select-Object -Last 4",
            "git -C '{r}' push origin {s}:refs/heads/side"]


def lines(target: Path, sha: str, cwd: Path) -> list[tuple[str, dict]]:
    """(tool: form, payload) for every form, run from `cwd`: a folder outside the repository, as the workers do."""
    return ([(f"Bash: {f}", bash(f.format(r=target.as_posix(), s=sha), cwd)) for f in BASH_FORMS]
            + [(f"PowerShell: {f}", ps(f.format(r=target.as_posix(), s=sha), cwd)) for f in PS_FORMS])


def reason(payload: dict) -> str | None:
    """The deny reason, or None when the call is allowed."""
    out = lock_guard.pretooluse(payload) or {}
    spec = out.get("hookSpecificOutput", {})
    return spec.get("permissionDecisionReason") if spec.get("permissionDecision") == "deny" else None


def test_a_free_worktree_and_its_subfolder_push(project, repos):
    _, wt = repos
    sha = commit(wt, "docs/wt.md")
    for target in (wt, wt / "docs"):
        for form, payload in lines(target, sha, project):
            assert reason(payload) is None, (target, form)


@pytest.mark.parametrize("where", ["worktree", "main clone"])
def test_a_foreign_lock_at_the_root_denies(project, repos, where):
    clone, wt = repos
    sha = commit(wt, "docs/wt.md")
    write_lock(wt if where == "worktree" else clone, "LOCK.txt", **FOREIGN)
    for target in (wt, wt / "docs"):
        for form, payload in lines(target, sha, project):
            text = reason(payload)
            assert text and "foreign active lock" in text, (target, form, text)


@pytest.mark.parametrize("where", ["worktree", "main clone"])
def test_a_foreign_lock_in_a_subfolder_denies_only_a_push_under_it(project, repos, where):
    clone, wt = repos
    free = commit(wt, "docs/wt.md")
    write_lock((wt if where == "worktree" else clone) / "system", "LOCK.txt", **FOREIGN)
    for form, payload in lines(wt, free, project):
        assert reason(payload) is None, form
    bad = commit(wt, "system/new.py")
    for form, payload in lines(wt, bad, project):
        text = reason(payload)
        assert text and "below the repository root" in text, (form, text)


def test_a_missing_directory_is_denied(project, repos):
    _, wt = repos
    for form, payload in lines(wt / "nosuch", "HEAD", project):
        text = reason(payload)
        assert text and "could not resolve the repository" in text, (form, text)
