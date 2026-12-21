"""What a run did or would do, for people (report.md) and for tools (report.json)."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import VERSION

LIST_CAP = 200  # names per list in the report; the counts are always complete

EXPLAIN = {
    "backlog": "In Immich before the first real run and not in iCloud: imported once you run `icloud-push "
               "approve-backlog` (README.md, 'First runs')",
    "import_candidates": "Imported now (real run) or would be (dry run)",
    "imported": "Imported into the album; move them to the Shared Library on your iPhone",
    "import_failed": "Tried and failed; tried again next run, set aside after import_max_attempts",
    "set_aside": "Failed too often: needs a person (the error says why)",
    "probable": "Same name stem and time as a Photos item but not provably the same (often an edited photo): "
                "never imported, never deleted",
    "in_recently_deleted": "In Photos' Recently Deleted: never imported. Restore them in Photos if you want them",
    "deleted_in_icloud": "Deleted in iCloud after this job linked them: never imported again (still in Immich)",
    "unresolved": "Uploaded from an iPhone after the first real run but not in this library: still syncing, or "
                  "deleted in iCloud. Never imported",
    "restore_in_icloud": "Deleted from iCloud through the album, then back in Immich: restore them from Recently "
                         "Deleted on your iPhone before the date shown, or they come back by import after it",
    "deleted": "Deleted by you from the album since the last run (in Recently Deleted for 30 days)",
    "delete_staged": "In the album 'Deleted in Immich': gone from every Immich account for the grace period",
    "deleting_soon": "Gone from Immich: staged for deletion within 24 h unless restored there",
    "delete_held": "Due for deletion but held back (the reason is given)",
    "vanished_needs_approval": "Gone from Immich without passing through its trash (deleted for good, moved to the "
                               "Locked Folder, or a database restore): staged only after `icloud-push "
                               "approve-vanished`",
}


class Report:
    def __init__(self, now: datetime, apply: bool):
        self.started, self.apply = now, apply
        self.counts: Counter = Counter()
        self.guards: list[str] = []    # stopped the run: nothing was changed
        self.problems: list[str] = []  # something failed or waits too long for you; the rest went on
        self.notes: list[str] = []
        self.lists: dict[str, list[dict]] = {}

    def add(self, list_name: str, /, **row) -> None:
        self.counts[list_name] += 1
        rows = self.lists.setdefault(list_name, [])
        if len(rows) < LIST_CAP:
            rows.append({k: (v.isoformat(timespec="seconds") if isinstance(v, datetime) else v) for k, v in row.items()})

    def guard(self, msg: str) -> "Report":
        self.guards.append(msg)
        return self

    @property
    def healthy(self) -> bool:
        return not self.guards and not self.problems

    def as_dict(self, finished: datetime) -> dict:
        return {"version": VERSION, "mode": "apply" if self.apply else "dry-run",
                "started": self.started.isoformat(timespec="seconds"),
                "finished": finished.isoformat(timespec="seconds"), "healthy": self.healthy,
                "guards": self.guards, "problems": self.problems, "notes": self.notes,
                "counts": dict(sorted(self.counts.items())), "lists": self.lists}

    def summary(self) -> str:
        c = self.counts
        head = "DRY RUN (nothing changed)" if not self.apply else "applied"
        if self.guards:
            return f"{head}: STOPPED by a safety guard: " + "; ".join(self.guards)
        accounts = ", ".join(f"{k[7:]} {v}" for k, v in sorted(c.items()) if k.startswith("immich_"))
        parts = [f"Immich {accounts}; Photos {c['photos_items']}",
                 f"{c['linked'] + c['linked_new']} in both", f"backlog {c['backlog']}",
                 f"{c['import_candidates']} to import" + (f", {c['imported']} imported" if self.apply else ""),
                 f"{c['delete_staged']} staged for deletion", f"{c['deleting_soon']} within 24 h"]
        if self.problems:
            parts.append(f"{len(self.problems)} problem(s): " + "; ".join(self.problems[:3]))
        return f"{head}: " + ", ".join(parts)

    def markdown(self, finished: datetime) -> str:
        d = self.as_dict(finished)
        out = [f"# icloud-push report, {d['started']} ({d['mode']})", "", self.summary(), ""]
        for title, key in (("Safety guards (nothing was changed)", "guards"), ("Problems", "problems"),
                           ("Notes", "notes")):
            if d[key]:
                out += [f"## {title}", ""] + [f"- {x}" for x in d[key]] + [""]
        out += ["## Counts", ""] + [f"- {k}: {v}" for k, v in d["counts"].items()] + [""]
        for key, rows in d["lists"].items():
            out += [f"## {key} ({d['counts'].get(key, len(rows))})", ""]
            if key in EXPLAIN:
                out += [EXPLAIN[key], ""]
            out += ["- " + ", ".join(f"{k}: {v}" for k, v in r.items()) for r in rows]
            if d["counts"].get(key, 0) > len(rows):
                out.append(f"- … and {d['counts'][key] - len(rows)} more (report.json has the count only)")
            out.append("")
        return "\n".join(out)

    def write(self, folder: Path, finished: datetime, keep: int = 200) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        stem = self.started.strftime("%Y%m%d-%H%M%S") + ("" if self.apply else "-dry")
        for name in (f"{stem}.json", "last.json"):
            (folder / name).write_text(json.dumps(self.as_dict(finished), indent=1))
        for name in (f"{stem}.md", "last.md"):
            (folder / name).write_text(self.markdown(finished))
        for p in sorted(folder.glob("2*.json"))[:-keep]:
            p.unlink(missing_ok=True)
            p.with_suffix(".md").unlink(missing_ok=True)
        return folder / f"{stem}.md"
