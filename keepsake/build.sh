#!/usr/bin/env bash
# ~/homelab/keepsake/build.sh: builds our Keepsake image from a pinned commit of github.com/ArjunRachithcf/keepsake
# (not on a registry yet; RUNBOOK.md 7f, README.md here). Run by family-wizard.sh (stage keepsake), or by hand after
# changing KEEPSAKE_REF.
#
#   ./keepsake/build.sh            build homelab-keepsake:<KEEPSAKE_REF> (skips if it exists)
#   ./keepsake/build.sh --force    build again
#
# 1. That one commit (a full SHA, nothing that moves: no branch, no tag), into ~/src/keepsake, checked to be it.
# 2. Tripwire: the manifest's guest_paths (contracts/homerslab-app.yaml) must be the very list Caddy lets past Authentik
#    (caddy/components/gifts/sites.caddy); if Keepsake changed them, it stops before building: fix Caddy first.
# 3. Keepsake's own Dockerfile (pinned Node image by digest, non-root, no writable root).
set -euo pipefail
cd "$(dirname "$0")/.."
REF=""; [[ -f .env ]] && REF=$(sed -n "s/^KEEPSAKE_REF=//p" .env | tail -n1 | tr -d "'\"")
REF=${REF:-59b13f856a0656eb3b883347f543154a145776b2}
[[ $REF =~ ^[0-9a-f]{40}$ ]] || { echo "✗ KEEPSAKE_REF must be a full commit SHA (40 hex digits), not '$REF'" >&2; exit 1; }
IMAGE=homelab-keepsake:$REF
SRC=${KEEPSAKE_SRC:-$HOME/src/keepsake}
REPO=${KEEPSAKE_REPO:-https://github.com/ArjunRachithcf/keepsake.git}

if [[ ${1:-} != --force ]] && docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "✓ $IMAGE exists (--force builds it again)"; exit 0
fi

echo "Keepsake ${REF:0:7} source…"
if [[ "$(git -C "$SRC" rev-parse HEAD 2>/dev/null)" != "$REF" ]]; then
  rm -rf "$SRC"; mkdir -p "$SRC"
  git -C "$SRC" init -q
  git -C "$SRC" fetch -q --depth 1 "$REPO" "$REF"
  git -C "$SRC" -c advice.detachedHead=false checkout -q FETCH_HEAD
fi
git -C "$SRC" reset -q --hard "$REF"
git -C "$SRC" clean -qfdx
[[ "$(git -C "$SRC" rev-parse HEAD)" == "$REF" ]] || { echo "✗ $SRC is not at $REF" >&2; exit 1; }

# The manifest's guest_paths, one a line, against the Caddy matcher's list
want=$(python3 - "$SRC/contracts/homerslab-app.yaml" 2>/dev/null <<'PY' || true
import re, sys
text = open(sys.argv[1]).read()
m = re.search(r"(?ms)^guest_paths:(.*?)(?=^\S)", text)
inline = re.search(r"(?m)^guest_paths:\s*\[(.*)\]", text)
items = [x.strip() for x in inline.group(1).split(",")] if inline else re.findall(r"(?m)^\s+-\s+(\S+)", m.group(1)) if m else []
print("\n".join(sorted(items)))
PY
)
have=$(sed -n 's/^\s*@keepsake_guest path //p' caddy/components/gifts/sites.caddy | tr ' ' '\n' | sort)
if [[ -z "$want" || "$want" != "$have" ]]; then
  echo "✗ Keepsake's guest_paths at ${REF:0:7} differ from what Caddy lets past Authentik:" >&2
  diff <(echo "$want") <(echo "$have") | sed 's/^/    /' >&2 || true
  echo "  (< the manifest, > caddy/components/gifts/sites.caddy): change Caddy's list first, then build" >&2
  exit 1
fi
echo "✓ ${REF:0:7}, guest paths as Caddy has them ($(wc -l <<<"$want"))"

echo "Image…"
docker build -q --label "org.opencontainers.image.revision=$REF" -t "$IMAGE" "$SRC" >/dev/null
echo "✓ built $IMAGE"
