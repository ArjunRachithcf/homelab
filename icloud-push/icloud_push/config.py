"""Settings from config.toml. Everything about one instance (its Immich URL, the album's name, the health check)
lives in that file, never in the code; the Immich API key lives in the macOS Keychain."""
from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SHARED_MODES = ("move", "direct", "off")


def default_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/icloud-push"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "icloud-push"


@dataclass
class Config:
    immich_url: str
    keychain_service: str = "icloud-push"
    keychain_account: str = "immich"
    album: str = "From Immich"
    shared_library: str = "move"     # move: UI-scripted "Move to Shared Library"; direct: imports land there; off
    apply: bool = False              # False: every run is a dry run
    import_limit: int = 200
    import_min_age_hours: float = 48  # an upload younger than this may still be on its way through iCloud
    deletions: bool = True
    delete_grace_hours: float = 24
    delete_per_run: int = 25
    delete_per_day: int = 100
    max_unknown_originals: int = 0    # Photos items without a local original tolerated before deletions pause
    min_listing_ratio: float = 0.9
    confirm_timeout_s: int = 30
    healthchecks_url: str = ""
    state_dir: Path = field(default_factory=default_dir)

    @classmethod
    def load(cls, path: Path) -> "Config":
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        known = {"immich", "photos", "run", "health", "paths"}
        unknown = set(raw) - known
        if unknown:
            raise ValueError(f"{path}: unknown section(s) {sorted(unknown)}")
        im, ph, run, hl, paths = (raw.get(k, {}) for k in ("immich", "photos", "run", "health", "paths"))
        if not im.get("url", "").startswith("https://"):
            raise ValueError(f"{path}: [immich] url must be an https:// URL")
        c = cls(immich_url=im["url"].rstrip("/"))
        c.keychain_service = im.get("keychain_service", c.keychain_service)
        c.keychain_account = im.get("keychain_account", c.keychain_account)
        c.album = ph.get("album", c.album)
        c.shared_library = ph.get("shared_library", c.shared_library)
        if c.shared_library not in SHARED_MODES:
            raise ValueError(f"{path}: [photos] shared_library must be one of {SHARED_MODES}")
        for key in ("apply", "deletions"):
            if key in run:
                setattr(c, key, bool(run[key]))
        for key in ("import_limit", "delete_per_run", "delete_per_day", "max_unknown_originals", "confirm_timeout_s"):
            if key in run:
                setattr(c, key, int(run[key]))
        for key in ("import_min_age_hours", "delete_grace_hours", "min_listing_ratio"):
            if key in run:
                setattr(c, key, float(run[key]))
        if not 0 < c.min_listing_ratio <= 1:
            raise ValueError(f"{path}: [run] min_listing_ratio must be in (0, 1]")
        if c.delete_grace_hours < 1:
            raise ValueError(f"{path}: [run] delete_grace_hours below 1 h leaves no time to undo a mistake")
        c.healthchecks_url = hl.get("healthchecks_url", "")
        if "state_dir" in paths:
            c.state_dir = Path(os.path.expanduser(paths["state_dir"]))
        return c

    def api_key(self) -> str:
        """ICLOUD_PUSH_IMMICH_KEY (tests, a first try by hand), else the Keychain. Never printed or logged."""
        key = os.environ.get("ICLOUD_PUSH_IMMICH_KEY", "")
        if key:
            return key
        r = subprocess.run(["security", "find-generic-password", "-s", self.keychain_service,
                            "-a", self.keychain_account, "-w"], capture_output=True, text=True)
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError(f"no Immich API key in the Keychain (service {self.keychain_service!r}, account "
                               f"{self.keychain_account!r}); README.md, 'Setup' step 5")
        return r.stdout.strip()
