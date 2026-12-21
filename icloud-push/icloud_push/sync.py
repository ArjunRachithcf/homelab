"""One run: list Immich, index Photos, match, import what iCloud lacks, move it to the Shared Library, mirror
Immich's deletions. Pure logic against two adapters (Immich, Photos) and the state, so tests run anywhere.

Safety rules (README.md; tests/unit/test_icloud_push.py checks each):
 1. Never writes to Immich (the adapter has no such call).
 2. No deletion without an exact link (same SHA-1, or imported by this job) and an Immich trash/removal at least
    delete_grace_hours old.
 3. A bad listing (empty, or below min_listing_ratio of the last one; an error) on either side stops the run before
    anything changes; Photos items without a local original pause deletions.
 4. Deletions are limited per run and per 24 h.
 5. No resurrection: an item linked once and then deleted in iCloud is never imported again.
 6. Only the timeline and the archive are eligible: never the Locked Folder.
 7. A dry run changes nothing (the SHA-1 cache of Photos originals is the only thing it keeps).
"""
from __future__ import annotations

import hashlib
import shutil
from datetime import datetime, timedelta
from pathlib import Path, PurePath
from typing import Protocol

from .immich import ImmichError
from .model import Asset, PhotosItem
from .report import Report
from .state import State

ELIGIBLE = ("timeline", "archive")
PROBABLE_SECONDS = 2
MAX_DELETE_ATTEMPTS = 3


class PhotosLibrary(Protocol):
    def items(self) -> list[PhotosItem]: ...
    def import_files(self, groups: list[list[Path]], album: str) -> list[tuple[str, str | None, str]]: ...
    def move_to_shared(self, album: str, uuids: list[str]) -> None: ...
    def delete(self, uuids: list[str]) -> None: ...


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def index_photos(items: list[PhotosItem], st: State) -> tuple[dict[str, str], list[PhotosItem]]:
    """SHA-1 of every local original (cached by path, size and mtime); the items whose original isn't here yet."""
    sha1, unknown = {}, []
    for it in items:
        try:
            s = it.original.stat() if it.original else None
        except OSError:
            s = None
        if s is None:
            unknown.append(it)
            continue
        h = st.cached_sha1(it.uuid, str(it.original), s.st_size, s.st_mtime)
        if h is None:
            h = sha1_file(it.original)
            st.cache_sha1(it.uuid, str(it.original), s.st_size, s.st_mtime, h)
        sha1[it.uuid] = h
    return sha1, unknown


def probable_match(a: Asset, by_name: dict[str, list[PhotosItem]]) -> PhotosItem | None:
    for it in by_name.get(a.name.lower(), []):
        if it.kind == a.kind and abs((it.taken_at - a.taken_at).total_seconds()) <= PROBABLE_SECONDS:
            return it
    return None


def run(cfg, immich, photos: PhotosLibrary, st: State, now: datetime, apply: bool) -> Report:
    rep = Report(now, apply)
    # 1. preflight and listings: any doubt stops the run here, before anything changes
    try:
        me = immich.me()
        listed = immich.assets()
    except ImmichError as e:
        return rep.guard(f"Immich: {e}")
    mine = [a for a in listed if a.owner_id == me["id"]]
    assets = [a for a in mine if a.visibility in ELIGIBLE and not a.trashed]
    rep.counts["immich_assets"] = len(assets)
    rep.counts["not_eligible"] = len(mine) - len(assets)
    last = int(st.get("last_immich_count") or 0)
    if not assets or (last and len(assets) < cfg.min_listing_ratio * last):
        return rep.guard(f"Immich listed {len(assets)} assets, last run {last}: looks broken, nothing done")
    try:
        items = photos.items()
    except Exception as e:  # noqa: BLE001 (osxphotos, permissions, a locked library: all mean "don't act")
        return rep.guard(f"Photos library unreadable: {e}")
    rep.counts["photos_items"] = len(items)
    last_p = int(st.get("last_photos_count") or 0)
    if not items or (last_p and len(items) < cfg.min_listing_ratio * last_p):
        return rep.guard(f"Photos listed {len(items)} items, last run {last_p}: looks broken, nothing done")
    sha1_of, unknown = index_photos(items, st)  # the cache: kept even by a dry run
    rep.counts["photos_unknown_originals"] = len(unknown)

    if not apply:
        st.begin()  # everything below is rolled back at the end
    try:
        _run(cfg, immich, photos, st, now, apply, rep, assets, items, sha1_of, unknown)
        if apply:
            st.put("last_immich_count", len(assets))
            st.put("last_photos_count", len(items))
    finally:
        if not apply:
            st.rollback()
    return rep


def _run(cfg, immich, photos, st, now, apply, rep, assets, items, sha1_of, unknown) -> None:
    by_uuid = {it.uuid: it for it in items}
    listed = {a.id: a for a in assets}
    _reconcile_outbox(st, now, rep, sha1_of, by_uuid)

    # 2. Immich's side of every asset we know: present, trashed or gone (clock starts at the first sighting)
    for a in assets:
        if st.seen(a, now):
            st.event("restored_in_immich", now, a.id, detail=a.name)
    links = st.links()
    for immich_id, row in st.assets().items():
        if immich_id in listed:
            continue
        if immich_id not in links:
            st.mark_gone(immich_id, "gone", "no longer listed", now)
            continue
        try:
            cur = immich.asset(immich_id)
        except ImmichError as e:
            rep.problems.append(f"Immich state of {row['name']} unknown ({e}); not counted as deleted")
            continue
        if cur is None:
            new = st.mark_gone(immich_id, "gone", "not readable: deleted for good, or moved to the Locked Folder", now)
        elif cur.trashed:
            new = st.mark_gone(immich_id, "trashed", "in Immich's trash", now)
        elif cur.visibility not in ELIGIBLE:
            new = st.mark_gone(immich_id, "gone", f"moved to {cur.visibility}", now)
        else:
            st.seen(cur, now)  # listed again next time
            new = False
        if new:
            st.event("deleted_in_immich", now, immich_id, links[immich_id]["photos_uuid"], row["name"])

    # 3. Photos' side of every link: deleted in iCloud means never imported again
    for immich_id, l in links.items():
        it = by_uuid.get(l["photos_uuid"])
        if it is None:
            if l["photos_state"] != "missing":
                st.mark_missing(l["photos_uuid"], now)
                st.event("deleted_in_icloud", now, immich_id, l["photos_uuid"])
        elif it.in_shared_library is not None:
            st.set_shared(it.uuid, it.in_shared_library)
    links = st.links()

    # 4. match
    uuid_of_sha1: dict[str, str] = {}
    for uuid, h in sha1_of.items():
        uuid_of_sha1.setdefault(h, uuid)
    by_name: dict[str, list[PhotosItem]] = {}
    for it in items:
        by_name.setdefault(it.name.lower(), []).append(it)
    candidates: list[Asset] = []
    for a in sorted(assets, key=lambda x: x.taken_at):
        l = links.get(a.id)
        if l is not None:
            if l["photos_state"] == "missing":
                rep.add("resurrect_skipped", name=a.name, taken=a.taken_at)
            else:
                rep.counts["already_linked"] += 1
            continue
        uuid = uuid_of_sha1.get(a.sha1)
        if uuid:
            st.link(a.id, uuid, "sha1", now, by_uuid[uuid].in_shared_library)
            rep.counts["linked_new"] += 1
            continue
        near = probable_match(a, by_name)
        if near:
            rep.add("probable", name=a.name, taken=a.taken_at, photos_uuid=near.uuid,
                    original_here=near.original is not None)
            continue
        if now - a.uploaded_at < timedelta(hours=cfg.import_min_age_hours):
            rep.counts["too_young"] += 1
            continue
        candidates.append(a)
    for a in candidates:
        rep.add("import_candidates", name=a.name, taken=a.taken_at, live=bool(a.live_video_id))

    # 5. import
    todo = candidates[:cfg.import_limit]
    if len(candidates) > len(todo):
        rep.notes.append(f"{len(candidates) - len(todo)} more to import in later runs (import_limit {cfg.import_limit})")
    if apply and todo:
        _import(cfg, immich, photos, st, now, rep, todo)
        items = photos.items()
        by_uuid = {it.uuid: it for it in items}

    # 6. Shared Library
    if apply and cfg.shared_library != "off":
        _shared(cfg, photos, st, now, rep, by_uuid)

    # 7. deletions
    if cfg.deletions:
        _deletions(cfg, photos, st, now, apply, rep, assets, by_uuid, sha1_of, unknown)


def _reconcile_outbox(st, now, rep, sha1_of, by_uuid) -> None:
    """Changes tried before a crash: look at what actually happened instead of trying again blindly."""
    known = st.assets()
    uuids_of: dict[str, list[str]] = {}
    for uuid, h in sha1_of.items():
        uuids_of.setdefault(h, []).append(uuid)
    for row in st.outbox_open("import"):
        a = known.get(row["immich_id"])
        hit = uuids_of.get(a["sha1"]) if a else None
        if hit:
            st.link(row["immich_id"], hit[0], "imported", now, by_uuid[hit[0]].in_shared_library)
            st.outbox_end(row["id"], "done", now, uuid=hit[0])
            st.event("imported", now, row["immich_id"], hit[0], "found after an interrupted run")
        else:
            st.outbox_end(row["id"], "refused", now, "not in Photos after an interrupted import; tried again")
    for row in st.outbox_open("delete"):
        if row["photos_uuid"] in by_uuid:
            st.outbox_end(row["id"], "refused", now, "still in Photos after an interrupted deletion")
        else:
            st.outbox_end(row["id"], "done", now)
            st.mark_missing(row["photos_uuid"], now)
            st.event("deleted", now, row["immich_id"], row["photos_uuid"], "found gone after an interrupted run")
    for row in st.outbox_open("move_shared"):
        st.outbox_end(row["id"], "done", now, "checked again by this run")


def _import(cfg, immich, photos, st, now, rep, todo: list[Asset]) -> None:
    work = cfg.state_dir / "incoming"
    shutil.rmtree(work, ignore_errors=True)
    groups, owners = [], []
    for a in todo:
        d = work / a.id
        d.mkdir(parents=True)
        try:
            files = [d / PurePath(a.name).name]
            immich.download(a.id, files[0], a.sha1)
            if a.live_video_id:  # a Live Photo: still and motion share a base name, so Photos pairs them
                motion = immich.asset(a.live_video_id)
                if motion is None:
                    raise ImmichError("its motion part is not readable")
                files.append(d / (files[0].stem + PurePath(motion.name).suffix))
                immich.download(motion.id, files[1], motion.sha1)
        except ImmichError as e:
            rep.add("import_failed", name=a.name, reason=str(e))
            continue
        groups.append(files)
        owners.append(a)
    if not groups:
        return
    rows = [st.outbox_try("import", now, immich_id=a.id) for a in owners]
    try:
        results = photos.import_files(groups, cfg.album)
    except Exception as e:  # noqa: BLE001
        for r in rows:
            st.outbox_end(r, "refused", now, f"import failed: {e}")
        rep.problems.append(f"Photos import failed: {e}")
        return
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for a, r, (status, uuid, detail) in zip(owners, rows, results):
        if status == "imported" and uuid:
            st.link(a.id, uuid, "imported", now, None)
            st.outbox_end(r, "done", now, uuid=uuid)
            st.event("imported", now, a.id, uuid, a.name)
            rep.add("imported", name=a.name, photos_uuid=uuid)
        else:
            st.outbox_end(r, "refused", now, f"{status}: {detail}")
            rep.add("import_failed", name=a.name, reason=f"{status}: {detail}")


def _shared(cfg, photos, st, now, rep, by_uuid) -> None:
    want = [l["photos_uuid"] for l in st.links().values()
            if l["how"] == "imported" and l["photos_state"] == "present" and l["photos_uuid"] in by_uuid
            and not by_uuid[l["photos_uuid"]].in_shared_library]
    if not want:
        return
    if cfg.shared_library == "move":
        row = st.outbox_try("move_shared", now)
        try:
            photos.move_to_shared(cfg.album, want)
            st.outbox_end(row, "done", now)
        except Exception as e:  # noqa: BLE001
            st.outbox_end(row, "refused", now, str(e))
            rep.problems.append(f"Move to Shared Library failed: {e}")
        by_uuid = {it.uuid: it for it in photos.items()}
    moved = [u for u in want if u in by_uuid and by_uuid[u].in_shared_library]
    for u in moved:
        st.set_shared(u, True)
        st.event("moved_to_shared_library", now, None, u)
    rep.counts["moved_to_shared"] = len(moved)
    if len(moved) < len(want):
        rep.problems.append(f"{len(want) - len(moved)} imported item(s) not in the Shared Library: select the album "
                            f"'{cfg.album}' in Photos and use Move to Shared Library")


def _deletions(cfg, photos, st, now, apply, rep, assets, by_uuid, sha1_of, unknown) -> None:
    due_before = now - timedelta(hours=cfg.delete_grace_hours)
    known = st.assets()
    still_in_immich = {a.sha1 for a in assets}
    groups: dict[str, list] = {}
    for immich_id, l in st.links().items():
        if l["photos_state"] == "present" and l["how"] in ("sha1", "imported") and l["photos_uuid"] in by_uuid:
            groups.setdefault(l["photos_uuid"], []).append(known.get(immich_id))
    due = []
    for uuid, rows in groups.items():
        if any(r is None or r["immich_state"] == "present" for r in rows):
            continue  # one of its Immich assets is still there
        if any(r["gone_since"] is None or r["gone_since"] > due_before.isoformat(timespec="seconds") for r in rows):
            continue  # still within the grace period: restoring it in Immich cancels
        name = rows[0]["name"]
        if sha1_of.get(uuid) in still_in_immich:
            rep.add("delete_held", name=name, why="another copy is still in Immich")
            continue
        if st.attempts("delete", uuid) >= MAX_DELETE_ATTEMPTS:
            rep.add("delete_held", name=name, why=f"refused {MAX_DELETE_ATTEMPTS} times: needs a person")
            continue
        due.append((min(r["gone_since"] for r in rows), uuid, rows))
    due.sort()
    for _, uuid, rows in due:
        rep.add("delete_candidates", name=rows[0]["name"], why=rows[0]["gone_reason"], photos_uuid=uuid)
    if not due:
        return
    if len(unknown) > cfg.max_unknown_originals:
        rep.notes.append(f"deletions paused: {len(unknown)} Photos item(s) have no local original yet "
                         f"(max_unknown_originals {cfg.max_unknown_originals})")
        return
    room = max(0, min(cfg.delete_per_run, cfg.delete_per_day - st.deleted_since(now - timedelta(hours=24))))
    batch, held = due[:room], due[room:]
    for _, uuid, rows in held:
        rep.add("delete_held", name=rows[0]["name"], why="deletion limit reached; later runs continue")
    if not apply or not batch:
        return
    uuids = [u for _, u, _ in batch]
    outbox = {u: st.outbox_try("delete", now, immich_id=rows[0]["immich_id"], uuid=u) for _, u, rows in batch}
    try:
        photos.delete(uuids)
    except Exception as e:  # noqa: BLE001 (checked below either way)
        rep.problems.append(f"Photos deletion reported: {e}")
    try:
        left = {it.uuid for it in photos.items()}
    except Exception as e:  # noqa: BLE001
        rep.problems.append(f"Photos unreadable after the deletion: {e}; the next run checks again")
        return
    for _, uuid, rows in batch:
        if uuid in left:
            st.outbox_end(outbox[uuid], "refused", now, "still in Photos")
            rep.add("delete_refused", name=rows[0]["name"], photos_uuid=uuid)
        else:
            st.outbox_end(outbox[uuid], "done", now)
            st.mark_missing(uuid, now)
            st.event("deleted", now, rows[0]["immich_id"], uuid, f"{rows[0]['name']} ({rows[0]['gone_reason']})")
            rep.add("deleted", name=rows[0]["name"], photos_uuid=uuid)
    if rep.counts["delete_refused"]:
        rep.problems.append(f"{rep.counts['delete_refused']} deletion(s) refused (the confirmation dialog?)")
