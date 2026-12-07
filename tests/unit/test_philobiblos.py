"""Philobiblos (component philobiblos, philobiblos/README.md): Caddy is its HomersLab edge, so a client's own X-HomersLab-*
never reach it and nothing passes without Authentik; the name it gets is percent-encoded UTF-8 (authentik/philobiblos.yaml);
the server and the media worker run as Philobiblos's own compose runs them; the sealing key is a file outside the data
and outside backup.sh's archive; NetBird only."""
import re
import sys
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib/setup"))
import engine  # noqa: E402

IMAGE = ("ghcr.io/arjunrachithcf/philobiblos:0.1.0"
         "@sha256:ba18db3b5f48670316884f2abc9c8964c0005ed8ff3f5d964ee7547f5266c426")


def service(name: str) -> str:
    compose = (ROOT / "docker-compose.yml").read_text()
    svc = compose[compose.index(f"\n  {name}:\n"):]
    return svc[:svc.index("\n\n")]


class Compose(unittest.TestCase):
    def test_server(self):
        svc = service("philobiblos")
        for want in (f"image: {IMAGE}\n", "<<: *hardening", "read_only: true", "cap_drop: [ALL]", "tmpfs: [/tmp]",
                     'user: "${HOST_UID:-1000}:${HOST_GID:-1000}"', "PHILOBIBLOS_MODE: homerslab",
                     "PHILOBIBLOS_TRUSTED_PROXY: 172.21.1.11\n", "PHILOBIBLOS_EDGE_IDENTITY: homerslab-v1\n",
                     "PHILOBIBLOS_ORIGIN: https://philobiblos.${DOMAIN}:${NETBIRD_PROXY_PORT:-9443}\n",
                     "PHILOBIBLOS_SEALING_KEY_FILE: /keys/sealing.key", "- philobiblos-data:/data\n",
                     "- ./philobiblos/keys:/keys:ro,Z\n", "- philobiblos-work:/work\n", "networks: [internal]"):
            self.assertIn(want, svc)
        self.assertNotIn("ports:", svc)
        self.assertNotIn("build:", svc)
        self.assertNotRegex(svc, r"PHILOBIBLOS_SEALING_KEY:")   # a value would show in docker inspect
        # Not now: Claude, a mailbox, SMTP (SMTP stops a start in homerslab mode)
        self.assertNotRegex(svc, r"ANTHROPIC|PHILOBIBLOS_(IMAP|SMTP)_")

    def test_worker(self):
        svc = service("philobiblos-worker")
        for want in (f"image: {IMAGE}\n", "<<: *hardening", "network_mode: none", "read_only: true", "cap_drop: [ALL]",
                     "tmpfs: [/tmp]", "mem_limit: 768m", "memswap_limit: 768m", "pids_limit: 64",
                     'command: ["node", "--disable-sigusr1", "/app/worker/dist/main.js"]',
                     "philobiblos: {condition: service_healthy}", "healthcheck: {disable: true}",
                     "{type: volume, source: philobiblos-work, target: /work/in, read_only: true, volume: {subpath: in}}",
                     "{type: volume, source: philobiblos-work, target: /work/out, volume: {subpath: out}}"):
            self.assertIn(want, svc)
        # Its own user in Philobiblos's group: never HOST_UID, never root; the worker is PID 1 (no init)
        user = re.search(r'(?m)^    user: "(\d+):\$\{HOST_GID:-1000\}"$', svc)
        self.assertTrue(user and int(user.group(1)) not in (0, 1000), svc)
        self.assertNotIn("init:", svc)
        self.assertNotIn("ports:", svc)
        self.assertNotIn("networks:", svc)
        self.assertNotIn("data", svc)    # the work folder only: never the data or the key
        self.assertNotIn("keys", svc)


class Keys(unittest.TestCase):
    def test_not_in_the_backup(self):
        src = (ROOT / "backup.sh").read_text()
        config = re.search(r"(?m)^config=\((.*)\)$", src).group(1).split()
        self.assertFalse([c for c in config if c.startswith("philobiblos")])
        code = "\n".join(line for line in src.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotRegex(code, r"philobiblos/|philobiblos-keys|philobiblos-work")
        self.assertIn('component_listed philobiblos && vol_tar philobiblos-data "$NONE" shelf.sqlite', src)

    def test_not_in_git(self):
        self.assertIn("/philobiblos/keys/", (ROOT / ".gitignore").read_text().splitlines())


class Edge(unittest.TestCase):
    def test_caddy(self):
        sites = (ROOT / "caddy/components/philobiblos/sites.caddy").read_text()
        code = "\n".join(x for x in sites.splitlines() if not x.lstrip().startswith("#"))
        snippet = code[code.index("(philobiblos) {"):code.index("\n}\n")]
        # First of all: a client's own X-HomersLab-* and X-Authentik-* go
        first = [x.strip() for x in snippet.splitlines()[2:4]]
        self.assertEqual(first[0], "request_header -X-HomersLab-*")
        self.assertIn("request_header -X-Authentik-*", snippet)
        self.assertLess(snippet.index("request_header -X-Authentik-*"), snippet.index("forward_auth"))
        # No path around Authentik: one reverse_proxy to Philobiblos, after forward_auth; no handle, no matcher
        self.assertEqual(snippet.count("reverse_proxy philobiblos:8080"), 1)
        self.assertLess(snippet.index("forward_auth"), snippet.index("reverse_proxy philobiblos:8080"))
        self.assertNotRegex(snippet, r"\bhandle\b|@\w+")
        for h, v in (("Person", "{http.request.header.X-Authentik-Uid}"),
                     ("Name", "{http.request.header.X-Authentik-Name-Encoded}"), ("Role", "{philobiblos_role}")):
            self.assertIn(f"request_header X-HomersLab-{h} {v}\n", snippet)
        self.assertIn("copy_headers X-Authentik-Uid X-Authentik-Name-Encoded X-Authentik-Groups\n", snippet)
        self.assertIn('"~(^|\\|)authentik Admins(\\||$)" admin', snippet)
        self.assertIn('"~(^|\\|)kids(\\||$)" kid', snippet)
        # NetBird only: no site on the public listener, no public name
        self.assertNotIn(":8444", code)
        self.assertEqual(engine.components()["philobiblos"]["public_names"], [])

    def test_adults_only(self):
        # Philobiblos is for adults (a kid gets "not allowed"): the tile is for family alone and Authentik refuses kids,
        # admins among them (mode all, kids negated); never the extended family
        bp = (ROOT / "authentik/philobiblos.yaml").read_text()
        self.assertRegex(bp, r"group: !Find \[authentik_core\.group, \[name, kids\]\]\n\s+order: \d+\n\s+attrs:\n\s+negate: true")
        self.assertIn("policy_engine_mode: all", bp)
        self.assertNotIn("policy_engine_mode: any", bp)
        self.assertIn('for g in ("family", "authentik Admins")', bp)
        self.assertNotIn("extended-family", bp)
        tiles = engine.components()["philobiblos"]["tiles"]
        self.assertEqual({t["audience"] for t in tiles}, {"family"})

    def test_opt_in(self):
        c = engine.components()["philobiblos"]
        self.assertTrue(c.get("opt_in"))
        self.assertEqual(c["services"], ["philobiblos", "philobiblos-worker"])


def name_mapping():
    """The scope mapping's expression from authentik/philobiblos.yaml, as a function of the user's name"""
    text = (ROOT / "authentik/philobiblos.yaml").read_text()
    m = re.search(r"(?m)^      scope_name: ak_proxy\n.*?^      expression: \|\n((?:        [^\n]*\n)+)", text, re.S)
    body = "".join(line[8:] for line in m.group(1).splitlines(keepends=True))
    src = "def mapping(request):\n" + "".join("    " + line for line in body.splitlines(keepends=True))
    scope: dict = {}
    exec(src, scope)   # our own file's code, as Authentik runs it

    class User:
        def __init__(self, name):
            self.name = name

    class Request:
        def __init__(self, name):
            self.user = User(name)

    return lambda name: scope["mapping"](Request(name))["ak_proxy"]["user_attributes"]["additionalHeaders"][
        "X-Authentik-Name-Encoded"]


class Name(unittest.TestCase):
    def test_percent_encoded_utf8(self):
        enc = name_mapping()
        for name in ("Anna", "Zoë Müller-Lüdenscheidt", "Ελένη", "José 50%", "李 小龍", "A‮B", "x\ny", "👩‍👧"):
            got = enc(name)
            # Philobiblos's edgeName: printable ASCII only, or the name is refused
            self.assertRegex(got, r"^[\x21-\x7e]*$", name)
            self.assertEqual(urllib.parse.unquote(got, errors="strict"), name)
        self.assertEqual(enc("Anna"), "Anna")
        self.assertEqual(enc("Zoë"), "Zo%C3%AB")
        self.assertEqual(enc("50%"), "50%25")
        self.assertEqual(enc(""), "")
        self.assertEqual(enc(None), "")

    def test_on_the_provider_only(self):
        text = (ROOT / "authentik/philobiblos.yaml").read_text()
        self.assertIn("- !KeyOf philobiblos-name\n", text)
        self.assertIn("goauthentik.io/providers/proxy/scope-proxy]]\n", text)
        # Only this blueprint adds the header
        others = [f.name for f in (ROOT / "authentik").glob("*.yaml")
                  if f.name != "philobiblos.yaml" and "X-Authentik-Name-Encoded" in f.read_text()]
        self.assertEqual(others, [])


if __name__ == "__main__":
    unittest.main()
