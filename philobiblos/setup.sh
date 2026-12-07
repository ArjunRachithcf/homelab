#!/usr/bin/env bash
# ~/homelab/philobiblos/setup.sh: Philobiblos's key and a look at it (RUNBOOK.md 7f, README.md here).
#   keys     makes philobiblos/keys/sealing.key (32 random bytes, base64: seals the delivery address, the bookshop's
#            address and the push keys) once, 0600 in a 0700 folder, never shown; an existing key is never replaced (a
#            new one could not open what is sealed already)
#   status   whether the key is there and well-formed ("ok" last when it is); never its contents
#   media    hands the media worker a tiny made-up image and says whether it came back (Philobiblos's media-check)
# The key is outside the data (volume philobiblos-data) and outside backup.sh's archive: a copy of the data alone opens
# nothing sealed (Philobiblos's docs/security.md). Its copy goes to the password manager, by hand (README.md).
set -euo pipefail
cd "$(dirname "$0")/.."
KEYS=philobiblos/keys

keys() {
  umask 077
  install -d -m 700 "$KEYS"
  python3 - "$KEYS" <<'PY'
import base64, os, secrets, sys
p = os.path.join(sys.argv[1], "sealing.key")
try:
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
except FileExistsError:
    print(f"✓ {p} already there (kept)")
    sys.exit(0)
with os.fdopen(fd, "w") as f:
    f.write(base64.b64encode(secrets.token_bytes(32)).decode() + "\n")
print(f"✓ {p} made (0600, not shown)")
PY
  chmod 700 "$KEYS"
}

status() {
  python3 - "$KEYS" <<'PY'
import base64, binascii, os, stat, sys
d, ok = sys.argv[1], True
p = os.path.join(d, "sealing.key")
try:
    st = os.stat(p)
    k = base64.b64decode(open(p).read().strip(), validate=True)
except (OSError, ValueError, binascii.Error):
    print(f"✗ {p} missing or unreadable"); ok = False
else:
    good = len(k) == 32
    private = not (st.st_mode & (stat.S_IRWXG | stat.S_IRWXO))
    print(f"{'✓' if good and private else '✗'} {p}: {'32 bytes' if good else 'not a valid key'}, "
          f"{'0600' if private else 'readable by others'}")
    ok = good and private
if os.path.isdir(d) and os.stat(d).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
    print(f"✗ {d} is open to others (chmod 700)"); ok = False
print("ok" if ok else "not ok")
PY
}

case "${1:-}" in
  keys)   keys ;;
  status) status ;;
  media)  docker compose exec -T philobiblos philobiblos media-check ;;
  *)      echo "usage: $0 keys | status | media" >&2; exit 2 ;;
esac
