"""tests/authentik/gifts_check.py: the extended family (authentik/gifts.yaml, gifts-google.yaml) against the test's real
Authentik (tests/authentik/run.sh: project homelab-aktest, components core, mesh, ssh-sso, gifts, a made-up Google
client). Each case one line, ✓ or ✗; exits 1 when any failed.

  python3 gifts_check.py WORK
"""
import json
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
print("OUT:" + json.dumps({"access": out, "others_for_approved": others}))
"""
PEOPLE = {"pending": ["extended-family-pending"], "approved": ["extended-family"], "family": ["family"],
          "kid": ["family", "kids"], "nobody": [], "both": ["extended-family", "extended-family-pending"]}


def access(people):
    return ak(ACCESS % json.dumps(people))


def main():
    r = access(PEOPLE)
    a = (r or {}).get("access", {})
    check("waiting for approval (extended-family-pending): no Gifts", a.get("pending", {}).get("gifts") is False, r)
    check("waiting for approval: no Home either", a.get("pending", {}).get("home") is False, r)
    check("approved (extended-family): Gifts and Home", a.get("approved") == {"gifts": True, "home": True}, r)
    check("approved: no other app", (r or {}).get("others_for_approved") == [], r)
    check("family and kids: Gifts", a.get("family", {}).get("gifts") and a.get("kid", {}).get("gifts"), r)
    check("in no group: no Gifts", a.get("nobody", {}).get("gifts") is False, r)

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

    # The Google sign-in flow's two refusals, by their real policies
    r = ak("""
import json
from authentik.core.models import User
from authentik.policies.expression.models import ExpressionPolicy
from authentik.policies.types import PolicyRequest
def passes(policy, username):
    req = PolicyRequest(User.objects.get(username=username))
    req.context["pending_user"] = req.user
    return ExpressionPolicy.objects.get(name=policy).passes(req).passing
print("OUT:" + json.dumps({u: [passes("pending-user-waits-for-approval", u), passes("pending-user-is-not-extended-family", u)]
                           for u in ("gc-pending", "gc-approved", "gc-family", "gc-both")}))
""")
    check("Google sign-in: waiting → the waiting page", (r or {}).get("gc-pending") == [True, True], r)
    check("Google sign-in: approved → a session", (r or {}).get("gc-approved") == [False, False], r)
    check("Google sign-in: family who linked Google → refused", (r or {}).get("gc-family") == [False, True], r)
    check("Google sign-in: in both groups still waits", (r or {}).get("gc-both") == [True, True], r)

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

    # approve / pending
    cli = subprocess.run(["python3", "lib/authentik.py", "pending"], cwd=REPO, text=True, capture_output=True, timeout=300)
    check("setup-ssh.sh pending lists who waits", "gc-pending" in cli.stdout and "gc-approved" not in cli.stdout,
          cli.stdout + cli.stderr)
    cli = subprocess.run(["python3", "lib/authentik.py", "approve", "gc-pending"], cwd=REPO, text=True,
                         capture_output=True, timeout=300)
    r = access({"pending": None})
    check("setup-ssh.sh approve: Gifts opens for them", cli.returncode == 0
          and ((r or {}).get("access", {}).get("pending") or {}).get("gifts") is True, cli.stdout + str(r))

    print(f"{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
