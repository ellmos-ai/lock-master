"""Cache files are per host and only rewritten on change.

Several hosts share one synced folder. A cache file with a fixed name was
overwritten by every host every few minutes and the sync service answered each
collision with a conflict copy (~1700 per folder). One file per host plus
write-only-on-change removes the cause."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import lock_scan
import lock_utils
import pytest


def _record(path: str = r"C:\ws\p\LOCK.txt") -> dict:
    return {
        "path": path, "scope": "project", "owner": "t",
        "created": "2026-10-04T00:00", "remaining": "23h", "legacy": False,
    }


def test_host_name_is_filename_safe(monkeypatch):
    monkeypatch.setenv("COMPUTERNAME", "My Host/01")
    assert lock_scan.host_name() == "My_Host_01"
    assert lock_scan.host_cache_name() == "LOCK-CACHE.My_Host_01.md"


def test_host_name_falls_back_to_platform_node(monkeypatch):
    monkeypatch.delenv("COMPUTERNAME", raising=False)
    monkeypatch.setattr(lock_scan.platform, "node", lambda: "mac-studio")
    assert lock_scan.host_name() == "mac-studio"


def test_host_name_never_empty(monkeypatch):
    monkeypatch.delenv("COMPUTERNAME", raising=False)
    monkeypatch.setattr(lock_scan.platform, "node", lambda: "")
    assert lock_scan.host_name() == "unknown-host"


def test_placeholders_resolve_on_every_platform(monkeypatch):
    monkeypatch.setenv("COMPUTERNAME", "IDEAPAD-GEI")
    assert lock_scan._expand_path("x/LOCK-CACHE.{host}.md") == "x/LOCK-CACHE.IDEAPAD-GEI.md"
    # %COMPUTERNAME% is resolved by hand, not only where expandvars knows it.
    assert lock_scan._expand_path("x/LOCK-CACHE.%COMPUTERNAME%.md") == "x/LOCK-CACHE.IDEAPAD-GEI.md"
    assert lock_scan._expand_path("x/LOCK-CACHE.%computername%.md") == "x/LOCK-CACHE.IDEAPAD-GEI.md"


def test_two_hosts_write_two_files(tmp_path: Path, monkeypatch):
    cfg = {"caches": [{"name": "all", "path": str(tmp_path / "LOCK-CACHE.%COMPUTERNAME%.md")}]}
    for host in ("HOST-A", "HOST-B"):
        monkeypatch.setenv("COMPUTERNAME", host)
        cfg_h = {"caches": [dict(e, path=lock_scan._expand_path(e["path"])) for e in cfg["caches"]]}
        lock_scan.write_caches([_record()], datetime.now(), cfg_h)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "LOCK-CACHE.HOST-A.md", "LOCK-CACHE.HOST-B.md",
    ]


def test_unchanged_content_is_not_rewritten(tmp_path: Path):
    target = tmp_path / "c.md"
    cfg = {"caches": [{"name": "all", "path": str(target)}]}
    lock_scan.write_caches([_record()], datetime(2026, 10, 4, 10, 0), cfg)
    old = (time.time() - 600)
    os.utime(target, (old, old))
    before = target.stat().st_mtime

    # Only the timestamp line differs -> no write.
    lock_scan.write_caches([_record()], datetime(2026, 10, 4, 10, 5), cfg)
    assert target.stat().st_mtime == before
    assert "10:00" in target.read_text(encoding="utf-8")


def test_changed_content_is_rewritten(tmp_path: Path):
    target = tmp_path / "c.md"
    cfg = {"caches": [{"name": "all", "path": str(target)}]}
    lock_scan.write_caches([_record()], datetime(2026, 10, 4, 10, 0), cfg)
    lock_scan.write_caches([_record(), _record(r"C:\ws\q\LOCK.txt")], datetime(2026, 10, 4, 10, 5), cfg)
    assert "Active locks: 2" in target.read_text(encoding="utf-8")


def test_stale_unchanged_file_is_refreshed(tmp_path: Path):
    target = tmp_path / "c.md"
    cfg = {"caches": [{"name": "all", "path": str(target)}]}
    lock_scan.write_caches([_record()], datetime(2026, 10, 4, 10, 0), cfg)
    old = time.time() - lock_scan.CACHE_REFRESH_SECONDS - 60
    os.utime(target, (old, old))
    lock_scan.write_caches([_record()], datetime(2026, 10, 4, 11, 0), cfg)
    assert "11:00" in target.read_text(encoding="utf-8")


def test_countdown_change_does_not_rewrite(tmp_path: Path):
    """`remaining` is a countdown; the cache shows the absolute expiry, so a
    scan a minute later with the same lock set must not touch the file."""
    target = tmp_path / "c.md"
    cfg = {"caches": [{"name": "all", "path": str(target)}]}
    rec = dict(_record(), expires_at="2026-10-05T10:00", remaining="23h59m")
    lock_scan.write_caches([rec], datetime(2026, 10, 4, 10, 0), cfg)
    old = time.time() - 600
    os.utime(target, (old, old))
    before = target.stat().st_mtime
    later = dict(rec, remaining="23h58m")
    lock_scan.write_caches([later], datetime(2026, 10, 4, 10, 1), cfg)
    assert target.stat().st_mtime == before
    text = target.read_text(encoding="utf-8")
    assert "2026-10-05T10:00" in text and "23h5" not in text


def test_expiry_change_rewrites(tmp_path: Path):
    target = tmp_path / "c.md"
    cfg = {"caches": [{"name": "all", "path": str(target)}]}
    rec = dict(_record(), expires_at="2026-10-05T10:00")
    lock_scan.write_caches([rec], datetime(2026, 10, 4, 10, 0), cfg)
    lock_scan.write_caches([dict(rec, expires_at="2026-10-06T10:00")], datetime(2026, 10, 4, 10, 1), cfg)
    assert "2026-10-06T10:00" in target.read_text(encoding="utf-8")


def test_twin_index_not_rewritten_when_only_timestamp_differs(tmp_path: Path):
    repo = tmp_path / "ws" / "proj"
    repo.mkdir(parents=True)
    (repo / "REPO.pointer.json").write_text(
        '{"schema": "ellmos-repo-pointer-v1", "repo_id": "o/proj"}', encoding="utf-8")
    idx = tmp_path / "TWIN-INDEX.json"
    cfg = {
        "roots": [{"path": str(tmp_path / "ws")}],
        "twin_resolution": {"clone_roots": [str(tmp_path / "clones")], "index_path": str(idx)},
    }
    lock_scan.write_twin_index(cfg)
    first = idx.read_text(encoding="utf-8")
    old = time.time() - 600
    os.utime(idx, (old, old))
    before = idx.stat().st_mtime
    lock_scan.write_twin_index(cfg)
    assert idx.stat().st_mtime == before and idx.read_text(encoding="utf-8") == first


def test_two_hosts_write_and_read_only_their_own_twin_index(tmp_path, monkeypatch):
    template = tmp_path / "shared" / "TWIN-INDEX.{host}.json"
    template.parent.mkdir()
    cases = []
    for host, home in (("HOST-A", "User"), ("HOST-B", "lukas")):
        clone = tmp_path / home / "repos" / "repo-ü"
        mirror = tmp_path / home / "onedrive" / "repo-ü"
        clone.mkdir(parents=True)
        mirror.mkdir(parents=True)
        (mirror / lock_utils.REPO_POINTER_NAME).write_text(
            json.dumps({"repo_id": "o/repo-ü", "local_locator": {
                "repo_name": "repo-ü", "canonical_path": str(clone)}},
                ensure_ascii=False),
            encoding="utf-8")
        monkeypatch.setenv("COMPUTERNAME", host)
        cfg = {"roots": [{"path": str(mirror)}], "twin_resolution": {
            "clone_roots": [str(clone.parent)], "index_path": str(template)}}
        path, count = lock_scan.write_twin_index(cfg)
        assert count == 1
        assert path.name == f"TWIN-INDEX.{host}.json"
        cases.append((host, clone, mirror, cfg["twin_resolution"], path))

    assert cases[0][4] != cases[1][4]
    for host, clone, mirror, cfg, path in cases:
        monkeypatch.setenv("COMPUTERNAME", host)
        assert json.loads(path.read_text(encoding="utf-8"))[
            "producer_host"] == host
        assert lock_utils.twin_dirs_for_path(clone, cfg) == ([mirror], "ok")

    # An old shared snapshot must never substitute for a missing host file.
    (template.parent / "TWIN-INDEX.json").write_text(
        cases[1][4].read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("COMPUTERNAME", "HOST-C")
    assert lock_utils.twin_dirs_for_path(cases[0][1], cases[0][3]) == (
        [], "index-missing")


def test_twin_index_requires_a_known_host(tmp_path, monkeypatch):
    monkeypatch.delenv("COMPUTERNAME", raising=False)
    monkeypatch.setattr(lock_scan.platform, "node", lambda: "")
    cfg = {"index_path": str(tmp_path / "TWIN-INDEX.{host}.json")}
    assert lock_utils.twin_index_path(cfg) is None
    assert lock_utils.twin_dirs_for_path(tmp_path, {
        "clone_roots": [str(tmp_path)], **cfg}) == ([], "index-missing")


def test_twin_index_host_placeholder_on_posix_and_windows(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPUTERNAME", "My Host/01")
    for marker in ("{host}", "%COMPUTERNAME%", "%computername%"):
        path = lock_utils.twin_index_path({
            "index_path": str(tmp_path / f"TWIN-INDEX.{marker}.json")})
        assert path == tmp_path / "TWIN-INDEX.My_Host_01.json"


def _set_cache_clock(monkeypatch, instant: datetime) -> None:
    class CacheClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.astimezone().replace(tzinfo=None)

    monkeypatch.setattr(lock_scan, "datetime", CacheClock)


def _cache_as_of(path: Path) -> datetime:
    line = next(line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("As of: "))
    return datetime.fromisoformat(line.removeprefix("As of: "))


def test_cache_refresh_seconds_is_per_target_and_only_applies_to_unchanged_data(tmp_path, monkeypatch):
    local = tmp_path / "apfs.md"
    cloud = tmp_path / "cloud.md"
    config_path = tmp_path / "lock_roots.json"
    config_path.write_text(json.dumps({"roots": [], "caches": [
        {"path": str(local), "refresh_seconds": 600},
        {"path": str(cloud)},
    ]}), encoding="utf-8")
    config = lock_scan.load_config(config_path)
    start = datetime(2026, 12, 1, 18, 33, 42, tzinfo=timezone.utc)
    records = [_record()]

    def write_at(offset):
        scanned = start + timedelta(seconds=offset)
        _set_cache_clock(monkeypatch, scanned)
        lock_scan.write_caches(records, scanned, config)
        return scanned

    write_at(0)
    for cache in (local, cloud):
        os.utime(cache, (start.timestamp(), start.timestamp()))
    write_at(599)
    assert [_cache_as_of(p) for p in (local, cloud)] == [start, start]
    assert [p.stat().st_mtime for p in (local, cloud)] == [start.timestamp()] * 2

    at_interval = write_at(600)
    assert _cache_as_of(local) == at_interval
    assert _cache_as_of(cloud) == start
    assert cloud.stat().st_mtime == start.timestamp()
    os.utime(local, (at_interval.timestamp(), at_interval.timestamp()))

    records.append(_record(r"C:\ws\q\LOCK.txt"))
    changed = write_at(601)
    assert [_cache_as_of(p) for p in (local, cloud)] == [changed, changed]
    for cache in (local, cloud):
        assert "Active locks: 2" in cache.read_text(encoding="utf-8")
        os.utime(cache, (changed.timestamp(), changed.timestamp()))

    write_at(601 + 1799)
    assert _cache_as_of(cloud) == changed
    cloud_heartbeat = write_at(601 + 1800)
    assert _cache_as_of(cloud) == cloud_heartbeat


@pytest.mark.parametrize("invalid", [True, False, None, "600", 600.0, 0, -1])
def test_invalid_cache_refresh_seconds_fails_before_any_write(tmp_path, monkeypatch, capsys, invalid):
    valid, invalid_target = tmp_path / "valid.md", tmp_path / "invalid.md"
    config_path = tmp_path / "lock_roots.json"
    config_path.write_text(json.dumps({"roots": [], "caches": [
        {"path": str(valid)},
        {"path": str(invalid_target), "refresh_seconds": invalid},
    ]}), encoding="utf-8")
    old = datetime(2026, 12, 1, 18, 33, 42, tzinfo=timezone.utc)
    now = old + timedelta(seconds=1801)
    for target in (valid, invalid_target):
        target.write_text(lock_scan.render_cache([], old, f"LOCK-CACHE — {target.name}"), encoding="utf-8")
        os.utime(target, (old.timestamp(), old.timestamp()))
    _set_cache_clock(monkeypatch, now)
    monkeypatch.setattr(sys, "argv", ["lock_scan.py", "--roots-file", str(config_path), "--write-cache"])

    assert lock_scan.main() == 2
    assert "caches[1].refresh_seconds" in capsys.readouterr().err
    for target in (valid, invalid_target):
        assert _cache_as_of(target) == old
        assert target.stat().st_mtime == old.timestamp()
