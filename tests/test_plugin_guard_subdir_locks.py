"""T-20261129-687603671: a foreign lock below the repository root is seen by a push from the root (and from a subfolder,
and from a worktree of the repository). The pushed paths decide; what cannot be read is assumed to be under the lock."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
import lock_scan  # noqa: E402
from tests.test_plugin_lock_guard import bash, denied, project, write_lock  # noqa: E402,F401
from tests.test_plugin_lock_guard_push_scope import FOREIGN, TASK, commit, git, repos, scoped  # noqa: E402,F401


def ps(cmd: str, cwd: Path) -> dict:
    return {"tool_name": "PowerShell", "cwd": str(cwd), "tool_input": {"command": cmd}}


def push_of(repo: Path, sha: str, branch: str = "b") -> str:
    return f"git -C {repo.as_posix()} push origin {sha}:refs/heads/{branch}"


def test_a_whole_directory_lock_below_the_root_stops_a_push_that_publishes_under_it(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    bad = commit(clone, TASK, "j")
    assert denied(bash(push_of(clone, bad), project))
    assert denied(ps(push_of(clone, bad), project))
    assert denied(bash(f"cd {clone.as_posix()} && git push origin {bad}:refs/heads/b 2>&1 | tail -3", project))


def test_a_push_that_does_not_touch_the_locked_subfolder_passes(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    free = commit(clone, "docs/free.md")
    assert not denied(bash(push_of(clone, free), project))
    assert not denied(ps(push_of(clone, free), project))
    assert not denied(bash(f"cd {clone.as_posix()} && git push -u origin {free}:refs/heads/b", project))
    (clone / "system" / "LOCK.txt").unlink()
    assert not denied(bash(push_of(clone, commit(clone, TASK, "now free")), project))


def test_a_scoped_lock_below_the_root_covers_only_its_protected_paths(project, repos):
    clone, _ = repos
    scoped(clone / "system", paths="hub/task.py")
    assert not denied(bash(push_of(clone, commit(clone, "system/other.py")), project))
    assert not denied(bash(push_of(clone, commit(clone, "docs/x.md")), project))
    assert denied(bash(push_of(clone, commit(clone, TASK, "changed")), project))


def test_a_push_that_deletes_below_the_lock_is_seen(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    git(clone, "rm", "-q", TASK)
    git(clone, "commit", "-qm", "rm")
    assert denied(bash(push_of(clone, git(clone, "rev-parse", "HEAD")), project))


def test_an_own_lock_below_the_root_is_no_obstacle(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", owner="claude-code@testhost", host="TESTHOST")
    assert not denied(bash(push_of(clone, commit(clone, TASK, "mine")), project))


def test_an_operation_scoped_lock_below_the_root_that_is_no_push_lock_passes(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.edit.txt", **FOREIGN, operations="edit")
    assert not denied(bash(push_of(clone, commit(clone, TASK, "e")), project))


@pytest.mark.parametrize("form", [
    "git -C {c} push --mirror origin", "git -C {c} push origin --delete b", "git -C {c} push --repo=origin", "git -C {c} push -o x origin {s}:refs/heads/b",
    "git -C {c} push nosuch {s}:refs/heads/b", "git -C {c} push file:///nowhere {s}:refs/heads/b",
    "git -C {c} push origin 'refs/heads/*:refs/heads/*'", "git -C {c} push origin nosuchref:refs/heads/b",
    "git -C {c} commit -q --allow-empty -m x && git -C {c} push origin {s}:refs/heads/b",
    "cd {c} && git commit -q --allow-empty -m x && git push origin HEAD:refs/heads/b",
    "cd {c} && git checkout -q main && git push origin {s}:refs/heads/b", "cd {c} && git fetch -q && git push origin",
    "cd {c} && git config user.name x && git push origin {s}:refs/heads/b",
])
def test_what_the_push_publishes_unknown_is_assumed_to_be_under_the_lock(project, repos, form):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    sha = commit(clone, "docs/free.md")  # this push publishes nothing under system/ ... but nobody can tell from the line
    cmd = form.format(c=clone.as_posix(), s=sha)
    assert denied(bash(cmd, project)), cmd
    (clone / "system" / "LOCK.txt").unlink()
    assert not denied(bash(cmd, project)), cmd


def test_no_refspec_reads_the_head_branch_only_with_a_plain_configuration(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    git(clone, "branch", "evil", "main")
    git(clone, "checkout", "-q", "evil")
    commit(clone, TASK, "evil")
    git(clone, "checkout", "-q", "feat")
    commit(clone, "docs/free.md")
    assert not denied(bash(f"git -C {clone.as_posix()} push origin", project))  # HEAD (feat) only: nothing under system/
    git(clone, "config", "push.default", "matching")  # now every branch goes: `evil` carries the change
    assert denied(bash(f"git -C {clone.as_posix()} push origin", project))


def test_a_remote_that_already_holds_the_commit_is_no_news(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    git(clone, "checkout", "-q", "main")
    assert not denied(bash(push_of(clone, "main", "m"), project))  # nothing new: the touched system/ file is published


def test_two_remotes_cannot_tell_what_is_new(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    git(clone, "remote", "add", "second", str(project / "origin.git"))
    assert denied(bash(push_of(clone, commit(clone, "docs/free.md")), project))


@pytest.mark.parametrize("form", ["push origin --tags", "push --all origin", "push origin main --tags",
                                  "push --follow-tags origin {s}:refs/heads/b"])
def test_every_tag_or_branch_is_read_like_named_refs(project, repos, form):
    """--tags/--all/--branches name more tips of `git log` (re-review of #71, F1): a tag that publishes the locked area
    is denied, one beside it passes (before, both were unknown and denied); --follow-tags adds no commit of its own."""
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    free = commit(clone, "docs/free.md")
    git(clone, "tag", "v9.9.7", free)
    cmd = f"git -C {clone.as_posix()} " + form.format(s=free)
    assert not denied(bash(cmd, project)), cmd
    assert not denied(ps(cmd + " 2>&1 | Out-String", project)), cmd
    git(clone, "tag", "v9.9.8", commit(clone, TASK, "tagged"))
    if "follow-tags" not in form:  # the explicit refspec names the free commit only
        assert denied(bash(cmd, project)), cmd
        assert denied(ps(cmd + " 2>&1 | Out-String", project)), cmd


def test_an_incomplete_walk_for_locks_denies_only_a_push_whose_paths_are_unknown(project, repos, monkeypatch):
    """The walk runs only when the pushed paths are unknown (review of #71, B1); then an incomplete one denies."""
    clone, _ = repos
    sha = commit(clone, "docs/free.md")
    git(clone, "tag", "v9.9.9", sha)
    mirror = f"git -C {clone.as_posix()} push --mirror origin"
    assert not denied(bash(mirror, project))
    monkeypatch.setattr(lock_scan, "_descendant_locks",
                        lambda *a, **k: lock_scan.DescendantResult([], False, "walk-timeout"))
    assert not denied(bash(push_of(clone, sha), project))  # known paths: no walk
    assert not denied(ps(push_of(clone, sha), project))
    for known in ("push --tags origin", "push --all origin", f"push --follow-tags origin {sha}:refs/heads/b"):
        assert not denied(bash(f"git -C {clone.as_posix()} {known}", project)), known  # F1: no walk either
    assert denied(bash(mirror, project))
    assert denied(ps(mirror, project))


def test_the_walk_of_a_worktree_and_its_main_clone_shares_one_time_budget(project, repos, monkeypatch):
    """Re-review of #71, F2: both roots together get SUBTREE_SCAN_SECONDS, and no walk runs past the push check's end,
    so the hook (killed after 20 s) answers in time; what is cut short denies."""
    clone, wt = repos
    limits = []

    def walk(root, now, limit=None, time_limit=None):
        limits.append(time_limit)
        time.sleep(0.3)
        return lock_scan.DescendantResult([], True, None)

    monkeypatch.setattr(lock_scan, "_descendant_locks", walk)
    monkeypatch.setattr(lock_guard, "SUBTREE_SCAN_SECONDS", 0.5)
    unknown = f"git -C {wt.as_posix()} push --mirror origin"
    assert not denied(bash(unknown, project))
    assert len(limits) == 2 and limits[0] <= 0.5 and limits[1] <= 0.5 - 0.3 + 0.05, limits
    monkeypatch.setattr(lock_guard, "SUBTREE_SCAN_SECONDS", 0.2)  # the first walk uses it up: the main clone is not read
    limits.clear()
    out = lock_guard.pretooluse(bash(unknown, project))
    assert len(limits) == 1 and "walk-timeout" in out["hookSpecificOutput"]["permissionDecisionReason"]
    monkeypatch.setattr(lock_guard, "PUSH_CHECK_SECONDS", 0.0)  # past the end: no git call, no walk, denied
    limits.clear()
    assert denied(bash(push_of(wt, commit(wt, "docs/late.md"), "side"), project)) and limits == []
    assert lock_guard.pushed_paths(clone, ["origin", "main"], until=time.monotonic() - 1) is None


def test_a_lock_below_the_root_of_the_main_clone_stops_the_worktrees_push(project, repos):
    clone, wt = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert not denied(bash(push_of(wt, commit(wt, "docs/wt.md"), "side"), project))
    assert denied(bash(push_of(wt, commit(wt, "system/new.py"), "side"), project))


def test_a_push_from_a_subfolder_sees_a_lock_below_the_root(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    sub = clone / "docs"
    sub.mkdir(exist_ok=True)
    bad = commit(clone, "system/y.py")
    assert denied(bash(f"cd {sub.as_posix()} && git push origin {bad}:refs/heads/b", project))
