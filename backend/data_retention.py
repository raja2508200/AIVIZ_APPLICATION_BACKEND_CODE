"""data_retention.py - Background thread that purges old detection records.

Reads DATA_RETENTION_DAYS from Config. If set to 0 (default) the feature is
disabled and nothing is deleted.

Purge schedule:
  - Runs once shortly after startup, after DB initialization has had time to finish.
  - Then repeats every 24 hours.

What gets deleted:
  - Detection rows whose timestamp is older than now - DATA_RETENTION_DAYS.
  - Snapshot image files that are no longer referenced by any DB record.
"""

import os
import threading
from datetime import datetime, timedelta, timezone

from config import Config
from database import get_db

_scheduler_lock = threading.Lock()
_scheduler_stop_event: threading.Event | None = None
_scheduler_thread: threading.Thread | None = None


def _purge_once():
    """Delete detections older than DATA_RETENTION_DAYS and their snapshots."""
    days = Config.DATA_RETENTION_DAYS
    if days <= 0:
        return

    cutoff: datetime = datetime.now(timezone.utc) - timedelta(days=days)
    cutoff_naive = cutoff.replace(tzinfo=None)

    print(
        f"[Retention] Purging detections older than {days} day(s) "
        f"(cutoff: {cutoff_naive.strftime('%Y-%m-%d %H:%M:%S')} UTC)"
    )

    ctx = get_db()
    if ctx is None:
        print("[Retention] Database unavailable - skipping purge")
        return

    with ctx as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT snapshot FROM detections WHERE timestamp < %s AND snapshot IS NOT NULL",
            (cutoff_naive,),
        )
        snapshot_files = {row[0] for row in cur.fetchall() if row[0]}

        cur.execute("DELETE FROM detections WHERE timestamp < %s", (cutoff_naive,))
        deleted_count = cur.rowcount
        conn.commit()

    print(f"[Retention] Deleted {deleted_count} detection record(s) from DB")

    if snapshot_files:
        placeholders = ", ".join(["%s"] * len(snapshot_files))
        with ctx as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT snapshot FROM detections WHERE snapshot IN ({placeholders})",
                list(snapshot_files),
            )
            still_referenced = {row[0] for row in cur.fetchall()}

        to_delete = snapshot_files - still_referenced
        removed_files = 0
        for fname in to_delete:
            fpath = os.path.join(Config.SNAPSHOT_DIR, fname)
            try:
                if os.path.isfile(fpath):
                    os.remove(fpath)
                    removed_files += 1
            except OSError as exc:
                print(f"[Retention] Could not remove snapshot {fname}: {exc}")
        print(f"[Retention] Removed {removed_files} snapshot file(s)")

    print("[Retention] Purge complete - next run in 24 hours")


def _scheduler(stop_event: threading.Event):
    """Background scheduler: initial delay, then daily purge until stopped."""
    if stop_event.wait(10):
        return
    while not stop_event.is_set():
        try:
            _purge_once()
        except Exception as exc:
            print(f"[Retention] Unexpected error during purge: {exc}")
        stop_event.wait(24 * 60 * 60)


def start_retention_scheduler():
    """Start the background retention thread. Safe to call multiple times."""
    global _scheduler_stop_event, _scheduler_thread
    if Config.DATA_RETENTION_DAYS <= 0:
        print("[Retention] DATA_RETENTION_DAYS=0 - automatic purge disabled")
        return

    with _scheduler_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            print("[Retention] Scheduler already running")
            return
        _scheduler_stop_event = threading.Event()
        _scheduler_thread = threading.Thread(
            target=_scheduler,
            args=(_scheduler_stop_event,),
            daemon=True,
            name="data-retention",
        )
        _scheduler_thread.start()
    print(f"[Retention] Scheduler started - retention window: {Config.DATA_RETENTION_DAYS} day(s)")


def stop_retention_scheduler(timeout: float = 5.0):
    """Stop the background retention thread during application shutdown."""
    global _scheduler_stop_event, _scheduler_thread
    with _scheduler_lock:
        stop_event = _scheduler_stop_event
        thread = _scheduler_thread
        _scheduler_stop_event = None
        _scheduler_thread = None
    if stop_event is not None:
        stop_event.set()
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)
