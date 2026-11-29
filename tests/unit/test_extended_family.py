"""The extended family (authentik/gifts.yaml): Gifts and nothing else. No other app binds extended-family, every other
app binds some group (an app without bindings opens to anyone signed in), the home page shows them only the Gifts tile,
the Google source never links to an existing account by address, and the invitation flow enrols with a passkey only."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
import configure  # noqa: E402


def entries(path: Path) -> list[str]:
    """A blueprint's entries, each as its text (they start at `  - model:`)"""
    text = path.read_text()
    return ["model: " + e for e in re.split(r"\n  - model: ", text)[1:]]


def model(e: str) -> str:
    return e.split("\n", 1)[0].removeprefix("model: ").strip()


def field(e: str, key: str) -> str | None:
    m = re.search(rf"(?m)^\s+{re.escape(key)}: (.*)$", e)
    return m.group(1).strip() if m else None


def apps_and_bindings():
    """{(file, slug): [(group or 'policy', negate)]} for every application in authentik/*.yaml (bindings anywhere)"""
    apps, binds = {}, []
    for f in sorted((ROOT / "authentik").glob("*.yaml")):
        for e in entries(f):
            if model(e) == "authentik_core.application" and "state: absent" not in e:
                key = field(e, "id") or field(e, "slug")
                apps[(f.name, field(e, "slug"))] = (f.name, key)
            elif model(e) == "authentik_policies.policybinding":
                binds.append((f.name, field(e, "target"), field(e, "group") or "policy", "negate: true" in e))
    out = {}
    for (fname, slug), (afile, key) in apps.items():
        out[(fname, slug)] = [(g, n) for bf, target, g, n in binds
                              if (bf == afile and target == f"!KeyOf {key}")
                              or target == f"!Find [authentik_core.application, [slug, {slug}]]"]
    return out


class ExtendedFamily(unittest.TestCase):
    def test_only_gifts_lets_them_in(self):
        found = apps_and_bindings()
        self.assertIn(("gifts.yaml", "gifts"), found)
        for (f, slug), binds in found.items():
            groups = {g for g, neg in binds if not neg}
            ext = {g for g in groups if "extended-family" in g}
            if slug == "gifts":
                self.assertEqual(ext, {"!KeyOf extended-family"}, "Gifts lets in extended-family")
                self.assertTrue(any("name, family]" in g for g in groups) and any("name, kids]" in g for g in groups))
            else:
                self.assertFalse(ext, f"{f} {slug}: extended-family is for Gifts only")
            if slug == "home":
                # bound to nobody (any signed-in person), but never someone waiting for approval
                self.assertIn(("!KeyOf extended-family-pending", True), binds)
                self.assertFalse(groups, "home: no positive binding (everyone signed in)")
            else:
                self.assertTrue(groups or any(g == "policy" for g, n in binds),
                                f"{f} {slug}: no binding, so anyone signed in (the extended family too) gets in")
        # nobody binds the waiting group, except as Home's refusal
        for f in (ROOT / "authentik").glob("*.yaml"):
            for e in entries(f):
                if model(e) == "authentik_policies.policybinding" and "extended-family-pending" in (field(e, "group") or ""):
                    self.assertTrue("negate: true" in e, f"{f.name}: extended-family-pending lets someone in")

    def test_home_page_shows_them_only_gifts(self):
        # Evaluates each audience (Go template's and/or/not over the variables) for someone in extended-family only
        def ev(expr: str, v: dict[str, bool]) -> bool:
            toks = re.findall(r"\(|\)|[^\s()]+", expr)
            pos = 0

            def term():
                nonlocal pos
                t = toks[pos]
                pos += 1
                if t == "(":
                    r = call()
                    assert toks[pos] == ")"
                    pos += 1
                    return r
                if t.startswith("$"):
                    return v[t[1:]]
                pos -= 1
                return call()

            def call():
                nonlocal pos
                op = toks[pos]
                pos += 1
                args = []
                while pos < len(toks) and toks[pos] != ")":
                    args.append(term())
                return {"and": all, "or": any}[op](args) if op != "not" else not args[0]

            r = call()
            self.assertEqual(pos, len(toks), expr)
            return r

        names = ["family", "kids", "paperless", "budget", "admin", "operator", "extended"]
        ext = dict.fromkeys(names, False) | {"extended": True}
        seen = {a for a, e in configure.AUDIENCE.items() if ev(e, ext)}
        self.assertEqual(seen, {"everyone-with-gifts"})
        fam = dict.fromkeys(names, False) | {"family": True}
        self.assertTrue(ev(configure.AUDIENCE["everyone-with-gifts"], fam))
        # and only Gifts' tile has that audience
        sys.path.insert(0, str(ROOT / "lib/setup"))
        import engine
        with_it = [(c, t["id"]) for c, d in engine.components().items() for t in d.get("tiles", [])
                   if t["audience"] == "everyone-with-gifts"]
        self.assertEqual(with_it, [("gifts", "gifts")])
        src = (ROOT / "site-src/apps.json").read_text()
        self.assertIn('$extended := and (has "extended-family" $groups) (not $family) (not $kids)', src)

    def test_google_never_links_by_address(self):
        for f in (ROOT / "authentik").glob("*.yaml"):
            for e in entries(f):
                if model(e).startswith("authentik_sources_"):
                    if model(e).endswith("propertymapping"):
                        continue
                    mode = field(e, "user_matching_mode")
                    self.assertIn(mode, ("email_deny", "username_deny"), f"{f.name}: a source that may take over an account")
        e = next(e for e in entries(ROOT / "authentik/gifts-google.yaml") if model(e) == "authentik_sources_oauth.oauthsource")
        self.assertEqual(field(e, "slug"), "google")   # Google's redirect URI names it
        self.assertEqual(field(e, "enrollment_flow"), "!Find [authentik_flows.flow, [slug, extended-family-source-enrollment]]")
        self.assertEqual(field(e, "authentication_flow"), "!Find [authentik_flows.flow, [slug, extended-family-source-login]]")
        self.assertIn("!Env GOOGLE_CLIENT_SECRET", e)

    def test_flows(self):
        es = entries(ROOT / "authentik/gifts.yaml")
        by_id = {field(e, "id"): e for e in es if field(e, "id")}
        stages = lambda flow: [field(e, "stage") for e in es  # noqa: E731
                               if model(e) == "authentik_flows.flowstagebinding" and field(e, "target") == f"!KeyOf {flow}"]
        invite = stages("invite-flow")
        self.assertEqual(invite, ["!KeyOf invite-invitation", "!KeyOf invite-prompt", "!KeyOf invite-write",
                                  "!KeyOf invite-passkey", "!KeyOf invite-login"])
        self.assertIn("continue_flow_without_invitation: false", by_id["invite-invitation"])
        self.assertIn("create_users_group: !KeyOf extended-family\n", by_id["invite-write"])
        self.assertEqual(model(by_id["invite-passkey"]), "authentik_stages_authenticator_webauthn.authenticatorwebauthnstage")
        models = [model(by_id[s.removeprefix("!KeyOf ")]) for s in invite]
        self.assertFalse([m for m in models if "password" in m], "a password stage in the invitation flow")
        self.assertNotIn("password", " ".join(e for e in es if model(e) == "authentik_stages_prompt.prompt"))
        # Google: the account only in the waiting group, and no session in its enrolment
        enrol = stages("source-enrol-flow")
        self.assertEqual(enrol, ["!KeyOf address-taken-deny", "!KeyOf source-write", "!KeyOf source-told"])
        self.assertIn("create_users_group: !KeyOf extended-family-pending\n", by_id["source-write"])
        self.assertFalse(any("login" in s for s in enrol))
        self.assertIn("email__iexact", by_id["address-taken"])
        # Signing in with Google: the two refusals come before the session
        self.assertEqual(stages("source-login-flow"), ["!KeyOf waiting-deny", "!KeyOf not-extended-deny", "!KeyOf invite-login"])


class KeepsakeKeys(unittest.TestCase):
    """Keepsake's keys (keepsake/keys/) apart from its data: never in backup.sh's archive, never in git, read-only in
    the container and outside /data (Keepsake's ADR 0004: a copy of the data and the key together opens every draw)."""

    def test_not_in_the_backup(self):
        src = (ROOT / "backup.sh").read_text()
        config = re.search(r"(?m)^config=\((.*)\)$", src).group(1).split()
        self.assertNotIn("keepsake", config)
        self.assertFalse([c for c in config if c.startswith("keepsake")])
        code = "\n".join(line for line in src.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotRegex(code, r"keepsake/|keepsake-keys")
        self.assertIn("vol_tar keepsake-data", src)

    def test_compose_and_git(self):
        compose = (ROOT / "docker-compose.yml").read_text()
        svc = compose[compose.index("\n  keepsake:\n"):]
        svc = svc[:svc.index("\n\n")]
        self.assertIn("- ./keepsake/keys:/keys:ro,Z", svc)
        self.assertIn("- keepsake-data:/data\n", svc)
        self.assertIn("KEEPSAKE_SEALING_KEY_FILE: /keys/sealing.key", svc)
        self.assertNotRegex(svc, r"KEEPSAKE_(SEALING|VAPID)_KEY:")   # a value would show in docker inspect
        self.assertNotIn("ports:", svc)
        for want in ("read_only: true", "cap_drop: [ALL]", "pids_limit: 64", "mem_limit: 256m", "tmpfs: [/tmp]",
                     "KEEPSAKE_TRUSTED_PROXY: 172.21.1.11", "KEEPSAKE_EDGE_IDENTITY: homerslab-v1", "<<: *hardening"):
            self.assertIn(want, svc)
        self.assertIn("/keepsake/keys/", (ROOT / ".gitignore").read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
