r"""Test der Zwillingsaufloesung Klon <-> OneDrive-Spiegel (T-20260913-785936980).

Der Regressionsfall in einem Satz: Ein Lock am OneDrive-Zwilling muss auch
sichtbar sein, wenn man den KLON prueft. `LOCK.user.*` ist absichtlich nicht
versioniert, ein frisch geklontes Repo kann ihn also gar nicht enthalten --
ohne Zwillingsaufloesung liest man dort aus einer leeren Stelle ein "frei".
Am 2026-09-10 hat genau das einen Judging-Hold ueberschritten.

Lauf:  PYTHONIOENCODING=utf-8 python test_twin_resolution.py
       (oder pytest; beides funktioniert, keine Fixtures noetig)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

import pytest
from pathlib import Path

# The implementation lives under pure-locking/ in the repository and next to
# the test in a deployment. Support both so the same file runs in either place.
HERE = Path(__file__).resolve().parent
CODE_DIR = HERE if (HERE / "lock_scan.py").is_file() else HERE.parent / "pure-locking"
sys.path.insert(0, str(CODE_DIR))

import lock_utils  # noqa: E402

B = chr(92)  # Backslash, bewusst nicht als Literal (Windows-Pfade in JSON)


def _pointer(repo_name: str, clone: Path, *, macos_clone: Path | str | None = None,
             repo_id: str | None = None) -> str:
    local_locator = {"repo_name": repo_name, "windows_default": str(clone)}
    if macos_clone is not None:
        local_locator["macos_default"] = str(macos_clone)
    elif lock_utils.platform.system() == "Darwin":
        # These generic synthetic fixtures model a same-host twin pair. A
        # Windows locator must not be treated as a macOS filesystem path.
        local_locator["macos_default"] = str(clone)
    return json.dumps({
        "schema": "ellmos-repo-pointer-v1",
        "repo_id": repo_id or f"ellmos-ai/{repo_name}",
        "local_locator": local_locator,
    }, ensure_ascii=False, indent=2)


def _setup(tmp: Path, *, pointer_ok: bool = True, with_lock: bool = True,
           clone_dirname: str = "demo-repo"):
    """Baut ein Klon/Zwilling-Paar wie in der Zwei-Baeume-Regel.

    clone_dirname weicht bewusst vom repo_name ab, wenn der Aufrufer das
    verlangt -- ein Klon darf auf der Platte anders heissen als im Pointer."""
    clone = tmp / "repos" / clone_dirname
    twin = tmp / "onedrive" / "demo-repo"
    clone.mkdir(parents=True)
    twin.mkdir(parents=True)
    if with_lock:
        # Der Lock liegt NUR am Zwilling -- wie im echten Fall.
        (twin / "LOCK.user.txt").write_text(
            "TEST-Lock, nur am OneDrive-Zwilling.\n", encoding="utf-8")
    (twin / lock_utils.REPO_POINTER_NAME).write_text(
        _pointer("demo-repo", clone) if pointer_ok else "{ kaputt",
        encoding="utf-8")

    index_path = tmp / "TWIN-INDEX.json"
    index = lock_utils.build_twin_index([clone, twin])
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    cfg = {"clone_roots": [str(tmp / "repos")], "index_path": str(index_path)}
    return clone, twin, cfg


def test_lock_am_zwilling_ist_vom_klon_aus_sichtbar():
    with tempfile.TemporaryDirectory() as td:
        clone, twin, cfg = _setup(Path(td))
        dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
        assert status == "ok", status
        assert [Path(d).resolve() for d in dirs] == [twin.resolve()], dirs
        # der eigentliche Regressionspunkt: der Lock ist ueber den Zwilling erreichbar
        assert lock_utils.active_locks(dirs[0]), "Lock am Zwilling nicht gefunden"


def test_foreign_absolute_mirror_path_is_not_free(tmp_path):
    clone = tmp_path / "repos" / "lock-master"
    clone.mkdir(parents=True)
    mirror = tmp_path / "User" / "onedrive" / "lock-master"
    mirror.mkdir(parents=True)
    (mirror / lock_utils.REPO_POINTER_NAME).write_text(
        _pointer("lock-master", clone), encoding="utf-8")
    (mirror / "LOCK.user.txt").write_text("user-held\n", encoding="utf-8")
    foreign = tmp_path / "lukas" / "onedrive" / "lock-master"
    index = lock_utils.build_twin_index([mirror])
    index["by_clone_path"][lock_utils._path_key(clone)] = [str(foreign)]
    index["by_repo_name"]["lock-master"] = [str(foreign)]
    index_path = tmp_path / "TWIN-INDEX.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    cfg = {"clone_roots": [str(clone.parent)], "index_path": str(index_path)}

    dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
    assert dirs == []
    assert status == "index-unresolved"


def test_legacy_and_foreign_host_indexes_are_unresolved(tmp_path):
    clone, twin, cfg = _setup(tmp_path)
    index_path = Path(cfg["index_path"])
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["schema"] = "ellmos-lock-twin-index-v1"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([], "index-unresolved")

    index["schema"] = lock_utils.TWIN_INDEX_SCHEMA
    index["producer_host"] = "OTHER-HOST"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([], "index-unresolved")
    assert twin.is_dir()


def test_missing_mapping_and_mismatched_pointer_are_unresolved(tmp_path):
    clone, twin, cfg = _setup(tmp_path)
    index_path = Path(cfg["index_path"])
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["by_clone_path"].clear()
    index["by_repo_name"].clear()
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([], "index-unmapped")

    index = lock_utils.build_twin_index([twin])
    index_path.write_text(json.dumps(index), encoding="utf-8")
    (twin / lock_utils.REPO_POINTER_NAME).write_text(
        _pointer("demo-repo", tmp_path / "another-clone"), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([], "index-unresolved")


def test_direct_pointer_with_absent_clone_is_unresolved(tmp_path):
    clone, twin, cfg = _setup(tmp_path)
    clone.rmdir()
    assert lock_utils.twin_dirs_for_path(twin, cfg) == ([], "pointer-unresolved")


def test_one_absent_or_invalid_twin_does_not_hide_other_twins(tmp_path):
    clone, twin, cfg = _setup(tmp_path)
    index_path = Path(cfg["index_path"])
    missing = tmp_path / "foreign-home" / "demo-repo"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["by_repo_name"]["demo-repo"].append(str(missing))
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([], "index-unresolved")
    assert twin.is_dir()

    index["by_repo_name"]["demo-repo"] = "not-a-list"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([], "index-unresolved")


def test_richtung_zwilling_zu_klon():
    """Wer den OneDrive-Pfad prueft, soll den Klon mitbekommen."""
    with tempfile.TemporaryDirectory() as td:
        clone, twin, cfg = _setup(Path(td))
        dirs, status = lock_utils.twin_dirs_for_path(twin, cfg)
        assert status == "ok", status
        assert [Path(d).resolve() for d in dirs] == [clone.resolve()], dirs


def test_fehlender_index_ist_fail_closed():
    with tempfile.TemporaryDirectory() as td:
        clone, _twin, cfg = _setup(Path(td))
        cfg = dict(cfg, index_path=str(Path(td) / "gibtsnicht.json"))
        dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
        assert status == "index-missing", status
        assert dirs == []


def test_unlesbarer_pointer_ist_fail_closed():
    """Ein kaputter Pointer darf das Repo nicht lautlos aus dem Index fallen
    lassen -- sonst meldet der Klon wieder 'frei'. Real passiert: der erste
    Testpointer dieses Tickets war selbst ungueltiges JSON."""
    with tempfile.TemporaryDirectory() as td:
        clone, _twin, cfg = _setup(Path(td), pointer_ok=False)
        dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
        assert status == "pointer-unreadable", status
        assert dirs == []


def test_ohne_konfiguration_kein_fehler():
    """Host ohne Spiegel: 'nicht anwendbar' ist kein Defekt (unavailable != empty)."""
    with tempfile.TemporaryDirectory() as td:
        clone, _twin, _cfg = _setup(Path(td))
        assert lock_utils.twin_dirs_for_path(clone, None) == ([], "not-applicable")


def test_pfad_ausserhalb_der_clone_roots():
    with tempfile.TemporaryDirectory() as td:
        _clone, _twin, cfg = _setup(Path(td))
        fremd = Path(td) / "woanders"
        fremd.mkdir()
        assert lock_utils.twin_dirs_for_path(fremd, cfg) == ([], "not-applicable")


def test_lock_wird_auch_aus_einem_unterordner_gesehen():
    """Ein Lock am Repo-Root bindet alles darunter -- auch fuer die
    Zwillingsaufloesung. Vorher wurde nur das letzte Pfadsegment im Index
    gesucht: ein Aufruf aus <klon>/src meldete "frei", obwohl der Zwilling
    gesperrt war. Im Review gefunden (T-20260913-715231627)."""
    with tempfile.TemporaryDirectory() as td:
        clone, twin, cfg = _setup(Path(td))
        unterordner = clone / "src" / "tief"
        unterordner.mkdir(parents=True)
        dirs, status = lock_utils.twin_dirs_for_path(unterordner, cfg)
        assert status == "ok", status
        assert twin.resolve() in [Path(d).resolve() for d in dirs], dirs
        assert lock_utils.active_locks(twin), "Lock am Zwilling nicht gefunden"


def test_native_repo_boundary_distinguishes_package_git_root_and_worktree(tmp_path, monkeypatch, capsys):
    import lock_scan

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    # The fixture has its own roots; the agent's enclosing scratch lock
    # is outside both test trees and is not part of this fixture's evidence.
    native_active_locks = lock_utils.active_locks_for_path
    monkeypatch.setattr(lock_utils, "active_locks_for_path", lambda *args, **kwargs: [
        hit for hit in native_active_locks(*args, **kwargs) if hit[3].is_relative_to(tmp_path)
    ])
    clone, mirror, cfg = _setup(tmp_path, with_lock=False)
    package = clone / clone.name
    package.mkdir()
    scoped_file = package / "locked.py"
    scoped_file.touch()
    sibling = package / "sibling.py"
    sibling.touch()

    def git(directory, *args):
        return subprocess.run(
            ["git", "-C", str(directory), *args], check=True, capture_output=True,
        )

    git(clone, "init", "-q")
    roots_file = tmp_path / "roots.json"
    roots_file.write_text(json.dumps({
        "roots": [{"path": str(tmp_path)}],
        "twin_resolution": cfg,
    }), encoding="utf-8")

    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([mirror], "ok")
    assert lock_utils.twin_dirs_for_path(package, cfg) == (
        [mirror, mirror / package.name], "ok")

    scoped_lock = mirror / "LOCK.scoped.txt"
    scoped_lock.write_text(
        "owner: fixture\nexpires_after: 24h\npaths_version: 1\n"
        f"protected_paths: {package.name}/{scoped_file.name}\n",
        encoding="utf-8",
    )

    def scan_with_lock(target):
        rc = lock_scan._check_dir(target, True, True, roots_file)
        result = json.loads(capsys.readouterr().out)
        assert rc == 1 and result["twin_status"] == "ok"
        assert {(Path(hit["path"]), hit["from_twin"]) for hit in result["locks"]} == {(scoped_lock, True)}

    def scan_clear(target):
        rc = lock_scan._check_dir(target, True, True, roots_file)
        result = json.loads(capsys.readouterr().out)
        assert rc == 0 and result["twin_status"] == "ok" and not result["locks"]

    scan_with_lock(scoped_file)
    scan_clear(sibling)

    git(clone, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-q", "--allow-empty", "-m", "fixture")
    worktree = clone.parent / "temporary-worktree"
    git(clone, "worktree", "add", "-q", "--detach", str(worktree))
    assert (worktree / ".git").is_file()
    worktree_file = worktree / package.name / scoped_file.name
    worktree_file.parent.mkdir()
    worktree_file.touch()
    scan_with_lock(worktree_file)

    # A real inner Git boundary does not inherit the outer twin; the stale
    # name hint stays unresolved until the inner mapping is proved.
    git(package, "init", "-q")
    assert lock_utils.twin_dirs_for_path(package, cfg) == ([], "index-unresolved")
    inner_mirror = mirror.parent / "inner"
    inner_mirror.mkdir()
    (inner_mirror / lock_utils.REPO_POINTER_NAME).write_text(
        _pointer("inner", package), encoding="utf-8",
    )
    index_file = Path(cfg["index_path"])
    index = json.loads(index_file.read_text(encoding="utf-8"))
    index["by_clone_path"][lock_utils._path_key(package)] = [str(inner_mirror)]
    # The exact inner mapping and a stale outer name entry can coexist in
    # a cached index. Neither the stale twin nor a clear verdict is safe.
    for named_mirrors in ([mirror], [inner_mirror, mirror]):
        index["by_repo_name"][package.name] = list(map(str, named_mirrors))
        index_file.write_text(json.dumps(index), encoding="utf-8")
        assert lock_utils.twin_dirs_for_path(package, cfg) == ([], "index-unresolved")
        rc = lock_scan._check_dir(scoped_file, True, True, roots_file)
        result = json.loads(capsys.readouterr().out)
        assert rc == 1 and result["twin_status"] == "index-unresolved"
        assert result["undetermined_reason"] == "twin-status-index-unresolved"
        assert not result["locks"]

    # Two distinct mirrors with current pointers to the inner repository
    # are still valid even when one is discovered only through the name.
    inner_alias = mirror.parent / "inner-alias"
    inner_alias.mkdir()
    (inner_alias / lock_utils.REPO_POINTER_NAME).write_text(
        _pointer(package.name, package), encoding="utf-8",
    )
    index["by_repo_name"][package.name] = [str(inner_mirror), str(inner_alias)]
    index_file.write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(package, cfg) == ([inner_mirror, inner_alias], "ok")
    scan_clear(scoped_file)


def test_klon_ordner_darf_anders_heissen_als_repo_name():
    """Der Klon auf der Platte traegt nicht zwingend den repo_name. Die
    Aufloesung ueber den DEKLARIERTEN Klonpfad muss trotzdem greifen -- sonst
    meldet der Check "frei", waehrend der Zwilling gesperrt ist. Im Review
    gefunden (T-20260913-715231627)."""
    with tempfile.TemporaryDirectory() as td:
        clone, twin, cfg = _setup(Path(td), clone_dirname="anders-benannt")
        assert clone.name != "demo-repo"
        dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
        assert status == "ok", status
        assert twin.resolve() in [Path(d).resolve() for d in dirs], dirs


def test_andere_pointer_schemata_gelten_als_lesbar(monkeypatch):
    """REPO.pointer.json existiert im Bestand in mehreren Formen. Am lebenden
    Baum gemessen: 3 von 29 Pointern nannten weder local_locator.repo_name noch
    repo_id, sondern top-level repo_name/canonical_path bzw. project/local_clone.
    Sie als "unlesbar" zu behandeln haette drei gesunde Repos fail-closed
    blockiert -- ein Waechter, der grundlos Alarm schlaegt, wird nicht mehr
    gelesen. (T-20260913-715231627)"""
    # This legacy-schema compatibility check is about the Windows locator
    # spelling; keep it independent from the host running the test suite.
    monkeypatch.setattr(lock_utils.platform, "system", lambda: "Windows")
    varianten = [
        {"local_locator": {"repo_name": "demo", "windows_default": "C:/x/demo"}},
        {"repo_name": "demo", "canonical_path": "C:/x/demo"},
        {"project": "demo", "local_clone": "C:/x/demo"},
        {"canonical_remote": "https://github.com/org/demo.git", "local_clone": "C:/x/demo"},
        {"module": "demo", "source_of_truth": "C:/x/demo"},
    ]
    for v in varianten:
        assert lock_utils._pointer_repo_name(v) == "demo", v
        assert lock_utils._pointer_clone_path(v) is not None, v
    # Ein Pointer, der ueber seinen Klon nichts sagt, bleibt unlesbar.
    assert lock_utils._pointer_repo_name({"schema": "x"}) is None


def test_macos_locator_is_platform_selected_and_legacy_hosts_are_unchanged(monkeypatch):
    pointer = {
        "local_locator": {
            "repo_name": "demo",
            "windows_default": "C:/_LOCAL_DEV/repos/demo",
            "macos_default": "/Users/lukas/services/demo",
        }
    }
    monkeypatch.setattr(lock_utils.platform, "system", lambda: "Darwin")
    assert lock_utils._pointer_clone_path(pointer).as_posix() == "/Users/lukas/services/demo"

    monkeypatch.setattr(lock_utils.platform, "system", lambda: "Windows")
    assert lock_utils._pointer_clone_path(pointer).as_posix() == "C:/_LOCAL_DEV/repos/demo"

    monkeypatch.setattr(lock_utils.platform, "system", lambda: "Linux")
    assert lock_utils._pointer_clone_path(pointer).as_posix() == "C:/_LOCAL_DEV/repos/demo"


def test_macos_missing_wrong_platform_and_ambiguous_locators_fail_closed(
        tmp_path, monkeypatch):
    monkeypatch.setattr(lock_utils.platform, "system", lambda: "Darwin")
    clone = tmp_path / "repos" / "demo"
    clone.mkdir(parents=True)
    twin = tmp_path / "onedrive" / "demo"
    twin.mkdir(parents=True)
    index_path = tmp_path / "TWIN-INDEX.ASUS-GEI.json"
    cfg = {"clone_roots": [str(clone.parent)], "index_path": str(index_path)}

    # A Windows-only locator remains explicit but cannot become a Mac path.
    pointer = {
        "schema": "ellmos-repo-pointer-v1",
        "repo_id": "ellmos-ai/demo",
        "local_locator": {
            "repo_name": "demo",
            "windows_default": "C:/_LOCAL_DEV/repos/demo",
        },
    }
    pointer_path = twin / lock_utils.REPO_POINTER_NAME
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils._pointer_clone_path(pointer) is None
    assert lock_utils.twin_dirs_for_path(twin, cfg) == ([], "pointer-unresolved")

    index = lock_utils.build_twin_index([twin])
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([], "index-unresolved")

    # Two different active-platform declarations are not resolved by order.
    pointer["local_locator"]["macos_default"] = str(clone)
    pointer["macos_default"] = str(tmp_path / "other-repos" / "demo")
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils._pointer_clone_path(pointer) is None
    assert lock_utils.twin_dirs_for_path(twin, cfg) == ([], "pointer-unresolved")


def test_macos_index_uses_declared_path_and_rejects_same_name_foreign_remote(
        tmp_path, monkeypatch):
    monkeypatch.setattr(lock_utils.platform, "system", lambda: "Darwin")
    clone_root = tmp_path / "repos"
    clone = clone_root / "demo"
    clone.mkdir(parents=True)
    twin = tmp_path / "onedrive" / "demo"
    twin.mkdir(parents=True)
    pointer_path = twin / lock_utils.REPO_POINTER_NAME
    index_path = tmp_path / "TWIN-INDEX.ASUS-GEI.json"
    cfg = {"clone_roots": [str(clone_root)], "index_path": str(index_path)}
    pointer_path.write_text(
        _pointer("demo", Path("C:/_LOCAL_DEV/repos/demo"), macos_clone=clone),
        encoding="utf-8")
    (twin / "LOCK.user.txt").write_text(
        "synthetic foreign lock\n", encoding="utf-8")

    index = lock_utils.build_twin_index([twin], cfg)
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(twin, cfg) == ([clone], "ok")
    dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
    assert status == "ok", status
    assert dirs == [twin]
    assert lock_utils.active_locks(dirs[0]), "Counterpart lock was not visible"

    # Same repository basename is insufficient when a pointer names another
    # absolute clone path under a different remote identity.
    foreign_clone = tmp_path / "foreign" / "demo"
    foreign_clone.mkdir(parents=True)
    pointer_path.write_text(
        _pointer("demo", Path("C:/_LOCAL_DEV/repos/demo"),
                 macos_clone=foreign_clone, repo_id="other-org/demo.git"),
        encoding="utf-8")
    index = lock_utils.build_twin_index([twin], cfg)
    index_path.write_text(json.dumps(index), encoding="utf-8")
    dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
    assert dirs == []
    assert status == "index-unresolved"


def test_legacy_pointer_dateien_bleiben_lesbar(tmp_path):
    clone, twin, cfg = _setup(tmp_path)
    for pointer in (
        {"repo_name": "demo-repo", "canonical_path": str(clone)},
        {"project": "demo-repo", "local_clone": str(clone)},
        {"local_locator": None, "repo_id": "ellmos-ai/demo-repo",
         "source_of_truth": str(clone)},
    ):
        (twin / lock_utils.REPO_POINTER_NAME).write_text(
            json.dumps(pointer), encoding="utf-8")
        index = lock_utils.build_twin_index([twin])
        Path(cfg["index_path"]).write_text(json.dumps(index), encoding="utf-8")
        assert lock_utils.twin_dirs_for_path(clone, cfg) == ([twin], "ok")
        assert lock_utils.twin_dirs_for_path(twin, cfg) == ([clone], "ok")


def test_check_dir_nichtexistenter_pfad_ist_kein_frei():
    """Regressionsfall T-20260922-626871087: ein vertippter/veralteter Pfad
    wurde als 'free' (Exit 0) gemeldet -- Path.resolve() normalisiert einen
    nicht existierenden Pfad ohne Fehler, ohne expliziten Existenz-Check sieht
    das wie ein echtes 'frei' aus. Live-Fall: --check-dir bekam
    '.../.HACKATHONS/2026-roshambo' (ohne '.TOPICS') und meldete Exit 0,
    obwohl der echte Ordner ein aktives LOCK.user.txt trug. Das ist KEIN
    Zwillings-/Zwei-Baeume-Problem -- die Zwillingsaufloesung selbst
    funktioniert (siehe alle Tests oben); der fehlende Pfad wurde nur nie
    als Fehler erkannt."""
    with tempfile.TemporaryDirectory() as td:
        roots = Path(td) / "lock_roots.json"
        roots.write_text(json.dumps({
            "default_max_depth": 4, "shallow_depth": 2, "skip_dirs": [],
            # On macOS tempfile may start with /var -> /private/var. Declare
            # the fixture root so this prefix alias stays outside the project.
            "roots": [{"path": str(Path(td))}],
        }, ensure_ascii=False), encoding="utf-8")
        missing = Path(td) / "does-not-exist" / "2026-roshambo"

        result = subprocess.run(
            [sys.executable, str(CODE_DIR / "lock_scan.py"),
             "--check-dir", str(missing), "--roots-file", str(roots)],
            capture_output=True, text=True)
        assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
        assert "does not exist" in (result.stdout + result.stderr)

        result_json = subprocess.run(
            [sys.executable, str(CODE_DIR / "lock_scan.py"),
             "--check-dir", str(missing), "--roots-file", str(roots), "--json"],
            capture_output=True, text=True)
        assert result_json.returncode == 2, result_json.returncode
        payload = json.loads(result_json.stdout)
        assert payload["error"] == "target-not-found"


def test_check_dir_exitcodes_end_to_end():
    """lock_scan --check-dir: Exit 1 ueber den Zwilling, Exit 0 ohne Lock.
    Exitcode OHNE Pipe messen -- sonst misst man die Pipe (LOCK-SYSTEM.md)."""
    with tempfile.TemporaryDirectory() as td:
        clone, twin, cfg = _setup(Path(td))
        roots = Path(td) / "lock_roots.json"
        roots.write_text(json.dumps({
            "default_max_depth": 4, "shallow_depth": 2, "skip_dirs": [],
            "roots": [{"path": str(Path(td) / "repos")}],
            "twin_resolution": cfg,
        }, ensure_ascii=False), encoding="utf-8")

        def run(target: Path) -> int:
            return subprocess.run(
                [sys.executable, str(CODE_DIR / "lock_scan.py"),
                 "--check-dir", str(target), "--roots-file", str(roots)],
                capture_output=True, text=True).returncode

        assert run(clone) == 1, "Lock am Zwilling wurde vom Klon aus nicht gesehen"
        (twin / "LOCK.user.txt").unlink()
        assert run(clone) == 0, "ohne Lock muss der Klon frei sein"


def test_klon_ohne_spiegel_mit_und_ohne_deklaration():
    """T-20261031-777535853: Ein Klon unter clone_root ohne OneDrive-Zwilling
    bleibt ohne Deklaration fail-closed UNDETERMINED (Exit 1), wird aber mit
    ausdruecklicher no_mirror-Deklaration (im Slot-Manifest repos.json, in
    twin_resolution.no_mirror oder im Index) als 'ok' / frei (Exit 0) aufgeloest.
    Ein echter Spiegel-Lock hat weiterhin Vorrang vor einer no_mirror-Deklaration."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        repos_root = tmp / "repos"
        unmapped_clone = repos_root / "unmapped-repo"
        declared_clone = repos_root / "declared-no-mirror"
        manifest_clone = repos_root / "manifest-no-mirror"
        mirrored_clone = repos_root / "mirrored-repo"
        mirror_dir = tmp / "onedrive" / "mirrored-repo"
        for d in (unmapped_clone, declared_clone / "src", manifest_clone, mirrored_clone, mirror_dir):
            d.mkdir(parents=True, exist_ok=True)

        (mirror_dir / lock_utils.REPO_POINTER_NAME).write_text(
            _pointer("mirrored-repo", mirrored_clone), encoding="utf-8")
        (mirror_dir / "LOCK.user.txt").write_text("user lock on mirror\n", encoding="utf-8")

        manifest_path = tmp / "repos.json"
        manifest_path.write_text(json.dumps({
            "schema": "repos-manifest-v1",
            "repos": [
                {"name": "manifest-no-mirror", "path": str(manifest_clone), "no_mirror": True},
                {"name": "unmapped-repo", "path": str(unmapped_clone)},
                {"name": "mirrored-repo", "path": str(mirrored_clone), "no_mirror": True},
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        index_path = tmp / "TWIN-INDEX.json"
        cfg = {
            "clone_roots": [str(repos_root)],
            "index_path": str(index_path),
            "no_mirror": ["declared-no-mirror"],
            "no_mirror_manifests": [str(manifest_path)],
        }
        index = lock_utils.build_twin_index([mirror_dir], cfg)
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

        # 1. Ohne Deklaration -> weiter fail-closed index-unmapped
        assert lock_utils.twin_dirs_for_path(unmapped_clone, cfg) == ([], "index-unmapped")

        # 2. Mit Deklaration (via no_mirror bzw. repos.json) -> ([], 'ok'), auch aus Unterordner
        assert lock_utils.twin_dirs_for_path(declared_clone, cfg) == ([], "ok")
        assert lock_utils.twin_dirs_for_path(declared_clone / "src", cfg) == ([], "ok")
        assert lock_utils.twin_dirs_for_path(manifest_clone, cfg) == ([], "ok")

        # 3. Echter Spiegel gewinnt trotz no_mirror-Eintrag
        dirs, status = lock_utils.twin_dirs_for_path(mirrored_clone, cfg)
        assert status == "ok"
        assert [Path(d).resolve() for d in dirs] == [mirror_dir.resolve()]

        # 4. End-to-End ueber lock_scan.py --check-dir
        roots = tmp / "lock_roots.json"
        roots.write_text(json.dumps({
            "default_max_depth": 4, "shallow_depth": 2, "skip_dirs": [],
            "roots": [{"path": str(repos_root)}, {"path": str(tmp / "onedrive")}],
            "twin_resolution": cfg,
        }, ensure_ascii=False), encoding="utf-8")

        def check_dir(target: Path) -> tuple[int, dict]:
            res = subprocess.run(
                [sys.executable, str(CODE_DIR / "lock_scan.py"),
                 "--check-dir", str(target), "--roots-file", str(roots), "--json"],
                capture_output=True, text=True)
            return res.returncode, json.loads(res.stdout)

        rc_unmapped, p_unmapped = check_dir(unmapped_clone)
        assert rc_unmapped == 1 and p_unmapped["twin_status"] == "index-unmapped"

        rc_declared, p_declared = check_dir(declared_clone)
        assert rc_declared == 0 and p_declared["twin_status"] == "ok"

        rc_manifest, p_manifest = check_dir(manifest_clone)
        assert rc_manifest == 0 and p_manifest["twin_status"] == "ok"

        rc_mirrored, p_mirrored = check_dir(mirrored_clone)
        assert rc_mirrored == 1 and len(p_mirrored["locks"]) == 1

        # 5. Korruptes no_mirror-Feld im Index ist fail-closed index-unresolved
        bad_index = dict(index, no_mirror="invalid-not-a-list")
        index_path.write_text(json.dumps(bad_index), encoding="utf-8")
        assert lock_utils.twin_dirs_for_path(declared_clone, cfg) == ([], "index-unresolved")


# ---------------------------------------------------------------- Verschwundene Worktrees & Zwillingsindex-Resilienz (T-20261107-754743212)

def test_vanished_worktree_under_clone_roots_does_not_block_existing_clone_with_mirror(tmp_path):
    clone, twin, cfg = _setup(tmp_path)
    index_path = Path(cfg["index_path"])
    index = json.loads(index_path.read_text(encoding="utf-8"))

    # Simuliere einen veralteten Indexeintrag fuer einen geloeschten Worktree unter clone_roots
    vanished_wt = tmp_path / "repos" / "worktrees" / "demo-repo-temp-wt"
    assert not vanished_wt.exists(), "Worktree-Pfad darf nicht existieren"

    key = lock_utils._path_key(clone)
    index["by_clone_path"].setdefault(key, []).append(str(vanished_wt))
    index["by_repo_name"].setdefault("demo-repo", []).append(str(vanished_wt))
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    # Der geloeschte Worktree-Pfad darf den intakten Klon + Spiegel nicht blockieren
    dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
    assert status == "ok", f"Erwartet 'ok', erhalten '{status}'"
    assert [Path(d).resolve() for d in dirs] == [twin.resolve()], dirs


def test_adversarial_vanished_onedrive_mirror_stays_fail_closed_index_unresolved(tmp_path):
    """Adversarial-Probe: Ein echter fehlender OneDrive-Spiegelpfad (ausserhalb von clone_roots)
    MUSS fail-closed index-unresolved bleiben, auch wenn ein geloeschter Worktree vorliegt."""
    clone, twin, cfg = _setup(tmp_path)
    index_path = Path(cfg["index_path"])
    index = json.loads(index_path.read_text(encoding="utf-8"))

    # Entferne den echten OneDrive-Spiegel von der Platte
    import shutil
    shutil.rmtree(twin)
    assert not twin.exists(), "OneDrive-Spiegel muss entfernt sein"

    # Fuege zusaetzlich einen geloeschten Worktree unter clone_roots ein
    vanished_wt = tmp_path / "repos" / "demo-wt"
    assert not vanished_wt.exists()
    key = lock_utils._path_key(clone)
    index["by_clone_path"][key] = [str(vanished_wt), str(twin)]
    index["by_repo_name"]["demo-repo"] = [str(vanished_wt), str(twin)]
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
    assert status == "index-unresolved", f"Echter fehlender Spiegel MUSS index-unresolved sein, war: {status}"
    assert dirs == []


def test_build_twin_index_ignores_worktrees_and_clones_under_clone_roots(tmp_path):
    repos_root = tmp_path / "repos"
    onedrive_root = tmp_path / "onedrive"
    repos_root.mkdir()
    onedrive_root.mkdir()

    clone = repos_root / "demo-repo"
    clone.mkdir()
    (clone / ".git").mkdir()
    wt = repos_root / "worktrees" / "demo-repo-wt"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: ../../demo-repo/.git/worktrees/demo-repo-wt\n", encoding="utf-8")
    twin = onedrive_root / "demo-repo"
    twin.mkdir()

    # Worktree traegt versehentlich REPO.pointer.json
    (wt / lock_utils.REPO_POINTER_NAME).write_text(_pointer("demo-repo", clone), encoding="utf-8")
    (twin / lock_utils.REPO_POINTER_NAME).write_text(_pointer("demo-repo", clone), encoding="utf-8")

    cfg = {"clone_roots": [str(repos_root)]}
    index = lock_utils.build_twin_index([clone, wt, twin], cfg)

    # Worktree darf NIEMALS als Zwillingsspiegel im Index landen!
    assert str(wt) not in index["by_repo_name"].get("demo-repo", [])
    key = lock_utils._path_key(clone)
    assert str(wt) not in index["by_clone_path"].get(key, [])
    # Echter OneDrive-Spiegel muss im Index stehen
    assert str(twin) in index["by_repo_name"].get("demo-repo", [])
    assert str(twin) in index["by_clone_path"].get(key, [])


def test_onedrive_mirror_with_legacy_git_is_indexed(tmp_path):
    """Ein OneDrive-Spiegel ausserhalb von clone_roots, der noch ein historisches
    .git-Verzeichnis traegt (z. B. onedrive_git_repos.json / Research-Hybrid oder
    noch nicht bereinigte Software-Spiegel), darf beim Indexbau NICHT uebersprungen
    werden -- sonst faellt sein REPO.pointer.json aus dem Index und Locks am
    OneDrive-Pfad bleiben vom Klon aus unsichtbar bzw. der Klon meldet UNKNOWN."""
    repos_root = tmp_path / "repos"
    onedrive_root = tmp_path / "onedrive"
    clone = repos_root / "abc-hct"
    twin = onedrive_root / "research" / "abc" / "_github" / "abc-hct"
    clone.mkdir(parents=True)
    # Echtes Git-Repo: der Aufloeser prueft die Git-Grenze (git_worktree_top_dir), ein leeres .git genuegt nicht.
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    twin.mkdir(parents=True)
    (twin / ".git").mkdir()
    (twin / lock_utils.REPO_POINTER_NAME).write_text(_pointer("abc-hct", clone), encoding="utf-8")
    (twin.parent.parent / "LOCK.abc-run.txt").write_text("active parent lock\n", encoding="utf-8")

    index_path = tmp_path / "TWIN-INDEX.json"
    cfg = {"clone_roots": [str(repos_root)], "index_path": str(index_path)}
    index = lock_utils.build_twin_index([clone, twin], cfg)
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    assert str(clone) not in index["by_repo_name"].get("abc-hct", [])
    assert str(twin) in index["by_repo_name"].get("abc-hct", [])
    dirs, status = lock_utils.twin_dirs_for_path(clone, cfg)
    assert status == "ok", status
    assert [Path(d).resolve() for d in dirs] == [twin.resolve()], dirs



# ---------------------------------------------------------------- Overlay-Zwilling (T-20261129-886198781)
# Ein Spiegel darf per `overlays[]` ein zweites Repo additiv tragen
# (REPO-POINTER-SCHEMA.md). Der Klon dieses Overlay-Repos hat den Spiegel zum
# Zwilling. Abgeleitet wird das aus dem Pointer, nicht von Hand deklariert.
# Sicherheitsrichtung: ein fehlendes oder kaputtes overlays[] darf nie "frei"
# ergeben, sondern bleibt "index-unmapped" (UNBESTIMMT).

def _overlay_setup(tmp_path, overlays):
    repos_root = tmp_path / "repos"
    mirror = tmp_path / "onedrive" / "base-mirror"
    base_clone = repos_root / "base-repo"
    overlay_clone = repos_root / "overlay-repo"
    for d in (base_clone, mirror):
        d.mkdir(parents=True)
    _git_clone_fixture(overlay_clone, _OVERLAY_OK["repo"])
    pointer = json.loads(_pointer("base-repo", base_clone))
    if overlays is not None:
        pointer["overlays"] = overlays
    (mirror / lock_utils.REPO_POINTER_NAME).write_text(json.dumps(pointer), encoding="utf-8")
    index_path = tmp_path / "TWIN-INDEX.json"
    manifest = mirror.parent / ".SYNC" / "active" / "repos.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({
        "schema": "repos-manifest-v1", "slot": "active", "host": lock_utils.platform.node(),
        "repos": [{"name": overlay_clone.name, "origin": _OVERLAY_OK["repo"], "path": str(overlay_clone)}],
    }), encoding="utf-8")
    cfg = {"clone_roots": [str(repos_root)], "index_path": str(index_path), "slot_manifests": [str(manifest)],
           "slot_manifest_repo_ids": ["fixture/unrelated-base-selection"]}
    index_path.write_text(json.dumps(lock_utils.build_twin_index([mirror], cfg)), encoding="utf-8")
    return base_clone, overlay_clone, mirror, cfg


_OVERLAY_OK = {"repo_id": "fixture/overlay-repo", "repo": "https://github.example/fixture/overlay-repo.git",
               "branch": "main", "rule": "source-minus-base"}


def test_overlay_clone_resolves_to_the_mirror_and_sees_its_lock(tmp_path):
    base_clone, overlay_clone, mirror, cfg = _overlay_setup(tmp_path, [_OVERLAY_OK])
    (mirror / "LOCK.user.txt").write_text("lock on the mirror\n", encoding="utf-8")
    (overlay_clone / "sub").mkdir()
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([base_clone, overlay_clone], "ok")
    for target in (overlay_clone, overlay_clone / "sub"):
        dirs, status = lock_utils.twin_dirs_for_path(target, cfg)
        assert status == "ok", status
        assert mirror.resolve() in [Path(d).resolve() for d in dirs], dirs
        assert any(lock_utils.active_locks(Path(d)) for d in dirs), "mirror lock invisible"
    # the base clone keeps resolving to the same mirror
    dirs, status = lock_utils.twin_dirs_for_path(base_clone, cfg)
    assert status == "ok" and [Path(d).resolve() for d in dirs] == [mirror.resolve()]


def test_overlay_without_or_with_broken_overlays_stays_unmapped(tmp_path):
    broken = (
        None,                                              # not declared at all
        [],                                                # empty
        "overlay-repo",                                    # not a list
        [None, 7, {"rule": "source-minus-base"}],          # no usable repo_id
        [{"repo_id": 5}],                                  # repo_id not a string
        [{"repo_id": "ellmos-ai/another-repo"}],           # names a different repo
        [{"repo_id": "ellmos-ai/"}],                       # empty tail
    )
    for i, overlays in enumerate(broken):
        sub = tmp_path / f"case{i}"
        sub.mkdir()
        base, overlay_clone, mirror, cfg = _overlay_setup(sub, overlays)
        (mirror / "LOCK.user.txt").write_text("lock on the mirror\n", encoding="utf-8")
        assert lock_utils.twin_dirs_for_path(overlay_clone, cfg) == ([], "index-unmapped"), overlays
        expected = "ok" if overlays is None or overlays == [] else "pointer-unresolved"
        assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([base], expected), overlays


def test_overlay_name_does_not_make_a_foreign_hit_acceptable(tmp_path):
    # A second pointer claims the base clone's path. The overlay shortcut must
    # not let the name hit of a non-overlay mirror pass the identity check.
    base_clone, overlay_clone, mirror, cfg = _overlay_setup(tmp_path, [_OVERLAY_OK])
    other = tmp_path / "onedrive" / "other-mirror"
    other.mkdir()
    (other / lock_utils.REPO_POINTER_NAME).write_text(
        _pointer("overlay-repo", tmp_path / "repos" / "elsewhere"), encoding="utf-8")
    index = lock_utils.build_twin_index([mirror, other], cfg)
    Path(cfg["index_path"]).write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(overlay_clone, cfg) == ([], "index-unresolved")


def test_overlay_check_dir_end_to_end(tmp_path):
    base, overlay, mirror, cfg = _overlay_setup(tmp_path, [_OVERLAY_OK])
    roots = tmp_path / "lock_roots.json"
    roots.write_text(json.dumps({
        "default_max_depth": 4, "shallow_depth": 2, "skip_dirs": [],
        "roots": [{"path": str(tmp_path / "repos")}, {"path": str(tmp_path / "onedrive")}],
        "twin_resolution": cfg,
    }), encoding="utf-8")

    def check_dir(target):
        res = subprocess.run(
            [sys.executable, "-B", str(CODE_DIR / "lock_scan.py"), "--check-dir", str(target),
             "--roots-file", str(roots), "--json"], capture_output=True, text=True, encoding="utf-8", check=False)
        return res.returncode, json.loads(res.stdout)

    rc, payload = check_dir(overlay)
    assert rc == 0 and payload["twin_status"] == "ok", (rc, payload)
    (mirror / "LOCK.user.txt").write_text("lock on the mirror\n", encoding="utf-8")
    rc, payload = check_dir(overlay)
    assert rc == 1 and any(lock["from_twin"] for lock in payload["locks"]), (rc, payload)
    (mirror / "LOCK.user.txt").unlink()

    sub = mirror / "dir"
    sub.mkdir()
    base_lock = base / "LOCK.base.txt"
    overlay_lock = overlay / "LOCK.overlay.txt"
    for owner_root, scope in ((base, "base"), (overlay, "overlay")):
        subprocess.run(
            [sys.executable, "-B", str(CODE_DIR / "lock_create.py"), str(owner_root),
             "--scope", scope, "--owner", "fixture", "--path", f"dir/{scope}.txt", "--no-contest"],
            capture_output=True, check=True,
        )
    for name in ("base.txt", "overlay.txt", "sibling.txt"):
        (sub / name).write_text("fixture\n", encoding="utf-8")
    rc, payload = check_dir(sub)
    assert rc == 1 and {Path(lock["path"]) for lock in payload["locks"]} == {base_lock, overlay_lock}
    for target, lock in ((sub / "base.txt", base_lock), (sub / "overlay.txt", overlay_lock)):
        rc, payload = check_dir(target)
        assert rc == 1 and {Path(hit["path"]) for hit in payload["locks"]} == {lock}, (rc, payload)
    rc, payload = check_dir(sub / "sibling.txt")
    assert rc == 0 and not payload["locks"], (rc, payload)


def _overlay_inventory(cfg):
    manifest = Path(cfg["slot_manifests"][0])
    return manifest, json.loads(manifest.read_text(encoding="utf-8"))


def test_overlay_accepts_direct_and_one_hop_verified_physical_clones(tmp_path):
    base, direct, mirror, cfg = _overlay_setup(tmp_path, [_OVERLAY_OK])
    borrower = _git_clone_fixture(direct.parent / "review", str(direct))
    second_direct = _git_clone_fixture(direct.parent / "other-checkout", "git@github.example:fixture/overlay-repo.git")
    manifest, data = _overlay_inventory(cfg)
    data["repos"].extend([
        {"name": borrower.name, "origin": str(direct), "path": str(borrower)},
        {"name": second_direct.name, "origin": _OVERLAY_OK["repo"], "path": str(second_direct)},
    ])
    manifest.write_text(json.dumps(data), encoding="utf-8")
    index = _write_slot_index(mirror, cfg)
    twins, status = lock_utils.twin_dirs_for_path(mirror, cfg)
    assert status == "ok" and set(twins) == {base, direct, borrower, second_direct}
    for path in (direct, borrower, second_direct):
        assert index["by_clone_path"][lock_utils._path_key(path)] == [str(mirror)]
        assert lock_utils.twin_dirs_for_path(path, cfg) == ([mirror], "ok")

    foreign = _git_clone_fixture(direct.parent / "foreign" / direct.name, "https://other.example/fixture/overlay-repo.git")
    # An older host index may still contain name hints. They cannot prove an overlay binding.
    index["by_repo_name"][foreign.name] = [str(mirror)]
    Path(cfg["index_path"]).write_text(json.dumps(index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(foreign, cfg) == ([], "index-unresolved")


def test_overlay_unproved_inventory_or_origin_never_returns_ok(tmp_path):
    base, direct, mirror, cfg = _overlay_setup(tmp_path, [_OVERLAY_OK])
    borrower = _git_clone_fixture(direct.parent / "review", str(direct))
    nested = _git_clone_fixture(direct.parent / "nested", str(borrower))
    manifest, data = _overlay_inventory(cfg)
    direct_row = data["repos"][0]
    alias = {"name": borrower.name, "origin": str(direct), "path": str(borrower)}
    cases = (
        {**data, "host": "OTHER-HOST"},
        {**data, "repos": [alias]},
        {**data, "repos": [direct_row, {**alias, "path": str(direct.parent / "missing")}]},
        {**data, "repos": [direct_row, {**alias, "path": str(nested)}]},
        {**data, "repos": [direct_row, alias, {"name": nested.name, "origin": str(borrower), "path": str(nested)}]},
        {**data, "repos": [direct_row, {**direct_row, "origin": "https://other.example/fixture/overlay-repo.git"}]},
        {**data, "repos": [direct_row, {**alias, "no_mirror": True}]},
    )
    for invalid in cases:
        manifest.write_text(json.dumps(invalid), encoding="utf-8")
        assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([base], "pointer-unresolved"), invalid
        _write_slot_index(mirror, cfg)
        for path in (direct, borrower, nested):
            assert lock_utils.twin_dirs_for_path(path, cfg)[1] != "ok"
    without_config = {key: value for key, value in cfg.items() if key != "slot_manifests"}
    # Without `slot_manifests` overlays behave as on main (name based): resolved, not failed closed.
    assert lock_utils.twin_dirs_for_path(mirror, without_config) == ([base], "ok")


_SLOT_REMOTE = "https://github.example/org/public.git"


def _git_clone_fixture(path, origin):
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "--local", "--add", "remote.origin.url", origin], check=True)
    return path


def _slot_status_fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(lock_utils.platform, "system", lambda: "Windows")
    monkeypatch.setattr(lock_utils.platform, "node", lambda: "HOST-LAPTOP")
    monkeypatch.setenv("COMPUTERNAME", "HOST-LAPTOP")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    host_root = tmp_path / "laptop" / "clones"
    clone = _git_clone_fixture(host_root / "local-public", "git@github.example:org/public.git")
    default = host_root / "public"
    default.mkdir()
    mirror = tmp_path / "onedrive" / "shared"
    mirror.mkdir(parents=True)
    (mirror / "LOCK.user.txt").write_text("Fixture mirror lock\n", encoding="utf-8")
    pointer = {
        "schema": "ellmos-repo-pointer-v1", "repo_id": "org/public", "remote": _SLOT_REMOTE,
        "local_locator": {"slot_manifest": ".SYNC/{slot}/repos.json", "repo_name": "public",
                          "windows_default": str(default)},
    }
    pointer_file = mirror / lock_utils.REPO_POINTER_NAME
    pointer_file.write_text(json.dumps(pointer), encoding="utf-8")
    laptop_file = mirror.parent / ".SYNC" / "laptop" / "repos.json"
    workstation_file = mirror.parent / ".SYNC" / "workstation" / "repos.json"
    workstation_root = tmp_path / "workstation" / "clones"
    workstation_clone = _git_clone_fixture(workstation_root / "public", _SLOT_REMOTE)
    provenance = _git_clone_fixture(workstation_root / "local-public", "https://github.example/org/provenance.git")
    for file, hostname, repos in (
        (laptop_file, "HOST-LAPTOP", [{"name": "local-public", "path": str(clone), "origin": _SLOT_REMOTE}]),
        (workstation_file, "HOST-WORKSTATION", [
            {"name": "local-public", "path": str(provenance), "origin": "https://github.example/org/provenance.git"},
            {"name": "public", "path": str(workstation_clone), "origin": _SLOT_REMOTE},
        ]),
    ):
        file.parent.mkdir(parents=True)
        file.write_text(json.dumps({"schema": "repos-manifest-v1", "host": hostname,
                                    "slot": file.parent.name, "repos": repos}), encoding="utf-8")
    cfg = {"clone_roots": [str(host_root), str(workstation_root)], "index_path": str(tmp_path / "index.json"),
           "slot_manifests": [str(laptop_file), str(workstation_file)]}
    return clone, default, workstation_clone, provenance, mirror, pointer_file, laptop_file, cfg


def _write_slot_index(mirror, cfg):
    index = lock_utils.build_twin_index([mirror], cfg)
    Path(cfg["index_path"]).write_text(json.dumps(index), encoding="utf-8")
    return index


def test_active_windows_slot_binds_alias_and_workstation_exact_name_both_directions(tmp_path, monkeypatch):
    clone, default, workstation, provenance, mirror, _, _, cfg = _slot_status_fixture(tmp_path, monkeypatch)
    for host, actual, foreign in (("HOST-LAPTOP", clone, workstation), ("HOST-WORKSTATION", workstation, clone)):
        monkeypatch.setattr(lock_utils.platform, "node", lambda host=host: host)
        monkeypatch.setenv("COMPUTERNAME", host)
        index = _write_slot_index(mirror, cfg)
        assert index["by_clone_path"] == {lock_utils._path_key(actual): [str(mirror)]}
        assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([actual], "ok")
        twins, status = lock_utils.twin_dirs_for_path(actual, cfg)
        assert (twins, status) == ([mirror], "ok")
        assert lock_utils.active_locks(twins[0])
        for other in (foreign, default, provenance):
            assert lock_utils.twin_dirs_for_path(other, cfg)[1] != "ok"


def test_slot_inventory_does_not_fall_back_for_ambiguous_or_unverified_data(tmp_path, monkeypatch):
    clone, default, _, _, mirror, pointer_file, manifest, cfg = _slot_status_fixture(tmp_path, monkeypatch)
    good = json.loads(manifest.read_text(encoding="utf-8"))
    entries = good["repos"]
    cases = (
        {**good, "host": "HOST-OTHER"},
        {**good, "slot": "workstation"},
        {**good, "schema": "invented"},
        {**good, "repos": entries + [entries[0]]},
        {**good, "repos": entries + [{"name": "public", "path": str(default), "origin": "https://github.example/other/public.git"}]},
        {**good, "repos": [{**entries[0], "origin": "https://elsewhere.example/org/public.git"}]},
        {**good, "repos": [{**entries[0], "path": str(default)}]},
        {**good, "repos": [{**entries[0], "path": str(clone.parent / ".." / "clones" / clone.name)}]},
    )
    for value in cases:
        manifest.write_text(json.dumps(value), encoding="utf-8")
        assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([], "pointer-unresolved"), value
        index = _write_slot_index(mirror, cfg)
        assert not index["by_clone_path"] and not index["by_repo_name"]
        assert lock_utils.twin_dirs_for_path(clone, cfg)[1] != "ok"
    manifest.write_text(json.dumps(good), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([clone], "ok")
    another = manifest.parent.parent / "duplicate" / "repos.json"
    another.parent.mkdir()
    duplicate = {**good, "slot": "duplicate"}
    another.write_text(json.dumps(duplicate), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(mirror, {**cfg, "slot_manifests": [*cfg["slot_manifests"], str(another)]})[1] == "pointer-unresolved"
    unreadable = manifest.parent.parent / "unreadable" / "repos.json"
    unreadable.parent.mkdir()
    assert lock_utils.twin_dirs_for_path(mirror, {**cfg, "slot_manifests": [str(manifest), str(unreadable)]})[1] == "pointer-unresolved"
    monkeypatch.setenv("COMPUTERNAME", "HOST-WORKSTATION")
    assert lock_utils.twin_dirs_for_path(mirror, cfg)[1] == "pointer-unresolved"
    monkeypatch.setenv("COMPUTERNAME", "HOST-LAPTOP")
    assert lock_utils.twin_dirs_for_path(mirror, {**cfg, "clone_roots": []})[1] == "pointer-unresolved"
    pointer = json.loads(pointer_file.read_text(encoding="utf-8"))
    pointer["local_locator"]["slot_manifest"] = ".SYNC/workstation/repos.json"
    pointer_file.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(mirror, cfg)[1] == "pointer-unresolved"
    assert lock_utils.twin_dirs_for_path(mirror, {key: value for key, value in cfg.items() if key != "slot_manifests"}) == ([default], "ok")
    del pointer["local_locator"]["slot_manifest"]
    pointer_file.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([default], "ok")


def test_slot_reverse_rechecks_actual_origin_after_index_was_built(tmp_path, monkeypatch):
    clone, _, _, _, mirror, _, _, cfg = _slot_status_fixture(tmp_path, monkeypatch)
    _write_slot_index(mirror, cfg)
    subprocess.run(["git", "-C", str(clone), "config", "--local", "--add", "remote.origin.url", _SLOT_REMOTE], check=True)
    assert lock_utils.twin_dirs_for_path(mirror, cfg)[1] == "pointer-unresolved"
    assert lock_utils.twin_dirs_for_path(clone, cfg)[1] == "index-unresolved"
    subprocess.run(["git", "-C", str(clone), "config", "--local", "--replace-all", "remote.origin.url",
                    "https://github.example/another/org/public.git"], check=True)
    assert lock_utils.twin_dirs_for_path(mirror, cfg)[1] == "pointer-unresolved"
    assert lock_utils.twin_dirs_for_path(clone, cfg)[1] == "index-unresolved"


def test_slot_rejects_origin_that_no_longer_names_the_expected_repository(tmp_path, monkeypatch):
    clone, _, _, _, mirror, _, _, cfg = _slot_status_fixture(tmp_path, monkeypatch)
    _write_slot_index(mirror, cfg)
    subprocess.run(["git", "-C", str(clone), "config", "--local", "--add",
                    "url.https://github.example/other/.insteadOf", "git@github.example:org/"], check=True)
    assert lock_utils.twin_dirs_for_path(mirror, cfg)[1] == "pointer-unresolved"
    assert lock_utils.twin_dirs_for_path(clone, cfg)[1] == "index-unresolved"

def test_slot_repo_filter_preserves_unselected_defaults_in_both_directions(tmp_path, monkeypatch):
    clone, default, _, _, mirror, pointer_file, _, cfg = _slot_status_fixture(tmp_path, monkeypatch)
    cfg["slot_manifest_repo_ids"] = ["org/public"]
    selected_index = _write_slot_index(mirror, cfg)
    assert selected_index["by_clone_path"] == {lock_utils._path_key(clone): [str(mirror)]}
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([clone], "ok")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([mirror], "ok")

    pointer = json.loads(pointer_file.read_text(encoding="utf-8"))
    pointer["repo_id"] = "org/unselected"
    pointer_file.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([], "pointer-unresolved")
    assert not _write_slot_index(mirror, cfg)["by_clone_path"]

    pointer["remote"] = "https://github.example/org/unselected.git"
    pointer_file.write_text(json.dumps(pointer), encoding="utf-8")
    # The unselected pointer must not read the opted-in project's inventory.
    cfg["slot_manifests"] = [str(tmp_path / "missing" / "repos.json")]
    unselected_index = _write_slot_index(mirror, cfg)
    assert unselected_index["by_clone_path"] == {lock_utils._path_key(default): [str(mirror)]}
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([default], "ok")
    assert lock_utils.twin_dirs_for_path(default, cfg) == ([mirror], "ok")


def test_invalid_slot_repo_filter_denies_resolution_without_default_fallback(tmp_path, monkeypatch):
    clone, default, _, _, mirror, _, _, cfg = _slot_status_fixture(tmp_path, monkeypatch)
    for invalid in (None, {}, "org/public", [], [False], ["org/../public"], ["org/public "],
                    ["org/public", "org/public"]):
        broken = {**cfg, "slot_manifest_repo_ids": invalid}
        assert lock_utils.twin_dirs_for_path(mirror, broken) == ([], "pointer-unresolved"), invalid
        index = _write_slot_index(mirror, broken)
        assert not index["by_clone_path"] and not index["by_repo_name"]
        for path in (clone, default):
            assert lock_utils.twin_dirs_for_path(path, broken)[1] != "ok"


def test_stale_no_mirror_cannot_hide_new_slot_alias_before_index_rebuild(tmp_path, monkeypatch):
    clone, _, _, _, mirror, _, manifest, cfg = _slot_status_fixture(tmp_path, monkeypatch)
    outside = _git_clone_fixture(clone.parent / "standalone", "https://github.example/org/standalone.git")
    cfg["slot_manifest_repo_ids"] = ["org/public"]
    cfg["no_mirror"] = [str(outside)]  # Current independent standalone configuration.
    old_index = lock_utils.build_twin_index([], {**cfg, "no_mirror": [str(clone), str(outside)]})
    Path(cfg["index_path"]).write_text(json.dumps(old_index), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([clone], "ok")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([], "index-unresolved")
    assert lock_utils.twin_dirs_for_path(outside, cfg) == ([], "ok")

    without_inventory = {**cfg, "slot_manifests": [str(manifest.with_name("missing.json"))]}
    assert lock_utils.twin_dirs_for_path(clone, without_inventory) == ([], "index-unresolved")
    assert lock_utils.twin_dirs_for_path(outside, without_inventory) == ([], "ok")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    wrong_path = {**data, "repos": [{**data["repos"][0], "path": str(outside)}]}
    manifest.write_text(json.dumps(wrong_path), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(outside, cfg) == ([], "index-unresolved")
    manifest.write_text(json.dumps(data), encoding="utf-8")

    _write_slot_index(mirror, {**cfg, "no_mirror": [str(clone), str(outside)]})
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([clone], "ok")
    assert lock_utils.twin_dirs_for_path(clone, cfg) == ([mirror], "ok")
    assert lock_utils.active_locks(mirror)
    assert lock_utils.twin_dirs_for_path(outside, cfg) == ([], "ok")


def test_old_native_no_mirror_index_needs_current_overlay_absence_evidence(tmp_path):
    _, direct, mirror, cfg = _overlay_setup(tmp_path, None)
    alias = _git_clone_fixture(direct.parent / "direct-review", _OVERLAY_OK["repo"])
    local = _git_clone_fixture(direct.parent / "local-review", str(direct))
    standalone = _git_clone_fixture(direct.parent / "standalone", "https://github.example/fixture/standalone.git")
    manifest, data = _overlay_inventory(cfg)
    data["repos"].extend([
        {"name": alias.name, "origin": _OVERLAY_OK["repo"], "path": str(alias)},
        {"name": local.name, "origin": str(direct), "path": str(local)},
        {"name": standalone.name, "origin": "https://github.example/fixture/standalone.git", "path": str(standalone)},
    ])
    for row in data["repos"]:
        row["no_mirror"] = True
    manifest.write_text(json.dumps(data), encoding="utf-8")
    cfg["no_mirror_manifests"] = [str(manifest)]
    index = _write_slot_index(mirror, cfg)
    assert all(lock_utils._path_key(path) in index["no_mirror"] for path in (direct, alias, local))
    for path in (direct, alias, standalone):
        assert lock_utils.twin_dirs_for_path(path, cfg) == ([], "ok")

    overlay_pointer = mirror / lock_utils.REPO_POINTER_NAME
    pointer = json.loads(overlay_pointer.read_text(encoding="utf-8"))
    pointer["overlays"] = [_OVERLAY_OK]
    overlay_pointer.write_text(json.dumps(pointer), encoding="utf-8")
    for row in data["repos"][:3]:
        del row["no_mirror"]
    manifest.write_text(json.dumps(data), encoding="utf-8")
    for selector in (cfg["slot_manifest_repo_ids"], [_OVERLAY_OK["repo_id"]]):
        selected = {**cfg, "slot_manifest_repo_ids": selector}
        for path in (direct, alias, local):
            assert lock_utils.twin_dirs_for_path(path, selected) == ([], "index-unresolved")
    assert lock_utils.twin_dirs_for_path(standalone, cfg) == ([], "ok")

    standalone_row = data["repos"][-1]
    standalone_row["mirror"] = True
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(standalone, cfg) == ([], "index-unresolved")
    del standalone_row["mirror"]
    standby_origin = standalone_row["origin"]
    standalone_row["origin"] = "https://github.example/other/standalone.git"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(standalone, cfg) == ([], "index-unresolved")
    standalone_row["origin"] = standby_origin
    manifest.write_text(json.dumps(data), encoding="utf-8")

    legacy = {key: value for key, value in cfg.items() if key != "slot_manifests"}
    assert lock_utils.twin_dirs_for_path(direct, legacy) == ([], "ok")
    fresh = _write_slot_index(mirror, cfg)
    for path in (direct, alias, local):
        assert fresh["by_clone_path"][lock_utils._path_key(path)] == [str(mirror)]
        assert lock_utils.twin_dirs_for_path(path, cfg) == ([mirror], "ok")


def _check_overlay_declaration_conflicts_with_no_mirror(tmp_path, explicit):
    base, direct, mirror, cfg = _overlay_setup(tmp_path, None)
    manifest, data = _overlay_inventory(cfg)
    if explicit:
        cfg["no_mirror"] = [str(direct)]
    else:
        data["repos"][0]["no_mirror"] = True
        cfg["no_mirror_manifests"] = [str(manifest)]
    manifest.write_text(json.dumps(data), encoding="utf-8")
    old_index = _write_slot_index(mirror, cfg)
    assert lock_utils._path_key(base) in old_index["by_clone_path"]
    assert lock_utils._path_key(direct) not in old_index["by_clone_path"]
    assert lock_utils.twin_dirs_for_path(direct, cfg) == ([], "ok")

    overlay_pointer = mirror / lock_utils.REPO_POINTER_NAME
    pointer = json.loads(overlay_pointer.read_text(encoding="utf-8"))
    pointer["overlays"] = [_OVERLAY_OK]
    overlay_pointer.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(direct, cfg) == ([], "index-unresolved")
    legacy = {key: value for key, value in cfg.items() if key != "slot_manifests"}
    assert lock_utils.twin_dirs_for_path(direct, legacy) == ([], "ok")

    # The same basename on a different remote host does not contradict a standalone claim.
    pointer["overlays"] = [{**_OVERLAY_OK, "repo": "https://elsewhere.example/fixture/overlay-repo.git"}]
    overlay_pointer.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(direct, cfg) == ([], "ok")
    pointer["overlays"][0].pop("repo")
    overlay_pointer.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(direct, cfg) == ([], "index-unresolved")
    overlay_pointer.unlink()
    assert lock_utils.twin_dirs_for_path(direct, cfg) == ([], "index-unresolved")

    pointer["overlays"] = [_OVERLAY_OK]
    overlay_pointer.write_text(json.dumps(pointer), encoding="utf-8")
    if explicit:
        del cfg["no_mirror"]
    else:
        del data["repos"][0]["no_mirror"]
    manifest.write_text(json.dumps(data), encoding="utf-8")
    _write_slot_index(mirror, cfg)
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([base, direct], "ok")
    assert lock_utils.twin_dirs_for_path(direct, cfg) == ([mirror], "ok")


def test_active_overlay_overrides_conflicting_current_slot_no_mirror(tmp_path):
    _check_overlay_declaration_conflicts_with_no_mirror(tmp_path, explicit=False)


def test_active_overlay_overrides_conflicting_current_config_no_mirror(tmp_path):
    _check_overlay_declaration_conflicts_with_no_mirror(tmp_path, explicit=True)


def test_overlay_conflict_recheck_uses_verified_one_hop_identity(tmp_path):
    _, donor, mirror, cfg = _overlay_setup(tmp_path, [_OVERLAY_OK])
    borrower = _git_clone_fixture(donor.parent / "review", str(donor))
    manifest, data = _overlay_inventory(cfg)
    data["repos"].append({"name": borrower.name, "origin": str(donor), "path": str(borrower),
                          "no_mirror": True})
    manifest.write_text(json.dumps(data), encoding="utf-8")
    mirrors = {str(mirror)}
    assert not lock_utils._PointerCloneResolver(cfg).no_overlay_conflict(borrower, mirrors)
    pointer_file = mirror / lock_utils.REPO_POINTER_NAME
    pointer = json.loads(pointer_file.read_text(encoding="utf-8"))
    pointer["overlays"] = [{**_OVERLAY_OK, "repo": "https://elsewhere.example/fixture/overlay-repo.git"}]
    pointer_file.write_text(json.dumps(pointer), encoding="utf-8")
    assert lock_utils._PointerCloneResolver(cfg).no_overlay_conflict(borrower, mirrors)
    del data["repos"][0]  # Removing the direct donor evidence prevents clearing this identity.
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert not lock_utils._PointerCloneResolver(cfg).no_overlay_conflict(borrower, mirrors)


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        try:
            fn()
            print(f"  OK   {name}")
        except AssertionError as exc:
            fails += 1
            print(f"  FAIL {name}: {exc}")
    print(f"\n{'ALLE GRUEN' if not fails else str(fails) + ' FEHLGESCHLAGEN'}")
    sys.exit(1 if fails else 0)


# ------------------------------------------------ Rueckwaertskompatibilitaet ohne Slotaufloesung
# Ein bestehender Overlay-Spiegel (nur `repo_id` + `rule`, kein `repo`/`branch`) und eine Konfiguration
# OHNE `slot_manifests` muessen sich exakt wie auf main verhalten: namensbasiert, "ok", keine Pflicht
# auf ein lesbares Inventar. Negativkontrolle: auf d5ca5e1 (strikt ohne Schalter) sind diese Tests rot.

_LEGACY_OVERLAY_OK = {"repo_id": "ellmos-ai/overlay-repo", "rule": "source-minus-base"}


def _legacy_overlay_setup(tmp_path, overlays):
    repos_root = tmp_path / "repos"
    mirror = tmp_path / "onedrive" / "base-mirror"
    base_clone = repos_root / "base-repo"
    overlay_clone = repos_root / "overlay-repo"
    for d in (base_clone, overlay_clone, mirror):
        d.mkdir(parents=True)
    pointer = json.loads(_pointer("base-repo", base_clone))
    if overlays is not None:
        pointer["overlays"] = overlays
    (mirror / lock_utils.REPO_POINTER_NAME).write_text(json.dumps(pointer), encoding="utf-8")
    index_path = tmp_path / "TWIN-INDEX.json"
    cfg = {"clone_roots": [str(repos_root)], "index_path": str(index_path)}
    assert "slot_manifests" not in cfg
    index_path.write_text(json.dumps(lock_utils.build_twin_index([mirror], cfg)), encoding="utf-8")
    return base_clone, overlay_clone, mirror, cfg


def test_legacy_overlay_mirror_without_slot_resolution_stays_ok(tmp_path):
    base_clone, overlay_clone, mirror, cfg = _legacy_overlay_setup(tmp_path, [_LEGACY_OVERLAY_OK])
    (mirror / "LOCK.user.txt").write_text("lock on the mirror\n", encoding="utf-8")
    (overlay_clone / "sub").mkdir()
    # Direction A: the mirror is the twin of the base clone only (as on main).
    assert lock_utils.twin_dirs_for_path(mirror, cfg) == ([base_clone], "ok")
    for target in (overlay_clone, overlay_clone / "sub"):
        dirs, status = lock_utils.twin_dirs_for_path(target, cfg)
        assert status == "ok", status
        assert mirror.resolve() in [Path(d).resolve() for d in dirs], dirs
        assert any(lock_utils.active_locks(Path(d)) for d in dirs), "mirror lock invisible"
    dirs, status = lock_utils.twin_dirs_for_path(base_clone, cfg)
    assert status == "ok" and [Path(d).resolve() for d in dirs] == [mirror.resolve()]


def test_legacy_overlay_without_or_with_broken_overlays_stays_unmapped(tmp_path):
    broken = (None, [], "overlay-repo", [None, 7, {"rule": "source-minus-base"}], [{"repo_id": 5}],
              [{"repo_id": "ellmos-ai/another-repo"}], [{"repo_id": "ellmos-ai/"}])
    for i, overlays in enumerate(broken):
        sub = tmp_path / f"legacy{i}"
        sub.mkdir()
        _, overlay_clone, mirror, cfg = _legacy_overlay_setup(sub, overlays)
        (mirror / "LOCK.user.txt").write_text("lock on the mirror\n", encoding="utf-8")
        assert lock_utils.twin_dirs_for_path(overlay_clone, cfg) == ([], "index-unmapped"), overlays


def test_legacy_overlay_name_does_not_make_a_foreign_hit_acceptable(tmp_path):
    _, overlay_clone, mirror, cfg = _legacy_overlay_setup(tmp_path, [_LEGACY_OVERLAY_OK])
    other = tmp_path / "onedrive" / "other-mirror"
    other.mkdir()
    (other / lock_utils.REPO_POINTER_NAME).write_text(
        _pointer("overlay-repo", tmp_path / "repos" / "elsewhere"), encoding="utf-8")
    Path(cfg["index_path"]).write_text(json.dumps(lock_utils.build_twin_index([mirror, other], cfg)), encoding="utf-8")
    assert lock_utils.twin_dirs_for_path(overlay_clone, cfg) == ([], "index-unresolved")


def test_sha_pinned_source_clones_of_a_repo_scoped_clone_root_inherit_its_mirror(tmp_path, monkeypatch):
    """BACH keeps immutable source clones at <root>/<owner>/<name>/<sha>/ and lists
    <root>/<owner>/<name> as a clone root. Each SHA clone is a real Git root whose
    name is not in the index; the mirror of <owner>/<name> must still cover it
    (its locks apply), while a foreign repo_id or owner stays fail-closed."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    main_clone = tmp_path / "services" / "demo-repo"
    main_clone.mkdir(parents=True)
    mirror = tmp_path / "onedrive" / "demo-repo"
    mirror.mkdir(parents=True)
    (mirror / lock_utils.REPO_POINTER_NAME).write_text(
        _pointer("demo-repo", main_clone, macos_clone=main_clone), encoding="utf-8")
    (mirror / "LOCK.user.txt").write_text("lock on the mirror\n", encoding="utf-8")
    set_root = tmp_path / "sources" / "ellmos-ai" / "demo-repo"
    source = set_root / ("ab" * 20)
    (source / "system").mkdir(parents=True)
    subprocess.run(["git", "-C", str(source), "init", "-q"], check=True, capture_output=True)
    index_path = tmp_path / "TWIN-INDEX.json"
    index_path.write_text(json.dumps(lock_utils.build_twin_index([main_clone, mirror])), encoding="utf-8")
    cfg = {"clone_roots": [str(tmp_path / "services"), str(set_root)], "index_path": str(index_path)}

    assert lock_utils.twin_dirs_for_path(source, cfg) == ([mirror], "ok")
    dirs, status = lock_utils.twin_dirs_for_path(source / "system", cfg)
    assert status == "ok" and dirs == [mirror, mirror / "system"]
    assert lock_utils.active_locks(dirs[0]), "mirror lock invisible from the source clone"
    # The main clone keeps its declared-path identity.
    assert lock_utils.twin_dirs_for_path(main_clone, cfg) == ([mirror], "ok")

    # A directory without its own Git boundary gets no clone-set inheritance.
    loose = set_root / "not-a-clone"
    loose.mkdir()
    assert lock_utils.twin_dirs_for_path(loose, cfg)[1] != "ok"

    # Same name, different owner: the pointer's repo_id does not match the root.
    foreign_root = tmp_path / "sources" / "other-org" / "demo-repo"
    foreign = foreign_root / ("cd" * 20)
    foreign.mkdir(parents=True)
    subprocess.run(["git", "-C", str(foreign), "init", "-q"], check=True, capture_output=True)
    cfg_foreign = {**cfg, "clone_roots": [*cfg["clone_roots"], str(foreign_root)]}
    assert lock_utils.twin_dirs_for_path(foreign, cfg_foreign) == ([], "index-unresolved")


@pytest.mark.parametrize("pointer_text", ["{broken", None])
def test_source_clones_stay_fail_closed_when_the_mirror_pointer_is_unreadable(tmp_path, monkeypatch, pointer_text):
    """Review of #84: with an unreadable (or non-string repo_id) pointer the main
    clone reports "pointer-unreadable", but a SHA clone below the <owner>/<name>
    clone root fell through to "index-unmapped", which the scan treats as free."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    main_clone = tmp_path / "services" / "demo-repo"
    main_clone.mkdir(parents=True)
    mirror = tmp_path / "onedrive" / "demo-repo"
    mirror.mkdir(parents=True)
    if pointer_text is None:
        broken = json.loads(_pointer("demo-repo", main_clone, macos_clone=main_clone))
        broken["repo_id"] = 5
        pointer_text = json.dumps(broken)
    (mirror / lock_utils.REPO_POINTER_NAME).write_text(pointer_text, encoding="utf-8")
    (mirror / "LOCK.user.txt").write_text("lock on the mirror\n", encoding="utf-8")
    set_root = tmp_path / "sources" / "ellmos-ai" / "demo-repo"
    source = set_root / ("ab" * 20)
    source.mkdir(parents=True)
    subprocess.run(["git", "-C", str(source), "init", "-q"], check=True, capture_output=True)
    index_path = tmp_path / "TWIN-INDEX.json"
    index_path.write_text(json.dumps(lock_utils.build_twin_index([main_clone, mirror])), encoding="utf-8")
    cfg = {"clone_roots": [str(tmp_path / "services"), str(set_root)], "index_path": str(index_path)}

    assert lock_utils.twin_dirs_for_path(main_clone, cfg) == ([], "pointer-unreadable")
    assert lock_utils.twin_dirs_for_path(source, cfg) == ([], "pointer-unreadable")
