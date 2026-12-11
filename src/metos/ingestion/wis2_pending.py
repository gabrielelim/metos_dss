"""Disk-backed queue for decoded WIS2 observations awaiting database storage."""

import json
import os
import sqlite3
import threading
from contextlib import closing
from itertools import groupby
from pathlib import Path

import psycopg2

_retry_lock = threading.Lock()


class PendingSaveError(RuntimeError):
    """The durable queue is intact, but a database save failed."""


def _connect():
    path = Path(os.environ.get("METOS_WIS2_PENDING_PATH", "data/wis2_pending.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pending (
            wmo TEXT NOT NULL, observed TEXT NOT NULL, payload TEXT NOT NULL,
            record_detection INTEGER NOT NULL,
            PRIMARY KEY (wmo, observed)
        )"""
    )
    return conn


def enqueue(records, *, record_detections):
    if not records:
        return
    with closing(_connect()) as conn, conn:
        conn.executemany(
            """INSERT INTO pending (wmo, observed, payload, record_detection)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (wmo, observed) DO UPDATE SET
                   payload = excluded.payload,
                   record_detection = MAX(pending.record_detection, excluded.record_detection)""",
            [(record[0], record[2], json.dumps(record), int(record_detections)) for record in records],
        )


def pending_records():
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT wmo, observed, payload, record_detection FROM pending ORDER BY rowid"
        ).fetchall()
    return [(wmo, observed, payload, flag, tuple(json.loads(payload)))
            for wmo, observed, payload, flag in rows]


def retry(save):
    """Retry queued reports, retaining each until its database write succeeds."""
    if not _retry_lock.acquire(blocking=False):
        return 0
    try:
        saved = 0
        for flag, group in groupby(pending_records(), key=lambda row: row[3]):
            batch = list(group)
            try:
                saved += save([row[4] for row in batch], record_detections=bool(flag))
            except (sqlite3.Error, psycopg2.Error, OSError) as exc:
                raise PendingSaveError("Could not save queued WIS2 observations") from exc
            with closing(_connect()) as conn, conn:
                conn.executemany(
                    """DELETE FROM pending
                       WHERE wmo = ? AND observed = ? AND payload = ? AND record_detection = ?""",
                    [(row[0], row[1], row[2], row[3]) for row in batch],
                )
        return saved
    finally:
        _retry_lock.release()
