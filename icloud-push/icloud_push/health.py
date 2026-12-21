"""healthchecks.io (or any check that takes the same URLs): <url> when healthy, <url>/fail with the summary otherwise.
It also mails when pings stop: the Mac asleep, off, or this job dead."""
from __future__ import annotations

import urllib.request


def ping(url: str, healthy: bool, body: str) -> str | None:
    if not url:
        return None
    try:
        req = urllib.request.Request(url.rstrip("/") + ("" if healthy else "/fail"), data=body[:10000].encode(),
                                     method="POST")
        with urllib.request.urlopen(req, timeout=15):
            return None
    except OSError as e:
        return f"health ping failed: {e}"
