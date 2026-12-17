#!/usr/bin/env bash
# ~/homelab/fridrive/build.sh: builds FriDrive's `fri` and `fridrive-agent` from a pinned commit of
# github.com/ArjunRachithcf/fridrive (no releases yet; README.md here) and installs both, side by side, into
# ~/.local/bin of the user running it (ADMIN_USER: the Agent is a systemd user service). Run by fridrive-wizard.sh
# (stage build), or by hand after changing FRIDRIVE_REF.
#
#   ./fridrive/build.sh            build and install FRIDRIVE_REF (skips if ~/.local/bin/fri already is it)
#   ./fridrive/build.sh --force    build again
#
# 1. That one commit (a full SHA, nothing that moves), fetched into a temporary folder this script makes (and
#    removes after). Checked to be it.
# 2. cargo build --release --locked in Rust's image (the Cargo.lock's exact crates), as you, so nothing is left
#    root-owned; crates and build cache in ~/.cache/homelab/fridrive-cargo (safe to delete).
# 3. Both binaries installed together (fri finds the Agent next to itself), the old ones replaced in one rename each.
#    A running Agent keeps its old binary until `fri service install` (stage service) restarts it.
set -euo pipefail
cd "$(dirname "$0")/.."
REF=""; [[ -f .env ]] && REF=$(sed -n "s/^FRIDRIVE_REF=//p" .env | tail -n1 | tr -d "'\"")
REF=${REF:-2ee55da064d9f2cd74d7fd50e568a07fc906f37c}
[[ $REF =~ ^[0-9a-f]{40}$ ]] || { echo "✗ FRIDRIVE_REF must be a full commit SHA (40 hex digits), not '$REF'" >&2; exit 1; }
REPO=${FRIDRIVE_REPO:-https://github.com/ArjunRachithcf/fridrive.git}
RUST_IMAGE=${FRIDRIVE_RUST_IMAGE:-docker.io/library/rust:1-bookworm}
BIN=$HOME/.local/bin
STAMP=$HOME/.local/state/homelab/fridrive-ref
CACHE=$HOME/.cache/homelab/fridrive-cargo

if [[ ${1:-} != --force && -x $BIN/fri && -x $BIN/fridrive-agent && "$(cat "$STAMP" 2>/dev/null)" == "$REF" ]]; then
  echo "✓ fri ${REF:0:7} is installed in $BIN (--force builds it again)"; exit 0
fi

echo "FriDrive ${REF:0:7} source…"
SRC=$(mktemp -d "${TMPDIR:-/tmp}/fridrive-build.XXXXXX")
trap 'rm -rf "$SRC"' EXIT
git -C "$SRC" init -q
git -C "$SRC" fetch -q --depth 1 "$REPO" "$REF"
git -C "$SRC" -c advice.detachedHead=false checkout -q FETCH_HEAD
[[ "$(git -C "$SRC" rev-parse HEAD)" == "$REF" ]] || { echo "✗ $SRC is not at $REF" >&2; exit 1; }

echo "Build ($RUST_IMAGE)…"
mkdir -p "$CACHE" "$BIN" "$(dirname "$STAMP")"
docker run --rm --user "$(id -u):$(id -g)" -v "$SRC":/src:z -v "$CACHE":/cargo:z -w /src \
  -e CARGO_HOME=/cargo/home -e CARGO_TARGET_DIR=/cargo/target "$RUST_IMAGE" \
  cargo build -q --release --locked -p fri -p fridrive-agent
# Next to the old ones first, then one rename each: a half-copied binary is never on PATH
out=$(mktemp -d "$BIN/.fridrive-new.XXXXXX")
trap 'rm -rf "$SRC" "$out"' EXIT
cp "$CACHE/target/release/fri" "$CACHE/target/release/fridrive-agent" "$out/"
"$out/fri" --version >/dev/null || { echo "✗ the new fri does not run here" >&2; exit 1; }
mv -f "$out/fridrive-agent" "$BIN/fridrive-agent"
mv -f "$out/fri" "$BIN/fri"
echo "$REF" > "$STAMP"
echo "✓ installed $("$BIN/fri" --version) in $BIN"
