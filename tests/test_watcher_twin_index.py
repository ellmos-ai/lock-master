"""The watcher keeps the twin index current after every complete full scan."""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if "LOCK_MASTER_WATCHER_DATA" not in os.environ:
    _TMP = tempfile.mkdtemp(prefix="lockmaster-watcher-twin-")
    os.environ["LOCK_MASTER_WATCHER_DATA"] = _TMP
sys.path.insert(0, str(ROOT / "pure-locking" / "watcher"))
sys.path.insert(0, str(ROOT / "pure-locking"))

import lock_watcher  # noqa: E402
import storage  # noqa: E402


def _db(tmp_path):
    return storage.LockDB(tmp_path / "w.db")


def _scan(db, cfg, walked, roots):
    def fake(config_data, report=None, **_):
        report["roots"] = roots
        if walked is not None:
            report["walked_dirs"] = walked
        return []

    with patch("lock_watcher.scanner.full_scan", side_effect=fake), \
            patch("cache_writer.generate_cache"), \
            patch("lock_scan.write_twin_index") as twin:
        stats = lock_watcher._run_full_scan(db, cfg, True)
    return stats, twin


def test_a_complete_scan_writes_the_index_from_exactly_the_walked_directories(tmp_path):
    db = _db(tmp_path)
    cfg = {"roots": []}
    walked = [Path("a"), Path("b")]
    stats, twin = _scan(db, cfg, walked, [{"path": "r", "dirs": 2, "seconds": 0.1, "timed_out": False}])
    twin.assert_called_once_with(cfg, directories=walked, require_complete=True)
    assert "walked_dirs" not in stats and "walked_dirs" not in json.dumps(stats, default=str)
    db.close()


def test_a_scan_with_a_root_cut_off_by_its_budget_never_writes_a_partial_index(tmp_path):
    db = _db(tmp_path)
    roots = [{"path": "r1", "timed_out": False}, {"path": "r2", "timed_out": True}]
    _stats, twin = _scan(db, {"roots": []}, [Path("a")], roots)
    twin.assert_not_called()
    db.close()


def test_no_walked_directories_no_index_write(tmp_path):
    db = _db(tmp_path)
    _stats, twin = _scan(db, {"roots": []}, None, [])
    twin.assert_not_called()
    db.close()


def test_without_update_cache_the_index_is_left_alone(tmp_path):
    db = _db(tmp_path)

    def fake(config_data, report=None, **_):
        report["roots"] = []
        report["walked_dirs"] = [Path("a")]
        return []

    with patch("lock_watcher.scanner.full_scan", side_effect=fake), patch("lock_scan.write_twin_index") as twin:
        lock_watcher._run_full_scan(db, {"roots": []}, False)
    twin.assert_not_called()
    db.close()


def test_a_failing_index_write_is_logged_and_does_not_break_the_scan(tmp_path, capsys):
    db = _db(tmp_path)

    def fake(config_data, report=None, **_):
        report["roots"] = []
        report["walked_dirs"] = [Path("a")]
        return []

    with patch("lock_watcher.scanner.full_scan", side_effect=fake), patch("cache_writer.generate_cache"), \
            patch("lock_scan.write_twin_index", side_effect=ValueError("no host")):
        stats = lock_watcher._run_full_scan(db, {"roots": []}, True)
    assert stats["total"] == 0
    assert "Twin-Index-Update fehlgeschlagen: no host" in capsys.readouterr().err
    db.close()


def test_a_pointer_that_appears_between_two_real_scans_is_mapped_by_the_second(tmp_path):
    ws = tmp_path / "ws"
    (ws / "one").mkdir(parents=True)
    pointer = '{"schema": "ellmos-repo-pointer-v1", "repo_id": "o/%s"}'
    (ws / "one" / "REPO.pointer.json").write_text(pointer % "one", encoding="utf-8")
    idx = tmp_path / "TWIN-INDEX.json"
    cfg = {
        "default_max_depth": 3, "shallow_depth": 2, "skip_dirs": [],
        "roots": [{"path": str(ws)}],
        "twin_resolution": {"clone_roots": [str(tmp_path / "clones")], "index_path": str(idx)},
    }
    db = _db(tmp_path)
    with patch("cache_writer.generate_cache"):
        lock_watcher._run_full_scan(db, cfg, True)
        first = json.loads(idx.read_text(encoding="utf-8"))["by_repo_name"]
        (ws / "two").mkdir()
        (ws / "two" / "REPO.pointer.json").write_text(pointer % "two", encoding="utf-8")
        lock_watcher._run_full_scan(db, cfg, True)
    second = json.loads(idx.read_text(encoding="utf-8"))["by_repo_name"]
    assert "one" in first and "two" not in first, "negative control: the new pointer is not there before"
    assert {"one", "two"} <= set(second)
    db.close()


def test_a_root_that_goes_offline_between_two_real_scans_keeps_the_index(tmp_path, capsys):
    ws = tmp_path / "ws"
    (ws / "one").mkdir(parents=True)
    (ws / "one" / "REPO.pointer.json").write_text('{"schema": "ellmos-repo-pointer-v1", "repo_id": "o/one"}', encoding="utf-8")
    idx = tmp_path / "TWIN-INDEX.json"
    cfg = {
        "default_max_depth": 3, "shallow_depth": 2, "skip_dirs": [],
        "roots": [{"path": str(ws)}],
        "twin_resolution": {"clone_roots": [str(tmp_path / "clones")], "index_path": str(idx)},
    }
    db = _db(tmp_path)
    with patch("cache_writer.generate_cache"):
        lock_watcher._run_full_scan(db, cfg, True)
        good = idx.read_bytes()
        ws.rename(tmp_path / "ws-offline")
        lock_watcher._run_full_scan(db, cfg, True)
    assert idx.read_bytes() == good and "one" in json.loads(good.decode("utf-8"))["by_repo_name"]
    assert "Twin-Index-Update fehlgeschlagen" in capsys.readouterr().err
    db.close()


def test_the_walked_directories_keep_the_walk_order_of_the_manual_index_writer(tmp_path):
    """A set would hand the twins over in hash order: different per process, and different from
    `lock_scan.py --write-cache`. write_twin_index compares lists, so the index of a repository with several
    twins would be rewritten on every watcher restart although nothing changed."""
    import lock_scan
    import scanner

    ws = tmp_path / "ws"
    for name in "abcdefghijklmnop":
        (ws / name).mkdir(parents=True)
    cfg = {"default_max_depth": 3, "shallow_depth": 2, "skip_dirs": [], "roots": [{"path": str(ws)}, {"path": str(ws)}]}
    report: dict = {}
    scanner.full_scan(cfg, root_budget_s=0, report=report)
    expected = list(dict.fromkeys(lock_scan.iter_lock_dirs(cfg)))
    assert len(expected) == 17, "negative control: the second, identical root adds no duplicates"
    assert report["walked_dirs"] == expected
