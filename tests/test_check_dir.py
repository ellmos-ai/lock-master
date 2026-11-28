"""
tests/test_check_dir.py -- lock_scan --check-dir + git hook guards
(T-20260906-910508487)

Covers:
  - lock_utils.git_hook_guards(): no git dir, no hooks, a known guard hook,
    the Build-Week-Judging embargo signature, a broken core.hooksPath.
  - lock_utils.active_locks_for_path() + git_common_dir/worktree_main_dir:
    plain directory vs. linked git worktree.
  - lock_scan._check_dir(): combined lock + guard reporting, exit codes
    (0/1 unchanged by hooks; 2 only with strict=True), JSON shape.

Run:
  python -m pytest tests/test_check_dir.py -v
"""

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

import lock_utils
import lock_create
import lock_scan
from lock_scan import _check_dir


def _git(*args, cwd: Path):
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, f"git {args} failed: {result.stderr}"
    return result.stdout


@pytest.fixture
def git_repo(tmp_path):
    """A minimal, real git repository (not a worktree)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("config", "user.email", "test@example.com", cwd=repo)
    _git("config", "user.name", "test", cwd=repo)
    (repo / "README.md").write_text("x", encoding="utf-8")
    _git("add", "README.md", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    return repo


def write_lock(path: Path, owner: str = "test-agent") -> None:
    ts = datetime.now().strftime("%Y-%m-%dT%H:%M")
    (path / "LOCK.txt").write_text(
        f"owner: {owner}\ncreated: {ts}\nexpires_after: 24h\nscope: project\n",
        encoding="utf-8",
    )


def write_twin_index(index: Path, clone: Path, mirrors: list[Path]) -> None:
    for mirror in mirrors:
        (mirror / lock_utils.REPO_POINTER_NAME).write_text(json.dumps({
            "schema": "ellmos-repo-pointer-v1",
            "repo_id": f"ellmos-ai/{clone.name}",
            "local_locator": {"repo_name": clone.name,
                              "canonical_path": str(clone)},
        }), encoding="utf-8")
    index.write_text(json.dumps(lock_utils.build_twin_index(mirrors)),
                     encoding="utf-8")


@pytest.mark.parametrize("invalid_pointer", [
    {"local_locator": ["invalid"]},
    {"local_locator": {"windows_default": 17}},
])
def test_invalid_pointer_types_keep_twin_checks_undetermined(
        git_repo, tmp_path, invalid_pointer):
    mirror = tmp_path / "mirror" / git_repo.name
    mirror.mkdir(parents=True)
    index_path = tmp_path / "TWIN-INDEX.json"
    write_twin_index(index_path, git_repo, [mirror])
    pointer_path = mirror / lock_utils.REPO_POINTER_NAME
    pointer_path.write_text(json.dumps(invalid_pointer), encoding="utf-8")
    cfg = {"roots": [{"path": str(mirror)}], "twin_resolution": {
        "clone_roots": [str(git_repo.parent)], "index_path": str(index_path)}}
    roots = tmp_path / "lock_roots.json"
    roots.write_text(json.dumps(cfg), encoding="utf-8")

    assert lock_utils.twin_dirs_for_path(git_repo, cfg["twin_resolution"]) == (
        [], "index-unresolved")
    assert lock_utils.twin_dirs_for_path(mirror, cfg["twin_resolution"]) == (
        [], "pointer-unreadable")
    for target, status in ((git_repo, "index-unresolved"),
                           (mirror, "pointer-unreadable")):
        for json_output in (True, False):
            command = [sys.executable, "-X", "utf8", str(Path(lock_scan.__file__)),
                       "--check-dir", str(target), "--roots-file", str(roots)]
            if json_output:
                command.append("--json")
            result = subprocess.run(command, capture_output=True, text=True,
                                    encoding="utf-8", timeout=20)
            assert result.returncode == 1, result.stderr
            assert "Traceback" not in result.stderr
            if json_output:
                assert json.loads(result.stdout)["twin_status"] == status
            else:
                assert "UNDETERMINED" in result.stdout

    rebuilt = lock_utils.build_twin_index([mirror])
    assert rebuilt["unreadable_pointers_by_dirname"] == {
        mirror.name: [str(mirror)]}
    assert rebuilt["by_repo_name"] == {}
    assert rebuilt["by_clone_path"] == {}
    written, count = lock_scan.write_twin_index(cfg)
    assert written == index_path and count == 0
    assert json.loads(index_path.read_text(encoding="utf-8"))[
        "unreadable_pointers_by_dirname"] == {mirror.name: [str(mirror)]}


def write_hook(repo: Path, name: str, body: str) -> Path:
    hooks_dir = repo / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / name
    hook_path.write_text(body, encoding="utf-8")
    return hook_path


EMBARGO_HOOK_BODY = (
    "#!/bin/sh\n"
    'echo "Push blocked: operator competition embargo for ellmos-ai/bach '
    '(Build Week Judging, bis ~2026-08-12)." >&2\n'
    "exit 1\n"
)

PLAIN_HOOK_BODY = (
    "#!/bin/sh\n"
    "# run the linter before every commit\n"
    "exec ruff check .\n"
)


# ---------------------------------------------------------------------------
# lock_utils.git_hook_guards
# ---------------------------------------------------------------------------

class TestGitHookGuards:
    def test_non_git_dir_returns_empty(self, tmp_path):
        assert lock_utils.git_hook_guards(tmp_path) == []

    def test_git_dir_no_hooks_returns_empty(self, git_repo):
        assert lock_utils.git_hook_guards(git_repo) == []

    def test_finds_pre_push_hook(self, git_repo):
        write_hook(git_repo, "pre-push", PLAIN_HOOK_BODY)
        guards = lock_utils.git_hook_guards(git_repo)
        assert len(guards) == 1
        assert guards[0]["hook"] == "pre-push"
        assert guards[0]["embargo"] is False
        assert "linter" in guards[0]["hint"]

    def test_ignores_sample_hooks(self, git_repo):
        # git init always ships pre-push.sample etc. -- must not be picked up.
        sample = git_repo / ".git" / "hooks" / "pre-push.sample"
        assert sample.is_file(), "expected git init to ship pre-push.sample"
        assert lock_utils.git_hook_guards(git_repo) == []

    def test_detects_embargo_signature(self, git_repo):
        write_hook(git_repo, "pre-push", EMBARGO_HOOK_BODY)
        guards = lock_utils.git_hook_guards(git_repo)
        assert len(guards) == 1
        assert guards[0]["embargo"] is True

    def test_multiple_known_hooks_all_reported(self, git_repo):
        write_hook(git_repo, "pre-push", PLAIN_HOOK_BODY)
        write_hook(git_repo, "pre-commit", PLAIN_HOOK_BODY)
        guards = lock_utils.git_hook_guards(git_repo)
        assert {g["hook"] for g in guards} == {"pre-push", "pre-commit"}

    def test_unknown_hook_name_not_reported(self, git_repo):
        write_hook(git_repo, "post-commit", PLAIN_HOOK_BODY)
        assert lock_utils.git_hook_guards(git_repo) == []

    def test_broken_hooks_path_reports_structural_note(self, git_repo):
        # Simulates the empirically-found case: core.hooksPath configured,
        # target directory does not exist on this host.
        missing = git_repo / "does-not-exist-hooks"
        _git("config", "core.hooksPath", str(missing), cwd=git_repo)
        guards = lock_utils.git_hook_guards(git_repo)
        assert len(guards) == 1
        assert guards[0]["hook"] is None
        assert "does not exist" in guards[0]["hint"]


# ---------------------------------------------------------------------------
# lock_utils.active_locks_for_path / worktree awareness
# ---------------------------------------------------------------------------

class TestActiveLocksForPath:
    def test_plain_dir_own_lock(self, tmp_path):
        write_lock(tmp_path)
        hits = lock_utils.active_locks_for_path(tmp_path)
        assert len(hits) == 1
        name, scope, legacy, source_dir = hits[0]
        assert name == "LOCK.txt"
        assert source_dir == tmp_path

    def test_worktree_sees_main_clone_lock(self, git_repo, tmp_path):
        write_lock(git_repo)
        worktree = tmp_path / "wt"
        _git("worktree", "add", "-q", "--detach", str(worktree), cwd=git_repo)
        try:
            hits = lock_utils.active_locks_for_path(worktree)
            assert len(hits) == 1
            name, scope, legacy, source_dir = hits[0]
            assert name == "LOCK.txt"
            assert source_dir == git_repo
        finally:
            _git("worktree", "remove", "--force", str(worktree), cwd=git_repo)

    @pytest.mark.parametrize("clone_name", ["repo-ü", "repo-ascii"])
    def test_worktree_unicode_clone_and_mirror_scoped_lock(
            self, tmp_path, capsys, clone_name):
        """A Git worktree must keep the exact clone path when mapping its mirror."""
        repos = tmp_path / "repos"
        clone = repos / clone_name
        clone.mkdir(parents=True)
        _git("init", "-q", cwd=clone)
        _git("config", "user.email", "test@example.com", cwd=clone)
        _git("config", "user.name", "test", cwd=clone)
        (clone / "README.md").write_text("x", encoding="utf-8")
        _git("add", "README.md", cwd=clone)
        _git("commit", "-q", "-m", "init", cwd=clone)

        worktree = tmp_path / "worktrees" / "review"
        worktree.parent.mkdir()
        _git("worktree", "add", "-q", "--detach", str(worktree), cwd=clone)
        try:
            relative = Path("part-ü") / "secret" / "target"
            target = worktree / relative
            target.mkdir(parents=True)
            mirror = tmp_path / "mirror-ü"
            (mirror / relative).mkdir(parents=True)
            (mirror / lock_utils.REPO_POINTER_NAME).write_text(json.dumps({
                "schema": "ellmos-repo-pointer-v1",
                "repo_id": f"ellmos-ai/{clone_name}",
                "local_locator": {"repo_name": clone_name,
                                  "canonical_path": str(clone)},
            }, ensure_ascii=False), encoding="utf-8")
            assert lock_create.main([
                str(mirror), "--scope", "secret", "--path", relative.as_posix(),
                "--owner", "test-agent", "--no-contest",
            ]) == 0
            capsys.readouterr()

            index_template = tmp_path / "TWIN-INDEX.{host}.json"
            index = lock_utils.twin_index_path({"index_path": str(index_template)})
            assert index is not None
            index.write_text(json.dumps(lock_utils.build_twin_index([clone, mirror]),
                                        ensure_ascii=False), encoding="utf-8")
            roots = tmp_path / "lock_roots.json"
            roots.write_text(json.dumps({
                "roots": [{"path": str(tmp_path)}],
                "twin_resolution": {"clone_roots": [str(repos)],
                                    "index_path": str(index_template)},
            }, ensure_ascii=False), encoding="utf-8")

            assert lock_utils.worktree_main_dir(target) == clone
            assert lock_utils.active_locks_for_path(mirror / relative)
            assert _check_dir(target, as_json=True, strict=False, roots_file=roots) == 1
            result = json.loads(capsys.readouterr().out)
            assert any(row["from_twin"] for row in result["locks"])
        finally:
            _git("worktree", "remove", "--force", str(worktree), cwd=clone)

    def test_unresolvable_git_common_dir_is_not_free(
            self, git_repo, tmp_path, monkeypatch, capsys):
        worktree = tmp_path / "review"
        _git("worktree", "add", "-q", "--detach", str(worktree), cwd=git_repo)
        real_run = subprocess.run
        real_fsdecode = lock_utils.os.fsdecode

        def broken_common_dir(command, *args, **kwargs):
            if command[-1] == "--git-common-dir":
                return subprocess.CompletedProcess(command, 0, b"\xff\xfe\n", b"")
            return real_run(command, *args, **kwargs)

        def posix_fsdecode(raw):
            if raw == b"\xff\xfe":
                return raw.decode("utf-8", "surrogateescape")
            return real_fsdecode(raw)

        try:
            with monkeypatch.context() as patch:
                patch.setattr(lock_utils.subprocess, "run", broken_common_dir)
                patch.setattr(lock_utils.os, "fsdecode", posix_fsdecode)
                with pytest.raises(lock_utils.GitPathResolutionError):
                    lock_utils.worktree_main_dir(worktree)
                assert _check_dir(worktree, as_json=True, strict=False) == 1
                json_output = capsys.readouterr().out
                json_output.encode("utf-8")
                result = json.loads(json_output)
                assert result["error"] == "git-worktree-unresolved"
                assert result["descendants_complete"] is False
                assert _check_dir(worktree, as_json=False, strict=False) == 1
                text_output = capsys.readouterr().out
                text_output.encode("utf-8")
                assert "UNDETERMINED" in text_output
        finally:
            _git("worktree", "remove", "--force", str(worktree), cwd=git_repo)

    def test_host_index_missing_or_foreign_is_not_free(
            self, git_repo, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("COMPUTERNAME", "HOST-USER")
        (git_repo / "secret").mkdir()
        mirror = tmp_path / "User" / "mirror" / git_repo.name
        (mirror / "secret").mkdir(parents=True)
        write_twin_index(tmp_path / "seed.json", git_repo, [mirror])
        assert lock_create.main([
            str(mirror), "--scope", "secret", "--path", "secret", "--no-contest",
        ]) == 0
        capsys.readouterr()

        template = tmp_path / "TWIN-INDEX.{host}.json"
        host_index = lock_utils.twin_index_path({"index_path": str(template)})
        assert host_index is not None
        roots = tmp_path / "roots.json"
        roots.write_text(json.dumps({"twin_resolution": {
            "clone_roots": [str(git_repo.parent)],
            "index_path": str(template)}}), encoding="utf-8")

        # A legacy shared index is never a fallback for the missing host file.
        (tmp_path / "TWIN-INDEX.json").write_text(
            (tmp_path / "seed.json").read_text(encoding="utf-8"), encoding="utf-8")
        assert _check_dir(git_repo / "secret", True, False, roots) == 1
        assert json.loads(capsys.readouterr().out)["twin_status"] == "index-missing"

        foreign = tmp_path / "lukas" / "mirror" / git_repo.name
        index = lock_utils.build_twin_index([mirror])
        index["by_clone_path"][lock_utils._path_key(git_repo)] = [str(foreign)]
        index["by_repo_name"][git_repo.name] = [str(foreign)]
        host_index.write_text(json.dumps(index), encoding="utf-8")
        assert _check_dir(git_repo / "secret", True, False, roots) == 1
        assert json.loads(capsys.readouterr().out)["twin_status"] == "index-unresolved"
        assert _check_dir(git_repo / "secret", False, False, roots) == 1
        assert "UNDETERMINED" in capsys.readouterr().out

        host_index.write_text(json.dumps(lock_utils.build_twin_index([mirror])),
                              encoding="utf-8")
        assert _check_dir(git_repo / "secret", True, False, roots) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["twin_status"] == "ok"
        assert any(row["from_twin"] for row in result["locks"])

    def test_worktree_guard_hook_visible_from_worktree_dir(self, git_repo, tmp_path):
        # Hooks live in the shared .git (git-common-dir), so a hook placed
        # in the main clone must also be visible when checking the
        # worktree directory (default: hooks are not per-worktree).
        write_hook(git_repo, "pre-push", EMBARGO_HOOK_BODY)
        worktree = tmp_path / "wt2"
        _git("worktree", "add", "-q", "--detach", str(worktree), cwd=git_repo)
        try:
            guards = lock_utils.git_hook_guards(worktree)
            assert len(guards) == 1
            assert guards[0]["embargo"] is True
        finally:
            _git("worktree", "remove", "--force", str(worktree), cwd=git_repo)


# ---------------------------------------------------------------------------
# lock_scan._check_dir -- combined behaviour + exit codes
# ---------------------------------------------------------------------------

class TestCheckDir:
    def test_free_dir_no_guards_exit_0(self, tmp_path, capsys):
        code = _check_dir(tmp_path, as_json=False, strict=False)
        assert code == 0
        assert "is free" in capsys.readouterr().out

    def test_locked_dir_exit_1_regardless_of_strict(self, tmp_path, capsys):
        write_lock(tmp_path)
        assert _check_dir(tmp_path, as_json=False, strict=False) == 1
        assert _check_dir(tmp_path, as_json=False, strict=True) == 1

    def test_free_with_guard_exit_0_by_default(self, git_repo, capsys):
        write_hook(git_repo, "pre-push", PLAIN_HOOK_BODY)
        code = _check_dir(git_repo, as_json=False, strict=False)
        assert code == 0  # unchanged Exit-0/1 semantics without --strict
        out = capsys.readouterr().out
        assert "GUARD: pre-push" in out
        assert "does NOT mean" in out

    def test_free_with_guard_exit_2_with_strict(self, git_repo):
        write_hook(git_repo, "pre-push", PLAIN_HOOK_BODY)
        assert _check_dir(git_repo, as_json=False, strict=True) == 2

    def test_locked_dir_with_guard_exit_1_even_with_strict(self, git_repo):
        # A LOCK file always wins -- 1 takes priority over the guard-only 2.
        write_lock(git_repo)
        write_hook(git_repo, "pre-push", PLAIN_HOOK_BODY)
        assert _check_dir(git_repo, as_json=False, strict=True) == 1

    def test_json_shape_includes_hook_guards(self, git_repo, capsys):
        write_hook(git_repo, "pre-push", EMBARGO_HOOK_BODY)
        code = _check_dir(git_repo, as_json=True, strict=False)
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["locks"] == []
        assert len(payload["hook_guards"]) == 1
        assert payload["hook_guards"][0]["embargo"] is True

    def test_embargo_signature_flagged_in_text_output(self, git_repo, capsys):
        write_hook(git_repo, "pre-push", EMBARGO_HOOK_BODY)
        _check_dir(git_repo, as_json=False, strict=False)
        assert "[EMBARGO SIGNATURE]" in capsys.readouterr().out

    def test_content_aware_user_lock_reported_locked(self, tmp_path, capsys):
        """T-20260926-592074763: LOCK.assets.txt with LOCK.user header must be reported as locked (exit 1)."""
        (tmp_path / "LOCK.assets.txt").write_text(
            "LOCK.user.claude-code@ASUS-GEI\n"
            "Grund: Banner-Entwurf (zwei Motiv-Varianten, agy-generiert) fuer README/README_de, Review vor Commit\n"
            "Gesetzt: 2026-09-20\n",
            encoding="utf-8",
        )
        assert _check_dir(tmp_path, as_json=False, strict=False) == 1
        out = capsys.readouterr().out
        assert "1 active lock(s) affect" in out
        assert "LOCK.assets.txt" in out


class TestExplicitProtectedPaths:
    def test_declared_root_after_prefix_alias_preserves_lock_checks(self, capsys):
        # pytest.ini keeps CI's tmp_path inside this Git repository. A prefix
        # link there is project-internal and must be rejected. Model a genuine
        # system-level prefix alias outside the repository instead.
        checkout_parent = Path(__file__).resolve().parents[1].parent
        probe = subprocess.run(["git", "-C", str(checkout_parent),
                                "rev-parse", "--show-toplevel"],
                               capture_output=True, text=True, timeout=10)
        assert probe.returncode != 0, "prefix fixture must be outside a Git project"
        with tempfile.TemporaryDirectory(prefix="lock-master-prefix-",
                                         dir=checkout_parent) as td:
            self._check_external_prefix_alias(Path(td), capsys)

    @staticmethod
    def _check_external_prefix_alias(tmp_path, capsys):
        assert not tmp_path.resolve().is_relative_to(Path(__file__).resolve().parents[1])
        real = tmp_path / "physical"
        repo = real / "repos" / "demo"
        (repo / "tests").mkdir(parents=True)
        alias = tmp_path / "prefix"
        if sys.platform == "win32":
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(real)],
                                    capture_output=True, text=True, errors="replace", timeout=10)
            assert result.returncode == 0, result.stderr
        else:
            alias.symlink_to(real, target_is_directory=True)
        roots = tmp_path / "prefix-roots.json"
        unrelated = tmp_path / "unrelated"
        unrelated.mkdir()
        roots.write_text(json.dumps({"roots": [{"path": str(alias / "repos")},
                                              {"path": str(unrelated)}]},
                                    ensure_ascii=False), encoding="utf-8")
        try:
            checked = alias / "repos" / "demo" / "tests"
            unknown_roots = tmp_path / "unknown-roots.json"
            unknown_roots.write_text('{"roots": []}', encoding="utf-8")
            assert _check_dir(checked, True, False, unknown_roots) == 1
            assert json.loads(capsys.readouterr().out)["error"] == "target-redirect"
            assert _check_dir(checked, True, False, roots) == 0
            assert json.loads(capsys.readouterr().out)["descendants_complete"] is True
            assert lock_create.main([str(repo), "--scope", "suite", "--path",
                                     "tests", "--no-contest"]) == 0
            capsys.readouterr()
            assert _check_dir(checked, True, False, roots) == 1
            assert json.loads(capsys.readouterr().out)["locks"]
            assert _check_dir(alias / "repos" / "demo" / "missing", True, False, roots) == 2
            assert json.loads(capsys.readouterr().out)["error"] == "target-not-found"
        finally:
            assert alias.parent.resolve().is_relative_to(tmp_path.resolve())
            assert alias.resolve().is_relative_to(tmp_path.resolve())
            if sys.platform == "win32":
                os.rmdir(alias)
            else:
                alias.unlink()

    def test_internal_alias_cannot_hide_registered_mirror_lock(self, git_repo, tmp_path, capsys):
        (git_repo / "other" / "pkg").mkdir(parents=True)
        (git_repo / "tests").mkdir()
        mirror = tmp_path / "mirror"
        (mirror / "alias" / "pkg").mkdir(parents=True)
        (mirror / "tests").mkdir()
        assert lock_create.main([str(mirror / "alias"), "--scope", "mirror",
                                 "--path", "pkg", "--no-contest"]) == 0
        capsys.readouterr()
        index = tmp_path / "alias-twins.json"
        write_twin_index(index, git_repo, [mirror])
        roots = tmp_path / "alias-roots.json"
        roots.write_text(json.dumps({"roots": [{"path": str(tmp_path)}],
            "twin_resolution": {"clone_roots": [str(tmp_path)], "index_path": str(index)}}),
            encoding="utf-8")

        def make_link(link, target):
            if sys.platform == "win32":
                result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                        capture_output=True, text=True, errors="replace", timeout=10)
                assert result.returncode == 0, result.stderr
            else:
                link.symlink_to(target, target_is_directory=True)

        created = []
        try:
            alias = git_repo / "alias"
            make_link(alias, git_repo / "other")
            created.append(alias)
            assert _check_dir(alias / "pkg", True, False, roots) == 1
            payload = json.loads(capsys.readouterr().out)
            assert payload["error"] == "target-redirect"
            assert payload["checked"] == str(alias / "pkg")
            # A narrower scan root must not override the enclosing Git root.
            # Resolving this alias first would project the query to mirror/other
            # and lose the only lock, which lives under mirror/alias.
            unrelated = tmp_path / "unrelated"
            unrelated.mkdir()
            nested_roots = tmp_path / "nested-alias-roots.json"
            nested_roots.write_text(json.dumps({
                "roots": [{"path": str(alias / "pkg")}, {"path": str(unrelated)}],
                "twin_resolution": {"clone_roots": [str(alias / "pkg")],
                                    "index_path": str(index)},
            }), encoding="utf-8")
            assert _check_dir(alias / "pkg", True, False, nested_roots) == 1
            payload = json.loads(capsys.readouterr().out)
            assert payload["error"] == "target-redirect"
            assert payload["checked"] == str(alias / "pkg")
            assert payload["descendants_complete"] is False
            assert _check_dir(git_repo / "tests", True, False, roots) == 0
            capsys.readouterr()
            (git_repo / "c" / "pkg").mkdir(parents=True)
            make_link(git_repo / "b", git_repo / "c")
            created.append(git_repo / "b")
            make_link(git_repo / "a", git_repo / "b")
            created.append(git_repo / "a")
            assert _check_dir(git_repo / "a" / "pkg", True, False, roots) == 1
            assert json.loads(capsys.readouterr().out)["error"] == "target-redirect"
        finally:
            for link in reversed(created):
                assert link.parent.resolve().is_relative_to(tmp_path.resolve())
                assert link.resolve().is_relative_to(tmp_path.resolve())
                if sys.platform == "win32":
                    os.rmdir(link)
                else:
                    link.unlink()

    @pytest.mark.parametrize("project_authority", ["pointer", "clone_root"])
    def test_nested_scan_root_cannot_override_other_project_boundaries(
            self, tmp_path, capsys, project_authority):
        repo = tmp_path / "repo"
        (repo / "other" / "pkg").mkdir(parents=True)
        (repo / "tests").mkdir()
        if project_authority == "pointer":
            (repo / lock_utils.REPO_POINTER_NAME).write_text(json.dumps({
                "schema": "ellmos-repo-pointer-v1", "repo_name": "demo",
                "canonical_path": str(repo),
            }), encoding="utf-8")
        alias = repo / "alias"
        if sys.platform == "win32":
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias),
                                     str(repo / "other")], capture_output=True,
                                    text=True, errors="replace", timeout=10)
            assert result.returncode == 0, result.stderr
        else:
            alias.symlink_to(repo / "other", target_is_directory=True)
        roots = tmp_path / "nested-boundary-roots.json"
        cfg = {"roots": [{"path": str(alias / "pkg")}]}
        if project_authority == "clone_root":
            index = tmp_path / "empty-twins.json"
            index.write_text(json.dumps(lock_utils.build_twin_index([])),
                             encoding="utf-8")
            cfg["twin_resolution"] = {"clone_roots": [str(repo)],
                                      "index_path": str(index)}
        roots.write_text(json.dumps(cfg), encoding="utf-8")
        try:
            assert _check_dir(alias / "pkg", True, False, roots) == 1
            payload = json.loads(capsys.readouterr().out)
            assert payload["error"] == "target-redirect"
            assert payload["checked"] == str(alias / "pkg")
            assert _check_dir(repo / "tests", True, False, roots) == (
                1 if project_authority == "clone_root" else 0)
            result = json.loads(capsys.readouterr().out)
            assert result["descendants_complete"] is True
            if project_authority == "clone_root":
                assert result["twin_status"] == "index-unmapped"
        finally:
            assert alias.parent.resolve().is_relative_to(tmp_path.resolve())
            assert alias.resolve().is_relative_to(tmp_path.resolve())
            if sys.platform == "win32":
                os.rmdir(alias)
            else:
                alias.unlink()

    def test_missing_query_stays_usage_error_and_parent_segment_is_uncertain(self, tmp_path, capsys):
        missing = tmp_path / "missing"
        assert _check_dir(missing, True, False) == 2
        assert json.loads(capsys.readouterr().out)["error"] == "target-not-found"
        (tmp_path / "existing").mkdir()
        parent_segment = tmp_path / "existing" / ".." / "existing"
        assert _check_dir(parent_segment, True, False) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["error"] == "target-parent-segment"
        assert payload["descendants_complete"] is False

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows junction contract")
    def test_direct_query_through_junction_keeps_lexical_ancestors(self, tmp_path, capsys):
        repo = tmp_path / "repo"
        outside = tmp_path / "outside-free"
        repo.mkdir()
        (repo / "tests").mkdir()
        (outside / "package").mkdir(parents=True)
        assert lock_create.main([str(repo), "--scope", "starter", "--path",
                                 "bin", "--no-contest"]) == 0
        capsys.readouterr()
        link = repo / "bin"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                capture_output=True, text=True, errors="replace", timeout=10)
        assert result.returncode == 0, result.stderr
        try:
            for query in (link, link / "package"):
                assert _check_dir(query, True, False) == 1
                payload = json.loads(capsys.readouterr().out)
                assert payload["checked"] == str(query)
                assert payload["error"] == "target-redirect"
                assert payload["descendants_complete"] is False
            # A protected path whose endpoint escapes the lock root is itself
            # malformed for scope narrowing and remains a broad legacy guard.
            assert lock_utils.protected_relative_paths(repo / "LOCK.starter.txt") is None
        finally:
            assert link.parent.resolve().is_relative_to(tmp_path.resolve())
            assert link.resolve().is_relative_to(tmp_path.resolve())
            assert lock_scan._is_directory_redirect(link)
            os.rmdir(link)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows junction contract")
    def test_intermediate_junction_query_and_free_real_sibling(self, tmp_path, capsys):
        repo = tmp_path / "repo"
        (repo / "scope").mkdir(parents=True)
        (repo / "tests").mkdir()
        outside = tmp_path / "outside-free"
        (outside / "child").mkdir(parents=True)
        assert lock_create.main([str(repo), "--scope", "starter", "--path",
                                 "scope", "--no-contest"]) == 0
        capsys.readouterr()
        link = repo / "scope" / "alias"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                capture_output=True, text=True, errors="replace", timeout=10)
        assert result.returncode == 0, result.stderr
        try:
            assert _check_dir(link / "child", True, False) == 1
            payload = json.loads(capsys.readouterr().out)
            assert payload["checked"] == str(link / "child")
            assert payload["error"] == "target-redirect"
            assert payload["descendants_complete"] is False
            assert _check_dir(repo / "tests", True, False) == 0
            assert json.loads(capsys.readouterr().out)["descendants_complete"] is True
        finally:
            assert link.parent.resolve().is_relative_to(tmp_path.resolve())
            assert link.resolve().is_relative_to(tmp_path.resolve())
            assert lock_scan._is_directory_redirect(link)
            os.rmdir(link)

    def test_unreadable_nested_lock_lookup_is_incomplete(self, tmp_path, monkeypatch, capsys):
        child = tmp_path / "unreadable"
        child.mkdir()
        original = lock_utils.active_locks_affecting_target

        def denied(source, target, now=None):
            if source == child:
                raise PermissionError("synthetic unreadable subtree")
            return original(source, target, now)

        monkeypatch.setattr(lock_utils, "active_locks_affecting_target", denied)
        assert _check_dir(tmp_path, True, False) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["descendants_complete"] is False

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows junction contract")
    def test_junction_cycle_and_external_target_are_incomplete(self, tmp_path, capsys):
        repo = tmp_path / "repo"
        links = repo / "links"
        outside = tmp_path / "outside"
        links.mkdir(parents=True)
        outside.mkdir()
        (outside / "private").mkdir()
        lock_create.main([str(outside), "--scope", "external", "--path",
                          "private", "--no-contest"])
        capsys.readouterr()
        created_links = []
        try:
            for link, target in ((repo / "cycle", repo), (links / "escape", outside)):
                result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                        capture_output=True, text=True, errors="replace", timeout=10)
                assert result.returncode == 0, result.stderr
                created_links.append(link)
            assert _check_dir(repo, True, False) == 1
            root = json.loads(capsys.readouterr().out)
            assert root["descendants_complete"] is False
            assert _check_dir(links, True, False) == 1
            subtree = json.loads(capsys.readouterr().out)
            assert subtree["descendants_complete"] is False
            assert _check_dir(links / "escape" / "private", True, False) == 1
            assert lock_scan._is_directory_redirect(links) is False
        finally:
            # rmdir removes the junction itself; never recurse into its target.
            for link in reversed(created_links):
                assert link.parent.resolve().is_relative_to(tmp_path.resolve())
                assert link.resolve().is_relative_to(tmp_path.resolve())
                assert lock_scan._is_directory_redirect(link)
                os.rmdir(link)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows junction contract")
    def test_in_tree_sibling_junction_is_complete_and_still_sees_locks(self, tmp_path, capsys):
        # Plugin-cache pattern: <cache>/latest -> <cache>/<version> (sibling inside the tree).
        cache = tmp_path / "repo" / "cache"
        version = cache / "1.2.3"
        (version / "pkg").mkdir(parents=True)
        link = cache / "latest"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(version)],
                                capture_output=True, text=True, errors="replace", timeout=10)
        assert result.returncode == 0, result.stderr
        try:
            assert lock_scan._is_directory_redirect(link)
            assert _check_dir(tmp_path / "repo", True, False) == 0
            assert json.loads(capsys.readouterr().out)["descendants_complete"] is True
            # The target is still walked as a real directory: a lock there blocks the root.
            assert lock_create.main([str(version), "--scope", "inner", "--path",
                                     "pkg", "--no-contest"]) == 0
            capsys.readouterr()
            assert _check_dir(tmp_path / "repo", True, False) == 1
            payload = json.loads(capsys.readouterr().out)
            assert any(row["path"].endswith("LOCK.inner.txt") for row in payload["locks"])
        finally:
            assert link.parent.resolve().is_relative_to(tmp_path.resolve())
            os.rmdir(link)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows junction contract")
    @pytest.mark.parametrize("root_name, target_rel", [
        ("repo", ("node_modules", "pkg")),  # globally excluded directory name
        (".codex", ("tmp", "x")),           # excluded (parent, child) pair
        ("repo", ("src", "node_modules", "pkg")),  # excluded component deeper in the path
    ])
    def test_in_tree_junction_into_excluded_subtree_stays_fail_closed(
            self, root_name, target_rel, tmp_path, capsys):
        # The walk never enters excluded subtrees, so a link INTO one hides a lock there:
        # it must stay `directory-redirect`, exactly as without the in-tree allowance.
        root = tmp_path / root_name
        target = root.joinpath(*target_rel)
        target.mkdir(parents=True)
        (target / "LOCK.txt").write_text("owner: other@HOST\n", encoding="utf-8")
        link = root / "alias"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                capture_output=True, text=True, errors="replace", timeout=10)
        assert result.returncode == 0, result.stderr
        try:
            assert _check_dir(root, True, False) == 1
            payload = json.loads(capsys.readouterr().out)
            assert payload["descendants_complete"] is False
            assert payload["undetermined_reason"] == "directory-redirect"
        finally:
            assert link.parent.resolve().is_relative_to(tmp_path.resolve())
            os.rmdir(link)

    def test_nested_lock_blocks_root_but_not_sibling(self, tmp_path, capsys):
        (tmp_path / "tests").mkdir()
        (tmp_path / "installer").mkdir()
        assert lock_create.main([str(tmp_path / "tests"), "--scope", "suite",
                                 "--path", "unit", "--no-contest"]) == 0
        capsys.readouterr()
        assert _check_dir(tmp_path, True, False) == 1
        root = json.loads(capsys.readouterr().out)
        assert any(row["path"].endswith("LOCK.suite.txt") for row in root["locks"])
        assert _check_dir(tmp_path / "installer", True, False) == 0

    def test_subtree_limit_never_reports_free(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        monkeypatch.setattr(lock_scan, "CHECK_DIR_MAX_DESCENDANTS", 1)
        assert _check_dir(tmp_path, True, False) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["descendants_complete"] is False
        assert payload["locks"] == []

    def test_creator_and_scanner_only_block_actual_area(self, tmp_path, capsys):
        for name in ("bin", "binary", "prompts", "installer", "tests"):
            (tmp_path / name).mkdir()
        assert lock_create.main([str(tmp_path), "--scope", "starter", "--path", "bin",
                                 "--path", "prompts", "--no-contest"]) == 0
        assert _check_dir(tmp_path / "bin", True, False) == 1
        assert _check_dir(tmp_path / "prompts", True, False) == 1
        for name in ("binary", "installer", "tests"):
            assert _check_dir(tmp_path / name, True, False) == 0
        assert _check_dir(tmp_path, True, False) == 1  # root overlaps subareas
        capsys.readouterr()

    @pytest.mark.parametrize("extra", [
        "", "paths_version: 2\nprotected_paths: bin\n",
        "paths_version: 1\nprotected_paths: \n",
        "paths_version: 1\nprotected_paths:  bin\n",
        "paths_version: 1\nprotected_paths: bin |prompts\n",
        "paths_version: 1\nprotected_paths: ../outside\n",
        "paths_version: 1\nprotected_paths: /outside\n",
        "paths_version: 1\nprotected_paths: bin/../tests\n",
    ])
    def test_legacy_or_malformed_metadata_remains_broad(self, tmp_path, extra):
        (tmp_path / "bin").mkdir()
        (tmp_path / "tests").mkdir()
        stamp = datetime.now().strftime("%Y-%m-%dT%H:%M")
        (tmp_path / "LOCK.starter.txt").write_text(
            f"owner: agent\ncreated: {stamp}\nexpires_after: 24h\n{extra}", encoding="utf-8")
        assert _check_dir(tmp_path / "tests", True, False) == 1

    def test_unreadable_lock_metadata_remains_broad(self, tmp_path, monkeypatch):
        (tmp_path / "bin").mkdir()
        (tmp_path / "tests").mkdir()
        lock = tmp_path / "LOCK.starter.txt"
        lock.write_text(
            "owner: agent\ncreated: " + datetime.now().strftime("%Y-%m-%dT%H:%M") +
            "\nexpires_after: 24h\npaths_version: 1\nprotected_paths: bin\n",
            encoding="utf-8")
        original_read_text = Path.read_text
        def unreadable(path, *args, **kwargs):
            if path == lock:
                raise OSError("Resource deadlock avoided")
            return original_read_text(path, *args, **kwargs)
        monkeypatch.setattr(Path, "read_text", unreadable)
        assert _check_dir(tmp_path / "tests", True, False) == 1

    def test_explicit_metadata_cannot_narrow_user_lock(self, tmp_path):
        (tmp_path / "bin").mkdir()
        (tmp_path / "tests").mkdir()
        (tmp_path / "LOCK.user.starter.txt").write_text(
            "owner: user\npaths_version: 1\nprotected_paths: bin\n", encoding="utf-8")
        assert _check_dir(tmp_path / "tests", True, False) == 1

    def test_ancestor_lock_is_not_reported_as_worktree_main(self, tmp_path, capsys):
        (tmp_path / "bin").mkdir()
        write_lock(tmp_path)
        assert _check_dir(tmp_path / "bin", True, False) == 1
        rows = json.loads(capsys.readouterr().out)["locks"]
        assert any(row["path"].endswith("LOCK.txt") for row in rows)
        assert all(row["from_main_repo_of_worktree"] is False for row in rows)

    def test_windows_case_and_segment_boundary(self, tmp_path):
        (tmp_path / "Bin").mkdir()
        (tmp_path / "binary").mkdir()
        (tmp_path / "LOCK.starter.txt").write_text(
            "owner: agent\ncreated: " + datetime.now().strftime("%Y-%m-%dT%H:%M") +
            "\nexpires_after: 24h\npaths_version: 1\nprotected_paths: bin\n", encoding="utf-8")
        assert _check_dir(tmp_path / "Bin", True, False) == (1 if (tmp_path / "bin").exists() else 0)
        assert _check_dir(tmp_path / "binary", True, False) == 0

    def test_worktree_main_lock_maps_relative_subpath(self, git_repo, tmp_path):
        (git_repo / "bin").mkdir()
        (git_repo / "tests").mkdir()
        lock_create.main([str(git_repo), "--scope", "starter", "--path", "bin", "--no-contest"])
        wt = tmp_path / "wt-scoped"
        _git("worktree", "add", "-q", "--detach", str(wt), cwd=git_repo)
        try:
            (wt / "bin").mkdir()
            (wt / "tests").mkdir()
            assert _check_dir(wt / "bin", True, False) == 1
            assert _check_dir(wt / "tests", True, False) == 0
        finally:
            _git("worktree", "remove", "--force", str(wt), cwd=git_repo)

    def test_worktree_sees_nested_main_clone_lock(self, git_repo, tmp_path):
        (git_repo / "src" / "package").mkdir(parents=True)
        lock_create.main([str(git_repo / "src"), "--scope", "nested",
                          "--path", "package", "--no-contest"])
        wt = tmp_path / "wt-main-nested"
        _git("worktree", "add", "-q", "--detach", str(wt), cwd=git_repo)
        try:
            (wt / "src" / "package").mkdir(parents=True)
            (wt / "tests").mkdir()
            assert _check_dir(wt / "src" / "package", True, False) == 1
            assert _check_dir(wt / "tests", True, False) == 0
        finally:
            _git("worktree", "remove", "--force", str(wt), cwd=git_repo)

    def test_twin_root_lock_maps_relative_subpath(self, git_repo, tmp_path):
        mirror = tmp_path / "mirror"
        mirror.mkdir()
        (mirror / "bin").mkdir()
        (mirror / "tests").mkdir()
        (git_repo / "bin").mkdir()
        (git_repo / "tests").mkdir()
        (mirror / "LOCK.starter.txt").write_text(
            "owner: agent\ncreated: " + datetime.now().strftime("%Y-%m-%dT%H:%M") +
            "\nexpires_after: 24h\npaths_version: 1\nprotected_paths: bin\n", encoding="utf-8")
        config = tmp_path / "roots.json"
        index = tmp_path / "twins.json"
        write_twin_index(index, git_repo, [mirror])
        config.write_text(json.dumps({"twin_resolution": {
            "clone_roots": [str(tmp_path)], "index_path": str(index)}}), encoding="utf-8")
        assert _check_dir(git_repo / "bin", True, False, config) == 1
        assert _check_dir(git_repo / "tests", True, False, config) == 0
        (mirror / "tests").rmdir()
        assert _check_dir(git_repo / "tests", True, False, config) == 0
        wt = tmp_path / "wt-twin"
        _git("worktree", "add", "-q", "--detach", str(wt), cwd=git_repo)
        try:
            (wt / "bin").mkdir()
            (wt / "tests").mkdir()
            assert _check_dir(wt / "bin", True, False, config) == 1
            assert _check_dir(wt / "tests", True, False, config) == 0
        finally:
            _git("worktree", "remove", "--force", str(wt), cwd=git_repo)

    def test_all_registered_twins_and_missing_child(self, git_repo, tmp_path):
        (git_repo / "bin").mkdir()
        (git_repo / "installer").mkdir()
        mirrors = [tmp_path / name for name in ("mirror-a", "mirror-b", "mirror-c")]
        for mirror in mirrors:
            mirror.mkdir()
        (mirrors[0] / "bin").mkdir()
        (mirrors[1] / "bin").mkdir()
        # mirror-c deliberately has no bin directory; its root still counts.
        index = tmp_path / "twins-many.json"
        write_twin_index(index, git_repo, mirrors)
        config = tmp_path / "roots-many.json"
        config.write_text(json.dumps({"twin_resolution": {
            "clone_roots": [str(tmp_path)], "index_path": str(index)}}), encoding="utf-8")
        stamp = datetime.now().strftime("%Y-%m-%dT%H:%M")
        for i in (0, 2):
            lock = mirrors[i] / "LOCK.starter.txt"
            lock.write_text(f"owner: agent\ncreated: {stamp}\nexpires_after: 24h\n"
                            "paths_version: 1\nprotected_paths: bin\n", encoding="utf-8")
            assert _check_dir(git_repo / "bin", True, False, config) == 1
            assert _check_dir(git_repo / "installer", True, False, config) == 0
            lock.unlink()

    def test_unmapped_clone_root_inside_linked_worktree_stays_fail_closed(
        self, git_repo, tmp_path
    ):
        wt = tmp_path / "wt-outer"
        _git("worktree", "add", "-q", "--detach", str(wt), cwd=git_repo)
        try:
            nested_clone = wt / "nested-clone-root" / "project"
            nested_clone.mkdir(parents=True)
            index = tmp_path / "twins-empty.json"
            index.write_text(json.dumps({"repos": {}}), encoding="utf-8")
            config = tmp_path / "roots-nested-in-wt.json"
            config.write_text(
                json.dumps(
                    {
                        "twin_resolution": {
                            "clone_roots": [str(wt / "nested-clone-root")],
                            "index_path": str(index),
                        }
                    }
                ),
                encoding="utf-8",
            )
            assert _check_dir(nested_clone, True, False, config) == 1
        finally:
            _git("worktree", "remove", "--force", str(wt), cwd=git_repo)


class TestFastPathExclusionsAndFiles:
    def test_excluded_directories_skipped_in_descendant_walk(self, tmp_path, capsys):
        """Excluded dirs like .git, .venv, node_modules, .pytest_temp are not traversed."""
        # Create excluded subdirectories with LOCK files inside
        for excl in [".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_temp", ".pytest_cache", ".ruff_cache", ".mypy_cache", "target", "dist", "build"]:
            d = tmp_path / excl / "nested"
            d.mkdir(parents=True)
            (d / "LOCK.user.txt").write_text("owner: test\n", encoding="utf-8")

        # Also create a legitimate clean directory
        (tmp_path / "src").mkdir()

        # Check dir should skip all excluded dirs and report free
        exit_code = _check_dir(tmp_path, as_json=True, strict=False)
        assert exit_code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["descendants_complete"] is True
        assert payload["locks"] == []
        assert payload["target_type"] == "directory"

    def test_file_target_succeeds_without_descendant_walk(self, tmp_path, capsys):
        """--check-dir on an existing file succeeds without descending."""
        f = tmp_path / "module.py"
        f.write_text("print('hello')", encoding="utf-8")

        exit_code = _check_dir(f, as_json=True, strict=False)
        assert exit_code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["checked"] == str(f.resolve())
        assert payload["target_type"] == "file"
        assert payload["descendants_complete"] is True
        assert payload["locks"] == []

    def test_file_target_ancestor_lock_fails_closed(self, tmp_path, capsys):
        """Ancestor lock above a file still locks the file (fail-closed)."""
        f = tmp_path / "sub" / "script.py"
        f.parent.mkdir(parents=True)
        f.write_text("code", encoding="utf-8")

        # Place lock in tmp_path (ancestor)
        stamp = datetime.now().strftime("%Y-%m-%dT%H:%M")
        (tmp_path / "LOCK.user.txt").write_text(
            f"owner: operator\ncreated: {stamp}\nexpires_after: 24h\n", encoding="utf-8"
        )

        exit_code = _check_dir(f, as_json=True, strict=False)
        assert exit_code == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["target_type"] == "file"
        assert len(payload["locks"]) == 1
        assert payload["locks"][0]["path"] == str(tmp_path / "LOCK.user.txt")

    def test_file_target_parent_scoped_lock_respects_file(self, tmp_path, capsys):
        """Lock in parent with protected_paths only locks the specified target file."""
        f1 = tmp_path / "allowed.py"
        f2 = tmp_path / "blocked.py"
        f1.write_text("allowed", encoding="utf-8")
        f2.write_text("blocked", encoding="utf-8")

        stamp = datetime.now().strftime("%Y-%m-%dT%H:%M")
        (tmp_path / "LOCK.starter.txt").write_text(
            f"owner: agent\ncreated: {stamp}\nexpires_after: 24h\npaths_version: 1\nprotected_paths: blocked.py\n",
            encoding="utf-8",
        )

        # blocked.py is locked
        assert _check_dir(f2, as_json=True, strict=False) == 1
        capsys.readouterr()

        # allowed.py is free
        assert _check_dir(f1, as_json=True, strict=False) == 0
        capsys.readouterr()

    def test_shallow_flag_skips_descendants(self, tmp_path, capsys):
        """--shallow skips descendant checking and reports free if target and ancestors are free."""
        sub = tmp_path / "nested"
        sub.mkdir()
        (sub / "LOCK.user.txt").write_text("owner: agent\n", encoding="utf-8")

        # Normal check sees nested lock
        assert _check_dir(tmp_path, as_json=True, strict=False, shallow=False) == 1
        capsys.readouterr()

        # Shallow check ignores nested lock
        assert _check_dir(tmp_path, as_json=True, strict=False, shallow=True) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["descendants_complete"] is True
        assert payload["locks"] == []

    def test_undetermined_reason_on_walk_limit(self, tmp_path, monkeypatch, capsys):
        """When descendant walk limit is exceeded, undetermined_reason is set."""
        (tmp_path / "d1").mkdir()
        (tmp_path / "d2").mkdir()
        monkeypatch.setattr(lock_scan, "CHECK_DIR_MAX_DESCENDANTS", 1)

        assert _check_dir(tmp_path, as_json=True, strict=False) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["descendants_complete"] is False
        assert payload["undetermined_reason"] == "descendants-limit-exceeded"

    def test_undetermined_reason_on_walk_timeout(self, tmp_path, capsys):
        """When descendant walk times out, undetermined_reason is walk-timeout."""
        (tmp_path / "d1").mkdir()
        assert _check_dir(tmp_path, as_json=True, strict=False, walk_timeout=-1.0) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["descendants_complete"] is False
        assert payload["undetermined_reason"] == "walk-timeout"


class TestCodexTransientSubtreeExclusions:
    """T-20261116-818605502: skip transient .codex/{tmp,sessions,archived_sessions} subtrees
    while keeping .codex itself and .codex/{automations,hooks,...} strictly fail-closed."""

    def test_codex_tmp_and_sessions_locks_are_skipped(self, tmp_path, monkeypatch, capsys):
        codex_dir = tmp_path / ".codex"
        for rel in (
            Path("tmp") / "run1",
            Path("tmp") / "lock-master2044-fixture" / "sub",
            Path("sessions") / "2026" / "11" / "rollout-1",
            Path("archived_sessions") / "2026-10",
        ):
            d = codex_dir / rel
            d.mkdir(parents=True, exist_ok=True)
            (d / "LOCK.user.txt").write_text("owner: user\nremovable_by: user\n", encoding="utf-8")
            (d / "LOCK.txt").write_text("owner: codex@OTHERHOST\n", encoding="utf-8")
            (d / "TEST.txt").write_text("legacy\n", encoding="utf-8")

        # Legitimate sibling directories without locks
        (codex_dir / "automations" / "daily").mkdir(parents=True)
        (codex_dir / "hooks").mkdir(parents=True)

        # 1. Direct --check-dir on <root>/.codex -> Exit 0
        assert _check_dir(codex_dir, as_json=True, strict=False) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["locks"] == []
        assert payload["descendants_complete"] is True

        # 2. Subprocess CLI invocation on <root>/.codex -> Exit 0
        cli = subprocess.run(
            [sys.executable, "-X", "utf8", str(Path(lock_scan.__file__)), "--check-dir", str(codex_dir), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert cli.returncode == 0, cli.stderr
        cli_payload = json.loads(cli.stdout)
        assert cli_payload["locks"] == []
        assert cli_payload["descendants_complete"] is True

        # 3. Parent <root> --check-dir -> Exit 0
        assert _check_dir(tmp_path, as_json=True, strict=False) == 0
        parent_payload = json.loads(capsys.readouterr().out)
        assert parent_payload["locks"] == []
        assert parent_payload["descendants_complete"] is True

        # 4. Relative '.' when CWD is <root>/.codex -> Exit 0
        monkeypatch.chdir(codex_dir)
        assert _check_dir(Path("."), as_json=True, strict=False) == 0
        dot_payload = json.loads(capsys.readouterr().out)
        assert dot_payload["locks"] == []
        assert dot_payload["descendants_complete"] is True

        # 5. Full root scan (iter_lock_dirs / collect_locks) also skips transient subtrees
        cfg = {
            "default_max_depth": 6,
            "shallow_depth": 2,
            "skip_dirs": [],
            "roots": [{"path": str(tmp_path)}, {"path": str(codex_dir)}],
        }
        assert lock_scan.collect_locks(cfg) == []

    def test_codex_case_variants_and_descendant_budget_not_consumed(self, tmp_path, monkeypatch, capsys):
        codex_upper = tmp_path / ".CODEX"
        for sub in ("TMP", "Sessions", "Archived_Sessions"):
            for idx in range(5):
                leaf = codex_upper / sub / f"item-{idx}"
                leaf.mkdir(parents=True)
                (leaf / "LOCK.user.txt").write_text("owner: user\n", encoding="utf-8")

        # Even with descendant limit = 2, excluded transient subtrees consume 0 visits.
        monkeypatch.setattr(lock_scan, "CHECK_DIR_MAX_DESCENDANTS", 2)
        assert _check_dir(codex_upper, as_json=True, strict=False) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["locks"] == []
        assert payload["descendants_complete"] is True

    @pytest.mark.parametrize(
        "locked_rel",
        [
            Path("."),
            Path("automations"),
            Path("automations") / "daily-sync",
            Path("hooks"),
        ],
    )
    def test_real_locks_in_codex_root_automations_and_hooks_block_fail_closed(
        self, tmp_path, capsys, locked_rel
    ):
        codex_dir = tmp_path / ".codex"
        (codex_dir / "tmp" / "run1").mkdir(parents=True)
        (codex_dir / "sessions" / "s1").mkdir(parents=True)
        target_lock_dir = codex_dir / locked_rel
        target_lock_dir.mkdir(parents=True, exist_ok=True)
        lock_file = target_lock_dir / "LOCK.user.txt"
        lock_file.write_text("owner: user\nremovable_by: user\n", encoding="utf-8")

        # Scanning <root>/.codex blocks fail-closed (Exit 1)
        assert _check_dir(codex_dir, as_json=True, strict=False) == 1
        payload = json.loads(capsys.readouterr().out)
        assert any(Path(row["path"]).resolve() == lock_file.resolve() for row in payload["locks"])

        # Scanning <root> blocks fail-closed (Exit 1)
        assert _check_dir(tmp_path, as_json=True, strict=False) == 1
        root_payload = json.loads(capsys.readouterr().out)
        assert any(Path(row["path"]).resolve() == lock_file.resolve() for row in root_payload["locks"])

        # Full scan collect_locks finds the governance lock as well
        cfg = {
            "default_max_depth": 6,
            "shallow_depth": 2,
            "skip_dirs": [],
            "roots": [{"path": str(codex_dir)}],
        }
        collected = lock_scan.collect_locks(cfg)
        assert [Path(r["path"]).resolve() for r in collected] == [lock_file.resolve()]

    @pytest.mark.parametrize(
        "non_excluded_rel, lock_body",
        [
            (Path("project") / "tmp", "owner: codex-cli@OTHERHOST\ncreated: not-a-valid-date\n"),
            (Path("project") / "sessions", "owner: agy@OTHERHOST\nremovable_by: user\n"),
            (Path("project") / "archived_sessions", "owner: user\n"),
            (Path(".codex") / "tmp_locks", "owner: codex@OTHERHOST\n"),
            (Path(".codex") / "sessions_active", "owner: claude-code@OTHERHOST\n"),
            (Path(".codex_other") / "tmp", "owner: kimi@OTHERHOST\n"),
        ],
    )
    def test_lookalike_paths_and_malformed_foreign_locks_stay_fail_closed(
        self, tmp_path, capsys, non_excluded_rel, lock_body
    ):
        d = tmp_path / non_excluded_rel
        d.mkdir(parents=True, exist_ok=True)
        (d / "LOCK.user.txt").write_text(lock_body, encoding="utf-8")

        assert _check_dir(tmp_path, as_json=True, strict=False) == 1
        payload = json.loads(capsys.readouterr().out)
        assert len(payload["locks"]) == 1

    def test_adversarial_probe_codex_skip_cannot_bypass_lock_guard(
        self, tmp_path, monkeypatch, capsys
    ):
        """Adversarial probe (CONTRIBUTING.md §3a): verify foreign actors, look-alike owners,
        Unicode/case variants, foreign sessions, header/newline injection, and missing payload
        fields all fail closed on .codex and .codex/automations while own session lock works."""
        plugin_dir = str(Path(__file__).resolve().parents[1] / "plugin")
        if plugin_dir not in sys.path:
            sys.path.insert(0, plugin_dir)
        import lock_guard

        monkeypatch.setenv("COMPUTERNAME", "TESTHOST")
        monkeypatch.setenv("ELLMOS_LOCK_ACTOR", "codex")
        monkeypatch.delenv("ELLMOS_LOCK_OWNER", raising=False)
        monkeypatch.delenv("ELLMOS_LOCK_LEASES", raising=False)
        monkeypatch.setenv("ELLMOS_LOCK_STATE_DIR", str(tmp_path / "_guard_state"))

        codex_dir = tmp_path / ".codex"
        auto_dir = codex_dir / "automations"
        auto_dir.mkdir(parents=True)
        target_cfg = auto_dir / "job.toml"
        target_cfg.write_text("enabled = true\n", encoding="utf-8")

        # Noise inside .codex/tmp and .codex/sessions must not interfere with own unlocked edit
        for noise in (codex_dir / "tmp" / "run1", codex_dir / "sessions" / "s1"):
            noise.mkdir(parents=True)
            (noise / "LOCK.user.txt").write_text("owner: user\nremovable_by: user\n", encoding="utf-8")

        own_payload = {
            "session_id": "11111111aaaa",
            "tool_name": "apply_patch",
            "cwd": str(codex_dir),
            "tool_input": {
                "command": "*** Begin Patch\n*** Update File: automations/job.toml\n@@\n-enabled = true\n+enabled = false\n*** End Patch\n"
            },
        }
        assert lock_guard.pretooluse(own_payload) is None

        # Foreign actors, look-alikes, Unicode Kelvin/fullwidth, foreign session, and key:value injection -> all denied
        hostile_locks = [
            "owner: codex-cli@TESTHOST\ncreated: 2026-11-22T12:00:00Z\nexpires_after: 24h\n",
            "owner: agy@TESTHOST\ncreated: 2026-11-22T12:00:00Z\nexpires_after: 24h\n",
            "owner: codex@TESTHOST_LOOKALIKE\ncreated: 2026-11-22T12:00:00Z\nexpires_after: 24h\n",
            "owner: codex@TEST\u212aOST\ncreated: 2026-11-22T12:00:00Z\nexpires_after: 24h\n",
            "owner: codex@TESTHOST.99999999\ncreated: 2026-11-22T12:00:00Z\nexpires_after: 24h\n",
            "owner: codex@TESTHOST.11111111\r\nowner: foreign@OTHERHOST\ncreated: invalid-ts\n",
            "LOCK.user.agy@OTHERHOST\npurpose: header without colon\n",
        ]
        lock_file = auto_dir / "LOCK.txt"
        for raw_lock in hostile_locks:
            lock_file.write_bytes(raw_lock.encode("utf-8"))
            verdict = lock_guard.pretooluse(own_payload)
            assert verdict is not None and verdict["hookSpecificOutput"]["permissionDecision"] == "deny"
            assert _check_dir(codex_dir, as_json=True, strict=False) == 1
            capsys.readouterr()

        # Own session lock allows own session, denies foreign session with different sid8
        lock_file.write_text(
            f"owner: codex@TESTHOST.11111111\ncreated: {lock_utils.created_utc_iso()}\nexpires_after: 24h\n",
            encoding="utf-8",
        )
        assert lock_guard.pretooluse(own_payload) is None
        foreign_session_payload = {**own_payload, "session_id": "22222222bbbb"}
        verdict = lock_guard.pretooluse(foreign_session_payload)
        assert verdict is not None and verdict["hookSpecificOutput"]["permissionDecision"] == "deny"

        # Missing / unparseable apply_patch target payload fails closed (exit code 2 on CLI)
        bad_cli = subprocess.run(
            [sys.executable, "-X", "utf8", str(Path(plugin_dir) / "lock_guard.py"), "pretooluse", "--actor", "codex"],
            input=json.dumps({"session_id": "11111111aaaa", "tool_name": "apply_patch", "cwd": str(codex_dir), "tool_input": {}}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert bad_cli.returncode == 2
