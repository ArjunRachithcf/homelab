"""icloud-push run [--dry-run|--apply] | status | doctor | phase0-sha1 [--sample N]

A run is a dry run unless --apply is given or config.toml says apply = true (README.md: read the first report
before you switch it on)."""
from __future__ import annotations

import argparse
import fcntl
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import VERSION
from .config import Config, default_dir
from .health import ping
from .immich import Immich, ImmichError
from .state import State
from .sync import index_photos, probable_match, run


def now() -> datetime:
    return datetime.now(timezone.utc)


def load(args) -> Config:
    path = Path(args.config) if args.config else default_dir() / "config.toml"
    if not path.exists():
        sys.exit(f"no config at {path}: copy config.example.toml there (README.md, 'Setup')")
    return Config.load(path)


def photos_adapter(cfg):
    from .photos import OsxPhotos  # noqa: PLC0415
    return OsxPhotos(cfg.confirm_timeout_s)


def cmd_run(args) -> int:
    cfg = load(args)
    apply = args.apply or (cfg.apply and not args.dry_run)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    lock = open(cfg.state_dir / "run.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another run is still going; skipped")
        return 0
    st = State(cfg.state_dir / "state.sqlite")
    started = now()
    try:
        rep = run(cfg, Immich(cfg.immich_url, cfg.api_key()), photos_adapter(cfg), st, started, apply)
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
    st = State(cfg.state_dir / "state.sqlite")
    print(json.dumps({"version": VERSION, "apply": cfg.apply, **st.summary(now())}, indent=1))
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
    try:
        key = cfg.api_key()
        check(True, "Immich API key in the Keychain")
    except RuntimeError as e:
        check(False, str(e))
        key = ""
    if key:
        im = Immich(cfg.immich_url, key)
        try:
            me = im.me()
            check(True, f"Immich answers ({cfg.immich_url}) for account {me.get('name', '?')}")
            n = len(im.assets())
            check(n > 0, f"Immich lists {n} assets on the timeline and in the archive")
        except ImmichError as e:
            check(False, f"Immich: {e}", "URL reachable over NetBird? key with asset.read, asset.download, user.read?")
    if sys.platform == "darwin":
        try:
            import osxphotos  # noqa: F401, PLC0415
            check(True, f"osxphotos {osxphotos.__version__}")
            items = photos_adapter(cfg).items()
            local = sum(1 for i in items if i.original)
            check(bool(items), f"Photos library readable: {len(items)} items, {local} with a local original",
                  "Full Disk Access for the runner (README.md, 'Setup' step 4)")
            check(local == len(items), "every original is on this Mac",
                  "Photos → Settings → iCloud → Download Originals to this Mac, then wait")
            shared = [i for i in items if i.in_shared_library]
            check(cfg.shared_library == "off" or bool(shared), f"{len(shared)} items in the Shared Library",
                  "join the Shared Library on this Apple ID, or set shared_library = \"off\"")
        except Exception as e:  # noqa: BLE001
            check(False, f"Photos library: {e}", "Full Disk Access; Photos opened once")
        try:
            import Photos  # noqa: F401, PLC0415
            check(Photos.PHPhotoLibrary.authorizationStatusForAccessLevel_(2) == 3, "PhotoKit read/write permission",
                  "System Settings → Privacy & Security → Photos: allow the runner")
        except Exception as e:  # noqa: BLE001
            check(False, f"PhotoKit: {e}", "pip install pyobjc-framework-Photos (install.sh)")
        r = subprocess.run(["osascript", "-e", 'tell application "System Events" to count processes'],
                           capture_output=True, text=True)
        check(r.returncode == 0, "UI scripting allowed (System Events)",
              "System Settings → Privacy & Security → Accessibility and Automation: allow the runner")
        r = subprocess.run(["pgrep", "-x", "Photos"], capture_output=True)
        check(r.returncode == 0, "Photos.app is running", "open Photos; add it to Login Items")
    free = shutil.disk_usage(cfg.state_dir if cfg.state_dir.exists() else Path.home()).free
    check(free > 5 * 2**30, f"{free // 2**30} GB free", "imports need room to download originals first")
    check(bool(cfg.healthchecks_url), "health check URL set", "[health] healthchecks_url (README.md, 'Setup' step 6)")
    return 1 if bad else 0


def cmd_phase0_sha1(args) -> int:
    """Phase 0 test 2, read-only: do Immich's checksums equal the SHA-1 of the same photos' originals in Photos?"""
    cfg = load(args)
    im = Immich(cfg.immich_url, cfg.api_key())
    me = im.me()
    assets = sorted((a for a in im.assets() if a.owner_id == me["id"] and a.kind == "photo"),
                    key=lambda a: a.taken_at, reverse=True)
    items = photos_adapter(cfg).items()
    st = State(cfg.state_dir / "state.sqlite")
    sha1_of, _ = index_photos(items, st)
    uuids = {h: u for u, h in sha1_of.items()}
    by_name: dict = {}
    for it in items:
        by_name.setdefault(it.name.lower(), []).append(it)
    rows = [(a.name, a.taken_at.isoformat(timespec="seconds"), "yes" if a.sha1 in uuids else "no",
             "yes" if probable_match(a, by_name) else "no") for a in assets[:args.sample]]
    print(f"{'name':32} {'taken (UTC)':25} {'same SHA-1':10} same name+time")
    for r in rows:
        print(f"{r[0][:32]:32} {r[1]:25} {r[2]:10} {r[3]}")
    same = sum(r[2] == "yes" for r in rows)
    print(f"\n{same}/{len(rows)} match by SHA-1. Mostly yes: the design holds. Mostly no while name+time match: "
          f"stop and see README.md, Phase 0 test 2.")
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
    s = sub.add_parser("phase0-sha1", help="Phase 0 test 2: compare Immich checksums with Photos originals")
    s.add_argument("--sample", type=int, default=20)
    args = p.parse_args(argv)
    return {"run": cmd_run, "status": cmd_status, "doctor": cmd_doctor, "phase0-sha1": cmd_phase0_sha1}[args.cmd](args)
