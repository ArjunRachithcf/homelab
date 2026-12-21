"""Immich, read-only: who the key belongs to, the assets it can see, one asset's state and iCloud identity, an
original's bytes. The key needs asset.read, asset.download and user.read, nothing that writes. Standard library only."""
from __future__ import annotations

import hashlib
import http.client
import json
import urllib.error
import urllib.request
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

from .model import Asset, utc

PAGE = 1000  # the API's maximum
LISTED = ["timeline", "archive"]  # the archive is listed so that archiving never looks like a deletion


class ImmichError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the API key to wherever it points: refused."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect to {newurl} refused", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)
_NET = (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError)


class Immich:
    """One account's view (its own key). `account` is the configured label, stamped on every asset."""
    def __init__(self, url: str, key: str, account: str = "", timeout: float = 60):
        self.url, self._key, self.account, self.timeout = url.rstrip("/"), key, account, timeout
        self.server_time: datetime | None = None  # from the last answer's Date header (the clock check)

    def __repr__(self) -> str:  # never the key
        return f"Immich({self.url!r}, {self.account!r})"

    def _open(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + "/api" + path, data=data, method=method,
                                     headers={"x-api-key": self._key, "accept": "application/json",
                                              **({"content-type": "application/json"} if data else {})})
        r = _OPENER.open(req, timeout=self.timeout)
        try:
            self.server_time = utc(parsedate_to_datetime(r.headers["Date"])) if r.headers.get("Date") else None
        except (TypeError, ValueError):
            self.server_time = None
        return r

    def _json(self, method: str, path: str, body: dict | None = None, missing_ok: bool = False):
        """The answer as JSON. With missing_ok, HTTP 400 (Immich's "Not found or no asset.read access") gives None.
        Any other failure, a cut-off answer or a non-JSON page (a proxy's error page) raises ImmichError."""
        try:
            with self._open(method, path, body) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            e.close()
            if missing_ok and e.code == 400:
                return None
            raise ImmichError(f"{method} {path}: HTTP {e.code}") from None
        except _NET as e:
            raise ImmichError(f"{method} {path}: {getattr(e, 'reason', e)}") from None

    def me(self) -> dict:
        return self._json("GET", "/users/me")

    def assets(self) -> list[Asset]:
        """Every asset the key sees on the timeline and in the archive, never the Locked Folder (not listed without
        a PIN session) nor Live Photos' hidden motion parts (reached through their still's livePhotoVideoId).
        This includes partners' assets (partner sharing) and trashed ones: the caller keeps its own account's and
        reads isTrashed. No isMotion filter: in Immich it means "has a motion part", so it would drop Live Photos.
        The cursor is an offset, not a snapshot: a change while paging can repeat an asset (dropped here) or skip one
        (the caller never takes absence alone as a deletion: it asks for that asset)."""
        out: dict[str, Asset] = {}
        cursor = None
        while True:
            body = {"size": PAGE, "withExif": False, "filter": {"visibility": {"in": LISTED}}}
            if cursor:
                body["cursor"] = cursor
            page = self._json("POST", "/search/metadata", body)["assets"]
            for d in page["items"]:
                out.setdefault(d["id"], Asset.from_api(d, self.account))
            cursor = page.get("nextCursor")
            if not cursor or not page["items"]:
                return list(out.values())

    def asset(self, asset_id: str) -> Asset | None:
        """One asset's current state, or None when this key can no longer read it: deleted for good, or moved to the
        Locked Folder (a key can't tell the two apart)."""
        d = self._json("GET", f"/assets/{asset_id}", missing_ok=True)
        return None if d is None else Asset.from_api(d, self.account)

    def icloud_id(self, asset_id: str) -> str | None:
        """The iCloud identity the iPhone app recorded at upload, or None for an asset that didn't come from an
        iPhone's library (web upload, another app). Needs only asset.read."""
        d = self._json("GET", f"/assets/{asset_id}/metadata/mobile-app", missing_ok=True)
        value = (d or {}).get("value") or {}
        raw = value.get("iCloudId")
        return raw if isinstance(raw, str) and raw else None

    def download(self, asset_id: str, dest: Path, sha1: str) -> None:
        """The original's bytes into dest, checked against Immich's SHA-1; a mismatch or a cut-off leaves no file."""
        h = hashlib.sha1()
        tmp = dest.with_name(dest.name + ".part")
        try:
            with self._open("GET", f"/assets/{asset_id}/original") as r, open(tmp, "wb") as f:
                while chunk := r.read(1 << 20):
                    h.update(chunk)
                    f.write(chunk)
        except urllib.error.HTTPError as e:
            e.close()
            tmp.unlink(missing_ok=True)
            raise ImmichError(f"download {asset_id}: HTTP {e.code}") from None
        except _NET as e:
            tmp.unlink(missing_ok=True)
            raise ImmichError(f"download {asset_id}: {getattr(e, 'reason', e)}") from None
        if h.hexdigest() != sha1:
            tmp.unlink(missing_ok=True)
            raise ImmichError(f"download {asset_id}: SHA-1 differs from Immich's checksum")
        tmp.rename(dest)
