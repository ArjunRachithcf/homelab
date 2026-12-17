#!/usr/bin/env bash
#
# A wizard walks a human through a manual procedure, step by step.
# The wizard library (stage, say, ask, check, …; terminal or the setup app's protocol) is
# lib/wizard.sh; this file holds only this wizard's stages.

set -euo pipefail
# shellcheck source=lib/wizard.sh
source "$(dirname "$(readlink -f "$0")")/lib/wizard.sh"

# Homelab FriDrive (component fridrive, opt-in; fridrive/README.md): this box as a Device in the admin's Library,
# with a Store on the second disk.
#   ./fridrive-wizard.sh           walk through every stage (re-runnable; finished stages can be skipped)
#   ./fridrive-wizard.sh --check   only run the automatic checks
# The recovery phrase is never shown or asked for here: the box joins a Library that exists (fri join), it never
# makes one (fri init).

cd "$(dirname "$(readlink -f "$0")")"
ENV_FILE=.env
[[ -f $ENV_FILE ]] || { echo "No .env in $PWD."; exit 1; }

REF=$(_existing FRIDRIVE_REF || true); REF=${REF:-2ee55da064d9f2cd74d7fd50e568a07fc906f37c}
NVME1=$(_existing NVME1_DIR || true)
STORE_DIR=$(_existing FRIDRIVE_STORE_DIR || true); STORE_DIR=${STORE_DIR:-${NVME1:-/srv/nvme1}/fridrive}
NB_IP=$(_existing NETBIRD_IP)
PEER=$(_existing NETBIRD_PEER || hostname -s)   # this PC in the NetBird dashboard
FRI=$HOME/.local/bin/fri
UNIT=fridrive-agent.service
FAILED=()

# ── Helpers for this wizard (shared: lib/wizard.sh, lib/wizard-checks.sh) ──

ansible_tags() {
  command -v ansible-playbook >/dev/null \
    || install_pkgs ansible-core ansible-collection-ansible-posix ansible-collection-community-general
  ansible-playbook -K ansible/site.yml --tags "$1"
}
built()       { [[ -x $FRI && -x $HOME/.local/bin/fridrive-agent \
                   && "$(cat "$HOME/.local/state/homelab/fridrive-ref" 2>/dev/null)" == "$REF" ]]; }
lingers()     { [[ -e /var/lib/systemd/linger/$USER ]]; }
direct()      { grep -q 'FRIDRIVE_LINKS=direct' < <(systemctl --user show -p Environment "$UNIT" 2>/dev/null); }
agent_up()    { systemctl --user -q is-active "$UNIT"; }
# fri status fails, or says so, on a Device with no Library yet
joined()      { local s; s=$("$FRI" status 2>&1) && ! grep -q 'no Library on this Device yet' <<<"$s"; }
store_dir_ok(){ [[ -d $STORE_DIR && -O $STORE_DIR && "$(stat -c %a "$STORE_DIR")" == 700 ]]; }
has_store()   { grep -qF "$STORE_DIR (local disk" < <("$FRI" status 2>/dev/null); }
# Every Store answering: fri status names a failing one "cannot be used"
stores_ok()   { local s; s=$("$FRI" status 2>/dev/null) && ! grep -q 'cannot be used' <<<"$s"; }

run_checks() {
  say "${BOLD}This box${RESET}"
  check "fri and the Agent built at ${REF:0:7}"          built || true
  check "$USER lingers (the Agent runs without a login)" lingers || true
  check "the Agent runs ($UNIT)"                         agent_up || true
  check "the Agent links over NetBird only (direct)"     direct || true
  check "in your Library"                                joined || true
  check "the Store's folder $STORE_DIR (yours, 0700)"    store_dir_ok || true
  check "a Store at $STORE_DIR"                          has_store || true
  check "every Store answers"                            stores_ok || true
}

# ── Stages ────────────────────────────────────────────────────────────────

stage_build() {
  stage "Build fri and the Agent (${REF:0:7})" || return 0
  if built; then say "fri ${REF:0:7} is already in ~/.local/bin."; skip_offer && return; fi
  say "FriDrive has no releases yet: this builds the pinned commit in Rust's container (a few minutes the first time)"
  say "and puts fri and fridrive-agent in ~/.local/bin."
  ./fridrive/build.sh || FAILED+=("fridrive/build.sh")
  retry_check "fri and the Agent built at ${REF:0:7}" built || true
}

stage_host() {
  stage "Host: lingering, direct links, the Store's folder (Ansible, sudo)" || return 0
  if lingers && store_dir_ok && [[ -f $HOME/.config/systemd/user/$UNIT.d/homelab.conf ]]; then
    say "Already set up."; skip_offer && return
  fi
  say "Ansible (tags fridrive): you linger, so the Agent runs with nobody signed in; its drop-in sets"
  say "FRIDRIVE_LINKS=direct (no relays, no address lookup: peers over NetBird only); $STORE_DIR is made, yours, 0700."
  ansible_tags fridrive || FAILED+=("ansible-playbook --tags fridrive")
  retry_check "$USER lingers" lingers || true
  retry_check "the Store's folder $STORE_DIR (yours, 0700)" store_dir_ok || true
}

stage_service() {
  stage "Start the Agent (fri service install)" || return 0
  if agent_up && direct; then say "The Agent runs, linking directly."; skip_offer && return; fi
  "$FRI" service install || FAILED+=("fri service install")
  retry_check "the Agent runs ($UNIT)" agent_up || true
  retry_check "the Agent links over NetBird only (direct)" direct || true
}

# The ticket and the approval code stay in a terminal: never through the setup app or the MCP server
stage_join() {
  stage "Join your Library (approved from another Device)" || return 0
  if joined; then say "This box is already in a Library."; skip_offer && return; fi
  say "This box joins the Library you already have; it never makes one, so no recovery phrase here."
  step "On your laptop, NetBird on: ${BOLD}fri invite${RESET}. It prints ${BOLD}fri join <ticket>${RESET}."
  step "Run that line here, in a terminal on this box. It shows ${BOLD}fri approve <code>${RESET}."
  step "Run that on the laptop. This box then catches up with your Library."
  note "The laptop's Agent must be reachable over NetBird: if the join waits, see stage 6 (the NetBird policy)."
  in_terminal "Join this box to your Library: paste the fri join line from your laptop" \
    bash -c 'read -rp "  fri join " t && exec "$0" join "$t"' "$FRI" || FAILED+=("fri join")
  retry_check "in your Library" joined || true
}

stage_store() {
  stage "A Store on the second disk ($STORE_DIR)" || return 0
  if has_store; then say "$STORE_DIR is already one of this box's Stores."; skip_offer && return; fi
  store_dir_ok || { warn "$STORE_DIR isn't there yet: stage 2 makes it."; FAILED+=("Store folder"); return; }
  "$FRI" store add "$STORE_DIR" || FAILED+=("fri store add $STORE_DIR")
  retry_check "a Store at $STORE_DIR" has_store || true
  note "fri rules shows whether your Library's Rule is met now; this box's Store is one more Copy."
}

stage_netbird() {
  stage "NetBird: your devices reach this box's Agent" || return 0
  say "FriDrive's peers talk over UDP on a port the Agent picked at its first start (kept in"
  say "$HOME/.local/share/fridrive/port: $(cat "$HOME/.local/share/fridrive/port" 2>/dev/null || echo 'not yet')). It can't be set yet."
  open_url "https://app.netbird.io/access-control"
  step "Access Control → a policy from your own devices' group to ${BOLD}$PEER${RESET} ($NB_IP): UDP, that port,"
  step "and the same back (the box dials them too). Nothing public, nothing on the LAN."
  note "The LAN never reaches it: the firewall answers only NetBird (wt0) for the Agent."
  confirm "Policy saved, and fri status on the laptop shows this box synced?" || FAILED+=("NetBird policy for FriDrive")
}

run_wizard() {

TOTAL_STAGES=6

if [[ ${1:-} == --check ]]; then
  run_checks
  (( ${#FAILED[@]} )) && { printf '\n'; warn "${#FAILED[@]} check(s) failed"; exit 1; }
  printf '\n  %sAll checks passed.%s\n\n' "$GREEN" "$RESET"; exit 0
fi

banner "Homelab: FriDrive (this box in your Library)"
stage_build
stage_host
stage_service
stage_join
stage_store
stage_netbird

printf '\n'; run_checks
for f in "${FAILED[@]}"; do SKIPPED+=("failed: $f"); done
finish
}

run_wizard "$@"; exit
