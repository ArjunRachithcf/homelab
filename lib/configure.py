#!/usr/bin/env python3
"""~/homelab/lib/configure.py: write the files that come from .env instead of git (./homelab configure).

    configure.py           render and copy, then list what changed
    configure.py --check   change nothing; exit 1 (and list them) when a file is missing or stale

What it writes (all gitignored, all derived; safe to run any time):
  authentik/templates/<BRAND_SLUG>/*        mail templates from authentik/templates-src/ (mounted at /templates)
  authentik/mail-logo.png                   BRANDING_DIR/mail-logo.png (the mails' inline logo, worker only)
  site/*.png, site/manifest.webmanifest     BRANDING_DIR/site/* and site-src/ (home page, Authentik's brand)
  site/apps.json                            site-src/apps.json with the chosen components' [[tiles]] (who sees what)
  family-app/src-tauri/icons/*              BRANDING_DIR/app/* (window, bundle and tray icons)
  family-app/src-tauri/tauri.conf.json      from tauri.conf.src.json (product name, bundle id)
  family-app/ui/index.html                  from family-app/ui-src/ (the welcome screen)
  caddy/enabled/{sites,status,authentik}/   the chosen components' caddy/components/<id>/*.caddy (others removed)
  recyclarr/configs/recyclarr.yml           from recyclarr/recyclarr.src.yml (sizes and formats from .env)
  recyclarr/custom-formats/*/release-group-blocked.json   DOWNLOADS_BLOCKED_GROUPS' format
Authentik's blueprints are rendered separately, at apply time (authentik/setup-ssh.sh).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


# (source folder, destination folder): every file in the source is rendered (__KEY__ → .env)
RENDER = [
    ("authentik/templates-src", "authentik/templates/{slug}"),
    ("site-src", "site"),
    ("family-app/ui-src", "family-app/ui"),
]
RENDER_FILES = [("family-app/src-tauri/tauri.conf.src.json", "family-app/src-tauri/tauri.conf.json"),
                ("recyclarr/recyclarr.src.yml", "recyclarr/configs/recyclarr.yml")]

# Recyclarr, per kind: the sizes' .env key, TRaSH Guides' x265 (HD) format and the profile it's scored in
RECYCLARR = {
    "MOVIE": ("MOVIE_SIZE_MB_PER_MIN", "dc98083864ea246d05a42df0d05f81cc", "d1d67249d3890e49bc12e275d989a7e9"),
    "EPISODE": ("EPISODE_SIZE_MB_PER_MIN", "47435ece6b99a0b477caf360e79ba0bb", "72dae194fc92bf828f32cde7744e51a1"),
}
# TRaSH Guides' "Language: Not Original" per kind (the release's audio isn't the film's or series' original language)
ORIGINAL_CF = {"MOVIE": "d6e9318c875905d6cfb5bee961afcea9", "EPISODE": "ae575f95ab639ba5d15f663bf019e3e8"}
# This homelab's own (recyclarr/custom-formats/): "Language: Not Only Original" (audio besides the original) and
# "Release Title: MULTi" (MULTi or dual audio in the title). Two formats, not one with both conditions: Radarr and
# Sonarr match a format only when each kind of condition in it matches (that one would mean "and")
ONLY_ORIGINAL_CF = {"MOVIE": "1d8b2f6c4e0a5f3b9c7d2e1f0a9b8c72", "EPISODE": "0c7a1e5b3d9f4e2a8b6c1d0e9f8a7b61"}
MULTI_CF = {"MOVIE": "5b2f6d0a8c4e9d7f3a1b6c5d4e3f2a16", "EPISODE": "4a1e5c9f7b3d8c6e2f0a5b4c3d2e1f05"}
# DOWNLOADS_BLOCKED_GROUPS' format, written by configure into recyclarr/custom-formats/<service>/ (not in git)
BLOCKED_CF = {"MOVIE": "2e9c3a7d5f1b6a4c0d8e3f2a1b0c9d83", "EPISODE": "3f0d4b8e6a2c7b5d1e9f4a3b2c1d0e94"}
BLOCKED_FILE = "release-group-blocked.json"
SERVICE = {"MOVIE": "radarr", "EPISODE": "sonarr"}
GROUP = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
# The 720p and 1080p qualities both guides size (their names in Radarr and Sonarr alike); remuxes keep the guide's
SIZED = ["HDTV-720p", "WEBDL-720p", "WEBRip-720p", "Bluray-720p",
         "HDTV-1080p", "WEBDL-1080p", "WEBRip-1080p", "Bluray-1080p"]
# Above a release group's tier in both profiles (TRaSH's tiers score up to about 1800): x265 wins when one fits
X265_SCORE = 2000
SIZES = re.compile(r"^(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)$")
# Folders configure owns entirely: a file in them that it didn't write this time is removed
OWNED = ["caddy/enabled"]
# (file or folder inside BRANDING_DIR, destination): copied as they are
COPY = [
    ("mail-logo.png", "authentik/mail-logo.png"),
    ("site", "site"),
    ("app", "family-app/src-tauri/icons"),
]


# Who sees a tile (site/apps.json's variables: $family $kids $paperless $budget $admin $extended). The extended family
# ($extended: in extended-family, not in family or kids) sees only "everyone-with-gifts" (Keepsake's tile):
# tests/unit/test_extended_family.py evaluates each of these
AUDIENCE = {
    "everyone-with-gifts": "or $family $kids $extended",
    "family-and-kids": "or $family $kids",
    "family": "and (or $family $kids) (not $kids)",
    "paperless": "and (or $family $kids) $paperless (not $kids)",
    "budget": "and (or $family $kids) (not $kids) $budget",
    "signed-in": "and (not $kids) (not $extended)",
    # "Add a passkey": the extended family too (their one way to a passkey on a new device)
    "adults-and-extended": "not $kids",
    "admin": "and $admin (not $kids)",
    "operators": "and $operator (not $kids)",
}


def tiles(chosen: list[str]) -> str:
    """The app list of site/apps.json: each chosen component's [[tiles]], by order, each in its audience."""
    import tomllib
    found = []
    for f in sorted((ROOT / "setup/components").glob("*.toml")):
        if chosen and f.stem not in chosen:
            continue
        with open(f, "rb") as fh:
            found += tomllib.load(fh).get("tiles", [])
    q = lambda v: '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'  # noqa: E731
    out = []
    for t in sorted(found, key=lambda t: t["order"]):
        url = f'(printf {q(t["url"])} $u)' if "%s" in t["url"] else q(t["url"])
        pairs = [("id", q(t["id"])), ("name", q(t["name"]))] + ([("kids", q(t["kids"]))] if "kids" in t else []) + [
            ("desc", q(t["desc"])), ("url", url), ("icon", q(t["icon"])), ("status", q(t["status"])), ("group", q(t["group"]))]
        if t.get("netbird"):
            pairs.append(("netbird", "true"))
        out.append(f"{{{{- if {AUDIENCE[t['audience']]} }}}}")
        if t.get("comment"):
            out.append(f"  {{{{- /* {t['comment']} */ -}}}}")
        out.append("  {{- $apps = append $apps (dict " + " ".join(f'"{k}" {v}' for k, v in pairs) + ") -}}")
        out.append("{{- end }}")
    return "\n".join(out)


def blocked_groups(env: dict[str, str]) -> list[str]:
    """DOWNLOADS_BLOCKED_GROUPS: release groups never to download from (comma separated, e.g. ones whose "English"
    track is a dub)."""
    groups = [g.strip() for g in env.get("DOWNLOADS_BLOCKED_GROUPS", "").split(",") if g.strip()]
    for g in groups:
        if not GROUP.match(g):
            raise SystemExit(f"configure: DOWNLOADS_BLOCKED_GROUPS holds release group names (letters, digits, . _ -), "
                             f"comma separated, not {g!r}")
    return groups


def blocked_formats(env: dict[str, str]) -> dict[Path, bytes]:
    """The Release Group: Blocked format per service, for Recyclarr's homelab resource provider; written even with
    no groups (a pattern that matches nothing, and recyclarr.yml doesn't name it)."""
    import json
    groups = blocked_groups(env)
    pattern = "^(" + "|".join(re.escape(g) for g in groups) + ")$" if groups else "^$"
    out = {}
    for kind, service in SERVICE.items():
        cf = {"trash_id": BLOCKED_CF[kind], "trash_scores": {"default": -10000},
              "trash_description": "Written by ./homelab configure from DOWNLOADS_BLOCKED_GROUPS: release groups never to "
                                   "download from.",
              "name": "Release Group: Blocked", "includeCustomFormatWhenRenaming": False,
              "specifications": [{"name": "A blocked group", "implementation": "ReleaseGroupSpecification",
                                  "negate": False, "required": False, "fields": {"value": "(?i)" + pattern}}]}
        out[ROOT / "recyclarr/custom-formats" / service / BLOCKED_FILE] = (json.dumps(cf, indent=2) + "\n").encode()
    return out


def recyclarr(env: dict[str, str]) -> dict[str, str]:
    """recyclarr.src.yml's blocks: MIN/PREFERRED/MAX in MB per minute of runtime for SIZED; the custom formats:
    Language: Not Original and our Not Only Original at -10000 (a release without the original audio, or with any
    other audio besides it, is refused; a file already downloaded is replaced when an original-only one turns up) and x265 (HD) scored X265_SCORE instead of the guide's block; without them a comment."""
    v = {}
    x265 = env.get("DOWNLOADS_PREFER_X265") == "true"
    original = env.get("DOWNLOADS_ORIGINAL_LANGUAGE", "true") != "false"
    groups = blocked_groups(env)
    for kind, (key, x265_cf, profile) in RECYCLARR.items():
        sizes = env.get(key, "")
        m = SIZES.match(sizes)
        if sizes and not (m and float(m[1]) <= float(m[2]) <= float(m[3])):
            raise SystemExit(f"configure: {key} must be MIN/PREFERRED/MAX in MB per minute of runtime, each at least the "
                             f"one before (e.g. 10/40/70), not {sizes!r}")
        if m:
            v[f"RECYCLARR_{kind}_SIZES"] = "\n".join(
                [f"      qualities:   # {key}={sizes}"]
                + [f"        - {{name: {q}, min: {m[1]}, preferred: {m[2]}, max: {m[3]}}}" for q in SIZED])
        else:
            v[f"RECYCLARR_{kind}_SIZES"] = f"      # sizes: TRaSH Guides' ({key} empty)"
        formats = []
        if original:
            formats += [f"      - trash_ids: [{ORIGINAL_CF[kind]}, {ONLY_ORIGINAL_CF[kind]}, {MULTI_CF[kind]}]   # Language: "
                        "Not Original, Not Only Original, Release Title: MULTi (DOWNLOADS_ORIGINAL_LANGUAGE)",
                        "        assign_scores_to:",
                        f"          - trash_id: {profile}   # the guide's score, -10000: below the profile's minimum"]
        if groups:
            formats += [f"      - trash_ids: [{BLOCKED_CF[kind]}]   # Release Group: Blocked (DOWNLOADS_BLOCKED_GROUPS)",
                        "        assign_scores_to:",
                        f"          - trash_id: {profile}   # -10000: refused, a file from one of them replaced"]
        if x265:
            formats += [f"      - trash_ids: [{x265_cf}]   # x265 (HD) (DOWNLOADS_PREFER_X265: the guide refuses x265 at "
                        "1080p, often a re-encode)",
                        "        assign_scores_to:",
                        f"          - trash_id: {profile}",
                        f"            score: {X265_SCORE}"]
        v[f"RECYCLARR_{kind}_FORMATS"] = "\n".join(["    custom_formats:"] + formats) if formats else (
            "    # formats: as TRaSH Guides score them (DOWNLOADS_ORIGINAL_LANGUAGE and DOWNLOADS_PREFER_X265 off)")
    return v


def outputs(env: dict[str, str]) -> dict[Path, bytes]:
    v = render.values(env)
    v["APP_TILES"] = tiles([c for c in env.get("COMPONENTS", "").split(",") if c])
    v.update(recyclarr(env))
    slug = v.get("BRAND_SLUG") or ""
    if not slug or not slug.replace("-", "").isalnum() or slug != slug.lower():
        raise SystemExit('configure: BRAND_SLUG must be set in .env: lowercase letters, digits, "-" (e.g. "smith")')
    branding = ROOT / (env.get("BRANDING_DIR") or "branding/default")
    out: dict[Path, bytes] = {}

    def rendered(src: Path, dst: Path) -> None:
        text = render.render(src.read_text(encoding="utf-8"), v, str(src.relative_to(ROOT)))
        out[dst] = text.encode("utf-8")

    for src_dir, dst_dir in RENDER:
        for src in sorted((ROOT / src_dir).iterdir()):
            rendered(src, ROOT / dst_dir.format(slug=slug) / src.name)
    for src, dst in RENDER_FILES:
        rendered(ROOT / src, ROOT / dst)
    out.update(blocked_formats(env))
    chosen = [c for c in env.get("COMPONENTS", "").split(",") if c]
    for comp_dir in sorted((ROOT / "caddy/components").iterdir()):
        if chosen and comp_dir.name not in chosen:
            continue  # (no COMPONENTS: an install from before the setup engine, everything on)
        for f in sorted(comp_dir.glob("*.caddy")):
            out[ROOT / "caddy/enabled" / f.stem / f"{comp_dir.name}.caddy"] = f.read_bytes()
    for name, dst in COPY:
        src = branding / name
        if src.is_dir():
            for f in sorted(src.iterdir()):
                out[ROOT / dst / f.name] = f.read_bytes()
        elif src.is_file():
            out[ROOT / dst] = src.read_bytes()
        else:
            raise SystemExit(f"configure: {src.relative_to(ROOT)} missing (BRANDING_DIR in .env; see branding/README.md)")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", default=str(ROOT / ".env"))
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    env_path = Path(a.env)
    if not env_path.is_file():
        raise SystemExit(f"configure: {env_path} not found")
    env = render.read_env(env_path)
    stale = []
    # An install from before the setup engine ran everything: COMPONENTS = all, and COMPOSE_PROFILES
    # (without it compose would only see the core services), written once
    if not env.get("COMPONENTS"):
        stale.append(env_path / "COMPONENTS")
        if not a.check:
            sys.path.insert(0, str(ROOT / "lib/setup"))
            import engine
            comps = engine.components()
            on = engine.infer(comps, env)
            engine.upsert_env(env_path, {"COMPONENTS": ",".join(on), "COMPOSE_PROFILES": ",".join(engine.profiles(comps, on))})
            print(f"✓ configure: COMPONENTS = all {len(on)} (as before the setup engine; ./homelab setup --plan changes them)")
    for path, data in outputs(env).items():
        if path.is_file() and path.read_bytes() == data:
            continue
        stale.append(path)
        if not a.check:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.tmp")
            tmp.write_bytes(data)
            tmp.chmod(0o644)
            tmp.replace(path)
    # Files of components no longer chosen
    want = outputs(env) if env.get("COMPONENTS") else {}
    for d in OWNED:
        for f in sorted((ROOT / d).rglob("*")) if (ROOT / d).is_dir() else []:
            if f.is_file() and want and f not in want:
                stale.append(f)
                if not a.check:
                    f.unlink()
    rel = ["COMPONENTS in .env" if p.name == "COMPONENTS" else str(p.relative_to(ROOT)) for p in stale]
    if a.check:
        if rel:
            print("configure needed: " + ", ".join(rel))
            sys.exit(1)
        print("✓ configure: everything up to date")
    elif rel:
        print("✓ configure updated: " + ", ".join(rel))
        if any(r.startswith("caddy/enabled/") for r in rel):
            print("  Caddy's sites changed: docker compose up -d --force-recreate --no-deps caddy")
        if "authentik/mail-logo.png" in rel:
            print("  new mail logo: docker compose up -d --force-recreate --no-deps authentik-worker")
        if any(r.startswith("family-app/") for r in rel):
            print("  the family app changed: rebuild it (RUNBOOK.md \"Family app\")")
    else:
        print("✓ configure: nothing to change")


if __name__ == "__main__":
    main()
