"""tests/authentik/gifts_check.py: the extended family (authentik/gifts.yaml, gifts-google.yaml) against the test's real
Authentik (tests/authentik/run.sh: project homelab-aktest, components core, mesh, ssh-sso, gifts, a made-up Google
client); and Philobiblos (authentik/philobiblos.yaml): who gets in, the name its outpost sends. Each case one line, ✓ or
✗; exits 1 when any failed.

  python3 gifts_check.py WORK
"""
import json
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

WORK = Path(sys.argv[1])
REPO = WORK / "repo"
passed = failed = 0


def check(what, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  ✓ {what}")
    else:
        failed += 1
        print(f"  ✗ {what}{': ' + str(detail)[:600] if detail else ''}")


def compose(*args, **kw):
    return subprocess.run(["docker", "compose", *args], cwd=REPO, text=True, capture_output=True, **kw)


def ak(code):
    """The JSON of the last OUT: line of Python run in Authentik's worker (None when there is none)"""
    r = compose("exec", "-T", "authentik-worker", "ak", "shell", "-c", code, timeout=300)
    lines = [x[4:].strip() for x in (r.stdout + r.stderr).splitlines() if x.startswith("OUT:")]
    if not lines:
        print((r.stdout + r.stderr)[-1500:], file=sys.stderr)
        return None
    return json.loads(lines[-1])


def flow(code):
    """Python run in the test's proxy (Caddy's place), with client.py's Session: its JSON line"""
    r = compose("exec", "-T", "proxy", "python3", "-c", "import sys; sys.path.insert(0, '/')\n" + code, timeout=300)
    lines = [x for x in r.stdout.splitlines() if x.startswith("{")]
    return json.loads(lines[-1]) if lines else {"error": r.stderr[-600:]}


# Who may open Gifts (and Home), by the policy engine of the real applications. PEOPLE: {name: groups}, or None to
# take the user as they are
ACCESS = """
import json
from authentik.core.models import Application, Group, User
from authentik.policies.engine import PolicyEngine
def user(name, groups):
    u, _ = User.objects.get_or_create(username=name, defaults={"name": name, "email": name + "@example.net"})
    if groups is not None:
        u.ak_groups.set([Group.objects.get(name=g) for g in groups])
    return u
def may(slug, u):
    e = PolicyEngine(Application.objects.get(slug=slug), u)
    e.use_cache = False
    e.build()
    return e.result.passing
people = json.loads(%r)
out = {n: {s: may(s, user("gc-" + n, g)) for s in ("gifts", "home")} for n, g in people.items()}
others = [a.slug for a in Application.objects.exclude(slug__in=["gifts", "home"])
          if may(a.slug, User.objects.get(username="gc-approved"))] if "approved" in people else None
print("OUT:" + json.dumps({"access": out, "others_for_approved": others, "apps": Application.objects.count()}))
"""
PEOPLE = {"pending": ["extended-family-pending"], "approved": ["extended-family"], "family": ["family"],
          "kid": ["family", "kids"], "nobody": [], "both": ["extended-family", "extended-family-pending"],
          "famext": ["family", "extended-family"], "admin": ["authentik Admins"], "op": ["operators"],
          "adminext": ["authentik Admins", "extended-family"]}


def access(people):
    return ak(ACCESS % json.dumps(people))


def every_component():
    """Every component chosen, their blueprints applied (setup-ssh.sh hardening): "no other app" covers them all"""
    sys.path.insert(0, str(REPO / "lib/setup"))
    names = sorted(p.stem for p in (REPO / "setup/components").glob("*.toml"))
    env = (REPO / ".env").read_text()
    env = re.sub(r"(?m)^COMPONENTS=.*$", "COMPONENTS=" + ",".join(names), env)
    (REPO / ".env").write_text(env)
    r = subprocess.run(["python3", "lib/authentik.py", "hardening"], cwd=REPO, text=True, capture_output=True,
                       timeout=3600)
    applied = r.stdout.count("✓ applied authentik/")
    check(f"every component's blueprints applied ({applied})", r.returncode == 0 and applied >= 30,
          (r.stdout + r.stderr)[-800:])


def main():
    every_component()
    r = access(PEOPLE)
    a = (r or {}).get("access", {})
    check("waiting for approval (extended-family-pending): no Gifts", a.get("pending", {}).get("gifts") is False, r)
    check("waiting for approval: no Home either", a.get("pending", {}).get("home") is False, r)
    check("approved (extended-family): Gifts and Home", a.get("approved") == {"gifts": True, "home": True}, r)
    check(f"approved: no other app (all {(r or {}).get('apps', '?')} applications of every component)",
          (r or {}).get("others_for_approved") == [], r)
    check("family and kids: Gifts", a.get("family", {}).get("gifts") and a.get("kid", {}).get("gifts"), r)
    check("in no group: neither Gifts nor Home", a.get("nobody") == {"gifts": False, "home": False}, r)
    check("in extended-family and still waiting: no Gifts (waiting wins)", a.get("both", {}).get("gifts") is False, r)
    check("Home: authentik Admins and operators by their own groups", a.get("admin", {}).get("home")
          and a.get("op", {}).get("home"), r)

    # Google: a new address enrols (into the waiting group), an address someone here has is refused, never linked
    r = ak("""
import json
from authentik.core.models import User
from authentik.core.sources.matcher import Action, SourceMatcher
from authentik.sources.oauth.models import GroupOAuthSourceConnection, OAuthSource, UserOAuthSourceConnection
src = OAuthSource.objects.get(slug="google")
User.objects.get_or_create(username="gc-taken", defaults={"name": "Taken", "email": "taken@example.net"})
m = SourceMatcher(src, UserOAuthSourceConnection, GroupOAuthSourceConnection)
act = lambda ident, email: m.get_user_action(ident, {"username": email, "email": email, "name": "X"})[0].value
print("OUT:" + json.dumps({"mode": src.user_matching_mode, "new": act("g-new", "new@example.net"),
    "taken": act("g-taken", "taken@example.net"), "taken_case": act("g-taken2", "TAKEN@example.net"),
    "enrol": src.enrollment_flow.slug, "auth": src.authentication_flow.slug,
    "on_page": src.pk in [s.pk for s in __import__("authentik.stages.identification.models", fromlist=["x"])
        .IdentificationStage.objects.get(name="default-authentication-identification").sources.all()]}))
""")
    check("Google: user_matching_mode email_deny", (r or {}).get("mode") == "email_deny", r)
    check("Google: a new address enrols", (r or {}).get("new") == "enroll", r)
    check("Google: an address someone here has is refused, not linked", (r or {}).get("taken") == "deny", r)
    # The source compares exactly: the capitals pass its matcher (a new account, never a link) and are refused by the
    # enrolment flow's own check before any account is made
    check("Google: the same address in capitals is never linked", (r or {}).get("taken_case") in ("enroll", "deny"), r)
    check("Google: its flows (waits for approval; only extended-family gets a session)",
          (r or {}).get("enrol") == "extended-family-source-enrollment"
          and (r or {}).get("auth") == "extended-family-source-login", r)
    check("Google: offered on the sign-in page", (r or {}).get("on_page") is True, r)

    r = ak("""
import json
from authentik.core.models import User
from authentik.policies.expression.models import ExpressionPolicy
from authentik.policies.types import PolicyRequest
def taken(email):
    req = PolicyRequest(User.objects.get(username="gc-nobody"))
    req.context["prompt_data"] = {"email": email, "username": email}
    return ExpressionPolicy.objects.get(name="google-address-already-here").passes(req).passing
print("OUT:" + json.dumps([taken("TAKEN@example.net"), taken("taken@example.net"), taken("fresh@example.net")]))
""")
    check("Google enrolment: an address here in any case is refused before an account is made", r == [True, True, False], r)

    # The Google sign-in flow's two refusals and its session's own rule, by their real policies
    r = ak("""
import json
from authentik.core.models import User
from authentik.policies.expression.models import ExpressionPolicy
from authentik.policies.types import PolicyRequest
def passes(policy, username):
    req = PolicyRequest(User.objects.get(username=username))
    req.context["pending_user"] = req.user
    return ExpressionPolicy.objects.get(name=policy).passes(req).passing
print("OUT:" + json.dumps({u: [passes("pending-user-waits-for-approval", u), passes("pending-user-is-not-only-extended-family", u),
                               passes("google-sign-in-only-extended-family", u)]
                           for u in ("gc-pending", "gc-approved", "gc-family", "gc-both", "gc-famext", "gc-admin",
                                     "gc-adminext")}))
""")
    no = [False, True, False]
    check("Google sign-in: waiting → the waiting page", (r or {}).get("gc-pending") == [True, True, False], r)
    check("Google sign-in: approved → a session", (r or {}).get("gc-approved") == [False, False, True], r)
    check("Google sign-in: family who linked Google → refused", (r or {}).get("gc-family") == no, r)
    check("Google sign-in: in both groups still waits", (r or {}).get("gc-both") == [True, True, False], r)
    check("Google sign-in: family who kept extended-family → refused", (r or {}).get("gc-famext") == no, r)
    check("Google sign-in: an admin → refused", (r or {}).get("gc-admin") == no, r)
    check("Google sign-in: an admin also in extended-family → refused", (r or {}).get("gc-adminext") == no, r)

    # The end of an invitation, by its real policy: Keepsake's welcome in the link's language (?locale=, kept in the
    # session as the flow's query) or the browser's; always True, so the session never depends on it
    r = ak("""
import json
from django.test import RequestFactory
from authentik.core.models import User
from authentik.flows.planner import FlowPlan
from authentik.policies.expression.models import ExpressionPolicy
from authentik.policies.types import PolicyRequest
def lands(locale, header):
    http = RequestFactory().get("/", **({"HTTP_ACCEPT_LANGUAGE": header} if header else {}))
    http.session = {"authentik/flows/get": {"locale": locale}} if locale else {}
    req = PolicyRequest(User.objects.get(username="gc-nobody"))
    req.http_request = http
    req.context["flow_plan"] = FlowPlan(flow_pk="x")
    ok = ExpressionPolicy.objects.get(name="extended-family-invite-landing").passes(req).passing
    return [ok, req.context["flow_plan"].context.get("redirect")]
print("OUT:" + json.dumps([lands("fr", None), lands(None, "en, hi-IN;q=0.8, hi;q=0.6, *;q=0.3"),
                           lands(None, "en, fr;q=0.7, *;q=0.3")]))
""")
    landing = "https://gifts.example.com:9443/welcome?s=invited&l="
    check("invitation's end: Keepsake's welcome in the link's language (?locale=fr)",
          (r or [None])[0] == [True, landing + "fr"], r)
    check("... else the browser's (Hindi)", (r or [None, None])[1] == [True, landing + "hi"], r)
    check("... and an English browser that also reads French stays English",
          (r or [None, None, None])[2] == [True, landing + "en"], r)

    # Invitations: setup-ssh.sh invite, then the flow as a browser does it, up to the passkey
    cli = subprocess.run(["python3", "lib/authentik.py", "invite", "Aunt Mary", "3"], cwd=REPO, text=True,
                         capture_output=True, timeout=300)
    link = next((x for x in cli.stdout.splitlines() if "/if/flow/extended-family-invite/?itoken=" in x), "")
    check("setup-ssh.sh invite prints the link", cli.returncode == 0 and link, cli.stdout + cli.stderr)
    token = link.rsplit("itoken=", 1)[-1].strip()
    run = """
import json, urllib.parse
from client import Session, comp, summary
s = Session()
q = urllib.parse.quote("itoken=%s", safe="")
s.req("GET", "/if/flow/extended-family-invite/?itoken=%s", raw=True)
path = "/api/v3/flows/executor/extended-family-invite/?query=" + q
first = summary(s.req("GET", path)[1])
after = None
if first.get("component") == "ak-stage-prompt":
    after = summary(s.post(path, {"component": "ak-stage-prompt", "name": "Aunt Mary", "username": "gc-mary",
                                  "email": "mary@example.net"})[1])
print(json.dumps({"first": first, "after": after}))
"""
    r = flow(run % (token, token))
    fields = [f["field_key"] for f in (r.get("first") or {}).get("fields", [])]
    check("invitation: name, username and address asked, no password", fields == ["name", "username", "email"], r)
    check("invitation: then a passkey (the WebAuthn setup), nothing else",
          (r.get("after") or {}).get("component") == "ak-stage-authenticator-webauthn", r)
    r2 = ak("""
import json
from authentik.core.models import User
from authentik.stages.invitation.models import Invitation
u = User.objects.filter(username="gc-mary").first()
print("OUT:" + json.dumps({"groups": sorted(g.name for g in u.ak_groups.all()) if u else None,
                           "password": bool(u and u.has_usable_password()),
                           "left": Invitation.objects.filter(flow__slug="extended-family-invite").count()}))
""")
    check("invitation: the account is in extended-family alone, without a password",
          (r2 or {}).get("groups") == ["extended-family"] and (r2 or {}).get("password") is False, r2)
    check("invitation: single use (gone once used)", (r2 or {}).get("left") == 0, r2)
    r3 = access({"mary": None})
    check("invited: Gifts opens", ((r3 or {}).get("access", {}).get("mary") or {}).get("gifts") is True, r3)
    r = flow(run % (token, token))
    check("invitation: the same link again is refused", (r.get("first") or {}).get("component") != "ak-stage-prompt", r)
    r = flow("""
import json
from client import Session, summary
s = Session()
s.req("GET", "/if/flow/extended-family-invite/", raw=True)
print(json.dumps(summary(s.req("GET", "/api/v3/flows/executor/extended-family-invite/?query=")[1])))
""")
    check("invitation flow without an invitation: refused", r.get("component") != "ak-stage-prompt", r)

    # An invitation with an address (or username) someone here has, in another case: refused before the account
    cli = subprocess.run(["python3", "lib/authentik.py", "invite", "Someone Else", "1"], cwd=REPO, text=True,
                         capture_output=True, timeout=300)
    link = next((x for x in cli.stdout.splitlines() if "itoken=" in x), "")
    token2 = link.rsplit("itoken=", 1)[-1].strip()
    taken = run.replace('"name": "Aunt Mary", "username": "gc-mary",\n                                  "email": "mary@example.net"',
                        '"name": "Dup", "username": "gc-dup", "email": "TAKEN@example.net"')
    assert taken != run
    r = flow(taken % (token2, token2))
    check("invitation with an address someone here has (other case): refused",
          (r.get("after") or {}).get("component") == "ak-stage-access-denied"
          and "already has an account" in ((r.get("after") or {}).get("error_message") or ""), r)
    r2 = ak('import json\nfrom authentik.core.models import User\nprint("OUT:" + json.dumps(User.objects.filter(username="gc-dup").exists()))')
    check("... and no account made", r2 is False, r2)

    # The invitation's form and its refusal in the reader's language: ?locale= on the link (the invitation page's
    # language), else the browser's as Authentik's page sends it. A fresh invitation each time: opening one spends it.
    def fresh_token():
        cli = subprocess.run(["python3", "lib/authentik.py", "invite", "Someone", "1"], cwd=REPO, text=True,
                             capture_output=True, timeout=300)
        return next((x for x in cli.stdout.splitlines() if "itoken=" in x), "").rsplit("itoken=", 1)[-1].strip()

    lang_run = """
import json, urllib.parse
from client import Session, comp, summary
s = Session(headers=json.loads(%r))
q = urllib.parse.quote(%r, safe="")
s.req("GET", "/if/flow/extended-family-invite/?" + %r, raw=True)
path = "/api/v3/flows/executor/extended-family-invite/?query=" + q
first = summary(s.req("GET", path)[1])
after = None
if first.get("component") == "ak-stage-prompt" and %r:
    after = summary(s.post(path, {"component": "ak-stage-prompt", "name": "Dup", "username": "gc-dup2",
                                  "email": "TAKEN@example.net"})[1])
print(json.dumps({"first": first, "after": after}))
"""
    labels = lambda r: [f.get("label") for f in (r.get("first") or {}).get("fields", [])]  # noqa: E731
    query = f"itoken={fresh_token()}&locale=fr"
    r = flow(lang_run % ("{}", query, query, True))
    check("invitation with ?locale=fr: its form in French", labels(r) == ["Votre nom", "Nom d’utilisateur",
                                                                         "Adresse e-mail"], r)
    check("... and an address someone here has refused in French", (r.get("after") or {}).get("component")
          == "ak-stage-access-denied" and "Cette adresse a déjà un compte ici" in
          ((r.get("after") or {}).get("error_message") or ""), r)
    query = f"itoken={fresh_token()}"
    r = flow(lang_run % (json.dumps({"Accept-Language": "en, hi-IN;q=0.8, hi;q=0.6, *;q=0.3"}), query, query, False))
    check("invitation opened by a Hindi browser: its form in Hindi", labels(r) == ["आपका नाम", "यूज़रनेम", "ईमेल"], r)
    query = f"itoken={fresh_token()}"
    r = flow(lang_run % ("{}", query, query, False))
    check("... and with nothing said, in English", labels(r) == ["Your name", "Username", "Email"], r)

    # approve / pending
    cli = subprocess.run(["python3", "lib/authentik.py", "pending"], cwd=REPO, text=True, capture_output=True, timeout=300)
    check("setup-ssh.sh pending lists who waits", "gc-pending" in cli.stdout and "gc-approved" not in cli.stdout,
          cli.stdout + cli.stderr)
    cli = subprocess.run(["python3", "lib/authentik.py", "approve", "gc-pending"], cwd=REPO, text=True,
                         capture_output=True, timeout=300)
    r = access({"pending": None})
    check("setup-ssh.sh approve: Gifts opens for them", cli.returncode == 0
          and ((r or {}).get("access", {}).get("pending") or {}).get("gifts") is True, cli.stdout + str(r))

    google_end_to_end()
    approve_flow()
    invite_create_flow()
    sign_out()
    philobiblos()
    print(f"{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


# Signing in with Google as a browser does: Authentik's own redirect, the stub Google (tests/authentik/stubs.py) sends
# the browser back with a code, Authentik fetches the token and the person from it, then its flow runs to the end
GOOGLE = """
import json, sys, urllib.parse, urllib.request
sys.path.insert(0, "/")
from client import Session, comp, summary
person = json.loads(%r)
header = person.pop("accept_language", None)
urllib.request.urlopen("http://stubs:8000/set?" + urllib.parse.urlencode(person), timeout=10)
s = Session(headers={"Accept-Language": header} if header else None)
r = s.op.open(urllib.request.Request("http://authentik-server:9000/source/oauth/login/google/",
                                     headers={"Accept": "text/html"}), timeout=120)
r.read()
u = urllib.parse.urlparse(r.geturl())
steps, end = [], None
if u.path.startswith("/if/flow/"):
    slug = u.path.split("/")[3]
    path = "/api/v3/flows/executor/%%s/?query=%%s" %% (slug, urllib.parse.quote(u.query, safe=""))
    ch = s.req("GET", path)[1]
    for _ in range(8):
        steps.append(summary(ch))
        c = comp(ch)
        if c in ("xak-flow-redirect", "ak-stage-access-denied") or c is None:
            break
        ch = s.post(path, {"component": c})[1]
    end = steps[-1] if steps else None
me = s.req("GET", "/api/v3/core/users/me/")
print(json.dumps({"landed": u.path, "steps": steps, "end": end, "signed_in": me[0] == 200,
                  "as": (me[1] or {}).get("user", {}).get("username") if me[0] == 200 else None}))
"""


def google(**person):
    return flow(GOOGLE % json.dumps({"verified": "1", **person}))


def stubbed(kind):
    r = compose("exec", "-T", "stubs", "sh", "-c", f"cat /tmp/stubs/{kind}.jsonl 2>/dev/null || true", timeout=60)
    return [json.loads(x) for x in r.stdout.splitlines() if x.strip()]


def mails_to(address, since, wait=60):
    """The mails to ADDRESS after the first SINCE the stub got, waiting up to WAIT seconds for one (the worker sends)"""
    import time
    got = []
    for _ in range(max(1, wait // 2)):
        got = [m for m in stubbed("mail")[since:] if address in {x.strip("<>") for x in m["to"]}]
        if got:
            break
        time.sleep(2)
    return got


APPROVED = "https://gifts.example.com:9443/welcome?s=approved&l="


STUB_SOURCE = """
from authentik.sources.oauth.models import OAuthSource
src = OAuthSource.objects.get(slug="google")
# Google's own type ignores URL overrides (it would send the browser to accounts.google.com): the generic OpenID
# Connect type with the stub's URLs stands in for it. The source's mapping, matching mode and flows are the blueprint's.
src.provider_type = "openidconnect"
src.authorization_url = "http://stubs:8000/authorize"
src.access_token_url = "http://stubs:8000/token"
src.profile_url = "http://stubs:8000/userinfo"
src.oidc_well_known_url = ""
src.oidc_jwks_url = ""
src.save()
"""


def reapply():
    """setup-ssh.sh component gifts (what hardening does for it), then the source pointed at the stub again"""
    cli = subprocess.run(["python3", "lib/authentik.py", "component", "gifts"], cwd=REPO, text=True,
                         capture_output=True, timeout=600)
    ak(STUB_SOURCE + 'import json\nprint("OUT:" + json.dumps(True))')
    return cli


def refused(r):
    """No session, and the flow was reached (not Authentik's OAuth error page: the stub answered)"""
    return not r.get("signed_in") and r.get("landed") != "/signin/oauth/error"


def google_end_to_end():
    """The pending path end to end (the source's type swapped for the stub, below): sign-up (the account, the mail, the ntfy message, the waiting page), waiting,
    approval, a session; and the refusals: someone also in family, an unverified address, a taken one"""
    import time
    admins = ak(STUB_SOURCE + """
import json
from authentik.core.models import User
for u in User.objects.filter(is_active=True, groups__name="authentik Admins"):
    u.email = u.email or "admin@example.org"
    u.save()
print("OUT:" + json.dumps(sorted({u.email for u in User.objects.filter(is_active=True, groups__name="authentik Admins")})))
""")
    mails0, ntfy0 = len(stubbed("mail")), len(stubbed("ntfy"))
    me = {"id": "g-erna", "email": "erna@example.net", "name": "Erna Example"}
    r = google(**me)
    end = r.get("end") or {}
    check("Google, new: ends on Keepsake's waiting page (English: the browser says nothing), no session",
          end.get("component") == "xak-flow-redirect" and end.get("to") == "https://gifts.example.com:9443/welcome?s=waiting&l=en"
          and not r.get("signed_in"), r)
    u = ak("""
import json
from authentik.core.models import User
from authentik.sources.oauth.models import UserOAuthSourceConnection
u = User.objects.filter(username="erna@example.net").first()
print("OUT:" + json.dumps({"groups": sorted(g.name for g in u.ak_groups.all()) if u else None,
    "password": bool(u and u.has_usable_password()), "email": u.email if u else None,
    "linked": UserOAuthSourceConnection.objects.filter(source__slug="google", identifier="g-erna", user=u).exists(),
    "language": u.attributes.get("keepsake_language") if u else None}))
""")
    check("Google, new: the account only in extended-family-pending, no password, linked to that Google id",
          (u or {}).get("groups") == ["extended-family-pending"] and (u or {}).get("password") is False
          and (u or {}).get("linked") is True, u)
    check("... the language they asked in kept on it (English: the browser says nothing)",
          (u or {}).get("language") == "en", u)
    mail = []
    for _ in range(30):
        mail = [m for m in stubbed("mail")[mails0:] if "Keepsake: waiting for approval" in m.get("subject", "")]
        if mail:
            break
        time.sleep(2)
    to = {x.strip("<>") for m in mail for x in m["to"]}
    check("Google, new: every admin gets a mail", bool(mail) and bool(admins) and set(admins) <= to,
          stubbed("mail")[mails0:])
    note = [n for n in stubbed("ntfy")[ntfy0:] if n["path"] == "/signups"]
    check("Google, new: an ntfy message on topic signups, with a bearer token",
          bool(note) and note[0]["auth"] == "Bearer" and note[0]["token_len"] > 10
          and "approve erna@example.net" in note[0]["body"], stubbed("ntfy")[ntfy0:])
    approve_link = "https://auth.example.com:9443/if/flow/extended-family-approve/"
    check("... its tap and its button open the approval page, the link names no one",
          bool(note) and note[0].get("click") == approve_link
          and note[0].get("actions") == f"view, Approve or deny, {approve_link}", note[:1])
    r = flow("""
import json
from client import Session, summary
s = Session()
s.req("GET", "/if/flow/extended-family-waiting/", raw=True)
print(json.dumps(summary(s.req("GET", "/api/v3/flows/executor/extended-family-waiting/?query=")[1])))
""")
    check("the old waiting page sends to Keepsake's", r.get("component") == "xak-flow-redirect"
          and r.get("to") == "https://gifts.example.com:9443/welcome?s=waiting&l=en", r)
    # as if they had signed up before the sign-up kept a language: kept when they sign in again while waiting
    ak("""
import json
from authentik.core.models import User
u = User.objects.get(username="erna@example.net")
u.attributes.pop("keepsake_language", None)
u.save()
print("OUT:" + json.dumps(True))
""")
    r = google(**me)
    check("Google, still waiting: Keepsake's waiting page again, no session",
          (r.get("end") or {}).get("component") == "xak-flow-redirect"
          and (r.get("end") or {}).get("to") == "https://gifts.example.com:9443/welcome?s=waiting&l=en" and not r.get("signed_in"), r)
    kept = ak("""
import json
from authentik.core.models import User
print("OUT:" + json.dumps(User.objects.get(username="erna@example.net").attributes.get("keepsake_language")))
""")
    check("... and the language kept again, when none was", kept == "en", kept)
    # Authentik's own Accept-Language: the language it shows first, then the browser's list (a Hindi browser: English
    # first, Authentik has no Hindi)
    r = google(**me, accept_language="fr-FR, fr;q=0.8, en;q=0.5, *;q=0.3")
    check("... in French for a French browser", (r.get("end") or {}).get("to") == "https://gifts.example.com:9443/welcome?s=waiting&l=fr"
          and not r.get("signed_in"), r)
    r = google(**me, accept_language="en, hi-IN;q=0.8, hi;q=0.6, *;q=0.3")
    check("... in Hindi for a Hindi browser", (r.get("end") or {}).get("to") == "https://gifts.example.com:9443/welcome?s=waiting&l=hi"
          and not r.get("signed_in"), r)
    mails1 = len(stubbed("mail"))
    cli = subprocess.run(["python3", "lib/authentik.py", "approve", "erna@example.net"], cwd=REPO, text=True,
                         capture_output=True, timeout=300)
    r = google(**me)
    check("Google, approved: a session as them", cli.returncode == 0 and r.get("signed_in")
          and r.get("as") == "erna@example.net", (cli.stdout, r))
    told = mails_to("erna@example.net", mails1)
    check("... and setup-ssh.sh approve mails them, in English: You're in, with Keepsake's welcome",
          "a mail is on its way to them (en)" in cli.stdout and len(told) == 1 and told[0]["subject"] == "Keepsake: you're in"
          and f"Open Keepsake here: {APPROVED}en" in told[0]["text"] and told[0]["lang"] == "en", (cli.stdout, told))
    # Someone signing up from a Hindi browser: kept at sign-up, their mail in Hindi
    ada = {"id": "g-ada", "email": "ada@example.net", "name": "Ada Example"}
    r = google(**ada, accept_language="en, hi-IN;q=0.8, hi;q=0.6, *;q=0.3")
    check("Google, new from a Hindi browser: Keepsake's waiting page in Hindi",
          (r.get("end") or {}).get("to") == "https://gifts.example.com:9443/welcome?s=waiting&l=hi", r)
    mails1 = len(stubbed("mail"))
    cli = subprocess.run(["python3", "lib/authentik.py", "approve", "ada@example.net"], cwd=REPO, text=True,
                         capture_output=True, timeout=300)
    told = mails_to("ada@example.net", mails1)
    check("... approved: the mail in Hindi, the link in Hindi too",
          "a mail is on its way to them (hi)" in cli.stdout and len(told) == 1
          and told[0]["subject"] == "Keepsake: आप जुड़ गए हैं" and f"{APPROVED}hi" in told[0]["text"]
          and told[0]["lang"] == "hi", (cli.stdout, told))
    # Inherited groups count: extended-family given a parent (family) → Google refuses
    ak("""
import json
from authentik.core.models import Group
Group.objects.get(name="extended-family").parents.set([Group.objects.get(name="family")])
print("OUT:" + json.dumps(True))
""")
    r = google(**me)
    check("Google, extended-family given family as its parent: refused, no session", refused(r), r)
    # Fails closed: the session's own rule erroring → no session (a deny stage would just drop out)
    ak("""
import json
from authentik.core.models import Group
from authentik.policies.expression.models import ExpressionPolicy
Group.objects.get(name="extended-family").parents.clear()
p = ExpressionPolicy.objects.get(name="google-sign-in-only-extended-family")
p.expression = 'raise Exception("broken on purpose (the test)")'
p.save()
print("OUT:" + json.dumps(True))
""")
    r = google(**me)
    check("Google, the session's rule raising an error: refused, no session", refused(r), r)
    ak("""
import json
from authentik.core.models import Group
Group.objects.get(name="extended-family").parents.set([Group.objects.get(name="family")])
Group.objects.filter(name="extended-family-pending").update(is_superuser=True)
print("OUT:" + json.dumps(True))
""")
    cli = reapply()
    r = ak("""
import json
from authentik.core.models import Group
from authentik.policies.expression.models import ExpressionPolicy
g = {n: Group.objects.get(name=n) for n in ("extended-family", "extended-family-pending")}
print("OUT:" + json.dumps({"parents": [p.name for x in g.values() for p in x.parents.all()],
    "superuser": [x.is_superuser for x in g.values()],
    "raises": "raise" in ExpressionPolicy.objects.get(name="google-sign-in-only-extended-family").expression}))
""")
    check("setup-ssh.sh component gifts (and so hardening) puts the groups and the rule back",
          cli.returncode == 0 and r == {"parents": [], "superuser": [False, False], "raises": False},
          (r, (cli.stdout + cli.stderr)[-400:]))
    r = google(**me)
    check("... and Google gives a session again", r.get("signed_in") and r.get("as") == "erna@example.net", r)
    ak("""
import json
from authentik.core.models import Group, User
Group.objects.get(name="family").users.add(User.objects.get(username="erna@example.net"))
print("OUT:" + json.dumps(True))
""")
    r = google(**me)
    check("Google, then also in family: refused, no session (their own sign-in and MFA instead)",
          (r.get("end") or {}).get("component") == "ak-stage-access-denied" and not r.get("signed_in"), r)
    ak("""
import json
from authentik.policies.expression.models import ExpressionPolicy
p = ExpressionPolicy.objects.get(name="pending-user-is-not-only-extended-family")
p.expression = 'raise Exception("broken on purpose (the test)")'
p.save()
print("OUT:" + json.dumps(True))
""")
    r = google(**me)
    check("Google, also in family and the refusal's own policy erroring: still no session", refused(r), r)
    cli = reapply()
    check("... its policy put back", cli.returncode == 0, (cli.stdout + cli.stderr)[-400:])
    users0 = ak('from authentik.core.models import User\nimport json\nprint("OUT:" + json.dumps(User.objects.count()))')
    r = google(id="g-unverified", email="unverified@example.net", name="U", verified="0")
    # the mapping hands Authentik no email, so its matcher may refuse at the callback before our deny stage runs:
    # either way no session (and, below, no account)
    check("Google, an address Google hasn't verified: refused", not r.get("signed_in") and (
          ((r.get("end") or {}).get("component") == "ak-stage-access-denied"
           and "hasn't confirmed" in ((r.get("end") or {}).get("error_message") or ""))
          or r.get("landed") == "/source/oauth/callback/google/"), r)
    r = google(id="g-taken-caps", email="TAKEN@example.net", name="T")
    check("Google, an address someone here has (other case): refused",
          (r.get("end") or {}).get("component") == "ak-stage-access-denied"
          and "already has an account" in ((r.get("end") or {}).get("error_message") or ""), r)
    users1 = ak('from authentik.core.models import User\nimport json\nprint("OUT:" + json.dumps(User.objects.count()))')
    check("... and neither made an account", users0 == users1, (users0, users1))



NETBIRD, PUBLIC = "100.64.1.2", "203.0.113.7"
CODES = {"next": {}}


def approver(user, n_codes, scenario="approve", stdin=False, **extra):
    """client.py's scenario as user (CREDS: run.sh's, plus the admin made below), n_codes of their one-time codes"""
    creds = CODES[user]
    k = CODES["next"].get(user, 0)
    CODES["next"][user] = k + n_codes
    args = {"user": user, "password": creds["password"], "codes": creds["codes"][k:k + n_codes], **extra}
    cmd = ["docker", "compose", "exec", "-T", "proxy", "python3", "/client.py", scenario, json.dumps(args)]
    return subprocess.Popen(cmd, cwd=REPO, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE) if stdin else subprocess.run(cmd, cwd=REPO, text=True,
                                                                                capture_output=True, timeout=600)


def lines_of(out):
    return [json.loads(x) for x in out.splitlines() if x.startswith("{")]


def approve(user, n_codes=2, **extra):
    """The approval flow once: its last JSON line, or {} when the sign-in failed"""
    r = approver(user, n_codes, **extra)
    ls = lines_of(r.stdout)
    if not ls or not ls[0].get("ok"):
        check(f"approval: signed in as {user}", False, (ls[0] if ls else r.stderr[-400:]))
        return {}
    return ls[-1]


WAITING = """
import json
from authentik.core.models import Group, User
from authentik.events.models import Event
print("OUT:" + json.dumps({"users": {u.username: {"active": u.is_active,
    "groups": sorted(u.ak_groups.values_list("name", flat=True))} for u in User.objects.filter(username__startswith="gc-ap")},
    "events": Event.objects.filter(action="custom_extended_family_decision").count()}))
"""


def approve_flow():
    """The push's button: an admin over NetBird with a fresh passkey approves or denies one person who waits;
    everyone and everything else refused, and a refusal changes nothing"""
    print("Approving Google sign-ups (flow extended-family-approve)")
    CODES.update(json.loads((WORK / "creds.json").read_text()))
    CODES["next"].setdefault("other", 60)   # check.py used the first ones
    # An admin to answer with (admins sign in with a passkey: swapped for one-time codes in this test, like the
    # approval's own passkey step) and three who wait
    setup = ak("""
import json, secrets
from datetime import timedelta
from django.utils.timezone import now
from authentik.core.models import Group, User
from authentik.stages.authenticator_static.models import StaticDevice, StaticToken
from authentik.stages.authenticator_validate.models import AuthenticatorValidateStage
AuthenticatorValidateStage.objects.filter(name__in=["extended-family-approve-passkey", "extended-family-invite-create-passkey",
                                                  "admin-webauthn"]).update(device_classes=["static"])
a, _ = User.objects.get_or_create(username="gc-adm", defaults={"name": "Admin", "email": "gc-adm@example.org"})
pw = secrets.token_urlsafe(18)
try:   # Authentik 2026.11: passwords live in PasswordDevice
    from authentik.stages.password.models import PasswordDevice
    PasswordDevice.set_password(a, pw, signal=False)
except ImportError:
    a.set_password(pw)
a.attributes["phone"] = "+15555550100"
a.save()
a.ak_groups.set([Group.objects.get(name="authentik Admins")])
d = StaticDevice.objects.create(user=a, name="test", confirmed=True)
codes = [secrets.token_hex(4) for _ in range(80)]
StaticToken.objects.bulk_create([StaticToken(device=d, token=c) for c in codes])
pending = Group.objects.get(name="extended-family-pending")
ids = {}
for i, n in enumerate(("gc-ap1", "gc-ap2", "gc-ap3")):
    u, _ = User.objects.get_or_create(username=n, defaults={"name": "Ap %d" % i, "email": n + "@example.net"})
    u.date_joined = now() - timedelta(minutes=10 - i)
    u.is_active = True
    u.attributes["keepsake_language"] = "fr"   # as their sign-up keeps it
    u.save()
    u.ak_groups.set([pending])
    ids[n] = str(u.uuid)
print("OUT:" + json.dumps({"adm": {"password": pw, "codes": codes}, "ids": ids}))
""")
    if not setup:
        check("approval: the test's admin and the people who wait", False)
        return
    CODES["gc-adm"] = setup["adm"]
    ids = setup["ids"]

    r = approve("gc-adm", xff=NETBIRD, person="-", decision="approve")
    check("submitted without choosing anyone: refused", bool((r.get("result") or {}).get("errors")) and not r.get("done"), r)
    mails1 = len(stubbed("mail"))
    r = approve("gc-adm", xff=NETBIRD, person=ids["gc-ap1"], decision="approve")
    check("an admin over NetBird: the passkey step first", (r.get("first") or {}).get("component") == "ak-stage-authenticator-validate", r)
    fields = {f["field_key"]: f for f in (r.get("form") or {}).get("fields", [])}
    choices = [c.get("value") for c in (fields.get("gifts_person") or {}).get("choices") or []]
    check("... then who waits, from the database, oldest first", [c for c in choices if c in ids.values()]
          == [ids["gc-ap1"], ids["gc-ap2"], ids["gc-ap3"]], fields.get("gifts_person"))
    check("... nobody and no answer preselected", choices[:1] == ["-"]
          and (fields.get("gifts_person") or {}).get("initial_value") == "-"
          and (fields.get("gifts_decision") or {}).get("initial_value") == "-", fields)
    label = next((c.get("label") for c in (fields.get("gifts_person") or {}).get("choices") or []
                  if c.get("value") == ids["gc-ap1"]), "")
    check("... each with name, address and when", "Ap 0" in label and "gc-ap1@example.net" in label and "signed up" in label, label)
    outcome = {f["field_key"]: f for f in (r.get("done") or {}).get("fields", [])}.get("gifts_outcome", {})
    check("Approve: the last page says so, and that a mail is on its way",
          "Approved: Ap 0 (gc-ap1@example.net) can open Keepsake now. A mail is on its way to them"
          in str(outcome.get("initial_value")), r)
    check("... and the flow ends", (r.get("result") or {}).get("component") == "xak-flow-redirect", r)
    st = ak(WAITING) or {}
    check("... in extended-family, no longer waiting, one event", (st.get("users") or {}).get("gc-ap1") ==
          {"active": True, "groups": ["extended-family"]} and st.get("events") == 1, st)
    told = mails_to("gc-ap1@example.net", mails1)
    check("... and a mail tells them, in the language they asked in (French)", len(told) == 1
          and told[0]["subject"] == "Keepsake\u00a0: c’est ouvert" and f"{APPROVED}fr" in told[0]["text"]
          and told[0]["lang"] == "fr", told)

    r = approve("gc-adm", xff=NETBIRD, person=ids["gc-ap2"], decision="deny")
    outcome = {f["field_key"]: f for f in (r.get("done") or {}).get("fields", [])}.get("gifts_outcome", {})
    check("Deny: the last page says so", "Denied: Ap 1 (gc-ap2@example.net)" in str(outcome.get("initial_value")), r)
    st = ak(WAITING) or {}
    check("... the account turned off, kept, still in extended-family-pending, one more event",
          (st.get("users") or {}).get("gc-ap2") == {"active": False, "groups": ["extended-family-pending"]}
          and st.get("events") == 2, st)
    check("... and no mail tells them", mails_to("gc-ap2@example.net", mails1, wait=20) == [], stubbed("mail")[mails1:])
    before = st

    r = approve("gc-adm", xff=NETBIRD, person=ids["gc-ap2"], decision="approve")
    fields = {f["field_key"]: f for f in (r.get("form") or {}).get("fields", [])}
    choices = [c.get("value") for c in (fields.get("gifts_person") or {}).get("choices") or []]
    check("the approved and the denied no longer listed", ids["gc-ap1"] not in choices and ids["gc-ap2"] not in choices
          and ids["gc-ap3"] in choices, choices)
    check("... and a denied one sent anyway refused", (r.get("result") or {}).get("errors") and not r.get("done"), r)
    mails1 = len(stubbed("mail"))
    cli = subprocess.run(["python3", "lib/authentik.py", "approve", "gc-ap2"], cwd=REPO, text=True,
                         capture_output=True, timeout=300)
    st = ak(WAITING) or {}
    check("... setup-ssh.sh approve refuses the denied one too: still off, still waiting, nobody told",
          "was denied (turned off)" in cli.stdout
          and (st.get("users") or {}).get("gc-ap2") == {"active": False, "groups": ["extended-family-pending"]}
          and mails_to("gc-ap2@example.net", mails1, wait=20) == [], (cli.stdout, cli.stderr, st))

    r = approve("other", n_codes=1, xff=NETBIRD)
    check("not an admin: refused", (r.get("first") or {}).get("component") == "ak-stage-access-denied", r)
    r = approve("gc-adm", n_codes=1, xff=PUBLIC)
    check("a public address: refused", (r.get("first") or {}).get("error_message") == "Approving works over NetBird only.", r)
    r = approve("gc-adm", xff=NETBIRD, public=PUBLIC, person=ids["gc-ap3"], decision="approve")
    # the list itself is empty off NetBird (so the choice is "not a valid choice"), and the policy refuses it too
    errs = (r.get("result") or {}).get("errors") or []
    check("Authentik's cached pass, then the answer from a public address: the form refuses it",
          bool(errs) and all(e == "Approving works over NetBird only." or "not a valid choice" in e for e in errs)
          and not r.get("done"), r)

    p = approver("gc-adm", 2, stdin=True, xff=NETBIRD, pause=True, person=ids["gc-ap3"], decision="approve")
    got = []
    for line in p.stdout:
        got.append(line)
        if '"at-form"' in line:
            break
    ak("""
import json
from datetime import timedelta
from django.utils.timezone import now
from authentik.stages.authenticator_static.models import StaticDevice
StaticDevice.objects.filter(user__username="gc-adm").update(last_used=now() - timedelta(minutes=10))
print("OUT:" + json.dumps(True))
""")
    out, err = p.communicate("go\n", timeout=600)
    ls = lines_of("".join(got) + out)
    r = ls[-1] if ls else {}
    check("a passkey older than 5 minutes at the answer: refused",
          (r.get("result") or {}).get("errors") == ["Confirm with your passkey again: start over from the link."], r or err[-300:])
    check("... and none of the refusals changed anything", (ak(WAITING) or {}) == before, ak(WAITING))


def invite(user, n_codes=2, **extra):
    """The page that makes an invitation once: its last JSON line, or {} when the sign-in failed"""
    r = approver(user, n_codes, scenario="invite-create", **extra)
    ls = lines_of(r.stdout)
    if not ls or not ls[0].get("ok"):
        check(f"inviting: signed in as {user}", False, (ls[0] if ls else r.stderr[-400:]))
        return {}
    return ls[-1]


MADE = """
import json
from authentik.events.models import Event
from authentik.stages.invitation.models import Invitation
print("OUT:" + json.dumps({"invitations": sorted(i.name for i in Invitation.objects.filter(created_by__username="gc-adm")),
    "events": Event.objects.filter(action="custom_extended_family_invitation").count()}))
"""
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def invite_create_flow():
    """The admins' page that makes an invitation: an admin over NetBird with a fresh passkey gets a working link (and
    only they see it, never an event or a log line); everyone and everything else refused, and nothing made then"""
    print("Inviting someone (flow extended-family-invite-create)")
    if "gc-adm" not in CODES:
        check("inviting: the approval's admin", False)
        return
    made0 = ak(MADE) or {}
    r = invite("gc-adm", xff=NETBIRD, name="Cousin Ann", days=3)
    check("an admin over NetBird: the passkey step first",
          (r.get("first") or {}).get("component") == "ak-stage-authenticator-validate", r)
    fields = {f["field_key"]: f for f in (r.get("form") or {}).get("fields", [])}
    check("... then their name and the days, 14 unless you say otherwise",
          list(fields)[:2] == ["gifts_invite_name", "gifts_invite_days"]
          and str((fields.get("gifts_invite_days") or {}).get("initial_value")) == "14", fields)
    langs = [c.get("value") for c in (fields.get("gifts_invite_language") or {}).get("choices") or []]
    check("... and the invitation's language, the admin's own first (English here), each named in itself",
          langs == ["en", "fr", "de", "hi", "ml"]
          and [c.get("label") for c in fields["gifts_invite_language"]["choices"]][1:3] == ["Français", "Deutsch"],
          fields.get("gifts_invite_language"))
    done = {f["field_key"]: f for f in (r.get("done") or {}).get("fields", [])}
    link = str((done.get("gifts_invite_link") or {}).get("initial_value") or "")
    m = re.fullmatch(r"https://auth\.example\.com:9443/if/flow/extended-family-invite/\?itoken=(" + UUID.pattern
                     + ")&locale=en", link)
    check("... the last page shows the link", bool(m), r)
    token = m.group(1) if m else ""
    send = str((done.get("gifts_invite_send") or {}).get("initial_value") or "")
    check("... with who it's for, until when (written out, the household's zone), a message, WhatsApp and a mail",
          re.search(r"For Cousin Ann \(English\): works once, until \d{1,2} [A-Z][a-z]+ 20\d\d at \d\d:\d\d\.", send)
          and 'href="sms:?&amp;body=' in send and 'href="https://wa.me/?text=' in send
          and 'href="mailto:?subject=' in send and token in send and "UTC" not in send
          and "%20%28Europe%2FZurich%29" in send, send)
    check("... and the flow ends", (r.get("result") or {}).get("component") == "xak-flow-redirect", r)
    st = ak("""
import json
from datetime import timedelta
from django.utils.timezone import now
from authentik.events.models import Event
from authentik.stages.invitation.models import Invitation
i = Invitation.objects.filter(invite_uuid=%r).first()
e = Event.objects.filter(action="custom_extended_family_invitation").order_by("-created").first()
print("OUT:" + json.dumps({"inv": i and {"flow": i.flow.slug, "single_use": i.single_use, "expiring": i.expiring,
    "by": i.created_by.username, "name": i.name, "fixed": i.fixed_data,
    "days_ok": abs((i.expires - now() - timedelta(days=3)).total_seconds()) < 600},
    "event": e and {"user": (e.user or {}).get("username"), "context": e.context},
    "events_with_key": [x.action for x in Event.objects.filter(created__gte=now() - timedelta(minutes=30))
                        if %r in json.dumps(x.context, default=str) or %r in json.dumps(x.user, default=str)]}))
""" % (token, token, token)) or {}
    inv = st.get("inv") or {}
    check("one invitation: flow extended-family-invite, single use, 3 days, made by the admin, nothing fixed",
          inv.get("flow") == "extended-family-invite" and inv.get("single_use") and inv.get("expiring")
          and inv.get("days_ok") and inv.get("by") == "gc-adm" and inv.get("fixed") == {}
          and str(inv.get("name", "")).startswith("cousin-ann-"), st)
    ev = st.get("event") or {}
    check("... one event, by the admin, naming the invitation and who for", ev.get("user") == "gc-adm"
          and (ev.get("context") or {}).get("invitation") == inv.get("name")
          and (ev.get("context") or {}).get("name") == "Cousin Ann" and (ev.get("context") or {}).get("days") == 3, st)
    check("... and no event holds the link's key", bool(token) and st.get("events_with_key") == [], st)
    logs = compose("logs", "--no-color", "authentik-server", "authentik-worker", timeout=300)
    check("... nor any log line of Authentik's", bool(token) and token not in logs.stdout + logs.stderr,
          [x for x in (logs.stdout + logs.stderr).splitlines() if token and token in x][:3])
    # the link works: as a browser, into extended-family alone
    r = flow("""
import json, urllib.parse
from client import Session, summary
s = Session()
s.req("GET", "/if/flow/extended-family-invite/?itoken=%s", raw=True)
path = "/api/v3/flows/executor/extended-family-invite/?query=" + urllib.parse.quote("itoken=%s", safe="")
first = summary(s.req("GET", path)[1])
after = None
if first.get("component") == "ak-stage-prompt":
    after = summary(s.post(path, {"component": "ak-stage-prompt", "name": "Cousin Ann", "username": "gc-ann",
                                  "email": "ann@example.net"})[1])
print(json.dumps({"first": first, "after": after}))
""" % (token, token))
    check("the link: the invitation's sign-up, then a passkey",
          (r.get("first") or {}).get("component") == "ak-stage-prompt"
          and (r.get("after") or {}).get("component") == "ak-stage-authenticator-webauthn", r)
    r2 = ak("""
import json
from authentik.core.models import User
from authentik.stages.invitation.models import Invitation
u = User.objects.filter(username="gc-ann").first()
print("OUT:" + json.dumps({"groups": sorted(g.name for g in u.ak_groups.all()) if u else None,
                           "left": Invitation.objects.filter(invite_uuid=%r).exists()}))
""" % token)
    check("... into extended-family alone, and the invitation is gone",
          (r2 or {}).get("groups") == ["extended-family"] and (r2 or {}).get("left") is False, r2)
    r3 = access({"ann": None})
    check("... Gifts opens for them", ((r3 or {}).get("access", {}).get("ann") or {}).get("gifts") is True, r3)

    r = invite("gc-adm", xff=NETBIRD, name="Uncle Bob", days=30, language="de")
    done = {f["field_key"]: f for f in (r.get("done") or {}).get("fields", [])}
    link = str((done.get("gifts_invite_link") or {}).get("initial_value") or "")
    send = str((done.get("gifts_invite_send") or {}).get("initial_value") or "")
    check("30 days, in German: made, its link in German, its message too",
          UUID.search(link) and link.endswith("&locale=de") and "For Uncle Bob (Deutsch): works once, until " in send
          and urllib.parse.quote("Deine Einladung zu Keepsake", safe="") in send, (link, send))
    before = ak(MADE) or {}
    check("... two invitations, two events so far", len(before.get("invitations") or []) - len(made0.get("invitations") or []) == 1
          and before.get("events", 0) - made0.get("events", 0) == 2, (made0, before))

    for days, why in ((0, "0"), (31, "31"), (-1, "a negative number"), ("abc", "not a number"), ("", "empty")):
        r = invite("gc-adm", xff=NETBIRD, name="Someone", days=days)
        errs = (r.get("result") or {}).get("errors") or []
        check(f"days {why}: refused", bool(errs) and not r.get("done")
              and (days not in (0, 31, -1) or errs == ["Days: a whole number from 1 to 30."]), r)
    r = invite("gc-adm", xff=NETBIRD, name="   ", days=5)
    check("no name: refused", bool((r.get("result") or {}).get("errors")) and not r.get("done"), r)
    r = invite("gc-adm", xff=NETBIRD, name="Someone", days=5, language="xx")
    check("a language that is none of the five: refused", bool((r.get("result") or {}).get("errors"))
          and not r.get("done"), r)
    r = invite("other", n_codes=1, xff=NETBIRD)
    check("not an admin: refused", (r.get("first") or {}).get("component") == "ak-stage-access-denied", r)
    r = invite("gc-adm", n_codes=1, xff=PUBLIC)
    check("a public address: refused", (r.get("first") or {}).get("error_message") == "Inviting works over NetBird only.", r)
    r = invite("gc-adm", xff=NETBIRD, public=PUBLIC, name="Someone", days=5)
    check("Authentik's cached pass, then the answer from a public address: the form refuses it",
          (r.get("result") or {}).get("errors") == ["Inviting works over NetBird only."] and not r.get("done"), r)

    p = approver("gc-adm", 2, scenario="invite-create", stdin=True, xff=NETBIRD, pause=True, name="Someone", days=5)
    got = []
    for line in p.stdout:
        got.append(line)
        if '"at-form"' in line:
            break
    ak("""
import json
from datetime import timedelta
from django.utils.timezone import now
from authentik.stages.authenticator_static.models import StaticDevice
StaticDevice.objects.filter(user__username="gc-adm").update(last_used=now() - timedelta(minutes=10))
print("OUT:" + json.dumps(True))
""")
    out, err = p.communicate("go\n", timeout=600)
    ls = lines_of("".join(got) + out)
    r = ls[-1] if ls else {}
    check("a passkey older than 5 minutes at the answer: refused",
          (r.get("result") or {}).get("errors") == ["Confirm with your passkey again: start over from the link."], r or err[-300:])
    check("... and none of the refusals made anything", (ak(MADE) or {}) == before, ak(MADE))


def sign_out():
    """KEEPSAKE_SIGN_OUT_URL: the outpost's own sign_out ends at Gifts' provider's end-session, whose invalidation flow
    leaves the Authentik session on; the brand's invalidation flow ends it (and with it the outposts' sessions)"""
    print("Signing out of Gifts (KEEPSAKE_SIGN_OUT_URL)")
    count = 'import json\nfrom authentik.core.models import AuthenticatedSession\nprint("OUT:" + json.dumps(AuthenticatedSession.objects.filter(user__username="other").count()))'
    n0 = ak(count)
    r = approver("other", 1, scenario="sign-out", xff=NETBIRD)
    ls = lines_of(r.stdout)
    r = ls[-1] if ls else {}
    check("signed in", r.get("before") == 200, r or ls)
    # (the page itself: "You've logged out of Gifts" for someone Gifts lets in; this user isn't, so it sends them to /)
    check("Gifts' end-session (where the outpost's sign_out leads): the Authentik session still on",
          (r.get("app_page") or {}).get("component") in ("ak-stage-session-end", "xak-flow-redirect")
          and r.get("after_app") == 200, r)
    check("/flows/-/default/invalidation/: the Authentik session ended", r.get("default_status") == 200
          and r.get("after_brand") == 403, r)
    check("... the session itself gone (the outposts end theirs with it)", n0 is not None and ak(count) == n0, (n0, r))


# Philobiblos (authentik/philobiblos.yaml): who may open it, and the claims its outpost gets, as Authentik's userinfo
# merges them (views/userinfo.py get_claims: every mapping of a requested scope, deep-merged): the name percent-encoded
# for X-HomersLab-Name, beside what the managed scope-proxy mapping gives
PHILOBIBLOS = """
import json
from deepmerge import always_merger
from authentik.core.models import Application, Group, User
from authentik.policies.engine import PolicyEngine
from authentik.providers.oauth2.models import ScopeMapping
from authentik.providers.proxy.models import ProxyProvider
app = Application.objects.get(slug="philobiblos")
def user(name, groups, full=None):
    u, _ = User.objects.get_or_create(username=name, defaults={"name": full or name, "email": name + "@example.net"})
    u.ak_groups.set([Group.objects.get(name=g) for g in groups])
    if full:
        u.name = full
        u.save()
    return u
def may(u):
    e = PolicyEngine(app, u)
    e.use_cache = False
    e.build()
    return e.result.passing
people = {"family": ["family"], "kid": ["family", "kids"], "admin": ["authentik Admins"], "ext": ["extended-family"],
          "adminkid": ["authentik Admins", "kids", "family"], "kidonly": ["kids"],
          "pending": ["extended-family-pending"], "nobody": [], "op": ["operators"]}
access = {n: may(user("pb-" + n, g)) for n, g in people.items()}
prov = ProxyProvider.objects.get(name="Provider for Philobiblos")
u = user("pb-zoe", ["family"], "Zo\u00eb 50% \u00dcnal")
claims = {}
for m in ScopeMapping.objects.filter(provider=prov, scope_name__in=["openid", "email", "profile", "ak_proxy"]).order_by("scope_name"):
    v = m.evaluate(user=u, request=None, provider=prov)
    if isinstance(v, dict):
        always_merger.merge(claims, v)
ak_proxy = claims.get("ak_proxy", {})
print("OUT:" + json.dumps({"access": access, "headers": ak_proxy.get("user_attributes", {}).get("additionalHeaders"),
                           "superuser_key": "is_superuser" in ak_proxy, "name": claims.get("name"),
                           "app_provider": app.provider_id == prov.pk}))
"""


def philobiblos():
    print("Philobiblos")
    r = ak(PHILOBIBLOS) or {}
    a = r.get("access", {})
    check("Philobiblos: family and authentik Admins get in", a.get("family") and a.get("admin"), r)
    check("Philobiblos: never kids (in family or not, admins too)",
          a.get("kid") is False and a.get("kidonly") is False and a.get("adminkid") is False, r)
    check("Philobiblos: never the extended family (waiting or not), operators alone or anyone in no group",
          a.get("ext") is False and a.get("pending") is False and a.get("nobody") is False and a.get("op") is False, r)
    check("Philobiblos: the outpost gets the name percent-encoded (X-Authentik-Name-Encoded)",
          r.get("headers") == {"X-Authentik-Name-Encoded": "Zo%C3%AB%2050%25%20%C3%9Cnal"}, r)
    check("Philobiblos: merged with the managed scope-proxy mapping's claims, the name as before",
          r.get("superuser_key") is True and r.get("name") == "Zo\u00eb 50% \u00dcnal" and r.get("app_provider") is True, r)


if __name__ == "__main__":
    main()
