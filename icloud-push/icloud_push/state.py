"""The job's memory (SQLite): what it saw in Immich, which Immich asset is which Photos item, the SHA-1 of each
Photos original, every change before it happens (outbox) and every change after (events, never pruned).
Migrations are numbered and append-only: never edit one that has run."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

MIGRATIONS = [
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE assets (
        immich_id TEXT PRIMARY KEY, sha1 TEXT NOT NULL, live_video_id TEXT, name TEXT, taken_at TEXT, kind TEXT,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        immich_state TEXT NOT NULL DEFAULT 'present',     -- present | trashed | gone
        gone_since TEXT, gone_reason TEXT);
    CREATE TABLE links (
        immich_id TEXT PRIMARY KEY, photos_uuid TEXT NOT NULL,
        how TEXT NOT NULL,                                -- sha1 | imported
        linked_at TEXT NOT NULL, in_shared_library INTEGER,
        photos_state TEXT NOT NULL DEFAULT 'present',     -- present | missing (deleted in iCloud: never re-import)
        missing_since TEXT);
    CREATE INDEX links_uuid ON links (photos_uuid);
    CREATE TABLE photos_index (photos_uuid TEXT PRIMARY KEY, sha1 TEXT NOT NULL, path TEXT NOT NULL,
                               size INTEGER NOT NULL, mtime REAL NOT NULL);
    CREATE TABLE outbox (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL,       -- import | move_shared | delete
        immich_id TEXT, photos_uuid TEXT,
        state TEXT NOT NULL,                              -- tried | done | refused
        attempts INTEGER NOT NULL DEFAULT 1, tried_at TEXT NOT NULL, done_at TEXT, error TEXT);
    CREATE TABLE events (id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL,
                         immich_id TEXT, photos_uuid TEXT, detail TEXT);
    """,
]


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)  # explicit transactions only
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    def _migrate(self) -> None:
        has_meta = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
        done = int(self.get("schema") or 0) if has_meta else 0
        for n, sql in enumerate(MIGRATIONS[done:], start=done + 1):
            self.db.executescript("BEGIN;" + sql + f"INSERT OR REPLACE INTO meta VALUES ('schema', '{n}'); COMMIT;")

    # meta
    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))

    # transactions: a dry run rolls back everything but the hash cache
    def begin(self) -> None:
        self.db.execute("BEGIN")

    def commit(self) -> None:
        self.db.execute("COMMIT")

    def rollback(self) -> None:
        self.db.execute("ROLLBACK")

    # photos_index: a cache, kept even by dry runs
    def cached_sha1(self, uuid: str, path: str, size: int, mtime: float) -> str | None:
        row = self.db.execute("SELECT sha1 FROM photos_index WHERE photos_uuid=? AND path=? AND size=? AND mtime=?",
                              (uuid, path, size, mtime)).fetchone()
        return row[0] if row else None

    def cache_sha1(self, uuid: str, path: str, size: int, mtime: float, sha1: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO photos_index VALUES (?,?,?,?,?)", (uuid, sha1, path, size, mtime))

    # assets
    def assets(self) -> dict[str, sqlite3.Row]:
        return {r["immich_id"]: r for r in self.db.execute("SELECT * FROM assets")}

    def seen(self, a, now: datetime) -> bool:
        """Record an asset as present; True when it came back from the trash or from 'gone'."""
        row = self.db.execute("SELECT immich_state FROM assets WHERE immich_id=?", (a.id,)).fetchone()
        self.db.execute(
            """INSERT INTO assets (immich_id, sha1, live_video_id, name, taken_at, kind, first_seen, last_seen)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT (immich_id) DO UPDATE SET sha1=excluded.sha1, live_video_id=excluded.live_video_id,
                 name=excluded.name, last_seen=excluded.last_seen, immich_state='present', gone_since=NULL,
                 gone_reason=NULL""",
            (a.id, a.sha1, a.live_video_id, a.name, iso(a.taken_at), a.kind, iso(now), iso(now)))
        return bool(row and row[0] != "present")

    def mark_gone(self, immich_id: str, state: str, reason: str, now: datetime) -> bool:
        """trashed or gone; the clock (gone_since) starts at the first sighting. True when this is new."""
        cur = self.db.execute("""UPDATE assets SET immich_state=?, gone_reason=?, gone_since=COALESCE(gone_since, ?)
                                 WHERE immich_id=? AND immich_state<>?""",
                              (state, reason, iso(now), immich_id, state))
        return cur.rowcount > 0

    # links
    def links(self) -> dict[str, sqlite3.Row]:
        return {r["immich_id"]: r for r in self.db.execute("SELECT * FROM links")}

    def link(self, immich_id: str, uuid: str, how: str, now: datetime, shared: bool | None) -> None:
        self.db.execute("INSERT OR REPLACE INTO links (immich_id, photos_uuid, how, linked_at, in_shared_library)"
                        " VALUES (?,?,?,?,?)", (immich_id, uuid, how, iso(now), None if shared is None else int(shared)))

    def set_shared(self, uuid: str, shared: bool) -> None:
        self.db.execute("UPDATE links SET in_shared_library=? WHERE photos_uuid=?", (int(shared), uuid))

    def mark_missing(self, uuid: str, now: datetime) -> None:
        self.db.execute("UPDATE links SET photos_state='missing', missing_since=COALESCE(missing_since, ?)"
                        " WHERE photos_uuid=?", (iso(now), uuid))

    # outbox
    def outbox_try(self, kind: str, now: datetime, immich_id: str | None = None, uuid: str | None = None) -> int:
        """Marked as tried BEFORE the change is made: after a crash, a tried row is checked, never blindly resent."""
        prev = self.db.execute("SELECT id, attempts FROM outbox WHERE kind=? AND state IN ('tried','refused') AND "
                               "IFNULL(immich_id,'')=IFNULL(?,'') AND IFNULL(photos_uuid,'')=IFNULL(?,'')",
                               (kind, immich_id, uuid)).fetchone()
        if prev:
            self.db.execute("UPDATE outbox SET state='tried', attempts=attempts+1, tried_at=?, error=NULL WHERE id=?",
                            (iso(now), prev[0]))
            return prev[0]
        return self.db.execute("INSERT INTO outbox (kind, immich_id, photos_uuid, state, tried_at) VALUES (?,?,?,?,?)",
                               (kind, immich_id, uuid, "tried", iso(now))).lastrowid

    def outbox_end(self, row_id: int, state: str, now: datetime, error: str | None = None,
                   uuid: str | None = None) -> None:
        self.db.execute("UPDATE outbox SET state=?, done_at=?, error=?, photos_uuid=COALESCE(?, photos_uuid)"
                        " WHERE id=?", (state, iso(now), error, uuid, row_id))

    def outbox_open(self, kind: str) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM outbox WHERE kind=? AND state='tried'", (kind,)))

    def attempts(self, kind: str, uuid: str) -> int:
        row = self.db.execute("SELECT attempts FROM outbox WHERE kind=? AND photos_uuid=? AND state<>'done'",
                              (kind, uuid)).fetchone()
        return row[0] if row else 0

    # events
    def event(self, kind: str, now: datetime, immich_id: str | None = None, uuid: str | None = None,
              detail: str = "") -> None:
        self.db.execute("INSERT INTO events (at, kind, immich_id, photos_uuid, detail) VALUES (?,?,?,?,?)",
                        (iso(now), kind, immich_id, uuid, detail))

    def deleted_since(self, since: datetime) -> int:
        return self.db.execute("SELECT COUNT(*) FROM events WHERE kind='deleted' AND at>=?",
                               (iso(since),)).fetchone()[0]

    def summary(self, now: datetime) -> dict:
        q = lambda sql, *a: self.db.execute(sql, a).fetchone()[0]  # noqa: E731
        return {
            "immich_assets": q("SELECT COUNT(*) FROM assets WHERE immich_state='present'"),
            "immich_trashed_or_gone": q("SELECT COUNT(*) FROM assets WHERE immich_state<>'present'"),
            "linked_sha1": q("SELECT COUNT(*) FROM links WHERE how='sha1' AND photos_state='present'"),
            "linked_imported": q("SELECT COUNT(*) FROM links WHERE how='imported' AND photos_state='present'"),
            "deleted_in_icloud_never_reimported": q("SELECT COUNT(*) FROM links WHERE photos_state='missing'"),
            "deleted_last_24h": self.deleted_since(now - timedelta(hours=24)),
            "outbox_open": q("SELECT COUNT(*) FROM outbox WHERE state IN ('tried','refused')"),
        }
