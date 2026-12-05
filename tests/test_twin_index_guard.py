"""write_twin_index: atomic replacement, and no silent loss of twins when a walk is incomplete."""
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pure-locking"))

import lock_scan  # noqa: E402

POINTER = '{"schema": "ellmos-repo-pointer-v1", "repo_id": "o/%s"}'


def _world(tmp_path, names=("one", "two")):
    ws = tmp_path / "ws"
    for name in names:
        (ws / name).mkdir(parents=True)
        (ws / name / "REPO.pointer.json").write_text(POINTER % name, encoding="utf-8")
    idx = tmp_path / "TWIN-INDEX.json"
    cfg = {
        "default_max_depth": 3, "shallow_depth": 2, "skip_dirs": [],
        "roots": [{"path": str(ws)}],
        "twin_resolution": {"clone_roots": [str(tmp_path / "clones")], "index_path": str(idx)},
    }
    return ws, idx, cfg


def _names(idx):
    return set(json.loads(idx.read_text(encoding="utf-8"))["by_repo_name"])


def test_the_index_is_replaced_atomically_a_failed_replace_keeps_the_good_file(tmp_path):
    ws, idx, cfg = _world(tmp_path)
    lock_scan.write_twin_index(cfg)
    good = idx.read_bytes()
    (ws / "three").mkdir()
    (ws / "three" / "REPO.pointer.json").write_text(POINTER % "three", encoding="utf-8")
    with patch("lock_scan.os.replace", side_effect=OSError("disk full")), pytest.raises(OSError):
        lock_scan.write_twin_index(cfg)
    assert idx.read_bytes() == good, "a crash must not leave half a JSON document"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == [], "no temp file is left behind"
    lock_scan.write_twin_index(cfg)
    assert _names(idx) == {"one", "two", "three"}


def test_an_offline_root_keeps_the_index_when_completeness_is_required(tmp_path):
    ws, idx, cfg = _world(tmp_path)
    lock_scan.write_twin_index(cfg)
    before = idx.read_bytes()
    moved = tmp_path / "ws-offline"
    ws.rename(moved)  # the root is gone right now (drive unmounted, cloud folder offline)
    with pytest.raises(lock_scan.TwinIndexIncomplete) as err:
        lock_scan.write_twin_index(cfg, require_complete=True)
    assert "one" in str(err.value) or "two" in str(err.value)
    assert idx.read_bytes() == before
    # the manual rebuild is the deliberate way: it writes whatever the walk found
    lock_scan.write_twin_index(cfg)
    assert _names(idx) == set()
    moved.rename(ws)
    lock_scan.write_twin_index(cfg, require_complete=True)
    assert _names(idx) == {"one", "two"}


def test_a_twin_directory_the_walk_did_not_reach_keeps_the_index(tmp_path):
    ws, idx, cfg = _world(tmp_path)
    lock_scan.write_twin_index(cfg)
    before = idx.read_bytes()
    walked = [d for d in lock_scan.iter_lock_dirs(cfg) if d.name != "two"]  # a listing error cut this one off
    assert any(d.name == "one" for d in walked)
    with pytest.raises(lock_scan.TwinIndexIncomplete):
        lock_scan.write_twin_index(cfg, directories=walked, require_complete=True)
    assert idx.read_bytes() == before
    # without the requirement (manual full rebuild) the same walk is written as it is
    lock_scan.write_twin_index(cfg, directories=walked)
    assert _names(idx) == {"one"}


def test_a_twin_that_really_vanished_from_an_available_root_is_dropped(tmp_path):
    ws, idx, cfg = _world(tmp_path)
    lock_scan.write_twin_index(cfg)
    (ws / "two" / "REPO.pointer.json").unlink()
    (ws / "two").rmdir()
    lock_scan.write_twin_index(cfg, require_complete=True)
    assert _names(idx) == {"one"}


def test_a_new_twin_and_a_first_index_need_no_history(tmp_path):
    ws, idx, cfg = _world(tmp_path, names=("one",))
    lock_scan.write_twin_index(cfg, require_complete=True)  # no previous index: nothing can be lost
    assert _names(idx) == {"one"}
    (ws / "two").mkdir()
    (ws / "two" / "REPO.pointer.json").write_text(POINTER % "two", encoding="utf-8")
    lock_scan.write_twin_index(cfg, require_complete=True)
    assert _names(idx) == {"one", "two"}


def test_an_unrelated_missing_root_does_not_block_the_index(tmp_path):
    ws, idx, cfg = _world(tmp_path)
    cfg["roots"].append({"path": str(tmp_path / "never-mounted")})
    lock_scan.write_twin_index(cfg, require_complete=True)  # the missing root held no twin: nothing is lost
    (ws / "three").mkdir()
    (ws / "three" / "REPO.pointer.json").write_text(POINTER % "three", encoding="utf-8")
    lock_scan.write_twin_index(cfg, require_complete=True)
    assert _names(idx) == {"one", "two", "three"}


@pytest.mark.skipif(os.name == "nt", reason="needs a directory the process may not list; POSIX permission bits")
def test_a_directory_that_cannot_be_listed_keeps_the_index(tmp_path):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root can list everything")
    ws, idx, cfg = _world(tmp_path)
    (ws / "outer" / "inner").mkdir(parents=True)
    (ws / "outer" / "inner" / "REPO.pointer.json").write_text(POINTER % "inner", encoding="utf-8")
    lock_scan.write_twin_index(cfg)
    before = idx.read_bytes()
    (ws / "outer").chmod(0o000)
    try:
        with pytest.raises(lock_scan.TwinIndexIncomplete):
            lock_scan.write_twin_index(cfg, require_complete=True)
    finally:
        (ws / "outer").chmod(0o755)
    assert idx.read_bytes() == before
