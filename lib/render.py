#!/usr/bin/env python3
"""~/homelab/lib/render.py: fill __KEY__ placeholders from .env (plan Phase 1, "render step").

    render.py [--env FILE] SRC DST       render one file (DST "-" = stdout)
    render.py [--env FILE] --keys        print every placeholder value this .env gives (debug, no secrets used)

.env is read like the scripts and ansible/lookup_plugins/homelab_env.py read it: the last KEY= line
wins, one pair of surrounding quotes is removed. Only the keys in ALLOWED (and the derived ones) may
appear as placeholders, so a template can never pull a secret into a file. An unknown placeholder or
an empty value stops with an error instead of rendering a half-filled file.

Keepsake's texts in Authentik (authentik/texts/<language>.toml, en the source) go into a blueprint two ways:
__TEXTS_A_B__ is a JSON object {language: sections a and b merged} for an expression policy to pick from per
request, and __TEXT_FR_A_KEY__ one text (language fr, section a, key "key") as a JSON string, for a field drawn per
language. Both are JSON, so a text never ends a YAML scalar or a Python string; their own __KEY__ (BRAND) are filled
first. A language whose sections, keys or {placeholders} differ from en's stops with an error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# Instance facts a rendered file may contain. Never add a secret here.
ALLOWED = {
    "DOMAIN", "DOMAIN_ALIAS", "NETBIRD_PROXY_PORT", "NETBIRD_IP",
    "ADMIN_USER", "ADMIN_LOGIN", "ADMIN_NAME", "NOTIFY_TO", "NETBIRD_PEER",
    "BRAND", "BRAND_SLUG", "SIGNIN_TITLE", "PHONE_EXAMPLE", "HOME_COUNTRY", "HOME_COUNTRY_NAME", "TIME_ZONE",
}
# TIME_ZONE as Keepsake defaults it (docker-compose.yml's KEEPSAKE_TZ): the household's dates in Authentik's texts
DEFAULTS = {"NETBIRD_PROXY_PORT": "9443", "TIME_ZONE": "UTC"}
# What each value may look like. Values land unescaped in YAML scalars, Python strings inside Authentik
# expression policies, Django templates, HTML, JSON and CSS, so free text is letters, digits, spaces and
# . , + ( ) / - only: no quotes, braces, %, #, :, <, >, &, backslash or newline (BRAND={…} would be code
# Authentik runs). A key not listed here gets TEXT.
TEXT = re.compile(r"[\w .,+()/-]{1,80}")
FORMAT = {
    "DOMAIN": re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?"),
    "DOMAIN_ALIAS": re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?"),
    "NETBIRD_PROXY_PORT": re.compile(r"[0-9]{1,5}"),
    "NETBIRD_IP": re.compile(r"[0-9]{1,3}(\.[0-9]{1,3}){3}"),
    "ADMIN_USER": re.compile(r"[A-Za-z0-9._-]{1,64}"),
    "ADMIN_LOGIN": re.compile(r"[A-Za-z0-9._@+-]{1,150}"),
    "NOTIFY_TO": re.compile(r"[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9.-]{1,253}"),
    "NETBIRD_PEER": re.compile(r"[A-Za-z0-9._-]{1,63}"),
    "BRAND_SLUG": re.compile(r"[a-z0-9-]{1,40}"),
    "HOME_COUNTRY": re.compile(r"[A-Z]{2}"),
    "TIME_ZONE": re.compile(r"[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}"),
}
# Keepsake's languages (its ADR 0015), en first: the source the others must match
LANGUAGES = ("en", "fr", "de", "hi", "ml")
TEXTS_DIR = Path(__file__).resolve().parent.parent / "authentik" / "texts"
TEXTS = re.compile(r"TEXTS_([A-Z]+(?:_[A-Z]+)*)")
ONE_TEXT = re.compile(r"TEXT_([A-Z]{2})_([A-Z]+)_([A-Z][A-Z0-9_]*)")
FIELD = re.compile(r"\{(\w*)\}")
PLACEHOLDER = re.compile(r"__([A-Z][A-Z0-9_]*?)__")
LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("'\\''", "'")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = LINE.match(line.rstrip("\r"))
        if m:
            values[m.group(1)] = unquote(m.group(2))
    return values


def domains_re(a: str, b: str) -> str:
    """One regex for both domains, written the way the blueprints always had it: example.ch and
    example.com → example\\.(ch|com); unrelated names → (one\\.org|other\\.net)."""
    sa, sb = a.rsplit(".", 1), b.rsplit(".", 1)
    if len(sa) == len(sb) == 2 and sa[0] == sb[0]:
        return f"{re.escape(sa[0])}\\.({re.escape(sa[1])}|{re.escape(sb[1])})"
    return f"({re.escape(a)}|{re.escape(b)})"


def known_zone(name: str) -> bool:
    """A zone the time zone database has (Authentik's expressions would otherwise show UTC times without a word).
    Without any database here (no tzdata) nothing can be checked, so the name's form alone decides."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return not available_timezones()


def values(env: dict[str, str]) -> dict[str, str]:
    v = {k: env.get(k, "") or DEFAULTS.get(k, "") for k in ALLOWED}
    bad = sorted(k for k, x in v.items() if x and not FORMAT.get(k, TEXT).fullmatch(x))
    if bad:
        raise SystemExit("render.py: not allowed in .env: " + ", ".join(bad)
                         + " (free text: letters, digits, spaces and . , + ( ) / - only)")
    if not known_zone(v["TIME_ZONE"]):
        raise SystemExit(f"render.py: TIME_ZONE={v['TIME_ZONE']} is no time zone (one like Europe/Zurich or UTC)")
    v["PUBLIC_PORT"] = v["NETBIRD_PROXY_PORT"]
    v["ADMIN_LOGIN"] = v["ADMIN_LOGIN"] or v["ADMIN_USER"]
    if v["DOMAIN"]:
        v["DOMAIN_RE"] = re.escape(v["DOMAIN"])
        # The family app's bundle id: the domain reversed (example.com → com.example.family)
        v["APP_ID"] = ".".join(reversed(v["DOMAIN"].lower().split("."))) + ".family"
        if v["DOMAIN_ALIAS"]:
            v["DOMAINS_RE"] = domains_re(v["DOMAIN"], v["DOMAIN_ALIAS"])
    return v


def texts(v: dict[str, str], folder: Path | None = None) -> dict[str, dict[str, dict]]:
    """{language: {section: {key: text or list of texts}}} from folder/<language>.toml, __KEY__ filled from v.
    Every language has en's sections and keys, each text the same {placeholders} and a list the same length."""
    import tomllib   # 3.11+: lib/portable.sh; imported here, so rendering without texts needs no more

    out: dict[str, dict[str, dict]] = {}
    for lang in LANGUAGES:
        path = (folder or TEXTS_DIR) / f"{lang}.toml"
        out[lang] = tomllib.loads(render(path.read_text(encoding="utf-8"), v, str(path), with_texts=False))
    src = out["en"]

    def shape(x):
        if isinstance(x, str):
            return sorted(FIELD.findall(x))
        if isinstance(x, list) and x and all(isinstance(i, str) and i for i in x):
            return len(x)
        return None

    bad = []
    for lang, got in out.items():
        for sec in sorted(set(src) | set(got)):
            a, b = src.get(sec), got.get(sec)
            if not isinstance(a, dict) or not isinstance(b, dict) or not re.fullmatch(r"[a-z]+", sec):
                bad.append(f"{lang}: section [{sec}]")
                continue
            for key in sorted(set(a) | set(b)):
                if key not in a or key not in b or not re.fullmatch(r"[a-z][a-z0-9_]*", key) \
                        or shape(a[key]) is None or shape(a[key]) != shape(b[key]) or b[key] == "":
                    bad.append(f"{lang}: {sec}.{key}")
    if bad:
        raise SystemExit("render.py: authentik/texts: not like en.toml: " + ", ".join(bad))
    return out


def render(text: str, v: dict[str, str], name: str, with_texts: bool = True) -> str:
    missing: set[str] = set()
    loaded: dict[str, dict[str, dict]] = {}

    def texts_value(key: str) -> str | None:
        """__TEXTS_A_B__ / __TEXT_XX_A_KEY__ as JSON, or None when the key is neither or names nothing there"""
        m, one = TEXTS.fullmatch(key), ONE_TEXT.fullmatch(key)
        if not (m or one):
            return None
        if not loaded:
            loaded.update(texts(v))
        if one:
            lang, sec, k = one.group(1).lower(), one.group(2).lower(), one.group(3).lower()
            value = loaded.get(lang, {}).get(sec, {}).get(k)
            return json.dumps(value, ensure_ascii=False) if isinstance(value, str) else None
        secs = m.group(1).lower().split("_")
        if any(s not in loaded["en"] for s in secs):
            return None
        merged = {}
        for lang in LANGUAGES:
            merged[lang] = {}
            for sec in secs:
                if set(merged[lang]) & set(loaded[lang][sec]):
                    raise SystemExit(f"render.py: {name}: __{key}__: sections share a key")
                merged[lang].update(loaded[lang][sec])
        return json.dumps(merged, ensure_ascii=False, sort_keys=True)

    def sub(m: re.Match) -> str:
        key = m.group(1)
        if with_texts and key.startswith("TEXT"):
            value = texts_value(key)
            if value is not None:
                return value
        if not v.get(key):
            missing.add(key)
            return m.group(0)
        return v[key]

    out = PLACEHOLDER.sub(sub, text)
    if missing:
        unknown = sorted(k for k in missing if k not in v)
        empty = sorted(k for k in missing if k in v)
        msg = []
        if unknown:
            msg.append("unknown placeholder(s) " + ", ".join(unknown))
        if empty:
            msg.append("empty in .env: " + ", ".join(empty) + ' (section "Your instance" in .env.example)')
        raise SystemExit(f"render.py: {name}: " + "; ".join(msg))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", default=str(Path(__file__).resolve().parent.parent / ".env"))
    ap.add_argument("--keys", action="store_true")
    ap.add_argument("src", nargs="?")
    ap.add_argument("dst", nargs="?")
    a = ap.parse_args()
    v = values(read_env(Path(a.env)))
    if a.keys:
        for k in sorted(v):
            print(f"{k}={v[k]}")
        return
    if not (a.src and a.dst):
        ap.error("SRC and DST needed")
    out = render(Path(a.src).read_text(encoding="utf-8"), v, a.src)
    if a.dst == "-":
        sys.stdout.write(out)
    else:
        Path(a.dst).write_text(out, encoding="utf-8")


if __name__ == "__main__":
    main()
