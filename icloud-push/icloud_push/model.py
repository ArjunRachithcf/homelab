"""The two sides as plain data: an Immich asset and a Photos item. No I/O here."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


def utc(dt: datetime) -> datetime:
    """Aware and in UTC; a naive datetime is taken as UTC already."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_time(s: str) -> datetime:
    return utc(datetime.fromisoformat(s.replace("Z", "+00:00")))


def kind_of(immich_type: str) -> str:
    return {"IMAGE": "photo", "VIDEO": "video"}.get(immich_type, "other")


@dataclass(frozen=True)
class Asset:
    """One Immich asset. `sha1` is the hex SHA-1 of the original file (Immich's `checksum`, base64 in its API)."""
    id: str
    owner_id: str
    sha1: str
    name: str
    taken_at: datetime          # fileCreatedAt, UTC
    uploaded_at: datetime       # createdAt: when it reached Immich
    kind: str                   # photo | video | other
    visibility: str             # timeline | archive | hidden | locked
    trashed: bool
    live_video_id: str | None   # a Live Photo's motion part (its own, hidden asset)

    @classmethod
    def from_api(cls, d: dict) -> "Asset":
        return cls(
            id=d["id"], owner_id=d["ownerId"], sha1=base64.b64decode(d["checksum"]).hex(),
            name=d["originalFileName"], taken_at=parse_time(d["fileCreatedAt"]),
            uploaded_at=parse_time(d.get("createdAt") or d["fileCreatedAt"]), kind=kind_of(d.get("type", "")),
            visibility=d.get("visibility", "timeline"), trashed=bool(d.get("isTrashed")),
            live_video_id=d.get("livePhotoVideoId") or None)


@dataclass(frozen=True)
class PhotosItem:
    """One item of the Photos library. `original` is None while its original isn't on this Mac yet (iCloud):
    such an item is unknown, never missing."""
    uuid: str
    name: str
    taken_at: datetime          # UTC
    kind: str                   # photo | video
    original: Path | None
    in_shared_library: bool | None = None
