"""
Lock-File-Watcher: Daemon mit Dual-Scan-Rhythmus.

Aufruf:
  PYTHONIOENCODING=utf-8 python lock_watcher.py
  PYTHONIOENCODING=utf-8 python lock_watcher.py --once
  PYTHONIOENCODING=utf-8 python lock_watcher.py --update-cache

Ohne Argumente: Daemon-Modus (Endlosloop).
--once: genau ein Full-Scan, dann beenden.
--update-cache: LOCK-CACHE.md nach jedem Full-Scan aktualisieren.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

# Eigene Module (gleicher Ordner)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import config
import dir_stats
import rooms as rooms_mod
import scanner
import storage

# lock_scan aus dem lock-master Repo-Root für optionale Cache-Updates
sys.path.insert(0, str(config.SCRIPTS_DIR))

STATS_SCAN_INTERVAL: int = 900  # 15 Minuten
HEARTBEAT_INTERVAL: int = 5
STALE_DAEMON_SECONDS: int = max(180, config.FULL_SCAN_INTERVAL * 3)
# Default only: the live threshold follows the runtime interval (scan_overrun_warn_seconds()).
SCAN_OVERRUN_FACTOR: int = 5
SCAN_OVERRUN_WARN_SECONDS: int = config.FULL_SCAN_INTERVAL * SCAN_OVERRUN_FACTOR


def scan_overrun_warn_seconds(settings: dict | None = None) -> float:
    """Seconds a full scan may run before it counts as an overrun.

    Follows the runtime `full_scan_interval` (PUT /api/settings, runtime_settings.json), so
    the warning, the degraded state of the API and the stale threshold stay consistent with
    the interval actually in force instead of the import-time constant.
    """
    rt = config.load_runtime_settings() if settings is None else settings
    return float(rt["full_scan_interval"]) * SCAN_OVERRUN_FACTOR


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def next_full_scan_gap(
    last_duration_s: float,
    interval: float | None = None,
    idle_factor: float | None = None,
    max_gap: float | None = None,
) -> float:
    """Seconds to wait after a full scan before the next one may start.

    Never below the configured interval; scales with the measured scan
    duration so a slow scan (large or slow roots) does not run back to back.
    The scaled part is capped at ``full_scan_max_gap_seconds``: one extremely slow
    scan (5608 s measured) must not push the next one out by hours.
    """
    rt = config.load_runtime_settings()
    interval = float(rt["full_scan_interval"]) if interval is None else interval
    idle_factor = float(rt["full_scan_idle_factor"]) if idle_factor is None else idle_factor
    max_gap = float(rt["full_scan_max_gap_seconds"]) if max_gap is None else max_gap
    scaled = float(idle_factor) * max(0.0, float(last_duration_s))
    return max(float(interval), min(scaled, float(max_gap)))


def scan_warnings(stats: dict, duration_s: float, gap_s: float, settings: dict | None = None) -> list[str]:
    """Human-readable warnings for a finished full scan (empty list = nothing to report)."""
    rt = config.load_runtime_settings() if settings is None else settings
    warnings: list[str] = []
    roots = stats.get("roots") or []
    for item in roots:
        if item.get("timed_out"):
            warnings.append(
                f"Root {item.get('path')} nach {item.get('seconds')}s abgebrochen "
                f"(Budget {rt['scan_root_budget_seconds']}s): Scan unvollstaendig"
            )
    if duration_s >= scan_overrun_warn_seconds(rt):
        slowest = sorted(roots, key=lambda r: r.get("seconds", 0), reverse=True)[:3]
        detail = ", ".join(f"{r.get('path')} {r.get('seconds')}s" for r in slowest)
        warnings.append(
            f"Full-Scan dauerte {duration_s:.0f}s (Warnschwelle {scan_overrun_warn_seconds(rt):.0f}s)"
            + (f"; langsamste Roots: {detail}" if detail else "")
        )
    uncapped = float(rt["full_scan_idle_factor"]) * duration_s
    if uncapped > float(rt["full_scan_max_gap_seconds"]) and gap_s < uncapped:
        warnings.append(f"Pause auf {gap_s:.0f}s begrenzt (ungedeckelt {uncapped:.0f}s)")
    return warnings


def scan_stale_after_seconds(status: dict | None) -> float:
    """Age of the last full scan beyond which the daemon counts as degraded.

    The expected cycle is the announced gap plus one scan duration; the fixed
    overrun margin is added on top, so a slow but healthy daemon is not
    reported as stale during its deliberate pause.
    """
    status = status or {}
    rt = config.load_runtime_settings()
    gap = status.get("next_full_scan_gap_s")
    duration = status.get("last_scan_duration_s")
    gap = float(gap) if isinstance(gap, (int, float)) else float(rt["full_scan_interval"])
    duration = float(duration) if isinstance(duration, (int, float)) else 0.0
    return scan_overrun_warn_seconds(rt) + gap + duration


def _ensure_utf8_stdio_for_stream(stream) -> None:
    """Reconfigure a single stream to tolerant UTF-8, wenn moeglich."""
    if stream is not None and hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def _ensure_utf8_stdio() -> None:
    """Haertet stdout/stderr gegen die System-Codepage des Aufrufers.

    Fensterlose Starter (z. B. der VBS-Wrapper des Scheduled Tasks) setzen
    kein PYTHONIOENCODING; unter Windows faellt Python dann auf die lokale
    Codepage zurueck (meist cp1252), die Zeichen wie "→" nicht kodieren kann.
    Bislang beendete ein einzelner solcher print() (_run_quick_check bei
    einem geloeschten/abgelaufenen Lock) den gesamten Daemon mit
    UnicodeEncodeError — beobachtet ASUS-GEI 2026-08-02, ca. alle 10-40 Min.
    reconfigure() macht die Streams robust, unabhaengig davon, ob der
    Aufrufer die Umgebungsvariable setzt.
    """
    for stream in (sys.stdout, sys.stderr):
        _ensure_utf8_stdio_for_stream(stream)


def load_daemon_status() -> dict | None:
    """Lädt den letzten Daemon-Heartbeat."""
    try:
        return json.loads(config.DAEMON_STATUS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _pid_is_running(pid: int) -> bool:
    """Laeuft die PID noch?

    Bewusst ueber ctypes/OpenProcess statt ueber einen `tasklist`-Subprozess:
    Unter pythonw.exe gibt es keine Standardausgabe, `subprocess.run(...).stdout`
    ist dann None, und der frueher hier stehende `.splitlines()`-Aufruf warf
    AttributeError. Folge war, dass sich der Daemon fensterlos nicht mehr
    starten liess, sobald noch ein frischer Heartbeat in daemon_status.json
    stand (beobachtet 2026-08-01). OpenProcess braucht keine Konsole, oeffnet
    kein Fenster und ist deutlich schneller.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        try:
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
            )
        except Exception:  # noqa: BLE001 -- im Zweifel "laeuft nicht"
            return False
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _status_age_seconds(status: dict, now: datetime | None = None) -> int | None:
    last_seen = status.get("last_seen")
    if not last_seen:
        return None
    try:
        seen = datetime.fromisoformat(str(last_seen))
    except ValueError:
        return None
    now = now or datetime.now()
    return int((now - seen).total_seconds())


def _daemon_status_is_fresh(status: dict | None) -> bool:
    if not status:
        return False
    if status.get("host") != socket.gethostname():
        return False
    try:
        pid = int(status.get("pid", 0))
    except (TypeError, ValueError):
        return False
    age = _status_age_seconds(status)
    rt = config.load_runtime_settings()
    stale_limit = int(rt.get("stale_daemon_seconds", STALE_DAEMON_SECONDS))
    if age is None or age > stale_limit:
        return False
    return _pid_is_running(pid)


def get_running_daemon_status() -> dict | None:
    status = load_daemon_status()
    return status if _daemon_status_is_fresh(status) else None


def _write_daemon_status(
    update_cache: bool,
    started_at: str,
    scan_info: dict | None = None,
) -> None:
    rt = config.load_runtime_settings()
    status = {
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "started_at": started_at,
        "last_seen": _now_iso(),
        "update_cache": update_cache,
        "db_path": str(config.DB_PATH),
        "heartbeat_interval": int(rt.get("heartbeat_interval", HEARTBEAT_INTERVAL)),
    }
    if scan_info:
        status.update(scan_info)
    tmp_path = config.DAEMON_STATUS_PATH.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    # Windows readers/scanners briefly hold share-mode locks that fail os.replace with WinError 5.
    for attempt in range(5):
        try:
            tmp_path.replace(config.DAEMON_STATUS_PATH)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))


def _clear_daemon_status(pid: int) -> None:
    status = load_daemon_status()
    if not status:
        return
    try:
        current_pid = int(status.get("pid", 0))
    except (TypeError, ValueError):
        current_pid = 0
    if current_pid == pid:
        try:
            config.DAEMON_STATUS_PATH.unlink()
        except OSError:
            pass


def _run_full_scan(db: storage.LockDB, cfg: dict, update_cache: bool) -> dict:
    """Führt einen Full-Scan durch, reconciled Ergebnisse mit DB.
    Gibt Stats-Dict zurück: {new, modified, expired, deleted, total}."""
    started = _now_iso()
    report: dict = {}
    scan_results = scanner.full_scan(cfg, report=report)
    walked_dirs = report.pop("walked_dirs", None)
    scanned_paths = {r["path"] for r in scan_results}

    stats = {
        "new": 0, "modified": 0, "expired": 0, "deleted": 0, "total": len(scan_results),
        "roots": report.get("roots", []),
        "roots_scanned": len(report.get("roots", [])),
    }

    for lock_data in scan_results:
        path = lock_data["path"]
        existing = db.get_lock_by_path(path)

        if existing is None:
            lock_id = db.upsert_lock(lock_data)
            db.record_event(lock_id, "detected")
            stats["new"] += 1
        elif existing.get("status") == "deleted":
            lock_data["status"] = "active"
            lock_id = db.upsert_lock(lock_data)
            db.record_event(lock_id, "renewed")
            stats["new"] += 1
        elif existing.get("status") == "expired" and not lock_data.get("is_expired"):
            lock_data["status"] = "active"
            lock_id = db.upsert_lock(lock_data)
            db.record_event(lock_id, "renewed")
            stats["new"] += 1
        else:
            lock_id = existing["id"]
            changed = (
                existing.get("owner") != lock_data.get("owner")
                or existing.get("purpose") != lock_data.get("purpose")
                or existing.get("raw_content") != lock_data.get("raw_content")
            )
            if changed:
                db.upsert_lock(lock_data)
                db.record_event(lock_id, "modified")
                stats["modified"] += 1
            else:
                db.upsert_lock(lock_data)

            if lock_data.get("is_expired") and existing.get("status") == "active":
                db.mark_expired(lock_id, _now_iso())
                stats["expired"] += 1

    # Aktive DB-Locks die im Scan nicht auftauchen → gelöscht
    known_active = db.get_known_active_paths()
    for known_path in known_active:
        if known_path not in scanned_paths:
            lock_entry = db.get_lock_by_path(known_path)
            if lock_entry and lock_entry.get("status") == "active":
                # Full-scans may miss a subtree temporarily (cloud-sync/FS errors).
                # Verify the specific file before turning an active lock into deleted.
                check_result = scanner.check_paths([known_path]).get(known_path)
                if check_result is not None:
                    lock_id = db.upsert_lock(check_result)
                    if check_result.get("is_expired"):
                        db.mark_expired(lock_id, _now_iso())
                        stats["expired"] += 1
                    continue
                db.mark_deleted(lock_entry["id"], _now_iso())
                stats["deleted"] += 1

    finished = _now_iso()
    db.record_scan("full", started, finished, stats)

    if update_cache:
        try:
            import cache_writer
            cache_writer.generate_cache(db)
        except Exception as exc:
            print(f"[{_now_iso()}] Cache-Update fehlgeschlagen: {exc}", file=sys.stderr)
        _refresh_twin_index(cfg, walked_dirs, report.get("roots", []))

    return stats


def _refresh_twin_index(cfg: dict, walked_dirs: list | None, roots: list[dict]) -> None:
    """Keep TWIN-INDEX.<host>.json current: every new REPO.pointer.json (Plan-D switch, mirror wave) must be
    mapped, otherwise --check-dir stays fail-closed ("index-unmapped") for that repository.

    Only after a COMPLETE walk: a root cut off by its time budget would drop that root's twins from the index.
    write_twin_index writes only when the content changed (generated_at is ignored), so a quiet scan costs no write."""
    if walked_dirs is None or any(r.get("timed_out") for r in roots):
        return
    try:
        import lock_scan
        lock_scan.write_twin_index(cfg, directories=walked_dirs, require_complete=True)
    except Exception as exc:
        print(f"[{_now_iso()}] Twin-Index-Update fehlgeschlagen: {exc}", file=sys.stderr)


def _run_quick_check(db: storage.LockDB) -> None:
    """Prüft nur bekannte aktive Locks auf Änderungen/Löschungen."""
    known_active = db.get_known_active_paths()
    if not known_active:
        return

    results = scanner.check_paths(known_active)
    changed = False

    for path, data in results.items():
        lock_entry = db.get_lock_by_path(path)
        if lock_entry is None:
            continue
        lock_id = lock_entry["id"]

        if data is None:
            if lock_entry.get("status") == "active":
                db.mark_deleted(lock_id, _now_iso())
                print(f"[{_now_iso()}] Quick-Check: gelöscht → {path}")
                changed = True
        elif data.get("is_expired") and lock_entry.get("status") == "active":
            db.mark_expired(lock_id, _now_iso())
            print(f"[{_now_iso()}] Quick-Check: abgelaufen → {path}")
            changed = True

    _ = changed  # Logging erfolgt inline oben


def _run_stats_scan(db: storage.LockDB) -> None:
    """Scannt Verzeichnis-Statistiken für alle Räume."""
    all_rooms = rooms_mod._get_rooms()
    cfg = config.load_scan_config()
    skipped = set(cfg.get("skip_dirs", []))
    stats_map = dir_stats.scan_all_rooms(all_rooms, skipped)
    db.upsert_room_stats_batch(stats_map)


def _heartbeat_loop(
    stop_event: threading.Event,
    update_cache: bool,
    started_at: str,
    scan_state: dict,
    state_lock: threading.Lock,
    interval: float | None = None,
) -> None:
    """Advance daemon health independently from potentially blocking scans."""
    while not stop_event.is_set():
        with state_lock:
            info = dict(scan_state)
        try:
            _write_daemon_status(update_cache, started_at, scan_info=info)
        except OSError as exc:
            print(f"[{_now_iso()}] Heartbeat-Schreibfehler (wird wiederholt): {exc}", file=sys.stderr)
        wait_s = (
            float(config.load_runtime_settings().get("heartbeat_interval", HEARTBEAT_INTERVAL))
            if interval is None
            else float(interval)
        )
        stop_event.wait(wait_s)


def run_daemon(update_cache: bool) -> None:
    """Endlosloop mit Dual-Scan-Rhythmus."""
    existing = get_running_daemon_status()
    if existing is not None:
        print(
            f"[{_now_iso()}] Lock-Watcher läuft bereits "
            f"(PID {existing.get('pid')}, Host {existing.get('host')}, "
            f"letzter Heartbeat {existing.get('last_seen')})."
        )
        return

    started_at = _now_iso()
    cfg = config.load_scan_config()
    db = storage.LockDB(config.DB_PATH)

    shutdown_requested = False
    stop_heartbeat = threading.Event()
    state_lock = threading.Lock()
    scan_state: dict = {
        "scan_in_progress": False,
        "scan_started_at": None,
        "last_scan_finished_at": None,
        "last_scan_duration_s": None,
        "next_full_scan_gap_s": None,
        "scan_partial": False,
        "scan_warnings": [],
    }

    def _handle_signal(signum, frame):
        nonlocal shutdown_requested
        shutdown_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    _write_daemon_status(update_cache, started_at, scan_info=scan_state)
    heartbeat_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(stop_heartbeat, update_cache, started_at, scan_state, state_lock),
        name="lock-watcher-heartbeat",
        daemon=True,
    )
    heartbeat_thread.start()

    rt_start = config.load_runtime_settings()
    print(
        f"[{_now_iso()}] Lock-Watcher gestartet. "
        f"Full-Scan frühestens alle {rt_start['full_scan_interval']}s "
        f"(Pause mindestens {rt_start['full_scan_idle_factor']:g}x Scandauer), "
        f"Quick-Check alle {rt_start['check_interval']}s."
    )

    last_full_scan: float = 0.0
    full_scan_gap: float = float(rt_start["full_scan_interval"])
    last_check: float = 0.0
    last_stats_scan: float = 0.0
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lock-watcher-scan")
    pending_scan: Future | None = None
    pending_scan_started_mono: float = 0.0
    last_overrun_warning: float = 0.0

    def _submit_full_scan() -> Future:
        nonlocal pending_scan_started_mono
        with state_lock:
            scan_state["scan_in_progress"] = True
            scan_state["scan_started_at"] = _now_iso()
        pending_scan_started_mono = time.monotonic()
        return executor.submit(_run_full_scan, db, cfg, update_cache)

    try:
        while not shutdown_requested:
            now = time.monotonic()

            if pending_scan is not None and pending_scan.done():
                duration = time.monotonic() - pending_scan_started_mono
                full_scan_gap = next_full_scan_gap(duration)
                stats = None
                failure: str | None = None
                try:
                    stats = pending_scan.result()
                except Exception as exc:
                    failure = f"Full-Scan fehlgeschlagen: {exc}"
                    print(f"[{_now_iso()}] {failure}", file=sys.stderr)
                warnings = scan_warnings(stats, duration, full_scan_gap) if stats else []
                if failure:
                    warnings.append(failure)
                with state_lock:
                    scan_state["scan_in_progress"] = False
                    scan_state["last_scan_finished_at"] = _now_iso()
                    scan_state["last_scan_duration_s"] = round(duration, 1)
                    scan_state["next_full_scan_gap_s"] = round(full_scan_gap, 1)
                    # Nur ein abgebrochener Root macht die Lock-Daten unvollstaendig.
                    scan_state["scan_partial"] = failure is not None or any(
                        r.get("timed_out") for r in (stats or {}).get("roots", [])
                    )
                    scan_state["scan_warnings"] = warnings
                    snapshot = dict(scan_state)
                try:
                    _write_daemon_status(update_cache, started_at, scan_info=snapshot)
                except OSError as exc:
                    print(f"[{_now_iso()}] Status-Flush nach Scan fehlgeschlagen: {exc}", file=sys.stderr)
                if full_scan_gap > float(config.load_runtime_settings()["full_scan_interval"]):
                    print(
                        f"[{_now_iso()}] Full-Scan dauerte {duration:.0f}s; "
                        f"nächster Full-Scan frühestens in {full_scan_gap:.0f}s."
                    )
                for warning in warnings:
                    if warning != failure:
                        print(f"[{_now_iso()}] WARNUNG: {warning}", file=sys.stderr)
                if stats:
                    print(
                        f"[{_now_iso()}] Full-Scan: {stats['total']} aktiv, "
                        f"{stats['new']} neu, {stats['modified']} geändert, "
                        f"{stats['expired']} abgelaufen, {stats['deleted']} gelöscht"
                    )
                pending_scan = None
                last_full_scan = time.monotonic()
                last_check = time.monotonic()

            elif pending_scan is None and now - last_full_scan >= full_scan_gap:
                pending_scan = _submit_full_scan()

            elif pending_scan is None and now - last_check >= float(
                config.load_runtime_settings().get("check_interval", config.CHECK_INTERVAL)
            ):
                try:
                    _run_quick_check(db)
                except Exception as exc:
                    print(
                        f"[{_now_iso()}] Quick-Check fehlgeschlagen: {exc}",
                        file=sys.stderr,
                    )
                last_check = time.monotonic()

            if pending_scan is not None:
                running_for = time.monotonic() - pending_scan_started_mono
                overrun_warn_s = scan_overrun_warn_seconds()
                if (
                    running_for >= overrun_warn_s
                    and now - last_overrun_warning >= overrun_warn_s
                ):
                    print(
                        f"[{_now_iso()}] WARNING: full scan has run for "
                        f"{running_for:.0f}s; heartbeat remains independent.",
                        file=sys.stderr,
                    )
                    last_overrun_warning = now

            now2 = time.monotonic()
            if pending_scan is None and now2 - last_stats_scan >= STATS_SCAN_INTERVAL:
                try:
                    _run_stats_scan(db)
                    last_stats_scan = time.monotonic()
                    print(f"[{_now_iso()}] Stats-Scan abgeschlossen.")
                except Exception as exc:
                    print(
                        f"[{_now_iso()}] Stats-Scan fehlgeschlagen: {exc}",
                        file=sys.stderr,
                    )

            time.sleep(1)

    finally:
        stop_heartbeat.set()
        heartbeat_thread.join(timeout=2)
        executor.shutdown(wait=False, cancel_futures=True)
        db.close()
        _clear_daemon_status(os.getpid())
        print(f"[{_now_iso()}] Lock-Watcher beendet.")


def run_once(update_cache: bool) -> None:
    """Genau ein Full-Scan, dann beenden."""
    cfg = config.load_scan_config()
    db = storage.LockDB(config.DB_PATH)
    try:
        print(f"[{_now_iso()}] Lock-Watcher --once: starte Full-Scan.")
        stats = _run_full_scan(db, cfg, update_cache)
        print(
            f"[{_now_iso()}] Full-Scan abgeschlossen: {stats['total']} aktiv, "
            f"{stats['new']} neu, {stats['modified']} geändert, "
            f"{stats['expired']} abgelaufen, {stats['deleted']} gelöscht"
        )
    finally:
        db.close()


def main() -> int:
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Lock-File-Watcher Daemon")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Genau einen Full-Scan ausführen und beenden.",
    )
    parser.add_argument(
        "--update-cache",
        action="store_true",
        help="LOCK-CACHE.md nach jedem Full-Scan aktualisieren.",
    )
    args = parser.parse_args()

    if args.once:
        run_once(args.update_cache)
    else:
        run_daemon(args.update_cache)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
