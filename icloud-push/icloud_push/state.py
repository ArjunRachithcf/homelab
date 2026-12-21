"""The job's memory (SQLite): each content (one SHA-1) and the Immich assets holding it, which Photos items each content
is linked to, caches (SHA-1s of local Photos originals, the iCloud identities Immich recorded), import failures, every
change before it happens (outbox) and after (events, never pruned).
Migrations are numbered and append-only: never edit one that has run."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

MIGRATIONS = [
    # 1: the first layout (version 0.1.0, one row per Immich asset). Kept exactly as it ran.
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE assets (immich_id TEXT PRIMARY KEY, sha1 TEXT NOT NULL, live_video_id TEXT, name TEXT, taken_at TEXT,
        kind TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, immich_state TEXT NOT NULL DEFAULT 'present',
        gone_since TEXT, gone_reason TEXT);
    CREATE TABLE links (immich_id TEXT PRIMARY KEY, photos_uuid TEXT NOT NULL, how TEXT NOT NULL, linked_at TEXT NOT NULL,
        in_shared_library INTEGER, photos_state TEXT NOT NULL DEFAULT 'present', missing_since TEXT);
    CREATE INDEX links_uuid ON links (photos_uuid);
    CREATE TABLE photos_index (photos_uuid TEXT PRIMARY KEY, sha1 TEXT NOT NULL, path TEXT NOT NULL,
        size INTEGER NOT NULL, mtime REAL NOT NULL);
    CREATE TABLE outbox (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, immich_id TEXT, photos_uuid TEXT, state TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 1, tried_at TEXT NOT NULL, done_at TEXT, error TEXT);
    CREATE TABLE events (id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, immich_id TEXT, photos_uuid TEXT,
        detail TEXT);
    """,
    # 2: one row per content across accounts. Version 0.1.0 refused anything but dry runs, which roll back, so its
    # tables hold nothing but the SHA-1 cache (kept) and the schema number: dropped, not converted.
    """
    DROP TABLE assets; DROP TABLE links; DROP TABLE outbox; DROP TABLE events;
    DELETE FROM meta WHERE key <> 'schema';
    CREATE TABLE contents (
        sha1 TEXT PRIMARY KEY, name TEXT, taken_at TEXT, kind TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'present',       -- present | gone (no configured account still has it)
        gone_since TEXT, gone_reason TEXT,
        needs_approval INTEGER NOT NULL DEFAULT 0);  -- gone without passing through Immich's trash
    CREATE TABLE holders (                           -- each Immich asset holding a content (asset ids are global)
        immich_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, sha1 TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'present',       -- present | unknown (offline, unreadable now) | trashed | vanished
        since TEXT, reason TEXT,
        approved INTEGER NOT NULL DEFAULT 0);        -- a vanished holder you approved as deleted (`approve-vanished`)
    CREATE INDEX holders_sha1 ON holders (sha1);
    CREATE TABLE links (                             -- a content and a Photos item that hold the same photo
        sha1 TEXT NOT NULL, photos_uuid TEXT NOT NULL,
        how TEXT NOT NULL,                           -- guid | sha1 | fingerprint | imported: exact, may be deleted
                                                     -- probable | trash: never deleted, only "don't import"
        linked_at TEXT NOT NULL, cloud_guid TEXT, in_shared_library INTEGER,
        photos_state TEXT NOT NULL DEFAULT 'present',-- present | missing (deleted in iCloud by you) |
                                                     -- deleted_by_job (you deleted it from the album) |
                                                     -- kept (restored in iCloud while gone from Immich: never again)
        missing_since TEXT, PRIMARY KEY (sha1, photos_uuid));
    CREATE INDEX links_uuid ON links (photos_uuid);
    CREATE TABLE icloud_ids (immich_id TEXT PRIMARY KEY, icloud_id TEXT, at TEXT NOT NULL);
    CREATE TABLE failures (sha1 TEXT PRIMARY KEY, attempts INTEGER NOT NULL, error TEXT, at TEXT NOT NULL);
    CREATE TABLE outbox (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,                          -- import | delete (staged in the deletion album)
        sha1 TEXT, photos_uuid TEXT,
        state TEXT NOT NULL,                         -- tried | staged | done | refused | cancelled
        attempts INTEGER NOT NULL DEFAULT 1, first_at TEXT NOT NULL, tried_at TEXT NOT NULL, done_at TEXT, error TEXT);
    CREATE INDEX outbox_kind ON outbox (kind, state);
    CREATE TABLE events (id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, sha1 TEXT, photos_uuid TEXT,
                         detail TEXT);
    CREATE INDEX events_kind ON events (kind, at);
    """,
]
EXACT = ("guid", "sha1", "fingerprint", "imported")
OPEN = ("tried", "staged")  # outbox rows still in progress; done, refused and cancelled rows end an episode


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)  # autocommit unless inside tx()
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    def _migrate(self) -> None:
        has_meta = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
        done = int(self.get("schema") or 0) if has_meta else 0
        for n, sql in enumerate(MIGRATIONS[done:], start=done + 1):
            self.db.executescript("BEGIN;" + sql + f"INSERT OR REPLACE INTO meta VALUES ('schema', '{n}'); COMMIT;")

    def q(self, sql: str, *args):
        return self.db.execute(sql, args)

    @contextmanager
    def tx(self, keep: bool):
        """One transaction: committed when keep (a real run), rolled back otherwise (a dry run) or on an error."""
        self.q("BEGIN")
        try:
            yield
        except BaseException:
            self.q("ROLLBACK")
            raise
        self.q("COMMIT" if keep else "ROLLBACK")

    # meta
    def get(self, key: str) -> str | None:
        row = self.q("SELECT value FROM meta WHERE key=?", key).fetchone()
        return row[0] if row else None

    def put(self, key: str, value) -> None:
        self.q("INSERT OR REPLACE INTO meta VALUES (?, ?)", key, str(value))

    def drop(self, key: str) -> None:
        self.q("DELETE FROM meta WHERE key=?", key)

    # caches (written outside the run's transaction: a dry run keeps them)
    def cached_sha1(self, uuid: str, path: str, size: int, mtime: float) -> str | None:
        row = self.q("SELECT sha1 FROM photos_index WHERE photos_uuid=? AND path=? AND size=? AND mtime=?",
                     uuid, path, size, mtime).fetchone()
        return row[0] if row else None

    def cache_sha1(self, uuid: str, path: str, size: int, mtime: float, sha1: str) -> None:
        self.q("INSERT OR REPLACE INTO photos_index VALUES (?,?,?,?,?)", uuid, sha1, path, size, mtime)

    def icloud_ids(self) -> dict[str, str | None]:
        return {r[0]: r[1] for r in self.q("SELECT immich_id, icloud_id FROM icloud_ids")}

    def cache_icloud_id(self, immich_id: str, raw: str | None, now: datetime) -> None:
        self.q("INSERT OR REPLACE INTO icloud_ids VALUES (?,?,?)", immich_id, raw, iso(now))

    # contents and holders
    def contents(self) -> dict[str, sqlite3.Row]:
        return {r["sha1"]: r for r in self.q("SELECT * FROM contents")}

    def upsert_content(self, sha1: str, name: str, taken_at: datetime, kind: str, now: datetime) -> None:
        self.q("""INSERT INTO contents (sha1, name, taken_at, kind, first_seen, last_seen) VALUES (?,?,?,?,?,?)
                  ON CONFLICT (sha1) DO UPDATE SET last_seen=excluded.last_seen""",
               sha1, name, iso(taken_at), kind, iso(now), iso(now))

    def set_content(self, sha1: str, state: str, since: str | None, reason: str | None, approval: bool) -> str:
        """Returns the previous state."""
        prev = self.q("SELECT state FROM contents WHERE sha1=?", sha1).fetchone()
        self.q("UPDATE contents SET state=?, gone_since=?, gone_reason=?, needs_approval=? WHERE sha1=?",
               state, since, reason, int(approval), sha1)
        return prev[0] if prev else ""

    def holders(self) -> dict[str, sqlite3.Row]:
        return {r["immich_id"]: r for r in self.q("SELECT * FROM holders")}

    def set_holder(self, immich_id: str, owner_id: str, sha1: str, state: str, reason: str | None,
                   now: datetime) -> bool:
        """Insert or move a holder to a state; `since` is kept while the state stays. True when it newly left
        present/unknown (a deletion signal: counted by the mass-gone hold)."""
        row = self.q("SELECT state, since FROM holders WHERE immich_id=?", immich_id).fetchone()
        if row is None:
            self.q("INSERT INTO holders (immich_id, owner_id, sha1, state, since, reason) VALUES (?,?,?,?,?,?)",
                   immich_id, owner_id, sha1, state, None if state in ("present", "unknown") else iso(now), reason)
            return False
        if row["state"] == state:
            self.q("UPDATE holders SET sha1=?, reason=? WHERE immich_id=?", sha1, reason, immich_id)
            return False
        gone = state in ("trashed", "vanished")
        self.q("UPDATE holders SET sha1=?, state=?, reason=?, since=?, approved=CASE WHEN ? THEN approved ELSE 0 END "
               "WHERE immich_id=?", sha1, state, reason, iso(now) if gone else None, int(gone), immich_id)
        return gone and row["state"] in ("present", "unknown")

    def approve_vanished(self, sha1s: list[str] | None) -> int:
        if sha1s is None:
            return self.q("UPDATE holders SET approved=1 WHERE state='vanished' AND approved=0").rowcount
        marks = ",".join("?" * len(sha1s))
        return self.q(f"UPDATE holders SET approved=1 WHERE state='vanished' AND sha1 IN ({marks})", *sha1s).rowcount

    def forget_owner(self, owner_id: str) -> int:
        return self.q("DELETE FROM holders WHERE owner_id=?", owner_id).rowcount

    # links
    def links(self) -> list[sqlite3.Row]:
        return list(self.q("SELECT * FROM links"))

    def link(self, sha1: str, uuid: str, how: str, now: datetime, cloud_guid: str | None = None,
             shared: bool | None = None, state: str = "present") -> bool:
        """A new link; an existing one is never overwritten (its state is history: a tombstone must survive)."""
        return self.q("""INSERT INTO links (sha1, photos_uuid, how, linked_at, cloud_guid, in_shared_library,
                         photos_state, missing_since) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                      sha1, uuid, how, iso(now), cloud_guid, None if shared is None else int(shared), state,
                      iso(now) if state != "present" else None).rowcount > 0

    def upgrade_link(self, sha1: str, uuid: str, how: str) -> bool:
        """A probable or Recently Deleted link proven exact (the item is live and matches): it may be deleted now."""
        return self.q("UPDATE links SET how=? WHERE sha1=? AND photos_uuid=? AND how IN ('probable','trash')",
                      how, sha1, uuid).rowcount > 0

    def update_link_info(self, uuid: str, cloud_guid: str | None, shared: bool | None) -> None:
        self.q("UPDATE links SET cloud_guid=COALESCE(?, cloud_guid), in_shared_library=COALESCE(?, in_shared_library) "
               "WHERE photos_uuid=?", cloud_guid, None if shared is None else int(shared), uuid)

    def set_link_state(self, sha1: str, uuid: str, state: str, now: datetime) -> None:
        self.q("UPDATE links SET photos_state=?, missing_since=CASE WHEN ? IN ('missing','deleted_by_job') "
               "THEN ? ELSE NULL END WHERE sha1=? AND photos_uuid=?", state, state, iso(now), sha1, uuid)

    def rebind(self, old_uuid: str, new_uuid: str) -> None:
        self.q("UPDATE links SET photos_uuid=? WHERE photos_uuid=?", new_uuid, old_uuid)

    # import failures
    def failures(self) -> dict[str, sqlite3.Row]:
        return {r["sha1"]: r for r in self.q("SELECT * FROM failures")}

    def failed(self, sha1: str, error: str, now: datetime) -> None:
        self.q("""INSERT INTO failures VALUES (?, 1, ?, ?) ON CONFLICT (sha1) DO UPDATE SET attempts=attempts+1,
                  error=excluded.error, at=excluded.at""", sha1, error[:300], iso(now))

    def clear_failure(self, sha1: str) -> None:
        self.q("DELETE FROM failures WHERE sha1=?", sha1)

    # outbox: written before the change, so after a crash a row is checked, never blindly resent
    def outbox_open(self, kind: str, state: str | None = None) -> list[sqlite3.Row]:
        states = (state,) if state else OPEN
        marks = ",".join("?" * len(states))
        return list(self.q(f"SELECT * FROM outbox WHERE kind=? AND state IN ({marks}) ORDER BY id", kind, *states))

    def outbox_start(self, kind: str, state: str, now: datetime, sha1: str | None = None,
                     uuid: str | None = None) -> int:
        """A new row for a new episode; an open row for the same thing is reused (a retry of the same episode)."""
        prev = self.q(f"SELECT id FROM outbox WHERE kind=? AND state IN {OPEN} AND IFNULL(sha1,'')=IFNULL(?,'') "
                      "AND IFNULL(photos_uuid,'')=IFNULL(?,'')", kind, sha1, uuid).fetchone()
        if prev:
            self.q("UPDATE outbox SET state=?, attempts=attempts+1, tried_at=? WHERE id=?", state, iso(now), prev[0])
            return prev[0]
        return self.q("INSERT INTO outbox (kind, sha1, photos_uuid, state, first_at, tried_at) VALUES (?,?,?,?,?,?)",
                      kind, sha1, uuid, state, iso(now), iso(now)).lastrowid

    def outbox_end(self, row_id: int, state: str, now: datetime, error: str | None = None,
                   uuid: str | None = None) -> None:
        self.q("UPDATE outbox SET state=?, done_at=?, error=?, photos_uuid=COALESCE(?, photos_uuid) WHERE id=?",
               state, iso(now), error, uuid, row_id)

    def ended_since(self, kind: str, state: str, since: datetime) -> list[sqlite3.Row]:
        return list(self.q("SELECT * FROM outbox WHERE kind=? AND state=? AND done_at>=?", kind, state, iso(since)))

    def started_since(self, kind: str, since: datetime) -> int:
        """Episodes started since then, whatever became of them: the budget a stale listing can't reset."""
        return self.q("SELECT COUNT(*) FROM outbox WHERE kind=? AND first_at>=?", kind, iso(since)).fetchone()[0]

    # events
    def event(self, kind: str, now: datetime, sha1: str | None = None, uuid: str | None = None, detail: str = "") -> None:
        self.q("INSERT INTO events (at, kind, sha1, photos_uuid, detail) VALUES (?,?,?,?,?)",
               iso(now), kind, sha1, uuid, detail)

    def events_since(self, kind: str, since: datetime) -> int:
        return self.q("SELECT COUNT(*) FROM events WHERE kind=? AND at>=?", kind, iso(since)).fetchone()[0]

    def summary(self, now: datetime) -> dict:
        one = lambda sql, *a: self.q(sql, *a).fetchone()[0]  # noqa: E731
        return {
            "contents_present": one("SELECT COUNT(*) FROM contents WHERE state='present'"),
            "contents_gone": one("SELECT COUNT(*) FROM contents WHERE state='gone'"),
            "linked": one("SELECT COUNT(DISTINCT sha1) FROM links WHERE photos_state='present' AND how IN "
                          "('guid','sha1','fingerprint','imported')"),
            "imported_by_this_job": one("SELECT COUNT(*) FROM links WHERE how='imported'"),
            "deleted_in_icloud_never_reimported": one("SELECT COUNT(DISTINCT sha1) FROM links "
                                                      "WHERE photos_state='missing'"),
            "deleted_by_you_from_the_album": one("SELECT COUNT(*) FROM links WHERE photos_state='deleted_by_job'"),
            "restored_by_you_kept": one("SELECT COUNT(*) FROM links WHERE photos_state='kept'"),
            "staged_for_deletion": one("SELECT COUNT(*) FROM outbox WHERE kind='delete' AND state='staged'"),
            "staged_last_24h": self.started_since("delete", now - timedelta(hours=24)),
            "deletion_hold": self.get("hold"),
            "backlog_approved": self.get("backlog_approved") == "1",
            "first_real_run": self.get("baseline_at"),
            "this_mac": self.get("host"),
        }
