"""One run: list both Immich accounts, read the Photos library, match each content (one SHA-1) to its iCloud item,
import what iCloud lacks, and keep the job's two albums exact: "From Immich" (imports still to move to the Shared
Library) and "Deleted in Immich" (iCloud items whose photo is gone from Immich: you delete them on your iPhone).
Pure logic against the adapters (Immich, Photos) and the state, so tests run anywhere.

Safety rules (README.md, "Safety rules"; tests/unit/test_icloud_push.py checks each):
 1. Never writes to Immich (the client has no such call) and never deletes a photo itself.
 2. An item is staged for deletion only with an exact link (same iCloud GUID, fingerprint or SHA-1, or imported by
    this job), when no configured account still has the content (trash or a vanish you approved), after the grace
    period counted from the later of the deletion and the link, and never while another linked content is present.
 3. A doubtful listing stops the run before anything changes: an Immich or Photos error, an empty listing, one below
    min_listing_ratio of the last, an account whose key now belongs to someone else, a clock off by minutes, the state
    of another Mac. Many disappearances at once hold deletions until `ack-hold`.
 4. Staging is limited per 24 h and per 30 days; the deletion album only ever holds what is due.
 5. No resurrection: a content linked once and then deleted in iCloud, or found in Recently Deleted, is never
    imported. Phone uploads after the first real run are never imported (iCloud had them).
 6. The Locked Folder is never read; the archive keeps an iCloud copy but never brings one.
 7. A dry run changes nothing but caches, pins and the run clock (last run, catch-up wait).
"""
from __future__ import annotations

import hashlib
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path, PurePath
from typing import Protocol

from .immich import LISTED, ImmichError
from .model import Content, ICloudId, PhotosItem, parse_time, stem
from .report import Report
from .state import EXACT, State, iso

PROBABLE_SECONDS = 2
RECENTLY_DELETED = timedelta(days=30)


class PhotosLibrary(Protocol):
    def items(self) -> list[PhotosItem]: ...
    def trashed(self) -> list[PhotosItem]: ...
    def import_files(self, groups: list[list[Path]], album: str) -> list[tuple[str, str | None, str]]: ...
    def album_members(self, album: str) -> set[str] | None: ...
    def album_add(self, album: str, uuids: list[str]) -> None: ...
    def album_remove(self, album: str, uuids: list[str]) -> None: ...


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def index_photos(items: list[PhotosItem], st: State) -> dict[str, str]:
    """SHA-1 of every local original (cached by path, size and mtime). Items without one are simply not in it: the
    iCloud GUID and fingerprint match them instead."""
    out = {}
    for it in items:
        try:
            s = it.original.stat() if it.original else None
        except OSError:
            s = None
        if s is None:
            continue
        h = st.cached_sha1(it.uuid, str(it.original), s.st_size, s.st_mtime)
        if h is None:
            try:
                h = sha1_file(it.original)
            except OSError:
                continue
            st.cache_sha1(it.uuid, str(it.original), s.st_size, s.st_mtime, h)
        out[it.uuid] = h
    return out


class Photos:
    """Indexes over one reading of the library."""
    def __init__(self, items: list[PhotosItem], trashed: list[PhotosItem], sha1_of: dict[str, str]):
        self.live = {it.uuid: it for it in items}
        self.trashed_uuids = {it.uuid for it in trashed}
        self.guid, self.fp, self.sha1 = {}, {}, {}
        self.t_guid, self.t_fp, self.t_sha1 = {}, {}, {}
        self.by_stem: dict[tuple[str, str], list[PhotosItem]] = {}
        for group, (g, f, s) in ((items, (self.guid, self.fp, self.sha1)), (trashed, (self.t_guid, self.t_fp,
                                                                                     self.t_sha1))):
            for it in group:
                for gu in it.guids:
                    g.setdefault(gu, []).append(it)
                if it.fingerprint:
                    f.setdefault(it.fingerprint, []).append(it)
                if it.uuid in sha1_of:
                    s.setdefault(sha1_of[it.uuid], []).append(it)
        for it in items:
            self.by_stem.setdefault((stem(it.name), it.kind), []).append(it)

    def exact(self, c: Content, trash: bool = False) -> list[tuple[PhotosItem, str]]:
        g, f, s = (self.t_guid, self.t_fp, self.t_sha1) if trash else (self.guid, self.fp, self.sha1)
        hits = []
        for icl in sorted(c.icloud, key=lambda i: i.guid):
            hits += [(it, "guid") for it in g.get(icl.guid, [])]
            hits += [(it, "fingerprint") for it in f.get(icl.fingerprint, [])]
        hits += [(it, "sha1") for it in s.get(c.sha1, [])]
        seen, out = set(), []
        for it, how in hits:
            if it.uuid not in seen:
                seen.add(it.uuid)
                out.append((it, how))
        return out

    def probable(self, c: Content) -> PhotosItem | None:
        """Same stem (IMG_1234.HEIC ~ IMG_1234.jpeg), same kind, taken within 2 s: likely the same photo, edited."""
        for a in c.assets:
            for it in self.by_stem.get((stem(a.name), a.kind), []):
                if abs((it.taken_at - a.taken_at).total_seconds()) <= PROBABLE_SECONDS:
                    return it
        return None


def run(cfg, clients: dict, photos: PhotosLibrary, st: State, now: datetime, apply: bool, host: str = "",
        env: str = "") -> Report:
    rep = Report(now, apply)

    # 1. preflight: anything doubtful stops here, before any change
    if host:
        known = st.get("host")
        if known is None:
            st.put("host", host)
        elif known != host:
            return rep.guard(f"this state belongs to another Mac ({known}); on a new Mac run `icloud-push rebind` "
                             "(README.md, 'Moving to another Mac'), and never run two Macs at once")
    if env:
        known = st.get("env")
        if known is None:
            st.put("env", env)
        elif known != env and apply:
            apply = rep.apply = False
            rep.problems.append(f"macOS, osxphotos or icloud-push changed ({known} → {env}): this run is a dry run. "
                                "Run `icloud-push doctor`, read the report, then `icloud-push accept-env`")
    pinned: dict[str, str] = {}
    listed: dict[str, object] = {}
    for acc in cfg.accounts:
        im = clients[acc.name]
        try:
            me = im.me()
        except ImmichError as e:
            return rep.guard(f"Immich ({acc.name}): {e}")
        uid = me["id"]
        known = st.get(f"account:{acc.name}")
        if known is None:
            st.put(f"account:{acc.name}", uid)
            rep.notes.append(f"account {acc.name!r} is Immich user {me.get('name', '?')} from now on")
        elif known != uid:
            return rep.guard(f"the key for account {acc.name!r} now belongs to another Immich user: put the right key "
                             "in the Keychain (README.md, 'Setup')")
        if uid in pinned.values():
            return rep.guard(f"accounts {sorted(n for n, u in pinned.items() if u == uid) + [acc.name]} are the same "
                             "Immich user")
        pinned[acc.name] = uid
        skew = abs((im.server_time - now).total_seconds()) / 60 if im.server_time else 0
        if skew > cfg.max_clock_skew_minutes:
            return rep.guard(f"this Mac's clock is {skew:.0f} min off Immich's: every grace period would be wrong")
        try:
            own = [a for a in im.assets() if a.owner_id == uid]  # partners' assets are listed too: not theirs here
        except ImmichError as e:
            return rep.guard(f"Immich ({acc.name}): {e}")
        last = int(st.get(f"last_count:{acc.name}") or 0)
        rep.counts[f"immich_{acc.name}"] = len(own)
        if not own or (last and len(own) < cfg.min_listing_ratio * last):
            return rep.guard(f"Immich listed {len(own)} assets for {acc.name}, last run {last}: looks broken. If the "
                             "drop is real (an emptied trash), `icloud-push accept-listing`")
        for a in own:
            listed[a.id] = a
    try:
        items, trashed = photos.items(), photos.trashed()
    except Exception as e:  # noqa: BLE001 (osxphotos, permissions, a locked library: all mean "don't act")
        return rep.guard(f"Photos library unreadable: {e}")
    last = int(st.get("last_photos_count") or 0)
    rep.counts["photos_items"], rep.counts["photos_recently_deleted"] = len(items), len(trashed)
    if not items or (last and len(items) < cfg.min_listing_ratio * last):
        return rep.guard(f"Photos listed {len(items)} items, last run {last}: looks broken. If the drop is real, "
                         "`icloud-push accept-listing`")

    # caches and clocks, kept by dry runs too
    _fetch_icloud_ids(clients, listed, st, now, rep)
    sha1_of = index_photos(items + trashed, st)
    prev = st.get("last_run_at")
    if prev and now - parse_time(prev) > timedelta(hours=cfg.settle_after_gap_hours):
        st.put("settle_until", iso(now + timedelta(hours=cfg.settle_hours)))
        rep.notes.append(f"no run for {now - parse_time(prev)}: Photos catches up first, imports wait "
                         f"{cfg.settle_hours:g} h")
    st.put("last_run_at", iso(now))
    if apply and st.get("baseline_at") is None:
        st.put("baseline_at", iso(now))
        rep.notes.append("first real run: what Immich had until now is the backlog (`icloud-push approve-backlog`); "
                         "later phone uploads are never imported, iCloud has them")

    # 2. the plan, in one transaction: a dry run rolls it back
    with st.tx(keep=apply):
        lib = Photos(items, trashed, sha1_of)
        plan = _plan(cfg, clients, st, now, rep, pinned, listed, lib)
        if apply:
            for name, uid in pinned.items():
                st.put(f"last_count:{name}", sum(1 for a in listed.values() if a.owner_id == uid))
            st.put("last_photos_count", len(items))
    if not apply:
        return rep

    # 3. changes, each written to the outbox first
    if plan["import"]:
        _import(cfg, clients, photos, st, now, rep, plan["import"])
    _deletion_album(cfg, photos, st, now, rep, plan["due"], plan["room"], lib)
    _import_album(cfg, photos, st, now, rep, lib)
    return rep


def _fetch_icloud_ids(clients, listed, st, now, rep) -> None:
    """The iCloud identity of each asset, read once (it never changes) and cached. "None" (no identity) is read again
    while the upload is under a week old: the app may record it after the upload."""
    have = st.icloud_ids()
    failed = streak = 0
    for a in listed.values():
        fresh = now - a.uploaded_at < timedelta(days=7)
        if a.trashed or (a.id in have and (have[a.id] is not None or not fresh)):
            continue
        try:
            st.cache_icloud_id(a.id, clients[a.account].icloud_id(a.id), now)
            streak = 0
        except ImmichError:
            failed += 1
            streak += 1
            if streak >= 5:
                rep.problems.append("Immich stopped answering while reading iCloud identities: the rest wait")
                break
    if failed:
        rep.problems.append(f"{failed} iCloud identities unreadable from Immich: those photos wait")


def _hold(st, why: str, now, rep) -> None:
    if not st.get("hold"):
        st.put("hold", f"{why} ({iso(now)})")
        st.event("hold", now, detail=why)


def _plan(cfg, clients, st: State, now, rep, pinned, listed, lib: Photos) -> dict:
    owners = {uid: name for name, uid in pinned.items()}
    ids = st.icloud_ids()

    # imports tried before a crash: found in Photos, or failed
    for row in st.outbox_open("import"):
        hit = lib.sha1.get(row["sha1"])
        if hit:
            st.link(row["sha1"], hit[0].uuid, "imported", now, hit[0].any_guid, hit[0].in_shared_library)
            st.outbox_end(row["id"], "done", now, uuid=hit[0].uuid)
            st.event("imported", now, row["sha1"], hit[0].uuid, "found after an interrupted run")
            st.clear_failure(row["sha1"])
        else:
            st.outbox_end(row["id"], "refused", now, "not in Photos after an interrupted import")
            st.failed(row["sha1"], "interrupted import", now)

    # an import refused for a lost report but done after all: found by its bytes within a week
    linked_sha1 = {l["sha1"] for l in st.links()}
    for row in st.ended_since("import", "refused", now - timedelta(days=7)):
        hit = lib.sha1.get(row["sha1"])
        if hit and row["sha1"] not in linked_sha1:
            st.link(row["sha1"], hit[0].uuid, "imported", now, hit[0].any_guid, hit[0].in_shared_library)
            st.event("imported", now, row["sha1"], hit[0].uuid, "found after its import was reported as failed")
            st.clear_failure(row["sha1"])
            linked_sha1.add(row["sha1"])

    # Immich's side: every listed asset is a holder of its content
    contents: dict[str, Content] = {}
    for a in listed.values():
        state = "trashed" if a.trashed else "unknown" if a.offline else "present"
        reason = {"trashed": "in Immich's trash", "unknown": "offline in Immich", "present": None}[state]
        if st.set_holder(a.id, a.owner_id, a.sha1, state, reason, now):
            st.event("holder_gone", now, a.sha1, detail=f"{a.account}: {a.name} ({reason})")
        st.upsert_content(a.sha1, a.name, a.taken_at, a.kind, now)
        if not a.trashed:
            c = contents.setdefault(a.sha1, Content(a.sha1))
            c.assets.append(a)
            icl = ICloudId.parse(ids.get(a.id))
            if icl:
                c.icloud.add(icl)

    # holders no longer listed: asked one by one (the listing can skip), unless suspiciously many
    unlisted = [h for h in st.holders().values() if h["immich_id"] not in listed and h["owner_id"] in owners]
    absent = [h for h in unlisted if h["state"] in ("present", "unknown")]
    asked_after_ack = st.get("ask_absent") == "1"
    gone_kind = "holder_gone_after_ack" if asked_after_ack else "holder_gone"  # acknowledged: not counted again
    if len(absent) > cfg.mass_gone_limit and not asked_after_ack:
        _hold(st, f"{len(absent)} Immich assets disappeared from the listing at once", now, rep)
    else:
        st.drop("ask_absent")
        # a trashed asset that leaves the listing is usually an emptied trash; asked too, in case it was restored
        # and then moved to the Locked Folder (readable, not listed: vanished, which needs your approval)
        for h in absent + [h for h in unlisted if h["state"] == "trashed"]:
            try:
                cur = clients[owners[h["owner_id"]]].asset(h["immich_id"])
            except ImmichError as e:
                st.set_holder(h["immich_id"], h["owner_id"], h["sha1"], "unknown", f"Immich: {e}", now)
                rep.problems.append(f"Immich state of an asset unknown ({e}): not counted as deleted")
                continue
            if cur is None:
                if h["state"] == "trashed":
                    # emptied from the trash: still a deletion through the trash. (Restored and moved to the Locked
                    # Folder between two runs answers the same; a run that saw it restored knows better.)
                    continue
                state, reason = "vanished", "not readable: deleted for good, or moved to the Locked Folder"
            elif cur.trashed:
                state, reason = "trashed", "in Immich's trash"
            elif cur.visibility in LISTED:
                state, reason = ("unknown", "offline in Immich") if cur.offline else ("present", None)
            else:
                state, reason = "vanished", f"moved to {cur.visibility}"
            if st.set_holder(h["immich_id"], h["owner_id"], h["sha1"], state, reason, now):
                st.event(gone_kind, now, h["sha1"], detail=reason)
    strangers = sum(1 for h in st.holders().values() if h["owner_id"] not in owners)
    if strangers:
        rep.notes.append(f"{strangers} asset(s) of an account no longer configured keep their photos alive "
                         "(`icloud-push forget-account` to drop them)")

    # each content: present while any configured account has it (or an unconfigured one might)
    by_sha1: dict[str, list] = {}
    for h in st.holders().values():
        by_sha1.setdefault(h["sha1"], []).append(h)
    for sha1 in st.contents():
        hs = by_sha1.get(sha1, [])
        if not hs or any(h["state"] in ("present", "unknown") or h["owner_id"] not in owners for h in hs):
            if st.set_content(sha1, "present", None, None, False) == "gone":
                st.event("restored_in_immich", now, sha1)
            continue
        since = max(h["since"] for h in hs)
        reasons = sorted({h["reason"] or h["state"] for h in hs})
        approval = any(h["state"] == "vanished" and not h["approved"] for h in hs)
        if st.set_content(sha1, "gone", since, "; ".join(reasons), approval) == "present":
            st.event("gone_from_immich", now, sha1, detail="; ".join(reasons))
    cstate = st.contents()

    # many disappearances within 24 h hold deletions until you look (sticky: `ack-hold`)
    acked = st.get("hold_acked_at")
    window = max(now - timedelta(hours=24), parse_time(acked)) if acked else now - timedelta(hours=24)
    gone_24h = st.events_since("holder_gone", window)
    if gone_24h > cfg.mass_gone_limit:
        _hold(st, f"{gone_24h} Immich assets went within 24 h (limit {cfg.mass_gone_limit})", now, rep)
    if st.get("hold"):
        rep.problems.append(f"deletions on hold: {st.get('hold')}. Check Immich, then `icloud-push ack-hold`")

    # Photos' side of every link
    staged = {r["photos_uuid"]: r for r in st.outbox_open("delete", "staged")}
    ended = set()
    for l in st.links():
        sha1, uuid, s = l["sha1"], l["photos_uuid"], l["photos_state"]
        gone = cstate.get(sha1) is not None and cstate[sha1]["state"] == "gone"
        it = lib.live.get(uuid)
        if it is not None:
            st.update_link_info(uuid, it.any_guid, it.in_shared_library)
            if s in ("missing", "deleted_by_job"):
                st.set_link_state(sha1, uuid, "kept" if gone else "present", now)
                st.event("restored_in_icloud", now, sha1, uuid, "kept for good" if gone else "")
            elif s == "kept" and not gone:
                st.set_link_state(sha1, uuid, "present", now)
        elif s == "present":
            row = staged.get(uuid)
            if row is not None and l["how"] in EXACT:
                st.set_link_state(sha1, uuid, "deleted_by_job", now)
                if uuid not in ended:
                    ended.add(uuid)
                    st.outbox_end(row["id"], "done", now)
                    st.event("deleted", now, sha1, uuid, f"by you from the album; in Recently Deleted until "
                                                         f"{iso(now + RECENTLY_DELETED)}")
                    rep.add("deleted", name=cstate[sha1]["name"] if sha1 in cstate else "?", photos_uuid=uuid)
            else:
                st.set_link_state(sha1, uuid, "missing", now)
                st.event("deleted_in_icloud", now, sha1, uuid, l["how"])
        elif s == "kept":
            st.set_link_state(sha1, uuid, "missing", now)
    links_of: dict[str, list] = {}
    for l in st.links():
        links_of.setdefault(l["sha1"], []).append(l)

    # match every content still in Immich
    baseline = parse_time(st.get("baseline_at")) if st.get("baseline_at") else None
    failures = st.failures()
    ready = []
    for c in sorted(contents.values(), key=lambda c: (c.main.taken_at, c.sha1)):
        main = c.main
        entry = dict(name=main.name, taken=main.taken_at, accounts=",".join(c.accounts))
        ls = links_of.get(c.sha1, [])
        if any(l["photos_state"] in ("present", "kept") and l["how"] in EXACT for l in ls):
            rep.counts["linked"] += 1
            continue
        pending = any(a.id not in ids for a in c.assets)
        # exact matches first, whatever is remembered: an item re-added to iCloud, restored from Recently Deleted,
        # or a probable match that turns out exact. Tombstoned items aren't live, so they can't match here.
        hits = lib.exact(c)
        if hits:
            for it, how in hits:
                if not st.link(c.sha1, it.uuid, how, now, it.any_guid, it.in_shared_library):
                    st.upgrade_link(c.sha1, it.uuid, how)
            rep.counts["linked_new"] += 1
            continue
        if any(l["photos_state"] in ("present", "kept") for l in ls):  # a probable match still there
            rep.counts["probable_kept"] += 1
            continue
        reimport = False
        if ls:
            if all(l["photos_state"] == "deleted_by_job" for l in ls):
                since = max(parse_time(l["missing_since"]) for l in ls)
                if now - since < RECENTLY_DELETED:
                    rep.add("restore_in_icloud", **entry, before=since + RECENTLY_DELETED)
                    continue
                reimport = True  # back in Immich after its iCloud copy expired
            else:
                rep.add("deleted_in_icloud", **entry)
                continue
        if not reimport:
            hits = lib.exact(c, trash=True)
            if hits:
                for it, _ in hits:
                    st.link(c.sha1, it.uuid, "trash", now, it.any_guid, None, state="missing")
                rep.add("in_recently_deleted", **entry)
                continue
            if pending:  # its iCloud identity may still match exactly: no guessing until it is read
                rep.counts["pending_icloud_id"] += 1
                continue
            near = lib.probable(c)
            if near is not None:
                st.link(c.sha1, near.uuid, "probable", now, near.any_guid, near.in_shared_library)
                rep.add("probable", **entry, photos_name=near.name)
                continue
        if not c.on_timeline:
            rep.counts["archived_only"] += 1
            continue
        if all(a.offline for a in c.assets):
            rep.counts["offline_only"] += 1
            continue
        if pending:
            rep.counts["pending_icloud_id"] += 1
            continue
        backlog = not reimport and (baseline is None or c.first_uploaded_at < baseline)
        if c.icloud and not backlog and not reimport:
            rep.add("unresolved", **entry)
            continue
        if now - c.uploaded_at < timedelta(hours=cfg.import_min_age_hours):
            rep.counts["too_young"] += 1
            continue
        f = failures.get(c.sha1)
        if f and f["attempts"] >= cfg.import_max_attempts:
            rep.add("set_aside", **entry, error=f["error"])
            continue
        if backlog and st.get("backlog_approved") != "1":
            rep.add("backlog", **entry)
            for acc in c.accounts:
                rep.counts[f"backlog_{acc}"] += 1
            continue
        ready.append(c)
        rep.add("import_candidates", **entry, live=bool(main.live_video_id),
                why="back in Immich" if reimport else "backlog" if backlog else "not from an iPhone")

    if rep.counts["restore_in_icloud"]:
        rep.problems.append(f"{rep.counts['restore_in_icloud']} photo(s) deleted from iCloud through the album are back "
                            "in Immich: restore them from Recently Deleted on your iPhone (report: restore_in_icloud)")
    todo = ready
    settle = st.get("settle_until")
    if not cfg.imports:
        todo = []
    elif settle and now < parse_time(settle):
        rep.notes.append(f"imports wait until {settle}: Photos is catching up after a gap")
        todo = []
    else:
        room = max(0, min(cfg.import_limit, cfg.import_per_day - st.started_since("import", now - timedelta(days=1))))
        todo = ready[:room]
        if len(ready) > room:
            rep.notes.append(f"{len(ready) - room} more to import in later runs (import_limit {cfg.import_limit}, "
                             f"import_per_day {cfg.import_per_day})")

    # deletions due
    alive_uuids = {l["photos_uuid"] for l in st.links() if l["photos_state"] in ("present", "kept")
                   and cstate.get(l["sha1"]) is not None and cstate[l["sha1"]]["state"] == "present"}
    due: dict[str, dict] = {}
    grace = timedelta(hours=cfg.delete_grace_hours)
    for l in st.links():
        c = cstate.get(l["sha1"])
        if l["how"] not in EXACT or l["photos_state"] != "present" or c is None or c["state"] != "gone":
            continue
        entry = dict(name=c["name"], why=c["gone_reason"])
        if l["photos_uuid"] in alive_uuids:
            rep.add("delete_held", **entry, held="the same iCloud item holds a photo still in Immich")
            continue
        if c["needs_approval"]:
            rep.add("vanished_needs_approval", **entry, sha1=l["sha1"])
            continue
        due_at = max(parse_time(c["gone_since"]), parse_time(l["linked_at"])) + grace
        if due_at > now:
            if due_at <= now + timedelta(hours=24):
                rep.add("deleting_soon", **entry, staged_from=due_at)
            continue
        due.setdefault(l["photos_uuid"], {**entry, "sha1": l["sha1"], "due_at": due_at})
    if not cfg.deletions or st.get("hold"):
        if due:
            rep.notes.append(f"{len(due)} deletion(s) due but not staged ({'on hold' if st.get('hold') else 'deletions = false'})")
        due = {}
    room = max(0, min(cfg.delete_per_day - st.started_since("delete", now - timedelta(days=1)),
                      cfg.delete_per_30_days - st.started_since("delete", now - timedelta(days=30))))
    staged_now = {r["photos_uuid"] for r in st.outbox_open("delete", "staged")}
    fresh = sorted((u for u in due if u not in staged_now), key=lambda u: due[u]["due_at"])
    for u in fresh[room:]:
        rep.add("delete_held", name=due[u]["name"], why=due[u]["why"], held="limit reached; later runs go on")
    for u in [u for u in due if u in staged_now] + fresh[:room]:
        rep.add("delete_staged", name=due[u]["name"], why=due[u]["why"], photos_uuid=u)
    return {"import": todo, "due": due, "room": room}


def _import(cfg, clients, photos, st, now, rep, todo: list[Content]) -> None:
    """Download each content (its main asset, a Live Photo with its motion part under the same stem) into its own
    folder, date the files like the photo (Photos dates files without EXIF by it), import into the album."""
    work = cfg.state_dir / "incoming"
    shutil.rmtree(work, ignore_errors=True)
    groups, owners = [], []
    for c in todo:
        a = c.main
        im = clients[a.account]
        d = work / c.sha1
        d.mkdir(parents=True)
        try:
            files = [d / PurePath(a.name).name]
            im.download(a.id, files[0], a.sha1)
            if a.live_video_id:
                motion = im.asset(a.live_video_id)
                if motion is None:
                    raise ImmichError("its motion part is not readable")
                files.append(d / (files[0].stem + PurePath(motion.name).suffix))
                im.download(motion.id, files[1], motion.sha1)
            t = a.taken_at.timestamp()
            for f in files:
                os.utime(f, (t, t))
        except (ImmichError, OSError) as e:
            st.failed(c.sha1, str(e), now)
            rep.add("import_failed", name=a.name, reason=str(e))
            continue
        groups.append(files)
        owners.append(c)
    if not groups:
        return
    rows = [st.outbox_start("import", "tried", now, sha1=c.sha1) for c in owners]
    try:
        results = photos.import_files(groups, cfg.album_import)
    except Exception as e:  # noqa: BLE001
        for c, r in zip(owners, rows):
            st.outbox_end(r, "refused", now, f"import failed: {e}")
            st.failed(c.sha1, str(e), now)
        rep.problems.append(f"Photos import failed: {e}")
        return
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for c, r, (status, uuid, detail) in zip(owners, rows, results):
        if status == "imported" and uuid:
            st.link(c.sha1, uuid, "imported", now)
            st.outbox_end(r, "done", now, uuid=uuid)
            st.event("imported", now, c.sha1, uuid, c.main.name)
            st.clear_failure(c.sha1)
            rep.add("imported", name=c.main.name, photos_uuid=uuid)
        else:
            st.outbox_end(r, "refused", now, f"{status}: {detail}")
            st.failed(c.sha1, f"{status}: {detail}", now)
            rep.add("import_failed", name=c.main.name, reason=f"{status}: {detail}")


def _deletion_album(cfg, photos, st, now, rep, due: dict, room: int, lib: Photos) -> None:
    """The album holds exactly what is due: new items added (outbox first), anything no longer due or put there by
    someone else taken out. You delete the album's items on your iPhone; the next run sees them gone."""
    album = cfg.album_delete
    staged = {r["photos_uuid"]: r for r in st.outbox_open("delete", "staged")}
    keep = [u for u in staged if u in due]
    cancel = [r for u, r in staged.items() if u not in due]
    fresh = sorted((u for u in due if u not in staged), key=lambda u: due[u]["due_at"])[:room]
    try:
        members = photos.album_members(album) or set()
        if not members and not keep and not fresh and not cancel:
            return
        strangers = members - set(keep) - set(fresh)
        if strangers:
            photos.album_remove(album, sorted(strangers))
        for r in cancel:
            st.outbox_end(r["id"], "cancelled", now, "no longer due (back in Immich, held, or deletions off)")
            st.event("unstaged", now, r["sha1"], r["photos_uuid"])
        listed_cancel = {r["photos_uuid"] for r in cancel}
        if strangers - listed_cancel:
            rep.problems.append(f"{len(strangers - listed_cancel)} item(s) in '{album}' were not due for deletion "
                                "and were taken out: only this job fills that album")
        for u in fresh:
            st.outbox_start("delete", "staged", now, sha1=due[u]["sha1"], uuid=u)
            st.event("staged", now, due[u]["sha1"], u, due[u]["why"])
        add = [u for u in keep + fresh if u not in members and u in lib.live]
        if add:
            photos.album_add(album, add)
    except Exception as e:  # noqa: BLE001 (the next run makes the album right again)
        rep.problems.append(f"album '{album}': {e}")
        return
    waiting = st.outbox_open("delete", "staged")
    if waiting:
        oldest = min(parse_time(r["first_at"]) for r in waiting)
        rep.notes.append(f"{len(waiting)} item(s) in '{album}': open it on your iPhone, check them, select all, "
                         "delete")
        if now - oldest > timedelta(days=cfg.remind_after_days):
            rep.problems.append(f"'{album}' has waited since {iso(oldest)}: delete its items on your iPhone")


def _import_album(cfg, photos, st, now, rep, lib: Photos) -> None:
    """Imports wait in their album until they are in the Shared Library (you move them on your iPhone); moved ones
    are taken out, so the album is the to-do list."""
    if cfg.move_method == "off":
        return
    todo, done, oldest = set(), set(), None
    for l in st.links():
        it = lib.live.get(l["photos_uuid"])
        if l["how"] != "imported" or l["photos_state"] != "present" or it is None:
            continue
        if it.in_shared_library:
            done.add(it.uuid)
        elif it.in_shared_library is False:
            todo.add(it.uuid)
            t = parse_time(l["linked_at"])
            oldest = t if oldest is None or t < oldest else oldest
    try:
        members = photos.album_members(cfg.album_import) or set()
        if members & done:
            photos.album_remove(cfg.album_import, sorted(members & done))
        if todo - members:
            photos.album_add(cfg.album_import, sorted(todo - members))
    except Exception as e:  # noqa: BLE001
        rep.problems.append(f"album '{cfg.album_import}': {e}")
        return
    rep.counts["moved_to_shared"] = len(done)
    if todo:
        rep.notes.append(f"{len(todo)} import(s) in '{cfg.album_import}': on your iPhone, select all, Move to Shared "
                         "Library")
        if oldest and now - oldest > timedelta(days=cfg.remind_after_days):
            rep.problems.append(f"'{cfg.album_import}' has waited since {iso(oldest)}: move its items to the Shared "
                                "Library")


def rebind(st: State, photos: PhotosLibrary, host: str, now: datetime) -> dict:
    """On a new Mac: Photos uuids are per library, iCloud GUIDs are not. Re-points every link (and staged deletion)
    by its GUID, forgets the old Mac's SHA-1 cache, and takes this Mac as the state's home."""
    items = photos.items() + photos.trashed()
    by_guid = {it.any_guid: it.uuid for it in items if it.any_guid}
    moved = unmatched = 0
    with st.tx(keep=True):
        seen = {}
        for l in st.links():
            seen.setdefault(l["photos_uuid"], l["cloud_guid"])
        for old, guid in seen.items():
            new = by_guid.get(guid) if guid else None
            if new is None:
                unmatched += 1
            elif new != old:
                st.rebind(old, new)
                st.q("UPDATE outbox SET photos_uuid=? WHERE photos_uuid=?", new, old)
                moved += 1
        st.q("DELETE FROM photos_index")
        st.put("host", host)
        st.event("rebind", now, detail=f"{moved} moved, {unmatched} without a match")
    return {"moved": moved, "unmatched": unmatched}
