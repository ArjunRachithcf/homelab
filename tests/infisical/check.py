"""tests/infisical/check.py PHASE: Infisical's HTTP API, for tests/infisical/run.sh (INFISICAL_URL, STATE, SETUP_TOKEN).
setup: the first account (made as files-wizard.sh's stage infisical makes it: POST /api/v1/admin/signup, the same call
as Infisical's own first page) needs the setup token, sign-ups close after it, its password signs in, a secret goes in.
restored: the admin signs in again and the secret comes back from the restored database. wrong-key: the secret doesn't
come back with another ENCRYPTION_KEY. Prints no secret."""
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

URL = os.environ["INFISICAL_URL"].rstrip("/")
STATE = os.environ["STATE"]
NAME = "ISTEST_KEY"


def call(method, path, body=None, token=None):
    req = urllib.request.Request(URL + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


def ok(cond, what):
    if not cond:
        sys.exit(f"✗ {what}")
    print(f"  ✓ {what}")


def config():
    code, body = call("GET", "/api/v1/admin/config")
    ok(code == 200, "the public config answers")
    return body["config"]


def login(st):
    """As Infisical's page signs in: e-mail and password, then the organization (the token for its projects)"""
    code, body = call("POST", "/api/v3/auth/login", {"email": st["email"], "password": st["password"]})
    if code != 200 or not body or not body.get("accessToken"):
        return None
    code, orgs = call("GET", "/api/v1/organization", token=body["accessToken"])
    if code != 200 or not orgs.get("organizations"):
        return None
    code, sel = call("POST", "/api/v3/auth/select-organization", {"organizationId": orgs["organizations"][0]["id"]},
                     token=body["accessToken"])
    return sel.get("token") if code == 200 and sel else None


def read_secret(st):
    q = urllib.parse.urlencode({"projectId": st["project"], "environment": "prod", "secretPath": "/"})
    code, body = call("GET", f"/api/v4/secrets/{NAME}?{q}", token=login(st))
    return (body or {}).get("secret", {}).get("secretValue") if code == 200 else None


def setup():
    ok(call("GET", "/api/status")[0] == 200, "/api/status answers")
    c = config()
    ok(not c["initialized"] and c["isInstanceSetupTokenRequired"], "not set up yet, and the first account needs the token")
    first = {"email": "admin@example.org", "firstName": "admin", "password": secrets.token_urlsafe(24) + "aA1!"}
    for token, what in ((None, "no"), ("wrong-token-0000", "a wrong")):
        body = dict(first, **({"setupToken": token} if token else {}))
        code, _ = call("POST", "/api/v1/admin/signup", body)
        ok(400 <= code < 500, f"the first account with {what} setup token refused ({code})")
    code, body = call("POST", "/api/v1/admin/signup", dict(first, setupToken=os.environ["SETUP_TOKEN"]))
    ok(code == 200 and body["user"]["id"], f"the first account with the setup token made ({code})")
    c = config()
    ok(c["initialized"] and not c["allowSignUp"], "set up, sign-ups closed by themselves")
    for path, body, what in (("/api/v1/admin/signup", dict(first, email="other@example.org",
                                                           setupToken=os.environ["SETUP_TOKEN"]), "a second admin"),
                             ("/api/v1/admin/bootstrap", {"email": "other@example.org", "password": first["password"],
                                                          "organization": "x", "setupToken": os.environ["SETUP_TOKEN"]},
                              "a bootstrap"),
                             ("/api/v3/signup/email/signup", {"email": "other@example.org"}, "an ordinary sign-up")):
        code, _ = call("POST", path, body)
        ok(400 <= code < 500, f"then {what} refused ({code})")
    st = {"email": first["email"], "password": first["password"]}
    token = login(st)
    ok(bool(token), "the admin signs in with that password")
    code, body = call("POST", "/api/v1/projects", {"projectName": "istest"}, token=token)
    ok(code == 200, f"a project made ({code})")
    project = body["project"]["id"]
    value = secrets.token_urlsafe(24)
    code, _ = call("POST", f"/api/v4/secrets/{NAME}", {"projectId": project, "environment": "prod", "secretPath": "/",
                                                       "secretValue": value}, token=token)
    ok(code == 200, f"a secret stored ({code})")
    st.update(project=project, value=value)
    ok(read_secret(st) == value, "and read back")
    with open(STATE, "w") as f:
        json.dump(st, f)
    os.chmod(STATE, 0o600)


def restored():
    st = json.load(open(STATE))
    ok(config()["initialized"] and login(st), "the restored instance is set up, the admin signs in")
    ok(read_secret(st) == st["value"], "the secret decrypts from the restored database with .env's keys")


def wrong_key():
    st = json.load(open(STATE))
    ok(read_secret(st) != st["value"], "with another ENCRYPTION_KEY the secret doesn't come back")


{"setup": setup, "restored": restored, "wrong-key": wrong_key}[sys.argv[1]]()
