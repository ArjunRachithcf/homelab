#!/bin/bash
# icloud-push/install.sh: set up icloud-push on the Mac that runs Photos (README.md, "Setup").
#   ./install.sh            venv + packages, config.toml from the example (kept if present), the LaunchAgent file,
#                           then `icloud-push doctor`. Nothing is scheduled yet.
#   ./install.sh --enable   also load the LaunchAgent (every 15 min). Do this after Phase 0 and a dry run you read.
#   ./install.sh --disable  unload it (the state, reports and config stay)
# Works with macOS's own bash 3.2. Never touches the Immich key (the Keychain, README.md "Setup" step 5).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
dir="$HOME/Library/Application Support/icloud-push"
label="org.homelab.icloud-push"
plist="$HOME/Library/LaunchAgents/$label.plist"
log="$HOME/Library/Logs/icloud-push.log"
mode=${1:-}

[ "$(uname -s)" = Darwin ] || { echo "icloud-push runs on the Mac with Photos (macOS)" >&2; exit 1; }
case "$mode" in
  ""|--enable|--disable) ;;
  *) echo "usage: install.sh [--enable|--disable]" >&2; exit 2 ;;
esac

if [ "$mode" = --disable ]; then
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null && echo "unloaded $label" || echo "$label was not loaded"
  exit 0
fi

py=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    py=$(command -v "$c"); break
  fi
done
[ -n "$py" ] || { echo "needs Python 3.11 or newer: brew install python" >&2; exit 1; }

mkdir -p "$dir" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
chmod 700 "$dir"
# --copies: the venv's own interpreter, so the permissions below go to this job only, not to every script that
# uses Homebrew's Python (Phase 0 test 1 confirms which binary macOS asks about)
[ -x "$dir/venv/bin/python3" ] || "$py" -m venv --copies "$dir/venv"
"$dir/venv/bin/python3" -m pip install --quiet --upgrade pip
"$dir/venv/bin/python3" -m pip install --quiet -r "$here/requirements.txt"
"$dir/venv/bin/python3" -m pip freeze > "$dir/requirements.lock"
echo "✓ venv: $dir/venv ($("$dir/venv/bin/python3" --version)); versions in $dir/requirements.lock"

if [ ! -f "$dir/config.toml" ]; then
  install -m 600 "$here/config.example.toml" "$dir/config.toml"
  echo "✓ config: $dir/config.toml (from the example: set [immich] url and [health] healthchecks_url)"
else
  echo "✓ config: $dir/config.toml (kept)"
fi

sed -e "s|__LABEL__|$label|" -e "s|__BIN__|$here/bin/icloud-push|" -e "s|__LOG__|$log|" \
  "$here/launchd.plist.in" > "$plist"
plutil -lint "$plist" >/dev/null
echo "✓ LaunchAgent file: $plist (not loaded)"

real=$(readlink -f "$dir/venv/bin/python3" 2>/dev/null || echo "$dir/venv/bin/python3")
cat <<MSG

Permissions (System Settings → Privacy & Security), for this program:
  $real
  - Full Disk Access (read the Photos library)
  - Photos (read and write: deletions)
  - Accessibility, and Automation for Photos and System Events (Move to Shared Library, the deletion dialog)
macOS asks for some on first use; add the rest by hand with the + button (⇧⌘G to paste the path).

MSG

if [ "$mode" = --enable ]; then
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
  echo "✓ loaded $label: every 15 min; log $log"
fi

"$here/bin/icloud-push" doctor || echo "(doctor found something to fix: see the ✗ lines above)"
