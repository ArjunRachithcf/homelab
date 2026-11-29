#!/usr/bin/env bash
# ~/homelab/keepsake/setup.sh: Keepsake's keys and a look at it (RUNBOOK.md 7f, README.md here).
#   keys     makes keepsake/keys/sealing.key (the draws' sealing key, 32 random bytes) and vapid.key (Web Push, a P-256
#            private key) once, each 0600 in a 0700 folder, never shown; an existing key is never replaced (a new
#            sealing key could not open the draws already made)
#   status   whether both keys are there and well-formed ("ok" last when they are); never their contents
#   admins   Keepsake's admins (its own CLI in the running container)
# The keys are outside the data (volume keepsake-data) and outside backup.sh's archive: a copy of the data alone opens
# no draw (Keepsake's ADR 0004). Their copy goes to the password manager, by hand (README.md).
set -euo pipefail
cd "$(dirname "$0")/.."
KEYS=keepsake/keys

# A P-256 private key is any number in [1, n-1] (n: the group order), as 32 bytes
keys() {
  umask 077
  install -d -m 700 "$KEYS"
  python3 - "$KEYS" <<'PY'
import base64, os, secrets, sys
d = sys.argv[1]
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551   # P-256's group order
def make(name, value):
    p = os.path.join(d, name)
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        print(f"✓ {p} already there (kept)")
        return
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    print(f"✓ {p} made (0600, not shown)")
make("sealing.key", base64.b64encode(secrets.token_bytes(32)).decode())
while True:
    k = secrets.randbelow(N)
    if k:
        break
make("vapid.key", base64.urlsafe_b64encode(k.to_bytes(32, "big")).decode().rstrip("="))
PY
  chmod 700 "$KEYS"
}

status() {
  python3 - "$KEYS" <<'PY'
import base64, os, stat, sys
d, ok = sys.argv[1], True
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
for name in ("sealing.key", "vapid.key"):
    p = os.path.join(d, name)
    try:
        st = os.stat(p)
        raw = open(p).read().strip()
        k = base64.b64decode(raw.replace("-", "+").replace("_", "/") + "=" * (-len(raw) % 4))
    except (OSError, ValueError):
        print(f"✗ {p} missing or unreadable"); ok = False; continue
    good = len(k) == 32 and (name == "sealing.key" or 0 < int.from_bytes(k, "big") < N)
    private = not (st.st_mode & (stat.S_IRWXG | stat.S_IRWXO))
    print(f"{'✓' if good and private else '✗'} {p}: {'32 bytes' if good else 'not a valid key'}, "
          f"{'0600' if private else 'readable by others'}")
    ok = ok and good and private
if os.path.isdir(d) and os.stat(d).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
    print(f"✗ {d} is open to others (chmod 700)"); ok = False
print("ok" if ok else "not ok")
PY
}

case "${1:-}" in
  keys)   keys ;;
  status) status ;;
  admins) docker compose exec -T keepsake keepsake admins ;;
  *)      echo "usage: $0 keys | status | admins" >&2; exit 2 ;;
esac
