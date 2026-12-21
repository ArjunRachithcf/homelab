"""Settings from config.toml. Everything about one instance (its Immich URL, the accounts, the album names, the health
check) lives in that file, never in the code; each account's Immich API key lives in the macOS Keychain.
Strict on purpose: an unknown key, a wrong type or a value out of range stops the job instead of being ignored
(a misspelt `deletions = false` must never leave deletions on)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

MOVE_METHODS = ("manual", "off")  # how imports reach the Shared Library (Shortcuts come after Phase 0 proves them)

# section → key → (attribute, type, minimum, maximum); None = no bound
SCHEMA: dict[str, dict[str, tuple]] = {
    "immich": {"url": ("immich_url", str, None, None), "keychain_service": ("keychain_service", str, None, None)},
    "photos": {"album": ("album_import", str, None, None), "delete_album": ("album_delete", str, None, None),
               "move": ("move_method", str, None, None)},
    "run": {
        "apply": ("apply", bool, None, None),
        "imports": ("imports", bool, None, None),
        "import_limit": ("import_limit", int, 0, 10000),
        "import_per_day": ("import_per_day", int, 0, 100000),
        "import_min_age_hours": ("import_min_age_hours", float, 1, 24 * 30),
        "import_max_attempts": ("import_max_attempts", int, 1, 20),
        "settle_after_gap_hours": ("settle_after_gap_hours", float, 0.5, 24 * 30),
        "settle_hours": ("settle_hours", float, 0, 24 * 7),
        "deletions": ("deletions", bool, None, None),
        "delete_grace_hours": ("delete_grace_hours", float, 1, 24 * 30),
        "delete_per_day": ("delete_per_day", int, 0, 10000),
        "delete_per_30_days": ("delete_per_30_days", int, 0, 100000),
        "mass_gone_limit": ("mass_gone_limit", int, 1, 100000),
        "min_listing_ratio": ("min_listing_ratio", float, 0.01, 1),
        "remind_after_days": ("remind_after_days", float, 0.1, 365),
        "max_clock_skew_minutes": ("max_clock_skew_minutes", float, 1, 24 * 60),
    },
    "health": {"healthchecks_url": ("healthchecks_url", str, None, None)},
    "paths": {"state_dir": ("state_dir", str, None, None)},
}
ACCOUNT_KEYS = {"name", "keychain_account"}


def default_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/icloud-push"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "icloud-push"


@dataclass(frozen=True)
class Account:
    name: str                 # a label of yours ("alex"); the key's Keychain account is "immich-<name>"
    keychain_account: str


@dataclass
class Config:
    immich_url: str
    accounts: list[Account] = field(default_factory=list)
    keychain_service: str = "icloud-push"
    album_import: str = "From Immich"        # imported items wait here until they are in the Shared Library
    album_delete: str = "Deleted in Immich"  # exactly the items due for deletion: you delete them on your iPhone
    move_method: str = "manual"
    apply: bool = False
    imports: bool = True
    import_limit: int = 200            # per run
    import_per_day: int = 1000
    import_min_age_hours: float = 48   # a fresh upload may still be travelling to this Mac through iCloud
    import_max_attempts: int = 3
    settle_after_gap_hours: float = 2  # after a gap this long between runs (asleep, logged out), Photos catches up
    settle_hours: float = 6            # first: no imports for this long
    deletions: bool = True
    delete_grace_hours: float = 24
    delete_per_day: int = 100          # staged for deletion per 24 h
    delete_per_30_days: int = 1000     # and per 30 days, so a slow fault can't outrun Recently Deleted
    mass_gone_limit: int = 20          # more holders than this gone within 24 h: deletions are held until `ack-hold`
    min_listing_ratio: float = 0.9
    remind_after_days: float = 3       # a step waiting for you this long becomes a problem (health check)
    max_clock_skew_minutes: float = 10
    healthchecks_url: str = ""
    state_dir: Path = field(default_factory=default_dir)

    @classmethod
    def load(cls, path: Path) -> "Config":
        with open(path, "rb") as f:
            raw = tomllib.load(f)

        def bad(msg: str):
            raise ValueError(f"{path}: {msg}")

        unknown = set(raw) - set(SCHEMA) - {"accounts"}
        if unknown:
            bad(f"unknown section(s) {sorted(unknown)}")
        url = raw.get("immich", {}).get("url", "")
        if not isinstance(url, str) or not url.startswith("https://"):
            bad("[immich] url must be an https:// URL")
        c = cls(immich_url=url.rstrip("/"))
        for section, keys in SCHEMA.items():
            values = raw.get(section, {})
            if not isinstance(values, dict):
                bad(f"[{section}] must be a table")
            for key in set(values) - set(keys):
                bad(f"[{section}] unknown key {key!r}")
            for key, value in values.items():
                attr, typ, lo, hi = keys[key]
                if typ is float and isinstance(value, int) and not isinstance(value, bool):
                    value = float(value)
                if type(value) is not typ:
                    bad(f"[{section}] {key} must be {typ.__name__}, not {type(value).__name__} ({value!r})")
                if lo is not None and not lo <= value <= hi:
                    bad(f"[{section}] {key} = {value} is outside {lo}..{hi}")
                setattr(c, attr, value)
        c.immich_url = c.immich_url.rstrip("/")
        if c.move_method not in MOVE_METHODS:
            bad(f"[photos] move must be one of {MOVE_METHODS}")
        if not c.album_import or not c.album_delete or c.album_import == c.album_delete:
            bad("[photos] album and delete_album must be two different names")
        c.state_dir = Path(os.path.expanduser(str(c.state_dir)))
        accounts = raw.get("accounts", [])
        if not isinstance(accounts, list) or not accounts:
            bad("at least one [[accounts]] entry")
        names = set()
        for a in accounts:
            if not isinstance(a, dict) or set(a) - ACCOUNT_KEYS:
                bad(f"[[accounts]] takes only {sorted(ACCOUNT_KEYS)}")
            name = a.get("name", "")
            if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", name) or name in names:
                bad(f"[[accounts]] name {name!r}: lowercase letters, digits, dashes; unique")
            names.add(name)
            kc = a.get("keychain_account", f"immich-{name}")
            if not isinstance(kc, str) or not kc:
                bad(f"[[accounts]] keychain_account for {name!r}")
            c.accounts.append(Account(name, kc))
        if not isinstance(c.healthchecks_url, str) or (c.healthchecks_url and
                                                       not c.healthchecks_url.startswith("https://")):
            bad("[health] healthchecks_url must be empty or an https:// URL")
        return c

    def api_key(self, account: Account) -> str:
        """ICLOUD_PUSH_KEY_<NAME> (tests, a first try by hand), else the Keychain. Never printed or logged."""
        key = os.environ.get("ICLOUD_PUSH_KEY_" + account.name.upper().replace("-", "_"), "")
        if key:
            return key
        r = subprocess.run(["security", "find-generic-password", "-s", self.keychain_service,
                            "-a", account.keychain_account, "-w"], capture_output=True, text=True)
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError(f"no Immich API key in the Keychain for account {account.name!r} (service "
                               f"{self.keychain_service!r}, account {account.keychain_account!r}): README.md 'Setup'")
        return r.stdout.strip()


def resolve_apply(cli_apply: bool, cli_dry_run: bool, cfg: Config) -> bool:
    """--dry-run always wins; then --apply; then the config."""
    if cli_dry_run:
        return False
    return cli_apply or cfg.apply
