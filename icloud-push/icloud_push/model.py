"""The two sides as plain data: an Immich asset, one content (the same file in one or both accounts), a Photos item,
and the iCloud identity the Immich iPhone app records for each upload. No I/O here."""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePath

# The Immich iPhone app stores each upload's iCloud identity as asset metadata (key "mobile-app", field "iCloudId"):
# "<Photos cloud asset GUID>:<version>:<base64 fingerprint of the original>". Both parts are what Photos on a Mac
# keeps for the same item (osxphotos cloud_guid and fingerprint): README.md, Phase 0 test 2 proves it per library.
ICLOUD_ID = re.compile(r"^([0-9A-Fa-f-]{36}):(\d+):([A-Za-z0-9+/=_-]+)$")


def utc(dt: datetime) -> datetime:
    """Aware and in UTC; a naive datetime is taken as UTC already."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_time(s: str) -> datetime:
    return utc(datetime.fromisoformat(s.replace("Z", "+00:00")))


def kind_of(immich_type: str) -> str:
    return {"IMAGE": "photo", "VIDEO": "video"}.get(immich_type, "other")


def stem(name: str) -> str:
    """IMG_1234.HEIC and IMG_1234.jpeg (an edited export) share a stem."""
    return PurePath(name).stem.lower()


@dataclass(frozen=True)
class ICloudId:
    guid: str          # upper case, as Photos stores it
    fingerprint: str

    @classmethod
    def parse(cls, raw: str | None) -> "ICloudId | None":
        m = ICLOUD_ID.match(raw or "")
        return cls(m.group(1).upper(), m.group(3)) if m else None


@dataclass(frozen=True)
class Asset:
    """One Immich asset of one account. `sha1` is the hex SHA-1 of the original (Immich's base64 `checksum`).
    Every field is required in the API's answer: a renamed field fails loudly instead of defaulting."""
    id: str
    owner_id: str
    sha1: str
    name: str
    taken_at: datetime          # fileCreatedAt, UTC
    uploaded_at: datetime       # createdAt: when it reached Immich
    kind: str                   # photo | video | other
    visibility: str             # timeline | archive | hidden | locked
    trashed: bool
    offline: bool               # an external-library file Immich can't reach: unknown, never "deleted"
    live_video_id: str | None   # a Live Photo's motion part (its own, hidden asset)
    account: str = ""           # which configured account listed it

    @classmethod
    def from_api(cls, d: dict, account: str = "") -> "Asset":
        return cls(
            id=d["id"], owner_id=d["ownerId"], sha1=base64.b64decode(d["checksum"]).hex(),
            name=d["originalFileName"], taken_at=parse_time(d["fileCreatedAt"]), uploaded_at=parse_time(d["createdAt"]),
            kind=kind_of(d["type"]), visibility=d["visibility"], trashed=bool(d["isTrashed"]),
            offline=bool(d["isOffline"]), live_video_id=d.get("livePhotoVideoId") or None, account=account)


@dataclass
class Content:
    """One file (one SHA-1), held by one or more accounts' assets: the unit the job works with, like
    backup-photos.sh's `DISTINCT ON (checksum)`. `icloud` holds the iCloud identities of its holders (usually one)."""
    sha1: str
    assets: list[Asset] = field(default_factory=list)
    icloud: set[ICloudId] = field(default_factory=set)

    @property
    def main(self) -> Asset:
        """The asset to download and name things after: one with a Live Photo part if any, else the oldest upload."""
        return sorted(self.assets, key=lambda a: (a.offline, a.live_video_id is None, a.uploaded_at, a.account))[0]

    @property
    def uploaded_at(self) -> datetime:  # the newest holder: a fresh upload anywhere may still be travelling
        return max(a.uploaded_at for a in self.assets)

    @property
    def first_uploaded_at(self) -> datetime:  # the backlog line: when Immich first had this content
        return min(a.uploaded_at for a in self.assets)

    @property
    def on_timeline(self) -> bool:  # importable; the archive keeps an iCloud copy but never brings one
        return any(a.visibility == "timeline" for a in self.assets)

    @property
    def accounts(self) -> list[str]:
        return sorted({a.account for a in self.assets})


@dataclass(frozen=True)
class PhotosItem:
    """One item of the Photos library on this Mac (never a shared album's or Shared with You item).
    `original` is None while its original isn't on this Mac (Optimize Mac Storage). `cloud_guid` and `fingerprint`
    come from the Photos database, so they need no local original; either can be None (an item not yet in iCloud,
    many videos). `cloud_guid` is the item's cloud asset GUID (what the iPhone app records), `master_guid` the GUID of
    its original (osxphotos' public `cloud_guid`): both are matched, Phase 0 test 2 says which one hits.
    `trashed`: in Recently Deleted."""
    uuid: str
    name: str
    taken_at: datetime          # UTC
    kind: str                   # photo | video
    original: Path | None = None
    in_shared_library: bool | None = None
    cloud_guid: str | None = None
    fingerprint: str | None = None
    trashed: bool = False
    master_guid: str | None = None

    @property
    def any_guid(self) -> str | None:  # remembered in links, for moving to another Mac
        return self.cloud_guid or self.master_guid

    @property
    def guids(self) -> tuple[str, ...]:
        return tuple(g for g in (self.cloud_guid, self.master_guid) if g)
