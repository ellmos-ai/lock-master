"""T-20261129-917733573 / T-20261129-540562732: what the guard does NOT loosen. Variables and `$(...)` in a push
argument, text about a push in `python script.py --body`, and a push that does not publish a protected path stay
exactly as strict as on main (the three relaxations were taken out of #67 after three adversarial reviews; they are
deferred in T-20261129-540562732). Also the read-only git calls that are data, and the fixtures other tests use."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
from tests.test_plugin_lock_guard import bash, clone_and_worktree, denied, git_run, project, write_lock  # noqa: E402,F401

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


# --- resolution: expansions in the arguments and text in script arguments stay unresolved, as on main -------------

@pytest.mark.parametrize("cmd", [
    "SHA=abc; git push origin $SHA:refs/heads/b", "git push origin $SHA:refs/heads/b",
    "SHA=$(git rev-parse HEAD) && git push origin $SHA:refs/heads/b", "git push origin $(git rev-parse HEAD):b",
    "GIT_DIR=/x; git push origin $SHA:b", "HOME=/x; git push origin $SHA:b", "export GIT_DIR=/x; git push origin $SHA:b",
    "CDPATH=/x; cd y && git push origin $SHA:b", "git push origin --receive-pack=$X", "git push origin $X --exec=y",
    "git push origin $(echo --receive-pack=x) -$X", "git push origin $(echo git push)",
    "git -C $D push origin $SHA:b", "git $SUB origin $SHA:b", "cd $D && git push origin $SHA:b",
    "git push origin ${SHA:-x}:b", "git push origin $'\\x2d\\x2dexec=y'", "git push origin ~/x $SHA",
    "x=pu; y=sh; git $x$y origin $SHA:b", "SHA=$(git push); git push origin $SHA:b",
])
def test_expansions_in_a_push_stay_unresolved(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", [
    'python ticket_writer.py --titel t --body "after git push the hook fails"',
    'python -X utf8 lib/ticket_note.py x.txt --verlauf "kein git push mehr"',
    "python3 w.py --body \"$(cat <<'EOF'\nthe hook blocks git push\nEOF\n)\"",
    "python -c \"import os; os.system('git push')\"", "python -m pytest -k push", "python do_push.py",
    "python - <<'EOF'\nimport os\nos.system('git push')\nEOF", "python w.py && echo 'git push' | sh",
    "python w.py | sh -c 'git push'", "python $S --body 'git push'", "python -u -c 'x' w.py 'git push'",
    "node w.js --body 'git push'", "python w.py <<< 'git push' | sh",
])
def test_text_about_a_push_in_an_interpreter_line_stays_checked(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", [
    "git worktree add -b fix/T-1-push-guard-resolution ../wt origin/main",
    "git rev-parse --verify origin/fix-push-x", "git rev-list --count origin/push-x..HEAD",
    "git merge-base HEAD origin/push-x",
])
def test_read_only_git_calls_are_data(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [], cmd
    assert not denied(bash(cmd, project))


@pytest.mark.parametrize("sub", ["log -1", "rev-parse", "worktree list", "diff"])
def test_output_option_makes_a_data_command_a_writing_one(project, sub):
    text = "git -C /x push origin main"  # without --output the text is just an argument of a read-only git call
    assert lock_guard.push_dirs(f"git {sub} '{text}'", project) == [], sub
    cmd = f"git {sub} '{text}' --output=x.sh && bash x.sh"
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


@pytest.mark.parametrize("cmd", ["echo ${X:=--receive-pack=y}; git push \"$X\" ../d HEAD:x", "echo ${X=a}; git push origin main"])
def test_assigning_expansion_is_not_a_plain_word(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd


def test_foreign_lock_denies_a_variable_refspec(project, clone_and_worktree):
    clone, wt = clone_and_worktree
    cmd = f"SHA=$(git rev-parse HEAD) && cd {wt.as_posix()} && git push origin $SHA:refs/heads/side"
    assert denied(bash(cmd, project))  # unresolved, with or without a lock
    write_lock(clone, "LOCK.txt", **FOREIGN)
    assert denied(bash(cmd, project))


# --- protected_paths: a scoped lock blocks every push from its repository, as on main ------------------------------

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


def test_scoped_lock_blocks_a_push_whether_or_not_it_publishes_a_protected_path(project, repos):
    clone, _ = repos
    scoped(clone)
    free = commit(clone, "docs/new.md")  # this push does not touch task.py: blocked all the same
    assert denied(bash(push_of(clone, free), project))
    assert denied(bash(f"cd {clone.as_posix()} && git push origin {free}:refs/heads/b 2>&1 | tail -3", project))
    assert denied(bash(f"cd {clone.as_posix()} && git push -u origin HEAD", project))
    assert denied(bash(push_of(clone, commit(clone, TASK, "changed")), project))
    assert denied(bash(push_of(clone, "main"), project))  # nothing new at all
    (clone / "LOCK.w6.txt").unlink()
    assert not denied(bash(push_of(clone, free), project))


def test_scoped_lock_in_the_main_clone_blocks_the_worktrees_push(project, repos):
    clone, wt = repos
    scoped(clone)
    free = commit(wt, "docs/wt.md")
    assert denied(bash(f"cd {wt.as_posix()} && git push origin {free}:refs/heads/side", project))
    assert denied(bash(push_of(wt, free, "side"), project))


@pytest.mark.parametrize("form", [
    "git push", "git push --force origin {sha}:refs/heads/b",
    "git push --all origin", "git push --tags origin", "git push origin --delete b", "git push origin :b",
    "git push origin {sha}:refs/heads/b {sha}:refs/heads/c --force-with-lease", "git push origin +{sha}:refs/heads/b",
    "git push file:///nowhere {sha}:refs/heads/b", "git push nosuchremote {sha}:refs/heads/b",
    "git push origin 0123456789abcdef0123456789abcdef01234567:refs/heads/b",
])
def test_forms_stay_blocked_under_a_scoped_lock(project, repos, form):
    clone, _ = repos
    scoped(clone)
    sha = commit(clone, "docs/free.md")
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


def test_a_push_from_a_subfolder_sees_the_roots_locks(project, repos):
    clone, _ = repos
    scoped(clone)
    sub = clone / "docs"
    sub.mkdir(exist_ok=True)
    free = commit(clone, "docs/x.md")
    assert denied(bash(f"cd {sub.as_posix()} && git push origin {free}:refs/heads/b", project))
    (clone / "LOCK.w6.txt").unlink()
    assert not denied(bash(f"cd {sub.as_posix()} && git push origin {free}:refs/heads/b", project))
