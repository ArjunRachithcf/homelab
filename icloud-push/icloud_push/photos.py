"""The Photos library on this Mac: its database read through osxphotos (Full Disk Access; no original needs to be
local), imports through `osxphotos import`, the job's two albums through AppleScript (photoscript). Nothing here
deletes or moves a photo: that's yours, on your iPhone, from the albums (README.md, "What you do").
macOS only; imported lazily so the rest runs and is tested anywhere. Each call rests on a Phase 0 test."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from .model import PhotosItem, utc

ALBUM_TIMEOUT_S = 300
IMPORT_TIMEOUT_S = 3600


def _upper(v) -> str | None:
    return v.upper() if isinstance(v, str) and v else None


def _item(p, trashed: bool) -> PhotosItem:
    path = Path(p.path) if p.path and not p.ismissing else None
    # osxphotos' public cloud_guid is ZCLOUDMASTERGUID (the original's); the asset's own ZCLOUDASSETGUID, which the
    # iPhone app's iCloudId likely carries, is only in the private _info (osxphotos 0.78). Both are kept and matched.
    info = getattr(p, "_info", None) or {}
    return PhotosItem(uuid=p.uuid, name=p.original_filename or "", taken_at=utc(p.date),
                      kind="video" if p.ismovie else "photo", original=path,
                      in_shared_library=getattr(p, "shared_library", None),
                      cloud_guid=_upper(info.get("cloudAssetGUID")), master_guid=_upper(getattr(p, "cloud_guid", None)),
                      fingerprint=getattr(p, "fingerprint", None) or None, trashed=trashed)


def _own(p) -> bool:
    """An item of this library: not a shared album's, not a Shared with You item that wasn't saved."""
    if getattr(p, "shared", False):
        return False
    return not (getattr(p, "syndicated", False) and not getattr(p, "saved_to_library", False))


class OsxPhotos:
    def __init__(self):
        import osxphotos  # noqa: PLC0415 (macOS only)
        self._db = osxphotos.PhotosDB()  # the system library, read once per run

    def items(self) -> list[PhotosItem]:
        return [_item(p, False) for p in self._db.photos(intrash=False) if _own(p)]

    def trashed(self) -> list[PhotosItem]:
        """Recently Deleted: deleted in iCloud, restorable for 30 days."""
        return [_item(p, True) for p in self._db.photos(intrash=True) if _own(p)]

    def refresh(self) -> None:
        import osxphotos  # noqa: PLC0415
        self._db = osxphotos.PhotosDB()

    def import_files(self, groups: list[list[Path]], album: str) -> list[tuple[str, str | None, str]]:
        """One group per content (a still, or a still and its motion part with the same stem, which osxphotos
        imports as one Live Photo: Phase 0 test 6). (status, uuid, detail) per group, by the still's report row."""
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "import.json"
            files = [str(f) for g in groups for f in g]
            try:
                r = subprocess.run([sys.executable, "-m", "osxphotos", "import", "--album", album, "--skip-dups",
                                    "--report", str(report), *files], capture_output=True, text=True,
                                   timeout=IMPORT_TIMEOUT_S)
                detail = (r.stderr or r.stdout or "").strip()[-300:]
            except subprocess.TimeoutExpired:
                detail = f"osxphotos import took over {IMPORT_TIMEOUT_S} s and was stopped"
            rows = json.loads(report.read_text()) if report.exists() else []
        # osxphotos keys each row by the group's first file, resolved; one row per group (a folder per content)
        by_path = {str(Path(row.get("filepath") or row.get("filename") or "").resolve()): row for row in rows}
        out = []
        for g in groups:
            row = by_path.get(str(g[0].resolve()))
            if row is None:
                out.append(("error", None, detail or "no report row"))
            elif row.get("error"):
                out.append(("error", None, f"osxphotos reported an error: {detail}"[:300]))
            elif row.get("imported") and row.get("uuid"):
                out.append(("imported", row["uuid"], ""))
            else:
                out.append(("duplicate", None, "Photos already has it (osxphotos --skip-dups)"))
        return out

    def album_members(self, album: str) -> set[str] | None:
        """The uuids in a top-level album of that name; None when there is no such album."""
        got = _album_call("members", album, [])
        return None if got is None else set(got)

    def album_add(self, album: str, uuids: list[str]) -> None:
        _album_call("add", album, uuids)

    def album_remove(self, album: str, uuids: list[str]) -> None:
        _album_call("remove", album, uuids)


def _album_call(op: str, album: str, uuids: list[str]):
    """In a child process with a timeout: AppleScript can hang while you're switched out (Phase 0 test 4)."""
    r = subprocess.run([sys.executable, "-m", "icloud_push.photos", op, album], input=json.dumps(uuids),
                       capture_output=True, text=True, timeout=ALBUM_TIMEOUT_S, cwd=Path(__file__).resolve().parents[1])
    if r.returncode != 0:
        raise RuntimeError(f"album {op} {album!r}: {(r.stderr or r.stdout).strip()[-300:]}")
    return json.loads(r.stdout)


def _album_main(op: str, name: str, uuids: list[str]):
    import photoscript  # noqa: PLC0415 (comes with osxphotos)
    lib = photoscript.PhotosLibrary()
    album = lib.album(name, top_level=True)
    if op == "members":
        return None if album is None else [p.uuid for p in album.photos()]
    if album is None:
        if op == "remove":
            return []
        album = lib.create_album(name)
    photos = [photoscript.Photo(u) for u in uuids]
    if op == "add":
        album.add(photos)
    else:
        album.remove(photos)
    return [p.uuid for p in album.photos()]


if __name__ == "__main__":
    print(json.dumps(_album_main(sys.argv[1], sys.argv[2], json.loads(sys.stdin.read() or "[]"))))
