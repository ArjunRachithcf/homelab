"""icloud-push (icloud-push/, README.md there): the run logic against a fake Immich (two accounts that share with each
other) and a fake Photos library with albums, and the Immich client against a local HTTP server. Each safety rule in
icloud_push/sync.py has tests here; the README's Phase 0 covers what only the real Mac can show."""
import base64
import hashlib
import http.server
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "icloud-push"))
from icloud_push import cli  # noqa: E402
from icloud_push.config import Account, Config, resolve_apply  # noqa: E402
from icloud_push.immich import Immich, ImmichError  # noqa: E402
from icloud_push.model import Asset, ICloudId, PhotosItem  # noqa: E402
from icloud_push.state import MIGRATIONS, State  # noqa: E402
from icloud_push.sync import rebind, run  # noqa: E402

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
H, D = timedelta(hours=1), timedelta(days=1)
ALEX, SAM, OTHER = (f"00000000-0000-4000-8000-00000000000{i}" for i in (1, 2, 3))
ALBUM_IN, ALBUM_DEL = "From Immich", "Deleted in Immich"


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012x}"  # made-up UUIDs only (test_public_tree)


def sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def guid(n: int) -> str:
    return uid(10_000 + n).upper()


def fingerprint(content: bytes) -> str:
    return base64.b64encode(hashlib.sha1(b"fp" + content).digest()).decode()


class World:
    """Immich's database: what every key sees. Nothing here can be changed through the clients."""
    def __init__(self):
        self.assets: dict[str, Asset] = {}
        self.bytes: dict[str, bytes] = {}
        self.icloud: dict[str, str | None] = {}
        self.gone: set[str] = set()
        self.fail = self.fail_get = None
        self.fail_icloud: set[str] = set()
        self.gets = 0

    def add(self, n, content: bytes, owner=ALEX, name=None, taken=NOW - 30 * D, uploaded=NOW - 7 * D,
            visibility="timeline", kind="photo", live=None, icloud: int | bool | None = True, offline=False) -> Asset:
        a = Asset(id=uid(n), owner_id=owner, sha1=sha1(content), name=name or f"IMG_{n:04d}.HEIC", taken_at=taken,
                  uploaded_at=uploaded, kind=kind, visibility=visibility, trashed=False, offline=offline,
                  live_video_id=live)
        self.assets[a.id], self.bytes[a.id] = a, content
        g = n if icloud is True else icloud
        self.icloud[a.id] = f"{guid(g)}:001:{fingerprint(content)}" if g else None
        return a

    def set(self, a: Asset, **kw) -> None:
        self.assets[a.id] = replace(self.assets[a.id], **kw)

    def trash(self, *assets) -> None:
        for a in assets:
            self.set(a, trashed=True)

    def restore(self, *assets) -> None:
        for a in assets:
            self.set(a, trashed=False)
            self.gone.discard(a.id)

    def vanish(self, *assets) -> None:
        self.gone.update(a.id for a in assets)


class FakeImmich:
    """One key's view: partner sharing lists the other account's assets too, and trashed ones."""
    def __init__(self, world: World, owner: str, name: str, account: str):
        self.w, self.owner, self.name, self.account = world, owner, name, account
        self.server_time = None

    def me(self):
        if self.w.fail:
            raise ImmichError(self.w.fail)
        return {"id": self.owner, "name": self.name}

    def assets(self):
        if self.w.fail:
            raise ImmichError(self.w.fail)
        return [replace(a, account=self.account) for i, a in self.w.assets.items()
                if i not in self.w.gone and a.visibility in ("timeline", "archive")]

    def asset(self, asset_id):
        self.w.gets += 1
        if self.w.fail_get:
            raise ImmichError(self.w.fail_get)
        a = self.w.assets.get(asset_id)
        if a is None or asset_id in self.w.gone or a.visibility == "locked":
            return None
        return replace(a, account=self.account)

    def icloud_id(self, asset_id):
        if asset_id in self.w.fail_icloud:
            raise ImmichError("timeout")
        return self.w.icloud.get(asset_id)

    def download(self, asset_id, dest: Path, expect: str):
        assert sha1(self.w.bytes[asset_id]) == expect
        dest.write_bytes(self.w.bytes[asset_id])


class FakePhotos:
    """The Photos library, plus what you do on your iPhone (delete the album, restore, move to the Shared Library)."""
    def __init__(self, folder: Path):
        self.folder = folder
        self.live: dict[str, PhotosItem] = {}
        self.trash: dict[str, PhotosItem] = {}
        self.albums: dict[str, list[str]] = {}
        self.imports: list = []
        self.import_status = "imported"
        self.unreadable = False
        self.n = 50_000

    def add(self, content=None, name="IMG_0001.HEIC", taken=NOW - 30 * D, kind="photo", cloud_guid=None,
            fp=None, shared=True, local=True) -> PhotosItem:
        self.n += 1
        path = None
        if local and content is not None:
            path = self.folder / f"{self.n}-{name}"
            path.write_bytes(content)
        it = PhotosItem(uuid=uid(self.n), name=name, taken_at=taken, kind=kind, original=path,
                        in_shared_library=shared, cloud_guid=cloud_guid, fingerprint=fp)
        self.live[it.uuid] = it
        return it

    def items(self):
        if self.unreadable:
            raise RuntimeError("library locked")
        return list(self.live.values())

    def trashed(self):
        return [replace(i, trashed=True) for i in self.trash.values()]

    def import_files(self, groups, album):
        self.imports.append((album, [[(p.name, p.stat().st_mtime) for p in g] for g in groups]))
        out = []
        for g in groups:
            if self.import_status != "imported":
                out.append((self.import_status, None, "refused"))
                continue
            it = self.add(g[0].read_bytes(), name=g[0].name, shared=False)
            self.albums.setdefault(album, []).append(it.uuid)
            out.append(("imported", it.uuid, ""))
        return out

    def album_members(self, album):
        return None if album not in self.albums else set(self.albums[album])

    def album_add(self, album, uuids):
        members = self.albums.setdefault(album, [])
        members += [u for u in uuids if u not in members]

    def album_remove(self, album, uuids):
        self.albums[album] = [u for u in self.albums.get(album, []) if u not in uuids]

    # you, on your iPhone
    def delete(self, uuid):
        self.trash[uuid] = self.live.pop(uuid)
        for members in self.albums.values():
            if uuid in members:
                members.remove(uuid)

    def delete_album(self, album):
        for u in list(self.albums.get(album, [])):
            self.delete(u)

    def restore(self, uuid):
        self.live[uuid] = self.trash.pop(uuid)

    def expire(self, uuid):
        self.trash.pop(uuid)

    def move_album_to_shared(self, album):
        for u in self.albums.get(album, []):
            self.live[u] = replace(self.live[u], in_shared_library=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "lib").mkdir()
        self.cfg = Config(immich_url="https://photos.example.org", state_dir=self.tmp / "state",
                          accounts=[Account("alex", "immich-alex"), Account("sam", "immich-sam")])
        self.cfg.settle_after_gap_hours = 10**6  # gaps between test runs are days; the settle test sets its own
        self.w = World()
        self.clients = {"alex": FakeImmich(self.w, ALEX, "Alex", "alex"), "sam": FakeImmich(self.w, SAM, "Sam", "sam")}
        self.ph = FakePhotos(self.tmp / "lib")
        self.st = State(self.tmp / "state" / "state.sqlite")
        for n in range(500, 530):  # 30 photos each already in iCloud, originals not on this Mac (Optimize Storage)
            self.pair(n, owner=ALEX, local=False)
            self.pair(n + 100, owner=SAM, local=False)

    def tearDown(self):
        self.st.db.close()
        shutil.rmtree(self.tmp)

    def go(self, apply=True, at=NOW, host="mac-1", env="env-1"):
        return run(self.cfg, self.clients, self.ph, self.st, at, apply, host, env)

    def pair(self, n, content=None, owner=ALEX, local=True, **kw):
        """An Immich asset and its iCloud item (same GUID and fingerprint, as the iPhone app records them)."""
        content = content or f"photo {n}".encode()
        a = self.w.add(n, content, owner=owner, **kw)
        it = self.ph.add(content if local else None, name=a.name, taken=a.taken_at, kind=a.kind, cloud_guid=guid(n),
                         fp=fingerprint(content), local=local)
        return a, it

    def both(self, n, content=None):
        """One photo in both accounts (as Shared Library photos are) and once in iCloud."""
        content = content or f"shared {n}".encode()
        a, it = self.pair(n, content)
        b = self.w.add(n + 1, content, owner=SAM, icloud=n)
        return a, b, it

    def approve_backlog(self):
        self.st.put("backlog_approved", 1)

    def links(self, **where):
        rows = [dict(r) for r in self.st.links()]
        return [r for r in rows if all(r[k] == v for k, v in where.items())]


class Matching(Base):
    def test_the_icloud_id_links_without_any_original_on_this_mac(self):
        rep = self.go()
        self.assertEqual(rep.counts["linked_new"], 60)
        self.assertEqual(len(self.links(how="guid")), 60)
        self.assertEqual((self.ph.imports, rep.counts["backlog"]), ([], 0))

    def test_the_fingerprint_links_when_the_guid_differs(self):
        a = self.w.add(1, b"x")
        self.ph.add(None, name=a.name, cloud_guid=guid(999), fp=fingerprint(b"x"), local=False)
        self.go()
        self.assertEqual([r["how"] for r in self.links(sha1=a.sha1)], ["fingerprint"])

    def test_without_an_icloud_id_the_sha1_of_a_local_original_links(self):
        a = self.w.add(1, b"a web upload", icloud=False)
        self.ph.add(b"a web upload", name="other.jpg")
        self.go()
        self.assertEqual([r["how"] for r in self.links(sha1=a.sha1)], ["sha1"])

    def test_one_content_in_both_accounts_is_one_photo(self):
        a = self.w.add(1, b"same", owner=ALEX)
        self.w.add(2, b"same", owner=SAM, icloud=1)
        rep = self.go(apply=False)
        self.assertEqual(rep.counts["backlog"], 1)
        self.assertEqual(rep.lists["backlog"][0]["accounts"], "alex,sam")
        self.go()
        self.approve_backlog()
        self.go(at=NOW + H)
        self.assertEqual(len(self.ph.imports), 1)
        self.assertEqual(len(self.links(sha1=a.sha1, how="imported")), 1)

    def test_the_backlog_waits_for_approval_then_a_live_photo_comes_with_its_motion_part(self):
        motion = self.w.add(90, b"motion", name="IMG_0090_3.MOV", kind="video", visibility="hidden", icloud=False)
        still = self.w.add(91, b"still", name="IMG_0091.HEIC", live=motion.id)
        self.assertEqual(self.go(apply=False).counts["backlog"], 1)
        rep = self.go()
        self.assertEqual((self.ph.imports, rep.counts["backlog_alex"]), ([], 1))
        self.approve_backlog()
        rep = self.go(at=NOW + H)
        self.assertEqual(rep.counts["imported"], 1)
        album, groups = self.ph.imports[0]
        self.assertEqual(album, ALBUM_IN)
        self.assertEqual([n for n, _ in groups[0]], ["IMG_0091.HEIC", "IMG_0091.MOV"])  # the still's stem
        self.assertEqual({t for _, t in groups[0]}, {still.taken_at.timestamp()})        # dated like the photo
        uuid = self.links(sha1=still.sha1, how="imported")[0]["photos_uuid"]
        self.assertEqual(self.ph.albums[ALBUM_IN], [uuid])
        self.ph.move_album_to_shared(ALBUM_IN)
        rep = self.go(at=NOW + 2 * H)
        self.assertEqual((self.ph.albums[ALBUM_IN], rep.counts["moved_to_shared"], len(self.ph.imports)), ([], 1, 1))

    def test_an_import_not_moved_is_a_reminder_then_a_problem(self):
        self.w.add(1, b"x")
        self.go()
        self.approve_backlog()
        self.go(at=NOW + H)
        rep = self.go(at=NOW + 2 * H)
        self.assertTrue(rep.healthy, rep.problems)
        self.assertTrue(any(ALBUM_IN in n for n in rep.notes))
        rep = self.go(at=NOW + 4 * D)
        self.assertTrue(any(ALBUM_IN in p for p in rep.problems))

    def test_a_phone_upload_after_the_first_real_run_is_never_imported(self):
        self.go()
        self.approve_backlog()
        self.w.add(1, b"new on the phone", uploaded=NOW + H)
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual((rep.counts["unresolved"], self.ph.imports), (1, []))

    def test_a_new_upload_from_elsewhere_is_imported_once_old_enough(self):
        self.go()
        self.w.add(1, b"a web upload", uploaded=NOW + H, icloud=False)
        self.assertEqual(self.go(at=NOW + 2 * H).counts["too_young"], 1)
        self.assertEqual(self.go(at=NOW + 3 * D).counts["imported"], 1)

    def test_recently_deleted_is_never_imported_even_after_it_expires(self):
        a, it = self.pair(1)
        self.ph.delete(it.uuid)
        rep = self.go()
        self.assertEqual(rep.counts["in_recently_deleted"], 1)
        self.approve_backlog()
        self.ph.expire(it.uuid)
        rep = self.go(at=NOW + 31 * D)
        self.assertEqual((self.ph.imports, rep.counts["deleted_in_icloud"]), ([], 1))

    def test_an_edited_photo_is_a_probable_match_never_imported_nor_deleted(self):
        a = self.w.add(1, b"edited export", name="IMG_0001.jpeg", icloud=False)
        it = self.ph.add(None, name="IMG_0001.HEIC", taken=a.taken_at, local=False)
        self.assertEqual(self.go().counts["probable"], 1)
        self.approve_backlog()
        self.w.trash(a)
        self.go(at=NOW + 2 * D)
        self.assertEqual((self.ph.albums.get(ALBUM_DEL, []), self.ph.imports), ([], []))
        self.ph.delete(it.uuid)
        self.w.restore(a)
        self.assertEqual(self.go(at=NOW + 3 * D).counts["deleted_in_icloud"], 1)
        self.assertEqual(self.ph.imports, [])

    def test_deleted_in_icloud_after_linking_is_never_imported_again(self):
        a, it = self.pair(1)
        self.go()
        self.ph.delete(it.uuid)
        self.ph.expire(it.uuid)
        self.approve_backlog()
        rep = self.go(at=NOW + D)
        self.assertEqual((rep.counts["deleted_in_icloud"], self.ph.imports), (1, []))

    def test_archive_keeps_the_icloud_copy_and_brings_none(self):
        a, it = self.pair(1)
        self.w.add(2, b"archived, not in iCloud", visibility="archive")
        self.go()
        self.approve_backlog()
        self.w.set(a, visibility="archive")
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual((rep.counts["delete_staged"], rep.counts["archived_only"], self.ph.imports), (0, 1, []))
        self.assertEqual(self.ph.albums.get(ALBUM_DEL, []), [])

    def test_other_users_trashed_and_locked_assets_are_never_imported(self):
        self.w.add(1, b"a partner's, not configured", owner=OTHER)
        self.w.add(2, b"locked", visibility="locked")
        t = self.w.add(3, b"in the trash")
        self.w.trash(t)
        self.go()
        self.approve_backlog()
        rep = self.go(at=NOW + H)
        self.assertEqual((self.ph.imports, rep.counts["backlog"]), ([], 0))
        self.assertNotIn(uid(1), self.st.holders())

    def test_failing_imports_are_set_aside_and_do_not_block_the_rest(self):
        self.w.add(1, b"x")
        self.go()
        self.approve_backlog()
        self.ph.import_status = "error"
        for i in range(3):
            self.go(at=NOW + (i + 1) * H)
        rep = self.go(at=NOW + 5 * H)
        self.assertEqual((rep.counts["set_aside"], len(self.ph.imports)), (1, 3))
        self.ph.import_status = "imported"
        self.w.add(2, b"y", uploaded=NOW + 6 * H, icloud=False)
        self.assertEqual(self.go(at=NOW + 4 * D).counts["imported"], 1)

    def test_photos_saying_duplicate_counts_as_a_failure(self):
        self.w.add(1, b"x")
        self.go()
        self.approve_backlog()
        self.ph.import_status = "duplicate"
        rep = self.go(at=NOW + H)
        self.assertEqual((rep.counts["import_failed"], self.st.failures()[sha1(b"x")]["attempts"]), (1, 1))

    def test_after_a_gap_photos_catches_up_before_any_import(self):
        self.cfg.settle_after_gap_hours, self.cfg.settle_hours = 2, 6
        self.w.add(1, b"x")
        self.go()
        self.approve_backlog()
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual(self.ph.imports, [])
        self.assertTrue(any("catch" in n for n in rep.notes))
        for h in range(1, 6):  # runs every hour from now on: within the settle time, nothing yet
            self.assertEqual(self.go(at=NOW + 3 * D + h * H).counts["imported"], 0)
        self.assertEqual(self.go(at=NOW + 3 * D + 6.5 * H).counts["imported"], 1)

    def test_imports_per_run_and_per_day(self):
        self.cfg.import_limit, self.cfg.import_per_day = 2, 3
        for n in range(1, 6):
            self.w.add(n, f"x{n}".encode())
        self.go()
        self.approve_backlog()
        self.assertEqual(self.go(at=NOW + H).counts["imported"], 2)
        self.assertEqual(self.go(at=NOW + 2 * H).counts["imported"], 1)
        self.assertEqual(self.go(at=NOW + 3 * H).counts["imported"], 0)
        self.assertEqual(self.go(at=NOW + 26 * H).counts["imported"], 2)

    def test_an_interrupted_import_is_found_or_failed_never_repeated_blindly(self):
        a = self.w.add(1, b"made it")
        b = self.w.add(2, b"lost")
        self.go()
        self.ph.add(b"made it", name="x.heic", shared=False)  # imported just before a crash
        self.st.outbox_start("import", "tried", NOW, sha1=a.sha1)
        self.st.outbox_start("import", "tried", NOW, sha1=b.sha1)
        self.go(at=NOW + H)
        self.assertEqual(len(self.links(sha1=a.sha1, how="imported")), 1)
        self.assertEqual(self.st.failures()[b.sha1]["attempts"], 1)


class Deletions(Base):
    def linked_both(self, n=1):
        a, b, it = self.both(n)
        self.go(at=NOW - 2 * D)
        return a, b, it

    def test_gone_from_both_accounts_is_staged_after_the_grace_period_and_you_delete_it(self):
        a, b, it = self.linked_both()
        self.w.trash(a, b)
        rep = self.go()
        self.assertEqual(rep.counts["deleting_soon"], 1)
        self.assertEqual(self.go(at=NOW + 23 * H).counts["delete_staged"], 0)
        rep = self.go(at=NOW + 25 * H)
        self.assertEqual((rep.counts["delete_staged"], self.ph.albums[ALBUM_DEL]), (1, [it.uuid]))
        self.assertIn(it.uuid, self.ph.live)  # the job never deletes
        self.ph.delete_album(ALBUM_DEL)
        rep = self.go(at=NOW + 26 * H)
        self.assertEqual(rep.counts["deleted"], 1)
        self.assertEqual(self.links(photos_uuid=it.uuid)[0]["photos_state"], "deleted_by_job")

    def test_gone_from_one_account_only_is_never_staged(self):
        a, b, it = self.linked_both()
        self.w.trash(a)
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual((rep.counts["delete_staged"], self.ph.albums.get(ALBUM_DEL, [])), (0, []))

    def test_restored_in_immich_within_the_grace_or_after_staging_cancels(self):
        a, b, it = self.linked_both()
        self.w.trash(a, b)
        self.go()
        self.go(at=NOW + 25 * H)
        self.assertEqual(self.ph.albums[ALBUM_DEL], [it.uuid])
        self.w.restore(b)
        self.go(at=NOW + 26 * H)
        self.assertEqual(self.ph.albums[ALBUM_DEL], [])
        self.assertEqual(self.st.q("SELECT state FROM outbox WHERE kind='delete'").fetchone()[0], "cancelled")

    def test_back_in_immich_after_you_deleted_it_asks_for_a_restore_then_reimports_after_30_days(self):
        a, b, it = self.linked_both()
        self.w.trash(a, b)
        self.go()
        self.go(at=NOW + 25 * H)
        self.ph.delete_album(ALBUM_DEL)
        self.go(at=NOW + 26 * H)
        self.w.restore(a)
        rep = self.go(at=NOW + 27 * H)
        self.assertEqual(rep.counts["restore_in_icloud"], 1)
        self.assertTrue(any("Recently Deleted" in p for p in rep.problems))
        self.ph.expire(it.uuid)
        rep = self.go(at=NOW + 32 * D)
        self.assertEqual(rep.counts["imported"], 1)  # no backlog approval needed: it was in iCloud before

    def test_restored_in_icloud_while_gone_from_immich_is_kept_for_good(self):
        a, b, it = self.linked_both()
        self.w.trash(a, b)
        self.go()
        self.go(at=NOW + 25 * H)
        self.ph.delete_album(ALBUM_DEL)
        self.go(at=NOW + 26 * H)
        self.ph.restore(it.uuid)
        self.go(at=NOW + 27 * H)
        rep = self.go(at=NOW + 5 * D)
        self.assertEqual(self.links(photos_uuid=it.uuid)[0]["photos_state"], "kept")
        self.assertEqual((rep.counts["delete_staged"], self.ph.albums[ALBUM_DEL]), (0, []))

    def test_deleted_in_icloud_first_then_in_immich_stages_nothing(self):
        a, b, it = self.linked_both()
        self.ph.delete(it.uuid)
        self.go(at=NOW - D)
        self.w.trash(a, b)
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual((rep.counts["delete_staged"], self.ph.albums.get(ALBUM_DEL, [])), (0, []))

    def test_gone_without_the_trash_needs_your_approval(self):
        a, b, it = self.linked_both()
        self.w.vanish(a, b)
        self.go()
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual((rep.counts["vanished_needs_approval"], rep.counts["delete_staged"]), (1, 0))
        self.assertEqual(self.st.approve_vanished(None), 2)
        self.go(at=NOW + 3 * D + H)
        self.assertEqual(self.ph.albums[ALBUM_DEL], [it.uuid])

    def test_only_due_items_stay_in_the_deletion_album(self):
        stranger = next(iter(self.ph.live))
        self.ph.albums[ALBUM_DEL] = [stranger]
        rep = self.go()
        self.assertEqual(self.ph.albums[ALBUM_DEL], [])
        self.assertTrue(any("not due" in p for p in rep.problems))

    def test_staging_limits_per_day_and_cancels_still_count(self):
        self.cfg.delete_per_day = 2
        pairs = [self.pair(n) for n in range(1, 6)]
        self.go(at=NOW - 2 * D)
        self.w.trash(*[a for a, _ in pairs])
        self.go()
        rep = self.go(at=NOW + 25 * H)
        self.assertEqual((rep.counts["delete_staged"], rep.counts["delete_held"]), (2, 3))
        staged = set(self.ph.albums[ALBUM_DEL])
        self.w.restore(*[a for a, it in pairs if it.uuid in staged])
        rep = self.go(at=NOW + 26 * H)
        self.assertEqual((len(self.ph.albums[ALBUM_DEL]), rep.counts["delete_held"]), (0, 3))
        self.go(at=NOW + 50 * H)
        self.assertEqual(len(self.ph.albums[ALBUM_DEL]), 2)

    def test_a_30_day_cap_on_staging(self):
        self.cfg.delete_per_30_days = 1
        pairs = [self.pair(n) for n in range(1, 4)]
        self.go(at=NOW - 2 * D)
        self.w.trash(*[a for a, _ in pairs])
        self.go()
        self.go(at=NOW + 25 * H)
        self.assertEqual(self.go(at=NOW + 5 * D).counts["delete_staged"], 1)

    def test_many_deletions_at_once_hold_until_acknowledged(self):
        self.cfg.mass_gone_limit = 3
        pairs = [self.pair(n) for n in range(1, 6)]
        self.go(at=NOW - 2 * D)
        self.w.trash(*[a for a, _ in pairs])
        self.go()
        self.assertTrue(self.st.get("hold"))
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual((self.ph.albums.get(ALBUM_DEL, []), rep.healthy), ([], False))
        self.st.drop("hold")
        self.st.put("hold_acked_at", (NOW + 3 * D).isoformat())
        self.go(at=NOW + 3 * D + H)
        self.assertEqual((len(self.ph.albums[ALBUM_DEL]), self.st.get("hold")), (5, None))

    def test_many_disappearing_from_the_listing_hold_without_asking_each(self):
        self.go()
        self.w.vanish(*[a for i, a in enumerate(self.w.assets.values()) if i < 25])
        self.cfg.min_listing_ratio = 0.5
        gets = self.w.gets
        self.go(at=NOW + H)
        self.assertTrue(self.st.get("hold"))
        self.assertEqual(self.w.gets, gets)

    def test_an_immich_error_while_checking_counts_as_unknown_not_deleted(self):
        a, b, it = self.linked_both()
        self.w.vanish(a, b)
        self.w.fail_get = "timeout"
        rep = self.go(at=NOW + 3 * D)
        self.assertTrue(any("unknown" in p for p in rep.problems))
        self.assertEqual(self.st.contents()[a.sha1]["state"], "present")

    def test_every_exact_twin_in_icloud_is_staged(self):
        a, it = self.pair(1, content=b"twice in iCloud")
        twin = self.ph.add(b"twice in iCloud", name="copy.heic")
        self.go(at=NOW - 2 * D)
        self.w.trash(a)
        self.go()
        self.go(at=NOW + 25 * H)
        self.assertEqual(sorted(self.ph.albums[ALBUM_DEL]), sorted([it.uuid, twin.uuid]))

    def test_an_item_that_holds_another_photo_still_in_immich_is_held(self):
        a, it = self.pair(1, content=b"one")
        self.w.add(2, b"two", icloud=1)  # its iCloud ID points at the same item
        self.go(at=NOW - 2 * D)
        self.w.trash(a)
        self.go()
        rep = self.go(at=NOW + 25 * H)
        self.assertEqual((rep.counts["delete_held"], self.ph.albums.get(ALBUM_DEL, [])), (1, []))

    def test_deletions_off_stages_nothing(self):
        self.cfg.deletions = False
        a, b, it = self.linked_both()
        self.w.trash(a, b)
        self.go()
        self.go(at=NOW + 25 * H)
        self.assertEqual(self.ph.albums.get(ALBUM_DEL, []), [])

    def test_an_album_waiting_too_long_fails_the_health_check(self):
        a, b, it = self.linked_both()
        self.w.trash(a, b)
        self.go()
        self.assertTrue(self.go(at=NOW + 25 * H).healthy)
        self.assertFalse(self.go(at=NOW + 5 * D).healthy)


class Guards(Base):
    def unchanged(self):
        return (list(self.ph.imports), dict(self.ph.albums), self.st.summary(NOW)["linked"])

    def test_an_empty_or_shrunken_listing_stops_everything(self):
        self.go()
        before = self.unchanged()
        self.w.vanish(*list(self.w.assets.values())[:20])
        rep = self.go(at=NOW + H)
        self.assertTrue(rep.guards)
        self.assertEqual(self.unchanged(), before)

    def test_a_first_run_with_an_empty_listing_stops(self):
        self.w.gone = set(self.w.assets)
        self.assertTrue(self.go().guards)

    def test_an_unreadable_or_shrunken_photos_library_stops_everything(self):
        self.go()
        self.ph.unreadable = True
        self.assertTrue(self.go(at=NOW + H).guards)
        self.ph.unreadable = False
        for u in list(self.ph.live)[:20]:
            self.ph.live.pop(u)
        self.assertTrue(self.go(at=NOW + 2 * H).guards)
        self.assertEqual(self.links(photos_state="missing"), [])

    def test_immich_errors_stop_everything(self):
        self.w.fail = "connection refused"
        self.assertEqual(self.go().guards, ["Immich (alex): connection refused"])

    def test_a_key_of_another_user_stops_everything(self):
        self.go()
        self.clients["sam"].owner = OTHER
        self.assertIn("another Immich user", self.go(at=NOW + H).guards[0])
        self.clients["sam"].owner = ALEX
        st2 = State(self.tmp / "other.sqlite")
        self.assertIn("same Immich user", run(self.cfg, self.clients, self.ph, st2, NOW, True).guards[0])
        st2.db.close()

    def test_the_state_of_another_mac_stops_everything_until_rebind(self):
        self.go()
        self.assertIn("another Mac", self.go(at=NOW + H, host="mac-2").guards[0])
        old = [it.cloud_guid for it in self.ph.live.values()]  # the new Mac: same iCloud GUIDs, new uuids
        self.ph.live = {}
        for g in old:
            self.ph.add(None, cloud_guid=g, local=False)
        got = rebind(self.st, self.ph, "mac-2", NOW + H)
        self.assertEqual((got["moved"], got["unmatched"]), (60, 0))
        rep = self.go(at=NOW + 2 * H, host="mac-2")
        self.assertEqual((rep.guards, rep.counts["linked"], self.links(photos_state="missing")), ([], 60, []))

    def test_a_new_macos_or_osxphotos_forces_a_dry_run(self):
        self.go()
        self.w.add(1, b"x", uploaded=NOW + H, icloud=False)
        rep = self.go(at=NOW + 3 * D, env="env-2")
        self.assertEqual((rep.apply, self.ph.imports), (False, []))
        self.assertTrue(any("accept-env" in p for p in rep.problems))

    def test_a_wrong_clock_stops_everything(self):
        self.clients["alex"].server_time = NOW - timedelta(minutes=30)
        self.assertIn("clock", self.go().guards[0])

    def test_a_dry_run_changes_nothing_but_caches_and_pins(self):
        self.w.add(1, b"x")
        rep = self.go(apply=False)
        self.assertEqual((rep.counts["linked_new"], rep.counts["backlog"]), (60, 1))
        self.assertEqual((self.st.links(), self.st.holders(), self.ph.imports, self.ph.albums), ([], {}, [], {}))
        self.assertEqual(self.st.get("account:alex"), ALEX)
        self.assertEqual(len(self.st.icloud_ids()), 61)
        self.assertIsNone(self.st.get("baseline_at"))


class FoundInReview(Base):
    """Scenarios an independent review proved against run() before the first commit of this design."""

    def test_a_real_drop_in_the_listing_can_be_accepted(self):
        self.go()
        self.w.vanish(*list(self.w.assets.values())[:20])
        self.assertIn("accept-listing", self.go(at=NOW + H).guards[0])
        self.st.drop("last_count:alex")
        self.st.drop("last_count:sam")
        self.assertEqual(self.go(at=NOW + 2 * H).guards, [])

    def test_after_ack_hold_each_missing_asset_is_asked_once_and_the_hold_stays_lifted(self):
        self.go()
        self.cfg.min_listing_ratio = 0.5
        self.w.vanish(*list(self.w.assets.values())[:25])
        self.go(at=NOW + H)
        self.assertTrue(self.st.get("hold"))
        self.st.drop("hold")
        self.st.put("hold_acked_at", (NOW + 2 * H).isoformat())
        self.st.put("ask_absent", 1)
        self.go(at=NOW + 2 * H)
        self.go(at=NOW + 3 * H)
        self.assertIsNone(self.st.get("hold"))
        self.assertEqual(sum(h["state"] == "vanished" for h in self.st.holders().values()), 25)

    def test_an_icloud_identity_recorded_late_is_read_again_and_prevents_a_duplicate(self):
        self.go()
        a = self.w.add(1, b"on the phone", uploaded=NOW + H, icloud=False)
        self.go(at=NOW + 2 * H)
        self.w.icloud[a.id] = f"{guid(1)}:001:{fingerprint(b'on the phone')}"  # the app back-fills it
        self.ph.add(None, name=a.name, cloud_guid=guid(1), local=False)
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual((self.ph.imports, rep.counts["imported"]), ([], 0))
        self.assertEqual([r["how"] for r in self.links(sha1=a.sha1)], ["guid"])

    def test_an_item_back_in_icloud_after_you_deleted_it_is_matched_not_reimported(self):
        a, b, it = self.both(1)
        self.go(at=NOW - 2 * D)
        self.w.trash(a, b)
        self.go()
        self.go(at=NOW + 25 * H)
        self.ph.delete_album(ALBUM_DEL)
        self.go(at=NOW + 26 * H)
        self.w.restore(a)
        again = self.ph.add(None, name=a.name, cloud_guid=guid(77), fp=fingerprint(b"shared 1"), local=False)
        rep = self.go(at=NOW + 27 * H)
        self.assertEqual((rep.healthy, rep.counts["restore_in_icloud"]), (True, 0))
        self.assertEqual(self.links(photos_uuid=again.uuid)[0]["how"], "fingerprint")
        self.assertEqual(self.go(at=NOW + 40 * D).counts["imported"], 0)

    def test_no_probable_guess_while_an_icloud_identity_is_unread(self):
        a, it = self.pair(1, local=False)
        self.w.fail_icloud.add(a.id)
        self.assertEqual(self.go().counts["probable"], 0)
        self.w.fail_icloud.clear()
        self.go(at=NOW + H)
        self.assertEqual([r["how"] for r in self.links(sha1=a.sha1)], ["guid"])

    def test_a_probable_match_proven_exact_later_becomes_deletable(self):
        a = self.w.add(1, b"x", icloud=False)
        it = self.ph.add(None, name=a.name, taken=a.taken_at, local=False)
        self.go(at=NOW - 2 * D)
        self.assertEqual(self.links(sha1=a.sha1)[0]["how"], "probable")
        self.ph.live[it.uuid] = replace(it, original=self.tmp / "lib" / "x.heic")
        (self.tmp / "lib" / "x.heic").write_bytes(b"x")  # its original arrives: same bytes
        self.go(at=NOW - D)
        self.assertEqual(self.links(sha1=a.sha1)[0]["how"], "sha1")
        self.w.trash(a)
        self.go()
        self.go(at=NOW + 25 * H)
        self.assertEqual(self.ph.albums[ALBUM_DEL], [it.uuid])

    def test_restored_from_recently_deleted_becomes_an_exact_link(self):
        a, it = self.pair(1)
        self.ph.delete(it.uuid)
        self.go(at=NOW - 3 * D)
        self.ph.restore(it.uuid)
        self.go(at=NOW - 2 * D)
        self.assertEqual([(r["how"], r["photos_state"]) for r in self.links(sha1=a.sha1)], [("guid", "present")])

    def test_trash_restore_then_locked_folder_needs_approval(self):
        a, it = self.pair(1)
        self.go(at=NOW - 2 * D)
        self.w.trash(a)
        self.go(at=NOW - D)
        self.w.restore(a)
        self.go(at=NOW - D + H)  # a run sees it back; restore and lock within one run's gap look like emptied trash
        self.w.set(a, visibility="locked")
        self.go()
        rep = self.go(at=NOW + 3 * D)
        self.assertEqual((rep.counts["vanished_needs_approval"], self.ph.albums.get(ALBUM_DEL, [])), (1, []))

    def test_an_import_reported_failed_but_done_is_found_and_managed(self):
        a = self.w.add(1, b"x")
        self.go()
        self.approve_backlog()
        real = self.ph.import_files

        def lost_report(groups, album):
            real(groups, album)
            return [("error", None, "no report row") for _ in groups]
        self.ph.import_files = lost_report
        self.go(at=NOW + H)
        self.ph.import_files = real
        self.go(at=NOW + 2 * H)
        self.assertEqual([r["how"] for r in self.links(sha1=a.sha1)], ["imported"])
        self.ph.move_album_to_shared(ALBUM_IN)
        self.go(at=NOW + 3 * H)
        self.assertEqual((self.ph.albums[ALBUM_IN], len(self.ph.imports)), ([], 1))

    def test_an_offline_copy_is_not_the_one_downloaded(self):
        self.w.add(1, b"x", offline=True, uploaded=NOW - 8 * D)
        self.w.add(2, b"x", owner=SAM, icloud=1)
        self.go()
        self.approve_backlog()
        self.assertEqual(self.go(at=NOW + H).counts["imported"], 1)

    def test_the_master_guid_matches_too(self):
        a = self.w.add(1, b"x")
        self.ph.add(None, name="other", local=False, cloud_guid=None)
        it = self.ph.add(None, name="y", local=False)
        self.ph.live[it.uuid] = replace(it, master_guid=guid(1))
        self.go()
        self.assertEqual([r["photos_uuid"] for r in self.links(sha1=a.sha1)], [it.uuid])


class StateDb(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_a_version_1_database_migrates_and_keeps_the_sha1_cache(self):
        path = self.tmp / "s.sqlite"
        db = sqlite3.connect(path)
        db.executescript("BEGIN;" + MIGRATIONS[0] + "INSERT INTO meta VALUES ('schema','1');"
                         "INSERT INTO photos_index VALUES ('u','h','/p',1,2.0); COMMIT;")
        db.close()
        st = State(path)
        self.assertEqual((st.get("schema"), st.cached_sha1("u", "/p", 1, 2.0)), ("2", "h"))
        st.db.close()

    def test_a_tombstone_is_never_overwritten_by_a_new_link(self):
        st = State(self.tmp / "s.sqlite")
        st.link("c", "u", "trash", NOW, state="missing")
        self.assertFalse(st.link("c", "u", "guid", NOW))
        self.assertEqual(st.links()[0]["photos_state"], "missing")
        st.db.close()

    def test_a_new_episode_starts_a_new_outbox_row(self):
        st = State(self.tmp / "s.sqlite")
        first = st.outbox_start("delete", "staged", NOW, "c", "u")
        self.assertEqual(st.outbox_start("delete", "staged", NOW + H, "c", "u"), first)
        st.outbox_end(first, "cancelled", NOW + H)
        second = st.outbox_start("delete", "staged", NOW + 90 * D, "c", "u")
        row = st.q("SELECT * FROM outbox WHERE id=?", second).fetchone()
        self.assertNotEqual(second, first)
        self.assertEqual((row["attempts"], row["first_at"]), (1, (NOW + 90 * D).isoformat()))
        st.db.close()


class ConfigFile(unittest.TestCase):
    BASE = '[immich]\nurl = "https://photos.example.org"\n[[accounts]]\nname = "alex"\n'

    def test_the_example_loads(self):
        cfg = Config.load(ROOT / "icloud-push" / "config.example.toml")
        self.assertEqual((cfg.apply, cfg.move_method, [a.name for a in cfg.accounts]),
                         (False, "manual", ["alex", "sam"]))

    def test_bad_values_are_refused_never_ignored(self):
        bad = ['[immich]\nurl = "http://photos.example.org"\n[[accounts]]\nname = "alex"\n',
               '[immich]\nurl = "https://photos.example.org"\n',
               self.BASE + '[[accounts]]\nname = "alex"\n',
               self.BASE + '[run]\napply = "false"\n',
               self.BASE + '[run]\ndeletion = false\n',
               self.BASE + '[run]\nimport_limit = 1.9\n',
               self.BASE + '[run]\ndelete_grace_hours = 0\n',
               self.BASE + '[run]\nimport_min_age_hours = -5\n',
               self.BASE + '[photos]\nmove = "maybe"\n',
               self.BASE + '[photos]\nalbum = "A"\ndelete_album = "A"\n',
               self.BASE + '[typo]\n']
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            for text in bad:
                p.write_text(text)
                with self.assertRaises(ValueError, msg=text):
                    Config.load(p)
            p.write_text(self.BASE + "[run]\ndelete_grace_hours = 12\n")
            self.assertEqual(Config.load(p).delete_grace_hours, 12.0)

    def test_dry_run_wins_then_apply_then_the_config(self):
        cfg = Config(immich_url="https://x")
        self.assertEqual([resolve_apply(a, d, cfg) for a, d in ((False, False), (True, False), (False, True))],
                         [False, True, False])
        cfg.apply = True
        self.assertEqual([resolve_apply(a, d, cfg) for a, d in ((False, False), (False, True))], [True, False])

    def test_the_command_line_resolves_apply_before_running(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text(self.BASE + f'[run]\napply = true\n[paths]\nstate_dir = "{d}/state"\n')
            seen = []

            def fake_run(cfg, clients, photos, st, started, apply, host, env):
                seen.append(apply)
                st.db.close()
                from icloud_push.report import Report
                return Report(started, apply)
            with mock.patch.object(cli, "run", fake_run), mock.patch.object(cli, "clients", lambda c: {}), \
                    mock.patch.object(cli, "photos_adapter", lambda: None), \
                    mock.patch("builtins.print"):
                cli.main(["--config", str(p), "run", "--dry-run"])
                cli.main(["--config", str(p), "run"])
            self.assertEqual(seen, [False, True])


class Model(unittest.TestCase):
    def test_the_icloud_id_parses_or_is_none(self):
        icl = ICloudId.parse(f"{uid(7)}:001:{fingerprint(b'x')}")
        self.assertEqual((icl.guid, icl.fingerprint), (uid(7).upper(), fingerprint(b"x")))
        self.assertIsNone(ICloudId.parse("not one"))
        self.assertIsNone(ICloudId.parse(None))


class ImmichClient(unittest.TestCase):
    """The real client against a local server: paging, the filter, checksums, redirects, and nothing but reads."""
    KEY = "test-key-not-a-secret"

    def setUp(self):
        self.calls = []
        files = {uid(11): b"the original", uid(12): b"tampered"}
        items = [self.item(uid(11), b"the original"), self.item(uid(12), b"what immich hashed"),
                 self.item(uid(13), b"a partner's", owner=SAM, trashed=True)]
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=b"", ctype="application/json", extra=()):
                self.send_response(code)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(body)))
                for k, v in extra:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                test.calls.append(("GET", self.path, self.headers.get("x-api-key")))
                if self.path == "/api/users/me":
                    return self.reply(200, json.dumps({"id": ALEX, "name": "Alex"}).encode())
                if self.path.endswith("/original"):
                    return self.reply(200, files[self.path.split("/")[3]], "application/octet-stream")
                if self.path == f"/api/assets/{uid(11)}":
                    return self.reply(200, json.dumps(items[0]).encode())
                if self.path == f"/api/assets/{uid(11)}/metadata/mobile-app":
                    return self.reply(200, json.dumps({"key": "mobile-app", "value": {
                        "iCloudId": f"{uid(7)}:001:{fingerprint(b'x')}"}}).encode())
                if self.path == f"/api/assets/{uid(14)}":
                    return self.reply(302, extra=[("location", "https://elsewhere.example.org/steal")])
                if self.path == f"/api/assets/{uid(15)}":
                    return self.reply(200, b"<html>proxy error</html>", "text/html")
                if self.path == f"/api/assets/{uid(16)}":
                    return self.reply(500, b"{}")
                return self.reply(400, b'{"message":"Not found or no asset.read access"}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                test.calls.append(("POST", self.path, self.headers.get("x-api-key"), body))
                if "cursor" not in body:
                    page, nxt = items[:2], "page-2"
                else:  # the offset moved: the second page repeats an asset
                    page, nxt = items[1:], None
                self.reply(200, json.dumps({"assets": {"items": page, "nextCursor": nxt}}).encode())

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.im = Immich(f"http://127.0.0.1:{self.srv.server_port}", self.KEY, "alex")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    @staticmethod
    def item(i, content, owner=ALEX, trashed=False):
        return {"id": i, "ownerId": owner, "checksum": base64.b64encode(hashlib.sha1(content).digest()).decode(),
                "originalFileName": "IMG_0001.HEIC", "fileCreatedAt": "2026-12-01T10:00:00.000Z",
                "createdAt": "2026-12-01T10:05:00.000Z", "type": "IMAGE", "visibility": "timeline",
                "isTrashed": trashed, "isOffline": False, "livePhotoVideoId": None}

    def test_lists_every_page_of_timeline_and_archive_once(self):
        got = self.im.assets()
        self.assertEqual([a.id for a in got], [uid(11), uid(12), uid(13)])
        self.assertEqual((got[0].sha1, got[0].account, got[2].trashed, got[2].owner_id),
                         (sha1(b"the original"), "alex", True, SAM))
        post = [c for c in self.calls if c[0] == "POST"]
        self.assertEqual(post[0][3]["filter"], {"visibility": {"in": ["timeline", "archive"]}})
        self.assertEqual(post[1][3]["cursor"], "page-2")
        self.assertLess(abs((self.im.server_time - datetime.now(timezone.utc)).total_seconds()), 60)  # Date header

    def test_reads_the_icloud_id(self):
        self.assertEqual(self.im.icloud_id(uid(11)), f"{uid(7)}:001:{fingerprint(b'x')}")
        self.assertIsNone(self.im.icloud_id(uid(12)))

    def test_only_400_means_unreadable_and_anything_odd_is_an_error(self):
        self.assertEqual(self.im.asset(uid(11)).id, uid(11))
        self.assertIsNone(self.im.asset(uid(99)))
        for odd in (uid(14), uid(15), uid(16)):
            with self.assertRaises(ImmichError, msg=odd):
                self.im.asset(odd)
        self.assertFalse(any("elsewhere" in c[1] for c in self.calls))

    def test_downloads_are_checked_against_immichs_checksum(self):
        with tempfile.TemporaryDirectory() as d:
            ok = Path(d) / "ok.heic"
            self.im.download(uid(11), ok, sha1(b"the original"))
            self.assertEqual(ok.read_bytes(), b"the original")
            with self.assertRaises(ImmichError):
                self.im.download(uid(12), Path(d) / "bad.heic", sha1(b"what immich hashed"))
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["ok.heic"])

    def test_only_reads_are_sent_and_the_key_never_shows(self):
        self.im.me()
        self.im.assets()
        self.im.icloud_id(uid(11))
        for c in self.calls:
            self.assertEqual(c[2], self.KEY)
            self.assertTrue(c[0] == "GET" or c[1] == "/api/search/metadata", c[:2])
        self.assertNotIn(self.KEY, repr(self.im))


class Reports(Base):
    def test_reports_are_written_for_people_and_tools(self):
        self.w.add(1, b"x")
        rep = self.go(apply=False)
        path = rep.write(self.tmp / "reports", NOW)
        self.assertTrue(path.exists())
        data = json.loads((self.tmp / "reports" / "last.json").read_text())
        self.assertEqual((data["mode"], data["counts"]["linked_new"], data["counts"]["backlog"]), ("dry-run", 60, 1))
        self.assertIn("approve-backlog", path.read_text())
        self.assertNotIn(os.environ.get("ICLOUD_PUSH_KEY_ALEX", "no key set"), path.read_text())


if __name__ == "__main__":
    unittest.main()
