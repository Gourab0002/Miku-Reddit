"""SQLite audit log. Successful actions are not repeated after a restart."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fullname_rank(fullname: str) -> tuple[str, int]:
    kind, _, id_ = fullname.partition("_")
    try:
        return (kind, int(id_, 36))
    except ValueError:
        return (kind, -1)


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dedupe_id TEXT NOT NULL,
                rule_name TEXT NOT NULL,
                action_index INTEGER NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                dry_run INTEGER NOT NULL,
                ok INTEGER NOT NULL,
                transient INTEGER NOT NULL,
                skipped INTEGER NOT NULL DEFAULT 0,
                fingerprint TEXT NOT NULL DEFAULT '',
                error TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS cursors (
                stream TEXT PRIMARY KEY,
                fullname TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS retries (
                fullname TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                stream_key TEXT NOT NULL,
                not_before TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self._db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_actions_lookup
            ON actions(dedupe_id, rule_name, action_index, ok)
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_actions_time ON actions(created_at)"
        )
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(actions)")}
        if "skipped" not in columns:
            self._db.execute("ALTER TABLE actions ADD COLUMN skipped INTEGER NOT NULL DEFAULT 0")
        if "fingerprint" not in columns:
            self._db.execute("ALTER TABLE actions ADD COLUMN fingerprint TEXT NOT NULL DEFAULT ''")
        retry_columns = {row[1] for row in self._db.execute("PRAGMA table_info(retries)")}
        if retry_columns and "attempts" not in retry_columns:
            self._db.execute("ALTER TABLE retries ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def action_done(
        self,
        dedupe_id: str,
        rule_name: str,
        action_index: int,
        *,
        dry_run: bool,
        fingerprint: str = "",
        retry_failures_after: str | None = None,
    ) -> bool:
        """A successful attempt blocks a repeat of the same action settings.

        A rejected attempt blocks only until ``retry_failures_after``. Changing
        the action settings changes ``fingerprint``, so the new settings run
        immediately. Rows written before fingerprints existed still count as
        successes. Dry-run rows do not block a later live run.
        """
        if retry_failures_after is None:
            failure_sql = "ok = 0 AND transient = 0 AND fingerprint = ?"
            failure_params: tuple = (fingerprint,)
        else:
            failure_sql = "ok = 0 AND transient = 0 AND fingerprint = ? AND created_at >= ?"
            failure_params = (fingerprint, retry_failures_after)
        row = self._db.execute(
            f"""
            SELECT 1 FROM actions
            WHERE dedupe_id = ? AND rule_name = ? AND action_index = ?
              AND dry_run = ?
              AND (
                (ok = 1 AND (fingerprint = ? OR fingerprint = ''))
                OR ({failure_sql})
              )
            LIMIT 1
            """,
            (dedupe_id, rule_name, action_index, 1 if dry_run else 0, fingerprint, *failure_params),
        ).fetchone()
        return row is not None

    def action_succeeded(
        self,
        dedupe_id: str,
        rule_name: str,
        action_index: int,
        *,
        dry_run: bool,
        fingerprint: str = "",
    ) -> bool:
        row = self._db.execute(
            """
            SELECT 1 FROM actions
            WHERE dedupe_id = ? AND rule_name = ? AND action_index = ?
              AND dry_run = ? AND ok = 1
              AND (fingerprint = ? OR fingerprint = '')
            LIMIT 1
            """,
            (dedupe_id, rule_name, action_index, 1 if dry_run else 0, fingerprint),
        ).fetchone()
        return row is not None

    def had_transient_failure(
        self,
        dedupe_id: str,
        rule_name: str,
        action_index: int,
        *,
        dry_run: bool,
        fingerprint: str = "",
    ) -> bool:
        """True when an earlier attempt of this action failed with a timeout or server error."""
        row = self._db.execute(
            """
            SELECT 1 FROM actions
            WHERE dedupe_id = ? AND rule_name = ? AND action_index = ?
              AND dry_run = ? AND ok = 0 AND transient = 1 AND fingerprint = ?
            LIMIT 1
            """,
            (dedupe_id, rule_name, action_index, 1 if dry_run else 0, fingerprint),
        ).fetchone()
        return row is not None

    def prune_failures(self, older_than: str) -> int:
        """Delete old failed rows. They no longer block anything, and only successes stop repeats."""
        cursor = self._db.execute("DELETE FROM actions WHERE ok = 0 AND created_at < ?", (older_than,))
        self._db.commit()
        return cursor.rowcount

    def record(
        self,
        *,
        dedupe_id: str,
        rule_name: str,
        action_index: int,
        action: str,
        detail: str,
        dry_run: bool,
        ok: bool,
        transient: bool,
        error: str | None,
        skipped: bool = False,
        fingerprint: str = "",
        created_at: str | None = None,
    ) -> None:
        self._db.execute(
            """
            INSERT INTO actions (
                dedupe_id, rule_name, action_index, action, detail,
                dry_run, ok, transient, skipped, fingerprint, error, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dedupe_id,
                rule_name,
                action_index,
                action,
                detail[:500],
                1 if dry_run else 0,
                1 if ok else 0,
                1 if transient else 0,
                1 if skipped else 0,
                fingerprint,
                (error or "")[:500] or None,
                created_at or utc_now(),
            ),
        )
        self._db.commit()

    def get_cursor(self, stream: str) -> str | None:
        row = self._db.execute("SELECT fullname FROM cursors WHERE stream = ?", (stream,)).fetchone()
        return str(row["fullname"]) if row else None

    def advance_cursor(self, stream: str, fullname: str) -> None:
        """Remember the newest post or comment seen on a stream."""
        if not fullname:
            return
        current = self.get_cursor(stream)
        if current and _fullname_rank(fullname) <= _fullname_rank(current):
            return
        self._db.execute(
            """
            INSERT INTO cursors (stream, fullname, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(stream) DO UPDATE SET fullname = excluded.fullname, updated_at = excluded.updated_at
            """,
            (stream, fullname, utc_now()),
        )
        self._db.commit()

    def schedule_retry(self, fullname: str, source: str, stream_key: str, not_before: str) -> int:
        """Record another attempt. Returns the attempt count after this call."""
        row = self._db.execute("SELECT attempts FROM retries WHERE fullname = ?", (fullname,)).fetchone()
        attempts = int(row["attempts"] if row else 0) + 1
        self._db.execute(
            """
            INSERT INTO retries (fullname, source, stream_key, not_before, attempts)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(fullname) DO UPDATE SET
                source = excluded.source,
                stream_key = excluded.stream_key,
                not_before = excluded.not_before,
                attempts = excluded.attempts
            """,
            (fullname, source, stream_key, not_before, attempts),
        )
        self._db.commit()
        return attempts

    def clear_retry(self, fullname: str) -> None:
        self._db.execute("DELETE FROM retries WHERE fullname = ?", (fullname,))
        self._db.commit()

    def due_retries(self, now: str) -> list[sqlite3.Row]:
        return list(
            self._db.execute(
                "SELECT fullname, source, stream_key, not_before, attempts FROM retries WHERE not_before <= ? ORDER BY not_before",
                (now,),
            )
        )

    def has_earlier_retry(self, stream_key: str, fullname: str) -> bool:
        rank = _fullname_rank(fullname)
        rows = self._db.execute("SELECT fullname FROM retries WHERE stream_key = ?", (stream_key,))
        return any(_fullname_rank(row["fullname"]) < rank for row in rows)

    def count_ok_since(self, since: str, *, dry_run: bool) -> int:
        row = self._db.execute(
            """
            SELECT COUNT(*) AS n FROM actions
            WHERE ok = 1 AND skipped = 0 AND dry_run = ? AND created_at >= ?
            """,
            (1 if dry_run else 0, since),
        ).fetchone()
        return int(row["n"])

    def recent(self, limit: int) -> list[sqlite3.Row]:
        return list(
            self._db.execute(
                """
                SELECT created_at, dry_run, ok, action, rule_name, dedupe_id, detail, error
                FROM actions
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            )
        )
