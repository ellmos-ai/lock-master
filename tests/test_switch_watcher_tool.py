# SPDX-License-Identifier: MIT
"""tools/switch_watcher_to_checkout.py: plan, PID-targeted stop, data migration, task switch, readback, rollback."""
import hashlib
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "switch_watcher_to_checkout.py"
spec = importlib.util.spec_from_file_location("switch_watcher_to_checkout", TOOL)
tool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tool  # dataclasses look the module up by name while the class is built
spec.loader.exec_module(tool)


class FakeBackend:
    """Records every mutation; start() plays the part of the new daemon (heartbeat file and log)."""

    def __init__(self, action, procs, new_data, *, heartbeat=True, log_text="[ts] Daemon gestartet.", new_pid=9001):
        self.action, self.procs, self.new_data = action, list(procs), new_data
        self.heartbeat, self.log_text, self.new_pid = heartbeat, log_text, new_pid
        self.killed, self.actions_set, self.started = [], [], 0

    def get_action(self, task):
        return self.action

    def set_action(self, task, action):
        self.actions_set.append(action)
        self.action = action

    def start(self, task):
        self.started += 1
        if self.heartbeat:
            self.new_data.mkdir(parents=True, exist_ok=True)
            (self.new_data / "daemon_status.json").write_text(json.dumps({"pid": self.new_pid, "last_seen": "now"}), encoding="utf-8")
        if self.log_text:
            (self.new_data / "daemon_stdout.log").write_text(self.log_text, encoding="utf-8")

    def processes(self):
        return [p for p in self.procs if p.pid not in self.killed]

    def kill(self, pid):
        self.killed.append(pid)


@pytest.fixture
def world(tmp_path):
    old_dir = tmp_path / "onedrive" / "_lock_watcher"
    old_dir.mkdir(parents=True)
    checkout = tmp_path / "checkout"
    watcher = checkout / "pure-locking" / "watcher"
    watcher.mkdir(parents=True)
    (watcher / "start_daemon_hidden.vbs").write_text("' wrapper", encoding="utf-8")
    old_data = tmp_path / "home" / ".lock_watcher"
    old_data.mkdir(parents=True)
    db = sqlite3.connect(old_data / "watcher.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE locks (id INTEGER PRIMARY KEY, path TEXT)")
    db.executemany("INSERT INTO locks (path) VALUES (?)", [("a",), ("b",), ("c",)])
    db.commit()  # connection stays open: rows live in the WAL, like a running daemon's database
    (old_data / "rooms.json").write_text('{"room": 1}', encoding="utf-8")
    (old_data / "user_profile.json").write_text('{"p": 1}', encoding="utf-8")
    (old_data / "central_files").mkdir()
    (old_data / "central_files" / "x.txt").write_text("central", encoding="utf-8")
    (old_data / "daemon_stdout.log").write_text("old log with offset-naive errors", encoding="utf-8")
    new_data = tmp_path / "home" / ".lock_master_watcher"
    vbs = old_dir / "start_daemon_hidden.vbs"
    action = tool.TaskAction("C:\\Windows\\System32\\wscript.exe", f'//B //Nologo "{vbs}"', str(old_dir))
    procs = [
        tool.Proc(100, 1, f'"C:\\Windows\\System32\\wscript.exe" //B //Nologo "{vbs}"'),
        tool.Proc(101, 100, f'cmd /c ""pythonw.exe" -u "{old_dir / "lock_watcher.py"}" --update-cache >> log 2>&1"'),
        tool.Proc(102, 101, f'"C:\\Program Files\\Python312\\pythonw.exe" -u "{old_dir / "lock_watcher.py"}" --update-cache'),
        tool.Proc(200, 1, "notepad.exe unrelated"),
        tool.Proc(201, 1, f'pythonw.exe "{old_dir.parent / "other_tool" / "lock_watcher.py"}"'),  # other directory
    ]
    return {"old_dir": old_dir, "checkout": checkout, "old_data": old_data, "new_data": new_data, "action": action,
            "procs": procs, "db": db, "tmp": tmp_path}


def argv(w, *flags):
    return ["--checkout", str(w["checkout"]), "--old-data", str(w["old_data"]), "--new-data", str(w["new_data"]), "--wait", "3", *flags]


def tree_hash(path: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_file() and not p.name.endswith(("-wal", "-shm")):
            h.update(p.name.encode()); h.update(p.read_bytes())
    return h.hexdigest()


def test_dry_run_prints_the_plan_and_changes_nothing(world, capsys):
    backend = FakeBackend(world["action"], world["procs"], world["new_data"])
    before = tree_hash(world["old_data"])
    assert tool.main(argv(world), backend) == 0
    out = capsys.readouterr().out
    assert "dry-run only" in out and "100" in out and "102" in out
    assert not backend.killed and not backend.actions_set and backend.started == 0
    assert not world["new_data"].exists(), "dry-run must not create the target directory"
    assert tree_hash(world["old_data"]) == before


def test_apply_stops_only_the_old_tree_migrates_switches_and_reads_back(world):
    backend = FakeBackend(world["action"], world["procs"], world["new_data"], log_text="[ts] Stats-Scan abgeschlossen.\n")
    before = tree_hash(world["old_data"])
    assert tool.main(argv(world, "--apply"), backend) == 0
    assert sorted(backend.killed) == [100, 101, 102], "only the old watcher's tree, never notepad or another directory's watcher"
    assert backend.started == 1 and len(backend.actions_set) == 1
    action = backend.actions_set[0]
    assert action.arguments.startswith("//B //Nologo") and str(world["checkout"]) in action.arguments
    assert action.arguments.endswith("--update-cache") and "pure-locking" in action.working_directory
    migrated = sqlite3.connect(world["new_data"] / "watcher.db")
    assert migrated.execute("SELECT COUNT(*) FROM locks").fetchone()[0] == 3, "rows from the WAL must arrive"
    assert (world["new_data"] / "rooms.json").read_text(encoding="utf-8") == '{"room": 1}'
    assert (world["new_data"] / "central_files" / "x.txt").read_text(encoding="utf-8") == "central"
    assert not (world["new_data"] / "daemon_stdout.log").read_text(encoding="utf-8").count("offset-naive")
    assert tree_hash(world["old_data"]) == before, "the old runtime directory stays untouched (the way back)"
    saved = json.loads((world["new_data"] / "switch-backup.json").read_text(encoding="utf-8"))
    assert saved["old_action"]["working_directory"] == str(world["old_dir"])


def test_readback_fails_without_a_fresh_heartbeat_and_points_to_rollback(world, capsys):
    backend = FakeBackend(world["action"], world["procs"], world["new_data"], heartbeat=False)
    assert tool.main(argv(world, "--apply"), backend) == 3
    assert "--rollback" in capsys.readouterr().out


def test_readback_fails_when_the_timestamp_error_is_still_in_the_log(world, capsys):
    backend = FakeBackend(world["action"], world["procs"], world["new_data"],
                          log_text="Cache-Update fehlgeschlagen: can't compare offset-naive and offset-aware datetimes")
    assert tool.main(argv(world, "--apply"), backend) == 3
    assert "offset-naive" in capsys.readouterr().out


def test_a_heartbeat_from_an_old_pid_does_not_count(world):
    backend = FakeBackend(world["action"], world["procs"], world["new_data"], new_pid=102)  # same pid as the old daemon
    assert tool.main(argv(world, "--apply"), backend) == 3


def test_rollback_restores_the_old_action_and_stops_the_new_tree(world):
    backend = FakeBackend(world["action"], world["procs"], world["new_data"])
    assert tool.main(argv(world, "--apply"), backend) == 0
    watcher = world["checkout"] / "pure-locking" / "watcher"
    backend.procs = [tool.Proc(900, 1, f'wscript //B "{watcher / "start_daemon_hidden.vbs"}"'),
                     tool.Proc(901, 900, f'pythonw -u "{watcher / "lock_watcher.py"}" --update-cache'),
                     tool.Proc(200, 1, "notepad.exe")]
    backend.killed.clear()
    started = backend.started
    assert tool.main(argv(world, "--rollback"), backend) == 0
    assert sorted(backend.killed) == [900, 901]
    assert backend.action == world["action"] and backend.started == started + 1


def test_rollback_without_a_backup_does_nothing(world):
    backend = FakeBackend(world["action"], world["procs"], world["new_data"])
    assert tool.main(argv(world, "--rollback"), backend) == 1
    assert not backend.killed and not backend.actions_set


def test_already_on_the_checkout_is_a_no_op(world):
    watcher = world["checkout"] / "pure-locking" / "watcher"
    action = tool.TaskAction("wscript.exe", f'//B //Nologo "{watcher / "start_daemon_hidden.vbs"}"', str(watcher))
    backend = FakeBackend(action, world["procs"], world["new_data"])
    assert tool.main(argv(world, "--apply"), backend) == 0
    assert not backend.killed and not backend.actions_set


def test_an_unknown_task_action_is_never_guessed(world):
    backend = FakeBackend(tool.TaskAction("powershell.exe", "-File something.ps1", ""), world["procs"], world["new_data"])
    with pytest.raises(RuntimeError, match="refusing to guess"):
        tool.main(argv(world, "--apply"), backend)
    assert not backend.killed


def test_too_many_matching_processes_abort_before_any_kill(world):
    vbs = world["old_dir"] / "start_daemon_hidden.vbs"
    many = [tool.Proc(1000 + i, 1, f'wscript "{vbs}"') for i in range(tool.MAX_PROCESS_TARGETS + 1)]
    backend = FakeBackend(world["action"], many, world["new_data"])
    assert tool.main(argv(world, "--apply"), backend) == 2
    assert not backend.killed and not backend.actions_set


def test_an_existing_target_database_is_kept_as_a_backup(world):
    world["new_data"].mkdir(parents=True)
    (world["new_data"] / "watcher.db").write_bytes(b"older test database")
    backend = FakeBackend(world["action"], world["procs"], world["new_data"])
    assert tool.main(argv(world, "--apply"), backend) == 0
    backups = [p for p in world["new_data"].iterdir() if ".bak-" in p.name]
    assert backups and backups[0].read_bytes() == b"older test database"


def test_a_checkout_without_the_watcher_is_refused(world):
    (world["checkout"] / "pure-locking" / "watcher" / "start_daemon_hidden.vbs").unlink()
    backend = FakeBackend(world["action"], world["procs"], world["new_data"])
    assert tool.main(argv(world, "--apply"), backend) == 2
    assert not backend.killed


def test_old_watcher_dir_is_read_from_the_task_action_not_hard_coded():
    action = tool.TaskAction("wscript.exe", '//B //Nologo "D:\\somewhere\\else\\start_daemon_hidden.vbs"', "")
    assert str(tool.old_watcher_dir(action)).replace("/", "\\").endswith("somewhere\\else")


def _stub_lock_scan(world, exit_code):
    scan = world["checkout"] / "pure-locking" / "lock_scan.py"
    scan.write_text(f"import sys\nprint('lock_scan --write-cache: index.json (4 repo twin(s))')\nsys.exit({exit_code})\n", encoding="utf-8")


def test_the_twin_index_is_refreshed_after_a_good_readback(world, capsys):
    _stub_lock_scan(world, 0)
    backend = FakeBackend(world["action"], world["procs"], world["new_data"])
    assert tool.main(argv(world, "--apply"), backend) == 0
    assert "index refresh   : lock_scan --write-cache: index.json (4 repo twin(s))" in capsys.readouterr().out


def test_a_failing_index_refresh_is_reported_with_its_own_exit_code(world):
    _stub_lock_scan(world, 1)
    backend = FakeBackend(world["action"], world["procs"], world["new_data"])
    assert tool.main(argv(world, "--apply"), backend) == 4


def test_the_index_refresh_can_be_skipped(world, capsys):
    _stub_lock_scan(world, 1)
    backend = FakeBackend(world["action"], world["procs"], world["new_data"])
    assert tool.main(argv(world, "--apply", "--skip-index-refresh"), backend) == 0
    assert "index refresh" not in capsys.readouterr().out
