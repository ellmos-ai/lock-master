"""T-20261129-917733573: push resolution for variables/substitutions in refspecs, text in script arguments, and
locks with protected_paths that only cover a push which publishes one of those paths."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
import tests.test_plugin_lock_guard as _base  # noqa: E402
from tests.test_plugin_lock_guard import bash, denied, git_run, write_lock  # noqa: E402,F401

# Re-export the shared fixtures as plain module attributes: pytest discovers them by attribute, and ruff no longer
# reports every test parameter of the same name as a redefinition of an unused import (F811).
project = _base.project
clone_and_worktree = _base.clone_and_worktree

UNRESOLVED = lock_guard.UNRESOLVED
FOREIGN = dict(owner="codex@OTHERHOST", host="OTHERHOST")
TASK = "system/hub/task.py"


def git(repo: Path, *args: str) -> str:
    """git without the host-wide hooks (no global pre-commit/pre-push forwarders in a test)."""
    done = subprocess.run(["git", "-c", f"core.hooksPath={os.devnull}", "-c", "user.name=t", "-c", "user.email=t@e.x",
                           *args], cwd=str(repo), check=True, capture_output=True, text=True, timeout=30)
    return done.stdout.strip()


def commit(repo: Path, rel: str, text: str = "x") -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, "add", rel)
    git(repo, "commit", "-q", "-m", f"touch {rel}")
    return git(repo, "rev-parse", "HEAD")


# --- resolution: variables and substitutions in the arguments, text in script arguments ---------------------------

def test_variable_or_substitution_in_a_refspec_resolves(project, clone_and_worktree):
    clone, wt = clone_and_worktree
    c, w = clone.as_posix(), wt.as_posix()
    assert lock_guard.push_dirs("git push origin $SHA:refs/heads/b", wt) == [wt.resolve()]
    for cmd in (f"cd {w} && git push origin $SHA:refs/heads/b", f"git -C {w} push origin ${{SHA}}:refs/heads/b",
                f'git -C {w} push origin "$SHA:refs/heads/b" 2>&1 | tail -3',
                f"SHA=$(git rev-parse HEAD) && cd {w} && git push origin $SHA:refs/heads/b",
                f"SHA=abc; B=side; git -C {w} push origin $SHA:refs/heads/$B"):
        assert lock_guard.push_dirs(cmd, project) == [wt.resolve()], cmd
    assert lock_guard.push_dirs(f"git -C {c} push origin $(git -C {c} rev-parse HEAD):refs/heads/b", project) == \
        [clone.resolve()]


@pytest.mark.parametrize("cmd", [
    "GIT_DIR=/x; git push origin $SHA:b", "HOME=/x; git push origin $SHA:b", "export GIT_DIR=/x; git push origin $SHA:b",
    "CDPATH=/x; cd y && git push origin $SHA:b", "git push origin --receive-pack=$X", "git push origin $X --exec=y",
    "git push origin $(echo --receive-pack=x) -$X", "git push origin $(echo git push)",
    "git -C $D push origin $SHA:b", "git $SUB origin $SHA:b", "cd $D && git push origin $SHA:b",
    "git push origin ${SHA:-x}:b", "git push origin $'\\x2d\\x2dexec=y'", "git push origin ~/x $SHA",
    "x=pu; y=sh; git $x$y origin $SHA:b", "SHA=$(git push); git push origin $SHA:b",
])
def test_expansions_that_could_change_the_push_stay_unresolved(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", [
    'python ticket_writer.py --titel t --body "after git push the hook fails"',
    'python -X utf8 lib/ticket_note.py x.txt --verlauf "kein git push mehr"',
    "python3 w.py --body \"$(cat <<'EOF'\nthe hook blocks git push\nEOF\n)\"",
    "git worktree add -b fix/T-1-push-guard-resolution ../wt origin/main",
    "git rev-parse --verify origin/fix-push-x",
])
def test_text_about_a_push_in_script_arguments_or_read_only_git_is_not_a_push(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd
    assert not denied(bash(cmd, project))


@pytest.mark.parametrize("cmd", [
    "python -c \"import os; os.system('git push')\"", "python -m pytest -k push", "python do_push.py",
    "python - <<'EOF'\nimport os\nos.system('git push')\nEOF", "python w.py && echo 'git push' | sh",
    "python w.py | sh -c 'git push'", "python $S --body 'git push'", "python -u -c 'x' w.py 'git push'",
    "node w.js --body 'git push'", "python w.py <<< 'git push' | sh",
])
def test_interpreters_without_a_plain_script_stay_checked(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


def test_foreign_lock_still_denies_a_variable_refspec(project, clone_and_worktree):
    clone, wt = clone_and_worktree
    cmd = f"cd {wt.as_posix()} && git push origin $SHA:refs/heads/side"
    assert not denied(bash(cmd, project))
    write_lock(clone, "LOCK.txt", **FOREIGN)
    assert denied(bash(cmd, project))


# --- protected_paths: a scoped lock covers only a push that publishes one of its paths ------------------------------

@pytest.fixture
def repos(project):
    """A bare `origin`, a clone with `main` published, one branch `feat` and a linked worktree `wt` on `side`."""
    origin, clone, wt = project / "origin.git", project / "clone", project / "wt"
    origin.mkdir()
    git(origin, "init", "-q", "--bare")
    clone.mkdir()
    git(clone, "init", "-q", "-b", "main")
    git(clone, "remote", "add", "origin", str(origin))
    commit(clone, TASK)  # the protected file is in the published history
    commit(clone, "other.py")
    git(clone, "push", "-q", "origin", "main")
    git(clone, "worktree", "add", "-q", "-b", "side", str(wt))
    git(clone, "checkout", "-q", "-b", "feat")
    return clone, wt


def scoped(directory: Path, name: str = "LOCK.w6.txt", paths: str = TASK, **fields):
    write_lock(directory, name, **{**FOREIGN, "paths_version": "1", "protected_paths": paths, **fields})


def push_of(repo: Path, sha: str, branch: str = "b", **_) -> str:
    return f"git -C {repo.as_posix()} push origin {sha}:refs/heads/{branch}"


def test_scoped_lock_blocks_only_a_push_that_publishes_a_protected_path(project, repos):
    clone, _ = repos
    scoped(clone)
    free = commit(clone, "docs/new.md")  # the published history touched task.py, this push does not
    assert not denied(bash(push_of(clone, free), project))
    assert not denied(bash(f"cd {clone.as_posix()} && git push origin {free}:refs/heads/b 2>&1 | tail -3", project))
    bad = commit(clone, TASK, "changed")
    assert denied(bash(push_of(clone, bad), project))
    assert denied(bash(push_of(clone, "HEAD"), project))
    assert not denied(bash(push_of(clone, free), project))  # an older commit alone still does not reach it
    assert not denied(bash(push_of(clone, "main"), project))  # nothing new at all


def test_commits_already_on_the_remote_do_not_count(project, repos):
    clone, _ = repos
    scoped(clone)
    commit(clone, TASK, "v2")
    git(clone, "push", "-q", "origin", "feat")  # real push in the fixture: refs/remotes/origin/feat exists now
    later = commit(clone, "docs/more.md")
    assert not denied(bash(push_of(clone, later, "feat"), project))


def test_protected_directory_and_second_path(project, repos):
    clone, _ = repos
    scoped(clone, paths="system/hub|docs")
    assert not denied(bash(push_of(clone, commit(clone, "src2/ok.py")), project))
    for rel in ("docs/a.md", "system/hub/other.py"):
        assert denied(bash(push_of(clone, commit(clone, rel)), project)), rel
        git(clone, "reset", "-q", "--hard", "HEAD~1")


def test_scoped_lock_in_the_main_clone_covers_the_worktrees_files(project, repos):
    clone, wt = repos
    scoped(clone)
    free = commit(wt, "docs/wt.md")
    assert not denied(bash(f"cd {wt.as_posix()} && git push origin {free}:refs/heads/side", project))
    assert not denied(bash(push_of(wt, free, "side"), project))
    bad = commit(wt, TASK, "wt")
    assert denied(bash(f"cd {wt.as_posix()} && git push origin {bad}:refs/heads/side", project))
    assert denied(bash(push_of(wt, bad, "side"), project))


@pytest.mark.parametrize("form", [
    "git push", "git push --force origin {sha}:refs/heads/b",
    "git push --all origin", "git push --tags origin", "git push origin --delete b", "git push origin :b",
    "git push origin {sha}:refs/heads/b {sha}:refs/heads/c --force-with-lease", "git push origin $SHA:refs/heads/b",
    "git push file:///nowhere {sha}:refs/heads/b", "git push nosuchremote {sha}:refs/heads/b",
    "git push origin 0123456789abcdef0123456789abcdef01234567:refs/heads/b",
    "git push origin $(git rev-parse HEAD):refs/heads/b",
])
def test_forms_with_undeterminable_files_stay_blocked(project, repos, form):
    clone, _ = repos
    scoped(clone)
    sha = commit(clone, "docs/free.md")  # would pass, if the form could be read
    cmd = f"cd {clone.as_posix()} && " + form.format(sha=sha)
    assert denied(bash(cmd, project)), cmd
    (clone / "LOCK.w6.txt").unlink()
    assert not denied(bash(cmd, project)), cmd


def test_locks_without_a_protected_area_keep_blocking_every_push(project, repos):
    clone, _ = repos
    sha = commit(clone, "docs/free.md")
    whole = dict(FOREIGN)
    for name, fields in (("LOCK.txt", whole), ("LOCK.w6.txt", whole),  # no paths_version: whole directory
                         ("LOCK.w6.txt", {**whole, "paths_version": "1", "protected_paths": ""}),
                         ("LOCK.w6.txt", {**whole, "paths_version": "1", "protected_paths": "../x"}),
                         ("LOCK.w6.txt", {**whole, "paths_version": "2", "protected_paths": TASK}),
                         ("LOCK.user.txt", {"owner": "lukas", "paths_version": "1", "protected_paths": TASK})):
        write_lock(clone, name, **fields)
        assert denied(bash(push_of(clone, sha), project)), (name, fields)
        (clone / name).unlink()
    assert not denied(bash(push_of(clone, sha), project))


def test_a_remote_that_is_not_configured_keeps_the_push_blocked(project, repos):
    clone, _ = repos
    scoped(clone)
    sha = commit(clone, "docs/free.md")
    assert not denied(bash(push_of(clone, sha), project))
    git(clone, "remote", "remove", "origin")  # `origin` is no configured remote now: not determinable
    assert denied(bash(push_of(clone, sha), project))


def test_a_push_of_the_current_branch_is_read_from_head(project, repos):
    clone, _ = repos
    scoped(clone)
    commit(clone, "docs/free.md")
    # review: without a refspec push.default/remote.<r>.push/mirror decide what goes -- not determinable, blocked
    assert denied(bash(f"cd {clone.as_posix()} && git push origin", project))
    assert not denied(bash(f"cd {clone.as_posix()} && git push -u origin HEAD", project))
    commit(clone, TASK, "t")
    assert denied(bash(f"cd {clone.as_posix()} && git push origin", project))
    assert denied(bash(f"cd {clone.as_posix()} && git push -u origin HEAD", project))


def test_pushed_files_reads_the_commits_a_push_would_publish(project, repos):
    clone, _ = repos
    a = commit(clone, "a.py")
    commit(clone, "sub/b.py")
    assert lock_guard.pushed_files(clone, ["origin", "feat"]) == {"a.py", "sub/b.py"}
    assert lock_guard.pushed_files(clone, ["origin", f"{a}:refs/heads/x"]) == {"a.py"}
    assert lock_guard.pushed_files(clone, ["-u", "origin"]) is None  # review: no refspec
    assert lock_guard.pushed_files(clone, ["-u", "origin", "HEAD"]) == {"a.py", "sub/b.py"}
    assert lock_guard.pushed_files(clone, ["origin", "--force"]) is None
    assert lock_guard.pushed_files(clone, ["origin", "nosuchref"]) is None
    assert lock_guard.pushed_files(clone, None) is None and lock_guard.pushed_files(clone, []) is None


@pytest.mark.parametrize("config", [("push.default", "matching"), ("remote.origin.push", "refs/heads/*:refs/heads/*")])
def test_a_push_without_refspec_that_publishes_other_branches_stays_blocked(project, repos, config):
    """`git push origin` without a refspec publishes what push.default / remote.<name>.push decide; with `matching` or a
    configured push refspec that includes another branch, here `feat` with a change to the protected file (was
    fail-open). The guard therefore treats every push without a refspec as unresolved and keeps the lock blocking."""
    clone, _ = repos
    scoped(clone)
    commit(clone, TASK, "on feat")
    git(clone, "push", "-q", "origin", "feat")
    commit(clone, TASK, "unpublished change on feat")
    git(clone, "checkout", "-q", "main")
    commit(clone, "docs/free.md")
    assert lock_guard.pushed_files(clone, ["origin", "main"]) == {"docs/free.md"}
    assert denied(bash(f"cd {clone.as_posix()} && git push origin", project))  # no refspec: fail-closed in any mode
    git(clone, "config", *config)
    assert lock_guard.pushed_files(clone, ["origin"]) is None
    assert denied(bash(f"cd {clone.as_posix()} && git push origin", project))
    if config[0] == "push.default":  # an explicit refspec is still read; a configured remote.<name>.push stays closed
        assert not denied(bash(f"cd {clone.as_posix()} && git push origin main", project))
    else:
        assert denied(bash(f"cd {clone.as_posix()} && git push origin main", project))
