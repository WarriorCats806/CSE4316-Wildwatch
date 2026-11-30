"""Local upload queue ("outbox") for records bound for the dashboard (PRD FR-14).

Records are stored in a SQLite file, by default ``events/outbox.sqlite3``, so they survive
Wi-Fi outages, crashes and power loss. Nothing is ever deleted: an uploaded record is only
marked with ``uploaded_at``, and records stay on the device as a local copy. A record the
server refuses as invalid is marked ``rejected_at`` and set aside, so it cannot block the
records queued after it; a failed attempt (network down, server error) leaves it pending.

Each record has a random UUID ``id``, also written into its payload. The uploader (step 5)
sends that id with the record, so a retried upload cannot create a duplicate row in the
dashboard database.

SQLite's write-ahead log lets the monitor add records while a separate uploader process
reads and marks them. This module has no network code and does not import OpenCV.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from event_log import EVENTS_DIR, format_utc

OUTBOX_PATH = EVENTS_DIR / "outbox.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    id              TEXT NOT NULL UNIQUE,
    kind            TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    payload         TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_attempt_at TEXT,
    last_error      TEXT,
    uploaded_at     TEXT,
    rejected_at     TEXT
);
CREATE INDEX IF NOT EXISTS outbox_pending_idx ON outbox (uploaded_at, seq);
"""


@dataclass(frozen=True)
class QueuedRecord:
    id: str
    kind: str
    created_at: str
    payload: dict
    attempts: int
    last_error: str | None


def _now() -> str:
    return format_utc(datetime.now(timezone.utc))


class Outbox:
    """A durable queue of JSON records. Use as a context manager or call close()."""

    def __init__(self, path: Path | str = OUTBOX_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, timeout=30)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")  # a record is on disk once add() returns
        self._db.executescript(_SCHEMA)

    def __enter__(self) -> "Outbox":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def add(self, kind: str, payload: Mapping) -> str:
        """Queue one record and return its id (the payload's ``id`` if it has one)."""
        if not kind:
            raise ValueError("kind must be a non-empty string")
        record = dict(payload)
        record_id = str(record.get("id") or uuid.uuid4())
        record["id"] = record_id
        text = json.dumps(record, ensure_ascii=False, allow_nan=False, sort_keys=True)
        with self._db:
            self._db.execute(
                "INSERT INTO outbox (id, kind, created_at, payload) VALUES (?, ?, ?, ?)",
                (record_id, kind, _now(), text),
            )
        return record_id

    def pending(self, limit: int = 100, kind: str | None = None) -> list[QueuedRecord]:
        """Records still to upload (not uploaded, not rejected), oldest first."""
        query = ("SELECT id, kind, created_at, payload, attempts, last_error FROM outbox "
                 "WHERE uploaded_at IS NULL AND rejected_at IS NULL")
        params: list = []
        if kind is not None:
            query += " AND kind = ?"
            params.append(kind)
        query += " ORDER BY seq LIMIT ?"
        params.append(int(limit))
        return [
            QueuedRecord(row[0], row[1], row[2], json.loads(row[3]), row[4], row[5])
            for row in self._db.execute(query, params)
        ]

    def mark_uploaded(self, ids: Iterable[str]) -> int:
        """Mark records as uploaded; returns how many changed (already-uploaded ones are skipped)."""
        now = _now()
        with self._db:
            cursor = self._db.executemany(
                "UPDATE outbox SET uploaded_at = ?, last_attempt_at = ?, attempts = attempts + 1 "
                "WHERE id = ? AND uploaded_at IS NULL AND rejected_at IS NULL",
                [(now, now, record_id) for record_id in ids],
            )
        return cursor.rowcount

    def mark_failed(self, ids: Iterable[str], error: str) -> int:
        """Record a failed upload attempt; the records stay pending."""
        now = _now()
        with self._db:
            cursor = self._db.executemany(
                "UPDATE outbox SET attempts = attempts + 1, last_attempt_at = ?, last_error = ? "
                "WHERE id = ? AND uploaded_at IS NULL AND rejected_at IS NULL",
                [(now, str(error)[:500], record_id) for record_id in ids],
            )
        return cursor.rowcount

    def mark_rejected(self, ids: Iterable[str], error: str) -> int:
        """Set aside records the server refused as invalid; they are kept but not retried."""
        now = _now()
        with self._db:
            cursor = self._db.executemany(
                "UPDATE outbox SET attempts = attempts + 1, last_attempt_at = ?, last_error = ?, rejected_at = ? "
                "WHERE id = ? AND uploaded_at IS NULL AND rejected_at IS NULL",
                [(now, str(error)[:500], now, record_id) for record_id in ids],
            )
        return cursor.rowcount

    def counts(self) -> dict[str, int]:
        pending, uploaded, rejected = self._db.execute(
            "SELECT COALESCE(SUM(uploaded_at IS NULL AND rejected_at IS NULL), 0), "
            "COALESCE(SUM(uploaded_at IS NOT NULL), 0), COALESCE(SUM(rejected_at IS NOT NULL), 0) FROM outbox"
        ).fetchone()
        return {"pending": pending, "uploaded": uploaded, "rejected": rejected}
