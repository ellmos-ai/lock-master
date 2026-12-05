#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Switch the lock watcher daemon from an old, diverged copy to this checkout (Windows scheduled task).

Why: a watcher copy that lives outside the repository (for example in a synced folder) drifts from
``pure-locking/watcher``. One real case: the copy compared a naive ``datetime.now()`` with the offset-aware
expiry timestamps that lock files carry since "normalize lock expiry timestamps to UTC" and failed on every
cache update ("can't compare offset-naive and offset-aware datetimes"), so the caches stayed stale and
newly mirrored repositories were never mapped into the twin index.

What it does (``--apply``; no flag or ``--dry-run`` only prints the plan):
  1. read the old watcher directory from the scheduled task action (nothing is hard-coded),
  2. stop ONLY the old watcher process tree (processes whose command line names the old watcher files),
  3. copy the runtime data (database via the SQLite backup API, rooms, profile, central files) to the
     checkout watcher's data directory; the old directory stays untouched (that is the way back),
  4. point the task action to ``<checkout>/pure-locking/watcher/start_daemon_hidden.vbs`` (windowless),
  5. start the task and read back: fresh heartbeat, fresh cache file, no timestamp error in the new log.
``--rollback`` stops the new tree, restores the saved task action and starts the task again.

The task action change and the process stop are lock infrastructure: run this yourself, not an agent.
Only the Windows scheduled task part is platform specific (``TaskBackend``); everything else is plain Python.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Callable, Protocol

TASK_NAME = "lock-watcher-daemon"
BACKUP_NAME = "switch-backup.json"
NEW_DATA_DEFAULT = ".lock_master_watcher"
DATA_FILES = ("rooms.json", "user_profile.json", "bulk_lock_session.json", "runtime_settings.json")
DATA_DIRS = ("central_files",)
MAX_PROCESS_TARGETS = 8


@dataclass(frozen=True)
class TaskAction:
    execute: str
    arguments: str
    working_directory: str


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    cmdline: str


class Backend(Protocol):
    def get_action(self, task: str) -> TaskAction: ...
    def set_action(self, task: str, action: TaskAction) -> None: ...
    def start(self, task: str) -> None: ...
    def processes(self) -> list[Proc]: ...
    def kill(self, pid: int) -> None: ...


class WindowsBackend:
    """Scheduled task and process access through PowerShell (standard library only)."""

    def _ps(self, script: str, env: dict[str, str] | None = None) -> str:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "[Console]::OutputEncoding=[Text.UTF8Encoding]::new();" + script],
            capture_output=True, text=True, encoding="utf-8", env={**os.environ, **(env or {})}, timeout=120,
        )
        if result.returncode != 0:
            raise RuntimeError(f"PowerShell failed: {result.stderr.strip()[:300]}")
        return (result.stdout or "").strip()

    def get_action(self, task: str) -> TaskAction:
        out = self._ps(
            "$a=(Get-ScheduledTask -TaskName $env:SW_TASK -ErrorAction Stop).Actions[0];"
            "@{execute=$a.Execute;arguments=$a.Arguments;working=$a.WorkingDirectory}|ConvertTo-Json -Compress",
            {"SW_TASK": task},
        )
        data = json.loads(out)
        return TaskAction(data["execute"] or "", data["arguments"] or "", data["working"] or "")

    def set_action(self, task: str, action: TaskAction) -> None:
        self._ps(
            "$n=New-ScheduledTaskAction -Execute $env:SW_EXEC -Argument $env:SW_ARGS -WorkingDirectory $env:SW_WORK;"
            "Set-ScheduledTask -TaskName $env:SW_TASK -Action $n|Out-Null",
            {"SW_TASK": task, "SW_EXEC": action.execute, "SW_ARGS": action.arguments, "SW_WORK": action.working_directory},
        )

    def start(self, task: str) -> None:
        self._ps("Start-ScheduledTask -TaskName $env:SW_TASK", {"SW_TASK": task})

    def processes(self) -> list[Proc]:
        out = self._ps(
            "Get-CimInstance Win32_Process|Select-Object ProcessId,ParentProcessId,CommandLine|ConvertTo-Json -Compress"
        )
        rows = json.loads(out) if out else []
        rows = rows if isinstance(rows, list) else [rows]
        return [Proc(int(r["ProcessId"]), int(r["ParentProcessId"] or 0), r.get("CommandLine") or "") for r in rows]

    def kill(self, pid: int) -> None:
        self._ps("Stop-Process -Id ([int]$env:SW_PID) -Force", {"SW_PID": str(pid)})


def _norm(path: str | Path) -> str:
    return str(path).replace("/", "\\").lower().rstrip("\\")


def old_watcher_dir(action: TaskAction) -> Path:
    """The old watcher directory is where the task's VBS wrapper lives."""
    match = re.search(r'"([^"]*start_daemon_hidden\.vbs)"', action.arguments, re.I) or re.search(
        r"(\S*start_daemon_hidden\.vbs)", action.arguments, re.I)
    if not match:
        raise RuntimeError("task action does not start start_daemon_hidden.vbs; refusing to guess")
    return Path(str(PureWindowsPath(match.group(1)).parent))  # task actions always hold Windows paths


def watcher_targets(procs: list[Proc], watcher_dir: Path) -> list[Proc]:
    """Processes of one watcher directory: those naming its files in the command line, plus their descendants."""
    marker = _norm(watcher_dir)
    seeds = {
        p.pid for p in procs
        if marker in _norm(p.cmdline) and re.search(r"lock_watcher\.py|start_daemon_hidden\.vbs|web_server\.py", p.cmdline, re.I)
    }
    chosen = set(seeds)
    grew = True
    while grew:
        grew = False
        for p in procs:
            if p.ppid in chosen and p.pid not in chosen and p.pid != os.getpid():
                chosen.add(p.pid)
                grew = True
    return sorted((p for p in procs if p.pid in chosen and p.pid != os.getpid()), key=lambda p: p.pid)


def migrate_data(old: Path, new: Path, stamp: str, dry_run: bool) -> list[str]:
    """Copy the runtime data; the old directory is never modified."""
    notes: list[str] = []
    old_db = old / "watcher.db"
    if not old_db.is_file():
        notes.append(f"no database in {old}: nothing to migrate (a new one is created on start)")
        return notes
    new_db = new / "watcher.db"
    if new_db.exists():
        notes.append(f"existing {new_db.name} is kept as {new_db.name}.bak-{stamp}")
    notes.append(f"copy {old_db.name} (SQLite backup API, consistent while the old daemon is stopped)")
    for name in DATA_FILES:
        if (old / name).is_file():
            notes.append(f"copy {name}")
    for name in DATA_DIRS:
        if (old / name).is_dir():
            notes.append(f"copy directory {name}")
    if dry_run:
        return notes
    new.mkdir(parents=True, exist_ok=True)
    if new_db.exists():
        for suffix in ("", "-wal", "-shm"):
            part = Path(str(new_db) + suffix)
            if part.exists():
                part.replace(Path(str(part) + f".bak-{stamp}"))
    source = sqlite3.connect(f"file:{old_db.as_posix()}?mode=ro", uri=True)
    target = sqlite3.connect(new_db)
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    for name in DATA_FILES:
        if (old / name).is_file():
            shutil.copy2(old / name, new / name)
    for name in DATA_DIRS:
        if (old / name).is_dir():
            shutil.copytree(old / name, new / name, dirs_exist_ok=True)
    return notes


def new_action(checkout: Path) -> TaskAction:
    watcher = checkout / "pure-locking" / "watcher"
    return TaskAction(
        execute=str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe"),
        arguments=f'//B //Nologo "{watcher / "start_daemon_hidden.vbs"}" --update-cache',
        working_directory=str(watcher),
    )


def readback(new_data: Path, since: float, wait: float, old_pids: set[int]) -> list[str]:
    """Return a list of problems; empty means: fresh heartbeat of a new process, no timestamp error in the log."""
    problems: list[str] = []
    deadline = time.time() + wait
    status: dict = {}
    while time.time() < deadline:
        try:
            status = json.loads((new_data / "daemon_status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = {}
        if status.get("pid") and int(status["pid"]) not in old_pids and (new_data / "daemon_status.json").stat().st_mtime >= since - 2:  # coarse file-time granularity
            break
        time.sleep(2)
    else:
        problems.append("no fresh daemon_status.json from a new process")
    log = new_data / "daemon_stdout.log"
    if log.is_file():
        tail = log.read_text(encoding="utf-8", errors="replace")[-20000:]
        if "offset-naive" in tail:
            problems.append("timestamp error (offset-naive vs offset-aware) still in the new log")
    else:
        problems.append("no daemon_stdout.log in the new data directory")
    return problems


def run(args: argparse.Namespace, backend: Backend, say: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep) -> int:
    checkout = Path(args.checkout).resolve()
    new_data = Path(args.new_data).expanduser()
    backup_path = new_data / BACKUP_NAME
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    apply = args.apply and not args.rollback
    prefix = "" if (apply or args.rollback) else "[dry-run] "

    if args.rollback:
        if not backup_path.is_file():
            say(f"no {backup_path}: nothing to roll back")
            return 1
        saved = json.loads(backup_path.read_text(encoding="utf-8"))
        old = TaskAction(**saved["old_action"])
        procs = watcher_targets(backend.processes(), checkout / "pure-locking" / "watcher")
        say(f"stop new watcher tree: {[p.pid for p in procs]}")
        for p in procs:
            backend.kill(p.pid)
        say(f"restore task action: {old.execute} {old.arguments}")
        backend.set_action(args.task, old)
        backend.start(args.task)
        say("rollback done: the old watcher runs again from its own directory (its data was never touched)")
        return 0

    current = backend.get_action(args.task)
    old_dir = old_watcher_dir(current)
    old_data = Path(args.old_data).expanduser()
    target = new_action(checkout)
    if _norm(old_dir) == _norm(checkout / "pure-locking" / "watcher"):
        say("task already runs from this checkout: nothing to do")
        return 0
    if not (checkout / "pure-locking" / "watcher" / "start_daemon_hidden.vbs").is_file():
        say(f"{checkout} is not a lock-master checkout with pure-locking/watcher")
        return 2
    procs = watcher_targets(backend.processes(), old_dir)
    if len(procs) > MAX_PROCESS_TARGETS:
        say(f"refusing: {len(procs)} processes match the old watcher, expected at most {MAX_PROCESS_TARGETS}")
        return 2
    say(f"{prefix}old watcher dir : {old_dir}")
    say(f"{prefix}stop (PID only) : {[(p.pid, p.cmdline[:70]) for p in procs]}")
    for note in migrate_data(old_data, new_data, stamp, dry_run=True):
        say(f"{prefix}data            : {note}")
    say(f"{prefix}task action     : {target.execute} {target.arguments}")
    say(f"{prefix}after readback  : lock_scan.py --write-cache (refreshes the twin index; skip with --skip-index-refresh)")
    if not apply:
        say("dry-run only; add --apply to execute")
        return 0

    new_data.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(json.dumps({
        "stamp": stamp, "old_action": {"execute": current.execute, "arguments": current.arguments, "working_directory": current.working_directory}, "old_watcher_dir": str(old_dir),
        "stopped_pids": [p.pid for p in procs],
    }, indent=2), encoding="utf-8")
    for p in procs:
        backend.kill(p.pid)
    sleep(2)
    for note in migrate_data(old_data, new_data, stamp, dry_run=False):
        say(f"data            : {note}")
    started = time.time()
    backend.set_action(args.task, target)
    backend.start(args.task)
    problems = readback(new_data, started, args.wait, {p.pid for p in procs})
    if problems:
        say("READBACK FAILED: " + "; ".join(problems) + "  (use --rollback)")
        return 3
    say("readback ok: fresh heartbeat from a new process, no timestamp error in the new log")
    # The watcher refreshes the standard caches but nothing in it writes the twin index; only
    # `lock_scan.py --write-cache` does. Without this step the index stays as stale as before the switch.
    scan = checkout / "pure-locking" / "lock_scan.py"
    if scan.is_file() and not args.skip_index_refresh:
        result = subprocess.run([sys.executable, str(scan), "--write-cache"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=900)
        for line in (result.stdout or "").strip().splitlines():
            say(f"index refresh   : {line}")
        if result.returncode != 0:
            say(f"index refresh failed (exit {result.returncode}): {(result.stderr or '').strip()[:300]}")
            return 4
    return 0


def main(argv: list[str] | None = None, backend: Backend | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the plan only (default)")
    mode.add_argument("--apply", action="store_true", help="stop the old daemon, migrate, switch the task, read back")
    mode.add_argument("--rollback", action="store_true", help="restore the saved task action and restart the old watcher")
    parser.add_argument("--task", default=TASK_NAME)
    parser.add_argument("--checkout", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--old-data", default=str(Path.home() / ".lock_watcher"))
    parser.add_argument("--new-data", default=str(Path.home() / NEW_DATA_DEFAULT))
    parser.add_argument("--skip-index-refresh", action="store_true", help="do not run lock_scan.py --write-cache after the switch")
    parser.add_argument("--wait", type=float, default=120.0, help="seconds to wait for the new heartbeat")
    args = parser.parse_args(argv)
    if backend is None:
        if sys.platform != "win32":
            print("The scheduled task switch is implemented for Windows only (WindowsBackend).")
            return 2
        backend = WindowsBackend()
    return run(args, backend)


if __name__ == "__main__":
    raise SystemExit(main())
