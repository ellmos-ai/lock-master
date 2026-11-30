"""Regressions from the second-instance review of PR #71 (head 865caf7): its 34 probes, named after what they guard,
and one test per fix. Guideline of the fix round: stricter than main only where a foreign lock is involved; a push
stays as fail-closed in PowerShell as in Bash (an unresolvable push is denied with or without a lock)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))

import lock_guard  # noqa: E402
import lock_scan  # noqa: E402
from tests.test_plugin_lock_guard import bash, denied, project, write_lock  # noqa: E402,F401
from tests.test_plugin_lock_guard_push_scope import FOREIGN, TASK, commit, git, repos, scoped  # noqa: E402,F401

UNRESOLVED = lock_guard.UNRESOLVED
FOLLOW_UP = "documented open way, README 'Known open ways' (T-20261129-107563884 K2)"


def ps(cmd: str, cwd: Path) -> dict:
    return {"tool_name": "PowerShell", "cwd": str(cwd), "tool_input": {"command": cmd}}


def push_of(repo: Path, sha: str, branch: str = "b") -> str:
    return f"git -C {repo.as_posix()} push origin {sha}:refs/heads/{branch}"


def walk_never_completes(monkeypatch):
    monkeypatch.setattr(lock_scan, "_descendant_locks",
                        lambda *a, **k: lock_scan.DescendantResult([], False, "walk-timeout"))


# --- probes: a push PowerShell reads differently from the text (L1-L3) ------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "g‘’it pu‘’sh origin main",  # L1: typographic quotes are quotes, git gets `push`
    'git "`u{70}ush" origin main',  # L2: `u{70} is p inside double quotes
    "$env:RVY='sh'; git --% pu%RVY% origin main",  # L3: after --% the program gets %RVY% expanded: push
])
def test_a_push_spelled_the_way_powershell_reads_it_is_seen_under_a_foreign_lock(project, cmd):
    write_lock(project, "LOCK.txt", **FOREIGN)
    assert denied(ps(cmd, project)), cmd


def test_a_git_call_behind_the_stop_parsing_token_is_an_unresolved_push(project, tmp_path_factory):
    free = tmp_path_factory.mktemp("free")
    calls = lock_guard.calls(ps(f"git -C {project.as_posix()} --% pu%X% origin main", free))
    assert ("push", UNRESOLVED, None) in calls  # like `git $sub` in Bash: denied with or without a lock
    assert lock_guard.calls(ps("Set-Content --% a b", free)) == [("edit", UNRESOLVED, None)]  # no git: an unread write


# --- probes: a write parameter spelled with a dash PowerShell accepts (L4) --------------------------------------------

@pytest.mark.parametrize("cmd", [
    "Remove-Item –Path {f} -Force", "Set-Content –Path {f} –Value x", "Remove-Item —LiteralPath {f}",
    "Remove-Item ―Path {f}", 'pwsh –Command "Remove-Item {f}"',
])
def test_a_parameter_with_an_en_or_em_dash_names_the_path_it_writes(project, tmp_path_factory, cmd):
    write_lock(project, "LOCK.txt", **FOREIGN)
    free = tmp_path_factory.mktemp("free")  # the agent stands outside the locked tree
    text = cmd.format(f=str(project / "src" / "a.py"))
    assert denied(ps(text, free)), text


@pytest.mark.xfail(strict=True, reason=f"K2, pre-existing on main: cmd.exe removes ^, the letters never appear; {FOLLOW_UP}")
@pytest.mark.parametrize("payload", [lambda p: ps("cmd /c g^it pu^sh origin main", p),
                                     lambda p: bash('cmd //c "g^it pu^sh origin main"', p)], ids=["ps", "bash"])
def test_a_push_spelled_with_cmd_carets_is_seen_under_a_foreign_lock(project, payload):
    write_lock(project, "LOCK.txt", **FOREIGN)
    assert denied(payload(project))


# --- probes: what a push publishes (L5, L6, K1 fixed) -----------------------------------------------------------------

def test_a_fast_forward_of_main_to_a_published_feature_branch_is_seen(project, repos):
    clone, _ = repos
    commit(clone, TASK, "feature change under system/")
    git(clone, "push", "-q", "origin", "feat")  # setup, not guarded: someone published the feature branch earlier
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(f"git -C {clone.as_posix()} push origin feat:refs/heads/main", project))


def test_a_force_rewind_of_main_that_reverts_the_locked_area_is_seen(project, repos):
    clone, _ = repos
    old = git(clone, "rev-parse", "main")
    git(clone, "checkout", "-q", "main")
    commit(clone, TASK, "locked work on main")
    git(clone, "push", "-q", "origin", "main")
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(f"git -C {clone.as_posix()} push --force origin {old}:refs/heads/main", project))


# --- L5/L6 fix: the tree diff per target ref (T-20261129-107563884) ---------------------------------------------------

def test_a_forced_rewind_without_any_lock_passes_even_in_a_tree_too_large_to_walk(project, repos, monkeypatch):
    clone, _ = repos
    old = git(clone, "rev-parse", "main")
    git(clone, "checkout", "-q", "main")
    commit(clone, TASK, "work on main")
    git(clone, "push", "-q", "origin", "main")
    walk_never_completes(monkeypatch)  # as in bach: a push with unknown paths would be denied
    assert lock_guard.pushed_paths(clone, ["--force", "origin", f"{old}:refs/heads/main"]) == {TASK}
    assert not denied(bash(f"git -C {clone.as_posix()} push --force origin {old}:refs/heads/main", project))
    assert not denied(bash(f"git -C {clone.as_posix()} push origin +{old}:main", project))


def test_a_new_branch_counts_its_new_commits_only(project, repos, monkeypatch):
    """A new branch has no remote-tracking ref and moves no branch of the remote: its new commits are all it publishes.
    A diff against the merge base with main would also count what origin/feat published before (here under system/)."""
    clone, _ = repos
    commit(clone, TASK, "published on feat")
    git(clone, "push", "-q", "origin", "feat")
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    walk_never_completes(monkeypatch)
    docs = commit(clone, "docs/new.md")
    assert lock_guard.pushed_paths(clone, ["origin", f"{docs}:refs/heads/fresh"]) == {"docs/new.md"}
    assert not denied(bash(push_of(clone, docs, "fresh"), project))
    assert denied(bash(push_of(clone, commit(clone, "system/hub/new.py"), "fresh"), project))


def test_a_plain_push_of_a_branch_fast_forwarded_to_published_commits_is_seen(project, repos, monkeypatch):
    """L5 without refspec: `git push` goes to HEAD@{push}; `git push origin HEAD` to the branch of the same name."""
    clone, _ = repos
    commit(clone, TASK, "feature change under system/")
    git(clone, "push", "-q", "origin", "feat")
    git(clone, "checkout", "-q", "main")
    git(clone, "merge", "-q", "--ff-only", "feat")
    git(clone, "branch", "-q", "-u", "origin/main")
    walk_never_completes(monkeypatch)
    assert not denied(bash(f"git -C {clone.as_posix()} push", project))  # no lock: no new denial
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(f"git -C {clone.as_posix()} push", project))
    assert denied(bash(f"git -C {clone.as_posix()} push origin HEAD", project))


def test_a_target_whose_remote_tracking_ref_is_gone(project, repos, monkeypatch):
    """After `git branch -dr` (a prune, a single-branch clone) an existing branch looks new. A plain push may only move
    it forward, so its new commits are read as for a new branch; a forced one may overwrite what the clone does not
    know: unknown paths, the walk decides (a lock below the root denies; a tree too large to walk denies, with a way)."""
    clone, _ = repos
    old = git(clone, "rev-parse", "main")
    git(clone, "push", "-q", "origin", "feat")  # `old` stays known through origin/feat: no new commit in the rewind
    git(clone, "checkout", "-q", "main")
    commit(clone, TASK, "locked work on main")
    git(clone, "push", "-q", "origin", "main")
    git(clone, "branch", "-q", "-dr", "origin/main")
    rewind = f"git -C {clone.as_posix()} push --force origin {old}:refs/heads/main"
    assert lock_guard.pushed_paths(clone, ["--force", "origin", f"{old}:refs/heads/main"]) is None
    assert lock_guard.pushed_paths(clone, ["origin", f"{old}:refs/heads/main"]) == set()
    assert not denied(bash(rewind, project))  # no lock: the walk finds none
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(rewind, project))
    assert denied(bash(push_of(clone, commit(clone, TASK, "more"), "main"), project))  # plain: its new commit
    (clone / "system" / "LOCK.txt").unlink()
    walk_never_completes(monkeypatch)
    reason = lock_guard.pretooluse(bash(rewind, project))["hookSpecificOutput"]["permissionDecisionReason"]
    assert "`git fetch` first" in reason


@pytest.mark.xfail(strict=True, reason="known limit: without its remote-tracking ref an existing branch reads as new")
def test_a_fast_forward_to_published_commits_of_a_branch_whose_tracking_ref_is_gone_is_seen(project, repos):
    clone, _ = repos
    commit(clone, TASK, "feature change under system/")
    git(clone, "push", "-q", "origin", "feat")
    git(clone, "branch", "-q", "-dr", "origin/main")
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(f"git -C {clone.as_posix()} push origin feat:refs/heads/main", project))


def test_a_moved_tag_is_read_like_a_rewind(project, repos):
    """Tags have no remote-tracking refs, and git moves one only by force: a forced tag push has unknown paths."""
    clone, _ = repos
    old = git(clone, "rev-parse", "main")
    git(clone, "tag", "v1", commit(clone, TASK, "tagged work"))
    git(clone, "push", "-q", "origin", "feat", "v1")
    git(clone, "tag", "-f", "v1", old)
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    for form in ("push --force origin v1", "push origin +refs/tags/v1:refs/tags/v1", "push --force origin --tags",
                 "push -f --all origin"):
        assert denied(bash(f"git -C {clone.as_posix()} {form}", project)), form
    assert not denied(bash(push_of(clone, commit(clone, "docs/t.md"), "x").replace("heads/x", "tags/v2"), project))


def test_a_mirror_configuration_is_read_like_the_mirror_option(project, repos):
    clone, _ = repos
    assert lock_guard.pushed_paths(clone, ["origin"]) is not None
    git(clone, "config", "remote.origin.mirror", "true")
    assert lock_guard.pushed_paths(clone, ["origin"]) is None


# --- fix round after the second-instance review of PR #73 (B1, B2, lease rule, K1) -----------------------------------
# Where git's own effect is the point, the push is then really done into the temp origin: git moves the ref, so a
# passing guard check is no reading of a push that git would refuse anyway.

FOLLOW_UP_73 = "T-20261129-107563884 (follow-up from the review of PR #73)"


def origin_sha(clone: Path, ref: str) -> str:
    return git(clone.parent / "origin.git", "rev-parse", ref)


def published_feature(clone: Path) -> str:
    sha = commit(clone, TASK, "feature change under system/")
    git(clone, "push", "-q", "origin", "feat")
    return sha


def locked_work_on_main(clone: Path) -> str:
    """main gets the locked change and is published; returns the main before it (known through origin/main)."""
    old = git(clone, "rev-parse", "main")
    git(clone, "checkout", "-q", "main")
    commit(clone, TASK, "locked work on main")
    git(clone, "push", "-q", "origin", "main")
    return old


def other_clone(clone: Path) -> Path:
    other = clone.parent / "other"
    git(clone.parent, "clone", "-q", "-b", "main", str(clone.parent / "origin.git"), str(other))
    return other


def git_rc(repo: Path, *args: str) -> int:
    return subprocess.run(["git", "-c", f"core.hooksPath={os.devnull}", *args], cwd=str(repo), capture_output=True,
                          timeout=30).returncode


def test_a_destination_spelled_heads_is_read_as_the_branch(project, repos):
    """B2: git matches a destination by the rev-parse rules, `refs/%s` first: heads/main is refs/heads/main."""
    clone, _ = repos
    feat = published_feature(clone)
    git(clone, "checkout", "-q", "main")
    git(clone, "merge", "-q", "--ff-only", "feat")
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    for form in ("feat:heads/main", "heads/main", "feat:refs/heads/main"):
        assert lock_guard.pushed_paths(clone, ["origin", form]) == {TASK}, form
        assert denied(bash(f"git -C {clone.as_posix()} push origin {form}", project)), form
    git(clone, "push", "-q", "origin", "feat:heads/main")
    assert origin_sha(clone, "refs/heads/main") == feat


def test_a_forced_matching_push_without_refspec_is_unknown(project, repos):
    """B1: push.default=matching pushes every branch the remote has; forced, it rewinds main from a feature branch."""
    clone, _ = repos
    old = locked_work_on_main(clone)
    git(clone, "reset", "-q", "--hard", old)
    git(clone, "checkout", "-q", "feat")
    git(clone, "push", "-q", "origin", "feat")
    git(clone, "config", "push.default", "matching")
    assert lock_guard.pushed_paths(clone, ["origin"]) is not None  # plain: no new denial
    for rest in (["-f"], ["--force-with-lease"], ["-f", "origin"]):
        assert lock_guard.pushed_paths(clone, rest) is None, rest
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(f"git -C {clone.as_posix()} push -f", project))
    git(clone, "push", "-q", "-f")
    assert origin_sha(clone, "refs/heads/main") == old


def test_every_value_of_remote_push_counts(project, repos):
    """B1: a `+` in any remote.*.push value forces, not only in the last one (a multi-valued key). F1: the values are
    read like refspecs of the line, so the rewind of main shows in its tree diff."""
    clone, _ = repos
    old = locked_work_on_main(clone)
    git(clone, "branch", "-q", "old", old)
    git(clone, "checkout", "-q", "feat")
    git(clone, "push", "-q", "origin", "feat")
    git(clone, "config", "--add", "remote.origin.push", "+refs/heads/old:refs/heads/main")
    git(clone, "config", "--add", "remote.origin.push", "refs/heads/feat:refs/heads/feat")
    assert lock_guard.pushed_paths(clone, ["origin"]) == {TASK}
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(f"git -C {clone.as_posix()} push", project))
    git(clone, "push", "-q")
    assert origin_sha(clone, "refs/heads/main") == old


def test_a_bare_lease_only_creates_a_branch_this_clone_does_not_track(project, repos):
    """The lease rule rests on git: a bare --force-with-lease to a target without remote-tracking ref expects it absent
    on the remote; -f/--force (and a `+`) defeat the lease, a value replaces the tracking ref."""
    clone, _ = repos
    other = other_clone(clone)
    git(other, "checkout", "-q", "-b", "theirs")
    commit(other, TASK, "their work")
    git(other, "push", "-q", "origin", "theirs")
    theirs = origin_sha(clone, "refs/heads/theirs")
    assert git_rc(clone, "rev-parse", "--verify", "-q", "refs/remotes/origin/theirs") != 0
    assert git_rc(clone, "push", "--force-with-lease", "origin", "main:refs/heads/theirs") != 0
    assert origin_sha(clone, "refs/heads/theirs") == theirs
    assert lock_guard.pushed_paths(clone, ["--force-with-lease", "origin", "main:refs/heads/theirs"]) == set()
    for rest in (["-f", "--force-with-lease", "origin", "main:refs/heads/theirs"],
                 ["--force-with-lease", "origin", "+main:refs/heads/theirs"],
                 ["--force-with-lease=theirs:" + theirs, "origin", "main:refs/heads/theirs"]):
        assert lock_guard.pushed_paths(clone, rest) is None, rest
    assert git_rc(clone, "push", "-f", "--force-with-lease", "origin", "main:refs/heads/theirs") == 0
    assert origin_sha(clone, "refs/heads/theirs") == git(clone, "rev-parse", "main")  # -f defeated the lease


def test_a_lease_push_to_a_new_branch_needs_no_walk(project, repos, monkeypatch):
    """In a tree too large to walk (bach) a bare lease to a new branch is read from its new commits, like a plain push;
    -f to it is still unknown and denied, naming --force-with-lease. K1: --force-if-includes changes nothing."""
    clone, _ = repos
    walk_never_completes(monkeypatch)
    docs = commit(clone, "docs/lease.md")
    lease = f"git -C {clone.as_posix()} push --force-with-lease origin {docs}:refs/heads/fresh"
    assert lock_guard.pushed_paths(clone, ["--force-with-lease", "--force-if-includes", "origin",
                                           f"{docs}:refs/heads/fresh"]) == {"docs/lease.md"}
    assert not denied(bash(lease, project))
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert not denied(bash(lease, project))
    assert denied(bash(lease.replace(docs, commit(clone, "system/hub/lease.py")), project))
    (clone / "system" / "LOCK.txt").unlink()
    out = lock_guard.pretooluse(bash(lease.replace("--force-with-lease", "-f"), project))
    assert "--force-with-lease" in out["hookSpecificOutput"]["permissionDecisionReason"]
    git(clone, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/up/*")
    assert lock_guard.pushed_paths(clone, ["--force-with-lease", "origin", f"{docs}:refs/heads/fresh"]) is None


def test_a_remote_push_mapping_of_another_branch_is_seen(project, repos):
    """F1: without refspec git pushes the remote.<r>.push refspecs, here feat onto main from a branch x."""
    clone, _ = repos
    feat = published_feature(clone)
    git(clone, "checkout", "-q", "-b", "x", "main")
    git(clone, "config", "remote.origin.push", "refs/heads/x:refs/heads/x")
    assert lock_guard.pushed_paths(clone, []) == set()  # negative control: x itself publishes nothing
    git(clone, "config", "remote.origin.push", "refs/heads/feat:refs/heads/main")
    assert lock_guard.pushed_paths(clone, []) == {TASK}
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    guard = denied(bash(f"git -C {clone.as_posix()} push", project))
    git(clone, "push", "-q")
    assert origin_sha(clone, "refs/heads/main") == feat
    assert guard


def test_a_push_by_auto_setup_remote_is_seen(project, repos):
    """F2: without upstream HEAD@{push} has no ref; push.autoSetupRemote pushes to the same-named branch."""
    clone, _ = repos
    feat = published_feature(clone)
    git(clone, "checkout", "-q", "main")  # the fixture pushed main without -u: no upstream
    git(clone, "merge", "-q", "--ff-only", "feat")
    git(clone, "config", "push.autoSetupRemote", "true")
    assert lock_guard.pushed_paths(clone, []) == {TASK}
    assert lock_guard.pushed_paths(clone, ["-f"]) is None  # forced without upstream: the walk decides, as before
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    guard = denied(bash(f"git -C {clone.as_posix()} push", project))
    git(clone, "push", "-q")
    assert origin_sha(clone, "refs/heads/main") == feat
    assert guard


@pytest.mark.xfail(strict=True, reason=f"F3/limit 2: -f against a stale remote-tracking ref; {FOLLOW_UP_73}")
def test_a_forced_push_against_a_stale_tracking_ref_is_seen(project, repos):
    clone, _ = repos
    other = other_clone(clone)
    commit(other, TASK, "locked work pushed from another clone")
    git(other, "push", "-q", "origin", "main")
    old = git(clone, "rev-parse", "main")  # == the stale refs/remotes/origin/main
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    guard = denied(bash(f"git -C {clone.as_posix()} push --force origin {old}:refs/heads/main", project))
    assert git_rc(clone, "push", "--force-with-lease", "origin", f"{old}:refs/heads/main") != 0  # a lease refuses
    git(clone, "push", "-q", "--force", "origin", f"{old}:refs/heads/main")
    assert origin_sha(clone, "refs/heads/main") == old
    assert guard


@pytest.mark.xfail(strict=True, reason=f"F3/limit 3: another fetch refspec reads as no tracking ref; {FOLLOW_UP_73}")
def test_a_fast_forward_under_another_fetch_refspec_is_seen(project, repos):
    clone, _ = repos
    git(clone, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/up/*")
    git(clone, "update-ref", "-d", "refs/remotes/origin/main")
    git(clone, "fetch", "-q", "origin")
    feat = published_feature(clone)
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    guard = denied(bash(f"git -C {clone.as_posix()} push origin feat:main", project))
    git(clone, "push", "-q", "origin", "feat:main")
    assert origin_sha(clone, "refs/heads/main") == feat
    assert guard


@pytest.mark.xfail(strict=True, reason=f"F3/limit 4: plain --all reads only HEAD's diff; {FOLLOW_UP_73}")
def test_a_fast_forward_of_another_branch_by_all_is_seen(project, repos):
    clone, _ = repos
    feat = published_feature(clone)
    git(clone, "branch", "-q", "-f", "main", "feat")
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    guard = denied(bash(f"git -C {clone.as_posix()} push --all origin", project))
    git(clone, "push", "-q", "--all", "origin")
    assert origin_sha(clone, "refs/heads/main") == feat
    assert guard


@pytest.mark.xfail(strict=True, reason=f"F5: push.default=upstream remaps a refspec without colon; {FOLLOW_UP_73}")
def test_a_refspec_without_colon_remapped_to_the_upstream_is_seen(project, repos):
    clone, _ = repos
    feat = published_feature(clone)
    git(clone, "checkout", "-q", "-b", "work", "--track", "origin/main")
    git(clone, "merge", "-q", "--ff-only", "feat")
    git(clone, "config", "push.default", "upstream")
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    guard = denied(bash(f"git -C {clone.as_posix()} push origin work", project))
    git(clone, "push", "-q", "origin", "work")
    assert origin_sha(clone, "refs/heads/main") == feat
    assert guard


def test_deleting_a_branch_by_an_empty_source_counts_like_the_delete_option(project, repos):
    clone, _ = repos
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(f"git -C {clone.as_posix()} push origin --delete main", project))
    assert denied(bash(f"git -C {clone.as_posix()} push origin :refs/heads/main", project))
    assert lock_guard.pushed_paths(clone, ["origin", ":refs/heads/main"]) is None
    (clone / "system" / "LOCK.txt").unlink()
    assert not denied(bash(f"git -C {clone.as_posix()} push origin :refs/heads/main", project))


# --- probes: no lock anywhere, nothing is denied (B2 and the bugs a-d) ------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "Push-Location {p}", "pushd {p}", "Push-Location {p}; Get-ChildItem; Pop-Location",  # a: Push-Location is a cd
    "Set-Content $p x", "$f = Join-Path $env:TEMP 'x.txt'; Set-Content $f 'y'", "New-Item -ItemType Directory -Force $d",
    "Remove-Item $env:TEMP/rv -Recurse -Force", "Get-ChildItem *.tmp | Remove-Item", "cd {p}; Set-Content a.txt x",
    "[regex]::Replace('a','a','b')",  # b: no file call
    "'x' | Tee-Object -Variable v",  # c: tees into a variable
    "[IO.Directory]::CreateDirectory($d)", "iex 'Get-Date'", "Start-Process notepad $f",
    "git commit -m @\"\nfix $x\n\"@",  # d: an expanding here-string
    "python -c 1 > $env:TEMP/o.txt", "Copy-Item a.txt $dest", "Get-Content a.txt | Out-File -FilePath $out",
])
def test_everyday_powershell_without_any_lock_is_not_denied(project, cmd):
    assert not denied(ps(cmd.format(p=project.as_posix()), project)), cmd


@pytest.mark.parametrize("cmd", ["Test-Path {p}/push-notes.md", "Get-ChildItem | Where-Object Name -like '*push*'",
                                 "Get-Item push.txt | Select-Object Name", "ls push-tools", "dir *push*", "gci | ? Name -eq push"])
def test_a_data_command_that_mentions_push_is_not_a_push(project, cmd):
    """PS_DATA: the PowerShell side of T-20261129-597571002 (text about a push is no push)."""
    assert not denied(ps(cmd.format(p=project.as_posix()), project)), cmd


def test_a_scriptblock_that_mentions_push_is_not_a_push(project):
    """T-20261129-597571002: `$_ -match 'push'` is an expression, it runs nothing; a call in the block still counts."""
    assert not denied(ps("git log --oneline | Where-Object { $_ -match 'push' }", project))
    assert denied(ps("git log --oneline | Where-Object { & $_ 'push' }", project))  # negative control
    assert denied(ps("Get-Item x | ForEach-Object { git push }", project))


def test_bash_reference_leaves_writes_alone_and_denies_pushd(project):
    """Reference for the PowerShell results above: bash does not read file writes, and denies `pushd` (as on main)."""
    assert not denied(bash('rm -rf "$TMPDIR/rv"; echo x > "$f"', project))
    assert denied(bash(f"pushd {project.as_posix()}", project))  # pre-existing on main


@pytest.mark.skipif(os.name == "nt", reason="symlink privilege")
def test_a_directory_link_out_of_the_tree_does_not_block_a_push_without_a_lock(project, repos):
    clone, _ = repos
    outside = project / "outside"
    outside.mkdir()
    os.symlink(outside, clone / "ext", target_is_directory=True)
    sha = commit(clone, "docs/free.md")
    assert not denied(bash(f"git -C {clone.as_posix()} push origin {sha}:refs/heads/b", project))


# --- B1: a push with known paths reads only the folders on the way to them --------------------------------------------

def test_a_push_with_known_paths_does_not_walk_the_tree(project, repos, monkeypatch):
    clone, wt = repos
    walk_never_completes(monkeypatch)  # a tree too large to walk: must not matter
    assert not denied(bash(push_of(clone, commit(clone, "docs/free.md")), project))
    assert not denied(bash(push_of(clone, "HEAD"), project))
    write_lock(clone / "system", "LOCK.txt", **FOREIGN)
    assert denied(bash(push_of(clone, commit(clone, TASK, "locked")), project))  # found without the walk
    assert not denied(bash(push_of(wt, commit(wt, "docs/wt.md"), "side"), project))
    assert denied(bash(push_of(wt, commit(wt, "system/hub/new.py"), "side"), project))  # the main clone's lock


def test_a_lock_deep_on_the_way_counts_and_one_beside_it_does_not(project, repos):
    clone, _ = repos
    (clone / "system" / "hub").mkdir(parents=True, exist_ok=True)
    write_lock(clone / "system" / "hub", "LOCK.txt", **FOREIGN)
    assert not denied(bash(push_of(clone, commit(clone, "system/other.py")), project))
    assert denied(bash(push_of(clone, commit(clone, TASK, "deep")), project))


def test_a_lock_inside_a_pushed_submodule_folder_counts(project, repos):
    """A gitlink is a pushed path that is a folder on disk: its own lock covers it (the old walk found it too)."""
    clone, _ = repos
    target = git(clone, "rev-parse", "HEAD")
    git(clone, "update-index", "--add", "--cacheinfo", f"160000,{target},vendor/sub")
    git(clone, "commit", "-qm", "submodule pointer")
    (clone / "vendor" / "sub").mkdir(parents=True)
    write_lock(clone / "vendor" / "sub", "LOCK.txt", **FOREIGN)
    assert denied(bash(push_of(clone, git(clone, "rev-parse", "HEAD")), project))


def test_a_lock_in_a_folder_spelled_with_capitals_is_found(project, repos):
    """The paths keep git's spelling: on a case-sensitive file system a case-folded `system/` would miss `System/`."""
    clone, _ = repos
    sha = commit(clone, "System/Hub/x.py")
    write_lock(clone / "System", "LOCK.txt", **FOREIGN)
    assert denied(bash(push_of(clone, sha), project))


def test_a_folder_on_the_way_that_cannot_be_read_fails_closed(project, repos, monkeypatch):
    clone, _ = repos
    sha = commit(clone, "docs/x.md")
    real = os.scandir

    def scandir(path="."):
        if Path(path).name == "docs":
            raise PermissionError(13, "denied", str(path))
        return real(path)

    monkeypatch.setattr(lock_guard.os, "scandir", scandir)
    with pytest.raises(PermissionError):  # main() turns any error into a denial
        lock_guard.pretooluse(bash(push_of(clone, sha), project))


@pytest.mark.parametrize("form", ["push --mirror origin", "push origin --delete feat", "push origin :refs/heads/feat"])
def test_an_unknown_push_in_a_tree_too_large_to_walk_is_denied_with_a_way_out(project, repos, monkeypatch, form):
    clone, _ = repos
    walk_never_completes(monkeypatch)
    out = lock_guard.pretooluse(bash(f"git -C {clone.as_posix()} {form}", project))
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "walk-timeout" in reason and "git push origin vX.Y.Z" in reason and "push origin <branch>" in reason
    assert "(--delete, :branch) cannot be checked here: ask the user" in reason  # F6: no single-ref form for these
    assert not denied(bash(f"git -C {clone.as_posix()} push origin {commit(clone, 'docs/t.md')}:refs/tags/v1", project))


# --- B2: a PowerShell write that cannot be read is checked against the working directory's locks ---------------------

def test_an_unreadable_powershell_write_is_denied_by_a_lock_of_the_repository_root(project, repos):
    clone, _ = repos
    (clone / "docs").mkdir(exist_ok=True)
    scoped(clone, paths=TASK)  # a scoped lock at the root that does not cover docs/
    assert denied(ps("Set-Content $p x", clone / "docs"))
    (clone / "LOCK.w6.txt").unlink()
    assert not denied(ps("Set-Content $p x", clone / "docs"))


@pytest.mark.xfail(strict=True, reason="known limit, as in Bash: a variable path from a free directory is not followed")
def test_a_variable_path_from_a_free_directory_into_a_locked_one_is_seen(project, tmp_path_factory):
    write_lock(project, "LOCK.txt", **FOREIGN)
    free = tmp_path_factory.mktemp("free")
    assert denied(ps(f"$p = '{project / 'src' / 'a.py'}'; Set-Content $p x", free))


@pytest.mark.parametrize("cmd", ["cd {d}; Remove-Item a.py", "Set-Location -Path {d}; rm a.py",
                                 "Set-Location {p}; cd src; Set-Content a.py x", "cd {d}; Remove-Item $x"])
def test_a_relative_write_after_a_literal_cd_into_a_locked_folder_is_denied(project, tmp_path_factory, cmd):
    write_lock(project, "LOCK.txt", **FOREIGN)
    free = tmp_path_factory.mktemp("free")
    text = cmd.format(d=(project / "src").as_posix(), p=project.as_posix())
    assert denied(ps(text, free)), text
    (project / "LOCK.txt").unlink()
    assert not denied(ps(text, free)), text


def test_dotnet_calls_count_as_writes_only_on_file_and_directory(project):
    write_lock(project, "LOCK.txt", **FOREIGN)
    for cmd in ("[IO.File]::Delete('a')", "[System.IO.File]::WriteAllText('a', 'x')", "[IO.Directory]::Move('a', 'b')"):
        assert denied(ps(cmd, project)), cmd
    for cmd in ("[regex]::Replace('a','a','b')", "[Activator]::CreateInstance([object])", "[Math]::Round(1.5)"):
        assert not denied(ps(cmd, project)), cmd


def test_tee_object_writes_its_file_but_not_its_variable(project):
    write_lock(project, "LOCK.txt", **FOREIGN)
    assert not denied(ps("'x' | Tee-Object -Variable v", project))
    assert denied(ps(f"'x' | Tee-Object -Variable v -FilePath {project / 'src' / 'a.py'}", project))


# --- PowerShell runs $(...), (...) and blocks in place: a cd inside one moves the push --------------------------------

@pytest.mark.parametrize("cmd", ["Write-Output $(Set-Location {d}); git push origin main",
                                 "if ($true) {{ Set-Location {d} }}; git push origin main",
                                 "$null = (cd {d}); git push origin main"])
def test_a_cd_inside_a_subexpression_or_block_leaves_the_push_unresolved(project, tmp_path_factory, cmd):
    free = tmp_path_factory.mktemp("free")
    text = cmd.format(d=project.as_posix())
    assert ("push", UNRESOLVED, None) in lock_guard.calls(ps(text, free)), text


def test_a_subexpression_without_a_cd_keeps_the_push_resolved(project):
    calls = lock_guard.calls(ps('git push origin main; Write-Host "done $($LASTEXITCODE)"', project))
    assert [(op, p) for op, p, _ in calls] == [("push", project.resolve())]


# --- the lexer: escapes and expanding here-strings ---------------------------------------------------------------------

def test_an_escape_sequence_in_double_quotes_makes_the_word_no_literal():
    cmds = lock_guard._PsLexer('a "x`ny" "x`$y" "x``y" "`"q`""').script()
    assert cmds[0].words[1:] == ["xny", "x$y", "x`y", '"q"']
    assert cmds[0].literal[1:] == [False, True, True, True]


def test_an_expanding_here_string_is_read_like_a_double_quoted_string(project):
    cmds = lock_guard._PsLexer('git commit -m @"\nfix push $x `n\n"@').script()
    assert cmds[0].words[:3] == ["git", "commit", "-m"] and cmds[0].literal[3] is False
    assert not denied(ps('git commit -m @"\nfix push $x\n"@', project))  # text about a push in a commit message
    assert lock_guard.calls(ps('Write-Output @"\n$(git push)\n"@', project))[0][:2] == ("push", UNRESOLVED)
    with pytest.raises(lock_guard._Unsupported):  # a subexpression that runs past the end line
        lock_guard._PsLexer('x @"\n$(a\n"@\n)').script()
    assert lock_guard._PsLexer('x @"\n"@').script()[0].words == ["x", ""]  # an empty one
