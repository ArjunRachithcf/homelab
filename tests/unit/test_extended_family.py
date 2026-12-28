"""The extended family (authentik/gifts.yaml): Gifts and nothing else. No other app binds extended-family, every other
app binds some group (an app without bindings opens to anyone signed in), the home page shows them only the Gifts tile,
the Google source never links to an existing account by address, and the invitation flow enrols with a passkey only."""
import contextlib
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
    return entries_of(path.read_text())


def entries_of(text: str) -> list[str]:
    return ["model: " + e for e in re.split(r"\n  - model: ", text)[1:]]


@contextlib.contextmanager
def installed(modules: dict):
    """Stand-ins for Authentik's modules (an expression or task imports them) while the block runs"""
    saved = {k: sys.modules.get(k) for k in modules}
    sys.modules.update(modules)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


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
        self.assertEqual(invite, ["!KeyOf invite-invitation", "!KeyOf invite-prompt", "!KeyOf invite-prompt-fr",
                                  "!KeyOf invite-prompt-de", "!KeyOf invite-prompt-hi", "!KeyOf invite-prompt-ml",
                                  "!KeyOf address-taken-deny", "!KeyOf invite-write", "!KeyOf invite-passkey",
                                  "!KeyOf invite-login"])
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
        # Signing in with Google: Keepsake's waiting page and the refusal come before the session
        self.assertEqual(stages("source-login-flow"), ["!KeyOf waiting-redirect", "!KeyOf not-extended-deny",
                                                       "!KeyOf invite-login"])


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
        self.assertIn('[{"label": t["choose_who"], "value": "-"}] + [', person)
        self.assertIn('return [{"label": t["choose"], "value": "-"},', by_id["f-decision"])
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


class KeepsakeWords(unittest.TestCase):
    """What Authentik's pages say for Keepsake (authentik/gifts.yaml, authentik/texts/): "Keepsake" as the name, the
    reader's language picked per request by the same lang() everywhere, the invitation's form once per language with
    exactly one shown, refusals in the reader's language without ever changing the decision, where someone stands on
    Keepsake's own /welcome, dates written out in the household's zone, and the invitation in its own language."""

    LANGS = ("en", "fr", "de", "hi", "ml")

    @classmethod
    def setUpClass(cls):
        import render
        cls.render = render
        cls.v = render.values(render.read_env(ROOT / "tests/fixtures/full.env"))
        cls.src = (ROOT / "authentik/gifts.yaml").read_text()
        cls.es = entries(ROOT / "authentik/gifts.yaml")
        cls.by_id = {field(e, "id"): e for e in cls.es if field(e, "id")}
        cls.texts = render.texts(cls.v)

    @staticmethod
    def code(e, key="expression"):
        """The Python of an entry's block scalar (expression, placeholder or initial_value), without what follows"""
        body = e.split(f"\n      {key}: |\n", 1)[1]
        out = []
        for line in body.splitlines():
            if line.strip() and not line.startswith("        "):
                break
            out.append(line)
        return "\n".join(out).rstrip()

    @staticmethod
    def blocks(text, name, last):
        """Every copy of the nested function `name` in the expressions (8 spaces in), as written"""
        return re.findall(rf"(?ms)^        def {name}\(.*?^{re.escape(last)}\n", text)

    def function(self, name, last, text=None):
        import textwrap
        copies = self.blocks(text or self.src, name, last)
        self.assertTrue(copies, name)
        self.assertEqual(len(set(copies)), 1, f"{name}(): the copies differ")
        scope = {}
        exec(textwrap.dedent(copies[0]), scope)   # noqa: S102 (our own blueprint)
        return scope[name], len(copies)

    def test_lang_picks_the_readers_language(self):
        lang, n = self.function("lang", '            return "en"')
        # every expression that shows a text picks it with lang(), and every lang() is called
        self.assertEqual(n, 26)
        for e in self.es:
            if "def lang(http):" in e:
                self.assertGreaterEqual(e.count("lang("), 2, field(e, "id"))
            if "__TEXTS_" in e:
                self.assertIn("def lang(http):", e, field(e, "id"))

        class Http:
            def __init__(self, header="", locale=None):
                self.headers = {"Accept-Language": header} if header else {}
                self.session = {"authentik/flows/get": {"locale": locale}} if locale is not None else {}

        cases = [
            (Http(), "en"),
            (None, "en"),                                                        # no request at all: never an error
            (Http(locale="fr"), "fr"), (Http(locale="hi"), "hi"), (Http(locale="de-CH"), "de"), (Http(locale="ml_IN"), "ml"),
            # ?locale= wins over the browser (the invitation's language, Keepsake's link)
            (Http("fr-FR, fr;q=0.8, en;q=0.5, *;q=0.3", locale="hi"), "hi"),
            # Authentik's header: the language it shows first, then the browser's own list
            (Http("fr-FR, fr;q=0.8, en-US;q=0.6, en;q=0.4, *;q=0.2"), "fr"),
            (Http("de-DE, de;q=0.8, en;q=0.5, *;q=0.3"), "de"),
            # a Hindi or Malayalam browser: Authentik has neither and shows English, the list decides
            (Http("en, hi-IN;q=0.8, hi;q=0.7, en-US;q=0.5, *;q=0.2"), "hi"),
            (Http("en, ml;q=0.8, en-GB;q=0.5, *;q=0.2"), "ml"),
            # an English browser that also reads French stays English
            (Http("en, en-GB;q=0.8, fr;q=0.6, *;q=0.2"), "en"),
            # Authentik's header has no repeats: showing English, it drops the browser's own "en" (["en", "fr"] gives
            # "en, fr"), and it would have shown French or German named first, so those after a leading "en" never win
            (Http("en, fr;q=0.7, *;q=0.3"), "en"), (Http("en, de-CH;q=0.7, *;q=0.3"), "en"),
            (Http("en, fr;q=0.7, hi;q=0.5, *;q=0.3"), "en"), (Http("en, es;q=0.7, de;q=0.5, *;q=0.3"), "en"),
            (Http("en, ta;q=0.7, ml;q=0.5, *;q=0.3"), "ml"),   # an unshipped first language, then Malayalam
            (Http("xx, fr;q=0.7, *;q=0.3", locale="zz"), "fr"),   # no English first: the first of ours
            (Http("en, fr;q=0.7, *;q=0.3", locale="zz"), "en"),   # a ?locale= none of ours changes nothing
            # a language that is none of ours (Spanish, which Authentik has): English
            (Http("es-ES, es;q=0.8, *;q=0.5"), "en"), (Http("es-ES, es;q=0.8, en;q=0.6, *;q=0.4"), "en"),
            (Http("garbage;;;,,"), "en"), (Http(locale="xx"), "en"),
        ]
        for http, want in cases:
            with self.subTest(header=getattr(http, "headers", None), session=getattr(http, "session", None)):
                self.assertEqual(lang(http), want)
        broken = type("Broken", (), {"session": property(lambda s: 1 / 0), "headers": {}})()
        self.assertEqual(lang(broken), "en")

    def test_dates_written_out_in_the_households_zone(self):
        from datetime import datetime, timezone
        rendered = self.render.render(self.src, self.v, "gifts.yaml")
        self.assertEqual(self.v["TIME_ZONE"], "Europe/Zurich")
        when, n = self.function("when", "                                    time=moment.strftime(\"%H:%M\"))",
                                rendered)
        self.assertEqual(n, 2)   # who waits (approving), the invitation's end
        moment = datetime(2026, 12, 29, 17, 5, tzinfo=timezone.utc)   # 18:05 in Zurich (winter)
        got = {code: when(self.texts[code]["when"], moment) for code in self.LANGS}
        self.assertEqual(got, {"en": "29 December 2026 at 18:05", "fr": "29 décembre 2026 à 18:05",
                               "de": "29. Dezember 2026 um 18:05", "hi": "29 दिसंबर 2026, 18:05",
                               "ml": "29 ഡിസംബർ 2026, 18:05"})
        summer = datetime(2027, 7, 1, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(when(self.texts["en"]["when"], summer), "2 July 2027 at 00:30")
        # no machine date on a page: only the event keeps one (a record, in UTC)
        for fid in ("f-person", "f-invite-send", "f-invite-link", "f-outcome"):
            self.assertNotIn('strftime("%Y', self.by_id[fid], fid)
        self.assertIn('expires=inv.expires.strftime("%Y-%m-%d %H:%M UTC")', self.by_id["invite-create-make"])

    def test_names_keep_their_plain_form(self):
        """Keepsake's docs/i18n.md: a name is never inflected (no Malayalam case ending on a placeholder, no German
        genitive -s), and French has no "de" before one (it would need "d'" before a vowel: "de Anne")"""
        def strings(d):
            for x in d.values():
                yield from strings(x) if isinstance(x, dict) else [x] if isinstance(x, str) else []
        rules = {"ml": r"\{\w+\}\)?-", "de": r"\{\w+\}s\b", "fr": r"(?i)\b(de|du) \{\w+\}"}
        for code, rule in rules.items():
            for text in strings(self.texts[code]):
                self.assertNotRegex(text, rule, code)

    def test_every_text_exists_in_every_language(self):
        """Each expression embeds only the sections it reads (__TEXTS_A_B__), and every key it reads is in them"""
        rendered_ok = self.render.render(self.src, self.v, "gifts.yaml")
        self.assertNotIn("__TEXT", rendered_ok)
        for e in self.es:
            m = re.search(r"__TEXTS_([A-Z_]+)__", e)
            if not m:
                self.assertNotRegex(e, r'\bt\["|mine\["|theirs\["', field(e, "id"))
                continue
            keys = set()
            for sec in m.group(1).lower().split("_"):
                keys |= set(self.texts["en"][sec])
            used = set(re.findall(r'(?:\bt|mine|theirs|T\[[^\]]+\])\["(\w+)"\]', e))
            self.assertTrue(used, field(e, "id"))
            self.assertLessEqual(used, keys, field(e, "id"))
        # static texts of the forms drawn per language
        for m in re.finditer(r"__TEXT_([A-Z]{2})_([A-Z]+)_([A-Z_]+)__", self.src):
            lang, sec, key = (x.lower() for x in m.groups())
            self.assertIn(key, self.texts[lang][sec], m.group(0))
        # no English sentence left where a reader's language belongs: refusals go through the texts
        self.assertNotRegex(self.src, r'(ak_message|refuse)\("')
        self.assertEqual(sorted({p.stem for p in (ROOT / "authentik/texts").glob("*.toml")}), sorted(self.LANGS))
        self.assertEqual(self.render.LANGUAGES, self.LANGS)
        self.assertNotRegex(self.src, r'\("en", "fr", "de", "hi"\)')   # a language list missing one

    def test_the_invitations_form_in_each_language(self):
        """Labels cannot vary per request: one prompt stage per language, the same fields, each bound in the invitation
        flow behind a policy passing for its language alone, re-evaluated when reached (never at planning)"""
        fields_of = lambda stage: re.search(r"fields: \[(.*)\]", self.by_id[stage]).group(1)  # noqa: E731
        en = [x.removeprefix("!KeyOf ") for x in fields_of("invite-prompt").split(", ")]
        self.assertEqual(en, ["invite-field-name", "invite-field-username", "invite-field-email"])
        bindings = [e for e in self.es if model(e) == "authentik_flows.flowstagebinding"
                    and field(e, "target") == "!KeyOf invite-flow"]
        for i, code in enumerate(self.LANGS):
            stage = "invite-prompt" if code == "en" else f"invite-prompt-{code}"
            ids = [x.removeprefix("!KeyOf ") for x in fields_of(stage).split(", ")]
            self.assertEqual(ids, en if code == "en" else [f"{x}-{code}" for x in en])
            for mine, base in zip(ids, en):
                a, b = self.by_id[mine], self.by_id[base]
                for k in ("field_key", "type", "required", "order"):
                    self.assertEqual(field(a, k), field(b, k), (mine, k))
                self.assertRegex(field(a, "label"), rf"^__TEXT_{code.upper()}_SIGNUP_[A-Z]+_LABEL__$")
                self.assertNotIn("password", a)
            binding = next(e for e in bindings if field(e, "stage") == f"!KeyOf {stage}")
            self.assertEqual(field(binding, "order"), str(20 + i))
            self.assertIn("evaluate_on_plan: false", binding)
            self.assertIn("re_evaluate_policies: true", binding)
            bid = field(binding, "id")
            pol = [field(e, "policy") for e in self.es if model(e) == "authentik_policies.policybinding"
                   and field(e, "target") == f"!KeyOf {bid}"]
            self.assertEqual(pol, [f"!KeyOf reads-{code}"])
            self.assertTrue(self.code(self.by_id[f"reads-{code}"]).endswith(
                f'return lang(getattr(request, "http_request", None)) == "{code}"'))
        # the English labels are the ones the form always had (the live test reads them)
        self.assertEqual([self.texts["en"]["signup"][k] for k in ("name_label", "username_label", "email_label")],
                         ["Your name", "Username", "Email"])

    def test_refusals_in_the_readers_language_never_change_the_decision(self):
        for pid, var, key, stage in (("address-taken", "taken", "address_taken", "address-taken-deny"),
                                     ("unverified", "unverified", "unverified", "unverified-deny"),
                                     ("is-not-extended", "other", "own_account", "not-extended-deny")):
            e = self.by_id[pid]
            self.assertIn("T = __TEXTS_REFUSE__", e)
            # the message only when refusing, inside try/except, and the decision returned as computed
            block = e[e.index(f"        if {var}:"):]
            self.assertIn('context["flow_plan"].context["deny_message"]', block[:block.index("except Exception:")])
            self.assertIn(f'["{key}"]', block)
            self.assertTrue(self.code(e).endswith(f"        return {var}"), pid)
            # the deny stage keeps an English message of its own, for when no policy gave one
            self.assertRegex(self.by_id[stage], r"deny_message: \S")
        self.assertIn('return lang(getattr(request, "http_request", None)) == "en"', self.by_id["reads-en"])

    def test_where_someone_stands_is_keepsakes_page(self):
        welcome = "https://gifts.__DOMAIN__:__PUBLIC_PORT__/welcome?s="
        # a new Google account: the end of its enrolment, in the reader's language
        notify = self.by_id["pending-notify"]
        head = re.split(r"(?m)^        try:$", notify)[0]
        self.assertIn(f'context["flow_plan"].context["redirect"] = ("{welcome}waiting&l="', head)
        self.assertNotIn("/if/flow/extended-family-waiting/", self.src)
        # signing in with Google while waiting: the redirect stage, its address from is-pending; no session
        es = self.es
        stage = self.by_id["waiting-redirect"]
        self.assertEqual(model(stage), "authentik_stages_redirect.redirectstage")
        self.assertIn(f"target_static: {welcome}waiting\n", stage)
        self.assertIn("mode: static", stage)
        login = [field(e, "stage") for e in es if model(e) == "authentik_flows.flowstagebinding"
                 and field(e, "target") == "!KeyOf source-login-flow"]
        self.assertEqual(login[0], "!KeyOf waiting-redirect")
        pend = self.by_id["is-pending"]
        self.assertIn('redirect_stage_target"] = to', pend)
        self.assertTrue(self.code(pend).endswith("        return waits"))
        # the old deny stage goes, with its bindings; the old waiting page sends to Keepsake too
        absent = [e for e in es if "state: absent" in e and model(e) == "authentik_stages_deny.denystage"]
        self.assertEqual([field(e, "name") for e in absent], ["extended-family-waiting"])
        wf = [(field(e, "stage"), field(e, "id")) for e in es if model(e) == "authentik_flows.flowstagebinding"
              and field(e, "target") == "!KeyOf waiting-flow"]
        self.assertEqual(wf, [("!KeyOf waiting-redirect", "waiting-flow-binding")])
        self.assertTrue(self.code(self.by_id["waiting-welcome"]).endswith("        return True"))
        # the end of an invitation: the account is ready; the session never depends on it
        landing = self.by_id["invite-landing"]
        self.assertIn(f'("{welcome}invited&l="', landing)
        self.assertTrue(self.code(landing).endswith("        return True"))
        self.assertIn("except Exception:", landing)
        pol = [field(e, "policy") for e in es if model(e) == "authentik_policies.policybinding"
               and field(e, "target") == "!KeyOf invite-login-binding"]
        self.assertEqual(pol, ["!KeyOf invite-landing"])
        self.assertEqual(field(self.by_id["invite-login-binding"], "stage"), "!KeyOf invite-login")
        # ... run as Authentik runs it (the expression is a function's body): the plan's redirect in the link's
        # language, else the browser's; never an error, always True
        import textwrap
        body = self.render.render(self.code(landing), self.v, "gifts.yaml")
        scope = {}
        exec("def policy(request, context):\n" + textwrap.indent(textwrap.dedent(body), "    "), scope)  # noqa: S102

        class Http:
            def __init__(self, header="", locale=None):
                self.headers = {"Accept-Language": header} if header else {}
                self.session = {"authentik/flows/get": {"locale": locale}} if locale is not None else {}

        def ends(http):
            plan = type("Plan", (), {})()
            plan.context = {}
            request = type("Request", (), {"http_request": http})()
            self.assertIs(scope["policy"](request, {"flow_plan": plan}), True)
            return plan.context.get("redirect")
        base = f"https://gifts.{self.v['DOMAIN']}:{self.v['PUBLIC_PORT']}/welcome?s=invited&l="
        self.assertEqual(ends(Http(locale="fr")), base + "fr")
        self.assertEqual(ends(Http("en, hi-IN;q=0.8, *;q=0.3")), base + "hi")
        self.assertEqual(ends(Http("en, fr;q=0.7, *;q=0.3")), base + "en")
        self.assertEqual(ends(None), base + "en")
        self.assertIs(scope["policy"](type("Request", (), {})(), {}), True)   # no plan: still True
        # Keepsake's welcome takes s and l, and that page is a guest path (Caddy lets it through signed out)
        caddy = (ROOT / "caddy/components/gifts/sites.caddy").read_text()
        self.assertIn("/welcome", caddy)

    def test_keepsake_is_the_name(self):
        flows = [e for e in self.es if model(e) == "authentik_flows.flow"]
        self.assertEqual(len(flows), 6)
        for e in flows:
            self.assertEqual(field(e, "title"), "Keepsake", field(e, "slug"))
        self.assertEqual(field(self.by_id["gifts-app"], "name"), "Keepsake")
        self.assertEqual(field(self.by_id["gifts-app"], "slug"), "gifts")   # identifiers keep their names
        rendered = self.render.render(self.src, self.v, "gifts.yaml")
        code = "\n".join(x for x in rendered.splitlines() if not x.lstrip().startswith("#"))
        # only identifiers: the blueprint's own name, the provider (the outpost's list), the retired provider
        self.assertEqual(sorted({x.strip() for x in code.splitlines() if "Gifts" in x}),
                         ["name: Provider for Gifts", "name: Provider for Gifts (Keepsake)", "name: homelab - Gifts"])
        self.assertNotRegex(code, r"'s gifts|our family's gifts")
        for t in ("approval_notice.html", "approval_notice.txt"):
            self.assertNotIn("gifts", (ROOT / "authentik/templates-src" / t).read_text().replace("extended-family", ""))
        sys.path.insert(0, str(ROOT / "lib/setup"))
        import engine
        gifts = engine.components()["gifts"]
        self.assertEqual({t["id"]: (t["name"], t.get("kids")) for t in gifts["tiles"]},
                         {"gifts": ("Keepsake", "Keepsake"), "gifts-invite": ("Invite to Keepsake", None)})
        self.assertTrue(gifts["title"].startswith("Keepsake"))

    def test_the_invitation_in_its_own_language(self):
        make = self.by_id["invite-create-make"]
        self.assertIn('language = str(data.get("gifts_invite_language") or "")', make)
        self.assertIn('if language not in ("en", "fr", "de", "hi", "ml"):', make)
        self.assertLess(make.index("if language not in"), make.index("if request.debug:"))
        self.assertIn("days=days, language=language,", make)
        form = re.search(r"fields: \[(.*)\]", self.by_id["invite-create-form"]).group(1)
        self.assertEqual(form, "!KeyOf f-invite-name, !KeyOf f-invite-days, !KeyOf f-invite-language, "
                               "!KeyOf f-invite-note")
        choice = self.by_id["f-invite-language"]
        self.assertIn("type: dropdown", choice)
        self.assertIn('order = [mine] + [c for c in ("en", "fr", "de", "hi", "ml") if c != mine]', choice)
        for fid in ("f-invite-link", "f-invite-send"):
            self.assertIn("/if/flow/extended-family-invite/?itoken=%s&locale=%s", self.by_id[fid])
            self.assertIn('e.context.get("language") in T else "en"', self.by_id[fid])
        send = self.by_id["f-invite-send"]
        for must in ('"https://wa.me/?text=" + quote(text, safe="")', '"sms:?&body=" + quote(text, safe="")',
                     'quote(theirs["subject"], safe="")', 'theirs["text"].format(until=when(theirs, inv.expires), zone="__TIME_ZONE__".replace("_", " ")',
                     'mine["for_whom"].format(', "escape(said)"):
            self.assertIn(must, send)
        # the message names nobody but carries the link, in each language
        for code in self.LANGS:
            text = self.texts[code]["invitation"]["text"]
            self.assertEqual(sorted(re.findall(r"\{(\w+)\}", text)), ["link", "until", "zone"], code)
            # it leaves the household: the zone right after the time, whose clock it is
            self.assertIn("{until} ({zone})", text, code)


class ApprovalMail(unittest.TestCase):
    """Someone let in is told, in the language they asked in: the sign-up keeps it on the account, the approval page
    and setup-ssh.sh approve mail approved_notice.html with authentik/texts [approved] in it, after the decision is
    committed and never undoing it; someone denied is not told. The expressions are run as Authentik runs them (the
    body of a function given the evaluator's names) against stand-ins for Authentik's models."""

    WELCOME = "https://gifts.example.com:9443/welcome?s=approved&l="

    @classmethod
    def setUpClass(cls):
        import render
        cls.render = render
        cls.v = render.values(render.read_env(ROOT / "tests/fixtures/full.env"))
        cls.texts = render.texts(cls.v)
        cls.src = render.render((ROOT / "authentik/gifts.yaml").read_text(), cls.v, "gifts.yaml")
        cls.by_id = {field(e, "id"): e for e in entries_of(cls.src) if field(e, "id")}

    @staticmethod
    def run_expression(code, **names):
        import textwrap
        scope = {}
        exec("def policy(" + ", ".join(names) + "):\n" + textwrap.indent(code, "    "), scope)  # noqa: S102
        return scope["policy"](**names)

    def test_the_sign_up_keeps_their_language(self):
        import types
        code = KeepsakeWords.code(self.by_id["pending-notify"])

        class Who:
            pk, name, username, email = 7, "Anne", "anne@example.net", "anne@example.net"

            def __init__(self):
                self.attributes, self.saved = {}, []

            def has_usable_password(self):
                return False

            def save(self, update_fields=None):
                self.saved.append(update_fields)

        class Users:
            @staticmethod
            def filter(**kw):
                return types.SimpleNamespace(exclude=lambda **k: [])
        fake = {"authentik": types.ModuleType("authentik"), "authentik.core": types.ModuleType("authentik.core"),
                "authentik.core.models": types.SimpleNamespace(User=types.SimpleNamespace(objects=Users))}
        for locale, header, want in (("fr", "", "fr"), (None, "en, ml;q=0.8, *;q=0.3", "ml"), (None, "", "en")):
            u = Who()
            http = types.SimpleNamespace(headers={"Accept-Language": header} if header else {},
                                         session={"authentik/flows/get": {"locale": locale}} if locale else {})
            plan = types.SimpleNamespace(context={})
            with installed(fake):
                ok = self.run_expression(code, request=types.SimpleNamespace(http_request=http, context={"pending_user": u}),
                                         context={"flow_plan": plan}, ak_send_email=lambda *a, **k: True,
                                         ak_logger=types.SimpleNamespace(warning=lambda *a, **k: None))
            self.assertIs(ok, True)
            self.assertEqual(u.attributes, {"keepsake_language": want})
            self.assertIn(["attributes"], u.saved)
            self.assertTrue(plan.context["redirect"].endswith("s=waiting&l=" + want))

    def test_keeping_the_language_never_comes_before_the_password(self):
        """A failed write of the language: the password is still made unusable and the admins are still told"""
        import types
        code = KeepsakeWords.code(self.by_id["pending-notify"])
        done = []

        class Who:
            pk, name, username, email = 7, "Anne", "anne@example.net", "anne@example.net"
            attributes = {}

            def has_usable_password(self):
                return "password" not in done

            def set_unusable_password(self):
                done.append("password")

            def save(self, update_fields=None):
                if update_fields == ["attributes"]:
                    raise RuntimeError("database gone")

        admin = types.SimpleNamespace(email="admin@example.net")

        class Users:
            @staticmethod
            def filter(**kw):
                return types.SimpleNamespace(exclude=lambda **k: [admin])
        fake = {"authentik": types.ModuleType("authentik"), "authentik.core": types.ModuleType("authentik.core"),
                "authentik.core.models": types.SimpleNamespace(User=types.SimpleNamespace(objects=Users))}
        warned = []
        with installed(fake):
            ok = self.run_expression(code, request=types.SimpleNamespace(
                http_request=types.SimpleNamespace(headers={}, session={}), context={"pending_user": Who()}),
                context={"flow_plan": types.SimpleNamespace(context={})},
                ak_send_email=lambda to, subject, **k: done.append(("mail", tuple(to), subject)),
                ak_logger=types.SimpleNamespace(warning=lambda *a, **k: warned.append(a)))
        self.assertIs(ok, True)
        self.assertEqual(done[0], "password")
        self.assertEqual(done[1][:2], ("mail", ("admin@example.net",)))
        self.assertTrue(any("language not kept" in str(x) for x in warned), warned)

    def test_someone_waiting_from_before_gets_their_language_kept(self):
        """is-pending (a Google sign-in while waiting) keeps the language when the sign-up didn't (before this mail
        existed); one kept already stays; someone not waiting is left alone"""
        import types
        code = KeepsakeWords.code(self.by_id["is-pending"])

        def sign_in(attributes, header, waits=True):
            u = types.SimpleNamespace(pk=7, attributes=dict(attributes), saved=[])
            u.save = lambda update_fields=None: u.saved.append(update_fields)
            plan = types.SimpleNamespace(context={})
            http = types.SimpleNamespace(headers={"Accept-Language": header}, session={})
            got = self.run_expression(code, request=types.SimpleNamespace(http_request=http,
                                                                          context={"pending_user": u}),
                                      context={"flow_plan": plan}, ak_is_group_member=lambda user, name: waits)
            self.assertIs(got, waits)
            return u, plan.context.get("redirect_stage_target", "")
        u, to = sign_in({}, "fr-FR, fr;q=0.8")
        self.assertEqual((u.attributes, u.saved), ({"keepsake_language": "fr"}, [["attributes"]]))
        self.assertTrue(to.endswith("s=waiting&l=fr"))
        u, to = sign_in({"keepsake_language": "en", "x": 1}, "fr-FR, fr;q=0.8")
        self.assertEqual((u.attributes, u.saved), ({"keepsake_language": "en", "x": 1}, []))
        self.assertTrue(to.endswith("s=waiting&l=fr"))
        u, to = sign_in({}, "fr-FR", waits=False)
        self.assertEqual((u.attributes, u.saved, to), ({}, [], ""))

    def decide(self, decision, language=None, email="anne@example.net", send=None, active=True):
        """approve-decide for an admin over NetBird with a fresh passkey, answering DECISION for someone waiting who
        asked in LANGUAGE; what it returned, the mails it sent, where the person ended up, what it logged or said,
        and the events it wrote. SEND stands in for Authentik's sending (raises, or returns False: not queued). A mail
        sent inside the transaction (before the commit) fails the test."""
        import contextlib
        import datetime
        import ipaddress
        import types
        import uuid
        code = KeepsakeWords.code(self.by_id["approve-decide"])
        p = types.SimpleNamespace(pk=9, uuid=uuid.uuid4(), username=email or "anne", name="Anne", email=email,
                                  is_active=active, attributes={"keepsake_language": language} if language else {},
                                  save=lambda update_fields=None: None)
        me = types.SimpleNamespace(pk=1, is_authenticated=True)
        groups = {"extended-family-pending": {9}, "extended-family": set()}

        class Members:
            def __init__(self, name):
                self.name = name

            def add(self, u):
                groups[self.name].add(u.pk)

            def remove(self, u):
                groups[self.name].discard(u.pk)

            def filter(self, pk):
                return types.SimpleNamespace(exists=lambda: pk in groups[self.name])

        class Groups:
            @staticmethod
            def get(name):
                return types.SimpleNamespace(users=Members(name))

        class Users:
            @staticmethod
            def filter(**kw):
                return types.SimpleNamespace(first=lambda: me if kw.get("pk") == 1 else None)

            @staticmethod
            def select_for_update():
                return types.SimpleNamespace(filter=lambda uuid: types.SimpleNamespace(
                    first=lambda: p if uuid == p.uuid else None))

        none = types.SimpleNamespace(objects=types.SimpleNamespace(filter=lambda **k: types.SimpleNamespace(
            first=lambda: None, exists=lambda: False)))
        fresh = types.SimpleNamespace(objects=types.SimpleNamespace(filter=lambda **k: types.SimpleNamespace(
            exists=lambda: True)))
        inside = []

        @contextlib.contextmanager
        def atomic():
            inside.append(True)
            try:
                yield
            finally:
                inside.pop()
        django_db = types.ModuleType("django.db")
        django_db.transaction = types.SimpleNamespace(atomic=atomic)
        events = []

        def new_event(action, **kw):
            return types.SimpleNamespace(from_http=lambda http, user=None: events.append(dict(kw, action=action)))
        fake = {"django": types.ModuleType("django"), "django.db": django_db,
                "django.utils": types.ModuleType("django.utils"),
                "django.utils.timezone": types.SimpleNamespace(now=lambda: datetime.datetime.now(datetime.timezone.utc)),
                "authentik": types.ModuleType("authentik"), "authentik.core": types.ModuleType("x"),
                "authentik.core.models": types.SimpleNamespace(Group=types.SimpleNamespace(objects=Groups),
                                                               User=types.SimpleNamespace(objects=Users)),
                "authentik.events": types.ModuleType("x"),
                "authentik.events.models": types.SimpleNamespace(Event=types.SimpleNamespace(new=new_event)),
                "authentik.stages": types.ModuleType("x")}
        for mod, cls, obj in (("authenticator_static", "StaticDevice", none), ("authenticator_totp", "TOTPDevice", none),
                              ("authenticator_validate", "AuthenticatorValidateStage", none),
                              ("authenticator_webauthn", "WebAuthnDevice", fresh)):
            fake[f"authentik.stages.{mod}"] = types.ModuleType("x")
            fake[f"authentik.stages.{mod}.models"] = types.SimpleNamespace(**{cls: obj})
        sent, messages, early = [], [], []

        def ak_send_email(address, subject, template=None, context=None):
            if inside:   # the expression catches what a mail raises: noted, failed below
                early.append(subject)
            if send and send() is False:
                return False
            sent.append({"to": address, "subject": subject, "template": template, "mail": context["mail"]})
            return True
        request = types.SimpleNamespace(context={"prompt_data": {"gifts_decision": decision, "gifts_person": str(p.uuid)}},
                                        http_request=types.SimpleNamespace(user=me, session={}, headers={}),
                                        user=me, debug=False)
        with installed(fake):
            ok = self.run_expression(code, request=request, ak_client_ip=ipaddress.ip_address("100.64.1.2"),
                                     ip_network=ipaddress.ip_network, ak_message=messages.append,
                                     ak_send_email=ak_send_email,
                                     ak_logger=types.SimpleNamespace(warning=lambda *a, **k: messages.append(a)))
        where = sorted(g for g, pks in groups.items() if 9 in pks)
        self.assertEqual(early, [], "a mail before the decision is committed")
        self.events = events
        return ok, sent, where, messages

    def test_approved_they_are_told_in_their_language(self):
        for language in ("en", "fr", "de", "hi", "ml"):
            ok, sent, where, _ = self.decide("approve", language)
            self.assertIs(ok, True, language)
            self.assertEqual(where, ["extended-family"])
            t = self.texts[language]["approved"]
            self.assertEqual(len(sent), 1, language)
            (m,) = sent
            self.assertEqual((m["to"], m["subject"], m["template"]),
                             ("anne@example.net", t["subject"], "example/approved_notice.html"))
            url = self.WELCOME + language
            self.assertEqual(m["mail"]["url"], url)
            self.assertEqual(m["mail"]["lang"], language)
            self.assertEqual(m["mail"]["here"], t["here"].format(url=url))
            self.assertEqual(m["mail"]["here_before"] + url + m["mail"]["here_after"], m["mail"]["here"])
            for key in ("title", "text", "button", "footer"):
                self.assertEqual(m["mail"][key], t[key])
            self.assertEqual([e for e in self.events if e["action"] == "extended_family_mail"],
                             [{"action": "extended_family_mail", "app": "homelab-gifts", "person": "anne@example.net",
                               "sent": True}])
        # asked before this mail existed (no language kept), or in one that isn't ours: English
        for language in (None, "es"):
            _, sent, _, _ = self.decide("approve", language)
            self.assertEqual(sent[0]["mail"]["lang"], "en")
            self.assertEqual(sent[0]["subject"], "Keepsake: you're in")

    def test_denied_they_are_not_told(self):
        ok, sent, where, _ = self.decide("deny", "fr")
        self.assertIs(ok, True)
        self.assertEqual(sent, [])
        self.assertEqual(where, ["extended-family-pending"])
        self.assertEqual([e["action"] for e in self.events], ["extended_family_decision"])
        # denied before, approved now: refused, still waiting, nobody told
        ok, sent, where, messages = self.decide("approve", "fr", active=False)
        self.assertIs(ok, False)
        self.assertEqual((sent, where, self.events), ([], ["extended-family-pending"], []))
        self.assertEqual(messages, [self.texts["en"]["decide"]["gone"]])

    def test_a_failed_mail_never_undoes_the_approval(self):
        """Authentik's ak_send_email returns False when it cannot queue the mail (it catches SMTP, connection and
        validation errors itself); anything else may raise. Neither, nor no address, undoes the approval, and the
        mail event says it did not go (the last page tells the admin)"""
        for send in (lambda: False, lambda: 1 / 0):
            ok, sent, where, messages = self.decide("approve", "fr", send=send)
            self.assertIs(ok, True)
            self.assertEqual(where, ["extended-family"])
            self.assertEqual(sent, [])
            self.assertTrue(any("no mail" in str(x) for x in messages), messages)
            self.assertEqual([e.get("sent") for e in self.events if e["action"] == "extended_family_mail"], [False])
        ok, sent, where, _ = self.decide("approve", "fr", email="")   # no address: approved, nobody to tell
        self.assertEqual((ok, sent, where), (True, [], ["extended-family"]))
        self.assertEqual([e.get("sent") for e in self.events if e["action"] == "extended_family_mail"], [False])

    def test_the_last_page_says_whether_the_mail_went(self):
        """f-outcome: the decision event, then the mail event for the same person: on its way, could not go, or (no
        mail event) nothing said about a mail"""
        import datetime
        import types
        code = KeepsakeWords.code(self.by_id["f-outcome"], key="initial_value")
        at = datetime.datetime.now(datetime.timezone.utc)
        decision = types.SimpleNamespace(created=at, context={"decision": "approve", "person": "anne@example.net",
                                                               "name": "Anne", "email": "anne@example.net"})

        def page(mail, decided=decision, header="en"):
            rows = {"custom_extended_family_decision": decided, "custom_extended_family_mail": mail}

            class Events:
                @staticmethod
                def filter(action, **kw):
                    if action == "custom_extended_family_mail":
                        assert kw["created__gte"] == at
                    return types.SimpleNamespace(order_by=lambda *a: types.SimpleNamespace(
                        first=lambda: rows[action]))
            fake = {"django": types.ModuleType("django"), "django.utils": types.ModuleType("django.utils"),
                    "django.utils.timezone": types.SimpleNamespace(now=lambda: at),
                    "authentik": types.ModuleType("authentik"), "authentik.events": types.ModuleType("x"),
                    "authentik.events.models": types.SimpleNamespace(Event=types.SimpleNamespace(objects=Events))}
            http = types.SimpleNamespace(headers={"Accept-Language": header}, session={})
            with installed(fake):
                return self.run_expression(code, request=types.SimpleNamespace(http_request=http),
                                           user=types.SimpleNamespace(pk=1))
        who = "Anne (anne@example.net)"

        def mail(sent, person="anne@example.net"):
            return types.SimpleNamespace(context={"person": person, "sent": sent})
        for lang, header in (("en", "en"), ("fr", "fr-FR, fr;q=0.8")):
            t = self.texts[lang]["outcome"]
            self.assertEqual(page(mail(True), header=header), t["approved_mailed"].format(who=who))
            self.assertEqual(page(mail(False), header=header), t["approved_unmailed"].format(who=who))
        t = self.texts["en"]["outcome"]
        self.assertIn("on its way", page(mail(True)))
        self.assertIn("tell them yourself", page(mail(False)))
        self.assertEqual(page(None), t["approved"].format(who=who))
        self.assertNotIn("mail", t["approved"])
        self.assertEqual(page(mail(True, person="someone@example.net")), t["approved"].format(who=who))
        denied = types.SimpleNamespace(created=at, context=dict(decision.context, decision="deny"))
        self.assertEqual(page(None, decided=denied), t["denied"].format(who=who))

    def test_setup_ssh_approve_tells_them_the_same_way(self):
        """lib/authentik_tasks.approve builds the mail with the same function as the flow, from what lib/authentik.py
        hands it (every language's [approved], the welcome, the brand's template), and sends it with Authentik's own
        mail task; a failure is said and the approval stands"""
        import textwrap
        import types
        tasks_src = (ROOT / "lib/authentik_tasks.py").read_text()
        flow_fn = re.search(r"(?ms)^        def approved_mail\(.*?^                        here_after=after\)\n",
                            self.src).group(0)
        task_fn = re.search(r"(?ms)^def approved_mail\(.*?^                here_after=after\)\n", tasks_src).group(0)
        self.assertEqual(textwrap.dedent(flow_fn), task_fn)
        sys.path.insert(0, str(ROOT / "lib"))
        import authentik_tasks
        mail = {"texts": {lang: t["approved"] for lang, t in self.texts.items()}, "url": self.WELCOME,
                "template": "example/approved_notice.html"}
        lines, sent = [], []
        groups = {"extended-family-pending": {9}, "extended-family": set()}

        class Members:
            def __init__(self, name):
                self.name = name

            def add(self, u):
                groups[self.name].add(u.pk)

            def remove(self, u):
                groups[self.name].discard(u.pk)

            def filter(self, pk):
                return types.SimpleNamespace(exists=lambda: pk in groups[self.name])

        class Message:
            def __init__(self, **kw):
                self.kw = kw

        def send_mails(stage, *messages):
            if fail:
                raise ConnectionError("down")
            sent.extend(m.kw for m in messages)

        who = types.SimpleNamespace(pk=9, username="anne@example.net", name="Anne", email="anne@example.net",
                                    attributes={"keepsake_language": "hi"}, is_active=True)
        fake = {"authentik": types.ModuleType("authentik"), "authentik.core": types.ModuleType("x"),
                "authentik.core.models": types.SimpleNamespace(Group=types.SimpleNamespace(objects=types.SimpleNamespace(
                    get=lambda name: types.SimpleNamespace(users=Members(name)))),
                    User=types.SimpleNamespace(objects=types.SimpleNamespace(filter=lambda **k: types.SimpleNamespace(
                        first=lambda: who, order_by=lambda *a: types.SimpleNamespace(first=lambda: who))))),
                "authentik.stages": types.ModuleType("x"), "authentik.stages.email": types.ModuleType("x"),
                "authentik.stages.email.tasks": types.SimpleNamespace(send_mails=send_mails),
                "authentik.stages.email.utils": types.SimpleNamespace(TemplateEmailMessage=Message)}
        saved_out = authentik_tasks.out
        authentik_tasks.out = lambda *parts: lines.append(" ".join(str(x) for x in parts))
        try:
            with installed(fake):
                fail = False
                authentik_tasks.approve("anne@example.net", mail=mail)
                self.assertEqual(groups, {"extended-family-pending": set(), "extended-family": {9}})
                (m,) = sent
                t = self.texts["hi"]["approved"]
                self.assertEqual((m["subject"], m["to"], m["template_name"]),
                                 (t["subject"], [("Anne", "anne@example.net")], "example/approved_notice.html"))
                self.assertEqual(m["template_context"]["mail"]["url"], self.WELCOME + "hi")
                self.assertIn("a mail is on its way to them (hi)", lines[-1])
                groups.update({"extended-family-pending": {9}, "extended-family": set()})
                fail = True
                authentik_tasks.approve("anne@example.net", mail=mail)
                self.assertEqual(groups["extended-family"], {9})
                self.assertIn("the mail failed (ConnectionError)", lines[-1])
                groups.update({"extended-family-pending": {9}, "extended-family": set()})
                authentik_tasks.approve("anne@example.net")   # no mail settings: approved, nobody told
                self.assertEqual(groups["extended-family"], {9})
                self.assertIn("nobody told", lines[-1])
                # denied (turned off), still listed by setup-ssh.sh pending: refused as the flow refuses them
                groups.update({"extended-family-pending": {9}, "extended-family": set()})
                who.is_active, fail, sent[:] = False, False, []
                authentik_tasks.approve("anne@example.net", mail=mail)
                self.assertEqual(groups, {"extended-family-pending": {9}, "extended-family": set()})
                self.assertEqual(sent, [])
                self.assertIn("was denied (turned off)", lines[-1])
                self.assertTrue(lines[-1].startswith("✗"))
        finally:
            authentik_tasks.out = saved_out

    def test_the_templates_use_every_word(self):
        """approved_notice.{html,txt}: the brand's layout in the mail's language, nothing but the words given"""
        html = (ROOT / "authentik/templates-src/approved_notice.html").read_text()
        txt = (ROOT / "authentik/templates-src/approved_notice.txt").read_text()
        self.assertTrue(html.startswith('{% extends "__BRAND_SLUG__/base.html" %}'))
        self.assertIn("{% block lang %}{{ mail.lang }}{% endblock %}", html)
        self.assertIn('<html lang="{% block lang %}en{% endblock %}">',
                      (ROOT / "authentik/templates-src/base.html").read_text())
        used = set(re.findall(r"\{\{ mail\.(\w+) \}\}", html))
        self.assertEqual(used, {"lang", "subject", "title", "text", "button", "url", "here_before", "here_after",
                                "footer"})
        self.assertEqual(set(re.findall(r"\{\{ mail\.(\w+) \}\}", txt)), {"title", "text", "here", "footer"})
        self.assertIn("{% autoescape off %}", txt)   # plain text: nothing to escape
        self.assertNotIn("|safe", html)
        self.assertNotIn("autoescape off", html)
        # no English left in the HTML outside the words: every visible text comes from mail
        visible = re.sub(r"(?s)\{% comment %\}.*?\{% endcomment %\}|\{[{%].*?[}%]\}|<[^>]+>", "", html)
        self.assertEqual(visible.strip(), "")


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
