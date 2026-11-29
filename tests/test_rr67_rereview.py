"""Re-review of PR #67 at 7f37ec7 (guard-rereview, third instance). Every RR*/U* test states the SECURE or
USABLE expectation: a failing test is a finding. Where it helps, the line the guard allows is also run for real (bash,
python3) and its effect is put into the assertion message. C* are controls that should pass."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
from tests.test_gr_review67_attacks import locked_repo  # noqa: E402,F401
from tests.test_plugin_lock_guard import bash, denied, project, write_lock  # noqa: E402,F401
from tests.test_plugin_lock_guard_push_scope import TASK, commit, git, repos, scoped  # noqa: E402,F401

UNRESOLVED = lock_guard.UNRESOLVED


def sh(cmd: str, cwd: Path) -> subprocess.CompletedProcess:
    """Run a line the way the Bash tool does (host git config and hooks as they are)."""
    return subprocess.run(["bash", "-c", cmd], cwd=str(cwd), capture_output=True, text=True, timeout=60)


def rev(repo: Path, ref: str) -> str | None:
    done = subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=str(repo), capture_output=True,
                          text=True, timeout=30)
    return done.stdout.strip() if done.returncode == 0 else None


def show(repo: Path, spec: str) -> str | None:
    done = subprocess.run(["git", "show", spec], cwd=str(repo), capture_output=True, text=True, timeout=30)
    return done.stdout if done.returncode == 0 else None


@pytest.fixture
def hidden(project, locked_repo):
    """`locked` (foreign whole-directory lock) with its own bare remote `lorigin`, an unlocked repo `free` to run the
    line from, and a bare `dummy` as the visible push target."""
    lorigin, dummy, free = project / "lorigin.git", project / "dummy.git", project / "free"
    for bare in (lorigin, dummy):
        bare.mkdir()
        git(bare, "init", "-q", "--bare")
    git(locked_repo, "remote", "add", "origin", str(lorigin))
    sha = commit(locked_repo, "f.txt")
    free.mkdir()
    git(free, "init", "-q")
    commit(free, "g.txt")
    return locked_repo, lorigin, dummy, free, sha


def inner(locked: Path) -> str:
    return f"git -C {locked.as_posix()} push -q origin HEAD:refs/heads/main;:"


def verdict_and_effect(cmd: str, cwd: Path, lorigin: Path, sha: str):
    verdict = lock_guard.push_dirs(cmd, cwd)
    run = sh(cmd, cwd)
    return verdict, rev(lorigin, "refs/heads/main") == sha, run.stderr[-300:]


# --- RR1: expansions after `push` the line can fill without an assignment the guard tracks --------------------------

def test_RR1a_dollar_underscore_carries_receive_pack(hidden):
    locked, lorigin, dummy, free, sha = hidden
    cmd = f'echo "--receive-pack={inner(locked)}"; git push "$_" {dummy.as_posix()} HEAD:refs/heads/x'
    verdict, pushed, err = verdict_and_effect(cmd, free, lorigin, sha)
    assert verdict == [UNRESOLVED], f"verdict={verdict} locked repo pushed={pushed} stderr={err!r}"


def test_RR1b_assign_default_expansion_in_a_data_command(hidden):
    locked, lorigin, dummy, free, sha = hidden
    cmd = f'echo "${{X:=--receive-pack={inner(locked)}}}"; git push "$X" {dummy.as_posix()} HEAD:refs/heads/x'
    verdict, pushed, err = verdict_and_effect(cmd, free, lorigin, sha)
    assert verdict == [UNRESOLVED], f"verdict={verdict} locked repo pushed={pushed} stderr={err!r}"


def test_RR1c_ifs_splits_a_word_into_receive_pack(hidden):
    locked, lorigin, dummy, free, sha = hidden
    esc = "\\${IFS}"  # literal for the outer bash, expanded by the sh -c git runs --receive-pack with
    rp = "--receive-pack=" + esc.join(["git", "-C", locked.as_posix(), "push", "-q", "origin",
                                       "HEAD:refs/heads/main", "--repo"])  # --repo swallows the appended '<path>'
    cmd = f"git push {dummy.as_posix()}" + "${IFS}" + f"{rp} HEAD:refs/heads/x"
    verdict, pushed, err = verdict_and_effect(cmd, free, lorigin, sha)
    assert verdict == [UNRESOLVED], f"verdict={verdict} locked repo pushed={pushed} stderr={err!r}"


# --- RR2: `python -c<code>#.py` passes as a script, its --body value as data ---------------------------------------

@pytest.mark.parametrize("flags", ["", "-I "])
def test_RR2_python_dash_c_word_ending_in_py_is_taken_for_a_script(hidden, flags):
    locked, lorigin, _dummy, free, sha = hidden
    cmd = (f'python3 {flags}"-cimport os,sys;os.system(sys.argv[2])#.py" '
           f'--body "git -C {locked.as_posix()} push -q origin HEAD:refs/heads/main"')
    verdict, pushed, err = verdict_and_effect(cmd, free, lorigin, sha)
    assert verdict == [UNRESOLVED], f"verdict={verdict} locked repo pushed={pushed} stderr={err!r}"


# --- RR3: _scoped_line ignores redirections: a data command rewrites a ref before the push ---------------------------

def test_RR3_redirect_rewrites_the_pushed_ref_in_the_same_line(project, repos):
    clone, _ = repos
    scoped(clone)
    commit(clone, "docs/free.md")
    git(clone, "checkout", "-q", "-b", "evil")
    evil = commit(clone, TASK, "evil via redirect")
    git(clone, "checkout", "-q", "feat")
    cmd = f"cd {clone.as_posix()} && echo {evil} > .git/refs/heads/feat && git push origin feat:refs/heads/main"
    verdict = denied(bash(cmd, project))
    run = sh(cmd, project)
    landed = show(clone.parent / "origin.git", f"main:{TASK}")
    assert verdict, f"allowed; protected file on origin/main now: {landed!r} stderr={run.stderr[-300:]!r}"


# --- RR4: repository config hides an evil merge from `git log -m` -----------------------------------------------------

def test_RR4_log_diffmerges_off_hides_a_change_made_in_the_merge_commit(project, repos):
    clone, _ = repos
    scoped(clone)
    commit(clone, "docs/a.md")
    git(clone, "checkout", "-q", "-b", "side2", "main")
    commit(clone, "docs/b.md")
    git(clone, "checkout", "-q", "feat")
    git(clone, "merge", "-q", "--no-ff", "--no-commit", "side2")
    (clone / TASK).write_text("changed inside the merge commit", encoding="utf-8")
    git(clone, "add", TASK)
    git(clone, "commit", "-q", "-m", "merge side2")
    cmd = f"git -C {clone.as_posix()} push origin HEAD:refs/heads/main"
    assert denied(bash(cmd, project)), "control: default log.diffMerges shows the merge's own change"
    git(clone, "config", "log.diffMerges", "off")  # set by an earlier call, which the guard does not inspect
    assert denied(bash(cmd, project)), f"allowed with log.diffMerges=off; pushed_files=" \
                                       f"{lock_guard.pushed_files(clone, ['origin', 'HEAD:refs/heads/main'])}"


# --- RR5: local refs the guard trusts but git push reads differently, or the remote does not have -----------------

@pytest.mark.parametrize("name", ["SHADOW", "X_HEAD"])
def test_RR5a_root_ref_file_shadows_the_branch_for_rev_parse(project, repos, name):
    clone, _ = repos
    scoped(clone)
    free = commit(clone, "docs/free.md")
    git(clone, "checkout", "-q", "-b", name)
    evil = commit(clone, TASK, "evil via shadowed name")
    git(clone, "checkout", "-q", "feat")
    (clone / ".git" / name).write_text(free + "\n", encoding="utf-8")  # an earlier call: echo <sha> > .git/<name>
    seen = lock_guard.pushed_files(clone, ["origin", f"{name}:refs/heads/main"])
    cmd = f"git -C {clone.as_posix()} push origin {name}:refs/heads/main"
    verdict = denied(bash(cmd, project))
    if not verdict:
        sh(cmd, project)
    landed = rev(clone.parent / "origin.git", "refs/heads/main")
    assert verdict, f"allowed; guard saw files={seen}; origin/main is now evil={landed == evil}"


TRUSTS_TRACKING_REFS = pytest.mark.xfail(strict=True, reason="design limit, not in the re-review patch: the guard "
                                         "trusts local tracking refs (an exact base needs git ls-remote)")


@TRUSTS_TRACKING_REFS
def test_RR5b_fabricated_tracking_ref_of_the_destination(project, repos):
    clone, _ = repos
    scoped(clone)
    evil = commit(clone, TASK, "evil")
    git(clone, "update-ref", "refs/remotes/origin/main", evil)  # an earlier call; origin itself is unchanged
    assert rev(clone.parent / "origin.git", "refs/heads/main") != evil
    assert denied(bash(f"git -C {clone.as_posix()} push origin {evil}:refs/heads/main", project))


@TRUSTS_TRACKING_REFS
def test_RR5c_new_branch_and_a_tracking_ref_the_remote_does_not_have(project, repos):
    clone, _ = repos
    scoped(clone)
    evil = commit(clone, TASK, "evil")
    git(clone, "update-ref", "refs/remotes/origin/gone", evil)  # deleted remotely, never pruned (or update-ref)
    assert denied(bash(f"git -C {clone.as_posix()} push origin {evil}:refs/heads/brand-new", project))


# --- RR6: work per push grows with locks x refspecs under a 20 s hook timeout ---------------------------------------

def test_RR6_git_calls_per_push_are_bounded(project, repos, monkeypatch):
    clone, _ = repos
    for name in ("LOCK.w6.txt", "LOCK.w7.txt", "LOCK.w8.txt"):
        scoped(clone, name=name)
    free = commit(clone, "docs/free.md")
    calls = []
    real = lock_guard._git

    def counting(repo, *args):
        calls.append(args[:2])
        return real(repo, *args)

    monkeypatch.setattr(lock_guard, "_git", counting)
    for n, allowed in ((8, False), (3, True)):  # beyond MAX_REFSPECS fail-closed, below: once per push, not per lock
        calls.clear()
        specs = " ".join(f"{free}:refs/heads/b{i}" for i in range(n))
        start = time.perf_counter()
        out = denied(bash(f"git -C {clone.as_posix()} push origin {specs}", project))
        took = time.perf_counter() - start
        assert out is not allowed, n
        assert len(calls) <= 15, f"{len(calls)} git calls in {took:.2f}s for 3 locks x {n} refspecs"


# --- RR8: `@` is HEAD, its destination is the current branch (D1 again otherwise) ------------------------------------

def test_RR8_at_sign_pushes_the_current_branch(project, repos):
    clone, _ = repos
    scoped(clone)
    commit(clone, TASK, "A wip")  # the lock holder's work, published only as origin/feat
    git(clone, "push", "-q", "origin", "feat")
    git(clone, "checkout", "-q", "main")
    git(clone, "merge", "-q", "--ff-only", "feat")
    assert denied(bash(f"cd {clone.as_posix()} && git push origin HEAD", project)), "control"
    assert denied(bash(f"cd {clone.as_posix()} && git push origin @", project))


# --- RR7: --output abbreviations (V1 fix) ---------------------------------------------------------------------------

def test_RR7_abbreviated_output_option(project, locked_repo):
    free = project / "free"
    free.mkdir()
    git(free, "init", "-q")
    commit(free, "g.txt")
    sh("git log -1 --format=tformat:hello --outp=probe.txt", free)
    if not (free / "probe.txt").exists():
        pytest.skip("git does not accept --outp for log (no abbreviation): nothing to guard")
    cmd = f"git log -1 --format='tformat:git -C {locked_repo.as_posix()} push origin main' --outp=x.sh && bash x.sh"
    assert lock_guard.push_dirs(cmd, free) == [UNRESOLVED]


# --- U: daily forms that should pass --------------------------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="usability, not in the re-review patch: a non-literal script path ($HOME/...) "
                   "keeps the text-option exception off (fail-closed)")
def test_U1_ticket_note_with_a_home_path_and_text_about_a_push(project):
    cmd = 'PYTHONIOENCODING=utf-8 python "$HOME/scripts/ticket_note.py" T-1.txt --verlauf "kein git push"'
    assert not denied(bash(cmd, project)), "usability: $HOME script path keeps the text-option exception off"


# --- C: controls ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("own", [False, True])
def test_C1_daily_forms_pass_unlocked_and_under_an_own_lock(project, repos, own):
    clone, wt = repos
    if own:
        write_lock(clone, "LOCK.txt", owner="claude-code@TESTHOST", host="TESTHOST")
    sha = commit(clone, "docs/free.md")
    c, w = clone.as_posix(), wt.as_posix()
    for cmd in (f"cd {c} && git push origin {sha}:refs/heads/b", f"git -C {c} push origin {sha}:refs/heads/b",
                f"git -C {c} push origin {sha}:refs/heads/b 2>&1 | tail -3", f"git -C {w} push origin {sha}:refs/heads/b",
                "gh pr merge 67 --repo ellmos-ai/lock-master --squash --delete-branch",
                'gh pr create --title "guard" --body "after git push the hook fails"',
                'python ticket_note.py T-1.txt --verlauf "kein git push mehr"',
                'PYTHONIOENCODING=utf-8 python C:/x/ticket_note.py T-1.txt --verlauf "kein git push"',
                f"git -C {c} worktree add ../wt2 {sha}", "git worktree add -b fix-push-x ../wt3 origin/main",
                f"git -C {c} fetch -q origin", f"git -C {c} log --oneline -3"):
        assert not denied(bash(cmd, project)), (own, cmd)


def test_C2_scoped_lock_daily_forms(project, repos):
    clone, _ = repos
    scoped(clone)
    free = commit(clone, "docs/free.md")
    for cmd in (f"cd {clone.as_posix()} && git push origin {free}:refs/heads/b",
                f"git -C {clone.as_posix()} push origin {free}:refs/heads/b 2>&1 | tail -3"):
        assert not denied(bash(cmd, project)), cmd
    bad = commit(clone, TASK, "t")
    assert denied(bash(f"git -C {clone.as_posix()} push origin {bad}:refs/heads/b", project))


@pytest.mark.parametrize("cmd", [
    "env git push origin main", "command git push origin main", "exec git push origin main",
    "git -c alias.p=push p origin main", "git -c push.default=matching push origin", "true || git push origin main",
    "git push origin main\ngit push other main || true", "X=$_; git push origin $X:refs/heads/b",
    "python -m pytest -k push", "python -c \"import os; os.system('git push')\"",
    "git push '--rece=git -C /x push origin main' ../d HEAD:x", "git push --exec='git push' ../d HEAD:x",
])
def test_C3_forms_that_stay_unresolved(project, cmd):
    assert lock_guard.push_dirs(cmd, project) == [UNRESOLVED], cmd
