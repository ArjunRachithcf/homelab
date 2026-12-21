"""Immich, read-only: who the key belongs to, the account's assets, one asset's state, an original's bytes.
The key needs asset.read, asset.download and user.read, nothing that writes. Standard library only."""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

from .model import Asset

PAGE = 1000  # the API's maximum


class ImmichError(RuntimeError):
    pass


class Immich:
    def __init__(self, url: str, key: str, timeout: float = 60):
        self.url, self._key, self.timeout = url.rstrip("/"), key, timeout

    def __repr__(self) -> str:  # never the key
        return f"Immich({self.url!r})"

    def _open(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + "/api" + path, data=data, method=method,
                                     headers={"x-api-key": self._key, "accept": "application/json",
                                              **({"content-type": "application/json"} if data else {})})
        return urllib.request.urlopen(req, timeout=self.timeout)

    def _json(self, method: str, path: str, body: dict | None = None):
        try:
            with self._open(method, path, body) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            e.close()
            raise ImmichError(f"{method} {path}: HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ImmichError(f"{method} {path}: {getattr(e, 'reason', e)}") from None

    def me(self) -> dict:
        return self._json("GET", "/users/me")

    def assets(self) -> list[Asset]:
        """The account's own photos and videos on the timeline and in the archive; never the Locked Folder, and
        Live Photos' motion parts only through their still (livePhotoVideoId). Paged by cursor (Immich ≥ 3.2)."""
        out: list[Asset] = []
        cursor = None
        while True:
            body = {"size": PAGE, "withExif": False,
                    "filter": {"visibility": {"in": ["timeline", "archive"]}, "isMotion": {"eq": False}}}
            if cursor:
                body["cursor"] = cursor
            page = self._json("POST", "/search/metadata", body)["assets"]
            out += [Asset.from_api(d) for d in page["items"]]
            cursor = page.get("nextCursor")
            if not cursor or not page["items"]:
                return out

    def asset(self, asset_id: str) -> Asset | None:
        """One asset's current state, or None when Immich no longer lets this key read it: deleted for good, or
        moved to the Locked Folder (a key can't tell the two apart)."""
        try:
            with self._open("GET", f"/assets/{asset_id}") as r:
                return Asset.from_api(json.load(r))
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (400, 403, 404):  # Immich answers 400 "Not found or no asset.read access"
                return None
            raise ImmichError(f"GET /assets/{asset_id}: HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ImmichError(f"GET /assets/{asset_id}: {getattr(e, 'reason', e)}") from None

    def download(self, asset_id: str, dest: Path, sha1: str) -> None:
        """The original's bytes into dest, checked against Immich's SHA-1; a mismatch leaves no file."""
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
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            tmp.unlink(missing_ok=True)
            raise ImmichError(f"download {asset_id}: {getattr(e, 'reason', e)}") from None
        if h.hexdigest() != sha1:
            tmp.unlink(missing_ok=True)
            raise ImmichError(f"download {asset_id}: SHA-1 differs from Immich's checksum")
        tmp.rename(dest)
