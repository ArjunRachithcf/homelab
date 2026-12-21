"""icloud-push (icloud-push/, README.md there): the run logic against a fake Immich and a fake Photos library, and
the Immich client against a local HTTP server. Each safety rule in icloud_push/sync.py has a test here."""
import base64
import hashlib
import http.server
import json
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "icloud-push"))
from icloud_push.config import Config  # noqa: E402
from icloud_push.immich import Immich, ImmichError  # noqa: E402
from icloud_push.model import Asset, PhotosItem  # noqa: E402
from icloud_push.state import State  # noqa: E402
from icloud_push.sync import run  # noqa: E402

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
OWNER, PARTNER = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012x}"  # made-up UUIDs only (test_public_tree)


def sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


class FakeImmich:
    """What the real API would answer; no method writes."""
    def __init__(self):
        self.store: dict[str, Asset] = {}
        self.content: dict[str, bytes] = {}
        self.deleted: set[str] = set()
        self.fail = None

    def add(self, n, content: bytes, name="IMG_0001.HEIC", taken=NOW - timedelta(days=30), uploaded=None,
            owner=OWNER, visibility="timeline", kind="photo", live=None) -> Asset:
        a = Asset(id=uid(n), owner_id=owner, sha1=sha1(content), name=name, taken_at=taken,
                  uploaded_at=uploaded or NOW - timedelta(days=7), kind=kind, visibility=visibility, trashed=False,
                  live_video_id=live)
        self.store[a.id], self.content[a.id] = a, content
        return a

    def trash(self, a, value=True):
        self.store[a.id] = Asset(**{**a.__dict__, "trashed": value})

    def me(self):
        if self.fail:
            raise ImmichError(self.fail)
        return {"id": OWNER}

    def assets(self):
        if self.fail:
            raise ImmichError(self.fail)
        return [a for i, a in self.store.items() if i not in self.deleted and not a.trashed and a.visibility != "hidden"]

    def asset(self, asset_id):
        return None if asset_id in self.deleted else self.store.get(asset_id)

    def download(self, asset_id, dest: Path, expect: str):
        assert sha1(self.content[asset_id]) == expect
        dest.write_bytes(self.content[asset_id])


class FakePhotos:
    def __init__(self, folder: Path):
        self.folder = folder
        self.items_: dict[str, PhotosItem] = {}
        self.imports, self.deletes, self.moves = [], [], []
        self.refuse_delete = self.fail_move = self.unreadable = False
        self.n = 2000

    def add(self, content: bytes | None, name="IMG_0001.HEIC", taken=NOW - timedelta(days=30), kind="photo",
            shared=True) -> PhotosItem:
        self.n += 1
        path = None
        if content is not None:
            path = self.folder / f"{self.n}-{name}"
            path.write_bytes(content)
        it = PhotosItem(uuid=uid(self.n), name=name, taken_at=taken, kind=kind, original=path, in_shared_library=shared)
        self.items_[it.uuid] = it
        return it

    def items(self):
        if self.unreadable:
            raise RuntimeError("library locked")
        return list(self.items_.values())

    def import_files(self, groups, album):
        self.imports.append((album, [[p.name for p in g] for g in groups]))
        out = []
        for g in groups:
            it = self.add(g[0].read_bytes(), name=g[0].name, shared=False)
            out.append(("imported", it.uuid, ""))
        return out

    def move_to_shared(self, album, uuids):
        self.moves.append(list(uuids))
        if self.fail_move:
            raise RuntimeError("menu item not found")
        for u in uuids:
            self.items_[u] = PhotosItem(**{**self.items_[u].__dict__, "in_shared_library": True})

    def delete(self, uuids):
        self.deletes.append(list(uuids))
        if not self.refuse_delete:
            for u in uuids:
                self.items_.pop(u, None)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "lib").mkdir()
        self.cfg = Config(immich_url="https://photos.example.org", state_dir=self.tmp / "state")
        self.im, self.ph = FakeImmich(), FakePhotos(self.tmp / "lib")
        self.st = State(self.tmp / "state" / "state.sqlite")
        for n in range(500, 530):  # 30 photos already in both places
            self.linked_pair(n)

    def tearDown(self):
        self.st.db.close()
        shutil.rmtree(self.tmp)

    def go(self, apply=True, at=NOW):
        return run(self.cfg, self.im, self.ph, self.st, at, apply)

    def linked_pair(self, n=1, content=None, name=None):
        content = content or f"photo {n}".encode()
        name = name or f"IMG_{n:04d}.HEIC"
        a = self.im.add(n, content, name=name)
        it = self.ph.add(content, name=name)
        return a, it


class Matching(Base):
    def test_same_bytes_are_linked_never_imported(self):
        self.linked_pair(1)
        rep = self.go()
        self.assertEqual((rep.counts["linked_new"], rep.counts["imported"]), (31, 0))  # 30 in the background
        self.assertEqual(self.ph.imports, [])
        self.assertEqual(self.st.links()[uid(1)]["how"], "sha1")

    def test_new_photo_is_imported_into_the_album_and_moved_to_the_shared_library(self):
        self.linked_pair(1)
        self.im.add(2, b"a photo from the web", name="download.jpg")
        rep = self.go()
        self.assertEqual(rep.counts["imported"], 1)
        self.assertEqual(self.ph.imports, [("From Immich", [["download.jpg"]])])
        link = self.st.links()[uid(2)]
        self.assertEqual((link["how"], link["in_shared_library"]), ("imported", 1))
        self.assertEqual(rep.counts["moved_to_shared"], 1)
        self.assertTrue(rep.healthy, rep.problems)
        self.assertEqual(self.go().counts["imported"], 0)  # never twice

    def test_a_dry_run_changes_nothing(self):
        self.linked_pair(1)
        self.im.add(2, b"new", name="new.jpg")
        rep = self.go(apply=False)
        self.assertEqual(rep.counts["import_candidates"], 1)
        self.assertEqual((self.ph.imports, self.ph.deletes, self.ph.moves), ([], [], []))
        self.assertEqual(self.st.links(), {})
        self.assertEqual(self.st.assets(), {})
        self.assertIn("DRY RUN", rep.summary())

    def test_too_new_uploads_wait_for_icloud(self):
        self.linked_pair(1)
        self.im.add(2, b"just taken", name="IMG_0002.HEIC", uploaded=NOW - timedelta(hours=1))
        rep = self.go()
        self.assertEqual((rep.counts["too_young"], rep.counts["imported"]), (1, 0))

    def test_same_name_and_time_but_other_bytes_is_left_alone(self):
        self.linked_pair(1)
        taken = NOW - timedelta(days=3)
        a = self.im.add(2, b"edited on the phone", name="IMG_0002.HEIC", taken=taken)
        self.ph.add(b"the original", name="IMG_0002.HEIC", taken=taken + timedelta(seconds=1))
        rep = self.go()
        self.assertEqual((rep.counts["probable"], rep.counts["imported"]), (1, 0))
        self.im.trash(a)  # and never deleted: there is no exact link
        self.go()
        rep = self.go(at=NOW + timedelta(days=2))
        self.assertEqual((rep.counts["deleted"], self.ph.deletes), (0, []))

    def test_locked_folder_and_other_accounts_are_never_imported(self):
        self.linked_pair(1)
        self.im.add(2, b"private", name="private.jpg", visibility="locked")
        self.im.add(3, b"partner's", name="partner.jpg", owner=PARTNER)
        rep = self.go()
        self.assertEqual(rep.counts["imported"], 0)
        self.assertEqual(rep.counts["not_eligible"], 1)

    def test_a_live_photo_is_imported_with_its_motion_part(self):
        self.linked_pair(1)
        self.im.add(3, b"motion bytes", name="IMG_0002.MOV", visibility="hidden", kind="video")
        self.im.add(2, b"still bytes", name="IMG_0002.HEIC", live=uid(3))
        self.go()
        self.assertEqual(self.ph.imports, [("From Immich", [["IMG_0002.HEIC", "IMG_0002.MOV"]])])

    def test_deleted_in_icloud_is_never_imported_again(self):
        a, it = self.linked_pair(1)
        self.linked_pair(2)
        self.go()
        del self.ph.items_[it.uuid]  # deleted on the iPhone
        rep = self.go()
        self.assertEqual((rep.counts["resurrect_skipped"], rep.counts["imported"]), (1, 0))
        self.assertEqual(self.st.links()[a.id]["photos_state"], "missing")


class Deletions(Base):
    def test_deleted_in_immich_goes_from_icloud_after_the_grace_period(self):
        a, it = self.linked_pair(1)
        self.linked_pair(2)
        self.go()
        self.im.trash(a)
        rep = self.go(at=NOW + timedelta(hours=1))
        self.assertEqual((rep.counts["delete_candidates"], self.ph.deletes), (0, []))
        rep = self.go(at=NOW + timedelta(hours=26))
        self.assertEqual(self.ph.deletes, [[it.uuid]])
        self.assertEqual(rep.counts["deleted"], 1)
        n = self.st.db.execute("SELECT COUNT(*) FROM events WHERE kind='deleted'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_restoring_in_immich_within_the_grace_period_cancels(self):
        a, _ = self.linked_pair(1)
        self.linked_pair(2)
        self.go()
        self.im.trash(a)
        self.go(at=NOW + timedelta(hours=1))
        self.im.trash(a, False)
        self.go(at=NOW + timedelta(hours=2))
        rep = self.go(at=NOW + timedelta(hours=30))
        self.assertEqual((rep.counts["deleted"], self.ph.deletes), (0, []))

    def test_gone_for_good_counts_like_trashed(self):
        a, it = self.linked_pair(1)
        self.linked_pair(2)
        self.go()
        self.im.deleted.add(a.id)
        self.go(at=NOW + timedelta(hours=1))
        self.go(at=NOW + timedelta(hours=26))
        self.assertEqual(self.ph.deletes, [[it.uuid]])

    def test_limits_per_run_and_per_day(self):
        pairs = [self.linked_pair(n) for n in range(1, 401)]
        self.cfg.delete_per_run, self.cfg.delete_per_day = 25, 30
        self.go()
        for a, _ in pairs[:35]:
            self.im.trash(a)
        self.go(at=NOW + timedelta(hours=1))
        rep = self.go(at=NOW + timedelta(hours=26))
        self.assertEqual((rep.counts["deleted"], rep.counts["delete_held"]), (25, 10))
        rep = self.go(at=NOW + timedelta(hours=27))
        self.assertEqual(rep.counts["deleted"], 5)  # 30 a day
        rep = self.go(at=NOW + timedelta(hours=51))
        self.assertEqual(rep.counts["deleted"], 5)

    def test_another_copy_still_in_immich_holds_the_deletion(self):
        content = b"same photo uploaded twice"
        a = self.im.add(1, content, name="IMG_0001.HEIC")
        self.im.add(2, content, name="IMG_0001 (1).HEIC")
        self.ph.add(content, name="IMG_0001.HEIC")
        self.linked_pair(3)
        self.go()
        self.im.trash(a)
        self.go(at=NOW + timedelta(hours=1))
        rep = self.go(at=NOW + timedelta(hours=26))
        self.assertEqual(self.ph.deletes, [])
        self.assertEqual(rep.counts["deleted"], 0)

    def test_photos_without_local_originals_pause_deletions(self):
        a, _ = self.linked_pair(1)
        self.linked_pair(2)
        self.go()
        self.im.trash(a)
        self.go(at=NOW + timedelta(hours=1))
        self.ph.add(None, name="IMG_9999.HEIC")  # still downloading from iCloud
        rep = self.go(at=NOW + timedelta(hours=26))
        self.assertEqual(self.ph.deletes, [])
        self.assertTrue(any("paused" in n for n in rep.notes))

    def test_a_refused_deletion_is_reported_and_after_three_needs_a_person(self):
        a, _ = self.linked_pair(1)
        self.linked_pair(2)
        self.go()
        self.im.trash(a)
        self.go(at=NOW + timedelta(hours=1))
        self.ph.refuse_delete = True
        for h in (26, 27, 28):
            rep = self.go(at=NOW + timedelta(hours=h))
            self.assertEqual(rep.counts["delete_refused"], 1)
            self.assertFalse(rep.healthy)
        rep = self.go(at=NOW + timedelta(hours=29))
        self.assertEqual(rep.counts["delete_refused"], 0)
        self.assertEqual(rep.lists["delete_held"][0]["why"], "refused 3 times: needs a person")


class Guards(Base):
    def test_an_empty_or_shrunken_immich_listing_stops_everything(self):
        pairs = [self.linked_pair(n) for n in range(1, 11)]
        self.go()
        for a, _ in pairs:  # 10 of 40 gone at once: 75 %
            self.im.deleted.add(a.id)
        rep = self.go(at=NOW + timedelta(days=2))
        self.assertTrue(rep.guards)
        self.assertEqual(self.ph.deletes, [])
        self.im.deleted = set(self.im.store)
        self.assertTrue(self.go(at=NOW + timedelta(days=3)).guards)

    def test_an_unreadable_or_shrunken_photos_library_stops_everything(self):
        [self.linked_pair(n) for n in range(1, 11)]
        self.go()
        self.ph.unreadable = True
        self.assertTrue(self.go().guards)
        self.ph.unreadable = False
        for u in list(self.ph.items_)[:10]:
            del self.ph.items_[u]
        rep = self.go()
        self.assertTrue(rep.guards)
        self.assertEqual(sum(1 for l in self.st.links().values() if l["photos_state"] == "missing"), 0)

    def test_immich_errors_stop_everything(self):
        self.linked_pair(1)
        self.im.fail = "HTTP 502"
        rep = self.go()
        self.assertEqual(rep.guards, ["Immich: HTTP 502"])
        self.assertEqual(self.ph.imports, [])

    def test_a_failed_shared_library_move_is_a_problem_not_silence(self):
        self.linked_pair(1)
        self.im.add(2, b"new", name="new.jpg")
        self.ph.fail_move = True
        rep = self.go()
        self.assertEqual(rep.counts["imported"], 1)
        self.assertTrue(any("Shared Library" in p for p in rep.problems))

    def test_an_interrupted_import_is_found_not_repeated(self):
        self.linked_pair(1)
        a = self.im.add(2, b"imported before the crash", name="crash.jpg")
        self.go(apply=True)  # imported normally; now pretend the link was lost but the outbox row stayed tried
        self.st.db.execute("DELETE FROM links WHERE immich_id=?", (a.id,))
        self.st.db.execute("UPDATE outbox SET state='tried' WHERE immich_id=?", (a.id,))
        n_imports = len(self.ph.imports)
        self.go()
        self.assertEqual(len(self.ph.imports), n_imports)
        self.assertEqual(self.st.links()[a.id]["how"], "imported")


class Report(Base):
    def test_reports_are_written_for_people_and_tools(self):
        self.linked_pair(1)
        rep = self.go(apply=False)
        path = rep.write(self.tmp / "reports", NOW)
        self.assertTrue(path.exists())
        data = json.loads((self.tmp / "reports" / "last.json").read_text())
        self.assertEqual((data["mode"], data["counts"]["linked_new"]), ("dry-run", 31))


class ConfigFile(unittest.TestCase):
    def test_the_example_loads_and_bad_values_are_refused(self):
        cfg = Config.load(ROOT / "icloud-push" / "config.example.toml")
        self.assertFalse(cfg.apply)
        self.assertEqual(cfg.shared_library, "move")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            for bad in ('[immich]\nurl = "http://photos.example.org"\n',
                        '[immich]\nurl = "https://photos.example.org"\n[run]\ndelete_grace_hours = 0\n',
                        '[immich]\nurl = "https://photos.example.org"\n[photos]\nshared_library = "maybe"\n',
                        '[immich]\nurl = "https://photos.example.org"\n[typo]\n'):
                p.write_text(bad)
                with self.assertRaises(ValueError):
                    Config.load(p)


class ImmichClient(unittest.TestCase):
    """The real client against a local server: paging, the filter, checksums, and nothing but reads."""
    KEY = "test-key-not-a-secret"

    def setUp(self):
        self.calls = []
        files = {uid(11): b"the original", uid(12): b"tampered"}
        items = [self.item(uid(11), b"the original"), self.item(uid(12), b"what immich hashed")]
        test = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                test.calls.append(("GET", self.path, self.headers.get("x-api-key")))
                if self.path == "/api/users/me":
                    return self.reply(200, json.dumps({"id": OWNER, "name": "Alex"}).encode())
                if self.path.endswith("/original"):
                    return self.reply(200, files[self.path.split("/")[3]], "application/octet-stream")
                if self.path == f"/api/assets/{uid(11)}":
                    return self.reply(200, json.dumps(items[0]).encode())
                return self.reply(400, b'{"message":"Not found or no asset.read access"}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                test.calls.append(("POST", self.path, self.headers.get("x-api-key"), body))
                page = items[:1] if "cursor" not in body else items[1:]
                nxt = "page-2" if "cursor" not in body else None
                self.reply(200, json.dumps({"assets": {"items": page, "nextCursor": nxt}}).encode())

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.im = Immich(f"http://127.0.0.1:{self.srv.server_port}", self.KEY)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    @staticmethod
    def item(i, content):
        return {"id": i, "ownerId": OWNER, "checksum": base64.b64encode(hashlib.sha1(content).digest()).decode(),
                "originalFileName": "IMG_0001.HEIC", "fileCreatedAt": "2026-12-01T10:00:00.000Z",
                "createdAt": "2026-12-01T10:05:00.000Z", "type": "IMAGE", "visibility": "timeline",
                "isTrashed": False, "livePhotoVideoId": None}

    def test_lists_every_page_with_the_eligible_filter(self):
        got = self.im.assets()
        self.assertEqual([a.id for a in got], [uid(11), uid(12)])
        self.assertEqual(got[0].sha1, sha1(b"the original"))
        post = [c for c in self.calls if c[0] == "POST"]
        self.assertEqual(len(post), 2)
        self.assertEqual(post[0][3]["filter"], {"visibility": {"in": ["timeline", "archive"]}, "isMotion": {"eq": False}})
        self.assertEqual(post[1][3]["cursor"], "page-2")

    def test_downloads_are_checked_against_immichs_checksum(self):
        with tempfile.TemporaryDirectory() as d:
            ok = Path(d) / "ok.heic"
            self.im.download(uid(11), ok, sha1(b"the original"))
            self.assertEqual(ok.read_bytes(), b"the original")
            bad = Path(d) / "bad.heic"
            with self.assertRaises(ImmichError):
                self.im.download(uid(12), bad, sha1(b"what immich hashed"))
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["ok.heic"])

    def test_unreadable_asset_is_none_and_only_reads_are_sent(self):
        self.assertEqual(self.im.asset(uid(11)).id, uid(11))
        self.assertIsNone(self.im.asset(uid(99)))
        self.im.me()
        self.im.assets()
        for c in self.calls:
            self.assertEqual(c[2], self.KEY)
            self.assertTrue(c[0] == "GET" or c[1] == "/api/search/metadata", c[:2])
        self.assertNotIn(self.KEY, repr(self.im))


if __name__ == "__main__":
    unittest.main()
