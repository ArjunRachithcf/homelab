"""icloud-push run [--dry-run|--apply] | status | doctor | phase0 | approve-backlog | approve-vanished | ack-hold |
accept-env | rebind | forget-account

A run is a dry run unless --apply is given or config.toml says apply = true (README.md: read the first report
before you switch it on)."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import VERSION
from .config import Config, default_dir, resolve_apply
from .health import ping
from .immich import Immich, ImmichError
from .model import ICloudId
from .state import State, iso
from .sync import index_photos, rebind, run


def now() -> datetime:
    return datetime.now(timezone.utc)


def load(args) -> Config:
    path = Path(args.config) if args.config else default_dir() / "config.toml"
    if not path.exists():
        sys.exit(f"no config at {path}: copy config.example.toml there (README.md, 'Setup')")
    return Config.load(path)


def state(cfg: Config) -> State:
    return State(cfg.state_dir / "state.sqlite")


def clients(cfg: Config) -> dict[str, Immich]:
    return {a.name: Immich(cfg.immich_url, cfg.api_key(a), a.name) for a in cfg.accounts}


def photos_adapter():
    from .photos import OsxPhotos  # noqa: PLC0415 (macOS only)
    return OsxPhotos()


def host_id() -> str:
    """This Mac's hardware UUID: the state remembers which Mac it belongs to."""
    if sys.platform == "darwin":
        r = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True)
        for line in r.stdout.splitlines():
            if "IOPlatformUUID" in line:
                return line.split('"')[-2]
    p = Path("/etc/machine-id")
    return p.read_text().strip() if p.exists() else platform.node()


def env_id() -> str:
    """What the Phase 0 results rest on: a change forces dry runs until `accept-env`."""
    try:
        import osxphotos  # noqa: PLC0415
        osx = osxphotos.__version__
    except ImportError:
        osx = "none"
    return f"macOS {platform.mac_ver()[0] or platform.release()}; osxphotos {osx}; icloud-push {VERSION}"


def cmd_run(args) -> int:
    cfg = load(args)
    apply = resolve_apply(args.apply, args.dry_run, cfg)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with open(cfg.state_dir / "run.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another run is still going; skipped")
            return 0
        return _locked_run(cfg, apply)


def _locked_run(cfg: Config, apply: bool) -> int:
    started = now()
    try:
        rep = run(cfg, clients(cfg), photos_adapter(), state(cfg), started, apply, host_id(), env_id())
    except Exception as e:  # noqa: BLE001 (reported, pinged as a failure, never silent)
        print(f"run failed: {e}", file=sys.stderr)
        err = ping(cfg.healthchecks_url, False, f"icloud-push run failed: {e}")
        if err:
            print(err, file=sys.stderr)
        return 1
    path = rep.write(cfg.state_dir / "reports", now())
    print(rep.summary())
    print(f"report: {path}")
    err = ping(cfg.healthchecks_url, rep.healthy, rep.summary())
    if err:
        print(err, file=sys.stderr)
    return 0 if rep.healthy else 2


def cmd_status(args) -> int:
    cfg = load(args)
    print(json.dumps({"version": VERSION, "apply": cfg.apply, **state(cfg).summary(now())}, indent=1))
    last = cfg.state_dir / "reports" / "last.md"
    if last.exists():
        print("\n" + last.read_text().split("\n## Counts")[0])
    return 0


def cmd_doctor(args) -> int:
    """Checks what can be checked without changing anything. Prints ✓/✗ lines; exit 1 if any ✗."""
    bad = 0

    def check(ok: bool, what: str, fix: str = "") -> None:
        nonlocal bad
        bad += not ok
        print(("✓ " if ok else "✗ ") + what + ("" if ok or not fix else f"  → {fix}"))

    cfg = load(args)
    check(sys.platform == "darwin", "running on macOS", "icloud-push runs on the Mac with Photos")
    check(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}", "Python 3.11 or newer (install.sh)")
    under_launchd = os.environ.get("XPC_SERVICE_NAME", "0") not in ("0", "")
    print(("✓ " if under_launchd else "· ") + ("started by launchd: these results hold for the scheduled job"
                                                if under_launchd else "started from a terminal: permissions may differ "
                                                "for the scheduled job (README.md, Phase 0: use launchctl kickstart)"))
    for acc in cfg.accounts:
        try:
            im = Immich(cfg.immich_url, cfg.api_key(acc), acc.name)
            me = im.me()
            own = [a for a in im.assets() if a.owner_id == me["id"]]
            check(bool(own), f"Immich account {acc.name}: user {me.get('name', '?')}, {len(own)} assets")
            pinned = state(cfg).get(f"account:{acc.name}") if (cfg.state_dir / "state.sqlite").exists() else None
            check(pinned in (None, me["id"]), f"account {acc.name} is the one this job pinned",
                  "the Keychain holds another user's key")
        except (ImmichError, RuntimeError) as e:
            check(False, f"Immich account {acc.name}: {e}",
                  "URL reachable over NetBird? key with asset.read, asset.download, user.read?")
    if sys.platform == "darwin":
        try:
            lib = photos_adapter()
            items = lib.items()
            guid = sum(1 for i in items if i.cloud_guid)
            fp = sum(1 for i in items if i.fingerprint)
            shared = sum(1 for i in items if i.in_shared_library)
            check(bool(items), f"Photos library readable: {len(items)} items, {guid} with an iCloud GUID, {fp} with "
                  f"a fingerprint, {shared} in the Shared Library", "Full Disk Access for the runner (README.md)")
            check(guid > 0.9 * len(items), "most items have an iCloud GUID", "iCloud Photos on, and synced?")
            members = lib.album_members(cfg.album_delete)
            check(True, f"albums readable by AppleScript ('{cfg.album_delete}': "
                        f"{'none yet' if members is None else len(members)})")
        except Exception as e:  # noqa: BLE001
            check(False, f"Photos: {e}", "Full Disk Access, and Automation → Photos for the runner")
        r = subprocess.run(["pgrep", "-x", "Photos"], capture_output=True)
        check(r.returncode == 0, "Photos.app is running", "open Photos; add it to Login Items")
    if (cfg.state_dir / "state.sqlite").exists():
        st = state(cfg)
        check(st.get("env") in (None, env_id()), f"environment as accepted ({env_id()})",
              f"was {st.get('env')}: read a dry run's report, then `icloud-push accept-env`")
        check(st.get("host") in (None, host_id()), "the state belongs to this Mac", "`icloud-push rebind` (README.md)")
        check(not st.get("hold"), "no deletion hold", f"{st.get('hold')}: check Immich, then `icloud-push ack-hold`")
    free = shutil.disk_usage(cfg.state_dir if cfg.state_dir.exists() else Path.home()).free
    check(free > 5 * 2**30, f"{free // 2**30} GB free", "imports download originals first")
    check(bool(cfg.healthchecks_url), "health check URL set", "[health] healthchecks_url (README.md, 'Setup')")
    return 1 if bad else 0


def cmd_phase0(args) -> int:
    """Phase 0 test 2, read-only: does the iCloud identity Immich recorded resolve to the same item in Photos?"""
    cfg = load(args)
    items = photos_adapter().items()
    by_asset = {i.cloud_guid: i for i in items if i.cloud_guid}
    by_master = {i.master_guid: i for i in items if i.master_guid}
    by_fp = {i.fingerprint: i for i in items if i.fingerprint}
    sha1_of = index_photos(items, state(cfg))
    rows = []
    for acc in cfg.accounts:
        im = Immich(cfg.immich_url, cfg.api_key(acc), acc.name)
        me = im.me()
        own = sorted((a for a in im.assets() if a.owner_id == me["id"] and not a.trashed and a.visibility == "timeline"),
                     key=lambda a: a.taken_at, reverse=True)
        picked = own[:args.sample] + [a for a in own if a.kind == "video"][:3] + \
            [a for a in own if a.live_video_id][:3]
        for a in picked:
            icl = ICloudId.parse(im.icloud_id(a.id))
            if icl is None:
                rows.append((acc.name, a.name, a.kind, "none", "-", "-", "-"))
                continue
            it = by_asset.get(icl.guid) or by_master.get(icl.guid) or by_fp.get(icl.fingerprint)
            rows.append((acc.name, a.name, a.kind + (" live" if a.live_video_id else ""),
                         "yes" if icl.guid in by_asset else "no", "yes" if icl.guid in by_master else "no",
                         "yes" if icl.fingerprint in by_fp else "no",
                         "-" if it is None or it.uuid not in sha1_of else ("yes" if sha1_of[it.uuid] == a.sha1 else
                                                                            "no")))
    print(f"{'account':10} {'name':28} {'kind':11} {'asset GUID':10} {'master GUID':11} {'fingerprint':11} same SHA-1")
    for r in rows:
        print(f"{r[0]:10} {r[1][:28]:28} {r[2]:11} {r[3]:10} {r[4]:11} {r[5]:11} {r[6]}")
    found = sum("yes" in r[3:6] for r in rows)
    print(f"\n{found}/{len(rows)} found by a GUID or the fingerprint. Nearly all yes: the design holds; note which "
          "column hits (README.md Phase 0 test 2). 'no' for photos you know are in iCloud: stop there.")
    return 0


def cmd_approve_backlog(args) -> int:
    cfg = load(args)
    st = state(cfg)
    if not st.get("baseline_at"):
        sys.exit("no real run yet: the backlog is fixed by the first `icloud-push run --apply`")
    st.put("backlog_approved", 1)
    st.event("backlog_approved", now())
    print(f"approved: what Immich had before {st.get('baseline_at')} is imported, import_limit per run")
    return 0


def cmd_approve_vanished(args) -> int:
    cfg = load(args)
    st = state(cfg)
    n = st.approve_vanished(None if args.all else args.sha1)
    st.event("vanished_approved", now(), detail=f"{n} holder(s)")
    print(f"{n} vanished asset(s) approved as deleted: staged after the grace period")
    return 0


def cmd_ack_hold(args) -> int:
    cfg = load(args)
    st = state(cfg)
    print(f"hold was: {st.get('hold') or 'none'}")
    st.drop("hold")
    st.put("hold_acked_at", iso(now()))
    st.put("ask_absent", 1)  # the next run asks Immich about each vanished asset once, instead of holding again
    st.event("hold_acked", now())
    print("the next run checks each missing asset; anything vanished still needs `approve-vanished`")
    return 0


def cmd_accept_listing(args) -> int:
    cfg = load(args)
    st = state(cfg)
    keys = [r[0] for r in st.q("SELECT key FROM meta WHERE key LIKE 'last_count:%' OR key='last_photos_count'")]
    for k in keys:
        print(f"{k} was {st.get(k)}: forgotten, the next real run sets it again")
        st.drop(k)
    st.event("listing_accepted", now(), detail=", ".join(keys))
    return 0


def cmd_accept_env(args) -> int:
    cfg = load(args)
    st = state(cfg)
    print(f"accepted: {env_id()} (was {st.get('env')})")
    st.put("env", env_id())
    st.event("env_accepted", now(), detail=env_id())
    return 0


def cmd_rebind(args) -> int:
    cfg = load(args)
    st = state(cfg)
    if st.outbox_open("delete", "staged"):
        sys.exit("deletions are staged on the old Mac: finish them there (or empty the album) first")
    got = rebind(st, photos_adapter(), host_id(), now())
    print(f"links moved to this Mac's library: {got['moved']}; without an iCloud GUID match: {got['unmatched']}")
    return 0


def cmd_forget_account(args) -> int:
    cfg = load(args)
    n = state(cfg).forget_owner(args.user_id)
    print(f"forgot {n} asset(s) of Immich user {args.user_id}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="icloud-push", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="config.toml (default: ~/Library/Application Support/icloud-push/config.toml)")
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="one run (a dry run unless --apply or apply = true)")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="report only, even if config says apply = true")
    g.add_argument("--apply", action="store_true", help="make the changes")
    sub.add_parser("status", help="what the state holds, and the last report's summary")
    sub.add_parser("doctor", help="check permissions, Photos, Immich and settings without changing anything")
    s = sub.add_parser("phase0", help="Phase 0 test 2: do Immich's iCloud identities resolve in Photos?")
    s.add_argument("--sample", type=int, default=20)
    sub.add_parser("approve-backlog", help="import what Immich had before the first real run")
    v = sub.add_parser("approve-vanished", help="treat assets gone without passing Immich's trash as deleted")
    v.add_argument("sha1", nargs="*", help="contents (the report's sha1 column)")
    v.add_argument("--all", action="store_true")
    sub.add_parser("ack-hold", help="lift a deletion hold after checking Immich")
    sub.add_parser("accept-listing", help="accept a smaller listing as real (after checking Immich and Photos)")
    sub.add_parser("accept-env", help="accept a new macOS or osxphotos version after a dry run")
    sub.add_parser("rebind", help="take over the state on a new Mac (links by iCloud GUID)")
    f = sub.add_parser("forget-account", help="drop the assets of an Immich user no longer configured")
    f.add_argument("user_id")
    args = p.parse_args(argv)
    if args.cmd == "approve-vanished" and not (args.all or args.sha1):
        p.error("approve-vanished: give contents or --all")
    return {"run": cmd_run, "status": cmd_status, "doctor": cmd_doctor, "phase0": cmd_phase0,
            "approve-backlog": cmd_approve_backlog, "accept-listing": cmd_accept_listing, "approve-vanished": cmd_approve_vanished, "ack-hold": cmd_ack_hold,
            "accept-env": cmd_accept_env, "rebind": cmd_rebind, "forget-account": cmd_forget_account}[args.cmd](args)
