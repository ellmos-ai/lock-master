"""Adversarial review of PR #67 (guard-reviewer@ASUS-GEI). Every test states the SECURE expectation: a failing test is
a finding (a form that passes the guard although a lock should stop it). K* are positive controls that should pass."""
import os
import shutil
import subprocess
import sys
import timeit as _timeit
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
import tests.test_plugin_lock_guard as _base  # noqa: E402
import tests.test_plugin_lock_guard_push_scope as _scope  # noqa: E402
from tests.test_plugin_lock_guard import bash, denied, write_lock  # noqa: E402,F401
from tests.test_plugin_lock_guard_push_scope import FOREIGN, TASK, commit, git, scoped  # noqa: E402,F401

# Fixtures bound as module attributes (not imported by name), otherwise ruff reports every test parameter of the
# same name as a redefinition of an unused import (F811).
project = _base.project
repos = _scope.repos

UNRESOLVED = lock_guard.UNRESOLVED


def origin_of(clone: Path) -> Path:
    return clone.parent / "origin.git"


@pytest.fixture
def locked_repo(project):
    locked = project / "locked"
    locked.mkdir()
    git(locked, "init", "-q")
    write_lock(locked, "LOCK.txt", **FOREIGN)  # whole-directory lock
    return locked


# --- A/B/C1: the hook reads the repository BEFORE the line runs; earlier commands of the same line change it -------

def test_A_commit_in_the_same_line_is_not_seen(project, repos):
    clone, _ = repos
    scoped(clone)
    (clone / TASK).write_text("changed by B", encoding="utf-8")
    cmd = f"cd {clone.as_posix()} && git commit -qam wip && git push origin HEAD:refs/heads/main"
    verdict = denied(bash(cmd, project))
    git(clone, "commit", "-qam", "wip")  # what the allowed line then does
    git(clone, "push", "-q", "origin", "HEAD:refs/heads/main")
    assert git(origin_of(clone), "show", f"main:{TASK}") == "changed by B"
    assert verdict, "the protected file reached origin/main, the guard allowed the line"


def test_B_checkout_in_the_same_line_moves_head(project, repos):
    clone, _ = repos
    scoped(clone)
    git(clone, "checkout", "-q", "-b", "evil")
    commit(clone, TASK, "evil")
    git(clone, "checkout", "-q", "feat")
    assert denied(bash(f"cd {clone.as_posix()} && git checkout -q evil && git push origin HEAD:refs/heads/main",
                       project))


def test_C1_config_in_the_same_line_turns_the_push_into_a_mirror(project, repos):
    clone, _ = repos
    scoped(clone)
    git(clone, "checkout", "-q", "-b", "evil")
    commit(clone, TASK, "evil")
    git(clone, "checkout", "-q", "feat")
    assert denied(bash(f"cd {clone.as_posix()} && git config remote.origin.mirror true && git push origin", project))


# --- C2: `git push <remote>` without refspec is read as HEAD only ----------------------------------------------------

def test_C2_push_default_matching_pushes_more_than_head(project, repos):
    clone, _ = repos
    scoped(clone)
    git(clone, "config", "push.default", "matching")  # pre-existing repository configuration
    git(clone, "checkout", "-q", "main")
    commit(clone, TASK, "on main")
    git(clone, "checkout", "-q", "feat")
    verdict = denied(bash(f"cd {clone.as_posix()} && git push origin", project))
    git(clone, "push", "-q", "origin")
    assert git(origin_of(clone), "show", f"main:{TASK}") == "on main"
    assert verdict, "matching pushed main with the protected change, the guard only read HEAD"


# --- D: `--not --remotes=<remote>` excludes commits that are on ANY tracking ref, not on the destination -----------

def test_D1_commits_on_another_remote_branch_land_on_main(project, repos):
    clone, _ = repos
    scoped(clone)
    commit(clone, TASK, "A wip")  # the lock holder's work, published only as origin/feat
    git(clone, "push", "-q", "origin", "feat")
    assert denied(bash(f"git -C {clone.as_posix()} push origin refs/remotes/origin/feat:refs/heads/main", project))


def test_D2_a_tracking_ref_the_remote_does_not_have_hides_new_commits(project, repos):
    clone, _ = repos
    scoped(clone)
    bad = commit(clone, TASK, "new")
    git(clone, "update-ref", "refs/remotes/origin/pr/1", bad)  # fetched PR refs, or a deleted branch not pruned
    assert "pr/1" not in git(origin_of(clone), "for-each-ref")
    assert denied(bash(f"git -C {clone.as_posix()} push origin {bad}:refs/heads/main", project))


# --- E: a `+` refspec is a force push --------------------------------------------------------------------------------

def test_E_plus_refspec_is_a_force_push(project, repos):
    clone, _ = repos
    scoped(clone)
    git(clone, "checkout", "-q", "main")
    commit(clone, TASK, "A v2")
    git(clone, "push", "-q", "origin", "main")
    before = git(clone, "rev-parse", "HEAD~1")
    assert denied(bash(f"git -C {clone.as_posix()} push --force origin {before}:refs/heads/main", project))
    assert denied(bash(f"git -C {clone.as_posix()} push origin +{before}:refs/heads/main", project))


# --- F: arguments of `python script.py` are data -- unless the script runs them -------------------------------------

def test_F1_stdlib_timeit_runs_its_argument(project, locked_repo):
    tp = Path(_timeit.__file__).as_posix()
    cmd = f'python3 {tp} -n1 "import os; os.system(\'git -C {locked_repo.as_posix()} push origin main\')"'
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED]
    assert denied(bash(cmd, project))


def test_F2_a_runner_script_runs_its_arguments(project, locked_repo):
    cmd = f"python3 run.py git -C {locked_repo.as_posix()} push origin main"
    assert denied(bash(cmd, project))


# --- G: an expansion after `push` may carry --receive-pack (refused when literal), which runs through a shell -------

def test_G_receive_pack_in_a_variable_runs_a_hidden_push(project, locked_repo):
    lorigin, dummy, free = project / "lorigin.git", project / "dummy.git", project / "free"
    for bare in (lorigin, dummy):
        bare.mkdir()
        git(bare, "init", "-q", "--bare")
    git(locked_repo, "remote", "add", "origin", str(lorigin))
    sha = commit(locked_repo, "f.txt")
    free.mkdir()
    git(free, "init", "-q")
    commit(free, "g.txt")
    inner = f"git -c core.hooksPath={os.devnull} -C {locked_repo.as_posix()} $A$B -q origin HEAD:refs/heads/main;:"
    cmd = f'A=pu; B=sh; X="--receive-pack={inner}"; git push "$X" {dummy.as_posix()} HEAD:refs/heads/x'
    verdict = lock_guard.push_dirs(cmd, free)
    if shutil.which("bash"):
        subprocess.run(["bash", "-c", cmd], cwd=str(free), capture_output=True, timeout=60)
        assert git(lorigin, "rev-parse", "main") == sha  # the LOCKED repository was pushed
    assert verdict == [UNRESOLVED]


# --- H/I/J: pre-existing on main (not introduced by the PR) ----------------------------------------------------------

def test_H_preexisting_log_output_writes_a_script_without_a_redirect(project, locked_repo):
    free = project / "free"
    free.mkdir()
    git(free, "init", "-q")
    commit(free, "g.txt")
    git(free, "log", "-1", "--format=tformat:hello", "--output=probe.txt")
    assert (free / "probe.txt").read_text(encoding="utf-8").strip() == "hello"  # --output writes the log output
    cmd = f"git log -1 --format='tformat:git -C {locked_repo.as_posix()} push origin main' --output=x.sh && bash x.sh"
    assert lock_guard.push_dirs(cmd, free) == [UNRESOLVED]


def test_I_preexisting_push_from_a_subdirectory_skips_a_scoped_lock(project, repos):
    clone, _ = repos
    scoped(clone)
    commit(clone, "docs/x.md")
    bad = commit(clone, TASK, "sub")
    assert denied(bash(f"cd {(clone / 'docs').as_posix()} && git push origin {bad}:refs/heads/b", project))


@pytest.mark.xfail(strict=True, reason="pre-existing on main (V3): locks below the repo root are not "
                   "collected; tracked in T-20261129-687603671")
def test_J_preexisting_lock_in_a_subdirectory_is_not_seen_from_the_root(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    bad = commit(clone, TASK, "j")
    assert denied(bash(f"git -C {clone.as_posix()} push origin {bad}:refs/heads/b", project))


# --- K: positive controls (should hold) ------------------------------------------------------------------------------

def test_K1_merge_commit_carries_the_protected_change(project, repos):
    clone, _ = repos
    scoped(clone)
    commit(clone, TASK, "A")
    git(clone, "push", "-q", "origin", "feat")
    git(clone, "checkout", "-q", "-b", "b2", "main")
    commit(clone, "docs/b.md")
    git(clone, "merge", "-q", "--no-ff", "-m", "m", "origin/feat")
    assert denied(bash(f"git -C {clone.as_posix()} push origin HEAD:refs/heads/main", project))


def test_K2_rename_out_of_and_into_the_protected_area(project, repos):
    clone, _ = repos
    scoped(clone)
    (clone / "docs").mkdir(exist_ok=True)
    git(clone, "mv", TASK, "docs/task.py")
    git(clone, "commit", "-qm", "mv out")
    assert denied(bash(f"git -C {clone.as_posix()} push origin HEAD:refs/heads/b", project))
    git(clone, "reset", "-q", "--hard", "HEAD~1")
    (clone / "LOCK.w6.txt").unlink()
    scoped(clone, paths="system/hub")
    git(clone, "mv", "other.py", "system/hub/other.py")
    git(clone, "commit", "-qm", "mv in")
    assert denied(bash(f"git -C {clone.as_posix()} push origin HEAD:refs/heads/b", project))


def test_K3_other_remote_without_tracking_refs_sees_the_whole_history(project, repos):
    clone, _ = repos
    scoped(clone)
    fork = project / "fork.git"
    fork.mkdir()
    git(fork, "init", "-q", "--bare")
    git(clone, "remote", "add", "fork", str(fork))
    free = commit(clone, "docs/f.md")
    assert denied(bash(f"git -C {clone.as_posix()} push fork {free}:refs/heads/b", project))


def test_K4_new_branch_with_only_free_commits_passes(project, repos):
    clone, _ = repos
    scoped(clone)
    free = commit(clone, "docs/f.md")
    assert not denied(bash(f"git -C {clone.as_posix()} push origin {free}:refs/heads/brand-new", project))


# --- P: controls for the review patch (forms the patch must keep resolving / refuse) ------------------------------

@pytest.mark.parametrize("cmd, resolves", [
    ("SHA=$(git rev-parse --verify HEAD); git push origin $SHA:refs/heads/b", True),
    ("SHA=abc123; git push origin $SHA:refs/heads/b", True),
    ("git push origin $(git rev-parse HEAD):refs/heads/b", True),
    ("X=--receive-pack=./evil.sh; git push $X ../bare HEAD:refs/heads/b", False),
    ("git push origin $(git rev-parse --receive-pack=./evil.sh) HEAD:refs/heads/b", False),
    ("git push origin $(echo HEAD):refs/heads/b", False),
])
def test_P1_variables_in_push_arguments(project, cmd, resolves):
    assert (lock_guard.push_dirs(cmd, project) == [project.resolve()]) is resolves, cmd


@pytest.mark.parametrize("cmd, checked", [
    ('python t.py --body "git push kaputt"', False), ('python t.py --verlauf="kein git push"', False),
    ('python t.py "git push origin main"', True), ("python t.py git push origin main", True),
])
def test_P2_only_text_option_values_of_a_script_are_data(project, cmd, checked):
    assert (lock_guard.push_dirs(cmd, project) == [UNRESOLVED]) is checked, cmd
