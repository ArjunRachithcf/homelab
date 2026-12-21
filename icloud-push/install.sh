#!/bin/bash
# icloud-push/install.sh: set up icloud-push on the Mac that runs Photos (README.md, "Setup").
#   ./install.sh              venv + packages, config.toml from the example (kept if present), the LaunchAgent file,
#                             then `icloud-push doctor`. Nothing is scheduled yet.
#   ./install.sh --check      run `icloud-push doctor` once through launchd: the permissions the scheduled job really
#                             has (a terminal's permissions prove nothing about it; README.md, Phase 0)
#   ./install.sh --enable     load the LaunchAgent (every 15 min). Harmless while config.toml says apply = false.
#   ./install.sh --disable    unload it (the state, reports and config stay)
#   ./install.sh --uninstall  unload it and remove the LaunchAgent and the venv; prints what only you can remove
# Works with macOS's own bash 3.2. Never touches the Immich keys (the Keychain, README.md "Setup").
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
dir="$HOME/Library/Application Support/icloud-push"
label="org.homelab.icloud-push"
plist="$HOME/Library/LaunchAgents/$label.plist"
log="$HOME/Library/Logs/icloud-push.log"
mode=${1:-}
domain="gui/$(id -u)"

[ "$(uname -s)" = Darwin ] || { echo "icloud-push runs on the Mac with Photos (macOS)" >&2; exit 1; }
case "$mode" in
  ""|--check|--enable|--disable|--uninstall) ;;
  *) echo "usage: install.sh [--check|--enable|--disable|--uninstall]" >&2; exit 2 ;;
esac

if [ "$mode" = --disable ] || [ "$mode" = --uninstall ]; then
  launchctl bootout "$domain/$label" 2>/dev/null && echo "unloaded $label" || echo "$label was not loaded"
  if [ "$mode" = --uninstall ]; then
    rm -f "$plist"
    rm -rf "$dir/venv"
    cat <<MSG
Removed the LaunchAgent and the venv. Kept, for you to remove or keep:
  - $dir (config.toml, state.sqlite: the links and the log of every change, reports/)
  - the Immich keys in the Keychain:  security delete-generic-password -s icloud-push -a immich-<name>
    and revoke them in Immich (Account Settings → API Keys)
  - the permissions (System Settings → Privacy & Security → Full Disk Access, Automation)
  - the albums "From Immich" and "Deleted in Immich" in Photos (deleting an album keeps its photos)
MSG
  fi
  exit 0
fi

py=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    py=$(command -v "$c"); break
  fi
done
[ -n "$py" ] || { echo "needs Python 3.11 or newer: brew install python" >&2; exit 1; }

if [ "$mode" != --check ]; then
  mkdir -p "$dir" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
  chmod 700 "$dir"
  # --copies gives the venv its own interpreter file. Which binary macOS's privacy settings name for the scheduled
  # job (this one, or Homebrew's framework Python behind it) is a Phase 0 finding: grant the one `--check` shows.
  [ -x "$dir/venv/bin/python3" ] || "$py" -m venv --copies "$dir/venv"
  "$dir/venv/bin/python3" -m pip install --quiet --upgrade pip
  "$dir/venv/bin/python3" -m pip install --quiet -r "$here/requirements.txt"
  "$dir/venv/bin/python3" -m pip freeze > "$dir/requirements.lock"
  echo "✓ venv: $dir/venv ($("$dir/venv/bin/python3" --version)); versions in $dir/requirements.lock"
  if [ ! -f "$dir/config.toml" ]; then
    install -m 600 "$here/config.example.toml" "$dir/config.toml"
    echo "✓ config: $dir/config.toml (from the example: set [immich] url, [[accounts]], [health])"
  else
    echo "✓ config: $dir/config.toml (kept)"
  fi
  sed -e "s|__LABEL__|$label|" -e "s|__BIN__|$here/bin/icloud-push|" -e "s|__LOG__|$log|" \
    "$here/launchd.plist.in" > "$plist"
  plutil -lint "$plist" >/dev/null
  echo "✓ LaunchAgent file: $plist"
fi

if [ "$mode" = --check ]; then
  check="$label.check"
  out="$dir/check.log"
  tmp=$(mktemp -t icloud-push-check).plist
  sed -e "s|__LABEL__|$check|" -e "s|__BIN__|$here/bin/icloud-push|" -e "s|__LOG__|$out|" \
      -e "s|<string>run</string>|<string>doctor</string>|" -e "s|<key>RunAtLoad</key><false/>|<key>RunAtLoad</key><true/>|" \
      -e "/StartInterval/d" "$here/launchd.plist.in" > "$tmp"
  : > "$out"
  launchctl bootout "$domain/$check" 2>/dev/null || true
  launchctl bootstrap "$domain" "$tmp"
  for _ in $(seq 1 120); do
    sleep 1
    launchctl print "$domain/$check" 2>/dev/null | grep -q "state = running" || break
  done
  launchctl bootout "$domain/$check" 2>/dev/null || true
  rm -f "$tmp"
  echo "doctor, as the scheduled job sees it:"
  cat "$out"
  exit 0
fi

real=$(readlink -f "$dir/venv/bin/python3" 2>/dev/null || echo "$dir/venv/bin/python3")
cat <<MSG

Permissions (System Settings → Privacy & Security), for the program the scheduled job runs as:
  $real   (or the one ./install.sh --check names)
  - Full Disk Access: read the Photos library's database
  - Automation → Photos: imports and the two albums (macOS asks on first use)
No Accessibility, no Photos-library permission: this job never deletes or moves a photo itself.

MSG

if [ "$mode" = --enable ]; then
  launchctl bootout "$domain/$label" 2>/dev/null || true
  launchctl bootstrap "$domain" "$plist"
  echo "✓ loaded $label: every 15 min; log $log"
fi

"$here/bin/icloud-push" doctor || echo "(doctor found something to fix: see the ✗ lines above)"
