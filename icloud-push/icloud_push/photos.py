"""The Photos library on this Mac, through osxphotos (read, import) and PhotoKit + UI scripting (Shared Library,
deletions). macOS only; imported lazily so the rest runs and is tested anywhere.

Each call below rests on a Phase 0 test on the real Mac (README.md, "Phase 0"); `icloud-push doctor` re-checks
what it can after a macOS update."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from .model import PhotosItem, utc

HERE = Path(__file__).resolve().parent
UI = HERE.parent / "ui"


class OsxPhotos:
    def __init__(self, confirm_timeout_s: int = 30):
        self.confirm_timeout_s = confirm_timeout_s

    def items(self) -> list[PhotosItem]:
        import osxphotos  # noqa: PLC0415 (macOS only)
        db = osxphotos.PhotosDB()  # the system library; needs Full Disk Access
        out = []
        for p in db.photos(intrash=False):  # Recently Deleted counts as deleted
            path = Path(p.path) if p.path and not p.ismissing else None
            out.append(PhotosItem(uuid=p.uuid, name=p.original_filename or "", taken_at=utc(p.date),
                                  kind="video" if p.ismovie else "photo", original=path,
                                  in_shared_library=getattr(p, "shared_library", None)))
        return out

    def import_files(self, groups: list[list[Path]], album: str) -> list[tuple[str, str | None, str]]:
        """One group per Immich asset (a still, or a still and its motion part): (status, uuid, detail) each.
        osxphotos pairs a still and a .mov with the same base name into one Live Photo (Phase 0 test 3)."""
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "import.json"
            files = [str(f) for g in groups for f in g]
            r = subprocess.run([sys.executable, "-m", "osxphotos", "import", "--album", album, "--skip-dups",
                                "--report", str(report), *files], capture_output=True, text=True)
            rows = json.loads(report.read_text()) if report.exists() else []
        by_path = {str(Path(row.get("filepath") or row.get("filename") or "")): row for row in rows}
        out = []
        for g in groups:
            row = by_path.get(str(g[0]))
            if row is None:
                out.append(("error", None, (r.stderr or r.stdout or "no report line").strip()[-300:]))
            elif row.get("imported") and row.get("uuid"):
                out.append(("imported", row["uuid"], ""))
            elif row.get("error"):
                out.append(("error", None, str(row.get("error"))[:300]))
            else:
                out.append(("duplicate", None, "osxphotos skipped it as a duplicate"))
        return out

    def move_to_shared(self, album: str, uuids: list[str]) -> None:
        """UI scripting: the album's items → Move to Shared Library (Phase 0 test 4). Checked by the caller."""
        r = subprocess.run(["osascript", "-l", "JavaScript", str(UI / "move_to_shared.js"), album, str(len(uuids))],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or f"move_to_shared.js exit {r.returncode}")

    def delete(self, uuids: list[str]) -> None:
        """One PhotoKit batch (delete_helper.py), its confirmation clicked by confirm_delete.js only when the dialog
        names this batch's count (Phase 0 test 5). Checked by the caller against a fresh listing."""
        confirm = subprocess.Popen(["osascript", "-l", "JavaScript", str(UI / "confirm_delete.js"), str(len(uuids)),
                                    str(self.confirm_timeout_s)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True)
        try:
            r = subprocess.run([sys.executable, str(HERE / "delete_helper.py")], input=json.dumps(uuids),
                               capture_output=True, text=True, timeout=self.confirm_timeout_s + 60)
        finally:
            try:
                out, err = confirm.communicate(timeout=self.confirm_timeout_s + 10)
            except subprocess.TimeoutExpired:
                confirm.kill()
                out, err = confirm.communicate()
        if r.returncode != 0:
            raise RuntimeError(f"PhotoKit: {(r.stderr or r.stdout).strip()[-300:]}; dialog: {(err or out).strip()[-200:]}")
