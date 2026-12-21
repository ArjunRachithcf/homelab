"""What a run did or would do, for people (report.md) and for tools (report.json)."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import VERSION

LIST_CAP = 200  # names per list in the report; the counts are always complete


class Report:
    def __init__(self, now: datetime, apply: bool):
        self.started, self.apply = now, apply
        self.counts: Counter = Counter()
        self.guards: list[str] = []    # stopped the run: nothing was changed
        self.problems: list[str] = []  # something failed or needs a person; the rest went on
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
        parts = [f"{c['immich_assets']} Immich assets, {c['photos_items']} Photos items",
                 f"{c['import_candidates']} to import" + (f", {c['imported']} imported" if self.apply else ""),
                 f"{c['delete_candidates']} deletion(s) due" + (f", {c['deleted']} deleted" if self.apply else ""),
                 f"{c['probable']} probable match(es) left alone", f"{c['too_young']} too new to judge"]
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
        explain = {
            "import_candidates": "In Immich, not in iCloud: imported (apply) or would be (dry run)",
            "probable": "Same name and time as a Photos item but different bytes (often an edited iPhone photo): left alone",
            "resurrect_skipped": "Deleted in iCloud after they were linked: never imported again",
            "delete_candidates": "Deleted in Immich at least the grace period ago: deleted from iCloud (apply) or would be",
            "delete_held": "Due for deletion but held back (limit, another copy still in Immich, refused before)",
            "too_young": "Uploaded to Immich too recently: iCloud may still be bringing them to this Mac",
        }
        for key, rows in d["lists"].items():
            out += [f"## {key} ({d['counts'].get(key, len(rows))})", ""]
            if key in explain:
                out += [explain[key], ""]
            out += ["- " + ", ".join(f"{k}: {v}" for k, v in r.items()) for r in rows] + [""]
        return "\n".join(out)

    def write(self, folder: Path, finished: datetime, keep: int = 200) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        stem = self.started.strftime("%Y%m%d-%H%M%S") + ("" if self.apply else "-dry")
        (folder / f"{stem}.json").write_text(json.dumps(self.as_dict(finished), indent=1))
        (folder / f"{stem}.md").write_text(self.markdown(finished))
        (folder / "last.json").write_text(json.dumps(self.as_dict(finished), indent=1))
        (folder / "last.md").write_text(self.markdown(finished))
        old = sorted(p for p in folder.glob("2*.json"))[:-keep]
        for p in old:
            p.unlink(missing_ok=True)
            p.with_suffix(".md").unlink(missing_ok=True)
        return folder / f"{stem}.md"
