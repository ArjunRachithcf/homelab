#!/usr/bin/env bash
# tests/infisical/run.sh: the secrets store (component secrets) in a real Infisical, the images and services of
# docker-compose.yml, in a copy of this tree, in compose project homelab-istest (a docker wrapper refuses the live
# `homelab`; the network on 10.234.0.0/16, not the live 172.21.0.0/16). Proven (tests/infisical/check.py):
#   - it starts as compose runs it: read-only root, no capabilities, its Valkey on disk; /api/status answers;
#   - the first account needs INFISICAL_SETUP_TOKEN (none or a wrong one refused); after it, sign-ups are closed;
#   - a secret stored, then backup.sh's dump (pg_dump --clean --if-exists) restored into an EMPTY database (volumes
#     gone) decrypts again with .env's ENCRYPTION_KEY and AUTH_SECRET: the backup is complete;
#   - with another ENCRYPTION_KEY the same database gives nothing back: the key is what opens it.
# Needs docker, openssl, python3 and the internet (the images). By hand: bash tests/infisical/run.sh (KEEP=1 keeps it).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.."
# shellcheck source=lib/portable.sh
source lib/portable.sh   # python3 3.11+ (tomllib)
src=$PWD
work=$(mktemp -d)

# docker for this test only: never the live project or its volumes and networks
mkdir -p "$work/bin"
real_docker=$(command -v docker)
cat > "$work/bin/docker" <<EOF
#!/usr/bin/env bash
for a in "\$@"; do
  case "\$a" in homelab|homelab_*|*[:=/]homelab_*) echo "docker wrapper: refused '\$a' (the live project)" >&2; exit 99 ;; esac
done
exec "$real_docker" "\$@"
EOF
chmod +x "$work/bin/docker"

mkdir "$work/repo"
git ls-files -co --exclude-standard -z | tar --null -T - -cf - | tar -xf - -C "$work/repo"
# Another network; Infisical's port on 127.0.0.1 (a random one) so check.py can reach it without Caddy
cat > "$work/override.yml" <<'EOF'
networks:
  internal:
    ipam: !override
      config:
        - subnet: 10.234.0.0/16
          ip_range: 10.234.0.0/24
services:
  infisical:
    ports: ["127.0.0.1::8080"]
EOF
export PATH="$work/bin:$PATH" COMPOSE_PROJECT_NAME=homelab-istest COMPOSE_FILE="docker-compose.yml:$work/override.yml"
unset COMPOSE_PROFILES
verified=0
cleanup() {
  if [[ -n ${KEEP:-} ]]; then echo "· kept: $work (COMPOSE_FILE=$COMPOSE_FILE)"; return; fi
  if ((verified)); then (cd "$work/repo" && docker compose down -v --remove-orphans >/dev/null 2>&1) || true; fi
  rm -rf "$work"
}
trap cleanup EXIT

# The example instance with fresh keys from the component's own generators, only the secrets store chosen
cd "$work/repo"
python3 - .env "$src/tests/fixtures/full.env" "$src/setup/components/secrets.toml" <<'PY'
import re, subprocess, sys, tomllib
out, base, comp = sys.argv[1:]
text = open(base).read()
values = {"COMPONENTS": "core,mesh,secrets", "COMPOSE_PROFILES": "secrets"}
for key, opt in tomllib.load(open(comp, "rb"))["options"].items():
    if "generate" in opt:
        values[key] = subprocess.run(["bash", "-c", opt["generate"]], capture_output=True, text=True, check=True).stdout.strip()
for k, v in values.items():
    text, n = re.subn(rf"^{k}=.*$", lambda m: f"{k}='{v}'", text, flags=re.M)
    if not n:
        text += f"\n{k}='{v}'\n"
open(out, "w").write(text)
PY
chmod 600 .env
[[ $(docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["name"])') == homelab-istest ]] \
  || { echo "✗ not project homelab-istest" >&2; exit 1; }
verified=1

healthy() { [[ $(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q infisical)" 2>/dev/null) == healthy ]]; }
start() {
  docker compose up -d infisical-db infisical-redis infisical >/dev/null 2>&1
  for _ in $(seq 1 60); do healthy && return 0; sleep 5; done
  docker compose logs --tail 60 infisical >&2; echo "✗ Infisical never got healthy" >&2; exit 1
}
url() { echo "http://$(docker compose port infisical 8080)"; }
token_env() { sed -n "s/^INFISICAL_SETUP_TOKEN='\(.*\)'$/\1/p" .env; }

echo "· Infisical, its Postgres and Valkey (first start: migrations)"
start
[[ $(docker inspect -f '{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}}' "$(docker compose ps -q infisical)") == "true [ALL]" ]] \
  || { echo "✗ not read-only without capabilities" >&2; exit 1; }
echo "  ✓ healthy with a read-only root and no capabilities"
# Its database and Valkey only on the network `secrets` (internal: no other app, no internet); Valkey wants its password
for svc in infisical-db infisical-redis; do
  nets=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$(docker compose ps -q $svc)")
  [[ $nets == "homelab-istest_secrets " ]] || { echo "✗ $svc on: $nets" >&2; exit 1; }
done
[[ $(docker network inspect -f '{{.Internal}}' homelab-istest_secrets) == true ]] || { echo "✗ network secrets not internal" >&2; exit 1; }
docker compose exec -T infisical-redis valkey-cli ping 2>&1 | grep -q NOAUTH || { echo "✗ Valkey answers without a password" >&2; exit 1; }
echo "  ✓ its database and Valkey on their own internal network, Valkey asks for a password"

echo "· first account, a secret"
INFISICAL_URL=$(url) SETUP_TOKEN=$(token_env) STATE=$work/state.json python3 "$src/tests/infisical/check.py" setup

echo "· backup.sh's dump, the volumes gone, the dump into an empty database"
docker compose exec -T infisical-db sh -c 'pg_dump --clean --if-exists -U "$POSTGRES_USER" "$POSTGRES_DB"' > "$work/dump.sql"
[[ -s $work/dump.sql ]] || { echo "✗ empty dump" >&2; exit 1; }
docker compose down -v >/dev/null 2>&1
docker compose up -d infisical-db >/dev/null 2>&1
for _ in $(seq 1 30); do docker compose exec -T infisical-db pg_isready -q -h 127.0.0.1 -U infisical && break; sleep 2; done
docker compose exec -T infisical-db sh -c 'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < "$work/dump.sql" >/dev/null
start
INFISICAL_URL=$(url) STATE=$work/state.json python3 "$src/tests/infisical/check.py" restored

echo "· another ENCRYPTION_KEY on the same database"
python3 - .env <<'PY'
import base64, os, re, sys
p = sys.argv[1]; text = open(p).read()
text = re.sub(r"^INFISICAL_ENCRYPTION_KEY=.*$", "INFISICAL_ENCRYPTION_KEY='%s'" % base64.b64encode(os.urandom(32)).decode(),
              text, flags=re.M)
open(p, "w").write(text)
PY
docker compose up -d --force-recreate infisical >/dev/null 2>&1
# It may refuse to start at all; either way the secret must not come back
for _ in $(seq 1 24); do
  state=$(docker inspect -f '{{.State.Status}} {{.State.Health.Status}}' "$(docker compose ps -aq infisical)" 2>/dev/null || true)
  [[ $state == "running healthy" || $state == exited* || $state == restarting* ]] && break; sleep 5
done
if [[ $state == "running healthy" ]]; then
  INFISICAL_URL=$(url) STATE=$work/state.json python3 "$src/tests/infisical/check.py" wrong-key
else
  echo "  ✓ Infisical refuses to start with another key ($state)"
fi
echo "✓ tests/infisical: all passed"
