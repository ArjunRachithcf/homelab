"""The extended family (authentik/gifts.yaml): Gifts and nothing else. No other app binds extended-family, every other
app binds some group (an app without bindings opens to anyone signed in), the home page shows them only the Gifts tile,
the Google source never links to an existing account by address, and the invitation flow enrols with a passkey only."""
import re
import subprocess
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
                # mode all: in family, kids or extended-family (its policy), and not waiting (pending wins)
                self.assertEqual(sorted(binds), [("!KeyOf extended-family-pending", True), ("policy", False)])
            elif slug == "home":
                # an allow-list (an account in no group gets nothing), never a negated binding
                self.assertEqual({g.split("[name, ")[-1].rstrip("]") for g in groups},
                                 {"family", "!KeyOf kids-group", "authentik Admins", "operators",
                                  "!KeyOf extended-family"})
                self.assertFalse([b for b in binds if b[1]], "home: a negated binding (mode any lets everyone in)")
            else:
                self.assertFalse(ext, f"{f} {slug}: extended-family is for Gifts only")
                self.assertTrue(groups or any(g == "policy" for g, n in binds),
                                f"{f} {slug}: no binding, so anyone signed in (the extended family too) gets in")
        for f in (ROOT / "authentik").glob("*.yaml"):
            # nobody binds the waiting group except as a refusal, and no other blueprint's policy names the groups
            for e in entries(f):
                if model(e) == "authentik_policies.policybinding" and "extended-family-pending" in (field(e, "group") or ""):
                    self.assertTrue("negate: true" in e, f"{f.name}: extended-family-pending lets someone in")
            if f.name not in ("gifts.yaml", "gifts-google.yaml", "hardening.yaml"):
                self.assertNotIn("extended-family", f.read_text(), f.name)
        gifts = {field(e, "id"): e for e in entries(ROOT / "authentik/gifts.yaml") if field(e, "id")}
        self.assertIn("policy_engine_mode: all", gifts["gifts-app"])
        self.assertIn('("family", "kids", "extended-family")', gifts["gifts-member"])
        # Google's session: exactly {extended-family}
        # all its groups (inherited too), never a superuser; and the session itself bound to the positive rule, so a
        # policy that errors refuses (a deny stage gated by a failing policy would drop out)
        self.assertIn('u.is_superuser or set(u.all_groups()', gifts["is-not-extended"])
        self.assertIn('!= {"extended-family"}', gifts["is-not-extended"])
        self.assertIn('not u.is_superuser and set(u.all_groups()', gifts["is-only-extended"])
        self.assertIn('== {"extended-family"}', gifts["is-only-extended"])
        login = [e for e in entries(ROOT / "authentik/gifts.yaml") if model(e) == "authentik_policies.policybinding"
                 and field(e, "target") == "!KeyOf source-login-session"]
        self.assertEqual([field(e, "policy") for e in login], ["!KeyOf is-only-extended"])
        self.assertIn("re_evaluate_policies: true", gifts["source-login-session"])
        # the two groups: no parent, never superuser (hardening puts them back)
        for g in ("extended-family", "extended-family-pending"):
            self.assertIn("is_superuser: false\n", gifts[g])
            self.assertIn("parents: []\n", gifts[g])
        # hardening only skips their phone prompt
        hard = (ROOT / "authentik/hardening.yaml").read_text()
        self.assertEqual(hard.count("extended-family"), 1)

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
        self.assertEqual(seen, {"everyone-with-gifts", "adults-and-extended"})
        fam = dict.fromkeys(names, False) | {"family": True}
        self.assertTrue(ev(configure.AUDIENCE["everyone-with-gifts"], fam))
        # and only Gifts' tile has that audience
        sys.path.insert(0, str(ROOT / "lib/setup"))
        import engine
        with_it = [(c, t["id"]) for c, d in engine.components().items() for t in d.get("tiles", [])
                   if t["audience"] == "everyone-with-gifts"]
        self.assertEqual(with_it, [("gifts", "gifts")])
        passkey = [(c, t["id"]) for c, d in engine.components().items() for t in d.get("tiles", [])
                   if t["audience"] == "adults-and-extended"]
        self.assertEqual(passkey, [("core", "passkey")])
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
        self.assertEqual(invite, ["!KeyOf invite-invitation", "!KeyOf invite-prompt", "!KeyOf address-taken-deny",
                                  "!KeyOf invite-write", "!KeyOf invite-passkey", "!KeyOf invite-login"])
        self.assertIn("continue_flow_without_invitation: false", by_id["invite-invitation"])
        self.assertIn("create_users_group: !KeyOf extended-family\n", by_id["invite-write"])
        self.assertEqual(model(by_id["invite-passkey"]), "authentik_stages_authenticator_webauthn.authenticatorwebauthnstage")
        models = [model(by_id[s.removeprefix("!KeyOf ")]) for s in invite]
        self.assertFalse([m for m in models if "password" in m], "a password stage in the invitation flow")
        self.assertNotIn("password", " ".join(e for e in es if model(e) == "authentik_stages_prompt.prompt"))
        # Google: the account only in the waiting group, and no session in its enrolment
        enrol = stages("source-enrol-flow")
        self.assertEqual(enrol, ["!KeyOf unverified-deny", "!KeyOf address-taken-deny", "!KeyOf source-write",
                                 "!KeyOf source-told"])
        self.assertIn("create_users_group: !KeyOf extended-family-pending\n", by_id["source-write"])
        self.assertFalse(any("login" in s for s in enrol))
        self.assertIn("email__iexact", by_id["address-taken"])
        # Signing in with Google: the two refusals come before the session
        self.assertEqual(stages("source-login-flow"), ["!KeyOf waiting-deny", "!KeyOf not-extended-deny", "!KeyOf invite-login"])


    def test_approve_flow(self):
        """The push's and mail's button: admins only, NetBird only, the passkey every time, the form re-checks it all
        on submit, and nothing in the link names anyone"""
        es = entries(ROOT / "authentik/gifts.yaml")
        by_id = {field(e, "id"): e for e in es if field(e, "id")}
        flow = by_id["approve-flow"]
        self.assertIn("slug: extended-family-approve\n", flow)
        self.assertIn("authentication: require_authenticated", flow)
        self.assertIn("policy_engine_mode: all", flow)
        binds = [e for e in es if model(e) == "authentik_policies.policybinding" and field(e, "target") == "!KeyOf approve-flow"]
        self.assertEqual(sorted(field(e, "group") or field(e, "policy") for e in binds),
                         ["!Find [authentik_core.group, [name, authentik Admins]]", "!KeyOf approve-from-netbird"])
        mesh = by_id["approve-from-netbird"]
        self.assertIn('ip_network("100.64.0.0/10")', mesh)
        self.assertNotIn("172.21", mesh, "NetBird only, not this PC's own bridge")
        key = by_id["approve-passkey"]
        for line in ("device_classes: [webauthn]", "webauthn_user_verification: required",
                     "not_configured_action: deny", "last_auth_threshold: seconds=0"):
            self.assertIn(line, key)
        stages = [field(e, "stage") for e in es
                  if model(e) == "authentik_flows.flowstagebinding" and field(e, "target") == "!KeyOf approve-flow"]
        self.assertEqual(stages, ["!KeyOf approve-passkey", "!KeyOf approve-form", "!KeyOf approve-done"])
        self.assertIn("validation_policies: [!KeyOf approve-decide]", by_id["approve-form"])
        decide = by_id["approve-decide"]
        for must in ('ip_network("100.64.0.0/10")', '"authentik/impersonate/user" in http.session',
                     'groups__name="authentik Admins"', "is_active=True", "fresh(me)", "select_for_update()",
                     'Event.new("extended_family_decision"', "except Exception", 'name="extended-family-approve-passkey"'):
            self.assertIn(must, decide)
        self.assertNotIn(".delete()", decide, "deny turns the account off, never deletes it")
        self.assertIn("p.is_active = False", decide)
        # the list comes from the database (the group), only for an admin over NetBird
        person = by_id["f-person"]
        self.assertIn('name="extended-family-pending"', person)
        self.assertIn('ip_network("100.64.0.0/10")', person)
        self.assertIn('name="authentik Admins"', person)
        # Authentik preselects a choice field's first choice: never a person, never an answer
        self.assertIn('[{"label": "Choose who…", "value": "-"}] +', person)
        self.assertIn('return [{"label": "Choose…", "value": "-"},', by_id["f-decision"])
        # the link: the flow, nothing more (no user, no query)
        notify = by_id["pending-notify"]
        link = re.search(r'"approve_url": "([^"]+)"', notify).group(1)
        self.assertEqual(link, "https://auth.__DOMAIN__:__PUBLIC_PORT__/if/flow/extended-family-approve/")
        self.assertIn('"Click": member["approve_url"]', notify)
        self.assertIn("view, Approve or deny, {member['approve_url']}", notify)
        for t in ("approval_notice.html", "approval_notice.txt"):
            self.assertIn("{{ member.approve_url }}", (ROOT / "authentik/templates-src" / t).read_text())
        # Caddy refuses the flow off NetBird, the page and the executor's API, every request
        caddy = (ROOT / "caddy/components/gifts/authentik.caddy").read_text()
        self.assertIn("path /if/flow/extended-family-approve* /api/v3/flows/executor/extended-family-approve*", caddy)
        self.assertIn("not remote_ip 100.64.0.0/10\n", caddy)

    def test_invite_create_flow(self):
        """The page that makes an invitation: admins only, NetBird only, the passkey every time, the form re-checks it
        all on submit and makes one invitation as `setup-ssh.sh invite` does; the link never in an event or a log"""
        es = entries(ROOT / "authentik/gifts.yaml")
        by_id = {field(e, "id"): e for e in es if field(e, "id")}
        flow = by_id["invite-create-flow"]
        self.assertIn("slug: extended-family-invite-create\n", flow)
        self.assertIn("authentication: require_authenticated", flow)
        self.assertIn("policy_engine_mode: all", flow)
        self.assertIn("designation: stage_configuration", flow)
        binds = [e for e in es if model(e) == "authentik_policies.policybinding"
                 and field(e, "target") == "!KeyOf invite-create-flow"]
        self.assertEqual(sorted(field(e, "group") or field(e, "policy") for e in binds),
                         ["!Find [authentik_core.group, [name, authentik Admins]]", "!KeyOf invite-create-from-netbird"])
        mesh = by_id["invite-create-from-netbird"]
        self.assertIn('ip_network("100.64.0.0/10")', mesh)
        self.assertNotIn("172.21", mesh, "NetBird only, not this PC's own bridge")
        key = by_id["invite-create-passkey"]
        for line in ("device_classes: [webauthn]", "webauthn_user_verification: required",
                     "not_configured_action: deny", "last_auth_threshold: seconds=0"):
            self.assertIn(line, key)
        stages = [field(e, "stage") for e in es
                  if model(e) == "authentik_flows.flowstagebinding" and field(e, "target") == "!KeyOf invite-create-flow"]
        self.assertEqual(stages, ["!KeyOf invite-create-passkey", "!KeyOf invite-create-form", "!KeyOf invite-create-done"])
        self.assertIn("validation_policies: [!KeyOf invite-create-make]", by_id["invite-create-form"])
        make = by_id["invite-create-make"]
        for must in ('ip_network("100.64.0.0/10")', '"authentik/impersonate/user" in http.session',
                     'groups__name="authentik Admins"', "is_active=True", "fresh(me)", "except Exception",
                     'name="extended-family-invite-create-passkey"', 'slug="extended-family-invite"',
                     "single_use=True", "expiring=True", "created_by=me", "fixed_data={}", "1 <= n <= 30",
                     "with audit_ignore():", 'Event.new("extended_family_invitation"'):
            self.assertIn(must, make)
        # the event names the invitation, never its key (the link)
        event = make[make.index('Event.new("extended_family_invitation"'):]
        event = event[:event.index(".from_http(")]
        self.assertNotIn("invite_uuid", event)
        self.assertNotIn("pk", event)
        self.assertNotIn("invite_uuid", make)
        self.assertNotRegex(make, r"ak_send_email|urlopen|ak_logger\.\w+\([^)]*inv\b")
        # the days default to 14; the last page only for the one who made it, from the database
        self.assertIn('initial_value: "14"', by_id["f-invite-days"])
        self.assertIn("type: number", by_id["f-invite-days"])
        for fid in ("f-invite-link", "f-invite-send"):
            f = by_id[fid]
            self.assertIn("user__pk=user.pk", f)
            self.assertIn("created_by__pk=user.pk", f)
            self.assertIn('flow__slug="extended-family-invite"', f)
            self.assertIn("expires__gt=now()", f)
            self.assertIn("https://auth.__DOMAIN__:__PUBLIC_PORT__/if/flow/extended-family-invite/?itoken=", f)
        self.assertIn("escape(", by_id["f-invite-send"])
        # Caddy refuses it off NetBird, the page and the executor's API; the invitation itself stays public
        caddy = (ROOT / "caddy/components/gifts/authentik.caddy").read_text()
        self.assertIn("path /if/flow/extended-family-invite-create* /api/v3/flows/executor/extended-family-invite-create*",
                      caddy)
        code = "\n".join(x for x in caddy.splitlines() if not x.startswith("#"))
        self.assertNotRegex(code, r"extended-family-invite(?!-create)")
        # where it's linked: Keepsake, the approval's last page, the admins' tile
        compose = (ROOT / "docker-compose.yml").read_text()
        svc = compose[compose.index("\n  keepsake:\n"):]
        svc = svc[:svc.index("\n\n")]
        self.assertIn("KEEPSAKE_INVITE_URL: https://auth.${DOMAIN}:${NETBIRD_PROXY_PORT:-9443}"
                      "/if/flow/extended-family-invite-create/\n", svc)
        self.assertIn("KEEPSAKE_SIGN_OUT_URL: https://auth.${DOMAIN}:${NETBIRD_PROXY_PORT:-9443}"
                      "/flows/-/default/invalidation/\n", svc)
        # signed out, the welcome page's button: the outpost's start on Gifts' own origin, back to its home
        self.assertIn("KEEPSAKE_SIGN_IN_URL: /outpost.goauthentik.io/start?rd=/\n", svc)
        # its "New in the family?" door: Sign in with Google (the source's slug), whose new account waits for approval;
        # only with a Google client, else empty (invitations only: the door asks for one). Built from the domain and
        # the public port alone, the same bytes for everyone: no other variable, no name
        join = ("${GOOGLE_CLIENT_ID:+${GOOGLE_CLIENT_SECRET:+https://auth.${DOMAIN}:${NETBIRD_PROXY_PORT:-9443}"
                "/source/oauth/login/google/}}")
        self.assertIn(f"KEEPSAKE_JOIN_URL: {join}\n", svc)
        # gated on the ID and the secret both, as the source is (gifts.toml's optional_blueprints: only when every !Env
        # gifts-google.yaml reads is set; the wizard's google_on): an ID alone would open a 404 for every visitor
        self.assertEqual(set(re.findall(r"\$\{(\w+)", join)),
                         {"GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "DOMAIN", "NETBIRD_PROXY_PORT"})
        google_env = set(re.findall(r"!Env (\w+)", (ROOT / "authentik/gifts-google.yaml").read_text()))
        self.assertLessEqual(google_env, set(re.findall(r"\$\{(\w+):\+", join)))
        # the secret only as a presence test: its value never reaches Keepsake or `docker compose config`
        compose = (ROOT / "docker-compose.yml").read_text()
        self.assertEqual(re.findall(r"\$\{GOOGLE_CLIENT_SECRET[^\w]{0,2}", compose), ["${GOOGLE_CLIENT_SECRET:+"])
        google = (ROOT / "authentik/gifts-google.yaml").read_text()
        source = google[google.index("model: authentik_sources_oauth.oauthsource\n"):]
        self.assertIn("slug: google\n", source[:source.index("attrs:")])
        self.assertIn("[slug, extended-family-source-enrollment]", source)
        self.assertLess(svc.index("KEEPSAKE_INVITE_URL:"), svc.index("KEEPSAKE_JOIN_URL:"))
        self.assertLess(svc.index("KEEPSAKE_JOIN_URL:"), svc.index("    volumes:"))
        # Google set up later: the wizard recreates Keepsake once the source is there, so the door appears
        wizard = (ROOT / "family-wizard.sh").read_text()
        stage = wizard[wizard.index("\nstage_google() {"):]
        stage = stage[:stage.index("\n}\n")]
        self.assertLess(stage.index("setup-ssh.sh component gifts"), stage.index("docker compose up -d --no-deps keepsake"))
        # what signs people in, by the brand's name; Keepsake refuses to start on anything but 1 to 40 letters,
        # digits, spaces and . - ' (its edgeNameOf), so the defaults and typical brands have to pass that
        self.assertIn("KEEPSAKE_EDGE_NAME: ${BRAND:-Home}\n", svc)

        sys.path.insert(0, str(ROOT / "lib/setup"))
        import engine
        edge_name_ok = engine.edge_name_ok
        brands = [engine.components()["core"]["options"]["BRAND"]["default"]]
        for env in (".env.example", "tests/fixtures/full.env"):
            brands += re.findall(r"(?m)^BRAND=(.*)$", (ROOT / env).read_text())
        # 40 in UTF-16 code units, as Keepsake counts: a letter beyond the BMP (𝐀, U+1D400) counts twice
        for ok in brands + ["Smith", "The Smiths' Home", "Zoë-Müller", "St. Gallen", "x" * 40, "ë" * 40, "𝐀" * 20]:
            self.assertTrue(edge_name_ok(ok), ok)
        for bad in ("Smith & Co", "Smith_home", "Smiths’ Home", "Home!", "x" * 41, "𝐀" * 21, "x" * 39 + "𝐀"):
            self.assertFalse(edge_name_ok(bad), bad)
        # the setup engine refuses such a BRAND with Gifts on (./homelab setup, configure), and only then
        comps = engine.components()
        for bad in ("Smith & Co", " ", "x" * 41):
            plan = engine.make_plan(comps, {}, ["gifts"], "none", given={"BRAND": bad})
            self.assertIn("BRAND", [k for k, _ in plan.invalid], bad)
        plan = engine.make_plan(comps, {"BRAND": "Smith & Co"}, ["gifts"], "none")  # already in .env
        self.assertIn("BRAND", [k for k, _ in plan.invalid])
        self.assertNotIn("BRAND", [k for k, _ in engine.make_plan(comps, {}, ["gifts"], "none").invalid])
        plan = engine.make_plan(comps, {}, ["core"], "none", given={"BRAND": "Smith & Co"})
        self.assertNotIn("gifts", plan.resolution.enabled)
        self.assertNotIn("BRAND", [k for k, _ in plan.invalid])
        self.assertIn("/if/flow/extended-family-invite-create/", by_id["f-approve-invite"])
        tile = next(t for t in engine.components()["gifts"]["tiles"] if t["id"] == "gifts-invite")
        self.assertEqual((tile["audience"], tile.get("netbird"), tile["url"]),
                         ("admin", True, "https://auth.%s/if/flow/extended-family-invite-create/"))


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
        for want in ("read_only: true", "cap_drop: [ALL]", "pids_limit: 64", "mem_limit: 256m", "cpus: 0.25", "tmpfs: [/tmp]",
                     "KEEPSAKE_TRUSTED_PROXY: 172.21.1.11", "KEEPSAKE_EDGE_IDENTITY: homerslab-v1", "<<: *hardening"):
            self.assertIn(want, svc)
        self.assertIn("/keepsake/keys/", (ROOT / ".gitignore").read_text().splitlines())



class KeepsakePin(unittest.TestCase):
    """KEEPSAKE_REF, the one Keepsake commit Gifts runs, is the same wherever it is written: a default left behind in
    one place would build or start an older Keepsake, which ignores the settings the newer one reads (KEEPSAKE_JOIN_URL)."""

    PLACES = {
        "docker-compose.yml": r"image: homelab-keepsake:\$\{KEEPSAKE_REF:-([0-9a-f]{40})\}",
        ".env.example": r"(?m)^KEEPSAKE_REF=([0-9a-f]{40})$",
        "setup/components/gifts.toml": r"(?ms)^\[options\.KEEPSAKE_REF\].*?^default = \"([0-9a-f]{40})\"",
        "keepsake/build.sh": r"REF=\$\{REF:-([0-9a-f]{40})\}",
        "family-wizard.sh": r"_existing KEEPSAKE_REF \|\| echo ([0-9a-f]{40})\)",
        "docs/components.md": r"\| `KEEPSAKE_REF` \| default `([0-9a-f]{40})`",
        "tests/fixtures/full.env": r"(?m)^KEEPSAKE_REF=([0-9a-f]{40})$",
        "tests/golden/full/compose.json": r"\"image\": \"homelab-keepsake:([0-9a-f]{40})\"",
    }

    def test_one_commit_everywhere(self):
        found = {}
        for rel, pattern in self.PLACES.items():
            refs = re.findall(pattern, (ROOT / rel).read_text())
            self.assertEqual(len(refs), 1, rel)
            found[rel] = refs[0]
        self.assertEqual(len(set(found.values())), 1, found)
        # and nowhere else in the public tree (git's files, never an instance's .env) a 40-hex SHA beside KEEPSAKE_REF
        # that this list doesn't know
        tracked = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                                 capture_output=True, text=True, check=True).stdout.splitlines()
        for rel in tracked:
            path = ROOT / rel
            if not path.is_file() or rel in self.PLACES:
                continue
            try:
                text = path.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            for line in text.splitlines():
                if "KEEPSAKE_REF" in line:
                    self.assertNotRegex(line, r"[0-9a-f]{40}", rel)


if __name__ == "__main__":
    unittest.main()
