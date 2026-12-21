"""The secrets store (opt-in component secrets: Infisical). NetBird only, its own sign-in, no calls home; its
bootstrap keys generated into .env; its database in backup.sh's archive, restored every Sunday into an empty Postgres
(backup-photos.sh); nothing of it runs or is backed up unless COMPONENTS names it."""
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib/setup"))
import engine  # noqa: E402

SERVICES = ["infisical", "infisical-db", "infisical-redis"]


def service(name: str) -> str:
    compose = (ROOT / "docker-compose.yml").read_text()
    svc = compose[compose.index(f"\n  {name}:\n"):]
    return svc[:svc.index("\n\n")]


class Component(unittest.TestCase):
    def test_opt_in_mesh_only(self):
        c = engine.components()["secrets"]
        self.assertTrue(c.get("opt_in"))
        self.assertEqual(c["services"], SERVICES)
        self.assertEqual(c["peer_names"], ["secrets"])
        self.assertEqual(c["public_names"], [])
        self.assertEqual(c["blueprints"], [])   # its own sign-in, not Authentik's
        self.assertEqual({t["audience"] for t in c["tiles"]}, {"admin"})
        # Not in the family preset (the box's own choice)
        family = tomllib.loads((ROOT / "setup/presets/family.toml").read_text())
        self.assertNotIn("secrets", str(family))

    def test_bootstrap_keys_generated(self):
        opts = engine.components()["secrets"]["options"]
        for key in ("INFISICAL_ENCRYPTION_KEY", "INFISICAL_AUTH_SECRET", "INFISICAL_DB_PASSWORD", "INFISICAL_REDIS_PASSWORD",
                    "INFISICAL_SETUP_TOKEN"):
            self.assertEqual(opts[key]["type"], "secret", key)
            self.assertTrue(opts[key].get("required"), key)
            self.assertIn("openssl rand", opts[key]["generate"], key)
        # Infisical refuses a setup token outside 6–32 characters; the DB password goes into a URI
        token = subprocess.run(["bash", "-c", opts["INFISICAL_SETUP_TOKEN"]["generate"]],
                               capture_output=True, text=True, check=True).stdout.strip()
        self.assertTrue(6 <= len(token) <= 32, len(token))
        pw = subprocess.run(["bash", "-c", opts["INFISICAL_DB_PASSWORD"]["generate"]],
                            capture_output=True, text=True, check=True).stdout.strip()
        self.assertRegex(pw, r"^[A-Za-z0-9]{20,}$")

    def test_one_tag_everywhere(self):
        opts = engine.components()["secrets"]["options"]
        env = (ROOT / ".env.example").read_text()
        for key, svc in (("INFISICAL_TAG", "infisical"), ("INFISICAL_PG_TAG", "infisical-db")):
            tag = opts[key]["default"]
            self.assertIn(f"${{{key}:-{tag}}}", service(svc))
            self.assertIn(f"\n{key}={tag}\n", env)


class Compose(unittest.TestCase):
    def test_every_service(self):
        for name in SERVICES:
            svc = service(name)
            for want in ("profiles: [secrets]", "<<: *hardening", "restart: unless-stopped"):
                self.assertIn(want, svc, name)
            self.assertNotIn("ports:", svc, name)
            self.assertNotRegex(svc, r"\$\{[A-Z_]+:\?", name)   # compose reads every service, on or off
            self.assertNotIn(":latest", svc, name)

    def test_infisical(self):
        svc = service("infisical")
        for want in ("read_only: true", "tmpfs: [/tmp]", "cap_drop: [ALL]",
                     "SITE_URL: https://secrets.${DOMAIN}:${NETBIRD_PROXY_PORT:-9443}\n",
                     "ENCRYPTION_KEY: ${INFISICAL_ENCRYPTION_KEY:-}\n", "AUTH_SECRET: ${INFISICAL_AUTH_SECRET:-}\n",
                     "INSTANCE_SETUP_TOKEN: ${INFISICAL_SETUP_TOKEN:-}\n",
                     "DB_CONNECTION_URI: postgresql://infisical:${INFISICAL_DB_PASSWORD:-}@infisical-db:5432/infisical\n",
                     "TRUSTED_PROXY_CIDRS: 172.21.1.11/32\n",
                     'TELEMETRY_ENABLED: "false"', 'DISABLE_UPDATE_CHECK: "true"', 'ANNOUNCEMENTS_ENABLED: "false"',
                     'HTTPS_ENABLED: "true"', "http://localhost:8080/api/status",
                     "condition: service_healthy"):
            self.assertIn(want, svc)
        self.assertNotIn("pull_policy", svc)
        self.assertNotIn("volumes:", svc)   # everything it keeps is in Postgres

    def test_own_network(self):
        # Its Valkey holds login lockouts, revoked tokens and MFA state: no other app may reach it or the database
        self.assertIn("networks: [internal, secrets]", service("infisical"))
        for name in ("infisical-db", "infisical-redis"):
            self.assertIn("networks: [secrets]\n", service(name) + "\n", name)
        compose = (ROOT / "docker-compose.yml").read_text()
        self.assertIn("\n  secrets:\n    internal: true\n", compose.split("\nvolumes:")[0])
        self.assertEqual(len(re.findall(r"networks: \[[^\]]*\bsecrets\b", compose)), 3)
        self.assertIn("REDIS_URL: redis://:${INFISICAL_REDIS_PASSWORD:-}@infisical-redis:6379\n", service("infisical"))
        self.assertIn('"--requirepass", "${INFISICAL_REDIS_PASSWORD:-}"', service("infisical-redis"))

    def test_valkey_keeps_its_queue(self):
        svc = service("infisical-redis")
        self.assertIn('"--appendonly", "yes"', svc)
        self.assertIn('"--maxmemory-policy", "noeviction"', svc)
        self.assertIn("- infisical-redis:/data", svc)
        top = (ROOT / "docker-compose.yml").read_text().split("\nx-hardening:")[0]
        self.assertIn("\n  infisical-db: {}\n", top)
        self.assertIn("\n  infisical-redis: {}\n", top)

    def test_caddy_does_not_wait_for_it(self):
        # Otherwise every instance's compose changes, and Caddy would wait for an opt-in app
        self.assertNotIn("infisical", service("caddy"))


class Wizard(unittest.TestCase):
    def test_setup_token_never_shown(self):
        src = (ROOT / "files-wizard.sh").read_text()
        stage = src[src.index("stage_infisical() {"):]
        stage = stage[:stage.index("\n}\n")]
        self.assertNotIn("in_terminal", stage)
        self.assertNotRegex(src, r"sed[^\n]*INFISICAL_SETUP_TOKEN")
        fn = src[src.index("infisical_admin() {"):]
        fn = fn[:fn.index("\n}\n")]
        # The password and the token reach Infisical on stdin, from the environment, never as arguments
        self.assertIn("env.INF_PW", fn)
        self.assertIn("env.INF_TOKEN", fn)
        self.assertIn("--data-binary @-", fn)
        self.assertIn("_existing INFISICAL_SETUP_TOKEN", fn)
        self.assertIn('ask_secret INFISICAL_ADMIN_PW', stage)
        # Accounts made before the admin existed are noticed
        self.assertIn('[[ "$(infisical_users)" == 1 ]]', src)


class Caddy(unittest.TestCase):
    def test_mesh_only_no_forward_auth(self):
        site = (ROOT / "caddy/components/secrets/sites.caddy").read_text()
        code = "\n".join(line for line in site.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn("8444", code)           # no public site
        self.assertNotIn("forward_auth", code)   # machines and the CLI bring their own tokens
        self.assertIn("request_header -X-Authentik-*", code)
        self.assertIn("reverse_proxy infisical:8080", code)
        self.assertIn("import canonical secrets", code)
        self.assertIn("import status secrets infisical:8080 /api/status",
                      (ROOT / "caddy/components/secrets/status.caddy").read_text())


class Backup(unittest.TestCase):
    def test_dump_only_when_listed(self):
        src = (ROOT / "backup.sh").read_text()
        self.assertRegex(src, r"(?m)^if component_listed secrets; then\n(?:  .*\n)*?  pg_app infisical infisical-db\nfi$")
        for f in ("backup.sh", "backup-photos.sh", "backup-watch.sh", "files-wizard.sh"):
            self.assertNotIn("component_on secrets", (ROOT / f).read_text(), f)
        # Its keys travel in .env, which is already in the archive
        config = re.search(r"(?m)^config=\((.*)\)$", src).group(1).split()
        self.assertIn(".env", config)

    def test_watched_and_restored_only_when_listed(self):
        watch = (ROOT / "backup-watch.sh").read_text()
        self.assertIn("if component_listed secrets; then\n    infisical=stopped\n", watch)
        drill = (ROOT / "backup-photos.sh").read_text()
        self.assertIn('if component_listed secrets && [[ $MODE == all && $(date +%u) == 7 ]]; then', drill)


FAKE_DOCKER = r"""#!/bin/bash
# A stand-in for docker: the live database (compose exec) and the throwaway one (run/exec)
echo "$*" >> "$LOG"
case "$1 $2" in
  "compose ps") [[ -n ${NOT_RUNNING:-} ]] || echo live123; exit 0 ;;
  "compose exec")
    cmd="${*: -1}"
    if [[ $cmd == *pg_dump* ]]; then echo "-- dump"; exit "${DUMP_FAIL:-0}"; fi
    cat >/dev/null; echo "${LIVE:-3}"; exit 0 ;;
esac
case "$1" in
  inspect) echo docker.io/library/postgres:16-alpine ;;
  run) echo tmp456 ;;
  rm) echo removed >> "$LOG" ;;
  exec)
    if [[ "$*" == *pg_isready* ]]; then exit 0; fi
    if [[ "$*" == *ON_ERROR_STOP* ]]; then cat >/dev/null; exit "${RESTORE_FAIL:-0}"; fi
    cat >/dev/null; echo "${GOT:-3}" ;;
esac
"""


class RestoreTest(unittest.TestCase):
    """pg_restore_test from backup-photos.sh, against a fake docker"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "docker").write_text(FAKE_DOCKER)
        (self.tmp / "docker").chmod(0o755)
        src = (ROOT / "backup-photos.sh").read_text()
        fn = re.search(r"(?ms)^pg_restore_test\(\) \{\n.*?^\}\n", src).group(0)
        (self.tmp / "t.sh").write_text("set -euo pipefail\n" + fn +
                                       'pg_restore_test Infisical infisical-db secrets_v2 identities\n')
        self.log = self.tmp / "log"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp)

    def run_it(self, **env):
        e = dict(os.environ, PATH=f"{self.tmp}:{os.environ['PATH']}", LOG=str(self.log),
                 DOCKER_HOST="unix:///nonexistent", **env)
        return subprocess.run(["bash", str(self.tmp / "t.sh")], capture_output=True, text=True, env=e, timeout=60)

    def test_identical(self):
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Infisical restore test: the dump restored into an empty database, 2 tables identical.", r.stdout)
        log = self.log.read_text()
        # A throwaway Postgres with no network, the live one's image, removed afterwards
        run = next(line for line in log.splitlines() if line.startswith("run "))
        for want in ("--network none", "--rm", "--tmpfs /var/lib/postgresql/data", "no-new-privileges:true",
                     "docker.io/library/postgres:16-alpine"):
            self.assertIn(want, run)
        self.assertNotIn("compose run", log)   # never in the compose project (heartbeat, console)
        self.assertIn("removed", log)

    def test_failures(self):
        for env, what in (({"GOT": "2"}, "counts differ"), ({"RESTORE_FAIL": "3"}, "restore fails"),
                          ({"DUMP_FAIL": "1"}, "dump fails")):
            self.log.unlink(missing_ok=True)
            r = self.run_it(**env)
            self.assertNotEqual(r.returncode, 0, what)
            self.assertIn("✗ Infisical restore test: the dump didn't restore, or counts differ", r.stderr, what)
            self.assertIn("removed", self.log.read_text(), what)
        r = self.run_it(NOT_RUNNING="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("infisical-db not running", r.stderr)


if __name__ == "__main__":
    unittest.main()


class Watch(unittest.TestCase):
    """backup-watch.sh's fingerprint with a fake docker: a stopped Infisical doesn't stop the watch"""

    def test_stopped_infisical(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "docker").write_text("#!/bin/bash\n"
                                        "if [[ \"$1 $2\" == 'compose ps' ]]; then [[ $* == *infisical-db* ]] || echo id; exit 0; fi\n"
                                        "if [[ $* == *infisical-db* ]]; then exit 1; fi\n"
                                        "cat >/dev/null; echo 1\n")
            (tmp / "docker").chmod(0o755)
            box = tmp / "box"
            box.mkdir()
            import shutil
            shutil.copy2(ROOT / "backup-watch.sh", box)
            shutil.copytree(ROOT / "lib", box / "lib")
            (box / ".env").write_text("COMPONENTS=core,mesh,backups,secrets\n")
            env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}", DOCKER_HOST="unix:///nonexistent",
                       STATE_DIRECTORY=str(tmp / "state"))
            r = subprocess.run(["bash", str(box / "backup-watch.sh"), "fingerprint"], capture_output=True, text=True,
                               env=env, cwd=box, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("infisical stopped\n", r.stdout)
        finally:
            import shutil
            shutil.rmtree(tmp)
