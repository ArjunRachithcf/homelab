"""tests/authentik/gifts_check.py: the extended family (authentik/gifts.yaml, gifts-google.yaml) against the test's real
Authentik (tests/authentik/run.sh: project homelab-aktest, components core, mesh, ssh-sso, gifts, a made-up Google
client). Each case one line, ✓ or ✗; exits 1 when any failed.

  python3 gifts_check.py WORK
"""
import json
import re
import subprocess
import sys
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
    print(f"{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


# Signing in with Google as a browser does: Authentik's own redirect, the stub Google (tests/authentik/stubs.py) sends
# the browser back with a code, Authentik fetches the token and the person from it, then its flow runs to the end
GOOGLE = """
import json, sys, urllib.parse, urllib.request
sys.path.insert(0, "/")
from client import Session, comp, summary
person = json.loads(%r)
urllib.request.urlopen("http://stubs:8000/set?" + urllib.parse.urlencode(person), timeout=10)
s = Session()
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
    check("Google, new: ends on the waiting page, no session",
          end.get("component") == "xak-flow-redirect" and end.get("to") == "/if/flow/extended-family-waiting/"
          and not r.get("signed_in"), r)
    u = ak("""
import json
from authentik.core.models import User
from authentik.sources.oauth.models import UserOAuthSourceConnection
u = User.objects.filter(username="erna@example.net").first()
print("OUT:" + json.dumps({"groups": sorted(g.name for g in u.ak_groups.all()) if u else None,
    "password": bool(u and u.has_usable_password()), "email": u.email if u else None,
    "linked": UserOAuthSourceConnection.objects.filter(source__slug="google", identifier="g-erna", user=u).exists()}))
""")
    check("Google, new: the account only in extended-family-pending, no password, linked to that Google id",
          (u or {}).get("groups") == ["extended-family-pending"] and (u or {}).get("password") is False
          and (u or {}).get("linked") is True, u)
    mail = []
    for _ in range(30):
        mail = [m for m in stubbed("mail")[mails0:] if "Waiting for approval" in m.get("subject", "")]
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
    r = flow("""
import json
from client import Session, summary
s = Session()
s.req("GET", "/if/flow/extended-family-waiting/", raw=True)
print(json.dumps(summary(s.req("GET", "/api/v3/flows/executor/extended-family-waiting/?query=")[1])))
""")
    check("the waiting page says so", r.get("component") == "ak-stage-access-denied"
          and "Waiting for approval" in (r.get("error_message") or ""), r)
    r = google(**me)
    check("Google, still waiting: the waiting message again, no session",
          (r.get("end") or {}).get("component") == "ak-stage-access-denied"
          and "Waiting for approval" in ((r.get("end") or {}).get("error_message") or "") and not r.get("signed_in"), r)
    cli = subprocess.run(["python3", "lib/authentik.py", "approve", "erna@example.net"], cwd=REPO, text=True,
                         capture_output=True, timeout=300)
    r = google(**me)
    check("Google, approved: a session as them", cli.returncode == 0 and r.get("signed_in")
          and r.get("as") == "erna@example.net", (cli.stdout, r))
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


if __name__ == "__main__":
    main()
